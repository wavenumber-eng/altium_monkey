"""Semantic checks for engineering and realized schematic compilation facts."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

import msgspec
from msgspec import UnsetType

from ._compilation_projection import definition_for, issue_path, page_for, pages_for
from ._compiled_view_index import ViewIndex, source_id
from ._compiled_view_validation import require, unique, validate_source_key
from ._net_bridges import _bridge_kind
from .altium_schematic_contract import SchematicContractLimits, enforce_collection_limit
from .sch_compiled_design.generated import models as dto


def validate_compilation(
    value: dto.CompilationC0, index: ViewIndex, limits: SchematicContractLimits
) -> None:
    _limits(value, limits)
    for definition in value.definitions:
        _engineering(definition)
        _bridge_facts(definition)
        _variants(definition)
        _boards(definition)
        _realization(definition, index)
        _source_contexts(definition)
        _admission(definition)
        _local_issue_kinds(definition, index)
    for issue in value.issues:
        _issue(value, index, issue)


def _limits(value: dto.CompilationC0, limits: SchematicContractLimits) -> None:
    schematics = [
        row.schematic
        for row in value.definitions
        if isinstance(row.schematic, dto.CompilationSchematic)
    ]
    _realization_limits(schematics, limits)
    aliases = sum(
        len(net.naming.aliases)
        for definition in value.definitions
        for net in definition.nets
        if isinstance(net.naming, dto.NetNamingSummary)
    )
    aliases += sum(
        len(row.aliases) for item in schematics for row in item.local_islands
    )
    enforce_collection_limit(
        aliases, limits.max_aliases, "/definitions", "aliases exceed limit"
    )
    enforce_collection_limit(
        sum(len(parameters) for parameters in _parameters(value)),
        limits.max_parameter_pairs,
        "/definitions",
        "parameter pairs exceed limit",
    )


def _realization_limits(
    schematics: list[dto.CompilationSchematic], limits: SchematicContractLimits
) -> None:
    for count, maximum, name in (
        (sum(len(row.pages) for row in schematics), limits.max_source_pages, "pages"),
        (sum(len(row.bodies) for row in schematics), limits.max_components, "bodies"),
        (
            sum(len(row.contacts) for row in schematics),
            limits.max_terminals,
            "contacts",
        ),
        (sum(len(row.local_islands) for row in schematics), limits.max_nets, "islands"),
        (
            sum(len(row.hierarchy_links) for row in schematics),
            limits.max_graphical_links,
            "hierarchy links",
        ),
    ):
        enforce_collection_limit(count, maximum, "/definitions", f"{name} exceed limit")


def _parameters(value: dto.CompilationC0) -> Iterable[dict[str, str]]:
    for definition in value.definitions:
        if isinstance(definition.project, dto.CompilationProject):
            yield definition.project.parameters
        for instance in definition.instances:
            if isinstance(instance.component, dto.CompilationComponent):
                yield instance.component.base.parameters
        for issue in definition.issues:
            if isinstance(issue, dto.CompilationComponentAdmissionIssue):
                yield issue.known_component.base.parameters
        yield from _variant_parameters(definition)
        yield from _document_parameters(definition)


def _variant_parameters(
    definition: dto.CompilationDefinition,
) -> Iterable[dict[str, str]]:
    for variant in definition.variants:
        yield variant.parameters
        for change in variant.changes:
            if isinstance(change.parameters, dict):
                yield change.parameters


def _document_parameters(
    definition: dto.CompilationDefinition,
) -> Iterable[dict[str, str]]:
    if isinstance(definition.schematic, dto.CompilationSchematic):
        for body in definition.schematic.bodies:
            yield body.authored.parameters
    for board in definition.boards:
        if isinstance(board, dto.CompilationAvailableBoard):
            for placement in board.placements:
                yield placement.parameters


def _engineering(definition: dto.CompilationDefinition) -> None:
    instances = {row.id: row for row in definition.instances}
    sourced = isinstance(definition.source, dto.CompilationDesignSource)
    require(
        not sourced or definition.kind == "design", "Design source has non-Design owner"
    )
    require(
        not isinstance(definition.source, dto.SystemSource)
        or definition.kind == "system",
        "System source has non-System owner",
    )
    for row in instances.values():
        composite = isinstance(row.definition_ref, str)
        require(
            not composite or isinstance(row.component, UnsetType),
            "composite instance has physical component facts",
        )
        require(
            not sourced
            or composite
            or isinstance(row.component, dto.CompilationComponent),
            "Design physical instance lacks component facts",
        )
    for terminal in definition.terminals:
        _pin(terminal, instances, sourced)


def _pin(
    terminal: dto.CompilationTerminal,
    instances: dict[str, dto.CompilationInstance],
    sourced: bool,
) -> None:
    if isinstance(terminal.pin, dto.CompilationPin):
        owner = (
            instances.get(terminal.instance_ref)
            if isinstance(terminal.instance_ref, str)
            else None
        )
        require(
            owner is not None and isinstance(owner.definition_ref, UnsetType),
            "pin facts require a physical leaf owner",
        )
    if sourced and isinstance(terminal.instance_ref, str):
        owner = instances.get(terminal.instance_ref)
        if owner is not None and isinstance(owner.definition_ref, UnsetType):
            require(
                isinstance(terminal.pin, dto.CompilationPin),
                "Design physical terminal lacks pin facts",
            )


def _bridge_facts(definition: dto.CompilationDefinition) -> None:
    """Bridges agree with component facts: one per Net Tie kind instance.

    Structural laws (pins, nets, groups) are checked by the derived graph.
    """
    bridges = {row.instance_ref: row for row in definition.net_bridges}
    for instance in definition.instances:
        component = instance.component
        if not isinstance(component, dto.CompilationComponent):
            continue
        bridge = bridges.get(instance.id)
        if isinstance(component.altium, dto.CompilationAltiumComponent):
            kind = _bridge_kind(component.altium.component_kind_value)
            require(
                (bridge.kind if bridge is not None else None) == kind,
                "net bridges contradict component kinds",
            )
        require(
            bridge is None or bridge.designator == component.base.designator,
            "net bridge designator contradicts its component",
        )
    pins = {
        row.id: row.pin
        for row in definition.terminals
        if isinstance(row.pin, dto.CompilationPin)
    }
    for bridge in definition.net_bridges:
        for row in bridge.pins:
            pin = pins.get(row.terminal_ref)
            require(
                pin is None or pin.hardware_designation == row.hardware_designation,
                "net bridge pin designation contradicts its terminal",
            )


def _variants(definition: dto.CompilationDefinition) -> None:
    unique((row.name for row in definition.variants), "duplicate variant name")
    names = {row.name for row in definition.variants}
    require(
        definition.selected_variant is None or definition.selected_variant in names,
        "selected variant unavailable",
    )
    if definition.kind == "system":
        require(
            definition.selected_variant is None and not definition.variants,
            "System variant context unsupported",
        )
    instances = {row.id: row for row in definition.instances}
    for variant in definition.variants:
        unique(
            (row.instance_ref for row in variant.changes), "duplicate variant change"
        )
        _variant_changes(variant, instances)


def _variant_changes(
    variant: dto.CompilationVariant, instances: dict[str, dto.CompilationInstance]
) -> None:
    for change in variant.changes:
        instance = instances.get(change.instance_ref)
        require(
            instance is not None
            and isinstance(instance.definition_ref, UnsetType)
            and isinstance(instance.component, dto.CompilationComponent),
            "variant change requires physical component facts",
        )


def _boards(definition: dto.CompilationDefinition) -> None:
    unique((row.document_path for row in definition.boards), "duplicate board document")
    if definition.kind == "system":
        require(
            not definition.boards and isinstance(definition.schematic, UnsetType),
            "System schematic/board realization unsupported",
        )
    for board in definition.boards:
        if isinstance(board, dto.CompilationAvailableBoard):
            for placement in board.placements:
                require(
                    all(
                        math.isfinite(value)
                        for value in (
                            placement.center_x,
                            placement.center_y,
                            placement.rotation,
                        )
                    ),
                    "board placement contains non-finite coordinates",
                )
                _instance_binding(definition, placement.instance_binding)


def _instance_binding(
    definition: dto.CompilationDefinition, binding: dto.InstanceBinding
) -> None:
    if isinstance(binding, dto.ExactInstance):
        instance = next(
            (row for row in definition.instances if row.id == binding.instance_ref),
            None,
        )
        require(
            instance is not None and isinstance(instance.definition_ref, UnsetType),
            "exact binding requires a physical leaf instance",
        )


def _realization(definition: dto.CompilationDefinition, index: ViewIndex) -> None:
    schematic = definition.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return
    for rows in (
        schematic.pages,
        schematic.bodies,
        schematic.contacts,
        schematic.local_islands,
    ):
        unique((row.id for row in rows), "duplicate realization identity")
    pages = {row.id: row for row in schematic.pages}
    bodies = {row.id: row for row in schematic.bodies}
    terminals = {row.id: row for row in definition.terminals}
    _page_hierarchy(pages)
    _bodies(definition, bodies.values())
    for contact in schematic.contacts:
        _contact(definition, contact, bodies, terminals)
    _islands(definition, index)
    _hierarchy(definition)


def _page_hierarchy(pages: dict[str, dto.CompilationPage]) -> None:
    for page in pages.values():
        if isinstance(page.parent, dto.CompilationPageParent):
            parent = pages.get(page.parent.page_ref)
            require(parent is not None, "page parent unavailable")
            if parent is not None:
                _evidence(page.parent.sheet_symbol, parent, "sheet_symbol")
        visited: set[str] = set()
        current = page
        while isinstance(current.parent, dto.CompilationPageParent):
            require(current.id not in visited, "page parent cycle")
            visited.add(current.id)
            parent = pages.get(current.parent.page_ref)
            require(parent is not None, "page parent unavailable")
            if parent is None:
                break
            current = parent


def _bodies(
    definition: dto.CompilationDefinition, bodies: Iterable[dto.CompilationBody]
) -> None:
    for body in bodies:
        page = page_for(definition, body.page_ref)
        _evidence(body.source, page, "component")
        _instance_binding(definition, body.instance_binding)
        target = (
            dto.LocalInstanceTarget(instance_ref=body.instance_binding.instance_ref)
            if isinstance(body.instance_binding, dto.ExactInstance)
            else None
        )
        _source_agreement(
            definition, page, body.source, target, dto.LocalInstanceTarget
        )


def _evidence(
    evidence: dto.CompilationSourceEvidence,
    page: dto.CompilationPage,
    family: str | None = None,
) -> None:
    if isinstance(evidence, dto.CompilationExactSource):
        key = evidence.source_key
        require(bool(key.document_path), "source document path is empty")
        if isinstance(key.locator, dto.PersistedUidLocator):
            require(bool(key.locator.unique_id), "empty persisted source UID")
        document, kind = key.document_path, key.locator.record_kind
    else:
        document, kind = evidence.document_path, evidence.record_kind
    require(document == page.document_path, "source document contradicts realized page")
    require(
        family is None or kind == family, "source record family contradicts realization"
    )


def _source_agreement(
    definition: dto.CompilationDefinition,
    page: dto.CompilationPage,
    evidence: dto.CompilationSourceEvidence,
    target: dto.LocalElectricalTarget | None,
    family: type[dto.LocalInstanceTarget] | type[dto.LocalTerminalTarget],
) -> None:
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource) or not isinstance(
        evidence, dto.CompilationExactSource
    ):
        return
    targets = [
        item
        for row in source.source_bindings
        if row.physical_document_key == page.physical_document_key
        and row.source_key == evidence.source_key
        for item in row.targets
        if isinstance(item, family)
    ]
    require(
        targets == [target] if target is not None else not targets,
        "realized binding contradicts provider source index",
    )


def _contact(
    definition: dto.CompilationDefinition,
    contact: dto.CompilationContact,
    bodies: dict[str, dto.CompilationBody],
    terminals: dict[str, dto.CompilationTerminal],
) -> None:
    page = page_for(definition, contact.page_ref)
    # No role/family rule: a harness port's member contact realizes the port.
    _evidence(contact.source, page)
    body = bodies.get(contact.body_ref) if isinstance(contact.body_ref, str) else None
    if isinstance(contact.body_ref, str):
        require(
            contact.role == "component_pin"
            and body is not None
            and body.page_ref == contact.page_ref,
            "contact body ownership unavailable",
        )
    binding = contact.terminal_binding
    if contact.role != "component_pin":
        require(
            isinstance(binding, dto.NotApplicable),
            "interface contact requires not_applicable physical-terminal binding",
        )
    target = None
    if isinstance(binding, dto.CompilationExactTerminal):
        _contact_terminal(definition, contact, body, terminals, binding)
        target = dto.LocalTerminalTarget(terminal_ref=binding.terminal_ref)
    _source_agreement(definition, page, contact.source, target, dto.LocalTerminalTarget)


def _contact_terminal(
    definition: dto.CompilationDefinition,
    contact: dto.CompilationContact,
    body: dto.CompilationBody | None,
    terminals: dict[str, dto.CompilationTerminal],
    binding: dto.CompilationExactTerminal,
) -> None:
    require(
        contact.role == "component_pin",
        "interface contact cannot bind a physical terminal",
    )
    terminal = terminals.get(binding.terminal_ref)
    require(terminal is not None, "contact terminal unavailable")
    if terminal is not None:
        require(
            isinstance(terminal.instance_ref, str),
            "contact terminal has no physical owner",
        )
        if isinstance(terminal.instance_ref, str):
            _instance_binding(
                definition, dto.ExactInstance(instance_ref=terminal.instance_ref)
            )
        if body is not None and isinstance(body.instance_binding, dto.ExactInstance):
            require(
                terminal.instance_ref == body.instance_binding.instance_ref,
                "contact terminal contradicts body ownership",
            )


def _islands(definition: dto.CompilationDefinition, index: ViewIndex) -> None:
    schematic = definition.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return
    contacts = {row.id: row for row in schematic.contacts}
    nets = {row.id: row for row in definition.nets}
    owned: set[str] = set()
    for island in schematic.local_islands:
        _island(definition, index, island, contacts, nets, owned)


def _island(
    definition: dto.CompilationDefinition,
    index: ViewIndex,
    island: dto.CompilationIsland,
    contacts: dict[str, dto.CompilationContact],
    nets: dict[str, dto.CompilationNet],
    owned: set[str],
) -> None:
    page_for(definition, island.page_ref)
    unique(island.contact_refs, "duplicate island contact")
    net = (
        nets.get(island.net_binding.net_ref)
        if isinstance(island.net_binding, dto.ExactNet)
        else None
    )
    require(
        not isinstance(island.net_binding, dto.ExactNet) or net is not None,
        "island net unavailable",
    )
    for ref in island.contact_refs:
        contact = contacts.get(ref)
        require(
            contact is not None and contact.page_ref == island.page_ref,
            "island contact ownership unavailable",
        )
        require(ref not in owned, "contact belongs to several local islands")
        owned.add(ref)
        if contact is not None and net is not None:
            _island_agreement(definition, contact, net, index)


def _island_agreement(
    definition: dto.CompilationDefinition,
    contact: dto.CompilationContact,
    net: dto.CompilationNet,
    index: ViewIndex,
) -> None:
    if isinstance(contact.terminal_binding, dto.CompilationExactTerminal):
        require(
            any(
                isinstance(row, dto.StructuralTerminalMember)
                and row.terminal_ref == contact.terminal_binding.terminal_ref
                for row in net.members
            ),
            "island net does not contain exact terminal",
        )
    elif contact.role != "component_pin" and isinstance(
        contact.source, dto.CompilationExactSource
    ):
        physical = page_for(definition, contact.page_ref).physical_document_key
        active = _active_source_nets(
            definition,
            contact.source.source_key,
            physical,
            index,
        )
        if active == set() and _removed_fields_only(
            definition, contact.source.source_key, physical
        ):
            return
        require(
            active is None or net.id in active,
            "island net contradicts active source nets",
        )


def _removed_fields_only(
    definition: dto.CompilationDefinition, key: dto.SchematicSourceKey, physical: str
) -> bool:
    """Inert naming history cannot contradict an independent compiled island."""
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource):
        return False
    if any(
        binding.source_key == key and binding.physical_document_key == physical
        for binding in source.source_bindings
    ):
        return False
    contexts = _matching_field_contexts(source, key, physical)
    return bool(contexts) and all(context.removed for context in contexts)


def _matching_field_contexts(
    source: dto.CompilationDesignSource, key: dto.SchematicSourceKey, physical: str
) -> list[dto.CompilationFieldContext]:
    return [
        context
        for field in source.fields
        if field.source_key == key
        for context in field.contexts
        if context.physical_document_key == physical
    ]


def _active_source_nets(
    definition: dto.CompilationDefinition,
    key: dto.SchematicSourceKey,
    physical: str,
    index: ViewIndex,
) -> set[str] | None:
    if not _has_source_association(definition, key, physical):
        return None
    return {
        net
        for path, net in _active_source_targets(definition, key, physical, index, ())
        if not path
    }


def _has_source_association(
    definition: dto.CompilationDefinition, key: dto.SchematicSourceKey, physical: str
) -> bool:
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource):
        return False
    return any(
        binding.source_key == key and binding.physical_document_key == physical
        for binding in source.source_bindings
    ) or any(
        field.source_key == key
        and any(context.physical_document_key == physical for context in field.contexts)
        for field in source.fields
    )


def _active_source_targets(
    definition: dto.CompilationDefinition,
    key: dto.SchematicSourceKey,
    physical: str,
    index: ViewIndex,
    path: Sequence[str],
) -> set[tuple[tuple[str, ...], str]]:
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource):
        return set()
    result = {(tuple(path), net) for net in _active_field_nets(source, key, physical)}
    for binding in source.source_bindings:
        if binding.source_key != key or binding.physical_document_key != physical:
            continue
        for target in binding.targets:
            result.update(
                (tuple(row.instance_path), row.net_ref)
                for row in index.definition_target_nets(definition.id, path, target)
            )
    return result


def _active_field_nets(
    source: dto.CompilationDesignSource, key: dto.SchematicSourceKey, physical: str
) -> set[str]:
    return {
        context.net_ref
        for field in source.fields
        if field.source_key == key
        for context in field.contexts
        if context.physical_document_key == physical and not context.removed
    }


def _hierarchy(definition: dto.CompilationDefinition) -> None:
    schematic = definition.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return
    contacts = {row.id: row for row in schematic.contacts}
    unique(
        (
            (row.parent_contact_ref, row.child_contact_ref)
            for row in schematic.hierarchy_links
        ),
        "duplicate hierarchy link",
    )
    for link in schematic.hierarchy_links:
        parent, child = (
            contacts.get(link.parent_contact_ref),
            contacts.get(link.child_contact_ref),
        )
        require(
            parent is not None and child is not None, "hierarchy contact unavailable"
        )
        if parent is None or child is None:
            continue
        child_page = page_for(definition, child.page_ref)
        require(
            parent.role in {"sheet_entry", "harness_entry"}
            and child.role in {"port", "harness_entry"},
            "hierarchy link requires source interfaces",
        )
        require(
            isinstance(child_page.parent, dto.CompilationPageParent)
            and child_page.parent.page_ref == parent.page_ref,
            "hierarchy link does not join direct parent and child pages",
        )


def _source_contexts(definition: dto.CompilationDefinition) -> None:
    pages = pages_for(definition)
    physical: dict[str, str] = {}
    for page in pages:
        require(
            page.physical_document_key not in physical
            or physical[page.physical_document_key] == page.document_path,
            "physical context has conflicting source documents",
        )
        physical[page.physical_document_key] = page.document_path
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource):
        return
    unique(
        (
            (row.physical_document_key, source_id(row.source_key))
            for row in source.source_bindings
        ),
        "duplicate source binding",
    )
    for field in source.fields:
        for context in field.contexts:
            require(
                physical.get(context.physical_document_key)
                == field.source_key.document_path,
                "authored context does not resolve to its source document",
            )
    for binding in source.source_bindings:
        unique(
            (msgspec.json.encode(target) for target in binding.targets),
            "duplicate source target",
        )
        require(
            physical.get(binding.physical_document_key)
            == binding.source_key.document_path,
            "source binding does not resolve to its source document",
        )


def _admission(definition: dto.CompilationDefinition) -> None:
    unique(
        _admission_claims(definition), "duplicate exact failed-admission source claim"
    )
    for issue in definition.issues:
        if not isinstance(issue, dto.CompilationComponentAdmissionIssue):
            continue
        for body in issue.source_bodies:
            evidence = body.source
            _admission_evidence(definition, body.physical_document_key, evidence)
            if not isinstance(evidence, dto.CompilationExactSource):
                continue
            _admitted_body_overlap(
                definition, body.physical_document_key, evidence.source_key
            )
            _admitted_target_overlap(
                definition, body.physical_document_key, evidence.source_key
            )


def _admission_claims(
    definition: dto.CompilationDefinition,
) -> Iterable[tuple[str, bytes]]:
    return (
        (body.physical_document_key, source_id(body.source.source_key))
        for issue in definition.issues
        if isinstance(issue, dto.CompilationComponentAdmissionIssue)
        for body in issue.source_bodies
        if isinstance(body.source, dto.CompilationExactSource)
    )


def _admission_evidence(
    definition: dto.CompilationDefinition,
    physical: str,
    evidence: dto.CompilationSourceEvidence,
) -> None:
    if isinstance(evidence, dto.CompilationExactSource):
        key = evidence.source_key
        validate_source_key(key, msgspec.UNSET)
        document, kind = key.document_path, key.locator.record_kind
    else:
        document, kind = evidence.document_path, evidence.record_kind
    require(bool(document), "admission source document is empty")
    require(kind == "component", "admission evidence requires a component record")
    represented = {
        page.document_path
        for page in pages_for(definition)
        if page.physical_document_key == physical
    }
    require(
        not represented or document in represented,
        "admission source document contradicts represented physical context",
    )


def _admitted_body_overlap(
    definition: dto.CompilationDefinition, physical: str, key: dto.SchematicSourceKey
) -> None:
    if not isinstance(definition.schematic, dto.CompilationSchematic):
        return
    require(
        not any(
            isinstance(body.source, dto.CompilationExactSource)
            and body.source.source_key == key
            and isinstance(body.instance_binding, dto.ExactInstance)
            and page_for(definition, body.page_ref).physical_document_key == physical
            for body in definition.schematic.bodies
        ),
        "failed component admission duplicates an admitted realized body",
    )


def _admitted_target_overlap(
    definition: dto.CompilationDefinition, physical: str, key: dto.SchematicSourceKey
) -> None:
    source = definition.source
    if not isinstance(source, dto.CompilationDesignSource):
        return
    require(
        not any(
            binding.physical_document_key == physical
            and binding.source_key == key
            and any(
                isinstance(target, dto.LocalInstanceTarget)
                for target in binding.targets
            )
            for binding in source.source_bindings
        ),
        "failed component admission duplicates an admitted source target",
    )


def _issue(
    value: dto.CompilationC0, index: ViewIndex, issue: dto.CompilationIssue
) -> None:
    _issue_owner_agreement(issue)
    if isinstance(issue.target, dto.NetOccurrence):
        index.net(issue.target)
    path = issue_path(issue)
    if isinstance(issue.source, dto.SourceOccurrence):
        owner = definition_for(value, issue.source.instance_path)
        _key_kind(owner, issue.source.source_key)
        validate_source_key(issue.source.source_key, index.definitions[owner.id].source)
    if isinstance(issue.realized_page_ref, str):
        require(path is not None, "realized page issue has no owning occurrence")
        if path is None:
            return
        page = page_for(definition_for(value, path), issue.realized_page_ref)
        if isinstance(issue.source, dto.SourceOccurrence):
            require(
                isinstance(issue.source.source_key, dto.SchematicSourceKey)
                and issue.source.source_key.document_path == page.document_path,
                "issue source contradicts realized page ownership",
            )


def _issue_owner_agreement(issue: dto.CompilationIssue) -> None:
    if (
        isinstance(issue.realized_page_ref, str)
        and isinstance(issue.source, dto.SourceOccurrence)
        and isinstance(issue.target, dto.NetOccurrence)
    ):
        require(
            issue.source.instance_path == issue.target.instance_path,
            "issue source and target occurrence paths disagree",
        )


def _key_kind(owner: dto.CompilationDefinition, key: dto.CompiledSourceKey) -> None:
    require(
        isinstance(key, dto.SchematicSourceKey)
        if owner.kind == "design"
        else isinstance(key, (dto.SystemSourceKey, dto.SystemDrawingSourceKey)),
        "issue source kind contradicts owning definition",
    )


def _local_issue_kinds(definition: dto.CompilationDefinition, index: ViewIndex) -> None:
    for issue in _local_issues(definition):
        if not isinstance(issue.source_key, UnsetType):
            _key_kind(definition, issue.source_key)
            validate_source_key(
                issue.source_key, index.definitions[definition.id].source
            )


def _local_issues(definition: dto.CompilationDefinition) -> Iterable[dto.LocalIssue]:
    for variant in definition.variants:
        yield from variant.issues
    for board in definition.boards:
        if isinstance(board, dto.CompilationAvailableBoard):
            yield from board.issues
    if isinstance(definition.schematic, dto.CompilationSchematic):
        yield from definition.schematic.issues
    source = definition.source
    if isinstance(source, dto.CompilationDesignSource):
        for binding in source.source_bindings:
            yield from binding.issues
    elif isinstance(source, dto.SystemSource):
        yield from source.issues
