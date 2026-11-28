"""Cross-reference validation for compiled source and electrical relationships."""

from __future__ import annotations

from collections.abc import Iterable

from msgspec import UnsetType

from ._compiled_view_index import ViewIndex, source_id
from .altium_structural_graph import AltiumStructuralGraph
from .altium_schematic_contract import SchematicContractLimits, enforce_collection_limit
from .sch_compiled_design.generated import models as dto

type SystemRow = (
    dto.SystemModule
    | dto.SystemEntry
    | dto.SystemPin
    | dto.SystemConnection
    | dto.PhysicalConnection
    | dto.SystemLink
)


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def unique(values: Iterable[object], reason: str) -> None:
    rows = list(values)
    require(len(rows) == len(set(rows)), reason)


def validate_sources(
    index: ViewIndex, graph: AltiumStructuralGraph, limits: SchematicContractLimits
) -> None:
    validate_source_limits(index, limits)
    for definition in index.definitions.values():
        if isinstance(definition.source, dto.DesignSource):
            validate_design(definition)
        elif isinstance(definition.source, dto.SystemSource):
            validate_system(index, graph, definition)
        validate_diagnostics(definition)
    for issue in index.value.issues:
        if isinstance(issue.target, dto.NetOccurrence):
            index.net(issue.target)
        if isinstance(issue.source, dto.SourceOccurrence):
            owner = index.definition(issue.source.instance_path)
            validate_source_key(issue.source.source_key, owner.source)
        validate_issue_page(index, issue)


def validate_source_limits(index: ViewIndex, limits: SchematicContractLimits) -> None:
    designs = [
        row.source
        for row in index.definitions.values()
        if isinstance(row.source, dto.DesignSource)
    ]
    systems = [
        row.source
        for row in index.definitions.values()
        if isinstance(row.source, dto.SystemSource)
    ]
    counts = design_source_counts(designs, limits) + (
        (
            sum(len(source.pins) for source in systems),
            limits.max_endpoints,
            "native pins",
        ),
    )
    for count, maximum, name in counts:
        enforce_collection_limit(
            count, maximum, "/definitions", f"{name} count exceeds limit"
        )


def design_source_counts(
    designs: list[dto.DesignSource], limits: SchematicContractLimits
) -> tuple[tuple[int, int, str], ...]:
    return (
        (
            sum(len(source.schematic_graph.pages) for source in designs),
            limits.max_source_pages,
            "source pages",
        ),
        (
            sum(len(row.aliases) for source in designs for row in source.net_naming),
            limits.max_aliases,
            "compiler aliases",
        ),
        (
            authored_context_count(designs),
            limits.max_endpoints,
            "authored contexts",
        ),
        (
            sum(
                len(row.targets)
                for source in designs
                for row in source.schematic_graph.source_bindings
            ),
            limits.max_graphical_links,
            "source associations",
        ),
    )


def authored_context_count(designs: list[dto.DesignSource]) -> int:
    return sum(
        len(field.contexts)
        for source in designs
        for field in source.schematic_graph.fields
    )


def validate_source_key(
    key: dto.CompiledSourceKey, source: dto.DefinitionSource | UnsetType
) -> None:
    require(bool(key.document_path), "source document path is empty")
    if isinstance(source, dto.DesignSource):
        require(
            isinstance(key, dto.SchematicSourceKey),
            "source CAD kind contradicts Design scope",
        )
    elif isinstance(source, dto.SystemSource):
        require(
            isinstance(key, (dto.SystemSourceKey, dto.SystemDrawingSourceKey)),
            "source CAD kind contradicts System scope",
        )
    if isinstance(key, dto.SchematicSourceKey) and isinstance(
        key.locator, dto.PersistedUidLocator
    ):
        require(bool(key.locator.unique_id), "empty persisted source UID")
    if isinstance(key, dto.SystemDrawingSourceKey):
        require(bool(key.page_member), "drawing page member is empty")


def validate_diagnostics(definition: dto.CompiledDefinition) -> None:
    source = definition.source
    if isinstance(source, dto.DesignSource):
        issues = [
            *source.schematic_graph.issues,
            *(
                issue
                for row in source.schematic_graph.source_bindings
                for issue in row.issues
            ),
        ]
    elif isinstance(source, dto.SystemSource):
        issues = source.issues
    else:
        return
    for issue in issues:
        if not isinstance(issue.source_key, UnsetType):
            validate_source_key(issue.source_key, source)


