"""Material surface overlays: outer copper, solder-mask film, substrate, bend lines.

Board material, mask openings and bores come from the public Fab view. Board
regions and their resolved stack only choose which outer copper layer and
which colour each region shows; the Fab profile always gives the exact edge.
Silkscreen surface options (clipping and contrasting ``auto`` ink) live here
too, because they read the same region and film answers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import html
import math
from typing import TYPE_CHECKING, Literal, cast

from msgspec import UnsetType

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab.svg import (
    svg_hole_elements,
    svg_layer_elements,
    svg_profile_elements,
)

from .altium_cruncher_pcb_svg_bend_lines import (
    BendLineSource,
    BendLinesRenderer,
    bend_line_view_bounds,
)
from .contracts.generated import pcb_svg_report as wire
from .pcb_board_surface_appearance import (
    BoardRegionAppearance,
    BoardSurfaceAppearance,
    BoardSurfaceKind,
)
from .pcb_svg_engine import Fragment, OverlayProvider, OverlayRequest, OverlayResult
from .pcb_svg_fab import physical_artwork_results
from .pcb_svg_helpers import fab_page, safe_svg_id

if TYPE_CHECKING:
    from .pcb_svg_frame import SvgFrame
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabHole

    from .pcb_board_region_envelope_index import BoardRegionEnvelope
    from .pcb_svg_engine import BoardSvgSession
    from .pcb_svg_render_job import PcbSvgRenderJob

type Side = Literal["top", "bottom"]
type Styles = dict[str, dict[str, object]]
type ClipMode = Literal["none", "board", "film"]

DEFAULT_SOLDERMASK_FILM_COLOR = "#176B3A"
DEFAULT_COVERLAY_FILM_COLOR = "#D18B28"
DEFAULT_SUBSTRATE_COLOR = "#B6A26B"
DEFAULT_FLEX_SUBSTRATE_COLOR = "#D18B28"

_WHITE = "#FFFFFF"
_BLACK = "#000000"
_SIDES: tuple[Side, Side] = ("top", "bottom")
_COPPER: dict[Side, PcbLayer] = {"top": PcbLayer.TOP, "bottom": PcbLayer.BOTTOM}
_OVERLAY: dict[Side, PcbLayer] = {
    "top": PcbLayer.TOP_OVERLAY,
    "bottom": PcbLayer.BOTTOM_OVERLAY,
}
# Release synthetic layer ids, kept for editors that key layers by id.
_LAYER_IDS = {
    "SOLDERMASK_FILM_TOP": 9010,
    "SOLDERMASK_FILM_BOTTOM": 9011,
    "BOARD_SUBSTRATE": 9014,
    "SURFACE_COPPER_TOP": 9016,
    "SURFACE_COPPER_BOTTOM": 9017,
}
# Tokens that put a view on one board side, for the bores the substrate opens.
_SIDE_TOKENS: dict[Side, frozenset[str]] = {
    "top": frozenset({"TOP", "SURFACE_COPPER_TOP", "SOLDERMASK_FILM_TOP"}),
    "bottom": frozenset({"BOTTOM", "SURFACE_COPPER_BOTTOM", "SOLDERMASK_FILM_BOTTOM"}),
}
_SILK_STYLES = (
    "silkscreen_component_graphics",
    "silkscreen_designators",
    "silkscreen_board_graphics",
)
# A plugged bore is not open space, although its drill may still be drawn:
# the plugged vias as the view states them (IPC-4761 types 3 and 4).
_PLUGGED_VIA_TYPES = frozenset({"type_3a", "type_3b", "type_4a", "type_4b"})
_OUTER_KEYS: dict[Side, str] = {"top": "TOP", "bottom": "BOTTOM"}


def surface_overlays(job: PcbSvgRenderJob) -> dict[str, OverlayProvider]:
    """Return the material providers of one render job."""
    return SurfaceOverlays(job).providers()


@dataclass(frozen=True, slots=True)
class _Paint:
    """One colour over the masked material; no path paints the whole canvas."""

    color: str
    path: str | None = None
    attributes: str = ""


@dataclass(frozen=True, slots=True)
class _CopperGroup:
    """Regions that show the same outer copper layer of one stack context."""

    ref: PcbLayerRef
    layer_key: str = ""
    stack_ref: str | None = None
    regions: tuple[BoardRegionEnvelope, ...] = ()


@dataclass(frozen=True, slots=True)
class SurfaceOverlays:
    """Material providers bound to the job that owns the board region indexes."""

    job: PcbSvgRenderJob

    def providers(self) -> dict[str, OverlayProvider]:
        draw: dict[str, OverlayProvider] = {
            "SURFACE_COPPER_TOP": self.surface_copper,
            "SURFACE_COPPER_BOTTOM": self.surface_copper,
            "SOLDERMASK_FILM_TOP": self.soldermask_film,
            "SOLDERMASK_FILM_BOTTOM": self.soldermask_film,
            "BOARD_SUBSTRATE": self.substrate,
            "BEND_LINES": self.bend_lines,
            "TOPOVERLAY": self.silkscreen,
            "BOTTOMOVERLAY": self.silkscreen,
        }
        return {token: _guarded(provider) for token, provider in draw.items()}

    # Providers ----------------------------------------------------------------

    def surface_copper(self, request: OverlayRequest) -> OverlayResult:
        """Nominal outer copper, or each region's outer layer clipped to it."""
        side = _side(request.token)
        # One physical stack shows the same outer copper in every region, so
        # rigid boards skip the region appearance index entirely.
        regions = self._regions(request) if request.session.substack_count() > 1 else ()
        groups = _copper_groups(regions, side)
        origin = (
            "synthetic-region-surface-copper"
            if any(group.regions for group in groups)
            else "synthetic-nominal-surface-copper"
        )
        lines = [_layer_group(request, origin)]
        for index, group in enumerate(groups):
            lines.extend(_copper_group_lines(request, group, index))
        lines.append("</g>")
        return OverlayResult(("\n".join(lines),))

    def soldermask_film(self, request: OverlayRequest) -> OverlayResult:
        """Region-local film over the board, with openings and open bores cut."""
        style = request.styles.get("soldermask_film", {})
        if not style.get("enabled", True):
            return OverlayResult()
        opacity = _unit_float(style, "opacity", "soldermask_film")
        side = _side(request.token)
        paints = _film_paints(
            request.context,
            _SavedColours(request.session),
            side,
            style,
            self._regions(request),
        )
        if not paints:
            return OverlayResult()
        mask_id = f"soldermask-film-openings-{side}"
        lines = [
            _layer_group(request, "synthetic-soldermask-film"),
            self._film_mask(request, side, mask_id),
            *_paint_lines(request.context, paints, mask_id, opacity),
            "</g>",
        ]
        return OverlayResult(("\n".join(lines),))

    def substrate(self, request: OverlayRequest) -> OverlayResult:
        """Bare board material in its region colours, with open bores cut."""
        style = request.styles.get("board_substrate", {})
        if not style.get("enabled", True):
            return OverlayResult()
        paints = _substrate_paints(
            request.context,
            _SavedColours(request.session),
            style,
            self._regions(request),
        )
        mask_id = "board-substrate-openings"
        sides = _view_sides(request.request.layers)
        lines = [
            _layer_group(request, "synthetic-board-substrate"),
            _material_mask(request, sides, mask_id),
            *_paint_lines(request.context, paints, mask_id, 1.0),
            "</g>",
        ]
        return OverlayResult(("\n".join(lines),))

    def bend_lines(self, request: OverlayRequest) -> OverlayResult:
        """Flat bend annotations from the board's Fab view: each region's
        bends as ``regions()`` states them (the view leaves out a line that
        misses an endpoint)."""
        style = request.styles.get("bend_lines", {})
        source = BendLineSource.from_view(request.session.query_view)
        lines = BendLinesRenderer().render(request.context, source, style)
        bounds = bend_line_view_bounds(
            request.context,
            source,
            style,
            requested=bool(lines),
            mirror=request.context.options.mirror,
        )
        return OverlayResult(
            ("\n".join(lines),) if lines else (),
            bounds_mm=bounds[0] if bounds else None,
        )

    def silkscreen(self, request: OverlayRequest) -> OverlayResult:
        """Physical silkscreen with contrasting auto ink and surface clipping."""
        side = _side(request.token)
        styles = self._silkscreen_styles(request, side)
        mode, diagnostics = _clip_mode(request.styles)
        results: Sequence[Fragment] = physical_artwork_results(
            request.session.view_artwork(),
            request.context,
            _layer_ref(request, _OVERLAY[side]),
            styles,
            namespace=f"{safe_svg_id(request.request.name)}.{safe_svg_id(request.token)}",
            record_filtered_empty=True,
        )
        if mode == "none":
            return OverlayResult(tuple(results), diagnostics)
        mask_id = f"silkscreen-surface-{mode}-{side}"
        mask = (
            self._film_mask(request, side, mask_id)
            if mode == "film"
            else _material_mask(request, (side,), mask_id)
        )
        metadata = (
            f' data-feature="silkscreen-surface-clip" data-clip-mode="{mode}"'
            f' data-side="{side}"'
            if request.context.options.metadata
            else ""
        )
        return OverlayResult(
            (mask, f'<g mask="url(#{mask_id})"{metadata}>', *results, "</g>"),
            diagnostics,
        )

    # Shared answers -----------------------------------------------------------

    def _regions(self, request: OverlayRequest) -> tuple[BoardRegionAppearance, ...]:
        """Valid region appearances; any invalid region falls back to nominal."""
        index = self.job.board_surface_appearances(
            request.session.document, request.session.query_view
        )
        return () if index.invalid_regions else index.regions

    def _film_mask(self, request: OverlayRequest, side: Side, mask_id: str) -> str:
        """Board material less mask openings, open bores and uncoated regions:
        the view's cover film (``TOPSOLDERCOVER``, ``BOTTOMSOLDERCOVER``),
        whose clears are the openings and the open bores, a panel's copies
        by their own boards."""
        context = request.context
        uncoated = (
            f'<path d="{path}" fill="{_BLACK}" fill-rule="evenodd"/>'
            for appearance in self._regions(request)
            if not appearance.surface(side).has_film
            and (path := _region_path(context, appearance.region))
        )
        return _mask(
            context,
            mask_id,
            (_board_material(request), *_cover_clears(request, side), *uncoated),
        )

    def _silkscreen_styles(self, request: OverlayRequest, side: Side) -> Styles:
        """Resolve auto silkscreen ink against every visible film colour."""
        automatic = [
            name
            for name in _SILK_STYLES
            if str(request.styles.get(name, {}).get("color", "")).strip().casefold()
            == "auto"
        ]
        if not automatic:
            return request.styles
        film = request.styles.get("soldermask_film", {})
        saved = _SavedColours(request.session)
        colors = [
            _film_color(saved, side, appearance.surface(side), film)
            for appearance in self._regions(request)
            if appearance.surface(side).has_film
        ] or [_film_color(saved, side, None, film)]
        ink = contrasting_silkscreen_color(colors)
        styles = dict(request.styles)
        for name in automatic:
            styles[name] = {**request.styles.get(name, {}), "color": ink}
        return styles


