"""Generated from src/tsp/altium_cruncher/x3/host.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

X3Bootstrap = TypedDict("X3Bootstrap", {
    "protocol": "Literal[\"x3.a0\"]",
    "session_id": "str",
    "origin": "str",
    "token": "str",
    "frontend_url": "str",
}, closed=True)
