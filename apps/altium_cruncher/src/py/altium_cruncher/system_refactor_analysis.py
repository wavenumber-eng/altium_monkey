"""Read-only System selection reports and project-scoped review templates."""

from __future__ import annotations

import csv
import os
from pathlib import Path
from collections.abc import Iterable, Mapping

from altium_monkey.altium_system import AltiumSystem, AltiumSystemSourceField
from altium_monkey.altium_prepared_design import AltiumDesignEndpoint
from altium_monkey.altium_multiboard import AltiumMultiboardProject
from altium_monkey.altium_mbsdoc import AltiumMbsDoc
from altium_monkey import AltiumDesign, AltiumProjectLoadMode
from altium_monkey.sch_compiled_design.generated.models import (
    ExactNet,
    NotApplicable,
    StructuralChildNetMember,
    SystemSource,
    SystemPin,
)

from .refactor_projects import _csv_project_path
from .schematic_refactor import _FIELD_COLUMNS, _project_files
from .system_net_matrix import write_system_net_matrix

_ENDPOINT_COLUMNS = (
    "terminal_source_key",
    "module_source_key",
    "instance_id",
    "definition_id",
    "project",
    "status",
    "reason",
    "document_uid",
    "component_uid",
    "pin_uid",
    "terminal_id",
    "net_id",
    "net_name",
    "system_net_id",
    "pin_number",
    "pin_name",
    "snapshot_name",
    "module_designator",
    "connector_designator",
    "connector_source_key",
    "port_designator",
)
_SOURCE_COLUMNS = (
    "project",
    "definition_id",
    "system_net_id",
    "instance_ids",
    "net_id",
    "resolved_name",
    "source_file",
    "object_kind",
    "object_uid",
    "owner_uid",
    "field",
    "old_value",
    "physical_document_key",
    "effective_value",
    "removed",
)
_IMPACT_COLUMNS = (
    "project",
    "source_file",
    "object_kind",
    "object_uid",
    "owner_uid",
    "field",
    "definition_id",
    "impact_project",
    "instance_id",
    "module_source_key",
    "net_id",
    "physical_document_key",
    "in_selected_system_net",
)
_NET_COLUMNS = (
    "system_net_id",
    "instance_id",
    "definition_id",
    "project",
    "net_id",
    "net_name",
    "terminal_count",
    "module_designator",
)


def _write_csv(
    path: Path, columns: tuple[str, ...], rows: Iterable[Mapping[str, str]]
) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _net_names(system: AltiumSystem) -> dict[tuple[str, str], str]:
    return {
        (definition.id, net.id): net.name if isinstance(net.name, str) else ""
        for definition in system.structural_graph.to_dto().definitions
        for net in definition.nets
    }


def _is_unbound_connection_endpoint(endpoint: object | None) -> bool:
    if endpoint is None:
        return False
    return all(
        getattr(endpoint, attr) is None
        for attr in ("endpoint", "instance_id", "definition_id", "project_path")
    )


def _matching_connection_count(
    root_source: SystemSource, document_path: Path, owner_path: tuple[int, ...]
) -> int:
    resolved_doc = document_path.resolve()
    return sum(
        row.source_key.object_kind == "connection"
        and Path(row.source_key.document_path).resolve() == resolved_doc
        and tuple(row.source_key.owner_path) == owner_path
        for row in root_source.connections
    )


def _admitted_connection_reason(
    system: AltiumSystem,
    document: AltiumMbsDoc,
    document_path: Path,
    root_source: SystemSource,
    sources: Mapping[tuple[int, ...], list[SystemPin]],
    endpoints: Mapping[str, object],
    pin: object,
) -> str | None:
    key = str(getattr(getattr(pin, "ref"), "full_id"))
    if document.connection(getattr(pin, "owner_ref")) is None or document.pin(getattr(pin, "ref")) is None:
        return None
    if not _is_unbound_connection_endpoint(endpoints.get(key)):
        return None
    matches = sources.get(getattr(getattr(pin, "ref"), "path"), [])
    if len(matches) != 1:
        return None
    if _matching_connection_count(root_source, document_path, getattr(getattr(pin, "owner_ref"), "path")) != 1:
        return None
    source = matches[0]
    if (
        isinstance(source.child_binding, NotApplicable)
        and isinstance(source.system_net_binding, ExactNet)
        and source.system_net_binding.net_ref == system.net_for_endpoint(key)
    ):
        return source.child_binding.reason
    return None


