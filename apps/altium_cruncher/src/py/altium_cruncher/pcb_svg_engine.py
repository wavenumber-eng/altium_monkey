"""Render configured PCB SVG layer outputs and views from one board's Fab view.

One session owns one Fab view, one shared canvas per mirror setting, and the
fragments that several outputs reuse. Core owns all board geometry; this module
selects products, applies configured paint and composes documents.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import html
import re
import json
import logging
from typing import TYPE_CHECKING, Literal

from msgspec import UnsetType

from altium_monkey.altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerRef,
    PcbLayerResolutionError,
)
from altium_monkey.altium_record_types import PcbLayer

from .altium_cruncher_pcb_svg_config import (
    PCB_SVG_SPECIAL_LAYERS,
    PcbSvgConfig,
    PcbSvgViewConfig,
)
from .contracts.generated import pcb_svg_report as wire
from altium_monkey.fab_view_contracts.generated import FabSvgOptions

from .pcb_svg_document import svg_document
from .pcb_svg_frame import ENRICHMENT_METADATA_ID, BoardFrame, SvgFrame
from .pcb_svg_view_artwork import ViewArtwork
from .pcb_svg_view_holes import drill_marks_from_view, holes_from_view
from .pcb_svg_view_profile import cutouts_from_view, outline_from_view
from .altium_cruncher_pcb_designator_pads import DesignatorPads
from .pcb_svg_board_copies import board_components, component_face, record_index
from .pcb_svg_fab import physical_artwork_results, view_pad_box_fragment
from .pcb_svg_hlr_options import resolved_hlr_projection_mode
from .svg_editor_metadata import decorate_editor_layer
from .pcb_svg_helpers import (
    normalize_draw_order,
    safe_svg_id,
    synthetic_layer_metadata_attrs,
    style_color,
    style_enabled,
    style_float,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab import Fab, FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabLayer,
        FabLayerItems,
    )


log = logging.getLogger(__name__)

_PROFILE_TOKENS = frozenset({"BOARD_OUTLINE", "BOARD_CUTOUTS"})
_HOLE_TOKENS = {"DRILLS": False, "SLOTS": True}
# Films the stack walk does not name: the drill guide and drill drawing of
# every drill pair, from the same closed-set marks as their Gerbers.
_DRILL_MARK_TOKENS: dict[str, Literal["guide", "drawing"]] = {
    "DRILLGUIDE": "guide",
    "DRILLDRAWING": "drawing",
}
_PIN1_SIDES = {
    "PIN1_TOP": PcbLayer.TOP,
    "PIN1_BOTTOM": PcbLayer.BOTTOM,
    "POLARITY_TOP": PcbLayer.TOP,
    "POLARITY_BOTTOM": PcbLayer.BOTTOM,
}
_HLR_SIDES = {"ASSEMBLY_HLR_TOP": PcbLayer.TOP, "ASSEMBLY_HLR_BOTTOM": PcbLayer.BOTTOM}
_FILM_SIDES = {
    "SOLDERMASK_FILM_TOP": PcbLayer.TOP,
    "SOLDERMASK_FILM_BOTTOM": PcbLayer.BOTTOM,
}
_SURFACE_SIDES = {
    "SURFACE_COPPER_TOP": PcbLayer.TOP,
    "SURFACE_COPPER_BOTTOM": PcbLayer.BOTTOM,
}
# Data or configuration failures, reported for the token or output they
# break. The Fab query and layer resolution errors are ValueErrors; other
# errors still propagate.
_RECOVERABLE = (ValueError, LookupError)
# Tokens drawn only from the Fab view and board regions, never from the variant
# population; physical layer tokens are variant-free too.
_VARIANT_FREE_TOKENS = frozenset(
    {
        *_PROFILE_TOKENS,
        *_HOLE_TOKENS,
        *_FILM_SIDES,
        *_SURFACE_SIDES,
        "BOARD_SUBSTRATE",
        "BEND_LINES",
    }
)
# Release group id, synthetic layer id and display name of engine-drawn tokens.
_SYNTHETIC_GROUPS = {
    "BOARD_OUTLINE": (None, 9000, "Board Outline"),
    "BOARD_CUTOUTS": (None, 9002, "Board Cutouts"),
    "DRILLS": ("layer-DRILLS", 9001, "Drills"),
    "SLOTS": ("layer-SLOTS", 9003, "Slots"),
    "PIN1_TOP": ("pin1-markers-top", 9006, "Pin 1 Top"),
    "PIN1_BOTTOM": ("pin1-markers-bottom", 9007, "Pin 1 Bottom"),
    "POLARITY_TOP": ("pin1-markers-top", 9006, "Pin 1 Top"),
    "POLARITY_BOTTOM": ("pin1-markers-bottom", 9007, "Pin 1 Bottom"),
    "ASSEMBLY_HLR_TOP": ("assembly-hlr-bounding-boxes-top", 9004, "Assembly HLR Top"),
    "ASSEMBLY_HLR_BOTTOM": (
        "assembly-hlr-bounding-boxes-bottom",
        9005,
        "Assembly HLR Bottom",
    ),
}

# Style sections consulted by each variant-free token; scoping the cache key
# to relevant sections lets views on the same side (e.g. toon + assembly) share
# copper, mask, substrate and hole fragments even when unrelated styles differ.
_TOKEN_STYLE_BUCKETS: dict[str, tuple[str, ...]] = {
    "BOARD_OUTLINE": ("board_outline",),
    "BOARD_CUTOUTS": ("board_cutouts",),
    "DRILLS": ("drills",),
    "SLOTS": ("slots",),
    "BOARD_SUBSTRATE": ("board_substrate",),
    "SOLDERMASK_FILM_TOP": ("soldermask_film",),
    "SOLDERMASK_FILM_BOTTOM": ("soldermask_film",),
    "BEND_LINES": ("bend_lines",),
    "SURFACE_COPPER_TOP": (
        "copper_traces",
        "vias",
        "copper_polygons",
        "smd_pads",
        "through_hole_pads",
        "board_cutouts",
        "",
    ),
    "SURFACE_COPPER_BOTTOM": (
        "copper_traces",
        "vias",
        "copper_polygons",
        "smd_pads",
        "through_hole_pads",
        "board_cutouts",
        "",
    ),
    "TOPOVERLAY": (
        "silkscreen_component_graphics",
        "silkscreen_board_graphics",
        "silkscreen_designators",
        "silkscreen_surface",
        "soldermask_film",
        "board_cutouts",
        "",
    ),
    "BOTTOMOVERLAY": (
        "silkscreen_component_graphics",
        "silkscreen_board_graphics",
        "silkscreen_designators",
        "silkscreen_surface",
        "soldermask_film",
        "board_cutouts",
        "",
    ),
}
_SUBSTRATE_SIDE_TOKENS: dict[str, frozenset[str]] = {
    "top": frozenset({"TOP", "SURFACE_COPPER_TOP", "SOLDERMASK_FILM_TOP"}),
    "bottom": frozenset({"BOTTOM", "SURFACE_COPPER_BOTTOM", "SOLDERMASK_FILM_BOTTOM"}),
}

Fragment = str


@dataclass(frozen=True, slots=True)
class OutputRequest:
    """One configured layer output or view, with its config option paths."""

    kind: Literal["layer", "view"]
    name: str
    layers: tuple[str, ...]
    file: str
    option_path: str
    layer_option_paths: tuple[str, ...]
    group_id: str
    mirrored: bool
    view: PcbSvgViewConfig
    destination_error: str | None = None


@dataclass(frozen=True, slots=True)
class OverlayRequest:
    """What an overlay provider may read to draw one token of one output."""

    session: BoardSvgSession
    token: str
    request: OutputRequest
    # The output's frame: its canvas, options and the board's names.
    context: SvgFrame
    styles: dict[str, dict[str, object]]


@dataclass(frozen=True, slots=True)
class OverlayResult:
    fragments: tuple[Fragment, ...] = ()
    diagnostics: tuple[wire.OutputDiagnostic, ...] = ()
    # Extra page extent in mm (left, top, right, bottom), for overlays such as
    # component illustrations that can extend past the board.
    bounds_mm: tuple[float, float, float, float] | None = None
    # A component illustration or designator layer's entry for the document's
    # virtual_component_layers metadata.
    component_layer: Mapping[str, object] | None = None


OverlayProvider = Callable[[OverlayRequest], OverlayResult]


@dataclass(frozen=True, slots=True)
class RenderedDocument:
    """An output's document text, as composed (``pcb_svg_document``)."""

    svg: str


