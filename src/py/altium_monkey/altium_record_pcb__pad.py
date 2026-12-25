"""
Parse PCB pad primitive records.
"""

import logging
import math
import struct
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    Mapping,
    NamedTuple,
    TypedDict,
    TypeVar,
    cast,
)

from .altium_pcb_subrecord import (
    pcb_primitive_reader_template,
    read_pcb_subrecord,
    template_filled,
)
from .altium_pcb_enums import PadShape
from .altium_pcb_layer_ref import PcbLayerRef, resolve_pcb_primitive_layer_state
from .altium_pcb_text_codec import decode_pcb_ansi, encode_pcb_pascal
from .altium_pcb_mask_paste_rules import (
    has_pad_paste_opening,
    is_pad_solder_mask_only,
    should_force_pad_copper_render,
)
from .altium_pcb_hole_tolerance import (
    PCB_HOLE_TOLERANCE_UNSET,
    hole_tolerance_internal_from_mils,
    hole_tolerance_mils_from_internal,
)
from .altium_record_types import (
    PCB_UNLINKED_INDEX,
    MAX_INDEXED_ITEMS_PER_RECORD,
    PcbGraphicalObject,
    PcbLayer,
    PcbRecordType,
)

if TYPE_CHECKING:
    from .altium_pcb_layer_ref import PcbLayerRegistry, PcbPrimitiveLayerState


_MIL_TO_MM = 0.0254
# The exact types a state signature keeps as they are; ``_freeze`` takes them
# without a call, as a pad's state holds thousands of them.
_FROZEN_ATOMS = frozenset({type(None), bool, int, float, str, bytes})


@dataclass(frozen=True)
class PcbPadPasteSettings:
    """A pad's paste settings in its main-block extension: the flag byte
    +185 and the percentage at +186. Altium 26.10.1.6's pad reader reads the
    extension from +176 and applies them (the Pads6 record notes)."""

    flags: int
    # The percentage's IEEE 754 bits (+186); see ``percent``.
    percent_bits: int

    # ENABLED is saved; without it the paste is on.
    ENABLED_SAVED: ClassVar[int] = 0x01
    # The paste is on (PasteMaskEnabled).
    ENABLED: ClassVar[int] = 0x02
    # The expansion is a percentage (PasteMaskUsePercent).
    USE_PERCENT: ClassVar[int] = 0x04
    # A through-hole pad in Manual mode opens Top Paste, Bottom Paste.
    TOP: ClassVar[int] = 0x08
    BOTTOM: ClassVar[int] = 0x10

    @property
    def enabled(self) -> bool:
        """ENABLED where ENABLED_SAVED is set, else on."""
        return not self.flags & self.ENABLED_SAVED or bool(self.flags & self.ENABLED)

    @property
    def use_percent(self) -> bool:
        return bool(self.flags & self.USE_PERCENT)

    @property
    def percent(self) -> float:
        return struct.unpack("<d", struct.pack("<Q", self.percent_bits))[0]

    @property
    def percent_is_zero(self) -> bool:
        """A zero percentage, of either sign: no bits but the sign."""
        return self.percent_bits & ~(1 << 63) == 0

    def opens(self, side: Literal["top", "bottom"]) -> bool:
        """Whether the pad's own flag opens paste on a side; Altium takes a
        side's paste from it only in Manual paste mode."""
        return bool(self.flags & (self.TOP if side == "top" else self.BOTTOM))


_MASK_EXPANSION_MODE_MANUAL = 2

log = logging.getLogger(__name__)


_PAD_THERMAL_PROFILE_LENGTH = 30
_PAD_THERMAL_PROFILE_TAIL = b"\x00\xf0\x49\x02\x00\x00\x00"


class PcbPadThermalProfile(NamedTuple):
    """
    One saved per-layer thermal relief profile of a pad (Altium's
    ``THERMALPROFILE*`` properties). Lengths are internal units.
    """

    layer: int
    """Saved legacy layer id (``THERMALPROFILELAYER``)."""
    defined_type: int
    """``1`` is "User type profile"; Altium drops a ``0`` entry."""
    connect_style: int
    """``0`` Relief, ``1`` Direct, ``2`` NoConnect."""
    air_gap_width: int
    conductor_width: int
    rotation: int
    """``0`` is "45 Angle", ``1`` "90 Angle"."""
    entries: int
    expansion: int
    unreported_tail: bytes
    """Bytes +23..+29: conductor_by_pad_edge, min_distance, enable_min_distance, use_custom_relief."""

    @property
    def conductor_by_pad_edge(self) -> bool:
        """Byte +23: whether conductors attach by pad edge."""
        return len(self.unreported_tail) >= 1 and self.unreported_tail[0] != 0

    @property
    def min_distance(self) -> int:
        """Bytes +24..+28: minimum conductor distance in internal units (default 150000)."""
        if len(self.unreported_tail) < 5:
            return 150_000
        return struct.unpack_from("<i", self.unreported_tail, 1)[0]

    @property
    def enable_min_distance(self) -> bool:
        """Byte +28: whether minimum conductor distance is enforced."""
        return len(self.unreported_tail) >= 6 and self.unreported_tail[5] != 0

    @property
    def use_custom_relief(self) -> bool:
        """Byte +29: whether custom relief settings are active."""
        return len(self.unreported_tail) >= 7 and self.unreported_tail[6] != 0


def decode_pcb_thermal_profile(entry: bytes) -> PcbPadThermalProfile:
    """Decode one 30-byte thermal relief profile entry (pads and vias)."""
    layer, defined_type, connect_style, air_gap, conductor = struct.unpack_from(
        "<IBBii", entry, 0
    )
    rotation, entries, expansion = struct.unpack_from("<BIi", entry, 14)
    return PcbPadThermalProfile(
        layer=layer,
        defined_type=defined_type,
        connect_style=connect_style,
        air_gap_width=air_gap,
        conductor_width=conductor,
        rotation=rotation,
        entries=entries,
        expansion=expansion,
        unreported_tail=bytes(entry[23:]),
    )


def encode_pcb_thermal_profile(
    profile: PcbPadThermalProfile, *, layer: int | None = None
) -> bytes:
    """Encode one 30-byte thermal relief profile entry (pads and vias)."""
    tail = (
        bytes(profile.unreported_tail)
        if len(profile.unreported_tail) == 7
        else _PAD_THERMAL_PROFILE_TAIL
    )
    resolved_layer = int(profile.layer) if layer is None else int(layer)
    return (
        struct.pack(
            "<IBBiiBIi",
            resolved_layer,
            int(profile.defined_type) & 0xFF,
            int(profile.connect_style) & 0xFF,
            int(profile.air_gap_width),
            int(profile.conductor_width),
            int(profile.rotation) & 0xFF,
            int(profile.entries),
            int(profile.expansion),
        )
        + tail
    )


_FullStackRow = tuple[int, int, int, int, int, int]
_Lane = TypeVar("_Lane")


def _swap_outer_copper_lanes(lanes: list[_Lane]) -> None:
    """Exchange the Top and Bottom entries of a 32-lane copper array."""
    if len(lanes) > _PAD_BOTTOM_COPPER_LANE:
        top, bottom = _PAD_TOP_COPPER_LANE, _PAD_BOTTOM_COPPER_LANE
        lanes[top], lanes[bottom] = lanes[bottom], lanes[top]


def _full_stack_row_saved_layer(row: _FullStackRow) -> int:
    """
    A full-stack row's layer: its code and mode flags are the low and high
    halves of a saved V7 layer id.
    """
    return ((int(row[1]) & 0xFFFF) << 16) | (int(row[0]) & 0xFFFF)


def _full_stack_row_on_layer(row: _FullStackRow, saved_layer: int) -> _FullStackRow:
    code = saved_layer & 0xFFFF
    signed_code = code - 0x10000 if code & 0x8000 else code
    return (signed_code, (saved_layer >> 16) & 0xFFFF, row[2], row[3], row[4], row[5])


def _full_stack_row_with_body(row: _FullStackRow, body: _FullStackRow) -> _FullStackRow:
    """`row`'s layer with `body`'s shape, size and corner."""
    return (row[0], row[1], body[2], body[3], body[4], body[5])


class _PadSvgGeometryState(TypedDict):
    use_side_expansion: bool
    geometry_layer: PcbLayer
    expansion_iu: int
    base_width_mils: float
    base_height_mils: float
    width_mm: float
    height_mm: float
    cx: float
    cy: float
    half_w: float
    half_h: float
    shape: str | None
    corner_radius_default_percent: int
    rotation: float


_PAD_SVG_SHAPE_CIRCLE = "circle"
_PAD_SVG_SHAPE_RECTANGLE = "rectangle"
_PAD_SVG_SHAPE_OCTAGONAL = "octagonal"
_PAD_SVG_SHAPE_ROUNDED_RECTANGLE = "rounded_rectangle"
_LEGACY_ROUNDED_CORNER_PERCENT = 50

# SubRecord 6 alt_shape values that override the base shape from SubRecord 5.
# Binary format stores a combined shape+subkind encoding; value 9 = RoundedRectangle.
_ALT_SHAPE_OVERRIDE = {
    9: PadShape.ROUNDED_RECTANGLE,
}
_PAD_PIN_PACKAGE_LENGTH_OFFSET = 158
_PAD_HOLE_POSITIVE_TOLERANCE_OFFSET = 162
_PAD_HOLE_NEGATIVE_TOLERANCE_OFFSET = 166
_PAD_EXTENSION_OLD_PROPAGATION_DELAY_OFFSET = 4
_PAD_EXTENSION_PROPAGATION_DELAY_OFFSET = 18
_PAD_EXTENSION_MODERN_LENGTH = 26
_PAD_SECONDS_TO_PS = 1e12
_PAD_SUBRECORD5_EXTENDED_START = 61
# SubRecord 5 bytes through the hole size (offset 45..48).
_PAD_SUBRECORD5_REQUIRED_BYTES = 49
_PAD_SUBRECORD5_READER_TEMPLATE = pcb_primitive_reader_template(
    _PAD_SUBRECORD5_REQUIRED_BYTES
)
_PAD_SUBRECORD5_MODERN_LENGTH = 202
_PAD_JUMPER_ID_OFFSET = 110
_PAD_JUMPER_ID_MIN = -(1 << 31)
_PAD_JUMPER_ID_MAX = (1 << 31) - 1
_PAD_ASSY_TESTPOINT_TOP_OFFSET = 118
_PAD_ASSY_TESTPOINT_BOTTOM_OFFSET = 119
# Main SubRecord 5 +120: the pad saves a separate bottom solder mask
# expansion, the dword at +121 (the Pads6 record notes, "Separate bottom
# solder-mask expansion").
_PAD_SEPARATE_BOTTOM_SOLDER_OFFSET = 120
_PAD_BOTTOM_SOLDER_EXPANSION_OFFSET = 121
_PAD_SOLDERMASK_FROM_HOLE_EDGE_OFFSET = 125
_PAD_FLAGS1_SELECTED = 0x01
# Set for an unlocked pad, clear for a locked one.
_PAD_FLAGS1_UNLOCKED = 0x04
_PAD_FLAGS1_USER_ROUTED = 0x08
_PAD_FLAGS1_TENT_TOP = 0x20
_PAD_FLAGS1_TENT_BOTTOM = 0x40
_PAD_FLAGS1_FAB_TESTPOINT_TOP = 0x80
_PAD_FLAGS2_FAB_TESTPOINT_BOTTOM = 0x01
_PAD_ASSY_TESTPOINT_BYTE_MASK = 0x01
_PAD_SUBRECORD6_GEOMETRY_BYTES = 596
_PAD_REMOVED_COPPER_LAYER_COUNT = 32
_PAD_SUBRECORD6_MAP_END = (
    _PAD_SUBRECORD6_GEOMETRY_BYTES + _PAD_REMOVED_COPPER_LAYER_COUNT
)
_PAD_SUBRECORD6_TABLE_START = _PAD_SUBRECORD6_MAP_END + 8
_PAD_SUBRECORD6_KNOWN_ENTRY_BYTES = 15
_PAD_FULL_STACK_BASE_LAYER_CODE = 4
_PAD_FULL_STACK_BASE_MODE_FLAGS = 0x0180
# Copper lanes in legacy copper-layer order: Top, Mid1..Mid30, Bottom.
_PAD_TOP_COPPER_LANE = 0
_PAD_BOTTOM_COPPER_LANE = 31
_SIDED_LAYER_TOKEN_FLIP = {
    PcbLayer.TOP.name: PcbLayer.BOTTOM.name,
    PcbLayer.BOTTOM.name: PcbLayer.TOP.name,
}
_PAD_FULL_STACK_DEFAULT_CORNER_PERCENT = 50
_PAD_ALT_SHAPE_ROUNDED_RECTANGLE = 9
_PAD_SUBRECORD6_OVERRIDE_OFFSET = 531
_PAD_SUBRECORD6_SEQUENCE_FIELDS = (
    (0, 0, 29, 4),
    (1, 116, 29, 4),
    (2, 232, 29, 1),
    (6, 275, 32, 4),
    (7, 403, 32, 4),
    (8, 532, 32, 1),
    (9, 564, 32, 1),
)
_PAD_SUBRECORD6_SCALAR_FIELDS = (
    (3, 262, 1),
    (4, 263, 4),
    (5, 267, 8),
)


def _inner_lane_index(layer: PcbLayer) -> int:
    """The SubRecord 6 inner lane of a mid layer, or -1 for Mid1.

    The 29 lanes are Mid2 to Mid30; Mid1 is SubRecord 5's middle body.
    """
    return int(layer.value) - 3


def _read_hole_edge_flag(content: bytes) -> bool:
    """Main SubRecord 5 byte 125, low bit; false when the record ends before it."""
    offset = _PAD_SOLDERMASK_FROM_HOLE_EDGE_OFFSET
    return len(content) > offset and (content[offset] & 0x01) != 0


def _write_hole_edge_flag(ext_data: bytearray, flag: bool) -> None:
    offset = _PAD_SOLDERMASK_FROM_HOLE_EDGE_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
    if len(ext_data) > offset:
        ext_data[offset] = (ext_data[offset] & ~0x01) | int(bool(flag))


def _validate_pad_jumper_id(value: int | None) -> int:
    """Validate and coerce a pad JumperID to signed 32-bit integer storage."""
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("pad jumper_id must be an int")
    if not _PAD_JUMPER_ID_MIN <= value <= _PAD_JUMPER_ID_MAX:
        raise ValueError(
            f"pad jumper_id {value} does not fit signed 32-bit integer storage"
        )
    return value


