"""Shared vector text rendering for virtual fab layers (stroke & TrueType).

Every virtual layer label (cutout ``"CUTOUT"`` text, diode ``"A"``/``"C"``
labels, and assembly designators) goes through this module so ``font_mode``
(``"stroke"`` vs ``"truetype"``) behaves consistently across Gerber and SVG.
"""

from __future__ import annotations

import math
from functools import lru_cache

from altium_monkey.altium_stroke_font_data import (
    STROKE_ADVANCES_DEFAULT,
    STROKE_ADVANCES_SANS_SERIF,
    STROKE_ADVANCES_SERIF,
    STROKE_FONT_DEFAULT,
    STROKE_FONT_SANS_SERIF,
    STROKE_FONT_SERIF,
)
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArea,
    PlacedItem,
    PlacedOutline,
    PlacedPoint,
    PlacedStroke,
)

from ._types import VirtualFontMode, VirtualStrokeFont

# Minimum line width in nm for stroke text (15 um = ~0.6 mil, crisp at small sizes).
_MIN_STROKE_WIDTH_NM = 15_000.0
# Default stroke width as a fraction of text height.
DEFAULT_STROKE_WIDTH_RATIO = 0.14
# Stroke glyph space advance factor (normalized to cap height = 1.0).
_SPACE_ADVANCE = 0.55
# Minimum character spacing between stroke glyphs (fraction of cap height).
_STROKE_KERNING = 0.18

_STROKE_FONT_TABLES: dict[
    VirtualStrokeFont,
    tuple[dict[int, list[list[tuple[float, float]]]], dict[int, float]],
] = {
    "sans_serif": (STROKE_FONT_SANS_SERIF, STROKE_ADVANCES_SANS_SERIF),
    "serif": (STROKE_FONT_SERIF, STROKE_ADVANCES_SERIF),
    "default": (STROKE_FONT_DEFAULT, STROKE_ADVANCES_DEFAULT),
}


def _transform_point(
    x: float,
    y: float,
    center: PlacedPoint,
    angle_rad: float,
    mirror_x: bool,
) -> PlacedPoint:
    lx = -x if mirror_x else x
    cos_a = math.cos(angle_rad)
    sin_a = math.sin(angle_rad)
    rx = lx * cos_a - y * sin_a
    ry = lx * sin_a + y * cos_a
    return (center[0] + rx, center[1] + ry)


def _stroke_glyph_polylines(
    ch: str,
    stroke_font: VirtualStrokeFont = "sans_serif",
) -> tuple[list[list[tuple[float, float]]], float]:
    code = ord(ch)
    if ch == " ":
        return [], _SPACE_ADVANCE
    font_table, advance_table = _STROKE_FONT_TABLES.get(
        stroke_font, _STROKE_FONT_TABLES["sans_serif"]
    )
    strokes = font_table.get(code)
    if strokes is None:
        strokes = font_table.get(ord(ch.upper()))
    if strokes is None:
        strokes = font_table.get(ord("?"), [])
    advance = advance_table.get(code)
    if advance is None:
        advance = advance_table.get(ord(ch.upper()), 0.65)
    # Normalize from glyph table coordinate space to cap-height = 1.0.
    return strokes, float(advance) + _STROKE_KERNING


def measure_stroke_aspect(
    text: str,
    *,
    stroke_font: VirtualStrokeFont = "sans_serif",
) -> float:
    """Return width / height aspect ratio of ``text`` in the chosen stroke font."""
    if not text:
        return 1.0
    total_x = 0.0
    min_x = math.inf
    max_x = -math.inf
    min_y = math.inf
    max_y = -math.inf
    for idx, ch in enumerate(text):
        strokes, advance = _stroke_glyph_polylines(ch, stroke_font)
        for poly in strokes:
            for gx, gy in poly:
                px = total_x + gx
                if px < min_x:
                    min_x = px
                if px > max_x:
                    max_x = px
                if gy < min_y:
                    min_y = gy
                if gy > max_y:
                    max_y = gy
        total_x += advance if idx < len(text) - 1 else max(advance - _STROKE_KERNING, 0.2)
    if not math.isfinite(min_x) or max_y <= min_y:
        return max(0.6 * len(text), 0.6)
    width = max(max_x - min_x, total_x * 0.8)
    height = max(max_y - min_y, 0.7)
    return max(width / height, 0.35)


