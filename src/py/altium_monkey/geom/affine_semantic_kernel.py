"""Canonical 2D affine semantic-kernel helpers."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Protocol, TypeVar, cast

from altium_monkey.geom.coordinate import Coordinate2D
from altium_monkey.geom.geom_bounds2d import GeomBounds2D
from altium_monkey.geom.geom_affine2d import GeomAffine2D


AFFINE_SIMILARITY_COEFFICIENT_ABS_TOLERANCE = 1e-9
AFFINE_DETERMINANT_SINGULARITY_ABS_TOLERANCE = 1e-12
AFFINE_MAX_EXACT_INTEGER = 1 << 53
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
AFFINE_ORIENTATION_PRESERVED = "orientation_preserved"
AFFINE_ORIENTATION_REFLECTED = "orientation_reflected"
AFFINE_ORIENTATION_SINGULAR = "singular"


class Affine2DLike(Protocol):
    """Structural affine contract used by ``GeomAffine2D`` and wrappers."""

    a: float
    b: float
    c: float
    d: float
    tx: float
    ty: float


_AffineT = TypeVar("_AffineT", bound=Affine2DLike)


def affine_identity() -> GeomAffine2D:
    return GeomAffine2D(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def affine_translation(tx: float, ty: float) -> GeomAffine2D:
    _require_finite_values("translation", tx, ty)
    return GeomAffine2D(1.0, 0.0, 0.0, 1.0, float(tx), float(ty))


def affine_scale(sx: float, sy: float) -> GeomAffine2D:
    _require_finite_values("scale", sx, sy)
    return GeomAffine2D(float(sx), 0.0, 0.0, float(sy), 0.0, 0.0)


def affine_rotation_degrees(angle_deg: float) -> GeomAffine2D:
    _require_finite_values("rotation angle", angle_deg)
    radians = math.radians(angle_deg)
    cosine = math.cos(radians)
    sine = math.sin(radians)
    return GeomAffine2D(cosine, sine, -sine, cosine, 0.0, 0.0)


def bounds_from_extents(min_x: int, min_y: int, max_x: int, max_y: int) -> GeomBounds2D:
    return GeomBounds2D(
        Coordinate2D(int(min_x), int(min_y)),
        Coordinate2D(int(max_x), int(max_y)),
    )


def affine_compose(parent: _AffineT, child: Affine2DLike) -> _AffineT:
    """Return ``parent * child`` using the canonical column-vector layout."""

    _require_finite_transform(parent)
    _require_finite_transform(child)
    constructor = cast(
        "Callable[[float, float, float, float, float, float], _AffineT]",
        type(parent),
    )
    result = constructor(
        (parent.a * child.a) + (parent.c * child.b),
        (parent.b * child.a) + (parent.d * child.b),
        (parent.a * child.c) + (parent.c * child.d),
        (parent.b * child.c) + (parent.d * child.d),
        (parent.a * child.tx) + (parent.c * child.ty) + parent.tx,
        (parent.b * child.tx) + (parent.d * child.ty) + parent.ty,
    )
    _require_finite_transform(result)
    return result


def affine_transform_point(
    xform: Affine2DLike,
    point: Coordinate2D,
) -> Coordinate2D:
    """Apply an affine transform to a coordinate using canonical rounding."""

    _require_exact_integer_range(point.x, point.y)
    x, y = affine_transform_xy(xform, float(point.x), float(point.y))
    result = (round(x), round(y))
    _require_i64_result(*result)
    return Coordinate2D(x=result[0], y=result[1])


def affine_transform_xy(
    xform: Affine2DLike,
    x: float,
    y: float,
) -> tuple[float, float]:
    """Apply an affine transform and return exact floating point coordinates."""

    return _affine_apply_xy(xform, float(x), float(y))


def affine_transform_bounds(
    xform: Affine2DLike,
    bounds: GeomBounds2D,
) -> GeomBounds2D:
    """Return the axis-aligned parent-space bounds of transformed local bounds."""

    _require_valid_bounds(bounds)
    _require_exact_integer_range(
        bounds.min.x,
        bounds.min.y,
        bounds.max.x,
        bounds.max.y,
    )
    corners = (
        (bounds.min.x, bounds.min.y),
        (bounds.min.x, bounds.max.y),
        (bounds.max.x, bounds.min.y),
        (bounds.max.x, bounds.max.y),
    )
    transformed = [affine_transform_xy(xform, float(x), float(y)) for x, y in corners]
    xs = [x for x, _y in transformed]
    ys = [y for _x, y in transformed]
    result = (
        math.floor(min(xs)),
        math.floor(min(ys)),
        math.ceil(max(xs)),
        math.ceil(max(ys)),
    )
    _require_i64_result(*result)
    return bounds_from_extents(*result)


def affine_contains_point(
    xform: Affine2DLike,
    local_bounds: GeomBounds2D,
    parent_point: Coordinate2D,
    *,
    tolerance_nm: float = 0.0,
    determinant_tolerance: float = AFFINE_DETERMINANT_SINGULARITY_ABS_TOLERANCE,
) -> bool:
    """Return whether a parent-space point falls inside transformed local bounds."""

    _require_valid_bounds(local_bounds)
    _require_exact_integer_range(
        local_bounds.min.x,
        local_bounds.min.y,
        local_bounds.max.x,
        local_bounds.max.y,
        parent_point.x,
        parent_point.y,
    )
    try:
        inverse = affine_inverse(
            xform,
            determinant_tolerance=determinant_tolerance,
        )
    except ValueError:
        return False
    local_x, local_y = affine_transform_xy(
        inverse,
        float(parent_point.x),
        float(parent_point.y),
    )
    tolerance = max(0.0, float(tolerance_nm))
    return (
        float(local_bounds.min.x) - tolerance
        <= local_x
        <= float(local_bounds.max.x) + tolerance
        and float(local_bounds.min.y) - tolerance
        <= local_y
        <= float(local_bounds.max.y) + tolerance
    )


def affine_inverse(
    xform: _AffineT,
    *,
    determinant_tolerance: float = AFFINE_DETERMINANT_SINGULARITY_ABS_TOLERANCE,
) -> _AffineT:
    """Return the inverse affine transform or fail closed for singular input."""

    _require_finite_transform(xform)
    determinant = affine_determinant(xform)
    _require_finite_values("affine determinant", determinant)
    if abs(determinant) <= max(0.0, float(determinant_tolerance)):
        msg = "geom.affine2d transform is singular under determinant tolerance"
        raise ValueError(msg)
    constructor = cast(
        "Callable[[float, float, float, float, float, float], _AffineT]",
        type(xform),
    )
    result = constructor(
        xform.d / determinant,
        -xform.b / determinant,
        -xform.c / determinant,
        xform.a / determinant,
        ((xform.c * xform.ty) - (xform.d * xform.tx)) / determinant,
        ((xform.b * xform.tx) - (xform.a * xform.ty)) / determinant,
    )
    _require_finite_transform(result)
    return result


def affine_determinant(xform: Affine2DLike) -> float:
    """Return the 2x2 linear determinant."""

    return (xform.a * xform.d) - (xform.b * xform.c)


def affine_reflection_state(
    xform: Affine2DLike,
    *,
    determinant_tolerance: float = AFFINE_DETERMINANT_SINGULARITY_ABS_TOLERANCE,
) -> str:
    """Classify orientation preservation, reflection, or singular collapse."""

    determinant = affine_determinant(xform)
    if not math.isfinite(determinant) or abs(determinant) <= max(
        0.0, float(determinant_tolerance)
    ):
        return AFFINE_ORIENTATION_SINGULAR
    if determinant < 0.0:
        return AFFINE_ORIENTATION_REFLECTED
    return AFFINE_ORIENTATION_PRESERVED


def affine_is_similarity(
    xform: Affine2DLike,
    *,
    coefficient_tolerance: float = AFFINE_SIMILARITY_COEFFICIENT_ABS_TOLERANCE,
    determinant_tolerance: float = AFFINE_DETERMINANT_SINGULARITY_ABS_TOLERANCE,
) -> bool:
    """Return whether the linear portion is rotation/reflection plus uniform scale."""

    if (
        affine_reflection_state(
            xform,
            determinant_tolerance=determinant_tolerance,
        )
        == AFFINE_ORIENTATION_SINGULAR
    ):
        return False
    scale = max(
        abs(float(xform.a)),
        abs(float(xform.b)),
        abs(float(xform.c)),
        abs(float(xform.d)),
        1.0,
    )
    tolerance = max(0.0, float(coefficient_tolerance)) * scale * scale
    column_dot = (xform.a * xform.c) + (xform.b * xform.d)
    first_norm = (xform.a * xform.a) + (xform.b * xform.b)
    second_norm = (xform.c * xform.c) + (xform.d * xform.d)
    return abs(column_dot) <= tolerance and abs(first_norm - second_norm) <= tolerance


def _affine_apply_xy(
    xform: Affine2DLike,
    x: float,
    y: float,
) -> tuple[float, float]:
    _require_finite_transform(xform)
    _require_finite_values("input point", x, y)
    result = (
        (xform.a * x) + (xform.c * y) + xform.tx,
        (xform.b * x) + (xform.d * y) + xform.ty,
    )
    _require_finite_values("transformed point", *result)
    return result


def _require_valid_bounds(bounds: GeomBounds2D) -> None:
    if bounds.max.x < bounds.min.x or bounds.max.y < bounds.min.y:
        raise ValueError("geom.bounds2d maximum must be component-wise >= minimum")


def _require_exact_integer_range(*values: int) -> None:
    if any(abs(int(value)) > AFFINE_MAX_EXACT_INTEGER for value in values):
        raise ValueError("coordinate exceeds the exact f64 integer range")


def _require_i64_result(*values: int) -> None:
    if any(value < _I64_MIN or value > _I64_MAX for value in values):
        raise ValueError("affine result exceeds signed i64")


def _require_finite_transform(xform: Affine2DLike) -> None:
    _require_finite_values(
        "affine transform", xform.a, xform.b, xform.c, xform.d, xform.tx, xform.ty
    )


def _require_finite_values(label: str, *values: float) -> None:
    if not all(math.isfinite(float(value)) for value in values):
        raise ValueError(f"{label} is not finite")


__all__ = [
    "AFFINE_DETERMINANT_SINGULARITY_ABS_TOLERANCE",
    "AFFINE_MAX_EXACT_INTEGER",
    "AFFINE_ORIENTATION_PRESERVED",
    "AFFINE_ORIENTATION_REFLECTED",
    "AFFINE_ORIENTATION_SINGULAR",
    "AFFINE_SIMILARITY_COEFFICIENT_ABS_TOLERANCE",
    "Affine2DLike",
    "affine_identity",
    "affine_rotation_degrees",
    "affine_scale",
    "affine_translation",
    "affine_compose",
    "affine_contains_point",
    "affine_determinant",
    "affine_inverse",
    "affine_is_similarity",
    "affine_reflection_state",
    "affine_transform_bounds",
    "affine_transform_point",
    "affine_transform_xy",
    "bounds_from_extents",
]