# Fab-backed SVG parts ---------------------------------------------------------


def _board_material(request: OverlayRequest) -> str:
    """The exact Fab profile, outer minus cutouts, filled white for a mask:
    the view's profile through the Fab SVG writer (arcs in quarter turns),
    its cutouts black."""
    ctx = request.context
    cache = request.session.view_artwork().cache
    cache_key = (
        "surface_board_material",
        ctx.min_x_mils,
        ctx.max_y_mils,
        ctx.precision,
    )
    cached = cache.get(cache_key)
    if isinstance(cached, str):
        return cached
    page = fab_page(ctx, _WHITE)
    rendered = "\n".join(
        svg_profile_elements(request.session.query_view, page, cutout_color=_BLACK)
    )
    cache[cache_key] = rendered
    return rendered


def _material_mask(request: OverlayRequest, sides: Sequence[Side], mask_id: str) -> str:
    """Board material less the open bores reaching the selected sides.

    With no side selected, only bores through the whole board are open.
    """
    ctx = request.context
    cache = request.session.view_artwork().cache
    sides_key = tuple(sides)
    bores_key = (
        "surface_open_bores",
        sides_key,
        ctx.min_x_mils,
        ctx.max_y_mils,
        ctx.precision,
    )
    bores = cache.get(bores_key)
    if not isinstance(bores, tuple):
        query = request.session.query_view
        bores = tuple(
            svg_hole_elements(
                query,
                fab_page(ctx, _BLACK),
                select=_OpenBores.of(query, sides).keep,
            )
        )
        cache[bores_key] = bores
    return _mask(ctx, mask_id, (_board_material(request), *bores))


