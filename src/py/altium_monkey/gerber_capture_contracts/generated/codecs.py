"""Generated strict structural codecs for catalog-discovered Gerber capture A0 roots."""

from __future__ import annotations

import json
from typing import cast

import jsonschema_rs
import msgspec

from altium_monkey._contract_json_framing import load_json_object

from .models import WN_SCHEMA_ROOTS, FileIdentity, RequestedPlotSettings
from .schema_documents import WN_GENERATED_SCHEMA_JSON


class GeneratedSchemaDecodeError(Exception):
    """Generated JSON Schema rejected a structural payload."""

    def __init__(self, schema_id: str, message: str) -> None:
        self.schema_id = schema_id
        self.message = message
        super().__init__(schema_id, message)


class _CaptureLimits:
    max_input_bytes = 65536
    max_json_depth = 128
    max_json_items = 65536


def _check_capture_guards(value: object) -> None:
    """Catalog bool literals/uint64 bounds unsupported by pinned msgspec."""
    if isinstance(value, FileIdentity):
        if type(value.size_bytes) is not int or not 0 <= value.size_bytes <= 18446744073709551615:
            raise ValueError("FileIdentity.size_bytes requires uint64")
    if isinstance(value, RequestedPlotSettings):
        if type(value.mirror) is not bool or value.mirror is not False:
            raise ValueError("RequestedPlotSettings.mirror requires exact bool literal false")
    if isinstance(value, msgspec.Struct):
        for field in msgspec.structs.fields(type(value)):
            _check_capture_guards(getattr(value, field.name))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_capture_guards(item)


class GeneratedStructuralCodec:
    """Strict JSON, generated-schema, and msgspec codec composition."""

    def __init__(self) -> None:
        schemas_by_id = {
            schema_id: cast("dict[str, jsonschema_rs.JSONType]", json.loads(schema_text))
            for schema_id, schema_text in WN_GENERATED_SCHEMA_JSON.items()
        }
        expected_ids = set(WN_SCHEMA_ROOTS.values())
        if set(schemas_by_id) != expected_ids:
            raise ValueError("generated model/schema root inventory differs")
        registry = jsonschema_rs.Registry(list(schemas_by_id.items()))
        self._validators = {
            schema_id: jsonschema_rs.Draft202012Validator(schema, registry=registry)
            for schema_id, schema in schemas_by_id.items()
        }
        self._decoders = {
            schema_id: msgspec.json.Decoder(model)
            for model, schema_id in WN_SCHEMA_ROOTS.items()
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
        payload = load_json_object(raw, limits=_CaptureLimits())
        value = decoder.decode(raw)
        _check_capture_guards(value)
        errors = tuple(validator.iter_errors(payload))
        if errors:
            raise GeneratedSchemaDecodeError(schema_id, str(errors[0]))
        return value

    def encode(self, schema_id: str, value: object) -> bytes:
        """Validate and serialize one generated root without a property tree."""

        validator = self._validators.get(schema_id)
        if validator is None:
            raise KeyError(f"unknown generated schema identity {schema_id}")
        model = next(model for model, identity in WN_SCHEMA_ROOTS.items() if identity == schema_id)
        value = msgspec.convert(value, type=model, strict=True)
        _check_capture_guards(value)
        raw = msgspec.json.encode(value)
        payload = load_json_object(raw, limits=_CaptureLimits())
        checked = self._decoders[schema_id].decode(raw)
        _check_capture_guards(checked)
        errors = tuple(validator.iter_errors(payload))
        if errors:
            raise GeneratedSchemaDecodeError(schema_id, str(errors[0]))
        return raw

__all__ = ("GeneratedSchemaDecodeError", "GeneratedStructuralCodec")
