"""High-speed timing and backdrilling DRC evaluators (Length, MatchedLengths, BackDrilling)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from altium_monkey.altium_pcb_enums import PcbNetClassKind, ViaTimingMode
from altium_monkey.altium_pcb_layer_context import PcbDrillPairKind
from altium_monkey.altium_pcb_rule import (
    AltiumBackDrillingRule,
    AltiumLengthRule,
    AltiumMatchedLengthsRule,
    AltiumPcbRule,
)
from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold
from altium_monkey.altium_record_pcb__netclass import AltiumPcbNetClass
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingRuleBoardUnit,
    ManufacturingRuleObjectKind,
    ManufacturingRuleQuery,
    PcbRuleResolutionError,
    PreparedUnaryRuleSet,
)
from altium_monkey.timing._geom import PadNode, ViaNode
from altium_monkey.timing._graph import BoardCopperIndex, NetPrimitives, TimingMetrics
from altium_monkey.timing._zstack import BackdrillStubResult, evaluate_barrel_stubs

from ._models import DrcEvalContext, DrcObjectRef, DrcViolation
from ._scene import DrcScene
from ._timing_matched import (
    evaluate_matched_rule as _evaluate_matched_rule_impl,
    kind_label_for_entry as _kind_label_for_entry,
    signal_ref_for_entry as _signal_ref_for_entry,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

_MM_TO_NM = 1_000_000.0
_MIL_NM = 25_400.0
_PS_EPS = 1e-6

_DELAY_SCALES: tuple[tuple[str, float], ...] = (
    ("fs", 1e-3),
    ("ps", 1.0),
    ("ns", 1e3),
    ("us", 1e6),
    ("ms", 1e9),
    ("s", 1e12),
)
_LENGTH_SCALES: tuple[tuple[str, float], ...] = (
    ("mil", _MIL_NM),
    ("mm", 1_000_000.0),
    ("um", 1_000.0),
    ("in", 25_400_000.0),
)


def _parse_scaled_finite(
    raw: str, scales: tuple[tuple[str, float], ...], bare_scale: float, default: float
) -> float:
    text = raw.strip(" \t\r\n\0").lower()
    if not text:
        return default
    num_text, scale = text, bare_scale
    for suffix, factor in scales:
        if text.endswith(suffix):
            num_text = text[: -len(suffix)].strip()
            scale = factor
            break
    try:
        val = float(num_text) * scale
    except ValueError:
        return default
    return val if math.isfinite(val) else default


def _parse_delay_ps(raw: str, default: float) -> float:
    return _parse_scaled_finite(raw, _DELAY_SCALES, 1.0, default)


def _parse_length_nm(raw: str, default_mils: float) -> float:
    return _parse_scaled_finite(raw, _LENGTH_SCALES, _MIL_NM, default_mils * _MIL_NM)


def _enabled_rules(pcbdoc: AltiumPcbDoc, kind: str) -> list[AltiumPcbRule]:
    kf = kind.casefold()
    rules = [
        r
        for r in pcbdoc.rules
        if r.enabled is True
        and (
            r.RULE_KIND_NAME.casefold() == kf
            or r.rule_kind.strip().casefold() == kf
        )
    ]
    rules.sort(
        key=lambda r: (r.priority if r.priority is not None else 1_000_000_000, r.index)
    )
    return rules


def _net_has_routing(index: BoardCopperIndex, nid: int) -> bool:
    prims = index.by_net.get(nid)
    return prims is not None and (bool(prims.tracks) or bool(prims.arcs))


def _pick_metric(entry: TimingMetrics, mode: ViaTimingMode, use_delay: bool) -> float:
    if mode is ViaTimingMode.TRUE_Z:
        return (
            entry.total_delay_true_z_ps
            if use_delay
            else entry.total_length_true_z_mm * _MM_TO_NM
        )
    return (
        entry.total_delay_altium_ps
        if use_delay
        else entry.total_length_altium_mm * _MM_TO_NM
    )


def _signal_ref(entry: TimingMetrics) -> DrcObjectRef:
    return _signal_ref_for_entry(entry)


def _select_winner(
    prepared: PreparedUnaryRuleSet,
    query: ManufacturingRuleQuery,
    ctx: DrcEvalContext,
) -> AltiumPcbRule | None:
    skipped: list[PcbRuleResolutionError] = []
    winner = prepared.select(query, skipped=skipped)
    if skipped:
        ctx.record_passed_over([e.detail for e in skipped])
    return winner


def _rule_matches_prepared(
    prepared: PreparedUnaryRuleSet,
    query: ManufacturingRuleQuery,
    ctx: DrcEvalContext,
) -> bool:
    return _select_winner(prepared, query, ctx) is not None


class _TimingQueryBuilder:
    """Assembles ManufacturingRuleQuery objects for nets, diff pairs, and xSignals."""

    def __init__(self, pcbdoc: AltiumPcbDoc, index: BoardCopperIndex) -> None:
        self.pcbdoc = pcbdoc
        self.index = index
        self.board_unit: ManufacturingRuleBoardUnit = (
            "imperial"
            if getattr(getattr(pcbdoc, "board", None), "display_unit", 1) == 1
            else "metric"
        )
        self.net_classes_by_net, raw_net_auth = self._index_classes(
            pcbdoc.net_classes, PcbNetClassKind.NET
        )
        self.net_class_auth: tuple[str, ...] = (
            raw_net_auth
            if any(_ascii_fold(c) == "all nets" for c in raw_net_auth)
            else (*raw_net_auth, "All Nets")
        )
        self.dp_classes_by_name, _ = self._index_classes(
            pcbdoc.net_classes, PcbNetClassKind.DIFF_PAIR
        )
        self.xs_classes_by_name, _ = self._index_classes(
            (*pcbdoc.net_classes, *pcbdoc.xsignal_classes), PcbNetClassKind.SIGNAL
        )
        self.xnet_classes_by_name, _ = self._index_classes(
            (*pcbdoc.net_classes, *pcbdoc.xnet_classes), PcbNetClassKind.XNET
        )
        self.dp_by_net = self._index_diff_pairs()
        self.net_name_to_idx: dict[str, int] = {
            _ascii_fold(n.name): i for i, n in enumerate(pcbdoc.nets)
        }
        self._xs_by_net: dict[str, tuple[str, ...]] | None = None
        self._xs_classes_by_net: dict[str, tuple[str, ...]] | None = None
        self._net_query_cache: dict[
            tuple[int, ManufacturingRuleObjectKind, bool], ManufacturingRuleQuery | None
        ] = {}
        self._dp_query_cache: dict[int, ManufacturingRuleQuery | None] = {}
        self._xs_query_cache: dict[int, ManufacturingRuleQuery | None] = {}

    def _index_diff_pairs(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for dp in self.pcbdoc.differential_pairs:
            dp_name = (dp.name or "").strip()
            if not dp_name:
                continue
            for nm in (dp.positive_net_name, dp.negative_net_name):
                if nm and nm.strip():
                    out[_ascii_fold(nm)] = dp_name
        return out

    def _index_classes(
        self, classes: Sequence[AltiumPcbNetClass], kind: PcbNetClassKind
    ) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
        by_member: dict[str, list[str]] = {}
        auth: list[str] = []
        seen_auth: set[str] = set()
        for nc in classes:
            if nc.kind != kind:
                continue
            cname = (nc.name or "").strip()
            if not cname:
                continue
            cf = _ascii_fold(cname)
            if cf not in seen_auth:
                seen_auth.add(cf)
                auth.append(cname)
            for member in nc.members:
                mf = _ascii_fold(member)
                if mf:
                    by_member.setdefault(mf, []).append(cname)
        return ({k: tuple(dict.fromkeys(v)) for k, v in by_member.items()}, tuple(auth))

    def _index_xsignals_by_net(
        self,
    ) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
        names_by_net: dict[str, list[str]] = {}
        classes_by_net: dict[str, list[str]] = {}
        for xs in self.pcbdoc.xsignals:
            xs_classes = list(self.xs_classes_by_name.get(_ascii_fold(xs.name), ()))
            if not any(_ascii_fold(c) == "all xsignals" for c in xs_classes):
                xs_classes.append("All xSignals")
            for net_name in self.index.xsignal_net_names(xs):
                nf = _ascii_fold(net_name)
                names_by_net.setdefault(nf, []).append(xs.name)
                classes_by_net.setdefault(nf, []).extend(xs_classes)
        return (
            {k: tuple(dict.fromkeys(v)) for k, v in names_by_net.items()},
            {k: tuple(dict.fromkeys(v)) for k, v in classes_by_net.items()},
        )

    def _ensure_xsignal_net_maps(
        self,
    ) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
        if self._xs_by_net is None or self._xs_classes_by_net is None:
            self._xs_by_net, self._xs_classes_by_net = self._index_xsignals_by_net()
        return self._xs_by_net, self._xs_classes_by_net

    def _dp_class_names(self, dp_name: str | None) -> tuple[str, ...]:
        if dp_name is None:
            return ()
        cls = list(self.dp_classes_by_name.get(_ascii_fold(dp_name), ()))
        if not any(_ascii_fold(c) == "all differential pairs" for c in cls):
            cls.append("All Differential Pairs")
        return tuple(cls)

    def net_query(
        self,
        nid: int,
        *,
        object_kind: ManufacturingRuleObjectKind = "net",
        include_xsignals: bool = True,
    ) -> ManufacturingRuleQuery | None:
        key = (nid, object_kind, include_xsignals)
        if key in self._net_query_cache:
            return self._net_query_cache[key]
        if not (0 <= nid < len(self.pcbdoc.nets)):
            self._net_query_cache[key] = None
            return None
        net_name = self.pcbdoc.nets[nid].name.strip()
        nf = _ascii_fold(net_name)
        nclasses = list(self.net_classes_by_net.get(nf, ()))
        if not any(_ascii_fold(c) == "all nets" for c in nclasses):
            nclasses.append("All Nets")
        dp_name = self.dp_by_net.get(nf)
        if include_xsignals:
            xs_by_net, xs_classes_by_net = self._ensure_xsignal_net_maps()
            xs_names = xs_by_net.get(nf, ())
            xs_classes = xs_classes_by_net.get(nf, ())
        else:
            xs_names = ()
            xs_classes = ()
        xnet_classes = self.xnet_classes_by_name.get(nf, ())
        q = ManufacturingRuleQuery(
            object_kind=object_kind,
            net_name=net_name,
            in_any_net=bool(net_name),
            net_class_names=tuple(nclasses),
            net_class_authority_names=self.net_class_auth,
            differential_pair_known=True,
            differential_pair_name=dp_name,
            differential_pair_class_names=self._dp_class_names(dp_name),
            board_unit=self.board_unit,
            xsignal_known=True,
            xsignal_names=xs_names,
            xsignal_class_names=xs_classes,
            xnet_names=(net_name,) if xnet_classes else (),
            xnet_class_names=xnet_classes,
        )
        self._net_query_cache[key] = q
        return q

    def diff_pair_query(self, dp_idx: int) -> ManufacturingRuleQuery | None:
        if dp_idx in self._dp_query_cache:
            return self._dp_query_cache[dp_idx]
        if not (0 <= dp_idx < len(self.pcbdoc.differential_pairs)):
            self._dp_query_cache[dp_idx] = None
            return None
        dp = self.pcbdoc.differential_pairs[dp_idx]
        dp_name = (dp.name or "").strip()
        if not dp_name:
            self._dp_query_cache[dp_idx] = None
            return None
        q = ManufacturingRuleQuery(
            object_kind="differential_pair",
            net_name=None,
            in_any_net=False,
            net_class_names=(),
            net_class_authority_names=self.net_class_auth,
            differential_pair_known=True,
            differential_pair_name=dp_name,
            differential_pair_class_names=self._dp_class_names(dp_name),
            board_unit=self.board_unit,
            xsignal_known=True,
        )
        self._dp_query_cache[dp_idx] = q
        return q

    def xsignal_query(self, xs_idx: int) -> ManufacturingRuleQuery | None:
        if xs_idx in self._xs_query_cache:
            return self._xs_query_cache[xs_idx]
        if not (0 <= xs_idx < len(self.pcbdoc.xsignals)):
            self._xs_query_cache[xs_idx] = None
            return None
        xs = self.pcbdoc.xsignals[xs_idx]
        xs_classes = list(self.xs_classes_by_name.get(_ascii_fold(xs.name), ()))
        if not any(_ascii_fold(c) == "all xsignals" for c in xs_classes):
            xs_classes.append("All xSignals")
        q = ManufacturingRuleQuery(
            object_kind="xsignal",
            net_name=None,
            in_any_net=False,
            net_class_names=(),
            net_class_authority_names=self.net_class_auth,
            board_unit=self.board_unit,
            differential_pair_known=True,
            xsignal_known=True,
            xsignal_names=(xs.name,),
            xsignal_class_names=tuple(xs_classes),
        )
        self._xs_query_cache[xs_idx] = q
        return q


class _TimingMemo:
    def __init__(
        self,
        index: BoardCopperIndex,
        qb: _TimingQueryBuilder,
        mode: ViaTimingMode,
    ) -> None:
        self.index = index
        self.mode = mode
        self.nets: dict[int, TimingMetrics] = {}
        self.xsignals: dict[int, TimingMetrics] = {}
        self.routed_net_ids: tuple[int, ...] = tuple(
            nid for nid in sorted(index.by_net) if _net_has_routing(index, nid)
        )
        pos_to_dp: dict[int, int] = {}
        neg_to_dp: dict[int, int] = {}
        for di, dp in enumerate(qb.pcbdoc.differential_pairs):
            pid = qb.net_name_to_idx.get(_ascii_fold(dp.positive_net_name or ""))
            nid = qb.net_name_to_idx.get(_ascii_fold(dp.negative_net_name or ""))
            if pid is not None:
                pos_to_dp[pid] = di
            if nid is not None:
                neg_to_dp[nid] = di
        self.pos_net_to_dp = pos_to_dp
        self.neg_net_to_dp = neg_to_dp

    def net(self, nid: int) -> TimingMetrics:
        entry = self.nets.get(nid)
        if entry is None:
            entry = self.index.analyze_net_metrics(nid, self.mode)
            self.nets[nid] = entry
        return entry

    def xsignal(self, idx: int) -> TimingMetrics:
        entry = self.xsignals.get(idx)
        if entry is None:
            entry = self.index.analyze_xsignal_metrics(self.index.doc.xsignals[idx], self.mode)
            self.xsignals[idx] = entry
        return entry


@dataclass(frozen=True, slots=True)
class _ParsedLengthLimits:
    use_delay: bool
    min_val: float
    max_val: float


def _parsed_length_limits(
    rule: AltiumLengthRule, cache: dict[int, _ParsedLengthLimits]
) -> _ParsedLengthLimits:
    key = id(rule)
    cached = cache.get(key)
    if cached is not None:
        return cached
    if rule.use_delay_units is True:
        parsed = _ParsedLengthLimits(
            use_delay=True,
            min_val=_parse_delay_ps(rule.minimum_delay, 0.0),
            max_val=_parse_delay_ps(rule.maximum_delay, 1000.0),
        )
    else:
        parsed = _ParsedLengthLimits(
            use_delay=False,
            min_val=_parse_length_nm(rule.minimum_length, 0.0),
            max_val=_parse_length_nm(rule.maximum_length, 1000.0),
        )
    cache[key] = parsed
    return parsed


def _make_timing_violation(
    rule_kind: str,
    rule_name: str,
    message: str,
    nm_pair: tuple[float | None, float | None],
    ps_pair: tuple[float | None, float | None],
    primary: DrcObjectRef,
    secondary: DrcObjectRef | None,
) -> DrcViolation:
    return DrcViolation(
        rule_kind=rule_kind,
        rule_name=rule_name,
        severity="error",
        message=message,
        primary=primary,
        measured_nm=nm_pair[0],
        required_nm=nm_pair[1],
        measured_ps=ps_pair[0],
        required_ps=ps_pair[1],
        secondary=secondary,
    )


def _check_length_delay(
    rule: AltiumLengthRule,
    limits: _ParsedLengthLimits,
    entry: TimingMetrics,
    label: str,
    mode: ViaTimingMode,
    ctx: DrcEvalContext,
) -> None:
    measured = _pick_metric(entry, mode, True)
    min_ps, max_ps = limits.min_val, limits.max_val
    if measured + _PS_EPS < min_ps:
        msg = f"Length Constraint (Delay): {label} {entry.name} ({measured:.3f}ps < min {min_ps:.3f}ps)"
        ctx.push_violation(
            _make_timing_violation("Length", rule.name, msg, (None, None), (measured, min_ps), _signal_ref(entry), None)
        )
    elif measured > max_ps + _PS_EPS:
        msg = f"Length Constraint (Delay): {label} {entry.name} ({measured:.3f}ps > max {max_ps:.3f}ps)"
        ctx.push_violation(
            _make_timing_violation("Length", rule.name, msg, (None, None), (measured, max_ps), _signal_ref(entry), None)
        )


def _check_length_entry(
    rule: AltiumLengthRule,
    limits: _ParsedLengthLimits,
    entry: TimingMetrics,
    mode: ViaTimingMode,
    ctx: DrcEvalContext,
) -> None:
    label = "xSignal" if entry.kind == "xsignal" else "Net"
    if limits.use_delay:
        _check_length_delay(rule, limits, entry, label, mode, ctx)
        return
    measured_nm = _pick_metric(entry, mode, False)
    min_nm, max_nm = limits.min_val, limits.max_val
    tol = ctx.tolerance_nm
    if measured_nm + tol < min_nm:
        msg = (
            f"Length Constraint: {label} {entry.name} "
            f"({measured_nm / _MM_TO_NM:.3f} mm < min {min_nm / _MM_TO_NM:.3f} mm)"
        )
        ctx.push_violation(
            _make_timing_violation("Length", rule.name, msg, (measured_nm, min_nm), (None, None), _signal_ref(entry), None)
        )
    elif measured_nm > max_nm + tol:
        msg = (
            f"Length Constraint: {label} {entry.name} "
            f"({measured_nm / _MM_TO_NM:.3f} mm > max {max_nm / _MM_TO_NM:.3f} mm)"
        )
        ctx.push_violation(
            _make_timing_violation("Length", rule.name, msg, (measured_nm, max_nm), (None, None), _signal_ref(entry), None)
        )


def _shared_query_builder(
    scene: DrcScene, index: BoardCopperIndex, source: object
) -> _TimingQueryBuilder:
    key = ("qb", source)
    cached = scene._timing_extras.get(key)
    if isinstance(cached, _TimingQueryBuilder):
        return cached
    qb = _TimingQueryBuilder(scene.pcbdoc, index)
    scene._timing_extras[key] = qb
    return qb


def _shared_timing_memo(
    scene: DrcScene, index: BoardCopperIndex, qb: _TimingQueryBuilder, mode: ViaTimingMode, source: object
) -> _TimingMemo:
    key = ("memo", source, mode)
    cached = scene._timing_extras.get(key)
    if isinstance(cached, _TimingMemo):
        return cached
    memo = _TimingMemo(index, qb, mode)
    scene._timing_extras[key] = memo
    return memo


def _eval_length_xsignals(
    pcbdoc: AltiumPcbDoc,
    prepared: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    qb: _TimingQueryBuilder,
    limits_cache: dict[int, _ParsedLengthLimits],
    ctx: DrcEvalContext,
) -> None:
    mode = ctx.options.via_timing_mode
    for xi in range(len(pcbdoc.xsignals)):
        if ctx.truncated:
            break
        q = qb.xsignal_query(xi)
        if q is None:
            continue
        winner = _select_winner(prepared, q, ctx)
        if not isinstance(winner, AltiumLengthRule):
            continue
        entry = memo.xsignal(xi)
        if entry.planar_length_mm > 0.0 or entry.pad_package_length_mm != 0.0:
            _check_length_entry(winner, _parsed_length_limits(winner, limits_cache), entry, mode, ctx)


def _zero_net_metrics(pcbdoc: AltiumPcbDoc, nid: int) -> TimingMetrics:
    name = pcbdoc.nets[nid].name
    return TimingMetrics(
        kind="net",
        name=name,
        first_net=name,
        planar_length_mm=0.0,
        pad_package_length_mm=0.0,
        total_length_true_z_mm=0.0,
        total_delay_true_z_ps=0.0,
        total_length_altium_mm=0.0,
        total_delay_altium_ps=0.0,
    )


def _is_supply_net(supply_rules: PreparedUnaryRuleSet, q: ManufacturingRuleQuery) -> bool:
    if not supply_rules.rules:
        return False
    return supply_rules.select(q) is not None


def _eval_length_nets(
    prepared: PreparedUnaryRuleSet,
    supply_rules: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    qb: _TimingQueryBuilder,
    limits_cache: dict[int, _ParsedLengthLimits],
    ctx: DrcEvalContext,
) -> None:
    mode = ctx.options.via_timing_mode
    for nid in memo.routed_net_ids:
        if ctx.truncated:
            break
        q = qb.net_query(nid, include_xsignals=False)
        if q is None:
            continue
        winner = _select_winner(prepared, q, ctx)
        if isinstance(winner, AltiumLengthRule):
            limits = _parsed_length_limits(winner, limits_cache)
            entry = (
                _zero_net_metrics(qb.pcbdoc, nid)
                if _is_supply_net(supply_rules, q)
                else memo.net(nid)
            )
            _check_length_entry(winner, limits, entry, mode, ctx)


class LengthEvaluator:
    """Evaluates Length rules in length or delay units across xSignals and routed nets."""

    requires_geometric_scene: bool = False

    @property
    def kind(self) -> str:
        return "Length"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene = cast(DrcScene, scene)
        pcbdoc = drc_scene.pcbdoc
        prepared = PreparedUnaryRuleSet(pcbdoc.rules, "Length")
        if not prepared.rules:
            if prepared.initial_skipped:
                ctx.record_passed_over([e.detail for e in prepared.initial_skipped])
            return
        vel_src = ctx.options.velocity_source
        index = drc_scene.timing_index(vel_src)
        qb = _shared_query_builder(drc_scene, index, vel_src)
        memo = _shared_timing_memo(drc_scene, index, qb, ctx.options.via_timing_mode, vel_src)
        supply_rules = PreparedUnaryRuleSet(pcbdoc.rules, "SupplyNets")
        limits_cache: dict[int, _ParsedLengthLimits] = {}
        _eval_length_xsignals(pcbdoc, prepared, memo, qb, limits_cache, ctx)
        _eval_length_nets(prepared, supply_rules, memo, qb, limits_cache, ctx)


def _effective_matched_tolerance(
    rule: AltiumMatchedLengthsRule,
) -> tuple[bool, float]:
    if rule.use_delay_units is True:
        return (True, max(_parse_delay_ps(rule.delay_tolerance, 1000.0), 0.0))
    return (False, max(_parse_length_nm(rule.tolerance, 1000.0), 0.0))


def _emit_matched_violation(
    rule: AltiumMatchedLengthsRule,
    primary_entry: TimingMetrics,
    target_entry: TimingMetrics,
    delta: float,
    tol: float,
    use_delay: bool,
    ctx: DrcEvalContext,
) -> None:
    kind_lbl = _kind_label_for_entry(primary_entry)
    if use_delay:
        msg = (
            f"Matched Net Lengths: Between {kind_lbl} {primary_entry.name} "
            f"And {kind_lbl} {target_entry.name} Actual Difference against "
            f"{target_entry.name} is: {delta:.3f}ps, Delay Tolerance : {tol:.3f}ps"
        )
        nm_pair: tuple[float | None, float | None] = (None, None)
        ps_pair: tuple[float | None, float | None] = (delta, tol)
    else:
        msg = (
            f"Matched Net Lengths: Between {kind_lbl} {primary_entry.name} "
            f"And {kind_lbl} {target_entry.name} Actual Difference against "
            f"{target_entry.name} is: {delta / _MM_TO_NM:.3f} mm, "
            f"Tolerance : {tol / _MM_TO_NM:.3f} mm"
        )
        nm_pair = (delta, tol)
        ps_pair = (None, None)
    ctx.push_violation(
        _make_timing_violation(
            "MatchedLengths",
            rule.name,
            msg,
            nm_pair,
            ps_pair,
            _signal_ref(primary_entry),
            _signal_ref(target_entry),
        )
    )


def _diff_pair_matches_rule(
    qb: _TimingQueryBuilder,
    dp_idx: int,
    pos_id: int,
    neg_id: int,
    prepared: PreparedUnaryRuleSet,
    ctx: DrcEvalContext,
) -> bool:
    dq = qb.diff_pair_query(dp_idx)
    if dq is not None and _rule_matches_prepared(prepared, dq, ctx):
        return True
    pq = qb.net_query(pos_id, include_xsignals=False)
    if pq is not None and _rule_matches_prepared(prepared, pq, ctx):
        return True
    nq = qb.net_query(neg_id, include_xsignals=False)
    return nq is not None and _rule_matches_prepared(prepared, nq, ctx)


def _matching_xsignal_indices(
    qb: _TimingQueryBuilder,
    prepared: PreparedUnaryRuleSet,
    ctx: DrcEvalContext,
) -> list[int]:
    out: list[int] = []
    for xi in range(len(qb.pcbdoc.xsignals)):
        q = qb.xsignal_query(xi)
        if q is not None and _rule_matches_prepared(prepared, q, ctx):
            out.append(xi)
    return out


class MatchedLengthsEvaluator:
    """Evaluates MatchedLengths rules across differential pairs, xSignals, and net groups."""

    requires_geometric_scene: bool = False

    @property
    def kind(self) -> str:
        return "MatchedLengths"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene = cast(DrcScene, scene)
        pcbdoc = drc_scene.pcbdoc
        rules = [
            r
            for r in _enabled_rules(pcbdoc, "MatchedLengths")
            if isinstance(r, AltiumMatchedLengthsRule)
        ]
        if not rules:
            return
        vel_src = ctx.options.velocity_source
        index = drc_scene.timing_index(vel_src)
        qb = _shared_query_builder(drc_scene, index, vel_src)
        memo = _shared_timing_memo(drc_scene, index, qb, ctx.options.via_timing_mode, vel_src)
        all_ml_rules = PreparedUnaryRuleSet(pcbdoc.rules, "MatchedLengths")
        supply_rules = PreparedUnaryRuleSet(pcbdoc.rules, "SupplyNets")
        for rule in rules:
            if ctx.truncated:
                break
            _evaluate_matched_rule_impl(qb, rule, all_ml_rules, supply_rules, memo, ctx)


def _emit_backdrill_violation(
    rule: AltiumBackDrillingRule,
    stubs: BackdrillStubResult,
    max_stub_nm: float,
    stub_nm: float,
    primary: DrcObjectRef,
    loc_nm: tuple[float, float],
    ctx: DrcEvalContext,
) -> None:
    net_label = primary.net or "<no net>"
    fqtr = (
        f"{stubs.stub_quarter_wave_ghz:.1f} GHz"
        if stubs.stub_quarter_wave_ghz is not None
        else "-"
    )
    msg = (
        f"Backdrill stub length ({stub_nm / _MM_TO_NM:.3f} mm > "
        f"{max_stub_nm / _MM_TO_NM:.3f} mm) on {primary.id} "
        f"(net {net_label}, f_qtr={fqtr})"
    )
    ctx.push_violation(
        DrcViolation(
            rule_kind="BackDrilling",
            rule_name=rule.name,
            severity="error",
            message=msg,
            primary=primary,
            measured_nm=stub_nm,
            required_nm=max_stub_nm,
            location_nm=loc_nm,
        )
    )


def _select_backdrill_violation_stub_nm(
    winner: AltiumBackDrillingRule,
    stubs: BackdrillStubResult,
    max_stub_nm: float,
    tol_nm: float,
) -> float | None:
    has_top_bd = stubs.backdrilled_top and (stubs.top_stub_mm * _MM_TO_NM >= max_stub_nm)
    has_bot_bd = stubs.backdrilled_bottom and (stubs.bottom_stub_mm * _MM_TO_NM >= max_stub_nm)
    if not has_top_bd and not has_bot_bd:
        return None
    top_nm = stubs.residual_top_stub_mm * _MM_TO_NM
    if winner.use_top_backdrill is not False and top_nm > max_stub_nm + tol_nm:
        return top_nm
    bot_nm = stubs.residual_bottom_stub_mm * _MM_TO_NM
    if winner.use_bottom_backdrill is not False and bot_nm > max_stub_nm + tol_nm:
        return bot_nm
    return None


def _any_backdrill_uses_xsignals(pcbdoc: AltiumPcbDoc) -> bool:
    for r in _enabled_rules(pcbdoc, "BackDrilling"):
        scope = (r.scope1_expression or "").lower()
        if "xsignal" in scope or "xnet" in scope or "pinpair" in scope:
            return True
    return False


def _select_backdrill_rule(
    prepared: PreparedUnaryRuleSet,
    qb: _TimingQueryBuilder,
    nid: int,
    obj_kind: ManufacturingRuleObjectKind,
    include_xsignals: bool,
    ctx: DrcEvalContext,
) -> AltiumBackDrillingRule | None:
    q = qb.net_query(nid, object_kind=obj_kind, include_xsignals=include_xsignals)
    if q is None:
        return None
    winner = _select_winner(prepared, q, ctx)
    return winner if isinstance(winner, AltiumBackDrillingRule) else None


def _backdrill_max_stub_nm(
    rule: AltiumBackDrillingRule, cache: dict[int, float]
) -> float:
    key = id(rule)
    val = cache.get(key)
    if val is None:
        val = max(_parse_length_nm(rule.max_stub_length, 10.0), 0.0)
        cache[key] = val
    return val


def _check_backdrill_via(
    winner: AltiumBackDrillingRule,
    max_stub_nm: float,
    index: BoardCopperIndex,
    net_name: str,
    via: ViaNode,
    prims: NetPrimitives,
    ctx: DrcEvalContext,
) -> None:
    model = (
        index.zstack.models[via.substack_index]
        if 0 <= via.substack_index < len(index.zstack.models)
        else index.zstack.primary_model()
    )
    span = index.connected_layer_span_for_via(via, prims)
    if model is None or span is None:
        return
    tc, bc = model.copper(span[0]), model.copper(span[1])
    if tc is None or bc is None:
        return
    stubs = evaluate_barrel_stubs(
        index.ctx,
        model,
        via.span_top,
        via.span_bottom,
        max(float(tc.z_top_nm), float(bc.z_top_nm)),
        min(float(tc.z_bottom_nm), float(bc.z_bottom_nm)),
        allow_top_backdrill=winner.use_top_backdrill is not False,
        allow_bottom_backdrill=winner.use_bottom_backdrill is not False,
    )
    stub_nm = _select_backdrill_violation_stub_nm(winner, stubs, max_stub_nm, ctx.tolerance_nm)
    if stub_nm is None:
        return
    _emit_backdrill_violation(
        winner,
        stubs,
        max_stub_nm,
        stub_nm,
        DrcObjectRef(
            kind="Via",
            id=f"via.{via.record_index}",
            source=("via", via.record_index),
            net=net_name or None,
        ),
        (via.center[0] * _MM_TO_NM, via.center[1] * _MM_TO_NM),
        ctx,
    )


def _pad_component_pin(
    pcbdoc: AltiumPcbDoc, pad_rec_idx: int
) -> tuple[str | None, str | None]:
    pad_rec = pcbdoc.pads[pad_rec_idx]
    comp: str | None = None
    cidx = pad_rec.component_index
    if cidx is not None and 0 <= cidx < len(pcbdoc.components):
        comp = pcbdoc.components[cidx].designator or None
    return comp, pad_rec.designator or None


def _eval_pad_backdrill_stubs(
    winner: AltiumBackDrillingRule,
    index: BoardCopperIndex,
    pad: PadNode,
    prims: NetPrimitives,
) -> BackdrillStubResult | None:
    model = (
        index.zstack.models[pad.substack_index]
        if 0 <= pad.substack_index < len(index.zstack.models)
        else index.zstack.primary_model()
    )
    if model is None:
        return None
    top_cu, bot_cu = model.top_copper(), model.bottom_copper()
    span = index.connected_layer_span_for_pad(pad, model, prims)
    if top_cu is None or bot_cu is None or span is None:
        return None
    tc, bc = model.copper(span[0]), model.copper(span[1])
    if tc is None or bc is None:
        return None
    return evaluate_barrel_stubs(
        index.ctx,
        model,
        top_cu.layer_id,
        bot_cu.layer_id,
        max(float(tc.z_top_nm), float(bc.z_top_nm)),
        min(float(tc.z_bottom_nm), float(bc.z_bottom_nm)),
        allow_top_backdrill=winner.use_top_backdrill is not False,
        allow_bottom_backdrill=winner.use_bottom_backdrill is not False,
    )


def _check_backdrill_pad(
    winner: AltiumBackDrillingRule,
    max_stub_nm: float,
    pcbdoc: AltiumPcbDoc,
    index: BoardCopperIndex,
    net_name: str,
    pad: PadNode,
    prims: NetPrimitives,
    ctx: DrcEvalContext,
) -> None:
    stubs = _eval_pad_backdrill_stubs(winner, index, pad, prims)
    if stubs is None:
        return
    stub_nm = _select_backdrill_violation_stub_nm(winner, stubs, max_stub_nm, ctx.tolerance_nm)
    if stub_nm is None:
        return
    comp, pin = _pad_component_pin(pcbdoc, pad.record_index)
    _emit_backdrill_violation(
        winner,
        stubs,
        max_stub_nm,
        stub_nm,
        DrcObjectRef(
            kind="THPad",
            id=f"pad.{pad.record_index}",
            source=("pad", pad.record_index),
            net=net_name or None,
            component=comp,
            pin=pin,
        ),
        (pad.center[0] * _MM_TO_NM, pad.center[1] * _MM_TO_NM),
        ctx,
    )


def _eval_backdrill_net_vias(
    prepared: PreparedUnaryRuleSet,
    qb: _TimingQueryBuilder,
    index: BoardCopperIndex,
    nid: int,
    net_name: str,
    prims: NetPrimitives,
    include_xsignals: bool,
    max_stub_cache: dict[int, float],
    ctx: DrcEvalContext,
) -> None:
    if not prims.vias:
        return
    via_rule = _select_backdrill_rule(prepared, qb, nid, "via", include_xsignals, ctx)
    if via_rule is None:
        return
    max_stub_nm = _backdrill_max_stub_nm(via_rule, max_stub_cache)
    for via in prims.vias:
        if ctx.truncated:
            break
        _check_backdrill_via(via_rule, max_stub_nm, index, net_name, via, prims, ctx)


def _eval_backdrill_net_pads(
    prepared: PreparedUnaryRuleSet,
    qb: _TimingQueryBuilder,
    pcbdoc: AltiumPcbDoc,
    index: BoardCopperIndex,
    nid: int,
    net_name: str,
    prims: NetPrimitives,
    include_xsignals: bool,
    max_stub_cache: dict[int, float],
    ctx: DrcEvalContext,
) -> None:
    if ctx.truncated or not any(p.multi_layer and p.plated_hole for p in prims.pads):
        return
    pad_rule = _select_backdrill_rule(prepared, qb, nid, "pad", include_xsignals, ctx)
    if pad_rule is None:
        return
    max_stub_nm = _backdrill_max_stub_nm(pad_rule, max_stub_cache)
    for pad in prims.pads:
        if ctx.truncated:
            break
        if pad.multi_layer and pad.plated_hole:
            _check_backdrill_pad(
                pad_rule, max_stub_nm, pcbdoc, index, net_name, pad, prims, ctx
            )


class BackDrillingEvaluator:
    """Evaluates BackDrilling rules against via and plated through-hole pad stubs."""

    requires_geometric_scene: bool = False

    @property
    def kind(self) -> str:
        return "BackDrilling"

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        drc_scene = cast(DrcScene, scene)
        pcbdoc = drc_scene.pcbdoc
        prepared = PreparedUnaryRuleSet(pcbdoc.rules, "BackDrilling")
        if not prepared.rules:
            if prepared.initial_skipped:
                ctx.record_passed_over([e.detail for e in prepared.initial_skipped])
            return
        vel_src = ctx.options.velocity_source
        index = drc_scene.timing_index(vel_src)
        has_bd_pairs = any(
            dp.backdrill or dp.kind == PcbDrillPairKind.BACKDRILL
            for dp in index.ctx.drill_pairs
        )
        if not has_bd_pairs:
            return
        qb = _shared_query_builder(drc_scene, index, vel_src)
        include_xsignals = _any_backdrill_uses_xsignals(pcbdoc)
        max_stub_cache: dict[int, float] = {}
        for nid in sorted(index.by_net):
            if ctx.truncated:
                break
            prims = index.by_net[nid]
            net_name = pcbdoc.nets[nid].name
            _eval_backdrill_net_vias(
                prepared, qb, index, nid, net_name, prims, include_xsignals, max_stub_cache, ctx
            )
            _eval_backdrill_net_pads(
                prepared, qb, pcbdoc, index, nid, net_name, prims, include_xsignals, max_stub_cache, ctx
            )
