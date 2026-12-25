"""Small standalone naming matrix over the existing system-net inventory."""

from __future__ import annotations

from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
import webbrowser

from .system_refactor_analysis import write_system_net_inventory
from .inspection_display import connector_warnings
from .system_net_matrix import inventory_rows, read_system_net_matrix


def _matrix_body_rows(
    columns: dict[str, str],
    groups: dict[str, dict[str, list[str]]],
    aliases: dict[str, list[str]],
) -> str:
    body: list[str] = []
    for net_id, members in groups.items():
        all_names = {name for names in members.values() for name in names}
        different = len(all_names) > 1
        cells = [", ".join(aliases.get(net_id, [])) or "(no system name)"]
        cells.extend(", ".join(members.get(instance, [])) or "—" for instance in columns)
        cells.append("Names differ" if different else "")
        body.append(
            f'<tr data-different="{str(different).lower()}">'
            + "".join(f"<td>{escape(cell)}</td>" for cell in cells)
            + "</tr>"
        )
    return "".join(body)


def _warnings_section_html(inventory: Path) -> str:
    endpoint_keys = {
        row["terminal_source_key"]
        for row in inventory_rows(inventory / "endpoints.csv")
        if not (row["status"] == "exact" and row["net_id"])
    }
    warnings = "".join(
        f"<li><strong>{escape(label)}</strong>: {count} pins — {escape(reason.replace('_', ' '))}</li>"
        for label, reason, count in connector_warnings(inventory)
    )
    other = [
        row["issue"]
        for row in inventory_rows(inventory / "issues.csv")
        if not any(row["issue"].startswith(key + ":") for key in endpoint_keys)
    ]
    if other:
        warnings += (
            f"<li><details><summary>Other diagnostics ({len(other)})</summary><ul>"
            + "".join(f"<li>{escape(issue)}</li>" for issue in other)
            + "</ul></details></li>"
        )
    if not warnings:
        return ""
    return f'<section class="warnings"><h2>Connections needing review</h2><ul>{warnings}</ul></section>'


def _html(inventory: Path, project: Path) -> str:
    columns, groups, aliases = read_system_net_matrix(inventory)
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    replacements = {
        "<!-- PROJECT -->": escape(project.name),
        "<!-- SUMMARY -->": f"{len(columns)} board instances · {len(groups)} system nets",
        "<!-- HEADERS -->": "".join(
            f"<th>{escape(label)}</th>"
            for label in ["System / other names", *columns.values(), "Review"]
        ),
        "<!-- ROWS -->": _matrix_body_rows(columns, groups, aliases),
        "<!-- WARNINGS -->": _warnings_section_html(inventory),
    }
    for marker, replacement in replacements.items():
        template = template.replace(marker, replacement, 1)
    return template


def write_system_view(
    project: Path, output: Path | None, *, open_browser: bool = True
) -> Path:
    if project.suffix.casefold() != ".prjmbd":
        raise ValueError("The system naming matrix requires a PrjMbd")
    if output is not None:
        write_system_net_inventory(project, output)
        html = _html(output, project)
        destination = output / "system-view.html"
    else:
        with TemporaryDirectory(prefix="altium-cruncher-matrix-") as folder:
            inventory = Path(folder) / "inventory"
            write_system_net_inventory(project, inventory)
            html = _html(inventory, project)
        destination = Path.cwd() / "output" / "inspect" / "system-view.html"
        destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(html, encoding="utf-8")
    destination = destination.resolve()
    print(f"System view: {destination}")
    if open_browser:
        webbrowser.open(destination.as_uri())
    return destination
