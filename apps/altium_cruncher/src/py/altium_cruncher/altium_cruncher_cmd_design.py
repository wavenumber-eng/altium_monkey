"""Design/System review command (``acr dr``) for altium_cruncher."""

import argparse
import logging
from pathlib import Path

from ._design_review_pcb_graphics import PcbReviewOptions
from .design_review_bundle import DesignReviewOptions, write_design_review_bundle_d0
from .project_discovery import discover_project

log = logging.getLogger(__name__)


def cmd_design(args: argparse.Namespace) -> int:
    auto_detected: str | None = None
    try:
        source = Path(args.file) if args.file else discover_project(Path.cwd())
        if source.suffix.casefold() not in {".schdoc", ".prjpcb", ".prjmbd"}:
            raise ValueError("dr accepts .SchDoc, .PrjPcb or .PrjMbd input")
        if not args.file:
            auto_detected = str(source.relative_to(Path.cwd()))
    except (OSError, ValueError) as error:
        log.error("Review input: %s", error)
        return 2
    output = (
        args.output
        if args.output is not None
        else Path.cwd() / "output" / "design_review"
    )
    try:
        write_design_review_bundle_d0(
            source,
            output,
            options=DesignReviewOptions(
                pcb=PcbReviewOptions(
                    config=args.config,
                    pcbdoc=args.pcbdoc,
                    pcb_views=args.pcb_views,
                    pcb_layers=args.pcb_layers,
                    pcb_svg_scale=args.pcb_svg_scale,
                    pcb_clean_output=args.pcb_clean_output,
                    pcb_export=args.pcb_export,
                ),
                variant=args.variant,
                include_source_docs=bool(args.include_source_docs),
                no_color=bool(getattr(args, "no_color", False)),
                auto_detected_label=auto_detected,
            ),
        )
    except (OSError, ValueError) as error:
        log.error(
            "Design review failed: %s", error, exc_info=log.isEnabledFor(logging.DEBUG)
        )
        return 1
    return 0


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "design",
        aliases=["design-review", "dr"],
        help="generate an agent-ready Design or System review bundle",
        description=(
            "Generate a clean design review bundle from an Altium .SchDoc, .PrjPcb, or .PrjMbd. "
            "Produces review_summary.json, bom.csv, consolidated notes.json, compilation.json, "
            "schematic SVGs named after the Altium .SchDoc files with SVG-space layout.json "
            "bounding-box indexes, and PCB artifacts (pnp.csv, board_summary.json, "
            "routing_context.json, and fast black-and-white copper-layer SVG plots with board "
            "outline, cutouts, drills, and slots). For 3D assembly views, low-level Paint IR, or "
            "raw document dumps, use `acr pcb-svg`, `acr toon`, `acr sch-ir`, or `acr json-dump` "
            "(or pass --include-source-docs)."
        ),
        epilog=(
            "Omit INPUT to auto-discover a project in the current directory or immediate "
            "child directories. Re-running in the same output directory preserves unrelated files."
        ),
    )
    parser.add_argument(
        "file",
        nargs="?",
        metavar="INPUT",
        help="SchDoc, PrjPcb or PrjMbd; discover a project when omitted",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="bundle directory (default: ./output/design_review)",
    )
    parser.add_argument(
        "--variant",
        help="assembly variant name to apply to BOM, PnP, and PCB overlays",
    )
    parser.add_argument(
        "--include-source-docs",
        action="store_true",
        help="also export raw parsed schematic JSONs under source_documents/",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="existing PCB SVG JSONC config; auto-discover beside each child project",
    )
    parser.add_argument(
        "--doc", "--pcbdoc", dest="pcbdoc", help="select a prepared PCB member"
    )
    parser.add_argument(
        "--views",
        "--pcb-views",
        dest="pcb_views",
        help="configured view names, layers, all or none",
    )
    parser.add_argument(
        "--layers",
        "--pcb-layers",
        dest="pcb_layers",
        help="physical layer selectors for layer outputs",
    )
    parser.add_argument(
        "--scale", dest="pcb_svg_scale", type=float, help="PCB SVG display scale"
    )
    parser.add_argument(
        "--clean-output",
        "--pcb-clean-output",
        dest="pcb_clean_output",
        action="store_true",
        help="reserved PCB compatibility option; DR preserves predecessors",
    )
    parser.add_argument(
        "--export",
        "--pcb-export",
        dest="pcb_export",
        choices=("board", "layers", "bundle", "outline"),
        default="board",
        help="reserved PCB compatibility option",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors and spinners in console output",
    )
    parser.set_defaults(handler=cmd_design)
    return parser
