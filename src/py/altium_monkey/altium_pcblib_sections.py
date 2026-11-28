"""Internal typed models for PcbLib file-level sections."""

from __future__ import annotations

import random
import string
import struct
import uuid
from dataclasses import dataclass

from .altium_pcb_stream_helpers import (
    build_length_prefixed_ascii as _build_length_prefixed_ascii,
)
from .altium_pcb_stream_helpers import (
    extract_length_prefixed_ascii as _extract_length_prefixed_ascii,
)
from .altium_file_version_info import decode_file_version_info
from .altium_pcb_layer_kind_mapping import PcbLayerKindMapping
from .altium_pcb_property_helpers import parse_pcb_int_property
from .altium_pcb_text_codec import (
    decode_pcb_ansi,
    decode_pcb_code_unit_list,
    decode_pcb_record,
    encode_pcb_ansi,
    encode_pcb_code_unit_list,
    encode_pcb_record,
)


def _parse_pipe_properties(body: str) -> dict[str, str]:
    return {
        key: value
        for part in body.split("|")
        if "=" in part
        for key, value in [part.split("=", 1)]
    }


def _decode_ascii_codes(text: str) -> str:
    """Decode a list of UTF-16 code units, keeping a malformed list as stored."""
    if not text:
        return ""
    decoded = decode_pcb_code_unit_list(text.strip(","))
    return text if decoded is None else decoded


def _encode_ascii_codes(text: str) -> str:
    return encode_pcb_code_unit_list(text) if text else ""


@dataclass(frozen=True)
class PcbLibCountHeader:
    count: int

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibCountHeader":
        if len(data) != 4:
            raise ValueError("Invalid count header stream")
        return cls(count=struct.unpack("<I", data)[0])

    @classmethod
    def zero(cls) -> "PcbLibCountHeader":
        return cls(count=0)

    @classmethod
    def one(cls) -> "PcbLibCountHeader":
        return cls(count=1)

    def to_bytes(self) -> bytes:
        return struct.pack("<I", self.count)


def _read_file_header_pascal(data: bytes, offset: int) -> tuple[str, int]:
    """The u32 length and Pascal string at ``offset``, clamped to the data."""
    if offset + 5 > len(data):
        return "", len(data)
    declared = struct.unpack_from("<I", data, offset)[0]
    pascal_len = data[offset + 4]
    text = decode_pcb_ansi(data[offset + 5 : offset + 5 + pascal_len])
    return text, offset + 5 + declared


def file_header_cut_inside_field(data: bytes) -> bool:
    """
    Whether a PcbLib FileHeader ends inside one of its fields.

    Altium opens a library whose FileHeader stops after the file id or the
    version (44 corpus libraries) with all of its footprints, but one whose
    magic string is cut short opens with no footprints (probe run
    20260928T184700-reader-probes-pcblib; issue 134 audit PY_PCBLIB-036).
    """
    offset = 0
    for size in _file_header_field_sizes(data):
        remaining = len(data) - offset
        if remaining <= 0:
            return False
        if remaining < size:
            return True
        offset += size
    return False


def _file_header_field_sizes(data: bytes) -> list[int]:
    """The byte sizes of the file id, version, and magic fields, in order."""
    sizes: list[int] = []
    offset = 0
    for field in ("file_id", "version", "magic"):
        if field == "version":
            sizes.append(8)
            offset += 8
            continue
        declared = (
            struct.unpack_from("<I", data, offset)[0] if offset + 4 <= len(data) else 0
        )
        sizes.append(5 + declared)
        offset += 5 + declared
    return sizes


@dataclass(frozen=True)
class PcbLibFileHeader:
    file_id: str
    version: float
    magic: str

    @classmethod
    def default(cls, magic: str) -> "PcbLibFileHeader":
        return cls(
            file_id="PCB 6.0 Binary Library File",
            version=5.01,
            magic=magic,
        )

    @classmethod
    def random_default(cls) -> "PcbLibFileHeader":
        return cls.default("".join(random.choices(string.ascii_uppercase, k=8)))

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibFileHeader":
        """
        Read the fields a FileHeader stream holds.

        Altium opens libraries whose FileHeader stops after the file id or
        after the version double (44 corpus PcbLibs), so a missing field reads
        as empty or zero rather than refusing the library (issue 134).
        """
        file_id, offset = _read_file_header_pascal(data, 0)
        version = (
            struct.unpack_from("<d", data, offset)[0]
            if offset + 8 <= len(data)
            else 0.0
        )
        magic, _ = _read_file_header_pascal(data, offset + 8)
        return cls(file_id=file_id, version=version, magic=magic)

    def to_bytes(self) -> bytes:
        file_id_bytes = encode_pcb_ansi(self.file_id)
        magic_bytes = encode_pcb_ansi(self.magic)
        buf = bytearray()
        buf.extend(struct.pack("<I", len(file_id_bytes)))
        buf.append(len(file_id_bytes))
        buf.extend(file_id_bytes)
        buf.extend(struct.pack("<d", self.version))
        buf.extend(struct.pack("<I", len(magic_bytes)))
        buf.append(len(magic_bytes))
        buf.extend(magic_bytes)
        return bytes(buf)


