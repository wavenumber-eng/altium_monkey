"""Placed geometry: shapes placed on the board, the Fab view's build buffer
and the writers' own items.

Lands, strokes, areas and holes in the shapes disk, rect, capsule and
outline. Coordinates are board nanometres in Altium's board frame (+Y up)
and angles are radians. The view's draw builds its products in them, and
the Gerber, NC drill and SVG writers place each of the view's items in them
(``fab._view_items``) before they lower it; they are never written or read
as JSON. Their Rust twins live in ``altium_monkey_fab::geometry::placed``
(a ``PlacedShape`` variant for each of ``PlacedDisk``, ``PlacedRect``,
``PlacedCapsule`` and ``PlacedOutline``).

``shape_from_geometry`` places a Geom shape by its placement, and the
``*_from_*`` functions state placed analytic geometry in these shapes. They
change no meaning: a shape they cannot state (an elliptical or Bezier
segment, or a circle under a placement that is not a rigid motion) raises
``PlacedShapeError`` for that shape alone.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, TypeAlias

from altium_monkey.altium_pcb_enums import PcbRegionKind
from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.altium_record_pcb__region import AltiumPcbRegion
from altium_monkey.altium_record_pcb__shapebased_region import (
    AltiumPcbShapeBasedRegion,
)
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.fab_view_contracts.generated import (
    FabDrillPairKind,
    FabLandRole,
    FabSeverity,
)
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArc2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomSweptPath2D,
    GeomTrapezoid2D,
)

PlacedPoint: TypeAlias = tuple[float, float]
StrokeCap: TypeAlias = Literal["round", "butt", "square"]
# What a plane clear clears: an antipad, or a thermal relief's gap.
ClearFunction: TypeAlias = Literal["antipad", "thermal_relief"]
SourceRef: TypeAlias = tuple[str, int]


@dataclass(frozen=True, slots=True)
class PlacedArc:
    """An outline arc from ``start`` (radians) through the signed ``sweep``;
    positive turns counter-clockwise."""

    center: PlacedPoint
    radius: float
    start: float
    sweep: float

    def point_at(self, fraction: float) -> PlacedPoint:
        angle = self.start + self.sweep * fraction
        return (
            self.center[0] + self.radius * math.cos(angle),
            self.center[1] + self.radius * math.sin(angle),
        )


PlacedPiece: TypeAlias = PlacedPoint | PlacedArc


@dataclass(frozen=True, slots=True)
class PlacedDisk:
    """A disk, or an annulus when ``hole`` (its inner radius) is positive."""

    center: PlacedPoint
    radius: float
    hole: float = 0.0


@dataclass(frozen=True, slots=True)
class PlacedRect:
    """Four placed corners in ring order."""

    corners: tuple[PlacedPoint, PlacedPoint, PlacedPoint, PlacedPoint]


@dataclass(frozen=True, slots=True)
class PlacedCapsule:
    """Two cap centres and the cap radius."""

    start: PlacedPoint
    end: PlacedPoint
    radius: float


@dataclass(frozen=True, slots=True)
class PlacedRounded:
    """A rounded rectangle the view states as one (Geom's
    ``roundedRectangle``): its placed corner centres in ring order and its
    corner radius. Its outline is their rectangle grown by the radius."""

    centers: tuple[PlacedPoint, ...]
    radius: float


@dataclass(frozen=True, slots=True)
class PlacedOutline:
    """One closed exterior of corners and arcs, and one closed ring per hole.

    The ring runs from each piece to the next; an arc's ends are implicit.
    ``rounded`` is the rounded rectangle the outline draws, where the view
    states one (a Gerber pad flashes it as its macro).
    """

    pieces: tuple[PlacedPiece, ...]
    holes: tuple[tuple[PlacedPiece, ...], ...] = ()
    rounded: PlacedRounded | None = None


PlacedShape: TypeAlias = PlacedDisk | PlacedRect | PlacedCapsule | PlacedOutline


@dataclass(frozen=True, slots=True)
class PlacedLand:
    """A pad or via land, or a pad or via mask or paste opening, on one layer.

    ``role``, ``component`` and ``pin`` say what the land belongs to
    (``land_identity``): the pad or via role, the designator of the pad's
    component and the pad's own designator; ``None`` where unknown.
    ``layer`` is the layer's display name, a label; ``layer_key`` is the
    layer's identity (``FabLayer.key``), empty for a layer named by its
    display name only.
    ``copy`` names the embedded board copy that brought the item to a panel
    (``FabBoardCopy.id``, nested copies chained by ``/``); ``None`` for the
    board's own items.
    """

    layer: str
    net: str | None
    kind: str
    id: str
    source: SourceRef | None
    shape: PlacedShape
    role: FabLandRole | None = None
    component: str | None = None
    pin: str | None = None
    layer_key: str = ""
    copy: str | None = None


@dataclass(frozen=True, slots=True)
class PlacedStroke:
    """One stroked segment: a line, or an arc from ``start`` to ``end`` about
    ``center``; a coincident start and end is a full turn. ``copy`` is as a
    land's."""

    layer: str
    net: str | None
    kind: str
    id: str
    source: SourceRef | None
    start: PlacedPoint
    end: PlacedPoint
    center: PlacedPoint | None
    clockwise: bool
    width: float
    cap: StrokeCap
    layer_key: str = ""
    copy: str | None = None


