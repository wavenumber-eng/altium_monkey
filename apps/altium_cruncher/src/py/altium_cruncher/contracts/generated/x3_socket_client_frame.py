"""Generated from src/tsp/altium_cruncher/x3/events.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

Subscribe = TypedDict("Subscribe", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"subscribe\"]",
    "channel": "str",
}, closed=True)

Unsubscribe = TypedDict("Unsubscribe", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"unsubscribe\"]",
}, closed=True)

Publish = TypedDict("Publish", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"publish\"]",
    "channel": "str",
    "payload": "str",
}, closed=True)

X3SocketClientFrame = Subscribe | Unsubscribe | Publish
