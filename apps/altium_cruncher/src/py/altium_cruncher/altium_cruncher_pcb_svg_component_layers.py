"""Composable component illustrations and autodoc-fitted assembly designators.

Caches belong to an immutable board snapshot in an SVG job, shared by selected
variants and views. Native processes are scoped to materialization, while their
geometry and SVG results survive until the job ends. Population filtering happens
after artwork preparation.

On a panel (pcb-svg), each embedded board copy is drawn as its child board
draws itself, in the child's frame, and its repeat places the result: the
child's illustrations and designator fits are made once per child step and
side and placed at every copy (``pcb_svg_board_copies``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab_view_contracts.generated import FabComponent
    from .pcb_svg_frame import SvgFrame
    from altium_monkey.fab import FabView
    from .altium_cruncher_pcb_designator_pads import DesignatorPads
    from .altium_cruncher_pcb_svg_config import PcbSvgConfig
    from .pcb_svg_render_job import PcbSvgRenderJob
    from .pcb_svg_model_cache import PcbSvgModelCache
    from .pcb_svg_workers import PcbSvgNativeWorkers
    from .pcb_board_region_envelope_index import BoardRegionEnvelopeIndex
import json
import logging
import math
import xml.etree.ElementTree as ET

import geometer as g

from .altium_cruncher_pcb_illustration import (
    IllustrationJob,
    ComponentPlacement,
    IllustrationSymbol,
    PlacedIllustrations,
    Side,
)
from .pcb_illustration_body_inputs import (
    view_body_inputs,
)
from .pcb_svg_component_cache import ComponentArtworkCache
from .pcb_svg_helpers import COMPONENT_LAYER_IDS
from .pcb_illustration_model_geometry import IllustrationProjection
from .altium_cruncher_pcb_designator_layout import (
    fit_cutout_label,
    CcaComponentGeometry,
    CcaDesignatorFitSession,
    CcaDesignatorFit,
    fit_designator_to_geometry,
    normalize_designator_axis,
    _clear_designator_center,
)
from .altium_cruncher_pcb_svg_substrate import _BoardOpenSpaceIndex
from .pcb_board_occlusion import (
    BoardOcclusionDomain,
    board_occlusion_domain,
    view_open_space_index,
)
from .pcb_svg_view_profile import cutout_canvas_points
from .pcb_svg_board_copies import (
    BoardCopy,
    board_bodies,
    board_components,
    board_copies,
    component_face,
    copy_components,
    record_index,
    undo_placement,
)

SVG = "http://www.w3.org/2000/svg"
INKSCAPE = "http://www.inkscape.org/namespaces/inkscape"
_NM_PER_MIL = 25_400.0
log = logging.getLogger(__name__)


def _svg_text(element: ET.Element, *, short_empty_elements: bool = True) -> str:
    # Register at write time: ElementTree's prefix table is process-wide, and
    # other XML writers (IPC-2581, StackUpX) claim the default namespace too.
    ET.register_namespace("", SVG)
    ET.register_namespace("inkscape", INKSCAPE)
    return ET.tostring(
        element, encoding="unicode", short_empty_elements=short_empty_elements
    )


class ComponentLayerHost(Protocol):
    """What the component layers read from the view being rendered."""

    render_job: PcbSvgRenderJob
    config: PcbSvgConfig
    excluded_designators: frozenset[str]
    # The board's Fab view the components, bodies, models, board copies and
    # board openings are read from.
    query_view: FabView


@dataclass(frozen=True)
class ComponentLayer:
    svg: str
    metadata: dict
    bounds_mm: tuple[float, float, float, float] | None = None
    diagnostics: tuple[object, ...] = ()


@dataclass(frozen=True)
class _DesignatorPaint:
    color: str
    opacity: float
    stroke_color: str
    stroke_width_mm: float
    font_family: str = "sans-serif"
    font_weight: str = "700"


@dataclass(frozen=True)
class _DesignatorAnnotation:
    component_index: int
    designator: str
    geometry_source: str
    view_fit: CcaDesignatorFit


def _number(
    style: Mapping[str, object],
    name: str,
    default: float,
    *,
    minimum: float = 0,
    maximum: float = math.inf,
    positive: bool = False,
) -> float:
    value = style.get(name, default)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < minimum
        or value > maximum
        or (positive and value == 0)
    ):
        raise ValueError(f"Invalid component layer {name}: {value!r}")
    return float(value)


_VALID_ILLUSTRATION_LINE_MODES = frozenset({"lines", "arcs", "curves"})


def _illustration_line_mode(style: Mapping[str, object]) -> g.IllustrationLineModeC0:
    raw = style.get("line_mode", "arcs")
    if not isinstance(raw, str):
        raise ValueError(f"Invalid component layer line_mode: {raw!r}")
    normalized = raw.strip().lower()
    if normalized not in _VALID_ILLUSTRATION_LINE_MODES:
        raise ValueError(f"Invalid component layer line_mode: {raw!r}")
    return g.IllustrationLineModeC0(normalized)


def _layer(token: str, role: str) -> ET.Element:
    layer_id = COMPONENT_LAYER_IDS[token]
    display_name = token.replace("_", " ").title()
    return ET.Element(
        f"{{{SVG}}}g",
        {
            "id": f"layer-{layer_id}",
            "data-layer-id": str(layer_id),
            "data-layer-key": token,
            "data-layer-name": token,
            "data-layer-display-name": display_name,
            "data-layer-role": role,
        },
    )


def _component_attrs(
    ctx: SvgFrame,
    index: int | None,
    designator: str,
    side: Side,
    feature: str,
    element_id: str,
) -> dict[str, str]:
    attrs = {
        "id": element_id,
        "data-feature": feature,
        "data-component-designator": designator,
        "data-designator": designator,
        "data-side": side,
        f"{{{INKSCAPE}}}label": designator,
        "aria-label": f"{designator} {feature.replace('-', ' ')}",
    }
    if ctx.options.metadata and index is not None:
        attrs.update({"data-component-index": str(index), "data-component": designator})
        uid = ctx.component_uid_by_index.get(index)
        if uid:
            attrs["data-component-uid"] = uid
    return attrs


class _LazyGeometerClient:
    """Delay spawning a Geometer subprocess until a native call actually needs it."""

    def __init__(self) -> None:
        self._client: g.GeometerClient | None = None

    def __enter__(self) -> _LazyGeometerClient:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self._client is not None:
            self._client.__exit__(exc_type, exc, tb)
            self._client = None

    def __getattr__(self, name: str) -> object:
        if self._client is None:
            client = g.GeometerClient()
            client.__enter__()
            self._client = client
        return getattr(self._client, name)


@dataclass(frozen=True)
class _DesignatorVisibilityContext:
    """Pre-resolved visibility options for one side's assembly designators."""

    family_enabled: bool
    virtual_options: object | None = None


