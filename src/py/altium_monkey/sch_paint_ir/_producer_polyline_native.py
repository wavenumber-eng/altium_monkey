"""Direct native-frame polyline bodies and endpoint decorations."""

from __future__ import annotations

from collections.abc import Sequence
from typing import assert_never

from altium_monkey._sch_managed_numeric import (
    managed_gdi_rotate_translate,
    managed_internal_coord,
    unchecked_i32,
)
from altium_monkey.altium_record_sch__polyline import (
    AltiumSchPolyline,
    _managed_div,
    _managed_line_angle,
)
from altium_monkey.altium_record_types import (
    CoordPoint,
    LineShape,
    LineStyle,
    LineWidth,
)

from . import generated as dto
from ._producer import SceneBuilder, _DrawMetadata
from ._producer_pin import solid_brush
from ._producer_shape_native import _NATIVE_WIDTH, _realize, _stroke
from ._producer_sheet import _native_point_storage, _project

type NativePoint = tuple[int, int]
type Point = tuple[float, float]


def emit_polyline(
    builder: SceneBuilder,
    source: AltiumSchPolyline,
    *,
    effective_color: int | None = None,
) -> None:
    """Emit body segments, then native start and end marker phases."""
    vertices = source.vertices
    if len(vertices) < 2:
        return
    color = int(source.color or 0) if effective_color is None else effective_color
    body = _stroke(source.line_width, color, source.line_style, "round")
    marker = _stroke(source.line_width, color, LineStyle.SOLID, "round")
    size = _marker_size(source.line_width, source.line_shape_size)
    _check_polyline_packet(builder, source, body, marker, size, color)
    for index in range(len(vertices) - 1):
        builder.line(
            _point(_vertex(vertices, index)),
            _point(_vertex(vertices, index + 1)),
            body,
        )
    _marker(
        builder,
        _vertex(vertices, 0),
        _vertex(vertices, 1),
        source.start_line_shape,
        size,
        color,
        marker,
    )
    end = len(vertices) - 1
    if _vertex(vertices, end) == _vertex(vertices, end - 1):
        end -= 1
    _marker(
        builder,
        _vertex(vertices, end),
        _vertex(vertices, end - 1),
        source.end_line_shape,
        size,
        color,
        marker,
    )


def _check_polyline_packet(
    builder: SceneBuilder,
    source: AltiumSchPolyline,
    body: dto.Stroke,
    marker: dto.Stroke,
    size: int,
    color: int,
) -> None:
    segments = len(source.vertices) - 1
    start, start_points = _marker_packet(source.start_line_shape, size, color, marker)
    end, end_points = _marker_packet(source.end_line_shape, size, color, marker)
    points = 2 * segments + start_points + end_points
    builder.check_polyline_points(points)
    lines = (
        dto.DrawLines(points_mil=[], stroke=body, source=None, extensions={}),
    ) * segments
    builder.check_draw_packet(lines + start + end, point_count=points, has_bounds=True)


def _marker_packet(
    shape: LineShape, size: int, color: int, stroke: dto.Stroke
) -> tuple[tuple[_DrawMetadata, ...], int]:
    if shape is LineShape.NONE:
        return (), 0
    if shape is LineShape.CIRCLE:
        fill = dto.DrawRoundedRectangle(
            rect_mil=[],
            radius_x_mil=0.0,
            radius_y_mil=0.0,
            paint=dto.FillPaint(brush=solid_brush(color)),
            source=None,
            extensions={},
        )
        border = dto.DrawRoundedRectangle(
            rect_mil=[],
            radius_x_mil=0.0,
            radius_y_mil=0.0,
            paint=dto.StrokePaint(stroke=stroke),
            source=None,
            extensions={},
        )
        return (fill, border), 8
    if shape in (LineShape.ARROW, LineShape.TAIL):
        count = 2 if shape is LineShape.ARROW else 4
        return (
            dto.DrawLines(points_mil=[], stroke=stroke, source=None, extensions={}),
        ) * count, 2 * count
    # Every closed managed marker repeats its first native sample exactly.
    # The current canonical figure drops that one repeated terminal sample.
    count = len(_marker_points(shape, size)) - 1
    fill = dto.DrawPolygons(
        figures_mil=[],
        paint=dto.PolygonFillPaint(brush=solid_brush(color), fill_rule="alternate"),
        source=None,
        extensions={},
    )
    border = dto.DrawPolygons(
        figures_mil=[], paint=dto.StrokePaint(stroke=stroke), source=None, extensions={}
    )
    return (fill, border), 2 * count


