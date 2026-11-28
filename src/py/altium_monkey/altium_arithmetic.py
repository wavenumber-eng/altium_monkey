"""Altium's integer arithmetic: rounding half away from zero and division
truncated towards zero, as Altium computes text, fill and table geometry."""

from __future__ import annotations

import math


def round_half_away(value: float) -> int:
    """The nearest integer, a half rounded away from zero."""

    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def trunc_div(numerator: int, denominator: int) -> int:
    """Integer division truncated towards zero, as Altium divides."""

    quotient = abs(numerator) // abs(denominator)
    return quotient if (numerator >= 0) == (denominator > 0) else -quotient
