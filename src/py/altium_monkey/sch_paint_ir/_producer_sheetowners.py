"""Ordinary sheet-owner hierarchy with explicit effective painter context."""

from __future__ import annotations

from ._errors import _record_preparation_diagnostic
from ._diagnostics import SchPaintDiagnostic

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace as _replace_dataclass
from types import MappingProxyType

from msgspec.structs import replace

from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_font_manager import FontIDManager
from altium_monkey.altium_netlist_single_sheet import _parse_bus_range
from altium_monkey.altium_netlist_wire_connectivity import (
    _composed_point,
    altium_internal_tolerance_for_display_unit,
    point_on_segment_with_frac,
)
from altium_monkey.altium_record_sch__file_name import AltiumSchFileName
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_record_sch__sheet_name import AltiumSchSheetName
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from altium_monkey.altium_record_sch__sheet import AltiumSchSheet
from altium_monkey.altium_record_sch__signal_harness import AltiumSchSignalHarness
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from . import generated as dto
from ._errors import SchPaintError, SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_connections import (
    ContactObject,
    EditorConnections,
    QualifiedEditorContacts,
    NativePoint,
    _fully_masked_wire_link_ids,
    _stored,
    native_point,
)
from ._producer_contacts import (
    prepare_editor_contacts,
    sheet_entry_contact_point,
)
from ._producer_hotspots import emit_hotspots
from ._producer_harness import (
    QualifiedHarnessBodyContext,
    qualify_document_harness_bodies,
)
from ._producer_note import _modify_color
from ._producer_label import LabelPainter
from ._producer_images import ImagePainter
from ._producer_parameters import OrdinaryParameters
from ._producer_pin import compilation_masked_color as _masked_blend, solid_brush
from ._producer_sheetentry import (
    SheetEntryPaintContext,
    emit_sheet_entry,
)
from ._producer_sheetsymbol import (
    PreparedSheetSymbol,
    SheetField,
    SheetSymbolPaintContext,
    emit_sheet_field,
    emit_sheet_symbol_body,
    prepare_sheet_symbol,
)
from ._producer_wires import (
    EffectiveJunctionColors,
    EffectiveJunctionSettings,
    emit_junction_points,
    native_stroke,
)
from ._view import SchPaintView

type SheetChild = AltiumSchSheetEntry | AltiumSchSheetName | AltiumSchFileName


@dataclass(frozen=True, slots=True)
class SheetOwnerRequest:
    """Resolved ordinary request facts, never inferred server preferences."""

    show_entry_direction: bool
    use_harness_color: bool
    junction_colors: EffectiveJunctionColors
    optimized: bool
    single_slash_negation: bool
    recycle_image_opacity: float | None = None
    recycle_image_grayscale: bool | None = None


@dataclass(frozen=True, slots=True)
class PreparedSheetOwner:
    body: PreparedSheetSymbol
    children: tuple[SheetChild, ...]
    paint: SheetSymbolPaintContext

    @property
    def painted_source_ids(self) -> frozenset[int]:
        return frozenset(
            (id(self.body.source), *(id(child) for child in self.children))
        )


@dataclass(frozen=True, slots=True)
class SheetOwners:
    request: SheetOwnerRequest
    admission: _SourceAdmission
    contacts: QualifiedEditorContacts | None
    owners: Mapping[int, PreparedSheetOwner]
    harness_bodies: QualifiedHarnessBodyContext
    entry_harness: Mapping[int, EntryHarnessState] | None
    contact_error: SchPaintRenderError | None = None


@dataclass(frozen=True, slots=True)
class EntryHarnessState:
    is_harness: bool
    color: int
    connection: AltiumSchSignalHarness | None


