"""Board material and open space for pcb-svg occlusion, from the Fab profile.

The board material is the Fab profile's outer outline less its cutouts, the
inner cutouts united as the occlusion mask paints them. A board whose profile
does not resolve, whose outline is invalid, or with a cutout not strictly
inside its outline, has no trusted material: every test that would hide
artwork then answers that it may show, so nothing is dropped (ADR-0012). BOARD_SUBSTRATE
itself is drawn from the Fab profile and holes by ``pcb_svg_overlay_surfaces``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import hashlib
import math
from typing import TYPE_CHECKING

from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedShapeError,
    PlacedOutline,
    shape_from_geometry,
)
from altium_monkey.geom import GeomAffine2D, GeomRing2D
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .pcb_board_region_envelope_index import BoardRegionEnvelopeIndex

if TYPE_CHECKING:
    from altium_monkey.fab_view_contracts.generated import FabProfile

_NM_PER_MIL = 25_400.0
# Arcs are flattened in steps of at most this turn.
_ARC_STEP = math.radians(0.5)


@dataclass(frozen=True)
class _BoardOpenSpaceIndex:
    """Conservative board/opening test used to suppress invisible aperture art."""

    region_index: BoardRegionEnvelopeIndex
    opening_bounds_mils: tuple[tuple[float, float, float, float], ...]
    clearance_mils: float = 1e-3
    material_geometry: BaseGeometry | None = None
    material_geometry_trusted: bool = True
    _strict_material_geometry: BaseGeometry | None = field(
        init=False, repr=False, compare=False, default=None
    )
    _material_wkb_sha256: str | None = field(
        init=False, repr=False, compare=False, default=None
    )

    def __post_init__(self) -> None:
        if self.material_geometry_trusted and self.material_geometry is not None:
            object.__setattr__(
                self,
                "_strict_material_geometry",
                self.material_geometry.buffer(-self.clearance_mils),
            )
        if self.material_geometry is not None:
            object.__setattr__(
                self,
                "_material_wkb_sha256",
                hashlib.sha256(self.material_geometry.wkb).hexdigest(),
            )

    def cache_identity(self) -> dict[str, object]:
        """Identify every input that can change the conservative skip result."""

        return {
            "clearance_mils": self.clearance_mils,
            "opening_bounds_mils": self.opening_bounds_mils,
            "material_geometry_trusted": self.material_geometry_trusted,
            "material_wkb_sha256": self._material_wkb_sha256,
        }

    def may_intersect(
        self,
        *,
        anchor_mm: tuple[float, float],
        bounds_local_mm: tuple[float, float, float, float, float, float],
    ) -> bool:
        mm_per_mil = 0.0254
        left = (anchor_mm[0] + bounds_local_mm[0]) / mm_per_mil
        top = (anchor_mm[1] + bounds_local_mm[1]) / mm_per_mil
        right = (anchor_mm[0] + bounds_local_mm[3]) / mm_per_mil
        bottom = (anchor_mm[1] + bounds_local_mm[4]) / mm_per_mil
        query_box = box(left, top, right, bottom)
        if not self.material_geometry_trusted:
            return True
        if self.material_geometry is not None:
            material = self._strict_material_geometry
            fully_inside = bool(
                material is not None
                and not material.is_empty
                and material.covers(query_box)
            )
        else:
            fully_inside = self.region_index.fully_contains_bounds(
                left,
                top,
                right,
                bottom,
                clearance_mils=self.clearance_mils,
            )
        if not fully_inside:
            return True
        tolerance = self.clearance_mils
        return any(
            left <= opening[2] + tolerance
            and right >= opening[0] - tolerance
            and top <= opening[3] + tolerance
            and bottom >= opening[1] - tolerance
            for opening in self.opening_bounds_mils
        )


def _space_id(index: _BoardOpenSpaceIndex | None) -> object:
    return None if index is None else index.cache_identity()


def profile_material_geometry(
    profile: FabProfile | None,
) -> tuple[BaseGeometry | None, float, bool]:
    """The board material of the Fab view's profile (``profile()``), in mils:
    its outer ring less its cutouts, the largest arc chord error, and whether
    the area is trusted (``material_geometry``); none without a profile."""
    if profile is None:
        return None, 0.0, False
    try:
        outer, error = ring_mils(profile.outer)
        cutouts = [ring_mils(cutout.ring) for cutout in profile.cutouts]
    except (PlacedShapeError, ValueError, ArithmeticError):
        return None, 0.0, False
    return material_geometry(
        outer, [ring for ring, _ in cutouts], max([error, *(e for _, e in cutouts)])
    )


def material_geometry(
    outer: Sequence[tuple[float, float]],
    cutouts: Sequence[Sequence[tuple[float, float]]],
    chord_error: float = 0.0,
) -> tuple[BaseGeometry | None, float, bool]:
    """Board material from rings in mils: the outer ring less its cutouts.

    Inner cutouts are united, as the occlusion mask paints them, so cutouts
    that overlap each other give the material that is drawn. The material is
    untrusted unless the outer ring is valid and every cutout is a valid ring
    strictly inside it; a cutout touching or crossing the outline, or any other
    invalid topology, never feeds the open-space test.
    """

    if len(outer) < 3:
        return None, chord_error, False
    shell = Polygon(outer)
    if not shell.is_valid or shell.is_empty:
        return None, chord_error, False
    holes = [Polygon(ring) for ring in cutouts if len(ring) >= 3]
    if any(
        not hole.is_valid
        or hole.is_empty
        or not shell.contains(hole)
        or hole.intersects(shell.exterior)
        for hole in holes
    ):
        return None, chord_error, False
    geometry = shell.difference(unary_union(holes)) if holes else shell
    if not geometry.is_valid or geometry.is_empty:
        return None, chord_error, False
    # Erode past the maximum arc chord error before declaring a strict
    # interior. This makes tessellation uncertainty conservative.
    return geometry, chord_error + 1e-3, True


def ring_mils(ring: GeomRing2D) -> tuple[list[tuple[float, float]], float]:
    """A profile ring's points in mils, arcs flattened, and the chord error."""

    shape = shape_from_geometry(ring, GeomAffine2D.identity())
    if not isinstance(shape, PlacedOutline):
        raise ValueError(f"profile ring is a {type(shape).__name__}")
    flat: list[tuple[float, float]] = []
    error = 0.0
    for piece in shape.pieces:
        if not isinstance(piece, PlacedArc):
            flat.append((piece[0] / _NM_PER_MIL, piece[1] / _NM_PER_MIL))
            continue
        steps = max(1, math.ceil(abs(piece.sweep) / _ARC_STEP))
        radius = piece.radius / _NM_PER_MIL
        error = max(error, radius * (1.0 - math.cos(abs(piece.sweep) / steps / 2.0)))
        flat.extend(
            (
                (piece.center[0] + piece.radius * math.cos(angle)) / _NM_PER_MIL,
                (piece.center[1] + piece.radius * math.sin(angle)) / _NM_PER_MIL,
            )
            for angle in (
                piece.start + piece.sweep * i / steps for i in range(steps + 1)
            )
        )
    return flat, error