@dataclass(frozen=True, slots=True)
class PlacedArea:
    """A filled area on one layer other than a pad or via land; also one of a
    plane layer's clears (the view's ``clears``, kind ``plane_clear``).
    ``copy`` is as a land's. A clear's ``function`` is what it clears, an
    ``antipad`` or a ``thermal_relief``'s gap (the view clear's ``function``,
    the Gerber X2 ``.AperFunction``); None for any other area."""

    layer: str
    net: str | None
    kind: str
    id: str
    source: SourceRef | None
    shape: PlacedShape
    layer_key: str = ""
    copy: str | None = None
    function: ClearFunction | None = None


@dataclass(frozen=True, slots=True)
class PlacedHole:
    """A drilled hole: its outline (disk, capsule slot or rect), plating and
    drill span, and the type of the board's drill pair for that span
    (``regular``, ``microvia`` or ``backdrill``), which places the hole's NC
    drill file. ``span`` names the span's end layers in stack order by their
    display names, labels; ``span_keys`` by their keys (``FabLayer.key``),
    their identity. ``copy`` is as a land's."""

    net: str | None
    id: str
    source: SourceRef | None
    plated: bool
    span: tuple[str, str]
    shape: PlacedShape
    pair: FabDrillPairKind = "regular"
    span_keys: tuple[str, str] = ("", "")
    copy: str | None = None


@dataclass(frozen=True, slots=True)
class PlacedCounterhole:
    """A counterbore or countersink of a pad's hole: its centre, diameter
    and depth (nanometres), cone angle (radians, 0 for a counterbore), the
    side it is drilled from (``top`` or ``bottom``), plating, and its drill
    pair, named by its end layers in stack order, as a hole's span and
    ``span_keys``."""

    net: str | None
    id: str
    source: SourceRef | None
    center: PlacedPoint
    diameter: float
    depth: float
    angle: float
    kind: Literal["counterbore", "countersink"]
    side: Literal["top", "bottom"]
    plated: bool
    span: tuple[str, str]
    span_keys: tuple[str, str] = ("", "")


@dataclass(frozen=True, slots=True)
class FabWriterDiagnostic:
    """A writer's report about one item of its input, by position.

    ``error`` means the item is missing from the output; ``warning`` means it
    is written by an approximation.
    """

    severity: FabSeverity
    code: str
    message: str
    item_index: int
    item_id: str = ""
    source: SourceRef | None = None


@dataclass(frozen=True, slots=True)
class PlacedLayer:
    """One written layer: its display name, material role, side, whether it
    is a plane, whose film keeps Altium's negative polarity, for a copper
    layer its place in the copper stack, from 1 at the top, and its key.

    ``key`` is the layer's identity: Altium's own layer token (``TOP``,
    ``MID1``, ``PLANE1``, ``TOPSOLDER``, ``MECHANICAL2``, ``KEEPOUT``), and
    for a drill film its layer's token and its pair's place (``DRILLGUIDE1``).
    ``name`` is a label: two mechanical layers may share a display name.
    An empty key names the layer by its display name only."""

    name: str
    role: str
    side: str = "none"
    plane: bool = False
    copper_index: int | None = None
    key: str = ""


FabPlacement: TypeAlias = tuple[float, float, float, float, float, float]


@dataclass(frozen=True, slots=True)
class FabBoardCopy:
    """One copy of an embedded board array's child board on a panel.

    ``outline`` is the child board's outer outline, placed on the panel.
    ``placement`` maps the child board's nanometres to the panel's, as
    ``(a, b, c, d, tx, ty)`` with ``x' = a x + c y + tx`` and
    ``y' = b x + d y + ty``; it reflects for a mirrored copy. ``id`` names
    the copy, ``e<record index>[<row>,<column>]``.
    """

    id: str
    outline: PlacedShape
    placement: FabPlacement


@dataclass(frozen=True, slots=True)
class PlacedProfile:
    """The board outline: its outer outline and each cutout as a separate
    ring, since a cutout may cross the outer edge. ``outer`` and ``cutouts``
    are the board's own; ``copies`` are the outlines of its embedded board
    arrays' copies, in Altium's order (record order, then row-major), which
    only the board-edge rout draws."""

    outer: PlacedShape
    cutouts: tuple[PlacedShape, ...] = ()
    copies: tuple[FabBoardCopy, ...] = ()


PlacedItem: TypeAlias = PlacedLand | PlacedStroke | PlacedArea


class PlacedShapeError(ValueError):
    """A placed analytic shape that the closed set cannot state."""


Place: TypeAlias = Callable[[float, float], PlacedPoint]

# A placement whose 2x2 part is a rotation, possibly mirrored, times one scale
# keeps circles circular; coefficients agree to this relative bound.
_SIMILARITY_EPSILON = 1e-9


@dataclass(frozen=True, slots=True)
class _Placement:
    place: Place
    scale: float
    mirrored: bool
    similar: bool


