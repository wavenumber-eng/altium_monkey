"""Direct ordinary pin bodies, text and symbols for unplaced SchLib sources."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from altium_monkey.altium_record_sch__pin import AltiumSchPin, _PinTextRenderSpec
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_record_types import LineStyle
from altium_monkey.altium_sch_enums import (
    PinItemMode,
    Rotation90,
)
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from . import generated as dto
from ._errors import SchPaintRenderError
from ._font_metrics import _managed_transformed_line_space_ratio, _resolved_font_metrics
from ._producer import SOURCE_ORIGIN_MIL, STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_pin_text import native_pin_text_anchor, native_pin_text_rotation
from ._producer_pin_symbols import resolve_symbols

if TYPE_CHECKING:
    from ._producer_label import LabelPainter


_LOCAL_ZOOM = 64.0


def compilation_masked_color(area_color: int) -> int:
    """Altium's 50% mid-grey blend for CompileMask-dimmed schematic objects."""
    return sum(
        (128 + _managed_div((((area_color >> shift) & 255) - 128) * 50, 100)) << shift
        for shift in (0, 8, 16)
    )
_DASH: dict[LineStyle, tuple[dto.DashStyle, tuple[float, ...]]] = {
    LineStyle.SOLID: ("solid", ()),
    LineStyle.DASHED: ("dash", (2.0, 2.0)),
    LineStyle.DOTTED: ("dot", (0.0, 2.0)),
    LineStyle.DASH_DOT: ("dash_dot", (2.0, 2.0, 0.0, 2.0)),
}


