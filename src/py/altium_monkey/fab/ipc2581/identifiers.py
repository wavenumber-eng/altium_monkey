"""Stable IPC-2581 identifiers for prepared source objects."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TypeVar

_Row = TypeVar("_Row")

QUALIFIED_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_\-#]*(?::[A-Za-z][A-Za-z0-9_\-#]*)*")


@dataclass(frozen=True)
class IdentifierSnapshot:
    values: Mapping[tuple[str, str], str]

    def get(self, category: str, source: str) -> str:
        return self.values[(category, source)]


class IdentifierRegistry:
    def __init__(self) -> None:
        self._values: dict[tuple[str, str], str] = {}
        self._owners: dict[tuple[str, str], str] = {}

    def add(self, category: str, source: str, *, preferred: str | None = None) -> None:
        key = (category, source)
        if key in self._values:
            return
        base = qualified_name(source if preferred is None else preferred)
        identifier = base
        suffix = 2
        while (category, identifier) in self._owners:
            identifier = f"{base}_{suffix}"
            suffix += 1
        self._values[key] = identifier
        self._owners[(category, identifier)] = source

    def alias(self, category: str, source: str, target: str) -> None:
        """Write ``source`` by ``target``'s identifier, adding ``target`` first."""
        self.add(category, target)
        self._values[(category, source)] = self._values[(category, target)]

    def freeze(self) -> IdentifierSnapshot:
        return IdentifierSnapshot(MappingProxyType(dict(self._values)))


def written_net_groups(
    grouped: Mapping[str | None, list[_Row]], identifiers: IdentifierSnapshot
) -> dict[str | None, list[_Row]]:
    """Groups of rows by net name, with nets written by one identifier (merged
    net tie nets) as one group: in its first member's place, holding the
    members' rows in member order, keyed by that first member's name."""
    folded: dict[str | None, list[_Row]] = {}
    first: dict[str, str] = {}
    for name, rows in grouped.items():
        key = (
            None
            if name is None
            else first.setdefault(identifiers.get("net", name), name)
        )
        folded.setdefault(key, []).extend(rows)
    return folded


def qualified_name(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("IPC identifiers must not be blank")
    if QUALIFIED_NAME.fullmatch(stripped):
        return stripped
    normalized = re.sub(r"[^A-Za-z0-9_\-#]+", "_", stripped).strip("_")
    if not normalized:
        normalized = "X"
    if not normalized[0].isalpha():
        normalized = f"X_{normalized}"
    return normalized
