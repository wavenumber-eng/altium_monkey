"""The Fab view's counterholes: each pad's counterbores and countersinks.

Altium drills a pad's counterholes as generated vias of the pad: one from
each side at most, the pad's first top and first bottom counterhole. A
side's counterholes share one drill pair (Altium's layer-pair comparison
compares only the direction), which its NC drill writes as one file per
plating ("Counterholes Top" and "Counterholes Bottom" in its ``.DRR``).

The pair runs from the side's outer copper layer to the first copper layer
the side's first counterhole, in pad order, does not reach (their
``.LDP``). Two boards show this; a
board whose counterholes reach other depths first may pair otherwise.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from weakref import WeakKeyDictionary

from altium_monkey.altium_pcb_counterholes import (
    CounterholeSide,
    PcbCounterholeParams,
    read_pcb_counterholes,
)
from altium_monkey.altium_pcb_layer_context import (
    PcbLayerContext,
    PcbPhysicalRowFamily,
    nm_to_internal_units,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef

if TYPE_CHECKING:
    from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
    from altium_monkey.fab.view.pcb_fab_view import (
        Drawn,
        PcbFabView,
        DrawnHole,
    )

# Nanometres per Altium internal unit (1/10000 mil).
UNIT_NM = 2.54
_UNITS_PER_MIL = 10000

CounterholeKind = Literal["counterbore", "countersink"]


@dataclass(frozen=True)
class DrawnCounterhole:
    """One counterhole of one pad: its centre (the pad's hole centre, board
    nanometres), diameter and depth (nanometres), cone angle (radians, 0 for
    a counterbore), the side it is drilled from, plating and drill pair."""

    id: str
    ordinal: int
    center: tuple[float, float]
    diameter_nm: float
    depth_nm: float
    angle: float
    kind: CounterholeKind
    side: CounterholeSide
    plated: bool
    span: tuple[PcbLayerRef, PcbLayerRef]
    source_object: AltiumPcbPad = field(repr=False, compare=False)
    net: object | None = field(default=None, repr=False, compare=False)


_COPPER_ROW_FAMILIES = frozenset(
    {PcbPhysicalRowFamily.COPPER, PcbPhysicalRowFamily.PLANE}
)


def _copper_rows(
    context: PcbLayerContext,
) -> list[tuple[PcbLayerRef | None, int, bool]]:
    """The physical rows from the top copper layer to the bottom one, as
    (copper layer, thickness in internal units, is copper)."""

    rows = context.physical_rows
    copper = [
        index for index, row in enumerate(rows) if row.family in _COPPER_ROW_FAMILIES
    ]
    if not copper:
        return []
    return [
        (
            context.layer(row.layer).ref
            if row.family in _COPPER_ROW_FAMILIES and row.layer is not None
            else None,
            nm_to_internal_units(row.thickness_nm)
            if row.thickness_nm is not None
            else 0,
            row.family in _COPPER_ROW_FAMILIES,
        )
        for row in rows[copper[0] : copper[-1] + 1]
    ]


def counterhole_span(
    rows: Sequence[tuple[PcbLayerRef | None, int, bool]],
    side: CounterholeSide,
    depth_units: int,
) -> tuple[PcbLayerRef, PcbLayerRef] | None:
    """The drill pair of a side whose first counterhole is ``depth_units``
    deep: from the side's outer copper layer to the first copper layer whose
    near surface lies at or below that depth, or to the far outer layer."""

    ordered = list(rows) if side == "top" else list(reversed(rows))
    coppers = [row for row in ordered if row[2] and row[0] is not None]
    if len(coppers) < 2:
        return None
    start = coppers[0][0]
    reached = 0
    end = coppers[-1][0]
    for index, (ref, thickness, is_copper) in enumerate(ordered):
        if index > 0 and is_copper and ref is not None and reached >= depth_units:
            end = ref
            break
        reached += thickness
    assert start is not None and end is not None
    return (start, end) if side == "top" else (end, start)


def counterhole_reach_diameters(
    view: PcbFabView,
) -> dict[tuple[int, PcbLayerRef], float]:
    """``{(id(pad), copper layer): diameter in nm}`` where a pad's
    counterholes reach a copper layer other than their side's outer one: its
    near surface lies above the counterhole's depth (the layers the side's
    drill pair crosses before its stop layer, ``counterhole_span``). There a
    counterbore cuts its own diameter and a countersink its cone's diameter
    at that surface. Altium's plane film sizes the pad's relief and antipad
    on such a layer from that diameter in place of the hole's: 60 mil
    counterbores 10 mil deep through 1.4 mil copper and a 2.8 mil prepreg
    give 100 mil antipads and relief cores at 20 mil, a 90 degree
    countersink a 91.6 mil antipad, its 51.6 mil cone at 4.2 mil
    (Rust
    ``counterholes::reach_diameter``)."""

    items = view._counterholes().items
    if not items:
        return {}
    rows = _copper_rows(view._layer_context())
    found: dict[tuple[int, PcbLayerRef], float] = {}
    for item in items:
        ordered = rows if item.side == "top" else list(reversed(rows))
        reached_units = 0
        for ref, thickness, is_copper in ordered:
            depth = reached_units * UNIT_NM
            if is_copper and ref is not None and 0 < depth < item.depth_nm:
                diameter = (
                    item.diameter_nm
                    if item.kind == "counterbore"
                    else item.diameter_nm - 2.0 * depth * math.tan(item.angle / 2.0)
                )
                key = (id(item.source_object), ref)
                found[key] = max(found.get(key, diameter), diameter)
            reached_units += thickness
    return found


def _hole_center(item: DrawnHole) -> tuple[float, float] | None:
    from altium_monkey.fab.geometry.placed import (
        PlacedCapsule,
        PlacedDisk,
        PlacedRect,
        shape_from_geometry,
    )

    try:
        shape = shape_from_geometry(item.geometry, item.source_to_board)
    except (ValueError, ArithmeticError):
        return None
    if isinstance(shape, PlacedDisk):
        return shape.center
    if isinstance(shape, PlacedCapsule):
        return (
            (shape.start[0] + shape.end[0]) / 2.0,
            (shape.start[1] + shape.end[1]) / 2.0,
        )
    if isinstance(shape, PlacedRect):
        return (
            sum(point[0] for point in shape.corners) / 4.0,
            sum(point[1] for point in shape.corners) / 4.0,
        )
    return None


def _first_per_side(
    params: Sequence[PcbCounterholeParams],
) -> list[PcbCounterholeParams]:
    found: dict[str, PcbCounterholeParams] = {}
    for item in params:
        found.setdefault(item.side, item)
    return [found[side] for side in ("top", "bottom") if side in found]


# {board: (signature, {id(pad): widest drilled counterhole, source units})}.
_WIDEST: WeakKeyDictionary[object, tuple[tuple[int, int], dict[int, int]]] = (
    WeakKeyDictionary()
)


def widest_counterholes(pcbdoc: object) -> dict[int, int]:
    """Each counterhole pad's widest drilled counterhole (the first of each
    side, as Altium drills them), in source units, by ``id(pad)``."""

    pads = getattr(pcbdoc, "pads", ())
    signature = (id(pads), len(pads))
    cached = _WIDEST.get(pcbdoc)
    if cached is not None and cached[0] == signature:
        return cached[1]
    table = read_pcb_counterholes(getattr(pcbdoc, "_raw_streams", {}) or {})
    widest: dict[int, int] = {}
    for pad_index in table.pad_keys:
        if 0 <= pad_index < len(pads):
            drilled = _first_per_side(table.pad_counterholes(pad_index))
            if drilled:
                widest[id(pads[pad_index])] = max(
                    item.diameter_units for item in drilled
                )
    _WIDEST[pcbdoc] = (signature, widest)
    return widest


def counterhole_covers_land(
    pcbdoc: object, pad: object, width: int, height: int
) -> bool:
    """Whether the pad's land of ``width`` by ``height`` source units on a
    copper layer lies inside a counterhole of the pad.

    Altium flashes no land on a copper layer where a counterhole of the pad,
    from either side, is at least as wide as the pad's land there: the pad's
    widest drilled counterhole (the first of each side) against the land's
    larger size on that layer (Altium Designer: a 60 mil counterbore removes a
    60 mil land and a 68 mil one keeps a 70 mil octagon; a top counterbore 60
    mil wide removes the 50 mil bottom land of a pad whose top land, 80 mil, it
    keeps; a top counterbore wider than a 35 mil land removes the pad's bottom
    land too). Rectangular lands of unequal sides are untested; the larger side
    decides, as for a drill covering a land."""

    widest = widest_counterholes(pcbdoc).get(id(pad))
    return widest is not None and widest >= max(width, height)


def resolve_counterholes(view: PcbFabView) -> Drawn[DrawnCounterhole]:
    """The board's counterholes, from its counterhole sections and the pads'
    hole items; a counterhole that cannot be placed is named and left out."""

    from altium_monkey.fab.view.pcb_fab_view import Drawn, PcbFabDiagnostic

    pcbdoc = view._pcbdoc
    table = read_pcb_counterholes(getattr(pcbdoc, "_raw_streams", {}) or {})
    diagnostics = [
        PcbFabDiagnostic("counterhole_unreadable", "warning", problem)
        for problem in table.problems
    ]
    if not table.pad_keys:
        return Drawn((), tuple(diagnostics))
    holes = {id(item.source_object): item for item in view._holes().items}
    rows = _copper_rows(view._layer_context())
    spans: dict[str, tuple[PcbLayerRef, PcbLayerRef] | None] = {}
    items: list[DrawnCounterhole] = []
    for pad_index in sorted(table.pad_keys):
        if not 0 <= pad_index < len(pcbdoc.pads):
            diagnostics.append(
                PcbFabDiagnostic(
                    "counterhole_pad_missing",
                    "warning",
                    f"Counterholes name pad {pad_index}, which the board does not have.",
                )
            )
            continue
        pad = pcbdoc.pads[pad_index]
        hole = holes.get(id(pad))
        center = _hole_center(hole) if hole is not None else None
        for params in _first_per_side(table.pad_counterholes(pad_index)):
            if params.side not in spans:
                spans[params.side] = counterhole_span(
                    rows, params.side, params.depth_units
                )
            span = spans[params.side]
            if center is None or span is None:
                diagnostics.append(
                    PcbFabDiagnostic(
                        "counterhole_unplaced",
                        "error",
                        f"Pad {pad_index}'s {params.side} counterhole has no "
                        + ("hole to centre on." if center is None else "drill pair."),
                        source_object=pad,
                    )
                )
                continue
            items.append(
                DrawnCounterhole(
                    f"counterhole.pad.{pad_index}.{params.side}",
                    len(items),
                    center,
                    params.diameter_units * UNIT_NM,
                    params.depth_units * UNIT_NM,
                    math.radians(params.angle_degrees),
                    "countersink" if params.countersink else "counterbore",
                    params.side,
                    params.plated,
                    span,
                    pad,
                    hole.net if hole is not None else None,
                )
            )
    return Drawn(tuple(items), tuple(diagnostics))


__all__ = (
    "CounterholeKind",
    "DrawnCounterhole",
    "counterhole_reach_diameters",
    "counterhole_span",
    "resolve_counterholes",
)