def _system_pin_sources(
    root_source: SystemSource, document_path: Path
) -> dict[tuple[int, ...], list[SystemPin]]:
    resolved_doc = document_path.resolve()
    sources: dict[tuple[int, ...], list[SystemPin]] = {}
    for row in root_source.pins:
        if (
            row.source_key.object_kind == "pin"
            and Path(row.source_key.document_path).resolve() == resolved_doc
        ):
            sources.setdefault(tuple(row.source_key.owner_path), []).append(row)
    return sources


def _connection_bindings(
    system: AltiumSystem, document: AltiumMbsDoc | None, document_path: Path | None
) -> dict[str, str]:
    """Admit native Connection pins without inventing a child-board identity."""
    if document is None or document_path is None:
        return {}
    candidates = [
        pin
        for pin in system.netlist.terminals
        if document.connection(pin.owner_ref) is not None
    ]
    if not candidates:
        return {}
    dto = system.compiled_view.to_dto()
    root = next(row for row in dto.definitions if row.id == dto.root_definition_ref)
    if not isinstance(root.source, SystemSource):
        return {}
    sources = _system_pin_sources(root.source, document_path)
    endpoints = {row.terminal_source_key: row for row in system.endpoints}
    admitted: dict[str, str] = {}
    for pin in candidates:
        reason = _admitted_connection_reason(
            system, document, document_path, root.source, sources, endpoints, pin
        )
        if reason is not None:
            admitted[pin.ref.full_id] = reason
    return admitted


def _endpoint_document_fields(
    document: AltiumMbsDoc | None,
    module_source_key: str,
    pin_ref: object,
) -> dict[str, str]:
    if document is None:
        return {}
    module = document.module(module_source_key)
    parent_ref = getattr(pin_ref, "parent", None)
    component = document.component(parent_ref) if parent_ref else None
    entry = document.entry_for_pin(pin_ref)  # type: ignore[arg-type]
    return {
        "module_designator": (module.designator or "") if module else "",
        "connector_designator": (component.designator or "") if component else "",
        "connector_source_key": component.ref.full_id if component else "",
        "port_designator": (entry.designator or "") if entry else "",
    }


def _endpoint_rows(
    system: AltiumSystem,
    folder: Path,
    document: AltiumMbsDoc | None,
    document_path: Path | None = None,
) -> Iterable[dict[str, str]]:
    names = _net_names(system)
    connections = _connection_bindings(system, document, document_path)
    native = {row.ref.full_id: row for row in system.netlist.terminals}
    for row in system.endpoints:
        pin = native[row.terminal_source_key]
        result: dict[str, str] = dict.fromkeys(_ENDPOINT_COLUMNS, "")
        result.update(
            {
                "terminal_source_key": row.terminal_source_key,
                "module_source_key": row.module_source_key,
                "instance_id": row.instance_id or "",
                "definition_id": row.definition_id or "",
                "project": _csv_project_path(row.project_path, folder)
                if row.project_path
                else "",
                "system_net_id": system.net_for_endpoint(row.terminal_source_key) or "",
                "pin_number": pin.pin_number or "",
                "pin_name": pin.pin_name or "",
                "snapshot_name": pin.snapshot_name or "",
            }
        )
        result.update(_endpoint_identity(row.endpoint))
        if row.terminal_source_key in connections:
            result.update(
                status="not_applicable", reason=connections[row.terminal_source_key]
            )
        result["net_name"] = names.get((result["definition_id"], result["net_id"]), "")
        result.update(_endpoint_document_fields(document, row.module_source_key, pin.ref))
        yield result


def _write_links(system: AltiumSystem, output: Path) -> None:
    _write_csv(
        output / "links.csv",
        (
            "link_source_key",
            "link_group_source_key",
            "first_terminal_source_key",
            "second_terminal_source_key",
            "name",
            "name_origin",
        ),
        (
            {
                "link_source_key": link.ref.full_id,
                "link_group_source_key": link.link_group_ref.full_id,
                "first_terminal_source_key": link.endpoints[0].full_id
                if link.endpoints
                else "",
                "second_terminal_source_key": link.endpoints[1].full_id
                if len(link.endpoints) > 1
                else "",
                "name": link.effective_name or "",
                "name_origin": link.name_origin.value,
            }
            for link in system.netlist.links
        ),
    )


def _endpoint_identity(endpoint: AltiumDesignEndpoint | None) -> dict[str, str]:
    if endpoint is None:
        return {"status": "unresolved", "reason": "child endpoint unavailable"}
    return {
        "status": endpoint.status,
        "reason": endpoint.reason or "",
        "document_uid": endpoint.selector.document_uid,
        "component_uid": endpoint.selector.component_uid,
        "pin_uid": endpoint.selector.pin_uid,
        "terminal_id": endpoint.terminal_id or "",
        "net_id": endpoint.net_id or "",
    }


