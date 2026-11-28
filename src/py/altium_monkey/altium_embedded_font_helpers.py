"""Shared helpers for embedded PCB TrueType fonts."""

from __future__ import annotations

from array import array
from collections.abc import Callable
import re
import struct
import sys
from typing import TYPE_CHECKING

from ._altium_font_mapping import (
    EmbeddedFontChoice,
    EmbeddedFontRecord,
    EmbeddedFontResolver,
)
from .altium_embedded_files import embedded_font_family_name

if TYPE_CHECKING:
    from .altium_embedded_files import EmbeddedFont
    from .altium_pcbdoc import AltiumPcbDoc
    from .altium_installed_fonts import InstalledFonts

__all__ = [
    "EmbeddedFontChoice",
    "EmbeddedFontRecord",
    "EmbeddedFontResolver",
    "collection_face_copy_shift",
    "rebased_face_copy",
    "safe_embedded_font_filename_component",
]

_EmbeddedFontResolver = Callable[[str, bool, bool], str | None]

# The 'head' table's magic number, at byte 12 of the table.
_HEAD_MAGIC = b"\x5f\x0f\x3c\xf5"


def _sfnt_directory(data: bytes) -> list[tuple[bytes, int, int, int]] | None:
    """A single font's table directory: (tag, checksum, offset, length) per
    table, or None when the bytes hold no readable directory."""

    if len(data) < 12:
        return None
    count = struct.unpack_from(">H", data, 4)[0]
    if count == 0 or 12 + 16 * count > len(data):
        return None
    return [
        struct.unpack_from(">4sIII", data, 12 + 16 * index) for index in range(count)
    ]


def _table_checksum(block: bytes) -> int:
    """The OpenType table checksum: the sum of the table's big-endian 32-bit
    words, the last padded with zeros."""

    words = array("I", block + b"\0" * (-len(block) % 4))
    if words.itemsize != 4:
        padded = words.tobytes()
        return sum(struct.unpack(f">{len(padded) // 4}I", padded)) & 0xFFFFFFFF
    if sys.byteorder == "little":
        words.byteswap()
    return sum(words) & 0xFFFFFFFF


def _shift_confirmed(
    data: bytes, directory: list[tuple[bytes, int, int, int]], shift: int
) -> bool:
    """Whether every table lies inside the bytes ``shift`` bytes before where
    the directory says, and every table but 'head' (whose checksum field is
    the whole font's) has there the checksum the directory records."""

    for tag, checksum, offset, length in directory:
        start = offset - shift
        if start < 0 or start + length > len(data):
            return False
        if tag != b"head" and _table_checksum(data[start : start + length]) != checksum:
            return False
    return True


def collection_face_copy_shift(data: bytes) -> int | None:
    """How far an embedded TrueType face's tables sit before where its table
    directory says: 0 when the face reads as saved, the shift of a face
    copied out of a TrueType collection, or None when it reads neither way.

    Windows' ``GetFontData`` gives one face of a collection (.ttc) from that
    face's table directory on, but keeps every table offset relative to the
    start of the collection, so each table lies early by the directory's
    offset in the collection. A face reads as saved when its 'head' magic is where the
    directory puts it, or it has no 'head' to check. Otherwise each place
    the magic occurs gives a candidate shift, and a shift is confirmed only
    when every table then lies inside the bytes and every table but 'head'
    has its recorded checksum; the magic of another face of the collection,
    whose tables the copy also holds, does not confirm. A whole collection
    (``ttcf``) reads as saved.
    """

    if data[:4] == b"ttcf":
        return 0
    directory = _sfnt_directory(data)
    if directory is None:
        return None
    head = next((row for row in directory if row[0] == b"head"), None)
    if head is None:
        return 0
    at = head[2] + 12
    if data[at : at + 4] == _HEAD_MAGIC:
        return 0
    confirmed = []
    found = data.find(_HEAD_MAGIC)
    while found >= 0:
        shift = at - found
        if shift > 0 and _shift_confirmed(data, directory, shift):
            confirmed.append(shift)
        found = data.find(_HEAD_MAGIC, found + 1)
    # More than one confirmed shift cannot be told apart: none is guessed.
    return confirmed[0] if len(confirmed) == 1 else None


