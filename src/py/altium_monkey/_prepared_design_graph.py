"""Read-only compiler-to-structural-graph standup for one prepared Design."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

from ._compiled_identity import _DesignIdentityProof, _prove_design_identity

from ._compiled_source_trace import (
    _CompiledSourceTrace,
    _FieldOccurrence,
    _SourceFieldKey,
    _trace_compiled_source_fields,
)
from ._compiled_terminal_trace import (
    _CompiledTerminalTrace,
    _FlatPartitionProof,
    _TerminalBinding,
    _prove_flat_terminal_partitions,
    _trace_compiled_terminals,
)
from ._compiler_source import _CompilerDocumentSource
from ._net_bridges import _bridge_kind, _bridged_groups, _net_bridge
from ._structural_graph import (
    _Definition,
    _Instance,
    _Member,
    _Net,
    _StructuralGraph,
    _Terminal,
)
from .altium_compiled_design_model import AltiumCompiledDesign
from .altium_design import AltiumDesign


def _terminal_key(component_key: str, designation: str) -> str:
    # An unambiguous snapshot-local pair, not a durable identity allocator.
    return json.dumps((component_key, designation), separators=(",", ":"))


def _definition_from_partitions(
    definition_ref: str,
    compiled: AltiumCompiledDesign,
    proof: _FlatPartitionProof,
) -> _Definition:
    members = sorted(
        {
            member
            for groups in (proof.partitions, proof.hidden_pins)
            for group in groups.values()
            for member in group
        }
    )
    terminals = tuple(
        _Terminal(_terminal_key(component, designation), component)
        for component, designation in members
    )
    nets = tuple(
        _Net(
            net.id,
            tuple(
                _Member(terminal_ref=_terminal_key(component, designation))
                for component, designation in sorted(
                    proof.partitions.get(net.id, frozenset())
                )
            ),
            net.name,
        )
        for net in compiled.nets
        if net.id in proof.partitions or net.id in proof.islands
    )
    return _Definition(
        definition_ref,
        tuple(_Instance(component.id) for component in compiled.components),
        terminals,
        nets,
    )


@dataclass(frozen=True, slots=True)
class _PreparedDesignGraph:
    definition: _Definition
    graph: _StructuralGraph
    terminal_trace: _CompiledTerminalTrace
    source_trace: _CompiledSourceTrace
    partition_proof: _FlatPartitionProof
    native_net_keys: Mapping[str, str]
    identity_proof: _DesignIdentityProof | None = None

    def pins_for_net(self, net_ref: str) -> tuple[_TerminalBinding, ...]:
        """Return all admitted drawn contacts for one projected flat net."""
        self.graph.terminals_of(self.definition.id, net_ref)
        native_key = self.native_net_keys[net_ref]
        return tuple(
            row
            for row in self.terminal_trace.terminals
            if row.compiled_scope == "compiled_flat"
            and row.compiled_net_key == native_key
        )

    def fields_for_net(self, net_ref: str) -> tuple[_FieldOccurrence, ...]:
        """Return retained exact source fields, without asserting naming winners."""
        self.graph.terminals_of(self.definition.id, net_ref)
        return self.source_trace.for_net(self.native_net_keys[net_ref])

    def nets_for_field(self, field: _SourceFieldKey) -> tuple[str, ...]:
        """Derive impacts from the same projected net/source associations."""
        self.source_trace.source_field(field)
        return tuple(
            net.id
            for net in self.definition.nets
            if any(row.field == field for row in self.fields_for_net(net.id))
        )


def _prepared_sources(design: AltiumDesign) -> tuple[_CompilerDocumentSource, ...]:
    registered: Sequence[object] = design._compiled_source_documents
    sources: list[_CompilerDocumentSource] = []
    for source in registered:
        if not isinstance(source, _CompilerDocumentSource):
            raise TypeError("prepared compiler source registration has an invalid type")
        sources.append(source)
    return tuple(sources)


def _prepare_design_graph(
    design: AltiumDesign, *, definition_ref: str
) -> _PreparedDesignGraph:
    """Project checked flat partitions using private snapshot-local keys."""
    compiled = design.compile()
    sources = _prepared_sources(design)
    terminal_trace = _trace_compiled_terminals(compiled, sources)
    source_trace = _trace_compiled_source_fields(compiled, sources)
    proof = _prove_flat_terminal_partitions(compiled, terminal_trace, sources)
    definition = _definition_from_partitions(definition_ref, compiled, proof)
    return _PreparedDesignGraph(
        definition,
        _StructuralGraph((definition,)),
        terminal_trace,
        source_trace,
        proof,
        MappingProxyType({net.id: net.id for net in definition.nets}),
    )


def _canonical_definition(
    scope: str,
    compiled: AltiumCompiledDesign,
    partitions: _FlatPartitionProof,
    identity: _DesignIdentityProof,
) -> _Definition:
    definition = _canonical_membership(scope, compiled, partitions, identity)
    designations = {
        key: designation for (_, designation), key in identity.terminal_ids.items()
    }
    components = {row.id: row for row in compiled.components}
    bridges = tuple(
        _net_bridge(
            definition,
            instance,
            components[native].physical_designator,
            kind,
            designations,
        )
        # Instance order: the instances follow the same identity map.
        for native, instance in identity.component_ids.items()
        if native in components
        and (kind := _bridge_kind(components[native].component_kind_value)) is not None
    )
    return replace(
        definition,
        net_bridges=bridges,
        bridged_groups=_bridged_groups(definition.nets, bridges),
    )


def _canonical_membership(
    scope: str,
    compiled: AltiumCompiledDesign,
    partitions: _FlatPartitionProof,
    identity: _DesignIdentityProof,
) -> _Definition:
    return _Definition(
        scope,
        tuple(_Instance(key) for key in identity.component_ids.values()),
        tuple(
            _Terminal(key, identity.component_ids[component])
            for (component, _), key in identity.terminal_ids.items()
        ),
        tuple(
            _Net(
                identity.net_ids[net.id],
                tuple(
                    _Member(terminal_ref=identity.terminal_ids[member])
                    for member in sorted(partitions.partitions.get(net.id, frozenset()))
                ),
                net.name,
            )
            for net in compiled.nets
            if net.id in identity.net_ids
        ),
    )


def _prepare_canonical_design_graph(
    design: AltiumDesign, *, definition_scope: str
) -> _PreparedDesignGraph:
    """Join checked private identities to the same native source evidence."""
    compiled = design.compile()
    sources = _prepared_sources(design)
    terminal_trace = _trace_compiled_terminals(compiled, sources)
    source_trace = _trace_compiled_source_fields(compiled, sources)
    partitions = _prove_flat_terminal_partitions(compiled, terminal_trace, sources)
    identity = _prove_design_identity(
        compiled,
        sources,
        terminal_trace,
        partitions,
        definition_scope=definition_scope,
        project=design.project,
    )
    definition = _canonical_definition(definition_scope, compiled, partitions, identity)
    return _PreparedDesignGraph(
        definition,
        _StructuralGraph((definition,)),
        terminal_trace,
        source_trace,
        partitions,
        MappingProxyType(
            {canonical: native for native, canonical in identity.net_ids.items()}
        ),
        identity,
    )
