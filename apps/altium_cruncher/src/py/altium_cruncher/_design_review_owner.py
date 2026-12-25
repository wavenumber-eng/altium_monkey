"""Keep the actual public source owner alive through one review operation."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path
import time
from types import MappingProxyType
from typing import TYPE_CHECKING

from altium_monkey import AltiumCompilation
from altium_monkey.altium_mbsdoc import AltiumMbsDoc
from altium_monkey.altium_prjmbd import AltiumPrjMbd, PrjMbdMember
from altium_monkey.altium_schematic_graphics import (
    PreparedSchematicGraphics,
    SchematicGraphicsOptions,
)
from altium_monkey.altium_schematic_contract import (
    SchematicContractLimits,
    resolve_limits,
)
from altium_monkey.altium_system import AltiumSystem
from altium_monkey.altium_schematic_text import SchematicTextRecord
from altium_monkey.sch_compiled_design.generated import models as dto

from ._design_review_inventory import GraphicsRequest
from ._design_review_pcb import _PreparedBoards, prepare_boards

if TYPE_CHECKING:
    from ._design_review_console import DesignReviewUI


@dataclass(frozen=True, slots=True)
class _PcbDesignContext:
    """A PCB's Design: its project parameters and its selected variant,
    which the board's Fab context names apart (``ContextOptions.variant``)."""

    definition_ref: str
    entry_path: Path
    project_parameters: Mapping[str, str]
    variant: str | None = None


@dataclass(frozen=True, slots=True)
class PreparedReview:
    compilation: AltiumCompilation
    system: AltiumSystem | None
    root_definition_ref: str
    system_documents: tuple[PrjMbdMember, ...] | None
    _pcb_sources: _PreparedBoards
    _dto: dto.CompilationC0 | None = None
    _definitions_by_id: Mapping[str, dto.CompilationDefinition] | None = None
    _verified_system_compilation: AltiumCompilation | None = None
    prjmbd: AltiumPrjMbd | None = None
    mbsdoc: AltiumMbsDoc | None = None

    def compilation_dto(self) -> dto.CompilationC0:
        """Return the cached CompilationC0 DTO without per-call re-deserialization."""
        return self._dto if self._dto is not None else self.compilation.to_dto()

    def _definition_map(
        self, data: dto.CompilationC0
    ) -> Mapping[str, dto.CompilationDefinition]:
        if self._definitions_by_id is not None:
            return self._definitions_by_id
        return {row.id: row for row in data.definitions}

    def declared_system_documents(self) -> tuple[PrjMbdMember, ...] | None:
        return self.system_documents

    def pcb_design_context(self, definition_ref: str) -> _PcbDesignContext:
        data = self.compilation_dto()
        definition = self._definition_map(data).get(definition_ref)
        if definition is None or definition.kind != "design":
            raise StopIteration(definition_ref)
        if not isinstance(definition.source, dto.CompilationDesignSource):
            raise ValueError("PCB context requires its actual prepared Design entry")
        entry = Path(definition.source.entry_path)
        self._verify_pcb_owner(definition_ref, entry)
        parameters, variant = _pcb_project_metadata(definition, entry)
        return _PcbDesignContext(
            definition_ref, entry, MappingProxyType(parameters), variant
        )

    def _verify_pcb_owner(self, definition_ref: str, entry: Path) -> None:
        if self.system is not None:
            if self.system.project_for_definition(definition_ref) != entry:
                raise ValueError("PCB context contradicts the retained child Design")
            self.system.prepared_design_for_definition(definition_ref)
        elif definition_ref != self.root_definition_ref:
            raise ValueError("PCB context is not the actual natural Design root")

    def schematic_source_json(
        self,
        definition_ref: str,
        document_path: str,
        *,
        limits: SchematicContractLimits | None = None,
    ) -> bytes:
        if self.system is not None:
            return self.system.prepared_design_for_definition(
                definition_ref
            ).schematic_source_json(document_path, limits=limits)
        if definition_ref != self.root_definition_ref:
            raise ValueError("source export definition is not the prepared Design root")
        return self.compilation.schematic_source_json(document_path, limits=limits)

    def schematic_text_records(
        self,
        definition_ref: str,
        document_path: str,
        *,
        limits: SchematicContractLimits | None = None,
    ) -> tuple[SchematicTextRecord, ...]:
        if self.system is not None:
            return self.system.prepared_design_for_definition(
                definition_ref
            ).schematic_text_records(
                document_path,
                limits=limits,
            )
        if definition_ref != self.root_definition_ref:
            raise ValueError("text export definition is not the prepared Design root")
        return self.compilation.schematic_text_records(document_path, limits=limits)

    def schematic_graphics(
        self,
        request: GraphicsRequest,
        *,
        limits: SchematicContractLimits | None = None,
        options: SchematicGraphicsOptions | None = None,
    ) -> PreparedSchematicGraphics:
        data = self.compilation_dto()
        definition = _selected_definition(
            data, request.instance_path, self._definition_map(data)
        )
        if definition.id != request.definition_ref:
            raise ValueError(
                "graphics request definition contradicts the prepared occurrence"
            )
        _check_page(definition, request)
        if self.system is not None:
            if (
                self.system.compilation is not self._verified_system_compilation
                and self.system.compilation.to_dto() != data
            ):
                raise ValueError(
                    "System graphics owner contradicts the published Compilation snapshot"
                )
            return self.system.schematic_graphics(
                request.realized_page_ref,
                instance_path=request.instance_path,
                limits=limits,
            )
        if request.instance_path or request.definition_ref != self.root_definition_ref:
            raise ValueError("graphics request is not the prepared natural Design root")
        if options is not None:
            return self.compilation.schematic_graphics_with_options(
                request.realized_page_ref, options, limits=limits
            )
        return self.compilation.schematic_graphics(
            request.realized_page_ref, limits=limits
        )


