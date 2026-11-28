"""Native integer alignment for direct plain schematic pin text."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from altium_monkey.altium_record_sch__pin import (
    AltiumSchPin,
    PinTextSettings,
    _managed_pin_text_bounds,
    _PinTextRenderSpec,
)
from altium_monkey.altium_sch_enums import PinItemMode, PinTextAnchor, Rotation90
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from ._font_metrics import _f32
from ._producer import SOURCE_ORIGIN_MIL, STORAGE_UNITS_PER_MIL


@dataclass(frozen=True, slots=True)
class RealizedPinText:
    """A detached canonical point and its realized text rotation."""

    point_mil: tuple[float, float]
    rotation_degree: float


@dataclass(frozen=True, slots=True)
class NativePinTextLayout:
    """Native aligned text coordinates before document projection."""

    native_anchor: tuple[float, float]
    rotation_degree: float


def native_pin_text_rotation(
    pin: AltiumSchPin, context: _PaintSourceContext, spec: _PinTextRenderSpec
) -> float:
    """Resolve the emitted font turn without measuring or realizing an anchor."""
    orientation = pin._get_effective_orientation(context)
    return 90.0 if _vertical(_text_rotation(pin, orientation, spec)) else 0.0


def native_pin_text_settings_rotation(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    settings: PinTextSettings | None,
) -> float:
    """Resolve the emitted turn from actual settings before text measurement."""
    orientation = pin._get_effective_orientation(context)
    return 90.0 if _vertical(_settings_rotation(pin, orientation, settings)) else 0.0


def native_pin_text_anchor(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    spec: _PinTextRenderSpec,
    role: Literal["name", "designator"],
    *,
    inner_bounds: tuple[int, int, int, int] | None = None,
) -> RealizedPinText:
    """Apply native bounds, float alignment and quarter-turn before projection."""
    layout = native_pin_text_layout(pin, context, spec, role, inner_bounds=inner_bounds)
    x, y = layout.native_anchor
    zoom = _f32(64.0 / 100_000.0)
    stored_x = _f32(x * zoom)
    stored_y = _f32((100_000_000.0 - y) * zoom)
    return RealizedPinText(
        (
            stored_x / STORAGE_UNITS_PER_MIL,
            SOURCE_ORIGIN_MIL - stored_y / STORAGE_UNITS_PER_MIL,
        ),
        layout.rotation_degree,
    )


def native_pin_text_layout(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    spec: _PinTextRenderSpec,
    role: Literal["name", "designator"],
    *,
    inner_bounds: tuple[int, int, int, int] | None = None,
) -> NativePinTextLayout:
    """Apply the managed role alignment in the source's native frame."""
    orientation = pin._get_effective_orientation(context)
    rotation = _text_rotation(pin, orientation, spec)
    relative = _vertical(orientation) != _vertical(rotation)
    horizontal, vertical = _margins(spec, role)
    if role == "name":
        origin, factor, bottom = _name_alignment(
            pin,
            orientation,
            horizontal,
            vertical,
            relative,
            _font_size(context, spec),
            inner_bounds=inner_bounds,
        )
    else:
        origin = _designator_origin(pin, orientation, horizontal, vertical, relative)
        factor = float(
            not (relative and not _vertical(orientation))
            and (relative or orientation in (Rotation90.DEG_180, Rotation90.DEG_270))
        )
        bottom = not relative or orientation in (Rotation90.DEG_90, Rotation90.DEG_180)
    width, height = _bounds(context, spec)
    dx = -_f32(width * factor)
    dy = height if bottom else 0.0
    dx, dy = _rotate(dx, dy, rotation)
    x, y = origin[0] + dx, origin[1] + dy
    return NativePinTextLayout((x, y), 90.0 if _vertical(rotation) else 0.0)


def native_pin_name_frame(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    spec: _PinTextRenderSpec,
    *,
    inner_bounds: tuple[int, int, int, int] | None = None,
) -> tuple[tuple[int, int], Literal["left", "center", "right"], bool, int]:
    """Return the native name origin before marked and clean text alignment."""
    orientation = pin._get_effective_orientation(context)
    rotation = _text_rotation(pin, orientation, spec)
    relative = _vertical(orientation) != _vertical(rotation)
    horizontal, vertical = _margins(spec, "name")
    origin, factor, bottom = _name_alignment(
        pin,
        orientation,
        horizontal,
        vertical,
        relative,
        _font_size(context, spec),
        inner_bounds=inner_bounds,
    )
    alignment: Literal["left", "center", "right"] = (
        "center" if factor == 0.5 else "right" if factor else "left"
    )
    return origin, alignment, bottom, 1 if _vertical(rotation) else 0


def _name_alignment(
    pin: AltiumSchPin,
    orientation: Rotation90,
    horizontal: int,
    vertical: int,
    relative: bool,
    font_size: float,
    *,
    inner_bounds: tuple[int, int, int, int] | None,
) -> tuple[tuple[int, int], float, bool]:
    origin = _name_origin(
        pin,
        orientation,
        horizontal,
        vertical,
        relative,
        font_size,
        inner_bounds=inner_bounds,
    )
    factor = (
        0.5 if relative else float(orientation in (Rotation90.DEG_0, Rotation90.DEG_90))
    )
    bottom = not (relative and orientation in (Rotation90.DEG_90, Rotation90.DEG_180))
    return origin, factor, bottom


def _text_rotation(
    pin: AltiumSchPin, orientation: Rotation90, spec: _PinTextRenderSpec
) -> Rotation90:
    return _settings_rotation(pin, orientation, spec.settings)


