"""Private helpers for reading and writing the SchDoc container."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import cast

from .altium_serializer import Fields, _read_param_boolean
from .altium_sch_auxiliary_codec import (
    SchAuxiliaryEntry,
    SchAuxiliaryStreamError,
    _decode_managed_auxiliary_stream,
    _first_managed_storage_entries,
)
from .altium_schlib_container import (
    SchLibContainerError,
    _BinaryFieldReader,
    _SchJsonLimits,
    _casefold_value,
    _instruction,
    _is_file_kind_header,
    _parse_instruction_stream,
    _read_int,
    _require_distinct_storage_names,
    _snapshot_container,
)
from .altium_utilities import SchematicRecord

SCHDOC_V5_HEADER = "Protel for Windows - Schematic Capture Binary File Version 5.0"

# The objects Altium ignores: records the FileHeader and
# Additional loops count against Weight but neither import nor add to a
# warehouse.
SCHDOC_IGNORED_RECORD_CODES = frozenset({220, 221, 222, 223, 240, 241})

SchDocContainerError = SchLibContainerError


@dataclass(frozen=True, slots=True)
class _SchDocWarehouse:
    """
    One warehouse stream as Altium's importer document V5 reads it: the header
    record, the Weight records the importer reads, and the records after them,
    which it never reads.
    """

    header: dict[str, object]
    records: tuple[dict[str, object], ...]
    stored_weight: int | None
    unread: tuple[dict[str, object], ...] = ()

    @property
    def weight_is_stale(self) -> bool:
        if self.stored_weight is None:
            return bool(self.records or self.unread)
        return self.stored_weight != len(self.records) + len(self.unread)


def _parse_warehouse(data: bytes, stream: str) -> _SchDocWarehouse:
    """
    Read one SchDoc warehouse stream (FileHeader, Additional or
    ObjectDefinitions) as Altium's base warehouse reader,
    Altium's additional warehouse reader and Altium's custom warehouse import read it.

    Each reads the first record's RECORD (Altium's instruction import), HEADER (Altium's
    string import) and Weight (Altium's integer import: int.TryParse, else 0), then
    loops ``for (i < Weight)`` over the records that follow: a negative Weight reads
    none, and records after the Weight records are never read. Records are framed by
    Altium's record reader (`_parse_instruction_stream`), so a record cut by the stream
    end is read with stale bytes and an empty stream reads as an empty header.
    """
    framed = _parse_instruction_stream(data, stream)
    header = _warehouse_header(framed[0] if framed else SchematicRecord(), stream)
    stored = _casefold_value(header, "Weight")
    weight = _read_int(stored)
    count = max(weight, 0)
    return _SchDocWarehouse(
        header,
        tuple(framed[1 : 1 + count]),
        None if stored is None else weight,
        tuple(framed[1 + count :]),
    )


def _warehouse_header(record: dict[str, object], stream: str) -> dict[str, object]:
    """
    The fields the importer reads from a warehouse's first record. A binary
    (mode 1) record is read in binary through the same Import_* calls
    (`_binary_warehouse_header`); for a text record RECORD goes through
    the byte read, whose Convert.ToByte refuses an integer outside 0 to 255.
    """
    if record.get("__BINARY_RECORD__"):
        return _binary_warehouse_header(cast(bytes, record["__BINARY_DATA__"]), stream)
    _instruction(_casefold_value(record, "RECORD"), stream)
    return record


def _binary_warehouse_header(payload: bytes, stream: str) -> dict[str, object]:
    """
    A binary warehouse header as Altium's schematic reader reads it in binary mode:
    the RECORD byte, HEADER as a length byte and ANSI bytes (Altium's string read), and
    Weight as an int32 (the integer read); the FileHeader then reads MinorVersion
    (int32) and UniqueID (Altium's string read). A read past the record throws
    (Altium's binary field read). Probe run
    20260928T192143-reader-probes-sch: p_fh_header_binary_named and
    p_fh_header_binary40 opened with every Weight record loaded.
    """
    reader = _BinaryFieldReader(payload, stream)
    fields: dict[str, object] = {"RECORD": str(reader.take(1)[0])}
    fields["HEADER"] = reader.pascal_string()
    fields["Weight"] = str(struct.unpack("<i", reader.take(4))[0])
    if stream.casefold() == "fileheader":
        fields["MinorVersion"] = str(struct.unpack("<i", reader.take(4))[0])
        fields["UniqueID"] = reader.pascal_string()
    return fields


def _require_schdoc_file_kind(header: dict[str, object]) -> None:
    """
    Refuse a file whose FileHeader HEADER does not name a V5 SchDoc.
    Altium's file kind from file name lookup compares it with
    StringComparison.OrdinalIgnoreCase and loads nothing from a file it does
    not identify. Additional and ObjectDefinitions headers are never compared.
    """
    if not _is_file_kind_header(header, SCHDOC_V5_HEADER):
        raise SchDocContainerError(
            "unsupported",
            "FileHeader HEADER is not the SchDoc V5 file kind",
            stream="FileHeader",
        )


def _header_value(header: dict[str, object], field: str) -> object | None:
    return _casefold_value(header, field)


def _root_stream_path(streams: dict[str, bytes], name: str) -> str | None:
    matches = [
        path
        for path in streams
        if "/" not in path and path.casefold() == name.casefold()
    ]
    if len(matches) > 1:
        raise SchDocContainerError(
            "duplicate", f"modeled stream {name} collides case-insensitively"
        )
    return matches[0] if matches else None


def _root_stream(streams: dict[str, bytes], name: str) -> bytes | None:
    path = _root_stream_path(streams, name)
    return streams[path] if path is not None else None


def _validate_root_entry_names(
    streams: dict[str, bytes], storages: tuple[str, ...]
) -> None:
    """
    Refuse root entries whose names OpenMcdf treats as one.

    Opening the FileHeader loads the root storage's children, and OpenMcdf
    CompoundFile.DoLoadChildren inserts each into an RbTree ordered by
    DirectoryEntry.CompareTo (name length, then char.ToUpperInvariant); RbTree.Insert
    throws for two names that compare equal. A root storage that shares a modeled
    stream's name is otherwise ignored: Altium's additional warehouse reader and the
    extended warehouse reader catch StartStream's failure and Altium's custom warehouse
    import checks StreamExists first.
    """
    names = tuple(path for path in (*streams, *storages) if "/" not in path)
    try:
        _require_distinct_storage_names(names)
    except SchLibContainerError as exc:
        raise SchDocContainerError(
            "duplicate", "root entry names collide case-insensitively"
        ) from exc


def _record_code(record: dict[str, object], stream: str) -> int:
    """
    The object code Altium's importer document V5 reads from a record:
    Altium's instruction import of RECORD (the byte read: int.TryParse, else 0, and
    Convert.ToByte refuses an integer outside 0 to 255), and for 254 the
    extended code its extended instruction import of RECORDEX (the integer read).
    """
    if record.get("__BINARY_RECORD__"):
        # Not modeled: Altium imports a binary object record from binary
        # fields in Altium's per-record import order (probe run
        # 20260928T192143-reader-probes-sch: p_fh_binary_line and
        # p_fh_binary_pin_doclayout opened). Monkey has no binary reader for
        # SchDoc object records and refuses them.
        raise SchDocContainerError(
            "unsupported",
            f"{stream} binary object records are not supported",
            stream=stream,
        )
    code = _instruction(_casefold_value(record, "RECORD"), stream)
    if code == 254:
        return _read_int(_casefold_value(record, "RECORDEX"))
    return code


def _record_owner_index(record: dict[str, object]) -> int:
    """OwnerIndex as Altium's file format reader imports it: the integer read
    (int.TryParse, else 0)."""
    return _read_int(_casefold_value(record, "OwnerIndex"))


def _record_uses_additional_owner(record: dict[str, object]) -> bool:
    return _read_param_boolean(record, Fields.OWNER_INDEX_ADDITIONAL_LIST)


def _parse_storage(data: bytes | None) -> tuple[SchAuxiliaryEntry, ...]:
    """
    The Storage stream's embedded objects as
    Altium's extended warehouse reader reads them. No image content
    refuses the document: Altium's image cache catches every decode
    failure and the IMAGE loads without a picture.
    """
    if data is None:
        return ()
    try:
        result = _decode_managed_auxiliary_stream(data, expected_header="Icon storage")
    except SchAuxiliaryStreamError as exc:
        raise SchDocContainerError(
            exc.kind,
            exc.reason,
            stream="Storage",
            byte_offset=exc.offset,
        ) from exc
    return _first_managed_storage_entries(result.entries)


def _storage_weight_is_stale(data: bytes) -> bool:
    try:
        result = _decode_managed_auxiliary_stream(data, expected_header="Icon storage")
    except SchAuxiliaryStreamError as exc:
        raise SchDocContainerError(
            exc.kind,
            exc.reason,
            stream="Storage",
            byte_offset=exc.offset,
        ) from exc
    canonicalization_diagnostics = {
        "duplicate_header_field",
        "header_not_null_terminated",
        "invalid_weight",
        "negative_weight",
    }
    unique_entries = _first_managed_storage_entries(result.entries)
    return bool(
        result.unread_suffix
        or result.declared_weight != len(result.entries)
        or len(unique_entries) != len(result.entries)
        or canonicalization_diagnostics.intersection(result.diagnostics)
    )


__all__ = [
    "SCHDOC_IGNORED_RECORD_CODES",
    "SCHDOC_V5_HEADER",
    "SchDocContainerError",
    "_SchJsonLimits",
    "_SchDocWarehouse",
    "_header_value",
    "_parse_storage",
    "_parse_warehouse",
    "_record_code",
    "_record_owner_index",
    "_record_uses_additional_owner",
    "_require_schdoc_file_kind",
    "_root_stream",
    "_root_stream_path",
    "_snapshot_container",
    "_storage_weight_is_stale",
    "_validate_root_entry_names",
]
