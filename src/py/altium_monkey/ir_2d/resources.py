"""Resource-resolution boundary shared by IR 2D producers and renderers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ResolvedResource:
    """One resolved immutable binary resource."""

    media_type: str
    data: bytes
    sha256: str | None = None


class ResourceResolver(Protocol):
    """Resolve an opaque GFX resource URI without prescribing storage."""

    def resolve(self, uri: str) -> ResolvedResource | None:
        """Return the resource for ``uri`` or ``None`` when unavailable."""


__all__ = ("ResolvedResource", "ResourceResolver")
