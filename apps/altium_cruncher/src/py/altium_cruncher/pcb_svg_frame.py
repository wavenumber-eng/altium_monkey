"""pcb-svg's frame from the board's Fab view (plan fab-view-unified, step svg
V4b): the canvas every output of a board shares, and what its documents'
metadata and layer attributes state about the board.

The canvas is the box of the profile's outer ring, each arc bounded by the
part of its circle it sweeps, grown by the configured margin. With no
profile, or with ``canvas.bounds: all_geometry``, it is the box of every
item the listed layers draw, the holes and the profile. Board coordinates
are mils; the document writes millimetres from the canvas's top left, y down.

Nets come from ``nets()`` (a net's index is its place there), components
from ``placements()`` (the board's own, by record index), a layer's name from
``layers()``, the listed layers from the automatic layer list the engine
gives, and the centroid from the profile's outer ring.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from msgspec import UnsetType

from altium_monkey.altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerRef,
    PcbSignalLayerKind,
)
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.geom import (
    GeomAffine2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentLine,
    geometry_bounds,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabComponent,
        FabLayerItems,
        FabNet,
        FabSvgOptions,
    )
    from altium_monkey.geom import GeomArea2D, GeomPoint2D, GeomRing2D

ENRICHMENT_SCHEMA = "altium_monkey.pcb.svg.enrichment.a0"
ENRICHMENT_METADATA_ID = "pcb-enrichment-a0"
# Decimal places of every written number.
PRECISION = 4
_MIL_TO_MM = 0.0254
_MM_TO_MIL = 1 / 0.0254
_NM_PER_MIL = 25_400.0
# The canvas when nothing bounds the board, in mils before the margin.
_EMPTY_CANVAS = 1000.0
# The outline's stroke, half on each side of the ring, in nm.
_OUTLINE_MARGIN_NM = 50_000
_COMPONENT = re.compile(r"component\.(\d+)")
_SIGNAL_NAMES = {
    PcbSignalLayerKind.TOP: "Top Layer",
    PcbSignalLayerKind.BOTTOM: "Bottom Layer",
}

type Box = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class LayerMetadata:
    """One layer's editor attributes (``data-layer-*``) and its entry in
    the metadata's layer lists."""

    token: str
    layer_key: str
    name: str
    display_name: str
    role: str
    family: str
    legacy_layer_id: int | None = None
    v7_saved_layer_id: int | None = None
    runtime_v7_layer_id: int | None = None
    custom_name: str | None = None

    def values(self) -> dict[str, str]:
        values: dict[str, str] = {}
        if self.legacy_layer_id is not None:
            values["data-layer-id"] = str(self.legacy_layer_id)
        values.update(
            {
                "data-layer-key": self.layer_key,
                "data-layer-name": self.name,
                "data-layer-display-name": self.display_name,
                "data-layer-token": self.token,
                "data-layer-family": self.family,
                "data-layer-role": self.role,
            }
        )
        if self.v7_saved_layer_id is not None:
            values["data-layer-v7-saved-id"] = str(self.v7_saved_layer_id)
        if self.runtime_v7_layer_id is not None:
            values["data-layer-runtime-v7-id"] = str(self.runtime_v7_layer_id)
        if self.custom_name:
            values["data-layer-custom-name"] = self.custom_name
        return values


# The holes' own layer, which the listed layers name where the board has one.
DRILLS_LAYER = LayerMetadata(
    token="DRILLS",
    layer_key="DRILLS",
    name="DRILLS",
    display_name="Drill Holes",
    role="drill",
    family="derived",
    legacy_layer_id=9001,
)


