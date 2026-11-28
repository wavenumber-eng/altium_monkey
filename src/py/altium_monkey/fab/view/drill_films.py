"""Altium's drill guide and drill drawing films: one of each per drill pair.

Altium numbers the drill pairs that hold holes: the board's layer pairs that
a hole or a counterhole spans, the through pair first, then by the stack
position of each pair's upper layer and then its lower layer, shallowest
first (record order plays no part), then spans no layer pair names, in
stack order (ADDevelop 26.10.1.6). A
board's only, buried, pair is the first; four pairs are GG1 to GG4; top
counterholes from Top Layer to Mid-Layer 1 can be a board's saved second
pair, its bottom ones the third. A pair is a span and a drill
pair type, the type each hole's via saves (``DrawnHole.pair``): one span
can hold a regular and a microvia pair, each with its own films, the
regular first, whether or not the board saves the pair (a span whose saved
pair is a microvia one has a regular pair too for a via saving the regular
type), and a back-drill pair before the regular pair over its span,
whatever order they are saved in (the place of a microvia pair beside a
back-drill pair over one span is not yet observed). A microvia pair's
films are titled as Altium's IPC-2581 titles them, ``Drill Guide ([uVia]
Top Layer - Mid-Layer 1)``.

A pair's guide (``.GG<n>``) holds an axis-aligned cross over every hole and counterhole
of the pair, both arms as long as the hole size its pad or via saves, stroked 5 mil
(a slot saved 47 mil with a 20 mil slot length, drilled 20 mil wide, is crossed 47
mil: ``drill_symbols``); its drawing (``.GD<n>``) Altium's symbol for each hole's class
(``drill_symbols``): the Gerber writer's own, or the PCB editor's live drill symbols
on a board with a Drill Table object (a SmartUnion of ``UNIONTYPE=1``). The Gerber
writer draws no symbol of its own for a hole when the board holds a Drill Table (the
research note on drill drawing symbols in the Gerber writer), and the
drawing shows the editor's symbols, ``size`` wide in lines a tenth of it
(ADDevelop 26.10.1.6). A counterhole is marked as a round hole of its diameter. What is
placed on the drill guide or drill drawing layer is in every pair's guide or drawing,
and so is a free Multi-Layer copper Region.

The films are drawn by the Fab view: the writers lower them as they are.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, cast

from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.fab_view_contracts.generated import FabDrillPairKind
from altium_monkey.fab.geometry.placed import (
    PlacedCapsule,
    PlacedDisk,
    PlacedCounterhole,
    PlacedHole,
    PlacedOutline,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    shape_from_geometry,
)
from altium_monkey.fab.view.counterholes import DrawnCounterhole
from altium_monkey.fab.view.drill_symbols import (
    DEFAULT_SYMBOL_SIZE_NM,
    DrillSymbols,
    drill_symbols,
    live_symbol_strokes,
    symbol_strokes,
)
from altium_monkey.fab.view.output_layers import physical_copper_stack

if TYPE_CHECKING:
    from altium_monkey.altium_resolved_layer_stack import ResolvedLayerStack
    from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
    from altium_monkey.fab.view.pcb_fab_view import (
        PcbFabDiagnostic,
        PcbFabView,
        DrawnHole,
        DrawnItem,
    )

DrillFilmKind = Literal["drill_guide", "drill_drawing"]
# Altium's drill guide and drawing aperture: %ADD..C,0.1270*% in the corpus.
GUIDE_STROKE_NM = 127_000
# The default square side of a drawing assignment without a size.
DEFAULT_SQUARE_SIDE_NM = 1_016_000
# The SmartUnion type of a Drill Table object.
DRILL_TABLE_UNION_TYPE = 1
# The kind of a guide cross's or drawing symbol's stroke.
DRILL_MARK_KIND = "drill_mark"
_TITLES: dict[DrillFilmKind, str] = {
    "drill_guide": "Drill Guide",
    "drill_drawing": "Drill Drawing",
}
_ARTWORK_LAYERS: dict[DrillFilmKind, PcbLayer] = {
    "drill_guide": PcbLayer.DRILL_GUIDE,
    "drill_drawing": PcbLayer.DRILL_DRAWING,
}


class DrillSymbolAssignment(Protocol):
    """A hole's own symbol in a drill drawing, overriding Altium's."""

    @property
    def hole_id(self) -> str: ...
    @property
    def symbol(self) -> str: ...
    @property
    def size_nm(self) -> int | None: ...
    @property
    def stroke_width_nm(self) -> int | None: ...


@dataclass(frozen=True)
class PcbDrillPair:
    """One drill pair Altium numbers (from 1), its end layers in stack order
    and their display names."""

    number: int
    span: tuple[PcbLayerRef, PcbLayerRef]
    names: tuple[str, str]
    kind: FabDrillPairKind = "regular"

    def film_name(self, kind: DrillFilmKind) -> str:
        """The film's name as Altium titles it, such as
        ``Drill Guide (Top Layer - Bottom Layer)``."""

        return _titled(kind, self.names, self.kind)

    def printout_name(self, kind: DrillFilmKind) -> str:
        """What ``.Printout_Name`` draws on the film's Gerber, such as
        ``Drill Guide (Top Layer, Bottom Layer)``: its title, then its end
        layers' names joined by a comma (ADDevelop 26.10.1.6, a through
        pair)."""

        mark = _MICROVIA_MARK if self.kind == "microvia" else ""
        return f"{_TITLES[kind]} ({mark}{self.names[0]}, {self.names[1]})"


# The mark Altium's IPC-2581 puts before a microvia pair's start layer.
_MICROVIA_MARK = "[uVia] "
# Within one span, Altium numbers a back-drill pair first, whatever order the
# pairs are saved in, then the regular pair, then the microvia pair.
_PAIR_ORDER: dict[str, int] = {"backdrill": 0, "regular": 1, "microvia": 2}


def _titled(kind: DrillFilmKind, names: tuple[str, str], pair: str) -> str:
    mark = _MICROVIA_MARK if pair == "microvia" else ""
    return f"{_TITLES[kind]} ({mark}{names[0]} - {names[1]})"


@dataclass(frozen=True)
class PcbDrillFilm:
    """One drill pair's guide or drawing: the marks over its holes and
    counterholes (each with the hole or counterhole item it marks) and their
    diagnostics, then the artwork placed on the drill guide or drill drawing
    layer and its diagnostics. The holes' own diagnostics are the holes'
    draw's (``PcbFabView._holes``)."""

    kind: DrillFilmKind
    span: tuple[PcbLayerRef, PcbLayerRef]
    name: str
    marks: tuple[PlacedStroke, ...]
    mark_origins: tuple[object, ...]
    diagnostics: tuple[PcbFabDiagnostic, ...]
    artwork: tuple[DrawnItem, ...]
    artwork_diagnostics: tuple[PcbFabDiagnostic, ...]


