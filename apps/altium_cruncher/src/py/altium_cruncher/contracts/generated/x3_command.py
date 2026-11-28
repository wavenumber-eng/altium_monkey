"""Generated from src/tsp/altium_cruncher/x3/host.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

ListCommand = TypedDict("ListCommand", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"fs.list\"]",
    "resource": "Resource",
}, closed=True)

StatCommand = TypedDict("StatCommand", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"fs.stat\"]",
    "resource": "Resource",
}, closed=True)

ReadTextCommand = TypedDict("ReadTextCommand", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"fs.read_text\"]",
    "resource": "Resource",
}, closed=True)

CloseCommand = TypedDict("CloseCommand", {
    "protocol": "Literal[\"x3.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"session.close\"]",
}, closed=True)

Resource = TypedDict("Resource", {
    "root_id": "str",
    "relative_path": "str",
}, closed=True)

X3Command = ListCommand | StatCommand | ReadTextCommand | CloseCommand
