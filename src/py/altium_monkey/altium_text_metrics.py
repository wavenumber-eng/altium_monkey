"""
Text width, baseline, and height helpers for schematic text rendering.

This module is the public entry point for text metrics. It prefers resolved
TrueType font metrics and falls back to simpler approximations when a font
cannot be loaded.
"""

from __future__ import annotations

import logging
import math
import platform
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .altium_font_resolver import FontResolution
    from .altium_ttf_metrics import TrueTypeFont

log = logging.getLogger(__name__)


# Family-specific width correction for missing bold faces, in em per visible
# glyph. GDI+ simulated bold widens each visible glyph of Microsoft Sans Serif
# by 41 of the face's 2048 design units.
SYNTHETIC_BOLD_FALLBACK_GLYPH_FACTORS: dict[str, float] = {
    "microsoft sans serif": 41 / 2048,
}

# Families whose italic WPF simulates on the upright face. Altium removes the
# WPF right side bearing, which WPF reports for a simulated italic glyph after
# shearing its bounding box: the bearing shrinks by floor(87/256 of the glyph's
# top in design units), with the top raised by the bold widening when bold is
# simulated too. Families are listed only once WPF's simulation is confirmed:
# WPF groups some single-face families (Arial Black, Copperplate Gothic Bold)
# with other faces and does not simulate them.
_SYNTHETIC_ITALIC_FALLBACK_FAMILIES: frozenset[str] = frozenset(
    {"microsoft sans serif"}
)
_WPF_ITALIC_SIMULATION_SHEAR = 87 / 256


# Some named instances need the Windows GDI+ path to preserve face-specific widths.
# Only width-axis (wdth) instances belong here. Weight-axis (wght) instances such
# as Bahnschrift Light/SemiBold are intentionally absent: the font's wght axis
# does not vary advance widths, so every measurement backend (default-instance
# TTF, GDI, GDI+ MeasureString) agrees with the shared metrics this module
# already produces, and those metrics match Altium's justification boxes
# exactly. Painted ink can still drift a few percent of an em past the measured
# width because GDI+ DrawString places glyphs with per-glyph deviations from
# the advances its own MeasureString reports; that is a renderer-side
# inconsistency in Altium's text painting, not a width-metric error to correct
# here.
GDIPLUS_NAMED_INSTANCE_FAMILIES: set[str] = {
    "bahnschrift light condensed",
}

GDIPLUS_COMPATIBLE_TTF_TEXT_TRANSLATION = str.maketrans(
    {
        "\u2010": "-",
    }
)


def _normalize_text_for_gdiplus_compatible_ttf_metrics(text: str) -> str:
    """
    Normalize characters that Windows GDI+ maps to legacy glyph fallbacks.
    """
    return text.translate(GDIPLUS_COMPATIBLE_TTF_TEXT_TRANSLATION)


@dataclass(frozen=True)
class _FaceLayout:
    """
    A resolved face measured at one pixel size, as GDI+ and WPF lay it out.
    """

    font: TrueTypeFont
    font_size_px: float
    use_altium_algorithm: bool
    # Em added per visible glyph when bold is simulated, else 0.
    bold_widening_em: float
    italic_simulated: bool


def _face_layout(
    font: TrueTypeFont,
    resolution: FontResolution,
    font_name: str,
    font_size_px: float,
    style: tuple[bool, bool],
    use_altium_algorithm: bool,
) -> _FaceLayout:
    """
    Return the layout of a resolved face, with the styles Windows simulates.
    """
    from .altium_font_resolver import FontResolutionStatus

    bold, italic = style
    family = font_name.lower()
    simulated = (
        resolution.status == FontResolutionStatus.STYLE_FALLBACK
        and resolution.resolved_family == font_name
    )
    widening = SYNTHETIC_BOLD_FALLBACK_GLYPH_FACTORS.get(family, 0.0)
    return _FaceLayout(
        font=font,
        font_size_px=font_size_px,
        use_altium_algorithm=use_altium_algorithm,
        bold_widening_em=widening if simulated and bold else 0.0,
        italic_simulated=(
            simulated and italic and family in _SYNTHETIC_ITALIC_FALLBACK_FAMILIES
        ),
    )


