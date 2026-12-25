"""Ordered command registration; aliases and nested actions belong to each parser.

Review-only EasyEDA modules intentionally do not appear here. Version is supplied
by the root parser. Imports are deferred until parser construction.
"""

from __future__ import annotations

import argparse
from importlib import import_module

COMMAND_MODULES = (
    "bom",
    "clean",
    "compile",
    "design",
    "drc",
    "easyeda_import",
    "extract",
    "fab",
    "gerbz",
    "glb",
    "inspect",
    "installs",
    "ipc2581",
    "jlc",
    "json_dump",
    "launch",
    "libraries",
    "mate",
    "mco",
    "megamaid",
    "merge",
    "notes",
    "odbpp",
    "outjob",
    "pcb_layer_step",
    "pcb_svg",
    "pcbdoc",
    "pcblib",
    "pnp",
    "prjpcb",
    "profiles",
    "refactor",
    "sch_ir",
    "sch_svg",
    "schdoc",
    "schlib",
    "split",
    "step",
    "svg",
    "timing",
    "toon",
    "variants",
    "vdoc",
)


def register_commands(subparsers: argparse._SubParsersAction) -> None:
    """Register each public command exactly once, in established help order."""
    for name in COMMAND_MODULES:
        module = import_module(f"altium_cruncher.altium_cruncher_cmd_{name}")
        module.register_parser(subparsers)
