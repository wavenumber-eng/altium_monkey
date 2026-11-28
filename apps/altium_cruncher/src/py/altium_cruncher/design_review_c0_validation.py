"""Semantic checks for this writer's bounded data-first review product."""

from __future__ import annotations

from collections.abc import Collection, Sequence, Mapping
import json
import os
from pathlib import Path

from altium_monkey import AltiumCompilation
from altium_monkey.altium_prjmbd import PrjMbdMember
from altium_monkey.altium_sch_interop_contract import SCHDOC_INTEROP_SCHEMA
from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    preflight_json_bytes,
    resolve_limits,
)

from ._design_review_inventory import (
    ReviewPlan,
    SourceDocumentExport,
    build_review_plan,
    compilation_entry,
)
from ._design_review_publication import check_bundle_file, portable_output_path
from ._design_review_notes import validate_document_notes_bytes
from ._design_review_pcb import _PreparedBoards, check_pcb_outcomes
from ._design_review_owner import PreparedReview
from ._design_review_pcb_graphics import PcbGraphicsReceipt
from ._design_review_pcb_graphics_validation import check_pcb_graphics_outcomes
from ._design_review_graphics import (
    GraphicsReceipt,
    check_graphics_outcomes,
    check_graphics_files,
)
from ._design_review_publication import REPORT
from ._design_review_graphics import encode_report
from .contracts.generated.design_review_manifest import (
    DesignReviewManifestC2,
    ReviewArtifactC2,
    WrittenReviewArtifactC2,
)
from .contracts.generated.public import decode_contract


def artifact_scope(row: ReviewArtifactC2) -> tuple[object, ...]:
    path = row.get("instance_path")
    return (
        row["kind"],
        row["definition_ref"],
        None if path is None else tuple(path),
        row.get("realized_page_ref"),
        row.get("document_path"),
    )


def encode_manifest(value: object) -> bytes:
    return (
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        + b"\n"
    )


def validate_design_review_manifest(
    value: object,
    compilation: AltiumCompilation | None,
    output_dir: Path,
    *,
    published_paths: Collection[str] = (),
    system_documents: Sequence[PrjMbdMember] | None = None,
    plan: ReviewPlan | None = None,
    graphics_receipts: Sequence[GraphicsReceipt] = (),
    pcb_sources: _PreparedBoards | None = None,
    pcb_graphics_receipts: Sequence[PcbGraphicsReceipt] = (),
    owner: PreparedReview | None = None,
    limits: SchematicContractLimits | None = None,
) -> DesignReviewManifestC2:
    """Validate generated shape, exact request scope, and current-run published files.

    published_paths is supplied by the owning writer, never inferred from disk.
    This is not an importer that authenticates arbitrary pre-existing bundles.
    """
    active = resolve_limits(limits)
    preflight_json_bytes(encode_manifest(value), active)
    manifest = decode_contract("design_review_manifest", value)
    _check_header(manifest)
    root = Path(os.path.abspath(output_dir))
    if compilation is None:
        _check_unprepared(manifest)
        if graphics_receipts or pcb_graphics_receipts:
            raise ValueError("unprepared review cannot contain graphics receipts")
    else:
        _check_prepared(manifest, compilation, active, system_documents, plan)
        check_graphics_outcomes(
            manifest["artifacts"],
            manifest["status"] == "complete",
            plan,
            graphics_receipts,
            active,
        )
    _check_publication(manifest, root, published_paths, plan, active)
    _check_report(manifest, root, graphics_receipts)
    check_pcb_outcomes(manifest["artifacts"], plan, pcb_sources, root, active)
    check_graphics_files(root, graphics_receipts, active)
    check_pcb_graphics_outcomes(
        manifest["artifacts"],
        manifest["status"] == "complete",
        plan,
        owner,
        pcb_graphics_receipts,
        root,
        published_paths,
        active,
    )
    return manifest


def _check_header(manifest: DesignReviewManifestC2) -> None:
    if not manifest["input"].strip() or any(
        not issue.strip() for issue in manifest["issues"]
    ):
        raise ValueError(
            "review input and issues must contain nonempty human-readable text"
        )


def _check_unprepared(manifest: DesignReviewManifestC2) -> None:
    if (
        manifest["status"] != "incomplete"
        or manifest["artifacts"]
        or "compilation" in manifest
        or "readme" in manifest
        or "report" in manifest
    ):
        raise ValueError("unprepared review must be incomplete without active products")


