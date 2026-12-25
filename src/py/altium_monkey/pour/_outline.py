"""Polygon outline decoding, cutout gathering, and keepout extraction."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
import math
from typing import TYPE_CHECKING, Any

from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry

from altium_monkey.altium_pcb_enums import PcbRegionKind
from altium_monkey.altium_record_pcb__polygon import (
    AltiumPcbPolygon,
    PcbPolygonVertex,
)
from altium_monkey.altium_record_types import PcbLayer

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.drc._arc_math import ArcSpec
    from altium_monkey.drc._scene import ClearanceObjectKind, DrcScene
    from altium_monkey.fab.view.rule_resolution import ManufacturingRuleQuery


@dataclass(frozen=True, slots=True)
class KeepoutObstacle:
    """Copper-restricting keepout obstacle with full source primitive rule query."""

    geometry: BaseGeometry
    bounds: tuple[float, float, float, float]
    rule_query: ManufacturingRuleQuery
    clearance_obj: ClearanceObjectKind | None
    source: tuple[str, int] | None = None
    keepout_restrictions: int = 0x1F
    arc_spec: ArcSpec | None = None

_MIL_TO_NM = 25_400.0
_IU_TO_NM = 2.54
_COPPER_KEEPOUT_BIT = 0x04
_CHORD_NM = 500.0


def is_active_signal_pour(poly: AltiumPcbPolygon) -> bool:
    """Whether a Polygons6 record is an active signal-layer copper pour."""
    poly_type = str(getattr(poly, "polygon_type", "Polygon") or "Polygon").strip().lower()
    if poly_type not in {"", "polygon"}:
        return False
    return not (
        bool(getattr(poly, "keepout", False))
        or bool(getattr(poly, "shelved", False))
        or bool(getattr(poly, "polygon_outline", False))
    )


def decode_polygon_outline(poly: AltiumPcbPolygon) -> Polygon | None:
    """Decode a Polygons6 outline (lines and arcs) into a board-nm Shapely Polygon."""
    edges = _resolve_outline_edges(list(getattr(poly, "outline", ())))
    if len(edges) < 2:
        return None

    pts: list[tuple[float, float]] = []
    for p_from, p_to, desc in edges:
        _push_distinct(pts, p_from)
        if desc.kind == 1 and desc.radius_mils > 0.0:
            center = (desc.center_x_mils * _MIL_TO_NM, desc.center_y_mils * _MIL_TO_NM)
            radius = desc.radius_mils * _MIL_TO_NM
            _append_arc_points(
                pts,
                p_from,
                p_to,
                center,
                radius,
                desc.start_angle,
                desc.end_angle,
            )

    if len(pts) < 3:
        return None
    poly_geom = Polygon(pts)
    if not poly_geom.is_valid:
        poly_geom = poly_geom.buffer(0)
    if poly_geom.is_empty:
        return None
    if isinstance(poly_geom, Polygon):
        return poly_geom if poly_geom.area >= 1.0 else None
    if isinstance(poly_geom, MultiPolygon):
        largest = max(poly_geom.geoms, key=lambda g: g.area, default=None)
        if largest is not None and largest.area >= 1.0:
            return largest
    return None


def _strip_reserved_trailing_row(
    raw: list[PcbPolygonVertex],
) -> list[PcbPolygonVertex]:
    if (
        len(raw) >= 4
        and abs(raw[-1].x_mils) < 1e-9
        and abs(raw[-1].y_mils) < 1e-9
        and (abs(raw[0].x_mils) >= 1e-9 or abs(raw[0].y_mils) >= 1e-9)
        and raw[-1].kind == 0
    ):
        return raw[:-1]
    return raw


def _resolve_outline_edges(
    raw: list[PcbPolygonVertex],
) -> list[tuple[tuple[float, float], tuple[float, float], PcbPolygonVertex]]:
    rows = _strip_reserved_trailing_row(raw)
    if len(rows) < 3:
        return []
    repeated = (
        abs(rows[0].x_mils - rows[-1].x_mils) < 1e-6
        and abs(rows[0].y_mils - rows[-1].y_mils) < 1e-6
    )
    edge_count = len(rows) - 1 if repeated else len(rows)
    has_arc = any(r.kind == 1 and r.radius_mils > 0.0 for r in rows)
    if has_arc:
        incoming = _arc_attachment_fits(rows, edge_count, True) or not _arc_attachment_fits(
            rows, edge_count, False
        )
    else:
        incoming = True
    edges: list[tuple[tuple[float, float], tuple[float, float], PcbPolygonVertex]] = []
    n = len(rows)
    for idx in range(edge_count):
        nxt_idx = (idx + 1) % n
        p_from = (rows[idx].x_mils * _MIL_TO_NM, rows[idx].y_mils * _MIL_TO_NM)
        p_to = (rows[nxt_idx].x_mils * _MIL_TO_NM, rows[nxt_idx].y_mils * _MIL_TO_NM)
        desc = rows[nxt_idx] if incoming else rows[idx]
        edges.append((p_from, p_to, desc))
    return edges


def _arc_attachment_fits(
    rows: list[PcbPolygonVertex], edge_count: int, incoming: bool
) -> bool:
    checked = 0
    n = len(rows)
    for idx in range(edge_count):
        nxt_idx = (idx + 1) % n
        desc = rows[nxt_idx] if incoming else rows[idx]
        if desc.kind != 1 or desc.radius_mils <= 0.0:
            continue
        checked += 1
        p_from = (rows[idx].x_mils * _MIL_TO_NM, rows[idx].y_mils * _MIL_TO_NM)
        p_to = (rows[nxt_idx].x_mils * _MIL_TO_NM, rows[nxt_idx].y_mils * _MIL_TO_NM)
        cx, cy = desc.center_x_mils * _MIL_TO_NM, desc.center_y_mils * _MIL_TO_NM
        radius = desc.radius_mils * _MIL_TO_NM
        tol = max(radius * 0.02, 5_000.0)
        if (
            math.hypot(p_to[0] - p_from[0], p_to[1] - p_from[1]) <= 1.0
            or abs(math.hypot(p_from[0] - cx, p_from[1] - cy) - radius) > tol
            or abs(math.hypot(p_to[0] - cx, p_to[1] - cy) - radius) > tol
        ):
            return False
        a_from = math.degrees(math.atan2(p_from[1] - cy, p_from[0] - cx)) % 360.0
        a_to = math.degrees(math.atan2(p_to[1] - cy, p_to[0] - cx)) % 360.0
        sa = desc.start_angle % 360.0
        ea = desc.end_angle % 360.0
        direct = _angle_diff(a_from, sa) <= 2.0 and _angle_diff(a_to, ea) <= 2.0
        reversed_fit = _angle_diff(a_from, ea) <= 2.0 and _angle_diff(a_to, sa) <= 2.0
        if not (direct or reversed_fit):
            return False
    return checked > 0


def resolve_polygon_layer_keys(
    poly: AltiumPcbPolygon, scene: DrcScene
) -> list[str]:
    """Resolve a polygon's target layer to its single signal conductor layer."""
    conductor = [(layer.key, layer.name) for layer in scene.layers if not layer.is_plane]
    return resolve_polygon_layer_keys_from_lookup(poly, conductor)


