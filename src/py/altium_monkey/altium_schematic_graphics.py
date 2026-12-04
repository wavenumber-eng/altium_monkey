"""Controlled live schematic graphics paired with exact compiled source queries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import copy
from dataclasses import dataclass, fields, replace
from hashlib import sha256
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

import msgspec

from ._compiled_view_queries import QueryBudget
from ._compilation_projection import page_for, project_issue
from ._prepared_graphics_encoding import checked_report, paint_bytes, report_bytes
from ._prepared_graphics_scene import render_scene
from ._prepared_graphics_hotspots import connection_point_mil
from ._prepared_graphics_scope import (
    checked_design_scope,
    checked_instance_path,
    issue_applies,
)
from .altium_schematic_contract import (
    SchematicContractLimits,
    enforce_collection_limit,
    resolve_limits,
)
from .sch_compiled_design.generated import GeneratedStructuralCodec, models as dto
from .sch_paint_ir import SchJunctionColors, SchPaintSvgOptions, SchPaintSvgRenderer
from .sch_paint_ir._errors import SchPaintRenderError
from .sch_paint_ir._model import SchPaintIR, SchPaintGroup
from .sch_paint_ir._source_identity import source_links
from ._sch_source_admission import _SourceAdmission

if TYPE_CHECKING:
    from ._compilation_file import _OwnedDesignCompilation
    from .sch_paint_ir._diagnostics import SchPaintDiagnostic
    from .altium_compilation import AltiumCompilation
    from .altium_system import AltiumSystem


class SchematicGraphicsUnavailable(RuntimeError):
    """A specifically admitted unsupported display capability prevents this scene."""


@dataclass(frozen=True, slots=True)
class SchematicGraphicsOptions:
    """Caller-set drawing inputs for one page.

    Each None keeps Altium's own rule: the system clock for ``CurrentDate``
    and ``CurrentTime``, the source file's write date for ``ModifiedDate``,
    the page's source path for the displayed document path
    (``=DocumentFullPathAndName`` and the title-block File field), and the
    standalone automatic junction palette (navy). ``wrap_components`` wraps
    each component's drawing in one SVG group that names its source; the
    Paint IR is unchanged.
    """

    current_date: str | None = None
    current_time: str | None = None
    modified_date: str | None = None
    document_path: str | None = None
    junction_colors: SchJunctionColors | None = None
    wrap_components: bool = False


# These named provider omissions are capability boundaries, not an error prefix.
_UNSUPPORTED = frozenset({"unsupported_direct_label_footprint"})
_DECORATIVE = frozenset(
    {
        "root",
        "document",
        "background",
        "document_items",
        "synthetic",
        "editor_artwork",
        "transparent_back",
    }
)
_ELECTRICAL = frozenset(
    {
        "component",
        "pin",
        "wire",
        "bus",
        "bus_entry",
        "junction",
        "net_label",
        "power_port",
        "port",
        "sheet_symbol",
        "sheet_entry",
        "harness_connector",
        "harness_entry",
        "harness_type",
        "signal_harness",
        "parameter_set",
        "blanket",
        "compile_mask",
        "no_erc",
    }
)


_DEFAULT_LIMITS = SchematicContractLimits()


class PreparedSchematicGraphics:
    """Live Scene-to-authored-source proof, with checked root electrical context.

    The source basis does not certify every asserted System interconnection,
    current CAD freshness or permission to edit.
    """

    __slots__ = (
        "_paint",
        "_bindings",
        "_scene",
        "_svg",
        "_compilation",
        "_owner",
        "_page",
        "_scope",
        "_rows",
        "_admitted",
        "_limits",
        "_data",
        "_connection_points_mil",
        "_diagnostics",
    )

    _paint: bytes | None
    _bindings: bytes | None
    _scene: SchPaintIR
    _svg: bytes
    _compilation: AltiumCompilation
    _owner: _OwnedDesignCompilation
    _page: str
    _scope: dto.PaintBindingScope
    _rows: Mapping[str, dto.PaintOccurrenceBinding]
    _admitted: frozenset[bytes]
    _limits: SchematicContractLimits
    _data: dto.CompilationC0
    _connection_points_mil: Mapping[str, tuple[float, float]]
    _diagnostics: tuple[SchPaintDiagnostic, ...]

    def __init__(self) -> None:
        raise TypeError(
            "schematic graphics must be produced by a file-owned preparation"
        )

    @property
    def diagnostics(self) -> tuple[SchPaintDiagnostic, ...]:
        """Drawing diagnostics, beside the Paint IR.

        Objects left out (error), drawn by an unchecked rule (warning) or
        skipped as Altium skips them (info).
        """
        return self._diagnostics

    @property
    def connection_points_mil(self) -> Mapping[str, tuple[float, float]]:
        """Actual source hotspots in right/up mils, keyed by exact group occurrence.

        Missing entries do not authorize inferring a point from text or ink.
        This immutable live operation does not change Paint IR or C0 JSON.
        """
        return self._connection_points_mil

    @property
    def paint_ir_json(self) -> bytes:
        """Return the exact serialized scene named by the binding digest."""
        if self._paint is None:
            self._paint = paint_bytes(self._scene.to_dict(), self._limits)
        return self._paint

    @property
    def bindings_json(self) -> bytes:
        """Return checked bindings for every actual scene group."""
        if self._bindings is None:
            paint = self.paint_ir_json
            bindings = dto.PaintBindingsC0(
                schema="altium_monkey.paint_bindings.c0",
                paint_sha256=sha256(paint).hexdigest(),
                scope=self._scope,
                bindings=list(self._rows.values()),
                issues=[],
            )
            self._bindings = report_bytes(bindings, self._limits)
        return self._bindings

    @property
    def svg(self) -> bytes:
        """Return SVG from the same scene, with occurrence metadata enabled."""
        return self._svg

    def select_occurrence(self, occurrence_id: str) -> dto.PaintOccurrenceSelectionC0:
        """Select the direct retained sources of one actual scene occurrence."""
        if not isinstance(occurrence_id, str):
            raise TypeError("occurrence_id must be a string")
        report_bytes({"occurrence_id": occurrence_id}, self._limits)
        row = self._rows.get(occurrence_id)
        if row is None:
            raise ValueError("unknown Paint IR occurrence ID")
        budget = QueryBudget(self._limits)
        selections: list[dto.SourceSelectionC0] = []
        issues: list[dto.QueryIssue] = []
        for issue in row.issues:
            budget.charge()
            issues.append(_binding_issue(issue, self._scope))
        for key in row.source_keys:
            if not isinstance(key, dto.SchematicSourceKey):
                raise TypeError("prepared schematic binding has a non-schematic source")
            if _key(key) in self._admitted:
                budget.charge()
                selections.append(
                    self._compilation.select_source(
                        key,
                        instance_path=self._scope.instance_path,
                        realized_page_ref=self._page,
                    ).physical_selection
                )
        value = dto.PaintOccurrenceSelectionC0(
            schema="altium_monkey.paint_occurrence_selection.c0",
            scope=self._scope,
            occurrence_id=occurrence_id,
            source_binding_status=row.source_binding_status,
            association_basis="prepared_source",
            selections=selections,
            issues=issues,
        )
        return cast(
            dto.PaintOccurrenceSelectionC0,
            checked_report(value, value.__wn_schema_id__, self._limits),
        )

    def occurrences_for_net(
        self, target: dto.NetOccurrence
    ) -> dto.PaintOccurrencesForNetC0:
        """Find this page's occurrences through the checked root net query."""
        sources = self._compilation.realized_sources_for_net(target)
        keys = {
            _key(row.source.source_key)
            for row in sources.sources
            if row.source.instance_path == self._scope.instance_path
            and row.realized_page_ref == self._page
        }
        budget = QueryBudget(self._limits)
        occurrences: list[str] = []
        for row in self._rows.values():
            if any(_key(key) in keys for key in row.source_keys):
                budget.charge()
                occurrences.append(row.occurrence_id)
        issues: list[dto.QueryIssue] = []
        for issue in sources.issues:
            if not issue_applies(issue, self._scope.instance_path, self._page):
                continue
            budget.charge()
            issues.append(project_issue(self._data, issue))
        value = dto.PaintOccurrencesForNetC0(
            schema="altium_monkey.paint_occurrences_for_net.c0",
            scope=self._scope,
            target=sources.target,
            association_basis="prepared_source",
            occurrence_ids=occurrences,
            issues=issues,
        )
        return cast(
            dto.PaintOccurrencesForNetC0,
            checked_report(value, value.__wn_schema_id__, self._limits),
        )


