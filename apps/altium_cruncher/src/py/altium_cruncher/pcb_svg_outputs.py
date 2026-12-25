"""Write pcb-svg layer outputs, views and the per-board view manifest."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import time

from ._cruncher_console import CruncherUI
from .altium_cruncher_pcb_svg_config import PcbSvgConfig
from .altium_cruncher_pcb_workflow import (
    CruncherPcbRenderInput,
    iter_pcb_render_inputs,
    load_design_for_pcb_input,
)
from .contracts.generated import pcb_svg_report as wire
from .pcb_svg_artifacts import write_or_update_view_svg
from .pcb_svg_engine import BoardSvgSession, OutputRequest
from .pcb_svg_overlays import pcb_svg_overlays
from .pcb_svg_render_job import PcbSvgRenderJob, view_side


def render_pcb_svg_to_output(
    args: object,
    input_files: Sequence[Path],
    output_dir: Path,
    config_by_input: Mapping[Path, PcbSvgConfig],
    *,
    ui: CruncherUI | None = None,
) -> int:
    """Render every configured layer output and view for each input, then
    report the run's nonfatal warnings as toon does."""
    console = (
        ui
        if ui is not None
        else CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    )
    started = time.perf_counter()
    job = PcbSvgRenderJob.from_args(args)
    written_total = 0
    timings_written: Path | None = None
    try:
        with job.measure("job", command="pcb-svg") as timing:
            try:
                result, written_total = _render_inputs(
                    input_files, output_dir, config_by_input, job, ui=console
                )
            finally:
                job.finish()
            timing["failed"] = result != 0
    finally:
        timings = getattr(args, "timings", None)
        if timings:
            timings_path = Path(timings).resolve()
            job.write_timings(timings)
            timings_written = timings_path
            console.step_info("Timing report:", str(timings_path))
    warnings_ok, warning_report_path = _report_warnings(args, job, ui=console)
    exit_code = result if warnings_ok else 1
    kv_rows: list[tuple[str, str]] = [
        ("Output", str(output_dir)),
        ("Artifacts", f"{written_total} file(s) written"),
    ]
    if timings_written is not None:
        kv_rows.append(("Timings", str(timings_written)))
    if warning_report_path is not None:
        kv_rows.append(("Warnings", str(warning_report_path)))
    console.summary_banner(
        "PCB SVG",
        "complete" if exit_code == 0 else "failed",
        elapsed_s=time.perf_counter() - started,
        ok=(exit_code == 0),
        kv_rows=kv_rows,
    )
    return exit_code


def _report_warnings(
    args: object,
    job: PcbSvgRenderJob,
    *,
    ui: CruncherUI,
) -> tuple[bool, Path | None]:
    """Write ``--warning-report`` when asked and report warnings in the
    ``--warnings`` form (summary by default), as toon does; False when the
    report cannot be written."""
    report = getattr(args, "warning_report", None)
    report_path: Path | None = None
    if report is not None:
        report_path = Path(report).resolve()
        try:
            job.diagnostics.write(Path(report))
        except OSError as exc:
            ui.step_err("pcb-svg:", str(exc))
            return False, None
        ui.step_info("Warning report:", str(report_path))
    mode = getattr(args, "warning_mode", "summary")
    diagnostics = job.diagnostics
    lines = (
        diagnostics.all_lines()
        if mode == "all"
        else diagnostics.summary_lines()
        if mode == "summary"
        else ()
    )
    if lines:
        ui.blank()
        for line in lines:
            ui.step_warn("", line)
    return True, report_path


