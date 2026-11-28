"""Problems met while reading a schematic file, reported beside the model."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class SchReadDiagnostic:
    """A problem met while reading a schematic file; reading went on.

    ``severity`` is ``"warning"`` (kept without a typed model, or read with
    Altium's tolerance) or ``"error"`` (could not be read; kept as stored, so
    an unchanged save writes it back, and costs only itself). ``stream`` names
    the stream or symbol storage, and ``record_index`` the record's index
    among the stream's records after its header (0 for a whole stream).
    """

    severity: Literal["warning", "error"]
    code: str
    stream: str
    record_index: int
    detail: str = ""


def describe_error(error: BaseException) -> str:
    """The diagnostic detail for an exception: its type and message."""
    return f"{type(error).__name__}: {error}"
