"""Encode and decode framed schematic auxiliary streams."""

from __future__ import annotations

import re
import struct
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from .altium_sch_compact_acp import decode_compact_acp, encode_compact_acp


AuxiliaryErrorKind = Literal[
    "decode", "decompression", "limit", "malformed", "truncated"
]


class SchAuxiliaryStreamError(ValueError):
    """An auxiliary stream Altium's reader refuses, or an entry Monkey cannot write."""

    def __init__(self, kind: AuxiliaryErrorKind, offset: int, reason: str) -> None:
        self.kind = kind
        self.offset = offset
        self.reason = reason
        super().__init__(f"{kind} auxiliary stream error at offset {offset}: {reason}")


@dataclass(frozen=True)
class SchAuxiliaryEntry:
    """One decoded name and compressed payload record."""

    name: str
    data: bytes
    compressed_data: bytes
    binary_header: bytes
    offset: int


@dataclass(frozen=True)
class _ManagedAuxiliaryReadResult:
    """
    The rows Altium's reader takes from one auxiliary stream, and the mode
    Altium's schematic reader is left in (``exit_binary``: the last record read
    was binary), which the next stream read inherits when it is empty.
    """

    entries: tuple[SchAuxiliaryEntry, ...]
    declared_weight: int
    header_terminated: bool
    unread_suffix: bytes
    diagnostics: tuple[str, ...]
    exit_binary: bool = False


def _error(
    kind: AuxiliaryErrorKind, offset: int, reason: str
) -> SchAuxiliaryStreamError:
    return SchAuxiliaryStreamError(kind, offset, reason)


def _require_available(data: bytes, offset: int, size: int, field: str) -> None:
    if offset + size > len(data):
        available = max(len(data) - offset, 0)
        raise _error(
            "truncated",
            offset,
            f"{field} requires {size} bytes but only {available} remain",
        )


def _read_u32(data: bytes, offset: int, field: str) -> int:
    _require_available(data, offset, 4, field)
    return struct.unpack_from("<I", data, offset)[0]


# .NET 8 Stream.CopyTo rents ArrayPool<byte>.Shared.Rent(81920), which returns
# a 131072-byte array (SharedArrayPool bucket 13, 16 << 13), and reads into
# all of it.
_COPY_TO_CHUNK_BYTES = 131_072


def _decompress_zlib(compressed: bytes, *, offset: int) -> bytes:
    """
    Inflate one embedded object's data as Altium's binary read does
    (Ionic ZlibStream.CopyTo into a MemoryStream).

    Ionic.Zlib.ZlibBaseStream.Read returns 0 for the Read call that finds the
    input exhausted with Z_BUF_ERROR, dropping that call's output. Which
    InflateManager state reports it decides the result: input that ends in
    the two header bytes or the preset-dictionary id reads as empty; input
    that ends inside the deflate data keeps everything inflated
    (InflateBlocks.Flush turns Z_BUF_ERROR into Z_OK); deflate data complete
    with its Adler-32 missing or cut keeps only the whole CopyTo chunks read
    before the last call. After Z_STREAM_END the bytes left are never read.
    Any other inflate result throws ZlibException. Altium probe run
    20260928T192143-reader-probes-sch (a_ptd_zlib_cut3/4/10,
    i_storage_zlib_cut4, a_ptd_zlib_trailing2/4) agrees.
    """
    decoder = zlib.decompressobj()
    try:
        output = decoder.decompress(compressed)
    except zlib.error as exc:
        raise _error("decompression", offset, str(exc)) from exc
    if decoder.eof or not _deflate_data_complete(compressed[2:]):
        return output
    return output[: len(output) - len(output) % _COPY_TO_CHUNK_BYTES]


def _deflate_data_complete(deflate: bytes) -> bool:
    """Whether the raw deflate data after a zlib header reaches its last block."""
    raw = zlib.decompressobj(-15)
    try:
        raw.decompress(deflate)
    except zlib.error:
        return False
    return raw.eof


def decode_auxiliary_stream(
    data: bytes,
    *,
    expected_header: str,
) -> tuple[SchAuxiliaryEntry, ...]:
    """
    Decode the embedded objects Altium reads from one auxiliary stream.

    The rows are read as Altium's extended warehouse reader and
    Altium's pins extended data reader read them (see
    `_decode_managed_auxiliary_stream`); ``expected_header`` is not compared,
    as Altium does not compare HEADER.
    """
    return _decode_managed_auxiliary_stream(
        data, expected_header=expected_header
    ).entries