def prepare_schematic_graphics(
    compilation: AltiumCompilation,
    owner: _OwnedDesignCompilation,
    realized_page_ref: str,
    *,
    instance_path: Sequence[str] = (),
    source_compilation: AltiumCompilation | None = None,
    limits: SchematicContractLimits | None = None,
    options: SchematicGraphicsOptions | None = None,
) -> PreparedSchematicGraphics:
    if not isinstance(realized_page_ref, str):
        raise TypeError("realized_page_ref must be a string")
    if options is None:
        options = SchematicGraphicsOptions()
    elif not isinstance(options, SchematicGraphicsOptions):
        raise TypeError("options must be SchematicGraphicsOptions")
    source_compilation = (
        compilation if source_compilation is None else source_compilation
    )
    active = _pair_limits(
        _pair_limits(compilation._limits, source_compilation._limits), limits
    )
    occurrence_path = checked_instance_path(instance_path, active)
    default_limits = active == _DEFAULT_LIMITS
    if not default_limits:
        report_bytes({"realized_page_ref": realized_page_ref}, active)
    data, definition = checked_design_scope(
        compilation, source_compilation, owner, occurrence_path
    )
    page = page_for(definition, realized_page_ref)
    scene, ordinal, path, physical, diagnostics = _render_checked_scene(
        owner, page, options
    )
    scope = dto.PaintBindingScope(
        instance_path=list(occurrence_path), document_path=path, page_ref=physical
    )
    enforce_collection_limit(
        len(scene.groups),
        min(active.max_array_elements, active.max_graphical_links),
        "/bindings",
        "paint occurrence limit exceeded",
    )
    admitted = _admitted_sources(definition, physical)
    painted_sources = frozenset(
        group.source.source_key for group in scene.groups if group.source is not None
    )
    raw_sources, source_points, source_slots = _raw_sources(
        owner, ordinal, path, active, painted_sources
    )
    rows = _bindings_for_scene(scene, path, raw_sources, admitted, active)
    if default_limits:
        _check_bindings_for_scene(
            scene,
            scope,
            rows,
            path,
            physical,
            raw_sources,
            instance_path=occurrence_path,
        )
        raw_paint: bytes | None = None
        raw_bindings: bytes | None = None
        checked_scope = scope
        checked_rows: Sequence[dto.PaintOccurrenceBinding] = rows
    else:
        raw_paint = paint_bytes(scene.to_dict(), active)
        bindings = dto.PaintBindingsC0(
            schema="altium_monkey.paint_bindings.c0",
            paint_sha256=sha256(raw_paint).hexdigest(),
            scope=scope,
            bindings=rows,
            issues=[],
        )
        _check_pair(
            scene,
            raw_paint,
            bindings,
            path,
            physical,
            raw_sources,
            instance_path=occurrence_path,
        )
        raw_bindings = report_bytes(bindings, active)
        checked = GeneratedStructuralCodec().decode(
            bindings.__wn_schema_id__, raw_bindings
        )
        if not isinstance(checked, dto.PaintBindingsC0):
            raise TypeError("paint binding codec returned an unexpected carrier")
        checked_scope = checked.scope
        checked_rows = checked.bindings
    svg_diagnostics: list[SchPaintDiagnostic] = []
    svg = (
        SchPaintSvgRenderer(
            SchPaintSvgOptions(
                include_group_metadata=True, wrap_components=options.wrap_components
            )
        )
        ._render(
            scene,
            _svg_diagnostics=svg_diagnostics,
            _output_limit=None if default_limits else active.max_output_bytes,
        )
        .encode("utf-8")
    )
    result = object.__new__(PreparedSchematicGraphics)
    result._paint, result._bindings, result._scene, result._svg = (
        raw_paint,
        raw_bindings,
        scene,
        svg,
    )
    result._owner, result._page, result._scope = owner, realized_page_ref, checked_scope
    result._rows = MappingProxyType({row.occurrence_id: row for row in checked_rows})
    result._limits, result._admitted, result._data = active, admitted, data
    resolved_svg_diags = tuple(
        replace(diag, source_slot=source_slots.get(diag.source.source_key))
        if diag.source is not None and diag.source_slot is None
        else diag
        for diag in svg_diagnostics
    )
    combined_diagnostics = tuple(
        sorted(
            (*diagnostics, *resolved_svg_diags),
            key=lambda item: -1 if item.source_slot is None else item.source_slot,
        )
    )
    result._diagnostics = combined_diagnostics
    result._compilation = _query_snapshot(compilation, active)
    result._connection_points_mil = MappingProxyType(
        {
            group.occurrence_id: source_points[group.source.source_key]
            for group in scene.groups
            if group.source is not None and group.source.source_key in source_points
        }
    )
    return result