def _placement(transform: GeomAffine2D) -> _Placement:
    a, b, c, d = transform.a, transform.b, transform.c, transform.d
    tx, ty = transform.tx, transform.ty
    determinant = a * d - b * c
    mirrored = determinant < 0
    scale = math.sqrt(abs(determinant))
    if mirrored:
        similar = abs(a + d) <= _SIMILARITY_EPSILON * max(scale, 1.0) and abs(
            b - c
        ) <= _SIMILARITY_EPSILON * max(scale, 1.0)
    else:
        similar = abs(a - d) <= _SIMILARITY_EPSILON * max(scale, 1.0) and abs(
            b + c
        ) <= _SIMILARITY_EPSILON * max(scale, 1.0)

    def place(x: float, y: float) -> PlacedPoint:
        return (a * x + c * y + tx, b * x + d * y + ty)

    return _Placement(place, scale, mirrored, similar)


def _require_similar(placement: _Placement, what: str) -> None:
    if not placement.similar:
        raise PlacedShapeError(
            f"{what} under a placement that is not a rigid motion is not a circle"
        )


def _place_arc(arc: PlacedArc, placement: _Placement) -> PlacedArc:
    center = placement.place(*arc.center)
    start = placement.place(*arc.point_at(0.0))
    angle = math.atan2(start[1] - center[1], start[0] - center[0])
    sweep = -arc.sweep if placement.mirrored else arc.sweep
    return PlacedArc(center, arc.radius * placement.scale, angle, sweep)


def _place_pieces(
    pieces: Sequence[PlacedPiece], placement: _Placement
) -> tuple[PlacedPiece, ...]:
    placed: list[PlacedPiece] = []
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            _require_similar(placement, "An outline arc")
            placed.append(_place_arc(piece, placement))
        else:
            placed.append(placement.place(*piece))
    return tuple(placed)


def _arc_center_by_radius(
    start: PlacedPoint, end: PlacedPoint, radius: float, clockwise: bool, major: bool
) -> PlacedPoint:
    dx, dy = end[0] - start[0], end[1] - start[1]
    chord = math.hypot(dx, dy)
    mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    if chord <= 0.0:
        raise PlacedShapeError("A radius arc with coincident ends has no center")
    # A chord a rounding step longer than the diameter is a half turn.
    height = math.sqrt(max(0.0, radius * radius - (chord / 2.0) ** 2))
    if clockwise != major:
        height = -height
    return (mid[0] - dy * height / chord, mid[1] + dx * height / chord)


# Points this close (nm) coincide: a stroke's ends this close are a full turn
# when it has a centre and no length when it has none. It is under Altium's
# internal unit (2.54 nm), so a stroke one unit long keeps its length.
COINCIDENT_NM = 1.0
# The one 100 nm tolerance: a stroke whose centreline lies within it of one
# point draws a disk.
DOT_NM = 100.0
# The same tolerance for a ring's spikes (``spike_free_ring``).
SPIKE_NM = 100.0


def _turns_back(before: PlacedPoint, at: PlacedPoint, after: PlacedPoint) -> bool:
    """Whether a ring arriving at ``at`` from ``before`` leaves back along
    the same line toward ``before``: ``after`` lies within ``SPIKE_NM`` of
    that line, behind the turn."""

    ax, ay = before[0] - at[0], before[1] - at[1]
    bx, by = after[0] - at[0], after[1] - at[1]
    length = math.hypot(ax, ay)
    if length <= SPIKE_NM or math.hypot(bx, by) <= SPIKE_NM:
        return False
    return abs(ax * by - ay * bx) / length <= SPIKE_NM and ax * bx + ay * by > 0


def spike_free_ring(
    points: Sequence[PlacedPoint], fixed: Sequence[bool] = ()
) -> list[int]:
    """The indices, in order, of a closed ring's points that stay once its
    spikes are taken out: the one rule for a ring that goes out and comes
    back within 100 nm.

    A point goes where it lies within ``SPIKE_NM`` of the point before it, or where the
    ring turns straight back there (``_turns_back``), until no point does; a point
    ``fixed`` marks (an arc's end) stays. What goes covers nothing wider than the
    tolerance. Altium's plane films neither stroke the pullback along a board outline's
    or cutout's spike nor cut it, and a region's ring that goes out and back along one
    line through points nanometres apart is no cut-in.
    """

    def removable(before: int, at: int, after: int) -> bool:
        if fixed and fixed[at]:
            return False
        a, b = points[before], points[at]
        return math.dist(a, b) <= SPIKE_NM or _turns_back(a, b, points[after])

    kept: list[int] = []
    for index in range(len(points)):
        kept.append(index)
        while len(kept) >= 3 and removable(kept[-3], kept[-2], kept[-1]):
            del kept[-2]
    # The seam: the last points against the first, both ways, until neither
    # end changes.
    ring = deque(kept)
    while len(ring) > 2:
        if removable(ring[-2], ring[-1], ring[0]):
            ring.pop()
        elif removable(ring[-1], ring[0], ring[1]):
            ring.popleft()
        else:
            break
    return list(ring)


