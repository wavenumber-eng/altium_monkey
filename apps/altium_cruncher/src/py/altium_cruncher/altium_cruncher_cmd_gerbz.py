"""Write Gerber and NC drill outputs only, sharing `fab.jsonc`."""

from __future__ import annotations

import argparse

from altium_cruncher.altium_cruncher_cmd_fab import (
    add_common_fab_arguments,
    run_fab_command,
)


def cmd_gerbz(args: argparse.Namespace) -> int:
    """Handle the gerbz subcommand (Gerbers + NC drill only)."""
    return run_fab_command(
        args,
        force_gerbers=True,
        force_drill=not bool(getattr(args, "no_drill", False)),
        force_ipc2581=False,
        force_odbpp=False,
        command_title="Gerbers",
    )


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "gerbz",
        help="write Gerber and NC drill files only (uses fab.jsonc)",
        description=(
            "Write each board's Gerber and NC drill files into <output>/gerbers/ "
            "using the fonts, gerbers, nc_drill, and virtual_layers sections of "
            "fab.jsonc (other outputs like IPC-2581 and ODB++ are skipped)."
        ),
        epilog=(
            "Examples:\n"
            "  altium-cruncher gerbz board.PcbDoc\n"
            "  altium-cruncher gerbz project.PrjPcb -o build/gerbers --no-drill\n"
            "  altium-cruncher gerbz board.PcbDoc --x1 --altium-reference"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_common_fab_arguments(parser)
    parser.add_argument(
        "--x1",
        action="store_true",
        help="write plain Gerber (X1), without Gerber X2 attributes",
    )
    parser.add_argument(
        "--no-drill",
        action="store_true",
        help="skip NC drill output for this run",
    )
    parser.add_argument(
        "--altium-reference",
        action="store_true",
        help="enable Altium's full reference OutJob Gerber plot set (pad masters, drill films, mechanical 1..32)",
    )
    parser.set_defaults(handler=cmd_gerbz)
    return parser


__all__ = ["cmd_gerbz", "register_parser"]
