"""Direct native realization of admitted schematic IEEE symbols."""

from __future__ import annotations

from dataclasses import dataclass

from msgspec.structs import replace

from altium_monkey._sch_managed_numeric import managed_internal_coord
from altium_monkey.altium_record_sch__ieee_symbol import AltiumSchIeeeSymbol
from altium_monkey.altium_record_types import LineStyle, LineWidth
from altium_monkey.altium_sch_enums import IeeeSymbol, Rotation90

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_pin_symbols import (
    _Arc,
    _Lines,
    _Polygon,
    _emit,
    _normalize_angle,
    _symbol_packet,
)
from ._producer_pin_text import _rotate
from ._producer_shape_native import _NATIVE_WIDTH, _NATIVE_ZOOM, _stroke
from ._producer_sheet import _f32, _native_point_storage

type _Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class PreparedIeee:
    """Bounded native scalar state before prospective output admission."""

    location: _Point
    rotation: Rotation90
    mirrored: bool
    scale: float
    arc: _Arc | None
    pen: dto.Stroke
    symbol: IeeeSymbol
    surface: dto.SolidBrush | None


def prepare_ieee(
    source: AltiumSchIeeeSymbol,
    *,
    surface_color: int | None = None,
    effective_color: int | None = None,
) -> PreparedIeee:
    """Resolve the managed standalone branch without retaining point arrays."""
    if not isinstance(source.symbol, IeeeSymbol) or source.symbol not in (
        IeeeSymbol.AND,
        IeeeSymbol.DOT,
        IeeeSymbol.HIGH_CURRENT,
        IeeeSymbol.INVERTER,
        IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW,
        IeeeSymbol.SCHMITT,
    ):
        raise SchPaintRenderError("render", "unsupported_direct_ieee_symbol")
    if source.orientation not in tuple(Rotation90):
        raise SchPaintRenderError("render", "unsupported_direct_ieee_rotation")
    location = (
        float(managed_internal_coord(source.location.x, source.location.x_frac)),
        float(managed_internal_coord(source.location.y, source.location.y_frac)),
    )
    native_scale = managed_internal_coord(source.scale_factor, source.scale_factor_frac)
    scale = _f32(_f32(_f32(float(native_scale)) * 1.0) / 100_000.0)
    scale = _f32(scale / 10.0)
    diameter = _f32(abs(4_000_000.0 * scale) * _NATIVE_ZOOM)
    if diameter <= 0.0:
        raise SchPaintRenderError("render", "unrepresentable_direct_ieee_scalar")
    arc = None
    if source.symbol is IeeeSymbol.AND:
        start, end = _angles(source.orientation, source.is_mirrored, scale)
        arc = _Arc((0.0, 0.0), (diameter, diameter), start, end)
    elif source.symbol is IeeeSymbol.DOT:
        # Altium's dot symbol: one full arc at the location, both radii 300000.
        dot = _f32(abs(600_000.0 * scale) * _NATIVE_ZOOM)
        turn = int(source.orientation) * 90.0
        arc = _Arc((0.0, 0.0), (dot, dot), _f32(-turn), _f32(-(360.0 + turn)))
    surface = None
    if source.symbol is IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW:
        if surface_color is None:
            raise SchPaintRenderError(
                "render", "unsupported_direct_ieee_surface_context"
            )
        # Altium's symbol graphics use the painter surface, not AreaColor.
        surface = solid_brush(surface_color)
    return PreparedIeee(
        location,
        source.orientation,
        source.is_mirrored,
        scale,
        arc,
        _pen(source, scale, effective_color=effective_color),
        source.symbol,
        surface,
    )


def _pen(
    source: AltiumSchIeeeSymbol,
    scale: float,
    *,
    effective_color: int | None = None,
) -> dto.Stroke:
    width = _NATIVE_WIDTH[int(source.line_width)]
    if scale > 0.0:
        compensated = _f32(_f32(float(width)) / scale)
        if not -(1 << 31) <= compensated < (1 << 31):
            raise SchPaintRenderError("render", "unrepresentable_direct_ieee_pen")
        width = int(compensated)
    stored = _f32(abs(width * scale) * _NATIVE_ZOOM)
    pen = _stroke(
        LineWidth(int(source.line_width)),
        int(source.color or 0) if effective_color is None else effective_color,
        LineStyle.SOLID,
        "round",
    )
    return replace(
        pen,
        transformed_width_mil=stored / STORAGE_UNITS_PER_MIL,
        realized_width_mil=max(1.0, stored) / STORAGE_UNITS_PER_MIL,
    )


def _reflection(start: float, end: float, x: float, y: float) -> _Point:
    # ScaleTransform preserves exact full circles and swaps reflected ends.
    if abs(end - start - 360.0) <= 0.009999999776482582:
        return start, end
    if x < 0.0:
        start, end = _normalize_angle(-start + 180.0), _normalize_angle(-end + 180.0)
    if y < 0.0:
        start, end = _normalize_angle(-start), _normalize_angle(-end)
    return (start, end) if x * y > 0.0 else (end, start)


def _angles(rotation: Rotation90, mirrored: bool, scale: float) -> _Point:
    turn = int(rotation) * 90.0
    start, end = 270.0 + turn, 90.0 + turn
    if mirrored:
        start, end = _reflection(start, end, -1.0, 1.0)
    start, end = _reflection(start, end, scale, scale)
    # InvertYTransform negates both angles without swapping endpoints.
    return _f32(-start), _f32(-end)


