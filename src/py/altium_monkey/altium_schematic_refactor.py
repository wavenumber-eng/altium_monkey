"""Trace compiled nets to authored fields and perform checked scalar renames."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ._compiled_source_trace import _SourceFieldKey, _naming_record
from ._compiler_source import _CompilerDocumentSource, _compiler_document_source
from ._harness_definitions import _entry_definition, _merge_candidates
from ._prepared_design_graph import (
    _PreparedDesignGraph,
    _prepare_canonical_design_graph,
    _prepared_sources,
)
from .altium_compiled_design_model import AltiumCompiledDesign
from .altium_design import AltiumDesign
from .altium_design_compiler import _project_harness_definition_candidates
from .altium_record_sch__harness_entry import AltiumSchHarnessEntry
from .altium_record_sch__net_label import AltiumSchNetLabel
from .altium_record_sch__port import AltiumSchPort
from .altium_record_sch__power_port import AltiumSchPowerPort
from .altium_record_sch__sheet_entry import AltiumSchSheetEntry
from .altium_record_types import SchPrimitive
from .altium_schdoc import AltiumSchDoc
from .altium_text_codec import encode_altium_ansi_best_fit
from .altium_text_semantics import altium_name_sort_key


def render_schematic_harness_file(document: AltiumSchDoc) -> bytes | None:
    """Render generated connector definitions; None means no sibling storage.

    Uses admitted per-document source, raw merged entries, CRLF and the managed
    Windows-1252 best-fit codec. Type rows use deterministic ordinal name order;
    native culture-dependent presentation order is not a byte-parity promise.
    Does not read/write sidecars or include external locked/custom definitions.
    """
    candidates = _project_harness_definition_candidates(
        _compiler_document_source(document), document_index=0
    )
    definitions = _merge_candidates(candidates)
    if not definitions:
        return None
    lines = [
        type_name
        + "="
        + ",".join(_entry_definition(entry) for entry in entries)
        + "\r\n"
        for type_name, entries in sorted(
            definitions.values(), key=lambda row: altium_name_sort_key(row[0])
        )
    ]
    return encode_altium_ansi_best_fit("".join(lines))


@dataclass(frozen=True, slots=True)
class AltiumSchematicFieldSelector:
    """Native source key, scoped by the SchDoc supplied to the operation."""

    object_kind: str
    object_uid: str
    owner_uid: str
    field: Literal["Name", "Text"]


@dataclass(frozen=True, slots=True)
class AltiumSchematicFieldRename:
    """An exact authored-field decision with a checked expected old value."""

    selector: AltiumSchematicFieldSelector
    old_value: str
    new_value: str


@dataclass(frozen=True, slots=True)
class AltiumSchematicFieldOccurrence:
    """One retained flat-net contribution, including removed boundary evidence."""

    net_id: str
    physical_document_key: str
    effective_value: str
    removed: bool


@dataclass(frozen=True, slots=True)
class AltiumSchematicSourceField:
    """Authored value and reverse impacts; discovery does not authorize editing."""

    document_path: Path
    selector: AltiumSchematicFieldSelector
    raw_value: str
    occurrences: tuple[AltiumSchematicFieldOccurrence, ...]


@dataclass(frozen=True, slots=True)
class AltiumSchematicNetTrace:
    """Design-local net identity and qualified fixed-terminal membership."""

    id: str
    name: str | None
    terminal_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AltiumSchematicSourceTrace:
    """Immutable read snapshot; gaps prevent claiming complete refactor coverage."""

    nets: tuple[AltiumSchematicNetTrace, ...]
    fields: tuple[AltiumSchematicSourceField, ...]
    gaps: tuple[str, ...]

    def fields_for_net(self, net_id: str) -> tuple[AltiumSchematicSourceField, ...]:
        """Trace a projected net to exact authored records through compiler evidence."""
        if net_id not in {net.id for net in self.nets}:
            raise KeyError(net_id)
        return tuple(
            field
            for field in self.fields
            if any(row.net_id == net_id for row in field.occurrences)
        )


def trace_schematic_source_fields(design: AltiumDesign) -> AltiumSchematicSourceTrace:
    """Recompile and expose checked flat-net/source associations as rich values.

    IDs are scoped to this Design and stable under naming-only edits when source
    identity is admitted. This is not a C0 wire export or a full hierarchy facade.
    Unsupported identities, source associations and terminal-free partitions are
    reported as gaps rather than fabricated memberships.
    """
    compiled = design.compile(force=True)
    view = _prepare_canonical_design_graph(
        design, definition_scope="schematic-refactor"
    )
    return _source_trace_from_prepared(design, compiled, view)


def _source_trace_from_prepared(
    design: AltiumDesign,
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
) -> AltiumSchematicSourceTrace:
    """Project source facts from the exact generation used by a prepared view."""
    gaps = [gap.reason for gap in view.source_trace.gaps]
    gaps.extend(gap.reason for gap in view.terminal_trace.gaps)
    gaps.extend(gap.reason for gap in view.partition_proof.gaps)
    if view.identity_proof is not None:
        gaps.extend(gap.reason for gap in view.identity_proof.gaps)
    return AltiumSchematicSourceTrace(
        _project_nets(view),
        _project_fields(_source_paths(design, compiled), view),
        tuple(dict.fromkeys(gaps)),
    )


def _source_paths(
    design: AltiumDesign, compiled: AltiumCompiledDesign
) -> dict[str, Path]:
    sources = _prepared_sources(design)
    paths: dict[str, Path] = {}
    for row in compiled.logical_documents:
        path = sources[row.ordinal]._document.filepath
        if path is None:
            raise ValueError(
                "Schematic source tracing requires persisted source document paths"
            )
        paths[row.id] = path.resolve()
    return paths


def _project_fields(
    paths: Mapping[str, Path], view: _PreparedDesignGraph
) -> tuple[AltiumSchematicSourceField, ...]:
    by_field: dict[_SourceFieldKey, list[AltiumSchematicFieldOccurrence]] = {}
    for net in view.definition.nets:
        for row in view.fields_for_net(net.id):
            by_field.setdefault(row.field, []).append(
                AltiumSchematicFieldOccurrence(
                    net.id, row.physical_document_key, row.effective_value, row.removed
                )
            )
    fields: list[AltiumSchematicSourceField] = []
    for key, authored in sorted(view.source_trace.fields.items()):
        occurrences = tuple(by_field.get(key, ()))
        if occurrences:
            fields.append(
                AltiumSchematicSourceField(
                    paths[key.logical_document_key],
                    AltiumSchematicFieldSelector(
                        authored.source_kind,
                        key.object_key,
                        key.owner_object_key,
                        key.field_key,
                    ),
                    authored.raw_value,
                    occurrences,
                )
            )
    return tuple(fields)


def _project_nets(view: _PreparedDesignGraph) -> tuple[AltiumSchematicNetTrace, ...]:
    identity = view.identity_proof
    if identity is None:
        return ()
    return tuple(
        AltiumSchematicNetTrace(
            net.id,
            net.name,
            tuple(
                sorted(
                    identity.terminal_ids[member]
                    for member in view.partition_proof.partitions.get(
                        view.native_net_keys[net.id], frozenset()
                    )
                )
            ),
        )
        for net in view.definition.nets
    )


_EditableRecord = (
    AltiumSchPort
    | AltiumSchSheetEntry
    | AltiumSchHarnessEntry
    | AltiumSchNetLabel
    | AltiumSchPowerPort
)


def _checked_field_targets(
    document: AltiumSchDoc, edits: Sequence[AltiumSchematicFieldRename]
) -> tuple[tuple[_EditableRecord, AltiumSchematicFieldRename], ...]:
    source = _CompilerDocumentSource(document)
    targets: list[tuple[_EditableRecord, AltiumSchematicFieldRename]] = []
    seen: set[AltiumSchematicFieldSelector] = set()
    for edit in edits:
        if (
            not edit.selector.object_uid
            or not isinstance(edit.new_value, str)
            or not edit.new_value
        ):
            raise ValueError("Source UID and new value must be nonempty strings")
        if edit.selector in seen:
            raise ValueError("Duplicate source-field edit")
        seen.add(edit.selector)
        targets.append((_checked_field_target(source, edit), edit))
    return tuple(targets)


def _scalar_source_record(source: _CompilerDocumentSource, uid: str) -> _EditableRecord:
    matches = [
        row
        for row in source._document.all_objects
        if isinstance(row, SchPrimitive) and row.unique_id == uid
    ]
    if len(matches) != 1:
        raise ValueError("Source UID must resolve exactly one authored object")
    record = matches[0]
    if not source.admits(record):
        raise ValueError("Source object is excluded from compiler admission")
    if not isinstance(
        record,
        (
            AltiumSchPort,
            AltiumSchSheetEntry,
            AltiumSchHarnessEntry,
            AltiumSchNetLabel,
            AltiumSchPowerPort,
        ),
    ):
        raise ValueError("Unsupported scalar source-field target")
    return record


def _checked_field_target(
    source: _CompilerDocumentSource, edit: AltiumSchematicFieldRename
) -> _EditableRecord:
    selector = edit.selector
    record = _scalar_source_record(source, selector.object_uid)
    evidence = _naming_record(record)
    if evidence is None or (evidence[1], evidence[2]) != (
        selector.object_kind,
        selector.field,
    ):
        raise ValueError("Source kind/property does not match an authored scalar field")
    parent = source._source_parent(record)
    owner_uid = (parent.unique_id or "") if parent is not None else ""
    if owner_uid != selector.owner_uid:
        raise ValueError("Source owner UID does not match")
    if evidence[3] != edit.old_value:
        raise ValueError("Expected old source value does not match")
    return record


def validate_schematic_field_renames(
    document: AltiumSchDoc, edits: Sequence[AltiumSchematicFieldRename]
) -> None:
    """Check the entire exact-field batch without changing any source object."""
    _checked_field_targets(document, edits)


def rename_schematic_source_fields(
    document: AltiumSchDoc, edits: Sequence[AltiumSchematicFieldRename]
) -> int:
    """Preflight all scalar edits, then change only their Name/Text properties.

    Does not save files, infer net-level intent, update PCB data or resize ports.
    Recompile/reopen at the caller's staging boundary to verify connectivity.
    """
    targets = _checked_field_targets(document, edits)
    for record, edit in targets:
        if isinstance(
            record, (AltiumSchPort, AltiumSchSheetEntry, AltiumSchHarnessEntry)
        ):
            record.name = edit.new_value
        else:
            record.text = edit.new_value
    return len(targets)
