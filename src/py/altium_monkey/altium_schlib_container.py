"""Private helpers for reading and writing the SchLib container."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import Final, Protocol, cast

from .altium_sch_auxiliary_codec import _row_length, _try_parse_managed_i32
from .altium_utilities import (
    SchematicRecord,
    add_schematic_record_field,
    decode_byte_array,
    read_till_pairs,
    schematic_field_key,
    schematic_parameter_list,
    set_schematic_read_patch,
    sidecar_field_names,
)
from .altium_serializer import sanitize_stream_name
from .altium_text_codec import decode_altium_ansi

SCHLIB_V5_HEADER: Final = (
    "Protel for Windows - Schematic Library Editor Binary File Version 5.0"
)
_UTF8_PREFIX: Final = "%UTF8%"


# The record codes Altium's object by binary code internal creation creates an
# object for (ADDevelop 26.9.1.9); 132 to 135 also need the Electronics System
# Design feature. For any other code it returns null.
ALTIUM_OBJECT_CODES: Final = frozenset(
    (*range(1, 19), 22, 23, *range(25, 31), 32, 33, 34, 37, 39, *range(41, 49))
    + (*range(106, 127), *range(128, 139), *range(140, 147))
    + (209, 210, 211, 215, 216, 217, 218, 220, 221, 222, 223, 225, 226, 240, 241)
)


class SchLibContainerError(ValueError):
    """Structured failure while validating a SchLib container boundary."""

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        stream: str | None = None,
        record_index: int | None = None,
        byte_offset: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.stream = stream
        self.record_index = record_index
        self.byte_offset = byte_offset


@dataclass(frozen=True, slots=True)
class _SchJsonLimits:
    """
    Bounds on Monkey's own schematic JSON input. They apply to JSON
    ingress only; Altium files are read without size or count limits, as
    Altium reads them.
    """

    max_json_input_bytes: int = 536_870_912
    max_json_recursion_depth: int = 128
    max_records_per_stream: int = 1_000_000
    max_total_records_per_document: int = 1_000_000
    max_record_bytes: int = 16_777_215
    max_total_field_pairs_per_document: int = 3_000_000
    max_total_decompressed_blob_bytes: int = 536_870_912

    def validate(self) -> _SchJsonLimits:
        defaults = type(self)()
        for field_name in self.__dataclass_fields__:
            value = getattr(self, field_name)
            reviewed = getattr(defaults, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SchLibContainerError(
                    "limit", f"{field_name} must be a nonnegative integer"
                )
            if value > reviewed:
                raise SchLibContainerError(
                    "limit",
                    f"{field_name} exceeds reviewed maximum {reviewed}",
                )
        return self


@dataclass(frozen=True, slots=True)
class _SectionKeys:
    by_libref: dict[str, str]


@dataclass(frozen=True, slots=True)
class _SymbolStorage:
    storage_key: str
    libref: str


@dataclass(frozen=True, slots=True)
class _SymbolPlan:
    entries: tuple[_SymbolStorage, ...]
    header_coherent: bool


class _OleReader(Protocol):
    def listdir(
        self, streams: bool = True, storages: bool = False
    ) -> list[list[str]]: ...

    def openstream(self, path: str | list[str]) -> bytes: ...


def _parse_i32(value: object, field: str, *, stream: str) -> int:
    text = str(value)
    if re.fullmatch(r"[+-]?[0-9]+", text) is None:
        raise SchLibContainerError(
            "malformed", f"{field} is not an ASCII integer", stream=stream
        )
    parsed = int(text)
    if not -(1 << 31) <= parsed <= (1 << 31) - 1:
        raise SchLibContainerError(
            "overflow", f"{field} exceeds signed i32", stream=stream
        )
    return parsed


def _read_int(value: object | None) -> int:
    """Altium's integer read: int.TryParse of the stored text, else 0."""
    if value is None:
        return 0
    parsed = _try_parse_managed_i32(str(value))
    return 0 if parsed is None else parsed


