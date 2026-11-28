"""Generated from src/tsp/altium_cruncher/x3/host.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

ListResult = TypedDict("ListResult", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"fs.list\"]",
    "entries": "list[Entry]",
}, closed=True)

StatResult = TypedDict("StatResult", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"fs.stat\"]",
    "resource": "Resource",
    "entry_kind": "EntryKind",
    "size_bytes": "Count",
}, closed=True)

TextResult = TypedDict("TextResult", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"fs.read_text\"]",
    "resource": "Resource",
    "text": "str",
}, closed=True)

CloseResult = TypedDict("CloseResult", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"session.closed\"]",
}, closed=True)

ErrorResult = TypedDict("ErrorResult", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"error\"]",
    "code": "ErrorCode",
    "message": "str",
}, closed=True)

Entry = TypedDict("Entry", {
    "name": "str",
    "resource": "Resource",
    "entry_kind": "EntryKind",
}, closed=True)

Resource = TypedDict("Resource", {
    "root_id": "str",
    "relative_path": "str",
}, closed=True)

X3Result = ListResult | StatResult | TextResult | CloseResult | ErrorResult
EntryKind = Literal["file"] | Literal["directory"] | Literal["other"]
Count = int
ErrorCode = Literal["invalid_resource"] | Literal["not_found"] | Literal["permission_denied"] | Literal["limit_exceeded"] | Literal["not_text"] | Literal["io_failed"] | Literal["session_closed"]
