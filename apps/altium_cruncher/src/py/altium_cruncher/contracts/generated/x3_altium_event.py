"""Generated from src/tsp/altium_cruncher/x3/altium.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

X3AltiumEvent = TypedDict("X3AltiumEvent", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "kind": "Literal[\"document.snapshot\"] | Literal[\"document.changed\"] | Literal[\"project.changed\"] | Literal[\"session.closed\"]",
    "sequence": "Count",
    "closed": "bool",
    "documents": "list[Document]",
    "project": NotRequired["Project"],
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

Count = int
RecordString = dict[str, str]
RecordRecordString = dict[str, RecordString]
