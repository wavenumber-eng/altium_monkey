"""Derived contributor and source queries over one checked compiled view."""

from __future__ import annotations

from collections.abc import Sequence, Iterator

from msgspec import UNSET, UnsetType

from ._compiled_view_index import (
    ViewIndex,
    deduplicate_nets,
    field_id,
    net_name,
    source_id,
)
from .sch_compiled_design.generated import models as dto
from .altium_schematic_contract import SchematicContractLimits, enforce_collection_limit


class QueryBudget:
    """Bound derived relationship rows before accumulation."""

    def __init__(self, limits: SchematicContractLimits) -> None:
        self.maximum = limits.max_endpoints
        self.count = 0

    def charge(self, count: int = 1) -> None:
        self.count += count
        enforce_collection_limit(
            self.count,
            self.maximum,
            "/query",
            "derived relationship count exceeds limit",
        )


def naming_complete(source: dto.DesignSource, net_ref: str) -> bool:
    return not any(
        gap.net_ref in {None, net_ref} for gap in source.schematic_graph.naming_gaps
    )


def child_summary(
    index: ViewIndex, target: dto.NetOccurrence
) -> dto.ChildNetSummary | None:
    source = index.definition(target.instance_path).source
    if not isinstance(source, dto.DesignSource):
        return None
    naming = next(row for row in source.net_naming if row.net_ref == target.net_ref)
    return dto.ChildNetSummary(
        target=target,
        project_path=source.project_path,
        name=net_name(index.net(target)),
        naming=dto.NetNamingSummary(
            auto_named=naming.auto_named,
            aliases=naming.aliases,
            original_name=naming.original_name,
            override_name=naming.override_name,
            origin=naming.origin,
        ),
        naming_complete=naming_complete(source, target.net_ref),
    )


def field_impacts(
    index: ViewIndex, key: dto.FieldKey, budget: QueryBudget | None = None
) -> list[dto.FieldImpact]:
    budget = budget or QueryBudget(index.limits)
    definition = index.definitions.get(key.definition_ref)
    if definition is None or not isinstance(definition.source, dto.DesignSource):
        raise ValueError("field definition source unavailable")
    requested = next(
        (
            row
            for row in definition.source.schematic_graph.fields
            if row.source_key == key.source_key and row.field == key.field
        ),
        None,
    )
    if requested is None:
        raise ValueError("authored field unavailable")
    identity = field_id(definition.source, requested)
    impacts: list[dto.FieldImpact] = []
    for path, owner in index.occurrences():
        if isinstance(owner.source, dto.DesignSource):
            impacts.extend(
                _field_occurrence_impacts(index, path, owner.source, identity, budget)
            )
    return impacts


def _field_occurrence_impacts(
    index: ViewIndex,
    path: tuple[str, ...],
    source: dto.DesignSource,
    identity: tuple[str, bytes, str],
    budget: QueryBudget,
) -> list[dto.FieldImpact]:
    result: list[dto.FieldImpact] = []
    for field in index.matching_fields(source, identity):
        for context in field.contexts:
            budget.charge()
            target = dto.NetOccurrence(
                instance_path=list(path), net_ref=context.net_ref
            )
            result.append(
                dto.FieldImpact(
                    target=target,
                    project_path=source.project_path,
                    name=net_name(index.net(target)),
                    page_ref=context.page_ref,
                    physical_document_key=context.physical_document_key,
                    effective_value=context.effective_value,
                    removed=context.removed,
                )
            )
    return result


def field_explanation(
    index: ViewIndex,
    definition: dto.CompiledDefinition,
    field: dto.AuthoredField,
    budget: QueryBudget | None = None,
) -> dto.FieldExplanation:
    if not isinstance(definition.source, dto.DesignSource):
        raise TypeError("field explanation requires a Design source")
    key = dto.FieldKey(
        definition_ref=definition.id, source_key=field.source_key, field=field.field
    )
    return dto.FieldExplanation(
        key=key,
        project_path=definition.source.project_path,
        raw_value=field.raw_value,
        impacts=field_impacts(index, key, budget),
    )


