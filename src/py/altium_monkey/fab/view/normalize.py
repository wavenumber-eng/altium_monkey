"""A layer's draw stated as the Fab view's answer (``altium_monkey.fab_view.a0``).

``Normalizer`` takes the view's items of one layer key in draw order and
states each as the answer's items (``FabLayerItems``): a land (a pad's or
via's copper, or its mask or paste opening), one stroke per segment of a
swept path, a filled area, or a plane film's clear, placed on the board in
whole nanometres with the view's Geom kept. In plotted geometry a dot or a
butt- or square-capped stroke is stated as the areas it covers (D3) and each
region as its canonical simple regions (D2). An item the answer cannot state
is left out with a note, the rest kept.

Each draw item stays beside the items it became (``LayerEntry``), in draw
order: the view's queries read ids, owners and sources from it. Items name their
record by ``<collection>.<index>`` (``SourceIds``), a copy's prefixed by the
repeat that brought it (``e0[1,0]/pad.12``), and their component by its id.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeVar, cast

import msgspec
from msgspec import UNSET, UnsetType

from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.fab.geometry.placed import (
    DOT_NM,
    PLANE_CLEAR_KIND,
    PlacedArc,
    PlacedDisk,
    PlacedOutline,
    PlacedPiece,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    arc_sweep,
    land_identity,
    points_without_extent,
    segment_from_arc,
    segments_from_path,
    stroke_without_extent,
)
from altium_monkey.fab.view.regions import already_simple, canonical_regions
from altium_monkey.fab.view.resolved_inputs import ResolvedArcInput
from altium_monkey.fab.view.strokes import covered_shapes
from altium_monkey.fab.view.units import pcb_internal_to_nm
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabClear,
    FabLand,
    FabLayerItems,
    FabStroke,
)
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArc2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDirection2D,
    GeomDisk2D,
    GeomPath2D,
    GeomPathSegment2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomSweptPath2D,
    GeomSweptPathCap,
    GeomTrapezoid2D,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab.view.pcb_fab_view import (
        DegenerateStrokes,
        PcbFabDiagnostic,
        PcbFabView,
    )
    from altium_monkey.fab_view_contracts.generated import FabItemKind, FabTextRole

_T = TypeVar("_T")
# The Geom areas an item states as a land, an area or a clear.
AREA_TYPES = (
    GeomAnnulus2D,
    GeomDisk2D,
    GeomRectangle2D,
    GeomCapsule2D,
    GeomRoundedRectangle2D,
    GeomChamferedRectangle2D,
    GeomTrapezoid2D,
    GeomPlanarRegion,
)
# A placement whose coefficients are within this of identity's is identity.
_IDENTITY_COEFFICIENT = 1e-12
_IDENTITY_OFFSET_NM = 1e-6
# Coefficients of a rigid motion (rotation, possibly mirrored) agree to this.
_SIMILARITY = 1e-9
# A rectangle's corners within this of the rectangle its centre, sides and
# angle give (nm) are that rectangle.
_RECTANGLE_NM = 1.0
# A rotation within this many quarter turns of a whole number is that one.
QUARTER_TURN = 1e-9
# An item a layer's answer cannot state: left out, the rest kept; and one a
# plotted answer leaves out by ``degenerate_strokes="omit"``.
NoteCode = Literal["item_not_stated", "degenerate_geometry_skipped"]
ITEM_NOT_STATED: NoteCode = "item_not_stated"
DEGENERATE_SKIPPED: NoteCode = "degenerate_geometry_skipped"
# The record collections an item's source can come from, by their names.
SOURCE_COLLECTIONS: tuple[tuple[str, str], ...] = (
    ("pads", "pad"),
    ("vias", "via"),
    ("tracks", "track"),
    ("arcs", "arc"),
    ("fills", "fill"),
    ("regions", "region"),
    ("shapebased_regions", "shapebased_region"),
    ("texts", "text"),
    ("polygons", "polygon"),
    ("embedded_boards", "embedded_board"),
    ("component_bodies", "component_body"),
)
Source = tuple[str, int]
# The record collections whose strokes of one point Altium's IPC-2581 leaves
# out (``degenerate_strokes="omit"``, saved geometry); a Text's dots it keeps.
_SAVED_DEGENERATE_SOURCES = frozenset({"track", "arc"})


def round_nm(value: float) -> int:
    """A length or coordinate in whole nanometres, ties to even, as the
    view converts Altium's units (``pcb_internal_to_nm``)."""

    return int(round(value))


def point_nm(point: tuple[float, float]) -> GeomPoint2D:
    return GeomPoint2D(round_nm(point[0]), round_nm(point[1]))


def coordinate_nm(point: tuple[float, float]) -> Coordinate2D:
    return Coordinate2D(x=round_nm(point[0]), y=round_nm(point[1]))


def given(value: _T | None) -> _T | UnsetType:
    return UNSET if value is None else value


def net_name(net: object | None) -> str | None:
    name = getattr(net, "name", None)
    return name if isinstance(name, str) and name else None


