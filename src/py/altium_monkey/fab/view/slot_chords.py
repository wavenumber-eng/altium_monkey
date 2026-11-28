"""A slot hole's cavity outline as Altium's IPC-2581 writes it
(``outline_arcs: altium_chords``): the outline its contour maker gives a
rounded pad the slot's size, chords only.

Altium makes a temporary pad of the slot (its length ``HoleWidth`` along
x, its size ``HoleSize`` along y) and asks its contour maker for the
pad's outline at its fixed resolution of 5000 board units (0.5 mil). Each
end is an arc of ``N`` chords per 45 degrees, ``N`` the fewest that keep
the chords within the resolution of the arc; the vertices sit at the
radius over the cosine of half a step, rounded to whole board units, so
every chord touches the true circle and the outline surrounds the slot.
The outline is then turned with the pad. The vertices here are the
contour maker's, in the hole's frame (the slot along x about its centre),
in whole nanometres.
"""

from __future__ import annotations

import math

from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.geom.generated import GeomRing2D

# The contour maker's arc resolution, in board units (0.5 mil).
_ARC_RESOLUTION = 5000
# A board unit's nanometres.
_UNIT_NM = 2.54
# Altium's slot hole shape code.
_SLOT_HOLE = 2


def slot_cavity(
    pad: AltiumPcbPad, offset: tuple[int, int] = (0, 0)
) -> GeomRing2D | None:
    """The cavity outline of a slot pad's hole, in the hole's frame, or
    None for a hole that is no slot. ``offset`` is where the hole's frame
    puts the pad's centre: a slot as long as it is wide is a disk stated
    at its centre in the board's frame."""

    if int(getattr(pad, "hole_shape", 0)) != _SLOT_HOLE:
        return None
    length, size = int(pad.slot_size), int(pad.hole_size)
    # A zero size takes the other: a slot of no length is a circle.
    length, size = (length if length > 0 else size), (size if size > 0 else length)
    if length <= 0:
        return None
    x, y = int(pad.x), int(pad.y)
    vertices = _rounded_pad_contour(x, y, length, size)
    points = [
        (px + offset[0], py + offset[1])
        for px, py in _distinct(_in_hole_frame(vertices, (x, y), turned=length < size))
    ]
    if len(points) < 3:
        return None
    return GeomRing2D.from_points(list(points))


def _in_hole_frame(
    vertices: list[tuple[int, int]], centre: tuple[int, int], *, turned: bool
) -> list[tuple[int, int]]:
    """The vertices about the pad's centre in whole nanometres; ``turned``
    for a slot shorter than its size, whose hole frame turns it a quarter
    turn so its length runs along x."""

    x, y = centre
    local = (
        [(vy - y, -(vx - x)) for vx, vy in vertices]
        if turned
        else [(vx - x, vy - y) for vx, vy in vertices]
    )
    return [(round(ux * _UNIT_NM), round(uy * _UNIT_NM)) for ux, uy in local]


def _distinct(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The ring's points without a point repeating the one before it (a
    circle's two ends meet on one vertex)."""

    kept: list[tuple[int, int]] = []
    for point in points:
        if not kept or kept[-1] != point:
            kept.append(point)
    if len(kept) > 1 and kept[0] == kept[-1]:
        kept.pop()
    return kept


def _rounded_pad_contour(
    x: int, y: int, x_size: int, y_size: int
) -> list[tuple[int, int]]:
    """Altium's contour of a rounded pad at (``x``, ``y``) of these sizes,
    before it is turned: its two ends, low side first, counter-clockwise."""

    if x_size >= y_size:
        radius = y_size // 2
        low = (x - x_size // 2 + radius, y)
        high = (x + x_size // 2 - radius, y)
        return [
            *_arc_vertices(90.0, 270.0, low, radius),
            *_arc_vertices(270.0, 90.0, high, radius),
        ]
    radius = x_size // 2
    low = (x, y - y_size // 2 + radius)
    high = (x, y + y_size // 2 - radius)
    return [
        *_arc_vertices(180.0, 0.0, low, radius),
        *_arc_vertices(0.0, 180.0, high, radius),
    ]


def _arc_vertices(
    start: float, end: float, centre: tuple[int, int], radius: int
) -> list[tuple[int, int]]:
    """The vertices the contour maker adds for one counter-clockwise arc:
    whole steps of 45 / N degrees from ``start``, each at the radius over
    the cosine of half a step."""

    step = (
        math.degrees(math.acos(radius / (radius + _ARC_RESOLUTION * 1.0))) * 2.0
        if _ARC_RESOLUTION < radius
        else 90.0
    )
    if start > end:
        end += 360.0
    step = 45.0 / math.ceil(45.0 / step)
    outer = int(round(radius / math.cos(math.radians(step / 2.0))))
    first = math.ceil((start - 1e-10) / step) * step
    last = math.floor((end + 1e-10) / step) * step
    found: list[tuple[int, int]] = []
    angle = first
    while angle <= last + 1e-10:
        found.append(_angle_point(angle, centre, outer))
        angle += step
    return found


def _angle_point(angle: float, centre: tuple[int, int], radius: int) -> tuple[int, int]:
    turn = angle * (math.pi / 180.0)
    return (
        int(round(math.cos(turn) * radius + centre[0])),
        int(round(math.sin(turn) * radius + centre[1])),
    )
