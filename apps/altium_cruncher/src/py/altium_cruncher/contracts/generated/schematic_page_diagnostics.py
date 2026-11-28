"""Generated from src/tsp/altium_cruncher/outputs/design-review-manifest.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

SchematicPageDiagnosticsA0 = TypedDict("SchematicPageDiagnosticsA0", {
    "schema": "Literal[\"altium_cruncher.schematic_page_diagnostics.a0\"]",
    "definition_ref": "str",
    "instance_path": "list[str]",
    "realized_page_ref": "str",
    "document_path": "str",
    "status": "Literal[\"written\"] | Literal[\"unavailable\"]",
    "diagnostics": "list[SchematicPageDiagnostic]",
}, closed=True)

SchematicPageDiagnostic = TypedDict("SchematicPageDiagnostic", {
    "severity": "SchematicDiagnosticSeverity",
    "code": "str",
    "detail": "str | None",
    "source_kind": "SchematicDiagnosticSourceKind | None",
    "source_slot": "Count | None",
    "command_index": "Count | None",
    "source_key": "str | None",
}, closed=True)

SchematicDiagnosticSeverity = Literal["error"] | Literal["warning"] | Literal["info"]
SchematicDiagnosticSourceKind = Literal["schdoc"] | Literal["schlib_symbol"] | Literal["schlib_part"] | Literal["physical_page"] | Literal["object"] | Literal["synthetic"]
Count = int
