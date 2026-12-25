"""MatchedLengths DRC evaluation helpers matching independent per-rule semantics."""

from __future__ import annotations

from typing import TYPE_CHECKING

from altium_monkey.altium_pcb_rule import AltiumMatchedLengthsRule
from altium_monkey.fab.view.rule_resolution import PreparedUnaryRuleSet
from altium_monkey.timing._graph import TimingMetrics
from ._models import DrcEvalContext, DrcObjectRef

if TYPE_CHECKING:
    from ._timing import _TimingMemo, _TimingQueryBuilder

_PS_EPS: float = 1e-6


def _ascii_fold(text: str) -> str:
    return text.strip().lower()


def is_within_diff_pair_mode(rule: AltiumMatchedLengthsRule) -> bool:
    """Resolve single MatchedLengths mode boolean with legacy fallback."""
    if rule.check_nets_in_diff_pair is not None:
        return bool(rule.check_nets_in_diff_pair)
    raw = rule.properties.get("WITHINDIFFPAIR", "")
    return str(raw).strip().lower() == "true"


def effective_target_source_name(raw: str) -> str:
    """Normalize TARGETSOURCENAME, treating 'Not Defined' as unset."""
    trimmed = raw.strip()
    if not trimmed or trimmed.lower() == "not defined":
        return ""
    return trimmed


def signal_ref_for_entry(entry: TimingMetrics) -> DrcObjectRef:
    """Build a DrcObjectRef for an xSignal, differential pair, or net entry."""
    if entry.kind == "xsignal":
        kind = "XSignal"
    elif entry.kind == "diff_pair":
        kind = "DifferentialPair"
    else:
        kind = "Net"
    return DrcObjectRef(kind=kind, id=entry.name, net=entry.first_net)


def kind_label_for_entry(entry: TimingMetrics) -> str:
    """Return the violation message object-kind label for a timing entry."""
    if entry.kind == "xsignal":
        return "xSignal"
    if entry.kind == "diff_pair":
        return "DifferentialPair"
    return "Net"


def _first_max_index(values: list[float]) -> int | None:
    best_idx: int | None = None
    best_val = 0.0
    for i, v in enumerate(values):
        if best_idx is None or v > best_val:
            best_idx = i
            best_val = v
    return best_idx


def _diff_pair_metric_entry(name: str, avg_val: float, use_delay: bool) -> TimingMetrics:
    len_mm = 0.0 if use_delay else (avg_val / 1_000_000.0)
    delay_ps = avg_val if use_delay else 0.0
    return TimingMetrics(
        kind="diff_pair",
        name=name,
        first_net=None,
        planar_length_mm=len_mm,
        pad_package_length_mm=0.0,
        total_length_true_z_mm=len_mm,
        total_delay_true_z_ps=delay_ps,
        total_length_altium_mm=len_mm,
        total_delay_altium_ps=delay_ps,
    )


def _eval_net_or_zero(
    qb: _TimingQueryBuilder,
    nid: int,
    supply_rules: PreparedUnaryRuleSet,
    memo: _TimingMemo,
) -> TimingMetrics:
    from ._timing import _is_supply_net, _net_has_routing, _zero_net_metrics

    q = qb.net_query(nid, include_xsignals=False)
    if (q is not None and _is_supply_net(supply_rules, q)) or not _net_has_routing(
        memo.index, nid
    ):
        return _zero_net_metrics(qb.pcbdoc, nid)
    return memo.net(nid)


def _first_dominant_xsignal_for_net(
    rule: AltiumMatchedLengthsRule,
    all_ml_rules: PreparedUnaryRuleSet,
    net_id: int,
    qb: _TimingQueryBuilder,
    memo: _TimingMemo,
    ctx: DrcEvalContext,
) -> int | None:
    from ._timing import _select_winner

    for xi, xs in enumerate(qb.pcbdoc.xsignals):
        if net_id not in memo.index.xsignal_net_ids(xs):
            continue
        q = qb.xsignal_query(xi)
        if q is None:
            continue
        winner = _select_winner(all_ml_rules, q, ctx)
        if winner is not None and winner.index == rule.index:
            return xi
    return None


def _check_pair_skew(
    rule: AltiumMatchedLengthsRule,
    ea: TimingMetrics,
    eb: TimingMetrics,
    use_delay: bool,
    tol: float,
    ctx: DrcEvalContext,
) -> None:
    from ._timing import _emit_matched_violation, _pick_metric

    mode = ctx.options.via_timing_mode
    eps = _PS_EPS if use_delay else ctx.tolerance_nm
    va = _pick_metric(ea, mode, use_delay)
    vb = _pick_metric(eb, mode, use_delay)
    delta = abs(va - vb)
    if delta > tol + eps:
        shorter, longer = (ea, eb) if va <= vb else (eb, ea)
        _emit_matched_violation(rule, shorter, longer, delta, tol, use_delay, ctx)


