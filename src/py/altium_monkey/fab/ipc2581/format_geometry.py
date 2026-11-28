"""IPC-2581 shape identities, placements, and scalar formatting."""

from __future__ import annotations

import hashlib
import math
from datetime import datetime
from decimal import Decimal, localcontext

from altium_monkey.geom.affine_semantic_kernel import affine_determinant
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
)

from .model import PcbIpc2581ExportError, _ContourArc, _StandardShape


def _planar_standard_shape(
    geometry: GeomPlanarRegion, affected_ref: str
) -> _StandardShape:
    """A land's or pin's hole-free region as a contour, counter-clockwise:
    a ring stated clockwise is written reversed, a repeated vertex once,
    each arc from its stated centre (an arc of no radius as a line)."""

    steps = _contour_steps(geometry, affected_ref)
    arcs = tuple(
        _ContourArc(index, bulge[0], bulge[1], bulge[2])
        for index, (_, bulge) in enumerate(steps)
        if bulge is not None
    )
    return _StandardShape(
        "contour",
        0,
        0,
        points_nm=tuple(point for point, _ in steps),
        contour_arcs=arcs,
    )


def _contour_steps(
    geometry: GeomPlanarRegion, affected_ref: str
) -> list[tuple[tuple[int, int], _Bulge | None]]:
    """The region's ring as vertices, each with the arc to the next one
    (None for a line), counter-clockwise and with no repeated vertex."""

    ring = geometry.outer
    if geometry.holes or len(ring.points) != len(ring.segs):
        raise PcbIpc2581ExportError(
            "unsupported_land_contour",
            f"land {affected_ref!r} requires one hole-free analytic contour",
        )
    points = [(point.x, point.y) for point in ring.points]
    steps = _without_repeats(
        [
            (
                start,
                _bulge(start, points[(index + 1) % len(points)], segment, affected_ref),
            )
            for index, (start, segment) in enumerate(
                zip(points, ring.segs, strict=True)
            )
        ]
    )
    if _signed_area(steps) < 0:
        steps = _reversed(steps)
    if len(steps) < 2 or (len(steps) < 3 and all(b is None for _, b in steps)):
        raise PcbIpc2581ExportError(
            "invalid_land_contour", f"land {affected_ref!r} encloses no area"
        )
    return steps


# An arc's centre and whether it turns clockwise.
_Bulge = tuple[Decimal, Decimal, bool]


def _bulge(
    start: tuple[int, int], end: tuple[int, int], segment: object, affected_ref: str
) -> _Bulge | None:
    """A segment's arc from ``start`` to ``end``, or None for a line (an arc
    whose centre is its start has no radius, and is a line)."""

    if isinstance(segment, GeomPathSegmentLine):
        return None
    if isinstance(segment, GeomPathSegmentCircularArc):
        if (segment.center.x, segment.center.y) == start:
            return None
        centre = (Decimal(segment.center.x), Decimal(segment.center.y))
    elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
        centre = _radius_contour_arc_center(start, end, segment, affected_ref)
    else:
        raise PcbIpc2581ExportError(
            "unsupported_land_contour",
            f"land {affected_ref!r} uses unsupported analytic segment",
        )
    return centre[0], centre[1], segment.direction == "cw"


def _without_repeats(
    steps: list[tuple[tuple[int, int], _Bulge | None]],
) -> list[tuple[tuple[int, int], _Bulge | None]]:
    """The ring less each line of no length (a vertex repeated)."""

    count = len(steps)
    return [
        step
        for index, step in enumerate(steps)
        if step[1] is not None or step[0] != steps[(index + 1) % count][0]
    ]


def _signed_area(steps: list[tuple[tuple[int, int], _Bulge | None]]) -> float:
    """Twice the ring's signed area, each arc by its midpoint as well."""

    ring: list[tuple[float, float]] = []
    count = len(steps)
    for index, (start, bulge) in enumerate(steps):
        ring.append((float(start[0]), float(start[1])))
        if bulge is not None:
            ring.append(_arc_middle(start, steps[(index + 1) % count][0], bulge))
    return sum(
        a[0] * b[1] - b[0] * a[1]
        for a, b in zip(ring, ring[1:] + ring[:1], strict=True)
    )


def _arc_middle(
    start: tuple[int, int], end: tuple[int, int], bulge: _Bulge
) -> tuple[float, float]:
    cx, cy = float(bulge[0]), float(bulge[1])
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    a1 = math.atan2(end[1] - cy, end[0] - cx)
    sweep = a1 - a0
    if bulge[2]:
        while sweep >= 0.0:
            sweep -= 2.0 * math.pi
    else:
        while sweep <= 0.0:
            sweep += 2.0 * math.pi
    radius = math.dist((cx, cy), start)
    middle = a0 + sweep / 2
    return cx + radius * math.cos(middle), cy + radius * math.sin(middle)


def _reversed(
    steps: list[tuple[tuple[int, int], _Bulge | None]],
) -> list[tuple[tuple[int, int], _Bulge | None]]:
    """The ring the other way round: each segment from its end to its start,
    an arc turning the other way about its centre."""

    count = len(steps)
    found: list[tuple[tuple[int, int], _Bulge | None]] = []
    for offset in range(count):
        index = (count - offset) % count
        bulge = steps[(index - 1) % count][1]
        turned = None if bulge is None else (bulge[0], bulge[1], not bulge[2])
        found.append((steps[index][0], turned))
    return found


