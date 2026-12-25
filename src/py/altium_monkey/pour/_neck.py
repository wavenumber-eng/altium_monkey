"""Three-pass narrow-neck and acute-corner removal for solid polygon pours."""

from __future__ import annotations

import math

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.strtree import STRtree

from ._outline import extract_polygons

_IU_TO_NM = 2.54
_ACUTE_LIMIT_RAD = math.radians(90.0 - 1.0 / 3600.0)
_COS_ACUTE_LIMIT = math.cos(_ACUTE_LIMIT_RAD)
_COS_22_5 = 0.923_879_532_511_286_7
_SIN_22_5 = 0.382_683_432_365_089_8
_PASS_COUNT = 3
_DIST_TOL_NM = 10.0 * _IU_TO_NM
_EXPAND_1IU_NM = _IU_TO_NM
_DIRTY_PAD_NM = 100.0
_SMALL_COMP_LIMIT = 48
_SMALL_BATCH_TARGET = 512
_DENSE_CHUNK = 64


def remove_narrow_necks_3pass(geom: BaseGeometry, neck_width_nm: float) -> BaseGeometry:
    """Remove narrow necks, acute tips (< 90 deg), and sub-W^2 fragments in 3 passes."""
    if neck_width_nm <= 1.0 or geom.is_empty:
        return geom
    polys = extract_polygons(geom)
    if not polys:
        return Polygon()
    # dirty_boxes: None = clean (skip); empty array = full scan (Pass 1);
    # (M, 4) array = localized scan near previous pass's cuts.
    empty_boxes = np.empty((0, 4), dtype=np.float64)
    active: list[tuple[Polygon, np.ndarray | None]] = [(p, empty_boxes) for p in polys]
    for _ in range(_PASS_COUNT):
        nxt: list[tuple[Polygon, np.ndarray | None]] = []
        any_changed = False
        for poly, dirty_boxes in active:
            if dirty_boxes is None:
                nxt.append((poly, None))
                continue
            pieces, cut_boxes = _neck_finder_pass_ex(
                poly,
                neck_width_nm,
                dirty_boxes if dirty_boxes.shape[0] > 0 else None,
            )
            if cut_boxes is not None:
                any_changed = True
                _append_localized_pieces(pieces, cut_boxes, neck_width_nm, nxt)
            else:
                for piece in pieces:
                    nxt.append((piece, None))
        active = nxt
        if not active:
            return Polygon()
        if not any_changed:
            break
    polys_out = [p for p, _ in active]
    return polys_out[0] if len(polys_out) == 1 else MultiPolygon(polys_out)


def _append_localized_pieces(
    pieces: list[Polygon],
    cut_boxes: np.ndarray,
    width_nm: float,
    out: list[tuple[Polygon, np.ndarray | None]],
) -> None:
    if len(pieces) == 1:
        out.append((pieces[0], cut_boxes))
        return
    if not pieces:
        return
    pad = width_nm + _DIRTY_PAD_NM
    exp = shapely.box(
        cut_boxes[:, 0] - pad,
        cut_boxes[:, 1] - pad,
        cut_boxes[:, 2] + pad,
        cut_boxes[:, 3] + pad,
    )
    tree = STRtree(exp)
    pbounds = np.asarray([p.bounds for p in pieces], dtype=np.float64)
    pboxes = shapely.box(pbounds[:, 0], pbounds[:, 1], pbounds[:, 2], pbounds[:, 3])
    hits = tree.query(pboxes)
    by_piece: list[list[int]] = [[] for _ in pieces]
    for pi, ci in zip(hits[0].tolist(), hits[1].tolist(), strict=True):
        by_piece[pi].append(ci)
    for piece, idxs in zip(pieces, by_piece, strict=True):
        if not idxs:
            out.append((piece, None))
        else:
            out.append((piece, cut_boxes[idxs]))


def _neck_finder_pass(island: Polygon, width_nm: float) -> list[Polygon]:
    pieces, _ = _neck_finder_pass_ex(island, width_nm)
    return pieces


