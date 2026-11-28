"""Utilities for extracting embedded PCB fonts and 3D model payloads."""

import logging
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .altium_pcb_text_codec import encode_pcb_utf16

log = logging.getLogger(__name__)


def classify_embedded_model_format(filename: str) -> str:
    """
    Classify embedded 3D model format by file extension (case-insensitive).

    Supported classes:
    - step: .step / .stp
    - solidworks: .sldprt / .sldasm
    - parasolid_text: .x_t
    - parasolid_binary: .x_b
    - unknown: everything else
    """
    suffix = Path(str(filename or "")).suffix.lower()
    if suffix in {".step", ".stp"}:
        return "step"
    if suffix in {".sldprt", ".sldasm"}:
        return "solidworks"
    if suffix == ".x_t":
        return "parasolid_text"
    if suffix == ".x_b":
        return "parasolid_binary"
    return "unknown"


def sanitize_embedded_asset_name(name: str, fallback: str) -> str:
    """
    Sanitize embedded asset names for stable filesystem extraction.
    """
    text = str(name or "").strip()
    if not text:
        text = fallback
    text = text.replace("\x00", "").strip()
    text = re.sub(r'[<>:"/\\|?*]+', "_", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or fallback


def _parse_altium_bool(value: object, default: bool = True) -> bool:
    """
    Parse Altium boolean-like values (TRUE/FALSE, 1/0, ON/OFF).
    """
    if value is None:
        return default
    text = str(value).strip().upper()
    if not text:
        return default
    return text not in {"FALSE", "0", "NO", "OFF"}


@dataclass
class EmbeddedFont:
    """
    Embedded TrueType font file.

    Attributes:
        name: Font family name (e.g., "Bunny")
        style: Font style (e.g., "Regular", "Bold")
        filename: Reconstructed filename (e.g., "Bunny-Regular.ttf")
        compressed_data: Zlib-compressed TTF file data
        raw_data: Complete raw binary data
    """

    name: str
    style: str
    compressed_data: bytes
    raw_data: bytes
    face_name: str | None = None
    native_bold: bool | None = None
    native_italic: bool | None = None
    # The record's full name, style name and Windows charset as saved (the
    # name and style above fall back and infer where the record saves none).
    native_full_name: str | None = None
    native_style: str | None = None
    native_charset: int | None = None

    @property
    def filename(self) -> str:
        """
        Get reconstructed filename.
        """
        if self.style and self.style.lower() != "regular":
            if self.style.lower() in self.name.lower():
                return f"{self.name}.ttf"
            return f"{self.name}-{self.style}.ttf"
        return f"{self.name}.ttf"

    def decompress(self) -> bytes:
        """
        Decompress the TTF file data.
        """
        try:
            return zlib.decompress(self.compressed_data)
        except Exception as e:
            log.error(f"Failed to decompress font data: {e}")
            return b""

    def decompressed_payload(self) -> bytes:
        """The decompressed font data (Rust
        ``PcbEmbeddedFont::decompressed_payload``), inflated with zlib's own
        wrapper, its adler32 trailer checked: empty for a payload that
        inflates to nothing.

        Raises:
            ValueError: for a payload that does not inflate or is cut short,
                where ``decompress`` logs and returns empty bytes.
        """
        try:
            return zlib.decompress(self.compressed_data)
        except zlib.error as error:
            raise ValueError(
                f"the embedded font's payload does not inflate: {error}"
            ) from error

    def save_to_file(self, output_path: Path) -> None:
        """
        Save decompressed TTF to file.
        """
        output_path = Path(output_path)
        ttf_data = self.decompress()
        if ttf_data:
            output_path.write_bytes(ttf_data)
            log.info(f"Saved font to {output_path}")
        else:
            log.error("Failed to save font - no data")


@dataclass
class EmbeddedModel:
    """
    Embedded 3D model file.

    Attributes:
        index: Model index (0, 1, 2, ...)
        name: Model filename from Models/Data properties (if available)
        id: Model ID/GUID from Models/Data
        compressed_data: Zlib-compressed model data
        is_embedded: True if model data is embedded
        model_format: Classified format from filename extension
    """

    index: int
    name: str
    id: str
    compressed_data: bytes
    is_embedded: bool = True
    model_format: str = "unknown"

    @property
    def filename(self) -> str:
        """
        Get filename (from name or generated).
        """
        if self.name:
            return self.name
        ext_by_format = {
            "step": "step",
            "solidworks": "sldprt",
            "parasolid_text": "x_t",
            "parasolid_binary": "x_b",
            "unknown": "bin",
        }
        ext = ext_by_format.get(self.model_format, "bin")
        return f"model_{self.index}.{ext}"

    @property
    def is_step(self) -> bool:
        """
        True when classified as STEP by extension.
        """
        return self.model_format == "step"

    def decompress(self) -> bytes:
        """
        Decompress embedded model data.
        """
        try:
            return zlib.decompress(self.compressed_data)
        except Exception as e:
            log.error(f"Failed to decompress model data: {e}")
            return b""

    def save_to_file(self, output_path: Path) -> None:
        """
        Save decompressed model data to file.
        """
        output_path = Path(output_path)
        model_data = self.decompress()
        if model_data:
            output_path.write_bytes(model_data)
            log.info(f"Saved model to {output_path}")
        else:
            log.error("Failed to save model - no data")


def _read_embedded_font_utf16_field(data: bytes, offset: int) -> tuple[str | None, int]:
    """Read Altium's length-prefixed embedded-font UTF-16LE field."""
    if offset + 4 > len(data):
        return None, offset
    field_len = struct.unpack_from("<I", data, offset)[0]
    offset += 4

    # Altium's writer records an empty UTF-16 string as length 2 without
    # writing the corresponding two null bytes. Its reader mirrors this.
    if field_len < 3:
        return "", offset
    if offset + field_len > len(data):
        return None, offset

    raw = data[offset : offset + field_len]
    # codec: embedded-font name fields are UTF-16LE
    text = raw.decode("utf-16-le", errors="ignore").rstrip("\x00").strip()
    return text, offset + field_len


def _infer_embedded_font_style(name1: str, name2: str, style: str) -> str:
    """Normalize style text, inferring it from names when absent."""
    if style:
        return style
    lower = f"{name1} {name2}".lower()
    has_bold = "bold" in lower
    has_italic = "italic" in lower or "oblique" in lower
    if has_bold and has_italic:
        return "Bold Italic"
    if has_bold:
        return "Bold"
    if has_italic:
        return "Italic"
    return ""


def _read_embedded_font_payload(data: bytes, offset: int) -> tuple[bytes | None, int]:
    """Read native bold/italic/charset metadata and one exact zlib payload."""
    metadata_size = 3
    length_size = 4
    if offset + metadata_size + length_size > len(data):
        return None, offset
    offset += metadata_size
    compressed_len = struct.unpack_from("<I", data, offset)[0]
    offset += length_size
    # A payload whose length runs past the stream keeps the bytes present:
    # Altium opens it and keeps the font (probe run
    # 20260928T220314x-reader-probes-pcbdoc-fonts-fresh).
    record_end = min(len(data), offset + compressed_len)
    return data[offset:record_end], record_end


EmbeddedFontsEndReason = Literal[
    "corrupt_zlib_header",
    "payload_does_not_inflate",
    "payload_cut_short",
    "record_past_stream",
    "header_count",
]


@dataclass(frozen=True)
class EmbeddedFontName:
    """An embedded font record's names as saved (Rust ``EmbeddedFontName``):
    its full name and its family (face name), either of which may be
    empty."""

    full_name: str
    family: str

    @property
    def label(self) -> str:
        """The name a message gives the record: its full name, else its
        family; empty for a record that saves neither."""
        return self.full_name or self.family

    def names(self, family: str) -> bool:
        """Whether a Text's font ``family`` names this record, by its full
        name or its family, ignoring case and surrounding spaces; an empty
        name names nothing."""
        wanted = family.strip().lower()
        return bool(wanted) and wanted in (
            self.full_name.strip().lower(),
            self.family.strip().lower(),
        )


@dataclass(frozen=True)
class EmbeddedFontsEnd:
    """Where Altium stops loading a board's embedded fonts (Rust
    ``EmbeddedFontsEnd``). Altium reads as many records as the section's
    Header counts and inflates each payload with zlib. Where the inflate
    fails, the section's load ends there ("The following
    exception occurred whilst loading section EmbeddedFonts6 / Class not
    registered"), and no record from it on gets an entry in Altium's font
    cache, so their fonts count as not embedded. On a payload cut short,
    ZDecompress never returns and Altium stops responding; the load is taken
    to end there too.

    ``loaded`` is how many of the board's ``embedded_fonts``, in order,
    Altium loads; ``record`` the record the load ends at (None for a record
    whose fields run past the stream and for records after the Header
    count); ``reason`` why; ``unread`` the later records, which Altium does
    not read (a record identical to an earlier one is the same font and is
    not repeated)."""

    loaded: int
    record: EmbeddedFontName | None
    reason: EmbeddedFontsEndReason
    unread: tuple[EmbeddedFontName, ...] = ()

    def leaves_unread(self, family: str) -> bool:
        """Whether a Text's font ``family`` names a font the end leaves
        unread: the record the load ends at or a later one, by full name or
        family (``EmbeddedFontName.names``)."""
        names = self.unread if self.record is None else (self.record, *self.unread)
        return any(name.names(family) for name in names)


def _inflate_end(payload: bytes) -> EmbeddedFontsEndReason | None:
    """How ZDecompress, which inflates with zlib's own wrapper, ends on a
    record's payload, as an end of the load: a corrupt or preset-dictionary
    header, deflate data or an adler32 trailer in error, or a stream that
    ends before its final block or its trailer (cut short). None for a
    payload that inflates to its stream end; bytes after it are not read."""
    if not _has_zlib_header(payload):
        return "corrupt_zlib_header"
    decoder = zlib.decompressobj()
    try:
        decoder.decompress(payload)
    except zlib.error:
        return "payload_does_not_inflate"
    return None if decoder.eof else "payload_cut_short"


@dataclass(frozen=True)
class _FramedRecord:
    """One record framed from an ``EmbeddedFonts6/Data`` stream."""

    names: EmbeddedFontName
    payload: bytes
    raw: bytes
    end: int


def _frame_record(data: bytes, offset: int) -> _FramedRecord | None:
    """The record at ``offset``, or None where its fields run past the
    stream (a payload past it keeps the bytes present)."""
    name1, at = _read_embedded_font_utf16_field(data, offset)
    if name1 is None:
        return None
    name2, at = _read_embedded_font_utf16_field(data, at)
    if name2 is None:
        return None
    style, at = _read_embedded_font_utf16_field(data, at)
    if style is None:
        return None
    payload, end = _read_embedded_font_payload(data, at)
    if payload is None:
        return None
    return _FramedRecord(EmbeddedFontName(name1, name2), payload, data[offset:end], end)


def parse_embedded_fonts_section(
    data: bytes, count: int
) -> tuple[list[EmbeddedFont], EmbeddedFontsEnd | None]:
    """The fonts ``parse_embedded_fonts`` reads from an ``EmbeddedFonts6/Data``
    stream, and where the walk of the ``count`` records the section's Header
    counts ends early, or what follows them: a record with a corrupt or
    preset-dictionary zlib header (the later records framed for their
    names), one whose fields run past the stream or a count past the
    records, or records after the count, framed for their names. A payload
    that does not inflate or is cut short is found by
    ``AltiumPcbDoc.embedded_fonts_end``."""

    fonts = parse_embedded_fonts(data)
    offset = 0
    seen: set[bytes] = set()
    for _ in range(count):
        record = None if offset >= len(data) else _frame_record(data, offset)
        if record is None:
            return fonts, EmbeddedFontsEnd(len(seen), None, "record_past_stream")
        loaded = len(seen)
        seen.add(record.raw)
        if not _has_zlib_header(record.payload):
            later = _framed_names(data, record.end, seen)
            return fonts, EmbeddedFontsEnd(
                loaded, record.names, "corrupt_zlib_header", later
            )
        offset = record.end
    loaded = len(seen)
    later = _framed_names(data, offset, seen)
    if later:
        return fonts, EmbeddedFontsEnd(loaded, None, "header_count", later)
    return fonts, None


def _framed_names(
    data: bytes, offset: int, seen: set[bytes]
) -> tuple[EmbeddedFontName, ...]:
    """The names of the records framed from ``offset`` to the end of the
    stream, stopping at one whose fields run past it; a record identical to
    one in ``seen`` is passed over."""
    names: list[EmbeddedFontName] = []
    while offset < len(data):
        record = _frame_record(data, offset)
        if record is None:
            break
        offset = record.end
        if record.raw in seen:
            continue
        seen.add(record.raw)
        names.append(record.names)
    return tuple(names)


def _font_names(font: EmbeddedFont) -> EmbeddedFontName:
    """A parsed record's names as saved."""
    return EmbeddedFontName(font.native_full_name or "", font.face_name or "")


def embedded_fonts_end(
    fonts: list[EmbeddedFont], walk_end: EmbeddedFontsEnd | None
) -> EmbeddedFontsEnd | None:
    """Where Altium's load of these fonts ends: at the first loaded by the
    walk whose payload ZDecompress fails on (``_inflate_end``), else where
    the walk ended (``walk_end``)."""
    limit = len(fonts) if walk_end is None else walk_end.loaded
    for index, font in enumerate(fonts[:limit]):
        reason = _inflate_end(font.compressed_data)
        if reason is None:
            continue
        later = tuple(_font_names(later) for later in fonts[index + 1 : limit])
        walked = (
            ()
            if walk_end is None
            else ((walk_end.record,) if walk_end.record else ()) + walk_end.unread
        )
        return EmbeddedFontsEnd(index, _font_names(font), reason, later + walked)
    return walk_end


def parse_embedded_fonts(data: bytes) -> list[EmbeddedFont]:
    """
    Parse embedded font records from an ``EmbeddedFonts6/Data`` stream.

    Each record is framed by its field and payload lengths. An empty full
    name is still a stored record, and a payload is inflated only on request
    (`EmbeddedFont.decompress`). As Altium loads the section (Altium probe
    runs 20260928T215740-reader-probes-pcbdoc-rerun and
    20260928T220314x-reader-probes-pcbdoc-fonts-fresh): a record identical to
    an earlier one loads as that font; a font whose zlib header is corrupt
    fails the section there, keeping the fonts before it; and the walk stops
    where a name or style length runs past the stream.
    """

    fonts: list[EmbeddedFont] = []
    offset = 0

    while offset < len(data):
        record_start = offset
        name1, offset = _read_embedded_font_utf16_field(data, offset)
        if name1 is None:
            break
        name2, offset = _read_embedded_font_utf16_field(data, offset)
        if name2 is None:
            break
        style, offset = _read_embedded_font_utf16_field(data, offset)
        if style is None:
            break

        saved_style = style
        style = _infer_embedded_font_style(name1, name2, style)
        native_style = data[offset : offset + 3]
        compressed, record_end = _read_embedded_font_payload(data, offset)
        if compressed is None or not _has_zlib_header(compressed):
            break
        raw = data[record_start:record_end]
        offset = record_end
        if any(known.raw_data == raw for known in fonts):
            continue
        font = EmbeddedFont(
            name=name1 or name2 or "EmbeddedFont",
            style=style,
            compressed_data=compressed,
            raw_data=raw,
            face_name=name2,
            native_bold=bool(native_style[0]),
            native_italic=bool(native_style[1]),
            native_full_name=name1,
            native_style=saved_style,
            native_charset=native_style[2],
        )
        fonts.append(font)
        log.debug("Found embedded font: %s", font.filename)

    return fonts


def parse_pcblib_embedded_fonts(data: bytes | None) -> list[EmbeddedFont]:
    """
    Parse the fonts of a PcbLib ``Library/EmbeddedFonts`` stream.

    The stream stores a u32 font count, then records framed as an
    ``EmbeddedFonts6/Data`` stream frames them (the 162 real-world libraries
    that embed fonts store exactly their counted records). The records are
    read as :func:`parse_embedded_fonts` reads PcbDoc Data, without the count;
    a stream too short for its count holds no font.
    """
    if not data or len(data) <= 4:
        return []
    return parse_embedded_fonts(bytes(data[4:]))


def embedded_font_family_name(*, name: str, style: str) -> str:
    """The face name a record derives from its full name and style."""
    name_text = str(name or "").strip()
    style_text = str(style or "").strip()
    if not name_text or not style_text:
        return name_text
    suffix = f" {style_text}"
    if name_text.lower().endswith(suffix.lower()):
        return name_text[: -len(suffix)].strip() or name_text
    hyphen_suffix = f"-{style_text}"
    if name_text.lower().endswith(hyphen_suffix.lower()):
        return name_text[: -len(hyphen_suffix)].strip() or name_text
    return name_text


def build_embedded_font_record(
    *,
    name: str,
    style: str,
    compressed_data: bytes,
    face_name: str | None = None,
    bold: bool | None = None,
    italic: bool | None = None,
) -> bytes:
    """
    Encode one embedded-font record as PcbDoc ``EmbeddedFonts6/Data`` and
    PcbLib ``Library/EmbeddedFonts`` store it.

    The face name is derived from the full name and style unless given; Altium
    stores a face that is not the full name less its style, such as ``SNES``
    for the full name ``SNES Italic`` with no style. The bold and italic
    bytes are derived from the style unless given.
    """

    def _utf16_field(value: str) -> bytes:
        payload = encode_pcb_utf16(str(value or "")) + b"\x00\x00"
        if len(payload) == 2:
            return struct.pack("<I", len(payload))
        return struct.pack("<I", len(payload)) + payload

    compressed = bytes(compressed_data)
    normalized_style = style.casefold()
    bold_byte = int("bold" in normalized_style) if bold is None else int(bold)
    italic_byte = (
        int("italic" in normalized_style or "oblique" in normalized_style)
        if italic is None
        else int(italic)
    )
    face = (
        embedded_font_family_name(name=name, style=style)
        if face_name is None
        else face_name
    )
    return b"".join(
        (
            _utf16_field(name),
            _utf16_field(face),
            _utf16_field(style),
            bytes((bold_byte, italic_byte, 1)),
            struct.pack("<I", len(compressed)),
            compressed,
        )
    )


def _has_zlib_header(payload: bytes) -> bool:
    """Whether ``payload`` starts with a zlib header (RFC 1950) Altium
    inflates from: the deflate method, the check bits, and no preset
    dictionary (FDICT, which ends Altium's load as a corrupt header does)."""
    return (
        len(payload) >= 2
        and payload[0] & 0x0F == 8
        and payload[1] & 0x20 == 0
        and (payload[0] << 8 | payload[1]) % 31 == 0
    )


def extract_embedded_models(
    ole: Any,
    models_data_properties: list[dict[str, object]],
) -> list[EmbeddedModel]:
    """
    Extract embedded 3D models from Models/0, Models/1, etc.

    Args:
        ole: AltiumOleFile instance
        models_data_properties: List of parsed MODEL property dicts from Models/Data

    Returns:
        List of EmbeddedModel objects
    """
    models = []

    for idx, props in enumerate(models_data_properties):
        try:
            # Try to read Models/{idx} stream
            model_data = ole.openstream(["Models", str(idx)])
            model_name = str(props.get("NAME", "") or "")
            model_format = classify_embedded_model_format(model_name)

            model = EmbeddedModel(
                index=idx,
                name=model_name,
                id=str(props.get("ID", "") or ""),
                compressed_data=model_data,
                is_embedded=_parse_altium_bool(props.get("EMBED", True), default=True),
                model_format=model_format,
            )
            models.append(model)

            log.debug(f"Found embedded model: {model.filename} ({model.model_format})")

        except Exception as e:
            log.debug(f"No embedded model at index {idx}: {e}")

    return models
