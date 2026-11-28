"""Canonical simple regions: an outline's rings as simple loops, each
exterior counter-clockwise with the clockwise holes it holds.

The view fills an outline's rings by non-zero winding and states a ring
as its source saves it, so a ring may come and go along one line, cross itself or hold a
spike. A region is canonical when it is an outer ring and its holes, no ring
crossing itself and no spike; the
Gerber writer then joins each region's holes by cut-ins
(``altium_monkey.fab.gerber._regions``).

Each ring is a cycle of nodes; a node's segment runs to the next node, as a
line or as an arc about ``center``. Arcs are split where they cross a
quadrant boundary, so every arc part is monotone in x and y and a ring's
rightmost point is a node.

A ring that comes and goes along one line (a region stored with a bridge to
its hole or to an island, a pour outline with a spike) is cut there into the
loops it joins (``simple_rings``). Each loop is then taken without its
spikes within 100 nm (``spike_free_ring``, the rule the plane films take
board rings by): a ring that goes out and comes back along one slanted line
through points a few nanometres apart covers nothing there. A loop that
turns as a hole but lies in no exterior encloses area of its own, as the
stored ring fills it: it is an island, a region of its own.

A ring whose line segments cross each other (a figure eight, a teardrop
whose lobes cancel) is first cut at each crossing into the loops it makes
(``_crossing_loops``), and each loop is filled or not by the ring's winding
inside it (``_winding``), whatever its own turn. Each lobe of a figure eight
is filled, as Altium's Gerber fills them, though their signed areas cancel.
As Rust's ``view::regions``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from typing import cast

import numpy as np
import shapely

from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    SPIKE_NM,
    PlacedArc,
    PlacedShapeError,
    PlacedOutline,
    PlacedPiece,
    PlacedPoint,
    arc_sweep,
    shape_from_geometry,
    spike_free_ring,
)
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomPathSegment2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRing2D,
)

_QUARTER = math.pi / 2.0
_ANGLE_EPSILON = 1e-12
# Exact cardinal directions keep split points on the circle's extremes.
_CARDINAL = ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))
# A loop enclosing less than this (nm^2) is a spike, not a hole or island.
_NO_AREA = 1.0

# A segment end this close (nm) to another segment's line touches it rather
# than crossing it, far above the float noise of board nanometres.
_CROSS_NM = 1.0
# How far inside a loop (nm, at most) its winding is probed.
_PROBE_NM = 1.0
# An arc of at least this sweep (radians) is a whole turn, stated as two
# half arcs (a ring's ends of one arc would coincide).
_WHOLE_TURN = math.tau - 1e-12
# Each outline arc's own number, so a ring's parts of one arc are told
# from another arc's.
_ARCS = itertools.count()


class Node:
    """One ring node; its segment runs to ``next``, an arc part of the
    outline arc ``arc`` numbers where it has a ``center``."""

    __slots__ = ("point", "center", "clockwise", "next", "arc")

    def __init__(
        self,
        point: PlacedPoint,
        center: PlacedPoint | None = None,
        clockwise: bool = False,
        arc: int | None = None,
    ) -> None:
        self.point = point
        self.center = center
        self.clockwise = clockwise
        self.next: Node = self
        self.arc = arc


def _boundary_angles(arc: PlacedArc) -> list[tuple[float, PlacedPoint]]:
    """The arc's start, its quadrant crossings and its end, with their points."""

    a0, a1 = arc.start, arc.start + arc.sweep
    cx, cy = arc.center
    found = [(a0, arc.point_at(0.0))]
    if arc.sweep > 0:
        ks = range(math.floor(a0 / _QUARTER) + 1, math.ceil(a1 / _QUARTER))
    else:
        ks = range(math.ceil(a0 / _QUARTER) - 1, math.floor(a1 / _QUARTER), -1)
    for k in ks:
        angle = k * _QUARTER
        if abs(angle - a0) <= _ANGLE_EPSILON or abs(angle - a1) <= _ANGLE_EPSILON:
            continue
        ux, uy = _CARDINAL[k % 4]
        found.append((angle, (cx + arc.radius * ux, cy + arc.radius * uy)))
    found.append((a1, arc.point_at(1.0)))
    return found