def _neck_finder_pass_ex(
    island: Polygon,
    width_nm: float,
    dirty_boxes: np.ndarray | None = None,
) -> tuple[list[Polygon], np.ndarray | None]:
    min_area = width_nm * width_nm
    if island.area < min_area:
        return ([], np.empty((0, 4), dtype=np.float64))
    rings_np = _orient_island_rings_np(island)
    if not rings_np:
        return ([], np.empty((0, 4), dtype=np.float64))
    tri_coords = _collect_acute_cuts_np(rings_np, width_nm * 0.5, dirty_boxes)
    quad_coords = _collect_edge_pair_cuts_np(rings_np, width_nm, dirty_boxes)
    if tri_coords is None and quad_coords is None:
        return ([island], None)
    arr_parts: list[np.ndarray] = []
    box_parts: list[np.ndarray] = []
    for coords in (tri_coords, quad_coords):
        if coords is None or coords.shape[0] == 0:
            continue
        arr_p, boxes_p = _coords_to_valid_polys_and_boxes(coords)
        arr_parts.append(arr_p)
        box_parts.append(boxes_p)
    if not arr_parts:
        return ([island], None)
    arr = arr_parts[0] if len(arr_parts) == 1 else np.concatenate(arr_parts, axis=0)
    cut_boxes = box_parts[0] if len(box_parts) == 1 else np.vstack(box_parts)
    merged_cuts = _union_cut_polys_with_boxes(arr, cut_boxes)
    if merged_cuts.is_empty:
        return ([island], None)
    diff = island.difference(merged_cuts)
    return ([p for p in extract_polygons(diff) if p.area >= min_area], cut_boxes)


def _aabb_components(
    min_xs: np.ndarray,
    min_ys: np.ndarray,
    max_xs: np.ndarray,
    max_ys: np.ndarray,
) -> list[list[int]]:
    n = int(min_xs.shape[0])
    box_geoms = shapely.box(min_xs, min_ys, max_xs, max_ys)
    tree = STRtree(box_geoms)
    pairs = tree.query(box_geoms)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    p0 = pairs[0]
    p1 = pairs[1]
    keep = p0 < p1
    for a, b in zip(p0[keep].tolist(), p1[keep].tolist(), strict=True):
        ra = _find(a)
        rb = _find(b)
        if ra != rb:
            parent[rb] = ra

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(_find(i), []).append(i)
    return list(groups.values())


def _tree_union_dense_np(
    sub: np.ndarray,
    cx: np.ndarray,
    cy: np.ndarray,
) -> list[Polygon]:
    order = np.lexsort((cy, cx))
    cur = sub[order]
    while cur.shape[0] > _DENSE_CHUNK:
        chunks = [
            shapely.union_all(cur[start : start + _DENSE_CHUNK])
            for start in range(0, int(cur.shape[0]), _DENSE_CHUNK)
        ]
        nxt_polys = [p for g in chunks for p in extract_polygons(g)]
        if len(nxt_polys) >= int(cur.shape[0]):
            return extract_polygons(shapely.union_all(nxt_polys))
        cur = np.asarray(nxt_polys, dtype=object)
    return extract_polygons(shapely.union_all(cur))


def _coords_to_valid_polys_and_boxes(
    coords: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    xs = coords[:, :, 0]
    ys = coords[:, :, 1]
    boxes = np.column_stack((xs.min(axis=1), ys.min(axis=1), xs.max(axis=1), ys.max(axis=1)))
    arr = np.asarray(shapely.polygons(coords), dtype=object)
    invalid_mask = ~shapely.is_valid(arr)
    if np.any(invalid_mask):
        arr[invalid_mask] = shapely.buffer(arr[invalid_mask], 0.0)
    return (arr, boxes)


def _union_cut_polys_with_boxes(
    arr: np.ndarray,
    boxes: np.ndarray,
) -> BaseGeometry:
    n = int(arr.shape[0])
    if n <= 32:
        return shapely.union_all(arr)

    min_xs = boxes[:, 0]
    min_ys = boxes[:, 1]
    max_xs = boxes[:, 2]
    max_ys = boxes[:, 3]
    components = _aabb_components(min_xs, min_ys, max_xs, max_ys)
    merged_parts: list[Polygon] = []
    small_batch: list[int] = []
    for comp in components:
        clen = len(comp)
        if clen == 1:
            g = arr[comp[0]]
            if isinstance(g, Polygon) and not g.is_empty:
                merged_parts.append(g)
            else:
                merged_parts.extend(extract_polygons(g))
        elif clen <= _SMALL_COMP_LIMIT:
            small_batch.extend(comp)
            if len(small_batch) >= _SMALL_BATCH_TARGET:
                merged_parts.extend(extract_polygons(shapely.union_all(arr[small_batch])))
                small_batch.clear()
        else:
            merged_parts.extend(
                _tree_union_dense_np(
                    arr[comp],
                    0.5 * (min_xs[comp] + max_xs[comp]),
                    0.5 * (min_ys[comp] + max_ys[comp]),
                )
            )
    if small_batch:
        merged_parts.extend(extract_polygons(shapely.union_all(arr[small_batch])))
    if not merged_parts:
        return Polygon()
    return merged_parts[0] if len(merged_parts) == 1 else MultiPolygon(merged_parts)


def _orient_island_rings_np(island: Polygon) -> list[np.ndarray]:
    raw_rings = [island.exterior, *island.interiors]
    out: list[np.ndarray] = []
    for idx, raw in enumerate(raw_rings):
        pts = shapely.get_coordinates(raw)
        if pts.shape[0] >= 2:
            if math.hypot(float(pts[0, 0] - pts[-1, 0]), float(pts[0, 1] - pts[-1, 1])) <= 1e-6:
                pts = pts[:-1]
        if pts.shape[0] < 3:
            continue
        x = pts[:, 0]
        y = pts[:, 1]
        area2 = float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))
        want_ccw = idx == 0
        if (want_ccw and area2 < 0.0) or (not want_ccw and area2 > 0.0):
            pts = pts[::-1].copy()
        out.append(pts)
    return out


