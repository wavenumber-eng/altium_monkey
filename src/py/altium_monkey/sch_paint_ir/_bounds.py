"""Canonical analytic control bounds for schematic Paint IR a0."""

from __future__ import annotations

import math
from dataclasses import dataclass

from altium_monkey.altium_schematic_contract import (
    SchematicContractError,
    pointer_child,
)

from .generated import models as dto


type _Affine = tuple[float, float, float, float, float, float]
type _Bounds = tuple[float, float, float, float]
_IDENTITY: _Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_TOLERANCE = 5e-8


@dataclass(slots=True)
class _GroupBounds:
    occurrence_id: str
    calculated: _Bounds | None = None


def validate_bounds(document: dto.SchPaintDocumentA0) -> None:
    """Recompute and validate every group and document analytic bound."""
    document_bounds, group_bounds = calculate_bounds(document.commands)
    _require_bounds(
        document.geometry_bounds_mil, document_bounds, "/geometry_bounds_mil"
    )
    for index, command in enumerate(document.commands):
        if isinstance(command, dto.BeginGroup):
            _require_bounds(
                command.bounds_mil,
                group_bounds[command.occurrence_id],
                f"{pointer_child('/commands', index)}/bounds_mil",
            )


def calculate_bounds(
    commands: list[dto.Command],
) -> tuple[dto.RectMil | None, dict[str, dto.RectMil | None]]:
    """Calculate document and group analytic control bounds."""
    transform = _IDENTITY
    transforms: list[_Affine] = []
    groups: list[_GroupBounds] = []
    results: dict[str, dto.RectMil | None] = {}
    document_bounds: _Bounds | None = None
    for command in commands:
        if isinstance(command, dto.BeginGroup):
            groups.append(_GroupBounds(command.occurrence_id))
        elif isinstance(command, dto.EndGroup):
            frame = groups.pop()
            results[frame.occurrence_id] = _rect(frame.calculated)
        elif isinstance(command, dto.PushTransform):
            transforms.append(transform)
            values = command.transform
            transform = _compose(
                (values[0], values[1], values[2], values[3], values[4], values[5]),
                transform,
            )
        elif isinstance(command, dto.PopTransform):
            transform = transforms.pop()
        else:
            draw_bounds = _draw_bounds(command, transform)
            if draw_bounds is not None:
                document_bounds = _union(document_bounds, draw_bounds)
                for frame in groups:
                    frame.calculated = _union(frame.calculated, draw_bounds)
    return _rect(document_bounds), results


def _rect(bounds: _Bounds | None) -> dto.RectMil | None:
    return None if bounds is None else list(bounds)


def _draw_bounds(command: dto.Command, transform: _Affine) -> _Bounds | None:
    if isinstance(command, dto.DrawLines):
        return _point_bounds(command.points_mil, transform)
    if isinstance(command, dto.DrawPolygons):
        return _point_bounds(
            [point for figure in command.figures_mil for point in figure], transform
        )
    if isinstance(command, dto.DrawText):
        return _point_bounds([command.anchor_mil], transform)
    if isinstance(command, dto.DrawImage):
        return _point_bounds(_rect_corners(command.destination_mil), transform)
    if isinstance(command, (dto.DrawEllipse, dto.DrawArc)):
        return _curve_bounds(command, transform)
    if isinstance(command, dto.DrawRoundedRectangle):
        return _rounded_rectangle_bounds(command, transform)
    return None


def _curve_bounds(
    command: dto.DrawEllipse | dto.DrawArc, transform: _Affine
) -> _Bounds | None:
    if isinstance(command, dto.DrawArc):
        if command.sweep_degree == 0.0:
            return None
        start, sweep = command.start_degree, command.sweep_degree
    else:
        start, sweep = 0.0, 360.0
    return _ellipse_arc_bounds(
        command.center_mil,
        command.width_mil / 2.0,
        command.height_mil / 2.0,
        start,
        sweep,
        transform,
    )


