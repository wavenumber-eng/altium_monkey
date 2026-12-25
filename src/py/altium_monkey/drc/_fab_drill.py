"""Copper & drill fabrication DRC evaluators calibrated against Altium Designer 26.12.2.8.

Implements:
- ``WidthEvaluator`` (``Width`` - signal tracks & arcs with per-layer overrides)
- ``HoleSizeEvaluator`` (``HoleSize`` - absolute & percentage modes, round/square/slotted holes)
- ``HoleToHoleClearanceEvaluator`` (``HoleToHoleClearance`` - 3D Z-span & stacked-microvia aware)
- ``MinimumAnnularRingEvaluator`` (``MinimumAnnularRing`` - plated pads & vias across drill span)
"""

from __future__ import annotations

import math
from typing import Any

import shapely
from shapely import STRtree
from shapely.ops import nearest_points

from altium_monkey.altium_pcb_enums import PadHoleShape, PadShape, PcbViaMode
from altium_monkey.altium_pcb_rule import (
    AltiumHoleSizeRule,
    AltiumHoleToHoleClearanceRule,
    AltiumMinimumAnnularRingRule,
    AltiumWidthRule,
)
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab.view.resolved_inputs import _mode2_full_stack_land_row
from altium_monkey.fab.view.rule_resolution import PcbRuleResolutionError

from ._arc_math import DiskSpec, SegSpec, _point_to_segment
from ._models import DrcEvalContext, DrcViolation
from ._scene import DrcCopperItem, DrcHoleItem, DrcLayerScene, DrcScene

_INTERNAL_UNIT_NM = 2.54
_MIL_NM = 25_400.0
_PERCENT_TOL = 1e-4
_ANALYTIC_H2H_EPS_NM = 1.27
# Buffer added to STRtree AABB queries so inscribed circular polygon chord error
# (_DRC_CHORD_NM = 500 nm) can never prune a boundary pair before analytic checks.
_CHORD_QUERY_PAD_NM = 1_000.0

_LAYER_KEY_TO_ENUM: dict[str, PcbLayer] = {
    "TOP": PcbLayer.TOP,
    "TOPLAYER": PcbLayer.TOP,
    "BOTTOM": PcbLayer.BOTTOM,
    "BOTTOMLAYER": PcbLayer.BOTTOM,
    **{f"MID{i}": getattr(PcbLayer, f"MID{i}") for i in range(1, 31)},
    **{f"MIDLAYER{i}": getattr(PcbLayer, f"MID{i}") for i in range(1, 31)},
}


def _try_parse_length_nm(raw: str) -> float | None:
    text = raw.strip().lower()
    if not text:
        return None
    try:
        if text.endswith("mil"):
            return float(text[:-3].strip()) * _MIL_NM
        if text.endswith("mm"):
            return float(text[:-2].strip()) * 1_000_000.0
        if text.endswith("um"):
            return float(text[:-2].strip()) * 1_000.0
        if text.endswith("in"):
            return float(text[:-2].strip()) * 25_400_000.0
        return float(text) * _MIL_NM
    except ValueError:
        return None


def _parse_length_nm(raw: str, default_mils: float = 0.0) -> float:
    parsed = _try_parse_length_nm(raw)
    return parsed if parsed is not None else default_mils * _MIL_NM


def _parse_float(raw: str, default: float) -> float:
    text = raw.strip().rstrip("%").strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _normalize_width_layer_key(layer_name: str) -> str:
    compact = "".join(ch.upper() for ch in layer_name if ch.isascii() and ch.isalnum())
    if compact in {"TOP", "TOPLAYER"}:
        return "TOPLAYER"
    if compact in {"BOTTOM", "BOTTOMLAYER"}:
        return "BOTTOMLAYER"
    if compact.startswith("MID") and not compact.startswith("MIDLAYER"):
        rest = compact[3:]
        if rest.isdigit():
            return f"MIDLAYER{rest}"
    return compact


def _layer_enum_for_scene(layer: DrcLayerScene) -> PcbLayer | None:
    for token in (layer.key, layer.name):
        norm = _normalize_width_layer_key(token)
        if norm in _LAYER_KEY_TO_ENUM:
            return _LAYER_KEY_TO_ENUM[norm]
        up = token.strip().upper()
        if up in _LAYER_KEY_TO_ENUM:
            return _LAYER_KEY_TO_ENUM[up]
    return None


def _flush_initial_skipped(skipped: tuple[PcbRuleResolutionError, ...], ctx: DrcEvalContext) -> None:
    if skipped:
        ctx.record_passed_over([e.detail for e in skipped])