def resolve_polygon_layer_keys_from_lookup(
    poly: AltiumPcbPolygon, conductor: Sequence[tuple[str, str]]
) -> list[str]:
    """Resolve a polygon's target layer against a precomputed `(key, name)` list."""
    raw_name = str(getattr(poly, "layer", "") or "")
    state_fn = getattr(poly, "layer_state", None)
    if callable(state_fn):
        try:
            state: Any = state_fn()
            raw_name = str(state.ref.name)
        except Exception:
            pass
    norm = _normalize_layer_token(raw_name)
    if "multilayer" in norm or "keepout" in norm:
        return []
    for key, name in conductor:
        if _normalize_layer_token(name) == norm or _normalize_layer_token(key) == norm:
            return [key]
    return []


def _is_polygon_cutout_region(region: object) -> bool:
    kind = getattr(region, "kind", 0)
    if isinstance(kind, PcbRegionKind):
        return kind == PcbRegionKind.POLYGON_CUTOUT
    return int(kind) == 1 and not bool(getattr(region, "is_board_cutout", False))


def _is_copper_region(region: object) -> bool:
    kind = getattr(region, "kind", 0)
    if isinstance(kind, PcbRegionKind):
        return kind == PcbRegionKind.COPPER
    return int(kind) == 0 and not bool(getattr(region, "is_board_cutout", False))


