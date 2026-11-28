"""
Read the length-prefixed subrecords of PCB primitive records.

Altium loads a primitive whose subrecord is shorter than the fields a later
version writes, and a last record cut by the end of its stream: it reads the
bytes present and the missing fields take the reader's defaults (reader-probe
runs 20260928T184700-reader-probes-pcblib and 20260928T185144/190000
reader-probes-pcbdoc). For a
Track, Arc, Fill or Pad main record those defaults come from Altium's reader
template (`pcb_primitive_reader_template`), whose header link words are
unlinked; elsewhere they are zero.
"""

from __future__ import annotations

from .altium_record_types import PCB_UNLINKED_INDEX

_LENGTH_BYTES = 4
# The net, polygon, component, coordinate and dimension index words of the
# shared primitive header (offsets 3-12).
_PRIMITIVE_HEADER_LINK_OFFSETS = (3, 5, 7, 9, 11)


def read_pcb_subrecord(data: bytes, cursor: int) -> tuple[bytes, int, int]:
    """
    Read one u32-length-prefixed subrecord at ``cursor``.

    A subrecord cut by the end of ``data`` is read from the bytes present,
    and length bytes past the end read as zero.

    Returns:
        The payload bytes present, the offset just past them, and the
        declared payload length.
    """
    length_bytes = bytes(data[cursor : cursor + _LENGTH_BYTES])
    declared = int.from_bytes(length_bytes.ljust(_LENGTH_BYTES, b"\x00"), "little")
    start = min(cursor + _LENGTH_BYTES, len(data))
    end = min(start + declared, len(data))
    return bytes(data[start:end]), end, declared


def zero_filled(payload: bytes, size: int) -> bytes:
    """``payload`` extended with zero bytes to at least ``size`` bytes."""
    return payload if len(payload) >= size else payload.ljust(size, b"\x00")


def pcb_primitive_reader_template(
    size: int, *, unlinked_offsets: tuple[int, ...] = ()
) -> bytes:
    """
    The first ``size`` bytes of Altium's reader template for a primitive.

    Altium starts an older Track, Arc, Fill or Pad main record from a default
    record whose header link words hold ``PCB_UNLINKED_INDEX`` and whose other
    leading fields are zero, then copies the declared bytes over it
    (Altium's Track reader and its Arc, Fill and Pad peers).
    ``unlinked_offsets`` names further words the template sets to the
    sentinel, such as a Track ``SubPolyIndex``.
    """
    template = bytearray(size)
    unlinked = PCB_UNLINKED_INDEX.to_bytes(2, "little")
    for offset in (*_PRIMITIVE_HEADER_LINK_OFFSETS, *unlinked_offsets):
        if offset + 2 <= size:
            template[offset : offset + 2] = unlinked
    return bytes(template)


def template_filled(payload: bytes, template: bytes) -> bytes:
    """``payload`` laid over ``template``: the template supplies omitted fields."""
    if len(payload) >= len(template):
        return payload
    return payload + template[len(payload) :]


__all__ = [
    "pcb_primitive_reader_template",
    "read_pcb_subrecord",
    "template_filled",
    "zero_filled",
]
