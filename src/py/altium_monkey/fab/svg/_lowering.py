"""SVG lowering of the Fab view's placed items: one layer film per document.

The page maps a board point ``(x, y)``, in nanometres with +Y up, to SVG user
units with +Y down by one transform::

    svg_x = (x - origin_x) / unit_nm
    svg_y = (origin_y - y) / unit_nm

``unit_nm`` is a millimetre and ``origin_nm`` the board origin by default.
The root states both (``data-unit-nm``, ``data-origin-nm``), so a reader
recovers board coordinates, and its ``viewBox`` is the frame: the profile's
box when the view has a profile, else the layer's. Every coordinate and
length is rounded once to ``decimal_digits`` of the user unit.

Items are drawn as the Gerber lowering draws them: a disk as a circle; an
annulus, a rect, a capsule and an outline as filled paths, each arc an ``A``
command of at most a quarter turn, holes as further subpaths under
``fill-rule="evenodd"``; a round-capped stroke as a stroked path with a round
cap. A butt- or square-capped stroke is drawn only as the areas the items
state for it; one that reaches the lowering is not written
(``stroke_cap_not_stated``). A stroke whose centreline lies within 100 nm of
one point (a dot) is drawn only as the disk the view states for it; one that
reaches the lowering is not written (``stroke_dot_not_stated``). A
plane layer is Altium's negative film by default, as its Gerber is: the
profile's outer outline painted where the plane has no copper, masked by the
cutouts and the plane's areas, which its flashes paint back
(``data-polarity="negative"``); ``plane_film="positive"`` paints the plane
copper the view states (``step.plane_copper``) instead of its areas and
flashes. Nothing is clipped to the profile or to the holes.

``annotations`` are drawn over an image's layers, in their order:
``pad_labels`` writes each copper land's pad designator (``pin``) at the
centre of its pad's lands on that key, sized to fit inside their box;
``origin_marker`` strokes a circle and cross at the board's user origin
(``board().origin``; a footprint's is (0, 0)), and its box joins the
frame. A mirrored image places them mirrored and keeps its labels readable.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedShapeError,
    PlacedLand,
    PlacedLayer,
    PlacedItem,
    PlacedPiece,
    PlacedPoint,
    PlacedProfile,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    FabWriterDiagnostic,
    PLANE_CLEAR_KIND,
    PLANE_REGION_KIND,
    arc_sweep,
    shape_from_geometry,
    stroke_dot,
)
from altium_monkey.fab.view.strokes import covered_shapes
from altium_monkey.fab._view_items import (
    LayerItems,
    ViewItem,
    board_profile,
    layer_items,
    placed_view_item,
)
from altium_monkey.fab.virtual._params import VirtualDiagnosticCollector
from altium_monkey.fab_view_contracts.generated import (
    FabDiagnostic,
    FabSvgAnnotation,
    FabSvgOriginMarker,
    FabSvgPadLabels,
)
from altium_monkey.geom.generated import GeomAffine2D

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab.virtual import (
        VirtualItemStyle,
        VirtualLayerOptions,
        VirtualLayerResult,
    )
    from altium_monkey.fab_view_contracts.generated import FabHole
    from altium_monkey.fab_view_contracts.generated import FabLayer

PlaneFilm = Literal["negative", "positive"]
Bounds = tuple[float, float, float, float]

_QUARTER = math.pi / 2.0


@dataclass(frozen=True)
class SvgWriterOptions:
    """The page: ``decimal_digits`` of the user unit (six, a 1 nm grid in
    millimetres, by default), nanometres per user unit, the board point at
    the SVG origin, the board box shown (``None``: the profile's, else the
    layer's), the paint, a plane's film, whether each element names its
    item (``data-kind``, ``data-id``, ``data-net``, ``data-source``), the
    display size of one millimetre (``scale``; the geometry stays in the
    user unit), whether the image is mirrored left to right about its
    frame's centre (``mirror``, a bottom view), its clips: the holes a
    copper key's drill pairs span knocked out (``clip_holes``) and each key
    clipped to the board, the profile's outline less its cutouts
    (``clip_to_outline``), and what it draws over its layers
    (``annotations``, ``FabSvgOptions.annotations``)."""

    decimal_digits: int = 6
    unit_nm: float = 1_000_000.0
    origin_nm: PlacedPoint = (0.0, 0.0)
    frame_nm: Bounds | None = None
    color: str = "black"
    plane_film: PlaneFilm = "negative"
    annotate: bool = False
    scale: float = 1.0
    mirror: bool = False
    clip_holes: bool = False
    clip_to_outline: bool = False
    annotations: tuple[FabSvgAnnotation, ...] = ()
    virtual_options: VirtualLayerOptions | None = None
    virtual_style_overrides: Mapping[str, VirtualItemStyle] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class SvgLayerImage:
    """One layer's SVG text, how many items it holds and what it left out."""

    text: str
    written: int
    diagnostics: tuple[FabWriterDiagnostic, ...] = ()
    virtual_diagnostics: tuple[FabDiagnostic, ...] = ()


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


class _Page:
    """Board nanometres to rounded SVG user-unit text."""

    __slots__ = ("digits", "unit", "ox", "oy", "scale", "mirror")

    def __init__(self, options: SvgWriterOptions) -> None:
        self.digits = options.decimal_digits
        self.unit = options.unit_nm
        self.ox, self.oy = options.origin_nm
        self.scale = options.scale
        self.mirror = options.mirror

    def number(self, value: float) -> str:
        text = f"{value:.{self.digits}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return "0" if text in ("", "-0") else text

    def length(self, nm: float) -> str:
        return self.number(nm / self.unit)

    def point(self, p: PlacedPoint) -> str:
        return (
            f"{self.number((p[0] - self.ox) / self.unit)} "
            f"{self.number((self.oy - p[1]) / self.unit)}"
        )


# Path data ---------------------------------------------------------------------


def _arc_data(arc: PlacedArc, page: _Page) -> list[str]:
    """``A`` commands from the arc's start to its end, each at most a quarter
    turn; a counter-clockwise board arc is SVG's negative sweep (flag 0)."""

    count = max(1, math.ceil(abs(arc.sweep) / _QUARTER - 1e-9))
    radius = page.length(arc.radius)
    flag = "0" if arc.sweep > 0 else "1"
    return [
        f"A {radius} {radius} 0 0 {flag} {page.point(arc.point_at(k / count))}"
        for k in range(1, count + 1)
    ]


def _ring_data(pieces: Sequence[PlacedPiece], page: _Page) -> str:
    """One closed subpath through the pieces: a corner is a line to it, an
    arc a line to its start and the arc to its end."""

    commands: list[str] = []
    last = ""
    for piece in pieces:
        start = piece.point_at(0.0) if isinstance(piece, PlacedArc) else piece
        target = page.point(start)
        if not commands:
            commands.append(f"M {target}")
        elif target != last:
            commands.append(f"L {target}")
        last = target
        if isinstance(piece, PlacedArc):
            commands.extend(_arc_data(piece, page))
            last = page.point(piece.point_at(1.0))
    commands.append("Z")
    return " ".join(commands)


def _circle_ring(center: PlacedPoint, radius: float) -> tuple[PlacedArc]:
    return (PlacedArc(center, radius, 0.0, math.tau),)


def _capsule_ring(capsule: PlacedCapsule) -> tuple[PlacedArc, PlacedArc]:
    (sx, sy), (ex, ey) = capsule.start, capsule.end
    angle = math.atan2(ey - sy, ex - sx)
    return (
        PlacedArc(capsule.end, capsule.radius, angle - math.pi / 2.0, math.pi),
        PlacedArc(capsule.start, capsule.radius, angle + math.pi / 2.0, math.pi),
    )


# Elements ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Paint:
    color: str
    extra: str = ""


def _circle(center: PlacedPoint, radius: float, page: _Page, paint: _Paint) -> str:
    cx, cy = page.point(center).split(" ")
    return (
        f'<circle cx="{cx}" cy="{cy}" r="{page.length(radius)}" '
        f'fill="{_escape(paint.color)}" stroke="none"{paint.extra}/>'
    )


def _filled(data: str, paint: _Paint) -> str:
    return (
        f'<path d="{data}" fill="{_escape(paint.color)}" fill-rule="evenodd" '
        f'stroke="none"{paint.extra}/>'
    )


def _shape_elements(shape: PlacedShape, page: _Page, paint: _Paint) -> list[str]:
    if isinstance(shape, PlacedDisk):
        if shape.hole > 0.0:
            if shape.hole >= shape.radius:
                return []
            data = " ".join(
                _ring_data(_circle_ring(shape.center, radius), page)
                for radius in (shape.radius, shape.hole)
            )
            return [_filled(data, paint)]
        if shape.radius <= 0.0:
            return []
        return [_circle(shape.center, shape.radius, page, paint)]
    if isinstance(shape, PlacedRect):
        return [_filled(_ring_data(shape.corners, page), paint)]
    if isinstance(shape, PlacedCapsule):
        if shape.radius <= 0.0:
            return []
        if page.point(shape.start) == page.point(shape.end):
            return [_circle(shape.start, shape.radius, page, paint)]
        return [_filled(_ring_data(_capsule_ring(shape), page), paint)]
    data = " ".join(_ring_data(ring, page) for ring in (shape.pieces, *shape.holes))
    return [_filled(data, paint)]


def _pen(data: str, width: float, page: _Page, paint: _Paint) -> str:
    return (
        f'<path d="{data}" fill="none" stroke="{_escape(paint.color)}" '
        f'stroke-width="{page.length(width)}" stroke-linecap="round"{paint.extra}/>'
    )


def _stroke_elements(stroke: PlacedStroke, page: _Page, paint: _Paint) -> list[str]:
    # A dot comes as its disk (``stroke_dot_not_stated``).
    if stroke.width <= 0.0:
        return []
    half = stroke.width / 2.0
    if stroke.center is not None:
        radius = math.dist(stroke.center, stroke.start)
        if math.dist(stroke.start, stroke.end) <= COINCIDENT_NM:
            # A full turn has no ends, so every cap draws the same ring.
            ring = PlacedDisk(stroke.center, radius + half, max(radius - half, 0.0))
            return _shape_elements(ring, page, paint)
    if stroke.cap != "round":
        # A capped stroke comes as its areas (``stroke_cap_not_stated``).
        return []
    if page.point(stroke.start) == page.point(stroke.end):
        return [_circle(stroke.start, half, page, paint)]
    if stroke.center is None:
        data = f"M {page.point(stroke.start)} L {page.point(stroke.end)}"
        return [_pen(data, stroke.width, page, paint)]
    center = stroke.center
    start = math.atan2(stroke.start[1] - center[1], stroke.start[0] - center[0])
    sweep = arc_sweep(stroke.start, stroke.end, center, stroke.clockwise)
    arc = PlacedArc(center, math.dist(center, stroke.start), start, sweep)
    data = " ".join([f"M {page.point(stroke.start)}", *_arc_data(arc, page)])
    return [_pen(data, stroke.width, page, paint)]


def _item_elements(item: PlacedItem, page: _Page, paint: _Paint) -> list[str]:
    if isinstance(item, PlacedStroke):
        return _stroke_elements(item, page, paint)
    return _shape_elements(item.shape, page, paint)


def _placed_item_elements(
    item: PlacedItem,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    color: str | None = None,
    attributes: str = "",
) -> list[str]:
    """A placed item's SVG elements on the options' page, painted ``color``
    (``options.color`` by default), each carrying ``attributes`` (further
    attribute text, such as an id); none for an item with a number that is
    not finite, or a butt- or square-capped stroke, which ``write_svg``
    names (``svg_item_not_written``, ``stroke_cap_not_stated``)."""

    if not all(math.isfinite(value) for value in _item_numbers(item)):
        return []
    extra = f" {attributes.strip()}" if attributes.strip() else ""
    if options.annotate:
        extra += _annotation(item)
    paint = _Paint(options.color if color is None else color, extra)
    return _item_elements(item, _Page(options), paint)


def svg_item_writable(item: PlacedItem) -> bool:
    """Whether every number of the item is finite, so it can be drawn."""

    return all(math.isfinite(value) for value in _item_numbers(item))


def _annotation(item: PlacedItem) -> str:
    parts = [f' data-kind="{_escape(item.kind)}"']
    if item.id:
        parts.append(f' data-id="{_escape(item.id)}"')
    if item.net is not None:
        parts.append(f' data-net="{_escape(item.net)}"')
    if item.source is not None:
        parts.append(f' data-source="{_escape(item.source[0])} {item.source[1]}"')
    return "".join(parts)


# Finiteness and bounds -----------------------------------------------------------


def _piece_numbers(piece: PlacedPiece) -> tuple[float, ...]:
    if isinstance(piece, PlacedArc):
        return (*piece.center, piece.radius, piece.start, piece.sweep)
    return tuple(piece)


def _shape_numbers(shape: PlacedShape) -> tuple[float, ...]:
    if isinstance(shape, PlacedDisk):
        return (*shape.center, shape.radius, shape.hole)
    if isinstance(shape, PlacedRect):
        return tuple(value for corner in shape.corners for value in corner)
    if isinstance(shape, PlacedCapsule):
        return (*shape.start, *shape.end, shape.radius)
    rings = (shape.pieces, *shape.holes)
    return tuple(
        value for ring in rings for piece in ring for value in _piece_numbers(piece)
    )


def _item_numbers(item: PlacedItem) -> tuple[float, ...]:
    if isinstance(item, PlacedStroke):
        center = item.center or (0.0, 0.0)
        return (*item.start, *item.end, *center, item.width)
    return _shape_numbers(item.shape)


def _shape_bounds(shape: PlacedShape) -> Bounds:
    """The shape's box; an arc counts its whole circle."""

    if isinstance(shape, PlacedDisk):
        (x, y), r = shape.center, shape.radius
        return (x - r, y - r, x + r, y + r)
    if isinstance(shape, PlacedRect):
        xs = [x for x, _ in shape.corners]
        ys = [y for _, y in shape.corners]
        return (min(xs), min(ys), max(xs), max(ys))
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        xs = (shape.start[0], shape.end[0])
        ys = (shape.start[1], shape.end[1])
        return (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)
    boxes: list[Bounds] = []
    for piece in shape.pieces:
        if isinstance(piece, PlacedArc):
            (x, y), r = piece.center, piece.radius
            boxes.append((x - r, y - r, x + r, y + r))
        else:
            boxes.append((piece[0], piece[1], piece[0], piece[1]))
    return _union(boxes)


def _item_bounds(item: PlacedItem) -> Bounds:
    if not isinstance(item, PlacedStroke):
        return _shape_bounds(item.shape)
    half = item.width / 2.0
    if item.center is None:
        xs = (item.start[0], item.end[0])
        ys = (item.start[1], item.end[1])
        return (min(xs) - half, min(ys) - half, max(xs) + half, max(ys) + half)
    (x, y) = item.center
    r = math.dist(item.center, item.start) + half
    return (x - r, y - r, x + r, y + r)


def _union(boxes: Sequence[Bounds]) -> Bounds:
    if not boxes:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


# Documents -----------------------------------------------------------------------


def _mask_id(name: str) -> str:
    return "fab-film-" + (
        re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "layer"
    )


def _document(
    page: _Page,
    frame: Bounds,
    attributes: dict[str, str],
    body: list[str],
    over: Sequence[str] = (),
) -> str:
    """The SVG document of ``body``, mirrored where the page is, then
    ``over`` (the annotations, placed already) outside the mirror."""

    x0, y0, x1, y1 = frame
    view = " ".join(
        (
            page.number((x0 - page.ox) / page.unit),
            page.number((page.oy - y1) / page.unit),
            page.length(x1 - x0),
            page.length(y1 - y0),
        )
    )
    width = page.number((x1 - x0) / 1_000_000.0 * page.scale)
    height = page.number((y1 - y0) / 1_000_000.0 * page.scale)
    stated = "".join(f' {key}="{_escape(value)}"' for key, value in attributes.items())
    origin = f"{page.number(page.ox)} {page.number(page.oy)}"
    if page.mirror:
        # Mirrored left to right about the frame's centre: x' = left + right - x.
        across = page.number((x0 + x1 - 2 * page.ox) / page.unit)
        body = [f'<g transform="matrix(-1 0 0 1 {across} 0)">', *body, "</g>"]
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}" '
        f'width="{width}mm" height="{height}mm"{stated} '
        f'data-unit-nm="{page.number(page.unit)}" data-origin-nm="{origin}">'
    )
    return "\n".join([head, *body, *over, "</svg>"]) + "\n"


