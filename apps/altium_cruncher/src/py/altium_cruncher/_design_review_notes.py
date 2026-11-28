"""Document-scoped notes.a0 projection from retained typed annotations."""

from __future__ import annotations

from collections.abc import Sequence
import json
import math
from pathlib import PurePosixPath

from altium_monkey.altium_schematic_text import SchematicTextRecord
from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    preflight_mapping,
    preflight_json_bytes,
)

from ._design_review_inventory import SourceDocumentExport
from ._design_review_owner import PreparedReview
from .contracts.generated.notes import Note, Notes, NotesPage
from .contracts.generated.public import decode_contract


DEFAULT_SUPPRESSION = (
    "source owner_index other than unavailable or zero (legacy notes suppression)"
)


def document_notes_bytes(
    owner: PreparedReview,
    export: SourceDocumentExport,
    limits: SchematicContractLimits,
) -> bytes:
    records = owner.schematic_text_records(
        export.definition_ref, export.document_path, limits=limits
    )
    basename = _basename(export.document_path)
    page = _notes_page(records, basename)
    payload: Notes = {
        "schema": "altium_cruncher.notes.a0",
        "input": basename,
        "source_kind": "schdoc",
        "path_base": "input_directory",
        "schdoc_count": 1,
        "filters": {
            "include_sheet_template_text": False,
            "default_suppression": DEFAULT_SUPPRESSION,
        },
        "schdocs": [] if page is None else [page],
    }
    raw = _encode_notes(payload, limits)
    validate_document_notes_bytes(raw, export, limits)
    return raw


def _basename(document_path: str) -> str:
    return PurePosixPath(document_path.replace("\\", "/")).name


def _notes_page(
    records: Sequence[SchematicTextRecord], basename: str
) -> NotesPage | None:
    notes: list[Note] = []
    frames: list[Note] = []
    labels: list[Note] = []
    for row in records:
        if row.owner_index not in (None, 0):
            continue
        entry = _note(row)
        if row.kind == "note":
            notes.append(entry)
        elif row.kind == "text_frame":
            frames.append(entry)
        elif row.kind == "label":
            labels.append(entry)
        else:
            raise ValueError("unsupported typed schematic annotation kind")
    if not any((notes, frames, labels)):
        return None
    page: NotesPage = {"file": basename}
    if notes:
        page["notes"] = notes
    if frames:
        page["text_frames"] = frames
    if labels:
        page["free_text"] = labels
    return page


def _note(record: SchematicTextRecord) -> Note:
    x, y = record.position_mils
    result: Note = {"text": record.text, "position_mils": {"x": x, "y": y}}
    if record.unique_id is not None and record.unique_id.strip():
        result["unique_id"] = record.unique_id.strip()
    if record.author is not None:
        result["author"] = record.author
    if record.corner_mils is not None:
        cx, cy = record.corner_mils
        result["bounds_mils"] = {
            "x_min": min(x, cx),
            "y_min": min(y, cy),
            "x_max": max(x, cx),
            "y_max": max(y, cy),
        }
    return result


def _encode_notes(value: Notes, limits: SchematicContractLimits) -> bytes:
    preflight_mapping(value, limits)
    encoder = json.JSONEncoder(indent=2, ensure_ascii=False, allow_nan=False)
    result = bytearray()
    for text in encoder.iterencode(value):
        chunk = text.encode("utf-8")
        result.extend(chunk)
    result.extend(b"\n")
    return bytes(result)


def validate_document_notes_bytes(
    raw: bytes,
    export: SourceDocumentExport,
    limits: SchematicContractLimits,
) -> Notes:
    text, framing = preflight_json_bytes(raw, limits)
    if framing.schema != "altium_cruncher.notes.a0":
        raise ValueError("notes export requires its supported tagged contract")
    payload = decode_contract("notes", json.loads(text))
    _check_header(payload, _basename(export.document_path))
    for page in payload["schdocs"]:
        _check_page(page, payload["input"])
    return payload


def _check_header(payload: Notes, basename: str) -> None:
    if (
        payload["input"] != basename
        or payload["source_kind"] != "schdoc"
        or payload["path_base"] != "input_directory"
        or payload["schdoc_count"] != 1
        or payload["filters"]["include_sheet_template_text"]
        or payload["filters"]["default_suppression"] != DEFAULT_SUPPRESSION
        or len(payload["schdocs"]) > 1
    ):
        raise ValueError("notes header/filter/count contradicts its document export")


def _check_page(page: NotesPage, basename: str) -> None:
    if page["file"] != basename or not any(
        key in page for key in ("notes", "text_frames", "free_text")
    ):
        raise ValueError("notes page must name its document and include annotations")
    for category, entries in (
        ("notes", page.get("notes")),
        ("text_frames", page.get("text_frames")),
        ("free_text", page.get("free_text")),
    ):
        if entries is None:
            continue
        if not entries:
            raise ValueError("empty notes categories must be omitted")
        for entry in entries:
            _check_entry(entry, category)


def _check_entry(entry: Note, category: str) -> None:
    point = entry["position_mils"]
    if point is None or not all(math.isfinite(value) for value in point.values()):
        raise ValueError("notes position requires finite authored mil coordinates")
    if "unique_id" in entry and (
        not entry["unique_id"].strip()
        or entry["unique_id"] != entry["unique_id"].strip()
    ):
        raise ValueError("notes UID must use the nonempty trimmed source spelling")
    _check_author(entry, category)
    _check_bounds(entry, category)


def _check_author(entry: Note, category: str) -> None:
    if category == "notes":
        if "author" not in entry or not isinstance(entry["author"], str):
            raise ValueError("notes require their typed string author")
    elif "author" in entry:
        raise ValueError("only notes have a typed string author")


def _check_bounds(entry: Note, category: str) -> None:
    bounds = entry.get("bounds_mils")
    if category == "free_text":
        if bounds is not None:
            raise ValueError("free text does not assert rendered bounds")
    elif (
        bounds is None
        or not all(math.isfinite(value) for value in bounds.values())
        or bounds["x_min"] > bounds["x_max"]
        or bounds["y_min"] > bounds["y_max"]
    ):
        raise ValueError("boxed annotations require finite normalized authored bounds")
