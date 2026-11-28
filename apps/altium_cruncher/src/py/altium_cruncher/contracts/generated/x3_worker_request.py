"""Generated from src/tsp/altium_cruncher/x3/worker.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

HelloRequest = TypedDict("HelloRequest", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"hello\"]",
}, closed=True)

OpenRequest = TypedDict("OpenRequest", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"open\"]",
    "document_id": "str",
    "path": "str",
}, closed=True)

ReloadRequest = TypedDict("ReloadRequest", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"reload\"]",
    "document_id": "str",
}, closed=True)

CloseRequest = TypedDict("CloseRequest", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"close\"]",
    "document_id": "str",
}, closed=True)

ShutdownRequest = TypedDict("ShutdownRequest", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"shutdown\"]",
}, closed=True)

ProjectRequest = TypedDict("ProjectRequest", {
    "protocol": "Literal[\"altium_cruncher.x3.worker.a0\"]",
    "request_id": "str",
    "kind": "Literal[\"project\"]",
    "path": "str",
}, closed=True)

X3WorkerRequest = HelloRequest | OpenRequest | ReloadRequest | CloseRequest | ShutdownRequest | ProjectRequest