def explain_net(index: ViewIndex, target: dto.NetOccurrence) -> dto.NetExplanationC0:
    budget = QueryBudget(index.limits)
    primary = net_name(index.net(target))
    summaries: list[dto.ChildNetSummary] = []
    links: list[dto.LinkExplanation] = []
    fields: dict[tuple[str, bytes, str], dto.FieldExplanation] = {}
    issues: list[dto.QueryIssue] = []
    visited: set[tuple[tuple[str, ...], str]] = set()
    for current in index.descendant_nets(target):
        visited.add((tuple(current.instance_path), current.net_ref))
        definition = index.definition(current.instance_path)
        if isinstance(definition.source, dto.DesignSource):
            _append_design_explanation(
                index, current, definition, summaries, fields, issues, budget
            )
        elif isinstance(definition.source, dto.SystemSource):
            _append_system_links(index, current, definition.source, links, budget)
            budget.charge(len(definition.source.issues))
            issues.extend(_association_issues(current, definition.source.issues))
        else:
            budget.charge()
            issues.append(
                dto.QueryIssue(
                    target=current,
                    reason="source coverage unavailable for this definition",
                )
            )
    issues.extend(_relevant_view_issues(index, visited, budget))
    return dto.NetExplanationC0(
        schema="altium_monkey.net_explanation.c0",
        target=target,
        primary_name=primary,
        system_links=links,
        design_nets=summaries,
        fields=list(fields.values()),
        issues=issues,
    )


def _append_design_explanation(
    index: ViewIndex,
    target: dto.NetOccurrence,
    definition: dto.CompiledDefinition,
    summaries: list[dto.ChildNetSummary],
    fields: dict[tuple[str, bytes, str], dto.FieldExplanation],
    issues: list[dto.QueryIssue],
    budget: QueryBudget,
) -> None:
    source = definition.source
    if not isinstance(source, dto.DesignSource):
        raise TypeError("Design explanation requires a Design source")
    summary = child_summary(index, target)
    if summary is not None:
        budget.charge()
        summaries.append(summary)
    for field in source.schematic_graph.fields:
        if any(context.net_ref == target.net_ref for context in field.contexts):
            identity = field_id(source, field)
            if identity not in fields:
                budget.charge()
                fields[identity] = field_explanation(index, definition, field, budget)
    for gap in source.schematic_graph.naming_gaps:
        if gap.net_ref in {None, target.net_ref}:
            budget.charge()
            selected = (
                dto.SourceOccurrence(
                    instance_path=target.instance_path, source_key=gap.source_key
                )
                if isinstance(gap.source_key, dto.SchematicSourceKey)
                else UNSET
            )
            issues.append(
                dto.QueryIssue(source=selected, target=target, reason=gap.reason)
            )


def _append_system_links(
    index: ViewIndex,
    target: dto.NetOccurrence,
    source: dto.SystemSource,
    links: list[dto.LinkExplanation],
    budget: QueryBudget,
) -> None:
    for link in source.links:
        if (
            isinstance(link.system_net_binding, dto.ExactNet)
            and link.system_net_binding.net_ref == target.net_ref
        ):
            budget.charge(len(link.endpoints) + 1)
            links.append(link_explanation(index, target.instance_path, source, link))


def endpoint_explanation(
    index: ViewIndex, path: Sequence[str], source: dto.SystemSource, pin: dto.SystemPin
) -> dto.EndpointExplanation:
    child = pin.child_binding
    summary = None
    if isinstance(child, dto.ExactChildTerminal):
        child_path = [*path, *child.target.instance_path]
        child_binding: dto.QueryTerminalBinding = dto.ExactQueryTerminal(
            target=dto.TerminalOccurrence(
                instance_path=child_path, terminal_ref=child.target.terminal_ref
            )
        )
        net = index.terminal_net(child_path, child.target.terminal_ref)
        if net is not None:
            summary = child_summary(index, net)
    else:
        child_binding = child
    module = next(
        (
            row
            for row in source.modules
            if pin.source_key.document_path == row.source_key.document_path
            and pin.source_key.owner_path[: len(row.source_key.owner_path)]
            == row.source_key.owner_path
        ),
        None,
    )
    entry = next(
        (row for row in source.entries if row.source_key == pin.entry_source_key), None
    )
    return dto.EndpointExplanation(
        source=dto.SourceOccurrence(
            instance_path=list(path), source_key=pin.source_key
        ),
        module=None if module is None else module.designator,
        connector=None if entry is None else entry.designator,
        pin_number=pin.pin_number,
        pin_name=pin.pin_name,
        snapshot_name=pin.snapshot_name,
        resolved_snapshot_name=pin.resolved_snapshot_name,
        child_binding=child_binding,
        system_net_binding=query_net_binding(path, pin.system_net_binding),
        child_net=summary,
    )


