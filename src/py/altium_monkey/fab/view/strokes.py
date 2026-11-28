"""The areas a butt- or square-capped stroke covers, as the Gerber and SVG
outputs draw it (writers cut 4e, D3).

A butt- or square-capped stroke is drawn as its outlines: a line's
rectangle, an arc's band (two sectors past its centre) and a square cap's two
squares beyond its ends; a dot as its disk (``stroke_dot`` in
``altium_monkey.fab.geometry.placed``). Any other round-capped stroke stays a stroke.
IPC-2581 and ODB++ keep the stroke and its cap. The producers state these
areas for the ``gerber`` and ``svg`` outputs (``covered_shapes``), so those
writers lower only round-capped strokes that are no dot. Rust's
``view::strokes`` is its twin.
"""

from __future__ import annotations

import math

from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArc,
    PlacedOutline,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    arc_sweep,
    stroke_dot,
)


def capped_outlines(stroke: PlacedStroke) -> list[PlacedShape]:
    """The shapes a butt- or square-capped stroke covers: a line's rectangle
    (a square for a square-capped dot, nothing for a butt one), an arc's band
    with a square cap's two squares beyond its ends. A round-capped stroke,
    a full turn or a stroke of no width has none; the lowerings draw those
    with a round pen."""

    if stroke.width <= 0.0 or stroke.cap == "round":
        return []
    half = stroke.width / 2.0
    if stroke.center is None:
        return _line_outline(stroke, half)
    center = stroke.center
    # A stroke whose ends lie within COINCIDENT_NM is a full turn, as the view states it.
    if math.dist(stroke.start, stroke.end) <= COINCIDENT_NM:
        return []
    radius = math.dist(center, stroke.start)
    start = math.atan2(stroke.start[1] - center[1], stroke.start[0] - center[0])
    sweep = arc_sweep(stroke.start, stroke.end, center, stroke.clockwise)
    outlines = _arc_band(center, radius, half, start, sweep)
    if stroke.cap == "square":
        outlines += _arc_extensions(center, radius, half, start, sweep)
    return outlines


def _line_outline(stroke: PlacedStroke, half: float) -> list[PlacedShape]:
    (sx, sy), (ex, ey) = stroke.start, stroke.end
    length = math.hypot(ex - sx, ey - sy)
    if length == 0.0:
        if stroke.cap == "butt":
            return []
        return [
            PlacedRect(
                (
                    (sx - half, sy - half),
                    (sx + half, sy - half),
                    (sx + half, sy + half),
                    (sx - half, sy + half),
                )
            )
        ]
    ux, uy = (ex - sx) / length, (ey - sy) / length
    if stroke.cap == "square":
        sx, sy, ex, ey = sx - ux * half, sy - uy * half, ex + ux * half, ey + uy * half
    nx, ny = -uy * half, ux * half
    return [
        PlacedRect(
            (
                (sx + nx, sy + ny),
                (ex + nx, ey + ny),
                (ex - nx, ey - ny),
                (sx - nx, sy - ny),
            )
        )
    ]


def _arc_band(
    center: PlacedPoint, radius: float, half: float, start: float, sweep: float
) -> list[PlacedShape]:
    """The butt-capped band of an arc stroke; past its centre, two sectors."""

    if radius > half:
        return [
            PlacedOutline(
                (
                    PlacedArc(center, radius + half, start, sweep),
                    PlacedArc(center, radius - half, start + sweep, -sweep),
                )
            )
        ]
    sectors: list[PlacedShape] = [
        PlacedOutline((center, PlacedArc(center, radius + half, start, sweep)))
    ]
    if half > radius:
        sectors.append(
            PlacedOutline(
                (center, PlacedArc(center, half - radius, start + math.pi, sweep))
            )
        )
    return sectors


def _arc_extensions(
    center: PlacedPoint, radius: float, half: float, start: float, sweep: float
) -> list[PlacedShape]:
    """The two squares a square cap adds beyond the arc's ends, along its tangents."""

    turn = 1.0 if sweep > 0 else -1.0
    ends = ((start, -turn), (start + sweep, turn))
    squares: list[PlacedShape] = []
    for angle, outward in ends:
        ux, uy = math.cos(angle), math.sin(angle)
        tx, ty = -uy * outward * half, ux * outward * half
        outer = (center[0] + (radius + half) * ux, center[1] + (radius + half) * uy)
        inner = (center[0] + (radius - half) * ux, center[1] + (radius - half) * uy)
        squares.append(
            PlacedRect(
                (
                    outer,
                    inner,
                    (inner[0] + tx, inner[1] + ty),
                    (outer[0] + tx, outer[1] + ty),
                )
            )
        )
    return squares


def covered_shapes(stroke: PlacedStroke) -> list[PlacedShape] | None:
    """The shapes a stroke covers where the Gerber and SVG outputs state it
    as areas: a dot's disk (``stroke_dot``), a butt- or square-capped
    stroke's outlines (``capped_outlines``). ``None`` for a stroke those
    outputs keep: round-capped and no dot, a full turn, or of no width. A
    writer leaves out a stroke that has shapes here
    (``stroke_dot_not_stated``, ``stroke_cap_not_stated``). Rust's
    ``view::strokes::covered_shapes`` is its twin."""

    if stroke.width <= 0.0:
        return None
    if (dot := stroke_dot(stroke)) is not None:
        return [dot]
    if stroke.cap == "round":
        return None
    return capped_outlines(stroke) or None