@dataclass(frozen=True, slots=True)
class RenderedOutput:
    request: OutputRequest
    context: SvgFrame
    result: RenderedDocument | None
    diagnostics: tuple[wire.OutputDiagnostic, ...]
    # Tokens drawn by a Fab operation or an overlay provider.
    presented: tuple[str, ...]
    error: str | None = None
    # The document text to write: the result's SVG, with the view group
    # labelled as an editor layer.
    svg: str | None = None


@dataclass(slots=True)
class _DrawnTokens:
    fragments: list[Fragment] = field(default_factory=list)
    diagnostics: list[wire.OutputDiagnostic] = field(default_factory=list)
    extents: list[tuple[float, float, float, float]] = field(default_factory=list)
    presented: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SharedDrawing:
    """Canvases and variant-free token drawings of one Fab view.

    Variant sessions of a board share its Fab view; their copper, legend, mask,
    hole, profile and material tokens do not depend on the variant, so each is
    drawn once and reused. Component overlays, PIN1 and HLR stay per session.
    """

    # Keyed by the session config's identity as well, like `tokens`.
    frames: dict[tuple[int, bool], SvgFrame] = field(default_factory=dict)
    tokens: dict[tuple[object, ...], tuple[str | None, OverlayResult]] = field(
        default_factory=dict
    )
    view_artwork: ViewArtwork | None = None
    view_layer_refs: dict[str, PcbLayerRef] | None = None
    designator_pads: DesignatorPads | None = None
    ensure_schematic_params: Callable[[FabView], None] | None = None


