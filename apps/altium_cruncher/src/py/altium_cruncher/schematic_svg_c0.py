"""Schematic SVG bundles over one C0 compilation.

Per compiled page: an SVG and its drawing-diagnostics file; then the
compilation, a report and the C0 manifest. A page that cannot be drawn is an
unavailable row whose diagnostics file records why, and the run continues.
Only input preparation and file I/O stop it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import time
from typing import Literal

from colorama import Fore, Style

from altium_monkey import AltiumCompilation
from altium_monkey.altium_schematic_graphics import SchematicGraphicsOptions
from altium_monkey.sch_compiled_design.generated import models as dto

from ._cruncher_console import CruncherUI
from ._schematic_page_diagnostics import (
    encode_page_diagnostics,
    failure_reason,
    json_bytes,
    page_diagnostic,
    severities,
    unavailable_diagnostic,
)
from .contracts.generated.schematic_page_diagnostics import SchematicPageDiagnostic
from ._schematic_output_names import page_svg_filenames

MANIFEST = "schematic_svg_manifest.json"
COMPILATION = "compilation.json"
REPORT = "schematic_svg_report.json"
MANIFEST_SCHEMA = "altium_cruncher.schematic_svg_manifest.c0"
REPORT_SCHEMA = "altium_cruncher.schematic_svg_report.a0"

# Component groups are wrapped, as the sch-svg pages have always been.
_OPTIONS = SchematicGraphicsOptions(wrap_components=True)


@dataclass(frozen=True, slots=True)
class _PagePlan:
    definition_ref: str
    realized_page_ref: str
    document_path: str
    file: str
    diagnostics: str


@dataclass(frozen=True, slots=True)
class _PageOutcome:
    plan: _PagePlan
    status: Literal["written", "unavailable"]
    reason: str | None
    severities: tuple[int, int, int]


def write_schematic_svg_c0_bundle(
    input_file: Path,
    output_dir: Path,
    *,
    ui: CruncherUI | None = None,
    auto_detected: str | None = None,
) -> int:
    """Write one sch-svg bundle; 0 when written, 1 for input or I/O errors."""
    console = ui if ui is not None else CruncherUI()
    started = time.perf_counter()
    console.header(
        "Schematic SVG",
        input_file.name,
        rows=(("Input", str(input_file)), ("Output", str(output_dir))),
        auto_detected=auto_detected,
    )
    manifest: dict[str, object] = {
        "schema": MANIFEST_SCHEMA,
        "status": "incomplete",
        "input": str(input_file),
        "artifacts": [],
        "issues": [],
    }
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        _replace(output_dir, MANIFEST, json_bytes(manifest))
        t_compile = time.perf_counter()
        with console.spinner(f"Compiling {input_file.name}..."):
            compilation = AltiumCompilation.from_file(input_file)
        compile_s = time.perf_counter() - t_compile
    except Exception as error:  # noqa: BLE001 - input or I/O stops the run
        console.step_err("sch-svg failed:", failure_reason(error))
        return 1
    try:
        _write_pages(
            compilation,
            output_dir,
            manifest,
            console=console,
            compile_s=compile_s,
            started=started,
        )
    except OSError as error:
        console.step_err("sch-svg failed:", failure_reason(error))
        return 1
    return 0


def _print_pages_summary(
    root: Path,
    outcomes: list[_PageOutcome],
    *,
    console: CruncherUI,
    started: float,
) -> None:
    written = sum(outcome.status == "written" for outcome in outcomes)
    total_errors = sum(outcome.severities[0] for outcome in outcomes)
    total_warnings = sum(outcome.severities[1] for outcome in outcomes)
    all_ok = written == len(outcomes)
    console.summary_banner(
        "Schematic SVG",
        "complete" if all_ok else "partial",
        elapsed_s=time.perf_counter() - started,
        ok=all_ok,
        kv_rows=(
            ("Bundle", str(root)),
            ("Compilation", str(root / COMPILATION)),
            ("Schematic SVG report:", str(root / REPORT)),
            ("Schematic SVG manifest:", str(root / MANIFEST)),
        ),
    )
    diag_bits: list[str] = []
    if total_errors:
        diag_bits.append(console.paint(f"{total_errors} error(s)", Fore.RED))
    if total_warnings:
        diag_bits.append(console.paint(f"{total_warnings} warning(s)", Fore.YELLOW))
    diag_suffix = f" ({', '.join(diag_bits)})" if diag_bits else ""
    pages_val = console.paint(f"{written}/{len(outcomes)}", Style.BRIGHT)
    console.write_line(
        f"  {console.paint('Pages'.ljust(23), Style.DIM)} "
        f"{pages_val} page(s) written{diag_suffix} — "
        f"Successfully generated {written} SVG file(s)"
    )
    if not all_ok:
        console.step_warn(
            "Schematic pages unavailable:",
            f"{len(outcomes) - written}; see {root / REPORT}",
        )


def _write_pages(
    compilation: AltiumCompilation,
    root: Path,
    manifest: dict[str, object],
    *,
    console: CruncherUI,
    compile_s: float,
    started: float,
) -> None:
    value = compilation.to_dto()
    definition = next(
        row for row in value.definitions if row.id == value.root_definition_ref
    )
    if (
        isinstance(definition.source, dto.CompilationDesignSource)
        and definition.source.entry_path
    ):
        manifest["input"] = definition.source.entry_path
    _replace(root, COMPILATION, compilation.to_json())
    plans = _plan(definition)
    if not plans:
        manifest["issues"] = ["The input has no compiled schematic pages."]
    console.step_ok("Compiled schematics", f"{len(plans)} page(s)", elapsed_s=compile_s)
    if plans:
        console.section("Schematics", f"({len(plans)} page(s))")
    name_width = min(
        max((len(Path(plan.document_path).name) for plan in plans), default=12),
        34,
    )
    outcomes = [
        _publish_page(
            compilation,
            root,
            plan,
            index=index,
            total=len(plans),
            name_width=name_width,
            console=console,
        )
        for index, plan in enumerate(plans, start=1)
    ]
    _replace(root, REPORT, _report(str(manifest["input"]), outcomes))
    complete = {
        "schema": MANIFEST_SCHEMA,
        "status": "complete",
        "input": manifest["input"],
        "compilation": COMPILATION,
        "report": REPORT,
        "artifacts": [_artifact(outcome) for outcome in outcomes],
        "issues": manifest["issues"],
    }
    _replace(root, MANIFEST, json_bytes(complete))
    _print_pages_summary(root, outcomes, console=console, started=started)


def _plan(definition: dto.CompilationDefinition) -> list[_PagePlan]:
    source = definition.schematic
    pages = source.pages if isinstance(source, dto.CompilationSchematic) else []
    filenames = page_svg_filenames(pages)
    plans: list[_PagePlan] = []
    for page, file in zip(pages, filenames, strict=True):
        plans.append(
            _PagePlan(
                definition.id,
                page.id,
                page.document_path,
                file,
                f"{Path(file).stem}.diagnostics.json",
            )
        )
    return plans


def _publish_page(
    compilation: AltiumCompilation,
    root: Path,
    plan: _PagePlan,
    *,
    index: int,
    total: int,
    name_width: int,
    console: CruncherUI,
) -> _PageOutcome:
    """Write one page, or its unavailable outcome; only file I/O raises."""
    sheet_name = Path(plan.document_path).name
    label = f"[{index}/{total}] {sheet_name.ljust(name_width)}"
    t_page = time.perf_counter()
    try:
        with console.spinner(
            f"Rendering [{index}/{total}] {sheet_name}...",
            log_when_plain=False,
        ):
            graphics = compilation.schematic_graphics_with_options(
                plan.realized_page_ref, _OPTIONS
            )
    except Exception as error:  # noqa: BLE001 - any page failure is one page's outcome
        reason = failure_reason(error)
        entries = [unavailable_diagnostic(reason)]
        # A rerun must not leave an earlier run's SVG beside an unavailable row.
        root.joinpath(*plan.file.split("/")).unlink(missing_ok=True)
        _replace(root, plan.diagnostics, _diagnostics(plan, "unavailable", entries))
        console.step_err(
            label,
            f"unavailable ({reason}); see {plan.diagnostics}",
        )
        return _PageOutcome(plan, "unavailable", reason, severities(entries))
    entries: list[SchematicPageDiagnostic] = [
        page_diagnostic(item) for item in graphics.diagnostics
    ]
    _replace(root, plan.file, graphics.svg)
    _replace(root, plan.diagnostics, _diagnostics(plan, "written", entries))
    counts = severities(entries)
    errors, warnings, _infos = counts
    badge_parts: list[str] = []
    if errors:
        badge_parts.append(f"{errors} error(s)")
    if warnings:
        badge_parts.append(f"{warnings} warning(s)")
    badge = ", ".join(badge_parts)
    badge_style = "red" if errors else "yellow"
    console.step_ok(
        label,
        target=plan.file,
        badge=badge,
        badge_style=badge_style,
        elapsed_s=time.perf_counter() - t_page,
    )
    return _PageOutcome(plan, "written", None, counts)


def _diagnostics(
    plan: _PagePlan,
    status: Literal["written", "unavailable"],
    entries: list[SchematicPageDiagnostic],
) -> bytes:
    return encode_page_diagnostics(
        definition_ref=plan.definition_ref,
        instance_path=(),
        realized_page_ref=plan.realized_page_ref,
        document_path=plan.document_path,
        status=status,
        entries=entries,
    )


def _artifact(outcome: _PageOutcome) -> dict[str, object]:
    plan = outcome.plan
    row: dict[str, object] = {
        "kind": "schematic_graphics",
        "definition_ref": plan.definition_ref,
        "instance_path": [],
        "realized_page_ref": plan.realized_page_ref,
        "document_path": plan.document_path,
        "status": outcome.status,
    }
    if outcome.status == "written":
        row["file"] = plan.file
    else:
        row["reason"] = outcome.reason
    row["diagnostics"] = plan.diagnostics
    return row


def _report(input_path: str, outcomes: Sequence[_PageOutcome]) -> bytes:
    pages: list[dict[str, object]] = []
    for outcome in outcomes:
        plan = outcome.plan
        errors, warnings, infos = outcome.severities
        page: dict[str, object] = {
            "definition_ref": plan.definition_ref,
            "instance_path": [],
            "realized_page_ref": plan.realized_page_ref,
            "document_path": plan.document_path,
            "status": outcome.status,
        }
        if outcome.reason is not None:
            page["reason"] = outcome.reason
        page.update(
            diagnostics=plan.diagnostics, errors=errors, warnings=warnings, infos=infos
        )
        pages.append(page)
    written = sum(outcome.status == "written" for outcome in outcomes)
    return json_bytes(
        {
            "schema": REPORT_SCHEMA,
            "input": input_path,
            "pages": pages,
            "totals": {
                "pages": len(outcomes),
                "written": written,
                "unavailable": len(outcomes) - written,
                "errors": sum(outcome.severities[0] for outcome in outcomes),
                "warnings": sum(outcome.severities[1] for outcome in outcomes),
                "infos": sum(outcome.severities[2] for outcome in outcomes),
            },
        }
    )


def _replace(root: Path, relative: str, raw: bytes) -> None:
    """Write one bundle file through a staged sibling and an atomic rename."""
    target = root.joinpath(*relative.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, stage = tempfile.mkstemp(
        prefix=".sch-svg-stage-", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(raw)
        os.replace(stage, target)
    except BaseException:
        Path(stage).unlink(missing_ok=True)
        raise
