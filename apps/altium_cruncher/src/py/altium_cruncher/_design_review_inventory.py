"""Bounded review requests over public checked compilation relationships."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
)
from altium_monkey.sch_compiled_design.generated import models as dto
from altium_monkey.altium_prjmbd import PrjMbdMember, PrjMbdMemberKind

from .contracts.generated.design_review_manifest import ReviewArtifactC2
from ._schematic_output_names import page_svg_filename

SYSTEM_DRAWING_LIMITATION = (
    "System drawing inventory is not yet exposed by the retained public API; "
    "System schematic and assembly graphics are not included."
)


@dataclass(frozen=True, slots=True)
class SourceDocumentExport:
    definition_ref: str
    document_path: str
    file: str


@dataclass(frozen=True, slots=True)
class GraphicsRequest:
    definition_ref: str
    instance_path: tuple[str, ...]
    realized_page_ref: str
    document_path: str
    physical_document_key: str
    file: str
    paint_ir: str
    bindings: str
    diagnostics: str

    def paths(self) -> tuple[str, str, str, str]:
        return self.file, self.paint_ir, self.bindings, self.diagnostics


@dataclass(frozen=True, slots=True)
class PcbGraphicsRequest:
    definition_ref: str
    document_path: str
    output_dir: str

    @property
    def file(self) -> str:
        return self.output_dir + "/manifest.json"

    @property
    def diagnostics(self) -> str:
        return self.output_dir + "/report.json"


@dataclass(frozen=True, slots=True)
class ReviewPlan:
    root_definition_ref: str
    artifacts: tuple[ReviewArtifactC2, ...]
    issues: tuple[str, ...]
    source_exports: tuple[SourceDocumentExport, ...]
    graphics_requests: tuple[GraphicsRequest, ...]
    notes_exports: tuple[SourceDocumentExport, ...]
    pcb_context_exports: tuple[SourceDocumentExport, ...]
    pcb_graphics_requests: tuple[PcbGraphicsRequest, ...] = ()


def build_review_plan(
    value: dto.CompilationC0,
    limits: SchematicContractLimits,
    *,
    system_documents: Sequence[PrjMbdMember] | None = None,
) -> ReviewPlan:
    artifacts, issues = build_review_inventory(value, limits)
    exports = _source_exports(value)
    _apply_source_exports(artifacts, exports)
    notes = _notes_exports(value)
    _apply_notes_exports(artifacts, notes)
    if system_documents is not None:
        _append_system_drawings(value, artifacts, issues, system_documents, limits)
    return ReviewPlan(
        value.root_definition_ref,
        tuple(artifacts),
        tuple(issues),
        exports,
        _graphics_requests(value, artifacts),
        notes,
        _pcb_context_exports(value),
        _pcb_graphics_requests(value),
    )


def _pcb_graphics_requests(value: dto.CompilationC0) -> tuple[PcbGraphicsRequest, ...]:
    return tuple(
        PcbGraphicsRequest(
            definition.id,
            document,
            f"pcb_graphics/d{definition_ordinal:04d}-b{board_ordinal:04d}",
        )
        for definition_ordinal, definition in enumerate(value.definitions)
        if definition.kind == "design"
        for board_ordinal, document in enumerate(
            sorted({row.document_path for row in definition.boards})
        )
    )


def _pcb_context_exports(value: dto.CompilationC0) -> tuple[SourceDocumentExport, ...]:
    return tuple(
        SourceDocumentExport(
            definition.id,
            document,
            f"pcb_context/d{definition_ordinal:04d}-b{board_ordinal:04d}.routing_context.json",
        )
        for definition_ordinal, definition in enumerate(value.definitions)
        if definition.kind == "design"
        for board_ordinal, document in enumerate(
            sorted({row.document_path for row in definition.boards})
        )
    )


def _apply_notes_exports(
    artifacts: list[ReviewArtifactC2], exports: tuple[SourceDocumentExport, ...]
) -> None:
    paths = {(row.definition_ref, row.document_path): row.file for row in exports}
    for index, row in enumerate(artifacts):
        if row["kind"] != "notes":
            continue
        document = row.get("document_path")
        file = paths.get((row["definition_ref"], document or ""))
        if file is not None and document is not None:
            artifacts[index] = {
                "kind": "notes",
                "definition_ref": row["definition_ref"],
                "document_path": document,
                "status": "written",
                "file": file,
            }


def _notes_exports(value: dto.CompilationC0) -> tuple[SourceDocumentExport, ...]:
    return tuple(
        SourceDocumentExport(
            definition.id,
            document,
            f"notes/d{definition_ordinal:04d}-s{source_ordinal:04d}.notes.json",
        )
        for definition_ordinal, definition in enumerate(value.definitions)
        if definition.kind == "design"
        for source_ordinal, document in enumerate(
            sorted({row.document_path for row in _pages(definition)})
        )
    )


def _graphics_requests(
    value: dto.CompilationC0, artifacts: Sequence[ReviewArtifactC2]
) -> tuple[GraphicsRequest, ...]:
    definitions = {row.id: row for row in value.definitions}
    requests: list[GraphicsRequest] = []
    used_names: set[str] = set()
    for row in artifacts:
        if row["kind"] != "schematic_graphics":
            continue
        page_ref, path = row.get("realized_page_ref"), row.get("instance_path")
        if page_ref is None or path is None:
            raise ValueError(
                "planned schematic graphics requires a realized occurrence"
            )
        page = next(
            page
            for page in _pages(definitions[row["definition_ref"]])
            if page.id == page_ref
        )
        file = page_svg_filename(page, index=len(requests) + 1, used_names=used_names)
        stem = f"schematic_graphics/{file[:-4]}"
        requests.append(
            GraphicsRequest(
                row["definition_ref"],
                tuple(path),
                page_ref,
                page.document_path,
                page.physical_document_key,
                f"{stem}.svg",
                f"{stem}.paint_ir.json",
                f"{stem}.bindings.json",
                f"{stem}.diagnostics.json",
            )
        )
    return tuple(requests)


def _apply_source_exports(
    artifacts: list[ReviewArtifactC2], exports: tuple[SourceDocumentExport, ...]
) -> None:
    sources = {(row.definition_ref, row.document_path): row.file for row in exports}
    for index, row in enumerate(artifacts):
        document = row.get("document_path")
        file = sources.get((row["definition_ref"], document or ""))
        if (
            row["kind"] == "source_document_json"
            and file is not None
            and document is not None
        ):
            artifacts[index] = {
                "kind": "source_document_json",
                "definition_ref": row["definition_ref"],
                "document_path": document,
                "status": "written",
                "file": file,
            }


def _append_system_drawings(
    value: dto.CompilationC0,
    artifacts: list[ReviewArtifactC2],
    issues: list[str],
    documents: Sequence[PrjMbdMember],
    limits: SchematicContractLimits,
) -> None:
    root = next(row for row in value.definitions if row.id == value.root_definition_ref)
    if root.kind != "system":
        raise ValueError("System declaration context requires a System root")
    issues.remove(SYSTEM_DRAWING_LIMITATION)
    for row in _system_drawing_outcomes(root.id, documents):
        _append(artifacts, row, limits)
    if any(row.kind == "system" and row.id != root.id for row in value.definitions):
        issues.append(
            "Nested System drawing inventory is unavailable; nested System graphics are not included."
        )


def _source_exports(value: dto.CompilationC0) -> tuple[SourceDocumentExport, ...]:
    return tuple(
        SourceDocumentExport(
            definition.id,
            document,
            f"source_documents/d{definition_ordinal:04d}-s{source_ordinal:04d}.schdoc.json",
        )
        for definition_ordinal, definition in enumerate(value.definitions)
        if definition.kind == "design"
        for source_ordinal, document in enumerate(
            sorted({row.document_path for row in _pages(definition)})
        )
    )


def _system_drawing_outcomes(
    root: str, documents: Sequence[PrjMbdMember]
) -> Iterator[ReviewArtifactC2]:
    seen: set[tuple[str, str | None]] = set()
    for member in documents:
        if not member.altium_visible or member.kind not in {
            PrjMbdMemberKind.SYSTEM_DESIGN,
            PrjMbdMemberKind.ASSEMBLY,
        }:
            raise ValueError(
                "System document context contains a non-visible or non-drawing declaration"
            )
        kind = (
            "system_schematic"
            if member.kind == PrjMbdMemberKind.SYSTEM_DESIGN
            else "system_assembly"
        )
        path = (
            str(member.resolved_path)
            if member.resolved_path is not None
            else member.normalized_path or member.authored_path or None
        )
        if (kind, path) in seen:
            continue
        seen.add((kind, path))
        row: ReviewArtifactC2 = {
            "kind": kind,
            "definition_ref": root,
            "status": "unavailable",
            "reason": _drawing_reason(member),
        }
        if path is not None:
            row["document_path"] = path
        yield row


def _drawing_reason(member: PrjMbdMember) -> str:
    if member.exists is False:
        state = "The declared document was missing when the project was prepared."
    elif member.exists is None:
        state = "Document existence/path resolution was unavailable when the project was prepared."
    else:
        state = "The declaration was retained; drawing/assembly parsing is not claimed."
    return f"System drawing rendering is not supported. {state}"


def compilation_entry(value: dto.CompilationC0) -> str:
    root = next(row for row in value.definitions if row.id == value.root_definition_ref)
    if isinstance(root.source, dto.CompilationDesignSource):
        return root.source.entry_path
    if isinstance(root.source, dto.SystemSource):
        return root.source.project_path
    raise ValueError("review requires a prepared root source entry path")


def _pages(definition: dto.CompilationDefinition) -> list[dto.CompilationPage]:
    source = definition.schematic
    return source.pages if isinstance(source, dto.CompilationSchematic) else []


def _children(definition: dto.CompilationDefinition) -> list[str]:
    return [
        row.definition_ref
        for row in definition.instances
        if isinstance(row.definition_ref, str)
    ]


def _occurrences(
    value: dto.CompilationC0,
) -> Iterator[tuple[list[str], dto.CompilationDefinition]]:
    definitions = {row.id: row for row in value.definitions}
    pending = [([], value.root_definition_ref)]
    while pending:
        path, ref = pending.pop()
        owner = definitions[ref]
        yield path, owner
        pending.extend(
            (path + [row.id], row.definition_ref)
            for row in reversed(owner.instances)
            if isinstance(row.definition_ref, str)
        )


def build_review_inventory(
    value: dto.CompilationC0, limits: SchematicContractLimits
) -> tuple[list[ReviewArtifactC2], list[str]]:
    artifacts = _definition_inventory(value, limits)
    for path, owner in _occurrences(value):
        for page in _pages(owner):
            _append(
                artifacts,
                {
                    "kind": "schematic_graphics",
                    "definition_ref": owner.id,
                    "instance_path": path,
                    "realized_page_ref": page.id,
                    "document_path": page.document_path,
                    "status": "unavailable",
                    "reason": "Prepared schematic Paint IR and bindings production is not yet supported.",
                },
                limits,
            )
    issues = (
        [SYSTEM_DRAWING_LIMITATION]
        if any(row.kind == "system" for row in value.definitions)
        else []
    )
    return artifacts, issues


def _definition_inventory(
    value: dto.CompilationC0, limits: SchematicContractLimits
) -> list[ReviewArtifactC2]:
    artifacts: list[ReviewArtifactC2] = []
    for definition in value.definitions:
        if definition.kind != "design":
            continue
        for document in sorted({row.document_path for row in _pages(definition)}):
            for kind in ("source_document_json", "notes"):
                reason = (
                    "Owned schematic note extraction is not yet supported."
                    if kind == "notes"
                    else "Owned schematic source-document export is not yet supported."
                )
                _append(
                    artifacts,
                    {
                        "kind": kind,
                        "definition_ref": definition.id,
                        "document_path": document,
                        "status": "unavailable",
                        "reason": reason,
                    },
                    limits,
                )
        for document in sorted({row.document_path for row in definition.boards}):
            for kind in (
                "source_document_json",
                "pcb_rules_and_classes",
                "pcb_graphics",
            ):
                _append(
                    artifacts,
                    {
                        "kind": kind,
                        "definition_ref": definition.id,
                        "document_path": document,
                        "status": "unavailable",
                        "reason": "Owned PCB source and placement context export is not yet supported.",
                    },
                    limits,
                )
    return artifacts


def _append(
    rows: list[ReviewArtifactC2], row: ReviewArtifactC2, limits: SchematicContractLimits
) -> None:
    rows.append(row)
