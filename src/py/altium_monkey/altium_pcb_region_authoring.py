"""Shared PCB region authoring helpers."""

from __future__ import annotations

from enum import StrEnum

from .altium_pcb_enums import (
    PcbRegionKind,
    pcb_region_kind_from_native_kind,
    pcb_region_kind_to_native_kind,
)
from .altium_pcb_layer_ref import (
    PcbLayerLike,
    PcbLayerRef,
    PcbLayerRegistry,
    _coerce_region_authoring_layer_storage,
)
from collections.abc import Sequence

from .altium_pcb_property_helpers import parse_pcb_primitive_properties
from .altium_pcb_region_outline import (
    PCB_REGION_DEFAULT_ARC_RESOLUTION_IU,
    OutlinePoint,
    PcbRegionOutlineVertex,
    altium_flattened_contour,
    format_region_mil_token,
    outline_has_arc,
    outline_vertex_property_text,
    resolve_outline,
)
from .altium_pcb_stream_helpers import format_mil_value
from .altium_pcb_text_codec import encode_pcb_ansi
from .altium_record_pcb__region import AltiumPcbRegion, RegionVertex
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer


class PcbRegionEncodingProfile(StrEnum):
    """Container encoding profile for one shared logical Region entity."""

    PAIRED = "paired"
    LEAN = "lean"


def build_authored_region(
    *,
    outline_points_mils: list[tuple[float, float]],
    outline_points_iu: Sequence[tuple[int, int]] | None = None,
    layer: PcbLayerLike = PcbLayer.TOP,
    hole_points_mils: list[list[tuple[float, float]]] | None = None,
    net_index: int | None = None,
    component_index: int | None = None,
    polygon_index: int = PCB_UNLINKED_INDEX,
    subpoly_index: int = 0,
    union_index: int = 0,
    region_kind: PcbRegionKind | int = PcbRegionKind.COPPER,
    is_board_cutout: bool = False,
    is_shapebased: bool = False,
    is_keepout: bool = False,
    keepout_restrictions: int = 0,
    cavity_height_mils: float = 0.0,
    v7_layer: str | None = None,
    registry: PcbLayerRegistry | None = None,
    encoding_profile: PcbRegionEncodingProfile = PcbRegionEncodingProfile.LEAN,
) -> AltiumPcbRegion:
    """Create one shared source-free logical Region record."""
    point_count = (
        len(outline_points_iu)
        if outline_points_iu is not None
        else len(outline_points_mils)
    )
    if point_count < 3:
        raise ValueError("Region outline requires at least 3 points")

    layer_storage, explicit_v7_layer_token = _coerce_region_authoring_layer_storage(
        layer,
        v7_layer,
        registry=registry,
    )
    semantic_kind = (
        region_kind
        if isinstance(region_kind, PcbRegionKind)
        else pcb_region_kind_from_native_kind(
            int(region_kind),
            is_board_cutout=is_board_cutout,
        )
    )
    native_kind = pcb_region_kind_to_native_kind(
        semantic_kind,
        is_board_cutout=is_board_cutout,
    )
    cavity_height_iu = mil_to_internal_units(cavity_height_mils)

    region = AltiumPcbRegion()
    region.layer = layer_storage.legacy_layer_id
    region.net_index = net_index
    region.component_index = component_index
    region.polygon_index = int(polygon_index)
    region.is_locked = False
    region.is_keepout = bool(is_keepout)
    region.is_polygon_outline = False
    region.kind = native_kind
    region.is_board_cutout = bool(is_board_cutout)
    region.is_shapebased = bool(is_shapebased)
    region.keepout_restrictions = int(keepout_restrictions)
    region.subpoly_index = int(subpoly_index)
    region.union_index = int(union_index)
    region.cavity_height = cavity_height_iu
    region.properties = {}
    _apply_region_encoding_profile(
        region,
        profile=encoding_profile,
        layer_ref=layer_storage.ref,
        explicit_v7_layer_token=explicit_v7_layer_token,
        semantic_kind=semantic_kind,
        cavity_height_mils=cavity_height_mils,
    )
    region.outline_vertices = (
        [
            RegionVertex(x_raw=float(int(x_iu)), y_raw=float(int(y_iu)))
            for x_iu, y_iu in outline_points_iu
        ]
        if outline_points_iu is not None
        else _region_vertices(outline_points_mils)
    )
    region.hole_vertices = [_region_vertices(hole) for hole in (hole_points_mils or [])]
    region.outline_vertex_count = len(region.outline_vertices)
    region.hole_count = len(region.hole_vertices)
    return region


