"""Project retained realized-page evidence without rebuilding connectivity."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections import defaultdict
from dataclasses import dataclass
from typing import cast

import msgspec

from ._compiler_source import _AdmittedComponentSource, _CompilerDocumentSource
from ._prepared_compiled_view import _canonical_targets
from ._prepared_design_graph import _PreparedDesignGraph
from .altium_compiled_design_model import (
    AltiumCompiledDesign,
    AltiumCompiledPhysicalDocument,
)
from ._sch_source_projection import _source_object_key
from .altium_compiled_design_support import _compiler_pin_unique_id
from .altium_compiled_schematic_graph import AltiumCompiledSchematicGraph
from .altium_compiled_schematic_graph_identity import (
    SOURCE_UUID_KEY,
    SOURCE_SUBOBJECT_KEY,
    compiled_schematic_pin_source_identity,
)
from .sch_compiled_design.generated import models as dto
from .sch_paint_ir._source_identity import _source_record_kind


@dataclass(frozen=True, slots=True)
class _Context:
    compiled: AltiumCompiledDesign
    graph: AltiumCompiledSchematicGraph
    prepared: _PreparedDesignGraph
    paths: Mapping[str, str]
    keys: Mapping[tuple[str, int], dto.SchematicSourceKey]
    physical_by_page: Mapping[str, AltiumCompiledPhysicalDocument]
    components: Mapping[tuple[str, str], Sequence[_AdmittedComponentSource]]
    records: Mapping[tuple[str, str, str], Sequence[object]]
    pins: Mapping[tuple[str, bytes], Sequence[tuple[int, object]]]
    bindings: Mapping[tuple[str, bytes], Sequence[dto.LocalElectricalTarget]]


def prepare_schematic(
    compiled: AltiumCompiledDesign,
    prepared: _PreparedDesignGraph,
    sources: Sequence[_CompilerDocumentSource],
    paths: Mapping[str, str],
    keys: Mapping[tuple[str, int], dto.SchematicSourceKey],
    source: dto.DesignSource,
) -> dto.CompilationSchematic:
    graph = compiled.compiled_schematic_graph
    context = compiled._realized_page_context
    if graph is None or context is None:
        raise RuntimeError(
            "successful compilation has no realized-page producer evidence"
        )
    physical = {row.id: row for row in compiled.physical_documents}
    by_page = {
        row.realized_page_ref: physical[row.physical_document_id] for row in context
    }
    if len(by_page) != len(graph.page_occurrences) or set(by_page) != {
        str(row["id"]) for row in graph.page_occurrences
    }:
        raise RuntimeError(
            "retained realized-page producer evidence contradicts graph pages"
        )
    components, pins, pin_issues = _component_index(compiled, sources)
    ctx = _Context(
        compiled,
        graph,
        prepared,
        paths,
        keys,
        by_page,
        components,
        _native_records(compiled, sources),
        pins,
        {
            (
                row.physical_document_key,
                msgspec.json.encode(row.source_key),
            ): row.targets
            for row in source.schematic_graph.source_bindings
        },
    )
    body_sources: dict[str, _AdmittedComponentSource | None] = {}
    bodies = [_body(ctx, row, body_sources) for row in graph.component_occurrences]
    issues = [*source.schematic_graph.issues, *pin_issues]
    contacts = _contacts(ctx, body_sources, issues)
    result = dto.CompilationSchematic(
        pages=_pages(ctx),
        bodies=bodies,
        contacts=contacts,
        local_islands=_islands(ctx, contacts),
        hierarchy_links=_hierarchy(ctx, contacts, issues),
        issues=issues,
    )
    from ._compilation_harness import retain_members

    retain_members(ctx, result)
    return result


def _pages(ctx: _Context) -> list[dto.CompilationPage]:
    metadata = {
        row.page_occurrence_ref: row for row in ctx.compiled.physical_page_metadata
    }
    parent = _page_parents(ctx)
    result: list[dto.CompilationPage] = []
    for row in ctx.graph.page_occurrences:
        ref = str(row["id"])
        physical = ctx.physical_by_page[ref]
        page = metadata[ref]
        result.append(
            dto.CompilationPage(
                id=ref,
                document_path=ctx.paths[physical.logical_document_id],
                physical_document_key=physical.id,
                display_name=str(row["display_name"]),
                sheet_number=str(row.get("sheet_number", "")),
                instance_order=cast(int, row["instance_order"]),
                parent=parent.get(ref, msgspec.UNSET),
                altium=dto.CompilationAltiumPage(
                    physical_instance_path=page.physical_instance_path,
                    channel_index=page.channel_index,
                    channel_prefix=page.channel_prefix,
                    channel_alpha=page.channel_alpha,
                    room_name=page.room_name,
                    physical_room_name=page.physical_room_name,
                    document_number=page.document_number,
                ),
            )
        )
    return result


def _page_parents(ctx: _Context) -> dict[str, dto.CompilationPageParent]:
    by_unit = {
        str(row["unit_occurrence_ref"]): str(row["id"])
        for row in ctx.graph.page_occurrences
    }
    result: dict[str, dto.CompilationPageParent] = {}
    for row in ctx.graph.hierarchy_occurrences:
        parent = str(row["parent_page_occurrence_ref"])
        child = by_unit[str(row["child_unit_occurrence_ref"])]
        if child in result:
            raise RuntimeError("realized page has multiple hierarchy parents")
        uid = str(
            cast(dict[str, object], row["source_identity"]).get(SOURCE_UUID_KEY, "")
        )
        evidence = _record_evidence(ctx, parent, "sheet_symbol", uid)
        result[child] = dto.CompilationPageParent(
            page_ref=parent, sheet_symbol=evidence
        )
    return result


def _component_index(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
) -> tuple[
    dict[tuple[str, str], list[_AdmittedComponentSource]],
    dict[tuple[str, bytes], list[tuple[int, object]]],
    list[dto.LocalIssue],
]:
    components: dict[tuple[str, str], list[_AdmittedComponentSource]] = defaultdict(
        list
    )
    pins: dict[tuple[str, bytes], list[tuple[int, object]]] = defaultdict(list)
    issues: list[dto.LocalIssue] = []
    for logical in compiled.logical_documents:
        for component in sources[logical.ordinal].get_components():
            components[logical.id, component.unique_id].append(component)
            for pin in component.pins:
                pin_uid = _compiler_pin_unique_id(pin, component)
                if not component.unique_id.strip() and not pin_uid.strip():
                    issues.append(
                        dto.LocalIssue(
                            reason="pin source identity unavailable: component and effective pin UID are both absent"
                        )
                    )
                    continue
                signature = compiled_schematic_pin_source_identity(
                    component_source_uid=component.unique_id,
                    owner_part_id=pin.owner_part_id,
                    pin_designator=pin.designator or "",
                    pin_name=pin.name or "",
                    pin_source_uid=pin_uid,
                )
                pins[logical.id, _pin_signature(signature)].append(
                    (id(component.record), pin)
                )
    return dict(components), dict(pins), issues


def _native_records(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
) -> dict[tuple[str, str, str], list[object]]:
    """Keep native candidate cardinality independent of locator admission.

    Records are keyed as the compiler keys them: the stored UniqueID, else
    the file slot of a record that stores none.
    """
    result: dict[tuple[str, str, str], list[object]] = defaultdict(list)
    for logical in compiled.logical_documents:
        for record in sources[logical.ordinal]._document.all_objects:
            kind = _source_record_kind(record)
            uid = _source_object_key(record)
            if kind is not None and uid:
                result[logical.id, kind, uid].append(record)
    return dict(result)


def _pin_signature(identity: Mapping[str, object]) -> bytes:
    return msgspec.json.encode(dict(sorted(identity.items())))


def _body(
    ctx: _Context,
    row: dict[str, object],
    selected: dict[str, _AdmittedComponentSource | None],
) -> dto.CompilationBody:
    page = str(row["page_occurrence_ref"])
    uid = str(cast(dict[str, object], row["source_identity"]).get(SOURCE_UUID_KEY, ""))
    logical = ctx.physical_by_page[page].logical_document_id
    candidates = ctx.components.get((logical, uid), ())
    source = candidates[0] if len(candidates) == 1 else None
    selected[str(row["id"])] = source
    evidence = _evidence(
        ctx, page, "component", uid, ctx.records.get((logical, "component", uid), ())
    )
    return dto.CompilationBody(
        id=str(row["id"]),
        page_ref=page,
        source=evidence,
        instance_binding=_body_binding(ctx, page, evidence),
        part=cast(int, row["unit"]),
        display_mode=cast(int, row["body_style"]),
        authored=_authored(source),
    )


def _authored(
    source: _AdmittedComponentSource | None,
) -> dto.CompilationAuthoredComponent:
    if source is None:
        raise RuntimeError(
            "compiled drawn body has no unique retained source component"
        )
    return dto.CompilationAuthoredComponent(
        designator=source.designator,
        value=source.value,
        description=source.description,
        library_ref=source.library_ref,
        footprint=source.footprint,
        parameters={row.name: row.text or "" for row in source.parameters},
    )


def _targets(
    ctx: _Context,
    page: str,
    evidence: dto.CompilationSourceEvidence,
    family: type[dto.LocalInstanceTarget] | type[dto.LocalTerminalTarget],
) -> list[dto.LocalElectricalTarget]:
    if not isinstance(evidence, dto.CompilationExactSource):
        return []
    physical = ctx.physical_by_page[page].id
    return [
        target
        for target in ctx.bindings.get(
            (physical, msgspec.json.encode(evidence.source_key)), ()
        )
        if isinstance(target, family)
    ]


def _body_binding(
    ctx: _Context, page: str, evidence: dto.CompilationSourceEvidence
) -> dto.InstanceBinding:
    targets = _targets(ctx, page, evidence, dto.LocalInstanceTarget)
    if len(targets) > 1:
        raise ValueError(
            "precise body source has contradictory canonical instance targets"
        )
    if targets and isinstance(targets[0], dto.LocalInstanceTarget):
        return dto.ExactInstance(instance_ref=targets[0].instance_ref)
    return dto.Unresolved(
        reason="drawn body has no admitted canonical physical component"
    )


def _evidence(
    ctx: _Context, page: str, kind: dto.RecordKind, uid: str, records: Sequence[object]
) -> dto.CompilationSourceEvidence:
    logical = ctx.physical_by_page[page].logical_document_id
    keys = [
        ctx.keys[logical, id(record)]
        for record in records
        if (logical, id(record)) in ctx.keys
    ]
    if len(records) == 1 and len(keys) == 1:
        return dto.CompilationExactSource(source_key=keys[0])
    carrier = (
        dto.CompilationAmbiguousSource
        if len(records) > 1
        else dto.CompilationUnavailableSource
    )
    return carrier(
        document_path=ctx.paths[logical],
        record_kind=kind,
        observed_unique_id=uid or None,
        reason="retained source selector ambiguous"
        if len(records) > 1
        else "retained source selector unavailable",
    )


def _record_evidence(
    ctx: _Context, page: str, kind: dto.RecordKind, uid: str
) -> dto.CompilationSourceEvidence:
    logical = ctx.physical_by_page[page].logical_document_id
    records = ctx.records.get((logical, kind, uid), ())
    return _evidence(ctx, page, kind, uid, records)


def _contacts(
    ctx: _Context,
    body_sources: dict[str, _AdmittedComponentSource | None],
    issues: list[dto.LocalIssue],
) -> list[dto.CompilationContact]:
    result: list[dto.CompilationContact] = []
    roles = {"component_pin", "port", "sheet_entry", "harness_entry", "power_port"}
    for row in ctx.graph.terminal_occurrences:
        if row["role"] not in roles:
            issues.append(
                dto.LocalIssue(reason=f"Unadmitted local interface role: {row['role']}")
            )
            continue
        result.append(_contact(ctx, row, body_sources))
    return result


def _contact(
    ctx: _Context,
    row: dict[str, object],
    body_sources: dict[str, _AdmittedComponentSource | None],
) -> dto.CompilationContact:
    page = str(row["page_occurrence_ref"])
    role = cast(dto.CompilationContactRole, row["role"])
    identity = cast(dict[str, object], row["source_identity"])
    uid = str(identity.get(SOURCE_UUID_KEY, ""))
    body_ref = row.get("component_occurrence_ref")
    if role == "component_pin":
        body = body_sources.get(str(body_ref)) if body_ref is not None else None
        logical = ctx.physical_by_page[page].logical_document_id
        records = [
            record
            for owner, record in ctx.pins.get((logical, _pin_signature(identity)), ())
            if body is None or owner == id(body.record)
        ]
        if body is None and SOURCE_SUBOBJECT_KEY not in identity:
            # Without an owned body, electrical admission cannot disambiguate
            # a native UID shared with a pin missing from the admitted index.
            native = ctx.records.get((logical, "pin", uid), ())
            records = list(
                {id(record): record for record in [*records, *native]}.values()
            )
        evidence = _evidence(ctx, page, "pin", uid, records)
        binding = _terminal_binding(ctx, page, evidence)
    else:
        evidence = _interface_evidence(ctx, page, cast(dto.RecordKind, role), uid)
        binding = dto.NotApplicable(
            reason="source interface is not a physical component terminal"
        )
    return dto.CompilationContact(
        id=str(row["id"]),
        page_ref=page,
        source=evidence,
        body_ref=str(body_ref) if body_ref is not None else msgspec.UNSET,
        role=role,
        name=str(row.get("name", "")),
        hardware_designation=str(row.get("pin_designator", "")),
        terminal_binding=binding,
    )


def _interface_evidence(
    ctx: _Context, page: str, kind: dto.RecordKind, uid: str
) -> dto.CompilationSourceEvidence:
    """A harness port's member contact has the port as its source record.

    Altium lists the port in each of its members' nets (the compile oracle's
    port items, IsInferredFromHarness), so the member realizes the port.
    """
    logical = ctx.physical_by_page[page].logical_document_id
    if (
        kind == "harness_entry"
        and not ctx.records.get((logical, kind, uid))
        and ctx.records.get((logical, "port", uid))
    ):
        kind = "port"
    return _record_evidence(ctx, page, kind, uid)


def _terminal_binding(
    ctx: _Context, page: str, evidence: dto.CompilationSourceEvidence
) -> dto.CompilationTerminalBinding:
    targets = _targets(ctx, page, evidence, dto.LocalTerminalTarget)
    if len(targets) > 1:
        raise ValueError(
            "precise pin source has contradictory canonical terminal targets"
        )
    if targets and isinstance(targets[0], dto.LocalTerminalTarget):
        return dto.CompilationExactTerminal(terminal_ref=targets[0].terminal_ref)
    return dto.Unresolved(
        reason="drawn contact has no admitted canonical physical terminal"
    )


def _islands(
    ctx: _Context, contacts: list[dto.CompilationContact]
) -> list[dto.CompilationIsland]:
    targets = _canonical_targets(ctx.compiled, ctx.prepared)
    contact_refs: dict[str, set[str]] = defaultdict(set)
    for contact in ctx.graph.terminal_occurrences:
        if isinstance(contact.get("local_net_occurrence_ref"), str):
            contact_refs[str(contact["local_net_occurrence_ref"])].add(
                str(contact["id"])
            )
    admitted = {contact.id for contact in contacts}
    result: list[dto.CompilationIsland] = []
    for row in ctx.graph.local_net_occurrences:
        identity = cast(dict[str, object], row["source_identity"])
        canonical = targets.get(
            str(identity.get("sch.source_key.compiled_net", "")), set()
        )
        binding = _net_binding(canonical)
        refs = contact_refs[str(row["id"])]
        result.append(
            dto.CompilationIsland(
                id=str(row["id"]),
                page_ref=str(row["page_occurrence_ref"]),
                name=str(row["display_name"]),
                qualified_name=str(row["qualified_name"]),
                aliases=cast(list[str], row["aliases"]),
                contact_refs=sorted(refs & admitted),
                net_binding=binding,
            )
        )
    return result


def _net_binding(targets: set[str]) -> dto.NetBinding:
    if len(targets) == 1:
        return dto.ExactNet(net_ref=next(iter(targets)))
    if targets:
        return dto.Ambiguous(
            reason="local island has several admitted canonical ancestor targets"
        )
    return dto.Unresolved(
        reason="local island has no admitted canonical ancestor target"
    )


def _hierarchy(
    ctx: _Context, contacts: list[dto.CompilationContact], issues: list[dto.LocalIssue]
) -> list[dto.CompilationHierarchyLink]:
    admitted = {row.id for row in contacts}
    result: list[dto.CompilationHierarchyLink] = []
    for row in ctx.graph.hierarchy_terminal_bindings:
        parent, child = (
            str(row["parent_terminal_occurrence_ref"]),
            str(row["child_terminal_occurrence_ref"]),
        )
        if parent not in admitted or child not in admitted:
            issues.append(
                dto.LocalIssue(
                    reason="hierarchy contact lies outside admitted local-interface inventory"
                )
            )
            continue
        result.append(
            dto.CompilationHierarchyLink(
                parent_contact_ref=parent, child_contact_ref=child
            )
        )
    return result
