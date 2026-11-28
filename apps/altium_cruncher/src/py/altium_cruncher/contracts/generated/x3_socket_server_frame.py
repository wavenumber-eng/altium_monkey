"""Generated from src/tsp/altium_cruncher/x3/events.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

EventFrame = TypedDict("EventFrame", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"event\"]",
    "channel": "str",
    "payload": "str",
}, closed=True)

ErrorFrame = TypedDict("ErrorFrame", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"error\"]",
    "code": "Literal[\"unknown_channel\"] | Literal[\"provider_unavailable\"] | Literal[\"invalid_frame\"] | Literal[\"limit_exceeded\"] | Literal[\"events_lost\"]",
    "message": "str",
}, closed=True)

MessageFrame = TypedDict("MessageFrame", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"message\"]",
    "channel": "str",
    "payload": "str",
    "client_id": "str",
    "message_id": "str",
}, closed=True)

PublishedFrame = TypedDict("PublishedFrame", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"published\"]",
    "client_id": "str",
}, closed=True)

SubscribedFrame = TypedDict("SubscribedFrame", {
    "protocol": "Literal[\"x3.events.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"subscribed\"]",
    "channel": "str",
}, closed=True)

X3SocketServerFrame = EventFrame | ErrorFrame | MessageFrame | PublishedFrame | SubscribedFrame
