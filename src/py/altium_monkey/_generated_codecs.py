"""Shared runtime base classes for generated contract codecs and carriers."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from typing import Self, cast

import jsonschema_rs
import msgspec
from msgspec import UnsetType

from ._strict_json import preflight_strict_json


@cache
def cached_structural_codec[T](codec_cls: type[T]) -> T:
    """Return a process-cached instance of a generated structural codec class."""
    return codec_cls()


def unset_to_none(value: str | UnsetType) -> str | None:
    """Convert an UNSET sentinel to None for optional string fields."""
    return None if isinstance(value, UnsetType) else value


class GeneratedStrictJsonCodecBase:
    """Strict JSON, generated-schema, and msgspec codec base class."""

    def __init__(
        self,
        schema_roots: Mapping[type[object], str],
        schema_json: Mapping[str, str],
        error_cls: type[Exception],
        *,
        strict_json: bool = True,
    ) -> None:
        self._error_cls = error_cls
        self._strict_json = strict_json
        schemas_by_id = {
            schema_id: cast(
                "dict[str, jsonschema_rs.JSONType]", json.loads(schema_text)
            )
            for schema_id, schema_text in schema_json.items()
        }
        expected_ids = set(schema_roots.values())
        if set(schemas_by_id) != expected_ids:
            raise ValueError("generated model/schema root inventory differs")
        registry = jsonschema_rs.Registry(list(schemas_by_id.items()))
        self._validators = {
            schema_id: jsonschema_rs.Draft202012Validator(schema, registry=registry)
            for schema_id, schema in schemas_by_id.items()
        }
        self._decoders = {
            schema_id: msgspec.json.Decoder(model)
            for model, schema_id in schema_roots.items()
        }

    @property
    def schema_ids(self) -> frozenset[str]:
        """Return the exact catalog-discovered codec root inventory."""

        return frozenset(self._decoders)

    def decode(self, schema_id: str, raw: bytes) -> object:
        """Decode untrusted JSON through the complete strict structural boundary."""

        decoder = self._decoders.get(schema_id)
        validator = self._validators.get(schema_id)
        if decoder is None or validator is None:
            raise KeyError(f"unknown generated schema identity {schema_id}")
        if self._strict_json:
            preflight_strict_json(raw)
        payload = json.loads(raw)
        errors = tuple(validator.iter_errors(payload))
        if errors:
            raise self._error_cls(schema_id, str(errors[0]))
        return decoder.decode(raw)

    def encode(self, schema_id: str, value: object) -> bytes:
        """Validate and serialize one generated root without a property tree."""

        validator = self._validators.get(schema_id)
        if validator is None:
            raise KeyError(f"unknown generated schema identity {schema_id}")
        raw = msgspec.json.encode(value)
        if self._strict_json:
            preflight_strict_json(raw)
        errors = tuple(validator.iter_errors(json.loads(raw)))
        if errors:
            raise self._error_cls(schema_id, str(errors[0]))
        return raw


class GeneratedDtoCodecBase:
    """Generated DTO conversion base class after bounded framing."""

    def __init__(
        self,
        schema_roots: Mapping[type[object], str],
        error_cls: type[Exception],
    ) -> None:
        self._error_cls = error_cls
        self._decoders = {
            schema_id: msgspec.json.Decoder(model)
            for model, schema_id in schema_roots.items()
        }
        self._models = {
            schema_id: model for model, schema_id in schema_roots.items()
        }

    @property
    def schema_ids(self) -> frozenset[str]:
        """Return the exact catalog-discovered root inventory."""

        return frozenset(self._decoders)

    def decode(self, schema_id: str, raw: bytes | str) -> object:
        """Materialize one already-preflighted current root."""

        decoder = self._decoders.get(schema_id)
        if decoder is None:
            raise KeyError(f"unknown generated schema identity {schema_id}")
        try:
            return decoder.decode(raw)
        except msgspec.ValidationError as error:
            raise self._error_cls(str(error)) from error

    def convert(self, schema_id: str, value: object) -> object:
        """Convert one already-materialized mapping into its root DTO."""

        model = self._models.get(schema_id)
        if model is None:
            raise KeyError(f"unknown generated schema identity {schema_id}")
        try:
            return msgspec.convert(value, type=model, strict=True)
        except msgspec.ValidationError as error:
            raise self._error_cls(str(error)) from error

    @staticmethod
    def encode(value: object) -> bytes:
        """Serialize one canonicalized generated DTO."""

        return msgspec.json.encode(value)


class GeneratedJsonModelBase:
    """Shared JSON convenience surface for generated composed values."""

    def to_json(self) -> dict[str, object]:
        """Return structurally checked canonical JSON-compatible builtins."""

        raw = msgspec.json.encode(self)
        # A second typed decode is intentional: msgspec validates constraints
        # at decode boundaries, while direct Python construction is ergonomic.
        checked = msgspec.json.decode(raw, type=type(self))
        return cast(
            "dict[str, object]", msgspec.json.decode(msgspec.json.encode(checked))
        )

    @classmethod
    def from_json(cls, data: object) -> Self:
        """Decode canonical builtins into the requested generated carrier."""

        if isinstance(data, cls):
            return data
        return msgspec.json.decode(msgspec.json.encode(data), type=cls)


__all__ = (
    "GeneratedDtoCodecBase",
    "GeneratedJsonModelBase",
    "GeneratedStrictJsonCodecBase",
)
