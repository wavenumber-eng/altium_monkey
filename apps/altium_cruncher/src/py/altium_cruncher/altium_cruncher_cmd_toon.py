"""The toon command: top/bottom PCB illustrations using the SVG compositor."""

from __future__ import annotations

import argparse
from contextvars import ContextVar
import logging
from pathlib import Path
import time
import webbrowser

from ._cruncher_console import CruncherUI
from .altium_cruncher_common import find_pcbdocs_in_cwd, find_prjpcbs_in_cwd
from .altium_cruncher_pcb_svg_config import PcbSvgConfig, pcb_svg_config_text
from .pcb_illustration_workflow import render_project
from .config_json import load_json_config
from .pcb_illustration_config import ILLUSTRATION_THEMES, resolve_illustration_config
from .pcb_svg_render_job import PcbSvgRenderJob
from .pcb_svg_model_cache import add_model_cache_arguments
from .pcb_svg_workers import add_svg_worker_arguments
from .toon_gallery import _ToonGalleryArtifact, write_toon_gallery
from .virtual_layers_config import load_sibling_fab_virtual_layers

log = logging.getLogger(__name__)
TOON_CONFIG_FILENAME = "toon.config"
_ACTIVE_TOON_UI: ContextVar[CruncherUI | None] = ContextVar(
    "_ACTIVE_TOON_UI", default=None
)


def _resolve_config(
    args: argparse.Namespace, input_file: Path | None = None
) -> PcbSvgConfig:
    config_path = args.config
    if config_path is None and input_file is not None:
        config_path = input_file.parent / TOON_CONFIG_FILENAME
    override = _read_config(config_path)
    if config_path and not config_path.exists():
        template = resolve_illustration_config(
            theme=args.theme, assembly=args.assembly, pcbdoc=args.pcbdoc
        )
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(pcb_svg_config_text(template), encoding="utf-8")
        override = template.to_dict()
        log.info("Created editable toon config: %s", config_path)
    elif config_path:
        log.info("Using toon config: %s", config_path)
    config = resolve_illustration_config(
        override,
        side=args.side,
        theme=args.theme,
        assembly=args.assembly,
        pcbdoc=args.pcbdoc,
    )
    if input_file is not None:
        raw_vl, fab_path = load_sibling_fab_virtual_layers(input_file)
        if raw_vl is not None and fab_path is not None:
            config.inherited_virtual_layers = raw_vl
            config.inherited_virtual_layers_source = fab_path
    return config


def _read_config(path: Path | None) -> dict | None:
    from .contracts.pcb_svg import decode_pcb_svg_config

    if path is None or not path.exists():
        return None
    value = load_json_config(path)
    if value is None:
        return None
    return dict(decode_pcb_svg_config(value))


def _resolve_inputs(file: str | None) -> list[Path]:
    inputs = (
        [Path(file).resolve()]
        if file
        else find_prjpcbs_in_cwd() or find_pcbdocs_in_cwd()
    )
    if not inputs:
        raise ValueError("Specify a PrjPcb/PcbDoc or run inside its directory")
    for input_file in inputs:
        if not input_file.is_file() or input_file.suffix.lower() not in {
            ".prjpcb",
            ".pcbdoc",
        }:
            raise ValueError(
                f"Input must be an existing PrjPcb or PcbDoc: {input_file}"
            )
    return inputs


def _open_toon_gallery(gallery_path: Path) -> None:
    """Ask the default browser to open a gallery without failing the render."""
    try:
        opened = webbrowser.open_new_tab(gallery_path.resolve().as_uri())
    except (OSError, webbrowser.Error) as exc:
        log.warning("Could not open Toon gallery %s: %s", gallery_path, exc)
        return
    if not opened:
        log.warning(
            "Could not open Toon gallery automatically; open %s",
            gallery_path,
        )


