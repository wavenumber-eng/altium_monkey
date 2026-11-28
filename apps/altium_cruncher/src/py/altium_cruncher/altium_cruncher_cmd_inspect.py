"""Read-only project and connectivity inspection in the terminal."""

from __future__ import annotations

import argparse
from pathlib import Path

from .altium_cruncher_cmd_refactor import cmd_refactor


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "inspect",
        help="[experimental] inspect projects, nets and system endpoints without edits",
    )
    parser.set_defaults(
        handler=cmd_refactor,
        format="csv",
        proposal=None,
        rename_map=None,
        field_map=None,
        source_selection=None,
        system_endpoint=None,
        system_net=None,
        rename_interfaces=False,
        apply=False,
        list_projects=False,
        list_nets=False,
        list_system_endpoints=False,
        list_system_nets=False,
    )
    actions = parser.add_subparsers(dest="inspection", required=True)
    for name, flag, help_text in (
        ("projects", "list_projects", "List board projects and discovery status"),
        ("nets", "list_nets", "List compiled board nets and pin counts"),
        (
            "connectors",
            "list_system_endpoints",
            "Show connector pairs and pin/net mappings",
        ),
        ("system-endpoints", "list_system_endpoints", "List connector pin bindings"),
        ("system-nets", "list_system_nets", "List system net memberships and names"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument(
            "project",
            type=Path,
            nargs="?",
            help="PrjPcb or PrjMbd (auto-detected in the current directory when omitted)",
        )
        action.add_argument(
            "-o",
            "--output",
            type=Path,
            help="Also export CSV reports to a fresh directory",
        )
        action.set_defaults(**{flag: True})
        if name in {"connectors", "system-endpoints", "system-nets"}:
            action.add_argument(
                "--view",
                action="store_true",
                help="Open the lightweight system naming matrix in a browser",
            )
            action.add_argument(
                "--no-open",
                action="store_true",
                help="Write --view HTML without opening a browser",
            )
    return parser
