"""Generated from src/tsp/altium_cruncher/x3/host.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

X3Session = TypedDict("X3Session", {
    "protocol": "Literal[\"x3.a0\"]",
    "session_id": "str",
    "activity": "str",
    "startup_resource": NotRequired["Resource"],
    "roots": "list[RootGrant]",
    "closed": "bool",
    "sequence": "Count",
}, closed=True)

Resource = TypedDict("Resource", {
    "root_id": "str",
    "relative_path": "str",
}, closed=True)

RootGrant = TypedDict("RootGrant", {
    "root_id": "str",
    "label": "str",
}, closed=True)

Count = int
