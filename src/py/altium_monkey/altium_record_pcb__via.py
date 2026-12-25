"""
Parse PCB via primitive records.
"""

import logging
import math
import struct
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from .altium_pcb_subrecord import read_pcb_subrecord, zero_filled
from .altium_pcb_enums import (
    PcbIpc4761ViaType,
    PcbViaMode,
    PcbViaStructureFeatureSide,
    PcbViaStructureFeatureType,
)
from .altium_pcb_hole_tolerance import (
    PCB_HOLE_TOLERANCE_UNSET,
    hole_tolerance_internal_from_mils,
    hole_tolerance_mils_from_internal,
)
from .altium_pcb_layer_ref import (
    VIA_SPAN_ENDPOINT_FAMILIES,
    PcbLayerLike,
    PcbLayerRef,
    PcbLayerResolutionError,
    coerce_pcb_layer_ref,
)
from .altium_record_pcb__pad import (
    PcbPadThermalProfile,
    decode_pcb_thermal_profile,
    encode_pcb_thermal_profile,
)
from .altium_record_types import (
    PCB_UNLINKED_INDEX,
    PcbGraphicalObject,
    PcbLayer,
    PcbRecordType,
)

if TYPE_CHECKING:
    from .altium_pcb_layer_ref import PcbLayerRegistry
    from .altium_pcb_via_structure import (
        AltiumPcbViaStructure,
        AltiumPcbViaStructureFeature,
    )


_MIL_TO_MM = 0.0254
_VIA_SUBRECORD_DEFAULT_LENGTH = 321
# SubRecord 1 bytes through the via mode (offset 74).
_VIA_CORE_BLOCK_END = 75
# Altium reads the dynamic suffix (stack table and later blocks) only from a
# via whose SubRecord 1 is longer than this (the Vias6 record notes,
# "Admitted Native Layout And Framing").
_VIA_DYNAMIC_SUFFIX_AFTER = 254
# The zero-filled fixed prefix every via is read over.
_VIA_PREFIX_LENGTH = 246
# One stack-table row: a u32 saved V7 layer, an i32 size and a state byte; the
# rows Altium saves for a via with a removed land (one base-alias row for
# SIMPLE vias; base alias = middle, Bottom = bottom, Top = top for LOCAL_STACK).
_VIA_STACK_ROW_LENGTH = 9
_VIA_STACK_ROW_BASE_ALIAS = 0x01800004
_VIA_STACK_ROW_TOP_LAYER = 0x01000001
_VIA_STACK_ROW_BOTTOM_LAYER = 0x0100FFFF
_VIA_LOCAL_STACK_ROW_LAYERS = (
    _VIA_STACK_ROW_BASE_ALIAS,
    _VIA_STACK_ROW_BOTTOM_LAYER,
    _VIA_STACK_ROW_TOP_LAYER,
)


def _removed_land_copper_indexes(layers: Sequence[PcbLayerLike]) -> list[int]:
    """
    Each layer's legacy copper index (Top 0, Mid-Layer 1 to 30, Bottom 31), the byte a
    via saves its removed land in; `ValueError` for a layer that is no legacy copper
    layer.
    """
    indexes = []
    for layer in layers:
        legacy = coerce_pcb_layer_ref(layer).legacy_layer_id
        if legacy is None or not int(PcbLayer.TOP) <= legacy <= int(PcbLayer.BOTTOM):
            raise ValueError(
                f"a via removes a land only on a legacy copper layer, not {layer!r}"
            )
        indexes.append(legacy - int(PcbLayer.TOP))
    return indexes


# The separate-expansions flag: Altium's reader takes the bottom solder-mask
# expansion from the bytes after this one only while it is nonzero (the Vias6
# record notes, "Solder-Mask Expansions").
_VIA_SEPARATE_MASK_EXPANSIONS_OFFSET = 241
_VIA_BOTTOM_MASK_EXPANSION_OFFSET = 242
_STACKCR_PCT_REL_OFFSETS = (0, 3, 6, 9, 12, 15, 18, 21)
_STACKCR_USE_PERCENT_REL_OFFSETS = (1, 4, 7, 10, 16, 19)
_STACKCR_SIZE_REL_OFFSETS = (2, 5, 8, 11, 14, 17, 20)
_PROPAGATION_DELAY_REL_OFFSET = 17
# The final block's last byte, after the drill pair and the delay: the
# flag the via reader reads to choose the tenting form.
_TENTING_FORM_REL_OFFSET = 21
_PICOSECONDS_PER_SECOND = 1_000_000_000_000.0
_SECONDS_PER_PICOSECOND = 1.0 / _PICOSECONDS_PER_SECOND
_AD25_PROPAGATION_DELAY_TAIL_DEFAULTS = {
    5: 0x1E,
    9: 0x09,
    21: 0x01,
}
# Thermal relief profiles: a uint32 count at tail +1, its uint32 stride at
# +5, then the entries from +9, which move the final block (tail +9 onward:
# length 9, drill pair, propagation delay, trailing byte) past them.
_VIA_THERMAL_PROFILE_STRIDE = 30
_VIA_FINAL_BLOCK_REL_OFFSETS = frozenset({9, 17, 21})

log = logging.getLogger(__name__)


def _resolve_via_span_endpoint_ref(
    layer_id: int,
    *,
    registry: "PcbLayerRegistry | None",
    field_name: str,
) -> PcbLayerRef:
    ref = registry.ref_for_legacy_layer(layer_id) if registry is not None else None
    if ref is None:
        ref = PcbLayerRef.from_legacy(layer_id)
    # A via may end on an internal plane (owner #60).
    if ref.family not in VIA_SPAN_ENDPOINT_FAMILIES:
        raise PcbLayerResolutionError(
            f"Via {field_name} must be a signal layer or internal plane"
        )
    return ref


def _write_u8(
    content: bytearray,
    offset: int,
    value: int,
    *,
    u8: Callable[[int], int],
) -> None:
    if 0 <= offset < len(content):
        content[offset] = u8(value)


def _write_i32(content: bytearray, offset: int, value: int) -> None:
    if 0 <= offset and offset + 4 <= len(content):
        struct.pack_into("<i", content, offset, int(value))


def _write_f32(content: bytearray, offset: int, value: float) -> None:
    if 0 <= offset and offset + 4 <= len(content):
        struct.pack_into("<f", content, offset, float(value))


def _write_bytes(content: bytearray, offset: int, value: bytes) -> None:
    if offset >= len(content):
        return
    raw = bytes(value or b"")
    end = min(len(content), offset + len(raw))
    if end > offset:
        content[offset:end] = raw[: end - offset]


