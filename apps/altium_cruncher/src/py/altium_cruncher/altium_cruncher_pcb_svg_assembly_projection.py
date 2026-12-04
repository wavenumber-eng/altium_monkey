"""Geometer-backed STEP projection helpers for Altium assembly overlays.

Projections run on the render job's persistent Geometer workers. One result
holds both the outline and detail linework, so every view of a model, pose and
option set shares one native call; completed results also persist in the
optional model cache.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import asdict, dataclass
import hashlib
import json
import logging
import math
from typing import TYPE_CHECKING, Literal, Protocol, cast

if TYPE_CHECKING:
    import geometer as g

    from .pcb_svg_model_cache import PcbSvgModelCache
    from .pcb_svg_workers import PcbSvgNativeWorkers

log = logging.getLogger(__name__)

ProjectionSide = Literal["top", "bottom"]
Point = tuple[float, float]
Segment = tuple[Point, Point]
Matrix4 = Sequence[Sequence[float]]
ProjectionKey = tuple[object, ...]
# Geometer's row-major 4x4 model transform.
type _Matrix16 = tuple[
    float, float, float, float, float, float, float, float,
    float, float, float, float, float, float, float, float,
]  # fmt: skip


class _ProjectedArc(Protocol):
    @property
    def start(self) -> Point: ...
    @property
    def end(self) -> Point: ...
    @property
    def center(self) -> Point: ...
    @property
    def radius(self) -> float: ...
    @property
    def extent_rad(self) -> float: ...
    @property
    def ccw(self) -> bool: ...
    @property
    def full_circle(self) -> bool: ...


_CACHE_KIND = "assembly-hlr"
# Part of every persistent key: change it when the request or parsing changes.
_CACHE_POLICY = "assembly-hlr.c0"
DEFAULT_ASSEMBLY_LINE_MODE: Literal["lines", "arcs", "curves"] = "arcs"
DEFAULT_ASSEMBLY_ARC_TOLERANCE_MM: float = 0.005
# View direction and preferred up vector; the bottom view looks up through the
# board with board X kept as view up, so bottom symbols need no extra flip.
_VIEWS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "top": ((0.0, 0.0, 1.0), (-1.0, 0.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (1.0, 0.0, 0.0)),
}


@dataclass(frozen=True)
class AssemblyProjectionOptions:
    side: ProjectionSide
    projection_algorithm: str | None = None
    outline_algorithm: str | None = None
    fast: Mapping[str, object] | None = None
    round_digits: int = 3
    include_visible: bool = True
    include_outline: bool = True
    mesh_linear_deflection: float | None = None
    mesh_angular_deflection: float | None = None
    mesh_relative: bool | None = None
    edge_flags: Mapping[str, bool] | None = None
    line_mode: Literal["lines", "arcs", "curves"] | None = None
    arc_tolerance_mm: float | None = None


type AssemblyPathSegment = (
    tuple[Literal["line"]]
    | tuple[Literal["arc"], float, Literal["cw", "ccw"], bool]
    | tuple[Literal["bezier"], tuple[Point, ...]]
)


@dataclass(frozen=True)
class AssemblyProjectedPath:
    points: tuple[Point, ...]
    segs: tuple[AssemblyPathSegment, ...]


@dataclass(frozen=True)
class AssemblyProjectedArc:
    start: Point
    end: Point
    center: Point
    radius: float
    extent_rad: float
    ccw: bool
    full_circle: bool


@dataclass(frozen=True)
class AssemblyProjectedGeometry:
    simple_line_segments: tuple[Segment, ...]
    simple_arcs: tuple[AssemblyProjectedArc, ...]
    detail_line_segments: tuple[Segment, ...]
    detail_arcs: tuple[AssemblyProjectedArc, ...]
    simple_paths: tuple[AssemblyProjectedPath, ...] = ()
    detail_paths: tuple[AssemblyProjectedPath, ...] = ()

    @property
    def is_empty(self) -> bool:
        return (
            not self.simple_line_segments
            and not self.simple_arcs
            and not self.simple_paths
            and not self.detail_line_segments
            and not self.detail_arcs
            and not self.detail_paths
        )


type _Pending = AssemblyProjectedGeometry | Future[AssemblyProjectedGeometry]


class AssemblyProjectionCache:
    """Shares Geometer HLR results between component instances and views.

    ``submit`` schedules a projection on the native workers without waiting, so
    callers can queue a whole view before collecting results in source order.
    A failed projection keeps its future and reports the same error each time.
    """

    def __init__(
        self,
        workers: PcbSvgNativeWorkers,
        model_cache: PcbSvgModelCache | None = None,
    ) -> None:
        self._workers = workers
        self._model_cache = model_cache
        self._projection_by_key: dict[ProjectionKey, _Pending] = {}

    @staticmethod
    def build_cache_key(
        *,
        model_hash: str,
        pose_signature: tuple[float, ...],
        options: AssemblyProjectionOptions,
    ) -> ProjectionKey:
        return (
            str(model_hash),
            str(options.side),
            str(options.projection_algorithm or ""),
            str(options.outline_algorithm or ""),
            json.dumps(dict(options.fast or {}), sort_keys=True, allow_nan=False),
            int(max(0, options.round_digits)),
            bool(options.include_visible),
            bool(options.include_outline),
            None
            if options.mesh_linear_deflection is None
            else float(options.mesh_linear_deflection),
            None
            if options.mesh_angular_deflection is None
            else float(options.mesh_angular_deflection),
            None if options.mesh_relative is None else bool(options.mesh_relative),
            tuple(
                sorted((str(k), bool(v)) for k, v in (options.edge_flags or {}).items())
            ),
            _resolved_line_mode(options),
            _resolved_arc_tolerance_mm(options),
            tuple(float(v) for v in pose_signature),
        )

    def submit(
        self,
        *,
        model_hash: str,
        step_bytes: bytes | Callable[[], bytes],
        pose_signature: tuple[float, ...],
        transform_matrix: Matrix4,
        options: AssemblyProjectionOptions,
        model_label: str | None = None,
    ) -> ProjectionKey:
        """Schedule one projection unless this job already has or awaits it;
        ``step_bytes`` may be a reader, called only when it is scheduled."""
        key = self.build_cache_key(
            model_hash=model_hash, pose_signature=pose_signature, options=options
        )
        if key in self._projection_by_key:
            return key
        cached = self._load(key)
        if cached is not None:
            self._projection_by_key[key] = cached
            return key
        label = str(model_label or "").strip() or f"hash:{str(model_hash)[:12]}"
        log.info("Projecting %s STEP model: %s", options.side, label)
        payload = step_bytes() if callable(step_bytes) else step_bytes
        self._projection_by_key[key] = self._workers.submit(
            project_step_hlr, bytes(payload), transform_matrix, options
        )
        return key

    def result(self, key: ProjectionKey) -> AssemblyProjectedGeometry:
        """Wait for one submitted projection; raises its Geometer or option error."""
        pending = self._projection_by_key[key]
        if not isinstance(pending, Future):
            return pending
        geometry = pending.result()
        self._projection_by_key[key] = geometry
        self._store(key, geometry)
        return geometry

    def project(
        self,
        *,
        model_hash: str,
        step_bytes: bytes,
        pose_signature: tuple[float, ...],
        transform_matrix: Matrix4,
        options: AssemblyProjectionOptions,
        model_label: str | None = None,
    ) -> tuple[ProjectionKey, AssemblyProjectedGeometry]:
        key = self.submit(
            model_hash=model_hash,
            step_bytes=step_bytes,
            pose_signature=pose_signature,
            transform_matrix=transform_matrix,
            options=options,
            model_label=model_label,
        )
        return key, self.result(key)

    def _load(self, key: ProjectionKey) -> AssemblyProjectedGeometry | None:
        if self._model_cache is None:
            return None
        cached = self._model_cache.load(_CACHE_KIND, _disk_key(key), _decode_geometry)
        if cached is None:
            return None
        if not cached.is_empty and not cached.simple_paths and not cached.detail_paths:
            return None
        return cached

    def _store(self, key: ProjectionKey, geometry: AssemblyProjectedGeometry) -> None:
        if self._model_cache is not None:
            self._model_cache.store(
                _CACHE_KIND, _disk_key(key), _encode_geometry(geometry)
            )


def project_step_hlr(
    client: g.GeometerClient,
    step_bytes: bytes,
    transform_matrix: Matrix4,
    options: AssemblyProjectionOptions,
) -> AssemblyProjectedGeometry:
    """Project one transformed STEP model through one persistent Geometer client."""
    side = "bottom" if options.side == "bottom" else "top"
    result = client.model_hlr_projection_c0(
        step_bytes, _hlr_request_c0(options, side, transform_matrix)
    )
    view = next(view for view in result.views if view.id == side)
    round_digits = int(max(0, options.round_digits))
    return AssemblyProjectedGeometry(
        simple_line_segments=_dedupe_segments(
            view.modes.outline.segments, round_digits
        ),
        simple_arcs=_dedupe_arcs(view.modes.outline.arcs, round_digits),
        detail_line_segments=_dedupe_segments(view.modes.detail.segments, round_digits),
        detail_arcs=_dedupe_arcs(view.modes.detail.arcs, round_digits),
        simple_paths=_normalize_paths(view.modes.outline.paths, round_digits),
        detail_paths=_normalize_paths(view.modes.detail.paths, round_digits),
    )


def _resolved_line_mode(options: AssemblyProjectionOptions) -> str:
    if options.line_mode is None:
        return DEFAULT_ASSEMBLY_LINE_MODE
    normalized = str(options.line_mode).strip().lower()
    if normalized not in {"lines", "arcs", "curves"}:
        raise ValueError(f"Invalid assembly_hlr.line_mode: {options.line_mode!r}")
    return normalized


def _resolved_arc_tolerance_mm(options: AssemblyProjectionOptions) -> float:
    if options.arc_tolerance_mm is None:
        return DEFAULT_ASSEMBLY_ARC_TOLERANCE_MM
    value = float(options.arc_tolerance_mm)
    if not math.isfinite(value) or not (1e-6 <= value <= 1.0):
        raise ValueError(
            "assembly_hlr.arc_tolerance_mm must be between 0.000001 and 1.0"
        )
    return value


def _hlr_request_c0(
    options: AssemblyProjectionOptions, side: str, transform_matrix: Matrix4
) -> g.ModelHlrProjectionRequestC0:
    import geometer as g

    algorithm = _projection_algorithm(options)
    direction, up = _VIEWS[side]
    try:
        return g.ModelHlrProjectionRequestC0(
            views=(g.HlrViewSpec(id=side, direction=direction, up=up),),
            output_outline=True,
            output_detail=True,
            output_bbox=False,
            model_transform=_flat_matrix(transform_matrix),
            round_digits=int(max(0, options.round_digits)),
            projection_algorithm=g.HlrProjectionAlgorithm(algorithm),
            outline_algorithm=g.HlrOutlineAlgorithm(options.outline_algorithm or "fast-mesh-shadow"),
            mesh_linear_deflection=_optional_float(options.mesh_linear_deflection),
            mesh_angular_deflection=_optional_float(options.mesh_angular_deflection),
            mesh_relative=options.mesh_relative,
            fast=_fast_options(options.fast),
            curves=g.IllustrationCurveOptionsC0(
                line_mode=g.IllustrationLineModeC0(_resolved_line_mode(options)),
                arc_tolerance_mm=_resolved_arc_tolerance_mm(options),
            ),
        )
    except TypeError as error:
        raise ValueError(f"Invalid assembly_hlr projection option: {error}") from error


def _projection_algorithm(options: AssemblyProjectionOptions) -> str:
    legacy_controls = (
        not options.include_visible
        or not options.include_outline
        or bool(options.edge_flags)
    )
    algorithm = str(options.projection_algorithm or "fast").strip().lower()
    if algorithm != "fast":
        raise ValueError("assembly_hlr.projection_algorithm must be fast")
    if legacy_controls:
        raise ValueError(
            "Use assembly_hlr.fast to control Fast HLR edge candidates."
        )
    return algorithm


def _fast_options(value: Mapping[str, object] | None) -> g.FastHlrOptionsA0 | None:
    import geometer as g

    if not value:
        return None
    fields = dict(value)
    limits = fields.pop("limits", None)
    if limits is not None and not isinstance(limits, Mapping):
        raise ValueError("assembly_hlr.fast.limits must be an object")
    # Configured values are checked by Geometer's request contract, which
    # reports a wrong value type as a ValueError.
    return g.FastHlrOptionsA0(
        **fields,  # type: ignore[arg-type]
        limits=None if limits is None else g.FastHlrLimitsA0(**dict(limits)),
    )


def _optional_float(value: float | None) -> float | None:
    return None if value is None else float(value)


def _flat_matrix(matrix: Matrix4) -> _Matrix16:
    rows = [list(row) for row in matrix]
    if len(rows) != 4 or any(len(row) != 4 for row in rows):
        raise ValueError("transform_matrix must be a 4x4 matrix")
    return cast(_Matrix16, tuple(float(value) for row in rows for value in row))


def _dedupe_segments(
    segments: Iterable[Sequence[float]], round_digits: int
) -> tuple[Segment, ...]:
    deduped: list[Segment] = []
    seen: set[Segment] = set()
    for x1, y1, x2, y2 in segments:
        start = (round(float(x1), round_digits), round(float(y1), round_digits))
        end = (round(float(x2), round_digits), round(float(y2), round_digits))
        if start == end:
            continue
        segment = (start, end) if start <= end else (end, start)
        if segment not in seen:
            seen.add(segment)
            deduped.append(segment)
    return tuple(deduped)


def _dedupe_arcs(
    arcs: Iterable[_ProjectedArc], round_digits: int
) -> tuple[AssemblyProjectedArc, ...]:
    deduped: list[AssemblyProjectedArc] = []
    seen: set[tuple[object, ...]] = set()
    for arc in arcs:
        rounded = AssemblyProjectedArc(
            start=_round_point(arc.start, round_digits),
            end=_round_point(arc.end, round_digits),
            center=_round_point(arc.center, round_digits),
            radius=round(float(arc.radius), round_digits),
            extent_rad=float(arc.extent_rad),
            ccw=bool(arc.ccw),
            full_circle=bool(arc.full_circle),
        )
        key = _arc_key(rounded, round_digits)
        if key not in seen:
            seen.add(key)
            deduped.append(rounded)
    return tuple(deduped)


def _arc_key(arc: AssemblyProjectedArc, round_digits: int) -> tuple[object, ...]:
    if arc.full_circle:
        return ("full", *arc.center, arc.radius)
    return (
        "arc",
        *arc.start,
        *arc.end,
        *arc.center,
        arc.radius,
        round(arc.extent_rad, max(round_digits, 3)),
        arc.ccw,
    )


def _round_point(point: Sequence[float], round_digits: int) -> Point:
    return (round(float(point[0]), round_digits), round(float(point[1]), round_digits))


def _disk_key(key: ProjectionKey) -> str:
    text = json.dumps([_CACHE_POLICY, *key], separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _normalize_paths(
    paths: Iterable[object], round_digits: int
) -> tuple[AssemblyProjectedPath, ...]:
    out: list[AssemblyProjectedPath] = []
    for path in paths:
        raw_pts = getattr(path, "points", ())
        raw_segs = getattr(path, "segs", ())
        if len(raw_pts) < 2 or len(raw_segs) + 1 != len(raw_pts):
            continue
        pts = tuple(_round_point(pt, round_digits) for pt in raw_pts)
        segs = tuple(_normalize_path_segment(seg, round_digits) for seg in raw_segs)
        out.append(AssemblyProjectedPath(points=pts, segs=segs))
    return tuple(out)


def _normalize_path_segment(seg: object, round_digits: int) -> AssemblyPathSegment:
    kind = str(getattr(seg, "kind", "line"))
    if kind == "circular_arc_by_radius":
        direction = getattr(seg, "direction", "ccw")
        dir_str = str(getattr(direction, "value", direction))
        return (
            "arc",
            round(float(getattr(seg, "radius")), max(round_digits, 4)),
            "cw" if dir_str == "cw" else "ccw",
            bool(getattr(seg, "major_arc")),
        )
    if kind == "bezier":
        controls = tuple(
            _round_point(pt, round_digits)
            for pt in getattr(seg, "control_points", ())
        )
        return ("bezier", controls)
    return ("line",)


def _encode_path(path: AssemblyProjectedPath) -> dict[str, object]:
    encoded_segs: list[object] = []
    for seg in path.segs:
        if seg[0] == "line":
            encoded_segs.append(["line"])
        elif seg[0] == "arc":
            encoded_segs.append(["arc", seg[1], seg[2], seg[3]])
        else:
            encoded_segs.append(["bezier", [list(pt) for pt in seg[1]]])
    return {
        "points": [list(pt) for pt in path.points],
        "segs": encoded_segs,
    }


def _decode_paths(values: object) -> tuple[AssemblyProjectedPath, ...]:
    if values is None:
        return ()
    if not isinstance(values, Sequence):
        raise ValueError("invalid cached assembly projection paths")
    out: list[AssemblyProjectedPath] = []
    for item in values:
        if not isinstance(item, Mapping):
            raise ValueError("invalid cached assembly projection path entry")
        pts = tuple(_decode_point(pt) for pt in cast(Sequence[object], item["points"]))
        segs = tuple(
            _decode_path_segment(seg) for seg in cast(Sequence[object], item["segs"])
        )
        if len(pts) < 2 or len(segs) + 1 != len(pts):
            raise ValueError("invalid cached assembly projection path counts")
        out.append(AssemblyProjectedPath(points=pts, segs=segs))
    return tuple(out)


def _decode_arc_segment(seg: Sequence[object]) -> AssemblyPathSegment:
    if len(seg) != 4 or seg[2] not in ("cw", "ccw"):
        raise ValueError("invalid cached assembly projection arc segment")
    return ("arc", _number(seg[1]), cast(Literal["cw", "ccw"], seg[2]), bool(seg[3]))


def _decode_bezier_segment(seg: Sequence[object]) -> AssemblyPathSegment:
    if len(seg) != 2 or not isinstance(seg[1], Sequence):
        raise ValueError("invalid cached assembly projection bezier segment")
    return ("bezier", tuple(_decode_point(pt) for pt in seg[1]))


def _decode_path_segment(seg: object) -> AssemblyPathSegment:
    if not isinstance(seg, Sequence) or not seg:
        raise ValueError("invalid cached assembly projection path segment")
    kind = seg[0]
    if kind == "line":
        return ("line",)
    if kind == "arc":
        return _decode_arc_segment(seg)
    if kind == "bezier":
        return _decode_bezier_segment(seg)
    raise ValueError("invalid cached assembly projection path segment")


def _encode_geometry(geometry: AssemblyProjectedGeometry) -> dict[str, object]:
    return {
        "simple_segments": [[*a, *b] for a, b in geometry.simple_line_segments],
        "simple_arcs": [asdict(arc) for arc in geometry.simple_arcs],
        "simple_paths": [_encode_path(path) for path in geometry.simple_paths],
        "detail_segments": [[*a, *b] for a, b in geometry.detail_line_segments],
        "detail_arcs": [asdict(arc) for arc in geometry.detail_arcs],
        "detail_paths": [_encode_path(path) for path in geometry.detail_paths],
    }


def _decode_geometry(payload: object) -> AssemblyProjectedGeometry:
    if not isinstance(payload, dict):
        raise ValueError("invalid cached assembly projection")
    return AssemblyProjectedGeometry(
        simple_line_segments=_decode_segments(payload["simple_segments"]),
        simple_arcs=_decode_arcs(payload["simple_arcs"]),
        detail_line_segments=_decode_segments(payload["detail_segments"]),
        detail_arcs=_decode_arcs(payload["detail_arcs"]),
        simple_paths=_decode_paths(payload.get("simple_paths")),
        detail_paths=_decode_paths(payload.get("detail_paths")),
    )


def _decode_segments(values: Iterable[Sequence[float]]) -> tuple[Segment, ...]:
    return tuple(
        ((float(x1), float(y1)), (float(x2), float(y2))) for x1, y1, x2, y2 in values
    )


def _decode_arcs(
    values: Iterable[Mapping[str, object]],
) -> tuple[AssemblyProjectedArc, ...]:
    return tuple(
        AssemblyProjectedArc(
            start=_decode_point(value["start"]),
            end=_decode_point(value["end"]),
            center=_decode_point(value["center"]),
            radius=_number(value["radius"]),
            extent_rad=_number(value["extent_rad"]),
            ccw=bool(value["ccw"]),
            full_circle=bool(value["full_circle"]),
        )
        for value in values
    )


def _decode_point(value: object) -> Point:
    if not isinstance(value, Sequence) or len(value) != 2:
        raise ValueError("invalid cached assembly projection point")
    return (_number(value[0]), _number(value[1]))


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid cached assembly projection number")
    return float(value)


__all__ = [
    "AssemblyPathSegment",
    "AssemblyProjectedArc",
    "AssemblyProjectedGeometry",
    "AssemblyProjectedPath",
    "AssemblyProjectionCache",
    "AssemblyProjectionOptions",
    "DEFAULT_ASSEMBLY_ARC_TOLERANCE_MM",
    "DEFAULT_ASSEMBLY_LINE_MODE",
    "ProjectionSide",
    "Segment",
    "project_step_hlr",
]
