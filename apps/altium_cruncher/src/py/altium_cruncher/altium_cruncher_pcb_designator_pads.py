"""Autodoc pad-shape normalization and sampling for model-less designators."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING
from altium_monkey.fab.geometry.placed import (
    PlacedShape,
    PlacedShapeError,
    shape_from_geometry,
)
from altium_monkey.geom import geometry_bounds
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomRectangle2D,
    GeomRoundedRectangle2D,
)
from msgspec import UnsetType
from .altium_cruncher_pcb_designator_layout import CcaComponentGeometry

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabComponent as ViewComponent,
        FabHole,
        FabLand,
    )

Point = tuple[float, float]
Segment = tuple[Point, Point]
CcaPadShape = str
_IDENTITY = GeomAffine2D(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_NM_PER_MIL = 25_400.0


@dataclass(frozen=True)
class CcaPad:
    x_mm: float
    y_mm: float
    size_x_mm: float
    size_y_mm: float
    angle_degrees: float
    shape: str
    roundrect_rratio: float | None = None
    polygon_rings_mm: tuple[tuple[Point, ...], ...] = ()


class DesignatorPads:
    """The pads of a board's components as the designators fit them, from
    the board's Fab view: each pad's land on the side's outer copper key
    (``layer("TOP")`` or ``layer("BOTTOM")``), matched by its component,
    the first of each pad's lands there; the electrical ones (any but a
    non-plated pad's) if there are any, in record order. A pad with no land
    on that key is not fitted. Each key's pad lands are gathered once, by
    their component, and also give a component's pad box (``box_mils``)."""

    def __init__(self, query: FabView) -> None:
        self._query = query
        self._lands: dict[str, dict[str, list[FabLand]]] = {}
        self._holes_by_owner: dict[str, FabHole] | None = None

    def geometry(
        self,
        component: ViewComponent,
        side: str,
        frame: GeomAffine2D | None = None,
        land_side: str | None = None,
    ) -> CcaComponentGeometry | None:
        """The geometry of ``component``'s pads on ``side``. A board
        copy's are read in its child's frame: ``frame`` maps the panel's
        lands back into it, and ``land_side`` names the panel's side its
        lands are on."""
        return pad_geometry(self.pads(component, side, frame, land_side))

    def pads(
        self,
        component: ViewComponent,
        side: str,
        frame: GeomAffine2D | None = None,
        land_side: str | None = None,
    ) -> tuple[CcaPad, ...]:
        """``component``'s pads as ``geometry`` fits them."""
        key = "BOTTOM" if (land_side or side) == "bottom" else "TOP"
        first: dict[str, FabLand] = {}
        for land in self._component_lands(key).get(component.id, ()):
            first.setdefault(str(land.source), land)
        eligible = sorted(
            (
                (
                    int(source.rsplit(".", 1)[1]),
                    _land_pad(land, frame),
                    land.role != "non_plated_pad",
                )
                for source, land in first.items()
            ),
            key=lambda item: item[0],
        )
        electrical = tuple(pad for _, pad, is_electrical in eligible if is_electrical)
        return electrical or tuple(pad for _, pad, _ in eligible)

    def box_mils(
        self, component: ViewComponent, side: str
    ) -> tuple[float, float, float, float] | None:
        """The box of ``component``'s pad lands on ``side``'s outer copper
        key in mils (left, bottom, right, top), whatever their shape; falls
        back to its pin holes when it has no copper lands there; None when
        it has neither."""
        key = "BOTTOM" if side == "bottom" else "TOP"
        items: list[FabLand | FabHole] = list(
            self._component_lands(key).get(component.id, ())
        )
        if not items:
            items = list(self._component_holes(component))
        boxes = [
            geometry_bounds(
                item.shape,
                xform=None if isinstance(item.placement, UnsetType) else item.placement,
            )
            for item in items
        ]
        if not boxes:
            return None
        return (
            min(box.min.x for box in boxes) / _NM_PER_MIL,
            min(box.min.y for box in boxes) / _NM_PER_MIL,
            max(box.max.x for box in boxes) / _NM_PER_MIL,
            max(box.max.y for box in boxes) / _NM_PER_MIL,
        )

    def single_pad_shape(
        self, component: ViewComponent, side: str
    ) -> PlacedShape | None:
        """The exact placed shape of ``component``'s sole pad on ``side``
        (its copper land, or its sole pin hole when it has no copper land),
        or None when it has zero or multiple pads."""
        key = "BOTTOM" if side == "bottom" else "TOP"
        first: dict[str, FabLand] = {}
        for land in self._component_lands(key).get(component.id, ()):
            first.setdefault(str(land.source), land)
        if len(first) > 1:
            return None
        if len(first) == 1:
            land = next(iter(first.values()))
            return _placed_item_shape(land.shape, land.placement)
        holes = self._component_holes(component)
        if len(holes) == 1:
            return _placed_item_shape(holes[0].shape, holes[0].placement)
        return None

    def _component_lands(self, key: str) -> dict[str, list[FabLand]]:
        """The pad lands on ``key`` that name a pad and a component, by
        their component, in the key's order."""
        found = self._lands.get(key)
        if found is None:
            found = {}
            for land in self._query.layer(key).lands or ():
                if (
                    land.kind == "pad_land"
                    and isinstance(land.source, str)
                    and isinstance(land.component, str)
                ):
                    found.setdefault(land.component, []).append(land)
            self._lands[key] = found
        return found

    def _component_holes(self, component: ViewComponent) -> list[FabHole]:
        """The unique holes owned by ``component``'s pins, in pin order."""
        by_owner = self._holes_by_owner
        if by_owner is None:
            by_owner = {}
            for hole in self._query.holes():
                by_owner[hole.id] = hole
                if isinstance(hole.source, str) and hole.source:
                    by_owner[hole.source] = hole
            self._holes_by_owner = by_owner
        found: list[FabHole] = []
        seen: set[str] = set()
        for pin in component.pins:
            owner = pin.owner if isinstance(pin.owner, str) else None
            if owner is None or owner in seen:
                continue
            seen.add(owner)
            hole = by_owner.get(owner)
            if hole is not None:
                found.append(hole)
        return found