def prepare_system_schematic_graphics(
    system: AltiumSystem,
    realized_page_ref: str,
    *,
    instance_path: Sequence[str],
    limits: SchematicContractLimits | None = None,
) -> PreparedSchematicGraphics:
    from ._compilation_projection import definition_for

    root = system.compilation
    path = checked_instance_path(instance_path, _pair_limits(root._limits, limits))
    definition = definition_for(root._value, path)
    if definition.kind == "system":
        raise SchematicGraphicsUnavailable("System drawing graphics are not supported")
    child = system.prepared_design_for_definition(definition.id).compilation
    owner = getattr(child, "_file_owner", None)
    if owner is None:
        raise ValueError("System child graphics requires file-owned source preparation")
    return prepare_schematic_graphics(
        root,
        owner,
        realized_page_ref,
        instance_path=path,
        source_compilation=child,
        limits=limits,
    )


def _binding_issue(
    issue: dto.LocalIssue, scope: dto.PaintBindingScope
) -> dto.QueryIssue:
    from msgspec import UNSET

    if not isinstance(scope.page_ref, str):
        raise ValueError("prepared schematic binding requires a physical page scope")
    source = (
        UNSET
        if issue.source_key is UNSET
        else dto.SourceOccurrence(
            instance_path=list(scope.instance_path), source_key=issue.source_key
        )
    )
    return dto.QueryIssue(source=source, reason=issue.reason, page_ref=scope.page_ref)


