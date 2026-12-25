"""LLM-first summary, consolidated notes, and clean BOM for design-review bundles."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
import csv
import io
from pathlib import Path
import re
from typing import cast

from altium_monkey.altium_record_sch__blanket import AltiumSchBlanket
from altium_monkey.altium_record_sch__no_erc import AltiumSchNoErc
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__parameter_set import AltiumSchParameterSet
from altium_monkey.altium_schdoc import AltiumSchDoc
from altium_monkey.altium_schematic_text import SchematicTextRecord
from altium_monkey.sch_compiled_design.generated import models as dto

from .bom_pnp_model import designator_sort_key

REVIEW_SUMMARY_SCHEMA = "altium_cruncher.design_review_summary.a0"
CONSOLIDATED_NOTES_SCHEMA = "altium_cruncher.design_review_notes.a0"

_PARAM_ALIASES: dict[str, tuple[str, ...]] = {
    "manufacturer": (
        "Manufacturer",
        "Manufacturer 1",
        "Mfr",
        "MFG",
        "MFG_NAME",
        "Manufacturer Name",
    ),
    "mpn": (
        "Manufacturer Part Number",
        "Manufacturer Part Number 1",
        "MPN",
        "Mfr Part Number",
        "Mfr_Part_Number",
        "MFG_PART_NUM",
        "Part Number",
    ),
    "supplier": (
        "Supplier 1",
        "Supplier",
        "Vendor",
        "Distributor",
    ),
    "supplier_part": (
        "Supplier Part Number 1",
        "Supplier Part Number",
        "SPN",
        "DigiKey Part Number",
        "Mouser Part Number",
        "LCSC Part #",
        "JLCPCB Part #",
    ),
}

BOM_COLUMNS = (
    "Designator",
    "Value",
    "Footprint",
    "Manufacturer",
    "MPN",
    "Supplier",
    "SPN",
    "Description",
    "Sheet",
    "DNP",
)


def _lookup_alias(params: Mapping[str, str], field: str) -> str:
    aliases = _PARAM_ALIASES.get(field, ())
    folded = {k.casefold(): v for k, v in params.items() if v and str(v).strip()}
    for alias in aliases:
        value = folded.get(alias.casefold())
        if value:
            return str(value).strip()
    return ""


def _variant_change_row(ov: object) -> dict[str, object]:
    row: dict[str, object] = {}
    fitted = getattr(ov, "fitted", None)
    if isinstance(fitted, bool):
        row["fitted"] = fitted
    for attr in ("value", "footprint"):
        val = getattr(ov, attr, None)
        if isinstance(val, str) and val:
            row[attr] = val
    params = getattr(ov, "parameters", None)
    if isinstance(params, Mapping) and params:
        row["parameters"] = dict(params)
    return row


def _resolve_variant_overrides(
    definition: dto.CompilationDefinition,
    variant_name: str | None,
) -> tuple[str | None, dict[str, dict[str, object]]]:
    """Return (effective_variant_name, {instance_ref: override_dict})."""
    selected: str | None = variant_name
    if not selected and isinstance(definition.selected_variant, str):
        selected = definition.selected_variant or None
    if not selected:
        return None, {}
    for variant in definition.variants:
        if variant.name.casefold() == selected.casefold():
            return variant.name, {ov.instance_ref: _variant_change_row(ov) for ov in variant.changes}
    return selected, {}


def _component_sheets(definition: dto.CompilationDefinition) -> dict[str, list[str]]:
    """Map instance_ref -> sorted unique .SchDoc basenames where its bodies appear."""
    schematic = definition.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return {}
    page_sheet = {
        page.id: Path(page.document_path).name for page in schematic.pages
    }
    by_instance: dict[str, set[str]] = defaultdict(set)
    for body in schematic.bodies:
        if not isinstance(body.instance_binding, dto.ExactInstance):
            continue
        sheet = page_sheet.get(body.page_ref)
        if sheet:
            by_instance[body.instance_binding.instance_ref].add(sheet)
    return {ref: sorted(sheets) for ref, sheets in by_instance.items()}


def extract_design_components(
    definition: dto.CompilationDefinition,
    *,
    variant: str | None = None,
) -> tuple[str | None, list[dict[str, object]]]:
    """Extract clean, variant-resolved component rows sorted by designator."""
    effective_variant, overrides = _resolve_variant_overrides(definition, variant)
    sheets_by_inst = _component_sheets(definition)
    rows: list[dict[str, object]] = []
    for inst in definition.instances:
        comp = inst.component
        if not isinstance(comp, dto.CompilationComponent):
            continue
        base = comp.base
        ov = overrides.get(inst.id, {})
        params = dict(base.parameters)
        ov_params = ov.get("parameters")
        if isinstance(ov_params, Mapping):
            params.update({str(k): str(v) for k, v in ov_params.items()})
        designator = base.designator.strip() or inst.id
        value = str(ov.get("value", base.value) or "").strip()
        footprint = str(ov.get("footprint", base.footprint) or "").strip()
        description = str(ov.get("description", base.description) or "").strip()
        fitted = bool(ov.get("fitted", base.fitted))
        rows.append(
            {
                "instance_ref": inst.id,
                "designator": designator,
                "value": value,
                "footprint": footprint,
                "manufacturer": _lookup_alias(params, "manufacturer"),
                "mpn": _lookup_alias(params, "mpn"),
                "supplier": _lookup_alias(params, "supplier"),
                "spn": _lookup_alias(params, "supplier_part"),
                "description": description,
                "sheets": sheets_by_inst.get(inst.id, []),
                "fitted": fitted,
            }
        )
    rows.sort(
        key=lambda r: (designator_sort_key(str(r["designator"])), str(r["instance_ref"]))
    )
    return effective_variant, rows


def encode_bom_csv(components: Sequence[Mapping[str, object]]) -> bytes:
    """Encode variant-resolved flat BOM CSV (UTF-8, naturally sorted by designator)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(BOM_COLUMNS)
    for row in components:
        sheets = cast("Sequence[str]", row.get("sheets", ()))
        writer.writerow(
            [
                row["designator"],
                row["value"],
                row["footprint"],
                row["manufacturer"],
                row["mpn"],
                row["supplier"],
                row["spn"],
                row["description"],
                ", ".join(sheets),
                "No" if row["fitted"] else "Yes",
            ]
        )
    return buf.getvalue().encode("utf-8")


