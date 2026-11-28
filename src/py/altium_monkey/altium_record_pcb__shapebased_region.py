"""
Altium PCB ShapeBasedRegion Record

Represents RENDERED polygon geometry (filled copper) from ShapeBasedRegions6/Data stream.
This is different from Polygons6 which contains polygon DEFINITIONS.

ShapeBasedRegions contain the actual filled copper after Altium computes thermal reliefs,
spoke connections, clearances, and dead copper removal.
"""

import logging
import math
import struct
from typing import TYPE_CHECKING

from .altium_pcb_keepout import (
    PCB_KEEPOUT_RESTRICTION_ALL_MASK,
    pcb_keepout_restrictions_property_key,
    pcb_keepout_restrictions_write_key,
)
from .altium_pcb_layer_ref import PcbLayerRef, resolve_pcb_primitive_layer_state
from .altium_pcb_property_helpers import parse_pcb_int_property as _property_int
from .altium_pcb_text_codec import decode_pcb_ansi, encode_pcb_ansi
from .altium_pcb_enums import PcbRegionKind, pcb_region_kind_to_native_kind
from .altium_record_types import (
    PCB_UNLINKED_INDEX,
    PcbGraphicalObject,
    PcbRecordType,
    PcbV7LayerTokenMixin,
)

if TYPE_CHECKING:
    from .altium_pcb_layer_ref import PcbLayerRegistry, PcbPrimitiveLayerState

log = logging.getLogger(__name__)


class PcbExtendedVertex:
    """
    Extended vertex format with arc support.

    Used in ShapeBasedRegions6 for outline vertices.
    Total size: 37 bytes per vertex.
    """

    def __init__(self) -> None:
        self._is_round_raw: int = 0  # Raw byte value (0=line, non-zero=arc)
        self.x: int = 0  # Position X (internal units)
        self.y: int = 0  # Position Y (internal units)
        self.center_x: int = 0  # Arc center X (internal units)
        self.center_y: int = 0  # Arc center Y (internal units)
        self.radius: int = 0  # Arc radius (internal units)
        self.start_angle: float = 0.0  # Arc start angle (degrees)
        self.end_angle: float = 0.0  # Arc end angle (degrees)
        # The position as saved, where the record saves it as a binary64 (a
        # component body's line outline), before ``x`` and ``y`` round it to
        # whole units; None where the record saves whole units.
        self.saved_x: float | None = None
        self.saved_y: float | None = None

    @property
    def is_round(self) -> bool:
        """
        False=line segment, True=arc.
        """
        return self._is_round_raw != 0

    @is_round.setter
    def is_round(self, value: bool) -> None:
        self._is_round_raw = 1 if value else 0

    @property
    def x_mils(self) -> float:
        """
        X position in mils.
        """
        return self.x / 10000.0

    @property
    def y_mils(self) -> float:
        """
        Y position in mils.
        """
        return self.y / 10000.0

    @property
    def center_x_mils(self) -> float:
        """
        Arc center X in mils.
        """
        return self.center_x / 10000.0

    @property
    def center_y_mils(self) -> float:
        """
        Arc center Y in mils.
        """
        return self.center_y / 10000.0

    @property
    def radius_mils(self) -> float:
        """
        Arc radius in mils.
        """
        return self.radius / 10000.0

    def __repr__(self) -> str:
        """
        Developer representation.
        """
        if self.is_round:
            return (
                f"PcbExtendedVertex(arc, pos=({self.x_mils:.2f}, {self.y_mils:.2f}), "
                f"center=({self.center_x_mils:.2f}, {self.center_y_mils:.2f}), "
                f"r={self.radius_mils:.2f})"
            )
        else:
            return (
                f"PcbExtendedVertex(line, pos=({self.x_mils:.2f}, {self.y_mils:.2f}))"
            )


