"""IPC-2581 shapes as text (``xml_writer.XmlText``): rings of lines and
arcs, the dictionary's standard shapes and slot outlines. Formatting only."""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import Decimal, localcontext
from typing import Literal

from altium_monkey.altium_text_helpers import xml_boolean
from altium_monkey.geom.affine_semantic_kernel import affine_determinant
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomCapsule2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
)

from .format_geometry import _nm, _radius_contour_arc_center
from .model import PcbIpc2581ExportError, _StandardShape
from .xml_writer import XmlText

# A ring point placed on the board, as whole nanometres.
_PointPlacer = Callable[[Coordinate2D | GeomPoint2D], tuple[int, int]]


def point(x: int | float | Decimal, y: int | float | Decimal) -> str:
    return f' x="{_nm(x)}" y="{_nm(y)}"'


def curve(
    x: int | float | Decimal,
    y: int | float | Decimal,
    centre_x: int | float | Decimal,
    centre_y: int | float | Decimal,
    clockwise: str,
) -> str:
    return (
        f' x="{_nm(x)}" y="{_nm(y)}" centerX="{_nm(centre_x)}"'
        f' centerY="{_nm(centre_y)}" clockwise="{clockwise}"'
    )


def ring(
    w: XmlText,
    shape: GeomRing2D,
    element_name: Literal["Polygon", "Cutout"],
    transform: GeomAffine2D | None = None,
) -> None:
    """A ring of lines and arcs as a ``Polygon`` or ``Cutout``, its points
    placed by ``transform`` (none: as stated); a mirroring placement turns
    each arc the other way."""

    if len(shape.points) != len(shape.segs) or not shape.points:
        raise PcbIpc2581ExportError(
            "invalid_profile_geometry", "profile rings require one segment per point"
        )
    place = _point_placer(transform)
    w.open(element_name)
    start_x, start_y = place(shape.points[0])
    w.empty("PolyBegin", point(start_x, start_y))
    mirrored = transform is not None and affine_determinant(transform) < 0.0
    count = len(shape.points)
    for index, segment in enumerate(shape.segs):
        end_x, end_y = place(shape.points[(index + 1) % count])
        if isinstance(segment, GeomPathSegmentLine):
            w.empty("PolyStepSegment", point(end_x, end_y))
            continue
        if not isinstance(
            segment, (GeomPathSegmentCircularArc, GeomPathSegmentCircularArcByRadius)
        ):
            raise PcbIpc2581ExportError(
                "unsupported_profile_segment",
                f"unsupported analytic profile segment {type(segment).__name__}",
            )
        centre_x, centre_y = _arc_centre(shape, index, segment, place)
        clockwise = xml_boolean((segment.direction == "cw") != mirrored)
        w.empty("PolyStepCurve", curve(end_x, end_y, centre_x, centre_y, clockwise))
    w.close(element_name)


def _arc_centre(
    shape: GeomRing2D,
    index: int,
    segment: GeomPathSegmentCircularArc | GeomPathSegmentCircularArcByRadius,
    place: _PointPlacer,
) -> tuple[int, int]:
    if isinstance(segment, GeomPathSegmentCircularArc):
        return place(segment.center)
    start = shape.points[index]
    end = shape.points[(index + 1) % len(shape.points)]
    centre_x, centre_y = _radius_contour_arc_center(
        (start.x, start.y), (end.x, end.y), segment, "profile"
    )
    return place(Coordinate2D(round(centre_x), round(centre_y)))


def _point_placer(transform: GeomAffine2D | None) -> _PointPlacer:
    """Places a ring's points as ``GeomAffine2D.apply_to_point`` places each
    (rounded half to even); a ring with no transform keeps its points."""

    if transform is None:
        return _unplaced
    a, b, c, d = transform.a, transform.b, transform.c, transform.d
    tx, ty = transform.tx, transform.ty
    if not all(math.isfinite(value) for value in (a, b, c, d, tx, ty)):
        raise ValueError("affine transform must be finite")

    def place(p: Coordinate2D | GeomPoint2D) -> tuple[int, int]:
        x, y = float(p.x), float(p.y)
        return round((a * x) + (c * y) + tx), round((b * x) + (d * y) + ty)

    return place


def _unplaced(p: Coordinate2D | GeomPoint2D) -> tuple[int, int]:
    return p.x, p.y


def dictionary_entry(w: XmlText, identifier: str, shape: _StandardShape) -> None:
    """One ``EntryStandard`` of the dictionary."""

    w.open("EntryStandard", f' id="{identifier}"')
    if shape.kind == "circle":
        w.empty("Circle", f' diameter="{_nm(shape.width_nm)}"')
    elif shape.kind == "oval":
        w.empty(
            "Oval", f' width="{_nm(shape.width_nm)}" height="{_nm(shape.height_nm)}"'
        )
    elif shape.kind == "rounded_rectangle":
        _rounded_rectangle_contour(w, shape)
    elif shape.kind == "contour":
        _standard_contour(w, shape)
    else:
        w.empty(
            "RectCenter",
            f' width="{_nm(shape.width_nm)}" height="{_nm(shape.height_nm)}"',
        )
    w.close("EntryStandard")


