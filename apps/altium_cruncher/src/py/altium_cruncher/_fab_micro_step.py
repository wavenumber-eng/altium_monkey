"""FabView & Planar-STEP -> Micro-STEP AP242/AP214 bridge for 2.5D PCB exports.

Provides two clean entry points built on :mod:`altium_cruncher._micro_step`:
1. :func:`fab_view_to_micro_step` / :func:`pcbdoc_to_micro_step` - converts
   Altium ``FabView`` geometry (``pcbdoc.fab().view()``) directly into compact,
   instanced AP242/AP214 STEP files.
2. :func:`write_planar_step_micro` - converts a ``geometry.planar_step.request.a0``
   payload (as emitted by ``pcb-layer-step`` / ``mate``) directly into an
   analytic, instanced AP242/AP214 STEP file with fast 2D boolean cutouts and
   optional 2D region fusion.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import fnmatch
import math
from pathlib import Path
from typing import Literal, TypeAlias

from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabHole,
    FabLand,
    FabProfile,
    FabStroke,
)
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegmentBezier,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPlanarRegion,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomTrapezoid2D,
)
from msgspec import UNSET, UnsetType
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree
from shapely.validation import make_valid

from altium_cruncher._micro_step import (
    MicroStepStats,
    StepAnnulus,
    StepArcSegment,
    StepBody,
    StepDisk,
    StepExtrusionProfile,
    StepPoint2D,
    StepRing,
    StepSchema,
    StepShape2D,
    build_micro_step,
    write_micro_step,
)

DrillMode: TypeAlias = Literal["none", "overlay", "cut"]
OriginMode: TypeAlias = Literal["board_origin", "lower_left", "absolute"]
OutlineMode: TypeAlias = Literal["solid", "frame", "none"]
RgbColor: TypeAlias = tuple[float, float, float]

_NM_TO_MM = 1e-6
_EPS = 1e-6
_CONCENTRIC_TOL_MM = 2e-3
_CIRCLE_DETECT_TOL_MM = 1e-4

# Default CAD colors matching pcb-layer-step / mate conventions
COLOR_BOARD_SOLID: RgbColor = (0.16, 0.42, 0.22)
COLOR_BOARD_FRAME: RgbColor = (0.95, 0.85, 0.15)
COLOR_COPPER: RgbColor = (0.72, 0.45, 0.20)
COLOR_COPPER_PAD: RgbColor = (0.82, 0.56, 0.24)
COLOR_COPPER_VIA: RgbColor = (0.76, 0.48, 0.22)
COLOR_DRILL_PLATED: RgbColor = (0.88, 0.88, 0.90)
COLOR_DRILL_NPTH: RgbColor = (0.22, 0.22, 0.25)
COLOR_TEST_POINT: RgbColor = (0.95, 0.12, 0.12)
COLOR_VIRTUAL_DEFAULT: RgbColor = (0.15, 0.65, 0.95)

VIRTUAL_LAYER_COLORS: dict[str, RgbColor] = {
    "CUTOUTS": (0.95, 0.50, 0.10),
    "PIN1_TOP": (0.95, 0.15, 0.15),
    "PIN1_BOTTOM": (0.95, 0.15, 0.15),
    "DIODES_TOP": (0.95, 0.80, 0.10),
    "DIODES_BOTTOM": (0.95, 0.80, 0.10),
    "ASSEMBLY_OUTLINES_TOP": (0.20, 0.70, 0.95),
    "ASSEMBLY_OUTLINES_BOTTOM": (0.20, 0.70, 0.95),
    "ASSEMBLY_DESIGNATORS_TOP": (0.85, 0.85, 0.95),
    "ASSEMBLY_DESIGNATORS_BOTTOM": (0.85, 0.85, 0.95),
}


@dataclass(frozen=True, slots=True)
class FabMicroStepOptions:
    """Configuration for converting a ``FabView`` into a Micro-STEP model."""

    layer_key: str = "BOTTOM"
    schema: StepSchema = "ap242"
    origin_mode: OriginMode = "board_origin"
    outline_mode: OutlineMode = "solid"
    outline_frame_width_mm: float = 0.25
    board_thickness_mm: float | None = None
    copper_thickness_mm: float = 0.035
    copper_z_mm: float | None = None
    pad_thickness_bias_mm: float = 0.010
    via_thickness_bias_mm: float = 0.006
    area_thickness_bias_mm: float = 0.003
    include_lands: bool = True
    include_strokes: bool = True
    include_areas: bool = True
    include_vias: bool = True
    drill_mode: DrillMode = "overlay"
    drill_overlay_ring_width_mm: float = 0.08
    drill_overlay_thickness_mm: float = 0.06
    drill_overlay_shape: Literal["ring", "solid"] = "ring"
    fuse: bool = False
    highlight_test_points: bool = False
    highlight_designators: tuple[str, ...] = ()
    highlight_color: RgbColor = COLOR_TEST_POINT
    virtual_layers: tuple[str, ...] = ()
    virtual_layer_z_offset_mm: float = 0.05
    virtual_layer_thickness_mm: float = 0.035
    enable_instancing: bool = True
    min_instance_count: int = 2
    board_color: RgbColor | None = None
    copper_color: RgbColor = COLOR_COPPER
    pad_color: RgbColor = COLOR_COPPER_PAD
    via_color: RgbColor = COLOR_COPPER_VIA


@dataclass(frozen=True, slots=True)
class FabMicroStepResult:
    """Result of ``fab_view_to_micro_step`` including expected bounds."""

    step_text: str
    stats: MicroStepStats
    expected_bounds_mm: tuple[float, float, float, float, float, float]
    origin_offset_mm: StepPoint2D
    body_names: tuple[str, ...]


# ---------------------------------------------------------------------------
# Coordinate & affine helpers
# ---------------------------------------------------------------------------


def _apply_affine_xy(
    x_mm: float,
    y_mm: float,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepPoint2D:
    if isinstance(placement, UnsetType):
        return (x_mm - ox_mm, y_mm - oy_mm)
    tx_mm = placement.tx * _NM_TO_MM
    ty_mm = placement.ty * _NM_TO_MM
    gx = placement.a * x_mm + placement.b * y_mm + tx_mm
    gy = placement.c * x_mm + placement.d * y_mm + ty_mm
    return (gx - ox_mm, gy - oy_mm)


def _affine_det(placement: GeomAffine2D | UnsetType) -> float:
    if isinstance(placement, UnsetType):
        return 1.0
    return placement.a * placement.d - placement.b * placement.c


def _transform_ring(
    ring: StepRing,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepRing:
    mirrored = _affine_det(placement) < 0.0
    pts = tuple(
        _apply_affine_xy(p[0], p[1], placement, ox_mm, oy_mm) for p in ring.points
    )
    segs: list[StepArcSegment | None] = []
    for seg in ring.segs:
        if seg is None:
            segs.append(None)
        else:
            nc = _apply_affine_xy(
                seg.center[0], seg.center[1], placement, ox_mm, oy_mm
            )
            segs.append(
                StepArcSegment(
                    center=nc,
                    clockwise=(not seg.clockwise) if mirrored else seg.clockwise,
                    major_arc=seg.major_arc,
                )
            )
    return StepRing(pts, tuple(segs))


# ---------------------------------------------------------------------------
# Geom -> StepShape2D exact analytic converters
# ---------------------------------------------------------------------------


def _arc_center_from_radius(
    p0: StepPoint2D,
    p1: StepPoint2D,
    radius: float,
    clockwise: bool,
    major_arc: bool,
) -> StepPoint2D | None:
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    chord = math.hypot(dx, dy)
    if chord < _EPS:
        return None
    half = 0.5 * chord
    r = max(radius, half)
    h = math.sqrt(max(0.0, r * r - half * half))
    mx = 0.5 * (p0[0] + p1[0])
    my = 0.5 * (p0[1] + p1[1])
    nx = -dy / chord
    ny = dx / chord
    on_left = (not clockwise) ^ major_arc
    sign = 1.0 if on_left else -1.0
    return (mx + sign * h * nx, my + sign * h * ny)


def _append_bezier_points(
    p0: StepPoint2D,
    p1: StepPoint2D,
    seg: GeomPathSegmentBezier,
    local_pts: list[StepPoint2D],
    local_segs: list[StepArcSegment | None],
) -> None:
    cps = [(pt.x * _NM_TO_MM, pt.y * _NM_TO_MM) for pt in seg.control_points]
    steps = 16
    for k in range(steps):
        t = k / steps
        u = 1.0 - t
        if len(cps) == 1:
            bx = u * u * p0[0] + 2 * u * t * cps[0][0] + t * t * p1[0]
            by = u * u * p0[1] + 2 * u * t * cps[0][1] + t * t * p1[1]
        else:
            bx = (
                u**3 * p0[0]
                + 3 * u * u * t * cps[0][0]
                + 3 * u * t * t * cps[1][0]
                + t**3 * p1[0]
            )
            by = (
                u**3 * p0[1]
                + 3 * u * u * t * cps[0][1]
                + 3 * u * t * t * cps[1][1]
                + t**3 * p1[1]
            )
        local_pts.append((bx, by))
        local_segs.append(None)


def _geom_seg_to_step_arc(
    p0: StepPoint2D, p1: StepPoint2D, seg: object
) -> StepArcSegment | None:
    if isinstance(seg, GeomPathSegmentCircularArc):
        c = (seg.center.x * _NM_TO_MM, seg.center.y * _NM_TO_MM)
        return StepArcSegment(
            center=c, clockwise=(seg.direction == "cw"), major_arc=seg.major_arc
        )
    if isinstance(seg, GeomPathSegmentCircularArcByRadius):
        c = _arc_center_from_radius(
            p0,
            p1,
            seg.radius * _NM_TO_MM,
            clockwise=(seg.direction == "cw"),
            major_arc=seg.major_arc,
        )
        if c is None:
            return None
        return StepArcSegment(
            center=c, clockwise=(seg.direction == "cw"), major_arc=seg.major_arc
        )
    return None


def _geom_ring_to_step_ring(
    ring: GeomRing2D,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepRing | None:
    raw_pts = ring.points
    raw_segs = ring.segs
    n = len(raw_pts)
    if n < 2 or len(raw_segs) != n:
        return None

    local_pts: list[StepPoint2D] = []
    local_segs: list[StepArcSegment | None] = []
    for i in range(n):
        p0 = (raw_pts[i].x * _NM_TO_MM, raw_pts[i].y * _NM_TO_MM)
        p1 = (raw_pts[(i + 1) % n].x * _NM_TO_MM, raw_pts[(i + 1) % n].y * _NM_TO_MM)
        seg = raw_segs[i]
        if isinstance(seg, GeomPathSegmentBezier):
            _append_bezier_points(p0, p1, seg, local_pts, local_segs)
        else:
            local_pts.append(p0)
            local_segs.append(_geom_seg_to_step_arc(p0, p1, seg))

    if len(local_pts) < 2:
        return None
    return _transform_ring(
        StepRing(tuple(local_pts), tuple(local_segs)), placement, ox_mm, oy_mm
    )


def _capsule_profile(
    cx: float,
    cy: float,
    length: float,
    width: float,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepShape2D:
    if length <= width + _EPS:
        gx, gy = _apply_affine_xy(cx, cy, placement, ox_mm, oy_mm)
        return StepDisk(gx, gy, 0.5 * max(length, width))
    r = 0.5 * width
    half_straight = 0.5 * (length - width)
    c_right = (cx + half_straight, cy)
    c_left = (cx - half_straight, cy)
    ring = StepRing(
        points=(
            (c_left[0], cy - r),
            (c_right[0], cy - r),
            (c_right[0], cy + r),
            (c_left[0], cy + r),
        ),
        segs=(
            None,
            StepArcSegment(c_right, clockwise=False),
            None,
            StepArcSegment(c_left, clockwise=False),
        ),
    )
    return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))


def _rounded_rect_profile(
    cx: float,
    cy: float,
    width: float,
    height: float,
    radius: float,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepShape2D:
    hw = 0.5 * width
    hh = 0.5 * height
    r = max(0.0, min(radius, hw, hh))
    if r <= _EPS:
        ring = StepRing(
            points=(
                (cx - hw, cy - hh),
                (cx + hw, cy - hh),
                (cx + hw, cy + hh),
                (cx - hw, cy + hh),
            ),
            segs=(None, None, None, None),
        )
        return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))

    if abs(hw - r) <= _EPS and abs(hh - r) <= _EPS:
        gx, gy = _apply_affine_xy(cx, cy, placement, ox_mm, oy_mm)
        return StepDisk(gx, gy, r)

    if abs(hh - r) <= _EPS:
        return _capsule_profile(cx, cy, width, height, placement, ox_mm, oy_mm)
    if abs(hw - r) <= _EPS:
        half_s = hh - r
        c_top = (cx, cy + half_s)
        c_bot = (cx, cy - half_s)
        ring = StepRing(
            points=(
                (cx + r, c_bot[1]),
                (cx + r, c_top[1]),
                (cx - r, c_top[1]),
                (cx - r, c_bot[1]),
            ),
            segs=(
                None,
                StepArcSegment(c_top, clockwise=False),
                None,
                StepArcSegment(c_bot, clockwise=False),
            ),
        )
        return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))

    c_tr = (cx + hw - r, cy + hh - r)
    c_tl = (cx - hw + r, cy + hh - r)
    c_bl = (cx - hw + r, cy - hh + r)
    c_br = (cx + hw - r, cy - hh + r)
    ring = StepRing(
        points=(
            (cx - hw + r, cy - hh),
            (cx + hw - r, cy - hh),
            (cx + hw, cy - hh + r),
            (cx + hw, cy + hh - r),
            (cx + hw - r, cy + hh),
            (cx - hw + r, cy + hh),
            (cx - hw, cy + hh - r),
            (cx - hw, cy - hh + r),
        ),
        segs=(
            None,
            StepArcSegment(c_br, clockwise=False),
            None,
            StepArcSegment(c_tr, clockwise=False),
            None,
            StepArcSegment(c_tl, clockwise=False),
            None,
            StepArcSegment(c_bl, clockwise=False),
        ),
    )
    return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))


def _chamfered_rect_to_step_shape(
    shape: GeomChamferedRectangle2D,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepShape2D:
    w = shape.width * _NM_TO_MM
    h = shape.height * _NM_TO_MM
    c = min(shape.chamfer * _NM_TO_MM, 0.5 * w - _EPS, 0.5 * h - _EPS)
    cx, cy = shape.center.x_mm, shape.center.y_mm
    hw, hh = 0.5 * w, 0.5 * h
    corners = set(shape.corners)
    corner_specs = (
        ("lower_left", (cx - hw, cy - hh), ((cx - hw, cy - hh + c), (cx - hw + c, cy - hh))),
        ("lower_right", (cx + hw, cy - hh), ((cx + hw - c, cy - hh), (cx + hw, cy - hh + c))),
        ("upper_right", (cx + hw, cy + hh), ((cx + hw, cy + hh - c), (cx + hw - c, cy + hh))),
        ("upper_left", (cx - hw, cy + hh), ((cx - hw + c, cy + hh), (cx - hw, cy + hh - c))),
    )
    pts: list[StepPoint2D] = []
    for name, sharp, chamfered in corner_specs:
        if name in corners and c > _EPS:
            pts.extend(chamfered)
        else:
            pts.append(sharp)
    ring = StepRing(tuple(pts), tuple(None for _ in pts))
    return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))


def _basic_geom_area_to_step_shape(
    shape: GeomArea2D,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepShape2D | None:
    if isinstance(shape, GeomDisk2D):
        r = shape.radius * _NM_TO_MM
        if r <= _EPS:
            return None
        gx, gy = _apply_affine_xy(shape.center.x_mm, shape.center.y_mm, placement, ox_mm, oy_mm)
        return StepDisk(gx, gy, r)
    if isinstance(shape, GeomAnnulus2D):
        ro, ri = shape.outer_radius * _NM_TO_MM, shape.inner_radius * _NM_TO_MM
        if ro <= _EPS:
            return None
        gx, gy = _apply_affine_xy(shape.center.x_mm, shape.center.y_mm, placement, ox_mm, oy_mm)
        return StepDisk(gx, gy, ro) if ri <= _EPS or ri >= ro - _EPS else StepAnnulus(gx, gy, ro, ri)
    if isinstance(shape, GeomRectangle2D):
        w, h = shape.width * _NM_TO_MM, shape.height * _NM_TO_MM
        if w <= _EPS or h <= _EPS:
            return None
        cx, cy, hw, hh = shape.center.x_mm, shape.center.y_mm, 0.5 * w, 0.5 * h
        ring = StepRing(
            ((cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)),
            (None, None, None, None),
        )
        return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))
    return None


def _polygon_geom_area_to_step_shape(
    shape: GeomArea2D,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepShape2D | None:
    if isinstance(shape, GeomChamferedRectangle2D):
        return _chamfered_rect_to_step_shape(shape, placement, ox_mm, oy_mm)
    if isinstance(shape, GeomTrapezoid2D):
        w, h = shape.width * _NM_TO_MM, shape.height * _NM_TO_MM
        dx, dy = shape.delta_x * _NM_TO_MM, shape.delta_y * _NM_TO_MM
        cx, cy, hw, hh = shape.center.x_mm, shape.center.y_mm, 0.5 * w, 0.5 * h
        ring = StepRing(
            (
                (cx - hw - 0.5 * dx, cy - hh - 0.5 * dy),
                (cx + hw + 0.5 * dx, cy - hh + 0.5 * dy),
                (cx + hw - 0.5 * dx, cy + hh - 0.5 * dy),
                (cx - hw + 0.5 * dx, cy + hh + 0.5 * dy),
            ),
            (None, None, None, None),
        )
        return StepExtrusionProfile(_transform_ring(ring, placement, ox_mm, oy_mm))
    if isinstance(shape, GeomPlanarRegion):
        outer = _geom_ring_to_step_ring(shape.outer, placement, ox_mm, oy_mm)
        if outer is None:
            return None
        holes = tuple(
            sh
            for hring in shape.holes
            if (sh := _geom_ring_to_step_ring(hring, placement, ox_mm, oy_mm)) is not None
        )
        return StepExtrusionProfile(outer, holes)
    return None


def geom_area_to_step_shape(
    shape: GeomArea2D,
    placement: GeomAffine2D | UnsetType,
    ox_mm: float,
    oy_mm: float,
) -> StepShape2D | None:
    """Convert any ``GeomArea2D`` plus optional affine placement to ``StepShape2D``."""
    if isinstance(shape, (GeomDisk2D, GeomAnnulus2D, GeomRectangle2D)):
        return _basic_geom_area_to_step_shape(shape, placement, ox_mm, oy_mm)
    if isinstance(shape, GeomRoundedRectangle2D):
        w, h = shape.width * _NM_TO_MM, shape.height * _NM_TO_MM
        if w <= _EPS or h <= _EPS:
            return None
        return _rounded_rect_profile(
            shape.center.x_mm, shape.center.y_mm, w, h, shape.radius * _NM_TO_MM, placement, ox_mm, oy_mm
        )
    if isinstance(shape, GeomCapsule2D):
        length, width = shape.length * _NM_TO_MM, shape.width * _NM_TO_MM
        if length <= _EPS or width <= _EPS:
            return None
        return _capsule_profile(
            shape.center.x_mm, shape.center.y_mm, length, width, placement, ox_mm, oy_mm
        )
    return _polygon_geom_area_to_step_shape(shape, placement, ox_mm, oy_mm)


def _line_stroke_shape(
    p0: StepPoint2D,
    p1: StepPoint2D,
    width_mm: float,
    cap: str,
) -> StepShape2D | None:
    r = 0.5 * width_mm
    if r <= _EPS:
        return None
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length <= _EPS:
        return StepDisk(p0[0], p0[1], r)
    ux = dx / length
    uy = dy / length
    nx = -uy * r
    ny = ux * r
    if cap == "butt":
        ring = StepRing(
            points=(
                (p0[0] - nx, p0[1] - ny),
                (p1[0] - nx, p1[1] - ny),
                (p1[0] + nx, p1[1] + ny),
                (p0[0] + nx, p0[1] + ny),
            ),
            segs=(None, None, None, None),
        )
        return StepExtrusionProfile(ring)
    if cap == "square":
        s0 = (p0[0] - ux * r, p0[1] - uy * r)
        s1 = (p1[0] + ux * r, p1[1] + uy * r)
        ring = StepRing(
            points=(
                (s0[0] - nx, s0[1] - ny),
                (s1[0] - nx, s1[1] - ny),
                (s1[0] + nx, s1[1] + ny),
                (s0[0] + nx, s0[1] + ny),
            ),
            segs=(None, None, None, None),
        )
        return StepExtrusionProfile(ring)
    ring = StepRing(
        points=(
            (p0[0] - nx, p0[1] - ny),
            (p1[0] - nx, p1[1] - ny),
            (p1[0] + nx, p1[1] + ny),
            (p0[0] + nx, p0[1] + ny),
        ),
        segs=(
            None,
            StepArcSegment(p1, clockwise=False),
            None,
            StepArcSegment(p0, clockwise=False),
        ),
    )
    return StepExtrusionProfile(ring)


def _full_arc_ring_shape(cx: float, cy: float, radius: float, half_w: float) -> StepShape2D:
    r_out = radius + half_w
    r_in = radius - half_w
    return StepAnnulus(cx, cy, r_out, r_in) if r_in > _EPS else StepDisk(cx, cy, r_out)


def _partial_arc_stroke_profile(
    center: StepPoint2D,
    start_p: StepPoint2D,
    end_p: StepPoint2D,
    a0: float,
    a1: float,
    r_out: float,
    r_in: float,
    cap: str,
) -> StepExtrusionProfile:
    cx, cy = center
    points = (
        (cx + r_out * math.cos(a0), cy + r_out * math.sin(a0)),
        (cx + r_out * math.cos(a1), cy + r_out * math.sin(a1)),
        (cx + r_in * math.cos(a1), cy + r_in * math.sin(a1)),
        (cx + r_in * math.cos(a0), cy + r_in * math.sin(a0)),
    )
    end_cap = None if cap == "butt" else StepArcSegment(end_p, clockwise=False)
    start_cap = None if cap == "butt" else StepArcSegment(start_p, clockwise=False)
    return StepExtrusionProfile(
        StepRing(
            points=points,
            segs=(
                StepArcSegment(center, clockwise=False),
                end_cap,
                StepArcSegment(center, clockwise=True),
                start_cap,
            ),
        )
    )


def _arc_stroke_shape(
    p0: StepPoint2D,
    p1: StepPoint2D,
    center: StepPoint2D,
    clockwise: bool,
    width_mm: float,
    cap: str,
    full_turn: bool,
) -> StepShape2D | None:
    half_w = 0.5 * width_mm
    if half_w <= _EPS:
        return None
    cx, cy = center
    radius = 0.5 * (math.hypot(p0[0] - cx, p0[1] - cy) + math.hypot(p1[0] - cx, p1[1] - cy))
    if radius <= _EPS:
        return StepDisk(cx, cy, half_w)
    if full_turn or math.hypot(p1[0] - p0[0], p1[1] - p0[1]) <= _EPS:
        return _full_arc_ring_shape(cx, cy, radius, half_w)

    start_p, end_p = (p1, p0) if clockwise else (p0, p1)
    a0 = math.atan2(start_p[1] - cy, start_p[0] - cx)
    a1 = math.atan2(end_p[1] - cy, end_p[0] - cx)
    sweep = (a1 - a0) % (2.0 * math.pi)
    if sweep <= _EPS or sweep >= 2.0 * math.pi - _EPS:
        return _full_arc_ring_shape(cx, cy, radius, half_w)
    r_out, r_in = radius + half_w, radius - half_w
    if r_in <= _EPS:
        return StepDisk(cx, cy, r_out)
    return _partial_arc_stroke_profile(center, start_p, end_p, a0, a1, r_out, r_in, cap)


def _stroke_segment_to_shape(
    p0: StepPoint2D,
    p1: StepPoint2D,
    seg: object,
    ox_mm: float,
    oy_mm: float,
    width_mm: float,
    cap: str,
    full_turn: bool,
) -> StepShape2D | None:
    if isinstance(seg, GeomPathSegmentCircularArc):
        c = (seg.center.x * _NM_TO_MM - ox_mm, seg.center.y * _NM_TO_MM - oy_mm)
        return _arc_stroke_shape(
            p0, p1, c, clockwise=(seg.direction == "cw"), width_mm=width_mm, cap=cap, full_turn=full_turn
        )
    if isinstance(seg, GeomPathSegmentCircularArcByRadius):
        c = _arc_center_from_radius(
            p0, p1, seg.radius * _NM_TO_MM, clockwise=(seg.direction == "cw"), major_arc=seg.major_arc
        )
        if c is None:
            return None
        return _arc_stroke_shape(
            p0, p1, c, clockwise=(seg.direction == "cw"), width_mm=width_mm, cap=cap, full_turn=False
        )
    return _line_stroke_shape(p0, p1, width_mm, cap)


def fab_stroke_to_step_shapes(
    stroke: FabStroke,
    ox_mm: float,
    oy_mm: float,
) -> list[StepShape2D]:
    """Convert one ``FabStroke`` (line or circular arc) to exact ``StepShape2D``s."""
    swept = stroke.shape
    width_mm = swept.width * _NM_TO_MM
    if width_mm <= _EPS:
        return []
    pts = [
        (p.x * _NM_TO_MM - ox_mm, p.y * _NM_TO_MM - oy_mm) for p in swept.path.points
    ]
    segs = swept.path.segs
    single_full_turn = (stroke.full_turn is True) and len(segs) == 1
    out: list[StepShape2D] = []
    for i, seg in enumerate(segs):
        sh = _stroke_segment_to_shape(
            pts[i], pts[i + 1], seg, ox_mm, oy_mm, width_mm, swept.cap, single_full_turn
        )
        if sh is not None:
            out.append(sh)
    return out


# ---------------------------------------------------------------------------
# Shapely conversions for 2D drill cutting & optional 2D fusing
# ---------------------------------------------------------------------------


def _ring_bbox(ring: StepRing) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    n = len(ring.points)
    for i, p0 in enumerate(ring.points):
        xs.append(p0[0])
        ys.append(p0[1])
        seg = ring.segs[i]
        if seg is not None:
            p1 = ring.points[(i + 1) % n]
            cx, cy = seg.center
            r = 0.5 * (
                math.hypot(p0[0] - cx, p0[1] - cy)
                + math.hypot(p1[0] - cx, p1[1] - cy)
            )
            a0 = math.atan2(p0[1] - cy, p0[0] - cx) % (2.0 * math.pi)
            a1 = math.atan2(p1[1] - cy, p1[0] - cx) % (2.0 * math.pi)
            if seg.clockwise:
                sweep = (a0 - a1) % (2.0 * math.pi)
                if sweep < 1e-7:
                    sweep = 2.0 * math.pi
                for cardinal in (0.0, 0.5 * math.pi, math.pi, 1.5 * math.pi):
                    d = (a0 - cardinal) % (2.0 * math.pi)
                    if d <= sweep + 1e-7:
                        xs.append(cx + r * math.cos(cardinal))
                        ys.append(cy + r * math.sin(cardinal))
            else:
                sweep = (a1 - a0) % (2.0 * math.pi)
                if sweep < 1e-7:
                    sweep = 2.0 * math.pi
                for cardinal in (0.0, 0.5 * math.pi, math.pi, 1.5 * math.pi):
                    d = (cardinal - a0) % (2.0 * math.pi)
                    if d <= sweep + 1e-7:
                        xs.append(cx + r * math.cos(cardinal))
                        ys.append(cy + r * math.sin(cardinal))
    return (min(xs), min(ys), max(xs), max(ys))


def _shape_bbox(shape: StepShape2D) -> tuple[float, float, float, float]:
    if isinstance(shape, StepDisk):
        return (
            shape.cx - shape.radius,
            shape.cy - shape.radius,
            shape.cx + shape.radius,
            shape.cy + shape.radius,
        )
    if isinstance(shape, StepAnnulus):
        return (
            shape.cx - shape.outer_radius,
            shape.cy - shape.outer_radius,
            shape.cx + shape.outer_radius,
            shape.cy + shape.outer_radius,
        )
    return _ring_bbox(shape.outer)


def _sample_ring_xy(ring: StepRing, arc_steps_per_turn: int = 32) -> list[StepPoint2D]:
    coords: list[StepPoint2D] = []
    n = len(ring.points)
    for i in range(n):
        p0 = ring.points[i]
        p1 = ring.points[(i + 1) % n]
        seg = ring.segs[i]
        if seg is None:
            coords.append(p0)
        else:
            cx, cy = seg.center
            r = 0.5 * (
                math.hypot(p0[0] - cx, p0[1] - cy)
                + math.hypot(p1[0] - cx, p1[1] - cy)
            )
            a0 = math.atan2(p0[1] - cy, p0[0] - cx)
            a1 = math.atan2(p1[1] - cy, p1[0] - cx)
            if seg.clockwise:
                delta = (a0 - a1) % (2.0 * math.pi)
                if delta < 1e-7:
                    delta = 2.0 * math.pi
                sweep = -delta
            else:
                delta = (a1 - a0) % (2.0 * math.pi)
                if delta < 1e-7:
                    delta = 2.0 * math.pi
                sweep = delta
            steps = max(
                4, int(math.ceil(abs(sweep) / (2.0 * math.pi) * arc_steps_per_turn))
            )
            for k in range(steps):
                ang = a0 + sweep * (k / steps)
                coords.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return coords


def _step_shape_to_shapely(shape: StepShape2D, circle_steps: int = 16) -> BaseGeometry:
    if isinstance(shape, StepDisk):
        pts = [
            (
                shape.cx + shape.radius * math.cos(2.0 * math.pi * k / circle_steps),
                shape.cy + shape.radius * math.sin(2.0 * math.pi * k / circle_steps),
            )
            for k in range(circle_steps)
        ]
        return Polygon(pts)
    if isinstance(shape, StepAnnulus):
        outer = [
            (
                shape.cx
                + shape.outer_radius * math.cos(2.0 * math.pi * k / circle_steps),
                shape.cy
                + shape.outer_radius * math.sin(2.0 * math.pi * k / circle_steps),
            )
            for k in range(circle_steps)
        ]
        inner = [
            (
                shape.cx
                + shape.inner_radius * math.cos(-2.0 * math.pi * k / circle_steps),
                shape.cy
                + shape.inner_radius * math.sin(-2.0 * math.pi * k / circle_steps),
            )
            for k in range(circle_steps)
        ]
        return Polygon(outer, [inner])
    outer_coords = _sample_ring_xy(shape.outer, circle_steps)
    hole_coords = [_sample_ring_xy(h, circle_steps) for h in shape.holes]
    poly = Polygon(outer_coords, hole_coords)
    if not poly.is_valid:
        poly = make_valid(poly)
    return poly


def _clean_poly_ring_coords(
    raw_coords: list[tuple[float, float]], min_edge_mm: float = 1e-4
) -> list[StepPoint2D]:
    """Drop consecutive near-duplicate vertices (including wrap-around) from a Shapely ring."""
    pts: list[StepPoint2D] = []
    for x, y in raw_coords:
        pt = (float(x), float(y))
        if (
            not pts
            or math.hypot(pt[0] - pts[-1][0], pt[1] - pts[-1][1]) >= min_edge_mm
        ):
            pts.append(pt)
    while (
        len(pts) > 2
        and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < min_edge_mm
    ):
        pts.pop()
    return pts


def _extract_shapely_polys(g: BaseGeometry) -> list[Polygon]:
    if isinstance(g, Polygon):
        return [g]
    if isinstance(g, MultiPolygon):
        return list(g.geoms)
    if not hasattr(g, "geoms"):
        return []
    found: list[Polygon] = []
    for sub in g.geoms:  # type: ignore[union-attr]
        if isinstance(sub, Polygon):
            found.append(sub)
        elif isinstance(sub, MultiPolygon):
            found.extend(sub.geoms)
    return found


def _polygon_has_pinch(poly: Polygon) -> bool:
    if not poly.interiors:
        return False
    if any(poly.exterior.distance(hole) < 1e-3 for hole in poly.interiors):
        return True
    for i in range(len(poly.interiors)):
        for j in range(i + 1, len(poly.interiors)):
            if poly.interiors[i].distance(poly.interiors[j]) < 1e-3:
                return True
    return False


def _polygon_to_step_profile(poly: Polygon) -> StepExtrusionProfile | None:
    if poly.is_empty or poly.area < 1e-5:
        return None
    ext = _clean_poly_ring_coords(
        [(float(c[0]), float(c[1])) for c in list(poly.exterior.coords)[:-1]]
    )
    if len(ext) < 3:
        return None
    holes: list[StepRing] = []
    for interior in poly.interiors:
        icoords = _clean_poly_ring_coords(
            [(float(c[0]), float(c[1])) for c in list(interior.coords)[:-1]]
        )
        if len(icoords) >= 3 and Polygon(icoords).area >= 1e-5:
            holes.append(StepRing(points=tuple(icoords), segs=tuple(None for _ in icoords)))
    return StepExtrusionProfile(StepRing(tuple(ext), tuple(None for _ in ext)), tuple(holes))


def _shapely_to_step_shapes(
    geom: BaseGeometry, *, simplify_tol_mm: float = 0.002
) -> list[StepShape2D]:
    if geom.is_empty:
        return []
    if simplify_tol_mm > 0.0:
        geom = geom.simplify(simplify_tol_mm, preserve_topology=True)
    if not geom.is_valid:
        geom = make_valid(geom)

    depinched: list[Polygon] = []
    for poly in _extract_shapely_polys(geom):
        if poly.is_empty or poly.area < 1e-5:
            continue
        if _polygon_has_pinch(poly):
            opened = poly.buffer(-1e-3, join_style="mitre").buffer(1e-3, join_style="mitre")
            depinched.extend(_extract_shapely_polys(opened))
        else:
            depinched.append(poly)

    return [
        prof
        for poly in depinched
        if (prof := _polygon_to_step_profile(poly)) is not None
    ]


def _bbox_polygon(bbox: tuple[float, float, float, float]) -> Polygon:
    x0, y0, x1, y1 = bbox
    return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def _disk_to_semicircle_ring(
    cx: float, cy: float, radius: float, *, clockwise: bool
) -> StepRing:
    seg = StepArcSegment((cx, cy), clockwise=clockwise)
    return StepRing(((cx + radius, cy), (cx - radius, cy)), (seg, seg))


def _hole_shape_to_cw_ring(hole: StepShape2D) -> StepRing | None:
    """Convert an isolated hole shape into an exact analytic CW StepRing."""
    if isinstance(hole, StepDisk):
        if hole.radius <= _EPS:
            return None
        return _disk_to_semicircle_ring(hole.cx, hole.cy, hole.radius, clockwise=True)
    if isinstance(hole, StepExtrusionProfile) and not hole.holes:
        return hole.outer
    return None


def _concentric_disk_cut(
    shape: StepShape2D, hole: StepShape2D
) -> tuple[bool, StepShape2D | None]:
    """Handle concentric disk/annulus minus circular drill. Returns ``(handled, result)``."""
    if not isinstance(hole, StepDisk):
        return False, None
    if isinstance(shape, StepDisk):
        if math.hypot(hole.cx - shape.cx, hole.cy - shape.cy) > _CONCENTRIC_TOL_MM:
            return False, None
        if hole.radius >= shape.radius - _EPS:
            return True, None
        return True, StepAnnulus(shape.cx, shape.cy, shape.radius, hole.radius)
    if isinstance(shape, StepAnnulus):
        if math.hypot(hole.cx - shape.cx, hole.cy - shape.cy) > _CONCENTRIC_TOL_MM:
            return False, None
        if hole.radius <= shape.inner_radius + _EPS:
            return True, shape
        if hole.radius >= shape.outer_radius - _EPS:
            return True, None
        return True, StepAnnulus(shape.cx, shape.cy, shape.outer_radius, hole.radius)
    return False, None


def _shape_as_profile(shape: StepShape2D) -> StepExtrusionProfile | None:
    if isinstance(shape, StepExtrusionProfile):
        return shape
    if isinstance(shape, StepDisk) and shape.radius > _EPS:
        return StepExtrusionProfile(
            _disk_to_semicircle_ring(shape.cx, shape.cy, shape.radius, clockwise=False)
        )
    return None


def _attach_matching_holes(
    ss: StepShape2D, matched: list[StepRing]
) -> StepShape2D:
    if not isinstance(ss, StepExtrusionProfile) or not matched:
        return ss
    ssp = _step_shape_to_shapely(ss, circle_steps=16)
    sm = [hr for hr in matched if ssp.contains(Polygon(_sample_ring_xy(hr, 12)))]
    return StepExtrusionProfile(ss.outer, (*ss.holes, *sm))


def _partition_isolated_holes_for_poly(
    dsp: Polygon, isolated_analytic: list[StepRing]
) -> tuple[list[StepRing], list[BaseGeometry]]:
    matched: list[StepRing] = []
    extra_cut: list[BaseGeometry] = []
    dsp_bound = dsp.boundary
    for hr in isolated_analytic:
        hp = Polygon(_sample_ring_xy(hr, 16))
        if not dsp.intersects(hp):
            continue
        if dsp.contains(hp) and dsp_bound.distance(hp) > 5e-3:
            matched.append(hr)
        else:
            extra_cut.append(hp)
    return matched, extra_cut


def _reapply_isolated_holes_to_piece(
    ds: StepShape2D,
    isolated_analytic: list[StepRing],
) -> list[StepShape2D]:
    if not isinstance(ds, StepExtrusionProfile):
        return [ds]
    dsp = _step_shape_to_shapely(ds, circle_steps=16)
    if not isinstance(dsp, Polygon) or dsp.is_empty:
        return []
    matched, extra_cut = _partition_isolated_holes_for_poly(dsp, isolated_analytic)
    if not extra_cut:
        return [StepExtrusionProfile(ds.outer, (*ds.holes, *matched))]
    sub_cutter = extra_cut[0] if len(extra_cut) == 1 else unary_union(extra_cut)
    return [_attach_matching_holes(ss, matched) for ss in _shapely_to_step_shapes(dsp.difference(sub_cutter))]


def _is_isolated_analytic_hole(
    local_i: int,
    h_idx: int,
    hit_idxs: list[int],
    hit_boxes: list[Polygon],
    local_tree: STRtree,
    spoly: Polygon,
    sbound: BaseGeometry,
    hole_shapes: list[StepShape2D],
    hole_polys_cache: dict[int, BaseGeometry],
) -> StepRing | None:
    ring = _hole_shape_to_cw_ring(hole_shapes[h_idx])
    if ring is None:
        return None
    h_poly = hole_polys_cache[h_idx]
    if not (spoly.contains(h_poly) and sbound.distance(h_poly) > 5e-3):
        return None
    neighbors = [
        int(j)
        for j in local_tree.query(hit_boxes[local_i], predicate="intersects")
        if int(j) != local_i
    ]
    if any(h_poly.intersects(hole_polys_cache[hit_idxs[j]]) for j in neighbors):
        return None
    return ring


def _subtract_holes_from_profile(
    profile_shape: StepExtrusionProfile,
    spoly: Polygon,
    hit_idxs: list[int],
    hole_shapes: list[StepShape2D],
    hole_boxes: list[Polygon],
    hole_polys_cache: dict[int, BaseGeometry],
) -> list[StepShape2D]:
    hit_boxes = [hole_boxes[idx] for idx in hit_idxs]
    local_tree = STRtree(hit_boxes)
    isolated_analytic: list[StepRing] = []
    complex_holes: list[BaseGeometry] = []
    sbound = spoly.boundary
    for local_i, h_idx in enumerate(hit_idxs):
        ring = _is_isolated_analytic_hole(
            local_i, h_idx, hit_idxs, hit_boxes, local_tree, spoly, sbound, hole_shapes, hole_polys_cache
        )
        if ring is not None:
            isolated_analytic.append(ring)
        else:
            complex_holes.append(hole_polys_cache[h_idx])

    if not complex_holes:
        return [StepExtrusionProfile(profile_shape.outer, (*profile_shape.holes, *isolated_analytic))]
    cutter = complex_holes[0] if len(complex_holes) == 1 else unary_union(complex_holes)
    diff_shapes = _shapely_to_step_shapes(spoly.difference(cutter))
    if not isolated_analytic:
        return diff_shapes
    out: list[StepShape2D] = []
    for ds in diff_shapes:
        out.extend(_reapply_isolated_holes_to_piece(ds, isolated_analytic))
    return out


def _single_hole_fast_path(
    shape: StepShape2D, hole_idxs: list[int], hole_shapes: list[StepShape2D]
) -> tuple[bool, list[StepShape2D]]:
    if len(hole_idxs) != 1:
        return False, []
    handled, result = _concentric_disk_cut(shape, hole_shapes[hole_idxs[0]])
    if not handled:
        return False, []
    return True, ([] if result is None else [result])


def _subtract_drills_from_single_shape(
    shape: StepShape2D,
    candidate_idxs: list[int],
    hole_shapes: list[StepShape2D],
    hole_boxes: list[Polygon],
    hole_polys_cache: dict[int, BaseGeometry],
) -> list[StepShape2D]:
    if isinstance(shape, StepDisk):
        handled, fast_res = _single_hole_fast_path(shape, candidate_idxs, hole_shapes)
        if handled:
            return fast_res

    spoly = _step_shape_to_shapely(shape, circle_steps=24)
    if spoly.is_empty:
        return []
    hit_idxs = [
        idx
        for idx in candidate_idxs
        if spoly.intersects(
            hole_polys_cache.setdefault(idx, _step_shape_to_shapely(hole_shapes[idx], circle_steps=20))
        )
    ]
    if not hit_idxs:
        return [shape]
    handled, fast_res = _single_hole_fast_path(shape, hit_idxs, hole_shapes)
    if handled:
        return fast_res

    profile_shape = _shape_as_profile(shape)
    if profile_shape is not None and isinstance(spoly, Polygon):
        return _subtract_holes_from_profile(
            profile_shape, spoly, hit_idxs, hole_shapes, hole_boxes, hole_polys_cache
        )
    hit_polys = [hole_polys_cache[idx] for idx in hit_idxs]
    cutter = hit_polys[0] if len(hit_polys) == 1 else unary_union(hit_polys)
    return _shapely_to_step_shapes(spoly.difference(cutter))


def _subtract_drills_from_shapes(
    shapes: list[StepShape2D],
    hole_shapes: list[StepShape2D],
) -> list[StepShape2D]:
    """Subtract 2D drill/cutout regions from shapes with AABB + exact analytic fast paths."""
    if not shapes or not hole_shapes:
        return shapes

    hole_boxes = [_bbox_polygon(_shape_bbox(h)) for h in hole_shapes]
    hole_tree = STRtree(hole_boxes)
    hole_polys_cache: dict[int, BaseGeometry] = {}
    output: list[StepShape2D] = []
    for shape in shapes:
        sbox = _bbox_polygon(_shape_bbox(shape))
        candidate_idxs = [int(i) for i in hole_tree.query(sbox, predicate="intersects")]
        if not candidate_idxs:
            output.append(shape)
            continue
        output.extend(
            _subtract_drills_from_single_shape(
                shape, candidate_idxs, hole_shapes, hole_boxes, hole_polys_cache
            )
        )
    return output


def _shapes_may_touch(a: StepShape2D, b: StepShape2D) -> bool:
    """Fast exact reject for disjoint disks/annuli whose AABBs graze diagonally."""
    if isinstance(a, StepDisk | StepAnnulus) and isinstance(b, StepDisk | StepAnnulus):
        ra = a.radius if isinstance(a, StepDisk) else a.outer_radius
        rb = b.radius if isinstance(b, StepDisk) else b.outer_radius
        return math.hypot(a.cx - b.cx, a.cy - b.cy) <= ra + rb + 1e-4
    return True


def _fuse_touching_shapes(shapes: list[StepShape2D]) -> list[StepShape2D]:
    """Fuse overlapping/touching 2D shapes via AABB clustering + Shapely union.

    Isolated singleton shapes remain completely untouched, preserving exact
    analytic circles/annuli/profiles and assembly instancing.
    """
    n = len(shapes)
    if n < 2:
        return shapes

    boxes = [_bbox_polygon(_shape_bbox(s)) for s in shapes]
    tree = STRtree(boxes)

    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[ra] = rb

    for i in range(n):
        for j_raw in tree.query(boxes[i], predicate="intersects"):
            j = int(j_raw)
            if j > i and _shapes_may_touch(shapes[i], shapes[j]):
                _union(i, j)

    clusters: dict[int, list[int]] = {}
    for i in range(n):
        clusters.setdefault(_find(i), []).append(i)

    output: list[StepShape2D] = []
    for members in clusters.values():
        if len(members) == 1:
            output.append(shapes[members[0]])
            continue
        polys = [_step_shape_to_shapely(shapes[m]) for m in members]
        merged = unary_union(polys)
        output.extend(_shapely_to_step_shapes(merged))
    return output


# ---------------------------------------------------------------------------
# geometry.planar_step.request.a0 -> Micro-STEP AP242/AP214 writer
# ---------------------------------------------------------------------------


def _parse_hex_color(value: object, default: RgbColor = COLOR_COPPER) -> RgbColor:
    """Parse ``#RRGGBB``, ``#AARRGGBB``, or ``#RGB`` into normalized ``(r, g, b)``."""
    if not isinstance(value, str):
        return default
    raw = value.strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if len(raw) == 8:
        raw = raw[2:]
    elif len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return default
    try:
        r = int(raw[0:2], 16) / 255.0
        g = int(raw[2:4], 16) / 255.0
        b = int(raw[4:6], 16) / 255.0
    except ValueError:
        return default
    return (r, g, b)


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _is_seq(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def _parse_request_segment(seg: object) -> StepArcSegment | None:
    if not isinstance(seg, Mapping) or str(seg.get("kind", "")).lower() != "arc":
        return None
    center = seg.get("center")
    if not _is_seq(center):
        return None
    center_seq = center if isinstance(center, Sequence) else ()
    if len(center_seq) < 2:
        return None
    clockwise = str(seg.get("sweep", "ccw")).strip().lower() == "cw"
    return StepArcSegment(
        center=(_as_float(center_seq[0]), _as_float(center_seq[1])),
        clockwise=clockwise,
    )


def _parse_request_points(raw_points: object) -> list[StepPoint2D]:
    if not _is_seq(raw_points):
        return []
    return [
        (_as_float(pt[0]), _as_float(pt[1]))
        for pt in (raw_points if isinstance(raw_points, Sequence) else ())
        if _is_seq(pt) and len(pt) >= 2
    ]


def _request_ring_to_step_ring(raw_ring: object) -> StepRing | None:
    """Convert one ``geometry.planar_step.request.a0`` ring dict to ``StepRing``."""
    if not isinstance(raw_ring, Mapping):
        return None
    points = _parse_request_points(raw_ring.get("points"))
    n = len(points)
    if n < 2:
        return None
    raw_segs = raw_ring.get("segments")
    if _is_seq(raw_segs) and len(raw_segs) == n:  # type: ignore[arg-type]
        segs = [_parse_request_segment(seg) for seg in raw_segs]  # type: ignore[union-attr]
    else:
        segs = [None] * n
    if n == 2 and segs[0] is None and segs[1] is None:
        return None
    return StepRing(tuple(points), tuple(segs))


def _circle_ring_arc_sweep(
    p0: StepPoint2D, p1: StepPoint2D, cx: float, cy: float, cw: bool
) -> float:
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    delta = (a0 - a1) % (2.0 * math.pi) if cw else (a1 - a0) % (2.0 * math.pi)
    return 2.0 * math.pi if delta < 1e-6 else delta


def _detect_exact_circle(ring: StepRing) -> tuple[float, float, float] | None:
    """Detect a closed full-circle ring (e.g. 2 semicircles or 4 quarter-arcs)."""
    n = len(ring.points)
    if n < 2 or ring.segs[0] is None:
        return None
    cx, cy = ring.segs[0].center
    cw = ring.segs[0].clockwise
    radii: list[float] = []
    total_sweep = 0.0
    for i in range(n):
        seg = ring.segs[i]
        if (
            seg is None
            or seg.clockwise != cw
            or math.hypot(seg.center[0] - cx, seg.center[1] - cy) > _CIRCLE_DETECT_TOL_MM
        ):
            return None
        p0, p1 = ring.points[i], ring.points[(i + 1) % n]
        r0 = math.hypot(p0[0] - cx, p0[1] - cy)
        if r0 <= _EPS:
            return None
        radii.append(r0)
        total_sweep += _circle_ring_arc_sweep(p0, p1, cx, cy, cw)
    avg_r = sum(radii) / len(radii)
    if any(abs(r - avg_r) > _CIRCLE_DETECT_TOL_MM for r in radii):
        return None
    if abs(total_sweep - 2.0 * math.pi) > 1e-3:
        return None
    return (cx, cy, avg_r)


def _compact_hole_ring(hr: StepRing) -> StepRing:
    hc = _detect_exact_circle(hr)
    if hc is not None:
        return _disk_to_semicircle_ring(hc[0], hc[1], hc[2], clockwise=True)
    return hr


def _concentric_annulus_from_circle(
    cx: float, cy: float, r_out: float, hole_rings: list[StepRing]
) -> StepAnnulus | None:
    if len(hole_rings) != 1:
        return None
    ic = _detect_exact_circle(hole_rings[0])
    if (
        ic is not None
        and math.hypot(ic[0] - cx, ic[1] - cy) <= _CONCENTRIC_TOL_MM
        and _EPS < ic[2] < r_out - _EPS
    ):
        return StepAnnulus(cx, cy, r_out, ic[2])
    return None


def _request_region_to_step_shape(raw_region: object) -> StepShape2D | None:
    """Convert one ``geometry.planar_step.request.a0`` region dict into a ``StepShape2D``."""
    if not isinstance(raw_region, Mapping):
        return None
    outer_ring = _request_ring_to_step_ring(raw_region.get("outer"))
    if outer_ring is None:
        return None
    raw_holes = raw_region.get("holes")
    hole_rings = (
        [
            hr
            for raw_hole in raw_holes  # type: ignore[union-attr]
            if (hr := _request_ring_to_step_ring(raw_hole)) is not None
        ]
        if _is_seq(raw_holes)
        else []
    )
    outer_circle = _detect_exact_circle(outer_ring)
    if outer_circle is not None:
        cx, cy, r_out = outer_circle
        if not hole_rings:
            return StepDisk(cx, cy, r_out)
        annulus = _concentric_annulus_from_circle(cx, cy, r_out, hole_rings)
        if annulus is not None:
            return annulus
        outer_ring = _disk_to_semicircle_ring(cx, cy, r_out, clockwise=False)
    return StepExtrusionProfile(outer_ring, tuple(_compact_hole_ring(hr) for hr in hole_rings))


def _parse_request_shapes(raw_items: object) -> list[StepShape2D]:
    if not _is_seq(raw_items):
        return []
    return [
        sh
        for raw in raw_items  # type: ignore[union-attr]
        if (sh := _request_region_to_step_shape(raw)) is not None
    ]


def _request_body_to_step_body(idx: int, raw_body: object) -> StepBody | None:
    if not isinstance(raw_body, Mapping):
        return None
    shapes = _parse_request_shapes(raw_body.get("regions"))
    if not shapes:
        return None
    if bool(raw_body.get("fuse_regions", False)):
        shapes = _fuse_touching_shapes(shapes)
    raw_cutouts = raw_body.get("cutouts")
    if raw_cutouts is None:
        raw_cutouts = raw_body.get("cut_regions")
    cutout_shapes = _parse_request_shapes(raw_cutouts)
    if cutout_shapes:
        shapes = _subtract_drills_from_shapes(shapes, cutout_shapes)
    if not shapes:
        return None
    z0 = _as_float(raw_body.get("z_mm"), 0.0)
    thickness = max(_as_float(raw_body.get("thickness_mm"), 0.035), 1e-4)
    return StepBody(
        name=str(raw_body.get("name") or raw_body.get("id") or f"body_{idx}"),
        color_rgb=_parse_hex_color(raw_body.get("color"), default=COLOR_COPPER),
        z0_mm=z0,
        z1_mm=z0 + thickness,
        shapes=tuple(shapes),
    )


def write_planar_step_micro(
    request: Mapping[str, object],
    output_path: str | Path,
    *,
    schema: StepSchema = "ap242",
    enable_instancing: bool = True,
    min_instance_count: int = 2,
) -> MicroStepStats:
    """Convert a ``geometry.planar_step.request.a0`` payload to a Micro-STEP file."""
    model_name = str(request.get("name") or "board")
    raw_bodies = request.get("bodies")
    step_bodies = (
        [
            body
            for idx, raw_body in enumerate(raw_bodies)  # type: ignore[arg-type]
            if (body := _request_body_to_step_body(idx, raw_body)) is not None
        ]
        if _is_seq(raw_bodies)
        else []
    )
    return write_micro_step(
        output_path,
        model_name=model_name,
        bodies=step_bodies,
        schema=schema,
        enable_instancing=enable_instancing,
        min_instance_count=min_instance_count,
    )


# ---------------------------------------------------------------------------
# High-level FabView -> Micro-STEP extraction
# ---------------------------------------------------------------------------


def _compute_origin_mm(view: FabView, mode: OriginMode) -> StepPoint2D:
    if mode == "absolute":
        return (0.0, 0.0)
    if mode == "board_origin":
        orig = view.board().origin
        return (orig.x_mm, orig.y_mm)
    prof = view.profile()
    if prof is not None and prof.outer.points:
        ring = _geom_ring_to_step_ring(prof.outer, UNSET, 0.0, 0.0)
        if ring is not None:
            x0, y0, _x1, _y1 = _ring_bbox(ring)
            return (x0, y0)
    orig = view.board().origin
    return (orig.x_mm, orig.y_mm)


def _profile_to_shapes(
    prof: FabProfile,
    ox_mm: float,
    oy_mm: float,
    outline_mode: OutlineMode,
    frame_width_mm: float,
) -> list[StepShape2D]:
    outer = _geom_ring_to_step_ring(prof.outer, UNSET, ox_mm, oy_mm)
    if outer is None:
        return []
    cutout_rings: list[StepRing] = []
    for cutout in prof.cutouts:
        cr = _geom_ring_to_step_ring(cutout.ring, UNSET, ox_mm, oy_mm)
        if cr is not None:
            cutout_rings.append(cr)

    if outline_mode == "solid":
        return [StepExtrusionProfile(outer, tuple(cutout_rings))]

    if outline_mode == "frame":
        shapes: list[StepShape2D] = []
        for ring in (outer, *cutout_rings):
            m = len(ring.points)
            for i in range(m):
                p0 = ring.points[i]
                p1 = ring.points[(i + 1) % m]
                seg = ring.segs[i]
                if seg is None:
                    sh = _line_stroke_shape(p0, p1, frame_width_mm, "round")
                else:
                    sh = _arc_stroke_shape(
                        p0, p1, seg.center, seg.clockwise, frame_width_mm, "round", False
                    )
                if sh is not None:
                    shapes.append(sh)
        return shapes

    return []


def _hole_overlay_shape(
    hole: FabHole,
    ox_mm: float,
    oy_mm: float,
    overlay_shape: Literal["ring", "solid"],
    ring_width_mm: float,
) -> StepShape2D | None:
    base = geom_area_to_step_shape(hole.shape, hole.placement, ox_mm, oy_mm)
    if base is None:
        return None
    if overlay_shape == "solid":
        return base
    if isinstance(base, StepDisk):
        r_in = base.radius
        r_out = base.radius + max(ring_width_mm, 0.02)
        return StepAnnulus(base.cx, base.cy, r_out, r_in)
    return base


def _is_test_point_land(
    land: FabLand,
    *,
    layer_side: str,
    tp_owner_ids: frozenset[str],
    tp_component_ids: frozenset[str],
) -> bool:
    del layer_side
    if not isinstance(land.source, UnsetType) and land.source in tp_owner_ids:
        return True
    if not isinstance(land.component, UnsetType) and land.component in tp_component_ids:
        return True
    return False


def _layer_spans_drill_pair(view: FabView, layer_key: str) -> set[int]:
    """Return drill pair IDs whose span includes ``layer_key``."""
    stack = view.stackup()
    copper_order: list[str] = []
    if stack is not None:
        for row in stack.rows:
            if row.kind == "copper" and not isinstance(row.layer_key, UnsetType):
                copper_order.append(row.layer_key)
    if layer_key not in copper_order:
        return {dp.id for dp in view.drill_pairs()}

    target_idx = copper_order.index(layer_key)
    matching: set[int] = set()
    for dp in view.drill_pairs():
        k0, k1 = dp.span_keys
        if k0 in copper_order and k1 in copper_order:
            i0, i1 = copper_order.index(k0), copper_order.index(k1)
            if min(i0, i1) <= target_idx <= max(i0, i1):
                matching.add(dp.id)
        else:
            matching.add(dp.id)
    return matching


def _extract_land_shapes(
    lands: Sequence[FabLand],
    ox_mm: float,
    oy_mm: float,
    *,
    include_vias: bool,
    tp_owner_ids: frozenset[str],
    tp_component_ids: frozenset[str],
    layer_side: str,
) -> tuple[list[StepShape2D], list[StepShape2D], list[StepShape2D]]:
    highlights: list[StepShape2D] = []
    pads: list[StepShape2D] = []
    vias: list[StepShape2D] = []
    for land in lands:
        if land.kind == "via_land" and not include_vias:
            continue
        sh = geom_area_to_step_shape(land.shape, land.placement, ox_mm, oy_mm)
        if sh is None:
            continue
        if _is_test_point_land(
            land,
            layer_side=layer_side,
            tp_owner_ids=tp_owner_ids,
            tp_component_ids=tp_component_ids,
        ):
            highlights.append(sh)
        elif land.kind == "via_land":
            vias.append(sh)
        else:
            pads.append(sh)
    return highlights, pads, vias


def _extract_layer_items_to_shapes(
    view: FabView,
    layer_key: str,
    ox_mm: float,
    oy_mm: float,
    *,
    include_lands: bool = True,
    include_strokes: bool = True,
    include_areas: bool = True,
    include_vias: bool = True,
    tp_owner_ids: frozenset[str] = frozenset(),
    tp_component_ids: frozenset[str] = frozenset(),
    layer_side: str = "bottom",
) -> tuple[
    list[StepShape2D],
    list[StepShape2D],
    list[StepShape2D],
    list[StepShape2D],
    list[StepShape2D],
]:
    """Return ``(highlight_pads, pads, vias, strokes, areas)`` for ``layer_key``."""
    items = view.layer(layer_key)
    highlights, pads, vias = (
        _extract_land_shapes(
            items.lands,
            ox_mm,
            oy_mm,
            include_vias=include_vias,
            tp_owner_ids=tp_owner_ids,
            tp_component_ids=tp_component_ids,
            layer_side=layer_side,
        )
        if include_lands and not isinstance(items.lands, UnsetType)
        else ([], [], [])
    )
    strokes: list[StepShape2D] = []
    if include_strokes and not isinstance(items.strokes, UnsetType):
        for stroke in items.strokes:
            strokes.extend(fab_stroke_to_step_shapes(stroke, ox_mm, oy_mm))
    areas = (
        [
            sh
            for area in items.areas
            if (sh := geom_area_to_step_shape(area.shape, area.placement, ox_mm, oy_mm))
            is not None
        ]
        if include_areas and not isinstance(items.areas, UnsetType)
        else []
    )
    return highlights, pads, vias, strokes, areas


def _resolve_board_and_copper_z(
    view: FabView, opts: FabMicroStepOptions, *, is_top: bool
) -> tuple[float, float, float]:
    stack = view.stackup()
    if opts.board_thickness_mm is not None:
        board_thick = opts.board_thickness_mm
    elif stack is not None and stack.thickness > 0:
        board_thick = stack.thickness * _NM_TO_MM
    else:
        board_thick = 1.6
    if opts.copper_z_mm is not None:
        cu_z0 = opts.copper_z_mm
    elif is_top:
        cu_z0 = board_thick if opts.outline_mode == "solid" else 0.0
    else:
        cu_z0 = -opts.copper_thickness_mm if opts.outline_mode == "solid" else 0.0
    return board_thick, cu_z0, cu_z0 + opts.copper_thickness_mm


def _build_board_outline_body(
    view: FabView,
    opts: FabMicroStepOptions,
    ox_mm: float,
    oy_mm: float,
    board_thick: float,
    cu_z0: float,
    cu_z1: float,
) -> StepBody | None:
    prof = view.profile()
    if prof is None or opts.outline_mode == "none":
        return None
    outline_shapes = _profile_to_shapes(
        prof, ox_mm, oy_mm, opts.outline_mode, opts.outline_frame_width_mm
    )
    if not outline_shapes:
        return None
    if opts.outline_mode == "solid":
        b_z0, b_z1 = 0.0, board_thick
        b_col = opts.board_color or COLOR_BOARD_SOLID
        if opts.drill_mode == "cut":
            all_holes = [
                sh
                for h in view.holes()
                if (sh := geom_area_to_step_shape(h.shape, h.placement, ox_mm, oy_mm)) is not None
            ]
            outline_shapes = _subtract_drills_from_shapes(outline_shapes, all_holes)
    else:
        b_z0, b_z1 = cu_z0, cu_z1
        b_col = opts.board_color or COLOR_BOARD_FRAME
    return StepBody(
        name="board_outline",
        color_rgb=b_col,
        z0_mm=b_z0,
        z1_mm=b_z1,
        shapes=tuple(outline_shapes),
    )


def _owner_is_test_point_on_side(owner: object, *, is_top: bool) -> bool:
    tp = getattr(owner, "test_point", UNSET)
    if isinstance(tp, UnsetType):
        return False
    return bool(tp.fabrication.top or tp.assembly.top) if is_top else bool(tp.fabrication.bottom or tp.assembly.bottom)


def _collect_highlight_ids(
    view: FabView, opts: FabMicroStepOptions, *, is_top: bool
) -> tuple[frozenset[str], frozenset[str]]:
    tp_owner_ids = (
        frozenset(o.id for o in view.owners() if _owner_is_test_point_on_side(o, is_top=is_top))
        if opts.highlight_test_points
        else frozenset()
    )
    tp_comp_ids = (
        frozenset(
            c.id
            for c in view.components()
            if any(fnmatch.fnmatchcase(c.designator.upper(), pat.upper()) for pat in opts.highlight_designators)
        )
        if opts.highlight_designators
        else frozenset()
    )
    return tp_owner_ids, tp_comp_ids


def _build_copper_bodies(
    opts: FabMicroStepOptions,
    *,
    is_top: bool,
    cu_z0: float,
    cu_z1: float,
    highlights: list[StepShape2D],
    pads: list[StepShape2D],
    vias: list[StepShape2D],
    strokes: list[StepShape2D],
    areas: list[StepShape2D],
) -> list[StepBody]:
    out: list[StepBody] = []
    layer_prefix = opts.layer_key.lower()
    positive_bias = is_top or opts.outline_mode != "solid"
    if opts.fuse:
        merged_copper = _fuse_touching_shapes(pads + vias + strokes + areas)
        if merged_copper:
            out.append(StepBody(f"{layer_prefix}_copper_fused", opts.copper_color, cu_z0, cu_z1, tuple(merged_copper)))
    else:
        for suffix, shapes, color, bias in (
            ("areas", areas, opts.copper_color, opts.area_thickness_bias_mm),
            ("traces", strokes, opts.copper_color, 0.0),
            ("vias", vias, opts.via_color, opts.via_thickness_bias_mm),
            ("pads", pads, opts.pad_color, opts.pad_thickness_bias_mm),
        ):
            if not shapes:
                continue
            z0, z1 = (cu_z0, cu_z1 + bias) if positive_bias else (cu_z0 - bias, cu_z1)
            out.append(StepBody(f"{layer_prefix}_{suffix}", color, z0, z1, tuple(shapes)))
    if highlights:
        hbias = opts.pad_thickness_bias_mm + 0.005
        hz0, hz1 = (cu_z0, cu_z1 + hbias) if positive_bias else (cu_z0 - hbias, cu_z1)
        out.append(StepBody("test_points", opts.highlight_color, hz0, hz1, tuple(highlights)))
    return out


def _build_drill_overlay_bodies(
    layer_holes: list[FabHole],
    opts: FabMicroStepOptions,
    ox_mm: float,
    oy_mm: float,
    board_thick: float,
    cu_z0: float,
    cu_z1: float,
) -> list[StepBody]:
    if opts.drill_mode != "overlay" or not layer_holes:
        return []
    plated_shapes: list[StepShape2D] = []
    npth_shapes: list[StepShape2D] = []
    for hole in layer_holes:
        sh = _hole_overlay_shape(
            hole, ox_mm, oy_mm, opts.drill_overlay_shape, opts.drill_overlay_ring_width_mm
        )
        if sh is None:
            continue
        (plated_shapes if hole.plated else npth_shapes).append(sh)
    if opts.outline_mode == "solid":
        dz0, dz1 = min(cu_z0, 0.0) - 0.02, max(cu_z1, board_thick) + 0.02
    else:
        extra = max(0.01, 0.5 * (opts.drill_overlay_thickness_mm - opts.copper_thickness_mm))
        dz0, dz1 = cu_z0 - extra, cu_z1 + extra
    out: list[StepBody] = []
    if plated_shapes:
        out.append(StepBody("plated_drills", COLOR_DRILL_PLATED, dz0, dz1, tuple(plated_shapes)))
    if npth_shapes:
        out.append(StepBody("non_plated_drills", COLOR_DRILL_NPTH, dz0, dz1, tuple(npth_shapes)))
    return out


def _build_virtual_layer_bodies(
    view: FabView,
    opts: FabMicroStepOptions,
    ox_mm: float,
    oy_mm: float,
    board_thick: float,
    cu_z1: float,
) -> list[StepBody]:
    base_virt_z = (
        max(board_thick, cu_z1) + opts.virtual_layer_z_offset_mm
        if opts.outline_mode == "solid"
        else cu_z1 + opts.virtual_layer_z_offset_mm
    )
    out: list[StepBody] = []
    for vidx, vkey in enumerate(opts.virtual_layers):
        _vh, vpads, vvias, vstrokes, vareas = _extract_layer_items_to_shapes(view, vkey, ox_mm, oy_mm)
        vshapes = vpads + vvias + vstrokes + vareas
        if not vshapes:
            continue
        vz0 = base_virt_z + vidx * (opts.virtual_layer_thickness_mm + 0.02)
        out.append(
            StepBody(
                name=f"virtual_{vkey.lower()}",
                color_rgb=VIRTUAL_LAYER_COLORS.get(vkey.upper(), COLOR_VIRTUAL_DEFAULT),
                z0_mm=vz0,
                z1_mm=vz0 + opts.virtual_layer_thickness_mm,
                shapes=tuple(vshapes),
            )
        )
    return out


def _compute_bodies_bounds(
    bodies: list[StepBody],
) -> tuple[float, float, float, float, float, float]:
    all_bboxes = [
        (x0, y0, body.z0_mm, x1, y1, body.z1_mm)
        for body in bodies
        for sh in body.shapes
        for x0, y0, x1, y1 in (_shape_bbox(sh),)
    ]
    if not all_bboxes:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return (
        min(b[0] for b in all_bboxes),
        min(b[1] for b in all_bboxes),
        min(b[2] for b in all_bboxes),
        max(b[3] for b in all_bboxes),
        max(b[4] for b in all_bboxes),
        max(b[5] for b in all_bboxes),
    )


def fab_view_to_micro_step(
    view: FabView,
    *,
    model_name: str | None = None,
    options: FabMicroStepOptions | None = None,
) -> FabMicroStepResult:
    """Convert a ``FabView`` into a complete Micro-STEP AP242/AP214 document."""
    opts = options or FabMicroStepOptions()
    name = model_name or f"{view.board().name}_{opts.layer_key.lower()}"
    ox_mm, oy_mm = _compute_origin_mm(view, opts.origin_mode)
    is_top = opts.layer_key.upper() == "TOP"
    board_thick, cu_z0, cu_z1 = _resolve_board_and_copper_z(view, opts, is_top=is_top)

    bodies: list[StepBody] = []
    outline_body = _build_board_outline_body(view, opts, ox_mm, oy_mm, board_thick, cu_z0, cu_z1)
    if outline_body is not None:
        bodies.append(outline_body)

    tp_owner_ids, tp_comp_ids = _collect_highlight_ids(view, opts, is_top=is_top)
    highlights, pads, vias, strokes, areas = _extract_layer_items_to_shapes(
        view,
        opts.layer_key,
        ox_mm,
        oy_mm,
        include_lands=opts.include_lands,
        include_strokes=opts.include_strokes,
        include_areas=opts.include_areas,
        include_vias=opts.include_vias,
        tp_owner_ids=tp_owner_ids,
        tp_component_ids=tp_comp_ids,
        layer_side="top" if is_top else "bottom",
    )

    span_pairs = _layer_spans_drill_pair(view, opts.layer_key)
    layer_holes = [h for h in view.holes() if h.drill_pair in span_pairs]
    if opts.drill_mode == "cut" and layer_holes:
        hole_cutters = [
            sh
            for h in layer_holes
            if (sh := geom_area_to_step_shape(h.shape, h.placement, ox_mm, oy_mm)) is not None
        ]
        highlights = _subtract_drills_from_shapes(highlights, hole_cutters)
        pads = _subtract_drills_from_shapes(pads, hole_cutters)
        vias = _subtract_drills_from_shapes(vias, hole_cutters)
        strokes = _subtract_drills_from_shapes(strokes, hole_cutters)
        areas = _subtract_drills_from_shapes(areas, hole_cutters)

    bodies.extend(
        _build_copper_bodies(
            opts,
            is_top=is_top,
            cu_z0=cu_z0,
            cu_z1=cu_z1,
            highlights=highlights,
            pads=pads,
            vias=vias,
            strokes=strokes,
            areas=areas,
        )
    )
    bodies.extend(
        _build_drill_overlay_bodies(layer_holes, opts, ox_mm, oy_mm, board_thick, cu_z0, cu_z1)
    )
    bodies.extend(_build_virtual_layer_bodies(view, opts, ox_mm, oy_mm, board_thick, cu_z1))

    step_text, stats = build_micro_step(
        model_name=name,
        bodies=bodies,
        schema=opts.schema,
        enable_instancing=opts.enable_instancing,
        min_instance_count=opts.min_instance_count,
    )
    return FabMicroStepResult(
        step_text=step_text,
        stats=stats,
        expected_bounds_mm=_compute_bodies_bounds(bodies),
        origin_offset_mm=(ox_mm, oy_mm),
        body_names=tuple(b.name for b in bodies),
    )


def pcbdoc_to_micro_step(
    pcbdoc_path: str | Path,
    output_path: str | Path,
    *,
    options: FabMicroStepOptions | None = None,
    parameters: dict[str, str] | None = None,
) -> FabMicroStepResult:
    """Load a ``.PcbDoc`` via ``FabView`` and write a Micro-STEP file."""
    doc = AltiumPcbDoc.from_file(Path(pcbdoc_path))
    fab = doc.fab(parameters=parameters) if parameters else doc.fab()
    view = fab.view(edge_cutouts="fold")
    result = fab_view_to_micro_step(view, options=options)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(result.step_text, encoding="utf-8", newline="\n")
    return result


__all__ = [
    "DrillMode",
    "FabMicroStepOptions",
    "FabMicroStepResult",
    "OriginMode",
    "OutlineMode",
    "RgbColor",
    "fab_stroke_to_step_shapes",
    "fab_view_to_micro_step",
    "geom_area_to_step_shape",
    "pcbdoc_to_micro_step",
    "write_planar_step_micro",
]
