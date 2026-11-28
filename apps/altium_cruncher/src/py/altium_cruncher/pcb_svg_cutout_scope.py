"""Board cutout scope configuration helper for ``pcb-svg``.

Interior cutout containment now lives in ``altium_monkey.fab.virtual.interior_cutouts``
so Gerber, IPC-2581, and SVG share one exact polygon containment rule.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal


def cutout_scope(
    styles: Mapping[str, Mapping[str, object]],
) -> Literal["all", "interior"]:
    """The configured ``board_cutouts.scope`` (or ``cutouts.scope``)."""
    section = styles.get("cutouts") or styles.get("board_cutouts") or {}
    scope = section.get("scope", "all")
    if scope == "all":
        return "all"
    if scope == "interior":
        return "interior"
    raise ValueError("board_cutouts.scope must be all or interior")


__all__ = ["cutout_scope"]
