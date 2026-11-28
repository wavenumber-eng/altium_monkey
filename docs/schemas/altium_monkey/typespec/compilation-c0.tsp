import "./compiled-view-c0.tsp";
import "./common.tsp";
using TypeSpec.JsonSchema;
namespace Wavenumber.AltiumMonkey.Compilation;

/** Opaque local identity; native source selectors are not model references. */
@minLength(1) scalar CompilationIdentity extends string;
@minLength(1) scalar CompilationReason extends string;
union CompilationNullableText { text: string, absent: null }
model CompilationParameters is Record<string>;
union CompilationKind { design: "design", system: "system" }

model CompilationProject {
  name: CompilationNullableText;
  entry_path: CompilationNullableText;
  parameters: CompilationParameters;
}
/** Base/no-variant compiled facts, distinct from authored source expressions. */
model CompilationComponentBase {
  designator: string;
  logical_designator: string;
  value: string;
  description: string;
  library_ref: string;
  footprint: string;
  parameters: CompilationParameters;
  fitted: boolean;
}
/** Provider declarations are not physical terminal or PCB-pad cardinalities. */
model CompilationAltiumComponent {
  component_kind: string;
  component_kind_value: int32;
  design_item_id: string;
  annotation_state: string;
  annotation_locked: boolean;
  declared_pin_count: Wavenumber.AltiumMonkey.SchCompiledDesign.SignedInt64;
  declared_all_pin_count: Wavenumber.AltiumMonkey.SchCompiledDesign.SignedInt64;
  declared_subpart_count: Wavenumber.AltiumMonkey.SchCompiledDesign.SignedInt64;
}
model CompilationComponent {
  base: CompilationComponentBase;
  includes_in_netlist: boolean;
  includes_in_bom: boolean;
  altium?: CompilationAltiumComponent;
}
model CompilationPin {
  @minLength(1) hardware_designation: string;
  pin_name: CompilationNullableText;
  electrical_type: CompilationNullableText;
}
model CompilationInstance {
  ...Wavenumber.AltiumMonkey.Structural.StructuralInstance;
  component?: CompilationComponent;
}
model CompilationTerminal {
  ...Wavenumber.AltiumMonkey.Structural.StructuralTerminal;
  pin?: CompilationPin;
}
model CompilationNet {
  ...Wavenumber.AltiumMonkey.Structural.StructuralNet;
  naming?: Wavenumber.AltiumMonkey.CompiledView.NetNamingSummary;
}
/** When present, complete-product page scope names a realized drawing page. */
model CompilationIssue {
  source?: Wavenumber.AltiumMonkey.CompiledView.SourceOccurrence;
  target?: Wavenumber.AltiumMonkey.CompiledView.NetOccurrence;
  realized_page_ref?: CompilationIdentity;
  reason: CompilationReason;
}
union CompilationCoverageArea {
  components: "components", terminals: "terminals", schematic: "schematic",
  variants: "variants", boards: "boards",
}
model CompilationCoverageIssue {
  kind: "coverage";
  area: CompilationCoverageArea;
  reason: CompilationReason;
}
model CompilationExactSource {
  status: "exact";
  source_key: Wavenumber.AltiumMonkey.CompiledView.SchematicSourceKey;
}
model CompilationUnavailableSource {
  status: "unavailable";
  document_path: string;
  record_kind: Wavenumber.AltiumMonkey.SchPaintIr.RecordKind;
  observed_unique_id: CompilationNullableText;
  reason: CompilationReason;
}
model CompilationAmbiguousSource {
  status: "ambiguous";
  document_path: string;
  record_kind: Wavenumber.AltiumMonkey.SchPaintIr.RecordKind;
  observed_unique_id: CompilationNullableText;
  reason: CompilationReason;
}
union CompilationSourceEvidence {
  exact: CompilationExactSource, unavailable: CompilationUnavailableSource,
  ambiguous: CompilationAmbiguousSource,
}
/** Failed admission facts have no identity, membership or mutation target. */
model CompilationAdmissionBody {
  @minLength(1) physical_document_key: string;
  source: CompilationSourceEvidence;
}
model CompilationComponentAdmissionIssue {
  kind: "component_admission";
  reason: CompilationReason;
  /** Primary compiled owner only; multipart source bodies retain their own scope. */
  @minLength(1) physical_document_key: string;
  source_bodies: CompilationAdmissionBody[];
  known_component: CompilationComponent;
}
union CompilationDefinitionIssue {
  coverage: CompilationCoverageIssue, admission: CompilationComponentAdmissionIssue,
}
model CompilationPageParent {
  page_ref: CompilationIdentity;
  sheet_symbol: CompilationSourceEvidence;
}
model CompilationAltiumPage {
  physical_instance_path: string;
  channel_index: Wavenumber.AltiumMonkey.SchCompiledDesign.SignedInt64;
  channel_prefix: string;
  channel_alpha: string;
  room_name: string;
  physical_room_name: string;
  document_number: string;
}
model CompilationPage {
  id: CompilationIdentity;
  @minLength(1) document_path: string;
  @minLength(1) physical_document_key: string;
  display_name: string;
  sheet_number: string;
  instance_order: Wavenumber.AltiumMonkey.SchCompiledDesign.SignedInt64;
  parent?: CompilationPageParent;
  altium?: CompilationAltiumPage;
}
model CompilationAuthoredComponent {
  designator: string;
  value: string;
  description: string;
  library_ref: string;
  footprint: string;
  parameters: CompilationParameters;
}
model CompilationBody {
  id: CompilationIdentity;
  page_ref: CompilationIdentity;
  source: CompilationSourceEvidence;
  instance_binding: Wavenumber.AltiumMonkey.CompiledView.InstanceBinding;
  part: int32;
  display_mode: int32;
  authored: CompilationAuthoredComponent;
}
union CompilationContactRole {
  pin: "component_pin", port: "port", sheetEntry: "sheet_entry",
  harnessEntry: "harness_entry", powerPort: "power_port",
}
model CompilationExactTerminal { status: "exact"; terminal_ref: CompilationIdentity; }
union CompilationTerminalBinding {
  exact: CompilationExactTerminal,
  unresolved: Wavenumber.AltiumMonkey.CompiledView.Unresolved,
  ambiguous: Wavenumber.AltiumMonkey.CompiledView.Ambiguous,
  notApplicable: Wavenumber.AltiumMonkey.CompiledView.NotApplicable,
}
model CompilationContact {
  id: CompilationIdentity;
  page_ref: CompilationIdentity;
  source: CompilationSourceEvidence;
  body_ref?: CompilationIdentity;
  role: CompilationContactRole;
  name: string;
  hardware_designation: string;
  terminal_binding: CompilationTerminalBinding;
}
model CompilationIsland {
  id: CompilationIdentity;
  page_ref: CompilationIdentity;
  name: string;
  qualified_name: string;
  aliases: string[];
  contact_refs: CompilationIdentity[];
  net_binding: Wavenumber.AltiumMonkey.CompiledView.NetBinding;
}
model CompilationHierarchyLink {
  parent_contact_ref: CompilationIdentity;
  child_contact_ref: CompilationIdentity;
}
model CompilationSchematic {
  pages: CompilationPage[];
  bodies: CompilationBody[];
  contacts: CompilationContact[];
  local_islands: CompilationIsland[];
  hierarchy_links: CompilationHierarchyLink[];
  issues: Wavenumber.AltiumMonkey.CompiledView.LocalIssue[];
}
model CompilationFieldContext {
  @minLength(1) physical_document_key: string;
  net_ref: CompilationIdentity;
  effective_value: string;
  removed: boolean;
}
model CompilationField {
  source_key: Wavenumber.AltiumMonkey.CompiledView.SchematicSourceKey;
  field: Wavenumber.AltiumMonkey.CompiledView.NameField;
  raw_value: string;
  contexts: CompilationFieldContext[];
}
model CompilationSourceBinding {
  source_key: Wavenumber.AltiumMonkey.CompiledView.SchematicSourceKey;
  @minLength(1) physical_document_key: string;
  targets: Wavenumber.AltiumMonkey.CompiledView.LocalElectricalTarget[];
  issues: Wavenumber.AltiumMonkey.CompiledView.LocalIssue[];
}
model CompilationNativeDiagnostic {
  severity: string;
  code: string;
  message: string;
  native_owner_kind: string;
  native_owner_key: CompilationNullableText;
  /** Original opaque diagnostic source_id; not an owner or governed model ref. */
  native_source_key: CompilationNullableText;
}
model CompilationDesignSource {
  kind: "design";
  entry_path: string;
  compile_context: Wavenumber.AltiumMonkey.CompiledView.CompileContext;
  fields: CompilationField[];
  source_bindings: CompilationSourceBinding[];
  naming_gaps: Wavenumber.AltiumMonkey.CompiledView.NamingGap[];
  diagnostics: CompilationNativeDiagnostic[];
}
union CompilationDefinitionSource {
  design: CompilationDesignSource, system: Wavenumber.AltiumMonkey.CompiledView.SystemSource,
}
model CompilationVariantChange {
  instance_ref: CompilationIdentity;
  fitted?: boolean;
  value?: string;
  footprint?: string;
  parameters?: CompilationParameters;
}
model CompilationVariant {
  @minLength(1) name: string;
  parameters: CompilationParameters;
  changes: CompilationVariantChange[];
  issues: Wavenumber.AltiumMonkey.CompiledView.LocalIssue[];
}
model CompilationBoardPlacement {
  designator: string;
  value: string;
  footprint: string;
  description: string;
  parameters: CompilationParameters;
  layer: string;
  center_x: float64;
  center_y: float64;
  rotation: float64;
  instance_binding: Wavenumber.AltiumMonkey.CompiledView.InstanceBinding;
}
union CompilationPositionMode { pickPlace: "altium-pick-place", component: "component-origin" }
model CompilationAvailableBoard {
  status: "available";
  @minLength(1) document_path: string;
  units: "mm";
  position_mode: CompilationPositionMode;
  placements: CompilationBoardPlacement[];
  issues: Wavenumber.AltiumMonkey.CompiledView.LocalIssue[];
}
model CompilationUnavailableBoard {
  status: "unavailable";
  @minLength(1) document_path: string;
  reason: CompilationReason;
}
union CompilationBoard { available: CompilationAvailableBoard, unavailable: CompilationUnavailableBoard }
model CompilationDefinition {
  id: CompilationIdentity;
  kind: CompilationKind;
  instances: CompilationInstance[];
  terminals: CompilationTerminal[];
  nets: CompilationNet[];
  /** Net-tie components (kinds 3 and 4); the nets they join stay separate. */
  net_bridges: Wavenumber.AltiumMonkey.Structural.NetBridge[];
  bridged_groups: Wavenumber.AltiumMonkey.Structural.BridgedNetGroup[];
  project?: CompilationProject;
  selected_variant: CompilationNullableText;
  variants: CompilationVariant[];
  source?: CompilationDefinitionSource;
  schematic?: CompilationSchematic;
  boards: CompilationBoard[];
  issues: CompilationDefinitionIssue[];
}
/** Shared compiled product: natural Design or System root, one electrical owner. */
@jsonSchema @id("urn:altium-monkey:schema:compilation_c0")
model CompilationC0 {
  schema: "altium_monkey.compilation.c0";
  root_definition_ref: CompilationIdentity;
  definitions: CompilationDefinition[];
  issues: CompilationIssue[];
}
/** Keep drawing scope separate from the historical physical query result. */
@jsonSchema @id("urn:altium-monkey:schema:realized_source_selection_c0")
model RealizedSourceSelectionC0 {
  schema: "altium_monkey.realized_source_selection.c0";
  realized_page_ref: CompilationIdentity;
  physical_selection: Wavenumber.AltiumMonkey.CompiledView.SourceSelectionC0;
}
model RealizedSourceOccurrence {
  source: Wavenumber.AltiumMonkey.CompiledView.SourceOccurrence;
  realized_page_ref: Wavenumber.AltiumMonkey.CompiledView.NullableIdentity;
}
@jsonSchema @id("urn:altium-monkey:schema:realized_net_sources_c0")
model RealizedNetSourcesC0 {
  schema: "altium_monkey.realized_net_sources.c0";
  target: Wavenumber.AltiumMonkey.CompiledView.NetOccurrence;
  sources: RealizedSourceOccurrence[];
  issues: CompilationIssue[];
}
