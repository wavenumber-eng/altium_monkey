"""Rigid-flex ``MASK`` layers (rigid/flex/bend/stiffener) and ``steps/<step>/zones``."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabBend,
    FabBoardRegion,
    FabStackup,
    FabSubstack,
)
from altium_monkey.geom.generated import GeomPlanarRegion

from .geometry import lower_region_surface
from .matrix import PlannedLayer
from .model import (
    OdbContour,
    OdbFeature,
    OdbFeatureLayer,
    OdbSegLine,
    OdbSurface,
    OdbUidAlloc,
    OdbZone,
)
from .naming import NameAllocator
from .units import OdbUnits

_MIN_BEND_HALF_WIDTH_NM = 50_000.0
_DEFAULT_BEND_WIDTH_NM = 254_000.0


@dataclass(frozen=True, slots=True)
class LoweredMaskLayer:
    """One lowered rigid-flex ``MASK`` layer paired with its matrix declaration."""

    planned: PlannedLayer
    layer: OdbFeatureLayer


@dataclass(frozen=True, slots=True)
class LoweredRigidFlex:
    """Rigid-flex ``MASK`` layers and ``steps/<step>/zones`` records."""

    mask_layers: tuple[LoweredMaskLayer, ...]
    zones: tuple[OdbZone, ...]


def is_rigid_flex_board(view: FabView) -> bool:
    """Return True when the board carries rigid-flex regions, flex substacks, or bends."""

    regions = view.regions()
    if not regions:
        return False
    if len(regions) >= 2:
        return True
    stackup = view.stackup()
    if stackup is not None:
        if any(sub.form == "flex" for sub in stackup.substacks):
            return True
        if any(row.kind == "stiffener" for row in stackup.rows):
            return True
    return any(len(region.bends) > 0 for region in regions)


def _substack_map(stackup: FabStackup | None) -> dict[str, FabSubstack]:
    if stackup is None:
        return {}
    out = {sub.id: sub for sub in stackup.substacks}
    if not isinstance(stackup.service_substacks, UnsetType):
        for sub in stackup.service_substacks:
            out[sub.id] = sub
    return out


def _cw_rect_contour(pts: list[tuple[int, int]]) -> OdbContour | None:
    area2 = 0
    for idx in range(4):
        x0, y0 = pts[idx]
        x1, y1 = pts[(idx + 1) % 4]
        area2 += x0 * y1 - x1 * y0
    if area2 == 0:
        return None
    ordered = [pts[0], pts[3], pts[2], pts[1]] if area2 > 0 else pts
    segs = (
        OdbSegLine(ordered[1][0], ordered[1][1]),
        OdbSegLine(ordered[2][0], ordered[2][1]),
        OdbSegLine(ordered[3][0], ordered[3][1]),
        OdbSegLine(ordered[0][0], ordered[0][1]),
    )
    return OdbContour("I", ordered[0][0], ordered[0][1], segs)


def _bend_strip_surface(
    bend: FabBend, ox: int, oy: int, units: OdbUnits, uids: OdbUidAlloc
) -> OdbSurface | None:
    if isinstance(bend.area, GeomPlanarRegion):
        return lower_region_surface(bend.area, ox, oy, units, uid=uids.next_uid())
    dx = float(bend.end.x - bend.start.x)
    dy = float(bend.end.y - bend.start.y)
    length = math.hypot(dx, dy)
    if length <= 1.0:
        return None
    arc_width = (
        abs(float(bend.angle)) * math.pi / 180_000.0 * float(bend.radius)
        if bend.radius > 0 and bend.angle != 0
        else _DEFAULT_BEND_WIDTH_NM
    )
    half_w = max(arc_width / 2.0, _MIN_BEND_HALF_WIDTH_NM)
    nx = -dy / length
    ny = dx / length
    pts = [
        (round(bend.start.x + nx * half_w) - ox, round(bend.start.y + ny * half_w) - oy),
        (round(bend.end.x + nx * half_w) - ox, round(bend.end.y + ny * half_w) - oy),
        (round(bend.end.x - nx * half_w) - ox, round(bend.end.y - ny * half_w) - oy),
        (round(bend.start.x - nx * half_w) - ox, round(bend.start.y - ny * half_w) - oy),
    ]
    contour = _cw_rect_contour(pts)
    if contour is None:
        return None
    return OdbSurface((contour,), True, 0, (), uids.next_uid())


def _make_mask_layer(
    base_name: str,
    add_type: str,
    form: str,
    features: Sequence[OdbFeature],
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> LoweredMaskLayer | None:
    if not features:
        return None
    odb_name = names.allocate(base_name, fallback=base_name)
    planned = PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="MASK",
        add_type=add_type,
        polarity="POSITIVE",
        form=form,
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
    return LoweredMaskLayer(planned=planned, layer=layer)


def _layer_matches_substack(
    planned: PlannedLayer,
    substack_id: str,
    sub_rows: frozenset[str],
    stiffener_rows: frozenset[str],
) -> bool:
    if planned.substack_ids:
        return substack_id in planned.substack_ids
    if planned.stack_row_ids:
        return any(rid in sub_rows for rid in planned.stack_row_ids)
    if planned.add_type == "STIFFENER":
        return bool(sub_rows & stiffener_rows)
    return False


def _collect_zone_layer_uids(
    candidates: Sequence[PlannedLayer],
    substack_id: str,
    sub_rows: frozenset[str],
    stiffener_rows: frozenset[str],
) -> tuple[int, ...]:
    uids_out: list[int] = []
    seen: set[int] = set()
    for planned in candidates:
        if planned.uid in seen:
            continue
        if _layer_matches_substack(planned, substack_id, sub_rows, stiffener_rows):
            seen.add(planned.uid)
            uids_out.append(planned.uid)
    return tuple(uids_out)


def _append_region_masks(
    region: FabBoardRegion,
    sub: FabSubstack | None,
    stiffener_rows: frozenset[str],
    ox: int,
    oy: int,
    units: OdbUnits,
    uids: OdbUidAlloc,
    buckets: tuple[list[OdbFeature], list[OdbFeature], list[OdbFeature], list[OdbFeature]],
) -> None:
    rigid_feats, flex_feats, bend_feats, stiff_feats = buckets
    form = sub.form if sub is not None else "rigid"
    surf = lower_region_surface(region.outline, ox, oy, units, uid=uids.next_uid())
    if surf is not None:
        (flex_feats if form == "flex" else rigid_feats).append(surf)
        if sub is not None and stiffener_rows and (set(sub.rows) & stiffener_rows):
            stiff_surf = lower_region_surface(
                region.outline, ox, oy, units, uid=uids.next_uid()
            )
            if stiff_surf is not None:
                stiff_feats.append(stiff_surf)
    for bend in region.bends:
        bs = _bend_strip_surface(bend, ox, oy, units, uids)
        if bs is not None:
            bend_feats.append(bs)


def _lower_mask_layers(
    regions: Sequence[FabBoardRegion],
    substacks: dict[str, FabSubstack],
    stiffener_rows: frozenset[str],
    ox: int,
    oy: int,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> list[LoweredMaskLayer]:
    rigid_feats: list[OdbFeature] = []
    flex_feats: list[OdbFeature] = []
    bend_feats: list[OdbFeature] = []
    stiff_feats: list[OdbFeature] = []
    buckets = (rigid_feats, flex_feats, bend_feats, stiff_feats)
    for region in regions:
        _append_region_masks(
            region, substacks.get(region.substack), stiffener_rows, ox, oy, units, uids, buckets
        )
    specs = (
        ("rigid_area", "RIGID_AREA", "RIGID", rigid_feats),
        ("flex_area", "FLEX_AREA", "FLEX", flex_feats),
        ("bend_area", "BEND_AREA", "FLEX", bend_feats),
        ("stiffener", "STIFFENER", "RIGID", stiff_feats),
    )
    out: list[LoweredMaskLayer] = []
    for name, add_type, form, feats in specs:
        built = _make_mask_layer(name, add_type, form, feats, units, names, uids)
        if built is not None:
            out.append(built)
    return out


def _build_zone(
    idx: int,
    region: FabBoardRegion,
    sub: FabSubstack | None,
    zone_candidates: Sequence[PlannedLayer],
    stiffener_rows: frozenset[str],
    ox: int,
    oy: int,
    units: OdbUnits,
    zone_names: NameAllocator,
    uids: OdbUidAlloc,
) -> OdbZone | None:
    form = sub.form if sub is not None else "rigid"
    sub_rows = frozenset(sub.rows) if sub is not None else frozenset()
    layer_uids = _collect_zone_layer_uids(
        zone_candidates, region.substack, sub_rows, stiffener_rows
    )
    surf = lower_region_surface(region.outline, ox, oy, units)
    if surf is None or not layer_uids:
        return None
    raw_name = f"{form}_{region.name}" if region.name else f"{form}_zone_{idx}"
    zname = zone_names.allocate(raw_name, fallback=f"zone_{idx}")
    return OdbZone(name=zname, uid=uids.next_uid(), layer_uids=layer_uids, surfaces=(surf,))


def lower_rigid_flex(
    view: FabView,
    buildup: Sequence[PlannedLayer],
    ox: int,
    oy: int,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> LoweredRigidFlex:
    """Lower rigid-flex ``MASK`` layers and ``steps/<step>/zones`` records."""

    if not is_rigid_flex_board(view):
        return LoweredRigidFlex(mask_layers=(), zones=())
    regions = view.regions()
    stackup = view.stackup()
    substacks = _substack_map(stackup)
    stiffener_rows = frozenset(
        row.id
        for row in (stackup.rows if stackup is not None else ())
        if row.kind == "stiffener"
    )
    mask_layers = _lower_mask_layers(
        regions, substacks, stiffener_rows, ox, oy, units, names, uids
    )
    zone_candidates: list[PlannedLayer] = [
        *buildup,
        *(ml.planned for ml in mask_layers if ml.planned.add_type == "STIFFENER"),
    ]
    zone_names = NameAllocator()
    zones = [
        built
        for idx, region in enumerate(regions)
        if (
            built := _build_zone(
                idx,
                region,
                substacks.get(region.substack),
                zone_candidates,
                stiffener_rows,
                ox,
                oy,
                units,
                zone_names,
                uids,
            )
        )
        is not None
    ]
    return LoweredRigidFlex(mask_layers=tuple(mask_layers), zones=tuple(zones))


__all__ = [
    "LoweredMaskLayer",
    "LoweredRigidFlex",
    "is_rigid_flex_board",
    "lower_rigid_flex",
]