def measure_text_aspect(
    text: str,
    *,
    font_mode: VirtualFontMode = "stroke",
    stroke_font: VirtualStrokeFont = "sans_serif",
    font_family: str = "Arial",
    font_bold: bool = True,
) -> float:
    """Return approximate width / height aspect ratio for fitting ``text``."""
    if not text:
        return 1.0
    if font_mode == "truetype":
        polys = _truetype_glyph_polygons(text, font_family, font_bold)
        if polys:
            xs = [pt[0] for poly in polys for pt in poly[0]]
            ys = [pt[1] for poly in polys for pt in poly[0]]
            if xs and ys:
                span_x = max(xs) - min(xs)
                span_y = max(ys) - min(ys)
                if span_x > 1e-6 and span_y > 1e-6:
                    return max(span_x / span_y, 0.35)
    return measure_stroke_aspect(text, stroke_font=stroke_font)


def _render_stroke_centered(
    text: str,
    center_nm: PlacedPoint,
    height_nm: float,
    *,
    angle_deg: float,
    mirror_x: bool,
    stroke_font: VirtualStrokeFont,
    stroke_width_ratio: float,
    layer_name: str,
    layer_key: str,
    kind: str,
    id_prefix: str,
) -> tuple[PlacedItem, ...]:
    if not text or height_nm <= 0.0:
        return ()
    raw_segments: list[tuple[PlacedPoint, PlacedPoint]] = []
    cursor_x = 0.0
    min_x = math.inf
    max_x = -math.inf
    min_y = math.inf
    max_y = -math.inf

    for idx, ch in enumerate(text):
        strokes, advance = _stroke_glyph_polylines(ch, stroke_font)
        for poly in strokes:
            for p_idx in range(len(poly) - 1):
                x0, y0 = cursor_x + poly[p_idx][0], poly[p_idx][1]
                x1, y1 = cursor_x + poly[p_idx + 1][0], poly[p_idx + 1][1]
                raw_segments.append(((x0, y0), (x1, y1)))
                for px, py in ((x0, y0), (x1, y1)):
                    if px < min_x:
                        min_x = px
                    if px > max_x:
                        max_x = px
                    if py < min_y:
                        min_y = py
                    if py > max_y:
                        max_y = py
        cursor_x += advance if idx < len(text) - 1 else max(advance - _STROKE_KERNING, 0.2)

    if not raw_segments or not math.isfinite(min_x):
        return ()

    span_y = max(max_y - min_y, 0.7)
    scale = height_nm / span_y
    mid_x = 0.5 * (min_x + max_x)
    mid_y = 0.5 * (min_y + max_y)
    stroke_width = max(height_nm * stroke_width_ratio, _MIN_STROKE_WIDTH_NM)
    angle_rad = math.radians(angle_deg)

    items: list[PlacedItem] = []
    seg_index = 0
    for (x0, y0), (x1, y1) in raw_segments:
        p0 = _transform_point(
            (x0 - mid_x) * scale,
            (y0 - mid_y) * scale,
            center_nm,
            angle_rad,
            mirror_x,
        )
        p1 = _transform_point(
            (x1 - mid_x) * scale,
            (y1 - mid_y) * scale,
            center_nm,
            angle_rad,
            mirror_x,
        )
        if math.dist(p0, p1) <= COINCIDENT_NM:
            continue
        items.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind=kind,
                id=f"{id_prefix}.s{seg_index}",
                source=None,
                start=p0,
                end=p1,
                center=None,
                clockwise=False,
                width=stroke_width,
                cap="round",
                layer_key=layer_key,
            )
        )
        seg_index += 1
    return tuple(items)


@lru_cache(maxsize=1)
def _shared_ttf_renderer() -> object:
    from altium_monkey.altium_text_to_polygon import TrueTypeTextRenderer

    return TrueTypeTextRenderer()


@lru_cache(maxsize=256)
def _truetype_glyph_polygons(
    text: str, font_family: str, font_bold: bool
) -> tuple[tuple[tuple[PlacedPoint, ...], tuple[tuple[PlacedPoint, ...], ...]], ...]:
    """Render ``text`` at unit 10 mm height using ``TrueTypeTextRenderer`` and
    return normalized contours ``(outer, holes)`` in raw mm units."""
    try:
        from typing import cast

        from altium_monkey.altium_text_to_polygon import TrueTypeTextRenderer

        renderer = cast(TrueTypeTextRenderer, _shared_ttf_renderer())
        result = renderer.render(
            text=text,
            font_name=font_family,
            height_mm=10.0,
            is_bold=font_bold,
            is_italic=False,
            anchor_to_ink_edge=False,
        )
    except Exception:  # noqa: BLE001 - graceful fallback to stroke font
        return ()

    polygons: list[
        tuple[tuple[PlacedPoint, ...], tuple[tuple[PlacedPoint, ...], ...]]
    ] = []
    for char_polys in result.characters:
        for poly in char_polys:
            outer = _clean_ring(poly.outline)
            if len(outer) < 3:
                continue
            holes = tuple(
                cleaned
                for hole in poly.holes
                if len(cleaned := _clean_ring(hole)) >= 3
            )
            polygons.append((outer, holes))
    return tuple(polygons)


