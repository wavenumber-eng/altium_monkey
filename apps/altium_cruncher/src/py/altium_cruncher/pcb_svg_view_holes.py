"""pcb-svg's DRILLS and SLOTS from the board's Fab view (plan
fab-view-unified, step svg V2b-2b): ``holes()`` on each surface the output
asks for, their path data from the Fab SVG writer, with the renderer's
display rules restated from the view's answers.

A hole shows on a copper key its drill pair spans (a pad's hole on every
copper layer, a via's on its span, a back drill's on its own); a via filled
by its IPC-4761 protection (types 5, 6a, 6b, 7) shows no bore; with
``respect_tenting`` a plated hole shows on the top or bottom copper only
where an opening of that face's solder mask films covers it
(``BoreOpenings``). Each hole is drawn once, on the first surface that shows
it, grouped by plating and, outlined, by its outline width (at most the
hole's size), each group one fragment.

``BoreOpenings`` also says which bores open the board from one face to the
other, as the illustrations' occlusion reads them.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from weakref import WeakKeyDictionary

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedShapeError,
    PlacedRect,
    segments_from_path,
    shape_from_geometry,
)
from altium_monkey.fab.svg import svg_hole_paths, svg_layer_elements
from altium_monkey.geom import GeomAffine2D, geometry_bounds
from altium_monkey.geom.generated import GeomCapsule2D, GeomRectangle2D
from msgspec import UnsetType
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

from .pcb_svg_helpers import fab_page, style_bool, style_float, style_plating_color
from .pcb_svg_view_artwork import (
    ViewArtwork,
    hole_link_values,
    object_ref,
    source_object_type,
    spans_key,
)

if TYPE_CHECKING:
    from .pcb_svg_frame import SvgFrame
    from altium_monkey.fab.geometry.placed import (
        PlacedOutline,
        PlacedPiece,
        PlacedSegment,
        PlacedShape,
    )
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabArea,
        FabHole,
        FabLand,
        FabStroke,
    )

# IPC-4761 protections that fill the bore.
_FILLED = frozenset({"type_5", "type_6a", "type_6b", "type_7"})
# IPC-4761 protections that plug the bore: no open space, though its drill
# may still show.
_PLUGGED = frozenset({"type_3a", "type_3b", "type_4a", "type_4b"})
# Each outer copper key's face, for ``respect_tenting``.
_FACES = {"TOP": "top", "BOTTOM": "bottom"}
# An arc of an opening's outline is flattened at most this many radians a step.
_ARC_STEP = math.pi / 64
_RECORD = re.compile(r"([a-z_]+)\.(\d+)")


@dataclass(frozen=True)
class _Style:
    category: str
    untented: bool
    outline: bool
    width_mm: float
    opacity: float


def holes_from_view(
    art: ViewArtwork,
    ctx: SvgFrame,
    refs: Sequence[PcbLayerRef],
    styles: dict[str, dict[str, object]],
    *,
    slot: bool,
) -> tuple[list[str], int]:
    """The drills (or slots) shown on ``refs``' surfaces: one fragment per
    surface and group, and how many holes they draw."""

    if not refs:
        return [], 0
    style = _style(styles, slot)
    paths = _paths(art, ctx)
    drawing = _Drawing(
        art,
        ctx,
        styles,
        style,
        [
            (i, hole, data)
            for i, (hole, data) in enumerate(paths)
            if _is_slot(hole) == slot
        ],
        _shown(art),
    )
    fragments: list[str] = []
    for surface, ref in enumerate(dict.fromkeys(refs)):
        for ordinal, group in enumerate(drawing.groups()):
            namespace = f"{style.category}.{surface}.{ref.token}.{ordinal}"
            fragments.append(drawing.fragment(ref, group, namespace))
    return fragments, len(drawing.drawn)


@dataclass
class _Drawing:
    """One token's holes, drawn surface by surface, each hole once."""

    art: ViewArtwork
    ctx: SvgFrame
    styles: dict[str, dict[str, object]]
    style: _Style
    holes: list[tuple[int, FabHole, str]]
    shown: _Shown
    drawn: set[int] = field(default_factory=set)

    def groups(self) -> list[tuple[bool, float | None]]:
        """Plated first, then by outline width."""

        style = self.style
        return sorted(
            {
                (hole.plated, _width(hole, style) if style.outline else None)
                for _, hole, _ in self.holes
            },
            key=lambda group: (not group[0], group[1] or 0.0),
        )

    def fragment(
        self, ref: PcbLayerRef, group: tuple[bool, float | None], namespace: str
    ) -> str:
        """One surface's group: its holes not drawn on an earlier surface."""

        plated, width = group
        chosen = [
            (index, hole, data)
            for index, hole, data in self.holes
            if index not in self.drawn
            and _in_group(hole, group, self.style)
            and self.shown.on(hole, ref.token, self.style.untented)
        ]
        self.drawn.update(index for index, _, _ in chosen)
        color = style_plating_color(self.styles, self.style.category, plated=plated)
        paint = _paint(self.ctx, color, self.style, width)
        used = {namespace}
        content = "\n".join(
            _element(
                self.art, self.ctx, ref, hole, data, namespace, paint, self.style, used
            )
            for _, hole, data in chosen
        )
        return f'<g id="{html.escape(namespace, quote=True)}">\n{content}\n</g>'


