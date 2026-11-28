"""Multi-board system review projections for ``acr dr`` bundles.

Projects ``CompilationC0`` system topology, connector pin-mating tables,
filtered inter-board nets, system issues, cross-board ERC hints, cross-board
power rails, harness project references, and instance-scaled rolled-up BOM CSV.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
import csv
from dataclasses import dataclass
import io
from pathlib import Path

from altium_monkey.altium_mbsdoc import AltiumMbsDoc
from altium_monkey.altium_multiboard import (
    MultiboardDiagnosticCode,
    MultiboardDiagnosticSeverity,
)
from altium_monkey.altium_prjmbd import AltiumPrjMbd, PrjMbdMemberKind
from altium_monkey.sch_compiled_design.generated import models as dto

from ._design_review_summary import is_ground_net_name, is_power_net_name
from .bom_pnp_model import designator_sort_key

type _SysKey = tuple[str, str, tuple[int, ...]]

SYSTEM_BOM_COLUMNS: tuple[str, ...] = (
    "Design",
    "Instances",
    "InstanceCount",
    "QtyPerBoard",
    "TotalQty",
    "Designators",
    "Value",
    "Footprint",
    "Manufacturer",
    "MPN",
    "Supplier",
    "SPN",
    "Description",
    "DNP",
)

_MAX_DETAILS_PER_CODE = 15
_DRIVER_ETYPES: frozenset[str] = frozenset(
    {
        "output",
        "i/o",
        "io",
        "power",
        "passive",
        "open collector",
        "open emitter",
        "unspecified",
    }
)


@dataclass(frozen=True, slots=True)
class _EndpointContext:
    inst_by_id: dict[str, dict[str, object]]
    mod_by_key: dict[_SysKey, dto.SystemModule]
    entry_by_key: dict[_SysKey, dto.SystemEntry]
    pin_by_key: dict[_SysKey, dto.SystemPin]
    conn_by_key: dict[_SysKey, dto.SystemConnection]
    phys_to_conn: dict[_SysKey, _SysKey]
    conn_kinds: dict[tuple[int, ...], str]
    child_net_by_def_term: dict[tuple[str, str], str]
    net_name_by_def: dict[str, dict[str, str]]


@dataclass(frozen=True, slots=True)
class _SystemReviewData:
    """All computed system-level summaries for a multi-board ``acr dr`` bundle."""

    instances: list[dict[str, object]]
    instances_by_design: dict[str, list[str]]
    connections: list[dict[str, object]]
    system_nets: list[dict[str, object]]
    local_net_count: int
    system_issues: dict[str, object]
    manifest_issues: list[str]
    is_partial: bool
    system_erc_hints: dict[str, object]
    system_power_rails: list[dict[str, object]]
    harness_projects: list[dict[str, object]]


def _sk(key: dto.SystemSourceKey) -> _SysKey:
    return (key.document_path, key.object_kind, tuple(key.owner_path))


def _pin_sort_key(label: str) -> tuple[object, ...]:
    parts = label.split(".")
    return tuple(designator_sort_key(part) for part in parts)


def _linked_system_net_ids(system_def: dto.CompilationDefinition) -> set[str]:
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return set()
    return {
        link.system_net_binding.net_ref
        for link in source.links
        if isinstance(link.system_net_binding, dto.ExactNet)
    }


def collect_mated_design_nets(
    system_def: dto.CompilationDefinition,
) -> dict[str, set[str]]:
    """Return {definition_id: {child_net_id, ...}} for child nets mated across boards."""
    def_by_inst = {
        inst.id: inst.definition_ref
        for inst in system_def.instances
        if isinstance(inst.definition_ref, str)
    }
    linked_nets = _linked_system_net_ids(system_def)
    mated: dict[str, set[str]] = defaultdict(set)
    for net in system_def.nets:
        child_members = [
            m for m in net.members if isinstance(m, dto.StructuralChildNetMember)
        ]
        if len({m.instance_ref for m in child_members}) < 2 and net.id not in linked_nets:
            continue
        for member in child_members:
            def_ref = def_by_inst.get(member.instance_ref)
            if def_ref is not None:
                mated[def_ref].add(member.net_ref)
    return dict(mated)


def _module_designators_by_instance(
    system_def: dto.CompilationDefinition,
) -> dict[str, str]:
    if not isinstance(system_def.source, dto.SystemSource):
        return {}
    return {
        mod.instance_binding.instance_ref: mod.designator
        for mod in system_def.source.modules
        if isinstance(mod.instance_binding, dto.ExactInstance) and mod.designator
    }


def _instance_label(
    inst: dto.CompilationInstance,
    slug: str | None,
    def_ref: str | None,
    def_counts: Counter[str],
    seen_per_def: Counter[str],
) -> str:
    if slug is not None and def_ref is not None:
        if def_counts[def_ref] > 1:
            seen_per_def[def_ref] += 1
            return f"{slug}#{seen_per_def[def_ref]}"
        return slug
    if isinstance(inst.component, dto.CompilationComponent) and inst.component.base.designator:
        return inst.component.base.designator
    return inst.id


def _build_instances(
    system_def: dto.CompilationDefinition,
    design_slug_by_id: Mapping[str, str],
) -> tuple[dict[str, dict[str, object]], dict[str, list[str]]]:
    mod_des_by_inst = _module_designators_by_instance(system_def)
    def_counts: Counter[str] = Counter(
        inst.definition_ref
        for inst in system_def.instances
        if isinstance(inst.definition_ref, str)
    )
    seen_per_def: Counter[str] = Counter()
    inst_by_id: dict[str, dict[str, object]] = {}
    instances_by_design: dict[str, list[str]] = defaultdict(list)

    for inst in system_def.instances:
        def_ref = inst.definition_ref if isinstance(inst.definition_ref, str) else None
        slug = design_slug_by_id.get(def_ref) if def_ref else None
        label = _instance_label(inst, slug, def_ref, def_counts, seen_per_def)
        if slug is not None:
            instances_by_design[slug].append(label)
        inst_by_id[inst.id] = {
            "id": inst.id,
            "name": label,
            "design": slug,
            "definition_ref": def_ref,
            "module_designator": mod_des_by_inst.get(inst.id),
            "prefix": f"designs/{slug}/" if slug is not None else "",
        }
    return inst_by_id, dict(instances_by_design)


def _child_terminal_net_index(
    definitions: Sequence[dto.CompilationDefinition],
) -> tuple[dict[tuple[str, str], str], dict[str, dict[str, str]]]:
    net_by_def_term: dict[tuple[str, str], str] = {}
    net_name_by_def: dict[str, dict[str, str]] = {}
    for defn in definitions:
        name_map: dict[str, str] = {}
        for net in defn.nets:
            name = net.name if isinstance(net.name, str) and net.name else net.id
            name_map[net.id] = name
            for member in net.members:
                if isinstance(member, dto.StructuralTerminalMember):
                    net_by_def_term[(defn.id, member.terminal_ref)] = name
        net_name_by_def[defn.id] = name_map
    return net_by_def_term, net_name_by_def


def _build_endpoint_context(
    system_def: dto.CompilationDefinition,
    definitions: Sequence[dto.CompilationDefinition],
    inst_by_id: dict[str, dict[str, object]],
    mbsdoc: AltiumMbsDoc | None,
) -> _EndpointContext:
    net_by_def_term, net_name_by_def = _child_terminal_net_index(definitions)
    conn_kinds: dict[tuple[int, ...], str] = {}
    if mbsdoc is not None:
        for conn in mbsdoc.connections:
            conn_kinds[conn.ref.path] = conn.kind.value
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return _EndpointContext(
            inst_by_id, {}, {}, {}, {}, {}, conn_kinds, net_by_def_term, net_name_by_def
        )
    return _EndpointContext(
        inst_by_id=inst_by_id,
        mod_by_key={_sk(m.source_key): m for m in source.modules},
        entry_by_key={_sk(e.source_key): e for e in source.entries},
        pin_by_key={_sk(p.source_key): p for p in source.pins},
        conn_by_key={_sk(c.source_key): c for c in source.connections},
        phys_to_conn={
            _sk(pc.source_key): _sk(pc.connection_source_key)
            for pc in source.physical_connections
        },
        conn_kinds=conn_kinds,
        child_net_by_def_term=net_by_def_term,
        net_name_by_def=net_name_by_def,
    )


def _entry_owner_label(entry: dto.SystemEntry, ctx: _EndpointContext) -> tuple[str, bool]:
    """Return (owner_label, is_module_owned) for a SystemEntry."""
    owner_key = _sk(entry.owner_source_key)
    if entry.owner_source_key.object_kind == "module":
        mod = ctx.mod_by_key.get(owner_key)
        if mod is not None and isinstance(mod.instance_binding, dto.ExactInstance):
            inst = ctx.inst_by_id.get(mod.instance_binding.instance_ref)
            if inst is not None:
                return str(inst["name"]), True
        fallback = (
            mod.designator
            if mod is not None and mod.designator
            else f"M{entry.owner_source_key.owner_path[-1]}"
        )
        return fallback, True
    conn = ctx.conn_by_key.get(owner_key)
    fallback = (
        conn.designator
        if conn is not None and conn.designator
        else f"C{entry.owner_source_key.owner_path[-1]}"
    )
    return fallback, False


def _format_pin_endpoint(
    pin: dto.SystemPin, ctx: _EndpointContext
) -> tuple[str, str | None, bool, bool]:
    """Return (pin_label, connector_label, is_module_owned, child_resolved)."""
    entry = (
        ctx.entry_by_key.get(_sk(pin.entry_source_key))
        if pin.entry_source_key is not None
        else None
    )
    pin_tok = (
        (pin.pin_number or "").strip()
        or (pin.pin_name or "").strip()
        or str(pin.source_key.owner_path[-1])
    )
    if entry is None:
        return pin_tok, None, False, isinstance(pin.child_binding, dto.ExactChildTerminal)
    owner_label, is_mod = _entry_owner_label(entry, ctx)
    entry_des = (entry.designator or "").strip() or f"E{entry.source_key.owner_path[-1]}"
    connector = f"{owner_label}.{entry_des}"
    child_ok = (not is_mod) or isinstance(pin.child_binding, dto.ExactChildTerminal)
    return f"{connector}.{pin_tok}", connector, is_mod, child_ok


def _pin_snapshot_name(pin: dto.SystemPin) -> str | None:
    if isinstance(pin.resolved_snapshot_name, str) and pin.resolved_snapshot_name.strip():
        return pin.resolved_snapshot_name.strip()
    if isinstance(pin.snapshot_name, str) and pin.snapshot_name.strip():
        return pin.snapshot_name.strip()
    return None


def _append_unique_name(bucket: list[str], raw: object) -> None:
    if isinstance(raw, str) and raw.strip():
        val = raw.strip()
        if val not in bucket:
            bucket.append(val)


def _collect_link_net_metadata(
    system_def: dto.CompilationDefinition,
    ctx: _EndpointContext,
) -> tuple[
    dict[str, list[str]],
    dict[str, list[str]],
    dict[str, set[str]],
    set[str],
]:
    """Collect defined_names, derived_names, connectors, and active net IDs from SystemSource."""
    defined_by_net: dict[str, list[str]] = defaultdict(list)
    derived_by_net: dict[str, list[str]] = defaultdict(list)
    connectors_by_net: dict[str, set[str]] = defaultdict(set)
    source_net_ids: set[str] = set()
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return defined_by_net, derived_by_net, connectors_by_net, source_net_ids

    for pin in source.pins:
        if isinstance(pin.system_net_binding, dto.ExactNet):
            net_id = pin.system_net_binding.net_ref
            source_net_ids.add(net_id)
            _, connector, is_mod, _ = _format_pin_endpoint(pin, ctx)
            if connector is not None and is_mod:
                connectors_by_net[net_id].add(connector)

    for link in source.links:
        if not isinstance(link.system_net_binding, dto.ExactNet):
            continue
        net_id = link.system_net_binding.net_ref
        source_net_ids.add(net_id)
        _append_unique_name(defined_by_net[net_id], link.defined_name)
        _append_unique_name(derived_by_net[net_id], link.derived_name)
    return defined_by_net, derived_by_net, connectors_by_net, source_net_ids


def _choose_system_net_name(
    net: dto.CompilationNet,
    defined_names: Sequence[str],
    derived_names: Sequence[str],
    child_net_names: Sequence[str],
) -> str:
    if defined_names:
        return defined_names[0]
    if isinstance(net.name, str) and net.name.strip():
        return net.name.strip()
    if derived_names:
        return derived_names[0]
    unique_child = list(dict.fromkeys(child_net_names))
    if len(unique_child) == 1:
        return unique_child[0]
    if unique_child:
        folded = {n.casefold(): n for n in unique_child}
        if len(folded) == 1:
            return next(iter(folded.values()))
        return "/".join(sorted(unique_child, key=str.casefold)[:3])
    return net.id


def _build_filtered_system_nets(
    system_def: dto.CompilationDefinition,
    ctx: _EndpointContext,
) -> tuple[list[dict[str, object]], int, dict[str, str], dict[str, list[tuple[str, str, str]]]]:
    """Filter system_def.nets to true inter-board / connector-boundary nets.

    Returns ``(system_nets, local_net_count, display_name_by_net_id, child_members_by_net_id)``.
    """
    defined_by_net, derived_by_net, connectors_by_net, source_net_ids = (
        _collect_link_net_metadata(system_def, ctx)
    )
    term_map = {term.id: term for term in system_def.terminals}
    system_nets: list[dict[str, object]] = []
    local_net_count = 0
    display_by_id: dict[str, str] = {}
    child_members_by_id: dict[str, list[tuple[str, str, str]]] = {}

    for net in system_def.nets:
        members, inst_names, child_names, child_tuples = _extract_net_members(
            net, ctx, term_map
        )
        child_members_by_id[net.id] = child_tuples
        is_inter_board = len(inst_names) > 1 or net.id in source_net_ids
        if not is_inter_board:
            local_net_count += 1
            continue
        def_names = defined_by_net.get(net.id, [])
        der_names = derived_by_net.get(net.id, [])
        display_name = _choose_system_net_name(net, def_names, der_names, child_names)
        display_by_id[net.id] = display_name
        row: dict[str, object] = {
            "id": net.id,
            "name": display_name,
            "members": sorted(members),
            "instances": sorted(inst_names),
            "connectors": sorted(connectors_by_net.get(net.id, set()), key=_pin_sort_key),
            "spans_multiple_instances": len(inst_names) > 1,
        }
        if def_names:
            row["defined_name"] = def_names[0] if len(def_names) == 1 else def_names
        if der_names:
            row["derived_name"] = der_names[0] if len(der_names) == 1 else der_names
        system_nets.append(row)

    system_nets.sort(
        key=lambda r: (
            not bool(r["spans_multiple_instances"]),
            str(r.get("name") or "").casefold(),
            str(r["id"]),
        )
    )
    return system_nets, local_net_count, display_by_id, child_members_by_id


def _child_net_member_entry(
    member: dto.StructuralChildNetMember, ctx: _EndpointContext
) -> tuple[str, str, str, tuple[str, str, str] | None]:
    inst_info = ctx.inst_by_id.get(member.instance_ref)
    inst_name = str(inst_info["name"]) if inst_info else member.instance_ref
    def_ref = inst_info.get("definition_ref") if inst_info else None
    if isinstance(def_ref, str):
        child_net = ctx.net_name_by_def.get(def_ref, {}).get(
            member.net_ref, member.net_ref
        )
        return f"{inst_name}.{child_net}", inst_name, child_net, (inst_name, def_ref, member.net_ref)
    return f"{inst_name}.{member.net_ref}", inst_name, member.net_ref, None


def _terminal_member_entry(
    member: dto.StructuralTerminalMember,
    ctx: _EndpointContext,
    term_map: Mapping[str, dto.CompilationTerminal],
) -> tuple[str, str] | None:
    term = term_map.get(member.terminal_ref)
    if term is None:
        return None
    inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
    inst_info = ctx.inst_by_id.get(inst_ref)
    inst_name = str(inst_info["name"]) if inst_info else (inst_ref or term.id)
    pin_obj = term.pin
    pin = (
        (pin_obj.pin_name or pin_obj.hardware_designation)
        if isinstance(pin_obj, dto.CompilationPin)
        else term.id
    )
    return f"{inst_name}.{pin}", inst_name


def _extract_net_members(
    net: dto.CompilationNet,
    ctx: _EndpointContext,
    term_map: Mapping[str, dto.CompilationTerminal],
) -> tuple[list[str], set[str], list[str], list[tuple[str, str, str]]]:
    members: list[str] = []
    inst_names: set[str] = set()
    child_names: list[str] = []
    child_tuples: list[tuple[str, str, str]] = []
    for member in net.members:
        if isinstance(member, dto.StructuralChildNetMember):
            label, inst_name, child_net, tup = _child_net_member_entry(member, ctx)
            members.append(label)
            inst_names.add(inst_name)
            child_names.append(child_net)
            if tup is not None:
                child_tuples.append(tup)
        elif isinstance(member, dto.StructuralTerminalMember):
            entry = _terminal_member_entry(member, ctx, term_map)
            if entry is not None:
                members.append(entry[0])
                inst_names.add(entry[1])
    return members, inst_names, child_names, child_tuples


def _inspect_link_endpoint(
    ep: dto.LinkEndpoint, ctx: _EndpointContext
) -> tuple[str | None, str | None, str | None, str]:
    """Return (label, connector, snapshot_name, ep_state) for one link endpoint."""
    if isinstance(ep, dto.NoPinEndpoint):
        return None, None, None, "no_pin"
    if isinstance(ep, (dto.UnresolvedEndpoint, dto.AmbiguousEndpoint)):
        return None, None, None, "unresolved"
    pin = ctx.pin_by_key.get(_sk(ep.source_key))
    if pin is None:
        return None, None, None, "unresolved"
    label, connector, is_mod, child_ok = _format_pin_endpoint(pin, ctx)
    snap = _pin_snapshot_name(pin)
    state = "ok" if child_ok else "child_unresolved"
    return label, (connector if is_mod else None), snap, state


def _link_status(
    state_a: str,
    state_b: str,
    binding: dto.NetBinding,
) -> str:
    if "no_pin" in {state_a, state_b}:
        return "no_pin"
    net_ok = isinstance(binding, dto.ExactNet)
    if state_a == "ok" and state_b == "ok" and net_ok:
        return "linked"
    if net_ok and ("ok" in {state_a, state_b}):
        return "partial"
    return "unresolved"


def _build_link_row(
    link: dto.SystemLink,
    ctx: _EndpointContext,
    display_by_net_id: Mapping[str, str],
) -> tuple[dict[str, object], list[str]]:
    lbl_a, conn_a, snap_a, state_a = _inspect_link_endpoint(link.endpoints[0], ctx)
    lbl_b, conn_b, snap_b, state_b = _inspect_link_endpoint(link.endpoints[1], ctx)
    status = _link_status(state_a, state_b, link.system_net_binding)
    sys_net = (
        display_by_net_id.get(
            link.system_net_binding.net_ref, link.system_net_binding.net_ref
        )
        if isinstance(link.system_net_binding, dto.ExactNet)
        else None
    )
    derived = link.derived_name
    if not derived:
        snaps = [s for s in (snap_a, snap_b) if s]
        if snaps:
            derived = "/".join(dict.fromkeys(snaps))
    row: dict[str, object] = {
        "from": lbl_a,
        "to": lbl_b,
        "defined_name": link.defined_name,
        "derived_name": derived,
        "system_net": sys_net,
        "status": status,
    }
    conns = [c for c in (conn_a, conn_b) if c is not None]
    return row, conns


def _build_one_connection(
    conn: dto.SystemConnection,
    links: Sequence[dto.SystemLink],
    ctx: _EndpointContext,
    display_by_net_id: Mapping[str, str],
) -> dict[str, object]:
    des = (conn.designator or "").strip() or f"C{conn.source_key.owner_path[-1]}"
    kind = ctx.conn_kinds.get(tuple(conn.source_key.owner_path), "unknown")
    endpoints: set[str] = set()
    pin_rows: list[dict[str, object]] = []
    for link in links:
        row, row_conns = _build_link_row(link, ctx, display_by_net_id)
        endpoints.update(row_conns)
        pin_rows.append(row)
    pin_rows.sort(
        key=lambda r: (
            _pin_sort_key(str(r["from"] or "~")),
            _pin_sort_key(str(r["to"] or "~")),
        )
    )
    linked = sum(1 for r in pin_rows if r["status"] == "linked")
    unresolved = sum(1 for r in pin_rows if r["status"] in {"unresolved", "partial"})
    return {
        "designator": des,
        "kind": kind,
        "endpoints": sorted(endpoints, key=_pin_sort_key),
        "pin_count": len(pin_rows),
        "linked_pins": linked,
        "unresolved_pins": unresolved,
        "pins": pin_rows,
    }


def _build_system_connections(
    system_def: dto.CompilationDefinition,
    ctx: _EndpointContext,
    display_by_net_id: Mapping[str, str],
) -> list[dict[str, object]]:
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return []
    links_by_conn: dict[_SysKey, list[dto.SystemLink]] = defaultdict(list)
    for link in source.links:
        conn_key = ctx.phys_to_conn.get(_sk(link.physical_connection_source_key))
        if conn_key is not None:
            links_by_conn[conn_key].append(link)

    out = [
        _build_one_connection(
            conn, links_by_conn.get(_sk(conn.source_key), ()), ctx, display_by_net_id
        )
        for conn in source.connections
    ]
    out.sort(key=lambda r: designator_sort_key(str(r["designator"])))
    return out


def _classify_source_issue(reason: str) -> tuple[str, str, str]:
    """Return (code, severity, message) for one SystemSource LocalIssue reason."""
    if ":" in reason:
        raw_code, _, msg = reason.partition(":")
        code_cand = raw_code.strip()
        if code_cand and " " not in code_cand:
            parsed = MultiboardDiagnosticCode.parse(code_cand)
            if isinstance(parsed, MultiboardDiagnosticCode):
                sev = parsed.default_severity or parsed.allowed_severities[0]
                return parsed.value, sev.value, msg.strip()
            return code_cand, MultiboardDiagnosticSeverity.WARNING.value, msg.strip()
    return "system_source_issue", MultiboardDiagnosticSeverity.WARNING.value, reason.strip()


def _nested_multiboard_members(
    prjmbd: AltiumPrjMbd | None,
) -> list[dict[str, object]]:
    if prjmbd is None:
        return []
    return [
        {
            "section": member.section,
            "path": member.normalized_path or member.authored_path,
            "exists": member.exists,
        }
        for member in prjmbd.members
        if member.altium_visible
        and member.kind is PrjMbdMemberKind.MULTIBOARD_PROJECT
    ]


def _extract_harness_projects(
    prjmbd: AltiumPrjMbd | None,
) -> list[dict[str, object]]:
    if prjmbd is None:
        return []
    rows: list[dict[str, object]] = []
    for member in prjmbd.members:
        if member.altium_visible and member.kind is PrjMbdMemberKind.HARNESS_PROJECT:
            path_text = member.normalized_path or member.authored_path
            rows.append(
                {
                    "name": Path(path_text).stem if path_text else member.section,
                    "path": path_text,
                    "exists": member.exists,
                }
            )
    return rows


def _collect_binding_problems(
    system_def: dto.CompilationDefinition,
) -> tuple[list[dict[str, object]], int, int]:
    """Return (unresolved_modules, unresolved_pin_joins, unresolved_link_endpoints)."""
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return [], 0, 0
    unresolved_modules: list[dict[str, object]] = [
        {
            "designator": mod.designator or f"M{mod.source_key.owner_path[-1]}",
            "status": (
                "unresolved"
                if isinstance(mod.instance_binding, dto.Unresolved)
                else "ambiguous"
            ),
            "reason": mod.instance_binding.reason,
        }
        for mod in source.modules
        if isinstance(mod.instance_binding, (dto.Unresolved, dto.Ambiguous))
    ]
    unresolved_pin_joins = sum(
        1
        for pin in source.pins
        if isinstance(pin.child_binding, (dto.Unresolved, dto.Ambiguous))
    )
    unresolved_link_endpoints = sum(
        1
        for link in source.links
        for ep in link.endpoints
        if isinstance(ep, (dto.UnresolvedEndpoint, dto.AmbiguousEndpoint))
    )
    return unresolved_modules, unresolved_pin_joins, unresolved_link_endpoints


def _build_manifest_issues(
    non_advisory_by_code: Mapping[str, list[str]],
    unresolved_modules: Sequence[Mapping[str, object]],
    unresolved_link_endpoints: int,
) -> list[str]:
    lines: list[str] = []
    for code, messages in sorted(non_advisory_by_code.items()):
        if len(messages) == 1:
            lines.append(f"{code}: {messages[0]}")
        else:
            lines.append(
                f"{code}: {len(messages)} occurrence(s) (e.g. {messages[0]})"
            )
    if unresolved_modules and "module_source_unresolved" not in non_advisory_by_code:
        names = ", ".join(str(m["designator"]) for m in unresolved_modules)
        lines.append(
            f"unresolved_modules: {len(unresolved_modules)} module(s) unresolved ({names})"
        )
    if unresolved_link_endpoints > 0:
        lines.append(
            f"unresolved_link_endpoints: {unresolved_link_endpoints} system link endpoint(s) unresolved"
        )
    return lines


def _tally_classified_issues(
    classified: Sequence[tuple[str, str, str]],
) -> tuple[Counter[str], Counter[str], list[dict[str, str]], dict[str, list[str]]]:
    by_code: Counter[str] = Counter()
    sev_counts: Counter[str] = Counter()
    details: list[dict[str, str]] = []
    per_code_shown: Counter[str] = Counter()
    non_advisory: dict[str, list[str]] = defaultdict(list)

    for code, severity, message in classified:
        by_code[code] += 1
        sev_key = (
            "errors"
            if severity in {"fatal", "error"}
            else ("warnings" if severity == "warning" else "info")
        )
        sev_counts[sev_key] += 1
        if severity in {"fatal", "error", "warning"}:
            non_advisory[code].append(message)
        if per_code_shown[code] < _MAX_DETAILS_PER_CODE:
            per_code_shown[code] += 1
            details.append({"code": code, "severity": severity, "message": message})
    return by_code, sev_counts, details, non_advisory


def _build_system_issues(
    system_def: dto.CompilationDefinition,
    prjmbd: AltiumPrjMbd | None,
) -> tuple[dict[str, object], list[str], bool]:
    source = system_def.source
    raw_issues = list(source.issues) if isinstance(source, dto.SystemSource) else []
    nested_mbds = _nested_multiboard_members(prjmbd)
    unresolved_modules, unresolved_pin_joins, unresolved_link_endpoints = (
        _collect_binding_problems(system_def)
    )
    classified = [_classify_source_issue(item.reason) for item in raw_issues]
    classified.extend(
        (
            "unsupported_nested_multiboard",
            "warning",
            f"Nested .PrjMbd project '{nested['path']}' is not recursively expanded.",
        )
        for nested in nested_mbds
    )
    by_code, sev_counts, details, non_advisory_by_code = _tally_classified_issues(
        classified
    )
    manifest_issues = _build_manifest_issues(
        non_advisory_by_code, unresolved_modules, unresolved_link_endpoints
    )
    is_partial = bool(
        unresolved_modules
        or unresolved_pin_joins > 0
        or unresolved_link_endpoints > 0
        or nested_mbds
        or sev_counts["errors"] > 0
    )
    payload: dict[str, object] = {
        "counts": {
            "total": sum(by_code.values()),
            "errors": sev_counts["errors"],
            "warnings": sev_counts["warnings"],
            "info": sev_counts["info"],
            "unresolved_modules": len(unresolved_modules),
            "unresolved_pin_joins": unresolved_pin_joins,
            "unresolved_link_endpoints": unresolved_link_endpoints,
            "nested_multiboard_projects": len(nested_mbds),
        },
        "by_code": dict(sorted(by_code.items())),
        "unresolved_modules": unresolved_modules,
        "nested_multiboard_projects": nested_mbds,
        "details": details,
    }
    return payload, manifest_issues, is_partial


def _mated_pin_keys(source: dto.SystemSource) -> set[_SysKey]:
    keys: set[_SysKey] = set()
    for link in source.links:
        present = [
            _sk(ep.source_key)
            for ep in link.endpoints
            if isinstance(ep, dto.PresentEndpoint)
        ]
        if len(present) == 2:
            keys.update(present)
    return keys


def _unmated_pin_row(
    pin: dto.SystemPin, ctx: _EndpointContext
) -> dict[str, object] | None:
    label, connector, is_mod, _ = _format_pin_endpoint(pin, ctx)
    if not is_mod or connector is None:
        return None
    inst_name, _, entry_des = connector.partition(".")
    return {
        "instance": inst_name,
        "connector": entry_des,
        "pin": (pin.pin_number or "").strip() or label.rsplit(".", 1)[-1],
        "pin_name": (pin.pin_name or "").strip(),
        "child_net": _pin_child_net_name(pin, ctx),
    }


def _find_unmated_connector_pins(
    system_def: dto.CompilationDefinition,
    ctx: _EndpointContext,
) -> list[dict[str, object]]:
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return []
    mated_keys = _mated_pin_keys(source)
    unmated: list[dict[str, object]] = []
    for pin in source.pins:
        if isinstance(pin.child_binding, dto.NotApplicable):
            continue
        if _sk(pin.source_key) in mated_keys:
            continue
        row = _unmated_pin_row(pin, ctx)
        if row is not None:
            unmated.append(row)
    unmated.sort(
        key=lambda r: (
            str(r["instance"]),
            designator_sort_key(str(r["connector"])),
            designator_sort_key(str(r["pin"])),
        )
    )
    return unmated


def _pin_child_net_name(pin: dto.SystemPin, ctx: _EndpointContext) -> str | None:
    if isinstance(pin.child_binding, dto.ExactChildTerminal):
        target = pin.child_binding.target
        if target.instance_path:
            inst = ctx.inst_by_id.get(target.instance_path[0])
            def_ref = inst.get("definition_ref") if inst else None
            if isinstance(def_ref, str):
                found = ctx.child_net_by_def_term.get((def_ref, target.terminal_ref))
                if found:
                    return found
    return _pin_snapshot_name(pin)


def _pin_child_component(
    pin: dto.SystemPin,
    ctx: _EndpointContext,
    term_to_comp: Mapping[tuple[str, str], str],
) -> tuple[str, str] | None:
    if not isinstance(pin.child_binding, dto.ExactChildTerminal):
        return None
    target = pin.child_binding.target
    if not target.instance_path:
        return None
    inst = ctx.inst_by_id.get(target.instance_path[0])
    def_ref = inst.get("definition_ref") if inst else None
    if not isinstance(def_ref, str):
        return None
    comp_ref = term_to_comp.get((def_ref, target.terminal_ref))
    return (def_ref, comp_ref) if comp_ref is not None else None


def _connector_component_instances(
    system_def: dto.CompilationDefinition,
    definitions_by_id: Mapping[str, dto.CompilationDefinition],
    ctx: _EndpointContext,
) -> dict[str, set[str]]:
    """Return {definition_id: {component_instance_ref, ...}} for mated connector parts."""
    term_to_comp = {
        (def_id, term.id): term.instance_ref
        for def_id, defn in definitions_by_id.items()
        for term in defn.terminals
        if isinstance(term.instance_ref, str)
    }
    connectors_by_def: dict[str, set[str]] = defaultdict(set)
    source = system_def.source
    if not isinstance(source, dto.SystemSource):
        return connectors_by_def
    for pin in source.pins:
        found = _pin_child_component(pin, ctx, term_to_comp)
        if found is not None:
            connectors_by_def[found[0]].add(found[1])
    return connectors_by_def


def _child_net_pin_records(
    defn: dto.CompilationDefinition,
    components_by_inst: Mapping[str, Mapping[str, object]],
    connector_comp_refs: set[str],
) -> dict[str, list[tuple[str, str, bool]]]:
    """Map child net_id -> [(pin_label, electrical_type, is_connector_pin)] for fitted parts."""
    term_by_id = {term.id: term for term in defn.terminals}
    result: dict[str, list[tuple[str, str, bool]]] = {}
    for net in defn.nets:
        rows: list[tuple[str, str, bool]] = []
        for member in net.members:
            if not isinstance(member, dto.StructuralTerminalMember):
                continue
            term = term_by_id.get(member.terminal_ref)
            if term is None:
                continue
            inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
            comp = components_by_inst.get(inst_ref)
            if comp is not None and not bool(comp.get("fitted", True)):
                continue
            des = str(comp["designator"]) if comp is not None else (inst_ref or term.id)
            lbl, etype = _format_child_terminal(des, term)
            rows.append((lbl, etype, inst_ref in connector_comp_refs))
        result[net.id] = rows
    return result


def _pin_parts(pin: object) -> tuple[str, str, str]:
    if not isinstance(pin, dto.CompilationPin):
        return "", "", "Unspecified"
    pin_num = (pin.hardware_designation or "").strip()
    pin_name = (pin.pin_name or "").strip()
    raw_et = pin.electrical_type if isinstance(pin.electrical_type, str) else ""
    return pin_num, pin_name, raw_et.strip() or "Unspecified"


def _format_child_terminal(
    designator: str, term: dto.CompilationTerminal
) -> tuple[str, str]:
    pin_num, pin_name, etype = _pin_parts(term.pin)
    if pin_num and pin_name and pin_name != pin_num:
        return f"{designator}.{pin_num}({pin_name})", etype
    if pin_num:
        return f"{designator}.{pin_num}", etype
    if pin_name:
        return f"{designator}.{pin_name}", etype
    return designator, etype


def _collect_ground_domains(
    system_def: dto.CompilationDefinition,
    ctx: _EndpointContext,
) -> dict[str, dict[str, list[str]]]:
    by_gnd: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for net in system_def.nets:
        for member in net.members:
            if not isinstance(member, dto.StructuralChildNetMember):
                continue
            inst_info = ctx.inst_by_id.get(member.instance_ref)
            def_ref = inst_info.get("definition_ref") if inst_info else None
            if not isinstance(def_ref, str) or inst_info is None:
                continue
            child_name = ctx.net_name_by_def.get(def_ref, {}).get(member.net_ref, "")
            if child_name and is_ground_net_name(child_name):
                by_gnd[child_name.strip().upper()][net.id].append(
                    f"{inst_info['name']}.{child_name}"
                )
    return by_gnd


def _find_split_ground_domains(
    system_def: dto.CompilationDefinition,
    ctx: _EndpointContext,
    display_by_net_id: Mapping[str, str],
) -> list[dict[str, object]]:
    """Detect ground-like nets present on >=2 board instances that are NOT bridged together."""
    by_gnd_name = _collect_ground_domains(system_def, ctx)
    splits: list[dict[str, object]] = []
    for gnd_key in sorted(by_gnd_name):
        domains_map = by_gnd_name[gnd_key]
        if len(domains_map) < 2:
            continue
        domains = [
            {
                "system_net": display_by_net_id.get(net_id, net_id),
                "members": sorted(set(members)),
            }
            for net_id, members in sorted(
                domains_map.items(), key=lambda kv: (-len(kv[1]), sorted(kv[1]))
            )
        ]
        splits.append(
            {
                "ground_name": gnd_key,
                "domain_count": len(domains),
                "domains": domains,
            }
        )
    return splits


def _gather_system_net_pins(
    net_id: str,
    child_members_by_id: Mapping[str, list[tuple[str, str, str]]],
    pin_records_by_def: Mapping[str, Mapping[str, list[tuple[str, str, bool]]]],
) -> list[tuple[str, str, bool]]:
    return [
        (f"{inst_name}.{lbl}", etype, is_conn)
        for inst_name, def_ref, child_net_id in child_members_by_id.get(net_id, ())
        for lbl, etype, is_conn in pin_records_by_def.get(def_ref, {}).get(
            child_net_id, ()
        )
    ]


def _classify_cross_board_drivers(
    net_name: str,
    non_conn: Sequence[tuple[str, str]],
    multi_output: list[dict[str, object]],
    undriven_input: list[dict[str, object]],
) -> None:
    outputs = [lbl for lbl, et in non_conn if et.casefold() == "output"]
    if len(outputs) >= 2:
        multi_output.append({"system_net": net_name, "outputs": sorted(outputs)})
    etypes_low = {et.casefold() for _, et in non_conn}
    if (
        "input" in etypes_low
        and not (etypes_low & _DRIVER_ETYPES)
        and not is_power_net_name(net_name)
    ):
        undriven_input.append(
            {"system_net": net_name, "inputs": sorted(lbl for lbl, _ in non_conn)}
        )


def _analyze_cross_board_net_erc(
    system_nets: Sequence[Mapping[str, object]],
    child_members_by_id: Mapping[str, list[tuple[str, str, str]]],
    pin_records_by_def: Mapping[str, Mapping[str, list[tuple[str, str, bool]]]],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Return (connector_only_nets, multi_output_nets, undriven_input_nets)."""
    connector_only: list[dict[str, object]] = []
    multi_output: list[dict[str, object]] = []
    undriven_input: list[dict[str, object]] = []

    for net_row in system_nets:
        if not bool(net_row.get("spans_multiple_instances")):
            continue
        net_name = str(net_row["name"])
        all_pins = _gather_system_net_pins(
            str(net_row["id"]), child_members_by_id, pin_records_by_def
        )
        if not all_pins:
            continue
        non_conn = [(lbl, et) for lbl, et, is_conn in all_pins if not is_conn]
        if not non_conn:
            connector_only.append(
                {
                    "system_net": net_name,
                    "members": list(net_row["members"]),  # type: ignore[arg-type]
                    "connectors": list(net_row["connectors"]),  # type: ignore[arg-type]
                }
            )
            continue
        _classify_cross_board_drivers(net_name, non_conn, multi_output, undriven_input)
    return connector_only, multi_output, undriven_input


