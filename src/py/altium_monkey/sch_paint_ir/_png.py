"""Bounded decoding for Paint IR's deliberately narrow PNG profile."""

from __future__ import annotations

import struct
import zlib
from hashlib import sha256


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SEMANTIC_PREFIX = b"sch-paint-rgba8-a0\x00"


class PaintPngError(ValueError):
    """A PNG resource violates the Paint IR safe-image profile."""


class _Inflater:
    def __init__(self) -> None:
        self._value = zlib.decompressobj()

    @property
    def eof(self) -> bool:
        return self._value.eof

    @property
    def unused_data(self) -> bytes:
        return self._value.unused_data

    @property
    def unconsumed_tail(self) -> bytes:
        return self._value.unconsumed_tail

    def decompress(self, data: bytes | memoryview, max_length: int) -> bytes:
        return self._value.decompress(data, max_length)


class _RasterSink:
    def __init__(self, width: int, height: int, collect: bool) -> None:
        self.row_size = width * 4
        self.height = height
        self.previous = bytes(self.row_size)
        self.rows = 0
        self._rgba = bytearray() if collect else None
        self._digest = sha256(_SEMANTIC_PREFIX + struct.pack(">II", width, height))

    def consume(self, filtered_row: bytearray) -> None:
        if self.rows >= self.height:
            raise PaintPngError("PNG decoded bytes exceed declared dimensions")
        filter_kind = filtered_row[0]
        if filter_kind > 4:
            raise PaintPngError("PNG row uses an invalid filter")
        current = _unfilter_row(filter_kind, bytes(filtered_row[1:]), self.previous)
        self._digest.update(current)
        if self._rgba is not None:
            self._rgba.extend(current)
        self.previous = current
        self.rows += 1
        filtered_row.clear()

    def finish(self) -> tuple[bytes, str]:
        if self.rows != self.height:
            raise PaintPngError("PNG decoded byte count does not match dimensions")
        rgba = b"" if self._rgba is None else bytes(self._rgba)
        return rgba, f"sha256:{self._digest.hexdigest()}"


class _PngStream:
    def __init__(self, width: int, height: int, collect: bool) -> None:
        self.width = width
        self.height = height
        self.state = "ihdr"
        self.inflater = _Inflater()
        self.filtered_row = bytearray()
        self.sink = _RasterSink(width, height, collect)

    def accept(self, kind: bytes, data: memoryview) -> bool:
        if self.state == "ihdr":
            self.state = _accept_ihdr(kind, data, self.width, self.height)
            return False
        if self.state in {"idat", "idat_body"} and kind == b"IDAT":
            _inflate_part(self.inflater, data, self.filtered_row, self.sink)
            self.state = "idat_body"
            return False
        if self.state == "idat_body" and kind == b"IEND" and not data:
            return True
        raise PaintPngError("PNG contains a disallowed or out-of-order chunk")

    def finish(self) -> tuple[bytes, str]:
        return _finish_inflate(self.inflater, self.filtered_row, self.sink)


def decode_rgba8_png(encoded: bytes, width: int, height: int) -> bytes:
    """Validate and decode one non-interlaced RGBA8 PNG without Pillow."""
    rgba, _resource_id = _decode_png(encoded, width, height, collect=True)
    return rgba


def validate_rgba8_png(encoded: bytes, width: int, height: int) -> str:
    """Validate one resource with only a scanline buffer and return its semantic ID."""
    _rgba, resource_id = _decode_png(encoded, width, height, collect=False)
    return resource_id


def semantic_resource_id(width: int, height: int, rgba: bytes) -> str:
    """Return the A0 decoded-pixel content identity."""
    preimage = _SEMANTIC_PREFIX + struct.pack(">II", width, height) + rgba
    return f"sha256:{sha256(preimage).hexdigest()}"