def drill_pairs(view: PcbFabView) -> tuple[PcbDrillPair, ...]:
    """The drill pairs Altium numbers, in its order."""

    board = view._pcbdoc.board
    saved = [
        (pair.low_layer_token, pair.high_layer_token)
        for pair in (board.layer_pairs if board is not None else ())
    ]
    stack = view._resolved_stack()
    order = _copper_order(view, stack)
    refs: dict[str, PcbLayerRef] = {}
    spans: list[tuple[str, str, str]] = []
    for span, pair in (
        *((hole.span, hole.pair) for hole in view._holes().items),
        *((item.span, "regular") for item in view._counterholes().items),
    ):
        refs.update((ref.token, ref) for ref in span)
        spans.append((span[0].token, span[1].token, pair))
    names = {
        layer.layer_ref.token: layer.display_name
        for layer in stack.layers
        if layer.layer_ref is not None
    }
    found: list[PcbDrillPair] = []
    for number, (first, last, pair) in enumerate(_numbered(saved, spans, order), 1):
        span = (refs[first], refs[last])
        found.append(
            PcbDrillPair(
                number,
                span,
                (names.get(first, first), names.get(last, last)),
                cast(FabDrillPairKind, pair),
            )
        )
    return tuple(found)


def _copper_order(view: PcbFabView, stack: ResolvedLayerStack) -> list[str]:
    """The copper layers top to bottom, as Altium names a pair ("Top Layer
    to Bottom Layer"), then any other conductor the output layers list: they
    list a rigid-flex board's substacks in their own order."""

    order = [ref.token for ref in physical_copper_stack(stack)]
    for occurrence in view._output_layers():
        ref = occurrence.layer.layer_ref
        if occurrence.material_role == "conductor" and ref is not None:
            if ref.token not in order:
                order.append(ref.token)
    return order


