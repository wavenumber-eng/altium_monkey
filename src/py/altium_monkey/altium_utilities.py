"""
Internal helpers for low-level Altium OLE stream parsing and serialization.
"""

import logging
import re
import struct
from collections.abc import Mapping
from typing import Any

from .altium_ole import AltiumOleFile
from .altium_record_types import is_text_record as is_text_record
from .altium_sch_auxiliary_codec import (
    decode_auxiliary_stream,
    encode_auxiliary_stream,
)
from .altium_text_codec import (
    AltiumAnsiTranslation,
    altium_ansi_best_fit_bytes,
    decode_altium_ansi,
)

log = logging.getLogger(__name__)


def as_dynamic(value: Any) -> Any:
    """Pass a value through `Any` for runtime-only metadata assignments."""
    return value


# =============================================================================
# Core Record Parsing
# =============================================================================


def get_records_in_section(
    ole: AltiumOleFile,
    section: str | list[str],
    parse_binary_subrecords: bool = False,
) -> list[dict[str, Any]]:
    """
    Parse one schematic OLE stream into text-record or binary-record dictionaries.

    Args:
        ole: Open OLE file object.
        section: Section or stream path to read.
        parse_binary_subrecords: Whether to decode binary SubRecords.

    Returns:
        Parsed record dictionaries. Text records produce key/value mappings.
        Binary records preserve the original payload and metadata needed for
        round-trip writeback.

    Raises:
        IOError: If the section cannot be opened or read.

    Note:
        - Records are read as Altium's record reader reads them
          (see `altium_schlib_container._LineReader`): a length word's high
          byte is the mode, mode 1 is binary and any other mode is text, and
          reading never fails on framing
        - A text record's last byte is its terminator; pairs read as Altium's pair
          reader reads them
        - Pairs decode as Altium reads them (see decode_byte_array)
        - SubRecord parsing adds overhead - only enable when needed
    """
    # altium_schlib_container imports this module, so its reader is imported
    # here rather than at module load.
    from .altium_schlib_container import _LineReader

    reader = _LineReader(
        ole.openstream(section),
        "/".join(section) if isinstance(section, list) else section,
    )
    records = []
    while (line := reader.next_line()) is not None:
        mode, payload, encoded_length, _ = line
        if mode == 1:
            records.append(
                _binary_record(
                    payload,
                    encoded_length.to_bytes(4, "little"),
                    parse_binary_subrecords,
                )
            )
        else:
            # Altium's pair reader treats the last payload byte as the
            # terminator whatever its value.
            records.append(_text_record_fields(payload[:-1]))
    return records


def _binary_record(
    binary_data: bytes, length_bytes: bytes, parse_binary_subrecords: bool
) -> dict[str, Any]:
    """A binary record kept as stored, with its first byte as RECORD."""
    result: dict[str, Any] = {
        "RECORD": binary_data[0] if binary_data else 0,
        "__BINARY_RECORD__": True,
        "__BINARY_DATA__": binary_data,
        "__ORIGINAL_LENGTH_BYTES__": length_bytes,
    }
    if parse_binary_subrecords and len(binary_data) > 1:
        try:
            from .altium_binary_utils import parse_subrecords

            result["__SUBRECORDS__"] = parse_subrecords(binary_data, start_offset=1)
        except Exception as e:
            # If SubRecord parsing fails, just skip it (file still readable)
            log.warning(f"SubRecord parsing failed: {e}")
    return result


def _text_record_fields(record: bytes) -> dict[str, Any]:
    """Decode one text record body's pairs as Altium's parameter list reads them."""
    result: dict[str, Any] = {}
    folded: dict[str, object] = {}
    empty_pair_cnt = 0
    raw_pairs = read_till_pairs(record)
    named = [pair for pair in raw_pairs if pair is not None]
    shadowed = sidecar_field_names(named) if b"%UTF8%" in record else frozenset()
    for raw_pair in raw_pairs:
        if raw_pair is None:
            # Keep the empty pair so the writer can put it back.
            result[f"UNHANDLED{empty_pair_cnt}"] = ""
            empty_pair_cnt += 1
            continue
        raw_key, _, raw_value = raw_pair.partition(b"=")
        pair = decode_byte_array(
            raw_key + b"=" + raw_value,
            shadowed=bool(shadowed) and _pair_field_name(raw_pair) in shadowed,
        )
        key, _, value = pair.partition("=")
        add_schematic_record_field(result, folded, key, value)
    return result


