"""Owned direct preparation and painting in the saved document frame."""

from __future__ import annotations

from ._errors import _record_preparation_diagnostic
from ._diagnostics import SchPaintDiagnostic

from collections.abc import Mapping
from dataclasses import dataclass, replace
from itertools import islice
import re
from types import MappingProxyType
from typing import Literal

from altium_monkey.altium_text_semantics import altium_name_key

from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey._altium_sch_component_project_state import _ParameterRenderOverride
from altium_monkey.altium_netlist_common import _evaluate_altium_expression
from altium_monkey._sch_source_projection import (
    _component_bound_field_slots,
    _logical_component_suffix_ids,
)
from altium_monkey.altium_record_sch__designator import AltiumSchDesignator
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__ieee_symbol import AltiumSchIeeeSymbol
from altium_monkey.altium_record_sch__arc import AltiumSchArc
from altium_monkey.altium_record_sch__bezier import AltiumSchBezier
from altium_monkey.altium_record_sch__piechart import AltiumSchPieChart
from altium_monkey.altium_record_sch__ellipse import AltiumSchEllipse
from altium_monkey.altium_record_sch__elliptical_arc import AltiumSchEllipticalArc
from altium_monkey.altium_record_sch__line import AltiumSchLine
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_record_sch__image import AltiumSchImage
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_record_sch__polyline import AltiumSchPolyline
from altium_monkey.altium_record_sch__polygon import AltiumSchPolygon
from altium_monkey.altium_record_sch__rectangle import AltiumSchRectangle
from altium_monkey.altium_record_sch__rounded_rectangle import AltiumSchRoundedRectangle
from altium_monkey.altium_record_sch__text_frame import AltiumSchTextFrame
from altium_monkey.altium_record_types import SchPrimitive, SchRecordType
from altium_monkey._sch_paint_source_context import _PaintSourceContext
from altium_monkey.altium_schdoc import AltiumSchDoc
from altium_monkey.altium_sch_enums import Rotation90

from . import generated as dto
from ._errors import SchPaintError, SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_component_fields import (
    PreparedField,
    _prepared_field,
    emit_owned_field,
    prepare_owned_field,
    prepare_owned_project_field,
    prepare_owned_public_field,
)
from ._producer_connections import (
    EditorConnections,
    QualifiedEditorContacts,
)
from ._producer_label import LabelPainter
from ._producer_images import ImagePainter
from ._producer_arc_native import arc_has_items, emit_arc
from ._producer_line_native import emit_line
from ._producer_polygon_native import emit_polygon
from ._producer_elliptical_arc_native import (
    elliptical_arc_has_items,
    emit_elliptical_arc,
)
from ._producer_pin import compilation_masked_color as _masked_blend
from ._producer_placed_pin import PreparedPlacedPin, emit_placed_pin, prepare_placed_pin
from ._producer_bezier import emit_bezier
from ._producer_pie_native import emit_pie
from ._producer_shapes import emit_document_shape
from ._producer_shape_native import emit_native_shape
from ._producer_sheet import _native_point_storage, _project
from altium_monkey._altium_sch_component_overlay import (
    _component_overlay_draw_calls,
    _component_primitive_context,
)
from ._producer_textframe import (
    _formula_tokens,
    _identifier,
    emit_textframe,
    textframe_display_text,
)
from ._producer_ieee import emit_ieee, prepare_ieee
from ._producer_polyline_native import emit_polyline
from ._producer_polygon_native import polygon_has_items
from ._view import SchPaintView
from ._producer_wires import (
    EffectiveJunctionColors,
    EffectiveJunctionSettings,
    emit_junction_points,
    native_stroke,
)

# Altium's painter surface colour defaults to its sheet area colour. Only
# the SchLib painter substitutes its workspace area into that surface color.
_DOCUMENT_PIN_SURFACE_COLOR = 0xFFFCF8

_NON_CONTACT_RECORDS = frozenset(
    (
        SchRecordType.HEADER,
        SchRecordType.COMPONENT,
        SchRecordType.LABEL,
        SchRecordType.BEZIER,
        SchRecordType.POLYLINE,
        SchRecordType.POLYGON,
        SchRecordType.ELLIPSE,
        SchRecordType.PIECHART,
        SchRecordType.ROUND_RECTANGLE,
        SchRecordType.ELLIPTICAL_ARC,
        SchRecordType.ARC,
        SchRecordType.LINE,
        SchRecordType.RECTANGLE,
        SchRecordType.TEXT_FRAME,
        SchRecordType.IMAGE,
        SchRecordType.SHEET,
        SchRecordType.DESIGNATOR,
        SchRecordType.TEMPLATE,
        SchRecordType.PARAMETER,
        SchRecordType.IMPLEMENTATION_LIST,
        SchRecordType.IMPLEMENTATION,
        SchRecordType.MAP_DEFINER_LIST,
        SchRecordType.MAP_DEFINER,
        SchRecordType.IMPL_PARAMS,
    )
)


@dataclass(frozen=True, slots=True)
class QualifiedDocumentContacts:
    """Prepared admitted pins, retaining their actual source inventory."""

    admission: _SourceAdmission
    pins: Mapping[int, PreparedPlacedPin]
    editor_contacts: QualifiedEditorContacts | None = None
    connections: EditorConnections | None = None