class PcbSimpleVertex:
    """
    Simple vertex format (double precision coordinates).

    Used for hole vertices in ShapeBasedRegions6.
    Total size: 16 bytes per vertex.
    """

    def __init__(self) -> None:
        self.x: float = 0.0  # Position X (double, in internal units)
        self.y: float = 0.0  # Position Y (double, in internal units)

    @property
    def x_mils(self) -> float:
        """
        X position in mils.
        """
        return self.x / 10000.0

    @property
    def y_mils(self) -> float:
        """
        Y position in mils.
        """
        return self.y / 10000.0

    def __repr__(self) -> str:
        """
        Developer representation.
        """
        return f"PcbSimpleVertex(pos=({self.x_mils:.2f}, {self.y_mils:.2f}))"


class AltiumPcbShapeBasedRegion(PcbV7LayerTokenMixin, PcbGraphicalObject):
    """
    Shape-based PCB region primitive record.

    Represents RENDERED polygon geometry (filled copper).
    This is the actual copper after Altium computes thermal reliefs, clearances, etc.

    Different from Polygons6 which contains polygon DEFINITIONS.

    Based on record format's AREGION6 parser:
    Attributes:
        layer: PCB layer (1=TOP, 32=BOTTOM, etc.)
        is_locked: Is region locked
        is_keepout: Is keepout region
        net_index: Net index (uint16)
        polygon_index: Polygon index (uint16)
        component_index: Component index (uint16; None when free, 0xFFFF saved)
        hole_count: Number of holes/cutouts

        # Properties (text fields)
        kind: Region type (COPPER, BOARD_CUTOUT, POLYGON_CUTOUT, etc.)
        is_shapebased: TRUE for rendered geometry
        subpoly_index: Sub-polygon index
        keepout_restrictions: Keepout restrictions bitmask (default 0x1F)
        union_index: Union index for polygon grouping

        # Geometry
        outline: List of PcbExtendedVertex (outline vertices with arc support)
        holes: List of lists of PcbSimpleVertex (hole vertices)
    """

    def __init__(self) -> None:
        super().__init__()

        # Header fields
        self.layer: int = 1  # Default to TOP layer
        self.is_locked: bool = False
        self.is_keepout: bool = False
        self.net_index: int | None = PCB_UNLINKED_INDEX
        self.polygon_index: int = PCB_UNLINKED_INDEX
        # None when free, as the Regions6 reader keeps it (0xFFFF saved).
        self.component_index: int | None = None
        self.hole_count: int = 0

        # Properties
        self.kind: PcbRegionKind = PcbRegionKind.COPPER
        self.is_board_cutout: bool = False
        self.is_shapebased: bool = False
        self.subpoly_index: int = 0
        self.keepout_restrictions: int = 0x1F
        self.union_index: int = 0

        # Geometry
        self.outline: list[PcbExtendedVertex] = []
        self.holes: list[list[PcbSimpleVertex]] = []

        # Raw properties dict
        self.properties: dict[str, str] = {}

        # Raw byte preservation for round-trip
        self._flags1_raw: int = 0x04  # Full raw flags1 byte
        self._header_skip5: bytes = b"\x00" * 5  # 5 bytes at SR1 offsets 9-13
        self._header_skip2: bytes = b"\x00" * 2  # 2 bytes at SR1 offsets 16-17
        self._raw_properties_bytes: bytes | None = None  # Original props chunk
        self._props_has_trailing_null: bool = (
            False  # Null terminator after props_len bytes
        )
        self._properties_include_keepout_restrictions: bool = True
        self._sr1_length_bytes: bytes | None = None  # Original 4-byte SR1 length field

    @property
    def outline_vertices(self) -> list[PcbExtendedVertex]:
        return self.outline

    @outline_vertices.setter
    def outline_vertices(self, vertices: list[PcbExtendedVertex]) -> None:
        self.outline = vertices

    @property
    def hole_vertices(self) -> list[list[PcbSimpleVertex]]:
        return self.holes

    @hole_vertices.setter
    def hole_vertices(self, vertices: list[list[PcbSimpleVertex]]) -> None:
        self.holes = vertices

    def parse_from_binary(self, data: bytes, offset: int = 0) -> int:
        """
        Parse ShapeBasedRegion record from binary data.

        Based on record format's AREGION6 constructor with aExtendedVertices=True.

        Args:
            data: Binary data buffer
            offset: Starting offset in buffer

        Returns:
            Number of bytes consumed

        Raises:
            ValueError: If record type is not 0x0B (REGION)
            struct.error: If binary data is malformed
        """
        original_offset = offset

        # Type byte verification
        type_byte = data[offset]
        if type_byte != PcbRecordType.REGION:
            raise ValueError(
                f"Expected REGION type 0x{int(PcbRecordType.REGION):02X}, "
                f"got 0x{type_byte:02X}"
            )
        offset += 1

        # Retain the source prefix for exact unchanged replay.
        self._sr1_length_bytes = bytes(data[offset : offset + 4])
        offset += 4

        # Layer
        self.layer = data[offset]
        offset += 1

        # Flags1 (bit 0x04 inverted = is_locked)
        flags1 = data[offset]
        self._flags1_raw = flags1
        self.is_locked = (flags1 & 0x04) == 0
        self.is_polygon_outline = (flags1 & 0x02) != 0
        offset += 1

        # Flags2 (value 2 = is_keepout)
        flags2 = data[offset]
        self.is_keepout = flags2 == 2
        offset += 1

        # Net, polygon, component indices
        self.net_index = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        self.polygon_index = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        self.component_index = struct.unpack_from("<H", data, offset)[0]
        # A free region saves 0xFFFF; None, as the Regions6 reader reads its
        # twin, so the two records of one region compare equal.
        if self.component_index == PCB_UNLINKED_INDEX:
            self.component_index = None
        offset += 2

        # Preserve 5 raw bytes (union_index-like + unknown)
        self._header_skip5 = bytes(data[offset : offset + 5])
        offset += 5

        # Hole count
        self.hole_count = struct.unpack_from("<H", data, offset)[0]
        offset += 2

        # Preserve 2 raw bytes
        self._header_skip2 = bytes(data[offset : offset + 2])
        offset += 2

        # Properties (length-prefixed text, may include trailing null in length)
        props_len = struct.unpack_from("<I", data, offset)[0]
        offset += 4

        # Save raw properties bytes for byte-identical round-trip
        props_raw = data[offset : offset + props_len]
        self._raw_properties_bytes = bytes(props_raw)

        # Read and parse properties text (strip trailing null if present)
        props_text = decode_pcb_ansi(props_raw).rstrip("\x00")
        offset += props_len

        # Parse properties
        self.properties = {}
        for pair in props_text.split("|"):
            if "=" in pair:
                key, value = pair.split("=", 1)
                self.properties[key] = value
        self._properties_include_keepout_restrictions = (
            pcb_keepout_restrictions_property_key(self.properties) in self.properties
        )

        # An included terminator must not consume a zero low byte of the count.
        self._props_has_trailing_null = (
            not props_raw.endswith(b"\x00") and offset < len(data) and data[offset] == 0
        )
        if self._props_has_trailing_null:
            offset += 1

        # Parse properties
        self._parse_properties()

        # Outline vertices count
        num_outline_vertices = struct.unpack_from("<I", data, offset)[0]
        offset += 4

        # ShapeBasedRegions use extended vertices with closing vertex added
        num_outline_vertices += 1

        # Parse outline vertices (extended format: 37 bytes each)
        self.outline = []
        for i in range(num_outline_vertices):
            vertex = PcbExtendedVertex()

            # isRound (uint8) - preserve raw byte for round-trip
            vertex._is_round_raw = data[offset]
            offset += 1

            # Position X, Y (int32 each)
            vertex.x = struct.unpack_from("<i", data, offset)[0]
            offset += 4
            vertex.y = struct.unpack_from("<i", data, offset)[0]
            offset += 4

            # Center X, Y (int32 each)
            vertex.center_x = struct.unpack_from("<i", data, offset)[0]
            offset += 4
            vertex.center_y = struct.unpack_from("<i", data, offset)[0]
            offset += 4

            # Radius (int32)
            vertex.radius = struct.unpack_from("<i", data, offset)[0]
            offset += 4

            # Start angle, end angle (double each, 8 bytes)
            vertex.start_angle = struct.unpack_from("<d", data, offset)[0]
            offset += 8
            vertex.end_angle = struct.unpack_from("<d", data, offset)[0]
            offset += 8

            self.outline.append(vertex)

        # Parse holes
        self.holes = []
        for k in range(self.hole_count):
            num_hole_vertices = struct.unpack_from("<I", data, offset)[0]
            offset += 4

            hole_vertices = []
            for i in range(num_hole_vertices):
                vertex = PcbSimpleVertex()

                # X, Y (double each, 8 bytes)
                vertex.x = struct.unpack_from("<d", data, offset)[0]
                offset += 8
                vertex.y = struct.unpack_from("<d", data, offset)[0]
                offset += 8

                hole_vertices.append(vertex)

            self.holes.append(hole_vertices)

        # Calculate bytes consumed
        bytes_consumed = offset - original_offset

        self._raw_binary = data[original_offset:offset]
        self._raw_binary_signature = self._state_signature()
        return bytes_consumed

    def _parse_properties(self) -> None:
        """
        Parse properties dict into typed fields.
        """
        # KIND field determines region type. A value that is not a number
        # reads as its default and stays in `properties`; no evidence Altium
        # drops the region for it.
        pkind = _property_int(self.properties, "KIND")
        is_cutout = self.properties.get("ISBOARDCUTOUT", "FALSE").upper() == "TRUE"

        if pkind == 0:
            if is_cutout:
                self.kind = PcbRegionKind.BOARD_CUTOUT
            else:
                self.kind = PcbRegionKind.COPPER
        elif pkind == 1:
            self.kind = PcbRegionKind.POLYGON_CUTOUT
        elif pkind == 2:
            self.kind = PcbRegionKind.DASHED_OUTLINE
        elif pkind == 3:
            self.kind = PcbRegionKind.UNKNOWN_3
        elif pkind == 4:
            self.kind = PcbRegionKind.CAVITY_DEFINITION
        else:
            self.kind = PcbRegionKind.UNKNOWN

        # Other properties
        self.is_shapebased = (
            self.properties.get("ISSHAPEBASED", "FALSE").upper() == "TRUE"
        )
        self.subpoly_index = _property_int(self.properties, "SUBPOLYINDEX")
        self.keepout_restrictions = _property_int(
            self.properties,
            pcb_keepout_restrictions_property_key(self.properties),
            PCB_KEEPOUT_RESTRICTION_ALL_MASK,
        )
        self.union_index = _property_int(self.properties, "UNIONINDEX")

    @staticmethod
    def _parse_mil_value(value_str: object) -> int:
        """
        Parse an Altium '<number>mil' value to internal units.
        """
        text = str(value_str).replace("mil", "").replace("\x00", "").strip()
        if text:
            try:
                return int(round(float(text) * 10000))
            except (ValueError, OverflowError):
                return 0
        return 0

    @property
    def region_kind(self) -> PcbRegionKind:
        """
        Return the semantic public region kind for this shape-based record.
        """
        return self.kind

    @property
    def cavity_height_mils(self) -> float:
        """
        Cavity definition height in mils.
        """
        return (
            self._parse_mil_value(self.properties.get("CAVITYHEIGHT", "0mil")) / 10000.0
        )

    def _state_signature(self) -> tuple:
        """
        Return a stable signature of semantically known shape-based fields.
        """
        return (
            int(self.layer),
            int(self.net_index) if self.net_index is not None else PCB_UNLINKED_INDEX,
            int(self.polygon_index),
            int(self.component_index)
            if self.component_index is not None
            else PCB_UNLINKED_INDEX,
            bool(self.is_locked),
            bool(self.is_keepout),
            int(self._flags1_raw),
            self._header_skip5,
            self._header_skip2,
            self._raw_properties_bytes,
            bool(self._props_has_trailing_null),
            self._sr1_length_bytes,
            bool(self._properties_include_keepout_restrictions),
            int(self.kind),
            bool(self.is_shapebased),
            int(self.subpoly_index),
            int(self.keepout_restrictions),
            int(self.union_index),
            tuple(
                (
                    int(v._is_round_raw),
                    int(v.x),
                    int(v.y),
                    int(v.center_x),
                    int(v.center_y),
                    int(v.radius),
                    struct.pack("<d", v.start_angle),
                    struct.pack("<d", v.end_angle),
                )
                for v in self.outline
            ),
            tuple(
                tuple(struct.pack("<dd", v.x, v.y) for v in hole) for hole in self.holes
            ),
            tuple(sorted((str(k), str(v)) for k, v in self.properties.items())),
        )

    def _properties_string(self) -> str:
        """
        Build pipe-separated properties string from object state.
        """
        props: dict[str, str] = {str(k): str(v) for k, v in self.properties.items()}

        kind_value = pcb_region_kind_to_native_kind(self.kind)
        is_board_cutout = False
        if self.kind == PcbRegionKind.BOARD_CUTOUT:
            kind_value = 0
            is_board_cutout = True
        elif self.kind == PcbRegionKind.POLYGON_CUTOUT:
            kind_value = 1

        props["KIND"] = str(kind_value)
        props["ISBOARDCUTOUT"] = "TRUE" if is_board_cutout else "FALSE"
        props["ISSHAPEBASED"] = "TRUE" if self.is_shapebased else "FALSE"
        props["SUBPOLYINDEX"] = str(int(self.subpoly_index))
        keepout_key = pcb_keepout_restrictions_write_key(props)
        if self._properties_include_keepout_restrictions or keepout_key in props:
            props[keepout_key] = str(int(self.keepout_restrictions))
        props["UNIONINDEX"] = str(int(self.union_index))
        return "|".join(f"{k}={v}" for k, v in props.items())

    @staticmethod
    def _outline_for_write(
        vertices: list[PcbExtendedVertex],
    ) -> list[PcbExtendedVertex]:
        """
        Ensure an explicit closing vertex exists for shape-based encoding.
        """
        if not vertices:
            return []
        first = vertices[0]
        last = vertices[-1]
        if int(first.x) == int(last.x) and int(first.y) == int(last.y):
            return list(vertices)
        closing = PcbExtendedVertex()
        closing.is_round = first.is_round
        closing.x = int(first.x)
        closing.y = int(first.y)
        closing.center_x = int(first.center_x)
        closing.center_y = int(first.center_y)
        closing.radius = int(first.radius)
        closing.start_angle = float(first.start_angle)
        closing.end_angle = float(first.end_angle)
        out = list(vertices)
        out.append(closing)
        return out

    def _validate_geometry_counts(self) -> None:
        """Reject geometry that cannot be represented by the physical counts."""
        if not self.outline or len(self.outline) - 1 > 0xFFFFFFFF:
            raise ValueError(
                "ShapeBasedRegion requires 1 through 2**32 outline vertices"
            )
        if len(self.holes) > 0xFFFF:
            raise ValueError("ShapeBasedRegion hole count exceeds uint16")
        if any(len(hole) > 0xFFFFFFFF for hole in self.holes):
            raise ValueError("ShapeBasedRegion hole vertex count exceeds uint32")

    def serialize_to_binary(self) -> bytes:
        """
        Serialize ShapeBasedRegion record to binary format.

        Reuses raw binary only when semantic fields are unchanged.
        """
        state_sig = self._state_signature()
        cached_sig = getattr(self, "_raw_binary_signature", None)
        if self._raw_binary is not None and cached_sig == state_sig:
            return self._raw_binary

        self._validate_geometry_counts()
        subrecord = bytearray()
        subrecord.append(max(0, min(255, int(self.layer))))
        # Flags1: preserve raw byte, update only known semantic bits
        flags1 = self._flags1_raw & ~0x06  # Clear bits 1,2 (known semantics)
        if self.is_polygon_outline:
            flags1 |= 0x02
        if not self.is_locked:
            flags1 |= 0x04
        subrecord.append(flags1)
        subrecord.append(0x02 if self.is_keepout else 0x00)

        net_index = (
            PCB_UNLINKED_INDEX
            if self.net_index is None
            else max(0, min(0xFFFF, int(self.net_index)))
        )
        comp_index = (
            PCB_UNLINKED_INDEX
            if self.component_index is None
            else max(0, min(0xFFFF, int(self.component_index)))
        )
        subrecord.extend(struct.pack("<H", net_index))
        subrecord.extend(
            struct.pack("<H", max(0, min(0xFFFF, int(self.polygon_index))))
        )
        subrecord.extend(struct.pack("<H", comp_index))
        subrecord.extend(self._header_skip5)

        holes = self.holes or []
        subrecord.extend(struct.pack("<H", len(holes)))
        subrecord.extend(self._header_skip2)

        # Properties: replay raw bytes for byte-identical round-trip
        if self._raw_properties_bytes is not None:
            subrecord.extend(struct.pack("<I", len(self._raw_properties_bytes)))
            subrecord.extend(self._raw_properties_bytes)
            if self._props_has_trailing_null:
                subrecord.extend(b"\x00")
        else:
            props_bytes = encode_pcb_ansi(self._properties_string())
            # Altium counts the properties' terminator in their length. A
            # length without it lets a reader take the outline count's zero
            # low byte (a one-point outline saves count 0) as the terminator.
            if not self._props_has_trailing_null and not props_bytes.endswith(b"\x00"):
                props_bytes += b"\x00"
            subrecord.extend(struct.pack("<I", len(props_bytes)))
            subrecord.extend(props_bytes)
            if self._props_has_trailing_null:
                subrecord.extend(b"\x00")

        # Write outline vertices directly - self.outline already includes the
        # closing vertex from parsing (parser reads count+1 vertices).
        # Don't use _outline_for_write which may add an extra closing vertex.
        count_without_closing = max(0, len(self.outline) - 1)
        subrecord.extend(struct.pack("<I", count_without_closing))
        for vertex in self.outline:
            subrecord.append(vertex._is_round_raw & 0xFF)
            subrecord.extend(struct.pack("<i", int(vertex.x)))
            subrecord.extend(struct.pack("<i", int(vertex.y)))
            subrecord.extend(struct.pack("<i", int(vertex.center_x)))
            subrecord.extend(struct.pack("<i", int(vertex.center_y)))
            subrecord.extend(struct.pack("<i", int(vertex.radius)))
            subrecord.extend(struct.pack("<d", float(vertex.start_angle)))
            subrecord.extend(struct.pack("<d", float(vertex.end_angle)))

        for hole in holes:
            subrecord.extend(struct.pack("<I", len(hole)))
            for vertex in hole:
                subrecord.extend(struct.pack("<d", float(vertex.x)))
                subrecord.extend(struct.pack("<d", float(vertex.y)))

        record = bytearray()
        record.append(0x0B)
        record.extend(struct.pack("<I", len(subrecord)))
        record.extend(subrecord)

        result = bytes(record)
        self._raw_binary = result
        self._raw_binary_signature = state_sig
        return result

    @property
    def record_type(self) -> PcbRecordType:
        """
        Return the PCB region record discriminator.
        """
        return PcbRecordType.REGION

    def layer_state(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> "PcbPrimitiveLayerState":
        """Return the V7-aware layer identity plus stored layer diagnostics."""

        return resolve_pcb_primitive_layer_state(
            self,
            registry=registry,
            v7_saved_layer_id_field=None,
            v7_layer_token_field="v7_layer",
        )

    def layer_ref(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> "PcbLayerRef":
        """Return the V7-aware layer identity for this shape-based region."""

        return self.layer_state(registry=registry).ref

    def __str__(self) -> str:
        """
        String representation.
        """
        return (
            f"AltiumPcbShapeBasedRegion(layer={self.layer}, kind={self.kind.name}, "
            f"{len(self.outline)} vertices, {len(self.holes)} holes)"
        )

    def __repr__(self) -> str:
        """
        Developer representation.
        """
        return (
            f"AltiumPcbShapeBasedRegion(layer={self.layer}, kind={self.kind.name}, "
            f"net={self.net_index}, poly={self.polygon_index}, "
            f"outline={len(self.outline)}, holes={len(self.holes)})"
        )

    @staticmethod
    def _outline_vertices_without_closing_duplicate(
        vertices: list[PcbExtendedVertex],
    ) -> list[PcbExtendedVertex]:
        """
        Trim duplicated closing vertex emitted by ShapeBasedRegions stream.
        """
        if len(vertices) < 2:
            return vertices

        first = vertices[0]
        last = vertices[-1]
        if math.isclose(first.x_mils, last.x_mils, abs_tol=1e-6) and math.isclose(
            first.y_mils, last.y_mils, abs_tol=1e-6
        ):
            return vertices[:-1]

        return vertices
