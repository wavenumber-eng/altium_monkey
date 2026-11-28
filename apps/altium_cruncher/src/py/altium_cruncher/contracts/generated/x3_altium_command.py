"""Generated from src/tsp/altium_cruncher/x3/altium.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

OpenCommand = TypedDict("OpenCommand", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"schdoc.open\"]",
    "resource": "Resource",
}, closed=True)

ReloadCommand = TypedDict("ReloadCommand", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"schdoc.reload\"]",
    "document_id": "str",
}, closed=True)

SceneCommand = TypedDict("SceneCommand", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"schdoc.scene\"]",
    "document_id": "str",
}, closed=True)

ProjectOpenCommand = TypedDict("ProjectOpenCommand", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"prjpcb.open\"]",
    "resource": "Resource",
}, closed=True)

ProjectReloadCommand = TypedDict("ProjectReloadCommand", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"prjpcb.reload\"]",
    "project_id": "str",
}, closed=True)

ProjectSnapshotCommand = TypedDict("ProjectSnapshotCommand", {
    "protocol": "Literal[\"altium_cruncher.x3.altium.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"prjpcb.snapshot\"]",
    "project_id": "str",
}, closed=True)

Resource = TypedDict("Resource", {
    "root_id": "str",
    "relative_path": "str",
}, closed=True)

X3AltiumCommand = OpenCommand | ReloadCommand | SceneCommand | ProjectOpenCommand | ProjectReloadCommand | ProjectSnapshotCommand