def _final_bearing_px(face: _FaceLayout, character: str) -> float:
    """
    Return the right side bearing Altium removes after the final character.

    Altium's string measurement subtracts the WPF bearing of
    the last non-space character. WPF has none for a character the face lacks
    (such as U+2010 in Arial), so that text keeps its full measured width.
    """
    font = face.font
    glyph_id = font.cmap.get(ord(character))
    if glyph_id is None:
        return 0.0
    bearing_units = font.get_rsb(glyph_id) * font.units_per_em
    if face.italic_simulated:
        widening_units = face.bold_widening_em * font.units_per_em
        top_units = font.get_glyph_top(glyph_id) + widening_units
        bearing_units -= math.floor(_WPF_ITALIC_SIMULATION_SHEAR * top_units)
    return bearing_units * face.font_size_px / font.units_per_em


def _simple_layout_width(face: _FaceLayout, text: str, include_rsb: bool) -> float:
    """
    Return the width GDI+ measures for one line on its simple layout path.

    The simple path sums advances without kerning and ignores trailing
    whitespace; a simulated bold face widens each visible glyph.
    """
    font = face.font
    measurement_text = _normalize_text_for_gdiplus_compatible_ttf_metrics(text)
    if face.use_altium_algorithm:
        width = font.measure_text_altium(
            measurement_text, face.font_size_px, include_rsb=True
        )
    else:
        width = font.measure_text(measurement_text, face.font_size_px, include_rsb=True)
    measured_text = text.rstrip()
    visible_glyph_count = sum(1 for char in measured_text if not char.isspace())
    width += visible_glyph_count * face.font_size_px * face.bold_widening_em
    if include_rsb or not measured_text:
        return width
    return width - _final_bearing_px(face, measured_text[-1])


def _full_layout_width(face: _FaceLayout, text: str, include_rsb: bool) -> float:
    """
    Return the width GDI+ measures on its full layout path.

    Text with line breaks, tabs, or characters the face lacks takes this path:
    the widest line wins, a tab advances one design unit, a carriage return
    nothing, and kern pairs apply within each tab- and CR-free run.
    """
    font = face.font
    unit_px = face.font_size_px / font.units_per_em
    width = max(
        (
            _simple_layout_width(
                face, line.replace("\r", "").replace("\t", ""), include_rsb=True
            )
            + (line.count("\t") + _gdi_line_kerning(font, line)) * unit_px
            for line in _gdi_typographic_lines(text)
        ),
        default=0.0,
    )
    final_character = _last_non_space_character(text)
    if include_rsb or final_character is None or final_character in "\r\n\t":
        return width
    return width - _final_bearing_px(face, final_character)


def _measure_ttf_pure(
    text: str,
    font_name: str,
    font_size_px: float,
    bold: bool = False,
    italic: bool = False,
    use_altium_algorithm: bool = True,
    include_rsb: bool = False,
) -> float | None:
    """
    Measure text width using the resolved TrueType face.
    """
    try:
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            return None

        font = get_font(str(resolution.path), font_name)
        face = _face_layout(
            font,
            resolution,
            font_name,
            font_size_px,
            (bold, italic),
            use_altium_algorithm,
        )
        if _gdiplus_full_layout(text, font):
            return _full_layout_width(face, text, include_rsb)
        return _simple_layout_width(face, text, include_rsb)
    except Exception as e:
        log.debug("TTF parser error: %s", e)
        return None


def _measure_gdiplus_named_instance(
    text: str,
    font_name: str,
    font_size_px: float,
    *,
    bold: bool = False,
    italic: bool = False,
    use_altium_algorithm: bool = True,
    include_rsb: bool = False,
) -> float | None:
    """
    Use the Windows named-instance path when TTF metrics are insufficient.
    """
    family = font_name.strip().lower()
    if platform.system() != "Windows" or family not in GDIPLUS_NAMED_INSTANCE_FAMILIES:
        return None

    try:
        from .altium_windows_gdiplus import get_gdiplus_text_width

        width = float(
            get_gdiplus_text_width(
                text.rstrip(),
                font_size_px,
                font_name,
                bold=bold,
                italic=italic,
            )
        )
        if width <= 0.0:
            return None

        if include_rsb:
            return width

        include_width = _measure_ttf_pure(
            text,
            font_name,
            font_size_px,
            bold=bold,
            italic=italic,
            use_altium_algorithm=use_altium_algorithm,
            include_rsb=True,
        )
        exclude_width = _measure_ttf_pure(
            text,
            font_name,
            font_size_px,
            bold=bold,
            italic=italic,
            use_altium_algorithm=use_altium_algorithm,
            include_rsb=False,
        )
        if include_width is not None and exclude_width is not None:
            width -= max(0.0, include_width - exclude_width)
        return width
    except Exception as e:
        log.debug("GDI+ named-instance fallback failed: %s", e)
        return None