# Altium's internal unit, 1/10000 mil: its NC drill compares holes in it.
INTERNAL_UNIT_NM = 2.54
# A hole lies within another when it passes out of it by less than half an
# internal unit: an edge on the other's edge is within, one unit past it is
# not.
_WITHIN_NM = INTERNAL_UNIT_NM / 2.0
# Holes are bucketed by place in cells this wide (nm) to find their hosts.
_HOLE_CELL_NM = 1_000_000.0


def _hole_core(shape: PlacedShape) -> tuple[list[PlacedPoint], float] | None:
    """A hole shape as the points it sweeps a disk over and that disk's
    radius: a disk's centre, a slot's cap centres, a rect's corners (radius
    0). None for an outline, which no hole is."""

    if isinstance(shape, PlacedDisk):
        return [shape.center], shape.radius
    if isinstance(shape, PlacedCapsule):
        return [shape.start, shape.end], shape.radius
    if isinstance(shape, PlacedRect):
        return list(shape.corners), 0.0
    return None


def _segment_distance(p: PlacedPoint, a: PlacedPoint, b: PlacedPoint) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 <= 0.0 else ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2
    t = min(1.0, max(0.0, t))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _depth(shape: PlacedShape, point: PlacedPoint) -> float:
    """How far the point lies outside the hole shape (negative inside): its
    distance to a disk's centre or a slot's axis less the radius, or, for a
    rect, the largest of its distances past the rect's four edge lines."""

    if isinstance(shape, PlacedDisk):
        return math.dist(point, shape.center) - shape.radius
    if isinstance(shape, PlacedCapsule):
        return _segment_distance(point, shape.start, shape.end) - shape.radius
    assert isinstance(shape, PlacedRect)
    corners = shape.corners
    turn = sum(
        a[0] * b[1] - b[0] * a[1]
        for a, b in zip(corners, corners[1:] + corners[:1], strict=True)
    )
    sign = 1.0 if turn >= 0.0 else -1.0
    deepest = -math.inf
    for a, b in zip(corners, corners[1:] + corners[:1], strict=True):
        length = math.dist(a, b)
        if length <= 0.0:
            continue
        # The outward normal of a counter-clockwise edge is its direction
        # turned clockwise.
        nx, ny = sign * (b[1] - a[1]) / length, -sign * (b[0] - a[0]) / length
        deepest = max(deepest, nx * (point[0] - a[0]) + ny * (point[1] - a[1]))
    return deepest


def hole_within(inner: PlacedShape, outer: PlacedShape) -> bool:
    """Whether a hole shape lies within another, to Altium's internal unit:
    no part of it passes out of the other by half a unit or more. Edges
    may touch."""

    core = _hole_core(inner)
    if core is None or _hole_core(outer) is None:
        return False
    points, radius = core
    return all(_depth(outer, point) + radius < _WITHIN_NM for point in points)


def _hole_box(shape: PlacedShape) -> tuple[float, float, float, float] | None:
    core = _hole_core(shape)
    if core is None:
        return None
    points, radius = core
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius


def hole_board(hole: PlacedHole) -> str:
    """The board a hole is drilled in: the embedded board copy that
    brought it (``PlacedHole.copy``), or ``""`` for the board's own holes."""

    return hole.copy or ""


def _round_point(hole: PlacedHole) -> tuple[int, int] | None:
    """A round hole's centre in internal units, or None for another shape."""

    if not isinstance(hole.shape, PlacedDisk):
        return None
    x, y = hole.shape.center
    return round(x / INTERNAL_UNIT_NM), round(y / INTERNAL_UNIT_NM)


def holes_within_holes(holes: Sequence[PlacedHole]) -> dict[int, int]:
    """The holes Altium drills nowhere, each with a drilled hole it lies within.

    A hole that lies within another hole of its board and drill span (``hole_within``),
    edges touching included, is drilled nowhere, and Altium's ``.DRR`` lists its point
    under "Two holes at same point": a via or a pad hole inside a larger pad hole, a
    hole inside a non-plated rectangle (its corners included) or slot, a slot inside a
    rectangle, each hole of a chain inside the next. Of two holes each within the other
    (one hole saved twice), the later one is drilled: of a non-plated and a plated pad
    hole at one point, the later of the two, whichever it is. Plating does not matter
    otherwise. Altium 26.10.1.6's NC drill skips every pad or via whose drill
    symbol index is negative, which the drill manager gives a primitive no
    classified hole size holds; which primitives
    the classifier's drill pair holds is taken from the captures.

    Copies of embedded boards are drilled apart from the board they lie on
    and from each other: of round holes of different boards at one point in
    internal units, the largest is drilled, then a plated one, then the
    first, and routed holes are all drilled (two copies of a child at one
    place drill its round holes once each and its slot twice).
    """

    left_out = _holes_inside_holes(holes)
    points: dict[tuple[tuple[str, str], int, int], int] = {}

    def drill_order(index: int) -> tuple[float, bool, int]:
        shape = holes[index].shape
        largest = -shape.radius if isinstance(shape, PlacedDisk) else 0.0
        return largest, not holes[index].plated, index

    order = sorted(
        (index for index in range(len(holes)) if index not in left_out),
        key=drill_order,
    )
    for index in order:
        point = _round_point(holes[index])
        if point is None:
            continue
        key = (holes[index].span, *point)
        first = points.setdefault(key, index)
        if first != index and hole_board(holes[first]) != hole_board(holes[index]):
            left_out[index] = first
    return left_out


