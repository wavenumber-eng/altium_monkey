"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import Meta, Struct

type CanonicalBase64 = Annotated[
    str,
    Meta(
        description="Canonical RFC 4648 base64 with required padding and no whitespace.",
        pattern="^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$",
    ),
]

type OlePath = Annotated[
    str,
    Meta(
        description="Exact slash-joined path of one reachable OLE storage or stream.",
        min_length=1,
    ),
]


class OleInventoryA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Lossless logical OLE inventory shared by PcbDoc and PcbLib."""

    root_clsid_base64: Annotated[
        CanonicalBase64,
        Meta(description="Exact 16 root CLSID bytes in on-disk byte order."),
    ]
    storages: list[OlePath]
    streams: list[OleStreamA0]


class OleStreamA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One reachable OLE stream and its exact payload bytes."""

    path: OlePath
    data_base64: CanonicalBase64


class PcbDocStructuralA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Tagged PcbDoc structural interoperability envelope."""

    __wn_schema_id__: ClassVar[str] = "altium_monkey.pcbdoc.structural.a0"
    schema: Literal["altium_monkey.pcbdoc.structural.a0"]
    document: PcbDocStructuralDocumentA0


class PcbDocStructuralDocumentA0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Untagged PcbDoc document accepted only as legacy ingress."""

    kind: Literal["pcbdoc"]
    ole: OleInventoryA0


class PcbLibStructuralA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Tagged PcbLib structural interoperability envelope."""

    __wn_schema_id__: ClassVar[str] = "altium_monkey.pcblib.structural.a0"
    schema: Literal["altium_monkey.pcblib.structural.a0"]
    document: PcbLibStructuralDocumentA0


class PcbLibStructuralDocumentA0(
    Struct, forbid_unknown_fields=True, frozen=True, kw_only=True
):
    """Untagged PcbLib document accepted only as legacy ingress."""

    kind: Literal["pcblib"]
    ole: OleInventoryA0


WN_MODEL_OPS: dict[str, tuple[object, ...]] = {}

WN_SCHEMA_ROOTS: dict[object, str] = {
    PcbDocStructuralA0: "altium_monkey.pcbdoc.structural.a0",
    PcbLibStructuralA0: "altium_monkey.pcblib.structural.a0",
}

__all__ = (
    "CanonicalBase64",
    "OleInventoryA0",
    "OlePath",
    "OleStreamA0",
    "PcbDocStructuralA0",
    "PcbDocStructuralDocumentA0",
    "PcbLibStructuralA0",
    "PcbLibStructuralDocumentA0",
    "WN_MODEL_OPS",
    "WN_SCHEMA_ROOTS",
)
