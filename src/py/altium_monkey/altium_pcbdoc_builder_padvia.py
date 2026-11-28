"""
Pad/Via helpers for `PcbDocBuilder`.

These are the heaviest primitive records on the board side, so they live in a
separate helper module from tracks/arcs/fills and from text/widestring logic.
"""

from __future__ import annotations

import struct
import uuid
from typing import Sequence

from .altium_pcb_text_codec import encode_pcb_ansi
from .altium_pcb_stream_helpers import read_binary_record_stream
from .altium_record_pcb__pad import AltiumPcbPad
from .altium_record_pcb__via import AltiumPcbVia


def parse_pad_stream(data: bytes) -> tuple[AltiumPcbPad, ...]:
    """
    Parse `Pads6/Data` into PAD objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbPad))


def build_pad_stream(pads: Sequence[AltiumPcbPad]) -> bytes:
    """
    Serialize PAD objects back into `Pads6/Data`.
    """
    return b"".join(pad.serialize_to_binary() for pad in pads)


def parse_via_stream(data: bytes) -> tuple[AltiumPcbVia, ...]:
    """
    Parse `Vias6/Data` into VIA objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbVia))


def build_via_stream(vias: Sequence[AltiumPcbVia]) -> bytes:
    """
    Serialize VIA objects back into `Vias6/Data`.
    """
    return b"".join(via.serialize_to_binary() for via in vias)


def make_authored_pad_guid(pad: AltiumPcbPad, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored PAD.
    """
    seed = (
        "pcbdoc-builder-pad|"
        f"{ordinal}|{pad.designator}|{pad.layer}|{pad.x}|{pad.y}|"
        f"{pad.top_width}|{pad.top_height}|{pad.hole_size}|{pad.rotation}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)


def make_authored_pad_unique_id(pad: AltiumPcbPad, ordinal: int) -> str:
    """
    Generate a deterministic 8-char board pad unique-id token.
    """
    seed = (
        "pcbdoc-builder-pad-uid|"
        f"{ordinal}|{pad.designator}|{pad.layer}|{pad.x}|{pad.y}|"
        f"{pad.top_width}|{pad.top_height}|{pad.hole_size}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed).hex[:8].upper()


def build_pad_unique_id_info_record(primitive_index: int, unique_id: str) -> bytes:
    """
    Serialize one board-side pad UniqueIDPrimitiveInformation record.
    """
    body = encode_pcb_ansi(
        f"|PRIMITIVEINDEX={int(primitive_index)}"
        f"|PRIMITIVEOBJECTID=Pad"
        f"|UNIQUEID={str(unique_id)}\x00"
    )
    return struct.pack("<I", len(body)) + body


def make_authored_via_guid(via: AltiumPcbVia, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored VIA.
    """
    seed = (
        "pcbdoc-builder-via|"
        f"{ordinal}|{via.x}|{via.y}|{via.diameter}|{via.hole_size}|"
        f"{via.layer_start}|{via.layer_end}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)
