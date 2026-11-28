"""Private analytic Geom-to-SVG encoding with explicit page origins."""

from __future__ import annotations
import math
from typing import Literal
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArc2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPath2D,
    GeomPathSegmentBezier,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentEllipticalArc,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomTrapezoid2D,
)

NM_PER_MM = 1_000_000.0


def format_number(value: float, *, precision: int = 6) -> str:
    text = f"{value:.{precision}f}".rstrip("0").rstrip(".")
    return text or "0"


def mm(value: float) -> float:
    return float(value) / NM_PER_MM


def x(value: float, *, origin_x_nm: float) -> float:
    return mm(float(value) - origin_x_nm)


def y(value: float, *, origin_y_nm: float) -> float:
    return mm(origin_y_nm - float(value))


def point(
    value: Coordinate2D | GeomPoint2D | tuple[int | float, int | float],
    *,
    origin_nm: tuple[float, float],
) -> tuple[float, float]:
    if isinstance(value, (Coordinate2D, GeomPoint2D)):
        point_x = value.x
        point_y = value.y
    else:
        point_x, point_y = value
    return (x(point_x, origin_x_nm=origin_nm[0]), y(point_y, origin_y_nm=origin_nm[1]))


def path_commands(
    path: GeomPath2D | GeomRing2D,
    *,
    closed: bool,
    precision: int = 6,
    origin_nm: tuple[float, float],
) -> str:
    if not path.points:
        return ""
    first = point(path.points[0], origin_nm=origin_nm)
    commands = [
        f"M {format_number(first[0], precision=precision)} {format_number(first[1], precision=precision)}"
    ]
    count = len(path.points)
    for index, segment in enumerate(path.segs):
        start = path.points[index]
        end = path.points[(index + 1) % count]
        end_svg = point(end, origin_nm=origin_nm)
        if isinstance(segment, GeomPathSegmentLine):
            commands.append(
                f"L {format_number(end_svg[0], precision=precision)} {format_number(end_svg[1], precision=precision)}"
            )
        elif isinstance(segment, GeomPathSegmentBezier):
            controls = [
                point(control_point, origin_nm=origin_nm)
                for control_point in segment.control_points
            ]
            operator = "Q" if len(controls) == 1 else "C"
            command_points = [*controls, end_svg]
            commands.append(
                operator
                + " "
                + " ".join(
                    (
                        f"{format_number(x, precision=precision)} {format_number(y, precision=precision)}"
                        for x, y in command_points
                    )
                )
            )
        elif isinstance(segment, GeomPathSegmentCircularArc):
            radius = math.hypot(start.x - segment.center.x, start.y - segment.center.y)
            commands.append(
                endpoint_arc_command(
                    rx_nm=radius,
                    ry_nm=radius,
                    x_rot_deg=0.0,
                    direction=segment.direction,
                    major_arc=segment.major_arc,
                    end=end_svg,
                    precision=precision,
                )
            )
        elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
            commands.append(
                endpoint_arc_command(
                    rx_nm=segment.radius,
                    ry_nm=segment.radius,
                    x_rot_deg=0.0,
                    direction=segment.direction,
                    major_arc=segment.major_arc,
                    end=end_svg,
                    precision=precision,
                )
            )
        elif isinstance(segment, GeomPathSegmentEllipticalArc):
            commands.append(
                endpoint_arc_command(
                    rx_nm=segment.rx,
                    ry_nm=segment.ry,
                    x_rot_deg=segment.x_rot,
                    direction=segment.direction,
                    major_arc=segment.major_arc,
                    end=end_svg,
                    precision=precision,
                )
            )
        else:
            raise TypeError(f"unsupported Geom path segment {type(segment).__name__}")
    if closed:
        commands.append("Z")
    return " ".join(commands)


def endpoint_arc_command(
    *,
    rx_nm: float,
    ry_nm: float,
    x_rot_deg: float,
    direction: str,
    major_arc: bool,
    end: tuple[float, float],
    precision: int = 6,
) -> str:
    return f"A {format_number(mm(rx_nm), precision=precision)} {format_number(mm(ry_nm), precision=precision)} {format_number(-float(x_rot_deg), precision=precision)} {(1 if major_arc else 0)} {(1 if direction == 'cw' else 0)} {format_number(end[0], precision=precision)} {format_number(end[1], precision=precision)}"