def collect_polygon_cutouts(
    pcbdoc: AltiumPcbDoc, scene: DrcScene
) -> dict[str, list[BaseGeometry]]:
    """Collect PolygonCutout regions keyed by conductor layer key."""
    conductor = [(layer.key, layer.name) for layer in scene.layers if not layer.is_plane]
    by_layer: dict[str, list[BaseGeometry]] = {}
    sbr = getattr(pcbdoc, "shapebased_regions", None) or ()
    regions_src = sbr if sbr else pcbdoc.regions
    for region in regions_src:
        if bool(getattr(region, "is_keepout", False)):
            continue
        if not _is_polygon_cutout_region(region):
            continue
        geom = _region_polygon_nm(region)
        if geom is None or geom.is_empty:
            continue
        layer_token = _primitive_layer_name(region)
        for key in _match_layer_keys(layer_token, conductor):
            by_layer.setdefault(key, []).append(geom)
    return by_layer


def _bounds4(g: BaseGeometry) -> tuple[float, float, float, float]:
    b = g.bounds
    return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))


def _keepout_display_name(pcbdoc: AltiumPcbDoc) -> str:
    board = getattr(pcbdoc, "board", None)
    raw_record = getattr(board, "raw_record", None)
    if isinstance(raw_record, dict):
        name = str(raw_record.get("LAYER56NAME", "") or "").strip()
        if name:
            return name
    for entry in getattr(board, "v9_layer_cache", None) or ():
        if getattr(entry, "layer_id", None) == 56:
            name = str(getattr(entry, "name", "") or "").strip()
            if name:
                return name
    return "Keep-Out Layer"


def _keepout_query_layer_name(
    raw_layer: str,
    matched_keys: list[str],
    name_by_key: dict[str, str],
    keepout_display_name: str = "Keep-Out Layer",
) -> str:
    norm = _normalize_layer_token(raw_layer)
    if "keepout" in norm:
        return keepout_display_name
    if "multilayer" in norm:
        return raw_layer
    if len(matched_keys) == 1 and matched_keys[0] in name_by_key:
        return name_by_key[matched_keys[0]]
    return raw_layer


def _keepout_mask_cached(
    prim: object,
    require_copper_bit: bool,
    cache: dict[tuple[type, object, object, object], bool],
) -> int:
    if bool(getattr(prim, "is_keepout", False)):
        raw = getattr(prim, "keepout_restrictions", None)
        mask = 0x1F if raw is None else (int(raw) if isinstance(raw, int) else 0)
    else:
        key = (
            type(prim),
            getattr(prim, "layer", None),
            getattr(prim, "v7_layer_id", None),
            getattr(prim, "v7_layer", getattr(prim, "layer_v7", None)),
        )
        cached = cache.get(key)
        if cached is None:
            cached = "keepout" in _normalize_layer_token(_primitive_layer_name(prim))
            cache[key] = cached
        mask = 0x1F if cached else 0
    if require_copper_bit and (mask & _COPPER_KEEPOUT_BIT) == 0:
        return 0
    return mask


