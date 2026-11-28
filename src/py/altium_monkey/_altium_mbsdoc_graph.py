"""MbsDoc logical graph element types.

Every element carries an ``MbsObjectRef`` (Altium's full id identity) and
the RFC 6901 JSON pointer of its object inside ``logical.json``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from ._altium_mbsdoc_container import JsonValue


@dataclass(frozen=True)
class MbsObjectRef:
    """Document-scoped identity of a logical object.

    Compare refs, not ``full_id`` text: a ``document_id`` containing a
    backslash makes the joined text ambiguous (Altium's full id has the
    same flaw), while ``(document_id, path)`` stays exact.

    Attributes:
        document_id: MbsDoc ``uniqueId``, or the fallback document path when
            the document has none.
        path: Integer ids from the top-level owner down to the object itself,
            for example ``(module, component, pin)``.
    """

    document_id: str
    path: tuple[int, ...]

    @property
    def id(self) -> int:
        """The object's own integer id (document-local, not unique)."""
        return self.path[-1]

    @property
    def full_id(self) -> str:
        """``uniqueId\\a\\b\\id``, Altium's full id form."""
        return "\\".join((self.document_id, *(str(part) for part in self.path)))

    @property
    def parent(self) -> MbsObjectRef | None:
        """Reference to the owning object, or None for a top-level object."""
        if len(self.path) < 2:
            return None
        return MbsObjectRef(self.document_id, self.path[:-1])

    def child(self, object_id: int) -> MbsObjectRef:
        """Reference to an object owned by this one."""
        return MbsObjectRef(self.document_id, (*self.path, object_id))

    def __str__(self) -> str:
        return self.full_id


class MbsObjectKind(StrEnum):
    """Identity namespace of a logical object.

    An integer reference resolves only within its expected kind. Module
    entries, connection entries, and virtual module and placeable component
    entries share ``ENTRY``; all pins share ``PIN``.
    """

    MODULE = "module"
    COMPONENT = "component"
    PIN = "pin"
    PARAMETER = "parameter"
    ENTRY = "entry"
    CONNECTION = "connection"
    ENTRIES_CONNECTION = "entries_connection"
    PHYSICAL_CONNECTION = "physical_connection"
    PIN_PAIR = "pin_pair"
    FUNCTIONAL_BLOCK = "functional_block"
    CONFLICT = "conflict"
    POWER_PORT = "power_port"
    VIRTUAL_MODULE = "virtual_module"
    PLACEABLE_COMPONENT = "placeable_component"
    HARNESS_DEFINITION = "harness_definition"
    COMPONENT_DEFINITION = "component_definition"
    ENTRY_DEFINITION = "entry_definition"
    CONNECTION_ENTRIES_CONNECTION_DEFINITION = (
        "connection_entries_connection_definition"
    )


@dataclass(frozen=True)
class MbsKindRef:
    """A reference together with the kind it resolved in."""

    kind: MbsObjectKind
    ref: MbsObjectRef


class MbsSourceType(IntEnum):
    """An external data source's ``sourceType``."""

    LOCAL = 0
    MANAGED = 1


class MbsEntryType(IntEnum):
    """An entry's ``entryType``."""

    MALE = 0
    FEMALE = 1


class MbsConnectionKind(StrEnum):
    """Logical connection kind, from the connection ``$type``."""

    DIRECT = "direct"
    WIRE = "wire"
    WIRE_GROUP = "wire_group"
    CABLE = "cable"
    HARNESS = "harness"


class MbsPhysicalConnectionKind(StrEnum):
    """Physical connection kind, from the physical connection ``$type``.

    ``WIRE`` (``__logicalWire``) and ``INTERNAL`` are pin-to-pin subclasses:
    all three carry a ``pinPair``.
    """

    PIN_TO_PIN = "pin_to_pin"
    INTERNAL = "internal"
    WIRE = "wire"


