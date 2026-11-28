"""The board profile film as Altium writes it (``PlotBoardProfile``, ``.GM``).

Altium strokes the outer edge with a 1 mil (0.0254 mm) round aperture and
fills each cutout as a region. The outer edge is stroked along the saved
outline, arcs as arcs; the cutouts keep their arcs here (Altium flattens
them within 0.5 mil).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Unpack

from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedLayer,
    PlacedItem,
    PlacedOutline,
    PlacedPiece,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
)
from altium_monkey.fab_view_contracts.generated import GerberOptions

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

from ._lowering import (
    PROFILE_CUTOUT_KIND,
    GerberLayerImage,
    lower_items,
    lowering_options,
)
from altium_monkey.fab._view_items import board_profile, profile_areas

PROFILE_LAYER = PlacedLayer("Profile", "profile")
# Altium's profile aperture: %ADD..C,0.0254*% in every corpus .GM file.
PROFILE_STROKE_NM = 25_400


def _pieces(shape: PlacedShape) -> list[PlacedPiece]:
    """An outline shape's ring as pieces: corners and arcs."""

    if isinstance(shape, PlacedOutline):
        return list(shape.pieces)
    if isinstance(shape, PlacedRect):
        return list(shape.corners)
    if isinstance(shape, PlacedCapsule):
        angle = math.atan2(shape.end[1] - shape.start[1], shape.end[0] - shape.start[0])
        return [
            PlacedArc(shape.end, shape.radius, angle - math.pi / 2, math.pi),
            PlacedArc(shape.start, shape.radius, angle + math.pi / 2, math.pi),
        ]
    assert isinstance(shape, PlacedDisk)
    return [PlacedArc(shape.center, shape.radius, 0.0, math.tau)]


def edge_strokes(shape: PlacedShape, width_nm: float) -> list[PlacedStroke]:
    """The shape's edge as round strokes of ``width_nm``: each saved arc as
    one arc and each straight edge as a line, as Altium's profile film draws
    the outer edge (a half circle is one ``G02``). A full
    circle is
    drawn as two half circles, so that no stroke starts where it ends."""

    pieces = _pieces(shape)
    segments: list[tuple[PlacedPoint, PlacedPoint, PlacedPoint | None, bool]] = []
    for index, piece in enumerate(pieces):
        start = _piece_start(piece)
        end = _piece_end(piece)
        if isinstance(piece, PlacedArc) and piece.radius > 0.0 and piece.sweep != 0.0:
            clockwise = piece.sweep < 0
            if abs(piece.sweep) >= math.tau - _FULL_TURN_EPSILON:
                middle = piece.point_at(0.5)
                segments.append((start, middle, piece.center, clockwise))
                segments.append((middle, end, piece.center, clockwise))
            else:
                segments.append((start, end, piece.center, clockwise))
        following = _piece_start(pieces[(index + 1) % len(pieces)])
        if math.dist(end, following) > _JOIN_NM:
            segments.append((end, following, None, False))
    return [
        PlacedStroke(
            PROFILE_LAYER.name,
            None,
            "profile",
            f"profile.outer.{index}",
            None,
            start,
            end,
            center,
            clockwise,
            float(width_nm),
            "round",
        )
        for index, (start, end, center, clockwise) in enumerate(segments)
    ]


# A sweep this close to a full turn (radians) is a full circle.
_FULL_TURN_EPSILON = 1e-9
# Pieces whose ends lie within the one 100 nm tolerance join without an edge.
_JOIN_NM = 100.0


def _piece_start(piece: PlacedPiece) -> PlacedPoint:
    return piece.point_at(0.0) if isinstance(piece, PlacedArc) else piece


def _piece_end(piece: PlacedPiece) -> PlacedPoint:
    return piece.point_at(1.0) if isinstance(piece, PlacedArc) else piece


def view_profile_items(
    view: FabView, stroke_width_nm: float = PROFILE_STROKE_NM
) -> list[PlacedItem]:
    """Altium's profile film of a Fab view: its profile's outer edge
    stroked, each cutout filled as its ``PROFILE`` key states it
    (``profile_cutout``); none without a profile.

    A panel's embedded board copies are not drawn: Altium's profile film
    draws the panel alone, and only its board-edge rout routs the copies.
    """

    profile = board_profile(view)
    if profile is None:
        return []
    items: list[PlacedItem] = list(edge_strokes(profile.outer, stroke_width_nm))
    items.extend(profile_areas(view, (PROFILE_CUTOUT_KIND,)))
    return items


def write_gerber_profile(
    view: FabView,
    stroke_width_nm: float = PROFILE_STROKE_NM,
    **options: Unpack[GerberOptions],
) -> GerberLayerImage:
    """The profile film of a Fab view's profile (or of a view read back
    from its dump); an empty film without one. ``options`` are the
    writer's keywords of ``GerberOptions``, as ``write_gerber`` takes
    them. Rust's ``gerber::profile::write_gerber_profile`` is its twin."""

    items = view_profile_items(view, stroke_width_nm)
    return lower_items(items, PROFILE_LAYER, lowering_options(view, options))