class AltiumPcbVia(PcbGraphicalObject):
    """
    PCB via primitive record.

    Represents a via (through-hole or blind/buried) on PCB.

    Attributes:
        x: X position (internal units, 10k/mil)
        y: Y position (internal units)
        diameter: Via pad diameter (internal units)
        hole_size: Drill hole diameter (internal units)
        layer_start: Start layer (1=TOP, 32=BOTTOM)
        layer_end: End layer
        net_index: Links to net (uint16, PCB_UNLINKED_INDEX when unlinked)

        # Linkage
        polygon_index: Polygon pour linkage (uint16, PCB_UNLINKED_INDEX when unlinked)
        component_index: Component linkage (uint16, None=free primitive) [from PcbPrimitive]

        # Plane connection
        plane_connect_style: Plane connection style (0=NoConnect, 1=Relief, 2=Direct)

        # Flags
        is_locked: Via cannot be moved
        is_tent_top: Apply soldermask tent on top
        is_tent_bottom: Apply soldermask tent on bottom
        is_test_fab_top: Test/fabrication point on top
        is_test_fab_bottom: Test/fabrication point on bottom
        is_keepout: Via is marked as keepout
        is_assy_testpoint_top: Assembly testpoint on top
        is_assy_testpoint_bottom: Assembly testpoint on bottom
        is_selected: Via selected-state flag
        is_polygon_outline: Via polygon-outline flag

        # Thermal relief (if present)
        thermal_relief_airgap: Thermal relief air gap width
        thermal_relief_conductorcount: Number of thermal relief conductors
        thermal_relief_conductorwidth: Width of thermal relief conductors

        # Soldermask
        soldermask_expansion_front: Soldermask expansion on front
        soldermask_expansion_back: Soldermask expansion on back
        solder_mask_expansion_mode: Mask expansion mode (0=NoMask, 1=Rule, 2=Manual)
        paste_mask_expansion_mode: Mask expansion mode (0=NoMask, 1=Rule, 2=Manual)
        soldermask_expansion_manual: Derived bool (True when mode==Manual)
        uses_separate_mask_expansions: The bottom solder-mask expansion is
            stored apart from the top one (otherwise it equals the top one)
        soldermask_expansion_from_hole_edge: Expansion measured from hole edge flag

        # Power plane fields
        power_plane_relief_expansion: Plane thermal relief expansion (IU)
        power_plane_clearance: Plane clearance distance (IU)
        paste_mask_expansion: Paste mask expansion (IU, always 0 for VIAs)

        # Advanced
        via_mode: Via stack mode (SIMPLE, LOCAL_STACK, EXTERNAL_STACK)
        diameter_by_layer: Diameter for each layer (32 layers)
        external_stack_entries: EXTERNAL stack table entries
            (layer_id, size_on_layer, entry_state_raw)
            NOTE: AD25 normalizes entry_state_raw like a signed boolean on save:
              1..127 -> 1, 0/128..255 -> 0.
        external_stack_marker: AD25 canonical marker dword after EXTERNAL table entries
            (observed `0x0000002A` on native save).
        unique_id_bytes: 16-byte per-via identity blob in tail zone
        tail_signature_bytes: 16-byte blob between unique_id_bytes and tolerances
        union_index: Union grouping index byte
        drill_layer_pair_type: Drill pair type enum byte
        hole_positive_tolerance: Upper drill-hole tolerance in internal units,
            or 0x7fffffff when unset/N/A.
        hole_negative_tolerance: Lower drill-hole tolerance magnitude in
            internal units, or 0x7fffffff when unset/N/A.
        pos_tolerance: Alias for hole_positive_tolerance.
        neg_tolerance: Alias for hole_negative_tolerance.
        stackcr_pct_tokens: Raw StackCR percent lane bytes from VIA tail zone.
            Maps to Altium's per-layer stack corner radius percentage.
        stackcr_use_percent_tokens: Raw StackCR use-percent lane bytes from VIA tail zone.
            A non-zero token selects the percentage on that layer.
            Note: tail byte `+13` is not included here; it is owned separately as
            `drill_layer_pair_type`.
        stackcr_size_tokens: Raw StackCR size lane bytes from VIA tail zone.
            Maps to Altium's per-layer stack corner radius size.
    """

    def __init__(self) -> None:
        super().__init__()
        self.diameter: int = 0  # Internal units
        self.hole_size: int = 0  # Internal units
        self.layer_start: int = 1  # TOP
        self.layer_end: int = 32  # BOTTOM

        # Flags
        self.is_locked: bool = False
        self.is_keepout: bool = False
        self.is_tent_top: bool = False
        self.is_tent_bottom: bool = False
        self.is_test_fab_top: bool = False
        self.is_test_fab_bottom: bool = False
        self.is_assy_testpoint_top: bool = False
        self.is_assy_testpoint_bottom: bool = False
        self.is_selected: bool = False
        self.is_polygon_outline: bool = False

        # Thermal relief
        self.thermal_relief_airgap: int = 0
        self.thermal_relief_conductorcount: int = 0
        self.thermal_relief_conductorwidth: int = 0

        # Soldermask / mask expansion modes (byte enum)
        # 0=eMaskExpansionMode_NoMask, 1=eMaskExpansionMode_Rule, 2=eMaskExpansionMode_Manual
        self.soldermask_expansion_front: int = 0
        self.soldermask_expansion_back: int = 0
        self.solder_mask_expansion_mode: int = 0  # Offset 66: mask expansion mode
        self.paste_mask_expansion_mode: int = 0  # Offset 59: mask expansion mode
        self._uses_separate_mask_expansions: bool = False
        self.soldermask_expansion_from_hole_edge: bool = False
        self._has_soldermask_expansion_front: bool = False
        self._has_soldermask_expansion_back: bool = False

        # Advanced
        self.via_mode: int = PcbViaMode.SIMPLE
        self.diameter_by_layer: list[int] = [0] * 32
        self.external_stack_entries: list[tuple[int, int, int]] = []
        self.external_stack_marker: int = 0x0000002A
        self.unique_id_bytes: bytes = b"\x00" * 16
        self.tail_signature_bytes: bytes = b"\x00" * 16
        self.is_pad_removed: list[bool] = [False] * 32
        self.union_index: int = 0
        self.drill_layer_pair_type: int = 0
        self._hole_positive_tolerance: int = PCB_HOLE_TOLERANCE_UNSET
        self._hole_negative_tolerance: int = PCB_HOLE_TOLERANCE_UNSET
        self.backdrill_params: dict[str, object] = {}
        self.counterhole_params: dict[str, object] = {}
        self.ipc4761_via_type: PcbIpc4761ViaType | int = PcbIpc4761ViaType.NONE
        self.via_structure: "AltiumPcbViaStructure | None" = None
        self.via_structure_index: int | None = None
        self._subrecord_length: int = _VIA_SUBRECORD_DEFAULT_LENGTH
        self._raw_subrecord1_content: bytes | None = None
        self._tail_layout_shift: int = 0
        self._soldermask_from_hole_edge_offset: int = 258
        self._unique_id_offset: int = 259
        self._tail_signature_offset: int = 275
        self._pos_tolerance_offset: int = 291
        self._neg_tolerance_offset: int = 295
        self._tail_start_offset: int = 299
        self._drill_layer_pair_type_offset: int = 312
        self._thermal_table_length: int = 0
        self._external_stack_entry_count: int = 0
        self._external_stack_entry_stride: int = 0

        # Offsets 5-6: Polygon pour linkage (uint16, PCB_UNLINKED_INDEX when unlinked; VIAs never in polygon)
        self.polygon_index: int = PCB_UNLINKED_INDEX
        # Offsets 9-12: Always 0xFFFFFFFF for VIAs (unused association slots)
        self._reserved_9_12: bytes = b"\xff" * 4
        # Offset 31: Plane connection style enum
        # 0=ePlaneNoConnect, 1=ePlaneReliefConnect, 2=ePlaneDirectConnect
        self.plane_connect_style: int = 0
        # Offset 37: Confirmed padding (always 0 in corpus)
        self._padding_37: int = 0x00
        # Offsets 42-45: Power plane relief expansion (int32, IU)
        self.power_plane_relief_expansion: int = 0
        # Offsets 46-49: Power plane clearance (int32, IU)
        self.power_plane_clearance: int = 0
        # Offsets 50-53: Paste mask expansion (int32, always 0 for VIAs)
        self.paste_mask_expansion: int = 0

        # Preserved raw flag bytes for round-trip fidelity
        self._raw_flags1: int = 0x00
        self._raw_flags2: int = 0x00

        # Offset 58: Internal plane connection bitmask (low byte of InternalPlanes)
        # Each bit = one internal plane layer. Corpus: 0=no planes, 0xF9/0xCF/0xFF = various.
        self.cache_planes: int = 0x00
        # Offsets 60-64, 67-68: cache validity bytes (0=Invalid, 1=Valid, 2=Manual)
        # These indicate whether each cached property is from rules or manually overridden.
        self.cache_valid_60: int = 0  # Solder/paste validity (0/1 split ~60/40)
        self.cache_valid_61: int = 0  # Almost always Valid(1)
        self.cache_valid_62: int = 0  # Almost always Valid(1)
        self.cache_valid_63: int = 0  # Almost always Valid(1)
        self.cache_valid_64: int = 0  # Almost always Valid(1)
        self._padding_65: int = 0x00  # Offset 65: always 0
        self.cache_valid_67: int = 0  # Almost always Valid(1)
        self.cache_valid_68: int = 0  # Cache validity (0/1 split ~60/40)
        self._padding_69: int = 0x00  # Offset 69: always 0
        self._raw_union_index_byte: int = 0x00
        # Offset 71: cache validity byte (0=Invalid, 1=Valid, 2=Manual)
        self.cache_valid_71: int = 0
        # Offset 72: Cache flags byte (0 or 0x10 in corpus)
        self.cache_flags_72: int = 0
        self._padding_73: int = 0x00  # Offset 73: high byte of native UnionIndex
        # Offsets 203-206: Invariant across entire corpus [0x0F, 0x00, 0x03, 0x01]
        self._invariant_203_206: bytes = bytes([0x0F, 0x00, 0x03, 0x01])
        self._raw_assy_testpoint_top_byte: int = 0x00
        self._raw_assy_testpoint_bottom_byte: int = 0x00
        self._raw_separate_mask_expansions_byte: int = 0x00
        # The bottom solder-mask expansion bytes as stored (None for an
        # authored via); written back while the flag is off.
        self._stored_bottom_mask_expansion: int | None = None
        self._raw_soldermask_from_hole_edge_byte: int = 0x00
        self._raw_drill_layer_pair_type_byte: int = 0x00
        # The final block's last byte; an authored via is written with 1.
        self._raw_tenting_form_byte: int = 0x01
        self._tenting_form_dirty: bool = False
        self._reserved_246_pre_tolerance: bytes = b"\x00" * 45
        self._tail_299_plus: bytes = b""
        self.stackcr_pct_tokens: list[int] = [0] * len(_STACKCR_PCT_REL_OFFSETS)
        self.stackcr_use_percent_tokens: list[int] = [0] * len(
            _STACKCR_USE_PERCENT_REL_OFFSETS
        )
        self.stackcr_size_tokens: list[int] = [0] * len(_STACKCR_SIZE_REL_OFFSETS)
        self._propagation_delay_ps: float = 0.0
        self._propagation_delay_dirty: bool = False

    @staticmethod
    def _decode_external_stack_entries(
        payload: bytes,
        count: int,
        stride: int,
    ) -> list[tuple[int, int, int]]:
        """
        Decode EXTERNAL stack entries as (layer_id, size_on_layer, entry_state_raw).
        """
        count_int = int(count)
        stride_int = int(stride)
        if count_int <= 0:
            return []
        if stride_int < 9:
            return []

        entries: list[tuple[int, int, int]] = []
        entry_start = 254
        for idx in range(count_int):
            off = entry_start + idx * stride_int
            if off + 9 > len(payload):
                break
            layer_id = int(struct.unpack("<I", payload[off : off + 4])[0])
            size_on_layer = int(struct.unpack("<i", payload[off + 4 : off + 8])[0])
            entry_state_raw = int(payload[off + 8])
            entries.append((layer_id, size_on_layer, entry_state_raw))
        return entries

    def set_uniform_diameter_mils(self, diameter_mils: float) -> None:
        """Set SIMPLE Via core and inline diameters together, in mils.

        Requires a complete prefix through hole tolerances, a canonical removed
        map, an empty canonical external table and legacy copper endpoints.
        Slots outside the existing span become zero.
        Diameter must cover the existing nonnegative nominal hole.
        Other stack modes/layouts reject without mutation. Drill, span, removed
        lands and protection structures are unchanged; this does not run DRC.
        """
        units = float(diameter_mils) * 10000.0
        if not math.isfinite(units) or units < 0:
            raise ValueError("Via diameter must be finite and nonnegative")
        diameter = int(round(units))
        if diameter > 0x7FFFFFFF:
            raise ValueError("Via diameter exceeds signed 32-bit storage")
        if self.hole_size < 0 or diameter < self.hole_size:
            raise ValueError("Via diameter must cover a nonnegative nominal hole")
        self._validate_uniform_diameter_stack()
        start, end = self.layer_start, self.layer_end
        if not 1 <= start <= 32 or not 1 <= end <= 32:
            raise ValueError("Uniform Via diameter requires legacy copper endpoints")
        lower, upper = min(start, end), max(start, end)
        diameters = [
            diameter if lower <= layer <= upper else 0 for layer in range(1, 33)
        ]
        self.diameter, self.diameter_by_layer = diameter, diameters

    def _validate_uniform_diameter_stack(self) -> None:
        self._validate_uniform_diameter_source()
        if self.via_mode != PcbViaMode.SIMPLE:
            raise ValueError("Uniform Via diameter requires SIMPLE stack mode")
        if len(self.diameter_by_layer) != 32:
            raise ValueError("Uniform Via diameter requires complete stack tables")
        if self.external_stack_entries or self._external_stack_entry_count != 0:
            raise ValueError("Uniform Via diameter does not support external entries")
        if (
            not 0 <= self._external_stack_entry_stride <= 64
            or self.external_stack_marker != 42
        ):
            raise ValueError(
                "Uniform Via diameter requires a canonical empty external table"
            )

    def _validate_uniform_diameter_source(self) -> None:
        # Partial footers and noncanonical booleans can normalize on serialization.
        if self._subrecord_length < 299:
            raise ValueError("Uniform Via diameter requires a complete stack prefix")
        if self._raw_binary is not None and any(
            value not in (0, 1) for value in self._raw_binary[5 + 209 : 5 + 241]
        ):
            raise ValueError("Uniform Via diameter requires a canonical removed map")

    @property
    def uses_separate_mask_expansions(self) -> bool:
        """
        Whether the bottom solder-mask expansion is stored apart from the top.

        Altium's separate-expansions flag, saved in Vias6 payload byte 241
        (the Vias6 record notes, "Solder-Mask Expansions"). While it is False
        the via has one expansion, and
        ``soldermask_expansion_back`` reads as ``soldermask_expansion_front``.
        It is True whenever the two expansions differ, so the writer keeps the
        saved flag consistent with them, as Altium does. Setting it False
        makes the bottom expansion follow the top one.
        """
        return self._uses_separate_mask_expansions or (
            self.soldermask_expansion_front != self.soldermask_expansion_back
        )

    @uses_separate_mask_expansions.setter
    def uses_separate_mask_expansions(self, value: bool) -> None:
        self._uses_separate_mask_expansions = bool(value)
        if not value:
            self.soldermask_expansion_back = self.soldermask_expansion_front

    @property
    def soldermask_expansion_linked(self) -> bool:
        """
        Deprecated inverse of ``uses_separate_mask_expansions``.

        True while the bottom solder-mask expansion follows the top one.
        """
        return not self.uses_separate_mask_expansions

    @soldermask_expansion_linked.setter
    def soldermask_expansion_linked(self, value: bool) -> None:
        self.uses_separate_mask_expansions = not bool(value)

    @property
    def stackcr_use_percent_flags(self) -> tuple[bool, ...]:
        """
        Return StackCR use-percent lane booleans derived from raw lane tokens.
        """
        return tuple(bool(int(v)) for v in self.stackcr_use_percent_tokens)  # type: ignore[return-value]

    @property
    def thermal_profiles(self) -> list[PcbPadThermalProfile] | None:
        """
        The via's saved thermal relief profiles, in the pad entry form
        (``PcbPadThermalProfile``). Altium saves a simple via's single profile
        on layer ``0`` and an external-stack via's on its layers (``74``). Empty when
        the tail saves none; ``None``
        when its stride is not the 30-byte form these fields are read from.
        """
        tail = self._tail_299_plus
        length = self._thermal_table_length
        if (
            length
            and struct.unpack_from("<I", tail, 5)[0] != _VIA_THERMAL_PROFILE_STRIDE
        ):
            return None
        return [
            decode_pcb_thermal_profile(tail[at : at + _VIA_THERMAL_PROFILE_STRIDE])
            for at in range(9, 9 + length, _VIA_THERMAL_PROFILE_STRIDE)
        ]

    def set_thermal_profile(self, profile: PcbPadThermalProfile | None) -> None:
        """
        Save one thermal relief profile in the via tail, or clear it.

        A via's single saved profile uses legacy layer 0 (`NoLayer`) and moves
        the final block past its 30-byte entry, matching Altium and Rust.
        """
        old_thermal = int(self._thermal_table_length)
        existing_tail = bytes(self._tail_299_plus)
        final_start = 9 + old_thermal
        if len(existing_tail) >= final_start + 13:
            final_block = existing_tail[final_start : final_start + 13]
        else:
            final_block = b"\x09" + b"\x00" * 11 + b"\x01"
        if profile is None:
            new_entries = b""
            count = 0
        else:
            new_entries = encode_pcb_thermal_profile(profile, layer=0)
            count = 1
        header = b"\x00" + struct.pack("<II", count, _VIA_THERMAL_PROFILE_STRIDE)
        self._tail_299_plus = header + new_entries + final_block
        self.stackcr_pct_tokens = self._extract_tail_tokens(
            self._tail_299_plus, _STACKCR_PCT_REL_OFFSETS
        )
        self.stackcr_use_percent_tokens = self._extract_tail_tokens(
            self._tail_299_plus, _STACKCR_USE_PERCENT_REL_OFFSETS
        )
        self.stackcr_size_tokens = self._extract_tail_tokens(
            self._tail_299_plus, _STACKCR_SIZE_REL_OFFSETS
        )
        self._thermal_table_length = len(new_entries)
        base_len = (
            int(self._subrecord_length or _VIA_SUBRECORD_DEFAULT_LENGTH) - old_thermal
        )
        self._subrecord_length = base_len + len(new_entries)
        self._raw_subrecord1_content = None
        self._raw_binary = None
        self._raw_binary_signature = None

    @staticmethod
    def _thermal_table_length_at(
        payload: bytes, subrecord_length: int, tail_start: int, drill_offset: int
    ) -> int:
        """Length of the thermal entries before the final block, else 0."""
        at = int(tail_start) + 1
        if at + 8 > int(subrecord_length):
            return 0
        count, stride = struct.unpack_from("<II", payload, at)
        # Altium's reader takes count * stride bytes whatever the stride (the
        # Vias6 record notes, "Thermal Relief Profiles And The Final Block").
        if stride <= 0 or count <= 0:
            return 0
        length = int(count) * int(stride)
        if int(drill_offset) + length >= int(subrecord_length):
            return 0
        return length

    @property
    def propagation_delay_ps(self) -> float:
        """
        Via propagation delay in picoseconds.

        Altium serializes this field as a 32-bit float in seconds in the VIA
        payload tail; the public OOP model intentionally exposes picoseconds to
        match the Via dialog.
        """
        return float(self._propagation_delay_ps)

    @propagation_delay_ps.setter
    def propagation_delay_ps(self, value: float) -> None:
        value_float = float(value)
        if not math.isfinite(value_float):
            raise ValueError("Via propagation delay must be finite")
        self._propagation_delay_ps = value_float
        self._propagation_delay_dirty = True

    @property
    def propagation_delay(self) -> float:
        """Alias for `propagation_delay_ps`."""
        return self.propagation_delay_ps

    @propagation_delay.setter
    def propagation_delay(self, value: float) -> None:
        self.propagation_delay_ps = value

    def get_ipc4761_feature(
        self,
        feature_type: PcbViaStructureFeatureType | int,
    ) -> "AltiumPcbViaStructureFeature | None":
        """Return one IPC-4761 feature-table row attached to this via."""
        if self.via_structure is None:
            return None
        return self.via_structure.get_feature(feature_type)

    def set_ipc4761_feature(
        self,
        feature_type: PcbViaStructureFeatureType | int,
        *,
        side: PcbViaStructureFeatureSide | int | None = None,
        material: str | None = None,
    ) -> "AltiumPcbViaStructureFeature":
        """
        Update one IPC-4761 feature-table row for this via.

        The via must have a non-`NONE` `ipc4761_via_type`. If the parsed
        structure is missing, Altium's default rows for the selected type are
        created before applying the row update.
        """
        from .altium_pcb_via_structure import default_via_structure_for_type

        via_type = int(self.ipc4761_via_type)
        if via_type == int(PcbIpc4761ViaType.NONE):
            raise ValueError("IPC-4761 feature rows require a non-NONE via type")

        structure = self.via_structure
        if structure is None or int(structure.structure_type) != via_type:
            structure = default_via_structure_for_type(via_type)
        if structure is None:
            raise ValueError(f"Unsupported IPC-4761 via type: {via_type}")

        updated = structure.with_feature(
            feature_type,
            side=side,
            material=material,
        )
        self.via_structure = updated
        self.ipc4761_via_type = updated.ipc4761_via_type
        updated_feature = updated.get_feature(feature_type)
        if updated_feature is None:
            raise ValueError(f"Missing IPC-4761 feature row: {int(feature_type)}")
        return updated_feature

    def set_ipc4761_feature_side(
        self,
        feature_type: PcbViaStructureFeatureType | int,
        side: PcbViaStructureFeatureSide | int,
    ) -> "AltiumPcbViaStructureFeature":
        """Update the side column for one IPC-4761 feature-table row."""
        return self.set_ipc4761_feature(feature_type, side=side)

    def set_ipc4761_feature_material(
        self,
        feature_type: PcbViaStructureFeatureType | int,
        material: str,
    ) -> "AltiumPcbViaStructureFeature":
        """Update the material column for one IPC-4761 feature-table row."""
        return self.set_ipc4761_feature(feature_type, material=material)

    def start_layer_ref(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> PcbLayerRef:
        """Return the V7-aware signal-layer ref for the via span start."""

        return _resolve_via_span_endpoint_ref(
            self.layer_start,
            registry=registry,
            field_name="layer_start",
        )

    def end_layer_ref(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> PcbLayerRef:
        """Return the V7-aware signal-layer ref for the via span end."""

        return _resolve_via_span_endpoint_ref(
            self.layer_end,
            registry=registry,
            field_name="layer_end",
        )

    def layer_span_refs(
        self,
        registry: "PcbLayerRegistry | None" = None,
    ) -> tuple[PcbLayerRef, PcbLayerRef]:
        """Return `(start_ref, end_ref)` for the via signal-layer span."""

        return (
            self.start_layer_ref(registry=registry),
            self.end_layer_ref(registry=registry),
        )

    # -- Reserved-field properties for audit and analysis scripts --

    @property
    def _reserved_0(self) -> int:
        """
        Serialized view over the layer byte at offset 0.
        """
        return int(self.layer)

    @_reserved_0.setter
    def _reserved_0(self, value: int) -> None:
        self.layer = int(value)

    @property
    def _reserved_5_12(self) -> bytes:
        """
        Rebuild bytes 5..12 from promoted fields.
        """
        comp_idx = (
            PCB_UNLINKED_INDEX
            if self.component_index is None
            else min(0xFFFF, int(self.component_index))
        )
        return (
            struct.pack("<H", min(0xFFFF, int(self.polygon_index)))
            + struct.pack("<H", comp_idx)
            + self._fit_bytes(self._reserved_9_12, 4)
        )

    @_reserved_5_12.setter
    def _reserved_5_12(self, value: bytes) -> None:
        raw = bytes(value or b"\xff" * 8)
        if len(raw) >= 2:
            self.polygon_index = struct.unpack("<H", raw[0:2])[0]
        if len(raw) >= 4:
            comp_raw = struct.unpack("<H", raw[2:4])[0]
            self.component_index = (
                None if comp_raw == PCB_UNLINKED_INDEX else int(comp_raw)
            )
        if len(raw) >= 8:
            self._reserved_9_12 = bytes(raw[4:8])

    @property
    def _reserved_31(self) -> int:
        """
        Serialized view over plane_connect_style at offset 31.
        """
        return int(self.plane_connect_style)

    @_reserved_31.setter
    def _reserved_31(self, value: int) -> None:
        self.plane_connect_style = int(value)

    @property
    def _reserved_37(self) -> int:
        """
        Serialized view over the padding byte at offset 37.
        """
        return int(self._padding_37)

    @_reserved_37.setter
    def _reserved_37(self, value: int) -> None:
        self._padding_37 = int(value)

    @property
    def _reserved_42_53(self) -> bytes:
        """
        Rebuild bytes 42..53 from promoted fields.
        """
        return (
            struct.pack("<i", int(self.power_plane_relief_expansion))
            + struct.pack("<i", int(self.power_plane_clearance))
            + struct.pack("<i", int(self.paste_mask_expansion))
        )

    @_reserved_42_53.setter
    def _reserved_42_53(self, value: bytes) -> None:
        raw = bytes(value or b"\x00" * 12)
        if len(raw) >= 4:
            self.power_plane_relief_expansion = struct.unpack("<i", raw[0:4])[0]
        if len(raw) >= 8:
            self.power_plane_clearance = struct.unpack("<i", raw[4:8])[0]
        if len(raw) >= 12:
            self.paste_mask_expansion = struct.unpack("<i", raw[8:12])[0]

    @property
    def _reserved_58_65(self) -> bytes:
        """
        Rebuild bytes 58..65 from promoted fields.
        """
        return bytes(
            [
                self._u8(self.cache_planes),
                self._u8(self.paste_mask_expansion_mode),
                self._u8(self.cache_valid_60),
                self._u8(self.cache_valid_61),
                self._u8(self.cache_valid_62),
                self._u8(self.cache_valid_63),
                self._u8(self.cache_valid_64),
                self._u8(self._padding_65),
            ]
        )

    @_reserved_58_65.setter
    def _reserved_58_65(self, value: bytes) -> None:
        raw = bytes(value or b"\x00" * 8)
        if len(raw) >= 1:
            self.cache_planes = int(raw[0])
        if len(raw) >= 2:
            self.paste_mask_expansion_mode = int(raw[1])
        if len(raw) >= 3:
            self.cache_valid_60 = int(raw[2])
        if len(raw) >= 4:
            self.cache_valid_61 = int(raw[3])
        if len(raw) >= 5:
            self.cache_valid_62 = int(raw[4])
        if len(raw) >= 6:
            self.cache_valid_63 = int(raw[5])
        if len(raw) >= 7:
            self.cache_valid_64 = int(raw[6])
        if len(raw) >= 8:
            self._padding_65 = int(raw[7])

    @property
    def _raw_soldermask_manual_byte(self) -> int:
        """
        Serialized view over solder_mask_expansion_mode at offset 66.
        """
        return int(self.solder_mask_expansion_mode)

    @_raw_soldermask_manual_byte.setter
    def _raw_soldermask_manual_byte(self, value: int) -> None:
        self.solder_mask_expansion_mode = int(value)

    @property
    def soldermask_expansion_manual(self) -> bool:
        """
        Derived: True when solder_mask_expansion_mode == 2 (Manual).
        """
        return int(self.solder_mask_expansion_mode) == 2

    @soldermask_expansion_manual.setter
    def soldermask_expansion_manual(self, value: bool) -> None:
        if value:
            self.solder_mask_expansion_mode = 2  # eMaskExpansionMode_Manual
        elif int(self.solder_mask_expansion_mode) == 2:
            self.solder_mask_expansion_mode = 1  # Fall back to Rule

    @property
    def _reserved_67_69(self) -> bytes:
        """
        Rebuild bytes 67..69 from promoted fields.
        """
        return bytes(
            [
                self._u8(self.cache_valid_67),
                self._u8(self.cache_valid_68),
                self._u8(self._padding_69),
            ]
        )

    @_reserved_67_69.setter
    def _reserved_67_69(self, value: bytes) -> None:
        raw = bytes(value or b"\x00" * 3)
        if len(raw) >= 1:
            self.cache_valid_67 = int(raw[0])
        if len(raw) >= 2:
            self.cache_valid_68 = int(raw[1])
        if len(raw) >= 3:
            self._padding_69 = int(raw[2])

    @property
    def _reserved_71_73(self) -> bytes:
        """
        Rebuild bytes 71..73 from promoted fields.
        """
        return bytes(
            [
                self._u8(self.cache_valid_71),
                self._u8(self.cache_flags_72),
                self._u8(self._padding_73),
            ]
        )

    @_reserved_71_73.setter
    def _reserved_71_73(self, value: bytes) -> None:
        raw = bytes(value or b"\x00" * 3)
        if len(raw) >= 1:
            self.cache_valid_71 = int(raw[0])
        if len(raw) >= 2:
            self.cache_flags_72 = int(raw[1])
        if len(raw) >= 3:
            self._padding_73 = int(raw[2])

    @property
    def _reserved_203_206(self) -> bytes:
        """
        Alias over _invariant_203_206.
        """
        return bytes(self._invariant_203_206 or bytes([0x0F, 0x00, 0x03, 0x01]))

    @_reserved_203_206.setter
    def _reserved_203_206(self, value: bytes) -> None:
        self._invariant_203_206 = bytes(value or bytes([0x0F, 0x00, 0x03, 0x01]))

    @staticmethod
    def _extract_tail_tokens(
        tail_bytes: bytes, rel_offsets: tuple[int, ...]
    ) -> list[int]:
        """
        Extract u8 tokens from tail-relative offsets, defaulting to 0 when absent.
        """
        values: list[int] = [0] * len(rel_offsets)
        raw = bytes(tail_bytes or b"")
        for idx, rel in enumerate(rel_offsets):
            rel_int = int(rel)
            if 0 <= rel_int < len(raw):
                values[idx] = int(raw[rel_int])
        return values

    @property
    def record_type(self) -> PcbRecordType:
        """
        Return the PCB via record discriminator.
        """
        return PcbRecordType.VIA

    @property
    def native_union_index(self) -> int:
        """
        The complete native `UnionIndex` dword at payload +70..+73.

        Altium stores a union id there in full: a via-stitching or
        via-shielding child holds its SmartUnion id (0x100002, 0x200002, ...).
        `union_index` remains the low-byte compatibility view.
        """
        return (
            int(self._raw_union_index_byte)
            | (int(self.cache_valid_71) << 8)
            | (int(self.cache_flags_72) << 16)
            | (int(self._padding_73) << 24)
        )

    @native_union_index.setter
    def native_union_index(self, value: int) -> None:
        packed = int(value) & 0xFFFFFFFF
        self._raw_union_index_byte = packed & 0xFF
        self.union_index = packed & 0xFF
        self.cache_valid_71 = (packed >> 8) & 0xFF
        self.cache_flags_72 = (packed >> 16) & 0xFF
        self._padding_73 = (packed >> 24) & 0xFF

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

    @property
    def pos_tolerance(self) -> int:
        """
        Alias for `hole_positive_tolerance`.
        """
        return self.hole_positive_tolerance

    @pos_tolerance.setter
    def pos_tolerance(self, value: int) -> None:
        self.hole_positive_tolerance = value

    @property
    def neg_tolerance(self) -> int:
        """
        Alias for `hole_negative_tolerance`.
        """
        return self.hole_negative_tolerance

    @neg_tolerance.setter
    def neg_tolerance(self, value: int) -> None:
        self.hole_negative_tolerance = value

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

    @property
    def diameter_mils(self) -> float:
        """
        Via diameter in mils.
        """
        return self.diameter / 10000.0

    @property
    def hole_size_mils(self) -> float:
        """
        Hole size in mils.
        """
        return self.hole_size / 10000.0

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

    def parse_from_binary(self, data: bytes, offset: int = 0) -> int:
        """
        Parse VIA record from binary data.

        Args:
            data: Binary data containing the record
            offset: Starting offset in data (default 0)

        Returns:
            Number of bytes consumed

        Raises:
            ValueError: If data is invalid or too short
        """
        if len(data) < offset + 1:
            raise ValueError("Data too short for VIA record")

        cursor = offset

        # Verify type byte
        type_byte = data[cursor]
        if type_byte != PcbRecordType.VIA:
            raise ValueError(
                f"Invalid VIA type byte: 0x{type_byte:02X} "
                f"(expected 0x{int(PcbRecordType.VIA):02X})"
            )
        cursor += 1

        # SubRecord 1: Main geometry
        cursor += self._parse_subrecord1(data, cursor)

        self._raw_binary = data[offset:cursor]
        self._raw_binary_signature = self._state_signature()
        return cursor - offset

    def _parse_subrecord1(self, data: bytes, offset: int) -> int:
        """
        Parse SubRecord 1 (main geometry).
        """
        # A short SubRecord 1, or one cut by the stream end, is read from the
        # bytes present; Altium reads every field the record holds and zero for
        # the rest (for example, a 28-byte via loads, and a 60-byte via keeps
        # its thermal relief air gap and conductor width).
        present, subrecord_end, _ = read_pcb_subrecord(data, offset)
        subrecord_length = len(present)
        self._subrecord_length = int(subrecord_length)
        self._raw_subrecord1_content = bytes(present)
        payload = zero_filled(present, _VIA_CORE_BLOCK_END)

        self.layer = int(payload[0])  # Always 74 (MULTI_LAYER) for VIAs
        self._raw_flags1 = int(payload[1])
        self._raw_flags2 = int(payload[2])
        self.is_test_fab_top = (self._raw_flags1 & 0x80) != 0
        self.is_tent_bottom = (self._raw_flags1 & 0x40) != 0
        self.is_tent_top = (self._raw_flags1 & 0x20) != 0
        self.is_polygon_outline = (self._raw_flags1 & 0x02) != 0
        self.is_selected = (self._raw_flags1 & 0x01) != 0
        self.is_locked = (self._raw_flags1 & 0x04) == 0  # Note: inverted logic
        self.is_test_fab_bottom = (self._raw_flags2 & 0x01) != 0
        self.is_keepout = (self._raw_flags2 & 0x02) != 0
        self.net_index = struct.unpack("<H", payload[3:5])[0]
        self.polygon_index = struct.unpack("<H", payload[5:7])[0]
        comp_idx_raw = struct.unpack("<H", payload[7:9])[0]
        self.component_index = (
            None if comp_idx_raw == PCB_UNLINKED_INDEX else int(comp_idx_raw)
        )
        self._reserved_9_12 = bytes(payload[9:13])
        self.x = struct.unpack("<i", payload[13:17])[0]
        self.y = struct.unpack("<i", payload[17:21])[0]
        self.diameter = struct.unpack("<i", payload[21:25])[0]
        self.hole_size = struct.unpack("<i", payload[25:29])[0]
        # Altium gives a via whose layer-pair bytes are absent the pair 1..32.
        self.layer_start = int(payload[29]) if subrecord_length > 29 else 1
        self.layer_end = int(payload[30]) if subrecord_length > 30 else 32

        # Reset optional tails before conditionally populating.
        self._has_soldermask_expansion_front = False
        self._has_soldermask_expansion_back = False
        self.soldermask_expansion_from_hole_edge = False
        self.drill_layer_pair_type = 0
        self.union_index = 0
        self._tail_layout_shift = 0
        self._thermal_table_length = 0
        (
            self._soldermask_from_hole_edge_offset,
            self._pos_tolerance_offset,
            self._neg_tolerance_offset,
            self._tail_start_offset,
            self._drill_layer_pair_type_offset,
        ) = self._tail_layout_offsets(0)
        self._unique_id_offset = self._soldermask_from_hole_edge_offset + 1
        self._tail_signature_offset = self._unique_id_offset + 16
        self._invariant_203_206 = bytes([0x0F, 0x00, 0x03, 0x01])
        self._raw_assy_testpoint_top_byte = 0x00
        self._raw_assy_testpoint_bottom_byte = 0x00
        self._raw_separate_mask_expansions_byte = 0x00
        self._stored_bottom_mask_expansion = None
        self._raw_soldermask_from_hole_edge_byte = 0x00
        self._raw_drill_layer_pair_type_byte = 0x00
        self._raw_tenting_form_byte = 0x00
        self._tenting_form_dirty = False
        self._hole_positive_tolerance = PCB_HOLE_TOLERANCE_UNSET
        self._hole_negative_tolerance = PCB_HOLE_TOLERANCE_UNSET
        self.cache_planes = 0x00
        self.paste_mask_expansion_mode = 0
        self.cache_valid_60 = 0
        self.cache_valid_61 = 0
        self.cache_valid_62 = 0
        self.cache_valid_63 = 0
        self.cache_valid_64 = 0
        self._padding_65 = 0x00
        self.cache_valid_67 = 0
        self.cache_valid_68 = 0
        self._padding_69 = 0x00
        self._raw_union_index_byte = 0x00
        self.cache_valid_71 = 0
        self.cache_flags_72 = 0
        self._padding_73 = 0x00
        self._reserved_246_pre_tolerance = b"\x00" * 45
        self.plane_connect_style = 0
        self._padding_37 = 0x00
        self.power_plane_relief_expansion = 0
        self.power_plane_clearance = 0
        self.paste_mask_expansion = 0
        self.solder_mask_expansion_mode = 0
        self._tail_299_plus = b""
        self.stackcr_pct_tokens = [0] * len(_STACKCR_PCT_REL_OFFSETS)
        self.stackcr_use_percent_tokens = [0] * len(_STACKCR_USE_PERCENT_REL_OFFSETS)
        self.stackcr_size_tokens = [0] * len(_STACKCR_SIZE_REL_OFFSETS)
        self._propagation_delay_ps = 0.0
        self._propagation_delay_dirty = False
        self.unique_id_bytes = b"\x00" * 16
        self.tail_signature_bytes = b"\x00" * 16
        self._external_stack_entry_count = 0
        self._external_stack_entry_stride = 0
        self.external_stack_entries = []
        self.external_stack_marker = 0x0000002A

        if subrecord_length > 31:
            self.plane_connect_style = int(payload[31])
            self.thermal_relief_airgap = struct.unpack("<i", payload[32:36])[0]
            self.thermal_relief_conductorcount = int(payload[36])
            self._padding_37 = int(payload[37])
            self.thermal_relief_conductorwidth = struct.unpack("<i", payload[38:42])[0]
            self.power_plane_relief_expansion = struct.unpack("<i", payload[42:46])[0]
            self.power_plane_clearance = struct.unpack("<i", payload[46:50])[0]
            self.paste_mask_expansion = struct.unpack("<i", payload[50:54])[0]
            self.soldermask_expansion_front = struct.unpack("<i", payload[54:58])[0]
            self._has_soldermask_expansion_front = True
            # Offsets 58-65: cache planes, paste mask mode, cache validity bytes
            self.cache_planes = int(payload[58])
            self.paste_mask_expansion_mode = int(payload[59])
            self.cache_valid_60 = int(payload[60])
            self.cache_valid_61 = int(payload[61])
            self.cache_valid_62 = int(payload[62])
            self.cache_valid_63 = int(payload[63])
            self.cache_valid_64 = int(payload[64])
            self._padding_65 = int(payload[65])
            # Offset 66: mask expansion mode (0=NoMask, 1=Rule, 2=Manual)
            self.solder_mask_expansion_mode = int(payload[66])
            # Offsets 67-69: cache validity + padding
            self.cache_valid_67 = int(payload[67])
            self.cache_valid_68 = int(payload[68])
            self._padding_69 = int(payload[69])
            # Offset 70: union index
            self._raw_union_index_byte = int(payload[70])
            self.union_index = int(self._raw_union_index_byte)
            # Offsets 71-73: cache validity, flags, padding
            self.cache_valid_71 = int(payload[71])
            self.cache_flags_72 = int(payload[72])
            self._padding_73 = int(payload[73])
            self.via_mode = int(payload[74])
            for i in range(32):
                start = 75 + i * 4
                end = start + 4
                if end > subrecord_length:
                    break
                self.diameter_by_layer[i] = struct.unpack("<i", payload[start:end])[0]

        # Stack table at offset 246 is universal across ALL via modes.
        # SIMPLE vias may have count=0 (marker only) or count=1 (one entry + marker).
        # Altium reads it from any via longer than 254 bytes.
        if subrecord_length > _VIA_DYNAMIC_SUFFIX_AFTER:
            self._external_stack_entry_count = int(
                struct.unpack("<I", payload[246:250])[0]
            )
            self._external_stack_entry_stride = int(
                struct.unpack("<I", payload[250:254])[0]
            )
            self.external_stack_entries = self._decode_external_stack_entries(
                payload,
                self._external_stack_entry_count,
                self._external_stack_entry_stride,
            )
            marker_offset = 254 + (
                int(self._external_stack_entry_count)
                * int(self._external_stack_entry_stride)
            )
            if marker_offset + 4 <= subrecord_length:
                self.external_stack_marker = int(
                    struct.unpack("<I", payload[marker_offset : marker_offset + 4])[0]
                )

        self._tail_layout_shift = self._compute_tail_layout_shift(
            subrecord_length,
            self.via_mode,
            payload=payload,
        )
        (
            self._soldermask_from_hole_edge_offset,
            self._pos_tolerance_offset,
            self._neg_tolerance_offset,
            self._tail_start_offset,
            self._drill_layer_pair_type_offset,
        ) = self._tail_layout_offsets(self._tail_layout_shift)
        self._thermal_table_length = self._thermal_table_length_at(
            payload,
            subrecord_length,
            self._tail_start_offset,
            self._drill_layer_pair_type_offset,
        )
        self._drill_layer_pair_type_offset += self._thermal_table_length
        self._unique_id_offset = self._soldermask_from_hole_edge_offset + 1
        self._tail_signature_offset = self._unique_id_offset + 16

        # Altium zero-fills the 246-byte prefix and copies the declared bytes
        # over it (the Vias6 record notes, "Admitted Native Layout And
        # Framing"), so each prefix field reads from its own bytes whenever
        # they are present.
        prefix = zero_filled(present, _VIA_PREFIX_LENGTH)
        if subrecord_length > 206:
            self._invariant_203_206 = bytes(prefix[203:207])
        self._raw_assy_testpoint_top_byte = int(prefix[207])
        self._raw_assy_testpoint_bottom_byte = int(prefix[208])
        self.is_assy_testpoint_top = (self._raw_assy_testpoint_top_byte & 0x01) != 0
        self.is_assy_testpoint_bottom = (
            self._raw_assy_testpoint_bottom_byte & 0x01
        ) != 0
        for i in range(32):
            self.is_pad_removed[i] = prefix[209 + i] != 0
        # Altium sets UseSeparateExpansions from a nonzero byte 241 and takes
        # the bottom expansion from bytes 242..245 only while it is set, the
        # top expansion otherwise. A via that ends before
        # byte 241 therefore has one expansion for both sides, matching how
        # Altium Designer exports legacy 209-byte vias.
        separate_offset = _VIA_SEPARATE_MASK_EXPANSIONS_OFFSET
        self._raw_separate_mask_expansions_byte = int(prefix[separate_offset])
        self._uses_separate_mask_expansions = (
            self._raw_separate_mask_expansions_byte != 0
        )
        self._has_soldermask_expansion_back = subrecord_length >= _VIA_PREFIX_LENGTH
        bottom_offset = _VIA_BOTTOM_MASK_EXPANSION_OFFSET
        stored_bottom = struct.unpack("<i", prefix[bottom_offset : bottom_offset + 4])[
            0
        ]
        self._stored_bottom_mask_expansion = stored_bottom
        self.soldermask_expansion_back = (
            stored_bottom
            if self._uses_separate_mask_expansions
            else self.soldermask_expansion_front
        )

        if subrecord_length >= 246:
            mask_offset = self._soldermask_from_hole_edge_offset
            if 0 <= mask_offset < subrecord_length:
                self._raw_soldermask_from_hole_edge_byte = int(payload[mask_offset])
                self.soldermask_expansion_from_hole_edge = (
                    self._raw_soldermask_from_hole_edge_byte & 0x01
                ) != 0
            uid_offset = int(self._unique_id_offset)
            if 0 <= uid_offset and uid_offset + 16 <= subrecord_length:
                self.unique_id_bytes = bytes(payload[uid_offset : uid_offset + 16])
            sig_offset = int(self._tail_signature_offset)
            if 0 <= sig_offset and sig_offset + 16 <= subrecord_length:
                self.tail_signature_bytes = bytes(payload[sig_offset : sig_offset + 16])
            drill_offset = self._drill_layer_pair_type_offset
            if 0 <= drill_offset < subrecord_length:
                self._raw_drill_layer_pair_type_byte = int(payload[drill_offset])
                self.drill_layer_pair_type = int(self._raw_drill_layer_pair_type_byte)

        if subrecord_length >= self._tail_start_offset:
            pos_offset = self._pos_tolerance_offset
            neg_offset = self._neg_tolerance_offset
            if pos_offset > 246:
                self._reserved_246_pre_tolerance = bytes(payload[246:pos_offset])
            if pos_offset + 4 <= subrecord_length:
                self.pos_tolerance = struct.unpack(
                    "<i", payload[pos_offset : pos_offset + 4]
                )[0]
            if neg_offset + 4 <= subrecord_length:
                self.neg_tolerance = struct.unpack(
                    "<i", payload[neg_offset : neg_offset + 4]
                )[0]
            self._tail_299_plus = bytes(payload[self._tail_start_offset :])
            self.stackcr_pct_tokens = self._extract_tail_tokens(
                self._tail_299_plus,
                _STACKCR_PCT_REL_OFFSETS,
            )
            self.stackcr_use_percent_tokens = self._extract_tail_tokens(
                self._tail_299_plus,
                _STACKCR_USE_PERCENT_REL_OFFSETS,
            )
            self.stackcr_size_tokens = self._extract_tail_tokens(
                self._tail_299_plus,
                _STACKCR_SIZE_REL_OFFSETS,
            )
            propagation_delay_offset = (
                self._tail_start_offset
                + _PROPAGATION_DELAY_REL_OFFSET
                + self._thermal_table_length
            )
            if propagation_delay_offset + 4 <= subrecord_length:
                propagation_delay_seconds = float(
                    struct.unpack(
                        "<f",
                        payload[
                            propagation_delay_offset : propagation_delay_offset + 4
                        ],
                    )[0]
                )
                self._propagation_delay_ps = float(
                    propagation_delay_seconds * _PICOSECONDS_PER_SECOND
                )
                self._propagation_delay_dirty = False
            tenting_form_offset = (
                self._tail_start_offset
                + _TENTING_FORM_REL_OFFSET
                + self._thermal_table_length
            )
            if tenting_form_offset < subrecord_length:
                self._raw_tenting_form_byte = int(payload[tenting_form_offset])

        return subrecord_end - offset

    @property
    def tents_by_rule(self) -> bool:
        """Whether the via's tenting follows the mask rule rather than its
        own tent flags: the final block's last byte.

        Altium's reader zeroes it for a record that ends before it, so a via
        saved before the final block held it (209, 246 and 316-byte records)
        reads False and keeps its own tent flags. Altium Designer covers a
        Rule-mode via with its tent flags set where this byte is 0, and opens
        it where the byte is 1 and no rule applies. Altium's writer saves 1;
        setting False writes 0, which Altium reads as it reads a record without
        the byte. An authored via follows the rule.
        """
        return self._raw_tenting_form_byte != 0

    @tents_by_rule.setter
    def tents_by_rule(self, value: bool) -> None:
        self._raw_tenting_form_byte = 0x01 if value else 0x00
        self._tenting_form_dirty = True

    def _state_signature(self) -> tuple:
        """
        Return a stable signature of semantically known and preserved VIA fields.
        """
        return (
            int(self.x),
            int(self.y),
            int(self.diameter),
            int(self.hole_size),
            int(self.layer_start),
            int(self.layer_end),
            int(self.net_index) if self.net_index is not None else PCB_UNLINKED_INDEX,
            bool(self.is_locked),
            bool(self.is_tent_top),
            bool(self.is_tent_bottom),
            bool(self.is_test_fab_top),
            bool(self.is_test_fab_bottom),
            bool(self.is_keepout),
            bool(self.is_assy_testpoint_top),
            bool(self.is_assy_testpoint_bottom),
            bool(self.is_selected),
            bool(self.is_polygon_outline),
            int(self.thermal_relief_airgap),
            int(self.thermal_relief_conductorcount),
            int(self.thermal_relief_conductorwidth),
            int(self.soldermask_expansion_front),
            int(self.soldermask_expansion_back),
            int(self.solder_mask_expansion_mode),
            bool(self.uses_separate_mask_expansions),
            bool(self.soldermask_expansion_from_hole_edge),
            int(self.via_mode),
            tuple(int(v) for v in self.diameter_by_layer),
            tuple(bool(v) for v in self.is_pad_removed),
            int(self.union_index),
            int(self.drill_layer_pair_type),
            int(self.pos_tolerance),
            int(self.neg_tolerance),
            int(self._subrecord_length),
            int(self._tail_layout_shift),
            int(self._soldermask_from_hole_edge_offset),
            int(self._unique_id_offset),
            int(self._tail_signature_offset),
            int(self._pos_tolerance_offset),
            int(self._neg_tolerance_offset),
            int(self._tail_start_offset),
            int(self._drill_layer_pair_type_offset),
            int(self._external_stack_entry_count),
            int(self._external_stack_entry_stride),
            tuple(
                (int(a), int(b), int(c)) for (a, b, c) in self.external_stack_entries
            ),
            int(self.external_stack_marker),
            int(self.layer),
            int(self._raw_flags1),
            int(self._raw_flags2),
            int(self.polygon_index),
            self.component_index,
            bytes(self._reserved_9_12),
            int(self.plane_connect_style),
            int(self._padding_37),
            int(self.power_plane_relief_expansion),
            int(self.power_plane_clearance),
            int(self.paste_mask_expansion),
            int(self.cache_planes),
            int(self.paste_mask_expansion_mode),
            int(self.cache_valid_60),
            int(self.cache_valid_61),
            int(self.cache_valid_62),
            int(self.cache_valid_63),
            int(self.cache_valid_64),
            int(self._padding_65),
            int(self.cache_valid_67),
            int(self.cache_valid_68),
            int(self._padding_69),
            int(self._raw_union_index_byte),
            int(self.cache_valid_71),
            int(self.cache_flags_72),
            int(self._padding_73),
            bytes(self._invariant_203_206),
            int(self._raw_assy_testpoint_top_byte),
            int(self._raw_assy_testpoint_bottom_byte),
            int(self._raw_separate_mask_expansions_byte),
            int(self._raw_soldermask_from_hole_edge_byte),
            int(self._raw_drill_layer_pair_type_byte),
            int(self._raw_tenting_form_byte),
            bytes(self.unique_id_bytes),
            bytes(self.tail_signature_bytes),
            bytes(self._reserved_246_pre_tolerance),
            tuple(int(v) for v in self.stackcr_pct_tokens),
            tuple(int(v) for v in self.stackcr_use_percent_tokens),
            tuple(int(v) for v in self.stackcr_size_tokens),
            float(self._propagation_delay_ps)
            if bool(self._propagation_delay_dirty)
            else None,
            bool(self._propagation_delay_dirty),
            bytes(self._tail_299_plus),
        )

    @staticmethod
    def _u16_or_unlinked(value: int | None) -> int:
        """
        Encode optional uint16 index with PCB_UNLINKED_INDEX as the unlinked sentinel.
        """
        if value is None:
            return PCB_UNLINKED_INDEX
        value_int = int(value)
        if value_int < 0:
            return PCB_UNLINKED_INDEX
        return min(value_int, 0xFFFF)

    @staticmethod
    def _u8(value: int) -> int:
        """
        Clamp value to uint8.
        """
        return max(0, min(255, int(value)))

    @staticmethod
    def _fit_bytes(value: bytes, length: int) -> bytes:
        """
        Return bytes fitted to a fixed length (trim or right-pad with zeros).
        """
        raw = bytes(value or b"")
        if len(raw) < length:
            return raw + (b"\x00" * (length - len(raw)))
        return raw[:length]

    @staticmethod
    def _external_shift_from_table(count: int, stride: int) -> int:
        """
        Return the tail shift of a stack-entry table: its rows' total length.
        """
        count_int = int(count)
        stride_int = int(stride)
        # No count or stride ceiling: a shifted field past the payload end is
        # simply absent, so the table needs no fit check here.
        if count_int <= 0 or stride_int <= 0:
            return 0
        return count_int * stride_int

    @staticmethod
    def _compute_tail_layout_shift(
        subrecord_length: int,
        via_mode: int,
        *,
        payload: bytes | None = None,
    ) -> int:
        """
        Return tail layout shift for VIA records with per-layer stack entries.

        Altium reads the stack table at offset 246 (count, stride, rows) of
        every via longer than 254 bytes, in any via mode, and reads the
        following block straight after the rows whether or not the later
        blocks are present (the Vias6 record notes, "Admitted Native Layout
        And Framing"). A
        309-byte SIMPLE via with one row therefore keeps its tolerances at
        +300 and +304.
        """
        if (
            int(subrecord_length) > _VIA_DYNAMIC_SUFFIX_AFTER
            and payload is not None
            and len(payload) >= _VIA_DYNAMIC_SUFFIX_AFTER
        ):
            count = int(struct.unpack("<I", payload[246:250])[0])
            stride = int(struct.unpack("<I", payload[250:254])[0])
            dynamic_shift = AltiumPcbVia._external_shift_from_table(
                count=count,
                stride=stride,
            )
            if dynamic_shift > 0:
                return dynamic_shift
        # Fallback: legacy single-entry EXTERNAL tail.
        if int(subrecord_length) >= 330 and int(via_mode) == PcbViaMode.EXTERNAL_STACK:
            return 9
        return 0

    @staticmethod
    def _tail_layout_offsets(shift: int) -> tuple[int, int, int, int, int]:
        """
        Return (mask_from_hole_edge, pos_tol, neg_tol, tail_start, drill_pair) offsets.
        """
        base = int(shift)
        return (
            258 + base,
            291 + base,
            295 + base,
            299 + base,
            312 + base,
        )

    def _build_pre_tolerance_stack_bytes(
        self, pre_tol_len: int, *, min_marker: int = 0
    ) -> bytes:
        pre_tol = bytearray(
            self._fit_bytes(self._reserved_246_pre_tolerance, pre_tol_len)
        )
        if pre_tol_len < 8:
            return bytes(pre_tol)
        entries = [
            (int(layer_id), int(size_on_layer), int(entry_state_raw))
            for (layer_id, size_on_layer, entry_state_raw) in (
                self.external_stack_entries or []
            )
        ]
        table_count = int(self._external_stack_entry_count) or len(entries)
        table_stride = int(self._external_stack_entry_stride)
        if table_count > 0:
            table_stride = max(9, table_stride if table_stride > 0 else 9)

        max_count_by_space = max(0, (pre_tol_len - 8) // max(1, table_stride))
        table_count = max(0, min(table_count, max_count_by_space, len(entries)))

        struct.pack_into("<I", pre_tol, 0, int(table_count))
        struct.pack_into("<I", pre_tol, 4, int(table_stride))
        for idx in range(table_count):
            entry_off = 8 + idx * table_stride
            if entry_off + 9 > pre_tol_len:
                break
            layer_id, size_on_layer, entry_state_raw = entries[idx]
            struct.pack_into("<I", pre_tol, entry_off, layer_id & 0xFFFFFFFF)
            struct.pack_into("<i", pre_tol, entry_off + 4, int(size_on_layer))
            pre_tol[entry_off + 8] = self._u8(entry_state_raw)
        marker_off = 8 + (table_count * table_stride)
        if marker_off + 4 <= pre_tol_len:
            marker_val = max(int(self.external_stack_marker), int(min_marker))
            struct.pack_into(
                "<I",
                pre_tol,
                marker_off,
                marker_val & 0xFFFFFFFF,
            )
        return bytes(pre_tol)

    def _serialize_tolerance_and_tail_block(
        self,
        content: bytearray,
        content_length: int,
        *,
        mask_offset: int,
        pos_tolerance_offset: int,
        neg_tolerance_offset: int,
        tail_start_offset: int,
        drill_layer_pair_type_offset: int,
        unique_id_offset: int,
        tail_signature_offset: int,
    ) -> None:
        pre_tol_end = min(
            content_length,
            pos_tolerance_offset if pos_tolerance_offset > 246 else content_length,
        )
        pre_tol_len = max(0, pre_tol_end - 246)
        min_marker = 42 if self._propagation_delay_dirty else 0
        _write_bytes(
            content,
            246,
            self._build_pre_tolerance_stack_bytes(pre_tol_len, min_marker=min_marker),
        )
        if 0 <= mask_offset < content_length:
            mask_byte = int(self._raw_soldermask_from_hole_edge_byte) & ~0x01
            if self.soldermask_expansion_from_hole_edge:
                mask_byte |= 0x01
            _write_u8(content, mask_offset, mask_byte, u8=self._u8)
        _write_bytes(
            content, unique_id_offset, self._fit_bytes(self.unique_id_bytes, 16)
        )
        _write_bytes(
            content,
            tail_signature_offset,
            self._fit_bytes(self.tail_signature_bytes, 16),
        )
        _write_i32(content, pos_tolerance_offset, int(self.pos_tolerance))
        _write_i32(content, neg_tolerance_offset, int(self.neg_tolerance))
        _write_bytes(content, tail_start_offset, self._tail_299_plus)
        for offsets, tokens in (
            (_STACKCR_PCT_REL_OFFSETS, self.stackcr_pct_tokens),
            (_STACKCR_USE_PERCENT_REL_OFFSETS, self.stackcr_use_percent_tokens),
            (_STACKCR_SIZE_REL_OFFSETS, self.stackcr_size_tokens),
        ):
            for idx, rel in enumerate(offsets):
                if idx < len(tokens):
                    _write_u8(
                        content,
                        tail_start_offset + int(rel),
                        int(tokens[idx]),
                        u8=self._u8,
                    )
        thermal = self._serialized_thermal_table_length(
            content_length, drill_layer_pair_type_offset
        )
        drill_layer_pair_type_offset += thermal
        propagation_delay_offset = (
            tail_start_offset + _PROPAGATION_DELAY_REL_OFFSET + thermal
        )
        if (
            self._propagation_delay_dirty
            or getattr(self, "_raw_subrecord1_content", None) is None
        ):
            is_source_backed = getattr(self, "_raw_subrecord1_content", None) is not None
            if is_source_backed:
                stride_off = tail_start_offset + 5
                if stride_off + 4 <= content_length and struct.unpack_from("<I", content, stride_off)[0] == 0:
                    _write_u8(content, stride_off, 0x1E, u8=self._u8)
                final_off = tail_start_offset + 9 + thermal
                if final_off + 4 <= content_length and struct.unpack_from("<I", content, final_off)[0] < 9:
                    _write_u8(content, final_off, 0x09, u8=self._u8)
            else:
                for rel, value in _AD25_PROPAGATION_DELAY_TAIL_DEFAULTS.items():
                    shifted = thermal if rel in _VIA_FINAL_BLOCK_REL_OFFSETS else 0
                    _write_u8(
                        content,
                        tail_start_offset + int(rel) + shifted,
                        int(value),
                        u8=self._u8,
                    )
            _write_f32(
                content,
                propagation_delay_offset,
                float(self._propagation_delay_ps) * _SECONDS_PER_PICOSECOND,
            )
        if 0 <= drill_layer_pair_type_offset < content_length:
            _write_u8(
                content,
                drill_layer_pair_type_offset,
                int(self.drill_layer_pair_type),
                u8=self._u8,
            )
        tenting_form_offset = tail_start_offset + _TENTING_FORM_REL_OFFSET + thermal
        if self._tenting_form_dirty and tenting_form_offset < content_length:
            _write_u8(
                content,
                tenting_form_offset,
                int(self._raw_tenting_form_byte),
                u8=self._u8,
            )

    def serialize_to_binary(self) -> bytes:
        """
        Serialize VIA record to binary format.

        Uses raw passthrough only when no known/preserved field changed; otherwise
        emits a deterministic SubRecord payload preserving original record length
        and reserved bytes when available.
        """
        self._size_removed_land_row()
        state_sig = self._state_signature()
        cached_sig = getattr(self, "_raw_binary_signature", None)
        if self._raw_binary is not None and cached_sig == state_sig:
            return self._raw_binary

        content_length, content = self._prepare_serialization_buffer()
        (
            mask_offset,
            pos_tolerance_offset,
            neg_tolerance_offset,
            tail_start_offset,
            drill_layer_pair_type_offset,
            unique_id_offset,
            tail_signature_offset,
        ) = self._resolve_tail_layout(content_length)

        self._serialize_header_and_geometry(content)
        self._serialize_extended_thermal_block(content)
        self._serialize_pad_removal_block(content)

        if content_length > 246:
            self._serialize_tolerance_and_tail_block(
                content,
                content_length,
                mask_offset=mask_offset,
                pos_tolerance_offset=pos_tolerance_offset,
                neg_tolerance_offset=neg_tolerance_offset,
                tail_start_offset=tail_start_offset,
                drill_layer_pair_type_offset=drill_layer_pair_type_offset,
                unique_id_offset=unique_id_offset,
                tail_signature_offset=tail_signature_offset,
            )

        record = bytearray()
        record.append(0x03)  # VIA type
        record.extend(struct.pack("<I", len(content)))
        record.extend(content)
        result = bytes(record)

        self._raw_binary = result
        self._raw_binary_signature = state_sig
        return result

    def _prepare_serialization_buffer(self) -> tuple[int, bytearray]:
        """Return the target subrecord length and a writable content buffer."""
        content_length = int(self._subrecord_length or _VIA_SUBRECORD_DEFAULT_LENGTH)
        if content_length < 31:
            content_length = 31
        raw_sr1 = getattr(self, "_raw_subrecord1_content", None)
        if self._propagation_delay_dirty:
            shift = max(0, int(self._tail_layout_shift))
            thermal = max(0, int(self._thermal_table_length))
            min_len = _VIA_SUBRECORD_DEFAULT_LENGTH + shift + thermal
            if content_length < min_len:
                buf = bytearray(min_len)
                if raw_sr1:
                    buf[: min(len(raw_sr1), min_len)] = raw_sr1[: min(len(raw_sr1), min_len)]
                return min_len, buf
        if raw_sr1 and len(raw_sr1) == content_length:
            return content_length, bytearray(raw_sr1)
        return content_length, bytearray(content_length)

    def _resolve_tail_layout(
        self,
        content_length: int,
    ) -> tuple[int, int, int, int, int, int, int]:
        """Resolve the VIA tail layout offsets for the current content length."""
        shift = max(0, int(self._tail_layout_shift))
        inferred_shift = 0
        if content_length >= 330:
            table_count, table_stride = self._resolve_external_stack_table_shape()
            inferred_shift = self._external_shift_from_table(
                count=table_count,
                stride=table_stride,
            )
            if inferred_shift <= 0 and int(self.via_mode) == PcbViaMode.EXTERNAL_STACK:
                inferred_shift = 9
        if shift == 0 and inferred_shift > 0:
            shift = inferred_shift
        (
            mask_offset,
            pos_tolerance_offset,
            neg_tolerance_offset,
            tail_start_offset,
            drill_layer_pair_type_offset,
        ) = self._tail_layout_offsets(shift)
        unique_id_offset = int(mask_offset) + 1
        tail_signature_offset = unique_id_offset + 16
        return (
            mask_offset,
            pos_tolerance_offset,
            neg_tolerance_offset,
            tail_start_offset,
            drill_layer_pair_type_offset,
            unique_id_offset,
            tail_signature_offset,
        )

    def _serialized_thermal_table_length(
        self, content_length: int, drill_offset: int
    ) -> int:
        """The preserved thermal entries' length when the written tail holds them."""
        length = int(self._thermal_table_length)
        if length <= 0 or int(drill_offset) + length >= int(content_length):
            return 0
        return length

    def _resolve_external_stack_table_shape(self) -> tuple[int, int]:
        """Resolve count and stride for the serialized external stack table."""
        table_count = int(self._external_stack_entry_count)
        table_stride = int(self._external_stack_entry_stride)
        if table_count <= 0 and self.external_stack_entries:
            table_count = len(self.external_stack_entries)
        if table_stride <= 0 and self.external_stack_entries:
            table_stride = 9
        if table_count > 0 and table_stride > 0:
            return table_count, table_stride
        pre = bytes(self._reserved_246_pre_tolerance or b"")
        if len(pre) >= 8:
            return (
                int(struct.unpack("<I", pre[0:4])[0]),
                int(struct.unpack("<I", pre[4:8])[0]),
            )
        return table_count, table_stride

    def _serialize_header_and_geometry(self, content: bytearray) -> None:
        """Write the fixed VIA header and geometry block."""

        def _write_u16(offset: int, value: int) -> None:
            if 0 <= offset and offset + 2 <= len(content):
                struct.pack_into("<H", content, offset, int(value))

        _write_u8(content, 0, int(self.layer), u8=self._u8)
        flags1 = int(self._raw_flags1) & ~(0x80 | 0x40 | 0x20 | 0x04 | 0x02 | 0x01)
        if self.is_test_fab_top:
            flags1 |= 0x80
        if self.is_tent_bottom:
            flags1 |= 0x40
        if self.is_tent_top:
            flags1 |= 0x20
        if self.is_polygon_outline:
            flags1 |= 0x02
        if self.is_selected:
            flags1 |= 0x01
        if not self.is_locked:
            flags1 |= 0x04
        _write_u8(content, 1, flags1, u8=self._u8)

        flags2 = int(self._raw_flags2) & ~(0x01 | 0x02)
        if self.is_test_fab_bottom:
            flags2 |= 0x01
        if self.is_keepout:
            flags2 |= 0x02
        _write_u8(content, 2, flags2, u8=self._u8)
        _write_u16(3, self._u16_or_unlinked(self.net_index))
        _write_u16(5, min(0xFFFF, int(self.polygon_index)))
        component_index = (
            PCB_UNLINKED_INDEX
            if self.component_index is None
            else min(0xFFFF, int(self.component_index))
        )
        _write_u16(7, component_index)
        _write_bytes(content, 9, self._fit_bytes(self._reserved_9_12, 4))

        _write_i32(content, 13, int(self.x))
        _write_i32(content, 17, int(self.y))
        _write_i32(content, 21, int(self.diameter))
        _write_i32(content, 25, int(self.hole_size))
        _write_u8(content, 29, int(self.layer_start), u8=self._u8)
        _write_u8(content, 30, int(self.layer_end), u8=self._u8)

    def _serialize_extended_thermal_block(self, content: bytearray) -> None:
        """Write the VIA thermal, mask, and per-layer size block."""
        content_length = len(content)
        if content_length <= 74:
            return

        _write_u8(content, 31, int(self.plane_connect_style), u8=self._u8)
        _write_i32(content, 32, int(self.thermal_relief_airgap))
        _write_u8(content, 36, int(self.thermal_relief_conductorcount), u8=self._u8)
        _write_u8(content, 37, self._padding_37, u8=self._u8)
        _write_i32(content, 38, int(self.thermal_relief_conductorwidth))
        _write_i32(content, 42, int(self.power_plane_relief_expansion))
        _write_i32(content, 46, int(self.power_plane_clearance))
        _write_i32(content, 50, int(self.paste_mask_expansion))
        _write_i32(content, 54, int(self.soldermask_expansion_front))
        _write_u8(content, 58, int(self.cache_planes), u8=self._u8)
        _write_u8(content, 59, int(self.paste_mask_expansion_mode), u8=self._u8)
        _write_u8(content, 60, int(self.cache_valid_60), u8=self._u8)
        _write_u8(content, 61, int(self.cache_valid_61), u8=self._u8)
        _write_u8(content, 62, int(self.cache_valid_62), u8=self._u8)
        _write_u8(content, 63, int(self.cache_valid_63), u8=self._u8)
        _write_u8(content, 64, int(self.cache_valid_64), u8=self._u8)
        _write_u8(content, 65, int(self._padding_65), u8=self._u8)
        _write_u8(content, 66, int(self.solder_mask_expansion_mode), u8=self._u8)
        _write_u8(content, 67, int(self.cache_valid_67), u8=self._u8)
        _write_u8(content, 68, int(self.cache_valid_68), u8=self._u8)
        _write_u8(content, 69, int(self._padding_69), u8=self._u8)
        _write_u8(content, 70, int(self.union_index), u8=self._u8)
        _write_u8(content, 71, int(self.cache_valid_71), u8=self._u8)
        _write_u8(content, 72, int(self.cache_flags_72), u8=self._u8)
        _write_u8(content, 73, int(self._padding_73), u8=self._u8)
        _write_u8(content, 74, int(self.via_mode), u8=self._u8)
        for idx in range(32):
            _write_i32(content, 75 + idx * 4, int(self.diameter_by_layer[idx]))

    def _serialize_pad_removal_block(self, content: bytearray) -> None:
        """Write the pad-removal and back-mask block."""
        content_length = len(content)
        if content_length < 246:
            return

        _write_bytes(content, 203, self._fit_bytes(self._invariant_203_206, 4))
        assy_top_byte = int(self._raw_assy_testpoint_top_byte) & ~0x01
        if self.is_assy_testpoint_top:
            assy_top_byte |= 0x01
        _write_u8(content, 207, assy_top_byte, u8=self._u8)
        assy_bottom_byte = int(self._raw_assy_testpoint_bottom_byte) & ~0x01
        if self.is_assy_testpoint_bottom:
            assy_bottom_byte |= 0x01
        _write_u8(content, 208, assy_bottom_byte, u8=self._u8)
        for idx in range(32):
            _write_u8(
                content,
                209 + idx,
                0x01 if self.is_pad_removed[idx] else 0x00,
                u8=self._u8,
            )
        # Altium writes the flag as 0 or 1 and reads any nonzero byte as set;
        # an unchanged flag keeps its stored byte.
        separate = self.uses_separate_mask_expansions
        separate_byte = int(self._raw_separate_mask_expansions_byte)
        if (separate_byte != 0) != separate:
            separate_byte = int(separate)
        _write_u8(
            content, _VIA_SEPARATE_MASK_EXPANSIONS_OFFSET, separate_byte, u8=self._u8
        )
        # While the flag is off Altium reads the top expansion for the bottom
        # and ignores bytes 242..245, so a read via writes back the bytes it
        # stored there: an unchanged save stays byte for byte. An authored via,
        # or one whose expansions now differ, writes its value.
        bottom = int(self.soldermask_expansion_back)
        if not separate and self._stored_bottom_mask_expansion is not None:
            bottom = self._stored_bottom_mask_expansion
        _write_i32(content, _VIA_BOTTOM_MASK_EXPANSION_OFFSET, bottom)

    def _diameter_for_layer(self, layer: PcbLayer) -> int:
        """
        Get via diameter in internal units for a specific layer.
        """
        idx = layer.value - 1
        if 0 <= idx < len(self.diameter_by_layer):
            layer_dia = int(self.diameter_by_layer[idx] or 0)
            if layer_dia > 0:
                return layer_dia
        return int(self.diameter or 0)

    def _spans_layer(self, layer: PcbLayer) -> bool:
        """
        Check whether via barrel spans the requested layer.
        """
        if not layer.is_copper():
            return False
        lo = min(int(self.layer_start), int(self.layer_end))
        hi = max(int(self.layer_start), int(self.layer_end))
        return lo <= layer.value <= hi

    def _should_render_on_layer(self, layer: PcbLayer) -> bool:
        """
        Check whether via contributes geometry on the requested layer.
        """
        if layer.is_copper():
            if not self._spans_layer(layer):
                return False
            layer_idx = layer.value - 1
            if (
                0 <= layer_idx < len(self.is_pad_removed)
                and self.is_pad_removed[layer_idx]
            ):
                return False
            return True

        lo = min(int(self.layer_start), int(self.layer_end))
        hi = max(int(self.layer_start), int(self.layer_end))
        if layer == PcbLayer.TOP_SOLDER:
            return lo == PcbLayer.TOP.value and not self.is_tent_top
        if layer == PcbLayer.BOTTOM_SOLDER:
            return hi == PcbLayer.BOTTOM.value and not self.is_tent_bottom
        return False

    def _removed_land_stack_rows(self) -> list[tuple[int, int, int]]:
        """
        Return the stack-table rows Altium writes for a removed-land via:
        three rows (base alias = middle, Bottom = bottom, Top = top) for a
        local-stack via, or one base-alias row at the via diameter for SIMPLE.
        """
        if int(self.via_mode) == int(PcbViaMode.LOCAL_STACK):
            if len(self.diameter_by_layer) >= 32:
                top = int(self.diameter_by_layer[0])
                middle = int(self.diameter_by_layer[1])
                bottom = int(self.diameter_by_layer[31])
            else:
                top = middle = bottom = int(self.diameter)
            return [
                (_VIA_STACK_ROW_BASE_ALIAS, middle, 0),
                (_VIA_STACK_ROW_BOTTOM_LAYER, bottom, 0),
                (_VIA_STACK_ROW_TOP_LAYER, top, 0),
            ]
        return [(_VIA_STACK_ROW_BASE_ALIAS, int(self.diameter), 0)]

    def _size_local_stack_removed_land_rows(self) -> None:
        """Keep a local-stack removed-land via's 3-row stack table in sync."""
        entries = self.external_stack_entries
        rows = self._removed_land_stack_rows()
        if (
            len(entries) == len(_VIA_LOCAL_STACK_ROW_LAYERS)
            and tuple(row[0] for row in entries) == _VIA_LOCAL_STACK_ROW_LAYERS
        ):
            self.external_stack_entries = [
                (layer, size, entries[idx][2])
                for idx, (layer, size, _state) in enumerate(rows)
            ]
            return
        if (
            len(entries) == 1
            and entries[0][0] == _VIA_STACK_ROW_BASE_ALIAS
            and getattr(self, "_raw_subrecord1_content", None) is None
        ):
            added = (len(rows) - 1) * _VIA_STACK_ROW_LENGTH
            self.external_stack_entries = rows
            self._external_stack_entry_count = len(rows)
            self._external_stack_entry_stride = _VIA_STACK_ROW_LENGTH
            self._subrecord_length = (
                int(self._subrecord_length or _VIA_SUBRECORD_DEFAULT_LENGTH) + added
            )
            self._tail_layout_shift = int(self._tail_layout_shift) + added

    def _size_removed_land_row(self) -> None:
        """
        Keep a removed-land via's stack-table rows synced with its diameters:
        three rows (middle, bottom, top) for LOCAL_STACK, or one base-alias row
        at the via diameter for SIMPLE, so diameter edits leave no stale rows.
        """
        if not any(self.is_pad_removed):
            return
        if int(self.via_mode) == int(PcbViaMode.LOCAL_STACK):
            self._size_local_stack_removed_land_rows()
            return
        entries = self.external_stack_entries
        if len(entries) != 1:
            return
        layer, _size, state = entries[0]
        if layer == _VIA_STACK_ROW_BASE_ALIAS:
            self.external_stack_entries = [(layer, int(self.diameter), state)]

    def remove_copper_lands(self, layers: Sequence[PcbLayerLike]) -> None:
        """
        Remove the via's land on each copper layer, as Altium saves such a via:
        one byte per legacy copper layer at 209..241 and the stack-table rows
        (one base-alias row 0x01800004 at the via diameter for SIMPLE vias, or
        three rows - 0x01800004 middle, 0x0100FFFF bottom, 0x01000001 top - for
        LOCAL_STACK vias).
        The rows grow the record by 9 bytes per row, and their sizes follow the
        via's diameters when written.

        Args:
            layers: Copper layers, as `add_via` takes them. A layer that is
                no legacy copper layer has no byte to save the removed land
                in and raises `ValueError` before the via changes.
        """
        indexes = _removed_land_copper_indexes(layers)
        for index in indexes:
            self.is_pad_removed[index] = True
        if (
            not indexes
            or self.external_stack_entries
            or self._external_stack_entry_count
        ):
            return
        rows = self._removed_land_stack_rows()
        shift = len(rows) * _VIA_STACK_ROW_LENGTH
        self.external_stack_entries = rows
        self._external_stack_entry_count = len(rows)
        self._external_stack_entry_stride = _VIA_STACK_ROW_LENGTH
        self._subrecord_length = (
            int(self._subrecord_length or _VIA_SUBRECORD_DEFAULT_LENGTH) + shift
        )
        self._tail_layout_shift = shift

    def __repr__(self) -> str:
        """
        String representation.
        """
        return (
            f"AltiumPcbVia(pos=({self.x_mils:.1f}, {self.y_mils:.1f}), "
            f"dia={self.diameter_mils:.1f}, hole={self.hole_size_mils:.1f}, "
            f"layers={self.layer_start}-{self.layer_end}, net={self.net_index})"
        )
