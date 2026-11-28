"""One compiler generation for exact connector, net and authored-field queries."""

from __future__ import annotations

from dataclasses import dataclass, replace
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ._compilation_file import _OwnedDesignContext
    from .altium_compilation import AltiumCompilation
    from .altium_compiled_view import AltiumCompiledView
    from .altium_schematic_contract import SchematicContractLimits
    from .altium_schematic_graphics import PreparedSchematicGraphics
    from .altium_schematic_text import SchematicTextRecord

from ._altium_multiboard_child_join import _ChildIndex, _compiled_child
from ._prepared_design_graph import _prepare_canonical_design_graph
from ._prepared_design_graph import _PreparedDesignGraph
from ._compiled_terminal_trace import _TerminalBinding
from .altium_design import AltiumDesign
from .altium_compiled_design_model import AltiumCompiledComponent
from .altium_compiled_design_model import AltiumCompiledDesign
from .altium_schematic_refactor import (
    AltiumSchematicSourceField,
    AltiumSchematicSourceTrace,
    _source_trace_from_prepared,
    _source_paths,
)
from .altium_structural_graph import AltiumStructuralGraph


@dataclass(frozen=True, slots=True)
class AltiumDesignEndpointSelector:
    """Registered document ID, connector DM_UniqueId and pin UniqueIdName."""

    document_uid: str
    component_uid: str
    pin_uid: str


@dataclass(frozen=True, slots=True)
class AltiumDesignEndpoint:
    """An exact pin can lack admitted canonical net membership; reason says why."""

    selector: AltiumDesignEndpointSelector
    status: Literal["exact", "unresolved", "ambiguous"]
    terminal_id: str | None = None
    net_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AltiumSchematicPinSource:
    """One admitted drawn contact behind a canonical physical pin.

    Source UIDs are native evidence; canonical IDs belong to the prepared
    definition. Multipart bodies and repeated page occurrences stay distinct.
    """

    terminal_id: str
    component_id: str
    document_path: Path
    physical_document_key: str
    component_uid: str
    pin_uid: str
    hardware_designation: str


