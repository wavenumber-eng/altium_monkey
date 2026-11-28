"""Shared current-directory and immediate-child project discovery."""

from pathlib import Path


def discover_project(cwd: Path) -> Path:
    projects = [
        path
        for path in cwd.iterdir()
        if path.is_file() and path.suffix.casefold() in {".prjpcb", ".prjmbd"}
    ]
    if not projects:
        projects = [
            path
            for folder in cwd.iterdir()
            if folder.is_dir() and not folder.is_symlink() and not folder.is_junction()
            for path in folder.iterdir()
            if path.is_file() and path.suffix.casefold() in {".prjpcb", ".prjmbd"}
        ]
        systems = [path for path in projects if path.suffix.casefold() == ".prjmbd"]
        if systems:
            projects = systems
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
