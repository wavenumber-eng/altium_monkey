"""Atomic PcbLib footprint primitive removal and side-table synchronization."""

from __future__ import annotations

import copy
import re
import struct
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from ._pcb_footprint_companions import rebase_library_companions
from .altium_pcb_corner_radius_chamfer import (
    AltiumPcbCornerRadiusChamfer,
    serialize_corner_radius_chamfer_footprint_stream,
)
from .altium_pcb_custom_shapes import resolve_pcblib_custom_pad_shapes
from .altium_pcb_extended_primitive_information import (
    AltiumPcbExtendedPrimitiveInformation,
)
from .altium_pcb_property_helpers import (
    iter_pcb_length_prefixed_property_records,
    parse_pcb_count_prefixed_property_records,
    parse_pcb_int_token,
    serialize_pcb_length_prefixed_property_records,
)
from .altium_pcb_text_codec import decode_pcb_ansi, encode_pcb_ansi
from .altium_pcblib_sections import PcbLibComponentParamsTocEntry
from .altium_record_pcb__component_body import AltiumPcbComponentBody
from .altium_record_pcb__pad import AltiumPcbPad
from .altium_record_pcb__region import AltiumPcbRegion
from .altium_record_pcb__shapebased_region import AltiumPcbShapeBasedRegion
from .altium_record_pcb__text import AltiumPcbText

if TYPE_CHECKING:
    from .altium_pcblib import AltiumPcbFootprint, AltiumPcbLib

_QUALIFIED_TARGET_LEAVES = frozenset(
    {
        "data",
        "header",
        "parameters",
        "primitiveparameters",
        "widestrings",
        "primitiveguids/header",
        "primitiveguids/data",
        "uniqueidprimitiveinformation/header",
        "uniqueidprimitiveinformation/data",
        "extendedprimitiveinformation/header",
        "extendedprimitiveinformation/data",
        "cornerradiuschamfer",
        "viastructures",
        "viastructuremanager",
        "sharedunion",
        "custommaskshapes",
    }
)

_PROPERTY_PAIR_RE = re.compile(rb"(?:^|\|)([^|=]*)=([^|]*)")
_OBJECT_ID_TO_TYPE = {
    b"ARC": 1,
    b"PAD": 2,
    b"VIA": 3,
    b"TRACK": 4,
    b"TEXT": 5,
    b"FILL": 6,
    b"REGION": 11,
    b"COMPONENTBODY": 12,
}
_TYPED_LIST_ATTRS = (
    "pads",
    "tracks",
    "arcs",
    "fills",
    "texts",
    "vias",
    "regions",
    "component_bodies",
)


def remove_footprint_primitives(
    footprint: AltiumPcbFootprint,
    primitives: Iterable[object],
) -> None:
    """Atomically remove primitives from ``footprint`` and rebase side tables."""
    targets = list(primitives)
    if not targets:
        return

    old_order = list(footprint._record_order)
    removed_indices = _resolve_target_indices(old_order, targets)
    removed_ids = {id(old_order[idx]) for idx in removed_indices}
    new_order = [obj for idx, obj in enumerate(old_order) if idx not in removed_indices]
    old_to_new = _build_old_to_new_map(old_order, removed_indices)

    library = _live_library(footprint)
    _validate_target_source_streams(library, footprint)
    _validate_footprint_header(footprint, len(old_order))
    _validate_primitive_parameters(footprint)
    rebased_masks = _validate_mask_companions(footprint, old_order, new_order)
    region_pad_updates = _validate_and_plan_region_pad_indices(
        old_order, removed_indices, old_to_new
    )
    removed_texts, removed_pads, removed_bodies = _classify_removed(
        old_order, removed_indices
    )
    _validate_library_model_catalogs(library, removed_bodies)
    toc_plan = _plan_library_toc_pad_count(library, footprint, new_order, removed_pads)
    ws_plan = _plan_widestrings_compaction(footprint, new_order, removed_texts, library)
    guid_plan = _plan_primitive_guids(footprint, old_order, old_to_new)
    uid_plan = _plan_unique_id_stream(footprint, old_order, old_to_new)
    epi_plan = _plan_epi_stream(footprint, old_order, old_to_new)
    crc_plan = _plan_corner_radius_chamfer(footprint, old_order, old_to_new)
    via_plan = _plan_via_structures(footprint, old_order, old_to_new)

    _commit_primitive_lists(footprint, new_order, removed_ids)
    _apply_region_pad_updates(region_pad_updates)
    _commit_widestrings_plan(footprint, ws_plan)
    _commit_data_and_header(footprint)
    _commit_side_table_plans(
        footprint, guid_plan, uid_plan, epi_plan, crc_plan, via_plan, rebased_masks
    )
    resolve_pcblib_custom_pad_shapes(footprint)
    _commit_library_updates(
        library,
        footprint,
        removed_ids,
        ws_plan=ws_plan,
        toc_plan=toc_plan,
        removed_texts=removed_texts,
        removed_bodies=removed_bodies,
    )


def _classify_removed(
    old_order: Sequence[object],
    removed_indices: set[int],
) -> tuple[bool, bool, list[AltiumPcbComponentBody]]:
    removed_texts = False
    removed_pads = False
    removed_bodies: list[AltiumPcbComponentBody] = []
    for idx in sorted(removed_indices):
        obj = old_order[idx]
        if isinstance(obj, AltiumPcbText):
            removed_texts = True
        elif isinstance(obj, AltiumPcbPad):
            removed_pads = True
        elif isinstance(obj, AltiumPcbComponentBody):
            removed_bodies.append(obj)
    return removed_texts, removed_pads, removed_bodies