def _eval_within_diff_pairs(
    qb: _TimingQueryBuilder,
    rule: AltiumMatchedLengthsRule,
    prepared: PreparedUnaryRuleSet,
    all_ml_rules: PreparedUnaryRuleSet,
    supply_rules: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    use_delay: bool,
    tol: float,
    ctx: DrcEvalContext,
) -> None:
    from ._timing import _diff_pair_matches_rule

    has_xsignals = bool(qb.pcbdoc.xsignals)
    for di, dp in enumerate(qb.pcbdoc.differential_pairs):
        if ctx.truncated:
            break
        pos_id = qb.net_name_to_idx.get(_ascii_fold(dp.positive_net_name or ""))
        neg_id = qb.net_name_to_idx.get(_ascii_fold(dp.negative_net_name or ""))
        if pos_id is None or neg_id is None:
            continue
        if has_xsignals:
            xp = _first_dominant_xsignal_for_net(rule, all_ml_rules, pos_id, qb, memo, ctx)
            xn = _first_dominant_xsignal_for_net(rule, all_ml_rules, neg_id, qb, memo, ctx)
            if xp is not None and xn is not None:
                _check_pair_skew(rule, memo.xsignal(xp), memo.xsignal(xn), use_delay, tol, ctx)
                continue
        if not _diff_pair_matches_rule(qb, di, pos_id, neg_id, prepared, ctx):
            continue
        ep = _eval_net_or_zero(qb, pos_id, supply_rules, memo)
        en = _eval_net_or_zero(qb, neg_id, supply_rules, memo)
        _check_pair_skew(rule, ep, en, use_delay, tol, ctx)


def _resolve_xsignal_target(
    qb: _TimingQueryBuilder,
    target_name: str,
    entries: list[TimingMetrics],
    memo: _TimingMemo,
) -> TimingMetrics | None:
    tf = _ascii_fold(target_name)
    for entry in entries:
        if _ascii_fold(entry.name) == tf:
            return entry
    for xi, xs in enumerate(qb.pcbdoc.xsignals):
        if _ascii_fold(xs.name) == tf:
            return memo.xsignal(xi)
    return None


def _eval_xsignal_pool(
    qb: _TimingQueryBuilder,
    rule: AltiumMatchedLengthsRule,
    prepared: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    use_delay: bool,
    tol: float,
    ctx: DrcEvalContext,
) -> None:
    from ._timing import (
        _emit_matched_violation,
        _matching_xsignal_indices,
        _pick_metric,
    )

    indices = _matching_xsignal_indices(qb, prepared, ctx)
    target_name = effective_target_source_name(rule.target_source_name)
    if not indices or (not target_name and len(indices) < 2):
        return
    mode = ctx.options.via_timing_mode
    entries = [memo.xsignal(xi) for xi in indices]
    target = (
        _resolve_xsignal_target(qb, target_name, entries, memo) if target_name else None
    )
    if target is None:
        vals = [_pick_metric(e, mode, use_delay) for e in entries]
        best_idx = _first_max_index(vals)
        if best_idx is None:
            return
        target = entries[best_idx]
    eps = _PS_EPS if use_delay else ctx.tolerance_nm
    target_val = _pick_metric(target, mode, use_delay)
    target_fold = _ascii_fold(target.name)
    for entry in entries:
        if ctx.truncated:
            break
        if _ascii_fold(entry.name) == target_fold:
            continue
        delta = abs(target_val - _pick_metric(entry, mode, use_delay))
        if delta > tol + eps:
            _emit_matched_violation(rule, entry, target, delta, tol, use_delay, ctx)


