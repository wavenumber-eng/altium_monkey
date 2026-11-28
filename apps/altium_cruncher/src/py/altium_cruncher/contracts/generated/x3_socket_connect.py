"""Generated from src/tsp/altium_cruncher/x3/events.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

X3SocketConnect = TypedDict("X3SocketConnect", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"connect\"]",
}, closed=True)
