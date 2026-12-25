"""Closed-set areas as planar regions of lines and arcs, for contour output."""

from __future__ import annotations

from altium_monkey.fab.odbpp.area_regions import (
    _arc,
    _corners,
    _offset,
    _point,
    _rounded_ring,
)
from altium_monkey.geom.generated import (
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPlanarRegion,
    GeomRectangle2D,
    GeomRoundedRectangle2D,
)


def area_region(geometry: object) -> GeomPlanarRegion | None:
    """The outline of a disk, rectangle, capsule or rounded rectangle, counter
    clockwise in the shape's own frame; ``None`` for any other geometry."""

    if isinstance(geometry, GeomDisk2D):
        centre = (float(geometry.center.x), float(geometry.center.y))
        return _rounded_ring([centre], float(geometry.radius))
    if isinstance(geometry, GeomRectangle2D):
        return _rounded_ring(
            _corners(geometry.center, geometry.width, geometry.height), 0.0
        )
    if isinstance(geometry, GeomCapsule2D):
        reach = max(0.0, (geometry.length - geometry.width) / 2)
        x, y = float(geometry.center.x), float(geometry.center.y)
        centres = [(x + reach, y), (x - reach, y)] if reach else [(x, y)]
        return _rounded_ring(centres, geometry.width / 2)
    if isinstance(geometry, GeomRoundedRectangle2D):
        radius = min(geometry.radius, geometry.width / 2, geometry.height / 2)
        inner = _corners(
            geometry.center, geometry.width - 2 * radius, geometry.height - 2 * radius
        )
        return _rounded_ring(inner, float(radius))
    if isinstance(geometry, GeomChamferedRectangle2D):
        from altium_monkey.fab.view.pcb_fab_view import chamfered_rectangle_region

        return chamfered_rectangle_region(geometry)
    return None


__all__ = ["_arc", "_corners", "_offset", "_point", "_rounded_ring", "area_region"]
