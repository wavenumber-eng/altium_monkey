"""MbsDoc ``logical.json`` reader: the core logical graph.

Reading runs the same element walk twice. The first pass registers every
element identity by kind and records every ``entryPinMap`` row; the second
pass builds the graph and resolves each integer reference within its expected
kind and scope, so a reference may point forward in the document. Every
``$type`` registered by Altium 26.9.1.9 is modeled; an unregistered variant is
kept as an ``MbsUnknownElement`` with a diagnostic.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from ._altium_mbsdoc_json import (
    JsonConversionError,
    JsonObject,
    JsonRootObject,
    JsonValue,
    fold_name,
    names_match,
    read_as_boolean,
    read_as_int32,
    read_as_string,
    read_enum,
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
from ._altium_multiboard_diagnostics import (
    MultiboardDiagnosticCode,
    MultiboardDiagnostics,
    MultiboardDiagnosticSeverity,
    _resolve_severity,
)

_Code = MultiboardDiagnosticCode
_Sev = MultiboardDiagnosticSeverity


# Identity namespaces: an integer reference resolves only in its kind.
_Kind = MbsObjectKind

# Harness definitions stay out of the id index. Altium loads them only when the
# internal option MBS.HarnessSource is on (default off), so their ids never
# reach the flat duplicate-id map and cannot collide with anything.
_UNINDEXED_KINDS = frozenset(
    {
        _Kind.HARNESS_DEFINITION,
        _Kind.COMPONENT_DEFINITION,
        _Kind.ENTRY_DEFINITION,
        _Kind.CONNECTION_ENTRIES_CONNECTION_DEFINITION,
    }
)


def _keys(*names: str) -> frozenset[str]:
    return frozenset(("$type", "id", *names))


# Declared data-class fields (camelCase), from the 26.9.1.9 data classes.
# Newtonsoft binds a property to one of them exactly or ignoring case
# (JsonPropertyCollection.GetClosestMatchProperty); anything else is an
# unknown field. ``$type`` is type metadata and matches exactly.
_PARAMETRIZED = ("parameters",)
_BASE_ENTRY = (
    *_PARAMETRIZED,
    "definedDesignator",
    "calculatedDesignator",
    "entryType",
)
_OWNER_FIELDS = (*_PARAMETRIZED, "designator", "components", "entries", "entryPinMap")
_SIMPLE_CONNECTION = _keys(*_PARAMETRIZED, "designator", "entriesConnection")
_COMPOUND_CONNECTION = _keys(
    *_PARAMETRIZED,
    "designator",
    "source",
    "components",
    "entries",
    "entryPinMap",
    "entriesConnections",
    "connectionEntriesConnections",
    "interConnectedEntriesConnections",
)
_KNOWN_FIELDS: dict[str, frozenset[str]] = {
    "document": _keys(
        *_PARAMETRIZED,
        "uniqueId",
        "modules",
        "powerPorts",
        "connections",
        "conflicts",
        "placeableComponents",
        "virtualModules",
        "harnessDefinitions",
    ),
    "parameter": _keys("name", "value"),
    "module": _keys(*_OWNER_FIELDS, "title", "isSystem", "source", "functionalBlocks"),
    "functional_block": _keys(*_PARAMETRIZED, "designator", "title", "source"),
    "virtual_module": _keys(*_OWNER_FIELDS, "title"),
    "placeable_component": _keys(*_OWNER_FIELDS, "comment", "source"),
    "power_port": _keys(),
    "external_source": frozenset(
        {
            "$type",
            "sourceType",
            "sourceProject",
            "projectGuid",
            "projectName",
            "revisionGuid",
            "revisionName",
            "boardFileName",
        }
    ),
    "component": _keys(*_PARAMETRIZED, "designator", "comment", "order", "pins"),
    "pin": _keys(*_PARAMETRIZED, "pinId", "name", "number"),
    "module_entry": _keys(
        *_BASE_ENTRY, "isSystem", "logicalConnection", "linkedComponent"
    ),
    "connection_entry": _keys(
        *_BASE_ENTRY, "isSystem", "isInterConnection", "terminationType"
    ),
    "entry_pin_map": frozenset({"$type", "map"}),
    "entry_pin_map_row": frozenset({"key", "value"}),
    "direct_connection": _SIMPLE_CONNECTION,
    "wire_connection": _SIMPLE_CONNECTION,
    "wire_group_connection": _SIMPLE_CONNECTION,
    "cable_connection": _COMPOUND_CONNECTION,
    "harness_connection": _COMPOUND_CONNECTION,
    "entries_connection": _keys("entry1", "entry2", "physicalConnections"),
    "physical_connection": _keys(*_PARAMETRIZED, "designator", "pinPair"),
    "pin_pair": _keys(*_PARAMETRIZED, "pin1", "pin2", "definedName"),
    "conflict_pin_net_name": _keys(
        "isResolved", "relatedObjects", "object", "oldValue"
    ),
    "harness_definition": _keys(
        "source",
        "componentDefinitions",
        "entryDefinitions",
        "connectionEntriesConnectionDefinitions",
    ),
    "component_definition": _keys(
        "entryDefinitionId",
        "terminationType",
        "isManaged",
        "designItemId",
        "sourceLibraryName",
        "databaseTableName",
        "vaultGUID",
        "itemGUID",
        "comment",
        "matchedHarnessId",
    ),
    "entry_definition": _keys(
        "order",
        "terminationType",
        "entryType",
        "designator",
        "displayDesignator",
        "matchedHarnessId",
    ),
    "connection_entries_connection_definition": _keys(
        "order", "entry1", "entry2", "connections1", "connections2"
    ),
}


@dataclass(frozen=True)
class _ConnectionType:
    kind: MbsConnectionKind
    compound: bool


# Every connection ``$type`` registered in the 26.9.1.9 serialization binder.
_CONNECTION_TYPES: dict[str, _ConnectionType] = {
    "__logicalDirectConnection": _ConnectionType(MbsConnectionKind.DIRECT, False),
    "__logicalWireConnection": _ConnectionType(MbsConnectionKind.WIRE, False),
    "__logicalWireGroupConnection": _ConnectionType(
        MbsConnectionKind.WIRE_GROUP, False
    ),
    "__logicalCableConnection": _ConnectionType(MbsConnectionKind.CABLE, True),
    "__logicalHarnessConnection": _ConnectionType(MbsConnectionKind.HARNESS, True),
}

# Physical connection variants; all are pin-to-pin connections with a pinPair.
_PHYSICAL_TYPES: dict[str, MbsPhysicalConnectionKind] = {
    "__logicalPinToPinConnection": MbsPhysicalConnectionKind.PIN_TO_PIN,
    "__logicalInternalConnection": MbsPhysicalConnectionKind.INTERNAL,
    "__logicalWire": MbsPhysicalConnectionKind.WIRE,
}

# Enum member names in value order (entry type, source type and termination
# type), for names Newtonsoft parses.
_ENTRY_TYPE_NAMES = ("Male", "Female")
_SOURCE_TYPE_NAMES = ("Local", "Managed")
_TERMINATION_TYPE_NAMES = ("Connector", "CrimpFerrule", "WireTermination")

_CONFLICT_TYPES: dict[str, MbsConflictKind] = {
    "__logicalConflictPinNetName": MbsConflictKind.PIN_NET_NAME,
}
_CONFLICT_FALLBACK_TOKEN = "__logicalConflict"

# Altium resolves conflict ids through its flat document id index, where a
# pin pair loses to any other object sharing its id (its duplicate-id fix).
# Pins come first because every modeled conflict targets a pin.
_CONFLICT_TARGET_ORDER: tuple[MbsObjectKind, ...] = (
    MbsObjectKind.PIN,
    *(
        kind
        for kind in MbsObjectKind
        if kind not in (MbsObjectKind.PIN, MbsObjectKind.PIN_PAIR)
    ),
    MbsObjectKind.PIN_PAIR,
)


def _pointer(base: str, token: str | int) -> str:
    text = str(token).replace("~", "~0").replace("/", "~1")
    return f"{base}/{text}"


@dataclass(frozen=True)
class _RawRow:
    """One ``entryPinMap`` row as stored, with the map's owner."""

    owner: MbsObjectRef
    pin_id: int
    entry_id: int


