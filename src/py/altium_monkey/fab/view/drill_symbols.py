"""Altium's drill drawing symbols: which symbol each hole takes, and its
strokes, for the Fab view's drill drawing films (``drill_films``).

The rules are those of the installed Altium build, ADDevelop 26.10.1.6:
its drill manager's symbol choice and hole-class keys, with captures that
vary the saved table and the Gerber setup (the research note on drill
drawing symbols in ADDevelop 26.10.1.6).

Each hole's symbol is its hole class's value in the board's saved table.
The drill manager sorts the holes into classes in the order they first
appear (pads, then vias): a hole joins the first class it matches, else
it opens a class described by it. A class's key is the fields of the hole
that opened it, ``[size][length][shape][plated]``, then ``[+tol -tol]`` and
its IPC-4761 via type as Altium describes it, with the side of each feature
(``Type 2a Tenting Top, Covering Bottom``). A key holds one field per
classifier criterion, in field order (as Altium writes them): 0 size,
1 length, 2 shape, 3 plated, 4 the drill pair (its Board6 ``LAYERPAIR``
record index), 9 the tolerances, then 12 the via type and 13 ``Backdrill``
where the hole has one. Board6 saves the criteria as
``CLASSIFIERUSEFIELD#n``; a board that saves none uses 0, 1, 2, 3, 9 and 12.
Under field 4 the classes split by drill pair (a board that saves 0, 1, 2,
3, 4, 9, 12 and 13 keys ``[170000][0][0][0][8][0 0][Backdrill]`` for the
17 mil back drills of its eighth saved pair, drawn with place 8, and each
back-drill pair's drawing shows its own symbol). A key read by other
criteria matches no class: a trial without the saved criteria took the
lowest free places beside its pair keys, and a key of a criterion not read
here (fields 5 to 8) names none. Board6 saves the table,
``HASHKEY#n`` to ``HASHVALUE#n`` (the symbol's place); the drill manager
storage's ``HOLEMARK`` copies are not read. A hole joins a class on its
type alone, so vias of one size and type whose features lie on other sides
take the symbol of the first of them (26.10.1.6; Altium 26.6.0 gave them
their own). A class the table does not list takes the lowest place no other
class holds; a key saved without the tolerances, as older builds saved them,
lists none. Sizes match the table within 100 internal units: the table can
store a size a few units from the pad's.

Counterholes are generated vias of their pads, classified after the holes by their
diameter and plating with the label ``CounterHole``
(``[420000][0][0][1][2147483647 2147483647][CounterHole]``), one class per diameter
whichever side they are drilled from.

The first fifteen places are graphic symbols (Altium draws symbols 0 to
14): a square, a circle, a
triangle with its point down, a six-pointed star, a bow tie, a cross, an
eight-pointed star and a diamond, then the first seven of them each with a
smaller copy inside. From the sixteenth place on Altium writes letters: A
for the sixteenth, B, and so on to Z, then AA, AB and on, as Default stroke
font text whose cell's bottom left corner is on the hole centre.

The Gerber setup's ``DrillDrawingSymbolSize`` (50 mil unless the OutJob
saves another) sizes everything; Board6's ``DRILLSYMBOLSIZE`` sizes only
the editor's symbols. Captured at 20, 30, 37, 38, 39.37, 40, 45, 50 and 100
mil: the letters are that size high, and the drawing's lines a tenth of it
wide. The
graphic symbols are four whole mils of a fifth of it wide, rounded down
(40 mil at 50 mil); an inner copy is four times three fifths of those
whole mils, rounded (24 mil). A circle's pen is a sixth of its size.

Primitives placed on the drill drawing layer itself are in every drill pair's drawing
film (``drill_films``); a `.Legend` text there is Altium's drill table
(``drill_legend``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import cast
from dataclasses import dataclass, replace

from altium_monkey.altium_pcb_enums import (
    PcbIpc4761ViaType,
    PcbViaStructureFeatureSide,
    PcbViaStructureFeatureType,
)
from altium_monkey.altium_stroke_font_data import (
    NATIVE_STROKE_ADVANCES,
    STROKE_FONT_DEFAULT,
)
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedCapsule,
    PlacedDisk,
    PlacedPoint,
    PlacedRect,
    PlacedStroke,
    shape_from_geometry,
)
from altium_monkey.fab.view.counterholes import DrawnCounterhole
from altium_monkey.fab.view.pcb_fab_view import DrawnHole

# Nanometres per Altium internal unit (1e-4 mil), and per mil.
_NM_PER_UNIT = 2.54
_NM_PER_MIL = 25_400
# The Gerber setup's DrillDrawingSymbolSize when the OutJob saves none: 50 mil.
DEFAULT_SYMBOL_SIZE_NM = 1_270_000
_DEFAULT_STROKE_FONT = 1
_UNSET_TOLERANCE = 2_147_483_647
_SIZE_SLACK_UNITS = 100
# The label a counterhole class saves in place of an IPC-4761 type.
_COUNTERHOLE_LABEL = "CounterHole"

# Each symbol's path in eighths of its size about the hole centre, +Y up,
# as Altium draws it; None is the circle.
_PATHS: tuple[tuple[tuple[int, int], ...] | None, ...] = (
    ((-4, -4), (-4, 4), (4, 4), (4, -4), (-4, -4)),
    None,
    ((0, -4), (-4, 4), (4, 4), (0, -4)),
    (
        (0, -4), (2, -2), (4, -2), (2, 0), (4, 2), (2, 2), (0, 4),
        (-2, 2), (-4, 2), (-2, 0), (-4, -2), (-2, -2), (0, -4),
    ),
    ((-4, -4), (-2, 0), (-4, 4), (0, 2), (4, 4), (2, 0), (4, -4), (0, -2), (-4, -4)),
    (
        (-2, -2), (-2, -4), (2, -4), (2, -2), (4, -2), (4, 2), (2, 2), (2, 4),
        (-2, 4), (-2, 2), (-4, 2), (-4, -2), (-2, -2),
    ),
    (
        (-4, -4), (-2, -4), (0, -2), (2, -4), (4, -4), (4, -2), (2, 0), (4, 2),
        (4, 4), (2, 4), (0, 2), (-2, 4), (-4, 4), (-4, 2), (-2, 0), (-4, -2),
        (-4, -4),
    ),
    ((-4, 0), (0, 4), (4, 0), (0, -4), (-4, 0)),
)  # fmt: skip
# The plain symbols, then the first seven again with an inner copy.
GRAPHIC_SYMBOLS = 2 * len(_PATHS) - 1

# The classifier criteria (``CLASSIFIERUSEFIELD#n``): the fields read
# here, the default, and the trailing labels a hole adds when it has one.
_CRITERIA_LAYER_PAIR = 4
# The label a microvia's hole class key ends in.
_MICROVIA_LABEL = "MicroViaDrill"
# The labels whose holes take only a class of their own label.
_OWN_CLASS_LABELS = frozenset({_COUNTERHOLE_LABEL, _MICROVIA_LABEL})
_CRITERIA_TOLERANCES = 9
_CRITERIA_READ = frozenset({0, 1, 2, 3, _CRITERIA_LAYER_PAIR, _CRITERIA_TOLERANCES})
_CRITERIA_LABELS = frozenset({12, 13})
_CRITERIA_DEFAULT = (0, 1, 2, 3, 9, 12)

_HoleShape = tuple[int, int, int, int]


@dataclass(frozen=True)
class _SavedShape:
    shape: _HoleShape
    tolerances: tuple[int, int] | None
    via_type: str | None
    place: int
    # The drill pair's Board6 LAYERPAIR record index, where the key holds it.
    layer_pair: int | None = None


@dataclass(frozen=True)
class DrillSymbols:
    """Each hole's place in Altium's symbol sequence and its hole shape."""

    places: Mapping[str, int]
    shapes: Mapping[str, str]


def drill_symbols(
    record: Mapping[str, object],
    holes: Sequence[DrawnHole],
    counterholes: Sequence[DrawnCounterhole] = (),
) -> DrillSymbols:
    """Every hole's and counterhole's symbol place from Board6 ``record`` and
    the board's holes and counterholes in the Fab view's order."""

    upper = {str(key).upper(): value for key, value in record.items()}
    criteria = _criteria(upper)
    # Every saved key keeps its place; the keys read by the criteria name
    # classes. Classes split by drill pair under field 4.
    saved, taken = _saved_shapes(upper, criteria)
    pairs = _saved_layer_pairs(upper) if _CRITERIA_LAYER_PAIR in criteria else {}
    places: dict[str, int] = {}
    shapes: dict[str, str] = {}
    classes: dict[tuple[object, ...], int] = {}
    for hole in holes:
        shape = hole_shape(hole)
        if shape is None:
            continue
        pair = pairs.get(frozenset(ref.token for ref in hole.span))
        # The first hole of a class decides its key, IPC-4761 feature sides
        # included; later holes join it on their type alone. A microvia's
        # key ends in its drill's label (Altium-saved boards with microvia
        # pairs save ``[59060][0][0][1][2147483647 2147483647][MicroViaDrill]``),
        # so it takes no regular hole's class.
        found = (
            shape,
            _tolerances(hole.source_object),
            _via_type(hole.source_object),
            pair,
            hole.pair,
        )
        place = classes.get(found)
        if place is None:
            place = _place_for(
                saved,
                shape,
                _tolerances(hole.source_object),
                _via_type_label(hole.source_object)
                or (_MICROVIA_LABEL if hole.pair == "microvia" else None),
                pair,
            )
        if place is None:
            place = 0
            while place in taken:
                place += 1
            taken.add(place)
        classes.setdefault(found, place)
        places[hole.id] = place
        shapes[hole.id] = _describe(shape)
    for item in counterholes:
        shape = (units(item.diameter_nm), 0, 0, 1 if item.plated else 0)
        found = (shape, (_UNSET_TOLERANCE, _UNSET_TOLERANCE), _COUNTERHOLE_LABEL)
        place = classes.get(found)
        if place is None:
            place = _place_for(saved, shape, None, _COUNTERHOLE_LABEL)
        if place is None:
            place = 0
            while place in taken:
                place += 1
            taken.add(place)
        classes.setdefault(found, place)
        places[item.id] = place
        shapes[item.id] = f"{_describe(shape)} counterhole"
    return DrillSymbols(places, shapes)


def symbol_strokes(
    hole_id: str,
    center: PlacedPoint,
    place: int,
    symbol_size: float,
    pen: float | None = None,
) -> list[PlacedStroke]:
    """The strokes of symbol ``place`` (0-based) over ``center`` for the hole
    ``hole_id``, at the Gerber setup's ``symbol_size`` (nm): a graphic symbol,
    or from the sixteenth place on its letters."""

    width = symbol_size / 10.0 if pen is None else pen
    if place >= GRAPHIC_SYMBOLS:
        return _letter_strokes(hole_id, center, letters(place), symbol_size, width)
    # Whole mils: a fifth of the symbol size rounded down, then three fifths
    # of that rounded for the inner copy.
    fifth = math.floor(symbol_size / _NM_PER_MIL / 5.0 + 1e-9)
    shape = place % len(_PATHS)
    strokes = _figure(hole_id, center, shape, 4.0 * fifth * _NM_PER_MIL, width)
    if place >= len(_PATHS):
        inner = 4.0 * round(0.6 * fifth) * _NM_PER_MIL
        strokes += _figure(hole_id, center, shape, inner, width)
    return strokes


def letters(place: int) -> str:
    """The letters Altium writes for symbol ``place`` (0-based) from the
    sixteenth on: A to Z, then AA, AB and on."""

    index = place - GRAPHIC_SYMBOLS
    text = ""
    while index >= 0:
        index, digit = divmod(index, 26)
        text = chr(ord("A") + digit) + text
        index -= 1
    return text


def _letter_strokes(
    hole_id: str, center: PlacedPoint, text: str, height: float, width: float
) -> list[PlacedStroke]:
    """``text`` in the Default stroke font, ``height`` high, its cell's bottom
    left corner on ``center``, each character advanced by its native cursor
    width."""

    advances = NATIVE_STROKE_ADVANCES[_DEFAULT_STROKE_FONT]
    strokes: list[PlacedStroke] = []
    cursor = 0.0
    for char in text:
        code = ord(char)
        for line in STROKE_FONT_DEFAULT.get(code, []):
            points = [
                (
                    center[0] + (cursor + x) * height,
                    center[1] + y * height,
                )
                for x, y in line
            ]
            # A glyph's zero-length segment (the stroke font's B has one) is
            # no mark: Altium's drill drawing draws no dot there.
            strokes += [
                _stroke(hole_id, a, b, None, width)
                for a, b in zip(points, points[1:])
                if math.dist(a, b) > COINCIDENT_NM
            ]
        cursor += advances[code]
    return strokes


def _figure(
    hole_id: str, center: PlacedPoint, shape: int, size: float, width: float
) -> list[PlacedStroke]:
    path = _PATHS[shape]
    unit = size / 8.0
    cx, cy = center
    if path is None:
        east = (cx + 4.0 * unit, cy)
        return [_stroke(hole_id, east, east, center, size / 6.0)]
    points = [(cx + x * unit, cy + y * unit) for x, y in path]
    return [_stroke(hole_id, a, b, None, width) for a, b in zip(points, points[1:])]


def graphic_strokes(
    hole_id: str, center: PlacedPoint, place: int, size: float, pen: float
) -> list[PlacedStroke]:
    """Graphic symbol ``place`` (0-based, below the letters) ``size`` wide
    over ``center``, in lines ``pen`` wide, as the PCB editor's live drill
    symbols draw it: from the ninth place on with a
    copy inside, its half size three fifths of the symbol's, truncated; a
    circle in the same lines."""

    shape = place % len(_PATHS)
    strokes = _figure(hole_id, center, shape, size, pen)
    if place >= len(_PATHS):
        inner = 2 * int(units(size / 2.0) * 0.6) * _NM_PER_UNIT
        strokes += _figure(hole_id, center, shape, inner, pen)
    return [replace(stroke, width=pen) for stroke in strokes]


def live_symbol_strokes(
    hole_id: str, center: PlacedPoint, place: int, size: float, pen: float
) -> list[PlacedStroke]:
    """The PCB editor's live drill symbol ``place`` over ``center``, ``size``
    wide (nm), in lines ``pen`` wide: a graphic
    symbol below the sixteenth place, else ``chr(place + 50)`` in the Default
    stroke font, ``size`` high, centred across by its glyph's extent and up
    and down by a box as tall as that extent standing on its baseline, then
    moved a line width left and down: a "q" hangs its descender below that
    box, a "c" and a "]" fill it and a "j" counts its dot, which is not
    drawn."""

    if place < GRAPHIC_SYMBOLS:
        return graphic_strokes(hole_id, center, place, size, pen)
    code = chr(place + 50)
    lines = letter_lines(code, size)
    points = [
        point for line in STROKE_FONT_DEFAULT.get(ord(code), []) for point in line
    ]
    if not lines or not points:
        return []
    xs = [x * size for x, _ in points]
    ys = [y * size for _, y in points]
    dx = center[0] - (min(xs) + max(xs)) / 2.0 - pen
    dy = center[1] - (max(ys) - min(ys)) / 2.0 - pen
    return [
        PlacedStroke(
            "",
            None,
            "",
            hole_id,
            None,
            (x1 + dx, y1 + dy),
            (x2 + dx, y2 + dy),
            None,
            False,
            pen,
            "round",
        )  # fmt: skip
        for x1, y1, x2, y2 in lines
    ]


def letter_lines(text: str, height: float) -> list[tuple[float, float, float, float]]:
    """``text``'s Default stroke font centrelines (nm), ``height`` high, its
    cell's bottom left corner at 0, 0."""

    return [
        (stroke.start[0], stroke.start[1], stroke.end[0], stroke.end[1])
        for stroke in _letter_strokes("", (0.0, 0.0), text, height, 0.0)
    ]


