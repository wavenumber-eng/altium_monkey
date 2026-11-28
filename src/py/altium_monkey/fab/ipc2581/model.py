"""The IPC-2581 writer's errors and the standard shapes of its dictionary."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

IPC2581_NAMESPACE = "http://webstds.ipc.org/2581"


@dataclass
class PcbIpc2581ExportError(ValueError):
    """Stable failure when the requested IPC document cannot be represented."""

    code: str
    detail: str


@dataclass(frozen=True)
class _StandardShape:
    kind: Literal["circle", "oval", "rectangle", "rounded_rectangle", "contour"]
    width_nm: int
    height_nm: int
    radius_nm: int = 0
    points_nm: tuple[tuple[int, int], ...] = ()
    contour_arcs: tuple[_ContourArc, ...] = ()


@dataclass(frozen=True)
class _ContourArc:
    index: int
    center_x_nm: Decimal
    center_y_nm: Decimal
    clockwise: bool