def _holes_inside_holes(holes: Sequence[PlacedHole]) -> dict[int, int]:
    """Each hole that lies within another of its board and drill span, with
    one such hole that is drilled (``holes_within_holes``)."""

    boxes = [_hole_box(hole.shape) for hole in holes]
    cells: dict[tuple[str, tuple[str, str], int, int], list[int]] = {}
    for index, box in enumerate(boxes):
        if box is None:
            continue
        group = (hole_board(holes[index]), holes[index].span)
        for i in range(
            math.floor(box[0] / _HOLE_CELL_NM), math.floor(box[2] / _HOLE_CELL_NM) + 1
        ):
            for j in range(
                math.floor(box[1] / _HOLE_CELL_NM),
                math.floor(box[3] / _HOLE_CELL_NM) + 1,
            ):
                cells.setdefault((*group, i, j), []).append(index)
    hosts: dict[int, list[int]] = {}
    for index, box in enumerate(boxes):
        if box is None:
            continue
        # A host's box holds this box, and so its centre's cell.
        cell = (
            hole_board(holes[index]),
            holes[index].span,
            math.floor((box[0] + box[2]) / 2.0 / _HOLE_CELL_NM),
            math.floor((box[1] + box[3]) / 2.0 / _HOLE_CELL_NM),
        )
        for other in cells.get(cell, ()):
            outer = boxes[other]
            if (
                other == index
                or outer is None
                or box[0] < outer[0] - _WITHIN_NM
                or box[1] < outer[1] - _WITHIN_NM
                or box[2] > outer[2] + _WITHIN_NM
                or box[3] > outer[3] + _WITHIN_NM
                or not hole_within(holes[index].shape, holes[other].shape)
            ):
                continue
            # Of two holes each within the other, the later one stays.
            if other < index and hole_within(holes[other].shape, holes[index].shape):
                continue
            hosts.setdefault(index, []).append(other)
    left_out: dict[int, int] = {}
    for index, found in hosts.items():
        drilled = [other for other in found if other not in hosts]
        left_out[index] = (drilled or found)[0]
    return left_out


def points_without_extent(
    start: PlacedPoint, end: PlacedPoint, center: PlacedPoint | None = None
) -> bool:
    """Whether a stroke's centreline is one point: a line whose ends
    coincide, or an arc of no radius, within ``COINCIDENT_NM``."""

    if center is None:
        return math.dist(start, end) <= COINCIDENT_NM
    return (
        math.dist(center, start) <= COINCIDENT_NM
        and math.dist(center, end) <= COINCIDENT_NM
    )


def stroke_without_extent(stroke: PlacedStroke) -> bool:
    """Whether the stroke's centreline is one point (``points_without_extent``):
    the default stroke font's i and j dots, a zero-length track, a
    zero-radius arc.

    Altium 26.10.1.6's Gerber leaves out exactly these strokes, as the view
    does for the Gerber and SVG under ``degenerate_strokes="omit"``.
    """

    return points_without_extent(stroke.start, stroke.end, stroke.center)


def dot_disk(
    start: PlacedPoint,
    end: PlacedPoint,
    center: PlacedPoint | None,
    width: float,
    cap: str,
) -> tuple[PlacedPoint, float] | None:
    """The one lowering rule for a dot: the disk ``(centre, radius)`` a
    stroke draws when its centreline lies within ``DOT_NM`` of one point,
    or ``None``.

    A round-capped line no longer than ``DOT_NM`` is a disk of its width
    about its midpoint. An arc of radius ``r`` no more than ``DOT_NM / 2`` is
    a disk of radius ``r + width / 2`` about its centre: a full turn of any
    cap, or a round-capped arc. Other strokes, and a stroke of no width,
    have none.

    Every writer lowers a dot to its own disk primitive (a flashed circle
    aperture, an IPC-2581 circle feature, an SVG circle), never a feature of
    no length (owner decision), and the read-back of our own IPC-2581
    (Rack L6_804) matches the dot's circle by this rule.
    """

    if width <= 0.0:
        return None
    half = width / 2.0
    if center is None:
        if cap != "round" or math.dist(start, end) > DOT_NM:
            return None
        return ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0), half
    radius = math.dist(center, start)
    full_turn = math.dist(start, end) <= COINCIDENT_NM
    if 2.0 * radius > DOT_NM or (cap != "round" and not full_turn):
        return None
    return center, radius + half


def stroke_dot(stroke: PlacedStroke) -> PlacedDisk | None:
    """The disk a Fab stroke draws when it is a dot (``dot_disk``)."""

    disk = dot_disk(stroke.start, stroke.end, stroke.center, stroke.width, stroke.cap)
    return None if disk is None else PlacedDisk(*disk)