def _instruction(value: object | None, stream: str) -> int:
    """
    A RECORD value as Altium's byte read reads it.

    int.TryParse of the stored text, else 0; the result goes through
    Convert.ToByte, which throws outside 0..255, so Altium refuses such a
    file.
    """
    number = _read_int(value)
    if not 0 <= number <= 0xFF:
        raise SchLibContainerError(
            "malformed",
            f"RECORD value {number} is outside 0..255 (Convert.ToByte)",
            stream=stream,
        )
    return number


def _record_instruction(record: dict[str, object], stream: str) -> int:
    """
    The instruction Altium's instruction import reads from a record: a binary
    record's first byte, or a text record's RECORD (see `_instruction`).
    """
    if record.get("__BINARY_RECORD__"):
        instruction = record.get("RECORD")
        if instruction is None:
            # An empty binary record leaves binaryBuffer empty, and
            # The byte read of Altium's instruction import throws on its size check.
            raise SchLibContainerError(
                "truncated", "binary record has no body", stream=stream
            )
        return int(cast(int, instruction))
    return _instruction(_parameter_value(record, "RECORD"), stream)


def _parameter_value(record: dict[str, object], field: str) -> object | None:
    """
    A field's value in the parameter list Altium builds from a text record.

    Altium's %UTF8% field read lets a ``%UTF8%`` pair replace its field's
    entry (the last such pair wins), so Altium's instruction import reads a
    ``%UTF8%RECORD`` value when the record has one; otherwise the field's
    first value ignoring case.
    """
    target = field.casefold()
    sidecars = [
        value
        for key, value in record.items()
        if key.startswith(_UTF8_PREFIX)
        and key[len(_UTF8_PREFIX) :].strip().casefold() == target
    ]
    if sidecars:
        return sidecars[-1]
    return _casefold_value(record, field)


def _casefold_value(record: dict[str, object], field: str) -> object | None:
    """The first value of ``field`` ignoring case, as Altium's parameter list reads it."""
    target = field.casefold()
    return next(
        (value for key, value in record.items() if key.casefold() == target), None
    )


def _fold_record(record: dict[str, object]) -> dict[str, object]:
    return {schematic_field_key(key): value for key, value in record.items()}


def _parse_instruction_stream(
    data: bytes,
    stream: str,
    *,
    frames: list[bytes] | None = None,
) -> list[dict[str, object]]:
    """
    Decode a stream's records as Altium's record reader reads
    them; ``frames``, when given, receives each record's stored bytes
    (length prefix included) in the same order.
    """
    reader = _LineReader(data, stream)
    records: list[dict[str, object]] = []
    while (line := reader.next_line()) is not None:
        mode, payload, encoded_length, frame = line
        if frames is not None:
            frames.append(frame)
        if mode == 1:
            records.append(
                {
                    "RECORD": payload[0] if payload else None,
                    "__BINARY_RECORD__": True,
                    "__BINARY_DATA__": payload,
                    "__ORIGINAL_LENGTH_BYTES__": encoded_length.to_bytes(4, "little"),
                }
            )
            continue
        records.append(_decode_text_record(payload))
    return records