class AltiumPreparedDesign:
    """Read snapshot for one persisted project, without recompiling queries.

    Changes to authored objects require a new preparation. Canonical net IDs use
    the established schematic-refactor identity scope, independent of this
    graph registry's definition_id. B0 enumeration IDs are never join targets.
    """

    def __init__(self, design: AltiumDesign, *, definition_id: str = "design") -> None:
        if design.project is None or design.project.filepath is None:
            raise ValueError("prepared endpoint tracing requires a persisted PrjPcb")
        self._owned_design: AltiumDesign | None = None
        self._owned_context: _OwnedDesignContext | None = None
        self._capture_error: OSError | ValueError | None = None
        self._compilation: AltiumCompilation | None = None
        self._compiled = design.compile(force=True)
        self._view = _prepare_canonical_design_graph(
            design, definition_scope="schematic-refactor"
        )
        self._definition = replace(self._view.definition, id=definition_id)
        self._child = _compiled_child(
            design, self._compiled, Path(design.project.filepath)
        )
        self._index = _ChildIndex(definition_id, self._child)
        self._source_trace = _source_trace_from_prepared(
            design, self._compiled, self._view
        )
        self._pin_sources = _prepared_pin_sources(design, self._compiled, self._view)
        self._graph = AltiumStructuralGraph._from_definitions(
            definition_id, (self._definition,), self._source_trace.gaps
        )
        from ._prepared_compiled_view import _prepare_compiled_view
        from ._prepared_design_graph import _prepared_sources
        from ._owned_schematic_sources import capture_schematic_sources

        sources = _prepared_sources(design)
        paths = {
            key: str(path)
            for key, path in _source_paths(design, self._compiled).items()
        }
        self._source_registration = capture_schematic_sources(
            self._compiled, sources, paths
        )
        self._compiled_view_dto = _prepare_compiled_view(
            self._compiled,
            self._view,
            sources,
            paths,
            definition_id=definition_id,
            project_path=str(Path(design.project.filepath).resolve()),
        )

    @classmethod
    def from_file(
        cls, path: Path | str, *, definition_id: str = "design"
    ) -> AltiumPreparedDesign:
        """Own a fresh PrjPcb and retain its single prepared compiler generation."""
        from ._compilation_file import capture_owned_design

        entry = Path(path).resolve()
        if entry.suffix.casefold() != ".prjpcb":
            raise ValueError("prepared endpoint tracing requires a PrjPcb")
        design = AltiumDesign.from_prjpcb(entry)
        result = cls(design, definition_id=definition_id)
        result._owned_design = design
        try:
            result._owned_context = capture_owned_design(
                design,
                result._compiled,
                result._view,
                result._compiled_view_dto.definitions[0],
                entry,
                source_registration=result._source_registration,
            )
        except (OSError, ValueError) as error:
            # Extra complete-product metadata must not demote admitted endpoints.
            result._capture_error = error
        return result

    @property
    def compilation(self) -> AltiumCompilation:
        """Check complete data lazily from this file-owned generation, without IO.

        Caller-owned mutable Design inputs provide the existing query facade only.
        A projection failure leaves its endpoint and structural queries available.
        """
        if self._owned_design is None:
            raise ValueError("complete preparation requires a file-owned Design")
        if self._capture_error is not None:
            raise self._capture_error
        if self._owned_context is None:
            raise RuntimeError("owned complete preparation has no captured context")
        if self._compilation is None:
            from ._compilation_file import project_owned_design
            from .altium_compilation import AltiumCompilation

            owned = project_owned_design(self._owned_context)
            result = AltiumCompilation(owned.value)
            result._file_owner = owned
            self._compilation = result
        return self._compilation

    def schematic_source_json(
        self, document_path: str, *, limits: SchematicContractLimits | None = None
    ) -> bytes:
        """Export retained authored SchDoc JSON selected by its exact prepared path.

        Only file-owned preparations grant source authority. No rich compilation,
        source reread or changed filename/cwd lookup is needed for this operation.
        """
        if self._owned_design is None:
            raise ValueError("schematic source export requires a file-owned Design")
        from ._owned_schematic_sources import schematic_source_json

        return schematic_source_json(
            self._source_registration, document_path, limits=limits
        )

    def schematic_text_records(
        self,
        document_path: str,
        *,
        limits: SchematicContractLimits | None = None,
    ) -> tuple[SchematicTextRecord, ...]:
        """Read exact retained annotations independently of complete metadata capture."""
        if self._owned_design is None:
            raise ValueError("schematic text requires a file-owned Design")
        from .altium_schematic_text import _schematic_text_records

        return _schematic_text_records(
            self._source_registration, document_path, limits=limits
        )

    def schematic_graphics(
        self, realized_page_ref: str, *, limits: SchematicContractLimits | None = None
    ) -> PreparedSchematicGraphics:
        """Produce graphics over the same file-owned endpoint compiler generation."""
        if self._owned_design is None:
            raise ValueError("schematic graphics requires a file-owned Design")
        return self.compilation.schematic_graphics(realized_page_ref, limits=limits)

    @property
    def compiled_view(self) -> AltiumCompiledView:
        """Electrical and exact authored-source associations from this preparation."""
        from .altium_compiled_view import AltiumCompiledView

        return AltiumCompiledView(self._compiled_view_dto)

    @property
    def source_trace(self) -> AltiumSchematicSourceTrace:
        return self._source_trace

    @property
    def structural_graph(self) -> AltiumStructuralGraph:
        return self._graph

    def fields_for_net(self, net_id: str) -> tuple[AltiumSchematicSourceField, ...]:
        return self._source_trace.fields_for_net(net_id)

    def pin_sources_for_net(self, net_id: str) -> tuple[AltiumSchematicPinSource, ...]:
        """Return frozen source contacts without limiting lookup to connectors.

        Unknown or unadmitted nets raise KeyError. Inspect source_trace.gaps
        before claiming complete source coverage. Discovery is not edit authority.
        """
        return self._pin_sources[net_id]

    def resolve_connector_pin(
        self, selector: AltiumDesignEndpointSelector
    ) -> AltiumDesignEndpoint:
        """Exact ordinal matching; no designator, net-name or pin-number fallback."""
        return self._resolve_connector_pin(selector)

    def _resolve_connector_pin(
        self, selector: AltiumDesignEndpointSelector, *, paired_owner: int | None = None
    ) -> AltiumDesignEndpoint:
        owners = self._index.groups.get(selector.document_uid, {}).get(
            selector.component_uid, ()
        )
        if paired_owner is not None:
            # The system join may pair a component whose System=Connector
            # marking is stale; its source group still holds it.
            if paired_owner not in owners:
                raise ValueError(
                    "paired connector does not belong to endpoint source group"
                )
            owners = [paired_owner]
        else:
            owners = [owner for owner in owners if owner not in self._index.stale]
        if len(owners) != 1:
            return AltiumDesignEndpoint(
                selector,
                "ambiguous" if owners else "unresolved",
                reason="connector document/source identity ambiguous"
                if owners
                else "connector document/source identity unavailable",
            )
        owner = owners[0]
        component = self._index.components[owner]
        net = self._index.pins.get(
            (
                component.physical_document_id,
                component.physical_designator,
                selector.pin_uid,
            )
        )
        if not selector.pin_uid or not self._index.has_pin(
            owner, selector.pin_uid, net
        ):
            return AltiumDesignEndpoint(
                selector, "unresolved", reason="pin source identity unavailable"
            )
        return self._resolve_membership(selector, component)

    def _resolve_membership(
        self, selector: AltiumDesignEndpointSelector, component: AltiumCompiledComponent
    ) -> AltiumDesignEndpoint:
        identity = self._view.identity_proof
        if identity is None:
            raise RuntimeError("prepared canonical view has no identity proof")
        matches: set[tuple[str, str]] = set()
        bodies = {
            occurrence[:3]
            for occurrence in component._managed_source_component_occurrences
        }
        canonical_nets = {
            native: key for key, native in self._view.native_net_keys.items()
        }
        for row in self._view.terminal_trace.terminals:
            if not _matches_binding(row, bodies, selector.pin_uid):
                continue
            member = (row.component.compiled_component_key, row.hardware_designation)
            terminal = identity.terminal_ids.get(member)
            net = canonical_nets.get(row.compiled_net_key)
            if terminal is not None and net is not None:
                matches.add((terminal, net))
        if len(matches) > 1:
            return AltiumDesignEndpoint(
                selector, "ambiguous", reason="canonical pin membership ambiguous"
            )
        if not matches:
            return AltiumDesignEndpoint(
                selector, "exact", reason="canonical net membership unavailable"
            )
        terminal, net = matches.pop()
        return AltiumDesignEndpoint(selector, "exact", terminal, net)