def _render_inputs(
    input_files: Sequence[Path],
    output_dir: Path,
    config_by_input: Mapping[Path, PcbSvgConfig],
    job: PcbSvgRenderJob,
    *,
    ui: CruncherUI,
) -> tuple[int, int]:
    written = 0
    for input_file in input_files:
        config = config_by_input.get(input_file.resolve())
        if config is None:
            ui.step_err("No pcb-svg config resolved for input:", str(input_file))
            return 1, written
        try:
            t_load = time.perf_counter()
            with ui.spinner(f"Loading {input_file.name}..."):
                with job.measure("project", board=str(input_file)):
                    design, design_source = load_design_for_pcb_input(input_file)
            load_detail = (
                f"{input_file.name} ({design_source})"
                if input_file.suffix.lower() == ".pcbdoc"
                else input_file.name
            )
            ui.step_ok(
                "Loaded board",
                load_detail,
                elapsed_s=time.perf_counter() - t_load,
            )
        except Exception as exc:  # noqa: BLE001 - report and stop this input
            ui.step_err(
                f"Error loading design context for {input_file.name}:", str(exc)
            )
            return 1, written
        for render_input in iter_pcb_render_inputs(
            design, pcbdoc_selector=config.global_options.pcbdoc
        ):
            written += render_board_outputs(
                config,
                render_input,
                input_file=input_file,
                output_dir=output_dir,
                job=job,
                ui=ui,
                design=design,
            )
    return 0, written


def _compile_design_for_fallback(design: object, config: PcbSvgConfig) -> object | None:
    """Return an existing or newly compiled design when schematic fallback is active."""
    compiled = getattr(design, "_compiled_design", None)
    if compiled is not None:
        return compiled
    from altium_monkey.fab.view.schematic_params import _skipped_project_schematics

    from .pcb_svg_virtual_options import resolve_pcb_svg_virtual_settings

    if (
        resolve_pcb_svg_virtual_settings(config).parameter_source
        != "pcb_then_schematic"
    ):
        return None
    if not getattr(design, "schdocs", None) or _skipped_project_schematics(design):
        return None
    try:
        return design.compile()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - never stop; let FabView record diagnostic
        return None


def _maybe_attach_compiled_design(
    query_view: object,
    design: object | None,
    config: PcbSvgConfig,
) -> None:
    """Reuse an already-loaded project AltiumDesign on query_view to avoid parsing .SchDoc files twice."""
    if design is None or not hasattr(query_view, "attach_compiled_design"):
        return
    project = getattr(design, "project", None)
    if project is None or getattr(project, "filepath", None) is None:
        return
    compiled = _compile_design_for_fallback(design, config)
    if compiled is not None:
        query_view.attach_compiled_design(compiled)  # type: ignore[attr-defined]


def _format_output_badge(diagnostics: Sequence[wire.OutputDiagnostic]) -> tuple[str, str]:
    warn_count = sum(1 for d in diagnostics if d["severity"] == "warning")
    err_count = sum(1 for d in diagnostics if d["severity"] == "error")
    parts: list[str] = []
    if err_count:
        parts.append(f"{err_count} error(s)")
    if warn_count:
        parts.append(f"{warn_count} warning(s)")
    return ", ".join(parts), "red" if err_count else "yellow"


def _write_single_board_request(
    session: BoardSvgSession,
    request: OutputRequest,
    *,
    board: str,
    pcb_path: Path,
    output_dir: Path,
    name_width: int,
    job: PcbSvgRenderJob,
    console: CruncherUI,
    layer_manifest: dict[str, object],
    view_manifest: dict[str, object],
) -> bool:
    path = _output_path(output_dir, request, ui=console)
    if path is None:
        return False
    label = f"{request.kind} {request.name}".ljust(name_width)
    t_req = time.perf_counter()
    try:
        with console.spinner(
            f"Rendering {request.kind} {request.name}...", log_when_plain=False
        ):
            with job.measure(
                "view",
                board=str(pcb_path),
                view=request.view.name,
                side=view_side(request.layers),
            ):
                output = session.render(request)
    except (ValueError, LookupError) as error:
        console.step_err(f"{board} {request.name}:", str(error))
        return False
    if output.result is None:
        _log_diagnostics(board, request.name, output.diagnostics, ui=console)
        console.step_err(
            f"{board} {request.name}:", str(output.error or "not written")
        )
        return False
    relative = _manifest_path(path, output_dir)
    svg_text = output.svg or output.result.svg
    with job.measure("write_svg", view=request.view.name):
        if request.kind == "layer":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(svg_text, encoding="utf-8")
        else:
            write_or_update_view_svg(path, svg_text, group_id=request.group_id)
    badge, badge_style = _format_output_badge(output.diagnostics)
    console.step_ok(
        label,
        target=relative,
        badge=badge,
        badge_style=badge_style,
        elapsed_s=time.perf_counter() - t_req,
    )
    _log_diagnostics(board, request.name, output.diagnostics, ui=console)
    if request.kind == "layer":
        layer_manifest[request.name] = {
            "file": relative,
            "layers": list(request.layers),
            "group_id": request.group_id,
        }
    else:
        view_manifest[request.name] = {
            "file": relative,
            "group_id": request.group_id,
            "layers": list(request.layers),
            "mirrored": request.mirrored,
            "assembly_hlr_mode": request.view.assembly_hlr_mode,
        }
    return True