def _append_keepout_tracks_and_arcs(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    conductor: list[tuple[str, str]],
    name_by_key: dict[str, str],
    require_copper_bit: bool,
    cache: dict[tuple[type, object, object, object], bool],
    by_layer: dict[str, list[KeepoutObstacle]],
    keepout_display_name: str,
) -> None:
    for idx, track in enumerate(pcbdoc.tracks):
        ko_mask = _keepout_mask_cached(track, require_copper_bit, cache)
        if ko_mask == 0:
            continue
        p1 = (
            float(getattr(track, "start_x", getattr(track, "x1", 0))) * _IU_TO_NM,
            float(getattr(track, "start_y", getattr(track, "y1", 0))) * _IU_TO_NM,
        )
        p2 = (
            float(getattr(track, "end_x", getattr(track, "x2", 0))) * _IU_TO_NM,
            float(getattr(track, "end_y", getattr(track, "y2", 0))) * _IU_TO_NM,
        )
        half = max(float(track.width) * _IU_TO_NM * 0.5, 0.5)
        geom = (
            Point(p1).buffer(half)
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) <= 1.0
            else LineString([p1, p2]).buffer(half)
        )
        raw_layer = _primitive_layer_name(track)
        matched = _match_layer_keys(raw_layer, conductor)
        if not matched:
            continue
        b = _bounds4(geom)
        q = scene.keepout_primitive_rule_query(
            ("track", idx),
            "track",
            _keepout_query_layer_name(
                raw_layer, matched, name_by_key, keepout_display_name
            ),
            b,
        )
        obs = KeepoutObstacle(
            geometry=geom,
            bounds=b,
            rule_query=q,
            clearance_obj="Track",
            source=("track", idx),
            keepout_restrictions=ko_mask,
        )
        for key in matched:
            by_layer.setdefault(key, []).append(obs)

    from altium_monkey.drc._scene import _arc_spec_from_pcb_arc

    for idx, arc in enumerate(pcbdoc.arcs):
        ko_mask = _keepout_mask_cached(arc, require_copper_bit, cache)
        if ko_mask == 0:
            continue
        geom = _arc_band_nm(arc)
        if geom is None or geom.is_empty:
            continue
        raw_layer = _primitive_layer_name(arc)
        matched = _match_layer_keys(raw_layer, conductor)
        if not matched:
            continue
        b = _bounds4(geom)
        q = scene.keepout_primitive_rule_query(
            ("arc", idx),
            "arc",
            _keepout_query_layer_name(
                raw_layer, matched, name_by_key, keepout_display_name
            ),
            b,
        )
        obs = KeepoutObstacle(
            geometry=geom,
            bounds=b,
            rule_query=q,
            clearance_obj="Arc",
            source=("arc", idx),
            keepout_restrictions=ko_mask,
            arc_spec=_arc_spec_from_pcb_arc(arc),
        )
        for key in matched:
            by_layer.setdefault(key, []).append(obs)


