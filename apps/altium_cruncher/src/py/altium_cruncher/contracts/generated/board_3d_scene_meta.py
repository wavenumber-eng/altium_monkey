"""Generated from src/tsp/altium_cruncher/outputs/board-3d-scene-meta.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

Board3DSceneMetaA0 = TypedDict("Board3DSceneMetaA0", {
    "schema": "Literal[\"altium_cruncher.board_3d.scene_meta.a0\"]",
    "board": "str",
    "surface_mode": "Literal[\"texture\"] | Literal[\"geometry\"]",
    "compression": "Literal[\"draco\"] | Literal[\"plain\"]",
}, closed=True)