def ring_nodes(pieces: Sequence[PlacedPiece], *, arc_ends: bool = False) -> list[Node]:
    """The ring of an outline's pieces as linked nodes (an empty list for none).

    With ``arc_ends`` (canonical regions), a corner where the arc before it
    ends is that arc's end: one node, not a line of no length after the
    arc, which the spike rule would take out and so restate the ring for
    nothing; the ring's first corner likewise where its last arc ends."""

    nodes: list[Node] = []
    # Whether the last node is an arc's end that a corner on it joins.
    after_arc = False
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            after_arc = _add_arc_nodes(nodes, piece) and arc_ends
            continue
        if not (after_arc and math.dist(nodes[-1].point, piece) <= COINCIDENT_NM):
            nodes.append(Node(piece))
        after_arc = False
    if after_arc and _starts_on_its_end(pieces, nodes):
        del nodes[0]
    return _linked(nodes)


def _add_arc_nodes(nodes: list[Node], arc: PlacedArc) -> bool:
    """An arc's nodes, split at each quadrant boundary, then its end; a
    degenerate arc's one point. Whether the arc's end is a node."""

    if arc.radius <= 0.0 or arc.sweep == 0.0:
        nodes.append(Node(arc.point_at(0.0)))
        return False
    clockwise = arc.sweep < 0
    angles = _boundary_angles(arc)
    number = next(_ARCS)
    for _, point in angles[:-1]:
        nodes.append(Node(point, arc.center, clockwise, number))
    nodes.append(Node(angles[-1][1]))
    return True


def _starts_on_its_end(pieces: Sequence[PlacedPiece], nodes: Sequence[Node]) -> bool:
    """Whether a ring whose last node is an arc's end starts with a corner
    on it."""

    return (
        len(nodes) > 2
        and not isinstance(pieces[0], PlacedArc)
        and math.dist(nodes[-1].point, nodes[0].point) <= COINCIDENT_NM
    )


def _part_sweep(node: Node) -> float:
    center = node.center
    assert center is not None
    p, q = node.point, node.next.point
    ux, uy = p[0] - center[0], p[1] - center[1]
    vx, vy = q[0] - center[0], q[1] - center[1]
    sweep = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
    if node.clockwise and sweep > 0:
        sweep -= math.tau
    elif not node.clockwise and sweep < 0:
        sweep += math.tau
    return sweep


def signed_area(nodes: Sequence[Node]) -> float:
    """The ring's signed area, arcs included; positive is counter-clockwise."""

    twice = 0.0
    for node in nodes:
        p, q = node.point, node.next.point
        twice += p[0] * q[1] - q[0] * p[1]
        if node.center is not None:
            sweep = _part_sweep(node)
            radius = math.dist(node.center, p)
            twice += radius * radius * (sweep - math.sin(sweep))
    return twice / 2.0


def reversed_ring(nodes: Sequence[Node]) -> list[Node]:
    """The same ring traversed the other way; arcs turn the other way."""

    count = len(nodes)
    turned = [
        Node(
            nodes[-index % count].point,
            nodes[(-index - 1) % count].center,
            not nodes[(-index - 1) % count].clockwise,
            nodes[(-index - 1) % count].arc,
        )
        for index in range(count)
    ]
    for index, node in enumerate(turned):
        node.next = turned[(index + 1) % count]
    return turned


def _key(point: PlacedPoint) -> tuple[int, int]:
    """A point to the nanometre, for telling coincident points."""

    return (round(point[0]), round(point[1]))


def _linked(nodes: list[Node]) -> list[Node]:
    for index, node in enumerate(nodes):
        node.next = nodes[(index + 1) % len(nodes)]
    return nodes


def _keyhole(nodes: Sequence[Node]) -> tuple[int, int] | None:
    """The first two line segments of the ring that run between the same two
    points (to the nanometre) in opposite directions, by index: a bridge
    joining two loops of one ring, or a spike."""

    seen: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
    count = len(nodes)
    for index, node in enumerate(nodes):
        if node.center is not None:
            continue
        a, b = _key(node.point), _key(nodes[(index + 1) % count].point)
        if a == b:
            continue
        back = seen.get((b, a))
        if back is not None:
            return back, index
        seen.setdefault((a, b), index)
    return None