def _vertex(vertices: Sequence[CoordPoint], index: int) -> NativePoint:
    if index < 0:
        # Altium's first-vertex lookup supplies this sentinel when a
        # two-point polyline's terminal pair is equal; Python negative indexing differs.
        return (2**31 - 1, 2**31 - 1)
    point = vertices[index]
    return (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )


from ._producer_noerc import _point


def _marker_size(width: LineWidth, shape_size: LineWidth) -> int:
    native_width = _NATIVE_WIDTH[int(width)] or _NATIVE_WIDTH[int(LineWidth.SMALL)]
    return unchecked_i32(native_width * (int(shape_size) + 1))


def _marker(
    builder: SceneBuilder,
    endpoint: NativePoint,
    previous: NativePoint,
    shape: LineShape,
    size: int,
    color: int,
    stroke: dto.Stroke,
) -> None:
    if shape is LineShape.NONE:
        return
    if shape is LineShape.CIRCLE:
        rect, radius = _realize(endpoint, (size, size), (size, size))
        builder.rectangle(
            rect, dto.FillPaint(brush=solid_brush(color)), radius_mil=radius
        )
        builder.rectangle(rect, dto.StrokePaint(stroke=stroke), radius_mil=radius)
        return
    angle = _managed_line_angle(previous, endpoint)
    points = tuple(
        _point(managed_gdi_rotate_translate(point, endpoint, angle))
        for point in _marker_points(shape, size)
    )
    if shape is LineShape.ARROW:
        builder.line(points[0], points[1], stroke)
        builder.line(points[1], points[2], stroke)
    elif shape is LineShape.TAIL:
        for start, end in ((0, 1), (0, 2), (3, 4), (3, 5)):
            builder.line(points[start], points[end], stroke)
    else:
        figure = _canonical_figure(points)
        builder.polygon(
            figure,
            dto.PolygonFillPaint(brush=solid_brush(color), fill_rule="alternate"),
        )
        builder.polygon(figure, dto.StrokePaint(stroke=stroke))


def _canonical_figure(points: tuple[Point, ...]) -> tuple[Point, ...]:
    # Native marker arrays repeat closure through GDI/storage realization;
    # Paint IR closes the final edge implicitly and retains degenerate minima.
    if len(points) > 3 and points[0] == points[-1]:
        return points[:-1]
    return points


def _marker_points(shape: LineShape, size: int) -> tuple[NativePoint, ...]:
    # Altium's polyline drawing uses Int32 expressions before GDI.
    diameter = unchecked_i32(2 * size)
    match shape:
        case LineShape.ARROW:
            return (
                (
                    unchecked_i32(-2 * diameter),
                    _managed_div(unchecked_i32(2 * diameter), 3),
                ),
                (0, 0),
                (
                    unchecked_i32(-2 * diameter),
                    _managed_div(unchecked_i32(-2 * diameter), 3),
                ),
            )
        case LineShape.SOLID_ARROW:
            tip = (_managed_div(unchecked_i32(3 * size), 2), 0)
            extent = unchecked_i32(diameter + size)
            return (
                tip,
                (
                    unchecked_i32(-2 * diameter),
                    _managed_div(unchecked_i32(2 * extent), 3),
                ),
                (
                    unchecked_i32(-2 * diameter),
                    _managed_div(unchecked_i32(-2 * extent), 3),
                ),
                tip,
            )
        case LineShape.TAIL:
            return (
                (0, 0),
                (diameter, _managed_div(diameter, 2)),
                (diameter, _managed_div(unchecked_i32(-diameter), 2)),
                (unchecked_i32(-diameter), 0),
                (0, _managed_div(diameter, 2)),
                (0, _managed_div(unchecked_i32(-diameter), 2)),
            )
        case LineShape.SOLID_TAIL:
            extent = unchecked_i32(diameter + size)
            top = _managed_div(extent, 2)
            bottom = _managed_div(unchecked_i32(-extent), 2)
            return (
                (size, 0),
                (extent, top),
                (0, top),
                (unchecked_i32(-diameter), 0),
                (0, bottom),
                (extent, bottom),
                (size, 0),
            )
        case LineShape.SQUARE:
            positive = _managed_div(unchecked_i32(3 * size), 2)
            negative = _managed_div(unchecked_i32(-3 * size), 2)
            return (
                (positive, positive),
                (negative, positive),
                (negative, negative),
                (positive, negative),
                (positive, positive),
            )
        case LineShape.NONE | LineShape.CIRCLE:
            return ()
        case _:
            assert_never(shape)