def _query_snapshot(
    compilation: AltiumCompilation, limits: SchematicContractLimits
) -> AltiumCompilation:
    if limits == compilation._limits:
        return compilation
    # Retain the already checked immutable data; only request ceilings change.
    result = copy(compilation)
    view = copy(compilation._view)
    index = copy(compilation._index)
    index.limits = limits
    view._limits, view._index = limits, index
    result._limits, result._view, result._index = limits, view, index
    return result


def _pair_limits(
    retained: SchematicContractLimits, requested: SchematicContractLimits | None
) -> SchematicContractLimits:
    if requested is None:
        return retained
    requested = resolve_limits(requested)
    return SchematicContractLimits(
        **{
            row.name: min(getattr(retained, row.name), getattr(requested, row.name))
            for row in fields(retained)
        }
    )


def _render_checked_scene(
    owner: _OwnedDesignCompilation,
    page: dto.CompilationPage,
    options: SchematicGraphicsOptions,
) -> tuple[SchPaintIR, int, str, str, tuple[SchPaintDiagnostic, ...]]:
    try:
        scene, ordinal, path, physical, diagnostics = render_scene(
            owner, page.id, options
        )
    except SchPaintRenderError as error:
        if error.code == "render" and error.reason in _UNSUPPORTED:
            raise SchematicGraphicsUnavailable(error.reason) from error
        raise
    if page.document_path != path or page.physical_document_key != physical:
        raise ValueError("retained graphics proof contradicts checked page ownership")
    return scene, ordinal, path, physical, diagnostics


