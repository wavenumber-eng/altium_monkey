"""LLM-first summary, consolidated notes, and clean BOM for design-review bundles."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
import csv
import io
from pathlib import Path
import re
from typing import Any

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


def _resolve_variant_overrides(
    definition: dto.CompilationDefinition,
    variant_name: str | None,
) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Return (effective_variant_name, {instance_ref: override_dict})."""
    selected: str | None = variant_name
    if not selected and isinstance(definition.selected_variant, str):
        selected = definition.selected_variant or None
    if not selected:
        return None, {}
    for variant in definition.variants:
        if variant.name.casefold() == selected.casefold():
            overrides: dict[str, dict[str, Any]] = {}
            for ov in variant.changes:
                row: dict[str, Any] = {}
                if isinstance(ov.fitted, bool):
                    row["fitted"] = ov.fitted
                if isinstance(ov.value, str) and ov.value:
                    row["value"] = ov.value
                if isinstance(ov.footprint, str) and ov.footprint:
                    row["footprint"] = ov.footprint
                if isinstance(ov.parameters, Mapping) and ov.parameters:
                    row["parameters"] = dict(ov.parameters)
                overrides[ov.instance_ref] = row
            return variant.name, overrides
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
) -> tuple[str | None, list[dict[str, Any]]]:
    """Extract clean, variant-resolved component rows sorted by designator."""
    effective_variant, overrides = _resolve_variant_overrides(definition, variant)
    sheets_by_inst = _component_sheets(definition)
    rows: list[dict[str, Any]] = []
    for inst in definition.instances:
        comp = inst.component
        if not isinstance(comp, dto.CompilationComponent):
            continue
        base = comp.base
        ov = overrides.get(inst.id, {})
        params = dict(base.parameters)
        if "parameters" in ov:
            params.update(ov["parameters"])
        designator = base.designator.strip() or inst.id
        value = str(ov.get("value", base.value) or "").strip()
        footprint = str(ov.get("footprint", base.footprint) or "").strip()
        description = str(ov.get("description", base.description) or "").strip()
        fitted = bool(ov.get("fitted", base.fitted))
        manufacturer = _lookup_alias(params, "manufacturer")
        mpn = _lookup_alias(params, "mpn")
        supplier = _lookup_alias(params, "supplier")
        spn = _lookup_alias(params, "supplier_part")
        rows.append(
            {
                "instance_ref": inst.id,
                "designator": designator,
                "value": value,
                "footprint": footprint,
                "manufacturer": manufacturer,
                "mpn": mpn,
                "supplier": supplier,
                "spn": spn,
                "description": description,
                "sheets": sheets_by_inst.get(inst.id, []),
                "fitted": fitted,
            }
        )
    rows.sort(key=lambda r: (designator_sort_key(r["designator"]), r["instance_ref"]))
    return effective_variant, rows


def encode_bom_csv(components: Sequence[Mapping[str, Any]]) -> bytes:
    """Encode variant-resolved flat BOM CSV (UTF-8, naturally sorted by designator)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(BOM_COLUMNS)
    for row in components:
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
                ", ".join(row.get("sheets", ())),
                "No" if row["fitted"] else "Yes",
            ]
        )
    return buf.getvalue().encode("utf-8")


def extract_design_nets(
    definition: dto.CompilationDefinition,
    components: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Build compact human-readable netlist: net_name -> {auto_named, sheets, pins}."""
    designator_by_inst = {
        row["instance_ref"]: row["designator"] for row in components
    }
    sheets_by_inst = {
        row["instance_ref"]: row.get("sheets", []) for row in components
    }
    terminal_by_id = {term.id: term for term in definition.terminals}

    nets_out: dict[str, dict[str, Any]] = {}
    for net in sorted(
        definition.nets,
        key=lambda n: ((n.name if isinstance(n.name, str) else n.id).casefold(), n.id),
    ):
        net_name = net.name if isinstance(net.name, str) and net.name else net.id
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
            pin = term.pin
            pin_num = (
                pin.hardware_designation.strip()
                if isinstance(pin, dto.CompilationPin) and pin.hardware_designation
                else ""
            )
            pin_name = (
                pin.pin_name.strip()
                if isinstance(pin, dto.CompilationPin) and pin.pin_name
                else ""
            )
            if pin_num and pin_name and pin_name != pin_num:
                label = f"{des}.{pin_num}({pin_name})"
            elif pin_num:
                label = f"{des}.{pin_num}"
            elif pin_name:
                label = f"{des}.{pin_name}"
            else:
                label = des
            pins.append(label)
        pins.sort(key=lambda s: designator_sort_key(s.split(".", 1)[0]))
        auto_named = bool(
            isinstance(net.naming, dto.NetNamingSummary) and net.naming.auto_named
        )
        key = net_name
        if key in nets_out:
            key = f"{net_name} ({net.id[:8]})"
        nets_out[key] = {
            "auto_named": auto_named,
            "sheets": sorted(sheets),
            "pin_count": len(pins),
            "pins": pins,
        }
    return nets_out


