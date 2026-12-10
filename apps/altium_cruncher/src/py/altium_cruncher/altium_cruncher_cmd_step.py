"""Export a project-bound PCB assembly to STEP in pure Python via Geometer."""

from __future__ import annotations

import argparse

from altium_cruncher._board_3d_cli import add_board_options, run_board_3d


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "step",
        help="Export a populated PCB to STEP.",
        description="Export a populated PCB to STEP (default directory ./output/step).",
        epilog=(
            "Examples:\n"
            "  acr step\n"
            "  acr step --inner-copper --designators\n"
            "  acr step product.PrjPcb --doc board.PcbDoc --step-schema ap214"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_board_options(parser, "./output/step")
    parser.add_argument(
        "--inner-copper",
        dest="inner_copper",
        action="store_true",
        default=None,
        help="Include internal copper layers (omitted by default in STEP).",
    )
    parser.add_argument(
        "--no-inner-copper",
        dest="inner_copper",
        action="store_false",
        default=argparse.SUPPRESS,
        help="Omit internal copper without changing board thickness (default).",
    )
    parser.add_argument(
        "--step-schema",
        choices=("ap214", "ap242"),
        help="STEP application protocol (default ap242).",
    )
    parser.set_defaults(handler=run_board_3d)
    return parser
