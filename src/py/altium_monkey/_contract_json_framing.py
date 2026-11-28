"""Strict bounded JSON framing shared by internal contract transports."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast


class JsonFramingLimits(Protocol):
    """Caller-owned transport budgets used before DTO conversion."""

    @property
    def max_input_bytes(self) -> int: ...

    @property
    def max_json_depth(self) -> int: ...

    @property
    def max_json_items(self) -> int: ...


@dataclass(frozen=True, slots=True)
class _ObjectPairs:
    pairs: tuple[tuple[str, object], ...]


@dataclass(slots=True)
class _JsonBudgetScanner:
    raw: bytes
    limits: JsonFramingLimits
    depth: int = 0
    items: int = 0
    in_string: bool = False
    escaped: bool = False
    in_scalar: bool = False

    def scan(self) -> None:
        for index, byte in enumerate(self.raw):
            self._scan_byte(index, byte)

    def _scan_byte(self, index: int, byte: int) -> None:
        if self.in_string:
            self._scan_string_byte(index, byte)
            return
        if self.in_scalar and byte not in b" \t\r\n,]}":
            return
        self.in_scalar = False
        if byte == ord('"'):
            self.in_string = True
        elif byte in b"[{":
            self._open_container()
        elif byte in b"]}":
            self.depth = max(0, self.depth - 1)
        elif byte in b"-0123456789tfn":
            self.in_scalar = True
            self._add_item()

    def _scan_string_byte(self, index: int, byte: int) -> None:
        if self.escaped:
            self.escaped = False
        elif byte == ord("\\"):
            self.escaped = True
        elif byte == ord('"'):
            self.in_string = False
            if _next_non_whitespace(self.raw, index + 1) != ord(":"):
                self._add_item()

    def _open_container(self) -> None:
        self.depth += 1
        if self.depth > self.limits.max_json_depth + 1:
            raise ValueError("JSON input exceeds the caller depth limit")
        self._add_item()

    def _add_item(self) -> None:
        self.items += 1
        if self.items > self.limits.max_json_items:
            raise ValueError("JSON input exceeds the caller item limit")


def load_json_object(
    source: bytes | str | Path | Mapping[str, object],
    *,
    limits: JsonFramingLimits,
) -> dict[str, object]:
    """Load one strict JSON object under caller-provided transport budgets."""
    if isinstance(source, Mapping):
        if type(source) is not dict:
            raise ValueError("JSON mapping input must be a plain dict")
        raw = _encode_mapping(source, limits.max_input_bytes)
    else:
        raw = _read_source(source, limits.max_input_bytes)
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("JSON input must not contain a UTF-8 BOM")
    try:
        # codec: JSON text is UTF-8
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("JSON input is not valid strict UTF-8 JSON") from error
    _preflight_json_budgets(raw, limits)
    try:
        value = json.loads(
            text,
            object_pairs_hook=lambda pairs: _ObjectPairs(tuple(pairs)),
            parse_constant=_reject_non_json_number,
        )
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError("JSON input is not valid strict UTF-8 JSON") from error
    materialized = _materialize(value, limits=limits, path="", depth=0, count=[0])
    if not isinstance(materialized, dict):
        raise ValueError("JSON root must be an object")
    return cast(dict[str, object], materialized)


def _preflight_json_budgets(raw: bytes, limits: JsonFramingLimits) -> None:
    """Bound JSON nesting and value count before the parser allocates its tree."""
    _JsonBudgetScanner(raw, limits).scan()


def _next_non_whitespace(raw: bytes, start: int) -> int | None:
    for byte in raw[start:]:
        if byte not in b" \t\r\n":
            return byte
    return None


def _read_source(source: bytes | str | Path, limit: int) -> bytes:
    if isinstance(source, bytes):
        raw = source
    elif isinstance(source, Path):
        with source.open("rb") as handle:
            raw = handle.read(limit + 1)
    elif isinstance(source, str):
        # codec: JSON text is UTF-8
        raw = source.encode("utf-8")
    else:
        raise TypeError("JSON source must be bytes, text, path, or a plain dict")
    if len(raw) > limit:
        raise ValueError("JSON input exceeds the caller byte limit")
    return raw


def _encode_mapping(source: Mapping[str, object], limit: int) -> bytes:
    try:
        # codec: JSON text is UTF-8
        raw = json.dumps(
            source,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as error:
        raise ValueError("mapping is not strict JSON data") from error
    if len(raw) > limit:
        raise ValueError("JSON input exceeds the caller byte limit")
    return raw


def _materialize(
    value: object,
    *,
    limits: JsonFramingLimits,
    path: str,
    depth: int,
    count: list[int],
) -> object:
    count[0] += 1
    if count[0] > limits.max_json_items:
        raise ValueError("JSON input exceeds the caller item limit")
    if isinstance(value, _ObjectPairs):
        return _materialize_object(
            value, limits=limits, path=path, depth=depth, count=count
        )
    if isinstance(value, list):
        _check_depth(depth, limits)
        return [
            _materialize(
                child,
                limits=limits,
                path=f"{path}/{index}",
                depth=depth + 1,
                count=count,
            )
            for index, child in enumerate(value)
        ]
    if isinstance(value, str | bool | int) or value is None:
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError(f"invalid JSON value at {path or '/'}")


def _materialize_object(
    value: _ObjectPairs,
    *,
    limits: JsonFramingLimits,
    path: str,
    depth: int,
    count: list[int],
) -> dict[str, object]:
    _check_depth(depth, limits)
    result: dict[str, object] = {}
    folded: dict[str, str] = {}
    for key, child in value.pairs:
        normalized = key.casefold()
        if key in result or normalized in folded:
            raise ValueError(f"duplicate JSON object key at {path or '/'}: {key!r}")
        folded[normalized] = key
        result[key] = _materialize(
            child,
            limits=limits,
            path=f"{path}/{key}",
            depth=depth + 1,
            count=count,
        )
    return result


def _check_depth(depth: int, limits: JsonFramingLimits) -> None:
    if depth > limits.max_json_depth:
        raise ValueError("JSON input exceeds the caller depth limit")


def _reject_non_json_number(_token: str) -> object:
    raise ValueError("non-finite numbers are not valid JSON")


__all__ = ["JsonFramingLimits", "load_json_object"]
