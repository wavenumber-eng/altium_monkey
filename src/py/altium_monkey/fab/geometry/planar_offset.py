"""Planar offsets of resolved regions, in whole nanometres: a region grown
or shrunk as Altium's contour maker grows or shrinks a mask or paste region
(``offset_region_contoured``), and a custom pad's opening grown or shrunk as
the Rust view chords it (``offset_region_chorded``). Arcs are flattened to
chords first."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable

from shapely import make_valid
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from altium_monkey.geom.generated.models import (
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRing2D,
)

# Within this distance along its circle of a half turn, an arc's two branches
# are the same arc (the Fab view's 100 nm drawing precision).
HALF_TURN_TOLERANCE_NM = 100.0


class PlanarInsetEmptyError(ValueError):
    """The inset shrinks the region away entirely."""


def _positive_line_ring(points: list[tuple[int, int]]) -> GeomRing2D:
    if len(points) > 1 and points[0] == points[-1]:
        points = points[:-1]
    if len(points) < 3:
        raise ValueError("planar offset ring needs three distinct points")
    area_twice = sum(
        ax * by - bx * ay
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1], strict=True)
    )
    if area_twice == 0:
        raise ValueError("planar offset ring has zero area")
    if area_twice < 0:
        points = points[::-1]
    return GeomRing2D(
        points=[GeomPoint2D(x, y) for x, y in points],
        segs=[GeomPathSegmentLine() for _ in points],
    )


def _flatten_ring(ring: GeomRing2D, tolerance_nm: float) -> list[tuple[float, float]]:
    """Flatten analytic ring segments to on-curve vertices within tolerance."""

    points = [(int(p[0]), int(p[1])) for p in ring.points]
    if len(ring.segs) != len(points):
        raise ValueError("ring segment count must match its point count")
    out: list[tuple[float, float]] = [(float(points[0][0]), float(points[0][1]))]
    count = len(points)
    for index, segment in enumerate(ring.segs):
        start = points[index]
        end = points[(index + 1) % count]
        if isinstance(segment, GeomPathSegmentLine):
            out.append((float(end[0]), float(end[1])))
            continue
        if isinstance(segment, GeomPathSegmentCircularArc):
            clockwise = segment.direction == "cw"
            center = (float(segment.center[0]), float(segment.center[1]))
        elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
            clockwise = segment.direction == "cw"
            center = _arc_center(
                start, end, segment.radius, clockwise, segment.major_arc
            )
        else:
            raise ValueError(f"unsupported ring segment {type(segment).__name__}")
        out.extend(
            _flatten_arc(start, end, center, clockwise, segment.major_arc, tolerance_nm)
        )
    if out[0] == out[-1]:
        out.pop()
    if len(out) < 3:
        raise ValueError("flattened ring needs three distinct points")
    return out


def _arc_center(
    start: tuple[int, int],
    end: tuple[int, int],
    radius: int,
    clockwise: bool,
    major: bool,
) -> tuple[float, float]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    chord = math.hypot(dx, dy)
    if chord <= 0.0 or chord > 2.0 * radius:
        raise ValueError("degenerate by-radius arc")
    height = math.sqrt(max(0.0, radius * radius - (chord / 2.0) ** 2))
    # The center sits on the side of the chord dictated by direction and
    # major/minor branch selection.
    if clockwise != major:
        height = -height
    mx = (start[0] + end[0]) / 2.0
    my = (start[1] + end[1]) / 2.0
    return (mx - dy * height / chord, my + dx * height / chord)


def _flatten_arc(
    start: tuple[int, int],
    end: tuple[int, int],
    center: tuple[float, float],
    clockwise: bool,
    major: bool,
    tolerance_nm: float,
) -> list[tuple[float, float]]:
    radius = math.hypot(start[0] - center[0], start[1] - center[1])
    sweep = _arc_sweep(start, end, center, clockwise, major)
    if radius <= tolerance_nm:
        return [(float(end[0]), float(end[1]))]
    max_step = 2.0 * math.acos(max(0.0, 1.0 - tolerance_nm / radius))
    steps = max(2, math.ceil(abs(sweep) / max_step))
    angle_start = math.atan2(start[1] - center[1], start[0] - center[0])
    points: list[tuple[float, float]] = []
    for index in range(1, steps + 1):
        angle = angle_start + sweep * index / steps
        points.append(
            (center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle))
        )
    points[-1] = (float(end[0]), float(end[1]))
    return points


def _arc_sweep(
    start: tuple[int, int],
    end: tuple[int, int],
    center: tuple[float, float],
    clockwise: bool,
    major: bool,
) -> float:
    angle_start = math.atan2(start[1] - center[1], start[0] - center[0])
    angle_end = math.atan2(end[1] - center[1], end[0] - center[0])
    sweep = angle_end - angle_start
    if clockwise:
        while sweep >= 0.0:
            sweep -= 2.0 * math.pi
    else:
        while sweep <= 0.0:
            sweep += 2.0 * math.pi
    if major != (abs(sweep) > math.pi):
        # A half turn's branch is a tie within HALF_TURN_TOLERANCE_NM: its end
        # points rounded to the grid put it a hair either side of pi, and
        # both branches are the same arc there.
        radius = math.hypot(start[0] - center[0], start[1] - center[1])
        if abs(abs(sweep) - math.pi) * radius > HALF_TURN_TOLERANCE_NM:
            raise ValueError("arc branch does not match its declared major flag")
    return sweep


# A custom pad's opening (offset_region_chorded), as the Rust view builds
# it: the body's arcs flattened to chords within this of the arc (nm), and
# each round join stepped at this angle from its incoming edge's normal, so
# the chords sit the same way on every copy of a pad, whatever its turn.
_OPENING_CHORD_NM = 10.0
_JOIN_STEP = 0.01 * math.pi
# A join's steps and an arc's chords are counted with this slack (in steps):
# a corner within it of a whole number of steps, a right angle's 50, takes
# all of them, and an arc within it of one chord fewer takes one fewer. It
# absorbs the angle's float noise and the nanometre each language may round
# a body's vertex to, so both languages count alike (Rust's ``STEP_SLACK``).
_STEP_SLACK = 1e-3
# Two points closer than this (nm) are one, and a point this close to the
# line through its neighbours is on it.
_SAME_POINT_NM = 1e-3
# A piece or hole smaller than this (nm^2) is the union's rounding, not
# geometry: the items state whole nanometres.
_SLIVER_NM2 = 1.0
# A union's vertex this close (nm) to an input vertex is that vertex, and one
# this close to two input edges is their crossing: the engines' own
# arithmetic is replaced by one shared computation.
_EXACT_NM = 0.05
# An outline edge shorter than this (nm) is found by its midpoint's cell of
# this size; a longer one is checked at every point.
_EDGE_CELL_NM = 32_000.0


def offset_region_chorded(
    region: GeomPlanarRegion, offset_nm: int
) -> tuple[GeomPlanarRegion, ...]:
    """A hole-free region grown (``offset_nm`` positive) or shrunk (negative)
    by its offset, every piece it leaves, largest first: each edge moved by
    the offset, and each corner the offset rounds (an outer corner of a grow,
    an inner one of a shrink) joined by chords of the offset's circle in
    equal steps of at most 0.01 pi from its incoming edge's normal, a bevel
    below one step. The body's arcs are first flattened within 10 nm. Each
    piece's ring starts at its least (x, y) vertex. A shrink that leaves
    nothing raises ``PlanarInsetEmptyError``. Rust's
    ``booleans::offset_chorded`` is its twin."""

    if offset_nm == 0:
        return (region,)
    if region.holes:
        raise ValueError("planar offset of a region with holes is not supported")
    ring = _chord_ring(region.outer)
    grow = offset_nm > 0
    band = _offset_band(ring, float(abs(offset_nm)), grow)
    pieces = _offset_pieces([ring], band, grow, quads=len(ring))
    if not pieces:
        raise PlanarInsetEmptyError("planar inset leaves no region")
    return pieces


# Altium's contour maker, which grows a solder or paste region by its mask
# expansion, chords each rounded corner at a fixed resolution of 100
# internal units (0.01 mil), not the board's arc resolution or any setting.
_CONTOUR_RESOLUTION_UNITS = 100
# Altium's internal unit, in nm (1/10,000 mil), as a ratio.
_UNIT_NM_NUMERATOR = 127
_UNIT_NM_DENOMINATOR = 50
# A step count within this of a whole number is that number: the angles'
# float noise, not geometry.
_COUNT_SLACK = 1e-9


def contour_step(radius_units: int) -> float:
    """The angle (radians) Altium's contour maker chords a radius at:
    2 acos(r / (r + R)) for its resolution R of 100 internal units (a
    quarter turn when R is at least r), snapped down so a whole number of
    steps fits in an eighth turn."""

    if radius_units <= _CONTOUR_RESOLUTION_UNITS:
        first = math.pi / 2.0
    else:
        first = 2.0 * math.acos(
            radius_units / (radius_units + _CONTOUR_RESOLUTION_UNITS)
        )
    eighth = math.pi / 4.0
    return eighth / math.ceil(eighth / first - _COUNT_SLACK)


def offset_region_contoured(
    region: GeomPlanarRegion, offset_nm: int
) -> tuple[GeomPlanarRegion, ...]:
    """A region grown by a positive ``offset_nm``, or shrunk by a negative
    one, as Altium's contour maker grows or shrinks a mask or paste region:
    every edge of its outline and of each hole becomes a stadium, its sides
    moved by r / cos(step / 2) and its caps chorded in whole steps from the
    edge's own direction (``contour_step``), the vertices on a circle of
    round(r / cos(step / 2)) internal units, so the chords circumscribe the
    expansion r. A growth adds the band to the body; a shrink takes away
    the band of each ring run the other way, which lies inside the body and
    rounds its inner corners (Altium's Gerber of a region shrunk, shrunk
    away, and grown with a hole). The body's arcs are first flattened within
    10 nm. It works in Altium's whole internal units, as its contour maker
    does: each body vertex is taken to the nearest unit (a sub-unit edge
    left by a saved vertex's fraction then runs as Altium's does), and each
    result vertex is rounded to a unit before it is stated in nm
    (``unit_nm``). Every piece it leaves, largest first, its outline
    counter-clockwise and its holes clockwise, each from its least (x, y)
    vertex; none where a shrink closes it. Rust's
    ``booleans::offset_contoured`` is its twin."""

    if offset_nm == 0:
        raise ValueError("a contoured offset moves by a distance other than zero")
    outer = _unit_ring(region.outer)
    if len(outer) < 3:
        raise ValueError("planar offset source is not a valid region")
    rings = [outer]
    for hole in region.holes:
        ring = _unit_ring(hole)
        if len(ring) >= 3:
            # Each hole clockwise, so a growth's band runs into it.
            rings.append(ring[::-1])
    grow = offset_nm > 0
    radius_units = _nm_unit(abs(offset_nm))
    step = contour_step(radius_units)
    vertex_units = float(round(radius_units / math.cos(step / 2.0)))
    quads: list[list[tuple[float, float]]] = []
    caps: list[list[tuple[float, float]]] = []
    for ring in rings:
        ring_quads, ring_caps = _contour_band(
            ring if grow else ring[::-1], vertex_units, step
        )
        quads += ring_quads
        caps += ring_caps
    return _offset_pieces(rings, [*quads, *caps], grow, quads=len(quads), to_nm=unit_nm)


def _unit_ring(ring: GeomRing2D) -> list[tuple[float, float]]:
    """A ring's chords (``_chord_ring``) in whole internal units,
    counter-clockwise."""

    return _distinct(
        [(float(_nm_unit(x)), float(_nm_unit(y))) for x, y in _chord_ring(ring)]
    )


def _nm_unit(value: float) -> int:
    """A nanometre value in Altium's whole internal units (2.54 nm); a
    whole-nm value is never a tie."""

    return round(value * _UNIT_NM_DENOMINATOR / _UNIT_NM_NUMERATOR)


def unit_nm(units: int) -> int:
    """Whole internal units in nm, ties to even, as
    ``units.pcb_internal_to_nm``."""

    whole, rest = divmod(units * _UNIT_NM_NUMERATOR, _UNIT_NM_DENOMINATOR)
    if 2 * rest > _UNIT_NM_DENOMINATOR or (
        2 * rest == _UNIT_NM_DENOMINATOR and whole % 2
    ):
        whole += 1
    return whole


def _contour_band(
    ring: list[tuple[float, float]], vertex_radius: float, step: float
) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]:
    """The band a contoured offset adds or takes away for one ring, as its
    quads and its caps: a quad along each edge out to the caps' vertex
    circle on the edge's right, and at each left turn the two caps that meet
    there, each chorded from its own edge's direction and cut at the other
    edge's normal; one cap where the turn is a whole number of steps, as
    both caps' chords then coincide."""

    count = len(ring)
    normals: list[tuple[float, float]] = []
    for index in range(count):
        (x0, y0), (x1, y1) = ring[index], ring[(index + 1) % count]
        length = math.hypot(x1 - x0, y1 - y0)
        normals.append(((y1 - y0) / length, -(x1 - x0) / length))
    band: list[list[tuple[float, float]]] = []
    for index in range(count):
        (x0, y0), (x1, y1) = ring[index], ring[(index + 1) % count]
        nx, ny = normals[index][0] * vertex_radius, normals[index][1] * vertex_radius
        band.append([(x0, y0), (x1, y1), (x1 + nx, y1 + ny), (x0 + nx, y0 + ny)])
    corners: list[list[tuple[float, float]]] = []
    for index in range(count):
        incoming, outgoing = normals[index - 1], normals[index]
        cross = incoming[0] * outgoing[1] - incoming[1] * outgoing[0]
        if cross <= 0.0:
            continue
        turn = math.atan2(cross, incoming[0] * outgoing[0] + incoming[1] * outgoing[1])
        steps = turn / step
        whole = abs(steps - round(steps)) <= _STEP_SLACK
        caps = [
            _cap_wedge(ring[index], incoming, outgoing, turn, step, vertex_radius, 1.0)
        ]
        if not whole:
            caps.append(
                _cap_wedge(
                    ring[index], outgoing, incoming, turn, step, vertex_radius, -1.0
                )
            )
        corners.extend(cap for cap in caps if _area_twice(cap) != 0.0)
    return band, corners