def _format_pin_label(des: str, pin: object) -> str:
    if not isinstance(pin, dto.CompilationPin):
        return des
    pin_num = pin.hardware_designation.strip() if pin.hardware_designation else ""
    pin_name = pin.pin_name.strip() if pin.pin_name else ""
    if pin_num and pin_name and pin_name != pin_num:
        return f"{des}.{pin_num}({pin_name})"
    if pin_num:
        return f"{des}.{pin_num}"
    if pin_name:
        return f"{des}.{pin_name}"
    return des


def _collect_net_pins_and_sheets(
    net: dto.CompilationNet,
    terminal_by_id: Mapping[str, dto.CompilationTerminal],
    designator_by_inst: Mapping[str, str],
    sheets_by_inst: Mapping[str, Sequence[str]],
) -> tuple[list[str], list[str]]:
    pins: list[str] = []
    sheets: set[str] = set()
    for member in net.members:
        if not isinstance(member, dto.StructuralTerminalMember):
            continue
        term = terminal_by_id.get(member.terminal_ref)
        if term is None:
            continue
        inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
        des = designator_by_inst.get(inst_ref, inst_ref or term.id)
        sheets.update(sheets_by_inst.get(inst_ref, ()))
        pins.append(_format_pin_label(des, term.pin))
    pins.sort(key=lambda s: designator_sort_key(s.split(".", 1)[0]))
    return pins, sorted(sheets)


def extract_design_nets(
    definition: dto.CompilationDefinition,
    components: Sequence[Mapping[str, object]],
) -> dict[str, dict[str, object]]:
    """Build compact human-readable netlist: net_name -> {auto_named, sheets, pins}."""
    designator_by_inst = {
        str(row["instance_ref"]): str(row["designator"]) for row in components
    }
    sheets_by_inst = {
        str(row["instance_ref"]): cast("Sequence[str]", row.get("sheets", ()))
        for row in components
    }
    terminal_by_id = {term.id: term for term in definition.terminals}

    nets_out: dict[str, dict[str, object]] = {}
    for net in sorted(
        definition.nets,
        key=lambda n: ((n.name if isinstance(n.name, str) else n.id).casefold(), n.id),
    ):
        net_name = net.name if isinstance(net.name, str) and net.name else net.id
        pins, sheets = _collect_net_pins_and_sheets(
            net, terminal_by_id, designator_by_inst, sheets_by_inst
        )
        auto_named = bool(
            isinstance(net.naming, dto.NetNamingSummary) and net.naming.auto_named
        )
        key = f"{net_name} ({net.id[:8]})" if net_name in nets_out else net_name
        nets_out[key] = {
            "auto_named": auto_named,
            "sheets": sheets,
            "pin_count": len(pins),
            "pins": pins,
        }
    return nets_out


