"""Shared text-normalization helpers."""

from __future__ import annotations


def normalized_object_text(value: object) -> str:
    return str(value or "").strip()


def ordinal_upper(text: str) -> str:
    """
    The key .NET ``OrdinalIgnoreCase`` compares by: each character's
    one-to-one upper case, keeping a character whose upper case expands.
    """
    return "".join(
        upper if len(upper := character.upper()) == 1 else character
        for character in text
    )


def xml_boolean(value: bool) -> str:
    """The XML Schema boolean form of ``value``: ``true`` or ``false``."""
    return "true" if value else "false"