def _cap_wedge(
    corner: tuple[float, float],
    own: tuple[float, float],
    other: tuple[float, float],
    turn: float,
    step: float,
    vertex_radius: float,
    sense: float,
) -> list[tuple[float, float]]:
    """One cap's part of an outer corner, counter-clockwise from the
    corner: from its own edge's normal ``own`` (turning ``sense``: forward
    from the incoming edge's, back from the outgoing edge's), its chords'
    vertices at whole steps, up to the ``other`` edge's normal, which it
    ends on: on its vertex there when the turn is a whole number of steps,
    else where the chord through it crosses it."""

    vx, vy = corner
    count = turn / step
    whole = math.floor(count + _STEP_SLACK)
    rim = [(vx + own[0] * vertex_radius, vy + own[1] * vertex_radius)]
    for k in range(1, whole):
        c, s = math.cos(sense * k * step), math.sin(sense * k * step)
        rim.append(
            (
                vx + (own[0] * c - own[1] * s) * vertex_radius,
                vy + (own[0] * s + own[1] * c) * vertex_radius,
            )
        )
    if abs(count - round(count)) > _STEP_SLACK:
        if whole > 0:
            c, s = math.cos(sense * whole * step), math.sin(sense * whole * step)
            rim.append(
                (
                    vx + (own[0] * c - own[1] * s) * vertex_radius,
                    vy + (own[0] * s + own[1] * c) * vertex_radius,
                )
            )
        # The cut of the chord from the last vertex to the next one.
        scale = math.cos(step / 2.0) / math.cos(turn - (whole + 0.5) * step)
    else:
        scale = 1.0
    rim.append(
        (vx + other[0] * vertex_radius * scale, vy + other[1] * vertex_radius * scale)
    )
    if sense < 0.0:
        rim.reverse()
    return [(vx, vy), *rim]


