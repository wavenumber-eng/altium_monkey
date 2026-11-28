"""Altium's internal plane film: its copper areas and how each hole connects.

Altium writes a plane layer as a negative film: the pullback stroked along
the board outline and cutouts, the layer's own primitives (split lines,
fills, regions, texts, pads) and one flash per hole. The copper is the board
less those clears; each area between them takes the net of the split plane
saved over it. A hole connects to an area of its own net unless it straddles
a split (Altium 26.10.1.6).

Areas and holes are compared within the 100 nm tolerance; arcs a boolean
touches are flattened to chords within 10 nm of them.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from shapely import STRtree
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Point,
    Polygon,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import PreparedGeometry, prep

from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedPiece,
    PlacedRect,
    PlacedSegment,
    PlacedShape,
    StrokeCap,
)

# The items' tolerance: a part or hole nowhere wider than it is a sliver.
TOLERANCE_NM = 100.0
# Arcs and disks a boolean touches are flattened to chords within this of
# them, so the flattening spends little of the tolerance.
CHORD_NM = 10.0

_CAP_STYLES: dict[StrokeCap, Literal["round", "flat", "square"]] = {
    "round": "round",
    "butt": "flat",
    "square": "square",
}


def quarter_segments(radius: float) -> int:
    """Segments per quarter circle so a chord strays at most ``CHORD_NM``."""

    if radius <= CHORD_NM:
        return 1
    step = 2 * math.acos(1 - CHORD_NM / radius)
    return max(1, math.ceil((math.pi / 2) / step))


def _arc_steps(radius: float, sweep: float) -> int:
    if radius <= CHORD_NM:
        return 1
    step = 2 * math.acos(1 - CHORD_NM / radius)
    return max(1, math.ceil(abs(sweep) / step))


def _arc_points(arc: PlacedArc) -> list[tuple[float, float]]:
    steps = _arc_steps(arc.radius, arc.sweep)
    return [arc.point_at(index / steps) for index in range(steps + 1)]


def _ring_points(pieces: Sequence[PlacedPiece]) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            points.extend(_arc_points(piece))
        else:
            points.append(piece)
    return points


def _valid(shape: BaseGeometry) -> BaseGeometry:
    return shape if shape.is_valid else shape.buffer(0)


def shape_polygon(shape: PlacedShape) -> BaseGeometry:
    """A closed-set shape as an area, its arcs to chords within ``CHORD_NM``."""

    if isinstance(shape, PlacedDisk):
        disk = Point(shape.center).buffer(
            shape.radius, quad_segs=quarter_segments(shape.radius)
        )
        if shape.hole > 0:
            return disk.difference(
                Point(shape.center).buffer(
                    shape.hole, quad_segs=quarter_segments(shape.hole)
                )
            )
        return disk
    if isinstance(shape, PlacedRect):
        return _valid(Polygon(shape.corners))
    if isinstance(shape, PlacedCapsule):
        line = (
            Point(shape.start)
            if shape.start == shape.end
            else LineString([shape.start, shape.end])
        )
        return line.buffer(shape.radius, quad_segs=quarter_segments(shape.radius))
    return _valid(
        Polygon(
            _ring_points(shape.pieces),
            [_ring_points(hole) for hole in shape.holes],
        )
    )


def _segment_line(segment: PlacedSegment) -> list[tuple[float, float]]:
    if segment.center is None:
        return [segment.start, segment.end]
    cx, cy = segment.center
    radius = math.hypot(segment.start[0] - cx, segment.start[1] - cy)
    start = math.atan2(segment.start[1] - cy, segment.start[0] - cx)
    end = math.atan2(segment.end[1] - cy, segment.end[0] - cx)
    sweep = (end - start) % math.tau
    if segment.clockwise:
        sweep = sweep - math.tau if sweep > 0 else -math.tau
    elif sweep == 0:
        sweep = math.tau
    return _arc_points(PlacedArc(segment.center, radius, start, sweep))


def stroke_polygon(
    segments: Sequence[PlacedSegment], width: float, cap: StrokeCap
) -> BaseGeometry:
    """Stroked segments of one width as an area, arcs to chords within
    ``CHORD_NM``."""

    radius = width / 2
    pieces = []
    for segment in segments:
        points = _segment_line(segment)
        line = Point(points[0]) if len(set(points)) == 1 else LineString(points)
        pieces.append(
            line.buffer(
                radius,
                quad_segs=quarter_segments(radius),
                cap_style=_CAP_STYLES[cap],
                join_style="round",
            )
        )
    return unary_union(pieces)


def area_parts(shape: BaseGeometry) -> list[Polygon]:
    """The polygons of an area, but those nowhere wider than the tolerance."""

    if isinstance(shape, Polygon):
        parts = [shape]
    elif isinstance(shape, (MultiPolygon, GeometryCollection)):
        parts = [part for part in shape.geoms if isinstance(part, Polygon)]
    else:
        parts = []
    return [part for part in parts if not part.is_empty and _wider(part)]


def _wider(part: Polygon) -> bool:
    """Whether the part is wider than the tolerance somewhere: its inward
    buffer by half the tolerance holds something. A point of the part a
    whole tolerance from its boundary settles it without the buffer."""

    inside = part.representative_point()
    if not inside.is_empty and part.boundary.distance(inside) > TOLERANCE_NM:
        return True
    return not part.buffer(-TOLERANCE_NM / 2).is_empty


@dataclass(frozen=True)
class PlaneSplit:
    """A saved split plane: its net, and its region outline less the regions
    nested in it."""

    net: object | None
    shape: BaseGeometry


@dataclass(frozen=True)
class PlaneArea:
    """One copper area of the film and the saved split plane whose net it
    takes."""

    split: int
    net: object | None
    shape: Polygon


def plane_areas(
    board: BaseGeometry,
    clears: Sequence[BaseGeometry],
    splits: Sequence[PlaneSplit],
) -> list[PlaneArea]:
    """The film's copper areas: the board less the plane layer's primitives,
    each taking the net of the split plane that covers most of it. Copper no
    split plane covers is cleared: on a plane layer with no split plane,
    Altium's film is dark over the whole board."""

    copper = board.difference(unary_union(list(clears))) if clears else board
    tree = STRtree([split.shape for split in splits])
    areas: list[PlaneArea] = []
    for part in area_parts(copper):
        owner = _covering_split(part, tree, splits)
        if owner is not None:
            areas.append(PlaneArea(owner, splits[owner].net, part))
    areas.sort(key=lambda area: (area.split, area.shape.bounds))
    return areas


