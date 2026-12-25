"""Direct ordered Paint IR assembly for ordinary unadorned SchDoc sources."""

from __future__ import annotations

from ._errors import SchPaintError, _record_preparation_diagnostic
from ._diagnostics import error_diagnostic, resolve_diagnostics
from ._diagnostics import SchPaintDiagnostic

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from functools import partial
from dataclasses import dataclass, field, replace
import datetime
from pathlib import Path
from types import MappingProxyType, TracebackType
from typing import TYPE_CHECKING, Literal

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey._sch_managed_matrix import NativeMatrixError, NativeMatrixSession
from altium_monkey.altium_schdoc import (
    AltiumSchDoc,
    _PreparedProjectComponentBounds,
    _display_document_path,
    _shorten_managed_title_block_path,
)
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_record_sch__signal_harness import AltiumSchSignalHarness
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__harness_entry import AltiumSchHarnessEntry
from altium_monkey.altium_record_sch__power_port import (
    AltiumSchPowerPort,
    _is_bus_string,
)
from altium_monkey.altium_record_sch__object_definition import AltiumSchObjectDefinition
from altium_monkey.altium_record_types import CoordPoint, SchPrimitive
from altium_monkey.altium_record_sch__elliptical_arc import AltiumSchEllipticalArc
from altium_monkey.altium_record_sch__line import AltiumSchLine
from altium_monkey.altium_record_sch__polygon import AltiumSchPolygon
from altium_monkey.altium_record_sch__piechart import AltiumSchPieChart
from altium_monkey.altium_record_sch__no_erc import AltiumSchNoErc
from altium_monkey.altium_record_sch__sheet import (
    AltiumSchSheet,
    DocumentBorderStyle,
    SHEET_STYLE_DESCRIPTIONS,
)
from altium_monkey.altium_record_sch__template import AltiumSchTemplate
from altium_monkey._sch_paint_source_context import (
    _PaintSourceContext,
    _PaintSourceSettings,
    _BlanketRenderBudget,
)
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__image import AltiumSchImage
from altium_monkey.altium_record_sch__text_frame import AltiumSchTextFrame
from altium_monkey.altium_record_sch__note import AltiumSchNote
from altium_monkey.altium_record_sch__blanket import AltiumSchBlanket
from altium_monkey.altium_record_sch__compile_mask import AltiumSchCompileMask
from altium_monkey.altium_record_sch__parameter_set import AltiumSchParameterSet
from altium_monkey.altium_text_semantics import altium_name_key
from altium_monkey.altium_record_sch__ellipse import AltiumSchEllipse
from altium_monkey.altium_record_sch__bezier import AltiumSchBezier
from altium_monkey.altium_record_sch__arc import AltiumSchArc
from altium_monkey.altium_record_sch__polyline import AltiumSchPolyline
from altium_monkey.altium_record_sch__rectangle import AltiumSchRectangle
from altium_monkey.altium_record_sch__rounded_rectangle import AltiumSchRoundedRectangle
from altium_monkey.altium_record_sch__net_label import AltiumSchNetLabel
from altium_monkey.altium_record_sch__cross_sheet_connector import (
    AltiumSchCrossSheetConnector,
)
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey.altium_record_sch__bus_entry import AltiumSchBusEntry
from altium_monkey.altium_record_sch__junction import AltiumSchJunction

from ._errors import SchPaintRenderError
from ._model import SchPaintIR
from ._producer import SceneBuilder
from ._producer_arc_native import arc_has_items
from ._producer_elliptical_arc_native import elliptical_arc_has_items
from ._producer_polygon_native import polygon_has_items
from ._producer_component import (
    PreparedComponent,
    QualifiedDocumentContacts,
    qualify_document_contacts,
    qualify_editor_component_contacts,
    prepare_owned_component,
    prepare_owned_project_component,
    prepare_owned_public_component,
    emit_owned_component,
)
from ._producer_noerc import emit_noerc_body, noerc_hotspot_points
from ._producer_powerport import (
    _check_source as _check_power_source,
    emit_default_powerport,
    emit_powerport_junctions,
    powerport_hotspot_points,
)
from ._producer_custom_powerport import (
    CustomGraphic,
    CustomPowerChild,
    CustomPowerFacts,
    custom_powerport_hotspot_points,
    emit_custom_powerport_body,
    emit_custom_powerport_children,
    prepare_custom_powerport,
)
from ._producer_label import LabelPainter
from ._producer_images import (
    ImagePainter,
    ImageRequestContext,
    document_image_error_text,
)
from ._artwork import SheetWatermark
from ._producer_artwork import emit_watermarks
from ._producer_textframe import emit_textframe, textframe_display_text
from ._producer_parameters import (
    OrdinaryParameters,
    ParameterRequest,
    PublicOrdinaryParameters,
    prepare_ordinary_parameters,
)
from ._producer_template import (
    PreparedTemplate,
    TemplateSource,
    emit_template,
    prepare_template,
)
from ._producer_note import emit_note
from ._producer_blanket import (
    PreparedBlanket,
    prepare_blanket,
    emit_blanket_transparent_back,
    emit_blanket_body,
)
from ._producer_compilemask import CompileMaskPaintContext, emit_compilemask_body
from ._producer_parameterset import (
    PreparedParameterSet,
    prepare_parameterset,
    emit_parameterset_body,
    emit_parameterset_children,
    parameterset_junction_points,
    parameterset_hotspot_points,
)
from ._producer_connections import (
    EditorConnections,
    ElectricalSource,
    QualifiedEditorContacts,
    hot_spots,
    native_point,
    port_points,
)
from ._producer_contacts import (
    prepare_editor_contacts,
    retain_saved_editor_sources,
    sheet_entry_contact_point,
)
from ._producer_harnessentry import harness_entry_point, harness_frame
from ._producer_component_fields import PreparedField
from ._producer_connectors import (
    EffectivePortSettings,
    emit_connector,
    emit_port_children,
    prepare_port_fields,
    qualify_non_harness_port_context,
)
from ._producer_harnessconnector import (
    DocumentHarnesses,
    emit_harness_connector,
    prepare_document_harnesses,
    HarnessPortState,
)
from ._producer_hotspots import emit_hotspots
from ._producer_harness import emit_harness_body, prepare_harness_body
from ._producer_nettext import NetTextPainter, emit_netlabel
from ._producer_wires import (
    EffectiveJunctionColors,
    EffectiveJunctionSettings,
    emit_junctions,
    emit_junction_body,
    emit_junction_points,
    emit_manual_junction_status,
    emit_wire,
)
from ._producer_sheetowners import (
    SheetOwnerRequest,
    SheetOwners,
    emit_sheet_owner,
    prepare_sheet_owners,
)
from ._producer_shapes import DocumentShapeSource, emit_document_shape
from ._producer_sheet import SheetLayout, emit_background, emit_sheet, sheet_layout
from ._producer_titleblock import (
    StandardTitleBlockText,
    TitleBlockContext,
    emit_ansi_titleblock,
    emit_standard_titleblock,
)
from ._source_identity import direct_source_links
from . import generated as dto
from ._view import SchPaintView

if TYPE_CHECKING:
    from altium_monkey.altium_design import _LogicalPaintRequest, _PhysicalPaintRequest

type PrimitiveSource = (
    AltiumSchLabel
    | DocumentShapeSource
    | ElectricalSource
    | AltiumSchNoErc
    | AltiumSchPowerPort
    | AltiumSchImage
    | AltiumSchTextFrame
    | AltiumSchNote
    | AltiumSchBlanket
    | AltiumSchJunction
)
type DirectiveSource = AltiumSchCompileMask | AltiumSchParameterSet
type DocumentSource = (
    PrimitiveSource
    | DirectiveSource
    | AltiumSchComponent
    | AltiumSchTemplate
    | AltiumSchSheetSymbol
    | AltiumSchHarnessConnector
)
type MaskBounds = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class DirectDocumentResult:
    """An immutable scene and request-local source occurrence lookup."""

    document: SchPaintIR
    occurrence_by_source_id: Mapping[int, str]
    diagnostics: tuple[SchPaintDiagnostic, ...] = ()
    automatic_junction_occurrences: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict
    )


@dataclass(frozen=True, slots=True)
class _OrdinaryDocumentRequest:
    view: SchPaintView
    current_date: datetime.date | None
    title_block_document_path: str | None


def _collect_painted_document_sources(
    document: AltiumSchDoc,
    admission: _SourceAdmission,
    sheet: AltiumSchSheet,
    diagnostics: list[SchPaintDiagnostic],
    context: str,
    diagnosed_source_ids: set[int],
) -> list[DocumentSource]:
    painted: list[DocumentSource] = []
    for source in _first_level_sources(document, admission, sheet):
        try:
            drawable = (
                source
                if type(source) is AltiumSchTemplate
                else _document_source(source)
            )
        except SchPaintError as error:
            _record_preparation_diagnostic(
                diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=context,
            )
            diagnosed_source_ids.add(id(source))
            continue
        if drawable is not None:
            painted.append(drawable)
    return painted


def _prune_diagnosed_document_items(
    painted: Sequence[DocumentSource],
    components: dict[int, PreparedComponent],
    templates: dict[int, PreparedTemplate],
    admission: _SourceAdmission,
    sheet_owners: SheetOwners | None,
    *,
    contacts_unavailable: bool,
    diagnostics: list[SchPaintDiagnostic],
    context: str,
    diagnosed_source_ids: set[int],
) -> None:
    for key, component in tuple(components.items()):
        parent = admission.parent(component.source)
        if type(parent) is AltiumSchTemplate and id(parent) in diagnosed_source_ids:
            del components[key]
            diagnosed_source_ids.update(component.painted_source_ids)
    for key, owner in tuple(templates.items()):
        templates[key] = replace(
            owner,
            children=tuple(
                child
                for child in owner.children
                if id(child) not in diagnosed_source_ids
            ),
        )
    if not contacts_unavailable:
        return
    assert sheet_owners is not None and sheet_owners.contact_error is not None
    for source in painted:
        if not isinstance(
            source,
            (
                AltiumSchPort,
                AltiumSchCrossSheetConnector,
                AltiumSchPowerPort,
                AltiumSchHarnessConnector,
                AltiumSchSignalHarness,
                AltiumSchWire,
            ),
        ):
            continue
        _record_preparation_diagnostic(
            diagnostics,
            sheet_owners.contact_error,
            source,
            owner=admission.parent(source),
            source_objects=admission.source_objects,
            parents=admission.parent_by_source_id,
            context=context
            + ": contact-dependent presentation omitted; independent body retained when supported",
        )
        if isinstance(
            source,
            (
                AltiumSchPort,
                AltiumSchCrossSheetConnector,
                AltiumSchPowerPort,
                AltiumSchHarnessConnector,
            ),
        ):
            diagnosed_source_ids.add(id(source))