def _check_prepared(
    manifest: DesignReviewManifestC2,
    compilation: AltiumCompilation,
    active: SchematicContractLimits,
    system_documents: Sequence[PrjMbdMember] | None,
    plan: ReviewPlan | None,
) -> None:
    data = compilation.to_dto()
    if manifest["input"] != compilation_entry(data):
        raise ValueError("manifest input differs from the actual prepared root entry")
    expected = plan or build_review_plan(
        data, active, system_documents=system_documents
    )
    if expected.root_definition_ref != data.root_definition_ref:
        raise ValueError("operation plan belongs to a different compilation root")
    _check_inventory(manifest, expected, admitted_sources=plan is not None)
    if manifest["status"] == "complete":
        if (
            manifest.get("compilation") != "compilation.json"
            or manifest.get("readme") != "README.md"
            or manifest.get("report") != REPORT
        ):
            raise ValueError(
                "complete review requires its published compilation, README and report"
            )
        if not set(expected.issues).issubset(manifest["issues"]):
            raise ValueError("review omits the System drawing inventory limitation")


def _check_inventory(
    manifest: DesignReviewManifestC2, expected: ReviewPlan, *, admitted_sources: bool
) -> None:
    scopes = [artifact_scope(row) for row in manifest["artifacts"]]
    if len(set(scopes)) != len(scopes):
        raise ValueError("review contains duplicate artifact outcomes")
    expected_scopes = [artifact_scope(row) for row in expected.artifacts]
    if manifest["status"] == "complete":
        if set(scopes) != set(expected_scopes):
            raise ValueError(
                "complete review does not contain the exact requested artifact inventory"
            )
    elif scopes != expected_scopes[: len(scopes)]:
        raise ValueError(
            "incomplete review outcomes must be a prefix of the requested inventory"
        )
    for row in manifest["artifacts"]:
        _check_outcome(row, manifest["status"] == "complete")
    if admitted_sources and manifest["status"] == "complete":
        _check_complete_statuses(manifest, expected)


def _check_complete_statuses(
    manifest: DesignReviewManifestC2, expected: ReviewPlan
) -> None:
    outcomes = {artifact_scope(row): row["status"] for row in expected.artifacts}
    if any(
        row["status"] != outcomes[artifact_scope(row)]
        for row in manifest["artifacts"]
        if row["kind"]
        not in {"schematic_graphics", "pcb_rules_and_classes", "pcb_graphics"}
    ):
        raise ValueError(
            "complete review outcome statuses differ from the actual operation plan"
        )


def _check_outcome(row: ReviewArtifactC2, complete: bool) -> None:
    if row["status"] == "failed" and complete:
        raise ValueError("failed artifact outcomes require an incomplete review")
    if row["status"] != "written" and not row["reason"].strip():
        raise ValueError(
            "artifact outcome reasons must be nonempty human-readable text"
        )


def _active_paths(manifest: DesignReviewManifestC2) -> list[str]:
    active_paths: list[str] = []
    for field, owned in (
        ("compilation", "compilation.json"),
        ("readme", "README.md"),
        ("report", REPORT),
    ):
        path = manifest.get(field)
        if path is not None:
            if path != owned:
                raise ValueError(
                    "review top-level paths must name the writer's owned products"
                )
            active_paths.append(path)
    for row in manifest["artifacts"]:
        if row["status"] == "written":
            active_paths.extend(_artifact_paths(row))
        elif (
            row["kind"] in {"schematic_graphics", "pcb_graphics"}
            and row["status"] == "unavailable"
        ):
            if "diagnostics" not in row:
                raise ValueError("every graphics outcome requires its diagnostics")
            active_paths.append(row["diagnostics"])
        elif "diagnostics" in row:
            raise ValueError("diagnostics paths belong only to graphics")
    return active_paths


def _artifact_paths(row: WrittenReviewArtifactC2) -> tuple[str, ...]:
    if row["kind"] == "pcb_graphics":
        if "diagnostics" not in row or "paint_ir" in row or "bindings" in row:
            raise ValueError("written PCB graphics requires its index and report only")
        return row["file"], row["diagnostics"]
    if row["kind"] == "schematic_graphics":
        if "paint_ir" not in row or "bindings" not in row or "diagnostics" not in row:
            raise ValueError(
                "written schematic graphics requires its sidecars and diagnostics"
            )
        return row["file"], row["paint_ir"], row["bindings"], row["diagnostics"]
    if "paint_ir" in row or "bindings" in row or "diagnostics" in row:
        raise ValueError(
            "Paint IR, bindings and diagnostics paths belong only to schematic graphics"
        )
    return (row["file"],)


