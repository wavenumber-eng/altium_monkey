"""3D physical copper connectivity graph and UnRoutedNet DRC evaluator.

Builds a per-net 3D union-find over physical copper primitives across signal
layers and positive internal plane regions:
  * Same-layer 2D union: any two same-net copper items on the same layer whose
    physical distance is <= tolerance_nm (default 100 nm) are unioned, using
    exact analytic disk/segment/arc distance where available.
  * Cross-layer Z-axis union: every plated drill hole (through-hole pad,
    through/blind/buried via) bridges same-net copper items touching the hole
    across all layers in its physical drill span, honoring internal-plane
    antipad exclusions (e.g. PlaneConnect=NoConnect or split-straddling holes).
  * Unplated multi-layer pads (including zero-hole multi-layer pads) do not
    bridge layers vertically; if a pad's own lands belong to >= 2 disconnected
    islands, an ``Unplated Pad`` break is reported and its lands are collapsed
    so the inter-island MST reports only external routing opens.
  * Isolated islands consisting exclusively of polygon-pour or internal-plane
    copper (dead copper) do not emit UnRoutedNet breaks.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import shapely

from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold

from ._arc_math import SegSpec, exact_arc_distance_nm
from ._bad_connections import (
    _bounds_center,
    _point_to_seg_dist,
    is_bad_connection_pair,
    is_bad_hole_connection,
    is_bad_shelved_region_hole_touch,
    is_bad_shelved_region_touch,
    resolve_bad_conn_groups,
)
from ._models import DrcEvalContext, DrcViolation

if TYPE_CHECKING:
    from ._scene import DrcCopperItem, DrcHoleItem, DrcLayerScene, DrcScene

_TOUCH_TOLERANCE_NM = 100.0
_TIE_EPS_SQ = 1e-6

_NetGroupKey = tuple[str, int | str]
_GraphNode = tuple[str, int, int]
_AnchorKey = tuple[str, str, int, int, int]
_AnchorEntry = tuple[float, float, _GraphNode, _AnchorKey]


class _UnionFind:
    __slots__ = ("_parent", "_rank")

    def __init__(self, count: int) -> None:
        self._parent = list(range(count))
        self._rank = [0] * count

    def find(self, x: int) -> int:
        parent = self._parent
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            nxt = parent[x]
            parent[x] = root
            x = nxt
        return root

    def union(self, a: int, b: int) -> bool:
        ra = self.find(a)
        rb = self.find(b)
        if ra == rb:
            return False
        rank = self._rank
        if rank[ra] < rank[rb]:
            ra, rb = rb, ra
        self._parent[rb] = ra
        if rank[ra] == rank[rb]:
            rank[ra] += 1
        return True


def _seg_to_seg_dist(a: SegSpec, b: SegSpec) -> float:
    ax = a.x1 - a.x0
    ay = a.y1 - a.y0
    bx = b.x1 - b.x0
    by = b.y1 - b.y0
    cross = ax * by - ay * bx
    if abs(cross) > 1e-12:
        dx = b.x0 - a.x0
        dy = b.y0 - a.y0
        t = (dx * by - dy * bx) / cross
        u = (dx * ay - dy * ax) / cross
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            return 0.0
    return min(
        _point_to_seg_dist(a.x0, a.y0, b),
        _point_to_seg_dist(a.x1, a.y1, b),
        _point_to_seg_dist(b.x0, b.y0, a),
        _point_to_seg_dist(b.x1, b.y1, a),
    )


def _analytic_distance_nm(a: DrcCopperItem, b: DrcCopperItem) -> float | None:
    if a.arc_spec is not None or b.arc_spec is not None:
        res = exact_arc_distance_nm(
            a.arc_spec,
            a.seg_spec,
            a.disk_spec,
            a.geometry,
            b.arc_spec,
            b.seg_spec,
            b.disk_spec,
            b.geometry,
        )
        return res[0] if res is not None else None
    if a.disk_spec is not None and b.disk_spec is not None:
        d = math.hypot(a.disk_spec.cx - b.disk_spec.cx, a.disk_spec.cy - b.disk_spec.cy)
        return max(0.0, d - a.disk_spec.radius - b.disk_spec.radius)
    if a.disk_spec is not None and b.seg_spec is not None:
        d = _point_to_seg_dist(a.disk_spec.cx, a.disk_spec.cy, b.seg_spec)
        return max(0.0, d - a.disk_spec.radius - b.seg_spec.half_width)
    if a.seg_spec is not None and b.disk_spec is not None:
        d = _point_to_seg_dist(b.disk_spec.cx, b.disk_spec.cy, a.seg_spec)
        return max(0.0, d - b.disk_spec.radius - a.seg_spec.half_width)
    if a.seg_spec is not None and b.seg_spec is not None:
        return max(
            0.0,
            _seg_to_seg_dist(a.seg_spec, b.seg_spec)
            - a.seg_spec.half_width
            - b.seg_spec.half_width,
        )
    return None


def _items_touch(a: DrcCopperItem, b: DrcCopperItem, tol_nm: float) -> bool:
    ax0, ay0, ax1, ay1 = a.bounds
    bx0, by0, bx1, by1 = b.bounds
    if (
        ax1 + tol_nm < bx0
        or bx1 + tol_nm < ax0
        or ay1 + tol_nm < by0
        or by1 + tol_nm < ay0
    ):
        return False
    analytic = _analytic_distance_nm(a, b)
    if analytic is not None:
        return analytic <= tol_nm
    return bool(shapely.dwithin(a.geometry, b.geometry, tol_nm))


def _hole_touches_item(hole: DrcHoleItem, item: DrcCopperItem, tol_nm: float) -> bool:
    hx0, hy0, hx1, hy1 = hole.bounds
    ix0, iy0, ix1, iy1 = item.bounds
    if (
        hx1 + tol_nm < ix0
        or ix1 + tol_nm < hx0
        or hy1 + tol_nm < iy0
        or iy1 + tol_nm < hy0
    ):
        return False
    if item.arc_spec is not None:
        res = exact_arc_distance_nm(
            None,
            hole.seg_spec,
            hole.disk_spec,
            hole.geometry,
            item.arc_spec,
            item.seg_spec,
            item.disk_spec,
            item.geometry,
        )
        if res is not None:
            return res[0] <= tol_nm
    if hole.disk_spec is not None and item.disk_spec is not None:
        d = math.hypot(
            hole.disk_spec.cx - item.disk_spec.cx, hole.disk_spec.cy - item.disk_spec.cy
        )
        return max(0.0, d - hole.disk_spec.radius - item.disk_spec.radius) <= tol_nm
    if hole.disk_spec is not None and item.seg_spec is not None:
        d = _point_to_seg_dist(hole.disk_spec.cx, hole.disk_spec.cy, item.seg_spec)
        return max(0.0, d - hole.disk_spec.radius - item.seg_spec.half_width) <= tol_nm
    return bool(shapely.dwithin(hole.geometry, item.geometry, tol_nm))


def _item_canonical_key(layer_key: str, item: DrcCopperItem) -> _AnchorKey:
    cx, cy = _bounds_center(item.bounds)
    src_kind = item.source[0] if item.source is not None else "unknown"
    src_idx = item.source[1] if item.source is not None else -1
    return (layer_key, src_kind, src_idx, round(cx), round(cy))


def _build_unique_net_ids(scene: DrcScene) -> dict[str, int | None]:
    unique: dict[str, int | None] = {}
    for idx, net in enumerate(scene.pcbdoc.nets):
        name = str(getattr(net, "name", "") or "").strip()
        if not name:
            continue
        folded = _ascii_fold(name)
        if folded in unique:
            unique[folded] = None
        else:
            unique[folded] = idx
    return unique


def _net_group_key(
    net_index: int | None,
    net_name: str | None,
    unique_ids: dict[str, int | None],
) -> _NetGroupKey | None:
    if not net_name:
        return None
    if net_index is not None:
        return ("id", net_index)
    folded = _ascii_fold(net_name)
    resolved = unique_ids.get(folded)
    if resolved is not None:
        return ("id", resolved)
    return ("name", folded)


def _node_canonical_key(scene: DrcScene, node: _GraphNode) -> _AnchorKey:
    kind, a, b = node
    if kind == "hole":
        hole = scene.holes[a]
        cx, cy = _bounds_center(hole.bounds)
        src_kind = hole.source[0] if hole.source is not None else "unknown"
        src_idx = hole.source[1] if hole.source is not None else -1
        return ("MULTILAYER", src_kind, src_idx, round(cx), round(cy))
    layer = scene.layers[a]
    item = layer.copper[b]
    return _item_canonical_key(layer.key, item)


def _node_center(scene: DrcScene, node: _GraphNode) -> tuple[float, float]:
    if node[0] == "hole":
        return _bounds_center(scene.holes[node[1]].bounds)
    return _bounds_center(scene.layers[node[1]].copper[node[2]].bounds)


def _is_preferred_anchor(scene: DrcScene, node: _GraphNode) -> bool:
    if node[0] == "hole":
        return True
    return scene.layers[node[1]].copper[node[2]].clearance_obj in (
        "SMDPad",
        "THPad",
        "Via",
    )


@dataclass(frozen=True, slots=True)
class NetConnectivityBreak:
    """One minimum-spanning-tree break between two disconnected copper islands."""

    net: str
    primary_layer_idx: int
    primary_item_idx: int
    secondary_layer_idx: int
    secondary_item_idx: int
    distance_nm: float
    midpoint_nm: tuple[float, float]
    primary_hole_idx: int | None = None
    secondary_hole_idx: int | None = None


@dataclass(frozen=True, slots=True)
class NetConnectivitySummary:
    """3D connectivity analysis summary for a single named net."""

    net: str
    island_count: int
    unplated_pad_breaks: tuple[tuple[int, int], ...]
    mst_breaks: tuple[NetConnectivityBreak, ...]


def _union_layer_copper(
    scene: DrcScene,
    layer: DrcLayerScene,
    base_node: int,
    node_groups: list[_NetGroupKey | None],
    uf: _UnionFind,
    bad_conn_groups: frozenset[_NetGroupKey],
    tol_nm: float,
) -> None:
    if layer.copper_tree is None or len(layer.copper) < 2:
        return
    copper = layer.copper
    by_group: dict[_NetGroupKey, list[int]] = {}
    for idx in range(len(copper)):
        gk = node_groups[base_node + idx]
        if gk is not None:
            by_group.setdefault(gk, []).append(idx)
    dist = tol_nm + 1500.0
    for gkey, indices in by_group.items():
        if len(indices) < 2:
            continue
        check_bad = not layer.is_plane and gkey in bad_conn_groups
        geoms = [copper[idx].geometry for idx in indices]
        tree = shapely.STRtree(geoms)
        pairs = tree.query(geoms, predicate="dwithin", distance=dist)
        for col in range(pairs.shape[1]):
            li = int(pairs[0, col])
            lj = int(pairs[1, col])
            if lj <= li:
                continue
            i = indices[li]
            j = indices[lj]
            if uf.find(base_node + i) == uf.find(base_node + j):
                continue
            if _items_touch(copper[i], copper[j], tol_nm) and (
                not check_bad or not is_bad_connection_pair(scene, copper[i], copper[j])
            ):
                uf.union(base_node + i, base_node + j)


def _union_plated_holes(
    scene: DrcScene,
    layer_by_key: dict[str, int],
    layer_offsets: list[int],
    node_groups: list[_NetGroupKey | None],
    nodes_by_source: dict[tuple[str, int], list[int]],
    hole_node_by_index: dict[int, int],
    unique_ids: dict[str, int | None],
    uf: _UnionFind,
    bad_conn_groups: frozenset[_NetGroupKey],
    tol_nm: float,
) -> None:
    for hidx, hole in enumerate(scene.holes):
        if not hole.plated:
            continue
        hgroup = _net_group_key(hole.net_index, hole.net, unique_ids)
        if hgroup is None:
            continue
        check_bad = hgroup in bad_conn_groups
        touched: list[int] = []
        hnid = hole_node_by_index.get(hidx)
        if hnid is not None:
            touched.append(hnid)
        if hole.source is not None:
            for nid in nodes_by_source.get(hole.source, ()):
                if node_groups[nid] == hgroup:
                    touched.append(nid)
        for lkey in hole.span_layer_keys:
            lidx = layer_by_key.get(lkey)
            if lidx is None:
                continue
            layer = scene.layers[lidx]
            if layer.copper_tree is None:
                continue
            if (
                layer.is_plane
                and hole.source is not None
                and hole.source in layer.plane_antipad_sources
            ):
                continue
            filter_bad = check_bad and not layer.is_plane
            base = layer_offsets[lidx]
            cands = layer.copper_tree.query(
                hole.geometry, predicate="dwithin", distance=tol_nm + 1500.0
            )
            for c_raw in cands:
                ci = int(c_raw)
                nid = base + ci
                if node_groups[nid] != hgroup:
                    continue
                copper = layer.copper[ci]
                if _hole_touches_item(hole, copper, tol_nm) and (
                    not filter_bad or not is_bad_hole_connection(scene, hole, copper)
                ):
                    touched.append(nid)
        if len(touched) >= 2:
            first = touched[0]
            for other in touched[1:]:
                uf.union(first, other)


def _collect_unplated_pad_breaks(
    scene: DrcScene,
    nodes: list[_GraphNode],
    node_groups: list[_NetGroupKey | None],
    nodes_by_source: dict[tuple[str, int], list[int]],
    uf: _UnionFind,
) -> dict[_NetGroupKey, list[tuple[int, int]]]:
    """Detect multi-layer pads lacking a plated barrel whose lands sit on >=2 islands."""
    plated_pad_sources: set[tuple[str, int]] = set()
    for hole in scene.holes:
        if hole.plated and hole.source is not None and hole.source[0] == "pad":
            plated_pad_sources.add(hole.source)

    unplated_by_group: dict[_NetGroupKey, list[tuple[int, int]]] = {}
    pad_sources = sorted(
        src
        for src in nodes_by_source
        if src[0] == "pad" and src not in plated_pad_sources
    )
    for src in pad_sources:
        land_nodes = [nid for nid in nodes_by_source[src] if nodes[nid][0] == "copper"]
        if len(land_nodes) < 2:
            continue
        layers_present = {nodes[nid][1] for nid in land_nodes}
        if len(layers_present) < 2:
            continue
        gkey = node_groups[land_nodes[0]]
        if gkey is None:
            continue
        same_net_lands = [nid for nid in land_nodes if node_groups[nid] == gkey]
        if len(same_net_lands) < 2:
            continue
        roots = {uf.find(nid) for nid in same_net_lands}
        if len(roots) >= 2:
            best_nid = min(
                same_net_lands,
                key=lambda nid: _node_canonical_key(scene, nodes[nid]),
            )
            _, bli, bii = nodes[best_nid]
            unplated_by_group.setdefault(gkey, []).append((bli, bii))
            first = same_net_lands[0]
            for other in same_net_lands[1:]:
                uf.union(first, other)
    return unplated_by_group


def _build_island_anchors(
    scene: DrcScene,
    island: list[_GraphNode],
) -> tuple[list[_AnchorEntry], _AnchorKey]:
    """Build all island anchors (prefer pads/vias/holes) sorted by X for exact fast nearest-pair."""
    preferred = [node for node in island if _is_preferred_anchor(scene, node)]
    chosen = preferred if preferred else island
    entries: list[_AnchorEntry] = []
    min_key: _AnchorKey | None = None
    for node in chosen:
        cx, cy = _node_center(scene, node)
        ckey = _node_canonical_key(scene, node)
        entries.append((cx, cy, node, ckey))
        if min_key is None or ckey < min_key:
            min_key = ckey
    entries.sort(key=lambda e: (e[0], e[1], e[3]))
    assert min_key is not None
    return entries, min_key


def _closest_pair_sorted(
    a_anchors: list[_AnchorEntry],
    b_anchors: list[_AnchorEntry],
) -> tuple[float, _AnchorEntry, _AnchorEntry]:
    """Exact closest Euclidean pair between two X-sorted anchor lists in O(small * log large)."""
    swapped = len(a_anchors) > len(b_anchors)
    small, large = (b_anchors, a_anchors) if swapped else (a_anchors, b_anchors)
    large_xs = [e[0] for e in large]
    n_large = len(large)

    best_d2 = math.inf
    best_a = a_anchors[0]
    best_b = b_anchors[0]
    best_tie = (best_a[3], best_b[3])

    for sx, sy, s_node, s_key in small:
        pos = bisect.bisect_left(large_xs, sx)
        for step in (1, -1):
            idx = pos if step == 1 else pos - 1
            while 0 <= idx < n_large:
                lx, ly, l_node, l_key = large[idx]
                dx = lx - sx
                if dx * dx > best_d2 + _TIE_EPS_SQ:
                    break
                dy = ly - sy
                d2 = dx * dx + dy * dy
                ca = (lx, ly, l_node, l_key) if swapped else (sx, sy, s_node, s_key)
                cb = (sx, sy, s_node, s_key) if swapped else (lx, ly, l_node, l_key)
                tie = (ca[3], cb[3])
                if d2 < best_d2 - _TIE_EPS_SQ or (
                    abs(d2 - best_d2) <= _TIE_EPS_SQ and tie < best_tie
                ):
                    best_d2 = d2
                    best_a = ca
                    best_b = cb
                    best_tie = tie
                idx += step

    return best_d2, best_a, best_b


def _compute_island_mst(
    net_name: str,
    island_anchors: list[list[_AnchorEntry]],
) -> list[NetConnectivityBreak]:
    """Incremental O(K^2) Prim's MST over K islands with canonical deterministic ties."""
    k = len(island_anchors)
    if k < 2:
        return []
    in_tree = [False] * k
    in_tree[0] = True
    best_d2: list[float] = [math.inf] * k
    best_edge: list[tuple[_AnchorEntry, _AnchorEntry] | None] = [None] * k

    def _relax_from(u: int) -> None:
        u_anchors = island_anchors[u]
        for v in range(k):
            if in_tree[v]:
                continue
            d2, ea, eb = _closest_pair_sorted(u_anchors, island_anchors[v])
            cur_edge = best_edge[v]
            if (
                cur_edge is None
                or d2 < best_d2[v] - _TIE_EPS_SQ
                or (
                    abs(d2 - best_d2[v]) <= _TIE_EPS_SQ
                    and (ea[3], eb[3]) < (cur_edge[0][3], cur_edge[1][3])
                )
            ):
                best_d2[v] = d2
                best_edge[v] = (ea, eb)

    _relax_from(0)
    breaks: list[NetConnectivityBreak] = []
    for _ in range(k - 1):
        best_v = -1
        pick_d2 = math.inf
        pick_pair: tuple[_AnchorEntry, _AnchorEntry] | None = None
        for v in range(k):
            if in_tree[v]:
                continue
            edge = best_edge[v]
            if edge is None:
                continue
            d2 = best_d2[v]
            if (
                best_v == -1
                or d2 < pick_d2 - _TIE_EPS_SQ
                or (
                    abs(d2 - pick_d2) <= _TIE_EPS_SQ
                    and pick_pair is not None
                    and (edge[0][3], edge[1][3]) < (pick_pair[0][3], pick_pair[1][3])
                )
            ):
                best_v = v
                pick_d2 = d2
                pick_pair = edge
        if best_v == -1 or pick_pair is None:
            break
        in_tree[best_v] = True
        ea, eb = pick_pair
        pa_li, pa_ii, pa_hi = (
            (0, 0, ea[2][1]) if ea[2][0] == "hole" else (ea[2][1], ea[2][2], None)
        )
        pb_li, pb_ii, pb_hi = (
            (0, 0, eb[2][1]) if eb[2][0] == "hole" else (eb[2][1], eb[2][2], None)
        )
        breaks.append(
            NetConnectivityBreak(
                net=net_name,
                primary_layer_idx=pa_li,
                primary_item_idx=pa_ii,
                secondary_layer_idx=pb_li,
                secondary_item_idx=pb_ii,
                distance_nm=math.sqrt(max(0.0, pick_d2)),
                midpoint_nm=(0.5 * (ea[0] + eb[0]), 0.5 * (ea[1] + eb[1])),
                primary_hole_idx=pa_hi,
                secondary_hole_idx=pb_hi,
            )
        )
        _relax_from(best_v)
    return breaks


