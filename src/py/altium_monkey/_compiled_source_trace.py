"""Read-only source-field associations for one prepared compilation."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from .altium_compiled_design_model import (
    AltiumCompiledDesign,
    AltiumCompiledNet,
    AltiumCompiledNetItem,
)
from .altium_record_sch__net_label import AltiumSchNetLabel
from .altium_record_sch__harness_entry import AltiumSchHarnessEntry
from .altium_record_sch__port import AltiumSchPort
from .altium_record_sch__power_port import AltiumSchPowerPort
from .altium_record_sch__sheet_entry import AltiumSchSheetEntry
from .altium_record_types import SchPrimitive
from ._sch_source_projection import _source_object_key

if TYPE_CHECKING:
    from ._compiler_source import _CompilerDocumentSource

_NamingRecord = (
    AltiumSchNetLabel
    | AltiumSchPort
    | AltiumSchPowerPort
    | AltiumSchSheetEntry
    | AltiumSchHarnessEntry
)
_FieldName = Literal["Text", "Name"]
_SOURCE_FAMILIES = {
    "net_label": ("net_label",),
    "port": ("port",),
    "power_port": ("power_port",),
    "sheet_entry": ("sheet_entry",),
    "harness_entry": ("harness_entry", "port", "sheet_entry"),
    "harness_port": ("port", "sheet_entry"),
}
_NAMING_KINDS = frozenset(_SOURCE_FAMILIES)


@dataclass(frozen=True, slots=True, order=True)
class _SourceFieldKey:
    logical_document_key: str
    object_key: str
    owner_object_key: str
    field_key: _FieldName


@dataclass(frozen=True, slots=True)
class _AuthoredField:
    key: _SourceFieldKey
    record: _NamingRecord
    raw_value: str
    source_kind: str


@dataclass(frozen=True, slots=True)
class _FieldOccurrence:
    field: _SourceFieldKey
    physical_document_key: str
    compiled_net_key: str
    compiled_scope: str
    raw_value: str
    effective_value: str
    removed: bool


@dataclass(frozen=True, slots=True)
class _SourceTraceGap:
    compiled_net_key: str
    source_kind: str
    source_object_key: str
    reason: str


class _CompiledSourceTrace:
    """Index compiler evidence without interpreting names as connections."""

    def __init__(
        self,
        fields: Mapping[_SourceFieldKey, _AuthoredField],
        occurrences: Sequence[_FieldOccurrence],
        gaps: Sequence[_SourceTraceGap],
    ) -> None:
        self.fields = MappingProxyType(dict(fields))
        self.occurrences = tuple(occurrences)
        self.gaps = tuple(gaps)
        by_net: dict[str, list[_FieldOccurrence]] = defaultdict(list)
        by_field: dict[_SourceFieldKey, list[_FieldOccurrence]] = defaultdict(list)
        for occurrence in self.occurrences:
            by_net[occurrence.compiled_net_key].append(occurrence)
            by_field[occurrence.field].append(occurrence)
        self._by_net = {key: tuple(rows) for key, rows in by_net.items()}
        self._by_field = {key: tuple(rows) for key, rows in by_field.items()}

    def for_net(self, compiled_net_key: str) -> tuple[_FieldOccurrence, ...]:
        return self._by_net.get(compiled_net_key, ())

    def impacts(self, field: _SourceFieldKey) -> tuple[_FieldOccurrence, ...]:
        return self._by_field.get(field, ())

    def source_field(self, field: _SourceFieldKey) -> _AuthoredField:
        return self.fields[field]


def _naming_record(record: object) -> tuple[_NamingRecord, str, _FieldName, str] | None:
    if isinstance(record, AltiumSchNetLabel) and record._has_text:
        return record, "net_label", "Text", record.text
    if isinstance(record, AltiumSchPowerPort) and record._has_text:
        return record, "power_port", "Text", record.text
    return _name_record(record)


def _name_record(record: object) -> tuple[_NamingRecord, str, _FieldName, str] | None:
    if isinstance(record, AltiumSchPort) and record._has_name:
        return record, "port", "Name", record.name
    if isinstance(record, AltiumSchSheetEntry) and record._has_name:
        return record, "sheet_entry", "Name", record.name
    if isinstance(record, AltiumSchHarnessEntry) and record._has_name:
        return record, "harness_entry", "Name", record.name
    return None


def _source_fields(
    compiled: AltiumCompiledDesign, sources: Sequence[_CompilerDocumentSource]
) -> dict[tuple[str, str, str], tuple[_AuthoredField, ...]]:
    candidates: dict[tuple[str, str, str], list[_AuthoredField]] = defaultdict(list)
    for logical in compiled.logical_documents:
        if not 0 <= logical.ordinal < len(sources):
            continue
        source = sources[logical.ordinal]
        for record in source.all_objects:
            evidence = _naming_record(record)
            if evidence is None:
                continue
            native, kind, field, value = evidence
            object_key = _source_object_key(native)
            if not object_key:
                continue
            parent = source._source_parent(native)
            owner_key = (
                (parent.unique_id or "") if isinstance(parent, SchPrimitive) else ""
            )
            key = _SourceFieldKey(logical.id, object_key, owner_key, field)
            candidates[(logical.id, kind, object_key)].append(
                _AuthoredField(key, native, value, kind)
            )
    return {key: tuple(rows) for key, rows in candidates.items()}


def _gap_reason(logical: str, count: int) -> str:
    if not logical:
        return "source document unavailable"
    if count == 0:
        return "source field unavailable"
    return "source object ambiguous"


def _item_document_keys(
    net: AltiumCompiledNet,
    item: AltiumCompiledNetItem,
    physical_to_logical: Mapping[str, str],
) -> tuple[str, str]:
    physical = item.physical_document_id
    if not physical and len(net.physical_document_ids) == 1:
        physical = net.physical_document_ids[0]
    logical = physical_to_logical.get(physical, "")
    if not physical:
        logical = net.logical_document_id or ""
    return physical, logical


def _resolve_item_field(
    net: AltiumCompiledNet,
    item: AltiumCompiledNetItem,
    physical_to_logical: Mapping[str, str],
    fields: Mapping[tuple[str, str, str], tuple[_AuthoredField, ...]],
) -> tuple[str, _AuthoredField] | _SourceTraceGap:
    physical, logical = _item_document_keys(net, item, physical_to_logical)
    selectors = {value for value in (item.object_id, item.element_id) if value}
    candidates = [
        row
        for selector in selectors
        for source_kind in _SOURCE_FAMILIES[item.kind]
        for row in fields.get((logical, source_kind, selector), ())
    ]
    if not logical or len(candidates) != 1:
        return _SourceTraceGap(
            net.id,
            item.kind,
            item.object_id or item.element_id,
            _gap_reason(logical, len(candidates)),
        )
    return physical, candidates[0]


def _item_fields(
    net: AltiumCompiledNet,
    physical_to_logical: Mapping[str, str],
    fields: Mapping[tuple[str, str, str], tuple[_AuthoredField, ...]],
) -> tuple[list[_FieldOccurrence], list[_SourceTraceGap], list[_AuthoredField]]:
    occurrences: list[_FieldOccurrence] = []
    gaps: list[_SourceTraceGap] = []
    selected_fields: list[_AuthoredField] = []
    seen: set[_FieldOccurrence] = set()
    for item in net.items:
        if item.kind not in _NAMING_KINDS:
            continue
        resolved = _resolve_item_field(net, item, physical_to_logical, fields)
        if isinstance(resolved, _SourceTraceGap):
            gaps.append(resolved)
            continue
        physical, authored = resolved
        occurrence = _FieldOccurrence(
            authored.key,
            physical,
            net.id,
            net.scope,
            authored.raw_value,
            item.name,
            item.removed,
        )
        if occurrence not in seen:
            seen.add(occurrence)
            occurrences.append(occurrence)
            selected_fields.append(authored)
    return occurrences, gaps, selected_fields


def _trace_compiled_source_fields(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
) -> _CompiledSourceTrace:
    """Associate retained named items with their actual prepared source fields.

    Native net/document keys are valid only for this compilation. This private
    proof does not classify canonical partitions, select naming winners, admit
    edits, or export C0. Unsupported source families remain outside its coverage.
    """
    fields = _source_fields(compiled, sources)
    physical_to_logical = {
        row.id: row.logical_document_id for row in compiled.physical_documents
    }
    occurrences: list[_FieldOccurrence] = []
    gaps: list[_SourceTraceGap] = []
    selected: dict[_SourceFieldKey, _AuthoredField] = {}
    for net in compiled.nets:
        rows, missing, authored = _item_fields(net, physical_to_logical, fields)
        occurrences.extend(rows)
        gaps.extend(missing)
        selected.update((row.key, row) for row in authored)
    return _CompiledSourceTrace(selected, occurrences, gaps)
