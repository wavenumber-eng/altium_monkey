"""Prepared ordinary blanket geometry with separate managed fill phases."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from altium_monkey._altium_record_sch__harness_layout import (
    _harness_internal_location,
    _trunc_i32_div,
)
from altium_monkey._altium_sch_component_bounds import _blanket_button_bounds, _inflate
from altium_monkey._sch_managed_numeric import unchecked_i32
from altium_monkey.altium_record_sch__blanket import (
    AltiumSchBlanket,
    _blanket_triangle_color,
)
from altium_monkey.altium_record_types import LineStyle, LineWidth
from altium_monkey._sch_paint_source_context import _BlanketRenderBudget
from altium_monkey.altium_sch_paint_order import _ManagedPaintRectangle

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_polygon_native import _canonical_count
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project

if TYPE_CHECKING:
    from altium_monkey._sch_native_bounds import _NativeSchBounds

type NativePoint = tuple[int, int]
type Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class PreparedBlanket:
    """Detached source state and native-realized geometry for both passes."""

    outline: tuple[Point, ...]
    figure: tuple[Point, ...]
    triangle: tuple[Point, ...]
    color: int
    area_color: int
    line_width: LineWidth
    line_style: LineStyle
    transparent: bool
    collapsed: bool
    button_color: int = 0xFFFFFF


def prepare_blanket(
    builder: SceneBuilder,
    source: AltiumSchBlanket,
    *,
    area_color: int,
    work_budget: _BlanketRenderBudget,
    effective_color: int | None = None,
) -> PreparedBlanket:
    """Realize an ordinary source once."""
    # Altium has no edge-test budget; the request budget is retired with the
    # other fixed caps.
    del work_budget
    count = len(source.vertices)
    # Invariant metadata precedes the allocation-free canonical scalar scan;
    # its exact retained count precedes button work and variable projection.
    minimum = 4 if source.is_collapsed else min(count, 3)
    _check_blanket_packet(
        builder, source, area_color, minimum, effective_color=effective_color
    )
    figure_count = _figure_count(source, 4 if source.is_collapsed else count)
    _check_blanket_packet(
        builder, source, area_color, figure_count, effective_color=effective_color
    )
    outline_count = _outline_count(source, figure_count)
    button = _blanket_button_bounds(source.vertices)
    native_outline = _native_outline(source, button, outline_count)
    native_triangle = _native_triangle(button, source.is_collapsed)
    outline = tuple(_point(point) for point in native_outline)
    resolved_color = (
        int(source.color or 0) if effective_color is None else effective_color
    ) & 0xFFFFFF
    resolved_area = (
        int(source.area_color or 0) if effective_color is None else effective_color
    ) & 0xFFFFFF
    resolved_button = (
        0xFFFFFF if effective_color is None else effective_color
    ) & 0xFFFFFF
    return PreparedBlanket(
        outline=outline,
        figure=outline[:figure_count],
        triangle=tuple(_point(point) for point in native_triangle),
        color=resolved_color,
        area_color=resolved_area,
        line_width=source.line_width,
        line_style=LineStyle(min(int(source.line_style), int(LineStyle.DOTTED))),
        transparent=source.transparent,
        collapsed=source.is_collapsed,
        button_color=resolved_button,
    )


def _check_blanket_packet(
    builder: SceneBuilder,
    source: AltiumSchBlanket,
    area_color: int,
    figure_count: int,
    *,
    effective_color: int | None = None,
) -> None:
    count = 4 if source.is_collapsed else len(source.vertices)
    fills = (
        _fill_packet(source, area_color, effective_color=effective_color)
        if count > 2
        else ()
    )
    points = figure_count * len(fills) + 3
    color = (
        int(source.color or 0) if effective_color is None else effective_color
    ) & 0xFFFFFF
    button_color = (0xFFFFFF if effective_color is None else effective_color) & 0xFFFFFF
    style = LineStyle(min(int(source.line_style), int(LineStyle.DOTTED)))
    stroke = _stroke(source.line_width, color, style, "round")
    if style is LineStyle.SOLID:
        body = (_polygon_metadata(dto.StrokePaint(stroke=stroke)),) if count > 2 else ()
        points += figure_count * len(body)
    else:
        points += 2 * count
        # This count is actual retained line endpoints, not raw input size.
        builder.check_polyline_points(points)
        body = (
            dto.DrawLines(points_mil=[], stroke=stroke, source=None, extensions={}),
        ) * count
    triangle = _polygon_metadata(
        dto.StrokePaint(
            stroke=_stroke(
                LineWidth.SMALLEST,
                _blanket_triangle_color(color, button_color),
                LineStyle.SOLID,
                "round",
            )
        )
    )
    builder.check_draw_packet(
        fills + body + (triangle,), point_count=points, has_bounds=True
    )


def _fill_packet(
    source: AltiumSchBlanket,
    area_color: int,
    *,
    effective_color: int | None = None,
) -> tuple[dto.DrawPolygons, ...]:
    color = (
        int(source.area_color or 0) if effective_color is None else effective_color
    ) & 0xFFFFFF
    packet: tuple[dto.DrawPolygons, ...] = ()
    if color != (area_color & 0xFFFFFF):
        alpha = 125 if source.transparent and not source.is_collapsed else 255
        packet = (
            _polygon_metadata(
                dto.PolygonFillPaint(
                    brush=solid_brush(color, alpha), fill_rule="alternate"
                )
            ),
        )
    if not source.transparent and not source.is_collapsed:
        packet += (
            _polygon_metadata(
                dto.PolygonFillPaint(brush=solid_brush(color), fill_rule="alternate")
            ),
        )
    return packet


def _polygon_metadata(paint: dto.PolygonPaint) -> dto.DrawPolygons:
    return dto.DrawPolygons(figures_mil=[], paint=paint, source=None, extensions={})


def _outline_count(source: AltiumSchBlanket, figure_count: int) -> int:
    if source.is_collapsed:
        return 4
    if source.line_style is LineStyle.SOLID:
        return figure_count if len(source.vertices) > 2 else 0
    return len(source.vertices)


def _native_outline(
    source: AltiumSchBlanket, button: _NativeSchBounds, count: int
) -> tuple[NativePoint, ...]:
    if not source.is_collapsed:
        return tuple(
            _harness_internal_location(source.vertices[index]) for index in range(count)
        )
    own = _inflate(button, 100_000)
    left, right = min(own.left, own.right), max(own.left, own.right)
    bottom, top = min(own.bottom, own.top), max(own.bottom, own.top)
    return ((left, bottom), (left, top), (right, top), (right, bottom))


def _native_triangle(
    button: _NativeSchBounds, collapsed: bool
) -> tuple[NativePoint, ...]:
    rectangle = _ManagedPaintRectangle.from_bounds(button)
    left = rectangle.x
    right = unchecked_i32(left + rectangle.width)
    top = rectangle.y
    bottom = unchecked_i32(top + rectangle.height)
    middle = _trunc_i32_div(unchecked_i32(left + right), 2)
    if collapsed:
        return ((left, bottom), (right, bottom), (middle, unchecked_i32(top + 100_000)))
    return ((left, top), (right, top), (middle, unchecked_i32(bottom - 100_000)))


def blanket_has_transparent_back(prepared: PreparedBlanket, *, area_color: int) -> bool:
    """Select the managed second fill using actual source and sheet colors."""
    return len(prepared.outline) > 2 and prepared.area_color != (area_color & 0xFFFFFF)


def emit_blanket_transparent_back(
    builder: SceneBuilder, prepared: PreparedBlanket, *, area_color: int
) -> None:
    """Emit only the second fill into the caller's transparent-back group."""
    if blanket_has_transparent_back(prepared, area_color=area_color):
        alpha = 125 if prepared.transparent and not prepared.collapsed else 255
        _fill(builder, prepared, alpha)


