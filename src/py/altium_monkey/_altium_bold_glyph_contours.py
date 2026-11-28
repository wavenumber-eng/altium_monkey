"""Altium's cleanup of a bold TrueType glyph's contours.

Altium draws a TrueType Text through GDI (``GetGlyphOutlineW``, ``GGO_NATIVE``
at the 2,160-pixel cell). When the Text is bold (``lfWeight`` 700) it then
cleans each flattened contour of the glyph before the glyphs are combined
(26.10.1.6, when the font's bold flag is set; the Texts6 record notes, "Bold
TrueType Contours"):

- The contour is split at its proper self-crossings: a vertex that lies on
  another edge, an end-to-end touch or two parallel edges are not crossings.
- Walking the pieces in order, a closed piece (a loop that leaves a crossing
  and comes back to it) no longer than 70% of the contour's perimeter is
  dropped; the first longer one replaces the whole contour.
- Otherwise the contour is rebuilt from the pieces that are kept and at least
  5% of its perimeter long or 1% of its area large, in order.

GDI's simulated bold crosses a glyph's outline over itself where it closes a
gap (Gabriola's "R", Impact's "a") or folds a corner (Gabriola's "M"); the
cleanup removes those loops, so Altium fills them. The glyphs are then
combined by GPC's union, whose even-odd fill the containment parity of the
caller follows. Evidence: a capture whose every hole in Altium's IPC-2581
a replay of these steps on GDI's own outlines reproduces.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

Point = tuple[float, float]

# Altium compares coordinates in its internal unit (1/10000 mil = 2.54e-6 mm):
# two points are equal within 1e-4 units and a point lies on a
# segment within 1e-7 units.
_SAME_POINT_MM = 1e-4 * 2.54e-6
_ON_SEGMENT_MM = 1e-7 * 2.54e-6
# Tolerance 0.1 of the contour's perimeter, minimum area 0.01 of
# its area; the cleanup drops a closed piece up to 7 tolerances long and keeps
# an open piece of half a tolerance.
_TOLERANCE_OF_PERIMETER = 0.1
_CLOSED_PIECE_TOLERANCES = 7.0
_AREA_OF_CONTOUR = 0.01


def clean_bold_glyph_contour(contour: Sequence[Point]) -> list[Point]:
    """``contour`` (mm, implicitly closed) as Altium cleans a bold glyph's contour."""

    points = list(contour)
    if len(points) < 3:
        return points
    pieces = _pieces(points)
    if len(pieces) <= 1:
        return points
    perimeter = _closed_length(points)
    tolerance = _TOLERANCE_OF_PERIMETER * perimeter
    cleaned = _first_long_closed_piece(pieces, tolerance)
    if cleaned is None:
        cleaned = _rebuilt(pieces, tolerance, _AREA_OF_CONTOUR * abs(_area(points)))
    if cleaned is None:
        return points
    # The result closes as the contour did: a repeated last point or none.
    return cleaned if _same(points[-1], points[0]) else _open_ring(cleaned)


def _first_long_closed_piece(
    pieces: list[list[Point]], tolerance: float
) -> list[Point] | None:
    """Mark short closed pieces dropped; the first long one replaces the contour."""

    for piece in pieces:
        if not _is_closed(piece):
            continue
        if _open_length(piece) <= _CLOSED_PIECE_TOLERANCES * tolerance:
            piece.clear()
            continue
        return piece
    return None


def _rebuilt(
    pieces: list[list[Point]], tolerance: float, minimum_area: float
) -> list[Point] | None:
    """The kept pieces joined in order, consecutive duplicates skipped."""

    out: list[Point] = []
    last: Point = (0.0, 0.0)
    for piece in pieces:
        if not piece:
            continue
        if _open_length(piece) < tolerance / 2.0 and abs(_area(piece)) < minimum_area:
            continue
        for point in piece:
            if not _same(last, point):
                out.append(point)
            last = point
    if not out:
        return None
    if not _is_closed(out):
        out.append(out[0])
    return out if _is_closed(out) else None


def _pieces(points: list[Point]) -> list[list[Point]]:
    """The contour cut at every proper self-crossing: each piece
    runs from a crossing (or the first point) to the next crossing (or back
    to the first point); two crossings on one edge bound a two-point piece."""

    count = len(points)
    edges = [(points[k], points[(k + 1) % count]) for k in range(count)]
    boxes = [_box(edge) for edge in edges]
    pieces: list[list[Point]] = []
    current: list[Point] | None = None
    for k, edge in enumerate(edges):
        crossings = _edge_crossings(k, edges, boxes)
        if current is None:
            current = []
            pieces.append(current)
        current.append(edge[0])
        if crossings:
            current = _split_edge(current, crossings, pieces)
        if k == count - 1 and current is not None:
            current.append(edge[1])
    return pieces


