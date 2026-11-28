"""Native wire, bus-entry and editor junction realization."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from msgspec.structs import replace

from altium_monkey.altium_record_sch__bus import AltiumSchBus
from altium_monkey.altium_record_sch__bus_entry import AltiumSchBusEntry
from altium_monkey.altium_record_sch__junction import AltiumSchJunction
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey.altium_record_types import LineStyle, LineWidth

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_connections import (
    EditorConnections,
    ElectricalSource,
    NativePoint,
    hot_spots,
    native_point,
)
from ._producer_shape_native import _realize, _stroke
from ._producer_pin import solid_brush
from ._producer_sheet import (
    _NATIVE_ZOOM,
    _f32,
    _native_line,
    _native_point_storage,
    _project,
)

if TYPE_CHECKING:
    from ._diagnostics import SchPaintDiagnostic

_WIRE_WIDTHS = (0, 100_000, 300_000, 500_000)
_BUS_WIDTHS = (200_000, 300_000, 500_000, 700_000)
_JUNCTION_RADII = {0: 200_000, 1: 300_000, 2: 500_000, 3: 1_000_000}


@dataclass(frozen=True, slots=True)
class EffectiveJunctionColors:
    """Explicit ordinary colors after document-level color transformations."""

    wire_color: dto.Color
    bus_color: dto.Color


@dataclass(frozen=True, slots=True)
class EffectiveJunctionSettings:
    """Explicit native display flags and minimum radii in internal units."""

    wire_display: bool
    bus_display: bool
    wire_radius_min: int
    bus_radius_min: int
    manual_display: bool | None = None
    manual_radius: int | None = None
    manual_color: dto.Color | None = None


def native_stroke(width: int, color: int) -> dto.Stroke:
    """Use the accepted pen realization with a native width."""
    base = _stroke(LineWidth.SMALLEST, color, LineStyle.SOLID, "round")
    transformed = _f32(width * _NATIVE_ZOOM)
    return replace(
        base,
        transformed_width_mil=transformed / STORAGE_UNITS_PER_MIL,
        realized_width_mil=max(1.0, transformed) / STORAGE_UNITS_PER_MIL,
    )


def emit_native_line(
    builder: SceneBuilder, start: NativePoint, end: NativePoint, stroke: dto.Stroke
) -> None:
    _native_line(builder, start, end, stroke)


def _native_wire_mask_bits(
    points: Sequence[NativePoint],
    masks: Sequence[tuple[int, int, int, int]],
) -> list[bool]:
    bits: list[bool] = []
    for start, end in zip(points, points[1:]):
        if start == end:
            continue
        bits.append(
            any(
                left < start[0] < right
                and bottom < start[1] < top
                and left < end[0] < right
                and bottom < end[1] < top
                for left, bottom, right, top in masks
            )
        )
    return bits


def _native_wire_runs(
    count: int, bits: Sequence[bool]
) -> Iterator[tuple[range, bool]]:
    def _bit(one_based: int) -> bool:
        return bits[one_based - 1] if 1 <= one_based <= len(bits) else False

    start = 0
    index = 1
    current = _bit(1)
    while index < count:
        nxt = _bit(index + 1)
        changed = _bit(index) != nxt
        stop = index + 1
        index += 1
        if changed:
            if stop - start > 1:
                yield range(start, stop), current
            start = stop - 1
            current = nxt
    if count - start > 1:
        yield range(start, count), current


def emit_wire(
    builder: SceneBuilder,
    source: AltiumSchWire | AltiumSchBusEntry,
    *,
    effective_color: int | None = None,
    masks: Sequence[tuple[int, int, int, int]] = (),
    masked_color: int | None = None,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> None:
    """Retain Altium's normal wire drawing's whole polyline and the separate bus width
    table."""
    if isinstance(source, AltiumSchBusEntry):
        pen = native_stroke(
            _WIRE_WIDTHS[int(source.line_width)],
            int(source.color or 0) if effective_color is None else effective_color,
        )
        emit_native_line(
            builder, native_point(source.location), native_point(source.corner), pen
        )
        return
    if source.underline_color and _svg_diagnostics is not None:
        from ._diagnostics import SchPaintDiagnostic

        _svg_diagnostics.append(
            SchPaintDiagnostic(
                "warning",
                "wire_underline_unrendered",
                _source_object=source,
            )
        )
    if len(source.points) < 2:
        return
    widths = _BUS_WIDTHS if isinstance(source, AltiumSchBus) else _WIRE_WIDTHS
    width = widths[int(source.line_width)]
    if (
        effective_color is None
        and masked_color is not None
        and masks
        and type(source) in (AltiumSchWire, AltiumSchBus)
    ):
        native_pts = tuple(native_point(point) for point in source.points)
        bits = _native_wire_mask_bits(native_pts, masks)
        if any(bits):
            base_color = int(source.color or 0)
            runs = tuple(_native_wire_runs(len(source.points), bits))
            projected = tuple(
                _project(_native_point_storage(*pt)) for pt in native_pts
            )
            for run, is_masked in runs:
                pen = native_stroke(width, masked_color if is_masked else base_color)
                builder.check_draw_packet(
                    (
                        dto.DrawLines(
                            points_mil=[], stroke=pen, source=None, extensions={}
                        ),
                    ),
                    point_count=len(run),
                    has_bounds=True,
                )
                builder.polyline(projected[run.start : run.stop], pen)
            return
    pen = native_stroke(
        width,
        int(source.color or 0) if effective_color is None else effective_color,
    )
    builder.check_draw_packet(
        (dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),),
        point_count=len(source.points),
        has_bounds=True,
    )
    points = tuple(
        _project(_native_point_storage(*native_point(point))) for point in source.points
    )
    builder.polyline(points, pen)


def emit_junction_body(builder: SceneBuilder, source: AltiumSchJunction) -> None:
    """Draw the persisted Junction body independently of connection status."""
    radius = _JUNCTION_RADII.get(source.size)
    if radius is None:
        raise SchPaintRenderError("render", "unsupported_direct_junction_size")
    color = int(source.color or 0)
    fill = dto.FillPaint(brush=solid_brush(color))
    stroke = dto.StrokePaint(stroke=native_stroke(0, color))
    builder.check_draw_packet(
        tuple(
            dto.DrawRoundedRectangle(
                rect_mil=[],
                radius_x_mil=0.0,
                radius_y_mil=0.0,
                paint=paint,
                source=None,
                extensions={},
            )
            for paint in (fill, stroke)
        ),
        point_count=8,
        has_bounds=True,
    )
    # Altium's junction drawing uses its stored size for the body; the document's
    # manual connection-status pass has separate preference and topology rules.
    rect, radii = _realize(
        native_point(source.location), (radius, radius), (radius, radius)
    )
    builder.rectangle(rect, fill, radius_mil=radii)
    builder.rectangle(rect, stroke, radius_mil=radii)


def emit_manual_junction_status(
    builder: SceneBuilder,
    connections: EditorConnections,
    settings: EffectiveJunctionSettings | None,
    *,
    optimized: bool,
) -> None:
    """Draw the document-root manual status pass before document items."""
    if optimized or (settings is not None and settings.manual_display is False):
        return
    for point in connections.manual_junctions():
        radius, color = _manual_junction_operands(settings)
        _emit_manual_junction_circle(builder, point, radius, color)


def _manual_junction_operands(
    settings: EffectiveJunctionSettings | None,
) -> tuple[int, dto.Color]:
    if (
        settings is None
        or settings.manual_display is not True
        or settings.manual_radius not in _JUNCTION_RADII.values()
        or settings.manual_color is None
    ):
        raise SchPaintRenderError("render", "missing_manual_junction_settings_context")
    assert settings.manual_radius is not None
    return settings.manual_radius, settings.manual_color


def _emit_manual_junction_circle(
    builder: SceneBuilder, point: NativePoint, radius: int, color: dto.Color
) -> None:
    paints = (
        dto.FillPaint(brush=dto.SolidBrush(color=color, extensions={})),
        dto.StrokePaint(stroke=replace(native_stroke(0, 0), color=color)),
    )
    builder.check_draw_packet(
        tuple(
            dto.DrawRoundedRectangle(
                rect_mil=[],
                radius_x_mil=0.0,
                radius_y_mil=0.0,
                paint=paint,
                source=None,
                extensions={},
            )
            for paint in paints
        ),
        point_count=8,
        has_bounds=True,
    )
    rect, radii = _realize(point, (radius, radius), (radius, radius))
    for paint in paints:
        builder.rectangle(rect, paint, radius_mil=radii)


def emit_junctions(
    builder: SceneBuilder,
    source: ElectricalSource,
    connections: EditorConnections,
    *,
    junction_colors: EffectiveJunctionColors | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
) -> None:
    """Append InternalDraw's ordered wire-then-bus hotspot suffix."""
    emit_junction_points(
        builder,
        hot_spots(source),
        connections,
        junction_colors=junction_colors,
        junction_settings=junction_settings,
    )