def _pad_land_metrics_iu(pad: Any, layer: PcbLayer) -> tuple[float, float, int, bool]:
    """Return ``(w_iu, h_iu, shape, has_copper)`` for ``pad`` on ``layer``."""
    if layer not in {PcbLayer.TOP, PcbLayer.BOTTOM} and pad.is_copper_land_removed(layer):
        return (0.0, 0.0, 0, False)
    if int(getattr(pad, "pad_mode", 0) or 0) == 0:
        w_iu = float(getattr(pad, "top_width", 0) or getattr(pad, "width", 0) or 0)
        h_iu = float(getattr(pad, "top_height", 0) or getattr(pad, "height", 0) or 0)
        shape = int(pad.effective_top_shape)
        alt_override = pad._layer_alt_shape_override(PcbLayer.TOP)
    else:
        full_row = _mode2_full_stack_land_row(pad, layer)
        if full_row is not None:
            w_iu, h_iu, shape = float(full_row[0]), float(full_row[1]), int(full_row[2])
            alt_override = None
        else:
            w_raw, h_raw = pad._layer_size(layer)
            w_iu, h_iu = float(w_raw), float(h_raw)
            shape = int(pad._layer_shape(layer))
            alt_override = pad._layer_alt_shape_override(layer)
    no_copper_shape = shape in {0, 5, 6, 7, 8} or (shape == 4 and alt_override is None)
    has_copper = (not no_copper_shape) and w_iu > 0.0 and h_iu > 0.0
    return (w_iu, h_iu, shape, has_copper)


# ---------------------------------------------------------------------------
# 1. WidthEvaluator
# ---------------------------------------------------------------------------


def _stroke_width_nm(scene: DrcScene, item: DrcCopperItem) -> float | None:
    if item.is_keepout or item.polygon_owner_index is not None:
        return None
    if item.source is not None:
        kind, idx = item.source
        if kind == "arc" and 0 <= idx < len(scene.pcbdoc.arcs):
            return abs(float(scene.pcbdoc.arcs[idx].width)) * _INTERNAL_UNIT_NM
        if kind == "track" and 0 <= idx < len(scene.pcbdoc.tracks):
            return abs(float(scene.pcbdoc.tracks[idx].width)) * _INTERNAL_UNIT_NM
    if item.clearance_obj not in {"Track", "Arc"}:
        return None
    if item.seg_spec is not None:
        return 2.0 * item.seg_spec.half_width
    if item.arc_spec is not None:
        return 2.0 * item.arc_spec.half_width
    if item.disk_spec is not None:
        return 2.0 * item.disk_spec.radius
    return None


def _width_bounds_nm(rule: AltiumWidthRule, layer: DrcLayerScene) -> tuple[float, float]:
    min_nm = _parse_length_nm(rule.minimum_width, 10.0)
    max_nm = _parse_length_nm(rule.maximum_width, 10.0)
    raw_metrics = {k.strip().upper(): v for k, v in rule.layer_metrics.items()}
    for token in (layer.key, layer.name):
        metric = raw_metrics.get(_normalize_width_layer_key(token))
        if metric is None:
            continue
        if metric.minimum:
            parsed_min = _try_parse_length_nm(metric.minimum)
            if parsed_min is not None:
                min_nm = parsed_min
        if metric.maximum:
            parsed_max = _try_parse_length_nm(metric.maximum)
            if parsed_max is not None:
                max_nm = parsed_max
        break
    return min_nm, max_nm


class WidthEvaluator:
    """Built-in evaluator for Altium ``Width`` routing/copper width rules."""

    kind: str = "Width"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        rules = scene.prepared_unary_rules("Width")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        tol = ctx.options.tolerance_nm
        for layer in scene.layers:
            if layer.is_plane or ctx.truncated:
                continue
            for item in layer.copper:
                if item.rule_query.differential_pair_name is not None:
                    continue
                width_nm = _stroke_width_nm(scene, item)
                if width_nm is None:
                    continue
                skipped: list[PcbRuleResolutionError] = []
                rule = rules.select(item.rule_query, skipped)
                if skipped:
                    ctx.record_passed_over([e.detail for e in skipped])
                if not isinstance(rule, AltiumWidthRule):
                    continue
                min_nm, max_nm = _width_bounds_nm(rule, layer)
                if min_nm > 0.0 and width_nm + tol < min_nm:
                    target_nm, cmp_tok = min_nm, "<"
                elif max_nm > 0.0 and width_nm - tol > max_nm:
                    target_nm, cmp_tok = max_nm, ">"
                else:
                    continue
                x0, y0, x1, y1 = item.bounds
                loc = (0.5 * (x0 + x1), 0.5 * (y0 + y1))
                msg = (
                    f"Width constraint ({width_nm / 1e6:.3f} mm {cmp_tok} "
                    f"{target_nm / 1e6:.3f} mm) on {item.id} ({layer.name})"
                )
                if not ctx.push_violation(
                    DrcViolation(
                        rule_kind="Width",
                        rule_name=rule.name,
                        severity="error",
                        message=msg,
                        layer=layer.name,
                        measured_nm=width_nm,
                        required_nm=target_nm,
                        location_nm=loc,
                        primary=item.to_object_ref(),
                    )
                ):
                    return