def _split_edge(
    current: list[Point], crossings: list[Point], pieces: list[list[Point]]
) -> list[Point] | None:
    """End ``current`` at the edge's first crossing and start the pieces after it."""

    current.append(crossings[0])
    for index, crossing in enumerate(crossings):
        piece = [crossing]
        pieces.append(piece)
        if index == len(crossings) - 1:
            return piece
        piece.append(crossings[index + 1])
    return None


def _edge_crossings(
    k: int,
    edges: list[tuple[Point, Point]],
    boxes: list[tuple[float, float, float, float]],
) -> list[Point]:
    """Edge ``k``'s proper crossings with the others, nearest its start first."""

    edge = edges[k]
    box = boxes[k]
    found: list[tuple[float, Point]] = []
    for j, other in enumerate(edges):
        if j == k or not _boxes_meet(box, boxes[j]) or other == edge:
            continue
        crossing = _crossing(edge, other)
        if crossing is not None:
            found.append((math.dist(crossing, edge[0]), crossing))
    found.sort(key=lambda item: item[0])
    return [point for _, point in found]


def _crossing(first: tuple[Point, Point], second: tuple[Point, Point]) -> Point | None:
    """Where two segments cross, or None when an end of either
    lies on the other, they are parallel or they do not meet."""

    (ax, ay), (bx, by) = first
    (cx, cy), (dx, dy) = second
    if (
        _distance_to_segment(second[0], first) <= _ON_SEGMENT_MM
        or _distance_to_segment(second[1], first) <= _ON_SEGMENT_MM
        or _distance_to_segment(first[0], second) <= _ON_SEGMENT_MM
        or _distance_to_segment(first[1], second) <= _ON_SEGMENT_MM
    ):
        return None
    denominator = (dx - cx) * (by - ay) - (dy - cy) * (bx - ax)
    if denominator == 0.0:
        return None
    t = ((dx - cx) * (cy - ay) - (dy - cy) * (cx - ax)) / denominator
    point = (ax + (bx - ax) * t, ay + (by - ay) * t)
    if (
        _distance_to_segment(point, first) > _ON_SEGMENT_MM
        or _distance_to_segment(point, second) > _ON_SEGMENT_MM
    ):
        return None
    if point in (first[0], first[1], second[0], second[1]):
        return None
    return point


def _distance_to_segment(point: Point, segment: tuple[Point, Point]) -> float:
    (ax, ay), (bx, by) = segment
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    if length == 0.0:
        return math.dist(point, (ax, ay))
    t = max(0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / length))
    return math.dist(point, (ax + t * dx, ay + t * dy))


def _box(edge: tuple[Point, Point]) -> tuple[float, float, float, float]:
    (ax, ay), (bx, by) = edge
    return (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))


def _boxes_meet(
    first: tuple[float, float, float, float], second: tuple[float, float, float, float]
) -> bool:
    return (
        first[0] <= second[2]
        and second[0] <= first[2]
        and first[1] <= second[3]
        and second[1] <= first[3]
    )


def _same(first: Point, second: Point) -> bool:
    return (
        abs(first[0] - second[0]) <= _SAME_POINT_MM
        and abs(first[1] - second[1]) <= _SAME_POINT_MM
    )


def _is_closed(piece: list[Point]) -> bool:
    """More than three points and the last is the first."""

    return len(piece) > 3 and _same(piece[-1], piece[0])


def _open_length(piece: list[Point]) -> float:
    return sum(math.dist(piece[i], piece[i + 1]) for i in range(len(piece) - 1))


def _closed_length(points: list[Point]) -> float:
    return _open_length(points) + math.dist(points[-1], points[0])


def _area(points: Sequence[Point]) -> float:
    if len(points) < 3:
        return 0.0
    total = 0.0
    for index, (x0, y0) in enumerate(points):
        x1, y1 = points[(index + 1) % len(points)]
        total += x0 * y1 - x1 * y0
    return total / 2.0


def _open_ring(points: list[Point]) -> list[Point]:
    """A closed piece without its repeated last point."""

    if len(points) > 1 and _same(points[-1], points[0]):
        return points[:-1]
    return points