def _in_group(hole: FabHole, group: tuple[bool, float | None], style: _Style) -> bool:
    plated, width = group
    return hole.plated == plated and (width is None or _width(hole, style) == width)


def drill_marks_from_view(
    art: ViewArtwork,
    ctx: SvgFrame,
    marks: Literal["guide", "drawing"],
    namespace: str,
    color: str,
) -> str:
    """The drill guide (a cross per hole) or drill drawing (a symbol per
    hole) of every drill pair as one film: each pair's ``DRILLGUIDE<n>`` or
    ``DRILLDRAWING<n>`` key, in ``drill_pairs()``' order, painted
    ``color``, as Gerber's drill guide and drawing read them."""

    prefix = "DRILLGUIDE" if marks == "guide" else "DRILLDRAWING"
    page = fab_page(ctx, color)
    keys = [f"{prefix}{pair.id}" for pair in art.query.drill_pairs()]
    body = "\n".join(
        element
        for key in keys
        if key in art.keys
        for element in svg_layer_elements(art.query, key, page)
    )
    return f'<g id="{html.escape(namespace, quote=True)}">\n{body}\n</g>'


def _paths(art: ViewArtwork, ctx: SvgFrame) -> list[tuple[FabHole, str]]:
    """Each hole's path data on the output's page, once per page."""

    page = fab_page(ctx)
    key = ("holes.paths", page.origin_nm, page.decimal_digits)
    found = art.cache.get(key)
    if not isinstance(found, list):
        found = svg_hole_paths(art.query, page)
        art.cache[key] = found
    return found


def _shown(art: ViewArtwork) -> _Shown:
    """The display rules of the board's holes, gathered once."""

    found = art.cache.get("holes.shown")
    if not isinstance(found, _Shown):
        found = _Shown(art)
        art.cache["holes.shown"] = found
    return found


def _style(styles: dict[str, dict[str, object]], slot: bool) -> _Style:
    category = "slots" if slot else "drills"
    return _Style(
        category=category,
        untented=style_bool(styles, category, "respect_tenting", False),
        outline=style_bool(styles, category, "outline", False),
        width_mm=style_float(styles, category, "outline_width_mm", 0.10),
        opacity=max(0.0, min(1.0, style_float(styles, category, "opacity", 1.0))),
    )


def _is_slot(hole: FabHole) -> bool:
    return isinstance(hole.shape, GeomCapsule2D)


def _width(hole: FabHole, style: _Style) -> float:
    """The outline width the renderer draws: at most the hole's size."""

    shape = hole.shape
    radius = getattr(shape, "radius", None)
    size_nm = radius * 2 if isinstance(radius, int) else int(getattr(shape, "width", 0))
    return max(0.01, min(float(style.width_mm), size_nm / 1_000_000.0))


