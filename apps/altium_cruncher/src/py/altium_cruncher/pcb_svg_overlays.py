"""Overlay providers for PCB SVG tokens that are not Fab layer products.

Each provider draws one token, such as an assembly projection or a material
surface, from the Fab view and the board's source records. Tokens without a
provider are reported as unsupported in the output's diagnostics.
"""

from __future__ import annotations

from collections.abc import Mapping

from .pcb_svg_engine import OverlayProvider
from .pcb_svg_overlay_diodes import diode_overlays
from .pcb_svg_overlay_hlr import assembly_hlr_overlays
from .pcb_svg_overlay_pin1 import pin1_overlays
from .pcb_svg_overlay_surfaces import surface_overlays
from .pcb_svg_overlay_components import component_overlays
from .pcb_svg_overlay_virtual import virtual_layer_overlays
from .pcb_svg_render_job import PcbSvgRenderJob


def pcb_svg_overlays(job: PcbSvgRenderJob) -> Mapping[str, OverlayProvider]:
    """Return the overlay providers available to one render job."""
    return {
        **assembly_hlr_overlays(job),
        **diode_overlays(job),
        **pin1_overlays(job),
        **virtual_layer_overlays(job),
        **surface_overlays(job),
        **component_overlays(job),
    }
