"""Prepared multiboard composition over the same Design connectivity and tracing."""

from __future__ import annotations

import os
import logging
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from collections.abc import Mapping, Callable, Sequence
from uuid import NAMESPACE_URL, uuid5
from time import perf_counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .altium_compilation import AltiumCompilation
    from .altium_schematic_contract import SchematicContractLimits
    from .altium_schematic_graphics import PreparedSchematicGraphics

from ._altium_multiboard_child_join import (
    CompiledChild,
    _comparator_parameter,
    _pair_components,
)
from ._altium_multiboard_closure import _Components
from ._altium_multiboard_netlist_types import (
    MbsNetAlias,
    MbsChildJoinStatus,
    MbsTerminal,
)
from ._altium_multiboard_resolution import MbsModuleResolution
from .altium_mbsdoc import AltiumMbsDoc
from ._altium_mbsdoc_graph import MbsObjectRef
from ._structural_graph import _Definition, _Instance, _Member, _Net
from .altium_multiboard import AltiumMultiboardProject
from .altium_prjmbd import PrjMbdMember, PrjMbdMemberKind
from .altium_multiboard_netlist import MbsSystemNetlist, _build_system_netlist
from .altium_prepared_design import (
    AltiumDesignEndpoint,
    AltiumDesignEndpointSelector,
    AltiumPreparedDesign,
)
from .altium_schematic_refactor import AltiumSchematicSourceField
from .altium_structural_graph import AltiumStructuralGraph
from .altium_compiled_view import AltiumCompiledView
from ._system_compiled_view import project_system_source
from .sch_compiled_design.generated import (
    CompilationProject,
    CompiledDefinition,
    CompiledViewC0,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AltiumSystemEndpoint:
    """Source MBS pin and its exact prepared child occurrence, when admitted."""

    terminal_source_key: str
    module_source_key: str
    instance_id: str | None
    definition_id: str | None
    project_path: Path | None
    endpoint: AltiumDesignEndpoint | None


@dataclass(frozen=True, slots=True)
class AltiumSystemFieldImpact:
    """One source-field impact within one module occurrence and Design net."""

    instance_id: str
    module_source_key: str
    definition_id: str
    net_id: str
    physical_document_key: str


@dataclass(frozen=True, slots=True)
class AltiumSystemSourceField:
    """One authored field qualified by project, with selected module occurrences."""

    definition_id: str
    project_path: Path
    instance_ids: tuple[str, ...]
    source_field: AltiumSchematicSourceField


def _local_id(kind: str, source_key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"altium.system.c0:{kind}:{source_key}"))


