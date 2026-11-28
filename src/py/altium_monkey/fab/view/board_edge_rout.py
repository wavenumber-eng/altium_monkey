"""The board-edge rout: the tool-centre path around the board profile, which
the view states as each step's ``rout`` (its ``ROUT`` key, ``board_edge_rout``)
and the NC drill writes.

Altium's ``BoardEdgeRout`` file routes each cutout, then the outer outline, with the
tool centre at the tool radius from the board edge (its references). The path is the
boundary of the profile's offset by the tool radius: the outer outline grown, each
cutout shrunk, convex corners rounded. The tool does not enter a notch narrower than
itself, so the path bridges it, and a cutout the tool does not fit in has no path. Each
path runs counter-clockwise, as Altium's do.

A panel's embedded board copies follow, one path round each copy's outline
in record order and then row-major.
Altium routs each copy as it routs the child board, in
the child's frame: counter-clockwise there, so a mirrored copy runs
clockwise on the panel.

Each path starts at the end of its lowest run in its board's frame, the run
that starts leftmost when several are equally low, and is written from the
point after it, so it closes back there: the corner after the lowest edge
(a square cutout starts at its top right, and a chamfered cutout at the
vertex after its bottom edge). The start is where Altium
starts on every embedded board case; where several runs are equally low,
Altium's choice between them is not always the leftmost.

The offset is taken by winding numbers (Chen and McMains, "Polygon
offsetting by computing winding numbers", 2005), as the Rust writer takes
it. The raw offset curve moves each line of the profile by the radius and
each arc to the concentric arc the radius further out or in, and joins
consecutive pieces by an arc about their corner through the corner's signed
turn, so a corner turning away from the offset side makes a small loop. The
curve is split where it crosses itself; each face of that arrangement gets
the curve's winding number about it, counted from the unbounded face across
each edge. The offset region is the faces with a positive winding number for
the outline (counter-clockwise, grown to the right of travel) and a negative
one for a cutout (clockwise, shrunk to the right of travel); the paths are
that region's outer boundaries. Arcs are flattened to chords within
``CHORD_NM``.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import shapely
from shapely.strtree import STRtree

from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedOutline,
    FabPlacement,
    PlacedPoint,
    PlacedProfile,
    PlacedRect,
    PlacedShape,
)
from altium_monkey.geom.generated import GeomRing2D

# Altium's OutJob default BoardEdgeRoutToolDia=2000000 (200 mil), in nm.
BOARD_EDGE_ROUT_TOOL_NM = 5_080_000
CHORD_NM = 10.0
# Profile points closer than this are one point, and a spike thinner than
# this is no spike.
_MERGE_NM = 1.0
# A shrunk path this much nearer its cutout's edge than the tool radius
# still fits: the offset is exact within the chords.
_FIT_SLACK_NM = 1_000.0
# A crossing this near a segment end, as a fraction of it, is at the end.
_END_SLACK = 1e-9
# Two directions whose sine of the angle between them is this small, and which
# point apart, reverse exactly: the sign of that sine is rounding.
_REVERSAL_SINE = 1e-9

_HalfEdge = tuple[int, int]
_Circle = tuple[PlacedPoint, float]


def _arc_chords(
    center: PlacedPoint, radius: float, start: float, sweep: float
) -> list[PlacedPoint]:
    """An arc's start, and its chord points up to its end; a negative radius
    puts the arc on the far side of its centre."""

    if abs(radius) <= CHORD_NM:
        count = 1
    else:
        step = 2.0 * math.acos(1.0 - CHORD_NM / abs(radius))
        count = max(1, math.ceil(abs(sweep) / step))
    return [
        (
            center[0] + radius * math.cos(start + sweep * i / count),
            center[1] + radius * math.sin(start + sweep * i / count),
        )
        for i in range(count + 1)
    ]


@dataclass(slots=True)
class _Ring:
    """A profile shape's boundary as points within ``CHORD_NM``, each with
    the circle its outgoing edge is a chord of, if any."""

    points: list[PlacedPoint]
    circles: list[_Circle | None]

    def reversed(self) -> _Ring:
        """The same ring travelled the other way: edge k now runs from old
        point n-1-k to old point n-2-k, the old edge n-2-k backwards."""

        count = len(self.points)
        return _Ring(
            self.points[::-1],
            [self.circles[(2 * count - 2 - k) % count] for k in range(count)],
        )


def _ring(shape: PlacedShape) -> _Ring:
    if isinstance(shape, PlacedRect):
        return _cleaned(_Ring(list(shape.corners), [None] * 4))
    if isinstance(shape, PlacedDisk):
        points = _arc_chords(shape.center, shape.radius, 0.0, math.tau)[:-1]
        return _Ring(points, [(shape.center, shape.radius)] * len(points))
    if isinstance(shape, PlacedCapsule):
        angle = math.atan2(shape.end[1] - shape.start[1], shape.end[0] - shape.start[0])
        pieces: Sequence[PlacedPoint | PlacedArc] = (
            PlacedArc(shape.end, shape.radius, angle - math.pi / 2, math.pi),
            PlacedArc(shape.start, shape.radius, angle + math.pi / 2, math.pi),
        )
    else:
        assert isinstance(shape, PlacedOutline)
        pieces = shape.pieces
    ring = _Ring([], [])
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            chords = _arc_chords(piece.center, piece.radius, piece.start, piece.sweep)
            ring.points.extend(chords)
            ring.circles.extend([(piece.center, piece.radius)] * (len(chords) - 1))
            ring.circles.append(None)
        else:
            ring.points.append(piece)
            ring.circles.append(None)
    return _cleaned(ring)


def _cross(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _dot(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _thin_spike(a: PlacedPoint, b: PlacedPoint, c: PlacedPoint) -> bool:
    """Whether the corner at ``b`` doubles back along a spike thinner than
    ``_MERGE_NM``: a chord end and the next corner a rounding apart make an
    edge whose direction is noise."""

    u = (b[0] - a[0], b[1] - a[1])
    v = (c[0] - b[0], c[1] - b[1])
    return _dot(u, v) < 0.0 and abs(_cross(u, v)) < _MERGE_NM * max(
        math.hypot(*u), math.hypot(*v)
    )


def _cleaned(ring: _Ring) -> _Ring:
    """Points closer than ``_MERGE_NM`` merged, and thin spikes dropped. A
    merged edge keeps the circle of the edge that was not negligible; edges
    joined across a dropped spike keep a circle only when both had it."""

    while True:
        before = len(ring.points)
        kept = _Ring([], [])
        for point, circle in zip(ring.points, ring.circles, strict=True):
            if kept.points and math.dist(point, kept.points[-1]) < _MERGE_NM:
                kept.circles[-1] = circle
            else:
                kept.points.append(point)
                kept.circles.append(circle)
        while (
            len(kept.points) > 1
            and math.dist(kept.points[0], kept.points[-1]) < _MERGE_NM
        ):
            kept.points.pop()
            kept.circles.pop()
        ring = _without_spikes(kept)
        if len(ring.points) == before or len(ring.points) < 3:
            return ring


def _without_spikes(ring: _Ring) -> _Ring:
    points = ring.points
    count = len(points)
    dropped = [
        _thin_spike(points[i - 1], points[i], points[(i + 1) % count])
        for i in range(count)
    ]
    kept = _Ring([], [])
    for index in range(count):
        if dropped[index]:
            continue
        circle = ring.circles[index]
        following = (index + 1) % count
        while dropped[following] and following != index:
            if ring.circles[following] != circle:
                circle = None
            following = (following + 1) % count
        kept.points.append(points[index])
        kept.circles.append(circle)
    return kept


def _shoelace(points: Sequence[PlacedPoint]) -> float:
    twice = 0.0
    for index, a in enumerate(points):
        b = points[(index + 1) % len(points)]
        twice += a[0] * b[1] - b[0] * a[1]
    return twice / 2.0


def _unit(a: PlacedPoint, b: PlacedPoint) -> tuple[float, float]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    size = math.hypot(dx, dy)
    return (0.0, 0.0) if size == 0.0 else (dx / size, dy / size)


@dataclass(frozen=True, slots=True)
class _Moved:
    """One profile piece moved to the right of travel: its offset points,
    its directions of travel at its start and end, and the corner it ends
    at."""

    points: list[PlacedPoint]
    start: tuple[float, float]
    end: tuple[float, float]
    corner: PlacedPoint


def _moved_line(a: PlacedPoint, b: PlacedPoint, distance: float) -> _Moved:
    u = _unit(a, b)
    n = (u[1] * distance, -u[0] * distance)
    return _Moved([(a[0] + n[0], a[1] + n[1]), (b[0] + n[0], b[1] + n[1])], u, u, b)


def _moved_arc(chain: list[PlacedPoint], circle: _Circle, distance: float) -> _Moved:
    """The chords ``chain`` of ``circle`` as one arc moved ``distance`` to
    the right of travel: the concentric arc that much further out when it
    turns left, further in when it turns right."""

    (cx, cy), radius = circle
    radials = [(x - cx, y - cy) for x, y in chain]
    sweep = sum(
        math.atan2(_cross(a, b), _dot(a, b))
        for a, b in zip(radials, radials[1:], strict=False)
    )
    turn = math.copysign(1.0, sweep)
    start = math.atan2(radials[0][1], radials[0][0])

    def tangent(angle: float) -> tuple[float, float]:
        return (-turn * math.sin(angle), turn * math.cos(angle))

    return _Moved(
        _arc_chords((cx, cy), radius + turn * distance, start, sweep),
        tangent(start),
        tangent(start + sweep),
        chain[-1],
    )


def _moved_pieces(ring: _Ring, distance: float) -> list[_Moved]:
    """The ring's pieces moved ``distance`` to the right of travel: each
    edge that is no chord as a line, each run of chords of one circle as an
    arc."""

    points, circles = ring.points, ring.circles
    count = len(points)
    first = next(
        (k for k in range(count) if circles[k] is None or circles[k] != circles[k - 1]),
        0,
    )
    moved: list[_Moved] = []
    index = 0
    while index < count:
        edge = (first + index) % count
        circle = circles[edge]
        if circle is None:
            moved.append(
                _moved_line(points[edge], points[(edge + 1) % count], distance)
            )
            index += 1
            continue
        run = 1
        while index + run < count and circles[(edge + run) % count] == circle:
            run += 1
        chain = [points[(edge + k) % count] for k in range(run + 1)]
        moved.append(_moved_arc(chain, circle, distance))
        index += run
    return moved


def _raw_offset(ring: _Ring, distance: float) -> list[PlacedPoint]:
    """The raw offset curve: the ring's pieces moved ``distance`` to the
    right of travel, consecutive pieces joined by an arc about their corner
    through the corner's signed turn."""

    moved = _moved_pieces(ring, distance)
    curve: list[PlacedPoint] = []
    for index, piece in enumerate(moved):
        curve.extend(piece.points)
        u, v = piece.end, moved[(index + 1) % len(moved)].start
        turn = _join_turn(u, v)
        if turn != 0.0:
            curve.extend(
                _arc_chords(piece.corner, distance, math.atan2(-u[0], u[1]), turn)[1:-1]
            )
    deduped = [p for k, p in enumerate(curve) if k == 0 or p != curve[k - 1]]
    if len(deduped) > 1 and deduped[0] == deduped[-1]:
        deduped.pop()
    return deduped


