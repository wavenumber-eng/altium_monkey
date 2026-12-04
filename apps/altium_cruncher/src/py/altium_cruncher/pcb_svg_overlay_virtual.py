"""Unified FabView virtual-layer overlays for ``pcb-svg``.

Routes ``CUTOUTS``, ``CAPACITORS_TOP/BOTTOM``, ``INDUCTORS_TOP/BOTTOM``,
``RESISTORS_TOP/BOTTOM``, and ``ASSEMBLY_OUTLINES_TOP/BOTTOM`` directly through
``altium_monkey.fab.svg.svg_virtual_layer_elements`` using the shared
``build_pcb_svg_virtual_options`` adapter and ``PcbSvgModelCache``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from altium_monkey.fab.svg import svg_virtual_layer_elements
from altium_monkey.fab.virtual import VIRTUAL_LAYER_SPECS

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

if TYPE_CHECKING:
    from altium_monkey.fab import FabView

    from .pcb_svg_model_cache import PcbSvgModelCache


_VIRTUAL_OVERLAY_META: dict[
    str, tuple[Literal["board", "top", "bottom"], int, str, str, tuple[str, ...]]
] = {
    "CUTOUTS": (
        "board",
        9016,
        "virtual-cutouts",
        "Board Cutouts",
        ("cutouts", "board_cutouts"),
    ),
    "CAPACITORS_TOP": (
        "top",
        9017,
        "capacitor-orientation-top",
        "Capacitors Top",
        ("capacitors",),
    ),
    "CAPACITORS_BOTTOM": (
        "bottom",
        9018,
        "capacitor-orientation-bottom",
        "Capacitors Bottom",
        ("capacitors",),
    ),
    "INDUCTORS_TOP": (
        "top",
        9019,
        "inductor-orientation-top",
        "Inductors Top",
        ("inductors",),
    ),
    "INDUCTORS_BOTTOM": (
        "bottom",
        9020,
        "inductor-orientation-bottom",
        "Inductors Bottom",
        ("inductors",),
    ),
    "RESISTORS_TOP": (
        "top",
        9021,
        "resistor-orientation-top",
        "Resistors Top",
        ("resistors",),
    ),
    "RESISTORS_BOTTOM": (
        "bottom",
        9022,
        "resistor-orientation-bottom",
        "Resistors Bottom",
        ("resistors",),
    ),
    "ASSEMBLY_OUTLINES_TOP": (
        "top",
        9023,
        "assembly-outlines-top",
        "Assembly Outlines Top",
        ("assembly_outlines", "assembly_hlr"),
    ),
    "ASSEMBLY_OUTLINES_BOTTOM": (
        "bottom",
        9024,
        "assembly-outlines-bottom",
        "Assembly Outlines Bottom",
        ("assembly_outlines", "assembly_hlr"),
    ),
    "PAD_LABELS_TOP": (
        "top",
        9025,
        "pad-labels-top",
        "Pad Labels Top",
        ("pad_labels",),
    ),
    "PAD_LABELS_BOTTOM": (
        "bottom",
        9026,
        "pad-labels-bottom",
        "Pad Labels Bottom",
        ("pad_labels",),
    ),
}

VIRTUAL_OVERLAY_TOKENS = frozenset(_VIRTUAL_OVERLAY_META)


def _layer_enabled(request: OverlayRequest, style_keys: tuple[str, ...]) -> bool:
    session = request.session
    token = request.token
    if token == "CUTOUTS" and not pcb_svg_virtual_family_enabled(
        session.config, "cutouts"
    ):
        return False
    if token.startswith("CAPACITORS_") and not pcb_svg_virtual_family_enabled(
        session.config, "capacitors"
    ):
        return False
    if token.startswith("INDUCTORS_") and not pcb_svg_virtual_family_enabled(
        session.config, "inductors"
    ):
        return False
    if token.startswith("RESISTORS_") and not pcb_svg_virtual_family_enabled(
        session.config, "resistors"
    ):
        return False
    if token.startswith("ASSEMBLY_OUTLINES_") and not pcb_svg_virtual_family_enabled(
        session.config, "assembly_outlines"
    ):
        return False
    if token.startswith("PAD_LABELS_") and not pcb_svg_virtual_family_enabled(
        session.config, "pad_labels"
    ):
        return False
    for key in style_keys:
        if key in request.styles:
            return style_enabled(request.styles, key)
    return True


def _style_for(
    styles: Mapping[str, Mapping[str, object]], style_keys: tuple[str, ...]
) -> dict[str, object]:
    merged: dict[str, object] = {}
    for key in reversed(style_keys):
        sec = styles.get(key)
        if isinstance(sec, Mapping):
            merged.update(sec)
    return merged


def render_virtual_layer_overlay(
    request: OverlayRequest,
    *,
    model_cache: PcbSvgModelCache | None = None,
    ensure_schematic_params: Callable[[FabView], None] | None = None,
) -> OverlayResult:
    """Render one canonical virtual layer token through ``svg_virtual_layer_elements``."""
    meta = _VIRTUAL_OVERLAY_META.get(request.token)
    if meta is None:
        return OverlayResult()
    _side, layer_id, group_id, display, style_keys = meta
    if not _layer_enabled(request, style_keys):
        return OverlayResult()

    session = request.session
    spec = VIRTUAL_LAYER_SPECS[request.token]
    style_sec = _style_for(request.styles, style_keys)
    fallback_color = style_color({"s": style_sec}, "s", spec.default_colour)
    virtual_opts, style_overrides = build_pcb_svg_virtual_options(
        session.config,
        request.styles,
        view=request.request.view,
        excluded_designators=session.excluded_designators,
        model_cache=model_cache,
        layer_key=request.token,
    )
    if (
        ensure_schematic_params is not None
        and virtual_opts.parameter_source == "pcb_then_schematic"
    ):
        ensure_schematic_params(session.query_view)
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
    raw_opacity = style_sec.get("opacity")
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


def virtual_layer_overlays(job: PcbSvgRenderJob) -> Mapping[str, OverlayProvider]:
    """Return overlay providers for ``CUTOUTS``, passives, and ``ASSEMBLY_OUTLINES_*``."""
    provider = VirtualLayerOverlay(job)
    return {token: provider for token in _VIRTUAL_OVERLAY_META}


class VirtualLayerOverlay:
    """Timed virtual-layer overlay provider backed by ``FabView``."""

    def __init__(self, job: PcbSvgRenderJob) -> None:
        self._job = job

    def __call__(self, request: OverlayRequest) -> OverlayResult:
        side = _VIRTUAL_OVERLAY_META[request.token][0]
        with self._job.measure("layer", layer=request.token, side=side) as timing:
            timing["cache"] = "built"
            return render_virtual_layer_overlay(
                request,
                model_cache=self._job.model_cache,
                ensure_schematic_params=self._job.ensure_schematic_params,
            )


__all__ = [
    "VIRTUAL_OVERLAY_TOKENS",
    "VirtualLayerOverlay",
    "render_virtual_layer_overlay",
    "virtual_layer_overlays",
]
