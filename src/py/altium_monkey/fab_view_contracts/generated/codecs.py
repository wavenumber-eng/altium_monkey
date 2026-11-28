"""Generated strict structural codecs for catalog-discovered Fab view A0 roots."""

from __future__ import annotations

from altium_monkey._generated_codecs import GeneratedStrictJsonCodecBase

from .models import WN_SCHEMA_ROOTS
from .schema_documents import WN_GENERATED_SCHEMA_JSON


class GeneratedSchemaDecodeError(Exception):
    """Generated JSON Schema rejected a structural payload."""

    def __init__(self, schema_id: str, message: str) -> None:
        self.schema_id = schema_id
        self.message = message
        super().__init__(schema_id, message)


class GeneratedStructuralCodec(GeneratedStrictJsonCodecBase):
    """Strict JSON, generated-schema, and msgspec codec composition."""

    def __init__(self) -> None:
        super().__init__(
            WN_SCHEMA_ROOTS,
            WN_GENERATED_SCHEMA_JSON,
            GeneratedSchemaDecodeError,
            strict_json=True,
        )

    def decode(self, schema_id: str, raw: bytes) -> object:
        """Decode untrusted JSON through the complete strict structural boundary."""

        return super().decode(schema_id, raw)

    def encode(self, schema_id: str, value: object) -> bytes:
        """Validate and serialize one generated root without a property tree."""

        return super().encode(schema_id, value)


__all__ = ("GeneratedSchemaDecodeError", "GeneratedStructuralCodec")
