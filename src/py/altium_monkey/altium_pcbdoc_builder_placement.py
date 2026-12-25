"""
Library-footprint placement helpers for `PcbDocBuilder`.

This module composes the existing board-primitive insertion APIs into the first
builder-owned footprint-placement path:

- create a board component record
- transform footprint-local primitives into board-absolute space
- attach child primitives to that component

The goal of this first slice is common library footprints made of:
- pads
- custom pads
- tracks
- arcs
- fills
- texts
- vias
- logical regions

What is intentionally deferred:
- polygon pour definition/pour-state handling
"""

from __future__ import annotations

import copy
import math
import uuid
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Sequence, TypedDict, cast

from .altium_pcb_embedded_model_compose import (
    collect_pcblib_embedded_model_entries,
    resolve_footprint_body_model_entries,
)
from .altium_pcbdoc_builder_components import _normalize_component_layer
from .altium_pcbdoc_builder_nets import validate_authored_net_name
from .altium_pcb_pad_authoring import (
    mil_to_internal_units,
    validate_pad_designator_number,
)
from .altium_pcb_via_authoring import VIA_TENTING_DEFAULT_SOLDER_MASK_EXPANSION_IU
from .altium_pcbdoc_layers import (
    _build_component_layer_flip_map,
    _build_component_v7_layer_flip_map,
    _clear_raw_cache,
    _flip_layer,
)
from .altium_pcb_enums import PcbBodyProjection, PcbViaMode
from .altium_record_pcb__arc import AltiumPcbArc
from .altium_record_pcb__fill import AltiumPcbFill, moved_fill_corners
from .altium_record_pcb__text import AltiumPcbText
from .altium_record_pcb__track import AltiumPcbTrack
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer
from .altium_resolved_layer_stack import legacy_layer_to_v7_save_id

if TYPE_CHECKING:
    from .altium_pcb_custom_shapes import AltiumPcbCustomPadLayerShape
    from .altium_pcblib import AltiumPcbFootprint, AltiumPcbLib
    from .altium_pcbdoc_builder import PcbDocBuilder
    from .altium_record_pcb__component_body import AltiumPcbComponentBody
    from .altium_record_pcb__model import AltiumPcbModel
    from .altium_record_pcb__pad import AltiumPcbPad
    from .altium_record_pcb__via import AltiumPcbVia


# The primitive header's union index when the primitive is in no union.
_NO_UNION_INDEX = 0xFFFFFFFF
# Sorts a non-copper custom-pad body after every copper one.
_AFTER_COPPER = 1 << 16
# The placed primitives that save a keepout flag, and those that also save a
# keepout restriction set.
_KeepoutPrimitive = AltiumPcbTrack | AltiumPcbArc | AltiumPcbFill | AltiumPcbText
_RESTRICTED_KEEPOUTS = (AltiumPcbTrack, AltiumPcbArc, AltiumPcbFill)


def _keep_keepout(placed: _KeepoutPrimitive, source: _KeepoutPrimitive) -> None:
    """
    Carry a library primitive's keepout state onto its placed copy.

    Altium places a footprint's primitives as the library saves them, so a
    keepout Track, Arc, Fill or Text stays a keepout of the component,
    with its restriction set where the record has one. The builder authors
    plain primitives.
    """
    if not source.is_keepout:
        return
    placed.is_keepout = True
    if isinstance(placed, _RESTRICTED_KEEPOUTS) and isinstance(
        source, _RESTRICTED_KEEPOUTS
    ):
        placed.keepout_restrictions = int(source.keepout_restrictions)


class _ComponentTextSpec(TypedDict):
    text: str
    position_mils: tuple[float, float]
    height_mils: float
    layer: PcbLayer
    rotation_degrees: float
    is_designator: bool
    is_comment: bool
    is_mirrored: bool


def _forward_transform_point(
    lx: float,
    ly: float,
    cx: float,
    cy: float,
    rotation_deg: float,
    flipped: bool,
) -> tuple[float, float]:
    """
    Convert footprint-local coordinates into board-absolute coordinates.

    This is the forward inverse of `altium_pcbdoc._reverse_transform_point()`:
      local -> mirror_Y (if bottom) -> rotate -> translate
    """
    x = float(lx)
    y = -float(ly) if flipped else float(ly)
    angle = float(rotation_deg) % 360.0

    if angle == 0.0:
        dx, dy = x, y
    elif angle == 90.0:
        dx, dy = -y, x
    elif angle == 180.0:
        dx, dy = -x, -y
    elif angle == 270.0:
        dx, dy = y, -x
    else:
        rad = math.radians(angle)
        cos_r = math.cos(rad)
        sin_r = math.sin(rad)
        dx = x * cos_r - y * sin_r
        dy = x * sin_r + y * cos_r

    return float(cx) + dx, float(cy) + dy


def _forward_transform_angle(
    local_angle: float, rotation_deg: float, flipped: bool
) -> float:
    """
    Convert a footprint-local primitive angle into board-space.

    Top-side:    board = component_rotation + local
    Bottom-side: board = component_rotation - local
    """
    if flipped:
        return (float(rotation_deg) - float(local_angle)) % 360.0
    return (float(rotation_deg) + float(local_angle)) % 360.0


def _forward_transform_model_z_rotation(
    local_angle: float, rotation_deg: float, flipped: bool
) -> float:
    """
    Convert a footprint-local 3D model Z rotation into board-space.
    """
    if flipped:
        return (float(local_angle) - float(rotation_deg)) % 360.0
    return (float(local_angle) + float(rotation_deg)) % 360.0


def _component_layer_flip_map(builder: "PcbDocBuilder") -> dict[int, int]:
    return _build_component_layer_flip_map(
        builder.board_data.top_level_segment.to_mapping()
    )


def _component_v7_layer_flip_map(builder: "PcbDocBuilder") -> dict[int, int]:
    return _build_component_v7_layer_flip_map(
        builder.board_data.top_level_segment.to_mapping()
    )


def _transform_layer(
    layer_id: int, *, flipped: bool, layer_flip_map: dict[int, int]
) -> int:
    return _flip_layer(int(layer_id), layer_flip_map) if flipped else int(layer_id)


def _component_copper_layer_id(layer_token: str) -> int | None:
    try:
        layer = PcbLayer.from_json_name(layer_token)
    except ValueError:
        return None
    return int(layer) if layer.is_copper() else None


