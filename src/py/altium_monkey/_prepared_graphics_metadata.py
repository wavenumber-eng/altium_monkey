"""Source-derived display facts captured with an owned compiler generation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .altium_design import AltiumDesign
    from .altium_compiled_design_model import AltiumCompiledDesign
    from .altium_schdoc import AltiumSchDoc
    from ._owned_schematic_sources import _RetainedSchematicSources
    from .sch_paint_ir._artwork import SheetWatermark


@dataclass(frozen=True, slots=True)
class CapturedModifiedDate:
    value: str | None
    error: OSError | ValueError | OverflowError | None = None

    def get_value(self) -> str:
        if self.error is not None:
            raise self.error
        if self.value is None:
            raise RuntimeError("captured source modified date has no value or failure")
        return self.value


@dataclass(frozen=True, slots=True)
class CapturedSourceGraphics:
    modified_date: CapturedModifiedDate
    watermarks: tuple[SheetWatermark, ...] | None
    sheet_total: str | None
    watermark_error: OSError | ValueError | None = None


@dataclass(frozen=True, slots=True)
class PreparedGraphicsContext:
    project_parameters: Mapping[str, str] | None
    sources: Mapping[int, CapturedSourceGraphics]


def capture_graphics_context(
    owner: AltiumDesign,
    compiled: AltiumCompiledDesign,
    registration: _RetainedSchematicSources,
) -> PreparedGraphicsContext:
    from .altium_design_compiler import _project_document_order

    document_order = (
        {}
        if owner.project is None
        else _project_document_order(owner.project, compiled.logical_documents)
    )
    result: dict[int, CapturedSourceGraphics] = {}
    for logical in compiled.logical_documents:
        if logical.ordinal in result:
            continue
        source = registration.sources[logical.ordinal]._document
        modified = _capture_modified(registration.paths[logical.id])
        result[logical.ordinal] = _capture_source_graphics(
            owner, compiled, source, modified, logical.id in document_order
        )
    parameters = (
        None
        if owner.project is None
        else MappingProxyType(dict(owner.project.parameters))
    )
    return PreparedGraphicsContext(parameters, MappingProxyType(result))


def _capture_source_graphics(
    owner: AltiumDesign,
    compiled: AltiumCompiledDesign,
    source: AltiumSchDoc,
    modified: CapturedModifiedDate,
    declared: bool,
) -> CapturedSourceGraphics:
    try:
        device = owner._project_sheet_is_device(source)
        editable = not device or compiled.options.allow_device_sheet_editing
        watermarks = source._paint_sheet_watermarks(
            device_sheet=device, editable=editable
        )
    except (OSError, ValueError) as error:
        return CapturedSourceGraphics(modified, None, None, error)
    # SheetNumberingResolver only feeds eligible, declared sheets to the updater.
    total = (
        str(len(compiled.logical_documents))
        if compiled.options.auto_sheet_numbering and declared and editable
        else None
    )
    return CapturedSourceGraphics(modified, watermarks, total)


def _capture_modified(path: str) -> CapturedModifiedDate:
    # A project page's document parameters come from
    # Altium's parameter override lookup, which takes ModifiedDate from
    # its special document parameters: Altium's last-write-time lookup
    # (LastWriteTimeUtc) date, as on a free document.
    try:
        value = datetime.fromtimestamp(Path(path).stat().st_mtime, tz=timezone.utc)
    except (OSError, ValueError, OverflowError) as error:
        return CapturedModifiedDate(None, error)
    return CapturedModifiedDate(f"{value.month}/{value.day}/{value.year}")