def query_net_binding(
    path: Sequence[str], binding: dto.NetBinding
) -> dto.QueryNetBinding:
    if isinstance(binding, dto.ExactNet):
        return dto.ExactQueryNet(
            target=dto.NetOccurrence(instance_path=list(path), net_ref=binding.net_ref)
        )
    return binding


def link_explanation(
    index: ViewIndex,
    path: Sequence[str],
    source: dto.SystemSource,
    link: dto.SystemLink,
) -> dto.LinkExplanation:
    physical = next(
        row
        for row in source.physical_connections
        if row.source_key == link.physical_connection_source_key
    )
    connection = next(
        row
        for row in source.connections
        if row.source_key == physical.connection_source_key
    )
    endpoints: list[dto.ExplainedLinkEndpoint] = []
    for endpoint in link.endpoints:
        if isinstance(endpoint, dto.PresentEndpoint):
            pin = next(
                row for row in source.pins if row.source_key == endpoint.source_key
            )
            endpoints.append(
                dto.PresentEndpointExplanation(
                    endpoint=endpoint_explanation(index, path, source, pin)
                )
            )
        else:
            endpoints.append(endpoint)
    return dto.LinkExplanation(
        source=dto.SourceOccurrence(
            instance_path=list(path), source_key=link.source_key
        ),
        connection_source=dto.SourceOccurrence(
            instance_path=list(path), source_key=connection.source_key
        ),
        connection_designator=connection.designator,
        defined_name=link.defined_name,
        derived_name=link.derived_name,
        effective_name=link.defined_name
        if link.defined_name is not None
        else link.derived_name,
        endpoints=endpoints,
        system_net_binding=query_net_binding(path, link.system_net_binding),
    )


def select_source(
    index: ViewIndex,
    key: dto.CompiledSourceKey,
    path: Sequence[str],
    page_ref: str | None,
) -> dto.SourceSelectionC0:
    definition = index.definition(path)
    source = definition.source
    if isinstance(source, dto.DesignSource) and isinstance(key, dto.SchematicSourceKey):
        return _select_schematic(index, definition, key, path, page_ref)
    if isinstance(source, dto.SystemSource) and isinstance(
        key, (dto.SystemSourceKey, dto.SystemDrawingSourceKey)
    ):
        if page_ref is not None:
            raise ValueError("System source has no schematic page reference")
        return _select_system(index, source, key, path)
    raise ValueError("source evidence unavailable in selected definition")


def _select_schematic(
    index: ViewIndex,
    definition: dto.CompiledDefinition,
    key: dto.SchematicSourceKey,
    path: Sequence[str],
    page_ref: str | None,
) -> dto.SourceSelectionC0:
    source = definition.source
    if not isinstance(source, dto.DesignSource):
        raise TypeError("schematic selection requires a Design source")
    fields, bindings = _schematic_members(source, key, page_ref)
    budget = QueryBudget(index.limits)
    nets = _field_selection_nets(fields, path, page_ref)
    budget.charge(len(nets))
    issues: list[dto.QueryIssue] = []
    for binding in bindings:
        if page_ref is None or binding.page_ref == page_ref:
            for net in _binding_nets(index, path, binding):
                budget.charge()
                nets.append(net)
            budget.charge(len(binding.issues))
            issues.extend(_local_issues(path, key, binding.issues, binding.page_ref))
    return dto.SourceSelectionC0(
        schema="altium_monkey.source_selection.c0",
        selected=dto.SourceOccurrence(instance_path=list(path), source_key=key),
        page_ref=page_ref,
        expansion_complete=not issues,
        pins=[],
        links=[],
        fields=[
            field_explanation(index, definition, field, budget) for field in fields
        ],
        nets=deduplicate_nets(nets),
        issues=issues,
    )