@dataclass(frozen=True)
class PcbLibComponentParamsTocEntry:
    name: str
    pad_count: int
    height: str
    description: str

    @classmethod
    def from_text(cls, text: str) -> "PcbLibComponentParamsTocEntry":
        return cls.from_bytes(encode_pcb_ansi(text))

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibComponentParamsTocEntry":
        """Read one entry as Altium does (``UNICODE__`` rule of the PCB codec)."""
        values = decode_pcb_record(data)
        return cls(
            name=values.get("Name", ""),
            pad_count=parse_pcb_int_property(values, "Pad Count"),
            height=values.get("Height", ""),
            description=values.get("Description", "").rstrip("\r\n"),
        )

    def to_text(self) -> str:
        return decode_pcb_ansi(self.to_bytes())

    def to_bytes(self) -> bytes:
        """Altium's entry form: no leading pipe, CRLF after the description."""
        fields = {
            "Name": self.name,
            "Pad Count": str(self.pad_count),
            "Height": self.height,
            "Description": f"{self.description}\r\n",
        }
        return encode_pcb_record(fields, leading_pipe=False) + b"\x00"


@dataclass(frozen=True)
class PcbLibComponentParamsToc:
    entries: tuple[PcbLibComponentParamsTocEntry, ...]

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibComponentParamsToc":
        """
        Read the entries, the last one from the bytes present when it runs
        past the stream, as every PCB text section is read (Appz #739).
        """
        entries: list[PcbLibComponentParamsTocEntry] = []
        offset = 0
        while offset + 4 <= len(data):
            chunk_len = struct.unpack("<I", data[offset : offset + 4])[0]
            offset += 4
            chunk = data[offset : offset + chunk_len]
            offset += chunk_len
            entries.append(PcbLibComponentParamsTocEntry.from_bytes(chunk))
        return cls(entries=tuple(entries))

    def to_bytes(self) -> bytes:
        buf = bytearray()
        for entry in self.entries:
            text_bytes = entry.to_bytes()
            buf.extend(struct.pack("<I", len(text_bytes)))
            buf.extend(text_bytes)
        return bytes(buf)


@dataclass(frozen=True)
class PcbLibPadViaLibrary:
    library_id: uuid.UUID
    library_name: str = "<Local>"
    display_units: int = 1

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibPadViaLibrary":
        """
        Read the pad/via library record.

        No Altium evidence refuses a library over these fields (issue 134
        audit PY_PCBLIB-039): a LIBRARYID that is not a GUID reads as a new
        GUID, as a missing stream does, and DISPLAYUNITS that is not an
        integer reads as 1. An edited library keeps its stored stream.
        """
        values = _parse_pipe_properties(_extract_length_prefixed_ascii(data))
        guid_text = values.get("PADVIALIBRARY.LIBRARYID", "").strip("{}")
        try:
            library_id = uuid.UUID(guid_text)
        except ValueError:
            library_id = uuid.uuid4()
        try:
            display_units = int(values.get("PADVIALIBRARY.DISPLAYUNITS", "1"))
        except ValueError:
            display_units = 1
        return cls(
            library_id=library_id,
            library_name=values.get("PADVIALIBRARY.LIBRARYNAME", "<Local>"),
            display_units=display_units,
        )

    def to_bytes(self) -> bytes:
        body = (
            f"|PADVIALIBRARY.LIBRARYID={{{str(self.library_id).upper()}}}"
            f"|PADVIALIBRARY.LIBRARYNAME={self.library_name}"
            f"|PADVIALIBRARY.DISPLAYUNITS={self.display_units}\x00"
        )
        return _build_length_prefixed_ascii(body)


@dataclass(frozen=True)
class PcbLibLayerKindMapping(PcbLayerKindMapping):
    """PcbLib wrapper for the shared layer-kind mapping codec."""


@dataclass(frozen=True)
class PcbLibFileVersionInfoEntry:
    version_name: str
    forward_message: str
    backward_message: str


