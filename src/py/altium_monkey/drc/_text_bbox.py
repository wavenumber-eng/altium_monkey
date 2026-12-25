"""Oriented bounding-box geometry for Text primitives in DRC.

DRC evaluates each eligible Text primitive as a single oriented rectangle rather
than individual stroke segments or glyph polygons. Polygon pouring keeps real
text ink via ``use_text_bbox=False``.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast

import shapely
from altium_monkey.altium_embedded_font_helpers import (
    _embedded_font_resolver_for_pcbdoc,
    _EmbeddedFontResolver,
)
from altium_monkey.altium_pcb_layer_context import PcbLayerContext, PcbLayerRef
from altium_monkey.altium_pcb_text_geometry import (
    pcb_single_line_text_box_units,
    pcb_text_justification_offset_units,
    render_pcb_text,
    substitute_pcb_special_strings,
)
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_text_to_polygon import (
    StrokeTextResult,
    TextPolygonResult,
    TrueTypeTextRenderer,
)
from altium_monkey.fab.view.pcb_fab_view import (
    _NATIVE_STROKE_ADVANCE_ADJUSTMENTS,
    _board_special_strings,
    _component_special_strings,
    _gdi_font_placement,
    _replaced_union_member,
)
from shapely.geometry import Polygon
from shapely.strtree import STRtree

if TYPE_CHECKING:
    from altium_monkey.fab import FabView

    from altium_monkey.drc._scene import DrcCopperItem, DrcScene, _SceneLookup

_INTERNAL_UNIT_NM = 2.54
_SNAP_UNSET = -2147483648
_TEXT_ITEM_KINDS = frozenset({"text_stroke", "text_outline"})


def is_text_item_replaced(use_text_bbox: bool, item_kind: str) -> bool:
    """Return True when a FabView text item is superseded by a DRC text bbox."""
    return use_text_bbox and item_kind in _TEXT_ITEM_KINDS


def build_conductor_text_bboxes_by_layer(
    pcbdoc: AltiumPcbDoc,
    ctx: _SceneLookup,
    copper_rows: Sequence[object],
    *,
    view: FabView | None = None,
    use_text_bbox: bool = False,
    include_planes: bool = True,
    target_layer_keys: frozenset[str] | None = None,
    board_path: str | None = None,
    prepare_geoms: bool = True,
) -> dict[str, list[DrcCopperItem]]:
    """Filter eligible copper/silk rows and build DRC oriented text bboxes."""
    if not use_text_bbox:
        return {}
    eligible: list[object] = []
    for row in copper_rows:
        is_plane = (
            bool(getattr(row, "plane", False))
            or getattr(row, "polarity", None) == "negative"
        )
        if is_plane and not include_planes:
            continue
        if target_layer_keys is not None and str(getattr(row, "key")) not in target_layer_keys:
            continue
        eligible.append(row)
    return build_text_bbox_items_by_layer(
        pcbdoc,
        ctx,
        eligible,
        view=view,
        board_path=board_path,
        prepare_geoms=prepare_geoms,
    )


def replace_scene_texts_with_bboxes(
    pcbdoc: AltiumPcbDoc,
    view: FabView,
    scene: DrcScene,
    *,
    board_path: str | None = None,
    include_overlay: bool = True,
    prepare_geoms: bool = True,
) -> None:
    """Swap true text ink in a repoured ``DrcScene`` for oriented text bboxes."""
    from altium_monkey.drc._board_outline import select_active_silk_rows

    if not pcbdoc.texts:
        return
    ctx = scene._ensure_lookup()
    copper_rows = [row for row in view.layers() if row.role == "conductor"]
    by_key = build_text_bbox_items_by_layer(
        pcbdoc,
        ctx,
        copper_rows,
        view=view,
        board_path=board_path,
        prepare_geoms=prepare_geoms,
    )
    new_layers = []
    for layer in scene.layers:
        kept = [it for it in layer.copper if it.clearance_obj != "Text"]
        added = by_key.get(layer.key, [])
        if len(kept) != len(layer.copper) or added:
            merged = tuple(kept) + tuple(added)
            tree = STRtree([it.geometry for it in merged]) if merged else None
            new_layers.append(
                type(layer)(
                    key=layer.key,
                    name=layer.name,
                    copper_index=layer.copper_index,
                    is_plane=layer.is_plane,
                    copper=merged,
                    copper_tree=tree,
                    hole_indices=layer.hole_indices,
                    hole_tree=layer.hole_tree,
                    keepouts=layer.keepouts,
                    keepout_tree=layer.keepout_tree,
                    plane_antipad_sources=layer.plane_antipad_sources,
                )
            )
        else:
            new_layers.append(layer)
    scene.layers = tuple(new_layers)

    kept_ov = [it for it in scene.overlay_items if it.clearance_obj != "Text"]
    if include_overlay:
        silk_rows = select_active_silk_rows(pcbdoc, view)
        ov_by_key = build_text_bbox_items_by_layer(
            pcbdoc,
            ctx,
            silk_rows,
            view=view,
            board_path=board_path,
            prepare_geoms=prepare_geoms,
        )
        for row in silk_rows:
            kept_ov.extend(ov_by_key.get(str(getattr(row, "key")), []))
    scene.overlay_items = tuple(kept_ov)


def _replaced_union_indices(view: FabView | None) -> frozenset[int]:
    if view is None:
        return frozenset()
    draw = getattr(view, "_draw", None)
    if draw is None or not hasattr(draw, "_drawn_layer_stack_tables"):
        return frozenset()
    tables = draw._drawn_layer_stack_tables()
    return frozenset(getattr(tables, "replaced_unions", ()) or ())


def build_text_bbox_items_by_layer(
    pcbdoc: AltiumPcbDoc,
    ctx: _SceneLookup,
    layer_rows: Sequence[object],
    *,
    view: FabView | None = None,
    board_path: str | None = None,
    prepare_geoms: bool = True,
) -> dict[str, list[DrcCopperItem]]:
    """Build single oriented-rectangle ``DrcCopperItem`` entries per layer key."""
    from altium_monkey.drc._scene import DrcCopperItem

    by_key: dict[str, tuple[str, int | None]] = {}
    key_lookup: dict[str, str] = {}
    signal_conductor_keys: list[str] = []
    for row in layer_rows:
        key = str(getattr(row, "key"))
        name = str(getattr(row, "name"))
        raw_cidx = getattr(row, "copper_index", None)
        cidx = raw_cidx if isinstance(raw_cidx, int) else None
        is_plane = (
            bool(getattr(row, "plane", False))
            or getattr(row, "polarity", None) == "negative"
        )
        role = getattr(row, "role", None)
        by_key[key] = (name, cidx)
        key_lookup[key.casefold()] = key
        key_lookup[name.casefold()] = key
        if role == "conductor" and not is_plane:
            signal_conductor_keys.append(key)

    result: dict[str, list[DrcCopperItem]] = {key: [] for key in by_key}
    if not by_key or not pcbdoc.texts:
        return result

    layer_stack = pcbdoc.layers()
    replaced_unions = _replaced_union_indices(view)
    file_name_override = Path(board_path).name if board_path else None
    tt_renderer: TrueTypeTextRenderer | None = None
    font_resolver: _EmbeddedFontResolver | None = None

    for idx, prim in enumerate(pcbdoc.texts):
        if prim.is_keepout or _is_hidden_component_text(pcbdoc, prim):
            continue
        if replaced_unions and _replaced_union_member("texts", prim, replaced_unions):
            continue
        layer_keys = _resolve_text_layer_keys(
            prim, layer_stack, key_lookup, signal_conductor_keys
        )
        if not layer_keys:
            continue
        resolved = _resolve_text_for_drc(
            prim, pcbdoc, layer_stack, file_name_override=file_name_override
        )
        content = str(resolved.text_content or "")
        if not content:
            continue
        if not resolved.is_frame and _is_degenerate_text(resolved):
            continue
        if resolved.font_type != 0 and tt_renderer is None:
            tt_renderer = TrueTypeTextRenderer()
            font_resolver = _build_font_resolver(pcbdoc)
        corners = _measure_text_bbox_corners_nm(
            resolved, tt_renderer, font_resolver
        )
        if corners is None:
            continue
        geom = Polygon(corners)
        if geom.is_empty:
            continue
        ncoords = int(shapely.get_num_coordinates(geom)) if prepare_geoms else 0
        bounds_nm = cast(tuple[float, float, float, float], geom.bounds)
        src = ("text", idx)
        comp_idx = _text_component_index(pcbdoc, prim)
        for layer_key in layer_keys:
            layer_name, copper_index = by_key[layer_key]
            query = ctx.query_for_source(
                src, "text", layer_name, None, None, bounds_nm
            )
            result[layer_key].append(
                DrcCopperItem(
                    id=f"text.{idx}.{layer_name}",
                    layer_key=layer_key,
                    layer_name=layer_name,
                    copper_index=copper_index,
                    net=None,
                    component=query.component_designator,
                    pin=None,
                    source=src,
                    clearance_obj="Text",
                    rule_query=query,
                    geometry=geom,
                    bounds=bounds_nm,
                    is_net_tie_member=(
                        comp_idx is not None and comp_idx in ctx.net_tie_components
                    ),
                    net_index=None,
                    coord_count=ncoords,
                    component_index=comp_idx,
                )
            )
    return result


def _build_font_resolver(pcbdoc: AltiumPcbDoc) -> _EmbeddedFontResolver | None:
    return _embedded_font_resolver_for_pcbdoc(pcbdoc, cache={})


def _text_component_index(pcbdoc: AltiumPcbDoc, prim: AltiumPcbText) -> int | None:
    ci = getattr(prim, "component_index", None)
    if isinstance(ci, int) and 0 <= ci < len(pcbdoc.components):
        return ci
    return None


def _is_hidden_component_text(pcbdoc: AltiumPcbDoc, prim: AltiumPcbText) -> bool:
    ci = _text_component_index(pcbdoc, prim)
    if ci is None:
        return False
    comp = pcbdoc.components[ci]
    if getattr(prim, "is_designator", False) and not getattr(comp, "name_on", True):
        return True
    if getattr(prim, "is_comment", False) and not getattr(comp, "comment_on", True):
        return True
    return False


def _resolve_text_layer_keys(
    prim: AltiumPcbText,
    layer_stack: PcbLayerContext,
    key_lookup: dict[str, str],
    signal_conductor_keys: Sequence[str],
) -> list[str]:
    ref = prim.layer_ref()
    if ref.token and ref.token.casefold() in {"multilayer", "multi-layer"}:
        return list(signal_conductor_keys)
    for cand in (ref.token,):
        if cand and cand.casefold() in key_lookup:
            return [key_lookup[cand.casefold()]]
    layer_id = layer_stack.resolve(ref).found
    if layer_id is not None:
        layer = layer_stack.layer(layer_id)
        if layer.key.casefold() == "multilayer":
            return list(signal_conductor_keys)
        for cand in (layer.key, layer.name):
            if cand and cand.casefold() in key_lookup:
                return [key_lookup[cand.casefold()]]
    try:
        legacy_ref = PcbLayerRef.from_legacy(prim.layer)
    except (ValueError, TypeError):
        return []
    if legacy_ref.token and legacy_ref.token.casefold() in {"multilayer", "multi-layer"}:
        return list(signal_conductor_keys)
    if legacy_ref.token and legacy_ref.token.casefold() in key_lookup:
        return [key_lookup[legacy_ref.token.casefold()]]
    legacy_id = layer_stack.resolve(legacy_ref).found
    if legacy_id is not None:
        layer = layer_stack.layer(legacy_id)
        for cand in (layer.key, layer.name):
            if cand and cand.casefold() in key_lookup:
                return [key_lookup[cand.casefold()]]
    return []


def _resolve_text_for_drc(
    prim: AltiumPcbText,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    file_name_override: str | None,
) -> AltiumPcbText:
    content = prim.text_content
    if not isinstance(content, str) or "." not in content:
        return prim
    values = {
        **_board_special_strings(prim, pcbdoc, layer_stack),
        **_component_special_strings(prim, pcbdoc),
    }
    if file_name_override:
        values["pcb_file_name_no_path"] = file_name_override
    resolved = substitute_pcb_special_strings(
        content,
        values,
        multiline=bool(prim.is_frame),
    )
    if resolved == content:
        return prim
    cloned = copy.copy(prim)
    cloned.text_content = resolved
    return cloned


def _is_degenerate_text(prim: AltiumPcbText) -> bool:
    if int(getattr(prim, "height", 0)) <= 0:
        return True
    if prim.font_type == 0 and int(getattr(prim, "stroke_width", 0)) <= 0:
        return True
    return False


def _measure_text_bbox_corners_nm(
    prim: AltiumPcbText,
    tt_renderer: TrueTypeTextRenderer | None,
    font_resolver: _EmbeddedFontResolver | None,
) -> tuple[tuple[float, float], ...] | None:
    box = _measure_local_text_box_units(prim, tt_renderer, font_resolver)
    if box is None:
        return None
    left, bottom, width, height = box
    if width <= 0.0 or height <= 0.0:
        return None
    origin_x = float(prim.x)
    origin_y = float(prim.y)
    if prim.is_justification_valid and _SNAP_UNSET not in (
        prim.snap_point_x,
        prim.snap_point_y,
    ):
        dx, dy = pcb_text_justification_offset_units(box, prim)
        origin_x = float(prim.snap_point_x - dx)
        origin_y = float(prim.snap_point_y - dy)
    x0 = left
    x1 = left + width
    y0 = bottom
    y1 = bottom + height
    if prim.is_mirrored:
        raw = ((-x1, y0), (-x0, y0), (-x0, y1), (-x1, y1))
    else:
        raw = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    rad = math.radians(float(prim.rotation or 0.0))
    sin_a = math.sin(rad)
    cos_a = math.cos(rad)
    return tuple(
        (
            (origin_x + lx * cos_a - ly * sin_a) * _INTERNAL_UNIT_NM,
            (origin_y + lx * sin_a + ly * cos_a) * _INTERNAL_UNIT_NM,
        )
        for lx, ly in raw
    )


def _measure_local_text_box_units(
    prim: AltiumPcbText,
    tt_renderer: TrueTypeTextRenderer | None,
    font_resolver: _EmbeddedFontResolver | None,
) -> tuple[float, float, float, float] | None:
    fw = float(getattr(prim, "textbox_rect_width", 0) or 0)
    fh = float(getattr(prim, "textbox_rect_height", 0) or 0)
    if prim.is_frame and fw > 0.0 and fh > 0.0:
        return (0.0, 0.0, fw, fh)

    measure_prim = prim
    if not prim.is_frame and prim.font_type == 0:
        raw_text = str(prim.text_content or "")
        if "\r" in raw_text or "\n" in raw_text:
            measure_prim = copy.copy(prim)
            measure_prim.text_content = raw_text.replace("\r", "E").replace("\n", "E")

    def _render(local: AltiumPcbText) -> StrokeTextResult | TextPolygonResult | None:
        try:
            gdi = (
                _gdi_font_placement(local, tt_renderer, font_resolver)
                if local.font_type == 1
                else None
            )
            stroke_adj = (
                _NATIVE_STROKE_ADVANCE_ADJUSTMENTS.get(
                    local.stroke_font_type, _NATIVE_STROKE_ADVANCE_ADJUSTMENTS[1]
                )
                if local.font_type == 0
                else None
            )
            return render_pcb_text(
                local,
                truetype_renderer=tt_renderer,
                font_resolver=font_resolver,
                truetype_gdi_placement=gdi,
                stroke_advance_adjustments=stroke_adj,
            )
        except Exception:
            return None

    box = pcb_single_line_text_box_units(measure_prim, _render)
    if box is not None:
        return box
    if fw > 0.0 and fh > 0.0:
        return (0.0, 0.0, fw, fh)
    return None
