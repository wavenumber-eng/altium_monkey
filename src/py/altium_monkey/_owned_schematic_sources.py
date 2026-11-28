"""Exact retained SchDoc registrations for file-owned source export."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from types import MappingProxyType

from ._compiler_source import _CompilerDocumentSource
from .altium_compiled_design_model import AltiumCompiledDesign
from .altium_schdoc import AltiumSchDoc
from .altium_sch_interop_contract import SCHDOC_INTEROP_SCHEMA
from .altium_schematic_contract import (
    SchematicContractError,
    SchematicContractLimits,
    enforce_output_limit,
    preflight_json_bytes,
    preflight_mapping,
    resolve_limits,
)


@dataclass(frozen=True, slots=True)
class _RetainedSchematicSources:
    sources: tuple[_CompilerDocumentSource, ...]
    paths: Mapping[str, str]
    documents: Mapping[str, tuple[AltiumSchDoc, ...]]


def capture_schematic_sources(
    compiled: AltiumCompiledDesign,
    sources: Sequence[_CompilerDocumentSource],
    paths: Mapping[str, str],
) -> _RetainedSchematicSources:
    """Retain raw documents by registration, independently of physical page reuse."""
    documents: dict[str, list[AltiumSchDoc]] = defaultdict(list)
    registrations: set[tuple[str, int]] = set()
    for logical in compiled.logical_documents:
        path = paths[logical.id]
        registration = path, logical.ordinal
        if registration not in registrations:
            registrations.add(registration)
            documents[path].append(sources[logical.ordinal]._document)
    return _RetainedSchematicSources(
        tuple(sources),
        MappingProxyType(dict(paths)),
        MappingProxyType({path: tuple(rows) for path, rows in documents.items()}),
    )


def schematic_source_json(
    sources: _RetainedSchematicSources,
    document_path: str,
    *,
    limits: SchematicContractLimits | None = None,
) -> bytes:
    """Export one retained raw document without interpreting its path as filesystem IO."""
    active = resolve_limits(limits)
    document = _retained_schematic_document(sources, document_path, active)
    value = document.to_tagged_json()
    _check_envelope(value)
    preflight_mapping(value, active)
    raw = _encode_bounded(value, active)
    _, emitted = preflight_json_bytes(raw, active)
    if emitted.schema != SCHDOC_INTEROP_SCHEMA:
        raise ValueError("schematic source converter emitted an unexpected contract")
    return raw


def _retained_schematic_document(
    sources: _RetainedSchematicSources,
    document_path: str,
    active: SchematicContractLimits,
) -> AltiumSchDoc:
    if not isinstance(document_path, str):
        raise TypeError("schematic source document selector must be an exact string")
    if len(document_path.encode("utf-8")) > active.max_string_bytes:
        raise SchematicContractError(
            "string_limit",
            "/document_path",
            "schematic source selector byte limit exceeded",
        )
    candidates = sources.documents.get(document_path, ())
    if not candidates:
        candidates = _same_file_documents(sources, document_path)
    if not candidates:
        raise ValueError("unknown retained schematic source document path")
    if len(candidates) != 1:
        raise ValueError("ambiguous retained schematic source document registration")
    return candidates[0]


def _same_file_documents(
    sources: _RetainedSchematicSources, document_path: str
) -> tuple[AltiumSchDoc, ...]:
    """The retained document that is the same file as ``document_path``.

    A caller may spell the path differently (an 8.3 short name, a junction,
    ``.`` or ``..`` segments, other letter case on Windows); Altium opens a
    document by its file, not by the text of its path.
    """
    from ._compiled_identity import _file_identity_key

    wanted = _file_identity_key(document_path)
    matches = [
        rows
        for path, rows in sources.documents.items()
        if _file_identity_key(path) == wanted
    ]
    if len(matches) > 1:
        raise ValueError("ambiguous retained schematic source document registration")
    return matches[0] if matches else ()


def _check_envelope(value: dict[str, object]) -> None:
    if set(value) != {"schema", "document"} or value["schema"] != SCHDOC_INTEROP_SCHEMA:
        raise ValueError(
            "schematic source converter returned an unexpected tagged envelope"
        )
    document = value["document"]
    if not isinstance(document, dict) or set(document) != {"Header", "Objects"}:
        raise ValueError(
            "schematic source converter returned an unexpected document shape"
        )
    if not isinstance(document["Header"], dict) or not isinstance(
        document["Objects"], list
    ):
        raise ValueError(
            "schematic source converter returned invalid Header or Objects"
        )
    if any(not isinstance(row, dict) for row in document["Objects"]):
        raise ValueError(
            "schematic source converter returned a non-object source record"
        )


def _encode_bounded(value: dict[str, object], limits: SchematicContractLimits) -> bytes:
    # The source converter owns its materialized record tree. Only serialization
    # is bounded here; do not claim bounded converter allocation.
    encoder = json.JSONEncoder(
        ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    result = bytearray()
    for text in encoder.iterencode(value):
        chunk = text.encode("utf-8")
        if len(result) + len(chunk) > limits.max_output_bytes:
            raise SchematicContractError(
                "output_too_large", "", "JSON output byte limit exceeded"
            )
        result.extend(chunk)
    return enforce_output_limit(bytes(result), limits)
