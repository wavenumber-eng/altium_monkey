"""Write ODB++Design v8.1u4 fabrication packages from an Altium board."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from colorama import Fore, Style

from altium_cruncher._cruncher_console import (
    CruncherUI,
    _SpinnerHandle,
    should_use_color,
)
from altium_cruncher.altium_cruncher_cmd_fab import (
    APPLICATION_BUILD,
    DEFAULT_EXAMPLES,
    _BoardInput,
    _FabAssemblyHlrCache,
    _FabStyle,
    _SourceLabels,
    _cmd_init_fab_config,
    _output_moment,
    _short,
    _view_rows,
    clean_odbpp_targets,
    odbpp_kwargs_from_settings,
    odbpp_output_feature_total,
    resolve_fab_board_inputs,
    selected_odbpp_virtual_layers,
)
from altium_cruncher.altium_cruncher_fab_config import (
    FAB_CONFIG_FILENAME,
    FabConfigResolution,
    OdbppSettings,
    VirtualLayerSettings,
    build_virtual_layer_options,
)
from altium_cruncher.pcb_svg_model_cache import (
    PcbSvgModelCache,
    add_model_cache_arguments,
)

if TYPE_CHECKING:
    from altium_cruncher.contracts.generated.fab_report import FabDiagnostic
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab import ContextOptions, Fab, FabOutput
    from altium_monkey.fab.virtual import AssemblyHlrCache

ODBPP_CLI_SCHEMA = "odbpp.cli.a0"
_COL_OUTPUT_W = 30
_COL_STATUS_W = 11
_COL_SIZE_W = 13


@dataclass(frozen=True, slots=True)
class _BoardOdbppResult:
    summary: dict[str, object]
    copper_layers: int
    component_count: int
    net_count: int
    virtual_layers: tuple[str, ...]
    document_layers: tuple[str, ...] | None
    board_diagnostics: tuple[FabDiagnostic, ...]


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count:,} {word}"


def _resolve_doc_layers(
    raw_docs: list[str] | None,
    cfg_docs: tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    if raw_docs is None:
        return cfg_docs
    if len(raw_docs) == 1 and raw_docs[0].strip().lower() == "all":
        return None
    if len(raw_docs) == 1 and raw_docs[0].strip().lower() == "none":
        return ()
    return tuple(str(item) for item in raw_docs)


def _resolve_odbpp_settings(
    args: argparse.Namespace,
    cfg: OdbppSettings,
) -> OdbppSettings:
    units = cast(
        Literal["inch", "mm"],
        getattr(args, "units", None) or cfg.units,
    )
    archive = cast(
        Literal["tgz", "zip", "directory"],
        getattr(args, "archive", None) or cfg.archive,
    )
    plane_mode = cast(
        Literal["positive", "negative"],
        getattr(args, "plane_mode", None) or cfg.plane_mode,
    )
    raw_job = getattr(args, "job_name", None)
    job_name = str(raw_job).strip() if raw_job else cfg.job_name
    raw_date = getattr(args, "creation_date", None)
    creation_date = str(raw_date).strip() if raw_date else cfg.creation_date
    doc_layers = _resolve_doc_layers(
        getattr(args, "document_layers", None),
        cfg.document_layers,
    )
    no_virtual = bool(getattr(args, "no_virtual_layers", False))
    raw_virtual = getattr(args, "virtual_layers", None)
    if no_virtual:
        include_virtual = False
        explicit_virtual: tuple[str, ...] = ()
    elif raw_virtual is not None:
        include_virtual = False
        explicit_virtual = tuple(str(item) for item in raw_virtual)
    else:
        include_virtual = cfg.include_virtual_layers
        explicit_virtual = cfg.virtual_layers
    return OdbppSettings(
        units=units,
        archive=archive,
        plane_mode=plane_mode,
        job_name=job_name,
        creation_date=creation_date,
        document_layers=doc_layers,
        include_virtual_layers=include_virtual,
        virtual_layers=explicit_virtual,
    )


def _resolved_job_name(output: FabOutput, fallback: str) -> str:
    first = next(iter(output.values()), None)
    if first is None:
        return fallback
    if "/" in first.name:
        return first.name.split("/", 1)[0]
    if "." in first.name:
        return first.name.rsplit(".", 1)[0]
    return first.name


def _build_board_fab(
    document: AltiumPcbDoc,
    board: _BoardInput,
    *,
    variant: str | None,
    explicit_moment: datetime | None,
) -> Fab:
    fonts = board.fonts
    context: ContextOptions = {
        "fonts": {
            "policy": fonts.policy,
            "files": [str(path) for path in fonts.files],
            "folders": [str(path) for path in fonts.folders],
            "standard_only": fonts.standard_only,
        },
        "build_number": APPLICATION_BUILD,
    }
    if board.project is not None:
        context["project"] = str(board.project)
    if variant is not None:
        context["variant"] = variant
    if explicit_moment is not None:
        context["moment"] = explicit_moment.isoformat()
    fab = document.fab(**context)
    if board.repour_polygons:
        fab = fab.with_repour_polygons(True)
    if fonts.recorded is not None:
        fab = fab._with_installed_fonts(fonts.recorded)
    return fab


def _build_odbpp_virtual_options(
    virtual_cfg: VirtualLayerSettings,
    *,
    hlr_cache: AssemblyHlrCache | None,
    ui: CruncherUI | None,
    style: _FabStyle,
    spinner: _SpinnerHandle | None,
) -> object:
    if ui is None:
        return build_virtual_layer_options(virtual_cfg, hlr_cache=hlr_cache)

    def _progress(message: str) -> None:
        if ui.interactive and spinner is not None:
            spinner.update(message)
        else:
            ui.write_line(f"  {style.geometer(message)}")

    return build_virtual_layer_options(
        virtual_cfg,
        hlr_cache=hlr_cache,
        progress=_progress,
    )


def _run_board_odbpp(
    board: _BoardInput,
    output_dir: Path,
    odbpp_cfg: OdbppSettings,
    *,
    variant: str | None,
    explicit_moment: datetime | None,
    hlr_cache: AssemblyHlrCache | None,
    ui: CruncherUI | None,
    style: _FabStyle,
) -> _BoardOdbppResult:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

    started = time.perf_counter()
    virtual_cfg = board.resolved_settings().virtual_layers
    virtual_keys = selected_odbpp_virtual_layers(odbpp_cfg, virtual_cfg)
    kwargs = odbpp_kwargs_from_settings(odbpp_cfg, virtual_layers=virtual_keys)

    spin_ctx = (
        ui.spinner(f"Loading PCB {board.pcbdoc.name}...", log_when_plain=False)
        if ui is not None
        else nullcontext(None)
    )
    with spin_ctx as spin:
        document = AltiumPcbDoc.from_file(board.pcbdoc)
        copper_layers = sum(
            1 for layer in document.layers().layers if layer.kind.is_copper
        )
        component_count = len(document.components)
        net_count = len(document.nets)
        if spin is not None:
            spin.update(f"Writing ODB++ for {board.pcbdoc.name}...")
        fab = _build_board_fab(
            document,
            board,
            variant=variant,
            explicit_moment=explicit_moment,
        )
        virtual_opts = (
            _build_odbpp_virtual_options(
                virtual_cfg,
                hlr_cache=hlr_cache,
                ui=ui,
                style=style,
                spinner=spin,
            )
            if virtual_keys
            else None
        )
        output = fab.to_odbpp(
            virtual_options=virtual_opts,  # type: ignore[arg-type]
            **cast("dict[str, object]", kwargs),  # type: ignore[arg-type]
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        clean_odbpp_targets(output_dir, output)
        output.write(output_dir, overwrite=True)

    seconds = round(time.perf_counter() - started, 3)
    labels = _SourceLabels(document)
    files = [
        {"file": item.name, "bytes": len(item.data), "features": item.count}
        for item in output.values()
    ]
    summary: dict[str, object] = {
        "schema": ODBPP_CLI_SCHEMA,
        "board": str(board.pcbdoc),
        "project": str(board.project) if board.project is not None else None,
        "variant": variant,
        "output_dir": str(output_dir),
        "job_name": _resolved_job_name(output, board.pcbdoc.stem),
        "units": odbpp_cfg.units,
        "archive": odbpp_cfg.archive,
        "plane_mode": odbpp_cfg.plane_mode,
        "status": output.status,
        "file_count": len(files),
        "features": odbpp_output_feature_total(output),
        "files": files,
        "diagnostics": _view_rows(output.diagnostics, labels),
        "seconds": seconds,
    }
    return _BoardOdbppResult(
        summary=summary,
        copper_layers=copper_layers,
        component_count=component_count,
        net_count=net_count,
        virtual_layers=tuple(virtual_keys),
        document_layers=odbpp_cfg.document_layers,
        board_diagnostics=board.diagnostics,
    )


def _artifact_label(summary: dict[str, object]) -> tuple[str, str]:
    files = cast(list[dict[str, object]], summary["files"])
    if len(files) == 1:
        name = str(files[0]["file"])
        return name, name
    job = str(summary["job_name"])
    return f"{job}/", f"{job}/ ({len(files)} files)"


def _emit_config_resolution(
    resolution: FabConfigResolution,
    ui: CruncherUI,
) -> None:
    for path in resolution.created:
        ui.step_info("Created fab config template with defaults:", str(path))
    for path, reason in resolution.unwritten:
        ui.step_warn(
            "fab config template not written:",
            f"{path}: {reason}; running with defaults",
        )


def _emit_header(
    boards: list[_BoardInput],
    output_dir: Path,
    first_cfg: OdbppSettings,
    variant: str | None,
    ui: CruncherUI,
) -> None:
    single = len(boards) == 1
    subject = boards[0].pcbdoc.name if single else f"{len(boards)} board(s)"
    rows: list[tuple[str, str]] = [
        (
            "Board" if single else "Boards",
            str(boards[0].pcbdoc) if single else f"{len(boards)} board(s)",
        )
    ]
    if single and boards[0].project is not None:
        rows.append(("Project", str(boards[0].project)))
    if variant is not None:
        rows.append(("Variant", variant))
    rows.append(("Output", str(output_dir)))
    if single:
        rows.append(
            (
                "Format",
                f"{first_cfg.archive}, {first_cfg.units}, {first_cfg.plane_mode} planes",
            )
        )
    ui.header("ODB++", subject, rows=rows)


def _emit_diagnostics(
    diagnostics: list[FabDiagnostic],
    examples: int,
    style: _FabStyle,
    ui: CruncherUI,
) -> None:
    grouped: dict[tuple[str, str], list[FabDiagnostic]] = {}
    for item in diagnostics:
        if item["severity"] in ("error", "warning"):
            grouped.setdefault((item["severity"], item["code"]), []).append(item)
    indent = " " * style.ext_w
    for (severity, code), items in grouped.items():
        tag = style.error(severity) if severity == "error" else style.warning(severity)
        ui.write_line(f"  {indent}  {tag} {code} x{len(items)}")
        for item in items[:examples]:
            src = item["source"] or "-"
            detail = f"{src}: {_short(item['message'])}"
            ui.write_line(f"  {indent}    {style.dim(detail)}")


def _emit_board_result(
    result: _BoardOdbppResult,
    *,
    style: _FabStyle,
    ui: CruncherUI,
    examples: int,
    multi_board: bool,
) -> None:
    summary = result.summary
    if multi_board:
        ui.section(
            Path(str(summary["board"])).name,
            str(summary["project"] or ""),
        )
    else:
        ui.blank()

    for item in result.board_diagnostics:
        if item["severity"] == "error":
            ui.step_err(item["code"], item["message"])
        else:
            ui.step_warn(item["code"], item["message"])

    hdr = (
        f"  {'EXT':<{style.ext_w}}  {'OUTPUT':<{_COL_OUTPUT_W}}  "
        f"{'STATUS':<{_COL_STATUS_W}}  {'SIZE':>{_COL_SIZE_W}}  {'TIME':>6}"
    )
    rule = (
        f"  {'-' * style.ext_w}  {'-' * _COL_OUTPUT_W}  "
        f"{'-' * _COL_STATUS_W}  {'-' * _COL_SIZE_W}  {'-' * 6}"
    )
    ui.write_line(style.dim(hdr))
    ui.write_line(style.dim(rule))

    files = cast(list[dict[str, object]], summary["files"])
    total_kb = sum(int(cast(int, row["bytes"])) for row in files) / 1024.0
    seconds = float(cast(float, summary["seconds"]))
    label = f"ODB++ ({summary['archive']}, {summary['units']}, {summary['plane_mode']})"
    size_col = f"{total_kb:10.1f} KB"
    time_col = f"{seconds:4.2f} s"
    ui.write_line(
        f"  {style.ext('ODB++', kind='odbpp')}  "
        f"{label:<{_COL_OUTPUT_W}}  "
        f"{style.status(str(summary['status']))}  "
        f"{size_col}  "
        f"{style.dim(time_col)}"
    )
    _, display_artifact = _artifact_label(summary)
    ui.write_line(f"  {' ' * style.ext_w}  {style.dim(display_artifact)}")

    stats_parts = [
        _plural(result.copper_layers, "copper layer"),
        _plural(result.component_count, "component"),
        _plural(result.net_count, "net"),
    ]
    features = summary["features"]
    if isinstance(features, int):
        stats_parts.append(_plural(features, "feature"))
    ui.step_info("Board:", ", ".join(stats_parts))

    if result.virtual_layers:
        vlist = style.paint(
            ", ".join(result.virtual_layers), Fore.MAGENTA, Style.BRIGHT
        )
        ui.step_info(f"Virtual layers ({len(result.virtual_layers)}): {vlist}")
    if result.document_layers is None:
        ui.step_info("Document layers:", "all")
    elif result.document_layers:
        ui.step_info("Document layers:", ", ".join(result.document_layers))

    diag_rows = cast("list[FabDiagnostic]", summary["diagnostics"])
    _emit_diagnostics(diag_rows, examples, style, ui)


def _diagnostic_code_totals(
    results: list[_BoardOdbppResult],
) -> tuple[dict[str, int], dict[str, int]]:
    errors: Counter[str] = Counter()
    warnings: Counter[str] = Counter()
    for res in results:
        rows = [
            *res.board_diagnostics,
            *cast("list[FabDiagnostic]", res.summary["diagnostics"]),
        ]
        for item in rows:
            if item["severity"] == "error":
                errors[item["code"]] += 1
            elif item["severity"] == "warning":
                warnings[item["code"]] += 1
    return dict(errors.most_common()), dict(warnings.most_common())


def _emit_closing_banner(
    results: list[_BoardOdbppResult],
    output_dir: Path,
    total_seconds: float,
    *,
    style: _FabStyle,
    ui: CruncherUI,
) -> None:
    error_codes, warning_codes = _diagnostic_code_totals(results)
    kv_rows: list[tuple[str, str]] = []
    if len(results) == 1:
        artifact_rel, _ = _artifact_label(results[0].summary)
        kv_rows.append(("Archive", str(output_dir / artifact_rel)))
    else:
        kv_rows.append(("Output", str(output_dir)))
    detail_parts: list[str] = []
    if warning_codes:
        detail_parts.append(_plural(sum(warning_codes.values()), "warning"))
    if error_codes:
        detail_parts.append(_plural(sum(error_codes.values()), "error"))
    ui.summary_banner(
        "ODB++",
        status="complete" if not error_codes else "with errors",
        elapsed_s=total_seconds,
        ok=not error_codes,
        kv_rows=kv_rows,
        detail=f"({', '.join(detail_parts)})" if detail_parts else "",
    )
    for title, codes in (("errors", error_codes), ("warnings", warning_codes)):
        if codes:
            text = ", ".join(f"{code} x{count}" for code, count in codes.items())
            styled_title = (
                style.error(title) if title == "errors" else style.warning(title)
            )
            ui.write_line(f"  {styled_title}: {text}")


def _write_json_output(results: list[_BoardOdbppResult]) -> None:
    summaries = [res.summary for res in results]
    payload: object = (
        summaries[0]
        if len(summaries) == 1
        else {"schema": ODBPP_CLI_SCHEMA, "boards": summaries}
    )
    sys.stdout.write(json.dumps(payload, indent=2) + "\n")


def _execute_boards(
    boards: list[_BoardInput],
    resolved_configs: list[OdbppSettings],
    output_dir: Path,
    *,
    variant: str | None,
    explicit_moment: datetime | None,
    examples: int,
    hlr_cache: AssemblyHlrCache | None,
    style: _FabStyle,
    ui: CruncherUI | None,
) -> list[_BoardOdbppResult] | None:
    results: list[_BoardOdbppResult] = []
    for board, odbpp_cfg in zip(boards, resolved_configs, strict=True):
        try:
            res = _run_board_odbpp(
                board,
                output_dir,
                odbpp_cfg,
                variant=variant,
                explicit_moment=explicit_moment,
                hlr_cache=hlr_cache,
                ui=ui,
                style=style,
            )
        except Exception as error:  # noqa: BLE001
            sys.stderr.write(
                f"error: {board.pcbdoc}: {type(error).__name__}: {error}\n"
            )
            return None
        results.append(res)
        if ui is not None:
            _emit_board_result(
                res,
                style=style,
                ui=ui,
                examples=examples,
                multi_board=len(boards) > 1,
            )
    return results


def _load_boards(
    args: argparse.Namespace, cwd: Path
) -> tuple[list[_BoardInput], FabConfigResolution] | None:
    try:
        boards, resolution = resolve_fab_board_inputs(args, cwd)
    except ValueError as error:
        sys.stderr.write(f"error: {error}\n")
        return None
    if not boards:
        sys.stderr.write(
            "error: No board written: the input names no PcbDoc that exists\n"
        )
        return None
    return boards, resolution


def _open_hlr_cache(
    args: argparse.Namespace,
) -> tuple[PcbSvgModelCache | None, AssemblyHlrCache | None]:
    if bool(getattr(args, "no_cache", False)):
        return None, None
    model_cache = PcbSvgModelCache(directory=getattr(args, "cache_dir", None))
    return model_cache, _FabAssemblyHlrCache(model_cache)


def _finalize_output(
    results: list[_BoardOdbppResult],
    output_dir: Path,
    elapsed: float,
    *,
    as_json: bool,
    style: _FabStyle,
    ui: CruncherUI | None,
) -> None:
    if as_json:
        _write_json_output(results)
    elif ui is not None:
        _emit_closing_banner(results, output_dir, elapsed, style=style, ui=ui)


def _build_console(
    args: argparse.Namespace,
) -> tuple[bool, _FabStyle, CruncherUI | None]:
    as_json = bool(getattr(args, "json", False))
    no_color = bool(getattr(args, "no_color", False))
    use_color = False if as_json else should_use_color(no_color=no_color)
    return (
        as_json,
        _FabStyle(color=use_color),
        None if as_json else CruncherUI(no_color=not use_color),
    )


def cmd_odbpp(args: argparse.Namespace) -> int:
    """Handle the standalone ``odbpp`` subcommand."""
    if getattr(args, "init_config", False):
        return _cmd_init_fab_config(args)

    cwd = Path.cwd()
    as_json, style, ui = _build_console(args)

    loaded = _load_boards(args, cwd)
    if loaded is None:
        return 1
    boards, resolution = loaded

    output_dir = (getattr(args, "output", None) or cwd / "output" / "odbpp").resolve()
    raw_variant = getattr(args, "variant", None)
    variant = str(raw_variant).strip() if raw_variant else None
    resolved_configs = [
        _resolve_odbpp_settings(args, board.resolved_settings().odbpp)
        for board in boards
    ]
    if ui is not None:
        _emit_header(boards, output_dir, resolved_configs[0], variant, ui)
        _emit_config_resolution(resolution, ui)

    model_cache, hlr_cache = _open_hlr_cache(args)
    started_all = time.perf_counter()
    try:
        results = _execute_boards(
            boards,
            resolved_configs,
            output_dir,
            variant=variant,
            explicit_moment=getattr(args, "output_moment", None),
            examples=int(getattr(args, "examples", DEFAULT_EXAMPLES)),
            hlr_cache=hlr_cache,
            style=style,
            ui=ui,
        )
    finally:
        if model_cache is not None:
            model_cache.prune()
    if results is None:
        return 1

    _finalize_output(
        results,
        output_dir,
        time.perf_counter() - started_all,
        as_json=as_json,
        style=style,
        ui=ui,
    )
    return 0


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the ``odbpp`` subcommand parser."""
    parser = subparsers.add_parser(
        "odbpp",
        help="write ODB++Design v8.1u4 fabrication package from an Altium board",
        description=(
            "Write each board's ODB++Design v8.1u4 package (<job_name>.tgz, "
            "<job_name>.zip, or unpacked <job_name>/ tree) directly into <output> "
            "using fab.jsonc (written as a template with defaults when absent)."
        ),
        epilog=(
            "Examples:\n"
            "  altium-cruncher odbpp board.PcbDoc -o build/odbpp\n"
            "  altium-cruncher odbpp board.PcbDoc -o build/odbpp --units mm --plane-mode negative\n"
            "  altium-cruncher odbpp board.PcbDoc -o build/odbpp --archive directory --json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "file",
        nargs="?",
        help="PcbDoc or PrjPcb file (optional if auto-detected in CWD)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output directory for <job_name>.tgz / .zip / <job_name>/ (default: ./output/odbpp)",
    )
    parser.add_argument(
        "--units",
        choices=("inch", "mm"),
        help="ODB++ job unit system (default: inch)",
    )
    parser.add_argument(
        "--archive",
        choices=("tgz", "zip", "directory"),
        help="ODB++ output container (default: tgz)",
    )
    parser.add_argument(
        "--plane-mode",
        choices=("positive", "negative"),
        help="internal power/ground plane emission mode (default: positive)",
    )
    parser.add_argument(
        "--variant",
        metavar="NAME",
        help="assembly variant name (default: [No Variations])",
    )
    parser.add_argument(
        "--job-name",
        metavar="NAME",
        help="sanitized ODB++ job name (default: board stem)",
    )
    parser.add_argument(
        "--creation-date",
        metavar="ISO",
        help="misc/info CREATION_DATE / SAVE_DATE (YYYYMMDD.HHMMSS or ISO 8601)",
    )
    parser.add_argument(
        "--document-layers",
        action="append",
        metavar="KEY",
        help="document layer key to include (repeatable, 'all', or 'none')",
    )
    parser.add_argument(
        "--virtual-layers",
        action="append",
        metavar="KEY",
        help="explicit virtual layer key to include in ODB++ (repeatable; overrides enabled virtual_layers.*)",
    )
    parser.add_argument(
        "--no-virtual-layers",
        action="store_true",
        help="omit virtual layers (CUTOUTS, PIN1_*, DIODES_*, ASSEMBLY_*) from the ODB++ package",
    )
    parser.add_argument(
        "--examples",
        type=int,
        default=DEFAULT_EXAMPLES,
        help=(
            "examples printed per diagnostic code in console output "
            f"(default {DEFAULT_EXAMPLES})"
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        help=(
            f"fab_config.a0 file (default: {FAB_CONFIG_FILENAME} beside the input); "
            "written as a template with the defaults when it does not exist"
        ),
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="write the configuration template (--config, else beside the input) and exit",
    )
    parser.add_argument(
        "--font-file",
        action="append",
        metavar="FILE",
        help="font file that counts as installed (repeatable)",
    )
    parser.add_argument(
        "--font-folder",
        action="append",
        metavar="FOLDER",
        help="folder whose font files count as installed (repeatable)",
    )
    parser.add_argument(
        "--standard-fonts-only",
        action="store_true",
        help="use the standard Windows fonts alone",
    )
    parser.add_argument(
        "--embedded-fonts-first",
        action="store_true",
        help="draw the board's embedded fonts first",
    )
    parser.add_argument(
        "--repour",
        action="store_true",
        help="recompute signal-layer polygon pours from semantic rules",
    )
    parser.add_argument(
        "--parameter-source",
        choices=("pcb_then_schematic", "pcb_only"),
        default=None,
        help=(
            "component parameter source policy for virtual layers: "
            "pcb_then_schematic (default; read .PcbDoc first and fall back to "
            "compiled .SchDoc parameters from the owning .PrjPcb) or pcb_only "
            "(read .PcbDoc parameters only)"
        ),
    )
    add_model_cache_arguments(parser)
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit structured summary JSON to stdout",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors in console output",
    )
    parser.add_argument(
        "--installed-fonts-list", metavar="FILE", help=argparse.SUPPRESS
    )
    parser.add_argument("--output-moment", type=_output_moment, help=argparse.SUPPRESS)
    parser.set_defaults(handler=cmd_odbpp)
    return parser


__all__ = ["ODBPP_CLI_SCHEMA", "cmd_odbpp", "register_parser"]
