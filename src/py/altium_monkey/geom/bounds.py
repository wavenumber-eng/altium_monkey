"""Existing conservative enclosing bounds for canonical shared geometry.

Coordinates and returned bounds use nanometers in native Y-up space. These are
conservative enclosures, not containment, intersection or tessellation results.
"""

from __future__ import annotations
from collections.abc import Sequence
from dataclasses import dataclass
import math
from .affine_semantic_kernel import affine_transform_bounds
from .generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArc2D,
    GeomArea2D,
    GeomBounds2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPath2D,
    GeomPathSegment2D,
    GeomPathSegmentBezier,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomTrapezoid2D,
)

_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


def geometry_bounds(
    geometry: GeomArea2D | GeomRing2D | GeomPath2D | GeomArc2D,
    *,
    xform: GeomAffine2D | None = None,
) -> GeomBounds2D:
    """Return the existing conservative enclosure, without display-stroke margin.

    A supplied transform applies the existing affine local-AABB enclosure policy.
    Canonical product/source qualification remains the caller's responsibility.
    Analytic GeomArc2D supports only positive sweeps with x_rot=0; other valid
    arc contexts raise ValueError because this bounds operation is unsupported.
    """
    if isinstance(geometry, GeomArc2D):
        if geometry.sweep_angle <= 0 or geometry.x_rot != 0:
            raise ValueError(
                "geometry_bounds supports only positive-sweep, unrotated GeomArc2D"
            )
        local = _analytic_arc_bounds(geometry)
    elif isinstance(geometry, GeomRing2D):
        local = _ring_bounds(geometry)
    elif isinstance(geometry, GeomPath2D):
        local = _path_bounds(geometry)
    else:
        local = _area_bounds(geometry)
    bounds = local.to_geom()
    return bounds if xform is None else affine_transform_bounds(xform, bounds)


@dataclass(frozen=True)
class _Bounds:
    min_x: int
    min_y: int
    max_x: int
    max_y: int

    def union(self, other: _Bounds) -> _Bounds:
        return _Bounds(
            min(self.min_x, other.min_x),
            min(self.min_y, other.min_y),
            max(self.max_x, other.max_x),
            max(self.max_y, other.max_y),
        )

    def expanded(self, margin: int) -> _Bounds:
        return _Bounds(
            _checked_i64(self.min_x - margin),
            _checked_i64(self.min_y - margin),
            _checked_i64(self.max_x + margin),
            _checked_i64(self.max_y + margin),
        )

    def to_geom(self) -> GeomBounds2D:
        return GeomBounds2D(
            Coordinate2D(self.min_x, self.min_y),
            Coordinate2D(self.max_x, self.max_y),
        )


def _area_bounds(area: GeomArea2D, *, exact_arcs: bool = False) -> _Bounds:
    if isinstance(area, GeomAnnulus2D):
        return _radial_bounds(area.center, area.outer_radius)
    if isinstance(area, GeomDisk2D):
        return _radial_bounds(area.center, area.radius)
    if isinstance(
        area,
        GeomRectangle2D | GeomRoundedRectangle2D | GeomChamferedRectangle2D,
    ):
        return _centered_bounds(area.center, area.width, area.height)
    if isinstance(area, GeomCapsule2D):
        return _centered_bounds(area.center, area.length, area.width)
    if isinstance(area, GeomTrapezoid2D):
        return _centered_bounds(
            area.center,
            area.width + abs(area.delta_x),
            area.height + abs(area.delta_y),
        )
    if isinstance(area, GeomPlanarRegion):
        bounds = _ring_bounds(area.outer, exact_arcs=exact_arcs)
        for hole in area.holes:
            bounds = bounds.union(_ring_bounds(hole, exact_arcs=exact_arcs))
        return bounds
    raise TypeError(f"unsupported manufacturing area geometry: {type(area).__name__}")


def _ring_bounds(ring: GeomRing2D, *, exact_arcs: bool = False) -> _Bounds:
    return _path_points_bounds(
        ring.points, ring.segs, closed=True, exact_arcs=exact_arcs
    )


def _path_bounds(path: GeomPath2D, *, exact_arcs: bool = False) -> _Bounds:
    return _path_points_bounds(
        path.points, path.segs, closed=False, exact_arcs=exact_arcs
    )


def _path_points_bounds(
    points: Sequence[Coordinate2D | GeomPoint2D],
    segments: Sequence[GeomPathSegment2D],
    *,
    closed: bool,
    exact_arcs: bool = False,
) -> _Bounds:
    """Bound a path; arcs bound as whole circles unless ``exact_arcs``.

    Whole circles stay the default for IR2D. ``exact_arcs`` bounds each arc by
    its endpoints and the axis extremes it sweeps through, so a page frame does
    not grow by the far side of a notch or concave edge.
    """
    expected = len(points) if closed else len(points) - 1
    if not points or len(segments) != expected:
        raise ValueError("Geom path topology is inconsistent")
    bounds = _points_bounds(points)
    for index, segment in enumerate(segments):
        start = points[index]
        end = points[(index + 1) % len(points)]
        if isinstance(segment, GeomPathSegmentLine):
            continue
        if isinstance(segment, GeomPathSegmentBezier):
            bounds = bounds.union(_points_bounds(segment.control_points))
            continue
        if isinstance(segment, GeomPathSegmentCircularArc):
            arc = (
                _swept_arc_bounds(start, end, segment.center, segment.direction)
                if exact_arcs
                else _circular_arc_bounds(start, end, segment.center)
            )
            bounds = bounds.union(arc)
            continue
        if isinstance(segment, GeomPathSegmentCircularArcByRadius):
            bounds = bounds.union(_radius_arc_bounds(start, end, segment.radius))
            continue
        raise TypeError(
            "manufacturing IR2D projection does not support path segment "
            f"{type(segment).__name__}"
        )
    return bounds


