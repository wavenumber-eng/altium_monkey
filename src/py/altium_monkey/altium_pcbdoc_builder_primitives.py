"""Shared Track, Arc, and Fill codecs and source-free record factories.

PcbDoc and PcbLib adapters use the same authored-record construction here;
container-specific ownership, registration, and companions remain outside.
"""

from __future__ import annotations

import math
import uuid
from typing import Sequence

from .altium_pcb_layer_ref import (
    PcbLayerRegistry,
    PcbLayerLike,
    _coerce_pcb_authoring_layer_storage,
)
from .altium_pcb_stream_helpers import read_binary_record_stream
from .altium_record_pcb__arc import AltiumPcbArc
from .altium_record_pcb__fill import AltiumPcbFill
from .altium_record_pcb__track import AltiumPcbTrack
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer


def parse_track_stream(data: bytes) -> tuple[AltiumPcbTrack, ...]:
    """
    Parse `Tracks6/Data` into TRACK objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbTrack))


def build_track_stream(tracks: Sequence[AltiumPcbTrack]) -> bytes:
    """
    Serialize TRACK objects back into `Tracks6/Data`.
    """
    return b"".join(track.serialize_to_binary() for track in tracks)


def parse_arc_stream(data: bytes) -> tuple[AltiumPcbArc, ...]:
    """
    Parse `Arcs6/Data` into ARC objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbArc))


def build_arc_stream(arcs: Sequence[AltiumPcbArc]) -> bytes:
    """
    Serialize ARC objects back into `Arcs6/Data`.
    """
    return b"".join(arc.serialize_to_binary() for arc in arcs)


