"""SVG writers: a Fab view lowered to SVG, one layer film per document, in
board coordinates.

``write_svg`` lowers one layer key of a Fab view, as the Gerber writers do;
``write_svg_profile`` draws the board profile, ``write_svg_holes`` its holes,
``write_svg_board`` its layers in one document (``Fab.to_svg``), and
``svg_frame`` the frame a set of layer images shares.
``svg_layer_elements``, ``svg_hole_elements``, ``svg_hole_paths`` (each hole
with its path data), ``svg_profile_elements``, ``svg_profile_paths`` and
``svg_view_item_elements`` a key's items, the holes, the board's material
and one view item, are for pages that compose their own document.
"""

from ._lowering import (
    PlaneFilm,
    SvgLayerImage,
    SvgWriterOptions,
    svg_hole_elements,
    svg_frame,
    svg_hole_paths,
    svg_item_writable,
    svg_layer_elements,
    svg_profile_elements,
    svg_profile_paths,
    svg_view_item_elements,
    svg_virtual_layer_elements,
    write_svg,
    write_svg_board,
    write_svg_holes,
    write_svg_profile,
)

__all__ = (
    "PlaneFilm",
    "SvgLayerImage",
    "SvgWriterOptions",
    "svg_hole_elements",
    "svg_frame",
    "svg_hole_paths",
    "svg_item_writable",
    "svg_layer_elements",
    "svg_profile_elements",
    "svg_profile_paths",
    "svg_view_item_elements",
    "svg_virtual_layer_elements",
    "write_svg",
    "write_svg_board",
    "write_svg_holes",
    "write_svg_profile",
)
