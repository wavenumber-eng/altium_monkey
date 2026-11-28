"""Generated from src/tsp/altium_cruncher/x3/host.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

X3Event = TypedDict("X3Event", {
    "protocol": "Literal[\"x3.a0\"]",
    "kind": "Literal[\"session.snapshot\"] | Literal[\"session.closed\"]",
    "session": "ImportedX3Session",
}, closed=True)

ImportedX3Session = TypedDict("ImportedX3Session", {
    "protocol": "Literal[\"x3.a0\"]",
    "session_id": "str",
    "activity": "str",
    "startup_resource": NotRequired["ImportedX3Session_Resource"],
    "roots": "list[ImportedX3Session_RootGrant]",
    "closed": "bool",
    "sequence": "ImportedX3Session_Count",
}, closed=True)

ImportedX3Session_Resource = TypedDict("ImportedX3Session_Resource", {
    "root_id": "str",
    "relative_path": "str",
}, closed=True)

ImportedX3Session_RootGrant = TypedDict("ImportedX3Session_RootGrant", {
    "root_id": "str",
    "label": "str",
}, closed=True)

ImportedX3Session_Count = int
