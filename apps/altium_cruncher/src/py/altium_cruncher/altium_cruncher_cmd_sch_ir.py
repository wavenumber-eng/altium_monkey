"""sch-ir command for altium_cruncher."""

import argparse
import logging
from pathlib import Path

from altium_cruncher.altium_cruncher_common import (
    _resolve_output_dir,
    find_prjpcb_in_cwd,
)

from .schematic_diagnostics import (
    log_current_font_resolution_diagnostics as log_current_font_resolution_diagnostics,
)

log = logging.getLogger(__name__)


def _find_prjpcb_in_dir(input_dir: Path) -> Path | None:
    prjpcb_files = sorted(
        [
            path
            for path in input_dir.iterdir()
            if path.is_file() and path.suffix.lower() == ".prjpcb"
        ],
        key=lambda path: path.name.lower(),
    )
    if len(prjpcb_files) == 1:
        input_file = prjpcb_files[0].resolve()
        log.info("Auto-detected project: %s", input_file.name)
        return input_file
    if not prjpcb_files:
        log.error("No .PrjPcb found in directory: %s", input_dir)
        return None
    log.error("Multiple .PrjPcb files found in directory: %s", input_dir)
    for prjpcb_file in prjpcb_files:
        log.info("  %s", prjpcb_file.name)
    return None


def _resolve_input_file(args: argparse.Namespace) -> Path | None:
    if args.file:
        input_file = Path(args.file).resolve()
        if not input_file.exists():
            log.error("File not found: %s", input_file)
            return None
        if input_file.is_dir():
            return _find_prjpcb_in_dir(input_file)
        return input_file

    input_file = find_prjpcb_in_cwd()
    if not input_file:
        log.error("No file specified and no .PrjPcb found in current directory")
        log.info(
            "Usage: altium-cruncher sch-ir [file.SchDoc | project.PrjPcb | project-folder]"
        )
        return None
    log.info("Auto-detected project: %s", input_file.name)
    return input_file


def _schdoc_inputs_for_file(
    input_file: Path,
) -> tuple[list[Path], dict[str, str]] | None:
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    suffix = input_file.suffix.lower()
    if suffix == ".schdoc":
        return [input_file], {}
    if suffix != ".prjpcb":
        log.error("Unsupported file type: %s", suffix)
        log.info("Supported schematic IR types: .SchDoc, .PrjPcb")
        return None

    project = AltiumPrjPcb(input_file)
    schdoc_files = project.get_schdoc_paths()
    project_parameters = dict(project.parameters)
    current_variant = project.get_current_variant()
    if current_variant:
        project_parameters["VariantName"] = current_variant
    if not schdoc_files:
        log.error("No SchDoc files found in project: %s", input_file)
        return None
    log.info("Found %s SchDoc file(s) in project", len(schdoc_files))
    return schdoc_files, project_parameters


def cmd_sch_ir(args: argparse.Namespace) -> int:
    """
    Handle sch-ir subcommand - export Paint IR JSON from SchDoc/PrjPcb files.
    """
    from altium_monkey.altium_schdoc import AltiumSchDoc
    from altium_monkey.sch_paint_ir import SchPaintView

    input_file = _resolve_input_file(args)
    if input_file is None:
        return 1

    resolved_inputs = _schdoc_inputs_for_file(input_file)
    if resolved_inputs is None:
        return 1
    schdoc_files, project_parameters = resolved_inputs
    output_dir = _resolve_output_dir(args.output, "sch-ir")

    success_count = 0
    for schdoc_path in schdoc_files:
        output_file = output_dir / f"{schdoc_path.stem}.paint-ir.json"
        log.info("Processing: %s", schdoc_path.name)
        try:
            schdoc = AltiumSchDoc(schdoc_path)
            document = schdoc.to_paint_ir(
                project_parameters=project_parameters,
                view=SchPaintView.editor(),
            )
            log_current_font_resolution_diagnostics()
            document.write_json(output_file)
            log.info("  -> %s", output_file.name)
            success_count += 1
        except Exception as exc:
            log.error("Error processing %s: %s", schdoc_path.name, exc)

    if success_count == len(schdoc_files):
        log.info("Successfully generated %s Paint IR JSON file(s)", success_count)
        return 0

    log.warning(
        "Generated %s/%s Paint IR JSON file(s)", success_count, len(schdoc_files)
    )
    return 1


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    sch_ir_parser = subparsers.add_parser(
        "sch-ir",
        help="export schematic Paint IR JSON from Altium SchDoc/PrjPcb",
        description=(
            "Export schematic Paint IR JSON from Altium SchDoc, PrjPcb, "
            "or project-directory inputs."
        ),
        epilog=(
            "Examples:\n"
            "  altium-cruncher sch-ir schematic.SchDoc\n"
            "  altium-cruncher sch-ir project.PrjPcb\n"
            "  altium-cruncher sch-ir ./project-dir\n"
            "  altium-cruncher sch-ir                    # Auto-detect PrjPcb in CWD\n"
            "  altium-cruncher sch-ir project.PrjPcb -o output_dir/"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sch_ir_parser.add_argument(
        "file",
        nargs="?",
        help="SchDoc, PrjPcb, or project directory (optional if PrjPcb in CWD)",
    )
    sch_ir_parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output directory (default: ./output/sch-ir)",
    )
    sch_ir_parser.set_defaults(handler=cmd_sch_ir)
    return sch_ir_parser
