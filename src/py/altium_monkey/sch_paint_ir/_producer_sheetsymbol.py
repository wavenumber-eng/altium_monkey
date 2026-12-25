"""Native ordinary sheet-symbol bodies and their bound text fields."""

from __future__ import annotations

from dataclasses import dataclass

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_record_sch__file_name import AltiumSchFileName
from altium_monkey.altium_record_sch__sheet_name import AltiumSchSheetName
from altium_monkey.altium_record_sch__sheet_symbol_child_label import (
    AltiumSchSheetSymbolChildLabel,
)
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from altium_monkey.altium_record_types import CoordPoint
from altium_monkey._sch_paint_source_context import _SourcePaintColorMode

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_images import ImagePainter, _image_rectangle
from ._producer_label import (
    LabelPainter,
    _justified_corner,
    _label_bounds,
    _readable_orientation,
    _rotate,
)
from ._producer_shape_native import _realize
from ._producer_wires import emit_native_line

type NativePoint = tuple[int, int]
type SheetField = AltiumSchSheetName | AltiumSchFileName


@dataclass(frozen=True, slots=True)
class SheetSymbolPaintContext:
    """Qualified caller policy, separate from the stored sheet-symbol fields."""

    is_multichannel: bool
    fill: dto.SolidBrush
    stroke: dto.Stroke
    paint_color_mode: _SourcePaintColorMode | None = None
    is_metafile: bool | None = None
    recycle_image_opacity: float | None = None
    recycle_image_grayscale: bool | None = None


@dataclass(frozen=True, slots=True)
class PreparedSheetSymbol:
    """Read-only native body facts; the caller retains actual child ownership."""

    source: AltiumSchSheetSymbol
    location: NativePoint
    width: int
    height: int


def prepare_sheet_symbol(source: AltiumSchSheetSymbol) -> PreparedSheetSymbol:
    """Read an ordinary symbol without changing its source or owned records."""
    if source.symbol_type not in ("Normal", "Device Sheet", "Design Item"):
        raise SchPaintRenderError("render", "unsupported_direct_sheet_symbol_type")
    return PreparedSheetSymbol(
        source,
        (
            managed_internal_coord(source.location.x, source.location.x_frac),
            managed_internal_coord(source.location.y, source.location.y_frac),
        ),
        managed_internal_coord(source.x_size, source.x_size_frac),
        managed_internal_coord(source.y_size, source.y_size_frac),
    )


def emit_sheet_symbol_body(
    builder: SceneBuilder,
    symbol: PreparedSheetSymbol,
    context: SheetSymbolPaintContext,
    *,
    images: ImagePainter | None = None,
    editor_artwork: bool = True,
) -> None:
    """Emit the native body inside the caller's nested self source group."""
    if context.is_multichannel and not symbol.source.is_solid:
        _open_stack(builder, symbol, context)
    else:
        steps = (2, 1, 0) if context.is_multichannel else (0,)
        for step in steps:
            location = (
                unchecked_i32(symbol.location[0] + step * 200_000),
                unchecked_i32(symbol.location[1] - step * 200_000),
            )
            _rectangle(builder, symbol, location, context)
    _emit_recycle(builder, symbol, context, images, editor_artwork)


def _rectangle(
    builder: SceneBuilder,
    symbol: PreparedSheetSymbol,
    location: NativePoint,
    context: SheetSymbolPaintContext,
) -> None:
    x, y = location
    other = unchecked_i32(x + symbol.width), unchecked_i32(y - symbol.height)
    rect, radius = _realize(
        ((x + other[0]) / 2.0, (y + other[1]) / 2.0),
        (abs(other[0] - x) / 2.0, abs(other[1] - y) / 2.0),
        (500_000.0, 500_000.0) if symbol.source._draws_as_device_sheet else (0.0, 0.0),
    )
    if symbol.source.is_solid:
        builder.rectangle(rect, dto.FillPaint(brush=context.fill), radius_mil=radius)
    builder.rectangle(rect, dto.StrokePaint(stroke=context.stroke), radius_mil=radius)