def arc_sweep(
    start: PlacedPoint, end: PlacedPoint, center: PlacedPoint, clockwise: bool
) -> float:
    """The signed sweep from start to end about center; coincident ends turn once."""

    a0 = math.atan2(start[1] - center[1], start[0] - center[0])
    a1 = math.atan2(end[1] - center[1], end[0] - center[0])
    if start == end:
        return -math.tau if clockwise else math.tau
    turn = (a0 - a1) % math.tau if clockwise else (a1 - a0) % math.tau
    if turn == 0.0:
        turn = math.tau
    return -turn if clockwise else turn


def _segment_center(
    start: PlacedPoint, end: PlacedPoint, segment: object
) -> tuple[PlacedPoint | None, bool]:
    """A segment's arc center and direction; ``None`` for a line."""

    if isinstance(segment, GeomPathSegmentLine):
        return None, False
    if isinstance(segment, GeomPathSegmentCircularArc):
        center = (float(segment.center[0]), float(segment.center[1]))
        return center, segment.direction == "cw"
    if isinstance(segment, GeomPathSegmentCircularArcByRadius):
        clockwise = segment.direction == "cw"
        return (
            _arc_center_by_radius(
                start, end, float(segment.radius), clockwise, segment.major_arc
            ),
            clockwise,
        )
    raise PlacedShapeError(
        f"A {type(segment).__name__} segment is not a line or circular arc"
    )


def _ring_pieces(ring: GeomRing2D) -> list[PlacedPiece]:
    points = [(float(p[0]), float(p[1])) for p in ring.points]
    pieces: list[PlacedPiece] = []
    for index, segment in enumerate(ring.segs):
        start, end = points[index], points[(index + 1) % len(points)]
        center, clockwise = _segment_center(start, end, segment)
        if center is None:
            pieces.append(start)
            continue
        radius = math.dist(center, start)
        angle = math.atan2(start[1] - center[1], start[0] - center[0])
        pieces.append(
            PlacedArc(center, radius, angle, arc_sweep(start, end, center, clockwise))
        )
    return pieces


def _rounded_rectangle(area: GeomRoundedRectangle2D) -> PlacedShape | list[PlacedPiece]:
    cx, cy = float(area.center.x), float(area.center.y)
    hw, hh = area.width / 2.0, area.height / 2.0
    r = min(float(area.radius), hw, hh)
    if r >= min(hw, hh):
        if hw > hh:
            return PlacedCapsule((cx - hw + hh, cy), (cx + hw - hh, cy), hh)
        if hh > hw:
            return PlacedCapsule((cx, cy - hh + hw), (cx, cy + hh - hw), hw)
        return PlacedDisk((cx, cy), hw)
    quarter = math.pi / 2.0
    pieces: list[PlacedPiece] = []
    for index, (sx, sy) in enumerate(((1, -1), (1, 1), (-1, 1), (-1, -1))):
        corner = (cx + sx * (hw - r), cy + sy * (hh - r))
        pieces.append(PlacedArc(corner, r, -quarter + index * quarter, quarter))
    return pieces


def _chamfered_rectangle(area: GeomChamferedRectangle2D) -> list[PlacedPiece]:
    cx, cy = float(area.center.x), float(area.center.y)
    hw, hh = area.width / 2.0, area.height / 2.0
    c = min(float(area.chamfer), hw, hh)
    corners = set(area.corners)
    left, right, low, high = cx - hw, cx + hw, cy - hh, cy + hh
    pieces: list[PlacedPiece] = []
    for name, corner, before, after in (
        ("lower_left", (left, low), (left, low + c), (left + c, low)),
        ("lower_right", (right, low), (right - c, low), (right, low + c)),
        ("upper_right", (right, high), (right, high - c), (right - c, high)),
        ("upper_left", (left, high), (left + c, high), (left, high - c)),
    ):
        pieces += [before, after] if name in corners else [corner]
    return pieces


def _trapezoid(area: GeomTrapezoid2D) -> list[PlacedPiece]:
    cx, cy = float(area.center.x), float(area.center.y)
    hw, hh = area.width / 2.0, area.height / 2.0
    dx, dy = area.delta_x / 2.0, area.delta_y / 2.0
    if area.delta_x:
        return [
            (cx - hw - dx, cy - hh),
            (cx + hw + dx, cy - hh),
            (cx + hw - dx, cy + hh),
            (cx - hw + dx, cy + hh),
        ]
    return [
        (cx - hw, cy - hh - dy),
        (cx + hw, cy - hh + dy),
        (cx + hw, cy + hh - dy),
        (cx - hw, cy + hh + dy),
    ]


def _place_shape(shape: PlacedShape, placement: _Placement) -> PlacedShape:
    if isinstance(shape, PlacedDisk):
        _require_similar(placement, "A disk")
        return PlacedDisk(
            placement.place(*shape.center),
            shape.radius * placement.scale,
            shape.hole * placement.scale,
        )
    if isinstance(shape, PlacedCapsule):
        _require_similar(placement, "A capsule")
        return PlacedCapsule(
            placement.place(*shape.start),
            placement.place(*shape.end),
            shape.radius * placement.scale,
        )
    if isinstance(shape, PlacedRect):
        a, b, c, d = (placement.place(*p) for p in shape.corners)
        return PlacedRect((a, b, c, d))
    rounded = shape.rounded
    if rounded is not None:
        _require_similar(placement, "A rounded rectangle")
        rounded = PlacedRounded(
            tuple(placement.place(*center) for center in rounded.centers),
            rounded.radius * placement.scale,
        )
    return PlacedOutline(
        _place_pieces(shape.pieces, placement),
        tuple(_place_pieces(hole, placement) for hole in shape.holes),
        rounded,
    )


