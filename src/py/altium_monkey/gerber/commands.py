"""Gerber image commands (Ucamco Gerber specification 2026.05).

Coordinates and aperture sizes are integer ticks of the document's
``GerberFormat``: one tick is 10^-decimal_digits of its unit. The commands
are plain syntax; whatever the lowering states is written.

X2 attributes (section 5) are plain fields too: a document's file
attributes, an aperture's ``.AperFunction`` and each object's attributes
(``.N``, ``.P``, ``.C``), written as given; the serializer escapes each
field (3.4.3).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

Polarity: TypeAlias = Literal["dark", "clear"]
# One attribute: its name (".N", ".FileFunction") and its fields.
GerberAttribute: TypeAlias = tuple[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class GerberFormat:
    """Coordinate notation: unit, integer digits and decimal digits.

    The default is six decimals of a millimetre, a 1 nm grid.
    """

    unit: Literal["MM", "IN"] = "MM"
    integer_digits: int = 4
    decimal_digits: int = 6

    @property
    def ticks_per_nm(self) -> float:
        """Coordinate ticks per board nanometre."""

        nm_per_unit = 1e6 if self.unit == "MM" else 25.4e6
        return 10.0**self.decimal_digits / nm_per_unit


@dataclass(frozen=True, slots=True)
class GerberPoint:
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class GerberCircleAperture:
    """A circle, with a round ``hole`` (4.4.2) when it is above zero;
    ``aperture_function`` is an optional X2 .AperFunction value."""

    diameter: int
    aperture_function: str | None = None
    hole: int = 0


@dataclass(frozen=True, slots=True)
class GerberRectangleAperture:
    width: int
    height: int
    aperture_function: str | None = None


@dataclass(frozen=True, slots=True)
class GerberObroundAperture:
    """A rectangle whose shorter sides are half circles (4.4.4)."""

    width: int
    height: int
    aperture_function: str | None = None


@dataclass(frozen=True, slots=True)
class GerberMacroCircle:
    """Macro primitive 1 (4.5.1.2): a circle of ``diameter`` at ``center``."""

    diameter: int
    center: GerberPoint
    exposure: bool = True


@dataclass(frozen=True, slots=True)
class GerberMacroVectorLine:
    """Macro primitive 20 (4.5.1.3): a rectangle of ``width`` from ``start``
    to ``end``, its ends cut square."""

    width: int
    start: GerberPoint
    end: GerberPoint
    exposure: bool = True


@dataclass(frozen=True, slots=True)
class GerberMacroOutline:
    """Macro primitive 4 (4.5.1.6): a polygon, its ring open (the last point
    is not the first)."""

    points: tuple[GerberPoint, ...]
    exposure: bool = True


GerberMacroPrimitive: TypeAlias = (
    GerberMacroCircle | GerberMacroVectorLine | GerberMacroOutline
)


@dataclass(frozen=True, slots=True)
class GerberMacroAperture:
    """An aperture macro (4.5) of primitives in order, relative to the flash
    point: those exposed make the aperture, those not erase it (4.5.3)."""

    primitives: tuple[GerberMacroPrimitive, ...]
    aperture_function: str | None = None


@dataclass(frozen=True, slots=True)
class GerberBlockAperture:
    """A block aperture (4.11) of one dark region, relative to the flash
    point: a pad of any outline, arcs and holes included."""

    region: GerberRegion
    aperture_function: str | None = None


GerberAperture: TypeAlias = (
    GerberCircleAperture
    | GerberRectangleAperture
    | GerberObroundAperture
    | GerberMacroAperture
    | GerberBlockAperture
)


@dataclass(frozen=True, slots=True)
class GerberFlash:
    point: GerberPoint
    aperture: GerberAperture
    polarity: Polarity = "dark"
    attributes: tuple[GerberAttribute, ...] = ()


@dataclass(frozen=True, slots=True)
class GerberLine:
    start: GerberPoint
    end: GerberPoint
    aperture: GerberCircleAperture
    polarity: Polarity = "dark"
    attributes: tuple[GerberAttribute, ...] = ()


@dataclass(frozen=True, slots=True)
class GerberArc:
    """A circular draw in multi-quadrant mode from ``start`` to ``end``."""

    start: GerberPoint
    end: GerberPoint
    center: GerberPoint
    aperture: GerberCircleAperture
    clockwise: bool
    polarity: Polarity = "dark"
    attributes: tuple[GerberAttribute, ...] = ()


@dataclass(frozen=True, slots=True)
class GerberContourLine:
    end: GerberPoint


@dataclass(frozen=True, slots=True)
class GerberContourArc:
    end: GerberPoint
    center: GerberPoint
    clockwise: bool


GerberContourSegment: TypeAlias = GerberContourLine | GerberContourArc


@dataclass(frozen=True, slots=True)
class GerberRegion:
    """One G36/G37 contour from ``start``; the last segment ends at ``start``.

    ``aperture_function`` is the region's X2 .AperFunction (5.3.1)."""

    start: GerberPoint
    segments: tuple[GerberContourSegment, ...]
    polarity: Polarity = "dark"
    attributes: tuple[GerberAttribute, ...] = ()
    aperture_function: str | None = None


GerberCommand: TypeAlias = GerberFlash | GerberLine | GerberArc | GerberRegion


@dataclass(frozen=True)
class GerberDocument:
    """Ordered image commands; file polarity labels the image without
    inverting it. ``file_attributes`` are written in the header in order;
    a ``file_polarity`` is written as ``.FilePolarity`` unless they hold one."""

    format: GerberFormat
    commands: tuple[GerberCommand, ...]
    file_polarity: Literal["Positive", "Negative"] | None = None
    file_attributes: tuple[GerberAttribute, ...] = ()
