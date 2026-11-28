"""Direct ordinary parameter-set bodies in the managed native frame."""

from __future__ import annotations

from ._errors import _record_preparation_diagnostic
from ._diagnostics import SchPaintDiagnostic

from collections.abc import Callable, Collection, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace as _replace_field

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey._sch_managed_matrix import (
    NativeMatrixError,
    NativeMatrixSession,
)
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__parameter_set import AltiumSchParameterSet
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_sch_enums import ParameterSetStyle
from altium_monkey._sch_paint_source_context import _PaintSourceContext
from altium_monkey.altium_text_semantics import altium_name_key

from . import generated as dto
from ._errors import SchPaintError, SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_label import LabelPainter
from ._producer_component_fields import (
    PreparedField,
    _prepared_field,
    _require_field_source,
    emit_owned_field,
)
from ._producer_symbol_text import _AMBIENT_PARAMETER_NAMES
from ._producer_nettext import _alignment_offset
from ._producer_shape_native import _realize
from ._producer_sheet import _native_point_storage, _project
from ._producer_textframe import _float_to_i32, _formula_value
from ._producer_wires import emit_native_line, native_stroke

type NativePoint = tuple[int, int]


@dataclass(frozen=True, slots=True)
class PreparedParameterSet:
    """An actual directive owner and its ordered visible parameter facts."""

    source: AltiumSchParameterSet
    fields: tuple[PreparedField, ...] = ()

    @property
    def painted_source_ids(self) -> frozenset[int]:
        return frozenset(
            (id(self.source), *(id(field.source) for field in self.fields))
        )


@dataclass(frozen=True, slots=True)
class _PreparedDifferentialPair(PreparedParameterSet):
    """An ordinary pair classified before any standard name/font work."""


@dataclass(frozen=True, slots=True)
class _Style:
    width: int
    length: int
    radius: int
    center: int
    i_x: int
    i_y: int
    text: int


# Altium's parameter set drawing's actual large/tiny tables.
_STYLES = {
    ParameterSetStyle.LARGE: _Style(
        100_000, 600_000, 600_000, 1_200_000, 1_200_000, 500_000, 2_000_000
    ),
    ParameterSetStyle.TINY: _Style(
        33_333, 200_000, 200_000, 400_000, 400_000, 166_666, 666_666
    ),
}
_DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1))


