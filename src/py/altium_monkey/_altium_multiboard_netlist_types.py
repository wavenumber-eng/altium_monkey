"""Value types of the multi-board system netlist."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ._altium_mbsdoc_graph import MbsObjectRef


class MbsLinkKind(StrEnum):
    """Physical kind of one link, from the physical connection ``$type``."""

    PIN_TO_PIN = "pin_to_pin"
    WIRE = "wire"
    INTERNAL = "internal"
    UNKNOWN = "unknown"


class MbsLinkNameOrigin(StrEnum):
    """Whether a link's effective name is user-defined or derived."""

    DEFINED = "defined"
    DERIVED = "derived"


@dataclass(frozen=True)
class MbsLink:
    """One per-link system net, as Altium compiles it (one per pin pair).

    Attributes:
        ref: The pin pair (Altium's per-link net object).
        physical_connection_ref: The physical connection holding the pair.
        link_group_ref: The logical connection that owns the link.
        kind: Physical kind.
        endpoints: Pins in persisted ``pin1``, ``pin2`` order.
        defined_name: User-defined name, or None.
        derived_name: Distinct non-empty resolved endpoint names in endpoint
            order joined with ``/``, or None when there are none.
        effective_name: ``defined_name`` when set, else ``derived_name``;
            the only name Altium reports for the link.
        name_origin: Where ``effective_name`` came from.
    """

    ref: MbsObjectRef
    physical_connection_ref: MbsObjectRef
    link_group_ref: MbsObjectRef
    kind: MbsLinkKind
    endpoints: tuple[MbsObjectRef, ...]
    defined_name: str | None
    derived_name: str | None
    effective_name: str | None
    name_origin: MbsLinkNameOrigin


@dataclass(frozen=True)
class MbsEntryMapping:
    """Mapped and total pin counts of one entry of a logical connection."""

    entry_ref: MbsObjectRef
    mapped_pin_count: int
    total_pin_count: int


@dataclass(frozen=True)
class MbsLinkGroupMapping:
    """Pin counts per entry of one logical connection; no derived state."""

    link_group_ref: MbsObjectRef
    entries: tuple[MbsEntryMapping, ...]


@dataclass(frozen=True)
class MbsTerminal:
    """One system connector pin.

    Attributes:
        ref: The pin.
        owner_ref: The module, virtual module, placeable component, or
            connection that owns the pin's component.
        entry_ref: The pin's entry (last ``entryPinMap`` row), or None.
        pin_number: Pin number, or None.
        pin_name: Pin name, or None.
        snapshot_name: Persisted ``ExternalNetName``, or None.
        resolved_snapshot_name: ``ExternalNetName`` as Altium resolves it at
            runtime (through a harness far end when there is one), or None.
        links: The links this pin is an endpoint of, in link order.
        child_join: The compiled child pin behind a module terminal, or None
            for a pin that is not on a module.
    """

    ref: MbsObjectRef
    owner_ref: MbsObjectRef
    entry_ref: MbsObjectRef | None
    pin_number: str | None
    pin_name: str | None
    snapshot_name: str | None
    resolved_snapshot_name: str | None
    links: tuple[MbsObjectRef, ...]
    child_join: MbsChildJoin | None = None


class MbsChildJoinStatus(StrEnum):
    """Whether a terminal joined a pin of its compiled child project."""

    EXACT = "exact"
    UNRESOLVED = "unresolved"


class MbsChildJoinReason(StrEnum):
    """Why a terminal has no child pin."""

    MODULE_UNRESOLVED = "module_unresolved"
    CHILD_COMPILE_FAILED = "child_compile_failed"
    COMPONENT_NOT_FOUND = "component_not_found"
    PIN_NOT_FOUND = "pin_not_found"


@dataclass(frozen=True)
class MbsChildJoin:
    """The compiled child pin behind one module terminal.

    The join is exact only: the system component ``SourceId`` equals the
    ``DM_UniqueId`` of a child component marked ``System=Connector``, and the
    system pin ``SourceId`` equals the child pin ``UniqueIdName``,
    case-sensitive, with no name or pin-number fallback.

    Attributes:
        terminal_ref: The system pin.
        module_ref: The module occurrence that owns the terminal.
        design_unit: Normalized path of the resolved child project member,
            or None when the module did not resolve.
        status: ``exact`` or ``unresolved``.
        reason: Why the join failed, or None when it is exact.
        component_unique_id: The system component ``SourceId``, or None.
        pin_unique_id_name: The system pin ``SourceId``, or None.
        child_net_ref: The child net holding the pin, or None. It is a
            compiled net id, valid within one netlist only: a later compile
            or a rename can change it. Pin and object unique ids are the
            durable targets.
        child_net_name: The live child net name as Altium's import computes
            it: None when the net has no pin, or one pin and fewer than two
            net items; else the flattened net name.
    """

    terminal_ref: MbsObjectRef
    module_ref: MbsObjectRef
    design_unit: str | None
    status: MbsChildJoinStatus
    reason: MbsChildJoinReason | None
    component_unique_id: str | None
    pin_unique_id_name: str | None
    child_net_ref: str | None
    child_net_name: str | None


