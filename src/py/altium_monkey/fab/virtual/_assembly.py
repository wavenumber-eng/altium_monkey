"""Virtual assembly outline and fitted designator layers.

- ``ASSEMBLY_OUTLINES_TOP`` / ``ASSEMBLY_OUTLINES_BOTTOM``:
  Geometer Fast HLR STEP projection (deduplicated per model + pose), extruded
  3D body outlines, and pad-bounding-box fallback for components without 3D
  bodies.
- ``ASSEMBLY_DESIGNATORS_TOP`` / ``ASSEMBLY_DESIGNATORS_BOTTOM``:
  Fitted component reference designators placed inside each component's
  outline region (or pad box fallback), rendered via the shared ``_text``
  renderer (``stroke`` or ``truetype``).
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from msgspec import UNSET
from shapely import affinity
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.prepared import prep

from altium_monkey.fab._view_items import layer_items
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedItem,
    PlacedLand,
    PlacedLayer,
    PlacedOutline,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    shape_from_geometry,
)
from altium_monkey.fab.gerber._profile import edge_strokes
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomPlanarRegion,
)

from ._cutouts import shape_to_polygon
from ._params import VirtualDiagnosticCollector
from ._text import centered_text_items, measure_text_aspect
from ._types import (
    VIRTUAL_LAYER_SPECS,
    AssemblyHlrCache,
    AssemblyOutlineDetail,
    GeometerProgressCallback,
    HlrProjectedArc,
    HlrProjectedGeometry,
    VirtualItemStyle,
    VirtualLayerOptions,
    VirtualLayerResult,
)
from ._visibility import (
    is_component_fitted_for_assembly,
    lookup_designator_override,
    resolve_assembly_outline_detail,
    resolve_component_visibility,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabBody,
        FabComponent,
        FabModel,
    )

Side = Literal["top", "bottom"]

_MIL_TO_MM = 0.0254
_MM_TO_NM = 1_000_000.0
_NM_PER_UNIT = 2.54
_UNITS_PER_MIL = 10_000.0
_OUTLINE_STROKE_NM = 120_000.0  # 0.12 mm
_DETAIL_STROKE_NM = 80_000.0  # 0.08 mm
_MIN_DESIGNATOR_HEIGHT_NM = 80_000.0  # 0.08 mm
_MAX_DESIGNATOR_HEIGHT_NM = 2_400_000.0  # 2.40 mm
_DESIGNATOR_FILL_RATIO = 0.78

# Dimmed dashed outline + muted-red diagonal X cross-out used when dnp_mode="crossout".
_DNP_OUTLINE_STYLE = VirtualItemStyle(
    stroke="#94A3B8",
    opacity=0.45,
    dash_array_nm=(400_000.0, 280_000.0),
)
_DNP_CROSSOUT_STYLE = VirtualItemStyle(
    stroke="#EF4444",
    opacity=0.68,
)
_DNP_DESIGNATOR_STYLE = VirtualItemStyle(
    stroke="#94A3B8",
    fill="#94A3B8",
    opacity=0.45,
)

# Geometer view directions matching pcb-svg assembly projection:
_VIEWS: dict[Side, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "top": ((0.0, 0.0, 1.0), (-1.0, 0.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (1.0, 0.0, 0.0)),
}


@dataclass(frozen=True, slots=True)
class _ProjectedArc:
    start: PlacedPoint
    end: PlacedPoint
    center: PlacedPoint
    radius: float
    ccw: bool
    full_circle: bool


@dataclass(frozen=True, slots=True)
class _ProjectedLines:
    segments: tuple[tuple[PlacedPoint, PlacedPoint], ...]
    arcs: tuple[_ProjectedArc, ...]

    @property
    def is_empty(self) -> bool:
        return not self.segments and not self.arcs


def _identity_matrix() -> list[list[float]]:
    return [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _multiply_matrix(
    left: list[list[float]], right: list[list[float]]
) -> list[list[float]]:
    return [
        [sum(left[r][k] * right[k][c] for k in range(4)) for c in range(4)]
        for r in range(4)
    ]


def _translation_matrix(x: float, y: float, z: float) -> list[list[float]]:
    m = _identity_matrix()
    m[0][3] = x
    m[1][3] = y
    m[2][3] = z
    return m


def _rotation_matrix(
    angle_rad: float, axis: tuple[float, float, float]
) -> list[list[float]]:
    x, y, z = axis
    length = math.sqrt(x * x + y * y + z * z)
    if length <= 0.0:
        return _identity_matrix()
    x, y, z = x / length, y / length, z / length
    c = math.cos(angle_rad)
    s = math.sin(angle_rad)
    t = 1.0 - c
    return [
        [t * x * x + c, t * x * y - s * z, t * x * z + s * y, 0.0],
        [t * x * y + s * z, t * y * y + c, t * y * z - s * x, 0.0],
        [t * x * z - s * y, t * y * z + s * x, t * z * z + c, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _compose_step_transform(
    *,
    x_mm: float,
    y_mm: float,
    model_2d_rot_deg: float,
    rotx_deg: float,
    roty_deg: float,
    rotz_deg: float,
    is_bottom: bool,
) -> tuple[float, ...]:
    mats = [
        _translation_matrix(x_mm, y_mm, 0.0),
        _rotation_matrix(math.radians(model_2d_rot_deg), (0.0, 0.0, 1.0)),
        _rotation_matrix(math.pi, (1.0, 0.0, 0.0)) if is_bottom else _identity_matrix(),
        _rotation_matrix(math.radians(rotz_deg), (0.0, 0.0, 1.0)),
        _rotation_matrix(math.radians(roty_deg), (0.0, 1.0, 0.0)),
        _rotation_matrix(math.radians(rotx_deg), (1.0, 0.0, 0.0)),
    ]
    res = _identity_matrix()
    for mat in mats:
        res = _multiply_matrix(res, mat)
    return tuple(float(v) for row in res for v in row)


def _canonical_angle(value: float) -> float:
    angle = math.fmod(float(value), 360.0)
    if angle <= -180.0:
        angle += 360.0
    elif angle > 180.0:
        angle -= 360.0
    if math.isclose(angle, -180.0, abs_tol=1e-9):
        angle = 180.0
    if math.isclose(angle, 0.0, abs_tol=1e-9):
        angle = 0.0
    return round(angle, 6)


def _mils(nm: float) -> float:
    return round(float(nm) / _NM_PER_UNIT) / _UNITS_PER_MIL


def _component_rotation_deg(component: FabComponent) -> float:
    stated = component.rotation / 1000.0
    placement = component.placement
    turn = math.degrees(math.atan2(placement.b, placement.a))
    return stated + math.remainder(turn - stated, 360.0)


def _body_seen_from_side(body: FabBody, side: Side) -> bool:
    if body.projection in ("top", "bottom"):
        return body.projection == side
    return body.pose.side == side


def _local_hlr_mm_to_board_nm(
    lx_mm: float,
    ly_mm: float,
    *,
    origin_nm: PlacedPoint,
    comp_rot_deg: float,
    is_bottom: bool,
) -> PlacedPoint:
    """Map Geometer local HLR millimetres to board nanometres (+Y up).

    Matches ``altium_cruncher_pcb_assembly_svg_base._Placement.local_up_mm``
    inverted into Altium board coordinates.
    """
    theta = math.radians(90.0 + comp_rot_deg)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    ly_svg = ly_mm if is_bottom else -ly_mm
    dx_mm = lx_mm * cos_t + ly_svg * sin_t
    dy_mm = lx_mm * sin_t - ly_svg * cos_t
    return (origin_nm[0] + dx_mm * _MM_TO_NM, origin_nm[1] + dy_mm * _MM_TO_NM)


def _extract_mode_lines(
    geom: HlrProjectedGeometry, detail: AssemblyOutlineDetail
) -> _ProjectedLines:
    raw_segs = geom.detail_segments if detail == "detail" else geom.outline_segments
    raw_arcs = geom.detail_arcs if detail == "detail" else geom.outline_arcs
    segs = tuple(
        (a, b) for a, b in raw_segs if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-4
    )
    arcs = tuple(
        _ProjectedArc(
            start=a.start,
            end=a.end,
            center=a.center,
            radius=a.radius,
            ccw=a.ccw,
            full_circle=a.full_circle,
        )
        for a in raw_arcs
        if a.radius > 1e-4
    )
    return _ProjectedLines(segs, arcs)


def _flatten_hlr_beziers(
    beziers: object, steps: int = 12
) -> list[tuple[float, float, float, float]]:
    """Flatten Geometer C0 quadratic or cubic Bezier curves into line segments."""
    out: list[tuple[float, float, float, float]] = []
    for bz in cast(tuple[object, ...], beziers or ()):
        start = cast(tuple[float, float], getattr(bz, "start"))
        end = cast(tuple[float, float], getattr(bz, "end"))
        cps = cast(tuple[tuple[float, float], ...], getattr(bz, "control_points", ()))
        x0, y0 = float(start[0]), float(start[1])
        x1, y1 = float(end[0]), float(end[1])
        pts: list[tuple[float, float]] = [(x0, y0)]
        if len(cps) == 2:
            c1x, c1y = float(cps[0][0]), float(cps[0][1])
            c2x, c2y = float(cps[1][0]), float(cps[1][1])
            for k in range(1, steps):
                t = k / steps
                u = 1.0 - t
                px = (
                    u * u * u * x0
                    + 3.0 * u * u * t * c1x
                    + 3.0 * u * t * t * c2x
                    + t * t * t * x1
                )
                py = (
                    u * u * u * y0
                    + 3.0 * u * u * t * c1y
                    + 3.0 * u * t * t * c2y
                    + t * t * t * y1
                )
                pts.append((px, py))
        elif len(cps) == 1:
            c1x, c1y = float(cps[0][0]), float(cps[0][1])
            for k in range(1, steps):
                t = k / steps
                u = 1.0 - t
                px = u * u * x0 + 2.0 * u * t * c1x + t * t * x1
                py = u * u * y0 + 2.0 * u * t * c1y + t * t * y1
                pts.append((px, py))
        pts.append((x1, y1))
        for a, b in zip(pts, pts[1:], strict=False):
            out.append((a[0], a[1], b[0], b[1]))
    return out


def _dedupe_hlr_segments(
    segments: object, round_digits: int = 3
) -> tuple[tuple[PlacedPoint, PlacedPoint], ...]:
    deduped: list[tuple[PlacedPoint, PlacedPoint]] = []
    seen: set[tuple[PlacedPoint, PlacedPoint]] = set()
    for x1, y1, x2, y2 in cast(tuple[tuple[float, float, float, float], ...], segments):
        start = (round(float(x1), round_digits), round(float(y1), round_digits))
        end = (round(float(x2), round_digits), round(float(y2), round_digits))
        if start == end:
            continue
        key = (start, end) if start <= end else (end, start)
        if key not in seen:
            seen.add(key)
            deduped.append(key)
    return tuple(deduped)


def _dedupe_hlr_arcs(
    arcs: object, round_digits: int = 3
) -> tuple[HlrProjectedArc, ...]:
    deduped: list[HlrProjectedArc] = []
    seen: set[tuple[object, ...]] = set()
    for arc in cast(tuple[object, ...], arcs):
        start_raw = cast(tuple[float, float], getattr(arc, "start"))
        end_raw = cast(tuple[float, float], getattr(arc, "end"))
        center_raw = cast(tuple[float, float], getattr(arc, "center"))
        rounded = HlrProjectedArc(
            start=(
                round(float(start_raw[0]), round_digits),
                round(float(start_raw[1]), round_digits),
            ),
            end=(
                round(float(end_raw[0]), round_digits),
                round(float(end_raw[1]), round_digits),
            ),
            center=(
                round(float(center_raw[0]), round_digits),
                round(float(center_raw[1]), round_digits),
            ),
            radius=round(float(getattr(arc, "radius")), round_digits),
            extent_rad=float(getattr(arc, "extent_rad", 0.0)),
            ccw=bool(getattr(arc, "ccw")),
            full_circle=bool(getattr(arc, "full_circle")),
        )
        if rounded.full_circle:
            key: tuple[object, ...] = ("full", *rounded.center, rounded.radius)
        else:
            key = (
                "arc",
                *rounded.start,
                *rounded.end,
                *rounded.center,
                rounded.radius,
                round(rounded.extent_rad, max(round_digits, 3)),
                rounded.ccw,
            )
        if key not in seen:
            seen.add(key)
            deduped.append(rounded)
    return tuple(deduped)


def _collect_step_projection_requests(
    bodies_by_comp: dict[str | None, list[FabBody]],
    comp_by_id: dict[str, FabComponent],
    models: dict[str, FabModel],
    side: Side,
    detail: AssemblyOutlineDetail,
    detail_by_comp: Mapping[str, AssemblyOutlineDetail] | None,
) -> list[
    tuple[
        FabBody,
        FabModel,
        tuple[float, ...],
        tuple[float, ...],
        AssemblyOutlineDetail,
    ]
]:
    step_requests: list[
        tuple[
            FabBody,
            FabModel,
            tuple[float, ...],
            tuple[float, ...],
            AssemblyOutlineDetail,
        ]
    ] = []
    is_bottom = side == "bottom"
    for comp_id, body_list in bodies_by_comp.items():
        eff_detail = (
            detail_by_comp.get(comp_id, detail)
            if detail_by_comp is not None and comp_id is not None
            else detail
        )
        if eff_detail == "bounding_box":
            continue
        comp = comp_by_id.get(comp_id) if comp_id is not None else None
        for body in body_list:
            if body.kind != "generic" or not isinstance(body.model, str):
                continue
            model = models.get(body.model)
            if model is None:
                continue
            pose = body.pose
            model_x, model_y = _mils(pose.origin.x), _mils(pose.origin.y)
            if comp is None:
                offset_x = offset_y = 0.0
            else:
                cx = _mils(comp.placement.tx)
                cy = _mils(comp.placement.ty)
                rot = _component_rotation_deg(comp)
                dx, dy = model_x - cx, model_y - cy
                cr, sr = math.cos(math.radians(rot)), math.sin(math.radians(rot))
                offset_x = dx * cr + dy * sr
                offset_y = -dx * sr + dy * cr
            angles = (
                _canonical_angle(pose.rotation / 1000.0),
                _canonical_angle(pose.rotation_x / 1000.0),
                _canonical_angle(pose.rotation_y / 1000.0),
                _canonical_angle(pose.resolved_rotation_z / 1000.0),
            )
            pose_sig: tuple[float, ...] = (
                *angles,
                round(offset_x, 6),
                round(offset_y, 6),
                1.0 if is_bottom else 0.0,
            )
            transform = _compose_step_transform(
                x_mm=offset_x * _MIL_TO_MM,
                y_mm=offset_y * _MIL_TO_MM,
                model_2d_rot_deg=angles[0],
                rotx_deg=angles[1],
                roty_deg=angles[2],
                rotz_deg=angles[3],
                is_bottom=is_bottom,
            )
            step_requests.append((body, model, pose_sig, transform, eff_detail))
    return step_requests


def _project_pending_step_models(
    view: FabView,
    pending: list[tuple[str, tuple[float, ...]]],
    unique_inputs: dict[
        tuple[str, tuple[float, ...]], tuple[FabModel, tuple[float, ...]]
    ],
    geom_cache: dict[tuple[str, tuple[float, ...]], HlrProjectedGeometry],
    *,
    side: Side,
    total_unique: int,
    cached_count: int,
    hlr_cache: AssemblyHlrCache | None,
    progress: GeometerProgressCallback | None,
) -> int:
    try:
        import geometer as g
    except ImportError:
        return 0
    if progress is not None:
        plural = "" if total_unique == 1 else "s"
        progress(
            f"geometer ({side}): projecting {len(pending)} of {total_unique} "
            f"STEP model{plural} ({cached_count} cached)..."
        )
    direction, up = _VIEWS[side]
    projected_count = 0
    try:
        with g.GeometerClient() as client:
            for key in pending:
                model_hash, pose_sig = key
                model, transform = unique_inputs[key]
                try:
                    step_bytes = view.model_bytes(model.id)
                    req = g.ModelHlrProjectionRequestC0(
                        views=(g.HlrViewSpec(id=side, direction=direction, up=up),),
                        output_outline=True,
                        output_detail=True,
                        output_bbox=False,
                        model_transform=cast(
                            tuple[
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                                float,
                            ],
                            transform,
                        ),
                        round_digits=3,
                        projection_algorithm=g.HlrProjectionAlgorithm("fast"),
                        outline_algorithm=g.HlrOutlineAlgorithm("fast-mesh-shadow"),
                        curves=g.IllustrationCurveOptionsC0(
                            line_mode=g.IllustrationLineModeC0.ARCS,
                            arc_tolerance_mm=0.005,
                        ),
                    )
                    proj = client.model_hlr_projection_c0(step_bytes, req)
                    hlr_view = next(v for v in proj.views if v.id == side)
                    outline_segs = tuple(hlr_view.modes.outline.segments) + tuple(
                        _flatten_hlr_beziers(
                            getattr(hlr_view.modes.outline, "beziers", ())
                        )
                    )
                    detail_segs = tuple(hlr_view.modes.detail.segments) + tuple(
                        _flatten_hlr_beziers(
                            getattr(hlr_view.modes.detail, "beziers", ())
                        )
                    )
                    geom = HlrProjectedGeometry(
                        outline_segments=_dedupe_hlr_segments(outline_segs, 3),
                        outline_arcs=_dedupe_hlr_arcs(hlr_view.modes.outline.arcs, 3),
                        detail_segments=_dedupe_hlr_segments(detail_segs, 3),
                        detail_arcs=_dedupe_hlr_arcs(hlr_view.modes.detail.arcs, 3),
                    )
                    geom_cache[key] = geom
                    projected_count += 1
                    if hlr_cache is not None:
                        hlr_cache.store(model_hash, side, pose_sig, geom)
                except Exception:  # noqa: BLE001 - fall back to extruded/pad box
                    geom_cache[key] = HlrProjectedGeometry((), (), (), ())
    except Exception:  # noqa: BLE001 - graceful fallback if geometer unavailable
        pass
    return projected_count


def _project_step_models(
    view: FabView,
    bodies_by_comp: dict[str | None, list[FabBody]],
    comp_by_id: dict[str, FabComponent],
    side: Side,
    detail: AssemblyOutlineDetail,
    *,
    hlr_cache: AssemblyHlrCache | None = None,
    progress: GeometerProgressCallback | None = None,
    detail_by_comp: Mapping[str, AssemblyOutlineDetail] | None = None,
) -> dict[int, _ProjectedLines]:
    """Project all unique STEP (model, pose) combinations on ``side`` once via
    Geometer Fast HLR (reusing ``hlr_cache`` when provided), returning a map
    from ``id(body)`` to projected lines."""
    if detail_by_comp is None and detail == "bounding_box":
        return {}
    models: dict[str, FabModel] = {m.id: m for m in view.models()}
    if not models:
        return {}

    step_requests = _collect_step_projection_requests(
        bodies_by_comp, comp_by_id, models, side, detail, detail_by_comp
    )
    if not step_requests:
        return {}

    unique_order: list[tuple[str, tuple[float, ...]]] = []
    unique_inputs: dict[
        tuple[str, tuple[float, ...]], tuple[FabModel, tuple[float, ...]]
    ] = {}
    for _, model, pose_sig, transform, _ in step_requests:
        key = (model.sha256, pose_sig)
        if key not in unique_inputs:
            unique_order.append(key)
            unique_inputs[key] = (model, transform)

    started = time.perf_counter()
    geom_cache: dict[tuple[str, tuple[float, ...]], HlrProjectedGeometry] = {}
    pending: list[tuple[str, tuple[float, ...]]] = []
    for key in unique_order:
        model_hash, pose_sig = key
        cached = (
            hlr_cache.load(model_hash, side, pose_sig)
            if hlr_cache is not None
            else None
        )
        if cached is not None:
            geom_cache[key] = cached
        else:
            pending.append(key)

    total_unique = len(unique_order)
    cached_count = total_unique - len(pending)
    projected_count = (
        _project_pending_step_models(
            view,
            pending,
            unique_inputs,
            geom_cache,
            side=side,
            total_unique=total_unique,
            cached_count=cached_count,
            hlr_cache=hlr_cache,
            progress=progress,
        )
        if pending
        else 0
    )

    if progress is not None and total_unique > 0:
        elapsed = time.perf_counter() - started
        plural = "" if total_unique == 1 else "s"
        if projected_count > 0:
            progress(
                f"geometer ({side}): {total_unique} STEP model{plural} "
                f"({cached_count} cached, {projected_count} projected) in {elapsed:.2f} s"
            )
        elif cached_count > 0:
            progress(
                f"geometer ({side}): {total_unique} STEP model{plural} "
                f"({cached_count} cached) in {elapsed:.2f} s"
            )

    results: dict[int, _ProjectedLines] = {}
    for body, model, pose_sig, _, body_detail in step_requests:
        geom = geom_cache.get((model.sha256, pose_sig))
        results[id(body)] = (
            _extract_mode_lines(geom, body_detail)
            if geom is not None
            else _ProjectedLines((), ())
        )
    return results


def _placed_strokes_from_projected(
    projected: _ProjectedLines,
    *,
    origin_nm: PlacedPoint,
    comp_rot_deg: float,
    is_bottom: bool,
    stroke_width_nm: float,
    layer_name: str,
    layer_key: str,
    id_prefix: str,
) -> tuple[list[PlacedStroke], list[PlacedPoint]]:
    strokes: list[PlacedStroke] = []
    sample_points: list[PlacedPoint] = []
    idx = 0
    for (x1, y1), (x2, y2) in projected.segments:
        p0 = _local_hlr_mm_to_board_nm(
            x1, y1, origin_nm=origin_nm, comp_rot_deg=comp_rot_deg, is_bottom=is_bottom
        )
        p1 = _local_hlr_mm_to_board_nm(
            x2, y2, origin_nm=origin_nm, comp_rot_deg=comp_rot_deg, is_bottom=is_bottom
        )
        sample_points.extend((p0, p1))
        if math.dist(p0, p1) <= COINCIDENT_NM:
            continue
        strokes.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind="assembly_outline",
                id=f"{id_prefix}.s{idx}",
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
        idx += 1

    for arc in projected.arcs:
        center = _local_hlr_mm_to_board_nm(
            arc.center[0],
            arc.center[1],
            origin_nm=origin_nm,
            comp_rot_deg=comp_rot_deg,
            is_bottom=is_bottom,
        )
        radius_nm = arc.radius * _MM_TO_NM
        if radius_nm <= COINCIDENT_NM:
            continue
        # Bottom reflection reverses handedness.
        clockwise = arc.ccw if is_bottom else not arc.ccw
        if arc.full_circle or math.dist(arc.start, arc.end) <= 1e-4:
            p0 = (center[0] + radius_nm, center[1])
            p1 = (center[0] - radius_nm, center[1])
            sample_points.extend(
                (
                    p0,
                    p1,
                    (center[0], center[1] + radius_nm),
                    (center[0], center[1] - radius_nm),
                )
            )
            for s_pt, e_pt in ((p0, p1), (p1, p0)):
                strokes.append(
                    PlacedStroke(
                        layer=layer_name,
                        net=None,
                        kind="assembly_outline",
                        id=f"{id_prefix}.a{idx}",
                        source=None,
                        start=s_pt,
                        end=e_pt,
                        center=center,
                        clockwise=clockwise,
                        width=stroke_width_nm,
                        cap="round",
                        layer_key=layer_key,
                    )
                )
                idx += 1
        else:
            p0 = _local_hlr_mm_to_board_nm(
                arc.start[0],
                arc.start[1],
                origin_nm=origin_nm,
                comp_rot_deg=comp_rot_deg,
                is_bottom=is_bottom,
            )
            p1 = _local_hlr_mm_to_board_nm(
                arc.end[0],
                arc.end[1],
                origin_nm=origin_nm,
                comp_rot_deg=comp_rot_deg,
                is_bottom=is_bottom,
            )
            a0 = math.atan2(arc.start[1] - arc.center[1], arc.start[0] - arc.center[0])
            a1 = math.atan2(arc.end[1] - arc.center[1], arc.end[0] - arc.center[0])
            sweep = a1 - a0
            if arc.ccw:
                while sweep <= 0.0:
                    sweep += 2.0 * math.pi
            else:
                while sweep >= 0.0:
                    sweep -= 2.0 * math.pi
            mid_ang = a0 + 0.5 * sweep
            p_mid = _local_hlr_mm_to_board_nm(
                arc.center[0] + arc.radius * math.cos(mid_ang),
                arc.center[1] + arc.radius * math.sin(mid_ang),
                origin_nm=origin_nm,
                comp_rot_deg=comp_rot_deg,
                is_bottom=is_bottom,
            )
            sample_points.extend((p0, p_mid, p1))
            if math.dist(p0, p1) <= COINCIDENT_NM:
                continue
            strokes.append(
                PlacedStroke(
                    layer=layer_name,
                    net=None,
                    kind="assembly_outline",
                    id=f"{id_prefix}.a{idx}",
                    source=None,
                    start=p0,
                    end=p1,
                    center=center,
                    clockwise=clockwise,
                    width=stroke_width_nm,
                    cap="round",
                    layer_key=layer_key,
                )
            )
            idx += 1
    return strokes, sample_points


def _region_strokes(
    region: GeomPlanarRegion,
    *,
    include_holes: bool,
    stroke_width_nm: float,
    layer_name: str,
    layer_key: str,
    id_prefix: str,
) -> tuple[list[PlacedStroke], list[PlacedPoint]]:
    try:
        placed = shape_from_geometry(region, GeomAffine2D.identity())
    except Exception:  # noqa: BLE001
        return [], []

    strokes: list[PlacedStroke] = []
    pts: list[PlacedPoint] = []
    idx = 0
    for edge in edge_strokes(placed, stroke_width_nm):
        strokes.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind="assembly_outline",
                id=f"{id_prefix}.r{idx}",
                source=None,
                start=edge.start,
                end=edge.end,
                center=edge.center,
                clockwise=edge.clockwise,
                width=stroke_width_nm,
                cap="round",
                layer_key=layer_key,
            )
        )
        pts.extend((edge.start, edge.end))
        idx += 1

    if include_holes and isinstance(placed, PlacedOutline):
        for h_idx, hole_pieces in enumerate(placed.holes):
            for edge in edge_strokes(
                PlacedOutline(pieces=hole_pieces), stroke_width_nm
            ):
                strokes.append(
                    PlacedStroke(
                        layer=layer_name,
                        net=None,
                        kind="assembly_outline",
                        id=f"{id_prefix}.h{h_idx}.{idx}",
                        source=None,
                        start=edge.start,
                        end=edge.end,
                        center=edge.center,
                        clockwise=edge.clockwise,
                        width=stroke_width_nm,
                        cap="round",
                        layer_key=layer_key,
                    )
                )
                idx += 1
    return strokes, pts


def _shape_bounds(shape: PlacedShape) -> tuple[float, float, float, float]:
    if isinstance(shape, PlacedDisk):
        cx, cy = shape.center
        return (
            cx - shape.radius,
            cy - shape.radius,
            cx + shape.radius,
            cy + shape.radius,
        )
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        return (
            min(shape.start[0], shape.end[0]) - r,
            min(shape.start[1], shape.end[1]) - r,
            max(shape.start[0], shape.end[0]) + r,
            max(shape.start[1], shape.end[1]) + r,
        )
    if isinstance(shape, PlacedRect):
        xs = [c[0] for c in shape.corners]
        ys = [c[1] for c in shape.corners]
        return (min(xs), min(ys), max(xs), max(ys))
    assert isinstance(shape, PlacedOutline)
    xs: list[float] = []
    ys: list[float] = []
    for piece in shape.pieces:
        if isinstance(piece, PlacedArc):
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                pt = piece.point_at(frac)
                xs.append(pt[0])
                ys.append(pt[1])
        else:
            xs.append(piece[0])
            ys.append(piece[1])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class _ComponentPadFallback:
    bounds: tuple[float, float, float, float]
    single_pad_shape: PlacedShape | None


def _collect_hole_shapes(view: FabView) -> dict[str, PlacedShape]:
    hole_shapes: dict[str, PlacedShape] = {}
    for hole in view.holes():
        placement = (
            hole.placement
            if isinstance(hole.placement, GeomAffine2D)
            else GeomAffine2D.identity()
        )
        try:
            shape = shape_from_geometry(hole.shape, placement)
        except Exception:  # noqa: BLE001
            continue
        hole_shapes[hole.id] = shape
        if not isinstance(hole.source, type(UNSET)) and hole.source:
            hole_shapes[hole.source] = shape
    return hole_shapes


def _pad_fallbacks_by_component(
    view: FabView, side: Side
) -> dict[str, _ComponentPadFallback]:
    copper_key = "TOP" if side == "top" else "BOTTOM"
    comps = [c for c in view.placements() if c.side == side]
    comp_ids = {c.id: c.id for c in comps}
    lands_by_owner: dict[str, PlacedLand] = {}
    copper_by_comp: dict[str, list[PlacedShape]] = {}
    for item in layer_items(view, copper_key, comp_ids).items:
        if isinstance(item, PlacedLand):
            if item.id:
                lands_by_owner.setdefault(item.id, item)
            if item.component:
                copper_by_comp.setdefault(item.component, []).append(item.shape)

    hole_shapes = _collect_hole_shapes(view)
    result: dict[str, _ComponentPadFallback] = {}
    for comp in comps:
        comp_copper = list(copper_by_comp.get(comp.id, ()))
        has_comp_copper = bool(comp_copper)
        comp_holes: list[PlacedShape] = []
        seen_owners: set[str] = set()
        for pin in comp.pins:
            owner_id = pin.owner if isinstance(pin.owner, str) else None
            if owner_id is None or owner_id in seen_owners:
                continue
            seen_owners.add(owner_id)
            if not has_comp_copper and owner_id in lands_by_owner:
                comp_copper.append(lands_by_owner[owner_id].shape)
            elif owner_id in hole_shapes:
                comp_holes.append(hole_shapes[owner_id])

        all_shapes = [*comp_copper, *comp_holes]
        if not all_shapes:
            continue
        blist = [_shape_bounds(s) for s in all_shapes]
        merged_bounds = (
            min(b[0] for b in blist),
            min(b[1] for b in blist),
            max(b[2] for b in blist),
            max(b[3] for b in blist),
        )
        single_shape: PlacedShape | None = None
        if len(comp_copper) == 1:
            single_shape = comp_copper[0]
        elif not comp_copper and len(comp_holes) == 1:
            single_shape = comp_holes[0]

        result[comp.id] = _ComponentPadFallback(
            bounds=merged_bounds,
            single_pad_shape=single_shape,
        )
    return result


def _shape_outline_strokes(
    shape: PlacedShape,
    *,
    stroke_width_nm: float,
    layer_name: str,
    layer_key: str,
    id_prefix: str,
) -> tuple[list[PlacedStroke], list[PlacedPoint]]:
    strokes: list[PlacedStroke] = []
    pts: list[PlacedPoint] = []
    for idx, edge in enumerate(edge_strokes(shape, stroke_width_nm)):
        strokes.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind="assembly_pad_shape",
                id=f"{id_prefix}.ps{idx}",
                source=None,
                start=edge.start,
                end=edge.end,
                center=edge.center,
                clockwise=edge.clockwise,
                width=stroke_width_nm,
                cap="round",
                layer_key=layer_key,
            )
        )
        pts.extend((edge.start, edge.end))
    poly = shape_to_polygon(shape)
    if poly is not None:
        pts = [(float(x), float(y)) for x, y in poly.exterior.coords]
    return strokes, pts


def _rect_strokes(
    bounds: tuple[float, float, float, float],
    *,
    stroke_width_nm: float,
    layer_name: str,
    layer_key: str,
    id_prefix: str,
) -> list[PlacedStroke]:
    x0, y0, x1, y1 = bounds
    if x1 - x0 < 100_000.0:
        cx = 0.5 * (x0 + x1)
        x0, x1 = cx - 80_000.0, cx + 80_000.0
    if y1 - y0 < 100_000.0:
        cy = 0.5 * (y0 + y1)
        y0, y1 = cy - 80_000.0, cy + 80_000.0
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    out: list[PlacedStroke] = []
    for idx in range(4):
        p0, p1 = corners[idx], corners[(idx + 1) % 4]
        out.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind="assembly_pad_box",
                id=f"{id_prefix}.b{idx}",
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
    return out


def _outline_visible(
    comp: FabComponent,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    allow_dnp: bool = False,
    collector: VirtualDiagnosticCollector | None = None,
) -> bool:
    ov = lookup_designator_override(options.assembly_outlines.overrides, comp)
    return resolve_component_visibility(
        comp,
        "assembly_outline",
        options.visibility,
        override=(ov.enabled if ov is not None else None),
        visibility_mode=options.assembly_outlines.visibility_mode,
        view=view,
        allow_dnp=allow_dnp,
        parameter_source=options.parameter_source,
        collector=collector,
    )


def _designator_visible(
    comp: FabComponent,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    allow_dnp: bool = False,
    collector: VirtualDiagnosticCollector | None = None,
) -> bool:
    ov = lookup_designator_override(options.assembly_designators.overrides, comp)
    return resolve_component_visibility(
        comp,
        "assembly_designator",
        options.visibility,
        override=ov,
        visibility_mode=options.assembly_designators.visibility_mode,
        view=view,
        allow_dnp=allow_dnp,
        parameter_source=options.parameter_source,
        collector=collector,
    )


def _effective_outline_detail(
    comp: FabComponent,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> AssemblyOutlineDetail:
    ov = lookup_designator_override(options.assembly_outlines.overrides, comp)
    return resolve_assembly_outline_detail(
        comp,
        options.visibility,
        options.assembly_outlines.detail,
        override_detail=(ov.detail if ov is not None else None),
        view=view,
        parameter_source=options.parameter_source,
        collector=collector,
    )


def _build_component_outline_strokes(
    comp: FabComponent,
    c_detail: AssemblyOutlineDetail,
    bodies: list[FabBody],
    step_projected: dict[int, _ProjectedLines],
    fallback: _ComponentPadFallback | None,
    *,
    is_bottom: bool,
    outline_stroke_nm: float,
    detail_stroke_nm: float,
    layer_name: str,
    layer_key: str,
) -> tuple[list[PlacedStroke], list[PlacedPoint]]:
    stroke_w = detail_stroke_nm if c_detail == "detail" else outline_stroke_nm
    c_strokes: list[PlacedStroke] = []
    c_points: list[PlacedPoint] = []
    if c_detail != "bounding_box":
        origin_nm = (float(comp.placement.tx), float(comp.placement.ty))
        rot_deg = _component_rotation_deg(comp)
        for b_idx, body in enumerate(bodies):
            if body.kind == "generic" and isinstance(body.model, str):
                proj = step_projected.get(id(body))
                if proj is not None and not proj.is_empty:
                    st, pts = _placed_strokes_from_projected(
                        proj,
                        origin_nm=origin_nm,
                        comp_rot_deg=rot_deg,
                        is_bottom=is_bottom,
                        stroke_width_nm=stroke_w,
                        layer_name=layer_name,
                        layer_key=layer_key,
                        id_prefix=f"assy.{comp.id}.step{b_idx}",
                    )
                    c_strokes.extend(st)
                    c_points.extend(pts)
                    continue
            if isinstance(body.outline, GeomPlanarRegion):
                st, pts = _region_strokes(
                    body.outline,
                    include_holes=(c_detail == "detail"),
                    stroke_width_nm=stroke_w,
                    layer_name=layer_name,
                    layer_key=layer_key,
                    id_prefix=f"assy.{comp.id}.ext{b_idx}",
                )
                c_strokes.extend(st)
                c_points.extend(pts)

    if not c_strokes and fallback is not None:
        if c_detail != "bounding_box" and fallback.single_pad_shape is not None:
            return _shape_outline_strokes(
                fallback.single_pad_shape,
                stroke_width_nm=outline_stroke_nm,
                layer_name=layer_name,
                layer_key=layer_key,
                id_prefix=f"assy.{comp.id}",
            )
        b = fallback.bounds
        c_strokes = _rect_strokes(
            b,
            stroke_width_nm=outline_stroke_nm,
            layer_name=layer_name,
            layer_key=layer_key,
            id_prefix=f"assy.{comp.id}",
        )
        c_points = [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]
    return c_strokes, c_points


def _collect_side_outlines(
    view: FabView,
    side: Side,
    options: VirtualLayerOptions,
    *,
    outline_collector: VirtualDiagnosticCollector | None = None,
) -> tuple[
    list[PlacedStroke],
    dict[str, list[PlacedStroke]],
    dict[str, list[PlacedPoint]],
    dict[str, _ComponentPadFallback],
]:
    """Build outline strokes for all visible components on ``side``.

    Strokes are always stamped with the canonical ``ASSEMBLY_OUTLINES_*``
    layer name and key so designator callers never pollute the shared cache.
    """
    outline_spec = VIRTUAL_LAYER_SPECS[
        "ASSEMBLY_OUTLINES_TOP" if side == "top" else "ASSEMBLY_OUTLINES_BOTTOM"
    ]
    layer_name = outline_spec.name
    layer_key = outline_spec.key
    ao_cfg = options.assembly_outlines
    default_detail = ao_cfg.detail
    outline_stroke_nm = max(0.01, float(ao_cfg.stroke_width_mm)) * _MM_TO_NM
    detail_stroke_nm = max(0.01, float(ao_cfg.detail_stroke_width_mm)) * _MM_TO_NM
    allow_dnp = options.dnp_mode == "crossout"

    comps = [
        c
        for c in view.placements()
        if c.side == side
        and (allow_dnp or is_component_fitted_for_assembly(c, view, options.visibility))
        and (
            _outline_visible(
                c, options, view=view, allow_dnp=allow_dnp, collector=outline_collector
            )
            or _designator_visible(c, options, view=view, allow_dnp=allow_dnp)
        )
    ]
    comp_details: dict[str, AssemblyOutlineDetail] = {
        c.id: _effective_outline_detail(
            c, options, view=view, collector=outline_collector
        )
        for c in comps
    }
    visible_sig = tuple((c.id, comp_details[c.id]) for c in comps)
    cache_key = (
        f"_virtual_assembly_outlines:{side}",
        options.dnp_mode,
        options.parameter_source,
        visible_sig,
        outline_stroke_nm,
        detail_stroke_nm,
    )
    parts = getattr(view, "_parts", None)
    if isinstance(parts, dict) and cache_key in parts:
        return cast(
            tuple[
                list[PlacedStroke],
                dict[str, list[PlacedStroke]],
                dict[str, list[PlacedPoint]],
                dict[str, _ComponentPadFallback],
            ],
            parts[cache_key],
        )

    comp_by_id = {c.id: c for c in comps}
    pad_fallbacks = _pad_fallbacks_by_component(view, side)
    bodies_by_comp: dict[str | None, list[FabBody]] = {}
    for body in view.bodies():
        if not _body_seen_from_side(body, side):
            continue
        owner_id = body.component if isinstance(body.component, str) else None
        if owner_id is not None and owner_id not in comp_by_id:
            continue
        bodies_by_comp.setdefault(owner_id, []).append(body)

    step_projected = _project_step_models(
        view,
        bodies_by_comp,
        comp_by_id,
        side,
        default_detail,
        hlr_cache=options.hlr_cache,
        progress=options.progress,
        detail_by_comp=comp_details,
    )

    all_strokes: list[PlacedStroke] = []
    comp_strokes: dict[str, list[PlacedStroke]] = {}
    comp_points: dict[str, list[PlacedPoint]] = {}
    is_bottom = side == "bottom"
    for comp in comps:
        c_strokes, c_points = _build_component_outline_strokes(
            comp,
            comp_details[comp.id],
            bodies_by_comp.get(comp.id, []),
            step_projected,
            pad_fallbacks.get(comp.id),
            is_bottom=is_bottom,
            outline_stroke_nm=outline_stroke_nm,
            detail_stroke_nm=detail_stroke_nm,
            layer_name=layer_name,
            layer_key=layer_key,
        )
        if c_strokes:
            all_strokes.extend(c_strokes)
            comp_strokes[comp.id] = c_strokes
            comp_points[comp.id] = c_points

    result = (all_strokes, comp_strokes, comp_points, pad_fallbacks)
    if isinstance(parts, dict):
        parts[cache_key] = result
    return result


def _normalize_axis(angle_deg: float) -> float:
    norm = (float(angle_deg) + 90.0) % 180.0 - 90.0
    return 0.0 if abs(norm) <= 1e-9 else norm


def _stroke_lines_for_polygonize(strokes: list[PlacedStroke]) -> list[LineString]:
    """Convert straight and circular-arc outline strokes into closed-topology chords."""
    lines: list[LineString] = []
    for s in strokes:
        if s.center is None:
            if math.dist(s.start, s.end) > COINCIDENT_NM:
                lines.append(LineString([s.start, s.end]))
            continue
        cx, cy = s.center
        radius = math.hypot(s.start[0] - cx, s.start[1] - cy)
        if radius <= COINCIDENT_NM:
            continue
        a0 = math.atan2(s.start[1] - cy, s.start[0] - cx)
        if math.dist(s.start, s.end) <= COINCIDENT_NM:
            sweep = -2.0 * math.pi if s.clockwise else 2.0 * math.pi
        else:
            a1 = math.atan2(s.end[1] - cy, s.end[0] - cx)
            sweep = a1 - a0
            if s.clockwise:
                while sweep >= 0.0:
                    sweep -= 2.0 * math.pi
            else:
                while sweep <= 0.0:
                    sweep += 2.0 * math.pi
        n_seg = max(6, math.ceil(abs(sweep) / (math.pi / 16.0)))
        pts: list[PlacedPoint] = [
            (
                cx + radius * math.cos(a0 + sweep * k / n_seg),
                cy + radius * math.sin(a0 + sweep * k / n_seg),
            )
            for k in range(n_seg + 1)
        ]
        pts[0] = s.start
        pts[-1] = s.end
        if len(pts) >= 2:
            lines.append(LineString(pts))
    return lines


def _component_annotation_region(
    strokes: list[PlacedStroke],
    points: list[PlacedPoint],
    pad_fallback: _ComponentPadFallback | None,
) -> Polygon | None:
    """Derive a clean annotation polygon for fitting a component's designator."""
    if strokes:
        if (
            pad_fallback is not None
            and pad_fallback.single_pad_shape is not None
            and all(s.kind == "assembly_pad_shape" for s in strokes)
        ):
            pad_poly = shape_to_polygon(pad_fallback.single_pad_shape)
            if pad_poly is not None and pad_poly.area > 0.0:
                return pad_poly
        lines = _stroke_lines_for_polygonize(strokes)
        if lines:
            polys = list(polygonize(unary_union(lines)))
            if polys:
                merged = unary_union(polys)
                if isinstance(merged, Polygon) and merged.area > 0.0:
                    return merged
                geoms = [
                    g for g in getattr(merged, "geoms", ()) if isinstance(g, Polygon)
                ]
                if geoms:
                    return max(geoms, key=lambda p: p.area)
    if len(points) >= 3:
        hull = MultiPoint(points).convex_hull
        if isinstance(hull, Polygon) and hull.area > 0.0:
            return hull
    if pad_fallback is not None:
        if pad_fallback.single_pad_shape is not None:
            pad_poly = shape_to_polygon(pad_fallback.single_pad_shape)
            if pad_poly is not None and pad_poly.area > 0.0:
                return pad_poly
        x0, y0, x1, y1 = pad_fallback.bounds
        if x1 > x0 and y1 > y0:
            return box(x0, y0, x1, y1)
    return None


