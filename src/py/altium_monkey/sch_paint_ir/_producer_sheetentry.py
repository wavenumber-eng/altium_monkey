"""Native sheet-entry geometry and its ordinary FontInfo lifetime."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from typing import Literal

from altium_monkey._sch_managed_numeric import unchecked_i32
from altium_monkey.altium_font_manager import FontIDManager
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_text_semantics import altium_name_key

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_label import LabelPainter, _Font, _FontKey
from ._producer_nettext import NetTextPainter, _clean_output
from ._producer_pie_native import _canonical_count
from ._producer_pin import solid_brush
from ._producer_sheet import _NATIVE_ZOOM, _f32, _native_point_storage, _project

type NativePoint = tuple[int, int]
type Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class SheetEntryPaintContext:
    """Actual caller policy and owner-derived native connection location."""

    location: NativePoint
    show_direction: bool
    is_harness: bool
    fill: dto.SolidBrush
    stroke: dto.Stroke
    shadow: tuple[dto.SolidBrush, dto.Stroke] | None
    text_color: int
    optimized: bool
    single_slash_negation: bool


class EntryTextPainter(LabelPainter):
    """Use the caller's native-font-ID cache, not restored label rotations."""

    __slots__ = ("_native_transforms",)

    def __init__(
        self,
        fonts: FontIDManager,
        system_font: int,
        *,
        native_transforms: dict[int, tuple[float, float]],
    ) -> None:
        super().__init__(fonts, system_font)
        # This is the actual request-local cache shared with the caller. A
        # required argument prevents silently replacing earlier font uses.
        self._native_transforms = native_transforms

    def _payload(
        self,
        identifier: int,
        font: _Font,
        rotation: float,
        *,
        font_identity: _FontKey | None = None,
    ) -> dto.Font:
        if font_identity is not None:
            return super()._payload(
                identifier, font, rotation, font_identity=font_identity
            )
        size, angle = _transform(font, rotation)
        previous = self._native_transforms.get(identifier or self.system_font)
        original = previous is None or previous[0] == 0.0
        if previous is not None and not original:
            original = abs(_f32(previous[0] - size)) < _f32(0.001) and abs(
                _f32(previous[1] - angle)
            ) < _f32(0.001)
        return dto.Font(
            family=font.name,
            localized_family=font.localized,
            size_mil=size / STORAGE_UNITS_PER_MIL,
            rotation_degree=-angle,
            line_space_ratio=font.ratio if original else 0.0,
            bold=font.bold,
            italic=font.italic,
            underline=font.underline,
            strikeout=font.strikeout,
            fixed_device_size_px=None,
            extensions={},
        )

    def draw(
        self,
        builder: SceneBuilder,
        text: str,
        identifier: int,
        native_anchor: tuple[float, float],
        color: int,
        *,
        rotation: float = 0.0,
        font_identity: _FontKey | None = None,
    ) -> None:
        if font_identity is not None:
            return super().draw(
                builder,
                text,
                identifier,
                native_anchor,
                color,
                rotation=rotation,
                font_identity=font_identity,
            )
        if not text:
            return
        self.check_output(builder, text, identifier, color, rotation=rotation)
        font = self._font(identifier)
        payload = self._payload(identifier, font, rotation)
        key = identifier or self.system_font
        previous = self._native_transforms.get(key)
        if previous is None or previous[0] == 0.0:
            self._native_transforms[key] = _transform(font, rotation)
        builder.text(
            _project(_native_point_storage(*native_anchor)),
            text,
            payload,
            solid_brush(color),
        )


def _transform(font: _Font, rotation: float) -> tuple[float, float]:
    # Altium's font info lookup constructs Rotation=0 even for a vertical font spec. Its
    # horizontal rotation by 0 therefore keeps that same base font info.
    size = _f32((font.size_native * font.factor) * _NATIVE_ZOOM)
    return (10.0 if size == 0.0 else size), _f32(-rotation)


