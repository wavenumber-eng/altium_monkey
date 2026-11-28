// Electrical/source relationships over one prepared compilation.
import "./structural-graph-c0.tsp";
import "./sch_paint_ir/source-locators.tsp";
using TypeSpec.JsonSchema;
namespace Wavenumber.AltiumMonkey.CompiledView;

@minLength(1) scalar Identity extends string;
@minLength(1) scalar Reason extends string;
union NullableText { value: string, absent: null }
union NullableIdentity { value: Identity, absent: null }
@minLength(1) scalar NonemptyName extends string;
union NullableName { value: NonemptyName, absent: null }
/** Native logical kinds already admitted by the System source inventory. */
union SystemObjectKind { module: "module", entry: "entry", pin: "pin", connection: "connection", physicalConnection: "physical_connection", pinPair: "pin_pair" }
/** Authored naming field families. Record-kind checks remain semantic. */
union NameField { name: "Name", text: "Text" }
union NamingOriginKind { authored: "authored", generated: "generated", derived: "derived" }
/** Raw native nullable pin side; the NoPin sentinel has its own endpoint kind. */
union NullableNativePinId { value: int32, absent: null }
/** Basis of the Scene-to-authored-source association. A live retained child may
 * provide prepared_source within a checked asserted root composition. Neither
 * value certifies root interconnection provenance, CAD freshness or edit authority.
 */
union AssociationBasis { prepared: "prepared_source", imported: "reference_consistent" }

/** Query paths traverse composite instances from the loaded root. */
model NetOccurrence { instance_path: Identity[]; net_ref: Identity; }
model TerminalOccurrence { instance_path: Identity[]; terminal_ref: Identity; }
/** Stored child path is anchored at its owning System definition. */
model ChildTerminalTarget { instance_path: Identity[]; terminal_ref: Identity; }
union OwnedSourceLocator {
  uid: Wavenumber.AltiumMonkey.SchPaintIr.PersistedUidLocator,
  ordinal: Wavenumber.AltiumMonkey.SchPaintIr.SourceOrdinalLocator,
}
model SchematicSourceKey { kind: "schematic"; document_path: string; locator: OwnedSourceLocator; }
model SystemSourceKey {
  kind: "system";
  document_path: string;
  object_kind: SystemObjectKind;
  @minItems(1) owner_path: int32[];
}
/** Authored MBS drawing item, distinct from a logical pin or connection. */
model SystemDrawingSourceKey { kind: "system_drawing"; document_path: string; page_member: string; item_id: int32; }
union NullableSystemSourceKey { value: SystemSourceKey, absent: null }
union CompiledSourceKey { schematic: SchematicSourceKey, system: SystemSourceKey, drawing: SystemDrawingSourceKey }
model SourceOccurrence { instance_path: Identity[]; source_key: CompiledSourceKey; }
model LocalIssue { source_key?: CompiledSourceKey; reason: Reason; }
model QueryIssue { source?: SourceOccurrence; target?: NetOccurrence; page_ref?: Identity; reason: Reason; }

model Unresolved { status: "unresolved"; reason: Reason; }
model Ambiguous { status: "ambiguous"; reason: Reason; }
model NotApplicable { status: "not_applicable"; reason: Reason; }
model ExactInstance { status: "exact"; instance_ref: Identity; }
model ExactNet { status: "exact"; net_ref: Identity; }
model ExactChildTerminal { status: "exact"; target: ChildTerminalTarget; }
union InstanceBinding { exact: ExactInstance, unresolved: Unresolved, ambiguous: Ambiguous, notApplicable: NotApplicable }
union NetBinding { exact: ExactNet, unresolved: Unresolved, ambiguous: Ambiguous, notApplicable: NotApplicable }
union ChildBinding { exact: ExactChildTerminal, unresolved: Unresolved, ambiguous: Ambiguous, notApplicable: NotApplicable }