def _stroke(
    hole_id: str,
    start: PlacedPoint,
    end: PlacedPoint,
    center: PlacedPoint | None,
    width: float,
) -> PlacedStroke:
    return PlacedStroke(
        "Drill", None, "drill_mark", hole_id, None, start, end, center, False, width,
        "round",
    )  # fmt: skip


def _criteria(record: Mapping[str, object]) -> tuple[int, ...]:
    """The classifier criteria Board6 saves, in field order; the default
    when it saves none."""

    found = set()
    for key, value in record.items():
        if str(key).startswith("CLASSIFIERUSEFIELD#"):
            try:
                found.add(int(str(value).strip()))
            except ValueError:
                continue
    return tuple(sorted(found)) if found else _CRITERIA_DEFAULT


def _saved_shapes(
    record: Mapping[str, object], criteria: Sequence[int]
) -> tuple[list[_SavedShape], set[int]]:
    """The saved keys read by ``criteria``, and the places every saved key
    holds, whether or not it reads."""

    saved = []
    places = set()
    fixed = [field for field in criteria if field not in _CRITERIA_LABELS]
    readable = set(fixed) <= _CRITERIA_READ and {0, 1, 2, 3} <= set(fixed)
    for key, value in record.items():
        if not key.startswith("HASHKEY#"):
            continue
        place = record.get("HASHVALUE#" + key.removeprefix("HASHKEY#"))
        try:
            index = int(str(place))
        except ValueError:
            continue
        if index < 0:
            continue
        places.add(index)
        fields = re.findall(r"\[([^\]]*)\]", str(value).strip())
        if not readable or len(fields) < len(fixed):
            continue
        values = dict(zip(fixed, fields, strict=False))
        labels = fields[len(fixed) :]
        try:
            shape = tuple(int(values[field]) for field in (0, 1, 2, 3))
            pair = (
                int(values[_CRITERIA_LAYER_PAIR])
                if _CRITERIA_LAYER_PAIR in values
                else None
            )
            plus_minus = (
                tuple(int(part) for part in values[_CRITERIA_TOLERANCES].split())
                if _CRITERIA_TOLERANCES in values
                else None
            )
        except ValueError:
            continue
        if plus_minus is not None and len(plus_minus) != 2:
            continue
        saved.append(
            _SavedShape(
                cast(_HoleShape, shape),
                cast("tuple[int, int] | None", plus_minus),
                labels[0] if labels else None,
                index,
                pair,
            )
        )
    return saved, places