def _key(source: dto.CompiledSourceKey) -> bytes:
    return msgspec.json.encode(source)


def _admitted_sources(
    root: dto.CompilationDefinition, physical: str
) -> frozenset[bytes]:
    source = root.source
    if not isinstance(source, dto.CompilationDesignSource):
        raise ValueError("checked Design has no schematic source inventory")
    return frozenset(
        [
            *(
                _key(row.source_key)
                for row in source.source_bindings
                if row.physical_document_key == physical
            ),
            *(
                _key(row.source_key)
                for row in source.fields
                if any(
                    context.physical_document_key == physical
                    for context in row.contexts
                )
            ),
        ]
    )


def _raw_sources(
    owner: _OwnedDesignCompilation,
    ordinal: int,
    path: str,
    limits: SchematicContractLimits,
    painted_sources: frozenset[str],
) -> tuple[
    Mapping[str, dto.SchematicSourceKey],
    Mapping[str, tuple[float, float]],
    Mapping[str, int],
]:
    registration = owner.source_registration.sources[ordinal]
    records = tuple(registration._document.all_objects)
    enforce_collection_limit(
        len(records),
        limits.max_array_elements,
        "/sources",
        "retained source count limit exceeded",
    )
    parents = {id(row): registration._source_parent(row) for row in records}
    admission = _SourceAdmission.for_rendering(
        records, parents=parents, document_root=registration._document.sheet
    )
    links = source_links(
        records,
        admission.parent_by_source_id,
        set(parents),
        portable_source_identity=True,
    )
    result: dict[str, dto.SchematicSourceKey] = {}
    points: dict[str, tuple[float, float]] = {}
    slots: dict[str, int] = {}
    check_limits = limits != _DEFAULT_LIMITS
    for slot, record in enumerate(records):
        link = links.get(id(record))
        if link is not None:
            locator = msgspec.convert(
                msgspec.to_builtins(link.locator), type=dto.OwnedSourceLocator
            )
            key = dto.SchematicSourceKey(document_path=path, locator=locator)
            if check_limits:
                report_bytes(key, limits)
            result[link.source_key] = key
            slots[link.source_key] = slot
            point = (
                connection_point_mil(record, parents, admission)
                if link.source_key in painted_sources
                else None
            )
            if point is not None:
                points[link.source_key] = point
    return MappingProxyType(result), MappingProxyType(points), MappingProxyType(slots)