class ComponentLayerSession:
    def __init__(
        self,
        excluded_designators: frozenset[str] = frozenset(),
        *,
        cache: PcbSvgModelCache | None = None,
        workers: PcbSvgNativeWorkers | None = None,
        diagnostic_sink: Callable[..., object] | None = None,
    ) -> None:
        self.excluded_designators = excluded_designators
        self.job = None
        self.cache = cache
        self.workers = workers
        self.diagnostic_sink = diagnostic_sink
        self._reported_diagnostic_count = 0
        self._diagnosed_missing_populations: set[
            tuple[tuple[int, ...], frozenset[str]]
        ] = set()
        self.fit_session = CcaDesignatorFitSession()
        self._parts = {}
        self._collected_sides = set()
        self._placed = {}
        self._layers = {}
        self._selected = {}
        self._records = []  # Retain identities used by the per-job keys.
        self.layer_hits = 0
        self.last_cache_status = "none"

    def _ensure_illustration_job(
        self,
        client: g.GeometerClient,
        line_width: float,
        line_mode: g.IllustrationLineModeC0,
        arc_tolerance_mm: float,
        region_index: BoardRegionEnvelopeIndex | None,
        open_space_index: _BoardOpenSpaceIndex | None,
    ) -> IllustrationJob:
        if self.job is None:
            self.job = IllustrationJob(
                client,
                line_width_mm=line_width,
                line_mode=line_mode,
                arc_tolerance_mm=arc_tolerance_mm,
                cache=self.cache,
                emit_warnings=self.diagnostic_sink is None,
                region_index=region_index,
                open_space_index=open_space_index,
            )
        self.job.client = client
        self.job.line_width_mm = line_width
        self.job.line_mode = line_mode
        self.job.arc_tolerance_mm = arc_tolerance_mm
        self.job.region_index = region_index
        self.job.open_space_index = open_space_index
        return self.job

    def _collect_materialized_parts(
        self,
        job: IllustrationJob,
        query: FabView,
        side: Side,
        illustrate: bool,
        excluded: frozenset[str],
        model_bytes: Callable[[str], bytes],
        child: BoardCopy | None,
        parts_key: tuple[object, ...],
    ) -> tuple[list[ComponentPlacement], ComponentArtworkCache | None]:
        if self.cache is not None:
            bodies = view_body_inputs(query, model_bytes, child)
            artwork = ComponentArtworkCache(job, bodies, side, illustrate, excluded)
            job._suppress_collection_warnings = parts_key in self._collected_sides
            try:
                parts = job.collect_bodies(
                    bodies,
                    side=side,
                    excluded_designators=excluded,
                    workers=self.workers,
                    cached_bodies=artwork.load(),
                    capture_warnings=True,
                )
            finally:
                job._suppress_collection_warnings = False
            if parts_key not in self._collected_sides:
                self._records.append(query)
                self._collected_sides.add(parts_key)
            return parts, artwork
        if parts_key not in self._parts:
            self._records.append(query)
            log.info("Preparing %s component geometry", side)
            self._parts[parts_key] = job.collect_bodies(
                view_body_inputs(query, model_bytes, child),
                side=side,
                excluded_designators=excluded,
                workers=self.workers,
            )
        return self._parts[parts_key], None

    def _materialize(
        self,
        query: FabView,
        side: Side,
        line_width: float,
        illustrate: bool,
        region_index: BoardRegionEnvelopeIndex | None = None,
        open_space_index: _BoardOpenSpaceIndex | None = None,
        prewarm_opposite: bool = False,
        *,
        model_bytes: Callable[[str], bytes],
        child: BoardCopy | None = None,
        excluded: frozenset[str] | None = None,
        line_mode: g.IllustrationLineModeC0 = g.IllustrationLineModeC0.ARCS,
        arc_tolerance_mm: float = 0.005,
    ) -> PlacedIllustrations:
        """The board's placed illustrations on one side: of the bodies its
        Fab view ``query`` states, their models read by ``model_bytes``.
        With ``child``, a board copy, they are the copy's child board's, in
        the child's frame, with ``excluded`` designators left out in place
        of the session's."""
        identity: tuple[object, ...] = (id(query),) if child is None else (id(query), child.step)
        resolved_excluded = self.excluded_designators if excluded is None else excluded
        key = (*identity, side, line_width, line_mode.value, arc_tolerance_mm, illustrate)
        painted_key = (*identity, side, line_width, line_mode.value, arc_tolerance_mm, True)
        cached = self._placed.get(painted_key) or self._placed.get(key)
        if cached is not None:
            return cached
        with _LazyGeometerClient() as client:
            job = self._ensure_illustration_job(
                cast("g.GeometerClient", client),
                line_width,
                line_mode,
                arc_tolerance_mm,
                region_index,
                open_space_index,
            )
            parts, artwork = self._collect_materialized_parts(
                job, query, side, illustrate, resolved_excluded, model_bytes, child, (*identity, side)
            )
            log.info("Rendering %s component illustrations: %d components", side, len(parts))
            placed = job.render_many(
                parts,
                side=side,
                illustrate=illustrate,
                workers=self.workers,
                prewarm_opposite=prewarm_opposite,
            )
            if artwork is not None:
                artwork.store(placed)
            log.info("Completed %s component illustrations: %d/%d", side, len(placed), len(parts))
            log.debug(
                "Completed %s components: %d/%d (%d new, %d disk-cached illustrations in job)",
                side,
                len(placed),
                len(parts),
                job.counts["illustrations"],
                job.counts["illustration_disk_hits"],
            )
            self._flush_diagnostics()
        placed.sort(key=lambda item: -item[0].bounds[2] if side == "bottom" else item[0].bounds[5])
        self._placed[key] = placed
        return placed

    def _flush_diagnostics(self) -> None:
        if self.diagnostic_sink is None or self.job is None:
            return
        for diagnostic in self.job.diagnostics[self._reported_diagnostic_count :]:
            self.diagnostic_sink(
                code=diagnostic.code,
                category=diagnostic.category,
                producer=diagnostic.producer,
                message=diagnostic.message,
                component_designator=diagnostic.component_designator,
                body_index=diagnostic.body_index,
                model_identity=diagnostic.model_identity,
                detail=diagnostic.detail,
                occurrence_key=(
                    f"component:{diagnostic.component_designator or ''}:"
                    f"body:{diagnostic.body_index}:model:{diagnostic.model_identity or ''}:"
                    f"code:{diagnostic.code}"
                ),
                source_scoped=True,
            )
        self._reported_diagnostic_count = len(self.job.diagnostics)

    def _diagnose_missing_models(
        self, query: FabView, excluded_designators: frozenset[str]
    ) -> None:
        """Warn once per population of each fitted component with no 3D
        body, as the board's Fab view ``query`` states its components."""
        if self.diagnostic_sink is None:
            return
        population_key = ((id(query),), excluded_designators)
        if population_key in self._diagnosed_missing_populations:
            return
        self._diagnosed_missing_populations.add(population_key)
        for index, designator, has_body in _components_with_bodies(query):
            if not designator or designator in excluded_designators or has_body:
                continue
            self.diagnostic_sink(
                code="missing-renderable-model",
                category="missing_model",
                producer="altium-cruncher",
                message=f"{designator}: fitted component has no renderable 3D model",
                component_designator=designator,
                occurrence_key=f"component:{index}:{designator}:missing-renderable-model",
                source_scoped=True,
            )

    def _build_component_layer(
        self,
        renderer: ComponentLayerHost,
        ctx: SvgFrame,
        pcbdoc: AltiumPcbDoc,
        token: str,
        side: Side,
        illustrated: bool,
        tokens: Sequence[str],
        style: Mapping[str, object],
        illustration_style: Mapping[str, object],
        width: float,
        line_mode: g.IllustrationLineModeC0,
        arc_tolerance_mm: float,
        obstacles: tuple[tuple[float, float, float, float], ...],
    ) -> ComponentLayer:
        source = renderer.render_job.geometry_source(pcbdoc)
        query = renderer.query_view
        painted = bool(
            f"ILLUSTRATION_{side.upper()}" in tokens
            and illustration_style.get("enabled", True)
        )
        region_index = renderer.render_job.board_region_envelopes(query, source)
        prewarm = _configured_illustration_sides(renderer) == {"top", "bottom"}
        placed = self._materialize(
            query,
            side,
            width,
            illustrated or painted,
            region_index,
            view_open_space_index(query, side, region_index),
            prewarm,
            model_bytes=_host_model_bytes(renderer),
            line_mode=line_mode,
            arc_tolerance_mm=arc_tolerance_mm,
        )
        copies = self._copy_artwork(
            renderer,
            query,
            side,
            width,
            illustrated or painted,
            prewarm,
            line_mode=line_mode,
            arc_tolerance_mm=arc_tolerance_mm,
        )
        if illustrated:
            return self._illustrations(
                ctx,
                placed,
                token,
                side,
                style,
                _occlusion_domain(
                    renderer,
                    ctx,
                    side,
                    [*placed, *(each for copy in copies for each in copy.placed)],
                ),
                copies,
            )
        return self._designators(
            renderer, ctx, placed, token, side, style, obstacles, copies=copies
        )

    def render(
        self,
        renderer: ComponentLayerHost,
        ctx: SvgFrame,
        pcbdoc: AltiumPcbDoc,
        token: str,
        tokens: Sequence[str],
        styles: dict[str, dict[str, object]],
    ) -> ComponentLayer:
        query = renderer.query_view
        side: Side = "bottom" if token.endswith("BOTTOM") else "top"
        illustrated = token.startswith("ILLUSTRATION_")
        illustration_style = styles.get("illustration", {})
        style = illustration_style if illustrated else styles.get("assembly_designators", {})
        width = _number(illustration_style, "line_width_mm", 0.025, positive=True)
        line_mode = _illustration_line_mode(illustration_style)
        arc_tolerance_mm = _number(
            illustration_style, "arc_tolerance_mm", 0.005, minimum=1e-6, maximum=1.0
        )
        if not style.get("enabled", True):
            self.last_cache_status = "disabled"
            return ComponentLayer("", {})
        if illustrated:
            self._diagnose_missing_models(query, renderer.excluded_designators)
        obstacles = (
            cutout_label_obstacles(ctx, styles, query)
            if "BOARD_CUTOUTS" in tokens
            else ()
        )
        key = (
            id(query),
            token,
            ctx.min_x_mils,
            ctx.max_y_mils,
            ctx.width_mm,
            ctx.height_mm,
            ctx.options.mirror,
            ctx.options.metadata,
            width,
            line_mode.value,
            arc_tolerance_mm,
            json.dumps(style, sort_keys=True),
            obstacles,
            json.dumps(
                {k: v.to_dict() for k, v in renderer.config.components.items()},
                sort_keys=True,
            ),
            renderer.config.assembly.designator_color,
        )
        if key in self._layers:
            self.layer_hits += 1
            self.last_cache_status = "hit"
        else:
            self._layers[key] = self._build_component_layer(
                renderer,
                ctx,
                pcbdoc,
                token,
                side,
                illustrated,
                tokens,
                style,
                illustration_style,
                width,
                line_mode,
                arc_tolerance_mm,
                obstacles,
            )
            self.last_cache_status = "built"
        return self._population_layer(key, renderer.excluded_designators, ctx)

    def _copy_artwork(
        self,
        renderer: ComponentLayerHost,
        query: FabView,
        side: Side,
        width: float,
        illustrate: bool,
        prewarm_opposite: bool,
        *,
        line_mode: g.IllustrationLineModeC0 = g.IllustrationLineModeC0.ARCS,
        arc_tolerance_mm: float = 0.005,
    ) -> tuple[_CopyArtwork, ...]:
        """Each board copy's drawings on one panel side, in copy order. A
        copy shows its child's side that faces the panel's (the other one
        where it is mirrored); the child's illustrations of that side are
        made once per child step, from the child board's own regions and
        openings, and no designator is left out of them: a copy's
        components stay fitted."""
        copies = board_copies(query)
        if not copies:
            return ()
        drawn: dict[tuple[str, Side], PlacedIllustrations] = {}
        artwork: list[_CopyArtwork] = []
        for copy in copies:
            # The child board's own view (``child(step)``), which the panel's
            # view reads once for every copy of the step.
            child = query.child(copy.step)
            if child is None:
                continue
            child_side = copy.child_side(side)
            key = copy.step, child_side
            if key not in drawn:
                region_index = renderer.render_job.board_region_envelopes(child)
                drawn[key] = self._materialize(
                    query,
                    child_side,
                    width,
                    illustrate,
                    region_index,
                    view_open_space_index(child, child_side, region_index),
                    prewarm_opposite,
                    model_bytes=_host_model_bytes(renderer, copy.step),
                    child=copy,
                    excluded=frozenset(),
                    line_mode=line_mode,
                    arc_tolerance_mm=arc_tolerance_mm,
                )
            artwork.append(
                _CopyArtwork(
                    copy,
                    child_side,
                    drawn[key],
                    _copy_designator_parts(
                        query, copy, renderer.render_job.designator_pads(query)
                    ),
                )
            )
        return tuple(artwork)

    def _population_layer(
        self,
        key: tuple,
        excluded: frozenset[str],
        ctx: SvgFrame,
    ) -> ComponentLayer:
        selected_key = key, excluded
        if not excluded:
            return self._layers[key]
        if selected_key not in self._selected:
            self._selected[selected_key] = _select_population(
                self._layers[key], excluded, ctx
            )
            if self.last_cache_status == "hit":
                self.last_cache_status = "assembled"
        return self._selected[selected_key]

    def _illustrations(
        self,
        ctx: SvgFrame,
        placed: PlacedIllustrations,
        token: str,
        side: Side,
        style: Mapping[str, object],
        occlusion_domain: BoardOcclusionDomain | None,
        copies: Sequence[_CopyArtwork] = (),
    ) -> ComponentLayer:
        """The side's illustrations: the board's own, then each board
        copy's, its child's placed by the copy, sharing the symbols."""
        opacity = _number(style, "opacity", 1, maximum=1)
        layer = _layer(token, "illustration")
        layer.set("opacity", f"{opacity:g}")
        definitions = ET.SubElement(layer, f"{{{SVG}}}defs")
        ids: dict[tuple[str, str, str, str, bool], str] = {}
        aperture_ids: dict[tuple[str, str, str, str, bool], str] = {}
        entries = []
        bounds = []
        mask_extent = _illustration_mask_extent(ctx, placed, copies)
        drawn: list[tuple[ComponentPlacement, IllustrationSymbol, BoardCopy | None]] = [
            (part, symbol, None) for part, symbol in placed
        ]
        drawn.extend(
            (part, symbol, copy.copy) for copy in copies for part, symbol in copy.placed
        )
        board_mask_id = f"{token.lower()}-board-occlusion"
        aperture_mask_id = f"{token.lower()}-open-space"
        if occlusion_domain is not None:
            definitions.append(
                occlusion_domain.mask_element(ctx, board_mask_id, extent=mask_extent)
            )
            definitions.append(
                occlusion_domain.mask_element(
                    ctx, aperture_mask_id, extent=mask_extent, complement=True
                )
            )
        for ordinal, (part, symbol, copy) in enumerate(drawn):
            instance_opacity = _illustration_instance_opacity(part)
            symbol_id = _surface_symbol_definition(
                definitions,
                ids,
                aperture_ids,
                token,
                symbol,
                opaque_paint=instance_opacity < 1,
            )
            aperture_symbol_id = _aperture_symbol_definition(
                definitions,
                ids,
                aperture_ids,
                token,
                symbol,
                opaque_paint=instance_opacity < 1,
            )
            entry, instance_bounds = _append_illustration_instance(
                ctx,
                layer,
                part,
                symbol_id,
                aperture_symbol_id,
                token,
                side,
                board_mask_id,
                aperture_mask_id,
                ordinal,
                instance_opacity,
                copy,
            )
            entries.append(entry)
            bounds.append(instance_bounds)
        combined = (
            (
                min(b[0] for b in bounds),
                min(b[1] for b in bounds),
                max(b[2] for b in bounds),
                max(b[3] for b in bounds),
            )
            if bounds
            else None
        )
        return ComponentLayer(
            _svg_text(layer),
            dict(
                token=token,
                group_id=layer.get("id"),
                side=side,
                instances=entries,
                unique_symbols=len(ids) + len(aperture_ids),
            ),
            combined,
        )

    def _designator_paint(
        self, renderer: ComponentLayerHost, style: Mapping[str, object]
    ) -> _DesignatorPaint:
        return _DesignatorPaint(
            str(style.get("color") or renderer.config.assembly.designator_color),
            _number(style, "opacity", 1, maximum=1),
            str(style.get("stroke_color") or "#FFFFFF"),
            _number(style, "stroke_width_mm", 0),
            str(style.get("font_family") or "sans-serif"),
            str(style.get("font_weight") or "700"),
        )

    def _fit_part_designator(
        self,
        renderer: ComponentLayerHost,
        ctx: SvgFrame,
        part: _DesignatorPart,
        side: Side,
        models: dict[int, tuple[ComponentPlacement, IllustrationSymbol]],
        obstacles: Sequence[tuple[float, float, float, float]],
        *,
        fill: float,
        minimum: float,
        maximum: float,
        oblique_min_aspect: float,
        vis_diagnostics: object,
        vis_ctx: _DesignatorVisibilityContext,
    ) -> _DesignatorAnnotation | None:
        designator = self._visible_designator(
            renderer, part, side, diagnostics=vis_diagnostics, vis_ctx=vis_ctx
        )
        if designator is None:
            return None
        selected = self._designator_geometry(part, designator, side, models)
        if selected is None:
            return None
        geometry, source = selected
        fit = fit_designator_to_geometry(
            designator,
            geometry,
            fill_ratio=fill,
            maximum_font_size_mm=maximum,
            auto_base_rotation_degrees=-part.rotation_degrees,
            oblique_min_aspect_ratio=oblique_min_aspect,
            session=self.fit_session,
        )
        if fit is None or fit.font_size_mm < minimum:
            return None
        center, rotation = _designator_view_position(
            ctx, designator, geometry, fit, obstacles
        )
        return _DesignatorAnnotation(
            component_index=part.index,
            designator=designator,
            geometry_source=source,
            view_fit=replace(fit, center_mm=center, rotation_degrees=rotation),
        )

    def _designators(
        self,
        renderer: ComponentLayerHost,
        ctx: SvgFrame,
        placed: PlacedIllustrations,
        token: str,
        side: Side,
        style: Mapping[str, object],
        obstacles: Sequence[tuple[float, float, float, float]],
        *,
        copies: Sequence[_CopyArtwork] = (),
    ) -> ComponentLayer:
        """The side's designators: the board's own, then each board copy's,
        fitted in the child's frame as the child fits them and placed by
        the copy."""
        fill = _number(style, "fill_ratio", 0.8, maximum=1, positive=True)
        minimum = _number(style, "min_font_size_mm", 0)
        maximum = _number(style, "max_font_size_mm", 2.5, positive=True)
        oblique_min_aspect = max(
            1.0, _number(style, "oblique_min_aspect_ratio", 1.2, positive=True)
        )
        paint = self._designator_paint(renderer, style)
        layer = _layer(token, "annotation")
        entries: list[dict[str, object]] = []
        models = {
            part.component_index: (part, symbol)
            for part, symbol in placed
            if part.component_index is not None
        }
        from altium_monkey.fab.virtual import VirtualDiagnosticCollector
        from .pcb_svg_helpers import fab_diagnostics_to_wire

        vis_diagnostics = VirtualDiagnosticCollector()
        vis_ctx = self._designator_visibility_context(renderer)
        for part in _designator_parts(renderer, side):
            annotation = self._fit_part_designator(
                renderer,
                ctx,
                part,
                side,
                models,
                obstacles,
                fill=fill,
                minimum=minimum,
                maximum=maximum,
                oblique_min_aspect=oblique_min_aspect,
                vis_diagnostics=vis_diagnostics,
                vis_ctx=vis_ctx,
            )
            if annotation is not None:
                entries.append(
                    _append_designator(layer, ctx, token, side, annotation, paint)
                )
        for artwork in copies:
            entries.extend(
                self._copy_designators(
                    artwork,
                    layer,
                    ctx,
                    token,
                    side,
                    paint,
                    obstacles,
                    fill=fill,
                    minimum=minimum,
                    maximum=maximum,
                    oblique_min_aspect=oblique_min_aspect,
                )
            )
        return ComponentLayer(
            _svg_text(layer, short_empty_elements=False),
            dict(token=token, group_id=layer.get("id"), side=side, instances=entries),
            diagnostics=fab_diagnostics_to_wire(
                vis_diagnostics.to_tuple(), layer_token=token
            ),
        )

    def _copy_designators(
        self,
        artwork: _CopyArtwork,
        layer: ET.Element,
        ctx: SvgFrame,
        token: str,
        side: Side,
        paint: _DesignatorPaint,
        obstacles: Sequence[tuple[float, float, float, float]],
        *,
        fill: float,
        minimum: float = 0.0,
        maximum: float,
        oblique_min_aspect: float = 1.2,
    ) -> list[dict[str, object]]:
        """One board copy's designators: each fitted to its child-frame
        model outline or pads as the child fits it, then placed by the
        copy. The view's per-designator overrides and left-out designators
        name the board's own components, so a copy's are all shown."""
        models = {
            part.component_index: (part, symbol)
            for part, symbol in artwork.placed
            if part.component_index is not None
        }
        entries = []
        for part in artwork.parts:
            if part.side != artwork.side or not part.designator:
                continue
            selected = self._designator_geometry(
                part, part.designator, artwork.side, models
            )
            if selected is None:
                continue
            geometry, source = selected
            fit = fit_designator_to_geometry(
                part.designator,
                geometry,
                fill_ratio=fill,
                maximum_font_size_mm=maximum,
                auto_base_rotation_degrees=-part.rotation_degrees,
                oblique_min_aspect_ratio=oblique_min_aspect,
                session=self.fit_session,
            )
            if fit is None or fit.font_size_mm < minimum:
                continue
            placed_fit, placed_geometry = _copy_fit(artwork.copy, fit, geometry)
            center, rotation = _designator_view_position(
                ctx, part.designator, placed_geometry, placed_fit, obstacles
            )
            annotation = _DesignatorAnnotation(
                component_index=part.index,
                designator=part.designator,
                geometry_source=source,
                view_fit=replace(fit, center_mm=center, rotation_degrees=rotation),
            )
            entries.append(
                _append_designator(
                    layer, ctx, token, side, annotation, paint, artwork.copy
                )
            )
        return entries

    def _designator_visibility_context(
        self, renderer: ComponentLayerHost
    ) -> _DesignatorVisibilityContext:
        """Resolve virtual visibility policy once per side instead of per component."""
        from .altium_cruncher_pcb_svg_config import pcb_svg_virtual_family_enabled
        from .pcb_svg_virtual_options import resolve_pcb_svg_virtual_settings
        from .virtual_layers_config import build_virtual_layer_options

        if not pcb_svg_virtual_family_enabled(renderer.config, "assembly_designators"):
            return _DesignatorVisibilityContext(family_enabled=False)
        v_settings = resolve_pcb_svg_virtual_settings(renderer.config)
        v_opts = build_virtual_layer_options(
            v_settings, excluded_designators=self.excluded_designators
        )
        if v_opts.parameter_source == "pcb_then_schematic":
            renderer.render_job.ensure_schematic_params(renderer.query_view)
        return _DesignatorVisibilityContext(family_enabled=True, virtual_options=v_opts)

    def _fab_designator_visible(
        self,
        renderer: ComponentLayerHost,
        fab_comp: FabComponent,
        diagnostics: object | None,
        vis_ctx: _DesignatorVisibilityContext | None,
    ) -> bool:
        from altium_monkey.fab.virtual import (
            VirtualDiagnosticCollector,
            lookup_designator_override,
            resolve_component_visibility,
        )

        ctx = vis_ctx or self._designator_visibility_context(renderer)
        if not ctx.family_enabled or ctx.virtual_options is None:
            return False
        v_opts = ctx.virtual_options
        ad_opts = v_opts.assembly_designators  # type: ignore[attr-defined]
        collector = (
            diagnostics if isinstance(diagnostics, VirtualDiagnosticCollector) else None
        )
        return resolve_component_visibility(
            fab_comp,
            "assembly_designator",
            v_opts.visibility,  # type: ignore[attr-defined]
            override=lookup_designator_override(ad_opts.overrides, fab_comp),
            visibility_mode=ad_opts.visibility_mode,
            view=renderer.query_view,
            parameter_source=v_opts.parameter_source,  # type: ignore[attr-defined]
            collector=collector,
        )

    def _visible_designator(
        self,
        renderer: ComponentLayerHost,
        component: _DesignatorPart,
        side: Side,
        *,
        diagnostics: object | None = None,
        vis_ctx: _DesignatorVisibilityContext | None = None,
    ) -> str | None:
        if component.side != side:
            return None
        designator = component.designator
        if not designator or designator in self.excluded_designators:
            return None
        if component.fab_component is not None:
            if not self._fab_designator_visible(
                renderer,
                cast("FabComponent", component.fab_component),
                diagnostics,
                vis_ctx,
            ):
                return None
            return designator
        override = renderer.config.components.get(designator)
        return None if (override and override.show_designator is False) else designator

    def _designator_geometry(
        self,
        component: _DesignatorPart,
        designator: str,
        side: Side,
        models: dict[int, tuple[ComponentPlacement, IllustrationSymbol]],
    ) -> tuple[CcaComponentGeometry, str] | None:
        index = component.index
        if index in models:
            part, symbol = models[index]
            segments = tuple(
                tuple(
                    (x + part.anchor_mm[0], y - part.anchor_mm[1]) for x, y in segment
                )
                for segment in symbol.outline_segments_mm
            )
            if not segments:
                job = self.job
                if job is None:
                    raise RuntimeError("component geometry was not materialized")
                job.warn(
                    f"{designator}: no model outline for designator; omitted",
                    code="missing-model-outline",
                    category="geometer_geometry",
                    component_designator=designator,
                )
                self._flush_diagnostics()
                return None
            xs, ys = zip(*(point for segment in segments for point in segment))
            geometry = CcaComponentGeometry(
                (min(xs), min(ys), max(xs), max(ys)), segments
            )
            source = "model"
        else:
            geometry = component.pads()
            source = "pads"
            if component.has_body and self.job is not None:
                # An attached model that gave no illustration (missing,
                # unreadable or beyond Geometer) leaves the designator on the
                # pads, never silently: the job warns once per component.
                fate = (
                    "fitted to its pads"
                    if geometry is not None
                    else "omitted (no pads)"
                )
                self.job.warn(
                    f"{designator}: its 3D model gives no illustration; "
                    f"designator {fate}",
                    code="designator-without-model-illustration",
                    category="geometer_geometry",
                    component_designator=designator,
                )
                self._flush_diagnostics()
            if geometry is None:
                return None
        return geometry, source


