"""Built-in Altium DRC rule evaluators and extensible DrcEngine orchestrator."""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, cast

import numpy as np
import shapely
from shapely.ops import nearest_points

from altium_monkey.altium_pcb_keepout import PcbKeepoutRestriction
from altium_monkey.altium_pcb_rule import (
    AltiumBoardOutlineClearanceRule,
    AltiumClearanceRule,
    AltiumPcbRule,
    AltiumShortCircuitRule,
    AltiumUnpouredPolygonRule,
)
from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold
from altium_monkey.fab.view.resolved_inputs import (
    _clearance_generic_source_units,
    _clearance_object_pairs,
)
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingRuleLayerRelationship,
    ManufacturingRuleNetRelationship,
    PcbRuleResolutionError,
    PreparedBinaryRuleSet,
    select_manufacturing_rule,
)

from ._arc_math import exact_arc_distance_nm
from ._board_outline import BoardOutlineClearanceEvaluator
from ._connectivity import UnRoutedNetEvaluator
from ._creepage import CreepageEvaluator
from ._fab_copper import AcuteAngleEvaluator, NetAntennaeEvaluator
from ._fab_drill import (
    HoleSizeEvaluator,
    HoleToHoleClearanceEvaluator,
    MinimumAnnularRingEvaluator,
    WidthEvaluator,
)
from ._models import (
    DrcCoverage,
    DrcEvalContext,
    DrcObjectRef,
    DrcOptions,
    DrcReport,
    DrcRuleEvaluator,
    DrcRuleSummary,
    DrcViolation,
)
from ._scene import (
    ClearanceObjectKind,
    DrcCopperItem,
    DrcHoleItem,
    DrcLayerScene,
    DrcScene,
)
from ._streams import (
    DrcBoardOptions,
    WaivedViolationEntry,
    parse_drc_board_options,
    waiver_matches,
)
from ._timing import (
    BackDrillingEvaluator,
    LengthEvaluator,
    MatchedLengthsEvaluator,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

_INTERNAL_UNIT_NM = 2.54


def _clearance_for_pair_nm(
    rule: AltiumClearanceRule,
    kind_a: ClearanceObjectKind,
    kind_b: ClearanceObjectKind,
    *,
    board_outline: bool = False,
) -> float:
    rule_ref = f"rule.{rule.index}"
    rule_kind = "board_outline_clearance" if board_outline else "clearance"
    pairs = _clearance_object_pairs(rule, rule_ref, rule_kind)
    pair = (kind_a, kind_b) if kind_a <= kind_b else (kind_b, kind_a)
    for entry in pairs:
        ep = (
            (entry.object_a_kind, entry.object_b_kind)
            if entry.object_a_kind <= entry.object_b_kind
            else (entry.object_b_kind, entry.object_a_kind)
        )
        if ep == pair:
            return float(entry.clearance_source_units) * _INTERNAL_UNIT_NM
    generic_iu = _clearance_generic_source_units(rule, rule_ref)
    return float(generic_iu) * _INTERNAL_UNIT_NM


def _max_clearance_config(
    rules: Iterable[AltiumPcbRule],
) -> tuple[bool, float, bool, bool, bool]:
    found = False
    max_iu = 0
    check_same_net = False
    check_any_net = False
    check_adjacent = False
    for rule in rules:
        if (
            rule.rule_kind.strip().casefold() != "clearance"
            or rule.enabled is not True
            or not isinstance(rule, AltiumClearanceRule)
        ):
            continue
        found = True
        ns = "".join(rule.net_scope.strip().casefold().split())
        if ns in {"anynet", "enetscope_anynet"}:
            check_same_net = True
            check_any_net = True
        elif ns in {"samenet", "samenetonly", "enetscope_samenetonly"}:
            check_same_net = True
        lk = "".join(rule.layer_kind.strip().casefold().split())
        if lk in {"adjacentlayer", "adjacentlayers", "erulelayerkind_adjacentlayer"}:
            check_adjacent = True
        rule_ref = f"rule.{rule.index}"
        max_iu = max(max_iu, _clearance_generic_source_units(rule, rule_ref))
        for entry in _clearance_object_pairs(rule, rule_ref, "clearance"):
            max_iu = max(max_iu, entry.clearance_source_units)
    return (
        found,
        float(max_iu) * _INTERNAL_UNIT_NM,
        check_same_net,
        check_any_net,
        check_adjacent,
    )


def _bounds_min_distance(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return (dx * dx + dy * dy) ** 0.5


def _dwithin_fast(
    geom_a: object,
    n_a: int,
    geom_b: object,
    n_b: int,
    dist_nm: float,
) -> bool:
    if n_a >= n_b:
        return bool(shapely.dwithin(geom_a, geom_b, dist_nm))  # type: ignore[arg-type]
    return bool(shapely.dwithin(geom_b, geom_a, dist_nm))  # type: ignore[arg-type]


def _witness_points(
    geom_a: object, geom_b: object
) -> tuple[tuple[float, float], tuple[float, float]]:
    pa, pb = nearest_points(geom_a, geom_b)  # type: ignore[arg-type]
    return (float(pa.x), float(pa.y)), (float(pb.x), float(pb.y))


_KEEPOUT_BIT_BY_OBJ: dict[str, int] = {
    "Via": int(PcbKeepoutRestriction.VIA),
    "Track": int(PcbKeepoutRestriction.TRACK),
    "Arc": int(PcbKeepoutRestriction.TRACK),
    "SMDPad": int(PcbKeepoutRestriction.SMD_PAD),
    "THPad": int(PcbKeepoutRestriction.TH_PAD),
    "Poly": int(PcbKeepoutRestriction.COPPER),
    "Region": int(PcbKeepoutRestriction.COPPER),
    "Fill": int(PcbKeepoutRestriction.COPPER),
    "Text": int(PcbKeepoutRestriction.COPPER),
}


def _keepout_restricts_item(mask: int, item: DrcCopperItem) -> bool:
    bit = _KEEPOUT_BIT_BY_OBJ.get(item.clearance_obj, int(PcbKeepoutRestriction.COPPER))
    return (mask & bit) != 0


def _keepout_restricts_hole(mask: int, hole: DrcHoleItem) -> bool:
    if hole.source is not None and hole.source[0] == "via":
        bit = int(PcbKeepoutRestriction.VIA)
    elif hole.source is not None and hole.source[0] == "pad":
        bit = int(PcbKeepoutRestriction.TH_PAD)
    else:
        bit = int(PcbKeepoutRestriction.COPPER)
    return (mask & bit) != 0


def _is_legacy_auto_zero_hole_rule(
    rule: AltiumClearanceRule | AltiumBoardOutlineClearanceRule,
) -> bool:
    if rule.rule_kind.strip().casefold() != "clearance":
        return False
    if rule.raw_record_payload:
        keys = {
            part.split(b"=", 1)[0].strip().upper().decode("latin1")
            for part in rule.raw_record_payload.split(b"|")
            if b"=" in part
        }
    else:
        keys = {k.upper() for k in (rule.raw_record or {})}
    return (
        "IGNOREPADTOPADCLEARANCEINFOOTPRINT" not in keys
        and not str(rule.object_clearances_raw or "").strip()
    )


def _effective_hole_clearance_nm(
    scene: DrcScene,
    rule: AltiumClearanceRule | AltiumBoardOutlineClearanceRule,
    other_obj: ClearanceObjectKind,
) -> float:
    req = scene.clearance_pair_nm(rule, "Hole", other_obj)
    if req > 0.0:
        return req
    if _is_legacy_auto_zero_hole_rule(rule):
        return (
            float(_clearance_generic_source_units(rule, f"rule.{rule.index}"))
            * _INTERNAL_UNIT_NM
        )
    return 0.0


def _clearance_pair_nets(
    scene: DrcScene,
    a: DrcCopperItem,
    b: DrcCopperItem,
    check_same_net: bool,
    check_any_net: bool,
) -> ManufacturingRuleNetRelationship | None:
    if a.source is not None and a.source == b.source:
        return None
    if a.land_eclipsed_by_hole or b.land_eclipsed_by_hole:
        return None
    if (
        a.polygon_owner_index is not None
        and a.polygon_owner_index == b.polygon_owner_index
    ):
        return None
    if _is_net_tie_exempt(scene, a, b):
        return None
    if a.is_keepout or b.is_keepout:
        return "different_nets"
    if a.net is None and b.net is None:
        return "not_applicable" if check_any_net else None
    if not check_same_net and a.net is not None and a.net == b.net:
        return None
    nets: ManufacturingRuleNetRelationship = scene.net_relationship(a.net, b.net)
    if nets == "same_net" and not check_same_net:
        return None
    return nets


def _is_same_net_touch_exempt(
    nets: ManufacturingRuleNetRelationship,
    winner: AltiumClearanceRule | AltiumBoardOutlineClearanceRule,
    obj_a: str,
    obj_b: str,
    measured_nm: float,
    tolerance_nm: float,
) -> bool:
    if nets != "same_net" or measured_nm > tolerance_nm:
        return False
    ns = "".join(winner.net_scope.strip().casefold().split())
    if ns not in {"samenet", "samenetonly", "enetscope_samenetonly"}:
        return False
    pad_or_via = {"SMDPad", "THPad", "Via"}
    return not (obj_a in pad_or_via and obj_b in pad_or_via)


def _copper_pair_distance(
    a: DrcCopperItem,
    b: DrcCopperItem,
    required_nm: float,
    tolerance_nm: float,
) -> tuple[float, tuple[float, float], tuple[float, float]] | None:
    exact = exact_arc_distance_nm(
        a.arc_spec,
        a.seg_spec,
        a.disk_spec,
        a.geometry,
        b.arc_spec,
        b.seg_spec,
        b.disk_spec,
        b.geometry,
    )
    if exact is not None:
        measured_nm, pa, pb = exact
        return (
            None if measured_nm + tolerance_nm >= required_nm else (measured_nm, pa, pb)
        )
    measured_nm = float(a.geometry.distance(b.geometry))
    if measured_nm + tolerance_nm >= required_nm:
        return None
    pa, pb = _witness_points(a.geometry, b.geometry)
    return (measured_nm, pa, pb)


def _ignore_same_footprint_pads(
    winner: AltiumClearanceRule | AltiumBoardOutlineClearanceRule,
    a: DrcCopperItem,
    b: DrcCopperItem,
) -> bool:
    return (
        not (a.is_keepout or b.is_keepout)
        and winner.ignore_pad_to_pad_clearance_in_footprint is True
        and a.clearance_obj in {"SMDPad", "THPad"}
        and b.clearance_obj in {"SMDPad", "THPad"}
        and a.component is not None
        and a.component == b.component
    )


def _ignore_same_footprint_hole_pad(
    winner: AltiumClearanceRule | AltiumBoardOutlineClearanceRule,
    hole: DrcHoleItem,
    copper: DrcCopperItem,
) -> bool:
    return (
        not copper.is_keepout
        and winner.ignore_pad_to_pad_clearance_in_footprint is True
        and hole.source is not None
        and hole.source[0] == "pad"
        and copper.clearance_obj in {"SMDPad", "THPad"}
        and hole.component is not None
        and hole.component == copper.component
    )


class ClearanceEvaluator:
    """Evaluates enabled Clearance rules for copper-to-copper and hole-to-copper pairs."""

    @property
    def kind(self) -> str:
        return "Clearance"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene = cast(DrcScene, scene)
        found, max_nm, check_same_net, check_any_net, check_adjacent = (
            _max_clearance_config(drc_scene.pcbdoc.rules)
        )
        if not found:
            return
        margin = max_nm + ctx.tolerance_nm
        clearance_rules = drc_scene.prepared_binary_rules("Clearance")
        for layer in drc_scene.layers:
            if ctx.truncated or layer.copper_tree is None:
                continue
            if layer.is_plane:
                self._check_plane_layer_copper(
                    drc_scene,
                    layer,
                    margin,
                    check_same_net,
                    check_any_net,
                    clearance_rules,
                    ctx,
                )
                continue
            layer_hits: set[tuple[tuple[str, int], tuple[str, int]]] = set()
            self._check_layer_copper(
                drc_scene,
                layer,
                margin,
                check_same_net,
                check_any_net,
                clearance_rules,
                layer_hits,
                ctx,
            )
            if ctx.truncated:
                return
            self._check_layer_keepouts(
                drc_scene, layer, margin, clearance_rules, layer_hits, ctx
            )
            if ctx.truncated:
                return
            self._check_layer_holes(
                drc_scene,
                layer,
                margin,
                check_same_net,
                check_any_net,
                clearance_rules,
                layer_hits,
                ctx,
            )
            if ctx.truncated:
                return
            self._check_layer_keepout_holes(
                drc_scene, layer, margin, clearance_rules, layer_hits, ctx
            )
            if ctx.truncated:
                return
            self._check_layer_board_cutouts(
                drc_scene,
                layer,
                margin,
                check_same_net,
                check_any_net,
                clearance_rules,
                layer_hits,
                ctx,
            )
        if check_adjacent and not ctx.truncated:
            self._check_adjacent_layers(
                drc_scene, margin, check_same_net, check_any_net, clearance_rules, ctx
            )

    def _check_plane_layer_copper(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
    ) -> None:
        assert layer.copper_tree is not None
        if len(layer.copper) < 2:
            return
        bounds = np.asarray([item.bounds for item in layer.copper], dtype=np.float64)
        qboxes = shapely.box(
            bounds[:, 0] - margin,
            bounds[:, 1] - margin,
            bounds[:, 2] + margin,
            bounds[:, 3] + margin,
        )
        pairs = layer.copper_tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        p0, p1 = pairs[0], pairs[1]
        keep = p0 < p1
        if not np.any(keep):
            return
        copper = layer.copper
        for i, j_idx in zip(p0[keep].tolist(), p1[keep].tolist(), strict=True):
            if ctx.truncated:
                return
            a, b = copper[i], copper[j_idx]
            if a.net is None and b.net is None:
                continue
            if not self._check_pair(
                scene,
                a,
                b,
                "same_layer",
                margin,
                check_same_net,
                check_any_net,
                clearance_rules,
                ctx,
            ):
                return

    def _check_layer_copper(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> None:
        assert layer.copper_tree is not None
        if len(layer.copper) < 2:
            return
        bounds = np.asarray([item.bounds for item in layer.copper], dtype=np.float64)
        qboxes = shapely.box(
            bounds[:, 0] - margin,
            bounds[:, 1] - margin,
            bounds[:, 2] + margin,
            bounds[:, 3] + margin,
        )
        pairs = layer.copper_tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        p0 = pairs[0]
        p1 = pairs[1]
        keep = p0 < p1
        if not np.any(keep):
            return
        copper = layer.copper
        for i, j_idx in zip(p0[keep].tolist(), p1[keep].tolist(), strict=True):
            if ctx.truncated:
                return
            if not self._check_pair(
                scene,
                copper[i],
                copper[j_idx],
                "same_layer",
                margin,
                check_same_net,
                check_any_net,
                clearance_rules,
                ctx,
                layer_hits=layer_hits,
            ):
                return

    def _check_adjacent_layers(
        self,
        scene: DrcScene,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
    ) -> None:
        for idx in range(len(scene.layers) - 1):
            upper = scene.layers[idx]
            lower = scene.layers[idx + 1]
            if (
                upper.is_plane
                or lower.is_plane
                or lower.copper_tree is None
                or not upper.copper
            ):
                continue
            bounds = np.asarray(
                [item.bounds for item in upper.copper], dtype=np.float64
            )
            qboxes = shapely.box(
                bounds[:, 0] - margin,
                bounds[:, 1] - margin,
                bounds[:, 2] + margin,
                bounds[:, 3] + margin,
            )
            pairs = lower.copper_tree.query(qboxes)
            if pairs.shape[1] == 0:
                continue
            u_copper = upper.copper
            l_copper = lower.copper
            for i, j_idx in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
                if ctx.truncated:
                    return
                if not self._check_pair(
                    scene,
                    u_copper[i],
                    l_copper[j_idx],
                    "adjacent_layer",
                    margin,
                    check_same_net,
                    check_any_net,
                    clearance_rules,
                    ctx,
                ):
                    return

    def _check_layer_keepouts(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        margin: float,
        clearance_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> None:
        if not layer.keepouts or layer.copper_tree is None or not layer.copper:
            return
        bounds = np.asarray([k.bounds for k in layer.keepouts], dtype=np.float64)
        qboxes = shapely.box(
            bounds[:, 0] - margin,
            bounds[:, 1] - margin,
            bounds[:, 2] + margin,
            bounds[:, 3] + margin,
        )
        pairs = layer.copper_tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        keepouts = layer.keepouts
        copper = layer.copper
        for ki, cj in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
            if ctx.truncated:
                return
            ko = keepouts[ki]
            item = copper[cj]
            if not _keepout_restricts_item(ko.keepout_restrictions, item):
                continue
            if not self._check_pair(
                scene,
                ko,
                item,
                "same_layer",
                margin,
                True,
                True,
                clearance_rules,
                ctx,
                layer_hits=layer_hits,
            ):
                return

    def _check_layer_keepout_holes(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        margin: float,
        clearance_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> None:
        if not layer.keepouts or not layer.hole_indices or layer.keepout_tree is None:
            return
        holes = [scene.holes[hi] for hi in layer.hole_indices]
        bounds = np.asarray([h.bounds for h in holes], dtype=np.float64)
        qboxes = shapely.box(
            bounds[:, 0] - margin,
            bounds[:, 1] - margin,
            bounds[:, 2] + margin,
            bounds[:, 3] + margin,
        )
        pairs = layer.keepout_tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        keepouts = layer.keepouts
        for hi_pos, ki in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
            if ctx.truncated:
                return
            hole = holes[hi_pos]
            ko = keepouts[ki]
            if not _keepout_restricts_hole(ko.keepout_restrictions, hole):
                continue
            if hole.source is not None and ko.source is not None:
                pk = (
                    (hole.source, ko.source)
                    if hole.source <= ko.source
                    else (ko.source, hole.source)
                )
                if pk in layer_hits:
                    continue
            if not self._check_hole_pair(
                scene, hole, ko, layer, margin, True, True, clearance_rules, ctx
            ):
                return

    def _check_layer_board_cutouts(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> None:
        if not scene.board_cutouts:
            return
        cutouts = scene.board_cutouts
        if layer.copper_tree is not None and layer.copper:
            cbounds = np.asarray([c.bounds for c in cutouts], dtype=np.float64)
            qboxes = shapely.box(
                cbounds[:, 0] - margin,
                cbounds[:, 1] - margin,
                cbounds[:, 2] + margin,
                cbounds[:, 3] + margin,
            )
            pairs = layer.copper_tree.query(qboxes)
            copper = layer.copper
            for ci, j_idx in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
                if ctx.truncated:
                    return
                if not self._check_pair(
                    scene,
                    cutouts[ci],
                    copper[j_idx],
                    "same_layer",
                    margin,
                    check_same_net,
                    check_any_net,
                    clearance_rules,
                    ctx,
                    layer_hits=layer_hits,
                ):
                    return
        if layer.hole_tree is not None and layer.hole_indices:
            cbounds = np.asarray([c.bounds for c in cutouts], dtype=np.float64)
            qboxes = shapely.box(
                cbounds[:, 0] - margin,
                cbounds[:, 1] - margin,
                cbounds[:, 2] + margin,
                cbounds[:, 3] + margin,
            )
            pairs = layer.hole_tree.query(qboxes)
            holes = [scene.holes[hi] for hi in layer.hole_indices]
            for ci, hi_pos in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
                if ctx.truncated:
                    return
                cutout = cutouts[ci]
                hole = holes[hi_pos]
                if hole.source is not None and cutout.source is not None:
                    pk = (
                        (hole.source, cutout.source)
                        if hole.source <= cutout.source
                        else (cutout.source, hole.source)
                    )
                    if pk in layer_hits:
                        continue
                if not self._check_hole_pair(
                    scene,
                    hole,
                    cutout,
                    layer,
                    margin,
                    check_same_net,
                    check_any_net,
                    clearance_rules,
                    ctx,
                ):
                    return

    def _check_pair(
        self,
        scene: DrcScene,
        a: DrcCopperItem,
        b: DrcCopperItem,
        layer_rel: ManufacturingRuleLayerRelationship,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
        *,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]] | None = None,
    ) -> bool:
        nets = _clearance_pair_nets(scene, a, b, check_same_net, check_any_net)
        if nets is None:
            return True
        if _bounds_min_distance(a.bounds, b.bounds) > margin:
            return True
        has_analytic = (
            a.arc_spec is not None
            or b.arc_spec is not None
            or a.disk_spec is not None
            or b.disk_spec is not None
            or a.seg_spec is not None
            or b.seg_spec is not None
        )
        pre_slack = 1500.0 if has_analytic else 0.0
        if a.arc_spec is None and b.arc_spec is None and not _dwithin_fast(
            a.geometry, a.coord_count, b.geometry, b.coord_count, margin + pre_slack
        ):
            return True
        skipped: list[PcbRuleResolutionError] = []
        winner = clearance_rules.select(
            a.rule_query, b.rule_query, nets, layer_rel, skipped
        )
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if not isinstance(
            winner, (AltiumClearanceRule, AltiumBoardOutlineClearanceRule)
        ):
            return True
        if _ignore_same_footprint_pads(winner, a, b):
            return True
        required_nm = scene.clearance_pair_nm(winner, a.clearance_obj, b.clearance_obj)
        if (
            required_nm <= 0.0
            or _bounds_min_distance(a.bounds, b.bounds) + ctx.tolerance_nm
            >= required_nm
        ):
            return True
        gate_nm = max(0.0, required_nm - ctx.tolerance_nm) + pre_slack
        if a.arc_spec is None and b.arc_spec is None and not _dwithin_fast(
            a.geometry, a.coord_count, b.geometry, b.coord_count, gate_nm
        ):
            return True
        hit = _copper_pair_distance(a, b, required_nm, ctx.tolerance_nm)
        if hit is None:
            return True
        measured_nm, pa, pb = hit
        if _is_same_net_touch_exempt(
            nets, winner, a.clearance_obj, b.clearance_obj, measured_nm, ctx.tolerance_nm
        ):
            return True
        midpoint = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
        message = (
            f"Clearance constraint ({measured_nm / 1_000_000.0:.3f} mm < "
            f"{required_nm / 1_000_000.0:.3f} mm) between {a.id} and {b.id}"
        )
        if layer_hits is not None and a.source is not None and b.source is not None:
            pair_key = (
                (a.source, b.source) if a.source <= b.source else (b.source, a.source)
            )
            layer_hits.add(pair_key)
        return ctx.push_violation(
            DrcViolation(
                rule_kind="Clearance",
                rule_name=winner.name,
                severity="error",
                message=message,
                layer=a.layer_name,
                measured_nm=measured_nm,
                required_nm=required_nm,
                location_nm=midpoint,
                witness_a_nm=pa,
                witness_b_nm=pb,
                primary=a.to_object_ref(),
                secondary=b.to_object_ref(),
            )
        )

    def _check_layer_holes(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> None:
        assert layer.copper_tree is not None
        if not layer.hole_indices or not layer.copper:
            return
        holes = [scene.holes[hi] for hi in layer.hole_indices]
        bounds = np.asarray([h.bounds for h in holes], dtype=np.float64)
        qboxes = shapely.box(
            bounds[:, 0] - margin,
            bounds[:, 1] - margin,
            bounds[:, 2] + margin,
            bounds[:, 3] + margin,
        )
        pairs = layer.copper_tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        copper = layer.copper
        for hi_pos, j_idx in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
            if ctx.truncated:
                return
            hole = holes[hi_pos]
            c_item = copper[j_idx]
            if hole.source is not None and c_item.source is not None:
                pk = (
                    (hole.source, c_item.source)
                    if hole.source <= c_item.source
                    else (c_item.source, hole.source)
                )
                if pk in layer_hits:
                    continue
            if not self._check_hole_pair(
                scene,
                hole,
                c_item,
                layer,
                margin,
                check_same_net,
                check_any_net,
                clearance_rules,
                ctx,
            ):
                return

    def _check_hole_pair(
        self,
        scene: DrcScene,
        hole: DrcHoleItem,
        copper: DrcCopperItem,
        layer: DrcLayerScene,
        margin: float,
        check_same_net: bool,
        check_any_net: bool,
        clearance_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
    ) -> bool:
        if (
            hole.source is not None and hole.source == copper.source
        ) or copper.land_eclipsed_by_hole:
            return True
        if copper.is_keepout:
            nets: ManufacturingRuleNetRelationship = "different_nets"
        elif hole.net is None and copper.net is None:
            if not check_any_net:
                return True
            nets = "not_applicable"
        else:
            nets = scene.net_relationship(hole.net, copper.net)
            if nets == "same_net" and not check_same_net:
                return True
        if _is_net_tie_hole_exempt(scene, hole, copper):
            return True
        if _bounds_min_distance(hole.bounds, copper.bounds) > margin:
            return True
        has_analytic = (
            hole.disk_spec is not None
            or hole.seg_spec is not None
            or copper.disk_spec is not None
            or copper.seg_spec is not None
        )
        pre_slack = 1500.0 if has_analytic else 0.0
        if copper.arc_spec is None and not _dwithin_fast(
            hole.geometry,
            hole.coord_count,
            copper.geometry,
            copper.coord_count,
            margin + pre_slack,
        ):
            return True
        skipped: list[PcbRuleResolutionError] = []
        winner = clearance_rules.select(
            hole.rule_query, copper.rule_query, nets, "same_layer", skipped
        )
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if not isinstance(
            winner, (AltiumClearanceRule, AltiumBoardOutlineClearanceRule)
        ):
            return True
        if _ignore_same_footprint_hole_pad(winner, hole, copper):
            return True
        required_nm = _effective_hole_clearance_nm(scene, winner, copper.clearance_obj)
        if (
            required_nm <= 0.0
            or _bounds_min_distance(hole.bounds, copper.bounds) + ctx.tolerance_nm
            >= required_nm
        ):
            return True
        gate_nm = max(0.0, required_nm - ctx.tolerance_nm) + pre_slack
        if copper.arc_spec is None and not _dwithin_fast(
            hole.geometry,
            hole.coord_count,
            copper.geometry,
            copper.coord_count,
            gate_nm,
        ):
            return True
        exact = exact_arc_distance_nm(
            None,
            hole.seg_spec,
            hole.disk_spec,
            hole.geometry,
            copper.arc_spec,
            copper.seg_spec,
            copper.disk_spec,
            copper.geometry,
        )
        if exact is not None:
            measured_nm, pa, pb = exact
            if measured_nm + ctx.tolerance_nm >= required_nm:
                return True
        else:
            measured_nm = float(hole.geometry.distance(copper.geometry))
            if measured_nm + ctx.tolerance_nm >= required_nm:
                return True
            pa, pb = _witness_points(hole.geometry, copper.geometry)
        if _is_same_net_touch_exempt(
            nets, winner, "Hole", copper.clearance_obj, measured_nm, ctx.tolerance_nm
        ):
            return True
        midpoint = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
        message = (
            f"Hole-to-copper clearance ({measured_nm / 1_000_000.0:.3f} mm < "
            f"{required_nm / 1_000_000.0:.3f} mm) between {hole.id} and {copper.id}"
        )
        return ctx.push_violation(
            DrcViolation(
                rule_kind="Clearance",
                rule_name=winner.name,
                severity="error",
                message=message,
                layer=layer.name,
                measured_nm=measured_nm,
                required_nm=required_nm,
                location_nm=midpoint,
                witness_a_nm=pa,
                witness_b_nm=pb,
                primary=hole.to_object_ref(layer.name),
                secondary=copper.to_object_ref(),
            )
        )


def _short_pair_excluded(scene: DrcScene, a: DrcCopperItem, b: DrcCopperItem) -> bool:
    if a.land_eclipsed_by_hole or b.land_eclipsed_by_hole:
        return True
    if a.source is not None and a.source == b.source:
        return True
    if (
        a.polygon_owner_index is not None
        and a.polygon_owner_index == b.polygon_owner_index
    ):
        return True
    if (
        a.net is not None
        and b.net is not None
        and _ascii_fold(a.net) == _ascii_fold(b.net)
    ):
        return True
    if a.net is None and b.net is None and a.component_index == b.component_index:
        return True
    return _is_net_tie_exempt(scene, a, b)


def _short_pair_distance(
    a: DrcCopperItem, b: DrcCopperItem
) -> tuple[float, tuple[float, float], tuple[float, float]] | None:
    if _bounds_min_distance(a.bounds, b.bounds) > 1.0:
        return None
    has_analytic = (
        a.arc_spec is not None
        or b.arc_spec is not None
        or a.disk_spec is not None
        or b.disk_spec is not None
        or a.seg_spec is not None
        or b.seg_spec is not None
    )
    pre_slack = 1500.0 if has_analytic else 0.0
    if a.arc_spec is None and b.arc_spec is None and not _dwithin_fast(
        a.geometry, a.coord_count, b.geometry, b.coord_count, 1.0 + pre_slack
    ):
        return None
    exact = exact_arc_distance_nm(
        a.arc_spec,
        a.seg_spec,
        a.disk_spec,
        a.geometry,
        b.arc_spec,
        b.seg_spec,
        b.disk_spec,
        b.geometry,
    )
    if exact is not None:
        return None if exact[0] > 1.0 else exact
    dist_nm = float(a.geometry.distance(b.geometry))
    if dist_nm > 1.0:
        return None
    pa, pb = _witness_points(a.geometry, b.geometry)
    return dist_nm, pa, pb


def _short_hole_distance(
    hole: DrcHoleItem, copper: DrcCopperItem
) -> tuple[float, tuple[float, float], tuple[float, float]] | None:
    if _bounds_min_distance(hole.bounds, copper.bounds) > 1.0:
        return None
    has_analytic = (
        hole.disk_spec is not None
        or hole.seg_spec is not None
        or copper.disk_spec is not None
        or copper.seg_spec is not None
    )
    pre_slack = 1500.0 if has_analytic else 0.0
    if copper.arc_spec is None and not _dwithin_fast(
        hole.geometry,
        hole.coord_count,
        copper.geometry,
        copper.coord_count,
        1.0 + pre_slack,
    ):
        return None
    exact = exact_arc_distance_nm(
        None,
        hole.seg_spec,
        hole.disk_spec,
        hole.geometry,
        copper.arc_spec,
        copper.seg_spec,
        copper.disk_spec,
        copper.geometry,
    )
    if exact is not None:
        return None if exact[0] > 1.0 else exact
    dist_nm = float(hole.geometry.distance(copper.geometry))
    if dist_nm > 1.0:
        return None
    pa, pb = _witness_points(hole.geometry, copper.geometry)
    return dist_nm, pa, pb


class ShortCircuitEvaluator:
    """Evaluates enabled ShortCircuit rules across overlapping different-net copper and holes."""

    @property
    def kind(self) -> str:
        return "ShortCircuit"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene = cast(DrcScene, scene)
        short_rules = drc_scene.prepared_binary_rules("ShortCircuit")
        if not short_rules.rules:
            return
        for layer in drc_scene.layers:
            if layer.is_plane or ctx.truncated or layer.copper_tree is None:
                continue
            layer_hits: set[tuple[tuple[str, int], tuple[str, int]]] = set()
            if len(layer.copper) >= 2:
                bounds = np.asarray(
                    [item.bounds for item in layer.copper], dtype=np.float64
                )
                qboxes = shapely.box(
                    bounds[:, 0], bounds[:, 1], bounds[:, 2], bounds[:, 3]
                )
                pairs = layer.copper_tree.query(qboxes)
                if pairs.shape[1] > 0:
                    p0, p1 = pairs[0], pairs[1]
                    keep = p0 < p1
                    if np.any(keep):
                        copper = layer.copper
                        for i, j_idx in zip(
                            p0[keep].tolist(), p1[keep].tolist(), strict=True
                        ):
                            if ctx.truncated:
                                return
                            if not self._check_pair(
                                drc_scene,
                                copper[i],
                                copper[j_idx],
                                short_rules,
                                layer_hits,
                                ctx,
                            ):
                                return
            if not ctx.truncated:
                self._check_layer_hole_shorts(
                    drc_scene, layer, short_rules, layer_hits, ctx
                )
        if not ctx.truncated:
            self._check_hole_hole_shorts(drc_scene, short_rules, ctx)

    def _check_hole_hole_shorts(
        self,
        scene: DrcScene,
        short_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
    ) -> None:
        if len(scene.holes) < 2:
            return
        reported: set[tuple[tuple[str, int], tuple[str, int]]] = set()
        for v in ctx.violations:
            if (
                v.rule_kind == "ShortCircuit"
                and v.primary.source is not None
                and v.secondary is not None
                and v.secondary.source is not None
            ):
                s1, s2 = v.primary.source, v.secondary.source
                reported.add((s1, s2) if s1 <= s2 else (s2, s1))
        active_layers = [lyr for lyr in scene.layers if not lyr.is_plane]
        tree = shapely.STRtree([h.geometry for h in scene.holes])
        bounds = np.asarray([h.bounds for h in scene.holes], dtype=np.float64)
        qboxes = shapely.box(bounds[:, 0], bounds[:, 1], bounds[:, 2], bounds[:, 3])
        pairs = tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        p0, p1 = pairs[0], pairs[1]
        keep = p0 < p1
        if not np.any(keep):
            return
        for i, j in zip(p0[keep].tolist(), p1[keep].tolist(), strict=True):
            if ctx.truncated:
                return
            a, b = scene.holes[i], scene.holes[j]
            if a.source is not None and b.source is not None:
                pk = (a.source, b.source) if a.source <= b.source else (b.source, a.source)
                if pk in reported:
                    continue
            if not self._check_hole_hole_pair(scene, active_layers, a, b, short_rules, ctx):
                return

    def _check_hole_hole_pair(
        self,
        scene: DrcScene,
        active_layers: list[DrcLayerScene],
        a: DrcHoleItem,
        b: DrcHoleItem,
        short_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
    ) -> bool:
        if a.source is not None and a.source == b.source:
            return True
        if a.net is not None and b.net is not None and _ascii_fold(a.net) == _ascii_fold(b.net):
            return True
        if a.net is None and b.net is None and a.component_index == b.component_index:
            return True
        layer_name = next(
            (
                lyr.name
                for lyr in active_layers
                if lyr.key in a.span_layer_keys and lyr.key in b.span_layer_keys
            ),
            None,
        )
        if layer_name is None:
            return True
        if _bounds_min_distance(a.bounds, b.bounds) > 1.0:
            return True
        exact = exact_arc_distance_nm(
            None, a.seg_spec, a.disk_spec, a.geometry,
            None, b.seg_spec, b.disk_spec, b.geometry,
        )
        if exact is not None:
            if exact[0] > 1.0:
                return True
            dist_nm, pa, pb = exact
        else:
            dist_nm = float(a.geometry.distance(b.geometry))
            if dist_nm > 1.0:
                return True
            pa, pb = _witness_points(a.geometry, b.geometry)
        skipped: list[PcbRuleResolutionError] = []
        winner = short_rules.select(
            a.rule_query, b.rule_query, "different_nets", "same_layer", skipped
        )
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if winner is None or (
            isinstance(winner, AltiumShortCircuitRule) and winner.allowed is True
        ):
            return True
        midpoint = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
        message = (
            f"Short-circuit constraint between {a.id} (net {a.net!r}) "
            f"and {b.id} (net {b.net!r})"
        )
        return ctx.push_violation(
            DrcViolation(
                rule_kind="ShortCircuit",
                rule_name=winner.name,
                severity="error",
                message=message,
                layer=layer_name,
                measured_nm=dist_nm,
                required_nm=0.0,
                location_nm=midpoint,
                witness_a_nm=pa,
                witness_b_nm=pb,
                primary=a.to_object_ref(layer_name),
                secondary=b.to_object_ref(layer_name),
            )
        )

    def _check_layer_hole_shorts(
        self,
        scene: DrcScene,
        layer: DrcLayerScene,
        short_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> None:
        if not layer.hole_indices or not layer.copper or layer.copper_tree is None:
            return
        holes = [scene.holes[hi] for hi in layer.hole_indices]
        bounds = np.asarray([h.bounds for h in holes], dtype=np.float64)
        qboxes = shapely.box(bounds[:, 0], bounds[:, 1], bounds[:, 2], bounds[:, 3])
        pairs = layer.copper_tree.query(qboxes)
        if pairs.shape[1] == 0:
            return
        copper = layer.copper
        for hi_pos, cj in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
            if ctx.truncated:
                return
            hole = holes[hi_pos]
            c_item = copper[cj]
            if hole.source is not None and c_item.source is not None:
                pk = (
                    (hole.source, c_item.source)
                    if hole.source <= c_item.source
                    else (c_item.source, hole.source)
                )
                if pk in layer_hits:
                    continue
            if not self._check_hole_pair(
                scene, hole, c_item, layer, short_rules, ctx
            ):
                return

    def _check_pair(
        self,
        scene: DrcScene,
        a: DrcCopperItem,
        b: DrcCopperItem,
        short_rules: PreparedBinaryRuleSet,
        layer_hits: set[tuple[tuple[str, int], tuple[str, int]]],
        ctx: DrcEvalContext,
    ) -> bool:
        if _short_pair_excluded(scene, a, b):
            return True
        hit = _short_pair_distance(a, b)
        if hit is None:
            return True
        skipped: list[PcbRuleResolutionError] = []
        winner = short_rules.select(
            a.rule_query, b.rule_query, "different_nets", "same_layer", skipped
        )
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if winner is None or (
            isinstance(winner, AltiumShortCircuitRule) and winner.allowed is True
        ):
            return True
        if a.source is not None and b.source is not None:
            pk = (
                (a.source, b.source) if a.source <= b.source else (b.source, a.source)
            )
            layer_hits.add(pk)
        dist_nm, pa, pb = hit
        midpoint = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
        message = (
            f"Short-circuit constraint between {a.id} (net {a.net!r}) "
            f"and {b.id} (net {b.net!r})"
        )
        return ctx.push_violation(
            DrcViolation(
                rule_kind="ShortCircuit",
                rule_name=winner.name,
                severity="error",
                message=message,
                layer=a.layer_name,
                measured_nm=dist_nm,
                required_nm=0.0,
                location_nm=midpoint,
                witness_a_nm=pa,
                witness_b_nm=pb,
                primary=a.to_object_ref(),
                secondary=b.to_object_ref(),
            )
        )

    def _check_hole_pair(
        self,
        scene: DrcScene,
        hole: DrcHoleItem,
        copper: DrcCopperItem,
        layer: DrcLayerScene,
        short_rules: PreparedBinaryRuleSet,
        ctx: DrcEvalContext,
    ) -> bool:
        if (
            copper.land_eclipsed_by_hole
            or (hole.source is not None and hole.source == copper.source)
            or _is_net_tie_hole_exempt(scene, hole, copper)
        ):
            return True
        if (
            hole.net is not None
            and copper.net is not None
            and _ascii_fold(hole.net) == _ascii_fold(copper.net)
        ):
            return True
        if (
            hole.net is None
            and copper.net is None
            and hole.component_index == copper.component_index
        ):
            return True
        hit = _short_hole_distance(hole, copper)
        if hit is None:
            return True
        skipped: list[PcbRuleResolutionError] = []
        winner = short_rules.select(
            hole.rule_query, copper.rule_query, "different_nets", "same_layer", skipped
        )
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if winner is None or (
            isinstance(winner, AltiumShortCircuitRule) and winner.allowed is True
        ):
            return True
        dist_nm, pa, pb = hit
        midpoint = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
        message = (
            f"Short-circuit constraint between {hole.id} (net {hole.net!r}) "
            f"and {copper.id} (net {copper.net!r})"
        )
        return ctx.push_violation(
            DrcViolation(
                rule_kind="ShortCircuit",
                rule_name=winner.name,
                severity="error",
                message=message,
                layer=layer.name,
                measured_nm=dist_nm,
                required_nm=0.0,
                location_nm=midpoint,
                witness_a_nm=pa,
                witness_b_nm=pb,
                primary=hole.to_object_ref(layer.name),
                secondary=copper.to_object_ref(),
            )
        )


class ModifiedPolygonEvaluator:
    """Evaluates enabled UnpouredPolygon rules against polygon shelved/invalidate flags."""

    @property
    def kind(self) -> str:
        return "UnpouredPolygon"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene = cast(DrcScene, scene)
        has_any_rule = any(
            r.rule_kind.strip().casefold() == "unpouredpolygon"
            for r in drc_scene.pcbdoc.rules
        )
        has_enabled = any(
            r.rule_kind.strip().casefold() == "unpouredpolygon" and r.enabled is True
            for r in drc_scene.pcbdoc.rules
        )
        if has_any_rule and not has_enabled:
            return
        for poly in drc_scene.polygons:
            if ctx.truncated:
                return
            if not has_any_rule:
                if not (poly.shelved or poly.copper_invalidate):
                    continue
                rule_name = "UnpouredPolygon"
            else:
                skipped: list[PcbRuleResolutionError] = []
                winner = select_manufacturing_rule(
                    drc_scene.pcbdoc.rules,
                    rule_kind="UnpouredPolygon",
                    query=poly.rule_query,
                    skipped=skipped,
                )
                ctx.record_passed_over([e.detail for e in skipped])
                if winner is None:
                    continue
                allow_modified = (
                    bool(winner.allow_unpoured)
                    if isinstance(winner, AltiumUnpouredPolygonRule)
                    else False
                )
                allow_shelved = (
                    bool(winner.allow_shelved)
                    if isinstance(winner, AltiumUnpouredPolygonRule)
                    else False
                )
                if poly.shelved:
                    violated = not allow_shelved
                elif poly.copper_invalidate:
                    violated = not allow_modified
                else:
                    violated = False
                if not violated:
                    continue
                rule_name = winner.name
            reason = (
                f"Polygon '{poly.name}' is shelved"
                if poly.shelved
                else f"Polygon '{poly.name}' is modified and needs repour"
            )
            ok = ctx.push_violation(
                DrcViolation(
                    rule_kind="UnpouredPolygon",
                    rule_name=rule_name,
                    severity="error",
                    message=reason,
                    layer=poly.layer_name,
                    location_nm=poly.location_nm,
                    witness_a_nm=poly.location_nm,
                    primary=DrcObjectRef(
                        kind="Polygon",
                        id=f"polygon.{poly.index}",
                        source=("polygon", poly.index),
                        layer=poly.layer_name,
                        net=poly.net,
                    ),
                )
            )
            if not ok:
                return


class DrcEngine:
    """Extensible DRC evaluator registry and orchestrator."""

    def __init__(self, evaluators: Iterable[DrcRuleEvaluator] = ()) -> None:
        self._evaluators: list[DrcRuleEvaluator] = list(evaluators)

    @classmethod
    def with_defaults(cls) -> DrcEngine:
        return cls(
            (
                ClearanceEvaluator(),
                ShortCircuitEvaluator(),
                BoardOutlineClearanceEvaluator(),
                ModifiedPolygonEvaluator(),
                UnRoutedNetEvaluator(),
                WidthEvaluator(),
                HoleSizeEvaluator(),
                HoleToHoleClearanceEvaluator(),
                MinimumAnnularRingEvaluator(),
                AcuteAngleEvaluator(),
                NetAntennaeEvaluator(),
                CreepageEvaluator(),
                LengthEvaluator(),
                MatchedLengthsEvaluator(),
                BackDrillingEvaluator(),
            )
        )

    def register(self, evaluator: DrcRuleEvaluator) -> DrcEngine:
        """Register an additional built-in or custom workflow rule evaluator."""
        self._evaluators.append(evaluator)
        return self

    def registered_rule_kinds(self) -> tuple[str, ...]:
        """Return the registered rule-kind identifiers in registration order."""
        return tuple(ev.kind for ev in self._evaluators)

    def inspect_board_rules(
        self,
        pcbdoc: AltiumPcbDoc,
        *,
        respect_board_drc_options: bool = False,
    ) -> tuple[dict[str, int], tuple[str, ...]]:
        """Return enabled built-in rule counts and unsupported rule kinds on a board."""
        canonical = {ev.kind.casefold(): ev.kind for ev in self._evaluators}
        board_opts = parse_drc_board_options(pcbdoc) if respect_board_drc_options else None
        enabled_counts: dict[str, int] = {}
        unsupported: set[str] = set()
        for rule in pcbdoc.rules:
            if rule.enabled is not True:
                continue
            rk = rule.rule_kind.strip()
            if board_opts is not None and not board_opts.allows_batch_rule_kind(rk):
                continue
            canon = canonical.get(rk.casefold())
            if canon is not None:
                enabled_counts[canon] = enabled_counts.get(canon, 0) + 1
            elif rk:
                unsupported.add(rk)
        return dict(sorted(enabled_counts.items())), tuple(sorted(unsupported))

    def run(self, pcbdoc: AltiumPcbDoc, options: DrcOptions | None = None) -> DrcReport:
        opts = options or DrcOptions()
        start = time.perf_counter()
        supported = {ev.kind.casefold() for ev in self._evaluators}
        allowed = (
            {k.casefold() for k in opts.enabled_rule_kinds}
            if opts.enabled_rule_kinds is not None
            else None
        )
        board_opts = parse_drc_board_options(pcbdoc)
        active_evaluators: list[DrcRuleEvaluator] = []
        for evaluator in self._evaluators:
            if allowed is not None and evaluator.kind.casefold() not in allowed:
                continue
            if (
                opts.respect_board_drc_options
                and board_opts.present
                and not board_opts.allows_batch_rule_kind(evaluator.kind)
            ):
                continue
            active_evaluators.append(evaluator)
        needs_geom = any(
            getattr(ev, "requires_geometric_scene", True) for ev in active_evaluators
        )
        if needs_geom:
            boc_active = any(
                ev.kind.casefold() == "boardoutlineclearance"
                for ev in active_evaluators
            )
            scene = DrcScene.from_pcbdoc(
                pcbdoc,
                include_keepouts=True,
                include_overlay=boc_active,
                use_repoured_copper=opts.use_repoured_copper,
                board_drc_options=board_opts,
                board_path=opts.board_path,
            )
        else:
            scene = DrcScene.timing_only(pcbdoc, board_drc_options=board_opts)
        ctx = DrcEvalContext(options=opts)
        for evaluator in active_evaluators:
            if ctx.truncated:
                break
            evaluator.evaluate(scene, ctx)

        violations = _apply_waived_violations(
            ctx.violations, pcbdoc, scene.waived_violations
        )
        active_batch_opts = (
            board_opts
            if opts.respect_board_drc_options and board_opts.present
            else None
        )
        summaries, coverage = _build_summaries(
            pcbdoc, supported, allowed, active_batch_opts, ctx, violations
        )
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return DrcReport(
            board_path=opts.board_path,
            violations=tuple(violations),
            rule_summaries=tuple(summaries),
            coverage=coverage,
            truncated=ctx.truncated,
            elapsed_ms=elapsed_ms,
            board_drc_options=board_opts if board_opts.present else None,
        )


def _is_net_tie_exempt(scene: DrcScene, a: DrcCopperItem, b: DrcCopperItem) -> bool:
    if (
        a.is_net_tie_member
        and b.is_net_tie_member
        and a.component_index is not None
        and a.component_index == b.component_index
    ):
        return True
    if a.is_net_tie_member and a.component_index is not None and b.net is not None:
        if _ascii_fold(b.net) in scene.net_tie_allowed_nets.get(a.component_index, ()):
            return True
    if b.is_net_tie_member and b.component_index is not None and a.net is not None:
        if _ascii_fold(a.net) in scene.net_tie_allowed_nets.get(b.component_index, ()):
            return True
    return False


def _is_net_tie_hole_exempt(
    scene: DrcScene, hole: DrcHoleItem, copper: DrcCopperItem
) -> bool:
    if (
        copper.is_net_tie_member
        and copper.component_index is not None
        and copper.component_index == hole.component_index
    ):
        return True
    if (
        copper.is_net_tie_member
        and copper.component_index is not None
        and hole.net is not None
    ):
        if _ascii_fold(hole.net) in scene.net_tie_allowed_nets.get(
            copper.component_index, ()
        ):
            return True
    if (
        hole.component_index is not None
        and hole.component_index in scene.net_tie_allowed_nets
        and copper.net is not None
    ):
        if _ascii_fold(copper.net) in scene.net_tie_allowed_nets[hole.component_index]:
            return True
    return False


def _apply_waived_violations(
    violations: list[DrcViolation],
    pcbdoc: AltiumPcbDoc,
    waived: tuple[WaivedViolationEntry, ...],
) -> list[DrcViolation]:
    if not waived or not violations:
        return violations
    rule_idx_by_key: dict[tuple[str, str], int] = {
        (r.rule_kind.strip().casefold(), r.name.strip().casefold()): r.index
        for r in pcbdoc.rules
    }
    out: list[DrcViolation] = []
    for v in violations:
        ridx = rule_idx_by_key.get(
            (v.rule_kind.strip().casefold(), v.rule_name.strip().casefold())
        )
        p1_kind = (
            v.primary.source[0] if v.primary.source is not None else v.primary.kind
        )
        p1_idx = v.primary.source[1] if v.primary.source is not None else None
        if v.secondary is not None:
            if v.secondary.source is not None:
                p2_kind, p2_idx = v.secondary.source
            elif v.secondary.kind in {"OutlineEdge", "CutoutEdge"}:
                p2_kind, p2_idx = "Board", 0
            else:
                p2_kind, p2_idx = v.secondary.kind, None
        else:
            p2_kind, p2_idx = "", None
        is_waived = any(
            waiver_matches(w, ridx, p1_kind, p1_idx, p2_kind, p2_idx) for w in waived
        )
        out.append(replace(v, waived=True) if is_waived else v)
    return out


def _build_summaries(
    pcbdoc: AltiumPcbDoc,
    supported: set[str],
    allowed: set[str] | None,
    batch_options: DrcBoardOptions | None,
    ctx: DrcEvalContext,
    violations: list[DrcViolation],
) -> tuple[list[DrcRuleSummary], DrcCoverage]:
    active_counts: dict[tuple[str, str], int] = {}
    waived_counts: dict[tuple[str, str], int] = {}
    for v in violations:
        vkey = (v.rule_kind, v.rule_name)
        if v.waived:
            waived_counts[vkey] = waived_counts.get(vkey, 0) + 1
        else:
            active_counts[vkey] = active_counts.get(vkey, 0) + 1
    summaries: list[DrcRuleSummary] = []
    unsupported: set[str] = set()
    evaluated = 0
    seen: set[tuple[str, str]] = set()
    for rule in pcbdoc.rules:
        rk = rule.rule_kind.strip()
        rk_fold = rk.casefold()
        enabled = rule.enabled is True
        in_filter = allowed is None or rk_fold in allowed
        batch_allowed = batch_options is None or batch_options.allows_batch_rule_kind(
            rk
        )
        is_supported = rk_fold in supported
        if enabled and in_filter and batch_allowed:
            if is_supported:
                evaluated += 1
            else:
                unsupported.add(rk)
        key = (rk, rule.name)
        vcount = active_counts.get(key, 0)
        wcount = waived_counts.get(key, 0)
        identity = (
            rule.unique_id.strip() or rule.name.strip() or f"index {rule.index}"
        ).casefold()
        pcount = ctx.passed_over_by_rule_key.get((rk_fold, identity), 0)
        if pcount == 0:
            pcount = ctx.passed_over_by_rule_key.get(
                (rk_fold, rule.name.strip().casefold()), 0
            )
        seen.add(key)
        if is_supported or vcount > 0 or wcount > 0 or pcount > 0:
            summaries.append(
                DrcRuleSummary(
                    rule_kind=rk,
                    rule_name=rule.name,
                    enabled=enabled,
                    violation_count=vcount,
                    waived_count=wcount,
                    passed_over_count=pcount,
                )
            )
    extra_keys = sorted(set(active_counts) | set(waived_counts))
    for key in extra_keys:
        if key not in seen:
            summaries.append(
                DrcRuleSummary(
                    rule_kind=key[0],
                    rule_name=key[1],
                    enabled=True,
                    violation_count=active_counts.get(key, 0),
                    waived_count=waived_counts.get(key, 0),
                )
            )
    coverage = DrcCoverage(
        rules_evaluated=evaluated,
        rules_passed_over=len(ctx.passed_over_by_rule),
        unsupported_rule_kinds=tuple(sorted(unsupported)),
        passed_over_notes=tuple(sorted(ctx.passed_over_notes)),
    )
    return summaries, coverage


def run_drc(pcbdoc: AltiumPcbDoc, options: DrcOptions | None = None) -> DrcReport:
    """Run all default DRC evaluators on one PcbDoc."""
    return DrcEngine.with_defaults().run(pcbdoc, options)
