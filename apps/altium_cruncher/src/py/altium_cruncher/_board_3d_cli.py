"""Pure-Python CLI runner, configuration loader, and CruncherUI reporter for `acr step` and `acr glb`."""

from __future__ import annotations

import argparse
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import msgspec
from geometer.micro_step import StepSchema, parse_hex_color

from altium_cruncher._board_3d_export import (
    Board3DExportOptions,
    BoardExportOutcome,
    export_board_glb,
    export_board_step,
)
from altium_cruncher._cruncher_console import CruncherUI
from altium_cruncher._version import __version__
from altium_cruncher.config_json import load_json_config
from altium_cruncher.contracts.generated.board_3d_config import Board3DConfigInput
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_prjpcb import AltiumPrjPcb
from altium_monkey.fab import find_board_project
from altium_monkey.fab.physical_board import BoardArtwork

BOARD_3D_CONFIG_TEMPLATE = """\
{
  // Whole-board STEP and GLB export settings (board-3d.jsonc).
  // Command-line flags override values set in this file.
  "outer_copper": true,
  "inner_copper": false,
  "component_copper": true,
  "board_copper": true,
  "copper_polygons": true,
  "via_barrels": false,
  "drills": "cut",
  "silkscreen": true,
  // "designators": false, // Defaults to false in STEP and true in GLB.
  "footprint_graphics": true,
  "board_graphics": true,
  "component_models": true,
  "exclude_component_models": [],
  "board_models": true,
  // "mask_color": "#035545",
  // "mask_opacity": 0.85,
  "step_schema": "ap242",
  "compression": "plain",
  "surface_mode": "texture",
  // Baked GLB face texture density (set at most one of texture_pixels_per_mm or texture_ppi)
  // "texture_pixels_per_mm": 40,
  // "texture_ppi": 1016,
  "texture_max_size": 4096,
  "metadata": "component",
  // Write a minimal standalone Three.js HTML viewer (<board>.html, GLB only; reference/test example)
  "html_viewer": false
}
"""


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KiB"
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def add_board_options(parser: argparse.ArgumentParser, output_dir: str) -> None:
    parser.add_argument(
        "file",
        nargs="?",
        help="PrjPcb or PcbDoc. Omit to discover the current project.",
    )
    parser.add_argument(
        "-o", "--output", help=f"Output directory (default {output_dir})."
    )
    parser.add_argument(
        "--doc", "--pcbdoc", help="Select a listed board by path, filename or stem."
    )
    parser.add_argument(
        "--config", help="Settings file. Defaults to board-3d.jsonc beside the input."
    )
    parser.add_argument(
        "--write-config",
        metavar="PATH",
        help="Write a commented starter board-3d.jsonc file and exit.",
    )
    parser.add_argument("--mask-color", help="Solder mask color in #RRGGBB format.")
    parser.add_argument(
        "--mask-opacity", type=float, help="Solder mask opacity from 0 to 1."
    )
    parser.add_argument(
        "--drills",
        choices=("cut", "none"),
        help="Cut drilled holes and slots through board slabs, or omit cuts (default cut).",
    )
    parser.add_argument(
        "--via-barrels",
        action="store_true",
        default=None,
        help="Emit hollow cylindrical copper barrels inside plated vias and PTH holes.",
    )
    parser.add_argument(
        "--no-via-barrels",
        action="store_false",
        dest="via_barrels",
        default=argparse.SUPPRESS,
        help="Omit plated via barrels (default).",
    )
    parser.add_argument(
        "--designators",
        dest="designators",
        action="store_true",
        default=None,
        help="Include printed reference designators (default on in GLB, off in STEP).",
    )
    parser.add_argument(
        "--no-designators",
        dest="designators",
        action="store_false",
        default=argparse.SUPPRESS,
        help="Hide printed reference designators (default in STEP).",
    )
    for name, description in (
        ("outer-copper", "Omit top and bottom outer copper layers."),
        ("component-copper", "Omit footprint-owned copper."),
        ("board-copper", "Omit free board-level copper."),
        ("copper-polygons", "Omit poured copper polygons."),
        ("silkscreen", "Omit ink from both board faces."),
        ("footprint-graphics", "Hide other footprint-owned overlay artwork."),
        ("board-graphics", "Hide free board-level silkscreen artwork."),
        ("component-models", "Omit component-owned 3D models."),
        ("board-models", "Omit free board-level 3D bodies."),
    ):
        parser.add_argument("--no-" + name, action="store_true", help=description)
    parser.add_argument(
        "--exclude-component-model",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Exclude component 3D models matching a designator or glob pattern (repeatable, e.g. J1 or SH*).",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors and animated spinners.",
    )


