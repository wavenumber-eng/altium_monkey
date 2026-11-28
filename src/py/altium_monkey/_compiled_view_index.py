"""Scoped lookup helpers for the checked compiled relationship carrier."""

from __future__ import annotations

import ntpath
import posixpath
from collections.abc import Iterator, Sequence

import msgspec
from msgspec import UnsetType

from .sch_compiled_design.generated import models as dto
from .altium_schematic_contract import SchematicContractLimits, enforce_collection_limit


def source_id(key: dto.CompiledSourceKey) -> bytes:
    return msgspec.json.encode(key)


def document_id(project: str, document: str) -> str:
    """Resolve declared path context lexically without opening source files."""
    if ntpath.splitdrive(project)[0] or "\\" in project:
        return ntpath.normpath(ntpath.join(ntpath.dirname(project), document)).replace(
            "\\", "/"
        )
    return posixpath.normpath(
        posixpath.join(posixpath.dirname(project), document.replace("\\", "/"))
    )


def field_id(
    source: dto.DesignSource, field: dto.AuthoredField
) -> tuple[str, bytes, str]:
    return (
        document_id(source.project_path, field.source_key.document_path),
        msgspec.json.encode(field.source_key.locator),
        field.field,
    )


class ViewIndex:
    def __init__(
        self, value: dto.CompiledViewC0, limits: SchematicContractLimits
    ) -> None:
        self.value = value
        self.limits = limits
        self.definitions = {row.id: row for row in value.definitions}
        self._fields: dict[
            int, dict[tuple[str, bytes, str], list[dto.AuthoredField]]
        ] = {}

    def matching_fields(
        self, source: dto.DesignSource, identity: tuple[str, bytes, str]
    ) -> Sequence[dto.AuthoredField]:
        """Index physical field identities once in this immutable snapshot."""
        source_key = id(source)
        if source_key not in self._fields:
            fields: dict[tuple[str, bytes, str], list[dto.AuthoredField]] = {}
            for field in source.schematic_graph.fields:
                fields.setdefault(field_id(source, field), []).append(field)
            self._fields[source_key] = fields
        return self._fields[source_key].get(identity, ())

    def definition(self, path: Sequence[str]) -> dto.CompiledDefinition:
        current = self.definitions[self.value.root_definition_ref]
        for token in path:
            instance = next((row for row in current.instances if row.id == token), None)
            if instance is None or not isinstance(instance.definition_ref, str):
                raise ValueError(
                    "occurrence path does not traverse a composite instance"
                )
            current = self.definitions[instance.definition_ref]
        return current

    def net(self, target: dto.NetOccurrence) -> dto.StructuralNet:
        definition = self.definition(target.instance_path)
        row = next((row for row in definition.nets if row.id == target.net_ref), None)
        if row is None:
            raise ValueError("net unavailable in occurrence scope")
        return row

    def occurrences(self) -> Iterator[tuple[tuple[str, ...], dto.CompiledDefinition]]:
        pending: list[tuple[tuple[str, ...], dto.CompiledDefinition]] = [
            ((), self.definitions[self.value.root_definition_ref])
        ]
        visited = 0
        while pending:
            visited += 1
            enforce_collection_limit(
                visited,
                self.limits.max_hierarchy_levels,
                "/query",
                "instantiated occurrence traversal exceeds limit",
            )
            path, definition = pending.pop()
            yield path, definition
            child_count = sum(
                1 for row in definition.instances if isinstance(row.definition_ref, str)
            )
            enforce_collection_limit(
                visited + len(pending) + child_count,
                self.limits.max_hierarchy_levels,
                "/query",
                "instantiated occurrence traversal exceeds limit",
            )
            pending.extend(
                (path + (row.id,), self.definitions[row.definition_ref])
                for row in reversed(definition.instances)
                if isinstance(row.definition_ref, str)
            )

    def descendant_nets(self, target: dto.NetOccurrence) -> Iterator[dto.NetOccurrence]:
        pending = [target]
        visited = 0
        while pending:
            visited += 1
            enforce_collection_limit(
                visited,
                self.limits.max_endpoints,
                "/query",
                "instantiated net traversal exceeds limit",
            )
            current = pending.pop()
            yield current
            members = self.net(current).members
            child_count = sum(
                1 for row in members if isinstance(row, dto.StructuralChildNetMember)
            )
            enforce_collection_limit(
                visited + len(pending) + child_count,
                self.limits.max_endpoints,
                "/query",
                "instantiated net traversal exceeds limit",
            )
            pending.extend(
                dto.NetOccurrence(
                    instance_path=[*current.instance_path, row.instance_ref],
                    net_ref=row.net_ref,
                )
                for row in reversed(members)
                if isinstance(row, dto.StructuralChildNetMember)
            )

    def terminal_net(
        self, path: Sequence[str], terminal: str
    ) -> dto.NetOccurrence | None:
        return _terminal_net(self.definition(path), path, terminal)

    def definition_target_nets(
        self, definition_id: str, path: Sequence[str], target: dto.LocalElectricalTarget
    ) -> Iterator[dto.NetOccurrence]:
        """Project local incidence without resolving or rebuilding an occurrence index."""
        definition = self.definitions[definition_id]
        if isinstance(target, dto.LocalNetTarget):
            if target.net_ref not in {row.id for row in definition.nets}:
                raise ValueError("net unavailable in occurrence scope")
            yield dto.NetOccurrence(instance_path=list(path), net_ref=target.net_ref)
        elif isinstance(target, dto.LocalTerminalTarget):
            result = _terminal_net(definition, path, target.terminal_ref)
            if result is not None:
                yield result
        else:
            yield from self._instance_nets(definition, path, target.instance_ref)

    def target_nets(
        self, path: Sequence[str], target: dto.LocalElectricalTarget
    ) -> Iterator[dto.NetOccurrence]:
        yield from self.definition_target_nets(self.definition(path).id, path, target)

    def instance_nets(
        self, path: Sequence[str], instance_ref: str
    ) -> Iterator[dto.NetOccurrence]:
        yield from self._instance_nets(self.definition(path), path, instance_ref)

    def _instance_nets(
        self, definition: dto.CompiledDefinition, path: Sequence[str], instance_ref: str
    ) -> Iterator[dto.NetOccurrence]:
        instance = next(row for row in definition.instances if row.id == instance_ref)
        if isinstance(instance.definition_ref, str):
            child_path = [*path, instance.id]
            for net in self.definitions[instance.definition_ref].nets:
                yield dto.NetOccurrence(instance_path=child_path, net_ref=net.id)
            return
        yield from deduplicate_nets(
            result
            for terminal in definition.terminals
            if terminal.instance_ref == instance.id
            if (result := _terminal_net(definition, path, terminal.id)) is not None
        )


def _terminal_net(
    definition: dto.CompiledDefinition, path: Sequence[str], terminal: str
) -> dto.NetOccurrence | None:
    if terminal not in {row.id for row in definition.terminals}:
        raise ValueError("terminal unavailable in occurrence scope")
    for net in definition.nets:
        if any(
            isinstance(member, dto.StructuralTerminalMember)
            and member.terminal_ref == terminal
            for member in net.members
        ):
            return dto.NetOccurrence(instance_path=list(path), net_ref=net.id)
    return None


def deduplicate_nets(
    values: Iterator[dto.NetOccurrence] | Sequence[dto.NetOccurrence],
) -> list[dto.NetOccurrence]:
    keys = {(tuple(row.instance_path), row.net_ref) for row in values}
    return [
        dto.NetOccurrence(instance_path=list(path), net_ref=ref)
        for path, ref in sorted(keys)
    ]


def net_name(net: dto.StructuralNet) -> str | None:
    return None if isinstance(net.name, UnsetType) else net.name
