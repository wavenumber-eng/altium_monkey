"""The board's cutouts that touch its outline or lie outside it, as
``profile()`` states them under the view option ``edge_cutouts`` (AOD-071).

Under ``saved`` every cutout is stated as the board saves it. Under ``fold``
and ``drop`` each cutout is judged against the board, both with their arcs
as chords within 10 nm (``plane_film.CHORD_NM``), within the 100 nm
tolerance:

- inside: it lies within the board shrunk by 100 nm, and is stated as saved;
- outside: none of it lies within the board shrunk by 100 nm, so it cuts no
  board, and it is left out;
- on the edge: anything else. ``fold`` takes it out of the outer ring as a
  notch, as the PCB editor shows the board; ``drop`` leaves it out, as
  Altium's IPC-2581 writes the board's profile.

The folded outer ring is the board less its edge cutouts, as lines in whole
nanometres, counter-clockwise from its least (x, y) vertex. A hole the fold
leaves is a cutout of lines after the saved ones, clockwise from its least
vertex. A fold that leaves the board in pieces keeps the largest as the
outer ring and warns; one that leaves no board keeps the saved outline.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from altium_monkey.fab.geometry.placed import shape_from_geometry
from altium_monkey.fab.view.normalize import round_nm
from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic
from altium_monkey.fab.view.plane_film import TOLERANCE_NM, shape_polygon
from altium_monkey.fab_view_contracts.generated import FabEdgeCutouts
from altium_monkey.geom.generated import (
    GeomAffine2D,
    GeomPathSegment2D,
    GeomPathSegmentLine,
    GeomPoint2D,
    GeomRing2D,
)

# An area smaller than this (nm^2) is a boolean's rounding, not board.
_SLIVER_NM2 = 1.0

type _Placement = Literal["inside", "outside", "edge"]


@dataclass(frozen=True, slots=True)
class StatedCutouts:
    """The profile's outer ring and cutouts as stated, each cutout's source
    record (None for a hole the fold leaves), and the notes on the cutouts
    left out or folded."""

    outer: GeomRing2D
    cutouts: tuple[GeomRing2D, ...]
    sources: tuple[object | None, ...]
    notes: tuple[PcbFabDiagnostic, ...]


def stated_cutouts(
    outer: GeomRing2D,
    cutouts: Sequence[tuple[GeomRing2D, object]],
    choice: FabEdgeCutouts,
) -> StatedCutouts:
    """The outer ring and cutouts (each with its source record) as
    ``edge_cutouts`` states them (the module's rule)."""

    if choice == "saved" or not cutouts:
        return StatedCutouts(
            outer,
            tuple(ring for ring, _ in cutouts),
            tuple(source for _, source in cutouts),
            (),
        )
    board = _area(outer)
    kept, edge, notes = _judged(board, cutouts, fold=choice == "fold")
    folded_outer, holes, warning = _folded_board(outer, board, edge)
    if warning is not None:
        notes.append(warning)
    kept.extend((hole, None) for hole in holes)
    return StatedCutouts(
        folded_outer,
        tuple(ring for ring, _ in kept),
        tuple(source for _, source in kept),
        tuple(notes),
    )


def _judged(
    board: BaseGeometry,
    cutouts: Sequence[tuple[GeomRing2D, object]],
    *,
    fold: bool,
) -> tuple[
    list[tuple[GeomRing2D, object | None]], list[BaseGeometry], list[PcbFabDiagnostic]
]:
    """The cutouts kept as saved, the areas of those to fold, and a note on
    each one folded or left out."""

    inner = board.buffer(-TOLERANCE_NM)
    kept: list[tuple[GeomRing2D, object | None]] = []
    edge: list[BaseGeometry] = []
    notes: list[PcbFabDiagnostic] = []
    for ring, source in cutouts:
        area = _area(ring)
        placement = _placement(area, inner)
        if placement == "inside":
            kept.append((ring, source))
        elif placement == "outside":
            notes.append(_outside(source))
        elif fold:
            edge.append(area)
            notes.append(_folded(source))
        else:
            notes.append(_dropped(source))
    return kept, edge, notes


def _placement(cutout: BaseGeometry, inner: BaseGeometry) -> _Placement:
    if cutout.difference(inner).area <= _SLIVER_NM2:
        return "inside"
    if cutout.intersection(inner).area <= _SLIVER_NM2:
        return "outside"
    return "edge"


def _folded_board(
    outer: GeomRing2D, board: BaseGeometry, edge: Sequence[BaseGeometry]
) -> tuple[GeomRing2D, tuple[GeomRing2D, ...], PcbFabDiagnostic | None]:
    """The outer ring less the edge cutouts, the holes the fold leaves, and
    the warning when it leaves the board in pieces or leaves none."""

    if not edge:
        return outer, (), None
    folded = board.difference(unary_union(list(edge)))
    pieces = sorted(_polygons(folded), key=lambda piece: piece.area, reverse=True)
    if not pieces:
        return outer, (), _pieces_note(0)
    largest = orient(pieces[0], sign=1.0)
    ring = _line_ring(list(largest.exterior.coords), clockwise=False)
    if ring is None:
        return outer, (), _pieces_note(0)
    holes = tuple(
        hole
        for interior in largest.interiors
        if (hole := _line_ring(list(interior.coords), clockwise=True)) is not None
    )
    return ring, holes, _pieces_note(len(pieces)) if len(pieces) > 1 else None


def _polygons(shape: BaseGeometry) -> list[Polygon]:
    if isinstance(shape, Polygon):
        return [] if shape.is_empty or shape.area <= _SLIVER_NM2 else [shape]
    if isinstance(shape, MultiPolygon):
        return [piece for piece in shape.geoms if piece.area > _SLIVER_NM2]
    geoms = getattr(shape, "geoms", ())
    return [piece for item in geoms for piece in _polygons(item)]


def _line_ring(
    coords: Sequence[tuple[float, ...]], *, clockwise: bool
) -> GeomRing2D | None:
    """A ring of lines through ``coords`` (closed, as shapely gives them) in
    whole nanometres, repeated points dropped, from its least (x, y) vertex
    in the given turn; None where fewer than three points are left."""

    points: list[tuple[int, int]] = []
    for coord in coords[:-1]:
        point = (round_nm(coord[0]), round_nm(coord[1]))
        if not points or points[-1] != point:
            points.append(point)
    while len(points) > 1 and points[0] == points[-1]:
        points.pop()
    if len(points) < 3:
        return None
    if (_twice_area(points) < 0) != clockwise:
        points.reverse()
    start = points.index(min(points))
    points = points[start:] + points[:start]
    segs: list[GeomPathSegment2D] = [GeomPathSegmentLine() for _ in points]
    return GeomRing2D(points=[GeomPoint2D(x, y) for x, y in points], segs=segs)


def _twice_area(points: Sequence[tuple[int, int]]) -> int:
    return sum(
        x1 * y2 - x2 * y1
        for (x1, y1), (x2, y2) in zip(points, [*points[1:], points[0]], strict=True)
    )


def _area(ring: GeomRing2D) -> BaseGeometry:
    return shape_polygon(shape_from_geometry(ring, GeomAffine2D.identity()))


def _outside(source: object) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        "profile_cutout_outside",
        "info",
        "the cutout lies outside the board and is left out: it cuts no board",
        source_object=source,
    )


def _dropped(source: object) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        "profile_cutout_dropped",
        "info",
        "the cutout touches the board's outline and is left out, as Altium's "
        "IPC-2581 leaves it out (edge_cutouts drop)",
        source_object=source,
    )


def _folded(source: object) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        "profile_cutout_folded",
        "info",
        "the cutout touches the board's outline and is folded into it as a "
        "notch, its arcs as chords within 10 nm (edge_cutouts fold, AOD-071)",
        source_object=source,
    )


def _pieces_note(pieces: int) -> PcbFabDiagnostic:
    message = (
        "the cutouts on the board's outline leave no board; the outline is "
        "stated as saved"
        if not pieces
        else f"the cutouts on the board's outline leave the board in {pieces} "
        "pieces; the largest is the profile's outer ring and the rest are left out"
    )
    return PcbFabDiagnostic("profile_fold_pieces", "warning", message)


__all__ = ["StatedCutouts", "stated_cutouts"]
