"""Direct ordinary-document TextFrame painting in the managed native frame."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_netlist_common import _evaluate_altium_expression
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_record_sch__text_frame import AltiumSchTextFrame
from altium_monkey.altium_record_types import CoordPoint
from altium_monkey.altium_serializer import AltiumSerializer, Fields
from altium_monkey.altium_text_semantics import altium_name_key

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_label import LabelPainter, _Font
from ._producer_pin import local_stroke, solid_brush
from ._producer_shape_native import _realize
from ._producer_sheet import (
    _f32,
    _native_point_storage,
    _project,
    _project_rectangle,
)

type Rect = tuple[float, float, float, float]
type NativeRect = tuple[int, int, int, int]

_NATIVE_WIDTH = (0, 100_000, 300_000, 500_000)
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_LAYOUT_UNITS = {ord(" "), ord("\t")}
_LEFT_ALIGN = 1


@dataclass(frozen=True, slots=True)
class FrameTextStyle:
    """The inputs Altium's multi-line text drawing takes for a frame's text."""

    font_id: int
    alignment: int
    word_wrap: bool
    clip_to_rect: bool
    text_color: int

    @classmethod
    def of(
        cls,
        source: AltiumSchTextFrame,
        *,
        effective_text_color: int | None = None,
    ) -> FrameTextStyle:
        return cls(
            int(source.font_id),
            int(source.alignment),
            bool(source.word_wrap),
            bool(source.clip_to_rect),
            int(source.text_color or 0)
            if effective_text_color is None
            else effective_text_color,
        )


def textframe_margin_native(source: AltiumSchTextFrame) -> int:
    """Read the imported margin default, or the actual edited native value."""
    unchanged = (
        source.text_margin == source._source_text_margin
        and source.text_margin_frac == source._source_text_margin_frac
    )
    if source._raw_record is not None and unchanged:
        whole, fraction, _ = AltiumSerializer().read_coord(
            source._raw_record, Fields.TEXT_MARGIN.canonical
        )
        # Altium's coordinate read defaults only when both parsed leaves are zero;
        # Altium's text margin setter has no import-default branch.
        return managed_internal_coord(whole, fraction) if whole or fraction else 5
    return managed_internal_coord(source.text_margin, source.text_margin_frac)


@dataclass(slots=True)
class _FormulaScan:
    apostrophe: bool = False
    quotation: bool = False
    token: list[str] | None = None
    tokens: list[str] = field(default_factory=list)

    def finish(self) -> None:
        if self.token is not None and len(self.token) > 1:
            self.tokens.append("".join(self.token))
        self.token = None

    def step(self, line: str, index: int) -> None:
        character = line[index]
        if character == "'":
            self.apostrophe = not self.apostrophe
        elif character == '"':
            self.quotation = not self.quotation
        elif self._begins(line, index):
            self.token = ["/"] if index > 0 and line[index - 1] == "/" else []
            self.apostrophe = self.quotation = False
        elif self.token is not None and character == " ":
            self._space()
        if self.token is not None:
            self.token.append(character)

    def _space(self) -> None:
        if not self.apostrophe and not self.quotation:
            self.finish()

    def _begins(self, line: str, index: int) -> bool:
        return (
            line[index] == "="
            and self.token is None
            and (index == 0 or line[index - 1] in {" ", "/"})
        )


def _formula_tokens(text: str) -> Iterator[str]:
    # Altium's formula split splits on each character of Environment.NewLine, not
    # on a normalized paragraph separator.
    for line in text.replace("\r", "\n").split("\n"):
        scan = _FormulaScan()
        for index in range(len(line)):
            scan.step(line, index)
        if not scan.apostrophe and not scan.quotation:
            scan.finish()
        yield from scan.tokens


def _identifier(expression: str) -> bool:
    if not expression or not (expression[0].isalpha() or expression[0] == "_"):
        return False
    return all(character.isalnum() or character == "_" for character in expression)


def _formula_value(token: str, parameters: dict[str, str]) -> str:
    if token.startswith("/"):
        return token[1:]
    expression = token[1:]
    if not _identifier(expression):
        raise SchPaintRenderError("render", "unsupported_direct_textframe_formula")
    value = parameters.get(altium_name_key(expression), "")
    if value.startswith("="):
        raise SchPaintRenderError("render", "unsupported_direct_textframe_recursion")
    return _evaluate_altium_expression(expression, parameters)


def textframe_display_text(
    source: AltiumSchTextFrame, parameters: Mapping[str, str]
) -> str:
    """Apply ordinary sheet-identifier substitutions and managed frame escapes."""
    original = AltiumSchTextFrame._restore_managed_line_endings(source.text)
    effective = {altium_name_key(key): value for key, value in parameters.items()}
    text, offset = original, 0
    for token in _formula_tokens(original):
        replacement = _formula_value(token, effective)
        if not replacement:
            continue
        index = text.find(token, offset)
        if index >= 0:
            text = text[:index] + replacement + text[index + len(token) :]
            offset = index + len(replacement)
    # Altium's text frame display string retains source text for empty output.
    return text or original


from ._producer_bezier import _native


def _math_abs(value: int) -> int:
    return 2_147_483_647 if value == -2_147_483_648 else abs(value)


def _float_to_i32(value: float) -> int:
    # Managed casts truncate in range. Native overflow results are not
    # established by the admitted painter source, so do not invent a wrap.
    if not math.isfinite(value):
        raise SchPaintRenderError("render", "unsupported_direct_textframe_numeric_cast")
    truncated = math.trunc(value)
    if not -(1 << 31) <= truncated < (1 << 31):
        raise SchPaintRenderError("render", "unsupported_direct_textframe_numeric_cast")
    return truncated


def _text_rect(source: AltiumSchTextFrame) -> NativeRect:
    x1, y1 = _native(source.location)
    x2, y2 = _native(source.corner)
    left, top = min(x1, x2), min(y1, y2)
    width, height = _math_abs(unchecked_i32(x2 - x1)), _math_abs(unchecked_i32(y2 - y1))
    right, bottom = unchecked_i32(left + width), unchecked_i32(top + height)
    margin = unchecked_i32(
        _NATIVE_WIDTH[int(source.line_width)] + textframe_margin_native(source)
    )
    x = min(unchecked_i32(left + margin), _managed_div(unchecked_i32(left + right), 2))
    y = min(unchecked_i32(top + margin), _managed_div(unchecked_i32(top + bottom), 2))
    return (
        x,
        y,
        max(0, unchecked_i32(width - unchecked_i32(2 * margin))),
        max(0, unchecked_i32(height - unchecked_i32(2 * margin))),
    )


def _drawing_rect(rect: NativeRect) -> NativeRect:
    x, y, width, height = rect
    return (
        min(x, unchecked_i32(x + width)),
        max(y, unchecked_i32(y + height)),
        _math_abs(width),
        _math_abs(height),
    )


def _clip(rect: NativeRect) -> tuple[Rect, bool]:
    x, y, width, height = rect
    start = _native_point_storage(x, y)
    end = _native_point_storage(unchecked_i32(x + width), unchecked_i32(y - height))
    storage = (
        min(start[0], end[0]),
        min(start[1], end[1]),
        max(start[0], end[0]),
        max(start[1], end[1]),
    )
    # Altium's float rectangle draw test subtracts already narrowed endpoints in
    # float.
    eligible = (
        abs(_f32(storage[2] - storage[0])) > 1.0
        and abs(_f32(storage[3] - storage[1])) > 1.0
    )
    return _project_rectangle(storage), eligible


def _body(
    builder: SceneBuilder,
    source: AltiumSchTextFrame,
    *,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> None:
    if not source.show_border and not source.is_solid:
        return
    start, end = _native(source.location), _native(source.corner)
    center = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    extent = (abs(end[0] - start[0]) / 2.0, abs(end[1] - start[1]) / 2.0)
    rect, radius = _realize(center, extent, (0.0, 0.0))
    area = (
        int(source.area_color or 0)
        if effective_area_color is None
        else effective_area_color
    )
    line_color = (
        int(source.color or 0) if effective_color is None else effective_color
    )
    color = line_color if source.show_border else area
    if source.is_solid:
        builder.rectangle(
            rect, dto.FillPaint(brush=solid_brush(area)), radius_mil=radius
        )
    stroke = local_stroke(
        _NATIVE_WIDTH[int(source.line_width)] / 100_000.0, color, line_join="miter"
    )
    builder.rectangle(rect, dto.StrokePaint(stroke=stroke), radius_mil=radius)


@dataclass(frozen=True, slots=True)
class _Measure:
    labels: LabelPainter
    identifier: int

    def width(self, text: str) -> int:
        # Altium's string measurement narrows SizeF to integer Size.
        return _float_to_i32(self.labels.measure(text, self.identifier)[0])

    def tab(self) -> int:
        return _managed_div(unchecked_i32(self.width(_ALPHABET) * 8), 52)

    def tabbed(self, text: str) -> int:
        tab, width = self.tab() or 4_000_000, 0
        while text:
            word, separator, text = text.partition("\t")
            width = unchecked_i32(width + self.width(word))
            if separator:
                width = _width_tab_stop(width, tab)
        return width

    def initial_fit(self, units: list[int], maximum: int) -> int:
        if self.units_width(units) <= maximum:
            return len(units)
        length = 1
        if self.units_width(units[:length]) < maximum:
            length = self._grow_fit(units, maximum, length)
        return length

    def _grow_fit(self, units: list[int], maximum: int, length: int) -> int:
        while length < len(units):
            length += 1
            width = self.units_width(units[:length])
            if width >= maximum:
                return length - 1 if width > maximum else length
        return length

    def units_width(self, units: list[int]) -> int:
        return self.tabbed(AltiumSchTextFrame._utf16_units_to_text(units))

    def fit(self, units: list[int], maximum: int) -> int:
        length = self.initial_fit(units, maximum)
        if length < len(units) and units[length] in _LAYOUT_UNITS:
            length += 1
        if length in {0, len(units)} or units[length] in _LAYOUT_UNITS:
            return length
        return AltiumSchTextFrame._backtrack_utf16_word_boundary(units, length)


def _width_tab_stop(width: int, tab: int) -> int:
    if width % tab == 0:
        return unchecked_i32(width + tab)
    rounded = round(float(math.ceil(width / tab)) * tab, 0)
    return _float_to_i32(rounded)


def _wrapped(paragraph: str, maximum: int, measure: _Measure) -> Iterator[str]:
    units = AltiumSchTextFrame._text_to_utf16_units(paragraph)
    while units:
        length = measure.fit(units, maximum)
        part = units[:length]
        if not part:
            # Altium's substring-by-width split repeats the first unit when the second
            # is a layout unit; it consumes two units rather than emitting unit two.
            length = 2 if len(units) > 1 and units[1] in _LAYOUT_UNITS else 1
            part = [units[0]] * length
        yield AltiumSchTextFrame._utf16_units_to_text(part)
        units = units[length:]


def _lines(text: str, maximum: int, wrap: bool, measure: _Measure) -> Iterator[str]:
    offset = 0
    while offset < len(text):
        end = text.find("\n", offset)
        if end < 0:
            end = len(text)
        paragraph = text[offset:end]
        if wrap:
            yield from _wrapped(paragraph, maximum, measure)
        else:
            yield paragraph
        offset = end + 1


def _start_x(line: str, alignment: int, rect: NativeRect, measure: _Measure) -> int:
    x, _, width, _ = rect
    if alignment == 0:
        return _managed_div(
            unchecked_i32(unchecked_i32(x * 2) + width - measure.tabbed(line)), 2
        )
    if alignment == 2:
        return unchecked_i32(x + width - measure.tabbed(line))
    return x


def _draw_tab_stop(x: int, start: int, tab: int) -> int:
    delta = unchecked_i32(x - start)
    if tab == 0 or delta % tab == 0:
        return unchecked_i32(x + tab)
    quotient = _float_to_i32(float(math.ceil(delta / tab)))
    return unchecked_i32(start + unchecked_i32(quotient * tab))


def _runs(line: str, x: int, measure: _Measure) -> Iterator[tuple[str, int]]:
    if not line:
        return
    start, tab = x, measure.tab()
    while True:
        word, _, remaining = line.partition("\t")
        yield word, x
        if not remaining:
            return
        x = _draw_tab_stop(unchecked_i32(x + measure.width(word)), start, tab)
        line = remaining


def _draw_run(
    builder: SceneBuilder,
    style: FrameTextStyle,
    labels: LabelPainter,
    text: str,
    anchor: tuple[int, int],
    clip: Rect | None,
    eligible: bool,
) -> None:
    font = labels._font(style.font_id)
    payload = labels._payload(style.font_id, font, 0.0)
    # Altium text item constructs/transforms its font before replay's clip
    # eligibility check, including empty tab segments.
    if not eligible or not text:
        return
    brush = solid_brush(style.text_color)
    point = _project(_native_point_storage(*anchor))
    builder.check_text(text, payload, brush, clip_rect_mil=clip)
    if clip is None:
        builder.text(point, text, payload, brush)
    else:
        builder.clipped_text(clip, point, text, payload, brush)


def emit_textframe(
    builder: SceneBuilder,
    source: AltiumSchTextFrame,
    labels: LabelPainter,
    *,
    display_text: str,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
    effective_text_color: int | None = None,
) -> None:
    """Emit ordinary frame body and native wrapped text without a planner."""
    _body(
        builder,
        source,
        effective_color=effective_color,
        effective_area_color=effective_area_color,
    )
    font = labels._font(source.font_id)
    rect = _drawing_rect(_text_rect(source))
    emit_frame_text(
        builder,
        source,
        labels,
        display_text=display_text,
        font=font,
        native_rect=rect,
        effective_text_color=effective_text_color,
    )


def emit_frame_text(
    builder: SceneBuilder,
    source: AltiumSchTextFrame,
    labels: LabelPainter,
    *,
    display_text: str,
    font: _Font,
    native_rect: NativeRect,
    effective_text_color: int | None = None,
) -> None:
    """Emit native frame text using the caller's resolved font and rectangle."""
    _emit_styled_text(
        builder,
        FrameTextStyle.of(source, effective_text_color=effective_text_color),
        labels,
        display_text,
        font,
        native_rect,
    )