def _commit_side_table_plans(
    footprint: AltiumPcbFootprint,
    guid_plan: tuple[bytes | None, bytes | None],
    uid_plan: tuple[bytes | None, bytes | None],
    epi_plan: tuple[
        bytes | None, bytes | None, list[AltiumPcbExtendedPrimitiveInformation]
    ],
    crc_plan: tuple[bytes | None, list[AltiumPcbCornerRadiusChamfer]],
    via_plan: tuple[bytes | None, bytes | None, bool],
    rebased_masks: dict[str, bytes],
) -> None:
    _commit_guid_plan(footprint, guid_plan)
    _commit_uid_plan(footprint, uid_plan)
    _commit_epi_plan(footprint, epi_plan)
    _commit_crc_plan(footprint, crc_plan)
    _commit_via_plan(footprint, via_plan)
    footprint._mask_companion_streams = rebased_masks
    footprint._mask_companion_primitives = tuple(footprint._record_order)


def _commit_library_updates(
    library: AltiumPcbLib | None,
    footprint: AltiumPcbFootprint,
    removed_ids: set[int],
    *,
    ws_plan: tuple[list[tuple[AltiumPcbText, int]], bytes | None, list[str]] | None,
    toc_plan: bytes | None,
    removed_texts: bool,
    removed_bodies: Sequence[AltiumPcbComponentBody],
) -> None:
    if library is None:
        return
    if toc_plan is not None:
        library.raw_component_params_toc_data = toc_plan
    if removed_bodies:
        _prune_library_models(library, removed_bodies)
    _sync_authoring_builder_spec(
        library,
        footprint,
        removed_ids,
        ws_plan=ws_plan,
        removed_texts=removed_texts,
    )


def _live_library(footprint: AltiumPcbFootprint) -> AltiumPcbLib | None:
    ref = getattr(footprint, "_library", None)
    return None if ref is None else ref()


def _resolve_target_indices(
    old_order: Sequence[object],
    targets: Sequence[object],
) -> set[int]:
    index_by_id = {id(obj): idx for idx, obj in enumerate(old_order)}
    removed: set[int] = set()
    for target in targets:
        idx = index_by_id.get(id(target))
        if idx is None:
            raise ValueError("primitive does not belong to this footprint")
        if idx in removed:
            raise ValueError("duplicate primitive in remove_primitives batch")
        removed.add(idx)
    return removed


def _build_old_to_new_map(
    old_order: Sequence[object],
    removed_indices: set[int],
) -> dict[int, int]:
    mapping: dict[int, int] = {}
    next_idx = 0
    for old_idx in range(len(old_order)):
        if old_idx not in removed_indices:
            mapping[old_idx] = next_idx
            next_idx += 1
    return mapping


def _validate_footprint_header(
    footprint: AltiumPcbFootprint,
    expected_count: int,
) -> None:
    raw_header = footprint.raw_header
    if raw_header is None:
        return
    if len(raw_header) != 4:
        raise ValueError("footprint Header stream must be 4 bytes")
    declared = struct.unpack("<I", raw_header)[0]
    if declared != expected_count:
        raise ValueError("footprint Header count differs from Data primitive count")


def _validate_target_source_streams(
    library: AltiumPcbLib | None,
    footprint: AltiumPcbFootprint,
) -> None:
    if library is None:
        return
    prefix = f"{footprint._source_storage_name.casefold()}/"
    for path in library._source_streams:
        folded = path.casefold()
        if not folded.startswith(prefix):
            continue
        leaf = folded[len(prefix) :]
        if leaf not in _QUALIFIED_TARGET_LEAVES:
            raise ValueError(f"unqualified target companion stream: {path}")


def _validate_primitive_parameters(footprint: AltiumPcbFootprint) -> None:
    if footprint.raw_primitive_parameters is not None:
        _validate_raw_primitive_parameters(footprint.raw_primitive_parameters)
        return
    for group in footprint.primitive_parameter_groups:
        pid = group.primitive_id
        is_footprint = group.appurtenance.strip().casefold() == "footprint"
        if ("#" in pid and pid.casefold() != "noobject#0") or (
            not is_footprint and not pid
        ):
            raise ValueError("unqualified positional PrimitiveParameters group")


def _validate_raw_primitive_parameters(raw: bytes) -> None:
    if len(raw) < 4:
        raise ValueError("PrimitiveParameters count is missing")
    declared, records = parse_pcb_count_prefixed_property_records(raw)
    if _consumed_length(records) != len(raw) - 4:
        raise ValueError("PrimitiveParameters framing is truncated")
    cursor = 0
    for _ in range(declared):
        if cursor >= len(records):
            raise ValueError("PrimitiveParameters group is incomplete")
        group_fields = _parse_payload_fields(records[cursor][0])
        _check_primitive_parameter_group_fields(group_fields)
        count = _parse_float_index(group_fields.get(b"COUNT"))
        if count is None or cursor + 1 + count > len(records):
            raise ValueError("PrimitiveParameters group is truncated")
        cursor += 1 + count
    if cursor != len(records):
        raise ValueError("PrimitiveParameters has unconsumed frames")


def _check_primitive_parameter_group_fields(fields: Mapping[bytes, bytes]) -> None:
    pid = fields.get(b"PRIMITIVEID", b"")
    appurtenance = fields.get(b"APPURTENANCE", b"")
    is_footprint = appurtenance.strip().upper() == b"FOOTPRINT"
    if (b"#" in pid and pid.upper() != b"NOOBJECT#0") or (not is_footprint and not pid):
        raise ValueError("unqualified positional PrimitiveParameters group")


def _validate_mask_companions(
    footprint: AltiumPcbFootprint,
    old_order: Sequence[object],
    new_order: Sequence[object],
) -> dict[str, bytes]:
    if not footprint._mask_companion_streams:
        return {}
    previous = footprint._mask_companion_primitives or tuple(old_order)
    return rebase_library_companions(
        footprint._mask_companion_streams,
        previous,
        new_order,
    )


def _find_padindex_key(props: Mapping[str, str]) -> str | None:
    for key in props:
        if key.strip().upper() == "PADINDEX":
            return key
    return None