def _without_spikes(ring: list[Node]) -> list[Node]:
    """The loop's nodes without its spikes (``spike_free_ring``); a node
    that starts or ends an arc part stays."""

    fixed = [
        node.center is not None or ring[index - 1].center is not None
        for index, node in enumerate(ring)
    ]
    kept = spike_free_ring([node.point for node in ring], fixed)
    return ring if len(kept) == len(ring) else [ring[index] for index in kept]


def simple_rings(nodes: list[Node]) -> list[list[Node]]:
    """The ring cut at each bridge into the loops it joins, with loops that
    enclose nothing (a spike) left out.

    A ring that comes and goes along one line, such as a region stored with a
    bridge to its hole or to an island, or a pour outline with a spike, would
    keep that line as a cut-in of its own direction, perhaps not horizontal
    or vertical, against 4.10.3. Its loops cover the same area; each is then
    a hole or an exterior by its turn, and the holes are joined by
    horizontal cut-ins."""

    pending, done = [nodes], []
    while pending:
        ring = pending.pop()
        found = _keyhole(ring) if len(ring) > 2 else None
        if found is None:
            kept = _without_spikes(ring)
            if len(kept) < len(ring):
                # Taking a spike out may leave a bridge to cut.
                pending.append(_linked(kept))
            elif len(ring) >= 2 and abs(signed_area(_linked(ring))) > _NO_AREA:
                done.append(ring)
            continue
        first, second = found
        pending.append(_linked(ring[:first] + ring[second + 1 :]))
        pending.append(_linked(ring[first + 1 : second]))
    return done


def _inside(point: PlacedPoint, ring: Sequence[Node]) -> bool:
    """Whether the point lies inside the ring's corners (even-odd), arcs
    taken as their chords."""

    x, y = point
    inside = False
    count = len(ring)
    for index, node in enumerate(ring):
        (ax, ay), (bx, by) = node.point, ring[(index + 1) % count].point
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _owner(hole: Sequence[Node], exteriors: Sequence[list[Node]]) -> int | None:
    """The smallest exterior holding the hole (tried at the middle of its
    first side), or None when none does."""

    a, b = hole[0].point, hole[0].next.point
    probe = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    holding = [index for index, ring in enumerate(exteriors) if _inside(probe, ring)]
    if not holding:
        return None
    return min(holding, key=lambda index: signed_area(exteriors[index]))


def _crossing(
    p: PlacedPoint, q: PlacedPoint, r: PlacedPoint, s: PlacedPoint
) -> tuple[PlacedPoint, float, float] | None:
    """Where segment ``p``-``q`` crosses segment ``r``-``s``, and how far along
    each, when each one's ends lie on opposite sides of the other's line,
    farther than ``_CROSS_NM`` from it."""

    def cross(o: PlacedPoint, a: PlacedPoint, b: PlacedPoint) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    def apart(d1: float, d2: float, length: float) -> bool:
        tolerance = _CROSS_NM * length
        return (d1 > tolerance and d2 < -tolerance) or (
            d1 < -tolerance and d2 > tolerance
        )

    d1, d2 = cross(p, q, r), cross(p, q, s)
    d3, d4 = cross(r, s, p), cross(r, s, q)
    if not apart(d1, d2, math.dist(p, q)) or not apart(d3, d4, math.dist(r, s)):
        return None
    t = d3 / (d3 - d4)
    u = d1 / (d1 - d2)
    return (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])), t, u


_Crossing = tuple[PlacedPoint, tuple[tuple[int, float], tuple[int, float]]]
_Line = tuple[int, PlacedPoint, PlacedPoint]
# A line in the sweep: its rightmost x, its lowest and highest y, the line.
_Swept = tuple[float, float, float, _Line]
_Pass = tuple[Node, int | None]


def _ring_lines(ring: Sequence[Node]) -> list[_Line]:
    """The ring's line segments of some length, by ring position, ordered by
    their leftmost x."""

    lines = [
        (index, node.point, node.next.point)
        for index, node in enumerate(ring)
        if node.center is None and node.point != node.next.point
    ]
    return sorted(lines, key=lambda line: min(line[1][0], line[2][0]))


