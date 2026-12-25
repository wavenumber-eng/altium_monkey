"""Explicit reviewed JSON intent into the existing verified schematic executor."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import msgspec
from altium_monkey import AltiumDesign, AltiumCompiledView
from altium_monkey.altium_prepared_design import AltiumPreparedDesign
from altium_monkey.altium_schematic_refactor import AltiumSchematicFieldSelector
from altium_monkey.sch_compiled_design.generated import models as dto

from .refactor_review import (
    NamingReview,
    _fields,
    _net_key,
    execution_selector_supported,
    load_rename_proposal,
    prepare_review_view,
)
from .schematic_refactor import SchematicRefactorPreview, _NetRename, _preview_project
from .schematic_refactor_batch import (
    _ProjectSetPreview,
    preview_schematic_project_set_decisions,
)
from .contracts.generated.rename_proposal import RenameProposalA0


def _definition(
    view: AltiumCompiledView, target: dto.NetOccurrence
) -> dto.CompiledDefinition:
    value = view.to_dto()
    definitions = {row.id: row for row in value.definitions}
    current = definitions[value.root_definition_ref]
    for part in target.instance_path:
        instance = next((row for row in current.instances if row.id == part), None)
        if instance is None or not isinstance(instance.definition_ref, str):
            raise ValueError(
                "Proposal occurrence does not select a compiled definition"
            )
        current = definitions[instance.definition_ref]
    return current


def _same_path(left: str | Path, right: str | Path) -> bool:
    return Path(left).resolve() == Path(right).resolve()


def _check_source(
    project: Path, review: NamingReview, fresh: AltiumCompiledView
) -> None:
    value = review.view.to_dto()
    root = next(row for row in value.definitions if row.id == value.root_definition_ref)
    if not isinstance(root.source, (dto.DesignSource, dto.SystemSource)):
        raise ValueError("Proposal requires an admitted source project")
    if not _same_path(root.source.project_path, project):
        raise ValueError(
            "Proposal execution requires the recorded original project paths; relocation is not qualified"
        )
    for explanation in review.explanations:
        current = fresh.explain_net(explanation.target)
        if (
            current.primary_name != explanation.primary_name
            or current.design_nets != explanation.design_nets
            or current.system_links != explanation.system_links
            or current.fields != explanation.fields
        ):
            raise ValueError("Affected compiled relationships changed since review")


def _target_matches_review(
    review: NamingReview,
    fresh: AltiumCompiledView,
    target: dto.NetOccurrence,
    before: dto.NetExplanation,
    after: dto.NetExplanation,
    owning: dto.CompiledDefinition,
    current: dto.CompiledDefinition,
) -> bool:
    assert isinstance(owning.source, dto.DesignSource)
    assert isinstance(current.source, dto.DesignSource)
    return (
        before.primary_name == after.primary_name
        and before.design_nets == after.design_nets
        and before.fields == after.fields
        and owning.source.compile_context == current.source.compile_context
        and review.view.structural_graph().terminals_for_net(owning.id, target.net_ref)
        == fresh.structural_graph().terminals_for_net(current.id, target.net_ref)
    )


def _check_target(
    review: NamingReview, fresh: AltiumCompiledView, target: dto.NetOccurrence
) -> tuple[Path, str]:
    before = review.view.explain_net(target)
    after = fresh.explain_net(target)
    owning = _definition(review.view, target)
    current = _definition(fresh, target)
    if not isinstance(owning.source, dto.DesignSource) or not isinstance(
        current.source, dto.DesignSource
    ):
        raise ValueError(
            "Net decisions must select Design nets, not System parent names"
        )
    if not before.design_nets or not before.design_nets[0].naming_complete:
        raise ValueError("Selected Design net has incomplete authored naming coverage")
    if not _target_matches_review(review, fresh, target, before, after, owning, current):
        raise ValueError(
            "Affected Design names, context, contributors or partitions changed since review"
        )
    if before.primary_name is None:
        raise ValueError("A nameless Design partition has no supported rename intent")
    return Path(owning.source.project_path).resolve(), before.primary_name


def _allowed_targets(review: NamingReview) -> set[tuple[tuple[str, ...], str]]:
    targets = {
        _net_key(net.target)
        for explanation in review.explanations
        for net in explanation.design_nets
    }
    targets.update(
        _net_key(impact.target)
        for field in _fields(review.explanations)
        for impact in field.impacts
    )
    return targets


def _net_decisions(
    review: NamingReview,
    fresh: AltiumCompiledView,
    proposal: RenameProposalA0,
) -> tuple[dict[Path, tuple[_NetRename, ...]], set[tuple[tuple[str, ...], str]]]:
    allowed = _allowed_targets(review)
    selected: set[tuple[tuple[str, ...], str]] = set()
    names: dict[tuple[Path, str], _NetRename] = {}
    for row in proposal["net_decisions"]:
        target = msgspec.convert(row["target"], type=dto.NetOccurrence)
        key = _net_key(target)
        if key not in allowed or key in selected:
            raise ValueError(
                "Net decision is duplicate or outside reviewed contributors and impacts"
            )
        if row["new_name"] is None:
            raise ValueError("Net decision is undecided")
        project, old = _check_target(review, fresh, target)
        new = row["new_name"]
        if not new and new != old:
            raise ValueError("Requested new net name must be nonempty")
        request = _NetRename(old, new, target.net_ref)
        owner_key = project, target.net_ref
        if owner_key in names and names[owner_key] != request:
            raise ValueError("Conflicting repeated project/net decisions")
        names[owner_key] = request
        selected.add(key)
    grouped: dict[Path, list[_NetRename]] = {}
    for (project, _), request in names.items():
        grouped.setdefault(project, []).append(request)
    return {project: tuple(rows) for project, rows in grouped.items()}, selected


def _checked_fields(
    review: NamingReview, fresh: AltiumCompiledView
) -> dict[bytes, dto.FieldExplanation]:
    fields: dict[bytes, dto.FieldExplanation] = {}
    for field in _fields(review.explanations):
        if tuple(field.impacts) != fresh.impacts_for_field(field.key):
            raise ValueError("Complete source-field impacts changed since review")
        value = fresh.to_dto()
        owner = next(
            row for row in value.definitions if row.id == field.key.definition_ref
        )
        if not isinstance(owner.source, dto.DesignSource):
            raise ValueError("Source-field definition is not a Design")
        actual = next(
            (
                row
                for row in owner.source.schematic_graph.fields
                if row.source_key == field.key.source_key
                and row.field == field.key.field
            ),
            None,
        )
        if actual is None or actual.raw_value != field.raw_value:
            raise ValueError("Expected authored field value changed since review")
        fields[msgspec.json.encode(field.key)] = field
    return fields


def _verify_authored_field_evidence(
    prepared: AltiumPreparedDesign, field: dto.FieldExplanation
) -> None:
    key = field.key
    value = prepared.compiled_view.to_dto()
    owner = next(row for row in value.definitions if row.id == key.definition_ref)
    if not isinstance(owner.source, dto.DesignSource):
        raise ValueError("Fresh source-field definition is not a Design")
    authored = [
        row
        for row in owner.source.schematic_graph.fields
        if row.source_key == key.source_key and row.field == key.field
    ]
    if len(authored) != 1 or authored[0].raw_value != field.raw_value:
        raise ValueError(
            "Fresh complete source locator/field/value does not match reviewed evidence"
        )


def _selector(
    prepared: AltiumPreparedDesign, field: dto.FieldExplanation
) -> tuple[Path, AltiumSchematicFieldSelector]:
    key = field.key
    if not execution_selector_supported(key):
        raise ValueError(
            "Unsupported execution selector: ordinal or unsupported field family remains review-only"
        )
    locator = key.source_key.locator
    if not isinstance(locator, dto.PersistedUidLocator):
        raise ValueError("Scalar execution requires a persisted UID")
    _verify_authored_field_evidence(prepared, field)
    matches = [
        row
        for row in prepared.source_trace.fields
        if _same_path(row.document_path, key.source_key.document_path)
        and row.selector.object_uid == locator.unique_id
        and row.selector.object_kind == locator.record_kind
        and row.selector.field == key.field
    ]
    if len(matches) != 1 or matches[0].raw_value != field.raw_value:
        raise ValueError("Fresh exact scalar source/owner evidence is unavailable")
    return matches[0].document_path, matches[0].selector


def _field_decisions(
    review: NamingReview,
    fresh: AltiumCompiledView,
    proposal: RenameProposalA0,
    selected: set[tuple[tuple[str, ...], str]],
) -> dict[
    Path, dict[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]]
]:
    fields = _checked_fields(review, fresh)
    prepared: dict[Path, AltiumPreparedDesign] = {}
    result: dict[
        Path, dict[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]]
    ] = {}
    physical: dict[
        tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]
    ] = {}
    for field, new in _authored_decisions(fields, proposal):
        if new is None:
            continue
        if not {_net_key(impact.target) for impact in field.impacts}.issubset(selected):
            raise ValueError(
                "Every renamed field impact requires an explicit net decision, including outside the selected System net"
            )
        project = Path(field.project_path).resolve()
        if project not in prepared:
            prepared[project] = AltiumPreparedDesign(
                AltiumDesign.from_prjpcb(project),
                definition_id=field.key.definition_ref,
            )
        selector = _selector(prepared[project], field)
        decision = field.raw_value, new
        if selector in physical and physical[selector] != decision:
            raise ValueError("Conflicting decisions for one shared authored field")
        physical[selector] = decision
        result.setdefault(project, {})[selector] = decision
    _forward_shared_edits(fields, physical, result)
    return result


def _authored_value(action: str, new: str | None, old: str) -> str | None:
    if action == "undecided":
        raise ValueError("Field decision is undecided")
    if action == "retain":
        if new is not None:
            raise ValueError("Retained field decisions require null new_value")
        return None
    if not new or new == old:
        raise ValueError("Field rename requires a distinct nonempty authored value")
    return new


def _authored_decisions(
    fields: Mapping[bytes, dto.FieldExplanation], proposal: RenameProposalA0
) -> list[tuple[dto.FieldExplanation, str | None]]:
    seen: set[bytes] = set()
    authored: dict[tuple[Path, bytes, str], tuple[str, str | None]] = {}
    result: list[tuple[dto.FieldExplanation, str | None]] = []
    for row in proposal["field_decisions"]:
        key = msgspec.convert(row["key"], type=dto.FieldKey)
        token = msgspec.json.encode(key)
        if token not in fields or token in seen:
            raise ValueError(
                "Field decision is duplicate or not a reviewed contributor"
            )
        seen.add(token)
        field = fields[token]
        new = _authored_value(row["action"], row["new_value"], field.raw_value)
        identity = (
            Path(key.source_key.document_path).resolve(),
            msgspec.json.encode(key.source_key.locator),
            key.field,
        )
        decision = field.raw_value, new
        if identity in authored and authored[identity] != decision:
            raise ValueError("Conflicting decisions for one shared authored field")
        authored[identity] = decision
        result.append((field, new))
    if seen != set(fields):
        raise ValueError(
            "Each reviewed authored field requires an explicit retain or rename decision"
        )
    return result


def _forward_shared_edits(
    fields: Mapping[bytes, dto.FieldExplanation],
    physical: Mapping[
        tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]
    ],
    result: dict[
        Path, dict[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]]
    ],
) -> None:
    # Forward one agreed authored edit to every consuming project for its
    # existing source/partition preflight; this stores no new source identity.
    for field in fields.values():
        locator = field.key.source_key.locator
        if not isinstance(locator, dto.PersistedUidLocator):
            continue
        for impact in field.impacts:
            project = Path(impact.project_path).resolve()
            for selector, decision in physical.items():
                if (
                    _same_path(selector[0], field.key.source_key.document_path)
                    and selector[1].object_uid == locator.unique_id
                    and selector[1].object_kind == locator.record_kind
                    and selector[1].field == field.key.field
                ):
                    result.setdefault(project, {})[selector] = decision


def preview_rename_proposal(
    project: Path, proposal_path: Path
) -> SchematicRefactorPreview | _ProjectSetPreview:
    """Check complete explicit intent and reuse the existing staged executor."""
    project = project.resolve()
    review, proposal = load_rename_proposal(proposal_path)
    fresh = prepare_review_view(project)
    _check_source(project, review, fresh)
    net_decisions, selected = _net_decisions(review, fresh, proposal)
    field_decisions = _field_decisions(review, fresh, proposal, selected)
    if not net_decisions or not any(field_decisions.values()):
        raise ValueError("Proposal has no explicit source-field rename")
    if project.suffix.casefold() == ".prjmbd":
        return preview_schematic_project_set_decisions(
            project, net_decisions, field_decisions
        )
    if set(net_decisions) != {project} or set(field_decisions) - {project}:
        raise ValueError("Proposal refers to projects outside the selected Design")
    return _preview_project(
        project,
        net_decisions[project],
        False,
        None,
        typed_decisions=field_decisions.get(project, {}),
        explicit_only=True,
    )
