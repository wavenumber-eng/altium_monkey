"""
Region helpers for `PcbDocBuilder`.

Board regions are authored as a paired logical `REGION` plus rendered
`ShapeBasedRegion` geometry, matching the synthesized board fixtures.
"""

from __future__ import annotations

import uuid
from typing import Sequence

from .altium_pcb_enums import (
    PcbRegionKind,
    pcb_region_kind_from_native_kind,
)
from .altium_pcb_layer_ref import PcbLayerRegistry, PcbLayerLike
from .altium_pcb_region_authoring import (
    PcbRegionEncodingProfile,
    build_authored_region,
    mil_to_internal_units,
    region_v7_layer_text as region_v7_layer_text,
)
from .altium_pcb_stream_helpers import format_mil_value as _format_mil_value
from .altium_pcb_stream_helpers import read_binary_record_stream
from .altium_record_pcb__region import AltiumPcbRegion
from .altium_record_pcb__shapebased_region import (
    AltiumPcbShapeBasedRegion,
    PcbExtendedVertex,
    PcbSimpleVertex,
)
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer


def parse_region_stream(data: bytes) -> tuple[AltiumPcbRegion, ...]:
    """
    Parse `Regions6/Data` into REGION objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbRegion))


def build_region_stream(regions: Sequence[AltiumPcbRegion]) -> bytes:
    """
    Serialize REGION objects back into `Regions6/Data`.
    """
    return b"".join(region.serialize_to_binary() for region in regions)


def parse_shapebased_region_stream(
    data: bytes,
) -> tuple[AltiumPcbShapeBasedRegion, ...]:
    """
    Parse `ShapeBasedRegions6/Data` into rendered region objects.
    """
    return tuple(read_binary_record_stream(data, AltiumPcbShapeBasedRegion))


def build_shapebased_region_stream(
    regions: Sequence[AltiumPcbShapeBasedRegion],
) -> bytes:
    """
    Serialize rendered region objects back into `ShapeBasedRegions6/Data`.
    """
    return b"".join(region.serialize_to_binary() for region in regions)


def build_authored_region_pair(
    *,
    outline_points_mils: list[tuple[float, float]],
    outline_points_iu: Sequence[tuple[int, int]] | None = None,
    layer: PcbLayerLike = PcbLayer.TOP,
    hole_points_mils: list[list[tuple[float, float]]] | None = None,
    outline_vertices: Sequence[PcbExtendedVertex] | None = None,
    net_index: int | None = None,
    polygon_index: int = PCB_UNLINKED_INDEX,
    subpoly_index: int = -1,
    union_index: int = 0,
    region_kind: PcbRegionKind | int = PcbRegionKind.COPPER,
    is_board_cutout: bool = False,
    is_shapebased: bool = False,
    is_keepout: bool = False,
    keepout_restrictions: int = 0,
    cavity_height_mils: float = 0.0,
    v7_layer: str | None = None,
    registry: PcbLayerRegistry | None = None,
) -> tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]:
    """
    Create a logical REGION plus rendered ShapeBasedRegion from first principles.
    """
    holes = hole_points_mils or []
    parsed_region_kind = (
        region_kind
        if isinstance(region_kind, PcbRegionKind)
        else pcb_region_kind_from_native_kind(
            int(region_kind),
            is_board_cutout=is_board_cutout,
        )
    )
    effective_board_cutout = (
        bool(is_board_cutout) or parsed_region_kind == PcbRegionKind.BOARD_CUTOUT
    )
    region = build_authored_region(
        outline_points_mils=outline_points_mils,
        outline_points_iu=outline_points_iu,
        layer=layer,
        hole_points_mils=holes,
        net_index=net_index,
        polygon_index=polygon_index,
        subpoly_index=subpoly_index,
        union_index=union_index,
        region_kind=parsed_region_kind,
        is_board_cutout=effective_board_cutout,
        is_shapebased=is_shapebased,
        is_keepout=is_keepout,
        keepout_restrictions=keepout_restrictions,
        cavity_height_mils=cavity_height_mils,
        v7_layer=v7_layer,
        registry=registry,
        encoding_profile=PcbRegionEncodingProfile.PAIRED,
    )
    shape_outline = _authored_shape_outline(outline_points_mils, outline_vertices)
    shape_region = _build_authored_shape_region(
        region,
        shape_outline=shape_outline,
        holes=holes,
        parsed_region_kind=parsed_region_kind,
        effective_board_cutout=effective_board_cutout,
        net_index=net_index,
        polygon_index=polygon_index,
        subpoly_index=subpoly_index,
        union_index=union_index,
        is_keepout=is_keepout,
        is_shapebased=is_shapebased,
        cavity_height_mils=cavity_height_mils,
    )
    return region, shape_region


def _build_authored_shape_region(
    region: AltiumPcbRegion,
    *,
    shape_outline: list[PcbExtendedVertex],
    holes: list[list[tuple[float, float]]],
    parsed_region_kind: PcbRegionKind,
    effective_board_cutout: bool,
    net_index: int | None,
    polygon_index: int,
    subpoly_index: int,
    union_index: int,
    is_keepout: bool,
    is_shapebased: bool,
    cavity_height_mils: float,
) -> AltiumPcbShapeBasedRegion:
    shape_region = AltiumPcbShapeBasedRegion()
    shape_region.layer = region.layer
    shape_region.is_locked = False
    shape_region.is_keepout = bool(is_keepout)
    shape_region.net_index = PCB_UNLINKED_INDEX if net_index is None else int(net_index)
    shape_region.polygon_index = int(polygon_index)
    shape_region.component_index = None
    shape_region.kind = (
        PcbRegionKind.BOARD_CUTOUT if effective_board_cutout else parsed_region_kind
    )
    shape_region.is_board_cutout = effective_board_cutout
    shape_region.is_shapebased = bool(is_shapebased)
    shape_region.subpoly_index = int(subpoly_index)
    shape_region.keepout_restrictions = (
        region.keepout_restrictions if is_keepout else 31
    )
    shape_region.union_index = int(union_index)
    shape_region._flags1_raw = 0x0C
    shape_region._header_skip5 = b"\xff\xff\xff\xff\x00"
    shape_region._header_skip2 = b"\x00\x00"
    shape_region._props_has_trailing_null = False
    shape_region.properties = {
        "V7_LAYER": region.properties["V7_LAYER"],
        "NAME": " ",
        "KIND": str(region.kind),
        "SUBPOLYINDEX": str(int(subpoly_index)),
        "UNIONINDEX": str(int(union_index)),
        "ARCRESOLUTION": "0.5mil",
        "ISSHAPEBASED": "TRUE" if is_shapebased else "FALSE",
        "CAVITYHEIGHT": _format_mil_value(float(cavity_height_mils)),
    }
    shape_region.outline = _closed_shape_outline(shape_outline)
    shape_region.holes = [_simple_shape_vertices(hole) for hole in holes]
    shape_region.hole_count = len(shape_region.holes)
    return shape_region


def _authored_shape_outline(
    outline_points_mils: list[tuple[float, float]],
    outline_vertices: Sequence[PcbExtendedVertex] | None,
) -> list[PcbExtendedVertex]:
    if outline_vertices:
        return list(outline_vertices)
    vertices: list[PcbExtendedVertex] = []
    for x_mils, y_mils in outline_points_mils:
        vertex = PcbExtendedVertex()
        vertex.is_round = False
        vertex.x = mil_to_internal_units(x_mils)
        vertex.y = mil_to_internal_units(y_mils)
        vertex.center_x = 0
        vertex.center_y = 0
        vertex.radius = 0
        vertex.start_angle = 0.0
        vertex.end_angle = 0.0
        vertices.append(vertex)
    return vertices


def _closed_shape_outline(
    shape_outline: list[PcbExtendedVertex],
) -> list[PcbExtendedVertex]:
    outline = list(shape_outline)
    if not outline:
        return outline
    first = outline[0]
    closing = PcbExtendedVertex()
    closing.is_round = first.is_round
    closing.x = first.x
    closing.y = first.y
    closing.center_x = first.center_x
    closing.center_y = first.center_y
    closing.radius = first.radius
    closing.start_angle = first.start_angle
    closing.end_angle = first.end_angle
    outline.append(closing)
    return outline


def _simple_shape_vertices(
    points_mils: list[tuple[float, float]],
) -> list[PcbSimpleVertex]:
    vertices: list[PcbSimpleVertex] = []
    for x_mils, y_mils in points_mils:
        vertex = PcbSimpleVertex()
        vertex.x = float(mil_to_internal_units(x_mils))
        vertex.y = float(mil_to_internal_units(y_mils))
        vertices.append(vertex)
    return vertices


def make_authored_region_guid(region: AltiumPcbRegion, ordinal: int) -> uuid.UUID:
    """
    Generate a deterministic GUID for a builder-authored Region. Its
    ShapeBasedRegion twin is saved under the same GUID, as Altium saves it.
    """
    seed = (
        "pcbdoc-builder-region|"
        f"{ordinal}|{region.layer}|"
        f"{tuple((v.x_raw, v.y_raw) for v in region.outline_vertices)}|"
        f"{tuple(tuple((v.x_raw, v.y_raw) for v in hole) for hole in region.hole_vertices)}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, seed)
