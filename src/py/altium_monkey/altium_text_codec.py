"""Altium-compatible Windows-1252 text conversion."""

from __future__ import annotations

from collections.abc import Callable

from .altium_cp1252_best_fit_data import CP1252_BEST_FIT

_MANAGED_C1_BYTES = frozenset({0x81, 0x8D, 0x8F, 0x90, 0x9D})
_BMP_LIMIT = 0xFFFF
_CP1252_TO_UNICODE = str.maketrans(
    {
        0x80: 0x20AC,
        0x82: 0x201A,
        0x83: 0x0192,
        0x84: 0x201E,
        0x85: 0x2026,
        0x86: 0x2020,
        0x87: 0x2021,
        0x88: 0x02C6,
        0x89: 0x2030,
        0x8A: 0x0160,
        0x8B: 0x2039,
        0x8C: 0x0152,
        0x8E: 0x017D,
        0x91: 0x2018,
        0x92: 0x2019,
        0x93: 0x201C,
        0x94: 0x201D,
        0x95: 0x2022,
        0x96: 0x2013,
        0x97: 0x2014,
        0x98: 0x02DC,
        0x99: 0x2122,
        0x9A: 0x0161,
        0x9B: 0x203A,
        0x9C: 0x0153,
        0x9E: 0x017E,
        0x9F: 0x0178,
    }
)


def decode_altium_ansi(value: bytes) -> str:
    """Decode code page 1252 with the byte-total .NET compatibility mapping."""

    return value.decode("latin1").translate(_CP1252_TO_UNICODE)


def encode_altium_ansi_lossy(value: str) -> bytes:
    """Encode Altium ANSI exactly for C1 compatibility and replace other gaps."""

    try:
        return value.encode("cp1252")
    except UnicodeEncodeError:
        pass

    encoded = bytearray()
    for character in value:
        codepoint = ord(character)
        if codepoint in _MANAGED_C1_BYTES:
            encoded.append(codepoint)
        else:
            encoded.extend(character.encode("cp1252", errors="replace"))
    return bytes(encoded)


def _exact_ansi_byte(codepoint: int) -> int | None:
    if codepoint in _MANAGED_C1_BYTES:
        return codepoint
    try:
        return chr(codepoint).encode("cp1252")[0]
    except UnicodeEncodeError:
        return None


def altium_ansi_best_fit_bytes(codepoint: int) -> bytes:
    """
    Return the bytes Altium's managed writer produces for one code point.

    Altium encodes with `Encoding.GetEncoding(GetACP())`, whose default
    fallback is Windows best fit: a character outside Windows-1252 becomes a
    similar byte (U+03A9 becomes `O`) from the table Windows reports, and
    otherwise `?`. Altium encodes one UTF-16 unit at a time, so a character
    above U+FFFF (two surrogate halves, neither of which has a byte) becomes
    `??`.
    """
    byte = _exact_ansi_byte(codepoint)
    if byte is None:
        byte = CP1252_BEST_FIT.get(codepoint)
    if byte is not None:
        return bytes([byte])
    return b"??" if codepoint > _BMP_LIMIT else b"?"


class AltiumAnsiTranslation(dict[int, str]):
    """
    A `str.translate` table that writes each code point as byte characters.

    Each code point's bytes are computed once by `to_bytes` and cached as a
    Latin-1 string, so `text.translate(table).encode("latin-1")` yields the
    encoded bytes.
    """

    def __init__(self, to_bytes: Callable[[int], bytes]) -> None:
        super().__init__()
        self._to_bytes = to_bytes

    def __missing__(self, codepoint: int) -> str:
        text = self._to_bytes(codepoint).decode("latin-1")
        self[codepoint] = text
        return text


_BEST_FIT_TRANSLATION = AltiumAnsiTranslation(altium_ansi_best_fit_bytes)


def encode_altium_ansi_best_fit(value: str) -> bytes:
    """Encode text as Altium's managed writer does (Windows-1252 best fit)."""

    return value.translate(_BEST_FIT_TRANSLATION).encode("latin-1")


_NAME_BLOCK_MAX_BYTES = 0xFF


def encode_altium_ansi_name_block(value: str) -> bytes:
    """
    Encode a length-prefixed Altium ANSI name block.

    The block is a u32 little-endian byte count, then a one-byte string length
    and the string's Altium ANSI bytes (the PcbLib footprint-name form). Text
    read with `decode_altium_ansi_name_block` encodes back to the same bytes.

    Raises:
        ValueError: If the text encodes to more than 255 bytes.
    """
    encoded = encode_altium_ansi_lossy(value)
    if len(encoded) > _NAME_BLOCK_MAX_BYTES:
        raise ValueError(
            f"name block text is {len(encoded)} bytes; at most "
            f"{_NAME_BLOCK_MAX_BYTES} fit"
        )
    block = bytes([len(encoded)]) + encoded
    return len(block).to_bytes(4, "little") + block


def decode_altium_ansi_name_block(data: bytes, offset: int = 0) -> tuple[str, int]:
    """
    Decode the length-prefixed Altium ANSI name block at `offset`.

    Every byte decodes to one code point, so the text encodes back to the same
    bytes whichever code page wrote them. Altium's PCB reader frames the block
    by its u32 byte count and reads the name by its one-byte length (probe run
    20260928T184700-reader-probes-pcblib, A_name_block_zero and
    A_name_block_len_overrun): a block of byte count 0 reads an empty name,
    and a name length that runs past the block reads the bytes that follow
    the block (up to the end of `data`), while the next field still starts
    after the block.

    Returns:
        The text and the offset just past the block.

    Raises:
        ValueError: If the u32 prefix or the block's declared bytes run past
            the data.
    """
    start = offset + 4
    if start > len(data):
        raise ValueError(f"name block length truncated at offset {offset}")
    end = start + int.from_bytes(data[offset:start], "little")
    if end > len(data):
        raise ValueError(f"name block at offset {offset} runs past its data")
    if end == start:
        return "", end
    return decode_altium_ansi(data[start + 1 : start + 1 + data[start]]), end