class AltiumSystem:
    """Read-only System facade; each child is prepared once in this generation.

    Native link/alias evidence remains available in netlist. The common C0 graph
    stores complete admitted child-net inventory, including internal nets that
    have no MBS endpoint. Unresolved endpoints do not acquire invented net IDs.
    """

    def __init__(self, project: AltiumMultiboardProject) -> None:
        self._project = project
        self._declared_system_documents = tuple(
            member
            for member in project.project.members
            if member.altium_visible
            and member.kind
            in {PrjMbdMemberKind.SYSTEM_DESIGN, PrjMbdMemberKind.ASSEMBLY}
        )
        prepared: dict[str, AltiumPreparedDesign] = {}
        by_path: dict[Path, AltiumPreparedDesign] = {}

        def compile_child(path: Path) -> CompiledChild:
            key = path.resolve()
            if key not in by_path:
                started = perf_counter()
                log.info("Compiling board: %s", key.name)
                view = AltiumPreparedDesign.from_file(
                    key,
                    definition_id=_local_id("definition", str(key).casefold()),
                )
                by_path[key] = view
                prepared[view._definition.id] = view
                log.info(
                    "Compiled board: %s (%.1fs)", key.name, perf_counter() - started
                )
            return by_path[key]._child

        resolutions = project.resolve_modules()
        preparation_gaps = _prepare_all(resolutions, compile_child)
        self._netlist = _build_system_netlist(
            project.system_document,
            resolutions,
            compile_child,
            missing=(*project.project.diagnostics, *project.diagnostics),
        )
        self._prepared: Mapping[str, AltiumPreparedDesign] = MappingProxyType(prepared)
        self._paths: Mapping[Path, AltiumPreparedDesign] = MappingProxyType(by_path)
        self._endpoints = _endpoints(project, resolutions, self._netlist, by_path)
        self._instances = _instances(resolutions, by_path)
        gaps = (
            *preparation_gaps,
            *_gaps(self._netlist, prepared, self._endpoints, project.system_document),
        )
        root, self._aliases, self._native_net_ids = _compose(
            self._netlist, self._endpoints, prepared, self._instances
        )
        self._root = root
        self._graph = AltiumStructuralGraph._from_definitions(
            root.id,
            (root, *(view._definition for view in prepared.values())),
            gaps,
        )
        project_path = project.source_path
        member = project.project.system_design_member
        document_path = member.resolved_path if member is not None else None
        self._system_source = (
            None
            if project_path is None
            else project_system_source(
                project_path,
                document_path,
                project.system_document,
                resolutions,
                self._netlist,
                self._endpoints,
                self._instances,
                self._native_net_ids,
            )
        )
        self._compiled_view: AltiumCompiledView | None = None
        self._compilation: AltiumCompilation | None = None
        self._compilation_project = CompilationProject(
            name=None if project_path is None else project_path.stem,
            entry_path=None if project_path is None else str(project_path),
            parameters={},
        )

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> AltiumSystem:
        return cls(AltiumMultiboardProject.from_file(path))

    def declared_system_documents(self) -> tuple[PrjMbdMember, ...]:
        """Return captured visible drawing declarations, including duplicates/missing.

        Existing path/existence evidence belongs to the original project read;
        this inventory does not perform current filesystem checks or claim parsing.
        """
        return self._declared_system_documents

    def schematic_graphics(
        self,
        realized_page_ref: str,
        *,
        instance_path: Sequence[str],
        limits: SchematicContractLimits | None = None,
    ) -> PreparedSchematicGraphics:
        """Render a retained child page with electrical queries scoped to this System.

        Live source association does not certify System wiring or current freshness.
        No CAD source is reopened or recompiled for this operation.
        """
        from .altium_schematic_graphics import prepare_system_schematic_graphics

        return prepare_system_schematic_graphics(
            self, realized_page_ref, instance_path=instance_path, limits=limits
        )

    @property
    def structural_graph(self) -> AltiumStructuralGraph:
        return self._graph

    @property
    def netlist(self) -> MbsSystemNetlist:
        """Existing V1 native links/aliases; child_net_ref retains its V1 meaning."""
        return self._netlist

    @property
    def compiled_view(self) -> AltiumCompiledView:
        """Relationships over this preparation, without rereads.

        Raises ValueError when a manually constructed project has no source
        PrjMbd path. File-loaded projects always retain their actual path.
        """
        if self._compiled_view is None:
            if self._system_source is None:
                raise ValueError("compiled System view requires the source PrjMbd path")
            root = self._graph.to_dto().definitions[0]
            definition = CompiledDefinition(
                id=root.id,
                instances=root.instances,
                terminals=root.terminals,
                nets=root.nets,
                net_bridges=root.net_bridges,
                bridged_groups=root.bridged_groups,
                source=self._system_source,
            )
            self._compiled_view = AltiumCompiledView(
                CompiledViewC0(
                    schema="altium_monkey.compiled_view.c0",
                    root_definition_ref=root.id,
                    definitions=[
                        definition,
                        *(
                            item
                            for child in self._prepared.values()
                            for item in child.compiled_view.to_dto().definitions
                        ),
                    ],
                    issues=[],
                )
            )
        return self._compiled_view

    @property
    def compilation(self) -> AltiumCompilation:
        """Lazily check complete data from the retained System and child generations.

        Rich child projection failures propagate here without changing the existing
        closure, endpoint preparation or compiled_view. Exported data is detached.
        """
        if self._compilation is None:
            if self._system_source is None:
                raise ValueError("complete System data requires the source PrjMbd path")
            from ._system_compilation import project_system_compilation
            from .altium_compilation import AltiumCompilation

            value = project_system_compilation(
                self._graph,
                self._system_source,
                self._compilation_project,
                tuple(self._prepared.values()),
            )
            self._compilation = AltiumCompilation(value)
        return self._compilation

    @property
    def endpoints(self) -> tuple[AltiumSystemEndpoint, ...]:
        return self._endpoints

    def project_for_definition(self, definition_id: str) -> Path:
        """Return prepared child source context, including children without pins.

        Definition IDs are registry addresses, not paths or universal project
        identities. The System root and unavailable IDs have no child project.
        """
        for path, view in self._paths.items():
            if view.structural_graph.root_definition_ref == definition_id:
                return path
        raise KeyError(definition_id)

    def prepared_design_for_definition(
        self, definition_id: str
    ) -> AltiumPreparedDesign:
        """Read the owning child snapshot, including exact source-pin queries.

        No query recompiles a child. Root and unavailable definitions raise
        KeyError; the returned view is the generation used for System closure.
        """
        return self._prepared[definition_id]

    def fields_for_endpoint(
        self, terminal_source_key: str
    ) -> tuple[AltiumSchematicSourceField, ...]:
        """Trace an MBS source pin through the exact prepared child net."""
        row = next(
            (
                row
                for row in self._endpoints
                if row.terminal_source_key == terminal_source_key
            ),
            None,
        )
        if row is None:
            raise KeyError(terminal_source_key)
        if (
            row.definition_id is None
            or row.endpoint is None
            or row.endpoint.net_id is None
        ):
            return ()
        return self._prepared[row.definition_id].fields_for_net(row.endpoint.net_id)

    def impacts_for_field(
        self, definition_id: str, source_field: AltiumSchematicSourceField
    ) -> tuple[AltiumSystemFieldImpact, ...]:
        """Every module occurrence, including ones absent from the selected link.

        Document path is part of the source key; equal object UIDs on distinct
        SchDocs never collapse. A field must match the prepared descriptor.
        """
        view = self._prepared[definition_id]
        if source_field not in view.source_trace.fields:
            raise ValueError("source field does not belong to this prepared definition")
        matching = _matching_source_fields(self._prepared, source_field)
        return tuple(
            AltiumSystemFieldImpact(
                instance.id,
                source,
                instance.definition_ref,
                row.net_id,
                row.physical_document_key,
            )
            for source, instance in self._instances.items()
            if instance.definition_ref is not None
            for field in matching.get(instance.definition_ref, ())
            for row in field.occurrences
        )

    def aliases_for_net(self, net_id: str) -> tuple[MbsNetAlias, ...]:
        return self._aliases[net_id]

    def net_for_endpoint(self, terminal_source_key: str) -> str | None:
        """Parent net from native closure, independently of this pin's child join."""
        row = next(
            (
                row
                for row in self._endpoints
                if row.terminal_source_key == terminal_source_key
            ),
            None,
        )
        if row is None:
            raise KeyError(terminal_source_key)
        return self._native_net_ids.get(row.terminal_source_key)

    def fields_for_net(self, net_id: str) -> tuple[AltiumSystemSourceField, ...]:
        """Trace one System net to exact source fields across all member boards."""
        net = next((net for net in self._root.nets if net.id == net_id), None)
        if net is None:
            raise KeyError(net_id)
        instances = {instance.id: instance for instance in self._instances.values()}
        grouped = _selected_fields(net, instances, self._prepared)
        paths = {view._definition.id: path for path, view in self._paths.items()}
        return tuple(
            AltiumSystemSourceField(
                definition, paths[definition], tuple(sorted(selected)), field
            )
            for (definition, field), selected in grouped.items()
        )