def _offset_pieces(
    rings: list[list[tuple[float, float]]],
    band_rings: list[list[tuple[float, float]]],
    grow: bool,
    *,
    quads: int,
    to_nm: Callable[[int], int] | None = None,
) -> tuple[GeomPlanarRegion, ...]:
    """The body (its outline, then its holes) with its band added (grow) or
    taken away, every piece it leaves, largest first, none where a shrink
    leaves nothing; each restated by the band's exact points (the first
    ``quads`` band rings are its quads) and rounded to whole numbers of the
    rings' unit, then stated in nm by ``to_nm`` where they are not in nm."""

    exact = _ExactPoints(rings, band_rings, quads=quads)
    body = _body(rings)
    band = unary_union([Polygon(band_ring) for band_ring in band_rings])
    parts = _parts(unary_union([body, band]) if grow else body.difference(band))
    if grow and not parts:
        raise ValueError("planar offset produced no region")
    return tuple(
        _chorded_piece(part, exact, to_nm)
        for part in sorted(parts, key=lambda p: -p.area)
    )


def _body(rings: list[list[tuple[float, float]]]) -> BaseGeometry:
    """The body an offset grows or shrinks: its outline less its holes, the
    area a non-zero fill gives a ring that touches or crosses itself (a
    custom pad body whose arc is a whole circle at a corner), as the Rust
    view's boolean engine fills it."""

    body = Polygon(rings[0], rings[1:])
    if body.is_valid:
        return body
    found = make_valid(body)
    polygons = [
        part
        for part in getattr(found, "geoms", [found])
        if isinstance(part, (Polygon, MultiPolygon))
    ]
    if not polygons:
        raise ValueError("planar offset source is not a valid region")
    return unary_union(polygons)


