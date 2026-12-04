"""Frozen source associations for the prepared Design relationship view."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

import msgspec

from ._compiled_source_trace import _SourceFieldKey
from ._compiler_source import _CompilerDocumentSource
from ._prepared_design_graph import _PreparedDesignGraph
from ._sch_source_admission import _SourceAdmission
from ._sch_source_projection import _source_object_key
from .altium_compiled_design_model import AltiumCompiledDesign
from .altium_compiled_design_model import AltiumCompiledNet, AltiumCompiledNetItem
from .altium_common_enums import ComponentKind
from .altium_compiled_design_support import _parse_entry_repeat
from .altium_design_compiler import (
    _compiled_compile_mask_bounds,
    _compiled_pin_hotspot,
    _compiled_point_inside_any_mask,
)
from .altium_record_sch__component import AltiumSchComponent
from .altium_record_sch__net_label import AltiumSchNetLabel
from .altium_record_sch__pin import AltiumSchPin
from .altium_record_sch__wire import AltiumSchWire
from .altium_sch_display_mode import pin_belongs_to_component_view
from .sch_compiled_design import generated as dto
from .sch_paint_ir._source_identity import source_links


def _source_keys(
    sources: Sequence[_CompilerDocumentSource],
    paths: Mapping[str, str],
    compiled: AltiumCompiledDesign,
) -> dict[tuple[str, int], dto.SchematicSourceKey]:
    keys: dict[tuple[str, int], dto.SchematicSourceKey] = {}
    for logical in compiled.logical_documents:
        source = sources[logical.ordinal]
        # Paint locators count excluded and invisible records too; electrical
        # admission is applied only when source facts are attached below.
        records = tuple(source._document.all_objects)
        parents = {id(record): source._source_parent(record) for record in records}
        admission = _SourceAdmission.for_rendering(
            records, parents=parents, document_root=source._document.sheet
        )
        links = source_links(
            records,
            admission.parent_by_source_id,
            set(parents),
            portable_source_identity=True,
        )
        for record in source.all_objects:
            link = links.get(id(record))
            if link is not None:
                locator = msgspec.convert(
                    msgspec.to_builtins(link.locator), type=dto.OwnedSourceLocator
                )
                keys[logical.id, id(record)] = dto.SchematicSourceKey(
                    document_path=paths[logical.id], locator=locator
                )
    return keys


def _canonical_target_seeds(view: _PreparedDesignGraph) -> list[tuple[str, str]]:
    reverse = {native: canonical for canonical, native in view.native_net_keys.items()}
    seeds = [(native, canonical) for canonical, native in view.native_net_keys.items()]
    seeds.extend(
        (lone_net, reverse[owner_net])
        for lone_net, owner_net in view.partition_proof.lone_copy_owners.items()
        if owner_net in reverse
    )
    return seeds


def _canonical_targets(
    compiled: AltiumCompiledDesign, view: _PreparedDesignGraph
) -> dict[str, set[str]]:
    targets: dict[str, set[str]] = defaultdict(set)
    by_id = {net.id: net for net in compiled.nets}
    for native, canonical in _canonical_target_seeds(view):
        pending = [native]
        visited: set[str] = set()
        while pending:
            key = pending.pop()
            if key in visited:
                continue
            visited.add(key)
            targets[key].add(canonical)
            row = by_id.get(key)
            if row is not None:
                pending.extend(row.source_net_ids)
                pending.extend(row.link_ids)
    return targets


def _fields(
    view: _PreparedDesignGraph, keys: Mapping[tuple[str, int], dto.SchematicSourceKey]
) -> tuple[list[dto.AuthoredField], list[dto.NamingGap]]:
    by_field: dict[_SourceFieldKey, list[dto.FieldContext]] = {}
    for net in view.definition.nets:
        for row in view.fields_for_net(net.id):
            by_field.setdefault(row.field, []).append(
                dto.FieldContext(
                    page_ref=row.physical_document_key or None,
                    physical_document_key=row.physical_document_key,
                    net_ref=net.id,
                    effective_value=row.effective_value,
                    removed=row.removed,
                )
            )
    fields: list[dto.AuthoredField] = []
    gaps: list[dto.NamingGap] = []
    for field_key, authored in view.source_trace.fields.items():
        contexts = by_field.get(field_key, [])
        if not contexts:
            continue
        key = keys.get((field_key.logical_document_key, id(authored.record)))
        if key is None:
            gaps.extend(
                dto.NamingGap(net_ref=row.net_ref, reason="source locator unavailable")
                for row in contexts
            )
        else:
            fields.append(
                dto.AuthoredField(
                    source_key=key,
                    field=field_key.field_key,
                    raw_value=authored.raw_value,
                    contexts=contexts,
                )
            )
    return fields, gaps


@dataclass
class _BindingInventory:
    keys: Mapping[tuple[str, int], dto.SchematicSourceKey]
    owners: Mapping[tuple[str, int], dto.SchematicSourceKey] = field(
        default_factory=dict
    )
    rows: dict[
        tuple[str, str], tuple[dto.SchematicSourceKey, list[dto.LocalElectricalTarget]]
    ] = field(default_factory=dict)
    issues: list[dto.LocalIssue] = field(default_factory=list)

    def add(
        self,
        logical: str,
        physical: str,
        record: object,
        target: dto.LocalElectricalTarget,
    ) -> None:
        source_key = self.keys.get((logical, id(record)))
        if source_key is None:
            owner = self.owners.get((logical, id(record)))
            self.issues.append(
                dto.LocalIssue(
                    source_key=msgspec.UNSET if owner is None else owner,
                    reason="source locator unavailable"
                    if owner is None
                    else "child source locator unavailable",
                )
            )
            return
        key = (physical, msgspec.json.encode(source_key).decode("utf-8"))
        if key not in self.rows:
            self.rows[key] = source_key, []
        if target not in self.rows[key][1]:
            self.rows[key][1].append(target)


def _body_bindings(view: _PreparedDesignGraph, inventory: _BindingInventory) -> None:
    identity = view.identity_proof
    if identity is None:
        raise RuntimeError("canonical Design identity unavailable")
    for body in view.terminal_trace.bodies:
        component = identity.component_ids.get(body.compiled_component_key)
        if component is not None:
            inventory.add(
                body.logical_document_key,
                body.physical_document_key,
                body.source.record,
                dto.LocalInstanceTarget(instance_ref=component),
            )


def _pin_bindings(view: _PreparedDesignGraph, inventory: _BindingInventory) -> None:
    identity = view.identity_proof
    if identity is None:
        raise RuntimeError("canonical Design identity unavailable")
    reverse = {native: canonical for canonical, native in view.native_net_keys.items()}
    # A lone copy of a common pin is the same physical terminal as its
    # connected copy, and a hidden pin with no hidden net name is a terminal
    # in no net; each selects its terminal.
    unnetted = view.partition_proof.lone_copies | frozenset(
        view.partition_proof.hidden_pins
    )
    for row in view.terminal_trace.terminals:
        if row.compiled_scope == "compiled_flat":
            if (
                row.compiled_net_key not in reverse
                and row.compiled_net_key not in unnetted
            ):
                continue
        elif row.compiled_scope == "physical_local":
            # The physical pin collector keeps one pin per designator, as
            # Altium's compiled model does; a copy it merged (a repeated
            # designator, or a pin each part carries) is the same terminal.
            if (row.component.logical_document_key, id(row.source_pin)) not in (
                inventory.keys
            ):
                continue
        else:
            continue
        terminal = identity.terminal_ids.get(
            (row.component.compiled_component_key, row.hardware_designation)
        )
        if terminal is None:
            continue
        inventory.add(
            row.component.logical_document_key,
            row.component.physical_document_key,
            row.source_pin,
            dto.LocalTerminalTarget(terminal_ref=terminal),
        )


def _merged_pin_bindings(
    view: _PreparedDesignGraph, inventory: _BindingInventory
) -> None:
    """Bind each drawn pin the physical pin collector merged to its terminal.

    The collector keeps one pin per designator, as Altium's compiled model
    does (a compile oracle lists a connector's four MT pins once). A drawn pin
    it merged away, one sharing a traced pin's
    designator on the same placed part, is that pin's terminal.
    """
    identity = view.identity_proof
    if identity is None:
        raise RuntimeError("canonical Design identity unavailable")
    traced: dict[tuple[str, int, str], tuple[str, str, AltiumSchComponent]] = {}
    for row in view.terminal_trace.terminals:
        terminal = identity.terminal_ids.get(
            (row.component.compiled_component_key, row.hardware_designation)
        )
        owner = row.component.source.record
        if terminal is None or not pin_belongs_to_component_view(row.source_pin, owner):
            continue
        traced.setdefault(
            (
                row.component.logical_document_key,
                id(owner),
                str(row.source_pin.designator),
            ),
            (terminal, row.component.physical_document_key, owner),
        )
    for (logical, _, designator), (terminal, physical, owner) in traced.items():
        for child in owner.children:
            if (
                not isinstance(child, AltiumSchPin)
                or str(child.designator) != designator
                or not pin_belongs_to_component_view(child, owner)
            ):
                continue
            key = inventory.keys.get((logical, id(child)))
            if key is None:
                continue
            if (physical, msgspec.json.encode(key).decode("utf-8")) in inventory.rows:
                continue
            inventory.add(
                logical, physical, child, dto.LocalTerminalTarget(terminal_ref=terminal)
            )


def _record_index(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    keys: Mapping[tuple[str, int], dto.SchematicSourceKey],
) -> dict[tuple[str, str, str], list[object]]:
    records: dict[tuple[str, str, str], list[object]] = defaultdict(list)
    for logical in compiled.logical_documents:
        for record in sources[logical.ordinal].all_objects:
            key = keys.get((logical.id, id(record)))
            uid = _source_object_key(record)
            if key is not None and uid:
                records[logical.id, key.locator.record_kind, uid].append(record)
    return records


def _owner_keys(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    keys: Mapping[tuple[str, int], dto.SchematicSourceKey],
) -> dict[tuple[str, int], dto.SchematicSourceKey]:
    owners: dict[tuple[str, int], dto.SchematicSourceKey] = {}
    for logical in compiled.logical_documents:
        source = sources[logical.ordinal]
        for record in source.all_objects:
            parent = source._source_parent(record)
            key = keys.get((logical.id, id(parent)))
            if key is not None:
                owners[logical.id, id(record)] = key
    return owners


def _item_binding(
    item: AltiumCompiledNetItem,
    net: AltiumCompiledNet,
    canonical: str,
    records: Mapping[tuple[str, str, str], Sequence[object]],
    physical_logical: Mapping[str, str],
    inventory: _BindingInventory,
) -> None:
    if item.removed or item.kind not in {"wire", "junction", "bus", "signal_harness"}:
        return
    physical = item.physical_document_id
    if not physical and len(net.physical_document_ids) == 1:
        physical = net.physical_document_ids[0]
    logical = physical_logical.get(physical, "")
    candidates = records.get(
        (logical, item.kind, item.element_id or item.object_id), ()
    )
    if len(candidates) != 1:
        _association_issues(logical, candidates, inventory)
        return
    inventory.add(
        logical, physical, candidates[0], dto.LocalNetTarget(net_ref=canonical)
    )


def _association_issues(
    logical: str, candidates: Sequence[object], inventory: _BindingInventory
) -> None:
    keys = [
        key
        for record in candidates
        if (key := inventory.keys.get((logical, id(record)))) is not None
    ]
    if not keys:
        inventory.issues.append(
            dto.LocalIssue(reason="graphical source unavailable or ambiguous")
        )
    else:
        inventory.issues.extend(
            dto.LocalIssue(
                source_key=key, reason="graphical source association ambiguous"
            )
            for key in keys
        )


def _line_bindings(
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
    sources: Sequence[_CompilerDocumentSource],
    inventory: _BindingInventory,
) -> None:
    records = _record_index(compiled, sources, inventory.keys)
    physical_logical = {
        row.id: row.logical_document_id for row in compiled.physical_documents
    }
    reverse = {native: canonical for canonical, native in view.native_net_keys.items()}
    for net in compiled.nets:
        canonical = reverse.get(net.id)
        if canonical is None:
            continue
        for item in net.items:
            _item_binding(item, net, canonical, records, physical_logical, inventory)


def _graphical_part_bindings(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    inventory: _BindingInventory,
) -> None:
    """Bind each Graphical part, page by page, to no electrical target.

    Altium removes Graphical parts from the compiled model
    (Altium's graphical part removal), so such a part has
    no electrical target; its binding records exactly that.
    """
    for logical in compiled.logical_documents:
        pages = [
            row.id
            for row in compiled.physical_documents
            if row.logical_document_id == logical.id
        ]
        for record in sources[logical.ordinal].all_objects:
            if not isinstance(record, AltiumSchComponent):
                continue
            if int(record.component_kind) != ComponentKind.GRAPHICAL:
                continue
            key = inventory.keys.get((logical.id, id(record)))
            if key is None:
                continue
            encoded = msgspec.json.encode(key).decode("utf-8")
            for physical in pages:
                inventory.rows.setdefault((physical, encoded), (key, []))


def _masked_pin_bindings(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    inventory: _BindingInventory,
) -> None:
    """Bind each pin inside a compile mask, page by page, to no electrical target.

    Altium's compiled model leaves out a pin whose connection point lies inside an
    expanded compile mask, as both compilers do. Such a pin has no electrical target,
    and its binding records exactly that; a pin that already has a binding keeps it.
    """
    for logical in compiled.logical_documents:
        source = sources[logical.ordinal]
        masks = _compiled_compile_mask_bounds(source)
        if not masks:
            continue
        pages = [
            row.id
            for row in compiled.physical_documents
            if row.logical_document_id == logical.id
        ]
        for record in source.all_objects:
            if not isinstance(record, AltiumSchPin) or record.is_hidden:
                continue
            if not _compiled_point_inside_any_mask(
                _compiled_pin_hotspot(record), masks
            ):
                continue
            key = inventory.keys.get((logical.id, id(record)))
            if key is None:
                continue
            encoded = msgspec.json.encode(key).decode("utf-8")
            for physical in pages:
                inventory.rows.setdefault((physical, encoded), (key, []))


def _unnetted_line_bindings(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    inventory: _BindingInventory,
) -> None:
    """Bind a wire or blank net label that no net holds, page by page, to no target.

    Altium creates a signal only from pins (its part processing), net links that hold an
    active trace object (its net link processing returns when the link has none),
    floating trace objects, hidden pins and harness entries, so a wire whose link holds
    none of them (a stub that touches nothing) is in no signal. A net label with blank
    text names nothing and is no net item: no compile oracle lists a blank label. Each
    has no electrical target, and its binding records exactly that; one that already has
    a binding keeps it.
    """
    for logical in compiled.logical_documents:
        pages = [
            row.id
            for row in compiled.physical_documents
            if row.logical_document_id == logical.id
        ]
        for record in sources[logical.ordinal].all_objects:
            if not _is_unnetted_line_record(record):
                continue
            key = inventory.keys.get((logical.id, id(record)))
            if key is None:
                continue
            encoded = msgspec.json.encode(key).decode("utf-8")
            for physical in pages:
                inventory.rows.setdefault((physical, encoded), (key, []))


def _is_unnetted_line_record(record: object) -> bool:
    if isinstance(record, AltiumSchWire):
        return True
    return isinstance(record, AltiumSchNetLabel) and not (record.text or "").strip()


def _is_unnetted_entry_kind(item: AltiumCompiledNetItem) -> bool:
    if item.kind == "sheet_entry":
        return _parse_entry_repeat(item.name) is not None
    return item.kind == "harness_entry"


def _unnetted_harness_entry_bindings(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    inventory: _BindingInventory,
    field_keys: set[bytes],
) -> None:
    """Bind an entry no flattened net holds, on its page, to no target.

    A harness entry is no netlist item in Altium. A member signal whose only
    other objects are ports and sheet entries that hierarchical flattening
    consumes (ports linked to parent sheet entries) leaves Altium's
    flattened netlist with no net, so an entry
    that only such a signal holds has no electrical target. So has a
    Repeat(NAME) sheet entry with no label NAME, which joins no channel net.
    """
    records = _record_index(compiled, sources, inventory.keys)
    physical_logical = {
        row.id: row.logical_document_id for row in compiled.physical_documents
    }
    for net in compiled.nets:
        if net.scope != "physical_local" or len(net.physical_document_ids) != 1:
            continue
        physical = net.physical_document_ids[0]
        logical = physical_logical.get(physical, "")
        for item in net.items:
            if not _is_unnetted_entry_kind(item):
                continue
            candidates = records.get((logical, item.kind, item.object_id), ())
            if len(candidates) != 1:
                continue
            key = inventory.keys.get((logical, id(candidates[0])))
            if key is None or msgspec.json.encode(key) in field_keys:
                continue
            encoded = msgspec.json.encode(key).decode("utf-8")
            inventory.rows.setdefault((physical, encoded), (key, []))


def _binding_inventory(
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
    sources: Sequence[_CompilerDocumentSource],
    keys: Mapping[tuple[str, int], dto.SchematicSourceKey],
    fields: Sequence[dto.AuthoredField],
) -> tuple[list[dto.SourceBinding], list[dto.LocalIssue]]:
    inventory = _BindingInventory(keys, _owner_keys(compiled, sources, keys))
    _body_bindings(view, inventory)
    _pin_bindings(view, inventory)
    _merged_pin_bindings(view, inventory)
    _line_bindings(compiled, view, sources, inventory)
    _graphical_part_bindings(compiled, sources, inventory)
    _masked_pin_bindings(compiled, sources, inventory)
    field_keys = {msgspec.json.encode(field.source_key) for field in fields}
    _unnetted_harness_entry_bindings(compiled, sources, inventory, field_keys)
    _unnetted_line_bindings(compiled, sources, inventory)
    bindings = [
        dto.SourceBinding(
            source_key=key,
            page_ref=physical or None,
            physical_document_key=physical,
            targets=targets,
            issues=[],
        )
        for (physical, _), (key, targets) in inventory.rows.items()
        if msgspec.json.encode(key) not in field_keys
    ]
    return bindings, inventory.issues


def _schematic_graph(
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
    sources: Sequence[_CompilerDocumentSource],
    paths: Mapping[str, str],
) -> dto.CompiledSchematicGraphB0:
    keys = _source_keys(sources, paths, compiled)
    fields, gaps = _fields(view, keys)
    canonical = _canonical_targets(compiled, view)
    for gap in view.source_trace.gaps:
        targets = canonical.get(gap.compiled_net_key, set())
        gaps.extend(
            dto.NamingGap(net_ref=target, reason=gap.reason) for target in targets
        )
        if not targets:
            gaps.append(dto.NamingGap(net_ref=None, reason=gap.reason))
    bindings, issues = _binding_inventory(compiled, view, sources, keys, fields)
    issues.extend(dto.LocalIssue(reason=gap.reason) for gap in view.terminal_trace.gaps)
    issues.extend(
        dto.LocalIssue(reason=gap.reason) for gap in view.partition_proof.gaps
    )
    identity = view.identity_proof
    if identity is None:
        raise RuntimeError("canonical Design identity unavailable")
    issues.extend(dto.LocalIssue(reason=gap.reason) for gap in identity.gaps)
    return dto.CompiledSchematicGraphB0(
        schema="altium_monkey.compiled_schematic_graph.b0",
        pages=[
            dto.PageOccurrence(
                id=row.id,
                document_path=paths[row.logical_document_id],
                physical_document_key=row.id,
            )
            for row in compiled.physical_documents
        ],
        fields=fields,
        source_bindings=bindings,
        naming_gaps=gaps,
        issues=issues,
    )


def _net_naming(
    compiled: AltiumCompiledDesign, view: _PreparedDesignGraph
) -> list[dto.DesignNetNaming]:
    native_nets = {net.id: net for net in compiled.nets}
    return [
        dto.DesignNetNaming(
            net_ref=key,
            auto_named=native_nets[native].auto_named,
            aliases=list(native_nets[native].aliases),
            original_name=native_nets[native].original_name,
            override_name=native_nets[native].override_name,
            origin=dto.UnavailableNamingOrigin(
                reason="selected naming provider not retained"
            ),
        )
        for key, native in view.native_net_keys.items()
    ]


def _design_source(
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
    schematic: dto.CompiledSchematicGraphB0,
    project_path: str,
) -> dto.DesignSource:
    identity = view.identity_proof
    if identity is None:
        raise RuntimeError("canonical Design identity unavailable")
    components = {component.id: component for component in compiled.components}
    pin_names = {
        (row.component.compiled_component_key, row.hardware_designation): str(
            getattr(row.source_pin, "name", "") or ""
        )
        or None
        for row in view.terminal_trace.terminals
    }
    options = compiled.options.to_dict()
    options.pop("option_sources")
    options["status"] = "known"
    context = msgspec.convert(options, type=dto.KnownCompileContext)
    return dto.DesignSource(
        project_path=project_path,
        components=[
            dto.ComponentInfo(
                instance_ref=key, designator=components[native].physical_designator
            )
            for native, key in identity.component_ids.items()
        ],
        terminals=[
            dto.TerminalInfo(
                terminal_ref=key,
                hardware_designation=designation,
                pin_name=pin_names.get((component, designation)),
            )
            for (component, designation), key in identity.terminal_ids.items()
        ],
        compile_context=context,
        net_naming=_net_naming(compiled, view),
        schematic_graph=schematic,
    )


def _prepare_compiled_view(
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
    sources: Sequence[_CompilerDocumentSource],
    paths: Mapping[str, str],
    *,
    definition_id: str,
    project_path: str,
) -> dto.CompiledViewC0:
    source = _design_source(
        compiled, view, _schematic_graph(compiled, view, sources, paths), project_path
    )
    # The checked public structural exporter owns carrier conversion.
    from .altium_structural_graph import AltiumStructuralGraph

    structural = (
        AltiumStructuralGraph._from_definitions(
            definition_id, (replace(view.definition, id=definition_id),), ()
        )
        .to_dto()
        .definitions[0]
    )
    return dto.CompiledViewC0(
        schema="altium_monkey.compiled_view.c0",
        root_definition_ref=definition_id,
        definitions=[
            dto.CompiledDefinition(
                id=definition_id,
                instances=list(structural.instances),
                terminals=list(structural.terminals),
                nets=list(structural.nets),
                net_bridges=list(structural.net_bridges),
                bridged_groups=list(structural.bridged_groups),
                source=source,
            )
        ],
        issues=[],
    )