def render_board_outputs(
    config: PcbSvgConfig,
    render_input: CruncherPcbRenderInput,
    *,
    input_file: Path,
    output_dir: Path,
    job: PcbSvgRenderJob | None = None,
    ui: CruncherUI | None = None,
    design: object | None = None,
) -> int:
    """Write one board's outputs and manifest; return the files written."""
    console = ui if ui is not None else CruncherUI()
    job = job or PcbSvgRenderJob()
    board = render_input.board_key
    t_fab = time.perf_counter()
    with console.spinner(f"Preparing FabView for {board}..."):
        fab = job.fab(
            render_input.pcbdoc,
            render_input.project_parameters,
            render_input.context,
        )
        query_view = job.query_view(fab)
        _maybe_attach_compiled_design(query_view, design, config)
        session = BoardSvgSession(
            fab,
            config,
            board=board,
            source_name=render_input.pcb_path.name,
            overlays=pcb_svg_overlays(job),
            query_view=query_view,
        )
        requests, diagnostics = session.output_requests()
    console.step_ok(
        "Prepared FabView",
        f"{board} ({len(requests)} output(s))",
        elapsed_s=time.perf_counter() - t_fab,
    )
    _log_diagnostics(board, None, diagnostics, ui=console)
    layer_manifest: dict[str, object] = {}
    view_manifest: dict[str, object] = {}
    written = 0
    if requests:
        console.section("Outputs", f"{board} ({len(requests)})")
    name_width = min(
        max((len(f"{req.kind} {req.name}") for req in requests), default=14),
        34,
    )
    for request in requests:
        if _write_single_board_request(
            session,
            request,
            board=board,
            pcb_path=render_input.pcb_path,
            output_dir=output_dir,
            name_width=name_width,
            job=job,
            console=console,
            layer_manifest=layer_manifest,
            view_manifest=view_manifest,
        ):
            written += 1
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "pcb.svg.manifest.a0",
        "board": board,
        "source_input": input_file.name,
        "layer_outputs": layer_manifest,
        "views": view_manifest,
    }
    manifest_name = f"{board}__views.json"
    (output_dir / manifest_name).write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    console.step_info("Manifest", manifest_name)
    return written + 1


def _output_path(
    output_dir: Path, request: OutputRequest, *, ui: CruncherUI
) -> Path | None:
    if request.destination_error is not None:
        ui.step_err(f"{request.name}:", request.destination_error)
        return None
    path = Path(request.file)
    return path if path.is_absolute() else output_dir / path


def _manifest_path(path: Path, output_dir: Path) -> str:
    try:
        return path.relative_to(output_dir).as_posix()
    except ValueError:
        return path.as_posix()


def _log_diagnostics(
    board: str,
    output: str | None,
    diagnostics: Sequence[wire.OutputDiagnostic | wire.BoardDiagnostic],
    *,
    ui: CruncherUI,
) -> None:
    where = board if output is None else f"{board} {output}"
    seen: set[tuple[str, str]] = set()
    for diagnostic in diagnostics:
        key = (str(diagnostic["severity"]), str(diagnostic["message"]))
        if key in seen:
            continue
        seen.add(key)
        if diagnostic["severity"] == "error":
            ui.step_err(f"{where}:", diagnostic["message"])
        elif diagnostic["severity"] == "info":
            ui.step_info(f"{where}:", diagnostic["message"])
        else:
            ui.step_warn(f"{where}:", diagnostic["message"])