def _parts(result: object) -> list[Polygon]:
    """A union's or difference's polygons without the union's slivers."""

    pieces = (
        [result] if isinstance(result, Polygon) else list(getattr(result, "geoms", []))
    )
    return [
        _without_slivers(part)
        for part in pieces
        if isinstance(part, Polygon) and part.area >= _SLIVER_NM2
    ]


def _chord_ring(ring: GeomRing2D) -> list[tuple[float, float]]:
    """A ring's corners with its arcs flattened to chords within 10 nm, as
    the Rust view flattens them: equal steps of at most 2 acos(1 - 10 / r)
    (an eighth turn at a radius of 10 nm or less), counter-clockwise."""

    points = [(int(p[0]), int(p[1])) for p in ring.points]
    if len(ring.segs) != len(points):
        raise ValueError("ring segment count must match its point count")
    count = len(points)
    out: list[tuple[float, float]] = []
    for index, segment in enumerate(ring.segs):
        start = points[index]
        end = points[(index + 1) % count]
        out.append((float(start[0]), float(start[1])))
        if isinstance(segment, GeomPathSegmentLine):
            continue
        if isinstance(segment, GeomPathSegmentCircularArc):
            clockwise = segment.direction == "cw"
            center = (float(segment.center[0]), float(segment.center[1]))
        elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
            clockwise = segment.direction == "cw"
            center = _arc_center(
                start, end, segment.radius, clockwise, segment.major_arc
            )
        else:
            raise ValueError(f"unsupported ring segment {type(segment).__name__}")
        radius = math.hypot(start[0] - center[0], start[1] - center[1])
        sweep = _arc_sweep(start, end, center, clockwise, segment.major_arc)
        step = (
            2.0 * math.acos(1.0 - _OPENING_CHORD_NM / radius)
            if radius > _OPENING_CHORD_NM
            else math.tau / 8.0
        )
        steps = max(1, math.ceil(abs(sweep) / step - _STEP_SLACK))
        angle = math.atan2(start[1] - center[1], start[0] - center[0])
        for k in range(1, steps):
            at = angle + sweep * k / steps
            out.append(
                (center[0] + radius * math.cos(at), center[1] + radius * math.sin(at))
            )
    ring_points = _distinct(out)
    if len(ring_points) < 3:
        raise ValueError("flattened ring needs three distinct points")
    if _area_twice(ring_points) < 0.0:
        ring_points.reverse()
    return ring_points


