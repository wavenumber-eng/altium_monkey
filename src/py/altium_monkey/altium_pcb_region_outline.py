"""Exact line/arc Region outlines and Altium's flattened PcbLib contour.

A PcbLib footprint Region with arcs is one ordinary Region record carrying
both forms: the exact vertices in indexed properties (`MAINCONTOURVERTEXCOUNT`,
`KINDn`, `VXn`, ...) and a flattened binary64 contour that encloses the true
shape.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

#: Altium's default `ARCRESOLUTION`, in internal units.
PCB_REGION_DEFAULT_ARC_RESOLUTION_IU = 5000
#: The `ARCRESOLUTION` Altium saves on every custom-pad body (0.1 mil).
PCB_CUSTOM_PAD_ARC_RESOLUTION_IU = 1000
#: Altium generates a multiple of this many segments per arc.
_SEGMENT_GROUP = 4


@dataclass(frozen=True)
class PcbRegionArc:
    """
    A circular arc from its outline vertex to the next vertex, in mils.

    Give either Altium's fields (`radius_mils`, `start_angle_degrees`,
    `end_angle_degrees`; Altium's arc runs counterclockwise from start to
    end) or the A0-style `clockwise` direction, from which the radius and
    angles follow from the two endpoints and the center.
    """

    center_mils: tuple[float, float]
    radius_mils: float | None = None
    start_angle_degrees: float | None = None
    end_angle_degrees: float | None = None
    clockwise: bool | None = None


@dataclass(frozen=True)
class PcbRegionOutlineVertex:
    """One Region outline vertex in mils; `arc` runs from it to the next vertex."""

    x_mils: float
    y_mils: float
    arc: PcbRegionArc | None = None


@dataclass(frozen=True)
class PcbRegionNativeVertex:
    """One resolved outline vertex in Altium's stored fields (internal units)."""

    x: int
    y: int
    is_round: bool = False
    center_x: int = 0
    center_y: int = 0
    radius: int = 0
    start_angle: float = 0.0
    end_angle: float = 0.0

    def to_outline_vertex(self) -> PcbRegionOutlineVertex:
        arc = None
        if self.is_round:
            arc = PcbRegionArc(
                center_mils=(self.center_x / 10000.0, self.center_y / 10000.0),
                radius_mils=self.radius / 10000.0,
                start_angle_degrees=self.start_angle,
                end_angle_degrees=self.end_angle,
            )
        return PcbRegionOutlineVertex(self.x / 10000.0, self.y / 10000.0, arc)


OutlinePoint = tuple[float, float] | PcbRegionOutlineVertex


def outline_has_arc(points: Sequence[OutlinePoint]) -> bool:
    """True when any vertex of an authoring outline carries an arc."""
    return any(
        isinstance(point, PcbRegionOutlineVertex) and point.arc is not None
        for point in points
    )


from .altium_pcb_stream_helpers import mil_to_internal_units as _internal_units


def _native_angle(radians: float) -> float:
    """An endpoint angle in Altium's (0, 360] degree range."""
    degrees = math.degrees(radians) % 360.0
    return 360.0 if degrees == 0.0 else degrees


def resolve_outline(points: Sequence[OutlinePoint]) -> list[PcbRegionNativeVertex]:
    """Resolve an authoring outline into Altium's stored vertex fields."""
    vertices = [
        point
        if isinstance(point, PcbRegionOutlineVertex)
        else PcbRegionOutlineVertex(float(point[0]), float(point[1]))
        for point in points
    ]
    if len(vertices) >= 2 and _same_point(vertices[0], vertices[-1]):
        vertices = vertices[:-1]
    resolved: list[PcbRegionNativeVertex] = []
    for index, vertex in enumerate(vertices):
        x, y = _internal_units(vertex.x_mils), _internal_units(vertex.y_mils)
        if vertex.arc is None:
            resolved.append(PcbRegionNativeVertex(x, y))
            continue
        following = vertices[(index + 1) % len(vertices)]
        resolved.append(_resolve_arc_vertex(x, y, vertex.arc, following, index))
    return resolved


