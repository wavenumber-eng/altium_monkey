"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import UNSET, Meta, Struct, UnsetType

type MultiboardDiagnosticSeverity = Annotated[
    Literal["info", "warning", "error", "fatal"],
    Meta(description="Severity of a multi-board diagnostic."),
]

type NetlistChildContributorKind = Annotated[
    Literal["net_label", "port", "power_port"],
    Meta(description="Kind of child object that names a child net."),
]

type NetlistChildJoinReason = Annotated[
    Literal[
        "module_unresolved",
        "child_compile_failed",
        "component_not_found",
        "pin_not_found",
    ],
    Meta(description="Why a terminal has no child pin."),
]

type NetlistChildJoinStatus = Annotated[
    Literal["exact", "unresolved"],
    Meta(description="Whether a terminal joined a pin of its compiled child project."),
]

type NetlistLinkKind = Annotated[
    Literal["pin_to_pin", "wire", "internal", "unknown"],
    Meta(
        description="Physical kind of one link, from the physical connection `$type`."
    ),
]

type NetlistLinkNameOrigin = Annotated[
    Literal["defined", "derived"],
    Meta(description="Whether a link's effective name is user-defined or derived."),
]

type NetlistNetAliasSource = Annotated[
    NetlistLinkAliasSource
    | NetlistTerminalAliasSource
    | NetlistChildNetAliasSource
    | NetlistChildContributorAliasSource,
    Meta(
        description="What carries one alias, tagged by `origin` (an altium_monkey taxonomy)."
    ),
]

type NullableNetlistChildJoin = Annotated[
    NetlistChildJoin | Literal[None],
    Meta(
        description="Required child join that is JSON null for a pin that is not on a module."
    ),
]

type NullableNetlistChildJoinReason = Annotated[
    NetlistChildJoinReason | Literal[None],
    Meta(description="Required join reason that is JSON null when the join is exact."),
]

type NullableString = Annotated[
    str | Literal[None],
    Meta(description="Required field whose value may be a string or JSON null."),
]