class _IdIndex:
    """Element identities per kind, in registration (document) order."""

    def __init__(self) -> None:
        self._by_kind: dict[_Kind, dict[int, list[MbsObjectRef]]] = {}
        self.rows: list[_RawRow] = []

    def register(self, kind: _Kind, ref: MbsObjectRef) -> None:
        self._by_kind.setdefault(kind, {}).setdefault(ref.id, []).append(ref)

    def resolve(self, kind: _Kind, object_id: int) -> MbsObjectRef | None:
        refs = self._by_kind.get(kind, {}).get(object_id)
        return refs[0] if refs else None

    def resolve_owned(
        self, kind: _Kind, owner: MbsObjectRef, object_id: int, depth: int = 1
    ) -> MbsObjectRef | None:
        """First object of ``kind`` with this id, ``depth`` levels under
        ``owner`` (1 for an entry or component, 2 for a pin)."""
        for ref in self._by_kind.get(kind, {}).get(object_id, ()):
            if ref.path[:-depth] == owner.path and ref.document_id == owner.document_id:
                return ref
        return None

    def row_refs(
        self, owner: MbsObjectRef, pin_id: int, entry_id: int
    ) -> tuple[MbsObjectRef | None, MbsObjectRef | None]:
        """Pin and entry of a map row, among the owner's own pins and entries."""
        return (
            self.resolve_owned(_Kind.PIN, owner, pin_id, depth=2),
            self.resolve_owned(_Kind.ENTRY, owner, entry_id),
        )

    def collisions(self) -> Iterator[tuple[_Kind, MbsObjectRef]]:
        """Every same-kind repeat after the first, per kind and id."""
        for kind, ids in self._by_kind.items():
            for refs in ids.values():
                for ref in refs[1:]:
                    yield kind, ref

    def shared_ids(self) -> list[tuple[int, list[_Kind]]]:
        """Ids used by more than one kind, ascending, kinds sorted by name."""
        kinds_by_id: dict[int, list[_Kind]] = {}
        for kind, ids in self._by_kind.items():
            for object_id in ids:
                kinds_by_id.setdefault(object_id, []).append(kind)
        return sorted(
            (object_id, sorted(kinds, key=lambda kind: kind.value))
            for object_id, kinds in kinds_by_id.items()
            if len(kinds) > 1
        )


class _PinMap:
    """Final ``entryPinMap`` links of the whole document.

    Altium's entry pin map assigns ``map[pin] = entry``, so the last
    row for a pin wins while the pin keeps its first-insertion position.
    """

    def __init__(self) -> None:
        self.entry_of: dict[str, MbsObjectRef] = {}
        self._pins: dict[str, MbsObjectRef] = {}
        self._by_entry: dict[MbsObjectRef, tuple[MbsObjectRef, ...]] = {}

    @classmethod
    def from_index(cls, index: _IdIndex) -> _PinMap:
        pin_map = cls()
        for row in index.rows:
            pin, entry = index.row_refs(row.owner, row.pin_id, row.entry_id)
            if pin is not None and entry is not None:
                pin_map._pins.setdefault(pin.full_id, pin)
                pin_map.entry_of[pin.full_id] = entry
        by_entry: dict[MbsObjectRef, list[MbsObjectRef]] = {}
        for pin, entry in pin_map.entry_of.items():
            by_entry.setdefault(entry, []).append(pin_map._pins[pin])
        pin_map._by_entry = {entry: tuple(pins) for entry, pins in by_entry.items()}
        return pin_map

    def pins_of(self, entry: MbsObjectRef) -> tuple[MbsObjectRef, ...]:
        """Pins whose final row names ``entry``, in first-row order."""
        return self._by_entry.get(entry, ())


@dataclass(frozen=True)
class _LinkScope:
    """Where a link's pins resolve: the pins mapped to its two entries,
    keyed by id with the first pin in scope order winning a repeated id.

    ``closed`` is False when an entry did not resolve; the pins then resolve
    by kind across the document, and the link is already reported.
    """

    closed: bool = False
    by_id: dict[int, MbsObjectRef] = field(default_factory=dict)


@dataclass(frozen=True)
class _MapRow:
    pin_id: int
    entry_id: int
    pin: MbsObjectRef | None
    entry: MbsObjectRef | None


# Declared names folded for case-insensitive binding; ``$type`` only binds
# exactly.
_FOLDED_FIELDS: dict[str, frozenset[str]] = {
    kind: frozenset(fold_name(name) for name in names if name != "$type")
    for kind, names in _KNOWN_FIELDS.items()
}
_FOLDED: dict[str, str] = {}


def _folded(name: str) -> str:
    found = _FOLDED.get(name)
    if found is None:
        found = _FOLDED.setdefault(name, fold_name(name))
    return found


def _pairs(raw: JsonObject) -> tuple[tuple[str, JsonValue], ...]:
    """Properties in the order Newtonsoft applies them: every property of
    the streamed root, or each distinct name of a ``JObject``."""
    return raw.pairs if isinstance(raw, JsonRootObject) else tuple(raw.items())


def _unwrap_values(value: JsonValue, pointer: str) -> tuple[JsonValue, str]:
    """Altium's unknown-type removal: an object holding
    ``$values`` stands for that value, repeatedly."""
    while isinstance(value, dict) and "$values" in value:
        value = value["$values"]
        pointer = _pointer(pointer, "$values")
    return value, pointer


def _raw_id(raw: JsonObject) -> int | None:
    """The ``id`` of an unmodeled element as Newtonsoft would read it, or
    None when it does not read as an Int32."""
    found = 0
    for key, value in _pairs(raw):
        if not names_match(key, "id") or value is None:
            continue
        try:
            converted = read_as_int32(value)
        except JsonConversionError:
            return None
        found = found if converted in (None, 0) else converted
    return found


