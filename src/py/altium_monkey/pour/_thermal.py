"""Additive thermal relief spoke generation with Altium's 3-ray obstruction test."""

from __future__ import annotations

import math
from dataclasses import dataclass

import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from ._models import ReliefCandidate
from ._outline import extract_polygons


@dataclass(frozen=True, slots=True)
class ThermalSpokeResult:
    """Surviving thermal relief spokes and connected pad/via anchors."""

    spokes: tuple[Polygon, ...]
    connected_anchors: tuple[BaseGeometry, ...]
    spoke_counts: tuple[tuple[str, int], ...]


def generate_thermal_spokes(
    candidates: list[ReliefCandidate] | tuple[ReliefCandidate, ...],
    working_copper: BaseGeometry,
    foreign_clips: list[BaseGeometry] | tuple[BaseGeometry, ...],
    *,
    remove_narrow_necks: bool = False,
    allow_outer_only: bool = False,
) -> ThermalSpokeResult:
    """Generate surviving thermal relief spokes for all candidates on a pour."""
    if not candidates or working_copper.is_empty:
        return ThermalSpokeResult(spokes=(), connected_anchors=(), spoke_counts=())

    shapely.prepare(working_copper)
    non_empty_foreign = [g for g in foreign_clips if g is not None and not g.is_empty]
    foreign_tree = STRtree(non_empty_foreign) if non_empty_foreign else None
    spokes: list[Polygon] = []
    anchors: list[BaseGeometry] = []
    counts: list[tuple[str, int]] = []

    for cand in candidates:
        specs = _candidate_spoke_specs(cand)
        count = 0
        for origin, direction, start_dist, gap_dist in specs:
            spoke = _evaluate_one_spoke(
                cand=cand,
                origin=origin,
                direction=direction,
                start_dist=start_dist,
                gap_dist=gap_dist,
                working_copper=working_copper,
                foreign_clips=non_empty_foreign,
                foreign_tree=foreign_tree,
                remove_narrow_necks=remove_narrow_necks,
                allow_outer_only=allow_outer_only,
            )
            if spoke is not None:
                spokes.append(spoke)
                count += 1
        if count == 0:
            for origin, direction, start_dist, gap_dist in specs:
                spoke = _evaluate_clipped_fallback_spoke(
                    cand=cand,
                    origin=origin,
                    direction=direction,
                    start_dist=start_dist,
                    gap_dist=gap_dist,
                    working_copper=working_copper,
                    foreign_clips=non_empty_foreign,
                    foreign_tree=foreign_tree,
                    remove_narrow_necks=remove_narrow_necks,
                    allow_outer_only=allow_outer_only,
                )
                if spoke is not None:
                    spokes.append(spoke)
                    count += 1
        counts.append((cand.item_id, count))
        if count > 0:
            anchors.append(cand.geometry)

    return ThermalSpokeResult(
        spokes=tuple(spokes),
        connected_anchors=tuple(anchors),
        spoke_counts=tuple(counts),
    )


_SPOKE_COPPER_NUDGE_NM = 500.0
_SPOKE_INNER_CLIP_OVERLAP_NM = 2_000.0
_SPOKE_CLIP_AREA_RATIO_MIN = 0.9
_SPOKE_FALLBACK_AREA_RATIO_MIN = 0.35


def _candidate_spoke_specs(
    cand: ReliefCandidate,
) -> list[tuple[tuple[float, float], tuple[float, float], float, float]]:
    if cand.conductor_by_pad_edge and isinstance(cand.geometry, Polygon):
        coords = list(cand.geometry.exterior.coords)
        if len(coords) == 5:
            return _pad_edge_specs(coords[:4], cand)

    cx = float(cand.geometry.centroid.x)
    cy = float(cand.geometry.centroid.y)
    rot_rad = math.radians(cand.pad_rotation_deg)
    sin_r, cos_r = math.sin(rot_rad), math.cos(rot_rad)
    specs: list[tuple[tuple[float, float], tuple[float, float], float, float]] = []
    for (lx, ly), local_deg in _local_spoke_anchors_and_angles(cand):
        origin = (cx + lx * cos_r - ly * sin_r, cy + lx * sin_r + ly * cos_r)
        world_rad = math.radians(local_deg + cand.pad_rotation_deg)
        direction = (math.cos(world_rad), math.sin(world_rad))
        r_pad = _ray_exit_distance(cand.geometry, origin, direction)
        if r_pad is not None and r_pad > 0.0:
            specs.append((origin, direction, r_pad, cand.air_gap_nm))
    return specs