def is_identity(transform: GeomAffine2D) -> bool:
    return (
        abs(transform.a - 1.0) <= _IDENTITY_COEFFICIENT
        and abs(transform.b) <= _IDENTITY_COEFFICIENT
        and abs(transform.c) <= _IDENTITY_COEFFICIENT
        and abs(transform.d - 1.0) <= _IDENTITY_COEFFICIENT
        and abs(transform.tx) <= _IDENTITY_OFFSET_NM
        and abs(transform.ty) <= _IDENTITY_OFFSET_NM
    )


def stated_placement(transform: GeomAffine2D) -> GeomAffine2D | UnsetType:
    """A placement as the view states it: none for the identity, else its
    offset in whole nanometres, half to even, as every coordinate the view
    states (``round_nm``). The draw's placements are whole already, its
    positions converted from Altium's units (``pcb_internal_to_nm``)."""

    if is_identity(transform):
        return UNSET
    return whole_offset(transform)


def whole_offset(transform: GeomAffine2D) -> GeomAffine2D:
    """The placement with its offset in whole nanometres, half to even, as
    the view states a placement (``stated_placement``)."""

    tx, ty = transform.tx, transform.ty
    if float(tx).is_integer() and float(ty).is_integer():
        return transform
    return GeomAffine2D(
        a=transform.a,
        b=transform.b,
        c=transform.c,
        d=transform.d,
        tx=float(round_nm(tx)),
        ty=float(round_nm(ty)),
    )


class Placement:
    """An item's placement onto the board, for the segments it places."""

    def __init__(self, transform: GeomAffine2D) -> None:
        a, b, c, d = transform.a, transform.b, transform.c, transform.d
        self.transform = transform
        determinant = a * d - b * c
        self.mirrored = determinant < 0.0
        self.scale = math.sqrt(abs(determinant))
        bound = _SIMILARITY * max(self.scale, 1.0)
        if self.mirrored:
            self.similar = abs(a + d) <= bound and abs(b - c) <= bound
        else:
            self.similar = abs(a - d) <= bound and abs(b + c) <= bound

    def point(self, x: float, y: float) -> GeomPoint2D:
        t = self.transform
        return GeomPoint2D(
            round_nm(t.a * x + t.c * y + t.tx),
            round_nm(t.b * x + t.d * y + t.ty),
        )

    def direction(self, direction: GeomDirection2D) -> GeomDirection2D:
        if not self.mirrored:
            return direction
        return "ccw" if direction == "cw" else "cw"

    def segment(self, segment: GeomPathSegment2D) -> GeomPathSegment2D | None:
        """The segment placed, or None for one a stroke cannot be."""

        if isinstance(segment, GeomPathSegmentLine):
            return segment
        if isinstance(segment, GeomPathSegmentCircularArc):
            return GeomPathSegmentCircularArc(
                center=self.point(segment.center[0], segment.center[1]),
                direction=self.direction(segment.direction),
                major_arc=segment.major_arc,
            )
        if isinstance(segment, GeomPathSegmentCircularArcByRadius):
            radius = round_nm(segment.radius * self.scale)
            if radius <= 0:
                return None
            return GeomPathSegmentCircularArcByRadius(
                radius=radius,
                direction=self.direction(segment.direction),
                major_arc=segment.major_arc,
            )
        return None


def stated_stroke(item: object) -> GeomSweptPath2D | None:
    """An item's stroke as its board's answer states it: its swept path, or
    its graphical arc as one arc segment, placed onto its board with every
    point and centre in whole nanometres, half to even. A copy's strokes are
    placed from these by the copy's stated placement and rounded once, as a
    copy's lands are its child's shapes placed by it. None for an item of
    another geometry, or one the answer cannot state (``Normalizer.add``
    notes it)."""

    geometry = getattr(item, "geometry", None)
    transform: GeomAffine2D = getattr(item, "source_to_board")
    if isinstance(geometry, GeomSweptPath2D):
        return _stated_path(geometry, Placement(transform))
    if isinstance(geometry, GeomArc2D):
        return _stated_arc(geometry, transform, getattr(item, "recipe", None))
    return None


def _stated_path(
    geometry: GeomSweptPath2D, placement: Placement
) -> GeomSweptPath2D | None:
    if not placement.similar:
        return None
    segments = [placement.segment(segment) for segment in geometry.path.segs]
    width = round_nm(geometry.width * placement.scale)
    if width <= 0 or any(segment is None for segment in segments):
        return None
    return GeomSweptPath2D(
        path=GeomPath2D(
            points=[placement.point(p[0], p[1]) for p in geometry.path.points],
            segs=cast("list[GeomPathSegment2D]", segments),
        ),
        width=width,
        cap=geometry.cap,
        join=geometry.join,
    )


def _stated_arc(
    geometry: GeomArc2D, transform: GeomAffine2D, recipe: object
) -> GeomSweptPath2D | None:
    if not isinstance(recipe, ResolvedArcInput):
        return None
    width = int(pcb_internal_to_nm(recipe.width_source_units.selected_value))
    try:
        segment = segment_from_arc(geometry, transform)
    except ValueError:
        return None
    if segment.center is None or width <= 0:
        return None
    major = abs(geometry.sweep_angle) > 180.0
    return GeomSweptPath2D(
        path=GeomPath2D(
            points=[point_nm(segment.start), point_nm(segment.end)],
            segs=[arc_segment(segment.center, segment.clockwise, major)],
        ),
        width=width,
        cap="round",
        join="round",
    )