class _Obj:
    """One JSON object being read, with typed field access.

    Each field reads as Newtonsoft populates a data class: the properties
    whose name matches it exactly or ignoring case are applied in order, a
    null or a value equal to the type default does not replace an earlier
    value (NullValueHandling and DefaultValueHandling.Ignore), and values
    convert as ``JsonReader.ReadAs*`` converts them. A value Newtonsoft
    cannot convert is reported as a type mismatch.
    """

    __slots__ = (
        "element_id",
        "is_root",
        "kind",
        "pairs",
        "pointer",
        "raw",
        "_by_name",
        "_reader",
    )

    def __init__(
        self,
        reader: _Reader,
        raw: JsonObject,
        pointer: str,
        kind: str,
        element_id: str | None = None,
        pairs: tuple[tuple[str, JsonValue], ...] | None = None,
    ) -> None:
        self._reader = reader
        self.raw = raw
        self.pointer = pointer
        self.kind = kind
        self.element_id = element_id
        self.is_root = isinstance(raw, JsonRootObject)
        self.pairs = _pairs(raw) if pairs is None else pairs
        by_name: dict[str, list[tuple[str, JsonValue]]] = {}
        for key, value in self.pairs:
            by_name.setdefault(fold_name(key), []).append((key, value))
        self._by_name = by_name
        known = _KNOWN_FIELDS[kind]
        folded = _FOLDED_FIELDS[kind]
        for key in dict.fromkeys(key for key, _ in self.pairs):
            if key not in known and (key == "$type" or fold_name(key) not in folded):
                reader.unknown_field(kind, key)

    def candidates(self, name: str) -> list[tuple[str, JsonValue]]:
        """Non-null properties that bind to ``name``, in applied order."""
        return [
            (key, value)
            for key, value in self._by_name.get(_folded(name), ())
            if value is not None
        ]

    def has(self, name: str) -> bool:
        """Whether any property binds to ``name``, null included."""
        return _folded(name) in self._by_name

    def _read[T](
        self,
        name: str,
        convert: Callable[[JsonValue], T | None],
        default: T | None,
        topology: bool,
    ) -> T | None:
        # None when nothing converted; a default value never replaces an
        # earlier one, which leaves the member as the first value set.
        result: T | None = None
        for key, value in self.candidates(name):
            try:
                converted = convert(value)
            except JsonConversionError:
                self._reader.mismatch(self, key, topology=topology)
                continue
            if converted is not None and (result is None or converted != default):
                result = converted
        return result

    def text(self, key: str) -> str | None:
        return self._read(key, read_as_string, None, False)

    def integer(
        self, key: str, *, topology: bool = False, nullable: bool = False
    ) -> int | None:
        """An Int32 value. ``nullable`` marks an ``int?`` member, whose
        default is null rather than 0."""
        streamed = self.is_root

        def convert(value: JsonValue) -> int | None:
            return read_as_int32(value, streamed=streamed)

        return self._read(key, convert, None if nullable else 0, topology)

    def last_integer(self, key: str, *, topology: bool) -> int | None:
        """``KeyValuePairConverter``: the last ``key`` or ``value`` property
        wins, null included."""
        found = [value for _, value in self._by_name.get(_folded(key), ())]
        if not found or found[-1] is None:
            return None
        try:
            return read_as_int32(found[-1])
        except JsonConversionError:
            self._reader.mismatch(self, key, topology=topology)
            return None

    def flag(self, key: str) -> bool:
        return self._read(key, read_as_boolean, False, False) is True

    def enum(self, key: str, names: tuple[str, ...]) -> int | None:
        def convert(value: JsonValue) -> int | None:
            return read_enum(value, names)

        return self._read(key, convert, 0, False)

    def child(self, key: str, kind: str, *, topology: bool = False) -> _Obj | None:
        """An object member. A repeated property populates the object the
        first one created (ObjectCreationHandling.Auto), so their properties
        are applied in order."""
        found: list[tuple[str, JsonObject]] = []
        for name, value in self.candidates(key):
            if isinstance(value, dict):
                found.append((name, value))
            else:
                self._reader.mismatch(self, name, topology=topology)
        if not found:
            return None
        pairs = tuple(pair for _, raw in found for pair in _pairs(raw))
        name, raw = found[0]
        return _Obj(self._reader, raw, _pointer(self.pointer, name), kind, pairs=pairs)

    def array(self, key: str, *, topology: bool = False) -> list[tuple[str, JsonValue]]:
        """An array member; the last non-null array wins. A ``$values``
        wrapper object stands for the array it holds."""
        result: list[tuple[str, JsonValue]] | None = None
        for name, value in self.candidates(key):
            items, base = _unwrap_values(value, _pointer(self.pointer, name))
            if items is None:
                continue
            if not isinstance(items, list):
                # Altium loads the whole MbsDoc empty when an object without
                # $values stands in for an array (probe run
                # 20260928T220438-reader-probes-multiboard-b5); the reader
                # reports it and keeps the rest.
                self._reader.mismatch(self, name, topology=topology)
                continue
            result = [(_pointer(base, index), item) for index, item in enumerate(items)]
        return result or []


@dataclass
class _GraphParts:
    parameters: tuple[MbsParameter, ...] = ()
    modules: tuple[MbsModule, ...] = ()
    power_ports: tuple[MbsPowerPort, ...] = ()
    placeable_components: tuple[MbsPlaceableComponent, ...] = ()
    virtual_modules: tuple[MbsVirtualModule, ...] = ()
    connections: tuple[MbsConnection, ...] = ()
    harness_definitions: tuple[MbsHarnessDefinition, ...] = ()
    conflicts: tuple[MbsConflict, ...] = ()
    pins: dict[str, MbsPin] = field(default_factory=dict)
    unknown_elements: list[MbsUnknownElement] = field(default_factory=list)
    connectivity_complete: bool = True
    pin_entries: dict[str, list[MbsObjectRef]] = field(default_factory=dict)


