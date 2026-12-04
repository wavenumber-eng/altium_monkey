"""Exact integer-nm scaled unit formatting for ODB++ v8.1u4 output.

Every numeric field uses an explicit unit domain converter backed by exact
integer arithmetic (round-half-to-even) so output strings have zero float
drift, never emit scientific notation, canonicalize ``-0`` to ``0``, and
reproduce byte-identically across implementations.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from typing import Literal

OdbUnits = Literal["INCH", "MM"]

INCH_NM = 25_400_000
MM_NM = 1_000_000
MIL_NM = 25_400
UM_NM = 1_000
# Copper weight basis in tenths of a nanometre (1 oz/ft^2):
# - Altium basis: 1.378 mil = 35001.2 nm (13780 internal units).
# - IPC-4562 / IPC-2581 basis: 1.37 mil = 34798.0 nm.
ALTIUM_COPPER_OZ_BASIS_TENTH_NM = 350_012
IPC_COPPER_OZ_BASIS_TENTH_NM = 347_980
COPPER_OZ_BASIS_DEN = 10

_POW10: tuple[int, ...] = (
    1,
    10,
    100,
    1_000,
    10_000,
    100_000,
    1_000_000,
    10_000_000,
)
_COORD_SPEC: dict[OdbUnits, tuple[int, int]] = {
    "INCH": (INCH_NM, 7),
    "MM": (MM_NM, 6),
}
_SIZE_SPEC: dict[OdbUnits, tuple[int, int]] = {
    "INCH": (MIL_NM, 4),
    "MM": (UM_NM, 3),
}
_TOOL_THICKNESS_SPEC: dict[OdbUnits, tuple[int, int]] = {
    "INCH": (MIL_NM, 4),
    "MM": (MM_NM, 6),
}


def resolve_odb_units(units: str) -> OdbUnits:
    """Normalize a lower/upper option token into ODB++ ``INCH`` or ``MM``."""

    upper = units.strip().upper()
    if upper == "INCH":
        return "INCH"
    if upper == "MM":
        return "MM"
    raise ValueError(f"unsupported ODB++ units: {units!r}")


def _ticks_50_127(value_nm: int) -> int:
    """Exact half-to-even ``round(value_nm * 50 / 127)`` (odd denominator has no ties)."""

    if value_nm >= 0:
        return (value_nm * 50 + 63) // 127
    return -((-value_nm * 50 + 63) // 127)


def round_div_ticks(value_nm: int, denom: int, decimals: int) -> int:
    """Exact signed half-to-even integer scaling ``round(value_nm * 10**decimals / denom)``."""

    scale = _POW10[decimals] if 0 <= decimals < len(_POW10) else 10**decimals
    neg = value_nm < 0
    num = (-value_nm if neg else value_nm) * scale
    quotient, remainder = divmod(num, denom)
    twice_rem = remainder * 2
    if twice_rem > denom or (twice_rem == denom and (quotient & 1) == 1):
        quotient += 1
    if quotient == 0:
        return 0
    return -quotient if neg else quotient


def format_ticks(ticks: int, decimals: int) -> str:
    """Format a scaled integer tick value as trimmed decimal text without ``-0``."""

    if ticks == 0:
        return "0"
    neg = ticks < 0
    mag = -ticks if neg else ticks
    if decimals <= 0:
        return f"-{mag}" if neg else str(mag)
    scale = _POW10[decimals] if decimals < len(_POW10) else 10**decimals
    int_part, frac_part = divmod(mag, scale)
    if frac_part == 0:
        return f"-{int_part}" if neg else f"{int_part}"
    if neg:
        return f"-{int_part}.{frac_part:0{decimals}d}".rstrip("0")
    return f"{int_part}.{frac_part:0{decimals}d}".rstrip("0")


def round_div_nm(value_nm: int, denom: int, decimals: int) -> str:
    """Format ``value_nm / denom`` using exact integer half-to-even rounding."""

    ticks = round_div_ticks(value_nm, denom, decimals)
    return format_ticks(ticks, decimals)


def coord_ticks(value_nm: int, units: OdbUnits) -> int:
    """Quantize a coordinate in nanometres onto the output coordinate grid."""

    if units == "INCH":
        return (
            (value_nm * 50 + 63) // 127
            if value_nm >= 0
            else -((-value_nm * 50 + 63) // 127)
        )
    return value_nm


def quantized_coord_nm(value_nm: int, units: OdbUnits) -> float:
    """Return the exact nanometre position of ``value_nm`` after grid quantization."""

    if units == "INCH":
        # 1e-7 inch = 2.54 nm exact
        ticks = (
            (value_nm * 50 + 63) // 127
            if value_nm >= 0
            else -((-value_nm * 50 + 63) // 127)
        )
        return ticks * 2.54
    # 1e-6 mm = 1.0 nm exact
    return float(value_nm)


def _format_coord_inch(value_nm: int) -> str:
    if value_nm >= 0:
        ticks = (value_nm * 50 + 63) // 127
        if ticks == 0:
            return "0"
        ip, fp = divmod(ticks, 10_000_000)
        return f"{ip}.{fp:07d}".rstrip("0") if fp else f"{ip}"
    ticks = (-value_nm * 50 + 63) // 127
    if ticks == 0:
        return "0"
    ip, fp = divmod(ticks, 10_000_000)
    return f"-{ip}.{fp:07d}".rstrip("0") if fp else f"-{ip}"


def _format_coord_mm(value_nm: int) -> str:
    if value_nm == 0:
        return "0"
    if value_nm > 0:
        ip, fp = divmod(value_nm, 1_000_000)
        return f"{ip}.{fp:06d}".rstrip("0") if fp else f"{ip}"
    ip, fp = divmod(-value_nm, 1_000_000)
    return f"-{ip}.{fp:06d}".rstrip("0") if fp else f"-{ip}"


def coord_formatter(units: OdbUnits) -> Callable[[int], str]:
    """Return a unit-specialized cached coordinate formatter for hot serialization loops."""

    fn = _format_coord_inch if units == "INCH" else _format_coord_mm
    return lru_cache(maxsize=16384)(fn)


def format_coord(value_nm: int, units: OdbUnits) -> str:
    """Format a coordinate in the ``INCH_MM`` domain (7 dec INCH, 6 dec MM)."""

    if units == "INCH":
        return _format_coord_inch(value_nm)
    return _format_coord_mm(value_nm)


def feature_size_ticks(size_nm: int, units: OdbUnits) -> int:
    """Quantize a feature/tool size in nanometres onto the ``MIL_MICRON`` grid."""

    if units == "INCH":
        return _ticks_50_127(size_nm)
    return size_nm


def format_feature_size_from_ticks(ticks: int, units: OdbUnits) -> str:
    """Format pre-quantized ``MIL_MICRON`` ticks into trimmed decimal text."""

    if units == "INCH":
        return format_ticks(ticks, 4)
    return format_ticks(ticks, 3)


def format_feature_size(size_nm: int, units: OdbUnits) -> str:
    """Format a symbol/tool dimension in the ``MIL_MICRON`` domain."""

    if units == "INCH":
        return format_ticks(_ticks_50_127(size_nm), 4)
    return format_ticks(size_nm, 3)


def format_copper_weight(
    thickness_nm: int,
    units: OdbUnits,
    *,
    weight_oz: float | None = None,
    copper_oz_basis_tenth_nm: int = ALTIUM_COPPER_OZ_BASIS_TENTH_NM,
) -> str:
    """Format copper weight in the ``OZ_MICRON`` domain (oz/ft^2 or microns)."""

    if units == "MM":
        return round_div_nm(thickness_nm, UM_NM, 3)
    if weight_oz is not None:
        scaled = round(weight_oz * 1_000_000)
        return round_div_nm(scaled, 1_000_000, 4)
    return round_div_nm(thickness_nm * COPPER_OZ_BASIS_DEN, copper_oz_basis_tenth_nm, 4)


def format_tool_thickness(thickness_nm: int, units: OdbUnits) -> str:
    """Format ``tools`` ``THICKNESS`` in the ``MIL_MM`` domain."""

    denom, decimals = _TOOL_THICKNESS_SPEC[units]
    return round_div_nm(thickness_nm, denom, decimals)


def format_angle_deg(angle_deg: float) -> str:
    """Format a normalized CW angle in degrees to 4 decimal places."""

    norm = angle_deg % 360.0
    ticks = round(norm * 10_000) % 3_600_000
    return format_ticks(ticks, 4)


__all__ = [
    "ALTIUM_COPPER_OZ_BASIS_TENTH_NM",
    "INCH_NM",
    "IPC_COPPER_OZ_BASIS_TENTH_NM",
    "MIL_NM",
    "MM_NM",
    "OdbUnits",
    "UM_NM",
    "coord_formatter",
    "coord_ticks",
    "feature_size_ticks",
    "format_angle_deg",
    "format_coord",
    "format_copper_weight",
    "format_feature_size",
    "format_feature_size_from_ticks",
    "format_ticks",
    "format_tool_thickness",
    "quantized_coord_nm",
    "resolve_odb_units",
    "round_div_nm",
    "round_div_ticks",
]