def _numbered(
    saved: Sequence[tuple[str, str]],
    spans: Sequence[tuple[str, str, str]],
    stack: Sequence[str],
) -> list[tuple[str, str, str]]:
    """The pairs Altium numbers, as layer tokens and pair type: the saved
    pairs a span uses, the through pair first, then by the stack positions
    of each pair's upper and lower layers and, within a span, back drill,
    regular, microvia, then the other spans in stack order."""

    def place(token: str) -> int:
        return stack.index(token) if token in stack else len(stack)

    through = (0, max(len(stack) - 1, 0))
    saved_spans = {frozenset(pair) for pair in saved}

    def order(pair: tuple[str, str, str]) -> tuple[bool, bool, list[int], int]:
        upper, lower = sorted(place(token) for token in pair[:2])
        named = frozenset(pair[:2]) in saved_spans
        return (
            (upper, lower) != through,
            not named,
            [upper, lower],
            _PAIR_ORDER.get(pair[2], 0),
        )

    used: dict[tuple[str, str, str], None] = {}
    for first, last, pair in spans:
        ends = tuple(sorted((first, last), key=place))
        used.setdefault((ends[0], ends[-1], pair), None)
    return sorted(used, key=order)


def drill_film(
    view: PcbFabView,
    kind: DrillFilmKind,
    start_layer_ref: PcbLayerRef,
    end_layer_ref: PcbLayerRef,
    *,
    stroke_width_nm: float = GUIDE_STROKE_NM,
    symbol_size_nm: float = DEFAULT_SYMBOL_SIZE_NM,
    square_side_nm: float = DEFAULT_SQUARE_SIDE_NM,
    assignments: Sequence[DrillSymbolAssignment] = (),
    pair: FabDrillPairKind | None = None,
    output_strings: PcbFabOutputStrings | None = None,
) -> PcbDrillFilm:
    """One drill pair's guide or drawing: its span (its end layers in
    either order) and, with ``pair``, its drill pair type; with none, every
    hole of the span.

    A guide's crosses are stroked ``stroke_width_nm``. A drawing's symbols
    are sized from ``symbol_size_nm``, the Gerber setup's drill drawing
    symbol size (``DrillDrawingSymbolSize``, 50 mil unless the OutJob saves
    another); a hole ``assignments`` names takes that symbol instead, a
    square of ``square_side_nm`` unless it gives a size, stroked
    ``stroke_width_nm`` unless it gives a width. ``output_strings`` are what
    the special strings Altium resolves at output draw on the drill guide
    or drill drawing layer's artwork (the film's file name, its printout
    name ``PcbDrillPair.printout_name``, the moment of output); None draws
    them as written.
    """

    drilled = view._holes().items
    endpoints = frozenset((start_layer_ref, end_layer_ref))
    holes = [
        hole
        for hole in drilled
        if frozenset(hole.span) == endpoints and pair in (None, hole.pair)
    ]
    marked = _marked_once(holes)
    counterholes = view._counterholes().items
    sunk = [
        item
        for item in counterholes
        if frozenset(item.span) == endpoints and pair in (None, "regular")
    ]
    symbols = (
        _drawing_symbols(view, drilled, counterholes)
        if kind == "drill_drawing"
        else None
    )
    live = _has_drill_table(view)
    by_id = {item.hole_id: item for item in assignments}
    name = _film_name(view, kind, start_layer_ref, end_layer_ref, pair)
    marks: list[PlacedStroke] = []
    origins: list[object] = []
    diagnostics: list[PcbFabDiagnostic] = []
    for hole in marked:
        strokes, measured = _marks(
            hole,
            name,
            stroke_width_nm,
            symbol_size_nm,
            square_side_nm,
            by_id.get(hole.id),
            symbols,
            live,
        )
        if not measured:
            diagnostics.append(_from_extent(hole))
        marks += strokes
        origins += [hole] * len(strokes)
    for item in sunk:
        strokes = _counterhole_marks(
            item, name, stroke_width_nm, symbol_size_nm, symbols, live
        )
        marks += strokes
        origins += [item] * len(strokes)
    artwork, notes = view._artwork_layer(
        PcbLayerRef.from_legacy(_ARTWORK_LAYERS[kind]),
        output_strings=output_strings,
    )
    if symbols is not None:
        from altium_monkey.fab.view.drill_legend import legend_strokes

        legend, legend_origins, legend_artwork = legend_strokes(
            view, name, holes, sunk, drilled, symbols, symbol_size_nm
        )
        marks += legend
        origins += legend_origins
        artwork = (*artwork, *legend_artwork)
    return PcbDrillFilm(
        kind,
        (start_layer_ref, end_layer_ref),
        name,
        tuple(marks),
        tuple(origins),
        tuple(diagnostics),
        artwork,
        notes,
    )


