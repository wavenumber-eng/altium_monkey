"""Ordinary orthogonal signal-harness bodies in the document frame."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace as _replace_body
from typing import TYPE_CHECKING

from msgspec.structs import replace

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__bus import AltiumSchBus
from altium_monkey.altium_record_sch__bus_entry import AltiumSchBusEntry
from altium_monkey.altium_record_sch__junction import AltiumSchJunction
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_record_sch__power_port import AltiumSchPowerPort
from altium_monkey.altium_record_sch__file_name import AltiumSchFileName
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_record_sch__sheet_name import AltiumSchSheetName
from altium_monkey.altium_record_sch__sheet import AltiumSchSheet
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from altium_monkey.altium_record_sch__signal_harness import AltiumSchSignalHarness
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey.altium_record_types import CoordPoint, SchPrimitive, SchRecordType
from altium_monkey._sch_paint_source_context import (
    _SourcePaintColorMode,
    _PaintSourceContext,
)

from . import generated as dto
from ._errors import SchPaintError, SchPaintRenderError, _record_preparation_diagnostic
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_sheet import _native_line
from ._producer_wires import (
    _native_wire_mask_bits,
    _native_wire_runs,
    native_stroke,
)

if TYPE_CHECKING:
    from ._diagnostics import SchPaintDiagnostic

type NativePoint = tuple[int, int]

_BUS_WIDTHS = (200_000, 300_000, 500_000, 700_000)
_LAST_NONWRAPPING_HATCH_LIMIT = (
    600_000 + ((2_147_483_647 - 600_000) // 1_000_000) * 1_000_000
)
_PLAIN_DOCUMENT_TYPES = (
    AltiumSchSheet,
    AltiumSchParameter,
    AltiumSchWire,
    AltiumSchBus,
    AltiumSchBusEntry,
    AltiumSchJunction,
    AltiumSchSheetSymbol,
    AltiumSchSheetEntry,
    AltiumSchSheetName,
    AltiumSchFileName,
)


@dataclass(frozen=True, slots=True)
class PreparedHarnessBody:
    """Detached body facts with the actual admitted source identity."""

    source: AltiumSchSignalHarness
    start: NativePoint
    end: NativePoint
    width: int
    color: int
    hatch_count: int
    segments: tuple[tuple[NativePoint, NativePoint, int], ...] = ()


@dataclass(frozen=True, slots=True)
class QualifiedHarnessBodyContext:
    """Qualified actual bodies with no enabled crossover drawing."""

    admission: _SourceAdmission
    bodies: tuple[PreparedHarnessBody, ...]


def _standalone_harness_crossovers_display() -> bool:
    """Altium's default preferences select fresh standalone crossovers off."""
    return False


def qualify_harness_body_context(
    admission: _SourceAdmission, context: _PaintSourceContext
) -> QualifiedHarnessBodyContext:
    """Qualify actual document sources once, without an empty-array fallback."""
    _require_plain_context(context)
    _require_admission(admission)
    bodies: list[PreparedHarnessBody] = []
    for source in admission.admitted(admission.source_objects):
        if type(source) is AltiumSchSignalHarness:
            if admission.parent(source) is not None:
                raise SchPaintRenderError("render", "unsupported_direct_harness_owner")
            bodies.append(_prepare_body(source, admission))
        else:
            _require_plain_document_source(source)
    _require_no_crossovers(bodies)
    return QualifiedHarnessBodyContext(admission, tuple(bodies))


