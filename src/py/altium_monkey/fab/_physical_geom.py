"""Analytic 2D geometry conversion and planar booleans for physical board models."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any

import msgspec
from geometer.micro_step import (
    StepAnnulus,
    StepArcSegment,
    StepDisk,
    StepExtrusionProfile,
    StepPoint2D,
    StepRing,
    StepShape2D,
)
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from altium_monkey.geom.generated import models as gm

_NM_TO_MM = 1e-6
_CHORD_MM = 0.004


def nm_f(nm: int | float) -> float:
    return float(nm) * _NM_TO_MM


def _is_set(value: Any) -> bool:
    return value is not None and value is not msgspec.UNSET


def _apply_affine(
    x: float,
    y: float,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
) -> StepPoint2D:
    if placement is not None:
        nx = placement.a * x + placement.c * y + nm_f(placement.tx)
        ny = placement.b * x + placement.d * y + nm_f(placement.ty)
        return (nx - origin[0], ny - origin[1])
    return (x - origin[0], y - origin[1])


def _affine_det(placement: gm.GeomAffine2D | None) -> float:
    if placement is None:
        return 1.0
    return placement.a * placement.d - placement.b * placement.c


def _affine_uniform_scale(placement: gm.GeomAffine2D | None) -> float | None:
    if placement is None:
        return 1.0
    sx = math.hypot(placement.a, placement.b)
    sy = math.hypot(placement.c, placement.d)
    dot = placement.a * placement.c + placement.b * placement.d
    if abs(sx - sy) <= 1e-6 * max(1.0, sx) and abs(dot) <= 1e-6 * max(1.0, sx * sy):
        return 0.5 * (sx + sy)
    return None


def _sample_ellipse_points(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    x_rot_deg: float,
    *,
    n: int = 48,
) -> list[StepPoint2D]:
    rad = math.radians(x_rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    pts: list[StepPoint2D] = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        lx, ly = rx * math.cos(t), ry * math.sin(t)
        pts.append((cx + lx * ca - ly * sa, cy + lx * sa + ly * ca))
    return pts


def _sample_arc_points(
    p0: StepPoint2D,
    p1: StepPoint2D,
    center: StepPoint2D,
    clockwise: bool,
    chord_mm: float = _CHORD_MM,
) -> list[StepPoint2D]:
    r0 = math.hypot(p0[0] - center[0], p0[1] - center[1])
    r1 = math.hypot(p1[0] - center[0], p1[1] - center[1])
    r = 0.5 * (r0 + r1)
    if r <= 1e-9:
        return []
    a0 = math.atan2(p0[1] - center[1], p0[0] - center[0])
    a1 = math.atan2(p1[1] - center[1], p1[0] - center[0])
    sweep = (a0 - a1) if clockwise else (a1 - a0)
    while sweep <= 1e-9:
        sweep += 2.0 * math.pi
    while sweep > 2.0 * math.pi + 1e-9:
        sweep -= 2.0 * math.pi
    ratio = max(-1.0, min(1.0, 1.0 - chord_mm / r))
    max_step = max(2.0 * math.acos(ratio), 1e-3)
    steps = max(2, min(256, int(math.ceil(sweep / max_step))))
    pts: list[StepPoint2D] = []
    for s in range(1, steps):
        t = s / steps
        ang = (a0 - t * sweep) if clockwise else (a0 + t * sweep)
        pts.append((center[0] + r * math.cos(ang), center[1] + r * math.sin(ang)))
    return pts


def _geom_ring_to_step_ring(
    ring: gm.GeomRing2D,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
) -> StepRing | None:
    raw_pts = ring.points
    if len(raw_pts) < 2:
        return None
    flipped = _affine_det(placement) < 0.0
    uniform = _affine_uniform_scale(placement) is not None
    raw_segs = ring.segs if _is_set(ring.segs) else ()

    out_pts: list[StepPoint2D] = []
    out_segs: list[StepArcSegment | None] = []
    n = len(raw_pts)
    for i in range(n):
        p0_mm = (nm_f(raw_pts[i].x), nm_f(raw_pts[i].y))
        p1_mm = (nm_f(raw_pts[(i + 1) % n].x), nm_f(raw_pts[(i + 1) % n].y))
        seg = raw_segs[i] if i < len(raw_segs) else None
        tp0 = _apply_affine(p0_mm[0], p0_mm[1], placement, origin)
        if isinstance(seg, gm.GeomPathSegmentCircularArc):
            c_mm = (nm_f(seg.center.x), nm_f(seg.center.y))
            cw = str(seg.direction).lower() == "cw"
            if uniform:
                tc = _apply_affine(c_mm[0], c_mm[1], placement, origin)
                out_pts.append(tp0)
                out_segs.append(
                    StepArcSegment(
                        center=tc,
                        clockwise=(not cw) if flipped else cw,
                    )
                )
            else:
                out_pts.append(tp0)
                out_segs.append(None)
                for mid in _sample_arc_points(p0_mm, p1_mm, c_mm, cw):
                    out_pts.append(_apply_affine(mid[0], mid[1], placement, origin))
                    out_segs.append(None)
        elif isinstance(seg, gm.GeomPathSegmentCircularArcByRadius):
            r = nm_f(seg.radius)
            cw = str(seg.direction).lower() == "cw"
            major = bool(seg.major_arc) if _is_set(seg.major_arc) else False
            dx, dy = p1_mm[0] - p0_mm[0], p1_mm[1] - p0_mm[1]
            chord = math.hypot(dx, dy)
            if r > 1e-9 and chord > 1e-9 and chord <= 2.0 * r + 1e-6:
                h = math.sqrt(max(0.0, r * r - 0.25 * chord * chord))
                mx, my = 0.5 * (p0_mm[0] + p1_mm[0]), 0.5 * (p0_mm[1] + p1_mm[1])
                nx, ny = -dy / chord, dx / chord
                side_sign = -1.0 if (cw != major) else 1.0
                c_mm = (mx + side_sign * h * nx, my + side_sign * h * ny)
                if uniform:
                    tc = _apply_affine(c_mm[0], c_mm[1], placement, origin)
                    out_pts.append(tp0)
                    out_segs.append(
                        StepArcSegment(
                            center=tc,
                            clockwise=(not cw) if flipped else cw,
                        )
                    )
                else:
                    out_pts.append(tp0)
                    out_segs.append(None)
                    for mid in _sample_arc_points(p0_mm, p1_mm, c_mm, cw):
                        out_pts.append(_apply_affine(mid[0], mid[1], placement, origin))
                        out_segs.append(None)
            else:
                out_pts.append(tp0)
                out_segs.append(None)
        elif isinstance(seg, gm.GeomPathSegmentBezier) and seg.control_points:
            out_pts.append(tp0)
            out_segs.append(None)
            ctrls = [p0_mm, *((nm_f(p.x), nm_f(p.y)) for p in seg.control_points), p1_mm]
            for s in range(1, 12):
                t = s / 12.0
                pts = list(ctrls)
                while len(pts) > 1:
                    pts = [
                        (
                            pts[k][0] * (1.0 - t) + pts[k + 1][0] * t,
                            pts[k][1] * (1.0 - t) + pts[k + 1][1] * t,
                        )
                        for k in range(len(pts) - 1)
                    ]
                out_pts.append(_apply_affine(pts[0][0], pts[0][1], placement, origin))
                out_segs.append(None)
        else:
            out_pts.append(tp0)
            out_segs.append(None)
    if len(out_pts) < 2:
        return None
    if len(out_pts) == 2 and not any(s is not None for s in out_segs):
        return None
    return StepRing(points=tuple(out_pts), segs=tuple(out_segs))


def _rounded_rect_ring(
    cx: float,
    cy: float,
    width: float,
    height: float,
    radius: float,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
) -> StepRing | None:
    hw, hh = 0.5 * width, 0.5 * height
    r = max(0.0, min(radius, hw, hh))
    if r <= 1e-6:
        pts = [
            _apply_affine(cx - hw, cy - hh, placement, origin),
            _apply_affine(cx + hw, cy - hh, placement, origin),
            _apply_affine(cx + hw, cy + hh, placement, origin),
            _apply_affine(cx - hw, cy + hh, placement, origin),
        ]
        return StepRing.from_points(pts)
    flipped = _affine_det(placement) < 0.0
    uniform = _affine_uniform_scale(placement) is not None
    corners = [
        ((cx + hw - r, cy - hh), (cx + hw, cy - hh + r), (cx + hw - r, cy - hh + r)),
        ((cx + hw, cy + hh - r), (cx + hw - r, cy + hh), (cx + hw - r, cy + hh - r)),
        ((cx - hw + r, cy + hh), (cx - hw, cy + hh - r), (cx - hw + r, cy + hh - r)),
        ((cx - hw, cy - hh + r), (cx - hw + r, cy - hh), (cx - hw + r, cy - hh + r)),
    ]
    out_pts: list[StepPoint2D] = []
    out_segs: list[StepArcSegment | None] = []
    for p_start, p_end, c_mm in corners:
        ts = _apply_affine(p_start[0], p_start[1], placement, origin)
        te = _apply_affine(p_end[0], p_end[1], placement, origin)
        if not out_pts or math.hypot(ts[0] - out_pts[-1][0], ts[1] - out_pts[-1][1]) > 1e-6:
            out_pts.append(ts)
            if uniform:
                tc = _apply_affine(c_mm[0], c_mm[1], placement, origin)
                out_segs.append(StepArcSegment(center=tc, clockwise=flipped))
            else:
                out_segs.append(None)
                for mid in _sample_arc_points(p_start, p_end, c_mm, False):
                    out_pts.append(_apply_affine(mid[0], mid[1], placement, origin))
                    out_segs.append(None)
        if math.hypot(te[0] - out_pts[-1][0], te[1] - out_pts[-1][1]) > 1e-6:
            out_pts.append(te)
            out_segs.append(None)
    if len(out_pts) < 2:
        return None
    return StepRing(points=tuple(out_pts), segs=tuple(out_segs))


def _disk_to_step_shape(
    shape: gm.GeomDisk2D,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
    scale: float | None,
) -> StepShape2D | None:
    r = nm_f(shape.radius)
    if r <= 1e-7:
        return None
    cx, cy = nm_f(shape.center.x), nm_f(shape.center.y)
    if scale is not None:
        tx, ty = _apply_affine(cx, cy, placement, origin)
        return StepDisk(cx=tx, cy=ty, radius=r * scale)
    pts = [
        _apply_affine(x, y, placement, origin)
        for x, y in _sample_ellipse_points(cx, cy, r, r, 0.0)
    ]
    return StepExtrusionProfile(outer=StepRing.from_points(pts))


def _annulus_to_step_shape(
    shape: gm.GeomAnnulus2D,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
    scale: float | None,
) -> StepShape2D | None:
    ro, ri = nm_f(shape.outer_radius), nm_f(shape.inner_radius)
    if ro <= 1e-7:
        return None
    cx, cy = nm_f(shape.center.x), nm_f(shape.center.y)
    if scale is not None:
        tx, ty = _apply_affine(cx, cy, placement, origin)
        if ri <= 1e-7:
            return StepDisk(cx=tx, cy=ty, radius=ro * scale)
        return StepAnnulus(
            cx=tx, cy=ty, outer_radius=ro * scale, inner_radius=ri * scale
        )
    outer = StepRing.from_points(
        [
            _apply_affine(x, y, placement, origin)
            for x, y in _sample_ellipse_points(cx, cy, ro, ro, 0.0)
        ]
    )
    holes_t: tuple[StepRing, ...] = ()
    if ri > 1e-7:
        holes_t = (
            StepRing.from_points(
                list(
                    reversed(
                        [
                            _apply_affine(x, y, placement, origin)
                            for x, y in _sample_ellipse_points(cx, cy, ri, ri, 0.0)
                        ]
                    )
                )
            ),
        )
    return StepExtrusionProfile(outer=outer, holes=holes_t)


def _chamfered_rect_to_step_shape(
    shape: gm.GeomChamferedRectangle2D,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
) -> StepShape2D | None:
    w, h, ch = nm_f(shape.width), nm_f(shape.height), nm_f(shape.chamfer)
    if w <= 1e-7 or h <= 1e-7:
        return None
    cx, cy = nm_f(shape.center.x), nm_f(shape.center.y)
    hw, hh = 0.5 * w, 0.5 * h
    c = max(0.0, min(ch, hw, hh))
    corners = (
        set(shape.corners) if _is_set(shape.corners) else {"tl", "tr", "br", "bl"}
    )
    raw: list[StepPoint2D] = []
    if "bl" in corners and c > 1e-6:
        raw.extend([(cx - hw + c, cy - hh)])
    else:
        raw.append((cx - hw, cy - hh))
    if "br" in corners and c > 1e-6:
        raw.extend([(cx + hw - c, cy - hh), (cx + hw, cy - hh + c)])
    else:
        raw.append((cx + hw, cy - hh))
    if "tr" in corners and c > 1e-6:
        raw.extend([(cx + hw, cy + hh - c), (cx + hw - c, cy + hh)])
    else:
        raw.append((cx + hw, cy + hh))
    if "tl" in corners and c > 1e-6:
        raw.extend([(cx - hw + c, cy + hh), (cx - hw, cy + hh - c)])
    else:
        raw.append((cx - hw, cy + hh))
    if "bl" in corners and c > 1e-6:
        raw.append((cx - hw, cy - hh + c))
    return StepExtrusionProfile(
        outer=StepRing.from_points(
            [_apply_affine(x, y, placement, origin) for x, y in raw]
        )
    )


def _planar_region_to_step_shape(
    shape: gm.GeomPlanarRegion,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
) -> StepShape2D | None:
    outer = _geom_ring_to_step_ring(shape.outer, placement, origin)
    if outer is None:
        return None
    holes: list[StepRing] = []
    if _is_set(shape.holes):
        for h_ring in shape.holes:
            converted = _geom_ring_to_step_ring(h_ring, placement, origin)
            if converted is not None:
                holes.append(converted)
    return StepExtrusionProfile(outer=outer, holes=tuple(holes))


def geom_area_to_step_shape(
    shape: Any,
    placement: gm.GeomAffine2D | None,
    origin: StepPoint2D,
) -> StepShape2D | None:
    """Convert a FabView GeomArea2D + optional GeomAffine2D to a Micro-STEP shape."""
    p = placement if _is_set(placement) else None
    scale = _affine_uniform_scale(p)
    if isinstance(shape, gm.GeomDisk2D):
        return _disk_to_step_shape(shape, p, origin, scale)
    if isinstance(shape, gm.GeomAnnulus2D):
        return _annulus_to_step_shape(shape, p, origin, scale)
    if isinstance(shape, gm.GeomRectangle2D):
        w, h = nm_f(shape.width), nm_f(shape.height)
        if w <= 1e-7 or h <= 1e-7:
            return None
        ring = _rounded_rect_ring(
            nm_f(shape.center.x), nm_f(shape.center.y), w, h, 0.0, p, origin
        )
        return StepExtrusionProfile(outer=ring) if ring is not None else None
    if isinstance(shape, gm.GeomRoundedRectangle2D):
        w, h, r = nm_f(shape.width), nm_f(shape.height), nm_f(shape.radius)
        if w <= 1e-7 or h <= 1e-7:
            return None
        ring = _rounded_rect_ring(
            nm_f(shape.center.x), nm_f(shape.center.y), w, h, r, p, origin
        )
        return StepExtrusionProfile(outer=ring) if ring is not None else None
    if isinstance(shape, gm.GeomCapsule2D):
        length, width = nm_f(shape.length), nm_f(shape.width)
        if length <= 1e-7 or width <= 1e-7:
            return None
        r = 0.5 * min(length, width)
        ring = _rounded_rect_ring(
            nm_f(shape.center.x), nm_f(shape.center.y), length, width, r, p, origin
        )
        return StepExtrusionProfile(outer=ring) if ring is not None else None
    if isinstance(shape, gm.GeomChamferedRectangle2D):
        return _chamfered_rect_to_step_shape(shape, p, origin)
    if isinstance(shape, gm.GeomTrapezoid2D):
        cx, cy = nm_f(shape.center.x), nm_f(shape.center.y)
        hw, hh = 0.5 * nm_f(shape.width), 0.5 * nm_f(shape.height)
        dx, dy = 0.5 * nm_f(shape.delta_x), 0.5 * nm_f(shape.delta_y)
        raw = [
            (cx - hw - dx, cy - hh - dy),
            (cx + hw + dx, cy - hh + dy),
            (cx + hw - dx, cy + hh - dy),
            (cx - hw + dx, cy + hh + dy),
        ]
        return StepExtrusionProfile(
            outer=StepRing.from_points(
                [_apply_affine(x, y, p, origin) for x, y in raw]
            )
        )
    if isinstance(shape, gm.GeomEllipse2D):
        rx, ry = nm_f(shape.rx), nm_f(shape.ry)
        if rx <= 1e-7 or ry <= 1e-7:
            return None
        cx, cy = nm_f(shape.center.x), nm_f(shape.center.y)
        rot = float(shape.x_rot) if _is_set(shape.x_rot) else 0.0
        pts = [
            _apply_affine(x, y, p, origin)
            for x, y in _sample_ellipse_points(cx, cy, rx, ry, rot)
        ]
        return StepExtrusionProfile(outer=StepRing.from_points(pts))
    if isinstance(shape, gm.GeomPlanarRegion):
        return _planar_region_to_step_shape(shape, p, origin)
    if isinstance(shape, gm.GeomRing2D):
        outer = _geom_ring_to_step_ring(shape, p, origin)
        return StepExtrusionProfile(outer=outer) if outer is not None else None
    return None


def fab_stroke_to_step_shapes(
    stroke: Any,
    origin: StepPoint2D,
) -> list[StepShape2D]:
    """Convert a FabStroke (GeomSweptPath2D) into 2D StepShape2D solids."""
    swept: gm.GeomSweptPath2D = stroke.shape
    half_w = 0.5 * nm_f(swept.width)
    if half_w <= 1e-7:
        return []
    path = swept.path
    pts_raw = path.points
    if not pts_raw:
        return []
    pts_mm = [(nm_f(pt.x) - origin[0], nm_f(pt.y) - origin[1]) for pt in pts_raw]
    if len(pts_mm) == 1:
        return [StepDisk(cx=pts_mm[0][0], cy=pts_mm[0][1], radius=half_w)]

    segs = path.segs if _is_set(path.segs) else ()
    sampled: list[StepPoint2D] = [pts_mm[0]]
    for i in range(len(pts_mm) - 1):
        p0, p1 = pts_mm[i], pts_mm[i + 1]
        seg = segs[i] if i < len(segs) else None
        if isinstance(seg, gm.GeomPathSegmentCircularArc):
            c = (nm_f(seg.center.x) - origin[0], nm_f(seg.center.y) - origin[1])
            cw = str(seg.direction).lower() == "cw"
            sampled.extend(_sample_arc_points(p0, p1, c, cw, chord_mm=0.008))
        elif isinstance(seg, gm.GeomPathSegmentCircularArcByRadius):
            r = nm_f(seg.radius)
            cw = str(seg.direction).lower() == "cw"
            major = bool(seg.major_arc) if _is_set(seg.major_arc) else False
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            chord = math.hypot(dx, dy)
            if r > 1e-9 and chord > 1e-9 and chord <= 2.0 * r + 1e-6:
                h = math.sqrt(max(0.0, r * r - 0.25 * chord * chord))
                mx, my = 0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1])
                nx, ny = -dy / chord, dx / chord
                side_sign = -1.0 if (cw != major) else 1.0
                c = (mx + side_sign * h * nx, my + side_sign * h * ny)
                sampled.extend(_sample_arc_points(p0, p1, c, cw, chord_mm=0.008))
        sampled.append(p1)

    if len(sampled) == 2 and math.hypot(sampled[1][0] - sampled[0][0], sampled[1][1] - sampled[0][1]) <= 1e-7:
        return [StepDisk(cx=sampled[0][0], cy=sampled[0][1], radius=half_w)]

    cap_name = str(swept.cap).lower() if _is_set(swept.cap) else "round"
    cap_style = "flat" if cap_name == "butt" else ("square" if cap_name == "square" else "round")
    join_name = str(swept.join).lower() if _is_set(swept.join) else "round"
    join_style = "mitre" if join_name == "miter" else ("bevel" if join_name == "bevel" else "round")
    geom = LineString(sampled).buffer(half_w, quad_segs=10, cap_style=cap_style, join_style=join_style)
    return shapely_to_step_shapes(geom)


def sample_step_ring(ring: StepRing, chord_mm: float = _CHORD_MM) -> list[StepPoint2D]:
    pts: list[StepPoint2D] = []
    n = len(ring.points)
    for i in range(n):
        p0 = ring.points[i]
        p1 = ring.points[(i + 1) % n]
        pts.append(p0)
        seg = ring.segs[i]
        if seg is not None:
            pts.extend(_sample_arc_points(p0, p1, seg.center, seg.clockwise, chord_mm))
    return pts


def sample_step_shape(shape: StepShape2D, chord_mm: float = _CHORD_MM) -> list[list[StepPoint2D]]:
    if isinstance(shape, StepDisk):
        n = max(16, min(128, int(math.ceil(2.0 * math.pi / max(2.0 * math.acos(max(-1.0, min(1.0, 1.0 - chord_mm / max(shape.radius, 1e-6)))), 1e-3)))))
        return [
            [
                (
                    shape.cx + shape.radius * math.cos(2.0 * math.pi * i / n),
                    shape.cy + shape.radius * math.sin(2.0 * math.pi * i / n),
                )
                for i in range(n)
            ]
        ]
    if isinstance(shape, StepAnnulus):
        n = max(16, min(128, int(math.ceil(2.0 * math.pi / max(2.0 * math.acos(max(-1.0, min(1.0, 1.0 - chord_mm / max(shape.outer_radius, 1e-6)))), 1e-3)))))
        outer = [
            (
                shape.cx + shape.outer_radius * math.cos(2.0 * math.pi * i / n),
                shape.cy + shape.outer_radius * math.sin(2.0 * math.pi * i / n),
            )
            for i in range(n)
        ]
        if shape.inner_radius <= 1e-7:
            return [outer]
        inner = [
            (
                shape.cx + shape.inner_radius * math.cos(-2.0 * math.pi * i / n),
                shape.cy + shape.inner_radius * math.sin(-2.0 * math.pi * i / n),
            )
            for i in range(n)
        ]
        return [outer, inner]
    rings = [sample_step_ring(shape.outer, chord_mm)]
    for h in shape.holes:
        rings.append(sample_step_ring(h, chord_mm))
    return rings


def step_shape_to_shapely(shape: StepShape2D, chord_mm: float = _CHORD_MM) -> BaseGeometry:
    if isinstance(shape, StepDisk):
        return Point(shape.cx, shape.cy).buffer(shape.radius, quad_segs=24)
    if isinstance(shape, StepAnnulus):
        outer = Point(shape.cx, shape.cy).buffer(shape.outer_radius, quad_segs=24)
        if shape.inner_radius <= 1e-7:
            return outer
        return outer.difference(Point(shape.cx, shape.cy).buffer(shape.inner_radius, quad_segs=24))
    rings = sample_step_shape(shape, chord_mm)
    if not rings or len(rings[0]) < 3:
        return Polygon()
    holes = [h for h in rings[1:] if len(h) >= 3]
    poly = Polygon(rings[0], holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return poly


def _coords_to_ring(coords: Sequence[tuple[float, ...]], want_ccw: bool) -> StepRing | None:
    pts = [(float(c[0]), float(c[1])) for c in coords]
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-9:
        pts.pop()
    if len(pts) < 3:
        return None
    area = 0.0
    for i, (x0, y0) in enumerate(pts):
        x1, y1 = pts[(i + 1) % len(pts)]
        area += x0 * y1 - x1 * y0
    if (want_ccw and area < 0.0) or (not want_ccw and area > 0.0):
        pts.reverse()
    return StepRing.from_points(pts)


def _detect_circle(ring: StepRing) -> tuple[float, float, float] | None:
    pts = ring.points
    if len(pts) < 16:
        return None
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in pts]
    mean_r = sum(radii) / len(radii)
    if mean_r <= 1e-6:
        return None
    tol = max(0.0005, mean_r * 1e-3)
    if all(abs(r - mean_r) <= tol for r in radii):
        return (cx, cy, mean_r)
    return None


def shapely_to_step_shapes(geom: BaseGeometry) -> list[StepShape2D]:
    if geom.is_empty:
        return []
    polys: list[Polygon] = []
    if isinstance(geom, Polygon):
        polys.append(geom)
    elif isinstance(geom, MultiPolygon):
        polys.extend(geom.geoms)
    elif hasattr(geom, "geoms"):
        for sub in geom.geoms:  # type: ignore[union-attr]
            if isinstance(sub, Polygon):
                polys.append(sub)
            elif isinstance(sub, MultiPolygon):
                polys.extend(sub.geoms)
    out: list[StepShape2D] = []
    for poly in polys:
        if poly.is_empty or poly.area <= 1e-9:
            continue
        outer = _coords_to_ring(list(poly.exterior.coords), want_ccw=True)
        if outer is None:
            continue
        holes: list[StepRing] = []
        for interior in poly.interiors:
            hr = _coords_to_ring(list(interior.coords), want_ccw=False)
            if hr is not None:
                holes.append(hr)
        outer_circle = _detect_circle(outer)
        if outer_circle is not None and not holes:
            out.append(StepDisk(cx=outer_circle[0], cy=outer_circle[1], radius=outer_circle[2]))
            continue
        if outer_circle is not None and len(holes) == 1:
            inner_circle = _detect_circle(holes[0])
            if (
                inner_circle is not None
                and math.hypot(outer_circle[0] - inner_circle[0], outer_circle[1] - inner_circle[1]) <= 0.0005
                and inner_circle[2] < outer_circle[2]
            ):
                out.append(
                    StepAnnulus(
                        cx=outer_circle[0],
                        cy=outer_circle[1],
                        outer_radius=outer_circle[2],
                        inner_radius=inner_circle[2],
                    )
                )
                continue
        out.append(StepExtrusionProfile(outer=outer, holes=tuple(holes)))
    return out


def shape_bbox(shape: StepShape2D) -> tuple[float, float, float, float]:
    if isinstance(shape, StepDisk):
        return (shape.cx - shape.radius, shape.cy - shape.radius, shape.cx + shape.radius, shape.cy + shape.radius)
    if isinstance(shape, StepAnnulus):
        return (
            shape.cx - shape.outer_radius,
            shape.cy - shape.outer_radius,
            shape.cx + shape.outer_radius,
            shape.cy + shape.outer_radius,
        )
    rings = sample_step_shape(shape, chord_mm=0.02)
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def shapes_union_geom(shapes: Iterable[StepShape2D]) -> BaseGeometry:
    geoms = [g for s in shapes if not (g := step_shape_to_shapely(s)).is_empty]
    if not geoms:
        return Polygon()
    return unary_union(geoms)


def board_intersect(a: Sequence[StepShape2D], b: Sequence[StepShape2D]) -> list[StepShape2D]:
    if not a or not b:
        return []
    ga = shapes_union_geom(a)
    gb = shapes_union_geom(b)
    if ga.is_empty or gb.is_empty:
        return []
    return shapely_to_step_shapes(ga.intersection(gb))


def board_difference(a: Sequence[StepShape2D], b: Sequence[StepShape2D]) -> list[StepShape2D]:
    if not a:
        return []
    if not b:
        return list(a)
    ga = shapes_union_geom(a)
    gb = shapes_union_geom(b)
    if ga.is_empty:
        return []
    if gb.is_empty:
        return list(a)
    return shapely_to_step_shapes(ga.difference(gb))


def shapes_contain_point(shapes: Sequence[StepShape2D], point: StepPoint2D) -> bool:
    pt = Point(point[0], point[1])
    for s in shapes:
        if isinstance(s, StepDisk):
            if math.hypot(point[0] - s.cx, point[1] - s.cy) <= s.radius + 1e-6:
                return True
        elif isinstance(s, StepAnnulus):
            d = math.hypot(point[0] - s.cx, point[1] - s.cy)
            if s.inner_radius - 1e-6 <= d <= s.outer_radius + 1e-6:
                return True
        else:
            if step_shape_to_shapely(s).covers(pt):
                return True
    return False
