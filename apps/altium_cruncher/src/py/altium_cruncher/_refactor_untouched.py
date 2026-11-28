"""Exact source and diagnostic preservation for untouched child projects."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
import os
from typing import cast

from msgspec import UNSET, to_builtins
from msgspec.structs import replace as replace_struct

from altium_monkey import AltiumDesign, AltiumProjectLoadMode
from altium_monkey.altium_prepared_design import AltiumPreparedDesign
from altium_monkey.altium_compiled_design_model import (
    AltiumCompileDiagnostic,
    AltiumCompiledDesign,
)
from altium_monkey.sch_compiled_design.generated.models import (
    CompiledViewC0,
    DesignSource,
    KnownNamingOrigin,
    LocalIssue,
    QueryIssue,
    SchematicSourceKey,
)

from ._refactor_dependencies import declared_project_paths, project_relative_path
from .schematic_refactor import _project_files


@dataclass(frozen=True, slots=True)
class _UntouchedBaseline:
    project: Path
    files: dict[Path, str]
    missing: tuple[Path, ...]
    compiled: dict[str, object]
    view: CompiledViewC0

    def verify(self, staged: Path) -> None:
        actual = capture_untouched(staged)
        expected_files = {
            project_relative_path(path, self.project): digest
            for path, digest in self.files.items()
        }
        actual_files = {
            project_relative_path(path, staged): digest
            for path, digest in actual.files.items()
        }
        if expected_files != actual_files or tuple(
            project_relative_path(path, self.project) for path in self.missing
        ) != tuple(project_relative_path(path, staged) for path in actual.missing):
            raise ValueError("Untouched child source closure changed")
        if self.compiled != actual.compiled:
            raise ValueError(
                "Untouched child compilation/source baseline changed: compiled "
                + _first_difference(self.compiled, actual.compiled)
            )
        if self.view != actual.view:
            raise ValueError(
                "Untouched child compilation/source baseline changed: C0 "
                + _first_difference(to_builtins(self.view), to_builtins(actual.view))
            )


def _first_difference(before: object, after: object, path: str = "root") -> str:
    if isinstance(before, dict) and isinstance(after, dict):
        return _dictionary_difference(
            cast(dict[str, object], before), cast(dict[str, object], after), path
        )
    if isinstance(before, list) and isinstance(after, list):
        return _rows_difference(
            cast(list[object], before), cast(list[object], after), path
        )
    return f"{path}: {str(before)[:160]!r} != {str(after)[:160]!r}"


def _dictionary_difference(
    before: dict[str, object], after: dict[str, object], path: str
) -> str:
    if before.keys() != after.keys():
        return f"{path}: keys changed"
    for key in before:
        if before[key] != after[key]:
            return _first_difference(before[key], after[key], f"{path}.{key}")
    return f"{path}: equal"


def _rows_difference(before: list[object], after: list[object], path: str) -> str:
    if len(before) != len(after):
        return f"{path}: row count changed"
    for index, (old, new) in enumerate(zip(before, after, strict=True)):
        if old != new:
            return _first_difference(old, new, f"{path}[{index}]")
    return f"{path}: equal"


def untouched_dependencies(project: Path) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    design = AltiumDesign.from_prjpcb(
        project, load_mode=AltiumProjectLoadMode.METADATA_ONLY
    )
    assert design.project is not None
    schematics = {
        path.resolve()
        for path in (
            *design.project.get_reachable_schdoc_paths(),
            *design.project.get_saved_structure_schdoc_paths(),
        )
    }
    if any(not path.is_file() for path in schematics):
        raise ValueError("Untouched project requires existing schematic sources")
    files = set(_project_files(project, design, schematic_paths=schematics))
    declared = {
        path
        for path in declared_project_paths(project)
        if path.suffix.casefold() != ".harness"
    }
    auxiliary = {
        project.with_suffix(suffix) for suffix in (".Annotation", ".PrjPcbStructure")
    }
    files.update(path for path in auxiliary if path.is_file())
    missing = tuple(sorted(path for path in declared | auxiliary if not path.is_file()))
    return tuple(sorted(files)), missing


def capture_untouched(project: Path) -> _UntouchedBaseline:
    paths, missing = untouched_dependencies(project)
    design = AltiumDesign.from_prjpcb(project)
    prepared = AltiumPreparedDesign(design, definition_id="untouched-design")
    view = prepared.compiled_view.to_dto()
    if prepared.source_trace.gaps:
        raise ValueError("Incomplete untouched child source/identity coverage")
    for definition in view.definitions:
        if not isinstance(definition.source, DesignSource):
            raise ValueError("Untouched child source must be a Design")
        # Graphical association issues are retained and compared in full, not
        # treated as permission to edit or complete electrical source coverage.
    compiled = _normalized_compiled(design.compile(), project).to_dict()
    return _UntouchedBaseline(
        project,
        {path: sha256(path.read_bytes()).hexdigest() for path in paths},
        missing,
        compiled,
        _normalized_view(view, project),
    )


def _relative_text(value: str, project: Path) -> str:
    path = Path(value.replace("\\", "/"))
    absolute = path if path.is_absolute() else project.parent / path
    return Path(os.path.relpath(absolute, project.parent)).as_posix()


def _diagnostics(
    rows: tuple[AltiumCompileDiagnostic, ...],
) -> tuple[AltiumCompileDiagnostic, ...]:
    if any(
        row.severity == "error" and row.code != "sheet_entry_not_linked_to_port"
        for row in rows
    ):
        raise ValueError("Untouched child has an unsupported compilation diagnostic")
    return tuple(
        sorted(
            rows,
            key=lambda row: (row.code, row.source_id or "", row.message, row.severity),
        )
    )


def _normalized_compiled(
    compiled: AltiumCompiledDesign, project: Path
) -> AltiumCompiledDesign:
    def source_path(value: str | None) -> str | None:
        return _relative_text(value, project) if value is not None else None

    return replace(
        compiled,
        source_path=source_path(compiled.source_path),
        diagnostics=_diagnostics(compiled.diagnostics),
        annotation=replace(
            compiled.annotation,
            path=source_path(compiled.annotation.path),
            diagnostics=_diagnostics(compiled.annotation.diagnostics),
        ),
        logical_documents=tuple(
            replace(
                row,
                source_path=_relative_text(row.source_path, project),
                diagnostics=_diagnostics(row.diagnostics),
            )
            for row in compiled.logical_documents
        ),
        physical_documents=tuple(
            replace(
                row,
                source_path=_relative_text(row.source_path, project),
                diagnostics=_diagnostics(row.diagnostics),
            )
            for row in compiled.physical_documents
        ),
        sheet_symbols=tuple(
            replace(
                row,
                child_source_path=source_path(row.child_source_path),
                diagnostics=_diagnostics(row.diagnostics),
            )
            for row in compiled.sheet_symbols
        ),
        physical_sheet_symbols=tuple(
            replace(row, child_source_path=source_path(row.child_source_path))
            for row in compiled.physical_sheet_symbols
        ),
        components=tuple(
            replace(row, diagnostics=_diagnostics(row.diagnostics))
            for row in compiled.components
        ),
        nets=tuple(
            replace(row, diagnostics=_diagnostics(row.diagnostics))
            for row in compiled.nets
        ),
    )


def _normalized_view(view: CompiledViewC0, project: Path) -> CompiledViewC0:
    def key(value: SchematicSourceKey) -> SchematicSourceKey:
        return replace_struct(
            value, document_path=_relative_text(value.document_path, project)
        )

    def issue(value: LocalIssue) -> LocalIssue:
        if isinstance(value.source_key, SchematicSourceKey):
            return replace_struct(value, source_key=key(value.source_key))
        return value

    def query_issue(value: QueryIssue) -> QueryIssue:
        if value.source is not UNSET and isinstance(
            value.source.source_key, SchematicSourceKey
        ):
            return replace_struct(
                value,
                source=replace_struct(
                    value.source, source_key=key(value.source.source_key)
                ),
            )
        return value

    definitions = []
    for definition in view.definitions:
        assert isinstance(definition.source, DesignSource)
        source = definition.source
        graph = source.schematic_graph
        naming = []
        for row in source.net_naming:
            origin = row.origin
            if (
                isinstance(origin, KnownNamingOrigin)
                and origin.winning_field is not UNSET
            ):
                origin = replace_struct(
                    origin,
                    winning_field=replace_struct(
                        origin.winning_field,
                        source_key=key(origin.winning_field.source_key),
                    ),
                )
            naming.append(replace_struct(row, origin=origin))
        graph = replace_struct(
            graph,
            pages=[
                replace_struct(
                    row, document_path=_relative_text(row.document_path, project)
                )
                for row in graph.pages
            ],
            fields=[
                replace_struct(row, source_key=key(row.source_key))
                for row in graph.fields
            ],
            source_bindings=[
                replace_struct(
                    row,
                    source_key=key(row.source_key),
                    issues=[issue(item) for item in row.issues],
                )
                for row in graph.source_bindings
            ],
            issues=[issue(row) for row in graph.issues],
            naming_gaps=[
                replace_struct(row, source_key=key(row.source_key))
                if row.source_key is not UNSET
                else row
                for row in graph.naming_gaps
            ],
        )
        source = replace_struct(
            source,
            project_path=_relative_text(source.project_path, project),
            net_naming=naming,
            schematic_graph=graph,
        )
        definitions.append(replace_struct(definition, source=source))
    return replace_struct(
        view, definitions=definitions, issues=[query_issue(row) for row in view.issues]
    )
