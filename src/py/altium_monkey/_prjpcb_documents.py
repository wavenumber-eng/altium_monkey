"""PrjPcb document references as Altium's readers see them."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ._logical_source_identity import _logical_source_identity_key


@dataclass(frozen=True)
class CompileDocument:
    """One document block Altium's project reader (collect documents options) keeps."""

    path: str
    unique_id: str
    device_sheet: bool
    options: tuple[tuple[str, str], ...]


def project_reference_identity(reference: str) -> str:
    """
    Lexically normalize a DocumentPath without refusing any form.

    Altium resolves every form (its full document path: a UNC
    path as is, anything else through ``Path.Combine`` with the project folder
    and ``Path.GetFullPath``), so a drive, UNC, or rooted prefix is kept, a
    leading ``..`` of a relative path is kept, and an empty path stays empty.
    """
    text = reference.replace("\\", "/")
    prefix, rest = _split_root(text)
    parts: list[str] = []
    for part in rest.split("/"):
        if part in {"", "."}:
            continue
        if part == ".." and parts and parts[-1] != "..":
            parts.pop()
        elif part != ".." or not prefix:
            parts.append(part)
    return prefix + "/".join(parts)


def project_reference_key(reference: str) -> str:
    """Case-insensitive identity key of one DocumentPath."""
    return _logical_source_identity_key(project_reference_identity(reference))


def combine_project_reference(project_identity: str, reference: str) -> str:
    """
    Resolve a DocumentPath against its project's folder, lexically.

    As ``Path.Combine`` does, a rooted, drive, or UNC reference replaces the
    folder; any other reference is joined to it, and a ``..`` that climbs
    above it is kept.
    """
    document = project_reference_identity(reference)
    if _split_root(document)[0]:
        return document
    parent = project_reference_identity(project_identity).rpartition("/")[0]
    return project_reference_identity(f"{parent}/{document}" if parent else document)


def _split_root(text: str) -> tuple[str, str]:
    if text.startswith("//"):
        return "//", text[2:]
    if len(text) >= 2 and text[1] == ":" and text[0].isascii() and text[0].isalpha():
        if text[2:3] == "/":
            return text[:3], text[3:]
        return text[:2], text[2:]
    if text.startswith("/"):
        return "/", text[1:]
    return "", text


def host_document_path(project_dir: Path, reference: str) -> Path:
    """The file a DocumentPath names on this host, resolved like GetFullPath."""
    joined = project_dir / PurePosixPath(reference.replace("\\", "/"))
    return Path(os.path.normpath(joined))


def compile_document_key(project_dir: Path, reference: str) -> str:
    """The ignore-case full-path key Altium's document options merge on."""
    return os.path.normcase(str(host_document_path(project_dir, reference))).casefold()


def collect_compile_documents(
    lines: list[str], project_dir: Path
) -> list[CompileDocument]:
    """
    Every ``[Document*]`` and ``[DeviceSheet*]`` block the compile reads.

    Follows Altium's project reader (collect documents options): a raw line starting
    ``[Document`` (any case) opens a document block, whatever its number; key
    lines split at the first ``=``; a block is keyed by its resolved
    DocumentPath (ignoring case), and a later block with the same path keeps
    the first position and takes the later values; a block without a
    DocumentPath is dropped. Altium commits a block only when the next ``[``
    line starts, which would drop a document section that ends the file;
    Monkey commits that last block too, because its own writer ends projects
    with document sections.
    """
    documents: dict[str, CompileDocument] = {}
    block: list[tuple[str, str]] | None = None
    device_sheet = False
    for line in [*lines, "["]:
        if line.startswith("["):
            _commit_block(documents, block, device_sheet, project_dir)
            block, device_sheet = _block_state(line)
            continue
        key, separator, value = line.partition("=")
        if block is not None and separator:
            block.append((key, value))
    return list(documents.values())


def _block_state(line: str) -> tuple[list[tuple[str, str]] | None, bool]:
    """Altium's project file states, tried in order as prefixes compared
    ignoring case; any other ``[`` line ends a block."""
    lowered = line.lower()
    if lowered.startswith("[document"):
        return [], False
    if lowered.startswith("[devicesheetfolder"):
        return None, False
    if lowered.startswith("[devicesheet"):
        return [], True
    return None, False


def _commit_block(
    documents: dict[str, CompileDocument],
    block: list[tuple[str, str]] | None,
    device_sheet: bool,
    project_dir: Path,
) -> None:
    if not block:
        return
    paths = [value for key, value in block if key == "DocumentPath"]
    if not paths or not paths[-1]:
        return
    path = paths[-1]
    unique_ids = [value for key, value in block if key == "DocumentUniqueId"]
    documents[compile_document_key(project_dir, path)] = CompileDocument(
        path=path,
        unique_id=unique_ids[-1] if unique_ids else "",
        device_sheet=device_sheet,
        options=tuple(block),
    )
