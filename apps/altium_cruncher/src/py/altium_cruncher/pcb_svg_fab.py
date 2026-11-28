"""pcb-svg's physical layer artwork and pad boxes from the board's Fab view."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING


from .pcb_svg_view_artwork import (
    ArtworkRequest,
    ViewArtwork,
    physical_view_fragments,
)
from .pcb_svg_helpers import style_enabled

if TYPE_CHECKING:
    from altium_monkey.altium_pcb_layer_ref import PcbLayerRef

    from .pcb_svg_frame import SvgFrame
    from altium_monkey.fab_view_contracts.generated import FabComponent

    from .altium_cruncher_pcb_designator_pads import DesignatorPads


def view_pad_box_fragment(
    pads: DesignatorPads,
    context: SvgFrame,
    component: FabComponent,
    side: str,
    *,
    namespace: str,
    color: str,
    stroke_width_mm: float,
) -> list[str]:
    """A component's pad box from the board's Fab view: the box of its pad
    lands on ``side``'s outer copper key (``DesignatorPads.box_mils``),
    drawn as the renderer's component pad box draws it; none where it has
    no pad land there."""
    bounds = pads.box_mils(component, side)
    if bounds is None:
        return []
    left, bottom, right, top = bounds
    return [
        f'<g id="{html.escape(namespace)}">'
        f'<rect x="{context.fmt(context.x_to_svg(left))}" '
        f'y="{context.fmt(context.y_to_svg(top))}" '
        f'width="{context.fmt(max((right - left) * 0.0254, 0.01))}" '
        f'height="{context.fmt(max((top - bottom) * 0.0254, 0.01))}" '
        f'fill="none" stroke="{html.escape(color)}" '
        f'stroke-width="{context.fmt(stroke_width_mm)}" '
        f'data-component-designator="{html.escape(component.designator)}" '
        'data-feature="assembly-bounding-box"/></g>'
    ]


def physical_artwork_results(
    art: ViewArtwork,
    context: SvgFrame,
    layer_ref: PcbLayerRef,
    styles: dict[str, dict[str, object]],
    *,
    namespace: str,
    record_filtered_empty: bool = False,
) -> list[str]:
    """The token's configured artwork from the board's Fab view (``art``,
    ``pcb_svg_view_artwork``), clipped to the board where the output's
    options clip to the outline."""
    options = context.options
    request = ArtworkRequest(
        ref=layer_ref,
        styles=styles,
        namespace=namespace,
        record_filtered_empty=record_filtered_empty,
        clip=options.clip_to_outline,
        clip_holes=options.clip_holes,
        keepout=style_enabled(styles, "keepout"),
    )
    return physical_view_fragments(art, context, request)
