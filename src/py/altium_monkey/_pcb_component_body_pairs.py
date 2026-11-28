"""Checked custody for ordinary and analytic component-body companions."""

from __future__ import annotations

import struct
import weakref
from collections.abc import Mapping
from dataclasses import dataclass

from .altium_record_pcb__component_body import AltiumPcbComponentBody
from .altium_record_pcb__shapebased_region import PcbExtendedVertex, PcbSimpleVertex

_ORDINARY = "ComponentBodies6/Data"
_ANALYTIC = "ShapeBasedComponentBodies6/Data"


class PcbComponentBodyCompanionError(ValueError):
    """The original component-body relationship cannot be proved unchanged."""


class _UnprovableState(Exception):
    pass


def _freeze(value: object) -> object:
    if value is None or isinstance(value, (bool, int, str, bytes)):
        return (type(value), value)
    if isinstance(value, float):
        return (type(value), struct.pack("<d", value))
    if isinstance(value, (list, tuple)):
        return (type(value), tuple(_freeze(item) for item in value))
    if isinstance(value, dict):
        return (
            type(value),
            tuple((_freeze(key), _freeze(item)) for key, item in value.items()),
        )
    if type(value) in (PcbExtendedVertex, PcbSimpleVertex):
        return (
            type(value),
            tuple((key, _freeze(item)) for key, item in vars(value).items()),
        )
    raise _UnprovableState


def _state(record: AltiumPcbComponentBody) -> object | None:
    # Writer cache signatures coerce scalar types and sort properties. This
    # independent read-query witness preserves both types and item order.
    excluded = {
        "_record",
        "_raw_record",
        "_raw_binary_signature",
        "_properties_raw_signature",
        "_geometry_raw_signature",
    }
    try:
        return tuple(
            (key, _freeze(value))
            for key, value in vars(record).items()
            if key not in excluded
        )
    except _UnprovableState:
        return None


@dataclass(frozen=True)
class _CapturedBody:
    record: AltiumPcbComponentBody
    section: str
    offset: int
    physical_index: int | None
    raw: bytes
    common: bytes
    properties: bytes | None
    state: object | None


class _BodyCompanionSource:
    def __init__(self, owner: object) -> None:
        self._owner = weakref.ref(owner)
        self._rows: list[_CapturedBody] = []
        self._complete = False

    def capture(
        self,
        record: AltiumPcbComponentBody,
        section: str,
        offset: int,
        physical_index: int | None,
    ) -> None:
        raw = record._raw_binary
        raw = raw if isinstance(raw, bytes) else b""
        self._rows.append(
            _CapturedBody(
                record,
                section,
                offset,
                physical_index,
                raw,
                raw[5:18],
                record._properties_raw,
                _state(record),
            )
        )

    def seal(self, streams: Mapping[str, bytes]) -> None:
        self._complete = all(
            row.section in (_ORDINARY, _ANALYTIC) for row in self._rows
        ) and all(
            self._section_complete(streams, section)
            for section in (_ORDINARY, _ANALYTIC)
        )

    def _section_complete(self, streams: Mapping[str, bytes], section: str) -> bool:
        rows = [row for row in self._rows if row.section == section]
        data = streams.get(section)
        header = streams.get(section.removesuffix("Data") + "Header")
        if data is None:
            return not rows and (header is None or header == bytes(4))
        if header is not None and (
            len(header) != 4 or int.from_bytes(header, "little") != len(rows)
        ):
            return False
        offset = 0
        for physical_index, row in enumerate(rows):
            if (
                row.offset != offset
                or row.physical_index != physical_index
                or not row.raw
                or len(row.common) != 13
                or row.properties is None
                or memoryview(data)[offset : offset + len(row.raw)] != row.raw
            ):
                return False
            offset += len(row.raw)
        return offset == len(data)

    @staticmethod
    def _failure(index: int, message: str) -> PcbComponentBodyCompanionError:
        return PcbComponentBodyCompanionError(f"{_ORDINARY}[{index}]: {message}")

    def companion_index(
        self,
        owner: object,
        ordinary: list[AltiumPcbComponentBody],
        analytic: list[AltiumPcbComponentBody],
        index: int,
    ) -> int | None:
        if type(index) is not int:
            raise TypeError("ordinary_index must be an integer")
        if index < 0 or index >= len(ordinary):
            raise IndexError("ordinary_index is outside component_bodies")
        if self._owner() is not owner:
            raise self._failure(index, "body custody belongs to a different document")
        if not self._complete:
            raise self._failure(index, "complete original body streams are unavailable")
        ordinary_rows, _ = self._current(ordinary, _ORDINARY, index)
        analytic_rows, analytic_indexes = self._current(analytic, _ANALYTIC, index)
        current = next(row for row in ordinary_rows if row.record is ordinary[index])
        key = (current.common, current.properties)
        logical = [row for row in ordinary_rows if (row.common, row.properties) == key]
        shapes = [row for row in analytic_rows if (row.common, row.properties) == key]
        if len(logical) != 1 or len(shapes) > 1:
            raise self._failure(index, "body companion relationship is ambiguous")
        return analytic_indexes[id(shapes[0].record)] if shapes else None

    def _current(
        self, records: list[AltiumPcbComponentBody], section: str, index: int
    ) -> tuple[list[_CapturedBody], dict[int, int]]:
        rows = [row for row in self._rows if row.section == section]
        indexes = {id(record): position for position, record in enumerate(records)}
        expected = {id(row.record) for row in rows}
        if (
            type(records) is not list
            or len(indexes) != len(records)
            or len(records) != len(rows)
            or set(indexes) != expected
            or len(expected) != len(rows)
        ):
            raise self._failure(index, f"{section} original/current membership changed")
        for row in rows:
            if row.state is None or _state(row.record) != row.state:
                raise self._failure(
                    index,
                    f"{section}[{indexes[id(row.record)]}] Source fields were edited or cannot be proved",
                )
        return rows, indexes
