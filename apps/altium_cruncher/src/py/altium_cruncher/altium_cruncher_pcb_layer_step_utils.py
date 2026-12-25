"""Small geometry/name helpers for PCB layer STEP export."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import re

from altium_monkey.altium_record_types import PcbLayer

MIL_TO_MM = 0.0254
INTERNAL_UNITS_PER_MIL = 10000.0


def _octagon_points(
    cx: float, cy: float, half_w: float, half_h: float
) -> list[tuple[float, float]]:
    chamfer = min(half_w, half_h) / 2.0
    return [
        (cx + half_w, cy - (half_h - chamfer)),
        (cx + half_w, cy + half_h - chamfer),
        (cx + half_w - chamfer, cy + half_h),
        (cx - (half_w - chamfer), cy + half_h),
        (cx - half_w, cy + half_h - chamfer),
        (cx - half_w, cy - (half_h - chamfer)),
        (cx - (half_w - chamfer), cy - half_h),
        (cx + half_w - chamfer, cy - half_h),
    ]


def _mils_to_mm(value: float) -> float:
    return float(value) * MIL_TO_MM


def _iu_to_mils(value: object) -> float:
    return float(value or 0.0) / INTERNAL_UNITS_PER_MIL


def _points_close(
    a: tuple[float, float], b: tuple[float, float], tol: float = 1e-9
) -> bool:
    return math.isclose(a[0], b[0], abs_tol=tol) and math.isclose(
        a[1], b[1], abs_tol=tol
    )


def _dedupe_closed_points(
    points: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    deduped: list[tuple[float, float]] = []
    for x, y in points:
        point = (float(x), float(y))
        if deduped and _points_close(deduped[-1], point):
            continue
        deduped.append(point)
    if len(deduped) > 1 and _points_close(deduped[0], deduped[-1]):
        deduped.pop()
    return deduped


def _board_name_from_pcbdoc(pcbdoc: object) -> str:
    filepath = getattr(pcbdoc, "filepath", None)
    if filepath:
        return Path(filepath).stem
    return "board"


def _step_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_") or "board"


def layer_step_output_name(board_name: str, layer: PcbLayer) -> str:
    """Return the conventional filename for one generated layer STEP artifact."""
    layer_name = re.sub(r"[^A-Za-z0-9]+", "_", layer.to_json_name().lower()).strip("_")
    return f"{_step_name(board_name)}__{layer_name}_layer.step"


@dataclass(slots=True)
class _Segment:
    kind: str = "line"
    center: tuple[float, float] | None = None
    sweep: str | None = None

    def to_json(self) -> dict[str, object]:
        data: dict[str, object] = {"kind": self.kind}
        if self.center is not None:
            data["center"] = [self.center[0], self.center[1]]
        if self.sweep is not None:
            data["sweep"] = self.sweep
        return data


def _prefer_arc_segment(current: _Segment, candidate: _Segment) -> _Segment:
    return candidate if current.kind != "arc" and candidate.kind == "arc" else current


def _dedupe_ring_points_and_segments(
    raw_points: list[tuple[float, float]],
    raw_segments: list[_Segment],
) -> tuple[list[tuple[float, float]], list[_Segment]]:
    dedup_pts: list[tuple[float, float]] = []
    dedup_segs: list[_Segment] = []
    for pt, seg in zip(raw_points, raw_segments, strict=True):
        if dedup_pts and _points_close(dedup_pts[-1], pt):
            dedup_segs[-1] = _prefer_arc_segment(dedup_segs[-1], seg)
            continue
        dedup_pts.append(pt)
        dedup_segs.append(seg)
    if len(dedup_pts) > 1 and _points_close(dedup_pts[0], dedup_pts[-1]):
        last_seg = dedup_segs.pop()
        dedup_pts.pop()
        dedup_segs[0] = _prefer_arc_segment(dedup_segs[0], last_seg)
    return dedup_pts, dedup_segs


@dataclass(slots=True)
class _Ring:
    points: list[tuple[float, float]]
    segments: list[_Segment] = field(default_factory=list)

    def __post_init__(self) -> None:
        raw_points = [(float(x), float(y)) for x, y in self.points]
        if not self.segments:
            self.points = _dedupe_closed_points(raw_points)
            self.segments = [_Segment() for _ in self.points]
            return
        if len(self.segments) != len(raw_points):
            raise ValueError("ring segments must match ring points")
        self.points, self.segments = _dedupe_ring_points_and_segments(
            raw_points, self.segments
        )

    def to_json(self) -> dict[str, object]:
        return {
            "points": [[x, y] for x, y in self.points],
            "segments": [segment.to_json() for segment in self.segments],
        }


@dataclass(slots=True)
class _Region:
    outer: _Ring
    holes: list[_Ring] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        data: dict[str, object] = {"outer": self.outer.to_json()}
        if self.holes:
            data["holes"] = [hole.to_json() for hole in self.holes]
        return data


@dataclass(frozen=True, slots=True)
class _SourceFeature:
    kind: str
    region: _Region
    component_designator: str | None = None
    pad_designator: str | None = None


@dataclass(frozen=True, slots=True)
class _DrillFeature:
    region: _Region
    center: tuple[float, float]
    diameter_mm: float
    slot_length_mm: float | None = None
    rotation_degrees: float = 0.0
    plated: bool = True
    pad_region: _Region | None = None
    source_kind: str = "pad"
    component_designator: str | None = None
    pad_designator: str | None = None