def _rounded_rectangle_bounds(
    command: dto.DrawRoundedRectangle, transform: _Affine
) -> _Bounds:
    left, bottom, right, top = command.rect_mil
    rx, ry = command.radius_x_mil, command.radius_y_mil
    corners = (
        ((right - rx, bottom + ry), -90.0),
        ((right - rx, top - ry), 0.0),
        ((left + rx, top - ry), 90.0),
        ((left + rx, bottom + ry), 180.0),
    )
    result: _Bounds | None = _point_bounds(
        [
            [left + rx, bottom],
            [right - rx, bottom],
            [right, bottom + ry],
            [right, top - ry],
            [right - rx, top],
            [left + rx, top],
            [left, top - ry],
            [left, bottom + ry],
        ],
        transform,
    )
    for center, start in corners:
        result = _union(
            result,
            _ellipse_arc_bounds(center, rx, ry, start, 90.0, transform),
        )
    if result is None:
        raise RuntimeError("rounded rectangle produced no analytic points")
    return result


def _ellipse_arc_bounds(
    center: dto.PointMil | tuple[float, float],
    rx: float,
    ry: float,
    start: float,
    sweep: float,
    transform: _Affine,
) -> _Bounds:
    angles = [start, start + sweep]
    angles.extend(_extrema_angles(rx, ry, transform))
    admitted = [angle for angle in angles if _angle_on_sweep(angle, start, sweep)]
    points = [
        [
            center[0] + rx * math.cos(math.radians(angle)),
            center[1] + ry * math.sin(math.radians(angle)),
        ]
        for angle in admitted
    ]
    result = _point_bounds(points, transform)
    if result is None:
        raise RuntimeError("ellipse or arc produced no analytic points")
    return result


def _extrema_angles(rx: float, ry: float, transform: _Affine) -> list[float]:
    m11, m12, m21, m22, _dx, _dy = transform
    x_angle = math.degrees(math.atan2(ry * m21, rx * m11))
    y_angle = math.degrees(math.atan2(ry * m22, rx * m12))
    return [x_angle, x_angle + 180.0, y_angle, y_angle + 180.0]


def _angle_on_sweep(angle: float, start: float, sweep: float) -> bool:
    if abs(sweep) == 360.0:
        return True
    if sweep >= 0.0:
        return (angle - start) % 360.0 <= sweep
    return (start - angle) % 360.0 <= -sweep


def _point_bounds(points: list[dto.PointMil], transform: _Affine) -> _Bounds | None:
    transformed = [_transform_point(point, transform) for point in points]
    if not transformed:
        return None
    xs = [point[0] for point in transformed]
    ys = [point[1] for point in transformed]
    return min(xs), min(ys), max(xs), max(ys)


def _rect_corners(rect: dto.RectMil) -> list[dto.PointMil]:
    left, bottom, right, top = rect
    return [[left, bottom], [right, bottom], [right, top], [left, top]]


def _transform_point(point: dto.PointMil, affine: _Affine) -> tuple[float, float]:
    x, y = point
    m11, m12, m21, m22, dx, dy = affine
    return x * m11 + y * m21 + dx, x * m12 + y * m22 + dy


def _compose(pushed: _Affine, current: _Affine) -> _Affine:
    p11, p12, p21, p22, pdx, pdy = pushed
    c11, c12, c21, c22, cdx, cdy = current
    return (
        p11 * c11 + p12 * c21,
        p11 * c12 + p12 * c22,
        p21 * c11 + p22 * c21,
        p21 * c12 + p22 * c22,
        pdx * c11 + pdy * c21 + cdx,
        pdx * c12 + pdy * c22 + cdy,
    )


def _union(left: _Bounds | None, right: _Bounds | None) -> _Bounds | None:
    if left is None:
        return right
    if right is None:
        return left
    return (
        min(left[0], right[0]),
        min(left[1], right[1]),
        max(left[2], right[2]),
        max(left[3], right[3]),
    )


def _require_bounds(
    serialized: dto.RectMil | None, calculated: dto.RectMil | None, path: str
) -> None:
    if serialized is None or calculated is None:
        if serialized is not None or calculated is not None:
            raise SchematicContractError(
                "invariant", path, "bounds nullability differs from analytic geometry"
            )
        return
    for expected, actual in zip(serialized, calculated, strict=True):
        if abs(expected - actual) > _TOLERANCE:
            raise SchematicContractError(
                "invariant", path, "bounds differ from analytic geometry"
            )


__all__ = ("calculate_bounds", "validate_bounds")
