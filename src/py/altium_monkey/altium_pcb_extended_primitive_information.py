"""
Typed PCB ExtendedPrimitiveInformation/Data model.

The stream uses ordinary Altium length-prefixed text records:
- 4 byte little-endian payload length
- pipe-delimited key=value payload with trailing null
"""

from __future__ import annotations

from .altium_pcb_mask_expansion import (
    PcbMaskExpansionInput,
    PcbMaskExpansionMode,
    resolve_pcb_mask_expansion,
)
from .altium_pcb_property_helpers import (
    clean_pcb_property_text as _clean_text,
    parse_pcb_int_token as _parse_int_token,
    parse_pcb_mils_token_as_internal as _parse_mils_token_as_internal,
    parse_pcb_property_payload,
    PcbLengthPrefixedPropertyRecordMixin,
    set_pcb_text_property,
)


class AltiumPcbExtendedPrimitiveInformation(PcbLengthPrefixedPropertyRecordMixin):
    """
    Typed wrapper for one ExtendedPrimitiveInformation record.
    """

    def __init__(self) -> None:
        self.properties: dict[str, str] = {}
        self.primitive_index: int | None = None
        self.primitive_object_id: str = ""
        self.info_type: str = ""
        self.paste_mask_expansion_mode: str = ""
        self.paste_mask_expansion_manual_token: str = ""
        self.solder_mask_expansion_mode: str = ""
        self.solder_mask_expansion_manual_token: str = ""
        self.raw_record_payload: bytes | None = None
        self._typed_signature_at_parse: tuple | None = None
        self._properties_raw_signature: tuple | None = None

    @classmethod
    def from_payload(cls, payload: bytes) -> "AltiumPcbExtendedPrimitiveInformation":
        item = cls()
        item.raw_record_payload = bytes(payload)
        item.properties = parse_pcb_property_payload(payload)
        item._load_typed_fields_from_properties()
        item._typed_signature_at_parse = item._typed_signature()
        item._properties_raw_signature = item._properties_signature()
        return item

    @property
    def paste_mask_expansion_manual(self) -> int | None:
        return _parse_mils_token_as_internal(self.paste_mask_expansion_manual_token)

    @property
    def solder_mask_expansion_manual(self) -> int | None:
        return _parse_mils_token_as_internal(self.solder_mask_expansion_manual_token)

    def _load_typed_fields_from_properties(self) -> None:
        props = self.properties or {}
        self.primitive_index = _parse_int_token(props.get("PRIMITIVEINDEX", ""))
        self.primitive_object_id = _clean_text(props.get("PRIMITIVEOBJECTID", ""))
        self.info_type = _clean_text(props.get("TYPE", ""))
        self.paste_mask_expansion_mode = _clean_text(
            props.get("PASTEMASKEXPANSIONMODE", "")
        )
        self.paste_mask_expansion_manual_token = _clean_text(
            props.get("PASTEMASKEXPANSION_MANUAL", "")
        )
        self.solder_mask_expansion_mode = _clean_text(
            props.get("SOLDERMASKEXPANSIONMODE", "")
        )
        self.solder_mask_expansion_manual_token = _clean_text(
            props.get("SOLDERMASKEXPANSION_MANUAL", "")
        )

    def _sync_typed_fields_to_properties(self) -> None:
        props = dict(self.properties or {})

        if self.primitive_index is None and "PRIMITIVEINDEX" not in props:
            props.pop("PRIMITIVEINDEX", None)
        else:
            props["PRIMITIVEINDEX"] = (
                "" if self.primitive_index is None else str(int(self.primitive_index))
            )

        set_pcb_text_property(props, "PRIMITIVEOBJECTID", self.primitive_object_id)
        set_pcb_text_property(props, "TYPE", self.info_type)
        # A new record takes Altium's order, solder before paste
        #; a read record keeps its own order.
        set_pcb_text_property(
            props, "SOLDERMASKEXPANSIONMODE", self.solder_mask_expansion_mode
        )
        set_pcb_text_property(
            props,
            "SOLDERMASKEXPANSION_MANUAL",
            self.solder_mask_expansion_manual_token,
        )
        set_pcb_text_property(
            props, "PASTEMASKEXPANSIONMODE", self.paste_mask_expansion_mode
        )
        set_pcb_text_property(
            props,
            "PASTEMASKEXPANSION_MANUAL",
            self.paste_mask_expansion_manual_token,
        )
        self.properties = props

    def _typed_signature(self) -> tuple:
        return (
            self.primitive_index,
            self.primitive_object_id,
            self.info_type,
            self.paste_mask_expansion_mode,
            self.paste_mask_expansion_manual_token,
            self.solder_mask_expansion_mode,
            self.solder_mask_expansion_manual_token,
        )

    def _properties_signature(self) -> tuple:
        return tuple(
            (str(key), str(value)) for key, value in (self.properties or {}).items()
        )