def _apply_region_encoding_profile(
    region: AltiumPcbRegion,
    *,
    profile: PcbRegionEncodingProfile,
    layer_ref: PcbLayerRef,
    explicit_v7_layer_token: str | None,
    semantic_kind: PcbRegionKind,
    cavity_height_mils: float,
) -> None:
    layer_text = region_v7_layer_text(layer_ref, explicit_v7_layer_token)
    if profile == PcbRegionEncodingProfile.PAIRED:
        region._flags1_raw = 0x0C
        region._skip_bytes_9 = b"\xff\xff\xff\xff\x00"
        region._skip_bytes_16 = b"\x00\x00"
        region.properties = _paired_region_properties(
            region,
            layer_text=layer_text,
            cavity_height_mils=cavity_height_mils,
        )
        return
    if profile != PcbRegionEncodingProfile.LEAN:
        raise ValueError(f"Unsupported Region encoding profile: {profile!r}")
    if explicit_v7_layer_token is not None or layer_ref.legacy_layer is None:
        region.v7_layer = layer_text
    if region.cavity_height or semantic_kind == PcbRegionKind.CAVITY_DEFINITION:
        region.v7_layer = layer_text
        region.properties["NAME"] = ""
        region.properties["ARCRESOLUTION"] = "0.5mil"
        region.properties["CAVITYHEIGHT"] = format_mil_value(cavity_height_mils)


def _paired_region_properties(
    region: AltiumPcbRegion,
    *,
    layer_text: str,
    cavity_height_mils: float,
) -> dict[str, str]:
    return {
        "V7_LAYER": layer_text,
        "NAME": "",
        "KIND": str(region.kind),
        "SUBPOLYINDEX": str(region.subpoly_index),
        "UNIONINDEX": str(region.union_index),
        "ARCRESOLUTION": "0.5mil",
        "ISSHAPEBASED": "TRUE" if region.is_shapebased else "FALSE",
        "CAVITYHEIGHT": format_mil_value(cavity_height_mils),
    }


def _region_vertices(points_mils: Sequence[OutlinePoint]) -> list[RegionVertex]:
    if outline_has_arc(points_mils):
        raise ValueError(
            "Region arcs are written by PcbLib footprint authoring "
            "(AltiumPcbFootprint.add_region)"
        )
    points = [
        (point.x_mils, point.y_mils)
        if isinstance(point, PcbRegionOutlineVertex)
        else point
        for point in points_mils
    ]
    return [
        RegionVertex(
            x_raw=float(mil_to_internal_units(x_mils)),
            y_raw=float(mil_to_internal_units(y_mils)),
        )
        for x_mils, y_mils in points
    ]


from .altium_pcb_stream_helpers import mil_to_internal_units


def region_v7_layer_text(layer_ref: PcbLayerRef, override: str | None = None) -> str:
    """Return native V7_LAYER text for a public layer ref."""
    if override is not None:
        return str(override)
    if layer_ref.legacy_layer is not None:
        return layer_ref.legacy_layer.to_json_name()
    return str(layer_ref.token)


#: Altium saves a board cutout on the Keepout legacy layer byte.
_BOARD_CUTOUT_LEGACY_LAYER = 56


