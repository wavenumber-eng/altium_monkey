"""Complete Design/System compilation and realized-source queries."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec
from msgspec import UnsetType

from ._generated_codecs import cached_structural_codec

from ._compilation_projection import (
    definition_for,
    issue_path,
    pages_for,
    project_issue,
    project_view,
)
from ._compilation_validation import validate_compilation
from ._compilation_topology import hierarchy_contacts
from ._compiled_view_index import source_id
from ._compiled_view_queries import QueryBudget
from .altium_compiled_view import AltiumCompiledView
from .altium_schematic_contract import (
    SchematicContractLimits,
    enforce_output_limit,
    preflight_json_bytes,
    preflight_json_text,
    resolve_limits,
)
from .sch_compiled_design.generated import GeneratedStructuralCodec
from .sch_compiled_design.generated import models as dto

if TYPE_CHECKING:
    from ._compilation_file import _OwnedDesignCompilation
    from .altium_schematic_graphics import (
        PreparedSchematicGraphics,
        SchematicGraphicsOptions,
    )
    from .altium_schematic_text import SchematicTextRecord


_codec = partial(cached_structural_codec, GeneratedStructuralCodec)


def _decode(raw: bytes | str, limits: SchematicContractLimits) -> dto.CompilationC0:
    if isinstance(raw, bytes):
        preflight_json_bytes(raw, limits)
    else:
        preflight_json_text(raw, limits)
    result = _codec().decode(dto.CompilationC0.__wn_schema_id__, raw)
    if not isinstance(result, dto.CompilationC0):
        raise TypeError("compilation codec returned an unexpected carrier")
    return result


@dataclass(frozen=True, slots=True)
class _DefinitionQueryCache:
    pages_by_id: dict[str, dto.CompilationPage]
    active_field_nets: dict[tuple[bytes, str], frozenset[str]]
    bindings_by_source: dict[
        tuple[bytes, str], tuple[dto.CompilationSourceBinding, ...]
    ]
    hierarchy_by_source: dict[tuple[str, bytes], tuple[str, ...]]
    hierarchy_by_net: dict[str, tuple[tuple[dto.CompilationContact, str], ...]]


def _index_design_source_maps(
    source: object,
) -> tuple[
    dict[tuple[bytes, str], frozenset[str]],
    dict[tuple[bytes, str], tuple[dto.CompilationSourceBinding, ...]],
]:
    if not isinstance(source, dto.CompilationDesignSource):
        return {}, {}
    field_sets: dict[tuple[bytes, str], set[str]] = {}
    for field in source.fields:
        key_bytes = source_id(field.source_key)
        for context in field.contexts:
            if not context.removed:
                field_sets.setdefault(
                    (key_bytes, context.physical_document_key), set()
                ).add(context.net_ref)
    bindings_lists: dict[tuple[bytes, str], list[dto.CompilationSourceBinding]] = {}
    for binding in source.source_bindings:
        bindings_lists.setdefault(
            (source_id(binding.source_key), binding.physical_document_key), []
        ).append(binding)
    return (
        {k: frozenset(v) for k, v in field_sets.items()},
        {k: tuple(v) for k, v in bindings_lists.items()},
    )


def _index_hierarchy_maps(
    owner: dto.CompilationDefinition,
) -> tuple[
    dict[tuple[str, bytes], tuple[str, ...]],
    dict[str, tuple[tuple[dto.CompilationContact, str], ...]],
]:
    by_source_lists: dict[tuple[str, bytes], list[str]] = {}
    by_net_lists: dict[str, list[tuple[dto.CompilationContact, str]]] = {}
    for contact, net in hierarchy_contacts(owner):
        by_net_lists.setdefault(net, []).append((contact, net))
        if isinstance(contact.source, dto.CompilationExactSource):
            by_source_lists.setdefault(
                (contact.page_ref, source_id(contact.source.source_key)), []
            ).append(net)
    return (
        {k: tuple(v) for k, v in by_source_lists.items()},
        {k: tuple(v) for k, v in by_net_lists.items()},
    )


def _build_definition_cache(
    owner: dto.CompilationDefinition,
) -> _DefinitionQueryCache:
    active_field_nets, bindings_by_source = _index_design_source_maps(owner.source)
    hierarchy_by_source, hierarchy_by_net = _index_hierarchy_maps(owner)
    return _DefinitionQueryCache(
        pages_by_id={row.id: row for row in pages_for(owner)},
        active_field_nets=active_field_nets,
        bindings_by_source=bindings_by_source,
        hierarchy_by_source=hierarchy_by_source,
        hierarchy_by_net=hierarchy_by_net,
    )


class AltiumCompilation:
    """Immutable checked compilation data; detached inputs confer no CAD provenance."""

    if TYPE_CHECKING:
        _file_owner: _OwnedDesignCompilation

    def __init__(
        self, value: dto.CompilationC0, *, limits: SchematicContractLimits | None = None
    ) -> None:
        """Copy bounded generated data and validate engineering/source relationships."""
        self._limits = resolve_limits(limits)
        self._raw = _codec().encode(value)
        self._value = _decode(self._raw, self._limits)
        self._view = AltiumCompiledView(project_view(self._value), limits=self._limits)
        self._index = self._view._index
        self._query_cache: dict[int, _DefinitionQueryCache] = {}
        validate_compilation(self._value, self._index, self._limits)

    def _definition_cache(
        self, owner: dto.CompilationDefinition
    ) -> _DefinitionQueryCache:
        key = id(owner)
        cached = self._query_cache.get(key)
        if cached is None:
            cached = _build_definition_cache(owner)
            self._query_cache[key] = cached
        return cached

    @classmethod
    def from_json(
        cls, data: bytes | str, *, limits: SchematicContractLimits | None = None
    ) -> AltiumCompilation:
        """Decode the complete product with shared bounded JSON framing."""
        return cls(_decode(data, resolve_limits(limits)), limits=limits)

    @classmethod
    def from_file(
        cls, path: Path | str, *, limits: SchematicContractLimits | None = None
    ) -> AltiumCompilation:
        """Prepare base schematic data from an owned SchDoc or PrjPcb source."""
        from ._compilation_file import prepare_design_file

        owned = prepare_design_file(path)
        result = cls(owned.value, limits=limits)
        result._file_owner = owned
        return result

    def to_dto(self) -> dto.CompilationC0:
        """Return copied generated data without exposing the retained snapshot."""
        result = _codec().decode(dto.CompilationC0.__wn_schema_id__, self._raw)
        if not isinstance(result, dto.CompilationC0):
            raise TypeError("compilation codec returned an unexpected carrier")
        return result

    def to_json(self, *, limits: SchematicContractLimits | None = None) -> bytes:
        """Serialize the complete product under configured or explicit output limits."""
        return enforce_output_limit(self._raw, limits or self._limits)

    def schematic_source_json(
        self, document_path: str, *, limits: SchematicContractLimits | None = None
    ) -> bytes:
        """Export an exact retained authored source; detached products have no owner."""
        owner = getattr(self, "_file_owner", None)
        if owner is None:
            raise ValueError(
                "schematic source export requires a file-owned compilation"
            )
        from ._owned_schematic_sources import schematic_source_json

        return schematic_source_json(
            owner.source_registration, document_path, limits=limits or self._limits
        )

    def schematic_text_records(
        self,
        document_path: str,
        *,
        limits: SchematicContractLimits | None = None,
    ) -> tuple[SchematicTextRecord, ...]:
        """Read retained authored annotations without CAD IO or text evaluation."""
        owner = getattr(self, "_file_owner", None)
        if owner is None:
            raise ValueError("schematic text requires a file-owned compilation")
        from .altium_schematic_text import _schematic_text_records, _text_limits

        return _schematic_text_records(
            owner.source_registration,
            document_path,
            limits=_text_limits(self._limits, limits),
        )

    def schematic_graphics(
        self, realized_page_ref: str, *, limits: SchematicContractLimits | None = None
    ) -> PreparedSchematicGraphics:
        """Produce one checked live scene and bindings from retained file ownership."""
        owner = getattr(self, "_file_owner", None)
        if owner is None:
            raise ValueError("schematic graphics requires a file-owned compilation")
        from .altium_schematic_graphics import prepare_schematic_graphics

        return prepare_schematic_graphics(
            self, owner, realized_page_ref, limits=limits or self._limits
        )

    def schematic_graphics_with_options(
        self,
        realized_page_ref: str,
        options: SchematicGraphicsOptions,
        *,
        limits: SchematicContractLimits | None = None,
    ) -> PreparedSchematicGraphics:
        """Produce one page with caller-set clock, date, document path,
        junction colour and SVG inputs; each None or False keeps Altium's rule."""
        owner = getattr(self, "_file_owner", None)
        if owner is None:
            raise ValueError("schematic graphics requires a file-owned compilation")
        from .altium_schematic_graphics import prepare_schematic_graphics

        return prepare_schematic_graphics(
            self,
            owner,
            realized_page_ref,
            limits=limits or self._limits,
            options=options,
        )

    @property
    def compiled_view(self) -> AltiumCompiledView:
        """Return the derived checked C0 relationships using existing identities."""
        return self._view

    def effective_component(
        self, instance_ref: str, instance_path: Sequence[str] = ()
    ) -> dto.CompilationComponentBase:
        """Derive base or selected-variant facts; reject incomplete named context."""
        self._check_query_input(
            {"instance_ref": instance_ref, "instance_path": list(instance_path)}
        )
        owner = definition_for(self._value, instance_path)
        instance = next(
            (row for row in owner.instances if row.id == instance_ref), None
        )
        if instance is None or not isinstance(
            instance.component, dto.CompilationComponent
        ):
            raise ValueError("physical component facts unavailable")
        base = instance.component.base
        updates = _effective_updates(owner, instance_ref, base)
        result = msgspec.structs.replace(base, **updates)
        raw = enforce_output_limit(_codec().encode(result), self._limits)
        preflight_json_bytes(raw, self._limits)
        return msgspec.json.decode(raw, type=dto.CompilationComponentBase)

    def select_source(
        self,
        source_key: dto.SchematicSourceKey,
        *,
        instance_path: Sequence[str] = (),
        realized_page_ref: str,
    ) -> dto.RealizedSourceSelectionC0:
        """Select schematic source in a realized page, preserving physical query scope."""
        self._check_query_input(
            {
                "source_key": source_key,
                "instance_path": list(instance_path),
                "realized_page_ref": realized_page_ref,
            }
        )
        source_key = self._source_key(source_key)
        owner = definition_for(self._value, instance_path)
        cache = self._definition_cache(owner)
        page = cache.pages_by_id.get(realized_page_ref)
        if page is None:
            raise ValueError("realized page reference unavailable")
        if source_key.document_path != page.document_path:
            raise ValueError("source document contradicts realized page ownership")
        selection = self._view.select_source(
            source_key, instance_path=instance_path, page_ref=page.physical_document_key
        )
        key_bytes = source_id(source_key)
        active = self._active_targets(
            owner, cache, key_bytes, page.physical_document_key, instance_path
        )
        selection = msgspec.structs.replace(
            selection,
            nets=[
                row
                for row in selection.nets
                if (tuple(row.instance_path), row.net_ref) in active
            ],
        )
        # Consumed names remain inactive; an independent admitted hierarchy
        # contact still connects to the canonical net. Never use this in validation.
        budget = QueryBudget(self._limits)
        budget.charge(len(selection.nets))
        nets = list(selection.nets)
        if source_key.locator.record_kind in {"port", "sheet_entry", "harness_entry"}:
            for net in cache.hierarchy_by_source.get((page.id, key_bytes), ()):
                target = dto.NetOccurrence(
                    instance_path=list(instance_path), net_ref=net
                )
                if target not in nets:
                    budget.charge()
                    nets.append(target)
        selection = msgspec.structs.replace(selection, nets=nets)
        result = self._report(
            dto.RealizedSourceSelectionC0(
                schema="altium_monkey.realized_source_selection.c0",
                realized_page_ref=realized_page_ref,
                physical_selection=selection,
            )
        )
        if not isinstance(result, dto.RealizedSourceSelectionC0):
            raise TypeError("realized selection codec returned an unexpected carrier")
        return result

    def _active_targets(
        self,
        owner: dto.CompilationDefinition,
        cache: _DefinitionQueryCache,
        key_bytes: bytes,
        physical: str,
        instance_path: Sequence[str],
    ) -> set[tuple[tuple[str, ...], str]]:
        path_tuple = tuple(instance_path)
        pair = (key_bytes, physical)
        result = {(path_tuple, net) for net in cache.active_field_nets.get(pair, ())}
        for binding in cache.bindings_by_source.get(pair, ()):
            for target in binding.targets:
                result.update(
                    (tuple(row.instance_path), row.net_ref)
                    for row in self._index.definition_target_nets(
                        owner.id, instance_path, target
                    )
                )
        return result

    def realized_sources_for_net(
        self, target: dto.NetOccurrence
    ) -> dto.RealizedNetSourcesC0:
        """Expand admitted physical associations into every realized drawing appearance."""
        target = self._target(target)
        physical = self._view.sources_for_net(target)
        budget = QueryBudget(self._limits)
        sources: dict[
            tuple[tuple[str, ...], str | None, bytes], dto.RealizedSourceOccurrence
        ] = {}
        for row in physical.sources:
            owner = definition_for(self._value, row.source.instance_path)
            for page in self._realized_pages(
                owner, row.source.source_key, row.page_ref
            ):
                key = (
                    tuple(row.source.instance_path),
                    page,
                    source_id(row.source.source_key),
                )
                if key not in sources:
                    budget.charge()
                    sources[key] = dto.RealizedSourceOccurrence(
                        source=row.source, realized_page_ref=page
                    )
        self._add_hierarchy_sources(target, sources, budget)
        issues: dict[bytes, dto.CompilationIssue] = {}
        for issue in physical.issues:
            for row in self._realized_issues(issue):
                key = _codec().encode(row)
                if key not in issues:
                    budget.charge()
                    issues[key] = row
        result = self._report(
            dto.RealizedNetSourcesC0(
                schema="altium_monkey.realized_net_sources.c0",
                target=target,
                sources=list(sources.values()),
                issues=list(issues.values()),
            )
        )
        if not isinstance(result, dto.RealizedNetSourcesC0):
            raise TypeError("realized net sources codec returned an unexpected carrier")
        return result

    def _add_hierarchy_sources(
        self,
        target: dto.NetOccurrence,
        sources: dict[
            tuple[tuple[str, ...], str | None, bytes], dto.RealizedSourceOccurrence
        ],
        budget: QueryBudget,
    ) -> None:
        for current in self._index.descendant_nets(target):
            owner = definition_for(self._value, current.instance_path)
            cache = self._definition_cache(owner)
            for contact, _net in cache.hierarchy_by_net.get(current.net_ref, ()):
                if not isinstance(contact.source, dto.CompilationExactSource):
                    continue
                source_key = contact.source.source_key
                key = (
                    tuple(current.instance_path),
                    contact.page_ref,
                    source_id(source_key),
                )
                if key not in sources:
                    budget.charge()
                    sources[key] = dto.RealizedSourceOccurrence(
                        source=dto.SourceOccurrence(
                            instance_path=list(current.instance_path),
                            source_key=source_key,
                        ),
                        realized_page_ref=contact.page_ref,
                    )

    def _source_key(self, key: dto.SchematicSourceKey) -> dto.SchematicSourceKey:
        raw = enforce_output_limit(_codec().encode(key), self._limits)
        preflight_json_bytes(raw, self._limits)
        return msgspec.json.decode(raw, type=dto.SchematicSourceKey)

    def _check_query_input(self, value: dict[str, object]) -> None:
        raw = enforce_output_limit(_codec().encode(value), self._limits)
        preflight_json_bytes(raw, self._limits)
        path = value.get("instance_path")
        if isinstance(path, list) and any(
            not isinstance(row, str) or not row for row in path
        ):
            raise ValueError("occurrence path requires nonempty identities")

    def _target(self, target: dto.NetOccurrence) -> dto.NetOccurrence:
        raw = enforce_output_limit(_codec().encode(target), self._limits)
        preflight_json_bytes(raw, self._limits)
        return msgspec.json.decode(raw, type=dto.NetOccurrence)

    def _report(
        self, value: dto.RealizedSourceSelectionC0 | dto.RealizedNetSourcesC0
    ) -> object:
        raw = enforce_output_limit(_codec().encode(value), self._limits)
        preflight_json_bytes(raw, self._limits)
        return _codec().decode(value.__wn_schema_id__, raw)

    def _realized_pages(
        self,
        owner: dto.CompilationDefinition,
        key: dto.CompiledSourceKey,
        physical_page: str | None,
    ) -> list[str | None]:
        if not isinstance(key, dto.SchematicSourceKey):
            return [None]
        pages = [
            row.id
            for row in pages_for(owner)
            if row.document_path == key.document_path
            and (physical_page is None or row.physical_document_key == physical_page)
        ]
        if not pages:
            raise ValueError("schematic association has no realized page")
        return list(pages)

    def _realized_issues(self, issue: dto.QueryIssue) -> list[dto.CompilationIssue]:
        original = [
            row
            for row in self._value.issues
            if project_issue(self._value, row) == issue
        ]
        if original:
            return original
        row = dto.CompilationIssue(
            source=issue.source, target=issue.target, reason=issue.reason
        )
        if not isinstance(issue.page_ref, str):
            return [row]
        path = issue_path(row)
        if path is None:
            raise ValueError("physical page issue has no owning occurrence")
        owner = definition_for(self._value, path)
        return [
            msgspec.structs.replace(row, realized_page_ref=page.id)
            for page in pages_for(owner)
            if page.physical_document_key == issue.page_ref
        ]


def _effective_updates(
    owner: dto.CompilationDefinition,
    instance_ref: str,
    base: dto.CompilationComponentBase,
) -> dict[str, object]:
    updates: dict[str, object] = {"parameters": dict(base.parameters)}
    change = _selected_change(owner, instance_ref)
    if change is None:
        return updates
    for field in ("fitted", "value", "footprint"):
        value = getattr(change, field)
        if not isinstance(value, UnsetType):
            updates[field] = value
    if isinstance(change.parameters, dict):
        updates["parameters"] = {**base.parameters, **change.parameters}
    return updates


def _selected_change(
    owner: dto.CompilationDefinition, instance_ref: str
) -> dto.CompilationVariantChange | None:
    if owner.selected_variant is None:
        return None
    variant = next(row for row in owner.variants if row.name == owner.selected_variant)
    if variant.issues:
        raise ValueError("selected variant has unresolved issues")
    return next(
        (row for row in variant.changes if row.instance_ref == instance_ref), None
    )
