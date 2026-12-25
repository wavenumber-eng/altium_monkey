"""Discover projects and apply reviewed project-scoped schematic naming refactors."""

from __future__ import annotations

import argparse
import csv
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

import msgspec
from altium_monkey.sch_compiled_design.generated import models as dto
from rich import box
from rich.console import Console
from rich.table import Table

from ._cruncher_console import CruncherUI
from .altium_cruncher_common import _default_output_dir
from .inspection_display import print_connectors, print_system_nets, print_system_issues
from .schematic_refactor import (
    apply_schematic_refactor,
    preview_schematic_refactor,
    write_schematic_refactor_preview,
    write_schematic_net_inventory,
)
from .refactor_projects import write_schematic_project_inventory
from .system_refactor_analysis import (
    write_system_refactor_analysis,
    write_system_net_inventory,
)
from .schematic_refactor_batch import (
    _ProjectSetPreview,
    apply_schematic_project_set,
    preview_schematic_project_set,
    write_schematic_project_set_preview,
)
from .refactor_review import write_naming_review, _read_review_json
from .refactor_proposal import preview_rename_proposal
from .project_discovery import discover_project as _discover_project

log = logging.getLogger(__name__)


def _is_stdout_inventory_request(args: argparse.Namespace) -> bool:
    if (
        args.output is not None
        or args.format != "csv"
        or args.proposal is not None
        or args.source_selection is not None
    ):
        return False
    return bool(
        args.list_projects
        or args.list_nets
        or args.list_system_endpoints
        or args.list_system_nets
    )


def _is_inventory_request(args: argparse.Namespace) -> bool:
    return any(
        (
            args.list_system_endpoints,
            args.list_system_nets,
            args.system_endpoint,
            args.system_net,
            args.list_projects,
            args.list_nets,
        )
    )


def _dispatch_refactor(args: argparse.Namespace) -> int:
    if args.project is None:
        args.project = _discover_project(Path.cwd())
        log.info("Auto-detected project: %s", args.project.relative_to(Path.cwd()))
    if getattr(args, "view", False):
        from .inspection_view import write_system_view

        write_system_view(args.project, args.output, open_browser=not args.no_open)
        return 0
    if getattr(args, "no_open", False):
        raise ValueError("--no-open requires --view")
    if _is_stdout_inventory_request(args):
        with TemporaryDirectory(prefix="altium-cruncher-inspection-") as folder:
            args.output = Path(folder) / "report"
            return _list_inventory(args, export=False)
    if args.output is None:
        args.output = _default_output_dir("refactor")
    return _dispatch_refactor_with_output(args)


def _dispatch_refactor_with_output(args: argparse.Namespace) -> int:
    if args.proposal is not None:
        return _json_proposal(args)
    if args.format == "json":
        return _json_review(args)
    if args.source_selection is not None:
        raise ValueError("--source-selection requires --format json")
    if _is_inventory_request(args):
        return _list_inventory(args, export=True)
    if args.rename_map is None:
        raise ValueError("--rename-map is required for preview/apply")
    if args.project.suffix.casefold() == ".prjmbd":
        return _project_set(args)
    return _single_project(args)


def cmd_refactor(args: argparse.Namespace) -> int:
    cmd_name = "inspect" if getattr(args, "inspection", None) else "refactor"
    ui = CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    ui.step_warn(
        "Experimental command:",
        f"'acr {cmd_name}' is experimental and subject to change.",
    )
    try:
        return _dispatch_refactor(args)
    except (ValueError, OSError, msgspec.DecodeError) as error:
        operation = (
            "Inspection" if getattr(args, "inspection", None) else "Schematic refactor"
        )
        log.error("%s failed: %s", operation, error)
        return 1
    except KeyboardInterrupt:
        log.info("Cancelled")
        return 130


def _list_inventory(args: argparse.Namespace, *, export: bool) -> int:
    if (
        args.list_system_endpoints
        or args.list_system_nets
        or args.system_endpoint
        or args.system_net
    ):
        return _system_analysis(args, export=export)
    if args.list_projects:
        return _list_projects(args, export=export)
    return _list_nets(args, export=export)


def _print_inventory(
    path: Path, title: str, columns: tuple[tuple[str, str], ...]
) -> None:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    table = Table(box=box.ASCII, title=f"{title} ({len(rows)})")
    for label, _ in columns:
        table.add_column(label, overflow="fold")
    for row in rows:
        table.add_row(
            *(
                Path(row[key]).stem if key == "project" else row[key]
                for _, key in columns
            )
        )
    Console(markup=False, highlight=False).print(table)