def validate_issue_page(index: ViewIndex, issue: dto.QueryIssue) -> None:
    if isinstance(issue.page_ref, UnsetType):
        return
    path = (
        issue.source.instance_path
        if isinstance(issue.source, dto.SourceOccurrence)
        else issue.target.instance_path
        if isinstance(issue.target, dto.NetOccurrence)
        else None
    )
    require(path is not None, "page issue has no owning occurrence")
    if path is None:
        return
    source = index.definition(path).source
    require(isinstance(source, dto.DesignSource), "page issue is not in a Design scope")
    if isinstance(source, dto.DesignSource):
        require(
            issue.page_ref in {row.id for row in source.schematic_graph.pages},
            "issue page reference unavailable",
        )


def validate_page(
    source: dto.DesignSource,
    key: dto.SchematicSourceKey,
    page_ref: str | None,
    physical: str,
) -> None:
    validate_source_key(key, source)
    if page_ref is None:
        return
    page = next(
        (row for row in source.schematic_graph.pages if row.id == page_ref), None
    )
    require(page is not None, "source page reference unavailable")
    if page is not None:
        require(
            page.document_path == key.document_path,
            "source document contradicts page ownership",
        )
        require(
            page.physical_document_key == physical,
            "source physical context contradicts page ownership",
        )


def validate_field(field: dto.AuthoredField) -> None:
    family = field.source_key.locator.record_kind
    expected = "Text" if family in {"net_label", "power_port"} else "Name"
    require(
        family in {"net_label", "power_port", "port", "sheet_entry", "harness_entry"},
        "unsupported authored naming record kind",
    )
    require(field.field == expected, "authored field contradicts source record family")
    require(
        bool(field.source_key.locator.unique_id)
        if isinstance(field.source_key.locator, dto.PersistedUidLocator)
        else True,
        "empty persisted source UID",
    )
    unique(
        (
            (
                row.page_ref,
                row.physical_document_key,
                row.net_ref,
                row.effective_value,
                row.removed,
            )
            for row in field.contexts
        ),
        "duplicate authored field context",
    )


def validate_design(definition: dto.CompiledDefinition) -> None:
    source = definition.source
    if not isinstance(source, dto.DesignSource):
        raise TypeError("Design validation requires a Design source")
    validate_descriptions(definition, source)
    validate_naming(definition, source)
    validate_bindings(definition, source)


def validate_descriptions(
    definition: dto.CompiledDefinition, source: dto.DesignSource
) -> None:
    instances = {row.id for row in definition.instances}
    terminals = {row.id for row in definition.terminals}
    unique(
        (row.instance_ref for row in source.components),
        "duplicate component description",
    )
    unique(
        (row.terminal_ref for row in source.terminals), "duplicate terminal description"
    )
    require(
        all(row.instance_ref in instances for row in source.components),
        "component description reference unavailable",
    )
    require(
        all(row.terminal_ref in terminals for row in source.terminals),
        "terminal description reference unavailable",
    )


def validate_naming(
    definition: dto.CompiledDefinition, source: dto.DesignSource
) -> None:
    nets = {row.id for row in definition.nets}
    unique((row.net_ref for row in source.net_naming), "duplicate net naming row")
    require(
        {row.net_ref for row in source.net_naming} == nets,
        "net naming inventory does not match canonical nets",
    )
    unique((row.id for row in source.schematic_graph.pages), "duplicate page reference")
    fields = source.schematic_graph.fields
    unique(
        ((source_id(row.source_key), row.field) for row in fields),
        "duplicate authored field",
    )
    for field in fields:
        validate_field_contexts(source, field, nets)
    for naming in source.net_naming:
        validate_winner(naming, fields)
    validate_naming_gaps(source, nets)


def validate_naming_gaps(source: dto.DesignSource, nets: set[str]) -> None:
    for gap in source.schematic_graph.naming_gaps:
        require(
            gap.net_ref is None or gap.net_ref in nets, "naming gap net unavailable"
        )
        if isinstance(gap.source_key, dto.SchematicSourceKey):
            validate_source_key(gap.source_key, source)


def validate_field_contexts(
    source: dto.DesignSource, field: dto.AuthoredField, nets: set[str]
) -> None:
    validate_field(field)
    for context in field.contexts:
        require(context.net_ref in nets, "authored context net unavailable")
        validate_page(
            source, field.source_key, context.page_ref, context.physical_document_key
        )


def validate_bindings(
    definition: dto.CompiledDefinition, source: dto.DesignSource
) -> None:
    nets = {row.id for row in definition.nets}
    instances = {row.id for row in definition.instances}
    terminals = {row.id for row in definition.terminals}
    bindings = source.schematic_graph.source_bindings
    unique(
        (
            (source_id(row.source_key), row.page_ref, row.physical_document_key)
            for row in bindings
        ),
        "duplicate source binding",
    )
    for binding in bindings:
        validate_page(
            source, binding.source_key, binding.page_ref, binding.physical_document_key
        )
        require(
            not active_field_binding(source, binding),
            "active field associations must derive from field contexts",
        )
        for target in binding.targets:
            validate_local_target(target, nets, terminals, instances)


