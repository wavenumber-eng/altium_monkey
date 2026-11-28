"""Board openings that reveal opposite-side component artwork, from the Fab view.

An uncut opposite-side projection shows through routed cutouts, applicable
through bores and beyond the board edge. Film apertures are not mechanical
openings. A bore the solder mask covers, a filled or plugged via, and blind
or buried vias do not reveal the other side: a bore is open where its face's
mask films in the board's Fab view have an opening over it
(``BoreOpenings``).
"""

from __future__ import annotations

from dataclasses import dataclass
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Literal

from .pcb_svg_frame import SvgFrame
from msgspec import UnsetType
from altium_monkey.fab.svg import svg_hole_elements, svg_profile_paths
from altium_monkey.geom import GeomBounds2D, geometry_bounds

from .altium_cruncher_pcb_svg_substrate import (
    _BoardOpenSpaceIndex,
    profile_material_geometry,
)
from .pcb_svg_helpers import fab_page
from .pcb_svg_view_holes import bore_openings

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
from .pcb_board_region_envelope_index import BoardRegionEnvelopeIndex

type BoardSide = Literal["top", "bottom"]

SVG = "http://www.w3.org/2000/svg"
_NM_PER_MIL = 25_400.0


@dataclass(frozen=True)
class BoardOcclusionDomain:
    """Board footprint minus the openings that reveal the opposite side."""

    outline: str
    cutouts: tuple[str, ...]
    # The same open bores, painted black for the positive mask and white for
    # its complement.
    closed_bores: str
    open_bores: str

    def mask_element(
        self,
        ctx: SvgFrame,
        mask_id: str,
        *,
        extent: tuple[float, float, float, float],
        complement: bool = False,
    ) -> ET.Element:
        """Emit the positive domain or its complement over an explicit canvas."""
        x, y, width, height = (ctx.fmt(value) for value in extent)
        mask = ET.Element(
            f"{{{SVG}}}mask",
            {
                "id": mask_id,
                "maskUnits": "userSpaceOnUse",
                "maskContentUnits": "userSpaceOnUse",
                "x": x,
                "y": y,
                "width": width,
                "height": height,
                "style": "mask-type:luminance",
                "color-interpolation": "sRGB",
            },
        )
        board, opening = ("black", "white") if complement else ("white", "black")
        if complement:
            rect = {"x": x, "y": y, "width": width, "height": height, "fill": "white"}
            ET.SubElement(mask, f"{{{SVG}}}rect", rect)
        # Independent shapes painted over the outline make overlapping and
        # edge-crossing cutouts a union, which an even-odd domain would not.
        for path, fill in (
            (self.outline, board),
            *((cutout, opening) for cutout in self.cutouts),
        ):
            ET.SubElement(
                mask,
                f"{{{SVG}}}path",
                {"d": path, "fill": fill, "fill-rule": "evenodd"},
            )
        bores = self.open_bores if complement else self.closed_bores
        mask.append(ET.fromstring(f'<g xmlns="{SVG}">{bores}</g>'))
        return mask


def board_occlusion_domain(
    query: FabView, ctx: SvgFrame, side: BoardSide
) -> BoardOcclusionDomain:
    """The opposite-side visibility domain on the canvas of ``ctx``, from
    the board's Fab view: its outline and cutouts (``profile()``, arcs in
    quarter turns) and the bores that open ``side``
    (``BoreOpenings.opens``), drawn by the Fab SVG writer."""
    paths = svg_profile_paths(query, fab_page(ctx))
    if paths is None:
        raise ValueError("board occlusion domain requires a board outline")
    openings = bore_openings(query)

    def bores(name: str, color: str) -> str:
        elements = svg_hole_elements(
            query,
            fab_page(ctx, color),
            select=lambda hole: openings.opens(hole, side),
        )
        return f'<g id="board-occlusion-{side}-{name}">{"".join(elements)}</g>'

    return BoardOcclusionDomain(
        paths[0],
        paths[1],
        bores("closed", "#000000"),
        bores("open", "#FFFFFF"),
    )


def view_open_space_index(
    query: FabView,
    side: BoardSide,
    region_index: BoardRegionEnvelopeIndex,
) -> _BoardOpenSpaceIndex:
    """Index the openings of the occlusion domain for conservative skip
    tests, from the board's Fab view: its cutouts (``profile()``), the
    bores that open ``side`` (``BoreOpenings.opens``) and the profile's
    material."""
    profile = query.profile()
    bounds = (
        [_bounds_mils(geometry_bounds(cutout.ring)) for cutout in profile.cutouts]
        if profile is not None
        else []
    )
    openings = bore_openings(query)
    bounds.extend(
        _bounds_mils(
            geometry_bounds(
                hole.shape,
                xform=None if isinstance(hole.placement, UnsetType) else hole.placement,
            )
        )
        for hole in query.holes()
        if openings.opens(hole, side)
    )
    material, arc_clearance, trusted = profile_material_geometry(profile)
    return _BoardOpenSpaceIndex(
        region_index, tuple(bounds), max(1e-3, arc_clearance), material, trusted
    )


def _bounds_mils(bounds: GeomBounds2D) -> tuple[float, float, float, float]:
    return (
        bounds.min.x / _NM_PER_MIL,
        bounds.min.y / _NM_PER_MIL,
        bounds.max.x / _NM_PER_MIL,
        bounds.max.y / _NM_PER_MIL,
    )