def _pcb_project_metadata(
    definition: dto.CompilationDefinition, entry: Path
) -> tuple[dict[str, str], str | None]:
    parameters: dict[str, str] = {}
    variant: str | None = None
    if isinstance(definition.project, dto.CompilationProject):
        if (
            isinstance(definition.project.entry_path, str)
            and Path(definition.project.entry_path) != entry
        ):
            raise ValueError("PCB project entry contradicts its prepared source")
        parameters.update(definition.project.parameters)
        if isinstance(definition.selected_variant, str) and definition.selected_variant:
            variant = definition.selected_variant
    return parameters, variant


def _selected_definition(
    value: dto.CompilationC0,
    path: tuple[str, ...],
    definitions: Mapping[str, dto.CompilationDefinition] | None = None,
) -> dto.CompilationDefinition:
    lookup = (
        definitions
        if definitions is not None
        else {row.id: row for row in value.definitions}
    )
    selected = lookup[value.root_definition_ref]
    for token in path:
        instance = next((row for row in selected.instances if row.id == token), None)
        if instance is None or not isinstance(instance.definition_ref, str):
            raise ValueError("graphics occurrence path does not traverse a Design")
        selected = lookup[instance.definition_ref]
    return selected


def _check_page(
    definition: dto.CompilationDefinition, request: GraphicsRequest
) -> None:
    if definition.kind != "design" or not isinstance(
        definition.schematic, dto.CompilationSchematic
    ):
        raise ValueError("schematic graphics requires a prepared Design page")
    page = next(
        (
            row
            for row in definition.schematic.pages
            if row.id == request.realized_page_ref
        ),
        None,
    )
    if (
        page is None
        or page.document_path != request.document_path
        or page.physical_document_key != request.physical_document_key
    ):
        raise ValueError("graphics request contradicts the exact prepared page scope")


def _load_optional_system_sources(
    input_file: Path,
) -> tuple[AltiumPrjMbd | None, AltiumMbsDoc | None]:
    try:
        prjmbd = AltiumPrjMbd.from_file(input_file)
    except (OSError, ValueError):
        return None, None
    member = prjmbd.system_design_member
    if (
        member is None
        or not member.exists
        or member.resolved_path is None
        or not member.resolved_path.is_file()
    ):
        return prjmbd, None
    try:
        mbsdoc = AltiumMbsDoc.from_file(member.resolved_path)
    except (OSError, ValueError):
        mbsdoc = None
    return prjmbd, mbsdoc


