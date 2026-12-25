"""Human naming matrix from the exact, long-form system inventory."""

from __future__ import annotations

import csv
from pathlib import Path


def inventory_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _disambiguate_column_labels(columns: dict[str, str]) -> dict[str, str]:
    ordered = dict(sorted(columns.items(), key=lambda pair: (pair[1], pair[0])))
    used: set[str] = set()
    for instance, label in ordered.items():
        candidate, suffix = label, 2
        while candidate in used:
            candidate = f"{label} [{suffix}]"
            suffix += 1
        ordered[instance] = candidate
        used.add(candidate)
    return ordered


def _read_aliases_map(inventory: Path) -> dict[str, list[str]]:
    aliases: dict[str, list[str]] = {}
    for row in inventory_rows(inventory / "aliases.csv"):
        names = aliases.setdefault(row["system_net_id"], [])
        if row["name"] and row["name"] not in names:
            names.append(row["name"])
    return aliases


def read_system_net_matrix(
    inventory: Path,
) -> tuple[dict[str, str], dict[str, dict[str, list[str]]], dict[str, list[str]]]:
    columns: dict[str, str] = {}
    groups: dict[str, dict[str, list[str]]] = {}
    for row in inventory_rows(inventory / "system-nets.csv"):
        if (
            not row["system_net_id"]
            or not row["instance_id"]
            or int(row["terminal_count"]) < 0
        ):
            raise ValueError("Invalid system net inventory row")
        columns[row["instance_id"]] = (
            f"{row['module_designator'] or '(unlabeled)'} / {Path(row['project']).stem}"
        )
        names = groups.setdefault(row["system_net_id"], {}).setdefault(
            row["instance_id"], []
        )
        if row["net_name"] and row["net_name"] not in names:
            names.append(row["net_name"])
    return _disambiguate_column_labels(columns), groups, _read_aliases_map(inventory)


def write_system_net_matrix(inventory: Path) -> Path:
    """Export a review draft, not an executable rename instruction."""
    columns, groups, aliases = read_system_net_matrix(inventory)
    destination = inventory / "system-net-matrix.csv"
    with destination.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "system_net_id",
                "system_names",
                *columns.values(),
                "review",
                "proposed_name",
                "notes",
            ]
        )
        for net_id, members in groups.items():
            names = {name for values in members.values() for name in values}
            writer.writerow(
                [
                    net_id,
                    "\n".join(aliases.get(net_id, [])),
                    *("\n".join(members.get(instance, [])) for instance in columns),
                    "Names differ" if len(names) > 1 else "",
                    "",
                    "",
                ]
            )
    return destination
