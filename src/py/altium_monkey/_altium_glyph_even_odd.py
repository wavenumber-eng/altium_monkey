"""A PCB TrueType glyph filled as Altium fills it: by the even-odd rule.

Altium combines a TrueType Text's glyph polygons with GPC's union (the
General Polygon Clipper; the Texts6 record notes, "A Glyph's Fill"), and GPC
fills each operand by the even-odd rule over all its contours. So where two
contours of one glyph overlap, or a contour crosses itself, the area covered
twice is a hole. Containment parity gives the same fill when no two contours
cross; this module fills the glyphs whose contours do. Evidence: the
Mooretronics "H" (a warning triangle whose arrowhead contour overlaps the
bolt), whose overlap Altium's Gerber writes as a clear region and its
IPC-2581 as a loop of the bolt, and a capture whose every hole a GPC replay
gives.
"""

from __future__ import annotations

from collections.abc import Sequence

from shapely import STRtree, polygonize
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

Point = tuple[float, float]

# A piece of the fill with fewer than three corners this far apart (mm, the
# glyph's vertex merge distance) is a sliver where two edges cross, not ink.
_SAME_CORNER_MM = 0.001


def contours_cross(contours: Sequence[Sequence[Point]]) -> bool:
    """Whether any contour touches or crosses itself or another contour."""

    rings = [_ring(contour) for contour in contours if len(contour) >= 3]
    if any(not ring.is_simple for ring in rings):
        return True
    if len(rings) < 2:
        return False
    pairs = STRtree(rings).query(rings, predicate="intersects")
    return bool((pairs[0] != pairs[1]).any())


def even_odd_polygons(
    contours: Sequence[Sequence[Point]],
) -> list[tuple[list[Point], list[list[Point]]]]:
    """The glyph's even-odd fill as closed (outline, holes) rings, largest first."""

    closed = [list(_ring(contour).coords) for contour in contours if len(contour) >= 3]
    polygons = _polygons(unary_union(_odd_faces(closed)))
    polygons.sort(key=lambda polygon: -polygon.area)
    return [
        (
            list(polygon.exterior.coords),
            [list(interior.coords) for interior in polygon.interiors],
        )
        for polygon in polygons
    ]


def _odd_faces(rings: list[list[Point]]) -> list[Polygon]:
    """The faces of the rings' noded linework that an odd number of rings cover."""

    noded = unary_union([LineString(ring) for ring in rings])
    faces = polygonize(list(getattr(noded, "geoms", [noded])))
    return [
        face
        for face in getattr(faces, "geoms", [faces])
        if face.area > 0 and _covered_odd(face, rings)
    ]


def _polygons(geometry: object) -> list[Polygon]:
    """The fill's polygons, without slivers narrower than a vertex merge."""

    return [
        polygon
        for polygon in getattr(geometry, "geoms", [geometry])
        if isinstance(polygon, Polygon)
        and _corners(list(polygon.exterior.coords)[:-1]) >= 3
    ]


def _corners(points: list[Point]) -> int:
    """Points left once each within _SAME_CORNER_MM of the one kept before
    it (and of the first, closing the ring) is merged."""

    kept: list[Point] = []
    for x, y in points:
        if not kept or not _near(kept[-1], (x, y)):
            kept.append((x, y))
    if len(kept) > 1 and _near(kept[-1], kept[0]):
        kept.pop()
    return len(kept)


def _near(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) <= _SAME_CORNER_MM and abs(a[1] - b[1]) <= _SAME_CORNER_MM


def _ring(contour: Sequence[Point]) -> LineString:
    points = list(contour)
    if points[0] != points[-1]:
        points.append(points[0])
    return LineString(points)


def _covered_odd(face: Polygon, rings: list[list[Point]]) -> bool:
    """Whether an odd number of the rings wind around the face's inner point."""

    probe = face.representative_point()
    return sum(_crossings(probe.x, probe.y, ring) for ring in rings) % 2 == 1


def _crossings(x: float, y: float, ring: list[Point]) -> int:
    """Edges of ``ring`` a ray from (x, y) towards +x crosses (even-odd)."""

    count = 0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            count += 1
    return count