def _settings_rotation(
    pin: AltiumSchPin, orientation: Rotation90, settings: PinTextSettings | None
) -> Rotation90:
    relative = Rotation90.DEG_0
    anchor = orientation
    if settings is not None and settings.position_mode is PinItemMode.CUSTOM:
        relative = settings.rotation
        if settings.rotation_anchor is PinTextAnchor.COMPONENT:
            anchor = pin._get_parent_orientation()
    return (
        Rotation90.DEG_90
        if _vertical(relative) != _vertical(anchor)
        else Rotation90.DEG_0
    )


def _vertical(orientation: Rotation90) -> bool:
    return orientation in (Rotation90.DEG_90, Rotation90.DEG_270)


def _margins(
    spec: _PinTextRenderSpec, role: Literal["name", "designator"]
) -> tuple[int, int]:
    settings = spec.settings
    if settings is None or settings.position_mode is PinItemMode.DEFAULT:
        # The ordinary context's fixed imperial preferences, in native units.
        return (500_000 if role == "name" else 800_000), 0
    return (
        (settings.position_margin or 0) * 100_000
        + (settings.position_margin_frac or 0),
        (settings.position_vertical_margin or 0) * 100_000
        + (settings.position_vertical_margin_frac or 0),
    )


def _location(pin: AltiumSchPin) -> tuple[int, int]:
    return (
        pin.location.x * 100_000 + pin.location.x_frac,
        pin.location.y * 100_000 + pin.location.y_frac,
    )


def _name_origin(
    pin: AltiumSchPin,
    orientation: Rotation90,
    horizontal: int,
    vertical: int,
    relative: bool,
    font_size: float,
    *,
    inner_bounds: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    if inner_bounds is not None:
        return _bounded_name_origin(
            orientation, horizontal, vertical, relative, font_size, inner_bounds
        )
    x, y = _location(pin)
    if orientation is Rotation90.DEG_0:
        x, y = x - 200_000 - horizontal, y + vertical
    elif orientation is Rotation90.DEG_90:
        x, y = x - vertical, y - 200_000 - horizontal
    elif orientation is Rotation90.DEG_180:
        x, y = x + 200_000 + horizontal, y + vertical
    else:
        x, y = x - vertical, y + 200_000 + horizontal
    # Plain pin bounds have symmetric perpendicular extents about location.
    x, y = int(_f32(x)), int(_f32(y))
    if not relative:
        half = int(font_size / 2.0)
        if _vertical(orientation):
            x += half
        else:
            y -= half
    return x, y


def _bounded_name_origin(
    orientation: Rotation90,
    horizontal: int,
    vertical: int,
    relative: bool,
    font_size: float,
    bounds: tuple[int, int, int, int],
) -> tuple[int, int]:
    left, top, right, bottom = bounds
    if orientation is Rotation90.DEG_0:
        x, y = left - horizontal, int((top + bottom) / 2) + vertical
    elif orientation is Rotation90.DEG_90:
        x, y = int((left + right) / 2) - vertical, top - horizontal
    elif orientation is Rotation90.DEG_180:
        x, y = right + horizontal, int((top + bottom) / 2) + vertical
    else:
        x, y = int((left + right) / 2) - vertical, bottom + horizontal
    x, y = int(_f32(x)), int(_f32(y))
    if not relative:
        half = int(font_size / 2.0)
        if _vertical(orientation):
            x += half
        else:
            y -= half
    return x, y


def _designator_origin(
    pin: AltiumSchPin,
    orientation: Rotation90,
    horizontal: int,
    vertical: int,
    relative: bool,
) -> tuple[int, int]:
    x, y = _location(pin)
    vertical = (
        -vertical
        if orientation in (Rotation90.DEG_180, Rotation90.DEG_270)
        else vertical
    )
    dx, dy = _rotate(horizontal, vertical, orientation)
    x, y = x + int(dx), y + int(dy)
    if relative:
        if _vertical(orientation):
            x -= 200_000
        else:
            y += 200_000
    return x, y


def _rotate(x: float, y: float, orientation: Rotation90) -> tuple[float, float]:
    if orientation is Rotation90.DEG_90:
        return -y, x
    if orientation is Rotation90.DEG_180:
        return -x, -y
    if orientation is Rotation90.DEG_270:
        return y, -x
    return x, y


def _font_id(context: _PaintSourceContext, spec: _PinTextRenderSpec) -> int:
    settings = spec.settings
    if (
        settings is not None
        and settings.font_mode is PinItemMode.CUSTOM
        and settings.font_id is not None
    ):
        return settings.font_id
    return context._painter_system_font_id()


def _font_size(context: _PaintSourceContext, spec: _PinTextRenderSpec) -> float:
    manager = context.font_manager
    source = (
        manager.get_font_info(context._resolve_font_id(_font_id(context, spec)))
        if manager is not None
        else None
    )
    return (
        float(source.get("size", 10.0) or 10.0) * 100_000.0
        if source is not None
        else 1_000_000.0
    )


def _bounds(
    context: _PaintSourceContext, spec: _PinTextRenderSpec
) -> tuple[float, float]:
    width, height = _managed_pin_text_bounds(
        context,
        spec.display_text,
        font_id=_font_id(context, spec),
        font_name=spec.font_family,
        font_size_px=spec.font_size_px,
        bold=spec.is_bold,
        italic=spec.is_italic,
    )
    # Restore the helper's native binary32 products before float alignment.
    return _f32(width * 100_000.0), _f32(height * 100_000.0)