def place_ring(ring: GeomRing2D, transform: GeomAffine2D) -> GeomRing2D | None:
    """A child board's ring placed on the panel, or None under a placement
    that is not a rigid motion."""

    placement = Placement(transform)
    if not placement.similar:
        return None
    segments: list[GeomPathSegment2D] = []
    for segment in ring.segs:
        placed = placement.segment(segment)
        if placed is None:
            return None
        segments.append(placed)
    return GeomRing2D(
        points=[placement.point(p[0], p[1]) for p in ring.points], segs=segments
    )


def arc_segment(
    center: tuple[float, float], clockwise: bool, major: bool
) -> GeomPathSegmentCircularArc:
    return GeomPathSegmentCircularArc(
        center=point_nm(center), direction="cw" if clockwise else "ccw", major_arc=major
    )


def _maybe_covered(path: GeomSweptPath2D) -> bool:
    """Whether a stated stroke may be a dot or capped, read from its points
    alone: a butt or square cap, a line no longer than ``DOT_NM`` or an arc
    of radius no more than half of it. Every other stroke stays a stroke
    (``covered_shapes``), and no other stroke has a centreline of one point."""

    if path.cap != "round":
        return True
    start, end = path.path.points[0], path.path.points[1]
    segment = path.path.segs[0]
    if isinstance(segment, GeomPathSegmentCircularArc):
        center = segment.center
        return math.dist((center[0], center[1]), (start[0], start[1])) <= DOT_NM / 2.0
    return math.dist((start[0], start[1]), (end[0], end[1])) <= DOT_NM


def _drawn_stroke(path: GeomSweptPath2D) -> PlacedStroke | None:
    """A one-segment stated stroke as the writers draw it, or ``None`` for
    another."""

    segments, width, cap = segments_from_path(path, GeomAffine2D.identity())
    if len(segments) != 1:
        return None
    (segment,) = segments
    return PlacedStroke(
        "",
        None,
        "",
        "",
        None,
        segment.start,
        segment.end,
        segment.center,
        segment.clockwise,
        width,
        cap,
    )


def _stated_area(shape: PlacedShape) -> tuple[GeomArea2D, GeomAffine2D | None]:
    """A dot's or a capped stroke's shape (a disk, a rectangle or an
    outline) as a Geom area and its placement, as Rust's producer states a
    view shape (``area_shape``): a disk at its centre; a rectangle at its
    centre, unturned when it is axis-aligned, else at the origin with its
    placement; any other ring the region of its outline. Raises
    ``ValueError`` for a shape the contract cannot state."""

    if isinstance(shape, PlacedDisk):
        return _stated_disk(shape), None
    if isinstance(shape, PlacedRect):
        return _stated_rectangle(shape.corners)
    if isinstance(shape, PlacedOutline):
        return _stated_region(shape.pieces, shape.holes), None
    raise ValueError(f"a {type(shape).__name__} is no capped stroke's shape")


def _stated_disk(disk: PlacedDisk) -> GeomArea2D:
    """A disk, or an annulus with a hole, its sizes to the nanometre
    (Rust's ``disk``)."""

    outer, inner = round_nm(disk.radius), round_nm(disk.hole)
    if outer <= 0:
        raise ValueError("a disk of no radius")
    if inner <= 0:
        return GeomDisk2D(center=coordinate_nm(disk.center), radius=outer)
    if inner >= outer:
        raise ValueError("an annulus whose hole fills it")
    return GeomAnnulus2D(
        center=coordinate_nm(disk.center), inner_radius=inner, outer_radius=outer
    )


def _stated_rectangle(
    corners: tuple[PlacedPoint, PlacedPoint, PlacedPoint, PlacedPoint],
) -> tuple[GeomArea2D, GeomAffine2D | None]:
    """A rectangle by its corners, as Rust's ``rectangle`` states it: its
    centre, its sides from the first corner and its angle along the first
    side, when the corners are that rectangle's within ``_RECTANGLE_NM``;
    else the region of its corners."""

    center = (
        (corners[0][0] + corners[1][0] + corners[2][0] + corners[3][0]) / 4.0,
        (corners[0][1] + corners[1][1] + corners[2][1] + corners[3][1]) / 4.0,
    )
    width = math.dist(corners[0], corners[1])
    height = math.dist(corners[1], corners[2])
    angle = math.atan2(corners[1][1] - corners[0][1], corners[1][0] - corners[0][0])
    cosine, sine = _rotation(angle)

    def corner(sx: float, sy: float) -> PlacedPoint:
        x, y = sx * width / 2.0, sy * height / 2.0
        return (center[0] + cosine * x - sine * y, center[1] + sine * x + cosine * y)

    expected = (corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1))
    mirrored = (corner(-1, 1), corner(1, 1), corner(1, -1), corner(-1, -1))

    def fits(ring: tuple[PlacedPoint, ...]) -> bool:
        return all(math.dist(a, b) <= _RECTANGLE_NM for a, b in zip(ring, corners))

    if not (fits(expected) or fits(mirrored)):
        return _stated_region(corners, ()), None
    # A rectangle turned a quarter is the other way round, unturned.
    if cosine == 0.0:
        sides, angle = (round_nm(height), round_nm(width)), 0.0
    else:
        sides = (round_nm(width), round_nm(height))
    if sides[0] <= 0 or sides[1] <= 0:
        raise ValueError("a rectangle of no width or height")
    cosine, sine = _rotation(angle)
    if sine == 0.0:
        return GeomRectangle2D(coordinate_nm(center), *sides), None
    placement = GeomAffine2D(
        a=cosine,
        b=sine,
        c=-sine,
        d=cosine,
        tx=float(round_nm(center[0])),
        ty=float(round_nm(center[1])),
    )
    return GeomRectangle2D(Coordinate2D(x=0, y=0), *sides), placement