def _cover_clears(request: OverlayRequest, side: Side) -> tuple[str, ...]:
    """The view's cover film's clears on ``side``, black; none where the
    view states no cover for the side (it has no solder mask layer there),
    as no mask film of the face opens a bore (``BoreOpenings``)."""
    ctx = request.context
    art = request.session.view_artwork()
    key = f"{side.upper()}SOLDERCOVER"
    if key not in art.keys:
        return ()
    cache_key = (
        "surface_cover_clears",
        side,
        ctx.min_x_mils,
        ctx.max_y_mils,
        ctx.precision,
    )
    cached = art.cache.get(cache_key)
    if isinstance(cached, tuple):
        return cached
    rendered = tuple(
        svg_layer_elements(request.session.query_view, key, fab_page(ctx, _BLACK))
    )
    art.cache[cache_key] = rendered
    return rendered


@dataclass(frozen=True, slots=True)
class _OpenBores:
    """Which of the view's holes are bores open on the selected sides: a
    drilled hole (not a back drill) whose pair ends on one of them (on both
    outer layers with no side selected), unless its via is plugged."""

    spans: Mapping[int, frozenset[str]]
    ends: frozenset[str]
    through: bool

    @staticmethod
    def of(view: FabView, sides: Sequence[Side]) -> _OpenBores:
        spans = {pair.id: frozenset(pair.span_keys) for pair in view.drill_pairs()}
        ends = frozenset(_OUTER_KEYS[side] for side in sides)
        return _OpenBores(spans, ends or frozenset(_OUTER_KEYS.values()), not ends)

    def keep(self, hole: FabHole) -> bool:
        protection = hole.via_protection
        if hole.role == "backdrill" or (
            not isinstance(protection, UnsetType)
            and protection.type in _PLUGGED_VIA_TYPES
        ):
            return False
        span = self.spans.get(hole.drill_pair, frozenset())
        return self.ends <= span if self.through else bool(self.ends & span)