def _endpoints(
    project: AltiumMultiboardProject,
    resolutions: tuple[MbsModuleResolution, ...],
    netlist: MbsSystemNetlist,
    by_path: Mapping[Path, AltiumPreparedDesign],
) -> tuple[AltiumSystemEndpoint, ...]:
    doc = project.system_document
    if doc is None:
        return ()
    paths = _resolved_paths(resolutions)
    by_module: dict[MbsObjectRef, dict[MbsObjectRef, int]] = {}
    result: list[AltiumSystemEndpoint] = []
    for terminal in netlist.terminals:
        path = paths.get(terminal.owner_ref)
        view = by_path.get(path) if path is not None else None
        if terminal.owner_ref not in by_module:
            by_module[terminal.owner_ref] = _paired_components(
                doc, terminal.owner_ref, view
            )
        pairs = by_module[terminal.owner_ref]
        endpoint = _endpoint(
            doc,
            terminal,
            view,
            pairs.get(terminal.ref.parent) if terminal.ref.parent else None,
        )
        result.append(
            AltiumSystemEndpoint(
                terminal.ref.full_id,
                terminal.owner_ref.full_id,
                _local_id("instance", terminal.owner_ref.full_id) if view else None,
                view._definition.id if view else None,
                path,
                endpoint,
            )
        )
    return tuple(result)