def build_authored_pcblib_arc_region(
    *,
    outline: Sequence[OutlinePoint],
    layer: PcbLayerLike = PcbLayer.TOP,
    holes: Sequence[Sequence[OutlinePoint]] | None = None,
    region_kind: PcbRegionKind | int = PcbRegionKind.COPPER,
    is_board_cutout: bool = False,
    is_keepout: bool = False,
    keepout_restrictions: int = 0,
    subpoly_index: int | None = None,
    union_index: int = 0,
    cavity_height_mils: float = 0.0,
    v7_layer: str | None = None,
    registry: PcbLayerRegistry | None = None,
) -> AltiumPcbRegion:
    """
    A PcbLib footprint Region with arcs, in Altium's own saved profile.

    One ordinary Region record: the exact outline in indexed properties and Altium's
    flattened binary64 contour, which encloses the true shape. Hole arcs are flattened
    the same way; Altium stores Region holes as straight point contours.
    """
    vertices = resolve_outline(outline)
    if len(vertices) < 2:
        raise ValueError("Region outline requires at least 2 vertices")
    layer_storage, explicit_v7_layer_token = _coerce_region_authoring_layer_storage(
        layer,
        v7_layer,
        registry=registry,
    )
    semantic_kind = (
        region_kind
        if isinstance(region_kind, PcbRegionKind)
        else pcb_region_kind_from_native_kind(
            int(region_kind),
            is_board_cutout=is_board_cutout,
        )
    )
    board_cutout = bool(is_board_cutout) or semantic_kind == PcbRegionKind.BOARD_CUTOUT
    native_kind = (
        0
        if board_cutout
        else pcb_region_kind_to_native_kind(semantic_kind, is_board_cutout=False)
    )
    cavity_height_iu = mil_to_internal_units(cavity_height_mils)
    subpolygon = -1 if subpoly_index is None else int(subpoly_index)
    layer_text = region_v7_layer_text(layer_storage.ref, explicit_v7_layer_token)

    parts = (
        [
            "V7_LAYER=MULTILAYER",
            "NAME= ",
            "LAYER=KEEPOUT",
            "KEEPOUT=TRUE",
            "ISBOARDCUTOUT=TRUE",
        ]
        if board_cutout
        else [f"V7_LAYER={layer_text}", "NAME= "]
    )
    parts.extend(
        (
            f"KIND={native_kind}",
            f"SUBPOLYINDEX={subpolygon}",
            f"UNIONINDEX={int(union_index)}",
            "ARCRESOLUTION=0.5mil",
            "ISSHAPEBASED=TRUE",
            f"CAVITYHEIGHT={format_region_mil_token(cavity_height_iu)}",
        )
    )
    if is_keepout or keepout_restrictions:
        parts.append(f"KEEPOUTRESTRICTIONS={int(keepout_restrictions)}")
    parts.append(outline_vertex_property_text(vertices))
    property_text = "|".join(parts) + "\x00"

    region = AltiumPcbRegion()
    region.layer = (
        _BOARD_CUTOUT_LEGACY_LAYER if board_cutout else layer_storage.legacy_layer_id
    )
    region.net_index = None
    region.component_index = None
    region.polygon_index = PCB_UNLINKED_INDEX
    region.is_locked = False
    region.is_keepout = bool(is_keepout)
    region.is_polygon_outline = False
    region._flags1_raw = 0x0C
    region._skip_bytes_9 = b"\xff\xff\xff\xff\x00"
    region._skip_bytes_16 = b"\x00\x00"
    region.properties = parse_pcb_primitive_properties(property_text)
    region.kind = native_kind
    region.is_board_cutout = board_cutout
    region.is_shapebased = True
    region.keepout_restrictions = int(keepout_restrictions)
    region.subpoly_index = subpolygon
    region.union_index = int(union_index)
    region.cavity_height = cavity_height_iu
    region.outline_vertices = [
        RegionVertex(x_raw=float(x), y_raw=float(y))
        for x, y in altium_flattened_contour(
            vertices, arc_resolution=PCB_REGION_DEFAULT_ARC_RESOLUTION_IU
        )
    ]
    region.hole_vertices = [_flattened_hole(hole) for hole in (holes or [])]
    region.outline_vertex_count = len(region.outline_vertices)
    region.hole_count = len(region.hole_vertices)
    region._properties_raw = encode_pcb_ansi(property_text)
    region._properties_emit_trailing_null = True
    region._properties_raw_signature = region._properties_field_signature()
    return region


def _flattened_hole(points: Sequence[OutlinePoint]) -> list[RegionVertex]:
    vertices = resolve_outline(points)
    if len(vertices) < 3 and not any(vertex.is_round for vertex in vertices):
        raise ValueError("Region holes need at least 3 vertices")
    return [
        RegionVertex(x_raw=float(x), y_raw=float(y))
        for x, y in altium_flattened_contour(
            vertices,
            arc_resolution=PCB_REGION_DEFAULT_ARC_RESOLUTION_IU,
            is_hole=True,
        )
    ]
