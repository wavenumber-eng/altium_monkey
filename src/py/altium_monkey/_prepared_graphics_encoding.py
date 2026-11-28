"""Bounded bytes for one exact Paint IR product and its generated reports."""

from __future__ import annotations

import json
from typing import IO, cast

import msgspec
import rfc8785

from .altium_schematic_contract import (
    SchematicContractError,
    SchematicContractLimits,
    enforce_output_limit,
    preflight_mapping,
)
from .sch_compiled_design.generated import GeneratedStructuralCodec


_STREAMING_THRESHOLD = 128 * 1_048_576


class _BoundedSink:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        if len(self.data) + len(data) > self.limit:
            raise SchematicContractError(
                "output_too_large", "", "prepared graphics output byte limit exceeded"
            )
        self.data.extend(data)
        return len(data)


def paint_bytes(value: dict[str, object], limits: SchematicContractLimits) -> bytes:
    preflight_mapping(value, limits)
    sink = _BoundedSink(min(limits.max_output_bytes, _STREAMING_THRESHOLD))
    rfc8785.dump(value, cast(IO[bytes], sink))  # type: ignore[arg-type]
    raw = bytes(sink.data)
    if len(raw) > limits.max_input_bytes:
        raise SchematicContractError(
            "input_too_large", "", "JSON input byte limit exceeded"
        )
    return raw


def report_bytes(value: object, limits: SchematicContractLimits) -> bytes:
    built = msgspec.to_builtins(value)
    preflight_mapping(built, limits)
    if limits.max_output_bytes >= _STREAMING_THRESHOLD:
        raw = enforce_output_limit(msgspec.json.encode(built), limits)
    else:
        sink = _BoundedSink(limits.max_output_bytes)
        encoder = json.JSONEncoder(
            ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        for chunk in encoder.iterencode(built):
            sink.write(chunk.encode("utf-8"))
        raw = bytes(sink.data)
    if len(raw) > limits.max_input_bytes:
        raise SchematicContractError(
            "input_too_large", "", "JSON input byte limit exceeded"
        )
    return raw


def checked_report(
    value: object, schema: str, limits: SchematicContractLimits
) -> object:
    return GeneratedStructuralCodec().decode(schema, report_bytes(value, limits))