def _copper_group_lines(
    request: OverlayRequest, group: _CopperGroup, index: int
) -> list[str]:
    key = safe_svg_id(group.layer_key or group.ref.token)
    namespace = f"{safe_svg_id(request.request.name)}.{request.token}.{index}.{key}"
    artwork = _copper_artwork(request, group, namespace)
    if not group.regions:
        return artwork
    clip_id = f"{namespace}.region"
    path = " ".join(_region_path(request.context, region) for region in group.regions)
    return [
        f'<defs><clipPath id="{clip_id}"><path d="{path}" fill-rule="evenodd" '
        'clip-rule="evenodd"/></clipPath></defs>',
        f'<g clip-path="url(#{clip_id})" '
        f'data-surface-layer-key="{html.escape(group.layer_key)}">',
        *artwork,
        "</g>",
    ]


def _copper_artwork(
    request: OverlayRequest, group: _CopperGroup, namespace: str
) -> list[str]:
    """The group's copper layer in the configured copper paint, one fragment
    per enabled style category, as the physical layers draw it from the
    board's Fab view (``physical_artwork_results``)."""
    return physical_artwork_results(
        request.session.view_artwork(),
        request.context,
        group.ref,
        request.styles,
        namespace=namespace,
    )


def _copper_groups(
    regions: Sequence[BoardRegionAppearance], side: Side
) -> tuple[_CopperGroup, ...]:
    """One nominal group, unless regions show different outer copper layers."""
    nominal = _CopperGroup(PcbLayerRef.from_legacy(_COPPER[side]))
    if not regions:
        return (nominal,)
    grouped: dict[tuple[PcbLayerRef, str], list[BoardRegionAppearance]] = {}
    for appearance in regions:
        ref = appearance.surface(side).copper_layer_ref
        if ref is not None:
            key = (ref, appearance.region.layerstack_id)
            grouped.setdefault(key, []).append(appearance)
    if len(grouped) == 1:
        (ref, _stack), members = next(iter(grouped.items()))
        if ref == nominal.ref and len(members) == len(regions):
            return (nominal,)
    return tuple(
        _CopperGroup(
            ref,
            members[0].surface(side).copper_layer_key,
            stack or None,
            tuple(member.region for member in members),
        )
        for (ref, stack), members in grouped.items()
    )


