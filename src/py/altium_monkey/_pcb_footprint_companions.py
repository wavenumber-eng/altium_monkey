"""Preserve owned PCB mask companion records when extracting libraries."""

from __future__ import annotations

import re
import struct
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .altium_pcb_property_helpers import (
    iter_pcb_length_prefixed_property_records,
    parse_pcb_mils_token_as_internal,
    serialize_pcb_length_prefixed_property_records,
)
from .altium_pcb_text_codec import decode_pcb_ansi, encode_pcb_ansi
from .altium_record_types import PcbLayer

_PROPERTY = re.compile(rb"(?:^|\|)([^|=]*)=([^|]*)")
_KINDS = {
    b"ARC": 1,
    b"PAD": 2,
    b"VIA": 3,
    b"TRACK": 4,
    b"TEXT": 5,
    b"FILL": 6,
    b"REGION": 11,
    b"COMPONENTBODY": 12,
}
_SECTIONS = ("SharedUnion", "CustomMaskShapes")
type SourceAddress = tuple[int, int]


def _fields(payload: bytes) -> dict[bytes, bytes]:
    fields: dict[bytes, bytes] = {}
    for match in _PROPERTY.finditer(payload.split(b"\0", 1)[0]):
        fields.setdefault(match[1].strip().upper(), match[2].strip())
    return fields


