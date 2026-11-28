"""Per-link system nets and terminals, as Altium compiles them.

Altium makes one net per physical connection with a pin pair and one per
harness internal connection. A link's name is its defined name, else the
distinct non-empty ``ExternalNetName`` values of its pins in ``pin1``,
``pin2`` order joined with ``/``. ``ExternalNetName`` is resolved at runtime
through a harness far end, and only for a pin that has an ``ExternalNetName``
parameter: Altium reads the first parameter with that exact name, and the
dynamic value lives on that parameter.

A pin's mate is the other pin of the first physical connection holding it in
the entries connection last mated to its entry (Altium's mated pin lookup).
Loading mates entries in link order: every simple connection's link, then
every compound connection's ``entriesConnections`` followed by its
``interConnectedEntriesConnections``. Harness internal links never mate.
Links saved under ``interConnectedEntriesConnections`` (those whose first
entry is an inter-connection entry) reload into the connection's entries
connections and so are nets like any other entries link.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ._altium_mbsdoc_graph import (
    MbsComponent,
    MbsConnection,
    MbsConnectionKind,
    MbsEntriesConnection,
    MbsObjectRef,
    MbsPhysicalConnection,
    MbsPhysicalConnectionKind,
    MbsPin,
    MbsPinPair,
)
from ._altium_multiboard_diagnostics import (
    MultiboardDiagnostic,
    MultiboardDiagnosticCode,
)
from ._altium_multiboard_netlist_types import (
    MbsEntryMapping,
    MbsLink,
    MbsLinkGroupMapping,
    MbsLinkKind,
    MbsLinkNameOrigin,
    MbsTerminal,
)
from .altium_mbsdoc import AltiumMbsDoc

_LINK_KINDS = {
    MbsPhysicalConnectionKind.PIN_TO_PIN: MbsLinkKind.PIN_TO_PIN,
    MbsPhysicalConnectionKind.WIRE: MbsLinkKind.WIRE,
    MbsPhysicalConnectionKind.INTERNAL: MbsLinkKind.INTERNAL,
}


@dataclass(frozen=True)
class LinkModel:
    """Links, terminals, per-connection pin counts, and name diagnostics."""

    links: tuple[MbsLink, ...]
    terminals: tuple[MbsTerminal, ...]
    link_groups: tuple[MbsLinkGroupMapping, ...]
    diagnostics: tuple[MultiboardDiagnostic, ...]


def _component_owners(
    doc: AltiumMbsDoc,
) -> Iterator[tuple[MbsObjectRef, tuple[MbsComponent, ...]]]:
    for module in doc.modules:
        yield module.ref, module.components
    for virtual in doc.virtual_modules:
        yield virtual.ref, virtual.components
    for placeable in doc.placeable_components:
        yield placeable.ref, placeable.components
    for connection in doc.connections:
        yield connection.ref, connection.components


def _internal_pairs(connection: MbsConnection) -> Iterator[MbsPinPair]:
    for entries in connection.connection_entries_connections:
        for physical in entries.physical_connections:
            if (
                physical.kind is MbsPhysicalConnectionKind.INTERNAL
                and physical.pin_pair
            ):
                yield physical.pin_pair


def _entry_links(connection: MbsConnection) -> tuple[MbsEntriesConnection, ...]:
    """The connection's ``EntriesConnections`` after load, in load order."""
    return (
        connection.entries_connections + connection.inter_connected_entries_connections
    )


class _Harnesses:
    """Altium's other-end pin: the far pin of the first internal
    connection holding a pin, indexed once per harness."""

    def __init__(self) -> None:
        self._far: dict[MbsObjectRef, dict[MbsObjectRef, MbsObjectRef]] = {}

    def other_end(
        self, connection: MbsConnection | None, pin: MbsObjectRef
    ) -> MbsObjectRef | None:
        if connection is None or connection.kind is not MbsConnectionKind.HARNESS:
            return None
        far = self._far.get(connection.ref)
        if far is None:
            far = self._far[connection.ref] = _far_ends(connection)
        return far.get(pin)


def _far_ends(connection: MbsConnection) -> dict[MbsObjectRef, MbsObjectRef]:
    far: dict[MbsObjectRef, MbsObjectRef] = {}
    for pair in _internal_pairs(connection):
        if pair.pin1 is not None and pair.pin2 is not None:
            far.setdefault(pair.pin1, pair.pin2)
            far.setdefault(pair.pin2, pair.pin1)
    return far