def _local_shape(geometry: object) -> PlacedShape:
    """An analytic area in its own frame, in the closed set."""

    if isinstance(geometry, GeomDisk2D):
        return PlacedDisk(
            (float(geometry.center.x), float(geometry.center.y)), float(geometry.radius)
        )
    if isinstance(geometry, GeomAnnulus2D):
        return PlacedDisk(
            (float(geometry.center.x), float(geometry.center.y)),
            float(geometry.outer_radius),
            float(geometry.inner_radius),
        )
    if isinstance(geometry, GeomRectangle2D):
        cx, cy = float(geometry.center.x), float(geometry.center.y)
        hw, hh = geometry.width / 2.0, geometry.height / 2.0
        return PlacedRect(
            (
                (cx - hw, cy - hh),
                (cx + hw, cy - hh),
                (cx + hw, cy + hh),
                (cx - hw, cy + hh),
            )
        )
    if isinstance(geometry, GeomCapsule2D):
        return _capsule(geometry)
    if isinstance(geometry, GeomRoundedRectangle2D):
        rounded = _rounded_rectangle(geometry)
        if not isinstance(rounded, list):
            return rounded
        centers = tuple(arc.center for arc in rounded if isinstance(arc, PlacedArc))
        radius = next(arc.radius for arc in rounded if isinstance(arc, PlacedArc))
        return PlacedOutline(tuple(rounded), rounded=PlacedRounded(centers, radius))
    if isinstance(geometry, GeomChamferedRectangle2D):
        return PlacedOutline(tuple(_chamfered_rectangle(geometry)))
    if isinstance(geometry, GeomTrapezoid2D):
        return PlacedOutline(tuple(_trapezoid(geometry)))
    if isinstance(geometry, GeomPlanarRegion):
        return PlacedOutline(
            tuple(_ring_pieces(geometry.outer)),
            tuple(tuple(_ring_pieces(hole)) for hole in geometry.holes),
        )
    if isinstance(geometry, GeomRing2D):
        return PlacedOutline(tuple(_ring_pieces(geometry)))
    raise PlacedShapeError(f"A {type(geometry).__name__} is not a Fab area")


def _capsule(geometry: GeomCapsule2D) -> PlacedShape:
    cx, cy = float(geometry.center.x), float(geometry.center.y)
    half = (geometry.length - geometry.width) / 2.0
    radius = geometry.width / 2.0
    if half <= 0.0:
        return PlacedDisk((cx, cy), max(geometry.length, geometry.width) / 2.0)
    return PlacedCapsule((cx - half, cy), (cx + half, cy), radius)


def shape_from_geometry(geometry: object, transform: GeomAffine2D) -> PlacedShape:
    """A placed analytic area (``GeomArea2D`` or ring) as one closed-set shape."""

    return _place_shape(_local_shape(geometry), _placement(transform))


@dataclass(frozen=True, slots=True)
class PlacedSegment:
    """One placed stroke segment: an arc when ``center`` is set."""

    start: PlacedPoint
    end: PlacedPoint
    center: PlacedPoint | None
    clockwise: bool


def segments_from_path(
    geometry: GeomSweptPath2D, transform: GeomAffine2D
) -> tuple[tuple[PlacedSegment, ...], float, StrokeCap]:
    """A swept path's segments, its width and cap; one stroke per segment."""

    placement = _placement(transform)
    points = [(float(p[0]), float(p[1])) for p in geometry.path.points]
    segments: list[PlacedSegment] = []
    for index, segment in enumerate(geometry.path.segs):
        start, end = points[index], points[index + 1]
        center, clockwise = _segment_center(start, end, segment)
        if center is not None:
            _require_similar(placement, "A stroke arc")
        segments.append(
            PlacedSegment(
                placement.place(*start),
                placement.place(*end),
                placement.place(*center) if center is not None else None,
                clockwise != placement.mirrored,
            )
        )
    _require_similar(placement, "A stroke width")
    return tuple(segments), float(geometry.width) * placement.scale, geometry.cap


def segment_from_arc(geometry: GeomArc2D, transform: GeomAffine2D) -> PlacedSegment:
    """A graphical circular arc as one placed stroke segment."""

    placement = _placement(transform)
    if geometry.rx != geometry.ry:
        raise PlacedShapeError("An elliptical arc is not a circular stroke")
    _require_similar(placement, "A stroke arc")
    arc = PlacedArc(
        (float(geometry.center.x), float(geometry.center.y)),
        float(geometry.rx),
        math.radians(geometry.start_angle + geometry.x_rot),
        math.radians(geometry.sweep_angle),
    )
    placed = _place_arc(arc, placement)
    start = placed.point_at(0.0)
    end = start if abs(geometry.sweep_angle) >= 360.0 else placed.point_at(1.0)
    return PlacedSegment(start, end, placed.center, placed.sweep < 0)