# Fallback width table for Arial at 8px.
ARIAL_8PX_CHAR_WIDTHS_GDI_RAW = {
    "A": 5.34,
    "B": 5.34,
    "C": 5.78,
    "D": 5.78,
    "E": 5.34,
    "F": 4.89,
    "G": 6.22,
    "H": 5.78,
    "I": 2.22,
    "J": 4.00,
    "K": 5.34,
    "L": 4.45,
    "M": 6.66,
    "N": 5.78,
    "O": 6.22,
    "P": 5.34,
    "Q": 6.22,
    "R": 5.78,
    "S": 5.34,
    "T": 4.89,
    "U": 5.78,
    "V": 5.34,
    "W": 7.55,
    "X": 5.34,
    "Y": 5.34,
    "Z": 4.89,
    "0": 4.45,
    "1": 4.45,
    "2": 4.45,
    "3": 4.45,
    "4": 4.45,
    "5": 4.45,
    "6": 4.45,
    "7": 4.45,
    "8": 4.45,
    "9": 4.45,
    "_": 4.45,
}

# Default width for unknown characters.
DEFAULT_CHAR_WIDTH_RAW = 5.4


def _measure_table_fallback(text: str, font_size_px: float = 8.0) -> float:
    """
    Approximate width with the fallback character table.
    """
    if not text:
        return 0.0

    text = _normalize_text_for_gdiplus_compatible_ttf_metrics(text).rstrip()

    total_width = 0.0
    for char in text:
        upper = char.upper()
        if upper in ARIAL_8PX_CHAR_WIDTHS_GDI_RAW:
            total_width += ARIAL_8PX_CHAR_WIDTHS_GDI_RAW[upper]
        else:
            total_width += DEFAULT_CHAR_WIDTH_RAW

    if font_size_px != 8:
        total_width *= font_size_px / 8.0

    return total_width


def measure_text_width(
    text: str,
    font_size_px: float = 8.0,
    font_name: str = "Arial",
    bold: bool = False,
    italic: bool = False,
    use_altium_algorithm: bool = True,
    include_rsb: bool = False,
) -> float:
    """
    Measure text width for rendering and layout.

        Args:
            text: Text to measure.
            font_size_px: Font size in pixels.
            font_name: Requested font family.
            bold: Whether to request the bold face.
            italic: Whether to request the italic face.
            use_altium_algorithm: Use the rendering-oriented width path.
            include_rsb: Include the trailing side bearing in the result.

        Returns:
            Text width in pixels.
    """
    if not text:
        return 0.0

    gdiplus_width = _measure_gdiplus_named_instance(
        text,
        font_name,
        float(font_size_px),
        bold=bold,
        italic=italic,
        use_altium_algorithm=use_altium_algorithm,
        include_rsb=include_rsb,
    )
    if gdiplus_width is not None:
        return gdiplus_width

    ttf_width = _measure_ttf_pure(
        text,
        font_name,
        float(font_size_px),
        bold=bold,
        italic=italic,
        use_altium_algorithm=use_altium_algorithm,
        include_rsb=include_rsb,
    )
    if ttf_width is not None:
        return ttf_width

    log.debug("Using table fallback for text measurement")
    return _measure_table_fallback(text, font_size_px)


