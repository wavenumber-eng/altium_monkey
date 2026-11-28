"""Source-independent scoped connectivity used by the compiled-graph proof."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ._net_bridges import _Bridge, _BridgedGroup, _validate_bridges


@dataclass(frozen=True, slots=True)
class _Instance:
    id: str
    definition_ref: str | None = None


@dataclass(frozen=True, slots=True)
class _Terminal:
    id: str
    instance_ref: str | None = None


@dataclass(frozen=True, slots=True)
class _Member:
    instance_refs: tuple[str, ...] = ()
    terminal_ref: str | None = None
    net_ref: str | None = None


@dataclass(frozen=True, slots=True)
class _Net:
    id: str
    members: tuple[_Member, ...]
    name: str | None = None


@dataclass(frozen=True, slots=True)
class _Definition:
    id: str
    instances: tuple[_Instance, ...]
    terminals: tuple[_Terminal, ...]
    nets: tuple[_Net, ...]
    net_bridges: tuple[_Bridge, ...] = ()
    bridged_groups: tuple[_BridgedGroup, ...] = ()


@dataclass(frozen=True, slots=True, order=True)
class _TerminalOccurrence:
    instance_refs: tuple[str, ...]
    terminal_ref: str


def _unique(
    rows: tuple[_Instance, ...] | tuple[_Terminal, ...] | tuple[_Net, ...],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for row in rows:
        if not row.id or row.id in result:
            raise ValueError("empty or duplicate structural identity")
        result[row.id] = row
    return result


class _StructuralGraph:
    """Validate and traverse one prepared registry of compiled definitions."""

    def __init__(self, definitions: tuple[_Definition, ...]) -> None:
        registry: dict[str, _Definition] = {}
        for definition in definitions:
            if not definition.id or definition.id in registry:
                raise ValueError("empty or duplicate definition identity")
            registry[definition.id] = definition
        self.definitions: Mapping[str, _Definition] = MappingProxyType(registry)
        for definition in definitions:
            self._validate_definition(definition)
        _definition_depths(
            {
                row.id: tuple(
                    instance.definition_ref
                    for instance in row.instances
                    if instance.definition_ref is not None
                )
                for row in definitions
            }
        )
        for definition in definitions:
            for net in definition.nets:
                _validate_unique_members(net.members)
                for member in net.members:
                    self._validate_member(definition.id, member)
        for definition in definitions:
            self._validate_partitions(definition)

    def _validate_partitions(self, definition: _Definition) -> None:
        seen: set[_TerminalOccurrence] = set()
        seen_nets: set[tuple[tuple[str, ...], str]] = set()
        for net in definition.nets:
            members = self.terminals_of(definition.id, net.id)
            children = self._child_net_occurrences(definition.id, net.id)
            if seen.intersection(members) or seen_nets.intersection(children):
                raise ValueError("terminal belongs to multiple resolved nets")
            seen.update(members)
            seen_nets.update(children)

    def _validate_definition(self, definition: _Definition) -> None:
        instances = _unique(definition.instances)
        _unique(definition.terminals)
        _unique(definition.nets)
        for instance in definition.instances:
            if (
                instance.definition_ref is not None
                and instance.definition_ref not in self.definitions
            ):
                raise ValueError("child definition unavailable")
        for terminal in definition.terminals:
            if (
                terminal.instance_ref is not None
                and terminal.instance_ref not in instances
            ):
                raise ValueError("terminal owner unavailable")
        _validate_bridges(definition)

    def resolve_scope(
        self, definition_ref: str, instance_refs: tuple[str, ...]
    ) -> _Definition:
        scope = self.definitions.get(definition_ref)
        if scope is None:
            raise ValueError("definition scope unavailable")
        for reference in instance_refs:
            instance = next(
                (row for row in scope.instances if row.id == reference), None
            )
            if instance is None or instance.definition_ref is None:
                raise ValueError("composite instance path unavailable")
            scope = self.definitions[instance.definition_ref]
        return scope

    def _validate_member(self, definition_ref: str, member: _Member) -> None:
        if (member.terminal_ref is None) == (member.net_ref is None):
            raise ValueError("member needs exactly one terminal or child net target")
        scope = self.resolve_scope(definition_ref, member.instance_refs)
        if member.terminal_ref is not None:
            if member.instance_refs:
                raise ValueError("stored terminal membership must be local")
            if not any(row.id == member.terminal_ref for row in scope.terminals):
                raise ValueError("member terminal unavailable")
        else:
            if len(member.instance_refs) != 1:
                raise ValueError(
                    "stored net membership needs one immediate child instance"
                )
            if not any(row.id == member.net_ref for row in scope.nets):
                raise ValueError("member child net unavailable")

    def terminals_of(
        self, definition_ref: str, net_ref: str
    ) -> frozenset[_TerminalOccurrence]:
        definition = self.resolve_scope(definition_ref, ())
        net = next((row for row in definition.nets if row.id == net_ref), None)
        if net is None:
            raise ValueError("net unavailable in definition scope")
        result: set[_TerminalOccurrence] = set()
        for member in net.members:
            result.update(self._expand_member(definition_ref, member))
        return frozenset(result)

    def _child_net_occurrences(
        self,
        definition_ref: str,
        net_ref: str,
    ) -> frozenset[tuple[tuple[str, ...], str]]:
        definition = self.resolve_scope(definition_ref, ())
        net = next(row for row in definition.nets if row.id == net_ref)
        result: set[tuple[tuple[str, ...], str]] = set()
        for member in net.members:
            if member.net_ref is None:
                continue
            result.add((member.instance_refs, member.net_ref))
            scope = self.resolve_scope(definition_ref, member.instance_refs)
            result.update(
                (member.instance_refs + path, child_net)
                for path, child_net in self._child_net_occurrences(
                    scope.id, member.net_ref
                )
            )
        return frozenset(result)

    def _expand_member(
        self, definition_ref: str, member: _Member
    ) -> frozenset[_TerminalOccurrence]:
        if member.terminal_ref is not None:
            return frozenset(
                {_TerminalOccurrence(member.instance_refs, member.terminal_ref)}
            )
        if member.net_ref is None:
            raise RuntimeError("validated member lost its target")
        scope = self.resolve_scope(definition_ref, member.instance_refs)
        return frozenset(
            _TerminalOccurrence(
                member.instance_refs + child.instance_refs, child.terminal_ref
            )
            for child in self.terminals_of(scope.id, member.net_ref)
        )

    def nets_of(
        self, definition_ref: str, terminal: _TerminalOccurrence
    ) -> tuple[str, ...]:
        scope = self.resolve_scope(definition_ref, terminal.instance_refs)
        if not any(row.id == terminal.terminal_ref for row in scope.terminals):
            raise ValueError("terminal unavailable in instance scope")
        return tuple(
            net.id
            for net in self.definitions[definition_ref].nets
            if terminal in self.terminals_of(definition_ref, net.id)
        )


def _definition_depths(children: Mapping[str, tuple[str, ...]]) -> dict[str, int]:
    """Validate a definition DAG once; repeated instantiations do not expand it."""
    depths: dict[str, int] = {}
    for root in children:
        _visit_definition(root, children, depths)
    return depths


def _validate_unique_members(members: tuple[_Member, ...]) -> None:
    if len(set(members)) != len(members):
        raise ValueError("duplicate membership target within net")


def _visit_definition(
    root: str, children: Mapping[str, tuple[str, ...]], depths: dict[str, int]
) -> None:
    pending = [(root, False)]
    active: set[str] = set()
    while pending:
        key, done = pending.pop()
        if key in depths:
            continue
        if done:
            depths[key] = max((depths[child] + 1 for child in children[key]), default=0)
            active.remove(key)
            continue
        if key in active:
            raise ValueError("recursive definition instantiation")
        if key not in children:
            raise ValueError("child definition unavailable")
        active.add(key)
        pending.append((key, True))
        pending.extend((child, False) for child in children[key] if child not in depths)