class _Reader:
    def __init__(
        self,
        document_id: str,
        diagnostics: MultiboardDiagnostics,
        document: str | None,
        index: _IdIndex,
        *,
        pin_map: _PinMap | None = None,
    ) -> None:
        self._document_id = document_id
        self._diagnostics = diagnostics
        self._document = document
        self._index = index
        # Pass 1 has no pin map yet: it registers identities and map rows.
        self._registering = pin_map is None
        self._pin_map = pin_map or _PinMap()
        self.parts = _GraphParts()

    # --- Diagnostics -----------------------------------------------------

    def emit(
        self,
        code: MultiboardDiagnosticCode,
        message: str,
        *,
        severity: MultiboardDiagnosticSeverity | None = None,
        element_id: str | None = None,
        section: str | None = None,
        detail: str | None = None,
    ) -> None:
        self._diagnostics.emit(
            code,
            message,
            severity=_resolve_severity(code, severity),
            document=self._document,
            section=section,
            element_id=element_id,
            detail=detail,
        )

    def unknown_field(self, kind: str, key: str) -> None:
        self._diagnostics.note_unknown_field(kind, key, document=self._document)

    def mismatch(self, obj: _Obj, key: str, *, topology: bool = False) -> None:
        """Report a wrongly typed field; in a topology context the field is
        as lost as a missing one."""
        pointer = _pointer(obj.pointer, key)
        self.emit(
            _Code.FIELD_TYPE_MISMATCH,
            f"{obj.kind} field '{key}' has an unexpected JSON type",
            element_id=obj.element_id,
            section=obj.kind,
            detail=pointer,
        )
        if topology:
            self.parts.connectivity_complete = False

    def missing(self, obj: _Obj, key: str, *, topology: bool) -> None:
        self.emit(
            _Code.MISSING_REQUIRED_FIELD,
            f"{obj.kind} has no '{key}'",
            element_id=obj.element_id,
            section=obj.kind,
            detail=key,
        )
        if topology:
            self.parts.connectivity_complete = False

    # --- Identity --------------------------------------------------------

    def element(self, value: JsonValue, pointer: str, kind: str) -> _Obj | None:
        if isinstance(value, dict):
            return _Obj(self, value, pointer, kind)
        self.emit(
            _Code.FIELD_TYPE_MISMATCH,
            f"{kind} at {pointer} is not a JSON object",
            section=kind,
            detail=pointer,
        )
        return None

    def identify(
        self, obj: _Obj, kind: _Kind, owner: MbsObjectRef | None
    ) -> MbsObjectRef:
        # Newtonsoft omits a zero id (DefaultValueHandling.Ignore).
        object_id = obj.integer("id") or 0
        if owner is None:
            ref = MbsObjectRef(self._document_id, (object_id,))
        else:
            ref = owner.child(object_id)
        if self._registering and kind not in _UNINDEXED_KINDS:
            self._index.register(kind, ref)
        obj.element_id = ref.full_id
        return ref

    def reference(
        self,
        obj: _Obj,
        key: str,
        kind: _Kind,
        *,
        topology: bool,
        nullable: bool = False,
    ) -> MbsObjectRef | None:
        value = obj.integer(key, topology=topology, nullable=nullable)
        if value is None:
            return None
        return self.resolve(obj, key, kind, value, topology=topology)

    def required_child(self, obj: _Obj, key: str, kind: str) -> _Obj | None:
        """A topology object field: absent or null is missing, any other
        non-object is a type mismatch."""
        if not obj.candidates(key):
            self.missing(obj, key, topology=True)
            return None
        return obj.child(key, kind, topology=True)

    def resolve(
        self, obj: _Obj, label: str, kind: _Kind, value: int, *, topology: bool
    ) -> MbsObjectRef | None:
        if self._registering:
            return None
        ref = self._index.resolve(kind, value)
        if ref is None:
            self.emit(
                _Code.DANGLING_REFERENCE,
                f"{obj.kind} '{label}' refers to missing {kind.value} {value}",
                element_id=obj.element_id,
                section=obj.kind,
                detail=label,
            )
            if topology:
                self.parts.connectivity_complete = False
        return ref

    # --- Document --------------------------------------------------------

    def read_document(self, logical: JsonObject) -> _GraphParts:
        # Altium's logical document load order. Conflicts come last so
        # every pin exists when a conflict reads its current value.
        root = _Obj(self, logical, "", "document")
        parts = self.parts
        parts.parameters = self.parameters(root, None)
        parts.modules = self.collect(root, "modules", "module", self.module)
        parts.power_ports = self.collect(
            root, "powerPorts", "power_port", self.power_port
        )
        parts.placeable_components = self.collect(
            root, "placeableComponents", "placeable_component", self.placeable
        )
        parts.virtual_modules = self.collect(
            root, "virtualModules", "virtual_module", self.virtual_module
        )
        parts.connections = tuple(
            connection
            for pointer, value in root.array("connections", topology=True)
            if (connection := self.connection(pointer, value)) is not None
        )
        parts.harness_definitions = self.collect(
            root, "harnessDefinitions", "harness_definition", self.harness_definition
        )
        parts.conflicts = tuple(
            conflict
            for pointer, value in root.array("conflicts")
            if (conflict := self.conflict(pointer, value)) is not None
        )
        return parts

    def collect[T](
        self, obj: _Obj, key: str, shape: str, build: Callable[[_Obj], T]
    ) -> tuple[T, ...]:
        """Build every JSON object of array ``key``; others are reported."""
        result: list[T] = []
        for pointer, value in obj.array(key):
            item = self.element(value, pointer, shape)
            if item is not None:
                result.append(build(item))
        return tuple(result)

    def _opaque_identity(
        self, raw: JsonObject, owner: MbsObjectRef | None
    ) -> str | None:
        """Full id of an unmodeled element. It is not registered: Altium drops
        unknown variants before its id index sees them."""
        object_id = _raw_id(raw)
        if object_id is None:
            return None
        if owner is None:
            return MbsObjectRef(self._document_id, (object_id,)).full_id
        return owner.child(object_id).full_id

    # --- Non-topology root collections -----------------------------------

    def power_port(self, item: _Obj) -> MbsPowerPort:
        return MbsPowerPort(self.identify(item, _Kind.POWER_PORT, None), item.pointer)

    def owned(
        self, item: _Obj, ref: MbsObjectRef
    ) -> tuple[tuple[MbsComponent, ...], tuple[MbsEntry, ...], list[_MapRow]]:
        """Components, module entries, and map rows of an entry owner."""
        rows = self.entry_pin_map(item, ref, topology=False)
        components = self.components(item, ref)
        entries = self.entries(item, ref, connection_entries=False)
        return components, entries, rows

    def virtual_module(self, item: _Obj) -> MbsVirtualModule:
        ref = self.identify(item, _Kind.VIRTUAL_MODULE, None)
        components, entries, rows = self.owned(item, ref)
        return MbsVirtualModule(
            ref=ref,
            designator=item.text("designator"),
            title=item.text("title"),
            components=components,
            entries=entries,
            parameters=self.parameters(item, ref),
            entry_pin_map=_map_pairs(rows),
            json_pointer=item.pointer,
        )

    def placeable(self, item: _Obj) -> MbsPlaceableComponent:
        ref = self.identify(item, _Kind.PLACEABLE_COMPONENT, None)
        components, entries, rows = self.owned(item, ref)
        return MbsPlaceableComponent(
            ref=ref,
            designator=item.text("designator"),
            comment=item.text("comment"),
            source=self.source(item),
            components=components,
            entries=entries,
            parameters=self.parameters(item, ref),
            entry_pin_map=_map_pairs(rows),
            json_pointer=item.pointer,
        )

    def functional_block(self, item: _Obj, owner: MbsObjectRef) -> MbsFunctionalBlock:
        ref = self.identify(item, _Kind.FUNCTIONAL_BLOCK, owner)
        return MbsFunctionalBlock(
            ref=ref,
            designator=item.text("designator"),
            title=item.text("title"),
            source=item.text("source"),
            parameters=self.parameters(item, ref),
            json_pointer=item.pointer,
        )

    # --- Harness definitions ---------------------------------------------

    def harness_definition(self, item: _Obj) -> MbsHarnessDefinition:
        ref = self.identify(item, _Kind.HARNESS_DEFINITION, None)
        return MbsHarnessDefinition(
            ref=ref,
            source=self.source(item),
            component_definitions=self.collect(
                item,
                "componentDefinitions",
                "component_definition",
                lambda child: self.component_definition(child, ref),
            ),
            entry_definitions=self.collect(
                item,
                "entryDefinitions",
                "entry_definition",
                lambda child: self.entry_definition(child, ref),
            ),
            connection_entries_connection_definitions=self.collect(
                item,
                "connectionEntriesConnectionDefinitions",
                "connection_entries_connection_definition",
                lambda child: self.link_definition(child, ref),
            ),
            json_pointer=item.pointer,
        )

    def component_definition(
        self, item: _Obj, owner: MbsObjectRef
    ) -> MbsComponentDefinition:
        return MbsComponentDefinition(
            ref=self.identify(item, _Kind.COMPONENT_DEFINITION, owner),
            entry_definition_id=item.integer("entryDefinitionId") or 0,
            termination_type=item.enum("terminationType", _TERMINATION_TYPE_NAMES) or 0,
            is_managed=item.flag("isManaged"),
            design_item_id=item.text("designItemId"),
            source_library_name=item.text("sourceLibraryName"),
            database_table_name=item.text("databaseTableName"),
            vault_guid=item.text("vaultGUID"),
            item_guid=item.text("itemGUID"),
            comment=item.text("comment"),
            matched_harness_id=item.text("matchedHarnessId"),
            json_pointer=item.pointer,
        )

    def entry_definition(self, item: _Obj, owner: MbsObjectRef) -> MbsEntryDefinition:
        return MbsEntryDefinition(
            ref=self.identify(item, _Kind.ENTRY_DEFINITION, owner),
            order=item.integer("order") or 0,
            termination_type=item.enum("terminationType", _TERMINATION_TYPE_NAMES) or 0,
            entry_type=_enum_or_int(
                MbsEntryType, item.enum("entryType", _ENTRY_TYPE_NAMES) or 0
            ),
            designator=item.text("designator"),
            display_designator=item.text("displayDesignator"),
            matched_harness_id=item.text("matchedHarnessId"),
            json_pointer=item.pointer,
        )

    def link_definition(
        self, item: _Obj, owner: MbsObjectRef
    ) -> MbsConnectionEntriesConnectionDefinition:
        ref = self.identify(item, _Kind.CONNECTION_ENTRIES_CONNECTION_DEFINITION, owner)
        first = self.strings(item, "connections1")
        second = self.strings(item, "connections2")
        # Altium zips the two lists only when both are stored.
        pairs = tuple(zip(first, second, strict=False)) if first and second else ()
        return MbsConnectionEntriesConnectionDefinition(
            ref=ref,
            order=item.integer("order") or 0,
            entry1=item.integer("entry1") or 0,
            entry2=item.integer("entry2") or 0,
            connections=pairs,
            json_pointer=item.pointer,
        )

    def strings(self, item: _Obj, key: str) -> list[str]:
        """String array ``key``: numbers and booleans read as text
        (``JsonReader.ReadAsString``); a null, container, or ``undefined``
        element is a type mismatch."""
        result: list[str] = []
        for pointer, value in item.array(key):
            text = _element_text(value)
            if text is None:
                self.element_mismatch(item, pointer)
            else:
                result.append(text)
        return result

    def element_mismatch(self, item: _Obj, pointer: str) -> None:
        self.emit(
            _Code.FIELD_TYPE_MISMATCH,
            f"{item.kind} array element at {pointer} has an unexpected JSON type",
            element_id=item.element_id,
            section=item.kind,
            detail=pointer,
        )

    # --- Conflicts -------------------------------------------------------

    def conflict(self, pointer: str, value: JsonValue) -> MbsConflict | None:
        if not isinstance(value, dict):
            self.element(value, pointer, "conflict")
            return None
        token = value.get("$type")
        kind = _CONFLICT_TYPES.get(token) if isinstance(token, str) else None
        if kind is None:
            native = token if isinstance(token, str) else _CONFLICT_FALLBACK_TOKEN
            self.keep_unknown(value, pointer, native)
            return None
        item = _Obj(self, value, pointer, "conflict_pin_net_name")
        ref = self.identify(item, _Kind.CONFLICT, None)
        target = self.conflict_object(item)
        return MbsConflict(
            ref=ref,
            kind=kind,
            native_type=str(token),
            is_resolved=item.flag("isResolved"),
            object=target,
            related_objects=self.related_objects(item),
            old_value=item.text("oldValue"),
            current_value=self.current_value(target),
            json_pointer=pointer,
        )

    def keep_unknown(self, value: JsonObject, pointer: str, native: str) -> None:
        """Keep an unregistered conflict variant; conflicts carry no topology."""
        element_id = self._opaque_identity(value, None)
        self.emit(
            _Code.UNKNOWN_TYPE,
            f"{native} at {pointer} is not modeled in this release",
            severity=_Sev.WARNING,
            element_id=element_id,
            section="conflicts",
            detail=native,
        )
        self.parts.unknown_elements.append(MbsUnknownElement(native, pointer, value))

    def conflict_object(self, item: _Obj) -> MbsKindRef | None:
        value = item.integer("object")
        if value is not None:
            return self.resolve_any(item, "object", value)
        if not item.has("object"):
            self.missing(item, "object", topology=False)
        return None

    def related_objects(self, item: _Obj) -> tuple[MbsKindRef, ...]:
        result: list[MbsKindRef] = []
        for pointer, value in item.array("relatedObjects"):
            number = _element_int32(value)
            if number is None:
                self.element_mismatch(item, pointer)
                continue
            found = self.resolve_any(item, "relatedObjects", number)
            if found is not None:
                result.append(found)
        return tuple(result)

    def resolve_any(self, obj: _Obj, label: str, value: int) -> MbsKindRef | None:
        if self._registering:
            return None
        for kind in _CONFLICT_TARGET_ORDER:
            ref = self._index.resolve(kind, value)
            if ref is not None:
                return MbsKindRef(kind, ref)
        self.emit(
            _Code.DANGLING_REFERENCE,
            f"{obj.kind} '{label}' refers to missing object {value}",
            element_id=obj.element_id,
            section=obj.kind,
            detail=label,
        )
        return None

    def current_value(self, target: MbsKindRef | None) -> str | None:
        if target is None or target.kind is not _Kind.PIN:
            return None
        pin = self.parts.pins.get(target.ref.full_id)
        return None if pin is None else pin.external_net_name

    # --- Shared shapes ---------------------------------------------------

    def parameters(
        self, obj: _Obj, owner: MbsObjectRef | None
    ) -> tuple[MbsParameter, ...]:
        result: list[MbsParameter] = []
        for pointer, value in obj.array("parameters"):
            item = self.element(value, pointer, "parameter")
            if item is None:
                continue
            ref = self.identify(item, _Kind.PARAMETER, owner)
            name = item.text("name") or ""
            result.append(MbsParameter(ref, name, item.text("value"), pointer))
        return tuple(result)

    def source(self, obj: _Obj) -> MbsExternalSource | None:
        item = obj.child("source", "external_source")
        if item is None:
            return None
        source_type = item.enum("sourceType", _SOURCE_TYPE_NAMES) or 0
        return MbsExternalSource(
            json_pointer=item.pointer,
            source_type=_enum_or_int(MbsSourceType, source_type),
            source_project=item.text("sourceProject"),
            project_guid=item.text("projectGuid"),
            project_name=item.text("projectName"),
            revision_guid=item.text("revisionGuid"),
            revision_name=item.text("revisionName"),
            board_file_name=item.text("boardFileName"),
        )

    def components(self, obj: _Obj, owner: MbsObjectRef) -> tuple[MbsComponent, ...]:
        result: list[MbsComponent] = []
        for pointer, value in obj.array("components"):
            item = self.element(value, pointer, "component")
            if item is None:
                continue
            ref = self.identify(item, _Kind.COMPONENT, owner)
            result.append(
                MbsComponent(
                    ref=ref,
                    designator=item.text("designator"),
                    comment=item.text("comment"),
                    order=item.integer("order") or 0,
                    pins=self.pins(item, ref),
                    parameters=self.parameters(item, ref),
                    json_pointer=pointer,
                )
            )
        return tuple(result)

    def pins(self, obj: _Obj, owner: MbsObjectRef) -> tuple[MbsPin, ...]:
        result: list[MbsPin] = []
        for pointer, value in obj.array("pins"):
            item = self.element(value, pointer, "pin")
            if item is None:
                continue
            ref = self.identify(item, _Kind.PIN, owner)
            pin = MbsPin(
                ref=ref,
                pin_id=item.text("pinId"),
                name=item.text("name"),
                number=item.text("number"),
                parameters=self.parameters(item, ref),
                json_pointer=pointer,
            )
            self.parts.pins.setdefault(ref.full_id, pin)
            result.append(pin)
        return tuple(result)

    def entry_pin_map(
        self, obj: _Obj, owner: MbsObjectRef, *, topology: bool
    ) -> list[_MapRow]:
        """Rows of ``obj``'s map; they resolve among ``owner``'s own pins and
        entries only, as Altium's owners build their lookup dictionaries."""
        holder = obj.child("entryPinMap", "entry_pin_map", topology=topology)
        if holder is None:
            return []
        holder.element_id = obj.element_id
        rows: list[_MapRow] = []
        for pointer, value in holder.array("map", topology=topology):
            row = self.map_row(holder, owner, pointer, value, topology=topology)
            if row is not None:
                rows.append(row)
        return rows

    def map_row(
        self,
        holder: _Obj,
        owner: MbsObjectRef,
        pointer: str,
        value: JsonValue,
        *,
        topology: bool,
    ) -> _MapRow | None:
        item = self.element(value, pointer, "entry_pin_map_row")
        if item is None:
            return None
        item.element_id = holder.element_id
        # KeyValuePairConverter reads "Key" and "Value" ignoring case; the
        # last of each wins, and a null one fails the load in Altium.
        pin_id = item.last_integer("key", topology=topology)
        entry_id = item.last_integer("value", topology=topology)
        if pin_id is None or entry_id is None:
            key = "key" if pin_id is None else "value"
            if not item.candidates(key):
                self.missing(item, key, topology=topology)
            return None
        if self._registering:
            self._index.rows.append(_RawRow(owner, pin_id, entry_id))
            return _MapRow(pin_id, entry_id, None, None)
        return self.resolved_row(item, owner, (pin_id, entry_id), topology)

    def resolved_row(
        self, item: _Obj, owner: MbsObjectRef, ids: tuple[int, int], topology: bool
    ) -> _MapRow:
        pin, entry = self._index.row_refs(owner, *ids)
        for label, kind, found, value in (
            ("entryPinMap.key", _Kind.PIN, pin, ids[0]),
            ("entryPinMap.value", _Kind.ENTRY, entry, ids[1]),
        ):
            if found is None:
                self.dangling(item, label, f"{kind.value} {value} of this owner")
                if topology:
                    self.parts.connectivity_complete = False
        if pin is not None and entry is not None:
            self.parts.pin_entries.setdefault(pin.full_id, []).append(entry)
        return _MapRow(ids[0], ids[1], pin, entry)

    def dangling(self, obj: _Obj, label: str, target: str) -> None:
        self.emit(
            _Code.DANGLING_REFERENCE,
            f"{obj.kind} '{label}' refers to missing {target}",
            element_id=obj.element_id,
            section=obj.kind,
            detail=label,
        )

    def entries(
        self,
        obj: _Obj,
        owner: MbsObjectRef,
        *,
        connection_entries: bool,
    ) -> tuple[MbsEntry, ...]:
        kind = "connection_entry" if connection_entries else "module_entry"
        result: list[MbsEntry] = []
        for pointer, value in obj.array("entries"):
            item = self.element(value, pointer, kind)
            if item is not None:
                result.append(self.entry(item, owner, connection_entries))
        return tuple(result)

    def entry(
        self,
        item: _Obj,
        owner: MbsObjectRef,
        connection_entry: bool,
    ) -> MbsEntry:
        ref = self.identify(item, _Kind.ENTRY, owner)
        return MbsEntry(
            ref=ref,
            defined_designator=item.text("definedDesignator"),
            calculated_designator=item.text("calculatedDesignator"),
            entry_type=_enum_or_int(
                MbsEntryType, item.enum("entryType", _ENTRY_TYPE_NAMES) or 0
            ),
            is_system=item.flag("isSystem"),
            logical_connection=self.reference(
                item,
                "logicalConnection",
                _Kind.CONNECTION,
                topology=False,
                nullable=True,
            ),
            linked_component=self.linked_component(item, owner),
            parameters=self.parameters(item, ref),
            pins=self._pin_map.pins_of(ref),
            json_pointer=item.pointer,
            is_connection_entry=connection_entry,
            is_inter_connection=item.flag("isInterConnection"),
            termination_type=item.enum("terminationType", _TERMINATION_TYPE_NAMES),
        )

    def linked_component(self, item: _Obj, owner: MbsObjectRef) -> MbsObjectRef | None:
        # A module entry looks linkedComponent up among the owner's own
        # components only.
        value = item.integer("linkedComponent", nullable=True)
        if value is None or self._registering:
            return None
        found = self._index.resolve_owned(_Kind.COMPONENT, owner, value)
        if found is None:
            self.dangling(item, "linkedComponent", f"component {value}")
        return found

    # --- Modules ---------------------------------------------------------

    def module(self, item: _Obj) -> MbsModule:
        ref = self.identify(item, _Kind.MODULE, None)
        rows = self.entry_pin_map(item, ref, topology=False)
        return MbsModule(
            ref=ref,
            designator=item.text("designator"),
            title=item.text("title"),
            is_system=item.flag("isSystem"),
            source=self.source(item),
            components=self.components(item, ref),
            entries=self.entries(item, ref, connection_entries=False),
            parameters=self.parameters(item, ref),
            entry_pin_map=_map_pairs(rows),
            functional_blocks=self.collect(
                item,
                "functionalBlocks",
                "functional_block",
                lambda child: self.functional_block(child, ref),
            ),
            json_pointer=item.pointer,
        )

    # --- Connections -----------------------------------------------------

    def keep_topology(
        self, value: JsonObject, pointer: str, kind: _Kind, owner: MbsObjectRef | None
    ) -> MbsUnknownElement:
        """Keep an unmodeled topology-bearing element and mark topology open."""
        token = value.get("$type")
        native = token if isinstance(token, str) else None
        element_id = self._opaque_identity(value, owner)
        if native is None:
            self.emit(
                _Code.MISSING_REQUIRED_FIELD,
                f"{kind.value} at {pointer} has no '$type'",
                element_id=element_id,
                section=kind.value,
                detail="$type",
            )
        else:
            self.emit(
                _Code.UNKNOWN_TYPE,
                f"{native} at {pointer} is not modeled; connectivity is incomplete",
                severity=_Sev.ERROR,
                element_id=element_id,
                section=kind.value,
                detail=native,
            )
        self.parts.connectivity_complete = False
        unknown = MbsUnknownElement(native, pointer, value, topology_bearing=True)
        self.parts.unknown_elements.append(unknown)
        return unknown

    def connection(self, pointer: str, value: JsonValue) -> MbsConnection | None:
        if not isinstance(value, dict):
            self.element(value, pointer, "connection")
            self.parts.connectivity_complete = False
            return None
        token = value.get("$type")
        spec = _CONNECTION_TYPES.get(token) if isinstance(token, str) else None
        if spec is None:
            self.keep_topology(value, pointer, _Kind.CONNECTION, None)
            return None
        item = _Obj(self, value, pointer, f"{spec.kind.value}_connection")
        ref = self.identify(item, _Kind.CONNECTION, None)
        if spec.compound:
            return self.compound_connection(item, ref, spec.kind)
        return self.simple_connection(item, ref, spec.kind)

    def simple_connection(
        self, item: _Obj, ref: MbsObjectRef, kind: MbsConnectionKind
    ) -> MbsConnection:
        # Altium's simple connection load sets the link only when
        # entriesConnection is present, so a connection without one is
        # complete.
        links: tuple[MbsEntriesConnection, ...] = ()
        link = item.child("entriesConnection", "entries_connection", topology=True)
        if link is not None:
            links = (self.entries_connection(link, ref),)
        return MbsConnection(
            ref=ref,
            designator=item.text("designator"),
            kind=kind,
            native_type=str(item.raw["$type"]),
            parameters=self.parameters(item, ref),
            entries_connections=links,
            json_pointer=item.pointer,
        )

    def compound_connection(
        self, item: _Obj, ref: MbsObjectRef, kind: MbsConnectionKind
    ) -> MbsConnection:
        rows = self.entry_pin_map(item, ref, topology=True)
        return MbsConnection(
            ref=ref,
            designator=item.text("designator"),
            kind=kind,
            native_type=str(item.raw["$type"]),
            parameters=self.parameters(item, ref),
            entries_connections=self.links(item, "entriesConnections", ref),
            json_pointer=item.pointer,
            source=self.source(item),
            components=self.components(item, ref),
            entries=self.entries(item, ref, connection_entries=True),
            entry_pin_map=_map_pairs(rows),
            connection_entries_connections=self.links(
                item, "connectionEntriesConnections", ref
            ),
            inter_connected_entries_connections=self.links(
                item, "interConnectedEntriesConnections", ref
            ),
        )

    def links(
        self, item: _Obj, key: str, owner: MbsObjectRef
    ) -> tuple[MbsEntriesConnection, ...]:
        result: list[MbsEntriesConnection] = []
        for pointer, value in item.array(key, topology=True):
            if isinstance(value, dict):
                link = _Obj(self, value, pointer, "entries_connection")
                result.append(self.entries_connection(link, owner))
            else:
                self.element(value, pointer, "entries_connection")
                self.parts.connectivity_complete = False
        return tuple(result)

    def entries_connection(
        self, item: _Obj, owner: MbsObjectRef
    ) -> MbsEntriesConnection:
        ref = self.identify(item, _Kind.ENTRIES_CONNECTION, owner)
        ends: list[MbsObjectRef | None] = []
        for key in ("entry1", "entry2"):
            if not item.candidates(key):
                self.missing(item, key, topology=True)
            ends.append(self.reference(item, key, _Kind.ENTRY, topology=True))
        scope = self.link_scope(ends)
        physical: list[MbsPhysicalConnection] = []
        unknown: list[MbsUnknownElement] = []
        for child_pointer, value in item.array("physicalConnections", topology=True):
            read = self.physical(child_pointer, value, ref, ends, scope)
            if isinstance(read, MbsPhysicalConnection):
                physical.append(read)
            elif read is not None:
                unknown.append(read)
        return MbsEntriesConnection(
            ref, ends[0], ends[1], tuple(physical), tuple(unknown), item.pointer
        )

    def link_scope(self, ends: list[MbsObjectRef | None]) -> _LinkScope:
        """An entries connection resolves link pins among the pins mapped
        to its two entries only."""
        first, second = ends
        if first is None or second is None:
            return _LinkScope()
        by_id: dict[int, MbsObjectRef] = {}
        for pin in (*self._pin_map.pins_of(first), *self._pin_map.pins_of(second)):
            by_id.setdefault(pin.id, pin)
        return _LinkScope(closed=True, by_id=by_id)

    def physical(
        self,
        pointer: str,
        value: JsonValue,
        owner: MbsObjectRef,
        ends: list[MbsObjectRef | None],
        scope: _LinkScope,
    ) -> MbsPhysicalConnection | MbsUnknownElement | None:
        if not isinstance(value, dict):
            self.element(value, pointer, "physical_connection")
            self.parts.connectivity_complete = False
            return None
        token = value.get("$type")
        kind = _PHYSICAL_TYPES.get(token) if isinstance(token, str) else None
        if kind is None:
            return self.keep_topology(value, pointer, _Kind.PHYSICAL_CONNECTION, owner)
        item = _Obj(self, value, pointer, "physical_connection")
        ref = self.identify(item, _Kind.PHYSICAL_CONNECTION, owner)
        return MbsPhysicalConnection(
            ref=ref,
            designator=item.text("designator"),
            kind=kind,
            native_type=str(token),
            pin_pair=self.pin_pair(item, ref, scope),
            parameters=self.parameters(item, ref),
            entry1=ends[0],
            entry2=ends[1],
            json_pointer=pointer,
        )

    def pin_pair(
        self, obj: _Obj, owner: MbsObjectRef, scope: _LinkScope
    ) -> MbsPinPair | None:
        item = self.required_child(obj, "pinPair", "pin_pair")
        if item is None:
            return None
        ref = self.identify(item, _Kind.PIN_PAIR, owner)
        pin1, no_pin1, source1 = self.pair_pin(item, "pin1", scope)
        pin2, no_pin2, source2 = self.pair_pin(item, "pin2", scope)
        return MbsPinPair(
            ref=ref,
            pin1=pin1,
            pin2=pin2,
            defined_name=item.text("definedName"),
            parameters=self.parameters(item, ref),
            json_pointer=item.pointer,
            pin1_is_no_pin=no_pin1,
            pin2_is_no_pin=no_pin2,
            pin1_source_id=source1,
            pin2_source_id=source2,
        )

    def pair_pin(
        self, item: _Obj, key: str, scope: _LinkScope
    ) -> tuple[MbsObjectRef | None, bool, int | None]:
        """The pin of one side and whether it is the ``NoPin`` sentinel. An
        absent side is a null pin, which Altium allows."""
        value = item.integer(key, topology=True, nullable=True)
        if value is None:
            return None, False, None
        if value == MBS_NO_PIN_ID:
            return None, True, value
        if self._registering or not scope.closed:
            return (
                self.resolve(item, key, _Kind.PIN, value, topology=True),
                False,
                value,
            )
        return self.scoped_pin(item, key, value, scope), False, value

    def scoped_pin(
        self, item: _Obj, key: str, value: int, scope: _LinkScope
    ) -> MbsObjectRef | None:
        pin = scope.by_id.get(value)
        if pin is not None:
            return pin
        # Altium's lookup throws KeyNotFoundException and refuses the file.
        exists = self._index.resolve(_Kind.PIN, value) is not None
        where = "exists but is not" if exists else "is not a pin"
        self.dangling(
            item, key, f"pin {value}, which {where} mapped to an entry of its link"
        )
        self.parts.connectivity_complete = False
        return None