def _same_point(a: PcbRegionOutlineVertex, b: PcbRegionOutlineVertex) -> bool:
    return (_internal_units(a.x_mils), _internal_units(a.y_mils)) == (
        _internal_units(b.x_mils),
        _internal_units(b.y_mils),
    )


def _resolve_arc_vertex(
    x: int,
    y: int,
    arc: PcbRegionArc,
    following: PcbRegionOutlineVertex,
    index: int,
) -> PcbRegionNativeVertex:
    cx = _internal_units(arc.center_mils[0])
    cy = _internal_units(arc.center_mils[1])
    explicit = (arc.radius_mils, arc.start_angle_degrees, arc.end_angle_degrees)
    if all(value is not None for value in explicit):
        radius = _internal_units(float(arc.radius_mils or 0.0))
        start = float(arc.start_angle_degrees or 0.0)
        end = float(arc.end_angle_degrees or 0.0)
    elif arc.clockwise is not None and all(value is None for value in explicit):
        nx = _internal_units(following.x_mils)
        ny = _internal_units(following.y_mils)
        radius = int(round(math.hypot(x - cx, y - cy)))
        here = _native_angle(math.atan2(y - cy, x - cx))
        there = _native_angle(math.atan2(ny - cy, nx - cx))
        start, end = (there, here) if arc.clockwise else (here, there)
    else:
        raise ValueError(
            f"Region arc {index} needs either radius and start/end angles "
            "or a clockwise direction"
        )
    if radius <= 0 or not math.isfinite(start) or not math.isfinite(end):
        raise ValueError(
            f"Region arc {index} needs a positive radius and finite angles"
        )
    return PcbRegionNativeVertex(x, y, True, cx, cy, radius, start, end)


def _is_clockwise(vertex: PcbRegionNativeVertex) -> bool:
    """Altium's clockwise-arc test: the vertex is nearer the end-angle point."""
    first = _polar_exact(vertex, vertex.radius, math.radians(vertex.start_angle))
    second = _polar_exact(vertex, vertex.radius, math.radians(vertex.end_angle))
    return math.dist(first, (vertex.x, vertex.y)) > math.dist(
        second, (vertex.x, vertex.y)
    )


def _arc_direction(vertex: PcbRegionNativeVertex) -> int:
    """+1 when the contour runs counterclockwise along the arc."""
    return -1 if _is_clockwise(vertex) else 1


def _arc_span(vertex: PcbRegionNativeVertex) -> float:
    span = (vertex.end_angle - vertex.start_angle) % 360.0
    return span if span else 360.0


def _signed_area(vertices: Sequence[PcbRegionNativeVertex]) -> float:
    area = 0.0
    count = len(vertices)
    for index, vertex in enumerate(vertices):
        following = vertices[(index + 1) % count]
        area += vertex.x * following.y - following.x * vertex.y
        if vertex.is_round:
            theta = math.radians(_arc_span(vertex))
            area += (
                _arc_direction(vertex) * vertex.radius**2 * (theta - math.sin(theta))
            )
    return area / 2.0


def _single(value: float) -> float:
    """`value` rounded to IEEE single precision, as Altium's float arithmetic."""
    return float(struct.unpack("<f", struct.pack("<f", value))[0])


def _degrees_to_radians(degrees: float) -> float:
    return (degrees * math.pi) / 180.0


def _arc_tessellation(
    radius: int, span: float, resolution: int, *, outside: bool
) -> tuple[int, float, float]:
    """
    Altium's segment count, step and point radius for one arc.

    Altium's arc contour (26.10.1.6):
    the fewest segments, in a multiple of four, that keep the polygon within
    the arc resolution. Outside an arc the points sit at radius / cos(half
    step); inside, on the circle. Radius and resolution are summed in single
    precision. A radius at or below the resolution gets no intermediate points.
    """
    tolerance = _single(float(max(100, resolution)))
    if outside:
        reach = _single(_single(float(radius)) + tolerance)
        if reach <= 0.0:
            return 0, span, float(radius)
        step = 2.0 * math.acos(float(radius) / reach)
    else:
        reach = _single(_single(float(radius)) - tolerance)
        if reach <= 0.0:
            return 0, span, float(radius)
        step = 2.0 * math.acos(reach / float(radius))
    count = int(math.ceil(span / step * 0.25)) * _SEGMENT_GROUP
    step = span / count
    point_radius = float(radius) / math.cos(0.5 * step) if outside else float(radius)
    return count, step, point_radius