def _covering_split(
    part: Polygon, tree: STRtree, splits: Sequence[PlaneSplit]
) -> int | None:
    best: tuple[float, int] | None = None
    for index in tree.query(part, predicate="intersects"):
        overlap = part.intersection(splits[int(index)].shape).area
        if overlap > 0 and (best is None or overlap > best[0]):
            best = (overlap, int(index))
    return None if best is None else best[1]


@dataclass(frozen=True)
class PlaneHole:
    """A pad or via hole through the plane: its outline as drilled, its net
    and its PlaneClearance (nm)."""

    shape: BaseGeometry
    net: object | None
    clearance: float
    # The hole's outline grown by its clearance (``hole_reach``) when the
    # caller keeps it for every plane the hole passes; else made here.
    reach: BaseGeometry | None = field(default=None, compare=False)


def hole_reach(shape: BaseGeometry, clearance: float) -> BaseGeometry:
    """A hole's outline grown by its PlaneClearance: what its connection
    test queries the film's areas with."""

    return shape.buffer(clearance, quad_segs=quarter_segments(clearance))


@dataclass(frozen=True)
class PlaneConnection:
    """The area a hole connects to, if any, and whether it straddles."""

    area: int | None
    straddling: bool


class PlaneAreaIndex:
    """The film's areas, indexed for each hole's connection."""

    def __init__(self, areas: Sequence[PlaneArea]) -> None:
        self.areas = tuple(areas)
        self._tree = STRtree([area.shape for area in self.areas])
        self._prepared: list[PreparedGeometry] = [
            prep(area.shape) for area in self.areas
        ]
        self._inside: dict[int, tuple[float, float]] = {}

    def nearby(self, reaches: Sequence[BaseGeometry]) -> list[list[int]]:
        """The areas each of ``reaches`` meets, by index in order: the
        connection test's query (``connection``), made for many holes in one
        query of the areas' tree."""

        found: list[list[int]] = [[] for _ in reaches]
        if not reaches or not self.areas:
            return found
        # The reaches' tree is asked with each area: the query prepares its
        # input, so each large area is prepared once, not tested whole
        # against every small reach. The pairs are the same either way.
        tree = STRtree(list(reaches))
        shapes = [area.shape for area in self.areas]
        pairs = tree.query(shapes, predicate="intersects")
        for area, hole in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
            found[hole].append(area)
        for areas in found:
            areas.sort()
        return found

    def connection(
        self, hole: PlaneHole, near: Sequence[int] | None = None
    ) -> PlaneConnection:
        """How Altium's split plane connects a hole, and its plane manager's
        straddle pass.

        - A hole connects to an area of its own net when a corner of its
          bounding box lies in the area and its outline meets it.
        - It straddles when it connects and a hole-sized pad comes within its
          PlaneClearance of another net's copper; it then connects to none.

        ``near`` is the areas the hole's reach meets, sorted, when the caller
        has queried them (``nearby``).
        """

        if hole.net is None:
            return PlaneConnection(None, False)
        if near is None:
            reach = (
                hole.reach
                if hole.reach is not None
                else hole_reach(hole.shape, hole.clearance)
            )
            near = sorted(
                int(item) for item in self._tree.query(reach, predicate="intersects")
            )
        connected = next(
            (
                index
                for index in near
                if self.areas[index].net is hole.net
                and self._connects(index, hole.shape)
            ),
            None,
        )
        if connected is None:
            return PlaneConnection(None, False)
        other = any(self.areas[index].net is not hole.net for index in near)
        if other and hole.clearance > 0:
            return PlaneConnection(None, True)
        return PlaneConnection(connected, False)

    def _connects(self, index: int, shape: BaseGeometry) -> bool:
        prepared = self._prepared[index]
        left, bottom, right, top = shape.bounds
        corners = ((left, bottom), (left, top), (right, bottom), (right, top))
        return any(prepared.covers(Point(corner)) for corner in corners) and (
            prepared.intersects(shape)
        )

    def home(self, point: tuple[float, float]) -> int:
        """The area under a point, else the nearest one."""

        location = Point(point)
        for index in self._tree.query(location, predicate="intersects"):
            return int(index)
        return int(self._tree.nearest(location))

    def homes(self, points: Sequence[Point]) -> list[int]:
        """``home`` of each point: the points' tree asked with each area,
        so each large area is prepared once (as ``nearby``); a point in
        exactly one area is home there, any other point is asked of
        ``home``, which takes the first area in its tree's order, else the
        nearest."""

        if not points:
            return []
        found: list[list[int]] = [[] for _ in points]
        if self.areas:
            tree = STRtree(list(points))
            shapes = [area.shape for area in self.areas]
            pairs = tree.query(shapes, predicate="intersects")
            for area, point in zip(pairs[0].tolist(), pairs[1].tolist(), strict=True):
                found[point].append(area)
        return [
            areas[0] if len(areas) == 1 else self.home((point.x, point.y))
            for point, areas in zip(points, found, strict=True)
        ]

    def inside(self, area: int) -> tuple[float, float]:
        """A point inside an area (its representative point), worked out
        once per area."""

        found = self._inside.get(area)
        if found is None:
            point = self.areas[area].shape.representative_point()
            found = self._inside[area] = (point.x, point.y)
        return found