def prepare_sheet_owners(
    admission: _SourceAdmission,
    fonts: FontIDManager,
    request: SheetOwnerRequest | None,
    *,
    sheet: AltiumSchSheet,
    context: _PaintSourceContext | None,
    display_crossovers: bool | None = None,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> SheetOwners | None:
    """Prepare actual owned sources and the ordinary loaded-sheet reduction."""
    owners = tuple(
        source
        for source in admission.admitted(admission.source_objects)
        if type(source) is AltiumSchSheetSymbol
    )
    if not owners:
        return None
    if request is None:
        raise SchPaintRenderError("render", "missing_sheet_owner_context")
    if context is None:
        raise SchPaintRenderError("render", "missing_sheet_owner_context")
    prepared: dict[int, PreparedSheetOwner] = {}
    for owner in owners:
        try:
            prepared[id(owner)] = _prepare_owner(
                owner,
                admission,
                request,
                context,
                _svg_diagnostics=_svg_diagnostics,
                _svg_context=_svg_context,
                _diagnosed_source_ids=_diagnosed_source_ids,
            )
        except SchPaintError as error:
            # Per-object containment: this sheet symbol is left out.
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                owner,
                owner=admission.parent(owner),
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(owner))
    try:
        harnesses = qualify_document_harness_bodies(
            admission,
            context,
            display_crossovers=display_crossovers,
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
            sheet,
            owner=None,
            source_objects=admission.source_objects,
            parents=admission.parent_by_source_id,
            context=_svg_context + ": harness bodies unavailable",
        )
        harnesses = QualifiedHarnessBodyContext(admission, ())
    try:
        entries = _prepare_entry_harness(
            admission,
            harnesses,
            sheet.display_unit,
            active_masks=active_masks,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        )
    except SchPaintRenderError as error:
        if (
            _svg_diagnostics is None
            or error.reason != "unsupported_direct_harness_link_merge"
        ):
            raise
        _record_preparation_diagnostic(
            _svg_diagnostics,
            error,
            sheet,
            owner=None,
            source_objects=admission.source_objects,
            parents=admission.parent_by_source_id,
            context=_svg_context
            + ": entry links unavailable; falling back to plain editor contacts",
        )
        for owner in prepared.values():
            for child in owner.children:
                if not isinstance(child, AltiumSchSheetEntry):
                    continue
                _record_preparation_diagnostic(
                    _svg_diagnostics,
                    error,
                    child,
                    owner=owner.body.source,
                    source_objects=admission.source_objects,
                    parents=admission.parent_by_source_id,
                    context=_svg_context + ": linked sheet entry presentation omitted",
                )
                if _diagnosed_source_ids is not None:
                    _diagnosed_source_ids.add(id(child))
        return SheetOwners(
            request,
            admission,
            prepare_editor_contacts(admission),
            prepared,
            harnesses,
            None,
            error,
        )
    connected = frozenset(
        key for key, state in entries.items() if state.connection is not None
    )
    try:
        contacts = _owner_contacts(
            admission,
            harnesses,
            connected,
            sheet.display_unit,
            active_masks=active_masks,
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
            sheet,
            owner=None,
            source_objects=admission.source_objects,
            parents=admission.parent_by_source_id,
            context=_svg_context + ": harness connector contacts fallback",
        )
        contacts = prepare_editor_contacts(
            admission, connected_harness_entry_ids=connected
        )
    return SheetOwners(
        request,
        admission,
        contacts,
        prepared,
        harnesses,
        entries,
    )


