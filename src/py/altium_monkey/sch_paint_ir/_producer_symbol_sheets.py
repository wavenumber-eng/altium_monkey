"""Library-editor sheet owners, as Altium draws them, and their source-owned
children."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from msgspec.structs import replace

from altium_monkey._altium_record_sch__harness_layout import AltiumSchHarnessBundle
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey._sch_source_projection import _hierarchy_bound_children
from altium_monkey.altium_netlist_single_sheet import _parse_bus_range
from altium_monkey.altium_record_sch__file_name import AltiumSchFileName
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_record_sch__sheet_name import AltiumSchSheetName
from altium_monkey.altium_record_sch__sheet_symbol import (
    AltiumSchSheetSymbol,
    _is_repeat_name,
)
from altium_monkey.altium_sch_paint_order import order_harness_layout_children_by_source

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_connections import native_point
from ._producer_contacts import sheet_entry_contact_point
from ._producer_label import _readable_orientation
from ._producer_pin import solid_brush
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project
from ._producer_sheetentry import (
    SheetEntryPaintContext,
    _entry_font_id,
    emit_sheet_entry,
)
from ._producer_sheetsymbol import (
    SheetSymbolPaintContext,
    emit_sheet_field,
    emit_sheet_symbol_body,
    prepare_sheet_symbol,
)
from ._producer_symbol_text import SymbolTextPainter, _FontKey
from ._producer_wires import native_stroke

type SymbolOwner = AltiumSchHarnessBundle | AltiumSchSheetSymbol
type SymbolChild = (
    SymbolOwner | AltiumSchSheetEntry | AltiumSchSheetName | AltiumSchFileName
)


@dataclass(frozen=True, slots=True)
class SymbolSheets:
    """Actual selected source slots, without rebinding mutable model children."""

    admission: _SourceAdmission
    children: Mapping[int, tuple[SymbolChild, ...]]
    descendant_ids: frozenset[int]
    painted_source_ids: frozenset[int]


def without_symbol_children(
    sources: list[object], prepared: SymbolSheets
) -> list[object]:
    """Keep owner roots in the flat pass while retaining descendants for identity."""
    return [source for source in sources if id(source) not in prepared.descendant_ids]


def prepare_symbol_sheets(admission: _SourceAdmission) -> SymbolSheets:
    """Select native owner field slots against the existing source projection."""
    children: dict[int, tuple[SymbolChild, ...]] = {}
    targets: set[int] = set()
    for source in admission.admitted(admission.source_objects):
        if type(source) not in (AltiumSchHarnessBundle, AltiumSchSheetSymbol):
            continue
        assert isinstance(source, (AltiumSchHarnessBundle, AltiumSchSheetSymbol))
        selected = _owner_children(source, admission)
        children[id(source)] = selected
        targets.update((id(source), *(id(child) for child in selected)))
    descendants = admission.descendant_ids_of_type(
        admission.source_objects, AltiumSchHarnessBundle
    ) | admission.descendant_ids_of_type(admission.source_objects, AltiumSchSheetSymbol)
    return SymbolSheets(
        admission, MappingProxyType(children), descendants, frozenset(targets)
    )


def _owner_children(
    owner: SymbolOwner, admission: _SourceAdmission
) -> tuple[SymbolChild, ...]:
    children = _hierarchy_bound_children(
        owner,
        admission.children(owner, ()),
        parent_by_source_id=admission.parent_by_source_id,
    )
    ordered = order_harness_layout_children_by_source(
        owner, children, parent_by_source_id=admission.parent_by_source_id
    )
    return tuple(_child(child, owner, admission) for child in ordered)


def _child(
    child: object, owner: SymbolOwner, admission: _SourceAdmission
) -> SymbolChild:
    allowed = (
        (AltiumSchSheetSymbol,)
        if isinstance(owner, AltiumSchHarnessBundle)
        else (AltiumSchSheetEntry, AltiumSchSheetName, AltiumSchFileName)
    )
    if type(child) not in allowed or admission.parent(child) is not owner:
        raise SchPaintRenderError("render", "unsupported_direct_symbol_owner_child")
    assert isinstance(
        child,
        (
            AltiumSchSheetSymbol,
            AltiumSchSheetEntry,
            AltiumSchSheetName,
            AltiumSchFileName,
        ),
    )
    if not isinstance(child, AltiumSchSheetSymbol) and any(
        admission.children(child, ())
    ):
        raise SchPaintRenderError("render", "unsupported_direct_symbol_owner_child")
    return child


def emit_symbol_owner(
    builder: SceneBuilder,
    source: SymbolOwner,
    prepared: SymbolSheets,
    text: SymbolTextPainter,
    links: Mapping[int, dto.SourceLink | None],
) -> dict[int, str]:
    """Draw an actual owner body before its selected first-level children."""
    occurrences = {id(source): builder.begin("source", links[id(source)])}
    children = prepared.children[id(source)]
    if isinstance(source, AltiumSchHarnessBundle):
        _bundle(builder, source)
    else:
        _sheet(builder, source, children)
    # Altium's painter populates connection arrays only for a sheet, not a
    # library.
    # Altium's library-editor drawing therefore has no junction provider to
    # replay.
    for child in children:
        if isinstance(child, (AltiumSchHarnessBundle, AltiumSchSheetSymbol)):
            occurrences.update(emit_symbol_owner(builder, child, prepared, text, links))
        else:
            occurrences[id(child)] = builder.begin("source", links[id(child)])
            _text_child(builder, child, source, prepared, text)
            builder.end()
    builder.end()
    return occurrences


def _sheet(
    builder: SceneBuilder,
    source: AltiumSchSheetSymbol,
    children: tuple[SymbolChild, ...],
) -> None:
    name = next(
        (child.text for child in children if isinstance(child, AltiumSchSheetName)), ""
    )
    emit_sheet_symbol_body(
        builder,
        prepare_sheet_symbol(source),
        SheetSymbolPaintContext(
            _is_repeat_name(name),
            solid_brush(int(source.area_color or 0)),
            native_stroke(
                (0, 100_000, 300_000, 500_000)[int(source.line_width)],
                int(source.color or 0),
            ),
        ),
    )


def _bundle(builder: SceneBuilder, source: AltiumSchHarnessBundle) -> None:
    _require_bundle(source)
    if not source.points:
        return
    base = native_stroke(
        (200_000, 300_000, 500_000, 700_000)[int(source.line_width)],
        int(source.color or 0),
    )
    dash = _stroke(
        source.line_width, int(source.color or 0), source.line_style, "round"
    )
    pen = replace(base, dash_style=dash.dash_style, dash_values=dash.dash_values)
    builder.check_draw_packet(
        (dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),),
        point_count=len(source.points),
        has_bounds=True,
    )
    points = tuple(
        _project(_native_point_storage(*native_point(point))) for point in source.points
    )
    builder.polyline(points, pen)


def _require_bundle(source: AltiumSchHarnessBundle) -> None:
    if any(
        (
            source.auto_wire,
            source.editing_end_point,
            source.is_highlighted,
            source.show_break_symbol,
            source.underline_color,
            source._draw_disabled,
            source._draw_dimmed,
            source._draw_compilation_masked,
            not source._draw_editable_in_current_view,
            bool(source._compilation_masked_segments),
            bool(source._segment_crossovers),
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_symbol_bundle_context")


def _text_child(
    builder: SceneBuilder,
    source: AltiumSchSheetEntry | AltiumSchSheetName | AltiumSchFileName,
    owner: SymbolOwner,
    prepared: SymbolSheets,
    text: SymbolTextPainter,
) -> None:
    if isinstance(source, AltiumSchSheetEntry):
        assert isinstance(owner, AltiumSchSheetSymbol)
        paint = _entry_context(source, owner, prepared)
        identifier = _entry_font_id(text.labels, source.text_font_id)
        key = text._key(identifier)
        _preview(text, key)
        emit_sheet_entry(
            builder,
            source,
            paint,
            text.labels,
            display_text=_entry_display(source),
        )
    else:
        if source.is_hidden or not source.text:
            return
        if source.text.startswith("="):
            raise SchPaintRenderError(
                "render", "unsupported_direct_symbol_field_display"
            )
        display_turn = _readable_orientation(
            int(source.orientation), text.labels.display_strings_as_rotated
        )
        key = text._key(source.font_id, display_turn * 90)
        _preview(text, key)
        emit_sheet_field(
            builder,
            source,
            text.labels,
            display_text=source.text,
            effective_color=int(source.color or 0),
            visible=True,
        )
    if key is not None and key in text.labels._transforms:
        text._first.setdefault(key, text.labels._transforms[key])


def _preview(text: SymbolTextPainter, key: _FontKey | None) -> None:
    if key is not None and key in text._first:
        text.labels._transforms[key] = text._first[key]


def _entry_display(source: AltiumSchSheetEntry) -> str:
    if (
        source.text_style == "Prefix"
        and (bus := _parse_bus_range(source.name)) is not None
    ):
        return bus.prefix
    return source.name


def _entry_context(
    source: AltiumSchSheetEntry, owner: AltiumSchSheetSymbol, prepared: SymbolSheets
) -> SheetEntryPaintContext:
    if source.harness_type:
        raise SchPaintRenderError("render", "unavailable_direct_symbol_entry_harness")
    # Detached Preferences defaults show direction without single-slash
    # negation. A stored harness string cannot establish the transient flag.
    return SheetEntryPaintContext(
        sheet_entry_contact_point(source, owner, prepared.admission),
        True,
        False,
        solid_brush(int(source.area_color)),
        native_stroke(0, int(source.color)),
        None,
        int(source.text_color),
        False,
        False,
    )