def _schematic_members(
    source: dto.DesignSource, key: dto.SchematicSourceKey, page_ref: str | None
) -> tuple[list[dto.AuthoredField], list[dto.SourceBinding]]:
    if page_ref is not None and page_ref not in {
        row.id for row in source.schematic_graph.pages
    }:
        raise ValueError("selected page unavailable")
    fields = [row for row in source.schematic_graph.fields if row.source_key == key]
    bindings = [
        row for row in source.schematic_graph.source_bindings if row.source_key == key
    ]
    # A graphic-only object has no electrical role in Altium: its selection is
    # empty without an issue. An electrical object or a component with no
    # field and no binding is a real association gap.
    if not fields and not bindings and key.locator.record_kind not in _GRAPHIC_ONLY:
        raise ValueError("selected source evidence unavailable")
    return fields, bindings


# Record kinds with no electrical role in Altium.
_GRAPHIC_ONLY = frozenset(
    {
        "line",
        "rectangle",
        "round_rectangle",
        "ellipse",
        "arc",
        "elliptical_arc",
        "polygon",
        "polyline",
        "bezier",
        "pie_chart",
        "ieee_symbol",
        "label",
        "image",
        "note",
        "text_frame",
    }
)


def _field_selection_nets(
    fields: list[dto.AuthoredField], path: Sequence[str], page_ref: str | None
) -> list[dto.NetOccurrence]:
    return [
        dto.NetOccurrence(instance_path=list(path), net_ref=context.net_ref)
        for field in fields
        for context in field.contexts
        if page_ref is None or context.page_ref == page_ref
    ]


def _binding_nets(
    index: ViewIndex, path: Sequence[str], binding: dto.SourceBinding
) -> Iterator[dto.NetOccurrence]:
    for target in binding.targets:
        yield from index.target_nets(path, target)


def _local_issues(
    path: Sequence[str],
    key: dto.CompiledSourceKey,
    issues: list[dto.LocalIssue],
    page_ref: str | None = None,
) -> list[dto.QueryIssue]:
    return [
        dto.QueryIssue(
            source=dto.SourceOccurrence(
                instance_path=list(path),
                source_key=key
                if isinstance(row.source_key, UnsetType)
                else row.source_key,
            ),
            page_ref=page_ref if page_ref is not None else UNSET,
            reason=row.reason,
        )
        for row in issues
    ]


def _select_system(
    index: ViewIndex,
    source: dto.SystemSource,
    key: dto.SystemSourceKey | dto.SystemDrawingSourceKey,
    path: Sequence[str],
    budget: QueryBudget | None = None,
) -> dto.SourceSelectionC0:
    budget = budget or QueryBudget(index.limits)
    if isinstance(key, dto.SystemDrawingSourceKey):
        return _select_drawing(index, source, key, path, budget)
    pins, links = _system_members(source, key)
    explained_pins = _endpoint_reports(index, path, source, pins, budget)
    explained_links = _link_reports(index, path, source, links, budget)
    selected_issues = _selected_system_issues(source, key, pins, links)
    budget.charge(len(selected_issues))
    slot_issues = _unknown_link_slot_issues(explained_links, budget)
    nets: list[dto.NetOccurrence] = []
    for pin in explained_pins:
        if isinstance(pin.system_net_binding, dto.ExactQueryNet):
            nets.append(pin.system_net_binding.target)
        if pin.child_net is not None:
            nets.append(pin.child_net.target)
    nets.extend(
        row.system_net_binding.target
        for row in explained_links
        if isinstance(row.system_net_binding, dto.ExactQueryNet)
    )
    return dto.SourceSelectionC0(
        schema="altium_monkey.source_selection.c0",
        selected=dto.SourceOccurrence(instance_path=list(path), source_key=key),
        page_ref=None,
        expansion_complete=not slot_issues
        and not _missing_selected_sources(source, selected_issues),
        pins=explained_pins,
        links=explained_links,
        fields=[],
        nets=deduplicate_nets(nets),
        issues=[*_local_issues(path, key, selected_issues), *slot_issues],
    )


def _selected_system_issues(
    source: dto.SystemSource,
    key: dto.SystemSourceKey,
    pins: list[dto.SystemPin],
    links: list[dto.SystemLink],
) -> list[dto.LocalIssue]:
    selected = {source_id(row.source_key) for row in [*pins, *links]}
    return [
        row for row in source.issues if _issue_in_native_selection(row, key, selected)
    ]