def _join_turn(u: tuple[float, float], v: tuple[float, float]) -> float:
    """The signed turn from direction ``u`` to direction ``v``, which the join
    arc at their corner sweeps. An exact reversal turns counter-clockwise,
    round the tip through the way ahead, whichever sign rounding gives the
    cross product of the two directions: a piece shrunk to a point (an arc of
    the tool's radius turning away from the tool) is left and entered by two
    such joins, which must retrace each other, or the rout runs a loop into
    the board. As Rust's ``join_turn``."""

    sine, cosine = _cross(u, v), _dot(u, v)
    if cosine < 0.0 and abs(sine) <= _REVERSAL_SINE:
        return math.pi
    return math.atan2(sine, cosine)


def _crossing(
    p0: PlacedPoint, p1: PlacedPoint, q0: PlacedPoint, q1: PlacedPoint
) -> tuple[float, float, PlacedPoint] | None:
    """Where segments ``p0-p1`` and ``q0-q1`` meet: the parameters on each,
    and the point, which is a segment end when the meeting is within
    ``_END_SLACK`` of it."""

    r = (p1[0] - p0[0], p1[1] - p0[1])
    s = (q1[0] - q0[0], q1[1] - q0[1])
    denominator = _cross(r, s)
    if abs(denominator) <= 2.220446049250313e-16 * math.hypot(*r) * math.hypot(*s):
        return None
    qp = (q0[0] - p0[0], q0[1] - p0[1])
    t = _cross(qp, s) / denominator
    u = _cross(qp, r) / denominator
    if not (
        -_END_SLACK <= t <= 1.0 + _END_SLACK and -_END_SLACK <= u <= 1.0 + _END_SLACK
    ):
        return None
    if t <= _END_SLACK:
        point = p0
    elif t >= 1.0 - _END_SLACK:
        point = p1
    elif u <= _END_SLACK:
        point = q0
    elif u >= 1.0 - _END_SLACK:
        point = q1
    else:
        point = (p0[0] + r[0] * t, p0[1] + r[1] * t)
    return min(max(t, 0.0), 1.0), min(max(u, 0.0), 1.0), point


