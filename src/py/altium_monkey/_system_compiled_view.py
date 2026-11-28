"""Project retained native System evidence into the compiled relationship DTO."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from ._altium_mbsdoc_graph import MbsObjectRef, MbsPinPair
from ._altium_multiboard_resolution import MbsModuleResolution
from ._altium_multiboard_netlist_types import MbsLink
from ._structural_graph import _Instance
from .altium_mbsdoc import AltiumMbsDoc
from .altium_multiboard_netlist import MbsSystemNetlist
from ._system_source_admission import SourceAddress, admit_system_source, source_address
from .sch_compiled_design.generated import (
    Ambiguous,
    ChildBinding,
    ChildTerminalTarget,
    ExactChildTerminal,
    ExactInstance,
    ExactNet,
    InstanceBinding,
    LinkEndpoint,
    LocalIssue,
    NetBinding,
    NoPinEndpoint,
    NotApplicable,
    PhysicalConnection,
    PresentEndpoint,
    SystemConnection,
    SystemEntry,
    SystemLink,
    SystemModule,
    SystemObjectKind,
    SystemPin,
    SystemSource,
    SystemSourceKey,
    Unresolved,
    UnresolvedEndpoint,
)

if TYPE_CHECKING:
    from .altium_system import AltiumSystemEndpoint


def project_system_source(
    project_path: Path,
    document_path: Path | None,
    document: AltiumMbsDoc | None,
    resolutions: tuple[MbsModuleResolution, ...],
    netlist: MbsSystemNetlist,
    endpoints: tuple[AltiumSystemEndpoint, ...],
    instances: Mapping[str, _Instance],
    native_net_ids: Mapping[str, str],
) -> SystemSource:
    """Consume only the admitted preparation; no files or children are reopened."""
    if document is None or document_path is None:
        return SystemSource(
            project_path=str(project_path),
            modules=[],
            entries=[],
            pins=[],
            connections=[],
            physical_connections=[],
            links=[],
            issues=[LocalIssue(reason="System document source unavailable")],
        )
    path = str(document_path)
    owner_kinds = _owner_kinds(document)
    pins = _pin_inventory(
        path, document, netlist, endpoints, owner_kinds, native_net_ids
    )
    admitted_pins = _source_pin_refs(netlist, owner_kinds)
    physical_connections, links = _link_inventory(
        path, document, netlist, native_net_ids, admitted_pins
    )
    source = SystemSource(
        project_path=str(project_path),
        modules=_module_inventory(path, document, resolutions, instances),
        entries=_entry_inventory(path, document, owner_kinds),
        pins=pins,
        connections=_connection_inventory(path, document),
        physical_connections=physical_connections,
        links=links,
        issues=_source_issues(document, netlist),
    )
    return admit_system_source(source, _pin_owner_addresses(path, netlist, owner_kinds))


def _module_inventory(
    path: str,
    document: AltiumMbsDoc,
    resolutions: tuple[MbsModuleResolution, ...],
    instances: Mapping[str, _Instance],
) -> list[SystemModule]:
    resolved = {row.module_ref: row for row in resolutions}
    return [
        SystemModule(
            source_key=_source(path, "module", module.ref),
            designator=module.designator,
            instance_binding=_instance_binding(module.ref, instances, resolved),
        )
        for module in document.modules
    ]


def _owner_kinds(document: AltiumMbsDoc) -> dict[MbsObjectRef, SystemObjectKind]:
    owners = [*document.modules, *document.connections]
    return {
        owner.ref: "module" if owner in document.modules else "connection"
        for owner in owners
    }


def _entry_inventory(
    path: str,
    document: AltiumMbsDoc,
    owner_kinds: Mapping[MbsObjectRef, SystemObjectKind],
) -> list[SystemEntry]:
    return [
        SystemEntry(
            source_key=_source(path, "entry", entry.ref),
            owner_source_key=_source(path, owner_kinds[owner.ref], owner.ref),
            designator=entry.designator,
        )
        for owner in [*document.modules, *document.connections]
        for entry in owner.entries
    ]


def _pin_inventory(
    path: str,
    document: AltiumMbsDoc,
    netlist: MbsSystemNetlist,
    endpoints: tuple[AltiumSystemEndpoint, ...],
    owner_kinds: Mapping[MbsObjectRef, SystemObjectKind],
    native_net_ids: Mapping[str, str],
) -> list[SystemPin]:
    endpoint_rows = {row.terminal_source_key: row for row in endpoints}
    supported_entries = {
        entry.ref
        for owner in [*document.modules, *document.connections]
        for entry in owner.entries
    }
    return [
        SystemPin(
            source_key=_source(path, "pin", terminal.ref),
            entry_source_key=_effective_entry_source(
                path, terminal.entry_ref, supported_entries
            ),
            pin_number=terminal.pin_number,
            pin_name=terminal.pin_name,
            snapshot_name=terminal.snapshot_name,
            resolved_snapshot_name=terminal.resolved_snapshot_name,
            child_binding=_child_binding(
                endpoint_rows.get(terminal.ref.full_id), owner_kinds[terminal.owner_ref]
            ),
            system_net_binding=_net_binding(terminal.ref.full_id, native_net_ids),
        )
        for terminal in netlist.terminals
        if terminal.owner_ref in owner_kinds
    ]


def _connection_inventory(path: str, document: AltiumMbsDoc) -> list[SystemConnection]:
    return [
        SystemConnection(
            source_key=_source(path, "connection", connection.ref),
            designator=connection.designator,
        )
        for connection in document.connections
    ]


def _effective_entry_source(
    path: str,
    entry: MbsObjectRef | None,
    supported_entries: set[MbsObjectRef],
) -> SystemSourceKey | None:
    if entry is None or entry not in supported_entries:
        return None
    return _source(path, "entry", entry)


def _source_pin_refs(
    netlist: MbsSystemNetlist,
    owner_kinds: Mapping[MbsObjectRef, SystemObjectKind],
) -> set[MbsObjectRef]:
    return {
        terminal.ref
        for terminal in netlist.terminals
        if terminal.owner_ref in owner_kinds
    }


def _link_inventory(
    path: str,
    document: AltiumMbsDoc,
    netlist: MbsSystemNetlist,
    native_net_ids: Mapping[str, str],
    admitted_pins: set[MbsObjectRef],
) -> tuple[list[PhysicalConnection], list[SystemLink]]:
    native_links = {link.ref: link for link in netlist.links}
    physical_connections: list[PhysicalConnection] = []
    links: list[SystemLink] = []
    for connection in document.connections:
        for physical in connection.physical_connections:
            physical_key = _source(path, "physical_connection", physical.ref)
            physical_connections.append(
                PhysicalConnection(
                    source_key=physical_key,
                    connection_source_key=_source(path, "connection", connection.ref),
                )
            )
            pair = physical.pin_pair
            if pair is None:
                continue
            native = native_links.get(pair.ref)
            if native is None:
                # Persisted unsupported links remain gaps rather than invented nets.
                continue
            links.append(
                SystemLink(
                    source_key=_source(path, "pin_pair", pair.ref),
                    physical_connection_source_key=physical_key,
                    endpoints=[
                        _side(path, pair, admitted_pins, first=True),
                        _side(path, pair, admitted_pins, first=False),
                    ],
                    defined_name=native.defined_name,
                    derived_name=native.derived_name,
                    system_net_binding=_link_binding(native, native_net_ids),
                )
            )
    return physical_connections, links


def _link_binding(native: MbsLink, native_net_ids: Mapping[str, str]) -> NetBinding:
    targets = {
        native_net_ids[ref.full_id]
        for ref in native.endpoints
        if ref.full_id in native_net_ids
    }
    if len(targets) == 1:
        return ExactNet(net_ref=next(iter(targets)))
    return Unresolved(reason="Native link has no admitted canonical System membership")


def _source_issues(
    document: AltiumMbsDoc, netlist: MbsSystemNetlist
) -> list[LocalIssue]:
    issues = [
        LocalIssue(reason=f"{row.code_text}: {row.message}")
        for row in netlist.diagnostics
    ]
    if document.virtual_modules or document.placeable_components:
        issues.append(
            LocalIssue(reason="Virtual/placeable source projection is unavailable")
        )
    return issues


def _pin_owner_addresses(
    path: str,
    netlist: MbsSystemNetlist,
    owner_kinds: Mapping[MbsObjectRef, SystemObjectKind],
) -> dict[SourceAddress, SourceAddress]:
    return {
        source_address(_source(path, "pin", terminal.ref)): source_address(
            _source(path, owner_kinds[terminal.owner_ref], terminal.owner_ref)
        )
        for terminal in netlist.terminals
        if terminal.owner_ref in owner_kinds
    }


def _source(path: str, kind: SystemObjectKind, ref: MbsObjectRef) -> SystemSourceKey:
    return SystemSourceKey(
        document_path=path, object_kind=kind, owner_path=list(ref.path)
    )


def _instance_binding(
    ref: MbsObjectRef,
    instances: Mapping[str, _Instance],
    resolutions: Mapping[MbsObjectRef, MbsModuleResolution],
) -> InstanceBinding:
    instance = instances.get(ref.full_id)
    if instance is not None:
        return ExactInstance(instance_ref=instance.id)
    resolution = resolutions.get(ref)
    if resolution is not None and resolution.status.value == "ambiguous":
        return Ambiguous(reason="Native module project resolution is ambiguous")
    if resolution is not None and resolution.status.value == "not_applicable":
        return NotApplicable(reason="Native module has no child project")
    return Unresolved(reason="Native module has no prepared child project")


def _child_binding(row: AltiumSystemEndpoint | None, owner_kind: str) -> ChildBinding:
    if owner_kind == "connection":
        return NotApplicable(
            reason="Connection-owned pin has no physical child terminal"
        )
    if row is None or row.endpoint is None or row.instance_id is None:
        return Unresolved(reason="Native module pin has no prepared child endpoint")
    endpoint = row.endpoint
    if endpoint.status == "ambiguous":
        return Ambiguous(
            reason=endpoint.reason or "Child terminal association is ambiguous"
        )
    if endpoint.status == "exact" and endpoint.terminal_id is not None:
        return ExactChildTerminal(
            target=ChildTerminalTarget(
                instance_path=[row.instance_id],
                terminal_ref=endpoint.terminal_id,
            )
        )
    return Unresolved(
        reason=endpoint.reason or "Child terminal association is unavailable"
    )


def _net_binding(source: str, native_net_ids: Mapping[str, str]) -> NetBinding:
    target = native_net_ids.get(source)
    if target is not None:
        return ExactNet(net_ref=target)
    return Unresolved(reason="Native pin has no admitted canonical System membership")


def _side(
    path: str, pair: MbsPinPair, admitted_pins: set[MbsObjectRef], *, first: bool
) -> LinkEndpoint:
    ref = pair.pin1 if first else pair.pin2
    sentinel = pair.pin1_is_no_pin if first else pair.pin2_is_no_pin
    source_id = pair.pin1_source_id if first else pair.pin2_source_id
    if sentinel:
        return NoPinEndpoint()
    if ref in admitted_pins:
        assert ref is not None
        return PresentEndpoint(source_key=_source(path, "pin", ref))
    return UnresolvedEndpoint(
        source_pin_id=source_id,
        reason=(
            "Native pin source projection is unavailable"
            if ref is not None
            else "Native pin-pair side is absent/null"
            if source_id is None
            else "Native pin-pair side did not resolve in its entries scope"
        ),
    )