def prepare_parameterset(
    source: AltiumSchParameterSet,
    admission: _SourceAdmission,
    *,
    context: _PaintSourceContext | None = None,
    masked_source_ids: Collection[int] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> PreparedParameterSet:
    """Classify admitted ordinary fields before preparing standard drawing."""
    # Altium's differential-pair test reads the first matching field even
    # when hidden. Its branch bypasses standard name/font evaluation.
    if source._source_is_differential_pair(admission):
        return _prepare_differential_pair(
            source,
            admission,
            context=context,
            masked_source_ids=masked_source_ids,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        )
    _check_ordinary_state(source)
    return PreparedParameterSet(
        source,
        _prepare_children(
            source,
            admission,
            context,
            masked_source_ids,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        ),
    )


def _check_ordinary_state(source: AltiumSchParameterSet) -> None:
    if (
        source._draw_disabled
        or source._draw_dimmed
        or source._draw_compilation_masked
        or not source._draw_editable_in_current_view
    ):
        raise SchPaintRenderError("render", "unsupported_direct_parameterset_state")


def parameterset_display_text(
    source: AltiumSchParameterSet, parameters: Mapping[str, str]
) -> str:
    """Evaluate one ordinary sheet formula, retaining an empty result's Name."""
    if not source.name.startswith("="):
        return source.name
    effective = {altium_name_key(key): value for key, value in parameters.items()}
    return _formula_value(source.name, effective) or source.name


def parameterset_hotspot_points(
    prepared: PreparedParameterSet,
) -> tuple[NativePoint, ...]:
    """Select HotSpotsFinder's owner location after hidden-child admission."""
    return (_location(prepared.source),)


def parameterset_junction_points(
    prepared: PreparedParameterSet,
) -> tuple[NativePoint, ...]:
    """HotSpotsFinder's junction points: placed visible children, then the owner."""
    return (
        *(
            _location(field.source)
            for field in prepared.fields
            if not field.source.auto_position
        ),
        _location(prepared.source),
    )


def _location(source: AltiumSchParameterSet | AltiumSchParameter) -> NativePoint:
    point = source.location
    return (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )


def _offset(point: NativePoint, offset: NativePoint) -> NativePoint:
    return (
        unchecked_i32(point[0] + offset[0]),
        unchecked_i32(point[1] + offset[1]),
    )


def _shift(point: NativePoint, direction: NativePoint, distance: int) -> NativePoint:
    return _offset(point, (direction[0] * distance, direction[1] * distance))


def emit_parameterset_body(
    builder: SceneBuilder,
    prepared: PreparedParameterSet,
    labels: LabelPainter,
    *,
    parameters: Mapping[str, str],
    area_color: int | None = None,
    effective_color: int | None = None,
    _matrix_session: Callable[[], NativeMatrixSession] | None = None,
) -> None:
    """Emit standard stem, circle and unrotated text in the active owner group."""
    source = prepared.source
    if isinstance(prepared, _PreparedDifferentialPair):
        _emit_differential_pair(
            builder,
            source,
            area_color,
            effective_color=effective_color,
            _matrix_session=_matrix_session,
        )
        return
    style = _STYLES[source.style]
    display = parameterset_display_text(source, parameters)
    # Altium's standard parameter set drawing obtains the system font info then font1
    # before MeasureString, including tiny owners whose label will not be emitted.
    labels._font(0)
    labels._font(1)
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = native_stroke(style.width, color)
    _check_body(builder, pen)
    large = source.style == ParameterSetStyle.LARGE
    if large:
        labels.check_output(builder, "i", 1, color)
        labels.check_output(builder, display, 0, color)
    measured = labels.measure(display, 0)
    size = (_float_to_i32(measured[0]), _float_to_i32(measured[1]))
    location = _location(source)
    orientation = int(source.orientation)
    direction = _DIRECTIONS[orientation]
    emit_native_line(builder, location, _shift(location, direction, style.length), pen)
    _circle(builder, _shift(location, direction, style.center), style.radius, pen)
    if large:
        _emit_text(builder, source, labels, style, display, size, color)


def _check_body(builder: SceneBuilder, pen: dto.Stroke) -> None:
    # Fixed metadata admits both geometry commands before text measurement;
    # actual strings/fonts are separately admitted through LabelPainter.
    builder.check_draw_packet(
        (
            dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),
            dto.DrawRoundedRectangle(
                rect_mil=[],
                radius_x_mil=0.0,
                radius_y_mil=0.0,
                paint=dto.StrokePaint(stroke=pen),
                source=None,
                extensions={},
            ),
        ),
        point_count=6,
        has_bounds=True,
    )


def _circle(
    builder: SceneBuilder, center: NativePoint, radius: int, pen: dto.Stroke
) -> None:
    rect, radii = _realize(center, (radius, radius), (radius, radius))
    builder.rectangle(rect, dto.StrokePaint(stroke=pen), radius_mil=radii)


def _anchors(
    location: NativePoint, turn: int, style: _Style, size: NativePoint
) -> tuple[NativePoint, NativePoint]:
    half_height = _managed_div(size[1], 2)
    info_offsets = (
        (style.i_x, -style.i_y),
        (0, unchecked_i32(style.i_y + 200_000)),
        (-style.i_x, -style.i_y),
        (0, unchecked_i32(-style.i_x - 500_000)),
    )
    name_offsets = (
        (style.text, -half_height),
        (0, style.text),
        (unchecked_i32(-style.text - size[0]), -half_height),
        (0, -style.text),
    )
    return _offset(location, info_offsets[turn]), _offset(location, name_offsets[turn])


