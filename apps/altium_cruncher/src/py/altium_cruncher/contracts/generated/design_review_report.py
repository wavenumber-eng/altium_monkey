"""Generated from src/tsp/altium_cruncher/outputs/design-review-manifest.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

DesignReviewReportA0 = TypedDict("DesignReviewReportA0", {
    "schema": "Literal[\"altium_cruncher.design_review_report.a0\"]",
    "input": "str",
    "pages": "list[DesignReviewReportPage]",
    "totals": "DesignReviewReportTotals",
}, closed=True)

DesignReviewReportPage = TypedDict("DesignReviewReportPage", {
    "definition_ref": "str",
    "instance_path": "list[str]",
    "realized_page_ref": "str",
    "document_path": "str",
    "status": "Literal[\"written\"] | Literal[\"unavailable\"]",
    "reason": NotRequired["str"],
    "diagnostics": "str",
    "errors": "Count",
    "warnings": "Count",
    "infos": "Count",
}, closed=True)

DesignReviewReportTotals = TypedDict("DesignReviewReportTotals", {
    "pages": "Count",
    "written": "Count",
    "unavailable": "Count",
    "errors": "Count",
    "warnings": "Count",
    "infos": "Count",
}, closed=True)

Count = int
