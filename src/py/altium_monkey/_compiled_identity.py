"""Private source-backed identity proof for nonempty compiled partitions."""

from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cmp_to_key
from types import MappingProxyType
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

from ._compiled_terminal_trace import (
    _CompiledTerminalTrace,
    _ComponentBodyBinding,
    _FlatPartitionProof,
    _SourceIsland,
)
from ._compiler_source import _CompilerDocumentSource
from ._prjpcb_documents import (
    collect_compile_documents,
    host_document_path,
    project_reference_identity,
)
from ._sheet_unique_id import (
    ProjectDocumentId,
    document_full_path,
    is_schematic_document,
    project_document_ids,
    relative_seed,
    sheet_unique_id,
)
from .altium_compiled_design_model import (
    AltiumCompiledDesign,
    AltiumCompiledPhysicalDocument,
    AltiumCompiledSheetSymbol,
)
from .altium_design_compiler import (
    _managed_document_name_compare,
    _repeat_channel_values,
)

if TYPE_CHECKING:
    from .altium_prjpcb import AltiumPrjPcb


@dataclass(frozen=True, slots=True)
class _IdentityGap:
    owner_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class _SourceStep:
    sheet_symbol_key: str
    raw_repeat_value: int | None
    child_document_key: str


@dataclass(frozen=True, slots=True)
class _DocumentAddress:
    root_document_key: str
    steps: tuple[_SourceStep, ...] = ()


@dataclass(frozen=True, slots=True)
class _DesignIdentityProof:
    component_ids: Mapping[str, str]
    terminal_ids: Mapping[tuple[str, str], str]
    net_ids: Mapping[str, str]
    gaps: tuple[_IdentityGap, ...]


