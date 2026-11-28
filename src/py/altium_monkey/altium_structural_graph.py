"""Checked recursive electrical membership shared by Design and System views."""

from __future__ import annotations

from functools import cache

from msgspec import UNSET, UnsetType

from ._net_bridges import _Bridge, _BridgedGroup, _BridgePin
from ._structural_graph import (
    _Definition,
    _Instance,
    _Member,
    _Net,
    _StructuralGraph,
    _Terminal,
    _definition_depths,
)
from .sch_compiled_design.generated import GeneratedStructuralCodec
from .altium_schematic_contract import (
    SchematicContractLimits,
    preflight_json_bytes,
    preflight_json_text,
    enforce_output_limit,
    enforce_collection_limit,
    resolve_limits,
)
from .sch_compiled_design.generated.models import (
    BridgedNetGroup,
    CompiledStructureC0,
    NetBridge,
    NetBridgePin,
    StructuralChildNetMember,
    StructuralDefinition,
    StructuralInstance,
    StructuralNet,
    StructuralTerminal,
    StructuralTerminalMember,
)


from functools import partial
from ._generated_codecs import cached_structural_codec, unset_to_none as _optional

_codec = partial(cached_structural_codec, GeneratedStructuralCodec)


def _definition(dto: StructuralDefinition) -> _Definition:
    return _Definition(
        dto.id,
        tuple(
            _Instance(row.id, _optional(row.definition_ref)) for row in dto.instances
        ),
        tuple(_Terminal(row.id, _optional(row.instance_ref)) for row in dto.terminals),
        tuple(
            _Net(
                row.id,
                tuple(
                    _Member(terminal_ref=member.terminal_ref)
                    if isinstance(member, StructuralTerminalMember)
                    else _Member((member.instance_ref,), net_ref=member.net_ref)
                    for member in row.members
                ),
                _optional(row.name),
            )
            for row in dto.nets
        ),
        tuple(_bridge(row) for row in dto.net_bridges),
        tuple(
            _BridgedGroup(
                tuple(row.net_refs), tuple(row.bridge_refs), tuple(row.designators)
            )
            for row in dto.bridged_groups
        ),
    )


def _bridge(row: NetBridge) -> _Bridge:
    return _Bridge(
        row.instance_ref,
        row.designator,
        row.kind,
        tuple(
            _BridgePin(
                pin.terminal_ref, pin.hardware_designation, _optional(pin.net_ref)
            )
            for pin in row.pins
        ),
        tuple(row.net_refs),
    )


def _bridge_dto(row: _Bridge) -> NetBridge:
    return NetBridge(
        instance_ref=row.instance_ref,
        designator=row.designator,
        kind=row.kind,
        pins=[
            NetBridgePin(
                terminal_ref=pin.terminal_ref,
                hardware_designation=pin.hardware_designation,
                net_ref=UNSET if pin.net_ref is None else pin.net_ref,
            )
            for pin in row.pins
        ],
        net_refs=list(row.net_refs),
    )


def bridges_dto(
    definition: _Definition,
) -> tuple[list[NetBridge], list[BridgedNetGroup]]:
    """The net bridge and bridged group carriers of one internal definition."""
    return (
        [_bridge_dto(row) for row in definition.net_bridges],
        [
            BridgedNetGroup(
                net_refs=list(row.net_refs),
                bridge_refs=list(row.bridge_refs),
                designators=list(row.designators),
            )
            for row in definition.bridged_groups
        ],
    )


def _definition_dto(definition: _Definition) -> StructuralDefinition:
    net_bridges, bridged_groups = bridges_dto(definition)
    return StructuralDefinition(
        id=definition.id,
        instances=[
            StructuralInstance(id=row.id, definition_ref=row.definition_ref or UNSET)
            for row in definition.instances
        ],
        terminals=[
            StructuralTerminal(id=row.id, instance_ref=row.instance_ref or UNSET)
            for row in definition.terminals
        ],
        nets=[
            StructuralNet(
                id=row.id,
                name=UNSET if row.name is None else row.name,
                members=[
                    StructuralTerminalMember(terminal_ref=member.terminal_ref)
                    if member.terminal_ref is not None
                    else StructuralChildNetMember(
                        instance_ref=member.instance_refs[0],
                        net_ref=member.net_ref or "",
                    )
                    for member in row.members
                ],
            )
            for row in definition.nets
        ],
        net_bridges=net_bridges,
        bridged_groups=bridged_groups,
    )


