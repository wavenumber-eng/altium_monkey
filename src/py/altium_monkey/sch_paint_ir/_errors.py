"""Public errors for schematic Paint IR."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from altium_monkey.altium_schematic_contract import SchematicContractError

if TYPE_CHECKING:
    from ._diagnostics import SchPaintDiagnostic


class SchPaintError(ValueError):
    """Base class for stable schematic Paint IR failures."""

    def __init__(
        self,
        code: str,
        reason: str,
        *,
        path: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.code = code
        self.reason = reason
        self.path = path
        self.detail = detail
        location = path or "<root>"
        suffix = f": {detail}" if detail else ""
        super().__init__(f"{code}/{reason} at {location}{suffix}")


class SchPaintDecodeError(SchPaintError):
    """Paint IR JSON text or framing could not be decoded."""


class SchPaintVersionError(SchPaintError):
    """Paint IR has a missing or unsupported schema identity."""


class SchPaintLimitError(SchPaintError):
    """Paint IR exceeds a bounded resource ceiling."""


class SchPaintValidationError(SchPaintError):
    """Paint IR violates its structural or semantic contract."""


class SchPaintRenderError(SchPaintError):
    """Valid Paint IR cannot be represented by the requested adapter."""


_DECODE_REASONS = {"duplicate_key", "invalid_json", "invalid_utf8", "json_bom"}
_LIMIT_REASONS = {
    "array_limit",
    "collection_limit",
    "depth_limit",
    "input_too_large",
    "member_limit",
    "output_too_large",
    "string_limit",
    "total_string_limit",
}


def translate_contract_error(error: SchematicContractError) -> SchPaintError:
    """Translate an internal contract failure to the stable public hierarchy."""
    arguments = {
        "reason": error.code,
        "path": error.path or None,
        "detail": error.detail,
    }
    if error.code == "unsupported_schema":
        return SchPaintVersionError("version", **arguments)
    if error.code in _DECODE_REASONS:
        return SchPaintDecodeError("decode", **arguments)
    if error.code in _LIMIT_REASONS or error.code.endswith("_limit"):
        return SchPaintLimitError("limit", **arguments)
    return SchPaintValidationError("validation", **arguments)


__all__ = (
    "SchPaintDecodeError",
    "SchPaintError",
    "SchPaintLimitError",
    "SchPaintRenderError",
    "SchPaintValidationError",
    "SchPaintVersionError",
)


def _record_preparation_diagnostic(
    diagnostics: list[SchPaintDiagnostic],
    error: SchPaintError,
    source: object,
    *,
    owner: object | None,
    source_objects: Sequence[object],
    parents: Mapping[int, object | None] | None,
    context: str,
) -> None:
    """Leave one source object out with an error diagnostic; the sheet carries on."""
    from ._diagnostics import error_diagnostic

    del source_objects, parents
    logging.getLogger(__name__).debug(
        "Schematic drawing left out %s (owner %s) in %s: %s/%s %r",
        type(source).__name__,
        type(owner).__name__ if owner is not None else None,
        context,
        error.code,
        error.reason,
        error.detail,
    )
    diagnostics.append(error_diagnostic(error, source))