@dataclass(frozen=True)
class BoardFrame:
    """What every frame of one board's Fab view states, read once."""

    net_names: Mapping[int, str]
    net_uids: Mapping[int, str]
    net_classes: Mapping[str, tuple[str, ...]]
    designators: Mapping[int, str]
    component_uids: Mapping[int, str]
    components: Mapping[int, Mapping[str, object]]
    component_count: int
    # Each board layer key's name, as ``layers()`` states it.
    layer_names: Mapping[str, str]
    # The layers the metadata lists, by token.
    listed: Mapping[str, LayerMetadata]
    origin_mils: tuple[float, float]
    centroid_mils: tuple[float, float] | None
    # The profile's outer ring's box in nm, or None without a profile.
    profile_box: Box | None
    # Every listed layer's, hole's and profile ring's box, in nm, on demand.
    query: FabView
    _drawn: list[Box | None] = field(default_factory=list, repr=False)
    _values: dict[str, Mapping[str, str]] = field(default_factory=dict, repr=False)

    @staticmethod
    def of(query: FabView, listed: Mapping[str, PcbLayerRef]) -> BoardFrame:
        """The board's frame facts; ``listed`` the layers the metadata lists
        (the automatic layer outputs' rule), DRILLS added where ``holes()``
        states a hole."""

        names = _layer_names(query)
        nets = query.nets()
        placed = _own_components(query.placements())
        origin = query.board().origin
        profile = query.profile()
        outer = None if profile is None else profile.outer
        return BoardFrame(
            net_names=_present(enumerate(net.name for net in nets)),
            net_uids=_present(enumerate(net.unique_id for net in nets)),
            net_classes=_net_classes(nets),
            designators=_present((i, c.designator) for i, c in placed.items()),
            component_uids=_present((i, c.unique_id) for i, c in placed.items()),
            components=_component_entries(placed),
            component_count=len(placed),
            layer_names=names,
            listed=_listed(query, listed, names),
            origin_mils=(_mils(origin.x), _mils(origin.y)),
            centroid_mils=None if outer is None else _centroid(outer),
            profile_box=None if outer is None else exact_ring_box(outer),
            query=query,
        )

    def values_for(self, ref: PcbLayerRef) -> Mapping[str, str]:
        """A layer's ``data-layer-*`` attribute values, unescaped, read once."""

        values = self._values.get(ref.token)
        if values is None:
            metadata = self.listed.get(ref.token) or layer_metadata(
                ref, self.layer_names.get(ref.token)
            )
            values = self._values[ref.token] = metadata.values()
        return values

    def drawn_box(self) -> Box | None:
        """The box of every item the listed layers draw, the holes and the
        profile's rings (the outline with half its stroke), in nm."""

        if not self._drawn:
            self._drawn.append(_drawn_box(self.query, self.listed))
        return self._drawn[0]

    def payload(
        self,
        *,
        view_kind: str,
        included_layer_ids: Sequence[int],
        included_layer_tokens: Sequence[str],
        includes_board_outline: bool,
        pcbdoc_filename: str,
    ) -> dict[str, object]:
        """The document metadata's board, view, layer, lookup and component
        entries (``altium_monkey.pcb.svg.enrichment.a0``)."""

        return {
            "schema": ENRICHMENT_SCHEMA,
            "source": {"pcbdoc_file": pcbdoc_filename},
            "board": self._board_payload(),
            "view": {
                "kind": view_kind,
                "included_layer_ids": sorted(set(included_layer_ids)),
                "included_layer_tokens": sorted(
                    {token for token in included_layer_tokens if token}
                ),
                "includes_board_outline": includes_board_outline,
            },
            "layers": self._layers_payload(),
            "lookup": {
                "net_index_to_name": {str(i): n for i, n in self.net_names.items()},
                "net_name_to_classes": {
                    name: list(classes) for name, classes in self.net_classes.items()
                },
                "component_index_to_designator": {
                    str(i): d for i, d in self.designators.items()
                },
                "component_index_to_uid": {
                    str(i): u for i, u in self.component_uids.items()
                },
            },
            "components": [dict(self.components[i]) for i in sorted(self.components)],
        }

    def centroid_relative_mils(self) -> tuple[float, float] | None:
        if self.centroid_mils is None:
            return None
        return (
            self.centroid_mils[0] - self.origin_mils[0],
            self.centroid_mils[1] - self.origin_mils[1],
        )

    def _board_payload(self) -> dict[str, object]:
        relative = self.centroid_relative_mils()
        return {
            "centroid_mils": None
            if self.centroid_mils is None
            else list(self.centroid_mils),
            "centroid_relative_to_origin_mils": None
            if relative is None
            else list(relative),
        }

    def _layers_payload(self) -> dict[str, object]:
        by_id = {
            metadata.legacy_layer_id: metadata
            for metadata in self.listed.values()
            if metadata.legacy_layer_id is not None
        }
        ids = sorted(by_id)
        return {
            "all_layer_ids": ids,
            "all_layer_tokens": list(self.listed),
            "layer_id_to_key": {str(i): by_id[i].layer_key for i in ids},
            "layer_id_to_name": {str(i): by_id[i].name for i in ids},
            "layer_token_to_key": {t: m.layer_key for t, m in self.listed.items()},
            "layer_token_to_name": {t: m.name for t, m in self.listed.items()},
        }