def _decode_managed_auxiliary_stream(
    data: bytes,
    *,
    expected_header: str,
    row_count: int | None = None,
    entry_binary: bool = False,
) -> _ManagedAuxiliaryReadResult:
    """
    Decode the rows Altium's reader takes from one auxiliary stream.

    Altium's extended warehouse reader and Altium's pins extended data reader read the
    header's RECORD, HEADER (never compared) and Weight, then Weight rows, loading each
    0xD0 binary row and skipping any other. ``row_count`` replaces Weight for a reader
    that takes a fixed number of rows (Altium's binary blocks data reader reads one, and
    no Weight). Rows after those are never read. ``entry_binary`` is the mode the
    serializer was left in by the record Altium read before this stream: Altium's record
    line reader returns at the end of an empty stream without reading, so an empty
    stream read in binary mode throws (the byte read's size check) and otherwise reads
    no rows (probe run 20260928T192143-reader-probes-sch: a_ptd_empty,
    v_ptd_empty_after_pinfrac).
    """
    if not data:
        _require_text_mode_at_stream_end(entry_binary, 0, 0)
        return _ManagedAuxiliaryReadResult(
            (), 0, False, b"", ("empty_stream",), exit_binary=entry_binary
        )
    header = _decode_managed_header(
        data, expected_header, read_weight=row_count is None
    )
    selected_count = max(header.weight if row_count is None else row_count, 0)
    rows = _ManagedRowReader(data, header.end, header.binary)
    for record_index in range(selected_count):
        if not rows.read_row(record_index):
            break
    diagnostics = list(header.diagnostics)
    unread_suffix = data[rows.cursor :]
    if unread_suffix:
        diagnostics.append("unread_suffix")
    return _ManagedAuxiliaryReadResult(
        entries=tuple(rows.entries),
        declared_weight=header.weight,
        header_terminated=header.terminated,
        unread_suffix=unread_suffix,
        diagnostics=tuple(diagnostics),
        exit_binary=rows.binary,
    )


class _ManagedRowReader:
    """The Weight rows of one stream, read one record line at a time, as Altium's record
    line reader reads them."""

    def __init__(self, data: bytes, cursor: int, binary: bool) -> None:
        self.data = data
        self.cursor = cursor
        self.binary = binary
        self.entries: list[SchAuxiliaryEntry] = []

    def read_row(self, record_index: int) -> bool:
        """Read one row; False when the stream has no more rows to give."""
        data, cursor = self.data, self.cursor
        if cursor >= len(data):
            # Rows Weight counts past the stream end are not read.
            return False
        if len(data) - cursor < 4:
            # Altium's record line reader reads the 1-3 bytes left with stale buffer
            # bytes as a text header whose record reads no instruction, so the row is
            # skipped (probe a_ptd_weight2_stray2).
            self.cursor = len(data)
            self.binary = False
            return True
        header_value = _read_u32(data, cursor, "record header")
        self.binary = header_value >> 24 == 0x01
        if self.binary and _row_length(data, cursor, header_value) == 0:
            # An empty binary row leaves binaryBuffer empty; the byte read's size check
            # throws (probe a_ptd_weight2_bodyless_binary_header).
            raise _error("truncated", cursor, "binary row has no body")
        if _is_skipped_managed_row(data, cursor):
            self.cursor = _skip_managed_row(data, cursor)
            return True
        entry, self.cursor = _decode_entry(data, cursor)
        self.entries.append(entry)
        return True


def _require_text_mode_at_stream_end(
    binary_mode: bool, offset: int, record_index: int
) -> None:
    """
    Check a row the managed reader asks for past the stream end.

    Altium's record reader returns at the stream end without
    resetting its mode. After the header or a text row (mode 0) the row reads
    instruction 0 and is skipped. After a binary row (mode 1),
    Altium's instruction import reads from the spent binary buffer and
    Altium's binary field read throws on its size check (num == size); the
    reader's try/finally does not catch it. Unresolved: a binary row whose
    bytes Altium did not all consume is instead read as stale instructions;
    Monkey refuses it the same way until the owner decides.
    """
    if binary_mode:
        raise _error(
            "truncated",
            offset,
            f"record {record_index} is read past the stream end in binary mode",
        )