model PageOccurrence { id: Identity; document_path: string; physical_document_key: string; }
model FieldContext { page_ref: NullableIdentity; physical_document_key: string; net_ref: Identity; effective_value: string; removed: boolean; }
model AuthoredField { source_key: SchematicSourceKey; field: NameField; raw_value: string; contexts: FieldContext[]; }
/** Null target means an unscoped naming gap in this owning Design definition. */
model NamingGap { net_ref: NullableIdentity; source_key?: SchematicSourceKey; reason: Reason; }
model LocalNetTarget { kind: "net"; net_ref: Identity; }
model LocalTerminalTarget { kind: "terminal"; terminal_ref: Identity; }
model LocalInstanceTarget { kind: "instance"; instance_ref: Identity; }
union LocalElectricalTarget { net: LocalNetTarget, terminal: LocalTerminalTarget, instance: LocalInstanceTarget }
/** Only non-field associations: field object net associations derive from contexts. */
model SourceBinding {
  source_key: SchematicSourceKey;
  page_ref: NullableIdentity;
  physical_document_key: string;
  targets: LocalElectricalTarget[];
  issues: LocalIssue[];
}
@jsonSchema @id("urn:altium-monkey:schema:compiled_schematic_graph_b0")
model CompiledSchematicGraphB0 {
  schema: "altium_monkey.compiled_schematic_graph.b0";
  pages: PageOccurrence[];
  fields: AuthoredField[];
  /** Pin/body/wire/junction associations, only when source evidence is admitted. */
  source_bindings: SourceBinding[];
  naming_gaps: NamingGap[];
  issues: LocalIssue[];
}
model ComponentInfo { instance_ref: Identity; designator: string; }
model TerminalInfo { terminal_ref: Identity; hardware_designation: string; pin_name: NullableText; }
/** Exact source field selected by a retained naming decision, not value equality. */
model LocalWinningField { source_key: SchematicSourceKey; field: NameField; }
model KnownNamingOrigin {
  status: "known";
  /** Origin of original_name before any retained override, not auto_named. */
  kind: NamingOriginKind;
  /** Present only when the actual resolver selected this exact source field. */
  winning_field?: LocalWinningField;
}
model UnavailableNamingOrigin { status: "unavailable"; reason: Reason; }
union NamingOrigin { known: KnownNamingOrigin, unavailable: UnavailableNamingOrigin }
/** Facts copied from the actual compiled_flat row mapped to this canonical net. */
model DesignNetNaming {
  net_ref: Identity;
  auto_named: boolean;
  aliases: string[];
  original_name: NullableText;
  override_name: NullableText;
  origin: NamingOrigin;
}
/** Frozen resolved options already owned by AltiumProjectCompileOptions. */
model KnownCompileContext {
  status: "known";
  /** Existing compiler spelling, including STRICT_HIERARCHICAL and raw modes. */
  hierarchy_mode: string;
  hierarchy_mode_value: int32;
  effective_hierarchy_mode: string;
  allow_port_net_names: boolean;
  allow_sheet_entry_net_names: boolean;
  netlist_single_pin_nets: boolean;
  append_sheet_number_to_local_nets: boolean;
  power_port_names_take_priority: boolean;
  name_nets_hierarchically: boolean;
  auto_sheet_numbering: boolean;
  allow_device_sheet_editing: boolean;
  channel_designator_format: string;
  channel_room_naming_style: int32;
  channel_room_level_separator: string;
  new_indexing_of_sheet_symbols: boolean;
  reorder_documents_on_compile: boolean;
  push_eco_to_annotation_file: boolean;
  /** Actual compiler-deferred inputs; these are not active scope options. */
  deferred_options: string[];
}
model UnavailableCompileContext { status: "unavailable"; reason: Reason; }
union CompileContext { known: KnownCompileContext, unavailable: UnavailableCompileContext }
model DesignSource {
  kind: "design";
  project_path: string;
  components: ComponentInfo[];
  terminals: TerminalInfo[];
  compile_context: CompileContext;
  /** Exactly one row per canonical net in this Design definition. */
  net_naming: DesignNetNaming[];
  schematic_graph: CompiledSchematicGraphB0;
}

