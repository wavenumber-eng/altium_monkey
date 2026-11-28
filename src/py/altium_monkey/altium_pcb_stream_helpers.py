"""Shared helpers for PCB text-backed stream encoding and simple tokens."""

from __future__ import annotations

import math
import struct
from collections.abc import Callable
from typing import Protocol

from .altium_pcb_text_codec import (
    decode_pcb_ansi,
    decode_pcb_text_records,
    encode_pcb_ansi,
)

# The framing tolerances below follow Altium ADDevelop 26.10.1.6 X2 reader
# probes (issue 134): 20260928T185144-reader-probes-pcbdoc-priority,
# 20260928T190000-reader-probes-pcbdoc-b, 20260928T190001-reader-probes-pcbdoc-c.


def build_length_prefixed_ascii(body: str) -> bytes:
    """Encode an ANSI body as `[uint32 len][payload]` with the PCB text codec.

    Text read with `extract_length_prefixed_ascii` writes back unchanged.
    """
    body_bytes = encode_pcb_ansi(body)
    return struct.pack("<I", len(body_bytes)) + body_bytes


def length_prefixed_body(data: bytes) -> bytes:
    """
    The payload of a `[uint32 len][payload]` stream, read from the bytes present.

    Altium opens a board whose single-record stream (FileHeader, Board6,
    PadViaLibrary, ConstraintManager, SignalClasses, FileVersionInfo, the
    Options6 streams) is shorter than its length says, and reads what is
    there (probes 20260928T185144 and 20260928T190001); a stream shorter
    than its length word reads as empty.
    """
    if len(data) < 4:
        return b""
    length = struct.unpack_from("<I", data)[0]
    return bytes(data[4 : 4 + length])


def extract_length_prefixed_ascii(data: bytes) -> str:
    """Decode an ANSI `[uint32 len][payload]` stream body with the PCB text codec."""
    return decode_pcb_ansi(length_prefixed_body(data)).rstrip("\x00")


def complete_length_prefixed_frames(data: bytes) -> bytes:
    """
    The `[uint32 len][payload]` records of ``data`` up to the first one cut short.

    Altium keeps the records it read before a record that runs past its
    stream and drops the rest (ViaStructures cut inside record 20 keeps 20
    links, probe 20260928T190001).
    """
    offset = 0
    while offset + 4 <= len(data):
        end = offset + 4 + struct.unpack_from("<I", data, offset)[0]
        if end > len(data):
            break
        offset = end
    return bytes(data[:offset])


def read_pcb_text_record_stream(
    data: bytes, stream_name: str
) -> tuple[list[dict[str, object]], list[bytes]]:
    """
    Decode a PCB text-record stream (Nets6, Components6) as Altium reads it.

    Stray bytes after the last record, too few for a record, are ignored,
    and a last record that runs past the stream is read from the bytes
    present (probes 20260928T185144 and 20260928T190000: the boards open
    with every net and component).
    """
    offset = 0
    while offset + 4 <= len(data):
        end = offset + 4 + int.from_bytes(data[offset : offset + 3], "little")
        if end > len(data):
            break
        offset = end
    records, sources = decode_pcb_text_records(bytes(data[:offset]), stream_name)
    tail = bytes(data[offset:])
    if len(tail) > 4:
        present = (len(tail) - 4).to_bytes(3, "little") + tail[3:4]
        more_records, more_sources = decode_pcb_text_records(
            present + tail[4:], stream_name
        )
        records.extend(more_records)
        sources.extend(more_sources)
    return records, sources


class PcbBinaryRecord(Protocol):
    """A binary PCB primitive record that parses itself from a stream."""

    def parse_from_binary(self, data: bytes, offset: int = 0) -> int: ...


def read_binary_record_prefix[RecordT: PcbBinaryRecord](
    data: bytes, new_record: Callable[[], RecordT]
) -> tuple[list[RecordT], int]:
    """
    Read consecutive binary primitive records; return them and the bytes read.

    Altium never refuses a board over a primitive stream: short records load
    with their missing fields zero and stray bytes are ignored (probes
    20260928T185144 and 20260928T190000). A record whose framing cannot be
    read ends the read; the records before it are kept, as Altium keeps the
    records of a section read before the one that fails.
    """
    records: list[RecordT] = []
    offset = 0
    while offset < len(data):
        record = new_record()
        try:
            consumed = record.parse_from_binary(data, offset)
        except (ValueError, IndexError, OverflowError, struct.error):
            break
        if consumed <= 0:
            break
        records.append(record)
        offset += consumed
    return records, offset