@dataclass(frozen=True)
class _DesignatorPart:
    """One component as its assembly designator reads it: its record index,
    designator, placement side and turn, whether it owns a 3D body, and its
    pads' geometry on the drawn side."""

    index: int
    designator: str
    side: str
    rotation_degrees: float
    has_body: bool
    pads: Callable[[], CcaComponentGeometry | None]
    fab_component: object | None = None


def _designator_parts(
    renderer: ComponentLayerHost, side: Side
) -> list[_DesignatorPart]:
    """The board's components for their designators, in record order, as
    the board's Fab view states them: the board's own components, their
    side, designator and turn, whether they own a body, and their pads as
    the job's reader reads them."""
    query = renderer.query_view
    pads = renderer.render_job.designator_pads(query)
    owners = {
        each.component.id for each in board_bodies(query) if each.component is not None
    }
    parts = [
        _DesignatorPart(
            record_index(component),
            component.designator,
            component_face(component),
            component.rotation / 1000.0,
            component.id in owners,
            partial(pads.geometry, component, side),
            component,
        )
        for component in board_components(query)
    ]
    parts.sort(key=lambda part: part.index)
    return parts


@dataclass(frozen=True)
class _CopyArtwork:
    """One board copy's drawings on one panel side: the copy, its child's
    side that shows there, the child's placed illustrations of that side
    and the child's components as its designators read them, in the
    child's frame."""

    copy: BoardCopy
    side: Side
    placed: PlacedIllustrations
    parts: tuple[_DesignatorPart, ...]


