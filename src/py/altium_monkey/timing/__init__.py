"""3D Z-stack signal timing, multi-hop xSignal tracing, and via stub analysis."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..altium_pcb_enums import PcbNetClassKind, VelocitySource, ViaTimingMode
from ._graph import BoardCopperIndex, _index_xsignal_classes
from ._models import (
    ClassSkewSummary,
    DiffPairSkewSummary,
    InventoryClass,
    InventoryDiffPair,
    InventoryXSignal,
    LayerSegmentSummary,
    SignalTimingEntry,
    TimingBoardInventory,
    TimingOptions,
    TimingReport,
    ViaTransitionTiming,
)
from ._selectors import _ResolvedSelectors
from ._velocity import (
    ResolvedVelocity,
    VelocityResolver,
    analytic_er_eff,
    microstrip_er_eff,
    stripline_er_eff,
)
from ._zstack import (
    C_MM_PER_PS,
    DEFAULT_DIELECTRIC_ER,
    AdjacentDielectrics,
    BackdrillStubResult,
    BoardZStack,
    CopperLayerZ,
    SubstackZModel,
    evaluate_barrel_stubs,
    quarter_wave_resonance_ghz,
)

if TYPE_CHECKING:
    from ..altium_pcbdoc import AltiumPcbDoc

__all__ = [
    "C_MM_PER_PS",
    "DEFAULT_DIELECTRIC_ER",
    "AdjacentDielectrics",
    "BackdrillStubResult",
    "BoardZStack",
    "ClassSkewSummary",
    "CopperLayerZ",
    "DiffPairSkewSummary",
    "InventoryClass",
    "InventoryDiffPair",
    "InventoryXSignal",
    "LayerSegmentSummary",
    "ResolvedVelocity",
    "SignalTimingEntry",
    "SubstackZModel",
    "TimingBoardInventory",
    "TimingOptions",
    "TimingReport",
    "VelocityResolver",
    "VelocitySource",
    "ViaTimingMode",
    "ViaTransitionTiming",
    "analytic_er_eff",
    "analyze_timing",
    "evaluate_barrel_stubs",
    "inspect_timing_inventory",
    "microstrip_er_eff",
    "quarter_wave_resonance_ghz",
    "stripline_er_eff",
]


def _ci_key(text: str) -> tuple[str, str]:
    return (text.lower(), text)


def inspect_timing_inventory(
    doc: AltiumPcbDoc, board_label: str | None = None
) -> TimingBoardInventory:
    """Inspect board xSignals, classes, and differential pairs without tracing copper."""
    xs_class_map = _index_xsignal_classes(doc.xsignal_classes)

    xsignals = sorted(
        (
            InventoryXSignal(
                name=xs.name.strip(),
                pin_count=len(xs.pins),
                classes=tuple(
                    sorted(
                        xs_class_map.get(xs.name.strip().lower(), ()),
                        key=_ci_key,
                    )
                ),
            )
            for xs in doc.xsignals
            if xs.name.strip()
        ),
        key=lambda item: _ci_key(item.name),
    )

    xsignal_classes = sorted(
        (
            InventoryClass(name=cls.name.strip(), member_count=len(cls.members))
            for cls in doc.xsignal_classes
            if not cls.super_class and cls.name.strip()
        ),
        key=lambda item: _ci_key(item.name),
    )

    net_classes = sorted(
        (
            InventoryClass(name=cls.name.strip(), member_count=len(cls.members))
            for cls in doc.net_classes
            if cls.kind == PcbNetClassKind.NET
            and not cls.super_class
            and cls.name.strip()
        ),
        key=lambda item: _ci_key(item.name),
    )

    diff_pairs = sorted(
        (
            InventoryDiffPair(
                name=dp.name.strip(),
                positive_net=dp.positive_net_name.strip(),
                negative_net=dp.negative_net_name.strip(),
            )
            for dp in doc.differential_pairs
            if dp.name.strip()
        ),
        key=lambda item: _ci_key(item.name),
    )

    return TimingBoardInventory(
        board=board_label or "",
        net_count=len(doc.nets),
        via_count=len(doc.vias),
        xsignals=tuple(xsignals),
        xsignal_classes=tuple(xsignal_classes),
        net_classes=tuple(net_classes),
        diff_pairs=tuple(diff_pairs),
    )


def analyze_timing(
    doc: AltiumPcbDoc, options: TimingOptions | None = None
) -> TimingReport:
    """Run 3D Z-stack timing and via/through-hole stub analysis on a PcbDoc."""
    opts = options if options is not None else TimingOptions()
    resolved = _ResolvedSelectors.resolve(doc, opts)
    velocity = VelocityResolver(doc.impedance_propagation_entries, opts.velocity_source)
    index = BoardCopperIndex(doc, velocity, populate=False)
    allowed_net_ids = resolved.resolve_allowed_net_ids(doc, index, opts)
    index.populate_primitives(allowed_net_ids)
    diagnostics: list[str] = []
    if not index.zstack.complete:
        diagnostics.append(
            "primary substack envelope is incomplete; Z-stack heights may use fallback values"
        )

    if opts.stubs_only or not resolved.should_analyze_xsignals():
        xsignals: list[SignalTimingEntry] = []
    else:
        xsignals = _collect_xsignals(doc, index, resolved)
    classes = _summarize_classes(xsignals, resolved.resolved_xs_classes)

    if opts.stubs_only:
        nets: list[SignalTimingEntry] = []
        diff_pairs: list[DiffPairSkewSummary] = []
    else:
        nets = _collect_nets(doc, index, resolved, opts.include_nets)
        diff_pairs = _summarize_diff_pairs(doc, nets, resolved.diff_pair_tokens)
    net_classes = _summarize_classes(nets, resolved.resolved_net_classes)

    allowed_barrel_nets = resolved.resolve_allowed_barrel_nets(
        doc, index, opts, xsignals
    )
    barrels = index.analyze_all_barrels(allowed_nets=allowed_barrel_nets)
    provisional_count = sum(1 for b in barrels if b.provisional_span)
    if provisional_count > 0:
        diagnostics.append(
            f"{provisional_count} via(s) have provisional drill spans (legacy layer placeholder)"
        )

    return TimingReport(
        board=opts.board_label or "",
        stackup_complete=index.zstack.complete,
        board_thickness_mm=index.zstack.primary_thickness_mm,
        velocity_source=opts.velocity_source,
        via_mode=opts.via_mode,
        xsignal_count=len(xsignals),
        net_count=len(nets),
        barrel_count=len(barrels),
        xsignals=tuple(xsignals),
        nets=tuple(nets),
        classes=tuple(classes),
        net_classes=tuple(net_classes),
        diff_pairs=tuple(diff_pairs),
        barrels=tuple(barrels),
        diagnostics=tuple(diagnostics),
    )


def _collect_xsignals(
    doc: AltiumPcbDoc, index: BoardCopperIndex, resolved: _ResolvedSelectors
) -> list[SignalTimingEntry]:
    return [
        index.analyze_xsignal(xs)
        for xs in doc.xsignals
        if resolved.matches_xsignal(index, xs)
    ]


def _collect_nets(
    doc: AltiumPcbDoc,
    index: BoardCopperIndex,
    resolved: _ResolvedSelectors,
    include_nets: bool,
) -> list[SignalTimingEntry]:
    all_nets = resolved.should_analyze_all_nets(include_nets)
    if not all_nets and not resolved.has_net_selector:
        return []
    out: list[SignalTimingEntry] = []
    for nid in sorted(index.by_net.keys()):
        net = doc.nets[nid]
        if all_nets or net.name.strip().lower() in resolved.explicit_net_names:
            out.append(index.analyze_net(nid))
    return out


def _summarize_classes(
    entries: list[SignalTimingEntry], class_filter: frozenset[str]
) -> list[ClassSkewSummary]:
    grouped: dict[str, list[SignalTimingEntry]] = {}
    for entry in entries:
        for cls in entry.classes:
            if class_filter and cls.strip().lower() not in class_filter:
                continue
            grouped.setdefault(cls, []).append(entry)
    summaries: list[ClassSkewSummary] = []
    for cls_name in sorted(grouped.keys()):
        members = grouped[cls_name]
        min_tz = min(m.total_delay_true_z_ps for m in members)
        max_tz = max(m.total_delay_true_z_ps for m in members)
        min_al = min(m.total_delay_altium_ps for m in members)
        max_al = max(m.total_delay_altium_ps for m in members)
        min_ln = min(m.total_length_true_z_mm for m in members)
        max_ln = max(m.total_length_true_z_mm for m in members)
        summaries.append(
            ClassSkewSummary(
                class_name=cls_name,
                member_count=len(members),
                min_delay_true_z_ps=min_tz,
                max_delay_true_z_ps=max_tz,
                skew_true_z_ps=max(max_tz - min_tz, 0.0),
                min_delay_altium_ps=min_al,
                max_delay_altium_ps=max_al,
                skew_altium_ps=max(max_al - min_al, 0.0),
                min_length_true_z_mm=min_ln,
                max_length_true_z_mm=max_ln,
                length_delta_true_z_mm=max(max_ln - min_ln, 0.0),
            )
        )
    return summaries


def _summarize_diff_pairs(
    doc: AltiumPcbDoc,
    nets: list[SignalTimingEntry],
    diff_pair_tokens: frozenset[str],
) -> list[DiffPairSkewSummary]:
    nets_by_lower = {entry.name.strip().lower(): entry for entry in nets}
    pairs = sorted(
        (dp for dp in doc.differential_pairs if dp.name.strip()),
        key=lambda dp: _ci_key(dp.name.strip()),
    )
    out: list[DiffPairSkewSummary] = []
    for dp in pairs:
        pair_name = dp.name.strip()
        pos_name = dp.positive_net_name.strip()
        neg_name = dp.negative_net_name.strip()
        explicit = pair_name.lower() in diff_pair_tokens
        pos = nets_by_lower.get(pos_name.lower()) if pos_name else None
        neg = nets_by_lower.get(neg_name.lower()) if neg_name else None
        if not explicit and not (pos is not None and neg is not None):
            continue
        out.append(_build_diff_pair_skew(pair_name, pos_name, neg_name, pos, neg))
    return out


def _build_diff_pair_skew(
    pair_name: str,
    pos_name: str,
    neg_name: str,
    pos: SignalTimingEntry | None,
    neg: SignalTimingEntry | None,
) -> DiffPairSkewSummary:
    pos_tz = pos.total_delay_true_z_ps if pos is not None else 0.0
    neg_tz = neg.total_delay_true_z_ps if neg is not None else 0.0
    pos_al = pos.total_delay_altium_ps if pos is not None else 0.0
    neg_al = neg.total_delay_altium_ps if neg is not None else 0.0
    pos_len = pos.total_length_true_z_mm if pos is not None else 0.0
    neg_len = neg.total_length_true_z_mm if neg is not None else 0.0
    complete = (
        pos is not None
        and pos.complete_route
        and neg is not None
        and neg.complete_route
    )
    return DiffPairSkewSummary(
        pair_name=pair_name,
        positive_net=pos_name,
        negative_net=neg_name,
        positive_delay_true_z_ps=pos_tz,
        negative_delay_true_z_ps=neg_tz,
        skew_true_z_ps=abs(pos_tz - neg_tz),
        positive_delay_altium_ps=pos_al,
        negative_delay_altium_ps=neg_al,
        skew_altium_ps=abs(pos_al - neg_al),
        positive_length_true_z_mm=pos_len,
        negative_length_true_z_mm=neg_len,
        length_delta_true_z_mm=abs(pos_len - neg_len),
        complete=complete,
    )
