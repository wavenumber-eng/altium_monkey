"""One schematic page's drawing diagnostics file, shared by dr and sch-svg."""

from __future__ import annotations

from collections.abc import Sequence
import json
from typing import Literal

from altium_monkey.sch_paint_ir import SchPaintDiagnostic

from .contracts.generated.schematic_page_diagnostics import (
    SchematicPageDiagnostic,
    SchematicPageDiagnosticsA0,
)

PAGE_UNAVAILABLE = "page_unavailable"
"""Diagnostic code of a page that was left out because it could not be drawn."""


def page_diagnostic(item: SchPaintDiagnostic) -> SchematicPageDiagnostic:
    """One drawing diagnostic, field by field."""
    return {
        "severity": item.severity,
        "code": item.code,
        "detail": item.detail,
        "source_kind": item.source_kind,
        "source_slot": item.source_slot,
        "command_index": item.command_index,
        "source_key": None if item.source is None else item.source.source_key,
    }


def unavailable_diagnostic(reason: str) -> SchematicPageDiagnostic:
    """The one error of a page left out: no scene, so no source kind."""
    return {
        "severity": "error",
        "code": PAGE_UNAVAILABLE,
        "detail": reason,
        "source_kind": None,
        "source_slot": None,
        "command_index": None,
        "source_key": None,
    }


def failure_reason(error: BaseException) -> str:
    """The reason a page could not be drawn, never empty."""
    return str(error) or type(error).__name__


def severities(entries: Sequence[SchematicPageDiagnostic]) -> tuple[int, int, int]:
    """Error, warning and info counts."""
    return (
        sum(entry["severity"] == "error" for entry in entries),
        sum(entry["severity"] == "warning" for entry in entries),
        sum(entry["severity"] == "info" for entry in entries),
    )


def encode_page_diagnostics(
    *,
    definition_ref: str,
    instance_path: Sequence[str],
    realized_page_ref: str,
    document_path: str,
    status: Literal["written", "unavailable"],
    entries: list[SchematicPageDiagnostic],
) -> bytes:
    """The page's diagnostics file bytes."""
    value: SchematicPageDiagnosticsA0 = {
        "schema": "altium_cruncher.schematic_page_diagnostics.a0",
        "definition_ref": definition_ref,
        "instance_path": list(instance_path),
        "realized_page_ref": realized_page_ref,
        "document_path": document_path,
        "status": status,
        "diagnostics": entries,
    }
    return json_bytes(value)


def json_bytes(value: object) -> bytes:
    """Pretty JSON and a final newline, the shape of every bundle JSON file."""
    return (
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        + b"\n"
    )
