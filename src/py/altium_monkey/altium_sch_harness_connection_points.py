"""Codec for the V5 harness connection-point connector side stream."""

from __future__ import annotations

import struct
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass

from .altium_sch_auxiliary_codec import (
    SchAuxiliaryStreamError,
    _decode_managed_auxiliary_stream,
    encode_auxiliary_stream,
)

_STREAM_NAME = "HarnessConnectionPointConnector"
_DATA_VERSION = 1


class HarnessConnectionPointDataError(ValueError):
    """Raised when connector side-stream data is malformed."""


@dataclass(frozen=True, slots=True)
class HarnessConnectionPointConnectorData:
    """One serialized connector reference and its ordered unique pin IDs."""

    connector_id: str
    pin_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HarnessConnectionPointData:
    """One serialized connection-point row."""

    connection_point_id: str
    connectors: tuple[HarnessConnectionPointConnectorData, ...]


class _PayloadReader:
    """The System.IO.BinaryReader reads the connector payload is made of."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    def read_i32(self, field: str) -> int:
        if self.offset + 4 > len(self.data):
            raise HarnessConnectionPointDataError(f"truncated {field}")
        value = struct.unpack_from("<i", self.data, self.offset)[0]
        self.offset += 4
        return value

    def read_string(self, field: str) -> str:
        length = self._read_7bit_length(field)
        end = self.offset + length
        if end > len(self.data):
            raise HarnessConnectionPointDataError(f"truncated {field}")
        raw = self.data[self.offset : end]
        self.offset = end
        # BinaryReader.ReadString decodes UTF-8 with replacement characters.
        # codec: UTF8Encoding without throwOnInvalidBytes, as Altium reads it
        return raw.decode("utf-8", "replace")

    def _read_7bit_length(self, field: str) -> int:
        value = 0
        for shift in range(0, 35, 7):
            if self.offset >= len(self.data):
                raise HarnessConnectionPointDataError(f"truncated {field} length")
            byte = self.data[self.offset]
            self.offset += 1
            if shift == 28 and byte > 0x0F:
                raise HarnessConnectionPointDataError(f"invalid {field} length")
            value |= (byte & 0x7F) << shift
            if byte < 0x80:
                return value
        raise HarnessConnectionPointDataError(f"invalid {field} length")


def _header_without_weight(encoded: bytes) -> bytes:
    header_length = struct.unpack_from("<I", encoded, 0)[0]
    header_end = 4 + header_length
    header = encoded[4:header_end]
    weight = b"|Weight=1"
    if not header.endswith(weight + b"\0"):
        raise HarnessConnectionPointDataError("unexpected auxiliary header encoding")
    replacement = header[: -len(weight + b"\0")] + b"\0"
    return struct.pack("<I", len(replacement)) + replacement + encoded[header_end:]


def _decode_payload(stream: bytes) -> bytes:
    """
    The embedded object Altium's binary blocks data reader reads:
    the header's RECORD and HEADER (not compared, no Weight), then one row,
    loaded when it is a 0xD0 row whatever its name; later rows are not read.
    """
    try:
        entries = _decode_managed_auxiliary_stream(
            stream, expected_header=_STREAM_NAME, row_count=1
        ).entries
    except SchAuxiliaryStreamError as exc:
        raise HarnessConnectionPointDataError(str(exc)) from exc
    return entries[0].data if entries else b""


def decode_harness_connection_point_stream(
    stream: bytes,
    known_points: Callable[[], Collection[str]] | None = None,
) -> tuple[HarnessConnectionPointData, ...]:
    """
    Decode the connector rows
    Altium's harness layout connection point connectors data reader
    applies.

    A payload version above 1 or a count of zero reads no rows, a negative
    count reads none, and bytes after the rows are not read. Otherwise
    Altium collects the document's connection points (``known_points``,
    called at that moment) before the rows; a row whose connection point ID
    is not among them ends after its ID, as Altium's loop continues without
    reading that row's connectors, and the next row starts at the bytes that
    follow. A payload that ends inside a field throws (EndOfStreamException).
    """
    payload = _decode_payload(stream)
    if not payload:
        return ()
    reader = _PayloadReader(payload)
    if reader.read_i32("version") > _DATA_VERSION:
        return ()
    point_count = reader.read_i32("connection-point count")
    if point_count == 0:
        return ()
    known = None if known_points is None else known_points()
    points: list[HarnessConnectionPointData] = []
    for point_index in range(point_count):
        point_id = reader.read_string(f"connection point {point_index} ID")
        if known is not None and point_id not in known:
            continue
        points.append(
            HarnessConnectionPointData(
                point_id, _read_connectors(reader, f"connection point {point_index}")
            )
        )
    return tuple(points)


def _read_connectors(
    reader: _PayloadReader, context: str
) -> tuple[HarnessConnectionPointConnectorData, ...]:
    connectors: list[HarnessConnectionPointConnectorData] = []
    for connector_index in range(reader.read_i32(f"{context} connector count")):
        connector = f"{context} connector {connector_index}"
        connector_id = reader.read_string(f"{connector} ID")
        pin_ids = tuple(
            reader.read_string(f"{connector} pin {pin_index} ID")
            for pin_index in range(reader.read_i32(f"{connector} pin count"))
        )
        connectors.append(HarnessConnectionPointConnectorData(connector_id, pin_ids))
    return tuple(connectors)


def _write_7bit_length(output: bytearray, value: int) -> None:
    while value >= 0x80:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)


def _write_string(output: bytearray, value: str, field: str) -> None:
    try:
        # codec: BinaryWriter strings are UTF-8 (Altium's exporter document V5)
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HarnessConnectionPointDataError(f"{field} is not valid Unicode") from exc
    _write_7bit_length(output, len(encoded))
    output.extend(encoded)


def encode_harness_connection_point_stream(
    points: Iterable[HarnessConnectionPointData],
) -> bytes:
    """Encode managed V5 connector data with its weightless stream header."""
    prepared = tuple(points)
    output = bytearray(struct.pack("<ii", _DATA_VERSION, len(prepared)))
    for point_index, point in enumerate(prepared):
        _write_string(
            output, point.connection_point_id, f"connection point {point_index} ID"
        )
        output.extend(struct.pack("<i", len(point.connectors)))
        for connector_index, connector in enumerate(point.connectors):
            _write_string(
                output,
                connector.connector_id,
                f"connection point {point_index} connector {connector_index} ID",
            )
            output.extend(struct.pack("<i", len(connector.pin_ids)))
            for pin_index, pin_id in enumerate(connector.pin_ids):
                _write_string(
                    output,
                    pin_id,
                    f"connection point {point_index} connector {connector_index} pin {pin_index} ID",
                )
    encoded = encode_auxiliary_stream(_STREAM_NAME, [(_STREAM_NAME, bytes(output))])
    return _header_without_weight(encoded)


__all__ = [
    "HarnessConnectionPointConnectorData",
    "HarnessConnectionPointData",
    "HarnessConnectionPointDataError",
    "decode_harness_connection_point_stream",
    "encode_harness_connection_point_stream",
]
