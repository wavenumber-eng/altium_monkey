"""Board-level summary and PnP CSV generation from retained PcbDoc and FabView."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
import csv
import io
from pathlib import Path
import re

from msgspec import UnsetType

from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab import FabView

from .bom_pnp_model import designator_sort_key

PCB_BOARD_SUMMARY_SCHEMA = "altium_cruncher.pcb_board_summary.a0"

PNP_COLUMNS = (
    "Designator",
    "Comment",
    "Layer",
    "Footprint",
    "Center-X(mm)",
    "Center-Y(mm)",
    "Rotation",
    "Fitted",
    "Mount",
    "Height(mm)",
    "Description",
)


def _nm_to_mm(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return round(float(value) / 1_000_000.0, 4)


def _nm_to_mil(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return round(float(value) / 25_400.0, 2)


def _unset_or_none(value: object) -> bool:
    return value is None or isinstance(value, UnsetType)


def _ring_bbox_mm(ring: object) -> tuple[float, float, float, float] | None:
    points = getattr(ring, "points", ()) or ()
    if not points:
        return None
    xs = [float(pt.x) / 1_000_000.0 for pt in points]
    ys = [float(pt.y) / 1_000_000.0 for pt in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _ring_area_mm2(ring: object) -> float:
    points = getattr(ring, "points", ()) or ()
    if len(points) < 3:
        return 0.0
    area = 0.0
    n = len(points)
    for i in range(n):
        x1 = float(points[i].x) / 1_000_000.0
        y1 = float(points[i].y) / 1_000_000.0
        x2 = float(points[(i + 1) % n].x) / 1_000_000.0
        y2 = float(points[(i + 1) % n].y) / 1_000_000.0
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def _opt_str(value: object) -> str:
    return "" if _unset_or_none(value) else str(value or "")


def _placement_designator(comp: object) -> str:
    out_des = _opt_str(getattr(comp, "output_designator", None)).strip()
    return out_des or _opt_str(getattr(comp, "designator", None))


def _placement_center_mm(
    comp: object, origin_x: float, origin_y: float
) -> tuple[float, float]:
    center = getattr(comp, "center", None)
    if not _unset_or_none(center) and center is not None:
        return (
            (float(center.x) - origin_x) / 1_000_000.0,
            (float(center.y) - origin_y) / 1_000_000.0,
        )
    placement = getattr(comp, "placement", None)
    if not _unset_or_none(placement) and placement is not None:
        return (
            (float(placement.tx) - origin_x) / 1_000_000.0,
            (float(placement.ty) - origin_y) / 1_000_000.0,
        )
    return 0.0, 0.0


def encode_pnp_csv(view: FabView) -> bytes:
    """Encode variant-resolved PnP CSV directly from FabView placements (board-origin mm)."""
    board = view.board()
    origin_x = float(board.origin.x) if not _unset_or_none(board.origin) else 0.0
    origin_y = float(board.origin.y) if not _unset_or_none(board.origin) else 0.0
    placements = sorted(
        view.placements(),
        key=lambda c: (designator_sort_key(str(c.designator or "")), str(c.id or "")),
    )

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(PNP_COLUMNS)
    for comp in placements:
        cx, cy = _placement_center_mm(comp, origin_x, origin_y)
        rot = float(comp.rotation) / 1000.0 if not _unset_or_none(comp.rotation) else 0.0
        height_mm = _nm_to_mm(comp.height)
        writer.writerow(
            [
                _placement_designator(comp),
                _opt_str(comp.comment),
                _opt_str(comp.side),
                _opt_str(comp.footprint),
                f"{cx:.4f}",
                f"{cy:.4f}",
                f"{rot:.2f}",
                "Yes" if bool(comp.fitted) else "No",
                _opt_str(comp.mount),
                f"{height_mm:.3f}" if height_mm is not None else "",
                _opt_str(comp.description),
            ]
        )
    return buf.getvalue().encode("utf-8")


def _stackup_layer_entry(row: object) -> dict[str, object]:
    layer_key = getattr(row, "layer_key", None)
    entry: dict[str, object] = {
        "name": str(getattr(row, "name", "")),
        "layer_key": str(layer_key) if isinstance(layer_key, str) else None,
        "kind": str(getattr(row, "kind", "")),
        "thickness_mm": _nm_to_mm(getattr(row, "thickness", None)),
        "thickness_mil": _nm_to_mil(getattr(row, "thickness", None)),
    }
    cw = getattr(row, "copper_weight", None)
    if isinstance(cw, (int, float)):
        entry["copper_weight_oz"] = round(float(cw), 3)
    mat = getattr(row, "material", None)
    if isinstance(mat, str) and mat.strip():
        entry["material"] = mat.strip()
    d = getattr(row, "dielectric", None)
    if d is not None and not isinstance(d, UnsetType):
        entry["dielectric_type"] = str(d.type)
        if isinstance(d.constant, (int, float)):
            entry["dk"] = round(float(d.constant), 3)
        if isinstance(d.loss_tangent, (int, float)):
            entry["df"] = round(float(d.loss_tangent), 5)
    return entry


def _stackup_summary(view: FabView) -> dict[str, object]:
    stackup = view.stackup()
    if stackup is None or isinstance(stackup, UnsetType):
        return {"total_thickness_mm": None, "copper_layer_count": 0, "layers": []}
    rows_out = [_stackup_layer_entry(row) for row in stackup.rows]
    copper_count = sum(1 for row in rows_out if row["kind"] == "copper")
    substacks = stackup.substacks
    substacks_out = (
        [
            {
                "name": str(sub.name),
                "form": str(sub.form),
                "primary": bool(sub.primary),
                "thickness_mm": _nm_to_mm(sub.thickness),
                "layer_count": len(sub.rows),
            }
            for sub in substacks
        ]
        if substacks is not None and not isinstance(substacks, UnsetType)
        else []
    )
    return {
        "total_thickness_mm": _nm_to_mm(stackup.thickness),
        "total_thickness_mil": _nm_to_mil(stackup.thickness),
        "copper_layer_count": copper_count,
        "substacks": substacks_out,
        "layers": rows_out,
    }


def _hole_summary_key(
    hole: object, pair_span_by_id: Mapping[int, str]
) -> tuple[float | None, str, bool, str, str]:
    drill = getattr(hole, "drill", None)
    has_drill = drill is not None and not isinstance(drill, UnsetType)
    form = str(drill.form) if has_drill else "round"
    diam_mm = _nm_to_mm(drill.tool) if has_drill else None
    role_val = getattr(hole, "role", None)
    role = str(role_val) if not _unset_or_none(role_val) else "unknown"
    pair_id = int(getattr(hole, "drill_pair", 0))
    span = pair_span_by_id.get(pair_id, str(pair_id))
    return (diam_mm, form, bool(getattr(hole, "plated", False)), role, span)


def _drills_summary(view: FabView) -> dict[str, object]:
    pairs_out: list[dict[str, object]] = []
    pair_span_by_id: dict[int, str] = {}
    for pair in view.drill_pairs():
        pair_span_by_id[int(pair.id)] = " - ".join(str(k) for k in pair.span_keys)
        pairs_out.append(
            {
                "id": int(pair.id),
                "kind": str(pair.kind),
                "span_keys": list(pair.span_keys),
                "span_names": list(pair.span),
            }
        )

    holes = list(view.holes())
    keys = [_hole_summary_key(hole, pair_span_by_id) for hole in holes]
    grouped = Counter(keys)
    positive_diams = [k[0] for k in keys if k[0] is not None and k[0] > 0]
    min_drill_mm = min(positive_diams) if positive_diams else None
    plated_count = sum(1 for k in keys if k[2])
    slot_count = sum(1 for k in keys if k[1] == "slot")
    tools_out = [
        {
            "diameter_mm": diam_mm,
            "diameter_mil": round(diam_mm / 0.0254, 2) if diam_mm is not None else None,
            "form": form,
            "plated": plated,
            "role": role,
            "span": span,
            "count": count,
        }
        for (diam_mm, form, plated, role, span), count in sorted(
            grouped.items(),
            key=lambda kv: (kv[0][0] or 0.0, kv[0][1], not kv[0][2], kv[0][3], kv[0][4]),
        )
    ]
    return {
        "total_holes": len(holes),
        "plated_count": plated_count,
        "npth_count": len(holes) - plated_count,
        "slot_count": slot_count,
        "min_drill_mm": min_drill_mm,
        "min_drill_mil": round(min_drill_mm / 0.0254, 2) if min_drill_mm is not None else None,
        "drill_pairs": pairs_out,
        "tools": tools_out,
    }


def _plane_nets_by_layer(pcbdoc: AltiumPcbDoc) -> dict[str, list[str]]:
    plane_nets: dict[str, list[str]] = defaultdict(list)
    plane_map = getattr(getattr(pcbdoc, "board", None), "plane_net_names_by_index", None)
    if isinstance(plane_map, Mapping):
        for plane_idx, net_name in plane_map.items():
            if net_name and str(net_name).strip():
                plane_nets[f"PLANE{int(plane_idx)}"].append(str(net_name).strip())
    return plane_nets


def _polygon_summary_row(
    poly: object,
    net_name_by_index: Mapping[int, str],
) -> tuple[str, dict[str, object]]:
    layer_obj = getattr(poly, "layer", None)
    to_json_name = getattr(layer_obj, "to_json_name", None)
    layer_token = (
        str(to_json_name()) if callable(to_json_name) else str(layer_obj or "")
    ).upper()
    net_val = getattr(poly, "net", None)
    if isinstance(net_val, int):
        net_name = net_name_by_index.get(net_val, "")
    else:
        net_name = str(net_val or "").strip()
    row: dict[str, object] = {
        "name": _clean_optional_str(getattr(poly, "name", None)),
        "net": net_name or None,
        "kind": _clean_optional_str(getattr(poly, "polygon_type", None)),
        "shelved": bool(getattr(poly, "shelved", False)),
    }
    return layer_token, row


def _clean_optional_str(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _polygons_by_layer(pcbdoc: AltiumPcbDoc) -> dict[str, list[dict[str, object]]]:
    net_name_by_index = {
        idx: name
        for idx, net in enumerate(getattr(pcbdoc, "nets", ()) or ())
        if (name := _clean_optional_str(getattr(net, "name", None)))
    }
    polygons_by_layer: dict[str, list[dict[str, object]]] = defaultdict(list)
    for poly in getattr(pcbdoc, "polygons", ()) or ():
        layer_token, row = _polygon_summary_row(poly, net_name_by_index)
        polygons_by_layer[layer_token].append(row)
    return polygons_by_layer


def _copper_and_planes_summary(pcbdoc: AltiumPcbDoc, view: FabView) -> list[dict[str, object]]:
    plane_nets_by_layer_key = _plane_nets_by_layer(pcbdoc)
    polygons_by_layer = _polygons_by_layer(pcbdoc)
    layers_out: list[dict[str, object]] = []
    for row in view.layers():
        if row.role != "conductor":
            continue
        key = str(row.key)
        entry: dict[str, object] = {
            "layer_key": key,
            "name": str(row.name),
            "copper_index": int(row.copper_index) if isinstance(row.copper_index, int) else None,
            "side": str(row.side) if not _unset_or_none(row.side) else None,
        }
        plane_nets = sorted(set(plane_nets_by_layer_key.get(key.upper(), ())))
        if plane_nets:
            entry["plane_nets"] = plane_nets
        polys = polygons_by_layer.get(key.upper(), [])
        if polys:
            entry["polygons"] = polys
        layers_out.append(entry)
    return layers_out


_BUS_CONTAINER_RE = re.compile(r"^(.+?)\[(\d+)\s*(?:\.\.|:)\s*(\d+)\]$")


def _bus_member_exists_on_pcb(net_name: str, pcb_nets_folded: set[str]) -> bool:
    match = _BUS_CONTAINER_RE.match(net_name)
    if match is None:
        return False
    prefix = match.group(1).strip().casefold()
    lo, hi = int(match.group(2)), int(match.group(3))
    start, end = (lo, hi) if lo <= hi else (hi, lo)
    if end - start > 512:
        return False
    for idx in range(start, end + 1):
        if (
            f"{prefix}{idx}" in pcb_nets_folded
            or f"{prefix}_{idx}" in pcb_nets_folded
            or f"{prefix}[{idx}]" in pcb_nets_folded
        ):
            return True
    return False


def _is_unexpanded_bus_or_harness_container(
    net_name: str,
    net_info: object,
    pcb_nets_folded: set[str],
) -> bool:
    """Return True for schematic bus/harness containers whose expanded members live on PCB."""
    pin_count = (
        int(net_info.get("pin_count", 0))
        if isinstance(net_info, Mapping)
        else 0
    )
    if _BUS_CONTAINER_RE.match(net_name):
        if pin_count == 0 or _bus_member_exists_on_pcb(net_name, pcb_nets_folded):
            return True
    dotted_prefix = f"{net_name.casefold()}."
    if any(pcb_net.startswith(dotted_prefix) for pcb_net in pcb_nets_folded):
        return True
    return False


def _filter_schematic_only_nets(
    sch_nets: set[str],
    pcb_nets: set[str],
    schematic_nets: Mapping[str, object] | None,
) -> list[str]:
    pcb_nets_folded = {n.casefold() for n in pcb_nets}
    net_map = schematic_nets or {}
    return sorted(
        name
        for name in (sch_nets - pcb_nets)
        if not _is_unexpanded_bus_or_harness_container(
            name, net_map.get(name), pcb_nets_folded
        )
    )


def _board_geometry_summary(view: FabView) -> dict[str, object]:
    board = view.board()
    origin_x = (_nm_to_mm(board.origin.x) if not _unset_or_none(board.origin) else 0.0) or 0.0
    origin_y = (_nm_to_mm(board.origin.y) if not _unset_or_none(board.origin) else 0.0) or 0.0
    geometry: dict[str, object] = {
        "origin_mm": [round(origin_x, 4), round(origin_y, 4)],
        "width_mm": None,
        "height_mm": None,
        "area_mm2": None,
        "outline_bbox_board_mm": None,
        "cutout_count": 0,
    }
    profile = view.profile()
    if _unset_or_none(profile) or profile is None:
        return geometry
    bbox = _ring_bbox_mm(profile.outer)
    if bbox is None:
        return geometry
    min_x, min_y, max_x, max_y = bbox
    cutouts = list(getattr(profile, "cutouts", ()) or ())
    area = _ring_area_mm2(profile.outer) - sum(_ring_area_mm2(c) for c in cutouts)
    geometry.update(
        {
            "width_mm": round(max_x - min_x, 4),
            "height_mm": round(max_y - min_y, 4),
            "area_mm2": round(max(0.0, area), 2),
            "outline_bbox_board_mm": [
                round(min_x - origin_x, 4) + 0.0,
                round(min_y - origin_y, 4) + 0.0,
                round(max_x - origin_x, 4) + 0.0,
                round(max_y - origin_y, 4) + 0.0,
            ],
            "cutout_count": len(cutouts),
        }
    )
    return geometry


def _placements_summary(placements: Sequence[object]) -> dict[str, int]:
    fitted_count = sum(1 for c in placements if bool(getattr(c, "fitted", False)))
    smd_count = sum(1 for c in placements if str(getattr(c, "mount", "") or "").lower() == "smd")
    th_count = sum(
        1
        for c in placements
        if str(getattr(c, "mount", "") or "").lower() in {"through_hole", "th", "tht"}
    )
    return {
        "total": len(placements),
        "top": sum(1 for c in placements if str(getattr(c, "side", "") or "").lower() == "top"),
        "bottom": sum(1 for c in placements if str(getattr(c, "side", "") or "").lower() == "bottom"),
        "fitted": fitted_count,
        "dnp": len(placements) - fitted_count,
        "smd": smd_count,
        "through_hole": th_count,
        "other": len(placements) - smd_count - th_count,
    }


def _reconciliation_summary(
    pcbdoc: AltiumPcbDoc,
    placements: Sequence[object],
    schematic_components: Sequence[Mapping[str, object]],
    schematic_nets: Mapping[str, object] | None,
) -> dict[str, object]:
    pcb_designators = {d for c in placements if (d := _placement_designator(c).strip())}
    sch_designators = {d for c in schematic_components if (d := str(c.get("designator") or "").strip())}
    pcb_nets = {
        name
        for n in (getattr(pcbdoc, "nets", ()) or ())
        if (name := str(getattr(n, "name", "") or "").strip())
    }
    sch_nets = {name for k in (schematic_nets or ()) if (name := str(k).strip())}
    return {
        "schematic_component_count": len(sch_designators),
        "pcb_component_count": len(pcb_designators),
        "schematic_only_designators": sorted(sch_designators - pcb_designators, key=designator_sort_key),
        "pcb_only_designators": sorted(pcb_designators - sch_designators, key=designator_sort_key),
        "schematic_net_count": len(sch_nets),
        "pcb_net_count": len(pcb_nets),
        "schematic_only_nets": _filter_schematic_only_nets(sch_nets, pcb_nets, schematic_nets),
        "pcb_only_nets": sorted(pcb_nets - sch_nets),
    }


def build_board_summary(
    *,
    pcbdoc: AltiumPcbDoc,
    view: FabView,
    document_path: str,
    schematic_components: Sequence[Mapping[str, object]] = (),
    schematic_nets: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build compact (<10 KB) board_summary.json with stackup, geometry, drills, planes, and diff."""
    placements = list(view.placements())
    return {
        "schema": PCB_BOARD_SUMMARY_SCHEMA,
        "board": str(view.board().name or Path(document_path).stem),
        "source_file": Path(document_path).name,
        "geometry": _board_geometry_summary(view),
        "stackup": _stackup_summary(view),
        "drills": _drills_summary(view),
        "copper_layers": _copper_and_planes_summary(pcbdoc, view),
        "placements": _placements_summary(placements),
        "reconciliation": _reconciliation_summary(
            pcbdoc, placements, schematic_components, schematic_nets
        ),
    }