def _endpoint(
    doc: AltiumMbsDoc,
    terminal: MbsTerminal,
    view: AltiumPreparedDesign | None,
    paired_owner: int | None,
) -> AltiumDesignEndpoint | None:
    selector = _endpoint_selector(doc, terminal)
    if view is None or selector is None:
        return None
    join = terminal.child_join
    if join is None or join.status is not MbsChildJoinStatus.EXACT:
        return AltiumDesignEndpoint(
            selector,
            "unresolved",
            reason=join.reason.value
            if join and join.reason
            else "child join unavailable",
        )
    return view._resolve_connector_pin(selector, paired_owner=paired_owner)


def _endpoint_selector(
    doc: AltiumMbsDoc, terminal: MbsTerminal
) -> AltiumDesignEndpointSelector | None:
    component = doc.component(terminal.ref.parent) if terminal.ref.parent else None
    pin = doc.pin(terminal.ref)
    if component is None or pin is None:
        return None
    return AltiumDesignEndpointSelector(
        _comparator_parameter(component, "ParentSourceId") or "",
        _comparator_parameter(component, "SourceId") or "",
        _comparator_parameter(pin, "SourceId") or "",
    )


def _resolved_paths(
    resolutions: tuple[MbsModuleResolution, ...],
) -> dict[MbsObjectRef, Path]:
    return {
        row.module_ref: row.member.resolved_path.resolve()
        for row in resolutions
        if row.member is not None and row.member.resolved_path is not None
    }


def _paired_components(
    doc: AltiumMbsDoc, owner: MbsObjectRef, view: AltiumPreparedDesign | None
) -> dict[MbsObjectRef, int]:
    module = doc.module(owner)
    if module is None or view is None:
        return {}
    return _pair_components(module.components, view._index)


def _selected_fields(
    net: _Net,
    instances: dict[str, _Instance],
    prepared: Mapping[str, AltiumPreparedDesign],
) -> dict[tuple[str, AltiumSchematicSourceField], set[str]]:
    grouped: dict[tuple[str, AltiumSchematicSourceField], set[str]] = {}
    for member in net.members:
        definition = instances[member.instance_refs[0]].definition_ref
        if definition is None or member.net_ref is None:
            raise RuntimeError("System child membership lost its definition or target")
        for field in prepared[definition].fields_for_net(member.net_ref):
            grouped.setdefault((definition, field), set()).add(member.instance_refs[0])
    return grouped


def _matching_source_fields(
    prepared: Mapping[str, AltiumPreparedDesign],
    source_field: AltiumSchematicSourceField,
) -> dict[str, tuple[AltiumSchematicSourceField, ...]]:
    return {
        key: tuple(
            field
            for field in view.source_trace.fields
            if field.document_path == source_field.document_path
            and field.selector == source_field.selector
        )
        for key, view in prepared.items()
    }


def _prepare_all(
    resolutions: tuple[MbsModuleResolution, ...],
    compiler: Callable[[Path], CompiledChild],
) -> tuple[str, ...]:
    gaps: list[str] = []
    for row in resolutions:
        if row.member is None or row.member.resolved_path is None:
            continue
        try:
            compiler(row.member.resolved_path)
        except (OSError, ValueError) as error:
            gaps.append(
                f"{row.module_ref.full_id}: child preparation failed ({type(error).__name__})"
            )
    return tuple(gaps)


def _instances(
    resolutions: tuple[MbsModuleResolution, ...],
    by_path: Mapping[Path, AltiumPreparedDesign],
) -> dict[str, _Instance]:
    return {
        row.module_ref.full_id: _Instance(
            _local_id("instance", row.module_ref.full_id),
            by_path[row.member.resolved_path.resolve()]._definition.id,
        )
        for row in resolutions
        if row.member is not None
        and row.member.resolved_path is not None
        and row.member.resolved_path.resolve() in by_path
    }


