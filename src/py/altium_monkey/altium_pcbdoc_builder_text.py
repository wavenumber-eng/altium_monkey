"""
Text/WideStrings helpers for `PcbDocBuilder`.

`Texts6/Data` depends on `WideStrings6/Data`, so builder-owned PCB text
authoring needs a small typed helper layer rather than raw stream assembly.
"""

from __future__ import annotations

import struct
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping, Sequence

from .altium_pcb_enums import (
    PcbBarcodeKind,
    PcbBarcodeRenderMode,
    PcbTextJustification,
    PcbTextKind,
)
from .altium_pcb_layer_ref import (
    PcbLayerRegistry,
    PcbLayerLike,
    _coerce_pcb_authoring_layer_storage,
)
from .altium_pcb_stream_helpers import read_binary_record_stream
from .altium_record_pcb__text import AltiumPcbText
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer
from .altium_pcb_text_codec import decode_pcb_utf16, encode_pcb_utf16

if TYPE_CHECKING:
    from .altium_ole import AltiumOleFile
    from .altium_text_to_polygon import (
        StrokeTextResult,
        TextPolygonResult,
        TrueTypeTextRenderer,
    )

# The 93-byte barcode block is reused for ordinary text records too. These
# defaults are the stable builder values for simple authored PCB text records.
PCB_TEXT_BARCODE_FULL_WIDTH_MILS = 1050.0
PCB_TEXT_BARCODE_FULL_HEIGHT_MILS = 210.0
PCB_TEXT_BARCODE_MARGIN_MILS = 20.0
PCB_TEXT_BARCODE_MIN_WIDTH_MILS = 0.0
# Internal units (1/10000 mil) per millimetre.
_UNITS_PER_MM = 10000.0 / 0.0254

_TT_RENDERER: "TrueTypeTextRenderer | None" = None

PcbTextKindInput = str | PcbTextKind
PcbStrokeFontTypeInput = int | str


def _normalize_text_kind(font_kind: PcbTextKindInput) -> PcbTextKind:
    if isinstance(font_kind, PcbTextKind):
        return font_kind
    try:
        return PcbTextKind(str(font_kind).strip().lower())
    except ValueError as exc:
        raise ValueError("font_kind must be one of: stroke, truetype, barcode") from exc


