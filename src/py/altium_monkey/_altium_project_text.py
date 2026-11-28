"""Text decoding policy shared by Altium's INI project files."""

from __future__ import annotations

import codecs

PROJECT_TEXT_PRIMARY_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "cp1252")
PROJECT_TEXT_LOSSY_FALLBACK = "latin-1"
PROJECT_TEXT_UTF16 = "utf-16"
PROJECT_TEXT_UTF16_LOSSY = "utf-16-lossy"
_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def decode_project_text(raw: bytes) -> tuple[str, str]:
    """Decode project INI bytes and return ``(text, encoding)``.

    UTF-8 (with or without a BOM) is tried first, then Windows-1252. Latin-1
    always succeeds and is the lossy last resort; callers decide how to report
    any encoding other than ``utf-8-sig``.
    """
    for encoding in PROJECT_TEXT_PRIMARY_ENCODINGS:
        try:
            # codec: project INI file text, whole-file encoding detection
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    # codec: project INI file text, whole-file encoding detection
    return raw.decode(PROJECT_TEXT_LOSSY_FALLBACK), PROJECT_TEXT_LOSSY_FALLBACK


def decode_utf16_bom_text(raw: bytes) -> tuple[str, str] | None:
    """Decode text that starts with a UTF-16 BOM, else return None.

    The encoding is ``utf-16``, or ``utf-16-lossy`` when invalid code units
    were replaced with U+FFFD.
    """
    if not raw.startswith(_UTF16_BOMS):
        return None
    try:
        # codec: project INI file text, whole-file encoding detection
        return raw.decode(PROJECT_TEXT_UTF16), PROJECT_TEXT_UTF16
    except UnicodeDecodeError:
        # codec: project INI file text, whole-file encoding detection
        return raw.decode(PROJECT_TEXT_UTF16, "replace"), PROJECT_TEXT_UTF16_LOSSY