def _decode_png(
    encoded: bytes, width: int, height: int, *, collect: bool
) -> tuple[bytes, str]:
    if not encoded.startswith(_PNG_SIGNATURE):
        raise PaintPngError("invalid PNG signature")
    encoded_view = memoryview(encoded)
    offset = len(_PNG_SIGNATURE)
    stream = _PngStream(width, height, collect)
    try:
        while offset < len(encoded):
            kind, data, offset = _read_chunk(encoded, encoded_view, offset)
            if stream.accept(kind, data):
                if offset != len(encoded):
                    raise PaintPngError("trailing bytes after PNG IEND")
                return stream.finish()
    except zlib.error as error:
        raise PaintPngError("PNG has an invalid zlib stream") from error
    raise PaintPngError("PNG is missing IEND")


def _read_chunk(
    encoded: bytes, encoded_view: memoryview, offset: int
) -> tuple[bytes, memoryview, int]:
    if len(encoded) - offset < 12:
        raise PaintPngError("truncated PNG chunk")
    length = int.from_bytes(encoded[offset : offset + 4], "big")
    end = offset + 12 + length
    if end > len(encoded):
        raise PaintPngError("PNG chunk exceeds encoded bytes")
    kind = encoded[offset + 4 : offset + 8]
    data = encoded_view[offset + 8 : offset + 8 + length]
    expected_crc = int.from_bytes(encoded[offset + 8 + length : end], "big")
    actual_crc = zlib.crc32(data, zlib.crc32(kind)) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise PaintPngError("PNG chunk CRC mismatch")
    return kind, data, end


def _accept_ihdr(kind: bytes, data: memoryview, width: int, height: int) -> str:
    if kind != b"IHDR" or len(data) != 13:
        raise PaintPngError("PNG must begin with one 13-byte IHDR")
    header = struct.unpack(">IIBBBBB", data)
    if header != (width, height, 8, 6, 0, 0, 0):
        raise PaintPngError("PNG IHDR does not match RGBA8 resource metadata")
    return "idat"


def _finish_inflate(
    inflater: _Inflater, filtered_row: bytearray, sink: _RasterSink
) -> tuple[bytes, str]:
    if filtered_row:
        raise PaintPngError("PNG decoded byte count does not match dimensions")
    if not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise PaintPngError("PNG has an invalid or trailing zlib stream")
    return sink.finish()


def _inflate_part(
    inflater: _Inflater,
    part: memoryview,
    filtered_row: bytearray,
    sink: _RasterSink,
) -> None:
    pending: bytes | memoryview = part
    stride = sink.row_size + 1
    while pending:
        output = inflater.decompress(pending, stride - len(filtered_row))
        filtered_row.extend(output)
        pending = inflater.unconsumed_tail
        if len(filtered_row) == stride:
            sink.consume(filtered_row)
        elif not pending:
            break


def _unfilter_row(filter_kind: int, row: bytes, previous: bytes) -> bytes:
    result = bytearray(len(row))
    for index, value in enumerate(row):
        left = result[index - 4] if index >= 4 else 0
        above = previous[index]
        upper_left = previous[index - 4] if index >= 4 else 0
        predictor = _filter_predictor(filter_kind, left, above, upper_left)
        result[index] = (value + predictor) & 0xFF
    return bytes(result)


def _filter_predictor(kind: int, left: int, above: int, upper_left: int) -> int:
    if kind == 0:
        return 0
    if kind == 1:
        return left
    if kind == 2:
        return above
    if kind == 3:
        return (left + above) // 2
    return _paeth(left, above, upper_left)


def _paeth(left: int, above: int, upper_left: int) -> int:
    prediction = left + above - upper_left
    left_distance = abs(prediction - left)
    above_distance = abs(prediction - above)
    upper_left_distance = abs(prediction - upper_left)
    if left_distance <= above_distance and left_distance <= upper_left_distance:
        return left
    if above_distance <= upper_left_distance:
        return above
    return upper_left


__all__ = (
    "PaintPngError",
    "decode_rgba8_png",
    "semantic_resource_id",
    "validate_rgba8_png",
)
