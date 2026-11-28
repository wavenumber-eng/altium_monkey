"""Complete System data over retained closure and owned child generations."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from .sch_compiled_design.generated import models as dto

if TYPE_CHECKING:
    from .altium_prepared_design import AltiumPreparedDesign
    from .altium_structural_graph import AltiumStructuralGraph


def project_system_compilation(
    graph: AltiumStructuralGraph,
    source: dto.SystemSource,
    project: dto.CompilationProject,
    children: Sequence[AltiumPreparedDesign],
) -> dto.CompilationC0:
    """Keep the existing root memberships and each distinct prepared definition."""
    root = graph.to_dto().definitions[0]
    definition = dto.CompilationDefinition(
        id=root.id,
        kind="system",
        instances=[
            dto.CompilationInstance(id=row.id, definition_ref=row.definition_ref)
            for row in root.instances
        ],
        terminals=[
            dto.CompilationTerminal(id=row.id, instance_ref=row.instance_ref)
            for row in root.terminals
        ],
        nets=[
            dto.CompilationNet(id=row.id, name=row.name, members=row.members)
            for row in root.nets
        ],
        net_bridges=root.net_bridges,
        bridged_groups=root.bridged_groups,
        project=project,
        selected_variant=None,
        variants=[],
        source=source,
        boards=[],
        issues=[],
    )
    return dto.CompilationC0(
        schema="altium_monkey.compilation.c0",
        root_definition_ref=root.id,
        definitions=[
            definition,
            *(
                row
                for child in children
                for row in child.compilation.to_dto().definitions
            ),
        ],
        issues=[
            *(dto.CompilationIssue(reason=reason) for reason in graph.gaps),
            dto.CompilationIssue(
                reason=(
                    "System project parameter metadata is not projected; the supplied "
                    "empty parameters map does not assert a complete project inventory."
                )
            ),
        ],
    )
