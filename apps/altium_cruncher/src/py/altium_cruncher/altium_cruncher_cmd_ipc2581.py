"""Write IPC-2581B (.cvg) packages only, sharing `fab.jsonc`."""

from __future__ import annotations

import argparse
from typing import Literal, cast

from altium_cruncher.altium_cruncher_cmd_fab import (
    add_common_fab_arguments,
    run_fab_command,
)
from altium_cruncher.altium_cruncher_fab_config import Ipc2581Settings


def _resolve_ipc2581_document_layers(
    raw_docs: list[object] | None,
) -> tuple[str, ...] | None:
    if raw_docs is None:
        return ()
    if len(raw_docs) == 1 and str(raw_docs[0]).strip().lower() == "all":
        return None
    return tuple(str(item) for item in raw_docs)


def _resolve_ipc2581_virtual_layers(
    no_virtual_layers: bool,
    raw_virtual: list[object] | None,
) -> tuple[bool, tuple[str, ...]]:
    if no_virtual_layers:
        return False, ()
    if raw_virtual is not None:
        return False, tuple(str(item) for item in raw_virtual)
    return True, ()


def _build_ipc2581_override(args: argparse.Namespace) -> Ipc2581Settings | None:
    no_bom = bool(getattr(args, "no_bom", False))
    no_populate = bool(getattr(args, "no_populate", False))
    raw_docs = getattr(args, "document_layers", None)
    merge_net_ties = bool(getattr(args, "merge_net_ties", False))
    edge_cutouts = getattr(args, "edge_cutouts", None)
    no_virtual_layers = bool(getattr(args, "no_virtual_layers", False))
    raw_virtual = getattr(args, "virtual_layers", None)
    has_override = any(
        (
            no_bom,
            no_populate,
            raw_docs is not None,
            merge_net_ties,
            bool(edge_cutouts),
            no_virtual_layers,
            raw_virtual is not None,
        )
    )
    if not has_override:
        return None
    include_virtual, explicit_virtual = _resolve_ipc2581_virtual_layers(
        no_virtual_layers, raw_virtual
    )
    return Ipc2581Settings(
        bom=not no_bom,
        populate=not no_populate,
        document_layers=_resolve_ipc2581_document_layers(raw_docs),
        merge_net_ties=merge_net_ties,
        edge_cutouts=cast(Literal["fold", "drop"], edge_cutouts or "fold"),
        include_virtual_layers=include_virtual,
        virtual_layers=explicit_virtual,
    )


def cmd_ipc2581(args: argparse.Namespace) -> int:
    """Handle the ipc2581 subcommand (IPC-2581B .cvg only)."""
    return run_fab_command(
        args,
        force_gerbers=False,
        force_drill=False,
        force_ipc2581=True,
        force_odbpp=False,
        ipc2581_override=_build_ipc2581_override(args),
        command_title="IPC-2581B",
    )


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "ipc2581",
        help="write IPC-2581B (.cvg) fabrication package only (uses fab.jsonc)",
        description=(
            "Write each board's IPC-2581B (.cvg) package into <output>/ipc2581/ "
            "using the fonts and ipc2581 sections of fab.jsonc."
        ),
        epilog=(
            "Examples:\n"
            "  altium-cruncher ipc2581 board.PcbDoc\n"
            "  altium-cruncher ipc2581 project.PrjPcb -o build/fab --document-layers all\n"
            "  altium-cruncher ipc2581 board.PcbDoc --no-bom"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_common_fab_arguments(parser)
    parser.add_argument(
        "--no-bom",
        action="store_true",
        help="omit <Bom>/<Avl> tables from the IPC-2581 package",
    )
    parser.add_argument(
        "--no-populate",
        action="store_true",
        help="omit fitted/DNP population status in <Bom>",
    )
    parser.add_argument(
        "--document-layers",
        action="append",
        metavar="KEY",
        help="document layer key to include (repeatable, or 'all' for every non-empty document layer)",
    )
    parser.add_argument(
        "--merge-net-ties",
        action="store_true",
        help="merge net-tie nets as one net",
    )
    parser.add_argument(
        "--edge-cutouts",
        choices=("fold", "drop"),
        help="how to handle cutouts touching the board edge (default: fold)",
    )
    parser.add_argument(
        "--virtual-layers",
        action="append",
        metavar="KEY",
        help="explicit virtual layer key to include in IPC-2581 (repeatable; overrides enabled virtual_layers.*)",
    )
    parser.add_argument(
        "--no-virtual-layers",
        action="store_true",
        help="omit virtual layers (CUTOUTS, PIN1_*, DIODES_*, ASSEMBLY_*) from the IPC-2581 package",
    )
    parser.set_defaults(handler=cmd_ipc2581)
    return parser


__all__ = ["cmd_ipc2581", "register_parser"]