def _integer(value: bytes | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _replace(payload: bytes, changes: Mapping[bytes, bytes]) -> bytes:
    """Replace first effective values while retaining every other source byte."""
    result = bytearray()
    cursor = 0
    pending = dict(changes)
    for match in _PROPERTY.finditer(payload.split(b"\0", 1)[0]):
        replacement = pending.pop(match[1].strip().upper(), None)
        if replacement is not None:
            result.extend(payload[cursor : match.start(2)])
            result.extend(replacement)
            cursor = match.end(2)
    if pending:
        raise ValueError(
            "PCB companion lacks addressed fields: " + repr(tuple(pending))
        )
    result.extend(payload[cursor:])
    return bytes(result)


@dataclass(frozen=True)
class _Owner:
    ordinal: int
    address: SourceAddress
    payload: bytes
    hidden: tuple[bytes, ...]


def _owners(data: bytes, count: int, *, shared: bool) -> tuple[_Owner, ...]:
    frames = iter_pcb_length_prefixed_property_records(data)
    owners: list[_Owner] = []
    cursor = 0
    for ordinal in range(min(count, len(frames))):
        if cursor >= len(frames):
            break
        payload = frames[cursor][0]
        cursor += 1
        fields = _fields(payload)
        hidden_count = (
            max(0, _integer(fields.get(b"HIDDENPRIMITIVESCOUNT")) or 0) if shared else 0
        )
        # Altium counts owners, consuming their hidden frames before the next
        # owner. A cut physical frame stops the usable prefix, not the reader.
        if hidden_count > len(frames) - cursor:
            break
        hidden = tuple(frame[0] for frame in frames[cursor : cursor + hidden_count])
        cursor += hidden_count
        kind = _KINDS.get(fields.get(b"OBJECTID", b"").upper()) if shared else 2
        index = _integer(fields.get(b"PRIMITIVEINDEX"))
        if kind is not None and index is not None:
            owners.append(_Owner(ordinal, (kind, index), payload, hidden))
    return tuple(owners)


def index_document_companions(
    streams: Mapping[str, bytes],
) -> dict[str, dict[SourceAddress, tuple[_Owner, ...]]]:
    result: dict[str, dict[SourceAddress, tuple[_Owner, ...]]] = {}
    folded = {name.casefold(): value for name, value in streams.items()}
    for section in _SECTIONS:
        header = folded.get(f"{section}/Header".casefold(), b"")
        data = folded.get(f"{section}/Data".casefold(), b"")
        if len(header) < 4:
            continue
        indexed: dict[SourceAddress, list[_Owner]] = {}
        for owner in _owners(
            data, int.from_bytes(header[:4], "little"), shared=section == "SharedUnion"
        ):
            indexed.setdefault(owner.address, []).append(owner)
        result[section] = {key: tuple(rows) for key, rows in indexed.items()}
    return result


def _visible_changes(
    payload: bytes, emitted: Mapping[SourceAddress, int | None]
) -> dict[bytes, bytes]:
    fields = _fields(payload)
    count = _integer(fields.get(b"PRIMITIVESCOUNT"))
    if count is None:
        if set(fields) <= {b"OBJECTID", b"PRIMITIVEINDEX", b"HIDDENPRIMITIVESCOUNT"}:
            return {}
        raise ValueError("PCB SharedUnion has unresolved visible member count")
    if count < 0:
        raise ValueError("PCB SharedUnion has an unqualified negative member count")
    changes: dict[bytes, bytes] = {}
    for index in range(count):
        kind = _KINDS.get(fields.get(f"REF{index}OBJID".encode(), b"").upper())
        source_index = _integer(fields.get(f"REF{index}INDEX".encode()))
        target = (
            emitted.get((kind, source_index))
            if kind is not None and source_index is not None
            else None
        )
        if target is None:
            raise ValueError(
                f"PCB SharedUnion member {index} has no unique emitted source primitive"
            )
        if target != source_index:
            changes[f"REF{index}INDEX".encode()] = str(target).encode()
    return changes


def _mask_layer_changes(
    payload: bytes, flip_layer: Callable[[int], int]
) -> dict[bytes, bytes]:
    changes: dict[bytes, bytes] = {}
    for key, value in _fields(payload).items():
        if not (key.startswith(b"SPM") and key.endswith(b".LAYER")):
            continue
        try:
            layer = PcbLayer.from_json_name(decode_pcb_ansi(value))
        except ValueError:
            continue
        local = PcbLayer(flip_layer(layer.value))
        if local != layer:
            changes[key] = encode_pcb_ansi(local.to_json_name())
    return changes


def _local_hidden_arc(
    payload: bytes,
    point: Callable[[int, int], tuple[float, float]],
    angle: Callable[[float], float],
    flip_layer: Callable[[int], int],
    *,
    rotation: float,
    flipped: bool,
    top_side: bool,
) -> bytes:
    if not _qualified_hidden_pose(rotation, flipped, top_side):
        raise ValueError(
            "PCB hidden primitive pose is outside qualified Top/unflipped rotation0 or37 or Bottom/flipped37 extraction"
        )
    fields = _fields(payload)
    if _integer(fields.get(b"PRIMITIVEOBJECTID")) != 1:
        raise ValueError(
            "PCB hidden primitive kind is outside qualified Arc extraction"
        )
    if fields.get(b"LAYER", b"").upper() not in {b"TOPPASTE", b"BOTTOMPASTE"}:
        raise ValueError("PCB hidden Arc layer is outside qualified paste extraction")
    changes = _local_hidden_center(fields, point, rotation)
    if rotation:
        changes.update(_local_hidden_partial_angles(fields, angle, flipped))
    if flipped:
        changes.update(_local_hidden_paste_layer(fields, flip_layer))
    return _replace(payload, changes)


def _qualified_hidden_pose(rotation: float, flipped: bool, top_side: bool) -> bool:
    return (top_side and not flipped and rotation in (0, 37)) or (
        not top_side and flipped and rotation == 37
    )


def _local_hidden_paste_layer(
    fields: Mapping[bytes, bytes], flip_layer: Callable[[int], int]
) -> dict[bytes, bytes]:
    layer = PcbLayer.from_json_name(decode_pcb_ansi(fields[b"LAYER"]).upper())
    local = PcbLayer(flip_layer(layer.value))
    if local == layer or local not in (PcbLayer.TOP_PASTE, PcbLayer.BOTTOM_PASTE):
        raise ValueError("PCB hidden Bottom Arc lacks its opposite paste layer mapping")
    return {b"LAYER": encode_pcb_ansi(local.to_json_name())}


def _local_hidden_center(
    fields: Mapping[bytes, bytes],
    point: Callable[[int, int], tuple[float, float]],
    rotation: float,
) -> dict[bytes, bytes]:
    local = point(
        _hidden_coordinate(fields, b"LOCATION.X"),
        _hidden_coordinate(fields, b"LOCATION.Y"),
    )
    if any(not -(1 << 31) <= value < (1 << 31) for value in local):
        raise ValueError(
            "PCB hidden Arc local center is outside signed coordinate range"
        )
    # Noncardinal hidden centers truncate in the admitted native inverse;
    # preserve the existing zero-rotation serialization path.
    coordinates = (int(value) if rotation else int(round(value)) for value in local)
    return {
        key: (format(value / 10000, ".10g") + "mil").encode()
        for key, value in zip((b"LOCATION.X", b"LOCATION.Y"), coordinates, strict=True)
    }


def _local_hidden_partial_angles(
    fields: Mapping[bytes, bytes], angle: Callable[[float], float], flipped: bool
) -> dict[bytes, bytes]:
    keys = (b"STARTANGLE", b"ENDANGLE")
    try:
        values = tuple(float(fields[key]) for key in keys)
    except (KeyError, ValueError) as error:
        raise ValueError(
            "PCB hidden partial Arc requires finite angle endpoints"
        ) from error
    if not all(math.isfinite(value) for value in values):
        raise ValueError("PCB hidden partial Arc requires finite angle endpoints")
    span = values[1] - values[0]
    if abs(span) >= 360 or span % 360 == 0:
        raise ValueError(
            "PCB hidden rotation37 full-circle or multi-turn Arc is unqualified"
        )
    if flipped:
        values = values[::-1]
    return {
        key: format(angle(value), ".15g").encode()
        for key, value in zip(keys, values, strict=True)
    }


def _hidden_coordinate(fields: Mapping[bytes, bytes], key: bytes) -> int:
    token = fields.get(key, b"")
    if not token.lower().endswith(b"mil"):
        raise ValueError("PCB hidden Arc requires an explicit mil center")
    try:
        coordinate = parse_pcb_mils_token_as_internal(decode_pcb_ansi(token))
    except OverflowError as error:
        raise ValueError("PCB hidden Arc has a nonfinite center") from error
    if coordinate is None or not -(1 << 31) <= coordinate < (1 << 31):
        raise ValueError("PCB hidden Arc center is outside signed coordinate range")
    return coordinate


def _extracted_owner_payload(
    owner: _Owner,
    section: str,
    emitted: Mapping[SourceAddress, int | None],
    flipped: bool,
    flip_layer: Callable[[int], int],
) -> bytes:
    target = emitted[owner.address]
    if target is None:
        raise ValueError("PCB companion owner has multiple emitted copies")
    changes = {b"PRIMITIVEINDEX": str(target).encode()}
    if section == "SharedUnion":
        if (_integer(_fields(owner.payload).get(b"HIDDENPRIMITIVESCOUNT")) or 0) < 0:
            raise ValueError(
                "PCB SharedUnion has an unqualified negative hidden member count"
            )
        changes.update(_visible_changes(owner.payload, emitted))
    elif flipped:
        changes.update(_mask_layer_changes(owner.payload, flip_layer))
    return _replace(owner.payload, changes)


def extract_companions(
    indexed: Mapping[str, Mapping[SourceAddress, tuple[_Owner, ...]]],
    emitted: Mapping[SourceAddress, int | None],
    point: Callable[[int, int], tuple[float, float]],
    flip_layer: Callable[[int], int],
    angle: Callable[[float], float],
    *,
    rotation: float,
    flipped: bool,
    top_side: bool,
) -> dict[str, bytes]:
    streams: dict[str, bytes] = {}
    for section, owners in indexed.items():
        selected = sorted(
            (row for key in emitted for row in owners.get(key, ())),
            key=lambda row: row.ordinal,
        )
        if not selected:
            continue
        payloads: list[bytes] = []
        for owner in selected:
            payloads.append(
                _extracted_owner_payload(owner, section, emitted, flipped, flip_layer)
            )
            payloads.extend(
                _local_hidden_arc(
                    row,
                    point,
                    angle,
                    flip_layer,
                    rotation=rotation,
                    flipped=flipped,
                    top_side=top_side,
                )
                for row in owner.hidden
            )
        streams[section] = struct.pack(
            "<I", len(selected)
        ) + serialize_pcb_length_prefixed_property_records(payloads)
    return streams


def _rebase_library_section(
    header: bytes,
    data: bytes,
    section: str,
    emitted: Mapping[SourceAddress, int | None],
) -> bytes:
    if len(header) < 4:
        raise ValueError("PCB companion cannot rebase an incomplete owner count")
    count = int.from_bytes(header[:4], "little")
    owners = _owners(data, count, shared=section == "SharedUnion")
    original = [
        payload for owner in owners for payload in (owner.payload, *owner.hidden)
    ]
    if (
        len(owners) != count
        or serialize_pcb_length_prefixed_property_records(original) != data
    ):
        raise ValueError(
            "PCB companion cannot rebase unaddressed or incomplete source records"
        )
    payloads: list[bytes] = []
    for owner in owners:
        fields = _fields(owner.payload)
        raw_hidden = fields.get(b"HIDDENPRIMITIVESCOUNT")
        if raw_hidden is not None:
            hidden_declared = _integer(raw_hidden)
            if hidden_declared is None or hidden_declared < 0:
                raise ValueError(
                    "PCB companion has an invalid HIDDENPRIMITIVESCOUNT value"
                )
            if section != "SharedUnion" and hidden_declared != 0:
                raise ValueError(
                    "PCB CustomMaskShapes cannot rebase hidden primitive rows"
                )
        target = emitted.get(owner.address)
        if target is None:
            raise ValueError("PCB companion owner was removed or cannot be rebound")
        changes: dict[bytes, bytes] = {}
        if target != owner.address[1]:
            changes[b"PRIMITIVEINDEX"] = str(target).encode()
        if section == "SharedUnion":
            changes.update(_visible_changes(owner.payload, emitted))
        payloads.append(_replace(owner.payload, changes) if changes else owner.payload)
        payloads.extend(owner.hidden)
    return serialize_pcb_length_prefixed_property_records(payloads)


def _same_primitive_order(
    previous: Sequence[object], current: Sequence[object]
) -> bool:
    return len(previous) == len(current) and all(
        left is right for left, right in zip(previous, current, strict=True)
    )


def _unique_primitive_positions(primitives: Sequence[object]) -> dict[int, int | None]:
    positions: dict[int, int | None] = {}
    for index, primitive in enumerate(primitives):
        identity = id(primitive)
        positions[identity] = None if identity in positions else index
    return positions


def rebase_library_companions(
    streams: Mapping[str, bytes], previous: Sequence[object], current: Sequence[object]
) -> dict[str, bytes]:
    """Rebase mixed addresses only; library members are already in local space."""
    if _same_primitive_order(previous, current):
        return dict(streams)
    positions = _unique_primitive_positions(current)
    emitted = {
        (int(getattr(primitive, "record_type")), index): positions.get(id(primitive))
        for index, primitive in enumerate(previous)
    }
    result = dict(streams)
    paths = {path.casefold(): path for path in streams}
    for section in _SECTIONS:
        path = paths.get(section.casefold())
        if path is None:
            continue
        raw = streams[path]
        result[path] = raw[:4] + _rebase_library_section(
            raw[:4], raw[4:], section, emitted
        )
    return result
