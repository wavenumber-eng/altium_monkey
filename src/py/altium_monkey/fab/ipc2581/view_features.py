"""IPC-2581 features of a Fab view's items: each stroke, area or land the
view states, as the IPC-2581B elements that hold its shape, written as text
(``xml_writer.XmlText``).

A stroke is a ``Line`` or ``Arc`` with its ``LineDesc``; a dot (a round
stroke within 100 nm of one point) is the ``Circle`` it covers. A text's
strokes are one ``UserSpecial`` of lines, its dots circles after it. An area
is its ``Circle``, ``RectCenter``, ring ``Arc`` or ``Contour``. An item
with no IPC-2581 form raises ``PcbIpc2581ExportError``, which the writer
reports and the rest of the document survives.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal

from msgspec import UnsetType

from altium_monkey.altium_text_helpers import xml_boolean
from altium_monkey.fab.geometry.placed import (
    PlacedPoint,
    dot_disk,
    points_without_extent,
)
from altium_monkey.fab.ipc2581.area_regions import area_region
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabLand,
    FabSeverity,
    FabStroke,
)
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomDisk2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomSweptPath2D,
)

from .format_geometry import (
    _line_end,
    _nm,
    _radius_contour_arc_center,
    _rigid_xform_attributes,
)
from .model import PcbIpc2581ExportError
from .view_shapes import ring
from .xml_writer import XmlText, attrs

# A view item written on a layer.
LayerItem = FabLand | FabStroke | FabArea
# Reports a note: its code, severity, message and the item it names.
Note = Callable[[str, FabSeverity, str, LayerItem], None]
# Writes one item's elements, reporting an item with no IPC-2581 form.
Guard = Callable[[XmlText, LayerItem, Callable[[XmlText], None]], None]


def placed(
    placement: GeomAffine2D | UnsetType, p: Coordinate2D | GeomPoint2D
) -> Coordinate2D:
    """A point of an item's shape on the board: as stated where the item has
    no placement, else placed by it (whole nanometres)."""

    if isinstance(placement, UnsetType):
        return Coordinate2D(p.x, p.y)
    return placement.apply_to_point(Coordinate2D(p.x, p.y))


def write_items(
    w: XmlText,
    items: Sequence[LayerItem],
    *,
    rect_fills: Callable[[FabArea | FabLand], bool],
    guard: Guard,
    note: Note,
) -> None:
    """Every item's features, a text's strokes as one group at its first
    stroke; ``rect_fills`` says which rectangles are written as
    ``RectCenter`` fills, ``guard`` writes one item's elements (reporting an
    item with no form)."""

    texts: dict[str, list[FabStroke]] = {}
    for item in items:
        if isinstance(item, FabStroke) and item.kind == "text_stroke":
            texts.setdefault(_text_key(item), []).append(item)
    for item in items:
        if isinstance(item, FabStroke):
            if item.kind != "text_stroke":
                guard(w, item, lambda out, s=item: write_stroke(out, s))
                continue
            group = texts.pop(_text_key(item), None)
            if group is not None:
                guard(w, item, lambda out, g=group: write_text_strokes(out, g, note))
            continue
        rect = rect_fills(item)
        guard(w, item, lambda out, a=item, r=rect: write_item(out, a, r))


def _text_key(stroke: FabStroke) -> str:
    return stroke.source if isinstance(stroke.source, str) else ""


def write_item(w: XmlText, item: FabArea | FabLand, rect: bool) -> None:
    """An area or land as its features: a disk its ``Circle``, a ring its
    full-turn ``Arc``, a rectangle its ``RectCenter`` where ``rect``, a
    region its ``Contour``, any other closed-set shape its outline."""

    shape = item.shape
    if isinstance(shape, GeomDisk2D):
        write_disk(w, placed(item.placement, shape.center), shape.radius)
    elif isinstance(shape, GeomAnnulus2D):
        _write_ring_route(w, item, shape)
    elif rect and isinstance(shape, GeomRectangle2D):
        _write_rect(w, item, shape)
    else:
        region = shape if isinstance(shape, GeomPlanarRegion) else area_region(shape)
        if region is None:
            raise PcbIpc2581ExportError(
                "unsupported_area_geometry",
                f"{item.source!r} uses {type(shape).__name__}",
            )
        _write_contour(w, item, region)


def _write_contour(
    w: XmlText, item: FabArea | FabLand, region: GeomPlanarRegion
) -> None:
    placement = item.placement
    transform = None if isinstance(placement, UnsetType) else placement
    w.open("Features")
    w.open("Contour")
    ring(w, region.outer, "Polygon", transform)
    for hole in region.holes:
        ring(w, hole, "Cutout", transform)
    w.close("Contour")
    w.close("Features")


def _write_rect(w: XmlText, item: FabArea | FabLand, shape: GeomRectangle2D) -> None:
    placement = item.placement
    xform = (
        {}
        if isinstance(placement, UnsetType)
        else _rigid_xform_attributes(placement, str(item.source))
    )
    centre = placed(placement, shape.center)
    w.open("Features")
    w.empty("Xform", attrs(xform))
    w.empty("Location", f' x="{_nm(centre.x)}" y="{_nm(centre.y)}"')
    w.empty("RectCenter", f' width="{_nm(shape.width)}" height="{_nm(shape.height)}"')
    w.close("Features")


def write_disk(w: XmlText, centre: Coordinate2D, radius: int) -> None:
    """A filled disk as a ``Circle`` feature."""

    w.open("Features")
    w.empty("Xform")
    w.empty("Location", f' x="{_nm(centre.x)}" y="{_nm(centre.y)}"')
    w.empty("Circle", f' diameter="{_nm(2 * radius)}"')
    w.close("Features")


def _write_ring_route(
    w: XmlText, item: FabArea | FabLand, shape: GeomAnnulus2D
) -> None:
    """A ring (a full turn of a stroke) as the full-turn ``Arc`` of its
    centreline, round, of the ring's width."""

    if shape.inner_radius <= 0 or shape.outer_radius <= shape.inner_radius:
        raise PcbIpc2581ExportError(
            "invalid_route_geometry", f"ring {item.source!r} has invalid radii"
        )
    centre = placed(item.placement, shape.center)
    start_x = _nm(
        Decimal(centre.x) + Decimal(shape.inner_radius + shape.outer_radius) / 2
    )
    cx, cy = _nm(centre.x), _nm(centre.y)
    w.open("Features")
    w.open(
        "Arc",
        f' startX="{start_x}" startY="{cy}" endX="{start_x}" endY="{cy}"'
        f' centerX="{cx}" centerY="{cy}" clockwise="false"',
    )
    _line_desc(w, "ROUND", shape.outer_radius - shape.inner_radius)
    w.close("Arc")
    w.close("Features")


