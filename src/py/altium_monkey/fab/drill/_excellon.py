"""Excellon NC drill text in the form Altium writes it.

Metric with leading zeros kept and trailing zeros left out (``METRIC,LZ``,
``;FILE_FORMAT=4:4`` by default). A file holds hits (drilled holes) or routs
(``G00`` to the start, ``M15`` down, ``G01`` moves, ``M16`` up), as Altium's
NC drill files do.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from altium_monkey.fab.geometry.placed import PlacedPoint

Plating = Literal["PLATED", "NON_PLATED"]


@dataclass(frozen=True, slots=True)
class ExcellonFormat:
    """Integer and decimal digits of a millimetre; 4:4 is a 100 nm grid."""

    integer_digits: int = 4
    decimal_digits: int = 4

    @property
    def ticks_per_nm(self) -> float:
        return 10.0**self.decimal_digits / 1e6


@dataclass(frozen=True, slots=True)
class ExcellonHit:
    tool: int
    point: PlacedPoint


@dataclass(frozen=True, slots=True)
class ExcellonRout:
    """A tool path: plunge at the first point, then move through the rest."""

    tool: int
    points: tuple[PlacedPoint, ...]


@dataclass(frozen=True)
class ExcellonFile:
    """One NC drill file: its tools (number, diameter in nm), then its work."""

    format: ExcellonFormat
    tools: tuple[tuple[int, float], ...]
    plating: Plating | None = None
    hits: tuple[ExcellonHit, ...] = ()
    routs: tuple[ExcellonRout, ...] = field(default=())


def _number(value_nm: float, notation: ExcellonFormat) -> str:
    """A coordinate with leading zeros kept and trailing zeros left out."""

    ticks = round(value_nm * notation.ticks_per_nm)
    width = notation.integer_digits + notation.decimal_digits
    digits = f"{abs(ticks):0{width}d}".rstrip("0") or "0"
    return f"-{digits}" if ticks < 0 else digits


def _xy(point: PlacedPoint, notation: ExcellonFormat) -> str:
    return f"X{_number(point[0], notation)}Y{_number(point[1], notation)}"


def _header(file: ExcellonFile) -> list[str]:
    notation = file.format
    lines = [
        "M48",
        f";FILE_FORMAT={notation.integer_digits}:{notation.decimal_digits}",
        "METRIC,LZ",
    ]
    if file.plating is not None:
        lines.append(f";TYPE={file.plating}")
    for number, diameter in file.tools:
        size = diameter / 1e6
        lines.append(f"T{number:02d}F00S00C{size:.{notation.decimal_digits}f}")
    lines.append("%")
    return lines


def _hits(hits: Sequence[ExcellonHit], notation: ExcellonFormat) -> list[str]:
    lines: list[str] = []
    tool = None
    for hit in hits:
        if hit.tool != tool:
            tool = hit.tool
            lines.append(f"T{tool:02d}")
        lines.append(_xy(hit.point, notation))
    return lines


def _routs(routs: Sequence[ExcellonRout], notation: ExcellonFormat) -> list[str]:
    lines = ["G90", "G05"]
    tool = None
    for rout in routs:
        if rout.tool != tool:
            tool = rout.tool
            lines.append(f"T{tool:02d}")
        lines.append(f"G00{_xy(rout.points[0], notation)}")
        lines.append("M15")
        lines.extend(f"G01{_xy(point, notation)}" for point in rout.points[1:])
        lines.append("M16")
    lines.append("M17")
    return lines


def serialize(file: ExcellonFile) -> str:
    """The file as Excellon text."""

    lines = _header(file)
    if file.hits:
        lines.extend(_hits(file.hits, file.format))
    if file.routs:
        lines.extend(_routs(file.routs, file.format))
    lines.append("M30")
    return "\n".join(lines) + "\n"