def _copy_designator_parts(
    query: FabView, copy: BoardCopy, pads: DesignatorPads
) -> tuple[_DesignatorPart, ...]:
    """A board copy's components for their designators, as the child's
    own are read (``_designator_parts``) and in the child's record order:
    each restated in the child's frame, its pads mapped back there from the
    panel, whose layers their lands are on."""
    undo = undo_placement(copy)
    owners = {
        body.component
        for body in query.bodies()
        if body.copy == copy.id and isinstance(body.component, str)
    }
    parts = [
        _DesignatorPart(
            record_index(component),
            component.designator,
            component_face(component),
            component.rotation / 1000.0,
            panel.id in owners,
            partial(
                pads.geometry,
                panel,
                component.side,
                undo,
                copy.child_side(component.side),
            ),
        )
        for panel, component in copy_components(query, copy)
    ]
    parts.sort(key=lambda part: part.index)
    return tuple(parts)


def _copy_fit(
    copy: BoardCopy, fit: CcaDesignatorFit, geometry: CcaComponentGeometry
) -> tuple[CcaDesignatorFit, CcaComponentGeometry]:
    """A child-frame designator fit as the copy places it on the panel: its
    centre (board mm, Y down) placed by the copy, its turn as the copy turns
    the child's Y-down frame, and the box of its geometry's placed corners."""

    def place(x_mm: float, y_mm: float) -> tuple[float, float]:
        x_mils, y_mils = copy.panel_mils(x_mm * 1e6, -y_mm * 1e6)
        return x_mils * 0.0254, -y_mils * 0.0254

    left, top, right, bottom = geometry.bounds_mm
    xs, ys = zip(*(place(x, y) for x in (left, right) for y in (top, bottom)))
    return (
        replace(
            fit,
            center_mm=place(*fit.center_mm),
            rotation_degrees=copy.svg_rotation(fit.rotation_degrees),
        ),
        CcaComponentGeometry(
            (min(xs), min(ys), max(xs), max(ys)), (), geometry.bounds_kind
        ),
    )