def normalize_stroke_font_type(stroke_font_type: PcbStrokeFontTypeInput) -> int:
    """
    Normalize public stroke-font labels or native ids to Altium ids 1, 2, or 3.
    """
    if isinstance(stroke_font_type, int):
        if stroke_font_type in (1, 2, 3):
            return int(stroke_font_type)
        raise ValueError("stroke_font_type must be default, sans-serif, or serif")

    normalized = str(stroke_font_type).strip().lower().replace("_", "-")
    normalized = " ".join(normalized.split())
    aliases = {
        "1": 1,
        "default": 1,
        "default-stroke": 1,
        "2": 2,
        "sans": 2,
        "sans-serif": 2,
        "sans serif": 2,
        "3": 3,
        "serif": 3,
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise ValueError(
            "stroke_font_type must be default, sans-serif, or serif"
        ) from exc


@dataclass(frozen=True)
class PcbDocWideStringEntry:
    index: int
    value: str


@dataclass(frozen=True)
class PcbDocWideStringsData:
    entries: tuple[PcbDocWideStringEntry, ...]

    @classmethod
    def from_bytes(cls, data: bytes) -> "PcbDocWideStringsData":
        mapping = parse_widestrings6_stream(data)
        return cls.from_mapping(mapping)

    @classmethod
    def from_mapping(cls, table: Mapping[int, str]) -> "PcbDocWideStringsData":
        return cls(
            entries=tuple(
                PcbDocWideStringEntry(index=int(index), value=value)
                for index, value in sorted(table.items())
            )
        )

    @classmethod
    def empty(cls) -> "PcbDocWideStringsData":
        return cls(entries=())

    @property
    def entry_count(self) -> int:
        return len(self.entries)

    def get_value(self, index: int) -> str | None:
        return next(
            (entry.value for entry in self.entries if entry.index == index), None
        )

    def to_mapping(self) -> dict[int, str]:
        return {entry.index: entry.value for entry in self.entries}

    def with_value(self, index: int, value: str) -> "PcbDocWideStringsData":
        table = self.to_mapping()
        table[int(index)] = value
        return PcbDocWideStringsData.from_mapping(table)

    def build_header(self) -> bytes:
        return struct.pack("<I", self.entry_count)

    def build_stream(self) -> bytes:
        return build_widestrings6_stream(self.to_mapping())


@dataclass(frozen=True)
class PcbDocTexts6Data:
    texts: tuple[AltiumPcbText, ...]

    @classmethod
    def from_bytes(
        cls,
        data: bytes,
        widestrings_table: Mapping[int, str] | None = None,
    ) -> "PcbDocTexts6Data":
        return cls(texts=parse_text_stream(data, widestrings_table))

    @classmethod
    def from_texts(cls, texts: Sequence[AltiumPcbText]) -> "PcbDocTexts6Data":
        return cls(texts=tuple(texts))

    @classmethod
    def empty(cls) -> "PcbDocTexts6Data":
        return cls(texts=())

    @property
    def record_count(self) -> int:
        return len(self.texts)

    def build_header(self) -> bytes:
        return struct.pack("<I", self.record_count)

    def build_stream(self) -> bytes:
        return build_text_stream(self.texts)


def parse_widestrings6_stream(data: bytes) -> dict[int, str]:
    """
    Parse raw `WideStrings6/Data` bytes into an index->text mapping.

    Each entry is a u32 index and a u32 byte count; a count above 2 is
    followed by that many bytes of UTF-16LE text ending in a two-byte NUL,
    and a count of 2 or less has no text bytes. A truncated entry ends the
    table.
    """
    strings: dict[int, str] = {}
    offset = 0
    while offset + 8 <= len(data):
        index, length = struct.unpack_from("<II", data, offset)
        offset += 8
        if length <= 2:
            strings[index] = ""
            continue
        if offset + length > len(data):
            break
        text_bytes = data[offset : offset + length - 2]
        strings[index] = decode_pcb_utf16(text_bytes[: len(text_bytes) & ~1])
        offset += length
    return strings


def parse_widestrings6(ole: "AltiumOleFile") -> dict[int, str]:
    """Parse `WideStrings6/Data` from an open PcbDoc (empty when absent)."""
    if not ole.exists(["WideStrings6", "Data"]):
        return {}
    return parse_widestrings6_stream(ole.openstream(["WideStrings6", "Data"]))


def build_widestrings6_stream(table: Mapping[int, str]) -> bytes:
    """
    Serialize a WideStrings index table back into `WideStrings6/Data` bytes.
    """
    out = bytearray()
    for index in sorted(int(key) for key in table.keys()):
        value = table[index]
        out.extend(struct.pack("<I", index))
        if value == "":
            out.extend(struct.pack("<I", 2))
            continue
        payload = encode_pcb_utf16(value) + b"\x00\x00"
        out.extend(struct.pack("<I", len(payload)))
        out.extend(payload)
    return bytes(out)


def parse_text_stream(
    data: bytes,
    widestrings_table: Mapping[int, str] | None = None,
) -> tuple[AltiumPcbText, ...]:
    """
    Parse `Texts6/Data` into TEXT objects, resolving WideStrings content.
    """
    table = dict(widestrings_table or {})
    texts = read_binary_record_stream(data, AltiumPcbText)
    for text in texts:
        text.resolve_text_content(table)
        text._raw_binary_signature = text._state_signature()
    return tuple(texts)


def build_text_stream(texts: Sequence[AltiumPcbText]) -> bytes:
    """
    Serialize TEXT objects back into `Texts6/Data`.
    """
    return b"".join(text.serialize_to_binary() for text in texts)


def allocate_missing_widestring_indices(
    texts: Sequence[AltiumPcbText],
    table: dict[int, str],
) -> None:
    """
    Assign deterministic WideStrings indices for any authored text records.
    """
    # Altium numbers a new board's strings from 0 in Texts6 order.
    next_index = max(table) + 1 if table else 0
    for text in texts:
        if text.widestring_index is not None:
            continue
        while next_index in table:
            next_index += 1
        text.widestring_index = next_index
        next_index += 1


def build_authored_text(
    *,
    text: str,
    position_mils: tuple[float, float],
    height_mils: float,
    layer: PcbLayerLike = PcbLayer.TOP_OVERLAY,
    rotation_degrees: float = 0.0,
    stroke_width_mils: float = 10.0,
    font_kind: PcbTextKindInput = PcbTextKind.STROKE,
    stroke_font_type: PcbStrokeFontTypeInput = "default",
    font_name: str = "Arial",
    bold: bool = False,
    italic: bool = False,
    is_comment: bool = False,
    is_designator: bool = False,
    is_mirrored: bool = False,
    is_inverted: bool = False,
    inverted_margin_mils: float = 0.0,
    use_inverted_rectangle: bool = False,
    inverted_rectangle_size_mils: tuple[float, float] | None = None,
    is_frame: bool = False,
    frame_size_mils: tuple[float, float] | None = None,
    text_justification: int | PcbTextJustification | None = None,
    barcode_kind: int | PcbBarcodeKind = PcbBarcodeKind.CODE_39,
    barcode_render_mode: int
    | PcbBarcodeRenderMode = PcbBarcodeRenderMode.BY_FULL_WIDTH,
    barcode_full_size_mils: tuple[float, float] | None = None,
    barcode_margin_mils: tuple[float, float] = (
        PCB_TEXT_BARCODE_MARGIN_MILS,
        PCB_TEXT_BARCODE_MARGIN_MILS,
    ),
    barcode_min_width_mils: float = PCB_TEXT_BARCODE_MIN_WIDTH_MILS,
    barcode_show_text: bool = True,
    barcode_inverted: bool = True,
    registry: PcbLayerRegistry | None = None,
) -> AltiumPcbText:
    """
    Create a modern authored TEXT record from first principles.

    Builder-authored text follows the same ordinary PCB text defaults used by
    parsed boards. Supported variants are:
    - stroke-font flavor (`font_type=0`, `stroke_font_type=1`)
    - TrueType flavor (`font_type=1`, `stroke_font_type=1`)
    """
    text_kind = _normalize_text_kind(font_kind)
    resolved_stroke_font_type = normalize_stroke_font_type(stroke_font_type)
    layer_storage = _coerce_pcb_authoring_layer_storage(layer, registry=registry)
    layer_id = layer_storage.legacy_layer_id
    text_record = AltiumPcbText()
    text_record.layer = layer_id
    text_record.net_index = None
    text_record.component_index = None
    text_record.polygon_index = PCB_UNLINKED_INDEX
    text_record.union_index = 0xFFFFFFFF
    text_record.text_union_index = 0
    text_record.user_routed = True
    text_record.is_locked = False
    text_record.is_keepout = False
    text_record.x = text_record._to_internal_units(position_mils[0])
    text_record.y = text_record._to_internal_units(position_mils[1])
    text_record.height = text_record._to_internal_units(height_mils)
    text_record.rotation = float(rotation_degrees)
    text_record.stroke_width = text_record._to_internal_units(stroke_width_mils)
    text_record.width = text_record.stroke_width
    text_record.is_mirrored = bool(is_mirrored)
    text_record.is_comment = bool(is_comment)
    text_record.is_designator = bool(is_designator)
    text_record.text_content = text
    text_record.font_name = font_name
    text_record.barcode_font_name = font_name
    barcode_full_width_mils, barcode_full_height_mils = (
        barcode_full_size_mils
        if barcode_full_size_mils is not None
        else (PCB_TEXT_BARCODE_FULL_WIDTH_MILS, PCB_TEXT_BARCODE_FULL_HEIGHT_MILS)
    )
    if text_kind == PcbTextKind.BARCODE:
        barcode_full_width_mils, barcode_min_width_mils = _resolve_barcode_widths_mils(
            text=text,
            barcode_kind=int(barcode_kind),
            barcode_render_mode=int(barcode_render_mode),
            barcode_full_width_mils=float(barcode_full_width_mils),
            barcode_min_width_mils=float(barcode_min_width_mils),
        )
    barcode_x_margin_mils, barcode_y_margin_mils = barcode_margin_mils
    text_record.barcode_full_width = text_record._to_internal_units(
        barcode_full_width_mils
    )
    text_record.barcode_full_height = text_record._to_internal_units(
        barcode_full_height_mils
    )
    text_record.barcode_x_margin = text_record._to_internal_units(barcode_x_margin_mils)
    text_record.barcode_y_margin = text_record._to_internal_units(barcode_y_margin_mils)
    text_record.barcode_min_width = text_record._to_internal_units(
        barcode_min_width_mils
    )
    text_record.barcode_kind = int(barcode_kind)
    text_record.barcode_render_mode = int(barcode_render_mode)
    text_record.barcode_inverted = bool(barcode_inverted)
    text_record.barcode_show_text = bool(barcode_show_text)
    if text_kind == PcbTextKind.BARCODE:
        _apply_matrix_barcode_sizes(text_record)
    text_record.textbox_rect_justification = 3
    text_record.is_justification_valid = False
    text_record.advance_snapping = False
    text_record.snap_point_x = text_record.x
    text_record.snap_point_y = text_record.y
    text_record.barcode_layer_v7 = layer_storage.v7_saved_layer_id
    text_record._original_sr1_len = 252
    text_record.is_inverted = bool(is_inverted)
    text_record.margin_border_width = text_record._to_internal_units(
        inverted_margin_mils
    )
    text_record.use_inverted_rectangle = bool(use_inverted_rectangle)
    if inverted_rectangle_size_mils is not None:
        rect_width_mils, rect_height_mils = inverted_rectangle_size_mils
        text_record.textbox_rect_width = text_record._to_internal_units(rect_width_mils)
        text_record.textbox_rect_height = text_record._to_internal_units(
            rect_height_mils
        )
    text_record.is_frame = bool(is_frame)
    if frame_size_mils is not None:
        frame_width_mils, frame_height_mils = frame_size_mils
        if frame_width_mils <= 0.0 or frame_height_mils <= 0.0:
            raise ValueError("frame_size_mils must contain positive width and height")
        text_record.textbox_rect_width = text_record._to_internal_units(
            frame_width_mils
        )
        text_record.textbox_rect_height = text_record._to_internal_units(
            frame_height_mils
        )
    elif text_record.is_frame:
        raise ValueError("frame_size_mils is required when is_frame is True")
    if text_justification is not None:
        text_record.textbox_rect_justification = int(text_justification)
        text_record.is_justification_valid = True

    if text_kind == PcbTextKind.TRUETYPE:
        text_record.font_type = 1
        text_record._font_type_offset43 = 1
        text_record.stroke_font_type = resolved_stroke_font_type
        text_record.is_bold = bool(bold)
        text_record.is_italic = bool(italic)
        textbox_width_mils, textbox_height_mils = _measure_truetype_textbox_mils(
            text=text,
            font_name=font_name,
            height_mils=height_mils,
            bold=bool(bold),
            italic=bool(italic),
        )
        if inverted_rectangle_size_mils is None and frame_size_mils is None:
            text_record.textbox_rect_width = text_record._to_internal_units(
                textbox_width_mils
            )
            text_record.textbox_rect_height = text_record._to_internal_units(
                textbox_height_mils
            )
    elif text_kind == PcbTextKind.BARCODE:
        text_record.font_type = 2
        # Native saves keep the legacy font-type byte as stroke text. The
        # actual barcode discriminator is stored in the barcode block's
        # TextKind byte.
        text_record._font_type_offset43 = 0
        text_record.stroke_font_type = resolved_stroke_font_type
        text_record.is_bold = bool(bold)
        text_record.is_italic = bool(italic)
        text_record.textbox_rect_width = text_record.barcode_full_width
        text_record.textbox_rect_height = text_record.barcode_full_height
    else:
        text_record.font_type = 0
        text_record._font_type_offset43 = 0
        text_record.stroke_font_type = resolved_stroke_font_type
        if text_justification is None:
            text_record.textbox_rect_justification = 5
        text_record.is_bold = False
        text_record.is_italic = False
    if text_record.is_justification_valid:
        _anchor_justified_text(text_record)
    return text_record


def _anchor_justified_text(text_record: AltiumPcbText) -> None:
    """
    Tie a justified Text's X/Y and snap point together as Altium saves them.

        While the justification-valid flag is set, Altium keeps the
        justification's point on the Text's box in the snap point and derives
        X/Y from it. A single-line Text's
        authored position is that point, and X/Y is the snap point less the
        point's offset on the measured text box. A frame's position is its
        lower-left corner, and its snap point is the point on the frame, as
        Altium's own frames store it (and the Rust `PcbTextSpec`).
    """
    from .altium_pcb_text_geometry import (
        pcb_text_justification_offset_units,
        pcb_text_position_from_snap_point,
    )

    if text_record.is_frame:
        frame = (
            0.0,
            0.0,
            float(text_record.textbox_rect_width),
            float(text_record.textbox_rect_height),
        )
        dx, dy = pcb_text_justification_offset_units(frame, text_record)
        text_record.snap_point_x = text_record.x + dx
        text_record.snap_point_y = text_record.y + dy
        return
    position = pcb_text_position_from_snap_point(text_record, _render_installed)
    if position is not None:
        text_record.x, text_record.y = position


def _render_installed(
    local: AltiumPcbText,
) -> StrokeTextResult | TextPolygonResult | None:
    """A Text drawn in the installed fonts, TrueType on Altium's GDI layout,
    as the builder measures it."""
    from .altium_text_to_polygon import render_pcb_text

    renderer = _get_truetype_renderer()
    placement = None
    if local.font_type == 1:
        placement = renderer.gdi_font_placement(
            local.font_name or "Arial",
            local.height,
            is_bold=local.is_bold,
            is_italic=local.is_italic,
        )
    return render_pcb_text(
        local, truetype_renderer=renderer, truetype_gdi_placement=placement
    )


def _resolve_barcode_widths_mils(
    *,
    text: str,
    barcode_kind: int,
    barcode_render_mode: int,
    barcode_full_width_mils: float,
    barcode_min_width_mils: float,
) -> tuple[float, float]:
    module_count = _barcode_module_count(text=text, barcode_kind=barcode_kind)
    if module_count <= 0:
        return barcode_full_width_mils, barcode_min_width_mils

    if barcode_render_mode == int(PcbBarcodeRenderMode.BY_MIN_WIDTH):
        if barcode_min_width_mils > 0.0:
            barcode_full_width_mils = barcode_min_width_mils * module_count
    elif barcode_min_width_mils <= 0.0:
        # Altium rounds the module width to internal units, half to even
        # (the Texts6 record notes, "1D Barcode Encoding And Geometry").
        barcode_min_width_mils = (
            round(round(barcode_full_width_mils * 10000.0) / module_count) / 10000.0
        )
    return barcode_full_width_mils, barcode_min_width_mils


def _apply_matrix_barcode_sizes(text_record: AltiumPcbText) -> None:
    """
    Give a QR code or Data Matrix text the sizes Altium saves for it.

        Its full height is its full width before a caption widens it
        (as Altium sizes it); a text Altium cannot encode keeps the given
        sizes.
    """
    from .altium_barcode_matrix import (
        caption_width_units,
        matrix_barcode_saved_sizes,
    )
    from .altium_text_to_polygon import BarcodeRenderer, _units_to_mm

    if text_record.barcode_kind not in (
        int(PcbBarcodeKind.QR_CODE),
        int(PcbBarcodeKind.DATA_MATRIX),
    ):
        return
    label = BarcodeRenderer._prepare_label(
        text_record.text_content,
        barcode_show_text=text_record.barcode_show_text,
        barcode_font_name=text_record.barcode_font_name or "Arial",
        height_mm=_units_to_mm(text_record.height),
        font_resolver=None,
    )
    sizes = matrix_barcode_saved_sizes(
        text=text_record.text_content,
        barcode_kind=text_record.barcode_kind,
        render_mode=text_record.barcode_render_mode,
        full_width=text_record.barcode_full_width,
        min_width=text_record.barcode_min_width,
        caption_width=caption_width_units(label, text_record.height),
    )
    if sizes is None:
        return
    text_record.barcode_full_width = sizes.full_width
    text_record.barcode_full_height = sizes.full_height
    text_record.barcode_min_width = sizes.module


def _barcode_module_count(*, text: str, barcode_kind: int) -> int:
    """
    Return the modules Altium's encoder produces across a barcode, 0 if none.
    """
    from .altium_barcode_encoders import _altium_code39_bits, encode_code128

    if barcode_kind == int(PcbBarcodeKind.CODE_39):
        return len(_altium_code39_bits(text))
    if barcode_kind == int(PcbBarcodeKind.CODE_128):
        try:
            return len(encode_code128(text).bits)
        except ValueError:
            return 0
    if barcode_kind in (int(PcbBarcodeKind.QR_CODE), int(PcbBarcodeKind.DATA_MATRIX)):
        from .altium_barcode_matrix import matrix_barcode_modules

        modules = matrix_barcode_modules(text, barcode_kind)
        return len(modules[0]) if modules else 0
    return max(1, len(text))


def _get_truetype_renderer() -> "TrueTypeTextRenderer":
    global _TT_RENDERER
    if _TT_RENDERER is None:
        from .altium_text_to_polygon import TrueTypeTextRenderer

        _TT_RENDERER = TrueTypeTextRenderer()
    return _TT_RENDERER


def _measure_truetype_textbox_mils(
    *,
    text: str,
    font_name: str,
    height_mils: float,
    bold: bool,
    italic: bool,
) -> tuple[float, float]:
    """
    Measure the auto-sized TT text box from the existing polygon renderer.

    This keeps builder-authored TrueType text aligned with the existing text
    polygon and metrics pipeline without adding builder-specific heuristics.
    """
    if not text:
        return 0.0, 0.0
    renderer = _get_truetype_renderer()
    result = renderer.render(
        text=text,
        font_name=font_name,
        height_mm=height_mils * 0.0254,
        is_bold=bold,
        is_italic=italic,
    )
    xs: list[float] = []
    ys: list[float] = []
    for glyph in result.characters:
        for polygon in glyph:
            xs.extend(x for x, _ in polygon.outline)
            ys.extend(y for _, y in polygon.outline)
            for hole in polygon.holes:
                xs.extend(x for x, _ in hole)
                ys.extend(y for _, y in hole)
    if not xs or not ys:
        return 0.0, 0.0
    return ((max(xs) - min(xs)) / 0.0254, (max(ys) - min(ys)) / 0.0254)


def make_authored_text_guid(text: AltiumPcbText, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored TEXT.
    """
    seed = (
        "pcbdoc-builder-text|"
        f"{ordinal}|{text.layer}|{text.x}|{text.y}|{text.height}|"
        f"{text.rotation}|{text.text_content}|{text.is_designator}|{text.is_comment}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)
