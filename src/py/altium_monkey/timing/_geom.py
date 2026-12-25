"""2D copper touch geometry helpers for timing graph adjacency."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..altium_pcb_layer_ref import PcbLayerRef

IU_TO_MM: float = 2.54e-6
TOUCH_TOL_MM: float = 0.005


@dataclass(frozen=True, slots=True)
class TrackNode:
    """Indexed copper track primitive in millimetres."""

    record_index: int
    layer_ref: PcbLayerRef
    layer_id: int
    p0: tuple[float, float]
    p1: tuple[float, float]
    width_mm: float
    length_mm: float
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class ArcNode:
    """Indexed copper arc primitive in millimetres."""

    record_index: int
    layer_ref: PcbLayerRef
    layer_id: int
    center: tuple[float, float]
    radius_mm: float
    start_deg: float
    sweep_deg: float
    p_start: tuple[float, float]
    p_end: tuple[float, float]
    width_mm: float
    length_mm: float
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class PadNode:
    """Indexed pad primitive in millimetres."""

    record_index: int
    center: tuple[float, float]
    substack_index: int
    multi_layer: bool
    plated_hole: bool
    is_round: bool
    single_layer: int | None
    half_x_mm: float
    half_y_mm: float
    cos_r: float
    sin_r: float
    max_radius_mm: float
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class ViaNode:
    """Indexed via primitive in millimetres with resolved drill span."""

    record_index: int
    center: tuple[float, float]
    substack_index: int
    span_top: int
    span_bottom: int
    span_layer_ids: tuple[int, ...]
    provisional_span: bool
    ambiguous_span: bool
    radius_mm: float
    saved_delay_ps: float
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class AreaNode:
    """Indexed copper fill or region polygon in millimetres."""

    layer_id: int
    layer_ref: PcbLayerRef
    ring: tuple[tuple[float, float], ...]
    bbox: tuple[float, float, float, float]
    holes: tuple[tuple[tuple[float, float], ...], ...] = ()
    hole_bboxes: tuple[tuple[float, float, float, float], ...] = ()


def bboxes_within(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    tol: float = TOUCH_TOL_MM,
) -> bool:
    """Return True when two 2D bounding boxes are within tol millimetres."""
    return (
        a[0] <= b[2] + tol
        and a[2] + tol >= b[0]
        and a[1] <= b[3] + tol
        and a[3] + tol >= b[1]
    )


def dist2d(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Euclidean distance between two 2D points."""
    return math.hypot(a[0] - b[0], a[1] - b[1])