def _transform_placed_primitive_layer(
    layer_id: int,
    *,
    flipped: bool,
    layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> int:
    if flipped:
        return _transform_layer(layer_id, flipped=True, layer_flip_map=layer_flip_map)
    if (
        placement_copper_layer_id is not None
        and placement_copper_layer_id != int(PcbLayer.TOP)
        and int(layer_id) == int(PcbLayer.TOP)
    ):
        return placement_copper_layer_id
    return int(layer_id)


def _footprint_local_bounds(
    footprint: "AltiumPcbFootprint",
) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []

    for pad in footprint.pads:
        xs.append(float(pad.x_mils))
        ys.append(float(pad.y_mils))
    for track in footprint.tracks:
        xs.extend((float(track.start_x_mils), float(track.end_x_mils)))
        ys.extend((float(track.start_y_mils), float(track.end_y_mils)))
    for arc in footprint.arcs:
        xs.extend(
            (
                float(arc.center_x_mils) - float(arc.radius_mils),
                float(arc.center_x_mils) + float(arc.radius_mils),
            )
        )
        ys.extend(
            (
                float(arc.center_y_mils) - float(arc.radius_mils),
                float(arc.center_y_mils) + float(arc.radius_mils),
            )
        )
    for fill in footprint.fills:
        xs.extend((float(fill.pos1_x_mils), float(fill.pos2_x_mils)))
        ys.extend((float(fill.pos1_y_mils), float(fill.pos2_y_mils)))
    for region in footprint.regions:
        for vertex in region.outline_vertices:
            xs.append(float(vertex.x_mils))
            ys.append(float(vertex.y_mils))

    if not xs or not ys:
        return (-50.0, -50.0, 50.0, 50.0)
    return min(xs), min(ys), max(xs), max(ys)


def _default_component_text_specs(
    footprint: "AltiumPcbFootprint",
    *,
    designator: str,
    comment_text: str | None,
    layer_token: str,
    rotation_degrees: float,
) -> list[_ComponentTextSpec]:
    return _default_text_specs_in_bounds(
        _footprint_local_bounds(footprint),
        designator=designator,
        comment_text=comment_text,
        layer_token=layer_token,
        rotation_degrees=rotation_degrees,
    )


def _default_text_specs_in_bounds(
    bounds: tuple[float, float, float, float],
    *,
    designator: str,
    comment_text: str | None,
    layer_token: str,
    rotation_degrees: float,
) -> list[_ComponentTextSpec]:
    """A part's default Designator Text above its local bounds and Comment
    Text below them: 60 mil stroke Texts on its side's overlay, mirrored on
    the bottom, as Altium saves a placed part's."""

    min_x, min_y, max_x, max_y = bounds
    center_x = (min_x + max_x) / 2.0
    margin = max(40.0, (max_y - min_y) * 0.5 if max_y > min_y else 40.0)
    overlay_layer = (
        PcbLayer.BOTTOM_OVERLAY if layer_token == "BOTTOM" else PcbLayer.TOP_OVERLAY
    )
    mirrored = layer_token == "BOTTOM"

    specs: list[_ComponentTextSpec] = [
        {
            "text": str(designator),
            "position_mils": (center_x, max_y + margin),
            "height_mils": 60.0,
            "layer": overlay_layer,
            "rotation_degrees": float(rotation_degrees),
            "is_designator": True,
            "is_comment": False,
            "is_mirrored": mirrored,
        }
    ]
    if comment_text is not None:
        specs.append(
            {
                "text": str(comment_text),
                "position_mils": (center_x, min_y - margin),
                "height_mils": 60.0,
                "layer": overlay_layer,
                "rotation_degrees": float(rotation_degrees),
                "is_designator": False,
                "is_comment": True,
                "is_mirrored": mirrored,
            }
        )
    return specs


def _transform_component_body_into_board(
    body: "AltiumPcbComponentBody",
    *,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
) -> "AltiumPcbComponentBody":
    placed = copy.deepcopy(body)
    placed.layer = _transform_layer(
        placed.layer, flipped=flipped, layer_flip_map=layer_flip_map
    )
    if flipped:
        if placed.body_projection == PcbBodyProjection.TOP:
            placed.body_projection = PcbBodyProjection.BOTTOM
        elif placed.body_projection == PcbBodyProjection.BOTTOM:
            placed.body_projection = PcbBodyProjection.TOP

    for vertex in placed.outline:
        tx, ty = _forward_transform_point(
            float(vertex.x) / 10000.0,
            float(vertex.y) / 10000.0,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        vertex.x = int(round(tx * 10000.0))
        vertex.y = int(round(ty * 10000.0))
        if int(getattr(vertex, "center_x", 0)) or int(getattr(vertex, "center_y", 0)):
            ccx, ccy = _forward_transform_point(
                float(vertex.center_x) / 10000.0,
                float(vertex.center_y) / 10000.0,
                cx_mils,
                cy_mils,
                rotation_degrees,
                flipped,
            )
            vertex.center_x = int(round(ccx * 10000.0))
            vertex.center_y = int(round(ccy * 10000.0))
        if bool(getattr(vertex, "is_round", False)):
            start_angle = float(vertex.start_angle)
            end_angle = float(vertex.end_angle)
            if flipped:
                start_angle, end_angle = end_angle, start_angle
            vertex.start_angle = _forward_transform_angle(
                start_angle, rotation_degrees, flipped
            )
            vertex.end_angle = _forward_transform_angle(
                end_angle, rotation_degrees, flipped
            )

    if getattr(placed, "holes", None):
        for hole in placed.holes:
            for vertex in hole:
                tx, ty = _forward_transform_point(
                    float(vertex.x) / 10000.0,
                    float(vertex.y) / 10000.0,
                    cx_mils,
                    cy_mils,
                    rotation_degrees,
                    flipped,
                )
                vertex.x = float(int(round(tx * 10000.0)))
                vertex.y = float(int(round(ty * 10000.0)))

    mx, my = _forward_transform_point(
        float(getattr(placed, "model_2d_x", 0)) / 10000.0,
        float(getattr(placed, "model_2d_y", 0)) / 10000.0,
        cx_mils,
        cy_mils,
        rotation_degrees,
        flipped,
    )
    placed.model_2d_x = int(round(mx * 10000.0))
    placed.model_2d_y = int(round(my * 10000.0))
    # Altium turns a placed model's MODEL.3D.ROTZ with its component, but not
    # an extruded body's, which places no model: every owned extruded body on
    # a rotated component saves ROTZ 0. This mirrors the footprint
    # extraction rule, which leaves such a body's ROTZ as saved.
    from .altium_pcbdoc import _component_body_uses_model_placement

    if _component_body_uses_model_placement(placed):
        placed.model_3d_rotz = _forward_transform_model_z_rotation(
            float(getattr(placed, "model_3d_rotz", 0.0)),
            rotation_degrees,
            flipped,
        )
    return placed


def _maybe_load_source_pcblib(
    source_pcblib: "AltiumPcbLib | None",
    source_footprint_library: str,
) -> "AltiumPcbLib | None":
    """Load the source PcbLib when a real .PcbLib path is provided."""
    if source_pcblib is not None or not source_footprint_library:
        return source_pcblib

    maybe_lib_path = Path(str(source_footprint_library))
    if maybe_lib_path.suffix.lower() != ".pcblib" or not maybe_lib_path.exists():
        return source_pcblib

    from .altium_pcblib import AltiumPcbLib

    return AltiumPcbLib.from_file(maybe_lib_path)


def _add_placed_tracks(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> None:
    for track in footprint.tracks:
        start = _forward_transform_point(
            track.start_x_mils,
            track.start_y_mils,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        end = _forward_transform_point(
            track.end_x_mils,
            track.end_y_mils,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        builder.add_track(
            start,
            end,
            width_mils=track.width_mils,
            layer=_transform_placed_primitive_layer(
                track.layer,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                placement_copper_layer_id=placement_copper_layer_id,
            ),
            component_index=component_index,
        )
        _keep_keepout(builder.tracks[-1], track)


def _add_placed_arcs(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> None:
    for arc in footprint.arcs:
        center = _forward_transform_point(
            arc.center_x_mils,
            arc.center_y_mils,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        builder.add_arc(
            center_mils=center,
            radius_mils=arc.radius_mils,
            start_angle=_forward_transform_angle(
                arc.start_angle, rotation_degrees, flipped
            ),
            end_angle=_forward_transform_angle(
                arc.end_angle, rotation_degrees, flipped
            ),
            width_mils=arc.width_mils,
            layer=_transform_placed_primitive_layer(
                arc.layer,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                placement_copper_layer_id=placement_copper_layer_id,
            ),
            component_index=component_index,
        )
        _keep_keepout(builder.arcs[-1], arc)


def _forward_transform_raw(
    x: float,
    y: float,
    origin: tuple[int, int],
    rotation_deg: float,
    flipped: bool,
) -> tuple[float, float]:
    """
    A footprint point in internal units on the board, unrounded: exact for a
    quarter turn, as the Rust placement transforms it (`point_f64`).
    """
    y = -y if flipped else y
    angle = float(rotation_deg) % 360.0
    if angle == 0.0:
        dx, dy = x, y
    elif angle == 90.0:
        dx, dy = -y, x
    elif angle == 180.0:
        dx, dy = -x, -y
    elif angle == 270.0:
        dx, dy = y, -x
    else:
        rad = math.radians(angle)
        dx = x * math.cos(rad) - y * math.sin(rad)
        dy = x * math.sin(rad) + y * math.cos(rad)
    return origin[0] + dx, origin[1] + dy


def _add_placed_fills(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> None:
    for fill in footprint.fills:
        # Altium saves a Fill as its corners about its centre, unrotated, with
        # its rotation about that centre: both corners move by the centre's
        # offset to the nearest internal unit, keeping the extents exact, and
        # the rotation turns once.
        # In internal units throughout, as Rust places it, so a centre that
        # falls on a half unit rounds the same in both languages.
        origin = (mil_to_internal_units(cx_mils), mil_to_internal_units(cy_mils))
        first, opposite = moved_fill_corners(
            (fill.pos1_x, fill.pos1_y),
            (fill.pos2_x, fill.pos2_y),
            lambda x, y: _forward_transform_raw(
                x, y, origin, rotation_degrees, flipped
            ),
        )
        builder.add_fill(
            (first[0] / 10000.0, first[1] / 10000.0),
            (opposite[0] / 10000.0, opposite[1] / 10000.0),
            rotation_degrees=_forward_transform_angle(
                fill.rotation, rotation_degrees, flipped
            ),
            layer=_transform_placed_primitive_layer(
                fill.layer,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                placement_copper_layer_id=placement_copper_layer_id,
            ),
            component_index=component_index,
        )
        _keep_keepout(builder.fills[-1], fill)


def _resolve_placed_text_value(
    text: object, designator: str, comment_text: str | None
) -> str:
    if bool(getattr(text, "is_designator", False)):
        return designator
    if bool(getattr(text, "is_comment", False)) and comment_text is not None:
        return str(comment_text)
    return str(getattr(text, "text_content", ""))


def _add_placed_texts(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    designator: str,
    comment_text: str | None,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> tuple[bool, bool]:
    footprint_has_designator_text = any(
        bool(getattr(text, "is_designator", False)) for text in footprint.texts
    )
    footprint_has_comment_text = any(
        bool(getattr(text, "is_comment", False)) for text in footprint.texts
    )

    for text in footprint.texts:
        position = _forward_transform_point(
            text.x_mils,
            text.y_mils,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        builder.add_text(
            text=_resolve_placed_text_value(text, designator, comment_text),
            position_mils=position,
            height_mils=text.height_mils,
            layer=_transform_placed_primitive_layer(
                text.layer,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                placement_copper_layer_id=placement_copper_layer_id,
            ),
            rotation_degrees=_forward_transform_angle(
                text.rotation, rotation_degrees, flipped
            ),
            stroke_width_mils=text.stroke_width_mils,
            font_name=text.font_name or "Arial",
            is_comment=text.is_comment,
            is_designator=text.is_designator,
            is_mirrored=bool(text.is_mirrored),
            component_index=component_index,
        )
        _keep_keepout(builder.texts[-1], text)

    return footprint_has_designator_text, footprint_has_comment_text


def _add_default_component_texts_if_needed(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    designator: str,
    comment_text: str | None,
    footprint_has_designator_text: bool,
    footprint_has_comment_text: bool,
    layer_token: str,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
) -> None:
    if footprint_has_designator_text and (
        comment_text is None or footprint_has_comment_text
    ):
        return

    for spec in _default_component_text_specs(
        footprint,
        designator=designator,
        comment_text=comment_text if not footprint_has_comment_text else None,
        layer_token=layer_token,
        rotation_degrees=rotation_degrees,
    ):
        if spec["is_designator"] and footprint_has_designator_text:
            continue
        builder.add_text(
            text=str(spec["text"]),
            position_mils=_forward_transform_point(
                spec["position_mils"][0],
                spec["position_mils"][1],
                cx_mils,
                cy_mils,
                rotation_degrees,
                flipped,
            ),
            height_mils=float(spec["height_mils"]),
            layer=spec["layer"],
            rotation_degrees=float(spec["rotation_degrees"]),
            is_comment=bool(spec["is_comment"]),
            is_designator=bool(spec["is_designator"]),
            is_mirrored=bool(spec["is_mirrored"]),
            component_index=component_index,
        )


def add_missing_component_texts(
    builder: "PcbDocBuilder", component_indexes: Sequence[int]
) -> list[int]:
    """Give each listed component the Designator and Comment Texts it does not
    have, as Altium saves a placed part's (the defaults `place_footprint`
    writes): the designator above the extent of the part's own pads and
    routes, its comment Text, `Comment`, below it. Returns the new Texts'
    indexes. Altium reads a part saved without them as `Designator1` and
    `Comment`, drawn at the board origin."""
    from .altium_pcbdoc import _reverse_transform_point

    added: list[int] = []
    for index in component_indexes:
        component = builder.components[index]
        has_designator = any(
            text.component_index == index and text.is_designator
            for text in builder.texts
        )
        has_comment = any(
            text.component_index == index and text.is_comment for text in builder.texts
        )
        if has_designator and has_comment:
            continue
        cx = component.get_x_mils()
        cy = component.get_y_mils()
        rotation = component.get_rotation_degrees()
        layer_token = _normalize_component_layer(component.get_layer_normalized())
        flipped = layer_token == "BOTTOM"
        points = [
            (float(pad.x) / 10_000.0, float(pad.y) / 10_000.0)
            for pad in builder.pads
            if pad.component_index == index
        ]
        for track in builder.tracks:
            if track.component_index == index:
                points.append((track.start_x / 10_000.0, track.start_y / 10_000.0))
                points.append((track.end_x / 10_000.0, track.end_y / 10_000.0))
        local = [
            _reverse_transform_point(x, y, cx, cy, rotation, flipped) for x, y in points
        ]
        bounds = (
            (
                min(x for x, _ in local),
                min(y for _, y in local),
                max(x for x, _ in local),
                max(y for _, y in local),
            )
            if local
            else (-50.0, -50.0, 50.0, 50.0)
        )
        for spec in _default_text_specs_in_bounds(
            bounds,
            designator=component.designator,
            comment_text=None if has_comment else "Comment",
            layer_token=layer_token,
            rotation_degrees=rotation,
        ):
            if spec["is_designator"] and has_designator:
                continue
            builder.add_text(
                text=str(spec["text"]),
                position_mils=_forward_transform_point(
                    spec["position_mils"][0],
                    spec["position_mils"][1],
                    cx,
                    cy,
                    rotation,
                    flipped,
                ),
                height_mils=float(spec["height_mils"]),
                layer=spec["layer"],
                rotation_degrees=float(spec["rotation_degrees"]),
                is_comment=bool(spec["is_comment"]),
                is_designator=bool(spec["is_designator"]),
                is_mirrored=bool(spec["is_mirrored"]),
                component_index=index,
            )
            added.append(len(builder.texts) - 1)
    return added


def _add_placed_pads(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    pad_nets: Mapping[str, str] | None,
    placement_copper_layer_id: int | None,
    notes: list[str] | None = None,
) -> None:
    v7_layer_flip_map = _component_v7_layer_flip_map(builder)
    for pad in footprint.pads:
        net = _pad_net_by_number(pad, pad_nets)
        custom_shape = getattr(pad, "custom_shape", None)
        if custom_shape is not None:
            _add_placed_custom_pad(
                builder,
                pad,
                component_index=component_index,
                cx_mils=cx_mils,
                cy_mils=cy_mils,
                rotation_degrees=rotation_degrees,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                pad_nets=pad_nets,
                placement_copper_layer_id=placement_copper_layer_id,
                notes=notes,
            )
            continue
        placed = _placed_pad_record(
            pad,
            cx_mils=cx_mils,
            cy_mils=cy_mils,
            rotation_degrees=rotation_degrees,
            flipped=flipped,
            layer_flip_map=layer_flip_map,
            v7_layer_flip_map=v7_layer_flip_map,
            placement_copper_layer_id=placement_copper_layer_id,
        )
        # Altium saves a placed Rule-mode pad's mask caches from the board's
        # rules, not the library's: each side whose mode is Rule (or 0, read
        # as Rule) follows them, as an authored pad's does
        # (``PcbDocBuilder._save_rule_mask_caches``).
        builder._follow_mask_rules(placed, solder=True, paste=True)
        builder._append_authored_pad(
            placed,
            net=net,
            net_width_mils=placed._from_internal_units(
                max(int(placed.top_width), int(placed.top_height))
            ),
            component_index=component_index,
        )


def _placed_pad_record(
    pad: "AltiumPcbPad",
    *,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    v7_layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> "AltiumPcbPad":
    """
    The library Pad as placed: a copy of its whole record in board space.

    Altium places a footprint by replicating its primitives
    (a component replicated with its children, each pad replicated), so a
    placed Pad keeps everything its library record stores: stack mode and
    per-layer bodies, alternate shapes and corner radii, drill, slot and
    tolerances, mask and paste expansions and modes, testpoint and tenting
    flags, copper offsets, removed lands and thermal relief profiles. Only
    position, rotation, layer and owner change; a bottom placement also
    mirrors the Pad's sided state (`AltiumPcbPad._mirror_to_opposite_side`).
    """
    placed = copy.deepcopy(pad)
    placed.custom_shape = None
    x_mils, y_mils = _forward_transform_point(
        pad.x_mils, pad.y_mils, cx_mils, cy_mils, rotation_degrees, flipped
    )
    placed.x = mil_to_internal_units(x_mils)
    placed.y = mil_to_internal_units(y_mils)
    placed.rotation = _forward_transform_angle(pad.rotation, rotation_degrees, flipped)
    if flipped:
        placed._mirror_to_opposite_side(layer_flip_map, v7_layer_flip_map)
    placed.layer = _transform_placed_primitive_layer(
        pad.layer,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    placed.layer_v7_save_id = _placed_v7_saved_layer(
        pad, placed.layer, flipped=flipped, v7_layer_flip_map=v7_layer_flip_map
    )
    # A library Pad has no board net, polygon or union.
    placed.net_index = None
    placed.polygon_index = PCB_UNLINKED_INDEX
    placed.union_index = _NO_UNION_INDEX
    placed.pad_user_union_index = 0
    _clear_raw_cache(placed)
    return placed


def _placed_v7_saved_layer(
    pad: "AltiumPcbPad",
    layer: int,
    *,
    flipped: bool,
    v7_layer_flip_map: dict[int, int],
) -> int | None:
    """The placed Pad's saved V7 layer, kept absent when the library had none."""
    saved = pad.layer_v7_save_id
    if saved in (None, 0) or int(layer) == int(pad.layer):
        return saved
    if flipped and (mapped := v7_layer_flip_map.get(int(saved))) is not None:
        return mapped
    return legacy_layer_to_v7_save_id(int(layer))


def _copy_custom_anchor_stack(
    anchor: "AltiumPcbPad", source: "AltiumPcbPad", *, flipped: bool
) -> None:
    """Copy a local or full stack from a footprint custom-pad anchor."""
    mode = int(getattr(source, "pad_mode", 0) or 0)
    if mode == 0:
        return
    top_w, top_h, top_s = (
        int(source.top_width),
        int(source.top_height),
        int(source.top_shape),
    )
    bot_w, bot_h, bot_s = (
        int(source.bot_width),
        int(source.bot_height),
        int(source.bot_shape),
    )
    if flipped:
        top_w, top_h, top_s, bot_w, bot_h, bot_s = (
            bot_w,
            bot_h,
            bot_s,
            top_w,
            top_h,
            top_s,
        )
    anchor.pad_mode = mode
    anchor.width, anchor.height, anchor.shape = top_w, top_h, top_s
    anchor.top_width, anchor.top_height, anchor.top_shape = top_w, top_h, top_s
    anchor.mid_width = int(source.mid_width)
    anchor.mid_height = int(source.mid_height)
    anchor.mid_shape = int(source.mid_shape)
    anchor.bot_width, anchor.bot_height, anchor.bot_shape = bot_w, bot_h, bot_s
    anchor.inner_size_x = (
        list(source.inner_size_x) if source.inner_size_x else [anchor.mid_width] * 29
    )
    anchor.inner_size_y = (
        list(source.inner_size_y) if source.inner_size_y else [anchor.mid_height] * 29
    )
    anchor.inner_shape = (
        list(source.inner_shape) if source.inner_shape else [anchor.mid_shape] * 29
    )
    alt_shape = list(source.alt_shape)
    corner_radius = list(source.corner_radius)
    if flipped:
        if len(alt_shape) > 31:
            alt_shape[0], alt_shape[31] = alt_shape[31], alt_shape[0]
        if len(corner_radius) > 31:
            corner_radius[0], corner_radius[31] = corner_radius[31], corner_radius[0]
    anchor.alt_shape = alt_shape
    anchor.corner_radius = corner_radius
    anchor._subrecord6_override_raw = source._subrecord6_override_raw
    anchor.full_stack_layer_entries = list(source.full_stack_layer_entries)


def _copy_custom_anchor_state(
    anchor: "AltiumPcbPad", source: "AltiumPcbPad", *, flipped: bool
) -> None:
    """
    Give a placed custom Pad's anchor the library anchor's drill, tolerance,
    mask and sided flag state; its bodies are placed as Regions. A drilled
    custom pad keeps its Multi-Layer anchor.
    """
    if source.layer == PcbLayer.MULTI_LAYER.value and source.hole_size > 0:
        anchor.layer = PcbLayer.MULTI_LAYER.value
        anchor.layer_v7_save_id = legacy_layer_to_v7_save_id(anchor.layer)
    _copy_custom_anchor_stack(anchor, source, flipped=flipped)
    anchor.hole_size = int(source.hole_size)
    anchor.is_plated = bool(source.is_plated)
    anchor.hole_shape = int(source.hole_shape)
    anchor.slot_size = int(source.slot_size)
    slot_rotation = float(source.slot_rotation)
    anchor.slot_rotation = (
        -slot_rotation if flipped and slot_rotation else slot_rotation
    )
    if source._has_hole_tolerances:
        anchor.hole_positive_tolerance = source.hole_positive_tolerance
        anchor.hole_negative_tolerance = source.hole_negative_tolerance
    anchor.soldermask_expansion_mode = int(source.soldermask_expansion_mode)
    anchor.soldermask_expansion_manual = int(source.soldermask_expansion_manual)
    anchor.pastemask_expansion_mode = int(source.pastemask_expansion_mode)
    anchor.pastemask_expansion_manual = int(source.pastemask_expansion_manual)
    anchor.jumper_id = int(source.jumper_id)
    sided = (
        ("is_tenting_top", "is_tenting_bottom"),
        ("is_test_fab_top", "is_test_fab_bottom"),
        ("is_assy_test_point_top", "is_assy_test_point_bottom"),
    )
    for top, bottom in sided:
        top_value = bool(getattr(source, top))
        bottom_value = bool(getattr(source, bottom))
        if flipped:
            top_value, bottom_value = bottom_value, top_value
        setattr(anchor, top, top_value)
        setattr(anchor, bottom, bottom_value)


def _vertices_to_points_mils(
    vertices: Sequence[object] | None,
) -> list[tuple[float, float]]:
    points = [
        (float(getattr(vertex, "x_mils")), float(getattr(vertex, "y_mils")))
        for vertex in list(vertices or [])
    ]
    if len(points) >= 2 and points[0] == points[-1]:
        return points[:-1]
    return points


def _custom_shape_region_ids(footprint: "AltiumPcbFootprint") -> set[int]:
    region_ids: set[int] = set()
    for pad in footprint.pads:
        custom_shape = getattr(pad, "custom_shape", None)
        if custom_shape is None:
            continue
        iter_layer_shapes = getattr(custom_shape, "iter_layer_shapes", None)
        if not callable(iter_layer_shapes):
            continue
        for layer_shape in cast(Sequence[object], iter_layer_shapes()):
            region = getattr(layer_shape, "region", None)
            if region is not None:
                region_ids.add(id(region))
            shape_region = getattr(layer_shape, "shape_region", None)
            if shape_region is not None:
                region_ids.add(id(shape_region))
    return region_ids


def _custom_pad_layer_shape_geometry(
    layer_shape: object,
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    source_region = getattr(layer_shape, "region", None) or getattr(
        layer_shape,
        "shape_region",
        None,
    )
    if source_region is None:
        return [], []
    raw_outline = getattr(source_region, "outline_vertices", None)
    outline = _vertices_to_points_mils(
        raw_outline if isinstance(raw_outline, Sequence) else None
    )
    raw_holes = getattr(source_region, "hole_vertices", None)
    holes = []
    if isinstance(raw_holes, Sequence):
        holes = [
            _vertices_to_points_mils(hole if isinstance(hole, Sequence) else None)
            for hole in raw_holes
        ]
    return outline, holes


def _transform_points(
    points: list[tuple[float, float]],
    *,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
) -> list[tuple[float, float]]:
    return [
        _forward_transform_point(
            point_x,
            point_y,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        for point_x, point_y in points
    ]


def _ordered_custom_pad_layer_shapes(pad: "AltiumPcbPad") -> list[object]:
    custom_shape = getattr(pad, "custom_shape", None)
    if custom_shape is None:
        return []
    iter_layer_shapes = getattr(custom_shape, "iter_layer_shapes", None)
    if not callable(iter_layer_shapes):
        return []
    shapes = list(cast(Sequence[object], iter_layer_shapes()))
    primary = getattr(custom_shape, "primary_layer_shape", None)
    if primary is not None and primary in shapes:
        return [primary] + [shape for shape in shapes if shape is not primary]
    return shapes


def _stack_ordered_placed_shapes(
    layer_shapes: list[object], layer_flip_map: dict[int, int]
) -> list[object]:
    """
    A flipped custom pad's bodies in stack order of their placed layers, Top
    first, as Altium saves them on either side.
    """

    def placed_order(shape: object) -> int:
        layer = _flip_layer(int(getattr(shape, "layer", 0)), layer_flip_map)
        try:
            return layer if PcbLayer(layer).is_copper() else _AFTER_COPPER
        except ValueError:
            return _AFTER_COPPER

    return sorted(layer_shapes, key=placed_order)


def written_custom_pad_shapes(
    pad: "AltiumPcbPad", *, flipped: bool, layer_flip_map: dict[int, int]
) -> list["AltiumPcbCustomPadLayerShape"]:
    """
    The bodies `_add_placed_custom_pad` writes for `pad`, in written order:
    its primary first, a flipped pad's in stack order of their placed
    layers, no body whose outline has fewer than 3 points, and no later body
    on a paste or solder mask layer, which Altium would take as the pad's
    one shape.
    """
    layer_shapes = cast(
        list["AltiumPcbCustomPadLayerShape"], _ordered_custom_pad_layer_shapes(pad)
    )
    if flipped:
        layer_shapes = cast(
            list["AltiumPcbCustomPadLayerShape"],
            _stack_ordered_placed_shapes(list(layer_shapes), layer_flip_map),
        )
    return layer_shapes[:1] + [
        shape
        for shape in layer_shapes[1:]
        if len(_custom_pad_layer_shape_geometry(shape)[0]) >= 3
        and not _is_film_layer(int(shape.layer or 0))
    ]


def _is_film_layer(layer_id: int) -> bool:
    """A paste or solder mask layer, as a footprint's layer id."""
    return layer_id in {
        int(PcbLayer.TOP_PASTE),
        int(PcbLayer.BOTTOM_PASTE),
        int(PcbLayer.TOP_SOLDER),
        int(PcbLayer.BOTTOM_SOLDER),
    }


def _warn_skipped_film_bodies(pad: "AltiumPcbPad", notes: list[str] | None) -> None:
    """
    A `UserWarning` for each paste or solder body of `pad` placement leaves
    out, also kept in `notes` when given.
    """
    shapes = cast(
        list["AltiumPcbCustomPadLayerShape"], _ordered_custom_pad_layer_shapes(pad)
    )
    for shape in shapes[1:]:
        layer_id = int(shape.layer or 0)
        if _is_film_layer(layer_id):
            message = (
                f"custom pad {str(pad.designator)!r} placed without its "
                f"{PcbLayer(layer_id).name} body: Altium would take it as the "
                "pad's one shape"
            )
            if notes is not None:
                notes.append(message)
            warnings.warn(message, UserWarning, stacklevel=4)


def _add_placed_custom_pad(
    builder: "PcbDocBuilder",
    pad: "AltiumPcbPad",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    pad_nets: Mapping[str, str] | None,
    placement_copper_layer_id: int | None,
    notes: list[str] | None = None,
) -> None:
    layer_shapes: list[object] = list(
        written_custom_pad_shapes(pad, flipped=flipped, layer_flip_map=layer_flip_map)
    )
    if not layer_shapes:
        raise NotImplementedError("Custom pad has no source layer shape")
    _warn_skipped_film_bodies(pad, notes)

    primary_shape = layer_shapes[0]
    outline, holes = _custom_pad_layer_shape_geometry(primary_shape)
    if len(outline) < 3:
        raise NotImplementedError("Custom pad outline requires at least 3 points")
    position = _forward_transform_point(
        float(getattr(pad, "x_mils")),
        float(getattr(pad, "y_mils")),
        cx_mils,
        cy_mils,
        rotation_degrees,
        flipped,
    )
    primary_layer = _transform_placed_primitive_layer(
        int(getattr(primary_shape, "layer", getattr(pad, "layer", PcbLayer.TOP))),
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    builder.add_custom_pad(
        designator=str(getattr(pad, "designator", "")),
        position_mils=position,
        outline_points_mils=_transform_points(
            outline,
            cx_mils=cx_mils,
            cy_mils=cy_mils,
            rotation_degrees=rotation_degrees,
            flipped=flipped,
        ),
        layer=primary_layer,
        anchor_width_mils=float(pad._from_internal_units(pad.top_width)),
        anchor_height_mils=float(pad._from_internal_units(pad.top_height)),
        anchor_rotation_degrees=_forward_transform_angle(
            float(getattr(pad, "rotation", 0.0)),
            rotation_degrees,
            flipped,
        ),
        anchor_shape=int(getattr(pad, "effective_top_shape", 1)),
        hole_points_mils=[
            _transform_points(
                hole,
                cx_mils=cx_mils,
                cy_mils=cy_mils,
                rotation_degrees=rotation_degrees,
                flipped=flipped,
            )
            for hole in holes
        ],
        outline_points_are_local=False,
        net=_pad_net_by_number(pad, pad_nets),
        component_index=component_index,
    )

    authored_pad = builder.pads[-1]
    _copy_custom_anchor_state(authored_pad, pad, flipped=flipped)
    zero_based_pad_index = len(builder.pads) - 1
    for layer_shape in layer_shapes[1:]:
        extra_outline, extra_holes = _custom_pad_layer_shape_geometry(layer_shape)
        if len(extra_outline) < 3:
            continue
        builder._add_custom_pad_layer_shape(
            pad=authored_pad,
            zero_based_pad_index=zero_based_pad_index,
            outline_points_mils=_transform_points(
                extra_outline,
                cx_mils=cx_mils,
                cy_mils=cy_mils,
                rotation_degrees=rotation_degrees,
                flipped=flipped,
            ),
            layer=_transform_placed_primitive_layer(
                int(getattr(layer_shape, "layer", primary_layer)),
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                placement_copper_layer_id=placement_copper_layer_id,
            ),
            hole_points_mils=[
                _transform_points(
                    hole,
                    cx_mils=cx_mils,
                    cy_mils=cy_mils,
                    rotation_degrees=rotation_degrees,
                    flipped=flipped,
                )
                for hole in extra_holes
            ],
            component_index=component_index,
            record=builder.custom_shapes[-1],
        )


def _placed_via_manual_expansion_mils(
    via: "AltiumPcbVia", *, attr: str, flag_attr: str
) -> float | None:
    if not getattr(via, flag_attr, False):
        return None
    return getattr(via, attr) / 10000.0


def _placed_via_mask_and_tenting(
    via: "AltiumPcbVia",
    *,
    flipped: bool,
) -> tuple[bool, bool, str | None, float | None, float | None]:
    """
    Resolve a placed footprint via's tenting flags and solder-mask expansion.

    A library via with solder-mask mode 0 (cache Invalid) and tent flags set is
    cleared to untented Rule (4 mil) on both Top and Bottom placement. A Manual
    (2) via keeps its expansions and tenting, swapping Top/Bottom tenting when
    placed on the Bottom. A Rule (1) via saves Rule with 0 and 0.
    """
    mode = int(via.solder_mask_expansion_mode)
    tent_top_raw = bool(via.is_tent_top)
    tent_bottom_raw = bool(via.is_tent_bottom)
    if mode == 0 and (tent_top_raw or tent_bottom_raw):
        default_mils = VIA_TENTING_DEFAULT_SOLDER_MASK_EXPANSION_IU / 10000.0
        return False, False, "rule", default_mils, default_mils
    tent_top, tent_bottom = (
        (tent_bottom_raw, tent_top_raw) if flipped else (tent_top_raw, tent_bottom_raw)
    )
    if mode == 1:
        return tent_top, tent_bottom, "rule", 0.0, 0.0
    if mode == 2:
        top_mils = _placed_via_manual_expansion_mils(
            via,
            attr="soldermask_expansion_front",
            flag_attr="_has_soldermask_expansion_front",
        )
        bottom_mils = _placed_via_manual_expansion_mils(
            via,
            attr="soldermask_expansion_back",
            flag_attr="_has_soldermask_expansion_back",
        )
        return tent_top, tent_bottom, None, top_mils, bottom_mils
    return tent_top, tent_bottom, None, None, None


def _add_placed_vias(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    notes: list[str] | None = None,
) -> None:
    for via in footprint.vias:
        position = _forward_transform_point(
            via.x_mils,
            via.y_mils,
            cx_mils,
            cy_mils,
            rotation_degrees,
            flipped,
        )
        tent_top, tent_bottom, mask_mode, mask_top_mils, mask_bottom_mils = (
            _placed_via_mask_and_tenting(via, flipped=flipped)
        )
        builder.add_via(
            position_mils=position,
            diameter_mils=via.diameter_mils,
            hole_size_mils=via.hole_size_mils,
            layer_start=via.layer_start,
            layer_end=via.layer_end,
            ipc4761_via_type=via.ipc4761_via_type,
            ipc4761_features=()
            if via.via_structure is None
            else tuple(via.via_structure.features),
            propagation_delay_ps=via.propagation_delay_ps,
            hole_positive_tolerance_mils=via.hole_positive_tolerance_mils,
            hole_negative_tolerance_mils=via.hole_negative_tolerance_mils,
            is_tent_top=tent_top,
            is_tent_bottom=tent_bottom,
            solder_mask_expansion_top_mils=mask_top_mils,
            solder_mask_expansion_bottom_mils=mask_bottom_mils,
            solder_mask_expansion=mask_mode,
            is_test_fab_top=via.is_test_fab_top,
            is_test_fab_bottom=via.is_test_fab_bottom,
            is_assy_testpoint_top=via.is_assy_testpoint_top,
            is_assy_testpoint_bottom=via.is_assy_testpoint_bottom,
            component_index=component_index,
        )
        # Altium's placement keeps the footprint via's lock, mask-from-hole-edge,
        # local stack, thermal relief profile and removed lands.
        placed = builder.vias[-1]
        _keep_placed_via_state(placed, via, notes)


def _keep_placed_via_state(
    placed: "AltiumPcbVia",
    via: "AltiumPcbVia",
    notes: list[str] | None,
) -> None:
    """
    Give the placed via the footprint via's lock, mask-from-hole-edge,
    top-middle-bottom local stack, single thermal relief profile and removed
    lands. On the Bottom, local-stack diameters and removed lands stay as the
    footprint saves them, not mirrored.
    """
    placed.is_locked = bool(via.is_locked)
    if via.soldermask_expansion_from_hole_edge:
        placed.soldermask_expansion_from_hole_edge = True
    _keep_via_local_stack(placed, via)
    _keep_via_thermal_profile(placed, via, notes)
    removed = [
        PcbLayer(int(PcbLayer.TOP) + index)
        for index, gone in enumerate(via.is_pad_removed)
        if gone
    ]
    if removed:
        placed.remove_copper_lands(removed)


def _keep_via_local_stack(placed: "AltiumPcbVia", via: "AltiumPcbVia") -> bool:
    if int(via.via_mode) != int(PcbViaMode.LOCAL_STACK):
        return False
    if len(via.diameter_by_layer) < 32:
        return False
    top = int(via.diameter_by_layer[0])
    middle = int(via.diameter_by_layer[1])
    bottom = int(via.diameter_by_layer[31])
    placed.via_mode = int(PcbViaMode.LOCAL_STACK)
    placed.diameter_by_layer = [top] + [middle] * 30 + [bottom]
    return True


def _keep_via_thermal_profile(
    placed: "AltiumPcbVia",
    via: "AltiumPcbVia",
    notes: list[str] | None,
) -> None:
    profiles = via.thermal_profiles
    if not profiles:
        return
    if len(profiles) == 1:
        placed.set_thermal_profile(profiles[0])
        return
    message = (
        f"PcbLib Via placed without its {len(profiles)} thermal relief "
        "profiles; a placed via keeps a profile only when its table holds "
        "exactly one"
    )
    if notes is not None:
        notes.append(message)
    warnings.warn(message, UserWarning, stacklevel=6)


def _add_placed_regions(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
    placement_copper_layer_id: int | None,
) -> None:
    custom_region_ids = _custom_shape_region_ids(footprint)
    for region in footprint.regions:
        if id(region) in custom_region_ids:
            continue
        outline = [
            _forward_transform_point(
                vertex.x_mils,
                vertex.y_mils,
                cx_mils,
                cy_mils,
                rotation_degrees,
                flipped,
            )
            for vertex in region.outline_vertices
        ]
        holes = [
            [
                _forward_transform_point(
                    vertex.x_mils,
                    vertex.y_mils,
                    cx_mils,
                    cy_mils,
                    rotation_degrees,
                    flipped,
                )
                for vertex in hole
            ]
            for hole in region.hole_vertices
        ]
        builder.add_region(
            outline_points_mils=outline,
            hole_points_mils=holes,
            layer=_transform_placed_primitive_layer(
                region.layer,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                placement_copper_layer_id=placement_copper_layer_id,
            ),
            is_keepout=bool(region.is_keepout),
            keepout_restrictions=int(region.keepout_restrictions),
            region_kind=region.region_kind,
            cavity_height_mils=region.cavity_height_mils,
            component_index=component_index,
        )


def _resolve_body_model_entries(
    footprint: "AltiumPcbFootprint",
    source_pcblib: "AltiumPcbLib | None",
) -> dict[int, tuple["AltiumPcbModel", bytes]]:
    if not footprint.component_bodies or source_pcblib is None:
        return {}
    resolved_entries = resolve_footprint_body_model_entries(
        footprint,
        collect_pcblib_embedded_model_entries(
            source_pcblib.raw_models_data,
            source_pcblib.raw_models,
        ),
    )
    return {id(body): (model, payload) for body, model, payload in resolved_entries}


def _add_placed_component_bodies(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    component_index: int,
    source_pcblib: "AltiumPcbLib | None",
    cx_mils: float,
    cy_mils: float,
    rotation_degrees: float,
    flipped: bool,
    layer_flip_map: dict[int, int],
) -> None:
    body_model_entries = _resolve_body_model_entries(footprint, source_pcblib)
    for body in footprint.component_bodies:
        resolved_model = body_model_entries.get(id(body))
        if bool(getattr(body, "model_is_embedded", False)) and resolved_model is None:
            raise NotImplementedError(
                "Embedded 3D model placement requires source_pcblib for payload resolution"
            )

        placed_body = _transform_component_body_into_board(
            body,
            cx_mils=cx_mils,
            cy_mils=cy_mils,
            rotation_degrees=rotation_degrees,
            flipped=flipped,
            layer_flip_map=layer_flip_map,
        )
        if resolved_model is not None:
            model, payload = resolved_model
            authored_model = builder.add_embedded_model(
                name=model.name,
                model_data=payload,
                model_id=model.id,
                rotation_x_degrees=float(model.rotation_x),
                rotation_y_degrees=float(model.rotation_y),
                rotation_z_degrees=float(model.rotation_z),
                z_offset_mil=float(model.z_offset) / 10000.0,
                checksum=int(model.checksum),
                model_source=str(model.model_source or "Undefined"),
                data_is_compressed=True,
            )
            placed_body.model_id = authored_model.id
            placed_body.model_name = str(authored_model.name)
            placed_body.model_checksum = int(authored_model.checksum) & 0xFFFFFFFF
            placed_body.model_is_embedded = True
            model_source = str(authored_model.model_source or "")
            placed_body.model_source = model_source + (
                "\x00" if model_source and not model_source.endswith("\x00") else ""
            )
        builder.add_component_body(placed_body, component_index=component_index)


def _is_copper_pad_layer(layer: int) -> bool:
    """A pad on copper: a signal or plane layer, or the Multi-Layer."""
    try:
        known = PcbLayer(int(layer))
    except ValueError:
        return False
    return (
        known.is_copper() or known.is_internal_plane() or known == PcbLayer.MULTI_LAYER
    )


def _pad_net_by_number(pad: object, pad_nets: Mapping[str, str] | None) -> str | None:
    """A pad's net by its number, for a copper pad only."""
    if pad_nets is None or not _is_copper_pad_layer(int(getattr(pad, "layer", 0))):
        return None
    return pad_nets.get(str(getattr(pad, "designator", "")))


def _validate_placed_pads(
    footprint: "AltiumPcbFootprint", pad_nets: Mapping[str, str] | None
) -> None:
    """
    Refuse a pad name or a pad net before the component or any primitive is
    added. An empty net name nets no pad, as the Rust placement takes it.
    """
    for pad in footprint.pads:
        validate_pad_designator_number(str(pad.designator))
        net_name = _pad_net_by_number(pad, pad_nets)
        if net_name:
            validate_authored_net_name(net_name)


def count_placed_texts(footprint: "AltiumPcbFootprint") -> int:
    """
    The Texts a placement that always adds a missing comment Text places:
    the footprint's, then a designator and a comment Text where it has none.
    """
    texts = list(footprint.texts)
    designator = any(bool(getattr(text, "is_designator", False)) for text in texts)
    comment = any(bool(getattr(text, "is_comment", False)) for text in texts)
    return len(texts) + (not designator) + (not comment)


def place_footprint_into_builder(
    builder: "PcbDocBuilder",
    footprint: "AltiumPcbFootprint",
    *,
    designator: str,
    position_mils: tuple[float, float],
    layer: str | PcbLayer | int = "TOP",
    rotation_degrees: float = 0.0,
    source_footprint_library: str = "",
    comment_text: str | None = None,
    comment_visible: bool = False,
    component_parameters: Mapping[str, str] | None = None,
    pad_nets: Mapping[str, str] | None = None,
    source_pcblib: "AltiumPcbLib | None" = None,
    component_guid: uuid.UUID | None = None,
    component_unique_id: str | None = None,
    notes: list[str] | None = None,
) -> int:
    """
    Place one `AltiumPcbFootprint` onto the board through the builder path.

    `pad_nets` nets pads by number, every copper pad of the number: Altium
    saves one component's copper pads of one number on one net, and netless
    paste and solder pads beside them.

    Embedded 3D model placement requires `source_pcblib` so model payloads can
    be resolved from the source library.
    """
    _validate_placed_pads(footprint, pad_nets)
    layer_token = _normalize_component_layer(layer)
    flipped = layer_token == "BOTTOM"
    placement_copper_layer_id = _component_copper_layer_id(layer_token)
    cx_mils, cy_mils = position_mils
    layer_flip_map = _component_layer_flip_map(builder)
    source_pcblib = _maybe_load_source_pcblib(source_pcblib, source_footprint_library)
    footprint_has_designator_text = any(
        bool(getattr(text, "is_designator", False)) for text in footprint.texts
    )
    footprint_has_comment_text = any(
        bool(getattr(text, "is_comment", False)) for text in footprint.texts
    )
    effective_comment_on = bool(comment_visible) and (
        comment_text is not None or footprint_has_comment_text
    )

    component_index = builder.add_component(
        designator=designator,
        footprint=footprint.name,
        position_mils=position_mils,
        layer=layer_token,
        rotation_degrees=rotation_degrees,
        source_footprint_library=source_footprint_library,
        comment_on=effective_comment_on,
        description=str(footprint.parameters.get("DESCRIPTION", "") or ""),
        parameters=dict(component_parameters or {}),
        unique_id=component_unique_id,
        guid=component_guid,
    )

    _add_placed_tracks(
        builder,
        footprint,
        component_index=component_index,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    _add_placed_arcs(
        builder,
        footprint,
        component_index=component_index,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    _add_placed_fills(
        builder,
        footprint,
        component_index=component_index,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    footprint_has_designator_text, footprint_has_comment_text = _add_placed_texts(
        builder,
        footprint,
        component_index=component_index,
        designator=designator,
        comment_text=comment_text,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    _add_default_component_texts_if_needed(
        builder,
        footprint,
        component_index=component_index,
        designator=designator,
        comment_text=comment_text,
        footprint_has_designator_text=footprint_has_designator_text,
        footprint_has_comment_text=footprint_has_comment_text,
        layer_token=layer_token,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
    )
    _add_placed_pads(
        builder,
        footprint,
        component_index=component_index,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        pad_nets=pad_nets,
        placement_copper_layer_id=placement_copper_layer_id,
        notes=notes,
    )
    _add_placed_vias(
        builder,
        footprint,
        component_index=component_index,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        notes=notes,
    )
    _add_placed_regions(
        builder,
        footprint,
        component_index=component_index,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
        placement_copper_layer_id=placement_copper_layer_id,
    )
    _add_placed_component_bodies(
        builder,
        footprint,
        component_index=component_index,
        source_pcblib=source_pcblib,
        cx_mils=cx_mils,
        cy_mils=cy_mils,
        rotation_degrees=rotation_degrees,
        flipped=flipped,
        layer_flip_map=layer_flip_map,
    )

    return component_index
