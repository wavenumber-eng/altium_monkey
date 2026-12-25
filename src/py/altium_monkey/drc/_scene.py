"""Shared physical board scene for Python DRC checks (and reusable for pours)."""

from __future__ import annotations

import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, cast

import shapely
from msgspec import UNSET
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from altium_monkey.altium_pcb_layer_ref import PcbLayerFamily
from altium_monkey.altium_pcb_rule import AltiumRoomDefinitionRule
from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold
from altium_monkey.altium_record_pcb__netclass import PcbNetClassKind
from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab import Fab
from altium_monkey.fab._view_items import layer_items
from altium_monkey.fab.geometry.placed import (
    PLANE_CLEAR_KIND,
    PlacedArc,
    PlacedArea,
    PlacedCapsule,
    PlacedDisk,
    PlacedLand,
    PlacedPiece,
    PlacedRect,
    PlacedSegment,
    PlacedShape,
    PlacedStroke,
    StrokeCap,
    shape_from_geometry,
)
from altium_monkey.fab.view.resolved_inputs import (
    _layer_id_position,
    _pad_rule_geometry,
    _primitive_hole_shape,
)
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingRuleBoardUnit,
    ManufacturingRuleCopperLayer,
    ManufacturingRuleLayerPosition,
    ManufacturingRuleNetRelationship,
    ManufacturingRuleObjectKind,
    ManufacturingRuleQuery,
    ManufacturingRuleViaKind,
    PreparedBinaryRuleSet,
    PreparedUnaryRuleSet,
    _infer_layer_position,
)
from altium_monkey.geom.generated import GeomAffine2D

