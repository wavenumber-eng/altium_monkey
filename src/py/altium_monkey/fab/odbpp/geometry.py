"""Exact feature and profile geometry lowering from ``FabView`` to ODB++ IR."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from msgspec import UnsetType

from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabClear,
    FabLand,
    FabLayerItems,
    FabProfile,
    FabStroke,
)
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomTrapezoid2D,
)

from .area_regions import area_region
from .contour_clean import (
    Edge as _Edge,
    contour_sampled_points as _contour_sampled_points,
    edges_to_contours as _edges_to_contours,
    polygon_strictly_contains as _polygon_strictly_contains,
    split_arc_edge as _split_arc_edge,
    sweep_rad as _sweep_rad,
)
from .host_adapter import is_nomenclature_source
from .model import (
    ContourKind,
    OdbArc,
    OdbContour,
    OdbFeature,
    OdbFeatureAttr,
    OdbFeatureRef,
    OdbLine,
    OdbPad,
    OdbSegArc,
    OdbSurface,
    OdbUidAlloc,
)
from .symbols import SymbolLibrary, round_symbol_name, standard_symbol_for_shape
from .units import OdbUnits, coord_ticks, quantized_coord_nm

_IDENTITY = GeomAffine2D(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_NAMED_REGION_KIND = "named_region"
_TINY_SWEEP_RAD = 1e-4
_FULL_SWEEP_RAD = math.tau - 1e-4
_DOT_RADIUS_NM = 50.0
_RIGID_EPS = 1e-6
_QUADRANT_EPS = 1e-5
_ARC_CENTER_TOL_NM = 2000.0


@dataclass(frozen=True, slots=True)
class DecomposedAffine:
    """2D rigid placement solved into ODB++ ``M_x^m * R_cw(theta)`` + translation."""

    tx_nm: int
    ty_nm: int
    angle_cw_deg: float
    mirrored: bool
    rigid: bool


def _given_placement(value: GeomAffine2D | UnsetType) -> GeomAffine2D:
    return _IDENTITY if isinstance(value, UnsetType) else value


def _apply_point(
    x: float, y: float, xf: GeomAffine2D, ox: int, oy: int
) -> tuple[int, int]:
    wx = xf.a * x + xf.c * y + xf.tx
    wy = xf.b * x + xf.d * y + xf.ty
    return round(wx) - ox, round(wy) - oy


def decompose_affine(
    xf: GeomAffine2D,
    local_cx: int = 0,
    local_cy: int = 0,
    ox: int = 0,
    oy: int = 0,
) -> DecomposedAffine:
    """Decompose ``GeomAffine2D`` directly into ODB++ ``M_x^m * R_cw(theta)``."""

    a, b, c, d = xf.a, xf.b, xf.c, xf.d
    det = a * d - b * c
    mirrored = det < 0.0
    scale = math.sqrt(abs(det))
    if mirrored:
        similar = abs(a + d) <= _RIGID_EPS and abs(b - c) <= _RIGID_EPS
        angle_rad = math.atan2(-b, -a)
    else:
        similar = abs(a - d) <= _RIGID_EPS and abs(b + c) <= _RIGID_EPS
        angle_rad = math.atan2(-b, a)
    rigid = similar and abs(scale - 1.0) <= _RIGID_EPS
    angle_cw_deg = math.degrees(angle_rad) % 360.0
    if angle_cw_deg < _QUADRANT_EPS or abs(angle_cw_deg - 360.0) < _QUADRANT_EPS:
        angle_cw_deg = 0.0
    tx, ty = _apply_point(float(local_cx), float(local_cy), xf, ox, oy)
    return DecomposedAffine(tx, ty, angle_cw_deg, mirrored, rigid)


def pad_orient_for(mirrored: bool, angle_cw_deg: float) -> tuple[int, float | None]:
    """Encode ``(mirrored, angle_cw_deg)`` into ODB++ pad orientation fields."""

    norm = angle_cw_deg % 360.0
    nearest_q = round(norm / 90.0)
    if abs(norm - nearest_q * 90.0) <= _QUADRANT_EPS:
        q = nearest_q % 4
        return (4 + q if mirrored else q), None
    return (9 if mirrored else 8), norm


def _radius_arc_center(
    sx: int, sy: int, ex: int, ey: int, radius: float, cw: bool, major: bool
) -> tuple[int, int]:
    dx, dy = float(ex - sx), float(ey - sy)
    chord = math.hypot(dx, dy)
    if chord <= 0.0:
        return sx, sy
    mx, my = (sx + ex) / 2.0, (sy + ey) / 2.0
    height = math.sqrt(max(0.0, radius * radius - (chord / 2.0) ** 2))
    if cw != major:
        height = -height
    return round(mx - dy * height / chord), round(my + dx * height / chord)


def _arc_center_mismatch_nm(
    sx: int, sy: int, ex: int, ey: int, cx: int, cy: int, units: OdbUnits
) -> float:
    qxs, qys = quantized_coord_nm(sx, units), quantized_coord_nm(sy, units)
    qxe, qye = quantized_coord_nm(ex, units), quantized_coord_nm(ey, units)
    qxc, qyc = quantized_coord_nm(cx, units), quantized_coord_nm(cy, units)
    r1 = math.hypot(qxs - qxc, qys - qyc)
    r2 = math.hypot(qxe - qxc, qye - qyc)
    return abs(r1 - r2)


def _quantized_same(x0: int, y0: int, x1: int, y1: int, units: OdbUnits) -> bool:
    return coord_ticks(x0, units) == coord_ticks(x1, units) and coord_ticks(
        y0, units
    ) == coord_ticks(y1, units)


def _is_identity(xf: GeomAffine2D) -> bool:
    return (
        xf.a == 1.0
        and xf.b == 0.0
        and xf.c == 0.0
        and xf.d == 1.0
        and xf.tx == 0.0
        and xf.ty == 0.0
    )


def _place_ring_points(
    ring: GeomRing2D, xf: GeomAffine2D, ox: int, oy: int
) -> list[tuple[int, int]]:
    if _is_identity(xf):
        return [(p.x - ox, p.y - oy) for p in ring.points]
    a, b, c, d, tx, ty = xf.a, xf.b, xf.c, xf.d, xf.tx, xf.ty
    return [
        (round(a * p.x + c * p.y + tx) - ox, round(b * p.x + d * p.y + ty) - oy)
        for p in ring.points
    ]


def _extract_ring_edges(
    ring: GeomRing2D, xf: GeomAffine2D, ox: int, oy: int, units: OdbUnits
) -> list[_Edge]:
    mirrored = (xf.a * xf.d - xf.b * xf.c) < 0.0
    placed = _place_ring_points(ring, xf, ox, oy)
    count = len(placed)
    if units == "INCH":
        ticks = [
            (
                (x * 50 + 63) // 127 if x >= 0 else -((-x * 50 + 63) // 127),
                (y * 50 + 63) // 127 if y >= 0 else -((-y * 50 + 63) // 127),
            )
            for x, y in placed
        ]
    else:
        ticks = placed
    edges: list[_Edge] = []
    append = edges.append
    for idx, seg in enumerate(ring.segs):
        nxt = idx + 1 if idx + 1 < count else 0
        sx, sy = placed[idx]
        ex, ey = placed[nxt]
        if isinstance(seg, GeomPathSegmentLine):
            if ticks[idx] != ticks[nxt]:
                append(_Edge(sx, sy, ex, ey))
            continue
        edges.extend(
            _extract_ring_arc(
                ring, idx, seg, (sx, sy, ex, ey), xf, ox, oy, mirrored, units
            )
        )
    return edges


def _extract_ring_arc(
    ring: GeomRing2D,
    idx: int,
    seg: object,
    ends: tuple[int, int, int, int],
    xf: GeomAffine2D,
    ox: int,
    oy: int,
    mirrored: bool,
    units: OdbUnits,
) -> list[_Edge]:
    sx, sy, ex, ey = ends
    if isinstance(seg, GeomPathSegmentCircularArc):
        cx, cy = _apply_point(float(seg.center.x), float(seg.center.y), xf, ox, oy)
        cw = (seg.direction == "cw") != mirrored
    elif isinstance(seg, GeomPathSegmentCircularArcByRadius):
        p0 = ring.points[idx]
        p1 = ring.points[(idx + 1) % len(ring.points)]
        lcx, lcy = _radius_arc_center(
            p0.x,
            p0.y,
            p1.x,
            p1.y,
            float(seg.radius),
            seg.direction == "cw",
            seg.major_arc,
        )
        cx, cy = _apply_point(float(lcx), float(lcy), xf, ox, oy)
        cw = (seg.direction == "cw") != mirrored
    else:
        return [] if _quantized_same(sx, sy, ex, ey, units) else [_Edge(sx, sy, ex, ey)]
    return _normalize_contour_arc(sx, sy, ex, ey, cx, cy, cw, units)


def _normalize_contour_arc(
    sx: int,
    sy: int,
    ex: int,
    ey: int,
    cx: int,
    cy: int,
    cw: bool,
    units: OdbUnits,
) -> list[_Edge]:
    radius = math.hypot(sx - cx, sy - cy)
    same = _quantized_same(sx, sy, ex, ey, units)
    if radius <= _DOT_RADIUS_NM:
        return [] if same else [_Edge(sx, sy, ex, ey)]
    sweep = _sweep_rad(
        float(sx), float(sy), float(ex), float(ey), float(cx), float(cy), cw
    )
    if same and sweep < math.pi:
        return []
    if not same and sweep < _TINY_SWEEP_RAD:
        return [_Edge(sx, sy, ex, ey)]
    return _finalize_contour_arc(sx, sy, ex, ey, cx, cy, cw, sweep, same, units)


def _finalize_contour_arc(
    sx: int,
    sy: int,
    ex: int,
    ey: int,
    cx: int,
    cy: int,
    cw: bool,
    sweep: float,
    same: bool,
    units: OdbUnits,
) -> list[_Edge]:
    if same or sweep >= _FULL_SWEEP_RAD:
        return _split_arc_edge(_Edge(sx, sy, sx, sy, True, cx, cy, cw), 4)
    if _arc_center_mismatch_nm(sx, sy, ex, ey, cx, cy, units) > _ARC_CENTER_TOL_NM:
        return [_Edge(sx, sy, ex, ey)]
    edge = _Edge(sx, sy, ex, ey, True, cx, cy, cw)
    if sweep > math.pi + 0.01:
        return _split_arc_edge(edge, 2)
    return [edge]


def lower_ring_contours(
    ring: GeomRing2D,
    xf: GeomAffine2D,
    ox: int,
    oy: int,
    kind: ContourKind,
    units: OdbUnits,
) -> list[OdbContour]:
    """Lower a ``GeomRing2D`` into 1+ simple, valid, oriented ``OdbContour``s."""

    edges = _extract_ring_edges(ring, xf, ox, oy, units)
    return _edges_to_contours(edges, kind, units)


def lower_ring_contour(
    ring: GeomRing2D,
    xf: GeomAffine2D,
    ox: int,
    oy: int,
    kind: ContourKind,
    units: OdbUnits,
) -> OdbContour | None:
    """Lower a ``GeomRing2D`` into its primary closed CW island or CCW hole ``OdbContour``."""

    contours = lower_ring_contours(ring, xf, ox, oy, kind, units)
    for contour in contours:
        if contour.kind == kind:
            return contour
    return contours[0] if contours else None


def _polygon_edges(
    pts: Sequence[tuple[float, float]],
    xf: GeomAffine2D,
    ox: int,
    oy: int,
    units: OdbUnits,
) -> list[_Edge]:
    placed = [_apply_point(x, y, xf, ox, oy) for x, y in pts]
    count = len(placed)
    return [
        _Edge(
            placed[i][0],
            placed[i][1],
            placed[(i + 1) % count][0],
            placed[(i + 1) % count][1],
        )
        for i in range(count)
        if not _quantized_same(
            placed[i][0],
            placed[i][1],
            placed[(i + 1) % count][0],
            placed[(i + 1) % count][1],
            units,
        )
    ]


def _trapezoid_points(shape: GeomTrapezoid2D) -> list[tuple[float, float]]:
    cx, cy = float(shape.center.x), float(shape.center.y)
    hw, hh = shape.width / 2.0, shape.height / 2.0
    dx, dy = shape.delta_x / 2.0, shape.delta_y / 2.0
    if shape.delta_x:
        return [
            (cx - hw - dx, cy - hh),
            (cx + hw + dx, cy - hh),
            (cx + hw - dx, cy + hh),
            (cx - hw + dx, cy + hh),
        ]
    return [
        (cx - hw, cy - hh - dy),
        (cx + hw, cy - hh + dy),
        (cx + hw, cy + hh - dy),
        (cx - hw, cy + hh + dy),
    ]


def _circle_contour(
    cx: int, cy: int, radius_nm: int, kind: ContourKind
) -> OdbContour | None:
    if radius_nm <= 0:
        return None
    r = radius_nm
    if kind == "I":
        pts = ((cx + r, cy), (cx, cy - r), (cx - r, cy), (cx, cy + r))
        cw = True
    else:
        pts = ((cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r))
        cw = False
    segs = tuple(
        OdbSegArc(pts[(i + 1) % 4][0], pts[(i + 1) % 4][1], cx, cy, cw)
        for i in range(4)
    )
    return OdbContour(kind, pts[0][0], pts[0][1], segs)


def _shape_to_surface(
    shape: GeomArea2D,
    xf: GeomAffine2D,
    ox: int,
    oy: int,
    units: OdbUnits,
    *,
    positive: bool = True,
    attrs: tuple[OdbFeatureAttr, ...] = (),
    uid: int | None = None,
    source: str | None = None,
) -> OdbSurface | None:
    if isinstance(shape, GeomPlanarRegion):
        contours = lower_ring_contours(shape.outer, xf, ox, oy, "I", units)
        if not contours:
            return None
        for hole in shape.holes:
            contours.extend(lower_ring_contours(hole, xf, ox, oy, "H", units))
        return OdbSurface(tuple(contours), positive, 0, attrs, uid, source)
    if isinstance(shape, GeomTrapezoid2D):
        cs = _edges_to_contours(
            _polygon_edges(_trapezoid_points(shape), xf, ox, oy, units), "I", units
        )
        return (
            None if not cs else OdbSurface(tuple(cs), positive, 0, attrs, uid, source)
        )
    if isinstance(shape, GeomDisk2D):
        cx, cy = _apply_point(float(shape.center.x), float(shape.center.y), xf, ox, oy)
        c = _circle_contour(cx, cy, shape.radius, "I")
        return None if c is None else OdbSurface((c,), positive, 0, attrs, uid, source)
    return _fallback_area_surface(
        shape, xf, ox, oy, units, positive, attrs, uid, source
    )


def _fallback_area_surface(
    shape: GeomArea2D,
    xf: GeomAffine2D,
    ox: int,
    oy: int,
    units: OdbUnits,
    positive: bool,
    attrs: tuple[OdbFeatureAttr, ...],
    uid: int | None,
    source: str | None,
) -> OdbSurface | None:
    if isinstance(shape, GeomRectangle2D):
        cx, cy = float(shape.center.x), float(shape.center.y)
        hw, hh = shape.width / 2.0, shape.height / 2.0
        pts = [
            (cx - hw, cy - hh),
            (cx + hw, cy - hh),
            (cx + hw, cy + hh),
            (cx - hw, cy + hh),
        ]
        cs = _edges_to_contours(_polygon_edges(pts, xf, ox, oy, units), "I", units)
        return (
            None if not cs else OdbSurface(tuple(cs), positive, 0, attrs, uid, source)
        )
    if isinstance(
        shape, (GeomCapsule2D, GeomRoundedRectangle2D, GeomChamferedRectangle2D)
    ):
        region = area_region(shape)
        if region is not None:
            return _shape_to_surface(
                region,
                xf,
                ox,
                oy,
                units,
                positive=positive,
                attrs=attrs,
                uid=uid,
                source=source,
            )
    return None


def _custom_local_origin(shape: GeomArea2D) -> tuple[int, int]:
    """Compute a deterministic local anchor ``(cx, cy)`` for centering custom symbols."""

    if isinstance(shape, GeomPlanarRegion) and shape.outer.points:
        xs = [p.x for p in shape.outer.points]
        ys = [p.y for p in shape.outer.points]
        return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
    center = getattr(shape, "center", None)
    if center is not None:
        return int(center.x), int(center.y)
    return 0, 0


def lower_land(
    land: FabLand,
    ox: int,
    oy: int,
    units: OdbUnits,
    symbols: SymbolLibrary,
    uid_alloc: OdbUidAlloc,
) -> OdbFeature | None:
    """Lower one ``FabLand`` to an ODB++ ``P`` pad (or ``S`` fallback if non-rigid)."""

    xf = _given_placement(land.placement)
    attrs = (OdbFeatureAttr(".smd"),) if land.role == "smd_pad" else ()
    src = land.source if isinstance(land.source, str) else None
    std = standard_symbol_for_shape(land.shape, units)
    if std is not None:
        dec = decompose_affine(xf, std.center_x_nm, std.center_y_nm, ox, oy)
        if dec.rigid:
            code, deg = (
                (0, None)
                if std.isotropic
                else pad_orient_for(dec.mirrored, dec.angle_cw_deg)
            )
            return OdbPad(
                dec.tx_nm,
                dec.ty_nm,
                std.name,
                True,
                0,
                code,
                deg,
                attrs,
                uid_alloc.next_uid(),
                src,
            )
        return _shape_to_surface(
            land.shape,
            xf,
            ox,
            oy,
            units,
            attrs=attrs,
            uid=uid_alloc.next_uid(),
            source=src,
        )
    lcx, lcy = _custom_local_origin(land.shape)
    dec = decompose_affine(xf, lcx, lcy, ox, oy)
    if dec.rigid:
        local_surf = _shape_to_surface(land.shape, _IDENTITY, lcx, lcy, units)
        if local_surf is None:
            return None
        sym_name = symbols.register_custom_surface(local_surf)
        code, deg = pad_orient_for(dec.mirrored, dec.angle_cw_deg)
        return OdbPad(
            dec.tx_nm,
            dec.ty_nm,
            sym_name,
            True,
            0,
            code,
            deg,
            attrs,
            uid_alloc.next_uid(),
            src,
        )
    return _shape_to_surface(
        land.shape, xf, ox, oy, units, attrs=attrs, uid=uid_alloc.next_uid(), source=src
    )


def _nomenclature_attrs(is_nomenclature: bool) -> tuple[OdbFeatureAttr, ...]:
    if is_nomenclature:
        return (OdbFeatureAttr(".nomenclature"),)
    return ()


def lower_area(
    area: FabArea,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
    *,
    is_nomenclature: bool = False,
) -> OdbFeature | None:
    """Lower one ``FabArea`` to an ODB++ ``P`` (parametric solid) or ``S`` surface."""

    if area.kind == _NAMED_REGION_KIND:
        return None
    xf = _given_placement(area.placement)
    src = area.source if isinstance(area.source, str) else None
    attrs = _nomenclature_attrs(is_nomenclature)
    std = standard_symbol_for_shape(area.shape, units)
    if std is not None:
        dec = decompose_affine(xf, std.center_x_nm, std.center_y_nm, ox, oy)
        if dec.rigid:
            code, deg = (
                (0, None)
                if std.isotropic
                else pad_orient_for(dec.mirrored, dec.angle_cw_deg)
            )
            return OdbPad(
                dec.tx_nm,
                dec.ty_nm,
                std.name,
                True,
                0,
                code,
                deg,
                attrs,
                uid_alloc.next_uid(),
                src,
            )
    return _shape_to_surface(
        area.shape, xf, ox, oy, units, attrs=attrs, uid=uid_alloc.next_uid(), source=src
    )


def lower_clear(
    clear: FabClear,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
) -> OdbFeature | None:
    """Lower one ``FabClear`` void to a negative-polarity ``P`` or ``S`` feature."""

    xf = _given_placement(clear.placement)
    src = clear.source if isinstance(clear.source, str) else None
    std = standard_symbol_for_shape(clear.shape, units)
    if std is not None:
        dec = decompose_affine(xf, std.center_x_nm, std.center_y_nm, ox, oy)
        if dec.rigid:
            code, deg = (
                (0, None)
                if std.isotropic
                else pad_orient_for(dec.mirrored, dec.angle_cw_deg)
            )
            return OdbPad(
                dec.tx_nm,
                dec.ty_nm,
                std.name,
                False,
                0,
                code,
                deg,
                (),
                uid_alloc.next_uid(),
                src,
            )
    return _shape_to_surface(
        clear.shape,
        xf,
        ox,
        oy,
        units,
        positive=False,
        uid=uid_alloc.next_uid(),
        source=src,
    )


def lower_stroke(
    stroke: FabStroke,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
    *,
    is_nomenclature: bool = False,
) -> OdbFeature | None:
    """Lower one ``FabStroke`` to an ODB++ ``L``, ``A``, or dot ``P`` feature."""

    path = stroke.shape
    if path.width <= 0 or len(path.path.points) != 2 or len(path.path.segs) != 1:
        return None
    p0, p1 = path.path.points[0], path.path.points[1]
    sx, sy = p0.x - ox, p0.y - oy
    ex, ey = p1.x - ox, p1.y - oy
    sym = round_symbol_name(path.width, units)
    src = stroke.source if isinstance(stroke.source, str) else None
    attrs = _nomenclature_attrs(is_nomenclature)
    seg = path.path.segs[0]
    if isinstance(seg, GeomPathSegmentLine):
        if _quantized_same(sx, sy, ex, ey, units):
            return OdbPad(
                (sx + ex) // 2,
                (sy + ey) // 2,
                sym,
                True,
                0,
                0,
                None,
                attrs,
                uid_alloc.next_uid(),
                src,
            )
        return OdbLine(sx, sy, ex, ey, sym, True, 0, attrs, uid_alloc.next_uid(), src)
    return _lower_stroke_arc(
        stroke, p0, p1, (sx, sy, ex, ey), ox, oy, sym, src, attrs, units, uid_alloc
    )


def _lower_stroke_arc(
    stroke: FabStroke,
    p0: GeomPoint2D,
    p1: GeomPoint2D,
    ends: tuple[int, int, int, int],
    ox: int,
    oy: int,
    sym: str,
    src: str | None,
    attrs: tuple[OdbFeatureAttr, ...],
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
) -> OdbFeature | None:
    sx, sy, ex, ey = ends
    seg = stroke.shape.path.segs[0]
    if isinstance(seg, GeomPathSegmentCircularArc):
        cx, cy = seg.center.x - ox, seg.center.y - oy
        cw = seg.direction == "cw"
    elif isinstance(seg, GeomPathSegmentCircularArcByRadius):
        lcx, lcy = _radius_arc_center(
            p0.x,
            p0.y,
            p1.x,
            p1.y,
            float(seg.radius),
            seg.direction == "cw",
            seg.major_arc,
        )
        cx, cy = lcx - ox, lcy - oy
        cw = seg.direction == "cw"
    else:
        return None
    return _guarded_arc_feature(
        (sx, sy, ex, ey, cx, cy),
        cw,
        stroke.full_turn is True,
        stroke.shape.width,
        sym,
        src,
        attrs,
        units,
        uid_alloc,
    )


def _chord_or_dot(
    sx: int,
    sy: int,
    ex: int,
    ey: int,
    same: bool,
    sym: str,
    src: str | None,
    attrs: tuple[OdbFeatureAttr, ...],
    uid_alloc: OdbUidAlloc,
) -> OdbFeature:
    if same:
        return OdbPad(
            (sx + ex) // 2,
            (sy + ey) // 2,
            sym,
            True,
            0,
            0,
            None,
            attrs,
            uid_alloc.next_uid(),
            src,
        )
    return OdbLine(sx, sy, ex, ey, sym, True, 0, attrs, uid_alloc.next_uid(), src)


def _arc_is_tiny(explicit_full: bool, same: bool, sweep: float) -> bool:
    return not explicit_full and (sweep < _TINY_SWEEP_RAD or (same and sweep < math.pi))


def _arc_is_full(explicit_full: bool, same: bool, sweep: float) -> bool:
    return explicit_full or sweep >= _FULL_SWEEP_RAD or (same and sweep >= math.pi)


def _guarded_arc_feature(
    coords: tuple[int, int, int, int, int, int],
    cw: bool,
    explicit_full: bool,
    width_nm: int,
    sym: str,
    src: str | None,
    attrs: tuple[OdbFeatureAttr, ...],
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
) -> OdbFeature | None:
    sx, sy, ex, ey, cx, cy = coords
    radius = math.hypot(sx - cx, sy - cy)
    if radius <= _DOT_RADIUS_NM:
        dot_sym = round_symbol_name(round(width_nm + 2.0 * radius), units)
        return OdbPad(
            cx, cy, dot_sym, True, 0, 0, None, attrs, uid_alloc.next_uid(), src
        )
    sweep = (
        math.tau
        if explicit_full
        else _sweep_rad(
            float(sx), float(sy), float(ex), float(ey), float(cx), float(cy), cw
        )
    )
    same = _quantized_same(sx, sy, ex, ey, units)
    if _arc_is_tiny(explicit_full, same, sweep):
        return _chord_or_dot(sx, sy, ex, ey, same, sym, src, attrs, uid_alloc)
    if _arc_is_full(explicit_full, same, sweep):
        return OdbArc(
            sx, sy, sx, sy, cx, cy, sym, True, 0, cw, attrs, uid_alloc.next_uid(), src
        )
    if _arc_center_mismatch_nm(sx, sy, ex, ey, cx, cy, units) > _ARC_CENTER_TOL_NM:
        return _chord_or_dot(sx, sy, ex, ey, same, sym, src, attrs, uid_alloc)
    return OdbArc(
        sx, sy, ex, ey, cx, cy, sym, True, 0, cw, attrs, uid_alloc.next_uid(), src
    )


def _opt_str(value: str | UnsetType) -> str | None:
    return value if isinstance(value, str) else None


def _feat_center(feat: OdbFeature) -> tuple[int, int] | None:
    return (feat.x_nm, feat.y_nm) if isinstance(feat, OdbPad) else None


def _record_item_feature(
    feat: OdbFeature | None,
    layer_name: str,
    fid_type: str,
    meta: tuple[str | None, str | None, str | None, str | None, bool, bool],
    out: tuple[list[OdbFeature], list[tuple[str, int]], list[OdbFeatureRef]],
    *,
    invert_polarity: bool = False,
) -> None:
    if feat is None:
        return
    if invert_polarity:
        feat = replace(feat, positive=not feat.positive)
    features, source_index, feature_refs = out
    f_num = len(features)
    features.append(feat)
    if feat.source is not None:
        source_index.append((feat.source, f_num))
    net_name, source, component, pin, is_via, is_pad = meta
    feature_refs.append(
        OdbFeatureRef(
            layer_name=layer_name,
            fid_type=fid_type,
            f_num=f_num,
            net_name=net_name,
            source=source,
            component=component,
            pin=pin,
            is_via=is_via,
            is_pad=is_pad,
            center_nm=_feat_center(feat),
        )
    )


def _lower_lands_into(
    items: FabLayerItems,
    ox: int,
    oy: int,
    units: OdbUnits,
    symbols: SymbolLibrary,
    uid_alloc: OdbUidAlloc,
    layer_name: str,
    fid_type: str,
    out: tuple[list[OdbFeature], list[tuple[str, int]], list[OdbFeatureRef]],
    *,
    invert_polarity: bool = False,
) -> None:
    if isinstance(items.lands, UnsetType):
        return
    for land in items.lands:
        feat = lower_land(land, ox, oy, units, symbols, uid_alloc)
        role = _opt_str(land.role)
        meta = (
            _opt_str(land.net),
            _opt_str(land.source),
            _opt_str(land.component),
            _opt_str(land.pin),
            role == "via",
            role in ("smd_pad", "plated_pad", "non_plated_pad"),
        )
        _record_item_feature(
            feat, layer_name, fid_type, meta, out, invert_polarity=invert_polarity
        )


def _lower_areas_into(
    items: FabLayerItems,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
    layer_name: str,
    fid_type: str,
    out: tuple[list[OdbFeature], list[tuple[str, int]], list[OdbFeatureRef]],
    *,
    invert_polarity: bool = False,
) -> None:
    if isinstance(items.areas, UnsetType):
        return
    for area in items.areas:
        feat = lower_area(
            area,
            ox,
            oy,
            units,
            uid_alloc,
            is_nomenclature=is_nomenclature_source(area.source),
        )
        meta = (
            _opt_str(area.net),
            _opt_str(area.source),
            _opt_str(area.component),
            None,
            False,
            False,
        )
        _record_item_feature(
            feat, layer_name, fid_type, meta, out, invert_polarity=invert_polarity
        )


def _lower_clears_into(
    items: FabLayerItems,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
    layer_name: str,
    fid_type: str,
    out: tuple[list[OdbFeature], list[tuple[str, int]], list[OdbFeatureRef]],
    *,
    invert_polarity: bool = False,
) -> None:
    if isinstance(items.clears, UnsetType):
        return
    for clear in items.clears:
        feat = lower_clear(clear, ox, oy, units, uid_alloc)
        meta = (_opt_str(clear.net), _opt_str(clear.source), None, None, False, False)
        _record_item_feature(
            feat, layer_name, fid_type, meta, out, invert_polarity=invert_polarity
        )


def _lower_strokes_into(
    items: FabLayerItems,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
    layer_name: str,
    fid_type: str,
    out: tuple[list[OdbFeature], list[tuple[str, int]], list[OdbFeatureRef]],
    *,
    invert_polarity: bool = False,
) -> None:
    if isinstance(items.strokes, UnsetType):
        return
    for stroke in items.strokes:
        feat = lower_stroke(
            stroke,
            ox,
            oy,
            units,
            uid_alloc,
            is_nomenclature=is_nomenclature_source(stroke.source),
        )
        meta = (
            _opt_str(stroke.net),
            _opt_str(stroke.source),
            _opt_str(stroke.component),
            None,
            False,
            False,
        )
        _record_item_feature(
            feat, layer_name, fid_type, meta, out, invert_polarity=invert_polarity
        )


def lower_layer_items(
    items: FabLayerItems,
    ox: int,
    oy: int,
    units: OdbUnits,
    symbols: SymbolLibrary,
    uid_alloc: OdbUidAlloc,
    *,
    layer_name: str = "",
    fid_type: str = "C",
    negative_plane: bool = False,
) -> tuple[
    tuple[OdbFeature, ...], tuple[tuple[str, int], ...], tuple[OdbFeatureRef, ...]
]:
    """Lower all lands, areas, clears, and strokes of a layer in deterministic order."""

    features: list[OdbFeature] = []
    source_index: list[tuple[str, int]] = []
    feature_refs: list[OdbFeatureRef] = []
    out = (features, source_index, feature_refs)
    inv = negative_plane
    _lower_lands_into(
        items,
        ox,
        oy,
        units,
        symbols,
        uid_alloc,
        layer_name,
        fid_type,
        out,
        invert_polarity=inv,
    )
    _lower_areas_into(
        items, ox, oy, units, uid_alloc, layer_name, fid_type, out, invert_polarity=inv
    )
    if negative_plane:
        _lower_strokes_into(
            items,
            ox,
            oy,
            units,
            uid_alloc,
            layer_name,
            fid_type,
            out,
            invert_polarity=True,
        )
        _lower_clears_into(
            items,
            ox,
            oy,
            units,
            uid_alloc,
            layer_name,
            fid_type,
            out,
            invert_polarity=True,
        )
    else:
        _lower_clears_into(
            items,
            ox,
            oy,
            units,
            uid_alloc,
            layer_name,
            fid_type,
            out,
            invert_polarity=False,
        )
        _lower_strokes_into(
            items,
            ox,
            oy,
            units,
            uid_alloc,
            layer_name,
            fid_type,
            out,
            invert_polarity=False,
        )
    return tuple(features), tuple(source_index), tuple(feature_refs)


def lower_profile(
    profile: FabProfile | None,
    ox: int,
    oy: int,
    units: OdbUnits,
) -> tuple[tuple[OdbSurface, ...], tuple[OdbContour, ...]]:
    """Lower board outline + strictly interior cutouts into profile and interior holes.

    Returns ``(profile_surfaces, interior_hole_contours)`` where each interior
    hole contour is verified strictly inside the outer board polygon.
    """

    if profile is None:
        return (), ()
    outer_contours = lower_ring_contours(profile.outer, _IDENTITY, ox, oy, "I", units)
    if not outer_contours:
        return (), ()
    island_pts = [
        _contour_sampled_points(c, units) for c in outer_contours if c.kind == "I"
    ]
    holes: list[OdbContour] = []
    for cutout in profile.cutouts:
        for hc in lower_ring_contours(cutout.ring, _IDENTITY, ox, oy, "H", units):
            hp = _contour_sampled_points(hc, units)
            if any(_polygon_strictly_contains(ip, hp) for ip in island_pts):
                holes.append(hc)
    surface = OdbSurface((*outer_contours, *holes), True, 0)
    return (surface,), tuple(holes)


def lower_region_surface(
    region: GeomPlanarRegion,
    ox: int,
    oy: int,
    units: OdbUnits,
    *,
    uid: int | None = None,
) -> OdbSurface | None:
    """Lower a ``GeomPlanarRegion`` into a CW-island, CCW-holes ``OdbSurface``."""

    return _shape_to_surface(region, _IDENTITY, ox, oy, units, uid=uid)


__all__ = [
    "DecomposedAffine",
    "decompose_affine",
    "lower_area",
    "lower_land",
    "lower_layer_items",
    "lower_profile",
    "lower_region_surface",
    "lower_ring_contour",
    "lower_stroke",
    "pad_orient_for",
]