@dataclass(slots=True)
class BoardSvgSession:
    """Render every configured output of one board from one Fab view."""

    fab: Fab
    config: PcbSvgConfig
    board: str
    source_name: str
    # The board's Fab view (``PcbSvgRenderJob.query_view``) its layers,
    # masks and overlays read.
    query_view: FabView
    overlays: Mapping[str, OverlayProvider] = field(default_factory=dict)
    # Variant population: designators left out of component overlays (DNP).
    excluded_designators: frozenset[str] = frozenset()
    # The variant copy whose component parameters overlays display; geometry
    # always comes from the view's source document.
    display_document: AltiumPcbDoc | None = None
    # Pass the render job's drawing for this view to share it across variants.
    shared: SharedDrawing = field(default_factory=SharedDrawing)
    # Optional named variant emitted as ``data-variant`` on the root ``<svg>``.
    variant_name: str | None = None
    # Component layer metadata drawn by the output being rendered.
    _component_layers: list[Mapping[str, object]] = field(default_factory=list)

    @property
    def document(self) -> AltiumPcbDoc:
        return self.fab.document

    def view_artwork(self) -> ViewArtwork:
        """What the physical layers read from the board's Fab view, once per Fab."""
        if self.shared.view_artwork is None:
            self.shared.view_artwork = ViewArtwork.of(self.query_view)
        return self.shared.view_artwork

    def designator_pads(self) -> DesignatorPads:
        """The board's component pad lands, shared across every session on a Fab."""
        if self.shared.designator_pads is None:
            self.shared.designator_pads = DesignatorPads(self.query_view)
        return self.shared.designator_pads

    @property
    def variant_document(self) -> AltiumPcbDoc:
        return self.display_document or self.fab.document

    def layer_ref(self, token: str) -> PcbLayerRef | None:
        """The board layer a configured token names: a layer of the board's
        Fab view (``layers()``), by key or name."""
        if self.shared.view_layer_refs is None:
            self.shared.view_layer_refs = view_layer_refs(self.query_view)
        return self.shared.view_layer_refs.get(_token_key(token))

    def substack_count(self) -> int:
        """How many substacks the board's stack holds, service ones included,
        as the Fab view's ``stackup()`` states them."""
        stackup = self.query_view.stackup()
        if stackup is None:
            return 0
        service = stackup.service_substacks
        return len(stackup.substacks) + (
            0 if isinstance(service, UnsetType) else len(service)
        )

    # Requests -----------------------------------------------------------------

    def output_requests(
        self,
    ) -> tuple[list[OutputRequest], list[wire.BoardDiagnostic]]:
        requests: list[OutputRequest] = []
        diagnostics: list[wire.BoardDiagnostic] = []
        if self.config.layer_outputs.get("enabled", True):
            try:
                requests.extend(self._layer_requests())
            except _RECOVERABLE as error:
                diagnostics.append(_query_failure(str(error)))
        requests.extend(self._view_requests())
        return requests, diagnostics

    def _layer_requests(self) -> list[OutputRequest]:
        layer_outputs = self.config.layer_outputs
        layers = layer_outputs["layers"]
        if layers == "auto":
            layers = self._automatic_tokens()
        special = layer_outputs["include_special_layers"]
        if not isinstance(layers, list) or not isinstance(special, list):
            raise TypeError("Resolved layer outputs must contain layer tokens")
        output_dir = layer_outputs["output_dir"]
        return [
            OutputRequest(
                "layer",
                str(token),
                (str(token), *map(str, special)),
                f"{output_dir}/{self.board}__{token}.svg",
                "/layer_outputs/output_dir",
                (
                    "/layer_outputs/layers",
                    *(
                        f"/layer_outputs/include_special_layers/{index}"
                        for index in range(len(special))
                    ),
                ),
                f"pcb-svg-layer-{safe_svg_id(str(token).lower())}",
                False,
                PcbSvgViewConfig(
                    name=f"layer_{token}",
                    layers=[str(token), *map(str, special)],
                    mirror=False,
                ),
            )
            for token in layers
        ]

    def _automatic_tokens(self) -> list[str]:
        """The layer outputs ``layers: auto`` names, from the board's Fab
        view: each board layer the view draws something on (every one with
        ``show_empty_layers``); ``MULTILAYER`` where a copper layer has a
        through pad's or via's land, as Altium puts them on its Multi-Layer;
        the drill guide and drill drawing where a drill pair's film draws more
        than its drill marks (a record drawn on that layer, or the legend a
        ``.Legend`` text places). In board order: copper in stack
        order, then the other layers (``_layer_sort_key``)."""
        refs, positions = self._listed_refs(
            self.config.global_options.show_empty_layers
        )
        return sorted(refs, key=lambda token: _layer_sort_key(refs[token], positions))

    def _listed_refs(
        self, show_empty: bool
    ) -> tuple[dict[str, PcbLayerRef], dict[str, int]]:
        """``_automatic_refs`` of the board's Fab view, gathered once per
        board and setting."""
        cache = self.view_artwork().cache
        key = ("automatic_refs", show_empty)
        found = cache.get(key)
        if found is None:
            found = cache[key] = _automatic_refs(self.query_view, show_empty)
        return found  # type: ignore[return-value]

    def _view_requests(self) -> list[OutputRequest]:
        requests: list[OutputRequest] = []
        for ordinal, configured in enumerate(self.config.views):
            if not configured.enabled:
                continue
            mirror = (
                configured.mirror
                if configured.mirror is not None
                else self.config.global_options.mirror_bottom_view
                and any("BOTTOM" in token for token in configured.layers)
            )
            destination_error = None
            try:
                destination = configured.resolved_output_svg().format(
                    board=_path_safe(self.board), view=_path_safe(configured.name)
                )
            except (KeyError, IndexError, ValueError) as error:
                destination = configured.resolved_output_svg()
                destination_error = f"Invalid configured output template: {error}"
            requests.append(
                OutputRequest(
                    "view",
                    configured.name,
                    tuple(configured.layers),
                    destination,
                    f"/views/{ordinal}/output_svg",
                    tuple(
                        f"/views/{ordinal}/layers/{index}"
                        for index in range(len(configured.layers))
                    ),
                    configured.resolved_group_id(),
                    bool(mirror),
                    configured,
                    destination_error,
                )
            )
        return requests

    # Frames -------------------------------------------------------------------

    def frame(self, mirrored: bool) -> SvgFrame:
        """Share one canvas across outputs so every layer and view aligns
        (``SvgFrame.of`` on the board's frame facts)."""
        frames = self.shared.frames
        key = (id(self.config), mirrored)
        if key not in frames:
            canvas = self.config.global_options.canvas
            frames[key] = SvgFrame.of(
                self.board_frame(),
                self.svg_options(mirrored),
                bounds=canvas.bounds,
                margin_mm=canvas.margin_mm,
            )
        return frames[key]

    def board_frame(self) -> BoardFrame:
        """The frame facts of the board's Fab view, read once per board:
        the metadata lists the automatic layer outputs' layers (every one
        with content)."""
        cache = self.view_artwork().cache
        found = cache.get("board_frame")
        if not isinstance(found, BoardFrame):
            refs, _ = self._listed_refs(False)
            found = cache["board_frame"] = BoardFrame.of(self.query_view, refs)
        return found

    def svg_options(self, mirrored: bool) -> FabSvgOptions:
        """pcb-svg's config as Altium Monkey's public SVG options, the one
        definition: ``svg_scale`` the scale, a bottom view's mirror,
        ``clip_to_outline``, ``clip_holes_from_copper`` and
        ``include_metadata``. Its token order, ``show_empty_layers``,
        ``canvas`` and ``styles`` stay pcb-svg's own."""
        global_options = self.config.global_options
        return FabSvgOptions(
            scale=global_options.svg_scale,
            mirror=mirrored,
            clip_to_outline=global_options.clip_to_outline,
            clip_holes=global_options.clip_holes_from_copper,
            metadata=global_options.include_metadata,
        )

    # Rendering ----------------------------------------------------------------

    def render(self, request: OutputRequest) -> RenderedOutput:
        self._component_layers = []
        frame = self.frame(request.mirrored)
        styles = self.config.resolved_styles_for_view(request.view)
        tokens = normalize_draw_order([token for token in request.layers if token])
        refs = self._physical_refs(tokens)
        drawn = _DrawnTokens()
        style_cache: dict[str, str] = {}
        for token, option_path in self._token_paths(request, tokens):
            self._draw_token(
                token, option_path, request, frame, styles, refs, drawn, style_cache
            )
        fragments, diagnostics = drawn.fragments, drawn.diagnostics
        extents, presented = drawn.extents, drawn.presented
        view_box = _view_box(frame, extents)
        error = _group_error(request.group_id, frame, fragments)
        if error is not None:
            return RenderedOutput(
                request, frame, None, tuple(diagnostics), tuple(presented), error
            )
        layer_refs = tuple(dict.fromkeys(refs.values()))
        svg = svg_document(
            frame,
            fragments,
            title=request.name,
            group_id=request.group_id,
            metadata=self._metadata(
                frame, layer_refs, tokens, view_box, request.view.name
            )
            if frame.options.metadata
            else None,
            root_attributes=self._canvas_attributes(frame, request.view.name),
            view_box_mm=view_box,
        )
        return RenderedOutput(
            request,
            frame,
            RenderedDocument(svg),
            tuple(diagnostics),
            tuple(presented),
            svg=_label_view_group(svg, request.group_id, request.view.name),
        )

    def _draw_token(
        self,
        token: str,
        option_path: str,
        request: OutputRequest,
        frame: SvgFrame,
        styles: dict[str, dict[str, object]],
        refs: Mapping[str, PcbLayerRef],
        drawn: _DrawnTokens,
        style_cache: dict[str, str] | None = None,
    ) -> None:
        result = self._shared_token(token, request, frame, styles, refs, style_cache)
        if result is None:
            drawn.diagnostics.append(_unsupported(token, option_path))
            return
        drawn.presented.append(token)
        drawn.fragments.extend(
            self._layer_group(
                token,
                result.fragments,
                frame,
                refs,
                synthetic=self._engine_group(token, request),
            )
        )
        drawn.diagnostics.extend(result.diagnostics)
        if result.bounds_mm is not None:
            drawn.extents.append(result.bounds_mm)

    def _shared_token(
        self,
        token: str,
        request: OutputRequest,
        frame: SvgFrame,
        styles: dict[str, dict[str, object]],
        refs: Mapping[str, PcbLayerRef],
        style_cache: dict[str, str] | None = None,
    ) -> OverlayResult | None:
        """Draw a token, reusing a variant-free drawing across variants and views."""
        key = self._shared_key(token, request, styles, refs, style_cache)
        target_ns = self._token_namespace(token, request, refs)
        cached = None if key is None else self.shared.tokens.get(key)
        if cached is not None:
            cached_ns, cached_result = cached
            if cached_ns is None or target_ns is None or cached_ns == target_ns:
                return cached_result
            return _rebind_namespace(cached_result, cached_ns, target_ns)
        try:
            result = self._render_token(token, request, frame, styles, refs)
        except _RECOVERABLE as error:
            result = OverlayResult(diagnostics=(_token_failure(token, error),))
        if key is not None and result is not None:
            self.shared.tokens[key] = (target_ns, result)
        return result

    def _token_namespace(
        self, token: str, request: OutputRequest, refs: Mapping[str, PcbLayerRef]
    ) -> str | None:
        if token in refs or token in _SURFACE_SIDES:
            return f"{safe_svg_id(request.name)}.{safe_svg_id(token)}"
        return None

    def _shared_key(
        self,
        token: str,
        request: OutputRequest,
        styles: dict[str, dict[str, object]],
        refs: Mapping[str, PcbLayerRef],
        style_cache: dict[str, str] | None = None,
    ) -> tuple[object, ...] | None:
        if token not in refs and token not in _VARIANT_FREE_TOKENS:
            return None
        return (
            token,
            request.mirrored,
            self._token_context_key(token, request, refs),
            id(self.config),
            _style_signature(token, styles, style_cache),
        )

    def _token_context_key(
        self, token: str, request: OutputRequest, refs: Mapping[str, PcbLayerRef]
    ) -> tuple[object, ...]:
        """Minimal cross-token dependency key so views with different overlays share drawings."""
        if token in _HOLE_TOKENS:
            return tuple(self._hole_refs(request, refs))
        if token == "BOARD_SUBSTRATE":
            present = frozenset(request.layers)
            return tuple(
                side
                for side, tokens in _SUBSTRATE_SIDE_TOKENS.items()
                if present & tokens
            )
        return ()

    def _layer_group(
        self,
        token: str,
        fragments: Sequence[Fragment],
        frame: SvgFrame,
        refs: Mapping[str, PcbLayerRef],
        *,
        synthetic: bool,
    ) -> list[Fragment]:
        """Give each token the release's editor layer group and layer metadata."""
        if not fragments:
            return []
        if token in refs:
            values = frame.layer_metadata_values_for_ref(refs[token])
            attrs = [f'id="layer-{html.escape(token)}"'] + [
                f'{key}="{html.escape(value)}"' for key, value in values.items()
            ]
        elif synthetic:
            attrs = self._synthetic_group_attributes(token, frame)
        else:
            # Overlay providers emit their own groups; label the first one.
            # A physical film the view draws (MULTILAYER, an unstacked
            # mechanical layer) stays unlabelled, as pcb-svg has written it.
            if token in self.overlays:
                return list(decorate_editor_layer(list(fragments), token))
            return list(fragments)
        opening = decorate_editor_layer([f"<g {' '.join(attrs)}>"], token)[0]
        return [opening, *fragments, "</g>"]

    def _engine_group(self, token: str, request: OutputRequest) -> bool:
        """Whether the engine wraps the token in its release group; overlay
        providers, such as outline and detail HLR, emit their own groups."""
        if token in _HLR_SIDES:
            return self._pad_box_view(token, request)
        return token in _SYNTHETIC_GROUPS

    def _pad_box_view(self, token: str, request: OutputRequest) -> bool:
        """The engine draws HLR tokens itself only in bounding-box views."""
        return (
            token in _HLR_SIDES
            and resolved_hlr_projection_mode(self.config, request.view)
            == "bounding_box"
        )

    def _synthetic_group_attributes(self, token: str, frame: SvgFrame) -> list[str]:
        group_id, layer_id, display = _SYNTHETIC_GROUPS[token]
        attrs = [] if group_id is None else [f'id="{group_id}"']
        if token.startswith("ASSEMBLY_HLR_"):
            attrs.append('data-projection-mode="bounding_box"')
        if frame.options.metadata:
            attrs.extend(
                synthetic_layer_metadata_attrs(
                    layer_id, key=token, display_name=display
                )
            )
        return attrs

    @staticmethod
    def _token_paths(
        request: OutputRequest, tokens: Sequence[str]
    ) -> list[tuple[str, str]]:
        paths = dict(zip(request.layers, request.layer_option_paths, strict=True))
        return [(token, paths.get(token, request.option_path)) for token in tokens]

    def _physical_refs(self, tokens: Sequence[str]) -> dict[str, PcbLayerRef]:
        refs: dict[str, PcbLayerRef] = {}
        for token in tokens:
            if token in PCB_SVG_SPECIAL_LAYERS:
                continue
            ref = self.layer_ref(token)
            if ref is not None:
                refs[token] = ref
        return refs

    def _render_overlay_or_virtual_token(
        self,
        token: str,
        overlay_request: OverlayRequest,
    ) -> OverlayResult | None:
        provider = self.overlays.get(token)
        if provider is None:
            from .pcb_svg_overlay_virtual import (
                VIRTUAL_OVERLAY_TOKENS,
                render_virtual_layer_overlay,
            )

            if token in VIRTUAL_OVERLAY_TOKENS:
                return render_virtual_layer_overlay(overlay_request)
            return None
        result = provider(overlay_request)
        if result.component_layer:
            self._component_layers.append(result.component_layer)
        return result

    def _render_pin1_token(
        self,
        token: str,
        overlay_request: OverlayRequest,
    ) -> OverlayResult:
        provider = self.overlays.get(token)
        if provider is not None:
            return provider(overlay_request)
        from .pcb_svg_overlay_pin1 import render_pin1_fragments

        return render_pin1_fragments(overlay_request)

    def _render_token(
        self,
        token: str,
        request: OutputRequest,
        frame: SvgFrame,
        styles: dict[str, dict[str, object]],
        refs: Mapping[str, PcbLayerRef],
    ) -> OverlayResult | None:
        """Draw one token, or return None when nothing presents it yet."""
        overlay_request = OverlayRequest(self, token, request, frame, styles)
        if token in refs:
            if (provider := self.overlays.get(token)) is not None:
                return provider(overlay_request)
            return OverlayResult(
                tuple(
                    physical_artwork_results(
                        self.view_artwork(),
                        frame,
                        refs[token],
                        styles,
                        namespace=f"{safe_svg_id(request.name)}.{safe_svg_id(token)}",
                        record_filtered_empty=True,
                    )
                )
            )
        unstacked = self._unstacked_token(token, request, frame, styles)
        if unstacked is not None:
            return unstacked
        if token in _PROFILE_TOKENS:
            return self._profile(token, frame, styles)
        if token in _HOLE_TOKENS:
            return self._holes(token, request, frame, styles, refs)
        if token in _PIN1_SIDES:
            return self._render_pin1_token(token, overlay_request)
        if self._pad_box_view(token, request):
            return self._pad_boxes(token, frame, styles)
        return self._render_overlay_or_virtual_token(token, overlay_request)

    def _unstacked_token(
        self,
        token: str,
        request: OutputRequest,
        context: SvgFrame,
        styles: dict[str, dict[str, object]],
    ) -> OverlayResult | None:
        """Films with no stack row: MULTILAYER (each Multi-Layer pad and via
        once, a presentation film; Altium writes no MultiLayer Gerber), and
        the drill guide and drill drawing. A token the view has no layer for
        is not presented."""
        namespace = f"{safe_svg_id(request.name)}.{safe_svg_id(token)}"
        marks = _DRILL_MARK_TOKENS.get(token)
        if marks is not None:
            legacy = (
                PcbLayer.DRILL_GUIDE if marks == "guide" else PcbLayer.DRILL_DRAWING
            )
            color = context.layer_ref_color(PcbLayerRef.from_legacy(legacy))
            film = drill_marks_from_view(
                self.view_artwork(), context, marks, namespace, color
            )
            return OverlayResult((film,))
        if token != "MULTILAYER":
            return None
        return OverlayResult(
            tuple(
                physical_artwork_results(
                    self.view_artwork(),
                    context,
                    PcbLayerRef.from_legacy(PcbLayer.MULTI_LAYER),
                    styles,
                    namespace=namespace,
                    record_filtered_empty=True,
                )
            )
        )

    def _profile(
        self,
        token: str,
        context: SvgFrame,
        styles: dict[str, dict[str, object]],
    ) -> OverlayResult:
        style = "board_outline" if token == "BOARD_OUTLINE" else "board_cutouts"
        if not style_enabled(styles, style):
            return OverlayResult()
        art = self.view_artwork()
        drawn = (
            outline_from_view(art, context, styles.get("board_outline", {}))
            if token == "BOARD_OUTLINE"
            else cutouts_from_view(art, context, styles)
        )
        return OverlayResult(() if drawn is None else (drawn,))

    def _hole_refs(
        self, request: OutputRequest, refs: Mapping[str, PcbLayerRef]
    ) -> list[PcbLayerRef]:
        films = [
            PcbLayerRef.from_legacy(layer)
            for film, layer in _FILM_SIDES.items()
            if film in request.layers
        ]
        surfaces = [
            PcbLayerRef.from_legacy(layer)
            for surface, layer in _SURFACE_SIDES.items()
            if surface in request.layers
        ]
        # Film defines the visible surface, so internal copper must not bring a
        # second copy of through holes or reveal bores tented on that surface.
        return films or list(dict.fromkeys([*surfaces, *refs.values()]))

    def _holes(
        self,
        token: str,
        request: OutputRequest,
        context: SvgFrame,
        styles: dict[str, dict[str, object]],
        refs: Mapping[str, PcbLayerRef],
    ) -> OverlayResult:
        category = "slots" if _HOLE_TOKENS[token] else "drills"
        if not style_enabled(styles, category):
            return OverlayResult()
        hole_refs = self._hole_refs(request, refs)
        drawn, count = holes_from_view(
            self.view_artwork(), context, hole_refs, styles, slot=_HOLE_TOKENS[token]
        )
        return OverlayResult(tuple(drawn) if count else ())

    def _pad_boxes(
        self,
        token: str,
        context: SvgFrame,
        styles: dict[str, dict[str, object]],
    ) -> OverlayResult:
        if not style_enabled(styles, "assembly_hlr"):
            return OverlayResult()
        side = "top" if _HLR_SIDES[token] == PcbLayer.TOP else "bottom"
        fragments, diagnostics = self._view_pad_boxes(
            side, context, styles, token=token
        )
        return OverlayResult(tuple(fragments), diagnostics)

    def _view_pad_boxes(
        self,
        side: str,
        context: SvgFrame,
        styles: dict[str, dict[str, object]],
        *,
        token: str | None = None,
    ) -> tuple[list[str], tuple[wire.OutputDiagnostic, ...]]:
        """The bounding-box view's pad boxes from the board's Fab view: each
        of the board's own components on this side, in record order, the box
        of its pad lands there (``view_pad_box_fragment``)."""
        from altium_monkey.fab.virtual import (
            VirtualDiagnosticCollector,
            lookup_designator_override,
            resolve_component_visibility,
        )

        from .altium_cruncher_pcb_svg_config import pcb_svg_virtual_family_enabled
        from .pcb_svg_helpers import fab_diagnostics_to_wire
        from .pcb_svg_virtual_options import resolve_pcb_svg_virtual_settings
        from .virtual_layers_config import build_virtual_layer_options

        if not pcb_svg_virtual_family_enabled(self.config, "assembly_outlines"):
            return [], ()

        query = self.query_view
        pads = self.designator_pads()
        v_settings = resolve_pcb_svg_virtual_settings(self.config, styles)
        v_opts = build_virtual_layer_options(
            v_settings, excluded_designators=self.excluded_designators
        )
        if (
            self.shared.ensure_schematic_params is not None
            and v_opts.parameter_source == "pcb_then_schematic"
        ):
            self.shared.ensure_schematic_params(query)
        vis_policy = v_opts.visibility
        ao_opts = v_opts.assembly_outlines
        vis_diagnostics = VirtualDiagnosticCollector()
        fragments: list[str] = []
        for component in sorted(board_components(query), key=record_index):
            override = self.config.component_override(component.designator)
            ao_ov = lookup_designator_override(ao_opts.overrides, component)
            if component_face(component) != side or not resolve_component_visibility(
                component,
                "assembly_outline",
                vis_policy,
                override=ao_ov.enabled if ao_ov is not None else None,
                visibility_mode=ao_opts.visibility_mode,
                view=query,
                parameter_source=v_opts.parameter_source,
                collector=vis_diagnostics,
            ):
                continue
            paint = _pad_box_paint(styles, override)
            fragments.extend(
                view_pad_box_fragment(
                    pads,
                    context,
                    component,
                    side,
                    namespace=f"assembly-pad-box.{side}.{record_index(component)}",
                    color=style_color(paint, "assembly_hlr", "#F59E0B"),
                    stroke_width_mm=style_float(
                        paint, "assembly_hlr", "line_width_mm", 0.12
                    ),
                )
            )
        return fragments, fab_diagnostics_to_wire(
            vis_diagnostics.to_tuple(), layer_token=token
        )

    # Document metadata --------------------------------------------------------

    def _metadata(
        self,
        context: SvgFrame,
        refs: tuple[PcbLayerRef, ...],
        tokens: Sequence[str],
        view_box: tuple[float, float, float, float] | None,
        view_name: str,
    ) -> dict[str, object]:
        payload = context.board.payload(
            view_kind=view_name,
            included_layer_ids=[
                identity
                for ref in refs
                if (identity := context.layer_identifier_for_ref(ref)) is not None
            ],
            included_layer_tokens=[ref.token for ref in refs],
            includes_board_outline="BOARD_OUTLINE" in tokens,
            pcbdoc_filename=self.source_name,
        )
        origin_x, origin_y = context.board.origin_mils
        components = payload.get("components")
        for component in components if isinstance(components, list) else ():
            _add_component_coordinates(component, origin_x, origin_y)
        payload["canvas"] = self._canvas_metadata(context, view_box)
        self._overlay_metadata(payload)
        return payload

    def _overlay_metadata(self, payload: dict[str, object]) -> None:
        """Add the variant's component parameters and drawn component layers."""
        components = payload.get("components")
        if self.variant_document is not self.document and isinstance(components, list):
            # Placement and identity stay with the Fab source; only parameter
            # values come from the displayed variant.
            payload["components"] = [
                {**entry, "parameters": self._variant_parameters(entry.get("index"))}
                for entry in components
            ]
        if self._component_layers:
            payload["virtual_component_layers"] = {
                "schema": "pcb.svg.component-layers.a0",
                "coordinate_policy": "illustration anchors are before the outer scene mirror; designator centers are in the displayed view; all units mm",
                "layers": list(self._component_layers),
            }

    def _variant_parameters(self, index: object) -> dict[str, str]:
        components = self.variant_document.components
        if not isinstance(index, int) or not 0 <= index < len(components):
            return {}
        return {
            str(key): str(value)
            for key, value in (components[index].parameters or {}).items()
            if value is not None
        }

    def _canvas_metadata(
        self,
        context: SvgFrame,
        view_box: tuple[float, float, float, float] | None,
    ) -> dict[str, object]:
        origin_x, origin_y = context.board.origin_mils
        canvas: dict[str, object] = {
            "bounds_mode": self.config.global_options.canvas.bounds,
            "bounds_mils": [
                context.min_x_mils,
                context.min_y_mils,
                context.max_x_mils,
                context.max_y_mils,
            ],
            "margin_mm": self.config.global_options.canvas.margin_mm,
            "altium_origin_mils": [origin_x, origin_y],
            "svg_units": "mm",
            "geometry_transform": {
                "x_svg_mm": "(x_absolute_mils - canvas_min_x_mils) * 0.0254",
                "y_svg_mm": "(canvas_max_y_mils - y_absolute_mils) * 0.0254",
            },
            "metadata_coordinate_policy": (
                "component x_mils/y_mils are source absolute mils; "
                "x_origin_relative_mils/y_origin_relative_mils subtract the Altium origin"
            ),
        }
        if view_box is not None:
            canvas["view_box_mm"] = list(view_box)
            canvas["scene_mirror_x"] = context.options.mirror
            canvas["scene_mirror_width_mm"] = context.width_mm
        return canvas

    def _canvas_attributes(self, context: SvgFrame, view_name: str) -> dict[str, str]:
        origin_x, origin_y = context.board.origin_mils
        attrs = {
            "data-view-kind": view_name,
            "data-source": self.source_name,
            "data-canvas-bounds-mode": self.config.global_options.canvas.bounds,
            "data-canvas-min-x-mils": context.fmt(context.min_x_mils),
            "data-canvas-min-y-mils": context.fmt(context.min_y_mils),
            "data-canvas-max-x-mils": context.fmt(context.max_x_mils),
            "data-canvas-max-y-mils": context.fmt(context.max_y_mils),
            "data-altium-origin-x-mils": context.fmt(origin_x),
            "data-altium-origin-y-mils": context.fmt(origin_y),
        }
        if self.variant_name is not None:
            attrs["data-variant"] = self.variant_name
        return attrs


