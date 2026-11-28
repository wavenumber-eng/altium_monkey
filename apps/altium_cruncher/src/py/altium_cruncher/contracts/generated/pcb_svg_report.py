"""Generated from src/tsp/altium_cruncher/outputs/pcb-svg-report.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

PcbSvgReportA1 = TypedDict("PcbSvgReportA1", {
    "schema": "Literal[\"pcb.svg.report.a1\"]",
    "board": "str",
    "document_path": "str",
    "source": "BoardSource | None",
    "selection": "Literal[\"selected\"] | Literal[\"not_selected\"] | Literal[\"unresolved\"]",
    "outputs": "list[OutputOutcome]",
    "diagnostics": "list[BoardDiagnostic]",
}, closed=True)

BoardSource = TypedDict("BoardSource", {
    "document_revision_sha256": "OriginalByteSha256",
    "logical_source": NotRequired["LogicalSource"],
}, closed=True)

LogicalSource = TypedDict("LogicalSource", {
    "root_path": "str",
    "path": "str",
}, closed=True)

WrittenOutput = TypedDict("WrittenOutput", {
    "kind": "Literal[\"layer\"] | Literal[\"view\"]",
    "name": "str",
    "layers": "list[str]",
    "copper_products": "list[CopperProductOutcome]",
    "diagnostics": "list[OutputDiagnostic]",
    "source_links": "list[PcbSvgSourceLink]",
    "clipping": NotRequired["list[ClippingOutcome]"],
    "status": "Literal[\"written\"]",
    "file": "str",
}, closed=True)

UnavailableOutput = TypedDict("UnavailableOutput", {
    "kind": "Literal[\"layer\"] | Literal[\"view\"]",
    "name": "str",
    "layers": "list[str]",
    "copper_products": "list[CopperProductOutcome]",
    "diagnostics": "list[OutputDiagnostic]",
    "source_links": "list[PcbSvgSourceLink]",
    "clipping": NotRequired["list[ClippingOutcome]"],
    "status": "Literal[\"unavailable\"]",
    "reason": "str",
}, closed=True)

ConfigurationMissingDiagnostic = TypedDict("ConfigurationMissingDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"configuration_missing\"]",
}, closed=True)

ConfigurationInvalidDiagnostic = TypedDict("ConfigurationInvalidDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"configuration_invalid\"]",
}, closed=True)

ConfigurationUnsupportedDiagnostic = TypedDict("ConfigurationUnsupportedDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"configuration_unsupported\"]",
}, closed=True)

BoardNotSelectedDiagnostic = TypedDict("BoardNotSelectedDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"board_not_selected\"]",
}, closed=True)

InvalidOutputDestinationDiagnostic = TypedDict("InvalidOutputDestinationDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"invalid_output_destination\"]",
    "option_path": "str",
    "destination": "str",
}, closed=True)

EvidenceUnavailableDiagnostic = TypedDict("EvidenceUnavailableDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"evidence_unavailable\"]",
    "evidence": "Literal[\"logical_source\"] | Literal[\"record_locator\"] | Literal[\"svg_occurrence_links\"]",
    "reason": "Literal[\"not_provided_by_operation\"] | Literal[\"outside_project_root\"] | Literal[\"unverified_source_identity\"]",
}, closed=True)

OperationFailureDiagnostic = TypedDict("OperationFailureDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"operation_failure\"]",
    "stage": "Literal[\"configuration\"] | Literal[\"source\"] | Literal[\"query\"] | Literal[\"render\"]",
    "failure_kind": "OperationFailureKind",
    "source": NotRequired["LocatedEvidence"],
}, closed=True)

PcbOperationDiagnostic = TypedDict("PcbOperationDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"pcb_operation\"]",
    "source": "LocatedEvidence | None",
    "error_kind": "PcbOperationErrorKind",
    "context": "PcbOperationContext",
    "detail": "str",
}, closed=True)

CopperProductOutcome = TypedDict("CopperProductOutcome", {
    "selector": "LayerSelector",
    "source_copper_status": "Literal[\"complete\"] | Literal[\"incomplete\"] | Literal[\"invalid\"]",
    "omitted_copper_facts": "Count",
    "diagnostics": "list[CopperDiagnostic]",
}, closed=True)

PcbSvgSourceLink = TypedDict("PcbSvgSourceLink", {
    "element_id": "str",
    "source": "LocatedEvidence",
}, closed=True)

ClippingOutcome = TypedDict("ClippingOutcome", {
    "operation": "Literal[\"outline\"] | Literal[\"physical_holes\"]",
    "selector": "LayerSelector | None",
    "status": "Literal[\"not_requested\"] | Literal[\"applied\"] | Literal[\"partial\"] | Literal[\"unavailable\"]",
    "source_holes_status": "ClippingSourceStatus | None",
    "source_profile_status": "ClippingSourceStatus | None",
    "selected_known_cuts": "Count",
    "applied_cuts": "Count",
    "omitted_cuts": "Count",
    "reason": "str | None",
    "diagnostics": "list[OutputDiagnostic]",
}, closed=True)

LocatedEvidence = TypedDict("LocatedEvidence", {
    "document_revision_sha256": "OriginalByteSha256",
    "logical_path": "str",
    "stream_name": "str",
    "record_index": "Count",
    "byte_offset": NotRequired["Count"],
    "subrecord_index": NotRequired["Count"],
}, closed=True)

PcbOperationContext = TypedDict("PcbOperationContext", {
    "operation": NotRequired["str"],
    "path": NotRequired["str"],
    "stream": NotRequired["str"],
    "section": NotRequired["str"],
    "record_index": NotRequired["Count"],
    "byte_offset": NotRequired["Count"],
    "record_type": NotRequired["PcbRecordType"],
    "field": NotRequired["str"],
}, closed=True)

LayerSelector = TypedDict("LayerSelector", {
    "layer_token": "str",
    "context": "LayerContext | None",
}, closed=True)

ProfileUnavailableDiagnostic = TypedDict("ProfileUnavailableDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"profile_unavailable\"]",
}, closed=True)

DrillsNotProjectedDiagnostic = TypedDict("DrillsNotProjectedDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"drills_not_projected\"]",
}, closed=True)

UnsupportedOptionDiagnostic = TypedDict("UnsupportedOptionDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"unsupported_option\"]",
    "option_path": "str",
    "effect": "Literal[\"component_unavailable\"] | Literal[\"output_unavailable\"]",
}, closed=True)

FabDiagnostic = TypedDict("FabDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"fab_diagnostic\"]",
    "code": "str",
    "layer_token": "str | None",
    "source": "LocatedEvidence | None",
    "selector": "LayerSelector | None",
    "receipt_context": "FabDiagnosticReceiptContext | None",
}, closed=True)

LayerSelectionDiagnostic = TypedDict("LayerSelectionDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"layer_selection\"]",
    "code": "Literal[\"unresolved_layer_context\"] | Literal[\"ambiguous_layer_context\"] | Literal[\"unresolved_layer\"]",
    "selector": "LayerSelector",
}, closed=True)

UnsupportedSourceDiagnostic = TypedDict("UnsupportedSourceDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"unsupported_source\"]",
    "source": "LocatedEvidence | None",
    "detail": "str",
}, closed=True)

SourceAccountingDiagnostic = TypedDict("SourceAccountingDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"source_accounting\"]",
    "stream_name": "str",
    "byte_offset": "Count",
    "detail": "str",
}, closed=True)

UnresolvedRelationshipDiagnostic = TypedDict("UnresolvedRelationshipDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"unresolved_relationship\"]",
    "source": "LocatedEvidence",
    "relationship": "Literal[\"net\"] | Literal[\"component\"]",
    "index": "RelationshipIndex",
}, closed=True)

UnsupportedGeometryDiagnostic = TypedDict("UnsupportedGeometryDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"unsupported_geometry\"]",
    "source": "LocatedEvidence",
    "geometry_kind": "Literal[\"geom.capsule2d\"] | Literal[\"geom.rounded_rectangle2d\"] | Literal[\"geom.chamfered_rectangle2d\"] | Literal[\"geom.trapezoid2d\"]",
}, closed=True)

UnsupportedPresentationDiagnostic = TypedDict("UnsupportedPresentationDiagnostic", {
    "severity": "Literal[\"info\"] | Literal[\"warning\"] | Literal[\"error\"]",
    "message": "str",
    "kind": "Literal[\"unsupported_presentation\"]",
    "source": "LocatedEvidence",
    "detail": "str",
}, closed=True)

FabDiagnosticReceiptContext = TypedDict("FabDiagnosticReceiptContext", {
    "stage": "Literal[\"frame\"] | Literal[\"fragment\"] | Literal[\"document\"]",
    "scope": "str",
    "content_unavailable": "bool",
}, closed=True)

SourceStackupContext = TypedDict("SourceStackupContext", {
    "kind": "Literal[\"source_stackup\"]",
    "source_key": "str",
}, closed=True)

BoardRegionStackContext = TypedDict("BoardRegionStackContext", {
    "kind": "Literal[\"board_region_stack\"]",
    "source_key": "str",
}, closed=True)

OutputOutcome = WrittenOutput | UnavailableOutput
BoardDiagnostic = ConfigurationMissingDiagnostic | ConfigurationInvalidDiagnostic | ConfigurationUnsupportedDiagnostic | BoardNotSelectedDiagnostic | InvalidOutputDestinationDiagnostic | EvidenceUnavailableDiagnostic | OperationFailureDiagnostic | PcbOperationDiagnostic
OriginalByteSha256 = str
OutputDiagnostic = ProfileUnavailableDiagnostic | DrillsNotProjectedDiagnostic | UnsupportedOptionDiagnostic | EvidenceUnavailableDiagnostic | OperationFailureDiagnostic | FabDiagnostic | LayerSelectionDiagnostic | UnsupportedSourceDiagnostic | SourceAccountingDiagnostic | UnresolvedRelationshipDiagnostic | PcbOperationDiagnostic | UnsupportedGeometryDiagnostic | UnsupportedPresentationDiagnostic
OperationFailureKind = Literal["invalid_argument"] | Literal["source_io"] | Literal["source_decode"] | Literal["foreign_product_revision"] | Literal["unresolved_source"] | Literal["invalid_selection"] | Literal["invalid_page"] | Literal["invalid_title"] | Literal["invariant"] | Literal["invalid_carrier"] | Literal["invalid_frame"] | Literal["invalid_geometry"] | Literal["non_finite_output"] | Literal["duplicate_element_id"] | Literal["unclassified_operation"]
PcbOperationErrorKind = Literal["decode"] | Literal["decompression"] | Literal["invalid_json_syntax"] | Literal["invalid_json_value"] | Literal["invalid_layer"] | Literal["invalid_ownership"] | Literal["invalid_value"] | Literal["invariant"] | Literal["io"] | Literal["malformed_record"] | Literal["missing_entropy"] | Literal["ole"] | Literal["truncated_record"] | Literal["unknown_record_type"] | Literal["unsupported_version"]
Count = int
CopperDiagnostic = LayerSelectionDiagnostic | UnsupportedSourceDiagnostic | SourceAccountingDiagnostic | UnresolvedRelationshipDiagnostic | PcbOperationDiagnostic | UnsupportedGeometryDiagnostic | UnsupportedPresentationDiagnostic | FabDiagnostic
ClippingSourceStatus = Literal["complete"] | Literal["incomplete"]
PcbRecordType = int
LayerContext = SourceStackupContext | BoardRegionStackContext
RelationshipIndex = int
