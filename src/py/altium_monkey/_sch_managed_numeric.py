"""Managed integer and GDI+ numeric staging helpers."""

from __future__ import annotations

import math
import struct

_DEGREES_TO_RADIANS = struct.unpack("<f", struct.pack("<I", 0x3C8EFA35))[0]


def managed_f32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", value))[0]


def abs_safe_i32(value: int) -> int:
    return (1 << 31) - 1 if value == -(1 << 31) else abs(value)


def unchecked_i32(value: int) -> int:
    return ((value + (1 << 31)) % (1 << 32)) - (1 << 31)


def unchecked_i16(value: int) -> int:
    """An unchecked (short) cast, as Altium's short-integer read does."""
    return ((value + (1 << 15)) % (1 << 16)) - (1 << 15)


def split_coord_toward_zero(value: int) -> tuple[int, int]:
    """Split a 1/100000 coordinate without flooring negative values."""
    whole = abs(value) // 100_000
    if value < 0:
        whole = -whole
    return whole, value - whole * 100_000


def managed_internal_coord(whole: int, fraction: int) -> int:
    """Rebuild a split coordinate with unchecked managed Int32 arithmetic."""
    return unchecked_i32(whole * 100_000 + fraction)


def managed_gdi_rotate_translate(
    point: tuple[int, int],
    origin: tuple[int, int],
    angle_degrees: float,
) -> tuple[int, int]:
    """Mirror GDI+ Matrix float staging for Altium endpoint markers."""
    sine, cosine = managed_rotation_sin_cos(angle_degrees)
    local_x = _down_f32(float(point[0]))
    local_y = _down_f32(float(point[1]))
    translation_x = managed_f32(float(origin[0]))
    translation_y = managed_f32(float(origin[1]))
    x = _down_add(
        _down_add(
            _down_multiply(local_x, cosine),
            _down_multiply(local_y, -sine),
        ),
        translation_x,
    )
    y = _down_add(
        _down_add(
            _down_multiply(local_x, sine),
            _down_multiply(local_y, cosine),
        ),
        translation_y,
    )
    return _gdi_integer(x), _gdi_integer(y)


def managed_rotation_sin_cos(angle_degrees: float) -> tuple[float, float]:
    """Stage a managed FLOAT angle without changing OS rounding modes."""
    angle = managed_f32(angle_degrees)
    radians = _down_multiply(angle, _DEGREES_TO_RADIANS)
    return _down_f32(math.sin(radians)), _down_f32(math.cos(radians))


def _down_multiply(first: float, second: float) -> float:
    return _down_f32(first * second)


def _down_add(first: float, second: float) -> float:
    # TwoSum retains the signed residue when binary64 loses a tiny addend.
    # Inputs are staged binary32; their binary64 sum cannot overflow.
    total = first + second
    virtual_second = total - first
    residue = (first - (total - virtual_second)) + (second - virtual_second)
    nearest = managed_f32(total)
    if nearest > total or (nearest == total and residue < 0.0):
        return _next_down_f32(nearest)
    return nearest


def _down_f32(value: float) -> float:
    nearest = managed_f32(value)
    return _next_down_f32(nearest) if nearest > value else nearest


def _next_down_f32(value: float) -> float:
    if math.isnan(value) or value == -math.inf:
        return value
    if value == 0.0:
        return struct.unpack("<f", struct.pack("<I", 0x80000001))[0]
    bits = struct.unpack("<I", struct.pack("<f", value))[0]
    bits = bits - 1 if value > 0.0 else bits + 1
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def _gdi_integer(value: float) -> int:
    rounded = math.floor(value + 0.5)
    if rounded < -(1 << 31) or rounded > (1 << 31) - 1:
        return -(1 << 31)
    return rounded