def _eval_diff_pair_pool(
    qb: _TimingQueryBuilder,
    rule: AltiumMatchedLengthsRule,
    prepared: PreparedUnaryRuleSet,
    supply_rules: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    use_delay: bool,
    tol: float,
    ctx: DrcEvalContext,
) -> None:
    from ._timing import _emit_matched_violation, _pick_metric, _rule_matches_prepared

    mode = ctx.options.via_timing_mode
    pairs: list[tuple[str, float]] = []
    for di, dp in enumerate(qb.pcbdoc.differential_pairs):
        q = qb.diff_pair_query(di)
        if q is None or not _rule_matches_prepared(prepared, q, ctx):
            continue
        pid = qb.net_name_to_idx.get(_ascii_fold(dp.positive_net_name or ""))
        nid = qb.net_name_to_idx.get(_ascii_fold(dp.negative_net_name or ""))
        if pid is None or nid is None:
            continue
        ep = _eval_net_or_zero(qb, pid, supply_rules, memo)
        en = _eval_net_or_zero(qb, nid, supply_rules, memo)
        avg = 0.5 * (_pick_metric(ep, mode, use_delay) + _pick_metric(en, mode, use_delay))
        pairs.append((dp.name, avg))
    if len(pairs) < 2:
        return
    best_idx = _first_max_index([v for _, v in pairs])
    if best_idx is None:
        return
    target_name, target_val = pairs[best_idx]
    target_entry = _diff_pair_metric_entry(target_name, target_val, use_delay)
    eps = _PS_EPS if use_delay else ctx.tolerance_nm
    for idx, (name, val) in enumerate(pairs):
        if ctx.truncated or idx == best_idx:
            continue
        delta = target_val - val
        if delta > tol + eps:
            entry = _diff_pair_metric_entry(name, val, use_delay)
            _emit_matched_violation(rule, entry, target_entry, delta, tol, use_delay, ctx)


def _all_board_net_ids(qb: _TimingQueryBuilder, memo: _TimingMemo) -> list[int]:
    ids: set[int] = set(memo.index.by_net.keys())
    for dp in qb.pcbdoc.differential_pairs:
        pid = qb.net_name_to_idx.get(_ascii_fold(dp.positive_net_name or ""))
        nid = qb.net_name_to_idx.get(_ascii_fold(dp.negative_net_name or ""))
        if pid is not None:
            ids.add(pid)
        if nid is not None:
            ids.add(nid)
    return sorted(ids)


def _eval_net_pool(
    qb: _TimingQueryBuilder,
    rule: AltiumMatchedLengthsRule,
    prepared: PreparedUnaryRuleSet,
    supply_rules: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    use_delay: bool,
    tol: float,
    ctx: DrcEvalContext,
) -> None:
    from ._timing import _emit_matched_violation, _pick_metric, _rule_matches_prepared

    matched_nids: list[int] = []
    for nid in _all_board_net_ids(qb, memo):
        q = qb.net_query(nid, include_xsignals=False)
        if q is not None and _rule_matches_prepared(prepared, q, ctx):
            matched_nids.append(nid)
    if len(matched_nids) < 2:
        return
    mode = ctx.options.via_timing_mode
    entries: list[tuple[int | None, TimingMetrics, float]] = []
    for nid in matched_nids:
        dp_idx = memo.pos_net_to_dp.get(nid)
        if dp_idx is None:
            dp_idx = memo.neg_net_to_dp.get(nid)
        metrics = _eval_net_or_zero(qb, nid, supply_rules, memo)
        entries.append((dp_idx, metrics, _pick_metric(metrics, mode, use_delay)))
    eps = _PS_EPS if use_delay else ctx.tolerance_nm
    for i, (dp_i, entry_i, val_i) in enumerate(entries):
        if ctx.truncated:
            break
        best_j: int | None = None
        best_val = 0.0
        for j, (dp_j, _, val_j) in enumerate(entries):
            if i == j or (dp_i is not None and dp_i == dp_j):
                continue
            if best_j is None or val_j > best_val:
                best_j = j
                best_val = val_j
        if best_j is None:
            continue
        delta = best_val - val_i
        if delta > tol + eps:
            _emit_matched_violation(
                rule, entry_i, entries[best_j][1], delta, tol, use_delay, ctx
            )


def evaluate_matched_rule(
    qb: _TimingQueryBuilder,
    rule: AltiumMatchedLengthsRule,
    all_ml_rules: PreparedUnaryRuleSet,
    supply_rules: PreparedUnaryRuleSet,
    memo: _TimingMemo,
    ctx: DrcEvalContext,
) -> None:
    """Evaluate one enabled MatchedLengths rule across diff-pair or group pools."""
    from ._timing import _effective_matched_tolerance

    prepared = PreparedUnaryRuleSet([rule], "MatchedLengths")
    use_delay, tol = _effective_matched_tolerance(rule)
    if is_within_diff_pair_mode(rule):
        _eval_within_diff_pairs(
            qb, rule, prepared, all_ml_rules, supply_rules, memo, use_delay, tol, ctx
        )
    else:
        _eval_xsignal_pool(qb, rule, prepared, memo, use_delay, tol, ctx)
        _eval_diff_pair_pool(qb, rule, prepared, supply_rules, memo, use_delay, tol, ctx)
        _eval_net_pool(qb, rule, prepared, supply_rules, memo, use_delay, tol, ctx)
