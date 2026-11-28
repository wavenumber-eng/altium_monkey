"""
Parse PCB arc primitive records.
"""

import logging
import struct
from typing import TYPE_CHECKING

from .altium_pcb_keepout import pcb_keepout_reader_default
from .altium_pcb_subrecord import (
    pcb_primitive_reader_template,
    read_pcb_subrecord,
    template_filled,
)
from .altium_pcb_layer_ref import PcbLayerRef, resolve_pcb_primitive_layer_state
from .altium_record_types import (
    PCB_UNLINKED_INDEX,
    PcbGraphicalObject,
    PcbRecordType,
)

if TYPE_CHECKING:
    from .altium_pcb_layer_ref import (
        PcbLayerRegistry,
        PcbPrimitiveLayerState,
    )

log = logging.getLogger(__name__)


# An Arc main record through its width (offsets 0-44); an Arc SubPolyIndex
# defaults to 0, unlike a Track.
_ARC_READER_TEMPLATE = pcb_primitive_reader_template(45)


class AltiumPcbArc(PcbGraphicalObject):
    """
    PCB arc primitive record.

    Represents a curved line segment on PCB (copper arc or silkscreen arc).

    Attributes:
        center_x: Center X position (internal units, 10k/mil)
        center_y: Center Y position (internal units)
        radius: Arc radius (internal units)
        start_angle: Start angle (degrees, 0 deg = right, counterclockwise)
        end_angle: End angle (degrees)
        width: Line width (internal units)
        layer: Layer number (1=TOP, 32=BOTTOM, etc.)
        component_index: Links to component (uint16, PCB_UNLINKED_INDEX when unlinked)
        net_index: Links to net (uint16, PCB_UNLINKED_INDEX when unlinked)
        polygon_index: Polygon index (uint16)
        subpoly_index: Sub-polygon index (uint16)
        union_index: Union membership (uint32, 0xFFFFFFFF=none)
        is_locked: Locked for editing
        is_keepout: Keepout arc
        is_polygon_outline: Part of polygon outline
        user_routed: True if manually routed (flags1 bit 3)
        solder_mask_expansion: Solder mask expansion value (int32, internal units)
        paste_mask_expansion: Paste mask expansion value (uint8, always 0 in practice)
        v7_layer_id: V7 layer identifier field (uint32)
        keepout_restrictions: Keepout bitmask. Use `altium_pcb_keepout` helpers
                              for the SDK-confirmed bit names.
    """

    def __init__(self) -> None:
        super().__init__()
        self.center_x: int = 0  # Internal units (10k/mil)
        self.center_y: int = 0
        self.radius: int = 0
        self.start_angle: float = 0.0  # Degrees
        self.end_angle: float = 0.0  # Degrees
        self.polygon_index: int = 0
        self.subpoly_index: int = 0
        self.union_index: int = 0xFFFFFFFF  # No union sentinel
        self.user_routed: bool = True
        self.solder_mask_expansion: int = 0
        self.paste_mask_expansion: int = 0
        self.v7_layer_id: int = 0
        self.keepout_restrictions: int = 0
        self._flags1_raw: int = 0x04  # Full raw flags1 byte for round-trip
        self._reserved_tail: bytes = b"\x00" * 3
        self._original_content_len: int = (
            60  # Track original subrecord length for format preservation
        )

    @property
    def record_type(self) -> PcbRecordType:
        """
        Return the PCB arc record discriminator.
        """
        return PcbRecordType.ARC

    def layer_state(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> "PcbPrimitiveLayerState":
        """Return the V7-aware layer identity plus stored layer diagnostics."""

        return resolve_pcb_primitive_layer_state(self, registry=registry)

    def layer_ref(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> "PcbLayerRef":
        """Return the V7-aware layer identity for this arc."""

        return self.layer_state(registry=registry).ref

    def parse_from_binary(self, data: bytes, offset: int = 0) -> int:
        """
        Parse ARC record from binary data.

        Args:
            data: Binary data containing the record
            offset: Starting offset in data (default 0)

        Returns:
            Number of bytes consumed

        Raises:
            ValueError: If data is invalid or too short
        """
        if len(data) < offset + 1:
            raise ValueError("Data too short for ARC record")

        cursor = offset

        # Verify type byte
        type_byte = data[cursor]
        if type_byte != PcbRecordType.ARC:
            raise ValueError(
                f"Invalid ARC type byte: 0x{type_byte:02X} "
                f"(expected 0x{int(PcbRecordType.ARC):02X})"
            )
        cursor += 1

        # Parse SubRecord 1: Main data. A subrecord shorter than 45 bytes, or
        # one cut by the stream end, is read from the bytes present over
        # Altium's reader template, as Altium loads it: an omitted link index
        # is unlinked.
        content, cursor, subrecord_len = read_pcb_subrecord(data, cursor)
        self._original_content_len = subrecord_len
        content = template_filled(content, _ARC_READER_TEMPLATE)

        # A 45-byte arc (an older generation) is complete: Altium loads it with the same
        # geometry (AD25 pad-state capture); later fields keep their defaults when
        # absent.
        pos = 0

        # Layer (offset 0)
        self.layer = content[pos]
        pos += 1

        # Flags1 (offset 1): bit0=?, bit1=poly_outline, bit2=~locked, bit3=user_routed
        flags1 = content[pos]
        self._flags1_raw = flags1
        self.is_locked = (flags1 & 0x04) == 0  # Inverted logic: bit set = unlocked
        self.is_polygon_outline = (flags1 & 0x02) != 0
        self.user_routed = (flags1 & 0x08) != 0
        pos += 1

        # Flags2 (offset 2)
        flags2 = content[pos]
        self.is_keepout = flags2 == 2
        pos += 1

        # Net index (offset 3-4)
        self.net_index = struct.unpack("<H", content[pos : pos + 2])[0]
        if self.net_index == PCB_UNLINKED_INDEX:
            self.net_index = None
        pos += 2

        # Polygon index (offset 5-6)
        self.polygon_index = struct.unpack("<H", content[pos : pos + 2])[0]
        pos += 2

        # Component index (offset 7-8)
        self.component_index = struct.unpack("<H", content[pos : pos + 2])[0]
        if self.component_index == PCB_UNLINKED_INDEX:
            self.component_index = None
        pos += 2

        # Union index (offset 9-12): uint32, 0xFFFFFFFF = no union
        self.union_index = struct.unpack("<I", content[pos : pos + 4])[0]
        pos += 4

        # Center point (offset 13-20: 2x int32)
        self.center_x = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4
        self.center_y = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Radius (offset 21-24: uint32)
        self.radius = struct.unpack("<I", content[pos : pos + 4])[0]
        pos += 4

        # Start angle (offset 25-32: double)
        self.start_angle = struct.unpack("<d", content[pos : pos + 8])[0]
        pos += 8

        # End angle (offset 33-40: double)
        self.end_angle = struct.unpack("<d", content[pos : pos + 8])[0]
        pos += 8

        # Width (offset 41-44: uint32)
        self.width = struct.unpack("<I", content[pos : pos + 4])[0]
        pos += 4

        # Subpolyindex (offset 45-46) - not present in very old files (45-byte subrecords)
        if pos + 2 <= len(content):
            self.subpoly_index = struct.unpack("<H", content[pos : pos + 2])[0]
            pos += 2
        else:
            pos = len(content)

        # Trailing fields (offsets 47-59) - not present in pre-AD17 files (56-byte subrecords)
        # Solder mask expansion (offset 47-50, int32, internal units)
        if pos + 4 <= len(content):
            self.solder_mask_expansion = struct.unpack("<i", content[pos : pos + 4])[0]
            pos += 4
        else:
            pos = len(content)

        # Paste mask expansion (offset 51, uint8, always 0 in corpus)
        if pos < len(content):
            self.paste_mask_expansion = content[pos]
            pos += 1

        # V7 layer identifier field (offset 52-55, uint32)
        if pos + 4 <= len(content):
            self.v7_layer_id = struct.unpack("<I", content[pos : pos + 4])[0]
            pos += 4

        # Keepout restrictions bitmask (offset 56)
        if pos < len(content):
            self.keepout_restrictions = content[pos]
            pos += 1
        else:
            # Saved before the field existed: Altium reads its prefilled value.
            self.keepout_restrictions = pcb_keepout_reader_default(self.is_keepout)

        # Reserved tail (offset 57-59, always 0)
        self._reserved_tail = (
            content[pos : pos + 3] if pos + 3 <= len(content) else b"\x00" * 3
        )

        # Store raw binary for round-trip (includes optional keepout data)
        self._raw_binary = data[offset:cursor]
        self._raw_binary_signature = self._state_signature()

        return cursor - offset

    def _state_signature(self) -> tuple:
        """
        Return a stable signature of all ARC fields for dirty-state detection.
        """
        return (
            int(self.layer),
            bool(self.is_locked),
            bool(self.is_polygon_outline),
            bool(self.is_keepout),
            bool(self.user_routed),
            int(self._flags1_raw),
            -1 if self.net_index is None else int(self.net_index),
            int(self.polygon_index),
            -1 if self.component_index is None else int(self.component_index),
            int(self.union_index),
            int(self.center_x),
            int(self.center_y),
            int(self.radius),
            # Numeric equality would hide signed-zero edits and NaN payload changes.
            struct.pack("<d", self.start_angle),
            struct.pack("<d", self.end_angle),
            int(self.width),
            int(self.subpoly_index),
            int(self.solder_mask_expansion),
            int(self.paste_mask_expansion),
            int(self.v7_layer_id),
            int(self.keepout_restrictions),
            bytes(self._reserved_tail),
        )

    def serialize_to_binary(self) -> bytes:
        """
        Serialize ARC record to binary format.

        Returns:
            Binary data ready to write to stream

        Strategy:
            For round-trip, use stored raw binary if available.
            Otherwise, construct from scratch with all known fields.
        """
        state_sig = self._state_signature()
        cached_sig = getattr(self, "_raw_binary_signature", None)
        if self._raw_binary is not None and cached_sig == state_sig:
            return self._raw_binary

        # Create from scratch
        # Build SubRecord content
        content = bytearray()

        # Layer (offset 0)
        content.append(self.layer)

        # Flags1 (offset 1): reconstruct from raw, updating known semantic bits
        flags1 = self._flags1_raw & ~0x0E  # Clear bits 1,2,3 (known semantics)
        if self.is_polygon_outline:
            flags1 |= 0x02
        if not self.is_locked:  # Inverted logic: bit set = unlocked
            flags1 |= 0x04
        if self.user_routed:
            flags1 |= 0x08
        content.append(flags1)

        # Flags2 (offset 2)
        flags2 = 2 if self.is_keepout else 0
        content.append(flags2)

        # Net index (offset 3-4)
        net_idx = self.net_index if self.net_index is not None else PCB_UNLINKED_INDEX
        content.extend(struct.pack("<H", net_idx))

        # Polygon index (offset 5-6)
        content.extend(struct.pack("<H", self.polygon_index))

        # Component index (offset 7-8)
        comp_idx = (
            self.component_index
            if self.component_index is not None
            else PCB_UNLINKED_INDEX
        )
        content.extend(struct.pack("<H", comp_idx))

        # Union index (offset 9-12)
        content.extend(struct.pack("<I", self.union_index))

        # Center point (offset 13-20)
        content.extend(struct.pack("<i", self.center_x))
        content.extend(struct.pack("<i", self.center_y))

        # Radius (offset 21-24)
        content.extend(struct.pack("<I", self.radius))

        # Start angle (offset 25-32)
        content.extend(struct.pack("<d", self.start_angle))

        # End angle (offset 33-40)
        content.extend(struct.pack("<d", self.end_angle))

        # Width (offset 41-44)
        content.extend(struct.pack("<I", self.width))

        # Trailing fields use remaining-bytes approach to preserve original
        # subrecord size across three format generations:
        # - Very old (45B): stops after width, no subpoly_index
        # - Old (47B): stops after subpoly_index, no solder_mask_expansion
        # - Modern (60B): all fields including keepout_restrictions + reserved_tail
        target_len = self._original_content_len
        remaining = target_len - len(content)

        # Subpolyindex (offset 45-46)
        if remaining >= 2:
            content.extend(struct.pack("<H", self.subpoly_index))
            remaining = target_len - len(content)
        else:
            remaining = 0

        # Solder mask expansion (offset 47-50, int32)
        if remaining >= 4:
            content.extend(struct.pack("<i", self.solder_mask_expansion))
            remaining = target_len - len(content)

        # Paste mask expansion (offset 51, uint8)
        if remaining >= 1:
            content.append(self.paste_mask_expansion & 0xFF)
            remaining = target_len - len(content)

        # V7 Layer ID (offset 52-55, uint32)
        if remaining >= 4:
            content.extend(struct.pack("<I", self.v7_layer_id))
            remaining = target_len - len(content)

        # Keepout restrictions (offset 56)
        if remaining >= 1:
            content.append(self.keepout_restrictions & 0xFF)
            remaining = target_len - len(content)

        # Reserved tail (offset 57-59)
        if remaining > 0:
            tail = bytes(self._reserved_tail[:remaining]).ljust(remaining, b"\x00")
            content.extend(tail)

        # Build full record: [type byte] [SubRecord]
        record = bytearray()
        record.append(0x01)  # Type byte

        # SubRecord: [length (uint32)] [content]
        record.extend(struct.pack("<I", len(content)))
        record.extend(content)

        result = bytes(record)
        self._raw_binary = result
        self._raw_binary_signature = state_sig
        return result

    @property
    def signed_radius(self) -> int:
        """The saved radius as Altium reads it: a signed 32-bit coordinate.

        ``radius`` keeps the saved 32 bits unsigned (as Rust's ``radius``
        does). Altium's reader keeps the bits as a signed coordinate and
        places the ends at the centre plus this radius times (cos, sin), so a
        negative radius draws the arc of its magnitude turned half a turn
        (Rust ``PcbArc::signed_radius``).
        """
        bits = int(self.radius) & 0xFFFFFFFF
        return bits - (1 << 32) if bits & 0x80000000 else bits

    @property
    def center_x_mils(self) -> float:
        """
        Get center X in mils.
        """
        return self._from_internal_units(self.center_x)

    @property
    def center_y_mils(self) -> float:
        """
        Get center Y in mils.
        """
        return self._from_internal_units(self.center_y)

    @property
    def radius_mils(self) -> float:
        """
        Get radius in mils.
        """
        return self._from_internal_units(self.radius)

    def __repr__(self) -> str:
        return (
            f"<AltiumPcbArc layer={self.layer} "
            f"center=({self.center_x_mils:.2f}, {self.center_y_mils:.2f}) "
            f"radius={self.radius_mils:.2f}mil "
            f"angles={self.start_angle:.1f}deg->{self.end_angle:.1f}deg>"
        )
