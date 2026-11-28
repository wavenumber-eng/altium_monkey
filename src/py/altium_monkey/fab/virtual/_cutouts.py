"""Board cutout callout virtual layer (``CUTOUTS``) and optional ``.GM`` overlay.

Renders interior (or all) board cutouts with:
- crisp round-capped outline strokes (preserving exact arcs),
- clipped parallel vector hatch lines at configurable angle and pitch, and
- a fitted ``"CUTOUT"`` (or custom) label with a cleared hatch window around it.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from shapely import affinity, prepare
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPolygon,
    Point,
    Polygon,
    box,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

from altium_monkey.fab._view_items import board_profile
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedItem,
    PlacedLayer,
    PlacedOutline,
    PlacedPiece,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
)
from altium_monkey.fab.gerber._profile import PROFILE_STROKE_NM, edge_strokes

from ._text import centered_text_items, measure_text_aspect
from ._types import (
    VIRTUAL_LAYER_SPECS,
    CutoutScope,
    VirtualItemStyle,
    VirtualLayerOptions,
    VirtualLayerResult,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

_OUTLINE_STROKE_NM = 100_000.0  # 0.10 mm
_HATCH_STROKE_NM = 75_000.0  # 0.075 mm
_INTERIOR_MARGIN_NM = 100.0  # 100 nm tolerance for touching outer edge
_MIN_LABEL_HEIGHT_NM = 250_000.0  # 0.25 mm minimum readable label
_MAX_LABEL_HEIGHT_NM = 4_000_000.0  # 4.0 mm cap
_LABEL_PADDING_RATIO = 0.22
_VERTICAL_PREFERENCE_RATIO = 1.25


def _sample_ring(pieces: tuple[PlacedPiece, ...]) -> list[PlacedPoint]:
    pts: list[PlacedPoint] = []
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            steps = max(8, math.ceil(abs(piece.sweep) / (math.pi / 18.0)))
            for step in range(steps + 1):
                pt = piece.point_at(step / steps)
                if not pts or math.dist(pts[-1], pt) > 1.0:
                    pts.append(pt)
        else:
            if not pts or math.dist(pts[-1], piece) > 1.0:
                pts.append(piece)
    return pts


def shape_to_polygon(shape: PlacedShape) -> Polygon | None:
    """Approximate a ``PlacedShape`` as a valid Shapely ``Polygon`` in nm."""
    if isinstance(shape, PlacedDisk):
        if shape.radius <= 0.0:
            return None
        outer = _sample_ring((PlacedArc(shape.center, shape.radius, 0.0, math.tau),))
        holes = (
            [_sample_ring((PlacedArc(shape.center, shape.hole, 0.0, math.tau),))]
            if 0.0 < shape.hole < shape.radius
            else []
        )
        poly = Polygon(outer, holes)
    elif isinstance(shape, PlacedRect):
        poly = Polygon(list(shape.corners))
    elif isinstance(shape, PlacedCapsule):
        if shape.radius <= 0.0:
            return None
        angle = math.atan2(shape.end[1] - shape.start[1], shape.end[0] - shape.start[0])
        ring = (
            PlacedArc(shape.end, shape.radius, angle - math.pi / 2.0, math.pi),
            PlacedArc(shape.start, shape.radius, angle + math.pi / 2.0, math.pi),
        )
        poly = Polygon(_sample_ring(ring))
    else:
        assert isinstance(shape, PlacedOutline)
        outer = _sample_ring(shape.pieces)
        if len(outer) < 3:
            return None
        holes = [pts for ring in shape.holes if len(pts := _sample_ring(ring)) >= 3]
        poly = Polygon(outer, holes)

    if not poly.is_valid:
        poly = poly.buffer(0.0)
    if poly.is_empty:
        return None
    if isinstance(poly, Polygon):
        return poly
    # Take largest polygon component if buffer(0) split a degenerate ring.
    geoms = getattr(poly, "geoms", ())
    polygons = [g for g in geoms if isinstance(g, Polygon) and not g.is_empty]
    return max(polygons, key=lambda p: p.area) if polygons else None


def _is_interior_cutout(outer_poly: Polygon, cutout_poly: Polygon) -> bool:
    """Whether ``cutout_poly`` lies strictly inside ``outer_poly`` (not an edge notch)."""
    if cutout_poly.area <= 0.0:
        return False
    # Check that cutout is inside the outer boundary and does not touch/cross it.
    if outer_poly.exterior.distance(cutout_poly) <= _INTERIOR_MARGIN_NM:
        return False
    return bool(outer_poly.contains(cutout_poly.representative_point()))


def _label_center(poly: Polygon) -> PlacedPoint:
    try:
        from shapely.ops import polylabel

        min_x, min_y, max_x, max_y = poly.bounds
        tol = max(math.hypot(max_x - min_x, max_y - min_y) * 0.005, 1e-6)
        pt = polylabel(poly, tolerance=tol)
        return (float(pt.x), float(pt.y))
    except Exception:  # noqa: BLE001
        pt = poly.representative_point()
        return (float(pt.x), float(pt.y))


def _scanline_candidates(poly: Polygon, *, slices: int = 15) -> list[PlacedPoint]:
    """Generate interior medial candidate points by scanning horizontal and
    vertical chords across ``poly`` so arms of L/T/U/C shapes are sampled
    through their exact geometric centers."""
    min_x, min_y, max_x, max_y = poly.bounds
    w = max_x - min_x
    h = max_y - min_y
    if w <= 0.0 or h <= 0.0:
        return []

    raw: list[PlacedPoint] = [_label_center(poly)]
    cent = poly.centroid
    if poly.contains(cent):
        raw.append((float(cent.x), float(cent.y)))

    pad_x = max(w * 0.05, 1e-6)
    pad_y = max(h * 0.05, 1e-6)
    for i in range(1, slices + 1):
        frac = i / (slices + 1)
        y = min_y + h * frac
        clipped_h = poly.intersection(
            LineString([(min_x - pad_x, y), (max_x + pad_x, y)])
        )
        for seg in _iter_linestrings(clipped_h):
            coords = list(seg.coords)
            if len(coords) >= 2:
                x0, x1 = float(coords[0][0]), float(coords[-1][0])
                raw.append((0.5 * (x0 + x1), y))

        x = min_x + w * frac
        clipped_v = poly.intersection(
            LineString([(x, min_y - pad_y), (x, max_y + pad_y)])
        )
        for seg in _iter_linestrings(clipped_v):
            coords = list(seg.coords)
            if len(coords) >= 2:
                y0, y1 = float(coords[0][1]), float(coords[-1][1])
                raw.append((x, 0.5 * (y0 + y1)))

    # Deduplicate nearby points while preserving order.
    dedup_tol = max(math.hypot(w, h) / 60.0, 1e-6)
    out: list[PlacedPoint] = []
    for pt in raw:
        if not poly.contains(Point(pt)):
            continue
        if all(math.dist(pt, existing) >= dedup_tol for existing in out):
            out.append(pt)
    return out


def _dominant_diagonal_angle(poly: Polygon) -> float | None:
    """Return the angle in (-90, 90] of the longest non-axis edge if significant."""
    coords = list(poly.exterior.coords)
    if len(coords) < 3:
        return None
    edges: list[tuple[float, float]] = []
    for idx in range(len(coords) - 1):
        dx = float(coords[idx + 1][0]) - float(coords[idx][0])
        dy = float(coords[idx + 1][1]) - float(coords[idx][1])
        length = math.hypot(dx, dy)
        if length <= 1e-9:
            continue
        angle = math.degrees(math.atan2(dy, dx))
        angle = (angle + 90.0) % 180.0 - 90.0
        if angle <= -90.0:
            angle += 180.0
        edges.append((length, angle))
    if not edges:
        return None
    max_len = max(length for length, _ in edges)
    best_diag: tuple[float, float] | None = None
    for length, angle in edges:
        if length < max_len * 0.35:
            continue
        if abs(angle) < 10.0 or abs(abs(angle) - 90.0) < 10.0:
            continue
        if best_diag is None or length > best_diag[0]:
            best_diag = (length, angle)
    return best_diag[1] if best_diag is not None else None


def _max_axis_aligned_height(
    poly: Polygon,
    center: PlacedPoint,
    aspect: float,
    hi: float,
    min_needed: float,
) -> float:
    """Binary-search largest axis-aligned ``(aspect*h, h)`` box inside ``poly``."""
    cx, cy = center
    if min_needed > 0.0:
        hw = 0.5 * min_needed * aspect
        hh = 0.5 * min_needed
        if not poly.covers(box(cx - hw, cy - hh, cx + hw, cy + hh)):
            return 0.0
    lo = min_needed
    upper = hi
    for _ in range(14):
        mid = 0.5 * (lo + upper)
        hw = 0.5 * mid * aspect
        hh = 0.5 * mid
        if poly.covers(box(cx - hw, cy - hh, cx + hw, cy + hh)):
            lo = mid
        else:
            upper = mid
    return lo


def _recenter_in_arm(
    poly: Polygon, center: PlacedPoint, height: float, aspect: float
) -> PlacedPoint:
    """Nudge ``center`` to the exact midpoint of the interior horizontal and
    vertical chords through ``center`` if the fitted box still stays covered."""
    cx, cy = center
    min_x, min_y, max_x, max_y = poly.bounds
    pad_x = max((max_x - min_x) * 0.05, 1e-6)
    pad_y = max((max_y - min_y) * 0.05, 1e-6)
    hw = 0.5 * height * aspect
    hh = 0.5 * height

    for seg in _iter_linestrings(
        poly.intersection(LineString([(min_x - pad_x, cy), (max_x + pad_x, cy)]))
    ):
        coords = list(seg.coords)
        x0, x1 = min(float(coords[0][0]), float(coords[-1][0])), max(
            float(coords[0][0]), float(coords[-1][0])
        )
        if x0 <= cx <= x1:
            mx = 0.5 * (x0 + x1)
            if poly.covers(box(mx - hw, cy - hh, mx + hw, cy + hh)):
                cx = mx
            break

    for seg in _iter_linestrings(
        poly.intersection(LineString([(cx, min_y - pad_y), (cx, max_y + pad_y)]))
    ):
        coords = list(seg.coords)
        y0, y1 = min(float(coords[0][1]), float(coords[-1][1])), max(
            float(coords[0][1]), float(coords[-1][1])
        )
        if y0 <= cy <= y1:
            my = 0.5 * (y0 + y1)
            if poly.covers(box(cx - hw, my - hh, cx + hw, my + hh)):
                cy = my
            break

    return (cx, cy)


def _fit_label_at_angle(
    inset: Polygon,
    aspect: float,
    angle_deg: float,
    *,
    max_height: float,
    min_height: float,
    fill_ratio: float,
) -> tuple[PlacedPoint, float] | None:
    """Find the largest box of width/height ``aspect`` at ``angle_deg`` inside
    ``inset`` (supports concave L/T/U/C shapes and islands)."""
    min_x, min_y, max_x, max_y = inset.bounds
    pivot = (0.5 * (min_x + max_x), 0.5 * (min_y + max_y))
    rot_poly = (
        affinity.rotate(inset, -angle_deg, origin=pivot)
        if abs(angle_deg) > 1e-9
        else inset
    )
    if not isinstance(rot_poly, Polygon) or rot_poly.is_empty:
        return None
    prepare(rot_poly)

    rmin_x, rmin_y, rmax_x, rmax_y = rot_poly.bounds
    span = math.hypot(rmax_x - rmin_x, rmax_y - rmin_y)
    if span <= 0.0:
        return None

    cap_box_h = min(span, (max_height / max(fill_ratio, 0.05)) * 1.15)
    candidates = _scanline_candidates(rot_poly, slices=15)

    best_center: PlacedPoint | None = None
    best_h = 0.0
    for cand in candidates:
        h = _max_axis_aligned_height(rot_poly, cand, aspect, cap_box_h, best_h)
        if h > best_h:
            best_h = h
            best_center = cand

    if best_center is None or best_h <= 0.0:
        return None

    # Local coordinate hill-climb to maximize height & center cleanly in the arm.
    step = max(best_h * 0.35, span / 40.0)
    for _ in range(4):
        improved = False
        for dx, dy in (
            (step, 0.0),
            (-step, 0.0),
            (0.0, step),
            (0.0, -step),
        ):
            probe = (best_center[0] + dx, best_center[1] + dy)
            h = _max_axis_aligned_height(rot_poly, probe, aspect, cap_box_h, best_h)
            if h > best_h * 1.005:
                best_h = h
                best_center = probe
                improved = True
        if not improved:
            step *= 0.5

    fitted_h = min(best_h * fill_ratio, max_height)
    if fitted_h < min_height:
        return None

    best_center = _recenter_in_arm(rot_poly, best_center, fitted_h, aspect)
    if abs(angle_deg) > 1e-9:
        back = affinity.rotate(Point(best_center), angle_deg, origin=pivot)
        world_center = (float(back.x), float(back.y))
    else:
        world_center = best_center
    return world_center, fitted_h


def fit_cutout_label_polygon(
    poly: Polygon,
    aspect: float,
    *,
    max_height: float,
    min_height: float,
    fill_ratio: float = 0.72,
    vertical_preference_ratio: float = _VERTICAL_PREFERENCE_RATIO,
    wall_inset: float = 0.0,
) -> tuple[PlacedPoint, float, float] | None:
    """Fit a label of ``aspect`` inside an arbitrary cutout ``poly`` (including
    concave L/T/U/C shapes and diagonal slots), returning ``(center, height, angle_deg)``."""
    inset: BaseGeometry = poly.buffer(-wall_inset) if wall_inset > 0.0 else poly
    if inset.is_empty:
        inset = poly
    if not isinstance(inset, Polygon):
        geoms = [g for g in getattr(inset, "geoms", ()) if isinstance(g, Polygon)]
        if not geoms:
            return None
        inset = max(geoms, key=lambda g: g.area)

    fit_0 = _fit_label_at_angle(
        inset,
        aspect,
        0.0,
        max_height=max_height,
        min_height=min_height,
        fill_ratio=fill_ratio,
    )
    fit_90 = _fit_label_at_angle(
        inset,
        aspect,
        90.0,
        max_height=max_height,
        min_height=min_height,
        fill_ratio=fill_ratio,
    )
    chosen: tuple[PlacedPoint, float, float] | None = None
    if fit_0 is not None and fit_90 is not None:
        if fit_90[1] > fit_0[1] * vertical_preference_ratio:
            chosen = (fit_90[0], fit_90[1], 90.0)
        else:
            chosen = (fit_0[0], fit_0[1], 0.0)
    elif fit_0 is not None:
        chosen = (fit_0[0], fit_0[1], 0.0)
    elif fit_90 is not None:
        chosen = (fit_90[0], fit_90[1], 90.0)

    diag = _dominant_diagonal_angle(inset)
    if diag is not None:
        fit_diag = _fit_label_at_angle(
            inset,
            aspect,
            diag,
            max_height=max_height,
            min_height=min_height,
            fill_ratio=fill_ratio,
        )
        if fit_diag is not None and (
            chosen is None or fit_diag[1] > chosen[1] * vertical_preference_ratio
        ):
            chosen = (fit_diag[0], fit_diag[1], diag)

    return chosen


def _iter_linestrings(geom: BaseGeometry) -> list[LineString]:
    if geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    if isinstance(geom, MultiLineString):
        return [line for line in geom.geoms if not line.is_empty]
    geoms = getattr(geom, "geoms", None)
    if geoms is not None:
        out: list[LineString] = []
        for sub in geoms:
            out.extend(_iter_linestrings(sub))
        return out
    return []


def _hatch_strokes(
    poly: Polygon,
    clear_box: BaseGeometry | None,
    *,
    angle_deg: float,
    pitch_nm: float,
    stroke_width_nm: float,
    layer_name: str,
    layer_key: str,
    id_prefix: str,
) -> list[PlacedStroke]:
    region = poly.buffer(-0.5 * stroke_width_nm)
    if region.is_empty:
        return []
    if clear_box is not None and not clear_box.is_empty:
        region = region.difference(clear_box)
        if region.is_empty:
            return []

    min_x, min_y, max_x, max_y = poly.bounds
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    diag = math.hypot(max_x - min_x, max_y - min_y) + pitch_nm
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), math.sin(rad)
    nx, ny = -uy, ux

    count = int(math.ceil(diag / pitch_nm))
    strokes: list[PlacedStroke] = []
    seg_index = 0
    for step in range(-count, count + 1):
        offset = step * pitch_nm
        ox = cx + nx * offset
        oy = cy + ny * offset
        line = LineString(
            [(ox - ux * diag, oy - uy * diag), (ox + ux * diag, oy + uy * diag)]
        )
        clipped = region.intersection(line)
        for seg in _iter_linestrings(clipped):
            coords = list(seg.coords)
            for idx in range(len(coords) - 1):
                p0 = (float(coords[idx][0]), float(coords[idx][1]))
                p1 = (float(coords[idx + 1][0]), float(coords[idx + 1][1]))
                if math.dist(p0, p1) <= COINCIDENT_NM:
                    continue
                strokes.append(
                    PlacedStroke(
                        layer=layer_name,
                        net=None,
                        kind="cutout_hatch",
                        id=f"{id_prefix}.h{seg_index}",
                        source=None,
                        start=p0,
                        end=p1,
                        center=None,
                        clockwise=False,
                        width=stroke_width_nm,
                        cap="round",
                        layer_key=layer_key,
                    )
                )
                seg_index += 1
    return strokes


def interior_cutouts(
    view: FabView,
    *,
    scope: CutoutScope = "interior",
) -> tuple[tuple[int, PlacedShape, Polygon], ...]:
    """Return ``(index, cutout_shape, cutout_polygon)`` for board cutouts selected by ``scope``."""
    profile = board_profile(view)
    if profile is None or not profile.cutouts:
        return ()
    outer_poly = shape_to_polygon(profile.outer)
    if outer_poly is None:
        return ()
    selected: list[tuple[int, PlacedShape, Polygon]] = []
    for idx, cutout in enumerate(profile.cutouts):
        cutout_poly = shape_to_polygon(cutout)
        if cutout_poly is None:
            continue
        if scope == "interior" and not _is_interior_cutout(outer_poly, cutout_poly):
            continue
        selected.append((idx, cutout, cutout_poly))
    return tuple(selected)


def _extract_valid_polygons(geom: BaseGeometry) -> list[Polygon]:
    if geom.is_empty:
        return []
    if not geom.is_valid:
        geom = make_valid(geom)
    if isinstance(geom, Polygon):
        return [geom] if (not geom.is_empty and geom.area > 0.0) else []
    if isinstance(geom, MultiPolygon):
        return [p for p in geom.geoms if not p.is_empty and p.area > 0.0]
    if isinstance(geom, GeometryCollection):
        out: list[Polygon] = []
        for sub in geom.geoms:
            out.extend(_extract_valid_polygons(sub))
        return out
    return []


def _polygon_to_placed_outline(poly: Polygon) -> PlacedOutline | None:
    def _clean(coords: list[tuple[float, ...]]) -> tuple[PlacedPoint, ...]:
        pts: list[PlacedPoint] = []
        for raw in coords:
            pt = (float(raw[0]), float(raw[1]))
            if not pts or math.dist(pts[-1], pt) > COINCIDENT_NM:
                pts.append(pt)
        if len(pts) >= 2 and math.dist(pts[0], pts[-1]) <= COINCIDENT_NM:
            pts.pop()
        return tuple(pts)

    outer = _clean(list(poly.exterior.coords))
    if len(outer) < 3:
        return None
    holes = tuple(
        ring
        for interior in poly.interiors
        if len(ring := _clean(list(interior.coords))) >= 3
    )
    return PlacedOutline(pieces=outer, holes=holes)


def _merge_overlapping_cutouts(
    chosen_cutouts: tuple[tuple[int, PlacedShape, Polygon], ...],
) -> list[tuple[int, PlacedShape, Polygon]]:
    """Boolean-union overlapping or touching cutouts while keeping disjoint cutouts intact.

    Disjoint single cutouts preserve their original ``PlacedShape`` (including exact arcs).
    Overlapping/crossing clusters are merged via ``unary_union`` into clean unified polygon(s)
    without internal crossing edges.
    """
    n = len(chosen_cutouts)
    if n <= 1:
        return list(chosen_cutouts)

    visited = [False] * n
    merged_entries: list[tuple[int, PlacedShape, Polygon]] = []

    for start in range(n):
        if visited[start]:
            continue
        cluster_indices: list[int] = [start]
        visited[start] = True
        queue_pos = 0
        while queue_pos < len(cluster_indices):
            cur = cluster_indices[queue_pos]
            queue_pos += 1
            cur_poly = chosen_cutouts[cur][2]
            for other in range(n):
                if visited[other]:
                    continue
                if cur_poly.intersects(chosen_cutouts[other][2]):
                    visited[other] = True
                    cluster_indices.append(other)

        if len(cluster_indices) == 1:
            merged_entries.append(chosen_cutouts[cluster_indices[0]])
            continue

        base_idx = min(chosen_cutouts[i][0] for i in cluster_indices)
        unioned = unary_union([chosen_cutouts[i][2] for i in cluster_indices])
        polys = sorted(
            _extract_valid_polygons(unioned),
            key=lambda p: (p.bounds, -p.area),
        )
        for sub_idx, poly in enumerate(polys):
            outline = _polygon_to_placed_outline(poly)
            if outline is None:
                continue
            merged_entries.append((base_idx * 1000 + sub_idx if sub_idx else base_idx, outline, poly))

    return merged_entries


def _build_cutout_items(
    view: FabView,
    options: VirtualLayerOptions,
    *,
    layer_name: str,
    layer_key: str,
    outline_width_nm: float,
    include_outline: bool = True,
) -> tuple[list[PlacedItem], dict[str, VirtualItemStyle], set[int]]:
    """Build outline, hatch, and label items for selected cutouts.

    Returns ``(items, styles, selected_cutout_indices)``.
    """
    cfg = options.cutouts
    chosen_cutouts = interior_cutouts(view, scope=cfg.scope)
    if not chosen_cutouts:
        return [], {}, set()

    selected: set[int] = {idx for idx, _, _ in chosen_cutouts}
    unified_cutouts = _merge_overlapping_cutouts(chosen_cutouts)

    label_text = cfg.label.strip()
    aspect = (
        measure_text_aspect(
            label_text,
            font_mode=options.font_mode,
            stroke_font=options.stroke_font,
            font_family=options.font_family,
            font_bold=options.font_bold,
        )
        if label_text
        else 1.0
    )
    pitch_nm = max(float(cfg.hatch_pitch_mm), 0.1) * 1_000_000.0
    hatch_width_nm = max(float(cfg.hatch_line_width_mm), 0.01) * 1_000_000.0
    max_label_h_nm = max(
        _MIN_LABEL_HEIGHT_NM, float(cfg.label_max_font_size_mm) * 1_000_000.0
    )
    fill_ratio = max(0.05, min(1.0, float(cfg.label_fill_ratio)))
    vertical_pref = 1.0 + max(0.0, float(cfg.label_rotation_min_gain))

    items: list[PlacedItem] = []
    styles: dict[str, VirtualItemStyle] = {}

    for idx, cutout, cutout_poly in unified_cutouts:
        if include_outline:
            e_idx = 0
            for stroke in edge_strokes(cutout, outline_width_nm):
                edge_id = f"cutout.{idx}.e{e_idx}"
                items.append(
                    PlacedStroke(
                        layer=layer_name,
                        net=None,
                        kind="cutout_outline",
                        id=edge_id,
                        source=None,
                        start=stroke.start,
                        end=stroke.end,
                        center=stroke.center,
                        clockwise=stroke.clockwise,
                        width=stroke.width,
                        cap=stroke.cap,
                        layer_key=layer_key,
                    )
                )
                styles[edge_id] = VirtualItemStyle(stroke="#D71920")
                e_idx += 1
            if isinstance(cutout, PlacedOutline) and cutout.holes:
                for hole_pieces in cutout.holes:
                    for stroke in edge_strokes(
                        PlacedOutline(pieces=hole_pieces), outline_width_nm
                    ):
                        edge_id = f"cutout.{idx}.e{e_idx}"
                        items.append(
                            PlacedStroke(
                                layer=layer_name,
                                net=None,
                                kind="cutout_outline",
                                id=edge_id,
                                source=None,
                                start=stroke.start,
                                end=stroke.end,
                                center=stroke.center,
                                clockwise=stroke.clockwise,
                                width=stroke.width,
                                cap=stroke.cap,
                                layer_key=layer_key,
                            )
                        )
                        styles[edge_id] = VirtualItemStyle(stroke="#D71920")
                        e_idx += 1

        clear_box: BaseGeometry | None = None
        if label_text:
            chosen = fit_cutout_label_polygon(
                cutout_poly,
                aspect,
                max_height=max_label_h_nm,
                min_height=_MIN_LABEL_HEIGHT_NM,
                fill_ratio=fill_ratio,
                vertical_preference_ratio=vertical_pref,
                wall_inset=150_000.0,
            )

            if chosen is not None:
                center, height, angle = chosen
                pad_h = height * (1.0 + 2.0 * _LABEL_PADDING_RATIO)
                pad_w = height * aspect * (1.0 + 2.0 * _LABEL_PADDING_RATIO)
                raw_box = box(
                    center[0] - 0.5 * pad_w,
                    center[1] - 0.5 * pad_h,
                    center[0] + 0.5 * pad_w,
                    center[1] + 0.5 * pad_h,
                )
                clear_box = (
                    affinity.rotate(raw_box, angle, origin=center)
                    if angle != 0.0
                    else raw_box
                )
                label_items = centered_text_items(
                    label_text,
                    center,
                    height,
                    angle_deg=angle,
                    font_mode=options.font_mode,
                    stroke_font=options.stroke_font,
                    font_family=options.font_family,
                    font_bold=options.font_bold,
                    layer_name=layer_name,
                    layer_key=layer_key,
                    kind="cutout_label",
                    id_prefix=f"cutout.{idx}.label",
                )
                for lbl in label_items:
                    items.append(lbl)
                    styles[lbl.id] = VirtualItemStyle(fill="#B91C1C", stroke="#B91C1C")

        if cfg.hatch:
            hatch_items = _hatch_strokes(
                cutout_poly,
                clear_box,
                angle_deg=float(cfg.hatch_angle_deg),
                pitch_nm=pitch_nm,
                stroke_width_nm=hatch_width_nm,
                layer_name=layer_name,
                layer_key=layer_key,
                id_prefix=f"cutout.{idx}",
            )
            for h_item in hatch_items:
                items.append(h_item)
                styles[h_item.id] = VirtualItemStyle(stroke="#E76F73")

    return items, styles, selected


def build_cutouts_layer(
    view: FabView, options: VirtualLayerOptions
) -> VirtualLayerResult:
    """Build the standalone ``CUTOUTS`` virtual layer."""
    spec = VIRTUAL_LAYER_SPECS["CUTOUTS"]
    layer = PlacedLayer(spec.name, spec.role, spec.side)
    outline_width_nm = max(float(options.cutouts.outline_width_mm), 0.01) * 1_000_000.0
    items, styles, _ = _build_cutout_items(
        view,
        options,
        layer_name=spec.name,
        layer_key=spec.key,
        outline_width_nm=outline_width_nm,
        include_outline=True,
    )
    return VirtualLayerResult(
        key=spec.key,
        layer=layer,
        placed=tuple(items),
        styles=styles,
        color_mode=options.cutouts.color_mode,
    )


def build_profile_with_cutout_callouts(
    view: FabView,
    options: VirtualLayerOptions,
    *,
    stroke_width_nm: float = PROFILE_STROKE_NM,
) -> list[PlacedItem]:
    """Build the board profile film (``.GM``) with hatched/labelled cutout callouts.

    Selected cutouts are drawn as stroked outlines + hatch + ``"CUTOUT"`` text
    instead of solid dark fills so the callout remains legible on ``.GM``.
    Any unselected cutouts (e.g. edge notches when ``scope="interior"``) remain
    stroked outlines matching the outer profile stroke width.
    """
    profile = board_profile(view)
    if profile is None:
        return []
    items: list[PlacedItem] = list(edge_strokes(profile.outer, stroke_width_nm))
    callout_items, _, selected = _build_cutout_items(
        view,
        options,
        layer_name="Profile",
        layer_key="PROFILE",
        outline_width_nm=stroke_width_nm,
        include_outline=True,
    )
    items.extend(callout_items)
    for idx, cutout in enumerate(profile.cutouts):
        if idx in selected:
            continue
        for e_idx, stroke in enumerate(edge_strokes(cutout, stroke_width_nm)):
            items.append(
                PlacedStroke(
                    layer="Profile",
                    net=None,
                    kind="profile_cutout_edge",
                    id=f"profile.cutout.{idx}.e{e_idx}",
                    source=None,
                    start=stroke.start,
                    end=stroke.end,
                    center=stroke.center,
                    clockwise=stroke.clockwise,
                    width=stroke.width,
                    cap=stroke.cap,
                    layer_key="PROFILE",
                )
            )
    return items