def _paint(ctx: SvgFrame, color: str, style: _Style, width: float | None) -> str:
    """A hole's paint: filled, or outlined at the group's width."""

    opacity = ctx.fmt(style.opacity)
    escaped = html.escape(color, quote=True)
    if width is None:
        return f'fill="{escaped}" fill-opacity="{opacity}" stroke="none"'
    stroke = ctx.fmt(round(width * 1_000_000) / 1_000_000)
    return (
        f'fill="none" stroke="{escaped}" stroke-opacity="{opacity}" '
        f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round"'
    )


class _Shown:
    """Whether a hole shows on a surface: the view's rules, its answers
    gathered once."""

    def __init__(self, art: ViewArtwork) -> None:
        self.art = art
        holes = art.query.holes()
        self.filled = {
            (hole.source, hole.copy)
            for hole in holes
            if hole.role == "via"
            and getattr(hole.via_protection, "type", None) in _FILLED
        }

    def on(self, hole: FabHole, key: str, untented: bool) -> bool:
        if not spans_key(self.art, hole, key):
            return False
        if (
            hole.role in ("via", "backdrill")
            and (hole.source, hole.copy) in self.filled
        ):
            return False
        if not untented or key not in _FACES or not hole.plated:
            return True
        return bore_openings(self.art.query).covered(hole, _FACES[key])


class BoreOpenings:
    """Where a board's solder mask leaves its holes open, as Altium's Gerber
    writes the mask: a hole is uncovered on a face where an opening of that
    face's mask films (its solder mask key and every numbered substack film
    of it) covers the hole's centre, whichever record makes the opening (a
    via in a pad's opening is uncovered). Each face's openings are gathered
    once, in a spatial index (``bore_openings``)."""

    def __init__(self, query: FabView) -> None:
        self._query = query
        self._spans = {
            pair.id: frozenset(pair.span_keys) for pair in query.drill_pairs()
        }
        self._faces: dict[str, _FaceOpenings] = {}
        self._centres: dict[str, tuple[float, float]] = {}

    def covered(self, hole: FabHole, side: str) -> bool:
        """Whether an opening of ``side``'s mask films covers the hole."""
        centre = self._centres.get(hole.id)
        if centre is None:
            centre = self._centres[hole.id] = _hole_centre(hole)
        return self._face(side).covers(centre)

    def opens(self, hole: FabHole, side: str) -> bool:
        """Whether a hole opens the board from ``side`` to the other face: a
        bore through both outer copper layers (not a back drill), not filled
        or plugged by its IPC-4761 protection, and uncovered on ``side``; a
        non-plated pad's bore is always uncovered."""
        span = self._spans.get(hole.drill_pair, frozenset())
        if hole.role == "backdrill" or not {"TOP", "BOTTOM"} <= span:
            return False
        if hole.role == "via" and _protection(hole) in _FILLED | _PLUGGED:
            return False
        return (hole.role == "pad" and not hole.plated) or self.covered(hole, side)

    def _face(self, side: str) -> _FaceOpenings:
        found = self._faces.get(side)
        if found is None:
            found = self._faces[side] = _FaceOpenings.of(self._query, side)
        return found


@dataclass(frozen=True)
class _FaceOpenings:
    """One face's mask openings, indexed by their bounds."""

    tree: STRtree | None

    @staticmethod
    def of(query: FabView, side: str) -> _FaceOpenings:
        shapes: list[BaseGeometry] = []
        for row in query.layers():
            if row.role != "solder_mask" or row.side != side:
                continue
            items = query.layer(row.key)
            for item in (*(items.lands or ()), *(items.areas or ())):
                shapes.extend(_area_shape(item))
            for stroke in items.strokes or ():
                shapes.extend(_stroke_shape(stroke))
        return _FaceOpenings(STRtree(shapes) if shapes else None)

    def covers(self, point: tuple[float, float]) -> bool:
        if self.tree is None:
            return False
        return len(self.tree.query(Point(point), predicate="covered_by")) > 0


_OPENINGS: WeakKeyDictionary[FabView, BoreOpenings] = WeakKeyDictionary()


def bore_openings(query: FabView) -> BoreOpenings:
    """The board's bore openings (``BoreOpenings``), gathered once per view."""
    found = _OPENINGS.get(query)
    if found is None:
        found = _OPENINGS[query] = BoreOpenings(query)
    return found


