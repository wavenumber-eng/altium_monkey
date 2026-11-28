"""Lexical classification and normalization of authored project member paths.

Authored paths are Windows paths regardless of the host, so classification
follows the ``ntpath.splitroot`` rules on every host and never touches the file
system. Normalized paths use ``/`` separators, keep the authored case, and
collapse ``.`` and ``..`` lexically (leading ``..`` survives on relative and
drive-relative paths). Drive-relative ``C:x`` keeps no slash after the drive,
and a UNC path has no trailing slash.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ._logical_source_identity import (
    _lexical_identity_components,
    _logical_source_identity_key,
)

# The root split, final name, and suffix below are explicit rather than read
# from ``PureWindowsPath``: its ``suffix`` changed in Python 3.14 (leading dots
# are no longer suffix separators, so ``..MbsDoc`` has no suffix), and the
# supported range is 3.12 to 3.14. The explicit rules pin the 3.14 behavior on
# every version and mirror the Rust reader line for line.
_WINDOWS_SEPARATORS = ("\\", "/")
_UNC_PREFIX = "\\\\?\\UNC\\"
_HOST_SEPARATORS = (os.sep, os.altsep or os.sep)


class MemberPathForm(StrEnum):
    """Lexical form of an authored member path."""

    RELATIVE = "relative"
    DRIVE_ABSOLUTE = "drive_absolute"
    UNC = "unc"
    ROOTED = "rooted"
    EMPTY = "empty"


@dataclass(frozen=True)
class NormalizedMemberPath:
    """Classification and POSIX normalization of one authored path."""

    form: MemberPathForm
    normalized: str


def _starts_with_separator(text: str) -> bool:
    return text.startswith(_WINDOWS_SEPARATORS)


def _find_separator(path: str, start: int) -> int | None:
    for index in range(start, len(path)):
        if path[index] in _WINDOWS_SEPARATORS:
            return index
    return None


def _unc_share_end(path: str) -> int | None:
    """Index of the separator that ends the UNC share, if there is one."""
    prefix = path[: len(_UNC_PREFIX)].replace("/", "\\")
    # ASCII-only case folding, as ``\\?\UNC\`` is matched by Windows.
    extended = prefix.isascii() and prefix.lower() == _UNC_PREFIX.lower()
    server_end = _find_separator(path, len(_UNC_PREFIX) if extended else 2)
    if server_end is None:
        return None
    return _find_separator(path, server_end + 1)


def _split_root(path: str) -> tuple[int, int]:
    """Lengths of the drive and root of ``path`` under ``ntpath.splitroot``."""
    if _starts_with_separator(path):
        if not _starts_with_separator(path[1:]):
            # Rooted without a drive, such as ``\x``.
            return 0, 1
        share_end = _unc_share_end(path)
        return (len(path), 0) if share_end is None else (share_end, 1)
    if path[1:2] == ":":
        return 2, int(_starts_with_separator(path[2:]))
    return 0, 0


def _classify(drive: str, has_root: bool) -> MemberPathForm:
    if _starts_with_separator(drive) and _starts_with_separator(drive[1:]):
        return MemberPathForm.UNC
    # A drive-relative path such as ``C:foo`` is still pinned to a drive and is
    # never relative to the project folder, so it is classified with the
    # drive-absolute form.
    if drive:
        return MemberPathForm.DRIVE_ABSOLUTE
    if has_root:
        return MemberPathForm.ROOTED
    return MemberPathForm.RELATIVE


def _rooted_components(tail: str) -> list[str]:
    # ``..`` cannot climb above a root, so leading parents are dropped.
    return [
        component
        for component in _lexical_identity_components(tail)
        if component != ".."
    ]


def _normalize_for_form(form: MemberPathForm, authored: str, drive_len: int) -> str:
    if form is MemberPathForm.RELATIVE:
        return "/".join(_lexical_identity_components(authored))
    drive = authored[:drive_len].replace("\\", "/").rstrip("/")
    tail = authored[drive_len:]
    if form is MemberPathForm.UNC:
        # ``//server/share/x``; a bare ``//server`` keeps no trailing slash.
        return "/".join([drive, *_rooted_components(tail)])
    if not _starts_with_separator(tail):
        # Drive-relative ``C:x`` stays distinct from ``C:/x``; its ``..`` can
        # climb the drive's current folder, so it is kept.
        return drive + "/".join(_lexical_identity_components(tail))
    return f"{drive}/" + "/".join(_rooted_components(tail))


def normalize_member_path(authored: str) -> NormalizedMemberPath:
    """Classify and normalize an authored path without file-system access."""
    stripped = authored.strip()
    if not stripped:
        return NormalizedMemberPath(MemberPathForm.EMPTY, "")
    drive_len, root_len = _split_root(stripped)
    form = _classify(stripped[:drive_len], root_len > 0)
    return NormalizedMemberPath(form, _normalize_for_form(form, stripped, drive_len))


def _windows_name(path: str) -> str:
    drive_len, root_len = _split_root(path)
    components = path[drive_len + root_len :].replace("\\", "/").split("/")
    return next((part for part in reversed(components) if part not in {"", "."}), "")


def member_path_suffix(path: str) -> str:
    """Suffix of the final component of a Windows path.

    Leading dots of the final component are not suffix separators, so
    ``..MbsDoc`` and ``.MbsDoc`` have no suffix while ``x.`` has ``.``.
    """
    stem = _windows_name(path).lstrip(".")
    dot = stem.rfind(".")
    return "" if dot < 0 else stem[dot:]


def _parent_text(path: str) -> str:
    parent = str(Path(path).parent)
    # A relative single component pops to nothing, not to ``.``.
    return "" if parent == "." else parent


def resolve_relative_member(base_dir: Path, normalized: str) -> Path:
    """Join a normalized relative path to ``base_dir`` lexically.

    Each component is appended as text, never parsed as a path, so a
    component such as ``b:c`` or ``D:x`` stays below ``base_dir`` instead of
    replacing it with a drive. ``..`` pops without following links, so the
    result names the authored location even when it does not exist.
    """
    resolved = str(base_dir)
    for component in normalized.split("/"):
        if component == "..":
            resolved = _parent_text(resolved)
        elif component:
            joined = not resolved or resolved.endswith(_HOST_SEPARATORS)
            resolved += component if joined else os.sep + component
    return Path(resolved)


def windows_absolute_path(form: MemberPathForm, normalized: str) -> str | None:
    """Windows spelling of a drive-absolute or UNC path, or None.

    Altium uses such a path as written. Rooted ``\\x`` and drive-relative
    ``C:x`` paths go through Altium's native path expander, whose rules are
    unknown, so they have no spelling here.
    """
    if form is MemberPathForm.UNC or (
        form is MemberPathForm.DRIVE_ABSOLUTE and normalized[2:3] == "/"
    ):
        return normalized.replace("/", "\\")
    return None


def climbs_above_base(normalized: str) -> bool:
    """Whether a normalized relative path starts above its base folder."""
    return normalized == ".." or normalized.startswith("../")


def member_path_key(path: str) -> str:
    """Case-fold identity key for a normalized or host path string."""
    return _logical_source_identity_key(normalize_member_path(path).normalized)