_OBLIQUE_ANGLE_TOL_DEG = 0.5
_DEFAULT_OBLIQUE_MIN_ASPECT_RATIO = 1.2


def _resolve_designator_rotations(
    region: Polygon,
    comp_rot_deg: float,
    oblique_min_aspect_ratio: float = _DEFAULT_OBLIQUE_MIN_ASPECT_RATIO,
) -> tuple[float, ...]:
    """Choose candidate text axis angles for ``region`` placed at ``comp_rot_deg``.

    Oblique components whose local-frame aspect ratio ``long / short`` is below
    ``oblique_min_aspect_ratio`` (squarish parts such as QFPs/BGAs/QFNs at 45 deg)
    orient orthogonally ``(0.0, -90.0)`` so the horizontal tie-breaker keeps them
    readable at ``0.0`` deg. Elongated oblique parts (e.g. 0805/0603 passives)
    rotate along their component axes.
    """
    primary = _normalize_axis(comp_rot_deg)
    secondary = _normalize_axis(primary + 90.0)
    is_oblique = (
        abs(primary) > _OBLIQUE_ANGLE_TOL_DEG
        and abs(abs(primary) - 90.0) > _OBLIQUE_ANGLE_TOL_DEG
    )
    threshold = (
        max(1.0, float(oblique_min_aspect_ratio))
        if math.isfinite(oblique_min_aspect_ratio)
        else _DEFAULT_OBLIQUE_MIN_ASPECT_RATIO
    )
    if is_oblique and threshold > 1.0:
        local = affinity.rotate(region, -primary, origin=(0.0, 0.0))
        lx0, ly0, lx1, ly1 = local.bounds
        w = lx1 - lx0
        h = ly1 - ly0
        short_side = min(w, h)
        if short_side > 1e-6 and (max(w, h) / short_side) < threshold:
            return (0.0, -90.0)
    return (primary,) if abs(primary - secondary) <= 1e-6 else (primary, secondary)


