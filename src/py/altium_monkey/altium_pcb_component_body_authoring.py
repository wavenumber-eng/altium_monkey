"""Shared PCB component-body authoring helpers."""

from __future__ import annotations

from collections.abc import Sequence

from .altium_record_types import PCB_UNLINKED_INDEX
from .altium_pcb_enums import PcbBodyProjection, PcbRegionKind
from .altium_pcb_layer_ref import PcbLayerLike, _coerce_pcb_authoring_layer_storage
from .altium_pcbdoc_builder_regions import region_v7_layer_text
from .altium_record_pcb__component_body import AltiumPcbComponentBody
from .altium_record_pcb__model import AltiumPcbModel
from .altium_record_pcb__shapebased_region import PcbExtendedVertex


def build_authored_component_body(
    *,
    outline_points_mils: Sequence[tuple[float, float]],
    layer: PcbLayerLike,
    overall_height_mils: float,
    standoff_height_mils: float,
    cavity_height_mils: float,
    body_projection: PcbBodyProjection,
    model: AltiumPcbModel | None,
    model_2d_mils: tuple[float, float],
    model_2d_rotation_degrees: float,
    model_3d_rotx_degrees: float | None,
    model_3d_roty_degrees: float | None,
    model_3d_rotz_degrees: float | None,
    model_3d_dz_mils: float | None,
    model_checksum: int | None,
    identifier: str,
    name: str,
    body_color_3d: int,
    body_opacity_3d: float,
    model_type: int,
    model_source: str | None,
    model_free_model_type: int | None,
) -> AltiumPcbComponentBody:
    """Build one container-neutral component-body record."""
    if len(outline_points_mils) < 3:
        raise ValueError("Component body outline requires at least 3 points")

    layer_storage = _coerce_pcb_authoring_layer_storage(layer)
    body = AltiumPcbComponentBody()
    body.layer = layer_storage.legacy_layer_id
    body.net_index = None
    body.polygon_index = PCB_UNLINKED_INDEX
    body.component_index = None
    body.hole_count = 0
    body.is_locked = False
    body.is_keepout = False
    body.kind = PcbRegionKind.COPPER
    body.is_shapebased = False
    body.subpoly_index = -1
    body.union_index = 0
    body.standoff_height = _mil_to_internal_units(standoff_height_mils)
    body.overall_height = _mil_to_internal_units(overall_height_mils)
    body.cavity_height = _mil_to_internal_units(cavity_height_mils)
    body.body_projection = body_projection
    body.body_color_3d = int(body_color_3d)
    body.body_opacity_3d = float(body_opacity_3d)
    body.identifier = identifier
    body.texture = ""
    body.texture_center_x = 0
    body.texture_center_y = 0
    body.texture_size_x = 0
    body.texture_size_y = 0
    body.texture_rotation = 0.0
    body.arc_resolution = 0.5
    body.v7_layer = region_v7_layer_text(layer_storage.ref)
    body.name = name
    body._geometry_variant = (False, False)
    body.outline = _build_outline(outline_points_mils)
    body.holes = []

    if model is None:
        if model_free_model_type is not None:
            body.model_type = int(model_free_model_type)
        if body.model_type == 0:
            body.model_extruded_min_z = body.standoff_height
            body.model_extruded_max_z = body.overall_height
            body._emit_extruded_z = True
        return body

    _apply_model_link(
        body,
        model=model,
        model_2d_mils=model_2d_mils,
        model_2d_rotation_degrees=model_2d_rotation_degrees,
        model_3d_rotx_degrees=model_3d_rotx_degrees,
        model_3d_roty_degrees=model_3d_roty_degrees,
        model_3d_rotz_degrees=model_3d_rotz_degrees,
        model_3d_dz_mils=model_3d_dz_mils,
        model_checksum=model_checksum,
        model_type=model_type,
        model_source=model_source,
    )
    return body


def _build_outline(
    outline_points_mils: Sequence[tuple[float, float]],
) -> list[PcbExtendedVertex]:
    outline: list[PcbExtendedVertex] = []
    for x_mils, y_mils in outline_points_mils:
        vertex = PcbExtendedVertex()
        vertex.is_round = False
        vertex.x = _mil_to_internal_units(x_mils)
        vertex.y = _mil_to_internal_units(y_mils)
        vertex.center_x = vertex.x
        vertex.center_y = vertex.y
        vertex.radius = 0
        vertex.start_angle = 0.0
        vertex.end_angle = 0.0
        outline.append(vertex)
    return outline


def _apply_model_link(
    body: AltiumPcbComponentBody,
    *,
    model: AltiumPcbModel,
    model_2d_mils: tuple[float, float],
    model_2d_rotation_degrees: float,
    model_3d_rotx_degrees: float | None,
    model_3d_roty_degrees: float | None,
    model_3d_rotz_degrees: float | None,
    model_3d_dz_mils: float | None,
    model_checksum: int | None,
    model_type: int,
    model_source: str | None,
) -> None:
    body.model_id = str(model.id)
    body.model_checksum = (
        int(model.checksum) if model_checksum is None else int(model_checksum)
    )
    body.model_is_embedded = bool(model.is_embedded)
    body.model_name = str(model.name)
    body.model_2d_x = _mil_to_internal_units(model_2d_mils[0])
    body.model_2d_y = _mil_to_internal_units(model_2d_mils[1])
    body.model_2d_rotation = float(model_2d_rotation_degrees)
    body.model_3d_rotx = _model_angle(model.rotation_x, model_3d_rotx_degrees)
    body.model_3d_roty = _model_angle(model.rotation_y, model_3d_roty_degrees)
    body.model_3d_rotz = _model_angle(model.rotation_z, model_3d_rotz_degrees)
    body.model_3d_dz = (
        int(round(model.z_offset))
        if model_3d_dz_mils is None
        else _mil_to_internal_units(model_3d_dz_mils)
    )
    body.model_type = int(model_type)
    body.model_source = model.model_source if model_source is None else model_source


def _model_angle(default: float, override: float | None) -> float:
    return float(default if override is None else override)


from .altium_pcb_stream_helpers import mil_to_internal_units as _mil_to_internal_units
