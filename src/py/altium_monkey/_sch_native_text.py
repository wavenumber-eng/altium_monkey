"""Managed UTF-16 negation and overline source text rules."""

from __future__ import annotations

from collections.abc import Sequence


def _apply_single_slash_negation(text: str, *, enabled: bool) -> str:
    """Expand a leading slash to managed whole-string negation markers."""
    if not enabled or not text.startswith("\\"):
        return text
    clean_units = [unit for unit in _utf16_code_units(text) if unit != ord("\\")]
    expanded = [item for unit in clean_units for item in (unit, ord("\\"))]
    return _text_from_utf16_code_units(expanded)


def _utf16_code_units(text: str) -> list[int]:
    # codec: UTF-16 code-unit indexing, not file text
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    return [
        int.from_bytes(encoded[index : index + 2], "little")
        for index in range(0, len(encoded), 2)
    ]


def _text_from_utf16_code_units(code_units: Sequence[int]) -> str:
    encoded = b"".join(code_unit.to_bytes(2, "little") for code_unit in code_units)
    # codec: UTF-16 code-unit indexing, not file text
    return encoded.decode("utf-16-le", errors="surrogatepass")


def split_overline_text(
    text: str, *, single_slash_negation: bool = False
) -> tuple[str, list[int]]:
    """
    Return clean text plus character indexes that carry an overline.
    """
    clean_text, segments = _split_overline_text_details(
        text, single_slash_negation=single_slash_negation
    )
    return clean_text, [index for index, _include_rsb in segments]


def _split_overline_text_details(
    text: str, *, single_slash_negation: bool = False
) -> tuple[str, list[tuple[int, bool]]]:
    """Retain managed per-marker right-side-bearing measurement state."""
    text = _apply_single_slash_negation(text, enabled=single_slash_negation)
    clean_units: list[int] = []
    overline_segments: list[tuple[int, bool]] = []
    source_units = _utf16_code_units(text)

    for source_index, code_unit in enumerate(source_units):
        if code_unit == ord("\\"):
            if clean_units:
                overline_segments.append(
                    (len(clean_units) - 1, source_index < len(source_units) - 1)
                )
            continue
        clean_units.append(code_unit)

    return (_text_from_utf16_code_units(clean_units), overline_segments)


def _format_pin_rotation_number(
    value: int | float, *, digits: int, strip: bool = False
) -> str:
    """Preserve the pin anchor formatter used by direct paint requests."""
    formatted = f"{float(value):.{digits}f}"
    return formatted.rstrip("0").rstrip(".") if strip else formatted