def _fit_designator_in_region(
    region: Polygon,
    aspect: float,
    rotations_deg: tuple[float, ...],
    *,
    min_height_nm: float = _MIN_DESIGNATOR_HEIGHT_NM,
    max_height_nm: float = _MAX_DESIGNATOR_HEIGHT_NM,
    fill_ratio: float = _DESIGNATOR_FILL_RATIO,
) -> tuple[PlacedPoint, float, float] | None:
    """Find the largest centered text box of ``aspect`` fitting inside ``region``."""
    rmin_x, rmin_y, rmax_x, rmax_y = region.bounds
    min_dim = min(rmax_x - rmin_x, rmax_y - rmin_y)
    wall_inset = min(60_000.0, 0.08 * min_dim)
    inset = region.buffer(-wall_inset) if wall_inset > 0.0 else region
    parts: list[Polygon] = []
    if not inset.is_empty:
        if isinstance(inset, Polygon) and inset.area > 0.0:
            parts = [inset]
        else:
            parts = [
                g
                for g in getattr(inset, "geoms", ())
                if isinstance(g, Polygon) and g.area > 0.0
            ]
    target = inset if parts else region
    if not parts:
        parts = [region]

    min_x, min_y, max_x, max_y = target.bounds
    span = math.hypot(max_x - min_x, max_y - min_y)
    if span <= 0.0:
        return None

    covered = prep(target)
    candidates: list[PlacedPoint] = []

    def _add_candidate(pt: Point) -> None:
        if not covered.covers(pt):
            return
        xy = (float(pt.x), float(pt.y))
        if all(math.dist(xy, existing) > 100.0 for existing in candidates):
            candidates.append(xy)

    middle = (0.5 * (min_x + max_x), 0.5 * (min_y + max_y))
    _add_candidate(target.centroid)
    _add_candidate(Point(*middle))
    _add_candidate(target.representative_point())
    for part in sorted(parts, key=lambda p: (*p.bounds, p.area)):
        _add_candidate(part.centroid)
        px0, py0, px1, py1 = part.bounds
        _add_candidate(Point(0.5 * (px0 + px1), 0.5 * (py0 + py1)))
        _add_candidate(part.representative_point())
    for ix in range(1, 4):
        cx = min_x + (max_x - min_x) * ix / 4.0
        for iy in range(1, 4):
            cy = min_y + (max_y - min_y) * iy / 4.0
            _add_candidate(Point(cx, cy))
    try:
        from shapely.ops import polylabel

        largest_part = max(parts, key=lambda p: p.area)
        _add_candidate(polylabel(largest_part, tolerance=max(min_dim * 0.02, 5_000.0)))
    except Exception:  # noqa: BLE001
        pass

    def _box_fits(
        cand: PlacedPoint,
        box_h: float,
        cosine: float,
        sine: float,
    ) -> bool:
        hw = 0.5 * box_h * aspect
        hh = 0.5 * box_h
        cx_c, cy_c = cand
        rect = Polygon(
            [
                (px * cosine - py * sine + cx_c, px * sine + py * cosine + cy_c)
                for px, py in (
                    (hw, -hh),
                    (hw, hh),
                    (-hw, hh),
                    (-hw, -hh),
                )
            ]
        )
        return bool(covered.covers(rect))

    best: tuple[PlacedPoint, float, float] | None = None
    for rot in rotations_deg:
        rad = math.radians(rot)
        cosine = math.cos(rad)
        sine = math.sin(rad)
        raw_best = 0.0
        center_best: PlacedPoint | None = None
        for cand in candidates:
            lo = 0.0
            hi = span
            for _ in range(14):
                mid = 0.5 * (lo + hi)
                if _box_fits(cand, mid, cosine, sine):
                    lo = mid
                else:
                    hi = mid
            if lo > raw_best:
                raw_best = lo
                center_best = cand
        if center_best is None:
            continue
        height = min(raw_best * fill_ratio, max_height_nm)
        if height < raw_best * fill_ratio - 1.0:
            # When max_height_nm caps the font, re-center to the candidate nearest
            # the region's bounding midpoint where the capped box still fits.
            capped_raw = height / max(fill_ratio, 0.05)
            for cand in sorted(candidates, key=lambda pt: math.dist(pt, middle)):
                if _box_fits(cand, capped_raw, cosine, sine):
                    center_best = cand
                    break
        if height >= min_height_nm and (
            best is None
            or height > best[1] + 1_000.0
            or (abs(height - best[1]) <= 1_000.0 and abs(rot) < abs(best[2]) - 1e-6)
        ):
            best = (center_best, height, rot)
    return best