def collect_sheet_notes(
    document_path: str,
    records: Sequence[SchematicTextRecord],
) -> list[dict[str, Any]]:
    """Collect non-empty authored notes and free text for one schematic sheet."""
    sheet_name = Path(document_path).name
    items: list[dict[str, Any]] = []
    for record in records:
        if record.owner_index not in (None, 0):
            continue
        text = (record.text or "").strip()
        if not text:
            continue
        kind = "note" if record.kind in {"note", "text_frame"} else "free_text"
        x, y = record.position_mils
        entry: dict[str, Any] = {
            "sheet": sheet_name,
            "kind": kind,
            "uid": (record.unique_id or "").strip(),
            "text": text,
            "position_mils": {
                "x": round(float(x), 1),
                "y": round(float(y), 1),
            },
        }
        if record.corner_mils is not None:
            cx, cy = record.corner_mils
            entry["_corner_mils"] = [round(float(cx), 1), round(float(cy), 1)]
        if record.author:
            entry["author"] = record.author
        items.append(entry)
    return items


def build_consolidated_notes_payload(
    *,
    source_input: str,
    notes_by_sheet: Mapping[str, Sequence[Mapping[str, Any]]],
    note_enrichment: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build single consolidated notes.json grouped by real .SchDoc filename."""
    enrichment = note_enrichment or {}
    sheets_out: list[dict[str, Any]] = []
    total_notes = 0
    total_free_text = 0
    for sheet_name, raw_items in notes_by_sheet.items():
        if not raw_items:
            continue
        notes_list: list[dict[str, Any]] = []
        free_list: list[dict[str, Any]] = []
        for item in raw_items:
            enriched = dict(item)
            enriched.pop("sheet", None)
            enriched.pop("_corner_mils", None)
            uid = str(enriched.get("uid") or "")
            extra = enrichment.get(uid)
            if extra:
                enriched.update(extra)
            if enriched.get("kind") == "note":
                notes_list.append(enriched)
            else:
                free_list.append(enriched)
        if not notes_list and not free_list:
            continue
        total_notes += len(notes_list)
        total_free_text += len(free_list)
        sheet_row: dict[str, Any] = {"sheet": sheet_name}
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


def extract_design_erc_hints(
    definition: dto.CompilationDefinition,
    components: Sequence[Mapping[str, Any]],
    *,
    mated_net_ids: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Derive lightweight electrical review hints (single-pin nets, unconnected pins, driver checks)."""
    comp_by_inst = {row["instance_ref"]: row for row in components}
    terminal_by_id = {term.id: term for term in definition.terminals}
    terminal_nets: dict[str, list[str]] = defaultdict(list)
    mated_ids = mated_net_ids or frozenset()

    single_pin_nets: list[dict[str, Any]] = []
    mated_single_pin_nets: list[dict[str, Any]] = []
    multi_output_nets: list[dict[str, Any]] = []
    undriven_input_nets: list[dict[str, Any]] = []

    for net in sorted(
        definition.nets,
        key=lambda n: ((n.name if isinstance(n.name, str) else n.id).casefold(), n.id),
    ):
        net_name = net.name if isinstance(net.name, str) and net.name else net.id
        auto_named = bool(
            isinstance(net.naming, dto.NetNamingSummary) and net.naming.auto_named
        )
        member_pins: list[tuple[str, str, bool]] = []
        for member in net.members:
            if not isinstance(member, dto.StructuralTerminalMember):
                continue
            term = terminal_by_id.get(member.terminal_ref)
            if term is None:
                continue
            terminal_nets[term.id].append(net_name)
            inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
            comp_row = comp_by_inst.get(inst_ref)
            fitted = bool(comp_row["fitted"]) if comp_row is not None else True
            des = str(comp_row["designator"]) if comp_row is not None else (inst_ref or term.id)
            pin = term.pin
            pin_num = (
                pin.hardware_designation.strip()
                if isinstance(pin, dto.CompilationPin) and pin.hardware_designation
                else ""
            )
            pin_name = (
                pin.pin_name.strip()
                if isinstance(pin, dto.CompilationPin) and pin.pin_name
                else ""
            )
            etype = (
                pin.electrical_type.strip()
                if isinstance(pin, dto.CompilationPin)
                and isinstance(pin.electrical_type, str)
                and pin.electrical_type.strip()
                else "Unspecified"
            )
            if pin_num and pin_name and pin_name != pin_num:
                label = f"{des}.{pin_num}({pin_name})"
            elif pin_num:
                label = f"{des}.{pin_num}"
            elif pin_name:
                label = f"{des}.{pin_name}"
            else:
                label = des
            member_pins.append((label, etype, fitted))

        fitted_pins = [(lbl, et) for lbl, et, fit in member_pins if fit]
        if len(fitted_pins) == 1 and not auto_named:
            row = {
                "net": net_name,
                "pin": fitted_pins[0][0],
                "electrical_type": fitted_pins[0][1],
            }
            if net.id in mated_ids:
                row["mated_cross_board"] = True
                mated_single_pin_nets.append(row)
            else:
                single_pin_nets.append(row)
        if len(fitted_pins) >= 2:
            outputs = [lbl for lbl, et in fitted_pins if et.casefold() == "output"]
            if len(outputs) >= 2:
                multi_output_nets.append({"net": net_name, "outputs": outputs})
            etypes_low = {et.casefold() for _, et in fitted_pins}
            if (
                "input" in etypes_low
                and not (
                    etypes_low
                    & {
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
                and not is_power_net_name(net_name)
            ):
                undriven_input_nets.append(
                    {
                        "net": net_name,
                        "inputs": [lbl for lbl, _ in fitted_pins],
                    }
                )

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
        pin = term.pin
        pin_num = (
            pin.hardware_designation.strip()
            if isinstance(pin, dto.CompilationPin) and pin.hardware_designation
            else ""
        )
        pin_name = (
            pin.pin_name.strip()
            if isinstance(pin, dto.CompilationPin) and pin.pin_name
            else ""
        )
        if pin_name and _NC_PIN_NAME_RE.match(pin_name):
            continue
        label = f"{pin_num}({pin_name})" if pin_num and pin_name and pin_name != pin_num else (pin_num or pin_name or term.id)
        unconnected_by_comp[des].append(label)

    unconnected_pins = [
        {"designator": des, "pins": sorted(pins)}
        for des, pins in sorted(
            unconnected_by_comp.items(), key=lambda kv: designator_sort_key(kv[0])
        )
    ]

    compiler_issues: list[dict[str, Any]] = []
    for issue_list in (
        definition.issues,
        definition.schematic.issues
        if isinstance(definition.schematic, dto.CompilationSchematic)
        else (),
    ):
        for issue in issue_list or ():
            row: dict[str, Any] = {}
            for attr in ("severity", "code", "message", "summary"):
                val = getattr(issue, attr, None)
                if isinstance(val, str) and val:
                    row[attr] = val
            if row:
                compiler_issues.append(row)

    counts: dict[str, int] = {
        "single_pin_nets": len(single_pin_nets),
        "unconnected_pin_components": len(unconnected_pins),
        "multi_output_nets": len(multi_output_nets),
        "undriven_input_nets": len(undriven_input_nets),
        "compiler_issues": len(compiler_issues),
    }
    result: dict[str, Any] = {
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


def extract_power_rails(
    definition: dto.CompilationDefinition,
    components: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Summarize power and ground rails with pin counts, IC counts, and attached capacitors."""
    comp_by_inst = {row["instance_ref"]: row for row in components}
    terminal_by_id = {term.id: term for term in definition.terminals}
    rails: list[dict[str, Any]] = []

    for net in definition.nets:
        net_name = net.name if isinstance(net.name, str) and net.name else net.id
        auto_named = bool(
            isinstance(net.naming, dto.NetNamingSummary) and net.naming.auto_named
        )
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
            if (
                isinstance(term.pin, dto.CompilationPin)
                and isinstance(term.pin.electrical_type, str)
                and term.pin.electrical_type.strip().casefold() == "power"
            ):
                has_power_pin = True
            inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
            comp_row = comp_by_inst.get(inst_ref)
            if comp_row is not None:
                sheets.update(comp_row.get("sheets", ()))
                if comp_row["fitted"]:
                    des = str(comp_row["designator"])
                    pref = _designator_prefix(des)
                    if pref in {"U", "IC"}:
                        ics.add(des)
                    elif pref in {"C", "CP", "CT", "CE"}:
                        caps.add(des)

        if is_non_power_signal_name(net_name):
            continue
        if not has_power_pin and (auto_named or not is_power_net_name(net_name)):
            continue
        sorted_caps = sorted(caps, key=designator_sort_key)
        rails.append(
            {
                "net": net_name,
                "pin_count": pin_count,
                "ic_count": len(ics),
                "decoupling_cap_count": len(sorted_caps),
                "decoupling_caps": sorted_caps,
                "sheets": sorted(sheets),
            }
        )

    rails.sort(key=lambda r: (-int(r["pin_count"]), str(r["net"]).casefold()))
    return rails


def extract_sheet_directives(
    document_paths: Sequence[str],
    nets: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Summarize schematic directives (DiffPairs, ParameterSets, Blankets, NoERC)."""
    parameter_sets: list[dict[str, Any]] = []
    explicit_diff_pairs: list[dict[str, Any]] = []
    blankets: list[dict[str, Any]] = []
    no_erc_by_sheet: dict[str, int] = defaultdict(int)

    for raw_path in document_paths:
        path = Path(raw_path)
        if not path.is_file():
            continue
        try:
            doc = AltiumSchDoc(path)
        except Exception:  # noqa: BLE001
            continue
        sheet_name = path.name
        objs = list(doc.all_objects)
        children_by_owner: dict[int, list[AltiumSchParameter]] = defaultdict(list)
        for obj in objs:
            if isinstance(obj, AltiumSchParameter) and isinstance(obj.owner_index, int):
                children_by_owner[obj.owner_index].append(obj)

        for idx, obj in enumerate(objs):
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
                child_params = {
                    (p.name or "").strip(): (p.text or "").strip()
                    for p in children_by_owner.get(idx, ())
                    if (p.name or "").strip()
                }
                is_diff = any(
                    k.casefold() == "differentialpair"
                    and v.casefold() in {"true", "1", "yes"}
                    for k, v in child_params.items()
                )
                loc = getattr(obj, "location", None)
                pos = (
                    {"x": round(float(loc.x), 1), "y": round(float(loc.y), 1)}
                    if loc is not None
                    else None
                )
                row: dict[str, Any] = {
                    "sheet": sheet_name,
                    "name": (getattr(obj, "name", "") or "").strip(),
                    "parameters": child_params,
                }
                if pos is not None:
                    row["position_mils"] = pos
                if is_diff:
                    explicit_diff_pairs.append(row)
                else:
                    parameter_sets.append(row)

    # Also infer differential pairs from named nets (*_P/*_N, *_DP/*_DN, *+/*-).
    net_names = {name.casefold(): name for name in nets}
    inferred_diff_pairs: list[dict[str, str]] = []
    seen_bases: set[str] = set()
    for name in sorted(nets, key=str.casefold):
        upper = name.upper()
        for pos_suf, neg_suf in _DIFF_PAIR_SUFFIXES:
            if upper.endswith(pos_suf) and len(name) > len(pos_suf):
                base = name[: -len(pos_suf)]
                mate = net_names.get((base + neg_suf).casefold())
                if mate and base.casefold() not in seen_bases:
                    seen_bases.add(base.casefold())
                    inferred_diff_pairs.append(
                        {"base": base, "positive": name, "negative": mate}
                    )
                break

    total_no_erc = sum(no_erc_by_sheet.values())
    return {
        "counts": {
            "explicit_diff_pair_directives": len(explicit_diff_pairs),
            "inferred_diff_pairs": len(inferred_diff_pairs),
            "parameter_sets": len(parameter_sets),
            "blankets": len(blankets),
            "no_erc_markers": total_no_erc,
        },
        "differential_pairs": inferred_diff_pairs,
        "explicit_diff_pair_directives": explicit_diff_pairs,
        "parameter_sets": parameter_sets,
        "blankets": blankets,
        "no_erc_by_sheet": dict(sorted(no_erc_by_sheet.items())),
    }


def build_design_summary_section(
    *,
    definition: dto.CompilationDefinition,
    effective_variant: str | None,
    components: Sequence[Mapping[str, Any]],
    nets: Mapping[str, Mapping[str, Any]],
    sheets: Sequence[Mapping[str, Any]],
    notes_payload: Mapping[str, Any],
    bom_relpath: str | None,
    notes_relpath: str | None,
    boards: Sequence[Mapping[str, Any]],
    erc_hints: Mapping[str, Any] | None = None,
    power_rails: Sequence[Mapping[str, Any]] | None = None,
    directives: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the compact LLM-first summary for one Design definition."""
    comp_map: dict[str, dict[str, Any]] = {}
    fitted_count = 0
    dnp_count = 0
    for row in components:
        if row["fitted"]:
            fitted_count += 1
        else:
            dnp_count += 1
        key = row["designator"]
        if key in comp_map:
            key = f"{key} ({row['instance_ref'][:8]})"
        entry: dict[str, Any] = {
            "value": row["value"],
            "footprint": row["footprint"],
            "fitted": row["fitted"],
            "sheets": row["sheets"],
        }
        if row["manufacturer"]:
            entry["manufacturer"] = row["manufacturer"]
        if row["mpn"]:
            entry["mpn"] = row["mpn"]
        if row["description"]:
            entry["description"] = row["description"]
        comp_map[key] = entry

    summary: dict[str, Any] = {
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
            "notes": notes_payload.get("counts", {}).get("notes", 0),
            "free_text": notes_payload.get("counts", {}).get("free_text", 0),
        },
        "files": {
            k: v
            for k, v in (
                ("bom", bom_relpath),
                ("notes", notes_relpath),
            )
            if v is not None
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


def build_system_connections_summary(
    system_def: dto.CompilationDefinition,
    definitions: Sequence[dto.CompilationDefinition],
    design_slug_by_id: Mapping[str, str],
) -> dict[str, Any]:
    """Summarize system-level board instances and inter-board nets for a .PrjMbd."""
    net_name_by_def: dict[str, dict[str, str]] = {}
    for defn in definitions:
        net_name_by_def[defn.id] = {
            net.id: (net.name if isinstance(net.name, str) and net.name else net.id)
            for net in defn.nets
        }

    # Count occurrences per child definition so repeated board instances get clear #1/#2 labels.
    def_counts: dict[str, int] = defaultdict(int)
    for inst in system_def.instances:
        if isinstance(inst.definition_ref, str):
            def_counts[inst.definition_ref] += 1

    seen_per_def: dict[str, int] = defaultdict(int)
    inst_map: dict[str, dict[str, Any]] = {}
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
        inst_map[inst.id] = {
            "id": inst.id,
            "name": label,
            "definition_ref": def_ref,
        }

    term_map = {term.id: term for term in system_def.terminals}
    system_nets: list[dict[str, Any]] = []
    for net in system_def.nets:
        net_name = net.name if isinstance(net.name, str) and net.name else None
        endpoints: list[str] = []
        for member in net.members:
            if isinstance(member, dto.StructuralChildNetMember):
                inst_info = inst_map.get(member.instance_ref)
                inst_name = inst_info["name"] if inst_info else member.instance_ref
                def_ref = inst_info.get("definition_ref") if inst_info else None
                child_net = (
                    net_name_by_def.get(def_ref, {}).get(member.net_ref, member.net_ref)
                    if isinstance(def_ref, str)
                    else member.net_ref
                )
                endpoints.append(f"{inst_name}.{child_net}")
            elif isinstance(member, dto.StructuralTerminalMember):
                term = term_map.get(member.terminal_ref)
                if term is None:
                    continue
                inst_ref = term.instance_ref if isinstance(term.instance_ref, str) else ""
                inst_name = inst_map.get(inst_ref, {}).get("name", inst_ref or term.id)
                pin_obj = term.pin
                pin = (
                    (pin_obj.pin_name or pin_obj.hardware_designation)
                    if isinstance(pin_obj, dto.CompilationPin)
                    else term.id
                )
                endpoints.append(f"{inst_name}.{pin}")
        endpoints.sort()
        row: dict[str, Any] = {"id": net.id, "members": endpoints}
        if net_name:
            row["name"] = net_name
        system_nets.append(row)
    system_nets.sort(key=lambda r: (str(r.get("name") or ""), tuple(r["members"]), r["id"]))
    return {
        "instances": list(inst_map.values()),
        "system_nets": system_nets,
    }
