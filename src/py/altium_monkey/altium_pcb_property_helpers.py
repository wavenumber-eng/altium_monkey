"""Shared helpers for PCB property-text tokens and payload parsing."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping, Sequence

from .altium_pcb_text_codec import decode_pcb_record, encode_pcb_text_record


def clean_pcb_property_text(value: object) -> str:
    """Normalize a PCB property token into stripped text."""
    return str(value or "").replace("\x00", "").strip()


def decode_dxp_parameter_value(value: object) -> str:
    """Decode DXP parameter-list separators used inside parameter values."""
    text = "" if value is None else str(value)
    return text.replace("{}", "=").replace("[]", "|")


def encode_dxp_parameter_value(value: object) -> str:
    """Encode DXP parameter-list separators used inside parameter values."""
    text = "" if value is None else str(value)
    return text.replace("=", "{}").replace("|", "[]")


def _build_pcb_parameter_record(
    name: object,
    value: object,
    *,
    imported: bool | None,
) -> OrderedDict[str, str]:
    """
    Build one shared PcbDoc/PcbLib parameter-row property mapping.

    The value is stored with the DXP separators; the record writer adds the
    ``UNICODE`` markers and ``UNICODE__`` sidebands Altium writes.
    """
    record: OrderedDict[str, str] = OrderedDict()
    record["NAME"] = str(name)
    record["VALUE"] = encode_dxp_parameter_value(value)
    if imported is not None:
        record["ISIMPORTED"] = "TRUE" if imported else "FALSE"
    return record


def decode_pcb_unicode_sideband(value: object) -> str | None:
    """
    Decode a PCB ``UNICODE__<FIELD>`` sideband code-point list to text.

    Altium PCB property records store the authoritative Unicode text for a
    field as a comma-separated list of decimal UTF-16 code units (for example
    ``UNICODE__VALUE=177,56,86`` decodes to a plus-minus sign followed by
    ``8V``), alongside a
    plain-field fallback whose byte encoding depends on the writing machine's
    ANSI code page. Returns ``None`` when the token is missing or malformed so
    callers can fall back to the plain field.
    """
    if not isinstance(value, str) or not value:
        return None
    units: list[int] = []
    for token in value.split(","):
        # Reject anything int() would tolerate beyond plain decimal digits
        # (signs, whitespace, underscores, non-ASCII digits).
        if not (token.isascii() and token.isdigit()) or len(token.lstrip("0")) > 5:
            return None
        unit = int(token)
        if unit > 0xFFFF:
            return None
        units.append(unit)
    encoded = b"".join(unit.to_bytes(2, "little") for unit in units)
    try:
        # codec: UNICODE__ sideband code units; strict UTF-16 is the held rule
        return encoded.decode("utf-16-le")
    except UnicodeDecodeError:
        return None


def encode_pcb_unicode_sideband(text: str) -> str:
    """
    Encode text as a PCB ``UNICODE__<FIELD>`` sideband code-point list.

    Raises ``ValueError`` for text that is not encodable UTF-16, such as lone
    surrogates.
    """
    try:
        # codec: UNICODE__ sideband code units; strict UTF-16 is the held rule
        encoded = text.encode("utf-16-le")
    except UnicodeEncodeError as error:
        raise ValueError(
            f"Text is not encodable as a UNICODE__ sideband: {error}"
        ) from error
    units = (
        int.from_bytes(encoded[index : index + 2], "little")
        for index in range(0, len(encoded), 2)
    )
    return ",".join(str(unit) for unit in units)


def parse_pcb_int_token(value: object) -> int | None:
    """Parse an integer token that may be stored as text or a float-like string."""
    text = clean_pcb_property_text(value)
    if not text:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError, OverflowError):
        return None


def parse_pcb_int_property(
    properties: Mapping[str, str], key: str, default: int = 0
) -> int:
    """
    Read an integer PCB property, or ``default`` when it is absent or not a number.

    The raw text stays in the caller's property map, so a record whose value
    is not a number still loads and saves unchanged.
    """
    value = parse_pcb_int_token(properties.get(key, ""))
    return default if value is None else value


# Altium's trim removes every character up to and including the space.
_DELPHI_TRIM_CHARS = "".join(chr(code) for code in range(0x21))


def parse_pcb_primitive_properties(text: str) -> dict[str, str]:
    """
    Parse the ``|KEY=VALUE`` property text of a binary Region or ComponentBody.

    Altium trims each key and value, drops a segment without ``=`` and uses
    the first value of a repeated key (reader probes PY_RECORDS-060/073, run
    20260928T184700-reader-probes-pcblib).
    """
    result: dict[str, str] = {}
    for part in text.split("|"):
        key, separator, value = part.partition("=")
        key = key.strip(_DELPHI_TRIM_CHARS)
        if separator and key and key not in result:
            result[key] = value.strip(_DELPHI_TRIM_CHARS)
    return result


def parse_pcb_mils_token_as_internal(value: object) -> int | None:
    """Parse a mil-valued token into internal 1e-4 mil units."""
    text = clean_pcb_property_text(value)
    if not text:
        return None
    if text.lower().endswith("mil"):
        text = text[:-3]
    try:
        return int(round(float(text) * 10000.0))
    except (TypeError, ValueError, OverflowError):
        # A token that is not a finite number (`inf`, `nan`, `1e999`) reads
        # as absent, as a non-number does (Appz #739).
        return None


def parse_pcb_property_payload(payload: bytes) -> dict[str, str]:
    """
    Parse a pipe-delimited PCB property payload into an uppercase-key dict.

    Values are the text Altium reads (`decode_pcb_record`); key-less pairs are
    skipped.
    """
    fields: dict[str, str] = {}
    for key, value in decode_pcb_record(payload).items():
        key_text = key.strip().upper()
        if key_text and not key.startswith("UNHANDLED"):
            fields[key_text] = value
    return fields


def iter_pcb_length_prefixed_property_records(
    data: bytes,
) -> tuple[tuple[bytes, dict[str, str]], ...]:
    """
    Parse packed `[uint32 len][payload]` PCB property records.

    A record cut short by the stream end, and the bytes after it, are not
    read; the records before it are kept, as Altium keeps them (probe runs
    20260928T190001-reader-probes-pcbdoc-c and
    20260928T184700-reader-probes-pcblib: a ViaStructures stream cut inside
    record 20 keeps the 20 links before it; issue 134 audit PY_PCBLIB-019,
    PY_PCBLIB-020, PY_PCBDOC-033).
    """
    records: list[tuple[bytes, dict[str, str]]] = []
    offset = 0
    while offset + 4 <= len(data):
        payload_length = int.from_bytes(data[offset : offset + 4], byteorder="little")
        offset += 4
        end = offset + payload_length
        if end > len(data):
            break
        payload = bytes(data[offset:end])
        records.append((payload, parse_pcb_property_payload(payload)))
        offset = end
    return tuple(records)


def parse_pcb_count_prefixed_property_records(
    data: bytes,
) -> tuple[int, tuple[tuple[bytes, dict[str, str]], ...]]:
    """Parse `[uint32 count][uint32 len][payload]...` property streams."""
    if len(data) < 4:
        # A stream shorter than its count holds no records; Altium keeps the
        # footprint (probe run 20260928T184700-reader-probes-pcblib).
        return 0, ()
    count = int.from_bytes(data[:4], byteorder="little")
    return count, iter_pcb_length_prefixed_property_records(data[4:])


def serialize_pcb_length_prefixed_property_records(
    payloads: Sequence[bytes],
) -> bytes:
    """Serialize packed `[uint32 len][payload]...` PCB property records."""
    result = bytearray()
    for payload in payloads:
        result.extend(len(payload).to_bytes(4, byteorder="little"))
        result.extend(payload)
    return bytes(result)


def serialize_pcb_count_prefixed_property_records(
    payloads: Sequence[bytes],
    *,
    count: int | None = None,
) -> bytes:
    """Serialize a count-prefixed PCB property stream from raw payloads."""
    record_count = len(payloads) if count is None else int(count)
    result = bytearray(record_count.to_bytes(4, byteorder="little"))
    result.extend(serialize_pcb_length_prefixed_property_records(payloads))
    return bytes(result)


def set_pcb_text_property(
    props: dict[str, str],
    key: str,
    value: str,
    *,
    keep_if_present: bool = True,
) -> None:
    """Set or remove a text property token while preserving optional presence."""
    text = str(value or "")
    if text or (keep_if_present and key in props):
        props[key] = text
    else:
        props.pop(key, None)


class PcbPropertyRecordMixin:
    """Shared typed-property roundtrip behavior for PCB text payload records."""

    properties: dict[str, str]
    _typed_signature_at_parse: tuple | None

    def _typed_signature(self) -> tuple:
        raise NotImplementedError("_typed_signature")

    def _sync_typed_fields_to_properties(self) -> None:
        raise NotImplementedError

    def to_record(self) -> dict[str, str]:
        if self._typed_signature_at_parse != self._typed_signature():
            self._sync_typed_fields_to_properties()
        return dict(self.properties or {})


class PcbLengthPrefixedPropertyRecordMixin(PcbPropertyRecordMixin):
    """Shared length-prefixed serialization for PCB property payload records."""

    raw_record_payload: bytes | None
    _properties_raw_signature: tuple | None

    def _properties_signature(self) -> tuple:
        raise NotImplementedError("_properties_signature")

    def can_passthrough_raw_payload(self) -> bool:
        return (
            self.raw_record_payload is not None
            and self._properties_raw_signature is not None
            and self._properties_raw_signature == self._properties_signature()
        )

    def serialize_record(self) -> bytes:
        if self._typed_signature_at_parse != self._typed_signature():
            self._sync_typed_fields_to_properties()
        if self.can_passthrough_raw_payload() and self.raw_record_payload is not None:
            return (
                len(self.raw_record_payload).to_bytes(4, byteorder="little")
                + self.raw_record_payload
            )
        return encode_pcb_text_record(self.properties, source=self.raw_record_payload)
