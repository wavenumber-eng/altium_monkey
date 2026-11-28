"""
PCB differential-pair records from `DifferentialPairs6/Data`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Sequence

from .altium_pcb_stream_helpers import format_bool_text
from .altium_pcb_text_codec import decode_pcb_text_records, encode_pcb_text_stream
from .altium_record_pcb__net import AltiumPcbNet

if TYPE_CHECKING:
    from .altium_pcbdoc import AltiumPcbDoc


def _parse_bool(value: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().upper() == "TRUE"


def _parse_int(value: str | None, *, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def make_authored_differential_pair_unique_id(
    name: str,
    positive_net_name: str,
    negative_net_name: str,
) -> str:
    """
    Return a stable synthetic 8-character ID for authored pair records.
    """
    seed = f"pcbdoc-builder-differential-pair|{name}|{positive_net_name}|{negative_net_name}"
    return uuid.uuid5(uuid.NAMESPACE_URL, seed).hex[:8].upper()


@dataclass
class AltiumPcbDifferentialPair:
    """
    PCB differential-pair object.

    Altium stores these in `DifferentialPairs6/Data`. Pair classes live
    separately in `Classes6/Data` records with `KIND=6`, and routing
    constraints live separately in `Rules6/Data`.
    """

    name: str = ""
    positive_net_name: str = ""
    negative_net_name: str = ""
    gather_control: bool = False
    unique_id: str = ""

    layer: str = "TOP"
    selected: bool = False
    locked: bool = False
    polygon_outline: bool = False
    user_routed: bool = True
    keepout: bool = False
    union_index: int = 0

    _raw_record: dict[str, str] = field(default_factory=dict, repr=False)
    # The record payload this pair was read from; unchanged fields are
    # written back with its bytes.
    _source_payload: bytes | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_record(
        cls, record: dict[str, str], source: bytes | None = None
    ) -> "AltiumPcbDifferentialPair":
        """
        Parse one `DifferentialPairs6/Data` text record.
        """
        return cls(
            name=record.get("NAME", ""),
            positive_net_name=record.get("POSITIVENETNAME", ""),
            negative_net_name=record.get("NEGATIVENETNAME", ""),
            gather_control=_parse_bool(record.get("GATHERCONTROL")),
            unique_id=record.get("UNIQUEID", ""),
            layer=record.get("LAYER", "TOP"),
            selected=_parse_bool(record.get("SELECTION")),
            locked=_parse_bool(record.get("LOCKED")),
            polygon_outline=_parse_bool(record.get("POLYGONOUTLINE")),
            user_routed=_parse_bool(record.get("USERROUTED"), default=True),
            keepout=_parse_bool(record.get("KEEPOUT")),
            union_index=_parse_int(record.get("UNIONINDEX")),
            _raw_record=dict(record),
            _source_payload=source,
        )

    @classmethod
    def create(
        cls,
        *,
        name: str,
        positive_net_name: str,
        negative_net_name: str,
        gather_control: bool = False,
        unique_id: str | None = None,
    ) -> "AltiumPcbDifferentialPair":
        """
        Create a new differential-pair object from first principles.
        """
        # Altium's loader trims leading and trailing white space from net and
        # differential-pair names and keeps inner tabs (capture run
        # 20260928T212846-I), so writing them trimmed gives what Altium shows.
        clean_name = name.strip()
        clean_positive = positive_net_name.strip()
        clean_negative = negative_net_name.strip()
        if not clean_name:
            raise ValueError("Differential-pair name must not be empty")
        if not clean_positive:
            raise ValueError("Positive net name must not be empty")
        if not clean_negative:
            raise ValueError("Negative net name must not be empty")
        if clean_positive.upper() == clean_negative.upper():
            raise ValueError("Positive and negative net names must differ")

        resolved_unique_id = unique_id or make_authored_differential_pair_unique_id(
            clean_name,
            clean_positive,
            clean_negative,
        )
        return cls(
            name=clean_name,
            positive_net_name=clean_positive,
            negative_net_name=clean_negative,
            gather_control=bool(gather_control),
            unique_id=resolved_unique_id,
        )

    @property
    def net_names(self) -> tuple[str, str]:
        """
        Return `(positive_net_name, negative_net_name)`.
        """
        return (self.positive_net_name, self.negative_net_name)

    def uses_net_name(self, net_name: str) -> bool:
        """
        Return true when this pair references `net_name`.
        """
        normalized = net_name.strip().upper()
        return normalized in {
            self.positive_net_name.strip().upper(),
            self.negative_net_name.strip().upper(),
        }

    def resolve_positive_net(self, pcbdoc: "AltiumPcbDoc") -> AltiumPcbNet | None:
        """
        Resolve the positive net name against a parsed `AltiumPcbDoc`.
        """
        return _find_net_by_name(pcbdoc.nets, self.positive_net_name)

    def resolve_negative_net(self, pcbdoc: "AltiumPcbDoc") -> AltiumPcbNet | None:
        """
        Resolve the negative net name against a parsed `AltiumPcbDoc`.
        """
        return _find_net_by_name(pcbdoc.nets, self.negative_net_name)

    def to_record(self) -> dict[str, str]:
        """
        Serialize to a `DifferentialPairs6/Data` text-record dictionary.
        """
        record = dict(self._raw_record)
        if not record:
            record = {
                "SELECTION": format_bool_text(self.selected),
                "LAYER": self.layer,
                "LOCKED": format_bool_text(self.locked),
                "POLYGONOUTLINE": format_bool_text(self.polygon_outline),
                "USERROUTED": format_bool_text(self.user_routed),
                "KEEPOUT": format_bool_text(self.keepout),
                "UNIONINDEX": str(self.union_index),
                "POSITIVENETNAME": self.positive_net_name,
                "NEGATIVENETNAME": self.negative_net_name,
                "NAME": self.name,
                "GATHERCONTROL": format_bool_text(self.gather_control),
            }
            if self.unique_id:
                record["UNIQUEID"] = self.unique_id
            return record

        record["NAME"] = self.name
        record["POSITIVENETNAME"] = self.positive_net_name
        record["NEGATIVENETNAME"] = self.negative_net_name
        record["GATHERCONTROL"] = format_bool_text(self.gather_control)

        # A field the source record lacks is added only when its value differs
        # from what the reader assumed for the missing field.
        _set_field(record, "SELECTION", format_bool_text(self.selected), "FALSE")
        _set_field(record, "LAYER", self.layer, "TOP")
        _set_field(record, "LOCKED", format_bool_text(self.locked), "FALSE")
        _set_field(
            record, "POLYGONOUTLINE", format_bool_text(self.polygon_outline), "FALSE"
        )
        _set_field(record, "USERROUTED", format_bool_text(self.user_routed), "TRUE")
        _set_field(record, "KEEPOUT", format_bool_text(self.keepout), "FALSE")
        _set_field(record, "UNIONINDEX", str(self.union_index), "0")
        if self.unique_id or "UNIQUEID" in record:
            record["UNIQUEID"] = self.unique_id
        return record


def _set_field(record: dict[str, str], key: str, value: str, absent: str) -> None:
    if key in record or value != absent:
        record[key] = value


def _find_net_by_name(
    nets: Sequence[AltiumPcbNet],
    name: str,
) -> AltiumPcbNet | None:
    normalized = name.strip().upper()
    for net in nets:
        if net.name.strip().upper() == normalized:
            return net
    return None


def parse_differential_pair_stream(
    data: bytes,
) -> tuple[AltiumPcbDifferentialPair, ...]:
    """
    Parse `DifferentialPairs6/Data` into typed pair objects, one per record.

    As Altium reads the stream (reader probes PY_RECORDS-089/091, run
    20260928T190001-reader-probes-pcbdoc-c): a record with no fields is an
    empty pair, a zero-length record takes its slot with the previous pair's
    content, and a last record cut by the stream end is read from the bytes
    present.
    """
    records, sources = decode_pcb_text_records(data, "DifferentialPairs6/Data")
    pairs: list[AltiumPcbDifferentialPair] = []
    previous: dict[str, str] = {}
    for record, source, zero_length in zip(
        records, sources, _zero_length_records(data), strict=True
    ):
        fields = (
            dict(previous)
            if zero_length
            else {key: str(value) for key, value in record.items()}
        )
        pairs.append(
            AltiumPcbDifferentialPair.from_record(
                fields, None if zero_length else source
            )
        )
        previous = fields
    return tuple(pairs)


def _zero_length_records(data: bytes) -> list[bool]:
    """Whether each record `decode_pcb_text_records` frames is zero-length text."""
    flags: list[bool] = []
    pos = 0
    while pos + 4 <= len(data):
        length = int.from_bytes(data[pos : pos + 3], "little")
        flags.append(length == 0 and data[pos + 3] == 0)
        pos = min(len(data), pos + 4 + length)
    return flags


def build_differential_pair_stream(
    pairs: Sequence[AltiumPcbDifferentialPair],
) -> bytes:
    """
    Serialize typed pair objects to `DifferentialPairs6/Data`.
    """
    return encode_pcb_text_stream(
        [pair.to_record() for pair in pairs],
        [pair._source_payload for pair in pairs],
    )