def _source_key(row: AltiumSystemSourceField, folder: Path) -> dict[str, str]:
    source = row.source_field
    selector = source.selector
    return {
        "project": _csv_project_path(row.project_path, folder),
        "source_file": Path(
            os.path.relpath(source.document_path, row.project_path.parent)
        ).as_posix(),
        "object_kind": selector.object_kind,
        "object_uid": selector.object_uid,
        "owner_uid": selector.owner_uid,
        "field": selector.field,
    }


def _source_rows(
    system: AltiumSystem,
    net_id: str,
    fields: tuple[AltiumSystemSourceField, ...],
    folder: Path,
) -> Iterable[dict[str, str]]:
    names = _net_names(system)
    selected = _selected_members(system, net_id)
    for row in fields:
        for occurrence in row.source_field.occurrences:
            if not any(
                (instance, occurrence.net_id) in selected
                for instance in row.instance_ids
            ):
                continue
            yield {
                **_source_key(row, folder),
                "definition_id": row.definition_id,
                "system_net_id": net_id,
                "instance_ids": ";".join(
                    instance
                    for instance in row.instance_ids
                    if (instance, occurrence.net_id) in selected
                ),
                "net_id": occurrence.net_id,
                "resolved_name": names[(row.definition_id, occurrence.net_id)],
                "old_value": row.source_field.raw_value,
                "physical_document_key": occurrence.physical_document_key,
                "effective_value": occurrence.effective_value,
                "removed": str(occurrence.removed).lower(),
            }


def _selected_members(system: AltiumSystem, net_id: str) -> set[tuple[str, str]]:
    dto = system.structural_graph.to_dto()
    root = next(row for row in dto.definitions if row.id == dto.root_definition_ref)
    net = next((row for row in root.nets if row.id == net_id), None)
    if net is None:
        raise ValueError("Unknown System net ID")
    return {
        (row.instance_ref, row.net_ref)
        for row in net.members
        if isinstance(row, StructuralChildNetMember)
    }


def _impact_rows(
    system: AltiumSystem,
    net_id: str,
    fields: tuple[AltiumSystemSourceField, ...],
    folder: Path,
) -> Iterable[dict[str, str]]:
    selected = _selected_members(system, net_id)
    for row in fields:
        for impact in system.impacts_for_field(row.definition_id, row.source_field):
            yield {
                **_source_key(row, folder),
                "definition_id": impact.definition_id,
                "impact_project": _csv_project_path(
                    system.project_for_definition(impact.definition_id), folder
                ),
                "instance_id": impact.instance_id,
                "module_source_key": impact.module_source_key,
                "net_id": impact.net_id,
                "physical_document_key": impact.physical_document_key,
                "in_selected_system_net": str(
                    (impact.instance_id, impact.net_id) in selected
                ).lower(),
            }


def _templates(
    system: AltiumSystem,
    net_id: str,
    fields: tuple[AltiumSystemSourceField, ...],
    folder: Path,
) -> None:
    sources = tuple(_source_rows(system, net_id, fields, folder))
    renames = _rename_template_rows(system, net_id, folder)
    decisions: dict[tuple[str, ...], dict[str, str]] = {}
    for row in sources:
        decision = {column: row.get(column, "") for column in _FIELD_COLUMNS}
        decision["proposal"] = "keep"
        key = tuple(
            decision[column]
            for column in (
                "project",
                "net_id",
                "source_file",
                "object_kind",
                "object_uid",
                "owner_uid",
                "field",
            )
        )
        decisions[key] = decision
    _write_csv(
        folder / "rename-map.csv",
        ("project", "net_id", "old_netname", "new_netname"),
        renames.values(),
    )
    _write_csv(folder / "field-map.csv", _FIELD_COLUMNS, decisions.values())


def _rename_template_rows(
    system: AltiumSystem, net_id: str, folder: Path
) -> dict[tuple[str, str], dict[str, str]]:
    dto = system.structural_graph.to_dto()
    root = next(row for row in dto.definitions if row.id == dto.root_definition_ref)
    definitions = {row.id: row.definition_ref for row in root.instances}
    names = _net_names(system)
    rows: dict[tuple[str, str], dict[str, str]] = {}
    for instance, child_net in sorted(_selected_members(system, net_id)):
        definition = definitions[instance]
        if not isinstance(definition, str):
            raise RuntimeError("System child membership lacks prepared definition")
        project = _csv_project_path(system.project_for_definition(definition), folder)
        rows[(project, child_net)] = {
            "project": project,
            "net_id": child_net,
            "old_netname": names[(definition, child_net)],
            "new_netname": "",
        }
    return rows