def produce_document(
    document: AltiumSchDoc,
    *,
    view: SchPaintView | None = None,
    project_parameters: dict[str, str] | None = None,
    title_block_document_path: str | None = None,
    parameter_request: ParameterRequest | None = None,
    sheet_owner_request: SheetOwnerRequest | None = None,
    include_border: bool = True,
    sheet_watermarks: tuple[SheetWatermark, ...] = (),
    _source_kind: Literal["schdoc", "physical_page"] = "schdoc",
    _project_request: _LogicalPaintRequest | _PhysicalPaintRequest | None = None,
    _junction_settings: EffectiveJunctionSettings | None = None,
    _junction_colors: EffectiveJunctionColors | None = None,
    _port_settings: EffectivePortSettings | None = None,
    _designator_text_overrides: Mapping[str, str] | None = None,
    _empty_value_text_color: int | None = None,
    # Display Cross-Overs is an application preference; Altium's default
    # preferences leave it off for every document, compiled or free.
    _harness_crossovers_display: bool = False,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> DirectDocumentResult:
    """Construct a supported parsed sheet with ordinary GUI title inputs.

    Absent parameter context selects the detached fresh-free request. Public
    callers explicitly supply their ordinary compatibility context.
    """
    if _svg_diagnostics is None:
        _svg_diagnostics = []
    if _diagnosed_source_ids is None:
        _diagnosed_source_ids = set()
    _require_project_junction_settings(_project_request, _junction_settings)
    project_parameters, _source_kind, sheet_watermarks = _project_document_inputs(
        document, _project_request, project_parameters, sheet_watermarks, _source_kind
    )
    request = _ordinary_document_request(
        view, project_parameters, title_block_document_path
    )
    sheet = document.sheet
    if sheet is None:
        raise SchPaintRenderError("render", "unsupported_direct_document_sheet")
    admission = _document_admission(
        document,
        _project_request,
        ordinary_public=isinstance(parameter_request, PublicOrdinaryParameters),
    )
    settings = request.view
    _junction_colors = _requested_junction_colors(settings, _junction_colors)
    effective_system_font = _effective_system_font(document, sheet, _svg_diagnostics)
    layout = sheet_layout(sheet, grid=settings.grid, _svg_diagnostics=_svg_diagnostics)
    if layout.system_font != effective_system_font:
        layout = replace(layout, system_font=effective_system_font)
    project_context, project_display = _document_display_context(
        document,
        sheet,
        layout,
        admission,
        parameter_request,
        project_parameters,
        _project_request,
        _designator_text_overrides,
    )
    _require_sheet_owner_project_contacts(admission, _project_request)
    active_masks = _expanded_compile_masks_from_admission(admission)
    sheet_owners = prepare_sheet_owners(
        admission,
        document.font_manager,
        sheet_owner_request,
        sheet=sheet,
        context=_document_owner_context(
            document, sheet, layout, sheet_owner_request, project_context
        ),
        display_crossovers=_harness_crossovers_display,
        active_masks=active_masks,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    contacts_unavailable = sheet_owners is not None and sheet_owners.contacts is None
    harnesses = None
    if not contacts_unavailable:
        try:
            harnesses = _document_harnesses(
                admission,
                _document_owner_context(
                    document, sheet, layout, sheet_owner_request, project_context
                ),
                sheet.display_unit,
                _port_settings,
                sheet_owners=sheet_owners,
                display_crossovers=_harness_crossovers_display,
                active_masks=active_masks,
                _svg_diagnostics=_svg_diagnostics,
                _svg_context=_svg_context,
                _diagnosed_source_ids=_diagnosed_source_ids,
            )
        except SchPaintError as error:
            # Harness preparation is shared by every harness object; each one
            # that needs it is then left out and reported where it is drawn.
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                sheet,
                owner=None,
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context + ": document harnesses unavailable",
            )
    painted = _collect_painted_document_sources(
        document,
        admission,
        sheet,
        _svg_diagnostics,
        _svg_context,
        _diagnosed_source_ids,
    )
    editor = _ordinary_editor_contacts(
        _project_request,
        admission,
        painted,
        sheet_owners=sheet_owners,
        harnesses=harnesses,
    )
    active_masks = _expanded_compile_masks(painted)
    masked_color = (
        _compilation_masked_color(layout.area_color) if active_masks else None
    )
    masked_colors = _compile_mask_colors(
        painted,
        layout.area_color,
        admission=admission,
        editor=editor,
        masks=active_masks,
    )
    components, project_connections = _document_components(
        document,
        sheet,
        layout,
        admission,
        painted,
        sheet_owners,
        project_context,
        _project_request,
        editor=editor,
        masked_colors=masked_colors,
        active_masks=active_masks,
        harnesses=harnesses,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    connections = (
        None
        if contacts_unavailable
        else (
            _document_connections(
                painted,
                sheet,
                sheet_owners,
                admission=admission,
                harnesses=harnesses,
                editor=editor,
                masked_colors=masked_colors,
                active_masks=active_masks,
            )
            if project_connections is None
            else project_connections
        )
    )
    power_editor = _document_power_editor(editor, project_connections)
    if power_editor is None and connections is not None:
        power_editor = connections.editor_contacts
    if connections is not None and any(
        type(source) is AltiumSchPowerPort for source in painted
    ):
        _qualify_document_power_sources(
            document,
            admission,
            power_editor,
            diagnostics=_svg_diagnostics,
            context=_svg_context,
            diagnosed=_diagnosed_source_ids,
        )
    _propagate_component_masks(components, masked_colors)
    directives = _prepare_parametersets(
        painted,
        admission,
        _document_owner_context(
            document, sheet, layout, sheet_owner_request, project_context
        ),
        masked_colors,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    templates = _prepare_templates(
        painted,
        admission,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    port_children = _prepare_port_children(
        painted,
        admission,
        project_context,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    _prune_diagnosed_document_items(
        painted,
        components,
        templates,
        admission,
        sheet_owners,
        contacts_unavailable=contacts_unavailable,
        diagnostics=_svg_diagnostics,
        context=_svg_context,
        diagnosed_source_ids=_diagnosed_source_ids,
    )
    _svg_diagnostics.extend(_pin_part_notes(components))
    builder = _document_builder(layout, _source_kind)
    builder._auto_junctions_on_top = settings.auto_junctions_on_top
    labels = LabelPainter(
        document.font_manager,
        layout.system_font,
        empty_value_text_color=_empty_value_text_color,
        is_metafile=project_context.options.is_metafile
        if project_context is not None
        else False,
        display_strings_as_rotated=settings.display_strings_as_rotated,
    )
    images = ImagePainter(
        ImageRequestContext.from_layout(
            layout,
            document_image_error_text(
                labels,
                document.font_manager,
                Path(document.filepath) if document.filepath else None,
            ),
        )
    )
    if _svg_diagnostics is not None:
        painted = _preflight_document_images(
            painted,
            components,
            templates,
            images,
            admission,
            _svg_diagnostics,
            _svg_context,
        )
    parameters = _textframe_parameters(document, painted)
    display = (
        prepare_ordinary_parameters(
            document, admission, parameter_request, project_parameters
        )
        if project_display is None
        else project_display
    )
    nettext = NetTextPainter(labels)
    links = direct_source_links(
        admission.source_objects,
        admission.parent_by_source_id,
        (
            _painted_source_ids(
                painted, components, templates, sheet_owners, directives
            )
            - (_diagnosed_source_ids or set())
        )
        | _harness_source_ids(harnesses)
        | _port_child_source_ids(port_children)
        | _sheet_link_targets(sheet, include_border),
        portable_source_identity=True,
        check_source_link_units=builder.check_source_link_units,
    )
    builder.begin("root")
    builder.begin("document")
    sheet_occurrence = _begin_document_sheet(
        builder,
        layout,
        labels,
        document,
        sheet,
        request,
        links,
        include_border=include_border,
    )
    if connections is not None:
        _emit_document_manual_junctions(
            builder,
            connections,
            _document_manual_junction_settings(_junction_settings, _project_request),
            project_context,
            sheet_owner_request,
        )
    builder.begin("document_items")
    occurrences = _emit_document_items(
        builder,
        painted,
        components,
        links,
        labels,
        nettext,
        connections,
        settings,
        layout.area_color,
        images,
        parameters,
        directives,
        masked_colors,
        templates,
        display,
        sheet_owners,
        document=document,
        junction_settings=_junction_settings,
        junction_colors=_document_junction_colors(_junction_colors, sheet_owners),
        harnesses=harnesses,
        port_settings=_port_settings,
        port_admission=admission,
        port_children=port_children,
        active_masks=active_masks,
        masked_color=masked_color,
        _diagnosed_source_ids=_diagnosed_source_ids,
        _svg_diagnostics=_svg_diagnostics,
    )
    automatic_junction_occurrences = builder.flush_automatic_junctions()
    _record_sheet_occurrence(occurrences, sheet, sheet_occurrence)
    builder.end()
    _end_document_sheet(
        builder, layout, settings, sheet_watermarks, include_border=include_border
    )
    builder.end()
    builder.end()
    if _svg_diagnostics is not None:
        _svg_diagnostics.extend(images.notes)
    slots = {id(source): slot for slot, source in enumerate(document.all_objects)}
    return DirectDocumentResult(
        builder._finish_owned_producer(),
        MappingProxyType(occurrences),
        resolve_diagnostics(
            _svg_diagnostics,
            slots,
            lambda source: links.get(id(source)),
            source_kind=_source_kind,
        ),
        automatic_junction_occurrences,
    )


def _effective_system_font(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    diagnostics: list[SchPaintDiagnostic] | None,
) -> int:
    font_id = int(sheet.system_font or 0)
    fonts = document.font_manager.fonts
    if not fonts:
        if font_id not in (0, 1) and diagnostics is not None:
            diagnostics.append(
                SchPaintDiagnostic(
                    "warning",
                    "missing_system_font",
                    f"system_font={sheet.system_font}",
                    _source_object=sheet,
                )
            )
        return 1
    if font_id in fonts:
        return font_id
    fallback = 1 if 1 in fonts else next(iter(fonts))
    if font_id == 0:
        return fallback
    if diagnostics is not None:
        diagnostics.append(
            SchPaintDiagnostic(
                "warning",
                "missing_system_font",
                f"system_font={sheet.system_font}",
                _source_object=sheet,
            )
        )
    return fallback


def _pin_part_notes(
    components: Mapping[int, PreparedComponent],
) -> list[SchPaintDiagnostic]:
    """Pins Altium leaves out, reported as info.

    A stored OwnerPartId below zero is outside every part, so the pin is not
    drawn unless the component's current part is -1
    (Altium's current-part primitive filter).
    A pin that stores no OwnerPartId is a common (part 0) pin, drawn and
    counted on every part, so it gets no note.
    """
    notes: list[SchPaintDiagnostic] = []
    for prepared in components.values():
        owner = prepared.source
        for child in owner.children:
            if not isinstance(child, AltiumSchPin):
                continue
            if not getattr(child, "_owner_part_id_stored", True):
                continue
            if (child.owner_part_id or 0) < 0 and owner.current_part_id != -1:
                notes.append(
                    SchPaintDiagnostic(
                        "info", "pin_outside_parts", _source_object=child
                    )
                )
    return notes


def _require_project_junction_settings(
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    settings: EffectiveJunctionSettings | None,
) -> None:
    if project is not None and settings is None:
        raise SchPaintRenderError("render", "missing_junction_settings_context")


def _requested_junction_colors(
    view: SchPaintView, fallback: EffectiveJunctionColors | None
) -> EffectiveJunctionColors | None:
    if view.junction_colors is None:
        return fallback
    from ._producer_pin import solid_brush

    return EffectiveJunctionColors(
        solid_brush(view.junction_colors.wire_bgr).color,
        solid_brush(view.junction_colors.bus_bgr).color,
    )


def _document_junction_colors(
    colors: EffectiveJunctionColors | None, owners: SheetOwners | None
) -> EffectiveJunctionColors | None:
    if colors is not None:
        return colors
    return None if owners is None else owners.request.junction_colors


def _document_manual_junction_settings(
    settings: EffectiveJunctionSettings | None,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
) -> EffectiveJunctionSettings | None:
    if project is not None:
        return settings
    from ._producer_pin import solid_brush

    if settings is None:
        settings = EffectiveJunctionSettings(True, True, 200_000, 300_000)
    # Altium's default preferences select Zero, navy and display enabled.
    # Fresh standalone defaults do not reconstruct live project preferences.
    return replace(
        settings,
        manual_display=True
        if settings.manual_display is None
        else settings.manual_display,
        manual_radius=200_000
        if settings.manual_radius is None
        else settings.manual_radius,
        manual_color=solid_brush(8_388_608).color
        if settings.manual_color is None
        else settings.manual_color,
    )


def _emit_document_manual_junctions(
    builder: SceneBuilder,
    connections: EditorConnections,
    settings: EffectiveJunctionSettings | None,
    context: _PaintSourceContext | None,
    owners: SheetOwnerRequest | None,
) -> None:
    optimized = (
        context.options.optimized
        if context is not None
        else owners is not None and owners.optimized
    )
    emit_manual_junction_status(builder, connections, settings, optimized=optimized)


def _project_document_inputs(
    document: AltiumSchDoc,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    parameters: dict[str, str] | None,
    watermarks: tuple[SheetWatermark, ...],
    source_kind: Literal["schdoc", "physical_page"],
) -> tuple[
    dict[str, str] | None,
    Literal["schdoc", "physical_page"],
    tuple[SheetWatermark, ...],
]:
    if project is None:
        return parameters, source_kind, watermarks
    from altium_monkey.altium_design import _LogicalPaintRequest, _PhysicalPaintRequest

    if isinstance(project, _PhysicalPaintRequest):
        if project.schdoc is not document:
            raise SchPaintRenderError("render", "unsupported_direct_project_document")
        return dict(project.project_parameters), "physical_page", watermarks
    if isinstance(project, _LogicalPaintRequest):
        copied = None if parameters is None else dict(parameters)
        return copied, "schdoc", project.sheet_watermarks
    raise TypeError("_project_request must be a prepared logical or physical request")


def _document_admission(
    document: AltiumSchDoc,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    *,
    ordinary_public: bool = False,
) -> _SourceAdmission:
    admission = document._prepare_render_source_admission()
    if (
        project is not None
        or ordinary_public
        or _ordinary_mask_contacts(admission)
        or any(
            type(source) is AltiumSchSheetSymbol
            for source in admission.admitted(admission.source_objects)
        )
    ):
        admission = retain_saved_editor_sources(admission)
    return admission


def _document_owner_context(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    request: SheetOwnerRequest | None,
    project_context: _PaintSourceContext | None,
) -> _PaintSourceContext | None:
    if project_context is not None:
        return project_context
    return _sheet_owner_context(document, sheet, layout, request)


def _document_components(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    owners: SheetOwners | None,
    context: _PaintSourceContext | None,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    *,
    editor: QualifiedEditorContacts | None = None,
    masked_colors: Mapping[int, int] | None = None,
    active_masks: Sequence[MaskBounds] = (),
    harnesses: DocumentHarnesses | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> tuple[dict[int, PreparedComponent], EditorConnections | None]:
    sources = (*sources, *_template_component_sources(sources, admission))
    if context is not None and project is None:
        if masked_colors is None:
            raise SchPaintRenderError("render", "missing_direct_compilemask_context")
        return _prepare_public_components(
            sheet,
            admission,
            sources,
            owners,
            context,
            editor=editor,
            masked_colors=masked_colors,
            active_masks=active_masks,
            harnesses=harnesses,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        )
    if context is None and editor is not None:
        return _prepare_mask_components(
            document,
            sheet,
            layout,
            admission,
            sources,
            editor,
            masked_colors,
            active_masks=active_masks,
        )
    if context is None:
        return _prepare_components(document, sheet, layout, admission, sources), None
    return _prepare_project_components(
        document,
        sheet,
        admission,
        sources,
        owners,
        context,
        project,
        harnesses=harnesses,
        editor=editor,
        masked_colors=masked_colors,
        active_masks=active_masks,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )


def _document_harnesses(
    admission: _SourceAdmission,
    context: _PaintSourceContext | None,
    display_unit: int,
    port_settings: EffectivePortSettings | None,
    *,
    sheet_owners: SheetOwners | None = None,
    display_crossovers: bool | None = None,
    active_masks: Sequence[MaskBounds] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> DocumentHarnesses | None:
    if not any(
        type(source) in (AltiumSchHarnessConnector, AltiumSchSignalHarness)
        or (isinstance(source, AltiumSchPort) and bool(source.harness_type))
        for source in admission.admitted(admission.source_objects)
    ):
        return None
    if context is None or port_settings is None:
        raise SchPaintRenderError("render", "missing_direct_harness_draw_context")
    return prepare_document_harnesses(
        admission,
        context,
        display_unit=display_unit,
        sheet_owners=sheet_owners,
        display_crossovers=display_crossovers,
        active_masks=active_masks,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )


def _harness_source_ids(harnesses: DocumentHarnesses | None) -> set[int]:
    if harnesses is None:
        return set()
    return {
        identity
        for owner in harnesses.owners.values()
        for identity in owner.painted_source_ids
    }


def _document_display_context(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    admission: _SourceAdmission,
    parameter_request: ParameterRequest | None,
    project_parameters: dict[str, str] | None,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    overrides: Mapping[str, str] | None,
) -> tuple[_PaintSourceContext | None, OrdinaryParameters | None]:
    if project is not None:
        if overrides is not None:
            raise SchPaintRenderError("render", "unsupported_direct_ordinary_display")
        return _project_display_context(
            document,
            sheet,
            layout,
            admission,
            parameter_request,
            project_parameters,
            project,
        )
    if not isinstance(parameter_request, PublicOrdinaryParameters):
        if overrides is not None:
            raise SchPaintRenderError("render", "unsupported_direct_ordinary_display")
        return None, None
    return _public_display_context(
        document, sheet, layout, admission, parameter_request, overrides
    )


def _public_display_context(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    admission: _SourceAdmission,
    request: PublicOrdinaryParameters,
    overrides: Mapping[str, str] | None,
) -> tuple[_PaintSourceContext, OrdinaryParameters]:
    if not isinstance(request.options, _PaintSourceSettings):
        raise SchPaintRenderError("render", "unsupported_direct_ordinary_parameters")
    display = prepare_ordinary_parameters(
        document, admission, request, request.project_parameters
    )
    assert display.public is not None
    context = _PaintSourceContext(
        scale=1.0,
        flip_y=True,
        sheet_height=layout.viewport[3],
        sheet_width=layout.viewport[2],
        font_manager=document.font_manager,
        _horizontal_system_font_id=layout.system_font,
        options=request.options,
        sheet_area_color=layout.area_color,
        parameters=display.public.parameters,
        project_parameters=display.public.project_parameters,
        document_path=display.public.document_path,
        _prepared_modified_date=display.public.modified_date,
        designator_text_overrides={} if overrides is None else dict(overrides),
    )
    context._source_admission = admission
    context._paint_ir_staging = True
    return context, display


def _prepare_public_components(
    sheet: AltiumSchSheet,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    owners: SheetOwners | None,
    context: _PaintSourceContext,
    *,
    editor: QualifiedEditorContacts | None,
    masked_colors: Mapping[int, int],
    active_masks: Sequence[MaskBounds] = (),
    harnesses: DocumentHarnesses | None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> tuple[dict[int, PreparedComponent], EditorConnections | None]:
    component_sources = [
        source for source in sources if isinstance(source, AltiumSchComponent)
    ]
    if not component_sources:
        return {}, None
    contacts, connections = _public_component_contacts(
        sheet,
        admission,
        sources,
        owners,
        editor=editor,
        masked_colors=masked_colors,
        active_masks=active_masks,
        harnesses=harnesses,
    )
    prepared: dict[int, PreparedComponent] = {}
    for source in component_sources:
        try:
            prepared[id(source)] = prepare_owned_public_component(
                source,
                admission,
                context,
                contacts=contacts,
                _svg_diagnostics=_svg_diagnostics,
                _svg_context=_svg_context,
                _diagnosed_source_ids=_diagnosed_source_ids,
            )
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
    return prepared, connections


def _public_component_contacts(
    sheet: AltiumSchSheet,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    owners: SheetOwners | None,
    *,
    editor: QualifiedEditorContacts | None,
    masked_colors: Mapping[int, int],
    active_masks: Sequence[MaskBounds] = (),
    harnesses: DocumentHarnesses | None,
) -> tuple[QualifiedDocumentContacts, EditorConnections]:
    if editor is not None:
        connections = EditorConnections(
            sources,
            display_unit=sheet.display_unit,
            contacts=editor,
            masked_source_ids=_admitted_masked_contact_ids(admission, masked_colors),
            active_directive_ids=_mask_active_directives(admission, masked_colors),
            active_masks=active_masks,
        )
    else:
        active = _require_project_contact_state(admission)
        editor = (
            (
                prepare_editor_contacts(admission)
                if owners is None or owners.contacts is None
                else owners.contacts
            )
            if harnesses is None
            else harnesses.contacts
        )
        connections = EditorConnections(
            sources,
            display_unit=sheet.display_unit,
            contacts=editor,
            masked_source_ids=frozenset(),
            active_directive_ids=active,
            active_masks=active_masks,
        )
    if editor.admission is not admission:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_admission")
    return qualify_editor_component_contacts(
        admission, editor, connections
    ), connections


def _project_display_context(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    admission: _SourceAdmission,
    parameter_request: ParameterRequest | None,
    project_parameters: dict[str, str] | None,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
) -> tuple[_PaintSourceContext | None, OrdinaryParameters | None]:
    if project is None:
        return None, None
    if not isinstance(parameter_request, PublicOrdinaryParameters) or not isinstance(
        parameter_request.options, _PaintSourceSettings
    ):
        raise SchPaintRenderError("render", "unsupported_direct_project_parameters")
    public_request = replace(parameter_request, project_parameters=project_parameters)
    display = prepare_ordinary_parameters(
        document,
        admission,
        public_request,
        project_parameters,
        sheet_parameter_overrides=project.sheet_parameter_overrides,
    )
    assert display.public is not None
    context = _PaintSourceContext(
        scale=1.0,
        flip_y=True,
        sheet_height=layout.viewport[3],
        sheet_width=layout.viewport[2],
        font_manager=document.font_manager,
        _horizontal_system_font_id=layout.system_font,
        options=parameter_request.options,
        sheet_area_color=layout.area_color,
        parameters=display.public.parameters,
        project_parameters=display.public.project_parameters,
        document_path=display.public.document_path,
        _prepared_modified_date=display.public.modified_date,
    )
    context._source_admission = admission
    context._paint_ir_staging = True
    context._compiled_project = True
    _set_project_display_maps(context, project)
    return context, display


def _set_project_display_maps(
    context: _PaintSourceContext,
    project: _LogicalPaintRequest | _PhysicalPaintRequest,
) -> None:
    from altium_monkey.altium_design import _PhysicalPaintRequest

    if isinstance(project, _PhysicalPaintRequest):
        context.designator_text_overrides = dict(project.designator_text_overrides)
        context._designator_superscript_logical = True
    else:
        context._designator_physical_texts = dict(project.designator_physical_texts)


def _prepare_project_components(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    owners: SheetOwners | None,
    context: _PaintSourceContext,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    *,
    harnesses: DocumentHarnesses | None = None,
    editor: QualifiedEditorContacts | None = None,
    masked_colors: Mapping[int, int] | None = None,
    active_masks: Sequence[MaskBounds] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> tuple[dict[int, PreparedComponent], EditorConnections]:
    assert project is not None
    connections = _project_component_connections(
        sheet,
        admission,
        sources,
        owners,
        harnesses,
        editor,
        masked_colors,
        project,
        active_masks=active_masks,
    )
    editor = connections.editor_contacts
    assert editor is not None
    contacts = qualify_editor_component_contacts(admission, editor, connections)
    bounds = _project_component_bounds(document, context, project)
    components: dict[int, PreparedComponent] = {}
    for source in sources:
        if not isinstance(source, AltiumSchComponent):
            continue
        try:
            components[id(source)] = prepare_owned_project_component(
                source,
                admission,
                _project_owner_context(document, source, context, project, bounds),
                contacts=contacts,
                _svg_diagnostics=_svg_diagnostics,
                _svg_context=_svg_context,
                _diagnosed_source_ids=_diagnosed_source_ids,
            )
        except SchPaintError as error:
            # Per-object containment: this component is left out.
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
    return components, connections


def _project_component_connections(
    sheet: AltiumSchSheet,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    owners: SheetOwners | None,
    harnesses: DocumentHarnesses | None,
    editor: QualifiedEditorContacts | None,
    masked_colors: Mapping[int, int] | None,
    project: _LogicalPaintRequest | _PhysicalPaintRequest,
    *,
    active_masks: Sequence[MaskBounds] = (),
) -> EditorConnections:
    if editor is None:
        active = _require_project_contact_state(admission)
        _validate_physical_project_sources(admission, project)
        editor = (
            (
                prepare_editor_contacts(admission)
                if owners is None or owners.contacts is None
                else owners.contacts
            )
            if harnesses is None
            else harnesses.contacts
        )
        masked = frozenset()
    else:
        _validate_physical_project_sources(admission, project)
        if masked_colors is None:
            raise SchPaintRenderError(
                "render", "unsupported_direct_compilemask_context"
            )
        masked = _admitted_masked_contact_ids(admission, masked_colors)
        active = _mask_active_directives(admission, masked_colors)
    return EditorConnections(
        sources,
        display_unit=sheet.display_unit,
        contacts=editor,
        masked_source_ids=masked,
        active_directive_ids=active,
        active_masks=active_masks,
    )


def _require_project_contact_state(admission: _SourceAdmission) -> frozenset[int]:
    return frozenset(
        id(source)
        for source in admission.admitted(admission.source_objects)
        if type(source) is AltiumSchParameterSet
        or (isinstance(source, AltiumSchNoErc) and source.is_active)
    )


def _require_sheet_owner_project_contacts(
    admission: _SourceAdmission,
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
) -> None:
    if project is not None:
        if _ordinary_mask_contacts(admission) and not any(
            type(source) is AltiumSchSheetSymbol
            for source in admission.admitted(admission.source_objects)
        ):
            # No SheetOwner consumes state here; the closed mask editor follows.
            return
        _require_project_contact_state(admission)


def _document_power_editor(
    editor: QualifiedEditorContacts | None,
    connections: EditorConnections | None,
) -> QualifiedEditorContacts | None:
    return editor if connections is None else connections.editor_contacts


def _qualify_document_power_sources(
    document: AltiumSchDoc,
    admission: _SourceAdmission,
    editor: QualifiedEditorContacts | None,
    *,
    diagnostics: list[SchPaintDiagnostic],
    context: str,
    diagnosed: set[int],
) -> None:
    """Check each power object on its own.

    One that cannot be drawn is left out with an error diagnostic and the
    sheet carries on. Altium draws every power object and counts each one as
    a connection entry (Altium's connection arrays), whatever else the sheet
    holds.
    """
    for source in admission.admitted(admission.source_objects):
        if not isinstance(source, AltiumSchPowerPort):
            continue
        try:
            _qualify_power_source(document, admission, source, editor)
        except SchPaintError as error:
            _record_preparation_diagnostic(
                diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=context,
            )
            diagnosed.add(id(source))


def _qualify_power_source(
    document: AltiumSchDoc,
    admission: _SourceAdmission,
    source: AltiumSchPowerPort,
    editor: QualifiedEditorContacts | None,
) -> None:
    if source.object_definition_id:
        _require_custom_power_source(source, admission, allow_cross_sheet=True)
        index, _ = _custom_power_definition(document, source)
        for _ in _custom_power_children(document, index):
            pass
    elif type(source) is AltiumSchPowerPort:
        _check_power_source(source)
        if admission.parent(source) is not None or any(admission.children(source, ())):
            raise SchPaintRenderError("render", "unsupported_direct_power_children")
    else:
        # A default cross-sheet connector has its own painter and checks.
        return
    if editor is None or editor.admission is not admission:
        raise SchPaintRenderError("render", "unsupported_direct_power_contacts")
    _require_editor_power_pin(source, editor)


def _require_editor_power_pin(
    source: AltiumSchPowerPort, editor: QualifiedEditorContacts
) -> None:
    origin = powerport_hotspot_points(source)[0]
    found = False
    role = "cross_sheet" if type(source) is AltiumSchCrossSheetConnector else "power"
    for contact in editor.contacts:
        if contact.source is not source:
            continue
        if found or (
            contact.role != role
            or contact.owner is not None
            or contact.endpoint != 0
            or contact.point != origin
            or contact.array != "wire"
        ):
            raise SchPaintRenderError("render", "unsupported_direct_power_contacts")
        found = True
    if not found:
        raise SchPaintRenderError("render", "unsupported_direct_power_contacts")


def _require_custom_power_source(
    source: AltiumSchPowerPort,
    admission: _SourceAdmission,
    *,
    allow_cross_sheet: bool = False,
) -> None:
    if (
        not source.object_definition_id
        or (
            source.is_cross_sheet_connector
            and not (allow_cross_sheet and type(source) is AltiumSchCrossSheetConnector)
        )
        or _is_bus_string(source.text)
        or source.font_id == 0
    ):
        raise SchPaintRenderError("render", "unsupported_direct_custom_power_profile")
    if admission.parent(source) is not None or any(admission.children(source, ())):
        raise SchPaintRenderError("render", "unsupported_direct_power_children")


def _custom_power_definition(
    document: AltiumSchDoc, source: AltiumSchPowerPort
) -> tuple[int, AltiumSchObjectDefinition]:
    key = altium_name_key(source.object_definition_id)
    for index, candidate in enumerate(document._object_definition_objects):
        if isinstance(candidate, AltiumSchObjectDefinition) and (
            altium_name_key(candidate.definition_id) == key
        ):
            return index, candidate
    raise SchPaintRenderError("render", "unbound_direct_custom_power_definition")


def _custom_power_children(
    document: AltiumSchDoc, definition_index: int
) -> Iterator[CustomGraphic]:
    for index, candidate in enumerate(document._object_definition_objects):
        if document._normalized_owner_refs.get(id(candidate)) != (
            "ObjectDefinitions",
            definition_index,
        ):
            continue
        if type(candidate) not in (AltiumSchLine, AltiumSchPolygon):
            raise SchPaintRenderError("render", "unsupported_direct_custom_power_child")
        assert isinstance(candidate, (AltiumSchLine, AltiumSchPolygon))
        if ("ObjectDefinitions", index) in document._normalized_owner_refs.values():
            raise SchPaintRenderError("render", "unsupported_direct_custom_power_child")
        yield candidate


def _custom_power_facts(
    document: AltiumSchDoc,
    source: AltiumSchPowerPort,
    *,
    effective_color: int | None = None,
) -> CustomPowerFacts:
    index, definition = _custom_power_definition(document, source)
    # Altium's current-part primitive filter accepts the power owner. Altium's ordinal
    # attribute lookup's IsHidden branch returns zero for the admitted Line/Polygon
    # interfaces. Persisted definition UIDs do not identify their generated paint
    # copies.
    children = tuple(
        CustomPowerChild(
            source=child,
            visible=True,
            color=int(child.color or 0) if effective_color is None else effective_color,
            area_color=int(child.area_color or 0)
            if effective_color is None
            else effective_color,
            source_link=None,
        )
        for child in _custom_power_children(document, index)
    )
    return CustomPowerFacts(
        definition=definition,
        children=children,
        bounds_font_id=source.font_id,
        draw_font_id=source.font_id,
        text_color=int(source.color or 0)
        if effective_color is None
        else effective_color,
        contact_origin=powerport_hotspot_points(source)[0],
    )


def _emit_custom_power_source(
    document: AltiumSchDoc,
    builder: SceneBuilder,
    source: AltiumSchPowerPort,
    text: NetTextPainter,
    settings: SchPaintView,
    area_color: int,
    *,
    connections: EditorConnections | None,
    junction_settings: EffectiveJunctionSettings | None,
    junction_colors: EffectiveJunctionColors | None,
    effective_color: int | None = None,
) -> None:
    prepared = prepare_custom_powerport(
        builder,
        document,
        source,
        text,
        facts=_custom_power_facts(document, source, effective_color=effective_color),
    )
    emit_custom_powerport_body(builder, prepared, text)
    if settings.hotspots:
        emit_hotspots(
            builder, custom_powerport_hotspot_points(prepared), area_color=area_color
        )
    # InternalDraw's real origin junction phase precedes definition children.
    if (
        connections is not None
        and connections.editor_contacts is not None
        and junction_settings is not None
    ):
        emit_powerport_junctions(
            builder,
            source,
            connections,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
        )
    # The legacy disconnected profile retains its already-proved empty suffix.
    emit_custom_powerport_children(builder, prepared)


def _validate_physical_project_sources(
    admission: _SourceAdmission,
    project: _LogicalPaintRequest | _PhysicalPaintRequest,
) -> None:
    from altium_monkey.altium_design import _PhysicalPaintRequest

    if not isinstance(project, _PhysicalPaintRequest):
        return
    actual = {
        id(source): source for source in admission.admitted(admission.source_objects)
    }
    for identity, state in project.component_project_states.items():
        if actual.get(identity) is not state.source:
            raise SchPaintRenderError(
                "render", "unsupported_direct_project_component_source"
            )


def _project_component_bounds(
    document: AltiumSchDoc,
    context: _PaintSourceContext,
    project: _LogicalPaintRequest | _PhysicalPaintRequest,
) -> _PreparedProjectComponentBounds | None:
    from altium_monkey.altium_design import _PhysicalPaintRequest

    if not isinstance(project, _PhysicalPaintRequest):
        return None
    return document._prepare_project_component_bounds(
        context, project.component_project_states
    )


def _project_owner_context(
    document: AltiumSchDoc,
    source: AltiumSchComponent,
    context: _PaintSourceContext,
    project: _LogicalPaintRequest | _PhysicalPaintRequest,
    bounds: _PreparedProjectComponentBounds | None,
) -> _PaintSourceContext:
    from altium_monkey.altium_design import _PhysicalPaintRequest

    if not isinstance(project, _PhysicalPaintRequest):
        return context
    state = project.component_project_states.get(id(source))
    if state is None:
        return context
    return document._apply_component_project_render_state(
        source, context, state, bounds
    )


def _document_builder(
    layout: SheetLayout, source_kind: Literal["schdoc", "physical_page"]
) -> SceneBuilder:
    profile = "physical_onscreen" if source_kind == "physical_page" else "onscreen"
    return SceneBuilder._for_owned_producer(
        _source_kind=source_kind, _viewport_mil=layout.viewport, _profile=profile
    )


def _sheet_link_targets(sheet: AltiumSchSheet, include_border: bool) -> set[int]:
    return {id(sheet)} if include_border else set()


def _begin_document_sheet(
    builder: SceneBuilder,
    layout: SheetLayout,
    labels: LabelPainter,
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    request: _OrdinaryDocumentRequest,
    links: Mapping[int, dto.SourceLink | None],
    *,
    include_border: bool,
) -> str | None:
    if not include_border:
        return None
    emit_background(builder, layout)
    occurrence = builder.begin("source", links.get(id(sheet)))
    emit_sheet(builder, layout, labels)
    _emit_document_title(builder, labels, document, sheet, layout, request)
    return occurrence


def _record_sheet_occurrence(
    occurrences: dict[int, str], sheet: AltiumSchSheet, occurrence: str | None
) -> None:
    if occurrence is not None:
        occurrences[id(sheet)] = occurrence


def _end_document_sheet(
    builder: SceneBuilder,
    layout: SheetLayout,
    settings: SchPaintView,
    layers: tuple[SheetWatermark, ...],
    *,
    include_border: bool,
) -> None:
    if include_border:
        builder.end()
    # WatermarkGroup is a sibling after the sheet and DocumentItemsGroup.
    emit_watermarks(
        builder, layout, layers, enabled=include_border and settings.editor_artwork
    )


def _sheet_owner_context(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    request: SheetOwnerRequest | None,
) -> _PaintSourceContext | None:
    if request is None:
        return None
    options = _PaintSourceSettings()
    options.optimized = request.optimized
    return _PaintSourceContext(
        scale=1.0,
        flip_y=True,
        sheet_height=layout.viewport[3],
        sheet_width=layout.viewport[2],
        font_manager=document.font_manager,
        _horizontal_system_font_id=layout.system_font,
        options=options,
        sheet_area_color=layout.area_color,
    )


def _document_connections(
    sources: Sequence[DocumentSource],
    sheet: AltiumSchSheet,
    owners: SheetOwners | None,
    *,
    admission: _SourceAdmission,
    harnesses: DocumentHarnesses | None = None,
    editor: QualifiedEditorContacts | None = None,
    masked_colors: Mapping[int, int] | None = None,
    active_masks: Sequence[MaskBounds] = (),
) -> EditorConnections:
    if editor is not None and masked_colors is not None:
        return EditorConnections(
            sources,
            display_unit=sheet.display_unit,
            contacts=editor,
            masked_source_ids=_admitted_masked_contact_ids(admission, masked_colors),
            active_directive_ids=_mask_active_directives(admission, masked_colors),
            active_masks=active_masks,
        )
    if harnesses is not None:
        active_directive_ids = _require_project_contact_state(harnesses.admission)
        return EditorConnections(
            sources,
            display_unit=sheet.display_unit,
            contacts=harnesses.contacts,
            masked_source_ids=frozenset(),
            active_directive_ids=active_directive_ids,
            active_masks=active_masks,
        )
    if owners is None:
        # Each power object is one connection entry and a locked junction is
        # a manual one; both need the full contact model to count dots.
        if any(
            (isinstance(source, AltiumSchJunction) and source.locked)
            or isinstance(source, AltiumSchPowerPort)
            for source in sources
        ):
            active_directive_ids = _require_project_contact_state(admission)
            return EditorConnections(
                sources,
                display_unit=sheet.display_unit,
                contacts=prepare_editor_contacts(admission),
                masked_source_ids=frozenset(),
                active_directive_ids=active_directive_ids,
                active_masks=active_masks,
            )
        return EditorConnections(
            sources, display_unit=sheet.display_unit, active_masks=active_masks
        )
    owner_contacts = (
        prepare_editor_contacts(admission)
        if owners.contacts is None
        else owners.contacts
    )
    return EditorConnections(
        sources,
        display_unit=sheet.display_unit,
        contacts=owner_contacts,
        masked_source_ids=frozenset(),
        active_directive_ids=frozenset(),
        active_masks=active_masks,
    )


def _ordinary_document_request(
    view: SchPaintView | None,
    project_parameters: dict[str, str] | None,
    title_block_document_path: str | None,
) -> _OrdinaryDocumentRequest:
    if view is not None and not isinstance(view, SchPaintView):
        raise TypeError("view must be a SchPaintView")
    if title_block_document_path is not None and not isinstance(
        title_block_document_path, str
    ):
        raise TypeError("title_block_document_path must be a string or None")
    return _OrdinaryDocumentRequest(
        SchPaintView.static_scene() if view is None else view,
        _capture_title_date(project_parameters),
        title_block_document_path,
    )


def _capture_title_date(
    project_parameters: dict[str, str] | None,
) -> datetime.date | None:
    if project_parameters is None or "CurrentDate" not in project_parameters:
        return None
    capture_date = project_parameters["CurrentDate"]
    if not isinstance(capture_date, str):
        raise TypeError("CurrentDate must be a string")
    try:
        return datetime.datetime.strptime(capture_date, "%m/%d/%Y").date()
    except ValueError as error:
        raise ValueError("CurrentDate must use M/D/YYYY format") from error


def _emit_document_title(
    builder: SceneBuilder,
    labels: LabelPainter,
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    request: _OrdinaryDocumentRequest,
) -> None:
    if not sheet.title_block_on:
        return
    # Altium's workspace drawing subtracts its native Int32 margin before title
    # projection.
    context = TitleBlockContext(
        native_anchor=(
            unchecked_i32(layout.native_rect[2] - layout.margin_native),
            layout.margin_native,
        ),
        color=sheet.color,
        system_font=layout.system_font,
        sheet_style_description=_title_sheet_description(sheet.sheet_style),
        optimized=False,
    )
    if sheet.document_border_style == DocumentBorderStyle.ANSI:
        emit_ansi_titleblock(builder, labels, context)
        return
    text = _standard_title_text(builder, document, request)
    emit_standard_titleblock(builder, labels, context, text)


def _title_sheet_description(style: int) -> str:
    # Altium's sheet style description differs from the legacy OrCAD spelling
    # and returns an empty string for unknown styles.
    if 13 <= style <= 17:
        return f"Orcad {chr(ord('A') + style - 13)}"
    return SHEET_STYLE_DESCRIPTIONS.get(style, "")


def _standard_title_text(
    builder: SceneBuilder,
    document: AltiumSchDoc,
    request: _OrdinaryDocumentRequest,
) -> StandardTitleBlockText:
    date = request.current_date
    if date is None:
        date = datetime.date.today()
    filename = _title_document_name(document, request.title_block_document_path)
    # The discarded middle of a native-shortened path is not retained text.
    # Admit only the eventual output spans before the helper allocates copies.
    builder.check_text_units(_shortened_title_path_units(filename))
    return StandardTitleBlockText(
        current_date=f"{date.month}/{date.day:02d}/{date.year:04d}",
        document_filename=_shorten_managed_title_block_path(filename),
    )


def _title_document_name(document: AltiumSchDoc, supplied: str | None) -> str:
    if supplied is not None:
        return _display_document_path(supplied)
    return _display_document_path(str(document.filepath)) if document.filepath else ""


def _shortened_title_path_units(path: str) -> int:
    units = _title_path_span_units(path, 0, len(path))
    if units < 40:
        return units
    sep = "\\" if "\\" in path else "/"
    first = path.find(sep)
    if first < 0 or first >= len(path) - 1:
        return units
    second = path.find(sep, first + 1)
    last = path.rfind(sep)
    if second > 0 and second != last:
        return (
            _title_path_span_units(path, 0, second)
            + 3
            + _title_path_span_units(path, last, len(path))
        )
    return units


def _title_path_span_units(path: str, start: int, stop: int) -> int:
    return sum(1 + int(ord(path[index]) > 0xFFFF) for index in range(start, stop))


def _textframe_parameters(
    document: AltiumSchDoc, sources: Sequence[DocumentSource]
) -> Mapping[str, str]:
    if not any(
        type(source) in (AltiumSchTextFrame, AltiumSchNote, AltiumSchParameterSet)
        for source in sources
    ):
        return MappingProxyType({})
    # Normalize while walking actual source order, before duplicate names lose
    # their relative positions in a case-sensitive intermediate dictionary.
    return MappingProxyType(
        {
            altium_name_key(parameter.name): parameter.text
            for parameter in document._document_parameters()
        }
    )


def _first_level_sources(
    document: AltiumSchDoc, admission: _SourceAdmission, sheet: AltiumSchSheet
) -> Iterator[object]:
    for source in admission.admitted(_document_root_order(document, admission, sheet)):
        # Altium's all-objects drawing iterates the first level; owned children paint
        # only through their container. Admission normalizes the sheet parent.
        if source is sheet or admission.parent(source) is not None:
            continue
        if isinstance(source, AltiumSchParameter):
            continue
        if isinstance(source, AltiumSchTemplate) and not sheet.show_template_graphics:
            continue
        _check_directive_children(source, admission)
        yield source


def _document_root_order(
    document: AltiumSchDoc, admission: _SourceAdmission, sheet: AltiumSchSheet
) -> tuple[object, ...]:
    # Altium's additional warehouse processing moves real imported children within
    # their owner list; parameters occupy positions even though they do not draw.
    roots = [
        source
        for source in admission.source_objects
        if source is not sheet and admission.parent(source) is None
    ]
    for source in document._additional_objects:
        reference = document._normalized_owner_refs.get(id(source))
        # A FileHeader reference is the normalized imported false additional-
        # owner-list flag. Other owners retain their existing child chronology.
        if reference is None or reference[0] != "FileHeader":
            continue
        if admission.parent(source) is None:
            _move_imported_root(roots, source)
    return tuple(roots)


def _move_imported_root(roots: list[object], source: object) -> None:
    position = next(
        (index for index, candidate in enumerate(roots) if candidate is source), None
    )
    if position is None:
        return
    if not isinstance(source, SchPrimitive):
        return
    index = -1 if source.index_in_sheet is None else source.index_in_sheet
    if index == -1:
        return
    # MoveObjectToIndex removes before clamping to the remaining Count.
    roots.pop(position)
    roots.insert(max(0, min(index, len(roots))), source)


def _check_directive_children(source: object, admission: _SourceAdmission) -> None:
    # Blanket children (such as attached parameters) are not drawn and never
    # abort the sheet.
    del source, admission


def _port_child_source_ids(
    port_children: Mapping[int, tuple[PreparedField, ...]],
) -> set[int]:
    return {id(field.source) for fields in port_children.values() for field in fields}


def _prepare_port_children(
    sources: Sequence[DocumentSource],
    admission: _SourceAdmission,
    context: _PaintSourceContext | None,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> dict[int, tuple[PreparedField, ...]]:
    result: dict[int, tuple[PreparedField, ...]] = {}
    for source in sources:
        if not isinstance(source, AltiumSchPort):
            continue
        try:
            fields = prepare_port_fields(source, admission, context)
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
        if fields:
            result[id(source)] = fields
    return result


def _is_empty_sheet_label(
    source: object, display: OrdinaryParameters, labels: LabelPainter
) -> bool:
    if type(source) is not AltiumSchLabel:
        return False
    displayed = display.label_display(source)
    text = source.text if displayed is None else displayed
    return not text or (labels.is_metafile and text.startswith("="))


def _prepare_parametersets(
    sources: Sequence[DocumentSource],
    admission: _SourceAdmission,
    context: _PaintSourceContext | None,
    masked_colors: Mapping[int, int],
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> dict[int, PreparedParameterSet]:
    result = {}
    for source in sources:
        if type(source) is not AltiumSchParameterSet:
            continue
        try:
            result[id(source)] = prepare_parameterset(
                source,
                admission,
                context=context,
                masked_source_ids=masked_colors,
                _svg_diagnostics=_svg_diagnostics,
                _svg_context=_svg_context,
                _diagnosed_source_ids=_diagnosed_source_ids,
            )
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
    return result


def _expanded_compile_masks_from_admission(
    admission: _SourceAdmission,
) -> tuple[MaskBounds, ...]:
    return tuple(
        _compile_mask_bounds(source)
        for source in admission.admitted(admission.source_objects)
        if type(source) is AltiumSchCompileMask
        and not source.is_collapsed
        and admission.parent(source) is None
    )


def _expanded_compile_masks(
    sources: Sequence[DocumentSource],
) -> tuple[MaskBounds, ...]:
    return tuple(
        _compile_mask_bounds(source)
        for source in sources
        if type(source) is AltiumSchCompileMask and not source.is_collapsed
    )


def _compile_mask_colors(
    sources: Sequence[DocumentSource],
    area_color: int,
    *,
    admission: _SourceAdmission | None = None,
    editor: QualifiedEditorContacts | None = None,
    masks: Sequence[MaskBounds] | None = None,
) -> dict[int, int]:
    # The managed change updater collects the whole model before drawing,
    # so an earlier label also sees a later expanded mask.
    active_masks = _expanded_compile_masks(sources) if masks is None else tuple(masks)
    if not active_masks:
        return {}
    color = _compilation_masked_color(area_color)
    result = {
        id(source): color
        for source in sources
        if type(source) is AltiumSchNetLabel and _masked_netlabel(source, active_masks)
    }
    effective_admission = (
        admission
        if admission is not None
        else (None if editor is None else editor.admission)
    )
    _collect_electrical_mask_colors(
        sources, active_masks, editor, effective_admission, color, result
    )
    return result


def _ordinary_directive_masked(
    source: AltiumSchNoErc | AltiumSchParameterSet | AltiumSchBlanket,
    masks: Sequence[MaskBounds],
) -> bool:
    # NoErcInactive has a false visitor; standard/DP directives use Location,
    # whereas an expanded Blanket must fit its entire native model box.
    if isinstance(source, AltiumSchNoErc) and not source.is_active:
        return False
    if isinstance(source, AltiumSchBlanket):
        return _blanket_model_masked(source, masks)
    x, y = _mask_native_point(source.location)
    return any(
        left < x < right and bottom < y < top for left, bottom, right, top in masks
    )


def _blanket_model_masked(
    source: AltiumSchBlanket, masks: Sequence[MaskBounds]
) -> bool:
    if source.is_collapsed or len(source.vertices) < 4:
        # Altium's blanket add creates BlanketCollapsed or no expanded Blanket model.
        return False
    bounds = _blanket_model_bounds(source)
    return any(_strict_mask_contains(mask, bounds) for mask in masks)


def _blanket_model_bounds(source: AltiumSchBlanket) -> MaskBounds:
    left, bottom = _mask_native_point(source.vertices[0])
    right, top = left, bottom
    # Altium's blanket bounding box uses all section-first endpoints, including
    # closure.
    # Keep this scalar scan before the existing leaf's variable geometry guards.
    for vertex in source.vertices:
        x, y = _mask_native_point(vertex)
        left, bottom = min(left, x), min(bottom, y)
        right, top = max(right, x), max(top, y)
    return left, bottom, right, top


from ._producer_bezier import _native as _mask_native_point


def _compile_mask_bounds(source: AltiumSchCompileMask) -> MaskBounds:
    x = managed_internal_coord(source.location.x, source.location.x_frac)
    y = managed_internal_coord(source.location.y, source.location.y_frac)
    right = managed_internal_coord(source.corner.x, source.corner.x_frac)
    top = managed_internal_coord(source.corner.y, source.corner.y_frac)
    # Altium's model builder uses Box2(Point, Point), unlike the four-int label box.
    return min(x, right), min(y, top), max(x, right), max(y, top)


def _strict_mask_contains(outer: MaskBounds, inner: MaskBounds) -> bool:
    return (
        outer[0] < inner[0]
        and outer[1] < inner[1]
        and outer[2] > inner[2]
        and outer[3] > inner[3]
    )


def _masked_netlabel(source: AltiumSchNetLabel, masks: Sequence[MaskBounds]) -> bool:
    # Altium's model builder excludes empty/all-NUL names, but the bounds calculator
    # receives the original raw text, not that model-name normalization.
    if not any(character != "\0" for character in source.text):
        return False
    bounds = _netlabel_mask_bounds(source)
    return any(_strict_mask_contains(mask, bounds) for mask in masks)


def _mask_signed_divide(value: int, denominator: int) -> int:
    quotient = abs(value) // denominator
    return -quotient if value < 0 else quotient


def _mask_justified_rect(width: int, justification: int) -> MaskBounds:
    height = 1_000_000
    if justification < 3:
        bottom = 0
    elif justification < 6:
        bottom = _mask_signed_divide(-height, 2)
    else:
        bottom = -height
    column = justification - _mask_signed_divide(justification, 3) * 3
    if column == 0:
        left = 0
    elif column == 1:
        left = _mask_signed_divide(unchecked_i32(-width), 2)
    else:
        left = unchecked_i32(-width)
    return left, bottom, unchecked_i32(left + width), unchecked_i32(bottom + height)


def _mask_rotated_rect(bounds: MaskBounds, turn: int) -> MaskBounds:
    left, bottom, right, top = bounds
    if turn == 1:
        return unchecked_i32(-top), left, unchecked_i32(-bottom), right
    if turn == 2:
        return (
            unchecked_i32(-right),
            unchecked_i32(-top),
            unchecked_i32(-left),
            unchecked_i32(-bottom),
        )
    if turn == 3:
        return bottom, unchecked_i32(-right), top, unchecked_i32(-left)
    return bounds


def _netlabel_mask_bounds(source: AltiumSchNetLabel) -> MaskBounds:
    units = sum(1 + int(ord(character) > 0xFFFF) for character in source.text)
    width = _mask_signed_divide(unchecked_i32(800_000 * units), 2)
    bounds = _mask_rotated_rect(
        _mask_justified_rect(width, int(source.justification)), int(source.orientation)
    )
    x = managed_internal_coord(source.location.x, source.location.x_frac)
    y = managed_internal_coord(source.location.y, source.location.y_frac)
    left, bottom, right, top = bounds
    moved = (
        unchecked_i32(left + x),
        unchecked_i32(bottom + y),
        unchecked_i32(right + x),
        unchecked_i32(top + y),
    )
    # Altium's rectangle processing preserves these individual fields even after
    # overflow. Only its exact untouched-sentinel case invokes its in-point rectangle
    # step.
    if moved == (2_147_483_647, 2_147_483_647, -2_147_483_648, -2_147_483_648):
        return (
            unchecked_i32(x - 500_000),
            unchecked_i32(y - 500_000),
            unchecked_i32(x + 500_000),
            unchecked_i32(y + 500_000),
        )
    return moved


def _compilation_masked_color(area_color: int) -> int:
    # Altium's colour blend: 50% toward gray against the document background.
    from ._producer_pin import compilation_masked_color

    return compilation_masked_color(area_color)


def _prepare_components(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    *,
    contacts: QualifiedDocumentContacts | None = None,
) -> dict[int, PreparedComponent]:
    owners = [source for source in sources if isinstance(source, AltiumSchComponent)]
    if not owners:
        return {}
    # This context supplies literal field evaluation only. No geometry staging,
    # project compilation or native measurement runs during preparation.
    context = _PaintSourceContext(
        scale=1.0,
        flip_y=True,
        sheet_height=layout.viewport[3],
        sheet_width=layout.viewport[2],
        font_manager=document.font_manager,
        _horizontal_system_font_id=layout.system_font,
        options=_PaintSourceSettings(),
        sheet_area_color=layout.area_color,
    )
    if contacts is None:
        contacts = (
            qualify_document_contacts(admission, context)
            if _has_owned_pins(owners, admission)
            else None
        )
    return {
        id(source): prepare_owned_component(
            source, admission, context, contacts=contacts
        )
        for source in owners
    }


def _has_owned_pins(
    owners: Sequence[AltiumSchComponent], admission: _SourceAdmission
) -> bool:
    return any(
        kind == "pin" and isinstance(source, AltiumSchPin)
        for owner in owners
        for kind, source in owner._ordered_geometry_children(source_admission=admission)
    )


def _template_component_sources(
    sources: Sequence[DocumentSource], admission: _SourceAdmission
) -> tuple[AltiumSchComponent, ...]:
    # Native template children retain their owner; this inventory only prepares
    # the existing component painter and never schedules a second root draw.
    components: list[AltiumSchComponent] = []
    for source in sources:
        if type(source) is not AltiumSchTemplate:
            continue
        for child in admission.children(source, ()):
            if type(child) is AltiumSchComponent:
                assert isinstance(child, AltiumSchComponent)
                components.append(child)
    return tuple(components)


def _prepare_templates(
    sources: Sequence[DocumentSource],
    admission: _SourceAdmission,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> dict[int, PreparedTemplate]:
    result = {}
    for source in sources:
        if not isinstance(source, AltiumSchTemplate):
            continue
        try:
            result[id(source)] = prepare_template(
                source,
                admission,
                _template_source,
                _svg_diagnostics=_svg_diagnostics,
                _svg_context=_svg_context,
                _diagnosed_source_ids=_diagnosed_source_ids,
            )
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context
                + ": template parent unavailable; dependent subtree omitted",
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
    return result


def _template_source(source: object) -> TemplateSource | None:
    if type(source) is AltiumSchComponent:
        assert isinstance(source, AltiumSchComponent)
        return source
    if isinstance(source, AltiumSchParameter):
        return None
    if type(source) not in (
        AltiumSchLabel,
        AltiumSchImage,
        AltiumSchTextFrame,
        AltiumSchArc,
        AltiumSchEllipticalArc,
        AltiumSchPieChart,
        AltiumSchBezier,
        AltiumSchPolyline,
        AltiumSchPolygon,
        AltiumSchLine,
        AltiumSchEllipse,
        AltiumSchRectangle,
        AltiumSchRoundedRectangle,
    ):
        raise SchPaintRenderError("render", "unsupported_direct_template_child")
    result = _document_source(source)
    if result is None:
        return None
    if isinstance(
        result,
        (
            AltiumSchLabel,
            AltiumSchImage,
            AltiumSchTextFrame,
            AltiumSchArc,
            AltiumSchEllipticalArc,
            AltiumSchPieChart,
            AltiumSchBezier,
            AltiumSchPolyline,
            AltiumSchPolygon,
            AltiumSchLine,
            AltiumSchEllipse,
            AltiumSchRectangle,
            AltiumSchRoundedRectangle,
        ),
    ):
        return result
    raise SchPaintRenderError("render", "unsupported_direct_template_child")


def _painted_source_ids(
    sources: Sequence[DocumentSource],
    components: Mapping[int, PreparedComponent],
    templates: Mapping[int, PreparedTemplate],
    sheet_owners: SheetOwners | None,
    directives: Mapping[int, PreparedParameterSet],
) -> set[int]:
    targets = {id(source) for source in sources}
    for directive in directives.values():
        targets.update(directive.painted_source_ids)
    for component in components.values():
        targets.update(component.painted_source_ids)
    for template in templates.values():
        targets.update(template.painted_source_ids)
    if sheet_owners is not None:
        for owner in sheet_owners.owners.values():
            targets.update(owner.painted_source_ids)
    return targets


def _emit_document_items(
    builder: SceneBuilder,
    sources: Sequence[DocumentSource],
    components: Mapping[int, PreparedComponent],
    links: Mapping[int, dto.SourceLink | None],
    labels: LabelPainter,
    nettext: NetTextPainter,
    connections: EditorConnections | None,
    settings: SchPaintView,
    area_color: int,
    images: ImagePainter,
    parameters: Mapping[str, str],
    directives: Mapping[int, PreparedParameterSet],
    masked_colors: Mapping[int, int],
    templates: Mapping[int, PreparedTemplate],
    display: OrdinaryParameters,
    sheet_owners: SheetOwners | None,
    *,
    document: AltiumSchDoc,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    harnesses: DocumentHarnesses | None = None,
    port_settings: EffectivePortSettings | None = None,
    port_admission: _SourceAdmission | None = None,
    port_children: Mapping[int, tuple[PreparedField, ...]] | None = None,
    active_masks: Sequence[MaskBounds] = (),
    masked_color: int | None = None,
    _diagnosed_source_ids: set[int] | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> dict[int, str]:
    ordinary_port_context = (
        qualify_non_harness_port_context(port_admission)
        if connections is not None
        else None
    )
    blanket_budget = _BlanketRenderBudget()
    blankets = _emit_blanket_backs(
        builder,
        sources,
        links,
        area_color,
        blanket_budget,
        masked_colors=masked_colors,
        _svg_diagnostics=_svg_diagnostics,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    # Altium's document drawing creates the managed back group even when empty.
    # This ordinary onscreen request is not metafile painting; Altium's
    # unmasked editable compile-mask collapse colour is red.
    mask_context = CompileMaskPaintContext(False, True, 255)
    occurrences: dict[int, str] = {}
    with ExitStack() as matrix_resources:
        matrix: NativeMatrixSession | None = None

        def _close_matrix(
            session: NativeMatrixSession,
            exception_type: type[BaseException] | None,
            exception: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            try:
                return session.__exit__(exception_type, exception, traceback)
            except NativeMatrixError as error:
                raise SchPaintRenderError(
                    "render", error.reason, detail=str(error)
                ) from error

        def _matrix_session() -> NativeMatrixSession:
            nonlocal matrix
            if matrix is None:
                active = NativeMatrixSession()
                entered = active.__enter__()
                matrix_resources.push(partial(_close_matrix, active))
                matrix = entered
            return matrix

        for source in sources:
            checkpoint = builder.checkpoint()
            emitted = len(occurrences)
            try:
                if (
                    _diagnosed_source_ids is not None
                    and id(source) in _diagnosed_source_ids
                ):
                    continue
                if connections is None and isinstance(
                    source,
                    (
                        AltiumSchPort,
                        AltiumSchCrossSheetConnector,
                        AltiumSchPowerPort,
                        AltiumSchHarnessConnector,
                    ),
                ):
                    continue
                if connections is not None and _emit_harness_source(
                    builder,
                    source,
                    harnesses,
                    labels,
                    nettext,
                    connections,
                    settings,
                    area_color,
                    links,
                    occurrences,
                    port_settings,
                    junction_settings,
                    junction_colors,
                    port_admission=port_admission,
                    port_children=port_children,
                    ordinary_port_context=ordinary_port_context,
                    masked_colors=masked_colors,
                    active_masks=active_masks,
                    masked_color=masked_color,
                ):
                    continue
                if isinstance(source, AltiumSchComponent):
                    # The owner painter opens its own boundary and actual field groups.
                    occurrences.update(
                        emit_owned_component(
                            builder,
                            components[id(source)],
                            labels,
                            links,
                            images=images,
                            effective_colors=masked_colors,
                            view=settings,
                            junction_settings=junction_settings,
                            junction_colors=junction_colors,
                        )
                    )
                elif isinstance(source, AltiumSchSheetSymbol):
                    assert sheet_owners is not None
                    occurrences.update(
                        emit_sheet_owner(
                            builder,
                            sheet_owners.owners[id(source)],
                            sheet_owners,
                            labels,
                            connections,
                            links,
                            display,
                            images=images,
                            view=settings,
                            area_color=area_color,
                            junction_settings=junction_settings,
                            junction_colors=junction_colors,
                            masked_colors=masked_colors,
                        )
                    )
                elif isinstance(source, AltiumSchTemplate):
                    occurrences.update(
                        emit_template(
                            builder,
                            templates[id(source)],
                            labels,
                            images,
                            display,
                            links,
                            components=components,
                            view=settings,
                            junction_settings=junction_settings,
                            junction_colors=junction_colors,
                            effective_colors=masked_colors,
                        )
                    )
                elif type(source) is AltiumSchSignalHarness:
                    if sheet_owners is None:
                        raise SchPaintRenderError(
                            "render", "missing_direct_harness_context"
                        )
                    occurrences[id(source)] = builder.begin(
                        "source", links.get(id(source))
                    )
                    emit_harness_body(
                        builder,
                        prepare_harness_body(source, sheet_owners.harness_bodies),
                        masks=active_masks,
                        masked_color=masked_color,
                    )
                    # The Wire hotspot override is empty; InternalDraw still runs the
                    # ordinary ordered junction suffix on the actual harness vertices.
                    if connections is not None:
                        emit_junctions(
                            builder,
                            source,
                            connections,
                            junction_colors=junction_colors,
                            junction_settings=junction_settings,
                        )
                    builder.end()
                elif _is_empty_sheet_label(source, display, labels):
                    assert isinstance(source, AltiumSchLabel)
                    # An empty sheet-owned label still resolves its font and bounds,
                    # but Altium emits no boundary for an empty group.
                    labels.label(
                        builder, source, display_text=display.label_display(source)
                    )
                else:
                    if isinstance(source, AltiumSchHarnessConnector):
                        raise SchPaintRenderError(
                            "render", "missing_direct_harness_context"
                        )
                    occurrences[id(source)] = builder.begin(
                        "source", links.get(id(source))
                    )
                    occurrences.update(
                        _emit_ordinary_source(
                            builder,
                            source,
                            labels,
                            nettext,
                            connections,
                            settings,
                            area_color,
                            images,
                            parameters,
                            blankets,
                            blanket_budget,
                            directives,
                            mask_context,
                            masked_colors,
                            display,
                            document=document,
                            links=links,
                            junction_colors=junction_colors,
                            junction_settings=junction_settings,
                            port_children=port_children,
                            active_masks=active_masks,
                            masked_color=masked_color,
                            _matrix_session=_matrix_session,
                            _svg_diagnostics=_svg_diagnostics,
                        )
                    )
                    builder.end()
            except SchPaintError as error:
                # Per-object containment: this object is left out with an
                # error diagnostic and the sheet carries on.
                if _svg_diagnostics is None:
                    raise
                builder.rollback(checkpoint)
                for key in list(occurrences)[emitted:]:
                    del occurrences[key]
                _svg_diagnostics.append(error_diagnostic(error, source))
    return occurrences


def _blanket_back_source(
    source: AltiumSchBlanket,
    area_color: int,
    *,
    effective_color: int | None = None,
) -> bool:
    count = 4 if source.is_collapsed else len(source.vertices)
    effective_area = (
        int(source.area_color or 0) if effective_color is None else effective_color
    )
    return count > 2 and (effective_area & 0xFFFFFF) != (area_color & 0xFFFFFF)


def _emit_harness_source(
    builder: SceneBuilder,
    source: DocumentSource,
    harnesses: DocumentHarnesses | None,
    labels: LabelPainter,
    text: NetTextPainter,
    connections: EditorConnections,
    settings: SchPaintView,
    area_color: int,
    links: Mapping[int, dto.SourceLink | None],
    occurrences: dict[int, str],
    port_settings: EffectivePortSettings | None,
    junction_settings: EffectiveJunctionSettings | None,
    junction_colors: EffectiveJunctionColors | None,
    *,
    port_admission: _SourceAdmission | None = None,
    port_children: Mapping[int, tuple[PreparedField, ...]] | None = None,
    ordinary_port_context: Literal[True] | None = None,
    masked_colors: Mapping[int, int] | None = None,
    active_masks: Sequence[MaskBounds] = (),
    masked_color: int | None = None,
) -> bool:
    if harnesses is None and not isinstance(source, AltiumSchPort):
        return False
    if isinstance(source, AltiumSchHarnessConnector):
        harnesses = _require_harness_service(harnesses)
        if id(source) not in harnesses.owners:
            return False
        occurrences.update(
            emit_harness_connector(
                builder,
                harnesses.owners[id(source)],
                harnesses,
                labels,
                text,
                connections,
                links,
                junction_settings=junction_settings,
                junction_colors=junction_colors,
                masked_colors=masked_colors,
            )
        )
        return True
    if type(source) is AltiumSchSignalHarness:
        harnesses = _require_harness_service(harnesses)
        occurrences[id(source)] = builder.begin("source", links.get(id(source)))
        emit_harness_body(
            builder,
            prepare_harness_body(source, harnesses.bodies),
            masks=active_masks,
            masked_color=masked_color,
        )
        emit_junctions(
            builder,
            source,
            connections,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
        )
        builder.end()
        return True
    if isinstance(source, AltiumSchPort):
        state = _port_harness_state(
            source,
            harnesses,
            port_settings,
            port_admission,
            ordinary_port_context,
            is_masked=masked_colors is not None and id(source) in masked_colors,
        )
        if state is None:
            return False
        assert port_settings is not None
        occurrences[id(source)] = builder.begin("source", links.get(id(source)))
        # An auto-sized port's hotspots follow its drawn (adjusted) geometry.
        points = emit_connector(
            builder,
            source,
            text,
            connections,
            port_settings=port_settings,
            harness_state=state,
            effective_color=None
            if masked_colors is None
            else masked_colors.get(id(source)),
        )
        if settings.hotspots:
            emit_hotspots(builder, points, area_color=area_color)
        emit_junction_points(
            builder,
            points,
            connections,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
        )
        _emit_port_child_fields(
            builder, source, port_children, labels, links, masked_colors, occurrences
        )
        builder.end()
        return True
    return False


def _emit_port_child_fields(
    builder: SceneBuilder,
    source: AltiumSchPort,
    port_children: Mapping[int, tuple[PreparedField, ...]] | None,
    labels: LabelPainter,
    links: Mapping[int, dto.SourceLink | None],
    masked_colors: Mapping[int, int] | None,
    occurrences: dict[int, str],
) -> None:
    if port_children is None:
        return
    fields = port_children.get(id(source))
    if not fields:
        return
    occurrences.update(
        emit_port_children(
            builder, fields, labels, links, effective_colors=masked_colors
        )
    )


def _require_harness_service(harnesses: DocumentHarnesses | None) -> DocumentHarnesses:
    assert harnesses is not None
    return harnesses


def _port_harness_state(
    source: AltiumSchPort,
    harnesses: DocumentHarnesses | None,
    settings: EffectivePortSettings | None,
    admission: _SourceAdmission | None,
    ordinary_context: Literal[True] | None,
    *,
    is_masked: bool = False,
) -> HarnessPortState | None:
    if settings is None or admission is None:
        return None
    if is_masked:
        # A masked port is never treated as a harness object.
        return HarnessPortState(False, 15_187_117, source.harness_type)
    if harnesses is not None and id(source) in harnesses.ports:
        return harnesses.ports[id(source)]
    if ordinary_context is not True:
        return HarnessPortState(
            bool(source.harness_type), source.harness_color, source.harness_type
        )
    # The Doc caller derives painted sources from this same complete admission.
    return HarnessPortState(False, source.harness_color, source.harness_type)


def _emit_blanket_backs(
    builder: SceneBuilder,
    sources: Sequence[DocumentSource],
    links: Mapping[int, dto.SourceLink | None],
    area_color: int,
    work_budget: _BlanketRenderBudget,
    *,
    masked_colors: Mapping[int, int] | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _diagnosed_source_ids: set[int] | None = None,
) -> dict[int, PreparedBlanket]:
    prepared: dict[int, PreparedBlanket] = {}
    opened = False
    for source in sources:
        if not isinstance(source, AltiumSchBlanket):
            continue
        if _diagnosed_source_ids is not None and id(source) in _diagnosed_source_ids:
            continue
        effective_color = (
            None if masked_colors is None else masked_colors.get(id(source))
        )
        if not _blanket_back_source(
            source, area_color, effective_color=effective_color
        ):
            continue
        checkpoint = builder.checkpoint()
        opened_here = not opened
        try:
            item = prepare_blanket(
                builder,
                source,
                area_color=area_color,
                work_budget=work_budget,
                effective_color=effective_color,
            )
            if not opened:
                builder.begin_transparent_back("transparent_back")
                opened = True
            builder.begin_transparent_back("derived_source", links.get(id(source)))
            emit_blanket_transparent_back(builder, item, area_color=area_color)
            prepared[id(source)] = item
            builder.end()
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            builder.rollback(checkpoint)
            if opened_here:
                opened = False
            _svg_diagnostics.append(error_diagnostic(error, source))
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
    if opened:
        builder.end()
    return prepared


def _emit_ordinary_source(
    builder: SceneBuilder,
    source: PrimitiveSource | DirectiveSource,
    labels: LabelPainter,
    nettext: NetTextPainter,
    connections: EditorConnections | None,
    settings: SchPaintView,
    area_color: int,
    images: ImagePainter,
    parameters: Mapping[str, str],
    blankets: Mapping[int, PreparedBlanket],
    work_budget: _BlanketRenderBudget,
    directives: Mapping[int, PreparedParameterSet],
    mask_context: CompileMaskPaintContext,
    masked_colors: Mapping[int, int],
    display: OrdinaryParameters,
    *,
    document: AltiumSchDoc,
    links: Mapping[int, dto.SourceLink | None],
    junction_colors: EffectiveJunctionColors | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
    port_children: Mapping[int, tuple[PreparedField, ...]] | None = None,
    active_masks: Sequence[MaskBounds] = (),
    masked_color: int | None = None,
    _matrix_session: Callable[[], NativeMatrixSession] | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> Mapping[int, str]:
    if isinstance(source, (AltiumSchCompileMask, AltiumSchParameterSet)):
        effective_color = masked_colors.get(id(source))
        _emit_directive(
            builder,
            source,
            directives,
            labels,
            parameters,
            settings,
            area_color,
            mask_context,
            effective_color=effective_color,
            _matrix_session=_matrix_session,
        )
        if isinstance(source, AltiumSchParameterSet):
            prepared = directives[id(source)]
            if connections is None:
                return emit_parameterset_children(
                    builder, prepared, labels, links, effective_color=effective_color
                )
            # The owner's junction phase visits its hotspots, then each placed
            # child repeats it at its own location.
            junctions = partial(
                emit_junction_points,
                builder,
                connections=connections,
                junction_colors=junction_colors,
                junction_settings=junction_settings,
            )
            junctions(parameterset_junction_points(prepared))
            return emit_parameterset_children(
                builder,
                prepared,
                labels,
                links,
                junctions=junctions,
                effective_color=effective_color,
            )
    elif isinstance(source, AltiumSchBlanket):
        item = blankets.get(id(source))
        if item is None:
            item = prepare_blanket(
                builder,
                source,
                area_color=area_color,
                work_budget=work_budget,
                effective_color=masked_colors.get(id(source)),
            )
        emit_blanket_body(builder, item)
    elif isinstance(source, AltiumSchPowerPort) and source.object_definition_id:
        _emit_custom_power_source(
            document,
            builder,
            source,
            nettext,
            settings,
            area_color,
            connections=connections,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
            effective_color=masked_colors.get(id(source)),
        )
    else:
        _emit_source(
            builder,
            source,
            labels,
            nettext,
            connections,
            settings,
            area_color,
            images,
            parameters,
            masked_colors,
            display,
            junction_colors=junction_colors,
            junction_settings=junction_settings,
            active_masks=active_masks,
            masked_color=masked_color,
            _svg_diagnostics=_svg_diagnostics,
        )
        if isinstance(source, AltiumSchPort):
            port_occurrences: dict[int, str] = {}
            _emit_port_child_fields(
                builder,
                source,
                port_children,
                labels,
                links,
                masked_colors,
                port_occurrences,
            )
            return port_occurrences

    return {}


def _emit_directive(
    builder: SceneBuilder,
    source: DirectiveSource,
    directives: Mapping[int, PreparedParameterSet],
    labels: LabelPainter,
    parameters: Mapping[str, str],
    settings: SchPaintView,
    area_color: int,
    mask_context: CompileMaskPaintContext,
    *,
    effective_color: int | None = None,
    _matrix_session: Callable[[], NativeMatrixSession] | None = None,
) -> None:
    if isinstance(source, AltiumSchCompileMask):
        effective_context = (
            mask_context
            if effective_color is None
            else CompileMaskPaintContext(
                mask_context.is_meta_file,
                mask_context.transparent_back_available,
                effective_color,
                effective_color=effective_color,
                effective_area_color=effective_color,
            )
        )
        emit_compilemask_body(builder, source, effective_context)
    else:
        prepared = directives[id(source)]
        emit_parameterset_body(
            builder,
            prepared,
            labels,
            parameters=parameters,
            area_color=area_color,
            effective_color=effective_color,
            _matrix_session=_matrix_session,
        )
        if settings.hotspots:
            emit_hotspots(
                builder, parameterset_hotspot_points(prepared), area_color=area_color
            )


def _document_source(source: object) -> DocumentSource | None:
    if isinstance(
        source,
        (
            AltiumSchNetLabel,
            AltiumSchCrossSheetConnector,
            AltiumSchPort,
            AltiumSchWire,
            AltiumSchBusEntry,
            AltiumSchNoErc,
            AltiumSchComponent,
            AltiumSchSheetSymbol,
            AltiumSchHarnessConnector,
        ),
    ):
        return source
    if type(source) is AltiumSchPowerPort:
        return source
    if type(source) in (
        AltiumSchJunction,
        AltiumSchImage,
        AltiumSchTextFrame,
        AltiumSchNote,
        AltiumSchBlanket,
        AltiumSchCompileMask,
        AltiumSchParameterSet,
    ):
        assert isinstance(
            source,
            (
                AltiumSchJunction,
                AltiumSchImage,
                AltiumSchTextFrame,
                AltiumSchNote,
                AltiumSchBlanket,
                AltiumSchCompileMask,
                AltiumSchParameterSet,
            ),
        )
        return source
    if isinstance(source, AltiumSchArc):
        return _document_arc(source)
    if isinstance(source, AltiumSchPolyline):
        # Wires, buses and harnesses inherit Polyline with distinct semantics.
        if type(source) is not AltiumSchPolyline:
            raise SchPaintRenderError("render", "unsupported_direct_document_item")
        return source
    if isinstance(source, (AltiumSchLine, AltiumSchPolygon, AltiumSchEllipse)):
        return _ordinary_source(source)
    if isinstance(
        source,
        (
            AltiumSchLabel,
            AltiumSchRectangle,
            AltiumSchRoundedRectangle,
            AltiumSchBezier,
        ),
    ):
        return source
    raise SchPaintRenderError("render", "unsupported_direct_document_item")


def _document_arc(source: AltiumSchArc) -> AltiumSchArc | None:
    if type(source) is AltiumSchEllipticalArc:
        return source if elliptical_arc_has_items(source) else None
    if type(source) is AltiumSchPieChart:
        return source
    if type(source) is not AltiumSchArc:
        raise SchPaintRenderError("render", "unsupported_direct_document_item")
    return source if arc_has_items(source) else None


def _ordinary_source(
    source: AltiumSchLine | AltiumSchPolygon | AltiumSchEllipse,
) -> AltiumSchLine | AltiumSchPolygon | AltiumSchEllipse | None:
    if type(source) is AltiumSchPolygon:
        return source if polygon_has_items(source) else None
    if type(source) is AltiumSchEllipse:
        # Altium's ellipse drawing suppresses native zero axes before a group.
        radii = (
            source.radius * 100_000 + source.radius_frac,
            source.secondary_radius * 100_000 + source.secondary_radius_frac,
        )
        return source if all(radius != 0 for radius in radii) else None
    if type(source) is not AltiumSchLine:
        raise SchPaintRenderError("render", "unsupported_direct_document_item")
    return source


def _emit_source(
    builder: SceneBuilder,
    source: PrimitiveSource,
    labels: LabelPainter,
    nettext: NetTextPainter,
    connections: EditorConnections | None,
    settings: SchPaintView,
    area_color: int,
    images: ImagePainter,
    parameters: Mapping[str, str],
    masked_colors: Mapping[int, int],
    display: OrdinaryParameters,
    *,
    junction_colors: EffectiveJunctionColors | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
    active_masks: Sequence[MaskBounds] = (),
    masked_color: int | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> None:
    if isinstance(source, AltiumSchNetLabel):
        emit_netlabel(
            builder, source, nettext, effective_color=masked_colors.get(id(source))
        )
    elif isinstance(source, (AltiumSchCrossSheetConnector, AltiumSchPort)):
        assert connections is not None
        emit_connector(
            builder,
            source,
            nettext,
            connections,
            effective_color=masked_colors.get(id(source)),
        )
    elif isinstance(source, (AltiumSchWire, AltiumSchBusEntry)):
        emit_wire(
            builder,
            source,
            effective_color=masked_colors.get(id(source)),
            masks=active_masks,
            masked_color=masked_color,
            _svg_diagnostics=_svg_diagnostics,
        )
    elif isinstance(source, AltiumSchNote):
        emit_note(
            builder,
            source,
            labels,
            display_text=textframe_display_text(source, parameters),
            area_color=area_color,
        )
    elif isinstance(
        source, (AltiumSchLabel, AltiumSchImage, AltiumSchTextFrame, AltiumSchJunction)
    ):
        _emit_content(builder, source, labels, images, display, settings, area_color)
    elif isinstance(source, (AltiumSchNoErc, AltiumSchPowerPort)):
        _emit_marker(
            builder,
            source,
            nettext,
            settings,
            area_color,
            connections=connections,
            effective_color=masked_colors.get(id(source)),
            junction_settings=junction_settings,
            junction_colors=junction_colors,
        )
    else:
        emit_document_shape(builder, source)
    if isinstance(
        source,
        (
            AltiumSchNetLabel,
            AltiumSchCrossSheetConnector,
            AltiumSchPort,
            AltiumSchWire,
            AltiumSchBusEntry,
        ),
    ):
        # Altium's wire drawing suppresses hotspot drawing; the independent
        # InternalDraw junction phase still visits its original vertices.
        if settings.hotspots and not isinstance(source, AltiumSchWire):
            emit_hotspots(builder, hot_spots(source), area_color=area_color)
        if connections is not None:
            emit_junctions(
                builder,
                source,
                connections,
                junction_colors=junction_colors,
                junction_settings=junction_settings,
            )


def _emit_content(
    builder: SceneBuilder,
    source: AltiumSchLabel | AltiumSchImage | AltiumSchTextFrame | AltiumSchJunction,
    labels: LabelPainter,
    images: ImagePainter,
    parameters: OrdinaryParameters,
    settings: SchPaintView,
    area_color: int,
) -> None:
    if isinstance(source, AltiumSchJunction):
        _emit_saved_junction_source(builder, source, settings, area_color)
    elif isinstance(source, AltiumSchImage):
        images.image(builder, source)
    elif isinstance(source, AltiumSchTextFrame):
        emit_textframe(
            builder,
            source,
            labels,
            display_text=parameters.textframe_display(source),
        )
    else:
        labels.label(builder, source, display_text=parameters.label_display(source))


def _emit_saved_junction_source(
    builder: SceneBuilder,
    source: AltiumSchJunction,
    settings: SchPaintView,
    area_color: int,
) -> None:
    emit_junction_body(builder, source)
    # HotSpotsFinder admits only a locked Junction's own real location.
    if settings.hotspots and source.locked:
        emit_hotspots(builder, (native_point(source.location),), area_color=area_color)


def _emit_marker(
    builder: SceneBuilder,
    source: AltiumSchNoErc | AltiumSchPowerPort,
    text: NetTextPainter,
    settings: SchPaintView,
    area_color: int,
    *,
    connections: EditorConnections | None,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    effective_color: int | None = None,
) -> None:
    if isinstance(source, AltiumSchPowerPort):
        assert connections is not None
        emit_default_powerport(builder, source, text, effective_color=effective_color)
        if settings.hotspots:
            emit_hotspots(
                builder, powerport_hotspot_points(source), area_color=area_color
            )
        # InternalDraw appends origin junction Items after body and hotspots.
        if junction_settings is not None:
            emit_powerport_junctions(
                builder,
                source,
                connections,
                junction_settings=junction_settings,
                junction_colors=junction_colors,
            )
    else:
        emit_noerc_body(builder, source, effective_color=effective_color)
        if settings.hotspots:
            emit_hotspots(builder, noerc_hotspot_points(source), area_color=area_color)
        # InternalDraw's junction phase also runs at the No ERC location.
        if connections is not None:
            emit_junction_points(
                builder,
                noerc_hotspot_points(source),
                connections,
                junction_colors=junction_colors,
                junction_settings=junction_settings,
            )


def _ordinary_mask_contacts(admission: _SourceAdmission) -> bool:
    return any(
        type(source) is AltiumSchCompileMask and not source.is_collapsed
        for source in admission.admitted(admission.source_objects)
    )


def _admitted_masked_contact_ids(
    admission: _SourceAdmission,
    masked_colors: Mapping[int, int] | None,
) -> frozenset[int]:
    if not masked_colors:
        return frozenset()
    admitted_ids = {
        id(source) for source in admission.admitted(admission.source_objects)
    }
    return frozenset(identity for identity in masked_colors if identity in admitted_ids)


def _prepare_mask_components(
    document: AltiumSchDoc,
    sheet: AltiumSchSheet,
    layout: SheetLayout,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    editor: QualifiedEditorContacts,
    masked_colors: Mapping[int, int] | None,
    *,
    active_masks: Sequence[MaskBounds] = (),
) -> tuple[dict[int, PreparedComponent], EditorConnections]:
    # This is the real ordinary editor model, not a fabricated compiled project.
    connections = EditorConnections(
        sources,
        display_unit=sheet.display_unit,
        contacts=editor,
        masked_source_ids=_admitted_masked_contact_ids(admission, masked_colors),
        active_directive_ids=_mask_active_directives(
            admission, {} if masked_colors is None else masked_colors
        ),
        active_masks=active_masks,
    )
    contacts = qualify_editor_component_contacts(admission, editor, connections)
    return _prepare_components(
        document, sheet, layout, admission, sources, contacts=contacts
    ), connections


def _mask_contains_point(mask: MaskBounds, point: tuple[int, int]) -> bool:
    return mask[0] < point[0] < mask[2] and mask[1] < point[1] < mask[3]


def _component_masked(
    source: AltiumSchComponent,
    masks: Sequence[MaskBounds],
    editor: QualifiedEditorContacts,
) -> bool:
    origin = _mask_native_point(source.location)
    pins = tuple(editor.component_pin_contacts(source))
    return any(
        _mask_contains_point(mask, origin)
        and all(_mask_contains_point(mask, pin.point) for pin in pins)
        for mask in masks
    )


def _port_masked(source: AltiumSchPort, masks: Sequence[MaskBounds]) -> bool:
    origin, far = port_points(source)
    return any(
        _mask_contains_point(mask, origin) and _mask_contains_point(mask, far)
        for mask in masks
    )


def _bus_entry_masked(source: AltiumSchBusEntry, masks: Sequence[MaskBounds]) -> bool:
    start = _mask_native_point(source.location)
    end = _mask_native_point(source.corner)
    return any(
        _mask_contains_point(mask, start) and _mask_contains_point(mask, end)
        for mask in masks
    )


def _collect_sheet_symbol_mask_colors(
    source: AltiumSchSheetSymbol,
    masks: Sequence[MaskBounds],
    admission: _SourceAdmission | None,
    color: int,
    result: dict[int, int],
) -> None:
    origin = _mask_native_point(source.location)
    children = tuple(admission.children(source, ())) if admission is not None else ()
    entry_points: list[tuple[AltiumSchSheetEntry, tuple[int, int]]] = []
    has_unresolvable_entry = False
    if admission is not None:
        for child in children:
            if type(child) is AltiumSchSheetEntry:
                assert isinstance(child, AltiumSchSheetEntry)
                try:
                    pt = sheet_entry_contact_point(child, source, admission)
                except SchPaintError:
                    has_unresolvable_entry = True
                    continue
                entry_points.append((child, pt))
    if not has_unresolvable_entry and any(
        _mask_contains_point(mask, origin)
        and all(_mask_contains_point(mask, pt) for _, pt in entry_points)
        for mask in masks
    ):
        result[id(source)] = color
        for child in children:
            result[id(child)] = color
        return
    for entry, pt in entry_points:
        if any(_mask_contains_point(mask, pt) for mask in masks):
            result[id(entry)] = color


def _collect_harness_connector_mask_colors(
    source: AltiumSchHarnessConnector,
    masks: Sequence[MaskBounds],
    admission: _SourceAdmission | None,
    color: int,
    result: dict[int, int],
) -> None:
    origin = _mask_native_point(source.location)
    master_resolvable = True
    try:
        master = harness_frame(source).master
    except SchPaintError:
        master_resolvable = False
        master = origin
    children = tuple(admission.children(source, ())) if admission is not None else ()
    entry_points: list[tuple[AltiumSchHarnessEntry, tuple[int, int]]] = []
    has_unresolvable_entry = False
    if admission is not None:
        for child in children:
            if type(child) is AltiumSchHarnessEntry:
                assert isinstance(child, AltiumSchHarnessEntry)
                try:
                    pt = harness_entry_point(child, source, admission)
                except SchPaintError:
                    has_unresolvable_entry = True
                    continue
                entry_points.append((child, pt))
    if (
        master_resolvable
        and not has_unresolvable_entry
        and any(
            _mask_contains_point(mask, origin)
            and _mask_contains_point(mask, master)
            and all(_mask_contains_point(mask, pt) for _, pt in entry_points)
            for mask in masks
        )
    ):
        result[id(source)] = color
        for child in children:
            result[id(child)] = color
        return
    for entry, pt in entry_points:
        if any(_mask_contains_point(mask, pt) for mask in masks):
            result[id(entry)] = color


def _mark_masked_with_children(
    source: DocumentSource,
    admission: _SourceAdmission | None,
    color: int,
    result: dict[int, int],
    *,
    include_children: bool,
) -> None:
    result[id(source)] = color
    if include_children and admission is not None:
        for child in admission.children(source, ()):
            result[id(child)] = color


def _collect_single_electrical_mask_color(
    source: DocumentSource,
    masks: Sequence[MaskBounds],
    editor: QualifiedEditorContacts | None,
    admission: _SourceAdmission | None,
    color: int,
    result: dict[int, int],
) -> None:
    source_type = type(source)
    if source_type is AltiumSchComponent:
        if editor is not None:
            _collect_component_mask_colors(
                source, masks, editor, admission, color, result
            )
    elif source_type is AltiumSchPort:
        assert isinstance(source, AltiumSchPort)
        if _port_masked(source, masks):
            _mark_masked_with_children(
                source, admission, color, result, include_children=True
            )
    elif source_type in (AltiumSchPowerPort, AltiumSchCrossSheetConnector):
        assert isinstance(source, (AltiumSchPowerPort, AltiumSchCrossSheetConnector))
        if any(
            _mask_contains_point(mask, _mask_native_point(source.location))
            for mask in masks
        ):
            result[id(source)] = color
    elif source_type is AltiumSchBusEntry:
        assert isinstance(source, AltiumSchBusEntry)
        if _bus_entry_masked(source, masks):
            result[id(source)] = color
    elif source_type is AltiumSchCompileMask:
        assert isinstance(source, AltiumSchCompileMask)
        if not source.is_collapsed:
            own = _compile_mask_bounds(source)
            if any(_strict_mask_contains(mask, own) for mask in masks):
                result[id(source)] = color
    elif source_type is AltiumSchSheetSymbol:
        assert isinstance(source, AltiumSchSheetSymbol)
        _collect_sheet_symbol_mask_colors(source, masks, admission, color, result)
    elif source_type is AltiumSchHarnessConnector:
        assert isinstance(source, AltiumSchHarnessConnector)
        _collect_harness_connector_mask_colors(
            source, masks, admission, color, result
        )
    elif source_type in (
        AltiumSchNoErc,
        AltiumSchParameterSet,
        AltiumSchBlanket,
    ):
        assert isinstance(
            source, (AltiumSchNoErc, AltiumSchParameterSet, AltiumSchBlanket)
        )
        if _ordinary_directive_masked(source, masks):
            _mark_masked_with_children(
                source,
                admission,
                color,
                result,
                include_children=source_type is AltiumSchParameterSet,
            )


def _collect_electrical_mask_colors(
    sources: Sequence[DocumentSource],
    masks: Sequence[MaskBounds],
    editor: QualifiedEditorContacts | None,
    admission: _SourceAdmission | None,
    color: int,
    result: dict[int, int],
) -> None:
    for source in sources:
        _collect_single_electrical_mask_color(
            source, masks, editor, admission, color, result
        )


def _propagate_component_masks(
    components: Mapping[int, PreparedComponent], colors: dict[int, int]
) -> None:
    # Native fully masked owners propagate to their actual painted descendants.
    for source_id, component in components.items():
        color = colors.get(source_id)
        if color is None:
            continue
        for item in component.items:
            colors[id(item.source)] = color


def _mask_active_directives(
    admission: _SourceAdmission, masked_colors: Mapping[int, int]
) -> frozenset[int]:
    return frozenset(
        id(source)
        for source in admission.admitted(admission.source_objects)
        if (
            type(source) is AltiumSchParameterSet
            or (isinstance(source, AltiumSchNoErc) and source.is_active)
        )
        and id(source) not in masked_colors
    )


def _collect_component_mask_colors(
    source: AltiumSchComponent,
    masks: Sequence[MaskBounds],
    editor: QualifiedEditorContacts,
    admission: _SourceAdmission | None,
    color: int,
    result: dict[int, int],
) -> None:
    if _component_masked(source, masks, editor):
        result[id(source)] = color
    for pin in editor.component_pin_contacts(source):
        if any(_mask_contains_point(mask, pin.point) for mask in masks):
            result[id(pin.source)] = color
            if admission is not None:
                for child in admission.children(pin.source, ()):
                    result[id(child)] = color


def _ordinary_editor_contacts(
    project: _LogicalPaintRequest | _PhysicalPaintRequest | None,
    admission: _SourceAdmission,
    sources: Sequence[DocumentSource],
    *,
    sheet_owners: SheetOwners | None = None,
    harnesses: DocumentHarnesses | None = None,
) -> QualifiedEditorContacts | None:
    del project, sources
    if not _ordinary_mask_contacts(admission):
        return None
    if harnesses is not None:
        return harnesses.contacts
    if sheet_owners is not None and sheet_owners.contacts is not None:
        return sheet_owners.contacts
    return prepare_editor_contacts(admission)


def _document_image_sources(
    painted: list[DocumentSource],
    components: Mapping[int, PreparedComponent],
    templates: Mapping[int, PreparedTemplate],
) -> list[AltiumSchImage]:
    candidates: list[object] = list(painted)
    candidates.extend(
        item.source for owner in components.values() for item in owner.items
    )
    candidates.extend(
        source for owner in templates.values() for source in owner.children
    )
    return [source for source in candidates if isinstance(source, AltiumSchImage)]


def _failed_document_images(
    candidates: list[AltiumSchImage],
    images: ImagePainter,
    admission: _SourceAdmission,
    diagnostics: list[SchPaintDiagnostic],
    context: str,
) -> set[int]:
    failed: set[int] = set()
    for source in candidates:
        try:
            images._preflight_source(source)
        except SchPaintError as error:
            _record_preparation_diagnostic(
                diagnostics,
                error,
                source,
                owner=admission.parent(source),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=context,
            )
            failed.add(id(source))
    return failed


def _retain_document_image_children(
    components: dict[int, PreparedComponent],
    templates: dict[int, PreparedTemplate],
    failed: set[int],
) -> None:
    for key, owner in tuple(components.items()):
        retained_items = tuple(
            item for item in owner.items if id(item.source) not in failed
        )
        if len(retained_items) != len(owner.items):
            components[key] = replace(owner, items=retained_items)
    for key, owner in tuple(templates.items()):
        retained_children = tuple(
            source for source in owner.children if id(source) not in failed
        )
        if len(retained_children) != len(owner.children):
            templates[key] = replace(owner, children=retained_children)


def _preflight_document_images(
    painted: list[DocumentSource],
    components: dict[int, PreparedComponent],
    templates: dict[int, PreparedTemplate],
    images: ImagePainter,
    admission: _SourceAdmission,
    diagnostics: list[SchPaintDiagnostic],
    context: str,
) -> list[DocumentSource]:
    failed = _failed_document_images(
        _document_image_sources(painted, components, templates),
        images,
        admission,
        diagnostics,
        context,
    )
    _retain_document_image_children(components, templates, failed)
    return [source for source in painted if id(source) not in failed]
