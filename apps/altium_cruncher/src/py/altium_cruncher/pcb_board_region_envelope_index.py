"""Temporary board-space region to physical-stack-envelope query.

It reads the board's Fab view (``from_view``: ``regions()`` and
``stackup()``). Cruncher owns only the spatial join in this module until
altium_monkey_dev issue 95 ships a public board-coordinate query.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from collections.abc import Sequence
from typing import TYPE_CHECKING, Callable, Iterable

from msgspec import UnsetType
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabBoardRegion,
        FabStackRow,
        FabStackup,
        FabSubstack,
    )
    from altium_monkey.geom.generated import GeomRing2D


_INTERNAL_UNITS_PER_MIL = 10000.0
# Altium's internal unit, 0.0001 mil, in nm.
_NM_PER_INTERNAL_UNIT = 2.54
_DEFAULT_TOLERANCE_MILS = 1e-6
_ENVELOPE_COMPARE_DIGITS = 9


class BoardRegionQueryStatus(StrEnum):
    """Typed outcomes for a board-space envelope query."""

    RESOLVED = "resolved"
    OUTSIDE = "outside"
    AMBIGUOUS = "ambiguous"
    INVALID = "invalid"


@dataclass(frozen=True)
class BoardRegionEnvelope:
    """One valid board region joined to its resolved physical envelope."""

    source_index: int
    name: str
    layerstack_id: str
    substack_name: str
    is_flex: bool | None
    outline_mils: tuple[tuple[float, float], ...]
    holes_mils: tuple[tuple[tuple[float, float], ...], ...]
    bounds_mils: tuple[float, float, float, float]
    total_thickness_mils: float
    _geometry: BaseGeometry = field(repr=False, compare=False)

    @property
    def top_surface_z_mils(self) -> float:
        """Top surface in Cruncher's top-surface-zero board frame."""

        return 0.0

    @property
    def bottom_surface_z_mils(self) -> float:
        """Bottom surface in Cruncher's top-surface-zero board frame."""

        return -self.total_thickness_mils


@dataclass(frozen=True)
class InvalidBoardRegion:
    """Region rejected before spatial lookup, retained for safe diagnostics."""

    source_index: int
    name: str
    layerstack_id: str
    reason: str
    bounds_mils: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class BoardRegionEnvelopeQuery:
    """Result of a point or conservative bounds query."""

    status: BoardRegionQueryStatus
    region: BoardRegionEnvelope | None = None
    matches: tuple[BoardRegionEnvelope, ...] = ()
    invalid_regions: tuple[InvalidBoardRegion, ...] = ()
    detail: str = ""
    fully_covered: bool = False