@dataclass(frozen=True)
class PcbLibFileVersionInfo:
    entries: tuple[PcbLibFileVersionInfoEntry, ...]

    @classmethod
    def default(cls) -> "PcbLibFileVersionInfo":
        return cls(
            entries=(
                PcbLibFileVersionInfoEntry(
                    version_name="Winter 09",
                    forward_message="",
                    backward_message=(
                        "<b>CAUTION</b> - Vias support varying diameters across "
                        "layerstack. If this feature is used in design, extra values will be discarded."
                    ),
                ),
                PcbLibFileVersionInfoEntry(
                    version_name="Winter 09",
                    forward_message="",
                    backward_message=(
                        "<b>CAUTION</b> - File may contain pads with hole offsets. "
                        "Hole offset information will be discarded."
                    ),
                ),
                PcbLibFileVersionInfoEntry(
                    version_name="Winter 09",
                    forward_message="",
                    backward_message=(
                        "<b>CAUTION</b> - 3D models now support texturing."
                        "If used in design these textures will be discarded."
                    ),
                ),
                PcbLibFileVersionInfoEntry(
                    version_name="Summer 09",
                    forward_message="",
                    backward_message=(
                        "<b>CAUTION</b> - Support was added for 32 Mechanical Layers. "
                        "Objects on mechanical layers beyond 16 have been moved to Mechanical Layer 16."
                    ),
                ),
                PcbLibFileVersionInfoEntry(
                    version_name="Release 10",
                    forward_message="",
                    backward_message=(
                        "<b>CAUTION</b> - New Custom Grids and Guides were introduced. "
                        "Be aware that your design might contain Custom Grids and Guides that cannot "
                        "be read in previous versions. "
                    ),
                ),
            )
        )

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibFileVersionInfo":
        # A missing or unreadable COUNT reads as no entries (readers never
        # refuse; `AltiumPcbLib.file_version_info` reports why).
        info = decode_file_version_info(data)
        return cls(
            entries=tuple(
                PcbLibFileVersionInfoEntry(
                    version_name=change.version_introduced,
                    forward_message=change.forward_message,
                    backward_message=change.backward_message,
                )
                for change in info.changes
            )
        )

    def to_bytes(self) -> bytes:
        parts = [f"COUNT={len(self.entries)}"]
        for index, entry in enumerate(self.entries):
            parts.append(f"VER{index}={_encode_ascii_codes(entry.version_name)}")
            parts.append(f"FWDMSG{index}={_encode_ascii_codes(entry.forward_message)}")
            parts.append(f"BKMSG{index}={_encode_ascii_codes(entry.backward_message)}")
        return _build_length_prefixed_ascii("|" + "|".join(parts) + "\x00")


@dataclass(frozen=True)
class PcbLibSectionKeyEntry:
    full_name: str
    ole_key: str


@dataclass(frozen=True)
class PcbLibSectionKeys:
    entries: tuple[PcbLibSectionKeyEntry, ...]

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbLibSectionKeys":
        if len(data) < 4:
            return cls(entries=())
        count = struct.unpack("<I", data[0:4])[0]
        offset = 4
        entries: list[PcbLibSectionKeyEntry] = []
        # A truncated SectionKeys stream keeps the entries read before the
        # cut; Altium loads every footprint of such a library (probe run
        # 20260928T184700-reader-probes-pcblib; issue 134 audit PY_PCBLIB-032).
        for _ in range(count):
            full_name, offset = cls._read_pascal_subrecord(data, offset)
            ole_key, offset = cls._read_pascal_subrecord(data, offset)
            if full_name is None or ole_key is None:
                break
            entries.append(PcbLibSectionKeyEntry(full_name=full_name, ole_key=ole_key))
        return cls(entries=tuple(entries))

    @staticmethod
    def _read_pascal_subrecord(data: bytes, offset: int) -> tuple[str | None, int]:
        if offset + 4 > len(data):
            return None, offset
        sr_len = struct.unpack("<I", data[offset : offset + 4])[0]
        offset += 4
        if offset + sr_len > len(data):
            return None, offset
        if sr_len == 0:
            # A zero-length entry is an empty name; no Altium evidence
            # refuses the library over it (issue 134 audit PY_PCBLIB-033).
            return "", offset
        pascal_len = data[offset]
        value = decode_pcb_ansi(data[offset + 1 : offset + 1 + pascal_len])
        return value, offset + sr_len

    def to_bytes(self) -> bytes:
        buf = bytearray()
        buf.extend(struct.pack("<I", len(self.entries)))
        for entry in self.entries:
            buf.extend(self._build_pascal_subrecord(entry.full_name))
            buf.extend(self._build_pascal_subrecord(entry.ole_key))
        return bytes(buf)

    @staticmethod
    def _build_pascal_subrecord(text: str) -> bytes:
        encoded = encode_pcb_ansi(text)
        subrecord = bytearray([len(encoded)]) + encoded
        return struct.pack("<I", len(subrecord)) + subrecord

    def to_mapping(self) -> dict[str, str]:
        return {entry.full_name: entry.ole_key for entry in self.entries}