def hole_shape(hole: DrawnHole) -> _HoleShape | None:
    """The ``[size][length][shape][plated]`` in internal units that keys the
    hole's class. A rectangular hole or a slot takes its size and length as
    its pad saves them:
    a hole saved 70 by 40 mil is a class of its own beside holes saved 40 by
    70 mil, the same rectangle turned, and a slot saved 47 mil with a 20 mil
    slot length keys ``[470000][200000][2]`` though it is drilled 20 mil
    wide."""

    try:
        shape = shape_from_geometry(hole.geometry, hole.source_to_board)
    except (ValueError, ArithmeticError):
        return None
    plated = 1 if hole.plated else 0
    if isinstance(shape, PlacedDisk):
        return (units(2.0 * shape.radius), 0, 0, plated)
    if isinstance(shape, PlacedCapsule):
        width = 2.0 * shape.radius
        if shape.start == shape.end:
            return (units(width), 0, 0, plated)
        saved = _saved_rect(hole.source_object)
        if saved is not None:
            return (*saved, 2, plated)
        length = math.dist(shape.start, shape.end) + width
        return (units(width), units(length), 2, plated)
    if isinstance(shape, PlacedRect):
        saved = _saved_rect(hole.source_object)
        if saved is not None:
            return (*saved, 1, plated)
        a, b, c, _ = shape.corners
        side = min(math.dist(a, b), math.dist(b, c))
        return (units(side), units(max(math.dist(a, b), math.dist(b, c))), 1, plated)
    return None


