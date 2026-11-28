"""Net bridges: components that deliberately join nets on the board.

Altium's Net Tie components (component kind 3, In BOM, and 4, No BOM) are
ordinary parts whose pins stay on their own nets when a schematic compiles
(Altium's global signal creation adds each visited pin to its
own signal and has no net-tie branch). A bridge records the intended short
beside the nets; it never merges them. At schematic level a bridge covers all
its pins; board copper islands are not known here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ._structural_graph import _Definition, _Net

_BridgeKind = Literal["net_tie_bom", "net_tie_no_bom"]
_BRIDGE_KINDS: dict[int, _BridgeKind] = {3: "net_tie_bom", 4: "net_tie_no_bom"}


def _bridge_kind(component_kind_value: int) -> _BridgeKind | None:
    """The bridge kind of an Altium component kind, or None for a non-bridge."""
    return _BRIDGE_KINDS.get(component_kind_value)


@dataclass(frozen=True, slots=True)
class _BridgePin:
    terminal_ref: str
    hardware_designation: str
    net_ref: str | None = None


@dataclass(frozen=True, slots=True)
class _Bridge:
    instance_ref: str
    designator: str
    kind: _BridgeKind
    pins: tuple[_BridgePin, ...]
    net_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _BridgedGroup:
    net_refs: tuple[str, ...]
    bridge_refs: tuple[str, ...]
    designators: tuple[str, ...]


def _terminal_nets(nets: Sequence[_Net]) -> dict[str, str]:
    """Each local terminal's net."""
    result: dict[str, str] = {}
    for net in nets:
        for member in net.members:
            if member.terminal_ref is not None and not member.instance_refs:
                result.setdefault(member.terminal_ref, net.id)
    return result


def _pin_nets(nets: Sequence[_Net], pins: Sequence[_BridgePin]) -> tuple[str, ...]:
    """The distinct nets of ``pins``, in net order."""
    used = {pin.net_ref for pin in pins}
    return tuple(net.id for net in nets if net.id in used)


def _net_bridge(
    definition: _Definition,
    instance_ref: str,
    designator: str,
    kind: _BridgeKind,
    designations: Mapping[str, str],
) -> _Bridge:
    """The bridge of one component: all its terminals, in order, with nets."""
    nets = _terminal_nets(definition.nets)
    pins = tuple(
        _BridgePin(row.id, designations.get(row.id, ""), nets.get(row.id))
        for row in definition.terminals
        if row.instance_ref == instance_ref
    )
    return _Bridge(
        instance_ref, designator, kind, pins, _pin_nets(definition.nets, pins)
    )


def _root(parent: list[int], node: int) -> int:
    while parent[node] != node:
        parent[node] = parent[parent[node]]
        node = parent[node]
    return node


def _join(parent: list[int], left: int, right: int) -> None:
    a, b = _root(parent, left), _root(parent, right)
    parent[max(a, b)] = min(a, b)


def _joining(
    nets: Sequence[_Net], bridges: Sequence[_Bridge]
) -> list[tuple[_Bridge, list[int]]]:
    """The bridges on two or more nets, with their nets' ordinals."""
    index = {net.id: ordinal for ordinal, net in enumerate(nets)}
    rows = [
        (bridge, [index[net] for net in bridge.net_refs if net in index])
        for bridge in bridges
    ]
    return [(bridge, members) for bridge, members in rows if len(members) >= 2]


def _bridged_groups(
    nets: Sequence[_Net], bridges: Sequence[_Bridge]
) -> tuple[_BridgedGroup, ...]:
    """Nets joined by bridges, transitively.

    Groups of two or more nets, in order of their first net; a bridge on fewer
    than two nets joins nothing.
    """
    parent = list(range(len(nets)))
    joining = _joining(nets, bridges)
    for _, members in joining:
        for member in members[1:]:
            _join(parent, members[0], member)
    groups: dict[int, tuple[list[str], list[str], list[str]]] = {}
    for ordinal, net in enumerate(nets):
        groups.setdefault(_root(parent, ordinal), ([], [], []))[0].append(net.id)
    for bridge, members in joining:
        _, refs, designators = groups[_root(parent, members[0])]
        refs.append(bridge.instance_ref)
        designators.append(bridge.designator)
    return tuple(
        _BridgedGroup(tuple(net_refs), tuple(refs), tuple(designators))
        for net_refs, refs, designators in groups.values()
        if len(net_refs) >= 2
    )


def _bridge_ordinal(definition: _Definition, bridge: _Bridge, previous: int) -> int:
    """The bridge instance's ordinal, after the previous bridge's."""
    ordinal = next(
        (
            index
            for index, row in enumerate(definition.instances)
            if row.id == bridge.instance_ref
        ),
        None,
    )
    if ordinal is None:
        raise ValueError("net bridge instance unavailable")
    if ordinal <= previous:
        raise ValueError("net bridges are not one per instance in instance order")
    if definition.instances[ordinal].definition_ref is not None:
        raise ValueError("net bridge instance is composite")
    return ordinal


def _validate_pins(
    definition: _Definition, nets: Mapping[str, str], bridge: _Bridge
) -> None:
    owned = [
        row.id
        for row in definition.terminals
        if row.instance_ref == bridge.instance_ref
    ]
    if owned != [pin.terminal_ref for pin in bridge.pins]:
        raise ValueError("net bridge pins are not its instance's terminals in order")
    if any(pin.net_ref != nets.get(pin.terminal_ref) for pin in bridge.pins):
        raise ValueError("net bridge pin net contradicts net membership")
    if bridge.net_refs != _pin_nets(definition.nets, bridge.pins):
        raise ValueError("net bridge nets are not its pins' distinct nets")


def _validate_bridges(definition: _Definition) -> None:
    """Check bridges against the definition and groups against the bridges."""
    nets = _terminal_nets(definition.nets)
    previous = -1
    for bridge in definition.net_bridges:
        previous = _bridge_ordinal(definition, bridge, previous)
        _validate_pins(definition, nets, bridge)
    if definition.bridged_groups != _bridged_groups(
        definition.nets, definition.net_bridges
    ):
        raise ValueError("bridged net groups are not the bridges' transitive groups")
