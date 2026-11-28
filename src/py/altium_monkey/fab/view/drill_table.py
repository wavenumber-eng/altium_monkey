"""Altium's Drill Table, which a TrueType ``.Legend`` draws.

A TrueType text reading ``.Legend`` on the drill drawing layer draws the PCB
editor's Drill Table object (the research note on drill legend tables).
Every length is in internal units, as Altium keeps them. With
H the height of the text's ink as drawn and h its height:

- m = 3 H / 4 and a row R = 2 m + H high; a table has its header, a row per
  symbol and the total row, so (rows + 2) R high, from the footnote's height
  f up;
- columns: Symbol, Count, Hole Size, then Hole Length and Routed Path Length
  when the first table drawn has a slot, Plated and Hole Type; each column is
  as wide as its widest text's ink (the symbol column at least the symbol's
  half size), its text 2 m from the table's left in the first column and m
  right of the border before it in the others, its right border m after
  that width; the last column a further m wide;
- texts in the text's own TrueType face, the column titles 1.2 h high, the
  rest h high, each with its ink's left end on its x and its baseline on its
  row: the titles at (rows + 1) R + m + f, the rows down from there one R
  apart, ``N Total`` at m + f in the Count column; rows by hole count, then
  by size;
- borders 15 mil wide (the Drill Table's default line width): round the
  table, under the titles, over the total row and between the columns;
- a symbol centred a 1.6th of the text's width right of the Symbol column's
  text and H / 1.8 above its row's baseline, H / 0.9 wide, drawn by the
  editor's live drill symbols: the graphic symbols in
  lines 10.53 mil wide (measured, the same at every text size), from the
  sixteenth place on ``chr(place + 50)`` in the Default stroke font, H / 0.9
  high, centred and then moved a line width left and down;
- a table whose pair has a slot stands on the slot footnote: ``Slot
  definitions :`` 2 m right of the table's left, the labels Routed Path
  Length (upper) and Hole Length (lower) 3 m after its ink, each definition
  m after its label's ink, the lines f / 2 apart, f twice the ink height of
  ``Hole Length``.

Altium draws every drill pair's table into every drill drawing, all from one
origin, so they overlap (BugCrunch #4600, #5698, #8939, #9023); the whole
drawing then moves so that its lowest, leftmost ink is on the text's
position. The Fab view draws each pair's own table in its drawing and does
not reproduce the overlap: a drill drawing is a documentation layer, where a
buggy Altium drawing is fixed, not copied (owner policy).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_text_to_polygon import TextPolygonResult, render_pcb_text
from altium_monkey.fab.geometry.placed import PlacedPoint, PlacedStroke
from altium_monkey.fab.view.drill_symbols import live_symbol_strokes

if TYPE_CHECKING:
    from altium_monkey.fab.view.drill_legend import LegendRow
    from altium_monkey.fab.view.pcb_fab_view import PcbFabView, DrawnItem

_NM_PER_UNIT = 2.54
_MIL = 10_000
# The Drill Table's default line width, and its live symbols' line width.
_BORDER_UNITS = 15 * _MIL
_SYMBOL_PEN_UNITS = 105_300
# Altium's titles.
_HOLE_LENGTH = "Hole Length"
_ROUTED = "Routed Path Length"
_SLOT = 2
_HOLE_TYPES = {0: "Round", 1: "Square", _SLOT: "Slot"}
BORDER_KIND = "drill_legend"
SYMBOL_KIND = "drill_mark"


@dataclass
class _Text:
    text: str
    x: float
    y: float
    height: int


@dataclass
class _Table:
    texts: list[_Text] = field(default_factory=list)
    lines: list[tuple[PlacedPoint, PlacedPoint]] = field(default_factory=list)
    symbols: list[PlacedStroke] = field(default_factory=list)


class _Faces:
    """The ``.Legend`` text's TrueType face: ink boxes and outlines."""

    def __init__(self, view: PcbFabView, legend: AltiumPcbText) -> None:
        from altium_monkey.fab.view.pcb_fab_view import _gdi_font_placement

        self.view = view
        self.legend = legend
        self.renderer, self.resolver = view._truetype_services(legend)
        self._placement = _gdi_font_placement
        self._boxes: dict[tuple[str, int], tuple[float, float, float, float]] = {}

    def record(self, text: str, x: float, y: float, height: int) -> AltiumPcbText:
        record = copy(self.legend)
        record.text_content = text
        record.x = round(x)
        record.y = round(y)
        record.height = height
        record.rotation = 0.0
        record.is_mirrored = False
        record.is_frame = False
        return record

    def box(self, text: str, height: int) -> tuple[float, float, float, float]:
        """``text``'s ink box (units) with its position at 0, 0."""

        key = (text, height)
        found = self._boxes.get(key)
        if found is None:
            record = self.record(text, 0, 0, height)
            rendered = render_pcb_text(
                record,
                truetype_renderer=self.renderer,
                font_resolver=self.resolver,
                text_override=text,
                truetype_gdi_placement=self._placement(
                    record, self.renderer, self.resolver
                ),
            )
            points = (
                [
                    point
                    for character in rendered.characters
                    for polygon in character
                    for point in polygon.outline
                ]
                if isinstance(rendered, TextPolygonResult)
                else []
            )
            if not points:
                found = (0.0, 0.0, 0.0, 0.0)
            else:
                per_mm = 1e6 / _NM_PER_UNIT
                xs = [p[0] * per_mm for p in points]
                ys = [p[1] * per_mm for p in points]
                found = (min(xs), min(ys), max(xs), max(ys))
            self._boxes[key] = found
        return found

    def width(self, text: str, height: int) -> float:
        box = self.box(text, height)
        return box[2] - box[0]

    def ink_height(self, text: str, height: int) -> int:
        box = self.box(text, height)
        return round(box[3] - box[1])