@dataclass(slots=True)
class PinPainter:
    """Realize ordinary pins with request-local text and symbol transforms."""

    context: _PaintSourceContext
    _font_transforms: dict[str, tuple[float, float]] = field(default_factory=dict)
    _marked_labels: LabelPainter | None = field(default=None, init=False)

    def emit(self, builder: SceneBuilder, pin: AltiumSchPin) -> None:
        if pin.is_hidden:
            # The admitted library header disables the native body, while
            # InternalDraw still appends the actual electrical endpoint hotspot.
            _hotspots(builder, pin)
            return
        _require_plain_pin(pin)
        ctx = self.context
        body = ctx.transform_coord_precise(pin.location)
        hotspot = ctx.transform_coord_precise(pin.get_hot_spot())
        stroke = pin._resolve_pin_stroke(ctx)
        color = int(stroke.removeprefix("#"), 16)
        color_bgr = (color >> 16) | (color & 0xFF00) | ((color & 0xFF) << 16)
        builder.line(
            local_point(*body, sheet_height=ctx.sheet_height),
            local_point(*hotspot, sheet_height=ctx.sheet_height),
            local_stroke(1.0, color_bgr),
        )
        symbols = resolve_symbols(
            pin,
            ctx,
            local_stroke((0.0, 1.0, 3.0, 5.0)[int(pin.symbol_line_width)], color_bgr),
            # SchLib workspace drawing replaces the initial painter surface.
            solid_brush(ctx.sheet_area_color),
        )
        symbols.emit_outer(builder)
        self._name(builder, pin, body, stroke, inner_bounds=symbols.inner_bounds)
        self._designator(builder, pin, body, stroke)
        _hotspots(builder, pin)
        symbols.emit_inner(builder)

    def _name(
        self,
        builder: SceneBuilder,
        pin: AltiumSchPin,
        body: tuple[float, float],
        stroke: str,
        *,
        inner_bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        if "\\" in pin.name:
            self._marked_name(builder, pin, inner_bounds=inner_bounds)
            return
        if (
            self.context.show_pin_names
            and pin.show_name
            and pin.name
            and "\\" not in pin.name
        ):
            _check_plain_output(builder, pin.name)
        spec = pin._resolve_pin_name_render_spec(self.context, stroke)
        if spec is None:
            return
        if inner_bounds is not None or _native_text_required(pin, self.context, spec):
            self._native_text(builder, pin, spec, "name", inner_bounds=inner_bounds)
            return
        _require_horizontal_text(pin, self.context)
        _require_plain_text(spec)
        self._check_text(builder, spec)
        x, y, transform = pin._calculate_pin_name_position(body, self.context, spec)
        if transform is not None:
            raise SchPaintRenderError("render", "unsupported_direct_pin_text_rotation")
        step = _name_baseline_step(pin, spec, self.context, body[1], y)
        self._text(builder, spec, x, y - step)

    def _marked_name(
        self,
        builder: SceneBuilder,
        pin: AltiumSchPin,
        *,
        inner_bounds: tuple[int, int, int, int] | None,
    ) -> None:
        # LabelPainter imports this module's scalar helpers. Resolve the shared
        # native marked-name path only after both modules have initialized.
        from ._producer_label import LabelPainter
        from ._producer_placed_pin_text import _emit_marked_name, _role_header

        header = _role_header(pin, self.context, "name")
        if header is None:
            return
        labels = self._marked_labels
        if labels is None:
            manager = self.context.font_manager
            if manager is None:
                raise SchPaintRenderError("render", "unsupported_direct_document_font")
            labels = LabelPainter(
                manager, self.context._managed_horizontal_system_font_id()
            )
            self._marked_labels = labels
        cache_key = self.context._managed_font_cache_key(header.identifier)
        identity = labels._font_key(header.identifier)
        # Name and designator draws share the same first-use FontInfo state,
        # even when their existing helpers represent its identity differently.
        if cache_key is not None and cache_key in self._font_transforms:
            labels._transforms[identity] = self._font_transforms[cache_key]
        _emit_marked_name(
            builder,
            pin,
            self.context,
            labels,
            header,
            inner_bounds=inner_bounds,
        )
        if cache_key is not None and identity in labels._transforms:
            self._font_transforms[cache_key] = labels._transforms[identity]

    def _designator(
        self,
        builder: SceneBuilder,
        pin: AltiumSchPin,
        body: tuple[float, float],
        stroke: str,
    ) -> None:
        ctx = self.context
        if ctx.show_pin_numbers and pin.show_designator and pin.designator:
            _check_plain_output(builder, pin.designator)
        spec = pin._resolve_pin_designator_render_spec(ctx, stroke)
        if spec is None:
            return
        if _native_text_required(pin, ctx, spec):
            self._native_text(builder, pin, spec, "designator")
            return
        _require_horizontal_text(pin, ctx)
        _require_plain_text(spec)
        self._check_text(builder, spec)
        orient = pin._get_effective_orientation(ctx)
        x, y = pin._get_pin_designator_anchor(body, orient, spec.margin)
        x, y, transform = pin._calculate_pin_designator_position(
            orient,
            spec,
            x,
            y,
            pin._get_designator_baseline_offset(ctx, spec.font_size_px),
            pin._get_designator_descent_offset(spec),
        )
        if transform is not None:
            raise SchPaintRenderError("render", "unsupported_direct_pin_text_rotation")
        self._text(builder, spec, x, y - float(int(spec.font_size_px)))

    def _text(
        self, builder: SceneBuilder, spec: _PinTextRenderSpec, x: float, y: float
    ) -> None:
        ctx = self.context
        settings = spec.settings
        font_id = (
            settings.font_id
            if settings is not None
            and settings.font_mode is PinItemMode.CUSTOM
            and settings.font_id is not None
            else ctx._painter_system_font_id()
        )
        builder.text(
            local_point(x, y, sheet_height=ctx.sheet_height),
            spec.display_text,
            self._font(
                spec, ctx._managed_font_cache_key(font_id), self._font_transforms
            ),
            dto.SolidBrush(color=spec.fill + "ff", extensions={}),
        )

    def _native_text(
        self,
        builder: SceneBuilder,
        pin: AltiumSchPin,
        spec: _PinTextRenderSpec,
        role: Literal["name", "designator"],
        *,
        inner_bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        if spec.display_text != spec.clean_text or any(
            character in spec.display_text for character in "\r\n\t"
        ):
            raise SchPaintRenderError("render", "unsupported_direct_pin_text")
        self._check_text(
            builder, spec, native_pin_text_rotation(pin, self.context, spec)
        )
        anchor = native_pin_text_anchor(
            pin, self.context, spec, role, inner_bounds=inner_bounds
        )
        settings = spec.settings
        font_id = (
            settings.font_id
            if settings is not None
            and settings.font_mode is PinItemMode.CUSTOM
            and settings.font_id is not None
            else self.context._painter_system_font_id()
        )
        builder.text(
            anchor.point_mil,
            spec.display_text,
            self._font(
                spec,
                self.context._managed_font_cache_key(font_id),
                self._font_transforms,
                anchor.rotation_degree,
            ),
            dto.SolidBrush(color=spec.fill + "ff", extensions={}),
        )

    def _check_text(
        self,
        builder: SceneBuilder,
        spec: _PinTextRenderSpec,
        rotation_degree: float = 0.0,
    ) -> None:
        settings = spec.settings
        font_id = (
            settings.font_id
            if settings is not None
            and settings.font_mode is PinItemMode.CUSTOM
            and settings.font_id is not None
            else self.context._painter_system_font_id()
        )
        cache_key = self.context._managed_font_cache_key(font_id)
        # Preview only this font's existing transform, without priming the
        # request cache or copying entries belonging to other painted fonts.
        transforms = (
            {cache_key: self._font_transforms[cache_key]}
            if cache_key is not None and cache_key in self._font_transforms
            else {}
        )
        builder.check_text(
            spec.display_text,
            self._font(spec, cache_key, transforms, rotation_degree),
            dto.SolidBrush(color=spec.fill + "ff", extensions={}),
        )

    def _font(
        self,
        spec: _PinTextRenderSpec,
        cache_key: str | None,
        transform_cache: dict[str, tuple[float, float]],
        rotation_degree: float = 0.0,
    ) -> dto.Font:
        family, localized, ratio = _resolved_font_metrics(
            spec.font_family, spec.is_bold, spec.is_italic
        )
        size_storage = _length_storage(spec.font_size_px)
        rotation = _f32(0.0 if rotation_degree == 0.0 else -rotation_degree)
        ratio = _managed_transformed_line_space_ratio(
            size=size_storage,
            rotation=rotation,
            ratio=ratio,
            transform_cache=transform_cache,
            cache_key=cache_key,
        )
        return dto.Font(
            family=family,
            localized_family=localized,
            size_mil=size_storage / STORAGE_UNITS_PER_MIL,
            rotation_degree=-rotation,
            line_space_ratio=ratio,
            bold=spec.is_bold,
            italic=spec.is_italic,
            underline=False,
            strikeout=False,
            fixed_device_size_px=None,
            extensions={},
        )


def _name_baseline_step(
    pin: AltiumSchPin,
    spec: _PinTextRenderSpec,
    ctx: _PaintSourceContext,
    body_y: float,
    baseline_y: float,
) -> float:
    step = float(int(spec.font_size_px))
    settings = pin.name_settings
    if (
        settings is not None
        and settings.font_mode is PinItemMode.CUSTOM
        and settings.position_mode is PinItemMode.CUSTOM
        and settings.font_id is not None
        and pin._managed_name_uses_plain_pin_bounds()
        and ctx.font_manager is not None
    ):
        source_font = ctx.font_manager.get_font_info(settings.font_id)
        if source_font is not None:
            source_size = float(source_font.get("size", 10.0) or 10.0)
            step = baseline_y - body_y + source_size / 2.0
    return step


def _check_plain_output(builder: SceneBuilder, text: str) -> None:
    # Successful direct pin text is unchanged except native name minus
    # substitution, which replaces one BMP unit with one BMP unit. Control text
    # stays with the existing source capability check, never a raw input budget.
    if not any(character in text for character in "\r\n\t"):
        builder.check_text_input(text)


def _require_plain_pin(pin: AltiumSchPin) -> None:
    if pin.is_hidden:
        raise SchPaintRenderError("render", "unsupported_direct_pin_orientation")


def _require_horizontal_text(pin: AltiumSchPin, context: _PaintSourceContext) -> None:
    if pin._get_effective_orientation(context) not in (
        Rotation90.DEG_0,
        Rotation90.DEG_180,
    ):
        raise SchPaintRenderError("render", "unsupported_direct_pin_text_rotation")


def _native_text_required(
    pin: AltiumSchPin, context: _PaintSourceContext, spec: _PinTextRenderSpec
) -> bool:
    return spec.rotated or pin._get_effective_orientation(context) in (
        Rotation90.DEG_90,
        Rotation90.DEG_270,
    )


def _require_plain_text(spec: _PinTextRenderSpec) -> None:
    if (
        spec.rotated
        or spec.display_text != spec.clean_text
        or any(character in spec.display_text for character in "\r\n\t")
    ):
        raise SchPaintRenderError("render", "unsupported_direct_pin_text")


def local_point(x: float, y: float, *, sheet_height: float) -> tuple[float, float]:
    """Preserve local zoom, managed correction and binary32 point order."""
    stored_x, stored_y = local_point_storage(x, y, sheet_height=sheet_height)
    return (
        stored_x / STORAGE_UNITS_PER_MIL,
        SOURCE_ORIGIN_MIL - stored_y / STORAGE_UNITS_PER_MIL,
    )


def local_point_storage(
    x: float, y: float, *, sheet_height: float
) -> tuple[float, float]:
    """Narrow the local center before extent arithmetic and mil projection."""
    correction = _units_scale() / _LOCAL_ZOOM
    stored_x = _f32((x * _LOCAL_ZOOM) * correction)
    stored_y = _f32(
        ((y - sheet_height) * _LOCAL_ZOOM + _LOCAL_ZOOM * 1000.0) * correction
    )
    return stored_x, stored_y


def local_stroke(
    width: float,
    color_bgr: int,
    *,
    line_join: dto.LineJoin = "round",
    line_style: LineStyle = LineStyle.SOLID,
) -> dto.Stroke:
    """Realize a local drawing-unit pen without a Geometry IR payload."""
    stored = _length_storage(width)
    style, dash = _DASH[line_style]
    return dto.Stroke(
        color=_color(color_bgr),
        transformed_width_mil=stored / STORAGE_UNITS_PER_MIL,
        realized_width_mil=max(1.0, stored) / STORAGE_UNITS_PER_MIL,
        device_pixels_per_mil=STORAGE_UNITS_PER_MIL,
        minimum_device_width_px=1.0,
        thickened=False,
        antialias=True,
        line_join=line_join,
        miter_limit=1000.0,
        start_cap="round",
        end_cap="round",
        dash_cap="round",
        dash_style=style,
        dash_values=list(dash),
        dash_offset=10.0,
        dash_units="stroke_width_multiple",
        extensions={},
    )


def solid_brush(color_bgr: int, alpha: int = 255) -> dto.SolidBrush:
    return dto.SolidBrush(color=_color(color_bgr, alpha), extensions={})


def _color(color: int, alpha: int = 255) -> dto.Color:
    return f"#{color & 255:02x}{(color >> 8) & 255:02x}{(color >> 16) & 255:02x}{alpha:02x}"


def _length_storage(value: float) -> float:
    return _f32(value * _units_scale())


def _units_scale() -> float:
    return _f32(_LOCAL_ZOOM / 100_000.0) * 100_000.0


def _f32(value: float) -> float:
    if not math.isfinite(value):
        raise SchPaintRenderError("render", "unrepresentable_direct_scalar")
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError as error:
        raise SchPaintRenderError("render", "unrepresentable_direct_scalar") from error


def _hotspots(builder: SceneBuilder, pin: AltiumSchPin) -> None:
    point = pin.get_hot_spot()
    x = _f32(point.x_mils * STORAGE_UNITS_PER_MIL)
    y = _f32((SOURCE_ORIGIN_MIL - point.y_mils) * STORAGE_UNITS_PER_MIL)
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
    paint = dto.FillPaint(brush=solid_brush(_hotspot_color()))
    for x1, y1, x2, y2 in rectangles:
        rect = (
            x1 / STORAGE_UNITS_PER_MIL,
            SOURCE_ORIGIN_MIL - y2 / STORAGE_UNITS_PER_MIL,
            x2 / STORAGE_UNITS_PER_MIL,
            SOURCE_ORIGIN_MIL - y1 / STORAGE_UNITS_PER_MIL,
        )
        builder.rectangle(rect, paint)


def _hotspot_color() -> int:
    # Ordinary SchLib sources have no sheet record. Keep the painter's default
    # background and its floor division, rather than the SVG mixer's truncation.
    result = 0
    for shift in (0, 8, 16):
        channel = (15_780_518 >> shift) & 0xFF
        background = (16_317_695 >> shift) & 0xFF
        result |= (channel + (background - channel) * 75 // 100) << shift
    return result
