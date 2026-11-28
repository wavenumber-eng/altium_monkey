"""
Text codec for PCB record text and PCB names (PcbDoc and PcbLib).

Altium's PCB writer stores plain record fields and names in the ANSI code
page, one byte per character, and never writes schematic ``%UTF8%`` pairs;
text outside the code page travels in ``UNICODE`` / ``UNICODE__<FIELD>``
pairs. Every function here keeps one rule: bytes Altium wrote decode to text
that encodes back to the same bytes.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from .altium_text_codec import (
    decode_altium_ansi,
    decode_altium_ansi_name_block,
    encode_altium_ansi_best_fit,
)

__all__ = [
    "PCB_BINARY_RECORD_KEY",
    "PcbRecordFields",
    "decode_pcb_ansi",
    "decode_pcb_code_unit_list",
    "decode_pcb_name_block",
    "decode_pcb_pair",
    "decode_pcb_pascal",
    "decode_pcb_record",
    "decode_pcb_text_records",
    "decode_pcb_utf16",
    "encode_pcb_ansi",
    "encode_pcb_code_unit_list",
    "encode_pcb_name_block",
    "encode_pcb_pair",
    "encode_pcb_pascal",
    "encode_pcb_record",
    "encode_pcb_sidebands",
    "encode_pcb_text_record",
    "encode_pcb_text_stream",
    "encode_pcb_utf16",
    "is_pcb_ansi_text",
    "pcb_text_needs_marker",
    "split_pcb_record_pairs",
    "trim_pcb_field",
]

_PASCAL_MAX_BYTES = 0xFF
_UNIT_MAX = 0xFFFF
_ASCII_MAX = 0x7F
_UNHANDLED_PREFIX = "UNHANDLED"
_MARKER_KEY = "UNICODE"
_MARKER_VALUE = "EXISTS"
_MARKER_PAIR = b"|UNICODE=EXISTS"
_SIDEBAND_PREFIX = "UNICODE__"
# Altium's trim removes every character up to and including the space.
_TRIMMED_BYTES = bytes(range(0x21))
PCB_BINARY_RECORD_KEY = "__BINARY_RECORD__"


# --------------------------------------------------------------------- ANSI


def decode_pcb_ansi(data: bytes) -> str:
    """
    Decode PCB plain-field or name bytes, one character per byte.

    Windows-1252, with the five bytes that code page leaves undefined read as
    the matching C1 code points, so every byte string decodes and
    `encode_pcb_ansi` writes it back unchanged. No byte is an escape.
    """
    return decode_altium_ansi(bytes(data))


def encode_pcb_ansi(text: str) -> bytes:
    """
    Encode text as PCB plain-field or name bytes, as Altium's writer does.

    Text from `decode_pcb_ansi` encodes back to the bytes it came from; any
    other character gets its Windows best-fit byte (U+03A9 is ``O``), else
    ``?``, and a character above U+FFFF (two UTF-16 units) is ``??``.
    """
    return encode_altium_ansi_best_fit(text)


def is_pcb_ansi_text(text: str) -> bool:
    """Whether `encode_pcb_ansi` writes ``text`` without loss."""
    return decode_pcb_ansi(encode_pcb_ansi(text)) == text


def trim_pcb_field(text: str) -> str:
    """
    The value Altium keeps for a trimmed PCB record field.

    Altium trims the stored ANSI bytes of a component's text fields and of a
    component parameter's name and value (bytes 0x00 to 0x20 at either end)
    when it loads a board, before it checks the ``UNICODE__`` sideband length,
    so a sideband that no longer matches is dropped and the best-fit text
    remains. Text with nothing to trim is returned unchanged.
    """
    plain = encode_pcb_ansi(text)
    trimmed = plain.strip(_TRIMMED_BYTES)
    return text if trimmed == plain else decode_pcb_ansi(trimmed)


def decode_pcb_pascal(data: bytes, offset: int = 0) -> tuple[str, int]:
    """
    Decode a one-byte-length ANSI string at ``offset``.

    Returns:
        The text and the offset just past the string.

    Raises:
        ValueError: If the length byte or the string runs past the data.
    """
    if offset >= len(data):
        raise ValueError(f"string length byte missing at offset {offset}")
    end = offset + 1 + data[offset]
    if end > len(data):
        raise ValueError(f"string at offset {offset} runs past its data")
    return decode_pcb_ansi(data[offset + 1 : end]), end


def encode_pcb_pascal(text: str) -> bytes:
    """
    Encode a one-byte-length ANSI string.

    Raises:
        ValueError: If the text encodes to more than 255 bytes.
    """
    encoded = encode_pcb_ansi(text)
    if len(encoded) > _PASCAL_MAX_BYTES:
        raise ValueError(
            f"string is {len(encoded)} bytes; at most {_PASCAL_MAX_BYTES} fit"
        )
    return bytes([len(encoded)]) + encoded


def decode_pcb_name_block(data: bytes, offset: int = 0) -> tuple[str, int]:
    """
    Decode a PCB name block: a u32 byte count, then a one-byte-length string.

    This is the PcbLib footprint-name header. Returns the text and the offset
    just past the block.
    """
    return decode_altium_ansi_name_block(bytes(data), offset)


def encode_pcb_name_block(text: str) -> bytes:
    """
    Encode a PCB name block (see `decode_pcb_name_block`) with
    `encode_pcb_ansi`.

    Raises:
        ValueError: If the text encodes to more than 255 bytes.
    """
    block = encode_pcb_pascal(text)
    return struct.pack("<I", len(block)) + block


# ------------------------------------------------------------------- UTF-16


def decode_pcb_utf16(data: bytes) -> str:
    """
    Decode PCB UTF-16LE text, keeping unpaired surrogates as code points.

    An odd byte count reads as its whole code units: Altium opens such a
    name and keeps the records after it aligned (probe run
    20260928T190000-reader-probes-pcbdoc-b, issue 134 audit PY_MISC-010).
    """
    data = bytes(data)
    return data[: len(data) - len(data) % 2].decode("utf-16-le", errors="surrogatepass")


def encode_pcb_utf16(text: str) -> bytes:
    """Encode PCB UTF-16LE text; `decode_pcb_utf16` text writes back unchanged."""
    return text.encode("utf-16-le", errors="surrogatepass")


def _code_units(value: str) -> list[int] | None:
    tokens = value.split(",") if value else []
    if not tokens or not all(token.isascii() and token.isdigit() for token in tokens):
        return None
    # A code unit is at most 0xFFFF: a longer digit run is not one (and int()
    # refuses runs over 4300 digits).
    if any(len(token.lstrip("0")) > 5 for token in tokens):
        return None
    units = [int(token) for token in tokens]
    return None if any(unit > _UNIT_MAX for unit in units) else units


def _units_bytes(units: list[int]) -> bytes:
    return b"".join(unit.to_bytes(2, "little") for unit in units)


def decode_pcb_code_unit_list(value: str) -> str | None:
    """
    Decode a comma-separated list of decimal UTF-16 code units.

    PCB records spell some text this way (a Polygons6 ``NAME``, a PcbLib
    ``ENCODEDTEXT<n>`` entry, a dimension ``TEXTPREFIXUNIV``). Returns
    ``None`` for anything that is not a list of plain decimal numbers up to
    0xFFFF, so callers keep the raw value.
    """
    units = _code_units(value)
    return None if units is None else decode_pcb_utf16(_units_bytes(units))


def encode_pcb_code_unit_list(text: str) -> str:
    """Encode text as a comma-separated list of decimal UTF-16 code units."""
    data = encode_pcb_utf16(text)
    return ",".join(
        str(int.from_bytes(data[index : index + 2], "little"))
        for index in range(0, len(data), 2)
    )


def _decode_sideband(value: str) -> tuple[str, int] | None:
    """
    A ``UNICODE__`` sideband's text and unit count, if Altium applies it.

    Altium applies a list written with spaces (``65, 66`` reads ``AB``) and
    one holding an unpaired surrogate (kept as its code point), and ignores a
    list with a token that is not a number (probe runs
    20260928T190000-reader-probes-pcbdoc-b and
    20260928T220314-reader-probes-pcbdoc-followup, issue 134 audit
    PY_MISC-009).
    """
    units = _code_units(",".join(token.strip() for token in value.split(",")))
    if units is None:
        return None
    return decode_pcb_utf16(_units_bytes(units)), len(units)


# ------------------------------------------------------------ record pairs


def split_pcb_record_pairs(payload: bytes) -> list[bytes]:
    """
    Split a PCB record payload into raw pairs at every pipe.

    The payload stops at the first NUL. A leading ``|UNICODE=EXISTS`` marker
    is removed first: Altium prepends it to the record text, so a record
    written without a leading pipe (a model or ComponentParamsTOC record)
    starts ``|UNICODE=EXISTSEMBED=TRUE|...``. Then one leading pipe is
    skipped, and a final empty pair after a trailing pipe is dropped.
    """
    record = bytes(payload).partition(b"\x00")[0]
    if record.startswith(_MARKER_PAIR):
        record = record[len(_MARKER_PAIR) :]
    if record.startswith(b"|"):
        record = record[1:]
    if not record:
        return []
    pairs = record.split(b"|")
    if pairs[-1] == b"":
        pairs.pop()
    return pairs


def decode_pcb_pair(raw_pair: bytes) -> str:
    """
    Decode one raw ``KEY=VALUE`` pair of a PCB record.

    PCB plain fields have no escape and no ``%UTF8%`` form: every byte is one
    character (`decode_pcb_ansi`).
    """
    return decode_pcb_ansi(raw_pair)


def encode_pcb_pair(key: str, value: str) -> bytes:
    """
    Encode one plain ``|KEY=VALUE`` pair (no ``UNICODE__`` sideband).

    A pipe in ``value`` is written as a raw pipe, as Altium writes it, so the
    reader sees the text after it as a separate pair.
    """
    return encode_pcb_ansi(f"|{key}={value}")


class PcbRecordFields(dict[str, str]):
    """
    Decoded PCB record fields, in record order.

    Key lookups ignore case, as Altium's do (``layer=BOTTOM`` is read as
    ``LAYER``; probe run 20260928T190000-reader-probes-pcbdoc-b); iteration
    gives each key as the record spells it.
    """

    _folded: dict[str, str] | None = None

    def _actual_key(self, key: object) -> object:
        if not isinstance(key, str) or dict.__contains__(self, key):
            return key
        if self._folded is None:
            folded: dict[str, str] = {}
            for stored in self:
                folded.setdefault(stored.upper(), stored)
            self._folded = folded
        return self._folded.get(key.upper(), key)

    def __contains__(self, key: object) -> bool:
        return dict.__contains__(self, self._actual_key(key))

    def __getitem__(self, key: str) -> str:
        return dict.__getitem__(self, self._actual_key(key))

    def get(self, key: str, default: object = None) -> object:  # type: ignore[override]
        return dict.get(self, self._actual_key(key), default)

    def __setitem__(self, key: str, value: str) -> None:
        self._folded = None
        dict.__setitem__(self, key, value)

    def __delitem__(self, key: str) -> None:
        self._folded = None
        dict.__delitem__(self, self._actual_key(key))


def _plain_fields(payload: bytes) -> tuple[PcbRecordFields, dict[str, bytes]]:
    """
    Each key's plain value and raw pair; key-less pairs as UNHANDLED<n>.

    A repeated key keeps its FIRST value, matched without case: Altium reads
    a record as one list and takes the first occurrence (Components6, Nets6,
    and Board6, whose second per-object block of SELECTION, LAYER, LOCKED, and
    so on is ignored; probe run 20260928T185144-reader-probes-pcbdoc-priority,
    issue 134 audit PY_MISC-007).
    """
    fields = PcbRecordFields()
    raw_pairs: dict[str, bytes] = {}
    # Each insertion invalidates the mapping's folded lookup; construction
    # membership stays local so a new key does not rescan the whole prefix.
    seen_upper: set[str] = set()
    unhandled = 0
    for raw_pair in split_pcb_record_pairs(payload):
        pair = decode_pcb_pair(raw_pair)
        key, separator, value = pair.partition("=")
        if not separator:
            key, value = f"{_UNHANDLED_PREFIX}{unhandled}", pair
            unhandled += 1
        elif not key or key.upper() in seen_upper:
            continue
        fields[key] = value
        raw_pairs[key] = b"|" + raw_pair
        seen_upper.add(key.upper())
    return fields, raw_pairs


def _sideband_target(key: str, fields: Mapping[str, str]) -> str | None:
    """
    The field a ``UNICODE__<FIELD>`` key belongs to, if the record has it.

    Altium names the sideband with the field name upper-cased and matches it
    without case (a PcbLib ComponentParamsTOC ``Description`` field has a
    ``UNICODE__DESCRIPTION`` sideband).
    """
    if not key.upper().startswith(_SIDEBAND_PREFIX):
        return None
    target = key[len(_SIDEBAND_PREFIX) :].upper()
    return next(
        (
            field
            for field in fields
            if field.upper() == target
            and not field.upper().startswith(_SIDEBAND_PREFIX)
        ),
        None,
    )


def _resolve_sidebands(fields: PcbRecordFields) -> PcbRecordFields:
    """
    Apply Altium's load rule to plain fields.

    A field's ``UNICODE__<FIELD>`` sideband replaces its plain value only when
    the sideband's UTF-16 unit count equals the plain value's byte count;
    every sideband of a present field and the ``UNICODE=EXISTS`` marker are
    consumed, since the writer regenerates them.
    """
    resolved = PcbRecordFields(fields)
    for key, value in fields.items():
        target = _sideband_target(key, fields)
        if target is None:
            continue
        del resolved[key]
        decoded = _decode_sideband(value)
        if decoded is not None and decoded[1] == len(fields[target]):
            resolved[target] = decoded[0]
    if resolved.get(_MARKER_KEY) == _MARKER_VALUE:
        del resolved[_MARKER_KEY]
    return resolved


def decode_pcb_record(payload: bytes) -> PcbRecordFields:
    """
    Decode a PCB text-record payload into the fields Altium reads, in order.

    A pair without ``=`` is kept as ``UNHANDLED<n>`` so the writer can put it
    back; a repeated key keeps its first value, matched without case, and key
    lookups ignore case; a pair with an empty key is dropped. Sidebands resolve as `_resolve_sidebands`
    describes. `encode_pcb_record` with ``source=payload`` writes the payload
    back unchanged.
    """
    return _resolve_sidebands(_plain_fields(payload)[0])


def _skip_key(key: str, skip_private_keys: bool) -> bool:
    if skip_private_keys:
        return key.startswith("_")
    return key.startswith("__") and key.endswith("__")


def _record_items(
    fields: Mapping[str, object], skip_private_keys: bool
) -> list[tuple[str, str]]:
    """The fields to write, without the marker and sidebands the writer adds."""
    items = [
        (key, "" if value is None else str(value))
        for key, value in fields.items()
        if not _skip_key(key, skip_private_keys)
    ]
    present = {key: value for key, value in items}
    return [
        (key, value)
        for key, value in items
        if not (key == _MARKER_KEY and value == _MARKER_VALUE)
        and _sideband_target(key, present) is None
    ]


def _source_spellings(source: bytes) -> dict[str, tuple[str, bytes]]:
    """Each key's read value and raw plain pair in ``source``."""
    plain, raw_pairs = _plain_fields(source)
    resolved = _resolve_sidebands(plain)
    return {key: (value, raw_pairs[key]) for key, value in resolved.items()}


