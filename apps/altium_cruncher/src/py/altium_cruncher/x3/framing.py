"""Bounded binary framing for the internal X3 worker channel."""

from __future__ import annotations

from typing import IO

MAX_FRAME_BYTES = 64 * 1024 * 1024


def _read_exact(stream: IO[bytes], size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = stream.read(size - len(chunks))
        if not chunk:
            raise ValueError("Truncated worker frame")
        chunks.extend(chunk)
    return bytes(chunks)


def read_frame(stream: IO[bytes]) -> bytes | None:
    """Read one frame, distinguishing clean EOF from an incomplete frame."""
    first = stream.read(1)
    if not first:
        return None
    size = int.from_bytes(first + _read_exact(stream, 3), "big")
    if not 0 < size <= MAX_FRAME_BYTES:
        raise ValueError("Worker frame size is outside the channel limit")
    return _read_exact(stream, size)


def write_frame(stream: IO[bytes], payload: bytes) -> None:
    """Write one complete frame and flush before awaiting another request."""
    if not 0 < len(payload) <= MAX_FRAME_BYTES:
        raise ValueError("Worker frame size is outside the channel limit")
    stream.write(len(payload).to_bytes(4, "big") + payload)
    stream.flush()