def _issue_in_native_selection(
    issue: dto.LocalIssue, key: dto.SystemSourceKey, selected: set[bytes]
) -> bool:
    diagnostic = issue.source_key
    if isinstance(diagnostic, UnsetType):
        return True
    if not isinstance(diagnostic, dto.SystemSourceKey):
        return False
    if diagnostic == key or source_id(diagnostic) in selected:
        return True
    return (
        key.object_kind in {"module", "connection", "physical_connection"}
        and diagnostic.document_path == key.document_path
        and diagnostic.owner_path[: len(key.owner_path)] == key.owner_path
    )


def _native_source_keys(source: dto.SystemSource) -> set[bytes]:
    return {
        source_id(row.source_key)
        for rows in (
            source.modules,
            source.entries,
            source.pins,
            source.connections,
            source.physical_connections,
            source.links,
        )
        for row in rows
    }


def _missing_selected_sources(
    source: dto.SystemSource, issues: list[dto.LocalIssue]
) -> bool:
    admitted = _native_source_keys(source)
    return any(
        isinstance(row.source_key, dto.SystemSourceKey)
        and source_id(row.source_key) not in admitted
        for row in issues
    )


def _unknown_link_slot_issues(
    links: list[dto.LinkExplanation], budget: QueryBudget
) -> list[dto.QueryIssue]:
    result: list[dto.QueryIssue] = []
    for link in links:
        for slot in link.endpoints:
            if isinstance(slot, (dto.UnresolvedEndpoint, dto.AmbiguousEndpoint)):
                budget.charge()
                result.append(dto.QueryIssue(source=link.source, reason=slot.reason))
    return result


def _endpoint_reports(
    index: ViewIndex,
    path: Sequence[str],
    source: dto.SystemSource,
    pins: list[dto.SystemPin],
    budget: QueryBudget,
) -> list[dto.EndpointExplanation]:
    result: list[dto.EndpointExplanation] = []
    for pin in pins:
        budget.charge()
        result.append(endpoint_explanation(index, path, source, pin))
    return result


def _link_reports(
    index: ViewIndex,
    path: Sequence[str],
    source: dto.SystemSource,
    links: list[dto.SystemLink],
    budget: QueryBudget,
) -> list[dto.LinkExplanation]:
    result: list[dto.LinkExplanation] = []
    for link in links:
        budget.charge(len(link.endpoints) + 1)
        result.append(link_explanation(index, path, source, link))
    return result


def _system_members(
    source: dto.SystemSource, key: dto.SystemSourceKey
) -> tuple[list[dto.SystemPin], list[dto.SystemLink]]:
    inventories = [
        *source.modules,
        *source.entries,
        *source.pins,
        *source.connections,
        *source.physical_connections,
        *source.links,
    ]
    if not any(row.source_key == key for row in inventories):
        raise ValueError("selected native source unavailable")
    links = _selected_links(source, key)
    if key.object_kind in {"module", "entry", "pin"}:
        pins = [row for row in source.pins if _selected_pin(row, key)]
        links = _incident_links(source, pins)
    else:
        pin_keys = _link_pin_keys(links)
        pins = [row for row in source.pins if source_id(row.source_key) in pin_keys]
    return pins, links


def _link_pin_keys(links: list[dto.SystemLink]) -> set[bytes]:
    return {
        source_id(endpoint.source_key)
        for link in links
        for endpoint in link.endpoints
        if isinstance(endpoint, dto.PresentEndpoint)
    }


def _incident_links(
    source: dto.SystemSource, pins: list[dto.SystemPin]
) -> list[dto.SystemLink]:
    selected = {source_id(row.source_key) for row in pins}
    return [row for row in source.links if _link_pin_keys([row]) & selected]


def _selected_pin(pin: dto.SystemPin, key: dto.SystemSourceKey) -> bool:
    if key.object_kind == "pin":
        return pin.source_key == key
    if key.object_kind == "entry":
        return pin.entry_source_key == key
    return (
        pin.source_key.document_path == key.document_path
        and pin.source_key.owner_path[: len(key.owner_path)] == key.owner_path
    )


def _selected_links(
    source: dto.SystemSource, key: dto.SystemSourceKey
) -> list[dto.SystemLink]:
    if key.object_kind == "pin_pair":
        return [row for row in source.links if row.source_key == key]
    physical = _selected_physical_keys(source, key)
    return [
        row
        for row in source.links
        if source_id(row.physical_connection_source_key) in physical
    ]


