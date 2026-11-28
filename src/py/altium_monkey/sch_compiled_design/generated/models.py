"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import UNSET, Meta, Struct, UnsetType, field

type CompilationBoard = CompilationAvailableBoard | CompilationUnavailableBoard

type CompilationContactRole = Literal[
    "component_pin", "port", "sheet_entry", "harness_entry", "power_port"
]

type CompilationCoverageArea = Literal[
    "components", "terminals", "schematic", "variants", "boards"
]

type CompilationDefinitionIssue = (
    CompilationCoverageIssue | CompilationComponentAdmissionIssue
)

type CompilationDefinitionSource = CompilationDesignSource | SystemSource

type CompilationIdentity = Annotated[
    str,
    Meta(
        description="Opaque local identity; native source selectors are not model references.",
        min_length=1,
    ),
]

type CompilationKind = Literal["design", "system"]

type CompilationNullableText = str | Literal[None]

type CompilationParameters = dict[str, str]

type CompilationPositionMode = Literal["altium-pick-place", "component-origin"]

type CompilationReason = Annotated[str, Meta(min_length=1)]

type CompilationSourceEvidence = (
    CompilationExactSource | CompilationUnavailableSource | CompilationAmbiguousSource
)

type CompilationTerminalBinding = (
    CompilationExactTerminal | Unresolved | Ambiguous | NotApplicable
)

type AssociationBasis = Annotated[
    Literal["prepared_source", "reference_consistent"],
    Meta(
        description="Basis of the Scene-to-authored-source association. A live retained child may\nprovide prepared_source within a checked asserted root composition. Neither\nvalue certifies root interconnection provenance, CAD freshness or edit authority."
    ),
]

type ChildBinding = ExactChildTerminal | Unresolved | Ambiguous | NotApplicable

type CompileContext = KnownCompileContext | UnavailableCompileContext

type CompiledSourceKey = SchematicSourceKey | SystemSourceKey | SystemDrawingSourceKey

type DefinitionSource = DesignSource | SystemSource

type ExplainedLinkEndpoint = (
    PresentEndpointExplanation | NoPinEndpoint | UnresolvedEndpoint | AmbiguousEndpoint
)

type Identity = Annotated[str, Meta(min_length=1)]

type InstanceBinding = ExactInstance | Unresolved | Ambiguous | NotApplicable

type LinkEndpoint = (
    PresentEndpoint | NoPinEndpoint | UnresolvedEndpoint | AmbiguousEndpoint
)

type LocalElectricalTarget = LocalNetTarget | LocalTerminalTarget | LocalInstanceTarget

type NameField = Annotated[
    Literal["Name", "Text"],
    Meta(
        description="Authored naming field families. Record-kind checks remain semantic."
    ),
]

type NamingOrigin = KnownNamingOrigin | UnavailableNamingOrigin

type NamingOriginKind = Literal["authored", "generated", "derived"]

type NetBinding = ExactNet | Unresolved | Ambiguous | NotApplicable

type NonemptyName = Annotated[str, Meta(min_length=1)]

type NullableChildNetSummary = ChildNetSummary | Literal[None]

type NullableIdentity = Identity | Literal[None]

type NullableName = NonemptyName | Literal[None]

type NullableNativePinId = Annotated[
    Annotated[int, Meta(ge=-2147483648, le=2147483647)] | Literal[None],
    Meta(
        description="Raw native nullable pin side; the NoPin sentinel has its own endpoint kind."
    ),
]

type NullableSystemSourceKey = SystemSourceKey | Literal[None]

type NullableText = str | Literal[None]

type OwnedSourceLocator = PersistedUidLocator | SourceOrdinalLocator

type QueryNetBinding = ExactQueryNet | Unresolved | Ambiguous | NotApplicable

type QueryTerminalBinding = ExactQueryTerminal | Unresolved | Ambiguous | NotApplicable

type Reason = Annotated[str, Meta(min_length=1)]

type SourceBindingStatus = Literal[
    "exact", "partial", "unresolved", "ambiguous", "not_applicable"
]

type SystemObjectKind = Annotated[
    Literal["module", "entry", "pin", "connection", "physical_connection", "pin_pair"],
    Meta(
        description="Native logical kinds already admitted by the System source inventory."
    ),
]

type GraphSourceIdentity = Annotated[
    dict[str, GraphSourceIdentityValue],
    Meta(
        description="Non-empty structural identity evidence; semantic identity remains handwritten.",
        min_length=1,
    ),
]

type GraphSourceIdentityValue = Annotated[
    str | SignedInt64 | float | bool | list[object],
    Meta(
        description="Structurally admitted value in a compiled-graph source identity map."
    ),
]

type HierarchyLevel = dict[str, object]

type JsonObject = Annotated[
    dict[str, object],
    Meta(
        description="Arbitrary JSON object retained at an explicitly open compatibility seam."
    ),
]

type NetlistB0NonNegativeInt64 = Annotated[
    int, Meta(ge=0, extra={"x-altium-monkey-signed-integer-width": 64})
]

type NetlistB0NullableChannelIndex = Annotated[
    NetlistB0NonNegativeInt64 | Literal[None],
    Meta(
        description="Required non-negative channel index whose value may be JSON null."
    ),
]

type NetlistB0NullableConnectionPoint = Annotated[
    NetlistB0ConnectionPoint | Literal[None],
    Meta(description="Required connection point whose value may be JSON null."),
]

type NetlistB0NullablePinType = Annotated[
    NetlistB0PinType | Literal[None],
    Meta(description="Required endpoint pin type whose value may be JSON null."),
]

type NetlistB0NullableSourcePage = Annotated[
    SchematicSourcePage | Literal[None],
    Meta(description="Required source page whose value may be JSON null."),
]

type NetlistB0PinType = Annotated[
    Literal[
        "INPUT",
        "IO",
        "OUTPUT",
        "OPEN_COLLECTOR",
        "PASSIVE",
        "TRISTATE",
        "OPEN_EMITTER",
        "POWER",
        "UNKNOWN",
    ],
    Meta(
        description="Closed electrical pin-type inventory retained by the rich model."
    ),
]

type NullableInt64 = Annotated[
    SignedInt64 | Literal[None],
    Meta(
        description="Required field whose value may be a signed integer or JSON null."
    ),
]

type NullableString = Annotated[
    str | Literal[None],
    Meta(description="Required field whose value may be a string or JSON null."),
]

type ParameterMap = Annotated[
    dict[str, object],
    Meta(
        description="Arbitrary JSON parameter map retained in insertion-insensitive key order."
    ),
]

type PositionMode = Annotated[
    Literal["altium-pick-place", "component-origin"],
    Meta(description="Pick-and-place position convention."),
]

type SchematicIdentityString = Annotated[
    str,
    Meta(
        description="Non-empty identity used by current schematic transport contracts.",
        min_length=1,
    ),
]

type SchematicStringParameterMap = Annotated[
    dict[str, str],
    Meta(
        description="String-only component parameters for current schematic transports."
    ),
]

type SheetNumber = Annotated[
    SignedInt64 | str,
    Meta(
        description="Compatibility sheet number: canonical decimal integer or exact source string."
    ),
]

type SignedInt64 = Annotated[
    int,
    Meta(
        description="Signed 64-bit JSON integer shared by schema and Rust boundaries.",
        extra={"x-altium-monkey-signed-integer-width": 64},
    ),
]

type StringListMap = Annotated[
    dict[str, list[str]], Meta(description="String-list-valued map.")
]

type StringMap = Annotated[dict[str, str], Meta(description="String-valued map.")]

type VariantKeyValues = dict[str, str]

type VariantParameterOverrides = dict[str, ParameterMap]

type Nat = Annotated[
    int, Meta(description="JSON-safe nonnegative integer.", ge=0, le=9007199254740991)
]

type NullableSourceKey = SourceKey | Literal[None]

