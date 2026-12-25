"""Board-cutout-aware 2D surface creepage DRC evaluator (``Creepage``).

Uses exact Euclidean distance as a sound lower bound and, whenever a board
cutout, unplated hole, or concave board outline notch blocks direct line of
sight, solves the exact shortest 2D geodesic path via a pruned visibility graph
(convex cutout/hole vertices + reflex outer-ring vertices) and Dijkstra search.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

import shapely
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.ops import nearest_points

from altium_monkey.altium_pcb_rule import AltiumCreepageRule
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab.odbpp.contour_clean import _orient2d as _orient
from altium_monkey.fab.view.rule_resolution import PcbRuleResolutionError

from ._acute_contour import _twice_area, dist as _dist
from ._arc_math import exact_arc_distance_nm
from ._fab_drill import _flush_initial_skipped, _parse_length_nm
from ._models import DrcEvalContext, DrcViolation
from ._scene import DrcCopperItem, DrcHoleItem, DrcLayerScene, DrcScene

_EPS_CROSS = 1e-6
_ON_EDGE_TOL_NM = 10.0
_DEDUP_STEP_NM = 100.0
_CREEPAGE_SIMPLIFY_NM = 1_270.0
_HOLE_CIRCLE_SEGS = 24
_HOLE_CAP_SEGS = 12
_CHORD_QUERY_PAD_NM = 1_000.0


@dataclass(frozen=True, slots=True)
class _CreepageRing:
    ring: tuple[tuple[float, float], ...]
    bounds: tuple[float, float, float, float]
    turn_verts: tuple[tuple[float, float], ...]


def _perp_dist_to_segment(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    vx, vy = b[0] - a[0], b[1] - a[1]
    len2 = vx * vx + vy * vy
    if len2 <= 1e-18:
        return _dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / len2))
    return _dist(p, (a[0] + t * vx, a[1] + t * vy))


def _rdp_open_chain(
    pts: list[tuple[float, float]], eps: float, out: list[tuple[float, float]]
) -> None:
    if len(pts) <= 2:
        out.extend(pts)
        return
    first, last = pts[0], pts[-1]
    best_idx = 0
    best_d = -1.0
    for idx in range(1, len(pts) - 1):
        d = _perp_dist_to_segment(pts[idx], first, last)
        if d > best_d:
            best_d = d
            best_idx = idx
    if best_d > eps:
        _rdp_open_chain(pts[: best_idx + 1], eps, out)
        out.pop()
        _rdp_open_chain(pts[best_idx:], eps, out)
    else:
        out.append(first)
        out.append(last)


def _simplify_closed_ring(
    raw: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    clean: list[tuple[float, float]] = []
    for p in raw:
        if not clean or _dist(clean[-1], p) > _DEDUP_STEP_NM:
            clean.append(p)
    while len(clean) >= 2 and _dist(clean[0], clean[-1]) <= _DEDUP_STEP_NM:
        clean.pop()
    if len(clean) < 3:
        return []
    if _twice_area(clean) < 0.0:
        clean.reverse()
    n = len(clean)
    idx_a = min(range(n), key=lambda i: (clean[i][0], clean[i][1]))
    idx_b = max(range(n), key=lambda i: _dist(clean[idx_a], clean[i]))
    if idx_a == idx_b:
        return clean
    chain1: list[tuple[float, float]] = []
    i = idx_a
    while True:
        chain1.append(clean[i])
        if i == idx_b:
            break
        i = (i + 1) % n
    chain2: list[tuple[float, float]] = []
    j = idx_b
    while True:
        chain2.append(clean[j])
        if j == idx_a:
            break
        j = (j + 1) % n
    out: list[tuple[float, float]] = []
    _rdp_open_chain(chain1, _CREEPAGE_SIMPLIFY_NM, out)
    out.pop()
    _rdp_open_chain(chain2, _CREEPAGE_SIMPLIFY_NM, out)
    out.pop()
    if len(out) >= 3 and _twice_area(out) < 0.0:
        out.reverse()
    return out


def _build_creepage_ring(
    raw: list[tuple[float, float]], is_outer: bool
) -> _CreepageRing | None:
    ring = _simplify_closed_ring(raw)
    if len(ring) < 3:
        return None
    n = len(ring)
    turn_verts: list[tuple[float, float]] = []
    for i in range(n):
        prev = ring[(i - 1) % n]
        curr = ring[i]
        nxt = ring[(i + 1) % n]
        cross = _orient(prev, curr, nxt)
        scale = max(_dist(prev, curr), 1.0) * max(_dist(curr, nxt), 1.0) * _EPS_CROSS
        if (cross < -scale) if is_outer else (cross > scale):
            turn_verts.append(curr)
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return _CreepageRing(
        ring=tuple(ring),
        bounds=(min(xs), min(ys), max(xs), max(ys)),
        turn_verts=tuple(turn_verts),
    )


def _is_outer_layer(layer: DrcLayerScene) -> bool:
    k = layer.key.lower()
    n = layer.name.lower()
    return k in {"top", "bottom", "copper.top", "copper.bottom"} or n in {
        "top layer",
        "bottom layer",
        "top",
        "bottom",
    }


def _net_key(net: str | None) -> str | None:
    if net is None:
        return None
    s = net.strip()
    return s.casefold() if s else None


def _coords_from_polygon(geom: object) -> list[tuple[float, float]] | None:
    poly: Polygon | None = None
    if isinstance(geom, Polygon):
        poly = geom
    elif isinstance(geom, MultiPolygon) and len(geom.geoms) > 0:
        poly = max(geom.geoms, key=lambda g: g.area)
    if poly is None or poly.is_empty:
        return None
    return [(float(x), float(y)) for x, y in poly.exterior.coords]


def _collect_board_rings(
    scene: DrcScene,
) -> tuple[_CreepageRing | None, list[_CreepageRing]]:
    outer: _CreepageRing | None = None
    cutouts: list[_CreepageRing] = []
    for edge in scene.board_edges:
        coords = _coords_from_polygon(edge.outer_polygon)
        if coords is None:
            continue
        if edge.is_outer:
            if outer is None:
                outer = _build_creepage_ring(coords, True)
        else:
            ring = _build_creepage_ring(coords, False)
            if ring is not None:
                cutouts.append(ring)
    return outer, cutouts


def _unplated_hole_ring(hole: DrcHoleItem) -> _CreepageRing | None:
    if hole.disk_spec is not None and hole.disk_spec.radius > _DEDUP_STEP_NM:
        cx, cy, r = hole.disk_spec.cx, hole.disk_spec.cy, hole.disk_spec.radius
        pts = [
            (
                cx + r * math.cos(math.tau * i / _HOLE_CIRCLE_SEGS),
                cy + r * math.sin(math.tau * i / _HOLE_CIRCLE_SEGS),
            )
            for i in range(_HOLE_CIRCLE_SEGS)
        ]
        return _build_creepage_ring(pts, False)
    if hole.seg_spec is not None and hole.seg_spec.half_width > _DEDUP_STEP_NM:
        s = hole.seg_spec
        r = s.half_width
        if _dist((s.x0, s.y0), (s.x1, s.y1)) <= _DEDUP_STEP_NM:
            pts = [
                (
                    s.x0 + r * math.cos(math.tau * i / _HOLE_CIRCLE_SEGS),
                    s.y0 + r * math.sin(math.tau * i / _HOLE_CIRCLE_SEGS),
                )
                for i in range(_HOLE_CIRCLE_SEGS)
            ]
            return _build_creepage_ring(pts, False)
        direction = math.atan2(s.y1 - s.y0, s.x1 - s.x0)
        pts = [
            (
                s.x1 + r * math.cos(direction - math.pi * 0.5 + math.pi * i / _HOLE_CAP_SEGS),
                s.y1 + r * math.sin(direction - math.pi * 0.5 + math.pi * i / _HOLE_CAP_SEGS),
            )
            for i in range(_HOLE_CAP_SEGS + 1)
        ]
        pts.extend(
            (
                s.x0 + r * math.cos(direction + math.pi * 0.5 + math.pi * i / _HOLE_CAP_SEGS),
                s.y0 + r * math.sin(direction + math.pi * 0.5 + math.pi * i / _HOLE_CAP_SEGS),
            )
            for i in range(_HOLE_CAP_SEGS + 1)
        )
        return _build_creepage_ring(pts, False)
    coords = _coords_from_polygon(hole.geometry)
    return _build_creepage_ring(coords, False) if coords is not None else None


def _collect_unplated_ml_pads(scene: DrcScene) -> frozenset[int]:
    ml = int(PcbLayer.MULTI_LAYER)
    return frozenset(
        idx
        for idx, pad in enumerate(scene.pcbdoc.pads)
        if int(getattr(pad, "layer", -1)) == ml
        and getattr(pad, "is_plated", True) is False
        and int(getattr(pad, "hole_size", 0) or 0) > 0
    )


def _collect_layer_unplated_holes(
    scene: DrcScene, layer: DrcLayerScene
) -> list[_CreepageRing]:
    out: list[_CreepageRing] = []
    for hi in layer.hole_indices:
        hole = scene.holes[hi]
        if not hole.plated:
            ring = _unplated_hole_ring(hole)
            if ring is not None:
                out.append(ring)
    return out


def _segments_properly_cross(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> bool:
    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    scale = max(_dist(a, b), 1.0) * max(_dist(c, d), 1.0) * _EPS_CROSS
    return (
        ((o1 > scale and o2 < -scale) or (o1 < -scale and o2 > scale))
        and ((o3 > scale and o4 < -scale) or (o3 < -scale and o4 > scale))
    )


def _point_on_ring_boundary(
    p: tuple[float, float], ring: tuple[tuple[float, float], ...]
) -> bool:
    n = len(ring)
    return any(
        _perp_dist_to_segment(p, ring[i], ring[(i + 1) % n]) <= _ON_EDGE_TOL_NM
        for i in range(n)
    )


def _point_strictly_in_ring(
    p: tuple[float, float], ring: tuple[tuple[float, float], ...]
) -> bool:
    n = len(ring)
    if n < 3 or _point_on_ring_boundary(p, ring):
        return False
    inside = False
    j = n - 1
    px, py = p
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > py) != (yj > py) and px < (xj - xi) * (py - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _aabb_intersects(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def _segment_split_params(
    a: tuple[float, float],
    b: tuple[float, float],
    ring: tuple[tuple[float, float], ...],
) -> list[float]:
    vx, vy = b[0] - a[0], b[1] - a[1]
    len2 = vx * vx + vy * vy
    ts = [0.0, 1.0]
    if len2 <= 1e-18:
        return ts
    for v in ring:
        if _perp_dist_to_segment(v, a, b) <= _ON_EDGE_TOL_NM:
            t = ((v[0] - a[0]) * vx + (v[1] - a[1]) * vy) / len2
            if 1e-6 < t < 1.0 - 1e-6:
                ts.append(t)
    ts.sort()
    return ts


def _segment_crosses_ring_edges(
    a: tuple[float, float],
    b: tuple[float, float],
    ring: tuple[tuple[float, float], ...],
) -> bool:
    seg_box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    n = len(ring)
    for i in range(n):
        c, d = ring[i], ring[(i + 1) % n]
        ebox = (min(c[0], d[0]), min(c[1], d[1]), max(c[0], d[0]), max(c[1], d[1]))
        if _aabb_intersects(seg_box, ebox) and _segments_properly_cross(a, b, c, d):
            return True
    return False


def _segment_blocked_by_cutout(
    a: tuple[float, float], b: tuple[float, float], cut: _CreepageRing
) -> bool:
    seg_box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    if not _aabb_intersects(seg_box, cut.bounds):
        return False
    if _segment_crosses_ring_edges(a, b, cut.ring):
        return True
    vx, vy = b[0] - a[0], b[1] - a[1]
    if vx * vx + vy * vy <= 1e-18:
        return _point_strictly_in_ring(a, cut.ring)
    ts = _segment_split_params(a, b, cut.ring)
    for i in range(len(ts) - 1):
        if ts[i + 1] - ts[i] <= 1e-7:
            continue
        tm = 0.5 * (ts[i] + ts[i + 1])
        if _point_strictly_in_ring((a[0] + tm * vx, a[1] + tm * vy), cut.ring):
            return True
    return False


def _segment_exits_outer_ring(
    a: tuple[float, float], b: tuple[float, float], outer: _CreepageRing
) -> bool:
    if _segment_crosses_ring_edges(a, b, outer.ring):
        return True
    vx, vy = b[0] - a[0], b[1] - a[1]
    if vx * vx + vy * vy <= 1e-18:
        return not _point_on_ring_boundary(a, outer.ring) and not _point_strictly_in_ring(
            a, outer.ring
        )
    ts = _segment_split_params(a, b, outer.ring)
    for i in range(len(ts) - 1):
        if ts[i + 1] - ts[i] <= 1e-7:
            continue
        tm = 0.5 * (ts[i] + ts[i + 1])
        mid = (a[0] + tm * vx, a[1] + tm * vy)
        if not _point_on_ring_boundary(mid, outer.ring) and not _point_strictly_in_ring(
            mid, outer.ring
        ):
            return True
    return False


def _segment_is_clear(
    a: tuple[float, float],
    b: tuple[float, float],
    outer: _CreepageRing | None,
    cutouts: list[_CreepageRing],
) -> bool:
    if outer is not None and _segment_exits_outer_ring(a, b, outer):
        return False
    return not any(_segment_blocked_by_cutout(a, b, c) for c in cutouts)


def _closest_point_on_item(
    pt: tuple[float, float], item: DrcCopperItem, limit_nm: float
) -> tuple[float, float] | None:
    p = Point(pt[0], pt[1])
    if float(p.distance(item.geometry)) > limit_nm:
        return None
    _, qb = nearest_points(p, item.geometry)
    return (float(qb.x), float(qb.y))


def _point_dedup_key(p: tuple[float, float]) -> tuple[int, int]:
    return (round(p[0] / 100.0), round(p[1] / 100.0))


def _push_closest_projections(
    anchor: tuple[float, float],
    item: DrcCopperItem,
    turn_verts: list[tuple[float, float]],
    limit_nm: float,
    nodes: list[tuple[float, float]],
) -> None:
    seen = {_point_dedup_key(anchor)}
    nodes.append(anchor)
    for v in turn_verts:
        pt = _closest_point_on_item(v, item, limit_nm)
        if pt is not None:
            key = _point_dedup_key(pt)
            if key not in seen:
                seen.add(key)
                nodes.append(pt)


def _surface_creepage_nm(
    a: DrcCopperItem,
    b: DrcCopperItem,
    pa: tuple[float, float],
    pb: tuple[float, float],
    euc_nm: float,
    limit_nm: float,
    outer_ring: _CreepageRing | None,
    cutouts: list[_CreepageRing],
) -> float:
    search_box = (
        min(a.bounds[0], b.bounds[0]) - limit_nm,
        min(a.bounds[1], b.bounds[1]) - limit_nm,
        max(a.bounds[2], b.bounds[2]) + limit_nm,
        max(a.bounds[3], b.bounds[3]) + limit_nm,
    )
    local = [c for c in cutouts if _aabb_intersects(c.bounds, search_box)]
    if _segment_is_clear(pa, pb, outer_ring, local):
        return euc_nm
    max_span = (
        limit_nm
        + (a.bounds[2] - a.bounds[0])
        + (a.bounds[3] - a.bounds[1])
        + (b.bounds[2] - b.bounds[0])
        + (b.bounds[3] - b.bounds[1])
    )
    turn_verts = [
        v
        for cut in local
        for v in cut.turn_verts
        if _dist(pa, v) + _dist(v, pb) < max_span
    ]
    if outer_ring is not None:
        turn_verts.extend(
            v for v in outer_ring.turn_verts if _dist(pa, v) + _dist(v, pb) < max_span
        )
    nodes: list[tuple[float, float]] = []
    _push_closest_projections(pa, a, turn_verts, limit_nm, nodes)
    sink_start = len(nodes)
    _push_closest_projections(pb, b, turn_verts, limit_nm, nodes)
    cut_start = len(nodes)
    nodes.extend(turn_verts)

    n = len(nodes)
    best = [math.inf] * n
    heap: list[tuple[float, int]] = []
    for i in range(sink_start):
        best[i] = 0.0
        heapq.heappush(heap, (0.0, i))
    while heap:
        cost, node = heapq.heappop(heap)
        if cost >= limit_nm or cost > best[node]:
            continue
        if sink_start <= node < cut_start:
            return cost
        for nxt in range(sink_start, n):
            if nxt == node:
                continue
            nxt_cost = cost + _dist(nodes[node], nodes[nxt])
            if nxt_cost >= limit_nm or nxt_cost >= best[nxt]:
                continue
            if _segment_is_clear(nodes[node], nodes[nxt], outer_ring, local):
                best[nxt] = nxt_cost
                heapq.heappush(heap, (nxt_cost, nxt))
    return limit_nm


def _item_pair_distance_nm(
    a: DrcCopperItem, b: DrcCopperItem
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    exact = exact_arc_distance_nm(
        a.arc_spec, a.seg_spec, a.disk_spec, a.geometry,
        b.arc_spec, b.seg_spec, b.disk_spec, b.geometry,
    )
    if exact is not None:
        return exact
    dist = float(a.geometry.distance(b.geometry))
    pa, pb = nearest_points(a.geometry, b.geometry)
    return dist, (float(pa.x), float(pa.y)), (float(pb.x), float(pb.y))


def _creepage_distance_nm(rule: AltiumCreepageRule) -> float:
    return _parse_length_nm(rule.check_distance.strip() or rule.distance, 10.0)


def _check_creepage_pair(
    scene: DrcScene,
    layer: DrcLayerScene,
    a: DrcCopperItem,
    b: DrcCopperItem,
    net_pair: tuple[str, str],
    rules: object,
    internal: bool,
    outer_ring: _CreepageRing | None,
    cutouts: list[_CreepageRing],
    best_by_net_pair: dict[tuple[str, str, str], float],
    ctx: DrcEvalContext,
) -> bool:
    from altium_monkey.fab.view.rule_resolution import PreparedBinaryRuleSet

    assert isinstance(rules, PreparedBinaryRuleSet)
    nets = scene.net_relationship(a.net, b.net)
    if nets == "same_net":
        return True
    skipped: list[PcbRuleResolutionError] = []
    rule = rules.select(a.rule_query, b.rule_query, nets, "same_layer", skipped)
    if skipped:
        ctx.record_passed_over([e.detail for e in skipped])
    if not isinstance(rule, AltiumCreepageRule):
        return True
    if internal and rule.ignore_internal_layers is not False:
        return True
    if rule.apply_to_polygon_pour is False and (
        a.polygon_owner_index is not None or b.polygon_owner_index is not None
    ):
        return True
    req_nm = _creepage_distance_nm(rule)
    tol = ctx.options.tolerance_nm
    if req_nm <= 0.0:
        return True
    pair_key = (rule.name, net_pair[0], net_pair[1])
    prev_best = best_by_net_pair.get(pair_key)
    search_limit = req_nm if prev_best is None else min(req_nm, prev_best + tol)
    euc_nm, pa, pb = _item_pair_distance_nm(a, b)
    if euc_nm > search_limit or euc_nm + tol >= req_nm:
        return True
    creep_nm = _surface_creepage_nm(
        a, b, pa, pb, euc_nm, search_limit, outer_ring, cutouts
    )
    if creep_nm >= search_limit or creep_nm + tol >= req_nm:
        return True
    if prev_best is None or creep_nm < prev_best:
        best_by_net_pair[pair_key] = creep_nm
    mid = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
    msg = (
        f"Creepage constraint ({creep_nm / 1e6:.3f} mm < {req_nm / 1e6:.3f} mm) "
        f"between {a.id} and {b.id} ({layer.name})"
    )
    return ctx.push_violation(
        DrcViolation(
            rule_kind="Creepage",
            rule_name=rule.name,
            severity="error",
            message=msg,
            layer=layer.name,
            measured_nm=creep_nm,
            required_nm=req_nm,
            location_nm=mid,
            witness_a_nm=pa,
            witness_b_nm=pb,
            primary=a.to_object_ref(),
            secondary=b.to_object_ref(),
        )
    )


def _copper_eligible_for_creepage(
    item: DrcCopperItem, any_poly: bool, unplated_ml: frozenset[int]
) -> str | None:
    if item.is_keepout or item.land_eclipsed_by_hole:
        return None
    if not any_poly and item.polygon_owner_index is not None:
        return None
    if (
        item.source is not None
        and item.source[0] == "pad"
        and item.source[1] in unplated_ml
    ):
        return None
    return _net_key(item.net)


def _eval_creepage_layer(
    scene: DrcScene,
    layer: DrcLayerScene,
    rules: object,
    internal: bool,
    any_poly: bool,
    query_pad: float,
    unplated_ml: frozenset[int],
    outer_ring: _CreepageRing | None,
    cutouts: list[_CreepageRing],
    ctx: DrcEvalContext,
) -> bool:
    if layer.copper_tree is None:
        return True
    best_by_net_pair: dict[tuple[str, str, str], float] = {}
    for i, a in enumerate(layer.copper):
        net_a = _copper_eligible_for_creepage(a, any_poly, unplated_ml)
        if net_a is None:
            continue
        x0, y0, x1, y1 = a.bounds
        qbox = shapely.box(
            x0 - query_pad, y0 - query_pad, x1 + query_pad, y1 + query_pad
        )
        for j in sorted(int(j_raw) for j_raw in layer.copper_tree.query(qbox)):
            if j <= i:
                continue
            b = layer.copper[j]
            net_b = _copper_eligible_for_creepage(b, any_poly, unplated_ml)
            if net_b is None or net_b == net_a:
                continue
            if a.source is not None and a.source == b.source:
                continue
            net_pair = (net_a, net_b) if net_a <= net_b else (net_b, net_a)
            if not _check_creepage_pair(
                scene,
                layer,
                a,
                b,
                net_pair,
                rules,
                internal,
                outer_ring,
                cutouts,
                best_by_net_pair,
                ctx,
            ):
                return False
    return True


class CreepageEvaluator:
    """Built-in evaluator for Altium ``Creepage`` board-surface distance rules."""

    kind: str = "Creepage"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        rules = scene.prepared_binary_rules("Creepage")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        max_dist_nm = 0.0
        any_internal = False
        any_poly = False
        for r in rules.rules:
            if not isinstance(r, AltiumCreepageRule):
                continue
            max_dist_nm = max(max_dist_nm, _creepage_distance_nm(r))
            if r.ignore_internal_layers is False:
                any_internal = True
            if r.apply_to_polygon_pour is not False:
                any_poly = True
        if max_dist_nm <= 0.0:
            return
        outer_ring, board_cutouts = _collect_board_rings(scene)
        unplated_ml = _collect_unplated_ml_pads(scene)
        query_pad = max_dist_nm + ctx.options.tolerance_nm + _CHORD_QUERY_PAD_NM
        for layer in scene.layers:
            if layer.is_plane or ctx.truncated:
                continue
            internal = not _is_outer_layer(layer)
            if internal and not any_internal:
                continue
            layer_cutouts = [
                *board_cutouts,
                *_collect_layer_unplated_holes(scene, layer),
            ]
            if not _eval_creepage_layer(
                scene,
                layer,
                rules,
                internal,
                any_poly,
                query_pad,
                unplated_ml,
                outer_ring,
                layer_cutouts,
                ctx,
            ):
                return