def _candidate_pairs(curve: list[PlacedPoint]) -> set[tuple[int, int]]:
    """Index pairs of segments that are not neighbours and whose boxes
    touch."""

    count = len(curve)
    following = curve[1:] + curve[:1]
    boxes = shapely.box(
        [min(a[0], b[0]) for a, b in zip(curve, following, strict=True)],
        [min(a[1], b[1]) for a, b in zip(curve, following, strict=True)],
        [max(a[0], b[0]) for a, b in zip(curve, following, strict=True)],
        [max(a[1], b[1]) for a, b in zip(curve, following, strict=True)],
    )
    first, second = STRtree(boxes).query(boxes)
    return {
        (i, j)
        for i, j in zip(first.tolist(), second.tolist(), strict=True)
        if j > i + 1 and not (i == 0 and j == count - 1)
    }


@dataclass(frozen=True, slots=True)
class _Arrangement:
    """The curve's planar arrangement: its vertices, each vertex's
    neighbours counter-clockwise by direction, each half-edge's twin slot,
    and the curve's net passes from each edge's lower vertex to its higher."""

    points: list[PlacedPoint]
    around: list[list[int]]
    twin: list[list[int]]
    passes: dict[tuple[int, int], int]

    def along(self, a: int, b: int) -> int:
        """The curve's net passes from ``a`` to ``b``: the winding number on
        the left of that edge less the one on its right."""

        return self.passes[(a, b)] if a < b else -self.passes[(b, a)]