def _build_system_power_rails(
    system_nets: Sequence[Mapping[str, object]],
    child_members_by_id: Mapping[str, list[tuple[str, str, str]]],
    design_power_rails_by_def: Mapping[str, Mapping[str, Mapping[str, object]]],
    ctx: _EndpointContext,
) -> list[dict[str, object]]:
    """Aggregate cross-board power rails across board instances."""
    rails_out: list[dict[str, object]] = []
    for net_row in system_nets:
        net_id = str(net_row["id"])
        net_name = str(net_row["name"])
        members = child_members_by_id.get(net_id, ())
        matched_child = False
        total_pins = 0
        total_ics = 0
        total_caps = 0
        for _, def_ref, child_net_id in members:
            child_name = ctx.net_name_by_def.get(def_ref, {}).get(child_net_id, "")
            rail = design_power_rails_by_def.get(def_ref, {}).get(child_name)
            if rail is not None:
                matched_child = True
                total_pins += int(rail.get("pin_count", 0))  # type: ignore[arg-type]
                total_ics += int(rail.get("ic_count", 0))  # type: ignore[arg-type]
                total_caps += int(rail.get("decoupling_cap_count", 0))  # type: ignore[arg-type]
        if not matched_child and not is_power_net_name(net_name):
            continue
        rails_out.append(
            {
                "net": net_name,
                "instances": list(net_row["instances"]),  # type: ignore[arg-type]
                "member_nets": list(net_row["members"]),  # type: ignore[arg-type]
                "connectors": list(net_row["connectors"]),  # type: ignore[arg-type]
                "total_pin_count": total_pins,
                "total_ic_count": total_ics,
                "total_decoupling_cap_count": total_caps,
            }
        )
    rails_out.sort(
        key=lambda r: (
            -len(r["instances"]),  # type: ignore[arg-type]
            -int(r["total_pin_count"]),  # type: ignore[arg-type]
            str(r["net"]).casefold(),
        )
    )
    return rails_out


