"""Schematic document UniqueIDs as Altium assigns them when it loads a project.

Altium's unique id repair gives a sheet its
project ``DocumentUniqueId`` when the project stores one. Otherwise the sheet
keeps its file header ``UniqueID`` unless that is empty or already one of the
project's schematic document IDs; then Altium derives an ID from the sheet's
path relative to the project folder (Altium's generate unique id) and
steps it with Altium's next unique id lookup while the project uses it.
The project's own IDs are first made distinct the same way, in file order
(Altium's project reader (ensure document unique id uniqueness)). A free document has no
project IDs, and its path is not relative to any project folder.
"""

from __future__ import annotations

import hashlib
import ntpath
from collections.abc import Sequence
from dataclasses import dataclass

from .altium_text_codec import encode_altium_ansi_best_fit
from .altium_text_helpers import ordinal_upper

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# The file extensions Altium treats as schematic documents.
_SCHEMATIC_SUFFIXES = (".schdoc", ".schdot", ".sch")


@dataclass(frozen=True, slots=True)
class ProjectDocumentId:
    """One project document block: its DocumentPath and DocumentUniqueId."""

    path: str
    unique_id: str


def generated_unique_id(seed: str) -> str:
    """Altium's generate unique id: eight letters from the seed's MD5.

    Altium's MD5 digest hashes the seed's ANSI bytes and writes
    the digest as upper-case hex; each group of four hex digits gives one
    letter.
    """
    digest = hashlib.md5(encode_altium_ansi_best_fit(seed)).hexdigest().upper()
    letters: list[str] = []
    for start in range(0, len(digest), 4):
        value = 19
        for character in digest[start : start + 4]:
            value = value * 31 + int(character, 16)
        letters.append(_LETTERS[value % len(_LETTERS)])
    return "".join(letters)


def next_unique_id(unique_id: str) -> str:
    """Altium's next unique id lookup: count up by one in base 26 letters.

    A character that is not a capital letter counts as ``A``.
    """
    characters = list(unique_id)
    for index in range(len(characters) - 1, -1, -1):
        value = max(_LETTERS.find(characters[index]), 0)
        if value < len(_LETTERS) - 1:
            characters[index] = _LETTERS[value + 1]
            break
        characters[index] = _LETTERS[0]
    return "".join(characters)


def is_schematic_document(path: str) -> bool:
    """Whether Altium counts the document among the project's schematic IDs."""
    return path.casefold().endswith(_SCHEMATIC_SUFFIXES)


def relative_seed(full_path: str, project_folder: str) -> str:
    """Altium's relative file path: the path below the project folder.

    The folder prefix and its separator are removed, ignoring case
    (``OrdinalIgnoreCase``); a path outside the folder is returned whole.
    """
    folder = project_folder.rstrip("\\")
    if folder:
        prefix = folder + "\\"
        if ordinal_upper(full_path[: len(prefix)]) == ordinal_upper(prefix):
            return full_path[len(prefix) :]
    return full_path


def document_full_path(reference: str, project_folder: str) -> str:
    """Altium's full document path for one DocumentPath.

    A UNC path is kept. Otherwise one leading separator or ``.\\`` goes
    (Altium strips the current-directory indicator), the
    rest is combined with the project folder (``Path.Combine``: a rooted
    path replaces it), and a path holding ``..`` is normalized
    (``Path.GetFullPath``).
    """
    if reference.startswith("\\\\"):
        return reference
    if reference.startswith("\\"):
        reference = reference[1:]
    elif reference.startswith(".\\"):
        reference = reference[2:]
    if _is_rooted(reference) or not project_folder:
        combined = reference
    elif project_folder.endswith(("\\", "/", ":")):
        combined = project_folder + reference
    else:
        combined = project_folder + "\\" + reference
    return ntpath.normpath(combined) if ".." in combined else combined


def project_document_ids(
    documents: Sequence[ProjectDocumentId], project_folder: str
) -> tuple[str, ...]:
    """Each block's DocumentUniqueId after Altium makes the schematic ones distinct."""
    used: set[str] = set()
    result: list[str] = []
    for document in documents:
        unique_id = document.unique_id
        if unique_id and is_schematic_document(document.path):
            if unique_id in used:
                unique_id = generated_unique_id(
                    relative_seed(
                        document_full_path(document.path, project_folder),
                        project_folder,
                    )
                )
                while unique_id in used:
                    unique_id = next_unique_id(unique_id)
            used.add(unique_id)
        result.append(unique_id)
    return tuple(result)


def sheet_unique_id(
    registered: str, header: str, seed: str, project_ids: frozenset[str]
) -> str:
    """The UniqueID Altium gives one loaded sheet (its unique id repair)."""
    if registered:
        return registered
    if header and header not in project_ids:
        return header
    unique_id = generated_unique_id(seed)
    while unique_id in project_ids:
        unique_id = next_unique_id(unique_id)
    return unique_id


def _is_rooted(path: str) -> bool:
    """``Path.IsPathRooted`` on Windows: a separator or a drive prefix."""
    return path.startswith(("\\", "/")) or (len(path) >= 2 and path[1] == ":")