def _layer_ref(request: OverlayRequest, layer: PcbLayer) -> PcbLayerRef:
    fallback = PcbLayerRef.from_legacy(layer)
    return request.session.layer_ref(fallback.token) or fallback


# Plain SVG ---------------------------------------------------------------------


def _layer_group(request: OverlayRequest, origin: str) -> str:
    token = request.token
    attrs = [f'id="layer-{token}"']
    if request.context.options.metadata:
        attrs.extend(
            (
                f'data-layer-id="{_LAYER_IDS[token]}"',
                f'data-layer-key="{token}"',
                f'data-layer-name="{token}"',
                # Editors label the layer from its first display name, so name
                # it before the Fab content inside it names its own layers.
                f'data-layer-display-name="{token.replace("_", " ").title()}"',
                f'data-layer-origin="{origin}"',
            )
        )
    return f"<g {' '.join(attrs)}>"


def _mask(context: SvgFrame, mask_id: str, content: Iterable[str]) -> str:
    """A luminance mask over the canvas; later black content cuts the white."""
    return "\n".join(
        (
            "<defs>",
            f'<mask id="{mask_id}" maskUnits="userSpaceOnUse" '
            'maskContentUnits="userSpaceOnUse" x="0" y="0" '
            f'width="{context.fmt(context.width_mm)}" '
            f'height="{context.fmt(context.height_mm)}" '
            'style="mask-type:luminance" color-interpolation="sRGB">',
            *content,
            "</mask>",
            "</defs>",
        )
    )


def _paint_lines(
    context: SvgFrame,
    paints: Sequence[_Paint],
    mask_id: str,
    opacity: float,
) -> list[str]:
    alpha = f' opacity="{context.fmt(opacity)}"' if opacity < 1 else ""
    lines = [f'<g mask="url(#{mask_id})"{alpha}>']
    for paint in paints:
        color = html.escape(paint.color)
        if paint.path is None:
            lines.append(
                f'<rect x="0" y="0" width="{context.fmt(context.width_mm)}" '
                f'height="{context.fmt(context.height_mm)}" fill="{color}"/>'
            )
        elif paint.path:
            lines.append(
                f'<path d="{paint.path}" fill="{color}" fill-rule="evenodd"'
                f"{paint.attributes}/>"
            )
    lines.append("</g>")
    return lines


def _region_path(context: SvgFrame, region: BoardRegionEnvelope) -> str:
    commands: list[str] = []
    for ring in (region.outline_mils, *region.holes_mils):
        if len(ring) < 3:
            continue
        points = " L ".join(
            f"{context.fmt(context.x_to_svg(x))} {context.fmt(context.y_to_svg(y))}"
            for x, y in ring
        )
        commands.append(f"M {points} Z")
    return " ".join(commands)


