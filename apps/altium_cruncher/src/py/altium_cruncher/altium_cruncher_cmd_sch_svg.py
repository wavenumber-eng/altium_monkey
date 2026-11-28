"""sch-svg command for altium_cruncher."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from pathlib import Path
import time

from altium_cruncher._cruncher_console import CruncherUI
from altium_cruncher.altium_cruncher_common import (
    _resolve_output_dir,
    find_prjpcb_in_cwd,
)
from altium_cruncher.schematic_svg_c0 import write_schematic_svg_c0_bundle


def cmd_sch_svg(args: argparse.Namespace) -> int:
    """
    Handle sch-svg subcommand - generate SVG from SchDoc/PrjPcb/SchLib files.
    """
    ui = CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    input_file, auto_detected = _resolve_sch_svg_input(args.file, ui=ui)
    if input_file is None:
        return 1
    output_dir = _resolve_output_dir(args.output, "sch-svg")
    suffix = input_file.suffix.lower()

    if suffix in {".schdoc", ".prjpcb"}:
        return write_schematic_svg_c0_bundle(
            input_file, output_dir, ui=ui, auto_detected=auto_detected
        )
    if suffix == ".schlib":
        return _write_schlib_svgs(input_file, output_dir, ui=ui)
    ui.step_err(f"Unsupported file type: {suffix}")
    ui.step_info("Supported schematic SVG types:", ".SchDoc, .PrjPcb, .SchLib")
    return 1


def _resolve_sch_svg_input(
    raw_file: str | None, *, ui: CruncherUI
) -> tuple[Path | None, str | None]:
    if raw_file:
        input_file = Path(raw_file).resolve()
        if input_file.exists():
            return input_file, None
        ui.step_err("File not found:", str(input_file))
        return None, None
    input_file = find_prjpcb_in_cwd()
    if input_file:
        return input_file, input_file.name
    ui.step_err("No file specified and no .PrjPcb found in current directory")
    ui.step_info(
        "Usage:",
        "altium-cruncher sch-svg [file.SchDoc | project.PrjPcb | library.SchLib]",
    )
    return None, None


def _write_schlib_svgs(
    input_file: Path, output_dir: Path, *, ui: CruncherUI
) -> int:
    from altium_monkey.altium_schlib import AltiumSchLib

    started = time.perf_counter()
    ui.header(
        "Schematic SVG",
        input_file.name,
        rows=(("Input", str(input_file)), ("Output", str(output_dir))),
    )
    try:
        t_load = time.perf_counter()
        with ui.spinner(f"Loading SchLib {input_file.name}..."):
            schlib = AltiumSchLib(input_file)
        ui.step_ok(
            "Loaded SchLib",
            f"{len(schlib.symbols)} symbol(s)",
            elapsed_s=time.perf_counter() - t_load,
        )
        t_render = time.perf_counter()
        with ui.spinner(f"Rendering {len(schlib.symbols)} symbol(s)..."):
            svg_dict = schlib.to_svg(output_dir=output_dir)
        render_s = time.perf_counter() - t_render
        if svg_dict:
            ui.section("Symbols", f"({len(svg_dict)} symbol(s))")
        total_svgs = _log_schlib_svg_outputs(svg_dict, ui=ui)
        ui.summary_banner(
            "Schematic SVG",
            "complete",
            elapsed_s=time.perf_counter() - started,
            ok=True,
            kv_rows=(
                ("Output", str(output_dir)),
                ("Symbols", f"{len(schlib.symbols)} symbol(s) ({render_s:.1f}s)"),
                ("Result", f"Successfully generated {total_svgs} SVG file(s)"),
            ),
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        ui.step_err("Error processing SchLib:", str(exc))
        return 1


def _log_schlib_svg_outputs(
    svg_dict: Mapping[str, object], *, ui: CruncherUI
) -> int:
    total_svgs = 0
    for symbol_name, parts in svg_dict.items():
        if not isinstance(parts, dict):
            continue
        for part_id in parts:
            total_svgs += 1
            suffix = f"_part{part_id}" if len(parts) > 1 else ""
            ui.step_ok(symbol_name, target=f"{symbol_name}{suffix}.svg")
    return total_svgs


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    sch_svg_parser = subparsers.add_parser(
        "sch-svg",
        help="generate schematic SVG from Altium SchDoc/PrjPcb/SchLib",
        description=(
            "Generate SVG files from Altium SchDoc, PrjPcb, or SchLib inputs. "
            "SchDoc and PrjPcb inputs write one SVG and one drawing-diagnostics "
            "file per compiled page directly in the output directory, using "
            "the compiled page's source and room/channel name, plus "
            "compilation.json, schematic_svg_report.json and "
            "schematic_svg_manifest.json (altium_cruncher.schematic_svg_manifest.c0). "
            "A page that cannot be drawn is an unavailable row with its "
            "diagnostics; it never stops the run. Exit 0 when the bundle is written."
        ),
        epilog="Examples:\n"
        "  altium-cruncher sch-svg schematic.SchDoc\n"
        "  altium-cruncher sch-svg project.PrjPcb\n"
        "  altium-cruncher sch-svg library.SchLib\n"
        "  altium-cruncher sch-svg                             # Auto-detect PrjPcb in CWD\n"
        "  altium-cruncher sch-svg project.PrjPcb -o output_dir/",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sch_svg_parser.add_argument(
        "file",
        nargs="?",
        help="SchDoc, PrjPcb, or SchLib file (optional if PrjPcb in CWD)",
    )
    sch_svg_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output directory (default: ./output/sch-svg)",
    )
    sch_svg_parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors and spinners in console output",
    )
    sch_svg_parser.set_defaults(handler=cmd_sch_svg)
    return sch_svg_parser
