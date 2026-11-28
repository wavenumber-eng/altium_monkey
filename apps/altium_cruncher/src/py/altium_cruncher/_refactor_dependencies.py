"""Exact unchanged declared dependencies for isolated project staging."""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
from collections.abc import Iterable

from altium_monkey.altium_prjpcb import AltiumPrjPcb


def declared_dependency_path(project: Path, authored: str) -> Path:
    supplied = Path(authored.replace("\\", "/"))
    if supplied.is_absolute() or PureWindowsPath(authored).drive or supplied.anchor:
        raise ValueError("Dependency references must be relative and relocatable")
    lexical = Path(os.path.abspath(project.parent / supplied))
    existing = lexical
    while not existing.exists():
        if existing.parent == existing:
            raise ValueError("Dependency has no existing ancestor")
        existing = existing.parent
    if os.path.normcase(str(existing)) != os.path.normcase(str(existing.resolve())):
        raise ValueError("Aliased dependency paths are not qualified for staging")
    if lexical.exists() and not lexical.is_file():
        raise ValueError("Declared dependency is not a file")
    return lexical.resolve() if lexical.exists() else lexical


def declared_project_paths(project: Path) -> tuple[Path, ...]:
    """Read Document sections through the existing workspace project INI reader."""
    model = AltiumPrjPcb(project)
    paths = {project.resolve()}
    for section in model.config.sections():
        if not section.casefold().startswith("document"):
            continue
        authored = model.config.get(section, "DocumentPath", fallback="")
        if not authored:
            continue
        path = declared_dependency_path(project, authored)
        if path.suffix.casefold() in {".prjmbd", ".prjhar"}:
            raise ValueError("Nested project dependencies are not qualified")
        paths.add(path)
    return tuple(sorted(paths))


def common_staging_root(paths: Iterable[Path]) -> Path:
    return Path(os.path.commonpath([str(path.parent) for path in paths]))


def project_relative_path(path: Path, project: Path) -> Path:
    return Path(os.path.relpath(path, project.parent))
