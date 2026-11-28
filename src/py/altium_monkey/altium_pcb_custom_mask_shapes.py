"""
Typed ``CustomMaskShapes/Data`` records: a pad's
own shapes on its paste and solder mask layers, as saved.

Altium writes one record per pad that has a shape on any of its four mask
layers (the Pads6 record notes, "Mask-Layer Shapes"): ``PRIMITIVEINDEX``,
the pad's index in ``Pads6/Data``, then for Top Paste, Bottom Paste, Top
Solder and Bottom Solder in that order, each layer the pad has a shape on as
the next slot ``SPM<n>.``: ``LAYER``, ``SHAPE``, ``XSIZE``, ``YSIZE``,
``CRPCT`` for a rounded rectangle (and the custom kinds that have corners),
``XOFFSET`` and ``YOFFSET`` when not zero, and a custom shape's own keys.
The reader reads slots while ``SPM<n>.LAYER`` names one of those four
layers, and reads the older ``S<n>.`` keys when no ``SPM0.`` slot is saved.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "PcbCustomMaskShape",
    "PcbMaskLayerShape",
    "PcbMaskShapeLayer",
    "decode_pcb_custom_mask_shapes",
    "decode_pcb_custom_mask_shapes_from_streams",
]


class PcbMaskShapeLayer(Enum):
    """A mask layer a slot names."""

    TOP_PASTE = "TOPPASTE"
    BOTTOM_PASTE = "BOTTOMPASTE"
    TOP_SOLDER = "TOPSOLDER"
    BOTTOM_SOLDER = "BOTTOMSOLDER"

    @property
    def is_solder(self) -> bool:
        return self in (PcbMaskShapeLayer.TOP_SOLDER, PcbMaskShapeLayer.BOTTOM_SOLDER)

    @property
    def is_top(self) -> bool:
        return self in (PcbMaskShapeLayer.TOP_PASTE, PcbMaskShapeLayer.TOP_SOLDER)


@dataclass(frozen=True)
class PcbMaskLayerShape:
    """One saved slot: a pad's shape on one mask layer."""

    slot: int
    layer: PcbMaskShapeLayer
    # SHAPE as saved, such as ROUND, RECTANGLE or CUSTOM.
    shape: str
    # XSIZE and YSIZE in internal units (10000 per mil), as saved.
    x_size: int | None
    y_size: int | None
    # Every key of the slot as saved, without its SPM<n>. prefix.
    properties: tuple[tuple[str, str], ...]

    @property
    def is_custom(self) -> bool:
        return self.shape.upper() == "CUSTOM"


@dataclass(frozen=True)
class PcbCustomMaskShape:
    """One ``CustomMaskShapes/Data`` record."""

    index: int
    # PRIMITIVEINDEX: the pad's index in Pads6/Data.
    pad: int | None
    layers: tuple[PcbMaskLayerShape, ...]

    def layer(self, layer: PcbMaskShapeLayer) -> PcbMaskLayerShape | None:
        return next((shape for shape in self.layers if shape.layer is layer), None)


def _pairs(payload: bytes) -> list[tuple[str, str]]:
    text = payload.rstrip(b"\x00").decode("latin-1")
    pairs = []
    for field in text.split("|"):
        if "=" in field:
            key, _, value = field.partition("=")
            pairs.append((key.strip(), value))
    return pairs


def _integer(value: str | None) -> int | None:
    try:
        return int(value.strip()) if value is not None else None
    except ValueError:
        return None


def _decode_record(index: int, payload: bytes) -> PcbCustomMaskShape:
    pairs = _pairs(payload)
    upper = [(key.upper(), value) for key, value in pairs]
    pad = _integer(next((v for k, v in upper if k == "PRIMITIVEINDEX"), None))
    prefix = "SPM" if any(k == "SPM0.LAYER" for k, _ in upper) else "S"
    layers = []
    slot = 0
    while True:
        head = f"{prefix}{slot}."
        own = tuple(
            (key[len(head) :], value)
            for key, value in pairs
            if key.upper().startswith(head)
        )
        values = {key.upper(): value for key, value in reversed(own)}
        try:
            layer = PcbMaskShapeLayer(values.get("LAYER", "").strip().upper())
        except ValueError:
            break
        layers.append(
            PcbMaskLayerShape(
                slot=slot,
                layer=layer,
                shape=values.get("SHAPE", "").strip(),
                x_size=_integer(values.get("XSIZE")),
                y_size=_integer(values.get("YSIZE")),
                properties=own,
            )
        )
        slot += 1
    return PcbCustomMaskShape(index=index, pad=pad, layers=tuple(layers))


def decode_pcb_custom_mask_shapes(data: bytes) -> tuple[PcbCustomMaskShape, ...]:
    """Each length-prefixed record of ``CustomMaskShapes/Data``; a record cut
    short ends the list (ValueError for the caller's section guard)."""

    records = []
    offset = 0
    while offset < len(data):
        if offset + 4 > len(data):
            raise ValueError("CustomMaskShapes/Data ends inside a record length")
        (length,) = struct.unpack_from("<I", data, offset)
        end = offset + 4 + length
        if end > len(data):
            raise ValueError("CustomMaskShapes/Data ends inside a record")
        records.append(_decode_record(len(records), data[offset + 4 : end]))
        offset = end
    return tuple(records)


def decode_pcb_custom_mask_shapes_from_streams(
    streams: Mapping[str, bytes],
) -> tuple[PcbCustomMaskShape, ...]:
    for name, data in streams.items():
        if name.upper() == "CUSTOMMASKSHAPES/DATA":
            return decode_pcb_custom_mask_shapes(data)
    return ()
