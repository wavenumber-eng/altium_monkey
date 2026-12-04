"""Native cross-sheet connectors and ordinary horizontal ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from altium_monkey._sch_paint_source_context import _PaintSourceContext
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__signal_harness import AltiumSchSignalHarness

from altium_monkey.altium_record_sch__cross_sheet_connector import (
    AltiumSchCrossSheetConnector,
)
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_sch_enums import PortIOType, PortStyle, SchHorizontalAlign

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_component_fields import (
    PreparedField,
    _prepared_field,
    _require_field_source,
    emit_owned_field,
)
from ._producer_connections import (
    EditorConnections,
    NativePoint,
    PortEnd,
    native_point,
    port_points,
)
from ._producer_label import LabelPainter
from ._producer_nettext import Alignment, NetTextPainter
from ._producer_nettext import _clean_output
from ._producer_harnessconnector import HarnessPortState
from ._producer_pin import compilation_masked_color as _masked_blend, solid_brush
from ._producer_sheet import _native_point_storage, _project
from ._producer_wires import emit_native_line, native_stroke
from ._producer_sheetentry import _entry_font_id
from ._producer_sheetowners import _dark, _light, _shadow_paints
from altium_monkey._sch_managed_numeric import unchecked_i32


@dataclass(frozen=True, slots=True)
class EffectivePortSettings:
    """Explicit effective native preferences, with no preference defaults."""

    show_direction: bool
    use_harness_color: bool
    unconnected_left_to_right: bool
    use_orcad_width: bool


def _standalone_port_settings() -> EffectivePortSettings:
    """Return fresh managed preferences without loading ambient settings."""
    # Altium's fresh preferences take their defaults before any INI overrides.
    return EffectivePortSettings(
        show_direction=True,
        use_harness_color=True,
        unconnected_left_to_right=True,
        use_orcad_width=False,
    )


def qualify_non_harness_port_context(
    admission: _SourceAdmission | None,
) -> Literal[True] | None:
    """Prove ordinary Port state from the complete request source inventory."""
    if admission is None or not admission.source_objects:
        return None
    # Hidden/ignored source objects still participate in native state inference.
    for source in admission.source_objects:
        if isinstance(source, (AltiumSchSignalHarness, AltiumSchHarnessConnector)):
            return None
        if isinstance(source, AltiumSchPort) and source.harness_type:
            return None
    return True


def emit_connector(
    builder: SceneBuilder,
    source: AltiumSchCrossSheetConnector | AltiumSchPort,
    text: NetTextPainter,
    connections: EditorConnections,
    *,
    port_settings: EffectivePortSettings | None = None,
    harness_state: HarnessPortState | None = None,
    effective_color: int | None = None,
) -> tuple[NativePoint, ...]:
    """Draw the connector and return its hotspots as drawn, in HotSpotsFinder order."""
    if isinstance(source, AltiumSchPort):
        if port_settings is not None and harness_state is not None:
            return _native_port(
                builder,
                source,
                text,
                connections.connected_end(source),
                port_settings,
                harness_state,
                effective_color=effective_color,
            )
        _port(
            builder,
            source,
            text,
            connections.connected_end(source),
            effective_color=effective_color,
        )
        return port_points(source)
    _cross_sheet(builder, source, text, effective_color=effective_color)
    return (native_point(source.location),)


def _cross_sheet(
    builder: SceneBuilder,
    source: AltiumSchCrossSheetConnector,
    text: NetTextPainter,
    *,
    effective_color: int | None = None,
) -> None:
    style = int(source.style)
    if style not in (0, 1):
        raise SchPaintRenderError("render", "unsupported_direct_cross_sheet_style")
    x, y = native_point(source.location)
    turn = int(source.orientation)
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = native_stroke(100_000, color)
    for x1, y1, x2, y2 in _symbol_lines(turn, style == 1):
        emit_native_line(builder, (x + x1, y + y1), (x + x2, y + y2), pen)
    anchor, alignment, bottom = _connector_text_anchor((x, y), turn)
    # Altium's cross-sheet connector drawing always uses HorizontalSysFont and
    # unrotated text for the standard symbol, irrespective of stored FontID.
    text.draw(
        builder,
        source.text,
        _entry_font_id(text.labels, 0),
        anchor,
        color,
        alignment=alignment,
        bottom=bottom,
    )
    length = 700_000 if style == 1 else 200_000
    offsets = ((length, 0), (0, length), (-length, 0), (0, -length))
    dx, dy = offsets[turn]
    emit_native_line(builder, (x, y), (x + dx, y + dy), pen)


def _symbol_lines(turn: int, right: bool) -> tuple[tuple[int, int, int, int], ...]:
    diagonal = 500_000 if right else -500_000
    # These are the source-native symbol definitions, not realized points.
    horizontal = 700_000 if turn == 0 else -700_000
    vertical = 700_000 if turn == 1 else -700_000
    if turn in (0, 2):
        signed = diagonal if turn == 0 else -diagonal
        return (
            (horizontal, 0, horizontal - signed, -500_000),
            (horizontal, 0, horizontal - signed, 500_000),
            (horizontal + signed, 0, horizontal, -500_000),
            (horizontal + signed, 0, horizontal, 500_000),
        )
    signed = diagonal if turn == 1 else -diagonal
    return (
        (0, vertical, -500_000, vertical - signed),
        (0, vertical, 500_000, vertical - signed),
        (0, vertical + signed, -500_000, vertical),
        (0, vertical + signed, 500_000, vertical),
    )


def _connector_text_anchor(
    origin: NativePoint, turn: int
) -> tuple[NativePoint, Alignment, bool]:
    x, y = origin
    choices: tuple[tuple[NativePoint, Alignment, bool], ...] = (
        ((x + 1_400_000, y - 500_000), "left", True),
        ((x, y + 1_200_000), "center", True),
        ((x - 1_400_000, y - 500_000), "right", True),
        ((x, y - 1_200_000), "center", False),
    )
    return choices[turn]


def _port(
    builder: SceneBuilder,
    source: AltiumSchPort,
    text: NetTextPainter,
    end: PortEnd,
    *,
    effective_color: int | None = None,
) -> None:
    if int(source.style) >= 4 or source.harness_type or source.auto_size:
        raise SchPaintRenderError("render", "unsupported_direct_port_layout")
    x, y = native_point(source.location)
    width = source.width * 100_000 + source._width_frac
    height = source.height * 100_000 + source._height_frac
    style = _input_style(source, end)
    points = _port_polygon((x, y), width, height // 2, style)
    realized = tuple(_project(_native_point_storage(*point)) for point in points)
    fill = int(source.area_color or 0) if effective_color is None else effective_color
    line = int(source.color or 0) if effective_color is None else effective_color
    # Altium mutates AreaColor to the masked color before DoDraw, then blends
    # TextColor against AreaColor via GetDrawingColorForObject.
    text_color = (
        source.text_color if effective_color is None else _masked_blend(effective_color)
    )
    builder.polygon(
        realized,
        dto.PolygonFillPaint(brush=solid_brush(fill), fill_rule="alternate"),
    )
    widths = (0, 100_000, 300_000, 500_000)
    pen = native_stroke(widths[int(source.border_width)], line)
    builder.polygon(realized, dto.StrokePaint(stroke=pen))
    font_id = source.font_id or text.labels.system_font
    font = text.labels._font(font_id)
    anchor_x, alignment = _port_text_x(x, width, source.alignment)
    text.draw(
        builder,
        source.name,
        font_id,
        (anchor_x, y + int(font.size_native) // 2),
        text_color,
        alignment=alignment,
    )


def _input_style(source: AltiumSchPort, end: PortEnd) -> PortStyle:
    # Altium's default preferences enable direction and UnconnectedLeft2Right.
    # Other IO directions need their own source-backed layout qualification.
    if source.io_type != PortIOType.INPUT:
        raise SchPaintRenderError("render", "unsupported_direct_port_direction")
    return {
        "none": PortStyle.RIGHT,
        "origin": PortStyle.LEFT,
        "extremity": PortStyle.RIGHT,
        "both": PortStyle.LEFT_RIGHT,
    }[end]


def _port_polygon(
    origin: NativePoint, width: int, half_height: int, style: PortStyle
) -> tuple[NativePoint, ...]:
    x, y = origin
    left = (
        ((x + half_height, y - half_height), (x, y), (x + half_height, y + half_height))
        if style in (PortStyle.LEFT, PortStyle.LEFT_RIGHT)
        else ((x, y - half_height), (x, y + half_height))
    )
    right = (
        (
            (x + width - half_height, y + half_height),
            (x + width, y),
            (x + width - half_height, y - half_height),
        )
        if style in (PortStyle.RIGHT, PortStyle.LEFT_RIGHT)
        else ((x + width, y + half_height), (x + width, y - half_height))
    )
    return left + right


def _port_text_x(
    x: int, width: int, alignment: SchHorizontalAlign
) -> tuple[int, Alignment]:
    if alignment == SchHorizontalAlign.CENTER:
        return (2 * x + width) // 2, "center"
    if alignment == SchHorizontalAlign.RIGHT:
        return x + width - 1_000_000, "right"
    return x + 1_000_000, "left"


def _native_port(
    builder: SceneBuilder,
    source: AltiumSchPort,
    text: NetTextPainter,
    end: PortEnd,
    settings: EffectivePortSettings,
    state: HarnessPortState,
    *,
    effective_color: int | None = None,
) -> tuple[NativePoint, NativePoint]:
    _check_native_port_layout(source, settings)
    identifier = _entry_font_id(text.labels, source.font_id)
    identity = text.labels._font_key(identifier)
    display = _native_port_display(source)
    clean = _clean_output(builder, display)
    text_color = (
        source.text_color if effective_color is None else _masked_blend(effective_color)
    )
    text.labels.check_output(
        builder,
        clean,
        identifier,
        text_color,
        rotation=90.0 if int(source.style) >= 4 else 0.0,
        font_identity=identity,
    )
    font = text.labels._font(identifier)
    geometry = _native_port_drawing_geometry(source, text, identifier, end)
    style = _native_port_style(source, end, settings, state)
    paints = _native_port_paints(
        source, settings, state, effective_color=effective_color
    )
    # The exact arity is four plus one point for each arrow end.
    count = _native_port_point_count(style)
    packet = tuple(
        dto.DrawPolygons(figures_mil=[], paint=paint, source=None, extensions={})
        for _, paint in paints
    )
    builder.check_draw_packet(packet, point_count=count * len(packet), has_bounds=True)
    x, y, width, height = geometry
    half = _signed_half(height)
    points = tuple(
        (unchecked_i32(px), unchecked_i32(py))
        for px, py in _native_port_polygon((x, y), width, half, style)
    )
    for shadow, paint in paints:
        realized = tuple(
            _project(
                _native_point_storage(
                    unchecked_i32(px + (50_000 if shadow else 0)),
                    unchecked_i32(py - (100_000 if shadow else 0)),
                )
            )
            for px, py in points
        )
        builder.polygon(realized, paint)
    anchor, alignment, orientation = _native_port_text_anchor(
        source, x, y, width, _signed_half(int(font.size_native))
    )
    text.draw(
        builder,
        display,
        identifier,
        anchor,
        text_color,
        alignment=alignment,
        orientation=orientation,
        font_identity=identity,
    )
    # HotSpotsFinder reads the adjusted location and width, origin then far.
    far = (
        (x, unchecked_i32(y + width))
        if int(source.style) >= 4
        else (
            unchecked_i32(x + width),
            y,
        )
    )
    return (x, y), far


def _check_native_port_layout(
    source: AltiumSchPort, settings: EffectivePortSettings
) -> None:
    if int(source.style) not in range(8) or settings.use_orcad_width:
        raise SchPaintRenderError("render", "unsupported_direct_native_port_layout")
    if int(source.style) >= 4 and source.font_id == 0:
        # Altium's port drawing requires the actual VerticalSysFontId, not its
        # horizontal peer.
        raise SchPaintRenderError(
            "render", "unsupported_direct_vertical_port_font_context"
        )


def _native_port_drawing_geometry(
    source: AltiumSchPort, text: NetTextPainter, identifier: int, end: PortEnd
) -> tuple[int, int, int, int]:
    """Return the drawn x, y, width and height after Altium's port drawing.

    The adjustment is transient painter state: the model, its connected end
    and every connection array keep the stored geometry.
    """
    from altium_monkey._altium_record_sch__harness_layout import (
        _float_to_i32_with_min_sentinel,
    )
    from altium_monkey._sch_managed_numeric import managed_internal_coord

    x, y = native_point(source.location)
    width = managed_internal_coord(source.width, source._width_frac)
    height = managed_internal_coord(source.height, source._height_frac)
    if not source.auto_size or end == "both":
        return x, y, width, height
    # AdjustWidth measures the authored Name rather than its displayed caption.
    measured_width, measured_height = text.measure(source.name, identifier)
    wanted_width = unchecked_i32(
        _float_to_i32_with_min_sentinel(measured_width) + 2_000_000
    )
    height = max(height, _float_to_i32_with_min_sentinel(measured_height))
    if width >= wanted_width:
        return x, y, width, height
    if end == "extremity":
        # MoveByXY keeps the connected far end where it is.
        shift = unchecked_i32(width - wanted_width)
        if int(source.style) >= 4:
            y = unchecked_i32(y + shift)
        else:
            x = unchecked_i32(x + shift)
    return x, y, wanted_width, height


def _native_port_point_count(style: PortStyle) -> int:
    start = (
        PortStyle.LEFT,
        PortStyle.LEFT_RIGHT,
        PortStyle.BOTTOM,
        PortStyle.TOP_BOTTOM,
    )
    finish = (
        PortStyle.RIGHT,
        PortStyle.LEFT_RIGHT,
        PortStyle.TOP,
        PortStyle.TOP_BOTTOM,
    )
    return 4 + int(style in start) + int(style in finish)


def _native_port_polygon(
    origin: NativePoint, width: int, half: int, style: PortStyle
) -> tuple[NativePoint, ...]:
    if int(style) < 4:
        return _port_polygon(origin, width, half, style)
    x, y = origin
    bottom = (
        ((x + half, y + half), (x, y), (x - half, y + half))
        if style in (PortStyle.BOTTOM, PortStyle.TOP_BOTTOM)
        else ((x + half, y), (x - half, y))
    )
    top = (
        ((x - half, y + width - half), (x, y + width), (x + half, y + width - half))
        if style in (PortStyle.TOP, PortStyle.TOP_BOTTOM)
        else ((x - half, y + width), (x + half, y + width))
    )
    return bottom + top


def _native_port_text_anchor(
    source: AltiumSchPort, x: int, y: int, width: int, font_half: int
) -> tuple[NativePoint, Alignment, int]:
    if int(source.style) < 4:
        anchor_x, alignment = _native_port_text_x(x, width, source.alignment)
        return (anchor_x, unchecked_i32(y + font_half)), alignment, 0
    top = unchecked_i32(y + width)
    anchor_x = unchecked_i32(x - font_half)
    if source.alignment == SchHorizontalAlign.CENTER:
        return (anchor_x, _signed_half(unchecked_i32(top + y))), "center", 1
    if source.alignment == SchHorizontalAlign.RIGHT:
        return (anchor_x, unchecked_i32(y + 1_000_000)), "left", 1
    return (anchor_x, unchecked_i32(top - 1_000_000)), "right", 1


from ._artwork import _half as _signed_half


def _native_port_display(source: AltiumSchPort) -> str:
    return source.override_display_string or source.name


def _native_port_text_x(
    x: int, width: int, alignment: SchHorizontalAlign
) -> tuple[int, Alignment]:
    right = unchecked_i32(x + width)
    if alignment == SchHorizontalAlign.CENTER:
        return _signed_half(unchecked_i32(x + right)), "center"
    if alignment == SchHorizontalAlign.RIGHT:
        return unchecked_i32(right - 1_000_000), "right"
    return unchecked_i32(x + 1_000_000), "left"


def _native_port_paints(
    source: AltiumSchPort,
    settings: EffectivePortSettings,
    state: HarnessPortState,
    *,
    effective_color: int | None = None,
) -> tuple[tuple[bool, dto.PolygonPaint], ...]:
    if effective_color is not None:
        fill, line = effective_color, effective_color
    else:
        fill, line = int(source.area_color or 0), int(source.color or 0)
        if state.is_harness and settings.use_harness_color:
            fill = _light(state.color, 40)
            line = _dark(fill, 100)
    ordinary: tuple[tuple[bool, dto.PolygonPaint], ...] = (
        (False, dto.PolygonFillPaint(brush=solid_brush(fill), fill_rule="alternate")),
        (
            False,
            dto.StrokePaint(
                stroke=native_stroke(
                    (0, 100_000, 300_000, 500_000)[int(source.border_width)], line
                )
            ),
        ),
    )
    if not state.is_harness:
        return ordinary
    brush, pen = _shadow_paints(
        fill, shadow_base=0 if effective_color is None else effective_color
    )
    return (
        (True, dto.PolygonFillPaint(brush=brush, fill_rule="alternate")),
        (True, dto.StrokePaint(stroke=pen)),
        *ordinary,
    )


def _native_port_style(
    source: AltiumSchPort,
    end: PortEnd,
    settings: EffectivePortSettings,
    state: HarnessPortState,
) -> PortStyle:
    if int(source.style) >= 4:
        return _native_vertical_port_style(source, end, settings, state)
    if not settings.show_direction:
        return source.style
    if state.is_harness or source.io_type == PortIOType.BIDIRECTIONAL:
        return PortStyle.LEFT_RIGHT
    if source.io_type == PortIOType.INPUT and end == "both":
        return PortStyle.LEFT_RIGHT
    if settings.unconnected_left_to_right and end == "none":
        return PortStyle.RIGHT
    return _native_direction_style(source, end)


def _native_vertical_port_style(
    source: AltiumSchPort,
    end: PortEnd,
    settings: EffectivePortSettings,
    state: HarnessPortState,
) -> PortStyle:
    if not settings.show_direction:
        return source.style
    if state.is_harness or source.io_type == PortIOType.BIDIRECTIONAL:
        return PortStyle.TOP_BOTTOM
    if source.io_type == PortIOType.INPUT and end == "both":
        return PortStyle.TOP_BOTTOM
    if settings.unconnected_left_to_right and end == "none":
        return PortStyle.BOTTOM
    return _native_vertical_direction_style(source, end)


def _native_vertical_direction_style(source: AltiumSchPort, end: PortEnd) -> PortStyle:
    if source.io_type == PortIOType.INPUT:
        if end in ("origin", "extremity"):
            return PortStyle.BOTTOM if end == "origin" else PortStyle.TOP
    elif source.io_type == PortIOType.OUTPUT:
        if end in ("origin", "extremity", "both"):
            return {
                "origin": PortStyle.TOP,
                "extremity": PortStyle.BOTTOM,
                "both": PortStyle.NONE_VERTICAL,
            }[end]
    if end == "none" and source.io_type in (PortIOType.INPUT, PortIOType.OUTPUT):
        raise SchPaintRenderError("render", "missing_native_port_document_bounds")
    return source.style


def _native_direction_style(source: AltiumSchPort, end: PortEnd) -> PortStyle:
    if source.io_type == PortIOType.INPUT:
        if end in ("origin", "extremity"):
            return PortStyle.LEFT if end == "origin" else PortStyle.RIGHT
    elif source.io_type == PortIOType.OUTPUT:
        if end in ("origin", "extremity", "both"):
            return {
                "origin": PortStyle.RIGHT,
                "extremity": PortStyle.LEFT,
                "both": PortStyle.NONE_HORIZONTAL,
            }[end]
    if end == "none" and source.io_type in (PortIOType.INPUT, PortIOType.OUTPUT):
        # This native branch needs actual DocumentOwnBoundingRectangle, not sheet size.
        raise SchPaintRenderError("render", "missing_native_port_document_bounds")
    return source.style


def prepare_port_fields(
    source: AltiumSchPort,
    admission: _SourceAdmission,
    context: _PaintSourceContext | None,
) -> tuple[PreparedField, ...]:
    """Prepare visible child parameters owned by a Port in source order."""
    fields: list[PreparedField] = []
    for child in admission.children(source, ()):
        if (
            type(child) is not AltiumSchParameter
            or child.is_hidden
            or child.is_image_parameter
        ):
            continue
        _require_field_source(child)
        text = _port_parameter_text(child, context)
        field = _prepared_field(child, text, allow_unresolved=True)
        if field is not None:
            fields.append(field)
    return tuple(fields)


def _port_parameter_text(
    source: AltiumSchParameter, context: _PaintSourceContext | None
) -> str:
    if context is not None:
        return source._display_text(context)
    return f"{source.name}: {source.text}" if source.show_name else source.text


def emit_port_children(
    builder: SceneBuilder,
    fields: Sequence[PreparedField],
    labels: LabelPainter,
    links: Mapping[int, dto.SourceLink | None],
    *,
    effective_colors: Mapping[int, int] | None = None,
) -> dict[int, str]:
    """Emit visible Port child parameters inside the Port's active group."""
    occurrences: dict[int, str] = {}
    for field in fields:
        if labels.is_metafile and field.text.startswith("="):
            continue
        override = (
            None if effective_colors is None else effective_colors.get(id(field.source))
        )
        occurrences[id(field.source)] = builder.begin(
            "source", links.get(id(field.source))
        )
        emit_owned_field(
            builder,
            field if override is None else replace(field, color=override),
            labels,
        )
        builder.end()
    return occurrences