def _append_keepout_fills_and_regions(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    conductor: list[tuple[str, str]],
    name_by_key: dict[str, str],
    require_copper_bit: bool,
    cache: dict[tuple[type, object, object, object], bool],
    by_layer: dict[str, list[KeepoutObstacle]],
    keepout_display_name: str,
) -> None:
    for idx, fill in enumerate(pcbdoc.fills):
        ko_mask = _keepout_mask_cached(fill, require_copper_bit, cache)
        if ko_mask == 0:
            continue
        geom = _fill_polygon_nm(fill)
        if geom is None or geom.is_empty:
            continue
        raw_layer = _primitive_layer_name(fill)
        matched = _match_layer_keys(raw_layer, conductor)
        if not matched:
            continue
        b = _bounds4(geom)
        q = scene.keepout_primitive_rule_query(
            ("fill", idx),
            "fill",
            _keepout_query_layer_name(
                raw_layer, matched, name_by_key, keepout_display_name
            ),
            b,
        )
        obs = KeepoutObstacle(
            geometry=geom,
            bounds=b,
            rule_query=q,
            clearance_obj="Fill",
            source=("fill", idx),
            keepout_restrictions=ko_mask,
        )
        for key in matched:
            by_layer.setdefault(key, []).append(obs)

    sbr = getattr(pcbdoc, "shapebased_regions", None) or ()
    classic_regions = getattr(pcbdoc, "regions", None) or ()
    has_paired_classic = bool(sbr) and len(classic_regions) == len(sbr)
    regions_src = sbr if sbr else classic_regions
    region_coll = "shapebased_region" if sbr else "region"
    for idx, region in enumerate(regions_src):
        is_ko_flag = bool(getattr(region, "is_keepout", False))
        is_copper = _is_copper_region(region)
        if not is_ko_flag and not is_copper:
            continue
        ko_mask = _keepout_mask_cached(region, require_copper_bit, cache)
        if ko_mask == 0:
            continue
        geom_src: object = region
        if has_paired_classic:
            twin = classic_regions[idx]
            twin_outline = getattr(twin, "outline_vertices", None) or ()
            sbr_outline = getattr(region, "outline", None) or ()
            if len(twin_outline) > len(sbr_outline):
                geom_src = twin
        geom = _region_polygon_nm(geom_src, circumscribe_arcs=True)
        if geom is None or geom.is_empty:
            continue
        raw_layer = _primitive_layer_name(region)
        matched = _match_layer_keys(raw_layer, conductor)
        if not matched:
            continue
        b = _bounds4(geom)
        q = scene.keepout_primitive_rule_query(
            (region_coll, idx),
            "region",
            _keepout_query_layer_name(
                raw_layer, matched, name_by_key, keepout_display_name
            ),
            b,
        )
        c_obj: ClearanceObjectKind | None = "Region" if is_copper else None
        obs = KeepoutObstacle(
            geometry=geom,
            bounds=b,
            rule_query=q,
            clearance_obj=c_obj,
            source=(region_coll, idx),
            keepout_restrictions=ko_mask,
        )
        for key in matched:
            by_layer.setdefault(key, []).append(obs)


def collect_copper_keepouts(
    pcbdoc: AltiumPcbDoc,
    scene: DrcScene,
    *,
    require_copper_bit: bool = True,
) -> dict[str, list[KeepoutObstacle]]:
    """Collect keepout obstacles keyed by conductor layer key."""
    conductor = [(layer.key, layer.name) for layer in scene.layers if not layer.is_plane]
    name_by_key = dict(conductor)
    by_layer: dict[str, list[KeepoutObstacle]] = {}
    cache: dict[tuple[type, object, object, object], bool] = {}
    keepout_display_name = _keepout_display_name(pcbdoc)
    _append_keepout_tracks_and_arcs(
        pcbdoc,
        scene,
        conductor,
        name_by_key,
        require_copper_bit,
        cache,
        by_layer,
        keepout_display_name,
    )
    _append_keepout_fills_and_regions(
        pcbdoc,
        scene,
        conductor,
        name_by_key,
        require_copper_bit,
        cache,
        by_layer,
        keepout_display_name,
    )
    return by_layer


def extract_polygons(geom: BaseGeometry) -> list[Polygon]:
    """Flatten any Shapely geometry into non-empty Polygon parts."""
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area >= 1.0 else []
    geoms = getattr(geom, "geoms", None)
    if geoms is None:
        return []
    out: list[Polygon] = []
    for part in geoms:
        out.extend(extract_polygons(part))
    return out


def _restricts_copper(prim: object) -> bool:
    if not bool(getattr(prim, "is_keepout", False)):
        # Pre-AD19 boards place ordinary primitives on the dedicated Keep-Out Layer
        # without setting the modern per-object keepout flag; Altium treats those
        # primitives as all-layer copper keepouts.
        return "keepout" in _normalize_layer_token(_primitive_layer_name(prim))
    raw = getattr(prim, "keepout_restrictions", None)
    if raw is None:
        return True
    bits = int(raw) if isinstance(raw, int) else 0
    return (bits & _COPPER_KEEPOUT_BIT) != 0


def _region_vertex_xy_nm(v: object) -> tuple[float, float] | None:
    if isinstance(v, (tuple, list)) and len(v) >= 2:
        return (float(v[0]) * _IU_TO_NM, float(v[1]) * _IU_TO_NM)
    xm = getattr(v, "x_mils", None)
    ym = getattr(v, "y_mils", None)
    if xm is not None and ym is not None:
        return (float(xm) * _MIL_TO_NM, float(ym) * _MIL_TO_NM)
    xr = getattr(v, "x_raw", getattr(v, "x", getattr(v, "vx", None)))
    yr = getattr(v, "y_raw", getattr(v, "y", getattr(v, "vy", None)))
    if xr is not None and yr is not None:
        return (float(xr) * _IU_TO_NM, float(yr) * _IU_TO_NM)
    return None


