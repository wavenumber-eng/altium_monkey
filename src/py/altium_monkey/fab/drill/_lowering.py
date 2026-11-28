"""NC drill lowering of the closed set's holes, in Altium's file set.

Each hole is written as Excellon drills it (Altium's NC drill references):
- a round hole is a hit of its diameter;
- a slot is a rout between its cap centres with a tool of its width;
- a square hole (a rect with equal sides within ``TOLERANCE_NM``) is a hit of
  a tool the size of its side;
- a rectangular hole is a rout along its long axis with a tool the size of
  its short side.

Files are per plating and drill span. When the holes hold any slot or square
hole, Altium splits each such file by kind (``RoundHoles``, ``SlotHoles``,
``SquareHoles``); rectangular holes always have their own ``RectHoles`` file.
The span from the first to the last copper layer is ``.TXT``. Altium's NC drill names
the other drill pairs in four passes over its list of pairs, one pass per pair type
(regular, microvia, backdrill, counterhole), counting every pair but the through pair in
each pass and writing in each pass the pairs of its type.
With ``N`` such pairs, a pair at place ``k`` of type ``t`` is
``.TX<t * N + k>``. A hole's pair is its span and its drill pair's type
(``FabDrillPair.kind``, the type its via saves), so one span can hold a regular and a
microvia pair, each its own file (``.TX1`` and ``.TX7`` for a regular and a
microvia Top Layer to Mid-Layer 1 pair on a four-layer board). The list holds the
pairs the holes and counterholes use: an unused saved pair takes no place.
Given the view's drill pairs (``pair_order``, their ids' order), the pairs
take that order, and a span's counterhole pair comes after the last drill
pair of its span; without it, they are in stack order and within a span by
type.

A back-drill pair's file is named ``-BackDrill`` in place of its plating
(``-BackDrill.TX3``), as Altium names it.

Counterholes are hits of their diameter, one file per side and plating, named
``-<kind>-<plating>`` with the extra ``-`` Altium writes
(``custom_pad-RoundHoles--Plated.TX7``). Tools are numbered over the whole set: plated
before non-plated, then by size, then by kind, counterholes last, of each side in the
order its first counterhole comes. The board-edge rout, when the view states a profile,
is its own file with the next tool.

Each hole is drilled as its ``drill`` states it (``holes()``):
its form, its tool, and a slot's or rectangle's rout ends; a hit is at the
hole's centre. A hole the view states within another (``within``) is
drilled nowhere, as Altium's NC drill leaves it out and lists its point
under "Two holes at same point" in its ``.DRR``; the view names it with a
``drill_duplicate_hole_merged`` information diagnostic. It still names its
file and the split by kind, so a ``NonPlated`` file whose holes all lie
within plated ones keeps its header and no tool, as Altium writes it. Tools
are numbered over the holes drilled.

``view_nc_drill`` lowers a Fab view (``FabView``) the same way: its holes
(``holes()``, each drill pair's span by key), counterholes, drill pairs
and ``ROUT`` key, in the copper stack of its layer matrix. The writer
leaves out each hole within another (``FabHole.within``, AOD-038) and
states the ``drill_duplicate_hole_merged`` information diagnostic itself.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeVar, cast

from altium_monkey.fab.geometry.placed import (
    PlacedPoint,
    FabWriterDiagnostic,
)
from altium_monkey.fab_view_contracts.generated import (
    FabDrill,
    FabDrillPairKind,
)
from altium_monkey.fab_view_contracts.generated import FabHole
from altium_monkey.geom.generated import GeomAffine2D
from msgspec import UNSET, UnsetType

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

from ._excellon import (
    ExcellonFile,
    ExcellonFormat,
    ExcellonHit,
    ExcellonRout,
    Plating,
    serialize,
)

_T = TypeVar("_T")
HoleKind = Literal["round", "slot", "square", "rect"]
# A tool's kind: a hole kind, or a counterhole of one side.
ToolKind = Literal["round", "slot", "square", "rect", "counterhole"]
# A pair's type: the pass in which Altium's NC drill writes it.
_REGULAR_PASS = 0
_COUNTERHOLE_PASS = 3
_PAIR_PASS: dict[str, int] = {"regular": 0, "microvia": 1, "backdrill": 2}
TOLERANCE_NM = 100.0
_KIND_ORDER: dict[ToolKind, int] = {
    "round": 0,
    "slot": 1,
    "square": 2,
    "rect": 3,
    "counterhole": 4,
}
# A hole the view states within another: Altium's NC drill drills it nowhere.
DRILL_DUPLICATE_HOLE_MERGED = "drill_duplicate_hole_merged"
_KIND_LABEL: dict[HoleKind, str] = {
    "round": "RoundHoles-",
    "slot": "SlotHoles-",
    "square": "SquareHoles-",
    "rect": "RectHoles-",
}


# The Fab view's answers (``FabView``) the NC drill writer reads.

# The view's board-edge rout key.
ROUT_KEY = "ROUT"


def view_copper_stack(view: FabView) -> tuple[str, ...]:
    """The copper layers' keys in physical order, top to bottom, each once:
    the stack a hole's span indexes (the conductor rows of ``layers()`` by
    ``copper_index``; a row with no place comes last)."""

    copper = sorted(
        (row for row in view.layers() if row.role == "conductor"),
        key=lambda row: (
            math.inf if row.copper_index is UNSET else float(row.copper_index)
        ),
    )
    return tuple(dict.fromkeys(row.key for row in copper))


def view_drill_pair_order(
    view: FabView,
) -> tuple[tuple[tuple[str, str], FabDrillPairKind], ...]:
    """The view's drill pairs in Altium's numbering, their ids' order: each
    its end layers by key and its type, which number the NC drill files."""

    return tuple(
        ((pair.span_keys[0], pair.span_keys[1]), pair.kind)
        for pair in sorted(view.drill_pairs(), key=lambda pair: pair.id)
    )


def view_board_rout(
    view: FabView,
) -> tuple[float, tuple[tuple[PlacedPoint, ...], ...]] | None:
    """The board-edge rout as the NC drill writes it: the context's tool
    diameter (``options.board_edge_rout_tool``) and each path of the
    view's ``ROUT`` key in its order, from its start point back to it;
    ``None`` when the key holds none or the context states no tool."""

    routs = _members(view.layer(ROUT_KEY).routs)
    if not routs:
        return None
    tool = _given(view.context().options.board_edge_rout_tool)
    if tool is None:
        return None
    paths = tuple(
        tuple((float(x), float(y)) for x, y in (*rout.path.points, rout.path.points[0]))
        for rout in routs
    )
    return float(tool), paths


def _members(value: Sequence[_T] | UnsetType) -> Sequence[_T]:
    return () if isinstance(value, UnsetType) else cast(Sequence[_T], value)


def _given(value: _T | UnsetType) -> _T | None:
    return None if isinstance(value, UnsetType) else cast(_T, value)


@dataclass(frozen=True)
class DrillOptions:
    """Output grid (``decimal_digits`` of a millimetre, Altium's 4:4 by
    default) and an offset added to every board coordinate."""

    integer_digits: int = 4
    decimal_digits: int = 4
    offset_nm: tuple[float, float] = (0.0, 0.0)

    @property
    def format(self) -> ExcellonFormat:
        return ExcellonFormat(self.integer_digits, self.decimal_digits)


@dataclass(frozen=True, slots=True)
class DrillRout:
    """The board-edge rout as the view states it (``step.rout``): its tool's
    diameter and each closed tool-centre path, placed, from its start point
    back to it."""

    tool_nm: float
    paths: tuple[tuple[PlacedPoint, ...], ...]


@dataclass(frozen=True, slots=True)
class DrillHole:
    """One hole as Excellon drills it: a hit (one point) or a rout (two),
    its drill pair's type, and whether it is drilled (a hole within another
    is not, but names its file)."""

    kind: HoleKind
    tool_nm: float
    points: tuple[PlacedPoint, ...]
    plated: bool
    span: tuple[int, int]
    item_index: int
    pair: FabDrillPairKind = "regular"
    drilled: bool = True


@dataclass(frozen=True)
class NcDrillFile:
    """One file of the set: its name after the board name, what it holds and
    its text. ``span`` names the drill span's end layers; the board-edge rout
    has neither plating nor span."""

    suffix: str
    kind: HoleKind | Literal["board_edge_rout", "counterhole"]
    plated: bool | None
    span: tuple[str, str] | None
    holes: int
    text: str
    side: Literal["top", "bottom"] | None = None


@dataclass(frozen=True)
class NcDrillSet:
    """Every file of a board's NC drill set, and what was left out."""

    files: tuple[NcDrillFile, ...]
    diagnostics: tuple[FabWriterDiagnostic, ...] = ()


