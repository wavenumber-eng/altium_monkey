"""Project-owned schematic editor artwork and its Paint IR placement.

Altium decorates device, read-only, and auto-generated sheets with tiled
watermarks and draws a reuse icon inside device-sheet symbols. Those bitmaps
belong to Altium, so Paint IR draws project-owned artwork of the same pixel
size at the same placement, crop, and opacity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from importlib import resources
from typing import Literal

from .._sch_managed_numeric import managed_f32 as _f32

# DrawImage extension naming the editor artwork an image shows. Renderers and
# comparisons treat these pixels as substitutable host decoration.
EDITOR_ARTWORK_EXTENSION = "org.wavenumber.altium-monkey:editor_artwork"

type EditorArtworkKind = Literal["sheet_watermark", "device_sheet_symbol_icon"]
type SheetWatermark = Literal["device_sheet", "read_only", "auto_generated"]
type EditorArtwork = SheetWatermark | Literal["device_sheet_symbol_icon"]

INTERNAL_UNITS_PER_MIL = 10_000
_WATERMARK_TILE = 30_000_000
_WATERMARK_OPACITY = 0.1
_ARTWORK_FILES: dict[EditorArtwork, str] = {
    "device_sheet": "device_sheet_watermark.png",
    "read_only": "read_only_watermark.png",
    "auto_generated": "auto_generated_watermark.png",
    "device_sheet_symbol_icon": "device_sheet_symbol_icon.png",
}
# Recycle tiles fill the odd checkerboard cells; text tiles fill the even ones.
_WATERMARK_PARITY: dict[SheetWatermark, int] = {
    "device_sheet": 1,
    "read_only": 0,
    "auto_generated": 0,
}


@dataclass(frozen=True, slots=True)
class WatermarkTile:
    """One watermark image placement in internal units and source pixels."""

    artwork: SheetWatermark
    destination: tuple[int, int, int, int]
    source_pixel: tuple[float, float, float, float]
    opacity: float


def sheet_watermarks(
    *, device_sheet: bool, editable: bool, auto_generated: bool
) -> tuple[SheetWatermark, ...]:
    """Return the watermark layers Altium paints on a sheet, in paint order."""
    layers: list[SheetWatermark] = []
    if device_sheet:
        layers.append("device_sheet")
    if not editable:
        layers.append("read_only")
    if auto_generated:
        layers.append("auto_generated")
    return tuple(layers)


def watermark_tiles(
    layer: SheetWatermark,
    bounds: tuple[int, int, int, int],
    image_size: tuple[int, int],
) -> list[WatermarkTile]:
    """Tile one layer across sheet bounds ``(left, bottom, right, top)``.

    Cells are 3000 mil squares walked column by column from the lower left.
    A cell crossing the sheet edge is cut to the sheet, inflated by one
    internal unit, and its source crop keeps the matching bottom-left share.
    """
    left, bottom, right, top = bounds
    columns = math.ceil((right - left) / _WATERMARK_TILE)
    rows = math.ceil((top - bottom) / _WATERMARK_TILE)
    return [
        _tile(
            layer,
            left + i * _WATERMARK_TILE,
            bottom + j * _WATERMARK_TILE,
            bounds,
            image_size,
        )
        for i in range(columns)
        for j in range(rows)
        if (i + j) % 2 == _WATERMARK_PARITY[layer]
    ]


def _tile(
    layer: SheetWatermark,
    x: int,
    y: int,
    bounds: tuple[int, int, int, int],
    image_size: tuple[int, int],
) -> WatermarkTile:
    left, bottom, right, top = bounds
    width, height = image_size
    cell = (x, y, x + _WATERMARK_TILE, y + _WATERMARK_TILE)
    outer = (left - 1, bottom - 1, right + 1, top + 1)
    opacity = _f32(_WATERMARK_OPACITY)
    if (
        outer[0] <= cell[0]
        and outer[1] <= cell[1]
        and cell[2] <= outer[2]
        and cell[3] <= outer[3]
    ):
        return WatermarkTile(layer, cell, (0.0, 0.0, width, height), opacity)
    clipped = (
        max(cell[0], outer[0]),
        max(cell[1], outer[1]),
        min(cell[2], outer[2]),
        min(cell[3], outer[3]),
    )
    source_width = width * ((clipped[2] - clipped[0]) / _WATERMARK_TILE)
    source_height = height * ((clipped[3] - clipped[1]) / _WATERMARK_TILE)
    # The host records crops as single-precision floats.
    source = (0.0, _f32(height - source_height), _f32(source_width), height)
    return WatermarkTile(layer, clipped, source, opacity)


def device_sheet_symbol_icon_rect(
    location: tuple[int, int], size: tuple[int, int], line_width: int
) -> tuple[int, int, int, int] | None:
    """Return the icon rectangle ``(left, bottom, right, top)`` in internal units.

    ``location`` is the symbol's top-left corner and ``line_width`` its
    border width. The square icon is centred with a margin of twice the
    larger of 10 mil and the border width; a symbol too small for it has none.
    """
    x, y = location
    x_size, y_size = size
    margin = max(100_000, line_width) * 2
    side = min(x_size - 2 * margin, y_size - 2 * margin)
    if side <= 0:
        return None
    left = x + _half(x_size) - _half(side)
    top = y - _half(y_size) + _half(side)
    return (left, top - side, left + side, top)


def artwork_png(artwork: EditorArtwork) -> bytes:
    """Return the packaged PNG bytes for one artwork image."""
    package = resources.files("altium_monkey.sch_paint_ir") / "artwork"
    return (package / _ARTWORK_FILES[artwork]).read_bytes()


def _half(value: int) -> int:
    # Integer halving that truncates toward zero, as the host does.
    return value // 2 if value >= 0 else -(-value // 2)


__all__ = (
    "EDITOR_ARTWORK_EXTENSION",
    "EditorArtwork",
    "EditorArtworkKind",
    "SheetWatermark",
    "WatermarkTile",
    "artwork_png",
    "device_sheet_symbol_icon_rect",
    "sheet_watermarks",
    "watermark_tiles",
)