def _masked(
    outers: Sequence[PlacedShape],
    cutters: list[str],
    mask_id: str,
    page: _Page,
    color: str,
) -> list[str]:
    """The outer shapes painted except where the cutters are: a luminance
    mask of white over their box, the cutters black."""

    if not cutters:
        return [
            e for outer in outers for e in _shape_elements(outer, page, _Paint(color))
        ]
    paint = _Paint(color, f' mask="url(#{mask_id})"')
    base = [
        element for outer in outers for element in _shape_elements(outer, page, paint)
    ]
    x0, y0, x1, y1 = _union([_shape_bounds(outer) for outer in outers])
    corner = page.point((x0, y1)).split(" ")
    mw, mh = page.length(x1 - x0), page.length(y1 - y0)
    white = f'<rect x="{corner[0]}" y="{corner[1]}" width="{mw}" height="{mh}" fill="white"/>'
    return [
        f'<mask id="{mask_id}" maskUnits="userSpaceOnUse" x="{corner[0]}" y="{corner[1]}" width="{mw}" height="{mh}">',
        white,
        *cutters,
        "</mask>",
        *base,
    ]


def write_svg(
    view: FabView,
    layer_key: str,
    options: SvgWriterOptions = SvgWriterOptions(),
) -> SvgLayerImage:
    """Lower one layer key of a Fab view (``FabView.layer``), or of a view
    read back from its dump; a plane layer's negative film is cut from the
    view's profile, its positive film is the plane's positive copper (its
    ``PLANE<n>COPPER`` key). Virtual layer keys (``CUTOUTS``, ``PIN1_TOP``,
    ``DIODES_TOP``, ``ASSEMBLY_OUTLINES_TOP``, etc.) are computed on demand
    with ``options.virtual_options``.

    An item the writer cannot place is left out with an
    ``svg_item_not_written`` error. Raises ``ValueError`` when the view has
    no such layer. Rust's ``svg::write_svg`` is its twin."""

    from altium_monkey.fab.virtual import build_virtual_layer, is_virtual_layer_key

    if is_virtual_layer_key(layer_key):
        result = build_virtual_layer(view, layer_key, options.virtual_options)
        return _lower_virtual_layer(
            result,
            options,
            board_profile(view),
            _Clips(view, layer_key)
            if options.clip_holes or options.clip_to_outline
            else None,
            _marker_origin(view, options),
        )

    layer = layer_items(view, layer_key, {})
    plane_copper = _plane_copper(view, layer_key, layer) if layer.layer.plane else None
    clips = (
        _Clips(view, layer_key)
        if options.clip_holes or options.clip_to_outline
        else None
    )
    image = _lower_items(
        layer.items,
        layer.layer,
        options,
        board_profile(view),
        plane_copper,
        clips,
        _marker_origin(view, options),
    )
    not_written = tuple(_not_placed(layer.not_placed))
    return replace(image, diagnostics=(*not_written, *image.diagnostics))


