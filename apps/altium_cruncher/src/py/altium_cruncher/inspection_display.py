"""Human-readable connector mappings and system net memberships."""

from __future__ import annotations

import csv
from pathlib import Path

from rich import box
from rich.console import Console
from rich.table import Table


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _connector_label(row: dict[str, str]) -> str:
    board = Path(row["project"]).stem if row["project"] else "System"
    module = row["module_designator"]
    connector = (
        row["connector_designator"] or row["port_designator"] or "Unnamed connector"
    )
    return f"{module} / {board}.{connector}" if module else f"{board}.{connector}"


def connector_warnings(output: Path) -> list[tuple[str, str, int]]:
    """Collapse per-pin failures using actual module and connector source keys."""
    groups: dict[tuple[str, str, str], tuple[str, str, int]] = {}
    for row in _rows(output / "endpoints.csv"):
        if row["status"] == "exact" and row["net_id"]:
            continue
        if row["status"] == "not_applicable" and row["system_net_id"]:
            continue
        reason = row["reason"] or "compiled net unavailable"
        key = (row["module_source_key"], row["connector_source_key"], reason)
        previous = groups.get(key)
        label = _connector_label(row)
        groups[key] = (label, reason, previous[2] + 1 if previous else 1)
    return list(groups.values())


def print_system_issues(output: Path, *, exported: bool) -> None:
    table = Table(box=box.ASCII, title="Connections needing review")
    for label in ("Board / connector", "Pins", "Issue"):
        table.add_column(label, overflow="fold")
    for label, reason, count in connector_warnings(output):
        table.add_row(label, str(count), reason.replace("_", " "))
    console = Console(markup=False, highlight=False)
    if table.row_count:
        console.print(table)

    issue_count = len(_rows(output / "issues.csv"))
    console.print(f"{issue_count} diagnostic messages recorded.")
    if exported:
        print(f"Full details: {output / 'issues.csv'}")
    else:
        print("Use -o report-folder to export the complete diagnostic details.")


def _group_connector_links(
    output: Path, by_key: dict[str, dict[str, str]]
) -> tuple[dict[tuple[str, ...], list[dict[str, str]]], set[str]]:
    groups: dict[tuple[str, ...], list[dict[str, str]]] = {}
    mapped: set[str] = set()
    for link in _rows(output / "links.csv"):
        first = by_key.get(link["first_terminal_source_key"])
        second = by_key.get(link["second_terminal_source_key"])
        if first is None or second is None:
            continue
        key = (
            link["link_group_source_key"],
            first["module_source_key"],
            first["connector_source_key"],
            second["module_source_key"],
            second["connector_source_key"],
        )
        groups.setdefault(key, []).append(link)
        mapped.update((first["terminal_source_key"], second["terminal_source_key"]))
    return groups, mapped


def _print_connector_group(
    console: Console,
    links: list[dict[str, str]],
    by_key: dict[str, dict[str, str]],
) -> None:
    first = by_key[links[0]["first_terminal_source_key"]]
    second = by_key[links[0]["second_terminal_source_key"]]
    table = Table(
        box=box.ASCII,
        title=f"{_connector_label(first)} <-> {_connector_label(second)}",
    )
    for label in ("Pin A", "Net A", "Pin B", "Net B", "System name", "Origin", "Binding"):
        table.add_column(label, overflow="fold")
    for link in links:
        left = by_key[link["first_terminal_source_key"]]
        right = by_key[link["second_terminal_source_key"]]
        status = (
            left["status"]
            if left["status"] == right["status"]
            else f"{left['status']}/{right['status']}"
        )
        table.add_row(
            left["pin_number"],
            left["net_name"] or "(unresolved)",
            right["pin_number"],
            right["net_name"] or "(unresolved)",
            link["name"],
            link["name_origin"],
            status,
        )
    console.print(table)


def _print_unlinked_connectors(
    console: Console, endpoints: list[dict[str, str]], mapped: set[str]
) -> None:
    unlinked: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in endpoints:
        if row["terminal_source_key"] not in mapped:
            unlinked.setdefault(
                (row["module_source_key"], row["connector_source_key"]), []
            ).append(row)
    for rows in unlinked.values():
        table = Table(
            box=box.ASCII, title=f"{_connector_label(rows[0])} (no recorded link)"
        )
        for label in ("Pin", "Net", "Snapshot", "Binding"):
            table.add_column(label, overflow="fold")
        for row in rows:
            table.add_row(
                row["pin_number"], row["net_name"], row["snapshot_name"], row["status"]
            )
        console.print(table)


def print_connectors(output: Path) -> None:
    endpoints = _rows(output / "endpoints.csv")
    by_key = {row["terminal_source_key"]: row for row in endpoints}
    groups, mapped = _group_connector_links(output, by_key)
    console = Console(markup=False, highlight=False)
    console.print(f"Connector links ({len(groups)} groups)")
    for links in groups.values():
        _print_connector_group(console, links, by_key)
    _print_unlinked_connectors(console, endpoints, mapped)


def _print_system_net_partition(
    console: Console,
    net_names: list[str],
    members: list[dict[str, str]],
) -> None:
    title = "System names: " + ", ".join(net_names) if net_names else "Unnamed system partition"
    table = Table(box=box.ASCII, title=title)
    for label in ("Instance", "Board", "Child net", "Pins"):
        table.add_column(label, overflow="fold")
    for row in members:
        table.add_row(
            row["module_designator"] or "(unlabeled)",
            Path(row["project"]).stem,
            row["net_name"],
            row["terminal_count"],
        )
    console.print(table)


def _print_endpoint_mapping_summary(console: Console, output: Path) -> None:
    endpoints = _rows(output / "endpoints.csv")
    intermediaries = {
        row["terminal_source_key"]
        for row in endpoints
        if row["status"] == "not_applicable" and row["system_net_id"]
    }
    boards = [row for row in endpoints if row["terminal_source_key"] not in intermediaries]
    exact = sum(row["status"] == "exact" and bool(row["net_id"]) for row in boards)
    console.print(
        f"Endpoint pins mapped to child nets: {exact} / {len(boards)} "
        f"({len(boards) - exact} unavailable)"
    )
    if intermediaries:
        console.print(f"System intermediary pins: {len(intermediaries)}")


def print_system_nets(output: Path) -> None:
    groups: dict[str, list[dict[str, str]]] = {}
    for row in _rows(output / "system-nets.csv"):
        groups.setdefault(row["system_net_id"], []).append(row)
    names: dict[str, list[str]] = {}
    for row in _rows(output / "aliases.csv"):
        aliases = names.setdefault(row["system_net_id"], [])
        if row["name"] and row["name"] not in aliases:
            aliases.append(row["name"])
    console = Console(markup=False, highlight=False)
    console.print(f"System nets ({len(groups)} partitions)")
    for key, members in groups.items():
        _print_system_net_partition(console, names.get(key, []), members)
    _print_endpoint_mapping_summary(console, output)