def _check_publication(
    manifest: DesignReviewManifestC2,
    root: Path,
    published: Collection[str],
    plan: ReviewPlan | None,
    limits: SchematicContractLimits,
) -> None:
    seen: set[str] = {"design_review_manifest.json"}
    identities: set[tuple[int, int]] = set()
    for relative in _active_paths(manifest):
        portable_output_path(relative)
        alias = relative.casefold()
        if alias in seen:
            raise ValueError("review output paths alias another active product")
        seen.add(alias)
        if relative not in published:
            raise ValueError("review references a file not published by this operation")
        path = check_bundle_file(root, relative)
        if not path.is_file():
            raise ValueError("review references a missing published regular file")
        observed = path.stat()
        identity = observed.st_dev, observed.st_ino
        if identity in identities:
            raise ValueError("review output paths alias the same regular file")
        identities.add(identity)
    _check_written_sources(manifest, root, plan, limits)


def _check_report(
    manifest: DesignReviewManifestC2,
    root: Path,
    receipts: Sequence[GraphicsReceipt],
) -> None:
    """A complete review's report is exactly the report of its page receipts."""
    if manifest["status"] != "complete" or "report" not in manifest:
        return
    with check_bundle_file(root, manifest["report"]).open("rb") as stream:
        raw = stream.read()
    if raw != encode_report(manifest["input"], receipts):
        raise ValueError("review report differs from this run's page outcomes")
    decode_contract("design_review_report", json.loads(raw))


def _check_written_sources(
    manifest: DesignReviewManifestC2,
    root: Path,
    plan: ReviewPlan | None,
    limits: SchematicContractLimits,
) -> None:
    exports = (
        {}
        if plan is None
        else {
            (row.definition_ref, row.document_path): row.file
            for row in plan.source_exports
        }
    )
    notes = (
        {}
        if plan is None
        else {
            (row.definition_ref, row.document_path): row for row in plan.notes_exports
        }
    )
    for row in manifest["artifacts"]:
        if row["status"] != "written":
            continue
        if row["kind"] in {
            "schematic_graphics",
            "pcb_rules_and_classes",
            "pcb_graphics",
        }:
            continue
        if row["kind"] == "notes":
            export = notes.get((row["definition_ref"], row.get("document_path", "")))
            _check_written_notes(root, row, export, limits)
            continue
        _check_written_source(root, row, exports, limits)


def _check_written_notes(
    root: Path,
    row: WrittenReviewArtifactC2,
    export: SourceDocumentExport | None,
    limits: SchematicContractLimits,
) -> None:
    if (
        export is None
        or row["file"] != export.file
        or "instance_path" in row
        or "realized_page_ref" in row
    ):
        raise ValueError("written notes must match the exact planned document export")
    path = check_bundle_file(root, export.file)
    with path.open("rb") as stream:
        raw = stream.read()
    validate_document_notes_bytes(raw, export, limits)


def _check_written_source(
    root: Path,
    row: WrittenReviewArtifactC2,
    exports: Mapping[tuple[str, str], str],
    limits: SchematicContractLimits,
) -> None:
    if (
        row["kind"] != "source_document_json"
        or "instance_path" in row
        or "realized_page_ref" in row
    ):
        raise ValueError(
            "only planned definition-level schematic sources can be written"
        )
    expected = exports.get((row["definition_ref"], row.get("document_path", "")))
    if expected is None or row["file"] != expected:
        raise ValueError(
            "written source path does not match the exact operation plan mapping"
        )
    path = check_bundle_file(root, expected)
    with path.open("rb") as stream:
        raw = stream.read()
    validate_schematic_source_bytes(raw, limits)


def validate_schematic_source_bytes(
    raw: bytes, limits: SchematicContractLimits
) -> None:
    """Consume the emitted tagged envelope without rebuilding a source document."""
    text, framing = preflight_json_bytes(raw, limits)
    if framing.schema != SCHDOC_INTEROP_SCHEMA:
        raise ValueError("written schematic source has an unsupported tagged contract")
    value = json.loads(text)
    if not isinstance(value, dict) or set(value) != {"schema", "document"}:
        raise ValueError("written schematic source requires the exact tagged envelope")
    document = value["document"]
    if not isinstance(document, dict) or set(document) != {"Header", "Objects"}:
        raise ValueError(
            "written schematic source requires exact Header/Objects document shape"
        )
    if not isinstance(document["Header"], dict) or not isinstance(
        document["Objects"], list
    ):
        raise ValueError("written schematic source Header/Objects have invalid types")
    if any(not isinstance(row, dict) for row in document["Objects"]):
        raise ValueError("written schematic source Objects must contain objects")
