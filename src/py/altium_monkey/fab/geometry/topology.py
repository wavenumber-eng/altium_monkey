"""Engine-neutral planar repair and containment proofs for PCB items."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import numpy as np
from shapely.affinity import affine_transform
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Point,
    Polygon,
    box,
)
from shapely.ops import unary_union
from shapely.validation import make_valid

from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomCapsule2D,
    GeomDisk2D,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
)

from .planar_offset import _flatten_ring


def repair_text_region(region: GeomPlanarRegion) -> tuple[GeomPlanarRegion, ...]:
    """Repair a line-only text region on the integer-nanometer grid."""

    polygon = _region_polygon(region)
    if polygon.is_valid:
        return (region,)
    # The outline's area less its holes', each made valid on its own: a hole
    # may touch or cross the outline, as a glyph clipped to an inverted
    # Text's rectangle does, where
    # repairing the whole polygon at once loses the hole.
    shell = make_valid(Polygon([(point.x, point.y) for point in region.outer.points]))
    holes = [
        make_valid(Polygon([(point.x, point.y) for point in hole.points]))
        for hole in region.holes
    ]
    repaired = shell.difference(unary_union(holes)) if holes else shell
    parts = _repaired_area_parts(repaired)
    regions = tuple(_polygon_region(part) for part in parts)
    if any(not _region_polygon(part).is_valid for part in regions):
        raise ValueError("Text outline repair is invalid on the nanometer grid.")
    return regions


def _repaired_area_parts(repaired: object) -> tuple[Polygon, ...]:
    """The areas of a repaired outline. A collection keeps its polygons and
    drops the lines and points the repair leaves where an outline only
    touches itself, which bound no area (an inverted text's glyph crossing
    its knockout rectangle)."""

    if isinstance(repaired, Polygon):
        parts: tuple[Polygon, ...] = (repaired,)
    elif isinstance(repaired, MultiPolygon):
        parts = tuple(repaired.geoms)
    elif isinstance(repaired, GeometryCollection):
        parts = tuple(
            polygon
            for member in repaired.geoms
            for polygon in (
                member.geoms
                if isinstance(member, MultiPolygon)
                else (member,)
                if isinstance(member, Polygon)
                else ()
            )
        )
    else:
        raise ValueError("Text outline repair is not an area polygon.")
    parts = tuple(sorted(parts, key=lambda part: (part.bounds, part.wkb)))
    if not parts or any(part.is_empty or part.area <= 0 for part in parts):
        raise ValueError("Text outline repair has no positive area.")
    return parts


def ring_is_simple(ring: GeomRing2D) -> bool:
    """Whether a line-and-arc ring bounds one positive area without crossing
    itself, flattened within 100 nm."""

    return line_polygon_is_valid(_flatten_ring(ring, 100.0))


def line_polygon_is_valid(points_nm: Sequence[tuple[float, float]]) -> bool:
    """Accept a positive-area, valid line polygon in board nanometers."""

    polygon = Polygon(points_nm)
    return polygon.is_valid and polygon.area > 0


def line_polygon_covers(
    outer_nm: Sequence[tuple[int, int]], inner_nm: Sequence[tuple[int, int]]
) -> bool:
    """Return true when two valid board-frame polygons include their boundary."""

    outer = Polygon(outer_nm)
    inner = Polygon(inner_nm)
    return (
        outer.is_valid
        and outer.area > 0
        and inner.is_valid
        and inner.area > 0
        and outer.covers(inner)
    )


def placed_region_covers_region(
    outer: GeomPlanarRegion,
    outer_placement: GeomAffine2D,
    inner: GeomPlanarRegion,
    inner_placement: GeomAffine2D,
    *,
    inner_margin_nm: float = 0,
) -> bool:
    """Prove placed hole-free contours cover, including a numeric margin."""

    outer_polygon = _placed_region_polygon(outer, outer_placement)
    inner_polygon = _placed_region_polygon(inner, inner_placement)
    if inner_margin_nm:
        inner_polygon = inner_polygon.buffer(inner_margin_nm)
    return outer_polygon.covers(inner_polygon)


def placed_rectangle_covers_hole(
    rectangle: GeomRectangle2D,
    rectangle_placement: GeomAffine2D,
    hole: GeomDisk2D | GeomRectangle2D | GeomCapsule2D,
    hole_placement: GeomAffine2D,
) -> bool:
    """Prove a placed analytic rectangle contains the physical hole."""

    center = rectangle.center
    boundary = box(
        center.x - rectangle.width / 2,
        center.y - rectangle.height / 2,
        center.x + rectangle.width / 2,
        center.y + rectangle.height / 2,
    )
    return _covers_hole(
        affine_transform(boundary, _affine(rectangle_placement)),
        hole,
        hole_placement,
    )


def placed_line_contour_covers_hole(
    points_nm: Sequence[tuple[int, int]],
    contour_placement: GeomAffine2D,
    hole: GeomDisk2D | GeomRectangle2D | GeomCapsule2D,
    hole_placement: GeomAffine2D,
) -> bool:
    """Prove a placed line contour contains the physical hole."""

    boundary = affine_transform(Polygon(points_nm), _affine(contour_placement))
    return boundary.is_valid and _covers_hole(boundary, hole, hole_placement)


def _covers_hole(
    boundary: Polygon,
    hole: GeomDisk2D | GeomRectangle2D | GeomCapsule2D,
    placement: GeomAffine2D,
) -> bool:
    transform = _affine(placement)
    if isinstance(hole, GeomDisk2D):
        center = affine_transform(Point(hole.center.x, hole.center.y), transform)
        return (
            boundary.covers(center)
            and boundary.boundary.distance(center) >= hole.radius
        )
    if isinstance(hole, GeomRectangle2D):
        center = hole.center
        rectangle = box(
            center.x - hole.width / 2,
            center.y - hole.height / 2,
            center.x + hole.width / 2,
            center.y + hole.height / 2,
        )
        return boundary.covers(affine_transform(rectangle, transform))
    body = (hole.length - hole.width) / 2
    if body < 0:
        return False
    centerline = LineString(
        ((hole.center.x - body, hole.center.y), (hole.center.x + body, hole.center.y))
    )
    placed = affine_transform(centerline, transform)
    return (
        boundary.covers(placed) and boundary.boundary.distance(placed) >= hole.width / 2
    )


def _placed_region_polygon(
    region: GeomPlanarRegion, placement: GeomAffine2D
) -> Polygon:
    if region.holes:
        raise ValueError("package pin contour must be hole-free")
    polygon = Polygon(_flatten_ring(region.outer, 1.0))
    if not polygon.is_valid or polygon.is_empty or polygon.area <= 0:
        raise ValueError("package pin contour is invalid")
    return affine_transform(polygon, _affine(placement))


def _region_polygon(region: GeomPlanarRegion) -> Polygon:
    return Polygon(
        [(point.x, point.y) for point in region.outer.points],
        [[(point.x, point.y) for point in hole.points] for hole in region.holes],
    )


def _polygon_region(polygon: Polygon) -> GeomPlanarRegion:
    return GeomPlanarRegion(
        outer=_line_ring(polygon.exterior.coords, clockwise=False),
        holes=[_line_ring(hole.coords, clockwise=True) for hole in polygon.interiors],
    )


# Geom coordinates are int64: a whole-nanometre value must lie in
# [-2**63, 2**63).
_INT64_BOUND = float(2**63)


class DegenerateGeometryError(ValueError):
    """Source geometry with no area to draw. Altium's output draws nothing
    for it, so a consumer skips the object instead of failing it."""


def _line_ring(
    coordinates: Iterable[tuple[float, ...]], *, clockwise: bool
) -> GeomRing2D:
    xs, ys = _quantized_ring_points(coordinates)
    following_x, following_y = xs[1:] + xs[:1], ys[1:] + ys[:1]
    area_twice = sum(
        x * y_next - x_next * y
        for x, y, x_next, y_next in zip(xs, ys, following_x, following_y, strict=True)
    )
    if area_twice == 0:
        raise DegenerateGeometryError("Realized polygon ring has zero area.")
    points = [GeomPoint2D(x, y) for x, y in zip(xs, ys, strict=True)]
    if (area_twice < 0) != clockwise:
        points.reverse()
    return GeomRing2D(points=points, segs=[GeomPathSegmentLine() for _ in points])


def _quantized_ring_points(
    coordinates: Iterable[tuple[float, ...]],
) -> tuple[list[int], list[int]]:
    """A ring's distinct points in whole nanometres, as two lists (x, y):
    each coordinate through millimetres, rounded half to even, a point
    equal to the one before it dropped, the closing point dropped."""

    values = np.asarray(coordinates, dtype=float)
    if values.size == 0:
        raise DegenerateGeometryError(
            "Realized polygon ring needs three distinct points."
        )
    values = values.reshape(len(values), -1)[:, :2]
    # Through millimetres before rounding, as the text path converts
    # Shapely's nanometres, so a half-grid value rounds as it does there.
    millimetres = values / 1_000_000
    finite = np.isfinite(millimetres).all(axis=1)
    nm = np.rint(millimetres * 1_000_000)
    fits = ((nm >= -_INT64_BOUND) & (nm < _INT64_BOUND)).all(axis=1)
    bad = ~(finite & fits)
    if bad.any():
        # The first bad coordinate decides the error, as one read in order.
        if not np.isfinite(millimetres[int(np.argmax(bad))]).all():
            raise ValueError("Text geometry coordinate must be finite.")
        raise ValueError("Text outline coordinate exceeds Geom int64.")
    whole = nm.astype(np.int64)
    if len(whole) > 1:
        moved = (whole[1:] != whole[:-1]).any(axis=1)
        whole = whole[np.concatenate(([True], moved))]
    xs, ys = whole[:, 0].tolist(), whole[:, 1].tolist()
    if len(xs) > 1 and xs[0] == xs[-1] and ys[0] == ys[-1]:
        xs.pop()
        ys.pop()
    if len(xs) < 3:
        raise DegenerateGeometryError(
            "Realized polygon ring needs three distinct points."
        )
    return xs, ys


def _affine(transform: GeomAffine2D) -> tuple[float, float, float, float, float, float]:
    return (
        transform.a,
        transform.c,
        transform.b,
        transform.d,
        transform.tx,
        transform.ty,
    )