def _placed_item_shape(
    shape: object, placement: GeomAffine2D | UnsetType
) -> PlacedShape | None:
    xform = _IDENTITY if isinstance(placement, UnsetType) else placement
    try:
        return shape_from_geometry(shape, xform)
    except (PlacedShapeError, TypeError, ValueError):
        return None


def _land_pad(land: FabLand, frame: GeomAffine2D | None) -> CcaPad:
    """A land as a pad, placed by ``frame`` where it is given
    (``_placed_pad``)."""
    placement = _IDENTITY if isinstance(land.placement, UnsetType) else land.placement
    if frame is not None:
        placement = frame.compose(placement)
    return _placed_pad(placement, land.shape)


def _placed_pad(placement: GeomAffine2D, shape: object) -> CcaPad:
    """A shape placed on the board as a pad: its centre,
    size and turn in millimetres (y down), and its neutral shape. A disk is
    a disk: its outline is sampled from its centre and radius alone, in the
    board's frame, so no placement's turn moves its samples."""
    center = getattr(shape, "center", None)
    cx, cy = (center.x, center.y) if center is not None else (0, 0)
    x_nm = placement.a * cx + placement.c * cy + placement.tx
    y_nm = placement.b * cx + placement.d * cy + placement.ty
    angle = (
        0.0
        if isinstance(shape, GeomDisk2D)
        else -math.degrees(math.atan2(placement.b, placement.a))
    )
    width_nm, height_nm, neutral, ratio = _stated_shape(shape)
    x_mm, y_mm = x_nm / 1_000_000.0, -y_nm / 1_000_000.0
    size_x_mm = max(width_nm / 1_000_000.0, 0.01)
    size_y_mm = max(height_nm / 1_000_000.0, 0.01)
    rings = (
        _octagonal_pad_rings(
            x_mm=x_mm,
            y_mm=y_mm,
            width_mm=size_x_mm,
            height_mm=size_y_mm,
            angle_degrees=angle,
        )
        if neutral == "polygon"
        else ()
    )
    return CcaPad(x_mm, y_mm, size_x_mm, size_y_mm, angle, neutral, ratio, rings)


def _stated_shape(shape: object) -> tuple[float, float, CcaPadShape, float | None]:
    """A land's width and height (nm) and neutral shape, as an Altium
    pad's is named: a disk a circle, a rectangle
    a rect, a capsule or rounded rectangle a roundrect with its corner ratio
    (half where it has none), a chamfered rectangle (an octagon) a polygon,
    any other shape unsupported."""
    if isinstance(shape, GeomDisk2D):
        return 2.0 * shape.radius, 2.0 * shape.radius, "circle", None
    if isinstance(shape, GeomRectangle2D):
        return float(shape.width), float(shape.height), "rect", None
    if isinstance(shape, GeomCapsule2D):
        return float(shape.length), float(shape.width), "roundrect", 0.5
    if isinstance(shape, GeomRoundedRectangle2D):
        minor = min(shape.width, shape.height)
        ratio = min(max(shape.radius / minor, 0.0), 0.5) if minor > 0 else 0.0
        return float(shape.width), float(shape.height), "roundrect", ratio or 0.5
    if isinstance(shape, GeomChamferedRectangle2D):
        return float(shape.width), float(shape.height), "polygon", None
    return 0.0, 0.0, "unsupported", None


def pad_geometry(pads: tuple[CcaPad, ...]) -> CcaComponentGeometry | None:
    """The pads' sampled rings as the designator's geometry."""
    segments = tuple(
        segment
        for pad in pads
        for ring in _pad_rings(pad)
        for segment in _closed_ring_segments(ring)
    )
    if segments:
        xs, ys = zip(*(point for segment in segments for point in segment))
        bounds = min(xs), min(ys), max(xs), max(ys)
    else:
        bounds = _pad_bounds(pads)
    return CcaComponentGeometry(bounds, segments, "pads") if bounds else None