def _module_designators_by_instance(
    system: AltiumSystem, document: AltiumMbsDoc | None
) -> dict[str, str]:
    module_names: dict[str, str] = {}
    if document is None:
        return module_names
    for endpoint in system.endpoints:
        module = document.module(endpoint.module_source_key)
        if module is not None and endpoint.instance_id is not None:
            module_names[endpoint.instance_id] = module.designator or ""
    return module_names


def _system_member_rows(
    system: AltiumSystem, output: Path, document: AltiumMbsDoc | None
) -> Iterable[dict[str, str]]:
    dto = system.structural_graph.to_dto()
    root = next(row for row in dto.definitions if row.id == dto.root_definition_ref)
    definitions = {row.id: row.definition_ref for row in root.instances}
    names = _net_names(system)
    module_names = _module_designators_by_instance(system, document)
    for net in root.nets:
        for member in net.members:
            if not isinstance(member, StructuralChildNetMember):
                raise RuntimeError(
                    "Altium System membership must bind a prepared child net"
                )
            definition = definitions[member.instance_ref]
            if not isinstance(definition, str):
                raise RuntimeError("System child membership lacks prepared definition")
            yield {
                "system_net_id": net.id,
                "instance_id": member.instance_ref,
                "definition_id": definition,
                "project": _csv_project_path(
                    system.project_for_definition(definition), output
                ),
                "net_id": member.net_ref,
                "net_name": names[(definition, member.net_ref)],
                "module_designator": module_names.get(member.instance_ref, ""),
                "terminal_count": str(
                    len(
                        system.structural_graph.terminals_for_net(
                            definition, member.net_ref
                        )
                    )
                ),
            }


def write_system_net_inventory(project: Path, output: Path) -> bool:
    """List every parent partition and repeated/internal Design-net membership."""
    if project.suffix.casefold() != ".prjmbd":
        raise ValueError("System analysis requires a PrjMbd")
    if output.exists():
        raise FileExistsError("System analysis output must be a fresh directory")
    loaded = AltiumMultiboardProject.from_file(project)
    system = AltiumSystem(loaded)
    eligibility = _system_project_issues(system)
    issues = (*system.structural_graph.gaps, *_project_issue_rows(eligibility, output))
    rows = tuple(_system_member_rows(system, output, loaded.system_document))
    output.mkdir(parents=True)
    _write_csv(output / "system-nets.csv", _NET_COLUMNS, rows)
    _write_csv(
        output / "endpoints.csv",
        _ENDPOINT_COLUMNS,
        _endpoint_rows(
            system,
            output,
            loaded.system_document,
            loaded.project.system_design_member.resolved_path
            if loaded.project.system_design_member
            else None,
        ),
    )
    _write_links(system, output)
    _write_csv(
        output / "aliases.csv",
        ("system_net_id", "name", "origin"),
        _alias_rows(system, dict.fromkeys(row["system_net_id"] for row in rows)),
    )
    _write_csv(
        output / "issues.csv",
        ("issue",),
        ({"issue": issue} for issue in issues),
    )
    write_system_net_matrix(output)
    return not issues


def _system_project_issues(system: AltiumSystem) -> dict[Path, str]:
    dto = system.structural_graph.to_dto()
    projects = {
        system.project_for_definition(row.id)
        for row in dto.definitions
        if row.id != dto.root_definition_ref
    }
    issues: dict[Path, str] = {}
    for project in sorted(projects):
        try:
            _metadata_project_files(project)
        except (ValueError, OSError) as error:
            issues[project] = str(error)
    return issues


def _metadata_project_files(project: Path) -> None:
    design = AltiumDesign.from_prjpcb(
        project, load_mode=AltiumProjectLoadMode.METADATA_ONLY
    )
    assert design.project is not None
    schematics = {
        *design.project.get_reachable_schdoc_paths(),
        *design.project.get_saved_structure_schdoc_paths(),
    }
    _project_files(project, design, schematic_paths=schematics)


def _project_issue_rows(issues: Mapping[Path, str], output: Path) -> Iterable[str]:
    return (
        f"{_csv_project_path(project, output)}: {issue}"
        for project, issue in issues.items()
    )


def _alias_rows(system: AltiumSystem, nets: Iterable[str]) -> Iterable[dict[str, str]]:
    for net in nets:
        for alias in system.aliases_for_net(net):
            yield {
                "system_net_id": net,
                "name": alias.name,
                "origin": alias.origin.value,
            }


