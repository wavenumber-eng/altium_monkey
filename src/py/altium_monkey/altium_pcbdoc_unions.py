"""Read-only PcbDoc union stream models."""

from __future__ import annotations

import struct
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from types import MappingProxyType
from typing import Mapping

from .altium_pcb_text_codec import decode_pcb_ansi, decode_pcb_utf16, encode_pcb_utf16

_VIA_STITCHING_UNION_ID_BASE = 0x100000
_VIA_SHIELDING_UNION_ID_BASE = 0x200000
_VIA_PATTERN_UNION_ID_SPAN = 0x100000

SMART_UNION_TYPE_NAMES: Mapping[int, str] = MappingProxyType(
    {
        1: "drill_table",
        2: "via_stitching",
        3: "layer_stack_table",
        4: "length_tuning",
        5: "metadata_ole_object",
        6: "via_shielding",
        9: "rectangle",
    }
)

PcbSmartUnionItem = tuple[str, str]
"""One `KEY=VALUE` property of a SmartUnions/Data record, in saved order."""


class PcbSmartUnionKind(IntEnum):
    """Altium's SmartUnion object type, the record's UNIONTYPE."""

    UNKNOWN = 0
    DRILL_TABLE = 1
    VIA_STITCHING = 2
    LAYER_STACK_TABLE = 3
    ACCORDION = 4
    METADATA = 5
    VIA_SHIELDING = 6
    MULTILINE_TEXT = 7
    ACCORDION_DIFFERENTIAL_PAIR = 8
    RECTANGLE = 9
    REUSE_BLOCK = 10


PCB_USER_UNION_MEMBER_COLLECTIONS: tuple[tuple[str, str], ...] = (
    ("components", "union_index"),
    ("tracks", "union_index"),
    ("arcs", "union_index"),
    ("fills", "union_index"),
    ("pads", "union_index"),
    ("vias", "union_index"),
    ("texts", "text_union_index"),
    ("component_bodies", "union_index"),
    ("shapebased_component_bodies", "union_index"),
    ("regions", "union_index"),
    ("shapebased_regions", "union_index"),
    ("polygons", "union_index"),
)


@dataclass(frozen=True)
class PcbUnionNameRecord:
    """Decoded `UnionNames/Data` catalog entry."""

    union_index: int
    name: str
    byte_count: int


@dataclass(frozen=True)
class PcbSmartUnionRecord:
    """Decoded read-only `SmartUnions/Data` property record."""

    record_index: int
    byte_count: int
    properties: Mapping[str, str]
    raw_text: str
    items: tuple[PcbSmartUnionItem, ...] = ()
    """Every property in saved order, repeated keys included.

    `properties` keeps the first value of a repeated key, as Altium's
    record lookup does; a via pattern's template via repeats the header's
    keys, so its typed view reads `items` by section.
    """
    payload: bytes = b""
    """The exact saved payload, written back unchanged."""

    @property
    def union_index(self) -> int:
        """Return the semantic union id, falling back to `FUNIONINDEX`."""

        value = int(self.properties.get("UNIONINDEX", "0") or "0")
        if value != 0:
            return value
        return int(self.properties.get("FUNIONINDEX", "0") or "0")

    @property
    def union_type(self) -> int:
        """Return Altium's typed smart-union kind value."""

        return int(self.properties.get("UNIONTYPE", "0") or "0")

    @property
    def kind_name(self) -> str:
        """Return a stable lowercase name for known typed smart unions."""

        return SMART_UNION_TYPE_NAMES.get(self.union_type, "unknown")


@dataclass(frozen=True)
class PcbUnionMemberRef:
    """Reference to one parsed primitive that participates in a user union."""

    collection: str
    object_index: int
    union_index: int
    obj: object = field(compare=False, repr=False)


