"""Direct circular-arc realization in the native document coordinate frame."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from altium_monkey._sch_managed_numeric import managed_internal_coord
from altium_monkey.altium_record_sch__arc import AltiumSchArc
from altium_monkey.altium_record_types import LineStyle

from . import generated as dto
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_shape_native import _realize, _stroke
from ._producer_sheet import _NATIVE_ZOOM, _f32, _native_point_storage, _project


@dataclass(frozen=True, slots=True)
class _ArcState:
    radius: int
    start: float
    end: float
    circle: bool


def arc_has_items(source: AltiumSchArc) -> bool:
    """Apply the same native phases before opening an emitted source group."""
    state = _arc_state(source)
    return state.circle or state.radius > 0


def emit_arc(
    builder: SceneBuilder, source: AltiumSchArc, *, effective_color: int | None = None
) -> None:
    """Emit the governed circle phase before the distinct ordinary arc phase."""
    state = _arc_state(source)
    center = (
        managed_internal_coord(source.location.x, source.location.x_frac),
        managed_internal_coord(source.location.y, source.location.y_frac),
    )
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = _stroke(source.line_width, color, LineStyle.SOLID, "round")
    if state.circle:
        extent = (state.radius, state.radius)
        rect, radii = _realize(center, extent, extent)
        builder.rectangle(rect, dto.StrokePaint(stroke=pen), radius_mil=radii)
    if state.radius > 0:
        diameter = _f32(float(state.radius) * 2.0 * _NATIVE_ZOOM)
        size = diameter / STORAGE_UNITS_PER_MIL
        builder.arc(
            _project(_native_point_storage(*center)),
            (size, size),
            state.start % 360.0,
            _canonical_sweep(state.end - state.start),
            pen,
        )


def _arc_state(source: AltiumSchArc) -> _ArcState:
    start, end = float(source.start_angle), float(source.end_angle)
    # SchArc own-bounds queries update effective angles using RAW double
    # equality before the painter's float normalization. Keep source untouched.
    if abs(start - end) < 0.001:
        start, end = 0.0, 360.0
    start, end = _normalize_angle(start), _normalize_angle(end)
    return _ArcState(
        managed_internal_coord(cast(int, source.radius), cast(int, source.radius_frac)),
        start,
        end,
        start == end or (start, end) in ((0.0, 360.0), (360.0, 0.0)),
    )


def _normalize_angle(value: float) -> float:
    value = _f32(value)
    while value > 360.0:
        value = _f32(value - 360.0)
    while value < 0.0:
        value = _f32(value + 360.0)
    return value


def _canonical_sweep(value: float) -> float:
    # Native stored endpoints are individually narrowed. Canonical projection
    # subtracts those values as doubles, retaining exactly 360 and zero sweeps.
    while value < 0.0:
        value += 360.0
    while value > 360.0:
        value -= 360.0
    return value
