"""Generation-owned proof that a typed parent interface is represented by scalars."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .altium_text_semantics import altium_name_key

if TYPE_CHECKING:
    from ._compiler_source import _CompilerDocumentSource
    from .altium_compiled_design_model import (
        AltiumCompiledDesign,
        AltiumCompiledNet,
        AltiumCompiledNetEndpoint,
    )


@dataclass(frozen=True, slots=True)
class _ParentHarnessLeaf:
    member_path: tuple[str, ...]
    type_path: tuple[str, ...]
    bus_index: int | None


@dataclass(frozen=True, slots=True)
class _ParentHarnessChild:
    uid: str
    occurrence: str
    type_name: str


@dataclass(frozen=True, slots=True)
class _ParentHarnessBoundary:
    logical_key: str
    logical_symbol_key: str
    physical_key: str
    child_physical_key: str
    owner_uid: str
    object_uid: str
    owner_handle: int
    object_handle: int
    occurrence: str
    raw_value: str
    type_name: str
    repeat_value: int | None
    leaves: tuple[_ParentHarnessLeaf, ...]
    children: tuple[_ParentHarnessChild, ...]


def _source_matches(
    boundary: _ParentHarnessBoundary,
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
) -> bool:
    logical = next(
        (row for row in compiled.logical_documents if row.id == boundary.logical_key),
        None,
    )
    if logical is None or not 0 <= logical.ordinal < len(sources):
        return False
    source = sources[logical.ordinal]
    for symbol in source.get_sheet_symbols():
        if (
            id(symbol.record) != boundary.owner_handle
            or symbol.record.unique_id != boundary.owner_uid
        ):
            continue
        for ordinal, entry in zip(
            symbol._source_entry_ordinals, symbol.entries, strict=True
        ):
            if (
                id(entry) == boundary.object_handle
                and entry.unique_id == boundary.object_uid
                and entry.name == boundary.raw_value
                and (
                    not entry.harness_type
                    or all(
                        altium_name_key(leaf.type_path[-1])
                        == altium_name_key(entry.harness_type)
                        for leaf in boundary.leaves
                        if leaf.type_path
                    )
                )
                and boundary.occurrence
                == f"sheet_symbol:{symbol._source_ordinal}:entry:{ordinal}"
            ):
                return True
    return False


def _parent_member(
    endpoint: AltiumCompiledNetEndpoint,
    boundary: _ParentHarnessBoundary,
    leaf: _ParentHarnessLeaf,
) -> bool:
    return (
        endpoint.role == "harness_entry"
        and endpoint.object_id == boundary.object_uid
        and endpoint._source_occurrence_id == boundary.occurrence
        and endpoint._harness_entries_path == leaf.member_path
        and endpoint._bus_signal_index == leaf.bus_index
        and endpoint._repeat_value == boundary.repeat_value
        and bool(endpoint._harness_type_name)
        and altium_name_key(endpoint._harness_type_name)
        == altium_name_key(boundary.type_name)
    )


def _child_member(
    endpoint: AltiumCompiledNetEndpoint,
    boundary: _ParentHarnessBoundary,
    leaf: _ParentHarnessLeaf,
) -> bool:
    return (
        endpoint.role == "harness_entry"
        and endpoint._harness_entries_path == leaf.member_path
        and endpoint._bus_signal_index == leaf.bus_index
        and endpoint._repeat_value is None
        and any(
            endpoint.object_id == child.uid
            and endpoint._source_occurrence_id == child.occurrence
            and bool(child.type_name)
            and altium_name_key(child.type_name) == altium_name_key(boundary.type_name)
            and altium_name_key(endpoint._harness_type_name)
            == altium_name_key(child.type_name)
            for child in boundary.children
        )
    )


def _leaf_has_valid_paths(
    boundary: _ParentHarnessBoundary,
    leaf: _ParentHarnessLeaf,
) -> bool:
    return (
        bool(leaf.member_path)
        and len(leaf.member_path) == len(leaf.type_path)
        and all(bool(value) for value in (*leaf.member_path, *leaf.type_path))
        and altium_name_key(leaf.type_path[-1]) == altium_name_key(boundary.type_name)
    )


def _single_local_net(
    compiled: AltiumCompiledDesign,
    physical_key: str,
    boundary: _ParentHarnessBoundary,
    leaf: _ParentHarnessLeaf,
    *,
    is_parent: bool,
) -> AltiumCompiledNet | None:
    matcher = _parent_member if is_parent else _child_member
    matches = [
        row
        for row in compiled.nets
        if row.scope == "physical_local"
        and row.physical_document_ids == (physical_key,)
        and any(matcher(endpoint, boundary, leaf) for endpoint in row.endpoints)
    ]
    return matches[0] if len(matches) == 1 else None


def _leaf_represented(
    compiled: AltiumCompiledDesign,
    boundary: _ParentHarnessBoundary,
    leaf: _ParentHarnessLeaf,
) -> bool:
    if not _leaf_has_valid_paths(boundary, leaf):
        return False
    parent = _single_local_net(
        compiled, boundary.physical_key, boundary, leaf, is_parent=True
    )
    child = _single_local_net(
        compiled, boundary.child_physical_key, boundary, leaf, is_parent=False
    )
    if parent is None or child is None:
        return False
    links = [
        row
        for row in compiled.nets
        if row.scope == "inter_sheet_link"
        and row.parent_net_id == parent.id
        and row.child_net_id == child.id
        and row._hierarchy_match_kind == "harness_name"
        and any(
            entry.uid in row._hierarchy_child_object_ids for entry in boundary.children
        )
    ]
    if len(links) != 1:
        return False
    joined = [
        row
        for row in compiled.nets
        if row.scope == "compiled_flat"
        and row.terminals
        and parent.id in row.source_net_ids
        and child.id in row.source_net_ids
        and links[0].id in row.link_ids
    ]
    return len(joined) == 1


def _net_contributor_uids(net: AltiumCompiledNet) -> set[str] | None:
    if (
        net.terminals
        or net.scope != "compiled_flat"
        or len(net.physical_document_ids) != 1
        or len(net.source_net_ids) != 1
        or not net.items
        or net.link_ids
    ):
        return None
    if any(
        item.kind != "sheet_entry"
        or not item.removed
        or not item.object_id
        or item.physical_document_id != net.physical_document_ids[0]
        for item in net.items
    ):
        return None
    contributor_uids = {item.object_id for item in net.items}
    if any(
        endpoint.role != "sheet_entry"
        or endpoint.object_id not in contributor_uids
        or endpoint._harness_entries_path
        for endpoint in net.endpoints
    ):
        return None
    return contributor_uids


def _original_local_net_matches(
    original: AltiumCompiledNet | None,
    net: AltiumCompiledNet,
) -> bool:
    return (
        original is not None
        and original.scope == "physical_local"
        and original.physical_document_ids == net.physical_document_ids
        and not original.terminals
        and original.items == net.items
        and original.endpoints == net.endpoints
    )


def _matching_boundaries(
    compiled: AltiumCompiledDesign,
    net: AltiumCompiledNet,
    original: AltiumCompiledNet,
    contributor_uids: set[str],
) -> list[_ParentHarnessBoundary]:
    return [
        row
        for row in compiled._parent_harness_boundaries
        if row.physical_key == net.physical_document_ids[0]
        and row.object_uid in contributor_uids
        and any(
            endpoint.role == "sheet_entry"
            and endpoint.object_id == row.object_uid
            and endpoint._source_occurrence_id == row.occurrence
            and not endpoint._harness_entries_path
            for endpoint in original.endpoints
        )
    ]


def _boundary_is_represented(
    compiled: AltiumCompiledDesign,
    boundary: _ParentHarnessBoundary,
    sources: Sequence[_CompilerDocumentSource],
) -> bool:
    if (
        not boundary.type_name
        or not boundary.children
        or not boundary.leaves
        or len(set(boundary.leaves)) != len(boundary.leaves)
    ):
        return False
    child = next(
        (
            row
            for row in compiled.physical_documents
            if row.id == boundary.child_physical_key
        ),
        None,
    )
    if (
        child is None
        or child.parent_id != boundary.physical_key
        or child._managed_repeat_channel_value != boundary.repeat_value
    ):
        return False
    has_symbol = any(
        symbol.owner_physical_document_id == boundary.physical_key
        and symbol.child_physical_document_id == boundary.child_physical_key
        and symbol.source_object_id == boundary.owner_uid
        for symbol in compiled.physical_sheet_symbols
    )
    if (
        not has_symbol
        or not _source_matches(boundary, compiled, sources)
        or any(
            not _leaf_represented(compiled, boundary, leaf) for leaf in boundary.leaves
        )
    ):
        return False
    expected = {(leaf.member_path, leaf.bus_index) for leaf in boundary.leaves}
    observed = {
        (endpoint._harness_entries_path, endpoint._bus_signal_index)
        for row in compiled.nets
        if row.scope == "physical_local"
        and row.physical_document_ids == (boundary.physical_key,)
        for endpoint in row.endpoints
        if endpoint.role == "harness_entry"
        and endpoint.object_id == boundary.object_uid
        and endpoint._source_occurrence_id == boundary.occurrence
        and endpoint._repeat_value == boundary.repeat_value
    }
    return expected == observed


def _parent_interface_is_represented(
    compiled: AltiumCompiledDesign,
    net: AltiumCompiledNet,
    sources: Sequence[_CompilerDocumentSource],
) -> bool:
    """Exclude only a source-proved whole carrier, keeping every scalar impact."""
    contributor_uids = _net_contributor_uids(net)
    if contributor_uids is None:
        return False
    original = next(
        (row for row in compiled.nets if row.id == net.source_net_ids[0]), None
    )
    if original is None:
        return False
    boundaries = _matching_boundaries(compiled, net, original, contributor_uids)
    if {row.object_uid for row in boundaries} != contributor_uids:
        return False
    if not _placements_covered(compiled, boundaries):
        return False
    if not _original_local_net_matches(original, net):
        return False
    return bool(boundaries) and all(
        _boundary_is_represented(compiled, boundary, sources)
        for boundary in boundaries
    )


def _placements_covered(
    compiled: AltiumCompiledDesign, boundaries: Sequence[_ParentHarnessBoundary]
) -> bool:
    groups: dict[tuple[int, int], list[_ParentHarnessBoundary]] = {}
    for boundary in boundaries:
        groups.setdefault((boundary.owner_handle, boundary.object_handle), []).append(
            boundary
        )
    for group in groups.values():
        boundary = group[0]
        if any(row.logical_symbol_key != boundary.logical_symbol_key for row in group):
            return False
        actual = [
            row.child_physical_document_id
            for row in compiled.physical_sheet_symbols
            if row.owner_physical_document_id == boundary.physical_key
            and row.source_object_id == boundary.owner_uid
            and row.logical_sheet_symbol_id == boundary.logical_symbol_key
        ]
        observed = [row.child_physical_key for row in group]
        if (
            not actual
            or len(set(actual)) != len(actual)
            or len(set(observed)) != len(observed)
            or set(actual) != set(observed)
        ):
            return False
    return bool(groups)