def _is_dead_copper_only_island(scene: DrcScene, island: list[_GraphNode]) -> bool:
    for kind, a, b in island:
        if kind == "hole":
            return False
        layer = scene.layers[a]
        item = layer.copper[b]
        if (
            item.polygon_owner_index is None
            and not layer.is_plane
            and item.clearance_obj != "Region"
        ):
            return False
    return True


def _shelved_polygon_targets(
    scene: DrcScene,
    nodes_by_group: dict[_NetGroupKey, list[int]],
    group_display_name: dict[_NetGroupKey, str],
) -> dict[int, tuple[int, _NetGroupKey]]:
    layer_by_lower: dict[str, int] = {}
    for li, layer in enumerate(scene.layers):
        layer_by_lower[layer.name.casefold()] = li
        layer_by_lower[layer.key.casefold()] = li
    groups_by_lower: dict[str, list[_NetGroupKey]] = {}
    for gk, disp in group_display_name.items():
        groups_by_lower.setdefault(_ascii_fold(disp), []).append(gk)
    targets: dict[int, tuple[int, _NetGroupKey]] = {}
    for poly in scene.polygons:
        if not poly.shelved:
            continue
        raw_poly = (
            scene.pcbdoc.polygons[poly.index]
            if 0 <= poly.index < len(scene.pcbdoc.polygons)
            else None
        )
        gkey: _NetGroupKey | None = None
        if raw_poly is not None:
            raw_net_idx = getattr(raw_poly, "net", None)
            if isinstance(raw_net_idx, int) and ("id", raw_net_idx) in nodes_by_group:
                gkey = ("id", raw_net_idx)
        if gkey is None:
            net_name = poly.net
            if not net_name and raw_poly is not None:
                raw_rn = getattr(raw_poly, "restore_net", None)
                if isinstance(raw_rn, str) and raw_rn.strip():
                    net_name = raw_rn.strip()
            if net_name:
                cands = groups_by_lower.get(_ascii_fold(net_name))
                if cands:
                    gkey = cands[0]
        if gkey is None:
            continue
        lidx = None
        if raw_poly is not None:
            for attr in ("restore_layer", "layer"):
                tok = str(getattr(raw_poly, attr, "") or "").strip().casefold()
                if tok and tok in layer_by_lower:
                    lidx = layer_by_lower[tok]
                    break
        if lidx is None:
            lidx = layer_by_lower.get(poly.layer_name.casefold())
        if lidx is not None:
            targets[poly.index] = (lidx, gkey)
    return targets


