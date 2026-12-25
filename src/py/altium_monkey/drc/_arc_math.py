"""Exact closed-form 2D analytic distance math for circular arc strokes in DRC.

Eliminates arc chord-flattening sagitta false positives (160-1,270 nm) when
circular arc tracks or diff-pair arcs are routed at exact nominal clearance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points


@dataclass(frozen=True, slots=True)
class ArcSpec:
    """Circular arc centerline expanded by `half_width` (round caps)."""

    cx: float
    cy: float
    radius: float
    start: float  # radians
    sweep: float  # signed radians (positive CCW, negative CW)
    half_width: float

    @property
    def p0(self) -> tuple[float, float]:
        return (
            self.cx + self.radius * math.cos(self.start),
            self.cy + self.radius * math.sin(self.start),
        )

    @property
    def p1(self) -> tuple[float, float]:
        end = self.start + self.sweep
        return (
            self.cx + self.radius * math.cos(end),
            self.cy + self.radius * math.sin(end),
        )

    def contains_angle(self, theta: float) -> bool:
        if abs(self.sweep) >= math.tau - 1e-9:
            return True
        if self.sweep >= 0.0:
            delta = (theta - self.start) % math.tau
            return delta <= self.sweep + 1e-9
        delta = (self.start - theta) % math.tau
        return delta <= -self.sweep + 1e-9


@dataclass(frozen=True, slots=True)
class SegSpec:
    """Line segment centerline expanded by `half_width` (round caps)."""

    x0: float
    y0: float
    x1: float
    y1: float
    half_width: float


@dataclass(frozen=True, slots=True)
class DiskSpec:
    """Filled disk centered at `(cx, cy)` with radius `radius`."""

    cx: float
    cy: float
    radius: float


def _point_to_arc_centerline(
    px: float, py: float, arc: ArcSpec
) -> tuple[float, tuple[float, float]]:
    dx = px - arc.cx
    dy = py - arc.cy
    d_c = math.hypot(dx, dy)
    if d_c > 1e-12:
        theta = math.atan2(dy, dx)
        if arc.contains_angle(theta):
            ax = arc.cx + arc.radius * (dx / d_c)
            ay = arc.cy + arc.radius * (dy / d_c)
            return abs(d_c - arc.radius), (ax, ay)
    p0 = arc.p0
    p1 = arc.p1
    d0 = math.hypot(px - p0[0], py - p0[1])
    d1 = math.hypot(px - p1[0], py - p1[1])
    return (d0, p0) if d0 <= d1 else (d1, p1)


def _point_to_segment(
    px: float, py: float, x0: float, y0: float, x1: float, y1: float
) -> tuple[float, tuple[float, float]]:
    vx = x1 - x0
    vy = y1 - y0
    len2 = vx * vx + vy * vy
    if len2 <= 1e-18:
        return math.hypot(px - x0, py - y0), (x0, y0)
    t = max(0.0, min(1.0, ((px - x0) * vx + (py - y0) * vy) / len2))
    qx = x0 + t * vx
    qy = y0 + t * vy
    return math.hypot(px - qx, py - qy), (qx, qy)


def _segment_to_arc_centerline(
    x0: float, y0: float, x1: float, y1: float, arc: ArcSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    # Check exact line-segment / circle intersections first.
    vx = x1 - x0
    vy = y1 - y0
    fx = x0 - arc.cx
    fy = y0 - arc.cy
    a = vx * vx + vy * vy
    if a > 1e-18:
        b = 2.0 * (fx * vx + fy * vy)
        c = fx * fx + fy * fy - arc.radius * arc.radius
        disc = b * b - 4.0 * a * c
        if disc >= 0.0:
            sq = math.sqrt(disc)
            for t in ((-b - sq) / (2.0 * a), (-b + sq) / (2.0 * a)):
                if -1e-12 <= t <= 1.0 + 1e-12:
                    tc = max(0.0, min(1.0, t))
                    ix = x0 + tc * vx
                    iy = y0 + tc * vy
                    if arc.contains_angle(math.atan2(iy - arc.cy, ix - arc.cx)):
                        return 0.0, (ix, iy), (ix, iy)

    # Candidate 1: foot of arc center onto segment -> radial projection onto arc.
    _, foot = _point_to_segment(arc.cx, arc.cy, x0, y0, x1, y1)
    best_d, best_a = _point_to_arc_centerline(foot[0], foot[1], arc)
    best_s = foot

    # Candidates 2-3: segment endpoints -> arc.
    for sx, sy in ((x0, y0), (x1, y1)):
        d, ap = _point_to_arc_centerline(sx, sy, arc)
        if d < best_d:
            best_d, best_s, best_a = d, (sx, sy), ap

    # Candidates 4-5: arc endpoints -> segment.
    for ap in (arc.p0, arc.p1):
        d, sp = _point_to_segment(ap[0], ap[1], x0, y0, x1, y1)
        if d < best_d:
            best_d, best_s, best_a = d, sp, ap

    return best_d, best_s, best_a


def _arc_to_arc_centerline(
    a: ArcSpec, b: ArcSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    dx = b.cx - a.cx
    dy = b.cy - a.cy
    d = math.hypot(dx, dy)
    r1, r2 = a.radius, b.radius

    # Circle-circle intersection check.
    if d > 1e-12 and abs(r1 - r2) - 1e-9 <= d <= r1 + r2 + 1e-9:
        u = (r1 * r1 - r2 * r2 + d * d) / (2.0 * d)
        h2 = max(0.0, r1 * r1 - u * u)
        h = math.sqrt(h2)
        ux, uy = dx / d, dy / d
        mx = a.cx + u * ux
        my = a.cy + u * uy
        for sgn in (-1.0, 1.0):
            ix = mx + sgn * h * (-uy)
            iy = my + sgn * h * ux
            if a.contains_angle(math.atan2(iy - a.cy, ix - a.cx)) and b.contains_angle(
                math.atan2(iy - b.cy, ix - b.cx)
            ):
                return 0.0, (ix, iy), (ix, iy)

    best_d = math.inf
    best_pa = a.p0
    best_pb = b.p0

    # Concentric arcs: overlap in angle means distance = |r1 - r2|.
    if d <= 1e-9:
        for test_angle in (a.start, a.start + a.sweep, a.start + 0.5 * a.sweep, b.start, b.start + b.sweep):
            if a.contains_angle(test_angle) and b.contains_angle(test_angle):
                ca, sa = math.cos(test_angle), math.sin(test_angle)
                pa = (a.cx + r1 * ca, a.cy + r1 * sa)
                pb = (b.cx + r2 * ca, b.cy + r2 * sa)
                cd = abs(r1 - r2)
                if cd < best_d:
                    best_d, best_pa, best_pb = cd, pa, pb
    else:
        # Radial extreme points along line of centers C1 <-> C2.
        theta_ab = math.atan2(dy, dx)
        theta_ba = math.atan2(-dy, -dx)
        for ta in (theta_ab, theta_ba):
            if not a.contains_angle(ta):
                continue
            pa = (a.cx + r1 * math.cos(ta), a.cy + r1 * math.sin(ta))
            for tb in (theta_ab, theta_ba):
                if not b.contains_angle(tb):
                    continue
                pb = (b.cx + r2 * math.cos(tb), b.cy + r2 * math.sin(tb))
                cd = math.hypot(pa[0] - pb[0], pa[1] - pb[1])
                if cd < best_d:
                    best_d, best_pa, best_pb = cd, pa, pb

    # Endpoint-to-other-arc checks.
    for pa in (a.p0, a.p1):
        cd, pb = _point_to_arc_centerline(pa[0], pa[1], b)
        if cd < best_d:
            best_d, best_pa, best_pb = cd, pa, pb
    for pb in (b.p0, b.p1):
        cd, pa = _point_to_arc_centerline(pb[0], pb[1], a)
        if cd < best_d:
            best_d, best_pa, best_pb = cd, pa, pb

    return best_d, best_pa, best_pb


def _arc_to_geometry(
    arc: ArcSpec, geom: BaseGeometry
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    # Check if any sample on arc centerline is strictly inside the polygon.
    mid_ang = arc.start + 0.5 * arc.sweep
    mid_pt = (arc.cx + arc.radius * math.cos(mid_ang), arc.cy + arc.radius * math.sin(mid_ang))
    for pt in (arc.p0, mid_pt, arc.p1):
        if geom.covers(Point(pt)):
            return 0.0, pt, pt

    lines: list[list[tuple[float, float]]] = []
    if isinstance(geom, Polygon):
        for ring in (geom.exterior, *geom.interiors):
            lines.append([(float(c[0]), float(c[1])) for c in ring.coords])
    elif isinstance(geom, MultiPolygon):
        for poly in geom.geoms:
            for ring in (poly.exterior, *poly.interiors):
                lines.append([(float(c[0]), float(c[1])) for c in ring.coords])
    elif isinstance(geom, LineString):
        lines.append([(float(c[0]), float(c[1])) for c in geom.coords])
    elif isinstance(geom, MultiLineString):
        for part in geom.geoms:
            lines.append([(float(c[0]), float(c[1])) for c in part.coords])
    else:
        return max(0.0, float(geom.distance(Point(mid_pt))) - arc.half_width), mid_pt, mid_pt

    best_d = math.inf
    best_pa = arc.p0
    best_pg = arc.p0
    for coords in lines:
        for i in range(len(coords) - 1):
            x0, y0 = coords[i]
            x1, y1 = coords[i + 1]
            cd, sp, ap = _segment_to_arc_centerline(x0, y0, x1, y1, arc)
            if cd < best_d:
                best_d, best_pa, best_pg = cd, ap, sp
                if best_d <= 0.0:
                    return 0.0, best_pa, best_pg
    return max(0.0, best_d - arc.half_width), best_pa, best_pg


def _segment_to_segment_centerline(
    a: SegSpec, b: SegSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    ax, ay = a.x1 - a.x0, a.y1 - a.y0
    bx, by = b.x1 - b.x0, b.y1 - b.y0
    cross = ax * by - ay * bx
    if abs(cross) > 1e-12:
        dx, dy = b.x0 - a.x0, b.y0 - a.y0
        t = (dx * by - dy * bx) / cross
        u = (dx * ay - dy * ax) / cross
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            ix, iy = a.x0 + t * ax, a.y0 + t * ay
            return 0.0, (ix, iy), (ix, iy)
    best_d = math.inf
    best_pa = (a.x0, a.y0)
    best_pb = (b.x0, b.y0)
    for sx, sy in ((a.x0, a.y0), (a.x1, a.y1)):
        cd, pb = _point_to_segment(sx, sy, b.x0, b.y0, b.x1, b.y1)
        if cd < best_d:
            best_d, best_pa, best_pb = cd, (sx, sy), pb
    for sx, sy in ((b.x0, b.y0), (b.x1, b.y1)):
        cd, pa = _point_to_segment(sx, sy, a.x0, a.y0, a.x1, a.y1)
        if cd < best_d:
            best_d, best_pa, best_pb = cd, pa, (sx, sy)
    return best_d, best_pa, best_pb


def _move_toward(
    origin: tuple[float, float], target: tuple[float, float], dist_nm: float
) -> tuple[float, float]:
    dx = target[0] - origin[0]
    dy = target[1] - origin[1]
    span = math.hypot(dx, dy)
    if span <= 1e-12 or dist_nm <= 0.0:
        return origin
    step = min(dist_nm, span)
    return (origin[0] + step * dx / span, origin[1] + step * dy / span)


def _disk_seg_distance_nm(
    seg_a: SegSpec | None,
    disk_a: DiskSpec | None,
    seg_b: SegSpec | None,
    disk_b: DiskSpec | None,
) -> tuple[float, tuple[float, float], tuple[float, float]] | None:
    if disk_a is not None and disk_b is not None:
        ca = (disk_a.cx, disk_a.cy)
        cb = (disk_b.cx, disk_b.cy)
        d_c = math.hypot(cb[0] - ca[0], cb[1] - ca[1])
        gap = max(0.0, d_c - disk_a.radius - disk_b.radius)
        return gap, _move_toward(ca, cb, disk_a.radius), _move_toward(cb, ca, disk_b.radius)
    if disk_a is not None and seg_b is not None:
        ca = (disk_a.cx, disk_a.cy)
        cd, cb = _point_to_segment(
            disk_a.cx, disk_a.cy, seg_b.x0, seg_b.y0, seg_b.x1, seg_b.y1
        )
        gap = max(0.0, cd - disk_a.radius - seg_b.half_width)
        return gap, _move_toward(ca, cb, disk_a.radius), _move_toward(cb, ca, seg_b.half_width)
    if seg_a is not None and disk_b is not None:
        cb = (disk_b.cx, disk_b.cy)
        cd, ca = _point_to_segment(
            disk_b.cx, disk_b.cy, seg_a.x0, seg_a.y0, seg_a.x1, seg_a.y1
        )
        gap = max(0.0, cd - seg_a.half_width - disk_b.radius)
        return gap, _move_toward(ca, cb, seg_a.half_width), _move_toward(cb, ca, disk_b.radius)
    if seg_a is not None and seg_b is not None:
        cd, ca, cb = _segment_to_segment_centerline(seg_a, seg_b)
        gap = max(0.0, cd - seg_a.half_width - seg_b.half_width)
        return gap, _move_toward(ca, cb, seg_a.half_width), _move_toward(cb, ca, seg_b.half_width)
    return None


def _disk_to_geometry(
    disk: DiskSpec, geom: BaseGeometry
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    center = Point(disk.cx, disk.cy)
    dist_c = float(center.distance(geom))
    gap = max(0.0, dist_c - disk.radius)
    ca = (disk.cx, disk.cy)
    if dist_c <= 1e-12:
        return 0.0, ca, ca
    _, pb_geom = nearest_points(center, geom)
    pb = (float(pb_geom.x), float(pb_geom.y))
    return gap, _move_toward(ca, pb, disk.radius), pb


def _seg_to_geometry(
    seg: SegSpec, geom: BaseGeometry
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    line = (
        Point(seg.x0, seg.y0)
        if seg.x0 == seg.x1 and seg.y0 == seg.y1
        else LineString([(seg.x0, seg.y0), (seg.x1, seg.y1)])
    )
    dist_c = float(line.distance(geom))
    gap = max(0.0, dist_c - seg.half_width)
    pa_geom, pb_geom = nearest_points(line, geom)
    pa = (float(pa_geom.x), float(pa_geom.y))
    pb = (float(pb_geom.x), float(pb_geom.y))
    if dist_c <= 1e-12:
        return 0.0, pa, pb
    return gap, _move_toward(pa, pb, seg.half_width), pb


def exact_arc_distance_nm(
    arc_a: ArcSpec | None,
    seg_a: SegSpec | None,
    disk_a: DiskSpec | None,
    geom_a: BaseGeometry,
    arc_b: ArcSpec | None,
    seg_b: SegSpec | None,
    disk_b: DiskSpec | None,
    geom_b: BaseGeometry,
) -> tuple[float, tuple[float, float], tuple[float, float]] | None:
    """Compute exact analytic distance for Arc/Disk/Segment primitive pairs.

    Returns `(distance_nm, witness_a, witness_b)` or `None` when general
    polygon geometry fallback is required.
    """
    if arc_a is None and arc_b is None:
        direct = _disk_seg_distance_nm(seg_a, disk_a, seg_b, disk_b)
        if direct is not None:
            return direct
        if disk_a is not None:
            return _disk_to_geometry(disk_a, geom_b)
        if disk_b is not None:
            d, pb, pa = _disk_to_geometry(disk_b, geom_a)
            return d, pa, pb
        if seg_a is not None:
            return _seg_to_geometry(seg_a, geom_b)
        if seg_b is not None:
            d, pb, pa = _seg_to_geometry(seg_b, geom_a)
            return d, pa, pb
        return None
    if arc_a is not None and arc_b is not None:
        cd, pa, pb = _arc_to_arc_centerline(arc_a, arc_b)
        return max(0.0, cd - arc_a.half_width - arc_b.half_width), pa, pb
    swapped = False
    if arc_a is None:
        swapped = True
        arc_a, seg_a, disk_a, geom_a, arc_b, seg_b, disk_b, geom_b = (
            arc_b, seg_b, disk_b, geom_b, arc_a, seg_a, disk_a, geom_a
        )
    assert arc_a is not None
    if disk_b is not None:
        cd, pa = _point_to_arc_centerline(disk_b.cx, disk_b.cy, arc_a)
        d = max(0.0, cd - arc_a.half_width - disk_b.radius)
        pb = (disk_b.cx, disk_b.cy)
    elif seg_b is not None:
        cd, pb, pa = _segment_to_arc_centerline(seg_b.x0, seg_b.y0, seg_b.x1, seg_b.y1, arc_a)
        d = max(0.0, cd - arc_a.half_width - seg_b.half_width)
    else:
        d, pa, pb = _arc_to_geometry(arc_a, geom_b)
    return (d, pb, pa) if swapped else (d, pa, pb)


def stroke_specs_for_drc(
    item: object,
) -> tuple[ArcSpec | None, SegSpec | None]:
    """Derive exact analytic ``ArcSpec`` or ``SegSpec`` for a round-capped stroke."""
    width = float(getattr(item, "width", 0.0))
    half_w = max(width * 0.5, 0.0)
    cap = getattr(item, "cap", None)
    if cap != "round":
        return (None, None)
    start = getattr(item, "start")
    end = getattr(item, "end")
    center = getattr(item, "center", None)
    if center is not None:
        cx, cy = float(center[0]), float(center[1])
        ar = math.hypot(float(start[0]) - cx, float(start[1]) - cy)
        if ar > 1.0:
            s_ang = math.atan2(float(start[1]) - cy, float(start[0]) - cx)
            e_ang = math.atan2(float(end[1]) - cy, float(end[0]) - cx)
            sw = (e_ang - s_ang) % math.tau
            if bool(getattr(item, "clockwise", False)):
                sw = sw - math.tau if sw > 0.0 else -math.tau
            elif sw == 0.0:
                sw = math.tau
            return (ArcSpec(cx, cy, ar, s_ang, sw, half_w), None)
        return (None, None)
    return (
        None,
        SegSpec(float(start[0]), float(start[1]), float(end[0]), float(end[1]), half_w),
    )
