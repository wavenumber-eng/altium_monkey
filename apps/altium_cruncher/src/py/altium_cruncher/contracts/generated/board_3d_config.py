"""Generated from src/tsp/altium_cruncher/config/board-3d.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

Board3DConfigInput = TypedDict("Board3DConfigInput", {
    "outer_copper": NotRequired["bool"],
    "inner_copper": NotRequired["bool"],
    "component_copper": NotRequired["bool"],
    "board_copper": NotRequired["bool"],
    "copper_polygons": NotRequired["bool"],
    "via_barrels": NotRequired["bool"],
    "drills": NotRequired["BoardDrillMode"],
    "silkscreen": NotRequired["bool"],
    "designators": NotRequired["bool"],
    "footprint_graphics": NotRequired["bool"],
    "board_graphics": NotRequired["bool"],
    "component_models": NotRequired["bool"],
    "exclude_component_models": NotRequired["list[str]"],
    "board_models": NotRequired["bool"],
    "mask_color": NotRequired["BoardMaskColor"],
    "mask_opacity": NotRequired["BoardMaskOpacity"],
    "step_schema": NotRequired["BoardStepProtocol"],
    "compression": NotRequired["BoardGlbCompression"],
    "surface_mode": NotRequired["BoardGlbSurfaceMode"],
    "texture_pixels_per_mm": NotRequired["BoardTexturePixelsPerMm"],
    "texture_ppi": NotRequired["BoardTexturePpi"],
    "texture_max_size": NotRequired["BoardTextureMaxSize"],
    "metadata": NotRequired["BoardMetadataLevel"],
    "html_viewer": NotRequired["bool"],
}, closed=True)

BoardDrillMode = Literal["cut", "none"]
BoardMaskColor = str
BoardMaskOpacity = float
BoardStepProtocol = Literal["ap242", "ap214"]
BoardGlbCompression = Literal["plain", "draco"]
BoardGlbSurfaceMode = Literal["texture", "geometry"]
BoardTexturePixelsPerMm = float
BoardTexturePpi = float
BoardTextureMaxSize = int
BoardMetadataLevel = Literal["minimal", "component"]