def _read_pad_propagation_delay_ps(content: bytes) -> float:
    """Decode pad propagation delay (ps) from the SubRecord 5 extension."""
    if len(content) <= 176 or content[171] == 0:
        return 0.0
    declared = struct.unpack_from("<I", content, 172)[0]
    length = min(declared, len(content) - 176)
    if length >= _PAD_EXTENSION_MODERN_LENGTH:
        ps = (
            float(
                struct.unpack_from(
                    "<d", content, 176 + _PAD_EXTENSION_PROPAGATION_DELAY_OFFSET
                )[0]
            )
            * _PAD_SECONDS_TO_PS
        )
        if math.isfinite(ps):
            return ps
    elif length >= _PAD_EXTENSION_OLD_PROPAGATION_DELAY_OFFSET + 4:
        ps = (
            float(
                struct.unpack_from(
                    "<f", content, 176 + _PAD_EXTENSION_OLD_PROPAGATION_DELAY_OFFSET
                )[0]
            )
            * _PAD_SECONDS_TO_PS
        )
        if math.isfinite(ps):
            return ps
    return 0.0


def _write_pad_timing_fields(
    ext_data: bytearray,
    *,
    pin_package_length: int,
    write_propagation_delay: bool,
    propagation_delay_ps: float,
) -> None:
    """Write PinPackageLength (+158) and PropagationDelay (+180 f32, +194 f64),
    splicing 18B->26B extensions strictly before any trailing thermal profiles."""
    pkg_off = _PAD_PIN_PACKAGE_LENGTH_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
    if len(ext_data) >= pkg_off + 4:
        struct.pack_into("<i", ext_data, pkg_off, int(pin_package_length))
    if not write_propagation_delay:
        return
    ext_flag_off = 171 - _PAD_SUBRECORD5_EXTENDED_START
    ext_len_off = 172 - _PAD_SUBRECORD5_EXTENDED_START
    ext_start_off = 176 - _PAD_SUBRECORD5_EXTENDED_START
    modern_end = _PAD_SUBRECORD5_MODERN_LENGTH - _PAD_SUBRECORD5_EXTENDED_START
    if len(ext_data) >= ext_start_off and ext_data[ext_flag_off] != 0:
        existing_len = struct.unpack_from("<I", ext_data, ext_len_off)[0]
        if existing_len < _PAD_EXTENSION_MODERN_LENGTH:
            splice_pos = min(ext_start_off + existing_len, len(ext_data))
            insert_zeros = max(0, modern_end - splice_pos)
            if insert_zeros > 0:
                ext_data[splice_pos:splice_pos] = b"\x00" * insert_zeros
            if splice_pos <= 184 - _PAD_SUBRECORD5_EXTENDED_START:
                ext_data[184 - _PAD_SUBRECORD5_EXTENDED_START] = 1
            if splice_pos <= 185 - _PAD_SUBRECORD5_EXTENDED_START:
                ext_data[185 - _PAD_SUBRECORD5_EXTENDED_START] = 1
            struct.pack_into("<I", ext_data, ext_len_off, _PAD_EXTENSION_MODERN_LENGTH)
        elif len(ext_data) < modern_end:
            ext_data.extend(b"\x00" * (modern_end - len(ext_data)))
    else:
        if len(ext_data) < modern_end:
            ext_data.extend(b"\x00" * (modern_end - len(ext_data)))
        ext_data[ext_flag_off] = 1
        struct.pack_into("<I", ext_data, ext_len_off, _PAD_EXTENSION_MODERN_LENGTH)
        struct.pack_into("<I", ext_data, ext_start_off, 0)
        ext_data[184 - _PAD_SUBRECORD5_EXTENDED_START] = 1
        ext_data[185 - _PAD_SUBRECORD5_EXTENDED_START] = 1
    seconds = float(propagation_delay_ps) * 1.0e-12
    old_off = ext_start_off + _PAD_EXTENSION_OLD_PROPAGATION_DELAY_OFFSET
    modern_off = ext_start_off + _PAD_EXTENSION_PROPAGATION_DELAY_OFFSET
    struct.pack_into("<f", ext_data, old_off, seconds)
    struct.pack_into("<d", ext_data, modern_off, seconds)


def _write_separate_bottom_solder(
    ext_data: bytearray, separate: bool, expansion: int
) -> None:
    """Main SubRecord 5 +120 and the dword at +121, as Altium saves them:
    +120 = 1 and the expansion when set. A cleared flag leaves the
    dword as read, which Altium then ignores."""
    flag = _PAD_SEPARATE_BOTTOM_SOLDER_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
    value = _PAD_BOTTOM_SOLDER_EXPANSION_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
    if len(ext_data) < value + 4:
        return
    if (ext_data[flag] > 0) != bool(separate):
        ext_data[flag] = int(bool(separate))
    if separate:
        struct.pack_into("<i", ext_data, value, int(expansion))