from ._arc_math import ArcSpec, DiskSpec, SegSpec, stroke_specs_for_drc
from ._board_outline import DrcBoardEdge, has_enabled_boc_rule
from ._models import DrcObjectRef
from ._streams import (
    DrcBoardOptions,
    WaivedViolationEntry,
    parse_drc_board_options,
    parse_waived_violations,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcb_enums import VelocitySource
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.timing._graph import BoardCopperIndex

ClearanceObjectKind = Literal[
    "Arc",
    "Track",
    "SMDPad",
    "THPad",
    "Via",
    "Fill",
    "Poly",
    "Region",
    "Text",
    "Hole",
    "OutlineEdge",
    "CavityEdge",
    "CutoutEdge",
    "SplitBarrior",
    "SplitContinuation",
]

_INTERNAL_UNIT_NM = 2.54
# Arc chord sagitta tolerance for DRC and pour geometry flattening (0.1 um).
_DRC_CHORD_NM = 100.0
_DRC_MAX_QUAD_SEGS = 64
_DRC_OUTLINE_MAX_QUAD_SEGS = 256
_BOC_CHORD_NM = 25.0
_BOC_MAX_QUAD_SEGS = 512
_CAP_STYLES: dict[StrokeCap, Literal["round", "flat", "square"]] = {
    "round": "round",
    "butt": "flat",
    "square": "square",
}


def _drc_quarter_segments(radius: float) -> int:
    if radius <= _DRC_CHORD_NM:
        return 8
    step = min(2.0 * math.acos(1.0 - _DRC_CHORD_NM / radius), math.tau / 8.0)
    return max(8, min(_DRC_MAX_QUAD_SEGS, math.ceil((math.pi * 0.5) / step)))


def _drc_arc_points(
    arc: PlacedArc,
    chord_nm: float = _DRC_CHORD_NM,
    max_quad_segs: int = _DRC_OUTLINE_MAX_QUAD_SEGS,
) -> list[tuple[float, float]]:
    if arc.radius <= chord_nm:
        step = math.tau / 8.0
    else:
        step = min(2.0 * math.acos(1.0 - chord_nm / arc.radius), math.tau / 8.0)
    max_steps = max(4, math.ceil(abs(arc.sweep) / (math.pi * 0.5) * max_quad_segs))
    steps = max(1, min(max_steps, math.ceil(abs(arc.sweep) / step)))
    return [arc.point_at(index / steps) for index in range(steps + 1)]


def _drc_ring_points(
    pieces: Sequence[PlacedPiece],
    chord_nm: float = _DRC_CHORD_NM,
    max_quad_segs: int = _DRC_OUTLINE_MAX_QUAD_SEGS,
) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            points.extend(_drc_arc_points(piece, chord_nm, max_quad_segs))
        else:
            points.append(piece)
    return points


def _drc_shape_polygon(
    shape: PlacedShape,
    chord_nm: float = _DRC_CHORD_NM,
    max_quad_segs: int = _DRC_OUTLINE_MAX_QUAD_SEGS,
) -> BaseGeometry:
    if isinstance(shape, PlacedDisk):
        disk = Point(shape.center).buffer(
            shape.radius, quad_segs=_drc_quarter_segments(shape.radius)
        )
        if shape.hole > 0:
            return disk.difference(
                Point(shape.center).buffer(
                    shape.hole, quad_segs=_drc_quarter_segments(shape.hole)
                )
            )
        return disk
    if isinstance(shape, PlacedRect):
        poly = Polygon(shape.corners)
        return poly if poly.is_valid else poly.buffer(0)
    if isinstance(shape, PlacedCapsule):
        line = (
            Point(shape.start)
            if shape.start == shape.end
            else LineString([shape.start, shape.end])
        )
        return line.buffer(shape.radius, quad_segs=_drc_quarter_segments(shape.radius))
    poly = Polygon(
        _drc_ring_points(shape.pieces, chord_nm, max_quad_segs),
        [_drc_ring_points(hole, chord_nm, max_quad_segs) for hole in shape.holes],
    )
    return poly if poly.is_valid else poly.buffer(0)


def _drc_stroke_polygon(
    segments: Sequence[PlacedSegment], width: float, cap: StrokeCap
) -> BaseGeometry:
    radius = width * 0.5
    qsegs = _drc_quarter_segments(radius)
    cap_style = _CAP_STYLES[cap]
    pieces: list[BaseGeometry] = []
    for segment in segments:
        if segment.center is None:
            points = [segment.start, segment.end]
        else:
            cx, cy = segment.center
            arc_r = math.hypot(segment.start[0] - cx, segment.start[1] - cy)
            start = math.atan2(segment.start[1] - cy, segment.start[0] - cx)
            end = math.atan2(segment.end[1] - cy, segment.end[0] - cx)
            sweep = (end - start) % math.tau
            if segment.clockwise:
                sweep = sweep - math.tau if sweep > 0 else -math.tau
            elif sweep == 0:
                sweep = math.tau
            points = _drc_arc_points(PlacedArc(segment.center, arc_r, start, sweep))
        line = Point(points[0]) if len(set(points)) == 1 else LineString(points)
        pieces.append(
            line.buffer(
                radius, quad_segs=qsegs, cap_style=cap_style, join_style="round"
            )
        )
    return pieces[0] if len(pieces) == 1 else unary_union(pieces)


@dataclass(frozen=True, slots=True)
class DrcCopperItem:
    """One physical copper primitive placed on one copper layer."""

    id: str
    layer_key: str
    layer_name: str
    copper_index: int | None
    net: str | None
    component: str | None
    pin: str | None
    source: tuple[str, int] | None
    clearance_obj: ClearanceObjectKind
    rule_query: ManufacturingRuleQuery
    geometry: BaseGeometry
    bounds: tuple[float, float, float, float]
    is_net_tie_member: bool
    polygon_owner_index: int | None = None
    net_index: int | None = None
    coord_count: int = 0
    is_keepout: bool = False
    keepout_restrictions: int = 0x1F
    arc_spec: ArcSpec | None = None
    seg_spec: SegSpec | None = None
    disk_spec: DiskSpec | None = None
    land_eclipsed_by_hole: bool = False
    component_index: int | None = None

    def to_object_ref(self) -> DrcObjectRef:
        return DrcObjectRef(
            kind=self.clearance_obj,
            id=self.id,
            source=self.source,
            layer=self.layer_name,
            net=self.net,
            component=self.component,
            pin=self.pin,
        )


@dataclass(frozen=True, slots=True)
class DrcHoleItem:
    """One physical drill hole spanning one or more copper layers."""

    id: str
    span_layer_keys: tuple[str, ...]
    net: str | None
    component: str | None
    source: tuple[str, int] | None
    plated: bool
    rule_query: ManufacturingRuleQuery
    geometry: BaseGeometry
    bounds: tuple[float, float, float, float]
    net_index: int | None = None
    coord_count: int = 0
    disk_spec: DiskSpec | None = None
    seg_spec: SegSpec | None = None
    component_index: int | None = None

    def to_object_ref(self, layer_name: str) -> DrcObjectRef:
        return DrcObjectRef(
            kind="Hole",
            id=self.id,
            source=self.source,
            layer=layer_name,
            net=self.net,
            component=self.component,
            pin=None,
        )


@dataclass(frozen=True, slots=True)
class DrcPolygonState:
    """One polygon definition's freshness and pour state."""

    index: int
    name: str
    layer_name: str
    net: str | None
    shelved: bool
    copper_invalidate: bool
    rule_query: ManufacturingRuleQuery
    location_nm: tuple[float, float] | None
    net_index: int | None = None


@dataclass(slots=True)
class DrcLayerScene:
    """All copper primitives and drill holes present on one copper layer."""

    key: str
    name: str
    copper_index: int | None
    is_plane: bool
    copper: tuple[DrcCopperItem, ...]
    copper_tree: STRtree | None
    hole_indices: tuple[int, ...]
    hole_tree: STRtree | None = None
    keepouts: tuple[DrcCopperItem, ...] = ()
    keepout_tree: STRtree | None = None
    plane_antipad_sources: frozenset[tuple[str, int]] = frozenset()


class DrcScene:
    """Complete prepared physical scene for Python DRC evaluation."""

    def __init__(
        self,
        pcbdoc: AltiumPcbDoc,
        layers: tuple[DrcLayerScene, ...],
        holes: tuple[DrcHoleItem, ...],
        board_edges: tuple[DrcBoardEdge, ...],
        polygons: tuple[DrcPolygonState, ...],
        diff_pair_by_net: dict[str, str],
        lookup: _SceneLookup | None = None,
        overlay_items: tuple[DrcCopperItem, ...] = (),
        *,
        board_cutouts: tuple[DrcCopperItem, ...] = (),
        lazy_lookup: bool = False,
        board_drc_options: DrcBoardOptions | None = None,
    ) -> None:
        self.pcbdoc = pcbdoc
        self.layers = layers
        self.overlay_items = overlay_items
        self.holes = holes
        self.board_edges = board_edges
        self.board_cutouts = board_cutouts
        self.polygons = polygons
        self._diff_pair_by_net = diff_pair_by_net
        self._lookup: _SceneLookup | None = (
            lookup
            if lookup is not None
            else (None if lazy_lookup else _SceneLookup.from_pcbdoc(pcbdoc))
        )
        self.board_drc_options: DrcBoardOptions = (
            board_drc_options
            if board_drc_options is not None
            else parse_drc_board_options(pcbdoc)
        )
        self.waived_violations: tuple[WaivedViolationEntry, ...] = (
            parse_waived_violations(pcbdoc)
        )
        self.net_tie_allowed_nets: dict[int, frozenset[str]] = (
            self._lookup.net_tie_allowed_nets if self._lookup is not None else {}
        )
        self._prepared_rules: dict[str, PreparedBinaryRuleSet] = {}
        self._prepared_unary_rules: dict[str, PreparedUnaryRuleSet] = {}
        self._clearance_matrix_cache: dict[
            tuple[int, bool], tuple[dict[tuple[str, str], float], float]
        ] = {}
        self._timing_indices: dict[VelocitySource, BoardCopperIndex] = {}
        self._timing_extras: dict[object, object] = {}

    def _ensure_lookup(self) -> _SceneLookup:
        if self._lookup is None:
            self._lookup = _SceneLookup.from_pcbdoc(self.pcbdoc)
            self.net_tie_allowed_nets = self._lookup.net_tie_allowed_nets
        return self._lookup

    @classmethod
    def timing_only(
        cls,
        pcbdoc: AltiumPcbDoc,
        *,
        board_drc_options: DrcBoardOptions | None = None,
    ) -> DrcScene:
        """Build a lightweight scene for timing/backdrill evaluators without FabView."""
        return cls(
            pcbdoc=pcbdoc,
            layers=(),
            holes=(),
            board_edges=(),
            polygons=(),
            diff_pair_by_net={},
            lookup=None,
            overlay_items=(),
            lazy_lookup=True,
            board_drc_options=board_drc_options,
        )

    def timing_index(self, source: VelocitySource) -> BoardCopperIndex:
        """Lazily build and cache the shared 3D copper timing index for source."""
        cached = self._timing_indices.get(source)
        if cached is None:
            from altium_monkey.timing._graph import BoardCopperIndex
            from altium_monkey.timing._velocity import VelocityResolver

            vel = VelocityResolver(self.pcbdoc.impedance_propagation_entries, source)
            cached = BoardCopperIndex(self.pcbdoc, vel)
            self._timing_indices[source] = cached
        return cached

    def prepared_binary_rules(self, rule_kind: str) -> PreparedBinaryRuleSet:
        key = rule_kind.strip().casefold()
        cached = self._prepared_rules.get(key)
        if cached is None:
            cached = PreparedBinaryRuleSet(self.pcbdoc.rules, rule_kind)
            self._prepared_rules[key] = cached
        return cached

    def prepared_unary_rules(self, rule_kind: str) -> PreparedUnaryRuleSet:
        key = rule_kind.strip().casefold()
        cached = self._prepared_unary_rules.get(key)
        if cached is None:
            cached = PreparedUnaryRuleSet(self.pcbdoc.rules, rule_kind)
            self._prepared_unary_rules[key] = cached
        return cached

    def clearance_pair_nm(
        self,
        rule: Any,
        kind_a: ClearanceObjectKind,
        kind_b: ClearanceObjectKind,
        *,
        board_outline: bool = False,
    ) -> float:
        from altium_monkey.fab.view.resolved_inputs import (
            _clearance_generic_source_units,
            _clearance_object_pairs,
        )

        key = (id(rule), board_outline)
        cached = self._clearance_matrix_cache.get(key)
        if cached is None:
            rule_ref = f"rule.{rule.index}"
            rule_kind = "board_outline_clearance" if board_outline else "clearance"
            pair_map: dict[tuple[str, str], float] = {}
            for entry in _clearance_object_pairs(rule, rule_ref, rule_kind):
                ep = (
                    (entry.object_a_kind, entry.object_b_kind)
                    if entry.object_a_kind <= entry.object_b_kind
                    else (entry.object_b_kind, entry.object_a_kind)
                )
                pair_map.setdefault(ep, float(entry.clearance_source_units) * 2.54)
            generic_nm = float(_clearance_generic_source_units(rule, rule_ref)) * 2.54
            cached = (pair_map, generic_nm)
            self._clearance_matrix_cache[key] = cached
        pair_map, generic_nm = cached
        pair = (kind_a, kind_b) if kind_a <= kind_b else (kind_b, kind_a)
        return pair_map.get(pair, generic_nm)

    def keepout_rule_query(
        self,
        layer_name: str,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        return self._ensure_lookup().keepout_query(layer_name, bounds_nm)

    def board_cutout_rule_query(
        self,
        layer_name: str,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        base = self._ensure_lookup().keepout_query(layer_name, bounds_nm)
        return replace(
            base,
            object_kind="region",
            keepout=False,
            is_board_cutout=True,
            copper_layer="multi_layer",
        )

    def keepout_primitive_rule_query(
        self,
        source: tuple[str, int],
        object_kind: ManufacturingRuleObjectKind,
        layer_name: str,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        prim = _lookup_primitive(self.pcbdoc, source[0], source[1])
        net_name: str | None = None
        if prim is not None:
            raw_net = getattr(prim, "net_index", getattr(prim, "net", None))
            if isinstance(raw_net, int) and 0 <= raw_net < len(self.pcbdoc.nets):
                cand = str(getattr(self.pcbdoc.nets[raw_net], "name", "") or "").strip()
                net_name = cand or None
        query = self._ensure_lookup()._build_from_source(
            source, object_kind, layer_name, net_name, None, bounds_nm
        )
        return replace(query, keepout=True)

    @classmethod
    def from_pcbdoc(
        cls,
        pcbdoc: AltiumPcbDoc,
        *,
        include_planes: bool = True,
        include_keepouts: bool = False,
        include_overlay: bool = True,
        use_repoured_copper: bool = False,
        board_drc_options: DrcBoardOptions | None = None,
        board_path: str | None = None,
        use_text_bbox: bool = True,
    ) -> DrcScene:
        if use_repoured_copper:
            from altium_monkey.pour._outline import is_active_signal_pour
            from altium_monkey.pour._solid import repour_into_drc_scene

            active_polys = frozenset(
                idx
                for idx, poly in enumerate(pcbdoc.polygons)
                if is_active_signal_pour(poly)
            )
            if active_polys:
                view = Fab(pcbdoc).view()
                draw_obj = getattr(view, "_draw", None)
                if draw_obj is not None and hasattr(draw_obj, "_skip_polygon_indices"):
                    draw_obj._skip_polygon_indices = active_polys
                scene = cls.from_fab_view(
                    pcbdoc,
                    view,
                    include_planes=include_planes,
                    skip_polygon_indices=active_polys,
                    include_keepouts=include_keepouts,
                    include_overlay=include_overlay,
                    use_repoured_copper=True,
                    board_drc_options=board_drc_options,
                    board_path=board_path,
                    use_text_bbox=False,
                )
                repour_into_drc_scene(pcbdoc, view, scene)
                if use_text_bbox:
                    from ._text_bbox import replace_scene_texts_with_bboxes

                    replace_scene_texts_with_bboxes(
                        pcbdoc,
                        view,
                        scene,
                        board_path=board_path,
                        include_overlay=include_overlay and has_enabled_boc_rule(pcbdoc),
                    )
                return scene
        view = Fab(pcbdoc).view()
        return cls.from_fab_view(
            pcbdoc,
            view,
            include_planes=include_planes,
            include_keepouts=include_keepouts,
            include_overlay=include_overlay,
            use_repoured_copper=use_repoured_copper,
            board_drc_options=board_drc_options,
            board_path=board_path,
            use_text_bbox=use_text_bbox,
        )

    @classmethod
    def from_fab_view(
        cls,
        pcbdoc: AltiumPcbDoc,
        view: FabView,
        *,
        include_planes: bool = True,
        target_layer_keys: Collection[str] | None = None,
        skip_polygon_indices: Collection[int] | None = None,
        prepare_geoms: bool = True,
        include_keepouts: bool = False,
        include_overlay: bool = True,
        use_repoured_copper: bool = False,
        board_drc_options: DrcBoardOptions | None = None,
        board_path: str | None = None,
        use_text_bbox: bool = False,
    ) -> DrcScene:
        ctx = _SceneLookup.from_pcbdoc(pcbdoc)
        copper_rows = [row for row in view.layers() if row.role == "conductor"]
        copper_rows.sort(
            key=lambda row: (
                row.copper_index if isinstance(row.copper_index, int) else 10**9
            )
        )
        layer_order = [row.key for row in copper_rows]
        holes = _build_holes(view, ctx, layer_order)
        layers = _build_layers(
            view,
            copper_rows,
            ctx,
            holes,
            include_planes=include_planes,
            target_layer_keys=frozenset(target_layer_keys)
            if target_layer_keys is not None
            else None,
            skip_polygon_indices=frozenset(skip_polygon_indices)
            if skip_polygon_indices is not None
            else None,
            prepare_geoms=prepare_geoms,
            use_text_bbox=use_text_bbox,
            board_path=board_path,
        )
        from ._board_outline import (
            build_board_cutouts_for_clearance,
            build_board_edges_from_pcbdoc,
            select_active_silk_rows,
        )

        board_edges = build_board_edges_from_pcbdoc(pcbdoc, view)
        board_cutouts = build_board_cutouts_for_clearance(
            pcbdoc, ctx, prepare_geoms=prepare_geoms
        )
        overlay_items: tuple[DrcCopperItem, ...] = ()
        if include_overlay and has_enabled_boc_rule(pcbdoc):
            silk_rows = select_active_silk_rows(pcbdoc, view)
            if silk_rows:
                silk_scenes = _build_layers(
                    view,
                    silk_rows,
                    ctx,
                    [],
                    include_planes=False,
                    target_layer_keys=None,
                    skip_polygon_indices=None,
                    prepare_geoms=prepare_geoms,
                    use_text_bbox=use_text_bbox,
                    board_path=board_path,
                )
                overlay_items = tuple(
                    item for lyr in silk_scenes for item in lyr.copper
                )
        polygons = _build_polygon_states(
            pcbdoc, ctx, use_repoured_copper=use_repoured_copper
        )
        scene = cls(
            pcbdoc=pcbdoc,
            layers=tuple(layers),
            holes=tuple(holes),
            board_edges=tuple(board_edges),
            polygons=tuple(polygons),
            diff_pair_by_net=ctx.diff_pair_by_net,
            lookup=ctx,
            overlay_items=overlay_items,
            board_cutouts=board_cutouts,
            board_drc_options=board_drc_options,
        )
        if include_keepouts:
            _attach_layer_keepouts(pcbdoc, scene)
        return scene

    def net_relationship(
        self, net_a: str | None, net_b: str | None
    ) -> ManufacturingRuleNetRelationship:
        if net_a is not None and net_b is not None:
            if _ascii_fold(net_a) == _ascii_fold(net_b):
                return "same_net"
            pa = self._diff_pair_by_net.get(_ascii_fold(net_a))
            pb = self._diff_pair_by_net.get(_ascii_fold(net_b))
            if pa is not None and pb is not None:
                if _ascii_fold(pa) == _ascii_fold(pb):
                    return "same_diff_pair"
                return "different_diff_pairs"
        return "different_nets"


class _SceneLookup:
    """Precomputed board lookup tables for fast ManufacturingRuleQuery assembly."""

    def __init__(self, pcbdoc: AltiumPcbDoc) -> None:
        self.pcbdoc = pcbdoc
        board = getattr(pcbdoc, "board", None)
        self.board_unit: ManufacturingRuleBoardUnit = (
            "imperial" if getattr(board, "display_unit", 1) == 1 else "metric"
        )
        self.board_origin_mils: tuple[float, float] = (
            (
                float(getattr(board, "origin_x", 0.0)),
                float(getattr(board, "origin_y", 0.0)),
            )
            if board is not None
            else (0.0, 0.0)
        )
        self.net_tie_components = _collect_net_tie_components(pcbdoc)
        self.net_tie_allowed_nets = _collect_net_tie_allowed_nets(
            pcbdoc, self.net_tie_components
        )
        self.polygon_nets_by_index = _collect_polygon_nets(pcbdoc)
        self.diff_pair_by_net = _collect_diff_pairs(pcbdoc)
        self.net_class_authority, self.net_classes_by_net = _index_classes(
            pcbdoc, PcbNetClassKind.NET
        )
        self.comp_class_authority, self.comp_classes_by_desig = _index_classes(
            pcbdoc, PcbNetClassKind.COMPONENT
        )
        self.pad_class_authority, self.pad_classes_by_name = _index_classes(
            pcbdoc, PcbNetClassKind.PAD
        )
        self.poly_class_authority, self.poly_classes_by_name = _index_classes(
            pcbdoc, PcbNetClassKind.POLYGON
        )
        self.diff_pair_class_authority, self.diff_pair_classes_by_name = _index_classes(
            pcbdoc, PcbNetClassKind.DIFF_PAIR
        )
        self.layer_class_authority, self.layer_classes_by_layer = _index_classes(
            pcbdoc, PcbNetClassKind.LAYER
        )
        self.stitching_union_ids, self.union_names_by_id = _index_unions(pcbdoc)
        self.rooms = _collect_rooms(pcbdoc)
        seen_poly_names: set[str] = set()
        dedup_poly_names: list[str] = []
        for p in pcbdoc.polygons:
            pname = str(getattr(p, "name", "") or "").strip()
            if pname and _ascii_fold(pname) not in seen_poly_names:
                seen_poly_names.add(_ascii_fold(pname))
                dedup_poly_names.append(pname)
        self.polygon_names = tuple(dedup_poly_names)
        self._query_cache: dict[
            tuple[str, int, ManufacturingRuleObjectKind, str], ManufacturingRuleQuery
        ] = {}
        self._layer_class_cache: dict[
            tuple[
                str, ManufacturingRuleCopperLayer, ManufacturingRuleLayerPosition | None
            ],
            tuple[str, ...],
        ] = {}

    @classmethod
    def from_pcbdoc(cls, pcbdoc: AltiumPcbDoc) -> _SceneLookup:
        return cls(pcbdoc)

    def layer_class_names(
        self,
        layer_name: str,
        copper_layer: ManufacturingRuleCopperLayer,
        layer_pos: ManufacturingRuleLayerPosition | None,
    ) -> tuple[str, ...]:
        ckey = (layer_name, copper_layer, layer_pos)
        cached = self._layer_class_cache.get(ckey)
        if cached is not None:
            return cached
        names = list(self.layer_classes_by_layer.get(_ascii_fold(layer_name), ()))
        seen = {_ascii_fold(n) for n in names}

        def _add(label: str) -> None:
            k = _ascii_fold(label)
            if k not in seen:
                seen.add(k)
                names.append(label)

        _add("All Layers")
        if copper_layer in {"signal", "plane", "multi_layer"}:
            _add("Electrical Layers")
        if copper_layer == "signal":
            _add("Signal Layers")
        elif copper_layer == "plane":
            _add("Internal Plane Layers")
        if layer_pos in {"top", "bottom"}:
            _add("Component Layers")
        elif layer_pos == "silkscreen":
            _add("Overlay Layers")
        result = tuple(names)
        self._layer_class_cache[ckey] = result
        return result

    def keepout_query(
        self,
        layer_name: str,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        layer_pos = _infer_layer_position(layer_name)
        bounds_mils = (
            (
                bounds_nm[0] / 25_400.0,
                bounds_nm[1] / 25_400.0,
                bounds_nm[2] / 25_400.0,
                bounds_nm[3] / 25_400.0,
            )
            if bounds_nm is not None
            else None
        )
        within_rooms, touches_rooms = self.room_facts(None, bounds_mils)
        return ManufacturingRuleQuery(
            object_kind="track",
            net_name=None,
            in_any_net=False,
            layer_name=layer_name,
            layer_position=layer_pos,
            layer_class_names=self.layer_class_names(layer_name, "signal", layer_pos),
            net_class_names=(),
            net_class_authority_names=self.net_class_authority,
            component_ownership_exact=True,
            in_component=False,
            component_designator=None,
            component_footprint=None,
            component_class_names=(),
            component_class_authority_names=self.comp_class_authority,
            pad_class_names=(),
            pad_class_authority_names=self.pad_class_authority,
            polygon_class_names=(),
            copper_layer="signal",
            in_polygon=False,
            keepout=True,
            is_board_cutout=False,
            union_names=(),
            bounding_rectangle_mils=bounds_mils,
            differential_pair_known=True,
            differential_pair_name=None,
            differential_pair_class_names=(),
            within_rooms=within_rooms,
            touches_rooms=touches_rooms,
            width_source_units=0,
            board_unit=self.board_unit,
            board_origin_mils=self.board_origin_mils,
        )

    def query_for_source(
        self,
        source: tuple[str, int] | None,
        object_kind: ManufacturingRuleObjectKind,
        layer_name: str,
        net_name: str | None,
        component_desig: str | None,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        if source is not None:
            if source[0] == "polygon":
                return self._build_from_source(
                    source,
                    object_kind,
                    layer_name,
                    net_name,
                    component_desig,
                    bounds_nm,
                )
            cache_key = (source[0], source[1], object_kind, layer_name)
            cached = self._query_cache.get(cache_key)
            if cached is not None:
                return cached
            built = self._build_from_source(
                source, object_kind, layer_name, net_name, component_desig, bounds_nm
            )
            self._query_cache[cache_key] = built
            return built
        return self._fallback_query(
            object_kind, layer_name, net_name, component_desig, bounds_nm
        )

    def diff_pair_facts(
        self, net_name: str | None
    ) -> tuple[str | None, tuple[str, ...]]:
        if net_name is None:
            return None, ()
        dp_name = self.diff_pair_by_net.get(_ascii_fold(net_name))
        if dp_name is None:
            return None, ()
        dp_classes = self.diff_pair_classes_by_name.get(_ascii_fold(dp_name), ())
        return dp_name, dp_classes

    def room_facts(
        self,
        location_mils: tuple[float, float] | None,
        bounds_mils: tuple[float, float, float, float] | None,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        if not self.rooms:
            return (), ()
        within: list[str] = []
        touches: list[str] = []
        if location_mils is not None:
            px, py = location_mils
            pt: Point | None = None
            for name, poly, rbounds in self.rooms:
                if (
                    px < rbounds[0]
                    or px > rbounds[2]
                    or py < rbounds[1]
                    or py > rbounds[3]
                ):
                    continue
                if pt is None:
                    pt = Point(px, py)
                if poly.covers(pt):
                    within.append(name)
                    touches.append(name)
        elif bounds_mils is not None:
            bx0, by0, bx1, by1 = bounds_mils
            rect: Polygon | None = None
            for name, poly, rbounds in self.rooms:
                if (
                    bx1 < rbounds[0]
                    or bx0 > rbounds[2]
                    or by1 < rbounds[1]
                    or by0 > rbounds[3]
                ):
                    continue
                if rect is None:
                    rect = box(bx0, by0, bx1, by1)
                if poly.covers(rect):
                    within.append(name)
                    touches.append(name)
                elif poly.intersects(rect):
                    touches.append(name)
        return tuple(within), tuple(touches)

    def _polygon_child_query(
        self,
        poly_idx: int,
        object_kind: ManufacturingRuleObjectKind,
        layer_name: str,
        net_name: str | None,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        poly = self.pcbdoc.polygons[poly_idx]
        poly_name = str(getattr(poly, "name", "") or "").strip() or None
        poly_classes = (
            self.poly_classes_by_name.get(_ascii_fold(poly_name), ())
            if poly_name is not None
            else ()
        )
        base = self._fallback_query(object_kind, layer_name, net_name, None, bounds_nm)
        return replace(
            base,
            in_polygon=True,
            polygon_owner_name=poly_name,
            polygon_class_names=poly_classes,
        )

    def _fallback_query(
        self,
        object_kind: ManufacturingRuleObjectKind,
        layer_name: str,
        net_name: str | None,
        component_desig: str | None,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        net_classes = (
            self.net_classes_by_net.get(_ascii_fold(net_name), ())
            if net_name is not None
            else ()
        )
        comp_classes = (
            self.comp_classes_by_desig.get(_ascii_fold(component_desig), ())
            if component_desig is not None
            else ()
        )
        dp_name, dp_classes = self.diff_pair_facts(net_name)
        copper_layer: ManufacturingRuleCopperLayer = (
            "multi_layer" if object_kind in {"via", "th_pad"} else "signal"
        )
        layer_pos = _infer_layer_position(layer_name)
        bounds_mils = (
            (
                bounds_nm[0] / 25_400.0,
                bounds_nm[1] / 25_400.0,
                bounds_nm[2] / 25_400.0,
                bounds_nm[3] / 25_400.0,
            )
            if bounds_nm is not None
            else None
        )
        within_rooms, touches_rooms = self.room_facts(None, bounds_mils)
        return ManufacturingRuleQuery(
            object_kind=object_kind,
            net_name=net_name,
            in_any_net=net_name is not None,
            layer_name=layer_name,
            layer_position=layer_pos,
            layer_class_names=self.layer_class_names(
                layer_name, copper_layer, layer_pos
            ),
            net_class_names=net_classes,
            net_class_authority_names=self.net_class_authority,
            component_ownership_exact=True,
            in_component=component_desig is not None,
            component_designator=component_desig,
            component_class_names=comp_classes,
            component_class_authority_names=self.comp_class_authority,
            pad_class_names=(),
            pad_class_authority_names=self.pad_class_authority,
            polygon_class_names=(),
            copper_layer=copper_layer,
            in_polygon=False,
            keepout=False,
            is_board_cutout=False,
            union_names=(),
            bounding_rectangle_mils=bounds_mils,
            differential_pair_known=True,
            differential_pair_name=dp_name,
            differential_pair_class_names=dp_classes,
            within_rooms=within_rooms,
            touches_rooms=touches_rooms,
            board_unit=self.board_unit,
            board_origin_mils=self.board_origin_mils,
        )

    def _pad_collection_facts(
        self, prim: object, desig: str | None
    ) -> _PrimitiveCollectionFacts:
        raw_desig = str(getattr(prim, "designator", "") or "").strip()
        pad_desig = raw_desig or None
        owner_prefix = desig if desig is not None else "Free"
        pad_name = f"{owner_prefix}-{raw_desig}" if raw_desig else None
        pad_classes = (
            self.pad_classes_by_name.get(_ascii_fold(pad_name), ())
            if pad_name is not None
            else ()
        )
        hole_units = int(getattr(prim, "hole_size", 0))
        pad_plated = (
            bool(getattr(prim, "is_plated", True)) if hole_units > 0 else None
        )
        hole_shape = (
            _primitive_hole_shape(prim, "pad")
            if isinstance(prim, AltiumPcbPad)
            else None
        )
        pad_geom = (
            _pad_rule_geometry(prim) if isinstance(prim, AltiumPcbPad) else None
        )
        drill_pairs = _pad_drill_pair_labels(self.pcbdoc, hole_units)
        fab_tp_top = bool(
            getattr(
                prim,
                "is_test_fab_top",
                getattr(prim, "is_fab_test_point_top", False),
            )
        )
        fab_tp_bot = bool(
            getattr(
                prim,
                "is_test_fab_bottom",
                getattr(prim, "is_fab_test_point_bottom", False),
            )
        )
        assy_tp_top = bool(getattr(prim, "is_assy_test_point_top", False))
        assy_tp_bot = bool(getattr(prim, "is_assy_test_point_bottom", False))
        tp_top = (
            fab_tp_top or assy_tp_top or bool(getattr(prim, "is_test_top", False))
        )
        tp_bot = (
            fab_tp_bot
            or assy_tp_bot
            or bool(getattr(prim, "is_test_bottom", False))
        )
        loc_mils = (
            float(getattr(prim, "x", 0)) / 10_000.0,
            float(getattr(prim, "y", 0)) / 10_000.0,
        )
        return _PrimitiveCollectionFacts(
            pad_name=pad_name,
            pad_desig=pad_desig,
            pad_classes=pad_classes,
            pad_plated=pad_plated,
            pad_geom=pad_geom,
            hole_units=hole_units,
            hole_shape=hole_shape,
            loc_mils=loc_mils,
            drill_pairs=drill_pairs,
            fab_tp_top=fab_tp_top,
            fab_tp_bot=fab_tp_bot,
            assy_tp_top=assy_tp_top,
            assy_tp_bot=assy_tp_bot,
            tp_top=tp_top,
            tp_bot=tp_bot,
        )

    def _via_collection_facts(
        self, prim: object, uid: int | None
    ) -> _PrimitiveCollectionFacts:
        hole_units = int(getattr(prim, "hole_size", 0))
        via_diam = int(getattr(prim, "diameter", 0))
        hole_shape = None
        via_kind: ManufacturingRuleViaKind | None = None
        if isinstance(prim, AltiumPcbVia):
            hole_shape = _primitive_hole_shape(prim, "via")
            via_kind, drill_pairs = _via_span_facts(self.pcbdoc, prim)
        else:
            drill_pairs = ()
        is_stitching = uid is not None and uid in self.stitching_union_ids
        fab_tp_top = bool(getattr(prim, "is_test_fab_top", False))
        fab_tp_bot = bool(getattr(prim, "is_test_fab_bottom", False))
        assy_tp_top = bool(getattr(prim, "is_assy_testpoint_top", False))
        assy_tp_bot = bool(getattr(prim, "is_assy_testpoint_bottom", False))
        loc_mils = (
            float(getattr(prim, "x", 0)) / 10_000.0,
            float(getattr(prim, "y", 0)) / 10_000.0,
        )
        return _PrimitiveCollectionFacts(
            hole_units=hole_units,
            via_diam=via_diam,
            hole_shape=hole_shape,
            loc_mils=loc_mils,
            drill_pairs=drill_pairs,
            is_stitching=is_stitching,
            via_kind=via_kind,
            fab_tp_top=fab_tp_top,
            fab_tp_bot=fab_tp_bot,
            assy_tp_top=assy_tp_top,
            assy_tp_bot=assy_tp_bot,
            tp_top=fab_tp_top or assy_tp_top,
            tp_bot=fab_tp_bot or assy_tp_bot,
        )

    def _collection_facts(
        self,
        collection: str,
        prim: object,
        desig: str | None,
        uid: int | None,
    ) -> _PrimitiveCollectionFacts:
        if collection == "pad":
            return self._pad_collection_facts(prim, desig)
        if collection == "via":
            return self._via_collection_facts(prim, uid)
        if collection in {"track", "arc"}:
            return _PrimitiveCollectionFacts(
                width_units=int(getattr(prim, "width", 0))
            )
        if collection in {"region", "shapebased_region"}:
            return _PrimitiveCollectionFacts(
                is_board_cutout=self.pcbdoc._is_board_cutout_region(prim)
            )
        return _PrimitiveCollectionFacts()

    def _build_from_source(
        self,
        source: tuple[str, int],
        object_kind: ManufacturingRuleObjectKind,
        layer_name: str,
        net_name: str | None,
        component_desig: str | None,
        bounds_nm: tuple[float, float, float, float] | None = None,
    ) -> ManufacturingRuleQuery:
        collection, index = source
        if collection == "polygon" and 0 <= index < len(self.pcbdoc.polygons):
            return self._polygon_child_query(
                index, object_kind, layer_name, net_name, bounds_nm
            )
        prim = _lookup_primitive(self.pcbdoc, collection, index)
        if prim is None:
            return self._fallback_query(
                object_kind, layer_name, net_name, component_desig, bounds_nm
            )

        comp_idx = getattr(prim, "component_index", getattr(prim, "component", -1))
        comp = (
            self.pcbdoc.components[comp_idx]
            if isinstance(comp_idx, int) and 0 <= comp_idx < len(self.pcbdoc.components)
            else None
        )
        desig = (
            getattr(comp, "designator", None) if comp is not None else component_desig
        )
        if isinstance(desig, str) and not desig.strip():
            desig = None
        footprint = getattr(comp, "footprint", None) if comp is not None else None
        if isinstance(footprint, str) and not footprint.strip():
            footprint = None
        in_comp = comp is not None or desig is not None

        poly_idx = getattr(prim, "polygon_index", getattr(prim, "polygon", -1))
        in_poly = isinstance(poly_idx, int) and 0 <= poly_idx < len(
            self.pcbdoc.polygons
        )
        poly_owner = (
            self.pcbdoc.polygons[poly_idx].name
            if in_poly and self.pcbdoc.polygons[poly_idx].name.strip()
            else None
        )
        poly_classes = (
            self.poly_classes_by_name.get(_ascii_fold(poly_owner), ())
            if poly_owner is not None
            else ()
        )
        net_classes = (
            self.net_classes_by_net.get(_ascii_fold(net_name), ())
            if net_name is not None
            else ()
        )
        comp_classes = (
            self.comp_classes_by_desig.get(_ascii_fold(desig), ())
            if desig is not None
            else ()
        )

        raw_union = getattr(prim, "native_union_index", getattr(prim, "union_index", 0))
        uid = (
            int(raw_union)
            if isinstance(raw_union, int) and raw_union not in {0, 0xFFFFFFFF}
            else None
        )
        union_names = self.union_names_by_id.get(uid, ()) if uid is not None else ()
        facts = self._collection_facts(collection, prim, desig, uid)

        bounds_mils = (
            (
                bounds_nm[0] / 25_400.0,
                bounds_nm[1] / 25_400.0,
                bounds_nm[2] / 25_400.0,
                bounds_nm[3] / 25_400.0,
            )
            if bounds_nm is not None
            else None
        )
        copper_layer: ManufacturingRuleCopperLayer = _copper_layer_of(prim, collection)
        layer_pos = _resolve_primitive_layer_position(prim, layer_name, copper_layer)
        layer_classes = self.layer_class_names(layer_name, copper_layer, layer_pos)

        dp_name, dp_classes = self.diff_pair_facts(net_name)
        room_bounds_mils = _resolve_room_bounds_mils(collection, prim, bounds_mils)
        within_rooms, touches_rooms = self.room_facts(facts.loc_mils, room_bounds_mils)
        return ManufacturingRuleQuery(
            object_kind=object_kind,
            locked=bool(getattr(prim, "is_locked", False)),
            testpoint_top=facts.tp_top,
            testpoint_bottom=facts.tp_bot,
            net_name=net_name,
            in_any_net=net_name is not None,
            layer_name=layer_name,
            layer_position=layer_pos,
            layer_class_names=layer_classes,
            net_class_names=net_classes,
            net_class_authority_names=self.net_class_authority,
            component_ownership_exact=True,
            in_component=in_comp,
            component_designator=desig,
            component_footprint=footprint,
            component_class_names=comp_classes,
            component_class_authority_names=self.comp_class_authority,
            pad_class_names=facts.pad_classes,
            pad_class_authority_names=self.pad_class_authority,
            polygon_class_names=poly_classes,
            pad_name=facts.pad_name,
            pad_designator=facts.pad_desig,
            pad_plated=facts.pad_plated,
            pad_geometry=cast(Any, facts.pad_geom),
            copper_layer=copper_layer,
            in_polygon=in_poly,
            polygon_owner_name=poly_owner if in_poly else None,
            keepout=bool(getattr(prim, "is_keepout", False)),
            is_board_cutout=facts.is_board_cutout,
            is_stitching_via=facts.is_stitching,
            via_kind=facts.via_kind,
            drill_layer_pairs=facts.drill_pairs,
            union_names=union_names,
            fab_testpoint_top=facts.fab_tp_top,
            fab_testpoint_bottom=facts.fab_tp_bot,
            assy_testpoint_top=facts.assy_tp_top,
            assy_testpoint_bottom=facts.assy_tp_bot,
            location_mils=facts.loc_mils,
            bounding_rectangle_mils=bounds_mils,
            differential_pair_known=True,
            differential_pair_name=dp_name,
            differential_pair_class_names=dp_classes,
            within_rooms=within_rooms,
            touches_rooms=touches_rooms,
            hole_source_units=facts.hole_units,
            via_diameter_source_units=facts.via_diam,
            hole_shape=cast(Any, facts.hole_shape),
            width_source_units=facts.width_units,
            board_unit=self.board_unit,
            board_origin_mils=self.board_origin_mils,
        )


def _net_index_of_source(
    pcbdoc: AltiumPcbDoc, source: tuple[str, int] | None
) -> int | None:
    if source is None:
        return None
    if source[0] == "polygon":
        if 0 <= source[1] < len(pcbdoc.polygons):
            raw_pnet = getattr(pcbdoc.polygons[source[1]], "net", None)
            if isinstance(raw_pnet, int) and 0 <= raw_pnet < len(pcbdoc.nets):
                return raw_pnet
        return None
    prim = _lookup_primitive(pcbdoc, source[0], source[1])
    if prim is None:
        return None
    raw = getattr(prim, "net_index", getattr(prim, "net", None))
    if isinstance(raw, int) and 0 <= raw < len(pcbdoc.nets):
        return raw
    return None


def _component_index_of_source(
    pcbdoc: AltiumPcbDoc, source: tuple[str, int] | None
) -> int | None:
    if source is None:
        return None
    prim = _lookup_primitive(pcbdoc, source[0], source[1])
    if prim is None:
        return None
    raw = getattr(prim, "component_index", None)
    if isinstance(raw, int) and 0 <= raw < len(pcbdoc.components):
        return raw
    return None


def _polygon_owner_of_source(
    pcbdoc: AltiumPcbDoc, source: tuple[str, int] | None
) -> int | None:
    if source is None:
        return None
    if source[0] == "polygon":
        return source[1] if 0 <= source[1] < len(pcbdoc.polygons) else None
    prim = _lookup_primitive(pcbdoc, source[0], source[1])
    if prim is None:
        return None
    raw = getattr(prim, "polygon_index", None)
    if isinstance(raw, int) and 0 <= raw < len(pcbdoc.polygons):
        return raw
    return None


def _lookup_primitive(
    pcbdoc: AltiumPcbDoc, collection: str, index: int
) -> object | None:
    if index < 0:
        return None
    seq: object | None
    if collection == "track":
        seq = pcbdoc.tracks
    elif collection == "pad":
        seq = pcbdoc.pads
    elif collection == "via":
        seq = pcbdoc.vias
    elif collection == "arc":
        seq = pcbdoc.arcs
    elif collection == "shapebased_region":
        seq = getattr(pcbdoc, "shapebased_regions", None) or pcbdoc.regions
    elif collection == "region":
        seq = pcbdoc.regions
    elif collection == "fill":
        seq = pcbdoc.fills
    elif collection == "text":
        seq = pcbdoc.texts
    else:
        return None
    if isinstance(seq, (list, tuple)) and index < len(seq):
        return seq[index]
    return None


def _copper_layer_of(prim: object, collection: str) -> ManufacturingRuleCopperLayer:
    if collection == "via":
        return "multi_layer"
    raw = getattr(prim, "layer", None)
    if raw is not None and int(raw) == int(PcbLayer.MULTI_LAYER):
        return "multi_layer"
    state_fn = getattr(prim, "layer_state", None)
    if callable(state_fn):
        try:
            state: Any = state_fn()
            family = state.ref.family
            if family == PcbLayerFamily.INTERNAL_PLANE:
                return "plane"
            if family == PcbLayerFamily.SIGNAL:
                return "signal"
            return "non_copper"
        except Exception:
            pass
    return "signal"


def _collect_net_tie_components(pcbdoc: AltiumPcbDoc) -> set[int]:
    ties: set[int] = set()
    for idx, comp in enumerate(pcbdoc.components):
        kind = getattr(comp, "component_kind", None)
        if isinstance(kind, int) and kind in {3, 4}:
            ties.add(idx)
    return ties


def _collect_net_tie_allowed_nets(
    pcbdoc: AltiumPcbDoc, net_ties: set[int]
) -> dict[int, frozenset[str]]:
    """Map each Net-Tie component index to all folded net names attached to its pads."""
    if not net_ties:
        return {}
    by_comp: dict[int, set[str]] = {cidx: set() for cidx in net_ties}
    nets = pcbdoc.nets
    for pad in pcbdoc.pads:
        cidx = getattr(pad, "component_index", getattr(pad, "component", -1))
        if not isinstance(cidx, int) or cidx not in by_comp:
            continue
        nidx = getattr(pad, "net_index", getattr(pad, "net", -1))
        if isinstance(nidx, int) and 0 <= nidx < len(nets):
            nname = str(getattr(nets[nidx], "name", "") or "").strip()
            if nname:
                by_comp[cidx].add(_ascii_fold(nname))
    return {k: frozenset(v) for k, v in by_comp.items()}


def _collect_polygon_nets(
    pcbdoc: AltiumPcbDoc,
) -> dict[int, tuple[str | None, int | None]]:
    """Map Polygons6 record index -> `(net_name, net_index)` for DRC child inheritance."""
    out: dict[int, tuple[str | None, int | None]] = {}
    nets = pcbdoc.nets
    for idx, poly in enumerate(pcbdoc.polygons):
        nidx = getattr(poly, "net", None)
        if isinstance(nidx, int) and 0 <= nidx < len(nets):
            name = str(getattr(nets[nidx], "name", "") or "").strip() or None
            if name is not None:
                out[idx] = (name, nidx)
    return out


def _arc_spec_from_pcb_arc(arc: object) -> ArcSpec | None:
    cx = float(getattr(arc, "center_x", 0)) * 2.54
    cy = float(getattr(arc, "center_y", 0)) * 2.54
    radius = float(getattr(arc, "radius", 0)) * 2.54
    half_w = max(float(getattr(arc, "width", 0)) * 2.54 * 0.5, 0.0)
    if radius <= 1.0:
        return None
    start_deg = float(getattr(arc, "start_angle", 0.0))
    end_deg = float(getattr(arc, "end_angle", 360.0))
    sweep_deg = (end_deg - start_deg) % 360.0
    if sweep_deg <= 1e-6:
        sweep_deg = 360.0
    return ArcSpec(
        cx,
        cy,
        radius,
        math.radians(start_deg),
        math.radians(sweep_deg),
        half_w,
    )


def _seg_spec_from_pcb_track(track: object) -> SegSpec:
    x1 = float(getattr(track, "start_x", getattr(track, "x1", 0))) * 2.54
    y1 = float(getattr(track, "start_y", getattr(track, "y1", 0))) * 2.54
    x2 = float(getattr(track, "end_x", getattr(track, "x2", 0))) * 2.54
    y2 = float(getattr(track, "end_y", getattr(track, "y2", 0))) * 2.54
    half_w = max(float(getattr(track, "width", 0)) * 2.54 * 0.5, 0.0)
    return SegSpec(x1, y1, x2, y2, half_w)


def _attach_layer_keepouts(pcbdoc: AltiumPcbDoc, scene: DrcScene) -> None:
    """Populate `layer.keepouts` / `layer.keepout_tree` on each non-plane layer."""
    from altium_monkey.pour._outline import collect_copper_keepouts

    from ._board_outline import board_cutout_source_set

    by_layer = collect_copper_keepouts(pcbdoc, scene, require_copper_bit=False)
    cutout_sources = board_cutout_source_set(pcbdoc)
    for layer in scene.layers:
        if layer.is_plane:
            continue
        obstacles = by_layer.get(layer.key, ())
        if not obstacles:
            continue
        items: list[DrcCopperItem] = []
        for idx, obs in enumerate(obstacles):
            if obs.source is not None and obs.source in cutout_sources:
                continue
            c_obj: ClearanceObjectKind = obs.clearance_obj or "Region"
            src = obs.source
            item_id = f"{src[0]}.{src[1]}" if src is not None else f"keepout.{idx}"
            ncoords = int(shapely.get_num_coordinates(obs.geometry))
            if ncoords > 32:
                shapely.prepare(obs.geometry)
            ko_arc: ArcSpec | None = None
            ko_seg: SegSpec | None = None
            if src is not None:
                coll, sidx = src
                if coll == "arc" and 0 <= sidx < len(pcbdoc.arcs):
                    ko_arc = _arc_spec_from_pcb_arc(pcbdoc.arcs[sidx])
                elif coll == "track" and 0 <= sidx < len(pcbdoc.tracks):
                    ko_seg = _seg_spec_from_pcb_track(pcbdoc.tracks[sidx])
            comp_idx = _component_index_of_source(pcbdoc, src)
            net_tie_comps = (
                scene._lookup.net_tie_components
                if scene._lookup is not None
                else frozenset()
            )
            items.append(
                DrcCopperItem(
                    id=item_id,
                    layer_key=layer.key,
                    layer_name=layer.name,
                    copper_index=layer.copper_index,
                    net=None,
                    component=obs.rule_query.component_designator,
                    pin=None,
                    source=src,
                    clearance_obj=c_obj,
                    rule_query=obs.rule_query,
                    geometry=obs.geometry,
                    bounds=obs.bounds,
                    is_net_tie_member=(
                        comp_idx is not None and comp_idx in net_tie_comps
                    ),
                    polygon_owner_index=None,
                    net_index=None,
                    coord_count=ncoords,
                    is_keepout=True,
                    keepout_restrictions=obs.keepout_restrictions,
                    arc_spec=ko_arc,
                    seg_spec=ko_seg,
                    component_index=comp_idx,
                )
            )
        layer.keepouts = tuple(items)
        layer.keepout_tree = STRtree([it.geometry for it in items])


def _collect_diff_pairs(pcbdoc: AltiumPcbDoc) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for pair in pcbdoc.differential_pairs:
        for net_name in (pair.positive_net_name, pair.negative_net_name):
            if net_name:
                mapping.setdefault(_ascii_fold(net_name), pair.name)
    return mapping


def _parse_room_coord_mils(raw: str) -> float | None:
    text = raw.strip().lower()
    if not text:
        return None
    if text.endswith("mil"):
        try:
            return float(text[:-3].strip())
        except ValueError:
            return None
    if text.endswith("mm"):
        try:
            return float(text[:-2].strip()) / 0.0254
        except ValueError:
            return None
    if text.endswith("in"):
        try:
            return float(text[:-2].strip()) * 1000.0
        except ValueError:
            return None
    try:
        return float(text) / 10_000.0
    except ValueError:
        return None


def _collect_rooms(
    pcbdoc: AltiumPcbDoc,
) -> tuple[tuple[str, Polygon, tuple[float, float, float, float]], ...]:
    rooms: list[tuple[str, Polygon, tuple[float, float, float, float]]] = []
    for rule in pcbdoc.rules:
        if not isinstance(rule, AltiumRoomDefinitionRule):
            continue
        name = rule.name.strip()
        if not name or len(rule.outline_vertices) < 3:
            continue
        pts: list[tuple[float, float]] = []
        for v in rule.outline_vertices:
            vx = _parse_room_coord_mils(v.vx)
            vy = _parse_room_coord_mils(v.vy)
            if vx is not None and vy is not None:
                pts.append((vx, vy))
        if len(pts) >= 3:
            poly = Polygon(pts)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if isinstance(poly, Polygon) and not poly.is_empty:
                shapely.prepare(poly)
                rb = cast(tuple[float, float, float, float], poly.bounds)
                rooms.append((name, poly, rb))
    return tuple(rooms)


def _index_unions(
    pcbdoc: AltiumPcbDoc,
) -> tuple[set[int], dict[int, tuple[str, ...]]]:
    stitching: set[int] = set()
    names_by_id: dict[int, list[str]] = {}
    for rec in getattr(pcbdoc, "smart_unions", ()):
        props = getattr(rec, "properties", rec)
        if not isinstance(props, dict) and not hasattr(props, "get"):
            continue
        uid = 0
        raw_uid = getattr(rec, "union_index", None)
        if isinstance(raw_uid, int):
            uid = raw_uid
        else:
            raw_idx = (
                props.get("UNIONINDEX")
                or props.get("FUNIONINDEX")
                or props.get("INDEX")
            )
            try:
                uid = int(str(raw_idx).strip())
            except (TypeError, ValueError):
                continue
        if uid <= 0:
            continue
        utype = str(props.get("UNIONTYPE", "")).strip()
        if utype == "2":
            stitching.add(uid)
        uname = str(props.get("NAME", "")).strip()
        if uname:
            bucket = names_by_id.setdefault(uid, [])
            if uname not in bucket:
                bucket.append(uname)
    return stitching, {k: tuple(v) for k, v in names_by_id.items()}


def _layer_display_name(pcbdoc: AltiumPcbDoc, layer_ref: object) -> str:
    if layer_ref is None:
        return ""
    try:
        ctx = pcbdoc.layers
        found = ctx.resolve(layer_ref)  # type: ignore[arg-type]
        if found is not None and getattr(found, "name", None):
            return str(found.name)
    except Exception:
        pass
    name = getattr(layer_ref, "name", None)
    return str(name) if isinstance(name, str) else ""


def _pad_drill_pair_labels(pcbdoc: AltiumPcbDoc, hole_units: int) -> tuple[str, ...]:
    if hole_units <= 0:
        return ()
    return ("Top Layer - Bottom Layer", "Bottom Layer - Top Layer")


def _via_span_facts(
    pcbdoc: AltiumPcbDoc, via: AltiumPcbVia
) -> tuple[ManufacturingRuleViaKind, tuple[str, ...]]:
    start_name = ""
    end_name = ""
    is_top_bot = False
    try:
        s_ref = via.start_layer_ref()
        e_ref = via.end_layer_ref()
        start_name = _layer_display_name(pcbdoc, s_ref)
        end_name = _layer_display_name(pcbdoc, e_ref)
        s_leg = getattr(s_ref, "legacy_layer", None)
        e_leg = getattr(e_ref, "legacy_layer", None)
        if s_leg is not None and e_leg is not None:
            is_top_bot = {int(s_leg), int(e_leg)} == {
                int(PcbLayer.TOP),
                int(PcbLayer.BOTTOM),
            }
        else:
            sf = _ascii_fold(start_name)
            ef = _ascii_fold(end_name)
            is_top_bot = (
                sf in {"top", "top layer", "toplayer"}
                and ef in {"bottom", "bottom layer", "bottomlayer"}
            ) or (
                sf in {"bottom", "bottom layer", "bottomlayer"}
                and ef in {"top", "top layer", "toplayer"}
            )
    except Exception:
        s_legacy = int(getattr(via, "layer_start", 1) or 1)
        e_legacy = int(getattr(via, "layer_end", 32) or 32)
        is_top_bot = {s_legacy, e_legacy} == {1, 32}
        if is_top_bot:
            start_name, end_name = "Top Layer", "Bottom Layer"
    is_micro = int(getattr(via, "drill_layer_pair_type", 0) or 0) == 1
    kind: ManufacturingRuleViaKind = (
        "micro" if is_micro else ("thru" if is_top_bot else "buried")
    )
    pairs = (
        (f"{start_name} - {end_name}", f"{end_name} - {start_name}")
        if start_name and end_name
        else ()
    )
    return kind, pairs


def _index_classes(
    pcbdoc: AltiumPcbDoc, kind: PcbNetClassKind
) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]]]:
    all_names: list[str] = []
    seen_names: set[str] = set()
    superclasses: list[str] = []
    member_map: dict[str, list[str]] = {}
    for cls in pcbdoc.net_classes:
        if int(cls.kind) != int(kind):
            continue
        name = cls.name.strip()
        if not name:
            continue
        folded = _ascii_fold(name)
        if folded not in seen_names:
            seen_names.add(folded)
            all_names.append(name)
        if cls.super_class:
            superclasses.append(name)
            continue
        for member in cls.members:
            mf = _ascii_fold(member)
            bucket = member_map.setdefault(mf, [])
            if name not in bucket:
                bucket.append(name)
    final_map: dict[str, tuple[str, ...]] = {}
    for mf, names in member_map.items():
        merged = list(names)
        for sc in superclasses:
            if sc not in merged:
                merged.append(sc)
        final_map[mf] = tuple(merged)
    if superclasses:
        sc_tuple = tuple(superclasses)

        class _SuperclassMap(dict[str, tuple[str, ...]]):
            def get(  # type: ignore[override]
                self, key: str, default: tuple[str, ...] = ()
            ) -> tuple[str, ...]:
                if key in self:
                    return self[key]
                return sc_tuple

        return tuple(all_names), _SuperclassMap(final_map)
    return tuple(all_names), final_map


def _parse_source_id(raw_id: str) -> tuple[str, int] | None:
    if not raw_id or "." not in raw_id:
        return None
    head, tail = raw_id.rsplit(".", 1)
    if "/" in head:
        head = head.rsplit("/", 1)[1]
    if tail.isdigit():
        return (head, int(tail))
    return None


def _land_clearance_obj(
    land: PlacedLand,
) -> tuple[ClearanceObjectKind, ManufacturingRuleObjectKind]:
    if land.role == "via" or land.kind == "via_land":
        return "Via", "via"
    if land.role in {"plated_pad", "non_plated_pad"}:
        return "THPad", "th_pad"
    return "SMDPad", "smd_pad"


def _area_clearance_obj(
    area: PlacedArea,
) -> tuple[ClearanceObjectKind, ManufacturingRuleObjectKind]:
    if area.kind == "fill":
        return "Fill", "fill"
    if area.kind == "polygon_copper":
        return "Poly", "region"
    if area.kind in {"text_outline", "text_stroke"}:
        return "Text", "text"
    return "Region", "region"


def _stroke_clearance_obj(
    stroke: PlacedStroke,
) -> tuple[ClearanceObjectKind, ManufacturingRuleObjectKind]:
    if stroke.kind == "text_stroke":
        return "Text", "text"
    if stroke.center is not None:
        return "Arc", "arc"
    return "Track", "track"


def _inherit_polygon_net(
    ctx: _SceneLookup,
    src: tuple[str, int] | None,
    raw_net: str | None,
    poly_owner: int | None,
) -> tuple[str | None, int | None]:
    eff_net = raw_net
    eff_net_idx = _net_index_of_source(ctx.pcbdoc, src)
    if poly_owner is not None and (eff_net is None or eff_net_idx is None):
        inherited = ctx.polygon_nets_by_index.get(poly_owner)
        if inherited is not None:
            if eff_net is None:
                eff_net = inherited[0]
            if eff_net_idx is None:
                eff_net_idx = inherited[1]
    return eff_net, eff_net_idx


@dataclass(frozen=True)
class _PrimitiveCollectionFacts:
    pad_name: str | None = None
    pad_desig: str | None = None
    pad_classes: tuple[str, ...] = ()
    pad_plated: bool | None = None
    pad_geom: object = None
    hole_units: int | None = None
    via_diam: int | None = None
    hole_shape: object = None
    loc_mils: tuple[float, float] | None = None
    width_units: int | None = None
    drill_pairs: tuple[str, ...] | None = None
    is_stitching: bool | None = None
    via_kind: ManufacturingRuleViaKind | None = None
    is_board_cutout: bool | None = None
    fab_tp_top: bool | None = None
    fab_tp_bot: bool | None = None
    assy_tp_top: bool | None = None
    assy_tp_bot: bool | None = None
    tp_top: bool = False
    tp_bot: bool = False


def _resolve_primitive_layer_position(
    prim: object,
    layer_name: str,
    copper_layer: ManufacturingRuleCopperLayer,
) -> ManufacturingRuleLayerPosition:
    raw_layer = getattr(prim, "layer", None)
    layer_pos = _layer_id_position(int(raw_layer) if raw_layer is not None else None)
    if layer_pos is not None:
        return layer_pos
    inferred = _infer_layer_position(layer_name)
    if inferred is not None:
        return inferred
    if copper_layer == "multi_layer":
        return "multi_layer"
    if copper_layer == "signal":
        return "mid"
    return "other"


def _resolve_room_bounds_mils(
    collection: str,
    prim: object,
    bounds_mils: tuple[float, float, float, float] | None,
) -> tuple[float, float, float, float] | None:
    if collection != "track":
        return bounds_mils
    sx = float(getattr(prim, "start_x", 0)) / 10_000.0
    sy = float(getattr(prim, "start_y", 0)) / 10_000.0
    ex = float(getattr(prim, "end_x", 0)) / 10_000.0
    ey = float(getattr(prim, "end_y", 0)) / 10_000.0
    return (min(sx, ex), min(sy, ey), max(sx, ex), max(sy, ey))


def _prepare_drc_geometry(geom: BaseGeometry, prepare_geoms: bool) -> int:
    if not prepare_geoms:
        return 0
    ncoords = int(shapely.get_num_coordinates(geom))
    if ncoords > 32:
        shapely.prepare(geom)
    return ncoords


def _build_land_copper_item(
    item: PlacedLand,
    idx: int,
    *,
    key: str,
    name: str,
    copper_index: int | None,
    ctx: _SceneLookup,
    prepare_geoms: bool,
) -> DrcCopperItem | None:
    from altium_monkey.pour._solid import _pad_land_eclipsed_by_hole

    geom = _drc_shape_polygon(item.shape)
    if geom.is_empty:
        return None
    c_obj, o_kind = _land_clearance_obj(item)
    src = _parse_source_id(item.id)
    query_layer = "Multi-Layer" if c_obj in {"Via", "THPad"} else name
    query = ctx.query_for_source(src, o_kind, query_layer, item.net, item.component)
    ncoords = _prepare_drc_geometry(geom, prepare_geoms)
    disk_spec = (
        DiskSpec(item.shape.center[0], item.shape.center[1], item.shape.radius)
        if isinstance(item.shape, PlacedDisk) and item.shape.hole <= 0.0
        else None
    )
    seg_spec = (
        SegSpec(
            item.shape.start[0],
            item.shape.start[1],
            item.shape.end[0],
            item.shape.end[1],
            item.shape.radius,
        )
        if isinstance(item.shape, PlacedCapsule)
        else None
    )
    comp_idx = _component_index_of_source(ctx.pcbdoc, src)
    return DrcCopperItem(
        id=item.id or f"land.{idx}",
        layer_key=key,
        layer_name=name,
        copper_index=copper_index,
        net=item.net,
        component=item.component or query.component_designator,
        pin=item.pin,
        source=src,
        clearance_obj=c_obj,
        rule_query=query,
        geometry=geom,
        bounds=cast(tuple[float, float, float, float], geom.bounds),
        is_net_tie_member=(comp_idx is not None and comp_idx in ctx.net_tie_components),
        net_index=_net_index_of_source(ctx.pcbdoc, src),
        coord_count=ncoords,
        seg_spec=seg_spec,
        disk_spec=disk_spec,
        land_eclipsed_by_hole=(
            c_obj == "THPad" and _pad_land_eclipsed_by_hole(ctx.pcbdoc, src, name, key)
        ),
        component_index=comp_idx,
    )


def _build_stroke_copper_item(
    item: PlacedStroke,
    idx: int,
    *,
    key: str,
    name: str,
    copper_index: int | None,
    ctx: _SceneLookup,
    skip_polygon_indices: frozenset[int] | None,
    prepare_geoms: bool,
    use_text_bbox: bool,
) -> DrcCopperItem | None:
    from altium_monkey.drc._text_bbox import is_text_item_replaced

    if is_text_item_replaced(use_text_bbox, item.kind):
        return None
    src = _parse_source_id(item.id)
    poly_owner = _polygon_owner_of_source(ctx.pcbdoc, src)
    if (
        skip_polygon_indices is not None
        and poly_owner is not None
        and poly_owner in skip_polygon_indices
    ):
        return None
    seg = PlacedSegment(item.start, item.end, item.center, item.clockwise)
    geom = _drc_stroke_polygon((seg,), item.width, item.cap)
    if geom.is_empty:
        return None
    c_obj, o_kind = _stroke_clearance_obj(item)
    if poly_owner is not None and item.kind != "text_stroke":
        c_obj = "Poly"
    bounds_nm = cast(tuple[float, float, float, float], geom.bounds)
    eff_net, eff_net_idx = _inherit_polygon_net(ctx, src, item.net, poly_owner)
    query = ctx.query_for_source(src, o_kind, name, eff_net, None, bounds_nm)
    ncoords = _prepare_drc_geometry(geom, prepare_geoms)
    arc_spec, stroke_seg_spec = stroke_specs_for_drc(item)
    comp_idx = _component_index_of_source(ctx.pcbdoc, src)
    return DrcCopperItem(
        id=item.id or f"stroke.{idx}",
        layer_key=key,
        layer_name=name,
        copper_index=copper_index,
        net=eff_net,
        component=query.component_designator,
        pin=None,
        source=src,
        clearance_obj=c_obj,
        rule_query=query,
        geometry=geom,
        bounds=bounds_nm,
        is_net_tie_member=(comp_idx is not None and comp_idx in ctx.net_tie_components),
        polygon_owner_index=poly_owner,
        net_index=eff_net_idx,
        coord_count=ncoords,
        arc_spec=arc_spec,
        seg_spec=stroke_seg_spec,
        component_index=comp_idx,
    )


def _area_arc_and_disk_specs(
    item: PlacedArea,
    src: tuple[str, int] | None,
    pcbdoc: AltiumPcbDoc,
) -> tuple[ArcSpec | None, DiskSpec | None]:
    if isinstance(item.shape, PlacedDisk):
        if item.shape.hole > 0.0:
            mid_r = 0.5 * (item.shape.radius + item.shape.hole)
            half_w = 0.5 * (item.shape.radius - item.shape.hole)
            return (
                ArcSpec(
                    item.shape.center[0],
                    item.shape.center[1],
                    mid_r,
                    0.0,
                    math.tau,
                    half_w,
                ),
                None,
            )
        return (
            None,
            DiskSpec(item.shape.center[0], item.shape.center[1], item.shape.radius),
        )
    if src is not None and src[0] == "arc" and 0 <= src[1] < len(pcbdoc.arcs):
        return _arc_spec_from_pcb_arc(pcbdoc.arcs[src[1]]), None
    return None, None


def _build_area_copper_item(
    item: PlacedArea,
    idx: int,
    *,
    key: str,
    name: str,
    copper_index: int | None,
    ctx: _SceneLookup,
    skip_polygon_indices: frozenset[int] | None,
    prepare_geoms: bool,
    use_text_bbox: bool,
) -> DrcCopperItem | None:
    from altium_monkey.drc._text_bbox import is_text_item_replaced

    if is_text_item_replaced(use_text_bbox, item.kind):
        return None
    src = _parse_source_id(item.id)
    poly_owner = _polygon_owner_of_source(ctx.pcbdoc, src)
    if (
        skip_polygon_indices is not None
        and poly_owner is not None
        and poly_owner in skip_polygon_indices
    ):
        return None
    geom = _drc_shape_polygon(item.shape)
    if geom.is_empty:
        return None
    c_obj, o_kind = _area_clearance_obj(item)
    bounds_nm = cast(tuple[float, float, float, float], geom.bounds)
    eff_net, eff_net_idx = _inherit_polygon_net(ctx, src, item.net, poly_owner)
    query = ctx.query_for_source(src, o_kind, name, eff_net, None, bounds_nm)
    ncoords = _prepare_drc_geometry(geom, prepare_geoms)
    area_arc, area_disk = _area_arc_and_disk_specs(item, src, ctx.pcbdoc)
    comp_idx = _component_index_of_source(ctx.pcbdoc, src)
    return DrcCopperItem(
        id=item.id or f"area.{idx}",
        layer_key=key,
        layer_name=name,
        copper_index=copper_index,
        net=eff_net,
        component=query.component_designator,
        pin=None,
        source=src,
        clearance_obj=c_obj,
        rule_query=query,
        geometry=geom,
        bounds=bounds_nm,
        is_net_tie_member=(comp_idx is not None and comp_idx in ctx.net_tie_components),
        polygon_owner_index=poly_owner,
        net_index=eff_net_idx,
        coord_count=ncoords,
        arc_spec=area_arc,
        disk_spec=area_disk,
        component_index=comp_idx,
    )


def _build_layers(
    view: FabView,
    copper_rows: Sequence[object],
    ctx: _SceneLookup,
    holes: list[DrcHoleItem],
    *,
    include_planes: bool = True,
    target_layer_keys: frozenset[str] | None = None,
    skip_polygon_indices: frozenset[int] | None = None,
    prepare_geoms: bool = True,
    use_text_bbox: bool = False,
    board_path: str | None = None,
) -> list[DrcLayerScene]:
    designators: dict[str, str] = {
        f"component.{i}": str(c.designator)
        for i, c in enumerate(ctx.pcbdoc.components)
        if getattr(c, "designator", None)
    }
    holes_by_key: dict[str, list[int]] = {}
    for hi, hole in enumerate(holes):
        for span_key in hole.span_layer_keys:
            holes_by_key.setdefault(span_key, []).append(hi)
    from altium_monkey.drc._text_bbox import build_conductor_text_bboxes_by_layer

    text_bboxes_by_key = build_conductor_text_bboxes_by_layer(
        ctx.pcbdoc,
        ctx,
        copper_rows,
        view=view,
        use_text_bbox=use_text_bbox,
        include_planes=include_planes,
        target_layer_keys=target_layer_keys,
        board_path=board_path,
        prepare_geoms=prepare_geoms,
    )

    layers: list[DrcLayerScene] = []
    for row in copper_rows:
        key = str(getattr(row, "key"))
        name = str(getattr(row, "name"))
        raw_cidx = getattr(row, "copper_index", None)
        copper_index = raw_cidx if isinstance(raw_cidx, int) else None
        is_plane = (
            bool(getattr(row, "plane", False))
            or getattr(row, "polarity", None) == "negative"
        )
        hole_indices = tuple(holes_by_key.get(key, ()))
        skip_layer = (is_plane and not include_planes) or (
            target_layer_keys is not None and key not in target_layer_keys
        )
        if skip_layer:
            layers.append(
                DrcLayerScene(
                    key=key,
                    name=name,
                    copper_index=copper_index,
                    is_plane=is_plane,
                    copper=(),
                    copper_tree=None,
                    hole_indices=hole_indices,
                    hole_tree=None,
                )
            )
            continue
        hole_tree = (
            STRtree([holes[hi].geometry for hi in hole_indices])
            if hole_indices
            else None
        )
        placed = layer_items(view, key, designators)
        copper: list[DrcCopperItem] = []
        plane_antipads: set[tuple[str, int]] = set()
        for idx, item in enumerate(placed.items):
            if (
                is_plane
                and isinstance(item, PlacedArea)
                and item.kind == PLANE_CLEAR_KIND
            ):
                if item.function == "antipad":
                    clear_src = _parse_source_id(item.id)
                    if clear_src is not None:
                        plane_antipads.add(clear_src)
                continue
            built: DrcCopperItem | None = None
            if isinstance(item, PlacedLand):
                built = _build_land_copper_item(
                    item,
                    idx,
                    key=key,
                    name=name,
                    copper_index=copper_index,
                    ctx=ctx,
                    prepare_geoms=prepare_geoms,
                )
            elif isinstance(item, PlacedStroke):
                built = _build_stroke_copper_item(
                    item,
                    idx,
                    key=key,
                    name=name,
                    copper_index=copper_index,
                    ctx=ctx,
                    skip_polygon_indices=skip_polygon_indices,
                    prepare_geoms=prepare_geoms,
                    use_text_bbox=use_text_bbox,
                )
            elif isinstance(item, PlacedArea) and item.kind not in {
                PLANE_CLEAR_KIND,
                "named_region",
            }:
                built = _build_area_copper_item(
                    item,
                    idx,
                    key=key,
                    name=name,
                    copper_index=copper_index,
                    ctx=ctx,
                    skip_polygon_indices=skip_polygon_indices,
                    prepare_geoms=prepare_geoms,
                    use_text_bbox=use_text_bbox,
                )
            if built is not None:
                copper.append(built)
        copper.extend(text_bboxes_by_key.get(key, ()))
        tree = STRtree([item.geometry for item in copper]) if copper else None
        layers.append(
            DrcLayerScene(
                key=key,
                name=name,
                copper_index=copper_index,
                is_plane=is_plane,
                copper=tuple(copper),
                copper_tree=tree,
                hole_indices=hole_indices,
                hole_tree=hole_tree,
                plane_antipad_sources=frozenset(plane_antipads),
            )
        )
    return layers


def _build_holes(
    view: FabView,
    ctx: _SceneLookup,
    layer_order: list[str],
) -> list[DrcHoleItem]:
    drill_pair_spans: dict[str, tuple[str, str]] = {}
    drill_pairs_fn = getattr(view, "drill_pairs", None)
    if callable(drill_pairs_fn):
        for pair in drill_pairs_fn():  # type: ignore[misc]
            pair_id = getattr(pair, "id", None)
            span_keys_raw = getattr(pair, "span_keys", None)
            if (
                pair_id is not None
                and isinstance(span_keys_raw, (list, tuple))
                and len(span_keys_raw) == 2
            ):
                drill_pair_spans[str(pair_id)] = (
                    str(span_keys_raw[0]),
                    str(span_keys_raw[1]),
                )
    layer_idx_by_upper = {k.upper(): i for i, k in enumerate(layer_order)}
    holes: list[DrcHoleItem] = []
    for idx, hole in enumerate(view.holes()):
        placement = (
            GeomAffine2D.identity() if hole.placement is UNSET else hole.placement
        )
        shape = shape_from_geometry(hole.shape, placement)
        geom = _drc_shape_polygon(shape)
        if geom.is_empty:
            continue
        raw_src = hole.source if isinstance(hole.source, str) else ""
        src = _parse_source_id(raw_src)
        net = hole.net if isinstance(hole.net, str) else None
        raw_span = getattr(hole, "span", None)
        if raw_span is None:
            dp_id = getattr(hole, "drill_pair", None)
            if dp_id is not None and dp_id is not UNSET:
                raw_span = drill_pair_spans.get(str(dp_id))
        span_keys = _expand_hole_span(raw_span, layer_order, layer_idx_by_upper)
        hole_kind: ManufacturingRuleObjectKind = (
            "pad"
            if src is not None and src[0] == "pad"
            else "via"
            if src is not None and src[0] == "via"
            else "hole"
        )
        query = ctx.query_for_source(src, hole_kind, "Multi-Layer", net, None)
        hole_disk: DiskSpec | None = None
        if isinstance(shape, PlacedDisk):
            prim = (
                _lookup_primitive(ctx.pcbdoc, src[0], src[1])
                if src is not None and src[0] in {"pad", "via"}
                else None
            )
            raw_hole = int(getattr(prim, "hole_size", 0)) if prim is not None else 0
            if prim is not None and raw_hole > 0:
                hole_disk = DiskSpec(
                    float(getattr(prim, "x", 0)) * 2.54,
                    float(getattr(prim, "y", 0)) * 2.54,
                    float(raw_hole) * 1.27,
                )
            else:
                hole_disk = DiskSpec(shape.center[0], shape.center[1], shape.radius)
        hole_seg = (
            SegSpec(
                shape.start[0],
                shape.start[1],
                shape.end[0],
                shape.end[1],
                shape.radius,
            )
            if isinstance(shape, PlacedCapsule)
            else None
        )
        holes.append(
            DrcHoleItem(
                id=raw_src or f"hole.{idx}",
                span_layer_keys=span_keys,
                net=net,
                component=query.component_designator,
                source=src,
                plated=bool(hole.plated),
                rule_query=query,
                geometry=geom,
                bounds=cast(tuple[float, float, float, float], geom.bounds),
                net_index=_net_index_of_source(ctx.pcbdoc, src),
                disk_spec=hole_disk,
                seg_spec=hole_seg,
                component_index=_component_index_of_source(ctx.pcbdoc, src),
            )
        )
    return holes


def _expand_hole_span(
    span_keys: object,
    layer_order: list[str],
    idx_by_upper: dict[str, int] | None = None,
) -> tuple[str, ...]:
    if isinstance(span_keys, (list, tuple)) and len(span_keys) == 2:
        lookup = (
            idx_by_upper
            if idx_by_upper is not None
            else {k.upper(): i for i, k in enumerate(layer_order)}
        )
        ia = lookup.get(str(span_keys[0]).upper())
        ib = lookup.get(str(span_keys[1]).upper())
        if ia is not None and ib is not None:
            lo, hi = (ia, ib) if ia <= ib else (ib, ia)
            return tuple(layer_order[lo : hi + 1])
    return tuple(layer_order)


def _is_redundant_polygon_outline(verts: Sequence[Any]) -> bool:
    if len(verts) >= 2:
        x0 = float(getattr(verts[0], "x_mils", 0.0))
        y0 = float(getattr(verts[0], "y_mils", 0.0))
        xn = float(getattr(verts[-1], "x_mils", 0.0))
        yn = float(getattr(verts[-1], "y_mils", 0.0))
        open_verts = (
            verts[:-1] if abs(x0 - xn) < 1e-9 and abs(y0 - yn) < 1e-9 else verts
        )
    else:
        open_verts = verts
    if len(open_verts) > 2:
        return False
    if len(open_verts) < 2:
        return True
    return not any(int(getattr(v, "kind", 0)) == 1 for v in verts)


def _resolve_polygon_layer_name(pcbdoc: AltiumPcbDoc, poly: Any) -> str:
    layer_name = _layer_display_name(pcbdoc, getattr(poly, "layer", None))
    if not layer_name:
        layer_name = str(getattr(poly, "layer_name", "") or "Top Layer")
    state_fn = getattr(poly, "layer_state", None)
    if callable(state_fn):
        try:
            state: Any = state_fn()
            if getattr(state.ref, "name", None):
                return str(state.ref.name)
        except Exception:
            pass
    return layer_name


def _polygon_outline_location_and_bounds(
    poly: Any,
) -> tuple[bool, tuple[float, float] | None, tuple[float, float, float, float] | None]:
    verts = list(getattr(poly, "outline", ()))
    if (
        len(verts) >= 4
        and abs(float(getattr(verts[-1], "x_mils", 0.0))) < 1e-9
        and abs(float(getattr(verts[-1], "y_mils", 0.0))) < 1e-9
        and (
            abs(float(getattr(verts[0], "x_mils", 0.0))) >= 1e-9
            or abs(float(getattr(verts[0], "y_mils", 0.0))) >= 1e-9
        )
        and int(getattr(verts[-1], "kind", 0)) == 0
    ):
        verts = verts[:-1]
    if _is_redundant_polygon_outline(verts):
        return True, None, None
    first = verts[0]
    loc_nm = (
        float(getattr(first, "x_mils", 0.0)) * 25_400.0,
        float(getattr(first, "y_mils", 0.0)) * 25_400.0,
    )
    xs = [float(getattr(v, "x_mils", 0.0)) for v in verts]
    ys = [float(getattr(v, "y_mils", 0.0)) for v in verts]
    return False, loc_nm, (min(xs), min(ys), max(xs), max(ys))


def _build_polygon_states(
    pcbdoc: AltiumPcbDoc,
    ctx: _SceneLookup,
    *,
    use_repoured_copper: bool = False,
) -> list[DrcPolygonState]:
    states: list[DrcPolygonState] = []
    for idx, poly in enumerate(pcbdoc.polygons):
        poly_type = str(getattr(poly, "polygon_type", "Polygon") or "Polygon")
        if poly_type.strip().lower() not in {"", "polygon"}:
            continue
        redundant, loc_nm, bounds_mils = _polygon_outline_location_and_bounds(poly)
        if redundant:
            continue
        net_idx = getattr(poly, "net", None)
        net_name = (
            pcbdoc.nets[net_idx].name
            if isinstance(net_idx, int) and 0 <= net_idx < len(pcbdoc.nets)
            else None
        )
        layer_name = _resolve_polygon_layer_name(pcbdoc, poly)
        net_classes = (
            ctx.net_classes_by_net.get(_ascii_fold(net_name), ())
            if net_name is not None
            else ()
        )
        poly_name = str(getattr(poly, "name", "") or "").strip()
        poly_classes = ctx.poly_classes_by_name.get(_ascii_fold(poly_name), ())
        dp_name, dp_classes = ctx.diff_pair_facts(net_name)
        within_rooms, touches_rooms = ctx.room_facts(None, bounds_mils)
        raw_layer = getattr(poly, "layer", None)
        layer_pos = _layer_id_position(
            int(raw_layer) if isinstance(raw_layer, int) else None
        )
        if layer_pos is None:
            layer_pos = _infer_layer_position(layer_name) or "mid"
        query = ManufacturingRuleQuery(
            object_kind="polygon",
            net_name=net_name,
            in_any_net=net_name is not None,
            layer_name=layer_name,
            layer_position=layer_pos,
            layer_class_names=ctx.layer_class_names(layer_name, "signal", layer_pos),
            net_class_names=net_classes,
            net_class_authority_names=ctx.net_class_authority,
            component_ownership_exact=True,
            in_component=False,
            component_designator=None,
            component_footprint=None,
            component_class_names=(),
            component_class_authority_names=ctx.comp_class_authority,
            pad_class_names=(),
            pad_class_authority_names=ctx.pad_class_authority,
            polygon_definition_name=poly_name or None,
            polygon_definition_authority_names=ctx.polygon_names,
            polygon_class_names=poly_classes,
            copper_layer="signal",
            in_polygon=False,
            keepout=False,
            is_board_cutout=False,
            union_names=(),
            bounding_rectangle_mils=bounds_mils,
            differential_pair_known=True,
            differential_pair_name=dp_name,
            differential_pair_class_names=dp_classes,
            within_rooms=within_rooms,
            touches_rooms=touches_rooms,
            board_unit=ctx.board_unit,
            board_origin_mils=ctx.board_origin_mils,
        )
        valid_net_idx = (
            net_idx
            if isinstance(net_idx, int) and 0 <= net_idx < len(pcbdoc.nets)
            else None
        )
        shelved = bool(getattr(poly, "shelved", False))
        invalidated = (
            False
            if use_repoured_copper and not shelved
            else bool(getattr(poly, "copper_invalidate", False))
        )
        states.append(
            DrcPolygonState(
                index=idx,
                name=poly_name,
                layer_name=layer_name,
                net=net_name,
                shelved=shelved,
                copper_invalidate=invalidated,
                rule_query=query,
                location_nm=loc_nm,
                net_index=valid_net_idx,
            )
        )
    return states
