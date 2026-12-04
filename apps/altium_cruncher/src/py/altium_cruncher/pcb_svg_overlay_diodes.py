"""Diode orientation overlays (``DIODES_TOP``, ``DIODES_BOTTOM``) for PCB SVG views.

Draws PCBE-style diode polarity glyphs using ``altium_monkey.fab.virtual``
and ``altium_monkey.fab.svg.svg_virtual_layer_elements`` so Gerber and SVG
share one geometry, parameter-precedence, and color-shading implementation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Literal

from altium_monkey.fab.svg import svg_virtual_layer_elements
from altium_monkey.fab.virtual import (
    DiodeColorMode,
    DiodeLayerOptions,
)

from .altium_cruncher_pcb_svg_config import pcb_svg_virtual_family_enabled
from .pcb_svg_engine import OverlayProvider, OverlayRequest, OverlayResult
from .pcb_svg_helpers import (
    fab_diagnostics_to_wire,
    fab_page,
    style_color,
    style_enabled,
    synthetic_layer_metadata_attrs,
)
from .pcb_svg_render_job import PcbSvgRenderJob
from .pcb_svg_virtual_options import build_pcb_svg_virtual_options

_SIDES: dict[str, tuple[Literal["top", "bottom"], int, str, str]] = {
    "DIODES_TOP": ("top", 9014, "diode-orientation-top", "Diodes Top"),
    "DIODES_BOTTOM": ("bottom", 9015, "diode-orientation-bottom", "Diodes Bottom"),
}


def pcb_svg_diode_layer_options(
    config: object,
    excluded_designators: frozenset[str],
    *,
    color_mode: DiodeColorMode = "shaded",
) -> DiodeLayerOptions:
    """Build ``DiodeLayerOptions`` from ``PcbSvgConfig`` and variant exclusions."""
    from .altium_cruncher_pcb_svg_config import PcbSvgConfig

    assert isinstance(config, PcbSvgConfig)
    virtual_opts, _ = build_pcb_svg_virtual_options(
        config,
        {"diodes": {"color_mode": color_mode}},
        excluded_designators=excluded_designators,
        layer_key="DIODES_TOP",
    )
    return virtual_opts.diodes


def diode_overlays(job: PcbSvgRenderJob) -> Mapping[str, OverlayProvider]:
    """Return the ``DIODES_TOP`` and ``DIODES_BOTTOM`` overlay providers."""
    provider = DiodeOverlay(job)
    return {token: provider for token in _SIDES}


class DiodeOverlay:
    """Render ``DIODES_TOP`` or ``DIODES_BOTTOM`` onto a pcb-svg canvas."""

    def __init__(self, job: PcbSvgRenderJob) -> None:
        self._job = job

    def __call__(self, request: OverlayRequest) -> OverlayResult:
        session = request.session
        if not pcb_svg_virtual_family_enabled(
            session.config, "diodes"
        ) or not style_enabled(request.styles, "diodes"):
            return OverlayResult()

        side, layer_id, group_id, display = _SIDES[request.token]
        with self._job.measure("layer", layer=request.token, side=side) as timing:
            timing["cache"] = "built"
            return self._render(request, layer_id, group_id, display)

    def _render(
        self,
        request: OverlayRequest,
        layer_id: int,
        group_id: str,
        display: str,
    ) -> OverlayResult:
        session = request.session
        cfg = session.config.diodes
        style_section = request.styles.get("diodes", {})
        fallback_color = style_color(
            request.styles, "diodes", cfg.marker_color or "#E67E22"
        )
        virtual_opts, style_overrides = build_pcb_svg_virtual_options(
            session.config,
            request.styles,
            view=request.request.view,
            excluded_designators=session.excluded_designators,
            layer_key=request.token,
        )
        if virtual_opts.parameter_source == "pcb_then_schematic":
            self._job.ensure_schematic_params(session.query_view)
        page_opts = replace(
            fab_page(request.context, fallback_color),
            virtual_options=virtual_opts,
            virtual_style_overrides=style_overrides,
        )
        raw_diagnostics: list[object] = []
        elements = svg_virtual_layer_elements(
            session.query_view,
            request.token,
            page_opts,
            diagnostics=raw_diagnostics,  # type: ignore[arg-type]
        )
        wire_diagnostics = fab_diagnostics_to_wire(
            raw_diagnostics,  # type: ignore[arg-type]
            layer_token=request.token,
        )
        if not elements:
            return OverlayResult(diagnostics=wire_diagnostics)

        attrs = [f'id="{group_id}"']
        raw_opacity = style_section.get("opacity")
        if isinstance(raw_opacity, (int, float)) and 0.0 <= float(raw_opacity) < 1.0:
            attrs.append(f'opacity="{float(raw_opacity):g}"')
        if request.context.options.metadata:
            attrs.extend(
                synthetic_layer_metadata_attrs(
                    layer_id, key=request.token, display_name=display
                )
            )
        fragment = "\n".join([f"<g {' '.join(attrs)}>", *elements, "</g>"])
        return OverlayResult(fragments=(fragment,), diagnostics=wire_diagnostics)