def _last_mated_links(
    doc: AltiumMbsDoc,
) -> dict[MbsObjectRef, MbsEntriesConnection]:
    """Each entry's ``EntriesConnection`` after load: the last link mating it."""
    simple = [c for c in doc.connections if not c.is_compound]
    compound = [c for c in doc.connections if c.is_compound]
    last: dict[MbsObjectRef, MbsEntriesConnection] = {}
    for connection in (*simple, *compound):
        for link in _entry_links(connection):
            for entry in (link.entry1, link.entry2):
                if entry is not None:
                    last[entry] = link
    return last


def _other_pin(link: MbsEntriesConnection, pin: MbsObjectRef) -> MbsObjectRef | None:
    """Altium's mated pin lookup on the first physical
    connection holding ``pin``."""
    for physical in link.physical_connections:
        pair = physical.pin_pair
        if pair is not None and pin in (pair.pin1, pair.pin2):
            others = [p for p in (pair.pin1, pair.pin2) if p is not None and p != pin]
            return others[0] if len(others) == 1 else None
    return None


class _Mates:
    """Altium's mated pin lookup over the read model."""

    def __init__(self, doc: AltiumMbsDoc) -> None:
        self._doc = doc
        self._entry_link = _last_mated_links(doc)

    def mated_pin(self, pin: MbsObjectRef) -> MbsObjectRef | None:
        entry = self._doc.entry_for_pin(pin)
        link = None if entry is None else self._entry_link.get(entry.ref)
        return None if link is None else _other_pin(link, pin)


class _NameResolver:
    """Altium's external net name resolution over the read model.

    Altium resolves the far end's own dynamic value, recursively. A chain
    that returns to a pin recurses until Altium's stack overflows; here every
    pin on such a chain resolves to None and gets ``harness_name_cycle``. The
    chain is walked iteratively so a long chain cannot exhaust the stack.
    """

    def __init__(self, doc: AltiumMbsDoc) -> None:
        self._doc = doc
        self._mates = _Mates(doc)
        self._harnesses = _Harnesses()
        self._cache: dict[MbsObjectRef, str | None] = {}
        self._cyclic: set[MbsObjectRef] = set()
        self._reported: set[MbsObjectRef] = set()
        self.cycles: list[MbsObjectRef] = []

    def resolved(self, pin: MbsPin) -> str | None:
        if pin.ref not in self._cache:
            self._walk(pin)
        if pin.ref in self._cyclic and pin.ref not in self._reported:
            self._reported.add(pin.ref)
            self.cycles.append(pin.ref)
        return self._cache[pin.ref]

    def _walk(self, pin: MbsPin) -> None:
        """Resolve ``pin`` and every pin its chain passes through."""
        path: list[MbsObjectRef] = []
        seen: set[MbsObjectRef] = set()
        current = pin
        cyclic = False
        while True:
            if current.ref in self._cache:
                value = self._cache[current.ref]
                cyclic = current.ref in self._cyclic
                break
            if current.parameter("ExternalNetName") is None:
                value = None
                self._cache[current.ref] = None
                break
            if current.ref in seen:
                value = None
                cyclic = True
                break
            far = self._far_end(current)
            if far is None:
                value = current.external_net_name
                self._cache[current.ref] = value
                break
            path.append(current.ref)
            seen.add(current.ref)
            current = far
        for ref in path:
            self._cache[ref] = value
            if cyclic:
                self._cyclic.add(ref)

    def _far_end(self, pin: MbsPin) -> MbsPin | None:
        doc = self._doc
        entry = doc.entry_for_pin(pin.ref)
        if entry is not None and entry.is_connection_entry and entry.is_system:
            far = self._harnesses.other_end(_owner_connection(doc, entry.ref), pin.ref)
            if far is not None:
                return doc.pin(far)
        mated = self._mates.mated_pin(pin.ref)
        mated_entry = None if mated is None else doc.entry_for_pin(mated)
        if mated is None or mated_entry is None or not mated_entry.is_inter_connection:
            return None
        far = self._harnesses.other_end(_owner_connection(doc, mated_entry.ref), mated)
        return None if far is None else doc.pin(far)


def _owner_connection(doc: AltiumMbsDoc, entry: MbsObjectRef) -> MbsConnection | None:
    parent = entry.parent
    return None if parent is None else doc.connection(parent)