def _outline_stroke_elements(
    shape: PlacedShape,
    width_nm: float,
    color: str,
    page: _Page,
    extra: str = "",
) -> list[str]:
    """Stroke a shape's boundary with ``color`` and ``width_nm`` (for SVG halos
    and shaded polygon borders)."""

    if width_nm <= 0.0:
        return []
    data = _shape_path(shape, page)
    return [
        f'<path d="{data}" fill="none" stroke="{_escape(color)}" '
        f'stroke-width="{page.length(width_nm)}" stroke-linecap="round" '
        f'stroke-linejoin="round"{extra}/>'
    ]


def _merge_virtual_style(
    base: VirtualItemStyle | None,
    override: VirtualItemStyle | None,
) -> VirtualItemStyle | None:
    if override is None:
        return base
    if base is None:
        return override
    from altium_monkey.fab.virtual import VirtualItemStyle

    return VirtualItemStyle(
        fill=override.fill if override.fill is not None else base.fill,
        stroke=override.stroke if override.stroke is not None else base.stroke,
        halo_color=(
            override.halo_color if override.halo_color is not None else base.halo_color
        ),
        halo_width_nm=(
            override.halo_width_nm
            if override.halo_width_nm is not None
            else base.halo_width_nm
        ),
        opacity=override.opacity if override.opacity is not None else base.opacity,
        dash_array_nm=(
            override.dash_array_nm if override.dash_array_nm else base.dash_array_nm
        ),
    )


def _dash_attribute(style: VirtualItemStyle | None, page: _Page) -> str:
    if style is None or not style.dash_array_nm:
        return ""
    parts = [page.length(d) for d in style.dash_array_nm if d > 0.0]
    return f' stroke-dasharray="{" ".join(parts)}"' if parts else ""


def _append_virtual_item_elements(
    item: PlacedItem,
    style: VirtualItemStyle | None,
    page: _Page,
    options: SvgWriterOptions,
    halo_elements: list[str],
    main_elements: list[str],
) -> None:
    extra = _annotation(item) if options.annotate else ""
    eff_opacity = (
        style.opacity if style is not None and style.opacity is not None else 1.0
    )
    if 0.0 <= eff_opacity < 1.0:
        extra = f'{extra} opacity="{eff_opacity:g}"'
    stroke_extra = f"{extra}{_dash_attribute(style, page)}"
    eff_halo_w = (
        style.halo_width_nm
        if style is not None and style.halo_width_nm is not None
        else 0.0
    )
    if style is not None and style.halo_color and eff_halo_w > 0.0:
        if isinstance(item, PlacedStroke):
            halo_elements.extend(
                _stroke_elements(
                    replace(item, width=eff_halo_w),
                    page,
                    _Paint(style.halo_color, stroke_extra),
                )
            )
        else:
            halo_elements.extend(
                _outline_stroke_elements(
                    item.shape, eff_halo_w, style.halo_color, page, stroke_extra
                )
            )
    if isinstance(item, PlacedStroke):
        color = (style.stroke if style and style.stroke else None) or options.color
        main_elements.extend(_stroke_elements(item, page, _Paint(color, stroke_extra)))
        return
    fill_color = (
        (style.fill if style and style.fill else None)
        or (style.stroke if style and style.stroke else None)
        or options.color
    )
    main_elements.extend(_shape_elements(item.shape, page, _Paint(fill_color, extra)))
    if style is not None and style.stroke and style.stroke != fill_color:
        outline_w = max(eff_halo_w * 0.45, 40_000.0)
        main_elements.extend(
            _outline_stroke_elements(
                item.shape, outline_w, style.stroke, page, stroke_extra
            )
        )