class BoardRegionEnvelopeIndex:
    """Immutable spatial index over source-aware Altium board regions."""

    def __init__(
        self,
        regions: Iterable[BoardRegionEnvelope],
        *,
        invalid_regions: Iterable[InvalidBoardRegion] = (),
        tolerance_mils: float = _DEFAULT_TOLERANCE_MILS,
    ) -> None:
        if not isfinite(tolerance_mils) or tolerance_mils < 0.0:
            raise ValueError("tolerance_mils must be finite and non-negative")
        self.regions = tuple(regions)
        self.invalid_regions = tuple(invalid_regions)
        self.tolerance_mils = float(tolerance_mils)

    @property
    def complete_partition_bounds_mils(
        self,
    ) -> tuple[float, float, float, float] | None:
        """Return the complete valid region partition envelope, if available."""

        if not self.regions or self.invalid_regions:
            return None
        return (
            min(region.bounds_mils[0] for region in self.regions),
            min(region.bounds_mils[1] for region in self.regions),
            max(region.bounds_mils[2] for region in self.regions),
            max(region.bounds_mils[3] for region in self.regions),
        )

    @classmethod
    def from_view(
        cls,
        query: FabView,
        *,
        tolerance_mils: float = _DEFAULT_TOLERANCE_MILS,
    ) -> "BoardRegionEnvelopeIndex":
        """The index of a board's Fab view: each of ``regions()`` with the
        substack it holds in ``stackup()`` (a cavity's service substack),
        its outline's exact arcs flattened in mils, and its thickness as
        Altium's stack states it (``_view_thickness_mils``)."""

        stackup = query.stackup()
        regions: list[BoardRegionEnvelope] = []
        invalid: list[InvalidBoardRegion] = []
        for region in query.regions():
            record, error = _view_region(region, stackup)
            if record is not None:
                regions.append(record)
            elif error is not None:
                invalid.append(error)
        return cls(regions, invalid_regions=invalid, tolerance_mils=tolerance_mils)

    def query_point(self, x_mils: float, y_mils: float) -> BoardRegionEnvelopeQuery:
        """Resolve the physical envelope at one board-space point in mils."""

        if not isfinite(x_mils) or not isfinite(y_mils):
            return BoardRegionEnvelopeQuery(
                BoardRegionQueryStatus.INVALID,
                detail="query point must contain finite board-space coordinates",
            )
        point = Point(float(x_mils), float(y_mils))
        return self._query_geometry(
            point,
            lambda geometry: (
                geometry.covers(point)
                or geometry.distance(point) <= self.tolerance_mils
            ),
        )

    def query_bounds(
        self,
        min_x_mils: float,
        min_y_mils: float,
        max_x_mils: float,
        max_y_mils: float,
    ) -> BoardRegionEnvelopeQuery:
        """Conservatively resolve all regions touched by an XY bounds box."""

        values = (min_x_mils, min_y_mils, max_x_mils, max_y_mils)
        if not all(isfinite(value) for value in values):
            return BoardRegionEnvelopeQuery(
                BoardRegionQueryStatus.INVALID,
                detail="query bounds must contain finite board-space coordinates",
            )
        if max_x_mils < min_x_mils or max_y_mils < min_y_mils:
            return BoardRegionEnvelopeQuery(
                BoardRegionQueryStatus.INVALID,
                detail="query bounds minimum must not exceed maximum",
            )
        if min_x_mils == max_x_mils and min_y_mils == max_y_mils:
            return self.query_point(min_x_mils, min_y_mils)
        query_geometry = box(
            float(min_x_mils),
            float(min_y_mils),
            float(max_x_mils),
            float(max_y_mils),
        )
        return self._query_geometry(
            query_geometry,
            lambda geometry: (
                geometry.intersects(query_geometry)
                or geometry.distance(query_geometry) <= self.tolerance_mils
            ),
        )

    def fully_contains_bounds(
        self,
        min_x_mils: float,
        min_y_mils: float,
        max_x_mils: float,
        max_y_mils: float,
        *,
        clearance_mils: float = 0.0,
    ) -> bool:
        """Return whether valid board material strictly contains a bounds box."""

        if not isfinite(clearance_mils) or clearance_mils < 0.0:
            raise ValueError("clearance_mils must be finite and non-negative")
        query = self.query_bounds(min_x_mils, min_y_mils, max_x_mils, max_y_mils)
        if query.status in {
            BoardRegionQueryStatus.INVALID,
            BoardRegionQueryStatus.OUTSIDE,
        }:
            return False
        geometry = box(min_x_mils, min_y_mils, max_x_mils, max_y_mils)
        coverage = unary_union(tuple(item._geometry for item in query.matches))
        if clearance_mils > 0.0:
            coverage = coverage.buffer(-clearance_mils)
        return bool(not coverage.is_empty and coverage.covers(geometry))

    def _query_geometry(
        self,
        query_geometry: BaseGeometry,
        matches_geometry: Callable[[BaseGeometry], bool],
    ) -> BoardRegionEnvelopeQuery:
        invalid_hits = tuple(
            item
            for item in self.invalid_regions
            if item.bounds_mils is None
            or box(*item.bounds_mils).intersects(query_geometry)
        )
        matches = tuple(
            sorted(
                (item for item in self.regions if matches_geometry(item._geometry)),
                key=_canonical_region_key,
            )
        )
        if invalid_hits:
            return BoardRegionEnvelopeQuery(
                BoardRegionQueryStatus.INVALID,
                matches=matches,
                invalid_regions=invalid_hits,
                detail="query intersects region geometry that could not be resolved",
            )
        if not matches:
            return BoardRegionEnvelopeQuery(
                BoardRegionQueryStatus.OUTSIDE,
                detail="query does not intersect a resolved board region",
            )
        signatures = {_envelope_signature(item) for item in matches}
        if len(signatures) != 1:
            return BoardRegionEnvelopeQuery(
                BoardRegionQueryStatus.AMBIGUOUS,
                matches=matches,
                detail="query intersects board regions with different physical envelopes",
            )
        return BoardRegionEnvelopeQuery(
            BoardRegionQueryStatus.RESOLVED,
            region=matches[0],
            matches=matches,
            fully_covered=_fully_covers(
                tuple(item._geometry for item in matches),
                query_geometry,
                self.tolerance_mils,
            ),
            detail=(
                "query intersects equivalent physical envelopes; canonical region selected"
                if len(matches) > 1
                else ""
            ),
        )


def _fully_covers(
    geometries: tuple[BaseGeometry, ...],
    query_geometry: BaseGeometry,
    tolerance_mils: float,
) -> bool:
    if not geometries:
        return False
    coverage = unary_union(geometries)
    if tolerance_mils > 0:
        coverage = coverage.buffer(tolerance_mils)
    return bool(coverage.covers(query_geometry))