def read_binary_record_stream[RecordT: PcbBinaryRecord](
    data: bytes, new_record: Callable[[], RecordT]
) -> list[RecordT]:
    """The records `read_binary_record_prefix` reads."""
    return read_binary_record_prefix(data, new_record)[0]


def count_length_prefixed_records(data: bytes | None) -> int:
    """Count packed `[uint32 len][payload]` records in a stream."""
    if not data:
        return 0

    count = 0
    offset = 0
    while offset + 4 <= len(data):
        record_len = struct.unpack("<I", data[offset : offset + 4])[0]
        offset += 4
        if offset + record_len > len(data):
            break
        offset += record_len
        count += 1
    return count


class PcbKeyValueTextEntryMixin:
    """Shared `raw` text entry accessors for PCB builder segment records."""

    raw: str

    @property
    def key(self) -> str | None:
        if "=" not in self.raw:
            return None
        return self.raw.split("=", 1)[0]

    @property
    def value(self) -> str | None:
        if "=" not in self.raw:
            return None
        return self.raw.split("=", 1)[1]


def format_mil_value(value_mils: float) -> str:
    """Format a mil-valued float using Altium's compact text form."""
    return f"{format(float(value_mils), '.12g')}mil"


# Binary64 significand bits Altium's 48-bit real does not keep.
_REAL48_DROPPED_SIGNIFICAND_BITS = 13
_REAL48_DROPPED_MASK = (1 << _REAL48_DROPPED_SIGNIFICAND_BITS) - 1
_REAL48_HALF = 1 << (_REAL48_DROPPED_SIGNIFICAND_BITS - 1)
_INTERNAL_UNITS_PER_MIL = 10_000.0


def altium_read_mils_to_internal_units(value_mils: float) -> int:
    """
    Return the internal coordinate Altium reads for a mil value saved as text.

    Altium's text-coordinate reader, used by the Board6 outline, `ORIGINX`
    and `SHEETX` readers, holds the parsed value as a 48-bit real (a 40-bit
    significand, the 13 dropped binary64 bits rounded half up in magnitude),
    multiplies it by 10,000 and rounds half to even (the Board6 outline
    record notes, "Altium's read grid"). A value on the 0.0001 mil grid reads
    back unchanged.

    Raises:
        ValueError: If `value_mils` is not finite.
    """
    value = float(value_mils)
    if not math.isfinite(value):
        raise ValueError("PCB coordinate in mils must be finite")
    bits = struct.unpack("<Q", struct.pack("<d", value))[0]
    dropped = bits & _REAL48_DROPPED_MASK
    kept = bits - dropped
    if dropped >= _REAL48_HALF:
        # A carry out of the significand moves into the exponent, as the
        # packed Real48 does.
        kept += _REAL48_DROPPED_MASK + 1
    real48 = struct.unpack("<d", struct.pack("<Q", kept))[0]
    return round(real48 * _INTERNAL_UNITS_PER_MIL)


def mil_to_internal_units(value_mils: float) -> int:
    """Convert mils to Altium PCB internal units."""
    return int(round(float(value_mils) * 10000.0))


def try_mechanical_layer_number(
    raw: str,
    coerce: Callable[[str], int],
) -> int | None:
    """Return the mechanical layer number for ``raw``, or ``None`` if invalid."""
    try:
        return coerce(raw)
    except (TypeError, ValueError):
        return None


def format_bool_text(value: bool) -> str:
    """Format a boolean using Altium's `TRUE` / `FALSE` tokens."""
    return "TRUE" if value else "FALSE"


def parse_altium_bool_token(value: object) -> bool | None:
    """Parse common Altium truthy and falsy text tokens."""
    token = str(value or "").strip().upper()
    if not token:
        return None
    if token in {"TRUE", "T", "1"}:
        return True
    if token in {"FALSE", "F", "0"}:
        return False
    return None


def parse_altium_int_token(value: object) -> int | None:
    """Parse a text token as an integer when possible."""
    token = str(value or "").strip()
    if not token:
        return None
    try:
        return int(token)
    except (TypeError, ValueError):
        return None