@dataclass(frozen=True, slots=True)
class FittedDesignator:
    """One fitted component designator placement in board nanometres."""

    component_id: str
    ref: str
    center_nm: PlacedPoint
    height_nm: float
    angle_deg: float
    mirror_x: bool
    is_dnp: bool = False


def _dnp_crossout_strokes(
    strokes: list[PlacedStroke],
    points: list[PlacedPoint],
    pad_fallback: _ComponentPadFallback | None,
    *,
    stroke_width_nm: float | None,
    min_auto_stroke_width_nm: float,
    layer_name: str,
    layer_key: str,
    id_prefix: str,
) -> list[PlacedStroke]:
    """Build a crisp diagonal ``X`` across a DNP component's oriented outline box."""
    region = _component_annotation_region(strokes, points, pad_fallback)
    diagonals: list[tuple[PlacedPoint, PlacedPoint]] = []
    min_dim = 0.0
    if region is not None:
        mrr = region.minimum_rotated_rectangle
        if isinstance(mrr, Polygon) and len(mrr.exterior.coords) >= 4:
            coords = [(float(x), float(y)) for x, y in list(mrr.exterior.coords)[:4]]
            diagonals = [(coords[0], coords[2]), (coords[1], coords[3])]
            min_dim = min(
                math.dist(coords[0], coords[1]), math.dist(coords[1], coords[2])
            )
        else:
            x0, y0, x1, y1 = region.bounds
            diagonals = [((x0, y0), (x1, y1)), ((x0, y1), (x1, y0))]
            min_dim = min(x1 - x0, y1 - y0)
    elif points:
        xs = [pt[0] for pt in points]
        ys = [pt[1] for pt in points]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        diagonals = [((x0, y0), (x1, y1)), ((x0, y1), (x1, y0))]
        min_dim = min(x1 - x0, y1 - y0)

    if stroke_width_nm is not None:
        eff_width_nm = max(10_000.0, float(stroke_width_nm))
    else:
        # Auto-scale proportionally to component footprint so tiny passives stay
        # clean while connectors and ICs get a bold, unmistakable X.
        eff_width_nm = min(
            max(min_dim * 0.06, min_auto_stroke_width_nm),
            350_000.0,
        )

    out: list[PlacedStroke] = []
    for idx, (p0, p1) in enumerate(diagonals):
        if math.dist(p0, p1) <= COINCIDENT_NM:
            continue
        out.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind="assembly_dnp_crossout",
                id=f"{id_prefix}.x{idx}",
                source=None,
                start=p0,
                end=p1,
                center=None,
                clockwise=False,
                width=eff_width_nm,
                cap="round",
                layer_key=layer_key,
            )
        )
    return out