def _hole_size(units: int) -> str:
    return f"{units / _MIL:.2f}mil ({units * _NM_PER_UNIT / 1e6:.3f}mm)"


def _cells(row: LegendRow, slot_columns: bool) -> list[str]:
    cells = ["", str(row.count), _hole_size(row.size)]
    if slot_columns:
        if row.kind == _SLOT:
            cells += [_hole_size(row.length), _hole_size(row.length - row.size)]
        else:
            cells += ["-", "-"]
    cells += ["PTH" if row.plated else "NPTH", _HOLE_TYPES.get(row.kind, "Round")]
    return cells


def table_rows(rows: Sequence[LegendRow]) -> list[LegendRow]:
    """Altium's row order: by hole count, then by size."""

    return sorted(rows, key=lambda row: (row.count, row.size))


def _table(
    faces: _Faces,
    rows: Sequence[LegendRow],
    slot_columns: bool,
    hole_id: str,
) -> _Table:
    legend = faces.legend
    h = int(legend.height)
    header = int(h * 1.2)
    big_h = faces.ink_height(".Legend", h)
    m = 3 * big_h // 4
    pitch = 2 * m + big_h
    slots = any(row.kind == _SLOT for row in rows)
    titles = ["Symbol", "Count", "Hole Size"]
    if slot_columns:
        titles += [_HOLE_LENGTH, _ROUTED]
    titles += ["Plated", "Hole Type"]
    ordered = table_rows(rows)
    body = [_cells(row, slot_columns) for row in ordered]
    total = sum(row.count for row in ordered)
    half = int(int(big_h / 1.2) / 1.5)
    table = _Table()
    foot = 0
    if slots:
        label = faces.ink_height(_HOLE_LENGTH, h)
        start = 2 * m
        table.texts.append(_Text("Slot definitions :", start, label, h))
        labels = m + faces.width("Slot definitions :", h) + start
        table.texts.append(_Text(_ROUTED, labels, label, h))
        table.texts.append(
            _Text(
                "= Calculated from tool start centre position to tool end centre "
                "position.",
                m + faces.width(_ROUTED, h) + labels,
                label,
                h,
            )
        )
        table.texts.append(_Text(_HOLE_LENGTH, labels, 0, h))
        table.texts.append(
            _Text(
                f" = {_ROUTED} + Tool Size = Slot length as defined in the PCB layout",
                m + faces.width(_HOLE_LENGTH, h) + labels,
                0,
                h,
            )
        )
        foot = 2 * label
    count = len(ordered)
    top = (count + 2) * pitch + foot
    left = m
    xs: list[float] = []
    dividers: list[float] = []
    for column, title in enumerate(titles):
        widest = faces.width(title, header)
        for cells in body:
            if cells[column]:
                widest = max(widest, faces.width(cells[column], h))
        if column == 0:
            widest = max(widest, half)
        if column == 1:
            widest = max(widest, faces.width(f"{total} Total", h))
        xs.append(left + m)
        left += 2 * m + widest
        if column < len(titles) - 1:
            dividers.append(left)
    right = left + m
    for column, title in enumerate(titles):
        table.texts.append(
            _Text(title, xs[column], (count + 1) * pitch + m + foot, header)
        )
    pen = _SYMBOL_PEN_UNITS * _NM_PER_UNIT
    for index, (row, cells) in enumerate(zip(ordered, body, strict=True)):
        y = (count - index) * pitch + m + foot
        for column, cell in enumerate(cells[1:], 1):
            table.texts.append(_Text(cell, xs[column], y, h))
        centre = (
            (xs[0] + int(legend.stroke_width / 1.6) // 2) * _NM_PER_UNIT,
            (y + half) * _NM_PER_UNIT,
        )
        table.symbols += _symbol(hole_id, centre, row.place, 2 * half, pen)
    table.texts.append(_Text(f"{total} Total", xs[1], m + foot, h))
    for y in (foot, foot + pitch, top - pitch, top):
        table.lines.append(((0, y), (right, y)))
    for x in (0, *dividers, right):
        table.lines.append(((x, foot), (x, top)))
    return table


def _symbol(
    hole_id: str, centre: PlacedPoint, place: int, size_units: int, pen: float
) -> list[PlacedStroke]:
    """The live drill symbol ``place`` over ``centre``: a graphic one, or
    ``chr(place + 50)`` in the Default stroke font, its ink box centred."""

    strokes = live_symbol_strokes(
        hole_id, centre, place, size_units * _NM_PER_UNIT, pen
    )
    return [replace(stroke, kind=SYMBOL_KIND) for stroke in strokes]


def _bounds(faces: _Faces, tables: Sequence[_Table]) -> tuple[float, float]:
    """The lowest, leftmost ink of ``tables`` (units)."""

    xs: list[float] = []
    ys: list[float] = []
    border = _BORDER_UNITS / 2.0
    for table in tables:
        for item in table.texts:
            box = faces.box(item.text, item.height)
            xs.append(item.x + box[0])
            ys.append(item.y + box[1])
        for (x1, y1), (x2, y2) in table.lines:
            xs.append(min(x1, x2) - border)
            ys.append(min(y1, y2) - border)
        for stroke in table.symbols:
            reach = stroke.width / 2.0
            points = [stroke.start, stroke.end]
            if stroke.center is not None:
                radius = math.dist(stroke.center, stroke.start)
                points = [(stroke.center[0] - radius, stroke.center[1] - radius)]
            for x, y in points:
                xs.append((x - reach) / _NM_PER_UNIT)
                ys.append((y - reach) / _NM_PER_UNIT)
    return (min(xs, default=0.0), min(ys, default=0.0))


def truetype_tables(
    view: PcbFabView,
    legend: AltiumPcbText,
    legend_index: int,
    pair_rows: Sequence[Sequence[LegendRow]],
    layer: str,
) -> tuple[list[PlacedStroke], list[DrawnItem]]:
    """The Drill Tables of ``pair_rows`` (each a drill pair's rows, the first
    in Altium's drawing order first) for the TrueType ``legend`` on
    ``layer``, moved together onto the text: the borders and symbols as
    strokes, the texts as text outline items, none naming a record."""

    from altium_monkey.fab.view.pcb_fab_view import (
        LayerSelection,
        _CopperSourceCandidate,
        _render_text_outlines,
    )
    from altium_monkey.altium_pcb_enums import PcbLayer
    from altium_monkey.altium_pcb_layer_ref import PcbLayerRef

    faces = _Faces(view, legend)
    tables = [table for table in pair_rows if table]
    if not tables:
        return [], []
    slot_columns = any(row.kind == _SLOT for row in tables[0])
    hole_id = f"legend.text.{legend_index}"
    built = [_table(faces, rows, slot_columns, hole_id) for rows in tables]
    low_x, low_y = _bounds(faces, built)
    dx = legend.x - low_x
    dy = legend.y - low_y
    shift = (dx * _NM_PER_UNIT, dy * _NM_PER_UNIT)
    border = _BORDER_UNITS * _NM_PER_UNIT
    strokes: list[PlacedStroke] = []
    outlines: list[DrawnItem] = []
    selector = LayerSelection(PcbLayerRef.from_legacy(PcbLayer.DRILL_DRAWING))
    ordinal = 0
    for table in built:
        for (x1, y1), (x2, y2) in table.lines:
            strokes.append(
                PlacedStroke(
                    layer,
                    None,
                    BORDER_KIND,
                    hole_id,
                    None,
                    ((x1 + dx) * _NM_PER_UNIT, (y1 + dy) * _NM_PER_UNIT),
                    ((x2 + dx) * _NM_PER_UNIT, (y2 + dy) * _NM_PER_UNIT),
                    None,
                    False,
                    border,
                    "round",
                )  # fmt: skip
            )
        for stroke in table.symbols:
            strokes.append(
                replace(
                    stroke,
                    layer=layer,
                    start=(stroke.start[0] + shift[0], stroke.start[1] + shift[1]),
                    end=(stroke.end[0] + shift[0], stroke.end[1] + shift[1]),
                    center=(
                        None
                        if stroke.center is None
                        else (stroke.center[0] + shift[0], stroke.center[1] + shift[1])
                    ),
                )
            )
        for item in table.texts:
            if not item.text.strip():
                continue
            record = faces.record(item.text, item.x + dx, item.y + dy, item.height)
            candidate = _CopperSourceCandidate(
                "texts", legend_index, legend_index, "exact", record
            )
            drawn, _ = _render_text_outlines(
                candidate, record, selector, None, None, faces.renderer, faces.resolver
            )
            # The table's texts are the table's, as its borders and symbols
            # are, not the ``.Legend`` Text's glyphs: they name no record.
            for outline in drawn:
                outlines.append(
                    replace(
                        outline,
                        id=f"drill_table.text.{legend_index}.{ordinal}",
                        source_object=None,
                    )
                )
                ordinal += 1
    return strokes, outlines
