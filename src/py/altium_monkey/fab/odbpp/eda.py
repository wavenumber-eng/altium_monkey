"""ODB++Design v8.1u4 EDA (`eda/data`), component layers, and `cadnet` lowering."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabComponent,
    FabComponentPin,
    FabDrill,
    FabHole,
    FabLayer,
    FabLayerItems,
    FabOwner,
    FabPackage,
    FabPackagePin,
    FabPadstack,
)
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPlanarRegion,
    GeomRectangle2D,
    GeomRoundedRectangle2D,
    GeomTrapezoid2D,
)

from .geometry import decompose_affine, lower_ring_contour
from .host_adapter import resolve_component_height_nm
from .matrix import PlannedLayer
from .model import (
    OdbCadnet,
    OdbCadnetPoint,
    OdbCompLayer,
    OdbComponent,
    OdbEdaData,
    OdbEdaFid,
    OdbEdaNet,
    OdbEdaPin,
    OdbEdaPkg,
    OdbEdaSubnet,
    OdbFeatureAttr,
    OdbFeatureLayer,
    OdbFeatureRef,
    OdbPkgOutline,
    OdbPkgOutlineCircle,
    OdbPkgOutlineContour,
    OdbPkgOutlineRect,
    OdbShortf,
    OdbShortfRecord,
    OdbToeprint,
    OdbUidAlloc,
)
from .naming import (
    NameAllocator,
    TokenAllocator,
    sanitize_entity_name,
    sanitize_printable_token,
    sanitize_prp_key,
    sanitize_prp_value,
)
from .units import OdbUnits, format_coord

_IDENTITY = GeomAffine2D(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_CELL_NM = 2_000_000
_MAX_GRID_SPAN = 64
_CADNET_SMD_RADIUS = "0.002"
_EDA_LAYER_TYPES = frozenset({"SIGNAL", "POWER_GROUND", "MIXED", "DRILL"})


@dataclass(frozen=True, slots=True)
class LoweredEda:
    """Lowered component matrix layers, component files, ``eda/data``, ``shortf``, and ``cadnet``."""

    top_planned: PlannedLayer | None
    bot_planned: PlannedLayer | None
    comp_layers: tuple[OdbCompLayer, ...]
    eda: OdbEdaData | None
    cadnet: OdbCadnet
    shortf: OdbShortf | None = None


def _rounded_isqrt(value: int) -> int:
    root = math.isqrt(value)
    return root + 1 if value > root * root + root else root


def _centered_box(cx: int, cy: int, w: int, h: int) -> tuple[int, int, int, int]:
    hw = w // 2
    hh = h // 2
    return (cx - hw, cy - hh, cx + (w - hw), cy + (h - hh))


def _shape_bounds_nm(shape: GeomArea2D) -> tuple[int, int, int, int] | None:
    if isinstance(shape, GeomDisk2D):
        c, r = shape.center, shape.radius
        return (c.x - r, c.y - r, c.x + r, c.y + r)
    if isinstance(shape, GeomAnnulus2D):
        c, r = shape.center, shape.outer_radius
        return (c.x - r, c.y - r, c.x + r, c.y + r)
    if isinstance(
        shape, (GeomRectangle2D, GeomRoundedRectangle2D, GeomChamferedRectangle2D)
    ):
        return _centered_box(shape.center.x, shape.center.y, shape.width, shape.height)
    if isinstance(shape, GeomCapsule2D):
        return _centered_box(shape.center.x, shape.center.y, shape.length, shape.width)
    if isinstance(shape, GeomTrapezoid2D):
        w = shape.width + abs(shape.delta_x)
        h = shape.height + abs(shape.delta_y)
        return _centered_box(shape.center.x, shape.center.y, w, h)
    if isinstance(shape, GeomPlanarRegion) and shape.outer.points:
        xs = [p.x for p in shape.outer.points]
        ys = [p.y for p in shape.outer.points]
        return (min(xs), min(ys), max(xs), max(ys))
    return None


def _compute_pkg_pitch_nm(pkg: FabPackage) -> int:
    if not isinstance(pkg.pitch, UnsetType):
        return max(0, pkg.pitch)
    centers = [(round(p.placement.tx), round(p.placement.ty)) for p in pkg.pins]
    best_d2: int | None = None
    for i, (x0, y0) in enumerate(centers):
        for x1, y1 in centers[i + 1 :]:
            d2 = (x0 - x1) * (x0 - x1) + (y0 - y1) * (y0 - y1)
            if d2 > 0 and (best_d2 is None or d2 < best_d2):
                best_d2 = d2
    return _rounded_isqrt(best_d2) if best_d2 is not None else 0


def _compute_pkg_box_nm(pkg: FabPackage) -> tuple[int, int, int, int]:
    if not isinstance(pkg.box, UnsetType):
        b = pkg.box
        return (b.min.x, b.min.y, b.max.x, b.max.y)
    xs: list[int] = []
    ys: list[int] = []
    if not isinstance(pkg.outline, UnsetType):
        xs.extend(p.x for p in pkg.outline.outer.points)
        ys.extend(p.y for p in pkg.outline.outer.points)
    for pin in pkg.pins:
        xs.append(round(pin.placement.tx))
        ys.append(round(pin.placement.ty))
        if not isinstance(pin.shape, UnsetType):
            sb = _shape_bounds_nm(pin.shape)
            if sb is not None:
                xs.extend((sb[0], sb[2]))
                ys.extend((sb[1], sb[3]))
    if not xs:
        return (0, 0, 0, 0)
    return (min(xs), min(ys), max(xs), max(ys))


def _padstack_fhs_nm(padstack: FabPadstack | None) -> int:
    if padstack is None or isinstance(padstack.hole, UnsetType):
        return 0
    shape = padstack.hole.shape
    if isinstance(shape, GeomDisk2D):
        return 2 * shape.radius
    if isinstance(shape, GeomCapsule2D):
        return shape.width
    if isinstance(
        shape, (GeomRectangle2D, GeomRoundedRectangle2D, GeomChamferedRectangle2D)
    ):
        return min(shape.width, shape.height)
    return 0


def _pin_outline(pin: FabPackagePin) -> OdbPkgOutline | None:
    if isinstance(pin.shape, UnsetType):
        return None
    if isinstance(pin.shape, GeomDisk2D) and pin.shape.radius > 0:
        return OdbPkgOutlineCircle(
            pin.shape.center.x, pin.shape.center.y, pin.shape.radius
        )
    sb = _shape_bounds_nm(pin.shape)
    if sb is None:
        return None
    w, h = sb[2] - sb[0], sb[3] - sb[1]
    return OdbPkgOutlineRect(sb[0], sb[1], w, h) if w > 0 and h > 0 else None


def _pin_codes(mount: str) -> tuple[str, str, str]:
    if mount == "through_hole":
        return ("T", "E", "T")
    if mount == "mixed":
        return ("B", "E", "B")
    if mount == "none":
        return ("S", "M", "S")
    return ("S", "E", "S")


def _lower_pkg_outline(
    pkg: FabPackage, box: tuple[int, int, int, int], units: OdbUnits
) -> OdbPkgOutline | None:
    if not isinstance(pkg.outline, UnsetType):
        contour = lower_ring_contour(pkg.outline.outer, _IDENTITY, 0, 0, "I", units)
        if contour is not None:
            return OdbPkgOutlineContour(contour)
    w, h = box[2] - box[0], box[3] - box[1]
    return OdbPkgOutlineRect(box[0], box[1], w, h) if w > 0 and h > 0 else None


def _lower_packages(
    view: FabView,
    padstacks: Mapping[str, FabPadstack],
    units: OdbUnits,
    uids: OdbUidAlloc,
) -> tuple[list[OdbEdaPkg], dict[str, int]]:
    sorted_pkgs = sorted(view.packages(), key=lambda p: (p.name, p.id))
    alloc = TokenAllocator()
    out: list[OdbEdaPkg] = []
    pkg_id_map: dict[str, int] = {}
    for pkg in sorted_pkgs:
        pkg_id_map[pkg.id] = len(out)
        pkg_name = alloc.allocate(pkg.name, fallback="PKG")
        pitch_nm = _compute_pkg_pitch_nm(pkg)
        box = _compute_pkg_box_nm(pkg)
        pkg_uid = uids.next_uid()
        outline = _lower_pkg_outline(pkg, box, units)
        pins: list[OdbEdaPin] = []
        for idx, pin in enumerate(pkg.pins):
            pin_type, etype, mtype = _pin_codes(pin.mount)
            ps = padstacks.get(pin.padstack) if isinstance(pin.padstack, str) else None
            pins.append(
                OdbEdaPin(
                    name=sanitize_printable_token(pin.name, fallback=str(idx + 1)),
                    pin_type=pin_type,
                    xc_nm=round(pin.placement.tx),
                    yc_nm=round(pin.placement.ty),
                    fhs_nm=_padstack_fhs_nm(ps),
                    etype=etype,
                    mtype=mtype,
                    uid=uids.next_uid(),
                    outline=_pin_outline(pin),
                )
            )
        out.append(
            OdbEdaPkg(
                name=pkg_name,
                pitch_nm=pitch_nm,
                xmin_nm=box[0],
                ymin_nm=box[1],
                xmax_nm=box[2],
                ymax_nm=box[3],
                uid=pkg_uid,
                outline=outline,
                pins=tuple(pins),
            )
        )
    _append_fallback_packages(view.components(), pkg_id_map, alloc, uids, out)
    return out, pkg_id_map


def _append_fallback_packages(
    components: Sequence[FabComponent],
    pkg_id_map: dict[str, int],
    alloc: TokenAllocator,
    uids: OdbUidAlloc,
    out: list[OdbEdaPkg],
) -> None:
    missing_keys = sorted(
        {
            comp.footprint or "UNKNOWN"
            for comp in components
            if isinstance(comp.package, UnsetType) or comp.package not in pkg_id_map
        }
    )
    for fp_name in missing_keys:
        key = f"__fallback__:{fp_name}"
        pkg_id_map[key] = len(out)
        out.append(
            OdbEdaPkg(
                name=alloc.allocate(fp_name, fallback="PKG"),
                pitch_nm=0,
                xmin_nm=0,
                ymin_nm=0,
                xmax_nm=0,
                ymax_nm=0,
                uid=uids.next_uid(),
                outline=None,
                pins=(),
            )
        )


def _add_opt_net(raw_names: set[str], net: object) -> None:
    if isinstance(net, str) and net:
        raw_names.add(net)


def _collect_net_table(
    view: FabView,
    eda_refs: Sequence[OdbFeatureRef],
    uids: OdbUidAlloc,
) -> tuple[list[tuple[str, int]], dict[str, int]]:
    raw_names: set[str] = set()
    for net in view.nets():
        _add_opt_net(raw_names, net.name)
    for ref in eda_refs:
        _add_opt_net(raw_names, ref.net_name)
    for comp in view.components():
        for pin in comp.pins:
            _add_opt_net(raw_names, pin.net)
    for owner in view.owners():
        _add_opt_net(raw_names, owner.net)
    for hole in view.holes():
        _add_opt_net(raw_names, hole.net)
    alloc = TokenAllocator(reserved=("$NONE$",))
    nets: list[tuple[str, int]] = [("$NONE$", uids.next_uid())]
    raw_to_idx: dict[str, int] = {}
    for raw in sorted(raw_names):
        raw_to_idx[raw] = len(nets)
        nets.append((alloc.allocate(raw, fallback="NET"), uids.next_uid()))
    return nets, raw_to_idx


def _cmp_mount_code(mount: str) -> str:
    if mount == "smd":
        return "1"
    if mount == "through_hole":
        return "2"
    return "0"


def _cmp_attrs(
    comp: FabComponent,
    height_nm: int,
    copper_odb_name: Mapping[str, str],
    units: OdbUnits,
) -> tuple[OdbFeatureAttr, ...]:
    attrs: list[OdbFeatureAttr] = [
        OdbFeatureAttr(".comp_mount_type", _cmp_mount_code(comp.mount))
    ]
    if height_nm > 0:
        attrs.append(OdbFeatureAttr(".comp_height", format_coord(height_nm, units)))
    if not comp.fitted:
        attrs.append(OdbFeatureAttr(".no_pop", None))
    if isinstance(comp.placement_layer, str) and comp.placement_layer:
        lyr = copper_odb_name.get(
            comp.placement_layer,
            sanitize_entity_name(comp.placement_layer, fallback="layer"),
        )
        attrs.append(OdbFeatureAttr(".placement_layer", lyr))
    return tuple(attrs)


def _cmp_props(comp: FabComponent) -> tuple[tuple[str, str], ...]:
    seen: set[str] = set()
    props: list[tuple[str, str]] = []

    def _add(raw_key: str, raw_val: str) -> None:
        key = sanitize_prp_key(raw_key)
        if key not in seen:
            seen.add(key)
            props.append((key, sanitize_prp_value(raw_val)))

    if isinstance(comp.comment, str) and comp.comment:
        _add("Comment", comp.comment)
    if isinstance(comp.description, str) and comp.description:
        _add("Description", comp.description)
    if comp.footprint:
        _add("Footprint", comp.footprint)
    for param in comp.parameters:
        if param.name.strip():
            _add(param.name, param.value)
    return tuple(props)


def _resolve_pin_pos_and_rot(
    comp: FabComponent,
    cp: FabComponentPin,
    pin_num: int,
    pkg_raw: FabPackage | None,
    owners: Mapping[str, FabOwner],
    pad_centers_side: Mapping[tuple[str, str], tuple[int, int]],
    pad_centers_any: Mapping[str, tuple[int, int]],
    cmp_pos: tuple[int, int],
    cmp_rot: float,
    ox: int,
    oy: int,
) -> tuple[int, int, float]:
    owner_id = cp.owner if isinstance(cp.owner, str) else None
    owner = owners.get(owner_id) if owner_id is not None else None
    rot = (
        decompose_affine(owner.placement, 0, 0, ox, oy).angle_cw_deg
        if owner is not None
        else cmp_rot
    )
    if owner_id is not None:
        hit = pad_centers_side.get((comp.side, owner_id)) or pad_centers_any.get(
            owner_id
        )
        if hit is not None:
            return hit[0], hit[1], rot
    if owner is not None:
        dec = decompose_affine(owner.placement, 0, 0, ox, oy)
        return dec.tx_nm, dec.ty_nm, rot
    if pkg_raw is not None and 0 <= pin_num < len(pkg_raw.pins):
        pp = pkg_raw.pins[pin_num].placement
        xf = comp.placement
        wx = xf.a * pp.tx + xf.c * pp.ty + xf.tx
        wy = xf.b * pp.tx + xf.d * pp.ty + xf.ty
        return round(wx) - ox, round(wy) - oy, rot
    return cmp_pos[0], cmp_pos[1], rot


def _resolve_pin_net(
    cp: FabComponentPin,
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
) -> int:
    if isinstance(cp.net, str) and cp.net in net_to_idx:
        return net_to_idx[cp.net]
    if isinstance(cp.owner, str):
        owner = owners.get(cp.owner)
        if owner is not None and isinstance(owner.net, str) and owner.net in net_to_idx:
            return net_to_idx[owner.net]
    return 0


def _collect_owner_fids(
    owner_id: str | None,
    refs_by_source: Mapping[str, list[int]],
    eda_refs: Sequence[OdbFeatureRef],
    lyr_idx_map: Mapping[str, int],
    claimed: list[bool],
) -> tuple[OdbEdaFid, ...]:
    if owner_id is None:
        return ()
    fids: list[OdbEdaFid] = []
    for ref_idx in refs_by_source.get(owner_id, ()):
        if claimed[ref_idx]:
            continue
        claimed[ref_idx] = True
        ref = eda_refs[ref_idx]
        lyr_idx = lyr_idx_map.get(ref.layer_name)
        if lyr_idx is not None:
            fids.append(OdbEdaFid(ref.fid_type, lyr_idx, ref.f_num))
    fids.sort(key=lambda f: (f.lyr_num, f.f_num, f.fid_type))
    return tuple(fids)


@dataclass(slots=True)
class _CompLowerCtx:
    packages: Sequence[OdbEdaPkg]
    pkg_id_map: Mapping[str, int]
    raw_pkgs: Mapping[str, FabPackage]
    owners: Mapping[str, FabOwner]
    pad_centers_side: Mapping[tuple[str, str], tuple[int, int]]
    pad_centers_any: Mapping[str, tuple[int, int]]
    net_to_idx: Mapping[str, int]
    refs_by_source: Mapping[str, list[int]]
    eda_refs: Sequence[OdbFeatureRef]
    lyr_idx_map: Mapping[str, int]
    copper_odb_name: Mapping[str, str]
    claimed: list[bool]
    net_subnets: list[list[OdbEdaSubnet]]
    ox: int
    oy: int
    units: OdbUnits
    uids: OdbUidAlloc


def _lower_side_components(
    comps: Sequence[FabComponent],
    side_code: str,
    mirror_code: str,
    ctx: _CompLowerCtx,
) -> tuple[OdbComponent, ...]:
    out: list[OdbComponent] = []
    for cmp_idx, comp in enumerate(comps):
        pkg_key = (
            comp.package
            if isinstance(comp.package, str) and comp.package in ctx.pkg_id_map
            else f"__fallback__:{comp.footprint or 'UNKNOWN'}"
        )
        pkg_ref = ctx.pkg_id_map[pkg_key]
        pkg_pin_count = len(ctx.packages[pkg_ref].pins)
        raw_pkg = ctx.raw_pkgs.get(pkg_key)
        dec = decompose_affine(comp.placement, 0, 0, ctx.ox, ctx.oy)
        part_raw = (
            comp.comment
            if isinstance(comp.comment, str) and comp.comment.strip()
            else (comp.footprint or "UNKNOWN")
        )
        cmp_uid = ctx.uids.next_uid()
        tops = _lower_component_pins(
            comp,
            cmp_idx,
            side_code,
            mirror_code,
            pkg_pin_count,
            raw_pkg,
            (dec.tx_nm, dec.ty_nm),
            dec.angle_cw_deg,
            ctx,
        )
        out.append(
            OdbComponent(
                pkg_ref=pkg_ref,
                x_nm=dec.tx_nm,
                y_nm=dec.ty_nm,
                rot_deg=dec.angle_cw_deg,
                mirror=mirror_code,
                comp_name=sanitize_printable_token(comp.designator, fallback=comp.id),
                part_name=sanitize_printable_token(part_raw, fallback="UNKNOWN"),
                attrs=_cmp_attrs(
                    comp,
                    resolve_component_height_nm(comp),
                    ctx.copper_odb_name,
                    ctx.units,
                ),
                uid=cmp_uid,
                props=_cmp_props(comp),
                toeprints=tops,
            )
        )
    return tuple(out)


def _lower_component_pins(
    comp: FabComponent,
    cmp_idx: int,
    side_code: str,
    mirror_code: str,
    pkg_pin_count: int,
    raw_pkg: FabPackage | None,
    cmp_pos: tuple[int, int],
    cmp_rot: float,
    ctx: _CompLowerCtx,
) -> tuple[OdbToeprint, ...]:
    if pkg_pin_count == 0:
        return ()
    tops: list[OdbToeprint] = []
    for top_num, cp in enumerate(comp.pins):
        pin_num = (
            cp.package_pin
            if 0 <= cp.package_pin < pkg_pin_count
            else min(top_num, pkg_pin_count - 1)
        )
        px, py, prot = _resolve_pin_pos_and_rot(
            comp,
            cp,
            pin_num,
            raw_pkg,
            ctx.owners,
            ctx.pad_centers_side,
            ctx.pad_centers_any,
            cmp_pos,
            cmp_rot,
            ctx.ox,
            ctx.oy,
        )
        net_num = _resolve_pin_net(cp, ctx.owners, ctx.net_to_idx)
        owner_id = cp.owner if isinstance(cp.owner, str) else None
        fids = _collect_owner_fids(
            owner_id, ctx.refs_by_source, ctx.eda_refs, ctx.lyr_idx_map, ctx.claimed
        )
        subnet_num = len(ctx.net_subnets[net_num])
        ctx.net_subnets[net_num].append(
            OdbEdaSubnet("TOP", side_code, cmp_idx, top_num, fids)
        )
        tops.append(
            OdbToeprint(
                pin_num=pin_num,
                x_nm=px,
                y_nm=py,
                rot_deg=prot,
                mirror=mirror_code,
                net_num=net_num,
                subnet_num=subnet_num,
                name=sanitize_printable_token(cp.name, fallback=str(pin_num + 1)),
            )
        )
    return tuple(tops)


def _append_remaining_subnets(
    eda_refs: Sequence[OdbFeatureRef],
    claimed: Sequence[bool],
    via_owners: frozenset[str],
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
    lyr_idx_map: Mapping[str, int],
    net_subnets: list[list[OdbEdaSubnet]],
) -> None:
    via_groups: dict[tuple[int, str], list[OdbEdaFid]] = {}
    trc_groups: dict[int, list[OdbEdaFid]] = {}
    for ref_idx, ref in enumerate(eda_refs):
        if claimed[ref_idx]:
            continue
        lyr_idx = lyr_idx_map.get(ref.layer_name)
        if lyr_idx is None:
            continue
        net_num = _ref_net_num(ref, owners, net_to_idx)
        fid = OdbEdaFid(ref.fid_type, lyr_idx, ref.f_num)
        if ref.is_via or (ref.source is not None and ref.source in via_owners):
            key = (net_num, ref.source or f"__via_{ref_idx}")
            via_groups.setdefault(key, []).append(fid)
        else:
            trc_groups.setdefault(net_num, []).append(fid)
    for (net_num, _), fids in sorted(via_groups.items()):
        fids.sort(key=lambda f: (f.lyr_num, f.f_num, f.fid_type))
        net_subnets[net_num].append(OdbEdaSubnet("VIA", fids=tuple(fids)))
    for net_num, fids in sorted(trc_groups.items()):
        fids.sort(key=lambda f: (f.lyr_num, f.f_num, f.fid_type))
        net_subnets[net_num].append(OdbEdaSubnet("TRC", fids=tuple(fids)))


def _ref_net_num(
    ref: OdbFeatureRef,
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
) -> int:
    if ref.net_name and ref.net_name in net_to_idx:
        return net_to_idx[ref.net_name]
    if ref.source is not None:
        owner = owners.get(ref.source)
        if owner is not None and isinstance(owner.net, str) and owner.net in net_to_idx:
            return net_to_idx[owner.net]
    return 0


class _MaskSpatialGrid:
    """Fast O(1) cell-indexed spatial grid for soldermask opening exposure tests."""

    __slots__ = ("_cells", "_large")

    def __init__(self) -> None:
        self._cells: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
        self._large: list[tuple[int, int, int, int]] = []

    def add_box(self, box: tuple[int, int, int, int]) -> None:
        x0, y0, x1, y1 = box
        cx0, cy0 = x0 // _CELL_NM, y0 // _CELL_NM
        cx1, cy1 = x1 // _CELL_NM, y1 // _CELL_NM
        if (cx1 - cx0) > _MAX_GRID_SPAN or (cy1 - cy0) > _MAX_GRID_SPAN:
            self._large.append(box)
            return
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                self._cells.setdefault((cx, cy), []).append(box)

    def contains(self, x_nm: int, y_nm: int) -> bool:
        for x0, y0, x1, y1 in self._large:
            if x0 <= x_nm <= x1 and y0 <= y_nm <= y1:
                return True
        for x0, y0, x1, y1 in self._cells.get((x_nm // _CELL_NM, y_nm // _CELL_NM), ()):
            if x0 <= x_nm <= x1 and y0 <= y_nm <= y1:
                return True
        return False


def _world_shape_box(
    shape: GeomArea2D,
    placement: GeomAffine2D | UnsetType,
    ox: int,
    oy: int,
) -> tuple[int, int, int, int] | None:
    xf = _IDENTITY if isinstance(placement, UnsetType) else placement
    if isinstance(shape, GeomDisk2D):
        dec = decompose_affine(xf, shape.center.x, shape.center.y, ox, oy)
        r = shape.radius
        return (dec.tx_nm - r, dec.ty_nm - r, dec.tx_nm + r, dec.ty_nm + r)
    local = _shape_bounds_nm(shape)
    if local is None:
        return None
    lx0, ly0, lx1, ly1 = local
    corners = ((lx0, ly0), (lx1, ly0), (lx1, ly1), (lx0, ly1))
    xs = [round(xf.a * x + xf.c * y + xf.tx) - ox for x, y in corners]
    ys = [round(xf.b * x + xf.d * y + xf.ty) - oy for x, y in corners]
    return (min(xs), min(ys), max(xs), max(ys))


def _populate_mask_lands_and_areas(
    grid: _MaskSpatialGrid, items: FabLayerItems, ox: int, oy: int
) -> None:
    if not isinstance(items.lands, UnsetType):
        for land in items.lands:
            box = _world_shape_box(land.shape, land.placement, ox, oy)
            if box is not None:
                grid.add_box(box)
    if not isinstance(items.areas, UnsetType):
        for area in items.areas:
            if area.kind == "named_region":
                continue
            box = _world_shape_box(area.shape, area.placement, ox, oy)
            if box is not None:
                grid.add_box(box)


def _populate_mask_grid(
    grid: _MaskSpatialGrid, items: FabLayerItems, ox: int, oy: int
) -> None:
    _populate_mask_lands_and_areas(grid, items, ox, oy)
    if isinstance(items.strokes, UnsetType):
        return
    for stroke in items.strokes:
        pts = stroke.shape.path.points
        if len(pts) == 2 and stroke.shape.width > 0:
            hw = (stroke.shape.width + 1) // 2
            x0 = min(pts[0].x, pts[1].x) - ox - hw
            y0 = min(pts[0].y, pts[1].y) - oy - hw
            x1 = max(pts[0].x, pts[1].x) - ox + hw
            y1 = max(pts[0].y, pts[1].y) - oy + hw
            grid.add_box((x0, y0, x1, y1))


def _build_mask_grids(
    view: FabView, ox: int, oy: int
) -> tuple[_MaskSpatialGrid, _MaskSpatialGrid]:
    top_grid = _MaskSpatialGrid()
    bot_grid = _MaskSpatialGrid()
    for layer in view.layers():
        if layer.role != "solder_mask":
            continue
        if layer.side == "top":
            _populate_mask_grid(top_grid, view.layer(layer.key), ox, oy)
        elif layer.side == "bottom":
            _populate_mask_grid(bot_grid, view.layer(layer.key), ox, oy)
    return top_grid, bot_grid


def _find_side_key(conductors: Sequence[FabLayer], side: str) -> str | None:
    for lyr in conductors:
        if lyr.side == side:
            return lyr.key
    return None


def _outer_copper_keys(layers: Sequence[FabLayer]) -> tuple[str | None, str | None]:
    conductors = [lyr for lyr in layers if lyr.role == "conductor"]
    top_key = _find_side_key(conductors, "top")
    bot_key = _find_side_key(conductors, "bottom")
    if top_key is None and conductors:
        top_key = conductors[0].key
    if bot_key is None and len(conductors) >= 2:
        bot_key = conductors[-1].key
    return top_key, bot_key


def _hole_center_nm(hole: FabHole, ox: int, oy: int) -> tuple[int, int] | None:
    drill = hole.drill
    if isinstance(drill, FabDrill) and not isinstance(drill.rout, UnsetType):
        p0, p1 = drill.rout
        return (p0.x + p1.x) // 2 - ox, (p0.y + p1.y) // 2 - oy
    center = getattr(hole.shape, "center", None)
    if center is None:
        return None
    xf = hole.placement
    if isinstance(xf, GeomAffine2D):
        wx = xf.a * center.x + xf.c * center.y + xf.tx
        wy = xf.b * center.x + xf.d * center.y + xf.ty
        return round(wx) - ox, round(wy) - oy
    return center.x - ox, center.y - oy


def _span_touches(span_keys: tuple[str, str], target: str | None) -> bool:
    return target is not None and target in span_keys


def _hole_cadnet_side(
    span_keys: tuple[str, str],
    top_key: str | None,
    bot_key: str | None,
    copper_uid: Mapping[str, int],
    pos: tuple[int, int],
    top_grid: _MaskSpatialGrid,
    bot_grid: _MaskSpatialGrid,
) -> tuple[str, bool, int | None] | None:
    touches_top = _span_touches(span_keys, top_key)
    touches_bot = _span_touches(span_keys, bot_key)
    if touches_top and touches_bot:
        exposed = top_grid.contains(pos[0], pos[1]) or bot_grid.contains(pos[0], pos[1])
        return ("B", exposed, None)
    if touches_top:
        return ("T", top_grid.contains(pos[0], pos[1]), None)
    if touches_bot:
        return ("D", bot_grid.contains(pos[0], pos[1]), None)
    s_key, e_key = span_keys
    lyr_uid = copper_uid.get(s_key) or copper_uid.get(e_key)
    return ("I", False, lyr_uid) if lyr_uid is not None else None


def _hole_to_cadnet_point(
    hole: FabHole,
    pairs: Mapping[int, object],
    top_key: str | None,
    bot_key: str | None,
    copper_uid: Mapping[str, int],
    top_grid: _MaskSpatialGrid,
    bot_grid: _MaskSpatialGrid,
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
    ox: int,
    oy: int,
    units: OdbUnits,
) -> tuple[OdbCadnetPoint, str | None] | None:
    if not isinstance(hole.within, UnsetType) or not hole.plated:
        return None
    if not isinstance(hole.drill, FabDrill) or hole.drill.tool <= 0:
        return None
    pair = pairs.get(hole.drill_pair)
    if pair is None:
        return None
    pos = _hole_center_nm(hole, ox, oy)
    if pos is None:
        return None
    span_keys = getattr(pair, "span_keys")
    side_info = _hole_cadnet_side(
        span_keys, top_key, bot_key, copper_uid, pos, top_grid, bot_grid
    )
    if side_info is None:
        return None
    side, exposed, lyr_uid = side_info
    pt = OdbCadnetPoint(
        net_num=_hole_net_num(hole, owners, net_to_idx),
        radius_str=format_coord(hole.drill.tool // 2, units),
        x_nm=pos[0],
        y_nm=pos[1],
        side=side,
        exposed=exposed,
        is_via=(hole.role == "via"),
        layer_uid=lyr_uid,
    )
    src = hole.source if isinstance(hole.source, str) else None
    return pt, src


def _lower_cadnet(
    view: FabView,
    net_entries: Sequence[tuple[str, int]],
    net_to_idx: Mapping[str, int],
    owners: Mapping[str, FabOwner],
    copper_uid: Mapping[str, int],
    ox: int,
    oy: int,
    units: OdbUnits,
) -> OdbCadnet:
    top_grid, bot_grid = _build_mask_grids(view, ox, oy)
    top_key, bot_key = _outer_copper_keys(view.layers())
    pairs = {pair.id: pair for pair in view.drill_pairs()}
    points: list[OdbCadnetPoint] = []
    emitted_sources: set[str] = set()
    for hole in view.holes():
        res = _hole_to_cadnet_point(
            hole,
            pairs,
            top_key,
            bot_key,
            copper_uid,
            top_grid,
            bot_grid,
            owners,
            net_to_idx,
            ox,
            oy,
            units,
        )
        if res is not None:
            pt, src = res
            points.append(pt)
            if src is not None:
                emitted_sources.add(src)
    _append_smd_cadnet_points(
        view,
        top_key,
        bot_key,
        copper_uid,
        top_grid,
        bot_grid,
        emitted_sources,
        owners,
        net_to_idx,
        ox,
        oy,
        points,
    )
    deduped = _dedupe_cadnet_points(points)
    return OdbCadnet(
        units=units,
        nets=tuple((idx, name) for idx, (name, _) in enumerate(net_entries)),
        points=deduped,
    )


def _hole_net_num(
    hole: FabHole,
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
) -> int:
    if isinstance(hole.net, str) and hole.net in net_to_idx:
        return net_to_idx[hole.net]
    if isinstance(hole.source, str):
        owner = owners.get(hole.source)
        if owner is not None and isinstance(owner.net, str) and owner.net in net_to_idx:
            return net_to_idx[owner.net]
    return 0


def _shape_local_center(shape: GeomArea2D) -> tuple[int, int]:
    if isinstance(shape, GeomPlanarRegion) and shape.outer.points:
        xs = [p.x for p in shape.outer.points]
        ys = [p.y for p in shape.outer.points]
        return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
    center = getattr(shape, "center", None)
    if center is not None:
        return int(center.x), int(center.y)
    return 0, 0


def _append_layer_smd_cadnet_points(
    layer_key: str,
    lands: Sequence[object],
    top_key: str | None,
    bot_key: str | None,
    copper_uid: Mapping[str, int],
    top_grid: _MaskSpatialGrid,
    bot_grid: _MaskSpatialGrid,
    emitted_sources: set[str],
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
    ox: int,
    oy: int,
    points: list[OdbCadnetPoint],
) -> None:
    for land in lands:
        if getattr(land, "role") not in ("smd_pad", "plated_pad"):
            continue
        raw_src = getattr(land, "source")
        src = raw_src if isinstance(raw_src, str) else None
        if src is not None and src in emitted_sources:
            continue
        raw_xf = getattr(land, "placement")
        xf = _IDENTITY if isinstance(raw_xf, UnsetType) else raw_xf
        lcx, lcy = _shape_local_center(getattr(land, "shape"))
        dec = decompose_affine(xf, lcx, lcy, ox, oy)
        side, exposed, lyr_uid = _land_cadnet_side(
            layer_key,
            top_key,
            bot_key,
            copper_uid,
            (dec.tx_nm, dec.ty_nm),
            top_grid,
            bot_grid,
        )
        if side is None:
            continue
        net_num = _land_net_num(getattr(land, "net"), src, owners, net_to_idx)
        points.append(
            OdbCadnetPoint(
                net_num=net_num,
                radius_str=_CADNET_SMD_RADIUS,
                x_nm=dec.tx_nm,
                y_nm=dec.ty_nm,
                side=side,
                exposed=exposed,
                is_via=False,
                layer_uid=lyr_uid,
            )
        )


def _append_smd_cadnet_points(
    view: FabView,
    top_key: str | None,
    bot_key: str | None,
    copper_uid: Mapping[str, int],
    top_grid: _MaskSpatialGrid,
    bot_grid: _MaskSpatialGrid,
    emitted_sources: set[str],
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
    ox: int,
    oy: int,
    points: list[OdbCadnetPoint],
) -> None:
    for layer in view.layers():
        if layer.role != "conductor":
            continue
        items = view.layer(layer.key)
        if isinstance(items.lands, UnsetType):
            continue
        _append_layer_smd_cadnet_points(
            layer.key,
            items.lands,
            top_key,
            bot_key,
            copper_uid,
            top_grid,
            bot_grid,
            emitted_sources,
            owners,
            net_to_idx,
            ox,
            oy,
            points,
        )


def _land_cadnet_side(
    layer_key: str,
    top_key: str | None,
    bot_key: str | None,
    copper_uid: Mapping[str, int],
    pos: tuple[int, int],
    top_grid: _MaskSpatialGrid,
    bot_grid: _MaskSpatialGrid,
) -> tuple[str | None, bool, int | None]:
    if layer_key == top_key:
        return ("T", top_grid.contains(pos[0], pos[1]), None)
    if layer_key == bot_key:
        return ("D", bot_grid.contains(pos[0], pos[1]), None)
    uid = copper_uid.get(layer_key)
    return ("I", False, uid) if uid is not None else (None, False, None)


def _land_net_num(
    land_net: str | UnsetType,
    src: str | None,
    owners: Mapping[str, FabOwner],
    net_to_idx: Mapping[str, int],
) -> int:
    if isinstance(land_net, str) and land_net in net_to_idx:
        return net_to_idx[land_net]
    if src is not None:
        owner = owners.get(src)
        if owner is not None and isinstance(owner.net, str) and owner.net in net_to_idx:
            return net_to_idx[owner.net]
    return 0


def _dedupe_cadnet_points(points: list[OdbCadnetPoint]) -> tuple[OdbCadnetPoint, ...]:
    ordered = sorted(
        points,
        key=lambda p: (
            p.net_num,
            p.side,
            p.x_nm,
            p.y_nm,
            p.is_via,
            p.layer_uid or 0,
            p.radius_str,
        ),
    )
    out: list[OdbCadnetPoint] = []
    seen: set[tuple[int, str, int, int, bool, int]] = set()
    for pt in ordered:
        key = (pt.net_num, pt.side, pt.x_nm, pt.y_nm, pt.is_via, pt.layer_uid or 0)
        if key not in seen:
            seen.add(key)
            out.append(pt)
    return tuple(out)


def _plan_comp_matrix_layer(
    name: str, names: NameAllocator, uids: OdbUidAlloc
) -> PlannedLayer:
    odb_name = names.allocate(name, fallback=name)
    return PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="COMPONENT",
        add_type="",
        polarity="POSITIVE",
        form="",
        source_keys=(),
        attrs=(),
    )


def _index_eda_layers(
    ordered_planned: Sequence[PlannedLayer],
    step_layers: Sequence[OdbFeatureLayer],
    top_copper_odb: str | None,
    bot_copper_odb: str | None,
) -> tuple[
    tuple[str, ...],
    dict[str, int],
    list[OdbFeatureRef],
    dict[str, list[int]],
    dict[tuple[str, str], tuple[int, int]],
    dict[str, tuple[int, int]],
]:
    eda_lyr_names: list[str] = []
    lyr_idx_map: dict[str, int] = {}
    eda_refs: list[OdbFeatureRef] = []
    refs_by_source: dict[str, list[int]] = {}
    pad_centers_side: dict[tuple[str, str], tuple[int, int]] = {}
    pad_centers_any: dict[str, tuple[int, int]] = {}
    for planned, layer in zip(ordered_planned, step_layers, strict=True):
        if planned.layer_type not in _EDA_LAYER_TYPES:
            continue
        lyr_idx_map[layer.name] = len(eda_lyr_names)
        eda_lyr_names.append(layer.name)
        for ref in layer.feature_refs:
            r_idx = len(eda_refs)
            eda_refs.append(ref)
            if ref.source is not None:
                refs_by_source.setdefault(ref.source, []).append(r_idx)
            if ref.is_pad and ref.center_nm is not None and ref.source is not None:
                pad_centers_any.setdefault(ref.source, ref.center_nm)
                if layer.name == top_copper_odb:
                    pad_centers_side.setdefault(("top", ref.source), ref.center_nm)
                if layer.name == bot_copper_odb:
                    pad_centers_side.setdefault(("bottom", ref.source), ref.center_nm)
    return (
        tuple(eda_lyr_names),
        lyr_idx_map,
        eda_refs,
        refs_by_source,
        pad_centers_side,
        pad_centers_any,
    )


def _copper_uid_map(
    ordered_planned: Sequence[PlannedLayer],
    copper_odb_name: Mapping[str, str],
) -> dict[str, int]:
    odb_to_uid = {p.odb_name: p.uid for p in ordered_planned}
    return {
        key: odb_to_uid[odb_name]
        for key, odb_name in copper_odb_name.items()
        if odb_name in odb_to_uid
    }


def _sorted_side_comps(view: FabView, side: str) -> list[FabComponent]:
    return sorted(
        (c for c in view.components() if c.side == side),
        key=lambda c: (c.designator, c.id),
    )


def _build_comp_layers(
    top_planned: PlannedLayer | None,
    bot_planned: PlannedLayer | None,
    top_comps: Sequence[FabComponent],
    bot_comps: Sequence[FabComponent],
    units: OdbUnits,
    ctx: _CompLowerCtx,
) -> tuple[OdbCompLayer, ...]:
    layers: list[OdbCompLayer] = []
    if top_planned is not None:
        layers.append(
            OdbCompLayer(
                name=top_planned.odb_name,
                units=units,
                components=_lower_side_components(top_comps, "T", "N", ctx),
            )
        )
    if bot_planned is not None:
        layers.append(
            OdbCompLayer(
                name=bot_planned.odb_name,
                units=units,
                components=_lower_side_components(bot_comps, "B", "M", ctx),
            )
        )
    return tuple(layers)


def _build_eda_data(
    view: FabView,
    eda_lyr_names: tuple[str, ...],
    eda_refs: Sequence[OdbFeatureRef],
    net_entries: Sequence[tuple[str, int]],
    net_subnets: Sequence[Sequence[OdbEdaSubnet]],
    packages: Sequence[OdbEdaPkg],
    units: OdbUnits,
) -> OdbEdaData | None:
    if not (view.nets() or view.components() or eda_refs):
        return None
    eda_nets = tuple(
        OdbEdaNet(name=name, uid=uid, subnets=tuple(subnets))
        for (name, uid), subnets in zip(net_entries, net_subnets, strict=True)
    )
    return OdbEdaData(
        units=units,
        layers=eda_lyr_names,
        nets=eda_nets,
        packages=tuple(packages),
    )


def _view_lookup_tables(
    view: FabView,
) -> tuple[
    dict[str, FabPadstack],
    dict[str, FabOwner],
    frozenset[str],
    dict[str, FabPackage],
]:
    padstacks = {ps.id: ps for ps in view.padstacks()}
    owners = {o.id: o for o in view.owners()}
    via_owners = frozenset(o.id for o in owners.values() if o.kind == "via")
    raw_pkgs = {p.id: p for p in view.packages()}
    return padstacks, owners, via_owners, raw_pkgs


def _tie_group_net_uids(
    view: FabView,
    net_entries: Sequence[tuple[str, int]],
    net_to_idx: Mapping[str, int],
) -> set[int]:
    groups: dict[str, set[int]] = {}
    for net in view.nets():
        if isinstance(net.tie, str) and net.tie and net.name in net_to_idx:
            uid = net_entries[net_to_idx[net.name]][1]
            groups.setdefault(net.tie, set()).add(uid)
    tied: set[int] = set()
    for uids_set in groups.values():
        if len(uids_set) >= 2:
            tied.update(uids_set)
    return tied


def _index_bridge_refs_by_comp(
    eda_refs: Sequence[OdbFeatureRef],
    comp_ids: set[str],
    lyr_idx_map: Mapping[str, int],
) -> dict[str, tuple[list[OdbEdaFid], list[OdbEdaFid]]]:
    by_comp: dict[str, tuple[list[OdbEdaFid], list[OdbEdaFid]]] = {}
    for ref in eda_refs:
        if (
            ref.component is None
            or ref.component not in comp_ids
            or ref.fid_type != "C"
        ):
            continue
        lyr_idx = lyr_idx_map.get(ref.layer_name)
        if lyr_idx is None:
            continue
        non_pads, pads = by_comp.setdefault(ref.component, ([], []))
        fid = OdbEdaFid("C", lyr_idx, ref.f_num)
        if ref.is_pad:
            pads.append(fid)
        else:
            non_pads.append(fid)
    return by_comp


def _bridge_fids_for_component(
    comp_id: str,
    by_comp: Mapping[str, tuple[list[OdbEdaFid], list[OdbEdaFid]]],
) -> list[OdbEdaFid]:
    bucket = by_comp.get(comp_id)
    if bucket is None:
        return []
    non_pads, pads = bucket
    if non_pads:
        non_pads.sort(key=lambda f: (f.lyr_num, f.f_num))
        return non_pads
    pads.sort(key=lambda f: (f.lyr_num, f.f_num))
    return pads[:1]


def _component_tied_net_uids(
    comp: FabComponent,
    net_entries: Sequence[tuple[str, int]],
    net_to_idx: Mapping[str, int],
    owners: Mapping[str, FabOwner],
    tied_uids: set[int],
) -> tuple[int, ...]:
    found: set[int] = set()
    for cp in comp.pins:
        net_idx = _resolve_pin_net(cp, owners, net_to_idx)
        if net_idx > 0 and net_entries[net_idx][1] in tied_uids:
            found.add(net_entries[net_idx][1])
    return tuple(sorted(found))


def _collect_shortf_records(
    nt_comps: Sequence[FabComponent],
    by_comp: Mapping[str, tuple[list[OdbEdaFid], list[OdbEdaFid]]],
    net_entries: Sequence[tuple[str, int]],
    net_to_idx: Mapping[str, int],
    owners: Mapping[str, FabOwner],
    tied_uids: set[int],
    uids: OdbUidAlloc,
) -> list[OdbShortfRecord]:
    records: list[OdbShortfRecord] = []
    for comp in nt_comps:
        pin_uids = _component_tied_net_uids(
            comp, net_entries, net_to_idx, owners, tied_uids
        )
        if len(pin_uids) < 2:
            continue
        for fid in _bridge_fids_for_component(comp.id, by_comp):
            records.append(
                OdbShortfRecord(net_uids=pin_uids, uid=uids.next_uid(), fid=fid)
            )
    return records


def _lower_shortf(
    view: FabView,
    eda_data: OdbEdaData | None,
    eda_lyr_names: tuple[str, ...],
    eda_refs: Sequence[OdbFeatureRef],
    lyr_idx_map: Mapping[str, int],
    net_entries: Sequence[tuple[str, int]],
    net_to_idx: Mapping[str, int],
    owners: Mapping[str, FabOwner],
    units: OdbUnits,
    uids: OdbUidAlloc,
) -> OdbShortf | None:
    if eda_data is None:
        return None
    tied_uids = _tie_group_net_uids(view, net_entries, net_to_idx)
    if not tied_uids:
        return None
    nt_comps = sorted(
        (c for c in view.components() if c.kind in ("net_tie", "net_tie_bom")),
        key=lambda c: c.id,
    )
    if not nt_comps:
        return None
    by_comp = _index_bridge_refs_by_comp(
        eda_refs, {c.id for c in nt_comps}, lyr_idx_map
    )
    records = _collect_shortf_records(
        nt_comps, by_comp, net_entries, net_to_idx, owners, tied_uids, uids
    )
    if not records:
        return None
    return OdbShortf(units=units, layers=eda_lyr_names, records=tuple(records))


def lower_eda(
    view: FabView,
    ordered_planned: Sequence[PlannedLayer],
    step_layers: Sequence[OdbFeatureLayer],
    copper_odb_name: Mapping[str, str],
    ox: int,
    oy: int,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> LoweredEda:
    """Lower ``comp_+_top``/``comp_+_bot``, ``eda/data``, ``eda/shortf``, and ``cadnet``."""

    top_cu_key, bot_cu_key = _outer_copper_keys(view.layers())
    top_cu_odb = copper_odb_name.get(top_cu_key) if top_cu_key else None
    bot_cu_odb = copper_odb_name.get(bot_cu_key) if bot_cu_key else None
    copper_uid = _copper_uid_map(ordered_planned, copper_odb_name)

    (
        eda_lyr_names,
        lyr_idx_map,
        eda_refs,
        refs_by_source,
        pad_centers_side,
        pad_centers_any,
    ) = _index_eda_layers(ordered_planned, step_layers, top_cu_odb, bot_cu_odb)

    top_comps = _sorted_side_comps(view, "top")
    bot_comps = _sorted_side_comps(view, "bottom")
    top_planned = (
        _plan_comp_matrix_layer("comp_+_top", names, uids) if top_comps else None
    )
    bot_planned = (
        _plan_comp_matrix_layer("comp_+_bot", names, uids) if bot_comps else None
    )

    padstacks, owners, via_owners, raw_pkgs = _view_lookup_tables(view)

    packages, pkg_id_map = _lower_packages(view, padstacks, units, uids)
    net_entries, net_to_idx = _collect_net_table(view, eda_refs, uids)
    net_subnets: list[list[OdbEdaSubnet]] = [[] for _ in net_entries]
    claimed = [False] * len(eda_refs)

    ctx = _CompLowerCtx(
        packages=packages,
        pkg_id_map=pkg_id_map,
        raw_pkgs=raw_pkgs,
        owners=owners,
        pad_centers_side=pad_centers_side,
        pad_centers_any=pad_centers_any,
        net_to_idx=net_to_idx,
        refs_by_source=refs_by_source,
        eda_refs=eda_refs,
        lyr_idx_map=lyr_idx_map,
        copper_odb_name=copper_odb_name,
        claimed=claimed,
        net_subnets=net_subnets,
        ox=ox,
        oy=oy,
        units=units,
        uids=uids,
    )
    comp_layers = _build_comp_layers(
        top_planned, bot_planned, top_comps, bot_comps, units, ctx
    )
    _append_remaining_subnets(
        eda_refs, claimed, via_owners, owners, net_to_idx, lyr_idx_map, net_subnets
    )
    eda_data = _build_eda_data(
        view, eda_lyr_names, eda_refs, net_entries, net_subnets, packages, units
    )
    shortf = _lower_shortf(
        view,
        eda_data,
        eda_lyr_names,
        eda_refs,
        lyr_idx_map,
        net_entries,
        net_to_idx,
        owners,
        units,
        uids,
    )
    cadnet = _lower_cadnet(
        view, net_entries, net_to_idx, owners, copper_uid, ox, oy, units
    )
    return LoweredEda(
        top_planned=top_planned,
        bot_planned=bot_planned,
        comp_layers=comp_layers,
        eda=eda_data,
        cadnet=cadnet,
        shortf=shortf,
    )


__all__ = ["LoweredEda", "lower_eda"]
