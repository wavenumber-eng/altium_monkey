"""Owned Design file preparation for the complete compilation product."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from os.path import abspath
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec

from ._compilation_schematic import prepare_schematic
from ._compiler_source import _CompilerDocumentSource
from ._owned_schematic_sources import (
    _RetainedSchematicSources,
    capture_schematic_sources,
)
from ._prepared_compiled_view import _prepare_compiled_view, _source_keys
from ._prepared_design_graph import (
    _prepare_canonical_design_graph,
    _prepared_sources,
    _PreparedDesignGraph,
)
from ._prepared_graphics_metadata import (
    PreparedGraphicsContext,
    capture_graphics_context,
)
from .altium_compiled_design_model import AltiumCompiledComponent, AltiumCompiledDesign
from .altium_design import (
    AltiumDesign,
    _bom_component_values,
    _PhysicalVariantIndex,
    _variant_field,
)
from .altium_prjpcb import _altium_path_for_host
from .altium_text_semantics import altium_name_key, trim_altium_whitespace
from .altium_schematic_refactor import _source_paths
from .sch_compiled_design.generated import models as dto

if TYPE_CHECKING:
    from ._compiled_terminal_trace import _ComponentBodyBinding
    from .altium_record_sch__pin import AltiumSchPin


@dataclass(frozen=True, slots=True)
class _OwnedDesignCompilation:
    value: dto.CompilationC0
    design: AltiumDesign
    compiled: AltiumCompiledDesign
    source_registration: _RetainedSchematicSources
    graphics_context: PreparedGraphicsContext


@dataclass(frozen=True, slots=True)
class _OwnedDesignContext:
    design: AltiumDesign
    compiled: AltiumCompiledDesign
    prepared: _PreparedDesignGraph
    sources: tuple[_CompilerDocumentSource, ...]
    paths: Mapping[str, str]
    previous: dto.CompiledDefinition
    project: dto.CompilationProject
    variants: tuple[dto.CompilationVariant, ...]
    boards: tuple[dto.CompilationBoard, ...]
    source_registration: _RetainedSchematicSources
    graphics_context: PreparedGraphicsContext


def capture_owned_design(
    owner: AltiumDesign,
    compiled: AltiumCompiledDesign,
    prepared: _PreparedDesignGraph,
    previous: dto.CompiledDefinition,
    entry: Path,
    *,
    source_registration: _RetainedSchematicSources | None = None,
) -> _OwnedDesignContext:
    """Freeze filesystem context while privately owned sources are being prepared."""
    if source_registration is None:
        source_registration = capture_schematic_sources(
            compiled,
            _prepared_sources(owner),
            {key: str(value) for key, value in _source_paths(owner, compiled).items()},
        )
    return _OwnedDesignContext(
        owner,
        compiled,
        prepared,
        source_registration.sources,
        source_registration.paths,
        previous,
        dto.CompilationProject(
            name=entry.stem,
            entry_path=str(entry),
            parameters={} if owner.project is None else dict(owner.project.parameters),
        ),
        tuple(_variants(owner, compiled, prepared)),
        tuple(_boards(owner)),
        source_registration,
        capture_graphics_context(owner, compiled, source_registration),
    )


def prepare_design_file(
    path: Path | str, *, variant: str | None = None
) -> _OwnedDesignCompilation:
    if variant is not None:
        raise ValueError("named variant file preparation is not supported")
    entry = Path(path).resolve()
    if entry.suffix.casefold() == ".prjpcb":
        owner = AltiumDesign.from_prjpcb(entry)
    elif entry.suffix.casefold() == ".schdoc":
        owner = AltiumDesign.from_schdoc(entry)
    else:
        raise ValueError("compilation file input must be SchDoc or PrjPcb")
    compiled = owner.compile()
    prepared = _prepare_canonical_design_graph(
        owner, definition_scope="schematic-refactor"
    )
    sources = _prepared_sources(owner)
    paths = {key: str(value) for key, value in _source_paths(owner, compiled).items()}
    source_registration = capture_schematic_sources(compiled, sources, paths)
    previous = _prepare_compiled_view(
        compiled,
        prepared,
        sources,
        paths,
        definition_id="design",
        project_path=str(entry),
    ).definitions[0]
    return project_owned_design(
        capture_owned_design(
            owner,
            compiled,
            prepared,
            previous,
            entry,
            source_registration=source_registration,
        )
    )


def project_owned_design(context: _OwnedDesignContext) -> _OwnedDesignCompilation:
    """Project this successful generation without reopening or resolving any files."""
    compiled, prepared = context.compiled, context.prepared
    previous, sources = context.previous, context.sources
    paths = dict(context.paths)
    if not isinstance(previous.source, dto.DesignSource):
        raise RuntimeError("prepared Design source projection unavailable")
    keys = _source_keys(sources, paths, compiled)
    issues = _coverage()
    components = _components(compiled, prepared)
    naming = _naming_by_ref(previous.source)
    schematic = prepare_schematic(
        compiled, prepared, sources, paths, keys, previous.source
    )
    definition = dto.CompilationDefinition(
        id=previous.id,
        kind="design",
        instances=[
            dto.CompilationInstance(id=row.id, component=components[row.id])
            for row in previous.instances
        ],
        terminals=_terminals(previous, prepared, issues),
        nets=[
            dto.CompilationNet(
                id=row.id,
                name=row.name,
                members=row.members,
                naming=naming[row.id],
            )
            for row in previous.nets
        ],
        net_bridges=previous.net_bridges,
        bridged_groups=previous.bridged_groups,
        project=context.project,
        selected_variant=None,
        variants=list(context.variants),
        source=_source(previous.source, compiled),
        schematic=schematic,
        boards=list(context.boards),
        issues=[*issues, *_admissions(compiled, prepared, keys, paths)],
    )
    value = dto.CompilationC0(
        schema="altium_monkey.compilation.c0",
        root_definition_ref=definition.id,
        definitions=[definition],
        issues=[],
    )
    return _OwnedDesignCompilation(
        value,
        context.design,
        compiled,
        context.source_registration,
        context.graphics_context,
    )


def _coverage() -> list[dto.CompilationDefinitionIssue]:
    return [
        dto.CompilationCoverageIssue(
            area="schematic",
            reason=(
                "Realization retains the existing admitted compiled graph inventory; excluded graphical bodies, "
                "untraced contacts and terminal-free source islands are not a complete all-source inventory."
            ),
        ),
        dto.CompilationCoverageIssue(
            area="components",
            reason=(
                "Canonical component admission retains the current qualified source identity proof; "
                "provider declared counts do not assert terminal, drawn-contact or PCB-pad completeness."
            ),
        ),
        dto.CompilationCoverageIssue(
            area="schematic",
            reason=(
                "Native option-source and annotation details are not fully represented in this compilation revision."
            ),
        ),
    ]


def component_facts(row: AltiumCompiledComponent) -> dto.CompilationComponent:
    return dto.CompilationComponent(
        base=dto.CompilationComponentBase(
            designator=row.physical_designator,
            logical_designator=row.logical_designator,
            value=row.value,
            description=row.description,
            library_ref=row.lib_reference,
            footprint=row.footprint,
            parameters=dict(row.parameters),
            fitted=True,
        ),
        includes_in_netlist=row.include_in_netlist,
        includes_in_bom=not row.exclude_from_bom,
        altium=dto.CompilationAltiumComponent(
            component_kind=row.component_kind,
            component_kind_value=row.component_kind_value,
            design_item_id=row.design_item_id,
            annotation_state=row.annotation_state,
            annotation_locked=row.annotation_locked,
            declared_pin_count=row.pin_count,
            declared_all_pin_count=row.all_pin_count,
            declared_subpart_count=row.part_count,
        ),
    )


def _components(
    compiled: AltiumCompiledDesign, prepared: _PreparedDesignGraph
) -> dict[str, dto.CompilationComponent]:
    proof = prepared.identity_proof
    if proof is None:
        raise RuntimeError("canonical Design identity proof unavailable")
    by_native = {row.id: row for row in compiled.components}
    return {
        canonical: component_facts(by_native[native])
        for native, canonical in proof.component_ids.items()
    }


def _terminals(
    previous: dto.CompiledDefinition,
    prepared: _PreparedDesignGraph,
    issues: list[dto.CompilationDefinitionIssue],
) -> list[dto.CompilationTerminal]:
    proof = prepared.identity_proof
    if proof is None:
        raise RuntimeError("canonical Design identity proof unavailable")
    descriptions: dict[str, dto.CompilationPin] = {}
    source_pins: dict[tuple[str, str], list[AltiumSchPin]] = defaultdict(list)
    for row in prepared.terminal_trace.terminals:
        source_pins[
            row.component.compiled_component_key, row.hardware_designation
        ].append(row.source_pin)
    for (component, designation), ref in proof.terminal_ids.items():
        descriptions[ref] = _pin_description(
            source_pins[component, designation], designation, ref, issues
        )
    return [
        dto.CompilationTerminal(
            id=row.id, instance_ref=row.instance_ref, pin=descriptions[row.id]
        )
        for row in previous.terminals
    ]


def _pin_description(
    pins: Sequence[AltiumSchPin],
    designation: str,
    ref: str,
    issues: list[dto.CompilationDefinitionIssue],
) -> dto.CompilationPin:
    names = {row.name or None for row in pins}
    electrical = {row.electrical_name for row in pins}
    if len(names) != 1 or len(electrical) != 1:
        issues.append(
            dto.CompilationCoverageIssue(
                area="terminals",
                reason=f"Conflicting or unavailable source descriptions for canonical terminal {ref}",
            )
        )
    return dto.CompilationPin(
        hardware_designation=designation,
        pin_name=_single_description(names),
        electrical_type=_single_description(electrical),
    )


def _single_description(values: Collection[str | None]) -> str | None:
    return next(iter(values)) if len(values) == 1 else None


def _naming_by_ref(source: dto.DesignSource) -> dict[str, dto.NetNamingSummary]:
    return {row.net_ref: _naming(row) for row in source.net_naming}


def _naming(row: dto.DesignNetNaming) -> dto.NetNamingSummary:
    return dto.NetNamingSummary(
        auto_named=row.auto_named,
        aliases=row.aliases,
        original_name=row.original_name,
        override_name=row.override_name,
        origin=row.origin,
    )


def _source(
    source: dto.DesignSource, compiled: AltiumCompiledDesign
) -> dto.CompilationDesignSource:
    graph = source.schematic_graph
    return dto.CompilationDesignSource(
        entry_path=source.project_path,
        compile_context=source.compile_context,
        fields=[
            dto.CompilationField(
                source_key=row.source_key,
                field=row.field,
                raw_value=row.raw_value,
                contexts=[
                    dto.CompilationFieldContext(
                        physical_document_key=context.physical_document_key,
                        net_ref=context.net_ref,
                        effective_value=context.effective_value,
                        removed=context.removed,
                    )
                    for context in row.contexts
                ],
            )
            for row in graph.fields
        ],
        source_bindings=[
            dto.CompilationSourceBinding(
                source_key=row.source_key,
                physical_document_key=row.physical_document_key,
                targets=row.targets,
                issues=row.issues,
            )
            for row in graph.source_bindings
        ],
        naming_gaps=graph.naming_gaps,
        diagnostics=_diagnostics(compiled),
    )


def _variants(
    owner: AltiumDesign, compiled: AltiumCompiledDesign, prepared: _PreparedDesignGraph
) -> list[dto.CompilationVariant]:
    if owner.project is None:
        return []
    catalog = owner.project.variants
    if not catalog:
        return []
    proof = prepared.identity_proof
    if proof is None:
        raise RuntimeError("canonical Design identity proof unavailable")
    project_parameters = dict(owner.project.parameters)
    output = []
    for name, declared in catalog.items():
        if not name or not name.strip():
            continue
        data, overrides = owner._bom_payload_variant(name)
        index = _PhysicalVariantIndex(data)
        issues = []
        changes = []
        if any(
            isinstance(row, Mapping)
            and _variant_field(row, "Kind") not in (None, "0", "1")
            for row in declared.get("variations", [])
        ):
            issues.append(
                dto.LocalIssue(
                    reason="Alternate-part variant effects require qualified part substitution"
                )
            )
        # Variant parameters ([ParameterV_N] sections) override document,
        # sheet-symbol and project values of the same name (Altium level 3).
        # An expression value would need evaluation, so it marks the variant.
        variant_parameters: dict[str, str] = {}
        for parameter_name, parameter_value in _variant_parameter_values(
            declared
        ).items():
            if parameter_value.startswith("="):
                issues.append(
                    dto.LocalIssue(
                        reason="Project-parameter variant expression requires qualified evaluation"
                    )
                )
            else:
                variant_parameters[parameter_name] = parameter_value
        for component in compiled.components:
            canonical = proof.component_ids.get(component.id)
            if canonical is None:
                continue
            variation = owner._component_variation(
                data,
                logical_unique_id=component.source_object_id,
                unique_id_path=component.source_unique_id_path,
                physical_designator=component.display_designator,
                variant_index=index,
            )
            if variation is not None and _variant_field(variation, "Kind") not in (
                None,
                "0",
                "1",
            ):
                issues.append(
                    dto.LocalIssue(
                        reason="Alternate-part variant effects require qualified part substitution"
                    )
                )
                break
            base_parameters = dict(component.parameters)
            base = _bom_component_values(
                base_parameters=base_parameters,
                base_value=component.value,
                base_description=component.description,
                base_footprint=component.footprint,
                project_parameters=project_parameters,
                variation=None,
                parameter_overrides={},
            )
            effective = _bom_component_values(
                base_parameters=base_parameters,
                base_value=component.value,
                base_description=component.description,
                base_footprint=component.footprint,
                project_parameters=project_parameters,
                variation=variation,
                parameter_overrides=overrides,
            )
            if effective.description != base.description:
                issues.append(
                    dto.LocalIssue(
                        reason="Component Description variant effects require a typed description change"
                    )
                )
            parameters = {
                key: value
                for key, value in effective.parameters.items()
                if base_parameters.get(key) != value
            }
            change = dto.CompilationVariantChange(
                instance_ref=canonical,
                fitted=False if effective.dnp else msgspec.UNSET,
                value=effective.value
                if effective.value != component.value
                else msgspec.UNSET,
                footprint=effective.footprint
                if effective.footprint != component.footprint
                else msgspec.UNSET,
                parameters=parameters or msgspec.UNSET,
            )
            if any(
                value is not msgspec.UNSET
                for value in (
                    change.fitted,
                    change.value,
                    change.footprint,
                    change.parameters,
                )
            ):
                changes.append(change)
        output.append(
            dto.CompilationVariant(
                name=name,
                parameters=variant_parameters,
                changes=changes,
                issues=issues,
            )
        )
    return output


def _variant_parameter_values(declared: Mapping[str, object]) -> dict[str, str]:
    """
    A variant's parameter values as Altium's variant parameter store keeps
    them: names compared without case, so the first spelling stays and the
    last value wins, and a whitespace-only value reads as empty.
    """
    values: dict[str, str] = {}
    spellings: dict[str, str] = {}
    rows = declared.get("parameters")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        name, value = row.get("Name"), row.get("Value")
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        spelling = spellings.setdefault(altium_name_key(name), name)
        values[spelling] = value if trim_altium_whitespace(value) else ""
    return values


def _boards(owner: AltiumDesign) -> list[dto.CompilationBoard]:
    if owner.project is None:
        return []
    if owner.project.filepath is None:
        raise RuntimeError("owned project has no entry path")
    # These are unprocessed declarations; do not follow filesystem/symlink state.
    paths = dict.fromkeys(
        abspath(owner.project.filepath.parent / _altium_path_for_host(row["path"]))
        for row in owner.project.documents
        if row["path"].casefold().endswith(".pcbdoc")
    )
    return [
        dto.CompilationUnavailableBoard(
            document_path=path,
            reason="PCB placement projection is not yet supplied by this file producer",
        )
        for path in paths
    ]


def _admissions(
    compiled: AltiumCompiledDesign,
    prepared: _PreparedDesignGraph,
    keys: dict[tuple[str, int], dto.SchematicSourceKey],
    paths: dict[str, str],
) -> list[dto.CompilationComponentAdmissionIssue]:
    proof = prepared.identity_proof
    if proof is None:
        raise RuntimeError("canonical Design identity proof unavailable")
    result: list[dto.CompilationComponentAdmissionIssue] = []
    bodies_by_component: dict[str, list[_ComponentBodyBinding]] = defaultdict(list)
    for body in prepared.terminal_trace.bodies:
        bodies_by_component[body.compiled_component_key].append(body)
    for row in compiled.components:
        if row.id in proof.component_ids:
            continue
        evidence = _admission_bodies(row, bodies_by_component[row.id], keys, paths)
        result.append(
            dto.CompilationComponentAdmissionIssue(
                reason="Compiled component has no admitted canonical source identity",
                physical_document_key=row.physical_document_id,
                source_bodies=evidence,
                known_component=component_facts(row),
            )
        )
    return result


def _admission_bodies(
    component: AltiumCompiledComponent,
    bodies: Sequence[_ComponentBodyBinding],
    keys: dict[tuple[str, int], dto.SchematicSourceKey],
    paths: dict[str, str],
) -> list[dto.CompilationAdmissionBody]:
    result: dict[bytes, dto.CompilationAdmissionBody] = {}
    represented: set[tuple[str, str, int]] = set()
    for body in bodies:
        key = keys.get((body.logical_document_key, id(body.source.record)))
        evidence = (
            dto.CompilationExactSource(source_key=key)
            if key is not None
            else dto.CompilationUnavailableSource(
                document_path=paths[body.logical_document_key],
                record_kind="component",
                observed_unique_id=body.source_component_key or None,
                reason="native body has no available portable source locator",
            )
        )
        row = dto.CompilationAdmissionBody(
            physical_document_key=body.physical_document_key, source=evidence
        )
        result[msgspec.json.encode(row)] = row
        represented.add(
            (
                body.physical_document_key,
                body.logical_document_key,
                body.source._source_ordinal,
            )
        )
    missing = [
        dto.CompilationAdmissionBody(
            physical_document_key=physical,
            source=dto.CompilationUnavailableSource(
                document_path=paths[logical],
                record_kind="component",
                observed_unique_id=None,
                reason="native body membership has no retained source record",
            ),
        )
        for physical, logical, ordinal, _ in component._managed_source_component_occurrences
        if (physical, logical, ordinal) not in represented
    ]
    return [*result.values(), *missing]


def _diagnostics(
    compiled: AltiumCompiledDesign,
) -> list[dto.CompilationNativeDiagnostic]:
    result = [
        dto.CompilationNativeDiagnostic(
            severity=row.severity,
            code=row.code,
            message=row.message,
            native_owner_kind="compile",
            native_owner_key=None,
            native_source_key=row.source_id,
        )
        for row in compiled.diagnostics
    ]
    result.extend(
        dto.CompilationNativeDiagnostic(
            severity=row.severity,
            code=row.code,
            message=row.message,
            native_owner_kind="annotation",
            native_owner_key=None,
            native_source_key=row.source_id,
        )
        for row in compiled.annotation.diagnostics
    )
    for kind, owners in (
        ("logical_document", compiled.logical_documents),
        ("physical_document", compiled.physical_documents),
        ("sheet_symbol", compiled.sheet_symbols),
        ("component", compiled.components),
        ("net", compiled.nets),
    ):
        for owner in owners:
            result.extend(
                dto.CompilationNativeDiagnostic(
                    severity=row.severity,
                    code=row.code,
                    message=row.message,
                    native_owner_kind=kind,
                    native_owner_key=owner.id,
                    native_source_key=row.source_id,
                )
                for row in owner.diagnostics
            )
    return result
