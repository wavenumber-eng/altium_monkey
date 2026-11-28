"""Back-drill holes of vias.

A via under a BackDrilling rule is drilled from an outer face when it starts
(ends) on that face's signal layer, the rule drills that side, and the face
is not one of the layers the via connects on: Altium's NC drill writes the
hole, the via's hole grown by the rule's oversize and non-plated, under the
board's back-drill pair from that face whose other end is the deepest layer
not past the via's outermost connected layer, when the unused stub, from the
face to that connected layer, is longer than the rule's maximum stub (the
Vias6 record notes, "Which vias Altium back drills"; how Altium measures
the stub is not analysed). A via connects on a layer
where a track or arc of its net ends on its land, a fill or region of its
net covers its centre, or a plane is of its net. ADDevelop 26.10.1.6
captures show the maximum stub and the deepest pair not past the connected
layer, both faces.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal, cast

from shapely.geometry import Point, Polygon

from altium_monkey.altium_pcb_layer_context import (
    PcbContextDrillPair,
    PcbLayerContext,
    PcbSubstackEnvelope,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_pcb_rule import AltiumBackDrillingRule
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.fab.view.resolved_inputs import drawn_arc

if TYPE_CHECKING:
    from _typeshed import ConvertibleToInt

__all__ = ("BackdrillHole", "backdrill_holes")

# Internal units per mil, and nanometres per internal unit.
_UNITS_PER_MIL = 10_000
_NM_PER_UNIT = 2.54


@dataclass(frozen=True)
class BackdrillHole:
    """One back-drill hole of a via: its face, the pair's two end layers
    (context layer ids, top to bottom), the copper layers it drills, and its
    diameter in internal units."""

    via_ordinal: int
    via: AltiumPcbVia
    side: Literal["top", "bottom"]
    span: tuple[int, int]
    layers: tuple[int, ...]
    diameter_units: int


@dataclass(frozen=True)
class _Rule:
    use_top: bool
    use_bottom: bool
    max_stub_nm: float
    oversize_units: int


def _length_units(text: str) -> int | None:
    value = str(text or "").strip()
    scale = {"mil": 1.0, "mm": 1 / 0.0254}
    for suffix, factor in scale.items():
        if value.lower().endswith(suffix):
            try:
                number = float(Decimal(value[: -len(suffix)].strip()))
            except (InvalidOperation, ValueError):
                return None
            return (
                round(number * factor * _UNITS_PER_MIL)
                if math.isfinite(number)
                else None
            )
    return None


def _rule_of(rule: AltiumBackDrillingRule) -> _Rule:
    stub = _length_units(rule.max_stub_length) or 0
    return _Rule(
        use_top=bool(rule.use_top_backdrill),
        use_bottom=bool(rule.use_bottom_backdrill),
        max_stub_nm=stub * _NM_PER_UNIT,
        oversize_units=_length_units(rule.hole_oversize) or 0,
    )


class _Connections:
    """Where each net's copper meets a point, by context layer."""

    def __init__(self, pcbdoc: AltiumPcbDoc, context: PcbLayerContext) -> None:
        self._context = context
        self._ends: dict[int, list[tuple[int, float, float, float]]] = defaultdict(list)
        self._areas: dict[int, list[tuple[int, Polygon]]] = defaultdict(list)
        for track in pcbdoc.tracks:
            layer = self._layer(track.layer)
            if layer is not None and track.net_index is not None:
                half = track.width / 2
                for x, y in (
                    (track.start_x, track.start_y),
                    (track.end_x, track.end_y),
                ):
                    self._ends[track.net_index].append((layer, x, y, half))
        for arc in pcbdoc.arcs:
            layer = self._layer(arc.layer)
            if layer is not None and arc.net_index is not None:
                radius, start, end = drawn_arc(arc)
                for angle in (start, end):
                    radians = math.radians(angle)
                    x = arc.center_x + radius * math.cos(radians)
                    y = arc.center_y + radius * math.sin(radians)
                    self._ends[arc.net_index].append((layer, x, y, arc.width / 2))
        for fill in pcbdoc.fills:
            layer = self._layer(fill.layer)
            if layer is not None and fill.net_index is not None:
                box = Polygon(
                    [
                        (fill.pos1_x, fill.pos1_y),
                        (fill.pos2_x, fill.pos1_y),
                        (fill.pos2_x, fill.pos2_y),
                        (fill.pos1_x, fill.pos2_y),
                    ]
                )
                self._areas[fill.net_index].append((layer, box))
        for region in pcbdoc.regions:
            layer = self._layer(region.layer)
            points = [(v.x_raw, v.y_raw) for v in region.outline_vertices]
            if layer is not None and region.net_index is not None and len(points) >= 3:
                self._areas[region.net_index].append((layer, Polygon(points)))
        self._planes: dict[str, set[int]] = defaultdict(set)
        # A board saved without a Board6 record names no plane nets.
        plane_nets = (
            {} if pcbdoc.board is None else pcbdoc.board.plane_net_names_by_index
        )
        for number, net in plane_nets.items():
            layer = context.resolve(PcbLayerRef.internal_plane(number)).found
            if layer is not None:
                self._planes[net].add(layer)

    def _layer(self, legacy: object) -> int | None:
        try:
            ref = PcbLayerRef.from_legacy(int(cast("ConvertibleToInt", legacy)))
        except (TypeError, ValueError):
            return None
        return self._context.resolve(ref).found

    def of(self, via: AltiumPcbVia, net_name: str | None) -> frozenset[int]:
        """The layers the via's net copper meets the via on."""

        found: set[int] = set()
        net = via.net_index
        if net is None:
            return frozenset()
        radius = via.diameter / 2
        for layer, x, y, half in self._ends.get(net, ()):
            if math.hypot(x - via.x, y - via.y) <= radius + half:
                found.add(layer)
        centre = Point(via.x, via.y)
        for layer, area in self._areas.get(net, ()):
            if layer not in found and area.covers(centre):
                found.add(layer)
        if net_name is not None:
            found |= self._planes.get(net_name, set())
        return frozenset(found)