def _line_desc(w: XmlText, end: str, width: int) -> None:
    w.empty(
        "LineDesc",
        f' lineEnd="{end}" lineWidth="{_nm(width)}" lineProperty="SOLID"',
    )


def _ends(stroke: FabStroke) -> tuple[GeomPoint2D, GeomPoint2D]:
    points = stroke.shape.path.points
    if len(points) != 2 or len(stroke.shape.path.segs) != 1:
        raise PcbIpc2581ExportError(
            "invalid_route_geometry", f"stroke {stroke.source!r} is not one segment"
        )
    return points[0], points[1]


def write_stroke(w: XmlText, stroke: FabStroke) -> None:
    """One stroke: a ``Line`` or ``Arc`` with its line end and width; a dot
    the ``Circle`` it covers; a line of no length and no width nothing."""

    path: GeomSweptPath2D = stroke.shape
    start, end = _ends(stroke)
    segment = path.path.segs[0]
    if isinstance(segment, GeomPathSegmentLine):
        disk = _dot((start.x, start.y), (end.x, end.y), None, path)
        if disk is not None:
            write_dot(w, disk)
            return
        if path.width <= 0 and points_without_extent(
            (start.x, start.y), (end.x, end.y)
        ):
            return
        tag, attributes = "Line", _endpoints(start, end)
    elif isinstance(
        segment, (GeomPathSegmentCircularArc, GeomPathSegmentCircularArcByRadius)
    ):
        tag, attributes = "Arc", _arc_attributes(stroke, start, end, segment)
    else:
        raise PcbIpc2581ExportError(
            "unsupported_route_segment",
            f"unsupported route segment {type(segment).__name__}",
        )
    w.open("Features")
    w.open(tag, attributes)
    _line_desc(w, _line_end(path.cap), path.width)
    w.close(tag)
    w.close("Features")