def emit_junction_points(
    builder: SceneBuilder,
    points: Iterable[NativePoint],
    connections: EditorConnections,
    *,
    junction_colors: EffectiveJunctionColors | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
) -> None:
    """Append junctions for the caller's ordered native hotspot occurrences."""
    for point in points:
        if junction_settings is None or junction_settings.wire_display:
            _emit_junction(
                builder,
                point,
                connections,
                bus=False,
                junction_colors=junction_colors,
                radius_min=(
                    None
                    if junction_settings is None
                    else junction_settings.wire_radius_min
                ),
            )
        if junction_settings is None or junction_settings.bus_display:
            _emit_junction(
                builder,
                point,
                connections,
                bus=True,
                junction_colors=junction_colors,
                radius_min=(
                    None
                    if junction_settings is None
                    else junction_settings.bus_radius_min
                ),
            )


def _emit_junction(
    builder: SceneBuilder,
    point: NativePoint,
    connections: EditorConnections,
    *,
    bus: bool,
    junction_colors: EffectiveJunctionColors | None = None,
    radius_min: int | None = None,
) -> None:
    state = connections.junction(point, bus=bus)
    if state is None or state.manual or state.count < 3:
        return
    if junction_colors is None:
        raise SchPaintRenderError("render", "missing_junction_color_context")
    color = junction_colors.bus_color if bus else junction_colors.wire_color
    widths = _BUS_WIDTHS if bus else _WIRE_WIDTHS
    # Altium's painter reads the default preferences' Zero/Small junction
    # sizes, without halving them.
    radius = max(
        (300_000 if bus else 200_000) if radius_min is None else radius_min,
        widths[state.size],
    )
    rect, radii = _realize(point, (radius, radius), (radius, radius))
    # Native pen geometry is independent of its temporary helper color. Replace
    # only that field with the already-effective color; never blend it again.
    pen = replace(native_stroke(0, 0), color=color)
    builder.automatic_junction(
        rect,
        radii,
        dto.FillPaint(brush=dto.SolidBrush(color=color, extensions={})),
        dto.StrokePaint(stroke=pen),
    )
