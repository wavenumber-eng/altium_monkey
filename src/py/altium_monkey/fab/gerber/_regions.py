"""Outlines as single Gerber contours, holes joined into their outline.

An outline is first made canonical (``altium_monkey.fab.view.regions``):
its simple regions, each exterior counter-clockwise with the clockwise holes
it holds, the largest first, then each island. Each ring is a cycle of
nodes; a node's segment runs to the next node, as a line or as an arc about
``center``, and arcs are split where they cross a quadrant boundary, so a
ring's rightmost point is a node.

Holes are joined by cut-ins (Ucamco 2026.05 section 4.10.3): a hole's
rightmost node is bridged along +x to the nearest boundary already in the
contour, the exterior or a hole joined before it, and the hole is traversed
from there and back. Holes are joined in order of their rightmost x, so a
bridge crosses no boundary. A hole whose bridge finds no boundary is joined
to the exterior's nearest node; where that node is within ``TOUCH_NM`` of
the hole's rightmost node, the hole touches the exterior there and is
entered at the node itself, so the cut-in has no length (a pixel hole one
nanometre past its outline's corner made a diagonal cut-in, against
4.10.3). An island is a contour of its own, so every cut-in of a contour is
horizontal. As Rust's ``gerber::regions``.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence

from altium_monkey.fab.geometry.placed import PlacedPiece, PlacedPoint
from altium_monkey.fab.view.regions import (
    Node,
    reversed_ring,
    ring_nodes,
    signed_area,
)


# Where a hole's rightmost node lies this close to its exterior's nearest
# node (nanometres, the views' flattening tolerance), the two touch.
TOUCH_NM = 100.0


class _Segment:
    """An original ring segment and the nodes that split it since."""

    __slots__ = ("node", "end", "rank", "ymin", "ymax", "split_t", "split_nodes")

    def __init__(self, node: Node, rank: int) -> None:
        p, q = node.point, node.next.point
        self.node = node
        self.end = q
        self.rank = rank
        self.ymin, self.ymax = (p[1], q[1]) if p[1] <= q[1] else (q[1], p[1])
        self.split_t: list[float] | None = None
        self.split_nodes: list[Node] = []

    def start_for(self, t: float) -> Node:
        """The node that starts the part of this segment holding ``t``."""

        if self.split_t is None:
            return self.node
        index = bisect.bisect_right(self.split_t, t)
        return self.node if index == 0 else self.split_nodes[index - 1]

    def add_split(self, t: float, node: Node) -> None:
        if self.split_t is None:
            self.split_t = []
        index = bisect.bisect_right(self.split_t, t)
        self.split_t.insert(index, t)
        self.split_nodes.insert(index, node)


def _line_hit(seg: _Segment, hx: float, hy: float) -> tuple[float, float] | None:
    (ax, ay), (bx, by) = seg.node.point, seg.end
    if ay == by:
        lo, hi = min(ax, bx), max(ax, bx)
        if hi < hx:
            return None
        x = max(lo, hx)
        return x, 0.0 if bx == ax else (x - ax) / (bx - ax)
    t = (hy - ay) / (by - ay)
    x = ax + t * (bx - ax)
    return (x, t) if x >= hx else None


def _arc_hit(seg: _Segment, hx: float, hy: float) -> tuple[float, float] | None:
    center = seg.node.center
    assert center is not None
    (ax, ay), (bx, by) = seg.node.point, seg.end
    radius = math.dist(center, (ax, ay))
    dy = min(max(hy - center[1], -radius), radius)
    dx = math.sqrt(max(0.0, radius * radius - dy * dy))
    x = center[0] + dx if (ax + bx) / 2.0 >= center[0] else center[0] - dx
    if x < hx:
        return None
    start = math.atan2(ay - center[1], ax - center[0])
    whole = abs(_angle_between(start, math.atan2(by - center[1], bx - center[0])))
    part = abs(_angle_between(start, math.atan2(hy - center[1], x - center[0])))
    return x, 0.0 if whole == 0.0 else min(part / whole, 1.0)


def _angle_between(a: float, b: float) -> float:
    return (b - a + math.pi) % math.tau - math.pi


class _Index:
    """Ring segments bucketed by their y extent, for horizontal rays."""

    def __init__(self, segments: list[_Segment]) -> None:
        self.low = min(seg.ymin for seg in segments)
        high = max(seg.ymax for seg in segments)
        self.count = max(1, min(4096, len(segments) // 4))
        self.step = (high - self.low) / self.count or 1.0
        self.buckets: list[list[_Segment]] = [[] for _ in range(self.count)]
        for seg in segments:
            for bucket in range(self._bucket(seg.ymin), self._bucket(seg.ymax) + 1):
                self.buckets[bucket].append(seg)

    def _bucket(self, y: float) -> int:
        return min(self.count - 1, max(0, int((y - self.low) / self.step)))

    def nearest(
        self, hx: float, hy: float, rank: int
    ) -> tuple[_Segment, float, float] | None:
        best: tuple[_Segment, float, float] | None = None
        for seg in self.buckets[self._bucket(hy)]:
            if seg.rank >= rank or not seg.ymin <= hy <= seg.ymax:
                continue
            hit = (_line_hit if seg.node.center is None else _arc_hit)(seg, hx, hy)
            if hit is not None and (best is None or hit[0] < best[1]):
                best = (seg, hit[0], hit[1])
        return best


def _splice(
    seg: _Segment, t: float, point: PlacedPoint, hole: list[Node], at: int
) -> None:
    start = seg.start_for(t)
    entry = hole[at]
    out = Node(point)
    rest = Node(point, start.center, start.clockwise)
    back = Node(entry.point)
    rest.next = start.next
    start.next = out
    out.next = entry
    hole[at - 1].next = back
    back.next = rest
    seg.add_split(t, rest)


def _nearest_node(nodes: Sequence[Node], point: PlacedPoint) -> int:
    return min(range(len(nodes)), key=lambda i: math.dist(nodes[i].point, point))


def joined_contour(exterior: list[Node], holes: list[list[Node]]) -> list[Node]:
    """The exterior with every hole joined in, as one node cycle from its start."""

    if not holes:
        return exterior
    ordered = sorted(holes, key=lambda ring: -max(node.point[0] for node in ring))
    segments = [_Segment(node, 0) for node in exterior]
    for rank, ring in enumerate(ordered, start=1):
        segments.extend(_Segment(node, rank) for node in ring)
    index = _Index(segments)
    exterior_segments = segments[: len(exterior)]
    for rank, ring in enumerate(ordered, start=1):
        # Of several nodes at the rightmost x, the last in ring order, as
        # Rust's ``max_by`` takes it: one cut-in in both writers.
        at = max(range(len(ring)), key=lambda i: (ring[i].point[0], i))
        hx, hy = ring[at].point
        hit = index.nearest(hx, hy, rank)
        if hit is None:
            near = _nearest_node(exterior, ring[at].point)
            if math.dist(exterior[near].point, ring[at].point) <= TOUCH_NM:
                ring[at].point = exterior[near].point
            _splice(exterior_segments[near], 0.0, exterior[near].point, ring, at)
            continue
        seg, x, t = hit
        _splice(seg, t, (x, hy), ring, at)
    return _walk(exterior[0], len(segments) + 4 * len(holes))


def _walk(start: Node, bound: int) -> list[Node]:
    nodes = [start]
    node = start.next
    while node is not start and len(nodes) <= bound:
        nodes.append(node)
        node = node.next
    return nodes


def outline_contours(
    pieces: Sequence[PlacedPiece], holes: Sequence[Sequence[PlacedPiece]]
) -> list[list[Node]]:
    """An outline as one Gerber contour: its exterior counter-clockwise with
    each hole joined in clockwise (none for an outline of no ring). The
    items of outputs ``gerber`` and ``svg`` state each region canonical
    (``altium_monkey.fab.view.regions``); a region stated otherwise (another
    output's items, hand items) is written as stated. A placement that
    mirrors a region turns it the other way, so the rings are turned here."""

    exterior = ring_nodes(pieces)
    if not exterior:
        return []
    if signed_area(exterior) < 0:
        exterior = reversed_ring(exterior)
    rings: list[list[Node]] = []
    for hole in holes:
        ring = ring_nodes(hole)
        if ring:
            rings.append(reversed_ring(ring) if signed_area(ring) > 0 else ring)
    return [joined_contour(exterior, rings)]
