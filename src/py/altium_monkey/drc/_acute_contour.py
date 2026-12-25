"""2D unioned-copper contour helpers for ``AcuteAngleEvaluator``.

Mirrors ``src/rs/altium-monkey-fab/src/drc/acute_contour.rs`` with identical
``ArcResolution = 2,540 nm`` (`0.1 mil`) polygon generation, Chebyshev
`<= 1.0 mil` short-edge collapse, `1e-12` collinearity removal, and analytic
clustering/probing.
"""

from __future__ import annotations

import math

import shapely
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry

from altium_monkey.fab.view._text_glyph_union import _dsu_find as _uf_find

from ._arc_math import ArcSpec, DiskSpec, SegSpec, exact_arc_distance_nm
from ._scene import DrcCopperItem, DrcLayerScene

ACUTE_CHORD_NM = 2_540.0
ACUTE_PROBE_NM = 50_800.0
_MIN_VERTEX_CHEBYSHEV_NM = 25_400.0
_COLLINEAR_SIN_EPS = 1e-12
_CHORD_QUERY_PAD_NM = 1_500.0


def dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _chebyshev(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(abs(b[0] - a[0]), abs(b[1] - a[1]))


def unit_vec(
    a: tuple[float, float], b: tuple[float, float]
) -> tuple[float, float] | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return None
    return (dx / length, dy / length)


def angle_deg(u: tuple[float, float], v: tuple[float, float]) -> float:
    dot = max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))
    return math.degrees(math.acos(dot))


def _twice_area(ring: list[tuple[float, float]]) -> float:
    n = len(ring)
    total = 0.0
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return total


def _circle_ring_at(
    cx: float, cy: float, radius: float, chord_nm: float
) -> list[tuple[float, float]]:
    step = (
        2.0 * math.acos(1.0 - chord_nm / radius)
        if radius > chord_nm
        else math.tau / 8.0
    )
    count = min(max(math.ceil(math.tau / step), 8), 256)
    return [
        (
            cx + radius * math.cos(math.tau * i / count),
            cy + radius * math.sin(math.tau * i / count),
        )
        for i in range(count)
    ]


def _capsule_ring_at(
    seg: SegSpec, chord_nm: float
) -> list[tuple[float, float]]:
    r = seg.half_width
    if dist((seg.x0, seg.y0), (seg.x1, seg.y1)) <= 1.0:
        return _circle_ring_at(seg.x0, seg.y0, r, chord_nm)
    direction = math.atan2(seg.y1 - seg.y0, seg.x1 - seg.x0)
    step = 2.0 * math.acos(1.0 - chord_nm / r) if r > chord_nm else math.tau / 8.0
    half_n = min(max(math.ceil(math.pi / step), 4), 128)
    ring = [
        (
            seg.x1 + r * math.cos(direction - math.pi * 0.5 + math.pi * i / half_n),
            seg.y1 + r * math.sin(direction - math.pi * 0.5 + math.pi * i / half_n),
        )
        for i in range(half_n + 1)
    ]
    ring.extend(
        (
            seg.x0 + r * math.cos(direction + math.pi * 0.5 + math.pi * i / half_n),
            seg.y0 + r * math.sin(direction + math.pi * 0.5 + math.pi * i / half_n),
        )
        for i in range(half_n + 1)
    )
    return ring