def _copper_order(envelope: PcbSubstackEnvelope, context: PcbLayerContext) -> list[int]:
    """The substack's copper layers, top to bottom, each once."""

    order: list[int] = []
    for row in envelope.rows:
        layer = row.row.layer
        if (
            layer is not None
            and context.layer(layer).kind.is_copper
            and layer not in order
        ):
            order.append(layer)
    return order


def _depths(envelope: PcbSubstackEnvelope) -> dict[int, tuple[int, int]]:
    """Each layer's top and bottom depth in the substack (0 at the top,
    negative down), its first row's."""

    depths: dict[int, tuple[int, int]] = {}
    for row in envelope.rows:
        if row.row.layer is not None and row.row.layer not in depths:
            depths[row.row.layer] = (row.z_top_nm, row.z_bottom_nm)
    return depths


def _stop_layer(
    face: int,
    used: int,
    order: list[int],
    pairs: Iterable[PcbContextDrillPair],
) -> int | None:
    """The other end of the deepest back-drill pair from ``face`` that does
    not pass ``used``, the via's outermost connected layer on that side."""

    position = {layer: index for index, layer in enumerate(order)}
    reach = abs(position[used] - position[face])
    best: int | None = None
    for pair in pairs:
        ends = {pair.low, pair.high}
        if face not in ends or len(ends) != 2:
            continue
        (other,) = ends - {face}
        if other not in position:
            continue
        depth = abs(position[other] - position[face])
        on_side = (position[other] - position[face]) * (
            position[used] - position[face]
        ) > 0
        if (
            on_side
            and depth <= reach
            and (best is None or depth > abs(position[best] - position[face]))
        ):
            best = other
    return best


def backdrill_holes(
    pcbdoc: AltiumPcbDoc,
    rule_for: Callable[[AltiumPcbVia], AltiumBackDrillingRule | None],
    net_name: Callable[[AltiumPcbVia], str | None],
) -> tuple[BackdrillHole, ...]:
    """Every back-drill hole of the board's vias. ``rule_for`` selects the
    BackDrilling rule that applies to a via (None for none)."""

    context = pcbdoc.layers()
    pairs = [pair for pair in context.drill_pairs if pair.backdrill]
    if not pairs or not any(
        type(rule) is AltiumBackDrillingRule for rule in pcbdoc.rules
    ):
        return ()
    connections = _Connections(pcbdoc, context)
    holes: list[BackdrillHole] = []
    for ordinal, via in enumerate(pcbdoc.vias):
        selected = rule_for(via)
        if selected is None:
            continue
        holes.extend(
            _via_backdrills(
                ordinal, via, _rule_of(selected), context, pairs, connections, net_name
            )
        )
    return tuple(holes)


def _via_backdrills(
    ordinal: int,
    via: AltiumPcbVia,
    rule: _Rule,
    context: PcbLayerContext,
    pairs: list[PcbContextDrillPair],
    connections: _Connections,
    net_name: Callable[[AltiumPcbVia], str | None],
) -> list[BackdrillHole]:
    span = context.via_span_of(via).found
    substack = context.substack_at(via.x / _UNITS_PER_MIL, via.y / _UNITS_PER_MIL)
    if span is None or substack is None:
        return []
    envelope = context.envelope(substack)
    order = _copper_order(envelope, context)
    if span.top not in order or span.bottom not in order:
        return []
    used = [layer for layer in order if layer in connections.of(via, net_name(via))]
    if not used:
        return []
    depths = _depths(envelope)
    holes: list[BackdrillHole] = []
    diameter = int(via.hole_size) + rule.oversize_units
    sides: tuple[tuple[Literal["top", "bottom"], bool, int, int], ...] = (
        ("top", rule.use_top, order[0], used[0]),
        ("bottom", rule.use_bottom, order[-1], used[-1]),
    )
    for side, enabled, face, nearest in sides:
        if not enabled or face == nearest or face not in (span.top, span.bottom):
            continue
        stub = (
            depths[face][0] - depths[nearest][0]
            if side == "top"
            else depths[nearest][1] - depths[face][1]
        )
        if stub <= rule.max_stub_nm:
            continue
        stop = _stop_layer(face, nearest, order, pairs)
        if stop is None:
            continue
        first, last = sorted((order.index(face), order.index(stop)))
        holes.append(
            BackdrillHole(
                via_ordinal=ordinal,
                via=via,
                side=side,
                span=(order[first], order[last]),
                layers=tuple(order[first : last + 1]),
                diameter_units=diameter,
            )
        )
    return holes