# Single-layer records. Vias span layers; the Fab walk names their copper.
_PRIMITIVE_COLLECTIONS = (
    "tracks",
    "arcs",
    "fills",
    "texts",
    "regions",
    "shapebased_regions",
    "pads",
)


def _token_key(value: str) -> str:
    """A layer token, key or name as layer lookups compare them: its letters
    and digits, upper case."""
    return "".join(ch for ch in str(value).upper() if ch.isalnum())


# The roles of the board layers the automatic layer outputs list, and of
# the drill pairs' films (``DRILLGUIDE<n>``, ``DRILLDRAWING<n>``).
_BOARD_ROLES = frozenset(
    {"conductor", "solder_mask", "paste", "silkscreen", "mechanical", "keepout"}
)
_DRILL_ROLES = frozenset({"drill_guide", "drill_drawing"})
# The roles of a land through the board, which Altium draws on Multi-Layer.
_THROUGH_ROLES = frozenset({"plated_pad", "non_plated_pad", "via"})


def _automatic_refs(
    query: FabView, show_empty: bool
) -> tuple[dict[str, PcbLayerRef], dict[str, int]]:
    """``_automatic_tokens``' layers by token, and each copper key's place
    in ``layers()``."""
    refs: dict[str, PcbLayerRef] = {}
    positions: dict[str, int] = {}
    through = False
    # A record on a drill layer, and the legend, are drawn on every pair's
    # film: the first pair's tells.
    drills: set[str] = set()
    for index, layer in enumerate(query.layers()):
        if layer.role in _DRILL_ROLES and layer.role not in drills:
            drills.add(layer.role)
            drill = _drill_film_ref(query, layer)
            if drill is not None:
                refs[drill.token] = drill
        if layer.role == "conductor" and isinstance(layer.base, UnsetType):
            positions[layer.key] = index
        ref, opens = _board_layer_ref(query, layer, show_empty)
        if ref is not None:
            refs[layer.key] = ref
        through = through or opens
    if through:
        refs["MULTILAYER"] = PcbLayerRef.from_legacy(PcbLayer.MULTI_LAYER)
    return refs, positions