def _host_model_bytes(
    renderer: ComponentLayerHost, step: str | None = None
) -> Callable[[str], bytes]:
    """A stated model's bytes by id, from the job's one read of each model
    of the view's board, or of the child board of the child step ``step``
    names (``PcbSvgRenderJob.overlay_model_bytes``), made on first use."""

    def read(model: str) -> bytes:
        return renderer.render_job.overlay_model_bytes(renderer.query_view, step, model)

    return read


def _components_with_bodies(query: FabView) -> list[tuple[int, str, bool]]:
    """Each component's record index and designator, and whether it owns a
    3D body, in record order, as the board's Fab view states the board's
    own components."""
    owners = {
        each.component.id for each in board_bodies(query) if each.component is not None
    }
    stated = [
        (record_index(component), component.designator, component.id in owners)
        for component in board_components(query)
    ]
    stated.sort(key=lambda item: item[0])
    return stated


def _occlusion_domain(
    renderer: ComponentLayerHost,
    ctx: SvgFrame,
    side: Side,
    placed: PlacedIllustrations,
) -> BoardOcclusionDomain | None:
    """Only aperture projections need the board visibility masks."""
    if all(symbol.aperture is None for _part, symbol in placed):
        return None
    return board_occlusion_domain(renderer.query_view, ctx, side)