def _vertex_nm(v: object) -> tuple[float, float]:
    xr = getattr(v, "x_raw", getattr(v, "x", 0))
    yr = getattr(v, "y_raw", getattr(v, "y", 0))
    return (float(xr) * 2.54, float(yr) * 2.54)


def _region_to_polygon(reg: object) -> Any | None:
    outline = getattr(reg, "outline_vertices", None)
    if not outline or len(outline) < 3:
        return None
    outer = [_vertex_nm(v) for v in outline]
    holes_raw = getattr(reg, "hole_vertices", None) or ()
    holes = [[_vertex_nm(v) for v in h] for h in holes_raw if len(h) >= 3]
    poly = shapely.Polygon(outer, holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return None if poly.is_empty else poly


def _collect_shelved_copper_touches(
    scene: DrcScene, lidx: int, gk: _NetGroupKey, geom: Any,
    layer_offsets: list[int], node_groups: list[_NetGroupKey | None],
    filter_bad: bool, tol_nm: float, touched: list[int],
) -> None:
    layer = scene.layers[lidx]
    if layer.copper_tree is None:
        return
    base = layer_offsets[lidx]
    for c_raw in layer.copper_tree.query(geom, predicate="dwithin", distance=tol_nm + 1500.0):
        ci = int(c_raw)
        nid = base + ci
        copper = layer.copper[ci]
        if (
            node_groups[nid] == gk
            and bool(shapely.dwithin(geom, copper.geometry, tol_nm))
            and (not filter_bad or not is_bad_shelved_region_touch(scene, copper, geom))
        ):
            touched.append(nid)


def _collect_shelved_hole_touches(
    scene: DrcScene, lidx: int, gk: _NetGroupKey, geom: Any,
    node_groups: list[_NetGroupKey | None], nodes_by_source: dict[tuple[str, int], list[int]],
    unique_ids: dict[str, int | None], filter_bad: bool, tol_nm: float, touched: list[int],
) -> None:
    layer = scene.layers[lidx]
    if layer.hole_tree is None:
        return
    for h_raw in layer.hole_tree.query(geom, predicate="dwithin", distance=tol_nm + 1500.0):
        hole = scene.holes[layer.hole_indices[int(h_raw)]]
        if not hole.plated or _net_group_key(hole.net_index, hole.net, unique_ids) != gk:
            continue
        if (
            hole.source is not None
            and bool(shapely.dwithin(geom, hole.geometry, tol_nm))
            and (not filter_bad or not is_bad_shelved_region_hole_touch(hole, geom))
        ):
            touched.extend(nid for nid in nodes_by_source.get(hole.source, ()) if node_groups[nid] == gk)


def _union_shelved_polygon_regions(
    scene: DrcScene,
    layer_offsets: list[int],
    node_groups: list[_NetGroupKey | None],
    nodes_by_group: dict[_NetGroupKey, list[int]],
    group_display_name: dict[_NetGroupKey, str],
    nodes_by_source: dict[tuple[str, int], list[int]],
    unique_ids: dict[str, int | None],
    uf: _UnionFind,
    bad_conn_groups: frozenset[_NetGroupKey],
    tol_nm: float,
) -> None:
    targets = _shelved_polygon_targets(scene, nodes_by_group, group_display_name)
    if not targets:
        return
    all_regs = list(scene.pcbdoc.regions) + list(
        getattr(scene.pcbdoc, "shapebased_regions", ())
    )
    for reg in all_regs:
        if getattr(reg, "is_keepout", False) or getattr(reg, "is_board_cutout", False):
            continue
        if int(getattr(reg, "kind", 0) or 0) != 0:
            continue
        pidx = getattr(reg, "polygon_index", None)
        target = targets.get(pidx) if isinstance(pidx, int) else None
        if target is None:
            continue
        geom = _region_to_polygon(reg)
        if geom is None:
            continue
        lidx, gk = target
        filter_bad = not scene.layers[lidx].is_plane and gk in bad_conn_groups
        touched: list[int] = []
        _collect_shelved_copper_touches(
            scene, lidx, gk, geom, layer_offsets, node_groups, filter_bad, tol_nm, touched
        )
        _collect_shelved_hole_touches(
            scene,
            lidx,
            gk,
            geom,
            node_groups,
            nodes_by_source,
            unique_ids,
            filter_bad,
            tol_nm,
            touched,
        )
        if len(touched) >= 2:
            first = touched[0]
            for other in touched[1:]:
                uf.union(first, other)


def analyze_copper_connectivity(
    scene: DrcScene,
    tolerance_nm: float = _TOUCH_TOLERANCE_NM,
    *,
    force_check_bad_connections: bool = False,
) -> list[NetConnectivitySummary]:
    """Build the 3D copper connectivity graph and return disconnected-net summaries."""
    unique_ids = _build_unique_net_ids(scene)
    layer_offsets: list[int] = []
    layer_by_key: dict[str, int] = {}
    nodes: list[_GraphNode] = []
    node_groups: list[_NetGroupKey | None] = []
    nodes_by_group: dict[_NetGroupKey, list[int]] = {}
    group_display_name: dict[_NetGroupKey, str] = {}
    nodes_by_source: dict[tuple[str, int], list[int]] = {}
    hole_node_by_index: dict[int, int] = {}

    for lidx, layer in enumerate(scene.layers):
        layer_offsets.append(len(nodes))
        layer_by_key[layer.key] = lidx
        for iidx, item in enumerate(layer.copper):
            nid = len(nodes)
            nodes.append(("copper", lidx, iidx))
            if item.source is not None:
                nodes_by_source.setdefault(item.source, []).append(nid)
            gkey = _net_group_key(item.net_index, item.net, unique_ids)
            if gkey is not None and item.net is not None:
                node_groups.append(gkey)
                group_display_name.setdefault(gkey, item.net)
                nodes_by_group.setdefault(gkey, []).append(nid)
            else:
                node_groups.append(None)

    for hidx, hole in enumerate(scene.holes):
        if (
            not hole.plated
            or hole.source is None
            or hole.source[0] != "pad"
            or hole.source in nodes_by_source
        ):
            continue
        gkey = _net_group_key(hole.net_index, hole.net, unique_ids)
        if gkey is None or hole.net is None:
            continue
        nid = len(nodes)
        nodes.append(("hole", hidx, 0))
        hole_node_by_index[hidx] = nid
        nodes_by_source.setdefault(hole.source, []).append(nid)
        node_groups.append(gkey)
        group_display_name.setdefault(gkey, hole.net)
        nodes_by_group.setdefault(gkey, []).append(nid)

    if not nodes:
        return []

    bad_conn_groups = resolve_bad_conn_groups(
        scene,
        nodes,
        nodes_by_group,
        force_check_bad_connections=force_check_bad_connections,
    )
    uf = _UnionFind(len(nodes))
    for lidx, layer in enumerate(scene.layers):
        _union_layer_copper(
            scene,
            layer,
            layer_offsets[lidx],
            node_groups,
            uf,
            bad_conn_groups,
            tolerance_nm,
        )

    _union_plated_holes(
        scene,
        layer_by_key,
        layer_offsets,
        node_groups,
        nodes_by_source,
        hole_node_by_index,
        unique_ids,
        uf,
        bad_conn_groups,
        tolerance_nm,
    )
    _union_shelved_polygon_regions(
        scene,
        layer_offsets,
        node_groups,
        nodes_by_group,
        group_display_name,
        nodes_by_source,
        unique_ids,
        uf,
        bad_conn_groups,
        tolerance_nm,
    )
    unplated_by_group = _collect_unplated_pad_breaks(
        scene, nodes, node_groups, nodes_by_source, uf
    )

    summaries: list[NetConnectivitySummary] = []
    for gkey in sorted(nodes_by_group.keys()):
        net_nids = nodes_by_group[gkey]
        unplated = tuple(unplated_by_group.get(gkey, ()))
        if len(net_nids) < 2 and not unplated:
            continue
        by_root: dict[int, list[_GraphNode]] = {}
        for nid in net_nids:
            by_root.setdefault(uf.find(nid), []).append(nodes[nid])
        active_islands = [
            island
            for island in by_root.values()
            if not _is_dead_copper_only_island(scene, island)
        ]
        if len(active_islands) <= 1 and not unplated:
            continue
        anchored = [_build_island_anchors(scene, island) for island in active_islands]
        anchored.sort(key=lambda pair: pair[1])
        island_anchors = [pair[0] for pair in anchored]
        display = group_display_name[gkey]
        mst_breaks = tuple(_compute_island_mst(display, island_anchors))
        summaries.append(
            NetConnectivitySummary(
                net=display,
                island_count=len(active_islands),
                unplated_pad_breaks=unplated,
                mst_breaks=mst_breaks,
            )
        )
    return summaries


def _resolve_break_rule(
    unrouted_rules: Any,
    query_a: Any,
    query_b: Any | None,
    ctx: DrcEvalContext,
) -> Any | None:
    """Resolve the highest-priority UnRoutedNet rule matching either break endpoint."""
    skipped_a: list[Any] = []
    rule_a = unrouted_rules.select(query_a, skipped_a)
    if skipped_a:
        ctx.record_passed_over([e.detail for e in skipped_a])
    if query_b is None:
        return rule_a
    skipped_b: list[Any] = []
    rule_b = unrouted_rules.select(query_b, skipped_b)
    if skipped_b:
        ctx.record_passed_over([e.detail for e in skipped_b])
    if rule_a is None:
        return rule_b
    if rule_b is None:
        return rule_a
    pa = getattr(rule_a, "priority", 10**9)
    pb = getattr(rule_b, "priority", 10**9)
    return rule_a if pa <= pb else rule_b


def _break_endpoint(
    scene: DrcScene, layer_idx: int, item_idx: int, hole_idx: int | None
) -> tuple[Any, str, str, tuple[float, float], Any]:
    if hole_idx is not None:
        hole = scene.holes[hole_idx]
        return (
            hole.rule_query,
            hole.id,
            "Multi-Layer",
            _bounds_center(hole.bounds),
            hole.to_object_ref("Multi-Layer"),
        )
    item = scene.layers[layer_idx].copper[item_idx]
    return (
        item.rule_query,
        item.id,
        item.layer_name,
        _bounds_center(item.bounds),
        item.to_object_ref(),
    )


class UnRoutedNetEvaluator:
    """Evaluates Altium ``UnRoutedNet`` rules using 3D copper connectivity."""

    @property
    def kind(self) -> str:
        return "UnRoutedNet"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene: DrcScene = scene  # type: ignore[assignment]
        unrouted_rules = drc_scene.prepared_unary_rules("UnRoutedNet")
        if unrouted_rules.initial_skipped:
            ctx.record_passed_over([e.detail for e in unrouted_rules.initial_skipped])
        if not unrouted_rules.rules:
            return

        summaries = analyze_copper_connectivity(
            drc_scene,
            tolerance_nm=ctx.tolerance_nm,
            force_check_bad_connections=ctx.options.force_check_bad_connections,
        )
        for summary in summaries:
            if ctx.truncated:
                return
            for li, ii in summary.unplated_pad_breaks:
                if ctx.truncated:
                    return
                pad_item = drc_scene.layers[li].copper[ii]
                rule = _resolve_break_rule(
                    unrouted_rules, pad_item.rule_query, None, ctx
                )
                if rule is None:
                    continue
                loc = _bounds_center(pad_item.bounds)
                ctx.push_violation(
                    DrcViolation(
                        rule_kind="UnRoutedNet",
                        rule_name=rule.name or "UnRoutedNet",
                        severity="error",
                        message=(
                            f"Un-Routed Net Constraint: Net {summary.net} "
                            f"(Unplated Pad {pad_item.id})"
                        ),
                        layer="Multi-Layer",
                        location_nm=loc,
                        measured_nm=0.0,
                        required_nm=0.0,
                        primary=pad_item.to_object_ref(),
                        secondary=None,
                    )
                )

            for brk in summary.mst_breaks:
                if ctx.truncated:
                    return
                qa, id_a, layer_a, center_a, ref_a = _break_endpoint(
                    drc_scene,
                    brk.primary_layer_idx,
                    brk.primary_item_idx,
                    brk.primary_hole_idx,
                )
                qb, id_b, _, center_b, ref_b = _break_endpoint(
                    drc_scene,
                    brk.secondary_layer_idx,
                    brk.secondary_item_idx,
                    brk.secondary_hole_idx,
                )
                rule = _resolve_break_rule(unrouted_rules, qa, qb, ctx)
                if rule is None:
                    continue
                ctx.push_violation(
                    DrcViolation(
                        rule_kind="UnRoutedNet",
                        rule_name=rule.name or "UnRoutedNet",
                        severity="error",
                        message=(
                            f"Un-Routed Net Constraint: Net {summary.net} "
                            f"between {id_a} and {id_b} "
                            f"(airwire {brk.distance_nm / 25_400.0:.2f} mil)"
                        ),
                        layer=layer_a,
                        location_nm=brk.midpoint_nm,
                        measured_nm=brk.distance_nm,
                        required_nm=0.0,
                        primary=ref_a,
                        secondary=ref_b,
                        witness_a_nm=center_a,
                        witness_b_nm=center_b,
                    )
                )