def _board_layer_ref(
    query: FabView, layer: FabLayer, show_empty: bool
) -> tuple[PcbLayerRef | None, bool]:
    """A board layer's ref where the automatic outputs list it, and whether
    it states a through land."""
    if not isinstance(layer.base, UnsetType) or layer.role not in _BOARD_ROLES:
        return None, False
    ref = PcbLayerRef.parse(layer.key)
    if layer.role == "conductor" and layer.polarity == "negative":
        # A plane's film always draws (Altium writes every plane), and no
        # land is stated on it: its film is not drawn to tell.
        return ref, False
    answer = query.layer(layer.key)
    through = layer.role == "conductor" and _has_through_land(answer)
    return (ref if show_empty or _draws(answer) else None), through


def _drill_film_ref(query: FabView, layer: FabLayer) -> PcbLayerRef | None:
    """The drill guide or drill drawing a drill pair's film belongs to,
    where the film draws more than its drill marks."""
    if not isinstance(layer.base, str):
        return None
    if not _beyond_marks(query.layer(layer.key)):
        return None
    return PcbLayerRef.parse(layer.base)


def _items(answer: FabLayerItems) -> Iterator[object]:
    for items in (answer.lands, answer.strokes, answer.areas, answer.clears):
        if not isinstance(items, UnsetType):
            yield from items