def _part_text(key: str, value: str) -> str:
    return value if key.startswith(_UNHANDLED_PREFIX) else f"{key}={value}"


def _has_non_ascii(text: str) -> bool:
    return any(ord(char) > _ASCII_MAX for char in text)


def encode_pcb_sidebands(items: Sequence[tuple[str, str]]) -> bytes:
    """
    The ``|UNICODE__<FIELD>=...`` pairs Altium writes after a record's fields.

    Altium's save rule: the record text is split at every pipe, and each
    ``KEY=VALUE`` part whose value holds a character above U+007F gets a
    sideband, named with the key upper-cased, listing the value's UTF-16
    units. ``UNHANDLED<n>`` items are key-less text.
    """
    text = "|".join(_part_text(key, value) for key, value in items)
    sidebands: list[bytes] = []
    for segment in text.split("|"):
        key, separator, value = segment.partition("=")
        if separator and key and _has_non_ascii(value):
            name = f"{_SIDEBAND_PREFIX}{key.upper()}"
            unit_list = encode_pcb_code_unit_list(value)
            sidebands.append(encode_pcb_ansi(f"|{name}={unit_list}"))
    return b"".join(sidebands)


def pcb_text_needs_marker(items: Sequence[tuple[str, str]]) -> bool:
    """Whether Altium writes the leading ``UNICODE=EXISTS`` marker."""
    return any(_has_non_ascii(_part_text(key, value)) for key, value in items)


