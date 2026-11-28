"""Versioned PcbDoc and PcbLib logical-container interoperability."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path

import msgspec

from ..altium_ole import AltiumOleFile, AltiumOleWriter
from .framing import load_json_object
from .generated import (
    GeneratedSchemaDecodeError,
    GeneratedStructuralCodec,
    OleInventoryA0,
    OleStreamA0,
    PcbDocStructuralA0,
    PcbDocStructuralDocumentA0,
    PcbLibStructuralA0,
    PcbLibStructuralDocumentA0,
)

PCBDOC_STRUCTURAL_SCHEMA = "altium_monkey.pcbdoc.structural.a0"
PCBLIB_STRUCTURAL_SCHEMA = "altium_monkey.pcblib.structural.a0"

_CODEC = GeneratedStructuralCodec()
_JSON_SOURCE = bytes | str | Path | Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PcbStructuralContractLimits:
    """Required host-policy budgets; none are Altium format ceilings."""

    max_input_bytes: int
    max_output_bytes: int
    max_json_depth: int
    max_json_items: int
    max_entries: int
    max_stream_bytes: int
    max_total_stream_bytes: int

    def __post_init__(self) -> None:
        for contract_field in fields(self):
            value = getattr(self, contract_field.name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{contract_field.name} must be a nonnegative integer")


def encode_pcbdoc_structural_json(
    source: bytes | Path, *, limits: PcbStructuralContractLimits
) -> bytes:
    """
    Encode a PcbDoc as canonical tagged structural JSON.

    Encoding reads the whole file as the PcbDoc reader does; ``limits``
    applies only to decoding JSON (no Altium evidence for a reader size or
    count limit, issue 134).
    """
    data = _read_container_source(source)
    _validate_pcbdoc(data)
    document = _document_from_ole(data, kind="pcbdoc")
    assert isinstance(document, PcbDocStructuralDocumentA0)
    root = PcbDocStructuralA0(schema=PCBDOC_STRUCTURAL_SCHEMA, document=document)
    return _CODEC.encode(root)


def encode_pcblib_structural_json(
    source: bytes | Path, *, limits: PcbStructuralContractLimits
) -> bytes:
    """
    Encode a PcbLib as canonical tagged structural JSON.

    Encoding reads the whole file as the PcbLib reader does; ``limits``
    applies only to decoding JSON (no Altium evidence for a reader size or
    count limit, issue 134).
    """
    data = _read_container_source(source)
    _validate_pcblib(data)
    document = _document_from_ole(data, kind="pcblib")
    assert isinstance(document, PcbLibStructuralDocumentA0)
    root = PcbLibStructuralA0(schema=PCBLIB_STRUCTURAL_SCHEMA, document=document)
    return _CODEC.encode(root)


def decode_pcbdoc_structural_json(
    source: _JSON_SOURCE, *, limits: PcbStructuralContractLimits
) -> bytes:
    """Decode tagged or legacy PcbDoc structural JSON to validated OLE bytes."""
    document = _decode_document(
        source,
        schema=PCBDOC_STRUCTURAL_SCHEMA,
        document_type=PcbDocStructuralDocumentA0,
        limits=limits,
    )
    data = _ole_bytes(document.ole, limits)
    _validate_pcbdoc(data)
    return data


def decode_pcblib_structural_json(
    source: _JSON_SOURCE, *, limits: PcbStructuralContractLimits
) -> bytes:
    """Decode tagged or legacy PcbLib structural JSON to validated OLE bytes."""
    document = _decode_document(
        source,
        schema=PCBLIB_STRUCTURAL_SCHEMA,
        document_type=PcbLibStructuralDocumentA0,
        limits=limits,
    )
    data = _ole_bytes(document.ole, limits)
    _validate_pcblib(data)
    return data


def validate_pcbdoc_structural_json(
    source: _JSON_SOURCE, *, limits: PcbStructuralContractLimits
) -> None:
    """Validate tagged or legacy PcbDoc structural JSON."""
    decode_pcbdoc_structural_json(source, limits=limits)


def validate_pcblib_structural_json(
    source: _JSON_SOURCE, *, limits: PcbStructuralContractLimits
) -> None:
    """Validate tagged or legacy PcbLib structural JSON."""
    decode_pcblib_structural_json(source, limits=limits)


def _read_container_source(source: bytes | Path) -> bytes:
    return source if isinstance(source, bytes) else source.read_bytes()


def _document_from_ole(
    data: bytes,
    *,
    kind: str,
) -> PcbDocStructuralDocumentA0 | PcbLibStructuralDocumentA0:
    with AltiumOleFile(data) as ole:
        root = ole.root
        if root is None:
            raise ValueError("OLE container has no reachable root storage")
        storages = sorted(
            ("/".join(path) for path in ole.listdir(streams=False, storages=True)),
            key=_utf8_sort_key,
        )
        stream_paths = sorted(
            ("/".join(path) for path in ole.listdir(streams=True, storages=False)),
            key=_utf8_sort_key,
        )
        _validate_ordered_paths(storages, "storage")
        _validate_ordered_paths(stream_paths, "stream")
        # Sibling names equal under upper case (Arcs6/Data and Arcs6/DATA) open
        # in Altium (probe runs 20260928T190001-reader-probes-pcbdoc-c and
        # 20260928T184700-reader-probes-pcblib; issue 134 audit PY_PCBLIB-048),
        # so encoding a file records them; decoding JSON still refuses them.
        streams = _encode_streams(ole, stream_paths)
        inventory = OleInventoryA0(
            # codec: base64 text is ASCII
            root_clsid_base64=base64.b64encode(root.clsid).decode("ascii"),
            storages=storages,
            streams=streams,
        )
    if kind == "pcbdoc":
        return PcbDocStructuralDocumentA0(kind="pcbdoc", ole=inventory)
    return PcbLibStructuralDocumentA0(kind="pcblib", ole=inventory)


def _encode_streams(ole: AltiumOleFile, paths: list[str]) -> list[OleStreamA0]:
    result: list[OleStreamA0] = []
    for path in paths:
        payload = ole.openstream(path)
        result.append(
            OleStreamA0(
                path=path,
                # codec: base64 text is ASCII
                data_base64=base64.b64encode(payload).decode("ascii"),
            )
        )
    return result


def _decode_document(
    source: _JSON_SOURCE,
    *,
    schema: str,
    document_type: type[PcbDocStructuralDocumentA0] | type[PcbLibStructuralDocumentA0],
    limits: PcbStructuralContractLimits,
) -> PcbDocStructuralDocumentA0 | PcbLibStructuralDocumentA0:
    value = load_json_object(source, limits=limits)
    try:
        if set(value) == {"schema", "document"}:
            root = _CODEC.convert(schema, value)
            return root.document  # type: ignore[union-attr]
        return msgspec.convert(value, type=document_type, strict=True)
    except (GeneratedSchemaDecodeError, msgspec.ValidationError) as error:
        raise ValueError("JSON does not match the PCB structural contract") from error


def _ole_bytes(inventory: OleInventoryA0, limits: PcbStructuralContractLimits) -> bytes:
    root_clsid = _decode_base64(inventory.root_clsid_base64, "root_clsid_base64")
    if len(root_clsid) != 16:
        raise ValueError("root_clsid_base64 must decode to exactly 16 bytes")
    _validate_ordered_paths(inventory.storages, "storage")
    stream_paths = [stream.path for stream in inventory.streams]
    _validate_ordered_paths(stream_paths, "stream")
    _check_entry_count(len(inventory.storages), len(stream_paths), limits)
    _check_json_item_count(len(inventory.storages), len(stream_paths), limits)
    _validate_path_collisions(inventory.storages, stream_paths)
    writer = AltiumOleWriter(clsid=root_clsid)
    for path in inventory.storages:
        writer.addEntry(path, storage=True)
    total = 0
    for stream in inventory.streams:
        payload = _decode_base64(stream.data_base64, stream.path)
        if len(payload) > limits.max_stream_bytes:
            raise ValueError(f"stream exceeds caller byte limit: {stream.path}")
        total = _checked_total(total, len(payload), limits.max_total_stream_bytes)
        writer.add_stream(stream.path, payload)
    data = writer._to_bytes()
    if len(data) > limits.max_output_bytes:
        raise ValueError("OLE output exceeds the caller byte limit")
    _assert_inventory_matches(data, inventory)
    return data


def _validate_ordered_paths(paths: list[str], label: str) -> None:
    if paths != sorted(paths, key=_utf8_sort_key):
        raise ValueError(f"{label} paths are not in canonical UTF-8 byte order")
    if len(paths) != len(set(paths)):
        raise ValueError(f"duplicate {label} path")


def _validate_path_collisions(storages: list[str], streams: list[str]) -> None:
    sibling_keys: set[tuple[str, int, str]] = set()
    for path in [*storages, *streams]:
        parent, _, name = path.rpartition("/")
        key = (parent, len(name), name.upper())
        if key in sibling_keys:
            raise ValueError("OLE sibling paths collide under the CFB ordering key")
        sibling_keys.add(key)


def _decode_base64(value: str, field: str) -> bytes:
    try:
        payload = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"invalid canonical base64 at {field}") from error
    # codec: base64 text is ASCII
    if base64.b64encode(payload).decode("ascii") != value:
        raise ValueError(f"noncanonical base64 at {field}")
    return payload


def _check_entry_count(
    storage_count: int, stream_count: int, limits: PcbStructuralContractLimits
) -> None:
    total = storage_count + stream_count
    if total > limits.max_entries:
        raise ValueError("OLE inventory exceeds the caller entry limit")


def _check_json_item_count(
    storage_count: int, stream_count: int, limits: PcbStructuralContractLimits
) -> None:
    count = 8 + storage_count + 3 * stream_count
    if count > limits.max_json_items:
        raise ValueError("JSON exceeds the caller item limit")


def _checked_total(current: int, size: int, maximum: int) -> int:
    total = current + size
    if total > maximum:
        raise ValueError("stream payloads exceed the caller aggregate byte limit")
    return total


def _assert_inventory_matches(data: bytes, expected: OleInventoryA0) -> None:
    with AltiumOleFile(data) as ole:
        root = ole.root
        if root is None or root.clsid != _decode_base64(
            expected.root_clsid_base64, "root_clsid_base64"
        ):
            raise ValueError("rebuilt OLE root CLSID did not round-trip")
        storages = sorted(
            ("/".join(path) for path in ole.listdir(streams=False, storages=True)),
            key=_utf8_sort_key,
        )
        streams = sorted(
            ("/".join(path) for path in ole.listdir(streams=True, storages=False)),
            key=_utf8_sort_key,
        )
        if storages != expected.storages or streams != [
            row.path for row in expected.streams
        ]:
            raise ValueError("rebuilt OLE inventory did not round-trip")
        for stream in expected.streams:
            if ole.openstream(stream.path) != _decode_base64(
                stream.data_base64, stream.path
            ):
                raise ValueError("rebuilt OLE stream bytes did not round-trip")


def _validate_pcbdoc(data: bytes) -> None:
    """
    Read ``data`` as the PcbDoc reader does.

    Altium opens a PcbDoc without Board6 (default board settings), a counted
    section whose Header and Data do not pair up, and a Header that is not
    4 bytes (probe runs 20260928T215740-reader-probes-pcbdoc-rerun and
    20260928T190000-reader-probes-pcbdoc-b; issue 134 audit PY_PCBLIB-040..042),
    so the contract refuses only what the reader refuses.
    """
    from ..altium_pcbdoc import AltiumPcbDoc

    AltiumPcbDoc.from_bytes(data)


def _validate_pcblib(data: bytes) -> None:
    """
    Read ``data`` as the PcbLib reader does.

    Altium opens a PcbLib without Library/Data, with a damaged catalog, model
    list, or SectionKeys, and loads every footprint (probe run
    20260928T184700-reader-probes-pcblib; issue 134 audit PY_PCBLIB-043..047).
    """
    from ..altium_pcblib import AltiumPcbLib

    AltiumPcbLib.from_bytes(data)


def _utf8_sort_key(value: str) -> bytes:
    # codec: UTF-8 byte sort key, not file text
    return value.encode("utf-8")


__all__ = [
    "PCBDOC_STRUCTURAL_SCHEMA",
    "PCBLIB_STRUCTURAL_SCHEMA",
    "PcbStructuralContractLimits",
    "decode_pcbdoc_structural_json",
    "decode_pcblib_structural_json",
    "encode_pcbdoc_structural_json",
    "encode_pcblib_structural_json",
    "validate_pcbdoc_structural_json",
    "validate_pcblib_structural_json",
]
