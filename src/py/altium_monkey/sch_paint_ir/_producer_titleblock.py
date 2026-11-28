"""Direct native-frame drawing of built-in schematic title blocks."""

from __future__ import annotations

from dataclasses import dataclass

from altium_monkey._sch_managed_numeric import unchecked_i32

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_label import LabelPainter
from ._producer_pin import solid_brush
from ._producer_sheet import _grid_stroke, _native_line


type _Line = tuple[int, int, int, int]
type _Text = tuple[str, int, int]


@dataclass(frozen=True, slots=True, kw_only=True)
class TitleBlockContext:
    """Resolved native sheet anchor and shared document drawing appearance."""

    native_anchor: tuple[int, int]
    color: int
    system_font: int
    sheet_style_description: str
    optimized: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class StandardTitleBlockText:
    """Actual request date and filename after native display-context resolution."""

    current_date: str
    document_filename: str


# Altium's document and ANSI title block drawings emit separate
# line operations in this order; adjoining segments are not a polyline.
_STANDARD_LINES: tuple[_Line, ...] = (
    (-35000000, 8000000, 0, 8000000),
    (-35000000, 5000000, 0, 5000000),
    (-35000000, 2000000, 0, 2000000),
    (-35000000, 1000000, 0, 1000000),
    (-35000000, 8000000, -35000000, 0),
    (-10000000, 5000000, -10000000, 2000000),
    (-30000000, 5000000, -30000000, 2000000),
    (-15000000, 2000000, -15000000, 0),
)

_ANSI_LINES: tuple[_Line, ...] = (
    (0, 17500000, -62500000, 17500000),
    (-62500000, 0, -62500000, 17500000),
    (-42500000, 0, -42500000, 17500000),
    (0, 12500000, -42500000, 12500000),
    (0, 6300000, -42500000, 6300000),
    (0, 2500000, -42500000, 2500000),
    # These two short endpoints are literal native values in the painter.
    (-42500000, 6300000, -625, 6300000),
    (-42500000, 2500000, -625, 2500000),
    (-38700000, 2500000, -38700000, 6300000),
    (-32500000, 0, -32500000, 2500000),
    (-17500000, 0, -17500000, 2500000),
    (-27600000, 2500000, -27600000, 6300000),
    (-3600000, 2500000, -3600000, 6300000),
)


def emit_standard_titleblock(
    builder: SceneBuilder,
    labels: LabelPainter,
    context: TitleBlockContext,
    text: StandardTitleBlockText,
) -> None:
    """Draw a standard title using already resolved request date and filename."""
    texts: tuple[_Text, ...] = (
        ("Title", -34500000, 8000000),
        ("Number", -29500000, 5000000),
        ("Revision", -9500000, 5000000),
        ("Size", -34500000, 5000000),
        (context.sheet_style_description, -34000000, 3500000),
        ("Date:", -34500000, 2000000),
        (text.current_date, -30000000, 2000000),
        ("Sheet   of", -14500000, 2000000),
        ("File:", -34500000, 1000000),
        (text.document_filename, -30000000, 1000000),
        ("Drawn By:", -14500000, 1000000),
    )
    _emit_titleblock(builder, labels, context, _STANDARD_LINES, texts)


def emit_ansi_titleblock(
    builder: SceneBuilder, labels: LabelPainter, context: TitleBlockContext
) -> None:
    """Draw an ANSI title without date or document-filename inputs."""
    texts: tuple[_Text, ...] = (
        ("Scale", -42000000, 2500000),
        ("Sheet", -17000000, 2500000),
        ("Size", -42000000, 6300000),
        ("FCSM No.", -38200000, 6300000),
        ("DWG No.", -27100000, 6300000),
        ("Rev", -3100000, 6300000),
        (context.sheet_style_description, -42000000, 5000000),
    )
    _emit_titleblock(builder, labels, context, _ANSI_LINES, texts)


def _emit_titleblock(
    builder: SceneBuilder,
    labels: LabelPainter,
    context: TitleBlockContext,
    lines: tuple[_Line, ...],
    texts: tuple[_Text, ...],
) -> None:
    stroke = _grid_stroke(solid_brush(context.color).color, "solid")
    builder.check_draw_packet(
        tuple(
            dto.DrawLines(points_mil=[], stroke=stroke, source=None, extensions={})
            for _ in lines
        ),
        point_count=2 * len(lines),
        has_bounds=True,
    )
    if not context.optimized:
        for text, _, _ in texts:
            builder.check_text_input(text)
    # The native painter obtains SystemFont before its lines even when optimized
    # drawing suppresses text. Reuse this request's font and transform identity.
    labels._font(context.system_font)
    if not context.optimized:
        for text, _, _ in texts:
            labels.check_output(builder, text, context.system_font, context.color)
    x, y = context.native_anchor
    for x1, y1, x2, y2 in lines:
        # Altium's border line drawing receives native Int32 sums before float
        # projection.
        _native_line(
            builder,
            (unchecked_i32(x + x1), unchecked_i32(y + y1)),
            (unchecked_i32(x + x2), unchecked_i32(y + y2)),
            stroke,
        )
    if context.optimized:
        return
    for text, dx, dy in texts:
        # Altium's title block text drawing uses applyAlignment=false: no measurement or
        # bottom-alignment offset precedes the native DrawString anchor.
        labels.draw(
            builder,
            text,
            context.system_font,
            (unchecked_i32(x + dx), unchecked_i32(y + dy)),
            context.color,
        )