def _local_spoke_anchors_and_angles(
    cand: ReliefCandidate,
) -> list[tuple[tuple[float, float], float]]:
    n = max(1, min(4, cand.entries))
    is_45 = abs(cand.angle_deg - 45.0) < 1.0
    is_135 = abs(cand.angle_deg - 135.0) < 1.0
    if not (is_45 or is_135):
        return [((0.0, 0.0), deg) for deg in (0.0, 180.0, 90.0, 270.0)[:n]]
    tall_pad = (
        cand.is_pad
        and cand.pad_x_size_nm > 0.0
        and cand.pad_y_size_nm > 0.0
        and cand.pad_x_size_nm < cand.pad_y_size_nm
    )
    base_deg = 45.0 if (is_45 != tall_pad) else 135.0
    if cand.pad_x_size_nm > 0.0 and cand.pad_y_size_nm > 0.0:
        hx = 0.5 * cand.pad_x_size_nm
        hy = 0.5 * cand.pad_y_size_nm
        m = min(hx, hy)
        dx, dy = hx - m, hy - m
    else:
        dx, dy = 0.0, 0.0
    angles = (base_deg, base_deg + 180.0, base_deg + 90.0, base_deg + 270.0)[:n]
    specs: list[tuple[tuple[float, float], float]] = []
    for deg in angles:
        rad = math.radians(deg)
        sx = 1.0 if math.cos(rad) >= 0.0 else -1.0
        sy = 1.0 if math.sin(rad) >= 0.0 else -1.0
        specs.append(((sx * dx, sy * dy), deg))
    return specs


def _pad_edge_specs(
    corners: list[tuple[float, ...]],
    cand: ReliefCandidate,
) -> list[tuple[tuple[float, float], tuple[float, float], float, float]]:
    cx = float(cand.geometry.centroid.x)
    cy = float(cand.geometry.centroid.y)
    specs: list[tuple[tuple[float, float], tuple[float, float], float, float]] = []
    for i in range(4):
        ax, ay = float(corners[i][0]), float(corners[i][1])
        bx, by = float(corners[(i + 1) % 4][0]), float(corners[(i + 1) % 4][1])
        dx, dy = bx - ax, by - ay
        edge_len = math.hypot(dx, dy)
        if edge_len <= cand.conductor_width_nm * 0.5:
            continue
        nx, ny = dy / edge_len, -dx / edge_len
        mx, my = 0.5 * (ax + bx), 0.5 * (ay + by)
        if (mx - cx) * nx + (my - cy) * ny < 0.0:
            nx, ny = -nx, -ny
        if cand.enable_min_distance and cand.min_distance_nm > 1.0:
            usable = max(0.0, edge_len - cand.conductor_width_nm)
            count = max(1, int(math.floor(usable / cand.min_distance_nm)) + 1)
        else:
            count = 1
        for k in range(count):
            frac = (k + 1.0) / (count + 1.0)
            specs.append(((ax + dx * frac, ay + dy * frac), (nx, ny), 0.0, cand.air_gap_nm))
    return specs


def _three_ray_moat_exits(
    moat: BaseGeometry | None,
    origin: tuple[float, float],
    direction: tuple[float, float],
    perp: tuple[float, float],
    fallbacks: tuple[float, float, float],
    min_ts: tuple[float, float, float],
    half_w: float,
) -> tuple[float, float, float]:
    if moat is None or moat.is_empty:
        return fallbacks
    px, py = perp
    exits: list[float] = []
    for lat, fb, min_t in zip((0.0, half_w, -half_w), fallbacks, min_ts, strict=True):
        ray_origin = (origin[0] + px * lat, origin[1] + py * lat)
        t = _ray_exit_distance(moat, ray_origin, direction)
        exits.append(t if (t is not None and t >= min_t) else fb)
    return (exits[0], exits[1], exits[2])