def qualify_document_harness_bodies(
    admission: _SourceAdmission,
    context: _PaintSourceContext,
    *,
    display_crossovers: bool | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> QualifiedHarnessBodyContext:
    """Qualify actual bodies with an explicit effective crossover setting."""
    _require_plain_context(context, allow_compiled=True)
    _require_admission(admission)
    bodies: list[PreparedHarnessBody] = []
    for source in admission.admitted(admission.source_objects):
        if type(source) is AltiumSchSignalHarness:
            try:
                if admission.parent(source) is not None:
                    raise SchPaintRenderError(
                        "render", "unsupported_direct_harness_owner"
                    )
                bodies.append(_prepare_body(source, admission))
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
    if display_crossovers is not False:
        try:
            _require_no_crossovers(bodies)
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            for body in bodies:
                _record_preparation_diagnostic(
                    _svg_diagnostics,
                    error,
                    body.source,
                    owner=admission.parent(body.source),
                    source_objects=admission.source_objects,
                    parents=admission.parent_by_source_id,
                    context=_svg_context,
                )
                if _diagnosed_source_ids is not None:
                    _diagnosed_source_ids.add(id(body.source))
            bodies = []
    return QualifiedHarnessBodyContext(admission, tuple(bodies))


def prepare_harness_body(
    source: AltiumSchSignalHarness, context: QualifiedHarnessBodyContext
) -> PreparedHarnessBody:
    """Use the body facts qualified from the same actual source inventory."""
    for body in context.bodies:
        if body.source is source and context.admission.admits(source):
            return body
    raise SchPaintRenderError("render", "unsupported_direct_harness_context")


def emit_harness_body(
    builder: SceneBuilder,
    body: PreparedHarnessBody,
    *,
    masks: Sequence[tuple[int, int, int, int]] = (),
    masked_color: int | None = None,
) -> None:
    """Emit conduit, ordered hatches, then the inner line; no junction phase."""
    conduit = _alpha_stroke(body.width, _lighten(body.color))
    hatch = _alpha_stroke(150_000, body.color)
    inner = _alpha_stroke(100_000, body.color)
    segments = _body_segments(body)
    normal_style = (conduit, hatch, inner)
    segment_styles: tuple[tuple[dto.Stroke, dto.Stroke, dto.Stroke], ...] = (
        normal_style,
    ) * len(segments)
    if masks and masked_color is not None and len(body.source.points) >= 2:
        points = tuple(_native(point) for point in body.source.points)
        bits = _native_wire_mask_bits(points, masks)
        if any(bits):
            masked_style = (
                _alpha_stroke(body.width, _lighten(masked_color)),
                _alpha_stroke(150_000, masked_color),
                _alpha_stroke(100_000, masked_color),
            )
            seg_masked = [False] * len(segments)
            for run, is_masked in _native_wire_runs(len(points), bits):
                if is_masked:
                    for seg_idx in range(run.start, min(run.stop - 1, len(segments))):
                        seg_masked[seg_idx] = True
            segment_styles = tuple(
                masked_style if flag else normal_style for flag in seg_masked
            )
    _check_body_packet(
        builder,
        body.hatch_count,
        conduit,
        hatch,
        inner,
        segment_counts=tuple(segment.hatch_count for segment in segments),
        segment_styles=segment_styles,
    )
    for segment, (seg_conduit, seg_hatch, seg_inner) in zip(
        segments, segment_styles, strict=True
    ):
        _native_line(builder, segment.start, segment.end, seg_conduit)
        for index in range(segment.hatch_count):
            start, end = _hatch_points(segment, 200_000 + index * 1_000_000)
            _native_line(builder, start, end, seg_hatch)
        _native_line(builder, segment.start, segment.end, seg_inner)


def _body_segments(body: PreparedHarnessBody) -> tuple[PreparedHarnessBody, ...]:
    if not body.segments:
        return (body,)
    # These render-local views retain the same real source identity. The
    # qualified context and contact provider keep only the original body.
    return tuple(
        _replace_body(body, start=start, end=end, hatch_count=count, segments=())
        for start, end, count in body.segments
    )


def _native(point: CoordPoint) -> NativePoint:
    return (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )


def _prepare_body(
    source: AltiumSchSignalHarness, admission: _SourceAdmission
) -> PreparedHarnessBody:
    if source.underline_color:
        raise SchPaintRenderError("render", "unsupported_direct_harness_style")
    if len(source.points) < 2 or any(admission.children(source, ())):
        raise SchPaintRenderError("render", "unsupported_direct_harness_vertices")
    points = tuple(_native(point) for point in source.points)
    segments = tuple(
        (start, end, _segment_hatch_count(start, end))
        for start, end in zip(points, points[1:])
    )
    return PreparedHarnessBody(
        source,
        points[0],
        points[-1],
        _BUS_WIDTHS[int(source.line_width)],
        int(source.color or 0),
        sum(count for _, _, count in segments),
        segments if len(segments) > 1 else (),
    )


def _segment_hatch_count(start: NativePoint, end: NativePoint) -> int:
    if start[0] != end[0] and start[1] != end[1]:
        raise SchPaintRenderError("render", "unsupported_direct_harness_diagonal")
    axis = 1 if start[0] == end[0] else 0
    span = unchecked_i32(max(start[axis], end[axis]) - min(start[axis], end[axis]))
    # The managed loop's i+400000 and i+=1000000 are Int32 operations.
    # Diagnose the wrapping-loop branch instead of silently changing its order.
    if span > _LAST_NONWRAPPING_HATCH_LIMIT:
        raise SchPaintRenderError("render", "unsupported_direct_harness_loop_wrap")
    return max(0, (span - 600_000 + 999_999) // 1_000_000)


def _require_admission(admission: _SourceAdmission) -> None:
    parents = admission.parent_by_source_id
    if (
        parents is None
        or admission.children_by_owner_id is None
        or any(id(source) not in parents for source in admission.source_objects)
    ):
        raise SchPaintRenderError("render", "unsupported_direct_harness_admission")


def _require_plain_document_source(source: object) -> None:
    from ._producer_component import _NON_CONTACT_RECORDS

    if (
        type(source) not in _PLAIN_DOCUMENT_TYPES
        and type(source) not in (AltiumSchPort, AltiumSchPowerPort)
        and not (
            isinstance(source, SchPrimitive)
            and source.record_type in _NON_CONTACT_RECORDS
            and source.record_type != SchRecordType.COMPONENT
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_harness_document")
    if isinstance(source, AltiumSchJunction) and source.locked:
        raise SchPaintRenderError("render", "unsupported_direct_harness_manual_context")


def _require_plain_context(
    context: _PaintSourceContext, *, allow_compiled: bool = False
) -> None:
    if any(
        (
            context._compiled_project and not allow_compiled,
            context.compile_mask_bounds,
            context.component_compile_masked is True,
            context.document_is_masked,
            context.document_is_dimmed,
            context.area_color_override is not None,
            context.line_color_override is not None,
            False,
            context.schlib_mode,
            context.placement_x,
            context.placement_y,
            context.rotation,
            context.mirror,
            context.options.is_metafile,
            context.options.emphasize,
            context.options.inverted_objects_editor,
            context.options.optimized,
            context.options.paint_color_mode is not _SourcePaintColorMode.COLOR,
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_harness_draw_context")


def _require_no_crossovers(bodies: list[PreparedHarnessBody]) -> None:
    # Altium's cross-over calculation considers actual same-kind source pairs.
    # Its segment intersection test requires strict interiors on both axes.
    segments = tuple(segment for body in bodies for segment in _body_segments(body))
    for index, first in enumerate(segments):
        for second_index in range(index + 1, len(segments)):
            second = segments[second_index]
            if _strict_crossing(first, second):
                raise SchPaintRenderError(
                    "render", "unsupported_direct_harness_crossover"
                )


def _strict_crossing(first: PreparedHarnessBody, second: PreparedHarnessBody) -> bool:
    if first.start[0] == first.end[0]:
        first, second = second, first
    if first.start[1] != first.end[1] or second.start[0] != second.end[0]:
        return False
    x, y = second.start[0], first.start[1]
    return min(first.start[0], first.end[0]) < x < max(
        first.start[0], first.end[0]
    ) and min(second.start[1], second.end[1]) < y < max(second.start[1], second.end[1])


def _lighten(color: int) -> int:
    channels = tuple((color >> shift) & 0xFF for shift in (0, 8, 16))
    amount = 90 if sum(channels) // 3 < 100 else 30
    return sum(
        min(255, channel + amount) << shift
        for channel, shift in zip(channels, (0, 8, 16), strict=True)
    )


def _alpha_stroke(width: int, color: int) -> dto.Stroke:
    return replace(native_stroke(width, color), color=solid_brush(color, 125).color)


def _check_body_packet(
    builder: SceneBuilder,
    hatch_count: int,
    conduit: dto.Stroke,
    hatch: dto.Stroke,
    inner: dto.Stroke,
    *,
    segment_counts: tuple[int, ...] | None = None,
    segment_styles: tuple[tuple[dto.Stroke, dto.Stroke, dto.Stroke], ...] | None = None,
) -> None:
    counts = (hatch_count,) if segment_counts is None else segment_counts
    styles = (
        ((conduit, hatch, inner),) * len(counts)
        if segment_styles is None
        else segment_styles
    )
    points = 2 * sum(count + 2 for count in counts)
    builder.check_polyline_points(points)
    packet = tuple(
        command
        for count, (seg_conduit, seg_hatch, seg_inner) in zip(
            counts, styles, strict=True
        )
        for command in (
            dto.DrawLines(
                points_mil=[], stroke=seg_conduit, source=None, extensions={}
            ),
            *(
                (
                    dto.DrawLines(
                        points_mil=[], stroke=seg_hatch, source=None, extensions={}
                    ),
                )
                * count
            ),
            dto.DrawLines(points_mil=[], stroke=seg_inner, source=None, extensions={}),
        )
    )
    builder.check_draw_packet(packet, point_count=points, has_bounds=True)


def _hatch_points(
    body: PreparedHarnessBody, position: int
) -> tuple[tuple[float, float], tuple[float, float]]:
    offset = body.width / 2.0 - 150_000 / 2.0
    if body.start[0] == body.end[0]:
        x, low = body.start[0], min(body.start[1], body.end[1])
        return (x + offset, unchecked_i32(low + position)), (
            x - offset,
            unchecked_i32(low + position + 400_000),
        )
    y, low = body.start[1], min(body.start[0], body.end[0])
    return (unchecked_i32(low + position), y + offset), (
        unchecked_i32(low + position + 400_000),
        y - offset,
    )