def build_assembly_outlines_layer(
    view: FabView,
    side: Side,
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``ASSEMBLY_OUTLINES_TOP`` or ``ASSEMBLY_OUTLINES_BOTTOM``."""
    key = "ASSEMBLY_OUTLINES_TOP" if side == "top" else "ASSEMBLY_OUTLINES_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)
    allow_dnp = options.dnp_mode == "crossout"
    ao_cfg = options.assembly_outlines
    outline_stroke_nm = max(0.01, float(ao_cfg.stroke_width_mm)) * _MM_TO_NM
    explicit_crossout_nm = (
        max(0.01, float(ao_cfg.dnp_crossout_stroke_width_mm)) * _MM_TO_NM
        if ao_cfg.dnp_crossout_stroke_width_mm is not None
        else None
    )
    min_auto_crossout_nm = max(outline_stroke_nm * 1.25, 150_000.0)
    collector = VirtualDiagnosticCollector()
    _, comp_strokes, comp_points, pad_fallbacks = _collect_side_outlines(
        view, side, options, outline_collector=collector
    )
    visible_strokes: list[PlacedStroke] = []
    styles: dict[str, VirtualItemStyle] = {}
    owners: dict[str, str] = {}
    for comp in view.placements():
        if comp.side != side:
            continue
        is_fitted = is_component_fitted_for_assembly(comp, view, options.visibility)
        if not is_fitted and not allow_dnp:
            continue
        if not _outline_visible(
            comp, options, view=view, allow_dnp=allow_dnp, collector=collector
        ):
            continue
        strokes = comp_strokes.get(comp.id)
        if strokes:
            for stroke in strokes:
                visible_strokes.append(stroke)
                owners[stroke.id] = comp.id
                if not is_fitted:
                    styles[stroke.id] = _DNP_OUTLINE_STYLE
            if not is_fitted:
                for cross in _dnp_crossout_strokes(
                    strokes,
                    comp_points.get(comp.id, []),
                    pad_fallbacks.get(comp.id),
                    stroke_width_nm=explicit_crossout_nm,
                    min_auto_stroke_width_nm=min_auto_crossout_nm,
                    layer_name=spec.name,
                    layer_key=spec.key,
                    id_prefix=f"assy.{comp.id}.dnp",
                ):
                    visible_strokes.append(cross)
                    owners[cross.id] = comp.id
                    styles[cross.id] = _DNP_CROSSOUT_STYLE
    return VirtualLayerResult(
        key=spec.key,
        layer=layer,
        placed=tuple(visible_strokes),
        styles=styles,
        color_mode="shaded" if styles else "monochrome",
        owners=owners,
        diagnostics=collector.to_tuple(),
    )


def fit_assembly_designators(
    view: FabView,
    side: Side,
    options: VirtualLayerOptions,
    *,
    collector: VirtualDiagnosticCollector | None = None,
) -> tuple[FittedDesignator, ...]:
    """Compute fitted designator placements for all visible components on ``side``."""
    _, comp_strokes, comp_points, pad_fallbacks = _collect_side_outlines(
        view, side, options
    )
    allow_dnp = options.dnp_mode == "crossout"

    ad_cfg = options.assembly_designators
    min_h_nm = max(0.0, float(ad_cfg.min_font_size_mm)) * _MM_TO_NM
    max_h_nm = max(min_h_nm, float(ad_cfg.max_font_size_mm) * _MM_TO_NM)
    fill_ratio = max(0.05, min(1.0, float(ad_cfg.fill_ratio)))

    placements_out: list[FittedDesignator] = []
    for comp in view.placements():
        if comp.side != side:
            continue
        is_fitted = is_component_fitted_for_assembly(comp, view, options.visibility)
        if not is_fitted and not allow_dnp:
            continue
        if not _designator_visible(
            comp, options, view=view, allow_dnp=allow_dnp, collector=collector
        ):
            continue
        ref = (
            comp.output_designator
            if isinstance(comp.output_designator, str) and comp.output_designator
            else comp.designator
        ).strip()
        if not ref:
            continue
        region = _component_annotation_region(
            comp_strokes.get(comp.id, []),
            comp_points.get(comp.id, []),
            pad_fallbacks.get(comp.id),
        )
        if region is None:
            continue

        aspect = measure_text_aspect(
            ref,
            font_mode=options.font_mode,
            stroke_font=options.stroke_font,
            font_family=options.font_family,
            font_bold=options.font_bold,
        )
        rotations = _resolve_designator_rotations(
            region,
            _component_rotation_deg(comp),
            ad_cfg.oblique_min_aspect_ratio,
        )
        fitted = _fit_designator_in_region(
            region,
            aspect,
            rotations,
            min_height_nm=min_h_nm,
            max_height_nm=max_h_nm,
            fill_ratio=fill_ratio,
        )
        if fitted is None:
            continue
        center, height, angle = fitted
        placements_out.append(
            FittedDesignator(
                component_id=comp.id,
                ref=ref,
                center_nm=center,
                height_nm=height,
                angle_deg=angle,
                mirror_x=(side == "bottom"),
                is_dnp=(not is_fitted),
            )
        )
    return tuple(placements_out)


def build_assembly_designators_layer(
    view: FabView,
    side: Side,
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``ASSEMBLY_DESIGNATORS_TOP`` or ``ASSEMBLY_DESIGNATORS_BOTTOM``."""
    key = "ASSEMBLY_DESIGNATORS_TOP" if side == "top" else "ASSEMBLY_DESIGNATORS_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)

    items: list[PlacedItem] = []
    styles: dict[str, VirtualItemStyle] = {}
    owners: dict[str, str] = {}
    collector = VirtualDiagnosticCollector()
    for fitted in fit_assembly_designators(view, side, options, collector=collector):
        rendered = centered_text_items(
            fitted.ref,
            fitted.center_nm,
            fitted.height_nm,
            angle_deg=fitted.angle_deg,
            mirror_x=fitted.mirror_x,
            font_mode=options.font_mode,
            stroke_font=options.stroke_font,
            font_family=options.font_family,
            font_bold=options.font_bold,
            layer_name=spec.name,
            layer_key=spec.key,
            kind="assembly_designator",
            id_prefix=f"assy_des.{fitted.component_id}",
        )
        for item in rendered:
            items.append(item)
            owners[item.id] = fitted.component_id
            if fitted.is_dnp:
                styles[item.id] = _DNP_DESIGNATOR_STYLE

    return VirtualLayerResult(
        key=spec.key,
        layer=layer,
        placed=tuple(items),
        styles=styles,
        color_mode="shaded" if styles else "monochrome",
        owners=owners,
        diagnostics=collector.to_tuple(),
    )


def build_assembly_virtual_layer(
    view: FabView,
    key: str,
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Dispatch assembly outline and designator virtual layers."""
    if key == "ASSEMBLY_OUTLINES_TOP":
        return build_assembly_outlines_layer(view, "top", options)
    if key == "ASSEMBLY_OUTLINES_BOTTOM":
        return build_assembly_outlines_layer(view, "bottom", options)
    if key == "ASSEMBLY_DESIGNATORS_TOP":
        return build_assembly_designators_layer(view, "top", options)
    if key == "ASSEMBLY_DESIGNATORS_BOTTOM":
        return build_assembly_designators_layer(view, "bottom", options)
    raise ValueError(f"unsupported assembly virtual layer key {key!r}")