def _octagonal_pad_rings(
    *,
    x_mm: float,
    y_mm: float,
    width_mm: float,
    height_mm: float,
    angle_degrees: float,
) -> tuple[tuple[tuple[float, float], ...], ...]:
    half_x = width_mm / 2.0
    half_y = height_mm / 2.0
    chamfer = min(width_mm, height_mm) * 0.25
    local = (
        (-half_x + chamfer, -half_y),
        (half_x - chamfer, -half_y),
        (half_x, -half_y + chamfer),
        (half_x, half_y - chamfer),
        (half_x - chamfer, half_y),
        (-half_x + chamfer, half_y),
        (-half_x, half_y - chamfer),
        (-half_x, -half_y + chamfer),
    )
    angle = math.radians(angle_degrees)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (
        tuple(
            (
                x_mm + local_x * cosine - local_y * sine,
                y_mm + local_x * sine + local_y * cosine,
            )
            for local_x, local_y in local
        ),
    )


def _pad_bounds(
    pads: tuple[CcaPad, ...],
) -> tuple[float, float, float, float] | None:
    if not pads:
        return None
    boxes = []
    for pad in pads:
        angle = math.radians(pad.angle_degrees)
        half_x = pad.size_x_mm / 2.0
        half_y = pad.size_y_mm / 2.0
        extent_x = abs(half_x * math.cos(angle)) + abs(half_y * math.sin(angle))
        extent_y = abs(half_x * math.sin(angle)) + abs(half_y * math.cos(angle))
        boxes.append(
            (
                pad.x_mm - extent_x,
                pad.y_mm - extent_y,
                pad.x_mm + extent_x,
                pad.y_mm + extent_y,
            )
        )
    return (
        min(item[0] for item in boxes),
        min(item[1] for item in boxes),
        max(item[2] for item in boxes),
        max(item[3] for item in boxes),
    )


def _pad_rings(pad: CcaPad) -> tuple[tuple[Point, ...], ...]:
    if pad.shape == "unsupported":
        return ()
    if pad.polygon_rings_mm:
        return pad.polygon_rings_mm

    width = max(0.0, pad.size_x_mm)
    height = max(0.0, pad.size_y_mm)
    if width <= 0.0 or height <= 0.0:
        return ()
    shape = pad.shape.strip().casefold().replace("-", "_")
    if shape == "circle":
        local = _ellipse_points(width / 2.0, height / 2.0)
    elif shape in {"oval", "oblong"}:
        local = _roundrect_points(width, height, min(width, height) / 2.0)
    elif shape == "roundrect":
        ratio = min(0.5, max(0.0, float(pad.roundrect_rratio or 0.0)))
        local = _roundrect_points(width, height, min(width, height) * ratio)
    elif shape == "rect":
        local = (
            (-width / 2.0, -height / 2.0),
            (width / 2.0, -height / 2.0),
            (width / 2.0, height / 2.0),
            (-width / 2.0, height / 2.0),
        )
    else:
        return ()
    return (tuple(_transform(point, pad) for point in local),)


def _ellipse_points(
    radius_x: float, radius_y: float, *, count: int = 40
) -> tuple[Point, ...]:
    return tuple(
        (
            radius_x * math.cos(2.0 * math.pi * index / count),
            radius_y * math.sin(2.0 * math.pi * index / count),
        )
        for index in range(count)
    )


def _roundrect_points(width: float, height: float, radius: float) -> tuple[Point, ...]:
    radius = min(max(0.0, radius), width / 2.0, height / 2.0)
    if radius <= 0.0:
        return (
            (-width / 2.0, -height / 2.0),
            (width / 2.0, -height / 2.0),
            (width / 2.0, height / 2.0),
            (-width / 2.0, height / 2.0),
        )
    points: list[Point] = []
    for center_x, center_y, start_degrees in (
        (width / 2.0 - radius, -height / 2.0 + radius, -90.0),
        (width / 2.0 - radius, height / 2.0 - radius, 0.0),
        (-width / 2.0 + radius, height / 2.0 - radius, 90.0),
        (-width / 2.0 + radius, -height / 2.0 + radius, 180.0),
    ):
        points.extend(
            (
                center_x + radius * math.cos(math.radians(start_degrees + step * 15.0)),
                center_y + radius * math.sin(math.radians(start_degrees + step * 15.0)),
            )
            for step in range(7)
        )
    return tuple(points)


def _transform(point: Point, pad: CcaPad) -> Point:
    angle = math.radians(pad.angle_degrees)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (
        pad.x_mm + point[0] * cosine - point[1] * sine,
        pad.y_mm + point[0] * sine + point[1] * cosine,
    )


def _closed_ring_segments(ring: tuple[Point, ...]) -> tuple[Segment, ...]:
    if len(ring) < 2:
        return ()
    return tuple(
        (ring[index], ring[(index + 1) % len(ring)]) for index in range(len(ring))
    )