@dataclass(frozen=True, slots=True)
class SvgFrame:
    """One output canvas of a board: its options, its box in mils and the
    board's frame facts. ``unavailable`` marks a canvas with no profile to
    frame it, which the document states as incomplete."""

    options: FabSvgOptions
    board: BoardFrame
    min_x_mils: float
    min_y_mils: float
    max_x_mils: float
    max_y_mils: float
    unavailable: bool = False
    precision: int = PRECISION

    @staticmethod
    def of(
        board: BoardFrame, options: FabSvgOptions, *, bounds: str, margin_mm: float
    ) -> SvgFrame:
        """The canvas of ``board``: its profile's box (``board_outline``),
        else every drawn item's (``all_geometry``, or no usable profile),
        grown by ``margin_mm``."""

        margin = margin_mm * _MM_TO_MIL
        box = board.profile_box if bounds == "board_outline" else None
        unavailable = bounds == "board_outline" and not _usable(box)
        if not _usable(box):
            box = board.drawn_box()
        if box is None:
            canvas = (-margin, -margin, _EMPTY_CANVAS + margin, _EMPTY_CANVAS + margin)
        else:
            canvas = (
                box[0] / _NM_PER_MIL - margin,
                box[1] / _NM_PER_MIL - margin,
                box[2] / _NM_PER_MIL + margin,
                box[3] / _NM_PER_MIL + margin,
            )
        return SvgFrame(options, board, *canvas, unavailable=unavailable)

    @property
    def width_mm(self) -> float:
        return max(self.max_x_mils - self.min_x_mils, 1.0) * _MIL_TO_MM

    @property
    def height_mm(self) -> float:
        return max(self.max_y_mils - self.min_y_mils, 1.0) * _MIL_TO_MM

    @property
    def component_count(self) -> int:
        return self.board.component_count

    @property
    def component_designator_by_index(self) -> Mapping[int, str]:
        return self.board.designators

    @property
    def component_uid_by_index(self) -> Mapping[int, str]:
        return self.board.component_uids

    def x_to_svg(self, x_mils: float) -> float:
        return (x_mils - self.min_x_mils) * _MIL_TO_MM

    def y_to_svg(self, y_mils: float) -> float:
        # Board y is up; SVG's is down.
        return (self.max_y_mils - y_mils) * _MIL_TO_MM

    def fmt(self, value: float) -> str:
        return format_number(value, self.precision)

    def layer_metadata_values_for_ref(self, ref: PcbLayerRef) -> Mapping[str, str]:
        return self.board.values_for(ref)

    @staticmethod
    def layer_identifier_for_ref(ref: PcbLayerRef) -> int | None:
        """A layer's number in element ids: its legacy id, else its V7 one."""

        if ref.legacy_layer_id is not None:
            return ref.legacy_layer_id
        if ref.v7_saved_layer_id is not None:
            return ref.v7_saved_layer_id
        return ref.runtime_v7_layer_id

    @staticmethod
    def layer_ref_color(ref: PcbLayerRef) -> str:
        """A layer's default paint: its legacy layer's colour, mechanical
        layers the first's, copper and planes the inner signal layers'."""

        if ref.legacy_layer is not None:
            return ref.legacy_layer.default_color
        if ref.family == PcbLayerFamily.MECHANICAL:
            return PcbLayer.MECHANICAL_1.default_color
        if ref.family in {PcbLayerFamily.SIGNAL, PcbLayerFamily.INTERNAL_PLANE}:
            return PcbLayer.MID1.default_color
        return "#808080"


def format_number(value: float, precision: int = PRECISION) -> str:
    """``value`` to ``precision`` places, trailing zeros dropped."""

    return f"{value:.{precision}f}".rstrip("0").rstrip(".") or "0"


def layer_metadata(ref: PcbLayerRef, name: str | None) -> LayerMetadata:
    """A layer's metadata, its display name ``name`` where the view states
    one, a custom name where that differs from the layer's own."""

    own = _display_name(ref)
    return LayerMetadata(
        token=ref.token,
        layer_key=_layer_key(ref),
        name=ref.token,
        display_name=name or own,
        role=_layer_role(ref),
        family=str(ref.family.value),
        legacy_layer_id=ref.legacy_layer_id,
        v7_saved_layer_id=ref.v7_saved_layer_id,
        runtime_v7_layer_id=ref.runtime_v7_layer_id,
        custom_name=name if name and name != own else None,
    )


def exact_ring_box(ring: GeomRing2D) -> Box:
    """A ring's box, in nm: its points, and each circular arc's axis
    extremes where it sweeps through them (a page frame does not grow by the
    far side of a notch); another curve bounds as the whole ring does."""

    points = ring.points
    box = _points_box(points)
    for index, segment in enumerate(ring.segs):
        if isinstance(segment, GeomPathSegmentLine):
            continue
        if not isinstance(segment, GeomPathSegmentCircularArc):
            whole = geometry_bounds(ring)
            return _join(box, (whole.min.x, whole.min.y, whole.max.x, whole.max.y))
        start, end = points[index], points[(index + 1) % len(points)]
        box = _join(box, _arc_box(start, end, segment))
    return box