def _drawn_virtual_items(
    result: VirtualLayerResult,
    page: _Page,
    options: SvgWriterOptions,
) -> _Drawn:
    """Render a ``VirtualLayerResult`` in monochrome or shaded (fill + stroke +
    optional contrast halo + dash array) SVG mode, applying ``virtual_style_overrides``."""

    overrides = options.virtual_style_overrides
    if (result.color_mode != "shaded" or not result.styles) and not overrides:
        return _drawn_items(
            result.placed,
            result.layer,
            page,
            _FilmPaint(options.color, False, frozenset()),
            options.annotate,
        )

    drawn = _Drawn()
    halo_elements: list[str] = []
    main_elements: list[str] = []
    wildcard_override = overrides.get("*") if overrides else None
    use_base = result.color_mode == "shaded"
    for index, item in enumerate(result.placed):
        note = _left_out(index, item, result.layer, page)
        if note is not None:
            drawn.notes.append(note)
            continue
        base = result.styles.get(item.id) if use_base else None
        kind_override = overrides.get(item.kind) if overrides else None
        style = _merge_virtual_style(
            _merge_virtual_style(base, wildcard_override), kind_override
        )
        _append_virtual_item_elements(
            item, style, page, options, halo_elements, main_elements
        )
        drawn.boxes.append(_item_bounds(item))
        drawn.written += 1

    drawn.elements.extend(halo_elements)
    drawn.elements.extend(main_elements)
    return drawn


def _lower_virtual_layer(
    result: VirtualLayerResult,
    options: SvgWriterOptions,
    profile: PlacedProfile | None,
    clips: _Clips | None,
    origin: PlacedPoint,
) -> SvgLayerImage:
    page = _Page(options)
    drawn = _drawn_virtual_items(result, page, options)
    frame = options.frame_nm
    if frame is None:
        frame = _image_frame(
            options,
            _shape_bounds(profile.outer)
            if profile is not None
            else _union(drawn.boxes),
            origin,
        )
    elements = (
        drawn.elements
        if clips is None
        else clips.applied(drawn.elements, page, options, frame, "")
    )
    attributes = {
        "data-layer": result.layer.name,
        "data-role": result.layer.role,
        "data-side": result.layer.side,
        "data-polarity": "positive",
    }
    over = _over({}, page, options, frame, origin)
    text = _document(page, frame, attributes, elements, over)
    return SvgLayerImage(text, drawn.written, tuple(drawn.notes), result.diagnostics)


def _lower_items(
    items: Sequence[PlacedItem],
    layer: PlacedLayer,
    options: SvgWriterOptions = SvgWriterOptions(),
    profile: PlacedProfile | None = None,
    plane_copper: Sequence[PlacedItem] | None = None,
    clips: _Clips | None = None,
    origin: PlacedPoint = (0.0, 0.0),
) -> SvgLayerImage:
    """Lower one layer's items in order; an item that cannot be written costs
    only itself and is named by an ``svg_item_not_written`` error. A plane
    layer's negative film paints the profile masked by its cutouts, its areas
    and then its flashes (``plane_clear``), which paint the film back over
    the areas; its positive film paints ``plane_copper`` (the view's
    ``step.plane_copper`` on the layer) in place of its areas and flashes.
    ``clips`` (``write_svg``'s, from the view) applies the options' clips.
    The options' annotations are drawn over it: a copper layer's pad labels
    and the origin marker at ``origin`` (``write_svg``'s, the board's user
    origin)."""

    page = _Page(options)
    body = _layer_body(items, layer, options, page, profile, plane_copper)
    frame = options.frame_nm
    if frame is None:
        frame = _image_frame(
            options,
            _shape_bounds(profile.outer) if profile is not None else _union(body.boxes),
            origin,
        )
    elements = (
        body.elements
        if clips is None
        else clips.applied(body.elements, page, options, frame, "")
    )
    labels = _label_boxes(_pad_lands(items, layer))
    over = _over(labels, page, options, frame, origin)
    text = _document(page, frame, _layer_attributes(layer, body), elements, over)
    return SvgLayerImage(text, body.written, tuple(body.diagnostics))


@dataclass(frozen=True)
class _Body:
    """One layer's elements, how many items they hold, their notes, their
    boxes and the film's polarity."""

    elements: list[str]
    written: int
    diagnostics: list[FabWriterDiagnostic]
    boxes: list[Bounds]
    negative: bool


def _layer_body(
    items: Sequence[PlacedItem],
    layer: PlacedLayer,
    options: SvgWriterOptions,
    page: _Page,
    profile: PlacedProfile | None,
    plane_copper: Sequence[PlacedItem] | None,
) -> _Body:
    """A layer's elements in its own paint, a negative film cut from the
    profile (``_lower_items``)."""

    negative, diagnostics = _film_polarity(layer, options, profile)
    drawn_items = _film_items(items, layer, negative, plane_copper, diagnostics)
    film = _FilmPaint(
        "black" if negative else options.color,
        negative,
        _flash_indexes(drawn_items, layer) if negative else frozenset(),
    )
    drawn = _drawn_items(drawn_items, layer, page, film, options.annotate)
    diagnostics.extend(drawn.notes)
    elements = drawn.elements
    if negative and profile is not None:
        cutters = [
            element
            for cutout in profile.cutouts
            for element in _shape_elements(cutout, page, _Paint("black"))
        ]
        elements = _masked(
            [profile.outer],
            cutters + elements,
            _mask_id(layer.key or layer.name),
            page,
            options.color,
        )
    return _Body(elements, drawn.written, diagnostics, drawn.boxes, negative)


def _layer_attributes(layer: PlacedLayer, body: _Body) -> dict[str, str]:
    return {
        "data-layer": layer.name,
        "data-role": layer.role,
        "data-side": layer.side,
        "data-polarity": "negative" if body.negative else "positive",
    }


def _film_polarity(
    layer: PlacedLayer, options: SvgWriterOptions, profile: PlacedProfile | None
) -> tuple[bool, list[FabWriterDiagnostic]]:
    """Whether the layer is drawn as a negative film: a plane with a board
    profile, when the options ask for its negative film."""

    negative = layer.plane and options.plane_film == "negative"
    if not negative or profile is not None:
        return negative, []
    return False, [
        FabWriterDiagnostic(
            "warning",
            "svg_plane_without_profile",
            f"Plane layer {layer.name!r} has no board profile; written as a positive film.",
            -1,
        )
    ]


