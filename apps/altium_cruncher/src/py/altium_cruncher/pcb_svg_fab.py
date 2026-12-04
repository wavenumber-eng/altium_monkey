"""pcb-svg's physical layer artwork and pad boxes from the board's Fab view."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING


from altium_monkey.fab.geometry.placed import (
    PlacedCapsule,
    PlacedDisk,
    PlacedShape,
)
from altium_monkey.fab.svg._lowering import _Page, _shape_path

from .pcb_svg_view_artwork import (
    ArtworkRequest,
    ViewArtwork,
    physical_view_fragments,
)
from .pcb_svg_helpers import fab_page, style_enabled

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
    copy_id: str | None = None,
) -> list[str]:
    """A component's pad box from the board's Fab view: the box of its pad
    lands on ``side``'s outer copper key (``DesignatorPads.box_mils``),
    drawn as the renderer's component pad box draws it; none where it has
    no pad land there."""
    bounds = pads.box_mils(component, side)
    if bounds is None:
        return []
    left, bottom, right, top = bounds
    copy_attr = f'data-copy="{html.escape(copy_id)}" ' if copy_id is not None else ""
    return [
        f'<g id="{html.escape(namespace)}">'
        f'<rect x="{context.fmt(context.x_to_svg(left))}" '
        f'y="{context.fmt(context.y_to_svg(top))}" '
        f'width="{context.fmt(max((right - left) * 0.0254, 0.01))}" '
        f'height="{context.fmt(max((top - bottom) * 0.0254, 0.01))}" '
        f'fill="none" stroke="{html.escape(color)}" '
        f'stroke-width="{context.fmt(stroke_width_mm)}" '
        f'data-component-designator="{html.escape(component.designator)}" '
        f'{copy_attr}data-feature="assembly-bounding-box"/></g>'
    ]


def view_pad_shape_fragment(
    shape: PlacedShape,
    context: SvgFrame,
    component: FabComponent,
    *,
    namespace: str,
    color: str,
    stroke_width_mm: float,
    copy_id: str | None = None,
) -> list[str]:
    """A single-pad component's exact pad shape outline (circle, rect,
    rounded rect, capsule/obround, or polygon) stroked in the assembly HLR
    style."""
    page = _Page(fab_page(context))
    copy_attr = f'data-copy="{html.escape(copy_id)}" ' if copy_id is not None else ""
    common = (
        f'fill="none" stroke="{html.escape(color)}" '
        f'stroke-width="{context.fmt(stroke_width_mm)}" '
        'stroke-linecap="round" stroke-linejoin="round" '
        f'data-component-designator="{html.escape(component.designator)}" '
        f'{copy_attr}data-feature="assembly-pad-outline"'
    )
    element = _pad_shape_svg_element(shape, page, common)
    if element is None:
        return []
    return [f'<g id="{html.escape(namespace)}">{element}</g>']


def _pad_shape_svg_element(shape: PlacedShape, page: _Page, common: str) -> str | None:
    if isinstance(shape, PlacedDisk):
        if shape.radius <= 0.0:
            return None
        cx, cy = page.point(shape.center).split(" ")
        return f'<circle cx="{cx}" cy="{cy}" r="{page.length(shape.radius)}" {common}/>'
    if isinstance(shape, PlacedCapsule):
        if shape.radius <= 0.0:
            return None
        if page.point(shape.start) == page.point(shape.end):
            cx, cy = page.point(shape.start).split(" ")
            return (
                f'<circle cx="{cx}" cy="{cy}" r="{page.length(shape.radius)}" '
                f"{common}/>"
            )
    data = _shape_path(shape, page)
    if not data:
        return None
    return f'<path d="{data}" {common}/>'


def view_pad_fallback_fragment(
    pads: DesignatorPads,
    context: SvgFrame,
    component: FabComponent,
    side: str,
    *,
    namespace: str,
    color: str,
    stroke_width_mm: float,
    allow_single_shape: bool = True,
    copy_id: str | None = None,
) -> list[str]:
    """Emit the exact pad shape outline for a single-pad component when
    ``allow_single_shape`` is enabled, otherwise fall back to the component's
    pad bounding box."""
    if allow_single_shape:
        shape = pads.single_pad_shape(component, side)
        if shape is not None:
            fragment = view_pad_shape_fragment(
                shape,
                context,
                component,
                namespace=namespace,
                color=color,
                stroke_width_mm=stroke_width_mm,
                copy_id=copy_id,
            )
            if fragment:
                return fragment
    return view_pad_box_fragment(
        pads,
        context,
        component,
        side,
        namespace=namespace,
        color=color,
        stroke_width_mm=stroke_width_mm,
        copy_id=copy_id,
    )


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
