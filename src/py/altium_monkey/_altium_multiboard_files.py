"""File-system lookups for multi-board member, source, and board-file paths.

This is the only multi-board module that looks at the file system. A path is
checked with one stat, files only, like Altium's ``File.Exists``. Windows file
identity ignores case, so on any other host a miss is retried one component at
a time ignoring case: exactly one match is used, several are ambiguous.
Windows drive and UNC paths are checked only on Windows; elsewhere they cannot
name a file. Child project files are read only for their ``[Design]`` identity
keys and are never opened as projects.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path
from typing import Protocol

from ._altium_multiboard_ini import decode_project_file, scan_ini_text
from ._altium_multiboard_paths import (
    MemberPathForm,
    resolve_relative_member,
    windows_absolute_path,
)
from ._logical_source_identity import _logical_source_identity_key

WINDOWS_HOST = os.name == "nt"


class PrjMbdFileMatch(StrEnum):
    """How a member, module source, or board file path was found on disk."""

    EXACT = "exact"
    CASE_INSENSITIVE = "case_insensitive"
    CASE_AMBIGUOUS = "case_ambiguous"
    NOT_FOUND = "not_found"


FOUND = frozenset({PrjMbdFileMatch.EXACT, PrjMbdFileMatch.CASE_INSENSITIVE})


class EntryKind(Enum):
    FILE = "file"
    DIRECTORY = "directory"
    OTHER = "other"


class HostTree(Protocol):
    """The two file-system questions the lookup asks."""

    def kind(self, path: Path) -> EntryKind | None:
        """Kind of the entry at ``path`` after links, or None when absent."""
        ...

    def names(self, folder: Path) -> tuple[str, ...]:
        """Entry names of ``folder``; empty when it cannot be listed."""
        ...


class _LocalTree:
    def kind(self, path: Path) -> EntryKind | None:
        try:
            mode = os.stat(path).st_mode
        except (OSError, ValueError):
            return None
        if stat.S_ISREG(mode):
            return EntryKind.FILE
        return EntryKind.DIRECTORY if stat.S_ISDIR(mode) else EntryKind.OTHER

    def names(self, folder: Path) -> tuple[str, ...]:
        try:
            return tuple(os.listdir(folder))
        except (OSError, ValueError):
            return ()


LOCAL_TREE: HostTree = _LocalTree()


@dataclass(frozen=True)
class FileLookup:
    """Where a path was found and how.

    Attributes:
        path: The path on disk (with its on-disk case after a case-insensitive
            match), or the requested path when nothing was found; None for a
            Windows path on another host.
        match: How the path was found.
    """

    path: Path | None
    match: PrjMbdFileMatch

    @property
    def exists(self) -> bool:
        return self.match in FOUND


def _folded_matches(
    tree: HostTree, folder: Path, name: str, want: EntryKind
) -> list[str]:
    key = _logical_source_identity_key(name)
    return [
        candidate
        for candidate in tree.names(folder)
        if candidate != name
        and _logical_source_identity_key(candidate) == key
        and tree.kind(folder / candidate) is want
    ]


def _walk_ignoring_case(path: Path, tree: HostTree) -> FileLookup:
    parts = path.parts[1:] if path.anchor else path.parts
    current = Path(path.anchor)
    for position, part in enumerate(parts):
        last = position == len(parts) - 1
        want = EntryKind.FILE if last else EntryKind.DIRECTORY
        if tree.kind(current / part) is want:
            current = current / part
            continue
        matches = _folded_matches(tree, current, part, want)
        if len(matches) != 1:
            ambiguous = PrjMbdFileMatch.CASE_AMBIGUOUS
            return FileLookup(path, ambiguous if matches else PrjMbdFileMatch.NOT_FOUND)
        current = current / matches[0]
    return FileLookup(current, PrjMbdFileMatch.CASE_INSENSITIVE)


def locate(
    path: Path, *, tree: HostTree | None = None, windows_host: bool | None = None
) -> FileLookup:
    """Find the file at ``path``, ignoring case off Windows.

    An exact name wins over a name that differs only in case. ``tree`` and
    ``windows_host`` default to the running host.
    """
    host = LOCAL_TREE if tree is None else tree
    if host.kind(path) is EntryKind.FILE:
        return FileLookup(path, PrjMbdFileMatch.EXACT)
    if WINDOWS_HOST if windows_host is None else windows_host:
        return FileLookup(path, PrjMbdFileMatch.NOT_FOUND)
    return _walk_ignoring_case(path, host)


def locate_authored(
    form: MemberPathForm, normalized: str, base_dir: Path | None
) -> FileLookup | None:
    """Find an authored path the way Altium loads it; None when not checked.

    A relative path is joined to ``base_dir``; a drive-absolute or UNC path is
    used as written. Rooted and drive-relative paths are not checked, and
    nothing is checked without a ``base_dir``: Altium resolves neither form
    (probe run 20260928T220438-reader-probes-multiboard-b5 loaded nothing
    for a rooted or a drive-relative MbsDoc member).
    """
    if base_dir is None:
        return None
    if form is MemberPathForm.RELATIVE:
        return locate(resolve_relative_member(base_dir, normalized))
    windows = windows_absolute_path(form, normalized)
    if windows is None:
        return None
    if not WINDOWS_HOST:
        return FileLookup(None, PrjMbdFileMatch.NOT_FOUND)
    return locate(Path(windows))


@dataclass(frozen=True)
class DesignIdentity:
    """``[Design]`` identity keys of a child project file ('' when absent)."""

    managed_project_guid: str
    vault_guid: str


def read_design_identity(path: Path) -> DesignIdentity | None:
    """Read the child ``[Design]`` identity keys; None when unreadable."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    text, _ = decode_project_file(data)
    scan = scan_ini_text(text)
    if scan.unreadable is not None:
        return None
    design = scan.section("Design")
    if design is None:
        return DesignIdentity("", "")
    return DesignIdentity(
        design.value("ManagedProjectGUID") or "", design.value("VaultGUID") or ""
    )