def _film_items(
    items: Sequence[PlacedItem],
    layer: PlacedLayer,
    negative: bool,
    plane_copper: Sequence[PlacedItem] | None,
    diagnostics: list[FabWriterDiagnostic],
) -> list[PlacedItem]:
    """The items a film paints: a plane's positive film its stated copper in
    place of its areas and flashes (none, with ``svg_plane_copper_not_stated``,
    where the view states none); any other film all of them."""

    if not layer.plane or negative:
        return list(items)
    film = (PLANE_REGION_KIND, PLANE_CLEAR_KIND)
    kept = [item for item in items if item.kind not in film]
    if plane_copper is not None:
        return [*kept, *plane_copper]
    if len(kept) < len(items):
        diagnostics.append(
            FabWriterDiagnostic(
                "warning",
                "svg_plane_copper_not_stated",
                f"Plane layer {layer.name!r} has no plane copper in the view; "
                "its positive film leaves its areas and flashes out.",
                -1,
            )
        )
    return kept


@dataclass
class _Drawn:
    """A layer's items as SVG elements: the painted ones, their boxes, how
    many were written and what was left out."""

    elements: list[str] = field(default_factory=list)
    boxes: list[Bounds] = field(default_factory=list)
    written: int = 0
    notes: list[FabWriterDiagnostic] = field(default_factory=list)


def _drawn_items(
    items: Sequence[PlacedItem],
    layer: PlacedLayer,
    page: _Page,
    film: _FilmPaint,
    annotate: bool,
) -> _Drawn:
    drawn = _Drawn()
    for index in film.order(len(items)):
        item = items[index]
        note = _left_out(index, item, layer, page)
        if note is not None:
            drawn.notes.append(note)
            continue
        extra = _annotation(item) if annotate else ""
        drawn.elements.extend(
            _item_elements(item, page, _Paint(film.color(index), extra))
        )
        drawn.boxes.append(_item_bounds(item))
        drawn.written += 1
    return drawn


@dataclass(frozen=True)
class _FilmPaint:
    """How a layer's items are painted: ``paint`` for most, and a negative
    plane film's flashes (``flashes``, by item index) last, white on its
    mask."""

    paint: str
    negative: bool
    flashes: frozenset[int]

    def order(self, count: int) -> list[int]:
        rest = [index for index in range(count) if index not in self.flashes]
        return rest + sorted(self.flashes)

    def color(self, index: int) -> str:
        return "white" if index in self.flashes else self.paint


def _flash_indexes(items: Sequence[PlacedItem], layer: PlacedLayer) -> frozenset[int]:
    if not layer.plane:
        return frozenset()
    return frozenset(
        index for index, item in enumerate(items) if item.kind == PLANE_CLEAR_KIND
    )


def _left_out(
    index: int, item: PlacedItem, layer: PlacedLayer, page: _Page
) -> FabWriterDiagnostic | None:
    """The note for an item the film leaves out: a number that is not
    finite, a dot, or a butt- or square-capped stroke."""

    if not all(math.isfinite(value) for value in _item_numbers(item)):
        return FabWriterDiagnostic(
            "error",
            "svg_item_not_written",
            f"{item.kind} {item.id or index} on {layer.name!r} is not written: "
            "it has a number that is not finite.",
            index,
            item.id,
            item.source,
        )
    if isinstance(item, PlacedStroke) and stroke_dot(item) is not None:
        return FabWriterDiagnostic(
            "warning",
            "stroke_dot_not_stated",
            f"{item.kind} {item.id or index} on {layer.name!r} is not "
            "written: a dot is drawn only as the disk the Fab view states for "
            "it.",
            index,
            item.id,
            item.source,
        )
    if isinstance(item, PlacedStroke) and covered_shapes(item) is not None:
        return FabWriterDiagnostic(
            "warning",
            "stroke_cap_not_stated",
            f"{item.kind} {item.id or index} on {layer.name!r} is not "
            f"written: a {item.cap}-capped stroke is drawn only as the areas "
            "the Fab view states for it.",
            index,
            item.id,
            item.source,
        )
    return None


def write_svg_profile(
    view: FabView, options: SvgWriterOptions = SvgWriterOptions()
) -> SvgLayerImage:
    """The board profile film of a Fab view's profile (or of a view read
    back from its dump): the outer outline painted, masked by its cutouts;
    an empty film when there is no profile. The origin marker sits at the
    board's user origin. Rust's ``svg::write_svg_profile`` is its twin."""

    profile = board_profile(view)
    origin = _marker_origin(view, options)
    page = _Page(options)
    elements: list[str] = []
    box = (0.0, 0.0, 0.0, 0.0)
    if profile is not None:
        cutters = [
            element
            for cutout in profile.cutouts
            for element in _shape_elements(cutout, page, _Paint("black"))
        ]
        elements = _masked([profile.outer], cutters, "fab-profile", page, options.color)
        box = _shape_bounds(profile.outer)
    frame = options.frame_nm or _image_frame(options, box, origin)
    attributes = {
        "data-layer": "Profile",
        "data-role": "profile",
        "data-polarity": "positive",
    }
    over = _over({}, page, options, frame, origin)
    return SvgLayerImage(
        _document(page, frame, attributes, elements, over),
        0 if profile is None else 1,
    )


def _placed_hole(hole: FabHole) -> PlacedShape:
    """A hole's drilled outline, placed on the board."""

    return shape_from_geometry(
        hole.shape,
        GeomAffine2D.identity() if hole.placement is UNSET else hole.placement,
    )


def _hole_shapes(view: FabView) -> list[PlacedShape]:
    """Each hole's drilled outline, placed on the board."""

    return [_placed_hole(hole) for hole in view.holes()]


def svg_profile_elements(
    view: FabView,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    cutout_color: str | None = None,
    mask_id: str = "fab-profile",
) -> list[str]:
    """The board's material on the options' page, for a page that composes
    its own document: its outer outline painted ``options.color``, then each
    cutout painted ``cutout_color`` (inside a luminance mask, black cuts
    it), or, with no ``cutout_color``, the outline masked by its cutouts
    (``mask_id``), as ``write_svg_profile`` draws it. None without a
    profile. Arcs are written in quarter turns."""

    profile = board_profile(view)
    if profile is None:
        return []
    page = _Page(options)
    if cutout_color is not None:
        return [
            *_shape_elements(profile.outer, page, _Paint(options.color)),
            *(
                element
                for cutout in profile.cutouts
                for element in _shape_elements(cutout, page, _Paint(cutout_color))
            ),
        ]
    cutters = [
        element
        for cutout in profile.cutouts
        for element in _shape_elements(cutout, page, _Paint("black"))
    ]
    return _masked([profile.outer], cutters, mask_id, page, options.color)


def svg_profile_paths(
    view: FabView, options: SvgWriterOptions = SvgWriterOptions()
) -> tuple[str, tuple[str, ...]] | None:
    """The path data of the board's outer outline and of each cutout on the
    options' page, arcs in quarter turns; None without a profile."""

    profile = board_profile(view)
    if profile is None:
        return None
    page = _Page(options)
    return (
        _shape_path(profile.outer, page),
        tuple(_shape_path(cutout, page) for cutout in profile.cutouts),
    )


def _shape_path(shape: PlacedShape, page: _Page) -> str:
    """One closed shape's path data, an outline's holes with it (a disk as
    its circle), as ``_shape_elements`` writes it."""

    if isinstance(shape, PlacedDisk):
        return _ring_data(_circle_ring(shape.center, shape.radius), page)
    if isinstance(shape, PlacedCapsule):
        return _ring_data(_capsule_ring(shape), page)
    if isinstance(shape, PlacedRect):
        return _ring_data(shape.corners, page)
    return " ".join(_ring_data(ring, page) for ring in (shape.pieces, *shape.holes))