def _expand_rings_1iu_np(rings: np.ndarray) -> np.ndarray | None:
    """Expand `(M, K, 2)` convex rings outward by 1 IU along vertex bisectors."""
    if rings.shape[0] == 0:
        return None
    nxt = np.roll(rings, -1, axis=1)
    area2 = np.sum(rings[:, :, 0] * nxt[:, :, 1] - nxt[:, :, 0] * rings[:, :, 1], axis=1)
    keep = np.abs(area2) > 1.0
    if not np.any(keep):
        return None
    rings = rings[keep]
    area2 = area2[keep]
    neg = area2 < 0.0
    if np.any(neg):
        rings = rings.copy()
        rings[neg] = rings[neg, ::-1, :]
    nxt = np.roll(rings, -1, axis=1)
    dx = nxt[:, :, 0] - rings[:, :, 0]
    dy = nxt[:, :, 1] - rings[:, :, 1]
    lens = np.hypot(dx, dy)
    ok_len = np.all(lens > 1e-6, axis=1)
    if not np.any(ok_len):
        return None
    rings = rings[ok_len]
    dx = dx[ok_len]
    dy = dy[ok_len]
    lens = lens[ok_len]
    nx = dy / lens
    ny = -dx / lens
    nx_prev = np.roll(nx, 1, axis=1)
    ny_prev = np.roll(ny, 1, axis=1)
    denom = 1.0 + nx_prev * nx + ny_prev * ny
    safe_denom = np.where(denom > 0.25, denom, 1.0)
    scale = np.where(
        denom > 0.25,
        np.minimum(_EXPAND_1IU_NM / safe_denom, 2.0 * _EXPAND_1IU_NM),
        _EXPAND_1IU_NM,
    )
    out = np.empty_like(rings)
    out[:, :, 0] = rings[:, :, 0] + (nx_prev + nx) * scale
    out[:, :, 1] = rings[:, :, 1] + (ny_prev + ny) * scale
    return out