def _element_text(value: JsonValue) -> str | None:
    try:
        return read_as_string(value)
    except JsonConversionError:
        return None


def _element_int32(value: JsonValue) -> int | None:
    """An Int32 array element (``JsonReader.ReadAsInt32``); None when it is
    null or does not convert."""
    try:
        return read_as_int32(value)
    except JsonConversionError:
        return None


def _map_pairs(rows: list[_MapRow]) -> tuple[tuple[int, int], ...]:
    return tuple((row.pin_id, row.entry_id) for row in rows)


def _enum_or_int[E: (MbsSourceType, MbsEntryType)](
    enum_type: type[E], value: int
) -> E | int:
    try:
        return enum_type(value)
    except ValueError:
        return value


class MbsLogicalGraph:
    """The read logical graph with its lookup indexes."""

    def __init__(
        self,
        document_id: str,
        parts: _GraphParts,
        pin_map: _PinMap | None = None,
    ) -> None:
        self.document_id = document_id
        self.parameters = parts.parameters
        self.modules = parts.modules
        self.connections = parts.connections
        self.conflicts = parts.conflicts
        self.power_ports = parts.power_ports
        self.virtual_modules = parts.virtual_modules
        self.placeable_components = parts.placeable_components
        self.harness_definitions = parts.harness_definitions
        self.unknown_elements = tuple(parts.unknown_elements)
        self.connectivity_complete = parts.connectivity_complete
        self.modules_by_id = {module.ref.full_id: module for module in self.modules}
        self.connections_by_id: dict[str, MbsConnection] = {}
        self.components: dict[str, MbsComponent] = {}
        self.pins: dict[str, MbsPin] = {}
        self.entries: dict[str, MbsEntry] = {}
        self.pin_pairs: dict[str, MbsPinPair] = {}
        self.mates: dict[str, list[MbsObjectRef]] = {}
        self.entry_mates: dict[str, list[MbsObjectRef]] = {}
        self.pin_entry = dict((pin_map or _PinMap()).entry_of)
        for owner in (*self.modules, *self.virtual_modules, *self.placeable_components):
            self._index_owner(owner.components, owner.entries)
        for connection in self.connections:
            self.connections_by_id.setdefault(connection.ref.full_id, connection)
            self._index_owner(connection.components, connection.entries)
            for link in connection.all_entries_connections:
                self._index_link(link)

    @classmethod
    def empty(cls, document_id: str) -> MbsLogicalGraph:
        """A graph for a document whose ``logical.json`` could not be read."""
        return cls(document_id, _GraphParts(connectivity_complete=False))

    def _index_owner(
        self, components: tuple[MbsComponent, ...], entries: tuple[MbsEntry, ...]
    ) -> None:
        for component in components:
            self.components.setdefault(component.ref.full_id, component)
            for pin in component.pins:
                self.pins.setdefault(pin.ref.full_id, pin)
        for entry in entries:
            self.entries.setdefault(entry.ref.full_id, entry)

    def _index_link(self, link: MbsEntriesConnection) -> None:
        if link.entry1 is not None and link.entry2 is not None:
            self.entry_mates.setdefault(link.entry1.full_id, []).append(link.entry2)
            self.entry_mates.setdefault(link.entry2.full_id, []).append(link.entry1)
        for physical in link.physical_connections:
            pair = physical.pin_pair
            if pair is None:
                continue
            self.pin_pairs.setdefault(pair.ref.full_id, pair)
            if pair.pin1 is not None and pair.pin2 is not None:
                self.mates.setdefault(pair.pin1.full_id, []).append(pair.pin2)
                self.mates.setdefault(pair.pin2.full_id, []).append(pair.pin1)