def _append_region_vertex_arc(
    pts: list[tuple[float, float]],
    p_from: tuple[float, float],
    p_to: tuple[float, float],
    arc: object,
) -> None:
    center_mils = getattr(arc, "center_mils", None)
    if not isinstance(center_mils, (tuple, list)) or len(center_mils) < 2:
        return
    center = (float(center_mils[0]) * _MIL_TO_NM, float(center_mils[1]) * _MIL_TO_NM)
    rad_mils = getattr(arc, "radius_mils", None)
    radius = (
        float(rad_mils) * _MIL_TO_NM
        if rad_mils is not None
        else math.hypot(p_from[0] - center[0], p_from[1] - center[1])
    )
    sa = getattr(arc, "start_angle_degrees", None)
    ea = getattr(arc, "end_angle_degrees", None)
    if sa is not None and ea is not None:
        _append_arc_points(pts, p_from, p_to, center, radius, float(sa), float(ea))
        return
    a_from = math.degrees(math.atan2(p_from[1] - center[1], p_from[0] - center[0])) % 360.0
    a_to = math.degrees(math.atan2(p_to[1] - center[1], p_to[0] - center[0])) % 360.0
    if bool(getattr(arc, "clockwise", False)):
        _append_arc_points(pts, p_from, p_to, center, radius, a_to, a_from)
    else:
        _append_arc_points(pts, p_from, p_to, center, radius, a_from, a_to)


def _decode_region_ring_nm(
    ring: object, *, circumscribe_arcs: bool = False
) -> list[tuple[float, float]]:
    if not isinstance(ring, (list, tuple)) or len(ring) < 2:
        return []
    raw_items: list[tuple[tuple[float, float], object]] = []
    for v in ring:
        xy = _region_vertex_xy_nm(v)
        if xy is not None:
            raw_items.append((xy, v))
    if len(raw_items) < 2:
        return []
    # ShapeBasedRegions6 stores a closing repeat of vertex 0 at the tail.
    if (
        len(raw_items) > 2
        and not bool(getattr(raw_items[-1][1], "is_round", False))
        and getattr(raw_items[-1][1], "arc", None) is None
        and math.hypot(
            raw_items[-1][0][0] - raw_items[0][0][0],
            raw_items[-1][0][1] - raw_items[0][0][1],
        )
        <= 1e-3
    ):
        raw_items.pop()
    pts: list[tuple[float, float]] = []
    n = len(raw_items)
    for i, (p_from, v) in enumerate(raw_items):
        p_to = raw_items[(i + 1) % n][0]
        _push_distinct(pts, p_from)
        arc = getattr(v, "arc", None)
        if arc is not None:
            _append_region_vertex_arc(pts, p_from, p_to, arc)
        elif bool(getattr(v, "is_round", False)):
            radius = float(getattr(v, "radius", 0.0)) * _IU_TO_NM
            if radius > 1.0:
                center = (
                    float(getattr(v, "center_x", 0.0)) * _IU_TO_NM,
                    float(getattr(v, "center_y", 0.0)) * _IU_TO_NM,
                )
                sa = float(getattr(v, "start_angle", 0.0))
                ea = float(getattr(v, "end_angle", 0.0))
                if circumscribe_arcs:
                    _append_circumscribed_arc_points(pts, p_from, p_to, center, radius, sa, ea)
                else:
                    _append_arc_points(pts, p_from, p_to, center, radius, sa, ea)
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-3:
        pts.pop()
    return pts