def _rotation(angle: float) -> tuple[float, float]:
    """A rotation's cosine and sine, exact at a whole number of quarter turns."""

    quarters = angle / (math.pi / 2.0)
    if abs(quarters - round(quarters)) < QUARTER_TURN:
        return ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[round(quarters) % 4]
    return math.cos(angle), math.sin(angle)


def _stated_region(
    pieces: Sequence[PlacedPiece], holes: Sequence[Sequence[PlacedPiece]]
) -> GeomPlanarRegion:
    """An outline as a planar region, its exterior counter-clockwise and its
    holes clockwise (Rust's ``region``)."""

    exterior = list(pieces)
    if _twice_signed_area(exterior) < 0.0:
        exterior = _reversed_pieces(exterior)
    inner = [
        _reversed_pieces(hole) if _twice_signed_area(hole) > 0.0 else list(hole)
        for hole in holes
    ]
    return GeomPlanarRegion(
        outer=_stated_ring(exterior), holes=[_stated_ring(hole) for hole in inner]
    )


def _twice_signed_area(ring: Sequence[PlacedPiece]) -> float:
    """Twice a ring's signed area, each arc's segment included (Rust's
    ``twice_signed_area``)."""

    ends: list[tuple[PlacedPoint, PlacedPoint]] = []
    segments = 0.0
    for piece in ring:
        if isinstance(piece, PlacedArc):
            ends.append((piece.point_at(0.0), piece.point_at(1.0)))
            sweep = piece.sweep
            segments += piece.radius * piece.radius * (sweep - math.sin(sweep))
        else:
            ends.append((piece, piece))
    twice = segments
    for index, (first, last) in enumerate(ends):
        following = ends[(index + 1) % len(ends)][0]
        twice += first[0] * last[1] - last[0] * first[1]
        twice += last[0] * following[1] - following[0] * last[1]
    return twice


def _reversed_pieces(ring: Sequence[PlacedPiece]) -> list[PlacedPiece]:
    """A ring run the other way: its pieces in reverse order, each arc from
    its end back to its start."""

    return [
        PlacedArc(piece.center, piece.radius, piece.start + piece.sweep, -piece.sweep)
        if isinstance(piece, PlacedArc)
        else piece
        for piece in reversed(ring)
    ]


def _stated_ring(pieces: Sequence[PlacedPiece]) -> GeomRing2D:
    """A closed ring of pieces as a Geom ring, rounded to whole nanometres:
    each corner a point, each arc its start point and an arc to its end (a
    whole turn two half arcs); a point that rounds to the next goes (Rust's
    ``ring``)."""

    nodes: list[tuple[PlacedPoint, tuple[PlacedPoint, bool, bool] | None]] = []
    for piece in pieces:
        if not isinstance(piece, PlacedArc):
            nodes.append((piece, None))
            continue
        center, radius, start, sweep = (
            piece.center,
            piece.radius,
            piece.start,
            piece.sweep,
        )

        def at(angle: float) -> PlacedPoint:
            return (
                center[0] + radius * math.cos(angle),
                center[1] + radius * math.sin(angle),
            )

        ccw = sweep > 0.0
        if abs(sweep) >= math.tau - 1e-12:
            nodes.append((at(start), (center, ccw, False)))
            nodes.append((at(start + sweep / 2.0), (center, ccw, False)))
        else:
            nodes.append((at(start), (center, ccw, abs(sweep) > math.pi)))
        nodes.append((at(start + sweep), None))
    index = 0
    while len(nodes) > 1 and index < len(nodes):
        following = (index + 1) % len(nodes)
        if point_nm(nodes[index][0]) == point_nm(nodes[following][0]):
            del nodes[index]
            index = max(index - 1, 0)
        else:
            index += 1
    if len(nodes) < 2:
        raise ValueError("an outline of fewer than two points")
    return GeomRing2D(
        points=[point_nm(point) for point, _ in nodes],
        segs=[
            GeomPathSegmentLine()
            if arc is None
            else GeomPathSegmentCircularArc(
                center=point_nm(arc[0]),
                direction="ccw" if arc[1] else "cw",
                major_arc=arc[2],
            )
            for _, arc in nodes
        ],
    )


