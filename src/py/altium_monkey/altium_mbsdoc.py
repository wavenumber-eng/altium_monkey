"""Altium multi-board system design (``.MbsDoc``) reader (experimental).

A ``.MbsDoc`` is a ZIP of JSON documents. Its persisted logical graph is the
system connectivity authority; drawing pages are presentation only. Reads are
lenient: container and format problems become ``diagnostics``.

Identities are ``MbsObjectRef`` values whose ``full_id`` is Altium's
full id form (``uniqueId``, then owner ids, then the object id, joined
by backslashes). Raw integer ids are document-local and are never global keys.
A ``uniqueId`` that itself contains a backslash makes ``full_id`` text
ambiguous; compare ``MbsObjectRef`` values in that case.

Typical usage::

    system = AltiumMbsDoc.from_file("System.MbsDoc")
    for module in system.modules:
        print(module.ref.full_id, module.designator, len(module.entries))
    for connection in system.connections:
        for link in connection.physical_connections:
            if link.pin_pair is not None:
                print(connection.designator, link.pin_pair.pin1, link.pin_pair.pin2)
    if not system.connectivity_complete:
        print("unmodeled topology; see diagnostics")
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

from ._altium_mbsdoc_container import (
    JsonValue,
    MbsContainer,
    MbsContainerMember,
    MbsContainerMemberRole,
    read_mbs_container,
)
from ._altium_mbsdoc_graph import (
    MBS_NO_PIN_ID,
    MbsComponent,
    MbsComponentDefinition,
    MbsConflict,
    MbsConflictKind,
    MbsConnection,
    MbsConnectionEntriesConnectionDefinition,
    MbsConnectionKind,
    MbsEntriesConnection,
    MbsEntry,
    MbsEntryDefinition,
    MbsEntryType,
    MbsExternalSource,
    MbsFunctionalBlock,
    MbsHarnessDefinition,
    MbsKindRef,
    MbsModule,
    MbsObjectKind,
    MbsObjectRef,
    MbsParameter,
    MbsPhysicalConnection,
    MbsPhysicalConnectionKind,
    MbsPin,
    MbsPinPair,
    MbsPlaceableComponent,
    MbsPowerPort,
    MbsSourceType,
    MbsUnknownElement,
    MbsVirtualModule,
)
from ._altium_mbsdoc_logical import (
    MbsLogicalGraph,
    logical_unique_id,
    read_logical_graph,
)
from ._altium_multiboard_diagnostics import MultiboardDiagnostic, MultiboardDiagnostics

type MbsRefLike = MbsObjectRef | str
"""An ``MbsObjectRef`` or its ``full_id`` text."""


def _key(ref: MbsRefLike) -> str:
    return ref if isinstance(ref, str) else ref.full_id


class AltiumMbsDoc:
    """Read-only system design document.

    Every logical variant Altium registers is modeled: direct, wire, wire
    group, cable, and harness connections; conflicts; power ports; virtual
    modules and placeable components (format version 2); functional blocks;
    and harness definitions. A variant with an unregistered ``$type`` is kept
    verbatim in ``unknown_elements`` with a diagnostic; when it can carry
    topology, ``connectivity_complete`` is False.
    """

    def __init__(
        self,
        container: MbsContainer,
        diagnostics: tuple[MultiboardDiagnostic, ...] = (),
        *,
        unique_id: str | None = None,
        graph: MbsLogicalGraph | None = None,
    ) -> None:
        self._container = container
        self._diagnostics = diagnostics
        self._unique_id = unique_id
        self._graph = graph or MbsLogicalGraph.empty(unique_id or "")

    @classmethod
    def from_file(cls, path: str | Path) -> Self:
        """Read a ``.MbsDoc`` file.

        Diagnostics name the document by its file name.

        Raises:
            OSError: If the file cannot be read.
        """
        source = Path(path)
        return cls.from_bytes(source.read_bytes(), document=source.name)

    @classmethod
    def from_bytes(
        cls,
        data: bytes,
        *,
        document: str | None = None,
    ) -> Self:
        """Read a ``.MbsDoc`` from bytes.

        Args:
            data: Archive bytes.
            document: Document name recorded on every diagnostic, and the
                identity scope when ``logical.json`` has no ``uniqueId``.
        """
        diagnostics = MultiboardDiagnostics()
        read = read_mbs_container(data, diagnostics, document=document)
        graph = read_logical_graph(read.logical, diagnostics, document=document)
        return cls(
            read.container,
            diagnostics.items,
            unique_id=logical_unique_id(read.logical),
            graph=graph,
        )

    @property
    def container(self) -> MbsContainer:
        """Archive member listing and ``core.json`` facts."""
        return self._container

    @property
    def unique_id(self) -> str | None:
        """``logical.json`` ``uniqueId``, or None when absent or unreadable."""
        return self._unique_id

    @property
    def document_id(self) -> str:
        """Identity scope of every ``MbsObjectRef`` in this document.

        This is ``unique_id``, else the document name given to the reader,
        else the empty string.
        """
        return self._graph.document_id

    @property
    def format_version(self) -> int | None:
        """``core.json`` format version, or None when unavailable."""
        return self._container.format_version

    @property
    def modified(self) -> str | None:
        """``core.json`` modification timestamp text (ISO 8601 UTC), or None."""
        return self._container.modified

    @property
    def diagnostics(self) -> tuple[MultiboardDiagnostic, ...]:
        """Diagnostics in report order."""
        return self._diagnostics

    @property
    def parameters(self) -> tuple[MbsParameter, ...]:
        """Document parameters in stored order."""
        return self._graph.parameters

    @property
    def modules(self) -> tuple[MbsModule, ...]:
        """Module occurrences in stored order."""
        return self._graph.modules

    @property
    def connections(self) -> tuple[MbsConnection, ...]:
        """Modeled logical connections in stored order."""
        return self._graph.connections

    @property
    def conflicts(self) -> tuple[MbsConflict, ...]:
        """Saved ECO conflicts in stored order."""
        return self._graph.conflicts

    @property
    def power_ports(self) -> tuple[MbsPowerPort, ...]:
        """Power ports in stored order."""
        return self._graph.power_ports

    @property
    def virtual_modules(self) -> tuple[MbsVirtualModule, ...]:
        """Virtual modules (format version 2) in stored order."""
        return self._graph.virtual_modules

    @property
    def placeable_components(self) -> tuple[MbsPlaceableComponent, ...]:
        """Logical placeable components (format version 2) in stored order."""
        return self._graph.placeable_components

    @property
    def harness_definitions(self) -> tuple[MbsHarnessDefinition, ...]:
        """Harness source definitions in stored order.

        Definitions are a synchronization aid, not topology; the harness
        connections in ``connections`` stay the connectivity authority.
        Altium writes and loads them only with its ``MBS.HarnessSource``
        option on; this reader always reads them.
        """
        return self._graph.harness_definitions

    @property
    def unknown_elements(self) -> tuple[MbsUnknownElement, ...]:
        """Unmodeled elements, kept verbatim, in report order."""
        return self._graph.unknown_elements

    @property
    def connectivity_complete(self) -> bool:
        """False when topology may be missing.

        Causes: an unmodeled topology-bearing variant; a missing, wrongly
        typed, or dangling link field; a link pin outside the pins mapped to
        its two entries; an id collision Altium refuses to load; or an
        unreadable ``logical.json``.
        """
        return self._graph.connectivity_complete

    def module(self, ref: MbsRefLike) -> MbsModule | None:
        """Module by reference or full id."""
        return self._graph.modules_by_id.get(_key(ref))

    def connection(self, ref: MbsRefLike) -> MbsConnection | None:
        """Modeled connection by reference or full id."""
        return self._graph.connections_by_id.get(_key(ref))

    def component(self, ref: MbsRefLike) -> MbsComponent | None:
        """Component of any owner (module, virtual module, placeable
        component, or compound connection) by reference or full id."""
        return self._graph.components.get(_key(ref))

    def pin(self, ref: MbsRefLike) -> MbsPin | None:
        """Module or connection pin by reference or full id."""
        return self._graph.pins.get(_key(ref))

    def entry(self, ref: MbsRefLike) -> MbsEntry | None:
        """Module entry or connection entry by reference or full id."""
        return self._graph.entries.get(_key(ref))

    def pin_pair(self, ref: MbsRefLike) -> MbsPinPair | None:
        """Pin pair by reference or full id."""
        return self._graph.pin_pairs.get(_key(ref))

    def entry_for_pin(self, ref: MbsRefLike) -> MbsEntry | None:
        """The entry of this pin's last ``entryPinMap`` row, or None.

        Altium's map keeps one entry per pin; a later row overwrites.
        """
        entry = self._graph.pin_entry.get(_key(ref))
        return None if entry is None else self.entry(entry)

    def mated_pins(self, ref: MbsRefLike) -> tuple[MbsPin, ...]:
        """Peers of this pin across every pin pair, in stored link order.

        A module pin normally has one peer; a harness pin can have one per
        entry link and internal link.
        """
        peers = self._graph.mates.get(_key(ref), [])
        return tuple(pin for peer in peers if (pin := self.pin(peer)) is not None)

    def mated_pin(self, ref: MbsRefLike) -> MbsPin | None:
        """Peer of this pin across its first pin pair, or None."""
        peers = self.mated_pins(ref)
        return peers[0] if peers else None

    def mated_entries(self, ref: MbsRefLike) -> tuple[MbsEntry, ...]:
        """The other entry of every entries connection with this entry, in
        stored link order.

        A module entry normally has one peer; a harness connection entry has
        one per entry link and internal link.
        """
        peers = self._graph.entry_mates.get(_key(ref), [])
        return tuple(entry for peer in peers if (entry := self.entry(peer)) is not None)

    def mated_entry(self, ref: MbsRefLike) -> MbsEntry | None:
        """The other entry of the first entries connection with this entry."""
        peers = self.mated_entries(ref)
        return peers[0] if peers else None


__all__ = (
    "MBS_NO_PIN_ID",
    "AltiumMbsDoc",
    "JsonValue",
    "MbsComponent",
    "MbsComponentDefinition",
    "MbsConflict",
    "MbsConflictKind",
    "MbsConnection",
    "MbsConnectionEntriesConnectionDefinition",
    "MbsConnectionKind",
    "MbsContainer",
    "MbsContainerMember",
    "MbsContainerMemberRole",
    "MbsEntriesConnection",
    "MbsEntry",
    "MbsEntryDefinition",
    "MbsEntryType",
    "MbsExternalSource",
    "MbsFunctionalBlock",
    "MbsHarnessDefinition",
    "MbsKindRef",
    "MbsModule",
    "MbsObjectKind",
    "MbsObjectRef",
    "MbsParameter",
    "MbsPhysicalConnection",
    "MbsPhysicalConnectionKind",
    "MbsPin",
    "MbsPinPair",
    "MbsPlaceableComponent",
    "MbsPowerPort",
    "MbsRefLike",
    "MbsSourceType",
    "MbsUnknownElement",
    "MbsVirtualModule",
)
