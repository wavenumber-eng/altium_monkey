"""1-level ``STEP-REPEAT`` panel hierarchy, unified matrix alignment, and flip gating."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.geom.generated import GeomAffine2D

from .geometry import decompose_affine
from .matrix import PlannedLayer
from .model import (
    OdbArc,
    OdbCadnet,
    OdbCadnetPoint,
    OdbCompLayer,
    OdbContour,
    OdbContourSeg,
    OdbEdaData,
    OdbFeature,
    OdbFeatureLayer,
    OdbFeatureRef,
    OdbLine,
    OdbPad,
    OdbSegArc,
    OdbSegLine,
    OdbShortf,
    OdbStep,
    OdbStepRepeat,
    OdbSurface,
    OdbUidAlloc,
)
from .naming import NameAllocator

_IDENTITY = GeomAffine2D(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_ZERO_ANGLE_EPS = 1e-5
_GRID_TOL_NM = 10
_GEOM_ROLES = frozenset(
    {
        "conductor",
        "plane_copper",
        "solder_mask",
        "paste",
        "silkscreen",
        "mechanical",
        "keepout",
    }
)


@dataclass(frozen=True, slots=True)
class FlattenedRepeat:
    """One leaf or content-bearing repeat flattened to root coordinates."""

    step_id: str
    view: FabView
    placement: GeomAffine2D


@dataclass(frozen=True, slots=True)
class ResolvedPlacement:
    """One resolved 1-level ``STEP-REPEAT`` instance in root ODB++ coordinates."""

    step_name: str
    x_nm: int
    y_nm: int
    angle_deg: float
    flip: bool
    mirror: bool


def compose_affine(outer: GeomAffine2D, inner: GeomAffine2D) -> GeomAffine2D:
    """Compose ``outer(inner(p))`` for column-vector ``GeomAffine2D`` transforms."""

    return GeomAffine2D(
        a=outer.a * inner.a + outer.c * inner.b,
        b=outer.b * inner.a + outer.d * inner.b,
        c=outer.a * inner.c + outer.c * inner.d,
        d=outer.b * inner.c + outer.d * inner.d,
        tx=outer.a * inner.tx + outer.c * inner.ty + outer.tx,
        ty=outer.b * inner.tx + outer.d * inner.ty + outer.ty,
    )


def step_has_own_geometry(view: FabView) -> bool:
    """Return True when ``view`` owns features or drilled holes outside its repeats."""

    if view.holes() or view.counterholes():
        return True
    for layer in view.layers():
        if layer.role not in _GEOM_ROLES:
            continue
        items = view.layer(layer.key)
        for grp in (items.lands, items.areas, items.strokes, items.clears):
            if not isinstance(grp, UnsetType) and len(grp) > 0:
                return True
    return False


def _resolve_child(
    root_view: FabView,
    parent_view: FabView,
    step: str,
) -> FabView | None:
    child = root_view.child(step)
    if child is not None:
        return child
    return parent_view.child(step)


def _walk_repeats(
    root_view: FabView,
    parent_view: FabView,
    parent_to_root: GeomAffine2D,
    active: frozenset[str],
    out: list[FlattenedRepeat],
) -> None:
    for rep in parent_view.repeats():
        if rep.step in active:
            continue
        child_view = _resolve_child(root_view, parent_view, rep.step)
        if child_view is None:
            continue
        composed = compose_affine(parent_to_root, rep.placement)
        sub_repeats = child_view.repeats()
        if not sub_repeats or step_has_own_geometry(child_view):
            out.append(FlattenedRepeat(rep.step, child_view, composed))
        if sub_repeats:
            _walk_repeats(root_view, child_view, composed, active | {rep.step}, out)


def collect_flattened_repeats(root_view: FabView) -> tuple[FlattenedRepeat, ...]:
    """Recursively flatten any multi-level repeats to 1 legal ``STEP-REPEAT`` level."""

    if not root_view.repeats():
        return ()
    out: list[FlattenedRepeat] = []
    _walk_repeats(
        root_view, root_view, _IDENTITY, frozenset({root_view.board().step}), out
    )
    return tuple(out)


def _surface_side_key(planned: PlannedLayer) -> str:
    if planned.side in ("top", "bottom"):
        return planned.side
    return planned.odb_name


def _copper_base_key(planned: PlannedLayer) -> str:
    if planned.base_key:
        return planned.base_key
    if planned.source_keys:
        return planned.source_keys[0]
    return planned.odb_name


def _drill_kind_tag(planned: PlannedLayer) -> str:
    if planned.add_type == "BACKDRILL":
        return "backdrill"
    if planned.add_type == "DUAL_DIAMETER":
        if "top" in planned.odb_name:
            return "counterhole_top"
        if "bottom" in planned.odb_name:
            return "counterhole_bottom"
        return "counterhole"
    plated_tag = "np" if "non_plated" in planned.odb_name else "p"
    if planned.odb_name.startswith("microvia_"):
        return f"microvia_{plated_tag}"
    return f"drill_{plated_tag}"


def semantic_layer_key(
    planned: PlannedLayer,
    diel_ordinal: int,
    copper_remap: Mapping[str, str],
) -> tuple[str, ...]:
    """Canonical cross-step slot key matching equivalent layers across panel steps."""

    ltype = planned.layer_type
    if ltype == "COMPONENT":
        return ("comp", planned.odb_name)
    if ltype in ("SILK_SCREEN", "SOLDER_PASTE", "SOLDER_MASK"):
        return ("surf", ltype, planned.add_type, _surface_side_key(planned))
    if ltype in ("SIGNAL", "POWER_GROUND", "MIXED"):
        return ("cu", _copper_base_key(planned))
    if ltype == "DIELECTRIC":
        return ("diel", str(diel_ordinal))
    if ltype == "DRILL":
        s_name = copper_remap.get(planned.start_name, planned.start_name)
        e_name = copper_remap.get(planned.end_name, planned.end_name)
        return ("drill", _drill_kind_tag(planned), s_name, e_name)
    if ltype == "ROUT":
        return ("rout",)
    if ltype == "MASK":
        return ("mask", planned.add_type)
    doc_key = planned.source_keys[0] if planned.source_keys else planned.odb_name
    return ("doc", doc_key)


class UnifiedMatrix:
    """Shared cross-step ``matrix/matrix`` registry preserving canonical section order."""

    def __init__(self, names: NameAllocator) -> None:
        self._names = names
        self._by_key: dict[tuple[str, ...], PlannedLayer] = {}
        self.comp_top: list[PlannedLayer] = []
        self.buildup: list[PlannedLayer] = []
        self.drills: list[PlannedLayer] = []
        self.routs: list[PlannedLayer] = []
        self.masks: list[PlannedLayer] = []
        self.documents: list[PlannedLayer] = []
        self.comp_bot: list[PlannedLayer] = []

    def _append_section(self, planned: PlannedLayer) -> None:
        ltype = planned.layer_type
        if ltype == "COMPONENT":
            if planned.odb_name == "comp_+_top":
                self.comp_top.append(planned)
            else:
                self.comp_bot.append(planned)
        elif ltype == "DRILL":
            self.drills.append(planned)
        elif ltype == "ROUT":
            self.routs.append(planned)
        elif ltype == "MASK":
            self.masks.append(planned)
        elif ltype == "DOCUMENT":
            self.documents.append(planned)
        else:
            self.buildup.append(planned)

    def register_root(self, planned_layers: Sequence[PlannedLayer]) -> None:
        """Seed registry with root step layers in exact original order."""

        diel_idx = 0
        for pl in planned_layers:
            cur_diel = diel_idx
            if pl.layer_type == "DIELECTRIC":
                diel_idx += 1
            key = semantic_layer_key(pl, cur_diel, {})
            self._by_key[key] = pl
            self._append_section(pl)

    def merge_child(
        self,
        child_planned: Sequence[PlannedLayer],
        uids: OdbUidAlloc,
    ) -> tuple[dict[str, str], dict[int, int]]:
        """Map child layers onto unified names/UIDs, adding any new layers cleanly."""

        name_map: dict[str, str] = {}
        uid_map: dict[int, int] = {}
        copper_remap: dict[str, str] = {}
        diel_idx = 0
        for pl in child_planned:
            cur_diel = diel_idx
            if pl.layer_type == "DIELECTRIC":
                diel_idx += 1
            key = semantic_layer_key(pl, cur_diel, copper_remap)
            existing = self._by_key.get(key)
            if existing is not None:
                name_map[pl.odb_name] = existing.odb_name
                uid_map[pl.uid] = existing.uid
                if pl.layer_type in ("SIGNAL", "POWER_GROUND", "MIXED"):
                    copper_remap[pl.odb_name] = existing.odb_name
                continue
            new_name = self._names.allocate(pl.odb_name, fallback=pl.odb_name)
            new_start = copper_remap.get(pl.start_name, pl.start_name)
            new_end = copper_remap.get(pl.end_name, pl.end_name)
            added = replace(
                pl,
                odb_name=new_name,
                uid=uids.next_uid(),
                start_name=new_start,
                end_name=new_end,
            )
            self._by_key[key] = added
            self._append_section(added)
            name_map[pl.odb_name] = added.odb_name
            uid_map[pl.uid] = added.uid
            if pl.layer_type in ("SIGNAL", "POWER_GROUND", "MIXED"):
                copper_remap[pl.odb_name] = added.odb_name
        return name_map, uid_map

    def ordered_layers(self) -> tuple[PlannedLayer, ...]:
        """Return all unified layers in canonical ODB++ matrix order."""

        return tuple(
            [
                *self.comp_top,
                *self.buildup,
                *self.drills,
                *self.routs,
                *self.masks,
                *self.documents,
                *self.comp_bot,
            ]
        )


def _remap_eda(
    eda: OdbEdaData | None, name_map: Mapping[str, str]
) -> OdbEdaData | None:
    if eda is None:
        return None
    return replace(eda, layers=tuple(name_map.get(n, n) for n in eda.layers))


def _remap_shortf(
    shortf: OdbShortf | None, name_map: Mapping[str, str]
) -> OdbShortf | None:
    if shortf is None:
        return None
    return replace(shortf, layers=tuple(name_map.get(n, n) for n in shortf.layers))


def _remap_cadnet(
    cadnet: OdbCadnet | None, uid_map: Mapping[int, int]
) -> OdbCadnet | None:
    if cadnet is None:
        return None
    points = tuple(
        OdbCadnetPoint(
            net_num=pt.net_num,
            radius_str=pt.radius_str,
            x_nm=pt.x_nm,
            y_nm=pt.y_nm,
            side=pt.side,
            exposed=pt.exposed,
            is_via=pt.is_via,
            layer_uid=uid_map.get(pt.layer_uid, pt.layer_uid)
            if pt.layer_uid is not None
            else None,
        )
        for pt in cadnet.points
    )
    return replace(cadnet, points=points)


def remap_step(
    step: OdbStep,
    name_map: Mapping[str, str],
    uid_map: Mapping[int, int],
) -> OdbStep:
    """Rewrite a child step's layer names and layer UIDs to match unified matrix."""

    layers = tuple(
        replace(
            lyr,
            name=name_map.get(lyr.name, lyr.name),
            feature_refs=tuple(
                OdbFeatureRef(
                    layer_name=name_map.get(r.layer_name, r.layer_name),
                    fid_type=r.fid_type,
                    f_num=r.f_num,
                    net_name=r.net_name,
                    source=r.source,
                    component=r.component,
                    pin=r.pin,
                    is_via=r.is_via,
                    is_pad=r.is_pad,
                    center_nm=r.center_nm,
                )
                for r in lyr.feature_refs
            ),
        )
        for lyr in step.layers
    )
    comp_layers = tuple(
        replace(cl, name=name_map.get(cl.name, cl.name)) for cl in step.comp_layers
    )
    zones = tuple(
        replace(z, layer_uids=tuple(uid_map.get(u, u) for u in z.layer_uids))
        for z in step.zones
    )
    return replace(
        step,
        layers=layers,
        comp_layers=comp_layers,
        eda=_remap_eda(step.eda, name_map),
        shortf=_remap_shortf(step.shortf, name_map),
        cadnet=_remap_cadnet(step.cadnet, uid_map),
        zones=zones,
    )


