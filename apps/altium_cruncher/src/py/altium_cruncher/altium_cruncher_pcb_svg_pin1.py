"""Pin-1 pad selection helpers for PCB SVG virtual layers.

Delegates directly to ``altium_monkey.fab.virtual`` so Gerber virtual layers,
SVG virtual layers, and ``pcb-svg`` share one Pin 1 selection rule.
"""

from __future__ import annotations

from altium_monkey.fab.virtual import (
    choose_pin1_pad_designator,
    grid_row_index,
    is_grid_pad_designator,
)

__all__ = ["choose_pin1_pad_designator", "grid_row_index", "is_grid_pad_designator"]
