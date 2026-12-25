"""Semantic solid polygon pour engine in Python (Shapely-backed)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
import math
import re
from typing import TYPE_CHECKING, Any, Literal

from msgspec import UNSET
import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from altium_monkey.altium_pcb_rule import AltiumClearanceRule
from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold
from altium_monkey.altium_record_pcb__polygon import AltiumPcbPolygon
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.drc._creepage import _aabb_intersects as _bounds_intersect
from altium_monkey.drc._evaluators import _clearance_for_pair_nm
from altium_monkey.drc._scene import (
    ClearanceObjectKind,
    DrcCopperItem,
    DrcLayerScene,
    DrcScene,
    _drc_shape_polygon as shape_polygon,
)
from altium_monkey.fab import Fab
from altium_monkey.fab.geometry.placed import shape_from_geometry
from altium_monkey.fab.view.resolved_inputs import (
    _clearance_generic_source_units,
    _clearance_object_pairs,
    _mode2_full_stack_land_row,
)
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingBinaryRuleQuery,
    ManufacturingRuleQuery,
    PcbRuleResolutionError,
    select_manufacturing_binary_rule,
    select_manufacturing_rule,
)
from altium_monkey.geom.generated import GeomAffine2D

from ._hatch import realize_hatched_or_outline_pour
from ._neck import remove_narrow_necks_3pass
from ._models import (
    ConnectStyleKind,
    PourDiagnostic,
    PourOptions,
    PourResult,
    RealizedPolygon,
    ReliefCandidate,
)
from ._outline import (
    KeepoutObstacle,
    collect_copper_keepouts,
    collect_polygon_cutouts,
    decode_polygon_outline,
    extract_polygons,
    is_active_signal_pour,
    resolve_polygon_layer_keys,
    resolve_polygon_layer_keys_from_lookup,
)
from ._thermal import generate_thermal_spokes

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

_IU_TO_NM = 2.54
_SQ_IU_TO_NM2 = _IU_TO_NM * _IU_TO_NM
_MIL_TO_NM = 25_400.0
_DEFAULT_CLEARANCE_NM = 10.0 * _MIL_TO_NM
_DEFAULT_RELIEF_AIR_GAP_NM = 10.0 * _MIL_TO_NM
_DEFAULT_RELIEF_WIDTH_NM = 10.0 * _MIL_TO_NM
_MIN_ARC_RESOLUTION_NM = 100.0 * _IU_TO_NM
_MIN_CIRCLE_SEGS = 8
_MAX_CIRCLE_SEGS = 512


def circumscribed_circle_params(
    radius_nm: float, arc_resolution_nm: float, circumscribe: bool
) -> tuple[int, float]:
    """Segment count (multiple of 8, min 8) and outer radius for classic pours."""
    tol = max(arc_resolution_nm, _MIN_ARC_RESOLUTION_NM)
    if radius_nm <= 1.0 or tol >= radius_nm:
        dtheta_deg = 90.0
    else:
        ratio = max(-1.0, min(1.0, radius_nm / (radius_nm + tol)))
        dtheta_deg = (360.0 / math.pi) * math.acos(ratio)
    k = max(1, int(math.ceil(45.0 / max(dtheta_deg, 1e-6))))
    count = max(_MIN_CIRCLE_SEGS, min(_MAX_CIRCLE_SEGS, 8 * k))
    out_r = radius_nm / math.cos(math.pi / count) if circumscribe else radius_nm
    return count, out_r


def _pour_tangent_arc(
    cx: float,
    cy: float,
    radius: float,
    start_rad: float,
    sweep_rad: float,
    count: int,
    circumscribe: bool,
) -> list[tuple[float, float]]:
    steps = max(2, int(math.ceil((abs(sweep_rad) / (2.0 * math.pi)) * count)))
    step = sweep_rad / steps
    if not circumscribe:
        return [
            (
                cx + radius * math.cos(start_rad + step * i),
                cy + radius * math.sin(start_rad + step * i),
            )
            for i in range(steps + 1)
        ]
    pt_r = radius / math.cos(0.5 * step)
    pts: list[tuple[float, float]] = [
        (cx + radius * math.cos(start_rad), cy + radius * math.sin(start_rad))
    ]
    for i in range(steps):
        ang = start_rad + (i + 0.5) * step
        pts.append((cx + pt_r * math.cos(ang), cy + pt_r * math.sin(ang)))
    end_rad = start_rad + sweep_rad
    pts.append((cx + radius * math.cos(end_rad), cy + radius * math.sin(end_rad)))
    return pts


def _extract_rect_corners(geom: Polygon) -> list[tuple[float, float]] | None:
    if geom.interiors:
        return None
    coords = [(float(x), float(y)) for x, y in geom.exterior.coords[:-1]]
    if len(coords) != 4:
        return None
    # Verify near-90-degree corners (true rectangle, matching Rust DrcGeometry::Rect).
    for i in range(4):
        p0, p1, p2 = coords[(i - 1) % 4], coords[i], coords[(i + 1) % 4]
        v1 = (p0[0] - p1[0], p0[1] - p1[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1 = math.hypot(*v1)
        l2 = math.hypot(*v2)
        if l1 <= 1.0 or l2 <= 1.0:
            return None
        if abs((v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)) > 1e-3:
            return None
    signed2 = sum(
        coords[i][0] * coords[(i + 1) % 4][1] - coords[(i + 1) % 4][0] * coords[i][1]
        for i in range(4)
    )
    if signed2 < 0.0:
        coords.reverse()
    return coords


def _pour_rect(
    corners: list[tuple[float, float]],
    gap: float,
    arc_resolution_nm: float,
    circumscribe: bool,
) -> Polygon:
    count, _ = circumscribed_circle_params(gap, arc_resolution_nm, circumscribe)
    ring: list[tuple[float, float]] = []
    for i in range(4):
        prev_pt = corners[(i - 1) % 4]
        curr_pt = corners[i]
        next_pt = corners[(i + 1) % 4]
        dx1, dy1 = curr_pt[0] - prev_pt[0], curr_pt[1] - prev_pt[1]
        l1 = max(math.hypot(dx1, dy1), 1.0)
        n_in = (dy1 / l1, -dx1 / l1)
        dx2, dy2 = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]
        l2 = max(math.hypot(dx2, dy2), 1.0)
        n_out = (dy2 / l2, -dx2 / l2)
        start = math.atan2(n_in[1], n_in[0])
        sweep = math.atan2(n_out[1], n_out[0]) - start
        while sweep <= 0.0:
            sweep += 2.0 * math.pi
        ring.extend(
            _pour_tangent_arc(
                curr_pt[0], curr_pt[1], gap, start, sweep, count, circumscribe
            )
        )
    return Polygon(ring)


def _pour_rect_sharp(
    corners: list[tuple[float, float]],
    gap: float,
) -> Polygon:
    ring: list[tuple[float, float]] = []
    for i in range(4):
        prev_pt = corners[(i - 1) % 4]
        curr_pt = corners[i]
        next_pt = corners[(i + 1) % 4]
        dx1, dy1 = curr_pt[0] - prev_pt[0], curr_pt[1] - prev_pt[1]
        l1 = max(math.hypot(dx1, dy1), 1.0)
        n_in = (dy1 / l1, -dx1 / l1)
        dx2, dy2 = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]
        l2 = max(math.hypot(dx2, dy2), 1.0)
        n_out = (dy2 / l2, -dx2 / l2)
        ring.append(
            (
                curr_pt[0] + gap * (n_in[0] + n_out[0]),
                curr_pt[1] + gap * (n_in[1] + n_out[1]),
            )
        )
    return Polygon(ring)


def _grow_for_pour(
    geom: BaseGeometry,
    gap_nm: float,
    arc_resolution_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool = True,
    *,
    sharp_rect: bool = False,
    octagon_circle: bool = False,
) -> BaseGeometry:
    gap = max(0.0, gap_nm)
    if (
        (circumscribe or octagon_circle)
        and isinstance(geom, Polygon)
        and not geom.is_empty
        and geom.length > 1.0
    ):
        circularity = 4.0 * math.pi * geom.area / (geom.length * geom.length)
        if circularity > 0.992:
            bx0, by0, bx1, by1 = geom.bounds
            r_geom = 0.25 * ((bx1 - bx0) + (by1 - by0))
            r_eff = r_geom + gap
            if r_eff <= 0.0:
                return Polygon()
            if octagon_circle:
                count = 8
                pt_r = r_eff / math.cos(math.pi / 8.0)
                phase = math.pi / 8.0
            else:
                count, pt_r = circumscribed_circle_params(
                    r_eff, arc_resolution_nm, True
                )
                phase = (
                    0.5 * ((2.0 * math.pi) / count) if optimal_void_rotation else 0.0
                )
            cx, cy = geom.centroid.x, geom.centroid.y
            step = (2.0 * math.pi) / count
            pts = [
                (
                    cx + pt_r * math.cos(phase + i * step),
                    cy + pt_r * math.sin(phase + i * step),
                )
                for i in range(count)
            ]
            return Polygon(pts)
        if circumscribe and gap > 0.0:
            rect = _extract_rect_corners(geom)
            if rect is not None:
                if sharp_rect:
                    return _pour_rect_sharp(rect, gap)
                return _pour_rect(rect, gap, arc_resolution_nm, True)
    if not geom.is_valid:
        geom = shapely.make_valid(geom)
    if gap <= 0.0:
        return geom
    if circumscribe and isinstance(geom, LineString) and len(geom.coords) == 2:
        (x0, y0), (x1, y1) = (
            (float(geom.coords[0][0]), float(geom.coords[0][1])),
            (float(geom.coords[1][0]), float(geom.coords[1][1])),
        )
        if math.hypot(x1 - x0, y1 - y0) > 1.0:
            count, _ = circumscribed_circle_params(gap, arc_resolution_nm, True)
            ang = math.atan2(y1 - y0, x1 - x0)
            pts = _pour_tangent_arc(
                x1, y1, gap, ang - math.pi * 0.5, math.pi, count, True
            )
            pts.extend(
                _pour_tangent_arc(
                    x0, y0, gap, ang + math.pi * 0.5, math.pi, count, True
                )
            )
            return Polygon(pts)
    count, _ = circumscribed_circle_params(gap, arc_resolution_nm, circumscribe)
    qsegs = max(16, count // 4)
    step = math.pi / (2.0 * qsegs)
    eff_gap = gap / math.cos(step)
    if geom.geom_type in {"LineString", "LinearRing", "MultiLineString"}:
        eff_gap += 50.0
    return geom.buffer(eff_gap, quad_segs=qsegs)


def _grow_arc_spec_for_pour(
    arc: object,
    gap_nm: float,
    arc_resolution_nm: float,
    circumscribe: bool,
) -> BaseGeometry:
    cx = float(getattr(arc, "cx"))
    cy = float(getattr(arc, "cy"))
    r = float(getattr(arc, "radius"))
    start = float(getattr(arc, "start"))
    sweep = float(getattr(arc, "sweep"))
    half_w = float(getattr(arc, "half_width"))
    gap = max(0.0, gap_nm)
    eff_hw = half_w + gap + (500.0 if gap > 0.0 else 0.0)
    if r <= 500.0:
        steps = 16
    else:
        step = min(2.0 * math.acos(1.0 - 500.0 / r), math.tau / 8.0)
        steps = max(4, min(256, math.ceil(abs(sweep) / step)))
    pts = [
        (
            cx + r * math.cos(start + sweep * (i / steps)),
            cy + r * math.sin(start + sweep * (i / steps)),
        )
        for i in range(steps + 1)
    ]
    count, _ = circumscribed_circle_params(eff_hw, arc_resolution_nm, circumscribe)
    qsegs = max(8, count // 4)
    buf_r = eff_hw / math.cos(math.pi / (4.0 * qsegs))
    return LineString(pts).buffer(
        buf_r, quad_segs=qsegs, cap_style="round", join_style="round"
    )


def _grow_item_for_pour(
    item: DrcCopperItem,
    gap_nm: float,
    arc_resolution_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool = True,
    *,
    sharp_rect: bool = False,
    octagon_circle: bool = False,
) -> BaseGeometry:
    if item.arc_spec is not None and max(0.0, gap_nm) > 0.0:
        return _grow_arc_spec_for_pour(
            item.arc_spec, gap_nm, arc_resolution_nm, circumscribe
        )
    if circumscribe and item.seg_spec is not None:
        seg = item.seg_spec
        total_r = max(0.0, seg.half_width + max(0.0, gap_nm))
        if math.hypot(seg.x1 - seg.x0, seg.y1 - seg.y0) > 1.0:
            return _grow_for_pour(
                LineString([(seg.x0, seg.y0), (seg.x1, seg.y1)]),
                total_r,
                arc_resolution_nm,
                True,
                optimal_void_rotation,
            )
    return _grow_for_pour(
        item.geometry,
        gap_nm,
        arc_resolution_nm,
        circumscribe,
        optimal_void_rotation,
        sharp_rect=sharp_rect,
        octagon_circle=octagon_circle,
    )


def _rotated_text_antipad_nm(
    geoms: list[BaseGeometry],
    rotation_deg: float,
    clearance_nm: float,
) -> Polygon | None:
    rad = math.radians(rotation_deg)
    sin_r, cos_r = math.sin(rad), math.cos(rad)
    min_u = float("inf")
    max_u = float("-inf")
    min_v = float("inf")
    max_v = float("-inf")

    def _visit_coords(coords: Any) -> None:
        nonlocal min_u, max_u, min_v, max_v
        for pt in coords:
            x, y = float(pt[0]), float(pt[1])
            u = x * cos_r + y * sin_r
            v = -x * sin_r + y * cos_r
            if u < min_u:
                min_u = u
            if u > max_u:
                max_u = u
            if v < min_v:
                min_v = v
            if v > max_v:
                max_v = v

    def _visit_geom(g: BaseGeometry) -> None:
        if g.is_empty:
            return
        if isinstance(g, Polygon):
            _visit_coords(g.exterior.coords)
        elif isinstance(g, LineString):
            _visit_coords(g.coords)
        elif (sub_geoms := getattr(g, "geoms", None)) is not None:
            for part in sub_geoms:
                _visit_geom(part)
        elif (coords := getattr(g, "coords", None)) is not None:
            _visit_coords(coords)

    for geom in geoms:
        _visit_geom(geom)
    if not (math.isfinite(min_u) and math.isfinite(min_v)):
        return None
    gap = max(0.0, clearance_nm)
    u0, u1 = min_u - gap, max_u + gap
    v0, v1 = min_v - gap, max_v + gap
    if u1 <= u0 or v1 <= v0:
        return None
    corners = [
        (u * cos_r - v * sin_r, u * sin_r + v * cos_r)
        for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
    ]
    return Polygon(corners)


def _text_group_key(item: DrcCopperItem) -> tuple[str, int | str]:
    if item.source is not None and item.source[0] == "text":
        return ("source", item.source[1])
    return ("id", item.id)


@dataclass(frozen=True, slots=True)
class _PriorPour:
    polygon_index: int
    net: str | None
    net_index: int | None
    rule_query: ManufacturingRuleQuery
    geometry: BaseGeometry
    bounds: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class _ConnectDecision:
    style: ConnectStyleKind
    air_gap_nm: float = _DEFAULT_RELIEF_AIR_GAP_NM
    conductor_width_nm: float = _DEFAULT_RELIEF_WIDTH_NM
    entries: int = 4
    angle_deg: float = 90.0
    conductor_by_pad_edge: bool = False
    min_distance_nm: float = 0.0
    enable_min_distance: bool = False
    use_custom_relief: bool = False


def _disjoint_geometry(polys: Sequence[Polygon]) -> BaseGeometry:
    if not polys:
        return Polygon()
    if len(polys) == 1:
        return polys[0]
    return MultiPolygon(polys)


def _merge_spokes_into_copper(
    copper_geom: BaseGeometry, spokes: Sequence[BaseGeometry]
) -> BaseGeometry:
    if not spokes or copper_geom.is_empty:
        return copper_geom
    spokes_u = _spatial_union(spokes)
    if spokes_u.is_empty:
        return copper_geom
    islands = extract_polygons(copper_geom)
    if len(islands) <= 1:
        return copper_geom.union(spokes_u)
    spoke_arr = np.asarray(spokes, dtype=object)
    spoke_tree = STRtree(spoke_arr)
    untouched: list[Polygon] = []
    touched_geoms: list[BaseGeometry] = []
    for isl in islands:
        if spoke_tree.query(isl, predicate="intersects").size == 0:
            untouched.append(isl)
        else:
            touched_geoms.append(isl)
    if not touched_geoms:
        return _disjoint_geometry([*untouched, *extract_polygons(spokes_u)])
    merged_touched = _disjoint_geometry(
        [p for g in touched_geoms for p in extract_polygons(g)]
    ).union(spokes_u)
    return _disjoint_geometry([*untouched, *extract_polygons(merged_touched)])


def _spread_bits_u32(v: np.ndarray) -> np.ndarray:
    x = v & np.uint32(0xFFFF)
    x = (x | (x << np.uint32(8))) & np.uint32(0x00FF00FF)
    x = (x | (x << np.uint32(4))) & np.uint32(0x0F0F0F0F)
    x = (x | (x << np.uint32(2))) & np.uint32(0x33333333)
    return (x | (x << np.uint32(1))) & np.uint32(0x55555555)


def _spatial_union(geoms: Sequence[BaseGeometry]) -> BaseGeometry:
    n = len(geoms)
    if n == 0:
        return Polygon()
    if n <= 256:
        return shapely.union_all(geoms)
    arr = np.asarray(geoms, dtype=object)
    bounds = shapely.bounds(arr)
    cx = 0.5 * (bounds[:, 0] + bounds[:, 2])
    cy = 0.5 * (bounds[:, 1] + bounds[:, 3])
    gx0 = float(np.nanmin(cx))
    gx1 = float(np.nanmax(cx))
    gy0 = float(np.nanmin(cy))
    gy1 = float(np.nanmax(cy))
    qx = np.clip((cx - gx0) / max(gx1 - gx0, 1.0) * 65_535.0, 0.0, 65_535.0).astype(
        np.uint32
    )
    qy = np.clip((cy - gy0) / max(gy1 - gy0, 1.0) * 65_535.0, 0.0, 65_535.0).astype(
        np.uint32
    )
    codes = _spread_bits_u32(qx) | (_spread_bits_u32(qy) << np.uint32(1))
    order = np.argsort(codes, kind="mergesort")
    sorted_arr = arr[order]
    chunks = [
        shapely.union_all(sorted_arr[start : start + 256]) for start in range(0, n, 256)
    ]
    return shapely.union_all(chunks)


def _pre_cull_unreachable_islands(
    islands: list[Polygon],
    anchors: Sequence[BaseGeometry],
    reliefs: Sequence[ReliefCandidate],
) -> list[Polygon]:
    """Conservatively drop islands whose AABB cannot reach any anchor or thermal spoke."""
    if not islands:
        return []
    reach_boxes: list[BaseGeometry] = []
    for g in anchors:
        if g is not None and not g.is_empty:
            x0, y0, x1, y1 = g.bounds
            reach_boxes.append(
                box(x0 - 1_000.0, y0 - 1_000.0, x1 + 1_000.0, y1 + 1_000.0)
            )
    for r in reliefs:
        ref = (
            r.outer_moat_geometry
            if (
                r.outer_moat_geometry is not None and not r.outer_moat_geometry.is_empty
            )
            else r.geometry
        )
        if ref is not None and not ref.is_empty:
            pad = max(r.conductor_width_nm, r.air_gap_nm, 50_000.0) + 50_000.0
            x0, y0, x1, y1 = ref.bounds
            reach_boxes.append(box(x0 - pad, y0 - pad, x1 + pad, y1 + pad))
    if not reach_boxes:
        return []
    tree = STRtree(reach_boxes)
    isl_boxes = shapely.box(
        *np.asarray([p.bounds for p in islands], dtype=np.float64).T
    )
    hits = tree.query(isl_boxes)
    if hits.shape[1] == 0:
        return []
    keep_idx = np.unique(hits[0]).tolist()
    return [islands[i] for i in keep_idx]


def _pre_cull_before_necks(
    working: BaseGeometry,
    thr_nm2: float,
    remove_dead: bool,
    anchors: Sequence[BaseGeometry],
    reliefs: Sequence[ReliefCandidate],
) -> BaseGeometry:
    """Prune islands guaranteed to be removed after narrow-neck erosion."""
    if working.is_empty or (thr_nm2 <= 0.0 and not remove_dead):
        return working
    pre_islands = extract_polygons(working)
    if thr_nm2 > 0.0 and pre_islands:
        pre_islands = [
            isl for isl in pre_islands if Polygon(isl.exterior).area >= thr_nm2
        ]
    if remove_dead and pre_islands:
        pre_islands = _pre_cull_unreachable_islands(pre_islands, anchors, reliefs)
    return _disjoint_geometry(pre_islands)


def _filter_live_islands(
    islands: list[Polygon], all_anchors: list[BaseGeometry]
) -> list[Polygon]:
    if not islands or not all_anchors:
        return []
    anchor_tree = STRtree(all_anchors)
    kept: list[Polygon] = []
    for isl in islands:
        hit_idxs = anchor_tree.query(isl, predicate="intersects")
        if hit_idxs.size == 0:
            continue
        total_overlap = 0.0
        alive = False
        hits: list[BaseGeometry] = []
        for idx in hit_idxs.tolist():
            anc = all_anchors[idx]
            ov = isl.intersection(anc).area
            if ov > 1.0:
                alive = True
                break
            if ov > 0.0:
                total_overlap += ov
                hits.append(anc)
        if not alive and total_overlap > 1.0:
            alive = isl.intersection(unary_union(hits)).area > 1.0
        if alive:
            kept.append(isl)
    return kept


def _index_layer_text_groups(
    layer: DrcLayerScene,
) -> dict[tuple[str, int | str], list[DrcCopperItem]]:
    groups: dict[tuple[str, int | str], list[DrcCopperItem]] = {}
    for item in layer.copper:
        if item.clearance_obj == "Text":
            groups.setdefault(_text_group_key(item), []).append(item)
    return groups


def repour_with_scene(
    pcbdoc: AltiumPcbDoc,
    view: object,
    scene: DrcScene,
    options: PourOptions | None = None,
) -> PourResult:
    """Repour active (or selected) signal-layer polygons using an existing `DrcScene`."""
    opts = options or PourOptions()
    order = _sorted_active_polygon_indices(pcbdoc, opts.polygon_indices)
    if not order:
        return PourResult()
    target_set = set(order)
    board_outer, board_cutouts = _board_profile_polygons(view)
    board_cutouts_union = unary_union(board_cutouts) if board_cutouts else None
    layer_domains = _collect_rigid_flex_layer_domains(view, scene)
    polygon_authority = _deduplicated_polygon_authority(pcbdoc)
    cutouts_by_layer = collect_polygon_cutouts(pcbdoc, scene)
    keepouts_by_layer = collect_copper_keepouts(pcbdoc, scene)
    text_groups_by_layer = {
        layer.key: _index_layer_text_groups(layer)
        for layer in scene.layers
        if layer.copper and not layer.is_plane
    }
    cutout_trees = {k: STRtree(v) for k, v in cutouts_by_layer.items() if len(v) > 16}
    keepout_trees = {
        k: STRtree([ko.geometry for ko in v])
        for k, v in keepouts_by_layer.items()
        if len(v) > 16
    }
    search_margin_nm = _max_pour_clearance_nm(pcbdoc)
    layer_by_key = {lyr.key: lyr for lyr in scene.layers}

    resolved_jobs: list[tuple[int, list[str]]] = []
    remaining_on_layer: dict[str, int] = {}
    for poly_idx in order:
        poly = pcbdoc.polygons[poly_idx]
        layer_keys = resolve_polygon_layer_keys(poly, scene)
        for key in layer_keys:
            remaining_on_layer[key] = remaining_on_layer.get(key, 0) + 1
        resolved_jobs.append((poly_idx, layer_keys))

    prior_by_layer: dict[str, list[_PriorPour]] = {}
    realized_list: list[RealizedPolygon] = []
    diagnostics: list[PourDiagnostic] = []

    for poly_idx, layer_keys in resolved_jobs:
        poly = pcbdoc.polygons[poly_idx]
        if not layer_keys:
            diagnostics.append(
                PourDiagnostic(
                    polygon_index=poly_idx,
                    polygon_name=poly.name,
                    code="unresolved_polygon_layer",
                    message=f"polygon {poly.name!r} targets no active conductor layer",
                )
            )
            continue
        for key in layer_keys:
            remaining_on_layer[key] = max(0, remaining_on_layer.get(key, 1) - 1)
            has_later_on_layer = remaining_on_layer.get(key, 0) > 0
            layer = layer_by_key.get(key)
            if layer is None:
                continue
            realized = _pour_one_on_layer(
                pcbdoc=pcbdoc,
                scene=scene,
                poly_idx=poly_idx,
                poly=poly,
                layer=layer,
                board_outer=board_outer,
                board_cutouts_union=board_cutouts_union,
                layer_domain=layer_domains.get(key),
                polygon_authority=polygon_authority,
                cutouts=cutouts_by_layer.get(key, ()),
                cutout_tree=cutout_trees.get(key),
                keepouts=keepouts_by_layer.get(key, ()),
                keepout_tree=keepout_trees.get(key),
                text_groups=text_groups_by_layer.get(key),
                prior_pours=prior_by_layer.get(key, ()),
                target_set=target_set,
                search_margin_nm=search_margin_nm,
                options=opts,
                diagnostics=diagnostics,
            )
            if has_later_on_layer and realized.polygons_nm:
                geom = _disjoint_geometry(realized.polygons_nm)
                q = _build_pour_copper_query(pcbdoc, scene, poly_idx, poly, layer)
                prior_by_layer.setdefault(key, []).append(
                    _PriorPour(
                        polygon_index=poly_idx,
                        net=realized.net,
                        net_index=_poly_net_index(pcbdoc, poly),
                        rule_query=q,
                        geometry=geom,
                        bounds=(
                            float(geom.bounds[0]),
                            float(geom.bounds[1]),
                            float(geom.bounds[2]),
                            float(geom.bounds[3]),
                        ),
                    )
                )
            realized_list.append(realized)

    return PourResult(
        polygons=tuple(realized_list),
        diagnostics=tuple(diagnostics),
    )


def _finalize_repour_query(
    lookup: Any,
    has_rooms: bool,
    base: ManufacturingRuleQuery,
    bounds_nm: tuple[float, float, float, float],
) -> ManufacturingRuleQuery:
    bmils = (
        bounds_nm[0] / 25_400.0,
        bounds_nm[1] / 25_400.0,
        bounds_nm[2] / 25_400.0,
        bounds_nm[3] / 25_400.0,
    )
    if has_rooms:
        within, touches = lookup.room_facts(None, bmils)
        return replace(
            base,
            bounding_rectangle_mils=bmils,
            within_rooms=within,
            touches_rooms=touches,
        )
    return replace(base, bounding_rectangle_mils=bmils)


def _append_repoured_poly_item(
    dest: list[DrcCopperItem],
    layer: DrcLayerScene,
    pidx: int,
    eff_net: str | None,
    eff_net_idx: int | None,
    lookup: Any,
    has_rooms: bool,
    base_reg: ManufacturingRuleQuery,
    poly_geom: BaseGeometry,
) -> None:
    if poly_geom.is_empty:
        return
    b = (
        float(poly_geom.bounds[0]),
        float(poly_geom.bounds[1]),
        float(poly_geom.bounds[2]),
        float(poly_geom.bounds[3]),
    )
    ncoords = int(shapely.get_num_coordinates(poly_geom))
    if ncoords > 32:
        shapely.prepare(poly_geom)
    dest.append(
        DrcCopperItem(
            id=f"polygon.{pidx}",
            layer_key=layer.key,
            layer_name=layer.name,
            copper_index=layer.copper_index,
            net=eff_net,
            component=None,
            pin=None,
            source=("polygon", pidx),
            clearance_obj="Poly",
            rule_query=_finalize_repour_query(lookup, has_rooms, base_reg, b),
            geometry=poly_geom,
            bounds=b,
            is_net_tie_member=False,
            polygon_owner_index=pidx,
            net_index=eff_net_idx,
            coord_count=ncoords,
        )
    )


def _append_repoured_hatch_items(
    dest: list[DrcCopperItem],
    layer: DrcLayerScene,
    rp: RealizedPolygon,
    eff_net: str | None,
    eff_net_idx: int | None,
    lookup: Any,
    has_rooms: bool,
) -> None:
    from altium_monkey.drc._arc_math import SegSpec
    from altium_monkey.drc._scene import _drc_stroke_polygon
    from altium_monkey.fab.geometry.placed import PlacedSegment
    from ._hatch import HatchStroke

    pidx = rp.polygon_index
    src = ("polygon", pidx)
    base_track = lookup.query_for_source(src, "track", layer.name, eff_net, None, None)
    for stroke in rp.strokes:
        if not isinstance(stroke, HatchStroke):
            continue
        seg = PlacedSegment(stroke.start_nm, stroke.end_nm, None, False)
        geom = _drc_stroke_polygon((seg,), stroke.width_nm, "round")
        if geom.is_empty:
            continue
        b = (
            float(geom.bounds[0]),
            float(geom.bounds[1]),
            float(geom.bounds[2]),
            float(geom.bounds[3]),
        )
        ncoords = int(shapely.get_num_coordinates(geom))
        if ncoords > 32:
            shapely.prepare(geom)
        dest.append(
            DrcCopperItem(
                id=f"polygon.{pidx}",
                layer_key=layer.key,
                layer_name=layer.name,
                copper_index=layer.copper_index,
                net=eff_net,
                component=None,
                pin=None,
                source=src,
                clearance_obj="Poly",
                rule_query=_finalize_repour_query(lookup, has_rooms, base_track, b),
                geometry=geom,
                bounds=b,
                is_net_tie_member=False,
                polygon_owner_index=pidx,
                net_index=eff_net_idx,
                coord_count=ncoords,
                seg_spec=SegSpec(
                    stroke.start_nm[0],
                    stroke.start_nm[1],
                    stroke.end_nm[0],
                    stroke.end_nm[1],
                    max(stroke.width_nm * 0.5, 0.0),
                ),
            )
        )
    if rp.spoke_polygons_nm:
        base_reg = lookup.query_for_source(
            src, "region", layer.name, eff_net, None, None
        )
        for spoke in rp.spoke_polygons_nm:
            _append_repoured_poly_item(
                dest,
                layer,
                pidx,
                eff_net,
                eff_net_idx,
                lookup,
                has_rooms,
                base_reg,
                spoke,
            )


def repour_into_drc_scene(
    pcbdoc: AltiumPcbDoc,
    view: object,
    scene: DrcScene,
    options: PourOptions | None = None,
) -> PourResult:
    """Repour active polygons against ``scene`` and insert realized copper directly."""
    result = repour_with_scene(pcbdoc, view, scene, options=options)
    if not result.polygons:
        return result
    layer_by_key = {lyr.key: lyr for lyr in scene.layers}
    added_by_key: dict[str, list[DrcCopperItem]] = {}
    lookup = scene._lookup
    has_rooms = bool(lookup.rooms)

    for rp in result.polygons:
        layer = layer_by_key.get(rp.layer_key)
        if layer is None:
            continue
        pidx = rp.polygon_index
        eff_net = rp.net
        eff_net_idx = (
            _poly_net_index(pcbdoc, pcbdoc.polygons[pidx])
            if 0 <= pidx < len(pcbdoc.polygons)
            else None
        )
        if eff_net is None:
            inherited = lookup.polygon_nets_by_index.get(pidx)
            if inherited is not None:
                eff_net, eff_net_idx = inherited
        dest = added_by_key.setdefault(rp.layer_key, [])
        if rp.strokes:
            _append_repoured_hatch_items(
                dest, layer, rp, eff_net, eff_net_idx, lookup, has_rooms
            )
        elif rp.polygons_nm:
            base_reg = lookup.query_for_source(
                ("polygon", pidx), "region", layer.name, eff_net, None, None
            )
            for poly_geom in rp.polygons_nm:
                _append_repoured_poly_item(
                    dest,
                    layer,
                    pidx,
                    eff_net,
                    eff_net_idx,
                    lookup,
                    has_rooms,
                    base_reg,
                    poly_geom,
                )

    for key, extra in added_by_key.items():
        if not extra:
            continue
        layer = layer_by_key[key]
        merged = (*layer.copper, *extra)
        layer.copper = merged
        layer.copper_tree = STRtree([item.geometry for item in merged])
    return result


def repour_board(
    pcbdoc: AltiumPcbDoc, options: PourOptions | None = None
) -> PourResult:
    """Repour all active (or selected) signal-layer polygons in POURINDEX order."""
    opts = options or PourOptions()
    order = _sorted_active_polygon_indices(pcbdoc, opts.polygon_indices)
    if not order:
        return PourResult()
    target_set = set(order)
    view = Fab(pcbdoc).view()
    draw_obj = getattr(view, "_draw", None)
    if draw_obj is not None and hasattr(draw_obj, "_skip_polygon_indices"):
        draw_obj._skip_polygon_indices = frozenset(target_set)
    signal_lookup = [
        (row.key, row.name)
        for row in view.layers()
        if row.role == "conductor"
        and not (
            bool(getattr(row, "plane", False))
            or getattr(row, "polarity", None) == "negative"
        )
    ]
    target_layer_keys: set[str] = set()
    for poly_idx in order:
        target_layer_keys.update(
            resolve_polygon_layer_keys_from_lookup(
                pcbdoc.polygons[poly_idx], signal_lookup
            )
        )
    scene = DrcScene.from_fab_view(
        pcbdoc,
        view,
        include_planes=False,
        target_layer_keys=target_layer_keys,
        skip_polygon_indices=target_set,
        prepare_geoms=False,
    )
    return repour_with_scene(pcbdoc, view, scene, options=opts)


class _SkippedRuleSink:
    """Deduplicates passed-over rule diagnostics emitted while pouring one polygon."""

    __slots__ = ("_poly_idx", "_poly_name", "_seen", "_diagnostics")

    def __init__(
        self,
        poly_idx: int,
        poly_name: str,
        diagnostics: list[PourDiagnostic],
    ) -> None:
        self._poly_idx = poly_idx
        self._poly_name = poly_name
        self._seen: set[str] = set()
        self._diagnostics = diagnostics

    def record(self, skipped: list[PcbRuleResolutionError]) -> None:
        for err in skipped:
            msg = err.detail
            if msg not in self._seen:
                self._seen.add(msg)
                self._diagnostics.append(
                    PourDiagnostic(
                        polygon_index=self._poly_idx,
                        polygon_name=self._poly_name,
                        code="rule_scope_unevaluated",
                        message=msg,
                    )
                )


def _empty_realized_polygon(
    poly_idx: int,
    poly: AltiumPcbPolygon,
    layer: DrcLayerScene,
    net_name: str | None,
    pour_index: int,
) -> RealizedPolygon:
    return RealizedPolygon(
        polygon_index=poly_idx,
        name=poly.name,
        layer_key=layer.key,
        layer_name=layer.name,
        net=net_name,
        pour_index=pour_index,
        arc_pour_mode=bool(getattr(poly, "arc_pour_mode", False)),
        polygons_nm=(),
        total_area_nm2=0.0,
    )


def _clip_subject_to_board_domain(
    outline: BaseGeometry,
    *,
    pcbdoc: AltiumPcbDoc,
    poly_connect_query: ManufacturingRuleQuery,
    board_outer: Polygon | None,
    board_cutouts_union: BaseGeometry | None,
    layer_domain: BaseGeometry | None,
    options: PourOptions,
    sink: _SkippedRuleSink,
) -> BaseGeometry:
    subject: BaseGeometry = outline
    if layer_domain is not None and (
        board_outer is None or outline.intersects(board_outer)
    ):
        subject = subject.intersection(layer_domain)
    elif (
        options.clip_to_board_outline
        and board_outer is not None
        and _has_board_outline_clearance_rule(pcbdoc, poly_connect_query, sink)
    ):
        clipped = subject.intersection(board_outer)
        if not clipped.is_empty:
            subject = clipped
    if board_cutouts_union is not None and not subject.is_empty:
        subject = subject.difference(board_cutouts_union)
    return subject


def _gather_layer_copper_obstacles(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly: AltiumPcbPolygon,
    net_index: int | None,
    net_name: str | None,
    poly_query: ManufacturingRuleQuery,
    poly_connect_query: ManufacturingRuleQuery,
    layer: DrcLayerScene,
    is_outer: bool,
    target_set: set[int],
    outline_bounds: tuple[float, float, float, float],
    query_box: BaseGeometry,
    search_margin_nm: float,
    arc_res_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool,
    avoid_obstacles: bool,
    use_octagons: bool,
    handled_sources: set[tuple[str, int]],
    foreign_clips: list[BaseGeometry],
    same_net_isolation: list[BaseGeometry],
    relief_moats: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    hit_texts: set[tuple[str, int | str]],
    sink: _SkippedRuleSink,
) -> None:
    if layer.copper_tree is None:
        return
    emitted_foreign: set[int] = set()
    for raw_idx in layer.copper_tree.query(query_box):
        idx_int = int(raw_idx)
        item = layer.copper[idx_int]
        if (
            item.polygon_owner_index is not None
            and item.polygon_owner_index in target_set
        ):
            continue
        if item.clearance_obj == "Text":
            if _same_net(net_index, net_name, item.net_index, item.net) and (
                not avoid_obstacles
                or _should_pour_over(
                    int(getattr(poly, "pour_over_style", 0)),
                    is_polygon_copper=False,
                )
            ):
                anchors.append(item.geometry)
                continue
            hit_texts.add(_text_group_key(item))
            continue
        if _process_copper_item(
            pcbdoc=pcbdoc,
            scene=scene,
            poly=poly,
            poly_net_index=net_index,
            poly_net=net_name,
            poly_query=poly_query,
            poly_connect_query=poly_connect_query,
            layer_name=layer.name,
            is_outer=is_outer,
            item=item,
            outline_bounds=outline_bounds,
            arc_res_nm=arc_res_nm,
            circumscribe=circumscribe,
            optimal_void_rotation=optimal_void_rotation,
            avoid_obstacles=avoid_obstacles,
            use_octagons=use_octagons,
            handled_sources=handled_sources,
            foreign_clips=foreign_clips,
            same_net_isolation=same_net_isolation,
            relief_moats=relief_moats,
            anchors=anchors,
            reliefs=reliefs,
            sink=sink,
        ):
            emitted_foreign.add(idx_int)
    if avoid_obstacles and reliefs:
        _gather_straddling_relief_foreign_copper(
            pcbdoc=pcbdoc,
            scene=scene,
            poly=poly,
            poly_net_index=net_index,
            poly_net=net_name,
            poly_query=poly_query,
            poly_connect_query=poly_connect_query,
            layer=layer,
            is_outer=is_outer,
            target_set=target_set,
            outline_bounds=outline_bounds,
            search_margin_nm=search_margin_nm,
            emitted_foreign=emitted_foreign,
            arc_res_nm=arc_res_nm,
            circumscribe=circumscribe,
            optimal_void_rotation=optimal_void_rotation,
            use_octagons=use_octagons,
            handled_sources=handled_sources,
            foreign_clips=foreign_clips,
            same_net_isolation=same_net_isolation,
            relief_moats=relief_moats,
            anchors=anchors,
            reliefs=reliefs,
            sink=sink,
        )


def _gather_layer_text_obstacles(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    layer: DrcLayerScene,
    text_groups: dict[tuple[str, int | str], list[DrcCopperItem]] | None,
    hit_texts: set[tuple[str, int | str]],
    net_index: int | None,
    net_name: str | None,
    poly_query: ManufacturingRuleQuery,
    is_outer: bool,
    foreign_clips: list[BaseGeometry],
    same_net_isolation: list[BaseGeometry],
    sink: _SkippedRuleSink,
) -> None:
    grouped_texts = (
        text_groups if text_groups is not None else _index_layer_text_groups(layer)
    )
    for key in hit_texts:
        items = grouped_texts.get(key)
        if not items:
            continue
        rep = items[0]
        same_net_text = _same_net(net_index, net_name, rep.net_index, rep.net)
        rot_deg = 0.0
        if (
            key[0] == "source"
            and isinstance(key[1], int)
            and 0 <= key[1] < len(pcbdoc.texts)
        ):
            rot_deg = float(getattr(pcbdoc.texts[key[1]], "rotation", 0.0) or 0.0)
        gap = _resolve_clearance_and_creepage_nm(
            pcbdoc,
            scene,
            poly_query,
            rep.rule_query,
            net_name,
            rep.net,
            "Text",
            is_outer,
            nets_override="different_nets" if same_net_text else None,
            sink=sink,
        )
        eff_text_gap = 1_000.0 if (not same_net_text and gap <= 0.0) else gap
        rect = _rotated_text_antipad_nm(
            [it.geometry for it in items], rot_deg, eff_text_gap
        )
        if rect is not None and not rect.is_empty:
            dest = same_net_isolation if same_net_text else foreign_clips
            dest.append(rect)


def _process_same_net_hole(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    hole: DrcHoleItem,
    layer_name: str,
    net_name: str | None,
    poly_query: ManufacturingRuleQuery,
    poly_connect_query: ManufacturingRuleQuery,
    is_outer: bool,
    avoid_obstacles: bool,
    already_handled: bool,
    arc_res_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool,
    use_octagons: bool,
    foreign_clips: list[BaseGeometry],
    relief_moats: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    sink: _SkippedRuleSink,
) -> None:
    connect_obj: str | None = None
    if hole.source is not None:
        if hole.source[0] == "pad":
            connect_obj = "THPad"
        elif hole.source[0] == "via":
            connect_obj = "Via"
    if not avoid_obstacles or connect_obj is None:
        if hole.plated:
            anchors.append(hole.geometry)
        return
    dec = _resolve_manual_thermal_profile_source(
        pcbdoc, hole.source, layer_name
    ) or _resolve_polygon_connect(
        pcbdoc,
        poly_connect_query,
        hole.rule_query,
        connect_obj,
        poly_clearance_query=poly_query,
        clearance_obj_for_fallback="Hole",
        sink=sink,
        scene=scene,
    )
    if dec.style == "direct":
        if hole.plated:
            anchors.append(hole.geometry)
        return
    if dec.style == "no_connect":
        hole_gap = _resolve_clearance_and_creepage_nm(
            pcbdoc,
            scene,
            poly_query,
            hole.rule_query,
            net_name,
            hole.net,
            "Hole",
            is_outer,
            nets_override="different_nets",
            sink=sink,
        )
        owner_gap = (
            _resolve_clearance_and_creepage_nm(
                pcbdoc,
                scene,
                poly_query,
                hole.rule_query,
                net_name,
                hole.net,
                connect_obj,
                is_outer,
                nets_override="different_nets",
                sink=sink,
            )
            if connect_obj == "Via"
            else 0.0
        )
        foreign_clips.append(
            _grow_for_pour(
                hole.geometry,
                max(hole_gap, owner_gap),
                arc_res_nm,
                circumscribe,
                optimal_void_rotation,
                octagon_circle=use_octagons,
            )
        )
        return
    moat = _grow_for_pour(
        hole.geometry,
        dec.air_gap_nm,
        arc_res_nm,
        circumscribe,
        optimal_void_rotation,
        octagon_circle=use_octagons,
    )
    relief_moats.append(moat)
    if not already_handled and hole.plated:
        outer_moat = _grow_for_pour(
            hole.geometry,
            dec.air_gap_nm + dec.conductor_width_nm * 0.5,
            arc_res_nm,
            circumscribe,
            optimal_void_rotation,
            octagon_circle=use_octagons,
        )
        reliefs.append(
            ReliefCandidate(
                item_id=hole.id,
                geometry=hole.geometry,
                air_gap_nm=dec.air_gap_nm,
                conductor_width_nm=dec.conductor_width_nm,
                entries=dec.entries,
                angle_deg=dec.angle_deg,
                moat_geometry=moat,
                outer_moat_geometry=outer_moat,
                is_pad=False,
                pad_rotation_deg=0.0,
                pad_x_size_nm=0.0,
                pad_y_size_nm=0.0,
                conductor_by_pad_edge=dec.conductor_by_pad_edge,
                min_distance_nm=dec.min_distance_nm,
                enable_min_distance=dec.enable_min_distance,
                use_custom_relief=dec.use_custom_relief,
            )
        )


def _gather_layer_hole_obstacles(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    layer: DrcLayerScene,
    query_box: BaseGeometry,
    net_index: int | None,
    net_name: str | None,
    poly_query: ManufacturingRuleQuery,
    poly_connect_query: ManufacturingRuleQuery,
    is_outer: bool,
    avoid_obstacles: bool,
    arc_res_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool,
    use_octagons: bool,
    handled_sources: set[tuple[str, int]],
    foreign_clips: list[BaseGeometry],
    relief_moats: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    sink: _SkippedRuleSink,
) -> None:
    if layer.hole_tree is not None:
        cand_hole_indices: Sequence[int] = [
            layer.hole_indices[int(pos)] for pos in layer.hole_tree.query(query_box)
        ]
    else:
        cand_hole_indices = layer.hole_indices
    for hole_idx in cand_hole_indices:
        hole = scene.holes[hole_idx]
        if not _bounds_intersect(hole.bounds, query_box.bounds):
            continue
        already_handled = hole.source is not None and hole.source in handled_sources
        if _same_net(net_index, net_name, hole.net_index, hole.net):
            _process_same_net_hole(
                pcbdoc=pcbdoc,
                scene=scene,
                hole=hole,
                layer_name=layer.name,
                net_name=net_name,
                poly_query=poly_query,
                poly_connect_query=poly_connect_query,
                is_outer=is_outer,
                avoid_obstacles=avoid_obstacles,
                already_handled=already_handled,
                arc_res_nm=arc_res_nm,
                circumscribe=circumscribe,
                optimal_void_rotation=optimal_void_rotation,
                use_octagons=use_octagons,
                foreign_clips=foreign_clips,
                relief_moats=relief_moats,
                anchors=anchors,
                reliefs=reliefs,
                sink=sink,
            )
            continue
        if not avoid_obstacles:
            continue
        hole_gap = _resolve_clearance_and_creepage_nm(
            pcbdoc,
            scene,
            poly_query,
            hole.rule_query,
            net_name,
            hole.net,
            "Hole",
            is_outer,
            sink=sink,
        )
        owner_gap = (
            _resolve_clearance_and_creepage_nm(
                pcbdoc,
                scene,
                poly_query,
                hole.rule_query,
                net_name,
                hole.net,
                "Via",
                is_outer,
                sink=sink,
            )
            if hole.source is not None and hole.source[0] == "via"
            else 0.0
        )
        foreign_clips.append(
            _grow_for_pour(
                hole.geometry,
                max(hole_gap, owner_gap),
                arc_res_nm,
                circumscribe,
                optimal_void_rotation,
                octagon_circle=use_octagons,
            )
        )


def _gather_prior_pour_obstacles(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly: AltiumPcbPolygon,
    prior_pours: list[_PriorPour] | tuple[_PriorPour, ...],
    outline_bounds: tuple[float, float, float, float],
    query_box: BaseGeometry,
    net_index: int | None,
    net_name: str | None,
    poly_query: ManufacturingRuleQuery,
    is_outer: bool,
    avoid_obstacles: bool,
    arc_res_nm: float,
    circumscribe: bool,
    foreign_clips: list[BaseGeometry],
    same_net_isolation: list[BaseGeometry],
    sink: _SkippedRuleSink,
) -> None:
    if not avoid_obstacles:
        return
    ox0, oy0, ox1, oy1 = outline_bounds
    for prior in prior_pours:
        if not _bounds_intersect(prior.bounds, query_box.bounds):
            continue
        same_net_prior = _same_net(net_index, net_name, prior.net_index, prior.net)
        if same_net_prior and _should_pour_over(
            int(getattr(poly, "pour_over_style", 0)), is_polygon_copper=True
        ):
            continue
        gap = _resolve_clearance_and_creepage_nm(
            pcbdoc,
            scene,
            poly_query,
            prior.rule_query,
            net_name,
            prior.net,
            "Poly",
            is_outer,
            nets_override="different_nets" if same_net_prior else None,
            sink=sink,
        )
        eff_prior_gap = 1_000.0 if (not same_net_prior and gap <= 0.0) else gap
        dest = same_net_isolation if same_net_prior else foreign_clips
        crop_pad = eff_prior_gap * 2.0 + _hatch_extra_margin_nm(poly) + 100_000.0
        crop_box = box(ox0 - crop_pad, oy0 - crop_pad, ox1 + crop_pad, oy1 + crop_pad)
        cropped = prior.geometry.intersection(crop_box)
        if not cropped.is_empty:
            dest.append(
                _grow_for_pour(cropped, eff_prior_gap, arc_res_nm, circumscribe, False)
            )


def _gather_cutout_and_keepout_obstacles(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly: AltiumPcbPolygon,
    layer_name: str,
    net_name: str | None,
    poly_query: ManufacturingRuleQuery,
    poly_connect_query: ManufacturingRuleQuery,
    is_outer: bool,
    avoid_obstacles: bool,
    outline_bounds: tuple[float, float, float, float],
    query_box: BaseGeometry,
    arc_res_nm: float,
    circumscribe: bool,
    cutouts: list[BaseGeometry] | tuple[BaseGeometry, ...],
    cutout_tree: STRtree | None,
    keepouts: list[KeepoutObstacle] | tuple[KeepoutObstacle, ...],
    keepout_tree: STRtree | None,
    foreign_clips: list[BaseGeometry],
    sink: _SkippedRuleSink,
) -> list[BaseGeometry]:
    if bool(getattr(poly, "obey_polygon_cutout", True)) and cutouts:
        cand_cutouts: Sequence[BaseGeometry] = (
            [cutouts[int(i)] for i in cutout_tree.query(query_box)]
            if cutout_tree is not None
            else cutouts
        )
        for cut in cand_cutouts:
            if _bounds_intersect(cut.bounds, query_box.bounds):
                foreign_clips.append(cut)

    if not avoid_obstacles:
        return []
    if keepouts:
        cand_keepouts: Sequence[KeepoutObstacle] = (
            [keepouts[int(i)] for i in keepout_tree.query(query_box)]
            if keepout_tree is not None
            else keepouts
        )
        for ko in cand_keepouts:
            if _bounds_intersect(ko.bounds, query_box.bounds):
                ko_gap = _resolve_clearance_and_creepage_nm(
                    pcbdoc,
                    scene,
                    poly_query,
                    ko.rule_query,
                    net_name,
                    None,
                    ko.clearance_obj,
                    is_outer,
                    sink=sink,
                )
                foreign_clips.append(
                    _grow_arc_spec_for_pour(
                        ko.arc_spec, ko_gap, arc_res_nm, circumscribe
                    )
                    if ko.arc_spec is not None and ko_gap > 0.0
                    else _grow_for_pour(
                        ko.geometry, ko_gap, arc_res_nm, circumscribe, False
                    )
                )

    outer_board_clips: list[BaseGeometry] = []
    _gather_board_edge_clips(
        pcbdoc,
        scene,
        poly_connect_query,
        poly_query,
        layer_name,
        net_name,
        is_outer,
        outline_bounds,
        arc_res_nm,
        circumscribe,
        foreign_clips,
        sink,
        outer_board_clips=outer_board_clips,
    )
    return outer_board_clips


def _finalize_pour_geometry(
    *,
    pcbdoc: AltiumPcbDoc,
    poly_idx: int,
    poly: AltiumPcbPolygon,
    layer: DrcLayerScene,
    net_name: str | None,
    pour_index: int,
    hatch: str,
    poly_query: ManufacturingRuleQuery,
    subject: BaseGeometry,
    foreign_clips: list[BaseGeometry],
    same_net_isolation: list[BaseGeometry],
    relief_moats: list[BaseGeometry],
    outer_board_clips: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    use_octagons: bool,
    sink: _SkippedRuleSink,
) -> RealizedPolygon:
    all_clips = [*foreign_clips, *same_net_isolation, *relief_moats]
    working = subject
    if hatch not in {"", "solid"}:
        if outer_board_clips and not working.is_empty:
            hw = (
                max(
                    float(getattr(poly, "track_width_mils", 10.0)) * _MIL_TO_NM,
                    25_400.0,
                )
                * 0.5
            )
            join_style: Literal["mitre", "round"] = "mitre" if use_octagons else "round"
            eff_hw = hw + 50.0 if use_octagons else hw / math.cos(math.pi / 32.0) + 50.0
            outer_u = (
                outer_board_clips[0]
                if len(outer_board_clips) == 1
                else unary_union(outer_board_clips)
            )
            working = working.difference(
                outer_u.buffer(
                    eff_hw, quad_segs=8, join_style=join_style, mitre_limit=2.0
                )
            )
        return _realize_hatched_polygon(
            poly_idx=poly_idx,
            poly=poly,
            layer=layer,
            net_name=net_name,
            pour_index=pour_index,
            working=working,
            all_clips=all_clips,
            foreign_clips=[*foreign_clips, *outer_board_clips],
            anchors=anchors,
            reliefs=reliefs,
            use_octagons=use_octagons,
        )

    if outer_board_clips and not working.is_empty:
        working = working.difference(
            outer_board_clips[0]
            if len(outer_board_clips) == 1
            else unary_union(outer_board_clips)
        )
    if all_clips and not working.is_empty:
        working = working.difference(_spatial_union(all_clips))

    remove_area = bool(getattr(poly, "remove_islands_by_area", False))
    thr_nm2 = (
        max(0.0, float(getattr(poly, "area_threshold", 0.0)) * _SQ_IU_TO_NM2)
        if remove_area
        else 0.0
    )
    remove_dead = bool(getattr(poly, "remove_dead", False))
    remove_necks = bool(getattr(poly, "remove_necks", False))
    if remove_necks and not working.is_empty:
        working = _pre_cull_before_necks(
            working, thr_nm2, remove_dead, anchors, reliefs
        )
        if not working.is_empty:
            neck_nm = _resolve_neck_width_nm(pcbdoc, poly, poly_query, sink)
            if neck_nm > 1.0:
                working = remove_narrow_necks_3pass(working, neck_nm)

    if thr_nm2 > 0.0 and not working.is_empty:
        kept_area = [
            isl
            for isl in extract_polygons(working)
            if Polygon(isl.exterior).area >= thr_nm2
        ]
        working = _disjoint_geometry(kept_area)

    spoke_foreign = (
        [*foreign_clips, *outer_board_clips] if outer_board_clips else foreign_clips
    )
    thermal_res = generate_thermal_spokes(
        reliefs, working, spoke_foreign, remove_narrow_necks=remove_necks
    )
    if thermal_res.spokes and not working.is_empty:
        working = _merge_spokes_into_copper(working, thermal_res.spokes)

    all_anchors = [*anchors, *thermal_res.connected_anchors]
    islands = extract_polygons(working)
    if remove_dead and islands:
        islands = _filter_live_islands(islands, all_anchors)

    return RealizedPolygon(
        polygon_index=poly_idx,
        name=poly.name,
        layer_key=layer.key,
        layer_name=layer.name,
        net=net_name,
        pour_index=pour_index,
        arc_pour_mode=bool(getattr(poly, "arc_pour_mode", False)),
        polygons_nm=tuple(islands),
        total_area_nm2=sum(isl.area for isl in islands),
        relief_candidates=tuple(reliefs),
        spoke_counts=thermal_res.spoke_counts,
    )


def _pour_one_on_layer(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly_idx: int,
    poly: AltiumPcbPolygon,
    layer: DrcLayerScene,
    board_outer: Polygon | None,
    board_cutouts_union: BaseGeometry | None,
    layer_domain: BaseGeometry | None,
    polygon_authority: tuple[str, ...],
    cutouts: list[BaseGeometry] | tuple[BaseGeometry, ...],
    cutout_tree: STRtree | None,
    keepouts: list[KeepoutObstacle] | tuple[KeepoutObstacle, ...],
    keepout_tree: STRtree | None,
    text_groups: dict[tuple[str, int | str], list[DrcCopperItem]] | None,
    prior_pours: list[_PriorPour] | tuple[_PriorPour, ...],
    target_set: set[int],
    search_margin_nm: float,
    options: PourOptions,
    diagnostics: list[PourDiagnostic],
) -> RealizedPolygon:
    net_index = _poly_net_index(pcbdoc, poly)
    net_name = _poly_net_name(pcbdoc, poly)
    pour_index = int(getattr(poly, "pour_index", -1))
    hatch = str(getattr(poly, "hatch_style", "Solid") or "Solid").strip().lower()
    sink = _SkippedRuleSink(poly_idx, poly.name, diagnostics)

    outline = decode_polygon_outline(poly)
    if outline is None:
        return _empty_realized_polygon(poly_idx, poly, layer, net_name, pour_index)

    poly_query = _build_pour_copper_query(pcbdoc, scene, poly_idx, poly, layer)
    poly_connect_query = _build_polygon_connect_query(
        pcbdoc, scene, poly_idx, poly, layer, polygon_authority
    )
    subject = _clip_subject_to_board_domain(
        outline,
        pcbdoc=pcbdoc,
        poly_connect_query=poly_connect_query,
        board_outer=board_outer,
        board_cutouts_union=board_cutouts_union,
        layer_domain=layer_domain,
        options=options,
        sink=sink,
    )
    if subject.is_empty:
        return _empty_realized_polygon(poly_idx, poly, layer, net_name, pour_index)

    is_outer = _is_outer_layer(scene, layer)
    arc_res_nm = max(
        float(getattr(poly, "arc_resolution_mils", 0.5)) * _MIL_TO_NM,
        _MIN_ARC_RESOLUTION_NM,
    )
    circumscribe = not bool(getattr(poly, "arc_pour_mode", False))
    optimal_void_rotation = bool(getattr(poly, "optimal_void_rotation", False))
    avoid_obstacles = bool(getattr(poly, "avoid_obstacles", True))
    use_octagons = hatch not in {"", "solid"} and bool(
        getattr(poly, "use_octagons", False)
    )
    minx, miny, maxx, maxy = outline.bounds
    query_box = box(
        minx - search_margin_nm,
        miny - search_margin_nm,
        maxx + search_margin_nm,
        maxy + search_margin_nm,
    )

    foreign_clips: list[BaseGeometry] = []
    same_net_isolation: list[BaseGeometry] = []
    relief_moats: list[BaseGeometry] = []
    anchors: list[BaseGeometry] = []
    reliefs: list[ReliefCandidate] = []
    handled_sources: set[tuple[str, int]] = set()
    hit_texts: set[tuple[str, int | str]] = set()

    _gather_layer_copper_obstacles(
        pcbdoc=pcbdoc,
        scene=scene,
        poly=poly,
        net_index=net_index,
        net_name=net_name,
        poly_query=poly_query,
        poly_connect_query=poly_connect_query,
        layer=layer,
        is_outer=is_outer,
        target_set=target_set,
        outline_bounds=outline.bounds,
        query_box=query_box,
        search_margin_nm=search_margin_nm,
        arc_res_nm=arc_res_nm,
        circumscribe=circumscribe,
        optimal_void_rotation=optimal_void_rotation,
        avoid_obstacles=avoid_obstacles,
        use_octagons=use_octagons,
        handled_sources=handled_sources,
        foreign_clips=foreign_clips,
        same_net_isolation=same_net_isolation,
        relief_moats=relief_moats,
        anchors=anchors,
        reliefs=reliefs,
        hit_texts=hit_texts,
        sink=sink,
    )
    if avoid_obstacles and hit_texts:
        _gather_layer_text_obstacles(
            pcbdoc=pcbdoc,
            scene=scene,
            layer=layer,
            text_groups=text_groups,
            hit_texts=hit_texts,
            net_index=net_index,
            net_name=net_name,
            poly_query=poly_query,
            is_outer=is_outer,
            foreign_clips=foreign_clips,
            same_net_isolation=same_net_isolation,
            sink=sink,
        )
    _gather_layer_hole_obstacles(
        pcbdoc=pcbdoc,
        scene=scene,
        layer=layer,
        query_box=query_box,
        net_index=net_index,
        net_name=net_name,
        poly_query=poly_query,
        poly_connect_query=poly_connect_query,
        is_outer=is_outer,
        avoid_obstacles=avoid_obstacles,
        arc_res_nm=arc_res_nm,
        circumscribe=circumscribe,
        optimal_void_rotation=optimal_void_rotation,
        use_octagons=use_octagons,
        handled_sources=handled_sources,
        foreign_clips=foreign_clips,
        relief_moats=relief_moats,
        anchors=anchors,
        reliefs=reliefs,
        sink=sink,
    )
    _gather_prior_pour_obstacles(
        pcbdoc=pcbdoc,
        scene=scene,
        poly=poly,
        prior_pours=prior_pours,
        outline_bounds=outline.bounds,
        query_box=query_box,
        net_index=net_index,
        net_name=net_name,
        poly_query=poly_query,
        is_outer=is_outer,
        avoid_obstacles=avoid_obstacles,
        arc_res_nm=arc_res_nm,
        circumscribe=circumscribe,
        foreign_clips=foreign_clips,
        same_net_isolation=same_net_isolation,
        sink=sink,
    )
    outer_board_clips = _gather_cutout_and_keepout_obstacles(
        pcbdoc=pcbdoc,
        scene=scene,
        poly=poly,
        layer_name=layer.name,
        net_name=net_name,
        poly_query=poly_query,
        poly_connect_query=poly_connect_query,
        is_outer=is_outer,
        avoid_obstacles=avoid_obstacles,
        outline_bounds=outline.bounds,
        query_box=query_box,
        arc_res_nm=arc_res_nm,
        circumscribe=circumscribe,
        cutouts=cutouts,
        cutout_tree=cutout_tree,
        keepouts=keepouts,
        keepout_tree=keepout_tree,
        foreign_clips=foreign_clips,
        sink=sink,
    )
    return _finalize_pour_geometry(
        pcbdoc=pcbdoc,
        poly_idx=poly_idx,
        poly=poly,
        layer=layer,
        net_name=net_name,
        pour_index=pour_index,
        hatch=hatch,
        poly_query=poly_query,
        subject=subject,
        foreign_clips=foreign_clips,
        same_net_isolation=same_net_isolation,
        relief_moats=relief_moats,
        outer_board_clips=outer_board_clips,
        anchors=anchors,
        reliefs=reliefs,
        use_octagons=use_octagons,
        sink=sink,
    )


def _realize_hatched_polygon(
    *,
    poly_idx: int,
    poly: AltiumPcbPolygon,
    layer: DrcLayerScene,
    net_name: str | None,
    pour_index: int,
    working: BaseGeometry,
    all_clips: list[BaseGeometry],
    foreign_clips: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    use_octagons: bool,
) -> RealizedPolygon:
    half_w = (
        max(float(getattr(poly, "track_width_mils", 10.0)) * _MIL_TO_NM, 25_400.0) * 0.5
    )
    if all_clips and not working.is_empty:
        join_style: Literal["mitre", "round"] = "mitre" if use_octagons else "round"
        eff_hw = (
            half_w + 50.0 if use_octagons else half_w / math.cos(math.pi / 32.0) + 50.0
        )
        grown_clips = _spatial_union(all_clips).buffer(
            eff_hw, quad_segs=8, join_style=join_style, mitre_limit=2.0
        )
        working = working.difference(grown_clips)

    hatch_out = realize_hatched_or_outline_pour(poly, working)
    copper_geom: BaseGeometry = _disjoint_geometry(hatch_out.polygons_nm)
    thermal_res = generate_thermal_spokes(
        reliefs,
        copper_geom,
        foreign_clips,
        remove_narrow_necks=False,
        allow_outer_only=True,
    )
    if thermal_res.spokes and not copper_geom.is_empty:
        copper_geom = _merge_spokes_into_copper(copper_geom, thermal_res.spokes)

    islands = extract_polygons(copper_geom)
    initial_island_count = len(islands)
    strokes = hatch_out.strokes
    spoke_polys: list[Polygon] = [
        p for s in thermal_res.spokes for p in extract_polygons(s) if not p.is_empty
    ]
    if bool(getattr(poly, "remove_dead", False)) and net_name is not None and islands:
        all_anchors = [*anchors, *thermal_res.connected_anchors]
        islands = _filter_live_islands(islands, all_anchors)
        if not islands:
            strokes = ()
            spoke_polys = []
        elif len(islands) < initial_island_count:
            kept_union = _disjoint_geometry(islands)
            shapely.prepare(kept_union)
            strokes = tuple(
                s
                for s in strokes
                if kept_union.intersects(LineString([s.start_nm, s.end_nm]))
            )
            spoke_polys = [p for p in spoke_polys if kept_union.intersects(p)]

    return RealizedPolygon(
        polygon_index=poly_idx,
        name=poly.name,
        layer_key=layer.key,
        layer_name=layer.name,
        net=net_name,
        pour_index=pour_index,
        arc_pour_mode=bool(getattr(poly, "arc_pour_mode", False)),
        polygons_nm=tuple(islands),
        total_area_nm2=sum(p.area for p in islands),
        relief_candidates=tuple(reliefs),
        spoke_counts=thermal_res.spoke_counts,
        strokes=strokes,
        spoke_polygons_nm=tuple(spoke_polys),
    )


def _pad_relief_frame(
    pcbdoc: AltiumPcbDoc,
    source: tuple[str, int] | None,
    layer_name: str,
    layer_key: str = "",
) -> tuple[bool, float, float, float]:
    if source is None or source[0] != "pad" or not (0 <= source[1] < len(pcbdoc.pads)):
        return (False, 0.0, 0.0, 0.0)
    pad = pcbdoc.pads[source[1]]
    rot_deg = float(getattr(pad, "rotation", 0.0))
    top_w = float(getattr(pad, "top_width", getattr(pad, "width", 0)) or 0)
    top_h = float(getattr(pad, "top_height", getattr(pad, "height", 0)) or 0)
    pad_mode = int(getattr(pad, "pad_mode", 0) or 0)
    if pad_mode == 0:
        w, h = top_w, top_h
    else:
        lower = layer_name.strip().lower()
        key_lower = layer_key.strip().lower()
        if key_lower == "copper.top" or lower in {"top", "top layer", "toplayer"}:
            w, h = top_w, top_h
        elif key_lower == "copper.bottom" or lower in {
            "bottom",
            "bottom layer",
            "bottomlayer",
        }:
            w = float(getattr(pad, "bot_width", 0) or 0) or top_w
            h = float(getattr(pad, "bot_height", 0) or 0) or top_h
        else:
            w = float(getattr(pad, "mid_width", 0) or 0)
            h = float(getattr(pad, "mid_height", 0) or 0)
            if pad_mode == 2:
                m = re.search(r"mid[^0-9]*(\d+)", key_lower) or re.search(
                    r"mid[^0-9]*(\d+)", lower
                )
                if m is not None:
                    mid_idx = int(m.group(1)) - 1
                    ix = getattr(pad, "inner_size_x", None) or ()
                    iy = getattr(pad, "inner_size_y", None) or ()
                    if 0 <= mid_idx < len(ix) and 0 <= mid_idx < len(iy):
                        if ix[mid_idx] > 0:
                            w = float(ix[mid_idx])
                        if iy[mid_idx] > 0:
                            h = float(iy[mid_idx])
            w = w or top_w
            h = h or top_h
    return (True, rot_deg, max(0.0, w) * _IU_TO_NM, max(0.0, h) * _IU_TO_NM)


def _copper_layer_from_key_or_name(layer_name: str, layer_key: str) -> PcbLayer:
    key_lower = layer_key.strip().lower()
    lower = layer_name.strip().lower()
    if key_lower == "copper.top" or lower in {"top", "top layer", "toplayer"}:
        return PcbLayer.TOP
    if key_lower == "copper.bottom" or lower in {
        "bottom",
        "bottom layer",
        "bottomlayer",
    }:
        return PcbLayer.BOTTOM
    m = re.search(r"mid[^0-9]*(\d+)", key_lower) or re.search(r"mid[^0-9]*(\d+)", lower)
    if m is not None:
        mid_num = int(m.group(1))
        if 1 <= mid_num <= 30:
            return PcbLayer(mid_num + 1)
    return PcbLayer.MID1


def _pad_land_metrics_iu(
    pad: Any, layer: PcbLayer
) -> tuple[float, float, int, bool, bool]:
    """Return ``(w_iu, h_iu, shape, has_copper, has_offset)`` for ``pad`` on ``layer``."""
    if pad.is_copper_land_removed(layer):
        return (0.0, 0.0, 0, False, False)
    off_x, off_y = pad.pad_offset_internal_units(layer)
    has_offset = off_x != 0 or off_y != 0
    if int(getattr(pad, "pad_mode", 0) or 0) == 0:
        w_iu = float(getattr(pad, "top_width", 0) or getattr(pad, "width", 0) or 0)
        h_iu = float(getattr(pad, "top_height", 0) or getattr(pad, "height", 0) or 0)
        shape = int(pad.effective_top_shape)
        alt_override = pad._layer_alt_shape_override(PcbLayer.TOP)
    else:
        full_row = _mode2_full_stack_land_row(pad, layer)
        if full_row is not None:
            w_iu, h_iu, shape = float(full_row[0]), float(full_row[1]), int(full_row[2])
            alt_override = None
        else:
            w_raw, h_raw = pad._layer_size(layer)
            w_iu, h_iu = float(w_raw), float(h_raw)
            shape = int(pad._layer_shape(layer))
            alt_override = pad._layer_alt_shape_override(layer)
    no_copper_shape = shape in {0, 5, 6, 7, 8} or (shape == 4 and alt_override is None)
    has_copper = (not no_copper_shape) and w_iu > 0.0 and h_iu > 0.0
    return (w_iu, h_iu, shape, has_copper, has_offset)


def _land_size_eclipsed_by_hole(
    pad: object, shape: int, w_iu: float, h_iu: float, hole_iu: float
) -> bool:
    tol = 1.0
    hole_shape = int(getattr(pad, "hole_shape", 0) or 0)
    unrotated = abs(float(getattr(pad, "slot_rotation", 0.0) or 0.0)) < 1e-6
    slot_iu = float(getattr(pad, "slot_size", 0) or 0)
    if shape == 1:
        if hole_shape in {1, 2} and unrotated:
            return w_iu <= max(slot_iu, hole_iu) + tol and h_iu <= hole_iu + tol
        return w_iu <= hole_iu + tol and h_iu <= hole_iu + tol
    if hole_shape == 1 and unrotated:
        return w_iu <= max(slot_iu, hole_iu) + tol and h_iu <= hole_iu + tol
    return math.hypot(w_iu, h_iu) <= hole_iu + tol


def _pad_land_eclipsed_by_hole(
    pcbdoc: AltiumPcbDoc,
    source: tuple[str, int] | None,
    layer_name: str,
    layer_key: str = "",
) -> bool:
    """Return True when a drilled pad has no copper outside its drill hole on ``layer_name``."""
    if source is None or source[0] != "pad" or not (0 <= source[1] < len(pcbdoc.pads)):
        return False
    pad = pcbdoc.pads[source[1]]
    if (
        int(getattr(pad, "layer", 0) or 0) != 74
        or getattr(pad, "custom_shape", None) is not None
    ):
        return False
    hole_iu = float(getattr(pad, "hole_size", 0) or 0)
    if hole_iu <= 0.0:
        return False
    if (
        int(getattr(pad, "hole_shape", 0) or 0) == 2
        and float(getattr(pad, "slot_size", 0) or 0) <= 0.0
    ):
        return False
    layer = _copper_layer_from_key_or_name(layer_name, layer_key)
    w_iu, h_iu, shape, has_copper, has_offset = _pad_land_metrics_iu(pad, layer)
    if not has_copper:
        return True
    if shape == 10 or has_offset:
        return False
    return _land_size_eclipsed_by_hole(pad, shape, w_iu, h_iu, hole_iu)


def _gather_straddling_relief_foreign_copper(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly: AltiumPcbPolygon,
    poly_net_index: int | None,
    poly_net: str | None,
    poly_query: ManufacturingRuleQuery,
    poly_connect_query: ManufacturingRuleQuery,
    layer: DrcLayerScene,
    is_outer: bool,
    target_set: set[int],
    outline_bounds: tuple[float, float, float, float],
    search_margin_nm: float,
    emitted_foreign: set[int],
    arc_res_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool,
    use_octagons: bool,
    handled_sources: set[tuple[str, int]],
    foreign_clips: list[BaseGeometry],
    same_net_isolation: list[BaseGeometry],
    relief_moats: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    sink: _SkippedRuleSink | None = None,
) -> None:
    if layer.copper_tree is None:
        return
    ox0, oy0, ox1, oy1 = outline_bounds
    sx0, sy0, sx1, sy1 = float("inf"), float("inf"), float("-inf"), float("-inf")
    for cand in reliefs:
        bx0, by0, bx1, by1 = cand.geometry.bounds
        if bx0 < ox0 or bx1 > ox1 or by0 < oy0 or by1 > oy1:
            reach = cand.air_gap_nm + cand.conductor_width_nm
            sx0 = min(sx0, bx0 - reach)
            sy0 = min(sy0, by0 - reach)
            sx1 = max(sx1, bx1 + reach)
            sy1 = max(sy1, by1 + reach)
    if sx0 > sx1:
        return
    straddle_bounds = (sx0, sy0, sx1, sy1)
    extra_box = box(
        sx0 - search_margin_nm,
        sy0 - search_margin_nm,
        sx1 + search_margin_nm,
        sy1 + search_margin_nm,
    )
    for raw_idx in layer.copper_tree.query(extra_box):
        idx_int = int(raw_idx)
        if idx_int in emitted_foreign:
            continue
        item = layer.copper[idx_int]
        if (
            (
                item.polygon_owner_index is not None
                and item.polygon_owner_index in target_set
            )
            or item.clearance_obj == "Text"
            or _same_net(poly_net_index, poly_net, item.net_index, item.net)
        ):
            continue
        _process_copper_item(
            pcbdoc=pcbdoc,
            scene=scene,
            poly=poly,
            poly_net_index=poly_net_index,
            poly_net=poly_net,
            poly_query=poly_query,
            poly_connect_query=poly_connect_query,
            layer_name=layer.name,
            is_outer=is_outer,
            item=item,
            outline_bounds=straddle_bounds,
            arc_res_nm=arc_res_nm,
            circumscribe=circumscribe,
            optimal_void_rotation=optimal_void_rotation,
            avoid_obstacles=True,
            use_octagons=use_octagons,
            handled_sources=handled_sources,
            foreign_clips=foreign_clips,
            same_net_isolation=same_net_isolation,
            relief_moats=relief_moats,
            anchors=anchors,
            reliefs=reliefs,
            sink=sink,
        )


def _process_copper_item(
    *,
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly: AltiumPcbPolygon,
    poly_net_index: int | None,
    poly_net: str | None,
    poly_query: ManufacturingRuleQuery,
    poly_connect_query: ManufacturingRuleQuery,
    layer_name: str,
    is_outer: bool,
    item: DrcCopperItem,
    outline_bounds: tuple[float, float, float, float],
    arc_res_nm: float,
    circumscribe: bool,
    optimal_void_rotation: bool,
    avoid_obstacles: bool,
    use_octagons: bool = False,
    handled_sources: set[tuple[str, int]],
    foreign_clips: list[BaseGeometry],
    same_net_isolation: list[BaseGeometry],
    relief_moats: list[BaseGeometry],
    anchors: list[BaseGeometry],
    reliefs: list[ReliefCandidate],
    sink: _SkippedRuleSink | None = None,
) -> bool:
    if _same_net(poly_net_index, poly_net, item.net_index, item.net):
        if item.clearance_obj in {"THPad", "SMDPad", "Via"}:
            if item.clearance_obj == "THPad" and _pad_land_eclipsed_by_hole(
                pcbdoc, item.source, layer_name, item.layer_key
            ):
                return False
            if item.source is not None:
                handled_sources.add(item.source)
            if not avoid_obstacles:
                anchors.append(item.geometry)
                return False
            is_pad_obj = item.clearance_obj in {"THPad", "SMDPad"}
            dec = _resolve_manual_thermal_profile_source(
                pcbdoc, item.source, layer_name
            ) or _resolve_polygon_connect(
                pcbdoc,
                poly_connect_query,
                item.rule_query,
                item.clearance_obj,
                poly_clearance_query=poly_query,
                clearance_obj_for_fallback=item.clearance_obj,
                sink=sink,
                scene=scene,
            )
            if dec.style == "direct":
                anchors.append(item.geometry)
            elif dec.style == "no_connect":
                gap = _resolve_clearance_and_creepage_nm(
                    pcbdoc,
                    scene,
                    poly_query,
                    item.rule_query,
                    poly_net,
                    item.net,
                    item.clearance_obj,
                    is_outer,
                    nets_override="different_nets",
                    sink=sink,
                )
                foreign_clips.append(
                    _grow_for_pour(
                        item.geometry,
                        gap,
                        arc_res_nm,
                        circumscribe,
                        optimal_void_rotation,
                        sharp_rect=is_pad_obj,
                        octagon_circle=use_octagons,
                    )
                )
            else:
                moat = _grow_for_pour(
                    item.geometry,
                    dec.air_gap_nm,
                    arc_res_nm,
                    circumscribe,
                    optimal_void_rotation,
                    sharp_rect=is_pad_obj,
                    octagon_circle=use_octagons,
                )
                outer_moat = _grow_for_pour(
                    item.geometry,
                    dec.air_gap_nm + dec.conductor_width_nm * 0.5,
                    arc_res_nm,
                    circumscribe,
                    optimal_void_rotation,
                    sharp_rect=is_pad_obj,
                    octagon_circle=use_octagons,
                )
                relief_moats.append(moat)
                is_pad, pad_rot, pad_x, pad_y = (
                    _pad_relief_frame(pcbdoc, item.source, layer_name, item.layer_key)
                    if is_pad_obj
                    else (False, 0.0, 0.0, 0.0)
                )
                reliefs.append(
                    ReliefCandidate(
                        item_id=item.id,
                        geometry=item.geometry,
                        air_gap_nm=dec.air_gap_nm,
                        conductor_width_nm=dec.conductor_width_nm,
                        entries=dec.entries,
                        angle_deg=dec.angle_deg,
                        moat_geometry=moat,
                        outer_moat_geometry=outer_moat,
                        is_pad=is_pad,
                        pad_rotation_deg=pad_rot,
                        pad_x_size_nm=pad_x,
                        pad_y_size_nm=pad_y,
                        conductor_by_pad_edge=dec.conductor_by_pad_edge,
                        min_distance_nm=dec.min_distance_nm,
                        enable_min_distance=dec.enable_min_distance,
                        use_custom_relief=dec.use_custom_relief,
                    )
                )
            return False

        is_poly_child = item.polygon_owner_index is not None
        if not avoid_obstacles or _should_pour_over(
            int(getattr(poly, "pour_over_style", 0)), is_polygon_copper=is_poly_child
        ):
            if not is_poly_child:
                anchors.append(item.geometry)
        else:
            gap = _resolve_clearance_and_creepage_nm(
                pcbdoc,
                scene,
                poly_query,
                item.rule_query,
                poly_net,
                item.net,
                item.clearance_obj,
                is_outer,
                nets_override="different_nets",
                sink=sink,
            )
            same_net_isolation.append(
                _grow_item_for_pour(item, gap, arc_res_nm, circumscribe, False)
            )
        return False

    if not avoid_obstacles:
        return False
    is_pad_obj = item.clearance_obj in {"THPad", "SMDPad"}
    if item.clearance_obj == "THPad" and _pad_land_eclipsed_by_hole(
        pcbdoc, item.source, layer_name, item.layer_key
    ):
        return False
    use_opt_void = optimal_void_rotation and (is_pad_obj or item.clearance_obj == "Via")
    gap = _resolve_clearance_and_creepage_nm(
        pcbdoc,
        scene,
        poly_query,
        item.rule_query,
        poly_net,
        item.net,
        item.clearance_obj,
        is_outer,
        sink=sink,
    )
    eff_gap = gap if gap > 0.0 else 1_000.0
    pad_cull = eff_gap * 1.5 + _hatch_extra_margin_nm(poly) + 50_000.0
    ib = item.bounds
    if not _bounds_intersect(
        (ib[0] - pad_cull, ib[1] - pad_cull, ib[2] + pad_cull, ib[3] + pad_cull),
        outline_bounds,
    ):
        return False
    foreign_clips.append(
        _grow_item_for_pour(
            item,
            eff_gap,
            arc_res_nm,
            circumscribe,
            use_opt_void,
            sharp_rect=is_pad_obj,
            octagon_circle=use_octagons and (is_pad_obj or item.clearance_obj == "Via"),
        )
    )
    return True


def _hatch_extra_margin_nm(poly: AltiumPcbPolygon) -> float:
    """Upper bound on subsequent hatch clip expansion (2 * half_w under mitre_limit=2.0)."""
    hatch = str(getattr(poly, "hatch_style", "Solid") or "Solid").strip().casefold()
    if hatch in {"", "solid"}:
        return 0.0
    return max(float(getattr(poly, "track_width_mils", 10.0)) * _MIL_TO_NM, 25_400.0)


def _resolve_manual_thermal_profile_source(
    pcbdoc: AltiumPcbDoc,
    source: tuple[str, int] | None,
    layer_name: str,
) -> _ConnectDecision | None:
    if source is None:
        return None
    coll, idx = source
    prim: Any = None
    if coll == "pad" and 0 <= idx < len(pcbdoc.pads):
        prim = pcbdoc.pads[idx]
    elif coll == "via" and 0 <= idx < len(pcbdoc.vias):
        prim = pcbdoc.vias[idx]
    if prim is None:
        return None
    profiles_attr = getattr(prim, "thermal_profiles", None)
    profiles: Any = profiles_attr() if callable(profiles_attr) else profiles_attr
    if not isinstance(profiles, (list, tuple)) or not profiles:
        return None
    target_norm = "".join(ch.lower() for ch in layer_name if ch.isalnum())
    exact_match = None
    fallback_match = None
    for prof in profiles:
        if getattr(prof, "defined_type", 1) == 0:
            continue
        p_layer = int(getattr(prof, "layer", 0))
        if p_layer in {0, 74}:
            if fallback_match is None:
                fallback_match = prof
            continue
        if _legacy_signal_layer_matches(p_layer, target_norm):
            exact_match = prof
            break
    matched = exact_match if exact_match is not None else fallback_match
    if matched is None:
        return None
    style_code = int(getattr(matched, "connect_style", 0))
    if style_code == 1:
        return _ConnectDecision(style="direct")
    if style_code == 2:
        return _ConnectDecision(style="no_connect")
    return _ConnectDecision(
        style="relief",
        air_gap_nm=max(
            0.0, float(getattr(matched, "air_gap_width", 100_000)) * _IU_TO_NM
        ),
        conductor_width_nm=max(
            0.0, float(getattr(matched, "conductor_width", 100_000)) * _IU_TO_NM
        ),
        entries=max(1, min(4, int(getattr(matched, "entries", 4)))),
        angle_deg=45.0 if int(getattr(matched, "rotation", 1)) == 0 else 90.0,
        conductor_by_pad_edge=bool(getattr(matched, "conductor_by_pad_edge", False)),
        min_distance_nm=max(
            0.0, float(getattr(matched, "min_distance", 0)) * _IU_TO_NM
        ),
        enable_min_distance=bool(getattr(matched, "enable_min_distance", False)),
        use_custom_relief=bool(getattr(matched, "use_custom_relief", False)),
    )


def _has_board_outline_clearance_rule(
    pcbdoc: AltiumPcbDoc,
    poly_query: ManufacturingRuleQuery,
    sink: _SkippedRuleSink | None = None,
) -> bool:
    skipped: list[PcbRuleResolutionError] = []
    try:
        rule = select_manufacturing_rule(
            pcbdoc.rules,
            rule_kind="BoardOutlineClearance",
            query=poly_query,
            skipped=skipped,
        )
    except PcbRuleResolutionError:
        if sink is not None and skipped:
            sink.record(skipped)
        return False
    if sink is not None and skipped:
        sink.record(skipped)
    return isinstance(rule, AltiumClearanceRule)


def _select_board_outline_rule(
    pcbdoc: AltiumPcbDoc,
    query: ManufacturingRuleQuery,
    sink: _SkippedRuleSink | None = None,
) -> AltiumClearanceRule | None:
    skipped: list[PcbRuleResolutionError] = []
    try:
        rule = select_manufacturing_rule(
            pcbdoc.rules,
            rule_kind="BoardOutlineClearance",
            query=query,
            skipped=skipped,
        )
    except PcbRuleResolutionError:
        if sink is not None and skipped:
            sink.record(skipped)
        return None
    if sink is not None and skipped:
        sink.record(skipped)
    return rule if isinstance(rule, AltiumClearanceRule) else None


def _gather_board_edge_clips(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly_connect_query: ManufacturingRuleQuery,
    poly_query: ManufacturingRuleQuery,
    layer_name: str,
    poly_net: str | None,
    is_outer: bool,
    outline_bounds: tuple[float, float, float, float],
    arc_res_nm: float,
    circumscribe: bool,
    clip_parts: list[BaseGeometry],
    sink: _SkippedRuleSink | None = None,
    *,
    outer_board_clips: list[BaseGeometry] | None = None,
) -> None:
    if not scene.board_edges:
        return
    outer_rule = _select_board_outline_rule(pcbdoc, poly_connect_query, sink)
    cutout_rule = _select_board_outline_rule(pcbdoc, poly_query, sink)
    for edge in scene.board_edges:
        if edge.is_outer:
            if outer_rule is None:
                continue
            gap = scene.clearance_pair_nm(
                outer_rule, "Poly", edge.kind, board_outline=True
            )
        else:
            boc_gap = (
                scene.clearance_pair_nm(
                    cutout_rule, "Poly", edge.kind, board_outline=True
                )
                if cutout_rule is not None
                else 0.0
            )
            cut_query = scene.board_cutout_rule_query(layer_name, edge.bounds)
            clr_gap = _resolve_clearance_and_creepage_nm(
                pcbdoc,
                scene,
                poly_query,
                cut_query,
                poly_net,
                None,
                "Region",
                is_outer,
                nets_override="different_nets",
                sink=sink,
            )
            gap = max(boc_gap, clr_gap)
        if gap > 0.0 and _bounds_intersect(
            (
                edge.bounds[0] - gap,
                edge.bounds[1] - gap,
                edge.bounds[2] + gap,
                edge.bounds[3] + gap,
            ),
            outline_bounds,
        ):
            grown = _grow_for_pour(edge.boundary, gap, arc_res_nm, circumscribe, False)
            if edge.is_outer and outer_board_clips is not None:
                outer_board_clips.append(grown)
            else:
                clip_parts.append(grown)


def _localize_room_query(
    poly_query: ManufacturingRuleQuery,
    obs_query: ManufacturingRuleQuery,
) -> ManufacturingRuleQuery:
    poly_rooms = {
        r.casefold()
        for r in (*(poly_query.within_rooms or ()), *(poly_query.touches_rooms or ()))
    }
    if not poly_rooms:
        return poly_query
    within = (
        tuple(r for r in obs_query.within_rooms if r.casefold() in poly_rooms)
        if obs_query.within_rooms is not None
        else None
    )
    touches = (
        tuple(r for r in obs_query.touches_rooms if r.casefold() in poly_rooms)
        if obs_query.touches_rooms is not None
        else None
    )
    return replace(
        poly_query,
        bounding_rectangle_mils=obs_query.bounding_rectangle_mils,
        within_rooms=within,
        touches_rooms=touches,
    )


def _resolve_clearance_and_creepage_nm(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly_query: ManufacturingRuleQuery,
    obs_query: ManufacturingRuleQuery,
    poly_net: str | None,
    obs_net: str | None,
    obs_obj: ClearanceObjectKind | None,
    is_outer: bool,
    nets_override: Literal["different_nets"] | None = None,
    sink: _SkippedRuleSink | None = None,
) -> float:
    if nets_override is not None:
        nets = nets_override
    else:
        rel = scene.net_relationship(poly_net, obs_net)
        nets = "different_nets" if rel == "same_net" else rel
    clr = 0.0
    skipped: list[PcbRuleResolutionError] = []
    clearance_rules = scene.prepared_binary_rules("Clearance")
    local_poly = _localize_room_query(poly_query, obs_query)
    rule = clearance_rules.select(local_poly, obs_query, nets, "same_layer", skipped)
    if sink is not None and skipped:
        sink.record(skipped)
    if isinstance(rule, AltiumClearanceRule):
        if obs_obj is None:
            generic = _clearance_generic_source_units(rule, f"rule.{rule.index}")
            clr = max(0.0, float(generic) * _IU_TO_NM)
        else:
            clr = scene.clearance_pair_nm(rule, "Poly", obs_obj)

    creep = _resolve_creepage_nm(scene, local_poly, obs_query, nets, is_outer, sink)
    return max(clr, creep)


def _resolve_isolation_clearance_opt_nm(
    pcbdoc: AltiumPcbDoc,
    poly_query: ManufacturingRuleQuery,
    obs_query: ManufacturingRuleQuery,
    obs_obj: ClearanceObjectKind,
    sink: _SkippedRuleSink | None = None,
    *,
    scene: DrcScene | None = None,
) -> float | None:
    skipped: list[PcbRuleResolutionError] = []
    local_poly = _localize_room_query(poly_query, obs_query)
    if scene is not None:
        rule = scene.prepared_binary_rules("Clearance").select(
            local_poly, obs_query, "different_nets", "same_layer", skipped
        )
    else:
        layer_ref = local_poly.layer_name or "signal"
        bquery = ManufacturingBinaryRuleQuery(
            first_occurrence_ref="pour",
            first=local_poly,
            first_layer_occurrence_ref=layer_ref,
            second_occurrence_ref="obstacle",
            second=obs_query,
            second_layer_occurrence_ref=layer_ref,
            region_or_substack_ref="board",
            net_relationship="different_nets",
            layer_relationship="same_layer",
        )
        try:
            rule = select_manufacturing_binary_rule(
                pcbdoc.rules, rule_kind="Clearance", query=bquery, skipped=skipped
            )
        except PcbRuleResolutionError:
            rule = None
    if sink is not None and skipped:
        sink.record(skipped)
    if isinstance(rule, AltiumClearanceRule):
        if scene is not None:
            return scene.clearance_pair_nm(rule, "Poly", obs_obj)
        return _clearance_for_pair_nm(rule, "Poly", obs_obj)
    return None


def _resolve_creepage_nm(
    scene: DrcScene,
    poly_query: ManufacturingRuleQuery,
    obs_query: ManufacturingRuleQuery,
    nets: Any,
    is_outer: bool,
    sink: _SkippedRuleSink | None = None,
) -> float:
    creep_rules = scene.prepared_binary_rules("Creepage")
    if not creep_rules.rules:
        return 0.0
    skipped: list[PcbRuleResolutionError] = []
    rule = creep_rules.select(poly_query, obs_query, nets, "same_layer", skipped)
    if sink is not None and skipped:
        sink.record(skipped)
    if rule is None:
        return 0.0
    raw = rule.raw_record
    if str(raw.get("APPLYTOPOLYGONPOUR", "FALSE")).strip().upper() != "TRUE":
        return 0.0
    if (
        not is_outer
        and str(raw.get("IGNOREINTERNALLAYERS", "FALSE")).strip().upper() == "TRUE"
    ):
        return 0.0
    return max(0.0, _parse_length_nm(str(raw.get("DISTANCE", "0"))))


def _resolve_polygon_connect(
    pcbdoc: AltiumPcbDoc,
    poly_query: ManufacturingRuleQuery,
    pad_query: ManufacturingRuleQuery,
    clearance_obj: ClearanceObjectKind,
    *,
    poly_clearance_query: ManufacturingRuleQuery | None = None,
    clearance_obj_for_fallback: ClearanceObjectKind | None = None,
    sink: _SkippedRuleSink | None = None,
    scene: DrcScene | None = None,
) -> _ConnectDecision:
    skipped: list[PcbRuleResolutionError] = []
    if scene is not None:
        rule = scene.prepared_binary_rules("PolygonConnect").select(
            pad_query, poly_query, "same_net", "same_layer", skipped
        )
    else:
        layer_ref = poly_query.layer_name or "signal"
        bquery = ManufacturingBinaryRuleQuery(
            first_occurrence_ref="pad",
            first=pad_query,
            first_layer_occurrence_ref=layer_ref,
            second_occurrence_ref="pour",
            second=poly_query,
            second_layer_occurrence_ref=layer_ref,
            region_or_substack_ref="board",
            net_relationship="same_net",
            layer_relationship="same_layer",
        )
        try:
            rule = select_manufacturing_binary_rule(
                pcbdoc.rules, rule_kind="PolygonConnect", query=bquery, skipped=skipped
            )
        except PcbRuleResolutionError:
            rule = None
    if sink is not None and skipped:
        sink.record(skipped)
    if rule is None:
        return _ConnectDecision(style="relief", air_gap_nm=0.0)
    prefix = {"THPad": "THPAD.", "SMDPad": "SMDPAD.", "Via": "VIA."}.get(
        clearance_obj, ""
    )
    raw = rule.raw_record

    def _get_opt(key: str) -> str | None:
        val = raw.get(f"{prefix}{key}")
        if val is not None and str(val).strip() != "":
            return str(val).strip()
        val2 = raw.get(key)
        if val2 is not None and str(val2).strip() != "":
            return str(val2).strip()
        return None

    def _get(key: str, default: str) -> str:
        found = _get_opt(key)
        return found if found is not None else default

    style_tok = _get("CONNECTSTYLE", "Relief").lower()
    if style_tok == "direct":
        return _ConnectDecision(style="direct")
    if style_tok in {"noconnect", "none", "no connect"}:
        return _ConnectDecision(style="no_connect")

    explicit_gap = _get_opt("AIRGAPWIDTH") or _get_opt("RELIEFAIRGAP")
    if explicit_gap is not None:
        air_gap_nm = _parse_length_nm(explicit_gap)
    elif poly_clearance_query is not None and clearance_obj_for_fallback is not None:
        cl_nm = _resolve_isolation_clearance_opt_nm(
            pcbdoc,
            poly_clearance_query,
            pad_query,
            clearance_obj_for_fallback,
            sink,
            scene=scene,
        )
        air_gap_nm = cl_nm if cl_nm is not None else _DEFAULT_RELIEF_AIR_GAP_NM
    else:
        air_gap_nm = _DEFAULT_RELIEF_AIR_GAP_NM
    width_nm = _parse_length_nm(_get("RELIEFCONDUCTORWIDTH", "10mil"))
    try:
        entries = max(1, min(4, int(_get("RELIEFENTRIES", "4"))))
    except ValueError:
        entries = 4
    angle_tok = _get("POLYGONRELIEFANGLE", "90 Angle").lower()
    angle_deg = (
        45.0
        if "45" in angle_tok
        else (
            0.0
            if angle_tok.startswith("0")
            else (135.0 if "135" in angle_tok else 90.0)
        )
    )
    return _ConnectDecision(
        style="relief",
        air_gap_nm=air_gap_nm,
        conductor_width_nm=width_nm,
        entries=entries,
        angle_deg=angle_deg,
    )


def _resolve_neck_width_nm(
    pcbdoc: AltiumPcbDoc,
    poly: AltiumPcbPolygon,
    poly_query: ManufacturingRuleQuery,
    sink: _SkippedRuleSink | None = None,
) -> float:
    saved_nm = max(
        0.0, float(getattr(poly, "neck_width_threshold_mils", 5.0)) * _MIL_TO_NM
    )
    if not bool(getattr(poly, "neck_width_from_rule", False)):
        return saved_nm
    skipped: list[PcbRuleResolutionError] = []
    try:
        rule = select_manufacturing_rule(
            pcbdoc.rules, rule_kind="Width", query=poly_query, skipped=skipped
        )
    except PcbRuleResolutionError:
        if sink is not None and skipped:
            sink.record(skipped)
        return saved_nm
    if sink is not None and skipped:
        sink.record(skipped)
    if rule is None:
        return saved_nm
    min_raw = str(rule.raw_record.get("MINLIMIT", "")).strip()
    return _parse_length_nm(min_raw) if min_raw else saved_nm


def _max_pour_clearance_nm(pcbdoc: AltiumPcbDoc) -> float:
    max_nm = _DEFAULT_CLEARANCE_NM
    for rule in pcbdoc.rules:
        if not rule.enabled:
            continue
        rk = rule.rule_kind.strip().casefold()
        if rk == "clearance" and isinstance(rule, AltiumClearanceRule):
            rule_ref = f"rule.{rule.index}"
            generic = _clearance_generic_source_units(rule, rule_ref)
            max_nm = max(max_nm, float(generic) * _IU_TO_NM)
            for entry in _clearance_object_pairs(rule, rule_ref, "clearance"):
                max_nm = max(max_nm, float(entry.clearance_source_units) * _IU_TO_NM)
        elif (
            rk == "creepage"
            and str(rule.raw_record.get("APPLYTOPOLYGONPOUR", "")).strip().upper()
            == "TRUE"
        ):
            max_nm = max(
                max_nm, _parse_length_nm(str(rule.raw_record.get("DISTANCE", "0")))
            )
        elif rk == "polygonconnect":
            for k in (
                "AIRGAPWIDTH",
                "THPAD.AIRGAPWIDTH",
                "SMDPAD.AIRGAPWIDTH",
                "VIA.AIRGAPWIDTH",
            ):
                raw = rule.raw_record.get(k)
                if raw is not None:
                    max_nm = max(max_nm, _parse_length_nm(str(raw)))
    return max_nm


def _sorted_active_polygon_indices(
    pcbdoc: AltiumPcbDoc, filter_indices: tuple[int, ...] | None
) -> list[int]:
    allowed = set(filter_indices) if filter_indices is not None else None
    items = [
        (int(getattr(p, "pour_index", -1)), idx)
        for idx, p in enumerate(pcbdoc.polygons)
        if is_active_signal_pour(p) and (allowed is None or idx in allowed)
    ]
    items.sort()
    return [idx for _, idx in items]


def _legacy_signal_layer_matches(p_layer: int, target_norm: str) -> bool:
    if p_layer == 1:
        return target_norm in {"top", "toplayer"}
    if p_layer == 32:
        return target_norm in {"bottom", "bottomlayer"}
    if 2 <= p_layer <= 31:
        mid_num = p_layer - 1
        return target_norm in {
            f"mid{mid_num}",
            f"midlayer{mid_num}",
            f"signal{mid_num}",
            f"layer{p_layer}",
        }
    return False


_NAMED_POLYGON_RE = re.compile(r"IsNamedPolygon\s*\(\s*'([^']+)'\s*\)", re.IGNORECASE)


def _deduplicated_polygon_authority(pcbdoc: AltiumPcbDoc) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        trimmed = raw.strip()
        if not trimmed:
            return
        key = _ascii_fold(trimmed)
        if key not in seen:
            seen.add(key)
            out.append(trimmed)

    for poly in pcbdoc.polygons:
        _add(str(getattr(poly, "name", "") or ""))
    for rule in pcbdoc.rules:
        if not rule.enabled or rule.rule_kind.strip().casefold() != "polygonconnect":
            continue
        for scope in (rule.scope1_expression, rule.scope2_expression):
            for match in _NAMED_POLYGON_RE.finditer(scope):
                _add(match.group(1))
    return tuple(out)


def _collect_rigid_flex_layer_domains(
    view: object,
    scene: DrcScene,
) -> dict[str, BaseGeometry]:
    stackup_fn = getattr(view, "stackup", None)
    regions_fn = getattr(view, "regions", None)
    if not callable(stackup_fn) or not callable(regions_fn):
        return {}
    stackup: Any = stackup_fn()
    regions: Any = regions_fn()
    if stackup is None or not regions:
        return {}
    distinct_subs = {
        getattr(r, "substack", None) for r in regions if getattr(r, "substack", None)
    }
    if len(distinct_subs) <= 1:
        return {}
    row_to_key: dict[str, str] = {}
    for row in getattr(stackup, "rows", ()) or ():
        rk = getattr(row, "layer_key", None)
        if isinstance(rk, str) and rk:
            row_to_key[str(row.id)] = rk
    sub_layers: dict[str, set[str]] = {}
    for sub in getattr(stackup, "substacks", ()) or ():
        keys = {
            row_to_key[str(rid)]
            for rid in (getattr(sub, "rows", ()) or ())
            if str(rid) in row_to_key
        }
        sub_layers[str(sub.id)] = keys
    identity = GeomAffine2D(a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0)
    domains: dict[str, BaseGeometry] = {}
    for layer in scene.layers:
        if layer.is_plane:
            continue
        matched: list[BaseGeometry] = []
        unmatched = 0
        for reg in regions:
            sid = getattr(reg, "substack", None)
            if not sid:
                continue
            if layer.key in sub_layers.get(str(sid), ()):
                geom = shape_polygon(shape_from_geometry(reg.outline, identity))
                if not geom.is_empty:
                    matched.append(geom)
            else:
                unmatched += 1
        if matched and unmatched > 0:
            domains[layer.key] = unary_union(matched)
    return domains


def _canonical_polygon_name(
    raw_name: str | None, authority: tuple[str, ...]
) -> str | None:
    if not raw_name or not raw_name.strip():
        return None
    folded = _ascii_fold(raw_name.strip())
    for candidate in authority:
        if _ascii_fold(candidate) == folded:
            return candidate
    return raw_name.strip()


def _build_polygon_connect_query(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly_idx: int,
    poly: AltiumPcbPolygon,
    layer: DrcLayerScene,
    polygon_authority: tuple[str, ...],
) -> ManufacturingRuleQuery:
    base = next((p.rule_query for p in scene.polygons if p.index == poly_idx), None)
    net_name = _poly_net_name(pcbdoc, poly)
    canonical_name = _canonical_polygon_name(poly.name, polygon_authority)
    if base is not None:
        return ManufacturingRuleQuery(
            object_kind="polygon",
            net_name=net_name,
            in_any_net=net_name is not None,
            layer_name=layer.name,
            layer_position=base.layer_position,
            layer_class_names=base.layer_class_names,
            net_class_names=base.net_class_names,
            net_class_authority_names=base.net_class_authority_names,
            component_ownership_exact=True,
            in_component=False,
            component_designator=None,
            component_footprint=None,
            component_class_names=(),
            component_class_authority_names=base.component_class_authority_names,
            pad_class_names=(),
            pad_class_authority_names=base.pad_class_authority_names,
            polygon_definition_name=canonical_name,
            polygon_definition_authority_names=polygon_authority,
            polygon_class_names=base.polygon_class_names,
            copper_layer="signal",
            in_polygon=False,
            keepout=False,
            is_board_cutout=False,
            union_names=(),
            bounding_rectangle_mils=base.bounding_rectangle_mils,
            differential_pair_known=base.differential_pair_known,
            differential_pair_name=base.differential_pair_name,
            differential_pair_class_names=base.differential_pair_class_names,
            within_rooms=base.within_rooms,
            touches_rooms=base.touches_rooms,
            board_unit=base.board_unit,
            board_origin_mils=base.board_origin_mils,
        )
    board = getattr(pcbdoc, "board", None)
    origin_mils = (
        (float(getattr(board, "origin_x", 0.0)), float(getattr(board, "origin_y", 0.0)))
        if board is not None
        else (0.0, 0.0)
    )
    return ManufacturingRuleQuery(
        object_kind="polygon",
        net_name=net_name,
        in_any_net=net_name is not None,
        layer_name=layer.name,
        layer_class_names=("All Layers", "Electrical Layers", "Signal Layers"),
        net_class_names=(),
        net_class_authority_names=(),
        component_ownership_exact=True,
        in_component=False,
        component_class_names=(),
        component_class_authority_names=(),
        pad_class_names=(),
        pad_class_authority_names=(),
        polygon_definition_name=canonical_name,
        polygon_definition_authority_names=polygon_authority,
        polygon_class_names=(),
        copper_layer="signal",
        in_polygon=False,
        keepout=False,
        is_board_cutout=False,
        union_names=(),
        differential_pair_known=True,
        within_rooms=(),
        touches_rooms=(),
        board_origin_mils=origin_mils,
    )


def _build_pour_copper_query(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    poly_idx: int,
    poly: AltiumPcbPolygon,
    layer: DrcLayerScene,
) -> ManufacturingRuleQuery:
    base = next((p.rule_query for p in scene.polygons if p.index == poly_idx), None)
    net_name = _poly_net_name(pcbdoc, poly)
    if base is not None:
        return ManufacturingRuleQuery(
            object_kind="region",
            net_name=net_name,
            in_any_net=net_name is not None,
            layer_name=layer.name,
            layer_position=base.layer_position,
            layer_class_names=base.layer_class_names,
            net_class_names=base.net_class_names,
            net_class_authority_names=base.net_class_authority_names,
            component_ownership_exact=True,
            in_component=False,
            component_designator=None,
            component_footprint=None,
            component_class_names=(),
            component_class_authority_names=base.component_class_authority_names,
            pad_class_names=(),
            pad_class_authority_names=base.pad_class_authority_names,
            in_polygon=True,
            polygon_owner_name=poly.name or None,
            polygon_class_names=base.polygon_class_names,
            copper_layer="signal",
            keepout=False,
            is_board_cutout=False,
            union_names=(),
            bounding_rectangle_mils=base.bounding_rectangle_mils,
            differential_pair_known=base.differential_pair_known,
            differential_pair_name=base.differential_pair_name,
            differential_pair_class_names=base.differential_pair_class_names,
            within_rooms=base.within_rooms,
            touches_rooms=base.touches_rooms,
            board_unit=base.board_unit,
            board_origin_mils=base.board_origin_mils,
        )
    board = getattr(pcbdoc, "board", None)
    origin_mils = (
        (float(getattr(board, "origin_x", 0.0)), float(getattr(board, "origin_y", 0.0)))
        if board is not None
        else (0.0, 0.0)
    )
    return ManufacturingRuleQuery(
        object_kind="region",
        net_name=net_name,
        in_any_net=net_name is not None,
        layer_name=layer.name,
        layer_class_names=("All Layers", "Electrical Layers", "Signal Layers"),
        net_class_names=(),
        net_class_authority_names=(),
        component_ownership_exact=True,
        in_component=False,
        component_class_names=(),
        component_class_authority_names=(),
        pad_class_names=(),
        pad_class_authority_names=(),
        polygon_class_names=(),
        in_polygon=True,
        polygon_owner_name=poly.name or None,
        copper_layer="signal",
        keepout=False,
        is_board_cutout=False,
        union_names=(),
        differential_pair_known=True,
        within_rooms=(),
        touches_rooms=(),
        board_origin_mils=origin_mils,
    )


def _board_profile_polygons(view: object) -> tuple[Polygon | None, list[Polygon]]:
    profile_fn = getattr(view, "profile", None)
    if not callable(profile_fn):
        return None, []
    raw_profile: Any = profile_fn()
    if raw_profile is None:
        return None, []
    identity = GeomAffine2D(a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0)
    outer_geom = shape_polygon(shape_from_geometry(raw_profile.outer, identity))
    outer = (
        outer_geom
        if isinstance(outer_geom, Polygon) and not outer_geom.is_empty
        else None
    )
    cutouts: list[Polygon] = []
    raw_cutouts = () if raw_profile.cutouts is UNSET else raw_profile.cutouts
    for cut in raw_cutouts:
        c_geom = shape_polygon(shape_from_geometry(cut.ring, identity))
        cutouts.extend(extract_polygons(c_geom))
    return outer, cutouts


def _poly_net_index(pcbdoc: AltiumPcbDoc, poly: AltiumPcbPolygon) -> int | None:
    net_idx = getattr(poly, "net", None)
    if isinstance(net_idx, int) and 0 <= net_idx < len(pcbdoc.nets):
        return net_idx
    return None


def _poly_net_name(pcbdoc: AltiumPcbDoc, poly: AltiumPcbPolygon) -> str | None:
    net_idx = _poly_net_index(pcbdoc, poly)
    if net_idx is not None:
        return pcbdoc.nets[net_idx].name
    return None


def _is_outer_layer(scene: DrcScene, layer: DrcLayerScene) -> bool:
    if not scene.layers:
        return True
    return layer.key == scene.layers[0].key or layer.key == scene.layers[-1].key


def _same_named_net(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and _ascii_fold(a) == _ascii_fold(b)


def _same_net(
    idx_a: int | None,
    name_a: str | None,
    idx_b: int | None,
    name_b: str | None,
) -> bool:
    if idx_a is not None and idx_b is not None:
        return idx_a == idx_b
    return _same_named_net(name_a, name_b)


def _should_pour_over(style: int, *, is_polygon_copper: bool) -> bool:
    if style == 1:
        return True
    if style == 2:
        return is_polygon_copper
    return False


def _parse_length_nm(token: str) -> float:
    text = token.strip().lower()
    if not text:
        return 0.0
    if text.endswith("mil"):
        try:
            return float(text[:-3].strip()) * _MIL_TO_NM
        except ValueError:
            return 0.0
    if text.endswith("mm"):
        try:
            return float(text[:-2].strip()) * 1_000_000.0
        except ValueError:
            return 0.0
    if text.endswith("in"):
        try:
            return float(text[:-2].strip()) * 25_400_000.0
        except ValueError:
            return 0.0
    try:
        return float(text) * _IU_TO_NM
    except ValueError:
        return 0.0
