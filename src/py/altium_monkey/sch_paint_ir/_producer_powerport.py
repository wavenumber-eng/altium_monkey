"""Direct scalar default-power decorations and unrotated display text."""

from __future__ import annotations

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_record_sch__power_port import (
    AltiumSchPowerPort,
    _is_bus_string,
)
from altium_monkey.altium_sch_enums import PowerObjectStyle

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_connections import EditorConnections
from ._producer_label import _quarter_turn
from ._producer_nettext import Alignment, NetTextPainter
from ._producer_shape_native import _realize
from ._producer_sheet import _NATIVE_ZOOM, _f32, _native_point_storage, _project
from ._producer_wires import (
    EffectiveJunctionColors,
    EffectiveJunctionSettings,
    emit_junction_points,
    emit_native_line,
    native_stroke,
)

type NativePoint = tuple[int, int]
type NativeLine = tuple[NativePoint, NativePoint]


def emit_default_powerport(
    builder: SceneBuilder,
    source: AltiumSchPowerPort,
    text: NetTextPainter,
    *,
    effective_color: int | None = None,
) -> None:
    """Emit managed decorations, display text, then the adjusted scalar stem."""
    _check_source(source)
    origin = powerport_hotspot_points(source)[0]
    turn = int(source.orientation)
    length = _length(source.style)
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = native_stroke(100_000, color)
    end = _decoration(
        builder, origin, source.style, turn, length, pen, native_stroke(0, color)
    )
    if source.show_net_name:
        _display_name(
            builder, source, text, origin, length, effective_color=effective_color
        )
    emit_native_line(builder, origin, end, pen)


def emit_powerport_junctions(
    builder: SceneBuilder,
    source: AltiumSchPowerPort,
    connections: EditorConnections,
    *,
    junction_settings: EffectiveJunctionSettings,
    junction_colors: EffectiveJunctionColors | None = None,
) -> None:
    """Append the qualified ordinary power's native junction phase."""
    emit_junction_points(
        builder,
        powerport_hotspot_points(source),
        connections,
        junction_settings=junction_settings,
        junction_colors=junction_colors,
    )


def powerport_hotspot_points(source: AltiumSchPowerPort) -> tuple[NativePoint, ...]:
    """Expose the actual origin for coordinator-owned view/contact suffixes."""
    location = source.location
    return (
        (
            managed_internal_coord(location.x, location.x_frac),
            managed_internal_coord(location.y, location.y_frac),
        ),
    )


def _check_source(source: AltiumSchPowerPort) -> None:
    if (
        type(source) is not AltiumSchPowerPort
        or source.object_definition_id
        or source.is_cross_sheet_connector
    ):
        raise SchPaintRenderError("render", "unsupported_direct_default_powerport")
    if _is_bus_string(source.text):
        raise SchPaintRenderError("render", "unsupported_direct_bus_powerport")
    if source.font_id == 0:
        # The managed painter needs HorizontalSysFontId from its real context;
        # a document's sheet font is not a substitute for that requirement.
        raise SchPaintRenderError("render", "unsupported_direct_powerport_font_context")


def _length(style: PowerObjectStyle) -> int:
    if style in (
        PowerObjectStyle.GOST_GND_POWER,
        PowerObjectStyle.GOST_GND_EARTH,
        PowerObjectStyle.GOST_BAR,
    ):
        return 1_600_000 + (400_000 if style is PowerObjectStyle.GOST_BAR else 0)
    return 1_000_000


def _decoration(
    builder: SceneBuilder,
    origin: NativePoint,
    style: PowerObjectStyle,
    turn: int,
    length: int,
    pen: dto.Stroke,
    hairline: dto.Stroke,
) -> NativePoint:
    match style:
        case PowerObjectStyle.CIRCLE:
            _circle(builder, _axis(origin, length - 300_000, turn), 300_000, hairline)
            return _axis(origin, length - 600_000, turn)
        case PowerObjectStyle.ARROW | PowerObjectStyle.GOST_ARROW:
            return _arrow(builder, origin, style, turn, length, pen)
        case PowerObjectStyle.WAVE:
            _wave(builder, origin, turn, length, hairline)
            return _axis(origin, length - 400_000, turn)
        case (
            PowerObjectStyle.GND_POWER
            | PowerObjectStyle.GOST_GND_POWER
            | PowerObjectStyle.GOST_GND_EARTH
        ):
            _power_ground(builder, origin, style, turn, length, pen)
        case PowerObjectStyle.GND_SIGNAL:
            _signal_ground(builder, origin, turn, length, pen)
        case PowerObjectStyle.GND_EARTH:
            _earth(builder, origin, turn, length, pen)
        case _:
            width = 800_000 if style is PowerObjectStyle.GOST_BAR else 500_000
            emit_native_line(builder, *_cross(origin, length, width, turn), pen)
    return _axis(origin, length, turn)


def _power_ground(
    builder: SceneBuilder,
    origin: NativePoint,
    style: PowerObjectStyle,
    turn: int,
    length: int,
    pen: dto.Stroke,
) -> None:
    if style is PowerObjectStyle.GND_POWER:
        _parallel(
            builder,
            origin,
            turn,
            length,
            (1_000_000, 700_000, 400_000, 100_000),
            300_000,
            pen,
        )
    else:
        _parallel(
            builder, origin, turn, length, (1_000_000, 600_000, 200_000), 400_000, pen
        )
        if style is PowerObjectStyle.GOST_GND_EARTH:
            _circle(builder, _axis(origin, length, turn), 1_200_000, pen)