def _collect_acute_cuts_np(
    rings_np: list[np.ndarray],
    half_w: float,
    dirty_boxes: np.ndarray | None = None,
) -> np.ndarray | None:
    dirty_tree: STRtree | None = None
    if dirty_boxes is not None and dirty_boxes.shape[0] > 0:
        dboxes = shapely.box(
            dirty_boxes[:, 0] - _DIRTY_PAD_NM,
            dirty_boxes[:, 1] - _DIRTY_PAD_NM,
            dirty_boxes[:, 2] + _DIRTY_PAD_NM,
            dirty_boxes[:, 3] + _DIRTY_PAD_NM,
        )
        dirty_tree = STRtree(dboxes)
    parts: list[np.ndarray] = []
    for pts in rings_np:
        if pts.shape[0] < 3:
            continue
        vp = np.roll(pts, 1, axis=0)
        vn = np.roll(pts, -1, axis=0)
        dx1 = vp[:, 0] - pts[:, 0]
        dy1 = vp[:, 1] - pts[:, 1]
        dx2 = vn[:, 0] - pts[:, 0]
        dy2 = vn[:, 1] - pts[:, 1]
        l1 = np.hypot(dx1, dy1)
        l2 = np.hypot(dx2, dy2)
        valid = (l1 >= 1e-3) & (l2 >= 1e-3)
        if not np.any(valid):
            continue
        safe1 = np.where(valid, l1, 1.0)
        safe2 = np.where(valid, l2, 1.0)
        u1x = dx1 / safe1
        u1y = dy1 / safe1
        u2x = dx2 / safe2
        u2y = dy2 / safe2
        cross = u2x * u1y - u2y * u1x
        dot = u1x * u2x + u1y * u2y
        cand_idx = np.flatnonzero(valid & (cross > 1e-9) & (dot > _COS_ACUTE_LIMIT))
        if cand_idx.size == 0:
            continue
        if dirty_tree is not None:
            vpts = shapely.points(pts[cand_idx, 0], pts[cand_idx, 1])
            hp = dirty_tree.query(vpts)
            if hp.shape[1] == 0:
                continue
            cand_idx = cand_idx[np.unique(hp[0])]
        theta = np.arccos(np.clip(dot[cand_idx], -1.0, 1.0))
        sin_half = np.sin(0.5 * theta)
        ok = (theta > 1e-6) & (theta < _ACUTE_LIMIT_RAD) & (sin_half > 1e-6)
        if not np.any(ok):
            continue
        cand_idx = cand_idx[ok]
        d = half_w / sin_half[ok]
        d1 = np.minimum(d, l1[cand_idx])
        d2 = np.minimum(d, l2[cand_idx])
        vx = pts[cand_idx, 0]
        vy = pts[cand_idx, 1]
        tris = np.empty((cand_idx.size, 3, 2), dtype=np.float64)
        tris[:, 0, 0] = vx
        tris[:, 0, 1] = vy
        tris[:, 1, 0] = vx + d2 * u2x[cand_idx]
        tris[:, 1, 1] = vy + d2 * u2y[cand_idx]
        tris[:, 2, 0] = vx + d1 * u1x[cand_idx]
        tris[:, 2, 1] = vy + d1 * u1y[cand_idx]
        exp = _expand_rings_1iu_np(tris)
        if exp is not None:
            parts.append(exp)
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else np.concatenate(parts, axis=0)


def _build_edge_arrays_np(
    rings_np: list[np.ndarray],
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
] | None:
    a_parts: list[np.ndarray] = []
    b_parts: list[np.ndarray] = []
    r_parts: list[np.ndarray] = []
    e_parts: list[np.ndarray] = []
    rl_parts: list[np.ndarray] = []
    for ring_idx, pts in enumerate(rings_np):
        n = pts.shape[0]
        if n < 2:
            continue
        a_parts.append(pts)
        b_parts.append(np.roll(pts, -1, axis=0))
        r_parts.append(np.full(n, ring_idx, dtype=np.int64))
        e_parts.append(np.arange(n, dtype=np.int64))
        rl_parts.append(np.full(n, n, dtype=np.int64))
    if not a_parts:
        return None
    a_all = a_parts[0] if len(a_parts) == 1 else np.vstack(a_parts)
    b_all = b_parts[0] if len(b_parts) == 1 else np.vstack(b_parts)
    dx_raw = b_all[:, 0] - a_all[:, 0]
    dy_raw = b_all[:, 1] - a_all[:, 1]
    lens = np.hypot(dx_raw, dy_raw)
    valid = lens >= 1e-3
    if not np.all(valid):
        a_all = a_all[valid]
        b_all = b_all[valid]
        dx_raw = dx_raw[valid]
        dy_raw = dy_raw[valid]
        lens = lens[valid]
        r_idx = np.concatenate(r_parts)[valid]
        e_idx = np.concatenate(e_parts)[valid]
        r_len = np.concatenate(rl_parts)[valid]
    else:
        r_idx = r_parts[0] if len(r_parts) == 1 else np.concatenate(r_parts)
        e_idx = e_parts[0] if len(e_parts) == 1 else np.concatenate(e_parts)
        r_len = rl_parts[0] if len(rl_parts) == 1 else np.concatenate(rl_parts)
    if lens.size < 2:
        return None
    return (
        r_idx,
        e_idx,
        r_len,
        a_all[:, 0],
        a_all[:, 1],
        b_all[:, 0],
        b_all[:, 1],
        dx_raw / lens,
        dy_raw / lens,
        lens,
    )


