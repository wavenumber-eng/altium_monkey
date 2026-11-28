"""Direct native-frame NoERC bodies and source hotspot locations."""

from __future__ import annotations

import math
from typing import assert_never

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey.altium_record_sch__no_erc import AltiumSchNoErc, NoErcSymbol
from altium_monkey.altium_record_sch__polyline import _managed_div

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_pin import local_stroke, solid_brush
from ._producer_shape_native import _realize
from ._producer_sheet import _native_point_storage, _project

type NativePoint = tuple[int, int]
type Point = tuple[float, float]

# Altium's no ERC symbol half lengths and NoERCSymbolThicknesses.
_SYMBOL_NATIVE: dict[NoErcSymbol, tuple[int, int]] = {
    NoErcSymbol.CROSS_THIN: (400_000, 1_000),
    NoErcSymbol.CROSS: (400_000, 50_000),
    NoErcSymbol.CROSS_SMALL: (200_000, 50_000),
    NoErcSymbol.CHECKBOX: (400_000, 50_000),
    NoErcSymbol.TRIANGLE: (266_666, 0),
}


def emit_noerc_body(
    builder: SceneBuilder,
    source: AltiumSchNoErc,
    *,
    effective_color: int | None = None,
) -> None:
    """Emit the ordinary No ERC drawing body in its active source group."""
    location = _location(source)
    length, width = _SYMBOL_NATIVE[source.symbol]
    color = int(source.color or 0) if source.is_active else 0x808080
    if effective_color is not None and source.is_active:
        color = effective_color
    stroke = local_stroke(width / 100_000.0, color)
    match source.symbol:
        case NoErcSymbol.CROSS_THIN | NoErcSymbol.CROSS | NoErcSymbol.CROSS_SMALL:
            _cross(builder, location, stroke, length)
        case NoErcSymbol.CHECKBOX:
            _checkbox(builder, location, stroke, length, int(source.orientation), color)
        case NoErcSymbol.TRIANGLE:
            _triangle(builder, location, stroke, length, int(source.orientation), color)
        case _:
            assert_never(source.symbol)


def noerc_hotspot_points(source: AltiumSchNoErc) -> tuple[NativePoint, ...]:
    """Select the one native location added by HotSpotsFinder for INoERC."""
    return (_location(source),)


def _location(source: AltiumSchNoErc) -> NativePoint:
    point = source.location
    return (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )


def _point(point: NativePoint) -> Point:
    return _project(_native_point_storage(*point))


def _offset(point: NativePoint, x: int, y: int) -> NativePoint:
    return unchecked_i32(point[0] + x), unchecked_i32(point[1] + y)


def _rotate(point: NativePoint, rotation: int, origin: NativePoint) -> NativePoint:
    x = unchecked_i32(point[0] - origin[0])
    y = unchecked_i32(point[1] - origin[1])
    # Altium's point rotation retains Int32 arithmetic at each operation.
    rotated = (
        (x, y),
        (unchecked_i32(-y), x),
        (unchecked_i32(-x), unchecked_i32(-y)),
        (y, unchecked_i32(-x)),
    )[rotation]
    return _offset(origin, *rotated)


def _cross(
    builder: SceneBuilder, location: NativePoint, stroke: dto.Stroke, length: int
) -> None:
    builder.line(
        _point(_offset(location, -length, -length)),
        _point(_offset(location, length, length)),
        stroke,
    )
    builder.line(
        _point(_offset(location, -length, length)),
        _point(_offset(location, length, -length)),
        stroke,
    )


def _checkbox(
    builder: SceneBuilder,
    location: NativePoint,
    stroke: dto.Stroke,
    length: int,
    rotation: int,
    color: int,
) -> None:
    half = _managed_div(length, 2)
    first = _rotate(_offset(location, half, half), rotation, location)
    corner = unchecked_i32(half + length)
    second = _rotate(_offset(location, corner, corner), rotation, location)
    midpoint = (
        _managed_div(unchecked_i32(first[0] + second[0]), 2),
        _managed_div(unchecked_i32(first[1] + second[1]), 2),
    )
    check = _offset(midpoint, -_managed_div(length, 8), -_managed_div(length, 6))
    quarter = _managed_div(length, 4)
    # Altium's check box drawing creates this check after rotating only the box
    # endpoints.
    points = (_offset(check, -quarter, quarter), check, _offset(check, half, half))
    builder.line(_point(location), _point(first), local_stroke(0.1, color))
    _rectangle(builder, first, second, stroke)
    builder.polyline(tuple(_point(point) for point in points), stroke)


def _rectangle(
    builder: SceneBuilder, first: NativePoint, second: NativePoint, stroke: dto.Stroke
) -> None:
    left, top = min(first[0], second[0]), min(first[1], second[1])
    # Rectangle.Right/Bottom wrap again after Altium's rectangle from points.
    right = unchecked_i32(left + _absolute_difference(first[0], second[0]))
    bottom = unchecked_i32(top + _absolute_difference(first[1], second[1]))
    # GeometryGroupContext promotes those endpoints to double before averaging.
    center = ((left + right) / 2.0, (top + bottom) / 2.0)
    extent = (abs(right - left) / 2.0, abs(bottom - top) / 2.0)
    rect, radii = _realize(center, extent, (0.0, 0.0))
    builder.rectangle(rect, dto.StrokePaint(stroke=stroke), radius_mil=radii)


def _absolute_difference(first: int, second: int) -> int:
    difference = unchecked_i32(first - second)
    # Altium's absolute value saturates the only Int32 value whose absolute value
    # overflows.
    return 2**31 - 1 if difference == -(2**31) else abs(difference)


def _triangle(
    builder: SceneBuilder,
    location: NativePoint,
    stroke: dto.Stroke,
    length: int,
    rotation: int,
    color: int,
) -> None:
    distance = int(math.sqrt(3.0) * length)
    first = _rotate(_offset(location, distance, -length), rotation, location)
    second = _rotate(_offset(location, distance, length), rotation, location)
    points = tuple(_point(point) for point in (location, first, second))
    builder.polygon(
        points, dto.PolygonFillPaint(brush=solid_brush(color), fill_rule="alternate")
    )
    builder.polygon(points, dto.StrokePaint(stroke=stroke))