def _quick_project_preview(input_file: Path) -> str:
    """Read lightweight project member counts in <2ms so compile status is informative."""
    suffix = input_file.suffix.casefold()
    if suffix != ".prjpcb":
        return input_file.name
    try:
        text = input_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return input_file.name
    sch_count = 0
    pcb_count = 0
    for line in text.splitlines():
        if line.startswith("DocumentPath="):
            doc = line.split("=", 1)[1].strip().casefold()
            if doc.endswith(".schdoc"):
                sch_count += 1
            elif doc.endswith(".pcbdoc"):
                pcb_count += 1
    parts: list[str] = []
    if sch_count:
        parts.append(f"{sch_count} schematic(s)")
    if pcb_count:
        parts.append(f"{pcb_count} PCB(s)")
    if not parts:
        return input_file.name
    return f"{input_file.name} ({', '.join(parts)})"


def _format_size(num_bytes: int) -> str:
    if num_bytes >= 1_048_576:
        return f"{num_bytes / 1_048_576:.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


def _report_compiled_schematics(
    ui: DesignReviewUI, dto_data: dto.CompilationC0, t_compile: float
) -> None:
    total_pages = sum(
        len(d.schematic.pages)
        for d in dto_data.definitions
        if isinstance(d.schematic, dto.CompilationSchematic)
    )
    total_comps = sum(
        sum(1 for row in d.instances if isinstance(row.component, dto.CompilationComponent))
        for d in dto_data.definitions
        if d.kind == "design"
    )
    total_nets = sum(len(d.nets) for d in dto_data.definitions if d.kind == "design")
    ui.step_ok(
        "Compiled schematics",
        f"{total_pages} page(s), {total_comps} component(s), {total_nets} net(s)",
        elapsed_s=time.perf_counter() - t_compile,
    )


def prepare_review(
    input_file: Path,
    *,
    limits: SchematicContractLimits | None = None,
    ui: DesignReviewUI | None = None,
) -> PreparedReview:
    active = resolve_limits(limits)
    system = None
    documents = None
    verified_system_comp: AltiumCompilation | None = None
    prjmbd: AltiumPrjMbd | None = None
    mbsdoc: AltiumMbsDoc | None = None
    t_compile = time.perf_counter()
    if input_file.suffix.casefold() == ".prjmbd":
        if ui is not None:
            ui.step_info("Compiling multi-board system", input_file.name)
        system = AltiumSystem.from_file(input_file)
        verified_system_comp = system.compilation
        dto_data = verified_system_comp.to_dto()
        compilation = AltiumCompilation(dto_data, limits=active)
        documents = system.declared_system_documents()
        prjmbd, mbsdoc = _load_optional_system_sources(input_file)
    else:
        preview = _quick_project_preview(input_file)
        if ui is not None:
            with ui.spinner(f"Compiling schematics: {preview}..."):
                compilation = AltiumCompilation.from_file(input_file, limits=active)
        else:
            compilation = AltiumCompilation.from_file(input_file, limits=active)
        dto_data = compilation.to_dto()

    if ui is not None:
        _report_compiled_schematics(ui, dto_data, t_compile)

    def _on_board(
        idx: int,
        total: int,
        name: str,
        size: int,
        elapsed: float | None,
        error: str | None,
    ) -> None:
        if ui is None:
            return
        if error is not None:
            ui.step_warn(f"PCB [{idx}/{total}] missing:", name)
        else:
            ui.step_ok(
                f"Loaded PCB [{idx}/{total}]",
                f"{name} ({_format_size(size)})",
                elapsed_s=elapsed,
            )

    boards = prepare_boards(
        dto_data,
        active,
        on_load_board=_on_board if ui is not None else None,
        spinner_factory=ui.spinner if ui is not None else None,
    )
    defs_by_id = MappingProxyType({row.id: row for row in dto_data.definitions})
    return PreparedReview(
        compilation,
        system,
        dto_data.root_definition_ref,
        documents,
        boards,
        _dto=dto_data,
        _definitions_by_id=defs_by_id,
        _verified_system_compilation=verified_system_comp,
        prjmbd=prjmbd,
        mbsdoc=mbsdoc,
    )
