"""Altium's mask and paste films of a board of several substacks.

Altium's Gerber writes a face's solder mask and paste once per signal layer
that the board's substacks face that side with (Altium 26.10.1.6's Gerber
writer: the substacks are the board's primary one and each board region's;
a substack's face is its first signal layer from its top or bottom,
internal planes passed over; the substacks are grouped by that layer, and
the groups are sorted by its layer id, ascending for the top films and
descending for the bottom ones). The first group is the main film
(``.GTS``), each other one a numbered film (``.GTS1``, ``.GTS2``), and an
object goes on the film of the
substack where it lies. A face whose substacks share one signal layer has
its main film alone. The numbering holds where the layer ids disagree with
the stack order.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from altium_monkey.altium_pcb_layer_context import (
    PcbLayerContext,
    PcbLayerFace,
    PcbLayerKind,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedShapeError,
    PlacedRect,
    PlacedShape,
    segment_from_arc,
    segments_from_path,
    shape_from_geometry,
)
from altium_monkey.geom.generated import GeomAffine2D, GeomArc2D, GeomSweptPath2D

_UNITS_PER_MIL = 10_000
_NM_PER_MIL = 25_400.0
# The mask and paste layers with films, and the face each is on.
SURFACE_FILM_LAYERS = {
    PcbLayer.TOP_SOLDER: PcbLayerFace.TOP,
    PcbLayer.TOP_PASTE: PcbLayerFace.TOP,
    PcbLayer.BOTTOM_SOLDER: PcbLayerFace.BOTTOM,
    PcbLayer.BOTTOM_PASTE: PcbLayerFace.BOTTOM,
}


@dataclass(frozen=True)
class PcbSurfaceFilm:
    """One mask or paste film of a face: Altium's film ``number`` (0 the main
    film, ``n`` the file extension's digit, as ``.GTS<n>``), the signal layer
    its substacks face that side with, and those substacks (layer context
    ids)."""

    number: int
    face_ref: PcbLayerRef
    substacks: frozenset[int]


def surface_film_face(layer_ref: PcbLayerRef) -> PcbLayerFace | None:
    """The face of a solder mask or paste layer; None for any other layer."""

    legacy = layer_ref.legacy_layer
    return None if legacy is None else SURFACE_FILM_LAYERS.get(legacy)


def surface_films(
    context: PcbLayerContext,
    face: PcbLayerFace,
    others: Iterable[tuple[int, PcbLayerRef]] = (),
) -> tuple[PcbSurfaceFilm, ...]:
    """Every film of a face, the main one first; empty when the face has one.

    ``others`` are the face layers (``face_layer_id``, ref) of the embedded
    boards' substacks, which Altium groups with the board's own: a group of
    theirs alone is a film of the
    board's that holds none of its own substacks."""

    groups = face_groups(context, face)
    for key, ref in others:
        groups.setdefault(key, (ref, frozenset()))
    if len(groups) < 2:
        return ()
    order = sorted(groups, reverse=face is PcbLayerFace.BOTTOM)
    return tuple(
        PcbSurfaceFilm(number, groups[key][0], groups[key][1])
        for number, key in enumerate(order)
    )


def face_groups(
    context: PcbLayerContext, face: PcbLayerFace
) -> dict[int, tuple[PcbLayerRef, frozenset[int]]]:
    """The board's used substacks grouped by the signal layer they face that
    side with: each layer's ``face_layer_id`` -> (its ref, the substacks),
    one group or none on a board of one stack."""

    groups: dict[int, tuple[PcbLayerRef, set[int]]] = {}
    for substack in _used_substacks(context):
        layer = _face_signal_layer(context, substack, face)
        if layer is not None:
            ref = context.layer(layer).ref
            groups.setdefault(face_layer_id(ref), (ref, set()))[1].add(substack)
    return {key: (ref, frozenset(members)) for key, (ref, members) in groups.items()}


