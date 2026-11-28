"""Publish live graphics pairs and page diagnostics; check their receipts.

A page that cannot be drawn never stops the review: it becomes an unavailable
row whose diagnostics file records why, and the run continues.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    preflight_json_bytes,
)
from altium_monkey.sch_compiled_design.generated import GeneratedStructuralCodec
from altium_monkey.sch_compiled_design.generated import models as dto
from ._design_review_inventory import GraphicsRequest, ReviewPlan
from ._design_review_owner import PreparedReview
from ._design_review_publication import check_bundle_file, replace_bundle_file
from ._schematic_page_diagnostics import (
    PAGE_UNAVAILABLE as PAGE_UNAVAILABLE,
    failure_reason,
    page_diagnostic,
    severities,
    unavailable_diagnostic,
)
from .contracts.generated.design_review_manifest import ReviewArtifactC2
from .contracts.generated.design_review_report import (
    DesignReviewReportA0,
    DesignReviewReportPage,
)
from .contracts.generated.schematic_page_diagnostics import (
    SchematicPageDiagnostic,
    SchematicPageDiagnosticsA0,
)


@dataclass(frozen=True, slots=True)
class _ProductStamp:
    length: int
    sha256: str


def _stamp(raw: bytes) -> _ProductStamp:
    return _ProductStamp(len(raw), sha256(raw).hexdigest())


@dataclass(frozen=True, slots=True)
class GraphicsReceipt:
    request: GraphicsRequest
    status: Literal["written", "unavailable"]
    reason: str | None
    svg: _ProductStamp | None
    paint_ir: _ProductStamp | None
    bindings: _ProductStamp | None
    diagnostics: _ProductStamp
    severities: tuple[int, int, int]
    """Error, warning and info diagnostic counts of the page."""

    def outcome(self) -> ReviewArtifactC2:
        request = self.request
        if self.status == "unavailable":
            if self.reason is None or not self.reason.strip():
                raise ValueError(
                    "unavailable graphics receipt requires its actual reason"
                )
            return {
                "kind": "schematic_graphics",
                "definition_ref": request.definition_ref,
                "instance_path": list(request.instance_path),
                "realized_page_ref": request.realized_page_ref,
                "document_path": request.document_path,
                "status": "unavailable",
                "reason": self.reason,
                "diagnostics": request.diagnostics,
            }
        return {
            "kind": "schematic_graphics",
            "definition_ref": request.definition_ref,
            "instance_path": list(request.instance_path),
            "realized_page_ref": request.realized_page_ref,
            "document_path": request.document_path,
            "status": "written",
            "file": request.file,
            "paint_ir": request.paint_ir,
            "bindings": request.bindings,
            "diagnostics": request.diagnostics,
        }

    def report_page(self) -> DesignReviewReportPage:
        request = self.request
        errors, warnings, infos = self.severities
        page: DesignReviewReportPage = {
            "definition_ref": request.definition_ref,
            "instance_path": list(request.instance_path),
            "realized_page_ref": request.realized_page_ref,
            "document_path": request.document_path,
            "status": self.status,
            "diagnostics": request.diagnostics,
            "errors": errors,
            "warnings": warnings,
            "infos": infos,
        }
        if self.reason is not None:
            page["reason"] = self.reason
        return page


def publish_graphics(
    root: Path,
    owner: PreparedReview,
    request: GraphicsRequest,
    allowed: Collection[str],
    published: set[str],
    limits: SchematicContractLimits,
) -> GraphicsReceipt:
    """Write one page, or its unavailable outcome; only publication I/O raises."""
    try:
        pair = owner.schematic_graphics(request, limits=limits)
        _check_live_bindings(pair.paint_ir_json, pair.bindings_json, request, limits)
    except Exception as error:  # noqa: BLE001 - any page failure is one page's outcome
        reason = failure_reason(error)
        entries: list[SchematicPageDiagnostic] = [unavailable_diagnostic(reason)]
        raw = encode_page_diagnostics(request, "unavailable", entries)
        replace_bundle_file(root, request.diagnostics, raw, allowed_paths=allowed)
        published.add(request.diagnostics)
        return GraphicsReceipt(
            request, "unavailable", reason, None, None, None, _stamp(raw), (1, 0, 0)
        )
    entries = [page_diagnostic(item) for item in pair.diagnostics]
    diagnostics = encode_page_diagnostics(request, "written", entries)
    products = (pair.svg, pair.paint_ir_json, pair.bindings_json, diagnostics)
    for destination, raw in zip(request.paths(), products, strict=True):
        replace_bundle_file(root, destination, raw, allowed_paths=allowed)
        published.add(destination)
    stamps = tuple(_stamp(raw) for raw in products)
    return GraphicsReceipt(
        request,
        "written",
        None,
        stamps[0],
        stamps[1],
        stamps[2],
        stamps[3],
        severities(entries),
    )


def encode_page_diagnostics(
    request: GraphicsRequest,
    status: Literal["written", "unavailable"],
    entries: list[SchematicPageDiagnostic],
) -> bytes:
    value: SchematicPageDiagnosticsA0 = {
        "schema": "altium_cruncher.schematic_page_diagnostics.a0",
        "definition_ref": request.definition_ref,
        "instance_path": list(request.instance_path),
        "realized_page_ref": request.realized_page_ref,
        "document_path": request.document_path,
        "status": status,
        "diagnostics": entries,
    }
    return _json(value)


def encode_report(input_path: str, receipts: Sequence[GraphicsReceipt]) -> bytes:
    """The review report: one row per planned page, in plan order."""
    pages = [receipt.report_page() for receipt in receipts]
    value: DesignReviewReportA0 = {
        "schema": "altium_cruncher.design_review_report.a0",
        "input": input_path,
        "pages": pages,
        "totals": {
            "pages": len(pages),
            "written": sum(page["status"] == "written" for page in pages),
            "unavailable": sum(page["status"] == "unavailable" for page in pages),
            "errors": sum(page["errors"] for page in pages),
            "warnings": sum(page["warnings"] for page in pages),
            "infos": sum(page["infos"] for page in pages),
        },
    }
    return _json(value)


def _json(value: object) -> bytes:
    return (
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        + b"\n"
    )


def check_graphics_outcomes(
    rows: Sequence[ReviewArtifactC2],
    complete: bool,
    plan: ReviewPlan | None,
    receipts: Sequence[GraphicsReceipt],
    limits: SchematicContractLimits,
) -> None:
    requests = () if plan is None else plan.graphics_requests
    _check_receipt_prefix(requests, receipts, complete)
    actual = [row for row in rows if row["kind"] == "schematic_graphics"]
    if actual != [receipt.outcome() for receipt in receipts]:
        raise ValueError("graphics outcomes require exact completed operation receipts")
    for receipt in receipts:
        _check_receipt_status(receipt)


def _check_receipt_prefix(
    requests: Sequence[GraphicsRequest],
    receipts: Sequence[GraphicsReceipt],
    complete: bool,
) -> None:
    if len(receipts) > len(requests) or any(
        receipt.request != request for receipt, request in zip(receipts, requests)
    ):
        raise ValueError(
            "graphics receipts must match the exact planned request prefix"
        )
    if complete and len(receipts) != len(requests):
        raise ValueError("complete review requires a result for every graphics request")


def _check_receipt_status(receipt: GraphicsReceipt) -> None:
    stamps = (receipt.svg, receipt.paint_ir, receipt.bindings)
    if receipt.status == "written":
        if receipt.reason is not None or any(row is None for row in stamps):
            raise ValueError(
                "written graphics receipt requires all three live byte stamps"
            )
    elif any(row is not None for row in stamps):
        raise ValueError("unavailable graphics receipt cannot authorize drawing files")


def check_graphics_files(
    root: Path,
    receipts: Sequence[GraphicsReceipt],
    limits: SchematicContractLimits,
) -> None:
    for receipt in receipts:
        _read_product(root, receipt.request.diagnostics, receipt.diagnostics)
        if receipt.status == "written":
            _check_pair_files(root, receipt, limits)


def _check_pair_files(
    root: Path,
    receipt: GraphicsReceipt,
    limits: SchematicContractLimits,
) -> None:
    _read_product(root, receipt.request.file, receipt.svg)
    paint = _read_product(root, receipt.request.paint_ir, receipt.paint_ir)
    raw = _read_product(root, receipt.request.bindings, receipt.bindings)
    _check_live_bindings(paint, raw, receipt.request, limits)


def _check_live_bindings(
    paint: bytes,
    raw: bytes,
    request: GraphicsRequest,
    limits: SchematicContractLimits,
) -> None:
    preflight_json_bytes(paint, limits)
    preflight_json_bytes(raw, limits)
    bindings = GeneratedStructuralCodec().decode(
        dto.PaintBindingsC0.__wn_schema_id__, raw
    )
    if not isinstance(bindings, dto.PaintBindingsC0):
        raise TypeError("graphics bindings decoder returned an unexpected carrier")
    scope = bindings.scope
    if (
        scope.instance_path != list(request.instance_path)
        or scope.document_path != request.document_path
        or scope.page_ref != request.physical_document_key
        or bindings.paint_sha256 != sha256(paint).hexdigest()
    ):
        raise ValueError(
            "published graphics bindings contradict the exact live request/paint"
        )


def _read_product(root: Path, relative: str, stamp: _ProductStamp | None) -> bytes:
    if stamp is None:
        raise ValueError("published graphics product has no live byte stamp")
    path = check_bundle_file(root, relative)
    if path.stat().st_size != stamp.length:
        raise ValueError("published graphics length differs from the live pair")
    with path.open("rb") as stream:
        raw = stream.read(stamp.length + 1)
    if len(raw) != stamp.length or sha256(raw).hexdigest() != stamp.sha256:
        raise ValueError("published graphics bytes differ from the live pair")
    return raw
