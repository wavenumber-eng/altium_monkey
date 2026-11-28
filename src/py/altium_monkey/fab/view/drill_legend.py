"""Altium's ``.Legend`` drill table, drawn in a drill pair's drawing film.

A text reading ``.Legend`` on the drill drawing layer is not drawn as its
text: Altium draws a drill table there.

A stroke text draws the Gerber writer's own table ("Symbol / Hit Count / Finished
Hole Size / Plated / Hole Type"; 26.10.1.6 and 25.8.1). Each drill pair's
drawing holds the table of its own holes. With H the text's height, W its width and
P = 1.6 W:

- header texts are 1.2 H high stroked P, the others H high stroked W, the
  borders stroked P; sizes are written millimetres first, ``0.2032mm
  (8mil)``, whatever the board's display unit;
- lines stand 2 H apart, upward from the text's baseline: when the board has
  slots, the ``Slot definitions :`` footnote's two lines (and the Physical
  Length and Rout Path Length columns, in every pair's table), then
  ``N  Total``, then a row per symbol: round holes by size (plated first),
  then square holes, then slots; the header row is 2.7 H high, its baseline
  0.9 H above its bottom, the others span 0.5 H below to 1.5 H above their
  baselines;
- a text starts 2 p + 1.2 H + P after the ink of the text before it (p its
  pen), borders standing halfway; the symbol column starts at the text's
  position, its border twice the half gap to the left;
- ``Total`` is a second text after the count; the footnote's labels follow
  ``Slot definitions :`` so, and its definitions start 2 p after the wider
  label, with a leading space in the table's font;
- a graphic symbol is 4 floor(H / 5) mil wide, centred H / 2 above its row's
  baseline, its lines a tenth of the Gerber setup's symbol size wide; a
  letter symbol is text H high stroked W from the symbol's centre.

A TrueType text draws the PCB editor's Drill Table instead (``drill_table``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_text_to_polygon import StrokeTextResult, render_pcb_text
from altium_monkey.fab.geometry.placed import PlacedPoint, PlacedStroke
from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.fab.view.counterholes import DrawnCounterhole
from altium_monkey.fab.view.drill_symbols import (
    GRAPHIC_SYMBOLS,
    DrillSymbols,
    hole_shape,
    letters,
    symbol_strokes,
    units,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.pcb_fab_view import (
        PcbFabView,
        DrawnHole,
        DrawnItem,
    )

# Nanometres per Altium internal unit (1e-4 mil) and per mil.
_NM_PER_UNIT = 2.54
_NM_PER_MIL = 25_400.0
# The kinds of a table's strokes: its texts, its borders, its symbols.
TEXT_KIND = "text_stroke"
BORDER_KIND = "drill_legend"
SYMBOL_KIND = "drill_mark"
_ROUND, _SQUARE, _SLOT = 0, 1, 2
_HOLE_TYPES = {_ROUND: "Round", _SQUARE: "Square", _SLOT: "Slot"}
_ROUTED = "Rout Path Length"
_PHYSICAL = "Physical Length"


@dataclass(frozen=True)
class LegendRow:
    """One symbol's row: its place, hole count and hole class
    (``[size][length][shape][plated]``, internal units)."""

    place: int
    count: int
    size: int
    length: int
    kind: int
    plated: bool


def is_legend(source: object) -> bool:
    """Whether a text is the ``.Legend`` special string."""

    return (
        isinstance(source, AltiumPcbText)
        and isinstance(source.text_content, str)
        and source.text_content.strip().casefold() == ".legend"
    )


def legend_rows(
    classes: Sequence[tuple[int, tuple[int, int, int, int]]],
) -> list[LegendRow]:
    """The table's rows from each hole's symbol place and class, in Altium's
    order: round holes by size, plated first, then square holes, then
    slots."""

    rows: dict[int, LegendRow] = {}
    for place, (size, length, kind, plated) in classes:
        found = rows.get(place)
        if found is None:
            rows[place] = LegendRow(place, 1, size, length, kind, bool(plated))
        else:
            rows[place] = LegendRow(
                place,
                found.count + 1,
                found.size,
                found.length,
                found.kind,
                found.plated,
            )
    # Python's sort is stable: rows of one kind and size keep class order.
    return sorted(rows.values(), key=_sort_key)


def _sort_key(row: LegendRow) -> tuple[int, int, int]:
    return (row.kind, row.size, row.length)


def flipped_ties(rows: Sequence[LegendRow]) -> list[LegendRow]:
    """``rows`` with each run of one kind and size reversed: Altium sorts
    one list again for every table it draws, and its sort swaps rows that
    tie (a board's five tables alternate their two 30 mil rows, plated and
    not, and the first table reverses class order)."""

    found: list[LegendRow] = []
    run: list[LegendRow] = []
    for row in rows:
        if run and _sort_key(run[0]) != _sort_key(row):
            found += reversed(run)
            run = []
        run.append(row)
    found += reversed(run)
    return found


def _trimmed(value: float, places: int) -> str:
    text = f"{value:.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def size_text(units: int) -> str:
    """A size as the classic table writes it: ``0.2032mm (8mil)``."""

    mm = units * _NM_PER_UNIT / 1e6
    return f"{_trimmed(mm, 4)}mm ({_trimmed(units / 10_000.0, 3)}mil)"


@dataclass
class _Writer:
    """Strokes of texts in the legend's own font, on the film's layer."""

    legend: AltiumPcbText
    layer: str
    item_id: str
    advances: dict[int, float] | None
    strokes: list[PlacedStroke]

    def lines(
        self, text: str, height: float, width: float
    ) -> list[tuple[float, float, float, float]]:
        """``text``'s stroke centrelines (nm) with its origin at 0, 0."""

        record = copy(self.legend)
        record.text_content = text
        record.x = 0
        record.y = 0
        record.height = max(1, round(height / _NM_PER_UNIT))
        record.stroke_width = max(1, round(width / _NM_PER_UNIT))
        record.rotation = 0.0
        record.is_mirrored = False
        record.is_frame = False
        rendered = render_pcb_text(
            record, text_override=text, stroke_advance_adjustments=self.advances
        )
        if not isinstance(rendered, StrokeTextResult):
            return []
        return [
            (x1 * 1e6, y1 * 1e6, x2 * 1e6, y2 * 1e6)
            for x1, y1, x2, y2 in rendered.lines
        ]

    def ink_end(self, text: str, height: float, width: float) -> float:
        """How far right of its origin ``text``'s ink reaches."""

        lines = self.lines(text, height, width)
        return max((max(x1, x2) for x1, _, x2, _ in lines), default=0.0)

    def text(self, text: str, at: PlacedPoint, height: float, width: float) -> float:
        """Draw ``text`` with its origin at ``at``; its ink's right end."""

        end = at[0]
        for x1, y1, x2, y2 in self.lines(text, height, width):
            start = (at[0] + x1, at[1] + y1)
            stop = (at[0] + x2, at[1] + y2)
            end = max(end, start[0], stop[0])
            self.strokes.append(self._stroke(TEXT_KIND, start, stop, width))
        return end

    def line(self, start: PlacedPoint, end: PlacedPoint, width: float) -> None:
        self.strokes.append(self._stroke(BORDER_KIND, start, end, width))

    def _stroke(
        self, kind: str, start: PlacedPoint, end: PlacedPoint, width: float
    ) -> PlacedStroke:
        return PlacedStroke(
            self.layer, None, kind, self.item_id, None,
            start, end, None, False, width, "round",
        )  # fmt: skip


