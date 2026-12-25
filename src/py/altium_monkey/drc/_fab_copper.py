"""Copper-geometry fabrication DRC evaluators calibrated against Altium Designer 26.12.2.8.

Implements:
- ``AcuteAngleEvaluator`` (``AcuteAngle`` -- unioned-copper concave contour corners per net)
- ``NetAntennaeEvaluator`` (``NetAntennae`` -- dead vias and inward-probed dangling stubs)
"""

from __future__ import annotations

import math

import shapely
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry

from altium_monkey.altium_pcb_rule import AltiumAcuteAngleRule, AltiumNetAntennaeRule
from altium_monkey.fab.view.rule_resolution import PcbRuleResolutionError

from ._acute_contour import (
    angle_deg as _angle_deg,
    cluster_touching as _cluster_touching,
    dist as _dist,
    item_to_union_geom as _item_to_union_geom,
    outer_rings_of_union as _outer_rings_of_union,
    touching_pair_at_vertex as _touching_pair_at_vertex,
    unit_vec as _unit_vec,
)
from ._arc_math import ArcSpec, DiskSpec, SegSpec, exact_arc_distance_nm
from ._fab_drill import _flush_initial_skipped, _parse_float, _parse_length_nm
from ._models import DrcEvalContext, DrcViolation
from ._scene import DrcCopperItem, DrcLayerScene, DrcScene

_ANGLE_EPS_DEG = 1e-3
_MIN_ANGLE_DEG = 1e-4
_MIN_STROKE_LEN_NM = 100.0
_CHORD_QUERY_PAD_NM = 1_000.0


def _net_key(net: str | None) -> str | None:
    if net is None:
        return None
    stripped = net.strip()
    return stripped.casefold() if stripped else None


def _same_named_net(a: DrcCopperItem, b: DrcCopperItem) -> bool:
    na = _net_key(a.net)
    nb = _net_key(b.net)
    return na is not None and na == nb


# ---------------------------------------------------------------------------
# 1. AcuteAngleEvaluator (2D unioned-copper concave contour analysis)
# ---------------------------------------------------------------------------


def _collect_teardrop_sources(scene: DrcScene) -> set[tuple[str, int]]:
    out: set[tuple[str, int]] = set()
    for idx, tr in enumerate(scene.pcbdoc.tracks):
        if int(getattr(tr, "_flags1_raw", getattr(tr, "_raw_flags1", 0)) or 0) & 0x10:
            out.add(("track", idx))
    for idx, arc in enumerate(scene.pcbdoc.arcs):
        if int(getattr(arc, "_flags1_raw", getattr(arc, "_raw_flags1", 0)) or 0) & 0x10:
            out.add(("arc", idx))
    for idx, reg in enumerate(scene.pcbdoc.regions):
        if int(getattr(reg, "_flags1_raw", getattr(reg, "_raw_flags1", 0)) or 0) & 0x10:
            out.add(("region", idx))
    for idx, reg in enumerate(getattr(scene.pcbdoc, "shapebased_regions", ()) or ()):
        if int(getattr(reg, "_flags1_raw", getattr(reg, "_raw_flags1", 0)) or 0) & 0x10:
            out.add(("shapebased_region", idx))
    return out


def _scan_acute_ring(
    ring: list[tuple[float, float]],
    cluster: list[int],
    layer: DrcLayerScene,
    rule_name: str,
    min_deg: float,
    ctx: DrcEvalContext,
) -> bool:
    n = len(ring)
    for i in range(n):
        prev = ring[(i - 1) % n]
        curr = ring[i]
        nxt = ring[(i + 1) % n]
        cross = (curr[0] - prev[0]) * (nxt[1] - curr[1]) - (curr[1] - prev[1]) * (nxt[0] - curr[0])
        if cross >= 0.0:
            continue
        u = _unit_vec(curr, prev)
        v = _unit_vec(curr, nxt)
        if u is None or v is None:
            continue
        deg = _angle_deg(u, v)
        if deg <= _MIN_ANGLE_DEG or deg >= min_deg - _ANGLE_EPS_DEG:
            continue
        pair = _touching_pair_at_vertex(curr, cluster, layer)
        if pair is None:
            continue
        i1, i2 = pair
        item_a = layer.copper[i1]
        item_b = layer.copper[i2]
        msg = (
            f"Acute Angle constraint ({deg:.2f} deg < {min_deg:.2f} deg) "
            f"between {item_a.id} and {item_b.id} ({layer.name})"
        )
        if not ctx.push_violation(
            DrcViolation(
                rule_kind="AcuteAngle",
                rule_name=rule_name,
                severity="error",
                message=msg,
                layer=layer.name,
                location_nm=curr,
                witness_a_nm=curr,
                witness_b_nm=curr,
                primary=item_a.to_object_ref(),
                secondary=item_b.to_object_ref(),
            )
        ):
            return False
    return True


