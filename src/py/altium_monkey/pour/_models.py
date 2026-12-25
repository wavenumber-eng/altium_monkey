"""Data models for semantic Altium polygon pour realization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry

ConnectStyleKind = Literal["direct", "relief", "no_connect"]


@dataclass(frozen=True, slots=True)
class PourOptions:
    """Options controlling semantic polygon pour realization."""

    polygon_indices: tuple[int, ...] | None = None
    clip_to_board_outline: bool = True


@dataclass(frozen=True, slots=True)
class PourDiagnostic:
    """Non-fatal diagnostic emitted during polygon pour realization."""

    polygon_index: int
    polygon_name: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class ReliefCandidate:
    """Same-net pad or via requiring thermal relief spokes."""

    item_id: str
    geometry: BaseGeometry
    air_gap_nm: float
    conductor_width_nm: float
    entries: int
    angle_deg: float
    moat_geometry: BaseGeometry | None = None
    outer_moat_geometry: BaseGeometry | None = None
    is_pad: bool = False
    pad_rotation_deg: float = 0.0
    pad_x_size_nm: float = 0.0
    pad_y_size_nm: float = 0.0
    conductor_by_pad_edge: bool = False
    min_distance_nm: float = 0.0
    enable_min_distance: bool = False
    use_custom_relief: bool = False


@dataclass(frozen=True, slots=True)
class RealizedPolygon:
    """Realized copper output for one signal-layer polygon on one layer."""

    polygon_index: int
    name: str
    layer_key: str
    layer_name: str
    net: str | None
    pour_index: int
    arc_pour_mode: bool
    polygons_nm: tuple[ShapelyPolygon, ...]
    total_area_nm2: float
    relief_candidates: tuple[ReliefCandidate, ...] = ()
    spoke_counts: tuple[tuple[str, int], ...] = ()
    strokes: tuple[object, ...] = ()
    spoke_polygons_nm: tuple[ShapelyPolygon, ...] = ()


@dataclass(frozen=True, slots=True)
class PourResult:
    """Aggregated semantic polygon pour result for a PCB document."""

    polygons: tuple[RealizedPolygon, ...] = ()
    diagnostics: tuple[PourDiagnostic, ...] = ()
    extra: dict[str, object] = field(default_factory=dict)
