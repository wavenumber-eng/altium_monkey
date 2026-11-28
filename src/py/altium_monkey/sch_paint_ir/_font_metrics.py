"""Shared managed font metrics for schematic Paint IR producers."""

from __future__ import annotations

import struct
import sys
from functools import lru_cache

from fontTools.ttLib import TTFont

from altium_monkey.altium_font_resolver import (
    FontResolution,
    FontResolutionMode,
    FontResolutionStatus,
    FontResolverConfig,
    font_collection_face_index,
    resolve_font_with_style,
)
from altium_monkey.altium_ttf_metrics import TrueTypeFont

from ._errors import SchPaintRenderError


def _resolve_paint_font(requested: str, bold: bool, italic: bool) -> FontResolution:
    """Use the native Windows generic face for an unavailable family."""
    resolution = resolve_font_with_style(requested, bold=bold, italic=italic)
    if (
        sys.platform != "win32"
        or resolution.status is not FontResolutionStatus.GENERIC_FALLBACK
    ):
        return resolution
    # FontInfo constructs System.Drawing.Font and keeps its actual generic-sans
    # family and metrics. Portable substitution remains a downstream policy.
    native = resolve_font_with_style(
        "Microsoft Sans Serif",
        bold=bold,
        italic=italic,
        config=FontResolverConfig(mode=FontResolutionMode.STRICT),
    )
    if native.path is None:
        raise SchPaintRenderError("render", "unavailable_native_generic_font")
    # The generic face has only a regular style; GDI+ simulates bold and
    # italic from it, so any style keeps that face's metrics (the twin of
    # Rust's native_generic resolution; an italic label in a family this
    # machine lacks).
    if native.status is not FontResolutionStatus.EXACT and not (
        native.status is FontResolutionStatus.STYLE_FALLBACK
        and native.resolved_family == "Microsoft Sans Serif"
    ):
        raise SchPaintRenderError("render", "unsupported_native_generic_font_style")
    if not _physical_font_family_matches(str(native.path), "Microsoft Sans Serif"):
        raise SchPaintRenderError("render", "unsupported_native_generic_font_identity")
    return native


@lru_cache(maxsize=256)
def _physical_font_family_matches(font_path: str, family: str) -> bool:
    """Check the selected face rather than a configured logical alias."""
    with TTFont(
        font_path,
        lazy=True,
        fontNumber=font_collection_face_index(font_path, family),
    ) as font_file:
        return any(
            record.nameID == 1 and record.toUnicode().strip() == family
            for record in font_file["name"].names
        )


def _managed_transformed_line_space_ratio(
    *,
    size: float,
    rotation: float,
    ratio: float,
    transform_cache: dict[str, tuple[float, float]] | None,
    cache_key: str | None,
) -> float:
    if cache_key is None or transform_cache is None:
        return ratio
    transformed = (_f32(size), _f32(rotation))
    # Altium's font transform initializes even the default font at first use.
    previous = transform_cache.setdefault(cache_key, transformed)
    # Altium captures keep the cached FontInfo for half-turn reuse (0 and 180
    # degrees) but not for quarter turns.
    turn = abs(previous[1] - transformed[1]) % 180.0
    if abs(previous[0] - transformed[0]) < 0.001 and min(turn, 180.0 - turn) < 0.001:
        return ratio
    return 0.0


@lru_cache(maxsize=256)
def _resolved_font_metrics(
    requested: str,
    bold: bool,
    italic: bool,
    *,
    resolution: FontResolution | None = None,
) -> tuple[str, str, float]:
    if resolution is None:
        resolution = resolve_font_with_style(requested, bold=bold, italic=italic)
    family = resolution.resolved_family or requested
    if resolution.path is None:
        return family, family, 0.0
    metrics = TrueTypeFont(resolution.path, family)
    cell = metrics.ascender + metrics.descender
    spacing = metrics.gdi_line_spacing
    ratio = 0.0 if spacing <= 0 else _f32((spacing - cell) / spacing)
    localized_family = _typographic_family_name(str(resolution.path), family)
    return family, localized_family, ratio


@lru_cache(maxsize=256)
def _typographic_family_name(font_path: str, fallback: str) -> str:
    """Mirror the WPF family name selected by managed FontInfo."""
    try:
        with TTFont(
            font_path,
            lazy=True,
            fontNumber=font_collection_face_index(font_path, fallback),
        ) as font_file:
            name_table = font_file["name"]
            for name_id in (16, 1):
                for platform_id, encoding_id, language_id in (
                    (3, 1, 0x0409),
                    (3, 10, 0x0409),
                    (1, 0, 0),
                ):
                    record = name_table.getName(
                        name_id, platform_id, encoding_id, language_id
                    )
                    if record is not None:
                        value = record.toUnicode().strip()
                        if value:
                            return (
                                value
                                if name_id == 16
                                else _legacy_typographic_family(value)
                            )
    except (KeyError, OSError, ValueError):
        return _legacy_typographic_family(fallback)
    return _legacy_typographic_family(fallback)


def _legacy_typographic_family(family: str) -> str:
    """Approximate WPF family grouping when a font omits name-table ID 16."""
    for suffix in (" Bold Italic", " Bold", " Italic", " Regular"):
        if family.endswith(suffix) and len(family) > len(suffix):
            return family[: -len(suffix)]
    return family


from .._sch_managed_numeric import managed_f32 as _f32