def emit_sheet_entry(
    builder: SceneBuilder,
    source: AltiumSchSheetEntry,
    context: SheetEntryPaintContext,
    text: LabelPainter,
    *,
    display_text: str,
) -> None:
    """Emit body then text inside the caller's actual entry source group."""
    style = _effective_style(source, context)
    count = _canonical_count(_projected(source, context.location, style))
    paints = _paints(context)
    shadow_count = (
        _canonical_count(_projected(source, context.location, style, shadow=True))
        if context.is_harness
        else 0
    )
    builder.check_draw_packet(
        tuple(
            dto.DrawPolygons(figures_mil=[], paint=paint, source=None, extensions={})
            for paint in paints
        ),
        point_count=2 * (count + shadow_count),
        has_bounds=True,
    )
    # Canonical closure is counted after native float projection, before the
    # variable arrow array or either shadow/body copy can be retained.
    if context.is_harness:
        _emit_polygon(
            builder, source, context.location, style, shadow_count, paints[:2], True
        )
        paints = paints[2:]
    _emit_polygon(builder, source, context.location, style, count, paints, False)
    if not context.optimized:
        _emit_text(builder, source, context, NetTextPainter(text), display_text)


def _paints(context: SheetEntryPaintContext) -> tuple[dto.PolygonPaint, ...]:
    main = (
        dto.PolygonFillPaint(brush=context.fill, fill_rule="alternate"),
        dto.StrokePaint(stroke=context.stroke),
    )
    if not context.is_harness:
        return main
    if context.shadow is None:
        raise SchPaintRenderError("render", "unavailable_direct_entry_harness_palette")
    brush, stroke = context.shadow
    return (
        dto.PolygonFillPaint(brush=brush, fill_rule="alternate"),
        dto.StrokePaint(stroke=stroke),
        *main,
    )


def _emit_polygon(
    builder: SceneBuilder,
    source: AltiumSchSheetEntry,
    location: NativePoint,
    style: int,
    count: int,
    paints: tuple[dto.PolygonPaint, ...],
    shadow: bool,
) -> None:
    points = tuple(islice(_projected(source, location, style, shadow=shadow), count))
    for paint in paints:
        builder.polygon(points, paint)


def _effective_style(
    source: AltiumSchSheetEntry, context: SheetEntryPaintContext
) -> int:
    side, io = source.side, source.io_type
    style = source.style
    if context.show_direction:
        if io == 3:
            style = 3
        elif (io, side) in ((1, 1), (2, 0), (1, 3), (2, 2)):
            style = 2
        elif (io, side) in ((2, 1), (1, 0), (1, 2), (2, 3)):
            style = 1
    if context.is_harness:
        style = 3
    if side in (2, 3) and style in (1, 2):
        style = 3 - style
    return {4: 0, 5: 2, 6: 1, 7: 3}.get(style, style)


def _width(source: AltiumSchSheetEntry) -> int:
    return (1_500_000, 800_000, 1_200_000, 1_500_000)[int(source.arrow_kind)]


def _projected(
    source: AltiumSchSheetEntry,
    location: NativePoint,
    style: int,
    *,
    shadow: bool = False,
) -> Iterator[Point]:
    for x, y in _native_points(source, style):
        x = unchecked_i32(x + location[0])
        y = unchecked_i32(y + location[1])
        if shadow:
            x, y = unchecked_i32(x + 50_000), unchecked_i32(y - 100_000)
        yield _project(_native_point_storage(x, y))