def _stroke(
    kind: str,
    who: _Who,
    start: GeomPoint2D,
    end: GeomPoint2D,
    segment: GeomPathSegment2D,
    width: int,
    cap: GeomSweptPathCap,
) -> FabStroke:
    """One segment swept: a circular arc whose ends meet is a full turn; a
    line whose ends meet is a dot."""

    full = start == end and not isinstance(segment, GeomPathSegmentLine)
    return FabStroke(
        kind=item_kind(kind),
        net=who.net,
        source=who.source,
        copy=who.copy,
        component=who.component,
        text_role=who.text_role,
        shape=GeomSweptPath2D(
            path=GeomPath2D(points=[start, end], segs=[segment]),
            width=width,
            cap=cap,
            join="round",
        ),
        full_turn=True if full else UNSET,
    )


def saved_degenerate(stroke: FabStroke) -> bool:
    """Whether a saved stroke is one Altium's IPC-2581 leaves out under
    ``degenerate_strokes="omit"``: a Track's or Arc's (by its source, a
    copy's too) whose centreline is one point (``points_without_extent``),
    a zero-length line or an arc of no radius, not a full turn."""

    source = stroke.source
    if not isinstance(source, str):
        return False
    collection = source.rpartition("/")[2].partition(".")[0]
    if collection not in _SAVED_DEGENERATE_SOURCES:
        return False
    start, end = stroke.shape.path.points
    segment = stroke.shape.path.segs[0]
    center = (
        (float(segment.center.x), float(segment.center.y))
        if isinstance(segment, GeomPathSegmentCircularArc)
        else None
    )
    return points_without_extent(
        (float(start.x), float(start.y)), (float(end.x), float(end.y)), center
    )


def item_kind(kind: str) -> FabItemKind:
    """A draw item's kind as an item's (``FabItemKind``, a closed set)."""

    return cast("FabItemKind", kind)


class SourceIds:
    """Collection and index of every record an item can name: the board's,
    the records its dimensions and layer stack tables draw, and each child
    board's records, which its copies name; and each component's index."""

    def __init__(self, view: PcbFabView, children: Iterable[AltiumPcbDoc]) -> None:
        self._refs: dict[int, Source] = {}
        self._components: dict[int, int] = {}
        for document in (view._pcbdoc, *children):
            for attribute, name in SOURCE_COLLECTIONS:
                for index, item in enumerate(getattr(document, attribute, None) or ()):
                    self._refs.setdefault(id(item), (name, index))
            for index, component in enumerate(document.components or ()):
                self._components.setdefault(id(component), index)
        for item_id, index in view._dimension_owners().items():
            self._refs.setdefault(item_id, ("dimension", index))
        for item_id, index in view._layer_stack_table_owners().items():
            self._refs.setdefault(item_id, ("smart_union", index))

    def ref(self, item: object) -> Source | None:
        """The record's collection and index, or None for no record."""

        return self._refs.get(id(item)) if item is not None else None

    def source(self, item: object, copy: str | None) -> str | UnsetType:
        """The record's id, ``<collection>.<index>``, prefixed by a copy."""

        ref = self.ref(item)
        if ref is None:
            return UNSET
        found = f"{ref[0]}.{ref[1]}"
        return found if copy is None else f"{copy}/{found}"

    def component(self, component: object, copy: str | None) -> str | UnsetType:
        """The component's id, ``component.<index>``, prefixed by a copy."""

        index = self._components.get(id(component)) if component is not None else None
        if index is None:
            return UNSET
        found = f"component.{index}"
        return found if copy is None else f"{copy}/{found}"


def source_ids(view: PcbFabView) -> SourceIds:
    """The view's ``SourceIds``, built once per view: its board's records
    and those of each child board its copies place."""

    found = view._source_ids
    if found is None:
        from altium_monkey.fab.view.embedded_boards import (
            board_copy_profiles,
            child_board_view,
        )

        children: dict[object, AltiumPcbDoc] = {}
        for occurrence, _ in board_copy_profiles(view):
            if occurrence.child_path not in children:
                child = child_board_view(view, occurrence)
                if child is not None:
                    children[occurrence.child_path] = child._pcbdoc
        found = SourceIds(view, children.values())
        view._source_ids = found
    return found


@dataclass(frozen=True, slots=True)
class _Who:
    """What names a layer item: its net, record, copy, component and, on a
    glyph item, its Text's role."""

    net: str | UnsetType
    source: str | UnsetType
    copy: str | UnsetType
    component: str | UnsetType
    text_role: FabTextRole | UnsetType


_NO_ONE = _Who(UNSET, UNSET, UNSET, UNSET, UNSET)


def text_role(record: object) -> FabTextRole | UnsetType:
    """A glyph item's Text role: its component's designator or comment, or
    any other Text; none for an item no Text draws."""

    if not isinstance(record, AltiumPcbText):
        return UNSET
    if record.is_designator:
        return "designator"
    if record.is_comment:
        return "comment"
    return "other"


