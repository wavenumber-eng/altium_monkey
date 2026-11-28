"""Rerunnable publication limited to the current DR operation's exact paths."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path, PureWindowsPath
import stat
from tempfile import NamedTemporaryFile

REPORT = "design_review_report.json"
OWNED_FILES = ("design_review_manifest.json", "compilation.json", "README.md", REPORT)


def portable_output_path(value: str) -> tuple[str, ...]:
    """Validate bundle paths independently of native CAD source path spellings."""
    if not value or "\\" in value or PureWindowsPath(value).drive:
        raise ValueError("bundle output paths must be nonempty portable relative paths")
    parts = tuple(value.split("/"))
    if any(
        not part
        or part in {".", ".."}
        or part.endswith((".", " "))
        or any(character in '<>:"|?*\x00' for character in part)
        for part in parts
    ):
        raise ValueError("bundle output path has an unsafe or nonportable segment")
    return parts


def _entry(path: Path) -> os.stat_result | None:
    try:
        result = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(result.st_mode) or getattr(result, "st_file_attributes", 0) & 0x400:
        raise OSError(f"bundle paths cannot traverse links or reparse points: {path}")
    return result


def _directory_chain(path: Path, *, create: bool = False) -> None:
    for item in (*reversed(path.parents), path):
        observed = _entry(item)
        if observed is None and create:
            item.mkdir(exist_ok=True)
            observed = _entry(item)
        if observed is None or not stat.S_ISDIR(observed.st_mode):
            raise OSError(
                f"bundle directory is unavailable or has a file conflict: {item}"
            )


def check_bundle_file(root: Path, relative: str) -> Path:
    parts = portable_output_path(relative)
    path = root.joinpath(*parts)
    _directory_chain(path.parent)
    observed = _entry(path)
    if observed is not None and not stat.S_ISREG(observed.st_mode):
        raise OSError(f"bundle output is not a regular file: {path}")
    return path


def prepare_output_root(directory: Path) -> Path:
    """Preflight every owned destination before replacing any owned contents."""
    root = Path(os.path.abspath(directory))
    _directory_chain(root, create=True)
    preflight_bundle_destinations(root, OWNED_FILES)
    return root


def preflight_bundle_destinations(root: Path, allowed_paths: Collection[str]) -> None:
    """Check the whole computed allowlist before replacing any data products."""
    identities: set[tuple[int, int]] = set()
    names: set[str] = set()
    for relative in allowed_paths:
        parts = portable_output_path(relative)
        if relative.casefold() in names:
            raise ValueError("owned bundle destination names alias each other")
        names.add(relative.casefold())
        _directory_chain(root.joinpath(*parts).parent, create=True)
        path = check_bundle_file(root, relative)
        observed = _entry(path)
        if observed is None:
            continue
        identity = observed.st_dev, observed.st_ino
        if identity in identities:
            raise ValueError("owned bundle destinations alias the same file")
        identities.add(identity)


def replace_bundle_file(
    root: Path,
    relative: str,
    data: bytes,
    *,
    allowed_paths: Collection[str] = OWNED_FILES,
) -> None:
    """Stage, synchronize and replace one file; clean only our own staging file."""
    if relative not in allowed_paths:
        raise ValueError("DR publication can replace only its exact planned paths")
    destination = check_bundle_file(root, relative)
    staged: Path | None = None
    try:
        with NamedTemporaryFile(
            prefix=f".{destination.name}.",
            suffix=".tmp",
            dir=destination.parent,
            delete=False,
        ) as stream:
            staged = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        check_bundle_file(root, relative)
        os.replace(staged, destination)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
