"""Derived historical query view of a complete compilation product."""

from __future__ import annotations

from collections.abc import Sequence

from msgspec import UNSET, UnsetType

from .sch_compiled_design.generated import models as dto


def definition_for(
    value: dto.CompilationC0, path: Sequence[str]
) -> dto.CompilationDefinition:
    definitions = {row.id: row for row in value.definitions}
    current = definitions.get(value.root_definition_ref)
    if current is None:
        raise ValueError("root definition unavailable")
    for token in path:
        instance = next((row for row in current.instances if row.id == token), None)
        if instance is None or not isinstance(instance.definition_ref, str):
            raise ValueError("occurrence path does not traverse a composite instance")
        current = definitions.get(instance.definition_ref)
        if current is None:
            raise ValueError("child definition unavailable")
    return current


def pages_for(definition: dto.CompilationDefinition) -> list[dto.CompilationPage]:
    schematic = definition.schematic
    return schematic.pages if isinstance(schematic, dto.CompilationSchematic) else []


def page_for(
    definition: dto.CompilationDefinition, page_ref: str
) -> dto.CompilationPage:
    page = next((row for row in pages_for(definition) if row.id == page_ref), None)
    if page is None:
        raise ValueError("realized page reference unavailable")
    return page


def project_view(value: dto.CompilationC0) -> dto.CompiledViewC0:
    return dto.CompiledViewC0(
        schema="altium_monkey.compiled_view.c0",
        root_definition_ref=value.root_definition_ref,
        definitions=[
            dto.CompiledDefinition(
                id=row.id,
                instances=[
                    dto.StructuralInstance(
                        id=item.id, definition_ref=item.definition_ref
                    )
                    for item in row.instances
                ],
                terminals=[
                    dto.StructuralTerminal(id=item.id, instance_ref=item.instance_ref)
                    for item in row.terminals
                ],
                nets=[
                    dto.StructuralNet(id=item.id, name=item.name, members=item.members)
                    for item in row.nets
                ],
                net_bridges=row.net_bridges,
                bridged_groups=row.bridged_groups,
                source=_source(row),
            )
            for row in value.definitions
        ],
        issues=[project_issue(value, row) for row in value.issues],
    )


def project_issue(
    value: dto.CompilationC0, issue: dto.CompilationIssue
) -> dto.QueryIssue:
    physical_page: str | UnsetType = UNSET
    path = issue_path(issue)
    if isinstance(issue.realized_page_ref, str) and path is not None:
        owner = definition_for(value, path)
        if isinstance(owner.source, dto.CompilationDesignSource):
            physical_page = page_for(
                owner, issue.realized_page_ref
            ).physical_document_key
    return dto.QueryIssue(
        source=issue.source,
        target=issue.target,
        page_ref=physical_page,
        reason=issue.reason,
    )


def issue_path(issue: dto.CompilationIssue) -> list[str] | None:
    if isinstance(issue.source, dto.SourceOccurrence):
        return issue.source.instance_path
    if isinstance(issue.target, dto.NetOccurrence):
        return issue.target.instance_path
    return None


def _source(definition: dto.CompilationDefinition) -> dto.DefinitionSource | UnsetType:
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource):
        return source
    return dto.DesignSource(
        project_path=source.entry_path,
        components=[
            dto.ComponentInfo(
                instance_ref=row.id, designator=row.component.base.designator
            )
            for row in definition.instances
            if isinstance(row.component, dto.CompilationComponent)
        ],
        terminals=[
            dto.TerminalInfo(
                terminal_ref=row.id,
                hardware_designation=row.pin.hardware_designation,
                pin_name=row.pin.pin_name,
            )
            for row in definition.terminals
            if isinstance(row.pin, dto.CompilationPin)
        ],
        compile_context=source.compile_context,
        net_naming=[_naming(row) for row in definition.nets],
        schematic_graph=_source_graph(definition, source),
    )


def _source_graph(
    definition: dto.CompilationDefinition, source: dto.CompilationDesignSource
) -> dto.CompiledSchematicGraphB0:
    pages = {
        row.physical_document_key: dto.PageOccurrence(
            id=row.physical_document_key,
            physical_document_key=row.physical_document_key,
            document_path=row.document_path,
        )
        for row in pages_for(definition)
    }
    return dto.CompiledSchematicGraphB0(
        schema="altium_monkey.compiled_schematic_graph.b0",
        pages=list(pages.values()),
        fields=[
            dto.AuthoredField(
                source_key=row.source_key,
                field=row.field,
                raw_value=row.raw_value,
                contexts=[
                    dto.FieldContext(
                        page_ref=context.physical_document_key,
                        physical_document_key=context.physical_document_key,
                        net_ref=context.net_ref,
                        effective_value=context.effective_value,
                        removed=context.removed,
                    )
                    for context in row.contexts
                ],
            )
            for row in source.fields
        ],
        source_bindings=[
            dto.SourceBinding(
                source_key=row.source_key,
                page_ref=row.physical_document_key,
                physical_document_key=row.physical_document_key,
                targets=row.targets,
                issues=row.issues,
            )
            for row in source.source_bindings
        ],
        naming_gaps=source.naming_gaps,
        issues=definition.schematic.issues
        if isinstance(definition.schematic, dto.CompilationSchematic)
        else [],
    )


def _naming(net: dto.CompilationNet) -> dto.DesignNetNaming:
    naming = net.naming
    if not isinstance(naming, dto.NetNamingSummary):
        raise ValueError("Design source requires naming facts for every net")
    return dto.DesignNetNaming(
        net_ref=net.id,
        auto_named=naming.auto_named,
        aliases=naming.aliases,
        original_name=naming.original_name,
        override_name=naming.override_name,
        origin=naming.origin,
    )