def _configured_illustration_sides(
    renderer: ComponentLayerHost,
) -> set[str]:
    return {
        "bottom" if layer.endswith("BOTTOM") else "top"
        for view in renderer.config.enabled_views()
        for layer in (view.layers or ())
        if layer.startswith("ILLUSTRATION_")
    }


def _designator_view_position(
    ctx: SvgFrame,
    designator: str,
    geometry: CcaComponentGeometry,
    fit: CcaDesignatorFit,
    obstacles: Sequence[tuple[float, float, float, float]],
) -> tuple[tuple[float, float], float]:
    # Fit in source Y-down coordinates, then apply autodoc's reflected
    # center/angle and cutout-clearance rules in displayed coordinates.
    origin_x, origin_y = ctx.min_x_mils * 0.0254, -ctx.max_y_mils * 0.0254

    def view_x(x: float) -> float:
        x -= origin_x
        return ctx.width_mm - x if ctx.options.mirror else x

    rotation = normalize_designator_axis(
        180 - fit.rotation_degrees if ctx.options.mirror else fit.rotation_degrees
    )
    left, top, right, bottom = geometry.bounds_mm
    center = _clear_designator_center(
        designator,
        center=(view_x(fit.center_mm[0]), fit.center_mm[1] - origin_y),
        font_size=fit.font_size_mm,
        rotation=rotation,
        component_bounds=(
            min(view_x(left), view_x(right)),
            top - origin_y,
            max(view_x(left), view_x(right)),
            bottom - origin_y,
        ),
        obstacles=obstacles,
    )
    return center, rotation


def _append_designator(
    layer: ET.Element,
    ctx: SvgFrame,
    token: str,
    side: Side,
    annotation: _DesignatorAnnotation,
    paint: _DesignatorPaint,
    copy: BoardCopy | None = None,
) -> dict[str, object]:
    """One designator's text. A board copy's is named by the copy and its
    component's record index on the child, and states no panel index."""
    index, designator, source = (
        annotation.component_index,
        annotation.designator,
        annotation.geometry_source,
    )
    center, rotation = (
        annotation.view_fit.center_mm,
        annotation.view_fit.rotation_degrees,
    )
    font_size_mm = annotation.view_fit.font_size_mm
    color, opacity = paint.color, paint.opacity
    stroke_color, stroke_width = paint.stroke_color, paint.stroke_width_mm
    x, y = center
    if copy is None:
        group_id = f"{token.lower()}-component-{index}"
        attrs = _component_attrs(
            ctx, index, designator, side, "assembly-designator", group_id
        )
    else:
        group_id = f"{token.lower()}-copy-{copy.token}-component-{index}"
        attrs = _component_attrs(
            ctx, None, designator, side, "assembly-designator", group_id
        )
        attrs["data-copy"] = copy.id
    attrs["data-geometry-source"] = source
    group = ET.SubElement(layer, f"{{{SVG}}}g", attrs)
    # Counter the outer scene reflection; text coordinates above already
    # describe the displayed view. This keeps arbitrary angles readable.
    if ctx.options.mirror:
        group.set("transform", f"translate({ctx.width_mm:.12g} 0) scale(-1 1)")
    text = ET.SubElement(
        group,
        f"{{{SVG}}}text",
        {
            "x": f"{x:.12g}",
            "y": f"{y:.12g}",
            "transform": f"rotate({rotation:.12g} {x:.12g} {y:.12g})",
            "text-anchor": "middle",
            "dominant-baseline": "central",
            "font-size": f"{font_size_mm:.12g}",
            "font-family": paint.font_family,
            "font-weight": paint.font_weight,
            "fill": color,
            "opacity": f"{opacity:g}",
            "stroke": "none",
        },
    )
    text.text = designator
    if stroke_width > 0:
        text.attrib.update(
            {
                "stroke": stroke_color,
                "stroke-width": f"{stroke_width:g}",
                "stroke-linejoin": "round",
                "paint-order": "stroke fill",
            }
        )
    entry: dict[str, object] = dict(
        group_id=group_id,
        component_index=index if copy is None else None,
        designator=designator,
        geometry_source=source,
        center_view_mm=center,
        font_size_mm=font_size_mm,
        rotation_degrees=rotation,
    )
    if copy is not None:
        entry.update(copy=copy.id, copy_index=index)
    return entry


def _illustration_mask_extent(
    ctx: SvgFrame,
    placed: PlacedIllustrations,
    copies: Sequence[_CopyArtwork] = (),
) -> tuple[float, float, float, float]:
    """Cover the board canvas and every projected component overhang, the
    board copies' as they are placed."""

    left, top, right, bottom = 0.0, 0.0, ctx.width_mm, ctx.height_mm
    for part, symbol in placed:
        source_bounds = symbol.aperture_source_bounds_mm or symbol.source_bounds_mm
        low_x, low_y, _, high_x, high_y, _ = source_bounds or part.bounds
        x = ctx.x_to_svg(part.anchor_mm[0] / 0.0254)
        y = ctx.y_to_svg(part.anchor_mm[1] / 0.0254)
        left = min(left, x + low_x)
        top = min(top, y - high_y)
        right = max(right, x + high_x)
        bottom = max(bottom, y - low_y)
    for artwork in copies:
        for part, symbol in artwork.placed:
            source_bounds = symbol.aperture_source_bounds_mm or symbol.source_bounds_mm
            low_x, low_y, _, high_x, high_y, _ = source_bounds or part.bounds
            box = _copy_box(ctx, artwork.copy, part, (low_x, low_y, high_x, high_y))
            left, top = min(left, box[0]), min(top, box[1])
            right, bottom = max(right, box[2]), max(bottom, box[3])
    padding = 0.1
    left -= padding
    top -= padding
    return left, top, right - left + padding, bottom - top + padding


