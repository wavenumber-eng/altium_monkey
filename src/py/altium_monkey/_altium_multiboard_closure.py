"""System nets across boards: the cross-board closure.

Altium compiles one net per link and never merges them across boards, so a
system net is an altium_monkey definition: a connected component over three
edge sets built from Altium facts. Link edges join a link's endpoints (pin
pair links and harness internal links). Child edges join the terminals of one
module occurrence whose exact child join names the same child net, when
Altium's import would name that net. Names never create edges and nothing is
case-folded.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from ._altium_mbsdoc_graph import MbsObjectRef
from ._altium_multiboard_netlist_types import (
    MbsChildContributorAliasSource,
    MbsChildJoinStatus,
    MbsChildNet,
    MbsChildNetAliasSource,
    MbsChildNetOccurrence,
    MbsLink,
    MbsLinkAliasSource,
    MbsNetAlias,
    MbsNetAliasOrigin,
    MbsSystemNet,
    MbsTerminal,
    MbsTerminalAliasSource,
)


class _Components:
    """Union-find over pin references."""

    def __init__(self) -> None:
        self.parent: dict[MbsObjectRef, MbsObjectRef] = {}

    def find(self, item: MbsObjectRef) -> MbsObjectRef:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: MbsObjectRef, right: MbsObjectRef) -> None:
        self.parent[self.find(left)] = self.find(right)


def _link_edges(
    links: Iterable[MbsLink],
) -> Iterator[tuple[MbsObjectRef, MbsObjectRef]]:
    for link in links:
        endpoints = link.endpoints
        yield from zip(endpoints, endpoints[1:] or endpoints, strict=False)


def _child_key(terminal: MbsTerminal) -> MbsChildNetOccurrence | None:
    join = terminal.child_join
    if (
        join is None
        or join.status is not MbsChildJoinStatus.EXACT
        or join.child_net_name is None
        or join.design_unit is None
        or join.child_net_ref is None
    ):
        return None
    return MbsChildNetOccurrence(join.module_ref, join.design_unit, join.child_net_ref)


def _child_edges(
    terminals: Iterable[MbsTerminal],
) -> Iterator[tuple[MbsObjectRef, MbsObjectRef]]:
    first: dict[MbsChildNetOccurrence, MbsObjectRef] = {}
    for terminal in terminals:
        key = _child_key(terminal)
        if key is not None:
            yield terminal.ref, first.setdefault(key, terminal.ref)


@dataclass
class _NetParts:
    terminals: list[MbsTerminal]
    links: list[MbsLink]
    child_nets: list[MbsChildNetOccurrence]


def _assign_links(
    parts: Mapping[MbsObjectRef, _NetParts],
    components: _Components,
    links: Iterable[MbsLink],
) -> None:
    for link in links:
        # A link whose endpoints all dangle has no terminal, so no net.
        if not link.endpoints:
            continue
        net = parts.get(components.find(link.endpoints[0]))
        if net is not None:
            net.links.append(link)


def _partition(
    terminals: Sequence[MbsTerminal], links: Sequence[MbsLink]
) -> list[_NetParts]:
    components = _Components()
    for left, right in (*_link_edges(links), *_child_edges(terminals)):
        components.union(left, right)
    parts: dict[MbsObjectRef, _NetParts] = {}
    for terminal in terminals:
        if terminal.ref in components.parent:
            root = components.find(terminal.ref)
            parts.setdefault(root, _NetParts([], [], [])).terminals.append(terminal)
    _assign_links(parts, components, links)
    for net in parts.values():
        keys = (_child_key(terminal) for terminal in net.terminals)
        net.child_nets = list(dict.fromkeys(key for key in keys if key is not None))
    return list(parts.values())


def _aliases(
    parts: _NetParts, child_nets: Mapping[tuple[str, str], MbsChildNet]
) -> tuple[MbsNetAlias, ...]:
    aliases: list[MbsNetAlias] = []
    for link in parts.links:
        if link.effective_name is not None:
            source = MbsLinkAliasSource(link.ref, link.name_origin)
            aliases.append(
                MbsNetAlias(link.effective_name, MbsNetAliasOrigin.LINK_NAME, source)
            )
    for terminal in parts.terminals:
        if terminal.snapshot_name is not None:
            source = MbsTerminalAliasSource(terminal.ref)
            aliases.append(
                MbsNetAlias(
                    terminal.snapshot_name, MbsNetAliasOrigin.TERMINAL_SNAPSHOT, source
                )
            )
    for occurrence in parts.child_nets:
        net = child_nets[(occurrence.design_unit, occurrence.child_net_ref)]
        aliases.append(
            MbsNetAlias(
                net.name,
                MbsNetAliasOrigin.CHILD_NET,
                MbsChildNetAliasSource(net.design_unit, net.ref),
            )
        )
        aliases.extend(
            MbsNetAlias(
                contributor.text,
                MbsNetAliasOrigin.CHILD_CONTRIBUTOR,
                MbsChildContributorAliasSource(
                    net.design_unit,
                    contributor.document_path,
                    contributor.object_unique_id,
                    contributor.kind,
                ),
            )
            for contributor in net.contributors
        )
    return tuple(dict.fromkeys(aliases))


def build_system_nets(
    terminals: Sequence[MbsTerminal],
    links: Sequence[MbsLink],
    child_nets: Iterable[MbsChildNet],
) -> tuple[MbsSystemNet, ...]:
    """System nets in first-terminal order (an altium_monkey choice)."""
    by_ref = {(net.design_unit, net.ref): net for net in child_nets}
    return tuple(
        MbsSystemNet(
            index=index,
            terminals=tuple(terminal.ref for terminal in parts.terminals),
            links=tuple(link.ref for link in parts.links),
            child_nets=tuple(parts.child_nets),
            aliases=_aliases(parts, by_ref),
        )
        for index, parts in enumerate(_partition(terminals, links))
    )