class MultiboardDiagnostic(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Typed diagnostic reported by lenient multi-board parsing.

    Unknown variants, unknown fields, version mismatches, and dangling
    references become diagnostics instead of hard failures. Locator fields are
    omitted when they do not apply."""

    code: Annotated[
        str,
        Meta(description="Stable machine-readable code, for example `unknown_type`."),
    ]
    severity: MultiboardDiagnosticSeverity
    message: Annotated[str, Meta(description="Human-readable description.")]
    document: (
        Annotated[
            str,
            Meta(
                description="Case-relative POSIX path of the document the diagnostic refers to."
            ),
        ]
        | UnsetType
    ) = UNSET
    section: (
        Annotated[
            str, Meta(description="Capture or model section, for example `system_edp`.")
        ]
        | UnsetType
    ) = UNSET
    module_ref: (
        Annotated[
            str, Meta(description="Namespaced unit occurrence (module) identity.")
        ]
        | UnsetType
    ) = UNSET
    element_id: (
        Annotated[
            str,
            Meta(
                description="Namespaced element identity inside the document or section."
            ),
        ]
        | UnsetType
    ) = UNSET
    detail: (
        Annotated[
            str,
            Meta(
                description="Optional free-form detail, for example the unknown `$type` value."
            ),
        ]
        | UnsetType
    ) = UNSET


class NetlistChildContributor(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """One child object that carries a name of a child net."""

    kind: NetlistChildContributorKind
    text: str
    document_path: Annotated[
        str,
        Meta(
            description="POSIX path, relative to the child project folder when below it."
        ),
    ]
    object_unique_id: str


class NetlistChildContributorAliasSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="child_contributor",
    tag_field="origin",
):
    """A child net label, port, or power port that names a child net."""

    design_unit: str
    document_path: str
    object_unique_id: str
    object_kind: NetlistChildContributorKind


class NetlistChildJoin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The compiled child pin behind one module terminal (exact match only)."""

    design_unit: Annotated[
        NullableString,
        Meta(
            description="Normalized child project member path, or null when unresolved."
        ),
    ]
    status: NetlistChildJoinStatus
    reason: NullableNetlistChildJoinReason
    component_unique_id: Annotated[
        NullableString, Meta(description="The system component `SourceId`, or null.")
    ]
    pin_unique_id_name: Annotated[
        NullableString, Meta(description="The system pin `SourceId`, or null.")
    ]
    child_net_ref: Annotated[
        NullableString,
        Meta(
            description="The child net holding the pin, or null; valid within one netlist."
        ),
    ]
    child_net_name: Annotated[
        NullableString,
        Meta(
            description="The live child net name as Altium's system import writes it to the\npin's `ExternalNetName`, or null."
        ),
    ]


class NetlistChildNet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One compiled flat net of a child project that a terminal joins."""

    design_unit: str
    ref: Annotated[
        str,
        Meta(
            description="Compiled net id within the child project; valid within one netlist."
        ),
    ]
    name: Annotated[str, Meta(description="The flattened net name.")]
    name_is_generated: Annotated[
        bool,
        Meta(description="True when no net label, port, or power port names the net."),
    ]
    pin_count: Annotated[int, Meta(ge=-9223372036854775808, le=9223372036854775807)]
    item_count: Annotated[
        int,
        Meta(
            description="Net items other than wires (pins, labels, ports, ...).",
            ge=-9223372036854775808,
            le=9223372036854775807,
        ),
    ]
    contributors: list[NetlistChildContributor]


class NetlistChildNetAliasSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="child_net",
    tag_field="origin",
):
    """A child project's compiled net name."""

    design_unit: str
    child_net_ref: str


class NetlistChildNetOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """A child net as used by one module occurrence."""

    module_ref: str
    design_unit: str
    child_net_ref: str


class NetlistEntryMapping(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Mapped and total pin counts of one entry of a logical connection."""

    entry_ref: str
    mapped_pin_count: Annotated[
        int, Meta(ge=-9223372036854775808, le=9223372036854775807)
    ]
    total_pin_count: Annotated[
        int, Meta(ge=-9223372036854775808, le=9223372036854775807)
    ]


class NetlistLink(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One per-link system net, as Altium compiles it (one per pin pair)."""

    ref: Annotated[
        str, Meta(description="The pin pair (Altium's per-link net object).")
    ]
    physical_connection_ref: Annotated[
        str, Meta(description="The physical connection holding the pair.")
    ]
    link_group_ref: Annotated[
        str, Meta(description="The logical connection that owns the link.")
    ]
    kind: NetlistLinkKind
    endpoints: Annotated[
        list[str], Meta(description="Pins in persisted `pin1`, `pin2` order.")
    ]
    defined_name: Annotated[
        NullableString, Meta(description="User-defined name, or null.")
    ]
    derived_name: Annotated[
        NullableString,
        Meta(
            description="Distinct non-empty resolved endpoint names in endpoint order joined with\n`/`, or null."
        ),
    ]
    effective_name: Annotated[
        NullableString,
        Meta(
            description="`defined_name` when set, else `derived_name`: the name Altium reports."
        ),
    ]
    name_origin: NetlistLinkNameOrigin


class NetlistLinkAliasSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="link_name",
    tag_field="origin",
):
    """A link's effective name; a rename edits the link's defined name."""

    link_ref: str
    name_origin: NetlistLinkNameOrigin


class NetlistLinkGroupMapping(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Pin counts per entry of one logical connection; no derived state."""

    link_group_ref: str
    entries: list[NetlistEntryMapping]


class NetlistModuleOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """One module of the system document and the child project behind it."""

    module_ref: str
    designator: NullableString
    design_unit: Annotated[
        NullableString,
        Meta(
            description="Normalized child project member path, or null when unresolved."
        ),
    ]


class NetlistNetAlias(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One name of a system net and what carries it."""

    name: str
    source: NetlistNetAliasSource


class NetlistSystemNet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One system-level net across boards (an altium_monkey definition): a
    connected component over link endpoints, harness internal links, and
    terminals of one module occurrence joined to the same child net. It has no
    primary name. Its index is its position in `SystemNetlistV1.nets`."""

    terminals: list[str]
    links: list[str]
    child_nets: list[NetlistChildNetOccurrence]
    aliases: list[NetlistNetAlias]


class NetlistTerminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One system connector pin."""

    ref: Annotated[str, Meta(description="The pin.")]
    owner_ref: Annotated[
        str,
        Meta(
            description="The module, virtual module, placeable component, or connection that owns\nthe pin's component."
        ),
    ]
    entry_ref: Annotated[NullableString, Meta(description="The pin's entry, or null.")]
    pin_number: NullableString
    pin_name: NullableString
    snapshot_name: Annotated[
        NullableString, Meta(description="Persisted `ExternalNetName`, or null.")
    ]
    resolved_snapshot_name: Annotated[
        NullableString,
        Meta(
            description="`ExternalNetName` as Altium resolves it at runtime, or null."
        ),
    ]
    links: Annotated[
        list[str],
        Meta(description="The links this pin is an endpoint of, in link order."),
    ]
    child_join: NullableNetlistChildJoin


class NetlistTerminalAliasSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="terminal_snapshot",
    tag_field="origin",
):
    """A system pin's persisted `ExternalNetName` snapshot."""

    terminal_ref: str


class SystemNetlistV1(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The system netlist of one multi-board project."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey multi-board system netlist v1"
    }
    __wn_schema_id__: ClassVar[str] = (
        "urn:altium-monkey:schema:multiboard_system_netlist_v1"
    )
    schema: Literal["altium_monkey.multiboard.system_netlist.v1"]
    connectivity_complete: Annotated[
        bool,
        Meta(
            description="False when any terminal lacks an exact child join or the system document\nhas an unresolved topology; `diagnostics` says why."
        ),
    ]
    nets: list[NetlistSystemNet]
    links: list[NetlistLink]
    link_groups: list[NetlistLinkGroupMapping]
    terminals: list[NetlistTerminal]
    occurrences: list[NetlistModuleOccurrence]
    child_nets: list[NetlistChildNet]
    diagnostics: list[MultiboardDiagnostic]


WN_SCHEMA_ROOTS: dict[object, str] = {
    SystemNetlistV1: "urn:altium-monkey:schema:multiboard_system_netlist_v1",
}

__all__ = (
    "MultiboardDiagnostic",
    "MultiboardDiagnosticSeverity",
    "NetlistChildContributor",
    "NetlistChildContributorAliasSource",
    "NetlistChildContributorKind",
    "NetlistChildJoin",
    "NetlistChildJoinReason",
    "NetlistChildJoinStatus",
    "NetlistChildNet",
    "NetlistChildNetAliasSource",
    "NetlistChildNetOccurrence",
    "NetlistEntryMapping",
    "NetlistLink",
    "NetlistLinkAliasSource",
    "NetlistLinkGroupMapping",
    "NetlistLinkKind",
    "NetlistLinkNameOrigin",
    "NetlistModuleOccurrence",
    "NetlistNetAlias",
    "NetlistNetAliasSource",
    "NetlistSystemNet",
    "NetlistTerminal",
    "NetlistTerminalAliasSource",
    "NullableNetlistChildJoin",
    "NullableNetlistChildJoinReason",
    "NullableString",
    "SystemNetlistV1",
    "WN_SCHEMA_ROOTS",
)