def _arc_band_polygon(arc: ArcSpec, chord_nm: float) -> BaseGeometry:
    r_outer = arc.radius + arc.half_width
    r_inner = max(arc.radius - arc.half_width, 0.0)
    step_o = (
        2.0 * math.acos(1.0 - chord_nm / r_outer)
        if r_outer > chord_nm
        else math.tau / 8.0
    )
    if abs(arc.sweep) >= math.tau - 1e-6:
        outer = _circle_ring_at(arc.cx, arc.cy, r_outer, chord_nm)
        if r_inner > 1.0:
            inner = _circle_ring_at(arc.cx, arc.cy, r_inner, chord_nm)
            poly = Polygon(outer, [inner])
        else:
            poly = Polygon(outer)
        return poly if poly.is_valid else poly.buffer(0)
    n_arc = min(max(math.ceil(abs(arc.sweep) / step_o), 4), 256)
    end_ang = arc.start + arc.sweep
    ex, ey = arc.cx + arc.radius * math.cos(end_ang), arc.cy + arc.radius * math.sin(end_ang)
    sx, sy = arc.cx + arc.radius * math.cos(arc.start), arc.cy + arc.radius * math.sin(arc.start)
    if r_inner <= 1.0:
        pie = [(arc.cx, arc.cy)] + [
            (
                arc.cx + r_outer * math.cos(arc.start + arc.sweep * i / n_arc),
                arc.cy + r_outer * math.sin(arc.start + arc.sweep * i / n_arc),
            )
            for i in range(n_arc + 1)
        ]
        parts = [
            Polygon(pie),
            Polygon(_circle_ring_at(sx, sy, arc.half_width, chord_nm)),
            Polygon(_circle_ring_at(ex, ey, arc.half_width, chord_nm)),
        ]
        return shapely.unary_union([p if p.is_valid else p.buffer(0) for p in parts])
    step_cap = (
        2.0 * math.acos(1.0 - chord_nm / arc.half_width)
        if arc.half_width > chord_nm
        else math.tau / 8.0
    )
    n_cap = min(max(math.ceil(math.pi / step_cap), 4), 64)
    sign = 1.0 if arc.sweep >= 0.0 else -1.0
    pts: list[tuple[float, float]] = []
    for i in range(n_arc + 1):
        ang = arc.start + arc.sweep * i / n_arc
        pts.append((arc.cx + r_outer * math.cos(ang), arc.cy + r_outer * math.sin(ang)))
    for i in range(1, n_cap):
        ang = end_ang + sign * math.pi * i / n_cap
        pts.append((ex + arc.half_width * math.cos(ang), ey + arc.half_width * math.sin(ang)))
    for i in range(n_arc, -1, -1):
        ang = arc.start + arc.sweep * i / n_arc
        pts.append((arc.cx + r_inner * math.cos(ang), arc.cy + r_inner * math.sin(ang)))
    for i in range(1, n_cap):
        ang = arc.start + math.pi + sign * math.pi * i / n_cap
        pts.append((sx + arc.half_width * math.cos(ang), sy + arc.half_width * math.sin(ang)))
    poly = Polygon(pts)
    return poly if poly.is_valid else poly.buffer(0)


def item_to_union_geom(item: DrcCopperItem) -> BaseGeometry | None:
    if item.disk_spec is not None and item.disk_spec.radius > 1.0:
        ring = _circle_ring_at(
            item.disk_spec.cx, item.disk_spec.cy, item.disk_spec.radius, ACUTE_CHORD_NM
        )
        poly = Polygon(ring)
        return poly if poly.is_valid else poly.buffer(0)
    if item.seg_spec is not None and item.seg_spec.half_width > 1.0:
        ring = _capsule_ring_at(item.seg_spec, ACUTE_CHORD_NM)
        poly = Polygon(ring)
        return poly if poly.is_valid else poly.buffer(0)
    if item.arc_spec is not None and item.arc_spec.half_width > 1.0:
        return _arc_band_polygon(item.arc_spec, ACUTE_CHORD_NM)
    return item.geometry if not item.geometry.is_empty else None


def _items_touch_within(a: DrcCopperItem, b: DrcCopperItem, tol: float) -> bool:
    exact = exact_arc_distance_nm(
        a.arc_spec,
        a.seg_spec,
        a.disk_spec,
        a.geometry,
        b.arc_spec,
        b.seg_spec,
        b.disk_spec,
        b.geometry,
    )
    if exact is not None:
        return exact[0] <= tol
    return bool(shapely.dwithin(a.geometry, b.geometry, tol))


def cluster_touching(
    layer: DrcLayerScene, indices: list[int], tol: float
) -> list[list[int]]:
    if layer.copper_tree is None or len(indices) < 2:
        return []
    n = len(indices)
    parent = list(range(n))
    pos_by_ci = {ci: pos for pos, ci in enumerate(indices)}
    pad = tol + _CHORD_QUERY_PAD_NM
    for pos, ci in enumerate(indices):
        item = layer.copper[ci]
        x0, y0, x1, y1 = item.bounds
        qbox = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
        for j_raw in layer.copper_tree.query(qbox):
            j_ci = int(j_raw)
            other_pos = pos_by_ci.get(j_ci)
            if other_pos is None or other_pos <= pos:
                continue
            if _items_touch_within(item, layer.copper[j_ci], tol):
                ra = _uf_find(parent, pos)
                rb = _uf_find(parent, other_pos)
                if ra != rb:
                    parent[rb] = ra
    groups: dict[int, list[int]] = {}
    for pos, ci in enumerate(indices):
        groups.setdefault(_uf_find(parent, pos), []).append(ci)
    return [g for g in groups.values() if len(g) >= 2]