def _eval_acute_net(
    layer: DrcLayerScene,
    indices: list[int],
    rules: object,
    tol: float,
    ctx: DrcEvalContext,
) -> bool:
    from altium_monkey.fab.view.rule_resolution import PreparedUnaryRuleSet

    assert isinstance(rules, PreparedUnaryRuleSet)
    if len(indices) < 2:
        return True
    rep_ci = next(
        (
            ci
            for ci in indices
            if layer.copper[ci].clearance_obj == "Track"
            and layer.copper[ci].polygon_owner_index is None
        ),
        indices[0],
    )
    skipped: list[PcbRuleResolutionError] = []
    rule = rules.select(layer.copper[rep_ci].rule_query, skipped)
    if skipped:
        ctx.record_passed_over([e.detail for e in skipped])
    if not isinstance(rule, AltiumAcuteAngleRule):
        return True
    min_deg = _parse_float(rule.minimum or rule.minimum_angle, 90.0)
    if min_deg <= 0.0:
        return True
    filtered = (
        [
            ci
            for ci in indices
            if layer.copper[ci].clearance_obj == "Track"
            and layer.copper[ci].polygon_owner_index is None
        ]
        if rule.check_tracks_only is True
        else indices
    )
    if len(filtered) < 2:
        return True
    for cluster in _cluster_touching(layer, filtered, tol):
        geoms = [
            g for ci in cluster if (g := _item_to_union_geom(layer.copper[ci])) is not None
        ]
        if len(geoms) < 2:
            continue
        merged = shapely.unary_union(geoms)
        for ring in _outer_rings_of_union(merged):
            if not _scan_acute_ring(ring, cluster, layer, rule.name, min_deg, ctx):
                return False
    return True


def _eval_acute_layer(
    layer: DrcLayerScene,
    rules: object,
    teardrops: set[tuple[str, int]],
    tol: float,
    ctx: DrcEvalContext,
) -> bool:
    if layer.copper_tree is None:
        return True
    by_net: dict[str, list[int]] = {}
    for ci, item in enumerate(layer.copper):
        if (
            item.is_keepout
            or item.land_eclipsed_by_hole
            or item.clearance_obj == "Text"
            or (item.source is not None and item.source in teardrops)
        ):
            continue
        nkey = _net_key(item.net)
        if nkey is not None:
            by_net.setdefault(nkey, []).append(ci)
    for nkey in sorted(by_net):
        if not _eval_acute_net(layer, by_net[nkey], rules, tol, ctx):
            return False
    return True


class AcuteAngleEvaluator:
    """Built-in evaluator for Altium ``AcuteAngle`` copper junction rules."""

    kind: str = "AcuteAngle"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        rules = scene.prepared_unary_rules("AcuteAngle")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        teardrops = _collect_teardrop_sources(scene)
        tol = ctx.options.tolerance_nm
        for layer in scene.layers:
            if layer.is_plane or ctx.truncated:
                continue
            if not _eval_acute_layer(layer, rules, teardrops, tol, ctx):
                return


# ---------------------------------------------------------------------------
# 2. NetAntennaeEvaluator (inward-probed stubs + dead vias)
# ---------------------------------------------------------------------------