def _gaps(
    netlist: MbsSystemNetlist,
    prepared: Mapping[str, AltiumPreparedDesign],
    endpoints: tuple[AltiumSystemEndpoint, ...],
    document: AltiumMbsDoc | None,
) -> tuple[str, ...]:
    gaps = [f"{row.code_text}: {row.message}" for row in netlist.diagnostics]
    gaps.extend(
        f"{key}: {gap}"
        for key, view in prepared.items()
        for gap in view.source_trace.gaps
    )
    physical = {
        terminal.ref.full_id
        for terminal in netlist.terminals
        if document is not None
        and (owner := document.connection(terminal.owner_ref)) is not None
        and owner.ref == terminal.owner_ref
    }
    gaps.extend(
        f"{row.terminal_source_key}: {row.endpoint.reason if row.endpoint else 'child endpoint unavailable'}"
        for row in endpoints
        if row.terminal_source_key not in physical
        and (row.endpoint is None or row.endpoint.net_id is None)
    )
    return tuple(dict.fromkeys(gaps))


def _compose(
    netlist: MbsSystemNetlist,
    endpoints: tuple[AltiumSystemEndpoint, ...],
    prepared: Mapping[str, AltiumPreparedDesign],
    instances: Mapping[str, _Instance],
) -> tuple[_Definition, dict[str, tuple[MbsNetAlias, ...]], dict[str, str]]:
    closure, first = _link_closure(netlist, endpoints)
    native = {row.ref.full_id: row.ref for row in netlist.terminals}
    groups: dict[str, set[tuple[str, str]]] = {}
    for member, source in first.items():
        root = closure.find(native[source]).full_id
        groups.setdefault(root, set()).add(member)
    groups.update(_internal_groups(prepared, instances, set(first)))
    nets = tuple(
        _Net(
            _local_id("net", repr(sorted(members))),
            tuple(
                _Member((instance,), net_ref=net) for instance, net in sorted(members)
            ),
        )
        for members in groups.values()
    )
    aliases_by_root = _aliases_by_root(netlist, closure)
    aliases = {
        net.id: aliases_by_root.get(source, ())
        for source, net in zip(groups, nets, strict=True)
    }
    by_root = {source: net.id for source, net in zip(groups, nets, strict=True)}
    native_net_ids = {
        terminal.ref.full_id: net_id
        for terminal in netlist.terminals
        if (net_id := by_root.get(closure.find(terminal.ref).full_id)) is not None
    }
    return (
        _Definition("system", tuple(instances.values()), (), nets),
        aliases,
        native_net_ids,
    )


def _link_closure(
    netlist: MbsSystemNetlist, endpoints: tuple[AltiumSystemEndpoint, ...]
) -> tuple[_Components, dict[tuple[str, str], str]]:
    # Keep all native links, including intermediate harness pins.
    closure = _Components()
    for link in netlist.links:
        for right in link.endpoints[1:]:
            closure.union(link.endpoints[0], right)
    native = {row.ref.full_id: row.ref for row in netlist.terminals}
    first: dict[tuple[str, str], str] = {}
    for row in endpoints:
        if (
            row.instance_id is None
            or row.endpoint is None
            or row.endpoint.net_id is None
        ):
            continue
        key = (row.instance_id, row.endpoint.net_id)
        previous = first.setdefault(key, row.terminal_source_key)
        closure.union(native[previous], native[row.terminal_source_key])
    return closure, first


def _internal_groups(
    prepared: Mapping[str, AltiumPreparedDesign],
    instances: Mapping[str, _Instance],
    linked: set[tuple[str, str]],
) -> dict[str, set[tuple[str, str]]]:
    groups: dict[str, set[tuple[str, str]]] = {}
    for instance in instances.values():
        if instance.definition_ref is None:
            continue
        for net in prepared[instance.definition_ref]._definition.nets:
            member = (instance.id, net.id)
            if member not in linked:
                groups[f"internal:{instance.id}:{net.id}"] = {member}
    return groups


def _aliases_by_root(
    netlist: MbsSystemNetlist, closure: _Components
) -> dict[str, tuple[MbsNetAlias, ...]]:
    roots = {
        terminal.ref: closure.find(terminal.ref).full_id
        for terminal in netlist.terminals
    }
    aliases: dict[str, dict[MbsNetAlias, None]] = {}
    for net in netlist.nets:
        for root in dict.fromkeys(roots[ref] for ref in net.terminals if ref in roots):
            bucket = aliases.setdefault(root, {})
            for alias in net.aliases:
                bucket.setdefault(alias, None)
    return {root: tuple(rows) for root, rows in aliases.items()}