def _encoded_part(
    key: str, value: str, spellings: Mapping[str, tuple[str, bytes]]
) -> bytes:
    known = spellings.get(key)
    if known is not None and known[0] == value:
        return known[1]
    return encode_pcb_ansi("|" + _part_text(key, value))


def _source_body(source: bytes) -> bytes:
    return bytes(source).partition(b"\x00")[0]


def encode_pcb_record(
    fields: Mapping[str, object],
    *,
    source: bytes | None = None,
    skip_private_keys: bool = False,
    leading_pipe: bool = True,
) -> bytes:
    """
    Encode PCB record fields as a payload without its NUL terminator.

    Writes Altium's form: best-fit ANSI plain fields (a pipe raw), then a
    regenerated ``UNICODE__<FIELD>`` sideband for each field holding a
    character above U+007F, with the leading ``|UNICODE=EXISTS`` marker when
    any text is above U+007F and the trailing one after any sideband. Input
    ``UNICODE=EXISTS`` markers and sidebands of present fields are dropped.

    Args:
        fields: Field values (as `decode_pcb_record` reads them) in order.
        source: The payload these fields were read from, when there is one.
            Fields that all still read as they did write the source payload
            unchanged, and each unchanged field keeps its source plain bytes,
            so bytes Altium wrote survive the save.
        skip_private_keys: True skips keys starting with ``_``; otherwise
            only ``__NAME__`` keys are skipped.
        leading_pipe: False for record families written without a pipe
            before the first field (model and ComponentParamsTOC records);
            Altium's marker is then glued to the first field.
    """
    items = _record_items(fields, skip_private_keys)
    if source is not None and list(decode_pcb_record(source).items()) == items:
        return _source_body(source)
    spellings = _source_spellings(source) if source is not None else {}
    body = b"".join(_encoded_part(key, value, spellings) for key, value in items)
    if not leading_pipe:
        body = body.removeprefix(b"|")
    sidebands = encode_pcb_sidebands(items)
    leading = _MARKER_PAIR if pcb_text_needs_marker(items) else b""
    trailing = _MARKER_PAIR if sidebands else b""
    return leading + body + sidebands + trailing