def classic_table(
    legend: AltiumPcbText,
    rows: Sequence[LegendRow],
    slots: bool,
    layer: str,
    symbol_size_nm: float,
    advances: dict[int, float] | None,
    item_id: str,
) -> list[PlacedStroke]:
    """The stroke ``.Legend``'s table of ``rows`` on ``layer``: Altium's
    Gerber drill table (module docstring). ``slots`` says the board has
    slots; ``symbol_size_nm`` is the Gerber setup's drill drawing symbol
    size, whose tenth strokes the graphic symbols."""

    writer = _Writer(legend, layer, item_id, advances, [])
    h = legend.height * _NM_PER_UNIT
    w = legend.stroke_width * _NM_PER_UNIT
    pen = 1.6 * w
    bold = 1.4 * w
    header_h = 1.2 * h
    gap = 1.2 * h + pen
    half = gap / 2.0
    x0 = legend.x * _NM_PER_UNIT
    y0 = legend.y * _NM_PER_UNIT
    headers = ["Symbol", "Hit Count", "Finished Hole Size"]
    if slots:
        headers += [_PHYSICAL, _ROUTED]
    headers += ["Plated", "Hole Type"]
    total = sum(row.count for row in rows)
    body: list[list[str]] = []
    for row in rows:
        cells = ["", str(row.count), size_text(row.size)]
        if slots:
            routed = row.length - row.size
            cells += (
                [size_text(row.length), size_text(routed)]
                if row.kind == _SLOT
                else ["", ""]
            )
        cells += ["PTH" if row.plated else "NPTH", _HOLE_TYPES.get(row.kind, "Round")]
        body.append(cells)
    symbol_width = 4.0 * math.floor(h / _NM_PER_MIL / 5.0 + 1e-9) * _NM_PER_MIL
    # Each column's right: the furthest its texts' ink, plus twice their pen,
    # reach right of its texts' start.
    count_end = writer.ink_end(str(total), h, w)
    total_gap = count_end + 2.0 * w + gap
    reaches: list[float] = []
    for column, header in enumerate(headers):
        reach = writer.ink_end(header, header_h, pen) + 2.0 * pen
        for cells in body:
            if cells[column]:
                reach = max(reach, writer.ink_end(cells[column], h, w) + 2.0 * w)
        if column == 0:
            for row in rows:
                if row.place >= GRAPHIC_SYMBOLS:
                    end = symbol_width / 2.0 + writer.ink_end(letters(row.place), h, w)
                    reach = max(reach, end + 2.0 * w)
                else:
                    reach = max(reach, symbol_width)
        if column == 1:
            reach = max(reach, total_gap + writer.ink_end("Total", h, w) + 2.0 * w)
        reaches.append(reach)
    starts = [x0]
    for reach in reaches[:-1]:
        starts.append(starts[-1] + reach + gap)
    borders = [x0 - 2.0 * half, *(start - half for start in starts[1:])]
    borders.append(starts[-1] + reaches[-1] + gap)
    # Lines upward from the text's baseline.
    footnote = 2.0 * h if slots else 0.0
    total_line = y0 + 2.0 * footnote
    lines = [total_line + 2.0 * h * (len(rows) - index) for index in range(len(rows))]
    header_bottom = total_line + 2.0 * h * len(rows) + 1.5 * h
    top = header_bottom + 2.7 * h
    left, right = borders[0], borders[-1]
    for y in (top, header_bottom, total_line + 1.5 * h, total_line - 0.5 * h):
        writer.line((left, y), (right, y), pen)
    for x in borders:
        writer.line((x, top), (x, total_line - 0.5 * h), pen)
    for start, header in zip(starts, headers, strict=True):
        writer.text(header, (start, header_bottom + 0.9 * h), header_h, pen)
    for row, cells, baseline in zip(rows, body, lines, strict=True):
        centre = (x0 + symbol_width / 2.0, baseline + h / 2.0)
        if row.place >= GRAPHIC_SYMBOLS:
            writer.text(letters(row.place), (centre[0], baseline), h, w)
        else:
            for stroke in symbol_strokes(
                item_id, centre, row.place, h, pen=symbol_size_nm / 10.0
            ):
                writer.strokes.append(
                    PlacedStroke(
                        layer,
                        None,
                        SYMBOL_KIND,
                        item_id,
                        None,
                        stroke.start,
                        stroke.end,
                        stroke.center,
                        stroke.clockwise,
                        stroke.width,
                        stroke.cap,
                    )  # fmt: skip
                )
        for start, cell in zip(starts[1:], cells[1:], strict=True):
            if cell:
                writer.text(cell, (start, baseline), h, w)
    end = writer.text(str(total), (starts[1], total_line), h, w)
    writer.text("Total", (end + 2.0 * w + gap, total_line), h, w)
    if slots:
        _footnote(writer, x0, y0, h, w, pen, bold)
    return writer.strokes


