"""Admit unique native selectors while preserving independent electrical facts."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from msgspec.structs import replace

from .sch_compiled_design.generated import (
    Ambiguous,
    AmbiguousEndpoint,
    ExactNet,
    LinkEndpoint,
    LocalIssue,
    PresentEndpoint,
    PhysicalConnection,
    SystemEntry,
    SystemLink,
    SystemConnection,
    SystemModule,
    SystemObjectKind,
    SystemPin,
    SystemSource,
    SystemSourceKey,
)

type SourceAddress = tuple[str, SystemObjectKind, tuple[int, ...]]


def source_address(key: SystemSourceKey) -> SourceAddress:
    return key.document_path, key.object_kind, tuple(key.owner_path)


def admit_system_source(
    source: SystemSource,
    pin_owners: Mapping[SourceAddress, SourceAddress],
) -> SystemSource:
    """Omit every collision and diagnose dependent associations; never pick a row."""
    rejected, issues = _duplicate_sources(source)
    modules, connections, owners = _admit_owners(source, rejected)
    entries = _admit_entries(source.entries, owners, rejected, issues)
    entry_addresses = {source_address(row.source_key) for row in entries}
    pins = _admit_pins(
        source.pins, pin_owners, owners, entry_addresses, rejected, issues
    )
    pin_addresses = {source_address(row.source_key) for row in pins}
    connection_addresses = {source_address(row.source_key) for row in connections}
    physical_connections = _admit_physicals(
        source.physical_connections, connection_addresses, rejected, issues
    )
    physical_addresses = {
        source_address(row.source_key) for row in physical_connections
    }
    links = _admit_links(
        source.links, physical_addresses, pin_addresses, rejected, issues
    )
    return replace(
        source,
        modules=modules,
        connections=connections,
        entries=entries,
        pins=pins,
        physical_connections=physical_connections,
        links=links,
        issues=issues,
    )


def _duplicate_sources(
    source: SystemSource,
) -> tuple[set[SourceAddress], list[LocalIssue]]:
    keys = [
        row.source_key
        for rows in (
            source.modules,
            source.entries,
            source.pins,
            source.connections,
            source.physical_connections,
            source.links,
        )
        for row in rows
    ]
    counts = Counter(source_address(key) for key in keys)
    rejected = {address for address, count in counts.items() if count > 1}
    witnesses = {source_address(key): key for key in keys}
    issues = [
        *source.issues,
        *(
            LocalIssue(
                source_key=witnesses[address],
                reason="Native source selector is ambiguous; every colliding row omitted",
            )
            for address in sorted(rejected)
        ),
    ]
    return rejected, issues


def _unavailable(key: SystemSourceKey, issues: list[LocalIssue]) -> None:
    issues.append(
        LocalIssue(
            source_key=key, reason="Native source ancestor is unavailable or ambiguous"
        )
    )


def _admit_owners(
    source: SystemSource,
    rejected: set[SourceAddress],
) -> tuple[list[SystemModule], list[SystemConnection], set[SourceAddress]]:
    modules = [
        row for row in source.modules if source_address(row.source_key) not in rejected
    ]
    connections = [
        row
        for row in source.connections
        if source_address(row.source_key) not in rejected
    ]
    owners = {source_address(row.source_key) for row in [*modules, *connections]}
    return modules, connections, owners


def _admit_entries(
    candidates: list[SystemEntry],
    owners: set[SourceAddress],
    rejected: set[SourceAddress],
    issues: list[LocalIssue],
) -> list[SystemEntry]:
    entries: list[SystemEntry] = []
    for row in candidates:
        if source_address(row.source_key) in rejected:
            continue
        if source_address(row.owner_source_key) not in owners:
            _unavailable(row.source_key, issues)
            continue
        entries.append(row)
    return entries


def _admit_pins(
    candidates: list[SystemPin],
    pin_owners: Mapping[SourceAddress, SourceAddress],
    owners: set[SourceAddress],
    entry_addresses: set[SourceAddress],
    rejected: set[SourceAddress],
    issues: list[LocalIssue],
) -> list[SystemPin]:
    pins: list[SystemPin] = []
    for row in candidates:
        address = source_address(row.source_key)
        if address in rejected:
            continue
        if pin_owners.get(address) not in owners:
            _unavailable(row.source_key, issues)
            continue
        if (
            row.entry_source_key is not None
            and source_address(row.entry_source_key) not in entry_addresses
        ):
            issues.append(
                LocalIssue(
                    source_key=row.source_key,
                    reason="Effective native entry selector is unavailable or ambiguous",
                )
            )
            row = replace(row, entry_source_key=None)
        pins.append(row)
    return pins


def _admit_physicals(
    candidates: list[PhysicalConnection],
    connection_addresses: set[SourceAddress],
    rejected: set[SourceAddress],
    issues: list[LocalIssue],
) -> list[PhysicalConnection]:
    physical_connections: list[PhysicalConnection] = []
    for row in candidates:
        if source_address(row.source_key) in rejected:
            continue
        if source_address(row.connection_source_key) not in connection_addresses:
            _unavailable(row.source_key, issues)
            continue
        physical_connections.append(row)
    return physical_connections


def _admit_links(
    candidates: list[SystemLink],
    physical_addresses: set[SourceAddress],
    pin_addresses: set[SourceAddress],
    rejected: set[SourceAddress],
    issues: list[LocalIssue],
) -> list[SystemLink]:
    links: list[SystemLink] = []
    for row in candidates:
        if source_address(row.source_key) in rejected:
            continue
        if source_address(row.physical_connection_source_key) not in physical_addresses:
            _unavailable(row.source_key, issues)
            continue
        links.append(_admit_link_slots(row, pin_addresses, issues))
    return links


def _admit_link_slots(
    row: SystemLink,
    pin_addresses: set[SourceAddress],
    issues: list[LocalIssue],
) -> SystemLink:
    endpoints: list[LinkEndpoint] = []
    ambiguous = False
    for side in row.endpoints:
        if (
            isinstance(side, PresentEndpoint)
            and source_address(side.source_key) not in pin_addresses
        ):
            ambiguous = True
            issues.append(
                LocalIssue(
                    source_key=side.source_key,
                    reason="Link pin selector is unavailable or ambiguous",
                )
            )
            endpoints.append(
                AmbiguousEndpoint(
                    source_pin_id=side.source_key.owner_path[-1],
                    reason="Native pin selector is ambiguous",
                )
            )
        else:
            endpoints.append(side)
    if ambiguous:
        binding = row.system_net_binding
        if isinstance(binding, ExactNet):
            binding = Ambiguous(reason="Link source dependency is ambiguous")
        return replace(row, endpoints=endpoints, system_net_binding=binding)
    return row