def _measure_text_prefix_widths(
    text: str,
    font_size_px: float,
    font_name: str,
    *,
    bold: bool = False,
    italic: bool = False,
) -> list[tuple[float, float]]:
    """Return cumulative widths with and without each final glyph's RSB."""
    if not text:
        return []
    try:
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            raise ValueError("font is unresolved")
        font = get_font(str(resolution.path), font_name)
        measurement_text = _normalize_text_for_gdiplus_compatible_ttf_metrics(text)
        scale = font_size_px / font.units_per_em
        total = 0.0
        widths: list[tuple[float, float]] = []
        for character in measurement_text:
            glyph_id = font.cmap.get(ord(character), 0)
            total += font.get_advance(glyph_id) * scale
            widths.append((total, total - font.get_rsb(glyph_id) * font_size_px))
        return widths
    except (OSError, ValueError):
        total = 0.0
        widths = []
        for character in text:
            include_width = measure_text_width(
                character,
                font_size_px,
                font_name,
                bold=bold,
                italic=italic,
                include_rsb=True,
            )
            exclude_width = measure_text_width(
                character,
                font_size_px,
                font_name,
                bold=bold,
                italic=italic,
                include_rsb=False,
            )
            total += include_width
            widths.append((total, total - (include_width - exclude_width)))
        return widths


def _measure_text_geometry_glyph_box(
    text: str,
    font_size_px: float,
    font_name: str,
    *,
    bold: bool = False,
    italic: bool = False,
) -> tuple[float, float]:
    """Measure the unrotated text item glyph box, including spaces."""
    if not text:
        return 0.0, 0.0
    try:
        from ._altium_record_sch__harness_layout import _f32
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            raise ValueError("font is unresolved")
        font = get_font(str(resolution.path), font_name)
        # codec: UTF-16 code units for text measurement
        encoded = text.encode("utf-16-le", errors="surrogatepass")
        code_units = [
            int.from_bytes(encoded[index : index + 2], "little")
            for index in range(0, len(encoded), 2)
        ]
        transformed_size = _f32(font_size_px)
        width = 0.0
        height = 0.0
        for index, code_unit in enumerate(code_units):
            glyph_id = font.cmap.get(code_unit)
            if glyph_id is None:
                continue
            advance = _f32(font.get_advance(glyph_id) / font.units_per_em)
            glyph_width = _f32(advance * transformed_size)
            advance_height = _f32(font.get_advance_height(glyph_id) / font.units_per_em)
            height = max(height, _f32(advance_height * transformed_size))
            if index == len(code_units) - 1:
                bearing = _f32(font.get_rsb(glyph_id))
                glyph_width = _f32(glyph_width - _f32(bearing * transformed_size))
            width = _f32(width + glyph_width)
        return width, height
    except (OSError, ValueError):
        widths = _measure_text_prefix_widths(
            text,
            font_size_px,
            font_name,
            bold=bold,
            italic=italic,
        )
        return (widths[-1][1], font_size_px) if widths else (0.0, 0.0)


def measure_gdi_typographic_bounds(
    text: str,
    font_size_px: float,
    font_name: str,
    *,
    bold: bool = False,
    italic: bool = False,
) -> tuple[float, float]:
    """Measure a managed ``GenericTypographic`` text box in pixel units."""
    if not text:
        return 0.0, 0.0

    try:
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            raise ValueError("font is unresolved")
        font = get_font(str(resolution.path), font_name)
        # measure_text_width already follows GDI+ simple and full layout and
        # removes the final bearing, as the managed box does.
        width = measure_text_width(
            text, font_size_px, font_name, bold=bold, italic=italic
        )
        cell_height = font.ascender + font.descender
        full_layout = _gdiplus_full_layout(text, font)
        height_units = font.gdi_line_spacing if full_layout else cell_height
        line_count = len(_gdi_typographic_lines(text))
        height = line_count * font_size_px * height_units / font.units_per_em
        return width, height
    except (OSError, ValueError):
        logical_lines = _gdi_typographic_lines(text)
        width = max(
            (
                measure_text_width(
                    line.replace("\r", "").replace("\t", ""),
                    font_size_px,
                    font_name,
                    bold=bold,
                    italic=italic,
                )
                for line in logical_lines
            ),
            default=0.0,
        )
        return width, len(logical_lines) * font_size_px