def _protection(hole: FabHole) -> str | None:
    protection = hole.via_protection
    return None if isinstance(protection, UnsetType) else protection.type


def _placement(item: FabLand | FabArea | FabHole) -> GeomAffine2D:
    placement = item.placement
    return GeomAffine2D.identity() if isinstance(placement, UnsetType) else placement


def _hole_centre(hole: FabHole) -> tuple[float, float]:
    """A hole's centre: the middle of its drilled outline's box, in nm."""
    box = geometry_bounds(hole.shape, xform=_placement(hole))
    return (box.min.x + box.max.x) / 2.0, (box.min.y + box.max.y) / 2.0


def _area_shape(item: FabLand | FabArea) -> list[BaseGeometry]:
    """A mask land's or area's opening as a polygon; none for a shape the
    placed shapes cannot hold."""
    try:
        shape = shape_from_geometry(item.shape, _placement(item))
    except PlacedShapeError:
        return []
    return [_polygon(shape)]


def _polygon(shape: PlacedShape) -> BaseGeometry:
    if isinstance(shape, PlacedDisk):
        disk = Point(shape.center).buffer(shape.radius)
        return (
            disk.difference(Point(shape.center).buffer(shape.hole))
            if shape.hole > 0
            else disk
        )
    if isinstance(shape, PlacedRect):
        return Polygon(shape.corners)
    if isinstance(shape, PlacedCapsule):
        return LineString([shape.start, shape.end]).buffer(shape.radius)
    return _outline_polygon(shape)


def _outline_polygon(shape: PlacedOutline) -> BaseGeometry:
    exterior = _flat(shape.pieces)
    holes = [ring for ring in map(_flat, shape.holes) if len(ring) >= 3]
    polygon = Polygon(exterior, holes) if len(exterior) >= 3 else Polygon()
    return polygon if polygon.is_valid else polygon.buffer(0)


def _flat(pieces: Sequence[PlacedPiece]) -> list[tuple[float, float]]:
    """An outline ring's corners and its arcs flattened, in nm."""
    points: list[tuple[float, float]] = []
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            steps = max(2, math.ceil(abs(piece.sweep) / _ARC_STEP))
            points.extend(piece.point_at(step / steps) for step in range(steps + 1))
        else:
            points.append((float(piece[0]), float(piece[1])))
    return points


def _stroke_shape(stroke: FabStroke) -> list[BaseGeometry]:
    """A mask stroke's opening: its centre line swept by its width."""
    try:
        segments, width, _cap = segments_from_path(
            stroke.shape, GeomAffine2D.identity()
        )
    except PlacedShapeError:
        return []
    return [_segment_line(segment).buffer(width / 2.0) for segment in segments]


def _segment_line(segment: PlacedSegment) -> BaseGeometry:
    if segment.center is None:
        return LineString([segment.start, segment.end])
    cx, cy = segment.center
    radius = math.hypot(segment.start[0] - cx, segment.start[1] - cy)
    start = math.atan2(segment.start[1] - cy, segment.start[0] - cx)
    end = math.atan2(segment.end[1] - cy, segment.end[0] - cx)
    sweep = (
        (start - end) % (2 * math.pi)
        if segment.clockwise
        else (end - start) % (2 * math.pi)
    )
    sweep = sweep or 2 * math.pi
    sign = -1.0 if segment.clockwise else 1.0
    steps = max(2, math.ceil(sweep / _ARC_STEP))
    return LineString(
        [
            (
                cx + radius * math.cos(start + sign * sweep * step / steps),
                cy + radius * math.sin(start + sign * sweep * step / steps),
            )
            for step in range(steps + 1)
        ]
    )


