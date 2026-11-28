"""
Writing a pad's own shape on a paste or solder mask layer: a Region of the pad's
component on that layer under the pad, and the pad's ``CustomMaskShapes`` slot for the
layer, as Altium saves one.

Altium's Gerber draws the Region only; the slot removes the pad's own opening
on its layer, whatever its shape and size, and is drawn nowhere (ADDevelop
26.10.1.6). The Fab views
read a Region of the pad's
component under the pad on that layer as the drawn shape, so a board written
with both draws the same in either of their mask modes. Rust's
``PcbDocBuilder::add_component_pad_mask_shape`` writes the same records.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .altium_api_markers import public_api
from .altium_pcb_custom_mask_shapes import PcbMaskShapeLayer
from .altium_pcb_enums import PadShape
from .altium_pcb_pad_authoring import PadShapeInput, normalize_pad_shape
from .altium_pcb_region_authoring import mil_to_internal_units
from .altium_record_types import PcbLayer

__all__ = [
    "PcbPadMaskShapeSlot",
    "custom_mask_shape_record_pad",
    "encode_custom_mask_shape_record",
    "mask_shape_layer_of",
    "serialize_custom_mask_shape_records",
]

# The mask layers in the order Altium writes a record's slots (Altium
# the Pads6 record notes, "Writing Mask-Layer Shapes").
SLOT_ORDER = (
    PcbMaskShapeLayer.TOP_PASTE,
    PcbMaskShapeLayer.BOTTOM_PASTE,
    PcbMaskShapeLayer.TOP_SOLDER,
    PcbMaskShapeLayer.BOTTOM_SOLDER,
)

_LAYERS = {
    int(PcbLayer.TOP_PASTE): PcbMaskShapeLayer.TOP_PASTE,
    int(PcbLayer.BOTTOM_PASTE): PcbMaskShapeLayer.BOTTOM_PASTE,
    int(PcbLayer.TOP_SOLDER): PcbMaskShapeLayer.TOP_SOLDER,
    int(PcbLayer.BOTTOM_SOLDER): PcbMaskShapeLayer.BOTTOM_SOLDER,
}

_SHAPE_TOKENS = {
    PadShape.CIRCLE: "ROUND",
    PadShape.RECTANGLE: "RECTANGLE",
    PadShape.OCTAGONAL: "OCTAGONAL",
    PadShape.ROUNDED_RECTANGLE: "ROUNDEDRECTANGLE",
    PadShape.CUSTOM: "CUSTOM",
}

# The end of a record's properties, counted in its length.
_RECORD_TERMINATOR = "\0"


@public_api
@dataclass(frozen=True, slots=True)
class PcbPadMaskShapeSlot:
    """
    The slot a pad saves for one mask layer in its ``CustomMaskShapes``
    record: ``SHAPE``, ``XSIZE`` and ``YSIZE``, ``CRPCT`` for a rounded
    rectangle, and the pad-local ``XOFFSET`` and ``YOFFSET`` when not zero.

    Altium draws a slot's own shape nowhere; it removes the pad's own opening
    on the layer, so the Region beside it is what that layer draws. The default,
    ``PcbPadMaskShapeSlot.editor()``, is ``ROUND`` at 0 by 0, the slot
    Altium's editor saves beside a Region; ``PcbPadMaskShapeSlot.custom()``,
    ``CUSTOM`` at 0 by 0, is an explicit option. ``PadShape.CIRCLE``
    saves ``ROUND``; a rounded rectangle's corners are 50 percent, a new
    pad's, unless ``corner_radius_percent`` sets them.
    """

    shape: PadShapeInput = PadShape.CIRCLE
    x_size_mils: float = 0.0
    y_size_mils: float = 0.0
    corner_radius_percent: int = 50
    x_offset_mils: float = 0.0
    y_offset_mils: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "shape", normalize_pad_shape(self.shape))
        if self.x_size_mils < 0 or self.y_size_mils < 0:
            raise ValueError("a mask shape slot's size is not negative")
        if (
            self.shape == PadShape.ROUNDED_RECTANGLE
            and not 0 <= int(self.corner_radius_percent) <= 100
        ):
            raise ValueError(
                "a mask shape slot's corner radius is 0 through 100 percent"
            )

    @classmethod
    def editor(cls) -> "PcbPadMaskShapeSlot":
        """``ROUND`` at 0 by 0, centred: the slot Altium's editor saves
        beside a Region. The
        default."""
        return cls()

    @classmethod
    def custom(cls) -> "PcbPadMaskShapeSlot":
        """``CUSTOM`` at 0 by 0, centred; drawn as ``editor()`` is."""
        return cls(shape=PadShape.CUSTOM)

    def properties(self, layer: PcbMaskShapeLayer) -> list[tuple[str, str]]:
        """The slot's keys on ``layer``, without their ``SPM<n>.`` prefix."""
        keys = [
            ("LAYER", layer.value),
            ("SHAPE", _SHAPE_TOKENS[PadShape(self.shape)]),
            ("XSIZE", str(mil_to_internal_units(self.x_size_mils))),
            ("YSIZE", str(mil_to_internal_units(self.y_size_mils))),
        ]
        if self.shape == PadShape.ROUNDED_RECTANGLE:
            keys.append(("CRPCT", str(int(self.corner_radius_percent))))
        for key, mils in (
            ("XOFFSET", self.x_offset_mils),
            ("YOFFSET", self.y_offset_mils),
        ):
            value = mil_to_internal_units(mils)
            if value != 0:
                keys.append((key, str(value)))
        return keys


def mask_shape_layer_of(layer_id: int | None) -> PcbMaskShapeLayer | None:
    """The mask layer a legacy layer id names, or None for any other layer."""
    return None if layer_id is None else _LAYERS.get(int(layer_id))


def encode_custom_mask_shape_record(
    pad_index: int, slots: Mapping[PcbMaskShapeLayer, PcbPadMaskShapeSlot]
) -> bytes:
    """
    One pad's record payload: ``PRIMITIVEINDEX``, then each slot in Altium's
    layer order as the next ``SPM<n>.`` slot, ending in NUL.
    """
    keys = [f"PRIMITIVEINDEX={int(pad_index)}"]
    saved = [(layer, slots[layer]) for layer in SLOT_ORDER if layer in slots]
    for number, (layer, slot) in enumerate(saved):
        keys += [f"SPM{number}.{key}={value}" for key, value in slot.properties(layer)]
    return ("|" + "|".join(keys) + _RECORD_TERMINATOR).encode("ascii")


def custom_mask_shape_record_pad(payload: bytes) -> int | None:
    """A saved record's ``PRIMITIVEINDEX``, or None when it has none."""
    for field in payload.rstrip(b"\x00").decode("latin-1").split("|"):
        key, _, value = field.partition("=")
        if key.strip().upper() == "PRIMITIVEINDEX":
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


def serialize_custom_mask_shape_records(
    payloads: Iterable[bytes],
) -> tuple[bytes, bytes]:
    """The section's Header (the record count) and Data (each record's u32
    length and payload)."""
    records = list(payloads)
    data = b"".join(struct.pack("<I", len(payload)) + payload for payload in records)
    return struct.pack("<I", len(records)), data