def _is_skipped_managed_row(data: bytes, offset: int) -> bool:
    """
    Whether Altium's managed reader skips the row at ``offset``.

    Altium's pins extended data reader and the extended warehouse reader
    read each row with Altium's instruction import (BINARY) and load it only
    when argN is 208. A text-mode row (mode byte 0) reads argN as 0, the
    text-mode the byte read of a missing parameter, and a binary row reads its
    first byte, so any row that is not a binary 0xD0 row is skipped.
    """
    header_value = _read_u32(data, offset, "binary record header")
    if header_value >> 24 != 0x01:
        return True
    _require_available(data, offset + 4, 1, "binary record body")
    return data[offset + 4] != 0xD0


def _row_length(data: bytes, offset: int, header_value: int) -> int:
    """
    A row's payload length as Altium's record reader reads it.

    The length is the low 24 bits, except for a binary 0xD0 row whose whole
    32-bit value equals its name and data lengths plus six: FlushCurrent
    writes ``length | 0x1000000``, so a row of 16 MiB or more keeps every
    bit of its length.
    """
    name_offset = offset + 5
    is_embedded = name_offset < len(data) and data[offset + 4] == 0xD0
    if header_value >> 24 == 0x01 and is_embedded:
        name_length = data[name_offset]
        length_offset = name_offset + 1 + name_length
        if length_offset + 4 <= len(data):
            data_length = struct.unpack_from("<i", data, length_offset)[0]
            if header_value == data_length + name_length + 6:
                return header_value
    return header_value & 0x00FF_FFFF


def _skip_managed_row(data: bytes, offset: int) -> int:
    header_value = _read_u32(data, offset, "record header")
    record_length = _row_length(data, offset, header_value)
    # Altium's record reader reads the row with
    # OpenMcdf.CFStream.IterativeRead, which stops at the end of the stream.
    return min(offset + 4 + record_length, len(data))


def _first_managed_storage_entries(
    entries: tuple[SchAuxiliaryEntry, ...],
) -> tuple[SchAuxiliaryEntry, ...]:
    """Retain the first selected entry for each portable lowercased name."""
    selected: list[SchAuxiliaryEntry] = []
    names: set[str] = set()
    for entry in entries:
        folded = entry.name.lower()
        if folded in names:
            continue
        names.add(folded)
        selected.append(entry)
    return tuple(selected)


@dataclass(frozen=True)
class _ManagedHeader:
    end: int
    weight: int
    terminated: bool
    diagnostics: tuple[str, ...]
    binary: bool


def _decode_managed_header(
    data: bytes, expected_header: str, *, read_weight: bool = True
) -> _ManagedHeader:
    if len(data) < 4:
        # Altium's record line reader reads the 1-3 bytes with stale buffer bytes as a
        # text record that holds no fields: Weight reads 0 (probe a_ptd_2bytes).
        return _ManagedHeader(len(data), 0, False, ("header_truncated",), False)
    header_value = _read_u32(data, 0, "header length")
    if header_value >> 24 == 1:
        return _decode_binary_header(data, header_value, read_weight=read_weight)
    header_length = header_value & 0x00FF_FFFF
    payload = data[4 : 4 + header_length]
    terminated = bool(payload) and payload[-1] == 0
    diagnostics = [] if terminated else ["header_not_null_terminated"]
    if len(payload) < header_length:
        # The header runs past the stream end: Altium's record line reader parses the
        # bytes present with the rest of its buffer, and no row is left to read (probes
        # a_ptd_header_over10, a_ptd_cut_in_header). The buffer is taken as zeros here.
        diagnostics.append("header_past_stream_end")
        payload += bytes(header_length - len(payload))

    # Altium's wide field read reads to dataLength - 1: the final declared byte
    # is the terminator whatever its value, so a missing NUL cuts the final
    # Weight digit instead of exposing the physical count.
    semantic_payload = payload[:-1] if payload else b""
    pairs, header_diagnostics = _parse_managed_header_pairs(semantic_payload)
    diagnostics.extend(header_diagnostics)

    header = pairs.get("header")
    if header is None:
        diagnostics.append("missing_header")
    elif header != expected_header:
        diagnostics.append("header_name_mismatch")
    weight = _managed_weight(pairs, diagnostics)
    end = min(4 + header_length, len(data))
    return _ManagedHeader(end, weight, terminated, tuple(diagnostics), False)