def _crossings_of(
    line: _Line, low: float, high: float, others: Sequence[_Swept], count: int
) -> list[_Crossing]:
    """Where ``line``, from y ``low`` to ``high``, crosses each of ``others``
    but its neighbours in a ring of ``count`` segments. A line whose y extent
    lies apart from it is not tried: two segments cross at a point of both."""

    position, start, end = line
    found: list[_Crossing] = []
    for _, other_low, other_high, (other, other_start, other_end) in others:
        if other_high < low or other_low > high:
            continue
        if abs(position - other) in (0, 1, count - 1):
            continue
        hit = _crossing(start, end, other_start, other_end)
        if hit is not None:
            point, t, u = hit
            found.append((point, ((position, t), (other, u))))
    return found


def _line_crossings(ring: Sequence[Node]) -> list[_Crossing]:
    """The ring's line segments that cross another of its line segments, each
    crossing once: its point and, for both segments, the ring position the
    segment starts at and how far along it the crossing lies. Segments that
    only touch, meet end to end or overlap along one line do not cross; arc
    parts are not cut."""

    active: list[_Swept] = []
    found: list[_Crossing] = []
    for line in _ring_lines(ring):
        (sx, sy), (ex, ey) = line[1], line[2]
        left = min(sx, ex)
        low, high = (sy, ey) if sy <= ey else (ey, sy)
        active = [other for other in active if other[0] >= left]
        found.extend(_crossings_of(line, low, high, active, len(ring)))
        active.append((max(sx, ex), low, high, line))
    return found


def _crossing_sequence(
    ring: Sequence[Node], crossings: Sequence[_Crossing]
) -> list[_Pass]:
    """The ring's nodes with a new node at each pass through a crossing, in
    order along each segment, each pass naming its crossing."""

    along: dict[int, list[tuple[float, int]]] = {}
    for crossing_id, (_, passes) in enumerate(crossings):
        for position, t in passes:
            along.setdefault(position, []).append((t, crossing_id))
    sequence: list[_Pass] = []
    for position, node in enumerate(ring):
        sequence.append((node, None))
        sequence.extend(
            (Node(crossings[crossing_id][0]), crossing_id)
            for _, crossing_id in sorted(along.get(position, ()))
        )
    return sequence


def _first_pass(stack: Sequence[_Pass], crossing_id: int | None) -> int | None:
    """Where the stack passed the crossing first, if it is still open there."""

    if crossing_id is None:
        return None
    return next(
        (index for index, (_, seen) in enumerate(stack) if seen == crossing_id), None
    )


def _crossing_loops(ring: list[Node]) -> list[list[Node]] | None:
    """The ring cut at each crossing of its line segments into the loops it
    makes, each linked; None when no segment crosses another. A crossing
    whose first pass lies in a loop already cut off stays a point where the
    loop touches itself."""

    crossings = _line_crossings(ring)
    if not crossings:
        return None
    stack: list[_Pass] = []
    loops: list[list[Node]] = []
    for node, crossing_id in _crossing_sequence(ring, crossings):
        first = _first_pass(stack, crossing_id)
        if first is None:
            stack.append((node, crossing_id))
            continue
        loops.append([item for item, _ in stack[first:]])
        del stack[first:]
        stack.append((node, None))
    loops.append([item for item, _ in stack])
    return [_linked(lobe) for lobe in loops if len(lobe) >= 3]


def _probe(ring: Sequence[Node]) -> PlacedPoint:
    """A point just inside a simple loop: off the middle of its longest line
    segment (else of its longest chord), to the side its turn encloses."""

    inward = 1.0 if signed_area(ring) >= 0.0 else -1.0
    _, a, b = max(
        ((node.center is None, node.point, node.next.point) for node in ring),
        key=lambda segment: (segment[0], math.dist(segment[1], segment[2])),
    )
    length = math.dist(a, b)
    if length <= 0.0:
        return a
    step = min(_PROBE_NM, length / 4.0) * inward / length
    return (
        (a[0] + b[0]) / 2.0 - (b[1] - a[1]) * step,
        (a[1] + b[1]) / 2.0 + (b[0] - a[0]) * step,
    )