def arc_commands(
    arc: GeomArc2D, *, precision: int = 6, origin_nm: tuple[float, float]
) -> str:
    rotation = math.radians(float(arc.x_rot))

    def endpoint(angle_deg: float) -> tuple[float, float]:
        angle = math.radians(angle_deg)
        ux = float(arc.rx) * math.cos(angle)
        uy = float(arc.ry) * math.sin(angle)
        world_x = arc.center.x + ux * math.cos(rotation) - uy * math.sin(rotation)
        world_y = arc.center.y + ux * math.sin(rotation) + uy * math.cos(rotation)
        return (
            x(world_x, origin_x_nm=origin_nm[0]),
            y(world_y, origin_y_nm=origin_nm[1]),
        )

    start = endpoint(float(arc.start_angle))
    sweep = float(arc.sweep_angle)
    sweep_flag = 0 if sweep >= 0 else 1
    radius = f"{format_number(mm(arc.rx), precision=precision)} {format_number(mm(arc.ry), precision=precision)}"
    x_rotation = format_number(-float(arc.x_rot), precision=precision)
    commands = [
        f"M {format_number(start[0], precision=precision)} {format_number(start[1], precision=precision)}"
    ]
    parts = 2 if abs(sweep) >= 359.999999 else 1
    if 0.0 < abs(sweep) <= 360.0:
        parts = math.ceil(abs(sweep) / 90.0)
    for part in range(1, parts + 1):
        end = endpoint(float(arc.start_angle) + sweep * part / parts)
        large = 1 if abs(sweep / parts) > 180.0 else 0
        commands.append(
            f"A {radius} {x_rotation} {large} {sweep_flag} {format_number(end[0], precision=precision)} {format_number(end[1], precision=precision)}"
        )
    return " ".join(commands)


def area_commands(
    area: GeomArea2D, *, precision: int = 6, origin_nm: tuple[float, float]
) -> str:
    if isinstance(area, GeomPlanarRegion):
        rings = [area.outer, *area.holes]
        return " ".join(
            (
                path_commands(
                    ring, closed=True, precision=precision, origin_nm=origin_nm
                )
                for ring in rings
            )
        )
    if isinstance(area, GeomDisk2D):
        cx, cy = point(area.center, origin_nm=origin_nm)
        r = mm(area.radius)
        return f"M {format_number(cx + r, precision=precision)} {format_number(cy, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 1 0 {format_number(cx - r, precision=precision)} {format_number(cy, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 1 0 {format_number(cx + r, precision=precision)} {format_number(cy, precision=precision)} Z"
    if isinstance(area, GeomAnnulus2D):
        outer = area_commands(
            GeomDisk2D(area.center, area.outer_radius),
            precision=precision,
            origin_nm=origin_nm,
        )
        if area.inner_radius == 0:
            return outer
        inner = area_commands(
            GeomDisk2D(area.center, area.inner_radius),
            precision=precision,
            origin_nm=origin_nm,
        )
        return f"{outer} {inner}"
    cx, cy = point(area.center, origin_nm=origin_nm)
    if isinstance(area, GeomCapsule2D):
        half_line = (area.length - area.width) / 2
        r = mm(area.width) / 2
        x0, x1 = (
            x(area.center.x - half_line, origin_x_nm=origin_nm[0]),
            x(area.center.x + half_line, origin_x_nm=origin_nm[0]),
        )
        return f"M {format_number(x0, precision=precision)} {format_number(cy - r, precision=precision)} L {format_number(x1, precision=precision)} {format_number(cy - r, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 0 1 {format_number(x1, precision=precision)} {format_number(cy + r, precision=precision)} L {format_number(x0, precision=precision)} {format_number(cy + r, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 0 1 {format_number(x0, precision=precision)} {format_number(cy - r, precision=precision)} Z"
    half_w = area.width / 2
    half_h = area.height / 2
    left, right = (
        x(area.center.x - half_w, origin_x_nm=origin_nm[0]),
        x(area.center.x + half_w, origin_x_nm=origin_nm[0]),
    )
    top, bottom = (
        y(area.center.y + half_h, origin_y_nm=origin_nm[1]),
        y(area.center.y - half_h, origin_y_nm=origin_nm[1]),
    )
    if isinstance(area, GeomRoundedRectangle2D):
        r = mm(min(area.radius, int(half_w), int(half_h)))
        return f"M {format_number(left + r, precision=precision)} {format_number(top, precision=precision)} L {format_number(right - r, precision=precision)} {format_number(top, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 0 1 {format_number(right, precision=precision)} {format_number(top + r, precision=precision)} L {format_number(right, precision=precision)} {format_number(bottom - r, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 0 1 {format_number(right - r, precision=precision)} {format_number(bottom, precision=precision)} L {format_number(left + r, precision=precision)} {format_number(bottom, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 0 1 {format_number(left, precision=precision)} {format_number(bottom - r, precision=precision)} L {format_number(left, precision=precision)} {format_number(top + r, precision=precision)} A {format_number(r, precision=precision)} {format_number(r, precision=precision)} 0 0 1 {format_number(left + r, precision=precision)} {format_number(top, precision=precision)} Z"
    if isinstance(area, GeomChamferedRectangle2D):
        c = mm(min(area.chamfer, int(half_w), int(half_h)))
        corners = set(area.corners)
        points = [
            (left + c, bottom) if "lower_left" in corners else (left, bottom),
            (left, bottom - c) if "lower_left" in corners else None,
            (left, top + c) if "upper_left" in corners else (left, top),
            (left + c, top) if "upper_left" in corners else None,
            (right - c, top) if "upper_right" in corners else (right, top),
            (right, top + c) if "upper_right" in corners else None,
            (right, bottom - c) if "lower_right" in corners else (right, bottom),
            (right - c, bottom) if "lower_right" in corners else None,
        ]
        clean = [point for point in points if point is not None]
        return (
            "M "
            + " L ".join(
                (
                    f"{format_number(x, precision=precision)} {format_number(y, precision=precision)}"
                    for x, y in clean
                )
            )
            + " Z"
        )
    if isinstance(area, GeomTrapezoid2D):
        dx, dy = (mm(area.delta_x) / 2, mm(area.delta_y) / 2)
        points = (
            [
                (left - dx, bottom),
                (right + dx, bottom),
                (right - dx, top),
                (left + dx, top),
            ]
            if area.delta_x
            else [
                (left, bottom + dy),
                (right, bottom - dy),
                (right, top + dy),
                (left, top - dy),
            ]
        )
        return (
            "M "
            + " L ".join(
                (
                    f"{format_number(x, precision=precision)} {format_number(y, precision=precision)}"
                    for x, y in points
                )
            )
            + " Z"
        )
    if isinstance(area, GeomRectangle2D):
        return f"M {format_number(left, precision=precision)} {format_number(top, precision=precision)} L {format_number(right, precision=precision)} {format_number(top, precision=precision)} L {format_number(right, precision=precision)} {format_number(bottom, precision=precision)} L {format_number(left, precision=precision)} {format_number(bottom, precision=precision)} Z"
    raise ValueError(f"IR 2D SVG does not support area {type(area).__name__}")


