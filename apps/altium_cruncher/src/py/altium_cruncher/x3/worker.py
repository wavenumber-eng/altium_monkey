"""Run the persistent X3 worker through stdin/stdout binary frames."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

from altium_cruncher.contracts.generated.public import decode_contract
from altium_cruncher.contracts.generated.x3_worker_request import (
    OpenRequest,
    ReloadRequest,
    X3WorkerRequest,
)
from altium_cruncher.contracts.generated.x3_worker_response import (
    ErrorResponse,
    WorkerErrorCode,
    X3WorkerResponse,
)
from .framing import read_frame, write_frame
from .project import inspect_project

if TYPE_CHECKING:
    from altium_monkey import AltiumSchDoc

PROTOCOL = "altium_cruncher.x3.worker.a0"


@dataclass
class _Document:
    identity: str
    path: Path
    model: AltiumSchDoc
    revision: int


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate worker JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError("Non-finite worker JSON value")


def _error(
    request: X3WorkerRequest, code: WorkerErrorCode, message: str
) -> ErrorResponse:
    return {
        "protocol": PROTOCOL,
        "request_id": request["request_id"],
        "kind": "error",
        "code": code,
        "message": message,
    }


class _Worker:
    def __init__(self) -> None:
        self._ready = False
        self._documents: dict[str, _Document] = {}

    def handle(self, request: X3WorkerRequest) -> X3WorkerResponse:
        context = {"protocol": PROTOCOL, "request_id": request["request_id"]}
        if request["kind"] == "hello":
            self._ready = True
            return decode_contract(
                "x3_worker_response",
                {
                    **context,
                    "kind": "ready",
                    "process_id": os.getpid(),
                    "capabilities": ["schdoc_paint_ir", "prjpcb_metadata"],
                },
            )
        if request["kind"] == "shutdown":
            self._documents.clear()
            return decode_contract(
                "x3_worker_response", {**context, "kind": "shutdown"}
            )
        if not self._ready:
            return _error(
                request, "handshake_required", "Hello must precede document operations"
            )
        if request["kind"] == "project":
            try:
                return inspect_project(request)
            except Exception:
                return _error(
                    request, "open_failed", "Could not read the requested project"
                )
        if request["kind"] == "open":
            if request["document_id"] in self._documents:
                return _error(
                    request,
                    "document_already_open",
                    "The requested document identity is already open",
                )
            return self._produce(request, Path(request["path"]), 1)
        current = self._documents.get(request["document_id"])
        if current is None:
            return _error(
                request, "document_not_open", "The requested document is not open"
            )
        if request["kind"] == "close":
            del self._documents[current.identity]
            return decode_contract(
                "x3_worker_response",
                {**context, "kind": "closed", "document_id": current.identity},
            )
        return self._produce(request, current.path, current.revision + 1)

    def _produce(
        self, request: OpenRequest | ReloadRequest, path: Path, revision: int
    ) -> X3WorkerResponse:
        from altium_monkey import AltiumSchDoc
        from altium_monkey.sch_paint_ir import SchPaintError, SchPaintSvgRenderer

        try:
            model = AltiumSchDoc(path)
        except Exception:
            return _error(
                request, "open_failed", "Could not open the requested schematic"
            )
        try:
            scene = model.to_paint_ir()
            paint_ir_json = scene.to_json()
            svg = SchPaintSvgRenderer().render(scene)
        except SchPaintError as error:
            return _error(
                request,
                "render_failed",
                f"Could not produce schematic Paint IR: {error}",
            )
        except Exception:
            return _error(
                request, "render_failed", "Could not produce schematic Paint IR"
            )
        response = decode_contract(
            "x3_worker_response",
            {
                "protocol": PROTOCOL,
                "request_id": request["request_id"],
                "kind": "scene",
                "document_id": request["document_id"],
                "revision": revision,
                "paint_ir_json": paint_ir_json,
                "svg": svg,
            },
        )
        # Commit only a completed result, so a failed reload keeps the last revision.
        self._documents[request["document_id"]] = _Document(
            request["document_id"], path, model, revision
        )
        return response


def main() -> int:
    """Serve serialized requests until shutdown or clean channel EOF."""
    worker = _Worker()
    try:
        while (payload := read_frame(sys.stdin.buffer)) is not None:
            value = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=_object,
                parse_constant=_reject_constant,
            )
            request = decode_contract("x3_worker_request", value)
            response = decode_contract("x3_worker_response", worker.handle(request))
            encoded = json.dumps(
                response, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
            write_frame(sys.stdout.buffer, encoded)
            if request["kind"] == "shutdown":
                return 0
    except (ValueError, OSError, RecursionError) as error:
        print(
            json.dumps({"event": "worker_protocol_error", "message": str(error)}),
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
