"""Closed-set areas as planar regions of lines and arcs for ODB++ contour output."""

from __future__ import annotations

from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegment2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
)

_Corner = tuple[float, float]


def area_region(geometry: object) -> GeomPlanarRegion | None:
    """Return the CCW outline of a parametric area in its own frame, or ``None``."""

    if isinstance(geometry, GeomDisk2D):
        centre = (float(geometry.center.x), float(geometry.center.y))
        return _rounded_ring([centre], float(geometry.radius))
    if isinstance(geometry, GeomRectangle2D):
        return _rounded_ring(
            _corners(geometry.center, geometry.width, geometry.height), 0.0
        )
    if isinstance(geometry, GeomCapsule2D):
        reach = max(0.0, (geometry.length - geometry.width) / 2)
        x, y = float(geometry.center.x), float(geometry.center.y)
        centres = [(x + reach, y), (x - reach, y)] if reach else [(x, y)]
        return _rounded_ring(centres, geometry.width / 2)
    if isinstance(geometry, GeomRoundedRectangle2D):
        radius = min(geometry.radius, geometry.width / 2, geometry.height / 2)
        inner = _corners(
            geometry.center, geometry.width - 2 * radius, geometry.height - 2 * radius
        )
        return _rounded_ring(inner, float(radius))
    if isinstance(geometry, GeomChamferedRectangle2D):
        return chamfered_rectangle_region(geometry)
    if isinstance(geometry, GeomPlanarRegion):
        return geometry
    return None


def _dedupe_ring_points(raw: list[tuple[int, int]]) -> list[GeomPoint2D]:
    deduped: list[tuple[int, int]] = []
    for pt in raw:
        if not deduped or deduped[-1] != pt:
            deduped.append(pt)
    if len(deduped) > 1 and deduped[0] == deduped[-1]:
        deduped.pop()
    return [GeomPoint2D(x, y) for x, y in deduped]


def chamfered_rectangle_region(area: GeomChamferedRectangle2D) -> GeomPlanarRegion:
    """Return a chamfered rectangle as a CCW line-only planar region."""

    cx, cy = area.center.x, area.center.y
    half_width, half_height = area.width // 2, area.height // 2
    c = area.chamfer
    cut = set(area.corners)
    right, left = cx + half_width, cx - half_width
    top, bottom = cy + half_height, cy - half_height
    lower_right = "lower_right" in cut
    raw: list[tuple[int, int]] = [
        (right, bottom + c) if lower_right else (right, bottom)
    ]
    for corner, ends, at in (
        ("upper_right", ((right, top - c), (right - c, top)), (right, top)),
        ("upper_left", ((left + c, top), (left, top - c)), (left, top)),
        ("lower_left", ((left, bottom + c), (left + c, bottom)), (left, bottom)),
    ):
        raw.extend(ends if corner in cut else (at,))
    if lower_right:
        raw.append((right - c, bottom))
    points = _dedupe_ring_points(raw)
    segs: list[GeomPathSegment2D] = [GeomPathSegmentLine() for _ in points]
    return GeomPlanarRegion(outer=GeomRing2D(points=points, segs=segs), holes=[])


def _corners(centre: Coordinate2D, width: float, height: float) -> list[_Corner]:
    x, y, w, h = float(centre.x), float(centre.y), width / 2, height / 2
    return [(x + w, y - h), (x + w, y + h), (x - w, y + h), (x - w, y - h)]


def _rounded_ring(centres: list[_Corner], radius: float) -> GeomPlanarRegion:
    """Return the CCW convex outline of disks of ``radius`` around ``centres``."""

    if radius <= 0:
        points = [_point(x, y) for x, y in centres]
        segs: list[GeomPathSegment2D] = [GeomPathSegmentLine() for _ in points]
        return GeomPlanarRegion(outer=GeomRing2D(points=points, segs=segs))
    if len(centres) == 1:
        x, y = centres[0]
        points = [_point(x + radius, y), _point(x - radius, y)]
        segs = [_arc(x, y), _arc(x, y)]
        return GeomPlanarRegion(outer=GeomRing2D(points=points, segs=segs))
    points, segs = [], []
    count = len(centres)
    for index, (x, y) in enumerate(centres):
        before = centres[index - 1]
        after = centres[(index + 1) % count]
        start = _offset(before, (x, y), radius)
        end = _offset((x, y), after, radius)
        points.extend(
            [_point(x + start[0], y + start[1]), _point(x + end[0], y + end[1])]
        )
        segs.extend([_arc(x, y), GeomPathSegmentLine()])
    return GeomPlanarRegion(outer=GeomRing2D(points=points, segs=segs))


def _offset(first: _Corner, second: _Corner, radius: float) -> _Corner:
    """Return the outward normal of edge ``first`` -> ``second``, scaled to ``radius``."""

    dx, dy = second[0] - first[0], second[1] - first[1]
    length = (dx * dx + dy * dy) ** 0.5 or 1.0
    return (dy / length * radius, -dx / length * radius)


def _arc(x: float, y: float) -> GeomPathSegmentCircularArc:
    return GeomPathSegmentCircularArc(
        center=_point(x, y), direction="ccw", major_arc=False
    )


def _point(x: float, y: float) -> GeomPoint2D:
    return GeomPoint2D(round(x), round(y))


__all__ = ["area_region", "chamfered_rectangle_region"]