def _measure_managed_gdi_typographic_bounds(
    text: str,
    font_size_px: float,
    font_name: str,
    *,
    bold: bool = False,
    italic: bool = False,
    source_size: float | None = None,
    coordinate_scale: int = 1,
) -> tuple[float, float]:
    """Preserve managed measure-font and single-precision scale staging."""
    width, fallback_height = measure_gdi_typographic_bounds(
        text,
        font_size_px,
        font_name,
        bold=bold,
        italic=italic,
    )
    if not text:
        return width, fallback_height
    try:
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            raise ValueError("font is unresolved")
        font = get_font(str(resolution.path), font_name)
        measure_size = _as_float32(100.0 * font.get_factor())
        from .altium_font_resolver import FontResolutionStatus

        if (
            bold
            and not italic
            and font_name.lower() == "microsoft sans serif"
            and resolution.status is FontResolutionStatus.STYLE_FALLBACK
            and resolution.resolved_family == font_name
        ):
            face = _face_layout(
                font, resolution, font_name, measure_size, (bold, italic), False
            )
            layout_width = (
                _full_layout_width(face, text, include_rsb=False)
                if _gdiplus_full_layout(text, font)
                else _simple_layout_width(face, text, include_rsb=False)
            )
            width_at_measure = _as_float32(layout_width)
        else:
            width_at_measure = _managed_gdi_width_at_measure(
                text, font, measure_size, font_name, bold=bold, italic=italic
            )
        height_units = (
            font.gdi_line_spacing
            if _gdiplus_full_layout(text, font)
            else font.ascender + font.descender
        )
        line_count = len(_gdi_typographic_lines(text))
        height_at_measure = _as_float32(
            line_count * height_units * (measure_size / font.units_per_em)
        )
        target_scale = _as_float32(
            float(font_size_px) / measure_size
            if source_size is None
            else float(source_size) * coordinate_scale / 100.0
        )
        return (
            _as_float32(_as_float32(width_at_measure) * target_scale)
            / coordinate_scale,
            _as_float32(height_at_measure * target_scale) / coordinate_scale,
        )
    except (OSError, ValueError, ZeroDivisionError):
        return width, fallback_height


from ._sch_managed_numeric import managed_f32 as _as_float32


def _managed_gdi_width_at_measure(
    text: str,
    font: TrueTypeFont,
    measure_size: float,
    font_name: str,
    *,
    bold: bool = False,
    italic: bool = False,
) -> float:
    """Mirror the GDI+ downward-rounded advance before WPF RSB removal."""
    if any(character in text for character in "\r\n\t"):
        width, _ = measure_gdi_typographic_bounds(
            text, measure_size, font_name, bold=bold, italic=italic
        )
        return _as_float32(width)
    normalized = _normalize_text_for_gdiplus_compatible_ttf_metrics(text).rstrip()
    if not normalized:
        return 0.0
    raw_advance = font._get_raw_advance_sum(normalized)
    advance = _as_float32_downward(raw_advance * measure_size / font.units_per_em)
    glyph_id = font.cmap.get(ord(normalized[-1]), 0)
    bearing = _as_float32(font.get_rsb(glyph_id))
    return _as_float32(advance - _as_float32(bearing * measure_size))


def _as_float32_downward(value: float) -> float:
    nearest = _as_float32(value)
    if nearest <= value:
        return nearest
    bits = struct.unpack("<I", struct.pack("<f", nearest))[0]
    adjusted = bits - 1 if nearest > 0.0 else bits + 1
    return struct.unpack("<f", struct.pack("<I", adjusted))[0]


def _gdi_typographic_lines(text: str) -> tuple[str, ...]:
    lines: list[str] = []
    start = 0
    while start < len(text):
        line_break = text.find("\n", start)
        if line_break < 0:
            line_break = len(text)
        lines.append(text[start:line_break])
        start = line_break + 1
    return tuple(lines)


def _gdiplus_full_layout(text: str, font: TrueTypeFont) -> bool:
    """Return whether GDI+ lays out ``text`` on its full, not simple, path.

    Line breaks, tabs, and characters the font lacks (drawn through font
    fallback) leave the simple path. The full path kerns and measures each
    line at the font's line spacing instead of its ascent plus descent.
    """
    return any(
        character in "\r\n\t" or ord(character) not in font.cmap for character in text
    )


def gdiplus_full_layout_extra_height(
    text: str,
    font_size_px: float,
    font_name: str,
    *,
    bold: bool = False,
    italic: bool = False,
) -> float:
    """Return how much taller GDI+ measures a line of ``text`` than usual.

    Zero unless the text takes GDI+'s full layout path, which adds the font's
    line gap to the line height.
    """
    try:
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            return 0.0
        font = get_font(str(resolution.path), font_name)
    except (OSError, ValueError):
        return 0.0
    if not _gdiplus_full_layout(text, font):
        return 0.0
    gap_units = font.gdi_line_spacing - font.ascender - font.descender
    return font_size_px * gap_units / font.units_per_em