class MbsConflictKind(StrEnum):
    """Conflict kind, from the conflict ``$type``."""

    PIN_NET_NAME = "pin_net_name"


# ``NoPin`` sentinel id: a pin pair side that deliberately has no pin.
MBS_NO_PIN_ID = -1000


@dataclass(frozen=True)
class MbsParameter:
    """One ``ParameterData`` entry.

    Attributes:
        ref: Parameter identity (owner path plus parameter id).
        name: Parameter name; an absent name reads as the empty string.
        value: Parameter value, or None when the ``value`` key is absent
            (Newtonsoft omits a null value).
        json_pointer: Location in ``logical.json``.
    """

    ref: MbsObjectRef
    name: str
    value: str | None
    json_pointer: str


def find_parameter(
    parameters: tuple[MbsParameter, ...], name: str
) -> MbsParameter | None:
    """The first parameter called ``name`` (exact case), or None."""
    for parameter in parameters:
        if parameter.name == name:
            return parameter
    return None


def parameter_value(parameters: tuple[MbsParameter, ...], name: str) -> str | None:
    """Value of the first parameter called ``name``.

    None when no such parameter exists or its value is absent.
    """
    parameter = find_parameter(parameters, name)
    return None if parameter is None else parameter.value


@dataclass(frozen=True)
class MbsUnknownElement:
    """A logical element this reader does not model, kept verbatim.

    Attributes:
        native_type: ``$type`` token, or the registered token of the unmodeled
            collection (for example ``__logicalPowerPort``); None when a
            polymorphic element has no ``$type``.
        json_pointer: Location in ``logical.json``.
        raw: The element's JSON value, unchanged. It takes part in equality
            but not in the hash, so the element and every element holding it
            stay hashable.
        topology_bearing: True when the element sits where connectivity is
            stored, so skipping it leaves connectivity incomplete.
    """

    native_type: str | None
    json_pointer: str
    raw: JsonValue = field(hash=False)
    topology_bearing: bool = False


@dataclass(frozen=True)
class MbsExternalSource:
    """An external data source: where a module or connection comes from.

    Absent keys read as their Altium defaults (``LOCAL`` and None).
    ``source_type`` keeps an unrecognized integer as-is.
    """

    json_pointer: str
    source_type: MbsSourceType | int = MbsSourceType.LOCAL
    source_project: str | None = None
    project_guid: str | None = None
    project_name: str | None = None
    revision_guid: str | None = None
    revision_name: str | None = None
    board_file_name: str | None = None

    @property
    def is_empty(self) -> bool:
        """True when no project reference is stored (for example ``{}``)."""
        return not (self.source_project or self.project_guid or self.project_name)


@dataclass(frozen=True)
class MbsPin:
    """``PinData``: one connector pin snapshot.

    ``external_net_name`` is None when the ``ExternalNetName`` parameter is
    absent (the child pin had no eligible net at import) or has no value.
    """

    ref: MbsObjectRef
    pin_id: str | None
    name: str | None
    number: str | None
    parameters: tuple[MbsParameter, ...]
    json_pointer: str

    @property
    def component(self) -> MbsObjectRef | None:
        """The owning component."""
        return self.ref.parent

    def parameter(self, name: str) -> MbsParameter | None:
        """The first parameter called ``name`` (exact case), or None."""
        return find_parameter(self.parameters, name)

    @property
    def external_net_name(self) -> str | None:
        """Persisted ``ExternalNetName`` snapshot, or None when absent."""
        return parameter_value(self.parameters, "ExternalNetName")

    @property
    def compound_connection_source_id(self) -> str | None:
        """Stored ``SystemDesignCompoundConnectionSourceId``, or None.

        Altium also fills this parameter at load time on the pins of
        compound-connection entry links that lack it, so an absent value
        here does not mean Altium's in-memory pin has none.
        """
        return parameter_value(
            self.parameters, "SystemDesignCompoundConnectionSourceId"
        )

    @property
    def source_id(self) -> str | None:
        """Child pin unique id (``SourceId``), or None when absent."""
        return parameter_value(self.parameters, "SourceId")

    @property
    def parent_source_id(self) -> str | None:
        """Child component unique id path (``ParentSourceId``), or None."""
        return parameter_value(self.parameters, "ParentSourceId")