def _stroke_endpoints(
    item: DrcCopperItem,
) -> tuple[tuple[float, float], tuple[float, float], float, float, ArcSpec | None] | None:
    if item.is_keepout or item.polygon_owner_index is not None:
        return None
    if item.clearance_obj == "Track" and item.seg_spec is not None:
        s = item.seg_spec
        p0, p1 = (s.x0, s.y0), (s.x1, s.y1)
        length = _dist(p0, p1)
        return (p0, p1, s.half_width, length, None) if length >= _MIN_STROKE_LEN_NM else None
    if item.clearance_obj == "Arc" and item.arc_spec is not None:
        a = item.arc_spec
        if abs(a.sweep) >= math.tau - 1e-4:
            return None
        length = a.radius * abs(a.sweep)
        return (a.p0, a.p1, a.half_width, length, a) if length >= _MIN_STROKE_LEN_NM else None
    return None


def _inward_probe(
    stroke: tuple[tuple[float, float], tuple[float, float], float, float, ArcSpec | None],
    at_start: bool,
    max_stub_nm: float,
) -> tuple[
    ArcSpec | None,
    SegSpec | None,
    DiskSpec | None,
    BaseGeometry,
    float,
    tuple[float, float, float, float],
]:
    p0, p1, hw, length, arc = stroke
    end_pt = p0 if at_start else p1
    if max_stub_nm <= 1e-6:
        geom = Point(end_pt[0], end_pt[1])
        b = (end_pt[0] - hw, end_pt[1] - hw, end_pt[0] + hw, end_pt[1] + hw)
        return None, None, DiskSpec(end_pt[0], end_pt[1], hw), geom, hw, b
    if arc is not None:
        ratio = max(0.0, min(1.0, max_stub_nm / (2.0 * max(arc.radius, 1.0))))
        delta = min(2.0 * math.asin(ratio), abs(arc.sweep))
        if at_start:
            st = arc.start
            sw = math.copysign(delta, arc.sweep)
        else:
            st = arc.start + arc.sweep
            sw = math.copysign(delta, -arc.sweep)
        sub = ArcSpec(arc.cx, arc.cy, arc.radius, st, sw, hw)
        steps = max(4, int(math.ceil(abs(sw) / (math.pi / 12.0))))
        pts = [
            (arc.cx + arc.radius * math.cos(st + sw * k / steps),
             arc.cy + arc.radius * math.sin(st + sw * k / steps))
            for k in range(steps + 1)
        ]
        geom = LineString(pts)
        b = (arc.cx - arc.radius - hw, arc.cy - arc.radius - hw, arc.cx + arc.radius + hw, arc.cy + arc.radius + hw)
        return sub, None, None, geom, hw, b
    other_pt = p1 if at_start else p0
    u = _unit_vec(end_pt, other_pt)
    if u is None:
        geom = Point(end_pt[0], end_pt[1])
        b = (end_pt[0] - hw, end_pt[1] - hw, end_pt[0] + hw, end_pt[1] + hw)
        return None, None, DiskSpec(end_pt[0], end_pt[1], hw), geom, hw, b
    reach = min(max_stub_nm, length)
    q = (end_pt[0] + u[0] * reach, end_pt[1] + u[1] * reach)
    seg = SegSpec(end_pt[0], end_pt[1], q[0], q[1], hw)
    geom = LineString([end_pt, q])
    b = (min(end_pt[0], q[0]) - hw, min(end_pt[1], q[1]) - hw, max(end_pt[0], q[0]) + hw, max(end_pt[1], q[1]) + hw)
    return None, seg, None, geom, hw, b


def _probe_touches_item(
    probe: tuple[
        ArcSpec | None,
        SegSpec | None,
        DiskSpec | None,
        BaseGeometry,
        float,
        tuple[float, float, float, float],
    ],
    other: DrcCopperItem,
    tol: float,
) -> bool:
    p_arc, p_seg, p_disk, p_center, hw, _ = probe
    if other.arc_spec is not None or other.seg_spec is not None or other.disk_spec is not None:
        exact = exact_arc_distance_nm(
            p_arc, p_seg, p_disk, p_center,
            other.arc_spec, other.seg_spec, other.disk_spec, other.geometry,
        )
        if exact is not None:
            return exact[0] <= tol
    return bool(shapely.dwithin(p_center, other.geometry, hw + tol))