def film_at(
    context: PcbLayerContext,
    films: tuple[PcbSurfaceFilm, ...],
    x_mils: float,
    y_mils: float,
) -> int:
    """The number of the film whose substacks hold a point; 0 (the main film)
    on a face with one film or where no film's substack applies."""

    if not films:
        return 0
    substack = context.substack_at(x_mils, y_mils)
    for film in films:
        if substack in film.substacks:
            return film.number
    return 0


def item_anchor(item: object) -> tuple[float, float] | None:
    """The point (mils) that places a mask or paste item on its film: its
    pad's or via's centre, else the centre of the box of its shape (an arc by
    its whole circle, a stroke by its segments' ends); None for a shape the
    closed set cannot state."""

    source = getattr(item, "source_object", None)
    if isinstance(source, (AltiumPcbPad, AltiumPcbVia)):
        return source.x / _UNITS_PER_MIL, source.y / _UNITS_PER_MIL
    geometry = getattr(item, "geometry", None)
    transform = getattr(item, "source_to_board", None)
    if geometry is None or not isinstance(transform, GeomAffine2D):
        return None
    try:
        points = _geometry_points(geometry, transform)
    except (PlacedShapeError, TypeError, ValueError):
        return None
    if not points:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return (
        (min(xs) + max(xs)) / 2.0 / _NM_PER_MIL,
        (min(ys) + max(ys)) / 2.0 / _NM_PER_MIL,
    )


def _geometry_points(
    geometry: object, transform: GeomAffine2D
) -> list[tuple[float, float]]:
    if isinstance(geometry, GeomSweptPath2D):
        segments, _, _ = segments_from_path(geometry, transform)
        return [point for segment in segments for point in (segment.start, segment.end)]
    if isinstance(geometry, GeomArc2D):
        segment = segment_from_arc(geometry, transform)
        return [segment.start, segment.end]
    return _shape_points(shape_from_geometry(geometry, transform))


def _shape_points(shape: PlacedShape) -> list[tuple[float, float]]:
    """The corners of a shape's box: a disk's and an arc's whole circle."""

    if isinstance(shape, PlacedDisk):
        (x, y), r = shape.center, shape.radius
        return [(x - r, y - r), (x + r, y + r)]
    if isinstance(shape, PlacedRect):
        return list(shape.corners)
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        return [
            (
                min(shape.start[0], shape.end[0]) - r,
                min(shape.start[1], shape.end[1]) - r,
            ),
            (
                max(shape.start[0], shape.end[0]) + r,
                max(shape.start[1], shape.end[1]) + r,
            ),
        ]
    points: list[tuple[float, float]] = []
    for piece in shape.pieces:
        if isinstance(piece, PlacedArc):
            (x, y), r = piece.center, piece.radius
            points.extend(((x - r, y - r), (x + r, y + r)))
        else:
            points.append((piece[0], piece[1]))
    return points


def _used_substacks(context: PcbLayerContext) -> Iterable[int]:
    """The board's primary substack, then each board region's, each once."""

    found: list[int] = [] if context.primary is None else [context.primary]
    for region in context.board_regions:
        substack = context.substack_of_region(region.id).found
        if substack is not None and substack not in found:
            found.append(substack)
    return found


def _face_signal_layer(
    context: PcbLayerContext, substack: int, face: PcbLayerFace
) -> int | None:
    """A substack's first signal layer from the face, internal planes passed
    over (a substack whose bottom row is a plane takes the signal layer
    inside it); None when it lists no signal layer."""

    layers = context.substack(substack).layers
    ordered = layers if face is PcbLayerFace.TOP else tuple(reversed(layers))
    for layer in ordered:
        if context.layer(layer).kind is PcbLayerKind.COPPER:
            return layer
    return None


def face_layer_id(layer_ref: PcbLayerRef) -> int:
    """The layer's saved V7 id, by which Altium sorts the films (Top Layer
    lowest, then the mid layers by number, the Bottom Layer highest) and
    which names a face across a panel and its child boards."""

    if layer_ref.v7_saved_layer_id is not None:
        return int(layer_ref.v7_saved_layer_id)
    legacy = layer_ref.legacy_layer_id
    return legacy if legacy is not None else 0