class _LineReader:
    """
    Altium's record reader over one stream.

    Altium's record line reader reads a record's length word and payload with
    OpenMcdf.CFStream.IterativeRead, which stops at the stream end, into a
    reused buffer (1024 zero bytes at first, a zeroed ``num + 1`` bytes when
    a record needs more; ``loadBuffer[num] = 0``). A record that runs past
    the stream end is parsed from the bytes present and the buffer's stale
    bytes at the offsets that are missing, and 1 to 3 bytes left for a
    length word read as a text record with no fields. Altium probe run
    20260928T192143-reader-probes-sch opened every such file (a_data_stray2,
    a_data_lenword_cut2, a_data_payload_cut1, a_data_noimpl_comment_cut5,
    p_fh_last_cut10). Altium's buffer is shared by every stream the reader
    opens; Monkey starts each stream from zeros, which matches the probes
    for a stream's own records only.
    """

    def __init__(self, data: bytes, stream: str) -> None:
        self.data = data
        self.stream = stream
        self.offset = 0
        self.buffer = bytearray(1024)

    def next_line(self) -> tuple[int, bytes, int, bytes] | None:
        """The next record's mode, payload, length word and stored bytes."""
        data, start = self.data, self.offset
        if start >= len(data):
            return None
        if len(data) - start < 4:
            self.offset = len(data)
            return 0, b"", 0, data[start:]
        encoded_length = struct.unpack_from("<I", data, start)[0]
        # The mode is the length's high byte; mode 1 is binary and every other
        # mode is text. A zero-length record is an empty text record.
        mode = 1 if encoded_length >> 24 == 1 else 0
        length = _row_length(data, start, encoded_length)
        present = data[start + 4 : start + 4 + length]
        # The length word is read into the buffer first, then the payload.
        self.buffer[:4] = data[start : start + 4]
        if length + 1 > len(self.buffer):
            self.buffer = bytearray(length + 1)
        self.buffer[: len(present)] = present
        self.buffer[length] = 0
        self.offset = min(start + 4 + length, len(data))
        return (
            mode,
            bytes(self.buffer[:length]),
            encoded_length,
            data[start : self.offset],
        )


def _text_record_body(payload: bytes) -> bytes:
    """
    The bytes Altium parses from a text record's payload.

    Altium's plain wide field read and the %UTF8% field read read through the pair
    reader, which stops at dataLength - 1: the last payload byte is the terminator
    whatever its value, and a NUL before it is an ordinary character.
    """
    return payload[:-1]


def _count_record_frames(data: bytes) -> int:
    """
    Count the records Altium's record line reader reads from a stream, a record cut by
    the stream end and 1 to 3 bytes left for a length word each counting as one (see
    `_LineReader`).
    """
    count = 0
    offset = 0
    while offset < len(data):
        count += 1
        if len(data) - offset < 4:
            break
        encoded_length = struct.unpack_from("<I", data, offset)[0]
        offset += 4 + _row_length(data, offset, encoded_length)
    return count


def _record_reading(record: dict[str, object]) -> frozenset[tuple[str, object]]:
    """What Altium reads from a record: a binary record's bytes, or a text
    record's parameter list (`schematic_parameter_list`)."""
    if record.get("__BINARY_RECORD__"):
        return frozenset(record.items())
    return frozenset(schematic_parameter_list(record).items())


class _StoredRecords:
    """
    A stream's records as stored, to write back each record that reads the same.

    Monkey's reader keeps a record's values, not its bytes, and several byte
    spellings read the same (older writers' framing and escapes, repeated
    keys, pairs without a %UTF8% companion). A record Monkey would encode
    differently but that reads the same as a stored record is written with
    the stored bytes, so an unchanged record keeps its bytes. A record that
    reads differently is written as encoded.
    """

    def __init__(self, records: list[dict[str, object]], frames: list[bytes]) -> None:
        self._records = records
        self._frames = frames
        self._by_reading: dict[frozenset[tuple[str, object]], bytes] | None = None

    def frame_for(self, index: int, record: dict[str, object], encoded: bytes) -> bytes:
        if index < len(self._records):
            stored = self._records[index]
            if stored == record or _record_reading(stored) == _record_reading(record):
                return self._frames[index]
        return self._lookup().get(_record_reading(record), encoded)

    def _lookup(self) -> dict[frozenset[tuple[str, object]], bytes]:
        if self._by_reading is None:
            self._by_reading = {}
            for record, frame in zip(self._records, self._frames, strict=True):
                self._by_reading.setdefault(_record_reading(record), frame)
        return self._by_reading


