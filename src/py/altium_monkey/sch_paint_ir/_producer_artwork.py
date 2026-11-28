"""Source-native watermark placement using owned Paint IR resource commands."""

from __future__ import annotations

import math
from functools import cache

from ._artwork import (
    SheetWatermark,
    _WATERMARK_PARITY,
    _WATERMARK_TILE,
    artwork_png,
    watermark_tiles,
)
from ._producer import SceneBuilder
from ._producer_sheet import SheetLayout, _native_point_storage, _project_rectangle
from ._resources import PreparedRaster

# The packaged watermarks are stored in their prepared Paint IR encoding, so
# a page inserts them as they are instead of decoding a 2000 x 2000 image and
# encoding it again. L5_042 checks each file against these values.
_PREPARED_WATERMARKS: dict[SheetWatermark, tuple[int, int, str]] = {
    "device_sheet": (
        2000,
        2000,
        "sha256:314f453a2fdc1857fc5e216892fb2329cc57746bb2718e45171b89756f9b32b4",
    ),
    "read_only": (
        2000,
        2000,
        "sha256:0e59b0d9eb7b076c7c27278e39098b4242ba8064b49d22806f2a109aa7f198db",
    ),
    "auto_generated": (
        2000,
        2000,
        "sha256:a2e5358a29709c3d96bbd552701ed751acb170bc6ce0f5170582007c5c287a07",
    ),
}


@cache
def prepared_watermark(layer: SheetWatermark) -> PreparedRaster:
    """Return one packaged watermark as the prepared raster it is stored as."""
    width, height, resource_id = _PREPARED_WATERMARKS[layer]
    return PreparedRaster(
        artwork_png(layer), width, height, width * height * 4, resource_id
    )


def emit_watermarks(
    builder: SceneBuilder,
    layout: SheetLayout,
    layers: tuple[SheetWatermark, ...],
    *,
    enabled: bool,
) -> None:
    """Append source-free layers after the caller closes its sheet/items groups."""
    if not enabled or not layers:
        return
    count = sum(_tile_count(layer, layout.native_rect) for layer in layers)
    if count == 0:
        return
    # Aggregate remaining command/occurrence/point/UTF capacity is checked
    # before a tile list or decoded image can be allocated.
    builder.check_artwork_images(count)
    builder.begin("editor_artwork")
    for layer in layers:
        builder.check_image(artwork_kind="sheet_watermark")
        prepared = prepared_watermark(layer)
        owned = None
        for tile in watermark_tiles(
            layer, layout.native_rect, (prepared.width_px, prepared.height_px)
        ):
            left, bottom, right, top = tile.destination
            x1, y1 = _native_point_storage(left, top)
            x2, y2 = _native_point_storage(right, bottom)
            owned = builder.image(
                prepared if owned is None else owned,
                destination_mil=_project_rectangle((x1, y1, x2, y2)),
                source_pixel=tile.source_pixel,
                opacity=tile.opacity,
                artwork_kind="sheet_watermark",
            )
    builder.end()


def _tile_count(layer: SheetWatermark, bounds: tuple[int, int, int, int]) -> int:
    left, bottom, right, top = bounds
    columns = max(0, math.ceil((right - left) / _WATERMARK_TILE))
    rows = max(0, math.ceil((top - bottom) / _WATERMARK_TILE))
    cells = columns * rows
    odd = (columns % 2) * (rows % 2)
    return (cells + (1 - 2 * _WATERMARK_PARITY[layer]) * odd) // 2
