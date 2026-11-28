"""Multi-board system netlist: system nets and every name they carry (experimental).

``AltiumMultiboardProject.system_netlist()`` compiles each resolved child
project once and returns an ``MbsSystemNetlist``: Altium's per-link nets, the
join of each system pin to its compiled child pin, and the system nets across
boards with every alias and the object that carries it.

Typical usage::

    netlist = AltiumMultiboardProject.from_file("System.PrjMbd").system_netlist()
    for net in netlist.nets:
        print(net.index, net.names)
        for alias in net.aliases:
            print("  ", alias.origin, alias.name, alias.source)

    raw = netlist.to_json()
    dto = load_system_netlist_json(raw)
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

from ._altium_mbsdoc_graph import MbsObjectRef
from ._altium_multiboard_child_join import ChildCompiler, build_child_joins
from ._altium_multiboard_closure import build_system_nets
from ._altium_multiboard_diagnostics import MultiboardDiagnostic
from ._altium_multiboard_links import build_link_model
from ._altium_multiboard_netlist_types import (
    MbsChildContributor,
    MbsChildContributorAliasSource,
    MbsChildContributorKind,
    MbsChildJoin,
    MbsChildJoinReason,
    MbsChildJoinStatus,
    MbsChildNet,
    MbsChildNetAliasSource,
    MbsChildNetOccurrence,
    MbsEntryMapping,
    MbsLink,
    MbsLinkAliasSource,
    MbsLinkGroupMapping,
    MbsLinkKind,
    MbsLinkNameOrigin,
    MbsModuleOccurrence,
    MbsNetAlias,
    MbsNetAliasOrigin,
    MbsNetAliasSource,
    MbsSystemNet,
    MbsTerminal,
    MbsTerminalAliasSource,
)
from ._altium_multiboard_netlist_dto import system_netlist_dto
from ._altium_multiboard_resolution import MbsModuleResolution
from .altium_mbsdoc import AltiumMbsDoc
from .multiboard_contracts.generated import GeneratedStructuralCodec, SystemNetlistV1

type _RefLike = MbsObjectRef | str

SYSTEM_NETLIST_SCHEMA = "altium_monkey.multiboard.system_netlist.v1"


from functools import partial
from ._generated_codecs import cached_structural_codec

_codec = partial(cached_structural_codec, GeneratedStructuralCodec)


@dataclass(frozen=True)
class MbsSystemNetlist:
    """System nets of one multi-board project, with their links and aliases.

    Attributes:
        nets: System nets in first-terminal order.
        links: Per-link nets in connection order.
        link_groups: Mapped and total pin counts per logical connection.
        terminals: Every connector pin with its links and child join.
        occurrences: Every module with its designator and child project.
        child_nets: Compiled child nets joined by at least one terminal.
        diagnostics: Every diagnostic behind the netlist, in order: the
            system document's read diagnostics, module resolution
            diagnostics, harness name cycles, then child compile, join, and
            stale-name diagnostics.
        connectivity_complete: False when the system document's topology is
            incomplete, a harness name chain cycles, or any module terminal
            has no exact child join (unresolved module, failed compile,
            missing component or pin).
    """

    nets: tuple[MbsSystemNet, ...]
    links: tuple[MbsLink, ...]
    link_groups: tuple[MbsLinkGroupMapping, ...]
    terminals: tuple[MbsTerminal, ...]
    occurrences: tuple[MbsModuleOccurrence, ...]
    child_nets: tuple[MbsChildNet, ...]
    diagnostics: tuple[MultiboardDiagnostic, ...]
    connectivity_complete: bool

    def to_dto(self) -> SystemNetlistV1:
        """The generated v1 transport DTO
        (``altium_monkey.multiboard.system_netlist.v1``)."""
        return system_netlist_dto(self)

    def to_json(self) -> bytes:
        """The v1 DTO as UTF-8 JSON bytes; read it back with
        ``load_system_netlist_json``."""
        return _codec().encode(self.to_dto())

    def child_net(self, design_unit: str, child_net_ref: str) -> MbsChildNet | None:
        """The joined child net ``child_net_ref`` of ``design_unit``, for
        example to read ``name_is_generated`` behind a child-net alias."""
        for net in self.child_nets:
            if net.design_unit == design_unit and net.ref == child_net_ref:
                return net
        return None

    def net_of(self, terminal: _RefLike) -> MbsSystemNet | None:
        """The system net holding ``terminal`` (a pin reference or full id)."""
        key = _full_id(terminal)
        for net in self.nets:
            if any(ref.full_id == key for ref in net.terminals):
                return net
        return None

    def nets_with_alias(self, name: str) -> tuple[MbsSystemNet, ...]:
        """System nets with an alias equal to ``name`` (exact, case-sensitive)."""
        return tuple(net for net in self.nets if name in net.names)

    def system_nets_for_child_net(
        self, design_unit: str, child_net_ref: str
    ) -> tuple[MbsSystemNet, ...]:
        """System nets fed by one child net, across every occurrence of that
        child project (``design_unit`` is the member's normalized path)."""
        return tuple(
            net
            for net in self.nets
            if any(
                occurrence.design_unit == design_unit
                and occurrence.child_net_ref == child_net_ref
                for occurrence in net.child_nets
            )
        )


def load_system_netlist_json(raw: bytes | str) -> SystemNetlistV1:
    """Validate and decode system netlist JSON written by
    ``MbsSystemNetlist.to_json``.

    The payload's own ``schema`` field selects the contract; only
    ``altium_monkey.multiboard.system_netlist.v1`` is accepted.

    Raises:
        ValueError: The payload is not JSON or names another schema.
        GeneratedSchemaDecodeError: The payload fails the v1 schema.
    """
    payload = json.loads(raw)
    schema = payload.get("schema") if isinstance(payload, dict) else None
    if schema != SYSTEM_NETLIST_SCHEMA:
        raise ValueError(f"not a {SYSTEM_NETLIST_SCHEMA} payload: schema {schema!r}")
    decoded = _codec().decode(SystemNetlistV1.__wn_schema_id__, raw)
    assert isinstance(decoded, SystemNetlistV1)
    return decoded


def _full_id(ref: _RefLike) -> str:
    return ref if isinstance(ref, str) else ref.full_id


def _members(
    resolutions: Iterable[MbsModuleResolution],
) -> dict[MbsObjectRef, tuple[str, Path | None]]:
    return {
        resolution.module_ref: (
            resolution.member.normalized_path,
            resolution.member.resolved_path,
        )
        for resolution in resolutions
        if resolution.member is not None
    }


def _occurrences(
    doc: AltiumMbsDoc, members: dict[MbsObjectRef, tuple[str, Path | None]]
) -> tuple[MbsModuleOccurrence, ...]:
    return tuple(
        MbsModuleOccurrence(
            module_ref=module.ref,
            designator=module.designator,
            design_unit=members[module.ref][0] if module.ref in members else None,
        )
        for module in doc.modules
    )


def _build_system_netlist(
    doc: AltiumMbsDoc | None,
    resolutions: Iterable[MbsModuleResolution],
    compiler: ChildCompiler,
    missing: tuple[MultiboardDiagnostic, ...] = (),
) -> MbsSystemNetlist:
    """The system netlist of a loaded system document.

    ``AltiumMultiboardProject.system_netlist`` is the public entry point, and
    ``compiler`` compiles each child board project. Without a system document
    the netlist is empty and incomplete and carries ``missing``, the project
    diagnostics that say why.
    """
    if doc is None:
        return MbsSystemNetlist((), (), (), (), (), (), missing, False)
    resolved = tuple(resolutions)
    members = _members(resolved)
    links = build_link_model(doc)
    joined = build_child_joins(doc, links.terminals, members, compiler)
    by_terminal = {join.terminal_ref: join for join in joined.joins}
    terminals = tuple(
        replace(terminal, child_join=by_terminal.get(terminal.ref))
        for terminal in links.terminals
    )
    complete = (
        doc.connectivity_complete
        and not links.diagnostics
        and all(join.status is MbsChildJoinStatus.EXACT for join in joined.joins)
    )
    diagnostics = (
        *doc.diagnostics,
        *(
            diagnostic
            for resolution in resolved
            for diagnostic in resolution.diagnostics
        ),
        *links.diagnostics,
        *joined.diagnostics,
    )
    return MbsSystemNetlist(
        nets=build_system_nets(terminals, links.links, joined.child_nets),
        links=links.links,
        link_groups=links.link_groups,
        terminals=terminals,
        occurrences=_occurrences(doc, members),
        child_nets=joined.child_nets,
        diagnostics=diagnostics,
        connectivity_complete=complete,
    )


__all__ = [
    "MbsChildContributor",
    "MbsChildContributorAliasSource",
    "MbsChildContributorKind",
    "MbsChildJoin",
    "MbsChildJoinReason",
    "MbsChildJoinStatus",
    "MbsChildNet",
    "MbsChildNetAliasSource",
    "MbsChildNetOccurrence",
    "MbsEntryMapping",
    "MbsLink",
    "MbsLinkAliasSource",
    "MbsLinkGroupMapping",
    "MbsLinkKind",
    "MbsLinkNameOrigin",
    "MbsModuleOccurrence",
    "MbsNetAlias",
    "MbsNetAliasOrigin",
    "MbsNetAliasSource",
    "MbsSystemNet",
    "MbsSystemNetlist",
    "MbsTerminal",
    "MbsTerminalAliasSource",
    "SYSTEM_NETLIST_SCHEMA",
    "load_system_netlist_json",
]
