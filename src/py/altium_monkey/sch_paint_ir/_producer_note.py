"""Direct ordinary Note painting in the native document frame."""

from __future__ import annotations

import msgspec

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_record_sch__note import AltiumSchNote
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_record_types import LineStyle
from altium_monkey.altium_serializer import AltiumSerializer, Fields

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_label import LabelPainter
from ._producer_pin import solid_brush
from ._producer_pie_native import _canonical_count
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project
from ._producer_textframe import (
    NativeRect,
    _drawing_rect,
    _math_abs,
    _native,
    emit_frame_text,
)

type NativePoint = tuple[int, int]
type NativeBounds = tuple[int, int, int, int]

_FOLD = 1_000_000
_BUTTON_OFFSET = 100_000
_BUTTON_SIZE = 400_000
_SHADOW_OFFSET = (200_000, -200_000)


def emit_note(
    builder: SceneBuilder,
    source: AltiumSchNote,
    labels: LabelPainter,
    *,
    display_text: str,
    area_color: int,
) -> None:
    """Emit an ordinary Note's native shadow, text, fold and collapse button."""
    bounds = _bounds(source)
    color = int(source.color or 0)
    fill = int(source.area_color or 0)
    # Altium's note drawing resolves FontInfo before any body item, including a
    # collapsed note; the text-only engine receives that same resolved font.
    font = labels._font(source.font_id)
    points = _vertices(bounds)
    shadow_fill = _modify_color(85, _color_split(fill, 0, 0.2), area_color)
    shadow_line = _modify_color(75, _color_split(color, 0, 0.2), area_color)
    _figure(
        builder,
        source,
        _offset(points, _SHADOW_OFFSET),
        shadow_fill,
        shadow_line,
        alpha=125,
    )
    _figure(builder, source, points, fill, color)
    if not source.collapsed:
        emit_frame_text(
            builder,
            source,
            labels,
            display_text=display_text,
            font=font,
            native_rect=_drawing_rect(_text_rect(source, bounds)),
        )
    fold_fill, fold_line = _fold_colors(source.collapsed, fill, color, area_color)
    _figure(builder, source, _corner_vertices(bounds), fold_fill, fold_line)
    _figure(
        builder,
        source,
        _button_vertices(bounds, source.collapsed),
        _color_split(fill, 0x0000FF, 0.8),
        _color_split(color, 0x0000FF, 0.2),
    )


def note_margin_native(source: AltiumSchNote) -> int:
    """Apply Altium's note import's actual coordinate default to unchanged imported
    data."""
    unchanged = (
        source.text_margin == source._source_text_margin
        and source.text_margin_frac == source._source_text_margin_frac
    )
    if source._raw_record is not None and unchanged:
        whole, fraction, _ = AltiumSerializer().read_coord(
            source._raw_record, Fields.TEXT_MARGIN.canonical
        )
        return managed_internal_coord(whole, fraction) if whole or fraction else 500_000
    return managed_internal_coord(source.text_margin, source.text_margin_frac)


def _bounds(source: AltiumSchNote) -> NativeBounds:
    x1, y1 = _native(source.location)
    x2, y2 = _native(source.corner)
    if source.collapsed:
        x1 = min(x1, x2)
        x2 = unchecked_i32(x1 + _FOLD)
        y2 = max(y1, y2)
        y1 = unchecked_i32(y2 - _FOLD)
    left, top = min(x1, x2), min(y1, y2)
    width = _math_abs(unchecked_i32(x1 - x2))
    height = _math_abs(unchecked_i32(y2 - y1))
    return left, top, unchecked_i32(left + width), unchecked_i32(top + height)


def _text_rect(source: AltiumSchNote, bounds: NativeBounds) -> NativeRect:
    left, top, right, bottom = bounds
    width, height = unchecked_i32(right - left), unchecked_i32(bottom - top)
    margin = unchecked_i32(
        (0, 100_000, 300_000, 500_000)[int(source.line_width)]
        + note_margin_native(source)
    )
    x = min(unchecked_i32(left + margin), _managed_div(unchecked_i32(left + right), 2))
    y = min(unchecked_i32(top + margin), _managed_div(unchecked_i32(top + bottom), 2))
    return (
        x,
        y,
        max(0, unchecked_i32(width - unchecked_i32(2 * margin))),
        max(0, unchecked_i32(height - unchecked_i32(2 * margin))),
    )