def _native_points(source: AltiumSchSheetEntry, style: int) -> Iterator[NativePoint]:
    width = _width(source)
    if int(source.arrow_kind) == 1:
        points, offset = _triangle(style, width // 2)
    else:
        points, offset = _outline(source, style, width), width
    shift = -offset if source.side in (1, 2) else 0
    for x, y in points:
        x = unchecked_i32(x + shift)
        yield (-y, x) if source.side in (2, 3) else (x, y)


def _triangle(style: int, half: int) -> tuple[Iterator[NativePoint], int]:
    right, left = style in (2, 3), style in (1, 3)
    points: tuple[NativePoint, ...] = (
        ((0, -400_000), (0, 400_000), (half, 0), (0, -400_000))
        if right
        else ((0, 400_000), (0, -400_000))
    )
    offset = half if right else 0
    if left:
        points = tuple((x + half, y) for x, y in points)
        tail = ((half, -400_000), (0, 0), (half, 400_000))
        offset += half
    else:
        if not right:
            points = tuple((x + half * 2, y) for x, y in points)
            offset += half * 2
        tail = ((0, -400_000), (0, 400_000))
    return iter((*points, *tail)), offset


def _outline(
    source: AltiumSchSheetEntry, style: int, width: int
) -> Iterator[NativePoint]:
    kind = int(source.arrow_kind)
    if kind == 2:
        yield from _arrow(style, width // 3)
        return
    if style in (2, 3):
        yield from ((width - 400_000, 400_000), (width, 0), (width - 400_000, -400_000))
    elif kind == 3:
        yield from ((width, 400_000), (width - 400_000, 0), (width, -400_000))
    else:
        yield from ((width, 400_000), (width, -400_000))
    if style in (1, 3):
        yield from ((400_000, -400_000), (0, 0), (400_000, 400_000))
    elif kind == 3:
        yield from ((0, -400_000), (400_000, 0), (0, 400_000))
    else:
        yield from ((0, -400_000), (0, 400_000))


def _arrow(style: int, third: int) -> Iterator[NativePoint]:
    if style in (2, 3):
        for index in range(366):
            x, y = _arrow_point(index, third)
            yield x + third * 2, y
    else:
        yield from ((third * 3, 100_000), (third * 3, -100_000))
    if style in (1, 3):
        for index in range(365, -1, -1):
            x, y = _arrow_point(index, third)
            yield third - x, y
    else:
        yield from ((0, -100_000), (0, 100_000))


def _arrow_point(index: int, width: int) -> NativePoint:
    # Altium's arrow creation's second half reverses and Y-mirrors the first 183 points.
    mirror = index >= 183
    sample = 365 - index if mirror else index
    angle = math.atan2(400_000, width)
    thickness = int(200_000 / math.sin(angle))
    if sample == 0:
        point = width - thickness - int(100_000 / math.tan(angle)), 100_000
    elif sample == 182:
        point = width, 0
    else:
        center = width - thickness // 2 - int(300_000 / math.tan(angle))
        radians = (181 - sample) / 180.0 * math.pi + math.pi / 2.0 - angle
        point = (
            center + int(100_000 * math.cos(radians)),
            300_000 + int(100_000 * math.sin(radians)),
        )
    return (point[0], -point[1]) if mirror else point


def _emit_text(
    builder: SceneBuilder,
    source: AltiumSchSheetEntry,
    context: SheetEntryPaintContext,
    text: NetTextPainter,
    display: str,
) -> None:
    if context.single_slash_negation and display.startswith("\\"):
        raise SchPaintRenderError("render", "unsupported_direct_entry_single_slash")
    if not display:
        return
    # The entry drawing measures the original display before the marked-text path.
    # The accepted streaming clean guard only charges inevitable emitted text.
    clean = _clean_output(builder, display)
    font_id = _entry_font_id(text.labels, source.text_font_id)
    font_identity = text.labels._font_key(font_id)
    text.labels.check_output(
        builder,
        clean,
        font_id,
        context.text_color,
        rotation=90.0 if source.side in (2, 3) else 0.0,
        font_identity=font_identity,
    )
    _, height = text.measure(display, font_id)
    half = int(height) // 2
    anchor, alignment = _text_placement(source, context.location, half)
    vertical = source.side in (2, 3)
    text.draw(
        builder,
        display,
        font_id,
        (unchecked_i32(anchor[0]), unchecked_i32(anchor[1])),
        context.text_color,
        alignment=alignment,
        bottom=True,
        orientation=1 if vertical else 0,
        font_identity=font_identity,
    )


def _entry_font_id(labels: LabelPainter, identifier: int) -> int:
    if identifier:
        return identifier
    # Altium's font info lookup at rotation 0 selects HorizontalSysFontId, irrespective
    # of entry side. Native default creation belongs to request preparation, not the
    # source.
    expected: _FontKey = (
        altium_name_key("Times New Roman"),
        10,
        0,
        False,
        False,
        False,
        False,
    )
    for native_id in labels.fonts.fonts:
        if labels._font_key(native_id) == expected:
            return native_id
    raise SchPaintRenderError("render", "missing_direct_horizontal_system_font")


def _text_placement(
    source: AltiumSchSheetEntry, location: NativePoint, half_height: int
) -> tuple[NativePoint, Literal["left", "right"]]:
    x, y = location
    width = _width(source)
    if source.side in (2, 3):
        anchor = (
            x + half_height,
            y + (width + 500_000) * (1 if source.side == 3 else -1),
        )
        return anchor, "left" if source.side == 3 else "right"
    anchor = (x + (width + 500_000) * (-1 if source.side == 1 else 1), y - half_height)
    return anchor, "right" if source.side == 1 else "left"