@dataclass(slots=True)
class _PlannedBoard:
    pcbdoc: Path
    project: Path | None
    destination: Path
    stem: str


def _discover_inputs(explicit_file: str | None, cwd: Path) -> tuple[list[Path], bool]:
    if explicit_file is not None:
        p = Path(explicit_file)
        resolved = p if p.is_absolute() else cwd / p
        if not resolved.exists():
            raise ValueError(f"input file does not exist: {resolved}")
        return [resolved], False
    projects = sorted(p for p in cwd.iterdir() if p.is_file() and p.suffix.lower() == ".prjpcb")
    if projects:
        return projects, True
    boards = sorted(p for p in cwd.iterdir() if p.is_file() and p.suffix.lower() == ".pcbdoc")
    if boards:
        return boards, True
    raise ValueError(f"no .PrjPcb or .PcbDoc found in {cwd}")


def _boards_from_inputs(inputs: list[Path], doc_filter: str | None) -> list[tuple[Path, Path | None, Path]]:
    """Return list of (pcbdoc_path, project_path_or_None, config_anchor_path)."""
    found: list[tuple[Path, Path | None, Path]] = []
    seen: set[str] = set()
    for path in inputs:
        ext = path.suffix.lower()
        if ext == ".pcbdoc":
            resolved = path.resolve()
            key = os.path.normcase(str(resolved))
            if key in seen:
                continue
            seen.add(key)
            lookup = find_board_project(path)
            proj = lookup.projects[0] if lookup.projects else None
            found.append((path, proj, path))
        elif ext == ".prjpcb":
            prj = AltiumPrjPcb(path)
            prj_dir = path.parent
            for doc in prj.documents:
                doc_path_str = str(doc.get("path", "")) if isinstance(doc, dict) else ""
                if not doc_path_str.lower().endswith(".pcbdoc"):
                    continue
                candidate = (prj_dir / doc_path_str.replace("\\", "/")).resolve()
                key = os.path.normcase(str(candidate))
                if candidate.is_file() and key not in seen:
                    seen.add(key)
                    found.append((candidate, path, path))
        else:
            raise ValueError(f"unsupported input file: {path}")

    if doc_filter is not None:
        norm = doc_filter.replace("\\", "/").lower()
        selected = []
        for pcb, proj, anchor in found:
            rel = (
                os.path.relpath(pcb, proj.parent).replace("\\", "/").lower()
                if proj is not None
                else pcb.name.lower()
            )
            if norm in (rel, pcb.name.lower(), pcb.stem.lower()):
                selected.append((pcb, proj, anchor))
        if not selected:
            raise ValueError(f"--doc {doc_filter!r} matched no listed PcbDoc")
        return selected
    if not found:
        raise ValueError("no PcbDoc files found")
    return found


def _plan_destinations(
    boards: list[tuple[Path, Path | None, Path]],
    out_dir: Path,
    extension: str,
) -> list[_PlannedBoard]:
    stem_counts: dict[str, int] = {}
    for pcb, _, _ in boards:
        key = pcb.stem.lower()
        stem_counts[key] = stem_counts.get(key, 0) + 1
    planned: list[_PlannedBoard] = []
    for pcb, proj, _ in boards:
        if stem_counts[pcb.stem.lower()] > 1 and proj is not None:
            rel = Path(os.path.relpath(pcb, proj.parent)).with_suffix(f".{extension}")
            dest = out_dir / rel
        else:
            dest = out_dir / f"{pcb.stem}.{extension}"
        planned.append(_PlannedBoard(pcbdoc=pcb, project=proj, destination=dest, stem=pcb.stem))
    return planned


def _load_config(anchor: Path, explicit_config: str | None) -> tuple[dict[str, object], Path | None]:
    if explicit_config is not None:
        cfg_path = Path(explicit_config)
        if not cfg_path.is_file():
            raise ValueError(f"config file not found: {cfg_path}")
        raw = load_json_config(cfg_path)
        validated = msgspec.convert(raw, type=Board3DConfigInput)
        return dict(validated), cfg_path
    default_path = anchor.with_name("board-3d.jsonc")
    if default_path.is_file():
        raw = load_json_config(default_path)
        validated = msgspec.convert(raw, type=Board3DConfigInput)
        return dict(validated), default_path
    return {}, None


