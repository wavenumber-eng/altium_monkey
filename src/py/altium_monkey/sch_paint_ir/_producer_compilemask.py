"""Direct native compile-mask borders, translucent fills and collapse buttons."""

from __future__ import annotations

from dataclasses import dataclass

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_record_sch__compile_mask import AltiumSchCompileMask
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_record_types import LineStyle, LineWidth

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project

type NativeRect = tuple[int, int, int, int]
type Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class CompileMaskPaintContext:
    """Caller-qualified managed pass and effective collapse-button color."""

    is_meta_file: bool
    transparent_back_available: bool
    effective_button_color: int
    effective_color: int | None = None
    effective_area_color: int | None = None

    @property
    def defer_fill(self) -> bool:
        return self.is_meta_file and self.transparent_back_available


@dataclass(frozen=True, slots=True)
class _DrawingRectangle:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return unchecked_i32(self.x + self.width)

    @property
    def bottom(self) -> int:
        return unchecked_i32(self.y + self.height)


def emit_compilemask_body(
    builder: SceneBuilder,
    source: AltiumSchCompileMask,
    context: CompileMaskPaintContext,
) -> None:
    """Emit the ordinary border, conditional fill and contained button phases."""
    _check_source(source)
    bounds = _own_rectangle(source)
    button = _button_rectangle(bounds)
    paints = _body_paints(source, context, button is not None)
    body_phases = 1 if context.defer_fill else 2
    builder.check_draw_packet(
        tuple(_skeleton(paint) for paint in paints),
        point_count=body_phases * 4 + (6 if button is not None else 0),
        has_bounds=True,
    )
    points = _body_points(bounds)
    for paint in paints[:body_phases]:
        builder.polygon(points, paint)
    if button is not None:
        marker = _button_points(button, source.is_collapsed)
        for paint in paints[body_phases:]:
            builder.polygon(marker, paint)


def emit_compilemask_back_fill(
    builder: SceneBuilder,
    source: AltiumSchCompileMask,
    context: CompileMaskPaintContext,
) -> None:
    """Fill a caller-owned derived group only under the managed metafile gate."""
    _check_source(source)
    if not context.defer_fill:
        raise SchPaintRenderError("render", "unsupported_direct_compile_mask_pass")
    paint = _area_paint(source, context)
    builder.check_draw_packet((_skeleton(paint),), point_count=4, has_bounds=True)
    builder.polygon(_body_points(_own_rectangle(source)), paint)


def _check_source(source: AltiumSchCompileMask) -> None:
    if type(source) is not AltiumSchCompileMask:
        raise SchPaintRenderError("render", "unsupported_direct_compile_mask")


def _own_rectangle(source: AltiumSchCompileMask) -> NativeRect:
    location, corner = source.location, source.corner
    left = managed_internal_coord(location.x, location.x_frac)
    bottom = managed_internal_coord(location.y, location.y_frac)
    right = managed_internal_coord(corner.x, corner.x_frac)
    top = managed_internal_coord(corner.y, corner.y_frac)
    if not source.is_collapsed:
        return left, bottom, right, top
    # SchCollapsibleRectangle normalizes the persisted corners before making
    # the fixed collapsed box. Subsequent fields retain unchecked Int32 math.
    left, top = min(left, right), max(bottom, top)
    return left, unchecked_i32(top - 1_000_000), unchecked_i32(left + 1_000_000), top


def _drawing_rectangle(bounds: NativeRect) -> _DrawingRectangle:
    left, bottom, right, top = bounds
    return _DrawingRectangle(
        min(left, right),
        min(bottom, top),
        _math_abs(unchecked_i32(left - right)),
        _math_abs(unchecked_i32(bottom - top)),
    )


from .._sch_managed_numeric import abs_safe_i32 as _math_abs


def _button_rectangle(bounds: NativeRect) -> _DrawingRectangle | None:
    left, _, _, top = bounds
    button = _drawing_rectangle(
        (
            unchecked_i32(left + 100_000),
            unchecked_i32(top - 900_000),
            unchecked_i32(left + 900_000),
            unchecked_i32(top - 100_000),
        )
    )
    own = _drawing_rectangle(bounds)
    # System.Drawing.Rectangle.Inflate changes X/Y and Width/Height, rather
    # than renormalizing endpoints. Overflow can therefore change Contains.
    inflated = _DrawingRectangle(
        unchecked_i32(own.x - 1),
        unchecked_i32(own.y - 1),
        unchecked_i32(own.width + 2),
        unchecked_i32(own.height + 2),
    )
    return button if _contains(inflated, button) else None


def _contains(outer: _DrawingRectangle, inner: _DrawingRectangle) -> bool:
    return (
        outer.x <= inner.x
        and inner.right <= outer.right
        and outer.y <= inner.y
        and inner.bottom <= outer.bottom
    )


def _body_points(bounds: NativeRect) -> tuple[Point, ...]:
    left, bottom, right, top = bounds
    left, right = min(left, right), max(left, right)
    bottom, top = min(bottom, top), max(bottom, top)
    return (
        _point(left, bottom),
        _point(left, top),
        _point(right, top),
        _point(right, bottom),
    )


def _button_points(rect: _DrawingRectangle, collapsed: bool) -> tuple[Point, ...]:
    middle = _managed_div(unchecked_i32(rect.x + rect.right), 2)
    if collapsed:
        return (
            _point(rect.x, rect.bottom),
            _point(rect.right, rect.bottom),
            _point(middle, unchecked_i32(rect.y + 100_000)),
        )
    return (
        _point(rect.x, rect.y),
        _point(rect.right, rect.y),
        _point(middle, unchecked_i32(rect.bottom - 100_000)),
    )


def _point(x: int, y: int) -> Point:
    return _project(_native_point_storage(x, y))


def _body_paints(
    source: AltiumSchCompileMask,
    context: CompileMaskPaintContext,
    has_button: bool,
) -> tuple[dto.PolygonPaint, ...]:
    border_color = (
        int(source.color or 0)
        if context.effective_color is None
        else context.effective_color
    )
    area_color = (
        int(source.area_color or 0)
        if context.effective_area_color is None
        else context.effective_area_color
    )
    paints: tuple[dto.PolygonPaint, ...] = (
        dto.StrokePaint(
            stroke=_stroke(source.line_width, border_color, LineStyle.SOLID, "round")
        ),
    )
    if not context.defer_fill:
        paints += (_area_paint(source, context),)
    if has_button:
        button_color = context.effective_button_color
        paints += (
            dto.StrokePaint(
                stroke=_stroke(
                    LineWidth.SMALLEST,
                    _color_split(border_color, button_color, 0.2),
                    LineStyle.SOLID,
                    "round",
                )
            ),
            dto.PolygonFillPaint(
                brush=solid_brush(_color_split(area_color, button_color, 0.8)),
                fill_rule="alternate",
            ),
        )
    return paints


def _area_paint(
    source: AltiumSchCompileMask, context: CompileMaskPaintContext | None = None
) -> dto.PolygonFillPaint:
    area_color = (
        int(source.area_color or 0)
        if context is None or context.effective_area_color is None
        else context.effective_area_color
    )
    return dto.PolygonFillPaint(
        brush=solid_brush(area_color, 125), fill_rule="alternate"
    )


def _color_split(first: int, second: int, scale: float) -> int:
    result = 0
    for shift in (0, 8, 16):
        first_channel = (first >> shift) & 255
        second_channel = (second >> shift) & 255
        channel = min(first_channel, second_channel) + round(
            abs(first_channel - second_channel) * scale
        )
        result |= channel << shift
    return result


from ._producer_blanket import _polygon_metadata as _skeleton