def _view_region(
    region: FabBoardRegion, stackup: FabStackup | None
) -> tuple[BoardRegionEnvelope | None, InvalidBoardRegion | None]:
    """One of a Fab view's board regions joined to its substack: invalid
    where its outline is not a valid area in mils or its substack states no
    positive thickness."""

    source_index = int(region.id.rsplit(".", 1)[1])
    name, _ = _region_identity(source_index, region)
    substack = _view_substack(stackup, region.substack)
    layerstack_id = "" if substack is None else _text(substack.source_ref)
    outline = _view_ring_mils(region.outline.outer)
    holes = tuple(
        ring
        for each in _listed(region.outline.holes)
        if (ring := _view_ring_mils(each))
    )
    bounds = _ring_bounds(outline)
    geometry, geometry_error = _validated_region_geometry(outline, holes)
    if geometry_error is not None or geometry is None:
        return None, _invalid_region(
            source_index,
            name,
            layerstack_id,
            bounds,
            geometry_error or "region polygon could not be constructed",
        )
    if substack is None or stackup is None:
        return None, _invalid_region(
            source_index,
            name,
            layerstack_id,
            bounds,
            "region layer-stack reference has no finite physical envelope",
        )
    thickness = _view_thickness_mils(substack, stackup.rows)
    if thickness <= 0.0:
        return None, _invalid_region(
            source_index,
            name,
            layerstack_id,
            bounds,
            "region physical envelope has non-positive thickness",
        )
    low_x, low_y, high_x, high_y = geometry.bounds
    return (
        BoardRegionEnvelope(
            source_index=source_index,
            name=name,
            layerstack_id=layerstack_id,
            substack_name=substack.name,
            is_flex=substack.form == "flex",
            outline_mils=outline,
            holes_mils=holes,
            bounds_mils=(float(low_x), float(low_y), float(high_x), float(high_y)),
            total_thickness_mils=thickness,
            _geometry=geometry,
        ),
        None,
    )


def _view_substack(stackup: FabStackup | None, substack_id: str) -> FabSubstack | None:
    """The substack of ``stackup()`` a region names, a service one or not."""

    if stackup is None:
        return None
    for substack in (*stackup.substacks, *_listed(stackup.service_substacks)):
        if substack.id == substack_id:
            return substack
    return None


def _view_thickness_mils(substack: FabSubstack, rows: Iterable[FabStackRow]) -> float:
    """A substack's thickness as Altium's stack states it: its rows but its
    surface finishes, each in Altium's internal units (0.0001 mil), summed."""

    held = set(substack.rows)
    units = sum(
        round(row.thickness / _NM_PER_INTERNAL_UNIT)
        for row in rows
        if row.id in held and row.kind != "surface_finish"
    )
    return units / _INTERNAL_UNITS_PER_MIL


def _view_ring_mils(ring: GeomRing2D) -> tuple[tuple[float, float], ...]:
    """A view ring's points in mils, its exact arcs flattened as the board
    material's (``altium_cruncher_pcb_svg_substrate.ring_mils``)."""

    from .altium_cruncher_pcb_svg_substrate import ring_mils

    points, _ = ring_mils(ring)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return tuple(points)


def _listed[T](values: Sequence[T] | UnsetType) -> tuple[T, ...]:
    """An optional answer list, empty where the view states none."""

    return () if isinstance(values, UnsetType) else tuple(values)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _region_identity(source_index: int, source: object) -> tuple[str, str]:
    name = str(getattr(source, "name", "") or f"Board region {source_index + 1}")
    layerstack_id = str(getattr(source, "layerstack_id", "") or "")
    return name, layerstack_id


def _validated_region_geometry(
    outline: tuple[tuple[float, float], ...],
    holes: tuple[tuple[tuple[float, float], ...], ...],
) -> tuple[Polygon | None, str | None]:
    if len(set(outline)) < 3:
        return None, "region outline has fewer than three unique finite vertices"
    geometry = Polygon(outline, holes)
    if geometry.is_empty or geometry.area <= 0.0:
        return None, "region outline has no positive area"
    if not geometry.is_valid:
        return None, "region outline or holes form invalid polygon topology"
    return geometry, None


def _invalid_region(
    source_index: int,
    name: str,
    layerstack_id: str,
    bounds_mils: tuple[float, float, float, float] | None,
    reason: str,
) -> InvalidBoardRegion:
    return InvalidBoardRegion(
        source_index=source_index,
        name=name,
        layerstack_id=layerstack_id,
        reason=reason,
        bounds_mils=bounds_mils,
    )


def _ring_bounds(
    points: tuple[tuple[float, float], ...],
) -> tuple[float, float, float, float] | None:
    if not points:
        return None
    xs = tuple(point[0] for point in points)
    ys = tuple(point[1] for point in points)
    return min(xs), min(ys), max(xs), max(ys)


def _canonical_region_key(region: BoardRegionEnvelope) -> tuple[str, str, int]:
    return region.layerstack_id.upper(), region.name.casefold(), region.source_index


def _envelope_signature(region: BoardRegionEnvelope) -> tuple[object, ...]:
    # Cruncher's clipping coordinate system deliberately normalizes every
    # region to top Z=0 and bottom Z=-thickness. Source stack Z-zero choices
    # remain diagnostic metadata, but cannot make equal physical slabs
    # ambiguous at a shared boundary.
    return (round(float(region.total_thickness_mils), _ENVELOPE_COMPARE_DIGITS),)
