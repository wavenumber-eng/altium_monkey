"""Coordinated edits of retained ordinary and shape-based Region pairs."""

from __future__ import annotations

import copy
import math
import struct
from typing import TYPE_CHECKING
from uuid import UUID

from .altium_record_types import PCB_UNLINKED_INDEX
from .altium_pcb_enums import PcbGuidType
from .altium_pcb_region_authoring import mil_to_internal_units
from .altium_pcbdoc_builder import PcbDocPrimitiveGuidsData
from .altium_record_pcb__region import AltiumPcbRegion
from .altium_record_pcb__shapebased_region import AltiumPcbShapeBasedRegion

if TYPE_CHECKING:
    from .altium_pcbdoc import AltiumPcbDoc

_Region = AltiumPcbRegion | AltiumPcbShapeBasedRegion


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"Cannot translate Region: {message}")


def _checked_delta(value_mils: float) -> int:
    _require(math.isfinite(value_mils * 10000.0), "displacement must be finite")
    value = mil_to_internal_units(value_mils)
    _require(-(2**31) <= value < 2**31, "displacement exceeds signed 32-bit range")
    return value


def _checked_grid(value: float) -> int:
    _require(math.isfinite(value), "nonfinite geometry")
    quantized = round(value)
    _require(-(2**31) <= quantized < 2**31, "geometry exceeds signed 32-bit range")
    return quantized


def _require_header(document: AltiumPcbDoc, section: str, count: int) -> None:
    _require(
        document._raw_streams.get(f"{section}/Header") == struct.pack("<I", count),
        f"{section} Header must match its physical records",
    )


def _guid_indexes(
    document: AltiumPcbDoc,
) -> tuple[dict[int, UUID], dict[UUID, int]]:
    data = document._raw_streams.get("PrimitiveGuids/Data")
    _require(data is not None, "missing PrimitiveGuids/Data")
    table = PcbDocPrimitiveGuidsData.from_bytes(data or b"")
    _require_header(document, "PrimitiveGuids", table.record_count)
    counts: dict[int, int] = {
        PcbGuidType.REGION: len(document.regions),
        PcbGuidType.SHAPEBASED_REGION: len(document.shapebased_regions),
    }
    by_index: dict[int, dict[int, UUID]] = {kind: {} for kind in counts}
    by_guid: dict[int, dict[UUID, int]] = {kind: {} for kind in counts}
    for row in table.records:
        if row.type_id not in counts:
            continue
        _require(0 <= row.index < counts[row.type_id], "GUID index is out of range")
        _require(row.guid.int != 0, "zero Region GUID")
        _require(row.index not in by_index[row.type_id], "duplicate Region GUID index")
        _require(row.guid not in by_guid[row.type_id], "ambiguous Region GUID")
        by_index[row.type_id][row.index] = row.guid
        by_guid[row.type_id][row.guid] = row.index
    return by_index[PcbGuidType.REGION], by_guid[PcbGuidType.SHAPEBASED_REGION]


def _clean_frame(region: _Region) -> bytes:
    frame = region._raw_binary
    _require(frame is not None, "selected primitive has no retained source frame")
    assert frame is not None
    _require(
        region._raw_binary_signature == region._state_signature(),
        "selected primitive already has uncommitted field edits",
    )
    _require(len(frame) >= 23, "incomplete selected frame")
    _require(
        struct.unpack_from("<I", frame, 1)[0] == len(frame) - 5, "invalid frame length"
    )
    # The legacy shape cache does not include this public ownership flag.
    _require(
        region.is_polygon_outline == bool(frame[6] & 2),
        "changed outline ownership flag",
    )
    _require(frame[7] == 0, "secondary flag generation is not supported")
    return frame