def _arc_attributes(
    stroke: FabStroke,
    start: GeomPoint2D,
    end: GeomPoint2D,
    segment: GeomPathSegmentCircularArc | GeomPathSegmentCircularArcByRadius,
) -> str:
    if isinstance(segment, GeomPathSegmentCircularArc):
        centre_x, centre_y = Decimal(segment.center.x), Decimal(segment.center.y)
    else:
        centre_x, centre_y = _radius_contour_arc_center(
            (start.x, start.y), (end.x, end.y), segment, str(stroke.source)
        )
        centre_x, centre_y = Decimal(round(centre_x)), Decimal(round(centre_y))
    return (
        f'{_endpoints(start, end)} centerX="{_nm(centre_x)}"'
        f' centerY="{_nm(centre_y)}"'
        f' clockwise="{xml_boolean(segment.direction == "cw")}"'
    )


def _endpoints(start: GeomPoint2D, end: GeomPoint2D) -> str:
    return (
        f' startX="{_nm(start.x)}" startY="{_nm(start.y)}"'
        f' endX="{_nm(end.x)}" endY="{_nm(end.y)}"'
    )


def _dot(
    start: PlacedPoint,
    end: PlacedPoint,
    centre: PlacedPoint | None,
    path: GeomSweptPath2D,
) -> tuple[PlacedPoint, float] | None:
    """A stroke's disk where it is a dot (``placed.dot_disk``)."""

    return dot_disk(start, end, centre, path.width, path.cap)


def _half_nm(value: float) -> Decimal:
    """A coordinate on the half-nanometre grid a midpoint of whole ones lies on."""

    return Decimal(round(2 * value)) / 2


def write_dot(w: XmlText, disk: tuple[PlacedPoint, float]) -> None:
    """A dot as the circle it covers (``placed.dot_disk``)."""

    (x, y), radius = disk
    w.open("Features")
    w.empty("Xform")
    w.empty("Location", f' x="{_nm(_half_nm(x))}" y="{_nm(_half_nm(y))}"')
    w.empty("Circle", f' diameter="{_nm(_half_nm(2 * radius))}"')
    w.close("Features")


def write_text_strokes(w: XmlText, strokes: Sequence[FabStroke], note: Note) -> None:
    """One text's strokes as one ``UserSpecial`` of lines; each dot (such as
    the default stroke font's i and j dots) its own circle feature after it,
    never a line of no length. A dot of no width is not written and is
    reported."""

    lines: list[tuple[GeomPoint2D, GeomPoint2D, GeomSweptPath2D]] = []
    dots: list[tuple[PlacedPoint, float]] = []
    for stroke in strokes:
        start, end = _ends(stroke)
        path = stroke.shape
        if not isinstance(path.path.segs[0], GeomPathSegmentLine):
            raise PcbIpc2581ExportError(
                "unsupported_text_geometry",
                f"text stroke {stroke.source!r} is not one line",
            )
        ends = ((start.x, start.y), (end.x, end.y))
        if path.width <= 0 and points_without_extent(*ends):
            note(
                "ipc2581_dot_without_width",
                "warning",
                f"text stroke {stroke.source!r} is not written: it has no length "
                "and no width.",
                stroke,
            )
        elif (disk := _dot(*ends, None, path)) is not None:
            dots.append(disk)
        else:
            lines.append((start, end, path))
    if lines:
        w.open("Features")
        w.open("UserSpecial")
        for start, end, path in lines:
            w.open("Line", _endpoints(start, end))
            _line_desc(w, _line_end(path.cap), path.width)
            w.close("Line")
        w.close("UserSpecial")
        w.close("Features")
    for disk in dots:
        write_dot(w, disk)


__all__ = [
    "Guard",
    "LayerItem",
    "Note",
    "placed",
    "write_disk",
    "write_dot",
    "write_item",
    "write_items",
    "write_stroke",
    "write_text_strokes",
]