@dataclass(frozen=True)
class MbsComponent:
    """``ComponentData``: an imported connector or a harness-side connector."""

    ref: MbsObjectRef
    designator: str | None
    comment: str | None
    order: int
    pins: tuple[MbsPin, ...]
    parameters: tuple[MbsParameter, ...]
    json_pointer: str

    @property
    def source_id(self) -> str | None:
        """Child component unique id path (``SourceId``), or None."""
        return parameter_value(self.parameters, "SourceId")

    def pin_for_source_id(self, source_id: str) -> MbsPin | None:
        """First pin of this component whose ``SourceId`` equals ``source_id``."""
        for pin in self.pins:
            if pin.source_id == source_id:
                return pin
        return None


@dataclass(frozen=True)
class MbsEntry:
    """A module entry or a connection entry (system connector side).

    Attributes:
        pins: Pins whose final ``entryPinMap`` row names this entry, in first
            row order. A pin mapped twice belongs to the entry of its last
            row (Altium's entry pin map overwrites).
        logical_connection: Resolved ``logicalConnection``, or None.
        linked_component: Resolved ``linkedComponent``, or None.
        is_connection_entry: True for entries owned by a compound connection.
        is_inter_connection: ``isInterConnection`` (connection entries).
        termination_type: Raw ``terminationType`` value, or None when absent.
    """

    ref: MbsObjectRef
    defined_designator: str | None
    calculated_designator: str | None
    entry_type: MbsEntryType | int
    is_system: bool
    logical_connection: MbsObjectRef | None
    linked_component: MbsObjectRef | None
    parameters: tuple[MbsParameter, ...]
    pins: tuple[MbsObjectRef, ...]
    json_pointer: str
    is_connection_entry: bool = False
    is_inter_connection: bool = False
    termination_type: int | None = None

    @property
    def designator(self) -> str | None:
        """The defined designator when set, else the calculated one."""
        return self.defined_designator or self.calculated_designator


@dataclass(frozen=True)
class MbsFunctionalBlock:
    """A functional block: a named block inside a module.

    ``source`` is a plain string in the stored object, not an
    external data source.
    """

    ref: MbsObjectRef
    designator: str | None
    title: str | None
    source: str | None
    parameters: tuple[MbsParameter, ...]
    json_pointer: str


@dataclass(frozen=True)
class MbsModule:
    """``ModuleData``: one board occurrence.

    Attributes:
        entry_pin_map: Raw ``(pin id, entry id)`` rows in stored order.
        functional_blocks: Functional blocks in stored order.
    """

    ref: MbsObjectRef
    designator: str | None
    title: str | None
    is_system: bool
    source: MbsExternalSource | None
    components: tuple[MbsComponent, ...]
    entries: tuple[MbsEntry, ...]
    parameters: tuple[MbsParameter, ...]
    entry_pin_map: tuple[tuple[int, int], ...]
    functional_blocks: tuple[MbsFunctionalBlock, ...]
    json_pointer: str

    def component_for_source_id(self, source_id: str) -> MbsComponent | None:
        """First component of this occurrence with ``SourceId`` ``source_id``.

        ``SourceId`` values repeat across occurrences of one child project,
        so they are only meaningful per module occurrence.
        """
        for component in self.components:
            if component.source_id == source_id:
                return component
        return None