def transform_attribute(
    xform: GeomAffine2D, *, precision: int = 6, origin_nm: tuple[float, float]
) -> str:
    values = (xform.a, xform.b, xform.c, xform.d, xform.tx, xform.ty)
    if values == (1.0, 0.0, 0.0, 1.0, 0.0, 0.0):
        return ""
    min_x, max_y = origin_nm
    e = (xform.a * min_x + xform.c * max_y + xform.tx - min_x) / NM_PER_MM
    f = (-xform.b * min_x - xform.d * max_y - xform.ty + max_y) / NM_PER_MM
    return f"matrix({format_number(xform.a, precision=precision)} {format_number(-xform.b, precision=precision)} {format_number(-xform.c, precision=precision)} {format_number(xform.d, precision=precision)} {format_number(e, precision=precision)} {format_number(f, precision=precision)})"


def capsule_element(
    area: GeomCapsule2D,
    *,
    orientation: Literal["rect_x", "rect_y"],
    precision: int,
    origin_nm: tuple[float, float],
    attributes: str,
    appearance: str,
) -> str:
    if not isinstance(area, GeomCapsule2D):
        raise TypeError(
            "rounded rectangle presentation requires actual capsule geometry"
        )
    if orientation not in {"rect_x", "rect_y"}:
        raise ValueError("unsupported capsule presentation orientation")
    cx, cy = point(area.center, origin_nm=origin_nm)
    width, height = (area.length, area.width)
    transform = ""
    if orientation == "rect_y":
        width, height = (height, width)
        transform = f' transform="rotate(-90 {format_number(cx, precision=precision)} {format_number(cy, precision=precision)})"'
    radius = mm(area.width) / 2
    return f'<rect {attributes} x="{format_number(cx - mm(width) / 2, precision=precision)}" y="{format_number(cy - mm(height) / 2, precision=precision)}" width="{format_number(mm(width), precision=precision)}" height="{format_number(mm(height), precision=precision)}" rx="{format_number(radius, precision=precision)}" ry="{format_number(radius, precision=precision)}" {appearance}{transform}/>'


def annotation_frame(xform: GeomAffine2D) -> tuple[float, float, float]:
    values = (xform.a, xform.b, xform.c, xform.d, xform.tx, xform.ty)
    if not all((math.isfinite(value) for value in values)):
        raise ValueError("annotation frame must be finite")
    if xform.a <= 0 or xform.b != 0 or xform.c != 0 or (xform.a != xform.d):
        raise ValueError(
            "annotation primitives require uniform positive scale and translation"
        )
    return (xform.a, xform.tx, xform.ty)


def _circle_attributes(
    cx: float, cy: float, scale: float, radius_nm: float, *, precision: int
) -> str:
    return f'cx="{format_number(cx, precision=precision)}" cy="{format_number(cy, precision=precision)}" r="{format_number(mm(scale * radius_nm), precision=precision)}"'


def _line_attributes(
    x1: float, y1: float, x2: float, y2: float, *, precision: int
) -> str:
    return f'x1="{format_number(x1, precision=precision)}" y1="{format_number(y1, precision=precision)}" x2="{format_number(x2, precision=precision)}" y2="{format_number(y2, precision=precision)}"'