@dataclass(frozen=True)
class PcbUserUnion:
    """Read-only semantic view of one user-defined PCB union."""

    union_index: int
    name: str
    members: tuple[PcbUnionMemberRef, ...]

    @property
    def member_count(self) -> int:
        """Return the number of parsed member references."""

        return len(self.members)

    @property
    def members_by_collection(self) -> dict[str, tuple[PcbUnionMemberRef, ...]]:
        """Group member references by their source PcbDoc collection."""

        grouped: dict[str, list[PcbUnionMemberRef]] = defaultdict(list)
        for member in self.members:
            grouped[member.collection].append(member)
        return {
            collection: tuple(members)
            for collection, members in sorted(grouped.items())
        }


def _read_u32(data: bytes, offset: int) -> int | None:
    """The u32 at ``offset``, or None when the stream ends before it."""
    if offset + 4 > len(data):
        return None
    return int(struct.unpack_from("<I", data, offset)[0])


def decode_pcb_union_name_records(data: bytes) -> tuple[PcbUnionNameRecord, ...]:
    """
    Decode Altium `UnionNames/Data` bytes.

    Altium reads as far as the stream goes: a count past the records stops at
    the stream end, a name whose byte count runs past the stream reads the
    bytes present, and bytes after the declared records are ignored. A name
    without its NUL terminator reads as the text it holds.
    """
    record_count = _read_u32(data, 0)
    records: list[PcbUnionNameRecord] = []
    pos = 4
    for _ in range(record_count or 0):
        union_index = _read_u32(data, pos)
        byte_count = _read_u32(data, pos + 4)
        if union_index is None or byte_count is None:
            break
        raw_name = data[pos + 8 : pos + 8 + byte_count]
        pos += 8 + byte_count
        records.append(
            PcbUnionNameRecord(
                union_index=union_index,
                name=decode_pcb_utf16(raw_name).rstrip("\x00"),
                byte_count=byte_count,
            )
        )
    return tuple(records)


def decode_pcb_smart_union_records(data: bytes) -> tuple[PcbSmartUnionRecord, ...]:
    """
    Decode Altium `SmartUnions/Data` length-prefixed property records.

    A last record cut short keeps the fields present, and fewer than 4 bytes
    after the last record are ignored.
    """
    records: list[PcbSmartUnionRecord] = []
    pos = 0
    while (byte_count := _read_u32(data, pos)) is not None:
        raw_record = data[pos + 4 : pos + 4 + byte_count]
        pos += 4 + byte_count
        raw_text = decode_pcb_ansi(raw_record)
        properties: dict[str, str] = {}
        items: list[PcbSmartUnionItem] = []
        for item in raw_text.split("|"):
            key, separator, value = item.partition("=")
            if separator and key:
                items.append((key, value.rstrip("\x00")))
            # The first value of a repeated key wins, as in every PCB property
            # record.
            if separator and key and key.upper() not in {k.upper() for k in properties}:
                properties[key] = value
        records.append(
            PcbSmartUnionRecord(
                record_index=len(records),
                byte_count=byte_count,
                properties=MappingProxyType(dict(properties)),
                raw_text=raw_text,
                items=tuple(items),
                payload=bytes(raw_record),
            )
        )
    return tuple(records)


def encode_pcb_smart_union_records(
    records: tuple[PcbSmartUnionRecord, ...],
) -> bytes:
    """Encode `SmartUnions/Data`: each record's length and payload."""

    data = bytearray()
    for record in records:
        data.extend(struct.pack("<I", len(record.payload)))
        data.extend(record.payload)
    return bytes(data)


def encode_pcb_union_name_records(
    records: tuple[PcbUnionNameRecord, ...],
) -> bytes:
    """Encode Altium `UnionNames/Data` bytes."""

    data = bytearray(struct.pack("<I", len(records)))
    for record in records:
        raw_name = encode_pcb_utf16(record.name) + b"\x00\x00"
        data.extend(struct.pack("<II", int(record.union_index), len(raw_name)))
        data.extend(raw_name)
    return bytes(data)


def pcb_union_name_byte_count(name: str) -> int:
    """Return the stored UTF-16LE byte count for a union name."""

    return len(encode_pcb_utf16(name)) + 2