def _has_any_flag(args: argparse.Namespace, names: tuple[str, ...]) -> bool:
    return any(bool(getattr(args, name, None)) for name in names)


def _json_review(args: argparse.Namespace) -> int:
    if _has_any_flag(
        args,
        (
            "rename_map",
            "field_map",
            "apply",
            "rename_interfaces",
            "list_projects",
            "list_nets",
            "list_system_endpoints",
            "list_system_nets",
            "system_endpoint",
        ),
    ):
        raise ValueError(
            "JSON review accepts a root net or typed source selection, without CSV inventory or apply arguments"
        )
    source = None
    if args.source_selection is not None:
        source = msgspec.convert(
            _read_review_json(args.source_selection), type=dto.SourceOccurrence
        )
    path = write_naming_review(
        args.project, args.output, net_id=args.system_net, source_selection=source
    )
    print(f"Naming review: {path}")
    print(f"Undecided proposal: {args.output / 'proposal.json'}")
    return 0


def _json_proposal(args: argparse.Namespace) -> int:
    if args.format != "csv" or _has_any_flag(
        args,
        (
            "rename_map",
            "field_map",
            "rename_interfaces",
            "list_projects",
            "list_nets",
            "list_system_endpoints",
            "list_system_nets",
            "system_endpoint",
            "system_net",
            "source_selection",
        ),
    ):
        raise ValueError(
            "JSON proposal execution cannot be combined with CSV intent or analysis options"
        )
    preview = preview_rename_proposal(args.project, args.proposal)
    if args.apply:
        staged = (
            apply_schematic_project_set(preview, args.output)
            if isinstance(preview, _ProjectSetPreview)
            else apply_schematic_refactor(preview, args.output)
        )
        print(f"Verified staged project: {staged}")
        return 0
    if args.output.exists():
        raise FileExistsError("Preview output must be a fresh directory")
    args.output.mkdir(parents=True)
    if isinstance(preview, _ProjectSetPreview):
        write_schematic_project_set_preview(preview, args.output / "preview.csv")
    else:
        write_schematic_refactor_preview(preview, args.output / "preview.csv")
    print(f"Preview: {args.output / 'preview.csv'}")
    for issue in preview.issues:
        print(f"Review required: {issue}")
    return 1 if preview.issues else 0


def _single_project(args: argparse.Namespace) -> int:
    preview = preview_schematic_refactor(
        args.project,
        args.rename_map,
        rename_interfaces=args.rename_interfaces,
        field_map=args.field_map,
    )
    if args.apply:
        project = apply_schematic_refactor(preview, args.output)
        print(f"Verified staged project: {project}")
        return 0
    if args.output.exists():
        raise FileExistsError("Preview output must be a fresh directory")
    args.output.mkdir(parents=True)
    write_schematic_refactor_preview(preview, args.output / "preview.csv")
    print(f"Preview: {args.output / 'preview.csv'}")
    for issue in preview.issues:
        print(f"Review required: {issue}")
    return 1 if preview.issues else 0


def _system_analysis(args: argparse.Namespace, *, export: bool = True) -> int:
    if _has_any_flag(
        args,
        (
            "list_projects",
            "list_nets",
            "rename_map",
            "field_map",
            "apply",
            "rename_interfaces",
        ),
    ):
        raise ValueError(
            "System analysis does not take inventory or rename/apply arguments"
        )
    ready = _write_system_report(args)
    if args.list_system_nets:
        print_system_nets(args.output)
    elif args.list_system_endpoints:
        print_connectors(args.output)
    if export:
        print(f"System analysis: {args.output}")
        if args.list_system_nets:
            print(f"Naming matrix: {args.output / 'system-net-matrix.csv'}")
    if not ready:
        print_system_issues(args.output, exported=export)
    return 0 if ready else 1


def _write_system_report(args: argparse.Namespace) -> bool:
    if args.list_system_nets:
        return write_system_net_inventory(args.project, args.output)
    return write_system_refactor_analysis(
        args.project,
        args.output,
        endpoint_key=args.system_endpoint,
        system_net_id=args.system_net,
    )


def _list_nets(args: argparse.Namespace, *, export: bool = True) -> int:
    if (
        args.rename_map is not None
        or args.field_map is not None
        or args.apply
        or args.rename_interfaces
    ):
        raise ValueError("--list-nets does not take rename/apply arguments")
    if args.output.exists():
        raise FileExistsError("Net inventory output must be a fresh directory")
    args.output.mkdir(parents=True)
    write_schematic_net_inventory(args.project, args.output / "nets.csv")
    _print_inventory(
        args.output / "nets.csv",
        "Board nets",
        (
            ("Board", "project"),
            ("Net", "net_name"),
            ("Pins", "terminal_count"),
        ),
    )
    if export:
        print(f"Net inventory: {args.output / 'nets.csv'}")
    return 0