def _surface_symbol_definition(
    definitions: ET.Element,
    ids: dict[tuple[str, str, str, str, bool], str],
    aperture_ids: Mapping[tuple[str, str, str, str, bool], str],
    token: str,
    symbol: IllustrationSymbol,
    *,
    opaque_paint: bool,
) -> str | None:
    del aperture_ids  # Keep both symbol registries explicit at the call site.
    if not symbol.svg:
        return None
    key = _projection_definition_key(symbol, opaque_paint=opaque_paint)
    symbol_id = ids.get(key)
    if symbol_id is None:
        symbol_id = f"{token.lower()}-symbol-{len(ids)}"
        ids[key] = symbol_id
        definitions.append(symbol.group(symbol_id, opaque_paint=opaque_paint))
    return symbol_id


def _aperture_symbol_definition(
    definitions: ET.Element,
    ids: Mapping[tuple[str, str, str, str, bool], str],
    aperture_ids: dict[tuple[str, str, str, str, bool], str],
    token: str,
    symbol: IllustrationSymbol,
    *,
    opaque_paint: bool,
) -> str | None:
    del ids  # Keep both symbol registries explicit at the call site.
    if symbol.aperture is None:
        return None
    key = _projection_definition_key(symbol.aperture, opaque_paint=opaque_paint)
    symbol_id = aperture_ids.get(key)
    if symbol_id is None:
        symbol_id = f"{token.lower()}-aperture-symbol-{len(aperture_ids)}"
        aperture_ids[key] = symbol_id
        definitions.append(symbol.aperture_group(symbol_id, opaque_paint=opaque_paint))
    return symbol_id


def _projection_definition_key(
    projection: IllustrationProjection, *, opaque_paint: bool
) -> tuple[str, str, str, str, bool]:
    """Identify only inputs that affect an emitted SVG symbol definition."""

    return (
        projection.svg,
        f"{projection.x_mm:.12g}",
        f"{projection.y_mm:.12g}",
        f"{projection.mm_per_unit:.12g}",
        opaque_paint,
    )


def _illustration_placement_transform(
    ctx: SvgFrame, part: ComponentPlacement, copy: BoardCopy | None
) -> tuple[float, float, str]:
    if copy is None:
        x = ctx.x_to_svg(part.anchor_mm[0] / 0.0254)
        y = ctx.y_to_svg(part.anchor_mm[1] / 0.0254)
        return x, y, f"translate({x:.12g} {y:.12g})"
    x, y = _copy_anchor_svg(ctx, copy, part)
    transform = f"translate({x:.12g} {y:.12g})"
    rotation = copy.svg_rotation(0.0)
    if rotation:
        transform += f" rotate({rotation:.12g})"
    if copy.svg_reflects:
        transform += " scale(1 -1)"
    return x, y, transform


def _append_illustration_uses(
    group: ET.Element,
    transform: str,
    symbol_id: str | None,
    aperture_symbol_id: str | None,
    board_mask_id: str,
    aperture_mask_id: str,
) -> None:
    if aperture_symbol_id is not None:
        aperture_branch = ET.SubElement(
            group,
            f"{{{SVG}}}g",
            {
                "mask": f"url(#{aperture_mask_id})",
                "data-visibility-domain": "aperture",
            },
        )
        ET.SubElement(
            aperture_branch,
            f"{{{SVG}}}use",
            {"href": "#" + aperture_symbol_id, "transform": transform},
        )
    if symbol_id is None:
        return
    surface_attrs = {"href": "#" + symbol_id, "transform": transform}
    if aperture_symbol_id is not None:
        surface_branch = ET.SubElement(
            group,
            f"{{{SVG}}}g",
            {
                "mask": f"url(#{board_mask_id})",
                "data-visibility-domain": "board-surface",
            },
        )
    else:
        surface_branch = group
        surface_attrs["data-visibility-domain"] = "board-surface"
    ET.SubElement(surface_branch, f"{{{SVG}}}use", surface_attrs)


def _illustration_instance_bounds(
    ctx: SvgFrame,
    part: ComponentPlacement,
    x: float,
    y: float,
    copy: BoardCopy | None,
) -> tuple[float, float, float, float]:
    low_x, low_y, _, high_x, high_y, _ = part.bounds
    if copy is None:
        left, right = x + low_x - 0.1, x + high_x + 0.1
        top, bottom = y - high_y - 0.1, y - low_y + 0.1
    else:
        left, top, right, bottom = _copy_box(
            ctx, copy, part, (low_x, low_y, high_x, high_y)
        )
        left, top, right, bottom = left - 0.1, top - 0.1, right + 0.1, bottom + 0.1
    if ctx.options.mirror:
        left, right = ctx.width_mm - right, ctx.width_mm - left
    return left, top, right, bottom


def _append_illustration_instance(
    ctx: SvgFrame,
    layer: ET.Element,
    part: ComponentPlacement,
    symbol_id: str | None,
    aperture_symbol_id: str | None,
    token: str,
    side: Side,
    board_mask_id: str,
    aperture_mask_id: str,
    ordinal: int,
    instance_opacity: float,
    copy: BoardCopy | None = None,
) -> tuple[dict[str, object], tuple[float, float, float, float]]:
    """One placed illustration. A board copy's is its child's placement,
    in the child's frame, placed by the copy: its symbol turned and
    reflected as the copy turns and mirrors the child's SVG frame."""
    x, y, transform = _illustration_placement_transform(ctx, part, copy)
    identity = (
        part.component_index
        if part.component_index is not None
        else f"free-{part.bodies[0]['index']}"
    )
    group_id = (
        f"{token.lower()}-component-{identity}"
        if copy is None
        else f"{token.lower()}-copy-{copy.token}-component-{identity}"
    )
    attrs = _component_attrs(
        ctx,
        part.component_index if copy is None else None,
        part.designator,
        side,
        "component-illustration",
        group_id,
    )
    if copy is not None:
        attrs["data-copy"] = copy.id
    if ctx.options.metadata:
        attrs["data-body-indices"] = ",".join(str(body["index"]) for body in part.bodies)
        attrs["data-geometry-source"] = ",".join(sorted({body["kind"] for body in part.bodies}))
    if instance_opacity < 1:
        attrs["opacity"] = f"{instance_opacity:g}"
    group = ET.SubElement(layer, f"{{{SVG}}}g", attrs)
    _append_illustration_uses(
        group, transform, symbol_id, aperture_symbol_id, board_mask_id, aperture_mask_id
    )
    bounds = _illustration_instance_bounds(ctx, part, x, y, copy)
    entry: dict[str, object] = dict(
        group_id=group_id,
        component_index=part.component_index if copy is None else None,
        designator=part.designator,
        side=side,
        symbol_id=symbol_id,
        aperture_symbol_id=aperture_symbol_id,
        anchor_svg_mm=[x, y],
        anchor_board_mm=part.anchor_mm
        if copy is None
        else _copy_anchor_board_mm(copy, part),
        bounds_local_xyz_mm=part.bounds,
        bodies=part.bodies,
        paint_order=ordinal,
        opacity=instance_opacity,
    )
    if copy is not None:
        entry.update(copy=copy.id, copy_index=part.component_index, view_bounds_mm=bounds)
    return entry, bounds


