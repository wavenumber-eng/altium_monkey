"""Checked compiled Design/System relationships and scoped source queries."""

from __future__ import annotations

from functools import cache
from collections.abc import Sequence

from . import _compiled_view_queries as queries
from ._compiled_view_index import ViewIndex
from ._compiled_view_validation import validate_sources
from .altium_schematic_contract import (
    SchematicContractLimits,
    enforce_output_limit,
    preflight_json_bytes,
    preflight_json_text,
    resolve_limits,
)
from .altium_structural_graph import AltiumStructuralGraph
from .sch_compiled_design.generated import GeneratedStructuralCodec
from .sch_compiled_design.generated import models as dto


from functools import partial
from ._generated_codecs import cached_structural_codec

_codec = partial(cached_structural_codec, GeneratedStructuralCodec)


def _decode(
    raw: bytes | str, limits: SchematicContractLimits | None
) -> dto.CompiledViewC0:
    if isinstance(raw, bytes):
        preflight_json_bytes(raw, limits)
    else:
        preflight_json_text(raw, limits)
    value = _codec().decode(dto.CompiledViewC0.__wn_schema_id__, raw)
    if not isinstance(value, dto.CompiledViewC0):
        raise TypeError("compiled view codec returned an unexpected carrier")
    return value


class AltiumCompiledView:
    """Detached checked relationship snapshot; names are never identity joins."""

    def __init__(
        self,
        value: dto.CompiledViewC0,
        *,
        limits: SchematicContractLimits | None = None,
    ) -> None:
        """Copy and validate a relationship DTO under optional caller limits."""
        self._limits = resolve_limits(limits)
        self._raw = _codec().encode(value)
        self._value = _decode(self._raw, limits)
        self._index = ViewIndex(self._value, self._limits)
        self._graph = AltiumStructuralGraph(
            dto.CompiledStructureC0(
                schema="altium_monkey.structural_graph.c0",
                root_definition_ref=self._value.root_definition_ref,
                definitions=[
                    dto.StructuralDefinition(
                        id=row.id,
                        instances=row.instances,
                        terminals=row.terminals,
                        nets=row.nets,
                        net_bridges=row.net_bridges,
                        bridged_groups=row.bridged_groups,
                    )
                    for row in self._value.definitions
                ],
                gaps=[row.reason for row in self._value.issues],
            ),
            limits=limits,
        )
        validate_sources(self._index, self._graph, self._limits)

    @classmethod
    def from_json(
        cls, data: bytes | str, *, limits: SchematicContractLimits | None = None
    ) -> AltiumCompiledView:
        """Decode bounded JSON and check electrical and source relationships."""
        return cls(_decode(data, limits), limits=limits)

    def to_dto(self) -> dto.CompiledViewC0:
        """Return a detached generated DTO without exposing snapshot mutation."""
        return _decode(self._raw, self._limits)

    def to_json(self, *, limits: SchematicContractLimits | None = None) -> bytes:
        """Serialize the snapshot using the configured or supplied output limits."""
        return enforce_output_limit(self._raw, limits or self._limits)

    def structural_graph(self) -> AltiumStructuralGraph:
        """Return the checked electrical membership wrapper for this snapshot."""
        return self._graph

    def _report(
        self, value: dto.SourceSelectionC0 | dto.NetExplanationC0 | dto.NetSourcesC0
    ) -> object:
        raw = enforce_output_limit(_codec().encode(value), self._limits)
        return _codec().decode(value.__wn_schema_id__, raw)

    def select_source(
        self,
        source_key: dto.CompiledSourceKey,
        *,
        instance_path: Sequence[str] = (),
        page_ref: str | None = None,
    ) -> dto.SourceSelectionC0:
        """Resolve an exact owned source selector in an instance and page scope.

        Aggregate sources return incident net sets. A graphic-only schematic
        object (a line, shape, text, note or image) with no authored field and
        no source binding returns an empty selection with no issue; any other
        unknown selector or an invalid scope raises ``ValueError``. Imported
        source evidence does not establish CAD freshness or permission to edit.
        """
        report = self._report(
            queries.select_source(self._index, source_key, instance_path, page_ref)
        )
        if not isinstance(report, dto.SourceSelectionC0):
            raise TypeError("source query codec returned an unexpected carrier")
        return report

    def explain_net(self, target: dto.NetOccurrence) -> dto.NetExplanationC0:
        """Return compiled names, contributor fields and impacts for a scoped net."""
        report = self._report(queries.explain_net(self._index, target))
        if not isinstance(report, dto.NetExplanationC0):
            raise TypeError("net query codec returned an unexpected carrier")
        return report

    def sources_for_net(self, target: dto.NetOccurrence) -> dto.NetSourcesC0:
        """Return admitted source/page associations and retained coverage issues.

        System nets expand admitted child membership. Associations do not promise
        visible paint groups or a complete geometric wire route.
        """
        self._index.net(target)
        report = self._report(queries.sources_for_net(self._index, target))
        if not isinstance(report, dto.NetSourcesC0):
            raise TypeError("source query codec returned an unexpected carrier")
        return report

    def impacts_for_field(self, key: dto.FieldKey) -> tuple[dto.FieldImpact, ...]:
        """Return every consuming occurrence of a project-qualified authored field."""
        return tuple(queries.field_impacts(self._index, key))