@dataclass(frozen=True, slots=True)
class LayerNote:
    """Why a draw item, or one of its segments, is left out of the answer."""

    code: NoteCode
    why: str


@dataclass(slots=True)
class LayerEntry:
    """One draw item and how many items of each list it became, in draw
    order, with its notes. ``kind`` is the kind its items take."""

    item: object
    kind: str
    lands: int = 0
    strokes: int = 0
    areas: int = 0
    stroke_areas: int = 0
    clears: int = 0
    notes: list[LayerNote] = field(default_factory=list)


@dataclass(frozen=True)
class LayerAnswer:
    """A layer key's answer: its items, each draw item beside the items it
    became (``entries``, in draw order; each item's items are consecutive in
    their lists), the index in ``items.areas`` where the areas of capped
    strokes and dots start (D3), and the draw's own diagnostics. A drill
    film's diagnostics of its layer's artwork are its own too, kept apart in
    ``artwork_diagnostics`` (the view files them under the drill
    layer's token). Shared without copies: read-only."""

    items: FabLayerItems
    entries: tuple[LayerEntry, ...]
    stroke_area_start: int
    diagnostics: tuple[PcbFabDiagnostic, ...]
    artwork_diagnostics: tuple[PcbFabDiagnostic, ...] = ()

    def notes(self) -> list[PcbFabDiagnostic]:
        """Each draw item the answer leaves out, as a diagnostic of its key,
        in draw order (each item's notes as noted): the info
        ``degenerate_geometry_skipped``, else the error ``item_not_stated``,
        naming the item's record and copy."""

        from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

        found: list[PcbFabDiagnostic] = []
        for entry in self.entries:
            if not entry.notes:
                continue
            item = entry.item
            item_id = getattr(item, "id", "")
            copy = getattr(item, "board_copy", None)
            for note in entry.notes:
                skipped = note.code == DEGENERATE_SKIPPED
                found.append(
                    PcbFabDiagnostic(
                        note.code,
                        "info" if skipped else "error",
                        f"{item_id} is "
                        + ("left out of" if skipped else "not stated in")
                        + f" the Fab view: {note.why}",
                        None,
                        getattr(item, "source_object", None),
                        copy if isinstance(copy, str) else None,
                    )
                )
        return found


class _Listed[T]:
    """One list of a layer's items, each with its entry's index."""

    def __init__(self) -> None:
        self.items: list[T] = []
        self.entries: list[int] = []

    def add(self, item: T, entry: int) -> None:
        self.items.append(item)
        self.entries.append(entry)


