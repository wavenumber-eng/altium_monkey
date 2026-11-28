"""Immutable authored schematic annotations from retained file-owned sources."""

from __future__ import annotations

from dataclasses import dataclass, fields
import math
from typing import Literal

from ._owned_schematic_sources import (
    _RetainedSchematicSources,
    _retained_schematic_document,
)
from .altium_record_sch__label import AltiumSchLabel
from .altium_record_sch__note import AltiumSchNote
from .altium_record_sch__text_frame import AltiumSchTextFrame
from .altium_schematic_contract import (
    SchematicContractError,
    SchematicContractLimits,
    enforce_collection_limit,
    resolve_limits,
)


@dataclass(frozen=True, slots=True)
class SchematicTextRecord:
    """Authored text/box coordinates in mils, without rendered or electrical meaning.

    owner_index is the existing parsed native source index, not template proof or
    a governed model reference. A missing/unparsable stored value may normalize
    to zero in the reader. A Note's author preserves its string, including empty.
    """

    kind: Literal["note", "text_frame", "label"]
    text: str
    position_mils: tuple[float, float]
    corner_mils: tuple[float, float] | None
    unique_id: str | None
    author: str | None
    owner_index: int | None


def _text_limits(
    retained: SchematicContractLimits,
    requested: SchematicContractLimits | None,
) -> SchematicContractLimits:
    if requested is None:
        return retained
    return SchematicContractLimits(
        **{
            row.name: min(getattr(retained, row.name), getattr(requested, row.name))
            for row in fields(retained)
        }
    )


@dataclass(slots=True)
class _TextBudget:
    limits: SchematicContractLimits
    string_bytes: int = 0

    def charge(self, value: str | None, path: str) -> None:
        if value is None:
            return
        if not isinstance(value, str):
            raise TypeError("typed schematic annotation text must be a string")
        size = len(value.encode("utf-8"))
        if size > self.limits.max_string_bytes:
            raise SchematicContractError(
                "string_limit", path, "annotation string exceeds limit"
            )
        self.string_bytes += size
        if self.string_bytes > self.limits.max_total_string_bytes:
            raise SchematicContractError(
                "total_string_limit", path, "annotation strings exceed limit"
            )


def _schematic_text_records(
    sources: _RetainedSchematicSources,
    document_path: str,
    *,
    limits: SchematicContractLimits | None = None,
) -> tuple[SchematicTextRecord, ...]:
    active = resolve_limits(limits)
    source = _retained_schematic_document(sources, document_path, active)
    budget = _TextBudget(active)
    result: list[SchematicTextRecord] = []
    for record in source.all_objects:
        kind = _annotation_kind(record)
        if kind is None:
            continue
        enforce_collection_limit(
            len(result) + 1,
            min(active.max_graphical_links, active.max_array_elements),
            "/text_records",
            "annotation record count exceeds limit",
        )
        result.append(_text_record(record, kind, budget, len(result)))
    return tuple(result)


def _annotation_kind(record: object) -> Literal["note", "text_frame", "label"] | None:
    if isinstance(record, AltiumSchNote):
        return "note"
    if type(record) is AltiumSchTextFrame:
        return "text_frame"
    if type(record) is AltiumSchLabel:
        return "label"
    return None


def _text_record(
    record: object,
    kind: Literal["note", "text_frame", "label"],
    budget: _TextBudget,
    index: int,
) -> SchematicTextRecord:
    if not isinstance(record, (AltiumSchNote, AltiumSchTextFrame, AltiumSchLabel)):
        raise TypeError("annotation projection requires a typed text record")
    author = record.author if isinstance(record, AltiumSchNote) else None
    for name, value in (
        ("text", record.text),
        ("unique_id", record.unique_id),
        ("author", author),
    ):
        budget.charge(value, f"/text_records/{index}/{name}")
    position = _point(record.location.x_mils, record.location.y_mils)
    corner = (
        _point(record.corner.x_mils, record.corner.y_mils)
        if isinstance(record, AltiumSchTextFrame)
        else None
    )
    return SchematicTextRecord(
        kind,
        record.text,
        position,
        corner,
        record.unique_id,
        author,
        record.owner_index,
    )


def _point(x: float, y: float) -> tuple[float, float]:
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError("annotation coordinates must be finite mil values")
    return x, y
