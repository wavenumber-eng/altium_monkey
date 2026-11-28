"""Generated from src/tsp/altium_cruncher/x3/worker.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

ReadyResponse = TypedDict("ReadyResponse", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"ready\"]",
    "process_id": "ProcessId",
    "capabilities": "list[Literal[\"schdoc_paint_ir\"] | Literal[\"prjpcb_metadata\"]]",
}, closed=True)

SceneResponse = TypedDict("SceneResponse", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"scene\"]",
    "document_id": "str",
    "revision": "Revision",
    "paint_ir_json": "str",
    "svg": "str",
}, closed=True)

ClosedResponse = TypedDict("ClosedResponse", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"closed\"]",
    "document_id": "str",
}, closed=True)

ShutdownResponse = TypedDict("ShutdownResponse", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"shutdown\"]",
}, closed=True)

ErrorResponse = TypedDict("ErrorResponse", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"error\"]",
    "code": "WorkerErrorCode",
    "message": "str",
}, closed=True)

ProjectResponse = TypedDict("ProjectResponse", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"project\"]",
    "name": "str",
    "documents": "list[RawProjectDocument]",
    "parameters": "RecordString",
    "current_variant": "str | None",
    "variants": "list[Variant]",
}, closed=True)

RawProjectDocument = TypedDict("RawProjectDocument", {
    "path": "str",
    "unique_id": "str",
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

X3WorkerResponse = ReadyResponse | SceneResponse | ClosedResponse | ShutdownResponse | ErrorResponse | ProjectResponse
ProcessId = int
Revision = int
WorkerErrorCode = Literal["handshake_required"] | Literal["document_already_open"] | Literal["document_not_open"] | Literal["open_failed"] | Literal["render_failed"]
RecordString = dict[str, str]
RecordRecordString = dict[str, RecordString]
