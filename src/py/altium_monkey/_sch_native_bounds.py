"""Native source-coordinate bounds, independent of output IR schemas."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class _NativeSchBounds:
    """Managed integer left/top/right/bottom source bounds."""

    left: int
    top: int
    right: int
    bottom: int