def _write_requested_gallery(
    args: argparse.Namespace,
    output_dir: Path,
    artifacts: list[_ToonGalleryArtifact],
    *,
    ui: CruncherUI | None = None,
) -> Path | None:
    """Write and optionally open the gallery selected by CLI arguments."""
    if not (args.gallery or args.open_gallery):
        return None
    gallery_path = write_toon_gallery(output_dir, artifacts)
    log.info("Wrote Toon gallery: %s", gallery_path)
    if ui is not None:
        ui.step_ok("Gallery", target=gallery_path.name)
    if args.open_gallery:
        _open_toon_gallery(gallery_path)
    return gallery_path


def _write_toon_config(args: argparse.Namespace, ui: CruncherUI | None) -> str:
    if args.gallery or args.open_gallery:
        raise ValueError("--gallery/--open cannot be used with --write-config")
    config = _resolve_config(args)
    args.write_config.parent.mkdir(parents=True, exist_ok=True)
    args.write_config.write_text(pcb_svg_config_text(config), encoding="utf-8")
    if ui is not None:
        ui.step_ok("Wrote toon config", target=str(args.write_config.resolve()))
    return f"Success: wrote toon SVG config to {args.write_config.resolve()}"


def _render_toon_header(
    ui: CruncherUI, args: argparse.Namespace, inputs: list[Path], output_dir: Path
) -> None:
    single = len(inputs) == 1
    subject = inputs[0].name if single else f"{len(inputs)} input(s)"
    rows: list[tuple[str, str]] = [
        ("Input" if single else "Inputs", str(inputs[0]) if single else f"{len(inputs)} file(s)"),
        ("Output", str(output_dir)),
    ]
    if args.config is not None:
        rows.append(("Config", str(args.config.resolve())))
    ui.header("PCB Toon", subject, rows=rows)


def _render_toon_input(
    input_file: Path,
    args: argparse.Namespace,
    output_dir: Path,
    render_job: PcbSvgRenderJob,
    ui: CruncherUI | None,
) -> list[_ToonGalleryArtifact]:
    config = _resolve_config(args, input_file)
    if ui is not None and config.inherited_virtual_layers_source is not None:
        ui.step_info("Virtual opts", str(config.inherited_virtual_layers_source))
    kwargs: dict[str, object] = {
        "render_job": render_job,
        "variant_name": args.variant,
        "all_variants": args.all_variants,
    }
    if ui is not None:
        kwargs["ui"] = ui
    return list(render_project(input_file, config, output_dir, **kwargs))  # type: ignore[arg-type]


def _cmd_toon(args: argparse.Namespace, render_job: PcbSvgRenderJob) -> str:
    """Write the requested output and return its final user-facing summary."""
    ui = _ACTIVE_TOON_UI.get()
    if args.write_config:
        return _write_toon_config(args, ui)
    inputs = _resolve_inputs(args.file)
    output_dir = args.output.resolve()
    if ui is not None:
        _render_toon_header(ui, args, inputs, output_dir)
    artifacts: list[_ToonGalleryArtifact] = []
    for input_file in inputs:
        artifacts.extend(_render_toon_input(input_file, args, output_dir, render_job, ui))
    if not artifacts:
        return "No SVG files written: no views are enabled in the selected config."
    _write_requested_gallery(args, output_dir, artifacts, ui=ui)
    noun = "file" if len(artifacts) == 1 else "files"
    return f"Success: wrote {len(artifacts)} SVG {noun} to {output_dir}"


def _emit_toon_warnings(
    args: argparse.Namespace, render_job: PcbSvgRenderJob, ui: CruncherUI
) -> None:
    warning_mode = getattr(args, "warning_mode", "summary")
    if warning_mode == "all":
        warning_lines = render_job.diagnostics.all_lines()
    elif warning_mode == "summary":
        warning_lines = render_job.diagnostics.summary_lines()
    else:
        warning_lines = ()
    for line in warning_lines:
        log.warning(line)
    if warning_lines and not getattr(args, "write_config", None):
        ui.blank()
        for line in warning_lines:
            ui.step_warn("", line)


