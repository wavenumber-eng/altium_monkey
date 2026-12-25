"""Shared current-directory and immediate-child project discovery."""

from pathlib import Path


_PROJECT_SUFFIXES = frozenset({".prjpcb", ".prjmbd"})


def _projects_in_folder(folder: Path) -> list[Path]:
    return [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.casefold() in _PROJECT_SUFFIXES
    ]


def _projects_in_child_folders(cwd: Path) -> list[Path]:
    projects = [
        path
        for folder in cwd.iterdir()
        if folder.is_dir() and not folder.is_symlink() and not folder.is_junction()
        for path in _projects_in_folder(folder)
    ]
    systems = [path for path in projects if path.suffix.casefold() == ".prjmbd"]
    return systems or projects


def discover_project(cwd: Path) -> Path:
    projects = _projects_in_folder(cwd) or _projects_in_child_folders(cwd)
    if not projects:
        raise ValueError(
            "No .PrjPcb or .PrjMbd found in the current directory or its immediate child directories; pass a project explicitly"
        )
    if len(projects) > 1:
        choices = sorted(str(path.relative_to(cwd)) for path in projects)
        raise ValueError(
            "Multiple projects found; pass one explicitly: " + ", ".join(choices)
        )
    return projects[0]