def _gdi_line_kerning(font: TrueTypeFont, line: str) -> int:
    """Sum kern pairs within each tab- and CR-free run of one logical line."""
    return sum(
        font.get_kerning_sum(run) for run in line.replace("\r", "\t").split("\t")
    )


def _last_non_space_character(text: str) -> str | None:
    index = len(text) - 1
    while index >= 0 and text[index] == " ":
        index -= 1
    return None if index < 0 else text[index]


def measure_text_width_accurate(text: str, font_size_px: int = 8) -> float:
    """
    Alias for :func:`measure_text_width`.
    """
    return measure_text_width(text, font_size_px)


# Width cache for hot-path repeated lookups.
_width_cache: dict[tuple[str, int], float] = {}


def get_text_width(text: str, font_size_px: int = 8) -> float:
    """
    Measure text width with a small in-process cache.
    """
    cache_key = (text, font_size_px)
    if cache_key in _width_cache:
        return _width_cache[cache_key]

    width = measure_text_width(text, font_size_px)
    _width_cache[cache_key] = width
    return width


def _get_baseline_offset_ttf(font_size_px: float, font_name: str) -> float | None:
    """
    Compute baseline offset from the resolved font metrics.
    """
    try:
        from .altium_ttf_metrics import get_font, get_font_path

        font_path = get_font_path(font_name)
        if not font_path:
            return None

        font = get_font(font_path, font_name)

        factor = font.units_per_em / (font.ascender + abs(font.descender))

        pt_size = font_size_px / factor

        offset = pt_size - int(font_size_px)

        return offset
    except Exception as e:
        log.debug("TTF baseline error: %s", e)
        return None


def _get_baseline_offset_fallback(font_size_px: float) -> float:
    """
    Approximate baseline offset when font metrics are unavailable.
    """
    px = float(font_size_px)

    if px <= 7:
        return 1.0
    elif px <= 16:
        return 2.0
    else:
        return float(int(px / 7))


def get_baseline_offset(font_size_px: float, font_name: str = "Arial") -> float:
    """
    Get the baseline offset used for text placement.
    """
    ttf_offset = _get_baseline_offset_ttf(font_size_px, font_name)
    if ttf_offset is not None:
        return ttf_offset

    log.debug("Using fallback formula for baseline offset")
    return _get_baseline_offset_fallback(font_size_px)


def _measure_text_height_ttf(
    font_size_px: float,
    font_name: str = "Arial",
    bold: bool = False,
    italic: bool = False,
    use_altium_algorithm: bool = True,
) -> float | None:
    """
    Measure text height using the resolved TrueType face.
    """
    try:
        from .altium_font_resolver import resolve_font_with_style
        from .altium_ttf_metrics import get_font

        # Resolve with explicit style flags so single-file families
        # (e.g. Arial Black, Bahnschrift) keep their own metrics via the
        # resolver's style fallback instead of generic-fallbacking through
        # a guessed "<family> Bold/Italic" name. This keeps the text-box
        # height equal to the FONT record size, which the SVG baseline
        # formula (anchor - record_size + trunc(px_size)) depends on.
        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if resolution.path is None:
            return None

        font = get_font(str(resolution.path), font_name)

        if use_altium_algorithm:
            factor = font.get_factor()
            measure_size = 100.0 * factor
            height_at_measure = (font.ascender + font.descender) * (
                measure_size / font.units_per_em
            )
            return height_at_measure * (font_size_px / 100.0)
        else:
            return (font.ascender + font.descender) * (font_size_px / font.units_per_em)
    except Exception as e:
        log.debug("TTF height error: %s", e)
        return None


def measure_text_height(
    font_size_px: float = 8.0,
    font_name: str = "Arial",
    bold: bool = False,
    italic: bool = False,
    use_altium_algorithm: bool = True,
) -> float:
    """
    Measure text height for layout and rendering.
    """
    ttf_height = _measure_text_height_ttf(
        float(font_size_px),
        font_name,
        bold=bold,
        italic=italic,
        use_altium_algorithm=use_altium_algorithm,
    )
    if ttf_height is not None:
        return ttf_height

    log.debug("Using fallback for text height")
    return font_size_px * 1.1