class Normalizer:
    """A layer key's draw items stated as its answer (``LayerAnswer``).

    ``plotted`` states caps and dots as areas (D3) and, unless
    ``canonical`` is false, regions canonical (D2); ``degenerate`` is what
    becomes of a stroke whose centreline is one point when plotted
    (``BoardOptions.degenerate_strokes``)."""

    def __init__(
        self,
        key: str,
        ids: SourceIds,
        *,
        plotted: bool,
        degenerate: DegenerateStrokes,
        canonical: bool = True,
    ) -> None:
        self.key = key
        self._ids = ids
        self._plotted = plotted
        self._canonical_regions = plotted and canonical
        self._degenerate = degenerate
        self._entries: list[LayerEntry] = []
        self._lands: _Listed[FabLand] = _Listed()
        self._strokes: _Listed[FabStroke] = _Listed()
        self._areas: _Listed[FabArea] = _Listed()
        self._stroke_areas: _Listed[FabArea] = _Listed()
        self._clears: _Listed[FabClear] = _Listed()

    def _who(self, item: object) -> _Who:
        copy = getattr(item, "board_copy", None)
        record = getattr(item, "source_object", None)
        copy = copy if isinstance(copy, str) else None
        return _Who(
            net=given(net_name(getattr(item, "net", None))),
            source=self._ids.source(record, copy),
            copy=given(copy),
            component=self._ids.component(getattr(item, "component", None), copy),
            text_role=text_role(record),
        )

    def _entry(self, item: object, kind: str) -> int:
        self._entries.append(LayerEntry(item, kind))
        return len(self._entries) - 1

    def _note_entry(self, entry: int, code: NoteCode, why: str) -> None:
        self._entries[entry].notes.append(LayerNote(code, why))

    def add(self, item: object, kind: str) -> None:
        """One draw item: a land, strokes, an area or a clear."""

        entry = self._entry(item, kind)
        geometry = getattr(item, "geometry")
        transform: GeomAffine2D = getattr(item, "source_to_board")
        if isinstance(geometry, GeomSweptPath2D):
            self._add_strokes(entry, item, kind, geometry, transform)
            return
        if isinstance(geometry, GeomArc2D):
            self._add_arc(entry, item, kind, geometry, transform)
            return
        if not isinstance(geometry, AREA_TYPES):
            self._note_entry(
                entry, ITEM_NOT_STATED, f"its {type(geometry).__name__} is no area"
            )
            return
        who = self._who(item)
        placement = stated_placement(transform)
        if kind.endswith("_land"):
            role, _, pin = land_identity(
                getattr(item, "source_object", None), getattr(item, "component", None)
            )
            self._lands.add(
                FabLand(
                    kind=item_kind(kind),
                    net=who.net,
                    source=who.source,
                    copy=who.copy,
                    component=who.component,
                    text_role=who.text_role,
                    shape=geometry,
                    placement=placement,
                    role=given(role),
                    pin=given(pin),
                ),
                entry,
            )
        elif kind == PLANE_CLEAR_KIND:
            self._clears.add(
                FabClear(
                    shape=geometry,
                    placement=placement,
                    function=getattr(item, "function"),
                    net=who.net,
                    source=who.source,
                    copy=who.copy,
                ),
                entry,
            )
        else:
            self._areas.add(
                FabArea(
                    kind=item_kind(kind),
                    net=who.net,
                    source=who.source,
                    copy=who.copy,
                    component=who.component,
                    text_role=who.text_role,
                    shape=geometry,
                    placement=placement,
                ),
                entry,
            )

    def _add_strokes(
        self,
        entry: int,
        item: object,
        kind: str,
        geometry: GeomSweptPath2D,
        transform: GeomAffine2D,
    ) -> None:
        """One stroke per segment of the path, placed on the board."""

        placement = Placement(transform)
        if not placement.similar:
            self._note_entry(
                entry, ITEM_NOT_STATED, "its placement is not a rigid motion"
            )
            return
        width = round_nm(geometry.width * placement.scale)
        points = [placement.point(p[0], p[1]) for p in geometry.path.points]
        who = self._who(item)
        for index, segment in enumerate(geometry.path.segs):
            start, end = points[index], points[index + 1]
            placed = placement.segment(segment)
            if placed is None or width <= 0:
                self._note_entry(
                    entry,
                    ITEM_NOT_STATED,
                    f"its {type(segment).__name__} segment is no stroke",
                )
                continue
            self._push_stroke(
                entry, _stroke(kind, who, start, end, placed, width, geometry.cap)
            )

    def _add_arc(
        self,
        entry: int,
        item: object,
        kind: str,
        geometry: GeomArc2D,
        transform: GeomAffine2D,
    ) -> None:
        """A graphical arc: one round stroke of its resolved width."""

        recipe = getattr(item, "recipe", None)
        if not isinstance(recipe, ResolvedArcInput):
            self._note_entry(entry, ITEM_NOT_STATED, "the arc has no resolved width")
            return
        width = int(pcb_internal_to_nm(recipe.width_source_units.selected_value))
        try:
            segment = segment_from_arc(geometry, transform)
        except ValueError as error:
            self._note_entry(entry, ITEM_NOT_STATED, str(error))
            return
        if segment.center is None or width <= 0:
            self._note_entry(entry, ITEM_NOT_STATED, "the arc has no width")
            return
        major = abs(geometry.sweep_angle) > 180.0
        self._push_stroke(
            entry,
            _stroke(
                kind,
                self._who(item),
                point_nm(segment.start),
                point_nm(segment.end),
                arc_segment(segment.center, segment.clockwise, major),
                width,
                "round",
            ),
        )

    def add_mark(self, mark: PlacedStroke) -> None:
        """A drill film's mark over a hole: one stroke on the board."""

        entry = self._entry(mark, mark.kind)
        width = round_nm(mark.width)
        start, end = point_nm(mark.start), point_nm(mark.end)
        if mark.center is None:
            segment: GeomPathSegment2D = GeomPathSegmentLine()
        else:
            sweep = arc_sweep(mark.start, mark.end, mark.center, mark.clockwise)
            segment = arc_segment(mark.center, mark.clockwise, abs(sweep) > math.pi)
        if width <= 0:
            self._note_entry(entry, ITEM_NOT_STATED, "the mark has no width")
            return
        who = _Who(given(mark.net or None), UNSET, UNSET, UNSET, UNSET)
        self._push_stroke(
            entry, _stroke(mark.kind, who, start, end, segment, width, mark.cap)
        )

    def _saved_omitted(self, entry: int, stroke: FabStroke) -> bool:
        """Whether a saved answer read with ``degenerate_strokes="omit"``
        leaves the stroke out (``saved_degenerate``), noted so."""

        if self._plotted or self._degenerate != "omit":
            return False
        if not saved_degenerate(stroke):
            return False
        self._note_entry(
            entry,
            DEGENERATE_SKIPPED,
            "its centreline is one point and degenerate_strokes is omit, as "
            "Altium's IPC-2581 leaves out such a Track or Arc",
        )
        return True

    def _push_stroke(self, entry: int, stroke: FabStroke) -> None:
        """A stroke, or when plotted (D3) the areas a dot or a butt- or
        square-capped stroke covers (``covered_shapes``), each keeping its
        kind and names, after the layer's own areas, as Rust states them.
        Under ``degenerate_strokes="omit"`` a plotted answer leaves every
        stroke whose centreline is one point out, with the info
        ``degenerate_geometry_skipped``, as Altium's Gerber leaves it out;
        a saved answer leaves out such a stroke of a Track or Arc and keeps
        a Text's, as Altium's IPC-2581 does (``saved_degenerate``)."""

        if self._saved_omitted(entry, stroke):
            return
        drawn = (
            _drawn_stroke(stroke.shape)
            if self._plotted and _maybe_covered(stroke.shape)
            else None
        )
        if drawn is None:
            self._strokes.add(stroke, entry)
            return
        if stroke_without_extent(drawn) and self._degenerate == "omit":
            self._note_entry(
                entry,
                DEGENERATE_SKIPPED,
                "its centreline is one point and degenerate_strokes is omit, as "
                "Altium's Gerber leaves it out",
            )
            return
        shapes = covered_shapes(drawn)
        if shapes is None:
            self._strokes.add(stroke, entry)
            return
        self._push_covered(entry, stroke, shapes)

    def _push_covered(
        self, entry: int, stroke: FabStroke, shapes: Sequence[PlacedShape]
    ) -> None:
        """The areas a plotted stroke covers, each keeping its names."""

        for shape in shapes:
            try:
                area, placement = _stated_area(shape)
            except ValueError as error:
                self._note_entry(entry, ITEM_NOT_STATED, str(error))
                continue
            self._stroke_areas.add(
                FabArea(
                    kind=stroke.kind,
                    net=stroke.net,
                    source=stroke.source,
                    copy=stroke.copy,
                    component=stroke.component,
                    text_role=stroke.text_role,
                    shape=area,
                    placement=UNSET if placement is None else placement,
                ),
                entry,
            )

    def finish(self, diagnostics: Iterable[PcbFabDiagnostic] = ()) -> LayerAnswer:
        """The answer: when plotted, each region canonical (D2), its parts
        keeping their item's entry; each entry's counts."""

        if self._canonical_regions:
            _canonical(self._lands)
            _canonical(self._areas)
            _canonical(self._stroke_areas)
            _canonical(self._clears)
        entries = self._entries
        _count(entries, self._lands, "lands")
        _count(entries, self._strokes, "strokes")
        _count(entries, self._areas, "areas")
        _count(entries, self._stroke_areas, "stroke_areas")
        _count(entries, self._clears, "clears")
        items = FabLayerItems(
            key=self.key,
            lands=_stated(self._lands.items),
            strokes=_stated(self._strokes.items),
            areas=_stated([*self._areas.items, *self._stroke_areas.items]),
            clears=_stated(self._clears.items),
        )
        return LayerAnswer(
            items, tuple(entries), len(self._areas.items), tuple(diagnostics)
        )


