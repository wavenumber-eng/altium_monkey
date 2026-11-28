"""Container helpers for Draftsman document payloads."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lz4.block import decompress

DraftsmanSourceCompression = Literal["raw", "lz4"]
DraftsmanWriteCompression = Literal["preserve", "raw", "lz4"]

_RAW_XML_PREFIX = b"<Doc"
_COMPRESSED_FLAG = 1
_VARINT_CONTINUATION_BIT = 0x80
_VARINT_VALUE_MASK = 0x7F
_MAX_VARINT_BYTES = 10
_UINT64_MASK = (1 << 64) - 1


class DraftsmanContainerError(ValueError):
    """Raised when a Draftsman container payload cannot be decoded."""


@dataclass(frozen=True)
class DraftsmanContainerPayload:
    """Decoded Draftsman XML bytes plus the source container encoding."""

    xml_bytes: bytes
    source_compression: DraftsmanSourceCompression


def is_raw_draftsman_xml(data: bytes) -> bool:
    """Return true when a Draftsman payload starts with raw XML."""

    return data.startswith(_RAW_XML_PREFIX)


def decode_draftsman_payload(data: bytes) -> DraftsmanContainerPayload:
    """Decode raw XML or K4os LZ4 Draftsman bytes into XML bytes."""

    if is_raw_draftsman_xml(data):
        return DraftsmanContainerPayload(data, "raw")
    return DraftsmanContainerPayload(_decode_lz4_payload(data), "lz4")


def read_draftsman_payload(path: str | Path) -> DraftsmanContainerPayload:
    """Read and decode a Draftsman file from disk."""

    return decode_draftsman_payload(Path(path).read_bytes())


def encode_draftsman_payload(
    xml_bytes: bytes,
    compression: DraftsmanWriteCompression = "raw",
    source_compression: DraftsmanSourceCompression | None = None,
) -> bytes:
    """Encode Draftsman XML bytes for writing to disk."""

    resolved_compression = _resolve_write_compression(compression, source_compression)
    if resolved_compression == "lz4":
        raise NotImplementedError("Draftsman LZ4 write support is not implemented yet")
    if not is_raw_draftsman_xml(xml_bytes):
        raise DraftsmanContainerError("Draftsman XML must start with <Doc")
    return xml_bytes


def write_draftsman_payload(
    path: str | Path,
    xml_bytes: bytes,
    compression: DraftsmanWriteCompression = "raw",
    source_compression: DraftsmanSourceCompression | None = None,
) -> None:
    """Write Draftsman XML bytes to disk using the requested container mode."""

    encoded = encode_draftsman_payload(xml_bytes, compression, source_compression)
    Path(path).write_bytes(encoded)


def _decode_lz4_payload(data: bytes) -> bytes:
    offset = 0
    chunks: list[bytes] = []

    while offset < len(data):
        flags, offset = _read_varint(data, offset)
        uncompressed_size, offset = _read_varint(data, offset)

        if flags & _COMPRESSED_FLAG:
            compressed_size, offset = _read_varint(data, offset)
            payload_end = offset + compressed_size
            _require_available(data, offset, compressed_size)
            payload = data[offset:payload_end]
            offset = payload_end
            chunks.append(decompress(payload, uncompressed_size=uncompressed_size))
            continue

        payload_end = offset + uncompressed_size
        _require_available(data, offset, uncompressed_size)
        chunks.append(data[offset:payload_end])
        offset = payload_end

    # The '<Doc' sniff only chooses the container form; the decoded bytes go to
    # the XML parser as they are (issue 134 audit PY-DWF-005).
    return b"".join(chunks)


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    """
    Read one K4os LZ4Stream varint as Altium's LZ4 reader does.

    K4os.Compression.LZ4.Legacy LZ4Stream.TryReadVarInt adds each byte's low
    seven bits into a 64-bit value and stops at a byte without the
    continuation bit or after the tenth byte (shift 70 >= 64), whatever that
    byte's continuation bit says. Altium opens a file whose varint is ten
    bytes that all carry the continuation bit (probe runs
    20260928T222045-reader-probes-projects-b7 and
    20260928T185010-reader-probes-projects-b3, ADDevelop 26.10.1.6).
    """
    result = 0
    shift = 0

    for _index in range(_MAX_VARINT_BYTES):
        _require_available(data, offset, 1)
        byte_value = data[offset]
        offset += 1
        # Altium's reader masks a 64-bit shift count to six bits and wraps the
        # sum.
        result = (result + ((byte_value & _VARINT_VALUE_MASK) << (shift & 63))) & (
            _UINT64_MASK
        )
        if not byte_value & _VARINT_CONTINUATION_BIT:
            break
        shift += 7

    return result, offset


def _require_available(data: bytes, offset: int, size: int) -> None:
    if size < 0:
        raise DraftsmanContainerError("Draftsman payload size is negative")
    if offset < 0 or offset + size > len(data):
        raise DraftsmanContainerError("Draftsman payload ends unexpectedly")


def _resolve_write_compression(
    compression: DraftsmanWriteCompression,
    source_compression: DraftsmanSourceCompression | None,
) -> DraftsmanSourceCompression:
    if compression == "raw":
        return "raw"
    if compression == "lz4":
        return "lz4"
    if source_compression == "raw":
        return "raw"
    return "raw"
