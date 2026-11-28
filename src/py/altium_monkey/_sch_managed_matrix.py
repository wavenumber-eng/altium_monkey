"""Portable request-owned managed integer-point matrix arithmetic."""

from __future__ import annotations

import struct
from types import TracebackType

from ._sch_managed_numeric import (
    _down_add,
    _down_f32,
    _down_multiply,
    _gdi_integer,
    managed_f32,
    managed_rotation_sin_cos,
    unchecked_i32,
)

type NativePoint = tuple[int, int]
type PointRuns = tuple[tuple[NativePoint, ...], ...]
type _Matrix = tuple[float, float, float, float, float, float]


class NativeMatrixError(RuntimeError):
    """The requested managed matrix operation could not be used."""

    def __init__(self, reason: str, detail: str) -> None:
        self.reason = reason
        super().__init__(detail)


class NativeMatrixSession:
    """Keep one drawing request's lifecycle without native resources."""

    def __init__(self) -> None:
        self._entered = False
        self._active = False

    def __enter__(self) -> NativeMatrixSession:
        if self._entered:
            raise NativeMatrixError(
                "native_matrix_closed", "Session cannot be reopened"
            )
        self._entered = True
        self._active = True
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._active = False

    def transform_runs(
        self,
        origin: NativePoint,
        angle_degrees: int,
        runs: PointRuns,
        *,
        second_translation: tuple[float, float] | None = None,
    ) -> PointRuns:
        self._require_active()
        try:
            matrix = _prepend_translate(_identity(), float(origin[0]), float(origin[1]))
            if second_translation is not None:
                matrix = _prepend_translate(matrix, *second_translation)
            matrix = _prepend_rotate(matrix, float(angle_degrees))
            return _transform_runs(matrix, runs)
        except (ArithmeticError, ValueError, struct.error) as error:
            raise NativeMatrixError("native_matrix_failed", str(error)) from error

    def rotate_at_runs(
        self,
        pivot: NativePoint,
        angle_degrees: int,
        runs: PointRuns,
    ) -> PointRuns:
        self._require_active()
        try:
            x, y = managed_f32(float(pivot[0])), managed_f32(float(pivot[1]))
            matrix = _prepend_translate(_identity(), x, y)
            matrix = _prepend_rotate(matrix, float(angle_degrees))
            matrix = _prepend_translate(matrix, -x, -y)
            return _transform_runs(matrix, runs)
        except (ArithmeticError, ValueError, struct.error) as error:
            raise NativeMatrixError("native_matrix_failed", str(error)) from error

    def _require_active(self) -> None:
        if not self._active:
            raise NativeMatrixError("native_matrix_closed", "Session is not active")


def _identity() -> _Matrix:
    return 1.0, 0.0, 0.0, 1.0, 0.0, 0.0


def _dot(first: float, second: float, third: float, fourth: float) -> float:
    return _down_add(_down_multiply(first, second), _down_multiply(third, fourth))


def _prepend_translate(matrix: _Matrix, x: float, y: float) -> _Matrix:
    a, b, c, d, tx, ty = matrix
    x, y = managed_f32(x), managed_f32(y)
    return (
        a,
        b,
        c,
        d,
        _down_add(_dot(x, a, y, c), tx),
        _down_add(_dot(x, b, y, d), ty),
    )


def _prepend_rotate(matrix: _Matrix, angle: float) -> _Matrix:
    a, b, c, d, tx, ty = matrix
    sine, cosine = managed_rotation_sin_cos(angle)
    return (
        _dot(cosine, a, sine, c),
        _dot(cosine, b, sine, d),
        _dot(-sine, a, cosine, c),
        _dot(-sine, b, cosine, d),
        tx,
        ty,
    )


def _transform_runs(matrix: _Matrix, runs: PointRuns) -> PointRuns:
    return tuple(
        tuple(_transform_point(matrix, point) for point in run) for run in runs
    )


def _transform_point(matrix: _Matrix, point: NativePoint) -> NativePoint:
    a, b, c, d, tx, ty = matrix
    x = _down_f32(float(unchecked_i32(point[0])))
    y = _down_f32(float(unchecked_i32(point[1])))
    return (
        _gdi_integer(_down_add(_dot(x, a, y, c), tx)),
        _gdi_integer(_down_add(_dot(x, b, y, d), ty)),
    )
