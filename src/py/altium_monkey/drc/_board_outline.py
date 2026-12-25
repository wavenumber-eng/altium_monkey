"""Board outline clearance evaluator, BoardRegions/Data contours, and Board Cutout extraction.

Owns ``BoardOutlineClearanceEvaluator``, document-sourced ``BoardCutout``
extraction for dual ``Clearance`` + ``BoardOutlineClearance`` attribution,
exact 20 IU (50.8 nm) board-outline tolerance, hole checking, and stackup
overlay filtering.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points, unary_union

from altium_monkey.altium_pcb_rule import (
    AltiumBoardOutlineClearanceRule,
    AltiumClearanceRule,
)
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab.view.resolved_inputs import (
    _clearance_generic_source_units,
    _clearance_object_pairs,
)
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingRuleQuery,
    PcbRuleResolutionError,
    PreparedUnaryRuleSet,
)
from altium_monkey.fab.geometry.placed import shape_from_geometry
from altium_monkey.geom.generated import GeomAffine2D

from ._arc_math import ArcSpec, DiskSpec, SegSpec, exact_arc_distance_nm
from ._models import DrcEvalContext, DrcObjectRef, DrcViolation

if TYPE_CHECKING:
    from altium_monkey.fab import FabView

    from ._scene import (
        ClearanceObjectKind,
        DrcCopperItem,
        DrcHoleItem,
        DrcScene,
        _SceneLookup,
    )


@dataclass(frozen=True, slots=True)
class DrcBoardEdge:
    """One board profile boundary (outer outline or board cutout)."""

    id: str
    kind: ClearanceObjectKind
    is_outer: bool
    boundary: BaseGeometry
    outer_polygon: BaseGeometry | None
    bounds: tuple[float, float, float, float]
    component_index: int | None = None

    def to_object_ref(self) -> DrcObjectRef:
        return DrcObjectRef(kind=self.kind, id=self.id)


def has_enabled_boc_rule(pcbdoc: AltiumPcbDoc) -> bool:
    """Return True when the board has an enabled BoardOutlineClearance rule."""
    return any(
        r.rule_kind.strip().casefold() == "boardoutlineclearance" and r.enabled is True
        for r in pcbdoc.rules
    )

_INTERNAL_UNIT_NM = 2.54
# Exact 20 IU (0.002 mil = 50.8 nm) board-outline clearance tolerance.
_BOC_TOLERANCE_NM = 20.0 * _INTERNAL_UNIT_NM
# Shared sub-IU (< 0.2 IU) quantization slack aligned with Rust BOC_QUANT_SLACK_NM.
_BOC_QUANT_SLACK_NM = 0.5
_BOC_CHORD_NM = 25.0
_BOC_MAX_QUAD_SEGS = 256


def _boc_effective_required_nm(required_nm: float) -> float:
    if required_nm > _BOC_TOLERANCE_NM:
        return required_nm - _BOC_TOLERANCE_NM
    return required_nm


def _bounds_min_distance(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return math.hypot(dx, dy)


def _witness_points(
    a: BaseGeometry, b: BaseGeometry
) -> tuple[tuple[float, float], tuple[float, float]]:
    pa, pb = nearest_points(a, b)
    return ((float(pa.x), float(pa.y)), (float(pb.x), float(pb.y)))


def _active_board_cutout_regions(
    pcbdoc: AltiumPcbDoc,
) -> list[tuple[str, int, object]]:
    """Return active BoardCutout regions matching Rust Carrier deduplication."""
    shapebased = list(getattr(pcbdoc, "shapebased_regions", ()) or ())
    classic = list(getattr(pcbdoc, "regions", ()) or ())
    has_sb_storage = bool(shapebased)
    out: list[tuple[str, int, object]] = []
    for idx, reg in enumerate(classic):
        if not AltiumPcbDoc._is_board_cutout_region(reg):
            continue
        if has_sb_storage and bool(getattr(reg, "is_shapebased", False)):
            continue
        out.append(("region", idx, reg))
    for idx, reg in enumerate(shapebased):
        if not AltiumPcbDoc._is_board_cutout_region(reg):
            continue
        if not bool(getattr(reg, "is_shapebased", True)):
            continue
        out.append(("shapebased_region", idx, reg))
    return out


def select_active_silk_rows(pcbdoc: AltiumPcbDoc, view: FabView) -> list[object]:
    """Select silkscreen rows active for BoardOutlineClearance."""
    allowed_ov = active_overlay_keys(pcbdoc)
    return [
        row
        for row in view.layers()
        if row.role == "silkscreen"
        and (
            allowed_ov is None
            or str(row.key).upper() in allowed_ov
            or str(row.name).upper() in allowed_ov
        )
    ]


def board_cutout_source_set(pcbdoc: AltiumPcbDoc) -> frozenset[tuple[str, int]]:
    """Source tuples for every BoardCutout region (prevents keepout double-emission)."""
    sources: set[tuple[str, int]] = set()
    for idx, reg in enumerate(getattr(pcbdoc, "shapebased_regions", ()) or ()):
        if AltiumPcbDoc._is_board_cutout_region(reg):
            sources.add(("shapebased_region", idx))
    for idx, reg in enumerate(getattr(pcbdoc, "regions", ()) or ()):
        if AltiumPcbDoc._is_board_cutout_region(reg):
            sources.add(("region", idx))
    return frozenset(sources)


def active_overlay_keys(pcbdoc: AltiumPcbDoc) -> frozenset[str] | None:
    """Return upper-cased active overlay keys/names/tokens when V9 stackup defines surface layers."""
    ls = pcbdoc.layers()
    if not ls.substacks:
        return None
    has_surface = False
    tokens: set[str] = set()
    for sub in ls.substacks:
        for lid in sub.layers:
            layer = ls.layer(lid)
            kind_val = layer.kind.value
            if kind_val in {"solder_mask", "solder_paste"}:
                has_surface = True
            elif kind_val == "overlay":
                has_surface = True
                if layer.key:
                    tokens.add(layer.key.upper())
                if layer.name:
                    tokens.add(layer.name.upper())
                ref_tok = getattr(layer, "token", None) or getattr(
                    getattr(layer, "ref", None), "token", None
                )
                if ref_tok:
                    tokens.add(str(ref_tok).upper())
    return frozenset(tokens) if has_surface else None


def build_board_edges_from_pcbdoc(
    pcbdoc: AltiumPcbDoc, view: FabView
) -> list[DrcBoardEdge]:
    """Build outer board-outline (BoardRegions/Data first) and document BoardCutout edges."""
    from altium_monkey.pour._outline import _region_polygon_nm

    from ._scene import _drc_shape_polygon

    edges: list[DrcBoardEdge] = []
    added_outer = False
    region_polys: list[BaseGeometry] = []
    for br in getattr(pcbdoc, "board_regions", ()) or ():
        verts = getattr(br, "outline_vertices", None) or ()
        if len(verts) < 3:
            continue
        pts = [
            (float(v.x_mils) * 25_400.0, float(v.y_mils) * 25_400.0) for v in verts
        ]
        poly = Polygon(pts)
        if poly.is_empty:
            continue
        if not poly.is_valid:
            poly = poly.buffer(0)
        if not poly.is_empty:
            region_polys.append(poly)

    if region_polys:
        merged = region_polys[0] if len(region_polys) == 1 else unary_union(region_polys)
        if not merged.is_empty:
            boundary = merged.boundary
            edges.append(
                DrcBoardEdge(
                    id="board_outline",
                    kind="OutlineEdge",
                    is_outer=True,
                    boundary=boundary,
                    outer_polygon=merged,
                    bounds=cast(tuple[float, float, float, float], boundary.bounds),
                    component_index=None,
                )
            )
            added_outer = True

    if not added_outer:
        raw_profile = view.profile()
        if raw_profile is not None:
            identity = GeomAffine2D.identity()
            outer_shape = shape_from_geometry(raw_profile.outer, identity)
            outer_poly = _drc_shape_polygon(
                outer_shape, _BOC_CHORD_NM, _BOC_MAX_QUAD_SEGS
            )
            if not outer_poly.is_empty:
                boundary = outer_poly.boundary
                edges.append(
                    DrcBoardEdge(
                        id="board_outline",
                        kind="OutlineEdge",
                        is_outer=True,
                        boundary=boundary,
                        outer_polygon=outer_poly,
                        bounds=cast(
                            tuple[float, float, float, float], boundary.bounds
                        ),
                        component_index=None,
                    )
                )

    for cut_ord, (_coll, _idx, reg) in enumerate(
        _active_board_cutout_regions(pcbdoc)
    ):
        cut_poly = _region_polygon_nm(reg)
        if cut_poly is None or cut_poly.is_empty or cut_poly.area <= 0.0:
            continue
        boundary = cut_poly.boundary
        raw_ci = getattr(reg, "component_index", None)
        comp_idx = (
            raw_ci
            if isinstance(raw_ci, int) and 0 <= raw_ci < len(pcbdoc.components)
            else None
        )
        edges.append(
            DrcBoardEdge(
                id=f"board_cutout.{cut_ord}",
                kind="CutoutEdge",
                is_outer=False,
                boundary=boundary,
                outer_polygon=cut_poly,
                bounds=cast(tuple[float, float, float, float], boundary.bounds),
                component_index=comp_idx,
            )
        )
    return edges


def build_board_cutouts_for_clearance(
    pcbdoc: AltiumPcbDoc,
    ctx: _SceneLookup,
    *,
    prepare_geoms: bool = True,
) -> tuple[DrcCopperItem, ...]:
    """Build Multi-Layer BoardCutout items for Clearance evaluation."""
    from altium_monkey.pour._outline import _region_polygon_nm

    from ._scene import DrcCopperItem

    items: list[DrcCopperItem] = []
    for coll, idx, reg in _active_board_cutout_regions(pcbdoc):
        geom = _region_polygon_nm(reg)
        if geom is None or geom.is_empty or geom.area <= 0.0:
            continue
        ncoords = 0
        if prepare_geoms:
            ncoords = int(shapely.get_num_coordinates(geom))
            if ncoords > 32:
                shapely.prepare(geom)
        bounds_nm = cast(tuple[float, float, float, float], geom.bounds)
        src = (coll, idx)
        query = ctx.query_for_source(
            src, "region", "Multi-Layer", None, None, bounds_nm
        )
        query = replace(
            query,
            is_board_cutout=True,
            copper_layer="multi_layer",
        )
        raw_ci = getattr(reg, "component_index", None)
        comp_idx = (
            raw_ci
            if isinstance(raw_ci, int) and 0 <= raw_ci < len(pcbdoc.components)
            else None
        )
        is_ko = bool(getattr(reg, "is_keepout", False))
        raw_restr = getattr(reg, "keepout_restrictions", None)
        restrictions = int(raw_restr) if raw_restr is not None else 0x1F
        items.append(
            DrcCopperItem(
                id=f"{coll}.{idx}",
                layer_key="MULTILAYER",
                layer_name="Multi-Layer",
                copper_index=None,
                net=None,
                component=query.component_designator,
                pin=None,
                source=src,
                clearance_obj="Region",
                rule_query=query,
                geometry=geom,
                bounds=bounds_nm,
                is_net_tie_member=(
                    comp_idx is not None and comp_idx in ctx.net_tie_components
                ),
                polygon_owner_index=None,
                net_index=None,
                coord_count=ncoords,
                is_keepout=is_ko,
                keepout_restrictions=restrictions,
                component_index=comp_idx,
            )
        )
    return tuple(items)


@dataclass(frozen=True, slots=True)
class _BocTarget:
    id: str
    layer_name: str
    clearance_obj: ClearanceObjectKind
    component_index: int | None
    rule_query: ManufacturingRuleQuery
    geometry: BaseGeometry
    bounds: tuple[float, float, float, float]
    obj_ref: DrcObjectRef
    arc_spec: ArcSpec | None = None
    seg_spec: SegSpec | None = None
    disk_spec: DiskSpec | None = None


def _target_from_copper(item: DrcCopperItem) -> _BocTarget:
    return _BocTarget(
        id=item.id,
        layer_name=item.layer_name,
        clearance_obj=item.clearance_obj,
        component_index=item.component_index,
        rule_query=item.rule_query,
        geometry=item.geometry,
        bounds=item.bounds,
        obj_ref=item.to_object_ref(),
        arc_spec=item.arc_spec,
        seg_spec=item.seg_spec,
        disk_spec=item.disk_spec,
    )


def _target_from_hole(hole: DrcHoleItem) -> _BocTarget:
    return _BocTarget(
        id=hole.id,
        layer_name="Multi-Layer",
        clearance_obj="Hole",
        component_index=hole.component_index,
        rule_query=hole.rule_query,
        geometry=hole.geometry,
        bounds=hole.bounds,
        obj_ref=hole.to_object_ref("Multi-Layer"),
        seg_spec=hole.seg_spec,
        disk_spec=hole.disk_spec,
    )


def _max_boc_clearance_nm(boc_rules: PreparedUnaryRuleSet) -> float:
    max_boc_nm = 0.0
    for rule in boc_rules.rules:
        if isinstance(rule, (AltiumClearanceRule, AltiumBoardOutlineClearanceRule)):
            rule_ref = f"rule.{rule.index}"
            max_iu = _clearance_generic_source_units(rule, rule_ref)
            for entry in _clearance_object_pairs(
                rule, rule_ref, "board_outline_clearance"
            ):
                max_iu = max(max_iu, entry.clearance_source_units)
            max_boc_nm = max(max_boc_nm, float(max_iu) * _INTERNAL_UNIT_NM)
    return max_boc_nm


def _build_safe_inners(
    board_edges: Sequence[DrcBoardEdge], max_boc_nm: float
) -> list[BaseGeometry | None]:
    safe_inners: list[BaseGeometry | None] = []
    for edge in board_edges:
        if edge.outer_polygon is not None:
            shapely.prepare(edge.outer_polygon)
            if edge.is_outer and max_boc_nm > 0.0:
                shrunk = edge.outer_polygon.buffer(
                    -(max_boc_nm * 1.005 + _BOC_TOLERANCE_NM + 1_000.0)
                )
                if not shrunk.is_empty:
                    shapely.prepare(shrunk)
                    safe_inners.append(shrunk)
                    continue
        safe_inners.append(None)
    return safe_inners


class BoardOutlineClearanceEvaluator:
    """Evaluates enabled BoardOutlineClearance rules (unary rule selection)."""

    @property
    def kind(self) -> str:
        return "BoardOutlineClearance"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        from ._scene import DrcScene

        drc_scene = cast(DrcScene, scene)
        if not drc_scene.board_edges:
            return
        boc_rules = drc_scene.prepared_unary_rules("BoardOutlineClearance")
        if not boc_rules.rules:
            if boc_rules.initial_skipped and (
                bool(drc_scene.overlay_items)
                or bool(drc_scene.holes)
                or any(
                    not layer.is_plane and layer.copper for layer in drc_scene.layers
                )
            ):
                ctx.record_passed_over([e.detail for e in boc_rules.initial_skipped])
            return
        safe_inners = _build_safe_inners(
            drc_scene.board_edges, _max_boc_clearance_nm(boc_rules)
        )
        for layer in drc_scene.layers:
            if layer.is_plane or ctx.truncated or not layer.copper:
                continue
            self._check_targets(
                drc_scene,
                [_target_from_copper(it) for it in layer.copper],
                boc_rules,
                safe_inners,
                ctx,
            )
        if not ctx.truncated and drc_scene.overlay_items:
            self._check_targets(
                drc_scene,
                [_target_from_copper(it) for it in drc_scene.overlay_items],
                boc_rules,
                safe_inners,
                ctx,
            )
        if not ctx.truncated and drc_scene.holes:
            self._check_targets(
                drc_scene,
                [_target_from_hole(h) for h in drc_scene.holes],
                boc_rules,
                safe_inners,
                ctx,
            )

    def _check_targets(
        self,
        scene: DrcScene,
        targets: list[_BocTarget],
        boc_rules: PreparedUnaryRuleSet,
        safe_inners: list[BaseGeometry | None],
        ctx: DrcEvalContext,
    ) -> None:
        if not targets:
            return
        bounds = np.asarray([t.bounds for t in targets], dtype=np.float64)
        item_boxes = shapely.box(bounds[:, 0], bounds[:, 1], bounds[:, 2], bounds[:, 3])
        safe_masks: list[np.ndarray | None] = [
            np.asarray(shapely.contains_properly(inner, item_boxes), dtype=bool)
            if inner is not None
            else None
            for inner in safe_inners
        ]
        for idx, target in enumerate(targets):
            if ctx.truncated:
                return
            if not self._check_target(scene, target, idx, boc_rules, safe_masks, ctx):
                return

    def _check_target(
        self,
        scene: DrcScene,
        target: _BocTarget,
        target_idx: int,
        boc_rules: PreparedUnaryRuleSet,
        safe_masks: list[np.ndarray | None],
        ctx: DrcEvalContext,
    ) -> bool:
        skipped: list[PcbRuleResolutionError] = []
        winner = boc_rules.select(target.rule_query, skipped)
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if not isinstance(
            winner, (AltiumClearanceRule, AltiumBoardOutlineClearanceRule)
        ):
            return True
        for edge_idx, edge in enumerate(scene.board_edges):
            mask = safe_masks[edge_idx]
            if mask is not None and bool(mask[target_idx]):
                continue
            violation = self._evaluate_edge(scene, target, edge, winner)
            if violation is not None and not ctx.push_violation(violation):
                return False
        return True

    def _evaluate_edge(
        self,
        scene: DrcScene,
        target: _BocTarget,
        edge: DrcBoardEdge,
        rule: AltiumClearanceRule,
    ) -> DrcViolation | None:
        if (
            not edge.is_outer
            and edge.component_index is not None
            and edge.component_index == target.component_index
        ):
            return None
        required_nm = scene.clearance_pair_nm(
            rule, target.clearance_obj, edge.kind, board_outline=True
        )
        if required_nm <= 0.0:
            return None
        effective_min_nm = _boc_effective_required_nm(required_nm)
        if (
            not edge.is_outer
            and _bounds_min_distance(target.bounds, edge.bounds) + _BOC_QUANT_SLACK_NM
            >= effective_min_nm
        ):
            return None
        outside_or_in_cutout = edge.outer_polygon is not None and (
            not edge.outer_polygon.contains(target.geometry.representative_point())
            if edge.is_outer
            else edge.outer_polygon.contains(target.geometry.representative_point())
        )
        if (
            not outside_or_in_cutout
            and _bounds_min_distance(target.bounds, edge.bounds) + _BOC_QUANT_SLACK_NM
            >= effective_min_nm
        ):
            return None
        if outside_or_in_cutout:
            dist_nm = 0.0
            pa, pb = _witness_points(target.geometry, edge.boundary)
        else:
            exact = (
                exact_arc_distance_nm(
                    target.arc_spec,
                    target.seg_spec,
                    target.disk_spec,
                    target.geometry,
                    None,
                    None,
                    None,
                    edge.boundary,
                )
                if target.arc_spec is not None
                else None
            )
            if exact is not None:
                dist_nm, pa, pb = exact
            else:
                dist_nm = float(target.geometry.distance(edge.boundary))
                pa, pb = _witness_points(target.geometry, edge.boundary)
        if dist_nm + _BOC_QUANT_SLACK_NM >= effective_min_nm:
            return None
        midpoint = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
        message = (
            f"Board outline clearance ({dist_nm / 1_000_000.0:.3f} mm < "
            f"{required_nm / 1_000_000.0:.3f} mm) between {target.id} and {edge.id}"
        )
        return DrcViolation(
            rule_kind="BoardOutlineClearance",
            rule_name=rule.name,
            severity="error",
            message=message,
            layer=target.layer_name,
            measured_nm=dist_nm,
            required_nm=required_nm,
            location_nm=midpoint,
            witness_a_nm=pa,
            witness_b_nm=pb,
            primary=target.obj_ref,
            secondary=edge.to_object_ref(),
        )