def _standard_contour(w: XmlText, shape: _StandardShape) -> None:
    points = shape.points_nm
    if len(points) < 3:
        raise PcbIpc2581ExportError(
            "invalid_land_contour", "standard contour has fewer than three points"
        )
    w.open("Contour")
    w.open("Polygon")
    first = points[0]
    w.empty("PolyBegin", point(*first))
    arcs = {arc.index: arc for arc in shape.contour_arcs}
    for index, (x, y) in enumerate((*points[1:], first)):
        arc = arcs.get(index)
        if arc is None:
            w.empty("PolyStepSegment", point(x, y))
        else:
            w.empty(
                "PolyStepCurve",
                curve(
                    x, y, arc.center_x_nm, arc.center_y_nm, xml_boolean(arc.clockwise)
                ),
            )
    w.close("Polygon")
    w.close("Contour")


def _rounded_rectangle_contour(w: XmlText, shape: _StandardShape) -> None:
    half_width = Decimal(shape.width_nm) / 2
    half_height = Decimal(shape.height_nm) / 2
    radius = Decimal(shape.radius_nm)
    if not 0 < radius < min(half_width, half_height):
        raise PcbIpc2581ExportError(
            "invalid_rounded_land_geometry", "rounded corner radius is not interior"
        )
    w.open("Contour")
    w.open("Polygon")
    start = (half_width - radius, half_height)
    w.empty("PolyBegin", point(*start))
    corners = (
        (
            (-half_width + radius, half_height),
            (-half_width, half_height - radius),
            (-half_width + radius, half_height - radius),
        ),
        (
            (-half_width, -half_height + radius),
            (-half_width + radius, -half_height),
            (-half_width + radius, -half_height + radius),
        ),
        (
            (half_width - radius, -half_height),
            (half_width, -half_height + radius),
            (half_width - radius, -half_height + radius),
        ),
        (
            (half_width, half_height - radius),
            start,
            (half_width - radius, half_height - radius),
        ),
    )
    for line_end, arc_end, centre in corners:
        w.empty("PolyStepSegment", point(*line_end))
        w.empty("PolyStepCurve", curve(*arc_end, *centre, "false"))
    w.close("Polygon")
    w.close("Contour")


def square_hole_polygon(
    w: XmlText, shape: GeomRectangle2D, transform: GeomAffine2D
) -> None:
    """A rectangular hole's outline, its corners placed exactly."""

    with localcontext() as context:
        context.prec = 64
        half_x, half_y = Decimal(shape.width) / 2, Decimal(shape.height) / 2
        cx, cy = Decimal(shape.center.x), Decimal(shape.center.y)
        local = (
            (cx + half_x, cy + half_y),
            (cx - half_x, cy + half_y),
            (cx - half_x, cy - half_y),
            (cx + half_x, cy - half_y),
        )
        a, b, c, d = (
            Decimal(str(value))
            for value in (transform.a, transform.b, transform.c, transform.d)
        )
        tx, ty = Decimal(str(transform.tx)), Decimal(str(transform.ty))
        placed = [(tx + a * x + c * y, ty + b * x + d * y) for x, y in local]
        w.open("Polygon")
        w.empty("PolyBegin", point(*placed[0]))
        for corner in (*placed[1:], placed[0]):
            w.empty("PolyStepSegment", point(*corner))
        w.close("Polygon")


def slot_polygon(
    w: XmlText, shape: GeomCapsule2D, transform: GeomAffine2D, ref: str
) -> None:
    """A slot's outline: its two sides and its two round ends, placed
    exactly."""

    if shape.length <= shape.width:
        raise PcbIpc2581ExportError(
            "invalid_hole_geometry", f"slot {ref!r} is not elongated"
        )
    with localcontext() as context:
        context.prec = 64
        axis_x, axis_y = Decimal(str(transform.a)), Decimal(str(transform.b))
        normal_x, normal_y = Decimal(str(transform.c)), Decimal(str(transform.d))
        origin_x = (
            Decimal(str(transform.tx))
            + axis_x * shape.center.x
            + normal_x * shape.center.y
        )
        origin_y = (
            Decimal(str(transform.ty))
            + axis_y * shape.center.x
            + normal_y * shape.center.y
        )
        half = Decimal(shape.length - shape.width) / 2
        radius = Decimal(shape.width) / 2
        left = (origin_x - axis_x * half, origin_y - axis_y * half)
        right = (origin_x + axis_x * half, origin_y + axis_y * half)
        radial = (normal_x * radius, normal_y * radius)
        top_left = (left[0] + radial[0], left[1] + radial[1])
        top_right = (right[0] + radial[0], right[1] + radial[1])
        bottom_right = (right[0] - radial[0], right[1] - radial[1])
        bottom_left = (left[0] - radial[0], left[1] - radial[1])
        w.open("Polygon")
        w.empty("PolyBegin", point(*top_left))
        w.empty("PolyStepSegment", point(*top_right))
        w.empty("PolyStepCurve", curve(*bottom_right, *right, "true"))
        w.empty("PolyStepSegment", point(*bottom_left))
        w.empty("PolyStepCurve", curve(*top_left, *left, "true"))
        w.close("Polygon")


__all__ = [
    "curve",
    "dictionary_entry",
    "point",
    "ring",
    "slot_polygon",
    "square_hole_polygon",
]