def _reuse_stored_records(source: bytes, candidate: bytes, stream: str) -> bytes:
    """
    Return ``candidate`` with each record that reads the same as a record of
    ``source`` replaced by that record's stored bytes (see `_StoredRecords`).
    """
    if source == candidate:
        return candidate
    source_frames: list[bytes] = []
    source_records = _parse_instruction_stream(source, stream, frames=source_frames)
    candidate_frames: list[bytes] = []
    candidate_records = _parse_instruction_stream(
        candidate, stream, frames=candidate_frames
    )
    stored = _StoredRecords(source_records, source_frames)
    return b"".join(
        stored.frame_for(index, record, frame)
        for index, (record, frame) in enumerate(
            zip(candidate_records, candidate_frames, strict=True)
        )
    )


def _decode_text_record(payload: bytes) -> dict[str, object]:
    body = _text_record_body(payload)
    raw_pairs = read_till_pairs(body)
    named = [pair for pair in raw_pairs if pair is not None]
    shadowed = sidecar_field_names(named) if b"%UTF8%" in body else frozenset()
    result = SchematicRecord()
    folded: dict[str, object] = {}
    empty_pair_count = 0
    for raw_pair in raw_pairs:
        if raw_pair is None:
            key = f"UNHANDLED{empty_pair_count}"
            empty_pair_count += 1
            result[key] = ""
            folded[key.casefold()] = ""
            continue
        key, value = _decode_field_pair(raw_pair, shadowed)
        add_schematic_record_field(result, folded, key, value)
    set_schematic_read_patch(result, body)
    return result


def _decode_field_pair(raw_pair: bytes, shadowed: frozenset[bytes]) -> tuple[str, str]:
    if raw_pair.isascii():
        key, _, value = raw_pair.decode("ascii").partition("=")
        return key, value
    raw_key, _, raw_value = raw_pair.partition(b"=")
    # Every pair decodes: Altium's reading maps each byte to a character. A
    # name read to the end of the record has no '=' and an empty value.
    decoded = decode_byte_array(
        raw_key + b"=" + raw_value,
        shadowed=bool(shadowed) and raw_key.upper() in shadowed,
    )
    key, value = decoded.split("=", 1)
    return key, value


def _snapshot_container(ole: _OleReader) -> tuple[dict[str, bytes], tuple[str, ...]]:
    stream_paths = ole.listdir(streams=True, storages=False)
    storage_paths = ole.listdir(streams=False, storages=True)
    # A stream whose directory size differs from its sector chain reads as
    # the bytes the chain holds; the importer reads only its records (probe
    # run 20260928T192143-reader-probes-sch: a_fileheader_size_plus64,
    # a_data_size_plus64).
    streams = {"/".join(path): ole.openstream(path) for path in stream_paths}
    return streams, tuple("/".join(path) for path in storage_paths)


def _first_header_record(data: bytes, stream: str) -> dict[str, object]:
    """
    The one record Altium reads from a header stream: the first record, or
    an empty record when the stream has none (Altium's record reader at the
    stream end). Later records are never read. RECORD is
    read through Altium's instruction import (see `_instruction`) and nothing else is
    checked.
    """
    records = _parse_instruction_stream(data, stream)
    if not records:
        return SchematicRecord()
    record = records[0]
    if record.get("__BINARY_RECORD__"):
        # Not implemented: Altium reads a binary header record's fields in
        # binary through the same Import_* calls and refuses only a read past
        # the record (probe run 20260928T192143-reader-probes-sch:
        # a_fileheader_binary_padded opened, a_fileheader_binary refused).
        # Monkey has no binary reader for the FileHeader field sequence
        # (Altium's library import, Altium's library import
        # and Altium's font table import) or LibAdditional and refuses it.
        raise SchLibContainerError(
            "malformed", f"{stream} first record is binary", stream=stream
        )
    _instruction(_casefold_value(record, "RECORD"), stream)
    return record


