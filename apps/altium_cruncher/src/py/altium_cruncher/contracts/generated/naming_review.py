"""Generated from src/tsp/altium_cruncher/outputs/naming-review.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

NamingReviewA0 = TypedDict("NamingReviewA0", {
    "schema": "Literal[\"altium_cruncher.naming_review.a0\"]",
    "compiled_view_file": "str",
    "selection": NotRequired["ImportedSourceSelectionC0"],
    "explanations": "list[ImportedNetExplanationC0]",
    "observations": "list[ReviewObservation]",
}, closed=True)

ReviewObservation = TypedDict("ReviewObservation", {
    "code": "ReviewCode",
    "target": NotRequired["NetOccurrence"],
    "field": NotRequired["FieldKey"],
    "source": NotRequired["SourceOccurrence"],
    "reason": "str",
}, closed=True)

NetOccurrence = TypedDict("NetOccurrence", {
    "instance_path": "list[Identity]",
    "net_ref": "Identity",
}, closed=True)

FieldKey = TypedDict("FieldKey", {
    "definition_ref": "Identity",
    "source_key": "SchematicSourceKey",
    "field": "NameField",
}, closed=True)

SourceOccurrence = TypedDict("SourceOccurrence", {
    "instance_path": "list[Identity]",
    "source_key": "CompiledSourceKey",
}, closed=True)

SchematicSourceKey = TypedDict("SchematicSourceKey", {
    "kind": "Literal[\"schematic\"]",
    "document_path": "str",
    "locator": "OwnedSourceLocator",
}, closed=True)

SystemSourceKey = TypedDict("SystemSourceKey", {
    "kind": "Literal[\"system\"]",
    "document_path": "str",
    "object_kind": "SystemObjectKind",
    "owner_path": "list[int]",
}, closed=True)

SystemDrawingSourceKey = TypedDict("SystemDrawingSourceKey", {
    "kind": "Literal[\"system_drawing\"]",
    "document_path": "str",
    "page_member": "str",
    "item_id": "int",
}, closed=True)

PersistedUidLocator = TypedDict("PersistedUidLocator", {
    "kind": "Literal[\"persisted_uid\"]",
    "owner_source_key": "NullableSourceKey",
    "record_kind": "RecordKind",
    "unique_id": "str",
}, closed=True)

SourceOrdinalLocator = TypedDict("SourceOrdinalLocator", {
    "kind": "Literal[\"source_ordinal\"]",
    "owner_source_key": "NullableSourceKey",
    "record_kind": "RecordKind",
    "source_ordinal": "Nat",
}, closed=True)

ImportedSourceSelectionC0 = TypedDict("ImportedSourceSelectionC0", {
    "schema": "Literal[\"altium_monkey.source_selection.c0\"]",
    "selected": "ImportedSourceSelectionC0_SourceOccurrence",
    "page_ref": "ImportedSourceSelectionC0_NullableIdentity",
    "expansion_complete": "bool",
    "pins": "list[ImportedSourceSelectionC0_EndpointExplanation]",
    "links": "list[ImportedSourceSelectionC0_LinkExplanation]",
    "fields": "list[ImportedSourceSelectionC0_FieldExplanation]",
    "nets": "list[ImportedSourceSelectionC0_NetOccurrence]",
    "issues": "list[ImportedSourceSelectionC0_QueryIssue]",
}, closed=True)

ImportedSourceSelectionC0_SourceOccurrence = TypedDict("ImportedSourceSelectionC0_SourceOccurrence", {
    "instance_path": "list[ImportedSourceSelectionC0_Identity]",
    "source_key": "ImportedSourceSelectionC0_CompiledSourceKey",
}, closed=True)

ImportedSourceSelectionC0_EndpointExplanation = TypedDict("ImportedSourceSelectionC0_EndpointExplanation", {
    "source": "ImportedSourceSelectionC0_SourceOccurrence",
    "module": "ImportedSourceSelectionC0_NullableText",
    "connector": "ImportedSourceSelectionC0_NullableText",
    "pin_number": "ImportedSourceSelectionC0_NullableText",
    "pin_name": "ImportedSourceSelectionC0_NullableText",
    "snapshot_name": "ImportedSourceSelectionC0_NullableText",
    "resolved_snapshot_name": "ImportedSourceSelectionC0_NullableText",
    "child_binding": "ImportedSourceSelectionC0_QueryTerminalBinding",
    "system_net_binding": "ImportedSourceSelectionC0_QueryNetBinding",
    "child_net": "ImportedSourceSelectionC0_NullableChildNetSummary",
}, closed=True)

ImportedSourceSelectionC0_LinkExplanation = TypedDict("ImportedSourceSelectionC0_LinkExplanation", {
    "source": "ImportedSourceSelectionC0_SourceOccurrence",
    "connection_source": "ImportedSourceSelectionC0_SourceOccurrence",
    "connection_designator": "ImportedSourceSelectionC0_NullableText",
    "defined_name": "ImportedSourceSelectionC0_NullableName",
    "derived_name": "ImportedSourceSelectionC0_NullableName",
    "effective_name": "ImportedSourceSelectionC0_NullableName",
    "endpoints": "list[ImportedSourceSelectionC0_ExplainedLinkEndpoint]",
    "system_net_binding": "ImportedSourceSelectionC0_QueryNetBinding",
}, closed=True)

ImportedSourceSelectionC0_FieldExplanation = TypedDict("ImportedSourceSelectionC0_FieldExplanation", {
    "key": "ImportedSourceSelectionC0_FieldKey",
    "project_path": "str",
    "raw_value": "str",
    "impacts": "list[ImportedSourceSelectionC0_FieldImpact]",
}, closed=True)

ImportedSourceSelectionC0_NetOccurrence = TypedDict("ImportedSourceSelectionC0_NetOccurrence", {
    "instance_path": "list[ImportedSourceSelectionC0_Identity]",
    "net_ref": "ImportedSourceSelectionC0_Identity",
}, closed=True)

ImportedSourceSelectionC0_QueryIssue = TypedDict("ImportedSourceSelectionC0_QueryIssue", {
    "source": NotRequired["ImportedSourceSelectionC0_SourceOccurrence"],
    "target": NotRequired["ImportedSourceSelectionC0_NetOccurrence"],
    "page_ref": NotRequired["ImportedSourceSelectionC0_Identity"],
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_FieldKey = TypedDict("ImportedSourceSelectionC0_FieldKey", {
    "definition_ref": "ImportedSourceSelectionC0_Identity",
    "source_key": "ImportedSourceSelectionC0_SchematicSourceKey",
    "field": "ImportedSourceSelectionC0_NameField",
}, closed=True)

ImportedSourceSelectionC0_FieldImpact = TypedDict("ImportedSourceSelectionC0_FieldImpact", {
    "target": "ImportedSourceSelectionC0_NetOccurrence",
    "project_path": "str",
    "name": "ImportedSourceSelectionC0_NullableText",
    "page_ref": "ImportedSourceSelectionC0_NullableIdentity",
    "physical_document_key": "str",
    "effective_value": "str",
    "removed": "bool",
}, closed=True)

ImportedSourceSelectionC0_SchematicSourceKey = TypedDict("ImportedSourceSelectionC0_SchematicSourceKey", {
    "kind": "Literal[\"schematic\"]",
    "document_path": "str",
    "locator": "ImportedSourceSelectionC0_OwnedSourceLocator",
}, closed=True)

ImportedSourceSelectionC0_SystemSourceKey = TypedDict("ImportedSourceSelectionC0_SystemSourceKey", {
    "kind": "Literal[\"system\"]",
    "document_path": "str",
    "object_kind": "ImportedSourceSelectionC0_SystemObjectKind",
    "owner_path": "list[int]",
}, closed=True)

ImportedSourceSelectionC0_SystemDrawingSourceKey = TypedDict("ImportedSourceSelectionC0_SystemDrawingSourceKey", {
    "kind": "Literal[\"system_drawing\"]",
    "document_path": "str",
    "page_member": "str",
    "item_id": "int",
}, closed=True)

ImportedSourceSelectionC0_ExactQueryTerminal = TypedDict("ImportedSourceSelectionC0_ExactQueryTerminal", {
    "status": "Literal[\"exact\"]",
    "target": "ImportedSourceSelectionC0_TerminalOccurrence",
}, closed=True)

ImportedSourceSelectionC0_Unresolved = TypedDict("ImportedSourceSelectionC0_Unresolved", {
    "status": "Literal[\"unresolved\"]",
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_Ambiguous = TypedDict("ImportedSourceSelectionC0_Ambiguous", {
    "status": "Literal[\"ambiguous\"]",
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_NotApplicable = TypedDict("ImportedSourceSelectionC0_NotApplicable", {
    "status": "Literal[\"not_applicable\"]",
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_ExactQueryNet = TypedDict("ImportedSourceSelectionC0_ExactQueryNet", {
    "status": "Literal[\"exact\"]",
    "target": "ImportedSourceSelectionC0_NetOccurrence",
}, closed=True)

ImportedSourceSelectionC0_ChildNetSummary = TypedDict("ImportedSourceSelectionC0_ChildNetSummary", {
    "target": "ImportedSourceSelectionC0_NetOccurrence",
    "project_path": "str",
    "name": "ImportedSourceSelectionC0_NullableText",
    "naming": "ImportedSourceSelectionC0_NetNamingSummary",
    "naming_complete": "bool",
}, closed=True)

ImportedSourceSelectionC0_PresentEndpointExplanation = TypedDict("ImportedSourceSelectionC0_PresentEndpointExplanation", {
    "status": "Literal[\"present\"]",
    "endpoint": "ImportedSourceSelectionC0_EndpointExplanation",
}, closed=True)

ImportedSourceSelectionC0_NoPinEndpoint = TypedDict("ImportedSourceSelectionC0_NoPinEndpoint", {
    "status": "Literal[\"no_pin\"]",
}, closed=True)

ImportedSourceSelectionC0_UnresolvedEndpoint = TypedDict("ImportedSourceSelectionC0_UnresolvedEndpoint", {
    "status": "Literal[\"unresolved\"]",
    "source_pin_id": "ImportedSourceSelectionC0_NullableNativePinId",
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_AmbiguousEndpoint = TypedDict("ImportedSourceSelectionC0_AmbiguousEndpoint", {
    "status": "Literal[\"ambiguous\"]",
    "source_pin_id": "int",
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_TerminalOccurrence = TypedDict("ImportedSourceSelectionC0_TerminalOccurrence", {
    "instance_path": "list[ImportedSourceSelectionC0_Identity]",
    "terminal_ref": "ImportedSourceSelectionC0_Identity",
}, closed=True)

ImportedSourceSelectionC0_NetNamingSummary = TypedDict("ImportedSourceSelectionC0_NetNamingSummary", {
    "auto_named": "bool",
    "aliases": "list[str]",
    "original_name": "ImportedSourceSelectionC0_NullableText",
    "override_name": "ImportedSourceSelectionC0_NullableText",
    "origin": "ImportedSourceSelectionC0_NamingOrigin",
}, closed=True)

ImportedSourceSelectionC0_PersistedUidLocator = TypedDict("ImportedSourceSelectionC0_PersistedUidLocator", {
    "kind": "Literal[\"persisted_uid\"]",
    "owner_source_key": "ImportedSourceSelectionC0_NullableSourceKey",
    "record_kind": "ImportedSourceSelectionC0_RecordKind",
    "unique_id": "str",
}, closed=True)

ImportedSourceSelectionC0_SourceOrdinalLocator = TypedDict("ImportedSourceSelectionC0_SourceOrdinalLocator", {
    "kind": "Literal[\"source_ordinal\"]",
    "owner_source_key": "ImportedSourceSelectionC0_NullableSourceKey",
    "record_kind": "ImportedSourceSelectionC0_RecordKind",
    "source_ordinal": "ImportedSourceSelectionC0_Nat",
}, closed=True)

ImportedSourceSelectionC0_KnownNamingOrigin = TypedDict("ImportedSourceSelectionC0_KnownNamingOrigin", {
    "status": "Literal[\"known\"]",
    "kind": "ImportedSourceSelectionC0_NamingOriginKind",
    "winning_field": NotRequired["ImportedSourceSelectionC0_LocalWinningField"],
}, closed=True)

ImportedSourceSelectionC0_UnavailableNamingOrigin = TypedDict("ImportedSourceSelectionC0_UnavailableNamingOrigin", {
    "status": "Literal[\"unavailable\"]",
    "reason": "ImportedSourceSelectionC0_Reason",
}, closed=True)

ImportedSourceSelectionC0_LocalWinningField = TypedDict("ImportedSourceSelectionC0_LocalWinningField", {
    "source_key": "ImportedSourceSelectionC0_SchematicSourceKey",
    "field": "ImportedSourceSelectionC0_NameField",
}, closed=True)

ImportedNetExplanationC0 = TypedDict("ImportedNetExplanationC0", {
    "schema": "Literal[\"altium_monkey.net_explanation.c0\"]",
    "target": "ImportedNetExplanationC0_NetOccurrence",
    "primary_name": "ImportedNetExplanationC0_NullableText",
    "system_links": "list[ImportedNetExplanationC0_LinkExplanation]",
    "design_nets": "list[ImportedNetExplanationC0_ChildNetSummary]",
    "fields": "list[ImportedNetExplanationC0_FieldExplanation]",
    "issues": "list[ImportedNetExplanationC0_QueryIssue]",
}, closed=True)

ImportedNetExplanationC0_NetOccurrence = TypedDict("ImportedNetExplanationC0_NetOccurrence", {
    "instance_path": "list[ImportedNetExplanationC0_Identity]",
    "net_ref": "ImportedNetExplanationC0_Identity",
}, closed=True)

ImportedNetExplanationC0_LinkExplanation = TypedDict("ImportedNetExplanationC0_LinkExplanation", {
    "source": "ImportedNetExplanationC0_SourceOccurrence",
    "connection_source": "ImportedNetExplanationC0_SourceOccurrence",
    "connection_designator": "ImportedNetExplanationC0_NullableText",
    "defined_name": "ImportedNetExplanationC0_NullableName",
    "derived_name": "ImportedNetExplanationC0_NullableName",
    "effective_name": "ImportedNetExplanationC0_NullableName",
    "endpoints": "list[ImportedNetExplanationC0_ExplainedLinkEndpoint]",
    "system_net_binding": "ImportedNetExplanationC0_QueryNetBinding",
}, closed=True)

ImportedNetExplanationC0_ChildNetSummary = TypedDict("ImportedNetExplanationC0_ChildNetSummary", {
    "target": "ImportedNetExplanationC0_NetOccurrence",
    "project_path": "str",
    "name": "ImportedNetExplanationC0_NullableText",
    "naming": "ImportedNetExplanationC0_NetNamingSummary",
    "naming_complete": "bool",
}, closed=True)

ImportedNetExplanationC0_FieldExplanation = TypedDict("ImportedNetExplanationC0_FieldExplanation", {
    "key": "ImportedNetExplanationC0_FieldKey",
    "project_path": "str",
    "raw_value": "str",
    "impacts": "list[ImportedNetExplanationC0_FieldImpact]",
}, closed=True)

ImportedNetExplanationC0_QueryIssue = TypedDict("ImportedNetExplanationC0_QueryIssue", {
    "source": NotRequired["ImportedNetExplanationC0_SourceOccurrence"],
    "target": NotRequired["ImportedNetExplanationC0_NetOccurrence"],
    "page_ref": NotRequired["ImportedNetExplanationC0_Identity"],
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_SourceOccurrence = TypedDict("ImportedNetExplanationC0_SourceOccurrence", {
    "instance_path": "list[ImportedNetExplanationC0_Identity]",
    "source_key": "ImportedNetExplanationC0_CompiledSourceKey",
}, closed=True)

ImportedNetExplanationC0_NetNamingSummary = TypedDict("ImportedNetExplanationC0_NetNamingSummary", {
    "auto_named": "bool",
    "aliases": "list[str]",
    "original_name": "ImportedNetExplanationC0_NullableText",
    "override_name": "ImportedNetExplanationC0_NullableText",
    "origin": "ImportedNetExplanationC0_NamingOrigin",
}, closed=True)

ImportedNetExplanationC0_FieldKey = TypedDict("ImportedNetExplanationC0_FieldKey", {
    "definition_ref": "ImportedNetExplanationC0_Identity",
    "source_key": "ImportedNetExplanationC0_SchematicSourceKey",
    "field": "ImportedNetExplanationC0_NameField",
}, closed=True)

ImportedNetExplanationC0_FieldImpact = TypedDict("ImportedNetExplanationC0_FieldImpact", {
    "target": "ImportedNetExplanationC0_NetOccurrence",
    "project_path": "str",
    "name": "ImportedNetExplanationC0_NullableText",
    "page_ref": "ImportedNetExplanationC0_NullableIdentity",
    "physical_document_key": "str",
    "effective_value": "str",
    "removed": "bool",
}, closed=True)

ImportedNetExplanationC0_PresentEndpointExplanation = TypedDict("ImportedNetExplanationC0_PresentEndpointExplanation", {
    "status": "Literal[\"present\"]",
    "endpoint": "ImportedNetExplanationC0_EndpointExplanation",
}, closed=True)

ImportedNetExplanationC0_NoPinEndpoint = TypedDict("ImportedNetExplanationC0_NoPinEndpoint", {
    "status": "Literal[\"no_pin\"]",
}, closed=True)

ImportedNetExplanationC0_UnresolvedEndpoint = TypedDict("ImportedNetExplanationC0_UnresolvedEndpoint", {
    "status": "Literal[\"unresolved\"]",
    "source_pin_id": "ImportedNetExplanationC0_NullableNativePinId",
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_AmbiguousEndpoint = TypedDict("ImportedNetExplanationC0_AmbiguousEndpoint", {
    "status": "Literal[\"ambiguous\"]",
    "source_pin_id": "int",
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_ExactQueryNet = TypedDict("ImportedNetExplanationC0_ExactQueryNet", {
    "status": "Literal[\"exact\"]",
    "target": "ImportedNetExplanationC0_NetOccurrence",
}, closed=True)

ImportedNetExplanationC0_Unresolved = TypedDict("ImportedNetExplanationC0_Unresolved", {
    "status": "Literal[\"unresolved\"]",
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_Ambiguous = TypedDict("ImportedNetExplanationC0_Ambiguous", {
    "status": "Literal[\"ambiguous\"]",
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_NotApplicable = TypedDict("ImportedNetExplanationC0_NotApplicable", {
    "status": "Literal[\"not_applicable\"]",
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_SchematicSourceKey = TypedDict("ImportedNetExplanationC0_SchematicSourceKey", {
    "kind": "Literal[\"schematic\"]",
    "document_path": "str",
    "locator": "ImportedNetExplanationC0_OwnedSourceLocator",
}, closed=True)

ImportedNetExplanationC0_SystemSourceKey = TypedDict("ImportedNetExplanationC0_SystemSourceKey", {
    "kind": "Literal[\"system\"]",
    "document_path": "str",
    "object_kind": "ImportedNetExplanationC0_SystemObjectKind",
    "owner_path": "list[int]",
}, closed=True)

ImportedNetExplanationC0_SystemDrawingSourceKey = TypedDict("ImportedNetExplanationC0_SystemDrawingSourceKey", {
    "kind": "Literal[\"system_drawing\"]",
    "document_path": "str",
    "page_member": "str",
    "item_id": "int",
}, closed=True)

ImportedNetExplanationC0_EndpointExplanation = TypedDict("ImportedNetExplanationC0_EndpointExplanation", {
    "source": "ImportedNetExplanationC0_SourceOccurrence",
    "module": "ImportedNetExplanationC0_NullableText",
    "connector": "ImportedNetExplanationC0_NullableText",
    "pin_number": "ImportedNetExplanationC0_NullableText",
    "pin_name": "ImportedNetExplanationC0_NullableText",
    "snapshot_name": "ImportedNetExplanationC0_NullableText",
    "resolved_snapshot_name": "ImportedNetExplanationC0_NullableText",
    "child_binding": "ImportedNetExplanationC0_QueryTerminalBinding",
    "system_net_binding": "ImportedNetExplanationC0_QueryNetBinding",
    "child_net": "ImportedNetExplanationC0_NullableChildNetSummary",
}, closed=True)

ImportedNetExplanationC0_KnownNamingOrigin = TypedDict("ImportedNetExplanationC0_KnownNamingOrigin", {
    "status": "Literal[\"known\"]",
    "kind": "ImportedNetExplanationC0_NamingOriginKind",
    "winning_field": NotRequired["ImportedNetExplanationC0_LocalWinningField"],
}, closed=True)

ImportedNetExplanationC0_UnavailableNamingOrigin = TypedDict("ImportedNetExplanationC0_UnavailableNamingOrigin", {
    "status": "Literal[\"unavailable\"]",
    "reason": "ImportedNetExplanationC0_Reason",
}, closed=True)

ImportedNetExplanationC0_LocalWinningField = TypedDict("ImportedNetExplanationC0_LocalWinningField", {
    "source_key": "ImportedNetExplanationC0_SchematicSourceKey",
    "field": "ImportedNetExplanationC0_NameField",
}, closed=True)

ImportedNetExplanationC0_PersistedUidLocator = TypedDict("ImportedNetExplanationC0_PersistedUidLocator", {
    "kind": "Literal[\"persisted_uid\"]",
    "owner_source_key": "ImportedNetExplanationC0_NullableSourceKey",
    "record_kind": "ImportedNetExplanationC0_RecordKind",
    "unique_id": "str",
}, closed=True)

ImportedNetExplanationC0_SourceOrdinalLocator = TypedDict("ImportedNetExplanationC0_SourceOrdinalLocator", {
    "kind": "Literal[\"source_ordinal\"]",
    "owner_source_key": "ImportedNetExplanationC0_NullableSourceKey",
    "record_kind": "ImportedNetExplanationC0_RecordKind",
    "source_ordinal": "ImportedNetExplanationC0_Nat",
}, closed=True)

ImportedNetExplanationC0_ExactQueryTerminal = TypedDict("ImportedNetExplanationC0_ExactQueryTerminal", {
    "status": "Literal[\"exact\"]",
    "target": "ImportedNetExplanationC0_TerminalOccurrence",
}, closed=True)

ImportedNetExplanationC0_TerminalOccurrence = TypedDict("ImportedNetExplanationC0_TerminalOccurrence", {
    "instance_path": "list[ImportedNetExplanationC0_Identity]",
    "terminal_ref": "ImportedNetExplanationC0_Identity",
}, closed=True)

ReviewCode = Literal["naming_origin_unavailable"] | Literal["generated_naming_origin"] | Literal["differing_authored_values"] | Literal["transformed_authored_value"] | Literal["incomplete_naming_coverage"] | Literal["shared_source_impacts"] | Literal["unsupported_execution_selector"] | Literal["no_editable_field"] | Literal["collision_unassessed"] | Literal["source_resolution_issue"]
Identity = str
NameField = Literal["Name"] | Literal["Text"]
CompiledSourceKey = SchematicSourceKey | SystemSourceKey | SystemDrawingSourceKey
OwnedSourceLocator = PersistedUidLocator | SourceOrdinalLocator
SystemObjectKind = Literal["module"] | Literal["entry"] | Literal["pin"] | Literal["connection"] | Literal["physical_connection"] | Literal["pin_pair"]
SourceKey = str
NullableSourceKey = SourceKey | None
RecordKind = Literal["line"] | Literal["rectangle"] | Literal["round_rectangle"] | Literal["ellipse"] | Literal["arc"] | Literal["elliptical_arc"] | Literal["polygon"] | Literal["polyline"] | Literal["bezier"] | Literal["pie_chart"] | Literal["component"] | Literal["pin"] | Literal["ieee_symbol"] | Literal["label"] | Literal["parameter"] | Literal["designator"] | Literal["image"] | Literal["note"] | Literal["text_frame"] | Literal["wire"] | Literal["bus"] | Literal["bus_entry"] | Literal["junction"] | Literal["net_label"] | Literal["power_port"] | Literal["port"] | Literal["no_erc"] | Literal["sheet_symbol"] | Literal["sheet_entry"] | Literal["sheet"] | Literal["sheet_name"] | Literal["file_name"] | Literal["implementation_list"] | Literal["implementation"] | Literal["map_definer"] | Literal["harness_connector"] | Literal["harness_entry"] | Literal["harness_type"] | Literal["signal_harness"] | Literal["harness_splice"] | Literal["harness_layout_label"] | Literal["harness_layout_connection_point"] | Literal["harness_bundle"] | Literal["harness_covering"] | Literal["template"] | Literal["parameter_set"] | Literal["compile_mask"] | Literal["blanket"] | Literal["hyperlink"] | Literal["file_header"] | Literal["map_definer_list"] | Literal["impl_params"]
Nat = int
ImportedSourceSelectionC0_Identity = str
ImportedSourceSelectionC0_NullableIdentity = ImportedSourceSelectionC0_Identity | None
ImportedSourceSelectionC0_CompiledSourceKey = ImportedSourceSelectionC0_SchematicSourceKey | ImportedSourceSelectionC0_SystemSourceKey | ImportedSourceSelectionC0_SystemDrawingSourceKey
ImportedSourceSelectionC0_NullableText = str | None
ImportedSourceSelectionC0_QueryTerminalBinding = ImportedSourceSelectionC0_ExactQueryTerminal | ImportedSourceSelectionC0_Unresolved | ImportedSourceSelectionC0_Ambiguous | ImportedSourceSelectionC0_NotApplicable
ImportedSourceSelectionC0_QueryNetBinding = ImportedSourceSelectionC0_ExactQueryNet | ImportedSourceSelectionC0_Unresolved | ImportedSourceSelectionC0_Ambiguous | ImportedSourceSelectionC0_NotApplicable
ImportedSourceSelectionC0_NullableChildNetSummary = ImportedSourceSelectionC0_ChildNetSummary | None
ImportedSourceSelectionC0_NonemptyName = str
ImportedSourceSelectionC0_NullableName = ImportedSourceSelectionC0_NonemptyName | None
ImportedSourceSelectionC0_ExplainedLinkEndpoint = ImportedSourceSelectionC0_PresentEndpointExplanation | ImportedSourceSelectionC0_NoPinEndpoint | ImportedSourceSelectionC0_UnresolvedEndpoint | ImportedSourceSelectionC0_AmbiguousEndpoint
ImportedSourceSelectionC0_Reason = str
ImportedSourceSelectionC0_NameField = Literal["Name"] | Literal["Text"]
ImportedSourceSelectionC0_OwnedSourceLocator = ImportedSourceSelectionC0_PersistedUidLocator | ImportedSourceSelectionC0_SourceOrdinalLocator
ImportedSourceSelectionC0_SystemObjectKind = Literal["module"] | Literal["entry"] | Literal["pin"] | Literal["connection"] | Literal["physical_connection"] | Literal["pin_pair"]
ImportedSourceSelectionC0_NullableNativePinId = int | None
ImportedSourceSelectionC0_NamingOrigin = ImportedSourceSelectionC0_KnownNamingOrigin | ImportedSourceSelectionC0_UnavailableNamingOrigin
ImportedSourceSelectionC0_SourceKey = str
ImportedSourceSelectionC0_NullableSourceKey = ImportedSourceSelectionC0_SourceKey | None
ImportedSourceSelectionC0_RecordKind = Literal["line"] | Literal["rectangle"] | Literal["round_rectangle"] | Literal["ellipse"] | Literal["arc"] | Literal["elliptical_arc"] | Literal["polygon"] | Literal["polyline"] | Literal["bezier"] | Literal["pie_chart"] | Literal["component"] | Literal["pin"] | Literal["ieee_symbol"] | Literal["label"] | Literal["parameter"] | Literal["designator"] | Literal["image"] | Literal["note"] | Literal["text_frame"] | Literal["wire"] | Literal["bus"] | Literal["bus_entry"] | Literal["junction"] | Literal["net_label"] | Literal["power_port"] | Literal["port"] | Literal["no_erc"] | Literal["sheet_symbol"] | Literal["sheet_entry"] | Literal["sheet"] | Literal["sheet_name"] | Literal["file_name"] | Literal["implementation_list"] | Literal["implementation"] | Literal["map_definer"] | Literal["harness_connector"] | Literal["harness_entry"] | Literal["harness_type"] | Literal["signal_harness"] | Literal["harness_splice"] | Literal["harness_layout_label"] | Literal["harness_layout_connection_point"] | Literal["harness_bundle"] | Literal["harness_covering"] | Literal["template"] | Literal["parameter_set"] | Literal["compile_mask"] | Literal["blanket"] | Literal["hyperlink"] | Literal["file_header"] | Literal["map_definer_list"] | Literal["impl_params"]
ImportedSourceSelectionC0_Nat = int
ImportedSourceSelectionC0_NamingOriginKind = Literal["authored"] | Literal["generated"] | Literal["derived"]
ImportedNetExplanationC0_NullableText = str | None
ImportedNetExplanationC0_Identity = str
ImportedNetExplanationC0_NonemptyName = str
ImportedNetExplanationC0_NullableName = ImportedNetExplanationC0_NonemptyName | None
ImportedNetExplanationC0_ExplainedLinkEndpoint = ImportedNetExplanationC0_PresentEndpointExplanation | ImportedNetExplanationC0_NoPinEndpoint | ImportedNetExplanationC0_UnresolvedEndpoint | ImportedNetExplanationC0_AmbiguousEndpoint
ImportedNetExplanationC0_QueryNetBinding = ImportedNetExplanationC0_ExactQueryNet | ImportedNetExplanationC0_Unresolved | ImportedNetExplanationC0_Ambiguous | ImportedNetExplanationC0_NotApplicable
ImportedNetExplanationC0_Reason = str
ImportedNetExplanationC0_CompiledSourceKey = ImportedNetExplanationC0_SchematicSourceKey | ImportedNetExplanationC0_SystemSourceKey | ImportedNetExplanationC0_SystemDrawingSourceKey
ImportedNetExplanationC0_NamingOrigin = ImportedNetExplanationC0_KnownNamingOrigin | ImportedNetExplanationC0_UnavailableNamingOrigin
ImportedNetExplanationC0_NameField = Literal["Name"] | Literal["Text"]
ImportedNetExplanationC0_NullableIdentity = ImportedNetExplanationC0_Identity | None
ImportedNetExplanationC0_NullableNativePinId = int | None
ImportedNetExplanationC0_OwnedSourceLocator = ImportedNetExplanationC0_PersistedUidLocator | ImportedNetExplanationC0_SourceOrdinalLocator
ImportedNetExplanationC0_SystemObjectKind = Literal["module"] | Literal["entry"] | Literal["pin"] | Literal["connection"] | Literal["physical_connection"] | Literal["pin_pair"]
ImportedNetExplanationC0_QueryTerminalBinding = ImportedNetExplanationC0_ExactQueryTerminal | ImportedNetExplanationC0_Unresolved | ImportedNetExplanationC0_Ambiguous | ImportedNetExplanationC0_NotApplicable
ImportedNetExplanationC0_NullableChildNetSummary = ImportedNetExplanationC0_ChildNetSummary | None
ImportedNetExplanationC0_NamingOriginKind = Literal["authored"] | Literal["generated"] | Literal["derived"]
ImportedNetExplanationC0_SourceKey = str
ImportedNetExplanationC0_NullableSourceKey = ImportedNetExplanationC0_SourceKey | None
ImportedNetExplanationC0_RecordKind = Literal["line"] | Literal["rectangle"] | Literal["round_rectangle"] | Literal["ellipse"] | Literal["arc"] | Literal["elliptical_arc"] | Literal["polygon"] | Literal["polyline"] | Literal["bezier"] | Literal["pie_chart"] | Literal["component"] | Literal["pin"] | Literal["ieee_symbol"] | Literal["label"] | Literal["parameter"] | Literal["designator"] | Literal["image"] | Literal["note"] | Literal["text_frame"] | Literal["wire"] | Literal["bus"] | Literal["bus_entry"] | Literal["junction"] | Literal["net_label"] | Literal["power_port"] | Literal["port"] | Literal["no_erc"] | Literal["sheet_symbol"] | Literal["sheet_entry"] | Literal["sheet"] | Literal["sheet_name"] | Literal["file_name"] | Literal["implementation_list"] | Literal["implementation"] | Literal["map_definer"] | Literal["harness_connector"] | Literal["harness_entry"] | Literal["harness_type"] | Literal["signal_harness"] | Literal["harness_splice"] | Literal["harness_layout_label"] | Literal["harness_layout_connection_point"] | Literal["harness_bundle"] | Literal["harness_covering"] | Literal["template"] | Literal["parameter_set"] | Literal["compile_mask"] | Literal["blanket"] | Literal["hyperlink"] | Literal["file_header"] | Literal["map_definer_list"] | Literal["impl_params"]
ImportedNetExplanationC0_Nat = int