def _emit_recycle(
    builder: SceneBuilder,
    symbol: PreparedSheetSymbol,
    context: SheetSymbolPaintContext,
    images: ImagePainter | None,
    editor_artwork: bool,
) -> None:
    if not symbol.source._draws_as_device_sheet or not editor_artwork:
        return
    if context.paint_color_mode is _SourcePaintColorMode.MONOCHROME:
        return
    _require_recycle_context(context)
    if images is None:
        raise SchPaintRenderError("render", "missing_direct_sheet_image_painter")
    assert context.recycle_image_opacity is not None
    images.recycle(
        builder,
        _recycle_rectangle(symbol),
        opacity=context.recycle_image_opacity,
    )


def _require_recycle_context(context: SheetSymbolPaintContext) -> None:
    if (
        context.paint_color_mode is None
        or context.is_metafile is None
        or context.recycle_image_opacity is None
        or context.recycle_image_grayscale is None
    ):
        raise SchPaintRenderError("render", "missing_direct_sheet_image_context")
    if context.is_metafile:
        raise SchPaintRenderError("render", "unsupported_direct_sheet_image_metafile")
    if (
        context.paint_color_mode is _SourcePaintColorMode.GRAYSCALE
        or context.recycle_image_grayscale
    ):
        raise SchPaintRenderError("render", "unsupported_direct_sheet_image_grayscale")


def _recycle_rectangle(
    symbol: PreparedSheetSymbol,
) -> tuple[float, float, float, float]:
    width = (0, 100_000, 300_000, 500_000)[int(symbol.source.line_width)]
    margin = unchecked_i32(max(100_000, width) * 2)
    side = min(
        unchecked_i32(symbol.width - 2 * margin),
        unchecked_i32(symbol.height - 2 * margin),
    )
    x, y = symbol.location
    left = unchecked_i32(x + _half(symbol.width) - _half(side))
    top = unchecked_i32(y - _half(symbol.height) + _half(side))
    return _image_rectangle(
        _coordinate(left, top),
        _coordinate(unchecked_i32(left + side), unchecked_i32(top - side)),
    )


from ._artwork import _half


def _coordinate(x: int, y: int) -> CoordPoint:
    coarse_x, fraction_x = divmod(x, 100_000)
    coarse_y, fraction_y = divmod(y, 100_000)
    return CoordPoint(coarse_x, coarse_y, fraction_x, fraction_y)


def _open_stack(
    builder: SceneBuilder, symbol: PreparedSheetSymbol, context: SheetSymbolPaintContext
) -> None:
    _rectangle(builder, symbol, symbol.location, context)
    x, y = symbol.location
    right, bottom = unchecked_i32(x + symbol.width), unchecked_i32(y - symbol.height)
    # Altium's non-solid multichannel drawing appends four exposed segments for each
    # layer.
    for step in (1, 2):
        offset, previous = step * 200_000, (step - 1) * 200_000
        points = (
            (unchecked_i32(right + previous), unchecked_i32(y - offset)),
            (unchecked_i32(right + offset), unchecked_i32(y - offset)),
            (unchecked_i32(right + offset), unchecked_i32(bottom - offset)),
            (unchecked_i32(x + offset), unchecked_i32(bottom - offset)),
            (unchecked_i32(x + offset), unchecked_i32(bottom - previous)),
        )
        for start, end in zip(points, points[1:], strict=False):
            emit_native_line(builder, start, end, context.stroke)


def emit_sheet_field(
    builder: SceneBuilder,
    source: AltiumSchSheetSymbolChildLabel,
    labels: LabelPainter,
    *,
    display_text: str,
    effective_color: int,
    visible: bool,
) -> None:
    """Draw one actual bound ComplexText child in shared font chronology."""
    if not visible or not display_text:
        return
    if source.text_horz_anchor or source.text_vert_anchor:
        raise SchPaintRenderError("render", "unsupported_direct_sheet_field_layout")
    orientation = int(source.orientation)
    display_turn = _readable_orientation(
        orientation, labels.display_strings_as_rotated
    )
    angle = display_turn * 90.0
    labels.check_output(
        builder, display_text, source.font_id, effective_color, rotation=angle
    )
    width, height = labels.measure(display_text, source.font_id)
    bounds = _label_bounds(source, round(width), round(height))
    x, y = _justified_corner(
        bounds,
        orientation,
        display_strings_as_rotated=labels.display_strings_as_rotated,
    )
    labels.draw(
        builder,
        display_text,
        source.font_id,
        _rotate((x, y + height), (x, y), angle),
        effective_color,
        rotation=angle,
    )