def _offset_band(
    ring: list[tuple[float, float]], distance: float, grow: bool
) -> list[list[tuple[float, float]]]:
    """The band an offset adds (grow) or takes away (shrink): a quad along
    each edge on the offset side, and a chorded wedge at each corner the
    offset rounds."""

    side = 1.0 if grow else -1.0
    count = len(ring)
    normals: list[tuple[float, float]] = []
    for index in range(count):
        (x0, y0), (x1, y1) = ring[index], ring[(index + 1) % count]
        length = math.hypot(x1 - x0, y1 - y0)
        # A counter-clockwise ring's outward normal is its edge turned right.
        normals.append((side * (y1 - y0) / length, side * -(x1 - x0) / length))
    band: list[list[tuple[float, float]]] = []
    for index in range(count):
        (x0, y0), (x1, y1) = ring[index], ring[(index + 1) % count]
        nx, ny = normals[index][0] * distance, normals[index][1] * distance
        band.append([(x0, y0), (x1, y1), (x1 + nx, y1 + ny), (x0 + nx, y0 + ny)])
    for index in range(count):
        incoming, outgoing = normals[index - 1], normals[index]
        cross = incoming[0] * outgoing[1] - incoming[1] * outgoing[0]
        # The offset rounds a corner its normals turn away from: an outer
        # corner of a grow (a left turn), an inner one of a shrink.
        if cross * side <= 0.0:
            continue
        theta = math.atan2(
            abs(cross), incoming[0] * outgoing[0] + incoming[1] * outgoing[1]
        )
        vx, vy = ring[index]
        wedge = [(vx, vy), (vx + incoming[0] * distance, vy + incoming[1] * distance)]
        steps = math.floor(theta / _JOIN_STEP + _STEP_SLACK)
        if steps > 0:
            delta = math.copysign(theta / steps, cross)
            for k in range(1, steps):
                c, s = math.cos(k * delta), math.sin(k * delta)
                wedge.append(
                    (
                        vx + (incoming[0] * c - incoming[1] * s) * distance,
                        vy + (incoming[0] * s + incoming[1] * c) * distance,
                    )
                )
        wedge.append((vx + outgoing[0] * distance, vy + outgoing[1] * distance))
        if _area_twice(wedge) != 0.0:
            band.append(wedge)
    return band