def read_till_pairs(body: bytes) -> list[bytes | None]:
    """
    Split a text record body into pairs as Altium's pair reader reads them.

    Leading '|' bytes are skipped (canSkipLeading); a name runs to the next
    '=', so a pair without '=' becomes part of the next name, and a value
    runs to the next '|'. An empty name is skipped without reading its value,
    which then starts the next name. Each '|' skipped after the first of a
    run is kept as an empty pair (None) so the writer can put it back.
    A returned pair is ``name=value``, or ``name`` when no '=' follows it.
    """
    pairs: list[bytes | None] = []
    index = 0
    end = len(body)
    while index < end:
        run_start = index
        while index < end and body[index] == 0x7C:
            index += 1
        pairs.extend([None] * max(index - run_start - 1, 0))
        if index >= end:
            break
        equals = body.find(b"=", index)
        if equals < 0:
            pairs.append(body[index:])
            break
        if equals == index:
            index += 1
            continue
        bar = body.find(b"|", equals + 1)
        value_end = end if bar < 0 else bar
        pairs.append(body[index:value_end])
        index = value_end
    return pairs


def schematic_field_key(key: str) -> str:
    """
    The key a schematic field is looked up by: its name with case ignored, as
    Altium's parameter dictionaries compare names, except that a %UTF8%
    marker keeps its case. Altium's %UTF8% field read recognizes the marker
    only as the exact text "%UTF8%" (``text.Contains("%UTF8%")``), so
    "%utf8%Text" is an ordinary field and not the %UTF8% pair of Text.
    """
    if key.startswith(_UTF8_FIELD_PREFIX):
        return _UTF8_FIELD_PREFIX + key[len(_UTF8_FIELD_PREFIX) :].casefold()
    return key.casefold()


def add_schematic_record_field(
    result: dict[str, Any], folded: dict[str, object], key: str, value: str
) -> None:
    """Add one read field to a record as Altium's parameter list keeps it."""
    normalized = schematic_field_key(key)
    if normalized in folded:
        # Altium keeps the first value of a repeated key
        # (Altium's parameter store and wide field reads) but lets
        # each %UTF8% pair replace the value before it (the %UTF8% field read); an
        # unchanged record writes the repeat back from its stored bytes.
        if key.startswith(_UTF8_FIELD_PREFIX):
            first = next(k for k in result if schematic_field_key(k) == normalized)
            result[first] = value
            folded[normalized] = value
        return
    folded[normalized] = value
    result[key] = value


def _pair_field_name(raw_pair: bytes) -> bytes:
    return raw_pair.partition(b"=")[0].upper()


def sidecar_field_names(raw_pairs: list[bytes]) -> frozenset[bytes]:
    """Field names, upper-cased, that carry a %UTF8% pair in one record."""
    prefix = len(_UTF8_FIELD_PREFIX)
    return frozenset(
        _pair_field_name(raw_pair)[prefix:]
        for raw_pair in raw_pairs
        if raw_pair.startswith(b"%UTF8%") and b"=" in raw_pair
    )


class SchematicRecord(dict[str, object]):
    """
    A schematic text record as read, with its read patch worked out once.

    ``read_patch`` holds the fields whose value Altium reads differently from
    the stored one (see `schematic_read_patch`), or None when Altium reads
    every value as stored. The record reader fills it in the pass that
    decodes the pairs, so typed readers pay nothing for the common record.
    """

    __slots__ = ("read_patch",)

    read_patch: dict[str, str] | None


