"""SVG-space layout index for schematic pages in design-review bundles.

Computes lightweight ``<sheet>.layout.json`` sidecars directly from the
in-memory Paint IR and source bindings produced during SVG generation.
All bounding boxes are expressed in the SVG's own Y-down ``viewBox``
coordinate space so review agents can crop or highlight any sub-circuit
directly on ``<sheet>.svg`` without loading Paint IR or flipping axes.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
import json
import math
from pathlib import Path
from typing import Any

from altium_monkey.sch_compiled_design.generated import models as dto

from .bom_pnp_model import designator_sort_key

SCHEMATIC_LAYOUT_SCHEMA = "altium_cruncher.schematic_page_layout.a0"


def _round1(value: float) -> float:
    return round(float(value), 1)


def _mil_box_to_svg_bbox(
    bounds_mil: Sequence[float],
    viewport_mil: Sequence[float],
) -> list[float] | None:
    """Convert Altium Y-up [x_min, y_min, x_max, y_max] mils to SVG Y-down [x, y, w, h]."""
    if len(bounds_mil) != 4 or len(viewport_mil) != 4:
        return None
    x0, y0, x1, y1 = (float(v) for v in bounds_mil)
    vx0, _vy0, _vx1, vy1 = (float(v) for v in viewport_mil)
    w = max(0.0, x1 - x0)
    h = max(0.0, y1 - y0)
    return [_round1(x0 - vx0), _round1(vy1 - y1), _round1(w), _round1(h)]


def _union_bboxes(boxes: Sequence[Sequence[float]]) -> list[float] | None:
    if not boxes:
        return None
    min_x = min(b[0] for b in boxes)
    min_y = min(b[1] for b in boxes)
    max_x = max(b[0] + b[2] for b in boxes)
    max_y = max(b[1] + b[3] for b in boxes)
    return [_round1(min_x), _round1(min_y), _round1(max_x - min_x), _round1(max_y - min_y)]


def _bbox_distance(a: Sequence[float], b: Sequence[float]) -> float:
    ax0, ay0, ax1, ay1 = a[0], a[1], a[0] + a[2], a[1] + a[3]
    bx0, by0, bx1, by1 = b[0], b[1], b[0] + b[2], b[1] + b[3]
    dx = max(0.0, bx0 - ax1, ax0 - bx1)
    dy = max(0.0, by0 - ay1, ay0 - by1)
    return math.hypot(dx, dy)


def _draw_text_bounds_mil(cmd: Mapping[str, object]) -> list[float] | None:
    """Estimate Y-up mil bounding box for one DrawText command."""
    anchor = cmd.get("anchor_mil")
    text = cmd.get("text")
    font = cmd.get("font")
    if not (isinstance(anchor, list) and len(anchor) == 2 and isinstance(text, str)):
        return None
    clean = text.rstrip("\r\n")
    if not clean:
        return None
    raw_size = font.get("size_mil", 100.0) if isinstance(font, Mapping) else 100.0
    raw_rot = font.get("rotation_degree", 0.0) if isinstance(font, Mapping) else 0.0
    size = float(raw_size) if isinstance(raw_size, (int, float)) else 100.0
    rot_deg = float(raw_rot) if isinstance(raw_rot, (int, float)) else 0.0
    est_w = max(size * 0.5, len(clean) * size * 0.55)
    est_h = max(size, 10.0)
    x0, y0 = float(anchor[0]), float(anchor[1])
    rad = math.radians(rot_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    corners = (
        (x0, y0),
        (x0 + est_w * cos_a, y0 + est_w * sin_a),
        (x0 - est_h * sin_a, y0 + est_h * cos_a),
        (x0 + est_w * cos_a - est_h * sin_a, y0 + est_w * sin_a + est_h * cos_a),
    )
    xs = [pt[0] for pt in corners]
    ys = [pt[1] for pt in corners]
    return [min(xs), min(ys), max(xs), max(ys)]


def _expand_group_mil_bounds(
    raw_bounds: Sequence[float] | None,
    clip_rects: Sequence[Sequence[float]],
    text_rects: Sequence[Sequence[float]],
) -> list[float] | None:
    """Expand zero-width/zero-height group bounds using clip or DrawText extents."""
    rects: list[Sequence[float]] = []
    if raw_bounds is not None and len(raw_bounds) == 4:
        rects.append(raw_bounds)
        w = float(raw_bounds[2]) - float(raw_bounds[0])
        h = float(raw_bounds[3]) - float(raw_bounds[1])
        if w > 0.0 and h > 0.0:
            return [float(v) for v in raw_bounds]
    if clip_rects:
        rects.extend(clip_rects)
    if text_rects:
        rects.extend(text_rects)
    if not rects:
        return None
    return [
        min(float(r[0]) for r in rects),
        min(float(r[1]) for r in rects),
        max(float(r[2]) for r in rects),
        max(float(r[3]) for r in rects),
    ]


def _rect4(raw: object) -> list[float] | None:
    if isinstance(raw, list) and len(raw) == 4:
        return [float(v) for v in raw]
    return None


def _finish_group_frame(
    frame: tuple[str, list[float] | None, list[list[float]], list[list[float]]],
    viewport: Sequence[float],
    occ_bounds: dict[str, list[float]],
) -> None:
    occ, raw_list, clips, texts = frame
    if not occ:
        return
    merged = _expand_group_mil_bounds(raw_list, clips, texts)
    if merged is None:
        return
    svg_box = _mil_box_to_svg_bbox(merged, viewport)
    if svg_box is not None:
        occ_bounds[occ] = svg_box


def _record_group_leaf_cmd(
    cmd: Mapping[str, object],
    kind: object,
    frame: tuple[str, list[float] | None, list[list[float]], list[list[float]]],
) -> None:
    if kind == "push_clip":
        rect = _rect4(cmd.get("rect_mil"))
        if rect is not None:
            frame[2].append(rect)
    elif kind == "draw_text":
        tbox = _draw_text_bounds_mil(cmd)
        if tbox is not None:
            frame[3].append(tbox)


def _collect_group_bounds(
    commands: Sequence[object],
    viewport: Sequence[float],
) -> dict[str, list[float]]:
    """Walk Paint IR commands to compute SVG-space bounds per group occurrence."""
    stack: list[tuple[str, list[float] | None, list[list[float]], list[list[float]]]] = []
    occ_bounds: dict[str, list[float]] = {}
    for cmd in commands:
        if not isinstance(cmd, dict):
            continue
        kind = cmd.get("kind")
        if kind == "begin_group":
            occ = cmd.get("occurrence_id")
            stack.append(
                (occ if isinstance(occ, str) else "", _rect4(cmd.get("bounds_mil")), [], [])
            )
        elif kind == "end_group" and stack:
            _finish_group_frame(stack.pop(), viewport, occ_bounds)
        elif stack:
            _record_group_leaf_cmd(cmd, kind, stack[-1])
    return occ_bounds


def _extract_uid_bboxes_from_ir(
    paint_ir_json: bytes,
    bindings_json: bytes,
) -> tuple[list[float], list[float], dict[str, list[float]]]:
    """Return (svg_view_box, viewport_mil, {persisted_uid: svg_bbox}) from IR + bindings."""
    pir = json.loads(paint_ir_json)
    bnd = json.loads(bindings_json)
    raw_vp = pir.get("viewport_mil") or [0.0, 0.0, 0.0, 0.0]
    viewport = [float(v) for v in raw_vp]
    vx0, vy0, vx1, vy1 = viewport
    view_box = [0.0, 0.0, _round1(vx1 - vx0), _round1(vy1 - vy0)]

    occ_bounds = _collect_group_bounds(pir.get("commands", ()), viewport)

    uid_boxes_raw: dict[str, list[list[float]]] = defaultdict(list)
    for entry in bnd.get("bindings", ()):
        if not isinstance(entry, dict):
            continue
        occ = entry.get("occurrence_id")
        if not isinstance(occ, str) or occ not in occ_bounds:
            continue
        box = occ_bounds[occ]
        for key in entry.get("source_keys", ()):
            if not isinstance(key, dict):
                continue
            locator = key.get("locator")
            if not isinstance(locator, dict):
                continue
            if locator.get("kind") == "persisted_uid":
                uid = locator.get("unique_id") or locator.get("uid")
                if isinstance(uid, str) and uid:
                    uid_boxes_raw[uid].append(box)

    uid_bboxes: dict[str, list[float]] = {}
    for uid, boxes in uid_boxes_raw.items():
        # Prefer the largest bounding box when multiple occurrences share one UID
        # (e.g. a component group and its inner body).
        union = _union_bboxes(boxes)
        if union is not None:
            uid_bboxes[uid] = union
    return view_box, viewport, uid_bboxes


def _source_uid(source: object) -> str | None:
    """Extract persisted unique_id from a CompilationExactSource."""
    if isinstance(source, dto.CompilationExactSource):
        key = source.source_key
        if isinstance(key, dto.SchematicSourceKey):
            loc = key.locator
            if isinstance(loc, dto.PersistedUidLocator):
                return loc.unique_id or None
    return None


def _page_component_uids(
    definition: dto.CompilationDefinition,
    page_ref: str,
) -> dict[str, list[str]]:
    """Map physical designator -> list of body persisted UIDs on this page."""
    schematic = definition.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return {}
    designator_by_instance: dict[str, str] = {}
    for inst in definition.instances:
        comp = inst.component
        if isinstance(comp, dto.CompilationComponent):
            des = comp.base.designator.strip()
            if des:
                designator_by_instance[inst.id] = des

    by_designator: dict[str, list[str]] = defaultdict(list)
    for body in schematic.bodies:
        if body.page_ref != page_ref:
            continue
        uid = _source_uid(body.source)
        if not uid:
            continue
        inst_ref = (
            body.instance_binding.instance_ref
            if isinstance(body.instance_binding, dto.ExactInstance)
            else ""
        )
        designator = designator_by_instance.get(inst_ref)
        if not designator:
            continue
        if uid not in by_designator[designator]:
            by_designator[designator].append(uid)
    return dict(by_designator)


def _page_net_uids(
    definition: dto.CompilationDefinition,
    page_ref: str,
) -> dict[str, list[str]]:
    """Map net name -> list of contact/label/port persisted UIDs on this page."""
    schematic = definition.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return {}
    contact_uid: dict[str, str] = {}
    for contact in schematic.contacts:
        if contact.page_ref != page_ref:
            continue
        uid = _source_uid(contact.source)
        if uid:
            contact_uid[contact.id] = uid

    net_uids: dict[str, list[str]] = defaultdict(list)
    for island in schematic.local_islands:
        if island.page_ref != page_ref:
            continue
        name = (island.name or island.qualified_name or "").strip()
        if not name:
            continue
        for cref in island.contact_refs:
            uid = contact_uid.get(cref)
            if uid and uid not in net_uids[name]:
                net_uids[name].append(uid)
    return dict(net_uids)


def _note_corner_svg_bbox(
    note: Mapping[str, object],
    viewport: Sequence[float],
) -> list[float] | None:
    pos = note.get("position_mils")
    corner = note.get("_corner_mils")
    if not (isinstance(pos, Mapping) and isinstance(corner, Sequence) and len(corner) == 2):
        return None
    px, py = pos.get("x"), pos.get("y")
    cx, cy = corner[0], corner[1]
    if not all(isinstance(v, (int, float)) for v in (px, py, cx, cy)):
        return None
    x0, y0 = float(px), float(py)  # type: ignore[arg-type]
    x1, y1 = float(cx), float(cy)  # type: ignore[arg-type]
    return _mil_box_to_svg_bbox([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], viewport)


def _resolve_note_bbox(
    note: Mapping[str, object],
    uid: str,
    uid_bboxes: Mapping[str, list[float]],
    viewport: Sequence[float],
) -> list[float] | None:
    bbox = uid_bboxes.get(uid) if uid else None
    if bbox is not None and bbox[2] > 0.0 and bbox[3] > 0.0:
        return bbox
    corner_box = _note_corner_svg_bbox(note, viewport)
    if corner_box is not None and corner_box[2] > 0.0 and corner_box[3] > 0.0:
        return corner_box
    return bbox or corner_box


def build_page_layout(
    *,
    definition: dto.CompilationDefinition,
    page: dto.CompilationPage,
    svg_relpath: str,
    paint_ir_json: bytes,
    bindings_json: bytes,
    sheet_notes: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Build a compact SVG-space layout index and note-bbox enrichment map.

    Returns ``(layout_payload, note_enrichment_by_uid)`` where each note
    enrichment row provides ``{"svg_bbox": [...], "nearest_components": [...]}``.
    """
    view_box, viewport, uid_bboxes = _extract_uid_bboxes_from_ir(
        paint_ir_json, bindings_json
    )

    comp_uids = _page_component_uids(definition, page.id)
    components: dict[str, dict[str, Any]] = {}
    for designator in sorted(comp_uids, key=designator_sort_key):
        uids = comp_uids[designator]
        part_boxes = [(uid, uid_bboxes[uid]) for uid in uids if uid in uid_bboxes]
        if not part_boxes:
            continue
        union = _union_bboxes([box for _, box in part_boxes])
        if union is None:
            continue
        entry: dict[str, Any] = {
            "svg_id": part_boxes[0][0],
            "bbox": union,
        }
        if len(part_boxes) > 1:
            entry["parts"] = [
                {"svg_id": uid, "bbox": box} for uid, box in part_boxes
            ]
        components[designator] = entry

    net_uids = _page_net_uids(definition, page.id)
    nets: dict[str, dict[str, Any]] = {}
    for net_name in sorted(net_uids):
        items = [
            (uid, uid_bboxes[uid])
            for uid in net_uids[net_name]
            if uid in uid_bboxes
        ]
        if not items:
            continue
        nets[net_name] = {
            "svg_ids": [uid for uid, _ in items],
            "bboxes": [box for _, box in items],
        }

    notes_out: list[dict[str, Any]] = []
    note_enrichment: dict[str, dict[str, Any]] = {}
    comp_items = [(des, row["bbox"]) for des, row in components.items()]
    for note in sheet_notes:
        uid = str(note.get("uid") or "").strip()
        bbox = _resolve_note_bbox(note, uid, uid_bboxes, viewport)
        nearest: list[str] = []
        if bbox is not None and comp_items:
            note_bbox = bbox
            ranked = sorted(
                comp_items,
                key=lambda item: (
                    _bbox_distance(note_bbox, item[1]),
                    designator_sort_key(item[0]),
                ),
            )
            nearest = [des for des, _ in ranked[:3]]
        text = str(note.get("text") or "").strip()
        preview = " ".join(text.split())
        if len(preview) > 120:
            preview = preview[:117] + "..."
        row: dict[str, Any] = {
            "uid": uid,
            "kind": note.get("kind", "note"),
            "text_preview": preview,
        }
        if bbox is not None:
            row["svg_id"] = uid
            row["bbox"] = bbox
            row["nearest_components"] = nearest
            note_enrichment[uid] = {
                "svg_bbox": bbox,
                "nearest_components": nearest,
            }
        notes_out.append(row)

    payload: dict[str, Any] = {
        "schema": SCHEMATIC_LAYOUT_SCHEMA,
        "sheet": Path(page.document_path).name,
        "page_ref": page.id,
        "svg": svg_relpath,
        "coordinate_space": "svg_viewbox_y_down_mil",
        "view_box": view_box,
        "components": components,
        "nets": nets,
        "notes": notes_out,
    }
    return payload, note_enrichment
