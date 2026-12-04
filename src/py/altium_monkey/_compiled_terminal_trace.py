"""Exact physical-component and source-pin associations in a prepared compile."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, TypeVar

from ._compiled_parent_interface import _parent_interface_is_represented
from .altium_compiled_design_model import (
    AltiumCompiledDesign,
    AltiumCompiledNet,
    AltiumCompiledNetTerminal,
)
from .altium_compiled_design_support import _compiler_pin_unique_id
from .altium_sch_display_mode import pin_is_runtime_hidden
from .altium_compiled_design_netlist import (
    _compiled_net_is_legacy_visible,
    _compiled_retained_harness_trace_is_represented,
)

if TYPE_CHECKING:
    from ._compiler_source import _AdmittedComponentSource, _CompilerDocumentSource
    from .altium_record_sch__pin import AltiumSchPin


@dataclass(frozen=True, slots=True)
class _ComponentBodyBinding:
    compiled_component_key: str
    physical_document_key: str
    logical_document_key: str
    source_component_key: str
    source: _AdmittedComponentSource


@dataclass(frozen=True, slots=True)
class _TerminalBinding:
    compiled_net_key: str
    compiled_scope: str
    native_terminal_key: str
    component: _ComponentBodyBinding
    source_pin: AltiumSchPin
    source_pin_key: str
    hardware_designation: str


@dataclass(frozen=True, slots=True)
class _TerminalTraceGap:
    owner_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class _CompiledTerminalTrace:
    bodies: tuple[_ComponentBodyBinding, ...]
    terminals: tuple[_TerminalBinding, ...]
    gaps: tuple[_TerminalTraceGap, ...]


def _registered_components(
    compiled: AltiumCompiledDesign, sources: Sequence[_CompilerDocumentSource]
) -> dict[tuple[str, int], _AdmittedComponentSource]:
    result: dict[tuple[str, int], _AdmittedComponentSource] = {}
    for logical in compiled.logical_documents:
        if not 0 <= logical.ordinal < len(sources):
            continue
        for component in sources[logical.ordinal].get_components():
            key = (logical.id, component._source_ordinal)
            if key in result:
                raise ValueError("duplicate compiler component source registration")
            result[key] = component
    return result


def _component_bodies(
    compiled: AltiumCompiledDesign, sources: Sequence[_CompilerDocumentSource]
) -> tuple[list[_ComponentBodyBinding], list[_TerminalTraceGap]]:
    registered = _registered_components(compiled, sources)
    physical_owners = {
        row.id: row.logical_document_id for row in compiled.physical_documents
    }
    bindings: list[_ComponentBodyBinding] = []
    gaps: list[_TerminalTraceGap] = []
    for component in compiled.components:
        for (
            physical,
            logical,
            ordinal,
            _,
        ) in component._managed_source_component_occurrences:
            source = registered.get((logical, ordinal))
            if source is None or physical_owners.get(physical) != logical:
                gaps.append(
                    _TerminalTraceGap(component.id, "component source unavailable")
                )
                continue
            bindings.append(
                _ComponentBodyBinding(
                    component.id,
                    physical,
                    logical,
                    source.unique_id,
                    source,
                )
            )
        if not component._managed_source_component_occurrences:
            gaps.append(
                _TerminalTraceGap(
                    component.id, "component source membership unavailable"
                )
            )
    return bindings, gaps


@dataclass(frozen=True, slots=True)
class _PinCandidate:
    body: _ComponentBodyBinding
    pin: AltiumSchPin
    source_pin_key: str


def _pin_indexes(
    bodies: Sequence[_ComponentBodyBinding],
) -> tuple[
    dict[tuple[str, int], list[_PinCandidate]],
    dict[tuple[str, str], list[_PinCandidate]],
]:
    by_handle: dict[tuple[str, int], list[_PinCandidate]] = defaultdict(list)
    by_uid: dict[tuple[str, str], list[_PinCandidate]] = defaultdict(list)
    for body in bodies:
        for pin in body.source.pins:
            uid = _compiler_pin_unique_id(pin, body.source)
            candidate = _PinCandidate(body, pin, uid)
            by_handle[(body.physical_document_key, id(pin))].append(candidate)
            if uid:
                by_uid[(body.physical_document_key, uid)].append(candidate)
    return by_handle, by_uid


def _pin_matches(candidate: _PinCandidate, terminal: AltiumCompiledNetTerminal) -> bool:
    if terminal._source_component_uid and (
        candidate.body.source_component_key != terminal._source_component_uid
    ):
        return False
    if (
        terminal._source_pin_uid
        and candidate.source_pin_key != terminal._source_pin_uid
    ):
        return False
    return True


def _physical_terminal_owners(net: AltiumCompiledNet) -> dict[str, str]:
    return {
        item.id: item.physical_document_id
        for item in net.items
        if item.kind == "terminal" and item.physical_document_id
    }


def _resolve_terminal(
    net: AltiumCompiledNet,
    terminal: AltiumCompiledNetTerminal,
    physical: str,
    by_handle: Mapping[tuple[str, int], Sequence[_PinCandidate]],
    by_uid: Mapping[tuple[str, str], Sequence[_PinCandidate]],
) -> _TerminalBinding | _TerminalTraceGap:
    if not physical:
        return _TerminalTraceGap(
            terminal.id, "terminal physical occurrence unavailable"
        )
    if terminal._source_pin_object_id:
        rows = by_handle.get((physical, terminal._source_pin_object_id), ())
    elif terminal._source_pin_uid:
        rows = by_uid.get((physical, terminal._source_pin_uid), ())
    else:
        return _TerminalTraceGap(terminal.id, "terminal source identity unavailable")
    candidates = [row for row in rows if _pin_matches(row, terminal)]
    if len(candidates) != 1:
        reason = (
            "terminal source unavailable"
            if not candidates
            else "terminal source ambiguous"
        )
        return _TerminalTraceGap(terminal.id, reason)
    selected = candidates[0]
    return _TerminalBinding(
        net.id,
        net.scope,
        terminal.id,
        selected.body,
        selected.pin,
        selected.source_pin_key,
        terminal.pin,
    )


def _trace_compiled_terminals(
    compiled: AltiumCompiledDesign, sources: Sequence[_CompilerDocumentSource]
) -> _CompiledTerminalTrace:
    """Read compiler-owned body membership and exact native source-pin evidence."""
    bodies, gaps = _component_bodies(compiled, sources)
    by_handle, by_uid = _pin_indexes(bodies)
    bindings: list[_TerminalBinding] = []
    for net in compiled.nets:
        if net.scope not in {"physical_local", "compiled_flat"}:
            continue
        owners = _physical_terminal_owners(net)
        for terminal in net.terminals:
            physical = owners.get(terminal.id, "")
            if not physical and len(net.physical_document_ids) == 1:
                physical = net.physical_document_ids[0]
            result = _resolve_terminal(net, terminal, physical, by_handle, by_uid)
            if isinstance(result, _TerminalTraceGap):
                gaps.append(result)
            else:
                bindings.append(result)
    return _CompiledTerminalTrace(tuple(bodies), tuple(bindings), tuple(gaps))


_Row = TypeVar("_Row")

# A source object of a flat net: physical document, record kind, source key.
_IslandMember = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class _SourceIsland:
    """The source objects of a flat net that holds no pin.

    ``signal`` is the net's name when other pinless nets share these objects:
    a bus and its members carry the same bus label (Altium compiles
    ``D[0..1]``, ``D0`` and ``D1`` from one label), so the name tells them
    apart. It is empty otherwise, so renaming a label keeps the identity.
    """

    members: frozenset[_IslandMember]
    signal: str = ""


@dataclass(frozen=True, slots=True)
class _FlatPartitionProof:
    partitions: Mapping[str, frozenset[tuple[str, str]]]
    gaps: tuple[_TerminalTraceGap, ...]
    # Lone pin-copy nets left out of the partitions; each pin copy in one is
    # the same physical terminal as a connected copy elsewhere.
    lone_copies: frozenset[str] = frozenset()
    # Flat nets that hold no pin, by their source objects.
    islands: Mapping[str, _SourceIsland] = field(
        default_factory=lambda: MappingProxyType({})
    )
    # Nets of hidden pins with no hidden net name, left out of the partitions;
    # their pins stay terminals of their components, in no net.
    hidden_pins: Mapping[str, frozenset[tuple[str, str]]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    # Surviving partition net holding the physical terminal of each lone
    # pin-copy net, when that physical terminal belongs to one admitted net.
    lone_copy_owners: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )


def _source_island(net: AltiumCompiledNet) -> frozenset[_IslandMember] | None:
    """The source objects of a flat net that holds no pin.

    Altium compiles such a net: a compile oracle keeps a net of power ports and no pin,
    and one of a net label on a lone wire. With no terminal to name it, its source
    objects identify it.
    """
    members: set[_IslandMember] = set()
    for item in net.items:
        key = item.object_id or item.element_id
        physical = item.physical_document_id
        if not physical and len(net.physical_document_ids) == 1:
            physical = net.physical_document_ids[0]
        if key and physical:
            members.add((physical, item.kind, key))
    return frozenset(members) if members else None


def _separate_islands(
    islands: dict[str, _SourceIsland], names: Mapping[str, str]
) -> list[_TerminalTraceGap]:
    """Name the signal of islands several pinless nets share; report the rest."""
    by_members: dict[frozenset[_IslandMember], list[str]] = defaultdict(list)
    for key, island in islands.items():
        by_members[island.members].append(key)
    for keys in by_members.values():
        if len(keys) > 1:
            for key in keys:
                islands[key] = _SourceIsland(islands[key].members, names[key])
    by_island: dict[_SourceIsland, list[str]] = defaultdict(list)
    for key, island in islands.items():
        by_island[island].append(key)
    return [
        _TerminalTraceGap(key, "duplicate source island")
        for keys in by_island.values()
        if len(keys) > 1
        for key in keys
    ]


def _partition_candidate(
    net: AltiumCompiledNet,
    bindings: Mapping[tuple[str, str], _TerminalBinding],
) -> frozenset[tuple[str, str]] | _TerminalTraceGap:
    members: set[tuple[str, str]] = set()
    for terminal in net.terminals:
        binding = bindings.get((net.id, terminal.id))
        if binding is None:
            return _TerminalTraceGap(net.id, "incomplete terminal source membership")
        if not binding.hardware_designation:
            return _TerminalTraceGap(net.id, "hardware designation unavailable")
        members.add(
            (binding.component.compiled_component_key, binding.hardware_designation)
        )
    return frozenset(members)


def _lone_pin_copies(
    compiled: AltiumCompiledDesign,
    candidates: Mapping[str, frozenset[tuple[str, str]]],
) -> frozenset[str]:
    """Nets of one lone pin whose terminal a connected copy elsewhere holds.

    A part-0 (common) pin is placed on every part of a multi-part component.
    Altium's compiled model keeps each part's copy in its own net, and its
    netlist leaves out a net made of one pin alone
    (``_compiled_net_is_legacy_visible``): the Protel2 netlist of a two-part
    op-amp whose part B supply pins are unwired lists those pins only on
    part A's nets. Such a net adds no hardware partition.
    """
    nets = {net.id: net for net in compiled.nets}
    lone = {
        key
        for key in candidates
        if key in nets and not _compiled_net_is_legacy_visible(compiled, nets[key])
    }
    connected = {
        member
        for key, members in candidates.items()
        if key not in lone
        for member in members
    }
    return frozenset(key for key in lone if candidates[key] <= connected)


def _unnamed_hidden_pin_nets(
    compiled: AltiumCompiledDesign,
    candidates: Mapping[str, frozenset[tuple[str, str]]],
    trace: _CompiledTerminalTrace,
) -> dict[str, frozenset[tuple[str, str]]]:
    """Nets made only of hidden pins with no hidden net name.

    Altium creates no signal for such a pin (its part processing skips a
    hidden pin whose hidden net name is empty), while the part keeps it
    (its part information adds every hidden pin): a compile oracle counts such
    pins among its component pins and in none of its nets.
    """
    rows: dict[str, list[_TerminalBinding]] = defaultdict(list)
    for row in trace.terminals:
        if row.compiled_scope == "compiled_flat":
            rows[row.compiled_net_key].append(row)
    nets = {net.id: net for net in compiled.nets}
    return {
        key: members
        for key, members in candidates.items()
        if rows.get(key)
        and all(_is_unnamed_hidden_pin(row) for row in rows[key])
        and all(item.kind in {"terminal", "pin"} for item in nets[key].items)
    }


def _is_unnamed_hidden_pin(row: _TerminalBinding) -> bool:
    source = row.component.source
    name = source._source_hidden_net_names.get(
        id(row.source_pin), str(getattr(row.source_pin, "hidden_net_name", "") or "")
    )
    return pin_is_runtime_hidden(row.source_pin, source.record) and not name


def _partition_conflicts(
    candidates: Mapping[str, frozenset[tuple[str, str]]],
) -> list[_TerminalTraceGap]:
    by_partition: dict[frozenset[tuple[str, str]], list[str]] = defaultdict(list)
    by_terminal: dict[tuple[str, str], list[str]] = defaultdict(list)
    for key, members in candidates.items():
        by_partition[members].append(key)
        for member in members:
            by_terminal[member].append(key)
    gaps: list[_TerminalTraceGap] = []
    for keys in by_partition.values():
        if len(keys) > 1:
            gaps.extend(
                _TerminalTraceGap(key, "duplicate flat terminal partition")
                for key in keys
            )
    for keys in by_terminal.values():
        if len(keys) > 1:
            gaps.extend(
                _TerminalTraceGap(key, "terminal belongs to multiple flat nets")
                for key in keys
            )
    return gaps


def _without(rows: Mapping[str, _Row], rejected: set[str]) -> Mapping[str, _Row]:
    return MappingProxyType(
        {key: row for key, row in rows.items() if key not in rejected}
    )


def _is_flat_partition_net(
    compiled: AltiumCompiledDesign,
    net: AltiumCompiledNet,
    sources: Sequence[_CompilerDocumentSource],
) -> bool:
    if net.scope != "compiled_flat":
        return False
    # A separately retained creation trace is not a second electrical
    # partition when its exact harness context has a consumed joined link.
    # Missing contextual proof still reaches the ordinary overlap checks.
    return not (
        _compiled_retained_harness_trace_is_represented(compiled, net)
        or _parent_interface_is_represented(compiled, net, sources)
    )


def _flat_candidate(
    net: AltiumCompiledNet,
    bindings: Mapping[tuple[str, str], _TerminalBinding],
) -> frozenset[tuple[str, str]] | _SourceIsland | _TerminalTraceGap:
    if net.terminals:
        return _partition_candidate(net, bindings)
    island = _source_island(net)
    if island is None:
        return _TerminalTraceGap(
            net.id, "terminal-free partition needs source-island identity"
        )
    return _SourceIsland(island)


def _unique_member_owner(
    members: frozenset[tuple[str, str]],
    terminal_owner: Mapping[tuple[str, str], str],
) -> str | None:
    if not members:
        return None
    matched = {terminal_owner.get(member) for member in members}
    if len(matched) == 1:
        return next(iter(matched))
    return None


def _resolve_lone_copy_owners(
    lone_members: Mapping[str, frozenset[tuple[str, str]]],
    partitions: Mapping[str, frozenset[tuple[str, str]]],
) -> Mapping[str, str]:
    """Map each dropped lone pin-copy net to the unique surviving partition net
    holding its physical terminal, after hidden-pin and conflict removal."""
    if not lone_members:
        return MappingProxyType({})
    terminal_owner = {
        member: net_key for net_key, members in partitions.items() for member in members
    }
    owners = {
        lone_net: owner
        for lone_net, members in lone_members.items()
        if (owner := _unique_member_owner(members, terminal_owner)) is not None
    }
    return MappingProxyType(owners)


def _prove_flat_terminal_partitions(
    compiled: AltiumCompiledDesign,
    trace: _CompiledTerminalTrace,
    sources: Sequence[_CompilerDocumentSource] = (),
) -> _FlatPartitionProof:
    """Check source-backed fixed-terminal groups without allocating durable IDs."""
    bindings = {
        (row.compiled_net_key, row.native_terminal_key): row for row in trace.terminals
    }
    candidates: dict[str, frozenset[tuple[str, str]]] = {}
    islands: dict[str, _SourceIsland] = {}
    gaps: list[_TerminalTraceGap] = []
    for net in compiled.nets:
        if not _is_flat_partition_net(compiled, net, sources):
            continue
        candidate = _flat_candidate(net, bindings)
        if isinstance(candidate, _TerminalTraceGap):
            gaps.append(candidate)
        elif isinstance(candidate, _SourceIsland):
            islands[net.id] = candidate
        else:
            candidates[net.id] = candidate
    lone = _lone_pin_copies(compiled, candidates)
    lone_members = {key: candidates.pop(key) for key in lone}
    hidden = _unnamed_hidden_pin_nets(compiled, candidates, trace)
    for key in hidden:
        del candidates[key]
    gaps.extend(_partition_conflicts(candidates))
    gaps.extend(_separate_islands(islands, {net.id: net.name for net in compiled.nets}))
    rejected = {gap.owner_key for gap in gaps}
    surviving = _without(candidates, rejected)
    return _FlatPartitionProof(
        surviving,
        tuple(gaps),
        lone,
        _without(islands, rejected),
        MappingProxyType(hidden),
        _resolve_lone_copy_owners(lone_members, surviving),
    )