@dataclass(frozen=True)
class MbsPinPair:
    """A pin pair: the two pins of one link and its defined name.

    A side stored as ``MBS_NO_PIN_ID`` is Altium's ``NoPin`` placeholder: the
    pin is None and the matching ``pin*_is_no_pin`` flag is True.
    """

    ref: MbsObjectRef
    pin1: MbsObjectRef | None
    pin2: MbsObjectRef | None
    defined_name: str | None
    parameters: tuple[MbsParameter, ...]
    json_pointer: str
    pin1_is_no_pin: bool = False
    pin2_is_no_pin: bool = False
    pin1_source_id: int | None = None
    pin2_source_id: int | None = None


@dataclass(frozen=True)
class MbsPhysicalConnection:
    """One physical link inside an entries connection.

    ``entry1`` and ``entry2`` repeat the owning entries connection's entries.
    """

    ref: MbsObjectRef
    designator: str | None
    kind: MbsPhysicalConnectionKind
    native_type: str
    pin_pair: MbsPinPair | None
    parameters: tuple[MbsParameter, ...]
    entry1: MbsObjectRef | None
    entry2: MbsObjectRef | None
    json_pointer: str


@dataclass(frozen=True)
class MbsEntriesConnection:
    """An entries connection: two entries and their physical links.

    Unmodeled physical connection variants are listed in ``unknown_links``.
    """

    ref: MbsObjectRef
    entry1: MbsObjectRef | None
    entry2: MbsObjectRef | None
    physical_connections: tuple[MbsPhysicalConnection, ...]
    unknown_links: tuple[MbsUnknownElement, ...]
    json_pointer: str


@dataclass(frozen=True)
class MbsConnection:
    """A logical connection between entries.

    Simple connections (direct, wire, wire group) have one entries connection
    and no components or entries of their own. Compound connections (cable,
    harness) carry their own components, connection entries,
    ``entryPinMap``, module-entry links (``entries_connections``), links that
    start at an inter-connection entry
    (``inter_connected_entries_connections``), and internal links
    (``connection_entries_connections``).
    """

    ref: MbsObjectRef
    designator: str | None
    kind: MbsConnectionKind
    native_type: str
    parameters: tuple[MbsParameter, ...]
    entries_connections: tuple[MbsEntriesConnection, ...]
    json_pointer: str
    source: MbsExternalSource | None = None
    components: tuple[MbsComponent, ...] = ()
    entries: tuple[MbsEntry, ...] = ()
    entry_pin_map: tuple[tuple[int, int], ...] = ()
    connection_entries_connections: tuple[MbsEntriesConnection, ...] = ()
    inter_connected_entries_connections: tuple[MbsEntriesConnection, ...] = ()

    @property
    def is_compound(self) -> bool:
        """True for cable and harness connections."""
        return self.kind in (MbsConnectionKind.CABLE, MbsConnectionKind.HARNESS)

    @property
    def all_entries_connections(self) -> tuple[MbsEntriesConnection, ...]:
        """Entry links, inter-connected links, then internal links."""
        return (
            self.entries_connections
            + self.inter_connected_entries_connections
            + self.connection_entries_connections
        )

    @property
    def physical_connections(self) -> tuple[MbsPhysicalConnection, ...]:
        """Every physical link of this connection, in stored order."""
        return tuple(
            physical
            for link in self.all_entries_connections
            for physical in link.physical_connections
        )


@dataclass(frozen=True)
class MbsConflict:
    """A saved ECO conflict.

    Altium saves only conflicts whose old value differs from the current one.

    Attributes:
        kind: Conflict kind from ``$type``.
        is_resolved: ``isResolved``.
        object: The conflicted object (a pin for ``PIN_NET_NAME``), resolved
            pins first; None when absent or dangling.
        related_objects: Resolved ``relatedObjects`` in stored order;
            dangling ids are left out and reported.
        old_value: ``oldValue``, the value when the conflict was recorded.
        current_value: The value now in the document: the object pin's
            ``ExternalNetName`` for ``PIN_NET_NAME``, else None.
    """

    ref: MbsObjectRef
    kind: MbsConflictKind
    native_type: str
    is_resolved: bool
    object: MbsKindRef | None
    related_objects: tuple[MbsKindRef, ...]
    old_value: str | None
    current_value: str | None
    json_pointer: str