def _require_placed_region(region: _Region, frame: bytes) -> None:
    _require_contour_framing(frame, isinstance(region, AltiumPcbShapeBasedRegion))
    _require_source_properties(frame)
    _require(
        int(region.kind) == 0 and not region.is_shapebased,
        "only placed copper Regions are supported",
    )
    _require(
        not region.is_polygon_outline and not region.is_keepout,
        "outline/keepout ownership is not supported",
    )
    _require(
        region.polygon_index == PCB_UNLINKED_INDEX
        and region.component_index in (None, PCB_UNLINKED_INDEX),
        "polygon/component-owned geometry is not supported",
    )
    _require(
        region.union_index == 0
        and struct.unpack_from("<I", frame, 14)[0] in (0, 0xFFFFFFFF),
        "union-owned geometry is not supported",
    )
    _require(
        not any(key.strip().upper() == "PADINDEX" for key in region.properties),
        "custom-pad geometry is not supported",
    )
    _require(
        region.properties.get("ISBOARDCUTOUT", "FALSE").upper() != "TRUE",
        "board cutouts are not supported",
    )
    decoded = type(region)()
    _require(
        decoded.parse_from_binary(frame) == len(frame),
        "opaque shape suffix is not supported",
    )
    if isinstance(region, AltiumPcbRegion):
        _require(not region._trailing_data, "opaque Region tail is not supported")


def _contour_end(frame: bytes, offset: int, stride: int, closing: int = 0) -> int:
    _require(offset + 4 <= len(frame), "missing contour count")
    count = struct.unpack_from("<I", frame, offset)[0] + closing
    end = offset + 4 + count * stride
    _require(end <= len(frame), "truncated contour vertices")
    return end


def _require_contour_framing(frame: bytes, shape: bool) -> None:
    _require(len(frame) >= 27, "missing property length")
    offset = 27 + struct.unpack_from("<I", frame, 23)[0]
    _require(offset <= len(frame), "truncated properties")
    if shape and not frame[27:offset].endswith(b"\0"):
        offset += int(frame[offset : offset + 1] == b"\0")
    offset = _contour_end(frame, offset, 37 if shape else 16, int(shape))
    for _ in range(struct.unpack_from("<H", frame, 19)[0]):
        offset = _contour_end(frame, offset, 16)
    _require(offset == len(frame), "opaque Region suffix is not supported")


def _is_zero_property(value: bytes) -> bool:
    value = value.strip().upper().removesuffix(b"MIL")
    try:
        return float(value) == 0.0
    except ValueError:
        return False


def _require_source_properties(frame: bytes) -> None:
    end = 27 + struct.unpack_from("<I", frame, 23)[0]
    for item in frame[27:end].rstrip(b"\0").split(b"|"):
        key, separator, value = item.partition(b"=")
        if not separator:
            continue
        key = key.strip().upper()
        _require(key not in (b"PADINDEX", b"LAYERSTACKID"), "pad/stack ownership")
        if key in (b"KIND", b"UNIONINDEX", b"CAVITYHEIGHT"):
            _require(_is_zero_property(value), "nonzero or invalid Region ownership")
        if key in (b"ISSHAPEBASED", b"ISBOARDCUTOUT"):
            _require(value.strip().upper() == b"FALSE", "non-placed Region ownership")


def _require_pair_links(
    ordinary: AltiumPcbRegion, shape: AltiumPcbShapeBasedRegion
) -> None:
    _require(ordinary.layer_ref() == shape.layer_ref(), "companion layer mismatch")
    _require(
        (ordinary.net_index if ordinary.net_index is not None else PCB_UNLINKED_INDEX)
        == shape.net_index,
        "companion Net mismatch",
    )
    _require(
        ordinary.subpoly_index == shape.subpoly_index, "companion subpolygon mismatch"
    )
    _require(ordinary.is_locked == shape.is_locked, "companion lock mismatch")


def _grid_point(x: float, y: float) -> tuple[int, int]:
    return _checked_grid(x), _checked_grid(y)