type RecordKind = Literal[
    "line",
    "rectangle",
    "round_rectangle",
    "ellipse",
    "arc",
    "elliptical_arc",
    "polygon",
    "polyline",
    "bezier",
    "pie_chart",
    "component",
    "pin",
    "ieee_symbol",
    "label",
    "parameter",
    "designator",
    "image",
    "note",
    "text_frame",
    "wire",
    "bus",
    "bus_entry",
    "junction",
    "net_label",
    "power_port",
    "port",
    "no_erc",
    "sheet_symbol",
    "sheet_entry",
    "sheet",
    "sheet_name",
    "file_name",
    "implementation_list",
    "implementation",
    "map_definer",
    "harness_connector",
    "harness_entry",
    "harness_type",
    "signal_harness",
    "harness_splice",
    "harness_layout_label",
    "harness_layout_connection_point",
    "harness_bundle",
    "harness_covering",
    "template",
    "parameter_set",
    "compile_mask",
    "blanket",
    "hyperlink",
    "file_header",
    "map_definer_list",
    "impl_params",
]

type Sha256 = Annotated[
    str,
    Meta(
        description="Lowercase SHA-256 digest without a prefix.",
        pattern="^[0-9a-f]{64}$",
    ),
]

type SourceKey = Annotated[
    str,
    Meta(
        description="Document-scoped source identity digest.",
        pattern="^source:sha256:[0-9a-f]{64}$",
    ),
]

type NetBridgeKind = Annotated[
    Literal["net_tie_bom", "net_tie_no_bom"],
    Meta(
        description="Component kinds that bridge nets: Altium Net Tie, In BOM (kind 3) or No BOM (kind 4)."
    ),
]

type StructuralIdentity = Annotated[
    str,
    Meta(
        description="Definition-local opaque nonempty identity. Names and source paths are not refs.",
        min_length=1,
    ),
]

type StructuralMember = StructuralTerminalMember | StructuralChildNetMember