# The kind of a named region's item (Regions6 ``KIND=2``,
# ``eRegionKind_NamedRegion``), on any layer.
NAMED_REGION_KIND = "named_region"
# An internal plane's film: each copper area (no hole cut), and each dark
# shape of a hole's flash over the areas: an antipad (a disk, a capsule or a
# rect) or one gap of a thermal relief between two spokes (an outline).
PLANE_REGION_KIND = "plane_region"
PLANE_CLEAR_KIND = "plane_clear"


def is_named_region(source: object) -> bool:
    """Whether a source is a named region (Regions6 ``KIND=2``, Altium
    Monkey's ``PcbRegionKind.DASHED_OUTLINE``).

    Altium's IPC-2581 writes a named region on a paste, solder mask or overlay layer as
    a contour of that layer; its Gerber plots none. The view states it as a
    ``named_region`` and each output follows Altium's own.
    """

    if isinstance(source, AltiumPcbRegion):
        return source.region_kind == PcbRegionKind.DASHED_OUTLINE
    if isinstance(source, AltiumPcbShapeBasedRegion):
        return source.kind == PcbRegionKind.DASHED_OUTLINE
    return False


def land_identity(
    source: object, component: object | None
) -> tuple[FabLandRole | None, str | None, str | None]:
    """A land's role, component designator and pin, from the pad or via it
    comes from (its copper land or its mask or paste opening).

    A pad with no hole is an ``smd_pad``, one with a hole a ``plated_pad``
    or a ``non_plated_pad`` as it is plated; a via is a ``via``. The
    component is the designator of the pad's component, the pin the pad's
    own designator; a via has neither, and an empty designator is none.
    """

    if isinstance(source, AltiumPcbVia):
        return "via", None, None
    if not isinstance(source, AltiumPcbPad):
        return None, None, None
    role: FabLandRole = (
        "smd_pad"
        if source.hole_size <= 0
        else "plated_pad"
        if source.is_plated
        else "non_plated_pad"
    )
    designator = getattr(component, "designator", None)
    refdes = designator if isinstance(designator, str) and designator else None
    return role, refdes, source.designator or None


def opening_kind(role: str, source: object) -> str:
    """``mask_land`` or ``paste_land`` for a pad or via opening,
    ``named_region`` for a named region, else the role and source type, as
    the view names openings."""

    if isinstance(source, AltiumPcbPad | AltiumPcbVia):
        return "mask_land" if role == "solder_mask" else "paste_land"
    if is_named_region(source):
        return NAMED_REGION_KIND
    name = type(source).__name__.removeprefix("AltiumPcb").lower()
    return f"{role}_{name}"


def placed_profile(
    outer: GeomRing2D,
    cutouts: Iterable[GeomRing2D],
    repeats: Iterable[tuple[str, GeomRing2D, GeomAffine2D]],
) -> PlacedProfile | None:
    """A profile as the writers take it, from its outer ring, its cutouts
    and each repeat's id, outline (placed) and placement; ``None`` when the
    outer ring or a cutout holds a segment the closed set cannot state, and
    a repeat whose outline cannot be stated left out."""

    identity = GeomAffine2D.identity()
    try:
        outer_shape = shape_from_geometry(outer, identity)
        cutout_shapes = tuple(shape_from_geometry(ring, identity) for ring in cutouts)
    except PlacedShapeError:
        return None
    copies: list[FabBoardCopy] = []
    for copy, outline, placement in repeats:
        try:
            shape = shape_from_geometry(outline, identity)
        except PlacedShapeError:
            continue
        copies.append(
            FabBoardCopy(
                copy,
                shape,
                (
                    placement.a,
                    placement.b,
                    placement.c,
                    placement.d,
                    placement.tx,
                    placement.ty,
                ),
            )
        )
    return PlacedProfile(outer_shape, cutout_shapes, tuple(copies))


__all__ = (
    "placed_profile",
    "COINCIDENT_NM",
    "NAMED_REGION_KIND",
    "DOT_NM",
    "PlacedArc",
    "PlacedArea",
    "FabBoardCopy",
    "PlacedCapsule",
    "PlacedDisk",
    "PlacedShapeError",
    "is_named_region",
    "PlacedCounterhole",
    "PlacedHole",
    "PlacedLand",
    "PlacedLayer",
    "PlacedItem",
    "PlacedOutline",
    "PlacedPiece",
    "FabPlacement",
    "PlacedPoint",
    "PlacedProfile",
    "PlacedRect",
    "PlacedSegment",
    "PlacedShape",
    "PlacedStroke",
    "FabWriterDiagnostic",
    "SourceRef",
    "StrokeCap",
    "arc_sweep",
    "dot_disk",
    "land_identity",
    "opening_kind",
    "points_without_extent",
    "segment_from_arc",
    "segments_from_path",
    "shape_from_geometry",
    "stroke_dot",
    "stroke_without_extent",
)