def _decode_binary_header(
    data: bytes, header_value: int, *, read_weight: bool
) -> _ManagedHeader:
    """
    A mode-1 header, read through Altium's binary instruction import of RECORD (a
    byte), its string import of HEADER (a length byte and ANSI bytes) and
    its integer import of Weight (an int32); a read past the record throws
    (Altium's binary field read). Probes a_ptd_header_binary_named,
    a_ptd_header_binary_6b and p/i_storage_header_binary open and load their
    rows.
    """
    length = _row_length(data, 0, header_value)
    body = data[4 : 4 + length]
    name_length = _row_field(body, 1, 1, length, len(body))[0]
    _row_field(body, 2, name_length, length, len(body))
    weight = 0
    if read_weight:
        field = _row_field(body, 2 + name_length, 4, length, len(body))
        weight = struct.unpack("<i", field)[0]
    return _ManagedHeader(4 + length, weight, True, ("binary_header",), True)


def _managed_weight(pairs: Mapping[str, str], diagnostics: list[str]) -> int:
    weight_text = pairs.get("weight")
    if weight_text is None:
        diagnostics.append("missing_weight")
        return 0
    weight = _try_parse_managed_i32(weight_text)
    if weight is None:
        diagnostics.append("invalid_weight")
        return 0
    if weight < 0:
        diagnostics.append("negative_weight")
    return weight


def _parse_managed_header_pairs(body: bytes) -> tuple[dict[str, str], list[str]]:
    """
    The header's parameter list as Altium's record reader builds
    it: Altium's wide field read splits the record with Altium's pair reader (a
    pair without '=' joins the next name), and Altium's parameter store
    trims each name and keeps its first value, ignoring case.
    """
    # altium_utilities imports this module, so the helper is imported here.
    from .altium_utilities import read_till_pairs

    pairs: dict[str, str] = {}
    diagnostics: list[str] = []
    for raw_pair in read_till_pairs(body):
        if raw_pair is None:
            continue
        raw_key, separator, raw_value = raw_pair.partition(b"=")
        if not separator or b"|" in raw_key:
            diagnostics.append("malformed_header_field")
        normalized_key = decode_compact_acp(raw_key).strip().casefold()
        if normalized_key in pairs:
            diagnostics.append("duplicate_header_field")
            continue
        pairs[normalized_key] = decode_compact_acp(raw_value).strip()
    if set(pairs) - {"header", "weight"}:
        diagnostics.append("extra_header_fields")
    return pairs, diagnostics


_MANAGED_I32_PATTERN = re.compile(r"[+-]?[0-9]+", re.ASCII)
_MANAGED_NUMERIC_WHITESPACE = " \t\r\n\v\f"


def _try_parse_managed_i32(value: str) -> int | None:
    """
    Return the invariant subset of managed ``Int32.TryParse`` semantics:
    optional white space around an optionally signed decimal, and trailing
    U+0000 characters, which .NET number parsing accepts for compatibility
    (Number.TrailingZeros).
    """
    text = value.lstrip(_MANAGED_NUMERIC_WHITESPACE).rstrip("\x00")
    text = text.rstrip(_MANAGED_NUMERIC_WHITESPACE)
    if not _MANAGED_I32_PATTERN.fullmatch(text):
        return None
    if len(text.lstrip("+-").lstrip("0")) > 10:
        return None
    parsed = int(text)
    if parsed < -(1 << 31) or parsed > (1 << 31) - 1:
        return None
    return parsed