def active_field_binding(source: dto.DesignSource, binding: dto.SourceBinding) -> bool:
    return any(
        field.source_key == binding.source_key
        and any(
            context.page_ref == binding.page_ref
            and context.physical_document_key == binding.physical_document_key
            and not context.removed
            for context in field.contexts
        )
        for field in source.schematic_graph.fields
    )


def validate_winner(
    naming: dto.DesignNetNaming, fields: list[dto.AuthoredField]
) -> None:
    origin = naming.origin
    if not isinstance(origin, dto.KnownNamingOrigin) or isinstance(
        origin.winning_field, UnsetType
    ):
        return
    winner = origin.winning_field
    require(
        origin.kind == "authored", "non-authored origin cannot assert a winning field"
    )
    field = next(
        (
            row
            for row in fields
            if row.source_key == winner.source_key and row.field == winner.field
        ),
        None,
    )
    require(field is not None, "winning field unavailable")
    require(
        field is not None
        and any(row.net_ref == naming.net_ref for row in field.contexts),
        "winning field is unrelated to named net",
    )


def validate_local_target(
    target: dto.LocalElectricalTarget,
    nets: set[str],
    terminals: set[str],
    instances: set[str],
) -> None:
    if isinstance(target, dto.LocalNetTarget):
        require(target.net_ref in nets, "source target net unavailable")
    elif isinstance(target, dto.LocalTerminalTarget):
        require(target.terminal_ref in terminals, "source target terminal unavailable")
    else:
        require(target.instance_ref in instances, "source target instance unavailable")


def system_table(rows: Iterable[SystemRow], kind: str) -> dict[bytes, SystemRow]:
    result: dict[bytes, SystemRow] = {}
    for row in rows:
        key = row.source_key
        require(
            isinstance(key, dto.SystemSourceKey) and key.object_kind == kind,
            "System source record kind mismatch",
        )
        encoded = source_id(key)
        require(encoded not in result, "duplicate System source identity")
        result[encoded] = row
    return result


def validate_system(
    index: ViewIndex, graph: AltiumStructuralGraph, definition: dto.CompiledDefinition
) -> None:
    source = definition.source
    if not isinstance(source, dto.SystemSource):
        raise TypeError("System validation requires a System source")
    tables = {
        kind: system_table(rows, kind)
        for kind, rows in [
            ("module", source.modules),
            ("entry", source.entries),
            ("pin", source.pins),
            ("connection", source.connections),
            ("physical_connection", source.physical_connections),
            ("pin_pair", source.links),
        ]
    }
    nets = {row.id for row in definition.nets}
    require(
        all(row.members for row in definition.nets),
        "native System canonical nets need admitted child membership",
    )
    validate_modules(definition, source)
    validate_native_owners(source, tables)
    for pin in source.pins:
        validate_pin(index, graph, definition, pin, source, nets)
    for link in source.links:
        validate_link(link, source, tables, nets)
    validate_drawings(source, tables)


def validate_modules(
    definition: dto.CompiledDefinition, source: dto.SystemSource
) -> None:
    instances = {row.id: row for row in definition.instances}
    for module in source.modules:
        if isinstance(module.instance_binding, dto.ExactInstance):
            bound = instances.get(module.instance_binding.instance_ref)
            require(
                bound is not None and isinstance(bound.definition_ref, str),
                "exact module binding is not a child instance",
            )


def validate_native_owners(
    source: dto.SystemSource, tables: dict[str, dict[bytes, SystemRow]]
) -> None:
    owners = tables["module"] | tables["connection"]
    for entry in source.entries:
        require(
            source_id(entry.owner_source_key) in owners,
            "System entry owner unavailable",
        )
        require(
            entry.source_key.document_path == entry.owner_source_key.document_path,
            "entry and owner document differ",
        )
        require(
            entry.source_key.owner_path[:-1] == entry.owner_source_key.owner_path,
            "System entry source contradicts owner",
        )
    for physical in source.physical_connections:
        require(
            source_id(physical.connection_source_key) in tables["connection"],
            "physical connection owner unavailable",
        )
        require(
            physical.source_key.document_path
            == physical.connection_source_key.document_path,
            "physical connection and owner document differ",
        )
        require(
            physical.source_key.owner_path[
                : len(physical.connection_source_key.owner_path)
            ]
            == physical.connection_source_key.owner_path,
            "physical source contradicts connection owner",
        )