def _span(span: Sequence[str], stack: Sequence[str]) -> tuple[int, int] | None:
    try:
        first, last = stack.index(span[0]), stack.index(span[1])
    except ValueError:
        return None
    return (min(first, last), max(first, last))


def _drilled_points(hole: FabHole, drill: FabDrill) -> tuple[PlacedPoint, ...] | None:
    """A rout's ends as the view states them, or a hit at the hole's centre
    placed on the board; None for a rout with no ends or a hit of no centre."""

    if drill.form in ("slot", "rect"):
        if drill.rout is UNSET:
            return None
        start, end = drill.rout
        return ((float(start.x), float(start.y)), (float(end.x), float(end.y)))
    center = getattr(hole.shape, "center", None)
    if center is None:
        return None
    x, y = float(center.x), float(center.y)
    t = hole.placement
    if not isinstance(t, GeomAffine2D):
        return ((x, y),)
    return ((t.a * x + t.c * y + t.tx, t.b * x + t.d * y + t.ty),)


@dataclass(frozen=True, slots=True)
class DrillCounterhole:
    """A counterhole as Excellon drills it: a hit of its diameter."""

    tool_nm: float
    point: PlacedPoint
    plated: bool
    side: Literal["top", "bottom"]
    span: tuple[int, int]
    item_index: int