def _vertices(bounds: NativeBounds) -> tuple[NativePoint, ...]:
    left, top, right, bottom = bounds
    return (
        (left, top),
        (left, bottom),
        (right, bottom),
        (right, unchecked_i32(top + _FOLD)),
        (unchecked_i32(right - _FOLD), top),
    )


def _corner_vertices(bounds: NativeBounds) -> tuple[NativePoint, ...]:
    _, top, right, _ = bounds
    return (
        (unchecked_i32(right - _FOLD), unchecked_i32(top + _FOLD)),
        (unchecked_i32(right - _FOLD), top),
        (right, unchecked_i32(top + _FOLD)),
    )


def _button_vertices(bounds: NativeBounds, collapsed: bool) -> tuple[NativePoint, ...]:
    left, _, _, bottom = bounds
    x1 = unchecked_i32(left + _BUTTON_OFFSET)
    x2 = unchecked_i32(x1 + _BUTTON_SIZE)
    y1 = unchecked_i32(bottom - _BUTTON_OFFSET - _BUTTON_SIZE)
    y2 = unchecked_i32(bottom - _BUTTON_OFFSET)
    middle = _managed_div(unchecked_i32(x1 + x2), 2)
    if collapsed:
        return (x1, y2), (x2, y2), (middle, unchecked_i32(y1 + _BUTTON_OFFSET))
    return (x1, y1), (x2, y1), (middle, unchecked_i32(y2 - _BUTTON_OFFSET))


def _offset(
    points: tuple[NativePoint, ...], delta: NativePoint
) -> tuple[NativePoint, ...]:
    return tuple(
        (unchecked_i32(x + delta[0]), unchecked_i32(y + delta[1])) for x, y in points
    )


def _color_split(first: int, second: int, scale: float) -> int:
    result = 0
    for shift in (0, 8, 16):
        a, b = (first >> shift) & 0xFF, (second >> shift) & 0xFF
        channel = min(a, b) + round(abs(b - a) * scale)
        result |= (channel & 0xFF) << shift
    return result


def _modify_color(percent: int, color: int, background: int) -> int:
    result = 0
    for shift in (0, 8, 16):
        channel, back = (color >> shift) & 0xFF, (background >> shift) & 0xFF
        channel += _managed_div((back - channel) * percent, 100)
        result |= (channel & 0xFF) << shift
    return result


def _fold_colors(
    collapsed: bool, fill: int, color: int, background: int
) -> tuple[int, int]:
    if collapsed:
        return fill, color
    return (
        _modify_color(75, _color_split(fill, 0, 0.8), background),
        _modify_color(75, _color_split(color, 0, 0.2), background),
    )


def _figure(
    builder: SceneBuilder,
    source: AltiumSchNote,
    vertices: tuple[NativePoint, ...],
    fill: int,
    color: int,
    *,
    alpha: int = 255,
) -> None:
    # Implicit closure is selected after native storage projection, before
    # charging the two figures or allocating their retained point tuple.
    count = _canonical_count(
        _project(_native_point_storage(*point)) for point in vertices
    )
    fill_paint = dto.PolygonFillPaint(
        brush=solid_brush(fill, alpha), fill_rule="alternate"
    )
    pen = msgspec.structs.replace(
        _stroke(source.line_width, color, LineStyle.SOLID, "round"),
        color=solid_brush(color, alpha).color,
    )
    stroke_paint = dto.StrokePaint(stroke=pen)
    packet = (
        dto.DrawPolygons(figures_mil=[], paint=fill_paint, source=None, extensions={}),
        dto.DrawPolygons(
            figures_mil=[], paint=stroke_paint, source=None, extensions={}
        ),
    )
    builder.check_draw_packet(packet, point_count=2 * count, has_bounds=True)
    points = tuple(
        _project(_native_point_storage(*vertices[index])) for index in range(count)
    )
    builder.polygon(points, fill_paint)
    builder.polygon(points, stroke_paint)