def _element(
    art: ViewArtwork,
    ctx: SvgFrame,
    ref: PcbLayerRef,
    hole: FabHole,
    data: str,
    namespace: str,
    paint: str,
    style: _Style,
    used: set[str],
) -> str:
    kind = "pad" if hole.role == "pad" else "via"
    identity = _unique(f"{namespace}.{_identity(ctx, ref, hole, kind)}", used)
    used.add(identity)
    parts = [f'id="{html.escape(identity, quote=True)}"']
    if ctx.options.metadata:
        source = hole.source if isinstance(hole.source, str) else hole.id
        ref_id = object_ref(
            art.revision, f"holes.{ref.token}", hole.id, str(hole.copy or "")
        )
        record = (
            source.removeprefix(f"{hole.copy}/")
            if isinstance(hole.copy, str)
            else source
        )
        parts.append(_metadata(identity, ref_id, source_object_type(record)))
    values = _values(art, ctx, ref, hole, kind, style)
    parts.extend(
        f'{name}="{html.escape(value, quote=True)}"' for name, value in values.items()
    )
    return f'<path {" ".join(parts)} d="{data}" fill-rule="evenodd" {paint}/>'


def _identity(ctx: SvgFrame, ref: PcbLayerRef, hole: FabHole, kind: str) -> str:
    """The renderer's hole id: ``pcb-<kind>-<index>-L<layer>-hole`` (a back
    drill's ``-backdrill-hole``), from the hole's id where it names no
    record of the board's own (a copy's)."""

    layer_id = ctx.layer_identifier_for_ref(ref)
    layer = f"-L{int(layer_id)}" if layer_id is not None else ""
    role = "backdrill-hole" if hole.role == "backdrill" else "hole"
    match = _RECORD.fullmatch(hole.source) if isinstance(hole.source, str) else None
    if match is not None and not isinstance(hole.copy, str):
        return f"pcb-{kind}-{match.group(2)}{layer}-{role}"
    # A copy's hole as the renderer named it: ``<copy>/hole.<record>``.
    named = hole.id
    if isinstance(hole.copy, str):
        named = f"{hole.copy}/hole.{hole.id.removeprefix(hole.copy + '/')}"
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", named).strip("-").lower()
    return f"pcb-{kind}-{safe}{layer}-{role}"


def _unique(identity: str, used: set[str]) -> str:
    if identity not in used:
        return identity
    count = 2
    while f"{identity}~{count}" in used:
        count += 1
    return f"{identity}~{count}"


def _metadata(identity: str, ref: str, object_type: str) -> str:
    import json

    links = [{"object_ref": ref, "object_type": object_type, "role": "primary"}]
    return " ".join(
        (
            f'data-element-key="{html.escape(identity, quote=True)}"',
            f'data-object-ref="{html.escape(ref, quote=True)}"',
            f'data-object-type="{html.escape(object_type, quote=True)}"',
            'data-ir-object-links="'
            + html.escape(
                json.dumps(links, sort_keys=True, separators=(",", ":")), quote=True
            )
            + '"',
        )
    )


def _values(
    art: ViewArtwork,
    ctx: SvgFrame,
    ref: PcbLayerRef,
    hole: FabHole,
    kind: str,
    style: _Style,
) -> Mapping[str, str]:
    """The renderer's hole values: the primitive, the layer's, the net's and
    component's, then the hole's own, then a pad's designator."""

    values = {"data-primitive": f"{kind}-hole"}
    values.update(ctx.layer_metadata_values_for_ref(ref))
    land = art.land(hole.source, hole.copy)
    values.update(hole_link_values(art, hole, land))
    values.update(
        {
            "data-hole-owner": kind,
            "data-hole-kind": _hole_kind(hole),
            "data-hole-plating": "plated" if hole.plated else "non-plated",
            "data-hole-render": "stroke" if style.outline else "fill",
        }
    )
    values.update(_pad_values(art, hole, land, kind))
    return values


def _hole_kind(hole: FabHole) -> str:
    if isinstance(hole.shape, GeomCapsule2D):
        return "slot"
    if isinstance(hole.shape, GeomRectangle2D):
        return "square"
    return "round"


def _pad_values(
    art: ViewArtwork, hole: FabHole, land: FabLand | None, kind: str
) -> dict[str, str]:
    """A pad hole's designator: its pin's name from ``placements()``, else
    its land's."""

    if kind != "pad":
        return {}
    owner = art.pin_owners.get(hole.source) if isinstance(hole.source, str) else None
    pin = owner[1] if owner is not None else land.pin if land is not None else None
    if not isinstance(pin, str) or not pin:
        return {}
    return {"data-pad-designator": pin, "data-pad-number": pin}