def _splits(curve: list[PlacedPoint]) -> list[list[tuple[float, PlacedPoint]]]:
    """Each curve segment's split points by parameter; a crossing is one
    point, shared by both segments, so they meet at one vertex."""

    count = len(curve)
    splits = [[(0.0, curve[i]), (1.0, curve[(i + 1) % count])] for i in range(count)]
    for i, j in _candidate_pairs(curve):
        found = _crossing(
            curve[i], curve[(i + 1) % count], curve[j], curve[(j + 1) % count]
        )
        if found is not None:
            t, u, point = found
            splits[i].append((t, point))
            splits[j].append((u, point))
    return splits


def _arrangement(curve: list[PlacedPoint]) -> _Arrangement:
    points: list[PlacedPoint] = []
    keys: dict[tuple[int, int], int] = {}

    def vertex(p: PlacedPoint) -> int:
        key = (round(p[0] * 1e3), round(p[1] * 1e3))
        if key not in keys:
            keys[key] = len(points)
            points.append(p)
        return keys[key]

    passes: dict[tuple[int, int], int] = defaultdict(int)
    for params in _splits(curve):
        params.sort(key=lambda item: item[0])
        ids = [vertex(point) for _, point in params]
        for a, b in zip(ids, ids[1:], strict=False):
            if a != b:
                passes[(min(a, b), max(a, b))] += 1 if a < b else -1
    around: list[list[int]] = [[] for _ in points]
    for a, b in passes:
        around[a].append(b)
        around[b].append(a)
    for origin, targets in enumerate(around):
        ox, oy = points[origin]
        targets.sort(key=lambda t: math.atan2(points[t][1] - oy, points[t][0] - ox))
    slots = {
        (a, b): k for a, targets in enumerate(around) for k, b in enumerate(targets)
    }
    twin = [[slots[(b, a)] for b in targets] for a, targets in enumerate(around)]
    return _Arrangement(points, around, twin, dict(passes))


