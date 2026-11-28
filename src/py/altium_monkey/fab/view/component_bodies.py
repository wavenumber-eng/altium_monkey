"""A board's embedded STEP models, and which one a component body draws.

The Fab view states each component's 3D bodies and the step's embedded
models (contract 2.16). A model is an embedded entry whose payload is a STEP
file: its record's id, name and checksum, and the SHA-256 of its
decompressed payload. A body finds its model as pcb-svg's HLR found it:
by MODELID, then by name (its file name, case-insensitive), then, among
several, the one whose checksum is the body's, else the first.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_record_pcb__component_body import (
        AltiumPcbComponentBody,
    )


@dataclass(frozen=True, slots=True)
class PcbEmbeddedModel:
    """One embedded STEP model: its entry's index, the record's id, name and
    checksum, and the decompressed payload's SHA-256."""

    index: int
    id: str
    name: str
    checksum: int
    sha256: str


def embedded_step_models(pcbdoc: AltiumPcbDoc) -> tuple[PcbEmbeddedModel, ...]:
    """The board's embedded models whose payload is a STEP file, in entry
    order."""

    entries = pcbdoc.get_embedded_model_entries()
    summaries = pcbdoc.embedded_model_summaries(include_hashes=True)
    found: list[PcbEmbeddedModel] = []
    for (model, _), summary in zip(entries, summaries, strict=True):
        if (
            summary.model_format != "step"
            or not summary.payload_available
            or summary.payload_sha256 is None
        ):
            continue
        found.append(
            PcbEmbeddedModel(
                summary.index,
                str(getattr(model, "id", "") or "").strip("\x00"),
                str(getattr(model, "name", "") or "").strip().strip("\x00"),
                int(getattr(model, "checksum", 0) or 0),
                summary.payload_sha256,
            )
        )
    return tuple(found)


def _model_id(value: object) -> str:
    return str(value or "").strip().upper().strip("\x00")


def _model_name(value: object) -> str:
    text = str(value or "").strip().strip("\x00")
    return text.replace("\\", "/").split("/")[-1].lower() if text else ""


def _checksum(value: object) -> int | None:
    text = str(value if value is not None else "").strip().strip("\x00")
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def body_model(
    body: AltiumPcbComponentBody, models: Sequence[PcbEmbeddedModel]
) -> PcbEmbeddedModel | None:
    """The embedded model a body draws, or None when the board holds none
    it names."""

    properties = body.properties
    model_id = _model_id(properties.get("MODELID"))
    name = _model_name(properties.get("MODEL.NAME"))
    checksum = _checksum(properties.get("MODEL.CHECKSUM"))
    candidates = [
        model for model in models if model_id and _model_id(model.id) == model_id
    ]
    if not candidates and name:
        candidates = [model for model in models if _model_name(model.name) == name]
    if not candidates:
        return None
    if checksum is not None:
        for model in candidates:
            if model.checksum == checksum:
                return model
    if name:
        for model in candidates:
            if _model_name(model.name) == name:
                return model
    return candidates[0]


__all__ = ("PcbEmbeddedModel", "body_model", "embedded_step_models")
