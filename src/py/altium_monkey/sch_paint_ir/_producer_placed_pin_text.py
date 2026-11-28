"""Ordinary visible pin text in the saved document's native frame."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__pin import (
    AltiumSchPin,
    PinTextSettings,
    _PinTextRenderSpec,
)
from altium_monkey.altium_record_types import color_to_hex
from altium_monkey.altium_sch_enums import PinItemMode, PinTextAnchor, Rotation90
from altium_monkey._sch_native_text import _apply_single_slash_negation
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_label import LabelPainter
from ._producer_nettext import NetTextPainter, _clean_output
from ._producer_pin_text import (
    _font_id,
    native_pin_name_frame,
    native_pin_text_layout,
    native_pin_text_rotation,
    native_pin_text_settings_rotation,
)

type _Role = Literal["name", "designator"]


@dataclass(frozen=True, slots=True)
class _RoleHeader:
    text: str
    identifier: int
    color: int
    rotation: float


def require_visible_pin_context(
    pin: AltiumSchPin, context: _PaintSourceContext, labels: LabelPainter
) -> None:
    """Admit the ordinary identity context without moving saved world points."""
    if pin.orientation not in tuple(Rotation90) or any(
        (
            context.rotation,
            context.mirror,
            context.placement_x,
            context.placement_y,
            context.offset_x,
            context.offset_y,
            context.schlib_mode,
            False,
            context.options.optimized,
            context.options.is_metafile,
            not context.show_pins,
            context.scale != 1.0,
            context.stroke_scale not in (None, 1.0),
            not context._paint_ir_staging,
            context.font_manager is not labels.fonts,
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_context")


def emit_placed_pin_text(
    builder: SceneBuilder,
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    labels: LabelPainter,
    *,
    inner_bounds: tuple[int, int, int, int] | None = None,
    effective_default_color: int | None = None,
) -> None:
    """Emit name then pad designator with the shared document font cache."""
    require_visible_pin_context(pin, context, labels)
    for role in ("name", "designator"):
        _emit_role(
            builder,
            pin,
            context,
            labels,
            role,
            inner_bounds=inner_bounds,
            effective_default_color=effective_default_color,
        )


def _emit_role(
    builder: SceneBuilder,
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    labels: LabelPainter,
    role: _Role,
    *,
    inner_bounds: tuple[int, int, int, int] | None,
    effective_default_color: int | None = None,
) -> None:
    header = _role_header(
        pin, context, role, effective_default_color=effective_default_color
    )
    if header is None:
        return
    if role == "name" and "\\" in header.text:
        _emit_marked_name(
            builder,
            pin,
            context,
            labels,
            header,
            inner_bounds=inner_bounds,
            effective_default_color=effective_default_color,
        )
        return
    builder.check_text_input(header.text)
    font_identity = labels._font_key(header.identifier)
    labels.check_output(
        builder,
        header.text,
        header.identifier,
        header.color,
        rotation=header.rotation,
        font_identity=font_identity,
    )
    # RenderSpec's first width measurement follows admission of the actual
    # selected text/font/color, not an arbitrary raw source string or family.
    spec = _resolve_spec(
        pin, context, role, effective_default_color=effective_default_color
    )
    _require_header_agreement(header, spec, pin, context)
    assert spec is not None
    anchor = native_pin_text_layout(pin, context, spec, role, inner_bounds=inner_bounds)
    labels.draw(
        builder,
        header.text,
        header.identifier,
        anchor.native_anchor,
        header.color,
        rotation=anchor.rotation_degree,
        font_identity=font_identity,
    )


def _emit_marked_name(
    builder: SceneBuilder,
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    labels: LabelPainter,
    header: _RoleHeader,
    *,
    inner_bounds: tuple[int, int, int, int] | None,
    effective_default_color: int | None = None,
) -> None:
    clean = _clean_output(builder, header.text)
    if not clean:
        return
    font_identity = labels._font_key(header.identifier)
    labels.check_output(
        builder,
        clean,
        header.identifier,
        header.color,
        rotation=header.rotation,
        font_identity=font_identity,
    )
    spec = _resolve_spec(
        pin, context, "name", effective_default_color=effective_default_color
    )
    _require_header_agreement(header, spec, pin, context, clean_text=clean)
    assert spec is not None
    origin, alignment, bottom, orientation = native_pin_name_frame(
        pin, context, spec, inner_bounds=inner_bounds
    )
    text = _apply_single_slash_negation(
        header.text, enabled=context.options.single_slash_negation
    )
    NetTextPainter(labels).draw(
        builder,
        text,
        header.identifier,
        origin,
        header.color,
        alignment=alignment,
        bottom=bottom,
        orientation=orientation,
        font_identity=font_identity,
    )


def _role_header(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    role: _Role,
    *,
    effective_default_color: int | None = None,
) -> _RoleHeader | None:
    if role == "name":
        if not (context.show_pin_names and pin.show_name and pin.name):
            return None
        text = pin.name
        settings = pin.name_settings
    else:
        if not (context.show_pin_numbers and pin.show_designator and pin.designator):
            return None
        text, settings = pin.designator, pin.designator_settings
    _require_plain_role(text, settings, allow_markers=role == "name")
    _require_role_parent(pin, context, settings)
    identifier = _role_font_id(context, settings)
    color = _role_color(pin, settings, effective_default_color=effective_default_color)
    return _RoleHeader(
        text,
        identifier,
        color,
        native_pin_text_settings_rotation(pin, context, settings),
    )


def _require_plain_role(
    text: str, settings: PinTextSettings | None, *, allow_markers: bool = False
) -> None:
    if ("\\" in text and not allow_markers) or any(
        ord(character) < 32 for character in text
    ):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_text")
    if (
        settings is not None
        and settings.position_mode is PinItemMode.CUSTOM
        and (
            settings.rotation not in tuple(Rotation90)
            or settings.rotation_anchor
            not in (PinTextAnchor.PIN, PinTextAnchor.COMPONENT)
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_rotation")


def _require_role_parent(
    pin: AltiumSchPin, context: _PaintSourceContext, settings: PinTextSettings | None
) -> None:
    if (
        settings is None
        or settings.position_mode is not PinItemMode.CUSTOM
        or settings.rotation_anchor is not PinTextAnchor.COMPONENT
    ):
        return
    owner = context._source_admission.parent(pin)
    if (
        type(owner) is not AltiumSchComponent
        or pin.parent is not owner
        or owner.orientation not in tuple(Rotation90)
    ):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_parent")


def _role_font_id(
    context: _PaintSourceContext, settings: PinTextSettings | None
) -> int:
    identifier = context._painter_system_font_id()
    if (
        settings is not None
        and settings.font_mode is PinItemMode.CUSTOM
        and settings.font_id is not None
    ):
        identifier = settings.font_id
    return context._resolve_font_id(identifier)


def _role_color(
    pin: AltiumSchPin,
    settings: PinTextSettings | None,
    *,
    effective_default_color: int | None = None,
) -> int:
    if settings is not None and settings.font_mode is PinItemMode.CUSTOM:
        return settings.color
    return (
        int(pin.color or 0)
        if effective_default_color is None
        else effective_default_color
    )


def _resolve_spec(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    role: _Role,
    *,
    effective_default_color: int | None = None,
) -> _PinTextRenderSpec | None:
    stroke = color_to_hex(
        int(pin.color or 0)
        if effective_default_color is None
        else effective_default_color
    )
    if role == "name":
        return pin._resolve_pin_name_render_spec(context, stroke)
    return pin._resolve_pin_designator_render_spec(context, stroke)


def _require_header_agreement(
    header: _RoleHeader,
    spec: _PinTextRenderSpec | None,
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    *,
    clean_text: str | None = None,
) -> None:
    if spec is None:
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_payload")
    if (
        spec.display_text != header.text
        or spec.clean_text != (header.text if clean_text is None else clean_text)
        or spec.fill != color_to_hex(header.color)
        or context._resolve_font_id(_font_id(context, spec)) != header.identifier
        or native_pin_text_rotation(pin, context, spec) != header.rotation
    ):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_payload")
