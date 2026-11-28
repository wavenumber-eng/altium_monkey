"""Board-level summary and PnP CSV generation from retained PcbDoc and FabView."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
import csv
import io
from pathlib import Path
import re
from typing import Any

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


def encode_pnp_csv(view: FabView) -> bytes:
    """Encode variant-resolved PnP CSV directly from FabView placements (board-origin mm)."""
    board = view.board()
    origin_x = float(board.origin.x) if not _unset_or_none(board.origin) else 0.0
    origin_y = float(board.origin.y) if not _unset_or_none(board.origin) else 0.0

    placements = list(view.placements())
    placements.sort(key=lambda c: (designator_sort_key(str(c.designator or "")), str(c.id or "")))

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(PNP_COLUMNS)
    for comp in placements:
        designator = (
            str(comp.output_designator)
            if not _unset_or_none(comp.output_designator) and str(comp.output_designator).strip()
            else str(comp.designator or "")
        )
        center = comp.center if not _unset_or_none(comp.center) else None
        if center is not None:
            cx = (float(center.x) - origin_x) / 1_000_000.0
            cy = (float(center.y) - origin_y) / 1_000_000.0
        elif not _unset_or_none(comp.placement):
            cx = (float(comp.placement.tx) - origin_x) / 1_000_000.0
            cy = (float(comp.placement.ty) - origin_y) / 1_000_000.0
        else:
            cx, cy = 0.0, 0.0
        rot = float(comp.rotation) / 1000.0 if not _unset_or_none(comp.rotation) else 0.0
        height_mm = _nm_to_mm(comp.height)
        side = str(comp.side or "") if not _unset_or_none(comp.side) else ""
        mount = str(comp.mount or "") if not _unset_or_none(comp.mount) else ""
        comment = str(comp.comment or "") if not _unset_or_none(comp.comment) else ""
        footprint = str(comp.footprint or "") if not _unset_or_none(comp.footprint) else ""
        description = str(comp.description or "") if not _unset_or_none(comp.description) else ""
        fitted = "Yes" if bool(comp.fitted) else "No"
        writer.writerow(
            [
                designator,
                comment,
                side,
                footprint,
                f"{cx:.4f}",
                f"{cy:.4f}",
                f"{rot:.2f}",
                fitted,
                mount,
                f"{height_mm:.3f}" if height_mm is not None else "",
                description,
            ]
        )
    return buf.getvalue().encode("utf-8")


def _stackup_summary(view: FabView) -> dict[str, Any]:
    stackup = view.stackup()
    if stackup is None or isinstance(stackup, UnsetType):
        return {"total_thickness_mm": None, "copper_layer_count": 0, "layers": []}
    rows_out: list[dict[str, Any]] = []
    copper_count = 0
    for row in stackup.rows:
        kind = str(row.kind)
        if kind == "copper":
            copper_count += 1
        entry: dict[str, Any] = {
            "name": str(row.name),
            "layer_key": str(row.layer_key) if isinstance(row.layer_key, str) else None,
            "kind": kind,
            "thickness_mm": _nm_to_mm(row.thickness),
            "thickness_mil": _nm_to_mil(row.thickness),
        }
        if isinstance(row.copper_weight, (int, float)):
            entry["copper_weight_oz"] = round(float(row.copper_weight), 3)
        if isinstance(row.material, str) and row.material.strip():
            entry["material"] = row.material.strip()
        d = row.dielectric
        if d is not None and not isinstance(d, UnsetType):
            entry["dielectric_type"] = str(d.type)
            if isinstance(d.constant, (int, float)):
                entry["dk"] = round(float(d.constant), 3)
            if isinstance(d.loss_tangent, (int, float)):
                entry["df"] = round(float(d.loss_tangent), 5)
        rows_out.append(entry)

    substacks_out: list[dict[str, Any]] = []
    substacks = stackup.substacks
    if substacks is not None and not isinstance(substacks, UnsetType):
        for sub in substacks:
            substacks_out.append(
                {
                    "name": str(sub.name),
                    "form": str(sub.form),
                    "primary": bool(sub.primary),
                    "thickness_mm": _nm_to_mm(sub.thickness),
                    "layer_count": len(sub.rows),
                }
            )
    return {
        "total_thickness_mm": _nm_to_mm(stackup.thickness),
        "total_thickness_mil": _nm_to_mil(stackup.thickness),
        "copper_layer_count": copper_count,
        "substacks": substacks_out,
        "layers": rows_out,
    }


def _drills_summary(view: FabView) -> dict[str, Any]:
    pairs_out: list[dict[str, Any]] = []
    pair_span_by_id: dict[int, str] = {}
    for pair in view.drill_pairs():
        span = " - ".join(str(k) for k in pair.span_keys)
        pair_span_by_id[int(pair.id)] = span
        pairs_out.append(
            {
                "id": int(pair.id),
                "kind": str(pair.kind),
                "span_keys": list(pair.span_keys),
                "span_names": list(pair.span),
            }
        )

    holes = list(view.holes())
    plated_count = 0
    npth_count = 0
    slot_count = 0
    min_drill_mm: float | None = None
    grouped: Counter[tuple[float | None, str, bool, str, str]] = Counter()
    for hole in holes:
        is_plated = bool(hole.plated)
        if is_plated:
            plated_count += 1
        else:
            npth_count += 1
        drill = hole.drill
        has_drill = drill is not None and not isinstance(drill, UnsetType)
        form = str(drill.form) if has_drill and not isinstance(drill, UnsetType) else "round"
        if form == "slot":
            slot_count += 1
        diam_mm = _nm_to_mm(drill.tool) if has_drill and not isinstance(drill, UnsetType) else None
        if diam_mm is not None and diam_mm > 0:
            if min_drill_mm is None or diam_mm < min_drill_mm:
                min_drill_mm = diam_mm
        role = str(hole.role) if not _unset_or_none(hole.role) else "unknown"
        span = pair_span_by_id.get(int(hole.drill_pair), str(hole.drill_pair))
        grouped[(diam_mm, form, is_plated, role, span)] += 1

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
        "npth_count": npth_count,
        "slot_count": slot_count,
        "min_drill_mm": min_drill_mm,
        "min_drill_mil": round(min_drill_mm / 0.0254, 2) if min_drill_mm is not None else None,
        "drill_pairs": pairs_out,
        "tools": tools_out,
    }


def _copper_and_planes_summary(pcbdoc: AltiumPcbDoc, view: FabView) -> list[dict[str, Any]]:
    net_name_by_index: dict[int, str] = {}
    for idx, net in enumerate(getattr(pcbdoc, "nets", ()) or ()):
        name = str(getattr(net, "name", "") or "").strip()
        if name:
            net_name_by_index[idx] = name

    plane_nets_by_layer_key: dict[str, list[str]] = defaultdict(list)
    board_obj = getattr(pcbdoc, "board", None)
    plane_map = getattr(board_obj, "plane_net_names_by_index", None)
    if isinstance(plane_map, Mapping):
        for plane_idx, net_name in plane_map.items():
            if net_name and str(net_name).strip():
                plane_nets_by_layer_key[f"PLANE{int(plane_idx)}"].append(str(net_name).strip())

    polygons_by_layer: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for poly in getattr(pcbdoc, "polygons", ()) or ():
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
        poly_name = str(getattr(poly, "name", "") or "").strip()
        poly_type = str(getattr(poly, "polygon_type", "") or "").strip()
        shelved = bool(getattr(poly, "shelved", False))
        polygons_by_layer[layer_token].append(
            {
                "name": poly_name or None,
                "net": net_name or None,
                "kind": poly_type or None,
                "shelved": shelved,
            }
        )

    layers_out: list[dict[str, Any]] = []
    for row in view.layers():
        if row.role != "conductor":
            continue
        key = str(row.key)
        entry: dict[str, Any] = {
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


def build_board_summary(
    *,
    pcbdoc: AltiumPcbDoc,
    view: FabView,
    document_path: str,
    schematic_components: Sequence[Mapping[str, Any]] = (),
    schematic_nets: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build compact (<10 KB) board_summary.json with stackup, geometry, drills, planes, and diff."""
    board = view.board()
    origin_x_mm = _nm_to_mm(board.origin.x) if not _unset_or_none(board.origin) else 0.0
    origin_y_mm = _nm_to_mm(board.origin.y) if not _unset_or_none(board.origin) else 0.0
    origin_x = origin_x_mm or 0.0
    origin_y = origin_y_mm or 0.0

    profile = view.profile()
    geometry: dict[str, Any] = {
        "origin_mm": [round(origin_x, 4), round(origin_y, 4)],
        "width_mm": None,
        "height_mm": None,
        "area_mm2": None,
        "outline_bbox_board_mm": None,
        "cutout_count": 0,
    }
    if not _unset_or_none(profile) and profile is not None:
        bbox = _ring_bbox_mm(profile.outer)
        if bbox is not None:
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

    placements = list(view.placements())
    top_count = sum(1 for c in placements if str(c.side or "").lower() == "top")
    bottom_count = sum(1 for c in placements if str(c.side or "").lower() == "bottom")
    fitted_count = sum(1 for c in placements if bool(c.fitted))
    dnp_count = len(placements) - fitted_count
    smd_count = sum(1 for c in placements if str(c.mount or "").lower() == "smd")
    th_count = sum(
        1 for c in placements if str(c.mount or "").lower() in {"through_hole", "th", "tht"}
    )
    other_count = len(placements) - smd_count - th_count

    pcb_designators = {
        (
            str(c.output_designator)
            if not _unset_or_none(c.output_designator) and str(c.output_designator).strip()
            else str(c.designator or "")
        ).strip()
        for c in placements
    }
    pcb_designators.discard("")
    sch_designators = {
        str(c.get("designator") or "").strip() for c in schematic_components
    }
    sch_designators.discard("")

    pcb_nets = {
        str(getattr(n, "name", "") or "").strip()
        for n in (getattr(pcbdoc, "nets", ()) or ())
    }
    pcb_nets.discard("")
    sch_nets = {str(k).strip() for k in (schematic_nets or ())}
    sch_nets.discard("")

    reconciliation: dict[str, Any] = {
        "schematic_component_count": len(sch_designators),
        "pcb_component_count": len(pcb_designators),
        "schematic_only_designators": sorted(
            sch_designators - pcb_designators, key=designator_sort_key
        ),
        "pcb_only_designators": sorted(
            pcb_designators - sch_designators, key=designator_sort_key
        ),
        "schematic_net_count": len(sch_nets),
        "pcb_net_count": len(pcb_nets),
        "schematic_only_nets": _filter_schematic_only_nets(
            sch_nets, pcb_nets, schematic_nets
        ),
        "pcb_only_nets": sorted(pcb_nets - sch_nets),
    }

    return {
        "schema": PCB_BOARD_SUMMARY_SCHEMA,
        "board": str(board.name or Path(document_path).stem),
        "source_file": Path(document_path).name,
        "geometry": geometry,
        "stackup": _stackup_summary(view),
        "drills": _drills_summary(view),
        "copper_layers": _copper_and_planes_summary(pcbdoc, view),
        "placements": {
            "total": len(placements),
            "top": top_count,
            "bottom": bottom_count,
            "fitted": fitted_count,
            "dnp": dnp_count,
            "smd": smd_count,
            "through_hole": th_count,
            "other": other_count,
        },
        "reconciliation": reconciliation,
    }
