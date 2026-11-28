"""RFC 8785 encoding and transactional Paint IR writes."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import rfc8785

from altium_monkey.altium_schematic_contract import (
    SchematicContractError,
    SchematicContractLimits,
    preflight_mapping,
)

from ._errors import (
    SchPaintValidationError,
    translate_contract_error,
)


_MAX_CANONICAL_BYTES = 128 * 1_048_576
type _JsonValue = (
    None
    | bool
    | int
    | float
    | str
    | list["_JsonValue"]
    | tuple["_JsonValue", ...]
    | Mapping[str, "_JsonValue"]
)
_MAPPING_LIMITS = SchematicContractLimits(
    max_input_bytes=_MAX_CANONICAL_BYTES,
    max_output_bytes=_MAX_CANONICAL_BYTES,
    max_recursion_depth=64,
)


def canonical_bytes(value: Mapping[str, object]) -> bytes:
    """Validate and encode one detached JSON mapping as RFC 8785 bytes."""
    try:
        preflight_mapping(value, _MAPPING_LIMITS)
        encoded = rfc8785.dumps(cast(_JsonValue, value))
    except SchematicContractError as error:
        raise translate_contract_error(error) from error
    except rfc8785.CanonicalizationError as error:
        raise SchPaintValidationError(
            "validation", "canonicalization", detail=str(error)
        ) from error
    return encoded


def canonical_size(value: object) -> int:
    """Return exact RFC 8785 byte size, failing immediately above the A0 limit."""
    return _canonical_size(value, _MAX_CANONICAL_BYTES)


def _canonical_size(value: object, remaining: int) -> int:
    _check_size(0, remaining)
    if isinstance(value, str):
        return _string_size(value, remaining)
    if value is None:
        return 4
    if value is True:
        return 4
    if value is False:
        return 5
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return len(rfc8785.dumps(cast(_JsonValue, value)))
    if isinstance(value, Mapping):
        return _mapping_size(value, remaining)
    if isinstance(value, list | tuple):
        return _sequence_size(value, remaining)
    raise SchPaintValidationError(
        "validation", "canonicalization", detail="value is not JSON-compatible"
    )


def _mapping_size(value: Mapping[object, object], remaining: int) -> int:
    size = 2
    for index, (key, child) in enumerate(value.items()):
        if not isinstance(key, str):
            raise SchPaintValidationError(
                "validation", "canonicalization", detail="object key is not a string"
            )
        size += int(index > 0) + _string_size(key, remaining - size) + 1
        _check_size(size, remaining)
        size += _canonical_size(child, remaining - size)
        _check_size(size, remaining)
    return size


def _sequence_size(value: list[object] | tuple[object, ...], remaining: int) -> int:
    size = 2
    for index, child in enumerate(value):
        size += int(index > 0) + _canonical_size(child, remaining - size)
        _check_size(size, remaining)
    return size


def _string_size(value: str, remaining: int) -> int:
    size = 2
    short_escapes = {'"', "\\", "\b", "\t", "\n", "\f", "\r"}
    for character in value:
        ordinal = ord(character)
        if character in short_escapes:
            size += 2
        elif ordinal < 0x20:
            size += 6
        else:
            # codec: canonical JSON size in UTF-8 bytes
            size += len(character.encode("utf-8"))
        if size > remaining:
            _check_size(size, remaining)
    return size


def _check_size(size: int, remaining: int) -> None:
    """Size accounting only; Altium has no byte budget."""
    del size, remaining


def write_atomic(path: Path, data: bytes) -> None:
    """Atomically replace one file without creating its parent directory."""
    parent = path.parent
    if not parent.is_dir():
        raise FileNotFoundError(f"parent directory does not exist: {parent}")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


__all__ = ("canonical_bytes", "canonical_size", "write_atomic")