def _canonical_id(scope: str, kind: str, value: object) -> str:
    basis = json.dumps(
        ("altium.design.identity.c0", scope, kind, value),
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return str(uuid5(NAMESPACE_URL, basis))


def _sheet_unique_ids(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    project: AltiumPrjPcb | None,
) -> dict[str, str]:
    """Each logical document's UniqueID as Altium assigns it on project load.

    Altium hands each sheet it loads its own project block
    (Altium's unique id repair: the sheet's project unique id, and as the seed
    the sheet's file path relative to the project file, for a sheet
    path built from the project folder). Monkey finds that block by file
    identity, so a short (8.3) name, a junction or a long name of the same
    folder give the same IDs; the seed keeps the project's own spelling.
    """
    folder = ""
    project_dir = None
    registered: dict[str, tuple[str, str]] = {}
    project_ids: frozenset[str] = frozenset()
    if project is not None and project.filepath is not None:
        project_dir = project.filepath.parent
        folder = _windows_path(project_reference_identity(str(project_dir)))
        blocks = collect_compile_documents(project._source_lines, project_dir)
        # Managed device sheets follow the documents, as the native reader lists them.
        ordered = [
            ProjectDocumentId(block.path, block.unique_id)
            for device in (False, True)
            for block in blocks
            if block.device_sheet is device
        ]
        ids = project_document_ids(ordered, folder)
        project_ids = frozenset(
            unique_id
            for document, unique_id in zip(ordered, ids, strict=True)
            if unique_id and is_schematic_document(document.path)
        )
        for document, unique_id in zip(ordered, ids, strict=True):
            registered.setdefault(
                _file_identity_key(host_document_path(project_dir, document.path)),
                (document.path, unique_id),
            )
    keys: dict[str, str] = {}
    for row in compiled.logical_documents:
        if not 0 <= row.ordinal < len(sources):
            continue
        document = sources[row.ordinal]._document
        if document.filepath is None:
            continue
        found = registered.get(_file_identity_key(document.filepath))
        if found is None and project_dir is not None:
            # A sheet outside the project's blocks, relative to the project
            # folder when both are spelled as the same files are.
            path = _windows_path(_safe_realpath(document.filepath))
            seed = relative_seed(path, _windows_path(_safe_realpath(project_dir)))
            unique_id = ""
        elif found is None:
            path = _windows_path(project_reference_identity(str(document.filepath)))
            seed, unique_id = relative_seed(path, folder), ""
        else:
            seed = relative_seed(document_full_path(found[0], folder), folder)
            unique_id = found[1]
        keys[row.id] = sheet_unique_id(
            unique_id, document._file_unique_id or "", seed, project_ids
        )
    return keys


def _windows_path(identity: str) -> str:
    return identity.replace("/", "\\")


def _safe_realpath(path: os.PathLike[str] | str) -> str:
    try:
        return os.path.realpath(path)
    except OSError:
        return os.path.abspath(path)


def _file_identity_key(path: os.PathLike[str] | str) -> str:
    """One key per file, ignoring case: its final path, with short (8.3)
    names expanded and junctions and links followed."""
    return os.path.normcase(_safe_realpath(path)).casefold()


def _document_keys(
    compiled: AltiumCompiledDesign, sheet_ids: Mapping[str, str]
) -> tuple[dict[str, str], list[_IdentityGap]]:
    keys = {
        row.id: sheet_ids[row.id]
        for row in compiled.logical_documents
        if row.id in sheet_ids
    }
    counts = Counter(keys.values())
    gaps: list[_IdentityGap] = []
    valid: dict[str, str] = {}
    for row in compiled.logical_documents:
        key = keys.get(row.id, "")
        if not key or counts[key] != 1:
            gaps.append(
                _IdentityGap(
                    row.id, "document source identity unavailable or duplicated"
                )
            )
        else:
            valid[row.id] = key
    return valid, gaps


def _raw_repeat_values(
    compiled: AltiumCompiledDesign,
) -> dict[tuple[str, str, int], int]:
    # Reuse the exact compiler operation and inputs, then invert only bijective
    # source expansions. Managed values themselves are not stable source keys.
    return _repeat_channel_values(
        compiled.sheet_symbols,
        new_indexing=compiled.options.new_indexing_of_sheet_symbols,
        parent_rank_by_logical_id={
            document.id: rank
            for rank, document in enumerate(
                sorted(
                    compiled.logical_documents,
                    key=cmp_to_key(_managed_document_name_compare),
                )
            )
        },
    )


def _parent_symbol(
    compiled: AltiumCompiledDesign,
    physical: AltiumCompiledPhysicalDocument,
) -> AltiumCompiledSheetSymbol | _IdentityGap:
    parent = next(
        (row for row in compiled.physical_documents if row.id == physical.parent_id),
        None,
    )
    symbol = next(
        (
            row
            for row in compiled.sheet_symbols
            if row.id == physical.parent_sheet_symbol_id
        ),
        None,
    )
    if (
        parent is None
        or symbol is None
        or symbol.logical_document_id != parent.logical_document_id
    ):
        return _IdentityGap(physical.id, "hierarchy parent source unavailable")
    return symbol


def _source_symbol(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    physical: AltiumCompiledPhysicalDocument,
) -> AltiumCompiledSheetSymbol | _IdentityGap:
    symbol = _parent_symbol(compiled, physical)
    if isinstance(symbol, _IdentityGap):
        return symbol
    logical = next(
        row
        for row in compiled.logical_documents
        if row.id == symbol.logical_document_id
    )
    if not 0 <= logical.ordinal < len(sources):
        return _IdentityGap(physical.id, "hierarchy source registration unavailable")
    matches = [
        row
        for row in sources[logical.ordinal].get_sheet_symbols()
        if row.unique_id == symbol.source_object_id
    ]
    if (
        not symbol.source_object_id
        or len(matches) != 1
        or physical._managed_parent_sheet_symbol_source_id != symbol.source_object_id
    ):
        return _IdentityGap(
            physical.id, "sheet symbol source identity unavailable or duplicated"
        )
    return symbol


def _raw_repeat_value(
    physical: AltiumCompiledPhysicalDocument,
    symbol: AltiumCompiledSheetSymbol,
    repeat_values: Mapping[tuple[str, str, int], int],
) -> int | None | _IdentityGap:
    if physical._managed_parent_from_repeat_sheet_symbol:
        candidates = [
            raw
            for (symbol_key, child_key, raw), managed in repeat_values.items()
            if symbol_key == symbol.id
            and child_key == physical.logical_document_id
            and managed == physical._managed_repeat_channel_value
        ]
        if len(candidates) != 1:
            return _IdentityGap(
                physical.id, "raw repeat source identity unavailable or ambiguous"
            )
        return candidates[0]
    elif symbol.is_repeat:
        return _IdentityGap(physical.id, "repeat occurrence source inconsistent")
    return None


def _hierarchy_step(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    physical: AltiumCompiledPhysicalDocument,
    documents: Mapping[str, str],
    repeat_values: Mapping[tuple[str, str, int], int],
) -> _SourceStep | _IdentityGap:
    symbol = _source_symbol(compiled, sources, physical)
    if isinstance(symbol, _IdentityGap):
        return symbol
    raw_value = _raw_repeat_value(physical, symbol, repeat_values)
    if isinstance(raw_value, _IdentityGap):
        return raw_value
    child_key = documents.get(physical.logical_document_id)
    if child_key is None:
        return _IdentityGap(physical.id, "child document source identity unavailable")
    return _SourceStep(symbol.source_object_id, raw_value, child_key)


def _document_addresses(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    documents: Mapping[str, str],
) -> tuple[dict[str, _DocumentAddress], list[_IdentityGap]]:
    physical = {row.id: row for row in compiled.physical_documents}
    repeat_values = _raw_repeat_values(compiled)
    addresses: dict[str, _DocumentAddress] = {}

    def resolve(key: str, ancestors: frozenset[str]) -> _DocumentAddress | _IdentityGap:
        if key in ancestors:
            return _IdentityGap(key, "hierarchy source cycle")
        if key in addresses:
            return addresses[key]
        row = physical.get(key)
        if row is None or row.logical_document_id not in documents:
            return _IdentityGap(key, "document occurrence source unavailable")
        if row.parent_id is None:
            address = _DocumentAddress(documents[row.logical_document_id])
        else:
            parent = resolve(row.parent_id, ancestors | {key})
            if isinstance(parent, _IdentityGap):
                return parent
            step = _hierarchy_step(compiled, sources, row, documents, repeat_values)
            if isinstance(step, _IdentityGap):
                return step
            address = _DocumentAddress(parent.root_document_key, (*parent.steps, step))
        addresses[key] = address
        return address

    gaps: list[_IdentityGap] = []
    for key in physical:
        result = resolve(key, frozenset())
        if isinstance(result, _IdentityGap):
            gaps.append(result)
    counts = Counter(addresses.values())
    for key, address in tuple(addresses.items()):
        if counts[address] != 1:
            del addresses[key]
            gaps.append(
                _IdentityGap(key, "document occurrence source identity duplicated")
            )
    return addresses, gaps


def _body_address(
    body: _ComponentBodyBinding,
    addresses: Mapping[str, _DocumentAddress],
) -> str | _IdentityGap:
    address = addresses.get(body.physical_document_key)
    if address is None or not body.source_component_key:
        return _IdentityGap(
            body.compiled_component_key, "component body source address unavailable"
        )
    basis = (
        address.root_document_key,
        tuple(
            (step.sheet_symbol_key, step.raw_repeat_value, step.child_document_key)
            for step in address.steps
        ),
        body.source_component_key,
    )
    return json.dumps(basis, separators=(",", ":"))


def _duplicate_body_keys(bodies: Mapping[str, list[str]]) -> set[str]:
    counts = Counter(value for group in bodies.values() for value in group)
    return {
        key
        for key, group in bodies.items()
        if any(counts[value] != 1 for value in group)
    }


def _component_ids(
    scope: str,
    trace: _CompiledTerminalTrace,
    addresses: Mapping[str, _DocumentAddress],
) -> tuple[dict[str, str], list[_IdentityGap]]:
    bodies: dict[str, list[str]] = defaultdict(list)
    invalid = {gap.owner_key for gap in trace.gaps}
    gaps: list[_IdentityGap] = []
    for body in trace.bodies:
        basis = _body_address(body, addresses)
        if isinstance(basis, _IdentityGap):
            invalid.add(body.compiled_component_key)
            gaps.append(basis)
            continue
        bodies[body.compiled_component_key].append(basis)
    for key in sorted(_duplicate_body_keys(bodies)):
        invalid.add(key)
        gaps.append(_IdentityGap(key, "component body source identity duplicated"))
    return {
        key: _canonical_id(scope, "component", sorted(group))
        for key, group in bodies.items()
        if key not in invalid
    }, gaps


def _island_id(
    scope: str, island: _SourceIsland, addresses: Mapping[str, _DocumentAddress]
) -> str | None:
    """A flat net with no pin is identified by its source objects."""
    basis: list[str] = []
    for physical, kind, key in island.members:
        address = addresses.get(physical)
        if address is None:
            return None
        steps = tuple(
            (step.sheet_symbol_key, step.raw_repeat_value, step.child_document_key)
            for step in address.steps
        )
        basis.append(
            json.dumps(
                (address.root_document_key, steps, kind, key), separators=(",", ":")
            )
        )
    value: tuple[object, ...] = ("source_island", sorted(basis))
    if island.signal:
        value = (*value, island.signal)
    return _canonical_id(scope, "net", value)


def _hidden_pin_terminals(
    definition_scope: str,
    partitions: _FlatPartitionProof,
    components: Mapping[str, str],
    terminals: dict[tuple[str, str], str],
) -> list[_IdentityGap]:
    """A hidden pin with no hidden net name is a terminal in no net."""
    gaps: list[_IdentityGap] = []
    for net_key, members in partitions.hidden_pins.items():
        if any(component not in components for component, _ in members):
            gaps.append(_IdentityGap(net_key, "terminal source identity incomplete"))
            continue
        for component, designation in members:
            terminals[(component, designation)] = _canonical_id(
                definition_scope, "terminal", (components[component], designation)
            )
    return gaps


def _prove_design_identity(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    trace: _CompiledTerminalTrace,
    partitions: _FlatPartitionProof,
    *,
    definition_scope: str,
    project: AltiumPrjPcb | None,
) -> _DesignIdentityProof:
    """Allocate checked source identities within an explicit caller-owned scope."""
    if not definition_scope:
        raise ValueError("Design identity scope must be nonempty")
    documents, gaps = _document_keys(
        compiled, _sheet_unique_ids(compiled, sources, project)
    )
    addresses, address_gaps = _document_addresses(compiled, sources, documents)
    components, component_gaps = _component_ids(definition_scope, trace, addresses)
    terminals: dict[tuple[str, str], str] = {}
    nets: dict[str, str] = {}
    for net_key, members in partitions.partitions.items():
        if any(component not in components for component, _ in members):
            gaps.append(
                _IdentityGap(net_key, "net terminal source identity incomplete")
            )
            continue
        member_ids: list[str] = []
        for member in sorted(members):
            component, designation = member
            terminal_id = _canonical_id(
                definition_scope, "terminal", (components[component], designation)
            )
            terminals[member] = terminal_id
            member_ids.append(terminal_id)
        nets[net_key] = _canonical_id(definition_scope, "net", sorted(member_ids))
    gaps.extend(
        _hidden_pin_terminals(definition_scope, partitions, components, terminals)
    )
    for net_key, island in partitions.islands.items():
        island_id = _island_id(definition_scope, island, addresses)
        if island_id is None:
            gaps.append(_IdentityGap(net_key, "net source island identity incomplete"))
        else:
            nets[net_key] = island_id
    return _DesignIdentityProof(
        MappingProxyType(components),
        MappingProxyType(terminals),
        MappingProxyType(nets),
        tuple((*gaps, *address_gaps, *component_gaps)),
    )