def _probe_touching_copper(
    probe: tuple[
        ArcSpec | None,
        SegSpec | None,
        DiskSpec | None,
        BaseGeometry,
        float,
        tuple[float, float, float, float],
    ],
    self_idx: int,
    item: DrcCopperItem,
    layer: DrcLayerScene,
    ignore: set[tuple[int, int]] | None,
    layer_idx: int,
    tol: float,
) -> tuple[list[int], bool]:
    if layer.copper_tree is None:
        return [], False
    x0, y0, x1, y1 = probe[5]
    pad = tol + _CHORD_QUERY_PAD_NM
    qbox = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    non_poly: list[int] = []
    hit_poly = False
    for j_raw in layer.copper_tree.query(qbox):
        j = int(j_raw)
        if j == self_idx:
            continue
        if ignore is not None and (layer_idx, j) in ignore:
            continue
        other = layer.copper[j]
        if other.is_keepout or other.clearance_obj == "Text" or not _same_named_net(item, other):
            continue
        if item.source is not None and item.source == other.source:
            continue
        if _probe_touches_item(probe, other, tol):
            if other.polygon_owner_index is not None:
                hit_poly = True
            else:
                non_poly.append(j)
    return non_poly, hit_poly


def _stroke_fires_raw(
    stroke: tuple[tuple[float, float], tuple[float, float], float, float, ArcSpec | None],
    ci: int,
    item: DrcCopperItem,
    layer: DrcLayerScene,
    max_stub_nm: float,
    tol: float,
) -> bool:
    pr0 = _inward_probe(stroke, True, max_stub_nm)
    pr1 = _inward_probe(stroke, False, max_stub_nm)
    n0, p0 = _probe_touching_copper(pr0, ci, item, layer, None, 0, tol)
    n1, p1 = _probe_touching_copper(pr1, ci, item, layer, None, 0, tol)
    if (not n0 and not p0) or (not n1 and not p1):
        return True
    if not p0 and not p1 and len(n0) == 1 and len(n1) == 1 and n0[0] == n1[0]:
        if layer.copper[n0[0]].clearance_obj in {"Track", "Arc"} and 2.0 * stroke[2] >= stroke[3]:
            return True
    return False


def _collect_silent_dead_end_stubs(
    scene: DrcScene, rules: object, tol: float
) -> set[tuple[int, int]]:
    from altium_monkey.fab.view.rule_resolution import PreparedUnaryRuleSet

    assert isinstance(rules, PreparedUnaryRuleSet)
    silent: set[tuple[int, int]] = set()
    pad = tol + _CHORD_QUERY_PAD_NM
    for li, layer in enumerate(scene.layers):
        if layer.is_plane or layer.copper_tree is None:
            continue
        for ci, item in enumerate(layer.copper):
            stroke = _stroke_endpoints(item)
            if stroke is None or _net_key(item.net) is None:
                continue
            x0, y0, x1, y1 = item.bounds
            qbox = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
            total_conn = 0
            seen_polys: set[int] = set()
            for j_raw in layer.copper_tree.query(qbox):
                j = int(j_raw)
                if j == ci:
                    continue
                other = layer.copper[j]
                if (
                    other.is_keepout
                    or other.clearance_obj == "Text"
                    or not _same_named_net(item, other)
                    or (item.source is not None and item.source == other.source)
                ):
                    continue
                if shapely.dwithin(item.geometry, other.geometry, tol):
                    if other.polygon_owner_index is not None:
                        if other.polygon_owner_index not in seen_polys:
                            seen_polys.add(other.polygon_owner_index)
                            total_conn += 1
                    else:
                        total_conn += 1
                    if total_conn >= 2:
                        break
            if total_conn <= 1:
                rule = rules.select(item.rule_query, [])
                if not isinstance(rule, AltiumNetAntennaeRule):
                    continue
                max_stub_nm = max(0.0, _parse_length_nm(rule.net_antennae_tolerance, 0.0))
                if not _stroke_fires_raw(stroke, ci, item, layer, max_stub_nm, tol):
                    silent.add((li, ci))
    return silent