def _unique_id_values(logical: JsonObject) -> list[JsonValue]:
    return [value for key, value in _pairs(logical) if names_match(key, "uniqueId")]


def logical_unique_id(logical: JsonObject | None) -> str | None:
    """The logical document's unique id: the last non-null ``uniqueId`` in
    any case, as text; None when absent or empty.

    The root is streamed, so a number there is its literal text and a
    boolean ``true`` or ``false`` (the JSON reader reads them as text).
    """
    found: str | None = None
    for value in _unique_id_values(logical or {}):
        if isinstance(value, str):
            found = value
    return found or None


def _document_id(logical: JsonObject, fallback: str) -> str:
    return logical_unique_id(logical) or fallback


def _check_unique_id(reader: _Reader, logical: JsonObject, fallback: str) -> None:
    values = _unique_id_values(logical)
    if any(value is not None and not isinstance(value, str) for value in values):
        reader.emit(
            _Code.FIELD_TYPE_MISMATCH,
            "logical.json uniqueId is not a string",
            section="document",
            detail="/uniqueId",
        )
    if logical_unique_id(logical) is not None:
        return
    reader.emit(
        _Code.UNIQUE_ID_MISSING,
        f"logical.json has no uniqueId; ids are scoped by '{fallback}'",
        section="document",
        detail="uniqueId",
    )