class _ExactPoints:
    """The band construction's own points (Rust's ``ExactPoints``): every
    input vertex (the body's rings', the quads' and the wedges'), and the
    band's outline edges in input order (each quad's offset side, then each
    wedge's chords; the first ``quads`` band rings are the quads), so a
    union's vertex is restated as the input vertex it is, or as the crossing
    of the first two outline edges through it, computed one way in both
    languages."""

    def __init__(
        self,
        body: list[list[tuple[float, float]]],
        band: list[list[tuple[float, float]]],
        *,
        quads: int,
    ) -> None:
        self.cells: dict[tuple[int, int], list[tuple[float, float]]] = {}
        for ring in [*body, *band]:
            for point in ring:
                key = (math.floor(point[0]), math.floor(point[1]))
                self.cells.setdefault(key, []).append(point)
        self.edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for quad in band[:quads]:
            self.edges.append((quad[2], quad[3]))
        for wedge in band[quads:]:
            self.edges.extend(
                (wedge[k], wedge[k + 1]) for k in range(1, len(wedge) - 1)
            )
        self.short: dict[tuple[int, int], list[int]] = {}
        self.long: list[int] = []
        for index, ((ax, ay), (bx, by)) in enumerate(self.edges):
            if math.hypot(bx - ax, by - ay) < _EDGE_CELL_NM:
                key = (
                    math.floor((ax + bx) / 2.0 / _EDGE_CELL_NM),
                    math.floor((ay + by) / 2.0 / _EDGE_CELL_NM),
                )
                self.short.setdefault(key, []).append(index)
            else:
                self.long.append(index)

    def point(self, x: float, y: float) -> tuple[float, float]:
        cx, cy = math.floor(x), math.floor(y)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for point in self.cells.get((cx + dx, cy + dy), ()):
                    if math.hypot(point[0] - x, point[1] - y) <= _EXACT_NM:
                        return point
        ex, ey = math.floor(x / _EDGE_CELL_NM), math.floor(y / _EDGE_CELL_NM)
        nearby = set(self.long)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                nearby.update(self.short.get((ex + dx, ey + dy), ()))
        through = [
            self.edges[index]
            for index in sorted(nearby)
            if _edge_distance(self.edges[index], (x, y)) <= _EXACT_NM
        ]
        for index, first in enumerate(through):
            for second in through[index + 1 :]:
                crossing = _crossing(first, second)
                if crossing is not None:
                    return crossing
        return (x, y)


def _edge_distance(
    edge: tuple[tuple[float, float], tuple[float, float]], point: tuple[float, float]
) -> float:
    (ax, ay), (bx, by) = edge
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0.0 else ((point[0] - ax) * dx + (point[1] - ay) * dy) / length
    t = min(1.0, max(0.0, t))
    return math.hypot(ax + t * dx - point[0], ay + t * dy - point[1])