# A drill pair: its span, its pass, and for counterholes its side (0 top,
# 1 bottom; holes 0). Each side's counterholes are a pair of their own: on
# one span the top side's comes first, whichever side's counterhole comes
# first.
_Pair = tuple[tuple[int, int], int, int]
_SIDE_PLACE = {"top": 0, "bottom": 1}


def _ordered_pairs(
    found: set[_Pair],
    stack: Sequence[str],
    pair_order: Sequence[tuple[tuple[str, str], FabDrillPairKind]] | None,
) -> list[_Pair]:
    """The pairs the holes and counterholes use, in Altium's numbering:
    the order of ``pair_order`` (each pair's end layers by name, and its
    type), a span's counterhole pairs after the last drill pair of its span;
    a pair it does not name comes last. Without it, in stack order and
    within a span by type."""

    if pair_order is None:
        return sorted(found)
    places: list[tuple[tuple[int, int], int]] = []
    for (first, last), kind in pair_order:
        if first in stack and last in stack:
            a, b = stack.index(first), stack.index(last)
            places.append(((min(a, b), max(a, b)), _PAIR_PASS[kind]))
    unnamed = len(places)

    def place(pair: _Pair) -> tuple[int, int, _Pair]:
        span, pass_, _ = pair
        if pass_ == _COUNTERHOLE_PASS:
            spans = [n for n, item in enumerate(places) if item[0] == span]
            return (spans[-1], 1, pair) if spans else (unnamed, 0, pair)
        if (span, pass_) in places:
            return (places.index((span, pass_)), 0, pair)
        return (unnamed, 0, pair)

    return sorted(found, key=place)


def _extension(
    pair: _Pair,
    through: tuple[int, int],
    pairs: list[_Pair],
) -> str:
    """``.TXT`` for the through pair; ``.TX<type * N + place>`` for the rest."""

    if pair == (through, _REGULAR_PASS, 0):
        return ".TXT"
    return f".TX{pair[1] * len(pairs) + pairs.index(pair) + 1}"


ToolKey = tuple[bool, int, ToolKind, int]


def _tool_numbers(
    holes: Sequence[DrillHole],
    counterholes: Sequence[DrillCounterhole],
    notation: ExcellonFormat,
) -> dict[ToolKey, int]:
    keys: set[ToolKey] = {_hole_tool(hole, notation) for hole in holes}
    sides = _side_ranks(counterholes)
    keys |= {_counterhole_tool(item, notation, sides) for item in counterholes}
    ordered = sorted(
        keys, key=lambda key: (not key[0], key[1], _KIND_ORDER[key[2]], key[3])
    )
    return {key: number for number, key in enumerate(ordered, start=1)}


def _hole_tool(hole: DrillHole, notation: ExcellonFormat) -> ToolKey:
    return (hole.plated, round(hole.tool_nm * notation.ticks_per_nm), hole.kind, 0)