def _owner_contacts(
    admission: _SourceAdmission,
    bodies: QualifiedHarnessBodyContext,
    connected: frozenset[int],
    display_unit: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> QualifiedEditorContacts:
    if any(
        type(source) is AltiumSchHarnessConnector
        for source in admission.admitted(admission.source_objects)
    ):
        return _connector_owner_contacts(
            admission,
            bodies,
            connected,
            display_unit,
            active_masks=active_masks,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        )
    if not any(
        isinstance(source, AltiumSchPort) and bool(source.harness_type)
        for source in admission.admitted(admission.source_objects)
    ):
        return prepare_editor_contacts(admission, connected_harness_entry_ids=connected)
    # The loaded reduction excludes connector outputs; inference can therefore
    # retain a Port's stored type while its actual link supplies harness state.
    from ._producer_harnessconnector import prepare_harness_port_states

    ports = prepare_harness_port_states(
        admission, bodies, display_unit=display_unit, active_masks=active_masks
    )
    return prepare_editor_contacts(
        admission,
        connected_harness_entry_ids=connected,
        harness_port_ids=frozenset(
            identity for identity, state in ports.items() if state.is_harness
        ),
    )


def _connector_owner_contacts(
    admission: _SourceAdmission,
    bodies: QualifiedHarnessBodyContext,
    connected: frozenset[int],
    display_unit: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> QualifiedEditorContacts:
    from ._producer_harnessconnector import (
        _connected_entries,
        _prepare_owners,
        prepare_harness_port_states,
    )

    sources = tuple(admission.admitted(admission.source_objects))
    owners = _prepare_owners(
        sources,
        admission,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )
    wires = tuple(source for source in sources if isinstance(source, AltiumSchWire))
    tolerance = altium_internal_tolerance_for_display_unit(display_unit)
    connector_entries = _connected_entries(
        owners, admission, bodies, wires, tolerance, active_masks=active_masks
    )
    ports = prepare_harness_port_states(
        admission,
        bodies,
        display_unit=display_unit,
        owners=owners,
        active_masks=active_masks,
    )
    return prepare_editor_contacts(
        admission,
        connected_harness_entry_ids=connected | connector_entries,
        harness_port_ids=frozenset(
            identity for identity, state in ports.items() if state.is_harness
        ),
    )


def _prepare_entry_harness(
    admission: _SourceAdmission,
    harnesses: QualifiedHarnessBodyContext,
    display_unit: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> Mapping[int, EntryHarnessState]:
    wires = tuple(
        source
        for source in admission.admitted(admission.source_objects)
        if isinstance(source, AltiumSchWire)
    )
    tolerance = altium_internal_tolerance_for_display_unit(display_unit)
    masked_harness_ids = _fully_masked_wire_link_ids(
        [body.source for body in harnesses.bodies], active_masks, tolerance
    )
    states: dict[int, EntryHarnessState] = {}
    for source in admission.admitted(admission.source_objects):
        if isinstance(source, AltiumSchSheetEntry):
            try:
                states[id(source)] = _entry_harness_state(
                    source,
                    admission,
                    harnesses,
                    wires,
                    tolerance,
                    active_masks=active_masks,
                    masked_harness_ids=masked_harness_ids,
                )
            except SchPaintError as error:
                if (
                    _svg_diagnostics is None
                    or getattr(error, "reason", None)
                    == "unsupported_direct_harness_link_merge"
                ):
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
    return MappingProxyType(states)


def _on_wire(point: NativePoint, wire: AltiumSchWire, tolerance: int) -> bool:
    for first, second in zip(wire.points, wire.points[1:]):
        location = _stored(point)
        first_point = native_point(first)
        start = _stored(first_point)
        second_point = native_point(second)
        end = _stored(second_point)
        if (
            type(point) is tuple
            and len(point) == 2
            and type(point[0]) is int
            and type(point[1]) is int
            and type(first_point[0]) is int
            and type(first_point[1]) is int
            and type(second_point[0]) is int
            and type(second_point[1]) is int
        ):
            px, py = point
            x1, y1 = first_point
            x2, y2 = second_point
        else:
            px, py = _composed_point(location)
            x1, y1 = _composed_point(start)
            x2, y2 = _composed_point(end)
        width = max(0, tolerance)
        if not (
            min(x1, x2) - width <= px <= max(x1, x2) + width
            and min(y1, y2) - width <= py <= max(y1, y2) + width
        ):
            continue
        if point_on_segment_with_frac(location, start, end, tolerance):
            return True
    return False


def _entry_harness_state(
    entry: AltiumSchSheetEntry,
    admission: _SourceAdmission,
    harnesses: QualifiedHarnessBodyContext,
    wires: tuple[AltiumSchWire, ...],
    tolerance: int,
    *,
    active_masks: Sequence[tuple[int, int, int, int]] = (),
    masked_harness_ids: frozenset[int] = frozenset(),
) -> EntryHarnessState:
    owner = admission.parent(entry)
    if not isinstance(owner, AltiumSchSheetSymbol):
        raise SchPaintRenderError("render", "unsupported_direct_contact_entry_owner")
    point = sheet_entry_contact_point(entry, owner, admission)
    if active_masks and any(
        left < point[0] < right and bottom < point[1] < top
        for left, bottom, right, top in active_masks
    ):
        # A masked sheet entry is never treated as a harness object.
        return EntryHarnessState(False, 15_187_117, None)
    # The first unmasked signal harness, in source order, whose segment touches the
    # entry's contact point gives its colour. Other wires there, or harnesses
    # that touch each other, do not change it.
    actual = next(
        (
            body
            for body in harnesses.bodies
            if id(body.source) not in masked_harness_ids
            and _on_wire(point, body.source, tolerance)
        ),
        None,
    )
    if actual is None:
        return EntryHarnessState(bool(entry.harness_type), 15_187_117, None)
    # Altium's harness properties calculation retains the stored type without connector
    # outputs, but sets the paint flag and actual nonempty connection color.
    return EntryHarnessState(True, actual.color, actual.source)


def _prepare_owner(
    owner: AltiumSchSheetSymbol,
    admission: _SourceAdmission,
    request: SheetOwnerRequest,
    context: _PaintSourceContext,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> PreparedSheetOwner:
    if admission.parent(owner) is not None:
        raise SchPaintRenderError("render", "unsupported_direct_sheet_owner_parent")
    children: list[SheetChild] = []
    for child in admission.children(owner, ()):
        if _is_hidden_parameter(child, owner, admission):
            continue
        try:
            children.append(_sheet_child(child, owner, admission))
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            if type(child) is AltiumSchParameter:
                _svg_diagnostics.append(
                    SchPaintDiagnostic(
                        "warning",
                        "sheet_symbol_parameter_omitted",
                        child.name or None,
                        _source_object=child,
                    )
                )
            else:
                _record_preparation_diagnostic(
                    _svg_diagnostics,
                    error,
                    child,
                    owner=owner,
                    source_objects=admission.source_objects,
                    parents=admission.parent_by_source_id,
                    context=_svg_context,
                )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(child))
    return PreparedSheetOwner(
        prepare_sheet_symbol(owner),
        tuple(children),
        SheetSymbolPaintContext(
            owner.is_multichannel(),
            solid_brush(int(owner.area_color or 0)),
            native_stroke(
                (0, 100_000, 300_000, 500_000)[int(owner.line_width)],
                int(owner.color or 0),
            ),
            context.options.paint_color_mode if owner._draws_as_device_sheet else None,
            context.options.is_metafile if owner._draws_as_device_sheet else None,
            request.recycle_image_opacity if owner._draws_as_device_sheet else None,
            request.recycle_image_grayscale if owner._draws_as_device_sheet else None,
        ),
    )


def _is_hidden_parameter(
    child: object, owner: AltiumSchSheetSymbol, admission: _SourceAdmission
) -> bool:
    """A hidden ComplexText has no geometry: Altium draws nothing for a sheet
    symbol's hidden parameter (a ChannelID, for example)."""
    return (
        type(child) is AltiumSchParameter
        and child.is_hidden
        and not child.is_image_parameter
        and admission.parent(child) is owner
        and not any(admission.children(child, ()))
    )


def _sheet_child(
    child: object, owner: AltiumSchSheetSymbol, admission: _SourceAdmission
) -> SheetChild:
    if type(child) not in (AltiumSchSheetEntry, AltiumSchSheetName, AltiumSchFileName):
        raise SchPaintRenderError("render", "unsupported_direct_sheet_owner_child")
    assert isinstance(
        child, (AltiumSchSheetEntry, AltiumSchSheetName, AltiumSchFileName)
    )
    if admission.parent(child) is not owner or any(admission.children(child, ())):
        raise SchPaintRenderError("render", "unsupported_direct_sheet_owner_child")
    # A sheet name or file name is drawn at its stored location and turn,
    # whether or not AutoPosition placed it (emit_sheet_field).
    return child


def emit_sheet_owner(
    builder: SceneBuilder,
    owner: PreparedSheetOwner,
    prepared: SheetOwners,
    labels: LabelPainter,
    connections: EditorConnections | None,
    links: Mapping[int, dto.SourceLink | None],
    display: OrdinaryParameters,
    *,
    view: SchPaintView,
    area_color: int,
    images: ImagePainter | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    masked_colors: Mapping[int, int] | None = None,
) -> dict[int, str]:
    """Retain the native owner group and ordered child chronology."""
    source = owner.body.source
    occurrences = {id(source): builder.begin("source", links.get(id(source)))}
    owner_masked = None if masked_colors is None else masked_colors.get(id(source))
    paint = owner.paint
    if owner_masked is not None:
        paint = _replace_dataclass(
            paint,
            fill=solid_brush(owner_masked),
            stroke=native_stroke(
                (0, 100_000, 300_000, 500_000)[int(source.line_width)],
                owner_masked,
            ),
        )
    # Altium's geometry group lookup reuses the parent for the same identifier;
    # drawing without children does not create another self boundary here.
    emit_sheet_symbol_body(
        builder,
        owner.body,
        paint,
        images=images,
        editor_artwork=view.editor_artwork,
    )
    _suffix(
        builder,
        source,
        prepared,
        connections,
        view,
        area_color,
        junction_settings=junction_settings,
        junction_colors=junction_colors,
    )
    for child in owner.children:
        if isinstance(child, AltiumSchSheetEntry) and (
            prepared.entry_harness is None or id(child) not in prepared.entry_harness
        ):
            continue
        # Hidden ComplexText has no geometry for the native leaf group to draw.
        if (
            isinstance(child, (AltiumSchSheetName, AltiumSchFileName))
            and child.is_hidden
        ):
            continue
        occurrences[id(child)] = _emit_child(
            builder,
            child,
            source,
            prepared,
            labels,
            connections,
            links,
            display,
            view,
            area_color,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
            masked_colors=masked_colors,
        )
    builder.end()
    return occurrences


def _emit_child(
    builder: SceneBuilder,
    child: SheetChild,
    owner: AltiumSchSheetSymbol,
    prepared: SheetOwners,
    labels: LabelPainter,
    connections: EditorConnections | None,
    links: Mapping[int, dto.SourceLink | None],
    display: OrdinaryParameters,
    view: SchPaintView,
    area_color: int,
    *,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    masked_colors: Mapping[int, int] | None = None,
) -> str:
    occurrence = builder.begin("source", links.get(id(child)))
    child_masked = None if masked_colors is None else masked_colors.get(id(child))
    if isinstance(child, AltiumSchSheetEntry):
        owner_masked = None if masked_colors is None else masked_colors.get(id(owner))
        emit_sheet_entry(
            builder,
            child,
            _entry_context(
                child,
                owner,
                prepared,
                effective_color=child_masked,
                owner_effective_area_color=owner_masked,
            ),
            labels,
            display_text=_entry_display(child),
        )
        _suffix(
            builder,
            child,
            prepared,
            connections,
            view,
            area_color,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
        )
    else:
        _emit_field(builder, child, labels, display, effective_color=child_masked)
    builder.end()
    return occurrence


def _emit_field(
    builder: SceneBuilder,
    source: SheetField,
    labels: LabelPainter,
    display: OrdinaryParameters,
    *,
    effective_color: int | None = None,
) -> None:
    if source.is_hidden:
        return
    text = display.label_display(source)
    if text is None:
        text = source.text
    if text.startswith("="):
        raise SchPaintRenderError("render", "missing_sheet_field_empty_value_color")
    emit_sheet_field(
        builder,
        source,
        labels,
        display_text=text,
        effective_color=int(source.color or 0)
        if effective_color is None
        else effective_color,
        visible=True,
    )


def _suffix(
    builder: SceneBuilder,
    source: ContactObject,
    prepared: SheetOwners,
    connections: EditorConnections | None,
    view: SchPaintView,
    area_color: int,
    *,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
) -> None:
    if prepared.contacts is None or connections is None:
        return
    if view.hotspots:
        emit_hotspots(
            builder, prepared.contacts.hotspot_points(source), area_color=area_color
        )
    emit_junction_points(
        builder,
        prepared.contacts.hotspot_points(source),
        connections,
        junction_colors=(
            prepared.request.junction_colors
            if junction_colors is None
            else junction_colors
        ),
        junction_settings=junction_settings,
    )


def _entry_display(source: AltiumSchSheetEntry) -> str:
    if source.text_style == "Prefix":
        bus = _parse_bus_range(source.name)
        if bus is not None:
            return bus.prefix
    return source.name


def _entry_context(
    source: AltiumSchSheetEntry,
    owner: AltiumSchSheetSymbol,
    prepared: SheetOwners,
    *,
    effective_color: int | None = None,
    owner_effective_area_color: int | None = None,
) -> SheetEntryPaintContext:
    assert prepared.entry_harness is not None
    state = prepared.entry_harness[id(source)]
    harness = state.is_harness
    if effective_color is not None:
        if harness and prepared.request.use_harness_color:
            owner_area = (
                int(owner.area_color or 0)
                if owner_effective_area_color is None
                else owner_effective_area_color
            )
            fill = _masked_blend(owner_area)
            line = fill
        else:
            fill, line = effective_color, effective_color
        shadow = (
            _shadow_paints(fill, shadow_base=effective_color) if harness else None
        )
        text_color = _masked_blend(fill)
    else:
        fill, line = int(source.area_color), int(source.color)
        if harness and prepared.request.use_harness_color:
            fill = _light(state.color, 40)
            line = _dark(fill, 100)
        shadow = _shadow_paints(fill) if harness else None
        text_color = int(source.text_color)
    return SheetEntryPaintContext(
        sheet_entry_contact_point(source, owner, prepared.admission),
        prepared.request.show_entry_direction,
        harness,
        solid_brush(fill),
        native_stroke(0, line),
        shadow,
        text_color,
        prepared.request.optimized,
        prepared.request.single_slash_negation,
    )


def _shadow_paints(
    fill: int, *, shadow_base: int = 0
) -> tuple[dto.SolidBrush, dto.Stroke]:
    # The shadow base is black (or masked color); Altium's colour blend uses signed truncation.
    shadow = _modify_color(60, fill, shadow_base)
    line = solid_brush(_light(shadow, 80), 125).color
    return solid_brush(_light(shadow, 100), 125), replace(
        native_stroke(0, 0), color=line
    )


def _light(color: int, amount: int) -> int:
    return sum(
        min(255, ((color >> shift) & 255) + amount) << shift for shift in (0, 8, 16)
    )


def _dark(color: int, amount: int) -> int:
    return sum(
        max(0, ((color >> shift) & 255) - amount) << shift for shift in (0, 8, 16)
    )