def _collect_signal_via_connections(
    li: int,
    layer: DrcLayerScene,
    silent_stubs: set[tuple[int, int]],
    via_rep: dict[int, tuple[int, int]],
    non_poly: dict[int, set[tuple[int, int]]],
    polys: dict[int, set[tuple[int, int]]],
    tol: float,
) -> None:
    if layer.copper_tree is None:
        return
    pad = tol + _CHORD_QUERY_PAD_NM
    for ci, item in enumerate(layer.copper):
        if item.clearance_obj != "Via" or item.is_keepout:
            continue
        if item.source is None or item.source[0] != "via" or _net_key(item.net) is None:
            continue
        via_idx = item.source[1]
        via_rep.setdefault(via_idx, (li, ci))
        x0, y0, x1, y1 = item.bounds
        qbox = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
        for j_raw in layer.copper_tree.query(qbox):
            j = int(j_raw)
            if j == ci or (li, j) in silent_stubs:
                continue
            other = layer.copper[j]
            if (
                other.is_keepout
                or other.clearance_obj == "Text"
                or other.source == item.source
                or not _same_named_net(item, other)
            ):
                continue
            if shapely.dwithin(item.geometry, other.geometry, tol):
                if other.polygon_owner_index is not None:
                    polys.setdefault(via_idx, set()).add((li, other.polygon_owner_index))
                else:
                    non_poly.setdefault(via_idx, set()).add((li, j))


def _collect_plane_via_connections(
    layer: DrcLayerScene,
    scene: DrcScene,
    via_rep: dict[int, tuple[int, int]],
    has_plane: set[int],
    tol: float,
) -> None:
    if not layer.is_plane or not layer.copper or layer.copper_tree is None:
        return
    pad = tol + _CHORD_QUERY_PAD_NM
    for hole_idx in layer.hole_indices:
        hole = scene.holes[hole_idx]
        if hole.source is None or hole.source[0] != "via" or hole.source[1] not in via_rep:
            continue
        if hole.source in layer.plane_antipad_sources:
            continue
        hole_net = _net_key(hole.net)
        if hole_net is None:
            continue
        x0, y0, x1, y1 = hole.bounds
        qbox = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
        for j_raw in layer.copper_tree.query(qbox):
            plane = layer.copper[int(j_raw)]
            if _net_key(plane.net) == hole_net and shapely.dwithin(
                hole.geometry, plane.geometry, tol
            ):
                has_plane.add(hole.source[1])
                break


def _check_dead_vias(
    scene: DrcScene,
    rules: object,
    silent_stubs: set[tuple[int, int]],
    ctx: DrcEvalContext,
) -> bool:
    from altium_monkey.fab.view.rule_resolution import PreparedUnaryRuleSet

    assert isinstance(rules, PreparedUnaryRuleSet)
    tol = ctx.options.tolerance_nm
    non_poly: dict[int, set[tuple[int, int]]] = {}
    polys: dict[int, set[tuple[int, int]]] = {}
    has_plane: set[int] = set()
    via_rep: dict[int, tuple[int, int]] = {}
    for li, layer in enumerate(scene.layers):
        if not layer.is_plane:
            _collect_signal_via_connections(
                li, layer, silent_stubs, via_rep, non_poly, polys, tol
            )
    for layer in scene.layers:
        _collect_plane_via_connections(layer, scene, via_rep, has_plane, tol)

    for via_idx in sorted(via_rep):
        count = (
            len(non_poly.get(via_idx, ()))
            + len(polys.get(via_idx, ()))
            + (2 if via_idx in has_plane else 0)
        )
        if count >= 2:
            continue
        li, ci = via_rep[via_idx]
        item = scene.layers[li].copper[ci]
        skipped: list[PcbRuleResolutionError] = []
        rule = rules.select(item.rule_query, skipped)
        if skipped:
            ctx.record_passed_over([e.detail for e in skipped])
        if not isinstance(rule, AltiumNetAntennaeRule):
            continue
        x0, y0, x1, y1 = item.bounds
        loc = (0.5 * (x0 + x1), 0.5 * (y0 + y1))
        if not ctx.push_violation(
            DrcViolation(
                rule_kind="NetAntennae",
                rule_name=rule.name,
                severity="error",
                message=f"Net Antennae: Via {item.id} connected on {count} copper layer(s)",
                layer="Multi-Layer",
                location_nm=loc,
                witness_a_nm=loc,
                primary=item.to_object_ref(),
            )
        ):
            return False
    return True