def _region_polygon_nm(
    region: object, *, circumscribe_arcs: bool = False
) -> BaseGeometry | None:
    raw_outline = (
        getattr(region, "exact_outline", None)
        or getattr(region, "outline_vertices", None)
        or getattr(region, "outline", None)
        or getattr(region, "vertices", None)
    )
    pts = _decode_region_ring_nm(raw_outline, circumscribe_arcs=circumscribe_arcs)
    if len(pts) < 3:
        return None
    holes: list[list[tuple[float, float]]] = []
    raw_holes = getattr(region, "hole_vertices", None) or getattr(region, "holes", ()) or ()
    for raw_hole in raw_holes:
        hpts = _decode_region_ring_nm(raw_hole, circumscribe_arcs=circumscribe_arcs)
        if len(hpts) >= 3:
            holes.append(hpts)
    poly: BaseGeometry = Polygon(pts, holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return poly if not poly.is_empty else None


def _arc_band_nm(arc: object) -> BaseGeometry | None:
    cx = float(getattr(arc, "center_x", 0)) * _IU_TO_NM
    cy = float(getattr(arc, "center_y", 0)) * _IU_TO_NM
    radius = float(getattr(arc, "radius", 0)) * _IU_TO_NM
    half = max(float(getattr(arc, "width", 0)) * _IU_TO_NM * 0.5, 0.5)
    if radius <= 1.0:
        return Point((cx, cy)).buffer(half)
    start_deg = float(getattr(arc, "start_angle", 0.0))
    end_deg = float(getattr(arc, "end_angle", 360.0))
    sweep = (end_deg - start_deg) % 360.0
    if sweep <= 1e-6:
        sweep = 360.0
    steps = max(8, int(math.ceil(sweep / 11.25)))
    pts = [
        (
            cx + radius * math.cos(math.radians(start_deg + sweep * (i / steps))),
            cy + radius * math.sin(math.radians(start_deg + sweep * (i / steps))),
        )
        for i in range(steps + 1)
    ]
    return LineString(pts).buffer(half)


def _fill_polygon_nm(fill: object) -> Polygon | None:
    x1 = float(getattr(fill, "pos1_x", getattr(fill, "x1", 0))) * _IU_TO_NM
    y1 = float(getattr(fill, "pos1_y", getattr(fill, "y1", 0))) * _IU_TO_NM
    x2 = float(getattr(fill, "pos2_x", getattr(fill, "x2", 0))) * _IU_TO_NM
    y2 = float(getattr(fill, "pos2_y", getattr(fill, "y2", 0))) * _IU_TO_NM
    rot = math.radians(float(getattr(fill, "rotation", 0.0)))
    cx, cy = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
    hx, hy = 0.5 * abs(x2 - x1), 0.5 * abs(y2 - y1)
    if hx <= 0.0 or hy <= 0.0:
        return None
    s, c = math.sin(rot), math.cos(rot)
    corners = [
        (cx + dx * c - dy * s, cy + dx * s + dy * c)
        for dx, dy in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))
    ]
    return Polygon(corners)


def _primitive_layer_name(prim: object) -> str:
    state_fn = getattr(prim, "layer_state", None)
    if callable(state_fn):
        try:
            state: Any = state_fn()
            return str(state.ref.name)
        except Exception:
            pass
    raw = getattr(prim, "layer", None)
    if isinstance(raw, int):
        if raw == int(PcbLayer.TOP):
            return "Top Layer"
        if raw == int(PcbLayer.BOTTOM):
            return "Bottom Layer"
        if 2 <= raw <= 31:
            return f"Mid-Layer {raw - 1}"
        if raw == int(PcbLayer.MULTI_LAYER):
            return "Multi-Layer"
        if raw == 56:
            return "Keep-Out Layer"
    return str(raw or "")


def _match_layer_keys(
    raw_name: str, conductor: list[tuple[str, str]]
) -> list[str]:
    norm = _normalize_layer_token(raw_name)
    if "multilayer" in norm or "keepout" in norm:
        return [key for key, _ in conductor]
    for key, name in conductor:
        if _normalize_layer_token(name) == norm or _normalize_layer_token(key) == norm:
            return [key]
    return []