def _opt_bool(cfg: dict[str, object], key: str, default: bool) -> bool:
    val = cfg.get(key)
    return default if val is None else bool(val)


def _opt_str(cfg: dict[str, object], key: str, default: str) -> str:
    val = cfg.get(key)
    return default if val is None else str(val)


def _resolve_options(
    args: argparse.Namespace,
    config: dict[str, object],
    target: Literal["step", "glb"],
) -> Board3DExportOptions:
    mask_color_raw: str | None = getattr(args, "mask_color", None)
    if mask_color_raw is None and config.get("mask_color") is not None:
        mask_color_raw = str(config["mask_color"])
    mask_color = None
    if mask_color_raw is not None:
        if not (len(mask_color_raw) == 7 and mask_color_raw.startswith("#")):
            raise ValueError(f"invalid --mask-color {mask_color_raw!r}: expected #RRGGBB")
        try:
            int(mask_color_raw[1:], 16)
        except ValueError as exc:
            raise ValueError(f"invalid --mask-color {mask_color_raw!r}: expected #RRGGBB") from exc
        mask_color = parse_hex_color(mask_color_raw, (0.04, 0.34, 0.13))

    mask_opacity: float | None = getattr(args, "mask_opacity", None)
    if mask_opacity is None and config.get("mask_opacity") is not None:
        mask_opacity = float(config["mask_opacity"])  # type: ignore[arg-type]
    if mask_opacity is not None and not (0.0 <= mask_opacity <= 1.0):
        raise ValueError(f"invalid --mask-opacity {mask_opacity}: expected value in [0, 1]")

    default_inner = False
    inner_copper_cli = getattr(args, "inner_copper", None)
    inner_copper = (
        bool(inner_copper_cli)
        if inner_copper_cli is not None
        else _opt_bool(config, "inner_copper", default_inner)
    )
    default_designators = target == "glb"
    designators_cli = getattr(args, "designators", None)
    designators = (
        bool(designators_cli)
        if designators_cli is not None
        else _opt_bool(config, "designators", default_designators)
    )
    via_barrels_cli = getattr(args, "via_barrels", None)
    via_barrels = (
        bool(via_barrels_cli)
        if via_barrels_cli is not None
        else _opt_bool(config, "via_barrels", False)
    )
    drills_raw = getattr(args, "drills", None) or _opt_str(config, "drills", "cut")
    drills = cast(Literal["cut", "none"], drills_raw)

    artwork = BoardArtwork(
        outer_copper=not getattr(args, "no_outer_copper", False)
        and _opt_bool(config, "outer_copper", True),
        inner_copper=inner_copper,
        component_copper=not getattr(args, "no_component_copper", False)
        and _opt_bool(config, "component_copper", True),
        board_copper=not getattr(args, "no_board_copper", False)
        and _opt_bool(config, "board_copper", True),
        copper_polygons=not getattr(args, "no_copper_polygons", False)
        and _opt_bool(config, "copper_polygons", True),
        via_barrels=via_barrels,
        drills=drills,
        silkscreen=not getattr(args, "no_silkscreen", False)
        and _opt_bool(config, "silkscreen", True),
        designators=designators,
        footprint_graphics=not getattr(args, "no_footprint_graphics", False)
        and _opt_bool(config, "footprint_graphics", True),
        board_graphics=not getattr(args, "no_board_graphics", False)
        and _opt_bool(config, "board_graphics", True),
        mask_color=mask_color,
        mask_opacity=mask_opacity,
    )

    step_schema = cast(
        StepSchema,
        getattr(args, "step_schema", None) or _opt_str(config, "step_schema", "ap242"),
    )
    compression = cast(
        Literal["plain", "draco"],
        getattr(args, "compression", None) or _opt_str(config, "compression", "plain"),
    )
    surface_mode = cast(
        Literal["texture", "geometry"],
        getattr(args, "surface_mode", None) or _opt_str(config, "surface_mode", "texture"),
    )
    cfg_ppm = config.get("texture_pixels_per_mm")
    cfg_ppi = config.get("texture_ppi")
    if cfg_ppm is not None and cfg_ppi is not None:
        raise ValueError("board-3d config cannot set both texture_pixels_per_mm and texture_ppi")
    cli_ppm: float | None = getattr(args, "texture_ppm", None)
    cli_ppi: float | None = getattr(args, "texture_ppi", None)
    if cli_ppm is not None and cli_ppi is not None:
        raise ValueError("specify only one of --texture-ppm or --texture-ppi")
    if cli_ppm is not None:
        if not (1.0 <= cli_ppm <= 500.0):
            raise ValueError(f"invalid --texture-ppm {cli_ppm}: expected value in [1, 500]")
        texture_pixels_per_mm = float(cli_ppm)
    elif cli_ppi is not None:
        if not (25.0 <= cli_ppi <= 12700.0):
            raise ValueError(f"invalid --texture-ppi {cli_ppi}: expected value in [25, 12700]")
        texture_pixels_per_mm = float(cli_ppi) / 25.4
    elif cfg_ppm is not None:
        texture_pixels_per_mm = float(cfg_ppm)  # type: ignore[arg-type]
        if not (1.0 <= texture_pixels_per_mm <= 500.0):
            raise ValueError(
                f"invalid texture_pixels_per_mm {texture_pixels_per_mm}: expected value in [1, 500]"
            )
    elif cfg_ppi is not None:
        ppi_val = float(cfg_ppi)  # type: ignore[arg-type]
        if not (25.0 <= ppi_val <= 12700.0):
            raise ValueError(f"invalid texture_ppi {ppi_val}: expected value in [25, 12700]")
        texture_pixels_per_mm = ppi_val / 25.4
    else:
        texture_pixels_per_mm = 40.0

    cli_max_size: int | None = getattr(args, "texture_max_size", None)
    cfg_max_size = config.get("texture_max_size")
    if cli_max_size is not None:
        texture_max_size = int(cli_max_size)
    elif cfg_max_size is not None:
        texture_max_size = int(cfg_max_size)  # type: ignore[arg-type]
    else:
        texture_max_size = 4096
    if not (16 <= texture_max_size <= 8192):
        raise ValueError(f"invalid texture_max_size {texture_max_size}: expected integer in [16, 8192]")

    metadata = cast(
        Literal["minimal", "component"],
        getattr(args, "metadata", None) or _opt_str(config, "metadata", "component"),
    )

    cfg_excludes_raw = config.get("exclude_component_models")
    cfg_excludes: list[str] = (
        [str(item) for item in cfg_excludes_raw]
        if isinstance(cfg_excludes_raw, list)
        else []
    )
    cli_excludes = [str(item) for item in (getattr(args, "exclude_component_model", None) or ())]
    exclude_component_models = tuple(
        item.strip() for item in (*cfg_excludes, *cli_excludes) if item.strip()
    )

    html_viewer_cli = getattr(args, "html", None)
    html_viewer = (
        target == "glb"
        and (
            bool(html_viewer_cli)
            if html_viewer_cli is not None
            else _opt_bool(config, "html_viewer", False)
        )
    )

    return Board3DExportOptions(
        artwork=artwork,
        component_models=not getattr(args, "no_component_models", False)
        and _opt_bool(config, "component_models", True),
        exclude_component_models=exclude_component_models,
        board_models=not getattr(args, "no_board_models", False)
        and _opt_bool(config, "board_models", True),
        step_schema=step_schema,
        compression=compression,
        surface_mode=surface_mode,
        texture_pixels_per_mm=texture_pixels_per_mm,
        texture_max_size=texture_max_size,
        metadata=metadata,
        html_viewer=html_viewer,
    )


