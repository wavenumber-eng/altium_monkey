"""Project discovery and project-scoped CSV selection for schematic refactoring."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import os
from pathlib import Path, PureWindowsPath
from typing import Sequence

from altium_monkey.altium_prjmbd import AltiumPrjMbd, PrjMbdMember


@dataclass(frozen=True, slots=True)
class _ProjectCandidate:
    authored_path: str
    project: Path | None
    resolution: str


def _stem(value: str) -> str:
    name = PureWindowsPath(value).name
    return (name[:-7] if name.casefold().endswith(".prjpcb") else name).casefold()


def _nearby_projects(folder: Path) -> tuple[Path, ...]:
    roots = {folder.resolve(), folder.parent.resolve(), folder.parent.parent.resolve()}
    files: set[Path] = set()
    for root in sorted(roots):
        if not root.is_dir():
            continue
        folders = [
            root,
            *(
                path
                for path in root.iterdir()
                if path.is_dir() and not path.is_symlink()
            ),
        ]
        for candidate_folder in folders:
            files.update(
                path.resolve()
                for path in candidate_folder.iterdir()
                if path.is_file() and path.suffix.casefold() == ".prjpcb"
            )
    return tuple(sorted(files))


def _unique_project(paths: Sequence[Path], value: str) -> Path:
    key = _stem(value)
    matches = [
        path
        for path in paths
        if key in {path.stem.casefold(), path.parent.name.casefold()}
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Board/project label must resolve exactly one project: {value}"
        )
    return matches[0]


def _discover_project_candidates(source: Path) -> tuple[_ProjectCandidate, ...]:
    source = source.resolve()
    if source.suffix.casefold() == ".prjpcb":
        if not source.is_file():
            raise FileNotFoundError(source)
        return (_ProjectCandidate(str(source), source, "declared_path"),)
    if source.suffix.casefold() != ".prjmbd":
        raise ValueError("Project discovery requires a PrjPcb or PrjMbd")
    project = AltiumPrjMbd.from_file(source)
    nearby: tuple[Path, ...] | None = None
    result: list[_ProjectCandidate] = []
    for member in project.board_project_members:
        if not member.altium_visible:
            continue
        if member.exists and member.resolved_path is not None:
            result.append(
                _ProjectCandidate(
                    member.authored_path,
                    member.resolved_path.resolve(),
                    "declared_path",
                )
            )
            continue
        if nearby is None:
            nearby = _nearby_projects(source.parent)
        result.append(_nearby_member_candidate(member, nearby))
    if not result:
        raise ValueError("Project has no visible board-project members")
    return tuple(result)


def _nearby_member_candidate(
    member: PrjMbdMember, nearby: Sequence[Path]
) -> _ProjectCandidate:
    matches = [
        path for path in nearby if path.stem.casefold() == _stem(member.authored_path)
    ]
    if len(matches) == 1:
        return _ProjectCandidate(member.authored_path, matches[0], "nearby_stem")
    return _ProjectCandidate(
        member.authored_path, None, "ambiguous" if matches else "unresolved"
    )


def _resolved_projects(source: Path) -> tuple[Path, ...]:
    candidates = _discover_project_candidates(source)
    if any(row.project is None for row in candidates):
        raise ValueError("Project discovery has unresolved or ambiguous members")
    return tuple(
        dict.fromkeys(row.project for row in candidates if row.project is not None)
    )


def write_schematic_project_inventory(source: Path, path: Path) -> bool:
    """Write declared/candidate child paths; project values are CSV-relative.

    Discovery never compiles or edits projects. Returns true only when every
    declared path exists; nearby stem matches remain review candidates.
    """
    candidates = _discover_project_candidates(source)
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=("board", "project", "authored_path", "resolution")
        )
        writer.writeheader()
        for row in candidates:
            writer.writerow(
                {
                    "board": row.project.stem
                    if row.project is not None
                    else _stem(row.authored_path),
                    "project": _csv_project_path(row.project, path.parent)
                    if row.project
                    else "",
                    "authored_path": row.authored_path,
                    "resolution": row.resolution,
                }
            )
    return all(row.resolution == "declared_path" for row in candidates)


def _csv_project_path(project: Path, folder: Path) -> str:
    try:
        return Path(os.path.relpath(project, folder)).as_posix()
    except ValueError:
        return project.as_posix()


def _read_project_csv(path: Path) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        header = reader.fieldnames
        if not header:
            raise ValueError("CSV requires headers")
        if len(set(header)) != len(header):
            raise ValueError("Duplicate CSV headers are not permitted")
        rows = list(reader)
    if not rows or any(
        None in row or any(value is None for value in row.values()) for row in rows
    ):
        raise ValueError("CSV must contain complete rows")
    return tuple(header), rows


def _csv_source_path(value: str, csv_path: Path) -> Path:
    authored = PureWindowsPath(value)
    path = Path(value.replace("\\", "/"))
    if (authored.drive and not authored.root) or (
        authored.root and not authored.drive and not path.is_absolute()
    ):
        raise ValueError("Project CSV paths must be absolute or relative to the CSV")
    return (path if path.is_absolute() else csv_path.parent / path).resolve()


def _project_from_path(
    value: str, csv_path: Path, projects: Sequence[Path] | None
) -> Path:
    target = _csv_source_path(value, csv_path)
    if projects is not None:
        matches = [
            project
            for project in projects
            if str(project).casefold() == str(target).casefold()
        ]
        if len(matches) != 1:
            raise ValueError(f"CSV project is not one discovered project: {value}")
        return matches[0]
    if not target.is_file() or target.suffix.casefold() != ".prjpcb":
        raise ValueError(f"CSV project path does not identify a PrjPcb: {value}")
    return target


def _row_project(
    row: dict[str, str], csv_path: Path, project: Path, projects: Sequence[Path] | None
) -> Path:
    if row.get("project"):
        if (
            projects is None
            and str(_csv_source_path(row["project"], csv_path)).casefold()
            == str(project).casefold()
        ):
            return project
        return _project_from_path(row["project"], csv_path, projects)
    if row.get("board"):
        return _unique_project(
            projects if projects is not None else _nearby_projects(project.parent),
            row["board"],
        )
    if projects is not None and len(projects) != 1:
        raise ValueError("Multi-project CSV rows require project or board")
    return project


def _scoped_rows(
    path: Path, project: Path, projects: Sequence[Path] | None = None
) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    header, rows = _read_project_csv(path)
    selected = [
        row for row in rows if _row_project(row, path, project, projects) == project
    ]
    return header, selected


def _rename_rows(
    path: Path, project: Path, projects: Sequence[Path] | None = None
) -> list[dict[str, str]]:
    header, rows = _scoped_rows(path, project, projects)
    canonical = {"old_netname", "new_netname"}.issubset(header)
    david = {"legacy_net", "proposed_net"}.issubset(header)
    if not canonical and not david:
        raise ValueError(
            "CSV requires columns: old_netname, new_netname (or legacy_net, proposed_net)"
        )
    result: list[dict[str, str]] = []
    for row in rows:
        if (
            canonical
            and david
            and (row["old_netname"], row["new_netname"])
            != (row["legacy_net"], row["proposed_net"])
        ):
            raise ValueError("Conflicting CSV rename column pairs")
        result.append(
            {
                **row,
                "old_netname": row["old_netname"] if canonical else row["legacy_net"],
                "new_netname": row["new_netname"] if canonical else row["proposed_net"],
            }
        )
    return result