def _footnote(
    writer: _Writer,
    x0: float,
    y0: float,
    h: float,
    w: float,
    pen: float,
    bold: float,
) -> None:
    """The ``Slot definitions :`` lines, the first 2 H above the second."""

    upper, lower = y0 + 2.0 * h, y0
    end = writer.text("Slot definitions :", (x0, upper), h, bold)
    labels = end + 2.0 * bold + 1.2 * h + pen
    widest = max(
        writer.text(_ROUTED, (labels, upper), h, bold),
        writer.text(_PHYSICAL, (labels, lower), h, bold),
    )
    # The definitions begin with a space in the table's font: the gap is H
    # in Default and 0.7855 H in Sans Serif, its space advances.
    definitions = widest + 2.0 * bold
    writer.text(
        " = Calculated from tool start centre position to tool end centre position.",
        (definitions, upper),
        h,
        w,
    )
    writer.text(
        " = Rout Path Length + Tool Size = Slot length as defined in the PCB layout",
        (definitions, lower),
        h,
        w,
    )


def legend_strokes(
    view: PcbFabView,
    layer: str,
    holes: Sequence[DrawnHole],
    counterholes: Sequence[DrawnCounterhole],
    board_holes: Sequence[DrawnHole],
    symbols: DrillSymbols,
    symbol_size_nm: float,
) -> tuple[list[PlacedStroke], list[object], list[DrawnItem]]:
    """Every ``.Legend`` text's table of one drill pair's ``holes`` and
    ``counterholes`` (``board_holes`` are every hole of the board), with the
    text as each stroke's origin: a stroke text's as strokes, a TrueType
    text's Drill Tables as border and symbol strokes and text outline items
    (``drill_table``; the pair's own table only)."""

    from altium_monkey.fab.view.pcb_fab_view import legend_stroke_advances

    rows = _pair_rows(holes, counterholes, symbols)
    slots = any(
        (shape := hole_shape(hole)) is not None and shape[2] == _SLOT
        for hole in board_holes
    )
    strokes: list[PlacedStroke] = []
    origins: list[object] = []
    artwork: list[DrawnItem] = []
    drawn_tables = 0
    for index, text in enumerate(view._pcbdoc.texts):
        if int(text.layer) != int(PcbLayer.DRILL_DRAWING) or not is_legend(text):
            continue
        if text.font_type == 1:
            from altium_monkey.fab.view.drill_table import truetype_tables

            drawn, items = truetype_tables(view, text, index, [rows], layer)
            strokes += drawn
            origins += [text] * len(drawn)
            artwork += items
            continue
        if text.font_type != 0:
            continue
        # The first table and every second one after it swap tied rows.
        order = flipped_ties(rows) if drawn_tables % 2 == 0 else list(rows)
        drawn_tables += 1
        drawn = classic_table(
            text,
            order,
            slots,
            layer,
            symbol_size_nm,
            legend_stroke_advances(text),
            f"legend.text.{index}",
        )
        strokes += drawn
        origins += [text] * len(drawn)
    return strokes, origins, artwork


def _pair_rows(
    holes: Sequence[DrawnHole],
    counterholes: Sequence[DrawnCounterhole],
    symbols: DrillSymbols,
) -> list[LegendRow]:
    """One drill pair's rows from its holes and counterholes."""

    classes: list[tuple[int, tuple[int, int, int, int]]] = []
    for hole in holes:
        shape = hole_shape(hole)
        if shape is not None and hole.id in symbols.places:
            classes.append((symbols.places[hole.id], shape))
    for item in counterholes:
        if item.id in symbols.places:
            shape = (units(item.diameter_nm), 0, 0, 1 if item.plated else 0)
            classes.append((symbols.places[item.id], shape))
    return legend_rows(classes)