class AltiumStructuralGraph:
    """Validated C0 electrical graph; source facts remain separate evidence.

    IDs are scoped to their owning definition. Definition IDs are unique within
    this registry. Read APIs return values, not mutable authority for membership.
    """

    def __init__(
        self, dto: CompiledStructureC0, *, limits: SchematicContractLimits | None = None
    ) -> None:
        # Direct construction of generated structs does not enforce annotations.
        dto = _decode(_codec().encode(dto), limits)
        _validate_rows(dto, resolve_limits(limits))
        self._graph = _StructuralGraph(
            tuple(_definition(row) for row in dto.definitions)
        )
        if dto.root_definition_ref not in self._graph.definitions:
            raise ValueError("root definition unavailable")
        self._root = dto.root_definition_ref
        self._gaps = tuple(dto.gaps)

    @classmethod
    def _from_definitions(
        cls, root: str, definitions: tuple[_Definition, ...], gaps: tuple[str, ...]
    ) -> AltiumStructuralGraph:
        return cls(
            CompiledStructureC0(
                schema="altium_monkey.structural_graph.c0",
                root_definition_ref=root,
                definitions=[_definition_dto(row) for row in definitions],
                gaps=list(gaps),
            )
        )

    @classmethod
    def from_json(
        cls, raw: bytes | str, *, limits: SchematicContractLimits | None = None
    ) -> AltiumStructuralGraph:
        """Decode the generated closed C0 shape and validate all relationships."""
        return cls(_decode(raw, limits), limits=limits)

    @property
    def root_definition_ref(self) -> str:
        return self._root

    @property
    def gaps(self) -> tuple[str, ...]:
        return self._gaps

    def to_dto(self) -> CompiledStructureC0:
        """Return a fresh carrier; mutating its arrays cannot modify this graph."""
        return CompiledStructureC0(
            schema="altium_monkey.structural_graph.c0",
            root_definition_ref=self._root,
            definitions=[
                _definition_dto(row) for row in self._graph.definitions.values()
            ],
            gaps=list(self._gaps),
        )

    def to_json(self, *, limits: SchematicContractLimits | None = None) -> bytes:
        return enforce_output_limit(_codec().encode(self.to_dto()), limits)

    def terminals_for_net(
        self, definition_id: str, net_id: str
    ) -> tuple[tuple[tuple[str, ...], str], ...]:
        """Expand to leaf pin IDs with ordered child occurrence paths."""
        return tuple(
            sorted(
                (row.instance_refs, row.terminal_ref)
                for row in self._graph.terminals_of(definition_id, net_id)
            )
        )


def _decode(
    raw: bytes | str, limits: SchematicContractLimits | None
) -> CompiledStructureC0:
    if isinstance(raw, bytes):
        preflight_json_bytes(raw, limits)
    else:
        preflight_json_text(raw, limits)
    dto = _codec().decode(CompiledStructureC0.__wn_schema_id__, raw)
    if not isinstance(dto, CompiledStructureC0):
        raise TypeError("structural codec returned an unexpected root")
    return dto


def _validate_rows(dto: CompiledStructureC0, limits: SchematicContractLimits) -> None:
    definitions = {row.id: row for row in dto.definitions}
    _validate_registry_counts(dto, limits)
    for row in dto.definitions:
        _validate_terminal_owners(row)
    children = {
        row.id: tuple(
            instance.definition_ref
            for instance in row.instances
            if isinstance(instance.definition_ref, str)
        )
        for row in dto.definitions
    }
    depths = _definition_depths(children)
    for depth in depths.values():
        enforce_collection_limit(
            depth,
            limits.max_recursion_depth,
            "/definitions",
            "definition instantiation depth exceeds limit",
        )
    _validate_expanded_inventory(definitions, children, depths, limits)


def _validate_registry_counts(
    dto: CompiledStructureC0, limits: SchematicContractLimits
) -> None:
    enforce_collection_limit(
        len(dto.definitions),
        limits.max_hierarchy_levels,
        "/definitions",
        "definition count exceeds hierarchy limit",
    )
    counts = (
        (
            sum(len(row.instances) for row in dto.definitions),
            limits.max_components,
            "instances",
        ),
        (
            sum(len(row.terminals) for row in dto.definitions),
            limits.max_terminals,
            "terminals",
        ),
        (sum(len(row.nets) for row in dto.definitions), limits.max_nets, "nets"),
        (
            sum(len(net.members) for row in dto.definitions for net in row.nets),
            limits.max_endpoints,
            "members",
        ),
    )
    for count, maximum, kind in counts:
        enforce_collection_limit(
            count, maximum, "/definitions", f"{kind} count exceeds limit"
        )


def _validate_terminal_owners(row: StructuralDefinition) -> None:
    owners = {instance.id: instance for instance in row.instances}
    for terminal in row.terminals:
        owner = (
            owners.get(terminal.instance_ref)
            if isinstance(terminal.instance_ref, str)
            else None
        )
        if owner is not None and isinstance(owner.definition_ref, str):
            raise ValueError(
                "physical terminal cannot be owned by a composite instance"
            )


def _validate_expanded_inventory(
    definitions: dict[str, StructuralDefinition],
    children: dict[str, tuple[str, ...]],
    depths: dict[str, int],
    limits: SchematicContractLimits,
) -> None:
    terminals: dict[str, int] = {}
    nets: dict[str, int] = {}
    for key in sorted(depths, key=depths.__getitem__):
        terminals[key] = len(definitions[key].terminals) + sum(
            terminals[child] for child in children[key]
        )
        nets[key] = len(definitions[key].nets) + sum(
            nets[child] for child in children[key]
        )
        enforce_collection_limit(
            terminals[key],
            limits.max_terminals,
            "/definitions",
            "expanded terminals count exceeds limit",
        )
        enforce_collection_limit(
            nets[key],
            limits.max_nets,
            "/definitions",
            "expanded nets count exceeds limit",
        )
