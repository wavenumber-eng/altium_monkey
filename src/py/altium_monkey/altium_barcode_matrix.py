"""
QR code and Data Matrix barcode text drawn as Altium draws it.

Altium lays the symbol out from the module rows its encoder returns
(`altium_barcode_qr`, `altium_barcode_datamatrix`): square modules of the
barcode's module width, row 0 at the top, from the bar origin. Sizes follow
the text's barcode sizing, the caption and inversion follow the 1D barcode
rules (the Texts6 record notes, "2D Barcodes: QR Code And Data Matrix").
Sizes are internal units (1/10000 mil) until the end.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from shapely import make_valid
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .altium_barcode_datamatrix import DataMatrixTooLongError, data_matrix_modules
from .altium_barcode_qr import QrCodeTooLongError, qr_code_modules
from .altium_text_to_polygon import (
    BarcodeRenderer,
    FontPathResolver,
    FontPolicy,
    _checked_font_policy,
    GlyphPolygon,
    PcbTextRenderRecord,
    TextPolygonResult,
    _apply_global_transform,
    _BarcodeLabel,
    _BarcodeLayout,
    _caption_pixel_width,
    _mm_to_units,
    _translate_text_polygons,
    _units_to_mm,
)

if TYPE_CHECKING:
    from .altium_installed_fonts import InstalledFonts

log = logging.getLogger(__name__)

QR_CODE_KIND = 2
DATA_MATRIX_KIND = 3


def matrix_barcode_modules(text: str, barcode_kind: int) -> list[list[bool]] | None:
    """
    Return the module rows Altium draws for a QR code (2) or Data Matrix (3)
    barcode text, top row first; None, with a warning, when there are none.
    """

    if not text:
        return None
    try:
        if barcode_kind == QR_CODE_KIND:
            return qr_code_modules(text)
        if barcode_kind == DATA_MATRIX_KIND:
            return data_matrix_modules(text)
    except (QrCodeTooLongError, DataMatrixTooLongError) as exc:
        log.warning("Barcode text is not drawn: %s", exc)
        return None
    log.warning("Unsupported barcode kind %d, skipping", barcode_kind)
    return None


@dataclass(frozen=True)
class MatrixBarcodeSizes:
    """
    A 2D barcode's sizes in internal units, as Altium's text sizing leaves them.

        module: the module width; full_width: the width the caption spreads
        over; full_height: the symbol's nominal height.
    """

    module: int
    full_width: int
    full_height: int


def matrix_barcode_sizes(
    *,
    columns: int,
    render_mode: int,
    full_width: int,
    min_width: int,
    caption_width: int,
) -> MatrixBarcodeSizes:
    """
    Size a 2D barcode as Altium sizes a barcode text.

        By full width (mode 1) the module is the full width over the columns,
        rounded half to even; by module
        width (mode 0) the full width is the columns times
        the module. The height is the full width before it grows to the
        caption's width.
    """

    if render_mode == 1:
        module = round(full_width / columns)
    else:
        module = min_width
        full_width = columns * min_width
    return MatrixBarcodeSizes(module, max(full_width, caption_width), full_width)


def caption_width_units(label: _BarcodeLabel | None, height: int) -> int:
    """
    A caption's width as Altium sizes the barcode by it: its ink width in
    whole GDI pixels at the text height's pixel pitch (as 1D barcodes).
    """

    return _caption_pixel_width(label, height)


def matrix_barcode_saved_sizes(
    *,
    text: str,
    barcode_kind: int,
    render_mode: int,
    full_width: int,
    min_width: int,
    caption_width: int,
) -> MatrixBarcodeSizes | None:
    """
    The module width, full width and full height Altium saves for a QR code
    or Data Matrix text (internal units), or None when it has no modules.

        The saved fields are the sizing's fixed point: caption-widened Data
        Matrix texts save the height and module of the widened full width, so
        sizing runs again on what it left.
    """

    modules = matrix_barcode_modules(text, barcode_kind)
    if not modules:
        return None
    columns = len(modules[0])
    first = matrix_barcode_sizes(
        columns=columns,
        render_mode=render_mode,
        full_width=full_width,
        min_width=min_width,
        caption_width=caption_width,
    )
    return matrix_barcode_sizes(
        columns=columns,
        render_mode=render_mode,
        full_width=first.full_width,
        min_width=first.module,
        caption_width=caption_width,
    )


def _module_runs(modules: list[list[bool]], dark: bool) -> list[tuple[int, int, int]]:
    """Each row's runs of modules of one colour: (row, first column, length)."""

    runs = []
    for row, line in enumerate(modules):
        column = 0
        while column < len(line):
            if line[column] != dark:
                column += 1
                continue
            start = column
            while column < len(line) and line[column] == dark:
                column += 1
            runs.append((row, start, column - start))
    return runs


from .altium_text_to_polygon import _bar_rectangle as _square


@dataclass(frozen=True)
class _Placement:
    """Where the symbol sits before the text's own transform, in internal units.

    Module corners stay whole units, so modules that share an edge share
    its coordinates exactly.
    """

    left: int
    bottom: int
    module: int
    rows: int


def _run_squares(
    modules: list[list[bool]], place: _Placement
) -> list[list[GlyphPolygon]]:
    """Dark module runs as rectangles; row 0 is the top row."""

    out = []
    mm = _units_to_mm
    for row, start, length in _module_runs(modules, dark=True):
        y0 = place.bottom + (place.rows - 1 - row) * place.module
        x0 = place.left + start * place.module
        x1 = x0 + length * place.module
        out.append([_square(mm(x0), mm(y0), mm(x1), mm(y0 + place.module))])
    return out


