"""Direct Paint IR construction for bounded ordinary SchLib source families."""

from __future__ import annotations

from ._errors import _record_preparation_diagnostic
from ._diagnostics import SchPaintDiagnostic

import math
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import cast

from altium_monkey.altium_font_manager import FontIDManager
from altium_monkey.altium_serializer import AltiumSerializer, Fields
from altium_monkey.altium_record_sch__arc import AltiumSchArc
from altium_monkey.altium_record_sch__ellipse import AltiumSchEllipse
from altium_monkey.altium_record_sch__elliptical_arc import AltiumSchEllipticalArc
from altium_monkey.altium_record_sch__ieee_symbol import AltiumSchIeeeSymbol
from altium_monkey.altium_record_sch__image import AltiumSchImage
from altium_monkey.altium_record_sch__line import AltiumSchLine
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_record_sch__parameter import (
    AltiumSchImageParameter,
    AltiumSchParameter,
)
from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_record_sch__polygon import AltiumSchPolygon
from altium_monkey.altium_record_sch__polyline import AltiumSchPolyline
from altium_monkey.altium_record_sch__rectangle import AltiumSchRectangle
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from altium_monkey._altium_record_sch__harness_layout import AltiumSchHarnessBundle
from altium_monkey.altium_record_types import LineStyle, LineWidth, SchRecordType
from altium_monkey.altium_sch_enums import IeeeSymbol
from altium_monkey._sch_paint_source_context import (
    LINE_WIDTH_MILS,
    SEMI_TRANSPARENT_ALPHA,
    _PaintSourceContext,
    _PaintSourceSettings,
)
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey._sch_source_projection import _component_bound_field_role
from altium_monkey.altium_schlib import AltiumSchLib
from altium_monkey.altium_sch_paint_order import _semantic_source_objects

from . import generated as dto
from ._errors import SchPaintRenderError
from ._model import SchPaintIR
from ._producer import SOURCE_ORIGIN_MIL, STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_image_parameter import (
    PreparedImageParameter,
    emit_image_parameter,
    prepare_image_parameter,
)
from ._producer_ieee import emit_ieee, prepare_ieee
from ._producer_images import ImagePainter
from ._producer_library_frame import standalone_library_image_context
from ._producer_pin import PinPainter, local_point, local_stroke, solid_brush
from ._producer_label import LabelPainter
from ._producer_symbol_text import (
    PreparedSymbolText,
    SymbolTextPainter,
    prepare_symbol_text,
    prepare_symbol_label,
)
from ._producer_symbol_sheets import (
    SymbolSheets,
    emit_symbol_owner,
    prepare_symbol_sheets,
    without_symbol_children,
)
from ._producer_shapes import (
    DocumentShapeSource,
    ShapeSource,
    emit_document_shape,
    emit_shape,
)
from ._producer_shape_native import emit_native_shape
from ._producer_arc_native import arc_has_items
from ._producer_elliptical_arc_native import elliptical_arc_has_items
from ._producer_polygon_native import emit_polygon, polygon_has_items
from ._source_identity import direct_source_links


_WIDTH_MIL = {
    LineWidth.SMALLEST: 0.0,
    LineWidth.SMALL: 1.0,
    LineWidth.MEDIUM: 3.0,
    LineWidth.LARGE: 5.0,
}
_DASH: dict[LineStyle, tuple[dto.DashStyle, tuple[float, ...]]] = {
    LineStyle.SOLID: ("solid", ()),
    LineStyle.DASHED: ("dash", (2.0, 2.0)),
    LineStyle.DOTTED: ("dot", (0.0, 2.0)),
    LineStyle.DASH_DOT: ("dash_dot", (2.0, 2.0, 0.0, 2.0)),
}
_NONPAINT_RECORDS = frozenset(
    {
        SchRecordType.IMPLEMENTATION_LIST,
        SchRecordType.IMPLEMENTATION,
        SchRecordType.MAP_DEFINER_LIST,
        SchRecordType.MAP_DEFINER,
        SchRecordType.IMPL_PARAMS,
    }
)
type _PaintSource = (
    AltiumSchRectangle
    | AltiumSchPin
    | ShapeSource
    | AltiumSchImage
    | AltiumSchImageParameter
    | AltiumSchIeeeSymbol
    | AltiumSchEllipse
    | AltiumSchPolyline
    | AltiumSchEllipticalArc
    | AltiumSchSheetSymbol
    | AltiumSchHarnessBundle
)
type _AuthoredSource = AltiumSchLine | AltiumSchRectangle | AltiumSchPolygon
type _TextSource = AltiumSchParameter | AltiumSchLabel