def _draws(answer: FabLayerItems) -> bool:
    """Whether a layer's answer draws anything: an item, a Text or a
    plane's film."""
    return (
        any(True for _ in _items(answer))
        or not isinstance(answer.texts, UnsetType)
        and bool(answer.texts)
        or not isinstance(answer.plane, UnsetType)
    )


def _beyond_marks(answer: FabLayerItems) -> bool:
    """Whether a drill film draws more than its drill marks."""
    return any(getattr(item, "kind", "") != "drill_mark" for item in _items(answer))


def _has_through_land(answer: FabLayerItems) -> bool:
    lands = answer.lands
    return not isinstance(lands, UnsetType) and any(
        land.role in _THROUGH_ROLES for land in lands
    )


# The roles of the view's derived keys, which name no board layer of their
# own: plane copper, mask covers, dielectric rows, the profile and the rout.
_DERIVED_ROLES = frozenset(
    {"plane_copper", "mask_cover", "dielectric", "profile", "rout"}
)


def view_layer_refs(query: FabView) -> dict[str, PcbLayerRef]:
    """Each board layer of a Fab view (``layers()``, its derived keys aside)
    by its normalized key and, after every key, its normalized name."""
    found: dict[str, PcbLayerRef] = {}
    named: list[tuple[str, PcbLayerRef]] = []
    for layer in query.layers():
        if not isinstance(layer.base, UnsetType) or layer.role in _DERIVED_ROLES:
            continue
        try:
            ref = PcbLayerRef.parse(layer.key)
        except PcbLayerResolutionError:
            continue
        found.setdefault(_token_key(layer.key), ref)
        named.append((_token_key(layer.name), ref))
    for name, ref in named:
        found.setdefault(name, ref)
    return found