def _selected_physical_keys(
    source: dto.SystemSource, key: dto.SystemSourceKey
) -> set[bytes]:
    if key.object_kind == "physical_connection":
        return {source_id(key)}
    return {
        source_id(row.source_key)
        for row in source.physical_connections
        if row.connection_source_key == key
    }


def _select_drawing(
    index: ViewIndex,
    source: dto.SystemSource,
    key: dto.SystemDrawingSourceKey,
    path: Sequence[str],
    budget: QueryBudget,
) -> dto.SourceSelectionC0:
    associations = (
        source.drawing_associations
        if isinstance(source.drawing_associations, list)
        else []
    )
    association = next(
        (row for row in associations if row.drawing_source_key == key), None
    )
    if association is None:
        raise ValueError("drawing source association unavailable")
    budget.charge(len(association.issues))
    selected = [
        _select_system(index, source, child, path, budget)
        for child in association.logical_source_keys
    ]
    return dto.SourceSelectionC0(
        schema="altium_monkey.source_selection.c0",
        selected=dto.SourceOccurrence(instance_path=list(path), source_key=key),
        page_ref=None,
        expansion_complete=all(row.expansion_complete for row in selected),
        pins=_drawing_pins(selected),
        links=_drawing_links(selected),
        fields=[],
        nets=deduplicate_nets(
            [net for selection in selected for net in selection.nets]
        ),
        issues=[
            *_local_issues(path, key, association.issues),
            *_drawing_issues(selected),
        ],
    )


def _drawing_issues(selected: list[dto.SourceSelectionC0]) -> list[dto.QueryIssue]:
    # Child selections charged these diagnostics against the shared query budget.
    return [issue for row in selected for issue in row.issues]


def _drawing_pins(
    selected: list[dto.SourceSelectionC0],
) -> list[dto.EndpointExplanation]:
    return list(
        {
            source_id(row.source.source_key): row
            for selection in selected
            for row in selection.pins
        }.values()
    )


def _drawing_links(selected: list[dto.SourceSelectionC0]) -> list[dto.LinkExplanation]:
    return list(
        {
            source_id(row.source.source_key): row
            for selection in selected
            for row in selection.links
        }.values()
    )


def sources_for_net(index: ViewIndex, target: dto.NetOccurrence) -> dto.NetSourcesC0:
    budget = QueryBudget(index.limits)
    result: dict[
        tuple[tuple[str, ...], bytes, str | None], dto.PageSourceOccurrence
    ] = {}
    issues: list[dto.QueryIssue] = []
    visited: set[tuple[tuple[str, ...], str]] = set()
    for current in index.descendant_nets(target):
        visited.add((tuple(current.instance_path), current.net_ref))
        source = index.definition(current.instance_path).source
        if isinstance(source, dto.DesignSource):
            pairs = _design_net_sources(index, current, source)
            budget.charge(len(source.schematic_graph.issues))
            issues.extend(_association_issues(current, source.schematic_graph.issues))
            issues.extend(_design_binding_issues(index, current, source, budget))
        elif isinstance(source, dto.SystemSource):
            pairs = _system_net_sources(current, source)
            budget.charge(len(source.issues))
            issues.extend(_association_issues(current, source.issues))
        else:
            pairs = []
            budget.charge()
            issues.append(
                dto.QueryIssue(
                    target=current,
                    reason="source coverage unavailable for this definition",
                )
            )
        for key, page_ref in pairs:
            identity = (tuple(current.instance_path), source_id(key), page_ref)
            if identity not in result:
                budget.charge()
            result[identity] = dto.PageSourceOccurrence(
                source=dto.SourceOccurrence(
                    instance_path=current.instance_path, source_key=key
                ),
                page_ref=page_ref,
            )
    issues.extend(_relevant_view_issues(index, visited, budget))
    return dto.NetSourcesC0(
        schema="altium_monkey.net_sources.c0",
        target=target,
        sources=list(result.values()),
        issues=issues,
    )


def _relevant_view_issues(
    index: ViewIndex,
    visited: set[tuple[tuple[str, ...], str]],
    budget: QueryBudget,
) -> list[dto.QueryIssue]:
    result: list[dto.QueryIssue] = []
    for issue in index.value.issues:
        if (
            isinstance(issue.target, dto.NetOccurrence)
            and (tuple(issue.target.instance_path), issue.target.net_ref) in visited
        ):
            budget.charge()
            result.append(issue)
    return result