def _crossing(
    first: tuple[tuple[float, float], tuple[float, float]],
    second: tuple[tuple[float, float], tuple[float, float]],
) -> tuple[float, float] | None:
    """Where the lines of two edges cross, or None for parallel ones."""

    (ax, ay), (bx, by) = first
    (cx, cy), (dx, dy) = second
    rx, ry, sx, sy = bx - ax, by - ay, dx - cx, dy - cy
    denominator = rx * sy - ry * sx
    if denominator == 0.0:
        return None
    t = ((cx - ax) * sy - (cy - ay) * sx) / denominator
    return (ax + t * rx, ay + t * ry)


def _without_slivers(part: Polygon) -> Polygon:
    """A piece without the holes the union's rounding leaves."""

    holes = [ring for ring in part.interiors if Polygon(ring).area >= _SLIVER_NM2]
    if len(holes) == len(part.interiors):
        return part
    return Polygon(part.exterior, holes)


def _chorded_piece(
    part: Polygon, exact: _ExactPoints, to_nm: Callable[[int], int] | None = None
) -> GeomPlanarRegion:
    """A piece's outline counter-clockwise and its holes clockwise, each
    restated by the band's exact points, in whole units, from its least
    (x, y) vertex."""

    ring = _stated_ring(part.exterior.coords, exact, to_nm)
    if not Polygon([(point.x, point.y) for point in ring.points]).is_valid:
        raise ValueError("planar offset became invalid after nanometer quantization")
    holes = []
    for interior in part.interiors:
        try:
            hole = _stated_ring(interior.coords, exact, to_nm)
        except ValueError:
            # A hole that rounds to nothing cuts nothing.
            continue
        holes.append(
            _from_least(GeomRing2D(points=hole.points[::-1], segs=list(hole.segs)))
        )
    return GeomPlanarRegion(outer=ring, holes=holes)


def _stated_ring(
    coords: Iterable[tuple[float, ...]],
    exact: _ExactPoints,
    to_nm: Callable[[int], int] | None,
) -> GeomRing2D:
    """A result ring restated by the band's exact points, without collinear
    points, rounded to whole units (stated in nm by ``to_nm`` where they are
    not nm), counter-clockwise from its least (x, y) vertex."""

    points = _without_collinear(
        _distinct([exact.point(float(x), float(y)) for x, y, *_ in coords])
    )
    rounded = _distinct([(float(round(x)), float(round(y))) for x, y in points], 0.5)
    if to_nm is not None:
        rounded = [(float(to_nm(int(x))), float(to_nm(int(y)))) for x, y in rounded]
    return _from_least(_positive_line_ring([(int(x), int(y)) for x, y in rounded]))


def _from_least(ring: GeomRing2D) -> GeomRing2D:
    """A line ring started at its least (x, y) vertex, its turn kept."""

    points = list(ring.points)
    first = min(
        range(len(points)), key=lambda index: (points[index].x, points[index].y)
    )
    segs = list(ring.segs)
    return GeomRing2D(
        points=points[first:] + points[:first], segs=segs[first:] + segs[:first]
    )


def _distinct(
    points: list[tuple[float, float]], same: float = _SAME_POINT_NM
) -> list[tuple[float, float]]:
    """A closed ring's points, each a distinct point from the one before it
    and the last from the first."""

    out: list[tuple[float, float]] = []
    for x, y in points:
        if out and math.hypot(x - out[-1][0], y - out[-1][1]) <= same:
            continue
        out.append((float(x), float(y)))
    while (
        len(out) > 1
        and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= same
    ):
        out.pop()
    return out


def _without_collinear(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A closed ring without the points on the line through their
    neighbours."""

    ring = list(points)
    changed = True
    while changed and len(ring) > 3:
        changed = False
        for index in range(len(ring)):
            (ax, ay), (bx, by), (cx, cy) = (
                ring[index - 1],
                ring[index],
                ring[(index + 1) % len(ring)],
            )
            span = math.hypot(cx - ax, cy - ay)
            if span <= 0.0:
                continue
            off_line = abs((cx - ax) * (by - ay) - (cy - ay) * (bx - ax)) / span
            if off_line <= _SAME_POINT_NM:
                del ring[index]
                changed = True
                break
    return ring


def _area_twice(points: list[tuple[float, float]]) -> float:
    return sum(
        ax * by - bx * ay
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1], strict=True)
    )


__all__ = (
    "contour_step",
    "offset_region_chorded",
    "offset_region_contoured",
)
