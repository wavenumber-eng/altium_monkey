"""Strict ODB++ v8.1u4 entity naming and ``misc/userattr`` declaration tracking.

Every entity name on disk (job root, steps, layers, custom symbols) matches
``^[a-z0-9_.+-]{1,64}$``, avoids Windows reserved device stems, and is
disambiguated deterministically for NTFS case-insensitive uniqueness.
"""

from __future__ import annotations

import re

from .model import OdbUserAttr

MAX_ENTITY_NAME_LEN = 64

_NON_ENTITY_RE = re.compile(r"[^a-z0-9_.+-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")

_WIN_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def _guard_reserved(name: str) -> str:
    """Prefix a Windows reserved device stem with an underscore."""

    stem = name.split(".", 1)[0]
    if stem in _WIN_RESERVED:
        return f"_{name}"
    return name


def _truncate_entity(name: str, limit: int) -> str:
    """Truncate an entity name to ``limit`` chars without leaving a trailing dot."""

    trimmed = name[:limit].rstrip(".")
    if not trimmed:
        return "x"
    return trimmed


def sanitize_entity_name(raw: str, fallback: str = "unnamed") -> str:
    """Normalize arbitrary text into a strict lowercase ODB++ entity name."""

    lowered = raw.strip().lower()
    cleaned = _NON_ENTITY_RE.sub("_", lowered)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned)
    cleaned = cleaned.strip("_").rstrip(".")
    if not cleaned:
        cleaned = fallback.strip().lower() or "unnamed"
    cleaned = _guard_reserved(cleaned)
    cleaned = _truncate_entity(cleaned, MAX_ENTITY_NAME_LEN)
    return _guard_reserved(cleaned)[:MAX_ENTITY_NAME_LEN].rstrip(".")


class NameAllocator:
    """Deterministic collision-free allocator for lowercase ODB++ entity names."""

    __slots__ = ("_used",)

    def __init__(self) -> None:
        self._used: set[str] = set()

    def allocate(self, raw: str, *, fallback: str = "unnamed") -> str:
        """Return a unique strict entity name, suffixing ``_2``, ``_3`` on collision."""

        base = sanitize_entity_name(raw, fallback=fallback)
        if base not in self._used:
            self._used.add(base)
            return base
        index = 2
        while True:
            suffix = f"_{index}"
            prefix = _truncate_entity(base, MAX_ENTITY_NAME_LEN - len(suffix))
            candidate = _guard_reserved(f"{prefix}{suffix}")
            if len(candidate) > MAX_ENTITY_NAME_LEN:
                prefix = _truncate_entity(base, MAX_ENTITY_NAME_LEN - len(suffix) - 1)
                candidate = _guard_reserved(f"{prefix}{suffix}")
            if candidate not in self._used:
                self._used.add(candidate)
                return candidate
            index += 1


class UserAttrRegistry:
    """Tracks every custom user attribute emitted so ``misc/userattr`` declares all."""

    __slots__ = ("_entries",)

    def __init__(self) -> None:
        self._entries: dict[str, OdbUserAttr] = {}

    def declare(
        self, kind: str, name: str, entity: str, default: str = ""
    ) -> None:
        """Register a non-system custom attribute definition."""

        if not name or name.startswith("."):
            return
        if name not in self._entries:
            self._entries[name] = OdbUserAttr(
                kind=kind, name=name, entity=entity, default=default
            )

    def entries(self) -> tuple[OdbUserAttr, ...]:
        """Return all declared custom attributes in deterministic name order."""

        return tuple(self._entries[key] for key in sorted(self._entries))


def sanitize_printable_token(raw: str, fallback: str = "UNKNOWN") -> str:
    """Sanitize text into a non-empty printable ASCII token without spaces or ``;``."""

    stripped = raw.strip()
    if not stripped:
        return fallback
    chars = [
        ch if (0x21 <= ord(ch) <= 0x7E and ch != ";") else "_" for ch in stripped
    ]
    token = "".join(chars)
    return token if token else fallback


def sanitize_prp_key(raw: str) -> str:
    """Sanitize a ``PRP`` property key into printable ASCII without spaces, ``;``, or ``'``."""

    stripped = raw.strip()
    if not stripped:
        return "PROP"
    chars = [
        ch if (0x21 <= ord(ch) <= 0x7E and ch not in (";", "'")) else "_"
        for ch in stripped
    ]
    return "".join(chars) or "PROP"


def sanitize_prp_value(raw: str) -> str:
    """Sanitize a ``PRP`` value as clean UTF-8 without control chars or single quotes."""

    chars: list[str] = []
    for ch in raw:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            chars.append(" ")
        elif ch == "'":
            chars.append('"')
        else:
            chars.append(ch)
    return "".join(chars).strip()


class TokenAllocator:
    """Deterministic collision-free allocator for sanitized ASCII tokens (NET/PKG)."""

    __slots__ = ("_used",)

    def __init__(self, reserved: tuple[str, ...] = ()) -> None:
        self._used: set[str] = set(reserved)

    def allocate(self, raw: str, *, fallback: str = "UNKNOWN") -> str:
        """Return a unique sanitized printable ASCII token, suffixing ``_2``, ``_3``."""

        base = sanitize_printable_token(raw, fallback=fallback)
        if base not in self._used:
            self._used.add(base)
            return base
        index = 2
        while True:
            candidate = f"{base}_{index}"
            if candidate not in self._used:
                self._used.add(candidate)
                return candidate
            index += 1


__all__ = [
    "MAX_ENTITY_NAME_LEN",
    "NameAllocator",
    "TokenAllocator",
    "UserAttrRegistry",
    "sanitize_entity_name",
    "sanitize_printable_token",
    "sanitize_prp_key",
    "sanitize_prp_value",
]