def decode_pcb_union_name_records_from_streams(
    raw_streams: Mapping[str, bytes],
) -> tuple[PcbUnionNameRecord, ...]:
    """Decode `UnionNames/Data` from a PcbDoc raw-stream map."""

    return decode_pcb_union_name_records(raw_streams.get("UnionNames/Data", b""))


def decode_pcb_smart_union_records_from_streams(
    raw_streams: Mapping[str, bytes],
) -> tuple[PcbSmartUnionRecord, ...]:
    """Decode `SmartUnions/Data` from a PcbDoc raw-stream map."""

    return decode_pcb_smart_union_records(raw_streams.get("SmartUnions/Data", b""))


def _coerce_union_index(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        union_index = value
    elif isinstance(value, str):
        try:
            union_index = int(value)
        except ValueError:
            return None
    else:
        return None
    if union_index in (0, 0xFFFFFFFF, -1):
        return None
    return union_index


def pcb_track_user_union_index(track: object) -> int | None:
    """
    Return the Altium-visible user-union id encoded on a track record.

    Altium Designer 25/26 keep the TRACK header union field at the no-union
    sentinel for user unions and store the semantic id in the high bytes of the
    trailing field currently named `solder_mask_expansion`.
    """

    return pcb_packed_mask_user_union_index(track)


def pcb_packed_mask_user_union_index(primitive: object) -> int | None:
    """Return a user-union id packed into a primitive trailing mask field."""

    try:
        raw_value = int(getattr(primitive, "solder_mask_expansion", 0))
    except (TypeError, ValueError):
        return None
    if raw_value <= 0 or (raw_value & 0xFF):
        return None
    return _coerce_union_index(raw_value >> 8)


def pcb_pad_user_union_index(pad: object) -> int | None:
    """Return the Altium-visible user-union id encoded on a pad record."""

    return _coerce_union_index(getattr(pad, "pad_user_union_index", None))


def pcb_primitive_user_union_index(
    collection_name: str,
    primitive: object,
    union_attr: str,
) -> int | None:
    """Return the semantic user-union id for a parsed primitive."""

    if collection_name in {"tracks", "arcs", "fills"}:
        return pcb_packed_mask_user_union_index(primitive)
    if collection_name == "pads":
        return pcb_pad_user_union_index(primitive)
    if collection_name == "vias":
        # A Via stores the complete id in its native UnionIndex dword (+70),
        # so a via-stitching or via-shielding child (0x100002, ...) never
        # reads as the user union sharing its low byte.
        native = getattr(primitive, "native_union_index", None)
        if native is not None:
            return _coerce_union_index(native)
    return _coerce_union_index(getattr(primitive, union_attr, None))


def _member_refs_by_union_index(
    pcbdoc: object,
    *,
    excluded_via_union_indexes: set[int],
) -> dict[int, list[PcbUnionMemberRef]]:
    members: dict[int, list[PcbUnionMemberRef]] = defaultdict(list)
    for collection_name, union_attr in PCB_USER_UNION_MEMBER_COLLECTIONS:
        primitives = getattr(pcbdoc, collection_name, ())
        for object_index, primitive in enumerate(primitives):
            union_index = pcb_primitive_user_union_index(
                collection_name,
                primitive,
                union_attr,
            )
            if union_index is None:
                continue
            if collection_name == "vias" and union_index in excluded_via_union_indexes:
                continue
            members[union_index].append(
                PcbUnionMemberRef(
                    collection=collection_name,
                    object_index=object_index,
                    union_index=union_index,
                    obj=primitive,
                )
            )
    return members


def build_pcb_user_unions(pcbdoc: object) -> tuple[PcbUserUnion, ...]:
    """Build read-only user-union views from a parsed PcbDoc object."""

    name_records = tuple(getattr(pcbdoc, "union_name_records", ()))
    smart_unions = tuple(getattr(pcbdoc, "smart_unions", ()))
    typed_union_ids = {record.union_index for record in smart_unions}
    members_by_index = _member_refs_by_union_index(
        pcbdoc,
        excluded_via_union_indexes=typed_union_ids,
    )

    user_unions: list[PcbUserUnion] = []
    for record in name_records:
        if record.union_index in typed_union_ids:
            continue
        members = tuple(members_by_index.get(record.union_index, ()))
        if not members:
            continue
        user_unions.append(
            PcbUserUnion(
                union_index=record.union_index,
                name=record.name,
                members=members,
            )
        )
    return tuple(user_unions)


class PcbUnbackedViaPatternKind(str, Enum):
    """Allocation-namespace category for an unbacked via-pattern union id."""

    VIA_STITCHING = "via_stitching"
    VIA_SHIELDING = "via_shielding"

    @classmethod
    def from_union_index(cls, union_index: int) -> PcbUnbackedViaPatternKind | None:
        """Classify a full native via union id by its allocation namespace."""
        stitch_end = _VIA_STITCHING_UNION_ID_BASE + _VIA_PATTERN_UNION_ID_SPAN
        shield_end = _VIA_SHIELDING_UNION_ID_BASE + _VIA_PATTERN_UNION_ID_SPAN
        if _VIA_STITCHING_UNION_ID_BASE <= union_index < stitch_end:
            return cls.VIA_STITCHING
        if _VIA_SHIELDING_UNION_ID_BASE <= union_index < shield_end:
            return cls.VIA_SHIELDING
        return None


@dataclass(frozen=True)
class PcbUnbackedViaPatternUnion:
    """Read-only group of vias with an unbacked via-pattern union id.

    Represents vias carrying a full native union id in `[0x100000, 0x300000)`
    when neither `SmartUnions` nor `UnionNames` backs that id. No controller
    settings or union names are fabricated.
    """

    union_index: int
    kind: PcbUnbackedViaPatternKind
    via_record_indexes: tuple[int, ...]
    members: tuple[PcbUnionMemberRef, ...] = field(default=(), repr=False)

    @property
    def via_count(self) -> int:
        """Return the number of member vias in this unbacked group."""
        return len(self.via_record_indexes)


def _backed_via_pattern_union_indexes(pcbdoc: object) -> set[int]:
    backed: set[int] = {
        int(record.union_index) for record in getattr(pcbdoc, "union_name_records", ())
    }
    for record in getattr(pcbdoc, "smart_unions", ()):
        for key, raw_value in record.properties.items():
            if key.upper() not in {"UNIONINDEX", "FUNIONINDEX"}:
                continue
            cleaned = (
                raw_value.rstrip("\x00").strip()
                if isinstance(raw_value, str)
                else raw_value
            )
            coerced = _coerce_union_index(cleaned)
            if coerced is not None and coerced > 0:
                backed.add(coerced)
    return backed


def build_pcb_unbacked_via_pattern_unions(
    pcbdoc: object,
) -> tuple[PcbUnbackedViaPatternUnion, ...]:
    """Build read-only unbacked via-pattern union views from a parsed PcbDoc."""
    backed = _backed_via_pattern_union_indexes(pcbdoc)
    grouped: dict[int, tuple[PcbUnbackedViaPatternKind, list[PcbUnionMemberRef]]] = {}
    for record_index, via in enumerate(getattr(pcbdoc, "vias", ())):
        native_id = _coerce_union_index(getattr(via, "native_union_index", None))
        if native_id is None or native_id in backed:
            continue
        kind = PcbUnbackedViaPatternKind.from_union_index(native_id)
        if kind is None:
            continue
        entry = grouped.setdefault(native_id, (kind, []))
        entry[1].append(
            PcbUnionMemberRef(
                collection="vias",
                object_index=record_index,
                union_index=native_id,
                obj=via,
            )
        )
    return tuple(
        PcbUnbackedViaPatternUnion(
            union_index=union_index,
            kind=kind,
            via_record_indexes=tuple(member.object_index for member in members),
            members=tuple(members),
        )
        for union_index, (kind, members) in sorted(grouped.items())
    )
