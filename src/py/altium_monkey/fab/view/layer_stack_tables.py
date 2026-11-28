"""
Layer stack tables as Altium draws them.

Altium saves a layer stack table (a typed SmartUnion, ``UNIONTYPE=3``) as its
settings and the tracks and texts its last rebuild drew. On load it rebuilds
the table from the board's current layer stack, and its outputs draw the
rebuilt primitives, not the saved ones. This module is that rebuild: each
table becomes the tracks and texts Altium builds for it, which the Fab view
draws by its ordinary track and text rules in place of the saved members.

The rules are Altium's own layer stack table rebuild and the SmartUnion
custom-table rules it inherits, with the rows Altium's Layer Stack Manager
gives (the Unions record notes, "How Altium draws a layer stack table").
Coordinates are internal units (10000 per mil).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

from altium_monkey.altium_arithmetic import round_half_away, trunc_div

from altium_monkey.altium_pcb_layer_context import (
    PcbContextBoardRegion,
    PcbContextPhysicalRow,
    PcbLayerContext,
    PcbLayerFace,
    PcbLayerKind,
    PcbPhysicalRowFamily,
    nm_to_internal_units,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_pcbdoc_builder_primitives import build_authored_track
from altium_monkey.altium_pcbdoc_builder_text import build_authored_text
from altium_monkey.altium_pcbdoc_unions import PcbSmartUnionRecord
from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_record_pcb__track import AltiumPcbTrack

# A text's rectangle relative to its location: (x1, y1, x2, y2), unrotated.
TextBox = tuple[int, int, int, int]
TextMeasure = Callable[[AltiumPcbText], TextBox]
_Rect = tuple[int, int, int, int]

LAYER_STACK_TABLE_UNION_TYPE = 3
_UNITS_PER_MIL = 10000
_UNITS_PER_MM = 10000 / 0.0254

# The column types, as Altium saves them.
_NUMBER = 0
_NAME = 1
_MATERIAL = 2
_THICKNESS = 3
_CONSTANT = 4
_GERBER = 5
_SUBSTACK = 6
_COLUMN_TYPES = {
    "numberinstack": _NUMBER,
    "layername": _NAME,
    "material": _MATERIAL,
    "thickness": _THICKNESS,
    "dielectricconstant": _CONSTANT,
    "gerbername": _GERBER,
    "substackindex": _SUBSTACK,
}
# The default column names.
_DEFAULT_NAMES = ("Layer", "Name", "Material", "Thickness", "Constant", "Gerber")
# The text alignments, as Altium saves them.
_CENTRE = 1
_LEFT = 2
_RIGHT = 3
_TOP = 4
_BOTTOM = 5
_ALIGNMENTS = {
    "enonealign": 0,
    "ecentrealign": _CENTRE,
    "eleftalign": _LEFT,
    "erightalign": _RIGHT,
    "etopalign": _TOP,
    "ebottomalign": _BOTTOM,
}
# A substack column's hatch, by |SubstackIndex| mod 15: bit 1 horizontal
# lines, 2 vertical, 4 rising diagonals, 8 falling diagonals.
_HATCH_STYLES = (4, 8, 1, 2, 12, 5, 6, 9, 10, 3, 13, 14, 7, 11, 15)
_HATCH_WIDTH = 10000
_IN_STACK = "InStack"
# The rows the Layer Stack Manager drops: it removes the paste mask layers
# from every stack.
_LEFT_OUT = frozenset({PcbPhysicalRowFamily.SOLDER_PASTE})
# Layers the Layer Stack Manager numbers (the electrical layer types).
_ELECTRICAL = frozenset({PcbPhysicalRowFamily.COPPER, PcbPhysicalRowFamily.PLANE})
_STROKE_FONTS = {"default": "default", "sansserif": "sans-serif", "serif": "serif"}


class LayerStackTableError(ValueError):
    """A table this rebuild cannot draw, with the reason."""


@dataclass
class LayerStackTableGraphics:
    """The tracks and texts Altium builds for one layer stack table."""

    tracks: list[AltiumPcbTrack] = field(default_factory=list)
    texts: list[AltiumPcbText] = field(default_factory=list)
    # What the rebuild leaves out or draws by an unconfirmed rule: (code,
    # message).
    notes: list[tuple[str, str]] = field(default_factory=list)


def layer_stack_table_graphics(
    record: PcbSmartUnionRecord,
    context: PcbLayerContext,
    measure: TextMeasure,
    board_bounds: _Rect | None = None,
) -> LayerStackTableGraphics:
    """
    The primitives Altium draws for the layer stack table ``record``.

    ``measure`` gives a text's rectangle as Altium's text object reports it,
    relative to the text's location and before rotation. ``board_bounds`` is
    the board outline's rectangle (``board_outline_bounds``), which the board
    map scales to the table's width.
    """

    settings = _settings(record)
    table = _Table(settings, context, measure, board_bounds)
    return table.build()


def board_outline_bounds(vertices: Sequence[object]) -> _Rect | None:
    """
    The board outline's rectangle in internal units: its vertices and the
    extremes of its arcs (``BoardOutlineVertex``, mils).
    """

    points: list[tuple[float, float]] = []
    count = len(vertices)
    for vertex in vertices:
        x, y = (
            float(getattr(vertex, "x_mils", 0.0)),
            float(getattr(vertex, "y_mils", 0.0)),
        )
        points.append((x, y))
        if getattr(vertex, "is_arc", False) and count > 1:
            points.extend(_arc_extremes(vertex))
    if not points:
        return None
    xs = [round_half_away(x * _UNITS_PER_MIL) for x, _ in points]
    ys = [round_half_away(y * _UNITS_PER_MIL) for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def _arc_extremes(vertex: object) -> list[tuple[float, float]]:
    """The points of an outline arc's circle at 0, 90, 180 and 270 degrees
    that its saved sweep (counter-clockwise, start to end) passes."""

    cx = float(getattr(vertex, "center_x_mils", 0.0))
    cy = float(getattr(vertex, "center_y_mils", 0.0))
    radius = float(getattr(vertex, "radius_mils", 0.0))
    start = getattr(vertex, "start_angle_deg", None)
    end = getattr(vertex, "end_angle_deg", None)
    if radius <= 0 or start is None or end is None:
        return []
    sweep = (float(end) - float(start)) % 360.0 or 360.0
    points = []
    for angle in (0.0, 90.0, 180.0, 270.0):
        if (angle - float(start)) % 360.0 <= sweep:
            radians = math.radians(angle)
            points.append(
                (cx + radius * math.cos(radians), cy + radius * math.sin(radians))
            )
    return points


# --------------------------------------------------------------------------
# Settings (the table's saved parameters and the SmartUnion text template).


@dataclass(frozen=True)
class _Column:
    kind: int
    name: str
    caption: str
    visible: bool
    autosize: bool
    width: int
    cell_alignment: int
    header_alignment: int
    substack_index: int = -1
    custom_caption: bool = False


@dataclass(frozen=True)
class _Settings:
    layer: PcbLayerRef
    x1: int
    y1: int
    top_aligned: bool
    rotation: float
    mirrored: bool
    line_width: int
    imperial: bool
    draw_map: bool
    map_scale: int
    show_total: bool
    columns: tuple[_Column, ...] | None
    text: _TextTemplate


@dataclass(frozen=True)
class _TextTemplate:
    height: int
    stroke_width: int
    stroke_font: str
    truetype: bool
    font_name: str
    bold: bool
    italic: bool
    rotation: float


def _settings(record: PcbSmartUnionRecord) -> _Settings:
    props = {key.upper(): value for key, value in record.properties.items()}
    # The table's layer by its LAYER_V7 token when it saves one, as Altium
    # draws it: the legacy LAYER names only Mechanical 1 to 16, so a table on
    # a later mechanical layer saves Mechanical 16 there.
    token = props.get("LAYER_V7", "").strip() or props.get("LAYER", "")
    try:
        layer = PcbLayerRef.parse(token)
    except ValueError as exc:
        raise LayerStackTableError(
            f"Layer stack table layer {token!r} is not a PCB layer."
        ) from exc
    return _Settings(
        layer=layer,
        x1=_length(props.get("X1")),
        y1=_length(props.get("Y1")),
        # The saved alignment: bottom 0, top 1.
        top_aligned=props.get("ALIGNMENT", "0").strip() == "1",
        rotation=_number(props.get("ROTATION")),
        mirrored=_flag(props.get("MIRROR")),
        # Altium's default line width, 15 mil.
        line_width=_length(props.get("LINEWIDTH"), 150000),
        # The table's unit: thickness in "%.2fmil" for 1.
        imperial=props.get("UNITS", "1").strip() == "1",
        draw_map=_flag(props.get("DRAWMAP"), True),
        map_scale=_integer(props.get("BOARDMAPSCALE"), 100),
        show_total=_flag(props.get("SHOWTOTALTHICKNESS"), False),
        columns=_saved_columns(props),
        text=_text_template(record),
    )


def _text_template(record: PcbSmartUnionRecord) -> _TextTemplate:
    """The text the table copies for its captions and cells: the record's
    text section, the keys after the last ``SELECTION`` header."""

    items = record.items or tuple(record.properties.items())
    start = 0
    for index, (key, _) in enumerate(items):
        if key.upper() == "SELECTION":
            start = index
    text = {key.upper(): value for key, value in items[start:]}
    for key, value in record.properties.items():
        text.setdefault(key.upper(), value)
    return _TextTemplate(
        height=_length(text.get("HEIGHT"), 600000),
        stroke_width=_length(text.get("WIDTH"), 100000),
        stroke_font=(text.get("FONT") or "DEFAULT").strip().lower(),
        truetype=_flag(text.get("USETTFONTS")),
        font_name=(text.get("FONTNAME") or "Arial").strip(),
        bold=_flag(text.get("BOLD")),
        italic=_flag(text.get("ITALIC")),
        rotation=_number(text.get("ROTATION")),
    )


def _saved_columns(props: Mapping[str, str]) -> tuple[_Column, ...] | None:
    """The saved columns (``COLUMNCOUNT``, ``COLUMN#n``), or None for a
    record that saves none."""

    count_text = props.get("COLUMNCOUNT")
    if count_text is None:
        return None
    columns = []
    for index in range(_integer(count_text)):
        column = _saved_column(props.get(f"COLUMN#{index}", ""))
        if column is not None:
            columns.append(column)
    return tuple(columns)


def _saved_column(text: str) -> _Column | None:
    """A column of a known type, its unsaved settings at their defaults."""

    fields: dict[str, str] = {}
    for part in text.split("[]"):
        if "{}" in part:
            key, value = part.split("{}", 1)
            fields[key.strip().upper()] = value
    kind = _COLUMN_TYPES.get(fields.get("COLUMNTYPE", "").strip().lower())
    if kind is None:
        return None
    default = _default_column(kind, fields.get("NAME"))
    caption = fields.get("CAPTION")
    return replace(
        default,
        caption=default.caption if caption is None else caption,
        custom_caption=caption is not None and caption != default.name,
        visible=_flag(fields.get("VISIBLE"), default.visible),
        autosize=_flag(fields.get("AUTOSIZE"), default.autosize),
        width=_length(fields.get("WIDTH"), default.width),
        cell_alignment=_alignment(fields.get("CELLALIGNMENT"), default.cell_alignment),
        header_alignment=_alignment(
            fields.get("HEADERALIGNMENT"), default.header_alignment
        ),
        substack_index=_integer(fields.get("SUBSTACKINDEX"), default.substack_index),
    )


def _default_column(kind: int, name: str | None = None) -> _Column:
    """A column's defaults: the caption is the name, the Gerber column is
    hidden, the rest autosize and align left."""

    if name is None:
        name = _DEFAULT_NAMES[kind] if kind < len(_DEFAULT_NAMES) else "Custom"
    return _Column(
        kind=kind,
        name=name,
        caption=name,
        visible=kind != _GERBER,
        autosize=True,
        width=0,
        cell_alignment=_LEFT,
        header_alignment=_LEFT,
    )


def _length(value: str | None, default: int = 0) -> int:
    if value is None:
        return default
    text = value.strip().lower()
    try:
        if text.endswith("mil"):
            return round_half_away(float(text[:-3]) * _UNITS_PER_MIL)
        if text.endswith("mm"):
            return round_half_away(float(text[:-2]) * _UNITS_PER_MM)
        return round_half_away(float(text))
    except ValueError:
        return default


def _number(value: str | None) -> float:
    try:
        return float((value or "0").strip())
    except ValueError:
        return 0.0


def _integer(value: str | None, default: int = 0) -> int:
    try:
        return int((value or "").strip())
    except ValueError:
        return default


def _flag(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    text = value.strip().upper()
    if text in {"TRUE", "T", "1"}:
        return True
    if text in {"FALSE", "F", "0"}:
        return False
    return default


def _alignment(value: str | None, default: int) -> int:
    if value is None:
        return default
    text = value.strip().lower()
    if text.isdigit():
        return int(text)
    return _ALIGNMENTS.get(text, default)


# --------------------------------------------------------------------------
# Cell texts (the table's rows, from the Layer Stack Manager's rows).


def _format_thickness(units: int, imperial: bool) -> str:
    """ "%.2fmil" or "%.3fmm", nothing for no thickness. Altium's format
    rounds the decimal value half away from zero."""

    if units <= 0:
        return ""
    if imperial:
        value = Decimal(repr(units / _UNITS_PER_MIL))
        return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}mil"
    value = Decimal(repr(units * 0.0254 / _UNITS_PER_MIL))
    return f"{value.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)}mm"


def _format_constant(value: float | None) -> str:
    """The dielectric constant's text: the number's 15-significant-digit
    general format."""

    if value is None:
        return ""
    text = f"{value:.15g}"
    return "0" if text == "-0" else text


_FACE_EXTENSIONS = {
    PcbLayerKind.OVERLAY: ("GTO", "GBO"),
    PcbLayerKind.SOLDER_MASK: ("GTS", "GBS"),
    PcbLayerKind.COVERLAY: ("GTS", "GBS"),
    PcbLayerKind.COPPER: ("GTL", "GBL"),
}


def _gerber_name(
    context: PcbLayerContext, layer_id: int, counts: dict[str, int]
) -> str:
    """A row's Gerber extension: a face's own, else mid layers ``G<n>`` and
    planes ``GP<n>`` numbered down the stack in ``counts``."""

    layer = context.layer(layer_id)
    faces = _FACE_EXTENSIONS.get(layer.kind)
    if faces is not None and layer.side == PcbLayerFace.TOP:
        return faces[0]
    if faces is not None and layer.side == PcbLayerFace.BOTTOM:
        return faces[1]
    prefix = {PcbLayerKind.COPPER: "G", PcbLayerKind.PLANE: "GP"}.get(layer.kind)
    if prefix is None:
        return ""
    counts[prefix] += 1
    return f"{prefix}{counts[prefix]}"


def _row_thickness(row: PcbContextPhysicalRow) -> int:
    return nm_to_internal_units(row.thickness_nm) if row.thickness_nm else 0


@dataclass(frozen=True)
class _Row:
    cells: tuple[str, ...]
    # One per column: whether a substack column hatches this row, and how.
    hatches: tuple[int, ...]


class _Table:
    """Altium's rebuild of one table and the SmartUnion placement after it
    (the Unions record notes, "How Altium draws a layer stack table")."""

    def __init__(
        self,
        settings: _Settings,
        context: PcbLayerContext,
        measure: TextMeasure,
        board_bounds: _Rect | None = None,
    ) -> None:
        self.settings = settings
        self.context = context
        self.measure = measure
        self.board_bounds = board_bounds
        self.notes: list[tuple[str, str]] = []
        template = settings.text
        self.height = template.height
        self.half = self.height // 2
        # A row is the text height with half of it above
        # and below.
        self.row_height = 2 * self.half + self.height
        self.substacks = context.substacks
        self.all_columns = self._columns()
        self.columns = tuple(column for column in self.all_columns if column.visible)
        self.rows = self._rows()
        self.widths = tuple(
            self._width(index, column) for index, column in enumerate(self.columns)
        )
        self.tracks: list[tuple[int, int, int, int, int]] = []
        self.texts: list[tuple[str, int, int]] = []
        # The table is flipped top to bottom (MIRROR).
        self.flipped = False

    # Columns ----------------------------------------------------------------

    def _columns(self) -> tuple[_Column, ...]:
        """The saved columns, or the defaults, with one substack column per
        substack: a saved substack column stays while a substack
        has its name (the substack's id), and a substack without one gets a
        new column at the end."""

        saved = self.settings.columns
        if saved is None:
            saved = tuple(_default_column(kind) for kind in range(_SUBSTACK))
        by_ref = {
            substack.source_ref: index for index, substack in enumerate(self.substacks)
        }
        result: list[_Column] = []
        placed: set[int] = set()
        for column in saved:
            if column.kind != _SUBSTACK:
                result.append(column)
                continue
            index = by_ref.get(column.name)
            if index is None or index in placed:
                continue
            placed.add(index)
            result.append(self._substack_column(column, index))
        for index, substack in enumerate(self.substacks):
            if index not in placed:
                default = _default_column(_SUBSTACK, substack.source_ref)
                result.append(self._substack_column(default, index))
        return tuple(result)

    def _substack_column(self, column: _Column, index: int) -> _Column:
        """A substack column's index and caption, the substack's name unless
        the saved caption was changed."""

        name = self.substacks[index].name
        caption = column.caption if column.custom_caption else name
        return replace(column, caption=caption, substack_index=index)

    # Rows -------------------------------------------------------------------

    def _rows(self) -> tuple[_Row, ...]:
        rows = [
            row for row in self.context.physical_rows if row.family not in _LEFT_OUT
        ]
        numbers = self._numbers(rows)
        gerber = self._gerber_names(rows)
        return tuple(
            self._row(row, numbers.get(row.id, ""), gerber.get(row.id, ""))
            for row in rows
        )

    @staticmethod
    def _numbers(rows: Sequence[PcbContextPhysicalRow]) -> dict[int, str]:
        """The electrical layers numbered from 1 down the stack."""

        electrical = [row.id for row in rows if row.family in _ELECTRICAL]
        return {row_id: str(number) for number, row_id in enumerate(electrical, 1)}

    def _row(self, row: PcbContextPhysicalRow, number: str, gerber: str) -> _Row:
        cells = []
        hatches = []
        for column in self.columns:
            hatch = self._hatch(column, row)
            hatches.append(hatch)
            cells.append(
                _IN_STACK if hatch else self._cell(column, row, number, gerber)
            )
        return _Row(tuple(cells), tuple(hatches))

    def _cell(
        self, column: _Column, row: PcbContextPhysicalRow, number: str, gerber: str
    ) -> str:
        if column.kind == _NUMBER:
            return number
        if column.kind == _NAME:
            return row.name
        if column.kind == _MATERIAL:
            return row.material or ""
        if column.kind == _THICKNESS:
            return _format_thickness(_row_thickness(row), self.settings.imperial)
        if column.kind == _CONSTANT:
            return _format_constant(row.dielectric_constant)
        if column.kind == _GERBER:
            return gerber
        return ""

    def _hatch(self, column: _Column, row: PcbContextPhysicalRow) -> int:
        """A substack column hatches the rows of its substack, every row when
        the board has one stack ("InStack")."""

        if column.kind != _SUBSTACK or column.substack_index < 0:
            return 0
        if len(self.substacks) > 1 and column.substack_index not in row.substacks:
            return 0
        return _HATCH_STYLES[abs(column.substack_index) % len(_HATCH_STYLES)]

    def _gerber_names(self, rows: Sequence[PcbContextPhysicalRow]) -> dict[int, str]:
        """The Gerber column: each row's Gerber extension, mid
        signal layers and planes numbered down the stack."""

        names: dict[int, str] = {}
        counts = {"G": 0, "GP": 0}
        for row in rows:
            if row.layer is not None:
                names[row.id] = _gerber_name(self.context, row.layer, counts)
        return names

    # Text ---------------------------------------------------------------------

    def _text(self, string: str, x: int, y: int) -> AltiumPcbText:
        template = self.settings.text
        record = build_authored_text(
            text=string,
            position_mils=(x / _UNITS_PER_MIL, y / _UNITS_PER_MIL),
            height_mils=template.height / _UNITS_PER_MIL,
            layer=self.settings.layer,
            rotation_degrees=template.rotation,
            stroke_width_mils=template.stroke_width / _UNITS_PER_MIL,
            font_kind="truetype" if template.truetype else "stroke",
            stroke_font_type=_STROKE_FONTS.get(template.stroke_font, "default"),
            font_name=template.font_name,
            bold=template.bold,
            italic=template.italic,
        )
        # The table's whole units, as Altium sets the text's: the builder's
        # mil conversion truncates, so a unit can read back one less.
        record.x, record.y = x, y
        record.height = template.height
        record.stroke_width = record.width = template.stroke_width
        return record

    def _box(self, string: str) -> TextBox | None:
        """The text's rectangle at the origin, None when empty."""

        if not string:
            return None
        box = self.measure(self._text(string, 0, 0))
        if box[2] <= box[0] or box[3] <= box[1]:
            return None
        return box

    def _width(self, index: int, column: _Column) -> int:
        """Autosize: the union of the caption's and the cells'
        rectangles plus the text height on each side."""

        if not column.autosize:
            return column.width
        boxes = [self._box(column.caption)]
        boxes.extend(self._box(row.cells[index]) for row in self.rows)
        present = [box for box in boxes if box is not None]
        if not present:
            return 2 * self.height
        left = min(box[0] for box in present)
        right = max(box[2] for box in present)
        return right - left + 2 * self.height

    def _place_text(self, string: str, rect: _Rect, alignment: int) -> None:
        """The text at the rectangle's bottom left, then moved by its own
        rectangle to the alignment."""

        x, y = rect[0], rect[1]
        box = self._box(string)
        if box is not None:
            left, bottom = x + box[0], y + box[1]
            right, top = x + box[2], y + box[3]
            centre = trunc_div(rect[2] + rect[0] - left - right, 2)
            dx, dy = {
                _CENTRE: (centre, 0),
                _LEFT: (rect[0] - left, 0),
                _RIGHT: (rect[2] - right, 0),
                _TOP: (centre, rect[3] - top),
                _BOTTOM: (centre, rect[1] - bottom),
            }.get(alignment, (0, 0))
            x, y = x + dx, y + dy
        self.texts.append((string, x, y))

    # Layout -------------------------------------------------------------------

    def _track(
        self, x1: int, y1: int, x2: int, y2: int, width: int | None = None
    ) -> None:
        self.tracks.append(
            (x1, y1, x2, y2, self.settings.line_width if width is None else width)
        )

    def _hatch_lines(self, rect: _Rect, style: int) -> None:
        """A hatch: 1 mil lines a text height apart across the cell."""

        step = self.height
        if step <= 0:
            return
        x1, y1, x2, y2 = rect
        if style & 1:
            y = y1 + step
            while y < y2:
                self._track(x1, y, x2, y, _HATCH_WIDTH)
                y += step
        if style & 2:
            x = x1 + step
            while x < x2:
                self._track(x, y1, x, y2, _HATCH_WIDTH)
                x += step
        if style & 4:
            self._rising(rect, step)
        if style & 8:
            self._falling(rect, step)

    def _rising(self, rect: _Rect, step: int) -> None:
        """Lines y = x + c, from the cell's right edge leftwards."""

        x1, y1, x2, y2 = rect
        offset = step + y1 - x2
        while offset < y2 - x1:
            if y1 - offset <= x1:
                start = (x1, x1 + offset)
                end = (y2 - offset, y2) if y2 - offset <= x2 else (x2, x2 + offset)
            else:
                start = (y1 - offset, y1)
                end = (x2, offset + x2) if offset + x2 <= y2 else (y2 - offset, y2)
            self._track(*start, *end, _HATCH_WIDTH)
            offset += step

    def _falling(self, rect: _Rect, step: int) -> None:
        """Lines x + y = c, from the cell's bottom left rightwards."""

        x1, y1, x2, y2 = rect
        total = step + x1 + y1
        while total < x2 + y2:
            if total - y1 >= x2:
                start = (x2, total - x2)
                end = (total - y2, y2) if total - y2 >= x1 else (x1, total - x1)
            else:
                start = (total - y1, y1)
                end = (x1, total - x1) if total - x1 <= y2 else (total - y2, y2)
            self._track(*start, *end, _HATCH_WIDTH)
            total += step

    def _layout(self) -> None:
        """The table's layout, with its bottom left at the origin."""

        width = sum(self.widths)
        map_top = self._map(width) if self.settings.draw_map else 0
        total_bottom = map_top + self.half
        rows_bottom = total_bottom + (
            self.row_height if self.settings.show_total else 0
        )
        header_bottom = rows_bottom + self.row_height * len(self.rows)
        header_top = header_bottom + self.row_height
        self._track(0, header_bottom, width, header_bottom)
        self._track(0, header_top, width, header_top)
        x = 0
        for index, column in enumerate(self.columns):
            column_width = self.widths[index]
            text_left, text_right = sorted(
                (x + self.height, x + column_width - self.height)
            )
            header_rect = (
                text_left,
                header_bottom + self.half,
                text_right,
                header_top - self.half,
            )
            self._place_text(column.caption, header_rect, column.header_alignment)
            self._track(x, rows_bottom, x, header_top)
            y = rows_bottom
            for row in reversed(self.rows):
                cell = (x, y, x + column_width, y + self.row_height)
                hatch = row.hatches[index]
                if hatch:
                    self._hatch_lines(cell, hatch)
                elif row.cells[index]:
                    rect = (
                        text_left,
                        y + self.half,
                        text_right,
                        y + self.row_height - self.half,
                    )
                    self._place_text(row.cells[index], rect, column.cell_alignment)
                self._track(x, y, x + column_width, y)
                y += self.row_height
            x += column_width
        if self.settings.show_total:
            self._total(width, total_bottom)
        self._track(x, rows_bottom, x, header_top)

    # Board map ----------------------------------------------------------------

    def _map(self, width: int) -> int:
        """
        The board's regions under the table, scaled to its width, each drawn
        with the line width and hatched as its substack's column; the map's
        height. No map without a board region.
        """

        bounds = self.board_bounds
        if not self.context.board_regions or bounds is None or bounds[2] <= bounds[0]:
            return 0
        scale = width / (bounds[2] - bounds[0])
        if self.settings.map_scale >= 10:
            scale = self.settings.map_scale * 0.01 * scale
        for region in self.context.board_regions:
            if region.substack is not None and len(region.outline_mils) > 2:
                self._map_region(region, bounds, scale)
        return int((bounds[3] - bounds[1]) * scale)

    def _map_region(
        self, region: PcbContextBoardRegion, bounds: _Rect, scale: float
    ) -> None:
        """One region's contour and hatch."""

        rings = [
            self._map_ring(ring, bounds, scale)
            for ring in (region.outline_mils, *region.holes_mils)
            if len(ring) > 2
        ]
        outer = rings[0]
        for start, end in zip(outer, (*outer[1:], outer[0])):
            self._track(*start, *end)
        hatch = self._region_hatch(region.substack)
        if hatch:
            self._map_hatch(rings, hatch)

    @staticmethod
    def _map_ring(
        ring: Sequence[tuple[float, float]], bounds: _Rect, scale: float
    ) -> list[tuple[int, int]]:
        """A region contour moved by the board rectangle's corner and scaled,
        each coordinate truncated."""

        return [
            (
                int((round_half_away(x * _UNITS_PER_MIL) - bounds[0]) * scale),
                int((round_half_away(y * _UNITS_PER_MIL) - bounds[1]) * scale),
            )
            for x, y in ring
        ]

    def _region_hatch(self, substack: int | None) -> int:
        """The hatch of the column named by the region's substack's id, among
        every column."""

        if substack is None:
            return 0
        source_ref = self.substacks[substack].source_ref
        for column in self.all_columns:
            if column.kind == _SUBSTACK and column.name == source_ref:
                index = column.substack_index
                return (
                    _HATCH_STYLES[abs(index) % len(_HATCH_STYLES)] if index >= 0 else 0
                )
        return 0

    def _map_hatch(self, rings: list[list[tuple[int, int]]], style: int) -> None:
        """The hatch of the contour's rectangle, each line cut to the region's
        inside."""

        xs = [x for x, _ in rings[0]]
        ys = [y for _, y in rings[0]]
        start = len(self.tracks)
        self._hatch_lines((min(xs), min(ys), max(xs), max(ys)), style)
        lines = self.tracks[start:]
        del self.tracks[start:]
        for x1, y1, x2, y2, width in lines:
            for piece in _clip_to_rings((x1, y1), (x2, y2), rings):
                self._track(*piece, width)

    def _total(self, width: int, bottom: int) -> None:
        """The total board thickness under the rows, its value in
        the last Thickness column when it fits there."""

        caption, value = self._total_texts()
        rect = (
            self.height,
            bottom + self.half,
            width - self.height,
            bottom + self.row_height - self.half,
        )
        self._place_text(caption, rect, _LEFT)
        box = self._box(caption)
        caption_right = rect[0] + (box[2] - box[0] if box else 0)
        target, alignment = (0, width), _LEFT
        x = 0
        for index, column in enumerate(self.columns):
            if column.kind == _THICKNESS:
                target = tuple(
                    sorted((x + self.height, x + self.widths[index] - self.height))
                )
                alignment = column.cell_alignment
            x += self.widths[index]
        left = max(caption_right + self.height, target[0])
        if left <= target[1]:
            value_rect = (left, rect[1], target[1], rect[3])
        else:
            value_rect, alignment = (left, rect[1], rect[2], rect[3]), _LEFT
        self._place_text(value, value_rect, alignment)

    def _total_texts(self) -> tuple[str, str]:
        """ "Total board thickness:" and, on a board of several
        stacks, the first stack's name; the value is that stack's enabled
        rows' thickness."""

        caption = "Total board thickness:"
        first = self.substacks[0] if self.substacks else None
        if len(self.substacks) > 1 and first is not None:
            caption = f"Total board thickness ({first.name}):"
        total = sum(
            _row_thickness(row)
            for row in self.context.physical_rows
            if row.family not in _LEFT_OUT
            and (first is None or first.id in row.substacks)
        )
        return caption, _format_thickness(total, self.settings.imperial)

    # Placement ----------------------------------------------------------------

    def _bounds(self) -> _Rect:
        """The union of the primitives' rectangles."""

        xs: list[int] = []
        ys: list[int] = []
        for x1, y1, x2, y2, width in self.tracks:
            half = width // 2
            xs.extend((min(x1, x2) - half, max(x1, x2) + half))
            ys.extend((min(y1, y2) - half, max(y1, y2) + half))
        for string, x, y in self.texts:
            box = self._box(string)
            if box is not None:
                xs.extend((x + box[0], x + box[2]))
                if self.flipped:
                    ys.extend((y - box[3], y - box[1]))
                else:
                    ys.extend((y + box[1], y + box[3]))
        if not xs:
            return 0, 0, 0, 0
        return min(xs), min(ys), max(xs), max(ys)

    def _flip(self) -> None:
        """MIRROR, applied to every primitive before the move: the table
        turned top to bottom, each text mirrored and turned 180 degrees."""

        self.tracks = [
            (x1, -y1, x2, -y2, width) for x1, y1, x2, y2, width in self.tracks
        ]
        self.texts = [(string, x, -y) for string, x, y in self.texts]
        self.flipped = True

    def build(self) -> LayerStackTableGraphics:
        self._layout()
        if self.settings.mirrored:
            self._flip()
        left, bottom, right, top = self._bounds()
        settings = self.settings
        # The table's rectangle moves to (X1, Y1), its top left
        # there when it is top aligned, its bottom left otherwise.
        dx = settings.x1 - left
        dy = settings.y1 - (top if settings.top_aligned else bottom)
        size_x, size_y = abs(right - left), abs(top - bottom)
        centre_x = settings.x1 + size_x // 2
        centre_y = (
            settings.y1 - size_y // 2
            if settings.top_aligned
            else settings.y1 + size_y // 2
        )
        graphics = LayerStackTableGraphics(notes=self.notes)
        turn = _Turn(settings.rotation, centre_x, centre_y)
        for x1, y1, x2, y2, width in self.tracks:
            start = turn.point(x1 + dx, y1 + dy)
            end = turn.point(x2 + dx, y2 + dy)
            graphics.tracks.append(
                build_authored_track(
                    start_mils=(start[0] / _UNITS_PER_MIL, start[1] / _UNITS_PER_MIL),
                    end_mils=(end[0] / _UNITS_PER_MIL, end[1] / _UNITS_PER_MIL),
                    width_mils=width / _UNITS_PER_MIL,
                    layer=settings.layer,
                )
            )
        for string, x, y in self.texts:
            text = self._text(string, *turn.point(x + dx, y + dy))
            turn_text = settings.rotation + (180.0 if self.flipped else 0.0)
            text.rotation = (text.rotation + turn_text) % 360.0
            text.is_mirrored = self.flipped
            graphics.texts.append(text)
        return graphics


def _clip_to_rings(
    start: tuple[int, int],
    end: tuple[int, int],
    rings: Sequence[Sequence[tuple[int, int]]],
) -> list[tuple[int, int, int, int]]:
    """
    The parts of the line from ``start`` to ``end`` inside the contours
    (even-odd), as Altium keeps them: a level or upright part truncates
    its end points; another truncates its x and takes y on the line.
    """

    dx, dy = end[0] - start[0], end[1] - start[1]
    result = []
    for low, high in _inside_spans(start, end, rings):
        points = [(start[0] + dx * t, start[1] + dy * t) for t in (low, high)]
        if dx == 0 or dy == 0:
            ends = [(int(x), int(y)) for x, y in points]
        else:
            slope = dy / dx
            ends = [(int(x), int(slope * (x - start[0]) + start[1])) for x, _ in points]
        result.append((*ends[0], *ends[1]))
    return result


def _inside_spans(
    start: tuple[int, int],
    end: tuple[int, int],
    rings: Sequence[Sequence[tuple[int, int]]],
) -> list[tuple[float, float]]:
    """The fractions of the line from ``start`` to ``end`` that lie inside
    the contours, joined where they meet."""

    params = {0.0, 1.0}
    for ring in rings:
        for a, b in zip(ring, (*ring[1:], ring[0])):
            hit = _crossing(start, end, a, b)
            if hit is not None:
                params.add(hit)
    ordered = sorted(params)
    dx, dy = end[0] - start[0], end[1] - start[1]
    spans: list[tuple[float, float]] = []
    for low, high in zip(ordered, ordered[1:]):
        middle = (low + high) / 2
        if high - low <= 1e-12 or not _inside(
            (start[0] + dx * middle, start[1] + dy * middle), rings
        ):
            continue
        if spans and abs(spans[-1][1] - low) <= 1e-12:
            spans[-1] = (spans[-1][0], high)
        else:
            spans.append((low, high))
    return spans


def _crossing(
    p: tuple[int, int], q: tuple[int, int], a: tuple[int, int], b: tuple[int, int]
) -> float | None:
    """Where the segment p-q meets the edge a-b, as a fraction of p-q."""

    rx, ry = q[0] - p[0], q[1] - p[1]
    sx, sy = b[0] - a[0], b[1] - a[1]
    denominator = rx * sy - ry * sx
    if denominator == 0:
        return None
    t = ((a[0] - p[0]) * sy - (a[1] - p[1]) * sx) / denominator
    u = ((a[0] - p[0]) * ry - (a[1] - p[1]) * rx) / denominator
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return t
    return None


def _inside(
    point: tuple[float, float], rings: Sequence[Sequence[tuple[int, int]]]
) -> bool:
    x, y = point
    inside = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, (*ring[1:], ring[0])):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


@dataclass(frozen=True)
class _Turn:
    """The table's rotation about its centre."""

    degrees: float
    centre_x: int
    centre_y: int

    def point(self, x: int, y: int) -> tuple[int, int]:
        if self.degrees % 360.0 == 0.0:
            return x, y
        angle = math.radians(self.degrees)
        cos, sin = math.cos(angle), math.sin(angle)
        rx, ry = x - self.centre_x, y - self.centre_y
        return (
            self.centre_x + round_half_away(rx * cos - ry * sin),
            self.centre_y + round_half_away(rx * sin + ry * cos),
        )


def is_layer_stack_table(record: PcbSmartUnionRecord) -> bool:
    return record.union_type == LAYER_STACK_TABLE_UNION_TYPE


__all__ = [
    "LAYER_STACK_TABLE_UNION_TYPE",
    "LayerStackTableError",
    "LayerStackTableGraphics",
    "is_layer_stack_table",
    "layer_stack_table_graphics",
]