def encode_pcb_text_record(
    fields: Mapping[str, object],
    *,
    source: bytes | None = None,
    skip_private_keys: bool = True,
) -> bytes:
    """
    Encode one length-prefixed, NUL-terminated PCB text record.

    See `encode_pcb_record` for ``source``; ``source`` is the record payload
    (with or without its NUL terminator).
    """
    body = (
        encode_pcb_record(fields, source=source, skip_private_keys=skip_private_keys)
        + b"\x00"
    )
    return struct.pack("<I", len(body)) + body


# ------------------------------------------------------------------ streams


def _binary_record(length_bytes: bytes, data: bytes) -> dict[str, object]:
    return {
        "RECORD": data[0] if data else 0,
        PCB_BINARY_RECORD_KEY: True,
        "__BINARY_DATA__": data,
        "__ORIGINAL_LENGTH_BYTES__": length_bytes,
    }


def _text_record_payload(payload: bytes) -> bytes:
    # An empty record, or one whose last byte is not NUL, is read as it
    # stands: no Altium evidence refuses either (issue 134 audit PY_MISC-003,
    # PY_MISC-004), and an empty record has no fields.
    if payload[-1:] == b"\x00":
        return payload[:-1]
    return payload


def decode_pcb_text_records(
    data: bytes, stream_name: str
) -> tuple[list[dict[str, object]], list[bytes]]:
    """
    Decode a stream of length-prefixed PCB records.

    Each record is a u32 length whose top byte is nonzero for a binary record.
    A text record normally ends with a NUL and decodes with
    `decode_pcb_record`; an empty or unterminated one is read as it stands. A
    binary record is kept as ``RECORD``, ``__BINARY_RECORD__``,
    ``__BINARY_DATA__``, and ``__ORIGINAL_LENGTH_BYTES__`` keys.

    Fewer than 4 bytes after the last record are ignored, and a last record
    whose length runs past the stream is read from the bytes present: Altium
    opens both with every record (probe runs
    20260928T185144-reader-probes-pcbdoc-priority and
    20260928T190000-reader-probes-pcbdoc-b, issue 134 audit PY_MISC-001,
    PY_MISC-002). ``stream_name`` names the stream for diagnostics.

    Returns:
        The records, and each record's source payload (the text payload
        without its NUL, or the binary data) for `encode_pcb_text_stream`.
    """
    records: list[dict[str, object]] = []
    sources: list[bytes] = []
    pos = 0
    while pos + 4 <= len(data):
        length_bytes = bytes(data[pos : pos + 4])
        end = min(len(data), pos + 4 + int.from_bytes(length_bytes[:3], "little"))
        payload = bytes(data[pos + 4 : end])
        if length_bytes[3] != 0:
            records.append(_binary_record(length_bytes, payload))
            sources.append(payload)
        else:
            text = _text_record_payload(payload)
            records.append(cast(dict[str, object], decode_pcb_record(text)))
            sources.append(text)
        pos = end
    return records, sources


def _encode_stream_record(record: Mapping[str, object], source: bytes | None) -> bytes:
    if record.get(PCB_BINARY_RECORD_KEY):
        length_bytes = record.get("__ORIGINAL_LENGTH_BYTES__")
        data = record.get("__BINARY_DATA__")
        if not isinstance(length_bytes, bytes) or not isinstance(data, bytes):
            raise ValueError("binary PCB record lacks its length or data bytes")
        return length_bytes + data
    return encode_pcb_text_record(record, source=source, skip_private_keys=False)


def encode_pcb_text_stream(
    records: Iterable[Mapping[str, object]],
    sources: Sequence[bytes | None] | None = None,
) -> bytes:
    """
    Encode length-prefixed PCB records (see `decode_pcb_text_records`).

    ``sources`` gives each record's source payload, by position, when the
    records were read from a stream.
    """
    out = bytearray()
    for index, record in enumerate(records):
        source = (
            sources[index] if sources is not None and index < len(sources) else None
        )
        out += _encode_stream_record(record, source)
    return bytes(out)
