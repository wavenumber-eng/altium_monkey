"""Exact owned Design agreement and issue scope for a live graphics request."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ._compilation_projection import definition_for, issue_path
from ._prepared_graphics_encoding import report_bytes
from .altium_schematic_contract import SchematicContractLimits, enforce_collection_limit
from .sch_compiled_design.generated import models as dto

if TYPE_CHECKING:
    from ._compilation_file import _OwnedDesignCompilation
    from .altium_compilation import AltiumCompilation


def checked_instance_path(
    path: Sequence[str], limits: SchematicContractLimits
) -> tuple[str, ...]:
    if isinstance(path, (str, bytes)) or not isinstance(path, Sequence):
        raise TypeError("instance_path must be a sequence of identities")
    enforce_collection_limit(
        len(path),
        limits.max_hierarchy_levels,
        "/instance_path",
        "graphics occurrence path exceeds limit",
    )
    if any(not isinstance(token, str) or not token for token in path):
        raise ValueError("occurrence path requires nonempty identities")
    report_bytes({"instance_path": list(path)}, limits)
    return tuple(path)


def checked_design_scope(
    root: AltiumCompilation,
    source: AltiumCompilation,
    owner: _OwnedDesignCompilation,
    path: Sequence[str],
) -> tuple[dto.CompilationC0, dto.CompilationDefinition]:
    if getattr(source, "_file_owner", None) is not owner:
        raise ValueError("graphics source requires its exact file-owned compilation")
    value = root._value
    selected = definition_for(value, path)
    expected = definition_for(source._value, ())
    if selected.kind != "design" or expected.kind != "design":
        raise ValueError("schematic graphics requires a selected base Design")
    if selected != expected:
        raise ValueError(
            "selected Design contradicts the complete owned child definition"
        )
    if any(isinstance(row.definition_ref, str) for row in selected.instances):
        raise ValueError("nested Design graphics requires referenced definition proof")
    return value, selected


def issue_applies(
    issue: dto.CompilationIssue, path: Sequence[str], realized_page_ref: str
) -> bool:
    if isinstance(issue.realized_page_ref, str):
        return issue.realized_page_ref == realized_page_ref and issue_path(
            issue
        ) == list(path)
    if isinstance(issue.source, dto.SourceOccurrence):
        source_path = issue.source.instance_path
        return list(path[: len(source_path)]) == source_path
    # Source-less query coverage keeps its original target; it has no page proof.
    return True
