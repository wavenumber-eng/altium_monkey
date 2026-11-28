"""A board region's outline with its exact arcs, read as Rust's document
reads it (``document::regions::extended_tail_outline``).

A BoardRegions record saves its outline twice: the binary contour every
reader takes, and after it an extended tail of 37-byte vertices (a vertex
count, then that many vertices and a closing one) whose round vertices keep
the arcs. A tail that does not frame exactly is left out, and the binary
contour stands, its edges straight.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence

from altium_monkey.geom import GeomRing2D
from altium_monkey.altium_record_pcb__shapebased_region import (
    PcbExtendedVertex,
    PcbSimpleVertex,
)

_VERTEX_BYTES = 37
_COUNT_BYTES = 4


def extended_tail_outline(tail: bytes) -> list[PcbExtendedVertex] | None:
    """The tail's vertices without the closing one, or None when the tail
    does not hold a count and exactly that many vertices plus one. A vertex
    is an arc only when it is round with a positive radius."""

    if len(tail) < _COUNT_BYTES:
        return None
    (count,) = struct.unpack_from("<I", tail, 0)
    body = tail[_COUNT_BYTES:]
    if len(body) != (count + 1) * _VERTEX_BYTES:
        return None
    vertices: list[PcbExtendedVertex] = []
    for index in range(count):
        offset = index * _VERTEX_BYTES
        vertex = PcbExtendedVertex()
        x, y, center_x, center_y, radius = struct.unpack_from("<5i", body, offset + 1)
        start, end = struct.unpack_from("<2d", body, offset + 21)
        vertex._is_round_raw = 1 if body[offset] != 0 and radius > 0 else 0
        vertex.x, vertex.y = x, y
        vertex.center_x, vertex.center_y = center_x, center_y
        vertex.radius = abs(radius)
        vertex.start_angle, vertex.end_angle = start, end
        vertices.append(vertex)
    return vertices


def _simple(points: Sequence[object]) -> list[PcbSimpleVertex]:
    vertices: list[PcbSimpleVertex] = []
    for point in points:
        vertex = PcbSimpleVertex()
        vertex.x = float(getattr(point, "x_raw"))
        vertex.y = float(getattr(point, "y_raw"))
        vertices.append(vertex)
    if len(vertices) > 1 and (vertices[0].x, vertices[0].y) == (
        vertices[-1].x,
        vertices[-1].y,
    ):
        vertices.pop()
    return vertices


def region_outline(region: object) -> list[PcbExtendedVertex] | list[PcbSimpleVertex]:
    """The region's outline: its extended tail's exact vertices, else its
    binary contour without the closing vertex."""

    exact = extended_tail_outline(bytes(getattr(region, "_trailing_data", b"") or b""))
    if exact is not None:
        return exact
    return _simple(getattr(region, "outline_vertices", ()) or ())


def region_holes(region: object) -> list[list[PcbSimpleVertex]]:
    """The region's holes, each without its closing vertex."""

    return [_simple(hole) for hole in getattr(region, "hole_vertices", ()) or ()]


def without_zero_length_edges(ring: GeomRing2D) -> GeomRing2D:
    """The ring without a node whose point is the next one's: the edge it
    leaves has coinciding ends and draws nothing, as Rust's region path drops
    it (``ring_nodes``). The edge entering the dropped node ends at the same
    point, so the ring is unchanged but for the empty edge."""

    points = list(ring.points)
    segs = list(ring.segs)
    index = 0
    while len(points) > 2 and index < len(points):
        if points[index] == points[(index + 1) % len(points)]:
            del points[index]
            del segs[index]
            continue
        index += 1
    if len(points) == len(ring.points):
        return ring
    return GeomRing2D(points=points, segs=segs)