def _clean_ring(points: list[tuple[float, float]]) -> tuple[PlacedPoint, ...]:
    cleaned: list[PlacedPoint] = []
    for pt in points:
        pair = (float(pt[0]), float(pt[1]))
        if not cleaned or math.dist(cleaned[-1], pair) > 1e-9:
            cleaned.append(pair)
    if len(cleaned) >= 2 and math.dist(cleaned[0], cleaned[-1]) <= 1e-9:
        cleaned.pop()
    return tuple(cleaned)


def _render_truetype_centered(
    text: str,
    center_nm: PlacedPoint,
    height_nm: float,
    *,
    angle_deg: float,
    mirror_x: bool,
    font_family: str,
    font_bold: bool,
    layer_name: str,
    layer_key: str,
    kind: str,
    id_prefix: str,
) -> tuple[PlacedItem, ...]:
    polygons = _truetype_glyph_polygons(text, font_family, font_bold)
    if not polygons:
        return ()

    xs = [pt[0] for outer, _ in polygons for pt in outer]
    ys = [pt[1] for outer, _ in polygons for pt in outer]
    if not xs or not ys:
        return ()
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_y = max_y - min_y
    if span_y <= 1e-9:
        return ()

    scale = height_nm / span_y
    mid_x = 0.5 * (min_x + max_x)
    mid_y = 0.5 * (min_y + max_y)
    angle_rad = math.radians(angle_deg)

    items: list[PlacedItem] = []
    for index, (outer, holes) in enumerate(polygons):
        placed_outer = tuple(
            _transform_point(
                (pt[0] - mid_x) * scale,
                (pt[1] - mid_y) * scale,
                center_nm,
                angle_rad,
                mirror_x,
            )
            for pt in outer
        )
        placed_holes = tuple(
            tuple(
                _transform_point(
                    (pt[0] - mid_x) * scale,
                    (pt[1] - mid_y) * scale,
                    center_nm,
                    angle_rad,
                    mirror_x,
                )
                for pt in hole
            )
            for hole in holes
        )
        items.append(
            PlacedArea(
                layer=layer_name,
                net=None,
                kind=kind,
                id=f"{id_prefix}.g{index}",
                source=None,
                shape=PlacedOutline(pieces=placed_outer, holes=placed_holes),
                layer_key=layer_key,
            )
        )
    return tuple(items)


def centered_text_items(
    text: str,
    center_nm: PlacedPoint,
    height_nm: float,
    *,
    angle_deg: float = 0.0,
    mirror_x: bool = False,
    font_mode: VirtualFontMode = "stroke",
    stroke_font: VirtualStrokeFont = "sans_serif",
    font_family: str = "Arial",
    font_bold: bool = True,
    stroke_width_ratio: float = DEFAULT_STROKE_WIDTH_RATIO,
    layer_name: str,
    layer_key: str,
    kind: str = "text_stroke",
    id_prefix: str = "label",
) -> tuple[PlacedItem, ...]:
    """Render ``text`` centered at ``center_nm`` with ink height ``height_nm``.

    Supports ``font_mode="stroke"`` (built-in Altium ``"sans_serif"``,
    ``"serif"``, or ``"default"`` vector font) and ``font_mode="truetype"``
    (outlined TrueType glyph polygons with automatic fallback to stroke if the
    font face is unavailable).
    """
    cleaned = text.strip()
    if not cleaned or height_nm <= 0.0:
        return ()

    if font_mode == "truetype":
        outline_kind = "text_outline" if kind == "text_stroke" else kind
        ttf_items = _render_truetype_centered(
            cleaned,
            center_nm,
            height_nm,
            angle_deg=angle_deg,
            mirror_x=mirror_x,
            font_family=font_family,
            font_bold=font_bold,
            layer_name=layer_name,
            layer_key=layer_key,
            kind=outline_kind,
            id_prefix=id_prefix,
        )
        if ttf_items:
            return ttf_items

    return _render_stroke_centered(
        cleaned,
        center_nm,
        height_nm,
        angle_deg=angle_deg,
        mirror_x=mirror_x,
        stroke_font=stroke_font,
        stroke_width_ratio=stroke_width_ratio,
        layer_name=layer_name,
        layer_key=layer_key,
        kind=kind,
        id_prefix=id_prefix,
    )