@dataclass(frozen=True, slots=True)
class PreparedOwnedShape:
    """An actual admitted ordinary shape in its own document frame."""

    source: (
        AltiumSchPolyline
        | AltiumSchArc
        | AltiumSchRectangle
        | AltiumSchRoundedRectangle
        | AltiumSchLine
        | AltiumSchEllipticalArc
        | AltiumSchLabel
        | AltiumSchPolygon
        | AltiumSchEllipse
        | AltiumSchImage
        | AltiumSchTextFrame
        | AltiumSchIeeeSymbol
        | AltiumSchPieChart
        | AltiumSchBezier
    )
    display_text: str | None = None


type PreparedItem = PreparedField | PreparedPlacedPin | PreparedOwnedShape


@dataclass(frozen=True, slots=True)
class PreparedComponent:
    """An actual owner and its ordered emitting child facts."""

    source: AltiumSchComponent
    items: tuple[PreparedItem, ...]
    area_color: int
    context: _PaintSourceContext | None = None
    editor_contacts: QualifiedEditorContacts | None = None
    connections: EditorConnections | None = None

    @property
    def painted_source_ids(self) -> frozenset[int]:
        """Return identities for the full admission's portable source links."""
        return frozenset((id(self.source), *(id(item.source) for item in self.items)))


def prepare_owned_component(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
    *,
    contacts: QualifiedDocumentContacts | None = None,
) -> PreparedComponent:
    """Prepare actual owned fields, qualified pins and ordinary body shapes."""
    _require_plain_component(component, document_context)
    return _prepare_component(component, admission, document_context, contacts)