def _query_edge_pairs_np(
    axs: np.ndarray,
    ays: np.ndarray,
    bxs: np.ndarray,
    bys: np.ndarray,
    dist_thr: float,
    width_nm: float,
    dirty_boxes: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray] | None:
    min_xs = np.minimum(axs, bxs)
    max_xs = np.maximum(axs, bxs)
    min_ys = np.minimum(ays, bys)
    max_ys = np.maximum(ays, bys)
    if axs.shape[0] <= 48 and (dirty_boxes is None or dirty_boxes.shape[0] == 0):
        ov = (
            (min_xs[:, None] - dist_thr <= max_xs[None, :])
            & (max_xs[:, None] + dist_thr >= min_xs[None, :])
            & (min_ys[:, None] - dist_thr <= max_ys[None, :])
            & (max_ys[:, None] + dist_thr >= min_ys[None, :])
        )
        i1, i2 = np.nonzero(np.triu(ov, k=1))
        if i1.size == 0:
            return None
        return (i1, i2)
    tree = STRtree(shapely.box(min_xs, min_ys, max_xs, max_ys))
    if dirty_boxes is not None and dirty_boxes.shape[0] > 0:
        pad = width_nm + _DIRTY_PAD_NM
        dboxes = shapely.box(
            dirty_boxes[:, 0] - pad,
            dirty_boxes[:, 1] - pad,
            dirty_boxes[:, 2] + pad,
            dirty_boxes[:, 3] + pad,
        )
        dhits = tree.query(dboxes)
        if dhits.shape[1] == 0:
            return None
        dirty_ids = np.unique(dhits[1])
        is_dirty = np.zeros(axs.shape[0], dtype=bool)
        is_dirty[dirty_ids] = True
        qboxes = shapely.box(
            min_xs[dirty_ids] - dist_thr,
            min_ys[dirty_ids] - dist_thr,
            max_xs[dirty_ids] + dist_thr,
            max_ys[dirty_ids] + dist_thr,
        )
        pairs = tree.query(qboxes)
        if pairs.shape[1] == 0:
            return None
        i1 = dirty_ids[pairs[0]]
        i2 = pairs[1]
        keep = (i1 != i2) & ((~is_dirty[i2]) | (i1 < i2))
    else:
        qboxes = shapely.box(
            min_xs - dist_thr, min_ys - dist_thr, max_xs + dist_thr, max_ys + dist_thr
        )
        pairs = tree.query(qboxes)
        if pairs.shape[1] == 0:
            return None
        i1 = pairs[0]
        i2 = pairs[1]
        keep = i1 < i2
    if not np.any(keep):
        return None
    return (i1[keep], i2[keep])