def _decode_entry(data: bytes, record_offset: int) -> tuple[SchAuxiliaryEntry, int]:
    """
    Decode one 0xD0 row as Altium's embedded object import reads it.

    The name (a length byte and its bytes) and the data (a signed 32-bit
    length and its bytes) are read from the row with
    Altium's binary field read, which asserts that each field is inside
    the row (Altium's field check throws otherwise); bytes after the data
    are not read. Altium's record line reader stops a row at the stream end
    (OpenMcdf CFStream.IterativeRead); a field in the missing part would be
    stale memory: a name or data length there is unresolved and refused, and
    data there reads as empty, as Ionic returns nothing usable from the stale
    bytes (probes i_storage_row_cut16, a_ptd_row_cut8).
    """
    binary_header, cursor, record_end = _decode_record_frame(data, record_offset)
    available_end = min(record_end, len(data))
    cursor += 1
    name_length = _row_field(data, cursor, 1, record_end, available_end)[0]
    cursor += 1
    name = decode_compact_acp(
        _row_field(data, cursor, name_length, record_end, available_end)
    )
    cursor += name_length
    compressed_length = struct.unpack(
        "<i", _row_field(data, cursor, 4, record_end, available_end)
    )[0]
    cursor += 4
    if compressed_length < 0:
        raise _error("malformed", cursor, "embedded data length is negative")
    if cursor + compressed_length > record_end:
        raise _error("truncated", cursor, "embedded object field exceeds its row")
    compressed = data[cursor : cursor + compressed_length]
    payload = (
        _decompress_zlib(compressed, offset=cursor)
        if len(compressed) == compressed_length
        else b""
    )
    return (
        SchAuxiliaryEntry(
            name=name,
            data=payload,
            compressed_data=compressed,
            binary_header=binary_header,
            offset=record_offset,
        ),
        available_end,
    )


def _row_field(
    data: bytes, offset: int, size: int, record_end: int, available_end: int
) -> bytes:
    """One field of a row; see `_decode_entry` for when reading it fails."""
    if offset + size > record_end:
        raise _error("truncated", offset, "embedded object field exceeds its row")
    if offset + size > available_end:
        raise _error("truncated", offset, "embedded object field exceeds the stream")
    return data[offset : offset + size]


def _decode_record_frame(data: bytes, record_offset: int) -> tuple[bytes, int, int]:
    """The stored length word, the row's first byte, and the row's end."""
    header_value = _read_u32(data, record_offset, "binary record header")
    cursor = record_offset + 4
    record_length = _row_length(data, record_offset, header_value)
    return data[record_offset:cursor], cursor, cursor + record_length


def _encode_name(name: str, offset: int) -> bytes:
    encoded = encode_compact_acp(name)
    if len(encoded) > 0xFF:
        raise _error(
            "limit",
            offset,
            f"ACP name length {len(encoded)} exceeds the one-byte limit",
        )
    return encoded


def _usable_raw_compressed(
    name: str,
    payload: bytes,
    raw_compressed: Mapping[str, bytes] | None,
) -> bytes | None:
    if raw_compressed is None:
        return None
    compressed = raw_compressed.get(name)
    if compressed is None:
        return None
    try:
        decoded = _decompress_zlib(compressed, offset=0)
        if decoded == payload:
            return compressed
    except SchAuxiliaryStreamError:
        pass
    return None


def encode_auxiliary_stream(
    header: str,
    entries: Iterable[tuple[str, bytes]],
    *,
    raw_compressed: Mapping[str, bytes] | None = None,
) -> bytes:
    """Encode an ordered auxiliary stream using managed binary framing."""
    if not header or not header.isascii() or "|" in header or "=" in header:
        raise _error("malformed", 0, "header must be a simple ASCII name")
    prepared = _prepare_entries(entries)
    header_text = f"|HEADER={header}"
    if prepared:
        header_text += f"|Weight={len(prepared)}"
    # codec: fixed ASCII stream header
    header_payload = header_text.encode("ascii") + b"\x00"
    output = bytearray(struct.pack("<I", len(header_payload)))
    output.extend(header_payload)
    for encoded_name, name, payload in prepared:
        compressed = _usable_raw_compressed(name, payload, raw_compressed)
        if compressed is None:
            compressed = zlib.compress(payload)
        record_length = 1 + 1 + len(encoded_name) + 4 + len(compressed)
        if record_length > 0x00FF_FFFF:
            raise _error("limit", len(output), "binary record exceeds 24-bit framing")
        output.extend(struct.pack("<I", 0x0100_0000 | record_length))
        output.append(0xD0)
        output.append(len(encoded_name))
        output.extend(encoded_name)
        output.extend(struct.pack("<I", len(compressed)))
        output.extend(compressed)
    return bytes(output)


def _prepare_entries(
    entries: Iterable[tuple[str, bytes]],
) -> list[tuple[bytes, str, bytes]]:
    prepared: list[tuple[bytes, str, bytes]] = []
    encoded_names: set[bytes] = set()
    for name, payload in entries:
        encoded = _encode_name(name, 0)
        if encoded in encoded_names:
            raise _error("malformed", 0, "duplicate encoded auxiliary name")
        encoded_names.add(encoded)
        prepared.append((encoded, name, payload))
    return prepared