def _check_identities(reader: _Reader, index: _IdIndex) -> None:
    """Report ids Altium's flat id index would reject or tolerate.

    Altium's object registration throws on any repeated id
    unless exactly one side is a pin pair (its duplicate-id fix), so every
    same-kind repeat and every id shared by two kinds other than a pin pair
    leaves connectivity incomplete.
    """
    for kind, ref in index.collisions():
        reader.emit(
            _Code.ID_COLLISION_SAME_KIND,
            f"{kind.value} id {ref.id} is used by more than one {kind.value}",
            element_id=ref.full_id,
            section=kind.value,
            detail=str(ref.id),
        )
        reader.parts.connectivity_complete = False
    for object_id, kinds in index.shared_ids():
        _check_shared_id(reader, object_id, kinds)


def _check_shared_id(reader: _Reader, object_id: int, kinds: list[_Kind]) -> None:
    names = ", ".join(kind.value for kind in kinds)
    if sum(kind is not _Kind.PIN_PAIR for kind in kinds) > 1:
        reader.emit(
            _Code.ID_COLLISION_CROSS_KIND,
            f"id {object_id} is shared by kinds {names}; Altium refuses a "
            "document where two objects other than a pin pair share an id",
            section=names,
            detail=str(object_id),
        )
        reader.parts.connectivity_complete = False
        return
    reader.emit(
        _Code.ID_SHARED_ACROSS_KINDS,
        f"id {object_id} is shared by kinds {names}; Altium keeps the object "
        "that is not a pin pair, and references resolve by kind",
        section=names,
        detail=str(object_id),
    )