def _point(prepared: PreparedIeee, offset: _Point) -> _Point:
    x, y = _rotate(*offset, prepared.rotation)
    if prepared.mirrored:
        x = -x
    # StackTransform applies rotation, mirror, uniform scale, then world.
    return _native_point_storage(
        x * prepared.scale + prepared.location[0],
        y * prepared.scale + prepared.location[1],
    )


def emit_ieee(builder: SceneBuilder, prepared: PreparedIeee) -> None:
    """Admit the complete bounded packet before allocating its native points."""
    if prepared.symbol is IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW:
        _emit_signal_flow(builder, prepared)
        return
    if prepared.symbol is IeeeSymbol.SCHMITT:
        _emit_schmitt(builder, prepared)
        return
    if prepared.symbol is IeeeSymbol.DOT:
        _emit_dot(builder, prepared)
        return
    if prepared.symbol is IeeeSymbol.HIGH_CURRENT:
        _emit_closed_lines(
            builder,
            prepared,
            ((0.0, 0.0), (800_000.0, 400_000.0), (0.0, 800_000.0), (0.0, 0.0)),
        )
        return
    if prepared.arc is None:
        _emit_inverter(builder, prepared)
        return
    brush = solid_brush(0)
    commands, _, _ = _symbol_packet((prepared.arc, _Lines(())), prepared.pen, brush)
    builder.check_draw_packet(commands, point_count=5, has_bounds=True)
    arc = _Arc(
        _point(prepared, (4_000_000.0, 0.0)),
        prepared.arc.size,
        prepared.arc.start,
        prepared.arc.end,
    )
    points = tuple(
        _point(prepared, point)
        for point in (
            (4_000_000.0, 2_000_000.0),
            (0.0, 2_000_000.0),
            (0.0, -2_000_000.0),
            (4_000_000.0, -2_000_000.0),
        )
    )
    _emit(builder, arc, prepared.pen, brush)
    _emit(builder, _Lines(points), prepared.pen, brush)


def _emit_signal_flow(builder: SceneBuilder, prepared: PreparedIeee) -> None:
    # Altium's right-left signal flow symbol fills the triangle, then outlines it.
    assert prepared.surface is not None
    brush = prepared.surface
    commands, _, _ = _symbol_packet(
        (_Polygon((), True), _Polygon((), False)), prepared.pen, brush
    )
    builder.check_draw_packet(commands, point_count=6, has_bounds=True)
    points = tuple(
        _point(prepared, point)
        for point in (
            (1_200_000.0, 800_000.0),
            (0.0, 400_000.0),
            (1_200_000.0, 0.0),
        )
    )
    _emit(builder, _Polygon(points, True), prepared.pen, brush)
    _emit(builder, _Polygon(points, False), prepared.pen, brush)


def _emit_schmitt(builder: SceneBuilder, prepared: PreparedIeee) -> None:
    # Altium's Schmitt symbol emits this single closed seven-point polyline.
    brush = solid_brush(0)
    commands, _, _ = _symbol_packet((_Lines(()),), prepared.pen, brush)
    builder.check_draw_packet(commands, point_count=7, has_bounds=True)
    points = tuple(
        _point(prepared, point)
        for point in (
            (0.0, 0.0),
            (400_000.0, 100_000.0),
            (400_000.0, 700_000.0),
            (1_600_000.0, 800_000.0),
            (1_200_000.0, 700_000.0),
            (1_200_000.0, 100_000.0),
            (0.0, 0.0),
        )
    )
    _emit(builder, _Lines(points), prepared.pen, brush)


def _emit_dot(builder: SceneBuilder, prepared: PreparedIeee) -> None:
    # Altium's symbol drawing draws one full circle at the location.
    assert prepared.arc is not None
    brush = solid_brush(0)
    commands, _, _ = _symbol_packet((prepared.arc,), prepared.pen, brush)
    builder.check_draw_packet(commands, point_count=1, has_bounds=True)
    arc = _Arc(
        _point(prepared, (0.0, 0.0)),
        prepared.arc.size,
        prepared.arc.start,
        prepared.arc.end,
    )
    _emit(builder, arc, prepared.pen, brush)


def _emit_closed_lines(
    builder: SceneBuilder, prepared: PreparedIeee, offsets: tuple[_Point, ...]
) -> None:
    # Altium's line symbol shapes (here the high-current symbol) emit one
    # polyline through the offsets, rotated, mirrored and scaled.
    brush = solid_brush(0)
    commands, _, _ = _symbol_packet((_Lines(()),), prepared.pen, brush)
    builder.check_draw_packet(commands, point_count=len(offsets), has_bounds=True)
    points = tuple(_point(prepared, point) for point in offsets)
    _emit(builder, _Lines(points), prepared.pen, brush)


def _emit_inverter(builder: SceneBuilder, prepared: PreparedIeee) -> None:
    # Altium's symbol drawing emits a closed four-point line.
    brush = solid_brush(0)
    commands, _, _ = _symbol_packet((_Lines(()),), prepared.pen, brush)
    builder.check_draw_packet(commands, point_count=4, has_bounds=True)
    points = tuple(
        _point(prepared, point)
        for point in (
            (0.0, 2_000_000.0),
            (0.0, -2_000_000.0),
            (4_000_000.0, 0.0),
            (0.0, 2_000_000.0),
        )
    )
    _emit(builder, _Lines(points), prepared.pen, brush)