def _connection_links(
    connection: MbsConnection,
) -> Iterator[tuple[MbsEntriesConnection, MbsPhysicalConnection]]:
    for entries in _entry_links(connection):
        for physical in entries.physical_connections:
            yield entries, physical
    if connection.kind is MbsConnectionKind.HARNESS:
        for entries in connection.connection_entries_connections:
            for physical in entries.physical_connections:
                if physical.kind is MbsPhysicalConnectionKind.INTERNAL:
                    yield entries, physical


def _derived_name(names: Iterable[str | None]) -> str | None:
    distinct: list[str] = []
    for name in names:
        if name and name not in distinct:
            distinct.append(name)
    return "/".join(distinct) or None


def _link(
    connection: MbsConnection,
    physical: MbsPhysicalConnection,
    resolver: _NameResolver,
    doc: AltiumMbsDoc,
) -> MbsLink | None:
    pair = physical.pin_pair
    if pair is None:
        return None
    endpoints = tuple(ref for ref in (pair.pin1, pair.pin2) if ref is not None)
    pins = [doc.pin(ref) for ref in endpoints]
    derived = _derived_name(resolver.resolved(pin) for pin in pins if pin is not None)
    defined = pair.defined_name or None
    return MbsLink(
        ref=pair.ref,
        physical_connection_ref=physical.ref,
        link_group_ref=connection.ref,
        kind=_LINK_KINDS.get(physical.kind, MbsLinkKind.UNKNOWN),
        endpoints=endpoints,
        defined_name=defined,
        derived_name=derived,
        effective_name=defined or derived,
        name_origin=MbsLinkNameOrigin.DEFINED if defined else MbsLinkNameOrigin.DERIVED,
    )


def _group_mapping(
    doc: AltiumMbsDoc, connection: MbsConnection, links: list[MbsLink]
) -> MbsLinkGroupMapping:
    linked = {endpoint for link in links for endpoint in link.endpoints}
    # An entry shared by several entries connections is listed once.
    entry_refs = dict.fromkeys(
        entry_ref
        for entries_connection in _entry_links(connection)
        for entry_ref in (entries_connection.entry1, entries_connection.entry2)
        if entry_ref is not None
    )
    entries = [
        MbsEntryMapping(
            entry_ref=entry.ref,
            mapped_pin_count=sum(1 for pin in entry.pins if pin in linked),
            total_pin_count=len(entry.pins),
        )
        for entry_ref in entry_refs
        if (entry := doc.entry(entry_ref)) is not None
    ]
    return MbsLinkGroupMapping(link_group_ref=connection.ref, entries=tuple(entries))


def _cycle_diagnostic(pin: MbsObjectRef) -> MultiboardDiagnostic:
    return MultiboardDiagnostic.create(
        MultiboardDiagnosticCode.HARNESS_NAME_CYCLE,
        f"the ExternalNetName of system pin {pin.full_id} resolves through a "
        "harness far-end chain that returns to itself",
        element_id=pin.full_id,
    )


def _terminals(
    doc: AltiumMbsDoc, links: Iterable[MbsLink], resolver: _NameResolver
) -> list[MbsTerminal]:
    pin_links: dict[MbsObjectRef, list[MbsObjectRef]] = {}
    for link in links:
        for endpoint in link.endpoints:
            pin_links.setdefault(endpoint, []).append(link.ref)
    return [
        MbsTerminal(
            ref=pin.ref,
            owner_ref=owner,
            entry_ref=None
            if (entry := doc.entry_for_pin(pin.ref)) is None
            else entry.ref,
            pin_number=pin.number,
            pin_name=pin.name,
            snapshot_name=pin.external_net_name,
            resolved_snapshot_name=resolver.resolved(pin),
            links=tuple(pin_links.get(pin.ref, ())),
        )
        for owner, components in _component_owners(doc)
        for component in components
        for pin in component.pins
    ]


def build_link_model(doc: AltiumMbsDoc) -> LinkModel:
    """Links in connection order, terminals in owner order, and pin counts."""
    resolver = _NameResolver(doc)
    links: list[MbsLink] = []
    groups: list[MbsLinkGroupMapping] = []
    for connection in doc.connections:
        group: list[MbsLink] = []
        for _, physical in _connection_links(connection):
            link = _link(connection, physical, resolver, doc)
            if link is not None:
                group.append(link)
        links.extend(group)
        groups.append(_group_mapping(doc, connection, group))
    terminals = _terminals(doc, links, resolver)
    diagnostics = tuple(_cycle_diagnostic(pin) for pin in resolver.cycles)
    return LinkModel(tuple(links), tuple(terminals), tuple(groups), diagnostics)