class AltiumPcbPad(PcbGraphicalObject):
    """
    PCB pad primitive record.

    Represents a component pad on PCB.

    Attributes:
        designator: Pad number/name (e.g., "1", "2", "GND")
        x: X position (internal units, 10k/mil)
        y: Y position (internal units)
        width: Pad width on top layer (internal units)
        height: Pad height on top layer (internal units)
        hole_size: Drill hole diameter (0 for SMT)
        hole_positive_tolerance: Upper drill-hole tolerance in internal units,
            or 0x7fffffff when unset/N/A.
        hole_negative_tolerance: Lower drill-hole tolerance magnitude in
            internal units, or 0x7fffffff when unset/N/A.
        shape: Pad shape (1=CIRCLE, 2=RECT, 3=OCTAGONAL)
        rotation: Rotation angle (degrees)
        layer: Layer (74=MULTI_LAYER for through-hole, 1=TOP, 32=BOTTOM for SMT)
        component_index: Links to component (uint16, PCB_UNLINKED_INDEX when unlinked)
        net_index: Links to net (uint16, PCB_UNLINKED_INDEX when unlinked)
        is_plated: True if through-hole is plated
        top_width: Top layer width (internal units)
        top_height: Top layer height (internal units)
        mid_width: Mid layer width (internal units)
        mid_height: Mid layer height (internal units)
        bot_width: Bottom layer width (internal units)
        bot_height: Bottom layer height (internal units)
        top_shape: Top layer shape
        mid_shape: Mid layer shape
        bot_shape: Bottom layer shape
    """

    def __init__(self) -> None:
        super().__init__()
        self.designator: str = ""
        self.height: int = 0  # Internal units
        self.hole_size: int = 0  # Internal units (0 = SMT)
        self._pin_package_length: int = 0
        self._propagation_delay_ps: float = 0.0
        self._has_propagation_delay: bool = False
        self._hole_positive_tolerance: int = PCB_HOLE_TOLERANCE_UNSET
        self._hole_negative_tolerance: int = PCB_HOLE_TOLERANCE_UNSET
        self._has_hole_tolerances: bool = False
        self.shape: int = PadShape.CIRCLE
        self.rotation: float = 0.0  # Degrees
        self.is_plated: bool = False
        # The plated byte as saved. Altium reads any byte above 0 as plated, and files
        # save bytes other than 1; the writer keeps a saved nonzero byte while the pad
        # stays plated.
        self._stored_plated_byte: int = 0

        # Layer-specific geometry
        self.top_width: int = 0
        self.top_height: int = 0
        self.mid_width: int = 0
        self.mid_height: int = 0
        self.bot_width: int = 0
        self.bot_height: int = 0
        self.top_shape: int = PadShape.CIRCLE
        self.mid_shape: int = PadShape.CIRCLE
        self.bot_shape: int = PadShape.CIRCLE

        # Decoded flag booleans (from _flags uint16 at SubRecord 5 offset 1-2)
        self.is_tenting_top: bool = False
        self.is_tenting_bottom: bool = False
        self.is_test_fab_top: bool = False
        self.is_test_fab_bottom: bool = False
        self.is_assy_test_point_top: bool = False
        self.is_assy_test_point_bottom: bool = False
        # A Manual solder-mask expansion measured from the hole edge.
        self.soldermask_expansion_from_hole_edge: bool = False
        # Main SubRecord 5 +120 and +121 (`soldermask_expansion_bottom`).
        self.soldermask_expansion_separate_bottom: bool = False
        self.soldermask_expansion_bottom_saved: int = 0
        self.pad_mode: int = 0  # 0=simple, 1=top-mid-bot, 2=full stack

        # Mask expansion (SubRecord 5 extended data, offset 85+)
        # Mode: 0=none, 1=rule, 2=manual (record format ALTIUM_MODE enum)
        self.pastemask_expansion_mode: int = 0
        self.soldermask_expansion_mode: int = 0
        self.pastemask_expansion_manual: int = 0  # Internal units (10k/mil)
        self.soldermask_expansion_manual: int = 0  # Internal units (10k/mil)
        self._has_mask_expansion: bool = False  # True if SubRecord 5 was long enough

        # Pad cache (SubRecord 5 offsets 63-85, shared with Via)
        # PlaneConnectionStyle: 0=NoConnect, 1=Relief, 2=DirectConnect
        self.plane_connection_style: int = 1  # Default: Relief
        self.cache_relief_conductor_width: int = 0
        self.cache_relief_entries: int = 4
        self.cache_relief_air_gap: int = 0
        self.cache_power_plane_relief_expansion: int = 0
        self.cache_power_plane_clearance: int = 0
        self._has_pad_cache: bool = False

        # SubRecord 6: SizeAndShapeByLayer (per-layer pad variations)
        # Hole shape: 0=Round, 1=Square, 2=Slot
        self.hole_shape: int = 0
        self.slot_size: int = 0  # Internal units (for slot holes)
        self.slot_rotation: float = 0.0  # Degrees (for slot holes)
        # Per-layer inner sizes (29 inner copper layers)
        self.inner_size_x: list[int] = []  # 29 entries, internal units
        self.inner_size_y: list[int] = []  # 29 entries, internal units
        self.inner_shape: list[int] = []  # 29 entries (PadShape enum)
        # Per-layer pad-center offsets (32 physical signal layers). The binary
        # field names are historically exposed as hole_offset_* in this code.
        self.hole_offset_x: list[int] = []  # 32 entries, internal units
        self.hole_offset_y: list[int] = []  # 32 entries, internal units
        # Per-layer alternative shapes and corner radii (32 layers)
        self.alt_shape: list[int] = []  # 32 entries (alt shape enum, 9=RoundRect)
        self.corner_radius: list[int] = []  # 32 entries (percentage, 0-100)
        # Optional extended full-stack entries (SubRecord 6 tail block, when present).
        # Tuple format:
        # (layer_code, mode_flags, shape_value, size_x_iu, size_y_iu, corner_pct)
        self.full_stack_layer_entries: list[tuple[int, int, int, int, int, int]] = []
        self._removed_copper_layer_values: list[bool] = [
            False
        ] * _PAD_REMOVED_COPPER_LAYER_COUNT
        self._removed_copper_layer_original: tuple[bool, ...] = (
            False,
        ) * _PAD_REMOVED_COPPER_LAYER_COUNT
        self._removed_copper_layer_map_present: bool = False
        self._removed_copper_layer_map_canonical: bool = False
        self._removed_copper_layer_pending: bool = False
        self._subrecord6_tail_framing_valid: bool = True
        self._subrecord6_entry_count: int | None = None
        self._subrecord6_entry_stride: int | None = None
        self._subrecord6_entry_suffixes: list[bytes] = []
        self._subrecord6_residual_data: bytes = b""
        self._subrecord6_geometry_signature: tuple | None = None
        self._subrecord6_full_stack_signature: tuple | None = None
        # Exact fractional corner-radius percentages keyed by layer token such
        # as "TOP". Sourced from the document/footprint CornerRadiusChamfer
        # stream (SCR*.CRPCTEX) or fractional authoring; the per-layer
        # `corner_radius` bytes keep the rounded integer lane.
        self.exact_corner_radius_percent_by_layer: dict[str, float] = {}
        # Semantic custom-pad model attached by higher-level document/library parsers.
        self.custom_shape = None

        # Cache for unknown SubRecord data (for round-trip compatibility)
        self._subrecord2_data: bytes = b""
        self._subrecord3_data: bytes = b""
        self._subrecord4_data: bytes = b""
        self._subrecord5_extended_data: bytes = b""  # Data after offset 61
        self._subrecord5_extended_signature: tuple | None = None
        self._subrecord6_data: bytes = b""  # Raw SubRecord 6 for round-trip
        self._subrecord6_signature: tuple | None = None
        self._subrecord6_override_raw: int | None = None

        # Shared header fields (same layout as Track/Fill/Arc)
        self._flags: int = 0
        self.polygon_index: int = (
            PCB_UNLINKED_INDEX  # Offset 5-6: always PCB_UNLINKED_INDEX for pads
        )
        self.union_index: int = 0xFFFFFFFF  # Offset 9-12: 0xFFFFFFFF=none
        self.pad_user_union_index: int = 0  # SubRecord 5 offset 106
        self.jumper_id: int = 0  # SubRecord 5 offset 110 (signed int32)
        self.user_routed: bool = True  # flags1 bit3 (0x08)
        self._flags1_bit0: int = 0  # flags1 bit0 (preserved raw)

        # Cache validity/state bytes (offsets 94-104).
        self._cache_byte_94: int = (
            0  # Offset 94: semantic uncertain (99.3% zero, also 249/207/255)
        )
        self._cache_padding_95: int = 0  # Offset 95: always 0
        self.cache_plane_connection_valid: int = 0  # Offset 96
        self.cache_relief_conductor_width_valid: int = 0  # Offset 97
        self.cache_relief_entries_valid: int = 0  # Offset 98
        self.cache_relief_air_gap_valid: int = 0  # Offset 99
        self.cache_power_plane_relief_expansion_valid: int = 0  # Offset 100
        self.cache_power_plane_clearance_valid: int = 0  # Offset 103
        self.cache_planes_valid: int = 0  # Offset 104
        self._has_power_plane_clearance_cache_state: bool = False
        self._has_planes_cache_state: bool = False
        self.layer_v7_save_id: int | None = (
            None  # Offset 114 in extended SubRecord 5 tail
        )

    @property
    def record_type(self) -> PcbRecordType:
        """
        Return the PCB pad record discriminator.
        """
        return PcbRecordType.PAD

    @property
    def override_with_v6_6_shapes(self) -> bool:
        """Whether SubRecord 6 applies the alternate per-layer shape lanes."""
        if self._subrecord6_override_raw is not None:
            return bool(self._subrecord6_override_raw)
        return any(
            int(value) == _PAD_ALT_SHAPE_ROUNDED_RECTANGLE for value in self.alt_shape
        )

    @override_with_v6_6_shapes.setter
    def override_with_v6_6_shapes(self, value: bool) -> None:
        self._subrecord6_override_raw = 1 if value else 0

    @property
    def removed_copper_layers(self) -> tuple[bool, ...]:
        """Return removed-land state in legacy copper-layer order."""
        return tuple(self._removed_copper_layer_values)

    @property
    def has_removed_copper_layer_map(self) -> bool:
        """Return whether the complete persisted 32-byte map is present."""
        return self._removed_copper_layer_map_present

    @property
    def removed_copper_layer_map_is_canonical(self) -> bool:
        """Return whether every persisted map byte is zero or one."""
        return self._removed_copper_layer_map_canonical

    @staticmethod
    def _removed_copper_layer_index(layer: PcbLayer) -> int:
        if not isinstance(layer, PcbLayer):
            raise TypeError("layer must be a PcbLayer")
        if not layer.is_copper():
            raise ValueError("layer must be a legacy copper PcbLayer")
        return int(layer.value) - 1

    def is_copper_land_removed(self, layer: PcbLayer) -> bool:
        """Return the stored removed-land state for one legacy copper layer."""
        return self._removed_copper_layer_values[
            self._removed_copper_layer_index(layer)
        ]

    def _validate_removed_map_transition(
        self,
        index: int,
        removed: bool,
    ) -> None:
        length = len(self._subrecord6_data)
        if length not in {0, _PAD_SUBRECORD6_GEOMETRY_BYTES}:
            if not self._removed_copper_layer_map_present:
                raise ValueError("cannot mutate a partial pad removed-layer map")
            if not self._removed_copper_layer_map_canonical:
                raise ValueError("cannot mutate a noncanonical pad removed-layer map")
            if not self._subrecord6_tail_framing_valid:
                raise ValueError(
                    "cannot mutate pad removed-layer map with invalid framing"
                )
        if length != _PAD_SUBRECORD6_MAP_END:
            return
        if removed == self._removed_copper_layer_values[index]:
            return
        if any(self._removed_copper_layer_original):
            raise ValueError(
                "cannot change an existing true bit in a 628-byte pad removed-layer map"
            )
        if (
            tuple(self._removed_copper_layer_values)
            != self._removed_copper_layer_original
        ):
            prospective = list(self._removed_copper_layer_values)
            prospective[index] = removed
            if tuple(prospective) != self._removed_copper_layer_original:
                raise ValueError(
                    "cannot stage another pending true bit on a 628-byte pad map"
                )

    def set_copper_land_removed(self, layer: PcbLayer, removed: bool) -> None:
        """Set one legacy copper-layer removed-land state."""
        index = self._removed_copper_layer_index(layer)
        if type(removed) is not bool:
            raise TypeError("removed must be a bool")
        self._validate_removed_map_transition(index, removed)

        self._removed_copper_layer_values[index] = removed
        if not self._removed_copper_layer_map_present:
            self._removed_copper_layer_pending = any(self._removed_copper_layer_values)

    def has_stored_copper_land_on_layer(self, layer: PcbLayer) -> bool:
        """Return structural stored-land applicability for a copper layer."""
        self._removed_copper_layer_index(layer)
        if self.is_copper_land_removed(layer):
            return False
        source_layer = self._source_layer()
        if self.is_through_hole or source_layer == PcbLayer.MULTI_LAYER:
            return True
        return source_layer == layer

    def layer_state(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> "PcbPrimitiveLayerState":
        """Return the V7-aware layer identity plus stored layer diagnostics."""

        return resolve_pcb_primitive_layer_state(
            self,
            registry=registry,
            v7_saved_layer_id_field="layer_v7_save_id",
        )

    def layer_ref(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> "PcbLayerRef":
        """Return the V7-aware layer identity for this pad."""

        return self.layer_state(registry=registry).ref

    @property
    def hole_positive_tolerance(self) -> int:
        """
        Upper drill-hole tolerance in internal units.

        Altium stores unset/N/A as ``0x7fffffff``.
        """
        return int(self._hole_positive_tolerance)

    @hole_positive_tolerance.setter
    def hole_positive_tolerance(self, value: int) -> None:
        self._hole_positive_tolerance = int(value)
        self._has_hole_tolerances = True

    @property
    def hole_negative_tolerance(self) -> int:
        """
        Lower drill-hole tolerance magnitude in internal units.

        The serialized value is a positive magnitude; Altium stores unset/N/A
        as ``0x7fffffff``.
        """
        return int(self._hole_negative_tolerance)

    @hole_negative_tolerance.setter
    def hole_negative_tolerance(self, value: int) -> None:
        self._hole_negative_tolerance = int(value)
        self._has_hole_tolerances = True

    @property
    def pin_package_length(self) -> int:
        """Die/package internal pin length in internal units (10,000 IU = 1 mil)."""
        return int(self._pin_package_length)

    @pin_package_length.setter
    def pin_package_length(self, value: int) -> None:
        raw = int(value)
        if raw < -2147483648 or raw > 2147483647:
            raise ValueError("pin_package_length does not fit signed 32-bit storage")
        self._pin_package_length = raw

    @property
    def pin_package_length_mils(self) -> float:
        """Die/package internal pin length in mils."""
        return float(self._pin_package_length) / 10000.0

    @property
    def pin_package_length_mm(self) -> float:
        """Die/package internal pin length in millimeters."""
        return self.pin_package_length_mils * 0.0254

    @property
    def propagation_delay_ps(self) -> float:
        """Die/package signal propagation delay in picoseconds."""
        return float(self._propagation_delay_ps)

    @propagation_delay_ps.setter
    def propagation_delay_ps(self, value: float) -> None:
        delay = float(value)
        if not math.isfinite(delay) or delay < 0.0:
            raise ValueError("propagation_delay_ps must be finite and non-negative")
        try:
            struct.pack("<f", delay * 1.0e-12)
        except OverflowError as exc:
            raise ValueError(
                "propagation_delay_ps does not fit IEEE-754 f32 seconds storage"
            ) from exc
        self._propagation_delay_ps = delay
        self._has_propagation_delay = True

    @property
    def propagation_delay(self) -> float:
        """Alias for propagation_delay_ps (picoseconds)."""
        return self.propagation_delay_ps

    @propagation_delay.setter
    def propagation_delay(self, value: float) -> None:
        self.propagation_delay_ps = value

    @property
    def paste_settings(self) -> PcbPadPasteSettings | None:
        """
        The paste settings of the main block's extension, read as
        Altium's pad reader reads it: present with the extension byte +171 set
        and a block longer than 176 bytes; the declared length at +172 is
        clamped to the block and at most 18 bytes from +176 are read over
        zeros. ``None`` for a pad that saves no extension.
        """
        base = _PAD_SUBRECORD5_EXTENDED_START
        tail = self._subrecord5_extended_data
        main_length = base + len(tail)
        if main_length <= 176 or tail[171 - base] == 0:
            return None
        declared = struct.unpack_from("<I", tail, 172 - base)[0]
        length = min(declared, main_length - 176, 18)
        record = bytes(tail[176 - base : 176 - base + length]).ljust(18, bytes(1))
        return PcbPadPasteSettings(
            flags=record[9], percent_bits=struct.unpack_from("<Q", record, 10)[0]
        )

    @property
    def thermal_profiles(self) -> list[PcbPadThermalProfile] | None:
        """
        The pad's per-layer thermal relief profiles, in saved order.

        They follow the main block's extension (present byte +171,
        ``uint32`` length at +172 and ``uint32`` entry count at +176): a
        ``uint32`` stride after the extension, then the entries. Altium writes
        a 26-byte extension and 30-byte entries, so its block is ``206 + 30 *
        count`` bytes. An empty list when the block saves no entry; ``None``
        when the declared table does not frame or its stride is not the
        30-byte form these fields are read from (older saves use 24-byte
        entries, as in multiboard Kame_PDB).
        """
        offsets = self._thermal_profile_entry_offsets()
        if offsets is None:
            return None
        tail = self._subrecord5_extended_data
        return [
            decode_pcb_thermal_profile(tail[at : at + _PAD_THERMAL_PROFILE_LENGTH])
            for at in offsets
        ]

    def _thermal_profile_entry_offsets(self) -> list[int] | None:
        """
        Offsets of the saved thermal relief entries in the SubRecord 5 tail,
        or ``None`` when the declared table does not frame (see
        `thermal_profiles`).
        """
        base = _PAD_SUBRECORD5_EXTENDED_START
        tail = self._subrecord5_extended_data
        main_length = base + len(tail)
        if main_length < 180 or tail[171 - base] == 0:
            return []
        extension, count = struct.unpack_from("<II", tail, 172 - base)
        stride_at = 176 + extension
        if count == 0:
            return [] if main_length <= stride_at + 4 else None
        if main_length < stride_at + 4:
            return None
        stride = struct.unpack_from("<I", tail, stride_at - base)[0]
        start = stride_at + 4
        if (
            stride != _PAD_THERMAL_PROFILE_LENGTH
            or main_length != start + count * stride
        ):
            return None
        return list(range(start - base, start - base + count * stride, stride))

    def _mirror_to_opposite_side(
        self,
        layer_flip_map: Mapping[int, int],
        v7_layer_flip_map: Mapping[int, int],
    ) -> None:
        """
        Move this pad's sided state to the other board side, as a component
        flipped to the other side mirrors its library pad.

        The caller transforms position, rotation and the pad's own layer.
        Altium's component flip and pad layer-pair swap do this natively:

        - A Multi-Layer pad exchanges its Top and Bottom bodies; named Mid
          bodies keep their layer (Mid1..Mid4 removed lands stay on both
          sides). Per-layer lanes (alternate
          shape, corner radius,
          copper offset, removed land) exchange Top and Bottom likewise.
        - Copper offsets and the slot angle are pad-relative, so the mirror
          negates the offset Y and the slot angle.
        - Testpoint and tenting flags move to the opposite side;
          mask and paste expansions are not sided.
        - Full-stack table rows and thermal relief profiles follow their
          layer's pair.
        """
        if self.layer == PcbLayer.MULTI_LAYER.value:
            self.top_width, self.bot_width = self.bot_width, self.top_width
            self.top_height, self.bot_height = self.bot_height, self.top_height
            self.top_shape, self.bot_shape = self.bot_shape, self.top_shape
            self.width, self.height = self.top_width, self.top_height
        for lanes in (
            self.alt_shape,
            self.corner_radius,
            self.hole_offset_x,
            self.hole_offset_y,
        ):
            _swap_outer_copper_lanes(lanes)
        _swap_outer_copper_lanes(self._removed_copper_layer_values)
        self.hole_offset_y = [-int(value) for value in self.hole_offset_y]
        self.slot_rotation = -float(self.slot_rotation) if self.slot_rotation else 0.0
        # A pad placed directly on a paste, solder mask or mechanical layer
        # keeps its one body's exact corner on its Top slot on either side
        # (`_exact_corner_layer_token`); a copper pad's moves with its side.
        try:
            own_layer: PcbLayer | None = PcbLayer(self.layer)
        except ValueError:
            own_layer = None
        on_artwork_layer = own_layer is not None and (
            own_layer.is_paste_mask()
            or own_layer.is_solder_mask()
            or own_layer.is_mechanical()
        )
        if not on_artwork_layer:
            exact = self.exact_corner_radius_percent_by_layer
            self.exact_corner_radius_percent_by_layer = {
                _SIDED_LAYER_TOKEN_FLIP.get(token, token): value
                for token, value in exact.items()
            }
        self.is_tenting_top, self.is_tenting_bottom = (
            self.is_tenting_bottom,
            self.is_tenting_top,
        )
        self.is_test_fab_top, self.is_test_fab_bottom = (
            self.is_test_fab_bottom,
            self.is_test_fab_top,
        )
        self.is_assy_test_point_top, self.is_assy_test_point_bottom = (
            self.is_assy_test_point_bottom,
            self.is_assy_test_point_top,
        )
        self._mirror_full_stack_rows(v7_layer_flip_map)
        self._mirror_thermal_profile_layers(layer_flip_map)

    def _mirror_full_stack_rows(self, v7_layer_flip_map: Mapping[int, int]) -> None:
        """
        Move each full-stack row's body to its layer's pair, keeping the saved
        row order. The base alias row is not sided and stays as saved (a
        library saves a 60 mil alias beside 24 mil Top and Bottom rows).
        """
        entries = list(self.full_stack_layer_entries)
        if not entries:
            return
        saved_ids = [_full_stack_row_saved_layer(entry) for entry in entries]
        row_of_layer = {saved: index for index, saved in enumerate(saved_ids)}
        mirrored = list(entries)
        for index, saved in enumerate(saved_ids):
            partner = v7_layer_flip_map.get(saved)
            if partner is None or partner == saved:
                continue
            partner_row = row_of_layer.get(partner)
            if partner_row is None:
                mirrored[index] = _full_stack_row_on_layer(entries[index], partner)
            else:
                mirrored[index] = _full_stack_row_with_body(
                    entries[index], entries[partner_row]
                )
        self.full_stack_layer_entries = mirrored

    def _mirror_thermal_profile_layers(self, layer_flip_map: Mapping[int, int]) -> None:
        offsets = self._thermal_profile_entry_offsets()
        if not offsets:
            return
        tail = bytearray(self._subrecord5_extended_data)
        for at in offsets:
            layer = struct.unpack_from("<I", tail, at)[0]
            struct.pack_into("<I", tail, at, layer_flip_map.get(layer, layer))
        self._subrecord5_extended_data = bytes(tail)

    @property
    def hole_positive_tolerance_mils(self) -> float | None:
        """
        Upper drill-hole tolerance in mils, or ``None`` when unset/N/A.
        """
        return hole_tolerance_mils_from_internal(self._hole_positive_tolerance)

    @hole_positive_tolerance_mils.setter
    def hole_positive_tolerance_mils(self, value: float | None) -> None:
        self._hole_positive_tolerance = hole_tolerance_internal_from_mils(
            value, "hole_positive_tolerance_mils"
        )
        self._has_hole_tolerances = True

    @property
    def hole_negative_tolerance_mils(self) -> float | None:
        """
        Lower drill-hole tolerance magnitude in mils, or ``None`` when unset/N/A.
        """
        return hole_tolerance_mils_from_internal(self._hole_negative_tolerance)

    @hole_negative_tolerance_mils.setter
    def hole_negative_tolerance_mils(self, value: float | None) -> None:
        self._hole_negative_tolerance = hole_tolerance_internal_from_mils(
            value, "hole_negative_tolerance_mils"
        )
        self._has_hole_tolerances = True

    def set_hole_tolerances_mils(
        self, positive_mils: float | None, negative_mils: float | None
    ) -> None:
        """
        Set upper/lower drill-hole tolerances in mils.

        Pass ``None`` for a side to write Altium's unset/N/A sentinel.
        """
        self._hole_positive_tolerance = hole_tolerance_internal_from_mils(
            positive_mils, "positive_mils"
        )
        self._hole_negative_tolerance = hole_tolerance_internal_from_mils(
            negative_mils, "negative_mils"
        )
        self._has_hole_tolerances = True

    def parse_from_binary(self, data: bytes, offset: int = 0) -> int:
        """
        Parse PAD record from binary data.

        Args:
            data: Binary data containing the record
            offset: Starting offset in data (default 0)

        Returns:
            Number of bytes consumed

        Raises:
            ValueError: If data is invalid or too short
        """
        if len(data) < offset + 1:
            raise ValueError("Data too short for PAD record")

        cursor = offset

        # Verify type byte
        type_byte = data[cursor]
        if type_byte != PcbRecordType.PAD:
            raise ValueError(
                f"Invalid PAD type byte: 0x{type_byte:02X} "
                f"(expected 0x{int(PcbRecordType.PAD):02X})"
            )
        cursor += 1

        # SubRecord 1: Designator (Pascal string)
        cursor += self._parse_subrecord_designator(data, cursor)

        # SubRecord 2: Unknown (preserve for round-trip)
        cursor += self._parse_and_store_subrecord(data, cursor, 2)

        # SubRecord 3: Unknown (preserve for round-trip)
        cursor += self._parse_and_store_subrecord(data, cursor, 3)

        # SubRecord 4: Unknown (preserve for round-trip)
        cursor += self._parse_and_store_subrecord(data, cursor, 4)

        # SubRecord 5: SizeAndShape (main geometry)
        cursor += self._parse_subrecord_size_and_shape(data, cursor)

        # SubRecord 6: SizeAndShapeByLayer (optional per-layer variations)
        if cursor < len(data):
            cursor += self._parse_subrecord_size_and_shape_by_layer(data, cursor)

        # Store raw binary for round-trip
        self._raw_binary = data[offset:cursor]
        self._raw_binary_signature = self._state_signature()

        return cursor - offset

    def _parse_subrecord_designator(self, data: bytes, offset: int) -> int:
        """
        Parse SubRecord 1: Designator.
        """
        # A subrecord cut by the stream end is read from the bytes present
        # (altium_pcb_subrecord); the same rule holds for every pad subrecord.
        content, end, _ = read_pcb_subrecord(data, offset)

        # Parse Pascal string: first byte is length
        if len(content) >= 1:
            str_len = content[0]
            if str_len > 0 and len(content) >= str_len + 1:
                self.designator = decode_pcb_ansi(content[1 : 1 + str_len])

        return end - offset

    def _parse_and_store_subrecord(
        self, data: bytes, offset: int, subrecord_num: int
    ) -> int:
        """
        Parse and store a SubRecord's raw data for round-trip compatibility.
        """
        if offset >= len(data):
            return 0  # End of data

        # Store the content (not including the length prefix)
        content, end, _ = read_pcb_subrecord(data, offset)

        if subrecord_num == 2:
            self._subrecord2_data = content
        elif subrecord_num == 3:
            self._subrecord3_data = content
        elif subrecord_num == 4:
            self._subrecord4_data = content

        return end - offset

    def _skip_subrecord(self, data: bytes, offset: int) -> int:
        """
        Skip a SubRecord (read length and skip content).
        """
        if len(data) < offset + 4:
            return 0  # End of data

        subrecord_len = struct.unpack("<I", data[offset : offset + 4])[0]
        return 4 + subrecord_len

    def _parse_subrecord_size_and_shape(self, data: bytes, offset: int) -> int:
        """
        Parse SubRecord 5: SizeAndShape (main geometry).
        """
        start = offset
        content, end, _ = read_pcb_subrecord(data, offset)

        # Payloads of 49 to 109 bytes are older generations: the fields past
        # the end keep their defaults. A shorter payload, or one cut by the
        # stream end, reads its missing bytes through the hole size from
        # Altium's reader template: an omitted link index is unlinked and the
        # rest is zero (for example, a 45-byte SubRecord 5 loads, plated False
        # and round shapes).
        content = template_filled(content, _PAD_SUBRECORD5_READER_TEMPLATE)
        pos = 0

        # Layer (offset 0)
        self.layer = content[pos]
        pos += 1

        # Flags (offset 1-2) - capture for round-trip and decode
        self._flags = (
            struct.unpack("<H", content[pos : pos + 2])[0]
            if pos + 2 <= len(content)
            else 0
        )
        # Decode flag bits (from record format binary header layout APAD6 struct)
        flags1 = self._flags & 0xFF  # Low byte (offset 1)
        flags2 = (self._flags >> 8) & 0xFF  # High byte (offset 2)
        self._flags1_bit0 = flags1 & _PAD_FLAGS1_SELECTED
        self.user_routed = (flags1 & _PAD_FLAGS1_USER_ROUTED) != 0
        # A locked pad clears bit 0x04.
        self.is_locked = (flags1 & _PAD_FLAGS1_UNLOCKED) == 0
        self.is_tenting_top = (flags1 & _PAD_FLAGS1_TENT_TOP) != 0
        self.is_tenting_bottom = (flags1 & _PAD_FLAGS1_TENT_BOTTOM) != 0
        self.is_test_fab_top = (flags1 & _PAD_FLAGS1_FAB_TESTPOINT_TOP) != 0
        self.is_test_fab_bottom = (flags2 & _PAD_FLAGS2_FAB_TESTPOINT_BOTTOM) != 0
        self.is_assy_test_point_top = False
        self.is_assy_test_point_bottom = False
        self.soldermask_expansion_from_hole_edge = False
        # Main SubRecord 5 +120 and +121: whether the pad saves a separate
        # bottom solder mask expansion, and that expansion
        # (`soldermask_expansion_bottom`).
        self.soldermask_expansion_separate_bottom = False
        self.soldermask_expansion_bottom_saved = 0
        pos += 2

        # Net index (offset 3-4)
        self.net_index = struct.unpack("<H", content[pos : pos + 2])[0]
        if self.net_index == PCB_UNLINKED_INDEX:
            self.net_index = None
        pos += 2

        # Polygon index (offset 5-6: always PCB_UNLINKED_INDEX for pads, shared header field)
        self.polygon_index = (
            struct.unpack("<H", content[pos : pos + 2])[0]
            if pos + 2 <= len(content)
            else PCB_UNLINKED_INDEX
        )
        pos += 2

        # Component index (offset 7-8) - key linkage
        self.component_index = struct.unpack("<H", content[pos : pos + 2])[0]
        if self.component_index == PCB_UNLINKED_INDEX:
            self.component_index = None
        pos += 2

        # Union index (offset 9-12: 0xFFFFFFFF=none, shared header field)
        self.union_index = (
            struct.unpack("<I", content[pos : pos + 4])[0]
            if pos + 4 <= len(content)
            else 0xFFFFFFFF
        )
        pos += 4

        # Position (offset 13-20: 2x int32)
        self.x = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4
        self.y = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Top width (offset 21-24)
        self.top_width = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Top height (offset 25-28)
        self.top_height = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Mid width (offset 29-32)
        self.mid_width = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Mid height (offset 33-36)
        self.mid_height = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Bot width (offset 37-40)
        self.bot_width = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Bot height (offset 41-44)
        self.bot_height = struct.unpack("<i", content[pos : pos + 4])[0]
        pos += 4

        # Hole size (offset 45-48: uint32)
        self.hole_size = struct.unpack("<I", content[pos : pos + 4])[0]
        pos += 4

        # Shapes (offset 49-51: 3 bytes)
        if pos + 3 <= len(content):
            self.top_shape = content[pos]
            pos += 1
            self.mid_shape = content[pos]
            pos += 1
            self.bot_shape = content[pos]
            pos += 1

        # Rotation (offset 52-59: double)
        if pos + 8 <= len(content):
            self.rotation = struct.unpack("<d", content[pos : pos + 8])[0]
            pos += 8

        # Plated (offset 60)
        if pos < len(content):
            self._stored_plated_byte = content[pos]
            self.is_plated = content[pos] != 0
            pos += 1

        # Skip 1 reserved byte (offset 61) and preserve on-disk compatibility.
        if pos < len(content):
            pos += 1

        # Pad mode (offset 62: uint8) - 0=simple, 1=top-mid-bot, 2=full stack
        if pos < len(content):
            self.pad_mode = content[pos]
            pos += 1

        # Parse pad-cache thermal relief + mask fields if SubRecord 5 is long enough.
        # Offsets 63-102 contain the full cache block (40 bytes).
        if pos + 40 <= len(content):
            # --- Pad-cache thermal relief block (offsets 63-85) ---
            pos += 4  # offset 63-66: reserved (always 0)
            self.plane_connection_style = content[pos]  # offset 67
            pos += 1
            self.cache_relief_conductor_width = struct.unpack(
                "<i", content[pos : pos + 4]
            )[0]  # offset 68-71
            pos += 4
            self.cache_relief_entries = struct.unpack("<H", content[pos : pos + 2])[
                0
            ]  # offset 72-73
            pos += 2
            self.cache_relief_air_gap = struct.unpack("<i", content[pos : pos + 4])[
                0
            ]  # offset 74-77
            pos += 4
            self.cache_power_plane_relief_expansion = struct.unpack(
                "<i", content[pos : pos + 4]
            )[0]  # offset 78-81
            pos += 4
            self.cache_power_plane_clearance = struct.unpack(
                "<i", content[pos : pos + 4]
            )[0]  # offset 82-85
            pos += 4
            self._has_pad_cache = True

            # --- Mask expansion values (offsets 86-93) ---
            self.pastemask_expansion_manual = struct.unpack(
                "<i", content[pos : pos + 4]
            )[0]  # offset 86-89
            pos += 4
            self.soldermask_expansion_manual = struct.unpack(
                "<i", content[pos : pos + 4]
            )[0]  # offset 90-93
            pos += 4

            # --- Cache payload handle + validity bytes (offsets 94-100) ---
            self._cache_byte_94 = content[pos]  # offset 94
            pos += 1
            self._cache_padding_95 = content[pos]  # offset 95
            pos += 1
            self.cache_plane_connection_valid = content[pos]  # offset 96
            pos += 1
            self.cache_relief_conductor_width_valid = content[pos]  # offset 97
            pos += 1
            self.cache_relief_entries_valid = content[pos]  # offset 98
            pos += 1
            self.cache_relief_air_gap_valid = content[pos]  # offset 99
            pos += 1
            self.cache_power_plane_relief_expansion_valid = content[pos]  # offset 100
            pos += 1

            # Paste/solder cache state is also the saved pad mask mode.
            self.pastemask_expansion_mode = content[pos]  # offset 101
            pos += 1
            self.soldermask_expansion_mode = content[pos]  # offset 102
            pos += 1
            self._has_mask_expansion = True

            # --- Remaining cache validity (offsets 103-104) ---
            if pos < len(content):
                self.cache_power_plane_clearance_valid = content[pos]  # offset 103
                self._has_power_plane_clearance_cache_state = True
                pos += 1
            if pos < len(content):
                self.cache_planes_valid = content[pos]  # offset 104
                self._has_planes_cache_state = True
                pos += 1

        if len(content) >= 110:
            self.pad_user_union_index = struct.unpack("<I", content[106:110])[0]

        if len(content) >= _PAD_JUMPER_ID_OFFSET + 4:
            self.jumper_id = struct.unpack(
                "<i", content[_PAD_JUMPER_ID_OFFSET : _PAD_JUMPER_ID_OFFSET + 4]
            )[0]

        if len(content) >= 118:
            self.layer_v7_save_id = struct.unpack("<I", content[114:118])[0]

        if len(content) > _PAD_ASSY_TESTPOINT_TOP_OFFSET:
            self.is_assy_test_point_top = (
                content[_PAD_ASSY_TESTPOINT_TOP_OFFSET] & _PAD_ASSY_TESTPOINT_BYTE_MASK
            ) != 0
        if len(content) > _PAD_ASSY_TESTPOINT_BOTTOM_OFFSET:
            self.is_assy_test_point_bottom = (
                content[_PAD_ASSY_TESTPOINT_BOTTOM_OFFSET]
                & _PAD_ASSY_TESTPOINT_BYTE_MASK
            ) != 0
        self.soldermask_expansion_from_hole_edge = _read_hole_edge_flag(content)
        if len(content) >= _PAD_BOTTOM_SOLDER_EXPANSION_OFFSET + 4:
            self.soldermask_expansion_separate_bottom = (
                content[_PAD_SEPARATE_BOTTOM_SOLDER_OFFSET] > 0
            )
            self.soldermask_expansion_bottom_saved = struct.unpack(
                "<i",
                content[
                    _PAD_BOTTOM_SOLDER_EXPANSION_OFFSET : _PAD_BOTTOM_SOLDER_EXPANSION_OFFSET
                    + 4
                ],
            )[0]

        if len(content) >= _PAD_PIN_PACKAGE_LENGTH_OFFSET + 4:
            self._pin_package_length = struct.unpack(
                "<i",
                content[
                    _PAD_PIN_PACKAGE_LENGTH_OFFSET : _PAD_PIN_PACKAGE_LENGTH_OFFSET + 4
                ],
            )[0]

        if len(content) >= _PAD_HOLE_NEGATIVE_TOLERANCE_OFFSET + 4:
            self._hole_positive_tolerance = struct.unpack(
                "<i",
                content[
                    _PAD_HOLE_POSITIVE_TOLERANCE_OFFSET : _PAD_HOLE_POSITIVE_TOLERANCE_OFFSET
                    + 4
                ],
            )[0]
            self._hole_negative_tolerance = struct.unpack(
                "<i",
                content[
                    _PAD_HOLE_NEGATIVE_TOLERANCE_OFFSET : _PAD_HOLE_NEGATIVE_TOLERANCE_OFFSET
                    + 4
                ],
            )[0]
            self._has_hole_tolerances = True

        self._propagation_delay_ps = _read_pad_propagation_delay_ps(content)
        self._has_propagation_delay = False

        # Capture any extended data beyond offset 61 (for round-trip compatibility)
        # (includes unknown byte + pad_mode + mask fields + everything after)
        extended_start = _PAD_SUBRECORD5_EXTENDED_START
        if extended_start < len(content):
            self._subrecord5_extended_data = content[extended_start:]
            self._subrecord5_extended_signature = (
                self._subrecord5_extended_state_signature()
            )

        # Use top layer as default width/height/shape
        self.width = self.top_width
        self.height = self.top_height
        self.shape = self.top_shape

        return end - start

    def _parse_subrecord_size_and_shape_by_layer(self, data: bytes, offset: int) -> int:
        """
        Parse SubRecord 6: SizeAndShapeByLayer (per-layer pad variations).

        Known lengths: 596, 628, 651 bytes.
        When >= 596 bytes, contains per-layer sizes, shapes, hole info, and corner radii.
        """
        start = offset
        content, end, _ = read_pcb_subrecord(data, offset)
        subrecord_len = len(content)
        self._subrecord6_data = content  # Store raw for round-trip

        if subrecord_len >= 596:
            pos = 0

            # Inner sizes X (29 layers, int32 each = 116 bytes)
            self.inner_size_x = []
            for _ in range(29):
                self.inner_size_x.append(struct.unpack("<i", content[pos : pos + 4])[0])
                pos += 4

            # Inner sizes Y (29 layers, int32 each = 116 bytes)
            self.inner_size_y = []
            for _ in range(29):
                self.inner_size_y.append(struct.unpack("<i", content[pos : pos + 4])[0])
                pos += 4

            # Inner shapes (29 layers, uint8 each = 29 bytes)
            self.inner_shape = list(content[pos : pos + 29])
            pos += 29

            # Skip 1 byte padding
            pos += 1

            # Hole shape (uint8): 0=Round, 1=Square, 2=Slot
            self.hole_shape = content[pos]
            pos += 1

            # Slot size (int32)
            self.slot_size = struct.unpack("<i", content[pos : pos + 4])[0]
            pos += 4

            # Slot rotation (double)
            self.slot_rotation = struct.unpack("<d", content[pos : pos + 8])[0]
            pos += 8

            # Per-layer pad-center offsets X (32 layers, int32 each = 128 bytes)
            self.hole_offset_x = []
            for _ in range(32):
                self.hole_offset_x.append(
                    struct.unpack("<i", content[pos : pos + 4])[0]
                )
                pos += 4

            # Per-layer pad-center offsets Y (32 layers, int32 each = 128 bytes)
            self.hole_offset_y = []
            for _ in range(32):
                self.hole_offset_y.append(
                    struct.unpack("<i", content[pos : pos + 4])[0]
                )
                pos += 4

            # Alternate-shape override flag (uint8 at offset 531)
            self._subrecord6_override_raw = content[pos]
            pos += 1

            # Alt shapes (32 layers, uint8 each = 32 bytes)
            self.alt_shape = list(content[pos : pos + 32])
            pos += 32

            # Corner radii (32 layers, uint8 each = 32 bytes)
            self.corner_radius = list(content[pos : pos + 32])
            pos += 32

            # Optional tail block used by full-stack pads. Observed format:
            # - 32-byte removed-copper-layer map
            # - uint32 entry_count
            # - uint32 entry_stride (observed 15)
            # - entry_count * entry_stride bytes
            #   entry[0:2]   int16 layer code
            #   entry[2:4]   uint16 mode/flags
            #   entry[4]     uint8 raw pad-shape value
            #   entry[5:9]   int32 size X (internal units)
            #   entry[9:13]  int32 size Y (internal units)
            #   entry[13:15] uint16 corner % / mode payload
        elif subrecord_len != 0:
            log.debug(
                "Pad SubRecord 6 unexpected length: %d (expected 0 or >=596)",
                subrecord_len,
            )

        self._parse_subrecord6_tail(content)
        self._subrecord6_geometry_signature = (
            self._subrecord6_geometry_state_signature()
        )
        self._subrecord6_full_stack_signature = self._full_stack_state_signature()
        self._subrecord6_signature = self._subrecord6_state_signature()

        return end - start

    def _parse_subrecord6_tail(self, content: bytes) -> None:
        """Parse the removed-land map and bounded full-stack tail."""
        self.full_stack_layer_entries = []
        available_map = content[_PAD_SUBRECORD6_GEOMETRY_BYTES:_PAD_SUBRECORD6_MAP_END]
        self._removed_copper_layer_values = [bool(value) for value in available_map]
        self._removed_copper_layer_values.extend(
            [False]
            * (_PAD_REMOVED_COPPER_LAYER_COUNT - len(self._removed_copper_layer_values))
        )
        self._removed_copper_layer_map_present = (
            len(available_map) == _PAD_REMOVED_COPPER_LAYER_COUNT
        )
        self._removed_copper_layer_map_canonical = (
            self._removed_copper_layer_map_present
            and all(value in {0, 1} for value in available_map)
        )
        self._removed_copper_layer_original = tuple(self._removed_copper_layer_values)
        self._removed_copper_layer_pending = False
        self._subrecord6_entry_count = None
        self._subrecord6_entry_stride = None
        self._subrecord6_entry_suffixes = []
        self._subrecord6_residual_data = b""

        length = len(content)
        self._subrecord6_tail_framing_valid = length in {
            0,
            _PAD_SUBRECORD6_GEOMETRY_BYTES,
            _PAD_SUBRECORD6_MAP_END,
        }
        if length < _PAD_SUBRECORD6_TABLE_START:
            return

        count, stride = struct.unpack_from("<II", content, _PAD_SUBRECORD6_MAP_END)
        self._subrecord6_entry_count = count
        self._subrecord6_entry_stride = stride
        remaining = length - _PAD_SUBRECORD6_TABLE_START
        if count == 0:
            self._subrecord6_residual_data = content[_PAD_SUBRECORD6_TABLE_START:]
            self._subrecord6_tail_framing_valid = True
            return
        if stride < _PAD_SUBRECORD6_KNOWN_ENTRY_BYTES:
            return
        if count > remaining // stride:
            return

        data_end = _PAD_SUBRECORD6_TABLE_START + count * stride

        entries: list[tuple[int, int, int, int, int, int]] = []
        suffixes: list[bytes] = []
        pos = _PAD_SUBRECORD6_TABLE_START
        for _ in range(count):
            rec = content[pos : pos + stride]
            layer_code = struct.unpack("<h", rec[0:2])[0]
            mode_flags = struct.unpack("<H", rec[2:4])[0]
            shape_value = rec[4]
            size_x = struct.unpack("<i", rec[5:9])[0]
            size_y = struct.unpack("<i", rec[9:13])[0]
            corner_pct = struct.unpack("<H", rec[13:15])[0]
            entries.append(
                (layer_code, mode_flags, shape_value, size_x, size_y, corner_pct)
            )
            suffixes.append(rec[_PAD_SUBRECORD6_KNOWN_ENTRY_BYTES:])
            pos += stride

        self.full_stack_layer_entries = entries
        self._subrecord6_entry_suffixes = suffixes
        self._subrecord6_residual_data = content[data_end:]
        self._subrecord6_tail_framing_valid = True

    def _subrecord6_geometry_state_signature(self) -> tuple:
        """Return the typed 596-byte geometry signature."""
        return (
            tuple(self.inner_size_x),
            tuple(self.inner_size_y),
            tuple(self.inner_shape),
            int(self.hole_shape or 0),
            int(self.slot_size or 0),
            float(self.slot_rotation or 0.0),
            tuple(self.hole_offset_x),
            tuple(self.hole_offset_y),
            tuple(self.alt_shape),
            tuple(self.corner_radius),
            self._subrecord6_override_raw,
        )

    def _full_stack_state_signature(self) -> tuple:
        """Return the known full-stack entry signature."""
        return tuple(tuple(entry) for entry in self.full_stack_layer_entries)

    def _subrecord6_state_signature(self) -> tuple:
        """
        Return a stable signature for the typed SubRecord 6 state.
        """

        def _freeze(value: object) -> object:
            if isinstance(value, list | tuple):
                return tuple(
                    v if type(v) in _FROZEN_ATOMS else _freeze(v) for v in value
                )
            return value

        return (
            _freeze(self._subrecord6_geometry_state_signature()),
            tuple(self._removed_copper_layer_values),
            _freeze(self.full_stack_layer_entries),
        )

    def _state_signature(self) -> tuple:
        """
        Return a stable signature for known PAD serializer state.
        """

        def _freeze(value: object) -> object:
            if isinstance(value, list | tuple):
                return tuple(
                    v if type(v) in _FROZEN_ATOMS else _freeze(v) for v in value
                )
            if isinstance(value, dict):
                return tuple(
                    (k, v if type(v) in _FROZEN_ATOMS else _freeze(v))
                    for k, v in sorted(value.items())
                )
            if isinstance(value, bytearray):
                return bytes(value)
            return value

        items: list[tuple[str, object]] = []
        for key, value in sorted(self.__dict__.items()):
            if key in {
                "_raw_binary",
                "_raw_binary_signature",
                "_subrecord5_extended_signature",
                "_subrecord6_signature",
                "custom_shape",
            }:
                continue
            items.append((key, _freeze(value)))
        return tuple(items)

    def _plated_byte(self) -> int:
        """The SubRecord 5 plated byte: the saved byte while it still says plated."""
        if not self.is_plated:
            return 0
        return self._stored_plated_byte or 1

    def _subrecord5_extended_state_signature(self) -> tuple:
        """
        Return a stable signature for the typed SubRecord 5 tail state.
        """
        return (
            int(self.pad_mode or 0),
            int(self.plane_connection_style or 0),
            int(self.cache_relief_conductor_width or 0),
            int(self.cache_relief_entries or 0),
            int(self.cache_relief_air_gap or 0),
            int(self.cache_power_plane_relief_expansion or 0),
            int(self.cache_power_plane_clearance or 0),
            int(self.pastemask_expansion_manual or 0),
            int(self.soldermask_expansion_manual or 0),
            int(self._cache_byte_94 or 0),
            int(self._cache_padding_95 or 0),
            int(self.cache_plane_connection_valid or 0),
            int(self.cache_relief_conductor_width_valid or 0),
            int(self.cache_relief_entries_valid or 0),
            int(self.cache_relief_air_gap_valid or 0),
            int(self.cache_power_plane_relief_expansion_valid or 0),
            int(self.pastemask_expansion_mode or 0),
            int(self.soldermask_expansion_mode or 0),
            int(self.cache_power_plane_clearance_valid or 0),
            int(self.cache_planes_valid or 0),
            bool(self._has_power_plane_clearance_cache_state),
            bool(self._has_planes_cache_state),
            int(self.pad_user_union_index or 0),
            int(self.jumper_id or 0),
            0 if self.layer_v7_save_id is None else int(self.layer_v7_save_id),
            bool(self.is_assy_test_point_top),
            bool(self.is_assy_test_point_bottom),
            bool(self.soldermask_expansion_from_hole_edge),
            bool(self.soldermask_expansion_separate_bottom),
            int(self.soldermask_expansion_bottom_saved),
            bool(self._has_hole_tolerances),
            int(self._hole_positive_tolerance),
            int(self._hole_negative_tolerance),
            int(self._pin_package_length),
            bool(self._has_propagation_delay),
            float(self._propagation_delay_ps),
        )

    def _mask_fields_need_modern_record(self, extended_length: int) -> bool:
        """The from-hole-edge flag (+125) and a separate bottom solder mask
        expansion (+120, +121) sit inside the modern main record, whose hole
        tolerances then default to unset."""
        end = 0
        if self.soldermask_expansion_from_hole_edge:
            end = _PAD_SOLDERMASK_FROM_HOLE_EDGE_OFFSET + 1
        if self.soldermask_expansion_separate_bottom:
            end = max(end, _PAD_BOTTOM_SOLDER_EXPANSION_OFFSET + 4)
        return extended_length < end - _PAD_SUBRECORD5_EXTENDED_START

    def _pack_flags(self) -> int:
        """
        Pack decoded flag booleans back into the shared PAD header flags.
        """
        flags = int(self._flags or 0)
        flags1 = flags & 0xFF
        flags2 = (flags >> 8) & 0xFF

        def _set(flag_byte: int, mask: int, enabled: bool) -> int:
            if enabled:
                return flag_byte | mask
            return flag_byte & (~mask & 0xFF)

        flags1 = _set(flags1, _PAD_FLAGS1_USER_ROUTED, bool(self.user_routed))
        flags1 = _set(flags1, _PAD_FLAGS1_UNLOCKED, not bool(self.is_locked))
        flags1 = _set(flags1, _PAD_FLAGS1_TENT_TOP, bool(self.is_tenting_top))
        flags1 = _set(flags1, _PAD_FLAGS1_TENT_BOTTOM, bool(self.is_tenting_bottom))
        flags1 = _set(flags1, _PAD_FLAGS1_FAB_TESTPOINT_TOP, bool(self.is_test_fab_top))
        flags2 = _set(
            flags2, _PAD_FLAGS2_FAB_TESTPOINT_BOTTOM, bool(self.is_test_fab_bottom)
        )

        if self._flags1_bit0:
            flags1 |= _PAD_FLAGS1_SELECTED
        else:
            flags1 &= ~_PAD_FLAGS1_SELECTED & 0xFF

        return flags1 | (flags2 << 8)

    def _build_subrecord5_extended_data(self) -> bytes:
        """
        Synthesize the extended PAD tail (offset 61 onward).
        """
        current_sig = self._subrecord5_extended_state_signature()
        if (
            self._subrecord5_extended_data
            and self._subrecord5_extended_signature is not None
            and current_sig == self._subrecord5_extended_signature
        ):
            return self._subrecord5_extended_data

        self._has_pad_cache = True
        self._has_mask_expansion = True
        self._has_power_plane_clearance_cache_state = True
        self._has_planes_cache_state = True
        current_sig = self._subrecord5_extended_state_signature()

        if self._subrecord5_extended_data:
            ext_data = bytearray(self._subrecord5_extended_data)
        else:
            ext_data = bytearray(b"\x00" * 57)

        min_len = 57
        if self.is_assy_test_point_top or self.is_assy_test_point_bottom:
            min_len = max(
                min_len,
                _PAD_ASSY_TESTPOINT_BOTTOM_OFFSET - _PAD_SUBRECORD5_EXTENDED_START + 1,
            )
        self._has_hole_tolerances |= self._mask_fields_need_modern_record(len(ext_data))
        tolerances_end = (
            _PAD_HOLE_NEGATIVE_TOLERANCE_OFFSET + 4 - _PAD_SUBRECORD5_EXTENDED_START
        )
        if (self._pin_package_length != 0 or self._has_propagation_delay) and len(
            ext_data
        ) < tolerances_end:
            self._has_hole_tolerances = True
        # A saved record that already holds the tolerances keeps its length:
        # its extension block (+171) frames the bytes after it, and an older
        # save's shorter block (18 bytes, a 194-byte record) would read as a
        # broken thermal relief table if padded to the modern 202.
        if self._has_hole_tolerances and len(ext_data) < tolerances_end:
            min_len = max(
                min_len,
                _PAD_SUBRECORD5_MODERN_LENGTH - _PAD_SUBRECORD5_EXTENDED_START,
            )
        if len(ext_data) < min_len:
            ext_data.extend(b"\x00" * (min_len - len(ext_data)))

        if not self._subrecord5_extended_data:
            ext_data[0] = 0
        ext_data[1] = int(self.pad_mode) & 0xFF
        if not self._subrecord5_extended_data:
            struct.pack_into("<I", ext_data, 2, 0)
        ext_data[6] = int(self.plane_connection_style) & 0xFF
        struct.pack_into("<i", ext_data, 7, int(self.cache_relief_conductor_width or 0))
        struct.pack_into(
            "<H", ext_data, 11, int(self.cache_relief_entries or 0) & 0xFFFF
        )
        struct.pack_into("<i", ext_data, 13, int(self.cache_relief_air_gap or 0))
        struct.pack_into(
            "<i", ext_data, 17, int(self.cache_power_plane_relief_expansion or 0)
        )
        struct.pack_into("<i", ext_data, 21, int(self.cache_power_plane_clearance or 0))
        struct.pack_into("<i", ext_data, 25, int(self.pastemask_expansion_manual or 0))
        struct.pack_into("<i", ext_data, 29, int(self.soldermask_expansion_manual or 0))
        ext_data[33] = int(self._cache_byte_94) & 0xFF
        ext_data[34] = int(self._cache_padding_95) & 0xFF
        ext_data[35] = int(self.cache_plane_connection_valid) & 0xFF
        ext_data[36] = int(self.cache_relief_conductor_width_valid) & 0xFF
        ext_data[37] = int(self.cache_relief_entries_valid) & 0xFF
        ext_data[38] = int(self.cache_relief_air_gap_valid) & 0xFF
        ext_data[39] = int(self.cache_power_plane_relief_expansion_valid) & 0xFF
        ext_data[40] = int(self.pastemask_expansion_mode) & 0xFF
        ext_data[41] = int(self.soldermask_expansion_mode) & 0xFF
        ext_data[42] = int(self.cache_power_plane_clearance_valid) & 0xFF
        ext_data[43] = int(self.cache_planes_valid) & 0xFF
        struct.pack_into(
            "<I", ext_data, 45, int(self.pad_user_union_index or 0) & 0xFFFFFFFF
        )
        struct.pack_into(
            "<i",
            ext_data,
            _PAD_JUMPER_ID_OFFSET - _PAD_SUBRECORD5_EXTENDED_START,
            _validate_pad_jumper_id(self.jumper_id),
        )
        struct.pack_into(
            "<I", ext_data, 53, int(self.layer_v7_save_id or 0) & 0xFFFFFFFF
        )
        if len(ext_data) > (
            _PAD_ASSY_TESTPOINT_TOP_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
        ):
            top_offset = _PAD_ASSY_TESTPOINT_TOP_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
            ext_data[top_offset] = (
                ext_data[top_offset] & ~_PAD_ASSY_TESTPOINT_BYTE_MASK
            ) | int(bool(self.is_assy_test_point_top))
        if len(ext_data) > (
            _PAD_ASSY_TESTPOINT_BOTTOM_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
        ):
            bottom_offset = (
                _PAD_ASSY_TESTPOINT_BOTTOM_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
            )
            ext_data[bottom_offset] = (
                ext_data[bottom_offset] & ~_PAD_ASSY_TESTPOINT_BYTE_MASK
            ) | int(bool(self.is_assy_test_point_bottom))
        _write_hole_edge_flag(ext_data, self.soldermask_expansion_from_hole_edge)
        _write_separate_bottom_solder(
            ext_data,
            self.soldermask_expansion_separate_bottom,
            self.soldermask_expansion_bottom_saved,
        )
        if self._has_hole_tolerances:
            pos_ext_offset = (
                _PAD_HOLE_POSITIVE_TOLERANCE_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
            )
            neg_ext_offset = (
                _PAD_HOLE_NEGATIVE_TOLERANCE_OFFSET - _PAD_SUBRECORD5_EXTENDED_START
            )
            struct.pack_into(
                "<i", ext_data, pos_ext_offset, int(self._hole_positive_tolerance)
            )
            struct.pack_into(
                "<i", ext_data, neg_ext_offset, int(self._hole_negative_tolerance)
            )
        _write_pad_timing_fields(
            ext_data,
            pin_package_length=int(self._pin_package_length),
            write_propagation_delay=bool(self._has_propagation_delay),
            propagation_delay_ps=float(self._propagation_delay_ps),
        )
        built = bytes(ext_data)
        self._subrecord5_extended_data = built
        self._subrecord5_extended_signature = current_sig
        return built

    def _has_synthesized_subrecord6_fields(self) -> bool:
        return any(
            (
                self.inner_size_x,
                self.inner_size_y,
                self.inner_shape,
                self.hole_shape,
                self.slot_size,
                self.slot_rotation,
                self.hole_offset_x,
                self.hole_offset_y,
                self.alt_shape,
                self.corner_radius,
                self.full_stack_layer_entries,
                self._removed_copper_layer_pending,
            )
        )

    def _effective_subrecord6_override_byte(self) -> int:
        """Return the SubRecord 6 offset 531 override flag byte."""
        if self._subrecord6_override_raw is not None:
            return int(self._subrecord6_override_raw) & 0xFF
        return (
            1
            if any(
                int(value) == _PAD_ALT_SHAPE_ROUNDED_RECTANGLE
                for value in self.alt_shape
            )
            else 0
        )

    def _synthesize_subrecord6_data(self) -> bytes:
        """
        Synthesize SubRecord 6 (SizeAndShapeByLayer) from typed fields.
        """
        if not self._has_synthesized_subrecord6_fields():
            return b""
        self._validate_full_stack_entry_count()

        def _pad_list(values: list[int], count: int, default: int = 0) -> list[int]:
            out = list(values[:count])
            if len(out) < count:
                out.extend([default] * (count - len(out)))
            return out

        content = bytearray()
        inner_size_x = _pad_list(
            [int(v) for v in self.inner_size_x], 29, int(self.mid_width or 0)
        )
        inner_size_y = _pad_list(
            [int(v) for v in self.inner_size_y], 29, int(self.mid_height or 0)
        )
        inner_shape = _pad_list(
            [int(v) for v in self.inner_shape],
            29,
            int(self.mid_shape or PadShape.CIRCLE),
        )
        hole_offset_x = _pad_list([int(v) for v in self.hole_offset_x], 32, 0)
        hole_offset_y = _pad_list([int(v) for v in self.hole_offset_y], 32, 0)
        alt_shape = _pad_list([int(v) for v in self.alt_shape], 32, 0)
        corner_radius = _pad_list([int(v) for v in self.corner_radius], 32, 0)

        for value in inner_size_x:
            content.extend(struct.pack("<i", value))
        for value in inner_size_y:
            content.extend(struct.pack("<i", value))
        content.extend(bytes(v & 0xFF for v in inner_shape))
        content.append(0)
        content.append(int(self.hole_shape) & 0xFF)
        content.extend(struct.pack("<i", int(self.slot_size or 0)))
        content.extend(struct.pack("<d", float(self.slot_rotation or 0.0)))
        for value in hole_offset_x:
            content.extend(struct.pack("<i", value))
        for value in hole_offset_y:
            content.extend(struct.pack("<i", value))
        content.append(self._effective_subrecord6_override_byte())
        content.extend(bytes(v & 0xFF for v in alt_shape))
        content.extend(bytes(v & 0xFF for v in corner_radius))

        if self.full_stack_layer_entries:
            content.extend(b"\x00" * 32)
            stride = 15
            content.extend(struct.pack("<I", len(self.full_stack_layer_entries)))
            content.extend(struct.pack("<I", stride))
            for (
                layer_code,
                mode_flags,
                shape_value,
                size_x,
                size_y,
                corner_pct,
            ) in self.full_stack_layer_entries:
                entry = bytearray()
                entry.extend(struct.pack("<h", int(layer_code)))
                entry.extend(struct.pack("<H", int(mode_flags) & 0xFFFF))
                entry.append(int(shape_value) & 0xFF)
                entry.extend(struct.pack("<i", int(size_x)))
                entry.extend(struct.pack("<i", int(size_y)))
                entry.extend(struct.pack("<H", int(corner_pct) & 0xFFFF))
                content.extend(entry)

        return bytes(content)

    @staticmethod
    def _encode_full_stack_entry(
        entry: tuple[int, int, int, int, int, int],
    ) -> bytes:
        layer_code, mode_flags, shape_value, size_x, size_y, corner_pct = entry
        return struct.pack(
            "<hHBiiH",
            int(layer_code),
            int(mode_flags) & 0xFFFF,
            int(shape_value) & 0xFF,
            int(size_x),
            int(size_y),
            int(corner_pct) & 0xFFFF,
        )

    def _removed_map_base_full_stack_entry(
        self,
    ) -> tuple[int, int, int, int, int, int]:
        """Return the native base entry used when first materializing the map."""
        raw_alt_shape = int(self.alt_shape[0]) if self.alt_shape else 0
        rounded = raw_alt_shape == _PAD_ALT_SHAPE_ROUNDED_RECTANGLE
        shape_value = raw_alt_shape if rounded else int(self.top_shape)
        corner_pct = (
            int(self.corner_radius[0])
            if rounded and self.corner_radius
            else _PAD_FULL_STACK_DEFAULT_CORNER_PERCENT
        )
        return (
            _PAD_FULL_STACK_BASE_LAYER_CODE,
            _PAD_FULL_STACK_BASE_MODE_FLAGS,
            shape_value,
            int(self.top_width),
            int(self.top_height),
            corner_pct,
        )

    def _materialize_removed_map_tail(
        self,
        content: bytes,
        *,
        source_was_empty: bool,
    ) -> bytes:
        """Materialize the Altium-authored 32-byte map and base table entry."""
        if len(content) not in {
            _PAD_SUBRECORD6_GEOMETRY_BYTES,
            _PAD_SUBRECORD6_MAP_END,
        }:
            raise ValueError(
                "cannot materialize pad removed-layer map from this layout"
            )

        geometry = bytearray(content[:_PAD_SUBRECORD6_GEOMETRY_BYTES])
        if source_was_empty and not self.alt_shape:
            geometry[532:564] = bytes([int(PadShape.CIRCLE)]) * 32
        removed_map = bytes(int(value) for value in self._removed_copper_layer_values)
        entry = self._encode_full_stack_entry(self._removed_map_base_full_stack_entry())
        return bytes(geometry) + removed_map + struct.pack("<II", 1, 15) + entry

    def _overlay_removed_copper_layer_map(self, content: bytes) -> bytes:
        """Patch only the canonical map lane of a framed tail."""
        if len(content) < _PAD_SUBRECORD6_TABLE_START:
            raise ValueError("cannot overlay pad removed-layer map without a table")
        if not self._subrecord6_tail_framing_valid:
            raise ValueError("cannot mutate pad removed-layer map with invalid framing")
        overlaid = bytearray(content)
        overlaid[_PAD_SUBRECORD6_GEOMETRY_BYTES:_PAD_SUBRECORD6_MAP_END] = bytes(
            int(value) for value in self._removed_copper_layer_values
        )
        return bytes(overlaid)

    def _overlay_full_stack_entries(self, content: bytes) -> bytes:
        """Overlay known full-stack fields without inventing unknown suffixes."""
        self._validate_full_stack_entry_count()
        if not self._subrecord6_tail_framing_valid:
            raise ValueError("cannot mutate full-stack entries with invalid framing")

        entries = self.full_stack_layer_entries
        length = len(content)
        if length == _PAD_SUBRECORD6_GEOMETRY_BYTES:
            prefix = content + bytes(_PAD_REMOVED_COPPER_LAYER_COUNT)
            encoded = b"".join(
                self._encode_full_stack_entry(entry) for entry in entries
            )
            return prefix + struct.pack("<II", len(entries), 15) + encoded
        if length == _PAD_SUBRECORD6_MAP_END:
            encoded = b"".join(
                self._encode_full_stack_entry(entry) for entry in entries
            )
            return content + struct.pack("<II", len(entries), 15) + encoded
        if length < _PAD_SUBRECORD6_TABLE_START:
            raise ValueError("cannot mutate full-stack entries with invalid framing")

        original_count = self._subrecord6_entry_count
        stride = self._subrecord6_entry_stride
        if original_count is None or stride is None:
            raise ValueError("cannot mutate full-stack entries with invalid framing")
        if stride > _PAD_SUBRECORD6_KNOWN_ENTRY_BYTES:
            if len(entries) != original_count:
                raise ValueError(
                    "cannot change full-stack cardinality with an unknown entry stride"
                )
            overlaid = bytearray(content)
            for index, entry in enumerate(entries):
                start = _PAD_SUBRECORD6_TABLE_START + index * stride
                overlaid[start : start + _PAD_SUBRECORD6_KNOWN_ENTRY_BYTES] = (
                    self._encode_full_stack_entry(entry)
                )
            return bytes(overlaid)
        if stride != _PAD_SUBRECORD6_KNOWN_ENTRY_BYTES and entries:
            raise ValueError(
                "cannot add full-stack entries with an unknown entry stride"
            )

        encoded = b"".join(self._encode_full_stack_entry(entry) for entry in entries)
        prefix = bytearray(content[:_PAD_SUBRECORD6_TABLE_START])
        struct.pack_into("<II", prefix, _PAD_SUBRECORD6_MAP_END, len(entries), 15)
        return bytes(prefix) + encoded + self._subrecord6_residual_data

    def _validate_full_stack_entry_count(self) -> None:
        if len(self.full_stack_layer_entries) > MAX_INDEXED_ITEMS_PER_RECORD:
            raise ValueError("pad full-stack entries exceed the 65,536 item limit")

    @staticmethod
    def _overlay_changed_geometry_sequence(
        target: bytearray,
        synthesized: bytes,
        original_values: tuple[object, ...],
        current_values: tuple[object, ...],
        *,
        offset: int,
        count: int,
        width: int,
    ) -> None:
        for index in range(count):
            original = original_values[index] if index < len(original_values) else None
            current = current_values[index] if index < len(current_values) else None
            if original == current:
                continue
            start = offset + index * width
            target[start : start + width] = synthesized[start : start + width]

    def _overlay_subrecord6_geometry(
        self,
        raw: bytes,
        synthesized: bytes,
    ) -> bytes:
        """Patch changed known geometry fields and preserve every other byte."""
        original = self._subrecord6_geometry_signature
        if original is None:
            raise ValueError("cannot mutate pad geometry without a parsed signature")
        current = self._subrecord6_geometry_state_signature()
        overlaid = bytearray(raw)
        for field_index, offset, count, width in _PAD_SUBRECORD6_SEQUENCE_FIELDS:
            self._overlay_changed_geometry_sequence(
                overlaid,
                synthesized,
                cast(tuple[object, ...], original[field_index]),
                cast(tuple[object, ...], current[field_index]),
                offset=offset,
                count=count,
                width=width,
            )
        for field_index, offset, width in _PAD_SUBRECORD6_SCALAR_FIELDS:
            if original[field_index] != current[field_index]:
                overlaid[offset : offset + width] = synthesized[offset : offset + width]
        if original[10] != current[10]:
            overlaid[_PAD_SUBRECORD6_OVERRIDE_OFFSET] = synthesized[
                _PAD_SUBRECORD6_OVERRIDE_OFFSET
            ]
        elif original[8] != current[8]:
            orig_rounded = any(
                int(value) == _PAD_ALT_SHAPE_ROUNDED_RECTANGLE
                for value in cast(tuple[int, ...], original[8])
            )
            curr_rounded = any(
                int(value) == _PAD_ALT_SHAPE_ROUNDED_RECTANGLE
                for value in cast(tuple[int, ...], current[8])
            )
            if orig_rounded != curr_rounded:
                overlaid[_PAD_SUBRECORD6_OVERRIDE_OFFSET] = 1 if curr_rounded else 0
        return bytes(overlaid)

    def _overlay_subrecord6_typed_fields(
        self,
        raw: bytes,
        synthesized: bytes,
        *,
        geometry_changed: bool,
        entries_changed: bool,
    ) -> bytes:
        """Overlay typed geometry and entry fields onto parsed bytes."""
        if not raw:
            return synthesized
        if geometry_changed and len(raw) < _PAD_SUBRECORD6_GEOMETRY_BYTES:
            raise ValueError("cannot mutate truncated SubRecord 6 geometry")
        if geometry_changed:
            built = self._overlay_subrecord6_geometry(raw, synthesized)
        else:
            built = raw
        if entries_changed:
            return self._overlay_full_stack_entries(built)
        return built

    def _apply_removed_copper_layer_map(self, built: bytes, raw: bytes) -> bytes:
        """Apply one reviewed removed-map transition to SubRecord 6."""
        if len(raw) not in {
            0,
            _PAD_SUBRECORD6_GEOMETRY_BYTES,
            _PAD_SUBRECORD6_MAP_END,
        }:
            return self._overlay_removed_copper_layer_map(built)
        if self.full_stack_layer_entries:
            raise ValueError(
                "cannot combine first removed-layer materialization with "
                "full-stack entry mutation"
            )
        return self._materialize_removed_map_tail(
            built,
            source_was_empty=not raw,
        )

    def _subrecord6_geometry_changed(self) -> bool:
        original = self._subrecord6_geometry_signature
        if original is None:
            return bool(self._subrecord6_geometry_state_signature())
        return self._subrecord6_geometry_state_signature() != original

    def _subrecord6_entries_changed(self) -> bool:
        original = self._subrecord6_full_stack_signature
        if original is None:
            return bool(self.full_stack_layer_entries)
        return self._full_stack_state_signature() != original

    def _subrecord6_map_changed(self) -> bool:
        return (
            tuple(self._removed_copper_layer_values)
            != self._removed_copper_layer_original
        )

    def _validate_removed_map_entry_combination(
        self,
        raw: bytes,
        *,
        map_changed: bool,
    ) -> None:
        if (
            map_changed
            and len(raw)
            in {
                0,
                _PAD_SUBRECORD6_GEOMETRY_BYTES,
                _PAD_SUBRECORD6_MAP_END,
            }
            and self.full_stack_layer_entries
        ):
            raise ValueError(
                "cannot combine first removed-layer materialization with "
                "full-stack entry mutation"
            )

    def _compose_subrecord6_data(
        self,
        *,
        geometry_changed: bool,
        entries_changed: bool,
        map_changed: bool,
    ) -> bytes:
        synthesized = self._synthesize_subrecord6_data()
        built = self._overlay_subrecord6_typed_fields(
            self._subrecord6_data,
            synthesized,
            geometry_changed=geometry_changed,
            entries_changed=entries_changed,
        )
        if map_changed:
            return self._apply_removed_copper_layer_map(
                built,
                self._subrecord6_data,
            )
        return built

    def _preflight_subrecord6_write(self) -> None:
        """Reject unsafe SubRecord 6 mutations before any serializer cache changes."""
        self._validate_full_stack_entry_count()
        raw = self._subrecord6_data
        geometry_changed = self._subrecord6_geometry_changed()
        entries_changed = self._subrecord6_entries_changed()
        if geometry_changed and raw and len(raw) < _PAD_SUBRECORD6_GEOMETRY_BYTES:
            raise ValueError("cannot mutate truncated SubRecord 6 geometry")
        if entries_changed:
            self._preflight_full_stack_entry_write(raw)
        map_changed = self._subrecord6_map_changed()
        self._validate_removed_map_entry_combination(raw, map_changed=map_changed)
        if any((geometry_changed, entries_changed, map_changed)):
            self._compose_subrecord6_data(
                geometry_changed=geometry_changed,
                entries_changed=entries_changed,
                map_changed=map_changed,
            )

    def _preflight_full_stack_entry_write(self, raw: bytes) -> None:
        if not self._subrecord6_tail_framing_valid:
            raise ValueError("cannot mutate full-stack entries with invalid framing")
        if len(raw) in {
            0,
            _PAD_SUBRECORD6_GEOMETRY_BYTES,
            _PAD_SUBRECORD6_MAP_END,
        }:
            return
        if len(raw) < _PAD_SUBRECORD6_TABLE_START:
            raise ValueError("cannot mutate full-stack entries with invalid framing")
        count = self._subrecord6_entry_count
        stride = self._subrecord6_entry_stride
        if count is None or stride is None:
            raise ValueError("cannot mutate full-stack entries with invalid framing")
        if stride > _PAD_SUBRECORD6_KNOWN_ENTRY_BYTES:
            if len(self.full_stack_layer_entries) != count:
                raise ValueError(
                    "cannot change full-stack cardinality with an unknown entry stride"
                )
            return
        if (
            stride != _PAD_SUBRECORD6_KNOWN_ENTRY_BYTES
            and self.full_stack_layer_entries
        ):
            raise ValueError(
                "cannot add full-stack entries with an unknown entry stride"
            )

    def _build_subrecord6_data(self) -> bytes:
        """Build SubRecord 6 with lossless overlays on parsed raw bytes."""
        geometry_changed = self._subrecord6_geometry_changed()
        entries_changed = self._subrecord6_entries_changed()
        map_changed = self._subrecord6_map_changed()
        built = self._compose_subrecord6_data(
            geometry_changed=geometry_changed,
            entries_changed=entries_changed,
            map_changed=map_changed,
        )

        self._subrecord6_data = built
        if len(built) >= _PAD_SUBRECORD6_GEOMETRY_BYTES:
            self._subrecord6_override_raw = built[_PAD_SUBRECORD6_OVERRIDE_OFFSET]
        self._parse_subrecord6_tail(built)
        self._subrecord6_geometry_signature = (
            self._subrecord6_geometry_state_signature()
        )
        self._subrecord6_full_stack_signature = self._full_stack_state_signature()
        self._subrecord6_signature = self._subrecord6_state_signature()
        return built

    @property
    def semantic_top_shape(self) -> int:
        """
        Return the first-class semantic top shape, including custom pads.
        """
        if self.custom_shape is not None:
            return int(PadShape.CUSTOM)
        return int(self.effective_top_shape)

    def serialize_to_binary(self) -> bytes:
        """
        Serialize PAD record to binary format.

        Returns:
            Binary data ready to write to stream

        Strategy:
            PAD records are complex with 6 SubRecords.
            For round-trip, use stored raw binary if available.
            For from-scratch creation, build minimal required SubRecords.
        """
        self._preflight_subrecord6_write()
        state_sig = self._state_signature()
        cached_sig = getattr(self, "_raw_binary_signature", None)
        if self._raw_binary is not None and cached_sig == state_sig:
            return self._raw_binary

        # Create from scratch
        record = bytearray()

        # Type byte (0x02 = PAD)
        record.append(0x02)

        # SubRecord 1: Designator (Pascal string)
        subrecord1_content = bytearray(encode_pcb_pascal(self.designator))
        record.extend(struct.pack("<I", len(subrecord1_content)))
        record.extend(subrecord1_content)

        # SubRecord 2: Unknown (use captured data if available)
        if self._subrecord2_data:
            record.extend(struct.pack("<I", len(self._subrecord2_data)))
            record.extend(self._subrecord2_data)
        else:
            record.extend(struct.pack("<I", 0))

        # SubRecord 3: Unknown (use captured data if available)
        if self._subrecord3_data:
            record.extend(struct.pack("<I", len(self._subrecord3_data)))
            record.extend(self._subrecord3_data)
        else:
            record.extend(struct.pack("<I", 0))

        # SubRecord 4: Unknown (use captured data if available)
        if self._subrecord4_data:
            record.extend(struct.pack("<I", len(self._subrecord4_data)))
            record.extend(self._subrecord4_data)
        else:
            record.extend(struct.pack("<I", 0))

        # SubRecord 5: SizeAndShape (main geometry - 110 bytes minimum)
        subrecord5_content = bytearray()

        # Offset 0: Layer
        subrecord5_content.append(self.layer)

        # Offset 1-2: Flags (use captured value or 0 for new records)
        packed_flags = self._pack_flags()
        subrecord5_content.extend(struct.pack("<H", packed_flags))

        # Offset 3-4: Net index
        net = PCB_UNLINKED_INDEX if self.net_index is None else self.net_index
        subrecord5_content.extend(struct.pack("<H", net))

        # Offset 5-6: Polygon index (always PCB_UNLINKED_INDEX for pads)
        subrecord5_content.extend(struct.pack("<H", self.polygon_index))

        # Offset 7-8: Component index
        comp = (
            PCB_UNLINKED_INDEX if self.component_index is None else self.component_index
        )
        subrecord5_content.extend(struct.pack("<H", comp))

        # Offset 9-12: Union index (0xFFFFFFFF=none)
        subrecord5_content.extend(struct.pack("<I", self.union_index))

        # Offset 13-20: Position (X, Y as int32)
        subrecord5_content.extend(struct.pack("<i", self.x))
        subrecord5_content.extend(struct.pack("<i", self.y))

        # Offset 21-44: Layer-specific widths and heights (6 x int32)
        subrecord5_content.extend(struct.pack("<i", self.top_width))
        subrecord5_content.extend(struct.pack("<i", self.top_height))
        subrecord5_content.extend(struct.pack("<i", self.mid_width))
        subrecord5_content.extend(struct.pack("<i", self.mid_height))
        subrecord5_content.extend(struct.pack("<i", self.bot_width))
        subrecord5_content.extend(struct.pack("<i", self.bot_height))

        # Offset 45-48: Hole size (uint32)
        subrecord5_content.extend(struct.pack("<I", self.hole_size))

        # Offset 49-51: Shapes (3 bytes)
        subrecord5_content.append(self.top_shape)
        subrecord5_content.append(self.mid_shape)
        subrecord5_content.append(self.bot_shape)

        # Offset 52-59: Rotation (double)
        subrecord5_content.extend(struct.pack("<d", self.rotation))

        # Offset 60: Plated (1 byte)
        subrecord5_content.append(self._plated_byte())

        # Append any extended data captured during parsing (for round-trip)
        ext_data = self._build_subrecord5_extended_data()
        if ext_data:
            subrecord5_content.extend(ext_data)

        # Write SubRecord 5
        record.extend(struct.pack("<I", len(subrecord5_content)))
        record.extend(subrecord5_content)

        # SubRecord 6: SizeAndShapeByLayer
        current_subrecord6_sig = self._subrecord6_state_signature()
        if (
            self._subrecord6_data
            and self._subrecord6_signature is not None
            and current_subrecord6_sig == self._subrecord6_signature
        ):
            subrecord6_data = self._subrecord6_data
        elif self._has_synthesized_subrecord6_fields():
            subrecord6_data = self._build_subrecord6_data()
        else:
            subrecord6_data = self._subrecord6_data
        if subrecord6_data:
            record.extend(struct.pack("<I", len(subrecord6_data)))
            record.extend(subrecord6_data)
        else:
            record.extend(struct.pack("<I", 0))

        result = bytes(record)
        self._raw_binary = result
        self._raw_binary_signature = self._state_signature()
        return result

    @property
    def corner_radius_percentage(self) -> int:
        """
        Get corner radius percentage for top layer (0 if not rounded rect).
        """
        if self.corner_radius and len(self.corner_radius) > 0:
            # Index 0 = top layer in the 32-layer array
            return self.corner_radius[0]
        return 0

    @property
    def corner_radius_percent_exact(self) -> float | None:
        """
        Exact fractional corner percent for the top layer, or None.

        Sourced from the CornerRadiusChamfer stream (or fractional authoring).
        Falls back to the pad's own layer entry so single-layer bottom pads
        report their exact value too. Returns None when only the rounded
        integer lane exists; use `corner_radius_percentage` for that lane.
        """
        exact = self.exact_corner_radius_percent_by_layer
        if not exact:
            return None
        value = exact.get("TOP")
        if value is not None:
            return value
        try:
            layer_token = PcbLayer(self.layer).name
        except ValueError:
            return None
        return exact.get(layer_token)

    def exact_corner_radius_percent_on_layer(self, layer: PcbLayer) -> float | None:
        """
        Exact fractional corner percent for one layer, or None.
        """
        return self.exact_corner_radius_percent_by_layer.get(layer.name)

    def corner_radius_mils_on_layer(self, layer: PcbLayer) -> float:
        """
        Corner radius in mils on one layer for rounded-rectangle pads.

        Prefers the exact fractional percent lane when present, otherwise
        uses the rounded per-layer integer lane. Returns 0.0 for pads with
        no rounded corners on the layer.
        """
        if layer == PcbLayer.BOTTOM:
            width_iu, height_iu = self.bot_width, self.bot_height
        elif 1 < int(layer.value) < 32:
            width_iu, height_iu = self.mid_width, self.mid_height
        else:
            width_iu, height_iu = self.top_width, self.top_height
        return self._layer_corner_radius_mils(
            layer,
            self._from_internal_units(width_iu),
            self._from_internal_units(height_iu),
        )

    @property
    def effective_top_shape(self) -> int:
        """
        Get effective top layer shape, applying SubRecord 6 alt_shape overrides.

                SubRecord 5 stores the base shape (often ROUND even for rounded rect pads).
                SubRecord 6 alt_shape overrides this per-layer (e.g. value 9 = RoundedRect).
        """
        if self._alt_shapes_apply() and self.alt_shape:
            override = _ALT_SHAPE_OVERRIDE.get(self.alt_shape[0])
            if override is not None:
                return override
        return self.top_shape

    @property
    def soldermask_expansion_mils(self) -> float:
        """
        Get soldermask expansion in mils (manual value).
        """
        return self._from_internal_units(self.soldermask_expansion_manual)

    @property
    def pastemask_expansion_mils(self) -> float:
        """
        Get pastemask expansion in mils (manual value).
        """
        return self._from_internal_units(self.pastemask_expansion_manual)

    @property
    def hole_size_mils(self) -> float:
        """
        Get hole size in mils.
        """
        return self._from_internal_units(self.hole_size)

    def _pad_offset_layer_index(
        self, layer: "PcbLayer | int | None" = None
    ) -> int | None:
        """
        Map a requested layer to the pad-offset array index (0-31).
        """
        offsets_x = self.hole_offset_x or []
        offsets_y = self.hole_offset_y or []
        count = min(len(offsets_x), len(offsets_y))
        if count <= 0:
            return None

        layer_id: int | None = None
        if layer is None:
            layer_id = None
        elif isinstance(layer, int):
            layer_id = layer
        else:
            layer_id = int(layer.value)

        if layer_id is not None and 1 <= layer_id <= count:
            return layer_id - 1

        if layer_id in (
            PcbLayer.TOP_OVERLAY.value,
            PcbLayer.TOP_PASTE.value,
            PcbLayer.TOP_SOLDER.value,
        ):
            return 0
        if layer_id in (
            PcbLayer.BOTTOM_OVERLAY.value,
            PcbLayer.BOTTOM_PASTE.value,
            PcbLayer.BOTTOM_SOLDER.value,
        ):
            return min(31, count - 1)

        return 0

    def pad_offset_internal_units(
        self, layer: "PcbLayer | int | None" = None
    ) -> tuple[int, int]:
        """
        Get pad-center offset (internal units) for a given layer.
        """
        offsets_x = self.hole_offset_x or []
        offsets_y = self.hole_offset_y or []
        if not offsets_x or not offsets_y:
            return (0, 0)

        idx = self._pad_offset_layer_index(layer)
        if idx is None:
            return (0, 0)
        off_x = int(offsets_x[idx])
        off_y = int(offsets_y[idx])
        return self._rotate_pad_offset_internal_units(off_x, off_y)

    def _rotate_pad_offset_internal_units(
        self, off_x: int, off_y: int
    ) -> tuple[int, int]:
        """
        Rotate pad offset vector into board coordinates using pad rotation.
        """
        rotation = float(self.rotation or 0.0) % 360.0
        if math.isclose(rotation, 0.0, abs_tol=1e-9):
            return (off_x, off_y)

        # Fast exact paths for orthogonal pads (the common castellated case).
        quarter_turns = round(rotation / 90.0)
        if math.isclose(rotation, quarter_turns * 90.0, abs_tol=1e-9):
            turn = quarter_turns % 4
            if turn == 1:
                return (-off_y, off_x)
            if turn == 2:
                return (-off_x, -off_y)
            if turn == 3:
                return (off_y, -off_x)
            return (off_x, off_y)

        angle = math.radians(rotation)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)
        rot_x = off_x * cos_a - off_y * sin_a
        rot_y = off_x * sin_a + off_y * cos_a
        return (int(round(rot_x)), int(round(rot_y)))

    def pad_center_internal_units(
        self, layer: "PcbLayer | int | None" = None
    ) -> tuple[int, int]:
        """
        Get copper pad center in internal units for a given layer.
        """
        off_x, off_y = self.pad_offset_internal_units(layer)
        return (int(self.x) + off_x, int(self.y) + off_y)

    def pad_center_mils(
        self, layer: "PcbLayer | int | None" = None
    ) -> tuple[float, float]:
        """
        Get copper pad center in mils for a given layer.
        """
        cx_iu, cy_iu = self.pad_center_internal_units(layer)
        return (self._from_internal_units(cx_iu), self._from_internal_units(cy_iu))

    def hole_center_internal_units(
        self, layer: "PcbLayer | int | None" = None
    ) -> tuple[int, int]:
        """
        Get drilled-hole center in internal units.

                Hole center is anchored at the base pad location regardless of
                per-layer copper pad offsets.
        """
        _ = layer
        return (int(self.x), int(self.y))

    def hole_center_mils(
        self, layer: "PcbLayer | int | None" = None
    ) -> tuple[float, float]:
        """
        Get drilled-hole center in mils.
        """
        cx_iu, cy_iu = self.hole_center_internal_units(layer)
        return (self._from_internal_units(cx_iu), self._from_internal_units(cy_iu))

    @property
    def soldermask_expansion_bottom(self) -> int:
        """The bottom side's solder mask expansion, internal units: the
        separate bottom expansion the pad saves at main SubRecord 5 +121 when
        its +120 flag is set, else the top's (``soldermask_expansion_manual``).
        Altium 26.10.1.6's pad reader takes the bottom expansion from +121
        when +120 is above 0, and from
        +90 otherwise: 4.0 mm pads open 4.1 mm on Top Solder (Manual 0.05 mm)
        and 4.2032 mm on Bottom Solder (4 mil at +121)."""

        # A pad built without reading a record (authored, copied) saves none.
        if getattr(self, "soldermask_expansion_separate_bottom", False):
            return int(getattr(self, "soldermask_expansion_bottom_saved", 0))
        return int(self.soldermask_expansion_manual)

    @property
    def is_through_hole(self) -> bool:
        """
        Check if this is a through-hole pad.
        """
        return self.hole_size > 0

    @property
    def is_smt(self) -> bool:
        """
        Check if this is an SMT pad.
        """
        return self.hole_size == 0

    def _source_layer(self) -> PcbLayer | None:
        """
        Resolve this pad's source layer enum.
        """
        try:
            return PcbLayer(int(self.layer))
        except ValueError:
            return None

    def _full_stack_layer_override(
        self,
        layer: "PcbLayer | int",
    ) -> tuple[int, int, int, int, int, int] | None:
        """
        Return the best explicit full-stack override entry for a layer.

                The optional SubRecord 6 tail stores explicit per-layer openings for
                some pads, especially older full-stack pads. Prefer entries with
                non-zero low mode-flag bits because those behave like real overrides.
                Fall back to a single matching entry when that is all we have.
        """
        layer_code = int(layer.value) if isinstance(layer, PcbLayer) else int(layer)
        if isinstance(layer, PcbLayer):
            if layer == PcbLayer.TOP_SOLDER:
                layer_code = 8
            elif layer == PcbLayer.BOTTOM_SOLDER:
                layer_code = 9
        entries = getattr(self, "full_stack_layer_entries", None) or []
        candidates: list[tuple[int, int, int, int, int, int]] = []
        for entry in entries:
            try:
                if int(entry[0]) != layer_code:
                    continue
                candidates.append(entry)
            except (TypeError, ValueError, IndexError):
                continue
        if not candidates:
            return None

        override = None
        for entry in candidates:
            try:
                mode_flags = int(entry[1] or 0)
            except (TypeError, ValueError, IndexError):
                continue
            if (mode_flags & 0xFF) != 0:
                override = entry
        if override is not None:
            return override
        if len(candidates) == 1:
            return candidates[0]
        return None

    def _full_stack_layer_size(self, layer: "PcbLayer | int") -> tuple[int, int] | None:
        """
        Return explicit full-stack size override for a specific layer.
        """
        entry = self._full_stack_layer_override(layer)
        if entry is None:
            return None
        try:
            return (int(entry[3] or 0), int(entry[4] or 0))
        except (TypeError, ValueError, IndexError):
            return None

    @staticmethod
    def _side_base_layer(layer: PcbLayer) -> PcbLayer:
        """
        Map side-specific mask/paste layers to their copper-side geometry.
        """
        if layer.is_bottom_side():
            return PcbLayer.BOTTOM
        return PcbLayer.TOP

    def _should_render_on_layer(self, layer: PcbLayer) -> bool:
        """
        Check if this pad contributes geometry on the requested layer.
        """
        source_layer = self._source_layer()
        if source_layer is None:
            return False

        if self.is_through_hole:
            if layer.is_copper():
                return True
            if layer == PcbLayer.TOP_SOLDER:
                explicit = self._full_stack_layer_size(layer)
                if explicit is not None:
                    return explicit[0] > 0 and explicit[1] > 0
                return not self.is_tenting_top
            if layer == PcbLayer.BOTTOM_SOLDER:
                explicit = self._full_stack_layer_size(layer)
                if explicit is not None:
                    return explicit[0] > 0 and explicit[1] > 0
                return not self.is_tenting_bottom
            return False

        solder_only = is_pad_solder_mask_only(self)

        if source_layer == PcbLayer.MULTI_LAYER:
            if layer == PcbLayer.TOP_SOLDER:
                return not self.is_tenting_top
            if layer == PcbLayer.BOTTOM_SOLDER:
                return not self.is_tenting_bottom
            if layer.is_copper():
                return not solder_only
            return False

        if source_layer == PcbLayer.TOP:
            if layer == PcbLayer.TOP:
                return not solder_only
            if layer == PcbLayer.TOP_SOLDER:
                return True
            if layer == PcbLayer.TOP_PASTE:
                if solder_only:
                    return False
                width_iu, height_iu = self._layer_size(PcbLayer.TOP)
                return has_pad_paste_opening(self, width_iu, height_iu)
            return False

        if source_layer == PcbLayer.BOTTOM:
            if layer == PcbLayer.BOTTOM:
                return not solder_only
            if layer == PcbLayer.BOTTOM_SOLDER:
                return True
            if layer == PcbLayer.BOTTOM_PASTE:
                if solder_only:
                    return False
                width_iu, height_iu = self._layer_size(PcbLayer.BOTTOM)
                return has_pad_paste_opening(self, width_iu, height_iu)
            return False

        if source_layer.is_copper():
            return layer.value == source_layer.value

        return layer.value == source_layer.value

    def _should_force_svg_copper_render(self, layer: PcbLayer) -> bool:
        """
        Allow board-SVG copper rendering for flagged testpoint pads.

                Altium's IPC output can serialize some TC2030-style testpoint pads as
                solder-mask-only apertures while the board renderer still shows the
                underlying copper on the owning side. Keep that distinction localized
                to SVG instead of weakening the generic mask-only heuristic.
        """
        return should_force_pad_copper_render(self, layer)

    def _local_stack_layer_size(self, layer: PcbLayer) -> tuple[int, int] | None:
        if layer == PcbLayer.TOP:
            return int(self.top_width), int(self.top_height)
        if layer == PcbLayer.BOTTOM:
            return int(self.bot_width), int(self.bot_height)
        if layer.is_copper() and 2 <= layer.value <= 31:
            return int(self.mid_width), int(self.mid_height)
        return None

    def _inner_copper_layer_size(self, layer: PcbLayer) -> tuple[int, int]:
        idx = _inner_lane_index(layer)
        inner_x = (
            self.inner_size_x[idx]
            if 0 <= idx < len(self.inner_size_x) and idx < len(self.inner_size_y)
            else 0
        )
        inner_y = (
            self.inner_size_y[idx]
            if 0 <= idx < len(self.inner_size_x) and idx < len(self.inner_size_y)
            else 0
        )
        w = int(inner_x or self.mid_width or self.top_width or self.width)
        h = int(inner_y or self.mid_height or self.top_height or self.height)
        return w, h

    def _layer_size(self, layer: PcbLayer) -> tuple[int, int]:
        """
        Get pad width/height (internal units) for a specific layer.
        """
        if layer in (PcbLayer.TOP_SOLDER, PcbLayer.BOTTOM_SOLDER):
            explicit = self._full_stack_layer_size(layer)
            if explicit is not None:
                return explicit

        if layer in (
            PcbLayer.TOP_PASTE,
            PcbLayer.TOP_SOLDER,
            PcbLayer.BOTTOM_PASTE,
            PcbLayer.BOTTOM_SOLDER,
        ):
            layer = self._side_base_layer(layer)

        if self.pad_mode == 1:
            # A local stack's top, middle and bottom bodies apply as saved; a
            # body of 0 x 0 has no copper on its layers (Altium's AT long bus
            # and Eurocard templates save holeless pads of 40 mil top and
            # bottom and a 0 x 0 middle, and draw nothing on the inner layers).
            local = self._local_stack_layer_size(layer)
            if local is not None:
                return local

        if layer == PcbLayer.TOP:
            return int(self.top_width or self.width), int(
                self.top_height or self.height
            )
        if layer == PcbLayer.BOTTOM:
            return (
                int(self.bot_width or self.top_width or self.width),
                int(self.bot_height or self.top_height or self.height),
            )
        if layer.is_copper() and 2 <= layer.value <= 31:
            return self._inner_copper_layer_size(layer)
        return int(self.top_width or self.width), int(self.top_height or self.height)

    def _layer_shape_body_layer(self, layer: PcbLayer) -> PcbLayer:
        if layer in (
            PcbLayer.TOP_PASTE,
            PcbLayer.TOP_SOLDER,
            PcbLayer.BOTTOM_PASTE,
            PcbLayer.BOTTOM_SOLDER,
        ):
            return self._side_base_layer(layer)
        return layer

    def _alt_shapes_apply(self) -> bool:
        """
        Whether Altium uses the SubRecord 6 alternate-shape lanes (its
        OverrideWithV6_6Shapes).

        A local-stack pad uses them only when SubRecord 6 carries the
        full-stack table; a simple pad uses them with or without it.
        """
        return self.pad_mode != 1 or bool(self.full_stack_layer_entries)

    def _layer_alt_shape_override(self, layer: PcbLayer) -> int | None:
        layer = self._layer_shape_body_layer(layer)

        layer_idx = layer.value - 1
        if self._alt_shapes_apply() and 0 <= layer_idx < len(self.alt_shape):
            override = _ALT_SHAPE_OVERRIDE.get(self.alt_shape[layer_idx])
            if override is not None:
                return int(override)
        return None

    def _layer_raw_tshape(self, layer: PcbLayer) -> int:
        layer = self._layer_shape_body_layer(layer)

        if layer == PcbLayer.BOTTOM:
            return int(self.bot_shape)
        if layer.is_copper() and 2 <= layer.value <= 31:
            idx = _inner_lane_index(layer)
            if 0 <= idx < len(self.inner_shape):
                inner_shape = int(self.inner_shape[idx])
                if inner_shape != 0:
                    return inner_shape
            return int(self.mid_shape)
        return int(self.top_shape)

    def _layer_shape(self, layer: PcbLayer) -> int:
        """
        Get effective pad shape for the requested layer.
        """
        override = self._layer_alt_shape_override(layer)
        if override is not None:
            return override
        return self._layer_raw_tshape(layer)

    def _layer_corner_radius_mils(
        self,
        layer: PcbLayer,
        width_mils: float,
        height_mils: float,
        *,
        default_percent: int = 0,
    ) -> float:
        """
        Get corner radius in mils for rounded-rectangle pads.
        """
        exact_pct = self.exact_corner_radius_percent_on_layer(layer)
        if exact_pct is not None and exact_pct > 0:
            minor_mils = min(width_mils, height_mils)
            return min((exact_pct / 200.0) * minor_mils, minor_mils / 2.0)

        pct = 0
        explicit_pct = False
        source_pct = False
        layer_idx = layer.value - 1
        if 0 <= layer_idx < len(self.corner_radius):
            pct = int(self.corner_radius[layer_idx])
            explicit_pct = True
            source_pct = pct > 0
        elif self.corner_radius_percentage > 0:
            pct = int(self.corner_radius_percentage)
            source_pct = True

        if pct <= 0 and (default_percent or not explicit_pct):
            pct = int(default_percent or 0)
            source_pct = False

        if pct <= 0:
            return 0.0

        minor_mils = min(width_mils, height_mils)
        divisor = 200.0 if source_pct else 100.0
        return min((pct / divisor) * minor_mils, minor_mils / 2.0)

    def _octagon_points(
        self,
        cx: float,
        cy: float,
        half_w: float,
        half_h: float,
        rotation_deg: float,
    ) -> list[tuple[float, float]]:
        """
        Build 8-vertex octagon points around center.
        """
        chamfer = min(half_w, half_h) / 2.0
        local = [
            (half_w, -(half_h - chamfer)),
            (half_w, half_h - chamfer),
            (half_w - chamfer, half_h),
            (-(half_w - chamfer), half_h),
            (-half_w, half_h - chamfer),
            (-half_w, -(half_h - chamfer)),
            (-(half_w - chamfer), -half_h),
            (half_w - chamfer, -half_h),
        ]

        if abs(rotation_deg) < 1e-9:
            return [(cx + x, cy + y) for x, y in local]

        angle = math.radians(rotation_deg)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)
        points: list[tuple[float, float]] = []
        for x_local, y_local in local:
            rx = x_local * cos_a - y_local * sin_a
            ry = x_local * sin_a + y_local * cos_a
            points.append((cx + rx, cy + ry))
        return points

    def __repr__(self) -> str:
        pad_type = "TH" if self.is_through_hole else "SMT"
        return (
            f"<AltiumPcbPad '{self.designator}' {pad_type} "
            f"layer={self.layer} "
            f"pos=({self.x_mils:.2f}, {self.y_mils:.2f}) "
            f"size=({self.width_mils:.2f}x{self._from_internal_units(self.height):.2f})mil>"
        )
