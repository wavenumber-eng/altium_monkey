"""
Helpers for composing PCB footprints together with embedded model payloads.

These helpers keep 3D model metadata and payload streams aligned when copying
footprints between PcbLib and PcbDoc builder flows.
"""

from __future__ import annotations

import copy
import logging
import math
import uuid
import zlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Iterable

from .altium_pcb_stream_helpers import read_binary_record_stream
from .altium_record_pcb__model import AltiumPcbModel

if TYPE_CHECKING:
    from .altium_pcblib import AltiumPcbFootprint
    from .altium_pcblib_builder import PcbLibBuilder


log = logging.getLogger(__name__)

ModelEntry = tuple[AltiumPcbModel, bytes]
ResolvedBodyModelEntry = tuple[object, AltiumPcbModel, bytes]


def _pose_angle(value: object) -> float | None:
    """
    A model or body rotation as a pose key; None when it is not a finite
    number, which forms no exact key and never raises
    (Appz #739). Altium's writer keeps a rotation three decimals cannot hold
    exactly, so the written pose is the value itself.
    """
    angle = float(value)  # type: ignore[arg-type]
    return angle if math.isfinite(angle) else None


def _pose_offset(value: object) -> int | None:
    """A model or body Z offset in internal units; None when not finite."""
    offset = float(value)  # type: ignore[arg-type]
    return int(round(offset)) if math.isfinite(offset) else None


def _entries_with_payloads(
    model_records: list[AltiumPcbModel],
    payload_for_index: Callable[[int], bytes | None],
) -> list[ModelEntry]:
    """
    Pair each model record with its stored payload and inflate it.

    A payload that is not zlib data makes Altium's Models section fail, so
    no embedded model is loaded; Altium never uses the stored bytes as the
    model (reader probe PY_MISC-020, runs
    20260928T215740-reader-probes-pcbdoc-rerun and
    20260928T215806-reader-probes-pcbdoc-models-fresh).
    """
    entries: list[ModelEntry] = []
    for index, model in enumerate(model_records):
        payload = payload_for_index(index)
        if payload is None:
            continue
        try:
            # A stream that ends early, such as one missing only its adler32,
            # inflates as far as it goes: Altium reads it (RS_PCBDOC-029 probe
            # run 20260928T215806-reader-probes-pcbdoc-models-fresh).
            model.embedded_data = zlib.decompressobj().decompress(payload)
        except zlib.error:
            log.warning("Models were not loaded: model %d is not zlib data", index)
            return []
        entries.append((model, payload))
    return entries


def parse_model_records_from_bytes(data: bytes | None) -> list[AltiumPcbModel]:
    if not data:
        return []
    # A model record that cannot be read ends the list with the records before
    # it; the edit never refuses the file (issue 134).
    return read_binary_record_stream(data, AltiumPcbModel)


def collect_pcblib_embedded_model_entries(
    raw_models_data: bytes | None,
    raw_models: dict[int, bytes],
) -> list[ModelEntry]:
    return _entries_with_payloads(
        parse_model_records_from_bytes(raw_models_data), raw_models.get
    )


def collect_pcbdoc_embedded_model_entries(
    raw_streams: dict[str, bytes],
    models: Iterable[AltiumPcbModel],
) -> list[ModelEntry]:
    models_data = raw_streams.get("Models/Data")
    model_records = (
        parse_model_records_from_bytes(models_data)
        if models_data
        else [model for model in models if model.is_embedded]
    )

    return _entries_with_payloads(
        model_records, lambda index: raw_streams.get(f"Models/{index}")
    )


def resolve_footprint_body_model_entries(
    footprint: "AltiumPcbFootprint",
    model_entries: list[ModelEntry],
) -> list[ResolvedBodyModelEntry]:
    entries_by_id: dict[
        str, list[tuple[tuple[str, float, float, float, int], AltiumPcbModel, bytes]]
    ] = {}
    for model, payload in model_entries:
        model_signature = (
            str(model.id).upper(),
            _pose_angle(model.rotation_x),
            _pose_angle(model.rotation_y),
            _pose_angle(model.rotation_z),
            _pose_offset(model.z_offset),
        )
        entries_by_id.setdefault(model_signature[0], []).append(
            (model_signature, model, payload)
        )

    resolved: list[ResolvedBodyModelEntry] = []
    for body in footprint.component_bodies:
        model_id = str(getattr(body, "model_id", "") or "").upper()
        if not model_id:
            continue

        desired_signature = (
            model_id,
            _pose_angle(getattr(body, "model_3d_rotx", 0.0)),
            _pose_angle(getattr(body, "model_3d_roty", 0.0)),
            _pose_angle(getattr(body, "model_3d_rotz", 0.0)),
            _pose_offset(getattr(body, "model_3d_dz", 0.0)),
        )
        candidates = entries_by_id.get(model_id, [])

        resolved_entry: tuple[AltiumPcbModel, bytes] | None = None
        for candidate_signature, model, payload in candidates:
            if candidate_signature == desired_signature:
                resolved_entry = (model, payload)
                break
        if resolved_entry is None and candidates:
            resolved_entry = (candidates[0][1], candidates[0][2])
        if resolved_entry is None:
            continue

        model, payload = resolved_entry
        if not str(getattr(body, "model_name", "") or "").strip("\x00"):
            body.model_name = str(getattr(model, "name", "") or "")
        saved_source = getattr(body, "properties", {}).get("MODEL.MODELSOURCE")
        model_source = str(getattr(model, "model_source", "") or "")
        # A body that saved no source (it reads MODEL_SOURCE_DEFAULT) or an
        # empty one takes its catalog entry's source, when that has one. A
        # saved source, including an explicit "Undefined", is the body's own.
        if (
            saved_source is None or not str(saved_source).strip("\x00")
        ) and model_source.strip("\x00"):
            body.model_source = model_source + (
                "" if model_source.endswith("\x00") else "\x00"
            )
        if not getattr(body, "model_checksum", None):
            body.model_checksum = int(getattr(model, "checksum", 0)) & 0xFFFFFFFF
        body.model_is_embedded = bool(getattr(model, "is_embedded", True))

        resolved.append((body, model, payload))

    return resolved