def _next(arrangement: _Arrangement, edge: _HalfEdge) -> _HalfEdge:
    """From half-edge ``edge``, the next half-edge round the face on its
    left: at the far vertex, the edge just clockwise of the way back."""

    a, k = edge
    b = arrangement.around[a][k]
    return b, (arrangement.twin[a][k] - 1) % len(arrangement.around[b])


def _faces(arrangement: _Arrangement) -> tuple[list[list[int]], list[list[_HalfEdge]]]:
    """The face on the left of each half-edge, and each face's half-edges."""

    left = [[-1] * len(targets) for targets in arrangement.around]
    cycles: list[list[_HalfEdge]] = []
    for a, targets in enumerate(arrangement.around):
        for k in range(len(targets)):
            if left[a][k] != -1:
                continue
            cycle: list[_HalfEdge] = []
            edge = (a, k)
            while left[edge[0]][edge[1]] == -1:
                left[edge[0]][edge[1]] = len(cycles)
                cycle.append(edge)
                edge = _next(arrangement, edge)
            cycles.append(cycle)
    return left, cycles


def _windings(
    arrangement: _Arrangement, left: list[list[int]], cycles: list[list[_HalfEdge]]
) -> list[int]:
    """Each face's winding number: zero for the unbounded face, the one
    traced clockwise, and across each edge the curve's net passes along it."""

    if not cycles:
        return []
    areas = [_shoelace([arrangement.points[a] for a, _ in cycle]) for cycle in cycles]
    outer = min(range(len(cycles)), key=areas.__getitem__)
    winding: list[int | None] = [None] * len(cycles)
    winding[outer] = 0
    queue = [outer]
    while queue:
        face = queue.pop()
        here = winding[face] or 0
        for a, k in cycles[face]:
            b = arrangement.around[a][k]
            across = left[b][arrangement.twin[a][k]]
            if winding[across] is None:
                winding[across] = here - arrangement.along(a, b)
                queue.append(across)
    return [w or 0 for w in winding]


