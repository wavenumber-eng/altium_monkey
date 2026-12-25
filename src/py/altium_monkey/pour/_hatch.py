"""Hatched and outline-only (None) semantic polygon pour realization."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.geometry.base import BaseGeometry

from altium_monkey.altium_record_pcb__polygon import AltiumPcbPolygon

from ._outline import extract_polygons

_MIL_TO_NM = 25_400.0
_IU_TO_NM = 2.54
_SQRT2 = math.sqrt(2.0)


@dataclass(frozen=True, slots=True)
class HatchStroke:
    """One realized hatch or outline track stroke in board nanometres."""

    start_nm: tuple[float, float]
    end_nm: tuple[float, float]
    width_nm: float


@dataclass(frozen=True, slots=True)
class HatchPourOutput:
    """Realized hatch/outline strokes and their unioned copper polygons."""

    strokes: tuple[HatchStroke, ...]
    polygons_nm: tuple[Polygon, ...]


def realize_hatched_or_outline_pour(
    poly: AltiumPcbPolygon,
    usable_area: BaseGeometry,
) -> HatchPourOutput:
    """Generate clipped hatch grid and/or outline strokes for non-solid pours."""
    if usable_area.is_empty:
        return HatchPourOutput(strokes=(), polygons_nm=())

    hatch = str(getattr(poly, "hatch_style", "Solid") or "Solid").strip().lower()
    track_width = max(float(getattr(poly, "track_width_mils", 10.0)) * _MIL_TO_NM, _MIL_TO_NM)
    raw_grid = float(getattr(poly, "grid_size_mils", 20.0)) * _MIL_TO_NM
    grid_size = max(raw_grid, _MIL_TO_NM) if raw_grid > 1.0 else track_width
    min_len = max(float(getattr(poly, "min_prim_length_mils", 3.0)) * _MIL_TO_NM, 0.0)
    half_w = track_width * 0.5

    grid_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if hatch in {"90 degree", "90degree", "90degrees", "hatch90degrees", "hatched"}:
        grid_segments.extend(_clip_grid(usable_area, grid_size, 0.0))
        grid_segments.extend(_clip_grid(usable_area, grid_size, 90.0))
    elif hatch in {"45 degree", "45degree", "45degrees", "hatch45degrees"}:
        step_iu = max(1, round((grid_size / _IU_TO_NM) * _SQRT2))
        pitch_45 = (step_iu * _IU_TO_NM) / _SQRT2
        grid_segments.extend(_clip_grid(usable_area, pitch_45, 45.0))
        grid_segments.extend(_clip_grid(usable_area, pitch_45, 135.0))
    elif hatch == "vertical":
        grid_segments.extend(_clip_grid(usable_area, grid_size, 90.0))
    elif hatch == "horizontal":
        grid_segments.extend(_clip_grid(usable_area, grid_size, 0.0))

    strokes: list[HatchStroke] = []
    grid_kept: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for start, end in grid_segments:
        if math.hypot(end[0] - start[0], end[1] - start[1]) <= min_len:
            continue
        strokes.append(HatchStroke(start_nm=start, end_nm=end, width_nm=track_width))
        grid_kept.append((start, end))

    buffered: list[BaseGeometry] = []
    eff_hw = half_w / math.cos(math.pi / 32.0)
    if grid_kept:
        seg_arr = np.asarray(grid_kept, dtype=np.float64)
        lines_arr = shapely.linestrings(seg_arr)
        buf_arr = shapely.buffer(lines_arr, eff_hw, quad_segs=8)
        buffered.extend(np.asarray(buf_arr, dtype=object).ravel().tolist())

    if hatch in {
        "90 degree",
        "90degree",
        "90degrees",
        "hatch90degrees",
        "hatched",
        "45 degree",
        "45degree",
        "45degrees",
        "hatch45degrees",
        "vertical",
        "horizontal",
        "none",
    }:
        for chain in _kept_boundary_chains(usable_area, min_len):
            for i in range(len(chain) - 1):
                start, end = chain[i], chain[i + 1]
                if math.hypot(end[0] - start[0], end[1] - start[1]) <= 1.0:
                    continue
                strokes.append(HatchStroke(start_nm=start, end_nm=end, width_nm=track_width))
            buffered.append(
                LineString(chain).buffer(
                    eff_hw, quad_segs=8, cap_style="round", join_style="round"
                )
            )

    merged = extract_polygons(_spatial_union_geoms(buffered)) if buffered else []
    return HatchPourOutput(strokes=tuple(strokes), polygons_nm=tuple(merged))


def _spatial_union_geoms(geoms: list[BaseGeometry]) -> BaseGeometry:
    n = len(geoms)
    if n == 0:
        return Polygon()
    if n <= 512:
        return shapely.union_all(geoms)
    arr = np.asarray(geoms, dtype=object)
    bounds = shapely.bounds(arr)
    cx = 0.5 * (bounds[:, 0] + bounds[:, 2])
    cy = 0.5 * (bounds[:, 1] + bounds[:, 3])
    order = np.lexsort((cy, cx))
    sorted_arr = arr[order]
    chunks = [
        shapely.union_all(sorted_arr[start : start + 512])
        for start in range(0, n, 512)
    ]
    return shapely.union_all(chunks)


def _clip_grid(
    usable: BaseGeometry, pitch_nm: float, angle_deg: float
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    minx, miny, maxx, maxy = usable.bounds
    rad = math.radians(angle_deg)
    dx, dy = math.cos(rad), math.sin(rad)
    px, py = -dy, dx
    corners = [(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy)]
    u_vals = [x * dx + y * dy for x, y in corners]
    v_vals = [x * px + y * py for x, y in corners]
    u_min, u_max = min(u_vals) - pitch_nm, max(u_vals) + pitch_nm
    v_min, v_max = min(v_vals), max(v_vals)

    lines: list[tuple[tuple[float, float], tuple[float, float]]] = []
    v = math.floor(v_min / pitch_nm) * pitch_nm
    while v <= v_max + 1.0:
        lines.append(
            (
                (dx * u_min + px * v, dy * u_min + py * v),
                (dx * u_max + px * v, dy * u_max + py * v),
            )
        )
        v += pitch_nm
    if not lines:
        return []
    out: list[tuple[tuple[float, float], tuple[float, float]]] = []
    clipped = usable.intersection(MultiLineString(lines))
    _collect_line_segments(clipped, out)
    return out


def _collect_line_segments(
    geom: BaseGeometry,
    out: list[tuple[tuple[float, float], tuple[float, float]]],
) -> None:
    if geom.is_empty:
        return
    if isinstance(geom, LineString):
        coords = list(geom.coords)
        if len(coords) >= 2:
            out.append(
                (
                    (float(coords[0][0]), float(coords[0][1])),
                    (float(coords[-1][0]), float(coords[-1][1])),
                )
            )
        return
    for part in getattr(geom, "geoms", ()):
        _collect_line_segments(part, out)


_SMOOTH_COS_THRESHOLD = math.cos(math.radians(30.0))


def _kept_boundary_chains(
    usable: BaseGeometry,
    min_len_nm: float,
) -> list[list[tuple[float, float]]]:
    """Split boundary rings at sharp corners (>30 deg) and drop chains <= min_len_nm.

    Straight tracks shorter than `min_len_nm` are dropped while curved pad/via
    surround arcs (smooth chains of short facets) survive when their total arc
    length exceeds `min_len_nm`.
    """
    out: list[list[tuple[float, float]]] = []
    for poly in extract_polygons(usable):
        for ring in [poly.exterior, *poly.interiors]:
            pts = [(float(c[0]), float(c[1])) for c in ring.coords]
            if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1.0:
                pts.pop()
            n = len(pts)
            if n < 2:
                continue
            edges: list[tuple[tuple[float, float], tuple[float, float], float, float, float]] = []
            for i in range(n):
                a, b = pts[i], pts[(i + 1) % n]
                dx, dy = b[0] - a[0], b[1] - a[1]
                length = math.hypot(dx, dy)
                if length > 1.0:
                    edges.append((a, b, dx / length, dy / length, length))
            m = len(edges)
            if m == 0:
                continue
            sharp: list[int] = []
            for i in range(m):
                prev_e = edges[(i - 1) % m]
                curr_e = edges[i]
                dot = prev_e[2] * curr_e[2] + prev_e[3] * curr_e[3]
                if dot < _SMOOTH_COS_THRESHOLD:
                    sharp.append(i)
            if not sharp:
                total = sum(e[4] for e in edges)
                if total > min_len_nm:
                    chain = [e[0] for e in edges]
                    chain.append(edges[0][0])
                    out.append(chain)
                continue
            for si, start_idx in enumerate(sharp):
                end_idx = sharp[(si + 1) % len(sharp)]
                run: list[tuple[tuple[float, float], tuple[float, float], float, float, float]] = []
                idx = start_idx
                while True:
                    run.append(edges[idx])
                    idx = (idx + 1) % m
                    if idx == end_idx:
                        break
                if sum(e[4] for e in run) > min_len_nm:
                    chain = [run[0][0], *(e[1] for e in run)]
                    out.append(chain)
    return out