def _film_name(
    view: PcbFabView,
    kind: DrillFilmKind,
    start_layer_ref: PcbLayerRef,
    end_layer_ref: PcbLayerRef,
    pair_kind: FabDrillPairKind | None = None,
) -> str:
    endpoints = frozenset((start_layer_ref, end_layer_ref))
    for pair in view._drill_pairs():
        if frozenset(pair.span) == endpoints and pair_kind in (None, pair.kind):
            return pair.film_name(kind)
    names = {
        layer.layer_ref: layer.display_name
        for layer in view._resolved_stack().layers
        if layer.layer_ref is not None
    }
    first = names.get(start_layer_ref, start_layer_ref.token)
    last = names.get(end_layer_ref, end_layer_ref.token)
    return _titled(kind, (first, last), pair_kind or "regular")


def _drawing_symbols(
    view: PcbFabView,
    holes: Sequence[DrawnHole],
    counterholes: Sequence[DrawnCounterhole],
) -> DrillSymbols:
    """Altium's symbol for each hole and counterhole, from the board's saved
    table."""

    board = view._pcbdoc.board
    record = board.raw_record if board is not None else {}
    return drill_symbols(record, holes, counterholes)


def _marks(
    hole: DrawnHole,
    name: str,
    stroke_width_nm: float,
    symbol_size_nm: float,
    square_side_nm: float,
    assignment: DrillSymbolAssignment | None,
    symbols: DrillSymbols | None,
    live: bool = False,
) -> tuple[list[PlacedStroke], bool]:
    width = float(stroke_width_nm)
    if symbols is None:
        shape = shape_from_geometry(hole.geometry, hole.source_to_board)
        return guide_cross(hole.id, shape, width, name, _saved_hole_size(hole))
    center, _, _, _ = _hole_frame(hole)
    if assignment is None:
        place = symbols.places.get(hole.id, 0)
        strokes = _place_strokes(hole.id, center, place, symbol_size_nm, live)
        return [_on(stroke, name) for stroke in strokes], True
    if assignment.stroke_width_nm is not None:
        width = float(assignment.stroke_width_nm)
    size = (
        float(square_side_nm)
        if assignment.size_nm is None
        else float(assignment.size_nm)
    )
    return _symbol(hole.id, name, center, assignment.symbol, size, width), True


def _counterhole_marks(
    item: DrawnCounterhole,
    name: str,
    stroke_width_nm: float,
    symbol_size_nm: float,
    symbols: DrillSymbols | None,
    live: bool = False,
) -> list[PlacedStroke]:
    disk = PlacedDisk(item.center, item.diameter_nm / 2.0)
    if symbols is None:
        return guide_cross(item.id, disk, float(stroke_width_nm), name)[0]
    place = symbols.places.get(item.id, 0)
    strokes = _place_strokes(item.id, item.center, place, symbol_size_nm, live)
    return [_on(stroke, name) for stroke in strokes]


def _place_strokes(
    hole_id: str, center: PlacedPoint, place: int, symbol_size_nm: float, live: bool
) -> list[PlacedStroke]:
    """A hole's symbol: the editor's live one on a board with a Drill Table,
    else the Gerber writer's."""

    size = float(symbol_size_nm)
    if live:
        return live_symbol_strokes(hole_id, center, place, size, size / 10.0)
    return symbol_strokes(hole_id, center, place, size)