def _layer_sort_key(
    ref: PcbLayerRef, stack_positions: Mapping[str, int]
) -> tuple[int, int, str]:
    """Copper in stack order, then legacy layers, planes, mechanical, the rest."""
    if ref.family == PcbLayerFamily.SIGNAL:
        return (0, stack_positions.get(ref.token, 0), ref.token)
    if ref.legacy_layer is not None:
        return (1, int(ref.legacy_layer), ref.token)
    if ref.family == PcbLayerFamily.INTERNAL_PLANE and ref.number is not None:
        return (2, ref.number, ref.token)
    if ref.family == PcbLayerFamily.MECHANICAL and ref.number is not None:
        return (3, ref.number, ref.token)
    return (4, 0, ref.token)


def _view_box(
    context: SvgFrame,
    extents: Sequence[tuple[float, float, float, float]],
) -> tuple[float, float, float, float] | None:
    if not extents:
        return None
    left = min(0.0, *(box[0] for box in extents))
    top = min(0.0, *(box[1] for box in extents))
    right = max(context.width_mm, *(box[2] for box in extents))
    bottom = max(context.height_mm, *(box[3] for box in extents))
    return (left, top, right - left, bottom - top)


def _path_safe(value: str) -> str:
    return value.replace("/", "_").replace("\\", "_")