def pad_step_missing_layers(
    step: OdbStep, unified_layers: Sequence[PlannedLayer]
) -> OdbStep:
    """Ensure every unified ``matrix/matrix`` layer has a directory inside ``step``."""

    existing_feat = {lyr.name for lyr in step.layers}
    existing_comp = {cl.name for cl in step.comp_layers}
    new_feat = list(step.layers)
    new_comp = list(step.comp_layers)
    for pl in unified_layers:
        if pl.layer_type == "COMPONENT":
            if pl.odb_name not in existing_comp:
                new_comp.append(OdbCompLayer(pl.odb_name, step.units, (), pl.attrs))
        elif pl.odb_name not in existing_feat:
            new_feat.append(
                OdbFeatureLayer(pl.odb_name, step.units, (), pl.attrs, None)
            )
    return replace(step, layers=tuple(new_feat), comp_layers=tuple(new_comp))


def _pairs_flip_symmetric(board_non_drill: Sequence[PlannedLayer]) -> bool:
    count = len(board_non_drill)
    for i in range(count // 2):
        a = board_non_drill[i]
        b = board_non_drill[count - 1 - i]
        if (a.layer_type, a.add_type, a.polarity) != (
            b.layer_type,
            b.add_type,
            b.polarity,
        ):
            return False
        if a.layer_type == "COMPONENT" and not (
            a.odb_name == "comp_+_top" and b.odb_name == "comp_+_bot"
        ):
            return False
    return True


def _drills_flip_symmetric(
    child_step: OdbStep,
    planned_by_name: Mapping[str, PlannedLayer],
    rev_map: Mapping[str, str],
) -> bool:
    for lyr in child_step.layers:
        if not lyr.features:
            continue
        pl = planned_by_name.get(lyr.name)
        if pl is None or pl.layer_type != "DRILL":
            continue
        if pl.add_type in ("BACKDRILL", "DUAL_DIAMETER"):
            return False
        if rev_map.get(pl.start_name) != pl.end_name:
            return False
    return True


def is_flip_symmetric(
    unified_layers: Sequence[PlannedLayer], child_step: OdbStep
) -> bool:
    """Return True iff ``FLIP=YES`` reverses ``unified_layers`` symmetrically for ``child_step``."""

    board_non_drill = [
        pl
        for pl in unified_layers
        if pl.context == "BOARD" and pl.layer_type not in ("DRILL", "ROUT")
    ]
    if not _pairs_flip_symmetric(board_non_drill):
        return False
    count = len(board_non_drill)
    rev_map = {
        board_non_drill[i].odb_name: board_non_drill[count - 1 - i].odb_name
        for i in range(count)
    }
    planned_by_name = {pl.odb_name: pl for pl in unified_layers}
    return _drills_flip_symmetric(child_step, planned_by_name, rev_map)


def _mirror_contour_x(contour: OdbContour) -> OdbContour:
    """Mirror contour across Y-axis (x -> -x) and reverse order to preserve winding."""

    edges: list[tuple[int, int, int, int, bool, int, int, bool]] = []
    cx, cy = -contour.xs_nm, contour.ys_nm
    for seg in contour.segments:
        ex, ey = -seg.xe_nm, seg.ye_nm
        if isinstance(seg, OdbSegArc):
            edges.append(
                (cx, cy, ex, ey, True, -seg.xc_nm, seg.yc_nm, not seg.clockwise)
            )
        else:
            edges.append((cx, cy, ex, ey, False, 0, 0, False))
        cx, cy = ex, ey
    if not edges:
        return contour
    rev_start_x, rev_start_y = edges[-1][2], edges[-1][3]
    rev_segs: list[OdbContourSeg] = []
    for sx, sy, _ex, _ey, is_arc, acx, acy, cw in reversed(edges):
        if is_arc:
            rev_segs.append(OdbSegArc(sx, sy, acx, acy, not cw))
        else:
            rev_segs.append(OdbSegLine(sx, sy))
    return OdbContour(contour.kind, rev_start_x, rev_start_y, tuple(rev_segs))


def _mirror_surface_x(surf: OdbSurface, uids: OdbUidAlloc | None) -> OdbSurface:
    contours = tuple(_mirror_contour_x(c) for c in surf.contours)
    new_uid = uids.next_uid() if (uids is not None and surf.uid is not None) else None
    return replace(surf, contours=contours, uid=new_uid)


def _flip_orient_mirror(orient_code: int) -> int:
    if 0 <= orient_code <= 3:
        return orient_code + 4
    if 4 <= orient_code <= 7:
        return orient_code - 4
    if orient_code == 8:
        return 9
    if orient_code == 9:
        return 8
    return orient_code


def _mirror_feature_x(feat: OdbFeature, uids: OdbUidAlloc) -> OdbFeature:
    new_uid = uids.next_uid() if feat.uid is not None else None
    if isinstance(feat, OdbLine):
        return replace(feat, xs_nm=-feat.xs_nm, xe_nm=-feat.xe_nm, uid=new_uid)
    if isinstance(feat, OdbArc):
        return replace(
            feat,
            xs_nm=-feat.xs_nm,
            xe_nm=-feat.xe_nm,
            xc_nm=-feat.xc_nm,
            clockwise=not feat.clockwise,
            uid=new_uid,
        )
    if isinstance(feat, OdbPad):
        return replace(
            feat,
            x_nm=-feat.x_nm,
            orient_code=_flip_orient_mirror(feat.orient_code),
            uid=new_uid,
        )
    return _mirror_surface_x(feat, uids)


def _add_reversed_pairs(names: Sequence[str], flip_map: dict[str, str]) -> None:
    count = len(names)
    for i, name in enumerate(names):
        flip_map[name] = names[count - 1 - i]


def _build_physical_flip_map(unified_layers: Sequence[PlannedLayer]) -> dict[str, str]:
    flip_map: dict[str, str] = {}
    _add_reversed_pairs(
        [
            pl.odb_name
            for pl in unified_layers
            if pl.layer_type in ("SIGNAL", "POWER_GROUND", "MIXED")
        ],
        flip_map,
    )
    _add_reversed_pairs(
        [pl.odb_name for pl in unified_layers if pl.layer_type == "DIELECTRIC"],
        flip_map,
    )
    by_surf: dict[tuple[str, str], list[str]] = {}
    for pl in unified_layers:
        if pl.layer_type in ("SILK_SCREEN", "SOLDER_PASTE", "SOLDER_MASK"):
            by_surf.setdefault((pl.layer_type, pl.add_type), []).append(pl.odb_name)
    for names in by_surf.values():
        _add_reversed_pairs(names, flip_map)
    return flip_map


def build_flipped_step(
    child_step: OdbStep,
    flipped_name: str,
    unified_layers: Sequence[PlannedLayer],
    uids: OdbUidAlloc,
) -> OdbStep:
    """Materialize a dedicated X-mirrored, layer-reversed step for asymmetric flip."""

    flip_map = _build_physical_flip_map(unified_layers)
    by_target: dict[str, list[OdbFeature]] = {}
    tools_by_target: dict[str, OdbFeatureLayer] = {}
    attrs_by_name = {pl.odb_name: pl.attrs for pl in unified_layers}
    for lyr in child_step.layers:
        target = flip_map.get(lyr.name, lyr.name)
        mirrored = [_mirror_feature_x(feat, uids) for feat in lyr.features]
        by_target.setdefault(target, []).extend(mirrored)
        if lyr.tools is not None:
            tools_by_target[target] = lyr

    layers: list[OdbFeatureLayer] = []
    for pl in unified_layers:
        if pl.layer_type == "COMPONENT":
            continue
        feats = tuple(by_target.get(pl.odb_name, ()))
        src_tools = tools_by_target.get(pl.odb_name)
        layers.append(
            OdbFeatureLayer(
                name=pl.odb_name,
                units=child_step.units,
                features=feats,
                attrs=attrs_by_name.get(pl.odb_name, ()),
                tools=src_tools.tools if src_tools is not None and feats else None,
            )
        )
    profile = tuple(_mirror_surface_x(s, None) for s in child_step.profile)
    return OdbStep(
        name=flipped_name,
        units=child_step.units,
        x_datum_nm=0,
        y_datum_nm=0,
        profile=profile,
        attrs=child_step.attrs,
        layers=tuple(layers),
        comp_layers=(),
        eda=None,
        cadnet=None,
        shortf=None,
        zones=(),
        repeats=(),
    )


def _grid_levels(values: Sequence[int]) -> list[int]:
    levels: list[int] = []
    for val in sorted(values):
        if not levels or val - levels[-1] > _GRID_TOL_NM:
            levels.append(val)
    return levels


def _uniform_pitch(levels: Sequence[int]) -> int | None:
    if len(levels) <= 1:
        return 0
    pitch = round((levels[-1] - levels[0]) / (len(levels) - 1))
    if all(
        abs(levels[i] - (levels[0] + i * pitch)) <= _GRID_TOL_NM
        for i in range(len(levels))
    ):
        return pitch
    return None


def _detect_grid(
    points: Sequence[tuple[int, int]],
) -> tuple[int, int, int, int, int, int] | None:
    xs = _grid_levels([p[0] for p in points])
    ys = _grid_levels([p[1] for p in points])
    if len(xs) * len(ys) != len(points):
        return None
    dx = _uniform_pitch(xs)
    dy = _uniform_pitch(ys)
    if dx is None or dy is None:
        return None
    nodes = {
        (
            min(range(len(xs)), key=lambda i: abs(xs[i] - px)),
            min(range(len(ys)), key=lambda i: abs(ys[i] - py)),
        )
        for px, py in points
    }
    if len(nodes) != len(points):
        return None
    return xs[0], ys[0], len(xs), len(ys), dx, dy


def _single_repeat(pl: ResolvedPlacement, angle_deg: float) -> OdbStepRepeat:
    return OdbStepRepeat(
        name=pl.step_name,
        x_nm=pl.x_nm,
        y_nm=pl.y_nm,
        dx_nm=0,
        dy_nm=0,
        nx=1,
        ny=1,
        angle_deg=angle_deg,
        flip=pl.flip,
        mirror=pl.mirror,
    )


def _emit_zero_group(
    key: tuple[str, bool, bool], group: Sequence[ResolvedPlacement]
) -> list[OdbStepRepeat]:
    grid = _detect_grid([(p.x_nm, p.y_nm) for p in group])
    if grid is None:
        return [_single_repeat(p, 0.0) for p in group]
    x0, y0, nx, ny, dx, dy = grid
    return [
        OdbStepRepeat(
            name=key[0],
            x_nm=x0,
            y_nm=y0,
            dx_nm=dx,
            dy_nm=dy,
            nx=nx,
            ny=ny,
            angle_deg=0.0,
            flip=key[1],
            mirror=key[2],
        )
    ]


def group_step_repeats(
    placements: Sequence[ResolvedPlacement],
) -> tuple[OdbStepRepeat, ...]:
    """Group axis-aligned 0-deg placements into grids; emit NX=1, NY=1 when ANGLE != 0."""

    zero_groups: dict[tuple[str, bool, bool], list[ResolvedPlacement]] = {}
    order: list[tuple[str, tuple[str, bool, bool] | ResolvedPlacement]] = []
    for pl in placements:
        if abs(pl.angle_deg) <= _ZERO_ANGLE_EPS:
            key = (pl.step_name, pl.flip, pl.mirror)
            if key not in zero_groups:
                zero_groups[key] = []
                order.append(("grid", key))
            zero_groups[key].append(pl)
        else:
            order.append(("single", pl))

    out: list[OdbStepRepeat] = []
    for kind, item in order:
        if kind == "single":
            assert isinstance(item, ResolvedPlacement)
            out.append(_single_repeat(item, item.angle_deg))
        else:
            assert isinstance(item, tuple)
            out.extend(_emit_zero_group(item, zero_groups[item]))
    return tuple(out)


def decompose_repeat_placement(
    placement: GeomAffine2D,
    child_origin: tuple[int, int],
    root_origin: tuple[int, int],
) -> tuple[int, int, float, bool]:
    """Solve child placement into root ODB++ ``(x_nm, y_nm, angle_cw_deg, mirrored)``."""

    dec = decompose_affine(
        placement,
        child_origin[0],
        child_origin[1],
        root_origin[0],
        root_origin[1],
    )
    return dec.tx_nm, dec.ty_nm, dec.angle_cw_deg, dec.mirrored


__all__ = [
    "FlattenedRepeat",
    "ResolvedPlacement",
    "UnifiedMatrix",
    "build_flipped_step",
    "collect_flattened_repeats",
    "compose_affine",
    "decompose_repeat_placement",
    "group_step_repeats",
    "is_flip_symmetric",
    "pad_step_missing_layers",
    "remap_step",
    "step_has_own_geometry",
]