def _list_projects(args: argparse.Namespace, *, export: bool = True) -> int:
    if (
        args.list_nets
        or args.rename_map is not None
        or args.field_map is not None
        or args.apply
        or args.rename_interfaces
    ):
        raise ValueError(
            "--list-projects does not take net inventory or rename/apply arguments"
        )
    if args.output.exists():
        raise FileExistsError("Project inventory output must be a fresh directory")
    args.output.mkdir(parents=True)
    ready = write_schematic_project_inventory(
        args.project, args.output / "projects.csv"
    )
    table = Table(box=box.ASCII, title="Board projects")
    table.add_column("Board")
    table.add_column("Declared project", overflow="fold")
    table.add_column("Status")
    statuses = {
        "declared_path": "Found",
        "nearby_stem": "Review candidate",
        "ambiguous": "Ambiguous",
        "unresolved": "Not found",
    }
    with (args.output / "projects.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            table.add_row(
                row["board"],
                row["authored_path"],
                statuses[row["resolution"]],
            )
    Console(markup=False, highlight=False).print(table)
    if export:
        print(f"Project inventory: {args.output / 'projects.csv'}")
    return 0 if ready else 1


def _project_set(args: argparse.Namespace) -> int:
    preview = preview_schematic_project_set(
        args.project,
        args.rename_map,
        rename_interfaces=args.rename_interfaces,
        field_map=args.field_map,
    )
    if args.apply:
        staged = apply_schematic_project_set(preview, args.output)
        print(f"Verified staged project set: {staged}")
        return 0
    if args.output.exists():
        raise FileExistsError("Preview output must be a fresh directory")
    args.output.mkdir(parents=True)
    write_schematic_project_set_preview(preview, args.output / "preview.csv")
    print(f"Preview: {args.output / 'preview.csv'}")
    for issue in preview.issues:
        print(f"Review required: {issue}")
    return 1 if preview.issues else 0


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "refactor",
        help="[experimental] preview or stage a verified schematic name refactor",
    )
    parser.add_argument(
        "project",
        type=Path,
        nargs="?",
        help="PrjPcb or PrjMbd (auto-detected in the current directory when omitted)",
    )
    parser.add_argument(
        "--format",
        choices=("csv", "json"),
        default="csv",
        help="Read-only report format; JSON also accepts a detached compiled-view JSON input",
    )
    parser.add_argument(
        "--proposal",
        type=Path,
        help="Explicit reviewed rename-proposal JSON for preview/apply; excludes CSV intent",
    )
    parser.add_argument(
        "--rename-map",
        type=Path,
        help="CSV: old_netname,new_netname or legacy_net,proposed_net; optional project,board,net_id",
    )
    parser.add_argument(
        "--list-projects",
        action="store_true",
        help="Discover PrjMbd board projects and write CSV-relative project paths",
    )
    parser.add_argument(
        "--list-nets",
        action="store_true",
        help="Write existing Design-local net IDs and names for scoped selection",
    )
    system = parser.add_mutually_exclusive_group()
    system.add_argument(
        "--source-selection",
        type=Path,
        help="Typed Monkey SourceOccurrence JSON to trace in --format json mode",
    )
    system.add_argument(
        "--list-system-nets",
        action="store_true",
        help="Report all canonical System partitions and repeated/internal child-net memberships",
    )
    system.add_argument(
        "--list-system-endpoints",
        action="store_true",
        help="Report exact and unresolved PrjMbd connector endpoint evidence",
    )
    system.add_argument(
        "--system-endpoint",
        help="MBS terminal source key to trace through a prepared System net",
    )
    system.add_argument(
        "--system-net",
        help="Prepared canonical System net ID to trace to all board contributors",
    )
    parser.add_argument(
        "--rename-interfaces",
        action="store_true",
        help="Also propose matching port and sheet-entry Names; differing names require explicit field decisions",
    )
    parser.add_argument(
        "--field-map",
        type=Path,
        help="Reviewed preview CSV; blank new_value retains the authored name",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Export directory for lists; fresh preview/apply directory (default: ./output/refactor)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute staged MCO and verify names/connectivity",
    )
    parser.set_defaults(handler=cmd_refactor)
    return parser