def collect_sheet_notes(
    document_path: str,
    records: Sequence[SchematicTextRecord],
) -> list[dict[str, object]]:
    """Collect non-empty authored notes and free text for one schematic sheet."""
    sheet_name = Path(document_path).name
    items: list[dict[str, object]] = []
    for record in records:
        if record.owner_index not in (None, 0):
            continue
        text = (record.text or "").strip()
        if not text:
            continue
        kind = "note" if record.kind in {"note", "text_frame"} else "free_text"
        x, y = record.position_mils
        entry: dict[str, object] = {
            "sheet": sheet_name,
            "kind": kind,
            "uid": (record.unique_id or "").strip(),
            "text": text,
            "position_mils": {"x": round(float(x), 1), "y": round(float(y), 1)},
        }
        if record.corner_mils is not None:
            cx, cy = record.corner_mils
            entry["_corner_mils"] = [round(float(cx), 1), round(float(cy), 1)]
        if record.author:
            entry["author"] = record.author
        items.append(entry)
    return items


def _enrich_sheet_notes(
    raw_items: Sequence[Mapping[str, object]],
    enrichment: Mapping[str, Mapping[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    notes_list: list[dict[str, object]] = []
    free_list: list[dict[str, object]] = []
    for item in raw_items:
        enriched = dict(item)
        enriched.pop("sheet", None)
        enriched.pop("_corner_mils", None)
        extra = enrichment.get(str(enriched.get("uid") or ""))
        if extra:
            enriched.update(extra)
        (notes_list if enriched.get("kind") == "note" else free_list).append(enriched)
    return notes_list, free_list


def build_consolidated_notes_payload(
    *,
    source_input: str,
    notes_by_sheet: Mapping[str, Sequence[Mapping[str, object]]],
    note_enrichment: Mapping[str, Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """Build single consolidated notes.json grouped by real .SchDoc filename."""
    enrichment = note_enrichment or {}
    sheets_out: list[dict[str, object]] = []
    total_notes = 0
    total_free_text = 0
    for sheet_name, raw_items in notes_by_sheet.items():
        if not raw_items:
            continue
        notes_list, free_list = _enrich_sheet_notes(raw_items, enrichment)
        if not notes_list and not free_list:
            continue
        total_notes += len(notes_list)
        total_free_text += len(free_list)
        sheet_row: dict[str, object] = {"sheet": sheet_name}
        if notes_list:
            sheet_row["notes"] = notes_list
        if free_list:
            sheet_row["free_text"] = free_list
        sheets_out.append(sheet_row)

    return {
        "schema": CONSOLIDATED_NOTES_SCHEMA,
        "input": source_input,
        "counts": {
            "sheets_with_notes": len(sheets_out),
            "notes": total_notes,
            "free_text": total_free_text,
        },
        "sheets": sheets_out,
    }


_POWER_NET_RE = re.compile(
    r"^(?:"
    r"[ADPS]?GND(?:_[A-Z0-9]+)*|CHASSIS_?GND(?:_[A-Z0-9]+)*|EARTH(?:_[A-Z0-9]+)*|"
    r"[AD]?VSS(?:_[A-Z0-9]+)*|"
    r"[ADP]?VDD(?:_[A-Z0-9]+)*|[ADP]?VCC(?:_[A-Z0-9]+)*|"
    r"VBAT(?:_[A-Z0-9]+)*|VBUS(?:_[A-Z0-9]+)*|VIN(?:_[A-Z0-9]+)*|VOUT(?:_[A-Z0-9]+)*|"
    r"VREF(?:_[A-Z0-9]+)*|VSYS(?:_[A-Z0-9]+)*|VREG(?:_[A-Z0-9]+)*|VPP(?:_[A-Z0-9]+)*|VEE(?:_[A-Z0-9]+)*|"
    r"[+-]?\d+(?:V\d*|\.\d+V)(?:_[A-Z0-9]+)*|"
    r"P\d+V\d+(?:_[A-Z0-9]+)*"
    r")$",
    re.IGNORECASE,
)
_GROUND_NET_RE = re.compile(
    r"^(?:"
    r"[ADPS]?GND(?:_[A-Z0-9]+)*|CHASSIS_?GND(?:_[A-Z0-9]+)*|EARTH(?:_[A-Z0-9]+)*|"
    r"[AD]?VSS(?:_[A-Z0-9]+)*"
    r")$",
    re.IGNORECASE,
)
_NON_POWER_SIGNAL_SUFFIX_RE = re.compile(
    r"(?:^|_)(?:"
    r"ON|OFF|EN|ENA|ENABLE|DIS|DISABLE|SHDN|SHUTDOWN|"
    r"FB|FEEDBACK|CSN|CSP|SENSE|SNS|MON|MONITOR|MEAS|DET|DETECT|"
    r"PG|PGOOD|PGD|POK|GOOD|OK|RDY|READY|"
    r"FLT|FAULT|ERR|ERROR|ALERT|IRQ|INT|STAT|STATUS|FLAG|"
    r"CTRL|CTL|CMD|SW|SWITCH|GATE|DRV|DRIVE|PWM|COMP|BST|BOOT|"
    r"RST|RESET|SYNC|CLK|SEL|MODE|LIM|ILIM|OVP|UVP|UVLO|OCP|TEMP|NTC|CHG|CHRG|PROG|ISET|VSET"
    r")(?:\d+|_N|_B|_L|_H)?$",
    re.IGNORECASE,
)


def is_non_power_signal_name(net_name: str) -> bool:
    """Return True if a net name carries a control/enable/feedback/sense suffix."""
    return bool(_NON_POWER_SIGNAL_SUFFIX_RE.search(net_name.strip()))


def is_power_net_name(net_name: str) -> bool:
    """Return True if a net name looks like a genuine power or ground rail."""
    clean = net_name.strip()
    if not clean or is_non_power_signal_name(clean):
        return False
    return bool(_POWER_NET_RE.match(clean))


def is_ground_net_name(net_name: str) -> bool:
    """Return True if a net name looks like a ground domain (GND/AGND/DGND/PGND/VSS)."""
    clean = net_name.strip()
    if not clean or is_non_power_signal_name(clean):
        return False
    return bool(_GROUND_NET_RE.match(clean))


_NC_PIN_NAME_RE = re.compile(r"^(?:N/?C|DNC|NO_?CONNECT)\d*$", re.IGNORECASE)
_DIFF_PAIR_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("_P", "_N"),
    ("_DP", "_DN"),
    ("_POS", "_NEG"),
    ("+", "-"),
)


def _designator_prefix(designator: str) -> str:
    match = re.match(r"^[A-Za-z]+", designator.strip())
    return match.group(0).upper() if match else ""


_DRIVING_ELECTRICAL_TYPES: frozenset[str] = frozenset(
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


def _pin_electrical_type(pin: object) -> str:
    if (
        isinstance(pin, dto.CompilationPin)
        and isinstance(pin.electrical_type, str)
        and pin.electrical_type.strip()
    ):
        return pin.electrical_type.strip()
    return "Unspecified"


def _net_fitted_pins(
    net: dto.CompilationNet,
    net_name: str,
    terminal_by_id: Mapping[str, dto.CompilationTerminal],
    comp_by_inst: Mapping[str, Mapping[str, object]],
    terminal_nets: dict[str, list[str]],
) -> list[tuple[str, str]]:
    fitted_pins: list[tuple[str, str]] = []
    for member in net.members:
        if not isinstance(member, dto.StructuralTerminalMember):
            continue
        term = terminal_by_id.get(member.terminal_ref)
        if term is None:
            continue
        terminal_nets[term.id].append(net_name)
        inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
        comp_row = comp_by_inst.get(inst_ref)
        if comp_row is not None and not comp_row["fitted"]:
            continue
        des = str(comp_row["designator"]) if comp_row is not None else (inst_ref or term.id)
        fitted_pins.append((_format_pin_label(des, term.pin), _pin_electrical_type(term.pin)))
    return fitted_pins


def _record_single_pin_net(
    net_id: str,
    net_name: str,
    pin_entry: tuple[str, str],
    mated_ids: set[str] | frozenset[str],
    single_pin_nets: list[dict[str, object]],
    mated_single_pin_nets: list[dict[str, object]],
) -> None:
    row: dict[str, object] = {
        "net": net_name,
        "pin": pin_entry[0],
        "electrical_type": pin_entry[1],
    }
    if net_id in mated_ids:
        row["mated_cross_board"] = True
        mated_single_pin_nets.append(row)
    else:
        single_pin_nets.append(row)


def _is_undriven_input_net(
    net_name: str, fitted_pins: list[tuple[str, str]]
) -> bool:
    etypes_low = {et.casefold() for _, et in fitted_pins}
    if "input" not in etypes_low:
        return False
    if etypes_low & _DRIVING_ELECTRICAL_TYPES:
        return False
    return not is_power_net_name(net_name)


def _classify_net_erc(
    net: dto.CompilationNet,
    net_name: str,
    fitted_pins: list[tuple[str, str]],
    mated_ids: set[str] | frozenset[str],
    single_pin_nets: list[dict[str, object]],
    mated_single_pin_nets: list[dict[str, object]],
    multi_output_nets: list[dict[str, object]],
    undriven_input_nets: list[dict[str, object]],
) -> None:
    auto_named = isinstance(net.naming, dto.NetNamingSummary) and bool(net.naming.auto_named)
    if len(fitted_pins) == 1:
        if not auto_named:
            _record_single_pin_net(
                net.id, net_name, fitted_pins[0], mated_ids, single_pin_nets, mated_single_pin_nets
            )
        return
    if len(fitted_pins) < 2:
        return
    outputs = [lbl for lbl, et in fitted_pins if et.casefold() == "output"]
    if len(outputs) >= 2:
        multi_output_nets.append({"net": net_name, "outputs": outputs})
    if _is_undriven_input_net(net_name, fitted_pins):
        undriven_input_nets.append({"net": net_name, "inputs": [lbl for lbl, _ in fitted_pins]})


def _unconnected_pin_label(term: dto.CompilationTerminal) -> str | None:
    pin = term.pin
    if not isinstance(pin, dto.CompilationPin):
        return term.id
    pin_num = (pin.hardware_designation or "").strip()
    pin_name = (pin.pin_name or "").strip()
    if _NC_PIN_NAME_RE.match(pin_name):
        return None
    if not pin_num:
        return pin_name or term.id
    if not pin_name or pin_name == pin_num:
        return pin_num
    return f"{pin_num}({pin_name})"


def _collect_unconnected_pins(
    definition: dto.CompilationDefinition,
    comp_by_inst: Mapping[str, Mapping[str, object]],
    terminal_nets: Mapping[str, list[str]],
) -> list[dict[str, object]]:
    unconnected_by_comp: dict[str, list[str]] = defaultdict(list)
    for term in definition.terminals:
        if terminal_nets.get(term.id):
            continue
        inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
        comp_row = comp_by_inst.get(inst_ref)
        if comp_row is not None and not comp_row["fitted"]:
            continue
        des = str(comp_row["designator"]) if comp_row is not None else inst_ref
        if not des:
            continue
        label = _unconnected_pin_label(term)
        if label is not None:
            unconnected_by_comp[des].append(label)
    return [
        {"designator": des, "pins": sorted(pins)}
        for des, pins in sorted(
            unconnected_by_comp.items(), key=lambda kv: designator_sort_key(kv[0])
        )
    ]


def _collect_compiler_issues(
    definition: dto.CompilationDefinition,
) -> list[dict[str, object]]:
    issues_sources = [definition.issues or ()]
    if isinstance(definition.schematic, dto.CompilationSchematic):
        issues_sources.append(definition.schematic.issues or ())
    compiler_issues: list[dict[str, object]] = []
    for issue_list in issues_sources:
        for issue in issue_list:
            row = {
                attr: val
                for attr in ("severity", "code", "message", "summary")
                if isinstance((val := getattr(issue, attr, None)), str) and val
            }
            if row:
                compiler_issues.append(row)
    return compiler_issues


def extract_design_erc_hints(
    definition: dto.CompilationDefinition,
    components: Sequence[Mapping[str, object]],
    *,
    mated_net_ids: set[str] | frozenset[str] | None = None,
) -> dict[str, object]:
    """Derive lightweight electrical review hints (single-pin nets, unconnected pins, driver checks)."""
    comp_by_inst = {str(row["instance_ref"]): row for row in components}
    terminal_by_id = {term.id: term for term in definition.terminals}
    terminal_nets: dict[str, list[str]] = defaultdict(list)
    mated_ids = mated_net_ids or frozenset()

    single_pin_nets: list[dict[str, object]] = []
    mated_single_pin_nets: list[dict[str, object]] = []
    multi_output_nets: list[dict[str, object]] = []
    undriven_input_nets: list[dict[str, object]] = []

    for net in sorted(
        definition.nets,
        key=lambda n: ((n.name if isinstance(n.name, str) else n.id).casefold(), n.id),
    ):
        net_name = net.name if isinstance(net.name, str) and net.name else net.id
        fitted_pins = _net_fitted_pins(net, net_name, terminal_by_id, comp_by_inst, terminal_nets)
        _classify_net_erc(
            net,
            net_name,
            fitted_pins,
            mated_ids,
            single_pin_nets,
            mated_single_pin_nets,
            multi_output_nets,
            undriven_input_nets,
        )

    unconnected_pins = _collect_unconnected_pins(definition, comp_by_inst, terminal_nets)
    compiler_issues = _collect_compiler_issues(definition)
    counts: dict[str, int] = {
        "single_pin_nets": len(single_pin_nets),
        "unconnected_pin_components": len(unconnected_pins),
        "multi_output_nets": len(multi_output_nets),
        "undriven_input_nets": len(undriven_input_nets),
        "compiler_issues": len(compiler_issues),
    }
    result: dict[str, object] = {
        "counts": counts,
        "single_pin_nets": single_pin_nets,
        "unconnected_pins": unconnected_pins,
        "multi_output_nets": multi_output_nets,
        "undriven_input_nets": undriven_input_nets,
        "compiler_issues": compiler_issues,
    }
    if mated_single_pin_nets:
        counts["mated_cross_board_single_pin_nets"] = len(mated_single_pin_nets)
        result["mated_cross_board_single_pin_nets"] = mated_single_pin_nets
    return result


def _record_rail_component(
    comp_row: Mapping[str, object],
    sheets: set[str],
    ics: set[str],
    caps: set[str],
) -> None:
    sheets.update(cast("Sequence[str]", comp_row.get("sheets", ())))
    if not comp_row["fitted"]:
        return
    des = str(comp_row["designator"])
    pref = _designator_prefix(des)
    if pref in {"U", "IC"}:
        ics.add(des)
    elif pref in {"C", "CP", "CT", "CE"}:
        caps.add(des)


def _collect_rail_members(
    net: dto.CompilationNet,
    terminal_by_id: Mapping[str, dto.CompilationTerminal],
    comp_by_inst: Mapping[str, Mapping[str, object]],
) -> tuple[int, bool, set[str], set[str], set[str]]:
    has_power_pin = False
    sheets: set[str] = set()
    ics: set[str] = set()
    caps: set[str] = set()
    pin_count = 0
    for member in net.members:
        if not isinstance(member, dto.StructuralTerminalMember):
            continue
        term = terminal_by_id.get(member.terminal_ref)
        if term is None:
            continue
        pin_count += 1
        has_power_pin = has_power_pin or (_pin_electrical_type(term.pin).casefold() == "power")
        comp_row = comp_by_inst.get(term.instance_ref) if isinstance(term.instance_ref, str) else None
        if comp_row is not None:
            _record_rail_component(comp_row, sheets, ics, caps)
    return pin_count, has_power_pin, sheets, ics, caps


def _summarize_power_net(
    net: dto.CompilationNet,
    terminal_by_id: Mapping[str, dto.CompilationTerminal],
    comp_by_inst: Mapping[str, Mapping[str, object]],
) -> dict[str, object] | None:
    net_name = net.name if isinstance(net.name, str) and net.name else net.id
    if is_non_power_signal_name(net_name):
        return None
    pin_count, has_power_pin, sheets, ics, caps = _collect_rail_members(
        net, terminal_by_id, comp_by_inst
    )
    auto_named = isinstance(net.naming, dto.NetNamingSummary) and bool(net.naming.auto_named)
    if not has_power_pin and (auto_named or not is_power_net_name(net_name)):
        return None
    sorted_caps = sorted(caps, key=designator_sort_key)
    return {
        "net": net_name,
        "pin_count": pin_count,
        "ic_count": len(ics),
        "decoupling_cap_count": len(sorted_caps),
        "decoupling_caps": sorted_caps,
        "sheets": sorted(sheets),
    }


def extract_power_rails(
    definition: dto.CompilationDefinition,
    components: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Summarize power and ground rails with pin counts, IC counts, and attached capacitors."""
    comp_by_inst = {str(row["instance_ref"]): row for row in components}
    terminal_by_id = {term.id: term for term in definition.terminals}
    rails = [
        row
        for net in definition.nets
        if (row := _summarize_power_net(net, terminal_by_id, comp_by_inst)) is not None
    ]
    rails.sort(key=lambda r: (-int(cast(int, r["pin_count"])), str(r["net"]).casefold()))
    return rails


def _parameter_set_row(
    sheet_name: str,
    obj: AltiumSchParameterSet,
    children: Sequence[AltiumSchParameter],
) -> tuple[bool, dict[str, object]]:
    child_params = {
        (p.name or "").strip(): (p.text or "").strip()
        for p in children
        if (p.name or "").strip()
    }
    is_diff = any(
        k.casefold() == "differentialpair" and v.casefold() in {"true", "1", "yes"}
        for k, v in child_params.items()
    )
    loc = getattr(obj, "location", None)
    row: dict[str, object] = {
        "sheet": sheet_name,
        "name": (getattr(obj, "name", "") or "").strip(),
        "parameters": child_params,
    }
    if loc is not None:
        row["position_mils"] = {"x": round(float(loc.x), 1), "y": round(float(loc.y), 1)}
    return is_diff, row


def _record_sheet_directive(
    idx: int,
    obj: object,
    sheet_name: str,
    children_by_owner: Mapping[int, Sequence[AltiumSchParameter]],
    parameter_sets: list[dict[str, object]],
    explicit_diff_pairs: list[dict[str, object]],
    blankets: list[dict[str, object]],
    no_erc_by_sheet: dict[str, int],
) -> None:
    if isinstance(obj, AltiumSchNoErc):
        if getattr(obj, "is_active", True):
            no_erc_by_sheet[sheet_name] += 1
    elif isinstance(obj, AltiumSchBlanket):
        blankets.append(
            {
                "sheet": sheet_name,
                "collapsed": bool(getattr(obj, "is_collapsed", False)),
                "vertex_count": len(getattr(obj, "vertices", ()) or ()),
            }
        )
    elif isinstance(obj, AltiumSchParameterSet):
        is_diff, row = _parameter_set_row(sheet_name, obj, children_by_owner.get(idx, ()))
        (explicit_diff_pairs if is_diff else parameter_sets).append(row)


def _collect_directives_from_sheet(
    path: Path,
    parameter_sets: list[dict[str, object]],
    explicit_diff_pairs: list[dict[str, object]],
    blankets: list[dict[str, object]],
    no_erc_by_sheet: dict[str, int],
) -> None:
    if not path.is_file():
        return
    try:
        doc = AltiumSchDoc(path)
    except Exception:  # noqa: BLE001
        return
    objs = list(doc.all_objects)
    children_by_owner: dict[int, list[AltiumSchParameter]] = defaultdict(list)
    for obj in objs:
        if isinstance(obj, AltiumSchParameter) and isinstance(obj.owner_index, int):
            children_by_owner[obj.owner_index].append(obj)
    for idx, obj in enumerate(objs):
        _record_sheet_directive(
            idx,
            obj,
            path.name,
            children_by_owner,
            parameter_sets,
            explicit_diff_pairs,
            blankets,
            no_erc_by_sheet,
        )


def _infer_diff_pairs(nets: Mapping[str, Mapping[str, object]]) -> list[dict[str, str]]:
    net_names = {name.casefold(): name for name in nets}
    inferred: list[dict[str, str]] = []
    seen_bases: set[str] = set()
    for name in sorted(nets, key=str.casefold):
        upper = name.upper()
        for pos_suf, neg_suf in _DIFF_PAIR_SUFFIXES:
            if upper.endswith(pos_suf) and len(name) > len(pos_suf):
                base = name[: -len(pos_suf)]
                mate = net_names.get((base + neg_suf).casefold())
                if mate and base.casefold() not in seen_bases:
                    seen_bases.add(base.casefold())
                    inferred.append({"base": base, "positive": name, "negative": mate})
                break
    return inferred


def extract_sheet_directives(
    document_paths: Sequence[str],
    nets: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """Summarize schematic directives (DiffPairs, ParameterSets, Blankets, NoERC)."""
    parameter_sets: list[dict[str, object]] = []
    explicit_diff_pairs: list[dict[str, object]] = []
    blankets: list[dict[str, object]] = []
    no_erc_by_sheet: dict[str, int] = defaultdict(int)
    for raw_path in document_paths:
        _collect_directives_from_sheet(
            Path(raw_path), parameter_sets, explicit_diff_pairs, blankets, no_erc_by_sheet
        )
    inferred_diff_pairs = _infer_diff_pairs(nets)
    return {
        "counts": {
            "explicit_diff_pair_directives": len(explicit_diff_pairs),
            "inferred_diff_pairs": len(inferred_diff_pairs),
            "parameter_sets": len(parameter_sets),
            "blankets": len(blankets),
            "no_erc_markers": sum(no_erc_by_sheet.values()),
        },
        "differential_pairs": inferred_diff_pairs,
        "explicit_diff_pair_directives": explicit_diff_pairs,
        "parameter_sets": parameter_sets,
        "blankets": blankets,
        "no_erc_by_sheet": dict(sorted(no_erc_by_sheet.items())),
    }


def _build_component_summary_map(
    components: Sequence[Mapping[str, object]],
) -> tuple[dict[str, dict[str, object]], int, int]:
    comp_map: dict[str, dict[str, object]] = {}
    fitted_count = 0
    for row in components:
        if row["fitted"]:
            fitted_count += 1
        key = str(row["designator"])
        if key in comp_map:
            key = f"{key} ({str(row['instance_ref'])[:8]})"
        entry: dict[str, object] = {
            "value": row["value"],
            "footprint": row["footprint"],
            "fitted": row["fitted"],
            "sheets": row["sheets"],
        }
        for opt in ("manufacturer", "mpn", "description"):
            if row[opt]:
                entry[opt] = row[opt]
        comp_map[key] = entry
    return comp_map, fitted_count, len(components) - fitted_count


def build_design_summary_section(
    *,
    definition: dto.CompilationDefinition,
    effective_variant: str | None,
    components: Sequence[Mapping[str, object]],
    nets: Mapping[str, Mapping[str, object]],
    sheets: Sequence[Mapping[str, object]],
    notes_payload: Mapping[str, object],
    bom_relpath: str | None,
    notes_relpath: str | None,
    boards: Sequence[Mapping[str, object]],
    erc_hints: Mapping[str, object] | None = None,
    power_rails: Sequence[Mapping[str, object]] | None = None,
    directives: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build the compact LLM-first summary for one Design definition."""
    comp_map, fitted_count, dnp_count = _build_component_summary_map(components)
    notes_counts = cast("Mapping[str, object]", notes_payload.get("counts", {}))
    summary: dict[str, object] = {
        "definition_id": definition.id,
        "variant": effective_variant,
        "available_variants": [v.name for v in definition.variants],
        "counts": {
            "sheets": len(sheets),
            "components": len(components),
            "fitted_components": fitted_count,
            "dnp_components": dnp_count,
            "nets": len(nets),
            "power_rails": len(power_rails) if power_rails is not None else 0,
            "boards": len(boards),
            "notes": notes_counts.get("notes", 0),
            "free_text": notes_counts.get("free_text", 0),
        },
        "files": {
            k: v for k, v in (("bom", bom_relpath), ("notes", notes_relpath)) if v is not None
        },
        "sheets": list(sheets),
        "boards": list(boards),
        "notes": notes_payload.get("sheets", []),
        "components": comp_map,
        "nets": dict(nets),
    }
    if power_rails is not None:
        summary["power_rails"] = list(power_rails)
    if erc_hints is not None:
        summary["erc_hints"] = dict(erc_hints)
    if directives is not None:
        summary["directives"] = dict(directives)
    return summary


def _build_system_instance_map(
    system_def: dto.CompilationDefinition,
    design_slug_by_id: Mapping[str, str],
) -> dict[str, dict[str, object]]:
    def_counts: dict[str, int] = defaultdict(int)
    for inst in system_def.instances:
        if isinstance(inst.definition_ref, str):
            def_counts[inst.definition_ref] += 1
    seen_per_def: dict[str, int] = defaultdict(int)
    inst_map: dict[str, dict[str, object]] = {}
    for inst in system_def.instances:
        def_ref = inst.definition_ref if isinstance(inst.definition_ref, str) else None
        if def_ref and def_ref in design_slug_by_id:
            base = design_slug_by_id[def_ref]
            if def_counts[def_ref] > 1:
                seen_per_def[def_ref] += 1
                label = f"{base}#{seen_per_def[def_ref]}"
            else:
                label = base
        elif isinstance(inst.component, dto.CompilationComponent) and inst.component.base.designator:
            label = inst.component.base.designator
        else:
            label = inst.id
        inst_map[inst.id] = {"id": inst.id, "name": label, "definition_ref": def_ref}
    return inst_map


def _child_net_endpoint(
    member: dto.StructuralChildNetMember,
    inst_map: Mapping[str, Mapping[str, object]],
    net_name_by_def: Mapping[str, Mapping[str, str]],
) -> str:
    inst_info = inst_map.get(member.instance_ref)
    inst_name = str(inst_info["name"]) if inst_info else member.instance_ref
    def_ref = inst_info.get("definition_ref") if inst_info else None
    child_net = (
        net_name_by_def.get(def_ref, {}).get(member.net_ref, member.net_ref)
        if isinstance(def_ref, str)
        else member.net_ref
    )
    return f"{inst_name}.{child_net}"


def _terminal_endpoint(
    term: dto.CompilationTerminal,
    inst_map: Mapping[str, Mapping[str, object]],
) -> str:
    inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
    inst_name = str(inst_map.get(inst_ref, {}).get("name", inst_ref or term.id))
    pin_obj = term.pin
    pin = (
        (pin_obj.pin_name or pin_obj.hardware_designation)
        if isinstance(pin_obj, dto.CompilationPin)
        else term.id
    )
    return f"{inst_name}.{pin}"


def _system_net_endpoint(
    member: object,
    inst_map: Mapping[str, Mapping[str, object]],
    net_name_by_def: Mapping[str, Mapping[str, str]],
    term_map: Mapping[str, dto.CompilationTerminal],
) -> str | None:
    if isinstance(member, dto.StructuralChildNetMember):
        return _child_net_endpoint(member, inst_map, net_name_by_def)
    if isinstance(member, dto.StructuralTerminalMember):
        term = term_map.get(member.terminal_ref)
        return _terminal_endpoint(term, inst_map) if term is not None else None
    return None


def build_system_connections_summary(
    system_def: dto.CompilationDefinition,
    definitions: Sequence[dto.CompilationDefinition],
    design_slug_by_id: Mapping[str, str],
) -> dict[str, object]:
    """Summarize system-level board instances and inter-board nets for a .PrjMbd."""
    net_name_by_def = {
        defn.id: {
            net.id: (net.name if isinstance(net.name, str) and net.name else net.id)
            for net in defn.nets
        }
        for defn in definitions
    }
    inst_map = _build_system_instance_map(system_def, design_slug_by_id)
    term_map = {term.id: term for term in system_def.terminals}
    system_nets: list[dict[str, object]] = []
    for net in system_def.nets:
        endpoints = sorted(
            ep
            for member in net.members
            if (ep := _system_net_endpoint(member, inst_map, net_name_by_def, term_map)) is not None
        )
        row: dict[str, object] = {"id": net.id, "members": endpoints}
        if isinstance(net.name, str) and net.name:
            row["name"] = net.name
        system_nets.append(row)
    system_nets.sort(
        key=lambda r: (
            str(r.get("name") or ""),
            tuple(cast("list[str]", r["members"])),
            str(r["id"]),
        )
    )
    return {"instances": list(inst_map.values()), "system_nets": system_nets}