@dataclass(frozen=True, slots=True)
class DirectSymbolResult:
    """One scene with request-local occurrence lookup for its source objects."""

    document: SchPaintIR
    occurrence_by_source_id: Mapping[int, str]
    diagnostics: tuple[SchPaintDiagnostic, ...] = ()


def produce_symbol(
    library: AltiumSchLib,
    symbol_name: str,
    part_id: int | None = None,
    display_mode: int | None = None,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> DirectSymbolResult:
    """Construct supported ordinary sources without geometry staging."""
    if _svg_diagnostics is not None and _diagnosed_source_ids is None:
        _diagnosed_source_ids = set()
    symbol = library._find_symbol(symbol_name)
    sources, _, eligible, eligible_ids, parents, semantic = (
        library._symbol_render_source_state(
            symbol, part_id=part_id, display_mode=display_mode
        )
    )
    root_text, projected, copied = library._symbol_root_render_transfer(
        sources, parents, semantic
    )
    if root_text:
        selected_ids = eligible_ids | {id(source) for source in root_text}
        admission = _SourceAdmission.from_projection(
            sources,
            selected_ids,
            projected,
            unattached_ids=semantic.unattached_ids - copied,
        )
        # An edited Comment has forgotten its image model. The model's
        # descendants never transfer into the library editor's graphics pass.
        image_children = admission.descendant_ids_of_type(
            sources, AltiumSchImageParameter
        )
        selected = [
            source
            for source in sources
            if id(source) in selected_ids
            and id(source) not in image_children
            and admission.admits(source)
        ]
        return _parsed_symbol(
            library, sources, selected, projected, admission, part_id, root_text,
            _svg_diagnostics=_svg_diagnostics, _svg_context=_svg_context, _diagnosed_source_ids=_diagnosed_source_ids,
        )
    if _requires_source_request(sources, eligible):
        admission = _SourceAdmission.from_projection(
            sources,
            eligible_ids,
            projected,
            unattached_ids=semantic.unattached_ids - copied,
        )
        selected = _without_image_children(sources, eligible, admission)
        return _parsed_symbol(library, sources, selected, projected, admission, part_id,
            _svg_diagnostics=_svg_diagnostics, _svg_context=_svg_context, _diagnosed_source_ids=_diagnosed_source_ids)
    return _authored_symbol(_authored_schedule(sources, eligible, parents), part_id)


def _requires_source_request(sources: list[object], eligible: list[object]) -> bool:
    return any(
        getattr(source, "_raw_record", None) is not None for source in sources
    ) or any(
        isinstance(
            source,
            (
                AltiumSchImage,
                AltiumSchImageParameter,
                AltiumSchIeeeSymbol,
                AltiumSchEllipse,
                AltiumSchPolyline,
                AltiumSchLabel,
                AltiumSchEllipticalArc,
                AltiumSchSheetSymbol,
                AltiumSchHarnessBundle,
            ),
        )
        for source in eligible
    )


def _authored_symbol(
    eligible: list[_AuthoredSource], part_id: int | None
) -> DirectSymbolResult:
    source_kind: dto.SourceKind = "schlib_symbol" if part_id is None else "schlib_part"
    builder = SceneBuilder._for_owned_producer(_source_kind=source_kind)
    builder.begin("root")
    builder.begin("document")
    builder.begin("document_items")
    occurrences: dict[int, str] = {}
    for source in eligible:
        occurrences[id(source)] = builder.begin("source")
        if type(source) is AltiumSchRectangle:
            emit_native_shape(builder, source)
        elif type(source) is AltiumSchPolygon:
            emit_polygon(builder, source)
        else:
            line = cast(AltiumSchLine, source)
            builder.line(
                _point(line.location.x_mils, line.location.y_mils),
                _point(line.corner.x_mils, line.corner.y_mils),
                _stroke(line),
            )
        builder.end()
    builder.end()
    builder.end()
    builder.end()
    return DirectSymbolResult(
        builder._finish_owned_producer(), MappingProxyType(occurrences)
    )


def _authored_schedule(
    sources: list[object],
    eligible: list[object],
    parents: Mapping[int, object | None],
) -> list[_AuthoredSource]:
    validated = [_authored_source(source) for source in eligible]
    # Non-emitting polygons still stop managed transparency sorting.
    painted = [
        source
        for source in validated
        if type(source) is not AltiumSchPolygon
        or polygon_has_items(cast(AltiumSchPolygon, source))
    ]
    painted_ids = {id(source) for source in painted}
    ordered = _semantic_source_objects(
        sources,
        painted_ids,
        sort_root_transparency=True,
        sort_root_index_in_sheet=False,
        eligible_source_ids={id(source) for source in validated},
        parent_by_source_id=parents,
    )
    if (
        len(ordered) != len(painted)
        or {id(source) for source in ordered} != painted_ids
    ):
        raise SchPaintRenderError("render", "incomplete_direct_source_schedule")
    return cast(list[_AuthoredSource], ordered)


def _authored_source(source: object) -> _AuthoredSource:
    if type(source) in (AltiumSchRectangle, AltiumSchPolygon):
        authored = cast(AltiumSchRectangle | AltiumSchPolygon, source)
        if authored._raw_record is not None:
            raise SchPaintRenderError("render", "unsupported_direct_parsed_source")
        return authored
    return _authored_line(source)


def _parsed_symbol(
    library: AltiumSchLib,
    sources: list[object],
    eligible: list[object],
    parents: Mapping[int, object | None],
    admission: _SourceAdmission,
    part_id: int | None,
    root_text: list[AltiumSchParameter] | None = None,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> DirectSymbolResult:
    root_text = root_text or []
    text_sources: list[_TextSource] = [
        *root_text,
        *(
            cast(AltiumSchLabel, source)
            for source in eligible
            if type(source) is AltiumSchLabel
        ),
    ]
    sheets = prepare_symbol_sheets(admission)
    graphics = _graphics_without_text(
        without_symbol_children(eligible, sheets), text_sources
    )
    painted: list[object] = list(_parsed_schedule(sources, graphics, parents,
        _svg_diagnostics=_svg_diagnostics, _svg_context=_svg_context, _diagnosed_source_ids=_diagnosed_source_ids))
    image_parameters = _prepare_image_parameters(painted, admission)
    kind: dto.SourceKind = "schlib_symbol" if part_id is None else "schlib_part"
    builder = SceneBuilder._for_owned_producer(_source_kind=kind)
    # Without root text preserve source admission before context construction.
    # With text, suppressions must be known before charging emitting links.
    links = (
        {}
        if text_sources or _svg_diagnostics is not None
        else _symbol_links(builder, sources, parents, painted, image_parameters, sheets)
    )
    has_text = bool(text_sources) or bool(sheets.children)
    context = _symbol_context(library, admission, has_text)
    if _svg_diagnostics is not None:
        retained: list[object] = []
        for source in painted:
            if isinstance(source, AltiumSchIeeeSymbol):
                try:
                    prepare_ieee(source, surface_color=context.sheet_area_color)
                except SchPaintRenderError as error:
                    _record_preparation_diagnostic(
                        _svg_diagnostics, error, source, owner=admission.parent(source),
                        source_objects=admission.source_objects, parents=admission.parent_by_source_id,
                        context=_svg_context,
                    )
                    continue
            retained.append(source)
        painted = retained
    painter = PinPainter(context)
    text_painter = _text_painter(context, painter) if has_text else None
    prepared = _prepare_text(text_sources, context, admission=admission,
        _svg_diagnostics=_svg_diagnostics, _svg_context=_svg_context, _diagnosed_source_ids=_diagnosed_source_ids)
    if text_sources:
        painted = _text_schedule(
            sources, eligible, painted, root_text, prepared, parents
        )
        if _svg_diagnostics is None:
            links = _symbol_links(
                builder, sources, parents, painted, image_parameters, sheets
            )
    images = _image_painter(library, painted, image_parameters)
    if _svg_diagnostics is not None and images is not None:
        retained: list[object] = []
        for source in painted:
            if isinstance(source, AltiumSchImage):
                try:
                    images._preflight_source(source)
                except SchPaintRenderError as error:
                    _record_preparation_diagnostic(
                        _svg_diagnostics, error, source, owner=admission.parent(source),
                        source_objects=admission.source_objects, parents=admission.parent_by_source_id,
                        context=_svg_context,
                    )
                    continue
            retained.append(source)
        painted = retained
    if _svg_diagnostics is not None:
        links = _symbol_links(builder, sources, parents, painted, image_parameters, sheets)
    builder.begin("root")
    builder.begin("document")
    builder.begin("document_items")
    occurrences = _emit_parsed_sources(
        builder,
        painted,
        links,
        context,
        painter,
        text_painter,
        prepared,
        image_parameters,
        images,
        sheets,
    )
    builder.end()
    builder.end()
    builder.end()
    return DirectSymbolResult(
        builder._finish_owned_producer(), MappingProxyType(occurrences),
        tuple(_svg_diagnostics or ())
    )


def _without_image_children(
    sources: list[object], eligible: list[object], admission: _SourceAdmission
) -> list[object]:
    children = admission.descendant_ids_of_type(sources, AltiumSchImageParameter)
    return [source for source in eligible if id(source) not in children]


def _prepare_image_parameters(
    sources: list[object], admission: _SourceAdmission
) -> dict[int, PreparedImageParameter]:
    prepared: dict[int, PreparedImageParameter] = {}
    for source in sources:
        if isinstance(source, AltiumSchImageParameter):
            value = prepare_image_parameter(source, admission)
            if value is not None:
                prepared[id(source)] = value
    return prepared


def _image_painter(
    library: AltiumSchLib,
    sources: list[object],
    image_parameters: Mapping[int, PreparedImageParameter],
) -> ImagePainter | None:
    if any(isinstance(source, AltiumSchImage) for source in sources) or any(
        prepared.model is not None for prepared in image_parameters.values()
    ):
        return ImagePainter(standalone_library_image_context(library))
    return None


def _emit_parsed_sources(
    builder: SceneBuilder,
    sources: list[object],
    links: Mapping[int, dto.SourceLink | None],
    context: _PaintSourceContext,
    pins: PinPainter,
    text: SymbolTextPainter | None,
    prepared_text: Mapping[int, PreparedSymbolText],
    image_parameters: Mapping[int, PreparedImageParameter],
    images: ImagePainter | None,
    sheets: SymbolSheets,
) -> dict[int, str]:
    occurrences: dict[int, str] = {}
    for source in sources:
        if isinstance(source, (AltiumSchHarnessBundle, AltiumSchSheetSymbol)):
            assert text is not None
            occurrences.update(emit_symbol_owner(builder, source, sheets, text, links))
            continue
        image = image_parameters.get(id(source))
        if image is not None:
            # The leaf owns both actual source boundaries, including zero draws.
            occurrences.update(emit_image_parameter(builder, image, images, links))
            continue
        occurrences[id(source)] = builder.begin("source", links[id(source)])
        if isinstance(source, AltiumSchImage):
            assert images is not None
            images.image(builder, source)
        else:
            _emit_symbol_source(builder, source, context, pins, text, prepared_text)
        builder.end()
    return occurrences


def _graphics_without_text(
    eligible: list[object], root_text: list[_TextSource]
) -> list[object]:
    root_ids = {id(source) for source in root_text}
    return [source for source in eligible if id(source) not in root_ids]


def _symbol_links(
    builder: SceneBuilder,
    sources: list[object],
    parents: Mapping[int, object | None],
    painted: list[object],
    image_parameters: Mapping[int, PreparedImageParameter],
    sheets: SymbolSheets,
) -> dict[int, dto.SourceLink | None]:
    target_ids = {id(source) for source in painted}
    target_ids.update(sheets.painted_source_ids)
    for prepared in image_parameters.values():
        target_ids.update(prepared.painted_source_ids)
    return direct_source_links(
        sources,
        parents,
        target_ids,
        portable_source_identity=True,
        check_source_link_units=builder.check_source_link_units,
    )


def _symbol_context(
    library: AltiumSchLib, admission: _SourceAdmission, has_text: bool
) -> _PaintSourceContext:
    _require_default_hidden_pin_visibility(library)
    context = _PaintSourceContext(
        scale=1.0,
        stroke_scale=1.0,
        offset_x=0.0,
        offset_y=0.0,
        # A zero-height context takes the legacy 10x SVG fallback. Use the
        # managed workspace height, removed before binary32 point storage.
        sheet_height=1000.0,
        flip_y=True,
        font_manager=(
            library.font_manager
            if library.font_manager is not None or not has_text
            else FontIDManager.from_font_dict({})
        ),
        schlib_mode=True,
        pin_text_follows_orientation=True,
        options=_PaintSourceSettings(),
        sheet_area_color=library._render_sheet_area_color(),
    )
    context._paint_ir_staging = True
    context._source_admission = admission
    return context


def _require_default_hidden_pin_visibility(library: AltiumSchLib) -> None:
    # Altium's show-hidden-pins setting reads its owning SchLib's header, whose
    # Altium's document default is false. True also forces name/number visibility.
    show_hidden, _ = AltiumSerializer().read_bool(
        library.file_header or {}, Fields.SHOW_HIDDEN_PINS, False
    )
    if show_hidden:
        raise SchPaintRenderError(
            "render", "unsupported_direct_library_hidden_pin_context"
        )


def _emit_symbol_source(
    builder: SceneBuilder,
    source: object,
    context: _PaintSourceContext,
    painter: PinPainter,
    text_painter: SymbolTextPainter | None,
    prepared: Mapping[int, PreparedSymbolText],
) -> None:
    if id(source) in prepared:
        assert text_painter is not None
        text_painter.text(builder, prepared[id(source)])
    elif isinstance(source, AltiumSchRectangle):
        _rectangle(builder, source, context)
    elif isinstance(source, AltiumSchPin):
        if text_painter is None:
            painter.emit(builder, source)
        else:
            text_painter.pin(builder, source)
    elif isinstance(source, AltiumSchIeeeSymbol):
        emit_ieee(builder, prepare_ieee(source, surface_color=context.sheet_area_color))
    elif isinstance(source, AltiumSchLine):
        emit_shape(builder, source, context)
    else:
        emit_document_shape(builder, cast(DocumentShapeSource, source))


def _text_painter(context: _PaintSourceContext, pins: PinPainter) -> SymbolTextPainter:
    manager = context.font_manager
    if manager is None:
        raise SchPaintRenderError("render", "unsupported_direct_document_font")
    labels = LabelPainter(manager, context._managed_horizontal_system_font_id())
    pins._marked_labels = labels
    return SymbolTextPainter(context, labels, pins)


def _prepare_text(
    sources: list[_TextSource], context: _PaintSourceContext,
    *,
    admission: _SourceAdmission,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> dict[int, PreparedSymbolText]:
    result: dict[int, PreparedSymbolText] = {}
    for source in sources:
        try:
            if isinstance(source, AltiumSchLabel):
                prepared = prepare_symbol_label(source)
            else:
                prepared = prepare_symbol_text(
                    source,
                    context,
                    copied_designator=_component_bound_field_role(source) == "designator",
                )
        except SchPaintRenderError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics, error, source, owner=admission.parent(source),
                source_objects=admission.source_objects, parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
        if prepared is not None:
            result[id(source)] = prepared
    return result


def _text_schedule(
    sources: list[object],
    eligible: list[object],
    graphics: list[object],
    root_text: list[AltiumSchParameter],
    prepared: Mapping[int, PreparedSymbolText],
    parents: Mapping[int, object | None],
) -> list[object]:
    painted_ids = {id(source) for source in graphics} | prepared.keys()
    ordered = _semantic_source_objects(
        sources,
        painted_ids,
        sort_root_transparency=True,
        sort_root_index_in_sheet=False,
        eligible_source_ids={id(source) for source in eligible},
        parent_by_source_id=parents,
    )
    if (
        len(ordered) != len(painted_ids)
        or {id(source) for source in ordered} != painted_ids
    ):
        raise SchPaintRenderError("render", "incomplete_direct_source_schedule")
    return _order_copied_fields(ordered, root_text, prepared)


def _order_copied_fields(
    ordered: list[object],
    root_text: list[AltiumSchParameter],
    prepared: Mapping[int, PreparedSymbolText],
) -> list[object]:
    copied = [
        source
        for source in root_text
        if id(source) in prepared and _component_bound_field_role(source) is not None
    ]
    copied_ids = {id(source) for source in copied}
    return [source for source in ordered if id(source) not in copied_ids] + copied


def _parsed_schedule(
    sources: list[object],
    eligible: list[object],
    parents: Mapping[int, object | None],
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> list[_PaintSource]:
    painted = _validated_sources(eligible, sources=sources, parents=parents,
        _svg_diagnostics=_svg_diagnostics, _svg_context=_svg_context, _diagnosed_source_ids=_diagnosed_source_ids)
    painted_ids = {id(source) for source in painted}
    ordered = _semantic_source_objects(
        sources,
        painted_ids,
        sort_root_transparency=True,
        sort_root_index_in_sheet=False,
        eligible_source_ids={id(source) for source in eligible},
        parent_by_source_id=parents,
    )
    if (
        len(ordered) != len(painted)
        or {id(source) for source in ordered} != painted_ids
    ):
        raise SchPaintRenderError("render", "incomplete_direct_source_schedule")
    # Exact classes were checked before semantic scheduling; the returned
    # objects must be precisely that emitting set, with no drop or duplicate.
    return cast(list[_PaintSource], ordered)


def _validated_sources(eligible: list[object],
    *,
    sources: list[object],
    parents: Mapping[int, object | None],
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> list[_PaintSource]:
    painted: list[_PaintSource] = []
    for source in eligible:
        try:
            if type(source) in (
                AltiumSchRectangle,
                AltiumSchPin,
                AltiumSchLine,
                AltiumSchArc,
                AltiumSchEllipticalArc,
                AltiumSchPolygon,
                AltiumSchImage,
                AltiumSchImageParameter,
                AltiumSchIeeeSymbol,
                AltiumSchEllipse,
                AltiumSchPolyline,
                AltiumSchSheetSymbol,
                AltiumSchHarnessBundle,
            ):
                shape = cast(_PaintSource, source)
                if _parsed_has_items(shape):
                    painted.append(shape)
            elif isinstance(source, AltiumSchImageParameter):
                raise SchPaintRenderError("render", "unsupported_direct_symbol_image")
            elif isinstance(source, AltiumSchParameter):
                # Root text was resolved separately; other parameter objects are
                # not part of the ordinary symbol graphics/pins pass.
                continue
            elif getattr(source, "record_type", None) not in _NONPAINT_RECORDS:
                raise SchPaintRenderError("render", "unsupported_direct_symbol_record")
        except SchPaintRenderError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics, error, source, owner=parents.get(id(source)),
                source_objects=sources, parents=parents,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(source))
            continue
    return painted


def _parsed_has_items(source: _PaintSource) -> bool:
    """Retain eligible no-op shapes in ordering without opening paint groups."""
    if isinstance(source, AltiumSchPin):
        # The qualified false-header library editor excludes hidden pins
        # while transferring current-part primitives, before paint groups.
        return not source.is_hidden
    if isinstance(source, AltiumSchIeeeSymbol):
        return source.symbol is not IeeeSymbol.NONE
    if isinstance(source, AltiumSchPolyline):
        return len(source.vertices) >= 2
    if isinstance(source, AltiumSchEllipse):
        return (source.radius * 100_000 + source.radius_frac != 0) and (
            source.secondary_radius * 100_000 + source.secondary_radius_frac != 0
        )
    if isinstance(source, AltiumSchEllipticalArc):
        return elliptical_arc_has_items(source)
    if isinstance(source, AltiumSchArc):
        return arc_has_items(source)
    if isinstance(source, AltiumSchPolygon):
        return polygon_has_items(source)
    return True


def _rectangle(
    builder: SceneBuilder, rectangle: AltiumSchRectangle, context: _PaintSourceContext
) -> None:
    first = local_point(
        *context.transform_coord_precise(rectangle.location),
        sheet_height=context.sheet_height,
    )
    second = local_point(
        *context.transform_coord_precise(rectangle.corner),
        sheet_height=context.sheet_height,
    )
    bounds = (
        min(first[0], second[0]),
        min(first[1], second[1]),
        max(first[0], second[0]),
        max(first[1], second[1]),
    )
    if rectangle.is_solid:
        alpha = SEMI_TRANSPARENT_ALPHA if rectangle.transparent else 255
        builder.rectangle(
            bounds,
            dto.FillPaint(brush=solid_brush(int(rectangle.area_color or 0), alpha)),
        )
    width = (
        0.0
        if rectangle.line_width is LineWidth.SMALLEST
        else LINE_WIDTH_MILS.get(rectangle.line_width, 1.0)
    )
    builder.rectangle(
        bounds,
        dto.StrokePaint(
            stroke=local_stroke(
                width,
                int(rectangle.color or 0),
                line_join="miter",
                line_style=rectangle.line_style,
            )
        ),
    )


def _authored_line(source: object) -> AltiumSchLine:
    if (
        not isinstance(source, AltiumSchLine)
        or source.record_type is not SchRecordType.LINE
    ):
        raise SchPaintRenderError("render", "unsupported_direct_symbol_record")
    # Authored sources have no persisted locator. Parsed identity requires its
    # own producer adapter; accepting it here would discard portable identity.
    if source._raw_record is not None:
        raise SchPaintRenderError("render", "unsupported_direct_parsed_source")
    return source


def _point(x_mil: float, y_mil: float) -> tuple[float, float]:
    """Narrow canonical zero-offset replay scalars, then return source mils."""
    scale = STORAGE_UNITS_PER_MIL
    return (
        _f32(x_mil * scale) / scale,
        SOURCE_ORIGIN_MIL - _f32((SOURCE_ORIGIN_MIL - y_mil) * scale) / scale,
    )


def _stroke(line: AltiumSchLine) -> dto.Stroke:
    # Altium's pen transform narrows transformed width; onscreen replay retains its
    # one-device-pixel minimum. These scalars never enter a storage-space pen.
    width = _f32(_WIDTH_MIL.get(line.line_width, 1.0) * STORAGE_UNITS_PER_MIL)
    dash, values = _DASH[line.line_style]
    color = 0 if line.color is None else line.color
    return dto.Stroke(
        color=f"#{color & 255:02x}{(color >> 8) & 255:02x}{(color >> 16) & 255:02x}ff",
        transformed_width_mil=width / STORAGE_UNITS_PER_MIL,
        realized_width_mil=max(1.0, width) / STORAGE_UNITS_PER_MIL,
        device_pixels_per_mil=STORAGE_UNITS_PER_MIL,
        minimum_device_width_px=1.0,
        thickened=False,
        antialias=True,
        line_join="round",
        miter_limit=1000.0,
        start_cap="round",
        end_cap="round",
        dash_cap="round",
        dash_style=dash,
        dash_values=list(values),
        dash_offset=10.0,
        dash_units="stroke_width_multiple",
        extensions={},
    )


from ._producer_pin import _f32