def _bindings_for_scene(
    scene: SchPaintIR,
    path: str,
    raw: Mapping[str, dto.SchematicSourceKey],
    admitted: frozenset[bytes],
    limits: SchematicContractLimits,
) -> list[dto.PaintOccurrenceBinding]:
    result: list[dto.PaintOccurrenceBinding] = []
    enforce_collection_limit(
        len(scene.groups),
        limits.max_graphical_links,
        "/bindings",
        "paint occurrence limit exceeded",
    )
    for group in scene.groups:
        if group.source is None:
            decorative = group.role in _DECORATIVE
            row = dto.PaintOccurrenceBinding(
                occurrence_id=group.occurrence_id,
                source_binding_status="not_applicable" if decorative else "unresolved",
                source_keys=[],
                issues=[]
                if decorative
                else [
                    dto.LocalIssue(
                        reason="Paint group has no governed direct source evidence"
                    )
                ],
            )
        else:
            key = _group_source(group, path, raw)
            issues = (
                []
                if _key(key) in admitted or group.source.record_kind not in _ELECTRICAL
                else [
                    dto.LocalIssue(
                        source_key=key,
                        reason="Retained authored source is not admitted in the compiled page source inventory",
                    )
                ]
            )
            row = dto.PaintOccurrenceBinding(
                occurrence_id=group.occurrence_id,
                source_binding_status="exact",
                source_keys=[key],
                issues=issues,
            )
        result.append(row)
    return result


def _group_source(
    group: SchPaintGroup, path: str, raw: Mapping[str, dto.SchematicSourceKey]
) -> dto.SchematicSourceKey:
    link = group.source
    if link is None:
        raise TypeError("source group has no direct link")
    key = raw.get(link.source_key)
    if (
        key is None
        or key.document_path != path
        or msgspec.to_builtins(key.locator) != link.to_dict()["locator"]
    ):
        raise ValueError(
            "Paint IR source link contradicts retained full source identity"
        )
    if link.record_kind != key.locator.record_kind:
        raise ValueError("Paint IR source kind contradicts its locator")
    return key


def _check_bindings_for_scene(
    scene: SchPaintIR,
    scope: dto.PaintBindingScope,
    binding_rows: Sequence[dto.PaintOccurrenceBinding],
    path: str,
    physical: str,
    raw: Mapping[str, dto.SchematicSourceKey],
    *,
    instance_path: Sequence[str] = (),
) -> None:
    _check_scope(scope, path, physical, instance_path)
    groups = {row.occurrence_id: row for row in scene.groups}
    rows = {row.occurrence_id: row for row in binding_rows}
    if (
        len(groups) != len(scene.groups)
        or len(rows) != len(binding_rows)
        or set(rows) != set(groups)
    ):
        raise ValueError("paint bindings require one row for every actual scene group")
    for identity, group in groups.items():
        expected = [] if group.source is None else [_group_source(group, path, raw)]
        if rows[identity].source_keys != expected:
            raise ValueError(
                "paint binding sources contradict direct scene source evidence"
            )
        _check_binding_status(group, rows[identity])


def _check_pair(
    scene: SchPaintIR,
    paint: bytes,
    bindings: dto.PaintBindingsC0,
    path: str,
    physical: str,
    raw: Mapping[str, dto.SchematicSourceKey],
    *,
    instance_path: Sequence[str] = (),
) -> None:
    if bindings.paint_sha256 != sha256(paint).hexdigest():
        raise ValueError(
            "paint bindings digest does not name the exact serialized scene"
        )
    _check_bindings_for_scene(
        scene,
        bindings.scope,
        bindings.bindings,
        path,
        physical,
        raw,
        instance_path=instance_path,
    )


def _check_scope(
    scope: dto.PaintBindingScope,
    path: str,
    physical: str,
    instance_path: Sequence[str],
) -> None:
    if (
        scope.instance_path != list(instance_path)
        or scope.document_path != path
        or scope.page_ref != physical
    ):
        raise ValueError("paint bindings scope contradicts the retained page")


def _check_binding_status(
    group: SchPaintGroup, row: dto.PaintOccurrenceBinding
) -> None:
    if group.source is not None:
        if row.source_binding_status != "exact":
            raise ValueError("proved direct scene source requires an exact binding")
    elif group.role in _DECORATIVE:
        if row.source_binding_status != "not_applicable" or row.issues:
            raise ValueError(
                "source-less structural group requires a decorative binding"
            )
    elif row.source_binding_status not in {"unresolved", "partial"} or not row.issues:
        raise ValueError(
            "missing scene source proof requires an explicit binding issue"
        )