def _radius_contour_arc_center(
    start: tuple[int, int],
    end: tuple[int, int],
    segment: GeomPathSegmentCircularArcByRadius,
    affected_ref: str,
) -> tuple[Decimal, Decimal]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    chord_squared = dx * dx + dy * dy
    radius = segment.radius
    if radius <= 0 or chord_squared == 0 or chord_squared > 4 * radius * radius:
        raise PcbIpc2581ExportError(
            "invalid_land_contour", f"land {affected_ref!r} has an invalid radius arc"
        )
    with localcontext() as context:
        context.prec = 40
        chord = Decimal(chord_squared).sqrt()
        height = (Decimal(radius * radius) - Decimal(chord_squared) / 4).sqrt()
        side = 1 if (segment.direction == "ccw") != segment.major_arc else -1
        center_x = Decimal(start[0] + end[0]) / 2 - side * Decimal(dy) * height / chord
        center_y = Decimal(start[1] + end[1]) / 2 + side * Decimal(dx) * height / chord
    return center_x.quantize(Decimal("0.001")), center_y.quantize(Decimal("0.001"))


def _shape_source_id(shape: _StandardShape) -> str:
    if shape.kind == "contour":
        source = "|".join(f"{x},{y}" for x, y in shape.points_nm)
        source += "".join(
            f"|arc:{arc.index},{arc.center_x_nm},{arc.center_y_nm},{int(arc.clockwise)}"
            for arc in shape.contour_arcs
        )
        # codec: hash input
        return f"contour_{hashlib.sha256(source.encode('ascii')).hexdigest()}"
    base = f"{shape.kind}_{shape.width_nm}_{shape.height_nm}"
    return f"{base}_{shape.radius_nm}" if shape.radius_nm else base


def _rigid_xform_attributes(
    transform: GeomAffine2D,
    affected_ref: str,
) -> dict[str, str]:
    """The Xform of a placed land or opening; a mirrored placement (an
    embedded board drawn flipped) is the IPC-2581 mirror and its rotation."""

    if affine_determinant(transform) < 0.0:
        return _placement_xform_attributes(transform, affected_ref)
    coefficients = (transform.a, transform.b, transform.c, transform.d)
    unit_columns = math.isclose(
        math.hypot(transform.a, transform.b), 1.0, rel_tol=0.0, abs_tol=1e-12
    ) and math.isclose(
        math.hypot(transform.c, transform.d),
        1.0,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    orthogonal = math.isclose(
        transform.a * transform.c + transform.b * transform.d,
        0.0,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    determinant = affine_determinant(transform)
    if (
        not all(math.isfinite(value) for value in coefficients)
        or not unit_columns
        or not orthogonal
        or not math.isclose(determinant, 1.0, rel_tol=0.0, abs_tol=1e-12)
    ):
        raise PcbIpc2581ExportError(
            "unsupported_feature_transform",
            f"standard land {affected_ref!r} does not use a rigid rotation",
        )
    return _rotation_attributes(transform)


def _rotation_attributes(transform: GeomAffine2D) -> dict[str, str]:
    rotation = math.degrees(math.atan2(transform.b, transform.a)) % 360.0
    nearest_degree = round(rotation)
    if math.isclose(rotation, nearest_degree, rel_tol=0.0, abs_tol=1e-9):
        rotation = float(nearest_degree % 360)
    if math.isclose(rotation, 0.0, abs_tol=1e-9) or math.isclose(
        rotation, 360.0, abs_tol=1e-9
    ):
        return {}
    return {"rotation": _decimal_number(rotation)}


def _placement_xform_attributes(
    transform: GeomAffine2D,
    affected_ref: str,
) -> dict[str, str]:
    if affine_determinant(transform) > 0.0:
        return _rigid_xform_attributes(transform, affected_ref)
    reflected = transform.compose(
        GeomAffine2D(a=-1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0)
    )
    return {"mirror": "true", **_rigid_xform_attributes(reflected, affected_ref)}


def _xsd_datetime(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("generated_at must include a UTC offset")
    result = value.isoformat(timespec="seconds")
    return result.removesuffix("+00:00") + "Z" if result.endswith("+00:00") else result


def _nm(value: int | float | Decimal) -> str:
    """Nanometres as millimetres, with no trailing zeros and no ``-0``."""

    if type(value) is int:
        return _whole_nm(value)
    if type(value) is float and value.is_integer():
        return _whole_nm(int(value))
    decimal = Decimal(value) / Decimal(1_000_000)
    result = format(decimal.normalize(), "f")
    return "0" if result == "-0" else result


def _whole_nm(value: int) -> str:
    """Whole nanometres as millimetres: the digits ``_nm`` writes, without a
    decimal division (most of the document's numbers are whole)."""

    whole, fraction = divmod(abs(value), 1_000_000)
    sign = "-" if value < 0 else ""
    if not fraction:
        return f"{sign}{whole}" if whole else "0"
    return f"{sign}{whole}.{fraction:06d}".rstrip("0")


def _decimal_number(value: float) -> str:
    result = format(Decimal(str(value)).normalize(), "f")
    return "0" if result == "-0" else result


def _line_end(cap: str) -> str:
    return {"butt": "NONE", "round": "ROUND", "square": "SQUARE"}[cap]