def rebased_face_copy(data: bytes, shift: int) -> bytes:
    """The face with every table offset in its directory moved ``shift``
    bytes earlier, so each names where its table is; the bytes are
    otherwise unchanged."""

    directory = _sfnt_directory(data)
    if directory is None or shift == 0:
        return data
    rebased = bytearray(data)
    for index, (tag, checksum, offset, length) in enumerate(directory):
        struct.pack_into(
            ">4sIII", rebased, 12 + 16 * index, tag, checksum, offset - shift, length
        )
    return bytes(rebased)


def safe_embedded_font_filename_component(value: str) -> str:
    """Normalize a font name/style token for temp-file caching."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("_") or "font"


def _embedded_font_resolver_for_pcbdoc(
    pcbdoc: AltiumPcbDoc,
    *,
    cache: dict[str, _EmbeddedFontResolver | None],
    installed_fonts: InstalledFonts | None = None,
) -> EmbeddedFontResolver | None:
    """The board's embedded-font resolver (``EmbeddedFontResolver``),
    judged by ``installed_fonts`` (this machine's when None), once per board
    and list in ``cache``; None for a board that embeds no font."""
    board = (
        str(pcbdoc.filepath.resolve()) if pcbdoc.filepath else f"inmemory:{id(pcbdoc)}"
    )
    cache_key = f"{installed_fonts!r}:{board}"
    if cache_key in cache:
        cached = cache[cache_key]
        return cached if isinstance(cached, EmbeddedFontResolver) else None

    if not pcbdoc.embedded_fonts:
        cache[cache_key] = None
        return None

    resolver = EmbeddedFontResolver(
        _embedded_font_records(pcbdoc), installed_fonts=installed_fonts
    )
    cache[cache_key] = resolver
    return resolver


def _embedded_font_records(pcbdoc: AltiumPcbDoc) -> tuple[EmbeddedFontRecord, ...]:
    """Each record Altium loads (``AltiumPcbDoc.embedded_fonts_end``: none
    from the first whose payload ZDecompress fails on, and none after the
    Header count), in record order: every one's payload inflates, and one
    that inflates to nothing has an empty copy, which is refused."""

    end = pcbdoc.embedded_fonts_end
    loaded = (
        pcbdoc.embedded_fonts if end is None else pcbdoc.embedded_fonts[: end.loaded]
    )
    records: list[EmbeddedFontRecord] = []
    for embedded in loaded:
        try:
            ttf_data = embedded.decompressed_payload()
        # The end of the load is at the first payload that does not inflate;
        # one the reader still fails on is an empty copy, refused.
        except ValueError:
            ttf_data = b""
        records.append(_embedded_font_record(embedded, ttf_data or b""))
    return tuple(records)


def _embedded_font_record(
    embedded: EmbeddedFont, ttf_data: bytes
) -> EmbeddedFontRecord:
    """One record as saved (``EmbeddedFontRecord.from_saved``)."""

    return EmbeddedFontRecord.from_saved(*_saved_fields(embedded), ttf_data)


def _saved_fields(embedded: EmbeddedFont) -> tuple[str, str, str, bool, bool, int]:
    """A record's saved full name, family, style name, bold and italic bytes
    and charset, as Altium reads them."""

    full_name = (
        embedded.native_full_name
        if embedded.native_full_name is not None
        else embedded.name
    )
    style_name = (
        embedded.native_style if embedded.native_style is not None else embedded.style
    )
    # A record read from a board saves its family; one made in memory without
    # one takes the family the writer derives from its names (Rust's
    # authoring record does the same).
    family = (
        embedded.face_name
        if embedded.face_name is not None
        else embedded_font_family_name(name=embedded.name, style=embedded.style)
    )
    return (
        full_name,
        family,
        style_name,
        bool(embedded.native_bold),
        bool(embedded.native_italic),
        1 if embedded.native_charset is None else embedded.native_charset,
    )