def svg_virtual_layer_elements(
    view: FabView,
    layer_key: str,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    diagnostics: list[FabDiagnostic] | None = None,
) -> list[str]:
    """One virtual layer key's SVG elements on the options' page (shaded or
    monochrome according to ``options.virtual_options``), for a page that
    composes its own document."""

    from altium_monkey.fab.virtual import build_virtual_layer

    result = build_virtual_layer(view, layer_key, options.virtual_options)
    if diagnostics is not None:
        diagnostics.extend(result.diagnostics)
    return _drawn_virtual_items(result, _Page(options), options).elements


def svg_layer_elements(
    view: FabView,
    layer_key: str,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    select: Callable[[PlacedItem], bool] | None = None,
) -> list[str]:
    """One layer key's items on the options' page, painted ``options.color``,
    those ``select`` keeps, for a page that composes its own document; an
    item it cannot place is left out, as ``write_svg`` leaves it out."""

    return [
        element
        for item in layer_items(view, layer_key, {}).items
        if select is None or select(item)
        for element in _placed_item_elements(item, options)
    ]


def svg_view_item_elements(
    view: FabView,
    layer_key: str,
    item: ViewItem,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    color: str | None = None,
    attributes: str = "",
) -> list[str]:
    """One item of a layer key's answer (``FabView.layer``) placed and drawn
    on the options' page, painted ``color`` (``options.color`` by default),
    each element carrying ``attributes``, for a page that composes its own
    document; none where the writers cannot place it or a number is not
    finite (``write_svg`` names such an item)."""

    try:
        placed = placed_view_item(view, layer_key, item)
    except PlacedShapeError:
        return []
    return _placed_item_elements(placed, options, color=color, attributes=attributes)


def svg_hole_elements(
    view: FabView,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    select: Callable[[FabHole], bool] | None = None,
) -> list[str]:
    """The drilled outlines of the view's holes that ``select`` keeps, on the
    options' page, painted ``options.color``."""

    page = _Page(options)
    paint = _Paint(options.color)
    return [
        element
        for hole in view.holes()
        if select is None or select(hole)
        for element in _shape_elements(_placed_hole(hole), page, paint)
    ]


def svg_hole_paths(
    view: FabView,
    options: SvgWriterOptions = SvgWriterOptions(),
    *,
    select: Callable[[FabHole], bool] | None = None,
) -> list[tuple[FabHole, str]]:
    """Each of the view's holes that ``select`` keeps with its drilled
    outline's path data on the options' page (a disk as its circle, arcs in
    quarter turns), in ``holes()``' order, for a page that names and paints
    each hole itself."""

    page = _Page(options)
    return [
        (hole, _shape_path(_placed_hole(hole), page))
        for hole in view.holes()
        if select is None or select(hole)
    ]


def write_svg_holes(
    view: FabView, options: SvgWriterOptions = SvgWriterOptions()
) -> SvgLayerImage:
    """The drilled holes of a Fab view (``FabView.holes``), each its drilled
    outline painted. Rust's ``svg::write_svg_holes`` is its twin."""

    page = _Page(options)
    shapes = _hole_shapes(view)
    paint = _Paint(options.color)
    elements = [e for shape in shapes for e in _shape_elements(shape, page, paint)]
    profile = board_profile(view)
    origin = _marker_origin(view, options)
    frame = options.frame_nm
    if frame is None:
        frame = _image_frame(
            options,
            _shape_bounds(profile.outer)
            if profile is not None
            else _union([_shape_bounds(shape) for shape in shapes]),
            origin,
        )
    attributes = {
        "data-layer": "Holes",
        "data-role": "holes",
        "data-polarity": "positive",
    }
    over = _over({}, page, options, frame, origin)
    return SvgLayerImage(
        _document(page, frame, attributes, elements, over), len(shapes)
    )


def write_svg_board(
    view: FabView,
    layers: Sequence[tuple[str, str]],
    options: SvgWriterOptions = SvgWriterOptions(),
    holes: str | None = "white",
) -> SvgLayerImage:
    """One document of a Fab view's layers, each ``(key, colour)`` a group in
    the order given (``DRILLS`` the holes, in its colour), a conductor plane
    as its positive copper and a mask cover (``TOPSOLDERCOVER``,
    ``BOTTOMSOLDERCOVER``) keeping its negative luminance mask over the board
    profile; then the holes in the ``holes`` paint (None: left out), as
    knock-outs; then the options' annotations, each pad labelled once from
    the last copper key drawn that has its lands. Without a profile the image
    is framed by what it draws. Rust's ``svg::write_svg_board`` is its
    twin."""

    page = _Page(options)
    profile = board_profile(view)
    frame = options.frame_nm
    if frame is None and profile is not None:
        frame = _shape_bounds(profile.outer)
    board = _Board(view, page, options, profile, frame)
    for key, colour in layers:
        board.add(key, colour)
    if holes is not None:
        board.add_holes(holes)
    origin = _marker_origin(view, options)
    shown = options.frame_nm or _image_frame(
        options, frame or _union(board.boxes), origin
    )
    over = _over(board.labels, page, options, shown, origin)
    text = _document(page, shown, {"data-layer": "Board"}, board.groups, over)
    return SvgLayerImage(
        text,
        board.written,
        tuple(board.diagnostics),
        board.virtual_diagnostics.to_tuple(),
    )


@dataclass
class _Board:
    """``write_svg_board``'s document as its groups are added."""

    view: FabView
    page: _Page
    options: SvgWriterOptions
    profile: PlacedProfile | None
    frame: Bounds | None
    groups: list[str] = field(default_factory=list)
    boxes: list[Bounds] = field(default_factory=list)
    written: int = 0
    diagnostics: list[FabWriterDiagnostic] = field(default_factory=list)
    virtual_diagnostics: VirtualDiagnosticCollector = field(
        default_factory=VirtualDiagnosticCollector
    )
    labels: dict[_PadKey, tuple[str, Bounds]] = field(default_factory=dict)

    def add_holes(self, colour: str) -> None:
        """The holes' group in ``colour``; their boxes join the image's."""

        shapes = _hole_shapes(self.view)
        self.groups.extend(_holes_group(shapes, self.page, colour))
        self.boxes.extend(_shape_bounds(shape) for shape in shapes)

    def add(self, key: str, colour: str) -> None:
        """One key's group in its colour, under the options' clips; the
        holes for ``DRILLS``. A copper key's pad labels replace those of a
        key drawn before it."""

        view, page, options = self.view, self.page, self.options
        if key == HOLES_KEY:
            self.add_holes(colour)
            return
        from altium_monkey.fab.virtual import build_virtual_layer, is_virtual_layer_key

        if is_virtual_layer_key(key):
            result = build_virtual_layer(view, key, options.virtual_options)
            drawn = _drawn_virtual_items(result, page, replace(options, color=colour))
            attributes = {
                "data-layer": result.layer.name,
                "data-role": result.layer.role,
                "data-side": result.layer.side,
                "data-polarity": "positive",
            }
            stated = "".join(
                f' {name}="{_escape(value)}"' for name, value in attributes.items()
            )
            elements = drawn.elements
            if (
                options.clip_holes or options.clip_to_outline
            ) and self.frame is not None:
                elements = _Clips(view, key).applied(
                    elements, page, options, self.frame, key
                )
            self.groups.extend(
                [f'<g data-key="{_escape(result.key)}"{stated}>', *elements, "</g>"]
            )
            self.boxes.extend(drawn.boxes)
            self.written += drawn.written
            self.diagnostics.extend(drawn.notes)
            self.virtual_diagnostics.extend(result.diagnostics)
            return
        layer = layer_items(view, key, {})
        drawn = _label_boxes(_pad_lands(layer.items, layer.layer))
        if drawn:
            kept = {
                pad: label for pad, label in self.labels.items() if pad not in drawn
            }
            self.labels = {**kept, **drawn}
        # Conductor planes lower as positive copper in composite board views;
        # mask-cover films (TOPSOLDERCOVER / BOTTOMSOLDERCOVER) keep their
        # negative luminance mask over the board profile.
        plane_film: PlaneFilm = (
            "positive" if layer.layer.role == "conductor" else options.plane_film
        )
        body = _layer_body(
            layer.items,
            layer.layer,
            replace(options, color=colour, plane_film=plane_film),
            page,
            self.profile,
            _plane_copper(view, key, layer) if layer.layer.plane else None,
        )
        attributes = _layer_attributes(layer.layer, body)
        stated = "".join(
            f' {name}="{_escape(value)}"' for name, value in attributes.items()
        )
        elements = body.elements
        if (options.clip_holes or options.clip_to_outline) and self.frame is not None:
            elements = _Clips(view, key).applied(
                elements, page, options, self.frame, key
            )
        self.groups.extend(
            [f'<g data-key="{_escape(key)}"{stated}>', *elements, "</g>"]
        )
        self.boxes.extend(body.boxes)
        self.written += body.written
        self.diagnostics.extend(_not_placed(layer.not_placed))
        self.diagnostics.extend(body.diagnostics)