def _design_binding_issues(
    index: ViewIndex,
    target: dto.NetOccurrence,
    source: dto.DesignSource,
    budget: QueryBudget,
) -> list[dto.QueryIssue]:
    result: list[dto.QueryIssue] = []
    for binding in source.schematic_graph.source_bindings:
        if _binding_contains_net(index, target, binding):
            budget.charge(len(binding.issues))
            result.extend(
                _local_issues(
                    target.instance_path,
                    binding.source_key,
                    binding.issues,
                    binding.page_ref,
                )
            )
    return result


def _association_issues(
    target: dto.NetOccurrence, issues: list[dto.LocalIssue]
) -> list[dto.QueryIssue]:
    result: list[dto.QueryIssue] = []
    for issue in issues:
        if isinstance(
            issue.source_key,
            (dto.SchematicSourceKey, dto.SystemSourceKey, dto.SystemDrawingSourceKey),
        ):
            result.append(
                dto.QueryIssue(
                    source=dto.SourceOccurrence(
                        instance_path=target.instance_path, source_key=issue.source_key
                    ),
                    reason=issue.reason,
                )
            )
        else:
            # The target qualifies answer coverage, not an inferred native edge.
            result.append(dto.QueryIssue(target=target, reason=issue.reason))
    return result


def _design_net_sources(
    index: ViewIndex, target: dto.NetOccurrence, source: dto.DesignSource
) -> Iterator[tuple[dto.CompiledSourceKey, str | None]]:
    for field in source.schematic_graph.fields:
        for context in field.contexts:
            if context.net_ref == target.net_ref and not context.removed:
                yield field.source_key, context.page_ref
    for binding in source.schematic_graph.source_bindings:
        if _binding_contains_net(index, target, binding):
            yield binding.source_key, binding.page_ref


def _binding_contains_net(
    index: ViewIndex, target: dto.NetOccurrence, binding: dto.SourceBinding
) -> bool:
    return target in _binding_nets(index, target.instance_path, binding)


def _system_net_sources(
    target: dto.NetOccurrence, source: dto.SystemSource
) -> list[tuple[dto.CompiledSourceKey, str | None]]:
    pins = [
        row
        for row in source.pins
        if isinstance(row.system_net_binding, dto.ExactNet)
        and row.system_net_binding.net_ref == target.net_ref
    ]
    links = [
        row
        for row in source.links
        if isinstance(row.system_net_binding, dto.ExactNet)
        and row.system_net_binding.net_ref == target.net_ref
    ]
    keys = _native_pin_sources(source, pins) + _native_link_sources(source, links)
    keys.extend(_native_drawing_sources(source, keys))
    return [(key, None) for key in keys]


def _native_pin_sources(
    source: dto.SystemSource, pins: list[dto.SystemPin]
) -> list[dto.CompiledSourceKey]:
    keys: list[dto.CompiledSourceKey] = []
    for pin in pins:
        keys.append(pin.source_key)
        if pin.entry_source_key is not None:
            keys.append(pin.entry_source_key)
        keys.extend(
            module.source_key
            for module in source.modules
            if pin.source_key.document_path == module.source_key.document_path
            and pin.source_key.owner_path[: len(module.source_key.owner_path)]
            == module.source_key.owner_path
        )
    return keys


def _native_link_sources(
    source: dto.SystemSource, links: list[dto.SystemLink]
) -> list[dto.CompiledSourceKey]:
    keys: list[dto.CompiledSourceKey] = []
    for link in links:
        keys.extend([link.source_key, link.physical_connection_source_key])
        physical = next(
            row
            for row in source.physical_connections
            if row.source_key == link.physical_connection_source_key
        )
        keys.append(physical.connection_source_key)
    return keys


def _native_drawing_sources(
    source: dto.SystemSource, keys: list[dto.CompiledSourceKey]
) -> list[dto.SystemDrawingSourceKey]:
    if not isinstance(source.drawing_associations, list):
        return []
    admitted = {source_id(key) for key in keys}
    return [
        row.drawing_source_key
        for row in source.drawing_associations
        if any(source_id(key) in admitted for key in row.logical_source_keys)
    ]