def _is_file_kind_header(header: dict[str, object], expected: str) -> bool:
    """
    Whether a header record's HEADER is ``expected`` as
    Altium's file kind from file name lookup compares it: string.Equals with
    StringComparison.OrdinalIgnoreCase, which compares each character's simple
    uppercase (``expected`` is ASCII, so an expanding uppercase never matches).
    """
    value = _casefold_value(header, "HEADER")
    text = "" if value is None else str(value)
    return len(text) == len(expected) and all(
        char.upper() == want.upper() for char, want in zip(text, expected)
    )


def _parse_file_header(data: bytes) -> dict[str, object]:
    """
    The FileHeader record as Altium reads it. Altium's library load reads the
    file only when Altium's file kind from file name lookup finds the V5
    library HEADER, compared ignoring case; any other HEADER loads nothing.
    Altium's library import then reads Weight and MinorVersion
    but checks neither.
    """
    header = _first_header_record(data, "FileHeader")
    if not _is_file_kind_header(header, SCHLIB_V5_HEADER):
        raise SchLibContainerError(
            "unsupported",
            "FileHeader HEADER is not the SchLib V5 file kind",
            stream="FileHeader",
        )
    return header


def _parse_section_keys(data: bytes | None) -> _SectionKeys:
    """SectionKeys as Altium's component section key list.Load reads them."""
    if data is None:
        return _SectionKeys({})
    records = _parse_instruction_stream(data, "SectionKeys")
    if records and records[0].get("__BINARY_RECORD__"):
        return _binary_section_keys(cast(bytes, records[0]["__BINARY_DATA__"]))
    record = _first_header_record(data, "SectionKeys")
    folded_record = _fold_record(record)
    count = _section_key_count(folded_record)
    return _SectionKeys(_section_key_entries(folded_record, count))


def _binary_section_keys(payload: bytes) -> _SectionKeys:
    """
    A binary SectionKeys record, read as Altium's component section key list.Load
    reads it in binary mode: the RECORD byte, an int32 KeyCount, then each
    LibRef and SectionKey as a length byte and ANSI bytes; a read past the
    record throws (Altium's binary field read). Probe run
    20260928T192143-reader-probes-sch: k_sectionkeys_binary_wellformed opened
    unchanged, k_sectionkeys_binary_flipped refused.
    """
    reader = _BinaryFieldReader(payload, "SectionKeys")
    reader.take(1)
    count = struct.unpack("<i", reader.take(4))[0]
    by_libref: dict[str, str] = {}
    for _ in range(count):
        libref = reader.pascal_string()
        section_key = reader.pascal_string()
        by_libref.setdefault(libref, section_key)
    return _SectionKeys(by_libref)


class _BinaryFieldReader:
    """Binary-mode field reads (Altium's binary field read with its size check)."""

    def __init__(self, payload: bytes, stream: str) -> None:
        self.payload = payload
        self.stream = stream
        self.offset = 0

    def take(self, size: int) -> bytes:
        end = self.offset + size
        if end > len(self.payload):
            raise SchLibContainerError(
                "truncated",
                "binary field runs past its record",
                stream=self.stream,
                byte_offset=self.offset,
            )
        field = self.payload[self.offset : end]
        self.offset = end
        return field

    def pascal_string(self) -> str:
        """Altium's string read: a length byte, then ANSI bytes."""
        return decode_altium_ansi(self.take(self.take(1)[0]))


def _section_key_count(record: dict[str, object]) -> int:
    """KeyCount through the integer read; a negative count reads no entries."""
    return max(_read_int(record.get("keycount")), 0)


def _section_key_entries(
    folded_record: dict[str, object], count: int
) -> dict[str, str]:
    """
    Map each LibRef to its SectionKey as Altium's component section key list.Load
    does: a missing field reads as empty text, the first entry for a LibRef
    wins, and nothing is validated. A SectionKey names its storage through
    Altium's storage-name fix (`sanitize_stream_name`) when it is used.
    """
    by_libref: dict[str, str] = {}
    for index in range(count):
        libref = _folded_dynamic_text(folded_record, f"LibRef{index}")
        section_key = _folded_dynamic_text(folded_record, f"SectionKey{index}")
        by_libref.setdefault(libref, section_key)
    return by_libref