def _group_error(
    identity: str, frame: SvgFrame, fragments: Sequence[Fragment]
) -> str | None:
    if not identity or any(not _xml_character(ord(char)) for char in identity):
        return "Configured group_id must be nonempty XML-valid text."
    if frame.options.metadata and identity == ENRICHMENT_METADATA_ID:
        return "Configured group_id collides with enabled SVG enrichment metadata."
    if any(_fragment_has_id(fragment, identity) for fragment in fragments):
        return "Configured group_id collides with an emitted fragment identity."
    return None


def _label_view_group(svg: str, group_id: str, view_name: str) -> str:
    """Mark the configured view group as an editor layer, as pcb-svg always has."""
    name = html.escape(view_name)
    opening = f'<g id="{html.escape(group_id)}"'
    attrs = (
        f' data-pcb-svg-group="view" data-pcb-svg-view="{name}"'
        f' inkscape:groupmode="layer" inkscape:label="{name}" aria-label="{name}"'
    )
    return svg.replace(opening, opening + attrs, 1)


def _style_signature(
    token: str,
    styles: Mapping[str, Mapping[str, object]],
    cache: dict[str, str] | None,
) -> object:
    """Canonical signature of the style sections ``token`` reads, memoized per view."""
    buckets = _TOKEN_STYLE_BUCKETS.get(token)
    if buckets is None:
        key = "__all__"
        if cache is not None and key in cache:
            return cache[key]
        serialized = json.dumps(styles, sort_keys=True, default=str)
        if cache is not None:
            cache[key] = serialized
        return serialized
    parts: list[str] = []
    for bucket in buckets:
        if cache is not None and bucket in cache:
            parts.append(cache[bucket])
            continue
        section = styles.get(bucket)
        serialized = (
            "" if not section else json.dumps(section, sort_keys=True, default=str)
        )
        if cache is not None:
            cache[bucket] = serialized
        parts.append(serialized)
    return tuple(parts)


def _rebind_namespace(
    result: OverlayResult, source_ns: str, target_ns: str
) -> OverlayResult:
    """Rewrite a shared token's request-name namespace prefix for another view."""
    old_dot, new_dot = f'"{source_ns}.', f'"{target_ns}.'
    old_exact, new_exact = f'"{source_ns}"', f'"{target_ns}"'
    old_url_dot, new_url_dot = f"url(#{source_ns}.", f"url(#{target_ns}."
    old_url_exact, new_url_exact = f"url(#{source_ns})", f"url(#{target_ns})"
    rebound = tuple(
        fragment.replace(old_dot, new_dot)
        .replace(old_exact, new_exact)
        .replace(old_url_dot, new_url_dot)
        .replace(old_url_exact, new_url_exact)
        for fragment in result.fragments
    )
    return OverlayResult(
        fragments=rebound,
        diagnostics=result.diagnostics,
        bounds_mm=result.bounds_mm,
        component_layer=result.component_layer,
    )


def _fragment_has_id(fragment: Fragment, identity: str) -> bool:
    """Whether the fragment's text has an element of this id: one search of
    the escaped attribute, not an XML parse per fragment (A217)."""
    escaped = html.escape(identity)
    if f'id="{escaped}"' not in fragment:
        return False
    pattern = r'(?:^|[\s<])id="' + re.escape(escaped) + '"'
    return re.search(pattern, fragment) is not None


def _add_component_coordinates(
    component: dict[str, object], origin_x: float, origin_y: float
) -> None:
    x_value, y_value = component.get("x_mils"), component.get("y_mils")
    if isinstance(x_value, (int, float)) and isinstance(y_value, (int, float)):
        component["x_absolute_mils"] = float(x_value)
        component["y_absolute_mils"] = float(y_value)
        component["x_origin_relative_mils"] = float(x_value) - origin_x
        component["y_origin_relative_mils"] = float(y_value) - origin_y


def _xml_character(value: int) -> bool:
    return (
        value in {9, 10, 13}
        or 0x20 <= value <= 0xD7FF
        or 0xE000 <= value <= 0xFFFD
        or 0x10000 <= value <= 0x10FFFF
    )


def _unsupported(token: str, option_path: str) -> wire.OutputDiagnostic:
    if token == "CONNECT":
        # The connection layer holds ratsnest lines, not manufacturing
        # artwork (A201): information, not a warning.
        return {
            "kind": "unsupported_option",
            "severity": "info",
            "message": "CONNECT is the connection layer, not manufacturing artwork; it is not drawn.",
            "option_path": option_path,
            "effect": "component_unavailable",
        }
    return {
        "kind": "unsupported_option",
        "severity": "warning",
        "message": f"PCB SVG does not yet present {token}.",
        "option_path": option_path,
        "effect": "component_unavailable",
    }


def _token_failure(token: str, error: Exception) -> wire.OutputDiagnostic:
    return {
        "kind": "operation_failure",
        "severity": "error",
        "message": f"{token}: {error}",
        "stage": "query",
        "failure_kind": "invalid_selection",
    }


def _pad_box_paint(
    styles: Mapping[str, Mapping[str, object]], override: object | None
) -> dict[str, dict[str, object]]:
    """A pad box's paint: the view's assembly HLR style, with a component's
    own override over it."""
    component_style = dict(styles.get("assembly_hlr", {}))
    own = getattr(override, "assembly_hlr", None)
    if own:
        component_style.update(own)
    return {"assembly_hlr": component_style}


def _query_failure(message: str) -> wire.BoardDiagnostic:
    return {
        "kind": "operation_failure",
        "severity": "error",
        "message": message,
        "stage": "query",
        "failure_kind": "invalid_selection",
    }