def _count[T](entries: list[LayerEntry], listed: _Listed[T], name: str) -> None:
    """Each entry's count of the list's items (``LayerEntry.<name>``)."""

    for entry, count in Counter(listed.entries).items():
        setattr(entries[entry], name, count)


def _stated[T](items: list[T]) -> tuple[T, ...] | UnsetType:
    return tuple(items) if items else UNSET


def _canonical[I: (FabLand, FabArea, FabClear)](listed: _Listed[I]) -> None:
    """Each region of the list as its canonical simple regions (D2), in
    place, each part keeping its item's names and entry; a region that
    encloses nothing goes. Regions already simple pass through untouched
    (``already_simple``, one test for the whole list)."""

    regions = [
        index
        for index, item in enumerate(listed.items)
        if isinstance(item.shape, GeomPlanarRegion)
    ]
    shapes = [cast(GeomPlanarRegion, listed.items[index].shape) for index in regions]
    simple = {index for index, passed in zip(regions, already_simple(shapes)) if passed}
    items: list[I] = []
    entries: list[int] = []
    for index, (item, entry) in enumerate(zip(listed.items, listed.entries)):
        parts = None if index in simple else canonical_parts(item)
        if parts is None:
            items.append(item)
            entries.append(entry)
            continue
        items.extend(parts)
        entries.extend(entry for _ in parts)
    listed.items, listed.entries = items, entries


def canonical_parts[I: (FabLand, FabArea, FabClear)](item: I) -> list[I] | None:
    """A region item's canonical simple regions (``canonical_regions``,
    D2), each an item with its names, placed on the board; None for an item
    that is no region or is stated as it is."""

    shape = item.shape
    if not isinstance(shape, GeomPlanarRegion):
        return None
    placement = item.placement
    regions = canonical_regions(
        shape,
        GeomAffine2D.identity() if isinstance(placement, UnsetType) else placement,
    )
    if regions is None:
        return None
    return [
        msgspec.structs.replace(item, shape=region, placement=UNSET)
        for region in regions
    ]


__all__ = [
    "AREA_TYPES",
    "DEGENERATE_SKIPPED",
    "ITEM_NOT_STATED",
    "LayerAnswer",
    "LayerEntry",
    "LayerNote",
    "Normalizer",
    "Placement",
    "QUARTER_TURN",
    "SOURCE_COLLECTIONS",
    "SourceIds",
    "arc_segment",
    "canonical_parts",
    "coordinate_nm",
    "given",
    "is_identity",
    "net_name",
    "place_ring",
    "point_nm",
    "round_nm",
    "source_ids",
    "stated_placement",
    "stated_stroke",
    "text_role",
    "whole_offset",
]
