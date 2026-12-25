"""Selector normalization and cross-family composition for board timing."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..altium_pcb_enums import PcbNetClassKind
from ._models import SignalTimingEntry, TimingOptions

if TYPE_CHECKING:
    from ..altium_pcbdoc import AltiumPcbDoc
    from ..altium_record_pcb__xsignal import AltiumPcbXSignal
    from ._graph import BoardCopperIndex


def _merge_tokens(single: str | None, items: Sequence[str]) -> frozenset[str]:
    out: set[str] = set()
    if single is not None:
        norm = single.strip().lower()
        if norm:
            out.add(norm)
    for item in items:
        norm = item.strip().lower()
        if norm:
            out.add(norm)
    return frozenset(out)


def _partition_class_tokens(
    doc: AltiumPcbDoc,
    class_tokens: frozenset[str],
    net_class_tokens: frozenset[str],
) -> tuple[frozenset[str], frozenset[str], bool]:
    board_xs_classes = {
        cls.name.strip().lower()
        for cls in doc.xsignal_classes
        if not cls.super_class and cls.name.strip()
    }
    board_net_classes = {
        cls.name.strip().lower()
        for cls in doc.net_classes
        if cls.kind == PcbNetClassKind.NET and not cls.super_class and cls.name.strip()
    }
    resolved_xs: set[str] = set()
    resolved_net: set[str] = set(net_class_tokens)
    unmatched = False
    for tok in class_tokens:
        if tok in board_xs_classes:
            resolved_xs.add(tok)
        elif tok in board_net_classes:
            resolved_net.add(tok)
        else:
            unmatched = True
    return (frozenset(resolved_xs), frozenset(resolved_net), unmatched)


def _collect_net_class_members(
    doc: AltiumPcbDoc, resolved_net_classes: frozenset[str]
) -> set[str]:
    if not resolved_net_classes:
        return set()
    out: set[str] = set()
    for cls in doc.net_classes:
        is_net = cls.kind == PcbNetClassKind.NET and not cls.super_class
        if is_net and cls.name.strip().lower() in resolved_net_classes:
            for member in cls.members:
                norm = member.strip().lower()
                if norm:
                    out.add(norm)
    return out


def _collect_diff_pair_net_names(
    doc: AltiumPcbDoc, diff_pair_tokens: frozenset[str]
) -> set[str]:
    if not diff_pair_tokens:
        return set()
    out: set[str] = set()
    for dp in doc.differential_pairs:
        if dp.name.strip().lower() not in diff_pair_tokens:
            continue
        for leg in (dp.positive_net_name, dp.negative_net_name):
            norm = leg.strip().lower()
            if norm:
                out.add(norm)
    return out


@dataclass(frozen=True)
class _ResolvedSelectors:
    xsignal_tokens: frozenset[str]
    resolved_xs_classes: frozenset[str]
    resolved_net_classes: frozenset[str]
    net_tokens: frozenset[str]
    diff_pair_tokens: frozenset[str]
    xs_class_members: frozenset[str] | None
    explicit_net_names: frozenset[str]
    has_any_selector: bool
    has_xsignal_selector: bool
    has_net_selector: bool
    unmatched_class: bool

    @classmethod
    def resolve(cls, doc: AltiumPcbDoc, opts: TimingOptions) -> _ResolvedSelectors:
        xsignal_tokens = _merge_tokens(opts.xsignal_filter, opts.xsignals)
        class_tokens = _merge_tokens(opts.class_filter, opts.classes)
        net_class_tokens = _merge_tokens(None, opts.net_classes)
        net_tokens = _merge_tokens(opts.net_filter, opts.nets)
        diff_pair_tokens = _merge_tokens(None, opts.diff_pairs)

        resolved_xs, resolved_net, unmatched = _partition_class_tokens(
            doc, class_tokens, net_class_tokens
        )
        xs_class_members: frozenset[str] | None = None
        if resolved_xs or unmatched:
            xs_class_members = frozenset(
                m.strip().lower()
                for c in doc.xsignal_classes
                if not c.super_class and c.name.strip().lower() in resolved_xs
                for m in c.members
            )

        explicit_nets = set(net_tokens)
        explicit_nets.update(_collect_net_class_members(doc, resolved_net))
        explicit_nets.update(_collect_diff_pair_net_names(doc, diff_pair_tokens))

        has_xsignal = bool(xsignal_tokens or resolved_xs or net_tokens or unmatched)
        has_net = bool(net_tokens or resolved_net or diff_pair_tokens)
        return cls(
            xsignal_tokens=xsignal_tokens,
            resolved_xs_classes=resolved_xs,
            resolved_net_classes=resolved_net,
            net_tokens=net_tokens,
            diff_pair_tokens=diff_pair_tokens,
            xs_class_members=xs_class_members,
            explicit_net_names=frozenset(explicit_nets),
            has_any_selector=has_xsignal or has_net,
            has_xsignal_selector=has_xsignal,
            has_net_selector=has_net,
            unmatched_class=unmatched,
        )

    def should_analyze_xsignals(self) -> bool:
        return not self.has_any_selector or self.has_xsignal_selector

    def should_analyze_all_nets(self, include_nets: bool) -> bool:
        return include_nets and not self.has_net_selector and not self.unmatched_class

    def matches_xsignal(self, index: BoardCopperIndex, xs: AltiumPcbXSignal) -> bool:
        xs_low = xs.name.strip().lower()
        if self.xsignal_tokens and xs_low not in self.xsignal_tokens:
            return False
        if self.xs_class_members is not None and xs_low not in self.xs_class_members:
            return False
        if self.net_tokens:
            return any(
                n.strip().lower() in self.net_tokens
                for n in index.xsignal_net_names(xs)
            )
        return True

    def resolve_allowed_net_ids(
        self, doc: AltiumPcbDoc, index: BoardCopperIndex, opts: TimingOptions
    ) -> frozenset[int] | None:
        if not self.has_any_selector:
            return None
        if not opts.stubs_only and self.should_analyze_all_nets(opts.include_nets):
            return None

        allowed = {
            i
            for i, net in enumerate(doc.nets)
            if net.name.strip().lower() in self.explicit_net_names
        }
        include_xs_hops = (
            not opts.stubs_only
            or bool(self.xsignal_tokens)
            or self.xs_class_members is not None
        )
        if self.has_xsignal_selector and include_xs_hops:
            for xs in doc.xsignals:
                if self.matches_xsignal(index, xs):
                    allowed.update(index.xsignal_net_ids(xs))
        return frozenset(allowed)

    def resolve_allowed_barrel_nets(
        self,
        doc: AltiumPcbDoc,
        index: BoardCopperIndex,
        opts: TimingOptions,
        xsignals: Sequence[SignalTimingEntry],
    ) -> set[str] | None:
        if not self.has_any_selector:
            return None
        if not opts.stubs_only and self.should_analyze_all_nets(opts.include_nets):
            return None

        allowed = set(self.explicit_net_names)
        if not self.xsignal_tokens and self.xs_class_members is None:
            return allowed
        if opts.stubs_only:
            for xs in doc.xsignals:
                if self.matches_xsignal(index, xs):
                    for net_name in index.xsignal_net_names(xs):
                        allowed.add(net_name.strip().lower())
        else:
            for xs in xsignals:
                for net_name in xs.nets:
                    allowed.add(net_name.strip().lower())
        return allowed