def _emit_text(
    builder: SceneBuilder,
    source: AltiumSchParameterSet,
    labels: LabelPainter,
    style: _Style,
    display: str,
    size: NativePoint,
    color: int,
) -> None:
    turn = int(source.orientation)
    info, name = _anchors(_location(source), turn, style, size)
    _single_line(builder, labels, "i", 1, info, color, centered=True, bottom=True)
    _single_line(
        builder,
        labels,
        display,
        0,
        name,
        color,
        centered=turn in {1, 3},
        bottom=turn != 3,
    )


def _single_line(
    builder: SceneBuilder,
    labels: LabelPainter,
    text: str,
    identifier: int,
    anchor: NativePoint,
    color: int,
    *,
    centered: bool,
    bottom: bool,
) -> None:
    if not text:
        return
    labels.check_output(builder, text, identifier, color)
    width, height = labels.measure(text, identifier)
    offset = _alignment_offset(width, "center" if centered else "left")
    placed = (anchor[0] - offset, anchor[1] + (height if bottom else 0.0))
    # Altium's standard parameter set drawing calls its single-line text drawing,
    # retaining literal backslashes.
    labels.draw(builder, text, identifier, placed, color, rotation=0.0)


# Altium's parameter set drawing transforms these as separate Point[]s.
_PAIR_RUNS = (
    (
        (500_000, 750_000),
        (900_000, 750_000),
        (1_100_000, 950_000),
        (1_500_000, 950_000),
        (1_700_000, 750_000),
        (2_100_000, 750_000),
    ),
    (
        (500_000, 500_000),
        (900_000, 500_000),
        (1_100_000, 300_000),
        (1_500_000, 300_000),
        (1_700_000, 500_000),
        (2_100_000, 500_000),
    ),
    ((500_000, 500_000),),
)
_PAIR_ANGLES = (0, 90, 180, 270)


def _prepare_differential_pair(
    source: AltiumSchParameterSet,
    admission: _SourceAdmission,
    *,
    context: _PaintSourceContext | None = None,
    masked_source_ids: Collection[int] = (),
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> _PreparedDifferentialPair:
    _check_ordinary_state(source)
    return _PreparedDifferentialPair(
        source,
        _prepare_children(
            source,
            admission,
            context,
            masked_source_ids,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=_svg_context,
            _diagnosed_source_ids=_diagnosed_source_ids,
        ),
    )


def _emit_differential_pair(
    builder: SceneBuilder,
    source: AltiumSchParameterSet,
    area_color: int | None,
    *,
    effective_color: int | None = None,
    _matrix_session: Callable[[], NativeMatrixSession] | None = None,
) -> None:
    if area_color is None:
        raise SchPaintRenderError("render", "missing_direct_document_area_color")
    location = _location(source)
    angle = _PAIR_ANGLES[int(source.orientation)]
    if effective_color is not None:
        color = effective_color
        shadow = effective_color
    else:
        color = int(source.color or 0)
        shadow = _shadow_color(color, area_color)
    pens = (native_stroke(100_000, shadow), native_stroke(100_000, color))
    connectors = (native_stroke(0, shadow), native_stroke(0, color))
    _check_pair_packet(builder, pens, connectors)
    try:
        with (
            NativeMatrixSession()
            if _matrix_session is None
            else nullcontext(_matrix_session())
        ) as matrices:
            shadow_runs = matrices.transform_runs(
                location, angle, _PAIR_RUNS, second_translation=(100_000.0, -100_000.0)
            )
            _emit_pair_runs(builder, location, shadow_runs, pens[0], connectors[0])
            main_runs = matrices.transform_runs(location, angle, _PAIR_RUNS)
            _emit_pair_runs(builder, location, main_runs, pens[1], connectors[1])
    except NativeMatrixError as error:
        raise SchPaintRenderError("render", error.reason, detail=str(error)) from error


def _check_pair_packet(
    builder: SceneBuilder,
    pens: tuple[dto.Stroke, dto.Stroke],
    connectors: tuple[dto.Stroke, dto.Stroke],
) -> None:
    commands = tuple(
        dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={})
        for pair in zip(pens, connectors, strict=True)
        for pen in (pair[0], pair[0], pair[1])
    )
    builder.check_draw_packet(commands, point_count=28, has_bounds=True)


