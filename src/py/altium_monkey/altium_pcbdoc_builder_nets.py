"""
Net-authoring helpers for `PcbDocBuilder`.

This module keeps board-level net table ownership separate from the main
builder class while primitive insertion grows. The exact native unique-id
generation for Nets6 records is not fully known yet, so authored
nets use deterministic synthetic IDs with a stable 8-character uppercase token.
"""

from __future__ import annotations

import uuid
from typing import Sequence

from .altium_pcb_stream_helpers import read_pcb_text_record_stream
from .altium_pcb_text_codec import encode_pcb_text_stream
from .altium_record_pcb__net import AltiumPcbNet


def parse_net_stream(data: bytes) -> tuple[AltiumPcbNet, ...]:
    """
    Parse `Nets6/Data` into NET objects.
    """
    records, sources = read_pcb_text_record_stream(data, "Nets6/Data")
    return tuple(
        AltiumPcbNet.from_record(dict(record), source)
        for record, source in zip(records, sources, strict=True)
    )


def build_net_stream(nets: Sequence[AltiumPcbNet]) -> bytes:
    """
    Serialize NET objects back into `Nets6/Data`.
    """
    return encode_pcb_text_stream(
        [net.to_record() for net in nets], [net._source_payload for net in nets]
    )


def _deterministic_net_unique_id(name: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"pcbdoc-builder-net|{name}").hex[:8].upper()


def make_authored_net_guid(name: str, ordinal: int) -> uuid.UUID:
    """A new net's derived `PrimitiveGuids` GUID, from its name and Nets6 index."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"pcbdoc-builder-net-guid|{ordinal}|{name}")


def validate_authored_net_name(name: str) -> None:
    """Reject names that cannot retain their identity in a Nets6 record."""
    if not name.strip():
        raise ValueError("Net name must not be empty")
    if "\x00" in name:
        raise ValueError("Net name must not contain NUL")
    if "|" in name:
        # Altium writes a pipe raw and it splits the NAME field, so the net
        # would reopen under the text before the pipe.
        raise ValueError("Net name must not contain a pipe")


def build_authored_net(
    name: str,
    *,
    preferred_width_mils: float = 10.0,
) -> AltiumPcbNet:
    """
    Create a modern authored NET record from first principles.
    """
    width = f"{format(float(preferred_width_mils), 'g')}mil"
    raw_record: dict[str, str] = {
        "SELECTION": "FALSE",
        "LAYER": "TOP",
        "LOCKED": "FALSE",
        "POLYGONOUTLINE": "FALSE",
        "USERROUTED": "TRUE",
        "KEEPOUT": "FALSE",
        "UNIONINDEX": "0",
        "PRIMITIVELOCK": "FALSE",
        "VISIBLE": "TRUE",
        "COLOR": "65535",
        "LOOPREMOVAL": "TRUE",
        "OVERRIDECOLORFORDRAW": "FALSE",
        "JUMPERSVISIBLE": "TRUE",
        "MANHATTANLENGTH": "0",
    }
    raw_record["TOPLAYER_MRWIDTH"] = width
    for index in range(1, 31):
        raw_record[f"MIDLAYER{index}_MRWIDTH"] = width
    raw_record["BOTTOMLAYER_MRWIDTH"] = width

    return AltiumPcbNet(
        name=name,
        unique_id=_deterministic_net_unique_id(name),
        color=65535,
        visible=True,
        override_color=False,
        keepout=False,
        locked=False,
        user_routed=True,
        loop_removal=True,
        jumpers_visible=True,
        polygon_outline=False,
        layer="TOP",
        union_index=0,
        _raw_record=raw_record,
    )