def _winding(point: PlacedPoint, corners: Sequence[PlacedPoint]) -> int:
    """The winding number of the closed polygon through ``corners`` about
    ``point`` (arcs taken as their chords): the view fills where it is not
    zero."""

    x, y = point
    turns = 0
    count = len(corners)
    for index, (ax, ay) in enumerate(corners):
        bx, by = corners[(index + 1) % count]
        side = (bx - ax) * (y - ay) - (x - ax) * (by - ay)
        if ay <= y < by and side > 0.0:
            turns += 1
        elif by <= y < ay and side < 0.0:
            turns -= 1
    return turns


def _loops(ring: list[Node], *, exterior: bool) -> list[tuple[list[Node], bool]]:
    """The simple loops of one ring of an outline, its exterior or a hole,
    each with whether it is material. A ring whose sides cross
    (``_crossing_loops``) is taken by its winding inside each loop: a loop the
    ring winds about is the ring's own, material of the exterior or cut away
    by a hole, and one it does not wind about is the other, each turned to
    its role. Any other ring's loops are taken by their turn."""

    corners = [node.point for node in ring]
    lobes = _crossing_loops(ring)
    if lobes is None:
        return [(part, signed_area(part) > 0) for part in simple_rings(ring)]
    found: list[tuple[list[Node], bool]] = []
    for lobe in lobes:
        for part in simple_rings(lobe):
            material = (_winding(_probe(part), corners) != 0) == exterior
            if (signed_area(part) > 0) != material:
                part = reversed_ring(part)
            found.append((part, material))
    return found


SimpleRegion = tuple[list[Node], list[list[Node]]]
"""A simple region: its exterior and the holes it holds."""


def simple_regions(
    pieces: Sequence[PlacedPiece], holes: Sequence[Sequence[PlacedPiece]]
) -> tuple[list[SimpleRegion], bool]:
    """An outline's simple regions, each exterior counter-clockwise with the
    clockwise holes it holds, the largest first, then each island, a loop
    that turns as a hole but lies in no exterior, turned counter-clockwise
    (none when the outline encloses nothing); and whether the outline
    already is one: its rings as they are, but for their turn. One region,
    unless a bridge in its rings joins an island to it (``simple_rings``)
    or a ring crosses itself (``_crossing_loops``)."""

    exterior = ring_nodes(pieces, arc_ends=True)
    if not exterior:
        return [], False
    if signed_area(exterior) < 0:
        exterior = reversed_ring(exterior)
    rings = [exterior]
    for hole in holes:
        ring = ring_nodes(hole, arc_ends=True)
        if not ring:
            continue
        rings.append(reversed_ring(ring) if signed_area(ring) > 0 else ring)
    exteriors: list[list[Node]] = []
    inner: list[list[Node]] = []
    for index, ring in enumerate(rings):
        for loop, material in _loops(ring, exterior=index == 0):
            (exteriors if material else inner).append(loop)
    if not exteriors:
        return [], False
    exteriors.sort(key=lambda ring: -signed_area(ring))
    owned: list[list[list[Node]]] = [[] for _ in exteriors]
    islands: list[list[Node]] = []
    for ring in inner:
        owner = _owner(ring, exteriors)
        if owner is None:
            islands.append(reversed_ring(ring))
        else:
            owned[owner].append(ring)
    regions: list[SimpleRegion] = list(zip(exteriors, owned))
    regions += [(island, []) for island in islands]
    # ``simple_rings`` and ``_loops`` hand back a ring they leave as it is.
    unchanged = (
        len(regions) == 1
        and regions[0][0] is rings[0]
        and len(regions[0][1]) == len(rings) - 1
        and all(mine is given for mine, given in zip(regions[0][1], rings[1:]))
    )
    return regions, unchanged