def _emit_pair_runs(
    builder: SceneBuilder,
    origin: NativePoint,
    runs: tuple[tuple[NativePoint, ...], ...],
    pen: dto.Stroke,
    connector: dto.Stroke,
) -> None:
    for points in runs[:2]:
        builder.polyline(
            tuple(_project(_native_point_storage(*point)) for point in points), pen
        )
    emit_native_line(builder, origin, runs[2][0], connector)


def _shadow_color(color: int, area_color: int) -> int:
    # Altium darkens the colour by 128, then modifies it by 64, in BGR units.
    channels = tuple(
        _shadow_channel((color >> shift) & 255, (area_color >> shift) & 255)
        for shift in (0, 8, 16)
    )
    return channels[0] | (channels[1] << 8) | (channels[2] << 16)


def _shadow_channel(value: int, background: int) -> int:
    dark = max(0, value - 128)
    return dark + _managed_div((background - dark) * 64, 100)


def _prepare_children(
    owner: AltiumSchParameterSet,
    admission: _SourceAdmission,
    context: _PaintSourceContext | None,
    masked: Collection[int],
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> tuple[PreparedField, ...]:
    fields: list[PreparedField] = []
    for child in admission.children(owner, owner.parameters):
        try:
            if type(child) is not AltiumSchParameter:
                raise SchPaintRenderError(
                    "render", "unsupported_direct_parameterset_child"
                )
            if child.is_hidden:
                continue
            if admission.parent(child) is not owner or any(
                admission.children(child, ())
            ):
                raise SchPaintRenderError(
                    "render", "unsupported_direct_parameterset_child"
                )
            _require_child_context(owner, child, context, masked)
            assert context is not None
            field = _prepare_literal_child(child, context)
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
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
            continue
        if field is not None:
            fields.append(field)
    return tuple(fields)


def _require_child_context(
    owner: AltiumSchParameterSet,
    child: AltiumSchParameter,
    context: _PaintSourceContext | None,
    masked: Collection[int],
) -> None:
    del child, masked
    if context is None:
        raise SchPaintRenderError("render", "missing_direct_parameterset_child_context")
    if (
        context._parameter_set_is_imported(owner)
        or context.document_is_masked
        or context.document_is_dimmed
        or context._parameter_render_overrides
    ):
        raise SchPaintRenderError(
            "render", "unsupported_direct_parameterset_child_context"
        )


def _prepare_literal_child(
    source: AltiumSchParameter, context: _PaintSourceContext
) -> PreparedField | None:
    _require_field_source(source)
    # Altium's parameter display string draws a Rule parameter's
    # Description, never its stored rule text and never "Name: "
    # (Altium's rule test); _display_text does the same.
    rule = altium_name_key(source.name) == "RULE"
    if (
        altium_name_key(source.name) in _AMBIENT_PARAMETER_NAMES
        or ("=" in source.text and not rule)
        or not source.auto_position
    ):
        raise SchPaintRenderError(
            "render", "unsupported_direct_parameterset_child_display"
        )
    return _prepared_field(source, source._display_text(context))


def emit_parameterset_children(
    builder: SceneBuilder,
    prepared: PreparedParameterSet,
    labels: LabelPainter,
    links: Mapping[int, dto.SourceLink | None],
    junctions: Callable[[tuple[NativePoint, ...]], None] | None = None,
    *,
    effective_color: int | None = None,
) -> dict[int, str]:
    """Draw actual first-level parameters after their owner in source order.

    Each placed child repeats the junction query at its own location.
    """
    occurrences: dict[int, str] = {}
    for field in prepared.fields:
        occurrences[id(field.source)] = builder.begin(
            "source", links.get(id(field.source))
        )
        emit_owned_field(
            builder,
            field
            if effective_color is None
            else _replace_field(field, color=effective_color),
            labels,
        )
        if junctions is not None and not field.source.auto_position:
            junctions((_location(field.source),))
        builder.end()
    return occurrences