def _marked_once(holes: list[DrawnHole]) -> list[DrawnHole]:
    """The holes a pair's films mark: each point of one board's round
    holes, their centres equal in internal units, once, by the largest hole and of equal
    sizes the plated one, as Altium's NC drill drills it (``fab/drill``): non-plated
    holes under plated pads get no symbol of their own in the drill drawing (ADDevelop
    26.10.1.6). A panel's embedded copies are boards of their own: a repeated copy marks
    its holes again over the first copy's."""

    shapes = {}
    for hole in holes:
        try:
            shapes[hole.id] = shape_from_geometry(hole.geometry, hole.source_to_board)
        except (ValueError, ArithmeticError):
            continue
    left_out: set[str] = set()
    points: set[tuple[str, int, int]] = set()
    disks = [hole for hole in holes if isinstance(shapes.get(hole.id), PlacedDisk)]
    for hole in sorted(
        disks, key=lambda hole: (-round(shapes[hole.id].radius * 2.0), not hole.plated)
    ):
        center = shapes[hole.id].center
        occurrence = hole.id.rpartition("/")[0]
        point = (occurrence, round(center[0] / 2.54), round(center[1] / 2.54))
        if point in points:
            left_out.add(hole.id)
        points.add(point)
    return [hole for hole in holes if hole.id not in left_out]


def _has_drill_table(view: PcbFabView) -> bool:
    """Whether the board has a Drill Table object (a SmartUnion of
    ``UNIONTYPE=1``), as Altium's Gerber writer looks for one."""

    unions = getattr(view._pcbdoc, "smart_unions", ())
    return any(
        getattr(record, "union_type", None) == DRILL_TABLE_UNION_TYPE
        for record in unions
    )


def _on(stroke: PlacedStroke, layer: str) -> PlacedStroke:
    return PlacedStroke(
        layer, stroke.net, DRILL_MARK_KIND, stroke.id, stroke.source,
        stroke.start, stroke.end, stroke.center, stroke.clockwise,
        stroke.width, stroke.cap,
    )  # fmt: skip


def _from_extent(hole: DrawnHole) -> PcbFabDiagnostic:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    return PcbFabDiagnostic(
        "drill_guide_mark_from_extent",
        "warning",
        f"Hole {hole.id} has no hole size; its guide cross spans its extent.",
        source_object=hole.source_object,
    )


def _saved_hole_size(hole: DrawnHole) -> float | None:
    """The hole size the hole's pad or via saves, in nanometres, if any. A
    back drill is crossed at its own drilled size, the via's hole grown by
    the rule's oversize."""

    if hole.backdrill:
        return None
    size = getattr(hole.source_object, "hole_size", None)
    if type(size) is not int or size <= 0:
        return None
    return size * 2.54


def hole_size(shape: PlacedShape) -> float | None:
    """The hole's size, as Altium saves it, or None for an outline hole."""

    if isinstance(shape, PlacedDisk):
        return 2.0 * shape.radius
    if isinstance(shape, PlacedCapsule):
        return 2.0 * shape.radius
    if isinstance(shape, PlacedRect):
        _, b, c, _ = shape.corners
        return math.dist(b, c)
    return None