def _existing_builder_model_state(
    builder: "PcbLibBuilder",
) -> tuple[dict[str, bytes], set[str]]:
    payloads_by_id: dict[str, bytes] = {}
    used_ids: set[str] = set()
    for spec in getattr(builder, "_embedded_models", ()):
        model_id = str(getattr(spec.model, "id", "") or "").upper()
        if model_id:
            used_ids.add(model_id)
            payloads_by_id.setdefault(model_id, bytes(spec.embedded_payload))
    return payloads_by_id, used_ids


def _allocate_non_colliding_model_id(used_ids: set[str]) -> str:
    while True:
        candidate = "{" + str(uuid.uuid4()).upper() + "}"
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate


def _rebind_body_model_id(body: object, new_model_id: str) -> None:
    if hasattr(body, "model_id"):
        setattr(body, "model_id", new_model_id)
    properties = getattr(body, "properties", None)
    if isinstance(properties, dict):
        for key in list(properties):
            if str(key).upper() == "MODELID":
                properties[key] = new_model_id
                break


def copy_footprint_with_models_into_builder(
    builder: "PcbLibBuilder",
    footprint: "AltiumPcbFootprint",
    model_entries: list[ModelEntry],
    *,
    seen_model_signatures: set[tuple] | None = None,
    remapped_ids: dict[tuple[str, bytes], str] | None = None,
    height: str | None = None,
    description: str | None = None,
    item_guid: str | None = None,
    revision_guid: str | None = None,
    copy_footprint: bool = True,
) -> "AltiumPcbFootprint":
    owned_footprint = copy.deepcopy(footprint) if copy_footprint else footprint
    resolved_entries = resolve_footprint_body_model_entries(
        owned_footprint, model_entries
    )
    existing_payloads_by_id, used_model_ids = _existing_builder_model_state(builder)
    shared_remapped_ids = remapped_ids if remapped_ids is not None else {}

    for body, model, payload in resolved_entries:
        raw_model_id = str(getattr(body, "model_id", "") or "").upper()
        payload_bytes = bytes(payload)
        effective_model_id = raw_model_id
        existing_payload = existing_payloads_by_id.get(raw_model_id)
        if existing_payload is not None and existing_payload != payload_bytes:
            remap_key = (raw_model_id, payload_bytes)
            effective_model_id = shared_remapped_ids.get(
                remap_key
            ) or _allocate_non_colliding_model_id(used_model_ids)
            shared_remapped_ids[remap_key] = effective_model_id
            _rebind_body_model_id(body, effective_model_id)
        rot_x = _pose_angle(getattr(body, "model_3d_rotx", 0.0))
        rot_y = _pose_angle(getattr(body, "model_3d_roty", 0.0))
        rot_z = _pose_angle(getattr(body, "model_3d_rotz", 0.0))
        z_off = _pose_offset(getattr(body, "model_3d_dz", 0.0))
        signature = (
            effective_model_id,
            rot_x,
            rot_y,
            rot_z,
            z_off,
            str(getattr(model, "name", "") or ""),
            str(getattr(model, "model_source", "") or ""),
            int(getattr(model, "checksum", 0)) & 0xFFFFFFFF,
            payload_bytes,
        )
        if seen_model_signatures is not None and signature in seen_model_signatures:
            continue
        if seen_model_signatures is not None:
            seen_model_signatures.add(signature)
        existing_payloads_by_id[effective_model_id] = payload_bytes
        used_model_ids.add(effective_model_id)
        builder.add_embedded_model(
            name=model.name,
            model_data=payload_bytes,
            model_id=effective_model_id or model.id,
            rotation_x_degrees=0.0 if rot_x is None else float(rot_x),
            rotation_y_degrees=0.0 if rot_y is None else float(rot_y),
            rotation_z_degrees=0.0 if rot_z is None else float(rot_z),
            z_offset_mil=0.0 if z_off is None else float(z_off) / 10000.0,
            checksum=int(model.checksum) & 0xFFFFFFFF,
            model_source=model.model_source,
            data_is_compressed=True,
        )

    return builder.add_existing_footprint(
        owned_footprint,
        height=height
        if height is not None
        else owned_footprint.parameters.get("HEIGHT", "0mil"),
        description=(
            description
            if description is not None
            else owned_footprint.parameters.get("DESCRIPTION", "")
        ),
        item_guid=item_guid
        if item_guid is not None
        else owned_footprint.parameters.get("ITEMGUID", ""),
        revision_guid=(
            revision_guid
            if revision_guid is not None
            else owned_footprint.parameters.get("REVISIONGUID", "")
        ),
        copy_footprint=False,
    )