def _execute_toon_job(
    args: argparse.Namespace, render_job: PcbSvgRenderJob, ui: CruncherUI
) -> str:
    try:
        with render_job.measure("job", command="toon"):
            try:
                summary = _cmd_toon(args, render_job)
            finally:
                render_job.finish()
    finally:
        if getattr(args, "timings", None):
            render_job.write_timings(args.timings)
            log.info("Wrote timing report: %s", args.timings.resolve())
            ui.step_info("Timing report:", str(args.timings.resolve()))
    warning_report = getattr(args, "warning_report", None)
    if warning_report is not None:
        render_job.diagnostics.write(warning_report)
        log.info("Wrote Toon warning report: %s", warning_report.resolve())
        ui.step_info("Warning report:", str(warning_report.resolve()))
    return summary


def cmd_toon(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    ui = CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    render_job = PcbSvgRenderJob.from_args(args)
    token = _ACTIVE_TOON_UI.set(ui)
    try:
        summary = _execute_toon_job(args, render_job, ui)
    except (ValueError, OSError, RuntimeError) as exc:
        log.error("toon: %s", exc)
        ui.step_err("toon:", str(exc))
        return 1
    finally:
        _ACTIVE_TOON_UI.reset(token)
    _emit_toon_warnings(args, render_job, ui)
    log.info(summary)
    if not getattr(args, "write_config", None):
        ui.summary_banner(
            "PCB Toon",
            "complete",
            elapsed_s=time.perf_counter() - started,
            ok=True,
            kv_rows=(("Summary", summary),),
        )
    return 0


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "toon",
        help="generate top/bottom PCB illustration SVGs",
        description="Generate PCB illustrations with built-in defaults and optional pcb.svg.config.a1 overrides (a0 remains accepted).",
        epilog=(
            "Examples:\n"
            "  acr toon board.PrjPcb --theme white\n"
            "  acr toon board.PrjPcb --assembly --all-variants\n"
            "  acr toon board.PrjPcb --open\n"
            "  acr toon --write-config toon.jsonc"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "file", nargs="?", help="PrjPcb/PcbDoc (auto-detected in CWD when omitted)"
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("output/toon"),
        help="output directory (default: ./output/toon)",
    )
    parser.add_argument(
        "--doc", "--pcbdoc", dest="pcbdoc", help="select a PCB within a PrjPcb"
    )
    parser.add_argument(
        "--side",
        choices=("top", "bottom", "both"),
        default="both",
        help="board side (default: both)",
    )
    parser.add_argument(
        "--assembly",
        action="store_true",
        help="add projected assembly designators (red by default)",
    )
    variants = parser.add_mutually_exclusive_group()
    variants.add_argument(
        "--variant",
        help="named PrjPcb variant; omit DNP bodies/labels and apply parameter overrides",
    )
    variants.add_argument(
        "--all-variants",
        action="store_true",
        help="base plus all named variants, each in its own directory",
    )
    parser.add_argument(
        "--theme",
        choices=ILLUSTRATION_THEMES,
        help="mask/silk colors (default: saved mask, white silk; explicit choice overrides config)",
    )
    parser.add_argument(
        "--timings",
        type=Path,
        help="write SVG job/layer/view/variant wall timings and cache outcomes as JSON",
    )
    parser.add_argument(
        "--warnings",
        dest="warning_mode",
        choices=("summary", "all", "none"),
        default="summary",
        help="nonfatal warning presentation at completion (default: summary)",
    )
    parser.add_argument(
        "--warning-report",
        type=Path,
        help="write complete deterministic toon.warning_report.a0 JSON",
    )
    add_model_cache_arguments(parser)
    add_svg_worker_arguments(parser)
    parser.add_argument(
        "--config",
        type=Path,
        help="SVG JSON/JSONC settings; default: toon.config beside input, created if missing",
    )
    parser.add_argument(
        "--write-config",
        type=Path,
        help="write resolved editable SVG settings and exit",
    )
    parser.add_argument(
        "--gallery",
        action="store_true",
        help="write a centered HTML gallery as index.html in the output directory",
    )
    parser.add_argument(
        "--open",
        dest="open_gallery",
        action="store_true",
        help="write the Toon gallery and open it in the default browser",
    )
    parser.add_argument(
        "--repour",
        action="store_true",
        help="recompute signal-layer polygon pours from semantic rules",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors and spinners in console output",
    )
    parser.set_defaults(handler=cmd_toon)
    return parser