def schematic_read_patch(record: Mapping[str, Any]) -> Mapping[str, str] | None:
    """
    Return the fields whose value Altium's schematic reader loads differently.

    Altium's wide field read reads a record that holds "%UTF8%" text with
    the %UTF8% field read: values are kept as read, and a %UTF8% value replaces the
    value of its field whatever their order. Every string field is read
    through Altium's parameter lookup, which applies
    Altium's MBCS conversion, so each field with a %UTF8% pair reads as that
    pair's processed text; the %UTF8% keys stay as stored. A record with no
    "%UTF8%" text is read with the plain wide field read, which trims every value
    with .NET String.Trim. Returns None when every value reads as stored.
    """
    if type(record) is SchematicRecord:
        return record.read_patch
    sidecars = _sidecar_texts(record)
    if sidecars:
        return _sidecar_patch(record, sidecars)
    if _holds_utf8_text(record):
        return None
    return _trim_patch(record)


# A value that starts or ends with a byte Windows-1252 decodes to a .NET
# White_Space character (a record with no %UTF8% text trims it).
_EDGE_WHITESPACE = re.compile(rb"=[\t\n\x0b\x0c\r \xa0]|[\t\n\x0b\x0c\r \xa0](?:\||\Z)")


def set_schematic_read_patch(record: SchematicRecord, body: bytes) -> None:
    """Fill in ``record.read_patch`` from the record's decoded pairs and bytes."""
    if b"%UTF8%" in body:
        sidecars = _sidecar_texts(record)
        record.read_patch = _sidecar_patch(record, sidecars) if sidecars else None
    elif _EDGE_WHITESPACE.search(body):
        record.read_patch = _trim_patch(record)
    else:
        record.read_patch = None