# Colours ----------------------------------------------------------------------


def _film_paints(
    context: SvgFrame,
    saved: _SavedColours,
    side: Side,
    style: Mapping[str, object],
    regions: Sequence[BoardRegionAppearance],
) -> list[_Paint]:
    if not regions:
        return [_Paint(_film_color(saved, side, None, style))]
    coated = [
        (appearance, _film_color(saved, side, appearance.surface(side), style))
        for appearance in regions
        if appearance.surface(side).has_film
    ]
    if len({color for _appearance, color in coated}) <= 1:
        return [_Paint(color) for _appearance, color in coated[:1]]
    return [
        _Paint(
            color,
            _region_path(context, appearance.region),
            _region_metadata(
                context,
                appearance,
                surface_kind=appearance.surface(side).kind.value,
                surface_material=appearance.surface(side).material,
            ),
        )
        for appearance, color in coated
    ]


def _substrate_paints(
    context: SvgFrame,
    saved: _SavedColours,
    style: Mapping[str, object],
    regions: Sequence[BoardRegionAppearance],
) -> list[_Paint]:
    if not regions:
        return [_Paint(_substrate_color(saved, None, style))]
    colored = [
        (appearance, _substrate_color(saved, appearance, style))
        for appearance in regions
    ]
    if len({color for _appearance, color in colored}) == 1:
        return [_Paint(colored[0][1])]
    return [
        _Paint(
            color,
            _region_path(context, appearance.region),
            _region_metadata(
                context,
                appearance,
                substack_name=appearance.region.substack_name,
                substrate_material=appearance.substrate_material,
            ),
        )
        for appearance, color in colored
    ]


def _region_metadata(
    context: SvgFrame,
    appearance: BoardRegionAppearance,
    **values: str | None,
) -> str:
    if not context.options.metadata:
        return ""
    region = appearance.region
    attrs = [
        f' data-region-index="{region.source_index}"',
        f' data-region-name="{html.escape(region.name)}"',
    ]
    attrs.extend(
        f' data-{name.replace("_", "-")}="{html.escape(value or "")}"'
        for name, value in values.items()
    )
    return "".join(attrs)


def _film_color(
    saved: _SavedColours,
    side: Side,
    surface: BoardSurfaceAppearance | None,
    style: Mapping[str, object],
) -> str:
    """Override, authored material, coverlay fallback, saved 3D mask colour."""
    override = _explicit(style, "color")
    if override is not None:
        return override
    if surface is not None and surface.authored_color:
        return surface.authored_color
    if surface is not None and surface.kind is BoardSurfaceKind.COVERLAY:
        return _explicit(style, "coverlay_color") or DEFAULT_COVERLAY_FILM_COLOR
    key = "TOP" if side == "top" else "BOT"
    return saved.get(f"CFG3D.{key}SOLDERMASKCOLOR") or DEFAULT_SOLDERMASK_FILM_COLOR


def _substrate_color(
    saved: _SavedColours,
    appearance: BoardRegionAppearance | None,
    style: Mapping[str, object],
) -> str:
    """Override, authored core, flex fallback, saved 3D core colour, rigid."""
    override = _explicit(style, "color")
    if override is not None:
        return override
    if appearance is not None and appearance.substrate_authored_color:
        return appearance.substrate_authored_color
    if appearance is not None and appearance.region.is_flex is True:
        return _explicit(style, "flex_color") or DEFAULT_FLEX_SUBSTRATE_COLOR
    return (
        saved.get("CFG3D.BOARDCORECOLOR")
        or _explicit(style, "rigid_color")
        or DEFAULT_SUBSTRATE_COLOR
    )


def _explicit(style: Mapping[str, object], key: str) -> str | None:
    value = str(style.get(key, "auto")).strip()
    return None if not value or value.casefold() == "auto" else value