def _circular_arc_bounds(
    start: Coordinate2D | GeomPoint2D,
    end: Coordinate2D | GeomPoint2D,
    center: Coordinate2D | GeomPoint2D,
) -> _Bounds:
    start_radius_squared = (start.x - center.x) ** 2 + (start.y - center.y) ** 2
    end_radius_squared = (end.x - center.x) ** 2 + (end.y - center.y) ** 2
    if min(start_radius_squared, end_radius_squared) <= 0:
        raise ValueError("circular arc radius must be positive")
    # Saved endpoints and centers have independent grid rounding.
    radius_squared = max(start_radius_squared, end_radius_squared)
    radius = math.isqrt(radius_squared)
    if radius * radius != radius_squared:
        radius += 1
    return _radial_bounds(center, radius)


def _swept_arc_bounds(
    start: Coordinate2D | GeomPoint2D,
    end: Coordinate2D | GeomPoint2D,
    center: Coordinate2D | GeomPoint2D,
    direction: str,
) -> _Bounds:
    circle = _circular_arc_bounds(start, end, center)
    start_angle = math.atan2(start.y - center.y, start.x - center.x)
    end_angle = math.atan2(end.y - center.y, end.x - center.x)
    turn = 1.0 if direction == "ccw" else -1.0
    sweep = (turn * (end_angle - start_angle)) % math.tau
    if (start.x, start.y) == (end.x, end.y):
        sweep = math.tau
    bounds = _points_bounds((start, end))
    # Axis extremes at 0, 90, 180 and 270 degrees, taken from the whole-circle
    # bounds so the same rounded-up radius applies.
    extremes = (
        (0.0, _Bounds(circle.max_x, center.y, circle.max_x, center.y)),
        (math.pi / 2, _Bounds(center.x, circle.max_y, center.x, circle.max_y)),
        (math.pi, _Bounds(circle.min_x, center.y, circle.min_x, center.y)),
        (3 * math.pi / 2, _Bounds(center.x, circle.min_y, center.x, circle.min_y)),
    )
    for angle, extreme in extremes:
        if (turn * (angle - start_angle)) % math.tau <= sweep + 1e-9:
            bounds = bounds.union(extreme)
    return bounds


def _radius_arc_bounds(
    start: Coordinate2D | GeomPoint2D,
    end: Coordinate2D | GeomPoint2D,
    radius: int,
) -> _Bounds:
    chord_squared = (end.x - start.x) ** 2 + (end.y - start.y) ** 2
    if chord_squared > (2 * radius) ** 2:
        raise ValueError(
            "endpoint/radius circular arc radius is shorter than half chord"
        )
    return _points_bounds((start, end)).expanded(_checked_i64(2 * radius))


def _points_bounds(points: Sequence[Coordinate2D | GeomPoint2D]) -> _Bounds:
    if not points:
        raise ValueError("Geom path must contain points")
    return _Bounds(
        min(point.x for point in points),
        min(point.y for point in points),
        max(point.x for point in points),
        max(point.y for point in points),
    )


def _centered_bounds(center: Coordinate2D, width: int, height: int) -> _Bounds:
    return _Bounds(
        _checked_i64((2 * center.x - width) // 2),
        _checked_i64((2 * center.y - height) // 2),
        _checked_i64(-(-(2 * center.x + width) // 2)),
        _checked_i64(-(-(2 * center.y + height) // 2)),
    )


def _radial_bounds(center: Coordinate2D | GeomPoint2D, radius: int) -> _Bounds:
    return _Bounds(
        _checked_i64(center.x - radius),
        _checked_i64(center.y - radius),
        _checked_i64(center.x + radius),
        _checked_i64(center.y + radius),
    )


def _bounds_from_geom(bounds: GeomBounds2D) -> _Bounds:
    return _Bounds(bounds.min.x, bounds.min.y, bounds.max.x, bounds.max.y)


def _checked_i64(value: int) -> int:
    if not _I64_MIN <= value <= _I64_MAX:
        raise ValueError("IR2D bounds exceed signed i64")
    return value


def _analytic_arc_bounds(arc: GeomArc2D) -> _Bounds:
    angles = [arc.start_angle, arc.start_angle + arc.sweep_angle]
    angles.extend(
        angle
        for angle in (0.0, 90.0, 180.0, 270.0)
        if (angle - arc.start_angle) % 360.0 <= arc.sweep_angle
    )
    points = [
        (
            arc.center.x + arc.rx * math.cos(math.radians(angle)),
            arc.center.y + arc.ry * math.sin(math.radians(angle)),
        )
        for angle in angles
    ]
    return _Bounds(
        math.floor(min(x for x, _ in points)),
        math.floor(min(y for _, y in points)),
        math.ceil(max(x for x, _ in points)),
        math.ceil(max(y for _, y in points)),
    )


__all__ = ("geometry_bounds",)