def emit_blanket_body(builder: SceneBuilder, prepared: PreparedBlanket) -> None:
    """Emit first fill, normal border and the collapse-button outline."""
    if not prepared.transparent and not prepared.collapsed:
        _fill(builder, prepared, 255)
    _border(builder, prepared)
    # Altium's collapsible polygon drawing draws this outline after the border;
    # the ordinary, editable source's button drawing color is white (or masked).
    triangle_color = _blanket_triangle_color(prepared.color, prepared.button_color)
    builder.polygon(
        prepared.triangle,
        dto.StrokePaint(
            stroke=_stroke(LineWidth.SMALLEST, triangle_color, LineStyle.SOLID, "round")
        ),
    )


def _figure_count(source: AltiumSchBlanket, count: int) -> int:
    if source.is_collapsed or count <= 2:
        return count
    return _canonical_count(source.vertices)


def _point(point: tuple[int, int]) -> Point:
    return _project(_native_point_storage(*point))


def _fill(builder: SceneBuilder, prepared: PreparedBlanket, alpha: int) -> None:
    if len(prepared.outline) > 2:
        builder.polygon(
            prepared.figure,
            dto.PolygonFillPaint(
                brush=solid_brush(prepared.area_color, alpha), fill_rule="alternate"
            ),
        )


def _border(builder: SceneBuilder, prepared: PreparedBlanket) -> None:
    stroke = _stroke(prepared.line_width, prepared.color, prepared.line_style, "round")
    if prepared.line_style is LineStyle.SOLID:
        if len(prepared.outline) > 2:
            builder.polygon(prepared.figure, dto.StrokePaint(stroke=stroke))
    elif prepared.outline:
        for index in range(len(prepared.outline) - 1):
            builder.line(prepared.outline[index], prepared.outline[index + 1], stroke)
        builder.line(prepared.outline[0], prepared.outline[-1], stroke)
