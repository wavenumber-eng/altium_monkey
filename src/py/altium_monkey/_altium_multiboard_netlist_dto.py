"""Adapter from the system netlist model to its generated v1 DTO.

The DTO field names equal the model attribute names; references become Altium
full ids. A system net's index is its position in the DTO ``nets`` list, and
an alias's origin is the tag of its source.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from ._altium_mbsdoc_graph import MbsObjectRef
from ._altium_multiboard_netlist_types import (
    MbsChildContributorAliasSource,
    MbsChildJoin,
    MbsChildNet,
    MbsChildNetAliasSource,
    MbsLink,
    MbsLinkAliasSource,
    MbsLinkGroupMapping,
    MbsModuleOccurrence,
    MbsNetAlias,
    MbsSystemNet,
    MbsTerminal,
    MbsTerminalAliasSource,
)
from .multiboard_contracts.generated import (
    NetlistChildContributor,
    NetlistChildContributorAliasSource,
    NetlistChildJoin,
    NetlistChildNet,
    NetlistChildNetAliasSource,
    NetlistChildNetOccurrence,
    NetlistEntryMapping,
    NetlistLink,
    NetlistLinkAliasSource,
    NetlistLinkGroupMapping,
    NetlistModuleOccurrence,
    NetlistNetAlias,
    NetlistNetAliasSource,
    NetlistSystemNet,
    NetlistTerminal,
    NetlistTerminalAliasSource,
    SystemNetlistV1,
)

if TYPE_CHECKING:
    from .altium_multiboard_netlist import MbsSystemNetlist

SCHEMA = "altium_monkey.multiboard.system_netlist.v1"


def _ids(refs: Iterable[MbsObjectRef]) -> list[str]:
    return [ref.full_id for ref in refs]


def _optional_id(ref: MbsObjectRef | None) -> str | None:
    return None if ref is None else ref.full_id


def _link(link: MbsLink) -> NetlistLink:
    return NetlistLink(
        ref=link.ref.full_id,
        physical_connection_ref=link.physical_connection_ref.full_id,
        link_group_ref=link.link_group_ref.full_id,
        kind=link.kind.value,
        endpoints=_ids(link.endpoints),
        defined_name=link.defined_name,
        derived_name=link.derived_name,
        effective_name=link.effective_name,
        name_origin=link.name_origin.value,
    )


def _link_group(group: MbsLinkGroupMapping) -> NetlistLinkGroupMapping:
    return NetlistLinkGroupMapping(
        link_group_ref=group.link_group_ref.full_id,
        entries=[
            NetlistEntryMapping(
                entry_ref=entry.entry_ref.full_id,
                mapped_pin_count=entry.mapped_pin_count,
                total_pin_count=entry.total_pin_count,
            )
            for entry in group.entries
        ],
    )


def _child_join(join: MbsChildJoin | None) -> NetlistChildJoin | None:
    if join is None:
        return None
    return NetlistChildJoin(
        design_unit=join.design_unit,
        status=join.status.value,
        reason=None if join.reason is None else join.reason.value,
        component_unique_id=join.component_unique_id,
        pin_unique_id_name=join.pin_unique_id_name,
        child_net_ref=join.child_net_ref,
        child_net_name=join.child_net_name,
    )


def _terminal(terminal: MbsTerminal) -> NetlistTerminal:
    return NetlistTerminal(
        ref=terminal.ref.full_id,
        owner_ref=terminal.owner_ref.full_id,
        entry_ref=_optional_id(terminal.entry_ref),
        pin_number=terminal.pin_number,
        pin_name=terminal.pin_name,
        snapshot_name=terminal.snapshot_name,
        resolved_snapshot_name=terminal.resolved_snapshot_name,
        links=_ids(terminal.links),
        child_join=_child_join(terminal.child_join),
    )


def _occurrence(occurrence: MbsModuleOccurrence) -> NetlistModuleOccurrence:
    return NetlistModuleOccurrence(
        module_ref=occurrence.module_ref.full_id,
        designator=occurrence.designator,
        design_unit=occurrence.design_unit,
    )


def _child_net(net: MbsChildNet) -> NetlistChildNet:
    return NetlistChildNet(
        design_unit=net.design_unit,
        ref=net.ref,
        name=net.name,
        name_is_generated=net.name_is_generated,
        pin_count=net.pin_count,
        item_count=net.item_count,
        contributors=[
            NetlistChildContributor(
                kind=contributor.kind.value,
                text=contributor.text,
                document_path=contributor.document_path,
                object_unique_id=contributor.object_unique_id,
            )
            for contributor in net.contributors
        ],
    )


def _alias_source(alias: MbsNetAlias) -> NetlistNetAliasSource:
    source = alias.source
    if isinstance(source, MbsLinkAliasSource):
        return NetlistLinkAliasSource(
            link_ref=source.link_ref.full_id, name_origin=source.name_origin.value
        )
    if isinstance(source, MbsTerminalAliasSource):
        return NetlistTerminalAliasSource(terminal_ref=source.terminal_ref.full_id)
    if isinstance(source, MbsChildNetAliasSource):
        return NetlistChildNetAliasSource(
            design_unit=source.design_unit, child_net_ref=source.child_net_ref
        )
    return _contributor_source(source)


def _contributor_source(
    source: MbsChildContributorAliasSource,
) -> NetlistChildContributorAliasSource:
    return NetlistChildContributorAliasSource(
        design_unit=source.design_unit,
        document_path=source.document_path,
        object_unique_id=source.object_unique_id,
        object_kind=source.object_kind.value,
    )


def _system_net(net: MbsSystemNet) -> NetlistSystemNet:
    return NetlistSystemNet(
        terminals=_ids(net.terminals),
        links=_ids(net.links),
        child_nets=[
            NetlistChildNetOccurrence(
                module_ref=occurrence.module_ref.full_id,
                design_unit=occurrence.design_unit,
                child_net_ref=occurrence.child_net_ref,
            )
            for occurrence in net.child_nets
        ],
        aliases=[
            NetlistNetAlias(name=alias.name, source=_alias_source(alias))
            for alias in net.aliases
        ],
    )


def system_netlist_dto(netlist: MbsSystemNetlist) -> SystemNetlistV1:
    """The generated v1 DTO of ``netlist``."""
    return SystemNetlistV1(
        schema=SCHEMA,
        connectivity_complete=netlist.connectivity_complete,
        nets=[_system_net(net) for net in netlist.nets],
        links=[_link(link) for link in netlist.links],
        link_groups=[_link_group(group) for group in netlist.link_groups],
        terminals=[_terminal(terminal) for terminal in netlist.terminals],
        occurrences=[_occurrence(occurrence) for occurrence in netlist.occurrences],
        child_nets=[_child_net(net) for net in netlist.child_nets],
        diagnostics=[diagnostic.to_dto() for diagnostic in netlist.diagnostics],
    )