# ---------------------------------------------------------------------------
# 2. HoleSizeEvaluator
# ---------------------------------------------------------------------------


def _hole_dims(scene: DrcScene, hole: DrcHoleItem) -> tuple[float, float | None, float, bool, bool] | None:
    if hole.source is None:
        return None
    kind, idx = hole.source
    if kind == "pad" and 0 <= idx < len(scene.pcbdoc.pads):
        pad = scene.pcbdoc.pads[idx]
        diam_nm = float(abs(pad.hole_size)) * _INTERNAL_UNIT_NM
        if diam_nm <= 0.0:
            return None
        raw_shape = int(getattr(pad, "hole_shape", 0) or 0)
        slot_nm = float(abs(getattr(pad, "slot_size", 0) or 0)) * _INTERNAL_UNIT_NM
        is_slot = raw_shape == int(PadHoleShape.SLOT)
        is_square = raw_shape == int(PadHoleShape.SQUARE)
        extra_len: float | None = None
        if is_slot and slot_nm > 0.0:
            extra_len = slot_nm
        elif is_square and slot_nm > 0.0 and abs(slot_nm - diam_nm) > 1.0:
            extra_len = slot_nm
        w_iu, h_iu, _, has_copper = _pad_land_metrics_iu(pad, PcbLayer.TOP)
        min_land_nm = (
            min(abs(float(w_iu)), abs(float(h_iu))) * _INTERNAL_UNIT_NM
            if has_copper
            else 0.0
        )
        return diam_nm, extra_len, min_land_nm, is_slot, is_square
    if kind == "via" and 0 <= idx < len(scene.pcbdoc.vias):
        via = scene.pcbdoc.vias[idx]
        diam_nm = float(abs(via.hole_size)) * _INTERNAL_UNIT_NM
        if diam_nm <= 0.0:
            return None
        min_land_nm = float(abs(via.diameter)) * _INTERNAL_UNIT_NM
        return diam_nm, None, min_land_nm, False, False
    return None


class HoleSizeEvaluator:
    """Built-in evaluator for Altium ``HoleSize`` rules (absolute and percentage)."""

    kind: str = "HoleSize"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        rules = scene.prepared_unary_rules("HoleSize")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        tol = ctx.options.tolerance_nm
        for hole in scene.holes:
            dims = _hole_dims(scene, hole)
            if dims is None:
                continue
            skipped: list[PcbRuleResolutionError] = []
            rule = rules.select(hole.rule_query, skipped)
            if skipped:
                ctx.record_passed_over([e.detail for e in skipped])
            if not isinstance(rule, AltiumHoleSizeRule):
                continue
            diam_nm, extra_len, min_land_nm, is_slot, is_square = dims
            abs_mode = rule.absolute_values is not False
            hit = (
                _eval_hole_size_abs(rule, hole.id, diam_nm, extra_len, is_slot, is_square, tol)
                if abs_mode
                else _eval_hole_size_pct(rule, hole.id, diam_nm, min_land_nm)
            )
            if hit is None:
                continue
            measured_nm, required_nm, msg = hit
            x0, y0, x1, y1 = hole.bounds
            if not ctx.push_violation(
                DrcViolation(
                    rule_kind="HoleSize",
                    rule_name=rule.name,
                    severity="error",
                    message=msg,
                    layer="Multi-Layer",
                    measured_nm=measured_nm,
                    required_nm=required_nm,
                    location_nm=(0.5 * (x0 + x1), 0.5 * (y0 + y1)),
                    primary=hole.to_object_ref("Multi-Layer"),
                )
            ):
                return