def _shape(polygon: GlyphPolygon) -> BaseGeometry:
    shape = Polygon(polygon.outline, polygon.holes)
    return shape if shape.is_valid else make_valid(shape)


def _glyph_polygons(area: BaseGeometry) -> list[list[GlyphPolygon]]:
    parts = getattr(area, "geoms", [area])
    return [
        [
            GlyphPolygon(
                outline=list(part.exterior.coords),
                holes=[list(ring.coords) for ring in part.interiors],
            )
        ]
        for part in parts
        if isinstance(part, Polygon) and not part.is_empty
    ]


def _cut_from(
    bounds: tuple[float, float, float, float], drawn: list[list[GlyphPolygon]]
) -> list[list[GlyphPolygon]]:
    """The rectangle less what is drawn, overlapping glyphs joined first."""

    cut = unary_union([_shape(p) for character in drawn for p in character])
    return _glyph_polygons(box(*bounds).difference(cut))


def _frame_lift(
    record: PcbTextRenderRecord, y_margin: int, label: _BarcodeLabel | None
) -> int:
    """
    How far a frame raises its content: a frame holds the text rectangle at
    its bottom edge, so caption ink below the origin lifts the barcode.

        Measured on Altium's Gerber of framed QR codes with captions (26.10);
        frames of other justifications are not yet captured.
    """

    if not record.is_frame or label is None:
        return 0
    return max(0, -(y_margin + _mm_to_units(label.bottom_mm)))


class MatrixBarcodeRenderer:
    """
    Renders QR code and Data Matrix barcode text records to filled polygons.

        Dark modules are rectangles per row run. An inverted barcode is its
        text rectangle less the dark modules and the caption.
    """

    def render_record(
        self,
        record: PcbTextRenderRecord,
        text: str,
        font_resolver: FontPathResolver | None = None,
        *,
        font_policy: FontPolicy = "altium",
        installed_fonts: InstalledFonts | None = None,
    ) -> TextPolygonResult:
        """
        Render a QR code or Data Matrix text record.

            A text frame fixes the text rectangle: its width less both x
            margins of an inverted barcode is the full width.
        """

        modules = matrix_barcode_modules(text, record.barcode_kind)
        if not modules:
            return TextPolygonResult()
        inverted = bool(record.barcode_inverted)
        x_margin = record.barcode_x_margin if inverted else 0
        y_margin = record.barcode_y_margin if inverted else 0
        label = BarcodeRenderer._prepare_label(
            text,
            barcode_show_text=record.barcode_show_text,
            barcode_font_name=record.barcode_font_name or "Arial",
            height_mm=_units_to_mm(record.height),
            font_resolver=font_resolver,
            font_policy=_checked_font_policy(font_policy),
            installed_fonts=installed_fonts,
        )
        full_width = record.barcode_full_width
        if record.is_frame:
            full_width = record.textbox_rect_width - 2 * x_margin
        sizes = matrix_barcode_sizes(
            columns=len(modules[0]),
            render_mode=record.barcode_render_mode,
            full_width=full_width,
            min_width=record.barcode_min_width,
            caption_width=caption_width_units(label, record.height),
        )
        layout = _BarcodeLayout(
            module_mm=_units_to_mm(sizes.module),
            full_units=sizes.full_width,
            bar_height_mm=_units_to_mm(sizes.full_height),
            x_margin_mm=_units_to_mm(x_margin),
            y_margin_mm=_units_to_mm(y_margin),
        )
        lift = _frame_lift(record, y_margin, label)
        # The symbol stands on the caption's ink height.
        place = _Placement(
            left=x_margin,
            bottom=lift + y_margin + (_mm_to_units(label.height_mm) if label else 0),
            module=sizes.module,
            rows=len(modules),
        )
        caption = TextPolygonResult()
        if label is not None:
            BarcodeRenderer._place_label(
                caption, label, layout=layout, barcode_kind=record.barcode_kind
            )
            _translate_text_polygons(caption.characters, 0.0, _units_to_mm(lift))
        drawn = _run_squares(modules, place) + caption.characters
        if inverted:
            # Altium joins overlapping caption glyphs, then cuts the caption
            # and the modules out of the text rectangle.
            drawn = _cut_from(self._text_rectangle(record, layout, label), drawn)
        result = TextPolygonResult(characters=drawn)
        _apply_global_transform(
            result,
            _units_to_mm(record.x),
            _units_to_mm(record.y),
            record.rotation,
            record.is_mirrored,
        )
        return result

    @staticmethod
    def _text_rectangle(
        record: PcbTextRenderRecord,
        layout: _BarcodeLayout,
        label: _BarcodeLabel | None,
    ) -> tuple[float, float, float, float]:
        """
        The inverted rectangle (left, bottom, right, top) from the text origin.

            A frame is the rectangle. Otherwise it spans the full width and
            the caption and symbol heights with both margins, reaching down to
            caption ink below the origin.
        """

        if record.is_frame:
            return (
                0.0,
                0.0,
                _units_to_mm(record.textbox_rect_width),
                _units_to_mm(record.textbox_rect_height),
            )
        label_height = label.height_mm if label else 0.0
        bottom = min(0.0, layout.y_margin_mm + label.bottom_mm) if label else 0.0
        right = _units_to_mm(layout.full_units) + 2 * layout.x_margin_mm
        top = label_height + layout.bar_height_mm + 2 * layout.y_margin_mm
        return 0.0, bottom, right, top
