"""Generated schema-validated codecs for multi-board contract roots."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

import jsonschema_rs
import msgspec

from .models import WN_SCHEMA_ROOTS
from .schema_documents import WN_GENERATED_SCHEMA_JSON


class GeneratedSchemaDecodeError(Exception):
    """The generated schema or DTO rejected a contract payload."""


class GeneratedStructuralCodec:
    """Generated JSON Schema validation followed by strict msgspec decoding.

    The default roots are this package's; another generated package passes
    its own roots and schema documents."""

    def __init__(
        self,
        roots: Mapping[object, str] = WN_SCHEMA_ROOTS,
        schema_json: Mapping[str, str] = WN_GENERATED_SCHEMA_JSON,
    ) -> None:
        self._validators = {
            schema_id: jsonschema_rs.Draft202012Validator(
                cast("dict[str, jsonschema_rs.JSONType]", json.loads(text))
            )
            for schema_id, text in schema_json.items()
        }
        self._decoders = {
            schema_id: msgspec.json.Decoder(model) for model, schema_id in roots.items()
        }
        if set(self._validators) != set(self._decoders):
            raise ValueError("generated model/schema root inventory differs")

    @property
    def schema_ids(self) -> frozenset[str]:
        """Return the exact catalog-discovered root inventory."""

        return frozenset(self._decoders)

    def decode(self, schema_id: str, raw: bytes | str) -> object:
        """Validate one payload against its schema, then materialize it."""

        if schema_id not in self._decoders:
            raise KeyError(f"unknown generated schema identity {schema_id}")
        errors = tuple(self._validators[schema_id].iter_errors(json.loads(raw)))
        if errors:
            raise GeneratedSchemaDecodeError(str(errors[0]))
        try:
            return self._decoders[schema_id].decode(raw)
        except msgspec.ValidationError as error:
            raise GeneratedSchemaDecodeError(str(error)) from error

    @staticmethod
    def encode(value: object) -> bytes:
        """Serialize one generated DTO."""

        return msgspec.json.encode(value)


__all__ = ("GeneratedSchemaDecodeError", "GeneratedStructuralCodec")
