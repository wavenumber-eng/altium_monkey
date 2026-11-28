"""
Board-region bend-line coordinate frame.

A BoardRegion saves each ``BENDINGLINE{N}`` endpoint relative to the low
corner of the region's own bounding rectangle. A reader adds that anchor; a
writer fits the line to the region outline, then subtracts it.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

BendLinePoints = tuple[int, int, int, int]
"""Bend-line endpoints ``(x1, y1, x2, y2)`` in Altium internal units."""

OutlinePoint = tuple[float, float]
"""One region outline vertex in Altium internal units."""

# An endpoint this close to the outline (internal units) is already on it:
# saved endpoints sit on the region edge to within half a unit.
_ON_OUTLINE_IU = 1.0
_EDGE_PARAMETER_TOLERANCE = 1e-9


def bend_line_anchor(outline: Sequence[OutlinePoint]) -> tuple[int, int] | None:
    """
    The bend-line anchor of a region outline: its minimum x and minimum y
    (which may come from different vertices), rounded to whole internal
    units, or None for an outline with no finite vertex.
    """
    finite = [(x, y) for x, y in outline if math.isfinite(x) and math.isfinite(y)]
    if not finite:
        return None
    return (
        _round_iu(min(x for x, _ in finite)),
        _round_iu(min(y for _, y in finite)),
    )


def bend_line_to_board(
    saved: BendLinePoints,
    anchor: tuple[int, int],
) -> BendLinePoints:
    """The saved region-relative endpoints moved into board coordinates."""
    x0, y0 = anchor
    x1, y1, x2, y2 = saved
    return (x1 + x0, y1 + y0, x2 + x0, y2 + y0)


def bend_line_from_board(
    board: BendLinePoints,
    outline: Sequence[OutlinePoint],
) -> BendLinePoints | None:
    """
    The region-relative endpoints a writer saves for a board-coordinate bend
    line: fitted to the outline, then relative to its anchor. None when the
    outline has no finite vertex.
    """
    anchor = bend_line_anchor(outline)
    if anchor is None:
        return None
    x1, y1, x2, y2 = fit_bend_line_to_outline(board, outline)
    x0, y0 = anchor
    return (x1 - x0, y1 - y0, x2 - x0, y2 - y0)


def fit_bend_line_to_outline(
    board: BendLinePoints,
    outline: Sequence[OutlinePoint],
) -> BendLinePoints:
    """
    The bend line extended or clipped to the outline chord through its
    midpoint, as Altium re-fits a region's bend line to the region shape.

    An endpoint already on the outline stays as it is. A degenerate line, or
    one whose midpoint is not inside the outline, is returned unchanged.
    """
    x1, y1, x2, y2 = board
    ring = _ring(outline)
    if (x1 == x2 and y1 == y2) or len(ring) < 3:
        return board
    if not _inside(((x1 + x2) / 2.0, (y1 + y2) / 2.0), ring):
        return board
    crossings = _crossings(board, ring)
    before = [t for t in crossings if t <= 0.5]
    after = [t for t in crossings if t >= 0.5]
    if not before or not after:
        return board
    start = _fitted_end((x1, y1), board, max(before), ring)
    end = _fitted_end((x2, y2), board, min(after), ring)
    return (*start, *end)


def _fitted_end(
    original: tuple[int, int],
    board: BendLinePoints,
    parameter: float,
    ring: list[OutlinePoint],
) -> tuple[int, int]:
    if _distance_to_ring(original, ring) <= _ON_OUTLINE_IU:
        return original
    x1, y1, x2, y2 = board
    return (
        _round_iu(x1 + parameter * (x2 - x1)),
        _round_iu(y1 + parameter * (y2 - y1)),
    )


def _ring(outline: Sequence[OutlinePoint]) -> list[OutlinePoint]:
    ring = [(x, y) for x, y in outline if math.isfinite(x) and math.isfinite(y)]
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    return ring


def _edges(ring: list[OutlinePoint]) -> list[tuple[OutlinePoint, OutlinePoint]]:
    return [(ring[index], ring[(index + 1) % len(ring)]) for index in range(len(ring))]


def _crossings(board: BendLinePoints, ring: list[OutlinePoint]) -> list[float]:
    """Line parameters where the infinite bend line meets an outline edge."""
    x1, y1, x2, y2 = board
    dx, dy = float(x2 - x1), float(y2 - y1)
    found: list[float] = []
    for (ax, ay), (bx, by) in _edges(ring):
        ex, ey = bx - ax, by - ay
        denominator = dx * ey - dy * ex
        if denominator == 0.0:
            continue
        px, py = ax - x1, ay - y1
        edge_parameter = (px * dy - py * dx) / denominator
        if (
            -_EDGE_PARAMETER_TOLERANCE
            <= edge_parameter
            <= 1 + _EDGE_PARAMETER_TOLERANCE
        ):
            found.append((px * ey - py * ex) / denominator)
    return found


def _inside(point: tuple[float, float], ring: list[OutlinePoint]) -> bool:
    x, y = point
    inside = False
    for (ax, ay), (bx, by) in _edges(ring):
        if (ay > y) != (by > y):
            crossing = ax + (y - ay) * (bx - ax) / (by - ay)
            if x < crossing:
                inside = not inside
    return inside


def _distance_to_ring(point: tuple[int, int], ring: list[OutlinePoint]) -> float:
    return min(_distance_to_edge(point, a, b) for a, b in _edges(ring))


def _distance_to_edge(
    point: tuple[int, int],
    a: OutlinePoint,
    b: OutlinePoint,
) -> float:
    px, py = point
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else ((px - ax) * dx + (py - ay) * dy) / length
    t = max(0.0, min(1.0, t))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _round_iu(value: float) -> int:
    """Round half away from zero, the same in every implementation."""
    magnitude = math.floor(abs(value) + 0.5)
    return int(magnitude if value >= 0 else -magnitude)