@lru_cache(maxsize=4096)
def _normalize_layer_token(raw: str) -> str:
    compact = "".join(ch.lower() for ch in raw if ch.isalnum())
    if compact in {"top", "toplayer"}:
        return "toplayer"
    if compact in {"bottom", "bottomlayer"}:
        return "bottomlayer"
    if compact.startswith("midlayer") and compact[8:].isdigit():
        num = int(compact[8:])
        if 1 <= num <= 30:
            return f"midlayer{num}"
    if compact.startswith("mid") and compact[3:].isdigit():
        num = int(compact[3:])
        if 1 <= num <= 30:
            return f"midlayer{num}"
    return compact


def _push_distinct(pts: list[tuple[float, float]], pt: tuple[float, float]) -> None:
    if not pts or math.hypot(pts[-1][0] - pt[0], pts[-1][1] - pt[1]) > 1e-3:
        pts.append(pt)


def _append_arc_points(
    pts: list[tuple[float, float]],
    p_from: tuple[float, float],
    p_to: tuple[float, float],
    center: tuple[float, float],
    radius: float,
    start_deg: float,
    end_deg: float,
) -> None:
    if radius <= 1.0:
        _push_distinct(pts, p_to)
        return
    ccw = (end_deg - start_deg) % 360.0
    if ccw <= 1e-6:
        ccw = 360.0
    a_from = math.degrees(math.atan2(p_from[1] - center[1], p_from[0] - center[0])) % 360.0
    d_start = _angle_diff(a_from, start_deg % 360.0)
    d_end = _angle_diff(a_from, end_deg % 360.0)
    sweep = -ccw if (d_end < d_start and math.hypot(p_to[0] - p_from[0], p_to[1] - p_from[1]) > 1.0) else ccw
    step = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - _CHORD_NM / radius))) if radius > _CHORD_NM else math.pi / 4.0
    count = max(1, int(math.ceil(abs(math.radians(sweep)) / step)))
    for i in range(1, count):
        ang = math.radians(a_from + sweep * (i / count))
        _push_distinct(pts, (center[0] + radius * math.cos(ang), center[1] + radius * math.sin(ang)))
    _push_distinct(pts, p_to)


def _append_circumscribed_arc_points(
    pts: list[tuple[float, float]],
    p_from: tuple[float, float],
    p_to: tuple[float, float],
    center: tuple[float, float],
    radius: float,
    start_deg: float,
    end_deg: float,
    arc_res_nm: float = 0.5 * _MIL_TO_NM,
) -> None:
    if radius <= 1.0:
        _push_distinct(pts, p_to)
        return
    ccw = (end_deg - start_deg) % 360.0
    if ccw <= 1e-6:
        ccw = 360.0
    a_from = math.degrees(math.atan2(p_from[1] - center[1], p_from[0] - center[0])) % 360.0
    d_start = _angle_diff(a_from, start_deg % 360.0)
    d_end = _angle_diff(a_from, end_deg % 360.0)
    sweep = (
        -ccw
        if (d_end < d_start and math.hypot(p_to[0] - p_from[0], p_to[1] - p_from[1]) > 1.0)
        else ccw
    )
    tol = max(arc_res_nm, 100.0 * _IU_TO_NM)
    if tol >= radius:
        dtheta_deg = 90.0
    else:
        ratio = max(-1.0, min(1.0, radius / (radius + tol)))
        dtheta_deg = (360.0 / math.pi) * math.acos(ratio)
    k = max(1, int(math.ceil(45.0 / max(dtheta_deg, 1e-6))))
    n_circle = min(512, 8 * k)
    steps = max(2, int(math.ceil((abs(sweep) / 360.0) * n_circle)))
    step_deg = sweep / steps
    r_out = radius / math.cos(math.radians(abs(step_deg) * 0.5))
    for i in range(steps):
        ang = math.radians(a_from + (i + 0.5) * step_deg)
        _push_distinct(pts, (center[0] + r_out * math.cos(ang), center[1] + r_out * math.sin(ang)))
    _push_distinct(pts, p_to)


def _angle_diff(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)