def _require_pair_geometry(
    ordinary: AltiumPcbRegion, shape: AltiumPcbShapeBasedRegion
) -> None:
    outline = ordinary.outline_vertices
    _require(
        len(outline) >= 3 and len(shape.outline) == len(outline) + 1,
        "outline count mismatch",
    )
    _require(
        not any(vertex.is_round for vertex in shape.outline),
        "analytic contours are not supported",
    )
    logical = [_grid_point(vertex.x_raw, vertex.y_raw) for vertex in outline]
    physical = [_grid_point(vertex.x, vertex.y) for vertex in shape.outline]
    _require(physical == logical + logical[:1], "companion outline mismatch")
    _require(
        len(ordinary.hole_vertices) == len(shape.holes), "companion hole count mismatch"
    )
    for logical_hole, physical_hole in zip(ordinary.hole_vertices, shape.holes):
        _require(len(logical_hole) >= 3, "degenerate hole contour")
        logical_points = [(vertex.x_raw, vertex.y_raw) for vertex in logical_hole]
        physical_points = [(vertex.x, vertex.y) for vertex in physical_hole]
        for x, y in logical_points:
            _grid_point(x, y)
        _require(logical_points == physical_points, "companion hole mismatch")


def _translated_coordinate(value: float, delta: int) -> float:
    return value + delta if delta else value


def _stage_geometry(
    ordinary: AltiumPcbRegion, shape: AltiumPcbShapeBasedRegion, dx: int, dy: int
) -> tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]:
    logical, physical = copy.deepcopy(ordinary), copy.deepcopy(shape)
    for contour in [logical.outline_vertices, *logical.hole_vertices]:
        for vertex in contour:
            vertex.x_raw = _translated_coordinate(vertex.x_raw, dx)
            vertex.y_raw = _translated_coordinate(vertex.y_raw, dy)
    for vertex in physical.outline:
        vertex.x += dx
        vertex.y += dy
    for hole in physical.holes:
        for vertex in hole:
            vertex.x = _translated_coordinate(vertex.x, dx)
            vertex.y = _translated_coordinate(vertex.y, dy)
    _require_pair_geometry(logical, physical)
    logical.serialize_to_binary()
    physical.serialize_to_binary()
    return logical, physical


def _translate_region(
    document: AltiumPcbDoc, index: int, *, dx_mils: float, dy_mils: float
) -> None:
    dx, dy = _checked_delta(dx_mils), _checked_delta(dy_mils)
    _require(
        document._authoring_builder is None,
        "active authoring builder owns this document",
    )
    _require(
        type(index) is int and 0 <= index < len(document.regions),
        "index is out of range",
    )
    _require_header(document, "Regions6", len(document.regions))
    _require_header(document, "ShapeBasedRegions6", len(document.shapebased_regions))
    _require(
        document._source_shapebased_regions_rewrite_safe,
        "source shape stream is not fully decoded",
    )
    ordinary_ids, shape_ids = _guid_indexes(document)
    _require(
        index in ordinary_ids and ordinary_ids[index] in shape_ids,
        "missing same-GUID companion",
    )
    ordinary = document.regions[index]
    shape = document.shapebased_regions[shape_ids[ordinary_ids[index]]]
    _require_placed_region(ordinary, _clean_frame(ordinary))
    _require_placed_region(shape, _clean_frame(shape))
    _require_pair_links(ordinary, shape)
    _require(
        ordinary.net_index is None or 0 <= ordinary.net_index < len(document.nets),
        "unresolved Region Net",
    )
    _require_pair_geometry(ordinary, shape)
    if dx == 0 and dy == 0:
        return
    logical, physical = _stage_geometry(ordinary, shape, dx, dy)
    # All fallible work precedes these assignments; existing primitive references survive.
    ordinary.outline_vertices, ordinary.hole_vertices = (
        logical.outline_vertices,
        logical.hole_vertices,
    )
    ordinary._raw_binary, ordinary._raw_binary_signature = (
        logical._raw_binary,
        logical._raw_binary_signature,
    )
    shape.outline, shape.holes = physical.outline, physical.holes
    shape._raw_binary, shape._raw_binary_signature = (
        physical._raw_binary,
        physical._raw_binary_signature,
    )