def _arc_box(
    start: GeomPoint2D, end: GeomPoint2D, segment: GeomPathSegmentCircularArc
) -> Box:
    center = segment.center
    radius_squared = max(
        (start.x - center.x) ** 2 + (start.y - center.y) ** 2,
        (end.x - center.x) ** 2 + (end.y - center.y) ** 2,
    )
    # Saved ends and centres round independently: the radius rounds up.
    radius = math.isqrt(radius_squared)
    if radius * radius != radius_squared:
        radius += 1
    first = math.atan2(start.y - center.y, start.x - center.x)
    last = math.atan2(end.y - center.y, end.x - center.x)
    turn = 1.0 if segment.direction == "ccw" else -1.0
    sweep = math.tau if start == end else (turn * (last - first)) % math.tau
    box = _points_box((start, end))
    extremes = (
        (0.0, (center.x + radius, center.y)),
        (math.pi / 2, (center.x, center.y + radius)),
        (math.pi, (center.x - radius, center.y)),
        (3 * math.pi / 2, (center.x, center.y - radius)),
    )
    for angle, (x, y) in extremes:
        if (turn * (angle - first)) % math.tau <= sweep + 1e-9:
            box = _join(box, (x, y, x, y))
    return box


def _points_box(points: Sequence[GeomPoint2D]) -> Box:
    return (
        min(point.x for point in points),
        min(point.y for point in points),
        max(point.x for point in points),
        max(point.y for point in points),
    )


def _union(left: Box | None, right: Box | None) -> Box | None:
    if left is None:
        return right
    if right is None:
        return left
    return _join(left, right)


def _join(left: Box, right: Box) -> Box:
    return (
        min(left[0], right[0]),
        min(left[1], right[1]),
        max(left[2], right[2]),
        max(left[3], right[3]),
    )


def _usable(box: Box | None) -> bool:
    return box is not None and box[0] < box[2] and box[1] < box[3]


def _drawn_box(query: FabView, listed: Mapping[str, LayerMetadata]) -> Box | None:
    keys = {row.key for row in query.layers() if isinstance(row.base, UnsetType)}
    box: Box | None = None
    for token in listed:
        if token in keys:
            for item_box in _item_boxes(query.layer(token)):
                box = _union(box, item_box)
    for hole in query.holes():
        box = _union(box, _area_box(hole.shape, hole.placement))
    profile = query.profile()
    if profile is not None:
        for ring in (profile.outer, *(cutout.ring for cutout in profile.cutouts)):
            ring_box = exact_ring_box(ring)
            grown = (
                ring_box[0] - _OUTLINE_MARGIN_NM,
                ring_box[1] - _OUTLINE_MARGIN_NM,
                ring_box[2] + _OUTLINE_MARGIN_NM,
                ring_box[3] + _OUTLINE_MARGIN_NM,
            )
            box = _union(box, grown)
    return box


def _item_boxes(answer: FabLayerItems) -> Iterator[Box]:
    for group in (answer.lands, answer.areas, answer.clears):
        if not isinstance(group, UnsetType):
            for item in group:
                yield _area_box(item.shape, item.placement)
    if not isinstance(answer.strokes, UnsetType):
        for stroke in answer.strokes:
            sweep = stroke.shape
            margin = (
                sweep.width * 2 if sweep.join == "miter" else (sweep.width + 1) // 2
            )
            path = geometry_bounds(sweep.path)
            yield (
                path.min.x - margin,
                path.min.y - margin,
                path.max.x + margin,
                path.max.y + margin,
            )


def _area_box(shape: GeomArea2D, placement: GeomAffine2D | UnsetType) -> Box:
    xform = placement if isinstance(placement, GeomAffine2D) else None
    bounds = geometry_bounds(shape, xform=xform)
    return (bounds.min.x, bounds.min.y, bounds.max.x, bounds.max.y)


def _layer_names(query: FabView) -> dict[str, str]:
    """Each board layer key's name, as ``layers()`` states it."""

    return {
        row.key: row.name.strip()
        for row in query.layers()
        if isinstance(row.base, UnsetType)
    }


def _listed(
    query: FabView, listed: Mapping[str, PcbLayerRef], names: Mapping[str, str]
) -> dict[str, LayerMetadata]:
    """The metadata's layers by token, in token order: ``listed``, and
    DRILLS where the board has a hole."""

    layers = {
        token: layer_metadata(ref, names.get(ref.token))
        for token, ref in listed.items()
    }
    if query.holes():
        layers[DRILLS_LAYER.token] = DRILLS_LAYER
    return dict(sorted(layers.items()))