def validate_drawings(
    source: dto.SystemSource, tables: dict[str, dict[bytes, SystemRow]]
) -> None:
    if not isinstance(source.drawing_associations, list):
        return
    unique(
        (source_id(row.drawing_source_key) for row in source.drawing_associations),
        "duplicate drawing source association",
    )
    admitted = {key for table in tables.values() for key in table}
    for association in source.drawing_associations:
        require(
            all(source_id(key) in admitted for key in association.logical_source_keys),
            "drawing association logical source unavailable",
        )


def validate_pin(
    index: ViewIndex,
    graph: AltiumStructuralGraph,
    definition: dto.CompiledDefinition,
    pin: dto.SystemPin,
    source: dto.SystemSource,
    nets: set[str],
) -> None:
    if pin.entry_source_key is not None:
        require(
            any(row.source_key == pin.entry_source_key for row in source.entries),
            "effective pin entry unavailable",
        )
    validate_net_binding(pin.system_net_binding, nets)
    if not isinstance(pin.child_binding, dto.ExactChildTerminal):
        return
    child = pin.child_binding.target
    current = child_definition(index, definition, child.instance_path)
    require(
        child.terminal_ref in {row.id for row in current.terminals},
        "exact child terminal unavailable",
    )
    validate_child_module(source, pin, child.instance_path)
    if isinstance(pin.system_net_binding, dto.ExactNet):
        leaves = graph.terminals_for_net(definition.id, pin.system_net_binding.net_ref)
        require(
            (tuple(child.instance_path), child.terminal_ref) in leaves,
            "exact System binding contradicts child terminal membership",
        )


def child_definition(
    index: ViewIndex, definition: dto.CompiledDefinition, path: list[str]
) -> dto.CompiledDefinition:
    require(bool(path), "System child terminal target needs a child occurrence")
    current = definition
    for token in path:
        instance = next((row for row in current.instances if row.id == token), None)
        require(
            instance is not None and isinstance(instance.definition_ref, str),
            "exact child path unavailable",
        )
        if instance is not None and isinstance(instance.definition_ref, str):
            current = index.definitions[instance.definition_ref]
    return current


def validate_child_module(
    source: dto.SystemSource, pin: dto.SystemPin, path: list[str]
) -> None:
    module = next(
        (
            row
            for row in source.modules
            if row.source_key.document_path == pin.source_key.document_path
            and pin.source_key.owner_path[: len(row.source_key.owner_path)]
            == row.source_key.owner_path
        ),
        None,
    )
    require(
        module is not None and isinstance(module.instance_binding, dto.ExactInstance),
        "exact child pin has no exact native module owner",
    )
    if module is not None and isinstance(module.instance_binding, dto.ExactInstance):
        require(
            path[0] == module.instance_binding.instance_ref,
            "child pin contradicts module occurrence",
        )


def validate_net_binding(binding: dto.NetBinding, nets: set[str]) -> None:
    if isinstance(binding, dto.ExactNet):
        require(binding.net_ref in nets, "exact System net unavailable")


def validate_link(
    link: dto.SystemLink,
    source: dto.SystemSource,
    tables: dict[str, dict[bytes, SystemRow]],
    nets: set[str],
) -> None:
    require(
        len(link.endpoints) == 2, "System link must preserve exactly two endpoint slots"
    )
    require(
        source_id(link.physical_connection_source_key) in tables["physical_connection"],
        "link physical connection unavailable",
    )
    require(
        link.source_key.owner_path[:-1]
        == link.physical_connection_source_key.owner_path,
        "link source contradicts physical owner",
    )
    require(
        link.source_key.document_path
        == link.physical_connection_source_key.document_path,
        "link and physical owner document differ",
    )
    validate_net_binding(link.system_net_binding, nets)
    bindings: set[str] = set()
    for endpoint in link.endpoints:
        if not isinstance(endpoint, dto.PresentEndpoint):
            continue
        pin = next(
            (row for row in source.pins if row.source_key == endpoint.source_key), None
        )
        require(pin is not None, "present link pin unavailable")
        if pin is not None and isinstance(pin.system_net_binding, dto.ExactNet):
            bindings.add(pin.system_net_binding.net_ref)
    require(
        len(bindings) <= 1,
        "connected native link endpoints contradict canonical System membership",
    )
    if isinstance(link.system_net_binding, dto.ExactNet):
        require(
            not bindings or bindings == {link.system_net_binding.net_ref},
            "link net contradicts endpoint canonical binding",
        )