def _emit_stub(
    item: DrcCopperItem,
    layer_name: str,
    rule_name: str,
    end_pt: tuple[float, float],
    max_stub_nm: float,
    ctx: DrcEvalContext,
) -> bool:
    msg = f"Net Antennae: {item.id} stub (tol {max_stub_nm / 1e6:.3f} mm) on {layer_name}"
    return ctx.push_violation(
        DrcViolation(
            rule_kind="NetAntennae",
            rule_name=rule_name,
            severity="error",
            message=msg,
            layer=layer_name,
            required_nm=max_stub_nm,
            location_nm=end_pt,
            witness_a_nm=end_pt,
            primary=item.to_object_ref(),
        )
    )


def _check_stroke_stub(
    ci: int,
    item: DrcCopperItem,
    layer: DrcLayerScene,
    li: int,
    rules: object,
    silent_stubs: set[tuple[int, int]],
    tol: float,
    ctx: DrcEvalContext,
) -> bool:
    from altium_monkey.fab.view.rule_resolution import PreparedUnaryRuleSet

    assert isinstance(rules, PreparedUnaryRuleSet)
    if _net_key(item.net) is None:
        return True
    stroke = _stroke_endpoints(item)
    if stroke is None:
        return True
    skipped: list[PcbRuleResolutionError] = []
    rule = rules.select(item.rule_query, skipped)
    if skipped:
        ctx.record_passed_over([e.detail for e in skipped])
    if not isinstance(rule, AltiumNetAntennaeRule):
        return True
    max_stub_nm = max(0.0, _parse_length_nm(rule.net_antennae_tolerance, 0.0))
    pr0 = _inward_probe(stroke, True, max_stub_nm)
    pr1 = _inward_probe(stroke, False, max_stub_nm)
    n0, p0 = _probe_touching_copper(pr0, ci, item, layer, silent_stubs, li, tol)
    n1, p1 = _probe_touching_copper(pr1, ci, item, layer, silent_stubs, li, tol)
    open0 = not n0 and not p0
    open1 = not n1 and not p1
    if open0 and not _emit_stub(item, layer.name, rule.name, stroke[0], max_stub_nm, ctx):
        return False
    if open1 and not _emit_stub(item, layer.name, rule.name, stroke[1], max_stub_nm, ctx):
        return False
    is_short_stub = (
        not open0
        and not open1
        and not p0
        and not p1
        and len(n0) == 1
        and len(n1) == 1
        and n0[0] == n1[0]
        and layer.copper[n0[0]].clearance_obj in {"Track", "Arc"}
        and 2.0 * stroke[2] >= stroke[3]
    )
    if is_short_stub:
        return _emit_stub(item, layer.name, rule.name, stroke[1], max_stub_nm, ctx)
    return True


class NetAntennaeEvaluator:
    """Built-in evaluator for Altium ``NetAntennae`` dead vias and dangling stubs."""

    kind: str = "NetAntennae"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        rules = scene.prepared_unary_rules("NetAntennae")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        tol = ctx.options.tolerance_nm
        silent_stubs = _collect_silent_dead_end_stubs(scene, rules, tol)
        if not _check_dead_vias(scene, rules, silent_stubs, ctx):
            return
        for li, layer in enumerate(scene.layers):
            if layer.is_plane or layer.copper_tree is None or ctx.truncated:
                continue
            for ci, item in enumerate(layer.copper):
                if not _check_stroke_stub(
                    ci, item, layer, li, rules, silent_stubs, tol, ctx
                ):
                    return
