"""Data-first review bundles from public owned Design/System preparation.

A schematic page that cannot be drawn never stops the review. It becomes an
unavailable row with its diagnostics file, and the bundle is still written.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import logging
from pathlib import Path

from altium_monkey import AltiumCompilation
from altium_monkey.altium_system import AltiumSystem
from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    resolve_limits,
)
from altium_monkey.sch_compiled_design.generated import models as dto

from ._design_review_inventory import (
    ReviewPlan,
    SourceDocumentExport,
    build_review_plan,
    compilation_entry,
)
from ._design_review_owner import PreparedReview, prepare_review
from ._design_review_notes import document_notes_bytes
from ._design_review_pcb import document_context_bytes
from ._design_review_graphics import GraphicsReceipt, encode_report, publish_graphics
from ._design_review_pcb_graphics import (
    PcbGraphicsReceipt,
    PcbReviewOptions,
    prepare_pcb_graphics,
    publish_pcb_graphics,
)
from ._design_review_publication import (
    OWNED_FILES,
    REPORT,
    preflight_bundle_destinations,
    prepare_output_root,
    replace_bundle_file,
)
from .design_review_c0_validation import (
    encode_manifest,
    validate_design_review_manifest,
    validate_schematic_source_bytes,
)
from .contracts.generated.design_review_manifest import (
    DesignReviewManifestC2,
    ReviewArtifactC2,
    WrittenReviewArtifactC2,
)
from .contracts.generated.public import decode_contract

log = logging.getLogger(__name__)

SCHEMA = "altium_cruncher.design_review_manifest.c2"


def prepare_compilation(
    input_file: Path, *, limits: SchematicContractLimits | None = None
) -> AltiumCompilation:
    """Prepare exactly one natural root through the public owning service."""
    active = resolve_limits(limits)
    if input_file.suffix.casefold() == ".prjmbd":
        system = AltiumSystem.from_file(input_file)
        return AltiumCompilation(system.compilation.to_dto(), limits=active)
    return AltiumCompilation.from_file(input_file, limits=active)


def write_design_review_c0_bundle(
    input_file: Path,
    output_dir: Path,
    *,
    limits: SchematicContractLimits | None = None,
    pcb_options: PcbReviewOptions | None = None,
) -> DesignReviewManifestC2:
    """Publish a rerunnable checked bundle, with incomplete-first failure ordering.

    Only preparation of the input and publication I/O raise; a page that cannot
    be drawn is an unavailable outcome of a complete bundle.
    """
    active = resolve_limits(limits)
    root = prepare_output_root(output_dir)
    incomplete: DesignReviewManifestC2 = {
        "schema": SCHEMA,
        "status": "incomplete",
        "input": str(input_file),
        "artifacts": [],
        "issues": [],
    }
    validate_design_review_manifest(incomplete, None, root, limits=active)
    log.info("Preparing data-first review: %s", input_file)
    owner = prepare_review(input_file, limits=active)
    compilation = owner.compilation
    data = compilation.to_dto()
    incomplete["input"] = compilation_entry(data)
    declarations = owner.declared_system_documents()
    plan = build_review_plan(data, active, system_documents=declarations)
    pcb_receipts = prepare_pcb_graphics(owner, plan, pcb_options or PcbReviewOptions())
    allowed_paths = _planned_paths(plan, pcb_receipts)
    preflight_bundle_destinations(root, allowed_paths)
    _protect_inputs(root, input_file, owner, pcb_receipts, allowed_paths, pcb_options)
    replace_bundle_file(
        root, "design_review_manifest.json", encode_manifest(incomplete)
    )
    try:
        incomplete["issues"] = list(plan.issues)
        published: set[str] = set()
        replace_bundle_file(
            root, "compilation.json", compilation.to_json(limits=active) + b"\n"
        )
        published.add("compilation.json")
        incomplete["compilation"] = "compilation.json"
        receipts: list[GraphicsReceipt] = []
        _publish_outcomes(
            root,
            owner,
            plan,
            incomplete["artifacts"],
            published,
            receipts,
            pcb_receipts,
            active,
        )
        replace_bundle_file(root, REPORT, encode_report(incomplete["input"], receipts))
        published.add(REPORT)
        incomplete["report"] = REPORT
        unavailable = sum(
            row["status"] == "unavailable" for row in incomplete["artifacts"]
        )
        written_graphics = sum(receipt.status == "written" for receipt in receipts)
        unavailable_graphics = len(receipts) - written_graphics
        replace_bundle_file(
            root,
            "README.md",
            _readme(data, unavailable, written_graphics, unavailable_graphics),
        )
        published.add("README.md")
        incomplete["readme"] = "README.md"
        complete: DesignReviewManifestC2 = {
            "schema": SCHEMA,
            "status": "complete",
            "input": incomplete["input"],
            "compilation": "compilation.json",
            "readme": "README.md",
            "report": REPORT,
            "artifacts": list(incomplete["artifacts"]),
            "issues": list(plan.issues),
        }
        validate_design_review_manifest(
            complete,
            compilation,
            root,
            published_paths=published,
            system_documents=declarations,
            plan=plan,
            graphics_receipts=receipts,
            pcb_sources=owner._pcb_sources,
            pcb_graphics_receipts=pcb_receipts,
            owner=owner,
            limits=active,
        )
        replace_bundle_file(
            root, "design_review_manifest.json", encode_manifest(complete)
        )
    except Exception as error:
        incomplete["issues"].append(str(error) or type(error).__name__)
        try:
            replace_bundle_file(
                root, "design_review_manifest.json", encode_manifest(incomplete)
            )
        except Exception:
            # Failure-detail publication is best effort; retain the original error.
            log.debug("Could not publish review failure detail", exc_info=True)
        raise
    root_definition = next(
        row for row in data.definitions if row.id == data.root_definition_ref
    )
    log.info(
        "Data-first review: %s root; %d definitions",
        root_definition.kind,
        len(data.definitions),
    )
    log.info("Review manifest: %s", root / "design_review_manifest.json")
    log.info("Review report: %s", root / REPORT)
    log.info("Compilation: %s", root / "compilation.json")
    log.info("Review README: %s", root / "README.md")
    log.info(
        "Schematic graphics: %d of %d page(s) written", written_graphics, len(receipts)
    )
    if unavailable_graphics:
        log.warning(
            "Schematic pages unavailable: %d; see %s",
            unavailable_graphics,
            root / REPORT,
        )
    labels = {
        "pcb_graphics": "PCB graphics",
        "pcb_rules_and_classes": "PCB routing context",
        "system_schematic": "System schematic",
        "system_assembly": "System assembly",
        "source_document_json": "Source document JSON",
        "notes": "Notes",
    }
    for artifact in complete["artifacts"]:
        if (
            artifact["status"] == "unavailable" or artifact["status"] == "failed"
        ) and artifact["kind"] != "schematic_graphics":
            log.warning(
                "%s %s: %s: %s",
                labels[artifact["kind"]],
                artifact["status"],
                artifact.get("document_path", "(no source document)"),
                artifact["reason"],
            )
            if artifact["status"] == "unavailable" and "diagnostics" in artifact:
                log.info("  Report: %s", root / artifact["diagnostics"])
    for issue in complete["issues"]:
        log.warning("Review notice: %s", issue)
    _print_pcb_diagnostics(root, pcb_receipts)
    return complete


def _print_pcb_diagnostics(
    root: Path, receipts: tuple[PcbGraphicsReceipt, ...]
) -> None:
    for receipt in receipts:
        # The retained operation already authenticated these exact report bytes.
        report = decode_contract("pcb_svg_report", json.loads(receipt.report))
        report_path = root / receipt.request.diagnostics
        _print_diagnostics(report["board"], report["diagnostics"], report_path)
        for output in report["outputs"]:
            if output["status"] == "written":
                log.info("PCB SVG: %s", root / output["file"])
            else:
                log.warning(
                    "PCB SVG unavailable: %s: %s; see %s",
                    output["name"],
                    output["reason"],
                    report_path,
                )
            _print_diagnostics(output["name"], output["diagnostics"], report_path)
            for product in output["copper_products"]:
                _print_diagnostics(output["name"], product["diagnostics"], report_path)
            for operation in output.get("clipping", []):
                _print_diagnostics(
                    output["name"], operation["diagnostics"], report_path
                )


def _print_diagnostics(
    context: str, diagnostics: Sequence[Mapping[str, object]], report: Path
) -> None:
    for diagnostic in diagnostics:
        level = {
            "error": logging.ERROR,
            "warning": logging.WARNING,
            "info": logging.INFO,
        }[str(diagnostic["severity"])]
        log.log(
            level,
            "%s: %s: %s; see %s",
            diagnostic["severity"],
            context,
            diagnostic["message"],
            report,
        )


def _protect_inputs(
    root: Path,
    input_file: Path,
    owner: PreparedReview,
    receipts: tuple[PcbGraphicsReceipt, ...],
    destinations: tuple[str, ...],
    options: PcbReviewOptions | None,
) -> None:
    paths = _input_paths(input_file, owner, receipts, options)
    for relative in destinations:
        destination = root.joinpath(*relative.split("/"))
        for source in paths:
            if destination.resolve() == source.resolve() or _same_file(
                destination, source
            ):
                raise ValueError(f"Review output aliases a protected input: {source}")


def _input_paths(
    input_file: Path,
    owner: PreparedReview,
    receipts: tuple[PcbGraphicsReceipt, ...],
    options: PcbReviewOptions | None,
) -> tuple[Path, ...]:
    paths = [input_file, *(receipt.config_path for receipt in receipts)]
    if options is not None and options.config is not None:
        paths.append(options.config)
    paths.extend(
        member.resolved_path
        for member in owner.system_documents or ()
        if member.resolved_path is not None
    )
    for definition in owner.compilation.to_dto().definitions:
        paths.extend(_definition_inputs(definition))
    return tuple(dict.fromkeys(path.absolute() for path in paths))


def _definition_inputs(definition: dto.CompilationDefinition) -> list[Path]:
    paths = [Path(row.document_path) for row in definition.boards]
    if isinstance(definition.source, dto.CompilationDesignSource):
        paths.append(Path(definition.source.entry_path))
    elif isinstance(definition.source, dto.SystemSource):
        paths.append(Path(definition.source.project_path))
    if isinstance(definition.schematic, dto.CompilationSchematic):
        paths.extend(Path(page.document_path) for page in definition.schematic.pages)
    return paths


def _same_file(left: Path, right: Path) -> bool:
    try:
        return left.samefile(right)
    except FileNotFoundError:
        return False


def _publish_outcomes(
    root: Path,
    owner: PreparedReview,
    plan: ReviewPlan,
    prefix: list[ReviewArtifactC2],
    published: set[str],
    receipts: list[GraphicsReceipt],
    pcb_receipts: tuple[PcbGraphicsReceipt, ...],
    limits: SchematicContractLimits,
) -> None:
    source_exports = {row.file: row for row in plan.source_exports}
    notes_exports = {row.file: row for row in plan.notes_exports}
    pcb_exports = {
        (row.definition_ref, row.document_path): row for row in plan.pcb_context_exports
    }
    allowed = _planned_paths(plan, pcb_receipts)
    graphics = iter(plan.graphics_requests)
    pcb_graphics = iter(pcb_receipts)
    for row in plan.artifacts:
        if row["kind"] == "pcb_graphics":
            pcb_receipt = next(pcb_graphics)
            publish_pcb_graphics(root, pcb_receipt, allowed, published, limits)
            prefix.append(pcb_receipt.outcome())
            continue
        if row["kind"] == "pcb_rules_and_classes":
            export = pcb_exports[(row["definition_ref"], row.get("document_path", ""))]
            reason = owner._pcb_sources.missing_reason(export.document_path)
            outcome: ReviewArtifactC2
            if reason is not None:
                outcome = {
                    "kind": "pcb_rules_and_classes",
                    "definition_ref": export.definition_ref,
                    "document_path": export.document_path,
                    "status": "unavailable",
                    "reason": reason,
                }
            else:
                raw = document_context_bytes(owner._pcb_sources, export, limits)
                replace_bundle_file(root, export.file, raw, allowed_paths=allowed)
                published.add(export.file)
                outcome = {
                    "kind": "pcb_rules_and_classes",
                    "definition_ref": export.definition_ref,
                    "document_path": export.document_path,
                    "status": "written",
                    "file": export.file,
                }
            prefix.append(outcome)
            continue
        if row["kind"] == "schematic_graphics":
            request = next(graphics)
            log.info("Processing compiled page: %s", Path(request.document_path).name)
            receipt = publish_graphics(root, owner, request, allowed, published, limits)
            if receipt.status == "written":
                log.info("Schematic SVG: %s", request.file)
                log.info("Schematic IR: %s", request.paint_ir)
            else:
                log.warning(
                    "Schematic SVG unavailable: %s: %s; see %s",
                    Path(request.document_path).name,
                    receipt.reason,
                    request.diagnostics,
                )
            if any(receipt.severities):
                level = logging.WARNING if sum(receipt.severities[:2]) else logging.INFO
                log.log(
                    level,
                    "Schematic drawing diagnostics: %s: %d error(s), %d warning(s), %d info; see %s",
                    request.file,
                    *receipt.severities,
                    request.diagnostics,
                )
            receipts.append(receipt)
            prefix.append(receipt.outcome())
            continue
        if row["status"] == "written":
            _publish_document(
                root,
                owner,
                row,
                source_exports,
                notes_exports,
                allowed,
                published,
                limits,
            )
        prefix.append(row)


def _publish_document(
    root: Path,
    owner: PreparedReview,
    row: WrittenReviewArtifactC2,
    sources: dict[str, SourceDocumentExport],
    notes: dict[str, SourceDocumentExport],
    allowed: tuple[str, ...],
    published: set[str],
    limits: SchematicContractLimits,
) -> None:
    if row["kind"] == "notes":
        export = notes[row["file"]]
        raw = document_notes_bytes(owner, export, limits)
    else:
        export = sources[row["file"]]
        raw = owner.schematic_source_json(
            export.definition_ref, export.document_path, limits=limits
        )
        validate_schematic_source_bytes(raw, limits)
    replace_bundle_file(root, export.file, raw, allowed_paths=allowed)
    published.add(export.file)


def _planned_paths(
    plan: ReviewPlan, pcb_receipts: tuple[PcbGraphicsReceipt, ...] = ()
) -> tuple[str, ...]:
    return (
        *OWNED_FILES,
        *(row.file for row in plan.source_exports),
        *(row.file for row in plan.notes_exports),
        *(row.file for row in plan.pcb_context_exports),
        *(path for request in plan.graphics_requests for path in request.paths()),
        *(path for receipt in pcb_receipts for path in receipt.paths()),
    )


def _readme(
    data: dto.CompilationC0,
    unavailable: int,
    written_graphics: int,
    unavailable_graphics: int,
) -> bytes:
    root = next(row for row in data.definitions if row.id == data.root_definition_ref)
    text = f"""# Altium Data-First Design Review