def _spoke_moat_exits(
    cand: ReliefCandidate,
    origin: tuple[float, float],
    direction: tuple[float, float],
    perp: tuple[float, float],
    start_dist: float,
    gap_dist: float,
    half_w: float,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    inner_fb = start_dist + gap_dist
    inner_min = start_dist + gap_dist * 0.5
    inner_exits = _three_ray_moat_exits(
        cand.moat_geometry,
        origin,
        direction,
        perp,
        (inner_fb, inner_fb, inner_fb),
        (inner_min, inner_min, inner_min),
        half_w,
    )
    outer_exits = _three_ray_moat_exits(
        cand.outer_moat_geometry,
        origin,
        direction,
        perp,
        (inner_exits[0] + half_w, inner_exits[1] + half_w, inner_exits[2] + half_w),
        (
            inner_exits[0] + 2.0 * _SPOKE_COPPER_NUDGE_NM,
            inner_exits[1] + 2.0 * _SPOKE_COPPER_NUDGE_NM,
            inner_exits[2] + 2.0 * _SPOKE_COPPER_NUDGE_NM,
        ),
        half_w,
    )
    return inner_exits, outer_exits


def _finalize_spoke_poly(
    *,
    origin: tuple[float, float],
    direction: tuple[float, float],
    start_dist: float,
    half_w: float,
    inner_center: float,
    tips: list[float],
    tip_t: float,
    foreign_clips: list[BaseGeometry],
    foreign_tree: STRtree | None,
    min_area_ratio: float,
) -> Polygon | None:
    dx, dy = direction
    px, py = -dy, dx

    def _pt(t: float, s: float) -> tuple[float, float]:
        return (origin[0] + dx * t + px * s, origin[1] + dy * t + py * s)

    if start_dist > 0.0:
        t0 = 0.0
        base_t = max(start_dist - _SPOKE_COPPER_NUDGE_NM, start_dist * 0.5)
    else:
        inner_ov = max(10_000.0, min(half_w, 50_000.0))
        t0 = -inner_ov
        base_t = -inner_ov * 0.5

    spoke = Polygon([
        _pt(t0, -half_w),
        _pt(tips[2], -half_w),
        _pt(tips[0], 0.0),
        _pt(tips[1], half_w),
        _pt(t0, half_w),
    ])
    tip = Point(_pt(tip_t, 0.0))
    if foreign_tree is None:
        return spoke
    hit_indices = foreign_tree.query(spoke, predicate="intersects")
    if len(hit_indices) == 0:
        return spoke
    local_foreign = unary_union([foreign_clips[int(i)] for i in hit_indices])
    bridge = Polygon([
        _pt(start_dist, -half_w),
        _pt(inner_center, -half_w),
        _pt(inner_center, half_w),
        _pt(start_dist, half_w),
    ])
    if bridge.area > 10.0:
        kept_bridge = bridge.difference(local_foreign).area
        if kept_bridge / bridge.area < min_area_ratio:
            return None
    base_pt = Point(_pt(base_t, 0.0))
    edge_pt = (
        Point(_pt(start_dist + _SPOKE_COPPER_NUDGE_NM, 0.0))
        if start_dist > 0.0 and inner_center > start_dist + _SPOKE_COPPER_NUDGE_NM
        else None
    )
    clipped = [
        g
        for g in extract_polygons(spoke.difference(local_foreign))
        if g.area > 10.0
        and (g.contains(base_pt) or (edge_pt is not None and g.contains(edge_pt)))
        and g.contains(tip)
    ]
    return max(clipped, key=lambda g: g.area) if clipped else None


def _sample_dual_radius(
    origin: tuple[float, float],
    direction: tuple[float, float],
    perp: tuple[float, float],
    half_w: float,
    inner_exits: tuple[float, float, float],
    outer_exits: tuple[float, float, float],
    working_copper: BaseGeometry,
) -> tuple[list[bool], list[bool]]:
    dx, dy = direction
    px, py = perp
    in_inner: list[bool] = []
    in_outer: list[bool] = []
    for lat, t_in, t_out in zip((0.0, half_w, -half_w), inner_exits, outer_exits, strict=True):
        in_inner.append(
            working_copper.contains(
                Point(
                    origin[0] + dx * (t_in + _SPOKE_COPPER_NUDGE_NM) + px * lat,
                    origin[1] + dy * (t_in + _SPOKE_COPPER_NUDGE_NM) + py * lat,
                )
            )
        )
        in_outer.append(
            working_copper.contains(
                Point(
                    origin[0] + dx * (t_out - _SPOKE_COPPER_NUDGE_NM) + px * lat,
                    origin[1] + dy * (t_out - _SPOKE_COPPER_NUDGE_NM) + py * lat,
                )
            )
        )
    return in_inner, in_outer


def _evaluate_one_spoke(
    *,
    cand: ReliefCandidate,
    origin: tuple[float, float],
    direction: tuple[float, float],
    start_dist: float,
    gap_dist: float,
    working_copper: BaseGeometry,
    foreign_clips: list[BaseGeometry],
    foreign_tree: STRtree | None,
    remove_narrow_necks: bool,
    allow_outer_only: bool = False,
) -> Polygon | None:
    half_w = cand.conductor_width_nm * 0.5
    if half_w <= 1.0 or gap_dist < 0.0:
        return None
    dx, dy = direction
    perp = (-dy, dx)
    inner_exits, outer_exits = _spoke_moat_exits(
        cand, origin, direction, perp, start_dist, gap_dist, half_w
    )
    if foreign_tree is not None:
        for lat, t_end in zip((0.0, half_w, -half_w), inner_exits, strict=True):
            t_ray0 = (
                start_dist + _SPOKE_COPPER_NUDGE_NM
                if t_end > start_dist + _SPOKE_COPPER_NUDGE_NM
                else start_dist
            )
            p0 = (origin[0] + dx * t_ray0 + perp[0] * lat, origin[1] + dy * t_ray0 + perp[1] * lat)
            p1 = (origin[0] + dx * t_end + perp[0] * lat, origin[1] + dy * t_end + perp[1] * lat)
            if len(foreign_tree.query(LineString([p0, p1]), predicate="intersects")) > 0:
                return None
    in_inner, in_outer = _sample_dual_radius(
        origin, direction, perp, half_w, inner_exits, outer_exits, working_copper
    )
    allow_outer = remove_narrow_necks or allow_outer_only
    if not any(in_inner) and not (allow_outer_only and all(in_outer)):
        return None
    if not in_inner[0] and not (allow_outer and in_outer[0]):
        return None
    use_inner_clip = in_inner[0] and not in_outer[0]
    for side_idx in (1, 2):
        if in_inner[side_idx]:
            if in_inner[0] and not in_outer[side_idx]:
                use_inner_clip = True
        elif not (allow_outer and in_outer[side_idx]):
            return None
    tips = [
        inner_exits[i] + _SPOKE_INNER_CLIP_OVERLAP_NM
        if (use_inner_clip and in_inner[i])
        else outer_exits[i]
        for i in range(3)
    ]
    tip_t = (
        inner_exits[0] + _SPOKE_COPPER_NUDGE_NM
        if in_inner[0]
        else outer_exits[0] - _SPOKE_COPPER_NUDGE_NM
    )
    return _finalize_spoke_poly(
        origin=origin,
        direction=direction,
        start_dist=start_dist,
        half_w=half_w,
        inner_center=inner_exits[0],
        tips=tips,
        tip_t=tip_t,
        foreign_clips=foreign_clips,
        foreign_tree=foreign_tree,
        min_area_ratio=_SPOKE_CLIP_AREA_RATIO_MIN,
    )


def _fallback_spoke_tips(
    in_inner: list[bool],
    in_outer: list[bool],
    inner_exits: tuple[float, float, float],
    outer_exits: tuple[float, float, float],
    allow_outer: bool,
) -> tuple[list[float], float] | None:
    if not (in_inner[0] or (allow_outer and in_outer[0])):
        return None
    side_ok = (
        in_inner[1]
        or (allow_outer and in_outer[1])
        or in_inner[2]
        or (allow_outer and in_outer[2])
    )
    if not side_ok:
        return None
    use_inner_clip = in_inner[0] and (
        not in_outer[0]
        or (in_inner[1] and not in_outer[1])
        or (in_inner[2] and not in_outer[2])
    )
    tips = [
        inner_exits[i] + _SPOKE_INNER_CLIP_OVERLAP_NM if use_inner_clip else outer_exits[i]
        for i in range(3)
    ]
    tip_t = (
        inner_exits[0] + _SPOKE_COPPER_NUDGE_NM
        if in_inner[0]
        else outer_exits[0] - _SPOKE_COPPER_NUDGE_NM
    )
    return tips, tip_t


def _evaluate_clipped_fallback_spoke(
    *,
    cand: ReliefCandidate,
    origin: tuple[float, float],
    direction: tuple[float, float],
    start_dist: float,
    gap_dist: float,
    working_copper: BaseGeometry,
    foreign_clips: list[BaseGeometry],
    foreign_tree: STRtree | None,
    remove_narrow_necks: bool,
    allow_outer_only: bool = False,
) -> Polygon | None:
    half_w = cand.conductor_width_nm * 0.5
    if half_w <= 1.0 or gap_dist < 0.0:
        return None
    dx, dy = direction
    perp = (-dy, dx)
    inner_exits, outer_exits = _spoke_moat_exits(
        cand, origin, direction, perp, start_dist, gap_dist, half_w
    )
    if foreign_tree is not None:
        t_ray0 = (
            start_dist + _SPOKE_COPPER_NUDGE_NM
            if inner_exits[0] > start_dist + _SPOKE_COPPER_NUDGE_NM
            else start_dist
        )
        ray = LineString([
            (origin[0] + dx * t_ray0, origin[1] + dy * t_ray0),
            (origin[0] + dx * inner_exits[0], origin[1] + dy * inner_exits[0]),
        ])
        if len(foreign_tree.query(ray, predicate="intersects")) > 0:
            return None
    in_inner, in_outer = _sample_dual_radius(
        origin, direction, perp, half_w, inner_exits, outer_exits, working_copper
    )
    resolved = _fallback_spoke_tips(
        in_inner, in_outer, inner_exits, outer_exits, remove_narrow_necks or allow_outer_only
    )
    if resolved is None:
        return None
    tips, tip_t = resolved
    return _finalize_spoke_poly(
        origin=origin,
        direction=direction,
        start_dist=start_dist,
        half_w=half_w,
        inner_center=inner_exits[0],
        tips=tips,
        tip_t=tip_t,
        foreign_clips=foreign_clips,
        foreign_tree=foreign_tree,
        min_area_ratio=_SPOKE_FALLBACK_AREA_RATIO_MIN,
    )


def _ray_exit_distance(
    geom: BaseGeometry,
    origin: tuple[float, float],
    direction: tuple[float, float],
) -> float | None:
    minx, miny, maxx, maxy = geom.bounds
    far = math.hypot(maxx - minx, maxy - miny) + 10_000.0
    dx, dy = direction
    ray = LineString([origin, (origin[0] + dx * far, origin[1] + dy * far)])
    inter = geom.intersection(ray)
    if inter.is_empty:
        return None
    best = 0.0
    for part in getattr(inter, "geoms", [inter]):
        for coord in getattr(part, "coords", ()):
            t = (float(coord[0]) - origin[0]) * dx + (float(coord[1]) - origin[1]) * dy
            if t > best:
                best = t
    return best if best > 0.0 else None