def _copy_anchor_board_mm(
    copy: BoardCopy, part: ComponentPlacement
) -> tuple[float, float]:
    """A child-frame placement's anchor as the copy places it, board mm."""
    x_mils, y_mils = copy.panel_mils(part.anchor_mm[0] * 1e6, part.anchor_mm[1] * 1e6)
    return x_mils * 0.0254, y_mils * 0.0254


def _copy_anchor_svg(
    ctx: SvgFrame, copy: BoardCopy, part: ComponentPlacement
) -> tuple[float, float]:
    """A child-frame placement's anchor as the copy places it, on the canvas."""
    x_mils, y_mils = copy.panel_mils(part.anchor_mm[0] * 1e6, part.anchor_mm[1] * 1e6)
    return ctx.x_to_svg(x_mils), ctx.y_to_svg(y_mils)


def _copy_box(
    ctx: SvgFrame,
    copy: BoardCopy,
    part: ComponentPlacement,
    local: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """The canvas box of a child-frame symbol box (low x, low y, high x,
    high y; Y up from the anchor) as the copy places it."""
    x, y = _copy_anchor_svg(ctx, copy, part)
    low_x, low_y, high_x, high_y = local
    corners = [
        copy.svg_offset(dx, dy) for dx in (low_x, high_x) for dy in (-high_y, -low_y)
    ]
    return (
        x + min(dx for dx, _ in corners),
        y + min(dy for _, dy in corners),
        x + max(dx for dx, _ in corners),
        y + max(dy for _, dy in corners),
    )


def _illustration_instance_opacity(part: ComponentPlacement) -> float:
    """Return one authored opacity only when the whole instance shares it."""

    opacities = {float(body["opacity"]) for body in part.bodies}
    if len(opacities) == 1:
        return opacities.pop()
    return 1.0


def _select_population(
    source: ComponentLayer,
    excluded: frozenset[str],
    ctx: SvgFrame,
) -> ComponentLayer:
    """Compose a population from cached artwork; prune unused symbols and metadata."""
    removed = {
        e["group_id"]
        for e in source.metadata.get("instances", ())
        if e["component_index"] is not None and e["designator"] in excluded
    }
    entries = [
        dict(e)
        for e in source.metadata.get("instances", ())
        if e["group_id"] not in removed
    ]
    if len(entries) == len(source.metadata.get("instances", ())):
        return source
    root = ET.fromstring(source.svg)
    for child in list(root):
        if child.get("id") in removed:
            root.remove(child)
    metadata = {**source.metadata, "instances": entries}
    bounds = []
    definitions = root.find(f"{{{SVG}}}defs")
    if definitions is not None:
        bounds = _prune_population_symbols(root, definitions, entries, metadata, ctx)
    combined = (
        (
            min(b[0] for b in bounds),
            min(b[1] for b in bounds),
            max(b[2] for b in bounds),
            max(b[3] for b in bounds),
        )
        if bounds
        else None
    )
    return ComponentLayer(_svg_text(root), metadata, combined)


def _prune_population_symbols(
    root: ET.Element,
    definitions: ET.Element,
    entries: list[dict],
    metadata: dict,
    ctx: SvgFrame,
) -> list[tuple[float, float, float, float]]:
    original = {
        node.get("id"): node
        for node in definitions
        if node.tag == f"{{{SVG}}}g" and node.get("id")
    }
    fixed_definitions = [node for node in definitions if node.tag != f"{{{SVG}}}g"]
    used = _used_population_symbols(root, entries)
    ids, bounds = _renumber_population_entries(entries, metadata, ctx)
    for old in used:
        ids.setdefault(old, f"{metadata['token'].lower()}-symbol-{len(ids)}")
    _replace_population_definitions(root, definitions, fixed_definitions, original, ids)
    metadata["unique_symbols"] = len(ids)
    return bounds


def _used_population_symbols(
    root: ET.Element, entries: Sequence[Mapping[str, object]]
) -> list[str]:
    groups = {child.get("id"): child for child in root if child.get("id")}
    used: list[str] = []
    for entry in entries:
        group = groups.get(cast(str, entry["group_id"]))
        if group is None:
            continue
        for use in group.iter(f"{{{SVG}}}use"):
            href = use.get("href", "")
            if href.startswith("#") and href[1:] not in used:
                used.append(href[1:])
    return used


def _renumber_population_entries(
    entries: list[dict], metadata: Mapping[str, object], ctx: SvgFrame
) -> tuple[dict[str, str], list[tuple[float, float, float, float]]]:
    ids: dict[str, str] = {}
    bounds: list[tuple[float, float, float, float]] = []
    for ordinal, entry in enumerate(entries):
        for field_name in ("symbol_id", "aperture_symbol_id"):
            old = entry.get(field_name)
            if old is not None and old not in ids:
                ids[old] = f"{metadata['token'].lower()}-symbol-{len(ids)}"
            entry[field_name] = ids.get(old) if old is not None else None
        entry["paint_order"] = ordinal
        if "view_bounds_mm" in entry:
            # A board copy's instance is turned; its placed box is kept.
            bounds.append(entry["view_bounds_mm"])
            continue
        x, y = entry["anchor_svg_mm"]
        low_x, low_y, _, high_x, high_y, _ = entry["bounds_local_xyz_mm"]
        left, right = x + low_x - 0.1, x + high_x + 0.1
        if ctx.options.mirror:
            left, right = ctx.width_mm - right, ctx.width_mm - left
        bounds.append((left, y - high_y - 0.1, right, y - low_y + 0.1))
    return ids, bounds


def _replace_population_definitions(
    root: ET.Element,
    definitions: ET.Element,
    fixed_definitions: Sequence[ET.Element],
    original: Mapping[str | None, ET.Element],
    ids: Mapping[str, str],
) -> None:
    definitions.clear()
    definitions.extend(fixed_definitions)
    for old, new in ids.items():
        node = original[old]
        node.set("id", new)
        definitions.append(node)
    for use in root.iter(f"{{{SVG}}}use"):
        old = use.get("href", "")[1:]
        if old in ids:
            use.set("href", "#" + ids[old])


def cutout_label_obstacles(
    ctx: SvgFrame,
    styles: Mapping[str, dict[str, object]],
    query: FabView,
) -> tuple[tuple[float, float, float, float], ...]:
    """The canvas boxes of the cutout labels a view draws, which the
    designators keep clear of: each cutout's label as it is fitted to the
    cutout's outline, from the board's Fab view (``profile()``)."""
    style = styles.get("board_cutouts", {})
    label = str(style.get("label", "")).strip()
    if not label or not style.get("enabled", True):
        return ()
    result = []
    profile = query.profile()
    for cutout in profile.cutouts if profile is not None else ():
        fit = fit_cutout_label(cutout_canvas_points(ctx, cutout.ring), label, style)
        if fit is None:
            continue
        x, y = fit.center_mm
        w, h = max(1, len(label) * 0.62) * fit.font_size_mm, fit.font_size_mm
        if fit.rotation_degrees:
            w, h = h, w
        if ctx.options.mirror:
            x = ctx.width_mm - x
        result.append((x - w / 2, y - h / 2, x + w / 2, y + h / 2))
    return tuple(result)