def _canonicalize_ccw_ring(
    coords: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    ring: list[tuple[float, float]] = []
    for pt in coords:
        if not ring or dist(ring[-1], pt) > 1e-6:
            ring.append(pt)
    while len(ring) >= 2 and dist(ring[0], ring[-1]) <= 1e-6:
        ring.pop()
    if len(ring) < 3:
        return []
    if _twice_area(ring) < 0.0:
        ring.reverse()
    start = min(range(len(ring)), key=lambda i: (ring[i][0], ring[i][1]))
    return ring[start:] + ring[:start]


def _is_collinear_vertex(
    prev: tuple[float, float], curr: tuple[float, float], nxt: tuple[float, float]
) -> bool:
    ux, uy = curr[0] - prev[0], curr[1] - prev[1]
    vx, vy = nxt[0] - curr[0], nxt[1] - curr[1]
    lu = math.hypot(ux, uy)
    lv = math.hypot(vx, vy)
    if lu <= 1e-9 or lv <= 1e-9:
        return True
    cross = abs(ux * vy - uy * vx)
    dot = ux * vx + uy * vy
    return dot > 0.0 and cross <= _COLLINEAR_SIN_EPS * lu * lv


def simplify_outer_ring(
    coords: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    ccw = _canonicalize_ccw_ring(coords)
    if len(ccw) < 3:
        return []
    ring: list[tuple[float, float]] = []
    for pt in ccw:
        if not ring or _chebyshev(ring[-1], pt) > _MIN_VERTEX_CHEBYSHEV_NM:
            ring.append(pt)
    while len(ring) >= 2 and _chebyshev(ring[0], ring[-1]) <= _MIN_VERTEX_CHEBYSHEV_NM:
        ring.pop()
    if len(ring) < 3:
        return []
    n = len(ring)
    return [
        ring[i]
        for i in range(n)
        if not _is_collinear_vertex(ring[(i - 1) % n], ring[i], ring[(i + 1) % n])
    ]


def outer_rings_of_union(merged: BaseGeometry) -> list[list[tuple[float, float]]]:
    polys: list[Polygon] = []
    if isinstance(merged, Polygon):
        polys.append(merged)
    elif isinstance(merged, MultiPolygon):
        polys.extend(merged.geoms)
    elif hasattr(merged, "geoms"):
        for g in getattr(merged, "geoms"):
            if isinstance(g, Polygon):
                polys.append(g)
            elif isinstance(g, MultiPolygon):
                polys.extend(g.geoms)
    out: list[list[tuple[float, float]]] = []
    for poly in polys:
        if not poly.is_empty:
            coords = [(float(x), float(y)) for x, y in poly.exterior.coords]
            ring = simplify_outer_ring(coords)
            if len(ring) >= 3:
                out.append(ring)
    return out


def _point_to_item_distance_nm(
    vertex: tuple[float, float], item: DrcCopperItem
) -> float:
    pt = Point(vertex[0], vertex[1])
    probe = DiskSpec(vertex[0], vertex[1], 0.0)
    exact = exact_arc_distance_nm(
        None,
        None,
        probe,
        pt,
        item.arc_spec,
        item.seg_spec,
        item.disk_spec,
        item.geometry,
    )
    if exact is not None:
        return exact[0]
    return float(pt.distance(item.geometry))


def touching_pair_at_vertex(
    vertex: tuple[float, float], cluster: list[int], layer: DrcLayerScene
) -> tuple[int, int] | None:
    touching: list[tuple[bool, float, str, int]] = []
    for ci in cluster:
        item = layer.copper[ci]
        d = _point_to_item_distance_nm(vertex, item)
        if d <= ACUTE_PROBE_NM:
            touching.append((item.polygon_owner_index is not None, d, item.id, ci))
    if len(touching) < 2:
        return None
    touching.sort(key=lambda t: (t[0], t[1], t[2]))
    first = touching[0][3]
    first_src = layer.copper[first].source
    second: int | None = None
    for _, _, _, ci in touching[1:]:
        if first_src is not None and first_src == layer.copper[ci].source:
            continue
        second = ci
        break
    if second is None:
        return None
    owner_a = layer.copper[first].polygon_owner_index
    owner_b = layer.copper[second].polygon_owner_index
    if owner_a is not None and owner_a == owner_b:
        return None
    return (first, second)