def _side_ranks(counterholes: Sequence[DrillCounterhole]) -> dict[str, int]:
    ranks: dict[str, int] = {}
    for item in counterholes:
        ranks.setdefault(item.side, len(ranks))
    return ranks


def _counterhole_tool(
    item: DrillCounterhole, notation: ExcellonFormat, sides: dict[str, int]
) -> ToolKey:
    ticks = round(item.tool_nm * notation.ticks_per_nm)
    return (item.plated, ticks, "counterhole", sides[item.side])


def _view_not_written(index: int, hole: FabHole, why: str) -> FabWriterDiagnostic:
    return FabWriterDiagnostic(
        "error",
        "drill_hole_not_written",
        f"Hole {hole.id} is not written: {why}.",
        index,
        hole.id,
    )


def _view_drill_hole(
    index: int, hole: FabHole, span: tuple[int, int] | None, pair: FabDrillPairKind
) -> DrillHole | FabWriterDiagnostic:
    """One view hole as Excellon drills it, or why it is not written."""

    drill = hole.drill
    points = _drilled_points(hole, drill) if isinstance(drill, FabDrill) else None
    if not isinstance(drill, FabDrill) or points is None:
        return _view_not_written(index, hole, "the Fab view states no drill for it")
    if span is None:
        return _view_not_written(index, hole, "its span is not in the stack")
    if not all(math.isfinite(v) for p in points for v in p):
        return _view_not_written(index, hole, "it has a number that is not finite")
    return DrillHole(
        drill.form,
        float(drill.tool),
        points,
        hole.plated,
        span,
        index,
        pair,
        isinstance(hole.within, UnsetType),
    )


def view_drill_holes(
    view: FabView, stack: Sequence[str]
) -> tuple[list[DrillHole], list[FabWriterDiagnostic]]:
    """The view's holes (``holes()``) as their ``drill`` states them, each
    in its drill pair's span (by key, indexing ``stack``) and of its type.
    A hole within another (``within``) is not drilled: an information
    ``drill_duplicate_hole_merged`` names it and the hole it lies within,
    each in hole order, before the errors of the holes with no drill or off
    the stack. A diagnostic's ``item_index`` is the hole's index."""

    pairs = {pair.id: pair for pair in view.drill_pairs()}
    found: list[DrillHole] = []
    merged: list[FabWriterDiagnostic] = []
    not_written: list[FabWriterDiagnostic] = []
    for index, hole in enumerate(view.holes()):
        if not isinstance(hole.within, UnsetType):
            merged.append(
                FabWriterDiagnostic(
                    "info",
                    DRILL_DUPLICATE_HOLE_MERGED,
                    f"Hole {hole.id} lies within hole {hole.within} of its drill "
                    "span; Altium drills only the hole it lies within.",
                    index,
                    hole.id,
                )
            )
        pair = pairs.get(hole.drill_pair)
        span = _span(pair.span_keys, stack) if pair is not None else None
        lowered = _view_drill_hole(
            index, hole, span, pair.kind if pair is not None else "regular"
        )
        if isinstance(lowered, DrillHole):
            found.append(lowered)
        else:
            not_written.append(lowered)
    return found, [*merged, *not_written]


def view_drill_counterholes(
    view: FabView, stack: Sequence[str]
) -> tuple[list[DrillCounterhole], list[FabWriterDiagnostic]]:
    """The view's counterholes as hits, each in its span by key; one that
    cannot be drilled is named (its ``item_index`` the counterhole's index)."""

    found: list[DrillCounterhole] = []
    diagnostics: list[FabWriterDiagnostic] = []
    for index, item in enumerate(view.counterholes()):
        span = _span(item.span_keys, stack)
        center = (float(item.center.x), float(item.center.y))
        if span is None or not all(
            math.isfinite(value) for value in (*center, float(item.diameter))
        ):
            why = (
                "its span is not in the stack"
                if span is None
                else "it has a number that is not finite"
            )
            diagnostics.append(
                FabWriterDiagnostic(
                    "error",
                    "drill_counterhole_not_written",
                    f"Counterhole {item.id} is not written: {why}.",
                    index,
                    item.id,
                )
            )
            continue
        found.append(
            DrillCounterhole(
                float(item.diameter), center, item.plated, item.side, span, index
            )
        )
    return found, diagnostics


