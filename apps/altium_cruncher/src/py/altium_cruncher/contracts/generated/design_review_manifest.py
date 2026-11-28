"""Generated from src/tsp/altium_cruncher/outputs/design-review-manifest.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

DesignReviewManifestC2 = TypedDict("DesignReviewManifestC2", {
    "schema": "Literal[\"altium_cruncher.design_review_manifest.c2\"]",
    "status": "Literal[\"incomplete\"] | Literal[\"complete\"]",
    "input": "str",
    "compilation": NotRequired["str"],
    "readme": NotRequired["str"],
    "report": NotRequired["str"],
    "artifacts": "list[ReviewArtifactC2]",
    "issues": "list[str]",
}, closed=True)

UnavailableReviewArtifactC2 = TypedDict("UnavailableReviewArtifactC2", {
    "kind": "ReviewArtifactKindC0",
    "definition_ref": "str",
    "instance_path": NotRequired["list[str]"],
    "realized_page_ref": NotRequired["str"],
    "document_path": NotRequired["str"],
    "status": "Literal[\"unavailable\"]",
    "reason": "str",
    "diagnostics": NotRequired["str"],
}, closed=True)

FailedReviewArtifactC2 = TypedDict("FailedReviewArtifactC2", {
    "kind": "ReviewArtifactKindC0",
    "definition_ref": "str",
    "instance_path": NotRequired["list[str]"],
    "realized_page_ref": NotRequired["str"],
    "document_path": NotRequired["str"],
    "status": "Literal[\"failed\"]",
    "reason": "str",
}, closed=True)

WrittenReviewArtifactC2 = TypedDict("WrittenReviewArtifactC2", {
    "kind": "ReviewArtifactKindC0",
    "definition_ref": "str",
    "instance_path": NotRequired["list[str]"],
    "realized_page_ref": NotRequired["str"],
    "document_path": NotRequired["str"],
    "status": "Literal[\"written\"]",
    "file": "str",
    "paint_ir": NotRequired["str"],
    "bindings": NotRequired["str"],
    "diagnostics": NotRequired["str"],
}, closed=True)

ReviewArtifactC2 = UnavailableReviewArtifactC2 | FailedReviewArtifactC2 | WrittenReviewArtifactC2
ReviewArtifactKindC0 = Literal["source_document_json"] | Literal["notes"] | Literal["pcb_rules_and_classes"] | Literal["schematic_graphics"] | Literal["pcb_graphics"] | Literal["system_schematic"] | Literal["system_assembly"]