def canonical_regions(
    region: GeomPlanarRegion, placement: GeomAffine2D
) -> list[GeomPlanarRegion] | None:
    """A region's canonical simple regions (``simple_regions``) placed on
    the board, in whole nanometres; ``None`` when it already is one, or when
    the writers' closed set cannot place it, so it is stated as it is with
    its placement; none when it encloses nothing."""

    try:
        shape = shape_from_geometry(region, placement)
    except PlacedShapeError:
        return None
    if not isinstance(shape, PlacedOutline):
        return None
    regions, unchanged = simple_regions(shape.pieces, shape.holes)
    if unchanged:
        return None
    found: list[GeomPlanarRegion] = []
    for exterior, holes_of in regions:
        outer = _geom_ring(exterior)
        if outer is None:
            continue
        rings = [ring for ring in map(_geom_ring, holes_of) if ring is not None]
        found.append(GeomPlanarRegion(outer=outer, holes=rings))
    return found


def already_simple(regions: Sequence[GeomPlanarRegion]) -> list[bool]:
    """Whether each region is already canonical, by one sufficient test run
    over the whole list at once: every ring's vertices (each arc sampled at
    least once a quarter turn) more than ``SPIKE_NM`` apart and turning back
    nowhere within it (the spike rule's two cases, ``spike_free_ring``), and
    the region a valid polygon (no ring crossing itself or another, each
    hole inside its exterior). A region that passes is stated as it is; one
    that fails goes through ``canonical_regions``, which may still leave it
    as it is."""

    passed = np.ones(len(regions), dtype=bool)
    rings, owners = _sampled_rings(regions, passed)
    if not rings:
        return passed.tolist()
    owner = np.asarray(owners)
    spiked = np.zeros(len(regions), dtype=bool)
    np.logical_or.at(spiked, owner, _spiked_rings(rings))
    passed &= ~spiked
    kept = passed[owner]
    if kept.any():
        regions_kept, polygon_of = np.unique(owner[kept], return_inverse=True)
        kept_rings = [ring for ring, keep in zip(rings, kept) if keep]
        passed[regions_kept] &= _valid_polygons(kept_rings, polygon_of)
    return passed.tolist()


def _sampled_rings(
    regions: Sequence[GeomPlanarRegion], passed: np.ndarray
) -> tuple[list[np.ndarray], list[int]]:
    """Each region's rings sampled (``_ring_vertices``), exterior first,
    with the region each belongs to; a region with a ring that cannot be
    sampled or of fewer than three vertices fails (``passed``)."""

    rings: list[np.ndarray] = []
    owners: list[int] = []
    for index, region in enumerate(regions):
        sampled = [_ring_vertices(ring) for ring in (region.outer, *region.holes)]
        if any(xy is None or len(xy) < 3 for xy in sampled):
            passed[index] = False
            continue
        rings.extend(cast("list[np.ndarray]", sampled))
        owners.extend(index for _ in sampled)
    return rings, owners


def _valid_polygons(rings: Sequence[np.ndarray], polygon_of: np.ndarray) -> np.ndarray:
    """Whether each polygon of the rings (grouped by ``polygon_of``, its
    exterior first) is valid, in one call."""

    lengths = [len(ring) for ring in rings]
    linear = cast(
        "np.ndarray",
        shapely.linearrings(
            np.concatenate(rings), indices=np.repeat(np.arange(len(lengths)), lengths)
        ),
    )
    return np.asarray(shapely.is_valid(shapely.polygons(linear, indices=polygon_of)))


def _spiked_rings(rings: Sequence[np.ndarray]) -> np.ndarray:
    """Which rings hold a vertex within ``SPIKE_NM`` of the next or a turn
    back within it, all rings in one pass."""

    lengths = np.asarray([len(ring) for ring in rings])
    xy = np.concatenate(rings)
    ring_of = np.repeat(np.arange(len(rings)), lengths)
    starts = np.repeat(np.cumsum(lengths) - lengths, lengths)
    sizes = np.repeat(lengths, lengths)
    local = np.arange(len(xy)) - starts
    before = xy[starts + (local - 1) % sizes] - xy
    after = xy[starts + (local + 1) % sizes] - xy
    step = np.hypot(after[:, 0], after[:, 1])
    back = np.maximum(np.hypot(before[:, 0], before[:, 1]), SPIKE_NM)
    cross = np.abs(before[:, 0] * after[:, 1] - before[:, 1] * after[:, 0]) / back
    dot = before[:, 0] * after[:, 0] + before[:, 1] * after[:, 1]
    vertex = (step <= SPIKE_NM) | ((cross <= SPIKE_NM) & (dot > 0))
    bad = np.zeros(len(rings), dtype=bool)
    np.logical_or.at(bad, ring_of, vertex)
    return bad