@dataclass(frozen=True, slots=True)
class _Group:
    span: tuple[int, int]
    plated: bool
    kind: HoleKind
    # The pass of the group's drill pair type (``_PAIR_PASS``).
    pass_: int = _REGULAR_PASS


def _plating_label(group: _Group) -> str:
    """The file name's plating part: ``BackDrill`` for a back-drill pair's
    holes, as Altium names their file whatever their plating
    (``-BackDrill.TX3``), else ``Plated`` or ``NonPlated``."""

    if group.pass_ == _PAIR_PASS["backdrill"]:
        return "BackDrill"
    return "Plated" if group.plated else "NonPlated"


def _family(kind: HoleKind, split: bool) -> HoleKind:
    """The file a kind goes to: round, slot and square share one unless split."""

    if kind == "rect" or split:
        return kind
    return "round"


def _shift(point: PlacedPoint, options: DrillOptions) -> PlacedPoint:
    return (point[0] + options.offset_nm[0], point[1] + options.offset_nm[1])


def _group_file(
    group: _Group,
    holes: Sequence[DrillHole],
    tools: dict[ToolKey, int],
    options: DrillOptions,
) -> ExcellonFile:
    notation = options.format
    numbered = sorted(holes, key=lambda hole: tools[_hole_tool(hole, notation)])
    used: dict[int, float] = {}
    hits: list[ExcellonHit] = []
    routs: list[ExcellonRout] = []
    for hole in numbered:
        number = tools[_hole_tool(hole, notation)]
        used.setdefault(number, hole.tool_nm)
        points = tuple(_shift(point, options) for point in hole.points)
        if len(points) == 1:
            hits.append(ExcellonHit(number, points[0]))
        else:
            routs.append(ExcellonRout(number, points))
    return ExcellonFile(
        notation,
        tuple(sorted(used.items())),
        "PLATED" if group.plated else "NON_PLATED",
        tuple(hits),
        tuple(routs),
    )


def _counterhole_file(
    members: Sequence[DrillCounterhole],
    tools: dict[ToolKey, int],
    sides: dict[str, int],
    options: DrillOptions,
) -> ExcellonFile:
    notation = options.format
    keyed = sorted(
        ((tools[_counterhole_tool(item, notation, sides)], item) for item in members),
        key=lambda pair: pair[0],
    )
    used = {number: item.tool_nm for number, item in keyed}
    hits = tuple(
        ExcellonHit(number, _shift(item.point, options)) for number, item in keyed
    )
    plating: Plating = "PLATED" if members[0].plated else "NON_PLATED"
    return ExcellonFile(notation, tuple(sorted(used.items())), plating, hits, ())


def _rout_file(rout: DrillRout, tool: int, options: DrillOptions) -> ExcellonFile:
    routs = tuple(
        ExcellonRout(tool, tuple(_shift(point, options) for point in path))
        for path in rout.paths
    )
    return ExcellonFile(options.format, ((tool, rout.tool_nm),), None, (), routs)