def _folded_dynamic_text(folded_record: dict[str, object], field: str) -> str:
    utf8_value = folded_record.get(schematic_field_key(f"%UTF8%{field}"))
    value = (
        utf8_value if utf8_value is not None else folded_record.get(field.casefold())
    )
    return "" if value is None else str(value)


def _section_key_storage(section_key: str) -> str:
    """The storage a SectionKey names (Altium's storage-name fix)."""
    return sanitize_stream_name(section_key).casefold()


def _require_distinct_storage_names(storages: tuple[str, ...]) -> None:
    """
    Refuse sibling storages whose names OpenMcdf treats as one entry.

    OpenMcdf CompoundFile.DoLoadChildren inserts each sibling into an RbTree
    ordered by DirectoryEntry.CompareTo (name length, then each character's
    char.ToUpperInvariant), and RbTree.Insert throws
    RbTreeDuplicatedItemException for two entries that compare equal.
    """
    keys = {
        "".join(char.upper() if len(char.upper()) == 1 else char for char in name)
        for name in storages
    }
    if len(keys) != len(storages):
        raise SchLibContainerError(
            "duplicate", "symbol storage keys collide case-insensitively"
        )


def _header_symbol_order(
    header: dict[str, object],
    section_keys: _SectionKeys,
    discovered: tuple[str, ...],
) -> _SymbolPlan:
    """
    The order symbols load in.

    Altium's base warehouse reader loads every storage that holds
    a Data stream and does not read the FileHeader symbol table, so no table
    field is checked. When the table names exactly the discovered storages,
    its order is kept; otherwise the storages load in directory order.
    """
    _require_distinct_storage_names(discovered)
    discovered_by_fold: dict[str, str] = {}
    for name in discovered:
        discovered_by_fold.setdefault(name.casefold(), name)
    header_entries = _mapped_header_entries(
        _fold_record(header), section_keys, discovered_by_fold
    )
    if len(discovered_by_fold) == len(discovered) and _is_exact_permutation(
        header_entries, discovered_by_fold
    ):
        return _SymbolPlan(header_entries or (), True)
    reverse_section_keys = {
        _section_key_storage(key): libref
        for libref, key in section_keys.by_libref.items()
    }
    return _SymbolPlan(
        tuple(
            _SymbolStorage(name, reverse_section_keys.get(name.casefold(), name))
            for name in discovered
        ),
        False,
    )


def _mapped_header_entries(
    folded_header: dict[str, object],
    section_keys: _SectionKeys,
    discovered_by_fold: dict[str, str],
) -> tuple[_SymbolStorage, ...] | None:
    raw_count = folded_header.get("compcount")
    count = _read_int(raw_count)
    if raw_count is None or count <= 0:
        return None
    entries: list[_SymbolStorage] = []
    for index in range(count):
        entry = _mapped_header_entry(
            folded_header, index, section_keys, discovered_by_fold
        )
        if entry is None:
            return None
        entries.append(entry)
    return tuple(entries)


def _mapped_header_entry(
    folded_header: dict[str, object],
    index: int,
    section_keys: _SectionKeys,
    discovered_by_fold: dict[str, str],
) -> _SymbolStorage | None:
    libref = _folded_dynamic_text(folded_header, f"LibRef{index}")
    if not libref:
        return None
    # Altium's component section key, then its name fix for the storage.
    mapped = section_keys.by_libref.get(libref, libref)
    storage = discovered_by_fold.get(_section_key_storage(mapped))
    return _SymbolStorage(storage, libref) if storage is not None else None


def _is_exact_permutation(
    entries: tuple[_SymbolStorage, ...] | None,
    discovered_by_fold: dict[str, str],
) -> bool:
    if entries is None or len(entries) != len(discovered_by_fold):
        return False
    return {entry.storage_key.casefold() for entry in entries} == set(
        discovered_by_fold
    )