model SystemModule { source_key: SystemSourceKey; designator: NullableText; instance_binding: InstanceBinding; }
model SystemEntry { source_key: SystemSourceKey; owner_source_key: SystemSourceKey; designator: NullableText; }
model SystemPin {
  source_key: SystemSourceKey;
  /** Effective native entry association; original maps are not asserted inverses. */
  entry_source_key: NullableSystemSourceKey;
  pin_number: NullableText;
  pin_name: NullableText;
  snapshot_name: NullableText;
  resolved_snapshot_name: NullableText;
  child_binding: ChildBinding;
  system_net_binding: NetBinding;
}
model SystemConnection { source_key: SystemSourceKey; designator: NullableText; }
model PhysicalConnection { source_key: SystemSourceKey; connection_source_key: SystemSourceKey; }
model PresentEndpoint { status: "present"; source_key: SystemSourceKey; }
model NoPinEndpoint { status: "no_pin"; }
/** A missing/null native side is distinct from the persisted NoPin sentinel. */
model UnresolvedEndpoint { status: "unresolved"; source_pin_id: NullableNativePinId; reason: Reason; }
model AmbiguousEndpoint { status: "ambiguous"; source_pin_id: int32; reason: Reason; }
union LinkEndpoint { present: PresentEndpoint, noPin: NoPinEndpoint, unresolved: UnresolvedEndpoint, ambiguous: AmbiguousEndpoint }
model SystemLink {
  source_key: SystemSourceKey;
  physical_connection_source_key: SystemSourceKey;
  @minItems(2) @maxItems(2) endpoints: LinkEndpoint[];
  defined_name: NullableName;
  derived_name: NullableName;
  system_net_binding: NetBinding;
}
/** Native drawing binder evidence, not geometry or canonical electrical membership. */
model SystemDrawingAssociation {
  drawing_source_key: SystemDrawingSourceKey;
  logical_source_keys: SystemSourceKey[];
  issues: LocalIssue[];
}
model SystemSource {
  kind: "system";
  project_path: string;
  modules: SystemModule[];
  entries: SystemEntry[];
  pins: SystemPin[];
  connections: SystemConnection[];
  physical_connections: PhysicalConnection[];
  links: SystemLink[];
  /** Absent means drawing decoding not supplied, never a proven empty page. */
  drawing_associations?: SystemDrawingAssociation[];
  issues: LocalIssue[];
}
union DefinitionSource { design: DesignSource, system: SystemSource }
model CompiledDefinition {
  ...Wavenumber.AltiumMonkey.Structural.StructuralDefinition;
  /** No source supplied for source-independent structural producers. */
  source?: DefinitionSource;
}
@jsonSchema @id("urn:altium-monkey:schema:compiled_view_c0")
model CompiledViewC0 {
  schema: "altium_monkey.compiled_view.c0";
  root_definition_ref: Identity;
  definitions: CompiledDefinition[];
  issues: QueryIssue[];
}
model FieldKey { definition_ref: Identity; source_key: SchematicSourceKey; field: NameField; }
model FieldImpact { target: NetOccurrence; project_path: string; name: NullableText; page_ref: NullableIdentity; physical_document_key: string; effective_value: string; removed: boolean; }
/** Report facts omit the redundant definition-local net_ref. */
model NetNamingSummary { auto_named: boolean; aliases: string[]; original_name: NullableText; override_name: NullableText; origin: NamingOrigin; }
model ChildNetSummary { target: NetOccurrence; project_path: string; name: NullableText; naming: NetNamingSummary; naming_complete: boolean; }
union NullableChildNetSummary { value: ChildNetSummary, absent: null }
model ExactQueryNet { status: "exact"; target: NetOccurrence; }
model ExactQueryTerminal { status: "exact"; target: TerminalOccurrence; }
union QueryNetBinding { exact: ExactQueryNet, unresolved: Unresolved, ambiguous: Ambiguous, notApplicable: NotApplicable }
union QueryTerminalBinding { exact: ExactQueryTerminal, unresolved: Unresolved, ambiguous: Ambiguous, notApplicable: NotApplicable }
model EndpointExplanation {
  source: SourceOccurrence;
  module: NullableText;
  connector: NullableText;
  pin_number: NullableText;
  pin_name: NullableText;
  snapshot_name: NullableText;
  resolved_snapshot_name: NullableText;
  child_binding: QueryTerminalBinding;
  system_net_binding: QueryNetBinding;
  /** Derived from child terminal membership; unavailable when not admitted. */
  child_net: NullableChildNetSummary;
}
model PresentEndpointExplanation { status: "present"; endpoint: EndpointExplanation; }
union ExplainedLinkEndpoint { present: PresentEndpointExplanation, noPin: NoPinEndpoint, unresolved: UnresolvedEndpoint, ambiguous: AmbiguousEndpoint }
model LinkExplanation {
  source: SourceOccurrence;
  connection_source: SourceOccurrence;
  connection_designator: NullableText;
  defined_name: NullableName;
  derived_name: NullableName;
  effective_name: NullableName;
  @minItems(2) @maxItems(2) endpoints: ExplainedLinkEndpoint[];
  system_net_binding: QueryNetBinding;
}
@jsonSchema @id("urn:altium-monkey:schema:source_selection_c0")
model SourceSelectionC0 {
  schema: "altium_monkey.source_selection.c0";
  selected: SourceOccurrence;
  page_ref: NullableIdentity;
  /** Covers enumeration of requested source members, not electrical resolution. */
  expansion_complete: boolean;
  pins: EndpointExplanation[];
  links: LinkExplanation[];
  /** For schematic field selection: raw values and all reverse contexts. */
  fields: FieldExplanation[];
  /** Derived deduplicated targets, for narrowing/selection convenience. */
  nets: NetOccurrence[];
  issues: QueryIssue[];
}
model FieldExplanation {
  key: FieldKey;
  project_path: string;
  raw_value: string;
  /** Every prepared reverse impact, including occurrences outside selected net. */
  impacts: FieldImpact[];
}
@jsonSchema @id("urn:altium-monkey:schema:net_explanation_c0")
model NetExplanationC0 {
  schema: "altium_monkey.net_explanation.c0";
  target: NetOccurrence;
  /** Only a primary actually supplied by the owning electrical definition. */
  primary_name: NullableText;
  system_links: LinkExplanation[];
  design_nets: ChildNetSummary[];
  fields: FieldExplanation[];
  issues: QueryIssue[];
}
/** Source/page pairs suitable for object association, independent of rendering. */
model PageSourceOccurrence { source: SourceOccurrence; page_ref: NullableIdentity; }
@jsonSchema @id("urn:altium-monkey:schema:net_sources_c0")
model NetSourcesC0 {
  schema: "altium_monkey.net_sources.c0";
  target: NetOccurrence;
  sources: PageSourceOccurrence[];
  /** Partial associations remain useful; no visibility/completeness certificate. */
  issues: QueryIssue[];
}

