"""Generated from src/tsp/altium_cruncher/outputs/schematic-svg-manifest.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

SchematicSvgManifestC0 = TypedDict("SchematicSvgManifestC0", {
    "schema": "Literal[\"altium_cruncher.schematic_svg_manifest.c0\"]",
    "status": "Literal[\"incomplete\"] | Literal[\"complete\"]",
    "input": "str",
    "compilation": NotRequired["str"],
    "report": NotRequired["str"],
    "artifacts": "list[SchematicSvgArtifactC0]",
    "issues": "list[str]",
}, closed=True)

WrittenSchematicSvgPageC0 = TypedDict("WrittenSchematicSvgPageC0", {
    "kind": "Literal[\"schematic_graphics\"]",
    "definition_ref": "str",
    "instance_path": "list[str]",
    "realized_page_ref": "str",
    "document_path": "str",
    "status": "Literal[\"written\"]",
    "file": "str",
    "diagnostics": "str",
}, closed=True)

UnavailableSchematicSvgPageC0 = TypedDict("UnavailableSchematicSvgPageC0", {
    "kind": "Literal[\"schematic_graphics\"]",
    "definition_ref": "str",
    "instance_path": "list[str]",
    "realized_page_ref": "str",
    "document_path": "str",
    "status": "Literal[\"unavailable\"]",
    "reason": "str",
    "diagnostics": "str",
}, closed=True)

SchematicSvgArtifactC0 = WrittenSchematicSvgPageC0 | UnavailableSchematicSvgPageC0
