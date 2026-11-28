"""Drawing diagnostics, reported beside the Paint IR and never inside it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from ._errors import SchPaintError, SchPaintRenderError
from ._model import SchPaintSourceLink

if TYPE_CHECKING:
    from ._model import SchPaintIR
    from .generated import models as dto

SchPaintSeverity = Literal["error", "warning", "info"]
"""error: the object was left out. warning: drawn by a rule not yet checked
against Altium. info: skipped the way Altium skips it."""


@dataclass(frozen=True, slots=True)
class SchPaintDiagnostic:
    """One drawing diagnostic about one source object, or the whole document.

    ``source_kind`` is the drawn scene's Paint IR source kind. ``command_index``
    names the Paint IR command the SVG writer left out, None otherwise.
    """

    severity: SchPaintSeverity
    code: str
    detail: str | None = None
    source: SchPaintSourceLink | None = None
    source_slot: int | None = None
    source_kind: dto.SourceKind | None = None
    command_index: int | None = None
    _source_object: object | None = field(
        default=None, repr=False, compare=False, kw_only=True
    )

    def as_error(self) -> SchPaintRenderError:
        """The strict-output failure for this diagnostic."""
        return SchPaintRenderError("render", self.code, detail=self.detail)


@dataclass(frozen=True, slots=True)
class SchPaintReport:
    """A drawn scene and the diagnostics reported while drawing it."""

    document: SchPaintIR
    diagnostics: tuple[SchPaintDiagnostic, ...] = ()

    def strict(self) -> SchPaintIR:
        """Strict output: the scene when no object was left out."""
        for diagnostic in self.diagnostics:
            if diagnostic.severity == "error":
                raise diagnostic.as_error()
        return self.document


def error_diagnostic(error: SchPaintError, source: object | None) -> SchPaintDiagnostic:
    """An error diagnostic for an object left out because of `error`."""
    return SchPaintDiagnostic(
        "error", error.reason, error.detail, _source_object=source
    )


def resolve_diagnostics(
    diagnostics: Iterable[SchPaintDiagnostic],
    slots: Mapping[int, int],
    links: Callable[[object], dto.SourceLink | None],
    *,
    source_kind: dto.SourceKind | None = None,
) -> tuple[SchPaintDiagnostic, ...]:
    """Attach each object's record slot and source link, and the scene's
    source kind; order by slot.

    The order is the source record order, then emission order within one
    record; document-level diagnostics come first. Rust uses the same order.
    """
    resolved: list[SchPaintDiagnostic] = []
    for diagnostic in diagnostics:
        if source_kind is not None and diagnostic.source_kind is None:
            diagnostic = replace(diagnostic, source_kind=source_kind)
        source = diagnostic._source_object
        if source is None:
            resolved.append(diagnostic)
            continue
        link = links(source)
        resolved.append(
            replace(
                diagnostic,
                source=SchPaintSourceLink(link) if link is not None else None,
                source_slot=slots.get(id(source)),
                _source_object=None,
            )
        )
    resolved.sort(key=lambda item: -1 if item.source_slot is None else item.source_slot)
    return tuple(resolved)


__all__ = (
    "SchPaintDiagnostic",
    "SchPaintReport",
    "SchPaintSeverity",
    "error_diagnostic",
    "resolve_diagnostics",
)