def prepare_owned_project_component(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
    *,
    contacts: QualifiedDocumentContacts | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> PreparedComponent:
    """Prepare actual compiled display state without changing its sources."""
    _require_component_source(component)
    _require_project_context(
        component, document_context, _svg_diagnostics=_svg_diagnostics
    )
    return _prepare_component(
        component,
        admission,
        document_context,
        contacts,
        project_display=True,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )


def prepare_owned_public_component(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
    *,
    contacts: QualifiedDocumentContacts | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> PreparedComponent:
    """Prepare ordinary public display with actual source and contact facts."""
    _require_component_source(component)
    _require_public_context(document_context)
    return _prepare_component(
        component,
        admission,
        document_context,
        contacts,
        ordinary_display=True,
        _svg_diagnostics=_svg_diagnostics,
        _svg_context=_svg_context,
        _diagnosed_source_ids=_diagnosed_source_ids,
    )


def _prepare_component(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
    contacts: QualifiedDocumentContacts | None,
    *,
    project_display: bool = False,
    ordinary_display: bool = False,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> PreparedComponent:
    context = _owned_parameter_context(component, admission, document_context)
    items: list[PreparedItem] = []
    suffix = _component_part_suffix(component, admission, context)
    # Altium's component drawing filters current-part primitives,
    # binds actual field slots, then applies SortDrawList before child painting.
    for kind, source in component._ordered_geometry_children(
        source_admission=admission
    ):
        try:
            item = _prepare_component_item(
                kind,
                source,
                context,
                admission,
                contacts,
                part_suffix=suffix,
                project_display=project_display,
                ordinary_display=ordinary_display,
                document_context=document_context,
            )
        except SchPaintError as error:
            document_context._formulas_too_deep.clear()
            if _svg_diagnostics is None:
                raise
            if isinstance(error, SchPaintRenderError):
                stored = _stored_formula_field(error, source)
                if stored is not None:
                    # A formula neither language evaluates yet is drawn as its
                    # stored text and reported until Altium's result is captured.
                    _svg_diagnostics.append(
                        SchPaintDiagnostic(
                            _stored_formula_severity(component, source),
                            "formula_unevaluated",
                            stored.text,
                            _source_object=source,
                        )
                    )
                    items.append(stored)
                    continue
                stored_shape = _stored_formula_shape(error, source)
                if stored_shape is not None:
                    _svg_diagnostics.append(
                        SchPaintDiagnostic(
                            "warning",
                            "formula_unevaluated",
                            stored_shape.display_text,
                            _source_object=source,
                        )
                    )
                    items.append(stored_shape)
                    continue
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                source,
                owner=component,
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
        _report_formulas_too_deep(document_context, _svg_diagnostics)
        if (
            isinstance(item, PreparedPlacedPin)
            and item.warnings
            and _svg_diagnostics is not None
        ):
            for warning_code in item.warnings:
                _svg_diagnostics.append(
                    SchPaintDiagnostic(
                        "warning",
                        warning_code,
                        _source_object=item.source,
                    )
                )
        if (
            isinstance(item, PreparedField)
            and isinstance(source, AltiumSchParameter)
            and not isinstance(source, AltiumSchDesignator)
            and item.text == source.text
            and _stored_formula_severity(component, source) == "info"
            and _svg_diagnostics is not None
        ):
            # Drawn as its stored text, as Altium draws an empty "=Name".
            _svg_diagnostics.append(
                SchPaintDiagnostic(
                    "info", "formula_unevaluated", item.text, _source_object=source
                )
            )
        if (
            isinstance(item, PreparedField)
            and isinstance(item.source, AltiumSchDesignator)
            and not project_display
            and not ordinary_display
        ):
            item = replace(item, text=item.text + suffix)
        if item is not None:
            items.append(item)
    implicit_comment = _prepare_implicit_comment(component, admission, context)
    if implicit_comment is not None:
        items.append(implicit_comment)
    _require_project_overlay_items(context, items)
    editor_contacts, connections = _retained_editor_contacts(contacts)
    return PreparedComponent(
        component,
        tuple(items),
        document_context.sheet_area_color,
        context,
        editor_contacts=editor_contacts,
        connections=connections,
    )


def _prepare_implicit_comment(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    context: _PaintSourceContext,
) -> PreparedField | None:
    # Altium's comment-for-load setter replaces the native constructor slot, even when
    # hidden.
    fields = _component_bound_field_slots(
        admission.children_with_legacy(component, component.children)
    )
    # A loaded Designator binds all native field slots, even when hidden.
    if "comment" in fields or "designator" not in fields:
        return None
    source = AltiumSchParameter()
    source.name = "Comment"
    source.parent = component
    source.unique_id = None
    source.font_id = context._managed_horizontal_system_font_id()
    if source.font_id == 0:
        raise SchPaintRenderError("render", "missing_direct_horizontal_system_font")
    return prepare_owned_field(source, context)


def _prepare_component_item(
    kind: str,
    source: object,
    context: _PaintSourceContext,
    admission: _SourceAdmission,
    contacts: QualifiedDocumentContacts | None,
    *,
    part_suffix: str,
    project_display: bool,
    ordinary_display: bool,
    document_context: _PaintSourceContext | None = None,
) -> PreparedItem | None:
    if ordinary_display and type(source) is AltiumSchLabel:
        assert isinstance(source, AltiumSchLabel)
        if source.text.startswith("="):
            assert document_context is not None
            return _prepare_public_owned_label(source, admission, document_context)
    if (
        project_display
        and type(source) is AltiumSchLabel
        and source.text.startswith("=")
        and document_context is not None
    ):
        from ._producer_component_fields import project_formula_display

        evaluated = project_formula_display(source, source.text, document_context)
        if evaluated is not None:
            return PreparedOwnedShape(source, evaluated)
    if kind == "param" and isinstance(source, AltiumSchParameter):
        if source.is_hidden:
            # ShowHiddenFields selects hidden fields, but their painter draws
            # nothing (as Altium's capture of such a component shows).
            return None
        if ordinary_display:
            return prepare_owned_public_field(
                source,
                context,
                part_suffix=part_suffix,
                document_context=document_context,
            )
        if project_display:
            return prepare_owned_project_field(
                source,
                context,
                part_suffix=part_suffix,
                document_context=document_context,
            )
    return _prepare_owned_item(kind, source, context, admission, contacts)


def _prepare_public_owned_label(
    source: AltiumSchLabel,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
) -> PreparedOwnedShape:
    if not document_context.options.substitute_parameters:
        return PreparedOwnedShape(source, source.text)
    context, owner_values = _public_owned_label_context(
        source, admission, document_context
    )
    operands = _qualified_public_owned_label_operands(source, context, owner_values)
    text = _evaluate_altium_expression(source.text[1:], operands)
    return PreparedOwnedShape(source, text or source.text)


def _public_owned_label_context(
    source: AltiumSchLabel,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
) -> tuple[_PaintSourceContext, dict[str, str]]:
    context = document_context.copy()
    context.parameters = {
        key.lower(): value for key, value in document_context.parameters.items()
    }
    owners: list[object] = []
    owner_values: dict[str, str] = {}
    owner = admission.parent(source)
    while owner is not None:
        owners.append(owner)
        owner = admission.parent(owner)
    for owner in reversed(owners):
        owner_values.update(
            (child.name.lower(), child.text)
            for child in admission.children(owner, ())
            if type(child) is AltiumSchParameter
        )
    context.parameters.update(owner_values)
    return context, owner_values


def _qualified_public_owned_label_operands(
    source: AltiumSchLabel,
    context: _PaintSourceContext,
    owner_values: Mapping[str, str],
) -> dict[str, str]:
    # Only the existing simple string-concatenation grammar is qualified here.
    # Unknown providers cannot silently disappear in the permissive evaluator.
    operand = r"(?:'[^']*'|[^\W\d]\w*)"
    expression = source.text[1:].strip()
    if re.fullmatch(rf"{operand}(?:\s*\+\s*{operand})*", expression) is None:
        raise SchPaintRenderError("render", "unsupported_direct_label_display")
    values: dict[str, str] = {}
    for token in re.findall(operand, expression):
        if token.startswith("'"):
            continue
        if not _identifier(token):
            raise SchPaintRenderError("render", "unsupported_direct_label_display")
        if token.casefold() == "currentfootprint":
            raise SchPaintRenderError("render", "unsupported_direct_label_footprint")
        values[token.lower()] = _public_owned_label_operand(
            token, context, owner_values
        )
    return values


def _public_owned_label_operand(
    token: str,
    context: _PaintSourceContext,
    owner_values: Mapping[str, str],
) -> str:
    key = token.lower()
    value = (
        owner_values[key]
        if key in owner_values
        else context.substitute_parameters(f"={token}")
    )
    if not value.startswith("="):
        return value
    # An explicitly supplied alias/provider remains outside this finite
    # evaluator. Only a truly absent ordinary identifier resolves to empty.
    if (
        value != f"={token}"
        or key in context.parameters
        or key in {name.lower() for name in context.project_parameters}
        or key in {"value", "pi", "e", "currentfootprint", "calculateformula"}
    ):
        raise SchPaintRenderError("render", "unsupported_direct_label_display")
    return ""


def _retained_editor_contacts(
    contacts: QualifiedDocumentContacts | None,
) -> tuple[QualifiedEditorContacts | None, EditorConnections | None]:
    if contacts is None:
        return None, None
    return contacts.editor_contacts, contacts.connections


def _component_part_suffix(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    context: _PaintSourceContext,
) -> str:
    # Altium's implemented sub-part scan reads first-level members in
    # the actual display mode, independently of current-part paint selection.
    suffix_ids = _logical_component_suffix_ids(
        admission.children(component, component.children), (component,)
    )
    return AltiumSchDoc._managed_component_part_suffix(
        component, context, show_multipart_suffix=id(component) in suffix_ids
    )


def emit_owned_component(
    builder: SceneBuilder,
    component: PreparedComponent,
    labels: LabelPainter,
    links: Mapping[int, dto.SourceLink | None],
    *,
    images: ImagePainter,
    view: SchPaintView | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    effective_colors: Mapping[int, int] | None = None,
) -> Mapping[int, str]:
    """Emit the owner and actual children in document font-cache order."""
    if view is None and any(
        isinstance(item, PreparedPlacedPin) for item in component.items
    ):
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_view")
    _require_component_junction_context(component, junction_settings)
    occurrences = {
        id(component.source): builder.begin("source", links.get(id(component.source)))
    }
    _emit_component_junctions(builder, component, junction_settings, junction_colors)
    for item in component.items:
        occurrence = builder.begin("source", links.get(id(item.source)))
        # The native default field has no source-row witness or portable link.
        if id(item.source) in links:
            occurrences[id(item.source)] = occurrence
        _emit_owned_item(
            builder,
            item,
            component.area_color,
            labels,
            view,
            component.context,
            images,
            component.connections,
            junction_settings,
            junction_colors,
            None if effective_colors is None else effective_colors.get(id(item.source)),
        )
        if isinstance(item, PreparedField):
            _emit_component_field_junctions(
                builder, item.source, component, junction_settings, junction_colors
            )
        builder.end()
    _emit_component_overlay(builder, component)
    builder.end()
    return MappingProxyType(occurrences)


def _emit_component_field_junctions(
    builder: SceneBuilder,
    source: AltiumSchParameter,
    component: PreparedComponent,
    settings: EffectiveJunctionSettings | None,
    colors: EffectiveJunctionColors | None,
) -> None:
    editor, connections = component.editor_contacts, component.connections
    if editor is None or connections is None:
        return
    parents = editor.admission.parent_by_source_id
    if parents is None:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_admission")
    if id(source) not in parents:
        # Constructor fields without a source row retain their existing path.
        return
    if parents[id(source)] is not component.source:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_admission")
    # ComplexText's actual body precedes its own automatic-junction suffix;
    # MarkManualParameters=false does not suppress this separate array query.
    emit_junction_points(
        builder,
        islice(editor.hotspot_points(source), 16_000),
        connections,
        junction_settings=settings,
        junction_colors=colors,
    )


def _require_component_junction_context(
    component: PreparedComponent, settings: EffectiveJunctionSettings | None
) -> None:
    editor, connections = component.editor_contacts, component.connections
    if editor is None and connections is None:
        return
    if (
        editor is None
        or connections is None
        or component.context is None
        or editor.admission is not component.context._source_admission
        or connections._contacts is not editor
    ):
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_admission")
    if settings is None:
        raise SchPaintRenderError("render", "missing_junction_settings_context")


def _emit_component_junctions(
    builder: SceneBuilder,
    component: PreparedComponent,
    settings: EffectiveJunctionSettings | None,
    colors: EffectiveJunctionColors | None,
) -> None:
    if component.editor_contacts is None or component.connections is None:
        return
    # Native owner Items export before Groups, even though Altium's group drawing
    # computes junctions after InternalDraw prepares the selected child groups.
    emit_junction_points(
        builder,
        islice(component.editor_contacts.hotspot_points(component.source), 16_000),
        component.connections,
        junction_settings=settings,
        junction_colors=colors,
    )


def qualify_document_contacts(
    admission: _SourceAdmission, context: _PaintSourceContext
) -> QualifiedDocumentContacts:
    """Prove the full admitted inventory has only distinct ordinary pin tips."""
    _require_plain_context(context)
    _require_document_contact_context(context)
    if not admission.source_objects or admission.parent_by_source_id is None:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_admission")
    pins: dict[int, PreparedPlacedPin] = {}
    tips: set[tuple[int, int]] = set()
    for source in admission.admitted(admission.source_objects):
        _require_noncontact_source(source, admission)
        if isinstance(source, AltiumSchComponent):
            _collect_owned_contacts(source, admission, pins, tips)
    return QualifiedDocumentContacts(admission, MappingProxyType(pins))


def qualify_editor_component_contacts(
    admission: _SourceAdmission,
    editor: QualifiedEditorContacts,
    connections: EditorConnections,
) -> QualifiedDocumentContacts:
    """Retain real mixed-sheet contacts for the native junction suffix."""
    if editor.admission is not admission or connections._contacts is not editor:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_admission")
    pins: dict[int, PreparedPlacedPin] = {}
    for owner in admission.admitted(admission.source_objects):
        if type(owner) is AltiumSchComponent:
            _collect_editor_component_pins(owner, admission, editor, pins)
    return QualifiedDocumentContacts(
        admission, MappingProxyType(pins), editor, connections
    )


def _stored_formula_severity(
    owner: AltiumSchComponent, source: object
) -> Literal["info", "warning"]:
    """Info when Altium draws the same stored text, otherwise warning.

    A single "=Name" whose owner parameter of that name is empty is drawn as
    its stored text: Altium's default preferences set
    ReplaceEmptyValueWithName, and an Altium capture of "=Value" with an
    empty Value parameter shows it. A name with
    no owner parameter may resolve elsewhere, so it stays a warning.
    """
    text = getattr(source, "text", "")
    name = text[1:].strip()
    if not text.startswith("=") or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return "warning"
    owned = {
        altium_name_key(child.name): child.text
        for child in owner.children
        if isinstance(child, AltiumSchParameter) and child is not source
    }
    return "info" if owned.get(altium_name_key(name)) == "" else "warning"


def _report_formulas_too_deep(
    context: _PaintSourceContext, diagnostics: list[SchPaintDiagnostic] | None
) -> None:
    """Report fields drawn as their own text past the formula nesting depth
    (_sch_formula_evaluator.NESTING_LIMIT), a rule Altium has no capture of."""
    if diagnostics is not None:
        for source in context._formulas_too_deep:
            diagnostics.append(
                SchPaintDiagnostic(
                    "warning", "formula_depth_exceeded", _source_object=source
                )
            )
    context._formulas_too_deep.clear()


def _stored_formula_field(
    error: SchPaintRenderError, source: object
) -> PreparedField | None:
    """The stored text of a visible field whose formula is not evaluated."""
    if (
        error.reason != "unsupported_direct_component_field_display"
        or not isinstance(source, AltiumSchParameter)
        or source.is_hidden
    ):
        return None
    return _prepared_field(source, source.text, allow_unresolved=True)


def _stored_formula_shape(
    error: SchPaintRenderError, source: object
) -> PreparedOwnedShape | None:
    """The stored text of a component Label or TextFrame whose formula is not evaluated."""
    if isinstance(source, AltiumSchLabel) and error.reason in (
        "unsupported_direct_label_display",
        "unsupported_direct_label_footprint",
    ):
        return PreparedOwnedShape(source, source.text) if source.text else None
    if isinstance(source, AltiumSchTextFrame) and error.reason in (
        "unsupported_direct_textframe_formula",
        "unsupported_direct_textframe_recursion",
    ):
        return PreparedOwnedShape(
            source, AltiumSchTextFrame._restore_managed_line_endings(source.text)
        )
    return None


def _collect_editor_component_pins(
    owner: AltiumSchComponent,
    admission: _SourceAdmission,
    editor: QualifiedEditorContacts,
    pins: dict[int, PreparedPlacedPin],
) -> None:
    # Altium's model part builder leaves out a pin outside the current part (for
    # example OwnerPartId=-1) while the painter still draws it, so a drawn pin
    # may have no model contact. It is kept for drawing and adds no contact.
    del editor
    for kind, source in owner._ordered_geometry_children(source_admission=admission):
        if kind != "pin" or not isinstance(source, AltiumSchPin):
            continue
        try:
            pins[id(source)] = prepare_placed_pin(source, owner, admission)
        except SchPaintError:
            # The pin adds no contact; its painter reports it when it is drawn.
            continue


def _require_document_contact_context(context: _PaintSourceContext) -> None:
    if any(
        (
            context.connection_points,
            context.explicit_junction_points,
            context.harness_junction_points,
            context.harness_port_colors,
            context.harness_sheet_entry_colors,
            context.deferred_junctions,
            context.placement_x,
            context.placement_y,
            context.rotation,
            context.mirror,
            context.offset_x,
            context.offset_y,
            context.schlib_mode,
            context.scale != 1.0,
            context.stroke_scale not in (None, 1.0),
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_context")


def _require_noncontact_source(source: object, admission: _SourceAdmission) -> None:
    if isinstance(source, AltiumSchPin):
        if (
            type(source) is not AltiumSchPin
            or type(admission.parent(source)) is not AltiumSchComponent
        ):
            raise SchPaintRenderError(
                "render", "unsupported_direct_placed_pin_admission"
            )
        return
    # HotSpotsFinder and managed connection analysis give electrical sources
    # distinct roles. This closed ordinary inventory rejects those roles and
    # unknown records, rather than interpreting missing connections as empty.
    if (
        not isinstance(source, SchPrimitive)
        or source.record_type not in _NON_CONTACT_RECORDS
    ):
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_contacts")


def _collect_owned_contacts(
    owner: AltiumSchComponent,
    admission: _SourceAdmission,
    pins: dict[int, PreparedPlacedPin],
    tips: set[tuple[int, int]],
) -> None:
    for kind, source in owner._ordered_geometry_children(source_admission=admission):
        if kind != "pin" or not isinstance(source, AltiumSchPin):
            continue
        pin = prepare_placed_pin(source, owner, admission)
        # No connected-pin junction/error policy is claimed by this ordinary
        # path. Count actual pin contacts even without any wire segments.
        if pin.end in tips:
            raise SchPaintRenderError(
                "render", "unsupported_direct_placed_pin_contacts"
            )
        tips.add(pin.end)
        pins[id(source)] = pin


def _prepare_owned_item(
    kind: str,
    source: object,
    context: _PaintSourceContext,
    admission: _SourceAdmission,
    contacts: QualifiedDocumentContacts | None,
) -> PreparedItem | None:
    if kind == "param" and isinstance(source, AltiumSchParameter):
        return None if source.is_hidden else prepare_owned_field(source, context)
    if kind == "pin" and isinstance(source, AltiumSchPin):
        if contacts is None or contacts.admission is not admission:
            raise SchPaintRenderError(
                "render", "unsupported_direct_placed_pin_contacts"
            )
        pin = contacts.pins.get(id(source))
        if pin is None or pin.source is not source:
            raise SchPaintRenderError(
                "render", "unsupported_direct_placed_pin_contacts"
            )
        return pin
    return _prepare_owned_shape(source)


def _prepare_owned_shape(source: object) -> PreparedOwnedShape | None:
    if _is_managed_body_noop(source):
        return None
    if type(source) in (AltiumSchRectangle, AltiumSchRoundedRectangle):
        assert isinstance(source, (AltiumSchRectangle, AltiumSchRoundedRectangle))
        return PreparedOwnedShape(source)
    if type(source) is AltiumSchArc:
        assert isinstance(source, AltiumSchArc)
        return PreparedOwnedShape(source) if arc_has_items(source) else None
    if type(source) is AltiumSchPolyline:
        assert isinstance(source, AltiumSchPolyline)
        return PreparedOwnedShape(source) if len(source.vertices) >= 2 else None
    return _prepare_additional_owned_shape(source)


def _prepare_additional_owned_shape(source: object) -> PreparedOwnedShape | None:
    """Admit further native document shapes without altering their realization."""
    if type(source) is AltiumSchLabel:
        assert isinstance(source, AltiumSchLabel)
        if source.text.startswith("="):
            raise SchPaintRenderError("render", "unsupported_direct_label_display")
        # Altium's geometry group drawing omits a source boundary with no drawing items.
        return PreparedOwnedShape(source) if source.text else None
    if type(source) is AltiumSchLine:
        assert isinstance(source, AltiumSchLine)
        return PreparedOwnedShape(source)
    if type(source) is AltiumSchEllipticalArc:
        assert isinstance(source, AltiumSchEllipticalArc)
        return PreparedOwnedShape(source) if elliptical_arc_has_items(source) else None
    return _prepare_area_owned_shape(source)


def _prepare_area_owned_shape(source: object) -> PreparedOwnedShape | None:
    """Admit existing native area shapes without changing their frame."""
    if type(source) is AltiumSchPolygon:
        assert isinstance(source, AltiumSchPolygon)
        return PreparedOwnedShape(source) if polygon_has_items(source) else None
    if type(source) is AltiumSchEllipse:
        assert isinstance(source, AltiumSchEllipse)
        return PreparedOwnedShape(source)
    if type(source) is AltiumSchImage:
        assert isinstance(source, AltiumSchImage)
        return PreparedOwnedShape(source)
    if type(source) is AltiumSchTextFrame:
        assert isinstance(source, AltiumSchTextFrame)
        return _prepare_owned_textframe(source)
    if type(source) in (AltiumSchPieChart, AltiumSchBezier):
        # A component draws every child primitive through its own leaf, as the
        # document does (Altium's geometry group drawing).
        return PreparedOwnedShape(source)
    return _prepare_ieee_owned_shape(source)


def _prepare_ieee_owned_shape(source: object) -> PreparedOwnedShape:
    if type(source) is not AltiumSchIeeeSymbol:
        raise SchPaintRenderError("render", "unsupported_direct_component_item")
    assert isinstance(source, AltiumSchIeeeSymbol)
    prepare_ieee(source, surface_color=_DOCUMENT_PIN_SURFACE_COLOR)
    return PreparedOwnedShape(source)


def _prepare_owned_textframe(source: AltiumSchTextFrame) -> PreparedOwnedShape:
    # Component frames share the existing native leaf, while provider/formula
    # display remains outside this literal source admission.
    text = AltiumSchTextFrame._restore_managed_line_endings(source.text)
    if any(_formula_tokens(text)):
        raise SchPaintRenderError("render", "unsupported_direct_textframe_formula")
    return PreparedOwnedShape(source)


def _emit_owned_item(
    builder: SceneBuilder,
    item: PreparedItem,
    area_color: int,
    labels: LabelPainter,
    view: SchPaintView | None,
    context: _PaintSourceContext | None,
    images: ImagePainter,
    connections: EditorConnections | None,
    junction_settings: EffectiveJunctionSettings | None,
    junction_colors: EffectiveJunctionColors | None,
    effective_color: int | None = None,
) -> None:
    is_masked = effective_color is not None
    effective_area_color = _component_area_color(context, effective_color)
    effective_color = _component_item_color(
        context, effective_color, pin=isinstance(item, PreparedPlacedPin)
    )
    if isinstance(item, PreparedField):
        emit_owned_field(
            builder,
            item if effective_color is None else replace(item, color=effective_color),
            labels,
        )
    elif isinstance(item, PreparedPlacedPin):
        assert view is not None
        emit_placed_pin(
            builder,
            item,
            view=view,
            area_color=area_color,
            labels=labels,
            context=context,
            surface_color=_DOCUMENT_PIN_SURFACE_COLOR,
            connections=connections,
            junction_settings=junction_settings,
            junction_colors=junction_colors,
            effective_color=effective_color,
        )
    elif isinstance(item.source, (AltiumSchLabel, AltiumSchTextFrame)):
        _emit_owned_text(
            builder,
            item.source,
            labels,
            display_text=item.display_text,
            effective_color=effective_color,
            effective_area_color=effective_area_color,
            is_masked=is_masked,
        )
    elif isinstance(item.source, AltiumSchImage):
        images.image(builder, item.source, effective_border_color=effective_color)
    else:
        _emit_owned_graphic(builder, item.source, effective_color, effective_area_color)


def _emit_owned_graphic(
    builder: SceneBuilder,
    source: (
        AltiumSchPolyline
        | AltiumSchArc
        | AltiumSchRectangle
        | AltiumSchRoundedRectangle
        | AltiumSchLine
        | AltiumSchEllipticalArc
        | AltiumSchPolygon
        | AltiumSchEllipse
        | AltiumSchIeeeSymbol
        | AltiumSchPieChart
        | AltiumSchBezier
    ),
    effective_color: int | None,
    effective_area_color: int | None,
) -> None:
    if isinstance(source, AltiumSchIeeeSymbol):
        emit_ieee(
            builder,
            prepare_ieee(
                source,
                surface_color=_DOCUMENT_PIN_SURFACE_COLOR,
                effective_color=effective_color,
            ),
        )
    elif effective_color is None and effective_area_color is None:
        emit_document_shape(builder, source)
    else:
        _emit_colored_graphic(builder, source, effective_color, effective_area_color)


def _emit_colored_graphic(
    builder: SceneBuilder,
    source: (
        AltiumSchPolyline
        | AltiumSchArc
        | AltiumSchRectangle
        | AltiumSchRoundedRectangle
        | AltiumSchLine
        | AltiumSchEllipticalArc
        | AltiumSchPolygon
        | AltiumSchEllipse
        | AltiumSchPieChart
        | AltiumSchBezier
    ),
    line: int | None,
    area: int | None,
) -> None:
    if isinstance(
        source, (AltiumSchRectangle, AltiumSchRoundedRectangle, AltiumSchEllipse)
    ):
        emit_native_shape(
            builder, source, effective_color=line, effective_area_color=area
        )
    elif isinstance(source, AltiumSchLine):
        emit_line(builder, source, effective_color=line)
    elif type(source) is AltiumSchArc:
        emit_arc(builder, source, effective_color=line)
    elif isinstance(source, AltiumSchEllipticalArc):
        emit_elliptical_arc(builder, source, effective_color=line)
    elif isinstance(source, AltiumSchPolygon):
        emit_polygon(builder, source, effective_color=line, effective_area_color=area)
    elif isinstance(source, AltiumSchPolyline):
        emit_polyline(builder, source, effective_color=line)
    elif isinstance(source, AltiumSchPieChart):
        emit_pie(builder, source, effective_color=line, effective_area_color=area)
    elif isinstance(source, AltiumSchBezier):
        emit_bezier(builder, source, effective_color=line)
    else:
        raise SchPaintRenderError("render", "unsupported_direct_component_color_item")


def _emit_owned_text(
    builder: SceneBuilder,
    source: AltiumSchLabel | AltiumSchTextFrame,
    labels: LabelPainter,
    *,
    display_text: str | None = None,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
    is_masked: bool = False,
) -> None:
    if isinstance(source, AltiumSchTextFrame):
        effective_text_color = (
            _masked_blend(effective_area_color)
            if is_masked and effective_area_color is not None
            else effective_color
        )
        emit_textframe(
            builder,
            source,
            labels,
            display_text=textframe_display_text(source, {})
            if display_text is None
            else display_text,
            effective_color=effective_color,
            effective_area_color=effective_area_color,
            effective_text_color=effective_text_color,
        )
    elif source.text:
        labels.label(
            builder, source, display_text=display_text, effective_color=effective_color
        )


def _is_managed_body_noop(source: object) -> bool:
    if type(source) not in (AltiumSchEllipse, AltiumSchEllipticalArc):
        return False
    assert isinstance(source, (AltiumSchEllipse, AltiumSchEllipticalArc))
    # Altium's ellipse drawing's zero-axis guard and the positive width/
    # height gate in Altium's arc drawing both suppress this branch.
    return source.radius_mils == 0 or source.secondary_radius_mils == 0


def _owned_parameter_context(
    component: AltiumSchComponent,
    admission: _SourceAdmission,
    document_context: _PaintSourceContext,
) -> _PaintSourceContext:
    parameters = AltiumSchDoc._component_render_parameters(component, admission)
    # Altium's object parameter provider collects hidden metadata
    # through the actual owner container. Visibility only governs its own paint.
    owner_values = {
        parameter.name.lower(): parameter.text
        for parameter in parameters
        if type(parameter) is AltiumSchParameter and not parameter.is_image_parameter
    }
    context = document_context.copy()
    context.parameters = {
        key.lower(): value for key, value in document_context.parameters.items()
    } | owner_values
    # FillObjectParameters' owner level shadows document/project values even
    # when empty or a formula. Do not apply the sheet's empty-value fallback
    # to those actual owner bindings; unsupported aliases are diagnosed later.
    context.project_parameters = {
        key: value
        for key, value in document_context.project_parameters.items()
        if key.lower() not in owner_values
    }
    context._source_admission = admission
    context._paint_ir_staging = True
    if component.override_colors or context._component_overlay_capture is not None:
        context = _component_primitive_context(
            context, component, context._component_overlay_capture
        )
    return context


def _require_plain_component(
    component: AltiumSchComponent, context: _PaintSourceContext
) -> None:
    _require_component_source(component)
    _require_plain_context(context)


def _require_component_source(component: AltiumSchComponent) -> None:
    if type(component) is not AltiumSchComponent:
        raise SchPaintRenderError("render", "unsupported_direct_component")
    # Children are chosen by the current part and display mode in
    # _ordered_geometry_children; hidden fields draw nothing.
    if component.orientation not in tuple(Rotation90):
        raise SchPaintRenderError("render", "unsupported_direct_component_placement")


def _require_project_context(
    component: AltiumSchComponent,
    context: _PaintSourceContext,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> None:
    _require_document_contact_context(context)
    _require_project_overlay(component, context, _svg_diagnostics=_svg_diagnostics)
    _require_project_parameter_overrides(component, context)
    if not context._compiled_project or any(
        (
            context.component_compile_masked is True,
            context.compile_mask_bounds,
            context.document_is_masked,
            context.document_is_dimmed,
            context._component_variant_capture is not None,
            context.area_color_override is not None,
            context.line_color_override is not None,
            context.pin_color_override is not None,
            False,
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_component_context")


def _require_project_parameter_overrides(
    component: AltiumSchComponent, context: _PaintSourceContext
) -> None:
    parameters = AltiumSchDoc._component_render_parameters(
        component, context._source_admission
    )
    actual = {id(source) for source in parameters if type(source) is AltiumSchParameter}
    for identity, override in context._parameter_render_overrides.items():
        if identity not in actual or type(override) is not _ParameterRenderOverride:
            raise SchPaintRenderError("render", "unsupported_direct_project_parameters")
        if (
            not isinstance(override.text, str)
            or type(override.use_variant_style) is not bool
            or type(override.apply_show_name) is not bool
        ):
            raise SchPaintRenderError("render", "unsupported_direct_project_parameters")


def _require_plain_context(context: _PaintSourceContext) -> None:
    if any(
        (
            context._compiled_project,
            context.component_compile_masked is True,
            context.compile_mask_bounds,
            context.document_is_masked,
            context.document_is_dimmed,
            context._component_overlay_capture is not None,
            context._component_variant_capture is not None,
            context.area_color_override is not None,
            context.line_color_override is not None,
            context.pin_color_override is not None,
            False,
            context.project_parameters,
            context._parameter_render_overrides,
            context.designator_text_overrides,
            context._designator_superscripts,
            context._designator_physical_texts,
            context._designator_superscript_logical,
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_component_context")


def _require_public_context(context: _PaintSourceContext) -> None:
    _require_document_contact_context(context)
    if any(
        (
            context._compiled_project,
            context.component_compile_masked is True,
            context.compile_mask_bounds,
            context.document_is_masked,
            context.document_is_dimmed,
            context._component_overlay_capture is not None,
            context._component_variant_capture is not None,
            context.area_color_override is not None,
            context.line_color_override is not None,
            context.pin_color_override is not None,
            False,
            context._parameter_render_overrides,
            context._designator_superscripts,
            context._designator_physical_texts,
            context._designator_superscript_logical,
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_component_context")


def _require_project_overlay(
    source: AltiumSchComponent,
    context: _PaintSourceContext,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> None:
    capture = context._component_overlay_capture
    if capture is None:
        return
    if (
        capture.source is not source
        or capture.missing
        or not capture.variant_option_present
        or capture.bounds is None
    ):
        raise SchPaintRenderError("render", "unsupported_direct_component_overlay")
    _require_overlay_color(capture.primitive_color)
    _require_overlay_color(capture.colors.cross)
    _require_overlay_limit(capture.max_operations)
    if capture.graphics not in (None, "none"):
        _component_overlay_draw_calls(
            capture.bounds, graphics="cross", max_calls=capture.max_operations - 2
        )
    if (
        capture.graphics not in ("cross", None, "none")
        or capture.use_text
        or capture.text is not None
    ):
        if _svg_diagnostics is None:
            raise SchPaintRenderError("render", "unsupported_direct_component_overlay")
        _svg_diagnostics.append(
            SchPaintDiagnostic(
                "warning",
                "component_variant_overlay_fallback",
                f"graphics={capture.graphics!r}, use_text={capture.use_text}",
                _source_object=source,
            )
        )


def _require_overlay_limit(limit: int) -> None:
    if type(limit) is not int or limit < 4:
        raise SchPaintRenderError("render", "unsupported_direct_component_overlay")


def _require_overlay_color(color: int | None) -> None:
    if type(color) is not int or not 0 <= color <= 0xFFFFFF:
        raise SchPaintRenderError("render", "unsupported_direct_component_overlay")


def _require_project_overlay_items(
    context: _PaintSourceContext, items: list[PreparedItem]
) -> None:
    if (
        context._component_overlay_capture is None
        and context.line_color_override is None
    ):
        return
    for item in items:
        if isinstance(item, (PreparedField, PreparedPlacedPin)):
            continue
        if type(item.source) in (
            AltiumSchLabel,
            AltiumSchTextFrame,
            AltiumSchImage,
            AltiumSchIeeeSymbol,
            AltiumSchEllipticalArc,
            AltiumSchPolyline,
            AltiumSchRectangle,
            AltiumSchRoundedRectangle,
            AltiumSchEllipse,
            AltiumSchLine,
            AltiumSchPolygon,
            AltiumSchArc,
            AltiumSchPieChart,
            AltiumSchBezier,
        ):
            continue
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_overlay_item"
        )


def _component_item_color(
    context: _PaintSourceContext | None,
    effective_color: int | None,
    *,
    pin: bool = False,
) -> int | None:
    if effective_color is not None or context is None:
        return effective_color
    return context.pin_color_override if pin else context.line_color_override


def _component_area_color(
    context: _PaintSourceContext | None, effective_color: int | None
) -> int | None:
    if effective_color is not None or context is None:
        return effective_color
    return context.area_color_override


def _emit_component_overlay(
    builder: SceneBuilder, component: PreparedComponent
) -> None:
    context = component.context
    if context is None or context._component_overlay_capture is None:
        return
    capture = context._component_overlay_capture
    if capture.graphics in (None, "none"):
        return
    assert capture.bounds is not None
    calls = _component_overlay_draw_calls(
        capture.bounds, graphics="cross", max_calls=capture.max_operations - 2
    )
    builder.begin("source")
    for call in calls:
        x1, y1, x2, y2 = call.coordinates
        builder.line(
            _project(_native_point_storage(x1, y1)),
            _project(_native_point_storage(x2, y2)),
            native_stroke(300_000, capture.colors.cross),
        )
    builder.end()
