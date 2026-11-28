"""Generated from src/tsp/altium_cruncher/x3/altium.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

SceneResult = TypedDict("SceneResult", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"schdoc.scene\"]",
    "document": "Document",
    "paint_ir_json": "str",
    "svg": "str",
}, closed=True)

ErrorResult = TypedDict("ErrorResult", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"error\"]",
    "code": "ErrorCode",
    "message": "str",
}, closed=True)

ProjectResult = TypedDict("ProjectResult", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"prjpcb.snapshot\"]",
    "project": "Project",
}, closed=True)

Document = TypedDict("Document", {
    "document_id": "str",
    "resource": "Resource",
    "revision": "Count",
}, closed=True)

Project = TypedDict("Project", {
    "project_id": "str",
    "resource": "Resource",
    "revision": "Count",
    "name": "str",
    "documents": "list[ProjectDocument]",
    "parameters": "RecordString",
    "current_variant": "str | None",
    "variants": "list[Variant]",
}, closed=True)

Resource = TypedDict("Resource", {
    "root_id": "str",
    "relative_path": "str",
}, closed=True)

ProjectDocument = TypedDict("ProjectDocument", {
    "path": "str",
    "unique_id": "str",
    "document_kind": "str",
    "status": "Literal[\"available\"] | Literal[\"not_found\"] | Literal[\"invalid_resource\"] | Literal[\"permission_denied\"] | Literal[\"io_failed\"]",
    "message": "str",
    "resource": NotRequired["Resource"],
}, closed=True)

Variant = TypedDict("Variant", {
    "name": "str",
    "unique_id": "str",
    "allow_fabrication": "bool",
    "dnp": "list[str]",
    "variations": "list[RecordString]",
    "parameters": "list[RecordString]",
    "param_variations": "list[RecordString]",
    "parameter_overrides": "RecordRecordString",
}, closed=True)

X3AltiumResult = SceneResult | ErrorResult | ProjectResult
ErrorCode = Literal["invalid_resource"] | Literal["not_found"] | Literal["permission_denied"] | Literal["io_failed"] | Literal["session_closed"] | Literal["provider_unavailable"] | Literal["worker_failed"] | Literal["open_failed"] | Literal["render_failed"] | Literal["document_not_open"] | Literal["document_already_open"] | Literal["project_not_open"] | Literal["project_already_open"]
Count = int
RecordString = dict[str, str]
RecordRecordString = dict[str, RecordString]