def _matches_binding(
    row: _TerminalBinding, bodies: set[tuple[str, str, int]], pin_uid: str
) -> bool:
    return (
        row.compiled_scope == "compiled_flat"
        and (
            row.component.physical_document_key,
            row.component.logical_document_key,
            row.component.source._source_ordinal,
        )
        in bodies
        and row.source_pin_key == pin_uid
    )


def _prepared_pin_sources(
    design: AltiumDesign,
    compiled: AltiumCompiledDesign,
    view: _PreparedDesignGraph,
) -> Mapping[str, tuple[AltiumSchematicPinSource, ...]]:
    identity = view.identity_proof
    if identity is None:
        raise RuntimeError("prepared canonical view has no identity proof")
    paths = _source_paths(design, compiled)
    canonical_nets = {native: key for key, native in view.native_net_keys.items()}
    contacts: dict[str, list[AltiumSchematicPinSource]] = {
        net.id: [] for net in view.definition.nets
    }
    for row in view.terminal_trace.terminals:
        if row.compiled_scope != "compiled_flat":
            continue
        net_id = canonical_nets.get(row.compiled_net_key)
        if net_id is None:
            continue
        component = row.component
        owner = component.compiled_component_key
        contacts[net_id].append(
            AltiumSchematicPinSource(
                identity.terminal_ids[owner, row.hardware_designation],
                identity.component_ids[owner],
                paths[component.logical_document_key],
                component.physical_document_key,
                component.source_component_key,
                row.source_pin_key,
                row.hardware_designation,
            )
        )
    return MappingProxyType({key: tuple(rows) for key, rows in contacts.items()})