def _clip_segment_in_oct_capsule_np(
    sa_x: np.ndarray,
    sa_y: np.ndarray,
    sb_x: np.ndarray,
    sb_y: np.ndarray,
    s_len: np.ndarray,
    ca_x: np.ndarray,
    ca_y: np.ndarray,
    ux: np.ndarray,
    uy: np.ndarray,
    c_len: np.ndarray,
    r: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized Cyrus-Beck clip of segments against octagonal capsules."""
    nx = -uy
    ny = ux
    dx0 = sa_x - ca_x
    dy0 = sa_y - ca_y
    dx1 = sb_x - ca_x
    dy1 = sb_y - ca_y
    s0 = dx0 * ux + dy0 * uy
    t0 = dx0 * nx + dy0 * ny
    s1 = dx1 * ux + dy1 * uy
    t1 = dx1 * nx + dy1 * ny
    ds = s1 - s0
    dt = t1 - t0
    lim = r * _COS_22_5
    l_cos = lim + _COS_22_5 * c_len
    l_sin = lim + _SIN_22_5 * c_len
    planes = (
        (0.0, 1.0, r),
        (0.0, -1.0, r),
        (_COS_22_5, _SIN_22_5, l_cos),
        (_COS_22_5, -_SIN_22_5, l_cos),
        (_SIN_22_5, _COS_22_5, l_sin),
        (_SIN_22_5, -_COS_22_5, l_sin),
        (-_COS_22_5, _SIN_22_5, lim),
        (-_COS_22_5, -_SIN_22_5, lim),
        (-_SIN_22_5, _COS_22_5, lim),
        (-_SIN_22_5, -_COS_22_5, lim),
    )
    lo = np.zeros(sa_x.shape[0], dtype=np.float64)
    hi = np.ones(sa_x.shape[0], dtype=np.float64)
    ok = np.ones(sa_x.shape[0], dtype=bool)
    for a, b, rhs in planes:
        num = rhs - (a * s0 + b * t0)
        den = a * ds + b * dt
        near0 = np.abs(den) <= 1e-12
        ok &= ~(near0 & (num < 0.0))
        safe_den = np.where(near0, 1.0, den)
        v = num / safe_den
        pos = (~near0) & (den > 0.0)
        neg = (~near0) & (den < 0.0)
        hi = np.where(pos & (v < hi), v, hi)
        lo = np.where(neg & (v > lo), v, lo)
        ok &= lo <= hi
    ok &= (hi - lo) * s_len > 1e-3
    return (lo, hi, ok)


def _collect_edge_pair_cuts_np(
    rings_np: list[np.ndarray],
    width_nm: float,
    dirty_boxes: np.ndarray | None = None,
) -> np.ndarray | None:
    dist_thr = width_nm - _DIST_TOL_NM
    if dist_thr <= 1e-3:
        return None
    built = _build_edge_arrays_np(rings_np)
    if built is None:
        return None
    r_idx, e_idx, r_len, axs, ays, bxs, bys, dxs, dys, lens = built
    cand = _query_edge_pairs_np(axs, ays, bxs, bys, dist_thr, width_nm, dirty_boxes)
    if cand is None:
        return None
    i1, i2 = cand
    same_ring = r_idx[i1] == r_idx[i2]
    if np.any(same_ring):
        e1i = e_idx[i1]
        e2i = e_idx[i2]
        rl = r_len[i1]
        adj = ((e1i + 1) % rl == e2i) | ((e2i + 1) % rl == e1i)
        dot_ok = (dxs[i1] * dxs[i2] + dys[i1] * dys[i2]) < -1e-6
        mask = (~same_ring) | ((~adj) & dot_ok)
        i1 = i1[mask]
        i2 = i2[mask]
        if i1.size == 0:
            return None
    mxs = 0.5 * (axs + bxs)
    mys = 0.5 * (ays + bys)
    side1 = dxs[i1] * (mys[i2] - ays[i1]) - dys[i1] * (mxs[i2] - axs[i1])
    side2 = dxs[i2] * (mys[i1] - ays[i2]) - dys[i2] * (mxs[i1] - axs[i2])
    facing = (side1 > 1e-3) & (side2 > 1e-3)
    i1 = i1[facing]
    i2 = i2[facing]
    if i1.size == 0:
        return None
    thr_sq = dist_thr * dist_thr
    dist_sq = _segment_segment_dist_sq_vec(
        axs[i1], ays[i1], bxs[i1], bys[i1],
        axs[i2], ays[i2], bxs[i2], bys[i2],
    )
    in_range = (dist_sq > 1e-6) & (dist_sq < thr_sq)
    i1 = i1[in_range]
    i2 = i2[in_range]
    if i1.size == 0:
        return None

    lo1, hi1, ok1 = _clip_segment_in_oct_capsule_np(
        axs[i1], ays[i1], bxs[i1], bys[i1], lens[i1],
        axs[i2], ays[i2], dxs[i2], dys[i2], lens[i2],
        width_nm,
    )
    if not np.any(ok1):
        return None
    i1, i2, lo1, hi1 = i1[ok1], i2[ok1], lo1[ok1], hi1[ok1]
    lo2, hi2, ok2 = _clip_segment_in_oct_capsule_np(
        axs[i2], ays[i2], bxs[i2], bys[i2], lens[i2],
        axs[i1], ays[i1], dxs[i1], dys[i1], lens[i1],
        width_nm,
    )
    if not np.any(ok2):
        return None
    i1, i2, lo1, hi1, lo2, hi2 = i1[ok2], i2[ok2], lo1[ok2], hi1[ok2], lo2[ok2], hi2[ok2]

    e1x = bxs[i1] - axs[i1]
    e1y = bys[i1] - ays[i1]
    p1ax = axs[i1] + e1x * lo1
    p1ay = ays[i1] + e1y * lo1
    p1bx = axs[i1] + e1x * hi1
    p1by = ays[i1] + e1y * hi1

    e2x = bxs[i2] - axs[i2]
    e2y = bys[i2] - ays[i2]
    p2ax = axs[i2] + e2x * lo2
    p2ay = ays[i2] + e2y * lo2
    p2bx = axs[i2] + e2x * hi2
    p2by = ays[i2] + e2y * hi2

    flip = (p1bx - p1ax) * (p2bx - p2ax) + (p1by - p1ay) * (p2by - p2ay) < 0.0
    q2ax = np.where(flip, p2bx, p2ax)
    q2ay = np.where(flip, p2by, p2ay)
    q2bx = np.where(flip, p2ax, p2bx)
    q2by = np.where(flip, p2ay, p2by)

    quads = np.empty((i1.size, 4, 2), dtype=np.float64)
    quads[:, 0, 0] = p1ax
    quads[:, 0, 1] = p1ay
    quads[:, 1, 0] = p1bx
    quads[:, 1, 1] = p1by
    quads[:, 2, 0] = q2bx
    quads[:, 2, 1] = q2by
    quads[:, 3, 0] = q2ax
    quads[:, 3, 1] = q2ay
    return _expand_rings_1iu_np(quads)


def _point_seg_dist_sq_vec(
    px: np.ndarray,
    py: np.ndarray,
    ax: np.ndarray,
    ay: np.ndarray,
    bx: np.ndarray,
    by: np.ndarray,
) -> np.ndarray:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    safe_len = np.where(len_sq > 1e-12, len_sq, 1.0)
    t = np.where(
        len_sq > 1e-12,
        np.clip(((px - ax) * dx + (py - ay) * dy) / safe_len, 0.0, 1.0),
        0.0,
    )
    ex = px - (ax + t * dx)
    ey = py - (ay + t * dy)
    return ex * ex + ey * ey


def _on_seg_vec(
    ax: np.ndarray,
    ay: np.ndarray,
    bx: np.ndarray,
    by: np.ndarray,
    px: np.ndarray,
    py: np.ndarray,
    cross: np.ndarray,
) -> np.ndarray:
    return (
        (np.abs(cross) <= 1e-6)
        & (px >= np.minimum(ax, bx) - 1e-6)
        & (px <= np.maximum(ax, bx) + 1e-6)
        & (py >= np.minimum(ay, by) - 1e-6)
        & (py <= np.maximum(ay, by) + 1e-6)
    )


def _segment_segment_dist_sq_vec(
    a1x: np.ndarray,
    a1y: np.ndarray,
    b1x: np.ndarray,
    b1y: np.ndarray,
    a2x: np.ndarray,
    a2y: np.ndarray,
    b2x: np.ndarray,
    b2y: np.ndarray,
) -> np.ndarray:
    o1 = (b1x - a1x) * (a2y - a1y) - (b1y - a1y) * (a2x - a1x)
    o2 = (b1x - a1x) * (b2y - a1y) - (b1y - a1y) * (b2x - a1x)
    o3 = (b2x - a2x) * (a1y - a2y) - (b2y - a2y) * (a1x - a2x)
    o4 = (b2x - a2x) * (b1y - a2y) - (b2y - a2y) * (b1x - a2x)
    cross = (((o1 > 0.0) & (o2 < 0.0)) | ((o1 < 0.0) & (o2 > 0.0))) & (
        ((o3 > 0.0) & (o4 < 0.0)) | ((o3 < 0.0) & (o4 > 0.0))
    )
    touch = (
        cross
        | _on_seg_vec(a1x, a1y, b1x, b1y, a2x, a2y, o1)
        | _on_seg_vec(a1x, a1y, b1x, b1y, b2x, b2y, o2)
        | _on_seg_vec(a2x, a2y, b2x, b2y, a1x, a1y, o3)
        | _on_seg_vec(a2x, a2y, b2x, b2y, b1x, b1y, o4)
    )
    d = np.minimum(
        np.minimum(
            _point_seg_dist_sq_vec(a1x, a1y, a2x, a2y, b2x, b2y),
            _point_seg_dist_sq_vec(b1x, b1y, a2x, a2y, b2x, b2y),
        ),
        np.minimum(
            _point_seg_dist_sq_vec(a2x, a2y, a1x, a1y, b1x, b1y),
            _point_seg_dist_sq_vec(b2x, b2y, a1x, a1y, b1x, b1y),
        ),
    )
    return np.where(touch, 0.0, d)