def schematic_read_values(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """
    Return the field values Altium's schematic reader loads for one record.

    The record reader keeps values as stored so a record writes back
    unchanged; typed schematic readers read through this view, which applies
    `schematic_read_patch`. Returns ``record`` itself when Altium loads every
    value as stored.
    """
    patch = schematic_read_patch(record)
    return record if not patch else {**record, **patch}


def _sidecar_texts(record: Mapping[str, Any]) -> dict[str, str]:
    """Each %UTF8% field's processed text, by upper-case field name."""
    from .altium_serializer import process_mbcs_string

    prefix = len(_UTF8_FIELD_PREFIX)
    return {
        key[prefix:].upper(): process_mbcs_string(str(value))
        for key, value in record.items()
        if key.startswith(_UTF8_FIELD_PREFIX)
    }


def _sidecar_patch(
    record: Mapping[str, Any], sidecars: dict[str, str]
) -> dict[str, str]:
    patch: dict[str, str] = {}
    missing = dict(sidecars)
    for key in record:
        folded = key.upper()
        if folded in sidecars and not key.startswith(_UTF8_FIELD_PREFIX):
            patch[key] = sidecars[folded]
            missing.pop(folded, None)
    prefix = len(_UTF8_FIELD_PREFIX)
    for key in record:
        folded = key[prefix:].upper()
        if key.startswith(_UTF8_FIELD_PREFIX) and folded in missing:
            # A %UTF8% pair without its ordinary pair still defines the field.
            patch[key[prefix:]] = missing.pop(folded)
    return patch


def _trim_patch(record: Mapping[str, Any]) -> dict[str, str] | None:
    patch = {
        key: value.strip(_DOTNET_WHITESPACE)
        for key, value in record.items()
        if isinstance(value, str) and value != value.strip(_DOTNET_WHITESPACE)
    }
    return patch or None


def _holds_utf8_text(record: Mapping[str, Any]) -> bool:
    return any(
        _UTF8_FIELD_PREFIX in key
        or (isinstance(value, str) and _UTF8_FIELD_PREFIX in value)
        for key, value in record.items()
    )


def schematic_parameter_list(record: Mapping[str, Any]) -> dict[str, str]:
    """
    Return the parameter list Altium builds from one schematic text record.

    Keys are upper-cased (Altium's lists ignore case), a key keeps its first
    value (Altium's parameter store), and each value is what
    `schematic_read_values` gives: the %UTF8% text of a field that has one,
    trimmed values in a record without "%UTF8%" text. Empty pairs
    (UNHANDLED<n>) are skipped, as Altium's pair reader skips them. Two records
    that give the same list read the same in Altium.
    """
    parameters: dict[str, str] = {}
    for key, value in schematic_read_values(record).items():
        if (
            _is_private_key(key)
            or key.startswith("UNHANDLED")
            or key.startswith(_UTF8_FIELD_PREFIX)
        ):
            continue
        parameters.setdefault(key.upper(), str(value))
    return parameters


def _is_private_key(key: str) -> bool:
    return key.startswith("__") and key.endswith("__")


def source_spelling(source: Mapping[str, Any], key: str, value: str) -> str:
    """
    Return the stored spelling of ``value`` for ``key`` when it reads the same.

    A typed reader sees a trimmed value in a record Altium trims (see
    `schematic_read_values`). Writing the stored value back keeps the record's
    bytes, and Altium still reads it as ``value``.
    """
    stored = source.get(key)
    if (
        isinstance(stored, str)
        and stored != value
        and stored.strip(_DOTNET_WHITESPACE) == value
        and not _holds_utf8_text(source)
    ):
        return stored
    return value


def create_stream_from_records(
    records: list[dict[str, Any]], *, utf8_sidecars: bool
) -> bytes:
    """
    Serialize parsed record dictionaries back into Altium stream bytes.

    Args:
        records: Parsed text or binary record dictionaries.
        utf8_sidecars: Must be True, the schematic framing of Altium's
            managed writer (a "%UTF8%<KEY>" sidecar for non-ANSI values,
            pipe escapes, best-fit Windows-1252 pairs) that every SchDoc and
            SchLib stream uses. It has no default so every writer states the
            framing. PCB records use `altium_pcb_text_codec` instead.

    Returns:
        Length-prefixed Altium stream data.

    Raises:
        ValueError: utf8_sidecars is False.

    Note:
        - Text records are serialized as "|key=value|key=value..." format
        - Binary records with '__BINARY_DATA__' preserve original data exactly
        - Binary records with '__SUBRECORDS__' are re-serialized from parsed SubRecords
        - UNHANDLED keys (malformed pairs) are serialized without key=value format
        - Each record is prefixed with a 4-byte little-endian length field
        - Text records are null-terminated; binary records use original format
    """
    _require_schematic_framing(utf8_sidecars)
    stream_data = bytearray()

    for record in records:
        # Check if this is a binary record
        if record.get("__BINARY_RECORD__", False):
            # Check if we have parsed SubRecords that need re-serialization
            if "__SUBRECORDS__" in record and "__BINARY_DATA__" not in record:
                # Re-serialize from SubRecords
                from .altium_binary_utils import serialize_subrecords

                record_type = record.get("RECORD", 0)
                subrecord_data = serialize_subrecords(record["__SUBRECORDS__"])

                # Reconstruct binary data: [type byte] + [subrecords]
                binary_data = bytes([record_type]) + subrecord_data

                # Reconstruct length bytes (3-byte length + 0x01 high byte for binary marker)
                # Per native serializer parameter implementation: mode byte 0x01 indicates binary record
                actual_length = len(binary_data)
                length_bytes = struct.pack("<I", actual_length | 0x01000000)

                # Write to stream
                stream_data.extend(length_bytes)
                stream_data.extend(binary_data)

            else:
                # Use original binary data
                original_length_bytes = record.get("__ORIGINAL_LENGTH_BYTES__")
                binary_data = record.get("__BINARY_DATA__")

                if original_length_bytes is None or binary_data is None:
                    log.error("Binary record missing required fields")
                    continue

                # Write original 4-byte length header
                stream_data.extend(original_length_bytes)

                # Write binary data
                stream_data.extend(binary_data)

        else:
            record_bytes = b"".join(
                _encode_altium_text_pairs(record, skip_private_keys=False)
            )

            # Encode to UTF-8
            # record_bytes = record_string.encode('utf-8')

            # Calculate length (record + null terminator)
            length = len(record_bytes) + 1

            # Write 4-byte length (little-endian) BEFORE the record
            # For text records, highest byte should be 0
            stream_data.extend(length.to_bytes(4, byteorder="little"))

            # Write record data
            stream_data.extend(record_bytes)

            # Write null terminator
            stream_data.append(0)

    return bytes(stream_data)


# =============================================================================
# Storage Stream (Embedded Images)
# =============================================================================


def parse_storage_stream(
    ole: AltiumOleFile,
    debug: bool = False,
) -> dict[str, bytes]:
    """
    Parse the 'Storage' stream to extract embedded images.

    The Storage stream contains zlib-compressed image data in this format:
    - Header record: |HEADER=Icon storage|Weight=N
    - For each file:
        - 5 bytes: metadata (unknown format, appears to be timestamps)
        - 1 byte: filename length
        - N bytes: filename (full path, UTF-8)
        - 4 bytes: compressed data length (uint32 LE)
        - M bytes: zlib-compressed image data

    Args:
        ole: Open AltiumOleFile instance
        debug: Enable debug output

    Returns:
        Dict mapping filename to decompressed image data
    """
    # Check if Storage exists and is a stream (type 2), not a storage directory
    if not ole.exists("Storage") or ole.get_type("Storage") != 2:
        if debug:
            log.info("DEBUG: No Storage stream found (or it's a directory)")
        return {}

    storage_data = ole.openstream("Storage")
    entries = decode_auxiliary_stream(storage_data, expected_header="Icon storage")
    images = {entry.name: entry.data for entry in entries}
    if debug:
        log.info(
            "DEBUG: Parsed %d Storage entries from %d bytes",
            len(entries),
            len(storage_data),
        )
    return images


def parse_storage_stream_raw(
    ole: AltiumOleFile,
    debug: bool = False,
) -> tuple[dict[str, bytes], dict[str, tuple[bytes, bytes]]]:
    """
    Parse the schematic Storage stream while preserving raw compressed entries.

    Returns:
        Tuple of:
        - Dict mapping filename to decompressed image data (for use by IMAGE records)
        - Dict mapping filename to (binary_header, compressed_data) for round-trip
    """
    if not ole.exists("Storage") or ole.get_type("Storage") != 2:
        return {}, {}

    entries = decode_auxiliary_stream(
        ole.openstream("Storage"), expected_header="Icon storage"
    )
    images = {entry.name: entry.data for entry in entries}
    raw_entries = {
        entry.name: (entry.binary_header, entry.compressed_data) for entry in entries
    }
    if debug:
        log.info("DEBUG: Preserved %d raw Storage entries", len(raw_entries))
    return images, raw_entries


def create_storage_stream(
    images: Mapping[str, bytes] | None = None,
    *,
    raw_entries: Mapping[str, tuple[bytes, bytes]] | None = None,
) -> bytes:
    """
    Create a schematic Storage stream for embedded images.

    Args:
        images: Dict mapping filenames to uncompressed image data (can be None or empty)

    Returns:
        Storage stream bytes ready to write to OLE file
    """
    active_images = images or {}
    compressed = (
        {name: raw[1] for name, raw in raw_entries.items()}
        if raw_entries is not None
        else None
    )
    return encode_auxiliary_stream(
        "Icon storage", active_images.items(), raw_compressed=compressed
    )


# =============================================================================
# Low-Level Byte Parsing
# =============================================================================


def parse_byte_record(record: bytes) -> list[bytes]:
    """
    Parse byte array into list of sub-arrays, splitting on '|' and stopping at null.
    """
    if not record:
        return []

    # Skip leading | if present
    if record[0] == ord("|"):
        record = record[1:]

    # Null terminator stops processing.
    null_index = record.find(b"\x00")
    if null_index != -1:
        record = record[:null_index]

    if not record:
        return []

    result = record.split(b"|")

    # Preserve interior empty pairs but match the historical byte-loop behavior
    # that omitted a final empty pair after a trailing delimiter.
    if result and result[-1] == b"":
        result.pop()

    return result


def _decode_ansi_bytes(data: bytes) -> str:
    try:
        # Strict Windows-1252 is the fast path; it fails only on the five
        # undefined bytes, which decode_altium_ansi reads as Altium does.
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return decode_altium_ansi(data)


def decode_byte_array(byte_array: bytes, *, shadowed: bool = False) -> str:
    """
    Decode one raw record pair the way Altium reads it.

    A pair starting with %UTF8% decodes its key (up to the first '=') as
    Windows-1252 with pipe escapes and its value as UTF-8, with U+FFFD for
    malformed bytes; a bare %UTF8% slice without '=' decodes as UTF-8.
    Any other pair has its pipe escapes resolved at the byte level first (see
    `_process_pipe_escapes_bytes`), then decodes as Windows-1252 with the five
    bytes that code page leaves undefined read as the matching C1 code points,
    so every byte decodes and encodes back to itself.

    ``shadowed`` marks an ordinary pair whose field also has a %UTF8% pair in
    the same record. Altium discards that pair's value (the %UTF8% value
    replaces it in Altium's %UTF8% field read), so Monkey keeps it only to
    write it back and reads it without the designator rule: a doubled 0x8E
    stays one literal 0x8E, which the writer doubles again.
    """
    if not byte_array:
        return ""
    if byte_array.startswith(b"%UTF8%"):
        if b"=" in byte_array:
            raw_key, _, raw_value = byte_array.partition(b"=")
            decoded_key = _decode_ansi_bytes(
                _replace_delimiter_bytes(raw_key, designator_rule=True)
            )
            return f"{decoded_key}={raw_value.decode('utf-8', errors='replace')}"
        return byte_array.decode("utf-8", errors="replace")
    processed = _process_pipe_escapes_bytes(byte_array, designator_rule=not shadowed)
    return _decode_ansi_bytes(processed)


# Altium's designator-text test: a range holding either text reads a doubled
# 0x8E as two pipes instead of one literal 0x8E.
_DESIGNATOR_TEXTS = (b"@DESIGNATOR", b'@"DESIGNATOR')
_PIPE_ESCAPE_BYTES = re.compile(rb"\x8e\x8e|\x8e|\xa6")


def _process_pipe_escapes_bytes(data: bytes, *, designator_rule: bool = True) -> bytes:
    """
    Resolve Altium's pipe escapes in one raw `KEY=VALUE` pair.

    Altium reads the key (up to the first '=') and the value as separate
    ranges (Altium's pair reader) and resolves each with
    Altium's delimiter escape: a single 0x8E is a pipe, and a
    doubled 0x8E is one literal 0x8E, or two pipes when the range holds
    "@DESIGNATOR" or '@"DESIGNATOR'. Byte 0xA6 decodes to U+00A6, which
    Altium's MBCS conversion turns into a pipe, so it is resolved here too.
    """
    if b"\x8e" not in data and b"\xa6" not in data:
        return data
    key, separator, value = data.partition(b"=")
    return (
        _replace_delimiter_bytes(key, designator_rule)
        + separator
        + _replace_delimiter_bytes(value, designator_rule)
    )


def _replace_delimiter_bytes(part: bytes, designator_rule: bool) -> bytes:
    designator = designator_rule and any(text in part for text in _DESIGNATOR_TEXTS)
    doubled = b"||" if designator else b"\x8e"
    return _PIPE_ESCAPE_BYTES.sub(
        lambda match: doubled if len(match.group()) == 2 else b"|", part
    )


_UTF8_FIELD_PREFIX = "%UTF8%"
_EMPTY_PAIR = b"|"
# Empty pairs Altium's writer leaves after a %UTF8% pair (its "||" before the
# next pair's "|") and after a pair that ends in a pipe escape.
_SIDECAR_EMPTY_PAIRS = 2
_PIPE_ESCAPE_EMPTY_PAIRS = 1
# Altium's in-memory pipe escapes: U+00A6 is what it stores for "|", and
# U+008E is the legacy character #142.
_PIPE_ESCAPE_CHARS = ("\x8e", "\xa6")
# The characters .NET String.Trim removes (Char.IsWhiteSpace, the Unicode
# White_Space set); str.strip() would also remove U+001C to U+001F.
_DOTNET_WHITESPACE = (
    "\t\n\x0b\x0c\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)
_PIPE_ESCAPE_CODEPOINTS = frozenset({0x8E, 0xA6})


def _ansi_pair_char_bytes(codepoint: int) -> bytes:
    """
    Port of Altium's escaped string writer(doubleEscape=True).

    U+008E and U+00A6 are the escape byte 0x8E and a pipe is itself; any other
    character is its best-fit ANSI bytes with 0x8E doubled and 0x7C (a
    character whose best fit is a pipe, such as U+FF5C) written as 0x8E.
    """
    if codepoint in _PIPE_ESCAPE_CODEPOINTS:
        return b"\x8e"
    if codepoint == 0x7C:
        return b"|"
    encoded = altium_ansi_best_fit_bytes(codepoint)
    return encoded.replace(b"\x8e", b"\x8e\x8e").replace(b"|", b"\x8e")


_ANSI_PAIR_TRANSLATION = AltiumAnsiTranslation(_ansi_pair_char_bytes)


def _altium_safe_param_value(value: str) -> str:
    """
    Return the value Altium stores when it writes a schematic field.

    As Altium's parameter-value writer stores it (unchanged values not
    kept): a pipe becomes U+00A6 and U+008E is doubled. Altium places each edit at
    the character's index in the original value, so after an inserted U+008E
    later edits land one position early; the port keeps that.
    """
    if "|" not in value and "\x8e" not in value:
        return value
    chars = list(value)
    for index, char in enumerate(value):
        if char == "|":
            chars[index] = "\xa6"
        elif char == "\x8e":
            chars.insert(index, "\x8e")
    return "".join(chars)


def _has_non_ansi_symbols(value: str) -> bool:
    """Altium's non-ANSI test, which decides its %UTF8% sidecar."""

    return any(ord(char) > 0x7E and char != "\x8e" for char in value)


def altium_sidecar_text(value: str) -> str:
    """
    The %UTF8% text Altium's writer stores for ``value``.

    Altium's parameter-value writer stores a pipe as U+00A6 and doubles
    U+008E, and Altium's parameter-list writer trims the %UTF8% value.
    """
    return _altium_safe_param_value(value).strip(_DOTNET_WHITESPACE)


def _encode_altium_sidecar_pair(key: str, safe_value: str) -> bytes:
    """Altium's parameter-list writer's %UTF8% pair: the trimmed value, then "||"."""

    trimmed = safe_value.strip(_DOTNET_WHITESPACE)
    return f"|{_UTF8_FIELD_PREFIX}{key}={trimmed}||".encode("utf-8")


def _encode_altium_ansi_pair(key: str, safe_value: str) -> tuple[bytes, int]:
    """Altium's parameter-list writer's Windows-1252 pair and its trailing empty
    pairs."""

    pair = f"|{key}={safe_value}"
    empty_pairs = 0
    if pair.endswith(_PIPE_ESCAPE_CHARS):
        pair += "|"
        empty_pairs = _PIPE_ESCAPE_EMPTY_PAIRS
    return pair.translate(_ANSI_PAIR_TRANSLATION).encode("latin-1"), empty_pairs


def _encode_explicit_sidecar_pair(key: str, value: str) -> bytes:
    # An explicit %UTF8% field holds stored sidecar text, which the reader
    # keeps as written, so it is written as given; only a pipe a caller set
    # is stored as U+00A6 so the pair cannot split.
    return f"|{key}={value.replace('|', chr(0xA6))}||".encode("utf-8")


def _skip_altium_text_key(key: str, *, skip_private_keys: bool) -> bool:
    if skip_private_keys:
        return key.startswith("_")
    return key.startswith("__") and key.endswith("__")


def _is_empty_unhandled_pair(key: str, raw_value: object) -> bool:
    return "UNHANDLED" in key and str(raw_value) == ""


def _require_schematic_framing(utf8_sidecars: bool) -> None:
    if not utf8_sidecars:
        raise ValueError(
            "Only the schematic framing (utf8_sidecars=True) is written here; "
            "PCB records use altium_pcb_text_codec"
        )


def _encode_altium_field_pairs(
    key: str,
    raw_value: object,
    explicit_keys: set[str],
) -> tuple[list[bytes], int]:
    """
    Encode one field as Altium's parameter-list writer writes it.

    Returns the encoded pairs and how many empty pairs they end with.
    """
    if "UNHANDLED" in key:
        return [_EMPTY_PAIR], 0
    value = str(raw_value)
    if key.startswith(_UTF8_FIELD_PREFIX):
        return [_encode_explicit_sidecar_pair(key, value)], _SIDECAR_EMPTY_PAIRS

    safe_value = _altium_safe_param_value(value)
    ansi_pair, empty_pairs = _encode_altium_ansi_pair(key, safe_value)
    sidecar_key = f"{_UTF8_FIELD_PREFIX}{key}".casefold()
    if _has_non_ansi_symbols(safe_value) and sidecar_key not in explicit_keys:
        return [_encode_altium_sidecar_pair(key, safe_value), ansi_pair], empty_pairs
    return [ansi_pair], empty_pairs


def _encode_altium_text_pairs(
    record: Mapping[str, object],
    *,
    skip_private_keys: bool,
) -> list[bytes]:
    """Encode Altium parameter pairs with UTF-8 sidecars and safe fallbacks."""

    explicit_keys = {
        key.casefold()
        for key in record
        if isinstance(key, str) and key.startswith(_UTF8_FIELD_PREFIX)
    }
    pairs: list[bytes] = []
    written_empty_pairs = 0
    for key, raw_value in record.items():
        if _skip_altium_text_key(key, skip_private_keys=skip_private_keys):
            continue
        if written_empty_pairs and _is_empty_unhandled_pair(key, raw_value):
            # The reader keeps each empty pair as an UNHANDLED field, and this
            # one is framing already written with the field before it.
            written_empty_pairs -= 1
            continue
        field_pairs, written_empty_pairs = _encode_altium_field_pairs(
            key, raw_value, explicit_keys
        )
        pairs.extend(field_pairs)
    return pairs


def encode_altium_record(record: dict, *, utf8_sidecars: bool) -> bytes:
    """
    Encode a record dictionary back to Altium format (round-trip support).

    Handles both text records (key-value pairs) and binary records (PIN, etc.).

    Args:
        record: Dictionary of key-value pairs, or binary record with special keys
        utf8_sidecars: Must be True, the schematic framing of Altium's
            managed writer (a "%UTF8%<KEY>" sidecar for non-ANSI values,
            pipe escapes, best-fit Windows-1252 pairs) that every SchDoc and
            SchLib record uses. It has no default so every writer states the
            framing. PCB records use `altium_pcb_text_codec` instead.

    Returns:
        Bytes for length-prefixed record (text or binary)

    Raises:
        ValueError: utf8_sidecars is False, or a binary record has no data.
    """
    _require_schematic_framing(utf8_sidecars)
    # Check for binary record (e.g., PIN records)
    if record.get("__BINARY_RECORD__", False):
        binary_data = record.get("__BINARY_DATA__")
        if binary_data is None:
            raise ValueError("Binary record missing __BINARY_DATA__")

        # Use original length bytes if available (preserves mode byte for round-trip)
        # This is critical for byte-identical round-trips
        if "__ORIGINAL_LENGTH_BYTES__" in record:
            length_bytes = record["__ORIGINAL_LENGTH_BYTES__"]
        else:
            # Fallback: calculate with 0x01 mode byte (per native serializer parameter implementation)
            length = len(binary_data)
            length_bytes = bytes(
                [
                    length & 0xFF,
                    (length >> 8) & 0xFF,
                    (length >> 16) & 0xFF,
                    0x01,  # Binary mode (native standard)
                ]
            )
        return length_bytes + binary_data

    encoded_pairs = _encode_altium_text_pairs(record, skip_private_keys=True)

    # Join all encoded pairs
    record_bytes = b"".join(encoded_pairs)

    # Add null terminator
    record_bytes += b"\x00"

    # Build length prefix (4 bytes, little-endian)
    length = len(record_bytes)
    length_bytes = length.to_bytes(4, byteorder="little")

    return length_bytes + record_bytes
