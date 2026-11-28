"""Generated from src/tsp/altium_cruncher/outputs/naming-review.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

RenameProposalA0 = TypedDict("RenameProposalA0", {
    "schema": "Literal[\"altium_cruncher.rename_proposal.a0\"]",
    "review_file": "str",
    "net_decisions": "list[NetDecision]",
    "field_decisions": "list[FieldDecision]",
}, closed=True)

NetDecision = TypedDict("NetDecision", {
    "target": "NetOccurrence",
    "new_name": "str | None",
}, closed=True)

FieldDecision = TypedDict("FieldDecision", {
    "key": "FieldKey",
    "action": "Literal[\"undecided\"] | Literal[\"retain\"] | Literal[\"rename\"]",
    "new_value": "str | None",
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

SchematicSourceKey = TypedDict("SchematicSourceKey", {
    "kind": "Literal[\"schematic\"]",
    "document_path": "str",
    "locator": "OwnedSourceLocator",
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

Identity = str
NameField = Literal["Name"] | Literal["Text"]
OwnedSourceLocator = PersistedUidLocator | SourceOrdinalLocator
SourceKey = str
NullableSourceKey = SourceKey | None
RecordKind = Literal["line"] | Literal["rectangle"] | Literal["round_rectangle"] | Literal["ellipse"] | Literal["arc"] | Literal["elliptical_arc"] | Literal["polygon"] | Literal["polyline"] | Literal["bezier"] | Literal["pie_chart"] | Literal["component"] | Literal["pin"] | Literal["ieee_symbol"] | Literal["label"] | Literal["parameter"] | Literal["designator"] | Literal["image"] | Literal["note"] | Literal["text_frame"] | Literal["wire"] | Literal["bus"] | Literal["bus_entry"] | Literal["junction"] | Literal["net_label"] | Literal["power_port"] | Literal["port"] | Literal["no_erc"] | Literal["sheet_symbol"] | Literal["sheet_entry"] | Literal["sheet"] | Literal["sheet_name"] | Literal["file_name"] | Literal["implementation_list"] | Literal["implementation"] | Literal["map_definer"] | Literal["harness_connector"] | Literal["harness_entry"] | Literal["harness_type"] | Literal["signal_harness"] | Literal["harness_splice"] | Literal["harness_layout_label"] | Literal["harness_layout_connection_point"] | Literal["harness_bundle"] | Literal["harness_covering"] | Literal["template"] | Literal["parameter_set"] | Literal["compile_mask"] | Literal["blanket"] | Literal["hyperlink"] | Literal["file_header"] | Literal["map_definer_list"] | Literal["impl_params"]
Nat = int