def _saved_rect(source: object) -> tuple[int, int] | None:
    """A rectangular hole's or slot's saved hole size and length, in internal
    units, when its pad saves both."""

    size = getattr(source, "hole_size", None)
    length = getattr(source, "slot_size", None)
    if type(size) is not int or type(length) is not int or size <= 0 or length <= 0:
        return None
    return size, length


def _saved_layer_pairs(record: Mapping[str, object]) -> dict[frozenset[str], int]:
    """Each saved drill pair's layer tokens to its ``LAYERPAIR`` record
    index."""

    pairs: dict[frozenset[str], int] = {}
    index = 0
    while (low := record.get(f"LAYERPAIR{index}LOW")) is not None and (
        high := record.get(f"LAYERPAIR{index}HIGH")
    ) is not None:
        pairs.setdefault(frozenset((str(low).strip(), str(high).strip())), index)
        index += 1
    return pairs


def _place_for(
    saved: Iterable[_SavedShape],
    shape: _HoleShape,
    tolerances: tuple[int, int] | None,
    label: str | None,
    layer_pair: int | None = None,
) -> int | None:
    """The saved place of a class: its shape within the size slack and its
    drill pair where the key holds one, then, among several, its tolerances
    and its label (IPC-4761 type or ``CounterHole``)."""

    # The keys are read by the board's criteria (``_saved_shapes``): under
    # the default ones a key saved without tolerances, as older builds saved
    # ``[590551][0][0][1]``, names no class: such keys keep their places and
    # the board's classes take the places after them, in hole order (25.8.1
    # and 26.10.1.6).
    hits = [
        item
        for item in saved
        if (item.layer_pair is None or item.layer_pair == layer_pair)
        and item.shape[2:] == shape[2:]
        and abs(item.shape[0] - shape[0]) <= _SIZE_SLACK_UNITS
        and abs(item.shape[1] - shape[1]) <= _SIZE_SLACK_UNITS
    ]
    # A counterhole takes only a counterhole class and a microvia only a
    # microvia class, and other holes neither (saved tables hold a
    # [MicroViaDrill] key and a plain key of one size apart).
    if label in _OWN_CLASS_LABELS:
        hits = [item for item in hits if item.via_type == label]
    else:
        hits = [item for item in hits if item.via_type not in _OWN_CLASS_LABELS]
    if hits:
        # The nearest saved size: a board that saves [629920] and [630000]
        # apart gives its 629921-unit holes [629920]'s symbol.
        nearest = min(_size_gap(item.shape, shape) for item in hits)
        hits = [item for item in hits if _size_gap(item.shape, shape) == nearest]
    if len(hits) > 1 and tolerances is not None:
        same = [item for item in hits if item.tolerances == tolerances]
        hits = same or hits
    if len(hits) > 1:
        same = [
            item
            for item in hits
            if (item.via_type or None) == label
            or (label and (item.via_type or "").lower().startswith(label.lower()))
        ]
        hits = same or hits
    return hits[0].place if hits else None


