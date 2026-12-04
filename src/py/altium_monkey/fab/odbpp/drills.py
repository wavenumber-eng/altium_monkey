"""Drill layers, drill ``tools`` tables, and cutout ``rout`` lowering for ODB++."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabCounterhole,
    FabDrill,
    FabDrillPair,
    FabHole,
)
from altium_monkey.geom.generated import GeomAffine2D

from .host_adapter import BackdrillSpec, index_backdrill_stubs, resolve_backdrill_spec
from .matrix import PlannedLayer
from .model import (
    OdbArc,
    OdbContour,
    OdbFeature,
    OdbFeatureAttr,
    OdbFeatureLayer,
    OdbFeatureRef,
    OdbLine,
    OdbPad,
    OdbSegArc,
    OdbTool,
    OdbToolsTable,
    OdbUidAlloc,
)
from .naming import NameAllocator
from .symbols import round_symbol_name
from .units import OdbUnits, coord_ticks, feature_size_ticks, format_feature_size

_DEFAULT_ROUT_TOOL_NM = 2_000_000


@dataclass(frozen=True, slots=True)
class LoweredDrillLayer:
    """One lowered drill or rout layer paired with its matrix declaration."""

    planned: PlannedLayer
    layer: OdbFeatureLayer


@dataclass(frozen=True, slots=True)
class _ToolKey:
    size_ticks: int
    tool_nm: int
    tool_type: str
    type2: str
    min_tol_nm: int
    max_tol_nm: int


def _hole_center(hole: FabHole, ox: int, oy: int) -> tuple[int, int] | None:
    center = getattr(hole.shape, "center", None)
    if center is None:
        return None
    x, y = float(center.x), float(center.y)
    xf = hole.placement
    if isinstance(xf, GeomAffine2D):
        wx = xf.a * x + xf.c * y + xf.tx
        wy = xf.b * x + xf.d * y + xf.ty
        return round(wx) - ox, round(wy) - oy
    return round(x) - ox, round(y) - oy


def _drill_attr_value(hole: FabHole) -> str:
    if not hole.plated or hole.role == "backdrill":
        return "1"
    if hole.role == "via":
        return "2"
    return "0"


def _hole_attrs(
    hole: FabHole,
    pair_kind: str,
    max_stub_nm: int | None,
    units: OdbUnits,
) -> tuple[OdbFeatureAttr, ...]:
    attrs: list[OdbFeatureAttr] = [OdbFeatureAttr(".drill", _drill_attr_value(hole))]
    if pair_kind == "microvia":
        attrs.append(OdbFeatureAttr(".via_type", "Laser"))
    if pair_kind == "backdrill" and max_stub_nm is not None and max_stub_nm > 0:
        attrs.append(
            OdbFeatureAttr(
                ".backdrill_max_stub_drill", format_feature_size(max_stub_nm, units)
            )
        )
    return tuple(attrs)


def _hole_feature(
    hole: FabHole,
    pair_kind: str,
    max_stub_nm: int | None,
    ox: int,
    oy: int,
    units: OdbUnits,
    uid_alloc: OdbUidAlloc,
) -> tuple[OdbFeature, int] | None:
    drill = hole.drill
    if not isinstance(drill, FabDrill) or drill.tool <= 0:
        return None
    sym = round_symbol_name(drill.tool, units)
    src = hole.source if isinstance(hole.source, str) else hole.id
    attrs = _hole_attrs(hole, pair_kind, max_stub_nm, units)
    if drill.form in ("slot", "rect") and not isinstance(drill.rout, UnsetType):
        p0, p1 = drill.rout
        sx, sy = p0.x - ox, p0.y - oy
        ex, ey = p1.x - ox, p1.y - oy
        if coord_ticks(sx, units) == coord_ticks(ex, units) and coord_ticks(
            sy, units
        ) == coord_ticks(ey, units):
            feat: OdbFeature = OdbPad(
                sx, sy, sym, True, 0, 0, None, attrs, uid_alloc.next_uid(), src
            )
        else:
            feat = OdbLine(
                sx, sy, ex, ey, sym, True, 0, attrs, uid_alloc.next_uid(), src
            )
        return feat, drill.tool
    pt = _hole_center(hole, ox, oy)
    if pt is None:
        return None
    return (
        OdbPad(pt[0], pt[1], sym, True, 0, 0, None, attrs, uid_alloc.next_uid(), src),
        drill.tool,
    )


def _hole_tool_type(plated: bool, roles: set[str]) -> str:
    if not plated:
        return "NON_PLATED"
    if roles == {"via"}:
        return "VIA"
    return "PLATED"


def _hole_tolerances(hole: FabHole) -> tuple[int, int]:
    tol = hole.tolerance
    if isinstance(tol, UnsetType):
        return 0, 0
    return tol.minus, tol.plus


def _drill_layer_name(
    pair_kind: str, plated: bool, start_name: str, end_name: str
) -> str:
    if pair_kind == "backdrill":
        return f"backdrill_{start_name}_{end_name}"
    prefix = "plated" if plated else "non_plated"
    if pair_kind == "microvia":
        return f"microvia_{prefix}_{start_name}_{end_name}"
    return f"drill_{prefix}_{start_name}_{end_name}"


def _build_tools_table(
    entries: Sequence[tuple[int, str, str, int, int]],
    units: OdbUnits,
    board_thickness_nm: int,
) -> OdbToolsTable:
    by_key: dict[tuple[int, str, str, int, int], int] = {}
    for tool_nm, ttype, type2, min_tol, max_tol in entries:
        ticks = feature_size_ticks(tool_nm, units)
        key = (ticks, ttype, type2, min_tol, max_tol)
        if key not in by_key:
            by_key[key] = tool_nm
    ordered = sorted(by_key.items(), key=lambda item: item[0])
    tools = tuple(
        OdbTool(
            num=idx,
            tool_type=ttype,
            type2=type2,
            min_tol_nm=min_tol,
            max_tol_nm=max_tol,
            finish_size_nm=tool_nm,
            drill_size_nm=tool_nm,
        )
        for idx, ((_, ttype, type2, min_tol, max_tol), tool_nm) in enumerate(
            ordered, start=1
        )
    )
    return OdbToolsTable(
        units=units,
        thickness_nm=board_thickness_nm,
        tools=tools,
    )


def _resolve_span_names(
    span_keys: tuple[str, str], copper_odb_name: Mapping[str, str]
) -> tuple[str, str] | None:
    s_name = copper_odb_name.get(span_keys[0])
    e_name = copper_odb_name.get(span_keys[1])
    if s_name is None or e_name is None:
        return None
    return s_name, e_name


def _copper_stack_order(view: FabView) -> dict[str, int]:
    return {
        lyr.key: idx
        for idx, lyr in enumerate(r for r in view.layers() if r.role == "conductor")
    }


def _backdrill_depth_nm(
    view: FabView, span_keys: tuple[str, str], direction: str
) -> int:
    stackup = view.stackup()
    if stackup is None or not stackup.rows:
        return 0
    stop_key = span_keys[1] if direction == "top2bottom" else span_keys[0]
    rows = stackup.rows if direction == "top2bottom" else tuple(reversed(stackup.rows))
    depth = 0
    for row in rows:
        if row.layer_key == stop_key:
            return depth
        if row.kind in ("copper", "dielectric"):
            depth += row.thickness
    return 0


def _backdrill_layer_attrs(
    view: FabView,
    span_keys: tuple[str, str],
    spec: BackdrillSpec,
    units: OdbUnits,
) -> tuple[tuple[str, str], ...]:
    attrs: list[tuple[str, str]] = [(".drill_layer_direction", spec.direction)]
    if spec.max_stub_nm is not None and spec.max_stub_nm > 0:
        depth_nm = _backdrill_depth_nm(view, span_keys, spec.direction)
        if depth_nm > 0:
            attrs.append((".backdrill_max_depth", format_feature_size(depth_nm, units)))
        attrs.append(
            (
                ".backdrill_max_stub_drill",
                format_feature_size(spec.max_stub_nm, units),
            )
        )
    return tuple(attrs)


def _collect_drill_group_features(
    holes: Sequence[FabHole],
    pair_kind: str,
    hole_stubs: Sequence[int | None] | None,
    ox: int,
    oy: int,
    units: OdbUnits,
    uids: OdbUidAlloc,
) -> tuple[
    list[OdbFeature],
    list[tuple[str, int]],
    list[tuple[int, str | None, str | None, bool, bool, tuple[int, int] | None]],
    dict[int, set[str]],
    list[tuple[int, int, int]],
]:
    features: list[OdbFeature] = []
    source_indices: list[tuple[str, int]] = []
    raw_refs: list[
        tuple[int, str | None, str | None, bool, bool, tuple[int, int] | None]
    ] = []
    role_by_ticks: dict[int, set[str]] = {}
    raw_tools: list[tuple[int, int, int]] = []
    for idx, hole in enumerate(holes):
        stub = hole_stubs[idx] if hole_stubs is not None else None
        lowered = _hole_feature(hole, pair_kind, stub, ox, oy, units, uids)
        if lowered is None:
            continue
        feat, tool_nm = lowered
        f_num = len(features)
        features.append(feat)
        if feat.source is not None:
            source_indices.append((feat.source, f_num))
        net_name = hole.net if isinstance(hole.net, str) else None
        center = (feat.x_nm, feat.y_nm) if isinstance(feat, OdbPad) else None
        raw_refs.append(
            (
                f_num,
                net_name,
                feat.source,
                hole.role == "via",
                hole.role == "pad",
                center,
            )
        )
        ticks = feature_size_ticks(tool_nm, units)
        role_by_ticks.setdefault(ticks, set()).add(hole.role)
        min_tol, max_tol = _hole_tolerances(hole)
        raw_tools.append((tool_nm, min_tol, max_tol))
    return features, source_indices, raw_refs, role_by_ticks, raw_tools


def _lower_drill_group(
    view: FabView,
    pair: FabDrillPair,
    plated: bool,
    holes: Sequence[FabHole],
    copper_odb_name: Mapping[str, str],
    copper_order: Mapping[str, int],
    stub_index: Mapping[tuple[str, str], int],
    ox: int,
    oy: int,
    units: OdbUnits,
    board_thickness_nm: int,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> LoweredDrillLayer | None:
    span = _resolve_span_names(pair.span_keys, copper_odb_name)
    if span is None:
        return None
    start_name, end_name = span
    add_type = ""
    layer_attrs: tuple[tuple[str, str], ...] = ()
    hole_stubs: tuple[int | None, ...] | None = None
    if pair.kind == "backdrill":
        if start_name == end_name:
            return None
        add_type = "BACKDRILL"
        spec = resolve_backdrill_spec(pair, holes, copper_order, stub_index)
        layer_attrs = _backdrill_layer_attrs(view, pair.span_keys, spec, units)
        hole_stubs = spec.hole_stubs

    features, source_indices, raw_refs, role_by_ticks, raw_tools = (
        _collect_drill_group_features(holes, pair.kind, hole_stubs, ox, oy, units, uids)
    )
    if not features:
        return None
    type2 = "LASER" if pair.kind == "microvia" else "STANDARD"
    tool_entries = [
        (
            tool_nm,
            _hole_tool_type(plated, role_by_ticks[feature_size_ticks(tool_nm, units)]),
            type2,
            min_tol,
            max_tol,
        )
        for tool_nm, min_tol, max_tol in raw_tools
    ]
    tools_table = _build_tools_table(tool_entries, units, board_thickness_nm)
    odb_name = names.allocate(
        _drill_layer_name(pair.kind, plated, start_name, end_name),
        fallback="drill",
    )
    planned = PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="DRILL",
        add_type=add_type,
        polarity="POSITIVE",
        form="",
        source_keys=(),
        attrs=layer_attrs,
        start_name=start_name,
        end_name=end_name,
    )
    feature_refs = tuple(
        OdbFeatureRef(
            layer_name=odb_name,
            fid_type="H",
            f_num=f_num,
            net_name=net_name,
            source=src,
            is_via=is_via,
            is_pad=is_pad,
            center_nm=center,
        )
        for f_num, net_name, src, is_via, is_pad, center in raw_refs
    )
    layer = OdbFeatureLayer(
        name=odb_name,
        units=units,
        features=tuple(features),
        attrs=layer_attrs,
        tools=tools_table,
        feature_indices=tuple(source_indices),
        feature_refs=feature_refs,
    )
    return LoweredDrillLayer(planned=planned, layer=layer)


def _collect_counterhole_features(
    items: Sequence[FabCounterhole],
    plated: bool,
    ox: int,
    oy: int,
    units: OdbUnits,
    uids: OdbUidAlloc,
) -> tuple[
    list[OdbFeature],
    list[tuple[str, int]],
    list[tuple[int, str | None, str, tuple[int, int]]],
    list[tuple[int, str, str, int, int]],
]:
    features: list[OdbFeature] = []
    source_indices: list[tuple[str, int]] = []
    raw_refs: list[tuple[int, str | None, str, tuple[int, int]]] = []
    tool_entries: list[tuple[int, str, str, int, int]] = []
    ttype = "PLATED" if plated else "NON_PLATED"
    drill_attr = (OdbFeatureAttr(".drill", "0" if plated else "1"),)
    for item in items:
        if item.diameter <= 0:
            continue
        sym = round_symbol_name(item.diameter, units)
        src = item.source if isinstance(item.source, str) else item.id
        cx, cy = item.center.x - ox, item.center.y - oy
        feat = OdbPad(cx, cy, sym, True, 0, 0, None, drill_attr, uids.next_uid(), src)
        f_num = len(features)
        source_indices.append((src, f_num))
        net_name = item.net if isinstance(item.net, str) else None
        raw_refs.append((f_num, net_name, src, (cx, cy)))
        features.append(feat)
        tool_entries.append((item.diameter, ttype, "STANDARD", 0, 0))
    return features, source_indices, raw_refs, tool_entries


def _lower_counterhole_group(
    span_keys: tuple[str, str],
    side: str,
    plated: bool,
    items: Sequence[FabCounterhole],
    copper_odb_name: Mapping[str, str],
    ox: int,
    oy: int,
    units: OdbUnits,
    board_thickness_nm: int,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> LoweredDrillLayer | None:
    span = _resolve_span_names(span_keys, copper_odb_name)
    if span is None:
        return None
    start_name, end_name = span
    features, source_indices, raw_refs, tool_entries = _collect_counterhole_features(
        items, plated, ox, oy, units, uids
    )
    if not features:
        return None
    tools_table = _build_tools_table(tool_entries, units, board_thickness_nm)
    plat_lbl = "plated" if plated else "non_plated"
    odb_name = names.allocate(f"counterhole_{side}_{plat_lbl}", fallback="counterhole")
    direction = "top2bottom" if side == "top" else "bottom2top"
    layer_attrs = ((".drill_layer_direction", direction),)
    planned = PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="DRILL",
        add_type="DUAL_DIAMETER",
        polarity="POSITIVE",
        form="",
        source_keys=(),
        attrs=layer_attrs,
        start_name=start_name,
        end_name=end_name,
    )
    feature_refs = tuple(
        OdbFeatureRef(
            layer_name=odb_name,
            fid_type="H",
            f_num=f_num,
            net_name=net_name,
            source=src,
            is_pad=True,
            center_nm=center,
        )
        for f_num, net_name, src, center in raw_refs
    )
    layer = OdbFeatureLayer(
        name=odb_name,
        units=units,
        features=tuple(features),
        attrs=layer_attrs,
        tools=tools_table,
        feature_indices=tuple(source_indices),
        feature_refs=feature_refs,
    )
    return LoweredDrillLayer(planned=planned, layer=layer)


def lower_drill_layers(
    view: FabView,
    copper_odb_name: Mapping[str, str],
    ox: int,
    oy: int,
    units: OdbUnits,
    board_thickness_nm: int,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> tuple[LoweredDrillLayer, ...]:
    """Lower all drilled holes and counterholes into ODB++ ``DRILL`` layers."""

    pairs = {pair.id: pair for pair in view.drill_pairs()}
    copper_order = _copper_stack_order(view)
    stub_index = index_backdrill_stubs(view)
    grouped: dict[tuple[int, bool], list[FabHole]] = {}
    for hole in view.holes():
        if not isinstance(hole.within, UnsetType):
            continue
        if hole.drill_pair not in pairs:
            continue
        grouped.setdefault((hole.drill_pair, hole.plated), []).append(hole)

    out: list[LoweredDrillLayer] = []
    for pair_id, plated in sorted(grouped, key=lambda key: (key[0], not key[1])):
        lowered = _lower_drill_group(
            view,
            pairs[pair_id],
            plated,
            grouped[(pair_id, plated)],
            copper_odb_name,
            copper_order,
            stub_index,
            ox,
            oy,
            units,
            board_thickness_nm,
            names,
            uids,
        )
        if lowered is not None:
            out.append(lowered)

    ch_groups: dict[tuple[tuple[str, str], str, bool], list[FabCounterhole]] = {}
    for item in view.counterholes():
        ch_groups.setdefault((item.span_keys, item.side, item.plated), []).append(item)
    for key in sorted(ch_groups, key=lambda k: (k[0], k[1], not k[2])):
        lowered = _lower_counterhole_group(
            key[0],
            key[1],
            key[2],
            ch_groups[key],
            copper_odb_name,
            ox,
            oy,
            units,
            board_thickness_nm,
            names,
            uids,
        )
        if lowered is not None:
            out.append(lowered)
    return tuple(out)


def _rout_tool_nm(view: FabView) -> int:
    tool = view.context().options.board_edge_rout_tool
    if not isinstance(tool, UnsetType) and tool > 0:
        return tool
    return _DEFAULT_ROUT_TOOL_NM


def lower_cutout_rout_layer(
    view: FabView,
    interior_holes: Sequence[OdbContour],
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> LoweredDrillLayer | None:
    """Lower interior profile cutouts as an ODB++ ``ROUT`` layer.

    Each interior hole contour is walked CCW with ``.comp=1`` (left) so the
    milling cutter remains strictly inside the waste cutout.
    """

    if not interior_holes:
        return None
    tool_nm = _rout_tool_nm(view)
    sym = round_symbol_name(tool_nm, units)
    features: list[OdbFeature] = []
    for chain_idx, contour in enumerate(interior_holes, start=1):
        # Profile holes are CCW; .comp=1 (left) keeps the cutter inside the waste cutout.
        attrs = (
            OdbFeatureAttr(".comp", "1"),
            OdbFeatureAttr(".rout_chain", str(chain_idx)),
        )
        cx_pt, cy_pt = contour.xs_nm, contour.ys_nm
        for seg in contour.segments:
            if isinstance(seg, OdbSegArc):
                rad = math.hypot(cx_pt - seg.xc_nm, cy_pt - seg.yc_nm)
                if rad > 1.0:
                    features.append(
                        OdbArc(
                            cx_pt,
                            cy_pt,
                            seg.xe_nm,
                            seg.ye_nm,
                            seg.xc_nm,
                            seg.yc_nm,
                            sym,
                            True,
                            0,
                            seg.clockwise,
                            attrs,
                            uids.next_uid(),
                        )
                    )
            else:
                if coord_ticks(cx_pt, units) != coord_ticks(
                    seg.xe_nm, units
                ) or coord_ticks(cy_pt, units) != coord_ticks(seg.ye_nm, units):
                    features.append(
                        OdbLine(
                            cx_pt,
                            cy_pt,
                            seg.xe_nm,
                            seg.ye_nm,
                            sym,
                            True,
                            0,
                            attrs,
                            uids.next_uid(),
                        )
                    )
            cx_pt, cy_pt = seg.xe_nm, seg.ye_nm
    if not features:
        return None
    odb_name = names.allocate("rout", fallback="rout")
    planned = PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="ROUT",
        add_type="",
        polarity="POSITIVE",
        form="",
        source_keys=(),
        attrs=(),
    )
    layer = OdbFeatureLayer(
        name=odb_name,
        units=units,
        features=tuple(features),
        attrs=(),
        tools=None,
    )
    return LoweredDrillLayer(planned=planned, layer=layer)


__all__ = [
    "LoweredDrillLayer",
    "lower_cutout_rout_layer",
    "lower_drill_layers",
]
