"""Agent-first Design/System review bundle generator (``acr dr``).

Produces a clean, human- and agent-navigable review bundle from an Altium
``.SchDoc``, ``.PrjPcb``, or ``.PrjMbd`` project:

- ``README.md`` - concise review guide + pointers to other ``acr`` commands
- ``design_review_manifest.json`` - machine index (schema ``d0``)
- ``design_review_report.json`` - schematic page outcomes & diagnostic counts
- ``review_summary.json`` - compact LLM-first index (components, nets, notes, sheets, boards)
- ``compilation.json`` - authoritative compiled connectivity graph (``CompilationC0``)
- ``bom.csv`` - variant-resolved flat BOM
- ``notes.json`` - single consolidated non-empty notes file with SVG bounding boxes
- ``schematics/<sheet>.svg`` + ``<sheet>.layout.json`` - clean Altium sheet names + SVG-space bbox index
- ``pcb/`` - ``pnp.csv``, ``board_summary.json``, ``routing_context.json``, ``manifest.json``,
  ``layers/<LAYER>.svg`` (populated copper layers), and ``views/<view>.svg`` (assembly & diode overlays)

Multi-board ``.PrjMbd`` projects keep system-level ``compilation.json`` and
``review_summary.json`` at the bundle root and place each child design cleanly
under ``designs/<design_stem>/``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import time

from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    resolve_limits,
)
from altium_monkey.altium_schematic_graphics import SchematicGraphicsOptions
from altium_monkey.sch_compiled_design.generated import models as dto

from ._design_review_board_summary import build_board_summary, encode_pnp_csv
from ._design_review_console import DesignReviewUI
from ._design_review_inventory import GraphicsRequest, compilation_entry
from ._design_review_layout import build_page_layout
from ._design_review_owner import PreparedReview, prepare_review
from ._design_review_pcb_graphics import PcbReviewOptions
from ._design_review_pcb_views import (
    build_fab_for_board,
    needs_file_backed_pcbdoc,
    render_dr_pcb_graphics,
)
from ._design_review_publication import (
    prepare_output_root,
    replace_bundle_file,
)
from ._design_review_summary import (
    REVIEW_SUMMARY_SCHEMA,
    build_consolidated_notes_payload,
    build_design_summary_section,
    collect_sheet_notes,
    encode_bom_csv,
    extract_design_components,
    extract_design_erc_hints,
    extract_design_nets,
    extract_power_rails,
    extract_sheet_directives,
)
from ._design_review_system import (
    _SystemReviewData,
    build_system_review_data,
    collect_mated_design_nets,
    encode_system_bom_csv,
)
from ._schematic_output_names import page_svg_filenames, sanitize_filename_stem
from ._schematic_page_diagnostics import (
    encode_page_diagnostics,
    failure_reason,
    page_diagnostic,
    severities,
    unavailable_diagnostic,
)
from .altium_cruncher_pcb_routing_context import build_pcb_routing_context_payload
from .pcb_svg_model_cache import PcbSvgModelCache
from .pcb_svg_render_job import PcbSvgRenderJob
from .pcb_svg_workers import DEFAULT_WORKERS

log = logging.getLogger(__name__)

DESIGN_REVIEW_MANIFEST_D0_SCHEMA = "altium_cruncher.design_review_manifest.d0"
DESIGN_REVIEW_REPORT_SCHEMA = "altium_cruncher.design_review_report.a0"

_SCHEMATIC_SVG_OPTIONS = SchematicGraphicsOptions(wrap_components=True)


@dataclass(frozen=True, slots=True)
class DesignReviewOptions:
    """Options controlling ``acr dr`` bundle generation."""

    pcb: PcbReviewOptions = PcbReviewOptions()
    variant: str | None = None
    include_source_docs: bool = False
    no_color: bool = False
    auto_detected_label: str | None = None


def _json_bytes(payload: object) -> bytes:
    return (
        json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        + b"\n"
    )


def _write_file(root: Path, relative: str, payload: bytes) -> None:
    """Safely replace one portable relative file inside the bundle root."""
    parts = relative.split("/")
    if len(parts) > 1:
        root.joinpath(*parts[:-1]).mkdir(parents=True, exist_ok=True)
    replace_bundle_file(root, relative, payload, allowed_paths=(relative,))


def _design_stem(definition: dto.CompilationDefinition, used: set[str]) -> str:
    raw = definition.id
    if isinstance(definition.source, dto.CompilationDesignSource) and definition.source.entry_path:
        raw = Path(definition.source.entry_path).stem
    base = sanitize_filename_stem(raw, fallback="design")
    candidate = base
    suffix = 2
    while candidate.casefold() in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def _board_stem(document_path: str, used: set[str]) -> str:
    base = sanitize_filename_stem(Path(document_path).stem, fallback="board")
    candidate = base
    suffix = 2
    while candidate.casefold() in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def _design_prefix(is_multiboard: bool, design_slug: str) -> str:
    return f"designs/{design_slug}/" if is_multiboard else ""


def _board_matches_selector(document_path: str, selector: str | None) -> bool:
    if not selector:
        return True
    sel = selector.strip().casefold()
    p = Path(document_path)
    return sel in {
        document_path.casefold(),
        p.name.casefold(),
        p.stem.casefold(),
    }


@dataclass(frozen=True, slots=True)
class _PublishedDesign:
    summary: dict[str, object]
    components: list[dict[str, object]]
    power_rails: list[dict[str, object]]
    source_entry: str


def _collect_design_notes(
    owner: PreparedReview,
    definition: dto.CompilationDefinition,
    pages: list[dto.CompilationPage],
    limits: SchematicContractLimits,
    ui: DesignReviewUI | None,
) -> tuple[dict[str, list[dict[str, object]]], dict[str, list[dict[str, object]]], list[str]]:
    notes_by_doc: dict[str, list[dict[str, object]]] = {}
    notes_by_sheet_name: dict[str, list[dict[str, object]]] = {}
    seen_docs: list[str] = []
    for page in pages:
        if page.document_path in notes_by_doc:
            continue
        seen_docs.append(page.document_path)
        try:
            records = owner.schematic_text_records(
                definition.id, page.document_path, limits=limits
            )
            collected = collect_sheet_notes(page.document_path, records)
        except Exception as error:  # noqa: BLE001
            if ui is not None:
                ui.step_warn(f"Notes unavailable for {Path(page.document_path).name}:", str(error))
            else:
                log.warning("Notes unavailable for %s: %s", Path(page.document_path).name, error)
            collected = []
        notes_by_doc[page.document_path] = collected
        notes_by_sheet_name[Path(page.document_path).name] = collected
    return notes_by_doc, notes_by_sheet_name, seen_docs


def _render_schematic_page(
    owner: PreparedReview,
    req: GraphicsRequest,
    limits: SchematicContractLimits,
    page_index: int,
    total_pages: int,
    sheet_name: str,
    ui: DesignReviewUI | None,
) -> object:
    if ui is None:
        return owner.schematic_graphics(req, limits=limits, options=_SCHEMATIC_SVG_OPTIONS)
    with ui.spinner(
        f"Rendering schematic [{page_index}/{total_pages}] {sheet_name}...",
        log_when_plain=False,
    ):
        return owner.schematic_graphics(req, limits=limits, options=_SCHEMATIC_SVG_OPTIONS)


def _record_unavailable_page(
    *,
    root: Path,
    definition: dto.CompilationDefinition,
    instance_path: tuple[str, ...],
    page: dto.CompilationPage,
    svg_rel: str,
    diag_rel: str,
    page_index: int,
    total_pages: int,
    error: Exception,
    report_pages: list[dict[str, object]],
    sheets_meta: list[dict[str, object]],
    ui: DesignReviewUI | None,
) -> None:
    sheet_name = Path(page.document_path).name
    reason = failure_reason(error)
    diag_bytes = encode_page_diagnostics(
        definition_ref=definition.id,
        instance_path=instance_path,
        realized_page_ref=page.id,
        document_path=page.document_path,
        status="unavailable",
        entries=[unavailable_diagnostic(reason)],
    )
    _write_file(root, diag_rel, diag_bytes)
    report_pages.append(
        {
            "definition_ref": definition.id,
            "instance_path": list(instance_path),
            "realized_page_ref": page.id,
            "document_path": page.document_path,
            "sheet": sheet_name,
            "status": "unavailable",
            "reason": reason,
            "diagnostics": diag_rel,
            "errors": 1,
            "warnings": 0,
            "infos": 0,
        }
    )
    sheets_meta.append(
        {
            "sheet": sheet_name,
            "page_ref": page.id,
            "status": "unavailable",
            "reason": reason,
            "diagnostics": diag_rel,
        }
    )
    if ui is not None:
        ui.step_err(f"[{page_index}/{total_pages}] {sheet_name}", f"unavailable: {reason}")
    else:
        log.warning("Schematic SVG unavailable: %s: %s", svg_rel, reason)


def _report_written_page(
    *,
    ui: DesignReviewUI | None,
    page_index: int,
    total_pages: int,
    sheet_name: str,
    name_width: int,
    svg_rel: str,
    elapsed_s: float,
    errors: int,
    warnings_count: int,
) -> None:
    if ui is None:
        log.info("Schematic SVG: %s", svg_rel)
        return
    badge_bits: list[str] = []
    if errors:
        badge_bits.append(f"{errors} err")
    if warnings_count:
        badge_bits.append(f"{warnings_count} warn")
    ui.step_ok(
        f"[{page_index}/{total_pages}] {sheet_name:<{name_width}}",
        target=svg_rel,
        elapsed_s=elapsed_s,
        badge=", ".join(badge_bits),
        badge_style="red" if errors else "yellow",
    )


def _publish_single_schematic_page(
    *,
    root: Path,
    owner: PreparedReview,
    definition: dto.CompilationDefinition,
    instance_path: tuple[str, ...],
    prefix: str,
    page: dto.CompilationPage,
    svg_name: str,
    page_index: int,
    total_pages: int,
    name_width: int,
    limits: SchematicContractLimits,
    notes_by_doc: dict[str, list[dict[str, object]]],
    note_enrichment: dict[str, dict[str, object]],
    report_pages: list[dict[str, object]],
    sheets_meta: list[dict[str, object]],
    ui: DesignReviewUI | None,
) -> None:
    stem = Path(svg_name).stem
    svg_rel = f"{prefix}schematics/{svg_name}"
    layout_rel = f"{prefix}schematics/{stem}.layout.json"
    diag_rel = f"{prefix}schematics/{stem}.diagnostics.json"
    sheet_name = Path(page.document_path).name
    if ui is None:
        log.info("Rendering schematic [%d/%d]: %s", page_index, total_pages, sheet_name)
    req = GraphicsRequest(
        definition_ref=definition.id,
        instance_path=instance_path,
        realized_page_ref=page.id,
        document_path=page.document_path,
        physical_document_key=page.physical_document_key,
        file=svg_rel,
        paint_ir="",
        bindings="",
        diagnostics=diag_rel,
    )
    t_page = time.perf_counter()
    try:
        pair = _render_schematic_page(owner, req, limits, page_index, total_pages, sheet_name, ui)
    except Exception as error:  # noqa: BLE001
        _record_unavailable_page(
            root=root,
            definition=definition,
            instance_path=instance_path,
            page=page,
            svg_rel=svg_rel,
            diag_rel=diag_rel,
            page_index=page_index,
            total_pages=total_pages,
            error=error,
            report_pages=report_pages,
            sheets_meta=sheets_meta,
            ui=ui,
        )
        return

    _write_file(root, svg_rel, getattr(pair, "svg"))
    layout_payload, page_note_extra = build_page_layout(
        definition=definition,
        page=page,
        svg_relpath=svg_rel,
        paint_ir_json=getattr(pair, "paint_ir_json"),
        bindings_json=getattr(pair, "bindings_json"),
        sheet_notes=notes_by_doc.get(page.document_path, ()),
    )
    note_enrichment.update(page_note_extra)
    _write_file(root, layout_rel, _json_bytes(layout_payload))

    entries = [page_diagnostic(item) for item in getattr(pair, "diagnostics")]
    errors, warnings_count, infos = severities(entries)
    diag_written: str | None = None
    if entries:
        _write_file(
            root,
            diag_rel,
            encode_page_diagnostics(
                definition_ref=definition.id,
                instance_path=instance_path,
                realized_page_ref=page.id,
                document_path=page.document_path,
                status="written",
                entries=entries,
            ),
        )
        diag_written = diag_rel

    _report_written_page(
        ui=ui,
        page_index=page_index,
        total_pages=total_pages,
        sheet_name=sheet_name,
        name_width=name_width,
        svg_rel=svg_rel,
        elapsed_s=time.perf_counter() - t_page,
        errors=errors,
        warnings_count=warnings_count,
    )
    report_row: dict[str, object] = {
        "definition_ref": definition.id,
        "instance_path": list(instance_path),
        "realized_page_ref": page.id,
        "document_path": page.document_path,
        "sheet": sheet_name,
        "file": svg_rel,
        "layout": layout_rel,
        "status": "written",
        "errors": errors,
        "warnings": warnings_count,
        "infos": infos,
    }
    sheet_row: dict[str, object] = {
        "sheet": sheet_name,
        "page_ref": page.id,
        "status": "written",
        "svg": svg_rel,
        "layout": layout_rel,
    }
    if diag_written is not None:
        report_row["diagnostics"] = diag_written
        sheet_row["diagnostics"] = diag_written
    report_pages.append(report_row)
    sheets_meta.append(sheet_row)


def _publish_optional_source_docs(
    *,
    root: Path,
    owner: PreparedReview,
    definition_id: str,
    prefix: str,
    seen_docs: list[str],
    limits: SchematicContractLimits,
    issues: list[str],
) -> list[dict[str, str]]:
    source_doc_files: list[dict[str, str]] = []
    used_src: set[str] = set()
    for doc_path in seen_docs:
        base = sanitize_filename_stem(Path(doc_path).stem, fallback="sheet")
        stem, suffix = base, 2
        while stem.casefold() in used_src:
            stem = f"{base}_{suffix}"
            suffix += 1
        used_src.add(stem.casefold())
        rel = f"{prefix}source_documents/{stem}.schdoc.json"
        try:
            _write_file(root, rel, owner.schematic_source_json(definition_id, doc_path, limits=limits))
            source_doc_files.append({"sheet": Path(doc_path).name, "file": rel})
        except Exception as error:  # noqa: BLE001
            issues.append(f"Source JSON unavailable for {Path(doc_path).name}: {error}")
    return source_doc_files


def _write_board_metadata_files(
    *,
    root: Path,
    pcb_dir_rel: str,
    pcbdoc: object,
    view: object,
    doc_path: str,
    board_filename: str,
    components: list[dict[str, object]],
    nets: dict[str, dict[str, object]],
    limits: SchematicContractLimits,
) -> tuple[str, str, str]:
    pnp_rel = f"{pcb_dir_rel}/pnp.csv"
    _write_file(root, pnp_rel, encode_pnp_csv(view))  # type: ignore[arg-type]
    summary_payload = build_board_summary(
        pcbdoc=pcbdoc,  # type: ignore[arg-type]
        view=view,  # type: ignore[arg-type]
        document_path=doc_path,
        schematic_components=components,
        schematic_nets=nets,
    )
    summary_rel = f"{pcb_dir_rel}/board_summary.json"
    _write_file(root, summary_rel, _json_bytes(summary_payload))
    routing_payload = build_pcb_routing_context_payload(
        pcbdoc,  # type: ignore[arg-type]
        source=board_filename,
        board=Path(doc_path).stem,
        limits=limits,
    )
    routing_rel = f"{pcb_dir_rel}/routing_context.json"
    _write_file(root, routing_rel, _json_bytes(routing_payload))
    return pnp_rel, summary_rel, routing_rel


def _write_board_metadata_with_ui(
    *,
    root: Path,
    pcb_dir_rel: str,
    pcbdoc: object,
    view: object,
    doc_path: str,
    board_filename: str,
    components: list[dict[str, object]],
    nets: dict[str, dict[str, object]],
    limits: SchematicContractLimits,
    ui: DesignReviewUI | None,
) -> tuple[str, str, str]:
    t_meta = time.perf_counter()
    if ui is None:
        return _write_board_metadata_files(
            root=root,
            pcb_dir_rel=pcb_dir_rel,
            pcbdoc=pcbdoc,
            view=view,
            doc_path=doc_path,
            board_filename=board_filename,
            components=components,
            nets=nets,
            limits=limits,
        )
    with ui.spinner("Writing PnP, board summary & routing context..."):
        result = _write_board_metadata_files(
            root=root,
            pcb_dir_rel=pcb_dir_rel,
            pcbdoc=pcbdoc,
            view=view,
            doc_path=doc_path,
            board_filename=board_filename,
            components=components,
            nets=nets,
            limits=limits,
        )
    ui.step_ok(
        "Board data",
        "pnp.csv, board_summary.json, routing_context.json",
        elapsed_s=time.perf_counter() - t_meta,
    )
    return result


def _report_pcb_graphics_warnings(
    warnings_list: Sequence[str], ui: DesignReviewUI | None
) -> None:
    for warn in warnings_list:
        if ui is not None:
            ui.step_warn("PCB graphics:", warn)
        else:
            log.warning("PCB graphics: %s", warn)


def _publish_single_board(
    *,
    root: Path,
    owner: PreparedReview,
    doc_path: str,
    board_idx: int,
    total_boards: int,
    pcb_dir_rel: str,
    pcb_ctx: object,
    effective_variant: str | None,
    use_file_backed: bool,
    components: list[dict[str, object]],
    nets: dict[str, dict[str, object]],
    options: DesignReviewOptions,
    limits: SchematicContractLimits,
    job: PcbSvgRenderJob,
    issues: list[str],
    ui: DesignReviewUI | None,
) -> dict[str, object]:
    board_filename = Path(doc_path).name
    if ui is not None:
        ui.section(f"PCB [{board_idx}/{total_boards}]", board_filename)
    else:
        log.info("Processing PCB [%d/%d]: %s", board_idx, total_boards, board_filename)
    prepared_board = owner._pcb_sources.sources.get(doc_path)
    pcbdoc = getattr(prepared_board, "document", None)
    read_path = getattr(prepared_board, "read_path", None)
    if pcbdoc is None:
        reason = getattr(prepared_board, "reason", None) or "PCB document could not be loaded."
        issues.append(f"PCB unavailable ({board_filename}): {reason}")
        if ui is not None:
            ui.step_warn(f"PCB unavailable ({board_filename}):", reason)
        return {
            "board": Path(doc_path).stem,
            "source_file": board_filename,
            "status": "unavailable",
            "reason": reason,
        }

    if use_file_backed and isinstance(read_path, Path) and read_path.is_file():
        from altium_monkey.altium_pcbdoc import AltiumPcbDoc

        pcbdoc = AltiumPcbDoc.from_file(read_path)

    fab, view = _build_board_fab_with_ui(
        pcbdoc, getattr(pcb_ctx, "project_parameters"), effective_variant, job, board_filename, ui
    )
    pnp_rel, summary_rel, routing_rel = _write_board_metadata_with_ui(
        root=root,
        pcb_dir_rel=pcb_dir_rel,
        pcbdoc=pcbdoc,
        view=view,
        doc_path=doc_path,
        board_filename=board_filename,
        components=components,
        nets=nets,
        limits=limits,
        ui=ui,
    )
    render_result = render_dr_pcb_graphics(
        pcbdoc=pcbdoc,
        fab=fab,
        view=view,
        board_key=Path(doc_path).stem,
        source_name=board_filename,
        project_entry=getattr(pcb_ctx, "entry_path"),
        pcb_dir_rel=pcb_dir_rel,
        bundle_root=root,
        options=options.pcb,
        job=job,
        ui=ui,
    )
    _report_pcb_graphics_warnings(render_result.warnings, ui)
    return {
        "board": Path(doc_path).stem,
        "source_file": board_filename,
        "status": "written",
        "pnp": pnp_rel,
        "board_summary": summary_rel,
        "routing_context": routing_rel,
        "svg_manifest": render_result.manifest_relpath,
        "layers": list(render_result.layers),
        "views": list(render_result.views),
    }


def _build_board_fab_with_ui(
    pcbdoc: object,
    project_parameters: dict[str, str],
    effective_variant: str | None,
    job: PcbSvgRenderJob,
    board_filename: str,
    ui: DesignReviewUI | None,
) -> tuple[object, object]:
    t_fab = time.perf_counter()
    if ui is None:
        log.info("Building FabView, PnP, board summary & routing context...")
        return build_fab_for_board(pcbdoc, project_parameters, effective_variant, job)  # type: ignore[arg-type]
    with ui.spinner(f"Building FabView for {board_filename}..."):
        fab, view = build_fab_for_board(pcbdoc, project_parameters, effective_variant, job)  # type: ignore[arg-type]
    ui.step_ok("FabView", f"{len(view.placements())} placement(s)", elapsed_s=time.perf_counter() - t_fab)
    return fab, view


def _publish_design_boards(
    *,
    root: Path,
    owner: PreparedReview,
    definition: dto.CompilationDefinition,
    prefix: str,
    effective_variant: str | None,
    components: list[dict[str, object]],
    nets: dict[str, dict[str, object]],
    options: DesignReviewOptions,
    limits: SchematicContractLimits,
    job: PcbSvgRenderJob,
    issues: list[str],
    ui: DesignReviewUI | None,
) -> list[dict[str, object]]:
    board_docs = sorted({row.document_path for row in definition.boards})
    selected_boards = [doc for doc in board_docs if _board_matches_selector(doc, options.pcb.pcbdoc)]
    if options.pcb.pcbdoc and not selected_boards and board_docs:
        issues.append(f"PCB selector {options.pcb.pcbdoc!r} matched no board in {definition.id}.")
    if not selected_boards:
        return []
    pcb_ctx = owner.pcb_design_context(definition.id)
    used_board_stems: set[str] = set()
    multi = len(selected_boards) > 1
    use_file_backed = needs_file_backed_pcbdoc(options.pcb)
    return [
        _publish_single_board(
            root=root,
            owner=owner,
            doc_path=doc_path,
            board_idx=board_idx,
            total_boards=len(selected_boards),
            pcb_dir_rel=f"{prefix}pcb/{_board_stem(doc_path, used_board_stems)}" if multi else f"{prefix}pcb",
            pcb_ctx=pcb_ctx,
            effective_variant=effective_variant,
            use_file_backed=use_file_backed,
            components=components,
            nets=nets,
            options=options,
            limits=limits,
            job=job,
            issues=issues,
            ui=ui,
        )
        for board_idx, doc_path in enumerate(selected_boards, start=1)
    ]


def _publish_bom_and_notes(
    *,
    root: Path,
    definition_id: str,
    source_entry: str,
    prefix: str,
    components: list[dict[str, object]],
    notes_by_sheet_name: dict[str, list[dict[str, object]]],
    note_enrichment: dict[str, dict[str, object]],
    ui: DesignReviewUI | None,
) -> tuple[dict[str, object], str, str]:
    t_bom = time.perf_counter()
    notes_payload = build_consolidated_notes_payload(
        source_input=Path(source_entry).name if source_entry else definition_id,
        notes_by_sheet=notes_by_sheet_name,
        note_enrichment=note_enrichment,
    )
    notes_rel = f"{prefix}notes.json"
    _write_file(root, notes_rel, _json_bytes(notes_payload))
    bom_rel = f"{prefix}bom.csv"
    _write_file(root, bom_rel, encode_bom_csv(components))
    if ui is not None:
        fitted = sum(1 for row in components if bool(row.get("fitted", True)))
        note_counts = notes_payload.get("counts", {})
        n_notes = note_counts.get("notes", 0) if isinstance(note_counts, dict) else 0
        n_free = note_counts.get("free_text", 0) if isinstance(note_counts, dict) else 0
        ui.step_ok(
            "BOM & notes",
            f"{fitted} fitted, {len(components) - fitted} DNP | {n_notes} note(s), {n_free} free text",
            elapsed_s=time.perf_counter() - t_bom,
        )
    else:
        log.info("Writing BOM and consolidated notes...")
    return notes_payload, bom_rel, notes_rel


def _publish_design_section(
    *,
    root: Path,
    owner: PreparedReview,
    definition: dto.CompilationDefinition,
    instance_path: tuple[str, ...],
    prefix: str,
    options: DesignReviewOptions,
    limits: SchematicContractLimits,
    job: PcbSvgRenderJob,
    report_pages: list[dict[str, object]],
    issues: list[str],
    mated_net_ids: set[str] | frozenset[str] | None = None,
    ui: DesignReviewUI | None = None,
    design_label: str | None = None,
) -> _PublishedDesign:
    """Generate all review artifacts for one Design definition."""
    source_entry = (
        definition.source.entry_path
        if isinstance(definition.source, dto.CompilationDesignSource)
        else ""
    )
    effective_variant, components = extract_design_components(definition, variant=options.variant)
    nets = extract_design_nets(definition, components)
    pages = (
        list(definition.schematic.pages)
        if isinstance(definition.schematic, dto.CompilationSchematic)
        else []
    )
    notes_by_doc, notes_by_sheet_name, seen_docs = _collect_design_notes(
        owner, definition, pages, limits, ui
    )
    filenames = page_svg_filenames(pages)
    sheets_meta: list[dict[str, object]] = []
    note_enrichment: dict[str, dict[str, object]] = {}
    if ui is not None and pages:
        ui.section(f"Schematics — {design_label}" if design_label else "Schematics", f"({len(pages)} page(s))")
    name_width = min(max(max((len(Path(p.document_path).name) for p in pages), default=12), 12), 34)
    for page_index, (page, svg_name) in enumerate(zip(pages, filenames, strict=True), start=1):
        _publish_single_schematic_page(
            root=root,
            owner=owner,
            definition=definition,
            instance_path=instance_path,
            prefix=prefix,
            page=page,
            svg_name=svg_name,
            page_index=page_index,
            total_pages=len(pages),
            name_width=name_width,
            limits=limits,
            notes_by_doc=notes_by_doc,
            note_enrichment=note_enrichment,
            report_pages=report_pages,
            sheets_meta=sheets_meta,
            ui=ui,
        )

    source_doc_files = (
        _publish_optional_source_docs(
            root=root,
            owner=owner,
            definition_id=definition.id,
            prefix=prefix,
            seen_docs=seen_docs,
            limits=limits,
            issues=issues,
        )
        if options.include_source_docs
        else []
    )
    notes_payload, bom_rel, notes_rel = _publish_bom_and_notes(
        root=root,
        definition_id=definition.id,
        source_entry=source_entry,
        prefix=prefix,
        components=components,
        notes_by_sheet_name=notes_by_sheet_name,
        note_enrichment=note_enrichment,
        ui=ui,
    )
    boards_meta = _publish_design_boards(
        root=root,
        owner=owner,
        definition=definition,
        prefix=prefix,
        effective_variant=effective_variant,
        components=components,
        nets=nets,
        options=options,
        limits=limits,
        job=job,
        issues=issues,
        ui=ui,
    )
    erc_hints = extract_design_erc_hints(definition, components, mated_net_ids=mated_net_ids)
    power_rails = extract_power_rails(definition, components)
    directives = extract_sheet_directives(seen_docs, nets)
    design_summary = build_design_summary_section(
        definition=definition,
        effective_variant=effective_variant,
        components=components,
        nets=nets,
        sheets=sheets_meta,
        notes_payload=notes_payload,
        bom_relpath=bom_rel,
        notes_relpath=notes_rel,
        boards=boards_meta,
        erc_hints=erc_hints,
        power_rails=power_rails,
        directives=directives,
    )
    if source_doc_files:
        design_summary["source_documents"] = source_doc_files
    return _PublishedDesign(
        summary=design_summary,
        components=components,
        power_rails=power_rails,
        source_entry=source_entry,
    )


def _readme_single_board_steps() -> list[str]:
    return [
        "1. **`review_summary.json`** — Start here first. Compact LLM-friendly index of sheets, "
        "components (designator, value, MPN, manufacturer, footprint, fitted/DNP), human-readable "
        "nets (`Ref.Pin(PinName)`), power rails (with decoupling cap counts), ERC hints "
        "(single-pin nets, unconnected pins, multi-output/undriven-input checks), design directives "
        "(differential pairs, parameter sets, blankets, NoERC), consolidated notes, and PCB pointers.",
        "2. **`bom.csv`** (and **`pcb/pnp.csv`**) — Quick-scan variant-resolved BOM and component "
        "placement table (board-origin mm, side, rotation, mount type, height).",
        "3. **`notes.json`** — All non-empty schematic notes and free text grouped by `.SchDoc`, "
        "including SVG bounding boxes and nearest components.",
        "4. **`schematics/<Sheet>.svg` + `<Sheet>.layout.json`** — Compiled schematic SVGs named "
        "to match the Altium `.SchDoc` files (repeated channels append `__<Channel>`). "
        "Each `.layout.json` maps component designators, notes, and nets to exact SVG `viewBox` "
        "bounding boxes (`[x, y, w, h]`, Y-down) so you can crop or highlight any sub-circuit "
        "directly from the SVG.",
        "5. **`pcb/board_summary.json` & `pcb/routing_context.json`** — Physical layer stackup "
        "(thickness, copper weight, dielectric Dk), board dimensions/origin, drill/via table, "
        "plane/polygon net map, schematic-to-PCB reconciliation, and authored design rules/classes.",
        "6. **`pcb/layers/*.svg`** — Fast black-and-white plots of every populated copper layer "
        "(with board outline, cutouts, drills, and slots). SVGs carry `pcb-enrichment-a0` "
        "metadata and `data-net` / `data-component` attributes for programmatic markup and cropping. "
        "(For 3D HLR assembly illustrations or diode overlays, run `acr pcb-svg` or `acr toon`.)",
        "7. **`compilation.json`** — Authoritative machine-checked connectivity graph "
        "(`altium_monkey.compilation.c0`) for exact cross-sheet / multi-board identity and "
        "full parameter provenance.",
        "",
    ]


def _readme_multiboard_steps() -> list[str]:
    return [
        "1. **`review_summary.json`** — Start here first. Compact system-level index of board "
        "designs (with per-board summary pointers), module instances, connector pin-mating tables "
        "(`system_connections`), inter-board nets (`system_nets`), cross-board power rails "
        "(`system_power_rails`), system ERC hints (`system_erc_hints`), and system issues "
        "(`system_issues`).",
        "2. **`system_bom.csv`** — Rolled-up multi-board BOM with per-board quantities multiplied "
        "by `instance_count` (per-board flat BOMs live at `designs/<board>/bom.csv` and PnP at "
        "`designs/<board>/pcb/pnp.csv`).",
        "3. **`designs/<board>/review_summary.json`** — Full per-board LLM-friendly index "
        "(components, board-local nets, power rails, ERC hints, design directives, notes, and PCB "
        "pointers).",
        "4. **`designs/<board>/notes.json`** — All non-empty schematic notes and free text per "
        "board, grouped by `.SchDoc`, with SVG bounding boxes and nearest components.",
        "5. **`designs/<board>/schematics/<Sheet>.svg` + `<Sheet>.layout.json`** — Compiled "
        "schematic SVGs named after the Altium `.SchDoc` files, paired with SVG `viewBox` "
        "bounding boxes (`[x, y, w, h]`, Y-down).",
        "6. **`designs/<board>/pcb/board_summary.json`, `routing_context.json` & `layers/*.svg`** "
        "— Per-board physical stackup, board geometry, drills/vias, plane/polygon net map, "
        "schematic-to-PCB reconciliation, authored rules/classes, and monochrome copper-layer SVGs. "
        "(For 3D HLR assembly illustrations or diode overlays, run `acr pcb-svg` or `acr toon`.)",
        "7. **`compilation.json`** — Authoritative machine-checked connectivity graph "
        "(`altium_monkey.compilation.c0`) for exact cross-sheet / multi-board identity and "
        "full parameter provenance.",
        "",
    ]


def _readme_quick_counts(is_multiboard: bool, counts: dict[str, object]) -> list[str]:
    if not is_multiboard:
        return [
            "## Quick Counts",
            "",
            f"- Schematic sheets: {counts.get('sheets', 0)}",
            f"- Components: {counts.get('components', 0)} "
            f"({counts.get('fitted_components', 0)} fitted, {counts.get('dnp_components', 0)} DNP)",
            f"- Nets: {counts.get('nets', 0)}",
            f"- Boards: {counts.get('boards', 0)}",
            f"- Notes / free text: {counts.get('notes', 0)} / {counts.get('free_text', 0)}",
            "",
        ]
    return [
        "## Quick Counts",
        "",
        f"- Board designs / module instances / PCBs: {counts.get('designs', 0)} / "
        f"{counts.get('system_instances', 0)} / {counts.get('boards', 0)}",
        f"- Schematic sheets: {counts.get('sheets', 0)}",
        f"- Components (unique designs): {counts.get('unique_design_components', 0)} "
        f"({counts.get('unique_fitted_components', 0)} fitted, "
        f"{counts.get('unique_dnp_components', 0)} DNP)",
        f"- Components (total across instances): {counts.get('total_instance_components', 0)} "
        f"({counts.get('total_fitted_components', 0)} fitted, "
        f"{counts.get('total_dnp_components', 0)} DNP)",
        f"- System connections: {counts.get('system_connections', 0)} "
        f"({counts.get('linked_connection_pins', 0)} linked pins, "
        f"{counts.get('unresolved_connection_pins', 0)} unresolved)",
        f"- Inter-board nets: {counts.get('system_nets', 0)} "
        f"({counts.get('local_net_count', 0)} board-local nets in per-board summaries)",
        f"- Notes / free text: {counts.get('notes', 0)} / {counts.get('free_text', 0)}",
        f"- System issues: {counts.get('system_issues', 0)}",
        "",
    ]


def _render_readme(
    *,
    input_path: str,
    root_kind: str,
    is_multiboard: bool,
    summary: dict[str, object],
    manifest: dict[str, object],
) -> bytes:
    """Render a concise, agent-first README.md for the review bundle."""
    lines: list[str] = [
        "# Altium Design Review Bundle",
        "",
        f"Input: `{Path(input_path).name}` (`{root_kind}`)",
        "",
        "## Start Here (Recommended Agent Workflow)",
        "",
        *(_readme_multiboard_steps() if is_multiboard else _readme_single_board_steps()),
    ]

    if is_multiboard:
        lines.extend(
            [
                "## Multi-Board Layout",
                "",
                "This is a multi-board (`.PrjMbd`) review bundle. System-level connector "
                "pin-mating tables (`system_connections`), inter-board nets (`system_nets`), "
                "cross-board power rails (`system_power_rails`), system ERC hints "
                "(`system_erc_hints`), and system issues (`system_issues`) live in root "
                "`review_summary.json`, with a rolled-up `system_bom.csv` at the bundle root. "
                "Each child board's detailed `review_summary.json`, schematic, BOM, notes, and "
                "PCB artifacts live under `designs/<design_name>/`.",
                "",
            ]
        )

    lines.extend(
        [
            "## Need Deeper Inspection? Other `acr` Tools",
            "",
            "This bundle omits multi-megabyte low-level dumps by default to stay fast and focused. "
            "If your review needs additional raw data or custom renders, you can invoke `acr` directly:",
            "",
            "- `acr json-dump <file.SchDoc|file.PcbDoc>` — raw parsed Altium document JSON "
            "(or re-run `acr dr --include-source-docs`)",
            "- `acr sch-ir <project.PrjPcb|sheet.SchDoc>` — exact schematic Paint IR display list (dev/debug)",
            "- `acr pcb-svg <project.PrjPcb|board.PcbDoc>` — custom PCB layer/view composites & styles",
            "- `acr bom` / `acr pnp` — grouped, JLC, or XLSX BOM/PnP exports",
            "- `acr fab` / `acr gerbz` / `acr ipc2581` — fabrication Gerber, drill, and IPC-2581 outputs",
            "- `acr inspect <file>` / `acr notes <project>` — quick CLI inspection helpers",
            "- Run `acr --help` for the full command list.",
            "",
            "## Bundle Notes",
            "",
            "- Authored PCB rules in `routing_context.json` reflect design intent; Cruncher does "
            "not run batch DRC during export.",
            "- Only files referenced by `design_review_manifest.json` are active outputs of this run.",
            "",
        ]
    )

    counts = summary.get("counts")
    if isinstance(counts, dict):
        lines.extend(_readme_quick_counts(is_multiboard, counts))

    issues = manifest.get("issues")
    if isinstance(issues, list) and issues:
        lines.extend(["## Notices", ""])
        for item in issues:
            lines.append(f"- {item}")
        lines.append("")

    return "\n".join(lines).encode("utf-8")


def _manifest_design_entry(
    *,
    definition_id: str,
    prefix: str,
    design_summary: dict[str, object],
    name: str | None = None,
    summary_relpath: str | None = None,
) -> dict[str, object]:
    raw_files = design_summary.get("files")
    files: dict[str, object] = dict(raw_files) if isinstance(raw_files, dict) else {}
    if summary_relpath is not None:
        files["review_summary"] = summary_relpath
    raw_sheets = design_summary.get("sheets")
    sheets: list[object] = list(raw_sheets) if isinstance(raw_sheets, list) else []
    diag_files = [
        str(row["diagnostics"])
        for row in sheets
        if isinstance(row, dict) and isinstance(row.get("diagnostics"), str)
    ]
    entry: dict[str, object] = {}
    if name is not None:
        entry["name"] = name
    entry.update(
        {
            "definition_id": definition_id,
            "prefix": prefix,
            "files": files,
            "sheets": sheets,
            "boards": design_summary.get("boards", []),
        }
    )
    if diag_files:
        entry["diagnostics"] = diag_files
    if "source_documents" in design_summary:
        entry["source_documents"] = design_summary["source_documents"]
    return entry


def _first_design_instance_paths(
    root_def: dto.CompilationDefinition,
    definitions: list[dto.CompilationDefinition],
) -> dict[str, tuple[str, ...]]:
    first_path_by_def: dict[str, tuple[str, ...]] = {}
    stack: list[tuple[dto.CompilationDefinition, tuple[str, ...]]] = [(root_def, ())]
    defs_by_id = {d.id: d for d in definitions}
    while stack:
        cur, path = stack.pop(0)
        for inst in cur.instances:
            if isinstance(inst.definition_ref, str) and inst.definition_ref in defs_by_id:
                child = defs_by_id[inst.definition_ref]
                child_path = (*path, inst.id)
                if child.kind == "design" and child.id not in first_path_by_def:
                    first_path_by_def[child.id] = child_path
                elif child.kind == "system":
                    stack.append((child, child_path))
    return first_path_by_def


def _compact_child_design_rollup(
    *,
    slug: str,
    prefix: str,
    summary_relpath: str,
    published: _PublishedDesign,
    instances: list[str],
) -> dict[str, object]:
    d_sum = published.summary
    raw_files = d_sum.get("files")
    files: dict[str, object] = dict(raw_files) if isinstance(raw_files, dict) else {}
    files["review_summary"] = summary_relpath
    erc_hints = d_sum.get("erc_hints")
    erc_counts = (
        dict(erc_hints.get("counts", {}))
        if isinstance(erc_hints, dict) and isinstance(erc_hints.get("counts"), dict)
        else {}
    )
    rollup: dict[str, object] = {
        "definition_id": d_sum["definition_id"],
        "source_project": Path(published.source_entry).name if published.source_entry else slug,
        "summary_path": summary_relpath,
        "prefix": prefix,
        "variant": d_sum.get("variant"),
        "available_variants": d_sum.get("available_variants", []),
        "instance_count": len(instances),
        "instances": instances,
        "counts": d_sum.get("counts", {}),
        "erc_hint_counts": erc_counts,
        "files": files,
        "sheets": d_sum.get("sheets", []),
        "boards": d_sum.get("boards", []),
    }
    if "source_documents" in d_sum:
        rollup["source_documents"] = d_sum["source_documents"]
    return rollup


def _rollup_count(rollup: dict[str, object], key: str) -> int:
    counts = rollup.get("counts")
    if isinstance(counts, dict):
        val = counts.get(key, 0)
        if isinstance(val, int):
            return val
    return 0


def _rollup_inst_count(rollup: dict[str, object]) -> int:
    val = rollup.get("instance_count", 0)
    return val if isinstance(val, int) else 0


def _system_root_counts(
    *,
    design_rollups: dict[str, dict[str, object]],
    sys_data: _SystemReviewData,
) -> dict[str, int]:
    rollups = list(design_rollups.values())
    unique_comp = sum(_rollup_count(d, "components") for d in rollups)
    unique_fit = sum(_rollup_count(d, "fitted_components") for d in rollups)
    unique_dnp = sum(_rollup_count(d, "dnp_components") for d in rollups)
    total_comp = sum(
        _rollup_count(d, "components") * _rollup_inst_count(d) for d in rollups
    )
    total_fit = sum(
        _rollup_count(d, "fitted_components") * _rollup_inst_count(d) for d in rollups
    )
    total_dnp = sum(
        _rollup_count(d, "dnp_components") * _rollup_inst_count(d) for d in rollups
    )
    issue_counts = sys_data.system_issues.get("counts", {})
    total_sys_issues = (
        int(issue_counts.get("total", 0)) if isinstance(issue_counts, dict) else 0
    )
    return {
        "designs": len(design_rollups),
        "system_instances": len(sys_data.instances),
        "system_connections": len(sys_data.connections),
        "linked_connection_pins": sum(
            int(c.get("linked_pins", 0)) for c in sys_data.connections  # type: ignore[arg-type]
        ),
        "unresolved_connection_pins": sum(
            int(c.get("unresolved_pins", 0)) for c in sys_data.connections  # type: ignore[arg-type]
        ),
        "system_nets": len(sys_data.system_nets),
        "local_net_count": sys_data.local_net_count,
        "sheets": sum(_rollup_count(d, "sheets") for d in rollups),
        "boards": sum(_rollup_count(d, "boards") for d in rollups),
        "components": unique_comp,
        "unique_design_components": unique_comp,
        "unique_fitted_components": unique_fit,
        "unique_dnp_components": unique_dnp,
        "total_instance_components": total_comp,
        "total_fitted_components": total_fit,
        "total_dnp_components": total_dnp,
        "notes": sum(_rollup_count(d, "notes") for d in rollups),
        "free_text": sum(_rollup_count(d, "free_text") for d in rollups),
        "system_issues": total_sys_issues,
        "system_power_rails": len(sys_data.system_power_rails),
    }


def _publish_multiboard_system(
    *,
    root: Path,
    owner: PreparedReview,
    data: dto.CompilationC0,
    root_def: dto.CompilationDefinition,
    entry_path: str,
    options: DesignReviewOptions,
    limits: SchematicContractLimits,
    job: PcbSvgRenderJob,
    report_pages: list[dict[str, object]],
    issues: list[str],
    ui: DesignReviewUI | None = None,
) -> tuple[dict[str, object], list[dict[str, object]], dict[str, str], bool]:
    design_defs = [row for row in data.definitions if row.kind == "design"]
    first_path_by_def = _first_design_instance_paths(root_def, data.definitions)
    mated_nets_by_def = collect_mated_design_nets(root_def)

    used_design_stems: set[str] = set()
    design_slug_by_id: dict[str, str] = {}
    published_by_slug: dict[str, _PublishedDesign] = {}
    components_by_def: dict[str, list[dict[str, object]]] = {}
    components_by_slug: dict[str, list[dict[str, object]]] = {}
    power_rails_by_def: dict[str, list[dict[str, object]]] = {}
    manifest_designs: list[dict[str, object]] = []

    for ddef in design_defs:
        slug = _design_stem(ddef, used_design_stems)
        design_slug_by_id[ddef.id] = slug
        prefix = _design_prefix(True, slug)
        inst_path = first_path_by_def.get(ddef.id, ())
        published = _publish_design_section(
            root=root,
            owner=owner,
            definition=ddef,
            instance_path=inst_path,
            prefix=prefix,
            options=options,
            limits=limits,
            job=job,
            report_pages=report_pages,
            issues=issues,
            mated_net_ids=mated_nets_by_def.get(ddef.id),
            ui=ui,
            design_label=slug,
        )
        summary_rel = f"{prefix}review_summary.json"
        child_summary_payload: dict[str, object] = {
            "schema": REVIEW_SUMMARY_SCHEMA,
            "input": Path(published.source_entry).name if published.source_entry else slug,
            "root_kind": "design",
            **published.summary,
        }
        _write_file(root, summary_rel, _json_bytes(child_summary_payload))

        published_by_slug[slug] = published
        components_by_def[ddef.id] = published.components
        components_by_slug[slug] = published.components
        power_rails_by_def[ddef.id] = published.power_rails
        manifest_designs.append(
            _manifest_design_entry(
                name=slug,
                definition_id=ddef.id,
                prefix=prefix,
                design_summary=published.summary,
                summary_relpath=summary_rel,
            )
        )

    sys_data = build_system_review_data(
        system_def=root_def,
        definitions=data.definitions,
        design_slug_by_id=design_slug_by_id,
        design_components_by_def=components_by_def,
        design_power_rails_by_def=power_rails_by_def,
        prjmbd=owner.prjmbd,
        mbsdoc=owner.mbsdoc,
    )
    _write_file(
        root,
        "system_bom.csv",
        encode_system_bom_csv(components_by_slug, sys_data.instances_by_design),
    )
    for msg in sys_data.manifest_issues:
        if msg not in issues:
            issues.append(msg)

    design_rollups: dict[str, dict[str, object]] = {}
    for slug, published in published_by_slug.items():
        prefix = _design_prefix(True, slug)
        design_rollups[slug] = _compact_child_design_rollup(
            slug=slug,
            prefix=prefix,
            summary_relpath=f"{prefix}review_summary.json",
            published=published,
            instances=list(sys_data.instances_by_design.get(slug, ())),
        )

    extra_root_files = {"system_bom": "system_bom.csv"}
    review_summary: dict[str, object] = {
        "schema": REVIEW_SUMMARY_SCHEMA,
        "input": Path(entry_path).name,
        "root_kind": "system",
        "files": {
            "system_bom": "system_bom.csv",
            "compilation": "compilation.json",
            "report": "design_review_report.json",
        },
        "counts": _system_root_counts(
            design_rollups=design_rollups, sys_data=sys_data
        ),
        "system_instances": sys_data.instances,
        "system_connections": sys_data.connections,
        "system_nets": sys_data.system_nets,
        "system_power_rails": sys_data.system_power_rails,
        "system_erc_hints": sys_data.system_erc_hints,
        "system_issues": sys_data.system_issues,
        "designs": design_rollups,
    }
    if sys_data.harness_projects:
        review_summary["harness_projects"] = sys_data.harness_projects
    return review_summary, manifest_designs, extra_root_files, sys_data.is_partial


def _has_unavailable_board(manifest_designs: list[dict[str, object]]) -> bool:
    for design in manifest_designs:
        boards = design.get("boards")
        if not isinstance(boards, list):
            continue
        if any(isinstance(b, dict) and b.get("status") != "written" for b in boards):
            return True
    return False


def _bundle_status(
    *,
    is_partial_system: bool,
    report_pages: list[dict[str, object]],
    manifest_designs: list[dict[str, object]],
) -> str:
    has_unavail_page = any(p.get("status") != "written" for p in report_pages)
    if is_partial_system or has_unavail_page or _has_unavailable_board(manifest_designs):
        return "partial"
    return "complete"


def _log_prepared_counts(data: dto.CompilationC0, started: float) -> None:
    total_pages = sum(
        len(d.schematic.pages)
        for d in data.definitions
        if isinstance(d.schematic, dto.CompilationSchematic)
    )
    total_boards = sum(len(d.boards) for d in data.definitions if d.kind == "design")
    log.info(
        "Prepared %d schematic page(s) and %d board(s) in %.1fs",
        total_pages,
        total_boards,
        time.perf_counter() - started,
    )


def _int_field(row: dict[str, object], key: str) -> int:
    val = row.get(key, 0)
    return val if isinstance(val, int) else 0


def _build_report_payload(
    entry_path: str, report_pages: list[dict[str, object]]
) -> tuple[dict[str, object], int]:
    written_pages = sum(1 for p in report_pages if p.get("status") == "written")
    payload: dict[str, object] = {
        "schema": DESIGN_REVIEW_REPORT_SCHEMA,
        "input": entry_path,
        "pages": report_pages,
        "totals": {
            "pages": len(report_pages),
            "written": written_pages,
            "unavailable": len(report_pages) - written_pages,
            "errors": sum(_int_field(p, "errors") for p in report_pages),
            "warnings": sum(_int_field(p, "warnings") for p in report_pages),
            "infos": sum(_int_field(p, "infos") for p in report_pages),
        },
    }
    return payload, written_pages


def _summarize_manifest_boards(
    manifest_designs: list[dict[str, object]],
) -> tuple[int, int, int]:
    total_boards = 0
    written_boards = 0
    total_pcb_plots = 0
    for design_entry in manifest_designs:
        boards = design_entry.get("boards")
        if not isinstance(boards, list):
            continue
        for board in boards:
            if not isinstance(board, dict):
                continue
            total_boards += 1
            if board.get("status") == "written":
                written_boards += 1
            layers = board.get("layers")
            views = board.get("views")
            total_pcb_plots += (len(layers) if isinstance(layers, list) else 0) + (
                len(views) if isinstance(views, list) else 0
            )
    return total_boards, written_boards, total_pcb_plots


def _publish_root_designs(
    *,
    root: Path,
    owner: PreparedReview,
    data: dto.CompilationC0,
    root_def: dto.CompilationDefinition,
    entry_path: str,
    opts: DesignReviewOptions,
    active_limits: SchematicContractLimits,
    job: PcbSvgRenderJob,
    report_pages: list[dict[str, object]],
    issues: list[str],
    ui: DesignReviewUI,
) -> tuple[dict[str, object], list[dict[str, object]], dict[str, str], bool]:
    if root_def.kind == "system":
        return _publish_multiboard_system(
            root=root,
            owner=owner,
            data=data,
            root_def=root_def,
            entry_path=entry_path,
            options=opts,
            limits=active_limits,
            job=job,
            report_pages=report_pages,
            issues=issues,
            ui=ui,
        )
    published = _publish_design_section(
        root=root,
        owner=owner,
        definition=root_def,
        instance_path=(),
        prefix="",
        options=opts,
        limits=active_limits,
        job=job,
        report_pages=report_pages,
        issues=issues,
        ui=ui,
    )
    review_summary: dict[str, object] = {
        "schema": REVIEW_SUMMARY_SCHEMA,
        "input": Path(entry_path).name,
        "root_kind": "design",
        **published.summary,
    }
    manifest_designs = [
        _manifest_design_entry(
            definition_id=root_def.id, prefix="", design_summary=published.summary
        )
    ]
    return review_summary, manifest_designs, {}, False


def write_design_review_bundle_d0(
    input_file: Path,
    output_dir: Path,
    *,
    limits: SchematicContractLimits | None = None,
    options: DesignReviewOptions | None = None,
) -> dict[str, object]:
    """Write the clean, agent-first Design/System review bundle."""
    active_limits = resolve_limits(limits)
    opts = options or DesignReviewOptions()
    root = prepare_output_root(output_dir)

    manifest_path = "design_review_manifest.json"
    incomplete_issues: list[str] = []
    incomplete: dict[str, object] = {
        "schema": DESIGN_REVIEW_MANIFEST_D0_SCHEMA,
        "status": "incomplete",
        "input": str(input_file),
        "issues": incomplete_issues,
    }
    t_start = time.perf_counter()
    ui = DesignReviewUI(no_color=opts.no_color)
    ui.header(input_file, root, auto_detected=opts.auto_detected_label)
    ui.section("Preparation")
    owner = prepare_review(input_file, limits=active_limits, ui=ui)
    data = owner.compilation_dto()
    entry_path = compilation_entry(data)
    incomplete["input"] = entry_path
    if root.resolve() == input_file.resolve():
        raise ValueError(f"Review output aliases input file: {input_file}")
    _write_file(root, manifest_path, _json_bytes(incomplete))

    issues: list[str] = []
    report_pages: list[dict[str, object]] = []
    job = PcbSvgRenderJob(model_cache=PcbSvgModelCache(), workers=DEFAULT_WORKERS)
    try:
        replace_bundle_file(
            root, "compilation.json", owner.compilation.to_json(limits=active_limits) + b"\n"
        )
        root_def = next(row for row in data.definitions if row.id == data.root_definition_ref)
        review_summary, manifest_designs, extra_root_files, is_partial_system = (
            _publish_root_designs(
                root=root,
                owner=owner,
                data=data,
                root_def=root_def,
                entry_path=entry_path,
                opts=opts,
                active_limits=active_limits,
                job=job,
                report_pages=report_pages,
                issues=issues,
                ui=ui,
            )
        )
        _write_file(root, "review_summary.json", _json_bytes(review_summary))
        report_payload, written_pages = _build_report_payload(entry_path, report_pages)
        replace_bundle_file(root, "design_review_report.json", _json_bytes(report_payload))
        status_str = _bundle_status(
            is_partial_system=is_partial_system,
            report_pages=report_pages,
            manifest_designs=manifest_designs,
        )
        complete: dict[str, object] = {
            "schema": DESIGN_REVIEW_MANIFEST_D0_SCHEMA,
            "status": status_str,
            "input": entry_path,
            "root_kind": root_def.kind,
            "files": {
                "readme": "README.md",
                "review_summary": "review_summary.json",
                "compilation": "compilation.json",
                "report": "design_review_report.json",
                **extra_root_files,
            },
            "designs": manifest_designs,
            "issues": issues,
        }
        _write_file(
            root,
            "README.md",
            _render_readme(
                input_path=entry_path,
                root_kind=root_def.kind,
                is_multiboard=(root_def.kind == "system"),
                summary=review_summary,
                manifest=complete,
            ),
        )
        _write_file(root, manifest_path, _json_bytes(complete))
    except Exception as error:
        incomplete_issues.append(str(error) or type(error).__name__)
        try:
            _write_file(root, manifest_path, _json_bytes(incomplete))
        except Exception:
            log.debug("Could not publish review failure detail", exc_info=True)
        raise
    finally:
        job.finish()

    total_boards, written_boards, total_pcb_plots = _summarize_manifest_boards(manifest_designs)
    totals = report_payload.get("totals", {})
    ui.summary(
        root_kind=root_def.kind,
        status=status_str,
        elapsed_s=time.perf_counter() - t_start,
        output_root=root,
        manifest_path=manifest_path,
        written_pages=written_pages,
        total_pages=len(report_pages),
        total_errors=_int_field(totals, "errors") if isinstance(totals, dict) else 0,
        total_warnings=_int_field(totals, "warnings") if isinstance(totals, dict) else 0,
        written_boards=written_boards,
        total_boards=total_boards,
        total_pcb_plots=total_pcb_plots,
        issues=issues,
    )
    return complete