def encode_system_bom_csv(
    design_components_by_slug: Mapping[str, Sequence[Mapping[str, object]]],
    instances_by_design: Mapping[str, Sequence[str]],
) -> bytes:
    """Encode rolled-up multi-board BOM CSV with quantities scaled by instance count."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(SYSTEM_BOM_COLUMNS)
    for slug in sorted(design_components_by_slug, key=str.casefold):
        inst_list = list(instances_by_design.get(slug, ()))
        inst_count = len(inst_list) if inst_list else 1
        inst_text = ", ".join(inst_list) if inst_list else slug
        grouped: dict[tuple[str, str, str, str, str, str, str, bool], list[str]] = (
            defaultdict(list)
        )
        for row in design_components_by_slug[slug]:
            key = (
                str(row.get("value", "")),
                str(row.get("footprint", "")),
                str(row.get("manufacturer", "")),
                str(row.get("mpn", "")),
                str(row.get("supplier", "")),
                str(row.get("spn", "")),
                str(row.get("description", "")),
                bool(row.get("fitted", True)),
            )
            grouped[key].append(str(row.get("designator", "")))
        items = sorted(
            grouped.items(),
            key=lambda kv: (
                not kv[0][7],
                designator_sort_key(min(kv[1], key=designator_sort_key)),
            ),
        )
        for key, des_list in items:
            value, fp, mfr, mpn, sup, spn, desc, fitted = key
            des_sorted = sorted(des_list, key=designator_sort_key)
            qty_per_board = len(des_sorted)
            writer.writerow(
                [
                    slug,
                    inst_text,
                    inst_count,
                    qty_per_board,
                    qty_per_board * inst_count,
                    ", ".join(des_sorted),
                    value,
                    fp,
                    mfr,
                    mpn,
                    sup,
                    spn,
                    desc,
                    "No" if fitted else "Yes",
                ]
            )
    return buf.getvalue().encode("utf-8")


def build_system_review_data(
    *,
    system_def: dto.CompilationDefinition,
    definitions: Sequence[dto.CompilationDefinition],
    design_slug_by_id: Mapping[str, str],
    design_components_by_def: Mapping[str, Sequence[Mapping[str, object]]],
    design_power_rails_by_def: Mapping[str, Sequence[Mapping[str, object]]],
    prjmbd: AltiumPrjMbd | None,
    mbsdoc: AltiumMbsDoc | None,
) -> _SystemReviewData:
    """Build all multi-board system projections for root review_summary & manifest."""
    inst_by_id, instances_by_design = _build_instances(system_def, design_slug_by_id)
    ctx = _build_endpoint_context(system_def, definitions, inst_by_id, mbsdoc)
    system_nets, local_net_count, display_by_net_id, child_members_by_id = (
        _build_filtered_system_nets(system_def, ctx)
    )
    connections = _build_system_connections(system_def, ctx, display_by_net_id)
    system_issues, manifest_issues, is_partial = _build_system_issues(
        system_def, prjmbd
    )

    defs_by_id = {d.id: d for d in definitions}
    connectors_by_def = _connector_component_instances(system_def, defs_by_id, ctx)
    pin_records_by_def = {
        def_id: _child_net_pin_records(
            defs_by_id[def_id],
            {str(c["instance_ref"]): c for c in comps},
            connectors_by_def.get(def_id, set()),
        )
        for def_id, comps in design_components_by_def.items()
        if def_id in defs_by_id
    }
    unmated_pins = _find_unmated_connector_pins(system_def, ctx)
    connector_only, multi_output, undriven_input = _analyze_cross_board_net_erc(
        system_nets, child_members_by_id, pin_records_by_def
    )
    split_grounds = _find_split_ground_domains(system_def, ctx, display_by_net_id)
    system_erc_hints: dict[str, object] = {
        "counts": {
            "unmated_connector_pins": len(unmated_pins),
            "connector_only_nets": len(connector_only),
            "split_ground_domains": len(split_grounds),
            "multi_output_nets": len(multi_output),
            "undriven_input_nets": len(undriven_input),
        },
        "unmated_connector_pins": unmated_pins,
        "connector_only_nets": connector_only,
        "split_ground_domains": split_grounds,
        "multi_output_nets": multi_output,
        "undriven_input_nets": undriven_input,
    }

    rails_lookup = {
        def_id: {str(r["net"]): r for r in rails}
        for def_id, rails in design_power_rails_by_def.items()
    }
    system_power_rails = _build_system_power_rails(
        system_nets, child_members_by_id, rails_lookup, ctx
    )
    harness_projects = _extract_harness_projects(prjmbd)

    return _SystemReviewData(
        instances=list(inst_by_id.values()),
        instances_by_design=instances_by_design,
        connections=connections,
        system_nets=system_nets,
        local_net_count=local_net_count,
        system_issues=system_issues,
        manifest_issues=manifest_issues,
        is_partial=is_partial,
        system_erc_hints=system_erc_hints,
        system_power_rails=system_power_rails,
        harness_projects=harness_projects,
    )