Input: `{compilation_entry(data)}`

This bundle contains a checked CompilationC0 with a natural {root.kind} root
and {len(data.definitions)} definitions. Start with `design_review_manifest.json`,
then `compilation.json`. Follow exact definition, instance, net and source
relationships; display names and aliases are not identity or connectivity joins.

This is a data-first bundle with partial artifacts. The manifest records
{unavailable} unavailable outcomes. Authored schematic source documents are written
once per Design/document under `source_documents/`, using the tagged
`altium_monkey.schdoc.interop.a0` contract. These raw source exports are separate
from resolved compilation/graphics and do not promise a lossless archive or scratch
reconstruction of embedded resources. {written_graphics} schematic page outcomes
include SVG, exact Paint IR and source bindings under `schematic_graphics/`, and
{unavailable_graphics} pages could not be drawn. Every page has a
`.diagnostics.json` file beside it: objects left out (error), drawn by a rule not
yet checked against Altium (warning) or skipped as Altium skips them (info), or,
for a page that could not be drawn, why. `design_review_report.json` lists every
page with its outcome and diagnostic counts.
Every schematic file uses the same descriptive source/room/channel stem as
`acr sch-svg`, with a one-based page ordinal; all four sidecars share that stem.
Bindings use physical page keys; the manifest supplies the realized page and full
System instance path. Document-scoped authored notes.a0 files under `notes/`
preserve the existing owner-index suppression rule. Documents with no included
records produce an empty page list; authored empty text is retained. Authored PCB
rules, classes, differential pairs and stored membership are written under
`pcb_context/` where their declared sources are available. Applicability is not
evaluated and no DRC or schematic-to-PCB net join is performed. Configured PCB
graphics are drawn from each board's Fab view by the Fab SVG writer under each
board's `pcb_graphics/` namespace. Its `manifest.json` indexes written SVGs;
`report.json` records every requested output, each copper layer's status and
diagnostics. Emitted element source locator links are unavailable and are
reported explicitly.
System drawings and PCB source JSON are not yet produced. A complete manifest
means the bundle was written, not full graphical DR parity.
Compiler and source coverage limitations remain in `compilation.json`.

`acr dr`, `design`, and `design-review` produce this c2 bundle. The former
`--no-indexes` option has been removed: CompilationC0 has no b0 lookup-index
switch. The legacy Python `write_design_review_bundle` API remains available;
this CLI change does not retire Design b0 or its strict consumers.

Only files referenced by the current manifest are active bundle products.
An incomplete manifest means the run did not finish, even when earlier files
remain on disk. Re-running in the same output directory preserves unrelated files.
"""
    return text.encode("utf-8")