def parse_fill_stream(data: bytes) -> tuple[AltiumPcbFill, ...]:
    """
    Parse `Fills6/Data` into FILL objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbFill))


def build_fill_stream(fills: Sequence[AltiumPcbFill]) -> bytes:
    """
    Serialize FILL objects back into `Fills6/Data`.
    """
    return b"".join(fill.serialize_to_binary() for fill in fills)


def coerce_legacy_layer_id(layer: PcbLayerLike) -> int:
    """
    Resolve a public builder layer input into the legacy/TV6 PCB layer ID.

    Raw integer input is legacy-only. V7-only references are accepted only when
    the authoring projection is explicitly supported.
    """
    return _coerce_pcb_authoring_layer_storage(layer).legacy_layer_id


def build_authored_track(
    *,
    start_mils: tuple[float, float],
    end_mils: tuple[float, float],
    width_mils: float,
    layer: PcbLayerLike = PcbLayer.TOP,
    registry: PcbLayerRegistry | None = None,
    v7_layer_id: int | None = None,
    solder_mask_expansion_mils: float | None = None,
    paste_mask_expansion_mils: float | None = None,
) -> AltiumPcbTrack:
    """
    Create a modern authored TRACK record from first principles.
    """
    layer_storage = _coerce_pcb_authoring_layer_storage(
        layer,
        explicit_v7_saved_layer_id=v7_layer_id,
        registry=registry,
    )
    track = AltiumPcbTrack()
    track.polygon_index = PCB_UNLINKED_INDEX
    track.layer = layer_storage.legacy_layer_id
    track.start_x = _mil_to_internal_units(start_mils[0])
    track.start_y = _mil_to_internal_units(start_mils[1])
    track.end_x = _mil_to_internal_units(end_mils[0])
    track.end_y = _mil_to_internal_units(end_mils[1])
    track.width = _authored_copper_width(width_mils)
    if solder_mask_expansion_mils is not None:
        track.solder_mask_expansion = _mil_to_internal_units(solder_mask_expansion_mils)
    if paste_mask_expansion_mils is not None:
        track.paste_mask_expansion = _mil_to_internal_units(paste_mask_expansion_mils)
    track.v7_layer_id = layer_storage.v7_saved_layer_id
    track._original_content_len = 49
    return track


def make_authored_track_guid(track: AltiumPcbTrack, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored TRACK.
    """
    seed = (
        "pcbdoc-builder-track|"
        f"{ordinal}|{track.layer}|{track.start_x}|{track.start_y}|"
        f"{track.end_x}|{track.end_y}|{track.width}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)


def build_authored_arc(
    *,
    center_mils: tuple[float, float],
    radius_mils: float,
    start_angle: float,
    end_angle: float,
    width_mils: float,
    layer: PcbLayerLike = PcbLayer.TOP,
    registry: PcbLayerRegistry | None = None,
    v7_layer_id: int | None = None,
    solder_mask_expansion_mils: float | None = None,
    paste_mask_expansion_mils: float | None = None,
) -> AltiumPcbArc:
    """
    Create a modern authored ARC record from first principles.
    """
    layer_storage = _coerce_pcb_authoring_layer_storage(
        layer,
        explicit_v7_saved_layer_id=v7_layer_id,
        registry=registry,
    )
    arc = AltiumPcbArc()
    arc.polygon_index = PCB_UNLINKED_INDEX
    arc.layer = layer_storage.legacy_layer_id
    arc.center_x = _mil_to_internal_units(center_mils[0])
    arc.center_y = _mil_to_internal_units(center_mils[1])
    arc.radius = _mil_to_internal_units(radius_mils)
    arc.start_angle = float(start_angle)
    arc.end_angle = float(end_angle)
    arc.width = _authored_copper_width(width_mils)
    if solder_mask_expansion_mils is not None:
        arc.solder_mask_expansion = _mil_to_internal_units(solder_mask_expansion_mils)
    if paste_mask_expansion_mils is not None:
        arc.paste_mask_expansion = _mil_to_internal_units(paste_mask_expansion_mils)
    arc.v7_layer_id = layer_storage.v7_saved_layer_id
    arc._original_content_len = 60
    return arc


def make_authored_arc_guid(arc: AltiumPcbArc, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored ARC.
    """
    seed = (
        "pcbdoc-builder-arc|"
        f"{ordinal}|{arc.layer}|{arc.center_x}|{arc.center_y}|{arc.radius}|"
        f"{arc.start_angle}|{arc.end_angle}|{arc.width}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)


def build_authored_fill(
    *,
    pos1_mils: tuple[float, float],
    pos2_mils: tuple[float, float],
    rotation_degrees: float = 0.0,
    layer: PcbLayerLike = PcbLayer.TOP,
    registry: PcbLayerRegistry | None = None,
    v7_layer_id: int | None = None,
    solder_mask_expansion_mils: float | None = None,
    paste_mask_expansion_mils: float | None = None,
) -> AltiumPcbFill:
    """
    Create a modern authored FILL record from first principles.
    """
    layer_storage = _coerce_pcb_authoring_layer_storage(
        layer,
        explicit_v7_saved_layer_id=v7_layer_id,
        registry=registry,
    )
    fill = AltiumPcbFill()
    fill.layer = layer_storage.legacy_layer_id
    fill.pos1_x = _mil_to_internal_units(pos1_mils[0])
    fill.pos1_y = _mil_to_internal_units(pos1_mils[1])
    fill.pos2_x = _mil_to_internal_units(pos2_mils[0])
    fill.pos2_y = _mil_to_internal_units(pos2_mils[1])
    fill.rotation = float(rotation_degrees)
    fill.net_index = None
    fill.component_index = None
    fill.polygon_index = PCB_UNLINKED_INDEX
    fill.union_index = 0xFFFFFFFF
    fill.user_routed = True
    fill.is_keepout = False
    fill.is_polygon_outline = False
    fill.solder_mask_expansion = (
        _mil_to_internal_units(solder_mask_expansion_mils)
        if solder_mask_expansion_mils is not None
        else 0
    )
    fill.paste_mask_expansion = (
        _mil_to_internal_units(paste_mask_expansion_mils)
        if paste_mask_expansion_mils is not None
        else 0
    )
    fill.keepout_restrictions = 0
    fill.v7_layer_id = layer_storage.v7_saved_layer_id
    fill._original_content_len = 50
    return fill


from .altium_pcb_stream_helpers import mil_to_internal_units as _mil_to_internal_units


def _authored_copper_width(width_mils: float) -> int:
    units = float(width_mils) * 10000.0
    if not math.isfinite(units) or units < 0:
        raise ValueError("Track/Arc width must be finite and nonnegative")
    width = int(round(units))
    # The record preserves unsigned bits, but Altium interprets width as signed.
    if width > 0x7FFFFFFF:
        raise ValueError("Track/Arc width exceeds Altium's signed 32-bit range")
    return width


def make_authored_fill_guid(fill: AltiumPcbFill, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored FILL.
    """
    seed = (
        "pcbdoc-builder-fill|"
        f"{ordinal}|{fill.layer}|{fill.pos1_x}|{fill.pos1_y}|"
        f"{fill.pos2_x}|{fill.pos2_y}|{fill.rotation}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)
