"""A panel's copies as IPC-2581 ``StepRepeat`` rows.

A copy is its step turned by ``angle`` about the step's datum, then mirrored,
then set with its datum at ``x``, ``y`` from the parent step's datum; the angle
of a mirrored copy is ``(360 - rotation) % 360``, as Altium's board repeat
and step repeat read it. Every step's datum is its board's 0, 0.

Copies that form an axis-aligned grid are one ``StepRepeat``; others, such as
the copies of an array turned by an angle that is not a multiple of 90
degrees, are one ``StepRepeat`` each. The schema's ``angleType`` holds three
digits, two after the point; the copies of an array at any other angle have
no row.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal

from altium_monkey.geom.affine_semantic_kernel import affine_determinant
from altium_monkey.geom.generated import GeomAffine2D

# Copies whose datums lie within this of a grid's nodes are that grid.
_GRID_TOLERANCE_NM = 0.5
# An angle within this of its two-decimal form is that form.
_ANGLE_TOLERANCE_DEGREES = 1e-9
_ANGLE_DIGITS = 3


@dataclass(frozen=True)
class StepRepeatRow:
    """One IPC-2581 ``StepRepeat``: ``nx`` by ``ny`` copies of a step, the
    number in each direction with the first included, as IPC-2581 defines
    them (Altium writes the copies less one); the first copy has its datum
    at ``x``, ``y`` from the parent's datum, the rest ``dx`` and ``dy`` apart
    (board nanometres)."""

    step_key: str
    x_nm: int
    y_nm: int
    nx: int
    ny: int
    dx_nm: int
    dy_nm: int
    angle: str
    mirror: bool


def repeat_rows(
    placements: list[object], step_key: str
) -> tuple[StepRepeatRow, ...] | None:
    """The step repeats that place a group of copies (each placed by a
    ``GeomAffine2D``): one row for an axis-aligned grid, one per copy
    otherwise; None where the schema cannot hold their angle."""

    transforms = [p for p in placements if isinstance(p, GeomAffine2D)]
    angle = angle_text(transforms[0])
    if angle is None:
        return None
    mirror = affine_determinant(transforms[0]) < 0.0
    datums = [(transform.tx, transform.ty) for transform in transforms]
    grid = _grid(datums)
    if grid is not None:
        x, y, nx, ny, dx, dy = grid
        return (
            StepRepeatRow(
                step_key,
                round(x),
                round(y),
                nx,
                ny,
                round(dx),
                round(dy),
                angle,
                mirror,
            ),
        )
    return tuple(
        StepRepeatRow(step_key, round(x), round(y), 1, 1, 0, 0, angle, mirror)
        for x, y in datums
    )


def angle_text(transform: GeomAffine2D) -> str | None:
    """The ``StepRepeat`` angle of a copy placed by ``transform``, as the
    schema's ``angleType`` writes it, or None when it cannot hold it.

    A copy is turned, then mirrored: ``M R(angle)`` with ``M = diag(-1, 1)``
    when mirrored, so the angle is ``atan2(b, d)`` either way.
    """

    degrees = math.degrees(math.atan2(transform.b, transform.d)) % 360.0
    quantized = Decimal(repr(degrees)).quantize(Decimal("0.01"), ROUND_HALF_EVEN)
    if abs(float(quantized) - degrees) > _ANGLE_TOLERANCE_DEGREES:
        return None
    if quantized >= 360:
        quantized -= 360
    text = format(quantized.normalize(), "f")
    if len(text.replace(".", "").lstrip("0")) > _ANGLE_DIGITS:
        return None
    return text


def _grid(
    points: list[tuple[float, float]],
) -> tuple[float, float, int, int, float, float] | None:
    """The axis-aligned grid the points are, from its lowest, leftmost node
    (``x``, ``y``, ``nx``, ``ny``, ``dx``, ``dy``), counting its columns and
    rows, or None."""

    xs = _levels([x for x, _ in points])
    ys = _levels([y for _, y in points])
    if len(xs) * len(ys) != len(points):
        return None
    dx = _pitch(xs)
    dy = _pitch(ys)
    if dx is None or dy is None:
        return None
    nodes = {(_level_index(xs, x), _level_index(ys, y)) for x, y in points}
    if len(nodes) != len(points):
        return None
    return xs[0], ys[0], len(xs), len(ys), dx, dy


def _levels(values: list[float]) -> list[float]:
    levels: list[float] = []
    for value in sorted(values):
        if not levels or value - levels[-1] > _GRID_TOLERANCE_NM:
            levels.append(value)
    return levels


def _level_index(levels: list[float], value: float) -> int:
    return min(range(len(levels)), key=lambda index: abs(levels[index] - value))


def _pitch(levels: list[float]) -> float | None:
    if len(levels) == 1:
        return 0.0
    pitch = (levels[-1] - levels[0]) / (len(levels) - 1)
    if all(
        abs(level - (levels[0] + index * pitch)) <= _GRID_TOLERANCE_NM
        for index, level in enumerate(levels)
    ):
        return pitch
    return None


__all__ = ("StepRepeatRow", "angle_text", "repeat_rows")
