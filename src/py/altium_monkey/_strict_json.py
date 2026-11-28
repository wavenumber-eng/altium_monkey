"""Shared strict JSON framing for generated contract codecs."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass


@dataclass(eq=False)
class StrictJsonDiagnostic(Exception):
    """Language-neutral strict JSON rejection."""

    code: str
    path: str


@dataclass(frozen=True)
class _ObjectPairs:
    pairs: tuple[tuple[str, object], ...]


def preflight_strict_json(
    raw: bytes,
    *,
    code_prefix: str = "GEOM_JSON",
    minimum_integer: int | None = None,
    maximum_integer: int | None = None,
) -> None:
    """Reject duplicate members, invalid strings/numbers, and out-of-range integers."""

    try:
        parsed = json.loads(
            raw,
            object_pairs_hook=lambda pairs: _ObjectPairs(tuple(pairs)),
            parse_constant=lambda _token: _raise(code_prefix, "NUMBER_NOT_JSON", "$"),
        )
    except UnicodeDecodeError as error:
        raise StrictJsonDiagnostic(f"{code_prefix}_STRING_NOT_IJSON", "$") from error
    _materialize(parsed, "$", code_prefix, minimum_integer, maximum_integer)


def _materialize(
    value: object,
    path: str,
    code_prefix: str,
    minimum_integer: int | None,
    maximum_integer: int | None,
) -> object:
    if isinstance(value, _ObjectPairs):
        return _materialize_object(
            value, path, code_prefix, minimum_integer, maximum_integer
        )
    if isinstance(value, list):
        return [
            _materialize(
                item, f"{path}.{index}", code_prefix, minimum_integer, maximum_integer
            )
            for index, item in enumerate(value)
        ]
    _validate_scalar(value, path, code_prefix, minimum_integer, maximum_integer)
    return value


def _materialize_object(
    value: _ObjectPairs,
    path: str,
    code_prefix: str,
    minimum_integer: int | None,
    maximum_integer: int | None,
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, item in value.pairs:
        if _contains_surrogate(key):
            raise StrictJsonDiagnostic(f"{code_prefix}_STRING_NOT_IJSON", path)
        child_path = f"{path}.{key}"
        if key in result:
            raise StrictJsonDiagnostic(f"{code_prefix}_DUPLICATE_KEY", child_path)
        result[key] = _materialize(
            item,
            child_path,
            code_prefix,
            minimum_integer,
            maximum_integer,
        )
    return result


def _validate_scalar(
    value: object,
    path: str,
    code_prefix: str,
    minimum_integer: int | None,
    maximum_integer: int | None,
) -> None:
    _validate_string(value, path, code_prefix)
    _validate_integer(value, path, code_prefix, minimum_integer, maximum_integer)
    _validate_float(value, path, code_prefix)


def _validate_string(value: object, path: str, code_prefix: str) -> None:
    if isinstance(value, str) and _contains_surrogate(value):
        raise StrictJsonDiagnostic(f"{code_prefix}_STRING_NOT_IJSON", path)


def _validate_integer(
    value: object,
    path: str,
    code_prefix: str,
    minimum_integer: int | None,
    maximum_integer: int | None,
) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        return
    if minimum_integer is not None and value < minimum_integer:
        raise StrictJsonDiagnostic(f"{code_prefix}_NUMBER_NOT_IJSON", path)
    if maximum_integer is not None and value > maximum_integer:
        raise StrictJsonDiagnostic(f"{code_prefix}_NUMBER_NOT_IJSON", path)


def _validate_float(value: object, path: str, code_prefix: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise StrictJsonDiagnostic(f"{code_prefix}_NUMBER_NOT_IJSON", path)


def _contains_surrogate(value: str) -> bool:
    return any(0xD800 <= ord(character) <= 0xDFFF for character in value)


def _raise(code_prefix: str, suffix: str, path: str) -> object:
    raise StrictJsonDiagnostic(f"{code_prefix}_{suffix}", path)


__all__ = ("StrictJsonDiagnostic", "preflight_strict_json")