def _size_gap(saved: _HoleShape, shape: _HoleShape) -> int:
    return abs(saved[0] - shape[0]) + abs(saved[1] - shape[1])


def _tolerances(source: object) -> tuple[int, int]:
    plus = getattr(source, "_hole_positive_tolerance", _UNSET_TOLERANCE)
    minus = getattr(source, "_hole_negative_tolerance", _UNSET_TOLERANCE)
    return (int(plus), int(minus))


def _via_type(source: object) -> int:
    """The hole's IPC-4761 via type, 0 for none and for pads."""

    try:
        return int(getattr(source, "ipc4761_via_type", 0))
    except (TypeError, ValueError):
        return 0


def _via_type_label(source: object) -> str | None:
    """A via's IPC-4761 type as the saved table describes it: ``Type 5`` and
    the like, then, where the via saves its features, each feature the type
    names with its side, in feature order (``Type 2a Tenting Top, Covering
    Bottom``)."""

    try:
        via_type = PcbIpc4761ViaType(int(getattr(source, "ipc4761_via_type", 0)))
    except (TypeError, ValueError):
        return None
    if via_type is PcbIpc4761ViaType.NONE:
        return None
    _, code, *names = via_type.name.split("_")
    label = f"Type {code.lower()}"
    structure = getattr(source, "via_structure", None)
    if structure is None:
        return label
    sides = []
    kinds = sorted(PcbViaStructureFeatureType[name] for name in names if name != "AND")
    for kind in kinds:
        feature = structure.get_feature(kind)
        if feature is None:
            return label
        side = PcbViaStructureFeatureSide(int(feature.side))
        sides.append(f"{kind.name.capitalize()} {side.name.capitalize()}")
    return f"{label} {', '.join(sides)}"


def units(nm: float) -> int:
    return round(nm / _NM_PER_UNIT)


def _describe(shape: _HoleShape) -> str:
    size, length, kind, plated = shape
    mm = size * _NM_PER_UNIT / 1e6
    form = {
        0: "round",
        1: "square",
        2: f"slot {length * _NM_PER_UNIT / 1e6:.4g} mm long",
    }
    return (
        f"{mm:.4g} mm {form.get(kind, 'hole')} {'plated' if plated else 'non-plated'}"
    )
