"""A Fab view's nets (``nets()``, contract 2.11): every net the board's
records save, in ``Nets6`` record order, then each copy's, with its net
classes and its net-tie group.

A tie group is named ``tie.<n>`` in the order its first net appears among
the nets listed, so a reader that lists fewer nets numbers its groups
again (``net_rows`` with ``named``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from msgspec import UNSET, UnsetType

from altium_monkey.altium_pcb_enums import PcbNetClassKind
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab.view.embedded_boards import child_board_view
from altium_monkey.fab_view_contracts.generated import FabNet

if TYPE_CHECKING:
    from collections.abc import Collection

    from altium_monkey.fab.view.pcb_fab_view import DrawnItem
    from altium_monkey.fab.view.queries import FabView

# Components6 ``COMPONENTKIND`` of the net-tie kinds (in and out of the BOM).
_NET_TIE_KINDS = frozenset({3, 4})


@dataclass(frozen=True, slots=True)
class NetRecords:
    """A board's nets as its records save them: each name in ``Nets6``
    record order (its first record when two save one name) with its index,
    each net's net classes in class record order, each tied net's group,
    named by one of its nets, and each net's UniqueId where its first record
    saves one."""

    names: list[str]
    indices: dict[str, int]
    classes: dict[str, list[str]]
    ties: dict[str, str]
    unique_ids: dict[str, str]


@dataclass(frozen=True, slots=True)
class NetRow:
    """One listed net: its name (a copy's prefixed by the copy), its
    record index, its classes, its tie group's id and its UniqueId."""

    name: str
    index: int
    classes: tuple[str, ...]
    tie: str | None
    unique_id: str | None = None


@dataclass(frozen=True, slots=True)
class NetsPart:
    """Every net (``nets``), and each board's records, the board's own (no
    copy) then each copy's, for readers that list fewer nets."""

    nets: tuple[FabNet, ...]
    records: tuple[tuple[str | None, NetRecords], ...]


def net_records(document: AltiumPcbDoc) -> NetRecords:
    """The board's nets: a net's classes are the ``Classes6`` net classes
    whose members name it, super classes left out; a tie group is the nets
    the pads of net-tie components join, closed over the nets they share,
    and a net-tie component with one net makes none."""

    names: list[str] = []
    indices: dict[str, int] = {}
    for index, net in enumerate(document.nets):
        if net.name not in indices:
            indices[net.name] = index
            names.append(net.name)
    classes: dict[str, list[str]] = {}
    for pcb_class in document.net_classes:
        if int(pcb_class.kind) != int(PcbNetClassKind.NET) or pcb_class.super_class:
            continue
        for member in pcb_class.members:
            if member not in indices:
                continue
            listed = classes.setdefault(member, [])
            if pcb_class.name not in listed:
                listed.append(pcb_class.name)
    unique_ids = {
        name: str(document.nets[index].unique_id)
        for name, index in indices.items()
        if document.nets[index].unique_id
    }
    return NetRecords(names, indices, classes, _net_ties(document), unique_ids)


def _net_ties(document: AltiumPcbDoc) -> dict[str, str]:
    """Each tied net's group root, by union over the nets each net-tie
    component's pads name."""

    parent: dict[str, str] = {}

    def root(net: str) -> str:
        at = net
        while True:
            following = parent.setdefault(at, at)
            if following == at:
                return at
            at = following

    for net_names in _tie_nets(document):
        for net in net_names[1:]:
            first, other = root(net_names[0]), root(net)
            if first != other:
                parent[other] = first
    return {net: root(net) for net in list(parent)}


def _tie_nets(document: AltiumPcbDoc) -> list[list[str]]:
    """Each net-tie component's nets, by name, sorted."""

    count = len(document.nets)
    found: list[list[str]] = []
    for part, component in enumerate(document.components):
        if int(getattr(component, "component_kind", 0)) not in _NET_TIE_KINDS:
            continue
        found.append(
            sorted(
                {
                    document.nets[pad.net_index].name
                    for pad in document.pads
                    if pad.component_index == part
                    and isinstance(pad.net_index, int)
                    and 0 <= pad.net_index < count
                }
            )
        )
    return found


def net_rows(
    records: NetRecords, copy: str | None, named: Collection[str] | None
) -> list[NetRow]:
    """One board's nets, the board's own (no copy) or one copy's, named and
    tied under the copy: every net, or those ``named`` names, their tie
    groups numbered over the nets listed."""

    def scoped(name: str) -> str:
        return f"{copy}/{name}" if copy is not None else name

    groups: dict[str, str] = {}
    rows: list[NetRow] = []
    for name in records.names:
        full = scoped(name)
        if named is not None and full not in named:
            continue
        tie: str | None = None
        tie_root = records.ties.get(name)
        if tie_root is not None:
            if tie_root not in groups:
                groups[tie_root] = scoped(f"tie.{len(groups) + 1}")
            tie = groups[tie_root]
        rows.append(
            NetRow(
                full,
                records.indices[name],
                tuple(records.classes.get(name, [])),
                tie,
                records.unique_ids.get(name),
            )
        )
    return rows


def nets_part(view: FabView) -> NetsPart:
    """Every net of the board's records, then each copy's child board's;
    with ``merge_net_ties``, each net a tie joins names the net it merges
    into (``net_ties``)."""

    draw = view._draw
    records: list[tuple[str | None, NetRecords]] = [(None, net_records(draw._pcbdoc))]
    for occurrence, _ in view._copies():
        child = child_board_view(draw, occurrence)
        if child is not None:
            records.append((occurrence.id, net_records(child._pcbdoc)))
    merged = _merged_names(view) if view._context.merge_net_ties else {}
    nets = tuple(
        FabNet(
            name=row.name,
            classes=row.classes,
            tie=row.tie if row.tie is not None else _UNSET_TIE,
            unique_id=row.unique_id if row.unique_id is not None else _UNSET_TIE,
            merged=merged.get((copy, row.name), _UNSET_MERGED),
        )
        for copy, saved in records
        for row in net_rows(saved, copy, None)
    )
    return NetsPart(nets, tuple(records))


def _merged_names(view: FabView) -> dict[tuple[str | None, str], str]:
    """Each merged net's name by its member's (copy, listed name): the
    board's own copper merges its own nets, each copy's its own, named
    under the copy as the copy's nets are listed."""

    from altium_monkey.fab.view.net_ties import drawn_copper, merged_net_names

    by_copy: dict[str | None, list[DrawnItem]] = {}
    for item in drawn_copper(view._draw):
        by_copy.setdefault(item.board_copy, []).append(item)
    found: dict[tuple[str | None, str], str] = {}
    for copy, items in by_copy.items():
        for member, name in merged_net_names(items).items():
            key = f"{copy}/{member}" if copy is not None else member
            found[(copy, key)] = f"{copy}/{name}" if copy is not None else name
    return found


_UNSET_TIE: str | UnsetType = UNSET
_UNSET_MERGED: str | UnsetType = UNSET

__all__ = ["NetRecords", "NetRow", "NetsPart", "net_records", "net_rows", "nets_part"]