def altium_segment_count(radius: int, span_degrees: float, resolution: int) -> int:
    """Altium's segment count for an arc that bulges outward (internal units)."""
    count, _, _ = _arc_tessellation(
        radius, math.radians(span_degrees), resolution, outside=True
    )
    return count


def altium_flattened_contour(
    vertices: Sequence[PcbRegionNativeVertex],
    *,
    arc_resolution: int = PCB_REGION_DEFAULT_ARC_RESOLUTION_IU,
    is_hole: bool = False,
) -> list[tuple[int, int]]:
    """
    Altium's flattened binary contour for an exact line/arc outline.

    This follows Altium's polygon from a polygonal shape and its arc contour
    (26.10.1.6). A line writes its vertex. An arc that turns with the contour
    is tessellated outside the circle and one that turns against it on the
    circle, so the polygon encloses the true shape. An arc writes its start
    point unless it lies within sqrt(2) internal units of the previous point,
    then its half-step points, accumulating the step, then its end point on
    the same condition. Points are truncated to whole internal units.

    Altium Region holes are straight point contours (a region's hole is a
    point contour), so `is_hole` flattens an arc hole with the
    placements swapped: the hole polygon stays inside the true hole.
    """
    if not any(vertex.is_round for vertex in vertices):
        return [(vertex.x, vertex.y) for vertex in vertices]
    area = _signed_area(vertices)
    orientation = 0 if area == 0 else (1 if area > 0 else -1)
    points: list[tuple[int, int]] = []

    def add(x: float, y: float) -> None:
        points.append((math.trunc(x), math.trunc(y)))

    def far_from_last(x: float, y: float) -> bool:
        if not points:
            return True
        last_x, last_y = points[-1]
        return (last_x - x) ** 2 + (last_y - y) ** 2 > 2.0

    for vertex in vertices:
        if not vertex.is_round:
            points.append((vertex.x, vertex.y))
            continue
        clockwise = _is_clockwise(vertex)
        if clockwise:
            start = _degrees_to_radians(vertex.end_angle)
            end = _degrees_to_radians(vertex.start_angle)
            while start < end:
                end -= 2.0 * math.pi
        else:
            start = _degrees_to_radians(vertex.start_angle)
            end = _degrees_to_radians(vertex.end_angle)
            while start > end:
                end += 2.0 * math.pi
        direction = -1 if clockwise else 1
        outside = orientation != 0 and (direction == orientation) != is_hole
        count, step, point_radius = _arc_tessellation(
            vertex.radius, abs(end - start), arc_resolution, outside=outside
        )
        if end != start:
            step *= 1.0 if end > start else -1.0
        x, y = _polar_exact(vertex, vertex.radius, start)
        if far_from_last(x, y):
            add(x, y)
        angle = start + step * 0.5
        for _ in range(count):
            add(*_polar_exact(vertex, point_radius, angle))
            angle += step
        x, y = _polar_exact(vertex, vertex.radius, end)
        if far_from_last(x, y):
            add(x, y)
    return points


def _polar_exact(
    vertex: PcbRegionNativeVertex, radius: float, radians: float
) -> tuple[float, float]:
    return (
        math.cos(radians) * radius + vertex.center_x,
        math.sin(radians) * radius + vertex.center_y,
    )


def format_region_mil_token(value_iu: int) -> str:
    """Altium's mil spelling of a whole internal-unit value (`5mil`, `-2.9528mil`)."""
    sign = "-" if value_iu < 0 else ""
    whole, fraction = divmod(abs(int(value_iu)), 10000)
    if not fraction:
        return f"{sign}{whole}mil"
    return f"{sign}{whole}.{f'{fraction:04d}'.rstrip('0')}mil"