def _mode_summary(target: Literal["step", "glb"], opts: Board3DExportOptions) -> str:
    parts: list[str] = []
    if target == "step":
        parts.append(opts.step_schema.upper())
        if opts.artwork.inner_copper:
            parts.append("inner copper")
        if opts.artwork.designators:
            parts.append("designators")
    else:
        parts.append(f"GLB ({opts.compression}, {opts.surface_mode})")
        if opts.html_viewer:
            parts.append("html viewer")
    if opts.artwork.via_barrels:
        parts.append("via barrels")
    if opts.artwork.drills == "none":
        parts.append("no drills")
    if not opts.artwork.silkscreen:
        parts.append("no silkscreen")
    if not opts.component_models and not opts.board_models:
        parts.append("bare board")
    return " | ".join(parts)


def run_board_3d(args: argparse.Namespace) -> int:
    """Pure-Python entry point for `acr step` and `acr glb`."""
    target = cast(Literal["step", "glb"], args.command)
    quiet = bool(getattr(args, "quiet", False))
    no_color = bool(getattr(args, "no_color", False))
    ui = CruncherUI(no_color=no_color)
    cwd = Path.cwd()

    write_cfg = getattr(args, "write_config", None)
    if write_cfg is not None:
        cfg_out = Path(write_cfg)
        if not cfg_out.is_absolute():
            cfg_out = cwd / cfg_out
        cfg_out.parent.mkdir(parents=True, exist_ok=True)
        cfg_out.write_text(BOARD_3D_CONFIG_TEMPLATE, encoding="utf-8", newline="\n")
        if not quiet:
            ui.step_ok("Wrote board-3d config", target=str(cfg_out))
        return 0

    started = time.perf_counter()
    try:
        inputs, auto_detected = _discover_inputs(getattr(args, "file", None), cwd)
        raw_boards = _boards_from_inputs(inputs, getattr(args, "doc", None))
        config, cfg_path = _load_config(raw_boards[0][2], getattr(args, "config", None))
        opts = _resolve_options(args, config, target)
        default_dir = cwd / "output" / target
        out_dir = Path(args.output) if getattr(args, "output", None) else default_dir
        if not out_dir.is_absolute():
            out_dir = cwd / out_dir
        planned = _plan_destinations(raw_boards, out_dir, target)
    except Exception as exc:  # noqa: BLE001
        ui.step_err(f"acr {target}:", str(exc))
        return 1

    title = "Board STEP" if target == "step" else "Board GLB"
    if not quiet:
        rows: list[tuple[str, str]] = [
            ("Output", str(out_dir)),
            ("Mode", _mode_summary(target, opts)),
            ("Boards", str(len(planned))),
        ]
        if cfg_path is not None:
            rows.append(("Config", str(cfg_path)))
        ui.header(
            f"Altium Cruncher v{__version__}",
            title,
            rows=rows,
            auto_detected=str(inputs[0]) if auto_detected else None,
        )

    outcomes: list[BoardExportOutcome] = []
    total_warnings = 0
    for item in planned:
        t0 = time.perf_counter()
        try:
            if not quiet:
                with ui.spinner(f"Exporting {item.pcbdoc.name}...", log_when_plain=False) as spin:
                    doc = AltiumPcbDoc.from_file(item.pcbdoc)
                    view = (
                        doc.fab(project=str(item.project)).view()
                        if item.project is not None
                        else doc.fab().view()
                    )
                    spin.update(f"Writing {item.destination.name}...")
                    outcome = (
                        export_board_step(view, item.stem, item.destination, opts)
                        if target == "step"
                        else export_board_glb(view, item.stem, item.destination, opts)
                    )
            else:
                doc = AltiumPcbDoc.from_file(item.pcbdoc)
                view = (
                    doc.fab(project=str(item.project)).view()
                    if item.project is not None
                    else doc.fab().view()
                )
                outcome = (
                    export_board_step(view, item.stem, item.destination, opts)
                    if target == "step"
                    else export_board_glb(view, item.stem, item.destination, opts)
                )
        except Exception as exc:  # noqa: BLE001
            ui.step_err(item.pcbdoc.name, str(exc))
            return 1

        elapsed = time.perf_counter() - t0
        outcomes.append(outcome)
        total_warnings += len(outcome.warnings)
        if not quiet:
            detail_parts = [_format_size(outcome.byte_size)]
            if outcome.occurrence_count > 0:
                detail_parts.append(
                    f"{outcome.occurrence_count} parts ({outcome.unique_model_count} unique)"
                )
            else:
                detail_parts.append("bare board")
            if outcome.html_path is not None:
                detail_parts.append(f"+ {outcome.html_path.name}")
            badge = f"{len(outcome.warnings)} warnings" if outcome.warnings else ""
            ui.step_ok(
                item.pcbdoc.name,
                ", ".join(detail_parts),
                elapsed_s=elapsed,
                badge=badge,
                target=str(outcome.output_path),
            )
            for warn in outcome.warnings[:8]:
                ui.step_warn("warning", warn)
            if len(outcome.warnings) > 8:
                ui.step_warn("warning", f"... and {len(outcome.warnings) - 8} more")

    total_elapsed = time.perf_counter() - started
    if not quiet:
        total_bytes = sum(o.byte_size for o in outcomes)
        kv_rows = [
            ("Files", f"{len(outcomes)} ({_format_size(total_bytes)})"),
            ("Output", str(out_dir)),
        ]
        if total_warnings:
            kv_rows.append(("Warnings", str(total_warnings)))
        ui.summary_banner(
            title,
            "complete" if total_warnings == 0 else "complete with warnings",
            elapsed_s=total_elapsed,
            ok=(total_warnings == 0),
            kv_rows=kv_rows,
        )
    return 0