@dataclass(frozen=True)
class MbsPowerPort:
    """A power port: the stored object holds only an id."""

    ref: MbsObjectRef
    json_pointer: str


@dataclass(frozen=True)
class MbsVirtualModule:
    """A virtual module (format version 2): a module with no source.

    Its components, pins, and entries share the module identity kinds, so
    connections into a virtual module resolve like connections into a module.
    """

    ref: MbsObjectRef
    designator: str | None
    title: str | None
    components: tuple[MbsComponent, ...]
    entries: tuple[MbsEntry, ...]
    parameters: tuple[MbsParameter, ...]
    entry_pin_map: tuple[tuple[int, int], ...]
    json_pointer: str


@dataclass(frozen=True)
class MbsPlaceableComponent:
    """A logical placeable component (format version 2).

    The drawing-side schematic payload (``binarySchData``) lives on the page,
    not here.
    """

    ref: MbsObjectRef
    designator: str | None
    comment: str | None
    source: MbsExternalSource | None
    components: tuple[MbsComponent, ...]
    entries: tuple[MbsEntry, ...]
    parameters: tuple[MbsParameter, ...]
    entry_pin_map: tuple[tuple[int, int], ...]
    json_pointer: str


@dataclass(frozen=True)
class MbsComponentDefinition:
    """A component definition inside a harness definition.

    ``entry_definition_id`` and ``termination_type`` are raw integers.
    """

    ref: MbsObjectRef
    entry_definition_id: int
    termination_type: int
    is_managed: bool
    design_item_id: str | None
    source_library_name: str | None
    database_table_name: str | None
    vault_guid: str | None
    item_guid: str | None
    comment: str | None
    matched_harness_id: str | None
    json_pointer: str


@dataclass(frozen=True)
class MbsEntryDefinition:
    """An entry definition inside a harness definition."""

    ref: MbsObjectRef
    order: int
    termination_type: int
    entry_type: MbsEntryType | int
    designator: str | None
    display_designator: str | None
    matched_harness_id: str | None
    json_pointer: str


@dataclass(frozen=True)
class MbsConnectionEntriesConnectionDefinition:
    """A connection entries connection definition.

    ``entry1`` and ``entry2`` are raw entry definition ids. ``connections``
    pairs ``connections1`` with ``connections2`` by position, stopping at the
    shorter list, and is empty unless both lists are stored (Altium's
    ``Zip``).
    """

    ref: MbsObjectRef
    order: int
    entry1: int
    entry2: int
    connections: tuple[tuple[str, str], ...]
    json_pointer: str


@dataclass(frozen=True)
class MbsHarnessDefinition:
    """A harness definition: a harness source definition.

    A synchronization aid written only with Altium's ``MBS.HarnessSource``
    option on, and ignored by Altium on load while that option is off. This
    reader always reads it. It is not topology: the instantiated harness
    connection stays the connectivity authority.
    """

    ref: MbsObjectRef
    source: MbsExternalSource | None
    component_definitions: tuple[MbsComponentDefinition, ...]
    entry_definitions: tuple[MbsEntryDefinition, ...]
    connection_entries_connection_definitions: tuple[
        MbsConnectionEntriesConnectionDefinition, ...
    ]
    json_pointer: str


__all__ = (
    "MBS_NO_PIN_ID",
    "MbsComponent",
    "MbsComponentDefinition",
    "MbsConflict",
    "MbsConflictKind",
    "MbsConnection",
    "MbsConnectionEntriesConnectionDefinition",
    "MbsConnectionKind",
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
    "MbsSourceType",
    "MbsUnknownElement",
    "MbsVirtualModule",
    "find_parameter",
    "parameter_value",
)
