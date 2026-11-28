"""Generated from src/tsp/altium_cruncher/outputs/system-net-inspection.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

SystemNetInspectionA0 = TypedDict("SystemNetInspectionA0", {
    "schema": "Literal[\"altium_cruncher.system_net_inspection.a0\"]",
    "project": "str",
    "complete": "bool",
    "system_nets": "list[InspectionSystemNet]",
    "unresolved_endpoints": "list[InspectionEndpoint]",
    "unresolved_connections": "list[InspectionConnection]",
    "issues": "list[str]",
}, closed=True)

InspectionSystemNet = TypedDict("InspectionSystemNet", {
    "system_net_id": "str",
    "names": "list[str]",
    "connections": "list[InspectionConnection]",
    "board_nets": "list[InspectionBoardNet]",
}, closed=True)

InspectionEndpoint = TypedDict("InspectionEndpoint", {
    "module": "str | None",
    "board": "str | None",
    "connector": "str | None",
    "port": "str | None",
    "pin": "str | None",
    "pin_name": "str | None",
    "board_net": "str | None",
    "binding": "Literal[\"exact\"] | Literal[\"unresolved\"] | Literal[\"not_applicable\"]",
    "reason": "str | None",
}, closed=True)

InspectionConnection = TypedDict("InspectionConnection", {
    "designator": "str | None",
    "kind": "str",
    "signals": "list[InspectionSignal]",
}, closed=True)

InspectionBoardNet = TypedDict("InspectionBoardNet", {
    "instance_id": "str",
    "module": "str | None",
    "board": "str",
    "project": "str",
    "net_id": "str",
    "net_name": "str",
    "aliases": "list[str]",
    "auto_named": "bool",
    "review": "list[str]",
    "connector_pins": "list[InspectionEndpoint]",
    "naming_objects": "list[InspectionNamingObject]",
}, closed=True)

InspectionSignal = TypedDict("InspectionSignal", {
    "kind": "str",
    "name": "str | None",
    "name_origin": "Literal[\"defined\"] | Literal[\"derived\"]",
    "endpoints": "list[InspectionEndpoint]",
}, closed=True)

InspectionNamingObject = TypedDict("InspectionNamingObject", {
    "sheet": "str",
    "kind": "str",
    "field": "str",
    "value": "str",
    "object_uid": "str | None",
    "owner_uid": "str | None",
    "review": "list[str]",
}, closed=True)