class CompilationAdmissionBody(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Failed admission facts have no identity, membership or mutation target."""

    physical_document_key: Annotated[str, Meta(min_length=1)]
    source: CompilationSourceEvidence


class CompilationAltiumComponent(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Provider declarations are not physical terminal or PCB-pad cardinalities."""

    component_kind: str
    component_kind_value: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    design_item_id: str
    annotation_state: str
    annotation_locked: bool
    declared_pin_count: SignedInt64
    declared_all_pin_count: SignedInt64
    declared_subpart_count: SignedInt64


class CompilationAltiumPage(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    physical_instance_path: str
    channel_index: SignedInt64
    channel_prefix: str
    channel_alpha: str
    room_name: str
    physical_room_name: str
    document_number: str


class CompilationAmbiguousSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="ambiguous",
    tag_field="status",
):
    document_path: str
    record_kind: RecordKind
    observed_unique_id: CompilationNullableText
    reason: CompilationReason


class CompilationAuthoredComponent(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    designator: str
    value: str
    description: str
    library_ref: str
    footprint: str
    parameters: CompilationParameters


class CompilationAvailableBoard(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="available",
    tag_field="status",
):
    document_path: Annotated[str, Meta(min_length=1)]
    units: Literal["mm"]
    position_mode: CompilationPositionMode
    placements: list[CompilationBoardPlacement]
    issues: list[LocalIssue]


class CompilationBoardPlacement(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    designator: str
    value: str
    footprint: str
    description: str
    parameters: CompilationParameters
    layer: str
    center_x: float
    center_y: float
    rotation: float
    instance_binding: InstanceBinding


class CompilationBody(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: CompilationIdentity
    page_ref: CompilationIdentity
    source: CompilationSourceEvidence
    instance_binding: InstanceBinding
    part: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    display_mode: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    authored: CompilationAuthoredComponent


class CompilationC0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Shared compiled product: natural Design or System root, one electrical owner."""

    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:compilation_c0"
    schema: Literal["altium_monkey.compilation.c0"]
    root_definition_ref: CompilationIdentity
    definitions: list[CompilationDefinition]
    issues: list[CompilationIssue]


class CompilationComponent(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    base: CompilationComponentBase
    includes_in_netlist: bool
    includes_in_bom: bool
    altium: CompilationAltiumComponent | UnsetType = UNSET


class CompilationComponentAdmissionIssue(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="component_admission",
    tag_field="kind",
):
    reason: CompilationReason
    physical_document_key: Annotated[
        str,
        Meta(
            description="Primary compiled owner only; multipart source bodies retain their own scope.",
            min_length=1,
        ),
    ]
    source_bodies: list[CompilationAdmissionBody]
    known_component: CompilationComponent


class CompilationComponentBase(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Base/no-variant compiled facts, distinct from authored source expressions."""

    designator: str
    logical_designator: str
    value: str
    description: str
    library_ref: str
    footprint: str
    parameters: CompilationParameters
    fitted: bool


class CompilationContact(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: CompilationIdentity
    page_ref: CompilationIdentity
    source: CompilationSourceEvidence
    body_ref: CompilationIdentity | UnsetType = UNSET
    role: CompilationContactRole
    name: str
    hardware_designation: str
    terminal_binding: CompilationTerminalBinding


class CompilationCoverageIssue(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="coverage",
    tag_field="kind",
):
    area: CompilationCoverageArea
    reason: CompilationReason


class CompilationDefinition(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    id: CompilationIdentity
    kind: CompilationKind
    instances: list[CompilationInstance]
    terminals: list[CompilationTerminal]
    nets: list[CompilationNet]
    net_bridges: Annotated[
        list[NetBridge],
        Meta(
            description="Net-tie components (kinds 3 and 4); the nets they join stay separate."
        ),
    ]
    bridged_groups: list[BridgedNetGroup]
    project: CompilationProject | UnsetType = UNSET
    selected_variant: CompilationNullableText
    variants: list[CompilationVariant]
    source: CompilationDefinitionSource | UnsetType = UNSET
    schematic: CompilationSchematic | UnsetType = UNSET
    boards: list[CompilationBoard]
    issues: list[CompilationDefinitionIssue]


class CompilationDesignSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="design",
    tag_field="kind",
):
    entry_path: str
    compile_context: CompileContext
    fields: list[CompilationField]
    source_bindings: list[CompilationSourceBinding]
    naming_gaps: list[NamingGap]
    diagnostics: list[CompilationNativeDiagnostic]


class CompilationExactSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    source_key: SchematicSourceKey


class CompilationExactTerminal(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    terminal_ref: CompilationIdentity


class CompilationField(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SchematicSourceKey
    field: NameField
    raw_value: str
    contexts: list[CompilationFieldContext]


class CompilationFieldContext(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    physical_document_key: Annotated[str, Meta(min_length=1)]
    net_ref: CompilationIdentity
    effective_value: str
    removed: bool


class CompilationHierarchyLink(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    parent_contact_ref: CompilationIdentity
    child_contact_ref: CompilationIdentity


class CompilationInstance(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    id: StructuralIdentity
    definition_ref: StructuralIdentity | UnsetType = UNSET
    component: CompilationComponent | UnsetType = UNSET


class CompilationIsland(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: CompilationIdentity
    page_ref: CompilationIdentity
    name: str
    qualified_name: str
    aliases: list[str]
    contact_refs: list[CompilationIdentity]
    net_binding: NetBinding


class CompilationIssue(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """When present, complete-product page scope names a realized drawing page."""

    source: SourceOccurrence | UnsetType = UNSET
    target: NetOccurrence | UnsetType = UNSET
    realized_page_ref: CompilationIdentity | UnsetType = UNSET
    reason: CompilationReason


class CompilationNativeDiagnostic(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    severity: str
    code: str
    message: str
    native_owner_kind: str
    native_owner_key: CompilationNullableText
    native_source_key: Annotated[
        CompilationNullableText,
        Meta(
            description="Original opaque diagnostic source_id; not an owner or governed model ref."
        ),
    ]


class CompilationNet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: StructuralIdentity
    name: (
        Annotated[
            str,
            Meta(
                description="Compiled primary name when one exists. System closure has no primary."
            ),
        ]
        | UnsetType
    ) = UNSET
    members: list[StructuralMember]
    naming: NetNamingSummary | UnsetType = UNSET


class CompilationPage(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: CompilationIdentity
    document_path: Annotated[str, Meta(min_length=1)]
    physical_document_key: Annotated[str, Meta(min_length=1)]
    display_name: str
    sheet_number: str
    instance_order: SignedInt64
    parent: CompilationPageParent | UnsetType = UNSET
    altium: CompilationAltiumPage | UnsetType = UNSET


class CompilationPageParent(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    page_ref: CompilationIdentity
    sheet_symbol: CompilationSourceEvidence


class CompilationPin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    hardware_designation: Annotated[str, Meta(min_length=1)]
    pin_name: CompilationNullableText
    electrical_type: CompilationNullableText


class CompilationProject(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    name: CompilationNullableText
    entry_path: CompilationNullableText
    parameters: CompilationParameters


class CompilationSchematic(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    pages: list[CompilationPage]
    bodies: list[CompilationBody]
    contacts: list[CompilationContact]
    local_islands: list[CompilationIsland]
    hierarchy_links: list[CompilationHierarchyLink]
    issues: list[LocalIssue]


class CompilationSourceBinding(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    source_key: SchematicSourceKey
    physical_document_key: Annotated[str, Meta(min_length=1)]
    targets: list[LocalElectricalTarget]
    issues: list[LocalIssue]


class CompilationTerminal(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    id: StructuralIdentity
    instance_ref: StructuralIdentity | UnsetType = UNSET
    pin: CompilationPin | UnsetType = UNSET


class CompilationUnavailableBoard(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="unavailable",
    tag_field="status",
):
    document_path: Annotated[str, Meta(min_length=1)]
    reason: CompilationReason


class CompilationUnavailableSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="unavailable",
    tag_field="status",
):
    document_path: str
    record_kind: RecordKind
    observed_unique_id: CompilationNullableText
    reason: CompilationReason


class CompilationVariant(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    name: Annotated[str, Meta(min_length=1)]
    parameters: CompilationParameters
    changes: list[CompilationVariantChange]
    issues: list[LocalIssue]


class CompilationVariantChange(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    instance_ref: CompilationIdentity
    fitted: bool | UnsetType = UNSET
    value: str | UnsetType = UNSET
    footprint: str | UnsetType = UNSET
    parameters: CompilationParameters | UnsetType = UNSET


class RealizedNetSourcesC0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:realized_net_sources_c0"
    schema: Literal["altium_monkey.realized_net_sources.c0"]
    target: NetOccurrence
    sources: list[RealizedSourceOccurrence]
    issues: list[CompilationIssue]


class RealizedSourceOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    source: SourceOccurrence
    realized_page_ref: NullableIdentity


class RealizedSourceSelectionC0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Keep drawing scope separate from the historical physical query result."""

    __wn_schema_id__: ClassVar[str] = (
        "urn:altium-monkey:schema:realized_source_selection_c0"
    )
    schema: Literal["altium_monkey.realized_source_selection.c0"]
    realized_page_ref: CompilationIdentity
    physical_selection: SourceSelectionC0


class Ambiguous(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="ambiguous",
    tag_field="status",
):
    reason: Reason


class AmbiguousEndpoint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="ambiguous",
    tag_field="status",
):
    source_pin_id: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    reason: Reason


class AuthoredField(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SchematicSourceKey
    field: NameField
    raw_value: str
    contexts: list[FieldContext]


class ChildNetSummary(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    target: NetOccurrence
    project_path: str
    name: NullableText
    naming: NetNamingSummary
    naming_complete: bool


class ChildTerminalTarget(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Stored child path is anchored at its owning System definition."""

    instance_path: list[Identity]
    terminal_ref: Identity


class CompiledDefinition(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: StructuralIdentity
    instances: list[StructuralInstance]
    terminals: list[StructuralTerminal]
    nets: list[StructuralNet]
    net_bridges: Annotated[
        list[NetBridge],
        Meta(
            description="One row per bridge component of this definition, in instance order."
        ),
    ]
    bridged_groups: Annotated[
        list[BridgedNetGroup],
        Meta(
            description="Derived from net_bridges; a System closure has none of its own."
        ),
    ]
    source: (
        Annotated[
            DefinitionSource,
            Meta(
                description="No source supplied for source-independent structural producers."
            ),
        ]
        | UnsetType
    ) = UNSET


class CompiledSchematicGraphB0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    __wn_schema_id__: ClassVar[str] = (
        "urn:altium-monkey:schema:compiled_schematic_graph_b0"
    )
    schema: Literal["altium_monkey.compiled_schematic_graph.b0"]
    pages: list[PageOccurrence]
    fields: list[AuthoredField]
    source_bindings: Annotated[
        list[SourceBinding],
        Meta(
            description="Pin/body/wire/junction associations, only when source evidence is admitted."
        ),
    ]
    naming_gaps: list[NamingGap]
    issues: list[LocalIssue]


class CompiledViewC0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:compiled_view_c0"
    schema: Literal["altium_monkey.compiled_view.c0"]
    root_definition_ref: Identity
    definitions: list[CompiledDefinition]
    issues: list[QueryIssue]


class ComponentInfo(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    instance_ref: Identity
    designator: str


class DesignNetNaming(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Facts copied from the actual compiled_flat row mapped to this canonical net."""

    net_ref: Identity
    auto_named: bool
    aliases: list[str]
    original_name: NullableText
    override_name: NullableText
    origin: NamingOrigin


class DesignSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="design",
    tag_field="kind",
):
    project_path: str
    components: list[ComponentInfo]
    terminals: list[TerminalInfo]
    compile_context: CompileContext
    net_naming: Annotated[
        list[DesignNetNaming],
        Meta(
            description="Exactly one row per canonical net in this Design definition."
        ),
    ]
    schematic_graph: CompiledSchematicGraphB0


class EndpointExplanation(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    source: SourceOccurrence
    module: NullableText
    connector: NullableText
    pin_number: NullableText
    pin_name: NullableText
    snapshot_name: NullableText
    resolved_snapshot_name: NullableText
    child_binding: QueryTerminalBinding
    system_net_binding: QueryNetBinding
    child_net: Annotated[
        NullableChildNetSummary,
        Meta(
            description="Derived from child terminal membership; unavailable when not admitted."
        ),
    ]


class ExactChildTerminal(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    target: ChildTerminalTarget


class ExactInstance(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    instance_ref: Identity


class ExactNet(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    net_ref: Identity


class ExactQueryNet(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    target: NetOccurrence


class ExactQueryTerminal(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="exact",
    tag_field="status",
):
    target: TerminalOccurrence


class FieldContext(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    page_ref: NullableIdentity
    physical_document_key: str
    net_ref: Identity
    effective_value: str
    removed: bool


class FieldExplanation(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    key: FieldKey
    project_path: str
    raw_value: str
    impacts: Annotated[
        list[FieldImpact],
        Meta(
            description="Every prepared reverse impact, including occurrences outside selected net."
        ),
    ]


class FieldImpact(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    target: NetOccurrence
    project_path: str
    name: NullableText
    page_ref: NullableIdentity
    physical_document_key: str
    effective_value: str
    removed: bool


class FieldKey(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    definition_ref: Identity
    source_key: SchematicSourceKey
    field: NameField


class KnownCompileContext(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="known",
    tag_field="status",
):
    """Frozen resolved options already owned by AltiumProjectCompileOptions."""

    hierarchy_mode: Annotated[
        str,
        Meta(
            description="Existing compiler spelling, including STRICT_HIERARCHICAL and raw modes."
        ),
    ]
    hierarchy_mode_value: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    effective_hierarchy_mode: str
    allow_port_net_names: bool
    allow_sheet_entry_net_names: bool
    netlist_single_pin_nets: bool
    append_sheet_number_to_local_nets: bool
    power_port_names_take_priority: bool
    name_nets_hierarchically: bool
    auto_sheet_numbering: bool
    allow_device_sheet_editing: bool
    channel_designator_format: str
    channel_room_naming_style: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    channel_room_level_separator: str
    new_indexing_of_sheet_symbols: bool
    reorder_documents_on_compile: bool
    push_eco_to_annotation_file: bool
    deferred_options: Annotated[
        list[str],
        Meta(
            description="Actual compiler-deferred inputs; these are not active scope options."
        ),
    ]


class KnownNamingOrigin(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="known",
    tag_field="status",
):
    kind: Annotated[
        NamingOriginKind,
        Meta(
            description="Origin of original_name before any retained override, not auto_named."
        ),
    ]
    winning_field: (
        Annotated[
            LocalWinningField,
            Meta(
                description="Present only when the actual resolver selected this exact source field."
            ),
        ]
        | UnsetType
    ) = UNSET


class LinkExplanation(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source: SourceOccurrence
    connection_source: SourceOccurrence
    connection_designator: NullableText
    defined_name: NullableName
    derived_name: NullableName
    effective_name: NullableName
    endpoints: Annotated[list[ExplainedLinkEndpoint], Meta(min_length=2, max_length=2)]
    system_net_binding: QueryNetBinding


class LocalInstanceTarget(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="instance",
    tag_field="kind",
):
    instance_ref: Identity


class LocalIssue(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: CompiledSourceKey | UnsetType = UNSET
    reason: Reason


class LocalNetTarget(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="net",
    tag_field="kind",
):
    net_ref: Identity


class LocalTerminalTarget(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="terminal",
    tag_field="kind",
):
    terminal_ref: Identity


class LocalWinningField(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Exact source field selected by a retained naming decision, not value equality."""

    source_key: SchematicSourceKey
    field: NameField


class NamingGap(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Null target means an unscoped naming gap in this owning Design definition."""

    net_ref: NullableIdentity
    source_key: SchematicSourceKey | UnsetType = UNSET
    reason: Reason


class NetExplanationC0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:net_explanation_c0"
    schema: Literal["altium_monkey.net_explanation.c0"]
    target: NetOccurrence
    primary_name: Annotated[
        NullableText,
        Meta(
            description="Only a primary actually supplied by the owning electrical definition."
        ),
    ]
    system_links: list[LinkExplanation]
    design_nets: list[ChildNetSummary]
    fields: list[FieldExplanation]
    issues: list[QueryIssue]


class NetNamingSummary(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Report facts omit the redundant definition-local net_ref."""

    auto_named: bool
    aliases: list[str]
    original_name: NullableText
    override_name: NullableText
    origin: NamingOrigin


class NetOccurrence(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Query paths traverse composite instances from the loaded root."""

    instance_path: list[Identity]
    net_ref: Identity


class NetSourcesC0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:net_sources_c0"
    schema: Literal["altium_monkey.net_sources.c0"]
    target: NetOccurrence
    sources: list[PageSourceOccurrence]
    issues: Annotated[
        list[QueryIssue],
        Meta(
            description="Partial associations remain useful; no visibility/completeness certificate."
        ),
    ]


class NoPinEndpoint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="no_pin",
    tag_field="status",
):
    pass


class NotApplicable(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="not_applicable",
    tag_field="status",
):
    reason: Reason


class PageOccurrence(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: Identity
    document_path: str
    physical_document_key: str


class PageSourceOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Source/page pairs suitable for object association, independent of rendering."""

    source: SourceOccurrence
    page_ref: NullableIdentity


class PaintBindingsC0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:paint_bindings_c0"
    schema: Literal["altium_monkey.paint_bindings.c0"]
    paint_sha256: Sha256
    scope: PaintBindingScope
    bindings: list[PaintOccurrenceBinding]
    issues: list[QueryIssue]


class PaintBindingScope(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Exported bindings refer to one exact serialized PaintIR artifact."""

    instance_path: list[Identity]
    document_path: str
    page_ref: NullableIdentity
    page_member: str | UnsetType = UNSET


class PaintOccurrenceBinding(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    occurrence_id: Identity
    source_binding_status: Annotated[
        SourceBindingStatus,
        Meta(
            description="Describes source association, never electrical or freshness coverage."
        ),
    ]
    source_keys: Annotated[
        list[CompiledSourceKey],
        Meta(
            description="Usually one source; aggregate drawing items may map to several."
        ),
    ]
    issues: list[LocalIssue]


class PaintOccurrenceSelectionC0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    __wn_schema_id__: ClassVar[str] = (
        "urn:altium-monkey:schema:paint_occurrence_selection_c0"
    )
    schema: Literal["altium_monkey.paint_occurrence_selection.c0"]
    scope: PaintBindingScope
    occurrence_id: Identity
    source_binding_status: SourceBindingStatus
    association_basis: Annotated[
        AssociationBasis,
        Meta(
            description="Stamped by the live loader/provider, not trusted from exported sidecar text."
        ),
    ]
    selections: list[SourceSelectionC0]
    issues: list[QueryIssue]


class PaintOccurrencesForNetC0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    __wn_schema_id__: ClassVar[str] = (
        "urn:altium-monkey:schema:paint_occurrences_for_net_c0"
    )
    schema: Literal["altium_monkey.paint_occurrences_for_net.c0"]
    scope: PaintBindingScope
    target: NetOccurrence
    association_basis: AssociationBasis
    occurrence_ids: list[Identity]
    issues: list[QueryIssue]


class PhysicalConnection(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SystemSourceKey
    connection_source_key: SystemSourceKey


class PresentEndpoint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="present",
    tag_field="status",
):
    source_key: SystemSourceKey


class PresentEndpointExplanation(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="present",
    tag_field="status",
):
    endpoint: EndpointExplanation


class QueryIssue(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source: SourceOccurrence | UnsetType = UNSET
    target: NetOccurrence | UnsetType = UNSET
    page_ref: Identity | UnsetType = UNSET
    reason: Reason


class SchematicSourceKey(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="schematic",
    tag_field="kind",
):
    document_path: str
    locator: OwnedSourceLocator


class SourceBinding(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Only non-field associations: field object net associations derive from contexts."""

    source_key: SchematicSourceKey
    page_ref: NullableIdentity
    physical_document_key: str
    targets: list[LocalElectricalTarget]
    issues: list[LocalIssue]


class SourceOccurrence(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    instance_path: list[Identity]
    source_key: CompiledSourceKey


class SourceSelectionC0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:source_selection_c0"
    schema: Literal["altium_monkey.source_selection.c0"]
    selected: SourceOccurrence
    page_ref: NullableIdentity
    expansion_complete: Annotated[
        bool,
        Meta(
            description="Covers enumeration of requested source members, not electrical resolution."
        ),
    ]
    pins: list[EndpointExplanation]
    links: list[LinkExplanation]
    fields: Annotated[
        list[FieldExplanation],
        Meta(
            description="For schematic field selection: raw values and all reverse contexts."
        ),
    ]
    nets: Annotated[
        list[NetOccurrence],
        Meta(
            description="Derived deduplicated targets, for narrowing/selection convenience."
        ),
    ]
    issues: list[QueryIssue]


class SystemConnection(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SystemSourceKey
    designator: NullableText


class SystemDrawingAssociation(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Native drawing binder evidence, not geometry or canonical electrical membership."""

    drawing_source_key: SystemDrawingSourceKey
    logical_source_keys: list[SystemSourceKey]
    issues: list[LocalIssue]


class SystemDrawingSourceKey(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="system_drawing",
    tag_field="kind",
):
    """Authored MBS drawing item, distinct from a logical pin or connection."""

    document_path: str
    page_member: str
    item_id: Annotated[int, Meta(ge=-2147483648, le=2147483647)]


class SystemEntry(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SystemSourceKey
    owner_source_key: SystemSourceKey
    designator: NullableText


class SystemLink(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SystemSourceKey
    physical_connection_source_key: SystemSourceKey
    endpoints: Annotated[list[LinkEndpoint], Meta(min_length=2, max_length=2)]
    defined_name: NullableName
    derived_name: NullableName
    system_net_binding: NetBinding


class SystemModule(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SystemSourceKey
    designator: NullableText
    instance_binding: InstanceBinding


class SystemPin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SystemSourceKey
    entry_source_key: Annotated[
        NullableSystemSourceKey,
        Meta(
            description="Effective native entry association; original maps are not asserted inverses."
        ),
    ]
    pin_number: NullableText
    pin_name: NullableText
    snapshot_name: NullableText
    resolved_snapshot_name: NullableText
    child_binding: ChildBinding
    system_net_binding: NetBinding


class SystemSource(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="system",
    tag_field="kind",
):
    project_path: str
    modules: list[SystemModule]
    entries: list[SystemEntry]
    pins: list[SystemPin]
    connections: list[SystemConnection]
    physical_connections: list[PhysicalConnection]
    links: list[SystemLink]
    drawing_associations: (
        Annotated[
            list[SystemDrawingAssociation],
            Meta(
                description="Absent means drawing decoding not supplied, never a proven empty page."
            ),
        ]
        | UnsetType
    ) = UNSET
    issues: list[LocalIssue]


class SystemSourceKey(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="system",
    tag_field="kind",
):
    document_path: str
    object_kind: SystemObjectKind
    owner_path: Annotated[
        list[Annotated[int, Meta(ge=-2147483648, le=2147483647)]], Meta(min_length=1)
    ]


class TerminalInfo(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    terminal_ref: Identity
    hardware_designation: str
    pin_name: NullableText


class TerminalOccurrence(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    instance_path: list[Identity]
    terminal_ref: Identity


class UnavailableCompileContext(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="unavailable",
    tag_field="status",
):
    reason: Reason


class UnavailableNamingOrigin(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="unavailable",
    tag_field="status",
):
    reason: Reason


class Unresolved(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="unresolved",
    tag_field="status",
):
    reason: Reason


class UnresolvedEndpoint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="unresolved",
    tag_field="status",
):
    """A missing/null native side is distinct from the persisted NoPin sentinel."""

    source_pin_id: NullableNativePinId
    reason: Reason


class CompiledSchematicGraph(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Embedded compiled schematic graph body used by Design b0."""

    schema: Literal["altium_monkey.compiled_schematic_graph.a0"]
    type: Literal["sch.compiled_schematic_graph"]
    identity_namespace: Literal["sch.compiled_schematic_graph.a0"]
    unit_definitions: list[GraphUnitDefinition]
    page_definitions: list[GraphPageDefinition]
    unit_occurrences: list[GraphUnitOccurrence]
    page_occurrences: list[GraphPageOccurrence]
    hierarchy_occurrences: list[GraphHierarchyOccurrence]
    component_occurrences: list[GraphComponentOccurrence]
    local_net_occurrences: list[GraphLocalNetOccurrence]
    terminal_occurrences: list[GraphTerminalOccurrence]
    hierarchy_terminal_bindings: list[GraphHierarchyTerminalBinding]
    graphical_artifact_links: list[GraphGraphicalArtifactLink]


class CompiledSchematicGraphA0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Standalone compiled schematic graph a0 transport."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey compiled schematic graph a0"
    }
    __wn_schema_id__: ClassVar[str] = (
        "urn:altium-monkey:schema:compiled_schematic_graph_a0"
    )
    schema: Literal["altium_monkey.compiled_schematic_graph.a0"]
    type: Literal["sch.compiled_schematic_graph"]
    identity_namespace: Literal["sch.compiled_schematic_graph.a0"]
    unit_definitions: list[GraphUnitDefinition]
    page_definitions: list[GraphPageDefinition]
    unit_occurrences: list[GraphUnitOccurrence]
    page_occurrences: list[GraphPageOccurrence]
    hierarchy_occurrences: list[GraphHierarchyOccurrence]
    component_occurrences: list[GraphComponentOccurrence]
    local_net_occurrences: list[GraphLocalNetOccurrence]
    terminal_occurrences: list[GraphTerminalOccurrence]
    hierarchy_terminal_bindings: list[GraphHierarchyTerminalBinding]
    graphical_artifact_links: list[GraphGraphicalArtifactLink]


class ConnectionPoint(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    x: SignedInt64
    y: SignedInt64
    units: Literal["altium_coord"]


class DesignB0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Required downstream Altium Design b0 payload."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey design b0"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:design_b0"
    schema: Literal["altium_monkey.design.b0"]
    generator: Literal["altium_monkey"]
    project: DesignProject
    variants: list[DesignVariant]
    options: DesignOptions
    sheets: list[DesignSheet]
    components: list[DesignComponent]
    schematic_hierarchy: SchematicHierarchy
    pnp: DesignPnp | UnsetType = UNSET
    compile: DesignCompile | UnsetType = UNSET
    diagnostics: list[JsonObject] | UnsetType = UNSET
    nets: list[DesignNet]
    indexes: DesignIndexes | UnsetType = UNSET
    compiled_schematic_graph: CompiledSchematicGraph
    physical_page_metadata: list[PhysicalPageMetadata]


class DesignCompile(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    schema: str | UnsetType = UNSET
    summary: JsonObject | UnsetType = UNSET
    options: JsonObject | UnsetType = UNSET
    annotation: JsonObject | UnsetType = UNSET
    stats: JsonObject | UnsetType = UNSET
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignComponent(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    designator: str
    svg_id: NullableString | UnsetType = UNSET
    value: str | UnsetType = UNSET
    footprint: str | UnsetType = UNSET
    library_ref: str | UnsetType = UNSET
    description: str | UnsetType = UNSET
    hierarchy: JsonObject | UnsetType = UNSET
    classification: JsonObject | UnsetType = UNSET
    parameters: ParameterMap | UnsetType = UNSET
    compiled_component_id: str | UnsetType = UNSET
    physical_document_id: str | UnsetType = UNSET
    physical_page_id: str | UnsetType = UNSET
    source_unique_id: NullableString | UnsetType = UNSET
    source_unique_id_path: NullableString | UnsetType = UNSET
    dnp: bool | UnsetType = UNSET
    fitted: bool | UnsetType = UNSET
    ambiguous_physical_designator: bool | UnsetType = UNSET
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignIndexes(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    svg_to_component: StringMap | UnsetType = UNSET
    svg_to_components: StringListMap | UnsetType = UNSET
    component_to_nets: StringListMap | UnsetType = UNSET
    net_to_components: StringListMap | UnsetType = UNSET


class DesignNameSource(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    name: str
    role: str
    source: str
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignNet(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    uid: str
    name: str
    auto_named: bool
    source_sheets: list[str]
    terminals: list[DesignTerminal]
    graphical: JsonObject
    aliases: list[str]
    endpoints: list[JsonObject] | UnsetType = UNSET
    hierarchy_paths: list[JsonObject] | UnsetType = UNSET
    name_sources: list[DesignNameSource] | UnsetType = UNSET
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignOptions(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    net_identifier_scope: str
    allow_ports_to_name_nets: bool
    allow_sheet_entries_to_name_nets: bool
    allow_single_pin_nets: bool
    append_sheet_numbers_to_local_nets: bool
    power_port_names_take_priority: bool
    higher_level_names_take_priority: bool
    auto_sheet_numbering: bool
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignPnp(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    units: Literal["mm"]
    position_mode: PositionMode
    source_pcbdoc: str
    placements: list[DesignPnpPlacement]


class DesignPnpPlacement(
    Struct, forbid_unknown_fields=False, frozen=True, kw_only=True
):
    designator: str
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignProject(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    name: NullableString
    filename: NullableString
    parameters: ParameterMap
    current_variant: NullableString | UnsetType = UNSET


class DesignSheet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    filename: str
    sheet_number: Annotated[
        SheetNumber,
        Meta(
            description="Canonical decimal integer or exact non-canonical Altium parameter value."
        ),
    ]


class DesignTerminal(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    designator: str
    pin: str
    pin_name: str | UnsetType = UNSET
    pin_type: str | UnsetType = UNSET
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class DesignVariant(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    name: str
    dnp: list[str]
    variations: list[VariantKeyValues] | UnsetType = UNSET
    parameters: list[VariantKeyValues] | UnsetType = UNSET
    param_variations: list[VariantKeyValues] | UnsetType = UNSET
    parameter_overrides: VariantParameterOverrides | UnsetType = UNSET
    is_current: bool | UnsetType = UNSET


class GraphComponentOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.component_occurrence"]
    id: Annotated[str, Meta(min_length=1)]
    page_occurrence_ref: Annotated[str, Meta(min_length=1)]
    source_designator: str
    physical_designator: str
    display_designator: str
    unit: SignedInt64
    body_style: SignedInt64
    source_identity: GraphSourceIdentity


class GraphGraphicalArtifactLink(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.graphical_artifact_link"]
    id: Annotated[str, Meta(min_length=1)]
    page_occurrence_ref: Annotated[str, Meta(min_length=1)]
    target_type: str
    target_ref: Annotated[str, Meta(min_length=1)]
    artifact_key: Literal["sch.dwg_scene"]
    element_id: Annotated[str, Meta(min_length=1)]
    source_identity: GraphSourceIdentity


class GraphHierarchyOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.hierarchy_occurrence"]
    id: Annotated[str, Meta(min_length=1)]
    parent_unit_occurrence_ref: Annotated[str, Meta(min_length=1)]
    parent_page_occurrence_ref: Annotated[str, Meta(min_length=1)]
    child_unit_occurrence_ref: Annotated[str, Meta(min_length=1)]
    source_identity: GraphSourceIdentity


class GraphHierarchyTerminalBinding(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.hierarchy_terminal_binding"]
    id: Annotated[str, Meta(min_length=1)]
    hierarchy_occurrence_ref: Annotated[str, Meta(min_length=1)]
    parent_terminal_occurrence_ref: Annotated[str, Meta(min_length=1)]
    child_terminal_occurrence_ref: Annotated[str, Meta(min_length=1)]
    design_net_ref: str | UnsetType = UNSET
    source_identity: GraphSourceIdentity


class GraphicalPin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    designator: str
    pin: str
    svg_id: str


class GraphLocalNetOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.local_net_occurrence"]
    id: Annotated[str, Meta(min_length=1)]
    page_occurrence_ref: Annotated[str, Meta(min_length=1)]
    display_name: str
    qualified_name: str
    aliases: list[str]
    source_identity: GraphSourceIdentity


class GraphPageDefinition(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.page_definition"]
    id: Annotated[str, Meta(min_length=1)]
    unit_definition_ref: Annotated[str, Meta(min_length=1)]
    display_name: str
    source_identity: GraphSourceIdentity


class GraphPageOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.page_occurrence"]
    id: Annotated[str, Meta(min_length=1)]
    page_definition_ref: Annotated[str, Meta(min_length=1)]
    unit_occurrence_ref: Annotated[str, Meta(min_length=1)]
    display_name: str
    sheet_number: str
    instance_order: SignedInt64
    source_identity: GraphSourceIdentity


class GraphTerminalOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.terminal_occurrence"]
    id: Annotated[str, Meta(min_length=1)]
    page_occurrence_ref: Annotated[str, Meta(min_length=1)]
    local_net_occurrence_ref: Annotated[str, Meta(min_length=1)]
    component_occurrence_ref: Annotated[str, Meta(min_length=1)] | UnsetType = UNSET
    design_component_pin_ref: str | UnsetType = UNSET
    design_net_ref: str | UnsetType = UNSET
    role: str
    name: str
    pin_designator: str
    resolution_diagnostics: list[str]
    source_identity: GraphSourceIdentity


class GraphUnitDefinition(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.unit_definition"]
    id: Annotated[str, Meta(min_length=1)]
    display_name: str
    page_definition_refs: list[str]
    source_identity: GraphSourceIdentity


class GraphUnitOccurrence(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    type: Literal["sch.unit_occurrence"]
    id: Annotated[str, Meta(min_length=1)]
    unit_definition_ref: Annotated[str, Meta(min_length=1)]
    display_name: str
    page_occurrence_refs: list[str]
    parent_hierarchy_occurrence_ref: Annotated[str, Meta(min_length=1)] | UnsetType = (
        UNSET
    )
    source_identity: GraphSourceIdentity


class HarnessBundleLink(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    id: str
    kind: Literal["harness_bundle"]
    topology: str
    name: str
    parent: JsonObject
    child: JsonObject
    bundle: JsonObject
    match_kind: str
    metadata: JsonObject
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class HierarchyChannel(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    id: str
    sheet_symbol_id: str
    parent_sheet_index: SignedInt64
    child_sheet_index: SignedInt64
    compiled_child_sheet_index: NullableInt64 | UnsetType = UNSET
    instance_index: SignedInt64
    channel_name: str | UnsetType = UNSET
    hierarchy_path_id: str
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class HierarchyDocument(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    sheet_index: SignedInt64
    filename: str
    path: str
    is_top_level: bool
    metadata: JsonObject
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class HierarchyLink(Struct, forbid_unknown_fields=False, frozen=True, kw_only=True):
    id: str
    kind: str
    parent: JsonObject
    child: JsonObject
    match_kind: str
    hierarchy_path_id: str
    metadata: JsonObject
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class HierarchyPathRecord(
    Struct, forbid_unknown_fields=False, frozen=True, kw_only=True
):
    id: str
    source_sheet_index: NullableInt64 | UnsetType = UNSET
    compiled_sheet_index: NullableInt64 | UnsetType = UNSET
    levels: list[HierarchyLevel]
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class HierarchySheetSymbol(
    Struct, forbid_unknown_fields=False, frozen=True, kw_only=True
):
    id: str
    parent_sheet_index: SignedInt64
    designator: str
    child_filename: str
    child_sheet_indices: list[SignedInt64]
    repeat: JsonObject | UnsetType = UNSET
    entries: list[JsonObject]
    metadata: JsonObject
    # Handwritten adapters flatten this collision-checked extension map on the wire.
    additional_properties: dict[str, object] = field(default_factory=dict)


class NetlistA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Generic netlist a0 transport."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey netlist a0"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:netlist_a0"
    schema: Literal["altium_monkey.netlist.a0"]
    generator: Literal["altium_monkey"]
    components: list[NetlistComponent]
    nets: list[NetlistNet]


class NetlistB0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Current semantic netlist transport."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey netlist b0"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:netlist_b0"
    schema: Literal["altium_monkey.netlist.b0"]
    generator: Literal["altium_monkey"]
    components: list[NetlistB0Component]
    nets: list[NetlistB0Net]


class NetlistB0Component(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    component_id: SchematicIdentityString
    designator: SchematicIdentityString
    logical_designator: NullableString
    physical_designator: NullableString
    source_page: NetlistB0NullableSourcePage
    value: str
    footprint: str
    library_ref: str
    description: str
    parameters: SchematicStringParameterMap


class NetlistB0ConnectionPoint(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    x: SignedInt64
    y: SignedInt64
    units: Literal["altium_coord"]


class NetlistB0Endpoint(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    endpoint_id: SchematicIdentityString
    role: SchematicIdentityString
    element_id: str
    object_id: str
    name: str
    source_page: NetlistB0NullableSourcePage
    component_id: NullableString
    designator: NullableString
    pin: NullableString
    pin_name: NullableString
    pin_type: NetlistB0NullablePinType
    connection_point: NetlistB0NullableConnectionPoint


class NetlistB0Graphical(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    wires: list[str]
    junctions: list[str]
    labels: list[str]
    power_ports: list[str]
    ports: list[str]
    sheet_entries: list[str]
    pins: list[NetlistB0GraphicalPin]


class NetlistB0GraphicalPin(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    component_id: SchematicIdentityString
    designator: SchematicIdentityString
    pin: SchematicIdentityString
    svg_id: SchematicIdentityString


class NetlistB0HierarchyLevel(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    sheet_symbol_uid: SchematicIdentityString
    child_filename: SchematicIdentityString
    designator: str
    channel_name: str
    channel_index: NetlistB0NullableChannelIndex
    repeat_value: NullableInt64


class NetlistB0Net(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    uid: SchematicIdentityString
    name: str
    auto_named: bool
    source_pages: list[SchematicSourcePage]
    terminals: list[NetlistB0Terminal]
    graphical: NetlistB0Graphical
    aliases: list[str]
    endpoints: list[NetlistB0Endpoint]
    hierarchy_paths: list[list[NetlistB0HierarchyLevel]]


class NetlistB0Terminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    component_id: SchematicIdentityString
    designator: SchematicIdentityString
    pin: SchematicIdentityString
    pin_name: str
    pin_type: NetlistB0PinType


class NetlistComponent(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    designator: str
    value: str
    footprint: str
    library_ref: str
    description: str
    parameters: ParameterMap


class NetlistEndpoint(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    endpoint_id: str
    role: str
    element_id: str
    object_id: str
    name: str
    source_sheet: str
    designator: str | UnsetType = UNSET
    pin: str | UnsetType = UNSET
    pin_name: str | UnsetType = UNSET
    pin_type: str | UnsetType = UNSET
    sheet_index: SignedInt64 | UnsetType = UNSET
    compiled_sheet_index: SignedInt64 | UnsetType = UNSET
    connection_point: ConnectionPoint | UnsetType = UNSET


class NetlistGraphical(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    wires: list[str]
    junctions: list[str]
    labels: list[str]
    power_ports: list[str]
    ports: list[str]
    sheet_entries: list[str]
    pins: list[GraphicalPin]


class NetlistHierarchyLevel(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    sheet_symbol_uid: str
    child_filename: str
    designator: str | UnsetType = UNSET
    channel_name: str | UnsetType = UNSET
    channel_index: Annotated[SignedInt64, Meta(ge=0)] | UnsetType = UNSET
    repeat_value: SignedInt64 | UnsetType = UNSET


class NetlistNet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    uid: str
    name: str
    auto_named: bool
    source_sheets: list[str]
    terminals: list[NetlistTerminal]
    graphical: NetlistGraphical
    aliases: list[str]
    endpoints: list[NetlistEndpoint] | UnsetType = UNSET
    hierarchy_paths: list[list[NetlistHierarchyLevel]] | UnsetType = UNSET


class NetlistTerminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    designator: str
    pin: str
    pin_name: str
    pin_type: str


class PhysicalPageMetadata(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    page_occurrence_ref: Annotated[str, Meta(min_length=1)]
    physical_instance_path: str
    channel_index: SignedInt64
    channel_prefix: str
    channel_alpha: str
    room_name: str
    physical_room_name: str
    document_number: str


class SchematicBomA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Versioned schematic BOM transport."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey schematic BOM a0"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:schematic_bom_a0"
    schema: Literal["altium_monkey.schematic_bom.a0"]
    generator: Literal["altium_monkey"]
    selected_variant: NullableString
    components: list[SchematicBomA0Component]


class SchematicBomA0Component(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    component_id: SchematicIdentityString
    designator: SchematicIdentityString
    logical_designator: NullableString
    physical_designator: NullableString
    source_page: SchematicSourcePage
    value: str
    footprint: str
    library_ref: str
    description: str
    parameters: SchematicStringParameterMap
    fitted: bool
    dnp: bool


class SchematicHierarchy(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Embedded compatibility hierarchy body used by Design b0."""

    schema: Literal["altium_monkey.schematic_hierarchy.a1"]
    requested_scope: str
    effective_scope: str
    documents: list[HierarchyDocument]
    sheet_symbols: list[HierarchySheetSymbol]
    hierarchy_paths: list[HierarchyPathRecord]
    channels: list[HierarchyChannel]
    links: list[HierarchyLink]
    harness_bundle_links: list[HarnessBundleLink] | UnsetType = UNSET
    unresolved: list[JsonObject]


class SchematicHierarchyA1(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Standalone schematic hierarchy a1 transport."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey schematic hierarchy a1"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:schematic_hierarchy_a1"
    schema: Literal["altium_monkey.schematic_hierarchy.a1"]
    requested_scope: str
    effective_scope: str
    documents: list[HierarchyDocument]
    sheet_symbols: list[HierarchySheetSymbol]
    hierarchy_paths: list[HierarchyPathRecord]
    channels: list[HierarchyChannel]
    links: list[HierarchyLink]
    harness_bundle_links: list[HarnessBundleLink] | UnsetType = UNSET
    unresolved: list[JsonObject]


class SchematicSourcePage(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Correlated physical-page and logical-source identity."""

    physical_document_id: NullableString
    source_sheet_file: NullableString


class PersistedUidLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="persisted_uid",
    tag_field="kind",
):
    owner_source_key: NullableSourceKey
    record_kind: RecordKind
    unique_id: str


class SourceOrdinalLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="source_ordinal",
    tag_field="kind",
):
    owner_source_key: NullableSourceKey
    record_kind: RecordKind
    source_ordinal: Nat


class BridgedNetGroup(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Nets joined by bridges, transitively, with the bridges that join them.
    Only groups of two or more nets are listed, in order of their first net."""

    net_refs: Annotated[
        list[StructuralIdentity], Meta(description="In net order.", min_length=2)
    ]
    bridge_refs: Annotated[
        list[StructuralIdentity],
        Meta(
            description="The bridges joining these nets, in bridge order.", min_length=1
        ),
    ]
    designators: Annotated[
        list[str],
        Meta(description="The designators of bridge_refs, in the same order."),
    ]


class CompiledStructureC0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Checked electrical membership, independent of source CAD and drawing data.
    This does not replace Design B0's BOM, variants or placement carrier."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey shared structural graph c0"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:structural_graph_c0"
    schema: Literal["altium_monkey.structural_graph.c0"]
    root_definition_ref: StructuralIdentity
    definitions: list[StructuralDefinition]
    gaps: Annotated[
        list[str],
        Meta(
            description="Projection gaps and native diagnostic context; a partial view remains useful."
        ),
    ]


class NetBridge(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A component that deliberately joins nets on the board, such as a net tie.
    The joined nets stay separate nets: this records the intended short only.
    At schematic level a bridge covers all its pins (all its terminals, in
    terminal order). Which pads its board copper actually joins, island by
    island, is a board fact this graph does not hold."""

    instance_ref: StructuralIdentity
    designator: str
    kind: NetBridgeKind
    pins: list[NetBridgePin]
    net_refs: Annotated[
        list[StructuralIdentity],
        Meta(description="The distinct nets of its pins, in net order."),
    ]


class NetBridgePin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One pin of a bridge component; net_ref is absent when the pin is on no net."""

    terminal_ref: StructuralIdentity
    hardware_designation: Annotated[
        str,
        Meta(description="Pin designation, for reading; terminal_ref is the identity."),
    ]
    net_ref: StructuralIdentity | UnsetType = UNSET


class StructuralChildNetMember(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="child_net",
    tag_field="type",
):
    """Immediate child binding. Deep instance paths are derived by traversal."""

    instance_ref: StructuralIdentity
    net_ref: StructuralIdentity


class StructuralDefinition(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Same shape for a compiled Design or composed System."""

    id: StructuralIdentity
    instances: list[StructuralInstance]
    terminals: list[StructuralTerminal]
    nets: list[StructuralNet]
    net_bridges: Annotated[
        list[NetBridge],
        Meta(
            description="One row per bridge component of this definition, in instance order."
        ),
    ]
    bridged_groups: Annotated[
        list[BridgedNetGroup],
        Meta(
            description="Derived from net_bridges; a System closure has none of its own."
        ),
    ]


class StructuralInstance(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A physical component (no definition_ref), or one composed child occurrence."""

    id: StructuralIdentity
    definition_ref: StructuralIdentity | UnsetType = UNSET


class StructuralNet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: StructuralIdentity
    name: (
        Annotated[
            str,
            Meta(
                description="Compiled primary name when one exists. System closure has no primary."
            ),
        ]
        | UnsetType
    ) = UNSET
    members: list[StructuralMember]


class StructuralTerminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Physical pin identity; instance_ref identifies its physical component."""

    id: StructuralIdentity
    instance_ref: StructuralIdentity | UnsetType = UNSET


class StructuralTerminalMember(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="terminal",
    tag_field="type",
):
    """Membership is stored once, at its owning definition."""

    terminal_ref: StructuralIdentity


WN_MODEL_OPS: dict[str, tuple[object, ...]] = {}

WN_SCHEMA_ROOTS: dict[object, str] = {
    CompilationC0: "urn:altium-monkey:schema:compilation_c0",
    RealizedNetSourcesC0: "urn:altium-monkey:schema:realized_net_sources_c0",
    RealizedSourceSelectionC0: "urn:altium-monkey:schema:realized_source_selection_c0",
    CompiledSchematicGraphB0: "urn:altium-monkey:schema:compiled_schematic_graph_b0",
    CompiledViewC0: "urn:altium-monkey:schema:compiled_view_c0",
    NetExplanationC0: "urn:altium-monkey:schema:net_explanation_c0",
    NetSourcesC0: "urn:altium-monkey:schema:net_sources_c0",
    PaintBindingsC0: "urn:altium-monkey:schema:paint_bindings_c0",
    PaintOccurrenceSelectionC0: "urn:altium-monkey:schema:paint_occurrence_selection_c0",
    PaintOccurrencesForNetC0: "urn:altium-monkey:schema:paint_occurrences_for_net_c0",
    SourceSelectionC0: "urn:altium-monkey:schema:source_selection_c0",
    CompiledSchematicGraphA0: "urn:altium-monkey:schema:compiled_schematic_graph_a0",
    DesignB0: "urn:altium-monkey:schema:design_b0",
    NetlistA0: "urn:altium-monkey:schema:netlist_a0",
    NetlistB0: "urn:altium-monkey:schema:netlist_b0",
    SchematicBomA0: "urn:altium-monkey:schema:schematic_bom_a0",
    SchematicHierarchyA1: "urn:altium-monkey:schema:schematic_hierarchy_a1",
    CompiledStructureC0: "urn:altium-monkey:schema:structural_graph_c0",
}

__all__ = (
    "CompilationAdmissionBody",
    "CompilationAltiumComponent",
    "CompilationAltiumPage",
    "CompilationAmbiguousSource",
    "CompilationAuthoredComponent",
    "CompilationAvailableBoard",
    "CompilationBoard",
    "CompilationBoardPlacement",
    "CompilationBody",
    "CompilationC0",
    "CompilationComponent",
    "CompilationComponentAdmissionIssue",
    "CompilationComponentBase",
    "CompilationContact",
    "CompilationContactRole",
    "CompilationCoverageArea",
    "CompilationCoverageIssue",
    "CompilationDefinition",
    "CompilationDefinitionIssue",
    "CompilationDefinitionSource",
    "CompilationDesignSource",
    "CompilationExactSource",
    "CompilationExactTerminal",
    "CompilationField",
    "CompilationFieldContext",
    "CompilationHierarchyLink",
    "CompilationIdentity",
    "CompilationInstance",
    "CompilationIsland",
    "CompilationIssue",
    "CompilationKind",
    "CompilationNativeDiagnostic",
    "CompilationNet",
    "CompilationNullableText",
    "CompilationPage",
    "CompilationPageParent",
    "CompilationParameters",
    "CompilationPin",
    "CompilationPositionMode",
    "CompilationProject",
    "CompilationReason",
    "CompilationSchematic",
    "CompilationSourceBinding",
    "CompilationSourceEvidence",
    "CompilationTerminal",
    "CompilationTerminalBinding",
    "CompilationUnavailableBoard",
    "CompilationUnavailableSource",
    "CompilationVariant",
    "CompilationVariantChange",
    "RealizedNetSourcesC0",
    "RealizedSourceOccurrence",
    "RealizedSourceSelectionC0",
    "Ambiguous",
    "AmbiguousEndpoint",
    "AssociationBasis",
    "AuthoredField",
    "ChildBinding",
    "ChildNetSummary",
    "ChildTerminalTarget",
    "CompileContext",
    "CompiledDefinition",
    "CompiledSchematicGraphB0",
    "CompiledSourceKey",
    "CompiledViewC0",
    "ComponentInfo",
    "DefinitionSource",
    "DesignNetNaming",
    "DesignSource",
    "EndpointExplanation",
    "ExactChildTerminal",
    "ExactInstance",
    "ExactNet",
    "ExactQueryNet",
    "ExactQueryTerminal",
    "ExplainedLinkEndpoint",
    "FieldContext",
    "FieldExplanation",
    "FieldImpact",
    "FieldKey",
    "Identity",
    "InstanceBinding",
    "KnownCompileContext",
    "KnownNamingOrigin",
    "LinkEndpoint",
    "LinkExplanation",
    "LocalElectricalTarget",
    "LocalInstanceTarget",
    "LocalIssue",
    "LocalNetTarget",
    "LocalTerminalTarget",
    "LocalWinningField",
    "NameField",
    "NamingGap",
    "NamingOrigin",
    "NamingOriginKind",
    "NetBinding",
    "NetExplanationC0",
    "NetNamingSummary",
    "NetOccurrence",
    "NetSourcesC0",
    "NonemptyName",
    "NoPinEndpoint",
    "NotApplicable",
    "NullableChildNetSummary",
    "NullableIdentity",
    "NullableName",
    "NullableNativePinId",
    "NullableSystemSourceKey",
    "NullableText",
    "OwnedSourceLocator",
    "PageOccurrence",
    "PageSourceOccurrence",
    "PaintBindingsC0",
    "PaintBindingScope",
    "PaintOccurrenceBinding",
    "PaintOccurrenceSelectionC0",
    "PaintOccurrencesForNetC0",
    "PhysicalConnection",
    "PresentEndpoint",
    "PresentEndpointExplanation",
    "QueryIssue",
    "QueryNetBinding",
    "QueryTerminalBinding",
    "Reason",
    "SchematicSourceKey",
    "SourceBinding",
    "SourceBindingStatus",
    "SourceOccurrence",
    "SourceSelectionC0",
    "SystemConnection",
    "SystemDrawingAssociation",
    "SystemDrawingSourceKey",
    "SystemEntry",
    "SystemLink",
    "SystemModule",
    "SystemObjectKind",
    "SystemPin",
    "SystemSource",
    "SystemSourceKey",
    "TerminalInfo",
    "TerminalOccurrence",
    "UnavailableCompileContext",
    "UnavailableNamingOrigin",
    "Unresolved",
    "UnresolvedEndpoint",
    "CompiledSchematicGraph",
    "CompiledSchematicGraphA0",
    "ConnectionPoint",
    "DesignB0",
    "DesignCompile",
    "DesignComponent",
    "DesignIndexes",
    "DesignNameSource",
    "DesignNet",
    "DesignOptions",
    "DesignPnp",
    "DesignPnpPlacement",
    "DesignProject",
    "DesignSheet",
    "DesignTerminal",
    "DesignVariant",
    "GraphComponentOccurrence",
    "GraphGraphicalArtifactLink",
    "GraphHierarchyOccurrence",
    "GraphHierarchyTerminalBinding",
    "GraphicalPin",
    "GraphLocalNetOccurrence",
    "GraphPageDefinition",
    "GraphPageOccurrence",
    "GraphSourceIdentity",
    "GraphSourceIdentityValue",
    "GraphTerminalOccurrence",
    "GraphUnitDefinition",
    "GraphUnitOccurrence",
    "HarnessBundleLink",
    "HierarchyChannel",
    "HierarchyDocument",
    "HierarchyLevel",
    "HierarchyLink",
    "HierarchyPathRecord",
    "HierarchySheetSymbol",
    "JsonObject",
    "NetlistA0",
    "NetlistB0",
    "NetlistB0Component",
    "NetlistB0ConnectionPoint",
    "NetlistB0Endpoint",
    "NetlistB0Graphical",
    "NetlistB0GraphicalPin",
    "NetlistB0HierarchyLevel",
    "NetlistB0Net",
    "NetlistB0NonNegativeInt64",
    "NetlistB0NullableChannelIndex",
    "NetlistB0NullableConnectionPoint",
    "NetlistB0NullablePinType",
    "NetlistB0NullableSourcePage",
    "NetlistB0PinType",
    "NetlistB0Terminal",
    "NetlistComponent",
    "NetlistEndpoint",
    "NetlistGraphical",
    "NetlistHierarchyLevel",
    "NetlistNet",
    "NetlistTerminal",
    "NullableInt64",
    "NullableString",
    "ParameterMap",
    "PhysicalPageMetadata",
    "PositionMode",
    "SchematicBomA0",
    "SchematicBomA0Component",
    "SchematicHierarchy",
    "SchematicHierarchyA1",
    "SchematicIdentityString",
    "SchematicSourcePage",
    "SchematicStringParameterMap",
    "SheetNumber",
    "SignedInt64",
    "StringListMap",
    "StringMap",
    "VariantKeyValues",
    "VariantParameterOverrides",
    "Nat",
    "NullableSourceKey",
    "PersistedUidLocator",
    "RecordKind",
    "Sha256",
    "SourceKey",
    "SourceOrdinalLocator",
    "BridgedNetGroup",
    "CompiledStructureC0",
    "NetBridge",
    "NetBridgeKind",
    "NetBridgePin",
    "StructuralChildNetMember",
    "StructuralDefinition",
    "StructuralIdentity",
    "StructuralInstance",
    "StructuralMember",
    "StructuralNet",
    "StructuralTerminal",
    "StructuralTerminalMember",
    "WN_MODEL_OPS",
    "WN_SCHEMA_ROOTS",
)