def _check_pin_entries(reader: _Reader, parts: _GraphParts) -> None:
    for pin, entries in parts.pin_entries.items():
        distinct = len({entry.full_id for entry in entries})
        if distinct > 1:
            reader.emit(
                _Code.PIN_MAPPED_TO_MULTIPLE_ENTRIES,
                f"pin {pin} is mapped to {distinct} entries; the last row "
                f"wins ({entries[-1].full_id})",
                element_id=pin,
                section="entry_pin_map",
            )


def _side_mismatch(
    link: MbsEntriesConnection, pair: MbsPinPair, pin_entry: dict[str, MbsObjectRef]
) -> bool:
    for pin, entry in ((pair.pin1, link.entry1), (pair.pin2, link.entry2)):
        if pin is None or entry is None:
            continue
        mapped = pin_entry.get(pin.full_id)
        if mapped is not None and mapped != entry:
            return True
    return False


def _check_pin_pair_sides(reader: _Reader, graph: MbsLogicalGraph) -> None:
    for connection in graph.connections:
        for link in connection.all_entries_connections:
            for physical in link.physical_connections:
                pair = physical.pin_pair
                if pair is not None and _side_mismatch(link, pair, graph.pin_entry):
                    reader.emit(
                        _Code.PIN_PAIR_SIDE_MISMATCH,
                        "pin1 is not on the entry1 side or pin2 is not on the "
                        "entry2 side",
                        element_id=pair.ref.full_id,
                        section="pin_pair",
                    )


def read_logical_graph(
    logical: JsonObject | None,
    diagnostics: MultiboardDiagnostics,
    *,
    document: str | None = None,
) -> MbsLogicalGraph:
    """Read the logical graph, reporting problems into ``diagnostics``.

    ``document`` names the document on diagnostics and is the identity
    fallback when ``logical.json`` has no ``uniqueId``.
    """
    fallback = document or ""
    if logical is None:
        return MbsLogicalGraph.empty(fallback)
    document_id = _document_id(logical, fallback)
    index = _IdIndex()
    # Pass 1 only registers identities and map rows; its diagnostics are
    # discarded because pass 2 walks the same elements and reports them once.
    _Reader(document_id, MultiboardDiagnostics(), document, index).read_document(
        logical
    )
    pin_map = _PinMap.from_index(index)
    reader = _Reader(document_id, diagnostics, document, index, pin_map=pin_map)
    _check_unique_id(reader, logical, fallback)
    parts = reader.read_document(logical)
    _check_identities(reader, index)
    _check_pin_entries(reader, parts)
    graph = MbsLogicalGraph(document_id, parts, pin_map)
    _check_pin_pair_sides(reader, graph)
    return graph


__all__ = ("MbsLogicalGraph", "logical_unique_id", "read_logical_graph")
