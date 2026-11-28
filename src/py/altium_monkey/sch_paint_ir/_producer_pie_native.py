"""Direct pie samples and canonical closure in the native document frame."""

from __future__ import annotations

import math
from collections.abc import Iterator
from itertools import islice
from typing import cast

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_record_sch__piechart import AltiumSchPieChart
from altium_monkey.altium_record_types import LineStyle

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project

type NativePoint = tuple[int, int]
type Point = tuple[float, float]


def emit_pie(
    builder: SceneBuilder,
    source: AltiumSchPieChart,
    *,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> None:
    """Emit optional opaque fill, then stroke, retaining degenerate samples.

    A component's override colours replace the line and area inks."""
    start, end = _effective_angles(source)
    center = (
        managed_internal_coord(source.location.x, source.location.x_frac),
        managed_internal_coord(source.location.y, source.location.y_frac),
    )
    radius = managed_internal_coord(
        cast(int, source.radius), cast(int, source.radius_frac)
    )
    color = int(source.color or 0) if effective_color is None else effective_color
    area_color = (
        int(source.area_color or 0)
        if effective_area_color is None
        else effective_area_color
    )
    pen = _stroke(source.line_width, color, LineStyle.SOLID, "round")
    solid = source.is_solid
    count = _canonical_count(_projected_points(center, radius, start, end))
    # Preflight the complete fill/stroke cost before a variable point array.
    # The builder still owns each append's charges and first-bound accounting.
    builder.check_polyline_points(count * (2 if solid else 1))
    points = tuple(islice(_projected_points(center, radius, start, end), count))
    if solid:
        builder.polygon(
            points,
            dto.PolygonFillPaint(brush=solid_brush(area_color), fill_rule="alternate"),
        )
    builder.polygon(points, dto.StrokePaint(stroke=pen))


def _effective_angles(source: AltiumSchPieChart) -> tuple[float, float]:
    start, end = float(source.start_angle), float(source.end_angle)
    # SchPie inherits SchArc's raw-double own-bounds preprocessing; the pie
    # painter keeps doubles and does not use circular or binary32 arc phases.
    return (0.0, 360.0) if abs(start - end) < 0.001 else (start, end)


def _native_pie_points(
    center: NativePoint, radius: int, start: float, end: float
) -> Iterator[NativePoint]:
    """Replay Altium's pie drawing's iterative hundred-plus-center."""
    while end < start:
        end += 360.0
    step = ((end - start) / 99.0) * math.pi / 180.0
    angle = start * math.pi / 180.0
    for _ in range(100):
        yield (
            unchecked_i32(center[0] + _rounded_i32(radius * math.cos(angle))),
            unchecked_i32(center[1] + _rounded_i32(radius * math.sin(angle))),
        )
        angle += step
    yield center


def _rounded_i32(value: float) -> int:
    # Math.Round uses ties-to-even. Keep the existing managed-cast sentinel
    # realization without pulling the geometry harness into this producer.
    if not math.isfinite(value):
        return -(1 << 31)
    rounded = round(value)
    return rounded if -(1 << 31) <= rounded <= (1 << 31) - 1 else -(1 << 31)


def _projected_points(
    center: NativePoint, radius: int, start: float, end: float
) -> Iterator[Point]:
    for point in _native_pie_points(center, radius, start, end):
        yield _project(_native_point_storage(*point))


def _canonical_count(points: Iterator[Point]) -> int:
    """Count canonical closure in constant space after float realization."""
    first = next(points)
    second: Point | None = None
    third: Point | None = None
    count, trailing = 1, 0
    for point in points:
        count += 1
        if point == first:
            trailing += 1
        else:
            trailing = 0
            if second is None:
                second = point
            elif point != second:
                third = point
    # The established degenerate contract removes just one closing sample;
    # nondegenerate figures remove only terminal copies of the first point.
    if third is None:
        return count - 1 if count > 3 and trailing else count
    return count - trailing