def _arrow(
    builder: SceneBuilder,
    origin: NativePoint,
    style: PowerObjectStyle,
    turn: int,
    length: int,
    pen: dto.Stroke,
) -> NativePoint:
    tip = _axis(origin, length, turn)
    first, last = _cross(origin, length - 600_000, 300_000, turn)
    emit_native_line(builder, tip, first, pen)
    emit_native_line(builder, tip, last, pen)
    if style is PowerObjectStyle.ARROW:
        emit_native_line(builder, first, last, pen)
        return _axis(origin, length - 600_000, turn)
    return tip


def _parallel(
    builder: SceneBuilder,
    origin: NativePoint,
    turn: int,
    length: int,
    widths: tuple[int, ...],
    step: int,
    pen: dto.Stroke,
) -> None:
    for index, width in enumerate(widths):
        emit_native_line(
            builder, *_cross(origin, length + index * step, width, turn), pen
        )


def _signal_ground(
    builder: SceneBuilder,
    origin: NativePoint,
    turn: int,
    length: int,
    pen: dto.Stroke,
) -> None:
    first, last = _cross(origin, length, length, turn)
    tip = _axis(origin, 2 * length, turn)
    emit_native_line(builder, first, last, pen)
    emit_native_line(builder, first, tip, pen)
    emit_native_line(builder, last, tip, pen)


def _earth(
    builder: SceneBuilder,
    origin: NativePoint,
    turn: int,
    length: int,
    pen: dto.Stroke,
) -> None:
    emit_native_line(builder, *_cross(origin, length, length, turn), pen)
    # The managed earth branches have different diagonal endpoint/order
    # expressions. Keep them explicitly instead of rotating a default figure.
    offsets: tuple[tuple[NativeLine, ...], ...] = (
        (
            ((length, -length), (2 * length, -length - 500_000)),
            ((length, 0), (2 * length, -500_000)),
            ((length, length), (2 * length, 500_000)),
        ),
        (
            ((-length, length), (-500_000, 2 * length)),
            ((0, length), (500_000, 2 * length)),
            ((length, length), (length + 500_000, 2 * length)),
        ),
        (
            ((-length, -length), (-2 * length, -500_000)),
            ((-length, 0), (-2 * length, 500_000)),
            ((-length, length), (-2 * length, length + 500_000)),
        ),
        (
            ((-length, -length), (-length - 500_000, -2 * length)),
            ((0, -length), (-500_000, -2 * length)),
            ((length, -length), (500_000, -2 * length)),
        ),
    )
    for start, end in offsets[turn]:
        emit_native_line(builder, _add(origin, start), _add(origin, end), pen)


def _wave(
    builder: SceneBuilder,
    origin: NativePoint,
    turn: int,
    length: int,
    pen: dto.Stroke,
) -> None:
    angles = (
        ((180.0, 270.0), (0.0, 90.0)),
        ((270.0, 360.0), (90.0, 180.0)),
        ((0.0, 90.0), (180.0, 270.0)),
        ((90.0, 180.0), (270.0, 360.0)),
    )
    diameter = _f32(400_000.0 * 2.0 * _NATIVE_ZOOM) / STORAGE_UNITS_PER_MIL
    for offset, (start, end) in zip((0, 800_000), angles[turn], strict=True):
        center = _axis(origin, length - offset, turn)
        builder.arc(
            _project(_native_point_storage(*center)),
            (diameter, diameter),
            start,
            end - start,
            pen,
        )


from ._producer_parameterset import _circle


def _cross(origin: NativePoint, length: int, width: int, turn: int) -> NativeLine:
    # Every managed vertical line runs +Y to -Y, including orientation180;
    # every horizontal line runs -X to +X, including orientation270.
    if turn % 2:
        ordinate = length if turn == 1 else -length
        offsets = ((-width, ordinate), (width, ordinate))
    else:
        abscissa = length if turn == 0 else -length
        offsets = ((abscissa, width), (abscissa, -width))
    return _add(origin, offsets[0]), _add(origin, offsets[1])


def _axis(origin: NativePoint, length: int, turn: int) -> NativePoint:
    return _add(origin, _quarter_turn((length, 0), turn))


def _add(origin: NativePoint, offset: NativePoint) -> NativePoint:
    return unchecked_i32(origin[0] + offset[0]), unchecked_i32(origin[1] + offset[1])


def _display_name(
    builder: SceneBuilder,
    source: AltiumSchPowerPort,
    text: NetTextPainter,
    origin: NativePoint,
    length: int,
    *,
    effective_color: int | None = None,
) -> None:
    display = source._get_display_string()
    turn = int(source.orientation)
    offset = _text_offset(source.style, length)
    x, y = origin
    if turn in (0, 2):
        _, height = text.measure(display, source.font_id)
        x = unchecked_i32(x + (offset + 200_000 if turn == 0 else -offset - 200_000))
        y = unchecked_i32(y - _managed_div(int(height), 2))
    else:
        y = unchecked_i32(y + (offset if turn == 1 else -offset))
    alignments: tuple[Alignment, ...] = ("left", "center", "right", "center")
    text.draw(
        builder,
        display,
        source.font_id,
        (x, y),
        int(source.color or 0) if effective_color is None else effective_color,
        alignment=alignments[turn],
        bottom=turn != 3,
    )


def _text_offset(style: PowerObjectStyle, length: int) -> int:
    match style:
        case PowerObjectStyle.GOST_GND_EARTH:
            return length + 1_200_000
        case PowerObjectStyle.GOST_GND_POWER:
            return length + 800_000
        case (
            PowerObjectStyle.GND_POWER
            | PowerObjectStyle.GND_SIGNAL
            | PowerObjectStyle.GND_EARTH
        ):
            return 2 * length
        case _:
            return length