/** Exported bindings refer to one exact serialized PaintIR artifact. */
model PaintBindingScope { instance_path: Identity[]; document_path: string; page_ref: NullableIdentity; page_member?: string; }
union SourceBindingStatus { exact: "exact", partial: "partial", unresolved: "unresolved", ambiguous: "ambiguous", notApplicable: "not_applicable" }
model PaintOccurrenceBinding {
  occurrence_id: Identity;
  /** Describes source association, never electrical or freshness coverage. */
  source_binding_status: SourceBindingStatus;
  /** Usually one source; aggregate drawing items may map to several. */
  source_keys: CompiledSourceKey[];
  issues: LocalIssue[];
}
@jsonSchema @id("urn:altium-monkey:schema:paint_bindings_c0")
model PaintBindingsC0 {
  schema: "altium_monkey.paint_bindings.c0";
  paint_sha256: Wavenumber.AltiumMonkey.SchPaintIr.Sha256;
  scope: PaintBindingScope;
  bindings: PaintOccurrenceBinding[];
  issues: QueryIssue[];
}
@jsonSchema @id("urn:altium-monkey:schema:paint_occurrence_selection_c0")
model PaintOccurrenceSelectionC0 {
  schema: "altium_monkey.paint_occurrence_selection.c0";
  scope: PaintBindingScope;
  occurrence_id: Identity;
  source_binding_status: SourceBindingStatus;
  /** Stamped by the live loader/provider, not trusted from exported sidecar text. */
  association_basis: AssociationBasis;
  selections: SourceSelectionC0[];
  issues: QueryIssue[];
}
@jsonSchema @id("urn:altium-monkey:schema:paint_occurrences_for_net_c0")
model PaintOccurrencesForNetC0 {
  schema: "altium_monkey.paint_occurrences_for_net.c0";
  scope: PaintBindingScope;
  target: NetOccurrence;
  association_basis: AssociationBasis;
  occurrence_ids: Identity[];
  issues: QueryIssue[];
}