def _stage_region_raw_properties(
    region: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    value_bytes: bytes,
) -> bytes | None:
    raw = (
        region._raw_properties_bytes
        if isinstance(region, AltiumPcbShapeBasedRegion)
        else region._properties_raw
    )
    if raw is None:
        return None
    return _patch_payload_field(raw, b"PADINDEX", value_bytes)


def _plan_single_region_pad_index(
    region: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[AltiumPcbRegion | AltiumPcbShapeBasedRegion, str, int, bytes | None] | None:
    props = getattr(region, "properties", None) or {}
    key = _find_padindex_key(props)
    if key is None:
        return None
    pad_1based = parse_pcb_int_token(props.get(key))
    if pad_1based is None or pad_1based <= 0:
        return None
    old_pad_mixed = pad_1based - 1
    if old_pad_mixed >= len(old_order) or not isinstance(
        old_order[old_pad_mixed], AltiumPcbPad
    ):
        raise ValueError("Region PADINDEX does not reference a Pad in Data")
    if old_pad_mixed not in old_to_new:
        raise ValueError(
            "removal would leave a surviving custom-pad Region targeting a deleted Pad"
        )
    new_pad_1based = old_to_new[old_pad_mixed] + 1
    if new_pad_1based == pad_1based:
        return None
    staged_raw = _stage_region_raw_properties(
        region, str(new_pad_1based).encode("ascii")
    )
    return (region, key, new_pad_1based, staged_raw)


def _validate_and_plan_region_pad_indices(
    old_order: Sequence[object],
    removed_indices: set[int],
    old_to_new: Mapping[int, int],
) -> list[tuple[AltiumPcbRegion | AltiumPcbShapeBasedRegion, str, int, bytes | None]]:
    updates: list[
        tuple[AltiumPcbRegion | AltiumPcbShapeBasedRegion, str, int, bytes | None]
    ] = []
    for idx, primitive in enumerate(old_order):
        if idx in removed_indices or not isinstance(
            primitive, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)
        ):
            continue
        planned = _plan_single_region_pad_index(primitive, old_order, old_to_new)
        if planned is not None:
            updates.append(planned)
    return updates


def _apply_region_pad_updates(
    updates: Sequence[
        tuple[AltiumPcbRegion | AltiumPcbShapeBasedRegion, str, int, bytes | None]
    ],
) -> None:
    for region, key, new_pad_1based, staged_raw in updates:
        region.properties[key] = str(new_pad_1based)
        if isinstance(region, AltiumPcbShapeBasedRegion):
            if staged_raw is not None:
                region._raw_properties_bytes = staged_raw
        elif staged_raw is not None:
            region._properties_raw = staged_raw
            region._properties_raw_signature = region._properties_field_signature()
        region._raw_binary = None


def _parse_payload_fields(payload: bytes) -> dict[bytes, bytes]:
    fields: dict[bytes, bytes] = {}
    for match in _PROPERTY_PAIR_RE.finditer(payload.split(b"\0", 1)[0]):
        fields.setdefault(match[1].strip().upper(), match[2].strip())
    return fields


def _patch_payload_field(payload: bytes, key_upper: bytes, value: bytes) -> bytes:
    body = payload.split(b"\0", 1)[0]
    for match in _PROPERTY_PAIR_RE.finditer(body):
        if match[1].strip().upper() == key_upper:
            return payload[: match.start(2)] + value + payload[match.end(2) :]
    raise ValueError(f"addressed property {key_upper!r} is missing")


def _parse_float_index(raw: bytes | None) -> int | None:
    if raw is None:
        return None
    try:
        text = raw.decode("ascii").strip()
        if not text:
            return None
        parsed = float(text)
    except (UnicodeDecodeError, ValueError):
        return None
    if not parsed.is_integer() or parsed < 0:
        return None
    return int(parsed)


def _check_kind_matches(
    old_order: Sequence[object],
    old_index: int,
    expected_type: int,
) -> None:
    if not 0 <= old_index < len(old_order):
        raise ValueError("companion index is outside mixed Data")
    actual = int(getattr(old_order[old_index], "record_type"))
    if actual != expected_type:
        raise ValueError("companion object kind does not match its mixed Data index")


def _parse_counted_pair_frames(
    raw_header: bytes | None,
    raw_data: bytes | None,
    label: str,
) -> list[bytes] | None:
    if raw_data is None and raw_header is None:
        return None
    if raw_data is None or raw_header is None:
        raise ValueError(f"incomplete target {label} Header/Data pair")
    if len(raw_header) != 4:
        raise ValueError(f"{label} Header must be 4 bytes")
    declared = struct.unpack("<I", raw_header)[0]
    frames = iter_pcb_length_prefixed_property_records(raw_data)
    if declared != len(frames) or _consumed_length(frames) != len(raw_data):
        raise ValueError(f"{label} count or framing mismatch")
    return [payload for payload, _ in frames]


def _parse_prefixed_stream_frames(raw: bytes, label: str) -> tuple[int, list[bytes]]:
    if len(raw) < 4:
        raise ValueError(f"{label} count is missing")
    declared = struct.unpack("<I", raw[:4])[0]
    frames = iter_pcb_length_prefixed_property_records(raw[4:])
    if declared != len(frames) or _consumed_length(frames) != len(raw) - 4:
        raise ValueError(f"{label} count or framing mismatch")
    return declared, [payload for payload, _ in frames]


def _maybe_patch_index(payload: bytes, old_idx: int, new_idx: int) -> bytes:
    if new_idx == old_idx:
        return payload
    return _patch_payload_field(
        payload, b"PRIMITIVEINDEX", str(new_idx).encode("ascii")
    )


def _plan_primitive_guids(
    footprint: AltiumPcbFootprint,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, bytes | None]:
    raw_data = footprint.raw_primitive_guids
    raw_header = footprint.raw_primitive_guids_header
    if raw_data is None and raw_header is None:
        return (None, None)
    _validate_guid_envelope(raw_header, raw_data, len(old_order))
    assert raw_data is not None
    out = _rewrite_guid_rows(raw_data, old_order, old_to_new)
    return (struct.pack("<I", len(old_to_new) + 1), out)


