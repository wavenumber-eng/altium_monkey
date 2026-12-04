"""Component illustration and assembly designator overlays for PCB SVG views.

Each token is drawn by the job's component layer session for the board's
geometry source, so artwork prepared once serves every variant and view.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from .pcb_svg_engine import OverlayProvider, OverlayRequest, OverlayResult
from .pcb_svg_helpers import COMPONENT_LAYER_IDS, normalize_draw_order
from .pcb_svg_render_job import PcbSvgRenderJob, layer_side

if TYPE_CHECKING:
    from altium_monkey.fab import FabView

    from .altium_cruncher_pcb_svg_config import PcbSvgConfig
    from .contracts.generated import pcb_svg_report as wire


@dataclass(frozen=True, slots=True)
class _ComponentLayerHost:
    """The output's view of the board, as the component layers read it."""

    render_job: PcbSvgRenderJob
    config: PcbSvgConfig
    excluded_designators: frozenset[str]
    # The board's Fab view the components, bodies, models and board openings
    # are read from.
    query_view: FabView


def component_overlays(job: PcbSvgRenderJob) -> Mapping[str, OverlayProvider]:
    """Providers for ILLUSTRATION_* and ASSEMBLY_DESIGNATORS_* tokens."""

    def draw(request: OverlayRequest) -> OverlayResult:
        return component_layer(job, request)

    return dict.fromkeys(COMPONENT_LAYER_IDS, draw)


def component_layer(job: PcbSvgRenderJob, request: OverlayRequest) -> OverlayResult:
    """Draw one component layer; a failure becomes the output's diagnostic."""
    session = request.session
    host = _ComponentLayerHost(
        job,
        session.config,
        session.excluded_designators,
        session.query_view,
    )
    tokens = normalize_draw_order([token for token in request.request.layers if token])
    components = job.components(session.document)
    try:
        with job.measure(
            "layer", layer=request.token, side=layer_side(request.token)
        ) as timing:
            # Geometry comes from the source; designators and population from
            # the variant document the session displays.
            layer = components.render(
                host,
                request.context,
                session.variant_document,
                request.token,
                tokens,
                request.styles,
            )
            timing["cache"] = components.last_cache_status
    except (ValueError, RuntimeError, OSError) as error:
        return OverlayResult(diagnostics=(_failure(request.token, error),))
    return OverlayResult(
        (layer.svg,) if layer.svg else (),
        diagnostics=cast("tuple[wire.OutputDiagnostic, ...]", layer.diagnostics),
        bounds_mm=layer.bounds_mm,
        component_layer=layer.metadata or None,
    )


def _failure(token: str, error: Exception) -> wire.OutputDiagnostic:
    return {
        "kind": "operation_failure",
        "severity": "error",
        "message": f"{token}: {error}",
        "stage": "render",
        "failure_kind": "unclassified_operation",
    }
