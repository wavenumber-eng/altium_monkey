"""Pure-Python Micro-STEP AP242/AP214 2.5D B-Rep & Instanced Assembly writer.

Zero external runtime dependencies (Python standard library only).
Emits exact watertight 2-manifold ISO 10303-21 STEP files using only two
analytic surfaces (PLANE, CYLINDRICAL_SURFACE) and two analytic curves
(LINE, CIRCLE), with optional canonical shape deduplication and assembly
instancing via NEXT_ASSEMBLY_USAGE_OCCURRENCE + ITEM_DEFINED_TRANSFORMATION.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
import math
from pathlib import Path
from typing import Literal, TypeAlias

StepPoint2D: TypeAlias = tuple[float, float]
StepSchema: TypeAlias = Literal["ap242", "ap214"]

_EPS_DIST = 2e-5
_EPS_ANGLE = 1e-6
_QUANT_DECIMALS = 5


@dataclass(frozen=True, slots=True)
class StepArcSegment:
    """Circular arc segment from vertex ``i`` to vertex ``i + 1`` in a ring."""

    center: StepPoint2D
    clockwise: bool
    major_arc: bool = False


@dataclass(frozen=True, slots=True)
class StepRing:
    """Closed 2D loop of vertices and outgoing line/arc segments."""

    points: tuple[StepPoint2D, ...]
    segs: tuple[StepArcSegment | None, ...]

    def __post_init__(self) -> None:
        if len(self.points) != len(self.segs):
            raise ValueError(
                f"StepRing points ({len(self.points)}) and segs ({len(self.segs)}) "
                "must have equal length"
            )
        if len(self.points) < 2:
            raise ValueError("StepRing requires at least 2 vertices")


@dataclass(frozen=True, slots=True)
class StepDisk:
    """Analytic circular disk centered at ``(cx, cy)``."""

    cx: float
    cy: float
    radius: float


@dataclass(frozen=True, slots=True)
class StepAnnulus:
    """Analytic circular ring centered at ``(cx, cy)``."""

    cx: float
    cy: float
    outer_radius: float
    inner_radius: float


@dataclass(frozen=True, slots=True)
class StepExtrusionProfile:
    """Analytic 2D planar region with one outer ring and optional inner holes."""

    outer: StepRing
    holes: tuple[StepRing, ...] = ()


StepShape2D: TypeAlias = StepDisk | StepAnnulus | StepExtrusionProfile


@dataclass(frozen=True, slots=True)
class StepTransform2D:
    """Rigid 2D-in-3D placement transform (translation in mm, Z rotation in deg)."""

    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    rotation_deg: float = 0.0


@dataclass(frozen=True, slots=True)
class StepPrototype:
    """Reusable canonical B-Rep prototype for assembly instancing."""

    name: str
    color_rgb: tuple[float, float, float]
    z0_mm: float
    z1_mm: float
    shapes: tuple[StepShape2D, ...]


@dataclass(frozen=True, slots=True)
class StepInstance:
    """One placed occurrence of a ``StepPrototype``."""

    prototype: StepPrototype
    transform: StepTransform2D = StepTransform2D()
    name: str = ""


@dataclass(frozen=True, slots=True)
class StepBody:
    """Named extruded body or hierarchical sub-assembly."""

    name: str
    color_rgb: tuple[float, float, float]
    z0_mm: float
    z1_mm: float
    shapes: tuple[StepShape2D, ...] = ()
    instances: tuple[StepInstance, ...] = ()
    children: tuple[StepBody, ...] = ()


@dataclass(frozen=True, slots=True)
class MicroStepStats:
    """Summary metrics returned alongside emitted STEP text."""

    schema: StepSchema
    entity_count: int
    solid_count: int
    prototype_count: int
    instance_count: int
    unique_solid_count: int
    byte_length: int


# ---------------------------------------------------------------------------
# Numeric & string formatting helpers
# ---------------------------------------------------------------------------


def _fmt_num(value: float) -> str:
    """Format a STEP REAL compactly and deterministically."""
    if abs(value) < 5e-10:
        return "0."
    text = f"{value:.6f}".rstrip("0")
    if text in {"-0.", "-0", ""}:
        return "0."
    if "." not in text:
        return f"{text}."
    return text


def _fmt_color(value: float) -> str:
    clamped = max(0.0, min(1.0, float(value)))
    if abs(clamped) < 1e-7:
        return "0."
    text = f"{clamped:.6f}".rstrip("0")
    if "." not in text:
        return f"{text}."
    return text


def _step_str(value: str) -> str:
    """Escape a STEP string literal (ASCII-safe, doubled apostrophes)."""
    cleaned = "".join(
        ch if 32 <= ord(ch) <= 126 else "_" for ch in value
    ).replace("'", "''")
    return f"'{cleaned}'"


def _dist2d(a: StepPoint2D, b: StepPoint2D) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _arc_sweep_rad(
    p0: StepPoint2D,
    p1: StepPoint2D,
    center: StepPoint2D,
    clockwise: bool,
    major_arc: bool = False,
) -> tuple[float, float, float]:
    """Return ``(start_angle_rad, signed_sweep_rad, radius)`` for an arc."""
    del major_arc
    cx, cy = center
    dx0, dy0 = p0[0] - cx, p0[1] - cy
    dx1, dy1 = p1[0] - cx, p1[1] - cy
    r0 = math.hypot(dx0, dy0)
    r1 = math.hypot(dx1, dy1)
    radius = 0.5 * (r0 + r1)
    a0 = math.atan2(dy0, dx0)
    a1 = math.atan2(dy1, dx1)
    if clockwise:
        delta = (a0 - a1) % (2.0 * math.pi)
        if delta < _EPS_ANGLE:
            delta = 2.0 * math.pi
        return a0, -delta, radius
    delta = (a1 - a0) % (2.0 * math.pi)
    if delta < _EPS_ANGLE:
        delta = 2.0 * math.pi
    return a0, delta, radius


def _ring_signed_area(ring: StepRing) -> float:
    """Exact signed area of a closed line+arc ring (+ for CCW, - for CW)."""
    pts = ring.points
    segs = ring.segs
    n = len(pts)
    area2 = 0.0
    for i in range(n):
        p0 = pts[i]
        p1 = pts[(i + 1) % n]
        area2 += p0[0] * p1[1] - p1[0] * p0[1]
        seg = segs[i]
        if seg is not None:
            _a0, sweep, radius = _arc_sweep_rad(
                p0, p1, seg.center, seg.clockwise, seg.major_arc
            )
            # Signed area between arc and its chord: 0.5 * r^2 * (sweep - sin(sweep))
            area2 += radius * radius * (sweep - math.sin(sweep))
    return 0.5 * area2


def _reverse_ring(ring: StepRing) -> StepRing:
    """Reverse traversal order of a ring (CCW <-> CW)."""
    n = len(ring.points)
    rev_pts: list[StepPoint2D] = []
    rev_segs: list[StepArcSegment | None] = []
    for i in range(n - 1, -1, -1):
        rev_pts.append(ring.points[(i + 1) % n])
        seg = ring.segs[i]
        if seg is None:
            rev_segs.append(None)
        else:
            rev_segs.append(
                StepArcSegment(
                    center=seg.center,
                    clockwise=not seg.clockwise,
                    major_arc=seg.major_arc,
                )
            )
    return StepRing(tuple(rev_pts), tuple(rev_segs))


def _sanitize_and_orient_ring(ring: StepRing, *, want_ccw: bool) -> StepRing | None:
    """Clean degenerate edges, split arcs > 180 deg, and enforce winding."""
    n = len(ring.points)
    clean_pts: list[StepPoint2D] = []
    clean_segs: list[StepArcSegment | None] = []

    for i in range(n):
        p0 = ring.points[i]
        p1 = ring.points[(i + 1) % n]
        seg = ring.segs[i]
        if seg is None:
            if _dist2d(p0, p1) < _EPS_DIST:
                continue
            clean_pts.append(p0)
            clean_segs.append(None)
        else:
            a0, sweep, radius = _arc_sweep_rad(
                p0, p1, seg.center, seg.clockwise, seg.major_arc
            )
            if radius < _EPS_DIST:
                if _dist2d(p0, p1) >= _EPS_DIST:
                    clean_pts.append(p0)
                    clean_segs.append(None)
                continue
            arc_len = abs(sweep) * radius
            if arc_len < _EPS_DIST:
                continue
            # Ensure center is equidistant from p0 and p1 for exact STEP CIRCLE fit.
            r0 = _dist2d(p0, seg.center)
            r1 = _dist2d(p1, seg.center)
            center = seg.center
            if abs(r0 - r1) > 1e-5 and _dist2d(p0, p1) > _EPS_DIST:
                repaired = _recompute_equidistant_center(p0, p1, center, radius)
                if repaired is not None:
                    center = repaired
                    a0, sweep, radius = _arc_sweep_rad(
                        p0, p1, center, seg.clockwise, seg.major_arc
                    )
            # Split any arc > 180 deg (or full 360 deg) so every STEP arc <= 180 deg.
            if abs(sweep) > math.pi + 1e-5:
                parts = 2 if abs(sweep) <= 2.0 * math.pi + 1e-5 else 3
                cx, cy = center
                for k in range(parts):
                    if k == 0:
                        sp = p0
                    else:
                        ang = a0 + sweep * (k / parts)
                        sp = (cx + radius * math.cos(ang), cy + radius * math.sin(ang))
                    clean_pts.append(sp)
                    clean_segs.append(
                        StepArcSegment(center=center, clockwise=seg.clockwise)
                    )
            else:
                clean_pts.append(p0)
                clean_segs.append(
                    StepArcSegment(center=center, clockwise=seg.clockwise)
                )

    # Second pass: drop any residual zero-length straight segment created by filtering.
    changed = True
    while changed and len(clean_pts) >= 2:
        changed = False
        m = len(clean_pts)
        for i in range(m):
            if clean_segs[i] is None and _dist2d(clean_pts[i], clean_pts[(i + 1) % m]) < _EPS_DIST:
                clean_pts.pop(i)
                clean_segs.pop(i)
                changed = True
                break

    if len(clean_pts) < 2:
        return None
    if len(clean_pts) == 2 and clean_segs[0] is None and clean_segs[1] is None:
        return None

    result = StepRing(tuple(clean_pts), tuple(clean_segs))
    area = _ring_signed_area(result)
    if abs(area) < 1e-10:
        return None
    if want_ccw and area < 0.0:
        result = _reverse_ring(result)
    elif not want_ccw and area > 0.0:
        result = _reverse_ring(result)
    return result


def _recompute_equidistant_center(
    p0: StepPoint2D,
    p1: StepPoint2D,
    approx_center: StepPoint2D,
    radius: float,
) -> StepPoint2D | None:
    """Project approximate center onto the perpendicular bisector of p0-p1."""
    mx = 0.5 * (p0[0] + p1[0])
    my = 0.5 * (p0[1] + p1[1])
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    chord = math.hypot(dx, dy)
    if chord < _EPS_DIST:
        return approx_center
    nx = -dy / chord
    ny = dx / chord
    half_chord = 0.5 * chord
    proj = (approx_center[0] - mx) * nx + (approx_center[1] - my) * ny
    if radius > half_chord:
        h = math.sqrt(max(0.0, radius * radius - half_chord * half_chord))
        sign = 1.0 if proj >= 0.0 else -1.0
        return (mx + sign * h * nx, my + sign * h * ny)
    return (mx + proj * nx, my + proj * ny)


def _disk_to_ring(cx: float, cy: float, radius: float, *, want_ccw: bool) -> StepRing:
    """Represent a full circle as two exact 180-degree semicircular arcs."""
    p0 = (cx + radius, cy)
    p1 = (cx - radius, cy)
    seg = StepArcSegment(center=(cx, cy), clockwise=not want_ccw)
    return StepRing((p0, p1), (seg, seg))


def _shape_to_rings(
    shape: StepShape2D,
) -> tuple[StepRing, tuple[StepRing, ...]] | None:
    """Convert any ``StepShape2D`` into oriented ``(outer_ccw, holes_cw)``."""
    if isinstance(shape, StepDisk):
        if shape.radius <= _EPS_DIST:
            return None
        return _disk_to_ring(shape.cx, shape.cy, shape.radius, want_ccw=True), ()
    if isinstance(shape, StepAnnulus):
        if shape.outer_radius <= _EPS_DIST:
            return None
        outer = _disk_to_ring(shape.cx, shape.cy, shape.outer_radius, want_ccw=True)
        if (
            shape.inner_radius <= _EPS_DIST
            or shape.inner_radius >= shape.outer_radius - _EPS_DIST
        ):
            return outer, ()
        inner = _disk_to_ring(shape.cx, shape.cy, shape.inner_radius, want_ccw=False)
        return outer, (inner,)
    outer_ring = _sanitize_and_orient_ring(shape.outer, want_ccw=True)
    if outer_ring is None:
        return None
    holes: list[StepRing] = []
    for hole in shape.holes:
        oriented = _sanitize_and_orient_ring(hole, want_ccw=False)
        if oriented is not None:
            holes.append(oriented)
    return outer_ring, tuple(holes)


# ---------------------------------------------------------------------------
# Canonicalization for automatic shape instancing
# ---------------------------------------------------------------------------


def _q(value: float, decimals: int = _QUANT_DECIMALS) -> int:
    return round(value * (10**decimals))


def _rotate_pt(pt: StepPoint2D, cos_a: float, sin_a: float) -> StepPoint2D:
    return (pt[0] * cos_a - pt[1] * sin_a, pt[0] * sin_a + pt[1] * cos_a)


def _canonicalize_shape(
    shape: StepShape2D,
) -> tuple[tuple[object, ...], StepShape2D, StepTransform2D] | None:
    """Normalize a shape to a centered, rotation-canonical prototype + transform.

    Returns ``(dedup_key, canonical_shape, placement_transform)`` or ``None`` if
    the shape is too complex or degenerate for canonical instancing.
    """
    if isinstance(shape, StepDisk):
        if shape.radius <= _EPS_DIST:
            return None
        rq = _q(shape.radius)
        r = rq / (10**_QUANT_DECIMALS)
        return (
            ("disk", rq),
            StepDisk(0.0, 0.0, r),
            StepTransform2D(x=shape.cx, y=shape.cy),
        )

    if isinstance(shape, StepAnnulus):
        if shape.outer_radius <= _EPS_DIST:
            return None
        if (
            shape.inner_radius <= _EPS_DIST
            or shape.inner_radius >= shape.outer_radius - _EPS_DIST
        ):
            return _canonicalize_shape(StepDisk(shape.cx, shape.cy, shape.outer_radius))
        roq = _q(shape.outer_radius)
        riq = _q(shape.inner_radius)
        ro = roq / (10**_QUANT_DECIMALS)
        ri = riq / (10**_QUANT_DECIMALS)
        return (
            ("annulus", roq, riq),
            StepAnnulus(0.0, 0.0, ro, ri),
            StepTransform2D(x=shape.cx, y=shape.cy),
        )

    # Only canonicalize compact profiles (pads, capsules, rounded rects, octagons,
    # small slots/symbols). Large copper pours (> 32 vertices) stay unique.
    if len(shape.outer.points) > 32 or len(shape.holes) > 4:
        return None
    if any(len(h.points) > 16 for h in shape.holes):
        return None

    oriented = _shape_to_rings(shape)
    if oriented is None:
        return None
    outer, holes = oriented

    # Compute AABB center (robust for symmetric pads/capsules/rects/arcs)
    xs = [p[0] for p in outer.points]
    ys = [p[1] for p in outer.points]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))

    # Determine canonical orientation from the longest straight edge (or chord 0->1)
    best_len = -1.0
    best_idx = 0
    best_angle = 0.0
    n = len(outer.points)
    for i in range(n):
        p0 = outer.points[i]
        p1 = outer.points[(i + 1) % n]
        seg = outer.segs[i]
        length = _dist2d(p0, p1)
        score = length + (1000.0 if seg is None else 0.0)
        if score > best_len + 1e-6:
            best_len = score
            best_idx = i
            best_angle = math.atan2(p1[1] - p0[1], p1[0] - p0[0])

    # Rotate by -best_angle around (cx, cy) so reference edge lies along +X
    rot_deg = math.degrees(best_angle) % 360.0
    if abs(rot_deg - 360.0) < 1e-6 or abs(rot_deg) < 1e-6:
        rot_deg = 0.0
    rad = math.radians(-rot_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)

    def _xform_ring(
        ring: StepRing, start_idx: int
    ) -> tuple[StepRing, tuple[tuple[int, ...], ...]]:
        m = len(ring.points)
        pts_local: list[StepPoint2D] = []
        segs_local: list[StepArcSegment | None] = []
        key_items: list[tuple[int, ...]] = []
        for k in range(m):
            idx = (start_idx + k) % m
            px, py = ring.points[idx]
            lx, ly = _rotate_pt((px - cx, py - cy), cos_a, sin_a)
            pts_local.append((lx, ly))
            seg = ring.segs[idx]
            if seg is None:
                segs_local.append(None)
                key_items.append((0, _q(lx), _q(ly)))
            else:
                acx, acy = _rotate_pt(
                    (seg.center[0] - cx, seg.center[1] - cy), cos_a, sin_a
                )
                segs_local.append(StepArcSegment((acx, acy), seg.clockwise))
                key_items.append(
                    (1, _q(lx), _q(ly), _q(acx), _q(acy), int(seg.clockwise))
                )
        return StepRing(tuple(pts_local), tuple(segs_local)), tuple(key_items)

    canon_outer, outer_key = _xform_ring(outer, best_idx)
    canon_holes: list[StepRing] = []
    hole_keys: list[tuple[tuple[int, ...], ...]] = []
    for hole in holes:
        ch, hk = _xform_ring(hole, 0)
        canon_holes.append(ch)
        hole_keys.append(hk)
    hole_keys.sort()

    dedup_key: tuple[object, ...] = ("profile", outer_key, tuple(hole_keys))
    return (
        dedup_key,
        StepExtrusionProfile(canon_outer, tuple(canon_holes)),
        StepTransform2D(x=cx, y=cy, rotation_deg=rot_deg),
    )


# ---------------------------------------------------------------------------
# Streaming STEP Entity Writer
# ---------------------------------------------------------------------------


class _StepBuilder:
    """Low-overhead streaming ISO 10303-21 entity emitter with caching."""

    def __init__(self, schema: StepSchema) -> None:
        self.schema: StepSchema = schema
        self._lines: list[str] = []
        self._next_id: int = 1
        self._products: list[int] = []

        self._dir_cache: dict[tuple[str, str, str], int] = {}
        self._pt_cache: dict[tuple[str, str, str], int] = {}
        self._style_cache: dict[tuple[int, int, int], int] = {}

        self.app_ctx_id: int = 0
        self.prod_ctx_id: int = 0
        self.pdc_id: int = 0
        self.geom_ctx_id: int = 0
        self.origin_pt_id: int = 0
        self.dir_z_pos_id: int = 0
        self.dir_z_neg_id: int = 0
        self.dir_x_pos_id: int = 0
        self.origin_ax_id: int = 0
        self._init_boilerplate()

    @property
    def entity_count(self) -> int:
        return self._next_id - 1

    def emit(self, body: str) -> int:
        eid = self._next_id
        self._next_id += 1
        self._lines.append(f"#{eid}={body};")
        return eid

    def _init_boilerplate(self) -> None:
        if self.schema == "ap242":
            self.app_ctx_id = self.emit(
                "APPLICATION_CONTEXT('managed model based 3d engineering')"
            )
            self.emit(
                "APPLICATION_PROTOCOL_DEFINITION('international standard',"
                f"'ap242_managed_model_based_3d_engineering',2011,#{self.app_ctx_id})"
            )
        else:
            self.app_ctx_id = self.emit(
                "APPLICATION_CONTEXT('core data for automotive mechanical design processes')"
            )
            self.emit(
                "APPLICATION_PROTOCOL_DEFINITION('international standard',"
                f"'automotive_design',2000,#{self.app_ctx_id})"
            )

        self.prod_ctx_id = self.emit(
            f"PRODUCT_CONTEXT('',#{self.app_ctx_id},'mechanical')"
        )
        self.pdc_id = self.emit(
            f"PRODUCT_DEFINITION_CONTEXT('part definition',#{self.app_ctx_id},'design')"
        )

        len_u = self.emit("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
        ang_u = self.emit("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
        sang_u = self.emit("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
        unc = self.emit(
            f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-05),#{len_u},"
            "'distance_accuracy_value','confusion accuracy')"
        )
        self.geom_ctx_id = self.emit(
            "(GEOMETRIC_REPRESENTATION_CONTEXT(3)"
            f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{unc}))"
            f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{len_u},#{ang_u},#{sang_u}))"
            "REPRESENTATION_CONTEXT('Context #1','3D Context with UNIT and UNCERTAINTY'))"
        )

        self.origin_pt_id = self.point(0.0, 0.0, 0.0)
        self.dir_z_pos_id = self.direction(0.0, 0.0, 1.0)
        self.dir_z_neg_id = self.direction(0.0, 0.0, -1.0)
        self.dir_x_pos_id = self.direction(1.0, 0.0, 0.0)
        self.origin_ax_id = self.emit(
            f"AXIS2_PLACEMENT_3D('',#{self.origin_pt_id},"
            f"#{self.dir_z_pos_id},#{self.dir_x_pos_id})"
        )

    def point(self, x: float, y: float, z: float) -> int:
        key = (_fmt_num(x), _fmt_num(y), _fmt_num(z))
        found = self._pt_cache.get(key)
        if found is not None:
            return found
        eid = self.emit(f"CARTESIAN_POINT('',({key[0]},{key[1]},{key[2]}))")
        self._pt_cache[key] = eid
        return eid

    def direction(self, dx: float, dy: float, dz: float) -> int:
        key = (_fmt_num(dx), _fmt_num(dy), _fmt_num(dz))
        found = self._dir_cache.get(key)
        if found is not None:
            return found
        eid = self.emit(f"DIRECTION('',({key[0]},{key[1]},{key[2]}))")
        self._dir_cache[key] = eid
        return eid

    def axis2(
        self,
        origin_id: int,
        axis_dir_id: int,
        ref_dir_id: int,
    ) -> int:
        return self.emit(
            f"AXIS2_PLACEMENT_3D('',#{origin_id},#{axis_dir_id},#{ref_dir_id})"
        )

    def style_assignment(self, rgb: tuple[float, float, float]) -> int:
        key = (
            round(max(0.0, min(1.0, rgb[0])) * 10000),
            round(max(0.0, min(1.0, rgb[1])) * 10000),
            round(max(0.0, min(1.0, rgb[2])) * 10000),
        )
        found = self._style_cache.get(key)
        if found is not None:
            return found
        col = self.emit(
            f"COLOUR_RGB('',{_fmt_color(rgb[0])},{_fmt_color(rgb[1])},{_fmt_color(rgb[2])})"
        )
        fasc = self.emit(f"FILL_AREA_STYLE_COLOUR('',#{col})")
        fas = self.emit(f"FILL_AREA_STYLE('',(#{fasc}))")
        ssfa = self.emit(f"SURFACE_STYLE_FILL_AREA(#{fas})")
        sss = self.emit(f"SURFACE_SIDE_STYLE('',(#{ssfa}))")
        ssu = self.emit(f"SURFACE_STYLE_USAGE(.BOTH.,#{sss})")
        psa = self.emit(f"PRESENTATION_STYLE_ASSIGNMENT((#{ssu}))")
        self._style_cache[key] = psa
        return psa

    def create_product(self, name: str) -> tuple[int, int]:
        """Create PRODUCT -> FORMATION -> DEFINITION -> DEFINITION_SHAPE.

        Returns ``(product_definition_id, product_definition_shape_id)``.
        """
        sname = _step_str(name)
        prod = self.emit(f"PRODUCT({sname},{sname},'',(#{self.prod_ctx_id}))")
        self._products.append(prod)
        pdf = self.emit(f"PRODUCT_DEFINITION_FORMATION('','',#{prod})")
        pd = self.emit(f"PRODUCT_DEFINITION('design','',#{pdf},#{self.pdc_id})")
        pds = self.emit(f"PRODUCT_DEFINITION_SHAPE('','',#{pd})")
        return pd, pds

    def create_assembly_node(self, name: str) -> tuple[int, int]:
        """Create an assembly PRODUCT_DEFINITION with a SHAPE_REPRESENTATION.

        Returns ``(product_definition_id, shape_representation_id)``.
        """
        pd, pds = self.create_product(name)
        sr = self.emit(
            f"SHAPE_REPRESENTATION({_step_str(name)},(#{self.origin_ax_id}),#{self.geom_ctx_id})"
        )
        self.emit(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{sr})")
        return pd, sr

    def add_assembly_occurrence(
        self,
        *,
        parent_pd: int,
        parent_sr: int,
        child_pd: int,
        child_sr: int,
        transform: StepTransform2D,
        occ_id: str,
        occ_name: str,
    ) -> None:
        """Link a child part/sub-assembly into a parent assembly with placement."""
        if (
            abs(transform.x) < 1e-9
            and abs(transform.y) < 1e-9
            and abs(transform.z) < 1e-9
            and abs(transform.rotation_deg % 360.0) < 1e-7
        ):
            target_ax = self.origin_ax_id
        else:
            rad = math.radians(transform.rotation_deg)
            ref_dir = self.direction(math.cos(rad), math.sin(rad), 0.0)
            pt = self.point(transform.x, transform.y, transform.z)
            target_ax = self.axis2(pt, self.dir_z_pos_id, ref_dir)

        xform = self.emit(
            f"ITEM_DEFINED_TRANSFORMATION('',$,#{self.origin_ax_id},#{target_ax})"
        )
        rr = self.emit(
            f"(REPRESENTATION_RELATIONSHIP('','',#{child_sr},#{parent_sr})"
            f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#{xform})"
            "SHAPE_REPRESENTATION_RELATIONSHIP())"
        )
        nauo = self.emit(
            f"NEXT_ASSEMBLY_USAGE_OCCURRENCE({_step_str(occ_id)},"
            f"{_step_str(occ_name)},'',#{parent_pd},#{child_pd},$)"
        )
        pds_nauo = self.emit(f"PRODUCT_DEFINITION_SHAPE('','',#{nauo})")
        self.emit(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{rr},#{pds_nauo})")

    def emit_extruded_solid(
        self,
        name: str,
        outer: StepRing,
        holes: tuple[StepRing, ...],
        z0: float,
        z1: float,
    ) -> int:
        """Emit one watertight MANIFOLD_SOLID_BREP extruded from ``z0`` to ``z1``."""
        if z1 <= z0 + 1e-9:
            raise ValueError(f"Extrusion requires z1 > z0 (got z0={z0}, z1={z1})")

        all_rings = (outer, *holes)
        side_faces: list[int] = []
        top_loops: list[int] = []
        bot_loops: list[int] = []

        for ring in all_rings:
            pts = ring.points
            segs = ring.segs
            n = len(pts)

            vb: list[int] = []
            vt: list[int] = []
            for x, y in pts:
                pb = self.point(x, y, z0)
                pt = self.point(x, y, z1)
                vb.append(self.emit(f"VERTEX_POINT('',#{pb})"))
                vt.append(self.emit(f"VERTEX_POINT('',#{pt})"))

            ev: list[int] = []
            for i in range(n):
                x, y = pts[i]
                pb = self.point(x, y, z0)
                vec = self.emit(f"VECTOR('',#{self.dir_z_pos_id},1.)")
                line = self.emit(f"LINE('',#{pb},#{vec})")
                ev.append(self.emit(f"EDGE_CURVE('',#{vb[i]},#{vt[i]},#{line},.T.)"))

            eb: list[int] = []
            et: list[int] = []
            for i in range(n):
                j = (i + 1) % n
                p0 = pts[i]
                p1 = pts[j]
                seg = segs[i]

                if seg is None:
                    dx = p1[0] - p0[0]
                    dy = p1[1] - p0[1]
                    length = math.hypot(dx, dy)
                    tx, ty = (dx / length, dy / length) if length > 1e-12 else (1.0, 0.0)
                    tdir = self.direction(tx, ty, 0.0)
                    vec = self.emit(f"VECTOR('',#{tdir},1.)")

                    pb0 = self.point(p0[0], p0[1], z0)
                    pt0 = self.point(p0[0], p0[1], z1)
                    line_b = self.emit(f"LINE('',#{pb0},#{vec})")
                    line_t = self.emit(f"LINE('',#{pt0},#{vec})")
                    ec_b = self.emit(
                        f"EDGE_CURVE('',#{vb[i]},#{vb[j]},#{line_b},.T.)"
                    )
                    ec_t = self.emit(
                        f"EDGE_CURVE('',#{vt[i]},#{vt[j]},#{line_t},.T.)"
                    )
                    eb.append(ec_b)
                    et.append(ec_t)

                    # Side planar face with outward normal = (ty, -tx, 0)
                    ndir = self.direction(ty, -tx, 0.0)
                    pax = self.axis2(pb0, ndir, tdir)
                    surf = self.emit(f"PLANE('',#{pax})")
                    face_same_sense = ".T."
                else:
                    cx, cy = seg.center
                    r0 = _dist2d(p0, seg.center)
                    r1 = _dist2d(p1, seg.center)
                    radius = 0.5 * (r0 + r1)
                    r_str = _fmt_num(radius)

                    # Circle axis: +Z for CCW arcs, -Z for CW arcs so edge curve_sense is always .T.
                    circ_axis = (
                        self.dir_z_neg_id if seg.clockwise else self.dir_z_pos_id
                    )
                    cb = self.point(cx, cy, z0)
                    ct = self.point(cx, cy, z1)
                    cax_b = self.axis2(cb, circ_axis, self.dir_x_pos_id)
                    cax_t = self.axis2(ct, circ_axis, self.dir_x_pos_id)
                    circ_b = self.emit(f"CIRCLE('',#{cax_b},{r_str})")
                    circ_t = self.emit(f"CIRCLE('',#{cax_t},{r_str})")
                    ec_b = self.emit(
                        f"EDGE_CURVE('',#{vb[i]},#{vb[j]},#{circ_b},.T.)"
                    )
                    ec_t = self.emit(
                        f"EDGE_CURVE('',#{vt[i]},#{vt[j]},#{circ_t},.T.)"
                    )
                    eb.append(ec_b)
                    et.append(ec_t)

                    # Cylindrical side surface with axis +Z (natural normal radially outward).
                    # CCW arc => solid is inside => outward normal is radially outward => .T.
                    # CW arc  => solid is outside => outward normal is radially inward  => .F.
                    cyl_ax = self.axis2(cb, self.dir_z_pos_id, self.dir_x_pos_id)
                    surf = self.emit(f"CYLINDRICAL_SURFACE('',#{cyl_ax},{r_str})")
                    face_same_sense = ".F." if seg.clockwise else ".T."

                oe_bot = self.emit(f"ORIENTED_EDGE('',*,*,#{ec_b},.T.)")
                oe_right = self.emit(f"ORIENTED_EDGE('',*,*,#{ev[j]},.T.)")
                oe_top = self.emit(f"ORIENTED_EDGE('',*,*,#{ec_t},.F.)")
                oe_left = self.emit(f"ORIENTED_EDGE('',*,*,#{ev[i]},.F.)")
                eloop = self.emit(
                    f"EDGE_LOOP('',(#{oe_bot},#{oe_right},#{oe_top},#{oe_left}))"
                )
                fbound = self.emit(f"FACE_OUTER_BOUND('',#{eloop},.T.)")
                side_faces.append(
                    self.emit(f"ADVANCED_FACE('',(#{fbound}),#{surf},{face_same_sense})")
                )

            top_oes = [
                f"#{self.emit(f'ORIENTED_EDGE(\'\',*,*,#{ec_t},.T.)')}" for ec_t in et
            ]
            top_loops.append(self.emit(f"EDGE_LOOP('',({','.join(top_oes)}))"))

            bot_oes = [
                f"#{self.emit(f'ORIENTED_EDGE(\'\',*,*,#{eb[i]},.F.)')}"
                for i in range(n - 1, -1, -1)
            ]
            bot_loops.append(self.emit(f"EDGE_LOOP('',({','.join(bot_oes)}))"))

        # Top face at z1, normal (0, 0, +1)
        top_bounds: list[str] = []
        for idx, loop_id in enumerate(top_loops):
            btype = "FACE_OUTER_BOUND" if idx == 0 else "FACE_BOUND"
            top_bounds.append(f"#{self.emit(f'{btype}(\'\',#{loop_id},.T.)')}")
        top_pt = self.point(0.0, 0.0, z1)
        top_ax = self.axis2(top_pt, self.dir_z_pos_id, self.dir_x_pos_id)
        top_plane = self.emit(f"PLANE('',#{top_ax})")
        top_face = self.emit(
            f"ADVANCED_FACE('',({','.join(top_bounds)}),#{top_plane},.T.)"
        )

        # Bottom face at z0, normal (0, 0, -1)
        bot_bounds: list[str] = []
        for idx, loop_id in enumerate(bot_loops):
            btype = "FACE_OUTER_BOUND" if idx == 0 else "FACE_BOUND"
            bot_bounds.append(f"#{self.emit(f'{btype}(\'\',#{loop_id},.T.)')}")
        bot_pt = self.point(0.0, 0.0, z0)
        bot_ax = self.axis2(bot_pt, self.dir_z_neg_id, self.dir_x_pos_id)
        bot_plane = self.emit(f"PLANE('',#{bot_ax})")
        bot_face = self.emit(
            f"ADVANCED_FACE('',({','.join(bot_bounds)}),#{bot_plane},.T.)"
        )

        all_faces = [f"#{fid}" for fid in (*side_faces, top_face, bot_face)]
        shell = self.emit(f"CLOSED_SHELL('',({','.join(all_faces)}))")
        return self.emit(f"MANIFOLD_SOLID_BREP({_step_str(name)},#{shell})")

    def emit_leaf_part(
        self,
        *,
        name: str,
        color_rgb: tuple[float, float, float],
        z0: float,
        z1: float,
        shapes: tuple[StepShape2D, ...],
    ) -> tuple[int, int, int] | None:
        """Emit a leaf PRODUCT_DEFINITION with ADVANCED_BREP_SHAPE_REPRESENTATION.

        Returns ``(pd_id, sr_id, emitted_solid_count)`` or ``None`` if empty.
        """
        solids: list[int] = []
        for idx, shape in enumerate(shapes):
            rings = _shape_to_rings(shape)
            if rings is None:
                continue
            outer, holes = rings
            solid_name = name if len(shapes) == 1 else f"{name}_{idx}"
            solids.append(self.emit_extruded_solid(solid_name, outer, holes, z0, z1))

        if not solids:
            return None

        pd, pds = self.create_product(name)
        rep_items = [f"#{self.origin_ax_id}", *(f"#{sid}" for sid in solids)]
        sr = self.emit(
            f"ADVANCED_BREP_SHAPE_REPRESENTATION({_step_str(name)},"
            f"({','.join(rep_items)}),#{self.geom_ctx_id})"
        )
        self.emit(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{sr})")

        psa = self.style_assignment(color_rgb)
        styled_items = [
            f"#{self.emit(f'STYLED_ITEM(\'color\',(#{psa}),#{sid})')}" for sid in solids
        ]
        self.emit(
            "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',"
            f"({','.join(styled_items)}),#{self.geom_ctx_id})"
        )
        return pd, sr, len(solids)

    def finish(self, model_name: str, author: str = "altium_cruncher") -> str:
        """Finalize PRODUCT_RELATED_PRODUCT_CATEGORY and wrap in ISO 10303-21."""
        if self._products:
            prods = ",".join(f"#{pid}" for pid in self._products)
            self.emit(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,({prods}))")

        schema_decl = (
            "AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }"
            if self.schema == "ap242"
            else "AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }"
        )
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        header = [
            "ISO-10303-21;",
            "HEADER;",
            "FILE_DESCRIPTION(('Micro-STEP 2.5D B-Rep Model'),'2;1');",
            f"FILE_NAME({_step_str(model_name)},'{timestamp}',({_step_str(author)}),"
            "('Wavenumber'),'altium_cruncher.micro_step','altium_cruncher','');",
            f"FILE_SCHEMA(('{schema_decl}'));",
            "ENDSEC;",
            "DATA;",
        ]
        footer = ["ENDSEC;", "END-ISO-10303-21;", ""]
        return "\n".join((*header, *self._lines, *footer))


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def build_micro_step(
    *,
    model_name: str,
    bodies: tuple[StepBody, ...] | list[StepBody],
    schema: StepSchema = "ap242",
    enable_instancing: bool = True,
    min_instance_count: int = 2,
) -> tuple[str, MicroStepStats]:
    """Build a complete ISO 10303-21 STEP string and statistics."""
    builder = _StepBuilder(schema=schema)

    explicit_proto_cache: dict[int, tuple[int, int]] = {}
    auto_proto_cache: dict[tuple[object, ...], tuple[int, int]] = {}

    prototype_count = 0
    instance_count = 0
    unique_solid_count = 0
    total_solid_count = 0
    occ_counter = 0

    def _get_explicit_proto(proto: StepPrototype) -> tuple[int, int] | None:
        nonlocal prototype_count, total_solid_count
        key = id(proto)
        cached = explicit_proto_cache.get(key)
        if cached is not None:
            return cached
        emitted = builder.emit_leaf_part(
            name=proto.name,
            color_rgb=proto.color_rgb,
            z0=proto.z0_mm,
            z1=proto.z1_mm,
            shapes=proto.shapes,
        )
        if emitted is None:
            return None
        pd, sr, n_solids = emitted
        explicit_proto_cache[key] = (pd, sr)
        prototype_count += 1
        total_solid_count += n_solids
        return pd, sr

    auto_groups: dict[tuple[object, ...], int] = defaultdict(int)
    body_canon_map: dict[
        int, list[tuple[tuple[object, ...] | None, StepShape2D, StepTransform2D | None]]
    ] = {}

    def _prescan(body: StepBody) -> None:
        if enable_instancing and body.shapes:
            color_key = (
                round(body.color_rgb[0] * 10000),
                round(body.color_rgb[1] * 10000),
                round(body.color_rgb[2] * 10000),
            )
            z_key = (_q(body.z0_mm), _q(body.z1_mm))
            entries: list[
                tuple[tuple[object, ...] | None, StepShape2D, StepTransform2D | None]
            ] = []
            for shape in body.shapes:
                canon = _canonicalize_shape(shape)
                if canon is None:
                    entries.append((None, shape, None))
                else:
                    skey, cshape, xform = canon
                    full_key = (color_key, z_key, skey)
                    auto_groups[full_key] += 1
                    entries.append((full_key, cshape, xform))
            body_canon_map[id(body)] = entries
        for child in body.children:
            _prescan(child)

    for b in bodies:
        _prescan(b)

    def _emit_body(body: StepBody) -> tuple[int, int] | None:
        nonlocal prototype_count, instance_count, unique_solid_count, total_solid_count, occ_counter

        unique_shapes: list[StepShape2D] = []
        auto_occurrences: list[
            tuple[tuple[object, ...], StepShape2D, StepTransform2D]
        ] = []

        if enable_instancing and id(body) in body_canon_map:
            entries = body_canon_map[id(body)]
            for idx, (full_key, cshape, xform) in enumerate(entries):
                if (
                    full_key is not None
                    and xform is not None
                    and auto_groups[full_key] >= min_instance_count
                ):
                    auto_occurrences.append((full_key, cshape, xform))
                else:
                    unique_shapes.append(body.shapes[idx])
        else:
            unique_shapes.extend(body.shapes)

        has_assembly_children = bool(
            auto_occurrences or body.instances or body.children
        )

        if not has_assembly_children:
            emitted = builder.emit_leaf_part(
                name=body.name,
                color_rgb=body.color_rgb,
                z0=body.z0_mm,
                z1=body.z1_mm,
                shapes=tuple(unique_shapes),
            )
            if emitted is None:
                return None
            pd, sr, n_solids = emitted
            unique_solid_count += n_solids
            total_solid_count += n_solids
            return pd, sr

        child_links: list[tuple[int, int, StepTransform2D, str]] = []

        if unique_shapes:
            emitted = builder.emit_leaf_part(
                name=f"{body.name}_geometry",
                color_rgb=body.color_rgb,
                z0=body.z0_mm,
                z1=body.z1_mm,
                shapes=tuple(unique_shapes),
            )
            if emitted is not None:
                u_pd, u_sr, n_solids = emitted
                unique_solid_count += n_solids
                total_solid_count += n_solids
                child_links.append(
                    (u_pd, u_sr, StepTransform2D(), f"{body.name}_geometry")
                )

        for full_key, cshape, xform in auto_occurrences:
            proto_pair = auto_proto_cache.get(full_key)
            if proto_pair is None:
                proto_name = f"{body.name}_proto_{prototype_count + 1}"
                emitted = builder.emit_leaf_part(
                    name=proto_name,
                    color_rgb=body.color_rgb,
                    z0=body.z0_mm,
                    z1=body.z1_mm,
                    shapes=(cshape,),
                )
                if emitted is None:
                    continue
                p_pd, p_sr, n_solids = emitted
                proto_pair = (p_pd, p_sr)
                auto_proto_cache[full_key] = proto_pair
                prototype_count += 1
                total_solid_count += n_solids
            instance_count += 1
            child_links.append(
                (
                    proto_pair[0],
                    proto_pair[1],
                    xform,
                    f"{body.name}_inst_{instance_count}",
                )
            )

        for inst in body.instances:
            proto_pair = _get_explicit_proto(inst.prototype)
            if proto_pair is None:
                continue
            instance_count += 1
            occ_label = inst.name or f"{inst.prototype.name}_{instance_count}"
            child_links.append(
                (proto_pair[0], proto_pair[1], inst.transform, occ_label)
            )

        for child in body.children:
            child_res = _emit_body(child)
            if child_res is not None:
                child_links.append(
                    (child_res[0], child_res[1], StepTransform2D(), child.name)
                )

        if not child_links:
            return None

        asm_pd, asm_sr = builder.create_assembly_node(body.name)
        for c_pd, c_sr, xform, occ_name in child_links:
            occ_counter += 1
            builder.add_assembly_occurrence(
                parent_pd=asm_pd,
                parent_sr=asm_sr,
                child_pd=c_pd,
                child_sr=c_sr,
                transform=xform,
                occ_id=str(occ_counter),
                occ_name=occ_name,
            )
        return asm_pd, asm_sr

    emitted_roots: list[tuple[int, int, str]] = []
    for body in bodies:
        res = _emit_body(body)
        if res is not None:
            emitted_roots.append((res[0], res[1], body.name))

    if len(emitted_roots) > 1 or (
        len(emitted_roots) == 1 and emitted_roots[0][2] != model_name
    ):
        root_pd, root_sr = builder.create_assembly_node(model_name)
        for c_pd, c_sr, bname in emitted_roots:
            occ_counter += 1
            builder.add_assembly_occurrence(
                parent_pd=root_pd,
                parent_sr=root_sr,
                child_pd=c_pd,
                child_sr=c_sr,
                transform=StepTransform2D(),
                occ_id=str(occ_counter),
                occ_name=bname,
            )

    text = builder.finish(model_name=model_name)
    stats = MicroStepStats(
        schema=schema,
        entity_count=builder.entity_count,
        solid_count=total_solid_count,
        prototype_count=prototype_count,
        instance_count=instance_count,
        unique_solid_count=unique_solid_count,
        byte_length=len(text.encode("utf-8")),
    )
    return text, stats


def write_micro_step(
    output_path: str | Path,
    *,
    model_name: str,
    bodies: tuple[StepBody, ...] | list[StepBody],
    schema: StepSchema = "ap242",
    enable_instancing: bool = True,
    min_instance_count: int = 2,
) -> MicroStepStats:
    """Write an ISO 10303-21 STEP file to ``output_path`` and return stats."""
    text, stats = build_micro_step(
        model_name=model_name,
        bodies=bodies,
        schema=schema,
        enable_instancing=enable_instancing,
        min_instance_count=min_instance_count,
    )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    return stats


__all__ = [
    "MicroStepStats",
    "StepAnnulus",
    "StepArcSegment",
    "StepBody",
    "StepDisk",
    "StepExtrusionProfile",
    "StepInstance",
    "StepPoint2D",
    "StepPrototype",
    "StepRing",
    "StepSchema",
    "StepShape2D",
    "StepTransform2D",
    "build_micro_step",
    "write_micro_step",
]