def _eval_hole_size_abs(
    rule: AltiumHoleSizeRule,
    hole_id: str,
    diam_nm: float,
    extra_len: float | None,
    is_slot: bool,
    is_square: bool,
    tol: float,
) -> tuple[float, float, str] | None:
    min_nm = _parse_length_nm(rule.minimum, 1.0)
    max_nm = _parse_length_nm(rule.maximum, 100.0)
    lbl = "Slot Hole Height" if is_slot else ("Square Hole Width" if is_square else "Hole Size")
    checks: list[tuple[float, str]] = [(diam_nm, lbl)]
    if extra_len is not None:
        checks.append((extra_len, "Slot Hole Width" if is_slot else "Rect Hole Length"))
    for val, name in checks:
        if min_nm > 0.0 and val + tol < min_nm:
            return val, min_nm, f"Hole Size constraint ({val / 1e6:.3f} mm < {min_nm / 1e6:.3f} mm) on {hole_id} ({name})"
        if max_nm > 0.0 and val - tol > max_nm:
            return val, max_nm, f"Hole Size constraint ({val / 1e6:.3f} mm > {max_nm / 1e6:.3f} mm) on {hole_id} ({name})"
    return None


def _eval_hole_size_pct(
    rule: AltiumHoleSizeRule,
    hole_id: str,
    diam_nm: float,
    min_land_nm: float,
) -> tuple[float, float, str] | None:
    if min_land_nm <= 0.0:
        return None
    pct = (diam_nm / min_land_nm) * 100.0
    min_p = _parse_float(rule.minimum_percent, 20.0)
    max_p = _parse_float(rule.maximum_percent, 80.0)
    if min_p > 0.0 and pct + _PERCENT_TOL < min_p:
        return diam_nm, min_land_nm * min_p / 100.0, f"Hole Size constraint ({pct:.1f}% < {min_p:.1f}%) on {hole_id}"
    if max_p > 0.0 and pct - _PERCENT_TOL > max_p:
        return diam_nm, min_land_nm * max_p / 100.0, f"Hole Size constraint ({pct:.1f}% > {max_p:.1f}%) on {hole_id}"
    return None


# ---------------------------------------------------------------------------
# 3. HoleToHoleClearanceEvaluator
# ---------------------------------------------------------------------------