def _lowered_set(
    holes: Sequence[DrillHole],
    sunk: Sequence[DrillCounterhole],
    stack: Sequence[str],
    names: Sequence[str],
    options: DrillOptions,
    rout: DrillRout | None,
    pair_order: Sequence[tuple[tuple[str, str], FabDrillPairKind]] | None,
) -> NcDrillSet:
    """The file set of drilled holes and counterholes in ``stack``, each
    file's span named by ``names`` (one per layer of ``stack``)."""

    kept = [hole for hole in holes if hole.drilled]
    split = any(hole.kind in ("slot", "square") for hole in holes)
    # A file is written for every group of the board's holes, even one whose
    # holes are all drilled with another.
    groups: dict[_Group, list[DrillHole]] = {}

    def group_of(hole: DrillHole) -> _Group:
        kind = _family(hole.kind, split)
        return _Group(hole.span, hole.plated, kind, _PAIR_PASS[hole.pair])

    for hole in holes:
        groups.setdefault(group_of(hole), [])
    for hole in kept:
        groups[group_of(hole)].append(hole)
    through = (0, len(stack) - 1)
    sunk_groups: dict[tuple[tuple[int, int], str, bool], list[DrillCounterhole]] = {}
    for item in sunk:
        sunk_groups.setdefault((item.span, item.side, item.plated), []).append(item)
    pairs = _ordered_pairs(
        {(group.span, group.pass_, 0) for group in groups}
        | {
            (span, _COUNTERHOLE_PASS, _SIDE_PLACE[side])
            for span, side, _ in sunk_groups
        },
        stack,
        pair_order,
    )
    pairs = [pair for pair in pairs if pair != (through, _REGULAR_PASS, 0)]
    tools = _tool_numbers(kept, sunk, options.format)
    files: list[NcDrillFile] = []
    order = sorted(
        groups,
        key=lambda g: (
            g.span != through,
            g.span,
            g.pass_,
            not g.plated,
            _KIND_ORDER[g.kind],
        ),
    )
    for group in order:
        members = groups[group]
        label = _KIND_LABEL[group.kind] if group.kind == "rect" or split else ""
        plating = _plating_label(group)
        extension = _extension((group.span, group.pass_, 0), through, pairs)
        suffix = f"-{label}{plating}{extension}"
        text = serialize(_group_file(group, members, tools, options))
        span = (names[group.span[0]], names[group.span[1]])
        files.append(
            NcDrillFile(suffix, group.kind, group.plated, span, len(members), text)
        )
    sides = _side_ranks(sunk)
    for (span_index, side, plated), members in sorted(
        sunk_groups.items(),
        key=lambda item: (
            pairs.index((item[0][0], _COUNTERHOLE_PASS, _SIDE_PLACE[item[0][1]])),
            not item[0][2],
        ),
    ):
        label = _KIND_LABEL["round"] if split else ""
        plating = "Plated" if plated else "NonPlated"
        extension = _extension(
            (span_index, _COUNTERHOLE_PASS, _SIDE_PLACE[side]), through, pairs
        )
        text = serialize(_counterhole_file(members, tools, sides, options))
        files.append(
            NcDrillFile(
                f"-{label}-{plating}{extension}",
                "counterhole",
                plated,
                (names[span_index[0]], names[span_index[1]]),
                len(members),
                text,
                "top" if side == "top" else "bottom",
            )
        )
    if rout is not None and rout.paths:
        files.append(
            NcDrillFile(
                "-BoardEdgeRout.TXT",
                "board_edge_rout",
                None,
                None,
                0,
                serialize(_rout_file(rout, len(tools) + 1, options)),
            )
        )
    return NcDrillSet(tuple(files))


def write_nc_drill(view: FabView, options: DrillOptions = DrillOptions()) -> NcDrillSet:
    """Lower a Fab view's NC drill set (``view_nc_drill``), its board-edge
    rout included: a ``FabView``, or one read back from its dump. Rust's
    ``drill::write_nc_drill`` is its twin."""

    return view_nc_drill(view, options)


def view_nc_drill(
    view: FabView,
    options: DrillOptions = DrillOptions(),
    *,
    board_edge_rout: bool = True,
) -> NcDrillSet:
    """Lower the Fab view's holes, each as its ``drill`` states, and
    counterholes, in its layer matrix's copper stack (``view_copper_stack``),
    and with ``board_edge_rout`` its ``ROUT`` paths with the context's tool.
    Each file's ``.TX<n>`` follows the view's drill pairs: their ids' order
    and their types; each file's span is named by its layers' names.

    The writer's diagnostics are, in order: each hole within another
    (``drill_duplicate_hole_merged``, info), each hole it cannot write, each
    counterhole it cannot write, each naming its hole's index (``item_index``)."""

    stack = view_copper_stack(view)
    names = {row.key: row.name for row in view.layers()}
    holes, hole_notes = view_drill_holes(view, stack)
    sunk, sunk_notes = view_drill_counterholes(view, stack)
    stated = view_board_rout(view) if board_edge_rout else None
    lowered = _lowered_set(
        holes,
        sunk,
        stack,
        [names.get(key, key) for key in stack],
        options,
        DrillRout(*stated) if stated is not None else None,
        view_drill_pair_order(view),
    )
    return NcDrillSet(lowered.files, (*hole_notes, *sunk_notes, *lowered.diagnostics))


__all__ = (
    "DrillCounterhole",
    "DrillHole",
    "DrillOptions",
    "DrillRout",
    "HoleKind",
    "NcDrillFile",
    "NcDrillSet",
    "view_drill_counterholes",
    "view_drill_holes",
    "view_nc_drill",
    "write_nc_drill",
)