# The holes' entry in ``write_svg_board``'s layers (``FabSvgOptions.layers``).
HOLES_KEY = "DRILLS"


def _holes_group(shapes: Sequence[PlacedShape], page: _Page, paint: str) -> list[str]:
    """The holes' drilled outlines, painted ``paint``, as one group."""

    fill = _Paint(paint)
    return [
        '<g data-layer="Holes" data-role="holes">',
        *(e for shape in shapes for e in _shape_elements(shape, page, fill)),
        "</g>",
    ]


def svg_frame(
    view: FabView, keys: Sequence[str], options: SvgWriterOptions = SvgWriterOptions()
) -> Bounds:
    """The frame the images of ``keys`` (``DRILLS`` the holes) share, so they
    overlay: the profile's box; without a profile, the box of everything they
    draw; the origin marker's box joined where the options ask for it."""

    profile = board_profile(view)
    origin = _marker_origin(view, options)
    if profile is not None:
        return _image_frame(options, _shape_bounds(profile.outer), origin)
    page = _Page(options)
    boxes: list[Bounds] = []
    for key in keys:
        if key == HOLES_KEY:
            boxes.extend(_shape_bounds(shape) for shape in _hole_shapes(view))
            continue
        from altium_monkey.fab.virtual import build_virtual_layer, is_virtual_layer_key

        if is_virtual_layer_key(key):
            result = build_virtual_layer(view, key, options.virtual_options)
            boxes.extend(
                _item_bounds(item)
                for index, item in enumerate(result.placed)
                if _left_out(index, item, result.layer, page) is None
            )
            continue
        layer = layer_items(view, key, {})
        boxes.extend(
            _item_bounds(item)
            for index, item in enumerate(layer.items)
            if _left_out(index, item, layer.layer, page) is None
        )
    return _image_frame(options, _union(boxes), origin)


# Annotations ---------------------------------------------------------------------

# The origin marker: a circle of 0.6 mm about the user origin and a cross of
# 0.81 mm arms, stroked 0.08 mm wide with round caps.
_MARKER_RADIUS_NM = 600_000.0
_MARKER_ARM_NM = 810_000.0
_MARKER_STROKE_NM = 80_000.0
_MARKER_PAINT = "#00AEEF"
_LABEL_PAINT = "#111111"
# A pad label's room is its lands' box less a tenth each side; its size is at
# most 0.72 of the room's height, each glyph 0.62 of the size wide.
_LABEL_ROOM = 0.8
_LABEL_HEIGHT = 0.72
_LABEL_GLYPH = 0.62

# A pad's lands on one key: its record and copy.
type _PadKey = tuple[str, str | None]


def _marked(options: SvgWriterOptions) -> bool:
    """Whether the options ask for the origin marker."""

    return any(isinstance(a, FabSvgOriginMarker) for a in options.annotations)


def _marker_origin(view: FabView, options: SvgWriterOptions) -> PlacedPoint:
    """Where the origin marker sits: the board's user origin
    (``board().origin``), read only where the options ask for it."""

    if not _marked(options):
        return (0.0, 0.0)
    origin = view.board().origin
    return (float(origin.x), float(origin.y))


def _image_frame(
    options: SvgWriterOptions, frame: Bounds, origin: PlacedPoint
) -> Bounds:
    """``frame`` with the box of the origin marker at ``origin`` joined
    where the options ask for the marker."""

    if not _marked(options):
        return frame
    reach = _MARKER_ARM_NM + _MARKER_STROKE_NM / 2.0
    x, y = origin
    return _union([frame, (x - reach, y - reach, x + reach, y + reach)])


def _pad_lands(items: Sequence[PlacedItem], layer: PlacedLayer) -> list[PlacedLand]:
    """A copper layer's lands that name their pad's designator."""

    if layer.role != "conductor" or layer.plane:
        return []
    return [
        item
        for item in items
        if isinstance(item, PlacedLand) and item.pin is not None and item.pin.strip()
    ]


def _label_boxes(lands: Sequence[PlacedLand]) -> dict[_PadKey, tuple[str, Bounds]]:
    """Each pad's designator and the box of its lands, in the lands' order."""

    found: dict[_PadKey, tuple[str, list[Bounds]]] = {}
    for index, land in enumerate(lands):
        key = (land.id or f"land {index}", land.copy)
        pin = (land.pin or "").strip()
        found.setdefault(key, (pin, []))[1].append(_shape_bounds(land.shape))
    return {key: (pin, _union(boxes)) for key, (pin, boxes) in found.items()}


def _over(
    labels: dict[_PadKey, tuple[str, Bounds]],
    page: _Page,
    options: SvgWriterOptions,
    frame: Bounds,
    origin: PlacedPoint,
) -> list[str]:
    """The options' annotations, in their order, placed in ``frame``, the
    origin marker at ``origin``."""

    elements: list[str] = []
    for annotation in options.annotations:
        if isinstance(annotation, FabSvgPadLabels):
            elements.extend(_pad_labels(labels, page, options.annotate, frame))
        else:
            elements.extend(_origin_marker(page, frame, origin))
    return elements


def _shown(point: PlacedPoint, page: _Page, frame: Bounds) -> PlacedPoint:
    """Where a board point shows in the image: across the frame's centre
    when it is mirrored."""

    if not page.mirror:
        return point
    return (frame[0] + frame[2] - point[0], point[1])


def _label_size(label: str, box: Bounds) -> float | None:
    """A label's size fitted inside ``box``; None where the box has no room."""

    width = (box[2] - box[0]) * _LABEL_ROOM
    height = (box[3] - box[1]) * _LABEL_ROOM
    if width <= 0.0 or height <= 0.0:
        return None
    return min(width / max(len(label) * _LABEL_GLYPH, 1.0), height * _LABEL_HEIGHT)