def _ring_vertices(ring: GeomRing2D) -> np.ndarray | None:
    """A ring's vertices, each arc part sampled at least once per quarter
    turn so its chords follow it; None for a segment no line or circular
    arc."""

    segs = ring.segs
    if all(type(seg) is GeomPathSegmentLine for seg in segs):
        return np.asarray(ring.points, dtype=np.float64)
    points = [(float(p[0]), float(p[1])) for p in ring.points]
    count = len(points)
    out: list[PlacedPoint] = []
    for index, seg in enumerate(segs):
        start = points[index]
        out.append(start)
        if type(seg) is GeomPathSegmentLine:
            continue
        if not isinstance(seg, GeomPathSegmentCircularArc):
            return None
        end = points[(index + 1) % count]
        center = (float(seg.center[0]), float(seg.center[1]))
        sweep = arc_sweep(start, end, center, seg.direction == "cw")
        radius = math.dist(center, start)
        first = math.atan2(start[1] - center[1], start[0] - center[0])
        parts = max(2, math.ceil(abs(sweep) / _QUARTER))
        for k in range(1, parts):
            angle = first + sweep * k / parts
            out.append(
                (
                    center[0] + radius * math.cos(angle),
                    center[1] + radius * math.sin(angle),
                )
            )
    return np.asarray(out, dtype=np.float64)


_Vertex = tuple[PlacedPoint, tuple[PlacedPoint, bool, bool] | None]
"""A Geom ring's point and its segment: a line, or an arc's centre,
whether it turns clockwise and whether it is the major arc."""


def _geom_ring(ring: Sequence[Node]) -> GeomRing2D | None:
    """A loop as a Geom ring in whole nanometres, ties to even: each line
    node a point and a line, each arc's parts one circular arc from its
    first part's point (a whole turn two half arcs), then each point that
    rounds onto the next one's left out, as Rust's producer leaves it out;
    ``None`` under two points."""

    vertices: list[_Vertex] = []
    count = len(ring)
    index = 0
    while index < count:
        node = ring[index]
        if node.center is None:
            vertices.append((node.point, None))
            index += 1
            continue
        last, sweep = index, _part_sweep(node)
        while (
            last + 1 < count
            and ring[last + 1].center is not None
            and ring[last + 1].arc == node.arc
        ):
            last += 1
            sweep += _part_sweep(ring[last])
        center = node.center
        if abs(sweep) >= _WHOLE_TURN:
            radius = math.dist(center, node.point)
            start = math.atan2(node.point[1] - center[1], node.point[0] - center[0])
            half = start + sweep / 2.0
            middle = (
                center[0] + radius * math.cos(half),
                center[1] + radius * math.sin(half),
            )
            vertices.append((node.point, (center, node.clockwise, False)))
            vertices.append((middle, (center, node.clockwise, False)))
        else:
            vertices.append(
                (node.point, (center, node.clockwise, abs(sweep) > math.pi))
            )
        index = last + 1
    # A segment whose ends coincide draws nothing: its start point goes.
    at = 0
    while len(vertices) > 1 and at < len(vertices):
        following = vertices[(at + 1) % len(vertices)]
        if _rounded(vertices[at][0]) == _rounded(following[0]):
            del vertices[at]
            at = max(at - 1, 0)
        else:
            at += 1
    if len(vertices) < 2:
        return None
    points: list[GeomPoint2D] = []
    segments: list[GeomPathSegment2D] = []
    for point, arc in vertices:
        points.append(_rounded(point))
        if arc is None:
            segments.append(GeomPathSegmentLine())
            continue
        center, clockwise, major = arc
        segments.append(
            GeomPathSegmentCircularArc(
                center=_rounded(center),
                direction="cw" if clockwise else "ccw",
                major_arc=major,
            )
        )
    return GeomRing2D(points=points, segs=segments)


def _rounded(point: PlacedPoint) -> GeomPoint2D:
    """A point in whole nanometres, ties to even."""

    return GeomPoint2D(round(point[0]), round(point[1]))
