"""Ordinary hotspot markers in the native document storage frame."""

from __future__ import annotations

from collections.abc import Iterable

from altium_monkey.altium_record_sch__polyline import _managed_div

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_sheet import _f32, _native_point_storage, _project_rectangle


def emit_hotspots(
    builder: SceneBuilder,
    points: Iterable[tuple[int, int]],
    *,
    area_color: int,
) -> None:
    """Append Altium's hotspot item's four rectangles for each native point."""
    paint = dto.FillPaint(brush=solid_brush(_hotspot_color(area_color)))
    for point in points:
        x, y = _native_point_storage(*point)
        left, top, right, bottom = (
            _f32(x - 3.0),
            _f32(y - 3.0),
            _f32(x + 3.0),
            _f32(y + 3.0),
        )
        rectangles = (
            (left, top, _f32(left + 2.0), _f32(top + 2.0)),
            (left, _f32(bottom - 2.0), _f32(left + 2.0), bottom),
            (_f32(right - 2.0), _f32(bottom - 2.0), right, bottom),
            (_f32(right - 2.0), top, right, _f32(top + 2.0)),
        )
        for rect in rectangles:
            builder.rectangle(_project_rectangle(rect), paint)


def _hotspot_color(area_color: int) -> int:
    # Altium's filtered-object blend is 75. Its colour blend's signed
    # channel division truncates toward zero, including darker sheet colors.
    result = 0
    for shift in (0, 8, 16):
        channel = (15_780_518 >> shift) & 0xFF
        background = (area_color >> shift) & 0xFF
        channel += _managed_div((background - channel) * 75, 100)
        result |= channel << shift
    return result