def hole_center(shape: PlacedShape) -> PlacedPoint:
    """The hole's centre: a disk's, a slot's middle, else its extent's middle."""

    if isinstance(shape, PlacedDisk):
        return shape.center
    if isinstance(shape, PlacedCapsule):
        return (
            (shape.start[0] + shape.end[0]) / 2.0,
            (shape.start[1] + shape.end[1]) / 2.0,
        )
    xs, ys = zip(*_extent_points(shape), strict=True)
    return ((max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0)


def _extent_points(shape: PlacedShape) -> list[PlacedPoint]:
    if isinstance(shape, PlacedRect):
        return list(shape.corners)
    assert isinstance(shape, PlacedOutline)
    return [
        piece if isinstance(piece, tuple) else piece.center for piece in shape.pieces
    ]


def _arms(shape: PlacedShape, saved: float | None) -> tuple[float, float, bool]:
    """Half the cross's arms along x and y, and whether the hole size gave them."""

    size = hole_size(shape) if saved is None else saved
    if size is not None:
        return size / 2.0, size / 2.0, True
    xs, ys = zip(*_extent_points(shape), strict=True)
    return (max(xs) - min(xs)) / 2.0, (max(ys) - min(ys)) / 2.0, False


def _line(
    layer: str, hole_id: str, start: PlacedPoint, end: PlacedPoint, width: float
) -> PlacedStroke:
    return PlacedStroke(
        layer, None, DRILL_MARK_KIND, hole_id, None,
        start, end, None, False, width, "round",
    )  # fmt: skip


def guide_cross(
    hole_id: str,
    shape: PlacedShape,
    stroke_width_nm: float = GUIDE_STROKE_NM,
    layer: str = "Drill",
    saved_size: float | None = None,
) -> tuple[list[PlacedStroke], bool]:
    """A hole's guide cross, and whether its hole size gave the arms (an
    outline hole is crossed over its extent). ``saved_size`` is the hole size
    its pad or via saves, which the arms take when given; an item alone gives
    its drilled size."""

    cx, cy = hole_center(shape)
    ex, ey, measured = _arms(shape, saved_size)
    width = float(stroke_width_nm)
    return [
        _line(layer, hole_id, (cx - ex, cy), (cx + ex, cy), width),
        _line(layer, hole_id, (cx, cy - ey), (cx, cy + ey), width),
    ], measured


def _hole_frame(hole: DrawnHole) -> tuple[PlacedPoint, float, float, bool]:
    """A hole's center and half extents along x and y, and whether it is a disk."""

    shape = shape_from_geometry(hole.geometry, hole.source_to_board)
    if isinstance(shape, PlacedDisk):
        return shape.center, shape.radius, shape.radius, True
    points = _shape_points(shape)
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    center = ((max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0)
    return center, (max(xs) - min(xs)) / 2.0, (max(ys) - min(ys)) / 2.0, False


def _shape_points(shape: PlacedShape) -> list[PlacedPoint]:
    if isinstance(shape, PlacedRect):
        return list(shape.corners)
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        return [
            (x + dx, y + dy)
            for x, y in (shape.start, shape.end)
            for dx, dy in ((r, 0.0), (-r, 0.0), (0.0, r), (0.0, -r))
        ]
    if isinstance(shape, PlacedOutline):
        return [
            piece if isinstance(piece, tuple) else piece.center
            for piece in shape.pieces
        ]
    return [shape.center]


def _polygon(
    layer: str, hole_id: str, points: Sequence[PlacedPoint], width: float
) -> list[PlacedStroke]:
    return [
        _line(layer, hole_id, a, b, width)
        for a, b in zip(points, (*points[1:], points[0]), strict=True)
    ]


def _symbol(
    hole_id: str,
    layer: str,
    center: PlacedPoint,
    symbol: str,
    size: float,
    width: float,
) -> list[PlacedStroke]:
    """An assigned symbol: a circle, a triangle or a square of ``size``."""

    cx, cy = center
    half = size / 2.0
    if symbol == "circle":
        east = (cx + half, cy)
        return [
            PlacedStroke(
                layer,
                None,
                DRILL_MARK_KIND,
                hole_id,
                None,
                east,
                east,
                center,
                False,
                width,
                "round",
            )  # fmt: skip
        ]
    if symbol == "triangle":
        return _polygon(
            layer,
            hole_id,
            ((cx, cy - half), (cx - half, cy + half), (cx + half, cy + half)),
            width,
        )
    square = (
        (cx - half, cy - half),
        (cx + half, cy - half),
        (cx + half, cy + half),
        (cx - half, cy + half),
    )
    return _polygon(layer, hole_id, square, width)


def guide_film_strokes(
    holes: Sequence[PlacedHole],
    counterholes: Sequence[PlacedCounterhole],
    span: tuple[str, str],
    layer: str,
    stroke_width_nm: float = GUIDE_STROKE_NM,
) -> tuple[list[PlacedStroke], list[int]]:
    """The guide crosses of ``holes``, then ``counterholes``, of one drill
    span (its end layers' names, either order), on ``layer``; and the
    position in ``holes`` of each hole crossed over its extent (an outline
    hole states no hole size). Rust's ``guide_film_strokes`` is its twin."""

    strokes: list[PlacedStroke] = []
    from_extent: list[int] = []
    for index, hole in enumerate(holes):
        if set(hole.span) != set(span):
            continue
        cross, measured = guide_cross(hole.id, hole.shape, stroke_width_nm, layer)
        strokes += cross
        if not measured:
            from_extent.append(index)
    for item in counterholes:
        if set(item.span) == set(span):
            disk = PlacedDisk(item.center, item.diameter / 2.0)
            strokes += guide_cross(item.id, disk, stroke_width_nm, layer)[0]
    return strokes, from_extent
