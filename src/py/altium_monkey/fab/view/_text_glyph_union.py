"""Overlapping TrueType glyph union for the Fab view.

Altium draws a TrueType Text's glyphs as the union of their filled polygons,
keeping each glyph's even-odd fill (so counters remain holes unless covered by
a neighbor's ink). Non-overlapping glyphs are returned unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence

from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
from shapely.ops import unary_union

from altium_monkey.fab.geometry.topology import (
    DegenerateGeometryError,
    _line_ring,
    _region_polygon,
    repair_text_region,
)
from altium_monkey.geom.generated import GeomPlanarRegion

_BBox = tuple[int, int, int, int]


def union_overlapping_glyph_regions(
    tagged_regions: Sequence[tuple[int, GeomPlanarRegion]],
) -> list[tuple[int, GeomPlanarRegion]]:
    """Union overlapping glyph regions from different characters.

    Each entry is ``(char_index, region)`` where ``region`` is already a valid
    ``GeomPlanarRegion`` on the integer-nanometre grid. Returns
    ``(first_index, region)`` pairs ordered by the earliest participating input
    index; non-overlapping regions are returned verbatim.
    """

    if not _has_multiple_characters(tagged_regions):
        return [(index, region) for index, (_, region) in enumerate(tagged_regions)]
    components = _overlapping_components(tagged_regions)
    if components is None:
        return [(index, region) for index, (_, region) in enumerate(tagged_regions)]

    result: list[tuple[int, GeomPlanarRegion]] = []
    for group in components:
        first_index = group[0]
        if len(group) == 1:
            result.append((first_index, tagged_regions[first_index][1]))
            continue
        polygons = [_region_polygon(tagged_regions[idx][1]) for idx in group]
        for region in _union_polygons_to_regions(polygons):
            result.append((first_index, region))
    return result


def _has_multiple_characters(
    tagged_regions: Sequence[tuple[int, GeomPlanarRegion]],
) -> bool:
    if len(tagged_regions) < 2:
        return False
    first_char = tagged_regions[0][0]
    return any(char_index != first_char for char_index, _ in tagged_regions[1:])


def _region_bbox(region: GeomPlanarRegion) -> _BBox:
    xs = [point.x for point in region.outer.points]
    ys = [point.y for point in region.outer.points]
    return (min(xs), min(ys), max(xs), max(ys))


def _bboxes_overlap(a: _BBox, b: _BBox) -> bool:
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def _overlapping_components(
    tagged_regions: Sequence[tuple[int, GeomPlanarRegion]],
) -> list[list[int]] | None:
    count = len(tagged_regions)
    bboxes = [_region_bbox(region) for _, region in tagged_regions]
    candidates = _cross_char_bbox_pairs(tagged_regions, bboxes)
    if not candidates:
        return None
    polygons: dict[int, Polygon] = {}
    parent = list(range(count))
    any_intersect = False
    for i, j in candidates:
        poly_i = polygons.setdefault(i, _region_polygon(tagged_regions[i][1]))
        poly_j = polygons.setdefault(j, _region_polygon(tagged_regions[j][1]))
        if poly_i.intersects(poly_j):
            _dsu_union(parent, i, j)
            any_intersect = True
    if not any_intersect:
        return None
    return _collect_components(parent)


def _cross_char_bbox_pairs(
    tagged_regions: Sequence[tuple[int, GeomPlanarRegion]],
    bboxes: Sequence[_BBox],
) -> list[tuple[int, int]]:
    count = len(tagged_regions)
    pairs: list[tuple[int, int]] = []
    for i in range(count):
        char_i = tagged_regions[i][0]
        box_i = bboxes[i]
        for j in range(i + 1, count):
            if char_i != tagged_regions[j][0] and _bboxes_overlap(box_i, bboxes[j]):
                pairs.append((i, j))
    return pairs


def _dsu_find(parent: list[int], x: int) -> int:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def _dsu_union(parent: list[int], a: int, b: int) -> None:
    ra = _dsu_find(parent, a)
    rb = _dsu_find(parent, b)
    if ra == rb:
        return
    if ra < rb:
        parent[rb] = ra
    else:
        parent[ra] = rb


def _collect_components(parent: list[int]) -> list[list[int]]:
    groups: dict[int, list[int]] = {}
    for index in range(len(parent)):
        root = _dsu_find(parent, index)
        groups.setdefault(root, []).append(index)
    return sorted(groups.values(), key=lambda group: group[0])


def _union_polygons_to_regions(polygons: Sequence[Polygon]) -> list[GeomPlanarRegion]:
    merged = unary_union(polygons)
    parts = _extract_polygons(merged)
    parts.sort(key=lambda part: (part.bounds, part.wkb))
    regions: list[GeomPlanarRegion] = []
    for part in parts:
        region = _polygon_to_region(part)
        if region is None:
            continue
        regions.extend(repair_text_region(region))
    return regions


def _extract_polygons(geometry: object) -> list[Polygon]:
    if isinstance(geometry, Polygon):
        return [geometry] if not geometry.is_empty and geometry.area > 0 else []
    if isinstance(geometry, MultiPolygon):
        return [poly for poly in geometry.geoms if not poly.is_empty and poly.area > 0]
    if isinstance(geometry, GeometryCollection):
        found: list[Polygon] = []
        for member in geometry.geoms:
            found.extend(_extract_polygons(member))
        return found
    return []


def _polygon_to_region(polygon: Polygon) -> GeomPlanarRegion | None:
    try:
        outer = _line_ring(polygon.exterior.coords, clockwise=False)
    except DegenerateGeometryError:
        return None
    holes = []
    for interior in polygon.interiors:
        try:
            holes.append(_line_ring(interior.coords, clockwise=True))
        except DegenerateGeometryError:
            continue
    return GeomPlanarRegion(outer=outer, holes=holes)