def parse_extended_primitive_information_stream(
    raw: bytes,
) -> list[AltiumPcbExtendedPrimitiveInformation]:
    """
    Parse an ExtendedPrimitiveInformation/Data stream into typed records.
    """
    out: list[AltiumPcbExtendedPrimitiveInformation] = []
    pos = 0
    total = len(raw or b"")
    while pos + 4 <= total:
        record_len = int.from_bytes(raw[pos : pos + 4], byteorder="little")
        pos += 4
        # A zero-length record is framed and kept as a record with no
        # fields; only a length past the stream end stops the walk.
        if pos + record_len > total:
            break
        payload = raw[pos : pos + record_len]
        pos += record_len
        out.append(AltiumPcbExtendedPrimitiveInformation.from_payload(payload))
    return out


MASK_RECORD_OBJECT_IDS = ("Track", "Arc", "Fill", "Region", "Polygon")


def build_mask_record(
    *,
    primitive_index: int,
    primitive_object_id: str,
    solder_mask_expansion: PcbMaskExpansionInput = None,
    paste_mask_expansion: PcbMaskExpansionInput = None,
) -> AltiumPcbExtendedPrimitiveInformation:
    """
    Build one primitive's own Mask record as Altium saves it, any mode.

    `PrimitiveIndex`, `PrimitiveObjectID`, `Type=Mask`, then the solder side and the
    paste side, each its mode (`None`, `Rule` or `Manual`) and, for Manual, its
    expansion in mils, in PcbDoc and PcbLib alike. A side left out saves `None`. Every
    Altium-saved Mask record puts solder first. Rust's `PcbRegionMaskRecord` encodes the
    same bytes.
    """
    if primitive_object_id not in MASK_RECORD_OBJECT_IDS:
        raise ValueError(
            "primitive_object_id must be Track, Arc, Fill, Region or Polygon"
        )
    item = AltiumPcbExtendedPrimitiveInformation()
    item.primitive_index = int(primitive_index)
    item.primitive_object_id = primitive_object_id
    item.info_type = "Mask"
    for side, value in (
        ("solder", solder_mask_expansion),
        ("paste", paste_mask_expansion),
    ):
        expansion = (
            None
            if value is None
            else resolve_pcb_mask_expansion(
                value=value,
                mode=None,
                expansion_mils=None,
                field_name=f"{side}_mask_expansion",
            )
        )
        mode = PcbMaskExpansionMode.NONE if expansion is None else expansion.mode
        token = ""
        if mode == PcbMaskExpansionMode.MANUAL:
            token = _format_mask_mil_token(
                int(round(float(expansion.expansion_mils) * 10000.0))
            )
        setattr(item, f"{side}_mask_expansion_mode", _MASK_MODE_NAMES[mode])
        setattr(item, f"{side}_mask_expansion_manual_token", token)
    item._sync_typed_fields_to_properties()
    item._typed_signature_at_parse = item._typed_signature()
    item._properties_raw_signature = item._properties_signature()
    item.raw_record_payload = None
    return item


_MASK_MODE_NAMES = {
    PcbMaskExpansionMode.NONE: "None",
    PcbMaskExpansionMode.RULE: "Rule",
    PcbMaskExpansionMode.MANUAL: "Manual",
}


def _format_mask_mil_token(value_iu: int) -> str:
    """Internal units as Altium writes a mil length: no trailing zeros."""
    sign = "-" if value_iu < 0 else ""
    whole, fraction = divmod(abs(int(value_iu)), 10000)
    if fraction == 0:
        return f"{sign}{whole}mil"
    return f"{sign}{whole}.{fraction:04d}".rstrip("0") + "mil"


def build_mask_expansion_extended_primitive_information(
    *,
    primitive_index: int,
    primitive_object_id: str,
    solder_mask_expansion_mils: float | None = None,
    paste_mask_expansion_mils: float | None = None,
) -> AltiumPcbExtendedPrimitiveInformation:
    """
    Build an ExtendedPrimitiveInformation mask-expansion record.

    Altium stores some primitive-level mask/paste overrides outside the primary
    binary primitive stream. The primitive index is source-type local and paired
    with ``primitive_object_id`` such as ``Track``, ``Arc``, ``Fill``,
    ``Region``, or ``Polygon``.
    """
    item = AltiumPcbExtendedPrimitiveInformation()
    item.primitive_index = int(primitive_index)
    item.primitive_object_id = str(primitive_object_id)
    item.info_type = "Mask"
    if solder_mask_expansion_mils is not None:
        item.solder_mask_expansion_mode = "Manual"
        item.solder_mask_expansion_manual_token = (
            f"{float(solder_mask_expansion_mils):.4f}mil"
        )
    if paste_mask_expansion_mils is not None:
        item.paste_mask_expansion_mode = "Manual"
        item.paste_mask_expansion_manual_token = (
            f"{float(paste_mask_expansion_mils):.4f}mil"
        )
    item._sync_typed_fields_to_properties()
    item._typed_signature_at_parse = item._typed_signature()
    item._properties_raw_signature = item._properties_signature()
    item.raw_record_payload = None
    return item