def _disk_to_disk_distance(
    d1: DiskSpec, d2: DiskSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    dx, dy = d2.cx - d1.cx, d2.cy - d1.cy
    center_dist = math.hypot(dx, dy)
    gap = max(0.0, center_dist - d1.radius - d2.radius)
    if center_dist > 1e-9:
        ux, uy = dx / center_dist, dy / center_dist
        pa = (d1.cx + ux * d1.radius, d1.cy + uy * d1.radius)
        pb = (d2.cx - ux * d2.radius, d2.cy - uy * d2.radius)
    else:
        pa = (d1.cx, d1.cy)
        pb = (d2.cx, d2.cy)
    return gap, pa, pb


def _disk_to_capsule_distance(
    d: DiskSpec, s: SegSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    center_dist, q = _point_to_segment(d.cx, d.cy, s.x0, s.y0, s.x1, s.y1)
    gap = max(0.0, center_dist - d.radius - s.half_width)
    if center_dist > 1e-9:
        ux, uy = (q[0] - d.cx) / center_dist, (q[1] - d.cy) / center_dist
        pa = (d.cx + ux * d.radius, d.cy + uy * d.radius)
        pb = (q[0] - ux * s.half_width, q[1] - uy * s.half_width)
    else:
        pa = (d.cx, d.cy)
        pb = q
    return gap, pa, pb


def _segment_to_segment_closest(
    a: SegSpec, b: SegSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    # Check exact segment-segment intersection first.
    ax, ay = a.x1 - a.x0, a.y1 - a.y0
    bx, by = b.x1 - b.x0, b.y1 - b.y0
    denom = ax * by - ay * bx
    if abs(denom) > 1e-12:
        dx, dy = b.x0 - a.x0, b.y0 - a.y0
        t = (dx * by - dy * bx) / denom
        u = (dx * ay - dy * ax) / denom
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            pt = (a.x0 + t * ax, a.y0 + t * ay)
            return 0.0, pt, pt
    best_d = math.inf
    best_pa = (a.x0, a.y0)
    best_pb = (b.x0, b.y0)
    for px, py in ((a.x0, a.y0), (a.x1, a.y1)):
        d, qb = _point_to_segment(px, py, b.x0, b.y0, b.x1, b.y1)
        if d < best_d:
            best_d, best_pa, best_pb = d, (px, py), qb
    for px, py in ((b.x0, b.y0), (b.x1, b.y1)):
        d, qa = _point_to_segment(px, py, a.x0, a.y0, a.x1, a.y1)
        if d < best_d:
            best_d, best_pa, best_pb = d, qa, (px, py)
    return best_d, best_pa, best_pb


def _capsule_to_capsule_distance(
    a: SegSpec, b: SegSpec
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    center_dist, qa, qb = _segment_to_segment_closest(a, b)
    gap = max(0.0, center_dist - a.half_width - b.half_width)
    if center_dist > 1e-9:
        ux, uy = (qb[0] - qa[0]) / center_dist, (qb[1] - qa[1]) / center_dist
        pa = (qa[0] + ux * a.half_width, qa[1] + uy * a.half_width)
        pb = (qb[0] - ux * b.half_width, qb[1] - uy * b.half_width)
    else:
        pa, pb = qa, qb
    return gap, pa, pb


def _hole_pair_distance(
    h1: DrcHoleItem, h2: DrcHoleItem
) -> tuple[float, tuple[float, float], tuple[float, float]]:
    if h1.disk_spec is not None and h2.disk_spec is not None:
        return _disk_to_disk_distance(h1.disk_spec, h2.disk_spec)
    if h1.disk_spec is not None and h2.seg_spec is not None:
        return _disk_to_capsule_distance(h1.disk_spec, h2.seg_spec)
    if h1.seg_spec is not None and h2.disk_spec is not None:
        gap, pb, pa = _disk_to_capsule_distance(h2.disk_spec, h1.seg_spec)
        return gap, pa, pb
    if h1.seg_spec is not None and h2.seg_spec is not None:
        return _capsule_to_capsule_distance(h1.seg_spec, h2.seg_spec)
    dist = float(h1.geometry.distance(h2.geometry))
    pa, pb = nearest_points(h1.geometry, h2.geometry)
    return dist, (float(pa.x), float(pa.y)), (float(pb.x), float(pb.y))


def _hole_z_spans(scene: DrcScene) -> list[tuple[int, int]]:
    order = {layer.key.upper(): idx for idx, layer in enumerate(scene.layers)}
    max_idx = max(0, len(scene.layers) - 1)
    spans: list[tuple[int, int]] = []
    for h in scene.holes:
        idxs = [order[k.upper()] for k in h.span_layer_keys if k.upper() in order]
        spans.append((min(idxs), max(idxs)) if idxs else (0, max_idx))
    return spans


def _check_hole_pair(
    h1: DrcHoleItem,
    h2: DrcHoleItem,
    s1: tuple[int, int],
    s2: tuple[int, int],
    rules: object,
    margin: float,
    tol: float,
    ctx: DrcEvalContext,
) -> bool:
    from altium_monkey.fab.view.rule_resolution import PreparedBinaryRuleSet

    assert isinstance(rules, PreparedBinaryRuleSet)
    if h1.source is not None and h1.source == h2.source:
        return True
    if s1[1] < s2[0] or s2[1] < s1[0]:
        return True
    touching_only = (
        s1[0] < s1[1]
        and s2[0] < s2[1]
        and (s1[1] == s2[0] or s2[1] == s1[0])
    )
    dist, pa, pb = _hole_pair_distance(h1, h2)
    if dist > margin:
        return True
    skipped: list[PcbRuleResolutionError] = []
    rule = rules.select(h1.rule_query, h2.rule_query, "different_nets", "same_layer", skipped)
    if skipped:
        ctx.record_passed_over([e.detail for e in skipped])
    if not isinstance(rule, AltiumHoleToHoleClearanceRule):
        return True
    if touching_only and dist <= tol and rule.allow_stacked_microvias is True:
        return True
    req_nm = _parse_length_nm(rule.gap, 10.0)
    is_analytic = (
        (h1.disk_spec is not None or h1.seg_spec is not None)
        and (h2.disk_spec is not None or h2.seg_spec is not None)
    )
    cmp_tol = _ANALYTIC_H2H_EPS_NM if is_analytic else tol
    if req_nm <= 0.0 or dist + cmp_tol >= req_nm:
        return True
    mid = (0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1]))
    msg = (
        f"Hole To Hole Clearance constraint ({dist / 1e6:.3f} mm < "
        f"{req_nm / 1e6:.3f} mm) between {h1.id} and {h2.id}"
    )
    return ctx.push_violation(
        DrcViolation(
            rule_kind="HoleToHoleClearance",
            rule_name=rule.name,
            severity="error",
            message=msg,
            layer="Multi-Layer",
            measured_nm=dist,
            required_nm=req_nm,
            location_nm=mid,
            witness_a_nm=pa,
            witness_b_nm=pb,
            primary=h1.to_object_ref("Multi-Layer"),
            secondary=h2.to_object_ref("Multi-Layer"),
        )
    )


class HoleToHoleClearanceEvaluator:
    """Built-in evaluator for Altium ``HoleToHoleClearance`` rules (3D Z-span aware)."""

    kind: str = "HoleToHoleClearance"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        holes = scene.holes
        if len(holes) < 2:
            return
        rules = scene.prepared_binary_rules("HoleToHoleClearance")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        max_gap_nm = max(
            (_parse_length_nm(r.gap, 10.0) for r in rules.rules if isinstance(r, AltiumHoleToHoleClearanceRule)),
            default=0.0,
        )
        if max_gap_nm <= 0.0:
            return
        tol = ctx.options.tolerance_nm
        margin = max_gap_nm + tol
        query_pad = margin + _CHORD_QUERY_PAD_NM
        spans = _hole_z_spans(scene)
        tree = STRtree([shapely.box(*h.bounds) for h in holes])
        for i, h1 in enumerate(holes):
            if ctx.truncated:
                return
            x0, y0, x1, y1 = h1.bounds
            query_box = shapely.box(
                x0 - query_pad, y0 - query_pad, x1 + query_pad, y1 + query_pad
            )
            for j_raw in tree.query(query_box):
                j = int(j_raw)
                if j <= i:
                    continue
                if not _check_hole_pair(
                    h1, holes[j], spans[i], spans[j], rules, margin, tol, ctx
                ):
                    return


# ---------------------------------------------------------------------------
# 4. MinimumAnnularRingEvaluator
# ---------------------------------------------------------------------------


def _pad_local_offset_iu(pad: Any, layer_enum: PcbLayer) -> tuple[float, float]:
    """Return unrotated pad-local ``(ox_iu, oy_iu)`` matching Rust ``land.offset``."""
    offsets_x = getattr(pad, "hole_offset_x", None) or []
    offsets_y = getattr(pad, "hole_offset_y", None) or []
    count = min(len(offsets_x), len(offsets_y))
    if count <= 0:
        return 0.0, 0.0
    pad_mode = int(getattr(pad, "pad_mode", 0) or 0)
    if pad_mode == 0:
        idx = 0
    elif pad_mode == 1:
        if layer_enum == PcbLayer.TOP:
            idx = 0
        elif layer_enum == PcbLayer.BOTTOM:
            idx = min(31, count - 1)
        else:
            idx = min(1, count - 1)
    else:
        idx = int(layer_enum.value) - 1
    if not (0 <= idx < count):
        return 0.0, 0.0
    return float(offsets_x[idx]), float(offsets_y[idx])


def _rotated_hole_ring_nm(
    shape_code: int,
    hx: float,
    hy: float,
    ox: float,
    oy: float,
    hr: float,
    raw_hshape: int,
    slot_nm: float,
    slot_rot_deg: float,
) -> float:
    is_circle = shape_code == int(PadShape.CIRCLE) and abs(hx - hy) <= 1.0
    if raw_hshape == int(PadHoleShape.SLOT):
        raw_slot_half = 0.5 * slot_nm
        if 0.0 < raw_slot_half < hr:
            minor_r, major_half, extra_deg = raw_slot_half, hr, 90.0
        else:
            minor_r, major_half, extra_deg = hr, max(raw_slot_half, hr), 0.0
        s = max(0.0, major_half - minor_r)
        rad = math.radians(slot_rot_deg + extra_deg)
        sin_a, cos_a = math.sin(rad), math.cos(rad)
        if is_circle:
            d1 = math.hypot(ox - s * cos_a, oy - s * sin_a)
            d2 = math.hypot(ox + s * cos_a, oy + s * sin_a)
            return hx - (max(d1, d2) + minor_r)
        rx = s * abs(cos_a) + minor_r
        ry = s * abs(sin_a) + minor_r
        return min(hx - abs(ox) - rx, hy - abs(oy) - ry)
    if raw_hshape == int(PadHoleShape.SQUARE):
        half_x = 0.5 * slot_nm if slot_nm > 0.0 else hr
        rad = math.radians(slot_rot_deg)
        sin_a, cos_a = math.sin(rad), math.cos(rad)
        if is_circle:
            max_d = 0.0
            for sx in (-1.0, 1.0):
                for sy in (-1.0, 1.0):
                    cx = sx * half_x * cos_a - sy * hr * sin_a
                    cy = sx * half_x * sin_a + sy * hr * cos_a
                    max_d = max(max_d, math.hypot(ox - cx, oy - cy))
            return hx - max_d
        rx = half_x * abs(cos_a) + hr * abs(sin_a)
        ry = half_x * abs(sin_a) + hr * abs(cos_a)
        return min(hx - abs(ox) - rx, hy - abs(oy) - ry)
    if is_circle:
        return hx - math.hypot(ox, oy) - hr
    return min(hx - abs(ox) - hr, hy - abs(oy) - hr)


def _pad_ring_on_layer_nm(pad: Any, layer_enum: PcbLayer) -> float:
    w_iu, h_iu, shape_code, has_copper = _pad_land_metrics_iu(pad, layer_enum)
    if not has_copper:
        return 0.0
    hx = 0.5 * abs(float(w_iu)) * _INTERNAL_UNIT_NM
    hy = 0.5 * abs(float(h_iu)) * _INTERNAL_UNIT_NM
    ox_iu, oy_iu = _pad_local_offset_iu(pad, layer_enum)
    ox = ox_iu * _INTERNAL_UNIT_NM
    oy = oy_iu * _INTERNAL_UNIT_NM
    hr = 0.5 * abs(float(pad.hole_size)) * _INTERNAL_UNIT_NM
    raw_hshape = int(getattr(pad, "hole_shape", 0) or 0)
    slot_nm = abs(float(getattr(pad, "slot_size", 0) or 0)) * _INTERNAL_UNIT_NM
    slot_rot = float(getattr(pad, "slot_rotation", 0.0) or 0.0)
    return max(
        0.0,
        _rotated_hole_ring_nm(shape_code, hx, hy, ox, oy, hr, raw_hshape, slot_nm, slot_rot),
    )


def _hole_connected_on_layer(
    hole: DrcHoleItem, layer: DrcLayerScene, tol: float
) -> bool:
    if hole.net is None or not hole.net.strip() or layer.copper_tree is None:
        return False
    net_fold = hole.net.strip().casefold()
    x0, y0, x1, y1 = hole.bounds
    pad_q = tol + _CHORD_QUERY_PAD_NM
    qbox = shapely.box(x0 - pad_q, y0 - pad_q, x1 + pad_q, y1 + pad_q)
    for ci_raw in layer.copper_tree.query(qbox):
        other = layer.copper[int(ci_raw)]
        if other.is_keepout or other.source == hole.source or other.net is None:
            continue
        if other.net.strip().casefold() != net_fold:
            continue
        if shapely.dwithin(hole.geometry, other.geometry, tol):
            return True
    return False


def _worst_pad_ring(
    pad: Any,
    hole: DrcHoleItem,
    span_layers: list[tuple[DrcLayerScene, PcbLayer]],
    tol: float,
) -> tuple[float, str] | None:
    if pad.hole_size <= 0 or getattr(pad, "is_plated", True) is False:
        return None
    span_keys = {k.upper() for k in hole.span_layer_keys}
    best: tuple[float, str] | None = None
    for layer, l_enum in span_layers:
        if layer.key.upper() not in span_keys:
            continue
        is_outer = l_enum in {PcbLayer.TOP, PcbLayer.BOTTOM}
        if not is_outer and pad.is_copper_land_removed(l_enum):
            continue
        _, _, _, has_copper = _pad_land_metrics_iu(pad, l_enum)
        if not has_copper and not _hole_connected_on_layer(hole, layer, tol):
            continue
        ring = _pad_ring_on_layer_nm(pad, l_enum)
        if best is None or ring < best[0]:
            best = (ring, layer.name)
    return best


def _via_diameter_on_layer_iu(via: Any, l_enum: PcbLayer) -> float:
    """Return via diameter in internal units respecting SIMPLE / LOCAL_STACK / EXTERNAL_STACK."""
    slot = int(l_enum.value) - 1
    diam_by_layer = getattr(via, "diameter_by_layer", ()) or ()
    core = float(via.diameter)

    def _slot_val(idx: int) -> float:
        return float(diam_by_layer[idx]) if 0 <= idx < len(diam_by_layer) else core

    mode = getattr(via, "via_mode", PcbViaMode.SIMPLE)
    if mode == PcbViaMode.SIMPLE:
        top = _slot_val(0)
        return top if top > 0.0 and top >= float(via.hole_size) else core
    if mode == PcbViaMode.LOCAL_STACK:
        return _slot_val(slot if slot in (0, 31) else 1)
    # EXTERNAL_STACK: check v7-id rows if present, else per-layer slot.
    ext_entries = getattr(via, "external_stack_entries", ()) or ()
    if ext_entries:
        v7_id = 0x0100_0000 | int(l_enum.value)
        for row_layer_id, row_size, _ in reversed(ext_entries):
            if row_layer_id == v7_id or row_layer_id == int(l_enum.value):
                return float(row_size)
    return _slot_val(slot)


def _worst_via_ring(
    via: Any,
    hole: DrcHoleItem,
    span_layers: list[tuple[DrcLayerScene, PcbLayer]],
    tol: float,
) -> tuple[float, str] | None:
    hole_nm = abs(float(via.hole_size)) * _INTERNAL_UNIT_NM
    if hole_nm <= 0.0:
        return None
    span_keys = {k.upper() for k in hole.span_layer_keys}
    removed_flags = getattr(via, "is_pad_removed", ())
    best: tuple[float, str] | None = None
    for layer, l_enum in span_layers:
        if layer.key.upper() not in span_keys:
            continue
        is_outer = l_enum in {PcbLayer.TOP, PcbLayer.BOTTOM}
        slot = int(l_enum.value) - 1
        if not is_outer and 0 <= slot < len(removed_flags) and removed_flags[slot]:
            continue
        diam_iu = abs(_via_diameter_on_layer_iu(via, l_enum))
        if diam_iu <= 0.0 and not _hole_connected_on_layer(hole, layer, tol):
            continue
        ring = max(0.0, 0.5 * (diam_iu * _INTERNAL_UNIT_NM - hole_nm))
        if best is None or ring < best[0]:
            best = (ring, layer.name)
    return best


class MinimumAnnularRingEvaluator:
    """Built-in evaluator for Altium ``MinimumAnnularRing`` rules across drill spans."""

    kind: str = "MinimumAnnularRing"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        assert isinstance(scene, DrcScene)
        rules = scene.prepared_unary_rules("MinimumAnnularRing")
        _flush_initial_skipped(rules.initial_skipped, ctx)
        if not rules.rules:
            return
        span_layers: list[tuple[DrcLayerScene, PcbLayer]] = []
        for layer in scene.layers:
            if layer.is_plane:
                continue
            l_enum = _layer_enum_for_scene(layer)
            if l_enum is not None:
                span_layers.append((layer, l_enum))
        tol = ctx.options.tolerance_nm
        for hole in scene.holes:
            if not hole.plated or hole.source is None:
                continue
            skipped: list[PcbRuleResolutionError] = []
            rule = rules.select(hole.rule_query, skipped)
            if skipped:
                ctx.record_passed_over([e.detail for e in skipped])
            if not isinstance(rule, AltiumMinimumAnnularRingRule):
                continue
            req_nm = _parse_length_nm(rule.minimum_ring, 3.0)
            if req_nm <= 0.0:
                continue
            kind, idx = hole.source
            if kind == "pad" and 0 <= idx < len(scene.pcbdoc.pads):
                worst = _worst_pad_ring(scene.pcbdoc.pads[idx], hole, span_layers, tol)
            elif kind == "via" and 0 <= idx < len(scene.pcbdoc.vias):
                worst = _worst_via_ring(scene.pcbdoc.vias[idx], hole, span_layers, tol)
            else:
                worst = None
            if worst is None:
                continue
            ring_nm, layer_name = worst
            if ring_nm + tol >= req_nm:
                continue
            x0, y0, x1, y1 = hole.bounds
            if ring_nm <= 0.0:
                msg = (
                    f"Minimum Annular Ring constraint (No Ring < {req_nm / 1e6:.3f} mm) "
                    f"on {hole.id} ({layer_name})"
                )
            else:
                msg = (
                    f"Minimum Annular Ring constraint ({ring_nm / 1e6:.3f} mm < "
                    f"{req_nm / 1e6:.3f} mm) on {hole.id} ({layer_name})"
                )
            if not ctx.push_violation(
                DrcViolation(
                    rule_kind="MinimumAnnularRing",
                    rule_name=rule.name,
                    severity="error",
                    message=msg,
                    layer=layer_name,
                    measured_nm=ring_nm,
                    required_nm=req_nm,
                    location_nm=(0.5 * (x0 + x1), 0.5 * (y0 + y1)),
                    primary=hole.to_object_ref(layer_name),
                )
            ):
                return
