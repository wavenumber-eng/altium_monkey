"""Retained optional PCB owners and bounded authored routing-context products."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import time
from types import MappingProxyType

from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    preflight_json_bytes,
    preflight_mapping,
)
from altium_monkey.sch_compiled_design.generated import models as dto

from ._design_review_inventory import ReviewPlan, SourceDocumentExport
from ._design_review_publication import check_bundle_file
from .altium_cruncher_pcb_routing_context import build_pcb_routing_context_payload
from .contracts.generated.design_review_manifest import ReviewArtifactC2
from .contracts.generated.pcb_routing_context import PcbRoutingContext
from .contracts.generated.public import decode_contract


@dataclass(frozen=True, slots=True)
class _MissingBoard:
    reason: str


@dataclass(frozen=True, slots=True)
class _PreparedBoard:
    document_path: str
    read_path: Path
    document: AltiumPcbDoc
    original_sha256: str


@dataclass(frozen=True, slots=True)
class _PreparedBoards:
    sources: Mapping[str, _PreparedBoard | _MissingBoard]

    def missing_reason(self, document: str) -> str | None:
        source = self.sources[document]
        return source.reason if isinstance(source, _MissingBoard) else None


def _format_file_size(num_bytes: int) -> str:
    if num_bytes >= 1_048_576:
        return f"{num_bytes / 1_048_576:.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


def _unique_board_selectors(value: dto.CompilationC0) -> list[str]:
    selectors: list[str] = []
    seen: set[str] = set()
    for definition in value.definitions:
        if definition.kind != "design":
            continue
        for board in definition.boards:
            if board.document_path not in seen:
                seen.add(board.document_path)
                selectors.append(board.document_path)
    return selectors


def _parse_pcb_bytes(
    raw: bytes, label: str, spinner_factory: Callable[[str], object] | None
) -> AltiumPcbDoc:
    ctx = spinner_factory(label) if spinner_factory is not None else None
    if ctx is not None and hasattr(ctx, "__enter__"):
        with ctx:  # type: ignore[union-attr]
            return AltiumPcbDoc.from_bytes(raw, filename=None)
    return AltiumPcbDoc.from_bytes(raw, filename=None)


def prepare_boards(
    value: dto.CompilationC0,
    limits: SchematicContractLimits,
    *,
    on_load_board: Callable[[int, int, str, int, float | None, str | None], None]
    | None = None,
    spinner_factory: Callable[[str], object] | None = None,
) -> _PreparedBoards:
    """Read each exact declared selector once, recording only actual missing reads."""
    del limits
    selectors = _unique_board_selectors(value)
    sources: dict[str, _PreparedBoard | _MissingBoard] = {}
    total = len(selectors)
    for idx, selector in enumerate(selectors, start=1):
        name = Path(selector).name
        try:
            read_path = Path(selector).absolute()
            raw = read_path.read_bytes()
        except FileNotFoundError:
            reason = f"PCB routing context source is missing: {selector}"
            sources[selector] = _MissingBoard(reason)
            if on_load_board is not None:
                on_load_board(idx, total, name, 0, None, reason)
            continue

        t0 = time.perf_counter()
        label = f"Loading PCB [{idx}/{total}] {name} ({_format_file_size(len(raw))})..."
        document = _parse_pcb_bytes(raw, label, spinner_factory)
        elapsed = time.perf_counter() - t0
        sources[selector] = _PreparedBoard(
            selector, read_path, document, sha256(raw).hexdigest()
        )
        if on_load_board is not None:
            on_load_board(idx, total, name, len(raw), elapsed, None)
    return _PreparedBoards(MappingProxyType(sources))


def _board_name(document: str) -> str:
    return PurePosixPath(document.replace("\\", "/")).stem


def document_context_bytes(
    sources: _PreparedBoards,
    export: SourceDocumentExport,
    limits: SchematicContractLimits,
) -> bytes:
    source = sources.sources[export.document_path]
    if isinstance(source, _MissingBoard):
        raise ValueError("missing PCB has no authored routing-context product")
    failures = source.document.routing_context_parse_failures()
    if failures:
        raise failures[0].error
    value = build_pcb_routing_context_payload(
        source.document,
        source=export.document_path,
        board=_board_name(export.document_path),
    )
    preflight_mapping(value, limits)
    result = bytearray()
    encoder = json.JSONEncoder(indent=2, ensure_ascii=False, allow_nan=False)
    for text in encoder.iterencode(value):
        chunk = text.encode("utf-8")
        result.extend(chunk)
    result.extend(b"\n")
    raw = bytes(result)
    validate_document_context_bytes(raw, export, limits)
    return raw


def validate_document_context_bytes(
    raw: bytes, export: SourceDocumentExport, limits: SchematicContractLimits
) -> PcbRoutingContext:
    text, framing = preflight_json_bytes(raw, limits)
    if framing.schema != "altium_cruncher.pcb_routing_context.a0":
        raise ValueError("PCB routing context requires its supported tagged contract")
    value = decode_contract("pcb_routing_context", json.loads(text))
    if value["source"] != export.document_path or value["board"] != _board_name(
        export.document_path
    ):
        raise ValueError("PCB routing context header contradicts its exact document")
    _check_summary(value)
    return value


def _check_summary(value: PcbRoutingContext) -> None:
    summary = value["summary"]
    counts = {
        "net_count": len(value["net_memberships"]),
        "net_class_count": len(value["net_classes"]),
        "differential_pair_count": len(value["differential_pairs"]),
        "differential_pair_class_count": len(value["differential_pair_classes"]),
        "rule_count": len(value["rules"]),
        "enabled_rule_count": sum(row["enabled"] is True for row in value["rules"]),
    }
    if any(summary[key] != count for key, count in counts.items()):
        raise ValueError("PCB routing context summary contradicts its authored tables")
    if summary["rules_by_kind"] != dict(Counter(row["kind"] for row in value["rules"])):
        raise ValueError("PCB routing context rule-kind counts contradict its rules")


def check_pcb_outcomes(
    rows: Sequence[ReviewArtifactC2],
    plan: ReviewPlan | None,
    sources: _PreparedBoards | None,
    root: Path,
    limits: SchematicContractLimits,
) -> None:
    exports = (
        {}
        if plan is None
        else {
            (row.definition_ref, row.document_path): row
            for row in plan.pcb_context_exports
        }
    )
    for row in rows:
        if row["kind"] != "pcb_rules_and_classes":
            continue
        if sources is None:
            if row["status"] == "written":
                raise ValueError(
                    "written PCB context requires its retained source owner"
                )
            continue
        export = exports.get((row["definition_ref"], row.get("document_path", "")))
        _check_pcb_outcome(row, export, sources, root, limits)


def _check_pcb_outcome(
    row: ReviewArtifactC2,
    export: SourceDocumentExport | None,
    sources: _PreparedBoards,
    root: Path,
    limits: SchematicContractLimits,
) -> None:
    if export is None or "instance_path" in row or "realized_page_ref" in row:
        raise ValueError("PCB context must match its exact planned document scope")
    reason = sources.missing_reason(export.document_path)
    if reason is not None:
        if row["status"] != "unavailable" or row["reason"] != reason:
            raise ValueError(
                "PCB context outcome contradicts its captured missing source"
            )
        return
    if row["status"] != "written" or row["file"] != export.file:
        raise ValueError("loaded PCB context requires its exact written product")
    path = check_bundle_file(root, export.file)
    with path.open("rb") as stream:
        raw = stream.read()
    validate_document_context_bytes(raw, export, limits)