def format_region_angle_token(value: float) -> str:
    """
    Altium's ordinary PcbLib indexed angle spelling (` 9.00000000000000E+0001`).

    Nonnegative values carry a leading space. Seventeen significant digits
    replace fourteen when fourteen would not keep the exact value.
    """
    value = 0.0 if value == 0.0 else float(value)
    text = f"{value:.14E}"
    if float(text) != value:
        text = f"{value:.16E}"
    mantissa, exponent = text.split("E", 1)
    token = f"{mantissa}E{exponent[0]}{exponent[1:].zfill(4)}"
    return token if token.startswith("-") else f" {token}"


def outline_vertex_property_text(vertices: Sequence[PcbRegionNativeVertex]) -> str:
    """The `MAINCONTOURVERTEXCOUNT` and indexed vertex properties, `|`-joined."""
    parts = [f"MAINCONTOURVERTEXCOUNT={len(vertices)}"]
    for index, vertex in enumerate(vertices):
        round_ = vertex.is_round
        parts.extend(
            (
                f"KIND{index}={1 if round_ else 0}",
                f"VX{index}={format_region_mil_token(vertex.x)}",
                f"VY{index}={format_region_mil_token(vertex.y)}",
                f"CX{index}={format_region_mil_token(vertex.center_x if round_ else 0)}",
                f"CY{index}={format_region_mil_token(vertex.center_y if round_ else 0)}",
                f"SA{index}={format_region_angle_token(vertex.start_angle if round_ else 0.0)}",
                f"EA{index}={format_region_angle_token(vertex.end_angle if round_ else 0.0)}",
                f"R{index}={format_region_mil_token(vertex.radius if round_ else 0)}",
            )
        )
    return "|".join(parts)


def _property(properties: Mapping[str, str], key: str) -> str | None:
    wanted = key.upper()
    for name, value in properties.items():
        if str(name).upper() == wanted:
            return str(value)
    return None


def _parse_mil(value: str) -> int:
    text = value.strip().lower()
    if text.endswith("mil"):
        text = text[:-3]
    return _internal_units(float(text))


def inline_outline_from_properties(
    properties: Mapping[str, str],
) -> list[PcbRegionNativeVertex] | None:
    """
    The exact outline a PcbLib Region stores in indexed properties.

    None when the Region has no inline outline or an incomplete or malformed
    one; the flattened binary contour then stands alone.
    """
    count_text = _property(properties, "MAINCONTOURVERTEXCOUNT")
    if count_text is None:
        return None
    try:
        count = int(count_text.strip())
        if count < 2:
            return None
        vertices: list[PcbRegionNativeVertex] = []
        for index in range(count):
            fields = {
                key: _property(properties, f"{key}{index}")
                for key in ("KIND", "VX", "VY", "CX", "CY", "SA", "EA", "R")
            }
            if any(value is None for value in fields.values()):
                return None
            round_ = int(str(fields["KIND"]).strip()) == 1
            vertices.append(
                PcbRegionNativeVertex(
                    x=_parse_mil(str(fields["VX"])),
                    y=_parse_mil(str(fields["VY"])),
                    is_round=round_,
                    center_x=_parse_mil(str(fields["CX"])) if round_ else 0,
                    center_y=_parse_mil(str(fields["CY"])) if round_ else 0,
                    radius=_parse_mil(str(fields["R"])) if round_ else 0,
                    start_angle=_parse_angle(str(fields["SA"])) if round_ else 0.0,
                    end_angle=_parse_angle(str(fields["EA"])) if round_ else 0.0,
                )
            )
    except (ValueError, OverflowError):
        # A malformed or non-finite value (`inf`, `nan`, `1e999`) leaves the
        # flattened binary contour standing alone (Appz #739).
        return None
    return vertices


def _parse_angle(value: str) -> float:
    angle = float(value.strip())
    if not math.isfinite(angle):
        raise ValueError(f"angle {value!r} is not a finite number")
    return angle