def point_segment_dist(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    """Minimum distance from point p to line segment [a, b]."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-18:
        return dist2d(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len_sq))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def segments_intersect(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> bool:
    """Return True when open segments (a0, a1) and (b0, b1) properly cross."""
    o1 = (a1[0] - a0[0]) * (b0[1] - a0[1]) - (a1[1] - a0[1]) * (b0[0] - a0[0])
    o2 = (a1[0] - a0[0]) * (b1[1] - a0[1]) - (a1[1] - a0[1]) * (b1[0] - a0[0])
    o3 = (b1[0] - b0[0]) * (a0[1] - b0[1]) - (b1[1] - b0[1]) * (a0[0] - b0[0])
    o4 = (b1[0] - b0[0]) * (a1[1] - b0[1]) - (b1[1] - b0[1]) * (a1[0] - b0[0])
    return (o1 * o2 < 0.0) and (o3 * o4 < 0.0)


def track_touches_track(
    a: TrackNode, b: TrackNode, *, allow_copper_width: bool = False
) -> bool:
    """Return True when two tracks on the same layer meet or cross."""
    thr = (0.5 * (a.width_mm + b.width_mm) + TOUCH_TOL_MM) if allow_copper_width else TOUCH_TOL_MM
    if segments_intersect(a.p0, a.p1, b.p0, b.p1):
        return True
    return (
        point_segment_dist(a.p0, b.p0, b.p1) <= thr
        or point_segment_dist(a.p1, b.p0, b.p1) <= thr
        or point_segment_dist(b.p0, a.p0, a.p1) <= thr
        or point_segment_dist(b.p1, a.p0, a.p1) <= thr
    )


def _to_pad_local(p: tuple[float, float], pad: PadNode) -> tuple[float, float]:
    dx = p[0] - pad.center[0]
    dy = p[1] - pad.center[1]
    return (dx * pad.cos_r + dy * pad.sin_r, -dx * pad.sin_r + dy * pad.cos_r)


def point_dist_to_pad(p: tuple[float, float], pad: PadNode) -> float:
    """Minimum distance from point p to rotated rectangular pad body."""
    lx, ly = _to_pad_local(p, pad)
    ox = max(abs(lx) - pad.half_x_mm, 0.0)
    oy = max(abs(ly) - pad.half_y_mm, 0.0)
    return math.hypot(ox, oy)


def _pad_corners(pad: PadNode) -> tuple[tuple[float, float], ...]:
    cx, cy = pad.center
    hx, hy = pad.half_x_mm, pad.half_y_mm
    c, s = pad.cos_r, pad.sin_r
    return (
        (cx - hx * c + hy * s, cy - hx * s - hy * c),
        (cx + hx * c + hy * s, cy + hx * s - hy * c),
        (cx + hx * c - hy * s, cy + hx * s + hy * c),
        (cx - hx * c - hy * s, cy - hx * s + hy * c),
    )


def pads_touch_2d(a: PadNode, b: PadNode) -> bool:
    """Exact symmetric 2D touch check between two rotated rectangular pads."""
    ca = _pad_corners(a)
    cb = _pad_corners(b)
    for i in range(4):
        if segment_touches_pad(ca[i], ca[(i + 1) % 4], 0.0, b):
            return True
        if segment_touches_pad(cb[i], cb[(i + 1) % 4], 0.0, a):
            return True
    return False


def _segment_intersects_aabb(
    a: tuple[float, float], b: tuple[float, float], hx: float, hy: float
) -> bool:
    t0, t1 = 0.0, 1.0
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    for p, q in (
        (-dx, a[0] + hx),
        (dx, hx - a[0]),
        (-dy, a[1] + hy),
        (dy, hy - a[1]),
    ):
        if abs(p) <= 1e-18:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
            if t0 > t1:
                return False
    return True


def segment_touches_pad(
    p0: tuple[float, float], p1: tuple[float, float], half_w: float, pad: PadNode
) -> bool:
    """Return True when a capsule segment touches a rotated rectangular pad body."""
    thr = half_w + TOUCH_TOL_MM
    a = _to_pad_local(p0, pad)
    b = _to_pad_local(p1, pad)
    hx, hy = pad.half_x_mm, pad.half_y_mm
    if _segment_intersects_aabb(a, b, hx, hy):
        return True
    corners = ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))
    for i in range(4):
        c0 = corners[i]
        c1 = corners[(i + 1) % 4]
        if (
            point_segment_dist(a, c0, c1) <= thr
            or point_segment_dist(b, c0, c1) <= thr
            or point_segment_dist(c0, a, b) <= thr
        ):
            return True
    return False


def point_to_arc_dist(p: tuple[float, float], arc: ArcNode) -> float:
    """Minimum distance from point p to circular arc centerline."""
    dx = p[0] - arc.center[0]
    dy = p[1] - arc.center[1]
    ang = math.degrees(math.atan2(dy, dx)) % 360.0
    rel = (ang - arc.start_deg) % 360.0
    if rel <= arc.sweep_deg + 1e-6 or arc.sweep_deg >= 360.0 - 1e-6:
        return abs(math.hypot(dx, dy) - arc.radius_mm)
    return min(dist2d(p, arc.p_start), dist2d(p, arc.p_end))


def point_in_ring(
    pt: tuple[float, float], ring: tuple[tuple[float, float], ...]
) -> bool:
    """Ray-casting point-in-polygon check."""
    if not ring:
        return False
    px, py = pt
    inside = False
    ax, ay = ring[-1]
    for bx, by in ring:
        if (ay > py) != (by > py):
            x_int = ax + (py - ay) * (bx - ax) / (by - ay)
            if px < x_int:
                inside = not inside
        ax, ay = bx, by
    return inside


def _ring_touches_disk(
    ring: tuple[tuple[float, float], ...], pt: tuple[float, float], thr: float
) -> bool:
    if not ring:
        return False
    px, py = pt
    thr_sq = thr * thr
    ax, ay = ring[-1]
    for bx, by in ring:
        if (
            px >= (ax if ax < bx else bx) - thr
            and px <= (ax if ax > bx else bx) + thr
            and py >= (ay if ay < by else by) - thr
            and py <= (ay if ay > by else by) + thr
        ):
            dx = bx - ax
            dy = by - ay
            len_sq = dx * dx + dy * dy
            if len_sq <= 1e-18:
                rx, ry = px - ax, py - ay
            else:
                t = ((px - ax) * dx + (py - ay) * dy) / len_sq
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                rx = px - (ax + t * dx)
                ry = py - (ay + t * dy)
            if rx * rx + ry * ry <= thr_sq:
                return True
        ax, ay = bx, by
    return False


def _point_within_bbox(
    pt: tuple[float, float], bbox: tuple[float, float, float, float], tol: float
) -> bool:
    return (
        bbox[0] - tol <= pt[0] <= bbox[2] + tol
        and bbox[1] - tol <= pt[1] <= bbox[3] + tol
    )


def _point_in_any_hole(area: AreaNode, pt: tuple[float, float]) -> bool:
    if len(area.hole_bboxes) == len(area.holes):
        return any(
            _point_within_bbox(pt, hb, 0.0) and point_in_ring(pt, h)
            for h, hb in zip(area.holes, area.hole_bboxes, strict=True)
        )
    return any(point_in_ring(pt, h) for h in area.holes)


def _holes_touch_disk(area: AreaNode, pt: tuple[float, float], thr: float) -> bool:
    if len(area.hole_bboxes) == len(area.holes):
        return any(
            _point_within_bbox(pt, hb, thr) and _ring_touches_disk(h, pt, thr)
            for h, hb in zip(area.holes, area.hole_bboxes, strict=True)
        )
    return any(_ring_touches_disk(h, pt, thr) for h in area.holes)


def area_touches_disk(
    area: AreaNode, pt: tuple[float, float], radius: float
) -> bool:
    """Return True when a disk centered at pt touches or lies inside copper area."""
    thr = radius + TOUCH_TOL_MM
    if not _point_within_bbox(pt, area.bbox, thr):
        return False
    if point_in_ring(pt, area.ring) and not _point_in_any_hole(area, pt):
        return True
    return _ring_touches_disk(area.ring, pt, thr) or _holes_touch_disk(area, pt, thr)


def ring_bbox(
    ring: tuple[tuple[float, float], ...],
) -> tuple[float, float, float, float]:
    """Axis-aligned bounding box of a polygon vertex ring."""
    min_x = min_y = math.inf
    max_x = max_y = -math.inf
    for x, y in ring:
        if x < min_x:
            min_x = x
        if x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        if y > max_y:
            max_y = y
    return (min_x, min_y, max_x, max_y)


class SpatialGrid:
    """Two-level uniform 2D grid (mm) for O(1) same-layer touch queries."""

    __slots__ = ("_inv", "_coarse_inv", "_cells", "_coarse", "_large", "_all")

    def __init__(self, cell_mm: float = 2.0, coarse_mm: float = 20.0) -> None:
        self._inv = 1.0 / cell_mm
        self._coarse_inv = 1.0 / coarse_mm
        self._cells: dict[tuple[int, int], list[int]] = {}
        self._coarse: dict[tuple[int, int], list[int]] = {}
        self._large: list[int] = []
        self._all: list[int] = []

    def insert(self, item_id: int, bbox: tuple[float, float, float, float]) -> None:
        """Register an item id by its 2D bounding box."""
        self._all.append(item_id)
        x0 = math.floor(bbox[0] * self._inv)
        y0 = math.floor(bbox[1] * self._inv)
        x1 = math.floor(bbox[2] * self._inv)
        y1 = math.floor(bbox[3] * self._inv)
        if (x1 - x0 + 1) * (y1 - y0 + 1) <= 64:
            self._insert_cells(self._cells, x0, y0, x1, y1, item_id)
            return
        cx0 = math.floor(bbox[0] * self._coarse_inv)
        cy0 = math.floor(bbox[1] * self._coarse_inv)
        cx1 = math.floor(bbox[2] * self._coarse_inv)
        cy1 = math.floor(bbox[3] * self._coarse_inv)
        if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) <= 64:
            self._insert_cells(self._coarse, cx0, cy0, cx1, cy1, item_id)
            return
        self._large.append(item_id)

    @staticmethod
    def _insert_cells(
        table: dict[tuple[int, int], list[int]],
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        item_id: int,
    ) -> None:
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                key = (cx, cy)
                bucket = table.get(key)
                if bucket is None:
                    table[key] = [item_id]
                else:
                    bucket.append(item_id)

    def _query_coarse(
        self, bbox: tuple[float, float, float, float], tol: float, hits: set[int]
    ) -> None:
        if not self._coarse:
            return
        cx0 = math.floor((bbox[0] - tol) * self._coarse_inv)
        cy0 = math.floor((bbox[1] - tol) * self._coarse_inv)
        cx1 = math.floor((bbox[2] + tol) * self._coarse_inv)
        cy1 = math.floor((bbox[3] + tol) * self._coarse_inv)
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                bucket = self._coarse.get((cx, cy))
                if bucket is not None:
                    hits.update(bucket)

    def query(
        self, bbox: tuple[float, float, float, float], tol: float = TOUCH_TOL_MM
    ) -> set[int] | list[int] | tuple[int, ...]:
        """Return candidate item ids whose bounding box may intersect bbox + tol."""
        if not self._all:
            return ()
        if len(self._all) <= 16:
            return self._all
        x0 = math.floor((bbox[0] - tol) * self._inv)
        y0 = math.floor((bbox[1] - tol) * self._inv)
        x1 = math.floor((bbox[2] + tol) * self._inv)
        y1 = math.floor((bbox[3] + tol) * self._inv)
        if x0 == x1 and y0 == y1 and not self._coarse and not self._large:
            bucket = self._cells.get((x0, y0))
            return bucket if bucket is not None else ()
        if (x1 - x0 + 1) * (y1 - y0 + 1) > 64:
            return self._all
        hits: set[int] = set(self._large)
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                bucket = self._cells.get((cx, cy))
                if bucket is not None:
                    hits.update(bucket)
        self._query_coarse(bbox, tol, hits)
        return hits