def _boundaries(
    arrangement: _Arrangement, left: list[list[int]], inside: list[bool]
) -> list[list[PlacedPoint]]:
    """The boundaries of the faces marked ``inside``, each with them on its
    left."""

    def bounding(edge: _HalfEdge) -> bool:
        a, k = edge
        b = arrangement.around[a][k]
        return inside[left[a][k]] and not inside[left[b][arrangement.twin[a][k]]]

    seen: set[_HalfEdge] = set()
    paths: list[list[PlacedPoint]] = []
    for a, targets in enumerate(arrangement.around):
        for k in range(len(targets)):
            if (a, k) in seen or not bounding((a, k)):
                continue
            path: list[PlacedPoint] = []
            edge = (a, k)
            while edge not in seen:
                seen.add(edge)
                path.append(arrangement.points[edge[0]])
                edge = _next_bounding(arrangement, edge, bounding)
            paths.append(path)
    return paths


def _next_bounding(
    arrangement: _Arrangement, edge: _HalfEdge, bounding: Callable[[_HalfEdge], bool]
) -> _HalfEdge:
    """From bounding half-edge ``edge``, the next one round the region: at
    the far vertex, the first bounding edge clockwise of the way back."""

    a, k = edge
    b = arrangement.around[a][k]
    count = len(arrangement.around[b])
    back = arrangement.twin[a][k]
    for step in range(1, count + 1):
        candidate = (b, (back - step) % count)
        if bounding(candidate):
            return candidate
    return b, back


def _within(point: PlacedPoint, ring: Sequence[PlacedPoint]) -> bool:
    """Whether ``point`` is inside the closed ``ring`` (even-odd)."""

    x, y = point
    inside = False
    for index, a in enumerate(ring):
        b = ring[index - 1]
        if (a[1] > y) != (b[1] > y):
            crossing = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if crossing > x:
                inside = not inside
    return inside


def _fits(point: PlacedPoint, ring: Sequence[PlacedPoint], radius: float) -> bool:
    """Whether a tool of ``radius`` centred at ``point`` fits inside ``ring``."""

    if not _within(point, ring):
        return False
    x, y = point
    nearest = math.inf
    for index, a in enumerate(ring):
        b = ring[index - 1]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = dx * dx + dy * dy
        t = 0.0 if length == 0.0 else ((x - a[0]) * dx + (y - a[1]) * dy) / length
        t = min(1.0, max(0.0, t))
        nearest = min(nearest, math.hypot(x - a[0] - t * dx, y - a[1] - t * dy))
    return nearest >= radius - _FIT_SLACK_NM


def offset_paths(
    shape: PlacedShape, distance: float, *, inward: bool
) -> list[tuple[PlacedPoint, ...]]:
    """The closed tool-centre paths ``distance`` outside the ring (the outer
    boundary of the grown region), or inside it when ``inward`` (none when
    the tool does not fit, several when the ring pinches)."""

    ring = _ring(shape)
    if len(ring.points) < 3:
        return []
    # Counter-clockwise for the outline and clockwise for a cutout, the right
    # of travel is the side the tool runs on.
    if (_shoelace(ring.points) < 0.0) != inward:
        ring = ring.reversed()
    arrangement = _arrangement(_raw_offset(ring, distance))
    left, cycles = _faces(arrangement)
    side = -1 if inward else 1
    inside = [winding * side > 0 for winding in _windings(arrangement, left, cycles)]
    outers = [
        path
        for path in _boundaries(arrangement, left, inside)
        if len(path) >= 3
        and _shoelace(path) > 0.0
        # An arc tighter than the tool turns inside out when shrunk and leaves
        # a loop where the tool does not fit: outside the cutout or nearer its
        # edge than the tool radius, which Altium does not rout.
        and (not inward or _fits(path[0], ring.points, distance))
    ]
    if not inward and outers:
        outers = [max(outers, key=_shoelace)]
    return [(*path, path[0]) for path in outers]