def _system_design_document_path(loaded: AltiumMultiboardProject) -> Path | None:
    member = loaded.project.system_design_member
    return member.resolved_path if member is not None else None


def write_system_refactor_analysis(
    project: Path,
    output: Path,
    *,
    endpoint_key: str | None = None,
    system_net_id: str | None = None,
) -> bool:
    """Export one prepared System; return False when coverage requires review.

    Empty proposed values are deliberate review inputs. Filling a project-level
    template can affect every occurrence of that authored definition.
    """
    if project.suffix.casefold() != ".prjmbd":
        raise ValueError("System analysis requires a PrjMbd")
    if endpoint_key is not None and system_net_id is not None:
        raise ValueError("Select a System endpoint or net, not both")
    if output.exists():
        raise FileExistsError("System analysis output must be a fresh directory")
    loaded = AltiumMultiboardProject.from_file(project)
    system = AltiumSystem(loaded)
    eligibility = _system_project_issues(system)
    issues = [*system.structural_graph.gaps, *_project_issue_rows(eligibility, output)]
    selected, fields = _resolve_selection(system, endpoint_key, system_net_id, issues)
    doc_path = _system_design_document_path(loaded)
    templates_allowed = all(row.project_path not in eligibility for row in fields)
    if not templates_allowed:
        issues.append(
            "Selected child project is outside qualified refactor eligibility; templates omitted"
        )
    if endpoint_key is not None and not _selected_endpoint_has_child_binding(
        system, endpoint_key, loaded.system_document, doc_path
    ):
        templates_allowed = False
        issues.append(
            "Selected endpoint has no admitted board or system connection binding; templates omitted"
        )
    output.mkdir(parents=True)
    _write_csv(
        output / "endpoints.csv",
        _ENDPOINT_COLUMNS,
        _endpoint_rows(system, output, loaded.system_document, doc_path),
    )
    _write_links(system, output)
    _write_csv(
        output / "issues.csv", ("issue",), ({"issue": issue} for issue in issues)
    )
    if selected is not None:
        _write_selection(
            system, selected, fields, output, templates_allowed=templates_allowed
        )
    return not issues


def _selected_endpoint_has_child_binding(
    system: AltiumSystem,
    key: str,
    document: AltiumMbsDoc | None = None,
    document_path: Path | None = None,
) -> bool:
    row = next(
        (row for row in system.endpoints if row.terminal_source_key == key), None
    )
    return key in _connection_bindings(system, document, document_path) or (
        row is not None
        and row.endpoint is not None
        and row.endpoint.status == "exact"
        and row.endpoint.net_id is not None
    )


def _resolve_selection(
    system: AltiumSystem,
    endpoint_key: str | None,
    selected: str | None,
    issues: list[str],
) -> tuple[str | None, tuple[AltiumSystemSourceField, ...]]:
    if endpoint_key is not None:
        try:
            selected = system.net_for_endpoint(endpoint_key)
        except KeyError as error:
            raise ValueError("Unknown System endpoint source key") from error
        if selected is None:
            issues.append(
                "Selected endpoint has no admitted canonical System net; templates omitted"
            )
    try:
        fields = system.fields_for_net(selected) if selected is not None else ()
    except KeyError as error:
        raise ValueError("Unknown System net ID") from error
    if selected is not None and not _has_naming_coverage(system, selected, fields):
        issues.append(
            "Selected net includes child membership without admitted authored naming fields; templates omitted"
        )
    return selected, fields


def _has_naming_coverage(
    system: AltiumSystem, selected: str, fields: tuple[AltiumSystemSourceField, ...]
) -> bool:
    covered = {
        (instance, occurrence.net_id)
        for row in fields
        for instance in row.instance_ids
        for occurrence in row.source_field.occurrences
    }
    return _selected_members(system, selected).issubset(covered) and bool(fields)


def _write_selection(
    system: AltiumSystem,
    selected: str,
    fields: tuple[AltiumSystemSourceField, ...],
    output: Path,
    *,
    templates_allowed: bool,
) -> None:
    _write_csv(
        output / "contributors.csv",
        _SOURCE_COLUMNS,
        _source_rows(system, selected, fields, output),
    )
    _write_csv(
        output / "impacts.csv",
        _IMPACT_COLUMNS,
        _impact_rows(system, selected, fields, output),
    )
    _write_csv(
        output / "aliases.csv",
        ("system_net_id", "name", "origin"),
        _alias_rows(system, (selected,)),
    )
    if templates_allowed and _has_naming_coverage(system, selected, fields):
        _templates(system, selected, fields, output)