class MbsChildContributorKind(StrEnum):
    """Kind of child object that names a child net."""

    NET_LABEL = "net_label"
    PORT = "port"
    POWER_PORT = "power_port"


@dataclass(frozen=True)
class MbsChildContributor:
    """One child object that carries a name of a child net.

    Attributes:
        kind: Net label, port, or power port.
        text: The name it carries.
        document_path: Child document path as the compiled project reports
            it: POSIX and relative to the child project folder when the
            document lies below it.
        object_unique_id: The object's unique id in that document.
    """

    kind: MbsChildContributorKind
    text: str
    document_path: str
    object_unique_id: str


@dataclass(frozen=True)
class MbsChildNet:
    """One compiled flat net of a child project that a terminal joins.

    Attributes:
        design_unit: Normalized path of the child project member.
        ref: The compiled net id within that child project, valid within
            one netlist only.
        name: The flattened net name.
        name_is_generated: True when no net label, port, or power port names
            the net.
        pin_count: Pins on the net.
        item_count: Net items other than wires (pins, labels, ports, ...).
        contributors: Objects that name the net, in compiled item order.
    """

    design_unit: str
    ref: str
    name: str
    name_is_generated: bool
    pin_count: int
    item_count: int
    contributors: tuple[MbsChildContributor, ...]


class MbsNetAliasOrigin(StrEnum):
    """Where one system net name comes from (an altium_monkey taxonomy)."""

    LINK_NAME = "link_name"
    TERMINAL_SNAPSHOT = "terminal_snapshot"
    CHILD_NET = "child_net"
    CHILD_CONTRIBUTOR = "child_contributor"


@dataclass(frozen=True)
class MbsLinkAliasSource:
    """A link's effective name; a rename edits the link's defined name."""

    link_ref: MbsObjectRef
    name_origin: MbsLinkNameOrigin


@dataclass(frozen=True)
class MbsTerminalAliasSource:
    """A system pin's persisted ``ExternalNetName`` snapshot."""

    terminal_ref: MbsObjectRef


@dataclass(frozen=True)
class MbsChildNetAliasSource:
    """A child project's compiled net name."""

    design_unit: str
    child_net_ref: str


@dataclass(frozen=True)
class MbsChildContributorAliasSource:
    """A child object (net label, port, power port) that names a child net."""

    design_unit: str
    document_path: str
    object_unique_id: str
    object_kind: MbsChildContributorKind


type MbsNetAliasSource = (
    MbsLinkAliasSource
    | MbsTerminalAliasSource
    | MbsChildNetAliasSource
    | MbsChildContributorAliasSource
)


@dataclass(frozen=True)
class MbsNetAlias:
    """One name of a system net and what carries it."""

    name: str
    origin: MbsNetAliasOrigin
    source: MbsNetAliasSource


@dataclass(frozen=True)
class MbsModuleOccurrence:
    """One module of the system document and the child project behind it.

    Attributes:
        module_ref: The module.
        designator: The module designator (for example ``M3``), or None.
        design_unit: Normalized path of the resolved child project member,
            or None when the module did not resolve.
    """

    module_ref: MbsObjectRef
    designator: str | None
    design_unit: str | None


@dataclass(frozen=True)
class MbsChildNetOccurrence:
    """A child net as used by one module occurrence."""

    module_ref: MbsObjectRef
    design_unit: str
    child_net_ref: str


@dataclass(frozen=True)
class MbsSystemNet:
    """One system-level net across boards (an altium_monkey definition).

    A connected component over link endpoints, harness internal links, and
    terminals of one module occurrence joined to the same named child net.
    It has no primary name; ``aliases`` lists every name with its source.

    Attributes:
        index: Position in first-terminal order.
        terminals: Member pins in terminal order.
        links: Member links in link order.
        child_nets: Child nets per module occurrence.
        aliases: Every name, grouped by origin, each once per source.
    """

    index: int
    terminals: tuple[MbsObjectRef, ...]
    links: tuple[MbsObjectRef, ...]
    child_nets: tuple[MbsChildNetOccurrence, ...]
    aliases: tuple[MbsNetAlias, ...]

    @property
    def names(self) -> tuple[str, ...]:
        """Distinct alias names in alias order."""
        return tuple(dict.fromkeys(alias.name for alias in self.aliases))