def _to_child(placement: FabPlacement) -> Callable[[PlacedPoint], PlacedPoint]:
    """The inverse of a copy's placement: a panel point in the child's frame."""

    a, b, c, d, tx, ty = placement
    det = a * d - b * c

    def mapped(point: PlacedPoint) -> PlacedPoint:
        x, y = point[0] - tx, point[1] - ty
        return ((d * x - c * y) / det, (a * y - b * x) / det)

    return mapped


def _started(
    path: Sequence[PlacedPoint],
    frame: Callable[[PlacedPoint], PlacedPoint] | None = None,
) -> tuple[PlacedPoint, ...]:
    """A closed path as Altium writes it: from the point after the end of
    its lowest run in ``frame`` (the board's own frame when None), the run
    that starts leftmost when several are equally low, back to that point."""

    points = list(path[:-1])
    count = len(points)
    framed = points if frame is None else [frame(point) for point in points]
    low = min(point[1] for point in framed) + _MERGE_NM
    end = min(
        (k for k, point in enumerate(framed) if point[1] <= low),
        key=lambda k: framed[k][0],
    )
    # Counter-clockwise, a lowest run runs left to right.
    for _ in range(count - 1):
        following = (end + 1) % count
        if framed[following][1] > low or framed[following][0] < framed[end][0]:
            break
        end = following
    first = (end + 1) % count
    ordered = points[first:] + points[:first]
    return (*ordered, ordered[0])


def board_edge_paths(
    profile: PlacedProfile, tool_diameter: float
) -> list[tuple[PlacedPoint, ...]]:
    """Altium's board-edge rout paths: each cutout, the outer outline, then
    each board copy's outline, each from where Altium starts it."""

    return [path for _, path in board_edge_rout_paths(profile, tool_diameter)]


def board_edge_rout_paths(
    profile: PlacedProfile, tool_diameter: float
) -> list[tuple[str | None, tuple[PlacedPoint, ...]]]:
    """``board_edge_paths``, each with the id of the copy it routs (None for
    the board's own)."""

    radius = tool_diameter / 2.0
    paths: list[tuple[str | None, tuple[PlacedPoint, ...]]] = [
        (None, _started(path))
        for cutout in profile.cutouts
        for path in offset_paths(cutout, radius, inward=True)
    ]
    paths.extend(
        (None, _started(path))
        for path in offset_paths(profile.outer, radius, inward=False)
    )
    for copy in profile.copies:
        a, b, c, d, _, _ = copy.placement
        det = a * d - b * c
        # A placement that does not invert leaves the copy in the panel's frame.
        frame = _to_child(copy.placement) if det != 0.0 else None
        for path in offset_paths(copy.outline, radius, inward=False):
            # Counter-clockwise in the child's frame: clockwise when mirrored.
            travelled = path[::-1] if det < 0.0 else path
            paths.append((copy.id, _started(travelled, frame)))
    return paths


def _stated_ring(path: Sequence[PlacedPoint]) -> GeomRing2D | None:
    """A closed path as the view states it: whole nanometres (ties to even,
    as the view rounds), from its start point, each repeated point once and
    the closing point left implicit; None for fewer than three points."""

    points: list[tuple[int, int]] = []
    for x, y in path:
        point = (round(x), round(y))
        if not points or point != points[-1]:
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    if len(points) < 3:
        return None
    return GeomRing2D.from_points(list(points))


def rout_rings(
    profile: PlacedProfile, tool_nm: int
) -> list[tuple[str | None, GeomRing2D]]:
    """A profile's board-edge rout paths (``board_edge_rout_paths``) for a
    tool of ``tool_nm``, in Altium's write order, each with the id of the
    copy it routs (None for the board's own), placed in the profile's frame,
    starting at Altium's start point and counter-clockwise in its board's
    frame (clockwise on a mirrored copy)."""

    found: list[tuple[str | None, GeomRing2D]] = []
    for copy, path in board_edge_rout_paths(profile, float(tool_nm)):
        ring = _stated_ring(path)
        if ring is not None:
            found.append((copy, ring))
    return found