def emit_image_error_text(
    builder: SceneBuilder,
    labels: LabelPainter,
    font_id: int,
    text: str,
    corners: tuple[CoordPoint, CoordPoint],
    color: int,
) -> None:
    """
    Draw an image's ErrorText as Altium's image drawing does when
    Altium's bitmap drawing draws nothing.

    Altium's base text frame drawing lays the text over
    Rectangle(Location, |dx|, |dy|), so the box runs up from Location.Y by
    the height, left aligned, word wrapped and clipped. No TextFrame formula
    processing applies.
    """
    font = labels._font(font_id)
    if not text:
        return
    location, corner = _native(corners[0]), _native(corners[1])
    width = _math_abs(unchecked_i32(location[0] - corner[0]))
    height = _math_abs(unchecked_i32(location[1] - corner[1]))
    rect = _drawing_rect((location[0], location[1], width, height))
    style = FrameTextStyle(font_id, _LEFT_ALIGN, True, True, color)
    _emit_styled_text(builder, style, labels, text, font, rect)


def _emit_styled_text(
    builder: SceneBuilder,
    style: FrameTextStyle,
    labels: LabelPainter,
    display_text: str,
    font: _Font,
    rect: NativeRect,
) -> None:
    clip, eligible = _clip(rect) if style.clip_to_rect else (None, True)
    measure = _Measure(labels, style.font_id)
    lines = list(_lines(display_text, rect[2], style.word_wrap, measure))
    x, y, width, height = rect
    stop = unchecked_i32(y + height)
    step = _float_to_i32(font.size_native)
    for line in lines:
        if style.clip_to_rect and y >= stop:
            break
        start = _start_x(line, style.alignment, (x, y, width, height), measure)
        for text, run_x in _runs(line, start, measure):
            _draw_run(builder, style, labels, text, (run_x, y), clip, eligible)
        y, height = unchecked_i32(y - step), unchecked_i32(height - step)