def _pad_labels(
    labels: dict[_PadKey, tuple[str, Bounds]],
    page: _Page,
    annotate: bool,
    frame: Bounds,
) -> list[str]:
    """Each pad's designator centred on its lands, fitted inside their box."""

    texts: list[str] = []
    for (record, _copy), (pin, box) in labels.items():
        size = _label_size(pin, box)
        if size is None:
            continue
        centre = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
        x, y = page.point(_shown(centre, page, frame)).split(" ")
        named = (
            f' data-kind="pad_label" data-id="{_escape(record)}"' if annotate else ""
        )
        texts.append(
            f'<text x="{x}" y="{y}" font-size="{page.length(size)}"{named}>'
            f"{_escape(pin)}</text>"
        )
    if not texts:
        return []
    return [
        f'<g data-annotation="pad_labels" fill="{_LABEL_PAINT}" stroke="none" '
        'font-family="monospace" text-anchor="middle" dominant-baseline="central">',
        *texts,
        "</g>",
    ]


def _origin_marker(page: _Page, frame: Bounds, origin: PlacedPoint) -> list[str]:
    """A circle and cross stroked about ``origin``, the board's user
    origin."""

    x, y = _shown(origin, page, frame)
    arm = _MARKER_ARM_NM
    cx, cy = page.point((x, y)).split(" ")
    cross = (
        f"M {page.point((x - arm, y))} L {page.point((x + arm, y))} "
        f"M {page.point((x, y - arm))} L {page.point((x, y + arm))}"
    )
    return [
        f'<g data-annotation="origin_marker" fill="none" stroke="{_MARKER_PAINT}" '
        f'stroke-width="{page.length(_MARKER_STROKE_NM)}" stroke-linecap="round">',
        f'<circle cx="{cx}" cy="{cy}" r="{page.length(_MARKER_RADIUS_NM)}"/>',
        f'<path d="{cross}"/>',
        "</g>",
    ]


class _Clips:
    """One key's clips from its view: the holes its drill pairs span and the
    board's outline less its cutouts."""

    def __init__(self, view: FabView, key: str) -> None:
        self.view = view
        self.key = key

    def applied(
        self,
        elements: list[str],
        page: _Page,
        options: SvgWriterOptions,
        frame: Bounds,
        prefix: str,
    ) -> list[str]:
        """The elements with the holes knocked out (``clip_holes``), then
        clipped to the board (``clip_to_outline``)."""

        name = _mask_id(f"{prefix}{self.key}")
        if options.clip_holes:
            holes = _spanned_holes(self.view, self.key)
            if holes:
                elements = _knocked_out(elements, holes, page, frame, f"{name}-holes")
        if options.clip_to_outline:
            elements = _clipped_to_board(self.view, elements, page, f"{name}-board")
        return elements


def _copper_index(rows: Sequence[FabLayer], key: str) -> int | None:
    """A copper key's index in the stack: its own, or its base's (a plane's
    ``PLANE<n>COPPER``); None for any other key."""

    by_key = {row.key: row for row in rows}
    row = by_key.get(key)
    if row is None:
        return None
    if isinstance(row.copper_index, int):
        return row.copper_index
    base = by_key.get(row.base) if isinstance(row.base, str) else None
    return (
        base.copper_index
        if base is not None and isinstance(base.copper_index, int)
        else None
    )


def _spanned_holes(view: FabView, key: str) -> list[PlacedShape]:
    """The placed holes whose drill pairs span the copper key ``key``."""

    rows = view.layers()
    at = _copper_index(rows, key)
    if at is None:
        return []
    spans = _pair_spans(view, rows)
    return [
        _placed_hole(hole)
        for hole in view.holes()
        if (span := spans.get(hole.drill_pair)) is not None and span[0] <= at <= span[1]
    ]


def _pair_spans(view: FabView, rows: Sequence[FabLayer]) -> dict[int, tuple[int, int]]:
    """Each drill pair's span as the copper indexes of its end keys."""

    index = {
        row.key: row.copper_index for row in rows if isinstance(row.copper_index, int)
    }
    spans: dict[int, tuple[int, int]] = {}
    for pair in view.drill_pairs():
        ends = [index.get(end) for end in pair.span_keys]
        if all(isinstance(end, int) for end in ends):
            low, high = sorted(int(end) for end in ends if end is not None)
            spans[pair.id] = (low, high)
    return spans


def _knocked_out(
    elements: list[str],
    holes: Sequence[PlacedShape],
    page: _Page,
    frame: Bounds,
    mask_id: str,
) -> list[str]:
    """The elements under a luminance mask: white over the frame, the holes
    black."""

    x0, y0, x1, y1 = frame
    corner = page.point((x0, y1)).split(" ")
    mw, mh = page.length(x1 - x0), page.length(y1 - y0)
    white = f'<rect x="{corner[0]}" y="{corner[1]}" width="{mw}" height="{mh}" fill="white"/>'
    black = _Paint("black")
    return [
        f'<mask id="{mask_id}" maskUnits="userSpaceOnUse" x="{corner[0]}" y="{corner[1]}" width="{mw}" height="{mh}">',
        white,
        *(e for hole in holes for e in _shape_elements(hole, page, black)),
        "</mask>",
        f'<g mask="url(#{mask_id})">',
        *elements,
        "</g>",
    ]


def _clipped_to_board(
    view: FabView, elements: list[str], page: _Page, clip_id: str
) -> list[str]:
    """The elements masked to the profile's outline less its cutouts; as
    they are without a profile. Each cutout is painted out on its own, so
    cutouts that coincide, overlap or cross the outline cut their union (an
    even-odd clip of them all would put the board back where two overlap)."""

    profile = board_profile(view)
    if profile is None:
        return elements
    bx0, by0, bx1, by1 = _shape_bounds(profile.outer)
    corner = page.point((bx0, by1)).split(" ")
    mw, mh = page.length(bx1 - bx0), page.length(by1 - by0)
    white, black = _Paint("white"), _Paint("black")
    return [
        f'<mask id="{clip_id}" maskUnits="userSpaceOnUse" x="{corner[0]}" y="{corner[1]}" width="{mw}" height="{mh}">',
        *_shape_elements(profile.outer, page, white),
        *(
            e
            for cutout in profile.cutouts
            for e in _shape_elements(cutout, page, black)
        ),
        "</mask>",
        f'<g mask="url(#{clip_id})">',
        *elements,
        "</g>",
    ]


def _plane_copper(
    view: FabView, key: str, layer: LayerItems
) -> Sequence[PlacedItem] | None:
    """A plane's positive copper (its ``PLANE<n>COPPER`` key's items)."""

    copper = f"{key}COPPER"
    if layer.layer.role != "conductor" or not any(
        row.key == copper for row in view.layers()
    ):
        return None
    return layer_items(view, copper, {}).items


def _not_placed(not_placed: Sequence[tuple[str, str]]) -> list[FabWriterDiagnostic]:
    return [
        FabWriterDiagnostic(
            "error",
            "svg_item_not_written",
            f"{named} is not written: {why}",
            -1,
            named,
            None,
        )
        for named, why in not_placed
    ]


__all__ = (
    "PlaneFilm",
    "SvgLayerImage",
    "SvgWriterOptions",
    "svg_hole_elements",
    "svg_hole_paths",
    "svg_item_writable",
    "svg_frame",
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