def _validate_guid_envelope(
    raw_header: bytes | None,
    raw_data: bytes | None,
    record_count: int,
) -> None:
    if raw_data is None or raw_header is None:
        raise ValueError("incomplete target PrimitiveGuids Header/Data pair")
    if len(raw_header) != 4 or struct.unpack("<I", raw_header)[0] != record_count + 1:
        raise ValueError("PrimitiveGuids Header count does not match Data")
    if len(raw_data) != (record_count + 1) * 24:
        raise ValueError("incomplete or ambiguous primitive GUID profile")


def _rewrite_guid_rows(
    raw_data: bytes,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> bytes:
    seen_indices: set[int] = set()
    has_component = False
    out = bytearray()
    for offset in range(0, len(raw_data), 24):
        row = raw_data[offset : offset + 24]
        kind, old_idx = struct.unpack("<II", row[:8])
        if kind == 0x55:
            if old_idx != 0 or has_component:
                raise ValueError("duplicate or invalid component GUID row")
            has_component = True
            out.extend(row)
            continue
        _validate_guid_row_kind(old_order, old_idx, kind)
        if old_idx in seen_indices:
            raise ValueError("duplicate primitive GUID address")
        seen_indices.add(old_idx)
        if old_idx in old_to_new:
            out.extend(row[:4])
            out.extend(struct.pack("<I", old_to_new[old_idx]))
            out.extend(row[8:])
    if not has_component or len(seen_indices) != len(old_order):
        raise ValueError("incomplete primitive GUID coverage")
    return bytes(out)


def _validate_guid_row_kind(
    old_order: Sequence[object],
    old_idx: int,
    kind: int,
) -> None:
    if not 0 <= old_idx < len(old_order):
        raise ValueError("GUID index is outside mixed Data")
    rec_type = int(getattr(old_order[old_idx], "record_type"))
    if rec_type == 12:
        valid = kind in (0x0C, 0x5A)
    elif rec_type == 11:
        valid = kind in (0x0B, 0x59)
    else:
        valid = kind == rec_type
    if not valid:
        raise ValueError("GUID object kind does not match its mixed Data index")


def _plan_unique_id_stream(
    footprint: AltiumPcbFootprint,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, bytes | None]:
    raw_payloads = _parse_counted_pair_frames(
        footprint.raw_uniqueid_info_header,
        footprint.raw_uniqueid_info,
        "UniqueIDPrimitiveInformation",
    )
    if raw_payloads is None:
        return (None, None)
    payloads: list[bytes] = []
    for payload in raw_payloads:
        patched = _filter_unique_id_row(payload, old_order, old_to_new)
        if patched is not None:
            payloads.append(patched)
    if not payloads:
        return (None, None)
    return (
        struct.pack("<I", len(payloads)),
        serialize_pcb_length_prefixed_property_records(payloads),
    )


def _filter_unique_id_row(
    payload: bytes,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> bytes | None:
    fields = _parse_payload_fields(payload)
    old_idx = _parse_int_field(fields.get(b"PRIMITIVEINDEX"))
    obj_type = _OBJECT_ID_TO_TYPE.get(fields.get(b"PRIMITIVEOBJECTID", b"").upper())
    uid = fields.get(b"UNIQUEID")
    if old_idx is None or obj_type is None or uid is None or not uid.isascii():
        raise ValueError("unqualified UniqueIDPrimitiveInformation row")
    _check_kind_matches(old_order, old_idx, obj_type)
    if old_idx not in old_to_new:
        return None
    return _maybe_patch_index(payload, old_idx, old_to_new[old_idx])


def _plan_epi_stream(
    footprint: AltiumPcbFootprint,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, bytes | None, list[AltiumPcbExtendedPrimitiveInformation]]:
    raw_payloads = _parse_counted_pair_frames(
        footprint.raw_extended_primitive_info_header,
        footprint.raw_extended_primitive_info,
        "ExtendedPrimitiveInformation",
    )
    if raw_payloads is None:
        return _plan_typed_epi_only(footprint, old_to_new)
    payloads: list[bytes] = []
    typed_kept: list[AltiumPcbExtendedPrimitiveInformation] = []
    for payload in raw_payloads:
        patched = _filter_epi_row(payload, old_order, old_to_new)
        if patched is not None:
            payloads.append(patched)
            typed_kept.append(
                AltiumPcbExtendedPrimitiveInformation.from_payload(patched)
            )
    if not payloads:
        return (None, None, [])
    return (
        struct.pack("<I", len(payloads)),
        serialize_pcb_length_prefixed_property_records(payloads),
        typed_kept,
    )


def _filter_epi_row(
    payload: bytes,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> bytes | None:
    fields = _parse_payload_fields(payload)
    old_idx = _parse_int_field(fields.get(b"PRIMITIVEINDEX"))
    obj_type = _OBJECT_ID_TO_TYPE.get(fields.get(b"PRIMITIVEOBJECTID", b"").upper())
    if old_idx is None or obj_type is None:
        raise ValueError("unqualified ExtendedPrimitiveInformation row")
    _check_kind_matches(old_order, old_idx, obj_type)
    if old_idx not in old_to_new:
        return None
    return _maybe_patch_index(payload, old_idx, old_to_new[old_idx])


def _plan_typed_epi_only(
    footprint: AltiumPcbFootprint,
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, bytes | None, list[AltiumPcbExtendedPrimitiveInformation]]:
    if not footprint.extended_primitive_information:
        return (None, None, [])
    kept: list[AltiumPcbExtendedPrimitiveInformation] = []
    for item in footprint.extended_primitive_information:
        idx = item.primitive_index
        if idx is not None and idx in old_to_new:
            staged = copy.copy(item)
            staged.primitive_index = old_to_new[idx]
            kept.append(staged)
    if not kept:
        return (None, None, [])
    raw = b"".join(item.serialize_record() for item in kept)
    return (struct.pack("<I", len(kept)), raw, kept)


def _plan_corner_radius_chamfer(
    footprint: AltiumPcbFootprint,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, list[AltiumPcbCornerRadiusChamfer]]:
    if footprint.raw_corner_radius_chamfer is not None:
        return _plan_raw_corner_radius(
            footprint.raw_corner_radius_chamfer, old_order, old_to_new
        )
    return _plan_typed_corner_radius(footprint.corner_radius_chamfer, old_to_new)


def _plan_raw_corner_radius(
    raw: bytes,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, list[AltiumPcbCornerRadiusChamfer]]:
    _, raw_payloads = _parse_prefixed_stream_frames(raw, "CornerRadiusChamfer")
    payloads: list[bytes] = []
    records: list[AltiumPcbCornerRadiusChamfer] = []
    for payload in raw_payloads:
        fields = _parse_payload_fields(payload)
        old_idx = _parse_float_index(fields.get(b"PRIMITIVEINDEX"))
        if old_idx is None:
            raise ValueError("CornerRadiusChamfer PRIMITIVEINDEX is missing")
        _check_kind_matches(old_order, old_idx, 2)
        if old_idx in old_to_new:
            patched = _maybe_patch_index(payload, old_idx, old_to_new[old_idx])
            payloads.append(patched)
            records.append(AltiumPcbCornerRadiusChamfer.from_payload(patched))
    if not payloads:
        return (None, [])
    rebuilt = struct.pack(
        "<I", len(payloads)
    ) + serialize_pcb_length_prefixed_property_records(payloads)
    return (rebuilt, records)


def _plan_typed_corner_radius(
    existing: Sequence[AltiumPcbCornerRadiusChamfer],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, list[AltiumPcbCornerRadiusChamfer]]:
    if not existing:
        return (None, [])
    kept_records: list[AltiumPcbCornerRadiusChamfer] = []
    for record in existing:
        old_idx = record.primitive_index
        if old_idx is None or old_idx not in old_to_new:
            continue
        new_idx = old_to_new[old_idx]
        staged = copy.copy(record)
        staged.properties = dict(record.properties)
        if new_idx != old_idx:
            staged.primitive_index = new_idx
            staged.properties["PRIMITIVEINDEX"] = str(new_idx)
            if staged.raw_record_payload is not None:
                staged.raw_record_payload = _patch_payload_field(
                    staged.raw_record_payload,
                    b"PRIMITIVEINDEX",
                    str(new_idx).encode("ascii"),
                )
        kept_records.append(staged)
    if not kept_records:
        return (None, [])
    return (
        serialize_corner_radius_chamfer_footprint_stream(kept_records),
        kept_records,
    )


def _plan_via_structures(
    footprint: AltiumPcbFootprint,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> tuple[bytes | None, bytes | None, bool]:
    raw_links = footprint.raw_via_structures
    raw_mgr = footprint.raw_via_structure_manager
    if raw_links is None and raw_mgr is None:
        return (None, None, False)
    if raw_links is None or raw_mgr is None:
        raise ValueError("ViaStructures and ViaStructureManager must both be present")
    mgr_declared, _ = _parse_prefixed_stream_frames(raw_mgr, "ViaStructureManager")
    _, link_payloads = _parse_prefixed_stream_frames(raw_links, "ViaStructures")
    payloads: list[bytes] = []
    for payload in link_payloads:
        patched = _filter_via_link_row(payload, mgr_declared, old_order, old_to_new)
        if patched is not None:
            payloads.append(patched)
    if not payloads:
        return (None, None, True)
    rebuilt_links = struct.pack(
        "<I", len(payloads)
    ) + serialize_pcb_length_prefixed_property_records(payloads)
    return (raw_mgr, rebuilt_links, True)


def _filter_via_link_row(
    payload: bytes,
    mgr_declared: int,
    old_order: Sequence[object],
    old_to_new: Mapping[int, int],
) -> bytes | None:
    fields = _parse_payload_fields(payload)
    old_idx = _parse_float_index(fields.get(b"PRIMITIVEINDEX"))
    struct_idx = _parse_float_index(fields.get(b"VIASTRUCTUREINDEX"))
    if old_idx is None or struct_idx is None or struct_idx >= mgr_declared:
        raise ValueError("ViaStructure link address is invalid")
    _check_kind_matches(old_order, old_idx, 3)
    if old_idx not in old_to_new:
        return None
    return _maybe_patch_index(payload, old_idx, old_to_new[old_idx])


def _consumed_length(frames: Sequence[tuple[bytes, Mapping[str, str]]]) -> int:
    return sum(4 + len(payload) for payload, _ in frames)


def _parse_int_field(raw: bytes | None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return None
    return value if value >= 0 else None


def _commit_primitive_lists(
    footprint: AltiumPcbFootprint,
    new_order: list[object],
    removed_ids: set[int],
) -> None:
    footprint._record_order = new_order
    for attr in _TYPED_LIST_ATTRS:
        items = getattr(footprint, attr)
        setattr(footprint, attr, [obj for obj in items if id(obj) not in removed_ids])


def _validate_raw_widestrings_framing(raw: bytes) -> None:
    if len(raw) < 4:
        raise ValueError("WideStrings stream is truncated")
    declared = struct.unpack_from("<I", raw, 0)[0]
    if 4 + declared != len(raw):
        raise ValueError("WideStrings block length does not match stream size")


def _plan_widestrings_compaction(
    footprint: AltiumPcbFootprint,
    new_order: Sequence[object],
    removed_texts: bool,
    library: AltiumPcbLib | None,
) -> tuple[list[tuple[AltiumPcbText, int]], bytes | None, list[str]] | None:
    has_raw = footprint.raw_widestrings is not None
    has_builder = library is not None and library._authoring_builder is not None
    if not removed_texts or (not has_raw and not has_builder):
        return None
    from .altium_pcblib import (
        _parse_pcblib_widestrings_with_extras,
        encode_pcblib_widestrings,
    )

    table: dict[int, str] = {}
    extras: list[str] = []
    if footprint.raw_widestrings is not None:
        _validate_raw_widestrings_framing(footprint.raw_widestrings)
        table, extras = _parse_pcblib_widestrings_with_extras(footprint.raw_widestrings)
    surviving_texts = [obj for obj in new_order if isinstance(obj, AltiumPcbText)]
    updates, new_table = _build_widestring_updates(surviving_texts, table, has_raw)
    rebuilt_raw = (
        encode_pcblib_widestrings(new_table, extra_pairs=extras) if has_raw else None
    )
    return (updates, rebuilt_raw, extras)


def _build_widestring_updates(
    surviving_texts: Sequence[AltiumPcbText],
    table: Mapping[int, str],
    has_raw: bool,
) -> tuple[list[tuple[AltiumPcbText, int]], dict[int, str]]:
    updates: list[tuple[AltiumPcbText, int]] = []
    new_table: dict[int, str] = {}
    for new_idx, text in enumerate(surviving_texts):
        if (
            has_raw
            and text._original_sr1_len is not None
            and text._original_sr1_len < 119
        ):
            raise ValueError("WideStrings compaction requires full Text subrecord")
        old_idx = text.widestring_index
        content = (
            table[int(old_idx)]
            if old_idx is not None and int(old_idx) in table
            else (text.text_content or "")
        )
        updates.append((text, new_idx))
        new_table[new_idx] = content
    return updates, new_table


def _commit_widestrings_plan(
    footprint: AltiumPcbFootprint,
    plan: tuple[list[tuple[AltiumPcbText, int]], bytes | None, list[str]] | None,
) -> None:
    if plan is None:
        return
    updates, rebuilt_raw, _ = plan
    for text, new_idx in updates:
        _apply_text_widestring_index(text, new_idx)
    if rebuilt_raw is not None:
        footprint.raw_widestrings = rebuilt_raw


def _apply_text_widestring_index(text: AltiumPcbText, new_idx: int) -> None:
    raw = text._raw_binary
    cached_sig = getattr(text, "_raw_binary_signature", None)
    sr1_len = (
        struct.unpack_from("<I", raw, 1)[0] if raw is not None and len(raw) >= 5 else 0
    )
    can_patch_raw = (
        raw is not None
        and len(raw) >= 124
        and sr1_len >= 119
        and 5 + sr1_len <= len(raw)
        and cached_sig is not None
        and cached_sig == text._state_signature()
    )
    text.widestring_index = new_idx
    if can_patch_raw and raw is not None:
        patched = bytearray(raw)
        patched[120:124] = struct.pack("<I", new_idx)
        text._raw_binary = bytes(patched)
        text._raw_binary_signature = text._state_signature()


def _commit_data_and_header(footprint: AltiumPcbFootprint) -> None:
    footprint.raw_data = footprint.serialize_data_stream()
    if footprint.raw_header is not None:
        footprint.raw_header = struct.pack("<I", len(footprint._record_order))


def _commit_guid_plan(
    footprint: AltiumPcbFootprint,
    plan: tuple[bytes | None, bytes | None],
) -> None:
    header, data = plan
    footprint.raw_primitive_guids_header = header
    footprint.raw_primitive_guids = data


def _commit_uid_plan(
    footprint: AltiumPcbFootprint,
    plan: tuple[bytes | None, bytes | None],
) -> None:
    header, data = plan
    footprint.raw_uniqueid_info_header = header
    footprint.raw_uniqueid_info = data


def _commit_epi_plan(
    footprint: AltiumPcbFootprint,
    plan: tuple[
        bytes | None, bytes | None, list[AltiumPcbExtendedPrimitiveInformation]
    ],
) -> None:
    header, data, typed = plan
    footprint.raw_extended_primitive_info_header = header
    footprint.raw_extended_primitive_info = data
    footprint.extended_primitive_information = typed


def _commit_crc_plan(
    footprint: AltiumPcbFootprint,
    plan: tuple[bytes | None, list[AltiumPcbCornerRadiusChamfer]],
) -> None:
    raw, records = plan
    footprint.raw_corner_radius_chamfer = raw
    footprint.corner_radius_chamfer = records


def _commit_via_plan(
    footprint: AltiumPcbFootprint,
    plan: tuple[bytes | None, bytes | None, bool],
) -> None:
    raw_mgr, raw_links, updated = plan
    if not updated:
        return
    footprint.raw_via_structure_manager = raw_mgr
    footprint.raw_via_structures = raw_links
    if raw_mgr is None or raw_links is None:
        footprint.via_structures = []
        footprint.via_structure_links = []
        footprint._via_structure_signature = None
        return
    from .altium_pcb_via_structure import (
        attach_via_structures_to_vias,
        parse_via_structure_links_stream,
        parse_via_structure_manager_stream,
    )
    from .altium_pcblib import _via_structure_signature

    structures = tuple(parse_via_structure_manager_stream(raw_mgr[4:]))
    links = tuple(parse_via_structure_links_stream(raw_links[4:]))
    footprint.via_structures = list(structures)
    footprint.via_structure_links = list(links)
    attach_via_structures_to_vias(
        footprint.vias,
        structures,
        links,
        primitive_records=footprint._record_order,
    )
    footprint._via_structure_signature = _via_structure_signature(footprint)


def _validate_toc_streams(
    library: AltiumPcbLib,
) -> Sequence[tuple[bytes, Mapping[str, str]]] | None:
    raw_data = library.raw_component_params_toc_data
    if raw_data is None:
        return None
    if (
        library.raw_component_params_toc_header is not None
        and len(library.raw_component_params_toc_header) != 4
    ):
        raise ValueError("ComponentParamsTOC Header must be 4 bytes")
    frames = iter_pcb_length_prefixed_property_records(raw_data)
    if _consumed_length(frames) != len(raw_data):
        raise ValueError("ComponentParamsTOC Data framing is truncated")
    return frames


def _plan_library_toc_pad_count(
    library: AltiumPcbLib | None,
    footprint: AltiumPcbFootprint,
    new_order: Sequence[object],
    removed_pads: bool,
) -> bytes | None:
    if library is None or not removed_pads:
        return None
    frames = _validate_toc_streams(library)
    if frames is None:
        return None
    fp_index = next(
        (idx for idx, fp in enumerate(library.footprints) if fp is footprint),
        None,
    )
    if fp_index is None:
        return None
    new_pad_count = sum(1 for obj in new_order if isinstance(obj, AltiumPcbPad))
    if len(frames) == 1 and len(library.footprints) >= 1:
        updated = _patch_multiline_toc_record(
            frames[0][0], fp_index, footprint.name, new_pad_count
        )
        return struct.pack("<I", len(updated)) + updated
    return _patch_multi_record_toc(
        frames, len(library.footprints), fp_index, footprint.name, new_pad_count
    )


def _patch_multi_record_toc(
    frames: Sequence[tuple[bytes, Mapping[str, str]]],
    footprint_count: int,
    fp_index: int,
    footprint_name: str,
    new_pad_count: int,
) -> bytes:
    folded = footprint_name.casefold()
    out = bytearray()
    for idx, (payload, _) in enumerate(frames):
        is_target = (
            idx == fp_index
            if len(frames) == footprint_count
            else PcbLibComponentParamsTocEntry.from_bytes(payload).name.casefold()
            == folded
        )
        new_payload = (
            _patch_single_toc_payload(payload, new_pad_count) if is_target else payload
        )
        out.extend(struct.pack("<I", len(new_payload)))
        out.extend(new_payload)
    return bytes(out)


def _patch_single_toc_payload(payload: bytes, new_pad_count: int) -> bytes:
    trailing_nul = payload.endswith(b"\x00")
    text = decode_pcb_ansi(payload[:-1] if trailing_nul else payload)
    updated = _replace_pad_count_in_line(text, new_pad_count)
    rebuilt = encode_pcb_ansi(updated)
    return rebuilt + (b"\x00" if trailing_nul else b"")


def _patch_multiline_toc_record(
    payload: bytes,
    fp_index: int,
    footprint_name: str,
    new_pad_count: int,
) -> bytes:
    trailing_nul = payload.endswith(b"\x00")
    text = decode_pcb_ansi(payload[:-1] if trailing_nul else payload)
    lines = text.splitlines(keepends=True)
    target_line = _find_toc_line(lines, fp_index, footprint_name)
    if target_line is not None:
        lines[target_line] = _replace_pad_count_in_line(
            lines[target_line], new_pad_count
        )
    rebuilt = encode_pcb_ansi("".join(lines))
    return rebuilt + (b"\x00" if trailing_nul else b"")


def _find_toc_line(lines: Sequence[str], fp_index: int, name: str) -> int | None:
    for idx, line in enumerate(lines):
        for part in line.rstrip("\r\n").split("|"):
            if "=" not in part:
                continue
            key, val = part.split("=", 1)
            if key.strip().casefold() == "name" and val == name:
                return idx
    return fp_index if fp_index < len(lines) else None


def _replace_pad_count_in_line(line: str, new_pad_count: int) -> str:
    stripped = line.rstrip("\r\n")
    ending = line[len(stripped) :]
    parts = stripped.split("|")
    for idx, part in enumerate(parts):
        if "=" not in part:
            continue
        key, _ = part.split("=", 1)
        if key.strip().casefold() == "pad count":
            parts[idx] = f"{key}={new_pad_count}"
            break
    return "|".join(parts) + ending


def _normalize_model_id(raw: object) -> str:
    text = str(raw or "").strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1].strip()
    return text.upper()


def _body_model_ref(body: AltiumPcbComponentBody) -> tuple[str, int] | None:
    model_id = _normalize_model_id(getattr(body, "model_id", ""))
    if not model_id:
        return None
    checksum = int(getattr(body, "model_checksum", 0) or 0) & 0xFFFFFFFF
    return (model_id, checksum)


def _model_entry_matches(
    entry_id: str,
    entry_checksum: int,
    ref: tuple[str, int],
) -> bool:
    ref_id, ref_checksum = ref
    if entry_id != ref_id:
        return False
    return ref_checksum == 0 or entry_checksum == ref_checksum


def _validate_model_catalog_pair(
    raw_header: bytes | None,
    raw_data: bytes | None,
    label: str,
) -> None:
    if raw_header is None and raw_data is None:
        return
    if raw_header is None or raw_data is None:
        raise ValueError(f"{label} Header and Data must both be present")
    if len(raw_header) != 4:
        raise ValueError(f"{label} Header must be 4 bytes")
    declared = struct.unpack("<I", raw_header)[0]
    frames = iter_pcb_length_prefixed_property_records(raw_data)
    if _consumed_length(frames) != len(raw_data) or declared != len(frames):
        raise ValueError(f"{label} Header count differs from metadata rows")


def _validate_library_model_catalogs(
    library: AltiumPcbLib | None,
    removed_bodies: Sequence[AltiumPcbComponentBody],
) -> None:
    if library is None or not removed_bodies:
        return
    if not any(_body_model_ref(body) is not None for body in removed_bodies):
        return
    _validate_model_catalog_pair(
        library.raw_models_header, library.raw_models_data, "Library/Models"
    )
    _validate_model_catalog_pair(
        library.raw_models_noembed_header,
        library.raw_models_noembed_data,
        "Library/ModelsNoEmbed",
    )


def _prune_library_models(
    library: AltiumPcbLib,
    removed_bodies: Sequence[AltiumPcbComponentBody],
) -> None:
    removed_refs = [
        ref for body in removed_bodies if (ref := _body_model_ref(body)) is not None
    ]
    if not removed_refs:
        return
    surviving_refs: list[tuple[str, int]] = []
    for fp in library.footprints:
        for body in fp.component_bodies:
            ref = _body_model_ref(body)
            if ref is not None:
                surviving_refs.append(ref)

    _prune_embedded_model_streams(library, removed_refs, surviving_refs)
    _prune_noembed_model_streams(library, removed_refs, surviving_refs)
    _prune_builder_models_if_active(library, removed_refs, surviving_refs)


def _should_keep_model_payload(
    payload: bytes,
    removed_refs: Sequence[tuple[str, int]],
    surviving_refs: Sequence[tuple[str, int]],
) -> bool:
    fields = _parse_payload_fields(payload)
    entry_id = _normalize_model_id(
        decode_pcb_ansi(fields[b"ID"]) if b"ID" in fields else ""
    )
    if not entry_id:
        return True
    checksum_raw = fields.get(b"CHECKSUM", b"0")
    try:
        entry_checksum = int(checksum_raw.decode("ascii").strip()) & 0xFFFFFFFF
    except (UnicodeDecodeError, ValueError):
        entry_checksum = 0
    if not any(
        _model_entry_matches(entry_id, entry_checksum, ref) for ref in removed_refs
    ):
        return True
    return any(
        _model_entry_matches(entry_id, entry_checksum, ref) for ref in surviving_refs
    )


def _prune_embedded_model_streams(
    library: AltiumPcbLib,
    removed_refs: Sequence[tuple[str, int]],
    surviving_refs: Sequence[tuple[str, int]],
) -> None:
    raw_data = library.raw_models_data
    if raw_data is None:
        return
    frames = iter_pcb_length_prefixed_property_records(raw_data)
    kept_indices = [
        idx
        for idx, (payload, _) in enumerate(frames)
        if _should_keep_model_payload(payload, removed_refs, surviving_refs)
    ]
    if len(kept_indices) == len(frames):
        return
    kept_payloads = [frames[idx][0] for idx in kept_indices]
    library.raw_models_header = struct.pack("<I", len(kept_indices))
    library.raw_models_data = serialize_pcb_length_prefixed_property_records(
        kept_payloads
    )
    new_raw_models: dict[int, bytes] = {}
    for new_idx, old_idx in enumerate(kept_indices):
        if old_idx in library.raw_models:
            new_raw_models[new_idx] = library.raw_models[old_idx]
    library.raw_models = new_raw_models
    library.models_3d = {
        f"model_{num}": payload for num, payload in new_raw_models.items()
    }


def _prune_noembed_model_streams(
    library: AltiumPcbLib,
    removed_refs: Sequence[tuple[str, int]],
    surviving_refs: Sequence[tuple[str, int]],
) -> None:
    raw_data = library.raw_models_noembed_data
    if raw_data is None:
        return
    frames = iter_pcb_length_prefixed_property_records(raw_data)
    kept_payloads = [
        payload
        for payload, _ in frames
        if _should_keep_model_payload(payload, removed_refs, surviving_refs)
    ]
    if len(kept_payloads) == len(frames):
        return
    new_header = struct.pack("<I", len(kept_payloads))
    new_data = serialize_pcb_length_prefixed_property_records(kept_payloads)
    library.raw_models_noembed_header = new_header
    library.raw_models_noembed_data = new_data
    builder = library._authoring_builder
    if builder is not None:
        builder.profile = replace(
            builder.profile,
            source_models_noembed_header=new_header,
            source_models_noembed_data=new_data,
        )


def _prune_builder_models_if_active(
    library: AltiumPcbLib,
    removed_refs: Sequence[tuple[str, int]],
    surviving_refs: Sequence[tuple[str, int]],
) -> None:
    builder = library._authoring_builder
    if builder is None:
        return
    kept = []
    for spec in builder._embedded_models:
        entry_id = _normalize_model_id(getattr(spec.model, "id", ""))
        entry_checksum = int(getattr(spec.model, "checksum", 0) or 0) & 0xFFFFFFFF
        hit_removed = any(
            _model_entry_matches(entry_id, entry_checksum, ref) for ref in removed_refs
        )
        if hit_removed and not any(
            _model_entry_matches(entry_id, entry_checksum, ref)
            for ref in surviving_refs
        ):
            continue
        kept.append(spec)
    builder._embedded_models = kept


def _filter_dict_by_removed_ids(
    mapping: Mapping[object, str],
    removed_ids: set[int],
) -> dict[object, str]:
    return {key: value for key, value in mapping.items() if id(key) not in removed_ids}


def _sync_authoring_builder_spec(
    library: AltiumPcbLib,
    footprint: AltiumPcbFootprint,
    removed_ids: set[int],
    *,
    ws_plan: tuple[list[tuple[AltiumPcbText, int]], bytes | None, list[str]] | None,
    removed_texts: bool,
) -> None:
    builder = library._authoring_builder
    if builder is None:
        return
    spec = next((s for s in builder._footprints if s.footprint is footprint), None)
    if spec is None:
        return
    _sync_spec_preserved_streams(spec, footprint, removed_ids)
    if removed_texts:
        spec.widestrings = {
            idx: text.text_content or "" for idx, text in enumerate(footprint.texts)
        }
        if ws_plan is not None and ws_plan[2]:
            spec.widestrings_extra_pairs = list(ws_plan[2])


def _sync_spec_preserved_streams(
    spec: object,
    footprint: AltiumPcbFootprint,
    removed_ids: set[int],
) -> None:
    guids = getattr(spec, "primitive_guids")
    setattr(
        spec,
        "primitive_guids",
        {prim: guid for prim, guid in guids.items() if id(prim) not in removed_ids},
    )
    setattr(
        spec,
        "primitive_unique_ids",
        _filter_dict_by_removed_ids(getattr(spec, "primitive_unique_ids"), removed_ids),
    )
    setattr(spec, "preserved_primitive_guids", footprint.raw_primitive_guids)
    setattr(
        spec, "preserved_primitive_guids_header", footprint.raw_primitive_guids_header
    )
    setattr(spec, "preserved_uniqueid_info", footprint.raw_uniqueid_info)
    setattr(spec, "preserved_uniqueid_info_header", footprint.raw_uniqueid_info_header)
