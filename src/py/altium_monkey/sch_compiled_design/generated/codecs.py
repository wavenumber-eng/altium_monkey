"""Generated structural codecs for schematic compiled-design roots."""

from __future__ import annotations

from altium_monkey._generated_codecs import GeneratedDtoCodecBase

from .models import WN_SCHEMA_ROOTS


class GeneratedSchemaDecodeError(Exception):
    """A generated schematic DTO rejected a structural payload."""


class GeneratedStructuralCodec(GeneratedDtoCodecBase):
    """Generated DTO conversion after handwritten bounded framing."""

    def __init__(self) -> None:
        super().__init__(WN_SCHEMA_ROOTS, GeneratedSchemaDecodeError)

    def decode(self, schema_id: str, raw: bytes | str) -> object:
        """Materialize one already-preflighted current root."""

        return super().decode(schema_id, raw)

    def convert(self, schema_id: str, value: object) -> object:
        """Convert one already-materialized mapping into its root DTO."""

        return super().convert(schema_id, value)


__all__ = ("GeneratedSchemaDecodeError", "GeneratedStructuralCodec")