# The board's saved 3D colours the surfaces read, by their CFG3D key, and
# the member of the Fab view's ``appearance()`` that states each.
_APPEARANCE_MEMBERS = {
    "CFG3D.BOARDCORECOLOR": "core",
    "CFG3D.TOPSOLDERMASKCOLOR": "top_solder_mask",
    "CFG3D.BOTSOLDERMASKCOLOR": "bottom_solder_mask",
}


@dataclass(frozen=True, slots=True)
class _SavedColours:
    """The board's saved 3D colours, as the Fab view's ``appearance()``
    states them."""

    session: BoardSvgSession

    def get(self, key: str) -> str | None:
        appearance = self.session.query_view.appearance()
        if appearance is None:
            return None
        colour = getattr(appearance, _APPEARANCE_MEMBERS[key])
        return None if isinstance(colour, UnsetType) else colour.colour.upper()


def contrasting_silkscreen_color(film_colors: Iterable[str]) -> str:
    """Black or near-white ink, whichever has the better worst-case contrast."""
    luminances = [
        luminance
        for color in film_colors
        if (luminance := relative_luminance(color)) is not None
    ]
    if not luminances:
        return "#F5F5F5"
    black = min((luminance + 0.05) / 0.05 for luminance in luminances)
    white = min(1.05 / (luminance + 0.05) for luminance in luminances)
    return "#000000" if black >= white else "#F5F5F5"


def relative_luminance(color: str) -> float | None:
    """CSS sRGB relative luminance of a hex colour, or None for other syntax."""
    value = color.strip().casefold()
    value = {"black": "#000000", "white": "#ffffff"}.get(value, value)
    digits = value[1:]
    if not value.startswith("#") or len(digits) not in {3, 4, 6, 8}:
        return None
    if len(digits) in {3, 4}:
        digits = "".join(channel * 2 for channel in digits)
    try:
        channels = [int(digits[offset : offset + 2], 16) / 255 for offset in (0, 2, 4)]
    except ValueError:
        return None
    red, green, blue = (_linear(channel) for channel in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _linear(channel: float) -> float:
    if channel <= 0.04045:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


# Options and diagnostics --------------------------------------------------------


def _side(token: str) -> Side:
    return "bottom" if "BOTTOM" in token else "top"


def _view_sides(tokens: Iterable[str]) -> tuple[Side, ...]:
    present = set(tokens)
    return tuple(side for side in _SIDES if present & _SIDE_TOKENS[side])


def _clip_mode(styles: Styles) -> tuple[ClipMode, tuple[wire.OutputDiagnostic, ...]]:
    value = str(styles.get("silkscreen_surface", {}).get("clip_mode", "none"))
    mode = value.strip().casefold()
    if mode in {"none", "board", "film"}:
        return cast(ClipMode, mode), ()
    return "none", (
        _invalid(
            f"silkscreen_surface.clip_mode {value!r} must be none, board or film; "
            "silkscreen is not clipped"
        ),
    )


def _unit_float(style: Mapping[str, object], key: str, name: str) -> float:
    value = style.get(key, 1.0)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 1
    ):
        raise ValueError(f"{name}.{key} must be a number from 0 to 1")
    return float(value)


def _guarded(provider: OverlayProvider) -> OverlayProvider:
    """Turn a data or configuration failure into this token's diagnostic."""

    def draw(request: OverlayRequest) -> OverlayResult:
        try:
            return provider(request)
        except (ValueError, LookupError) as error:
            return OverlayResult(
                diagnostics=(_invalid(f"{request.token}: {error}", "error"),)
            )

    return draw


def _invalid(
    message: str, severity: Literal["warning", "error"] = "warning"
) -> wire.OutputDiagnostic:
    return {
        "kind": "operation_failure",
        "severity": severity,
        "message": message,
        "stage": "render",
        "failure_kind": "invalid_argument",
    }


__all__ = [
    "SurfaceOverlays",
    "contrasting_silkscreen_color",
    "relative_luminance",
    "surface_overlays",
]
