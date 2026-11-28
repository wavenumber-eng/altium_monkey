"""Render a proved realized page from one retained base compiler generation."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from .altium_compiled_design_model import (
    AltiumCompiledComponent,
    AltiumCompiledPhysicalDocument,
)
from .altium_record_sch__component import AltiumSchComponent
from .altium_record_sch__designator import AltiumSchDesignator
from .sch_paint_ir._model import SchPaintIR

if TYPE_CHECKING:
    from .altium_schematic_graphics import SchematicGraphicsOptions
    from .sch_paint_ir._diagnostics import SchPaintDiagnostic
    from ._compilation_file import _OwnedDesignCompilation
    from ._compiler_source import _AdmittedComponentSource
    from ._sch_paint_source_context import _PaintSourceSettings
    from .altium_schdoc import AltiumSchDoc


def render_scene(
    owner: _OwnedDesignCompilation,
    page_ref: str,
    options: SchematicGraphicsOptions,
) -> tuple[SchPaintIR, int, str, str, tuple[SchPaintDiagnostic, ...]]:
    from ._prepared_graphics_metadata import CapturedModifiedDate
    from .sch_paint_ir import SchPaintView

    physical = _physical_page(owner, page_ref)
    ordinal, path, source = _retained_source(owner, physical)
    metadata = owner.graphics_context.sources[ordinal]
    if metadata.watermark_error is not None:
        raise metadata.watermark_error
    if metadata.watermarks is None:
        raise RuntimeError("prepared graphics has no watermark metadata or error")
    designator_warnings: list[SchPaintDiagnostic] = []
    overrides = _proved_designators(
        owner, physical, ordinal, warnings=designator_warnings
    )
    # Pinned clock values are parameter rows, as AltiumDesign pins them.
    pinned = {
        name: value
        for name, value in (
            ("CurrentDate", options.current_date),
            ("CurrentTime", options.current_time),
        )
        if value is not None
    }
    parameters = owner.graphics_context.project_parameters
    if parameters is not None and pinned:
        parameters = {**parameters, **pinned}
    request = (
        None
        if parameters is None
        else owner.design._prepare_proved_base_paint_request(
            owner.compiled,
            physical,
            page_ref,
            source,
            parameters,
            overrides,
            metadata.sheet_total,
        )
    )
    produced = source._build_paint_ir_result(
        include_border=True,
        project_parameters=(pinned or None)
        if request is None
        else request.project_parameters,
        designator_text_overrides=overrides if request is None else None,
        view=None
        if options.junction_colors is None
        else SchPaintView(junction_colors=options.junction_colors),
        sheet_watermarks=metadata.watermarks,
        _project_request=request,
        title_block_document_path=path,
        _prepared_document_path=path,
        _prepared_modified_date=metadata.modified_date
        if options.modified_date is None
        else CapturedModifiedDate(options.modified_date),
        _source_kind="physical_page",
        _caller_document_path=options.document_path,
    )
    # Drawing reports and continues: the diagnostics travel beside the scene.
    all_diagnostics = (
        (*designator_warnings, *produced.diagnostics)
        if designator_warnings
        else produced.diagnostics
    )
    return produced.document, ordinal, path, physical.id, all_diagnostics


def _physical_page(
    owner: _OwnedDesignCompilation, page_ref: str
) -> AltiumCompiledPhysicalDocument:
    contexts = owner.compiled._realized_page_context
    if contexts is None:
        raise ValueError("prepared generation has no realized page producer evidence")
    selected = [row for row in contexts if row.realized_page_ref == page_ref]
    if len(selected) != 1:
        raise ValueError("unknown or ambiguous prepared realized page")
    return next(
        row
        for row in owner.compiled.physical_documents
        if row.id == selected[0].physical_document_id
    )


def _retained_source(
    owner: _OwnedDesignCompilation, physical: AltiumCompiledPhysicalDocument
) -> tuple[int, str, AltiumSchDoc]:
    logical = next(
        row
        for row in owner.compiled.logical_documents
        if row.id == physical.logical_document_id
    )
    registration = owner.source_registration
    path = registration.paths[logical.id]
    if len(registration.documents[path]) != 1:
        raise ValueError("ambiguous prepared source document registration")
    source = registration.sources[logical.ordinal]._document
    if registration.documents[path][0] is not source:
        raise ValueError(
            "prepared logical source registration contradicts its document"
        )
    return logical.ordinal, path, source


def _proved_designators(
    owner: _OwnedDesignCompilation,
    physical: AltiumCompiledPhysicalDocument,
    ordinal: int,
    *,
    warnings: list[SchPaintDiagnostic] | None = None,
) -> dict[str, str]:
    from ._sch_paint_source_context import _PaintSourceSettings
    from .sch_paint_ir._diagnostics import SchPaintDiagnostic

    settings = _PaintSourceSettings()
    source = owner.source_registration.sources[ordinal]
    native: dict[str, list[AltiumSchComponent]] = defaultdict(list)
    for row in source._document.all_objects:
        if isinstance(row, AltiumSchComponent):
            native[str(row.unique_id or "")].append(row)
    transports = _designator_transports(native)
    admitted = {id(row.record): row for row in source.get_components()}
    result: dict[str, str] = {}
    record_owners: dict[str, object] = {}
    evidence = owner.compiled._component_body_evidence
    if evidence is None:
        raise ValueError("prepared base rendering lacks compiler body ownership proof")
    for body in evidence:
        if body.physical_document_id != physical.id:
            continue
        row = _exact_body_source(body, physical, native, admitted)
        if row is None:
            if warnings is not None:
                warnings.append(
                    SchPaintDiagnostic(
                        "warning",
                        "ambiguous_designator_override",
                        f"uid={body.source_object_id!r} designator={body.logical_designator!r}",
                        source_kind="physical_page",
                    )
                )
            continue
        try:
            key, value = _body_designator(owner, row, body, settings)
            if key is None:
                continue
            _check_override(result, record_owners, transports, row, key, value)
        except ValueError:
            # Duplicate or missing component UniqueIDs can make an individual
            # designator override ambiguous; fall back to stored text instead
            # of aborting the whole page.
            if warnings is not None:
                warnings.append(
                    SchPaintDiagnostic(
                        "warning",
                        "ambiguous_designator_override",
                        f"uid={body.source_object_id!r} designator={body.logical_designator!r}",
                        source_kind="physical_page",
                    )
                )
            continue
        record_owners[key] = row.record
        result[key] = value
    return result


def _designator_transports(
    native: dict[str, list[AltiumSchComponent]],
) -> dict[str, list[tuple[AltiumSchComponent, AltiumSchDesignator]]]:
    from .altium_schdoc import AltiumSchDoc

    result: dict[str, list[tuple[AltiumSchComponent, AltiumSchDesignator]]] = (
        defaultdict(list)
    )
    for candidates in native.values():
        for record in candidates:
            for child in record.children:
                if isinstance(child, AltiumSchDesignator):
                    keys = AltiumSchDoc._component_designator_override_keys(
                        record, child
                    )
                    for key in dict.fromkeys(keys):
                        result[key].append((record, child))
    return result


def _exact_body_source(
    body: AltiumCompiledComponent,
    physical: AltiumCompiledPhysicalDocument,
    native: dict[str, list[AltiumSchComponent]],
    admitted: dict[int, _AdmittedComponentSource],
) -> _AdmittedComponentSource | None:
    if body.logical_document_id != physical.logical_document_id:
        raise ValueError("compiled body contradicts physical/logical ownership")
    candidates = [
        admitted[id(candidate)]
        for candidate in native.get(body.source_object_id, ())
        if id(candidate) in admitted
    ]
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        pool = candidates
    elif not body.source_object_id:
        # Only fall back across components with empty UniqueIDs; never cross distinct non-empty UIDs.
        pool = [
            item
            for item in admitted.values()
            if not str(item.record.unique_id or "")
        ]
    else:
        return None
    if not body.logical_designator:
        return None
    by_designator = [
        item
        for item in pool
        if (
            (
                item._source_designator is not None
                and item._source_designator.text == body.logical_designator
            )
            or (
                getattr(item.record, "designator", None)
                == body.logical_designator
            )
        )
        and item.record.current_part_id == body.current_part_id
    ]
    if len(by_designator) == 1:
        return by_designator[0]
    by_lib = [
        item
        for item in by_designator
        if (item.record.lib_reference or "") == (body.lib_reference or "")
    ]
    if len(by_lib) == 1:
        return by_lib[0]
    return None


def _check_override(
    result: dict[str, str],
    owners: dict[str, object],
    transports: dict[str, list[tuple[AltiumSchComponent, AltiumSchDesignator]]],
    source: _AdmittedComponentSource,
    key: str,
    value: str,
) -> None:
    candidates = transports.get(key, ())
    if (
        len(candidates) != 1
        or candidates[0][0] is not source.record
        or candidates[0][1] is not source._source_designator
    ):
        raise ValueError(
            "designator override is ambiguous in the retained raw inventory"
        )
    if key in owners and owners[key] is not source.record:
        raise ValueError("physical designator record identity is ambiguous")
    if key in result and result[key] != value:
        raise ValueError(
            "compiled body display values contradict one source designator"
        )


def _body_designator(
    owner: _OwnedDesignCompilation,
    source: _AdmittedComponentSource,
    body: AltiumCompiledComponent,
    settings: _PaintSourceSettings,
) -> tuple[str | None, str]:
    from ._sch_source_projection import _component_bound_field_slots

    if not settings.expand_component_designators:
        return None, ""
    value = owner.design._physical_display_designator(
        body,
        multipart_naming_method=settings.multipart_naming_method,
        multipart_separator=settings.multipart_separator,
    )
    if not value:
        return None, ""
    designator = source._source_designator
    fields = _component_bound_field_slots(source.record.children)
    if designator is None or fields.get("designator") is not designator:
        raise ValueError("compiled body display has no exact owned source designator")
    key = owner.design._source_designator_record_id(source.record)
    if not key:
        raise ValueError("compiled body display has no retained designator identity")
    return key, value