def _own_components(placed: Sequence[FabComponent]) -> dict[int, FabComponent]:
    """The board's own components (no copy's), by record index."""

    own: dict[int, FabComponent] = {}
    for component in placed:
        match = _COMPONENT.fullmatch(component.id)
        if match is not None and isinstance(component.copy, UnsetType):
            own[int(match.group(1))] = component
    return own


def _net_classes(nets: Sequence[FabNet]) -> dict[str, tuple[str, ...]]:
    """Each classed net's classes by its name, sorted."""

    return {net.name: tuple(sorted(net.classes)) for net in nets if net.classes}


def _component_entries(
    placed: Mapping[int, FabComponent],
) -> dict[int, Mapping[str, object]]:
    return {index: _component_entry(index, part) for index, part in placed.items()}


def _component_entry(index: int, component: FabComponent) -> dict[str, object]:
    """A component's metadata entry: its placement in mils on Altium's unit
    grid, its rotation in degrees and its parameters."""

    layer = component.placement_layer
    return {
        "index": index,
        "designator": component.designator,
        "unique_id": _text(component.unique_id),
        "footprint": component.footprint.strip(),
        "description": _text(component.description),
        "layer": layer if isinstance(layer, str) else component.side.upper(),
        "x_mils": _mils(component.placement.tx),
        "y_mils": _mils(component.placement.ty),
        "rotation_deg": component.rotation / 1000.0,
        "parameters": {item.name: item.value for item in component.parameters},
    }


def _centroid(ring: GeomRing2D) -> tuple[float, float]:
    """The area centroid of the ring's points in mils (shoelace), or the
    centre of their box where they enclose no area."""

    points = [(_mils(point.x), _mils(point.y)) for point in ring.points]
    if len(points) >= 3:
        if points[0] != points[-1]:
            points.append(points[0])
        area2 = cx = cy = 0.0
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            cross = x0 * y1 - x1 * y0
            area2 += cross
            cx += (x0 + x1) * cross
            cy += (y0 + y1) * cross
        if not math.isclose(area2, 0.0, abs_tol=1e-9):
            return (cx / (3.0 * area2), cy / (3.0 * area2))
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return ((min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5)


def _mils(nm: float) -> float:
    """A length in nm as mils on Altium's unit grid (0.0001 mil)."""

    return round(nm / 2.54) / 10000


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _present(pairs: Iterable[tuple[int, object]]) -> dict[int, str]:
    """Each index's text, trimmed, where it has any."""

    return {index: text for index, value in pairs if (text := _text(value))}


def _layer_key(ref: PcbLayerRef) -> str:
    if ref.legacy_layer_id is not None:
        return f"L{ref.legacy_layer_id}"
    if ref.v7_saved_layer_id is not None:
        return f"V7_{ref.v7_saved_layer_id}"
    if ref.runtime_v7_layer_id is not None:
        return f"TV7_{ref.runtime_v7_layer_id}"
    return ref.token


def _display_name(ref: PcbLayerRef) -> str:
    """A layer's own display name, the one Altium gives it unrenamed."""

    if ref.legacy_layer is not None:
        return ref.legacy_layer.to_display_name()
    if ref.family == PcbLayerFamily.INTERNAL_PLANE and ref.number is not None:
        return f"Internal Plane {ref.number}"
    if ref.family == PcbLayerFamily.MECHANICAL and ref.number is not None:
        return f"Mechanical {ref.number}"
    if ref.family != PcbLayerFamily.SIGNAL:
        return ref.token
    named = None if ref.signal_kind is None else _SIGNAL_NAMES.get(ref.signal_kind)
    if named is not None:
        return named
    return ref.token if ref.number is None else f"Mid-Layer {ref.number}"


def _layer_role(ref: PcbLayerRef) -> str:
    if ref.family in {PcbLayerFamily.SIGNAL, PcbLayerFamily.INTERNAL_PLANE}:
        return "copper"
    if ref.family == PcbLayerFamily.MECHANICAL:
        return "mechanical"
    layer = ref.legacy_layer
    if layer is None:
        return "other"
    if layer.is_overlay():
        return "silkscreen"
    if layer.is_solder_mask():
        return "soldermask"
    if layer.is_paste_mask():
        return "paste"
    if layer in {PcbLayer.DRILL_GUIDE, PcbLayer.DRILL_DRAWING}:
        return "drill"
    return "other"
