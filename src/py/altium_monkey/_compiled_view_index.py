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
        self._def_instances: dict[str, dict[str, dto.StructuralInstance]] = {}
        self._def_nets: dict[str, dict[str, dto.StructuralNet]] = {}
        self._def_terminals: dict[str, frozenset[str]] = {}
        self._def_terminal_nets: dict[str, dict[str, str]] = {}
        self._def_instance_nets: dict[str, dict[str, tuple[str, ...]]] = {}
        self._design_pages: dict[int, frozenset[str]] = {}
        self._design_fields_by_source: dict[
            int, dict[bytes, tuple[dto.AuthoredField, ...]]
        ] = {}
        self._design_fields_by_key: dict[
            int, dict[tuple[bytes, str], dto.AuthoredField]
        ] = {}
        self._design_bindings_by_source: dict[
            int, dict[bytes, tuple[dto.SourceBinding, ...]]
        ] = {}
        self._design_net_naming: dict[int, dict[str, dto.DesignNetNaming]] = {}

    def _instances_for(
        self, definition: dto.CompiledDefinition
    ) -> dict[str, dto.StructuralInstance]:
        cached = self._def_instances.get(definition.id)
        if cached is None:
            cached = {row.id: row for row in definition.instances}
            self._def_instances[definition.id] = cached
        return cached

    def _nets_for(
        self, definition: dto.CompiledDefinition
    ) -> dict[str, dto.StructuralNet]:
        cached = self._def_nets.get(definition.id)
        if cached is None:
            cached = {row.id: row for row in definition.nets}
            self._def_nets[definition.id] = cached
        return cached

    def _terminals_for(self, definition: dto.CompiledDefinition) -> frozenset[str]:
        cached = self._def_terminals.get(definition.id)
        if cached is None:
            cached = frozenset(row.id for row in definition.terminals)
            self._def_terminals[definition.id] = cached
        return cached

    def _terminal_nets_for(self, definition: dto.CompiledDefinition) -> dict[str, str]:
        cached = self._def_terminal_nets.get(definition.id)
        if cached is None:
            mapping: dict[str, str] = {}
            for net in definition.nets:
                for member in net.members:
                    if (
                        isinstance(member, dto.StructuralTerminalMember)
                        and member.terminal_ref not in mapping
                    ):
                        mapping[member.terminal_ref] = net.id
            self._def_terminal_nets[definition.id] = mapping
            cached = mapping
        return cached

    def _instance_nets_for(
        self, definition: dto.CompiledDefinition
    ) -> dict[str, tuple[str, ...]]:
        cached = self._def_instance_nets.get(definition.id)
        if cached is None:
            terminal_nets = self._terminal_nets_for(definition)
            grouped: dict[str, set[str]] = {}
            for terminal in definition.terminals:
                if isinstance(terminal.instance_ref, str):
                    net_ref = terminal_nets.get(terminal.id)
                    if net_ref is not None:
                        grouped.setdefault(terminal.instance_ref, set()).add(net_ref)
            cached = {key: tuple(sorted(values)) for key, values in grouped.items()}
            self._def_instance_nets[definition.id] = cached
        return cached

    def page_ids(self, source: dto.DesignSource) -> frozenset[str]:
        source_key = id(source)
        cached = self._design_pages.get(source_key)
        if cached is None:
            cached = frozenset(row.id for row in source.schematic_graph.pages)
            self._design_pages[source_key] = cached
        return cached

    def _index_design_fields(self, source: dto.DesignSource) -> None:
        source_key = id(source)
        if source_key in self._design_fields_by_source:
            return
        by_source: dict[bytes, list[dto.AuthoredField]] = {}
        by_key: dict[tuple[bytes, str], dto.AuthoredField] = {}
        for row in source.schematic_graph.fields:
            key_bytes = source_id(row.source_key)
            by_source.setdefault(key_bytes, []).append(row)
            by_key.setdefault((key_bytes, row.field), row)
        self._design_fields_by_source[source_key] = {
            key: tuple(rows) for key, rows in by_source.items()
        }
        self._design_fields_by_key[source_key] = by_key

    def source_fields(
        self, source: dto.DesignSource, key: dto.SchematicSourceKey
    ) -> tuple[dto.AuthoredField, ...]:
        self._index_design_fields(source)
        return self._design_fields_by_source[id(source)].get(source_id(key), ())

    def authored_field(
        self, source: dto.DesignSource, key: dto.SchematicSourceKey, field: str
    ) -> dto.AuthoredField | None:
        self._index_design_fields(source)
        return self._design_fields_by_key[id(source)].get((source_id(key), field))

    def source_bindings(
        self, source: dto.DesignSource, key: dto.SchematicSourceKey
    ) -> tuple[dto.SourceBinding, ...]:
        source_key = id(source)
        cached = self._design_bindings_by_source.get(source_key)
        if cached is None:
            by_source: dict[bytes, list[dto.SourceBinding]] = {}
            for row in source.schematic_graph.source_bindings:
                by_source.setdefault(source_id(row.source_key), []).append(row)
            cached = {key: tuple(rows) for key, rows in by_source.items()}
            self._design_bindings_by_source[source_key] = cached
        return cached.get(source_id(key), ())

    def net_naming(self, source: dto.DesignSource, net_ref: str) -> dto.DesignNetNaming:
        source_key = id(source)
        cached = self._design_net_naming.get(source_key)
        if cached is None:
            cached = {row.net_ref: row for row in source.net_naming}
            self._design_net_naming[source_key] = cached
        return cached[net_ref]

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
            instance = self._instances_for(current).get(token)
            if instance is None or not isinstance(instance.definition_ref, str):
                raise ValueError(
                    "occurrence path does not traverse a composite instance"
                )
            current = self.definitions[instance.definition_ref]
        return current

    def net(self, target: dto.NetOccurrence) -> dto.StructuralNet:
        definition = self.definition(target.instance_path)
        row = self._nets_for(definition).get(target.net_ref)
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
        return self._terminal_net(self.definition(path), path, terminal)

    def _terminal_net(
        self, definition: dto.CompiledDefinition, path: Sequence[str], terminal: str
    ) -> dto.NetOccurrence | None:
        if terminal not in self._terminals_for(definition):
            raise ValueError("terminal unavailable in occurrence scope")
        net_ref = self._terminal_nets_for(definition).get(terminal)
        if net_ref is None:
            return None
        return dto.NetOccurrence(instance_path=list(path), net_ref=net_ref)

    def definition_target_nets(
        self, definition_id: str, path: Sequence[str], target: dto.LocalElectricalTarget
    ) -> Iterator[dto.NetOccurrence]:
        """Project local incidence without resolving or rebuilding an occurrence index."""
        definition = self.definitions[definition_id]
        if isinstance(target, dto.LocalNetTarget):
            if target.net_ref not in self._nets_for(definition):
                raise ValueError("net unavailable in occurrence scope")
            yield dto.NetOccurrence(instance_path=list(path), net_ref=target.net_ref)
        elif isinstance(target, dto.LocalTerminalTarget):
            result = self._terminal_net(definition, path, target.terminal_ref)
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
        instance = self._instances_for(definition)[instance_ref]
        if isinstance(instance.definition_ref, str):
            child_path = [*path, instance.id]
            for net in self.definitions[instance.definition_ref].nets:
                yield dto.NetOccurrence(instance_path=child_path, net_ref=net.id)
            return
        path_list = list(path)
        for net_ref in self._instance_nets_for(definition).get(instance.id, ()):
            yield dto.NetOccurrence(instance_path=path_list, net_ref=net_ref)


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
