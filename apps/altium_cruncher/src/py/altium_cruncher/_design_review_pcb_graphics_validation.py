"""Check current-operation PCB receipts, their outcomes and publication."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from hashlib import sha256
import json
from pathlib import Path
from xml.etree import ElementTree as ET

from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    preflight_json_bytes,
)

from ._design_review_inventory import ReviewPlan
from ._design_review_owner import PreparedReview
from ._design_review_pcb import _PreparedBoard
from ._design_review_pcb_graphics import (
    PcbGraphicsReceipt,
    _RenderedOutput,
    _index,
    _source_wire,
    encode_pcb,
)
from ._design_review_publication import check_bundle_file, portable_output_path
from .contracts.generated.design_review_manifest import ReviewArtifactC2
from .contracts.generated.pcb_svg_report import PcbSvgReportA1
from .contracts.generated.public import decode_contract


def check_pcb_graphics_receipt(
    receipt: PcbGraphicsReceipt, limits: SchematicContractLimits
) -> None:
    """Validate original objects and observations without querying products again."""
    if receipt._origin.receipt is not receipt:
        raise ValueError("PCB graphics receipt is not the original prepared operation")
    report_text, _ = preflight_json_bytes(receipt.report, limits)
    report = decode_contract("pcb_svg_report", json.loads(report_text))
    index_text, _ = preflight_json_bytes(receipt.index, limits)
    index = decode_contract("pcb_svg_manifest", json.loads(index_text))
    if (
        report["document_path"] != receipt.request.document_path
        or report["board"] != index["board"]
    ):
        raise ValueError("PCB report contradicts its exact prepared document")
    if index != _index(index["board"], receipt.design.entry_path.name, receipt.outputs):
        raise ValueError(
            "PCB index differs from this operation's ordered written outputs"
        )
    if report["outputs"] != [row.outcome for row in receipt.outputs]:
        raise ValueError(
            "PCB report differs from this operation's ordered output outcomes"
        )
    _check_source(receipt, report)
    _check_destinations(receipt)
    for output in receipt.outputs:
        _check_output(receipt, output)


def _check_destinations(receipt: PcbGraphicsReceipt) -> None:
    destinations = {
        receipt.request.file.casefold(),
        receipt.request.diagnostics.casefold(),
    }
    for output in receipt.outputs:
        if output.outcome["status"] == "written":
            expected = f"{receipt.request.output_dir}/{output.request.file}"
            if output.outcome["file"] != expected:
                raise ValueError(
                    "PCB report output is not its exact namespace/index join"
                )
            portable_output_path(expected)
            if expected.casefold() in destinations:
                raise ValueError("Configured PCB output destinations collide")
            destinations.add(expected.casefold())


def _check_source(receipt: PcbGraphicsReceipt, report: PcbSvgReportA1) -> None:
    if not isinstance(receipt.source, _PreparedBoard):
        if report["source"] is not None or receipt.fab is not None:
            raise ValueError(
                "Missing PCB source cannot provide a source hash or Fab view"
            )
        return
    expected_source, _ = _source_wire(receipt.design, receipt.source)
    if (
        report["source"] != expected_source
        or receipt.request.document_path != receipt.source.document_path
    ):
        raise ValueError(
            "PCB report source differs from its retained bytes and child context"
        )
    if receipt.fab is not None and receipt.fab.document is not receipt.source.document:
        raise ValueError(
            "PCB Fab view is not bound to the retained routing Source object"
        )


def _check_output(receipt: PcbGraphicsReceipt, output: _RenderedOutput) -> None:
    if encode_pcb(output.outcome) != output._outcome_bytes:
        raise ValueError("PCB output observations changed after preparation")
    if output.outcome["status"] != "written":
        if output.svg is not None:
            raise ValueError("Unavailable PCB output cannot claim a written image")
        return
    if output.svg is None or receipt.fab is None:
        raise ValueError("Written PCB output requires its Fab and written image")
    if output.outcome["source_links"]:
        raise ValueError("The Fab view states no emitted-element source links")
    _check_group(output.svg.decode("utf-8"), output.request.group_id)


def _check_group(svg: str, group_id: str) -> None:
    document = ET.fromstring(svg)
    groups = [node for node in document.iter() if node.get("id") == group_id]
    if len(groups) != 1 or groups[0].tag != "{http://www.w3.org/2000/svg}g":
        raise ValueError("PCB configured group is not the actual unique emitted group")


def check_pcb_graphics_outcomes(
    rows: Sequence[ReviewArtifactC2],
    complete: bool,
    plan: ReviewPlan | None,
    owner: PreparedReview | None,
    receipts: Sequence[PcbGraphicsReceipt],
    root: Path,
    published: Collection[str],
    limits: SchematicContractLimits,
) -> None:
    requested = () if plan is None else plan.pcb_graphics_requests
    actual = [row for row in rows if row["kind"] == "pcb_graphics"]
    if not requested:
        if receipts or actual:
            raise ValueError("PCB outcomes require the actual current-operation plan")
        return
    if owner is None:
        raise ValueError("PCB graphics validation requires its retained review owner")
    _check_coverage(len(requested), complete, actual, receipts)
    _check_planned_receipts(plan, owner, receipts, limits)
    for row, receipt in zip(actual, receipts):
        if row != receipt.outcome():
            raise ValueError("PCB artifact differs from this run's actual outcome")
        _check_files(receipt, root, published)


def _check_coverage(
    requested: int,
    complete: bool,
    actual: Sequence[ReviewArtifactC2],
    receipts: Sequence[PcbGraphicsReceipt],
) -> None:
    if len(receipts) != requested:
        raise ValueError(
            "PCB graphics requires one receipt for every prepared board scope"
        )
    if complete and len(actual) != len(receipts):
        raise ValueError("Complete review omits prepared PCB graphics outcomes")


def _check_planned_receipts(
    plan: ReviewPlan | None,
    owner: PreparedReview,
    receipts: Sequence[PcbGraphicsReceipt],
    limits: SchematicContractLimits,
) -> None:
    if plan is None:
        raise ValueError("PCB receipts require this operation's exact plan")
    requested = plan.pcb_graphics_requests
    for request, receipt in zip(requested, receipts, strict=True):
        if receipt.request is not request:
            raise ValueError(
                "PCB receipt is not this operation's original planned request"
            )
        _check_owner(receipt, owner)
        check_pcb_graphics_receipt(receipt, limits)


def _check_owner(receipt: PcbGraphicsReceipt, owner: PreparedReview) -> None:
    if receipt.source is not owner._pcb_sources.sources[receipt.request.document_path]:
        raise ValueError("PCB receipt does not retain this operation's source owner")
    if receipt.design != owner.pcb_design_context(receipt.request.definition_ref):
        raise ValueError("PCB receipt belongs to another logical child Design context")


def _check_files(
    receipt: PcbGraphicsReceipt, root: Path, published: Collection[str]
) -> None:
    for path, raw in _receipt_files(receipt):
        if path not in published:
            raise ValueError("PCB product was not published by this operation")
        observed = check_bundle_file(root, path).read_bytes()
        if (
            len(observed) != len(raw)
            or sha256(observed).digest() != sha256(raw).digest()
        ):
            raise ValueError(
                "Published PCB product differs from its current-operation receipt"
            )


def _receipt_files(receipt: PcbGraphicsReceipt) -> tuple[tuple[str, bytes], ...]:
    files = [
        (receipt.request.file, receipt.index),
        (receipt.request.diagnostics, receipt.report),
    ]
    for output in receipt.outputs:
        if output.outcome["status"] == "written":
            if output.svg is None:
                raise ValueError("Written PCB output has no written image")
            files.append((output.outcome["file"], output.svg))
    return tuple(files)
