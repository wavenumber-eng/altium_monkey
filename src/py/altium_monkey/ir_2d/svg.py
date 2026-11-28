"""Direct canonical IR 2D to SVG renderer.

This adapter consumes the generated ``Ir2DScene`` carrier. It deliberately
does not translate through a retired parallel scene contract. Analytic Geom arcs
and Bezier segments remain native SVG path commands rather than being flattened
with a scale-dependent sample count.
"""

from __future__ import annotations

import base64
import html
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Literal

from altium_monkey.geom import _svg as _geom_svg
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomArc2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomDisk2D,
    GeomPath2D,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRing2D,
)
from altium_monkey.gfx.generated import (
    GfxFontTrueType,
    GfxGlyphSizingSizeXy,
    GfxGlyphSizingUniformHeight,
    GfxMarker,
)
from altium_monkey.ir_2d.generated import (
    Ir2DAreaNode,
    Ir2DCodeMarkNode,
    Ir2DGroupNode,
    Ir2DImageNode,
    Ir2DNode,
    Ir2DPathNode,
    Ir2DScene,
    Ir2DSceneInstanceNode,
    Ir2DTextNode,
)
from altium_monkey.ir_2d.resources import ResourceResolver
from msgspec import UNSET
from altium_monkey.gfx._svg_attributes import (
    DEFAULT_LAYER_COLOR as DEFAULT_LAYER_COLOR,
    _DATA_ATTRIBUTE_NAME as _DATA_ATTRIBUTE_NAME,
    _annotation_metadata as _annotation_metadata,
    _annotation_scalar as _annotation_scalar,
    _annotation_text as _annotation_text,
    _appearance_style as _appearance_style,
    _argb as _argb,
    _document_metadata as _document_metadata,
    _dom_node_id as _dom_node_id,
    _extra_attributes as _extra_attributes,
    _fmt as _fmt,
    _mm as _mm,
    _paint as _paint,
    _record_id as _record_id,
    _svg_size_attributes as _svg_size_attributes,
)

NM_PER_MM = 1_000_000.0


def _x(
    scene: Ir2DScene, value: float, *, origin_nm: tuple[float, float] | None = None
) -> float:
    converted = float(value)
    origin_x = scene.bounds.min.x if origin_nm is None else origin_nm[0]
    return _geom_svg.x(converted, origin_x_nm=origin_x)


def _y(
    scene: Ir2DScene, value: float, *, origin_nm: tuple[float, float] | None = None
) -> float:
    origin_y = scene.bounds.max.y if origin_nm is None else origin_nm[1]
    return _geom_svg.y(value, origin_y_nm=origin_y)


def _point(
    scene: Ir2DScene,
    value: Coordinate2D | GeomPoint2D | tuple[int | float, int | float],
    *,
    origin_nm: tuple[float, float] | None = None,
) -> tuple[float, float]:
    if isinstance(value, (Coordinate2D, GeomPoint2D)):
        x = value.x
        y = value.y
    else:
        x, y = value
    return _x(scene, x, origin_nm=origin_nm), _y(scene, y, origin_nm=origin_nm)


def _style(
    node: Ir2DAreaNode | Ir2DPathNode,
    *,
    layer_key: str,
    layer_materials: Mapping[str, str],
    precision: int = 6,
    opacity_override: float | None = None,
) -> str:
    return _appearance_style(
        node.appearance,
        layer_key=layer_key,
        layer_materials=layer_materials,
        precision=precision,
        opacity_override=opacity_override,
    )


def _path_endpoint_frames(
    scene: Ir2DScene,
    geometry: GeomPath2D | GeomArc2D,
    *,
    origin_nm: tuple[float, float] | None = None,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    if isinstance(geometry, GeomPath2D):
        if len(geometry.points) < 2:
            return None
        first = _point(scene, geometry.points[0], origin_nm=origin_nm)
        second = _point(scene, geometry.points[1], origin_nm=origin_nm)
        previous = _point(scene, geometry.points[-2], origin_nm=origin_nm)
        last = _point(scene, geometry.points[-1], origin_nm=origin_nm)
        return (
            (
                first[0],
                first[1],
                math.atan2(second[1] - first[1], second[0] - first[0]),
            ),
            (
                last[0],
                last[1],
                math.atan2(last[1] - previous[1], last[0] - previous[0]),
            ),
        )
    phi = math.radians(geometry.x_rot)
    cos_phi = math.cos(phi)
    sin_phi = math.sin(phi)

    def frame(angle_degrees: float, direction: float) -> tuple[float, float, float]:
        angle = math.radians(angle_degrees)
        dx = (
            geometry.rx * math.cos(angle) * cos_phi
            - geometry.ry * math.sin(angle) * sin_phi
        )
        dy = (
            geometry.rx * math.cos(angle) * sin_phi
            + geometry.ry * math.sin(angle) * cos_phi
        )
        tangent_x = (
            -geometry.rx * math.sin(angle) * cos_phi
            - geometry.ry * math.cos(angle) * sin_phi
        )
        tangent_y = (
            -geometry.rx * math.sin(angle) * sin_phi
            + geometry.ry * math.cos(angle) * cos_phi
        )
        point = _point(
            scene, (geometry.center.x + dx, geometry.center.y + dy), origin_nm=origin_nm
        )
        return (
            point[0],
            point[1],
            math.atan2(-direction * tangent_y, direction * tangent_x),
        )

    direction = -1.0 if geometry.sweep_angle < 0 else 1.0
    return (
        frame(geometry.start_angle, direction),
        frame(geometry.start_angle + geometry.sweep_angle, direction),
    )


def _marker_svg(
    marker: GfxMarker,
    *,
    x: float,
    y: float,
    angle: float,
    layer_key: str,
    layer_materials: Mapping[str, str],
    precision: int = 6,
) -> str:
    length = _mm(marker.length_nm if marker.length_nm is not UNSET else 2_000_000)
    width = _mm(marker.width_nm if marker.width_nm is not UNSET else length * NM_PER_MM)
    half_width = width / 2.0
    if marker.shape == "arrow_open":
        path = f"M {-length} {-half_width} L 0 0 L {-length} {half_width}"
    elif marker.shape == "arrow":
        path = f"M 0 0 L {-length} {-half_width} L {-length} {half_width} Z"
    elif marker.shape == "circle":
        path = (
            f"M {_fmt(-length / 2, precision=precision)} 0 A {_fmt(length / 2, precision=precision)} {_fmt(half_width, precision=precision)} 0 1 0 "
            f"{_fmt(length / 2, precision=precision)} 0 A {_fmt(length / 2, precision=precision)} {_fmt(half_width, precision=precision)} 0 1 0 "
            f"{_fmt(-length / 2, precision=precision)} 0 Z"
        )
    elif marker.shape == "square":
        path = f"M {-length / 2} {-half_width} H {length / 2} V {half_width} H {-length / 2} Z"
    elif marker.shape == "bar":
        path = f"M 0 {-half_width} L 0 {half_width}"
    elif marker.shape in {"tail", "tail_filled"}:
        path = f"M {-length} 0 L 0 {-half_width} L 0 {half_width}"
        if marker.shape == "tail_filled":
            path += " Z"
    else:
        path = (
            f"M 0 0 L {-length / 2} {-half_width} L {-length} 0 "
            f"L {-length / 2} {half_width} Z"
        )
    style = _appearance_style(
        marker.appearance,
        layer_key=layer_key,
        layer_materials=layer_materials,
        precision=precision,
    )
    return (
        f'<g transform="translate({_fmt(x, precision=precision)} {_fmt(y, precision=precision)}) rotate({_fmt(math.degrees(angle), precision=precision)})">'
        f'<path d="{path}" {style}/></g>'
    )


def _require_frame_pair(
    origin_nm: tuple[float, float] | None,
    size_mm: tuple[float, float] | None,
) -> None:
    if (origin_nm is None) != (size_mm is None):
        raise ValueError("origin_nm and size_mm must be supplied together")


def _document_dimensions(
    scene: Ir2DScene, size_mm: tuple[float, float] | None
) -> tuple[float, float]:
    if size_mm is not None:
        return size_mm
    return (
        _mm(scene.bounds.max.x - scene.bounds.min.x),
        _mm(scene.bounds.max.y - scene.bounds.min.y),
    )


def _identity_meter(
    *,
    body_id: str | None,
    layer_ids: Mapping[str, str] | None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None,
    include_metadata: bool,
    metadata_payload: Mapping[str, object] | None,
) -> set[str] | None:
    requested = (
        body_id is not None
        or layer_ids
        or node_ids
        or (include_metadata and metadata_payload is not None)
    )
    return set() if requested else None


def _layer_attributes(
    key: str,
    name: str,
    *,
    layer_ids: Mapping[str, str] | None,
    attributes: Mapping[str, Mapping[str, str]] | None,
    include_metadata: bool,
    used_ids: set[str] | None,
    layer_masks: Mapping[str, str] | None = None,
) -> str:
    requested_id = key if layer_ids is None else layer_ids.get(key, key)
    parts = [f'id="{html.escape(_record_id(requested_id, used_ids))}"']
    mask_id = None if layer_masks is None else layer_masks.get(key)
    if mask_id is not None:
        parts.append('mask="url(#' + html.escape(mask_id, quote=True) + ')"')
    if include_metadata:
        values = {"data-layer-name": name}
        if attributes is not None:
            values.update(attributes.get(key, {}))
        parts.extend(_extra_attributes(values, reserved={"data-element-key"}))
    return " ".join(parts)


def _node_identity_attributes(
    node_key: str,
    instance_path: tuple[str, ...],
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None,
    used_ids: set[str] | None,
    scope: tuple[str, str, str, tuple[str, ...]],
) -> tuple[str | None, list[str]]:
    requested_id = None if node_ids is None else node_ids.get(scope)
    if node_ids is not None and scope in node_ids and requested_id is None:
        return None, []
    resolved_id = (
        _dom_node_id(node_key, instance_path) if requested_id is None else requested_id
    )
    escaped_id = html.escape(_record_id(resolved_id, used_ids))
    return requested_id, [f'id="{escaped_id}"']


def _attrs(
    node: Ir2DNode,
    *,
    instance_path: tuple[str, ...] = (),
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    scene_key: str = "",
    layer_key: str = "",
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
) -> str:
    requested_id, attrs = _node_identity_attributes(
        str(node.key),
        instance_path,
        node_ids,
        used_ids,
        (scene_key, layer_key, str(node.key), instance_path),
    )
    element_key = _element_key(
        requested_id,
        node_element_keys,
        (scene_key, layer_key, str(node.key), instance_path),
    )
    if not include_metadata:
        return " ".join(attrs)
    if element_key is not None:
        attrs.append('data-element-key="' + html.escape(element_key) + '"')
    links = getattr(node, "object_links", UNSET)
    if links is not UNSET:
        primary = next((link for link in links if link.role == "primary"), links[0])
        attrs.extend(
            (
                f'data-object-ref="{html.escape(str(primary.object_ref))}"',
                f'data-object-type="{html.escape(str(primary.object_type))}"',
            )
        )
        link_payload = [
            {
                "role": link.role,
                "object_type": str(link.object_type),
                "object_ref": str(link.object_ref),
            }
            for link in links
        ]
        attrs.append(
            'data-ir-object-links="'
            + html.escape(
                json.dumps(link_payload, sort_keys=True, separators=(",", ":")),
                quote=True,
            )
            + '"'
        )
        if source_attributes is not None:
            attrs.extend(
                _extra_attributes(
                    source_attributes.get((layer_key, str(primary.object_ref))),
                    reserved={
                        "data-object-ref",
                        "data-object-type",
                        "data-ir-object-links",
                        "data-element-key",
                        "data-gfx-composite",
                        "data-gfx-stroke-composite",
                        "data-gfx-stroke-placement",
                        "data-gfx-font-kind",
                    },
                )
            )
    return " ".join(attrs)


def _path_commands(
    scene: Ir2DScene,
    path: GeomPath2D | GeomRing2D,
    *,
    closed: bool,
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
) -> str:
    if not path.points:
        return ""
    return _geom_svg.path_commands(
        path,
        closed=closed,
        precision=precision,
        origin_nm=(scene.bounds.min.x, scene.bounds.max.y)
        if origin_nm is None
        else origin_nm,
    )


def _endpoint_arc_command(
    *,
    rx_nm: float,
    ry_nm: float,
    x_rot_deg: float,
    direction: str,
    major_arc: bool,
    end: tuple[float, float],
    precision: int = 6,
) -> str:
    return _geom_svg.endpoint_arc_command(
        rx_nm=rx_nm,
        ry_nm=ry_nm,
        x_rot_deg=x_rot_deg,
        direction=direction,
        major_arc=major_arc,
        end=end,
        precision=precision,
    )


def _arc_commands(
    scene: Ir2DScene,
    arc: GeomArc2D,
    *,
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
) -> str:
    return _geom_svg.arc_commands(
        arc,
        precision=precision,
        origin_nm=(scene.bounds.min.x, scene.bounds.max.y)
        if origin_nm is None
        else origin_nm,
    )


def _area_commands(
    scene: Ir2DScene,
    area: GeomArea2D,
    *,
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
) -> str:
    if isinstance(area, GeomPlanarRegion):
        return " ".join(
            (
                _path_commands(
                    scene, ring, closed=True, precision=precision, origin_nm=origin_nm
                )
                for ring in [area.outer, *area.holes]
            )
        )
    return _geom_svg.area_commands(
        area,
        precision=precision,
        origin_nm=(scene.bounds.min.x, scene.bounds.max.y)
        if origin_nm is None
        else origin_nm,
    )


def _node_transform(
    scene: Ir2DScene,
    node: Ir2DNode,
    *,
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
) -> str:
    xform = getattr(node, "xform", UNSET)
    if xform is UNSET:
        return ""
    values = (xform.a, xform.b, xform.c, xform.d, xform.tx, xform.ty)
    if values == (1.0, 0.0, 0.0, 1.0, 0.0, 0.0):
        return ""
    return _geom_svg.transform_attribute(
        xform,
        precision=precision,
        origin_nm=(scene.bounds.min.x, scene.bounds.max.y)
        if origin_nm is None
        else origin_nm,
    )


def _render_area_node(
    scene: Ir2DScene,
    node: Ir2DAreaNode,
    *,
    layer_key: str,
    layer_materials: Mapping[str, str],
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    asset_scene: Ir2DScene,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None = None,
) -> str:
    if capsule_elements is not None:
        request = capsule_elements.get(
            (str(asset_scene.key), layer_key, str(node.key), instance_path)
        )
        if request is not None:
            return _capsule_rect_element(
                scene,
                node,
                orientation=request,
                precision=precision,
                origin_nm=origin_nm,
                attributes=_attrs(
                    node,
                    instance_path=instance_path,
                    include_metadata=include_metadata,
                    source_attributes=source_attributes,
                    node_ids=node_ids,
                    used_ids=used_ids,
                    scene_key=str(asset_scene.key),
                    layer_key=layer_key,
                    node_element_keys=node_element_keys,
                ),
                appearance=_style(
                    node,
                    layer_key=layer_key,
                    layer_materials=layer_materials,
                    precision=precision,
                    opacity_override=None
                    if node_opacities is None
                    else node_opacities.get(
                        (str(asset_scene.key), layer_key, str(node.key), instance_path)
                    ),
                ),
            )
    return f'<path {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)} d="{html.escape(_area_commands(scene, node.geometry, precision=precision, origin_nm=origin_nm))}" fill-rule="evenodd" {_style(node, layer_key=layer_key, layer_materials=layer_materials, precision=precision, opacity_override=None if node_opacities is None else node_opacities.get((str(asset_scene.key), layer_key, str(node.key), instance_path)))}/>'


def _render_path_node(
    scene: Ir2DScene,
    node: Ir2DPathNode,
    *,
    layer_key: str,
    layer_materials: Mapping[str, str],
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    asset_scene: Ir2DScene,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
) -> str:
    commands = (
        _arc_commands(scene, node.geometry, precision=precision, origin_nm=origin_nm)
        if isinstance(node.geometry, GeomArc2D)
        else _path_commands(
            scene, node.geometry, closed=False, precision=precision, origin_nm=origin_nm
        )
    )
    path_content = f'<path {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)} d="{html.escape(commands)}" {_style(node, layer_key=layer_key, layer_materials=layer_materials, precision=precision, opacity_override=None if node_opacities is None else node_opacities.get((str(asset_scene.key), layer_key, str(node.key), instance_path)))}/>'
    markers: list[str] = []
    frames = _path_endpoint_frames(scene, node.geometry, origin_nm=origin_nm)
    if frames is not None:
        start, end = frames
        if node.start_marker is not UNSET:
            markers.append(
                _marker_svg(
                    node.start_marker,
                    x=start[0],
                    y=start[1],
                    angle=start[2] + math.pi,
                    layer_key=layer_key,
                    layer_materials=layer_materials,
                    precision=precision,
                )
            )
        if node.end_marker is not UNSET:
            markers.append(
                _marker_svg(
                    node.end_marker,
                    x=end[0],
                    y=end[1],
                    angle=end[2],
                    layer_key=layer_key,
                    layer_materials=layer_materials,
                    precision=precision,
                )
            )
    return path_content + "".join(markers)


def _render_group_node(
    scene: Ir2DScene,
    node: Ir2DGroupNode,
    *,
    asset_scene: Ir2DScene,
    layer_key: str,
    layer_materials: Mapping[str, str],
    scene_resolver: Mapping[str, Ir2DScene],
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
    group_mask_id: str | None = None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None = None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None = None,
    primitive_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]
    ]
    | None = None,
    _primitive_parent_transformed: bool = False,
) -> str:
    children = "\n".join(
        (
            _render_node(
                scene,
                child,
                asset_scene=asset_scene,
                layer_key=layer_key,
                layer_materials=layer_materials,
                scene_resolver=scene_resolver,
                instance_path=instance_path,
                precision=precision,
                origin_nm=origin_nm,
                include_metadata=include_metadata,
                source_attributes=source_attributes,
                node_ids=node_ids,
                used_ids=used_ids,
                node_opacities=node_opacities,
                node_element_keys=node_element_keys,
                capsule_elements=capsule_elements,
                node_presentation_attributes=node_presentation_attributes,
                primitive_elements=primitive_elements,
                _primitive_parent_transformed=_primitive_parent_transformed
                or _has_annotation_transform(node),
            )
            for child in node.children
        )
    )
    clip = ""
    clip_attr = ""
    if node.clip is not UNSET:
        legacy_path = "".join((segment + "." for segment in instance_path))
        clip_id = _record_id(_svg_id(f"clip.{legacy_path}{node.key}"), used_ids)
        clip = f'<clipPath id="{clip_id}"><path d="{html.escape(_area_commands(scene, node.clip, precision=precision, origin_nm=origin_nm))}" fill-rule="evenodd"/></clipPath>'
        clip_attr = f' clip-path="url(#{clip_id})"'
    mask_attr = (
        f' mask="url(#{html.escape(group_mask_id)})"'
        if group_mask_id is not None
        else ""
    )
    return f"<g {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)}{mask_attr}{clip_attr}>{clip}\n{children}\n</g>"


def _text_glyph_dimensions(node: Ir2DTextNode) -> tuple[float, float]:
    font = node.style.font
    sizing = font.glyph_sizing
    if isinstance(sizing, GfxGlyphSizingUniformHeight):
        font_size_nm = sizing.height_nm
        horizontal_scale = 1.0
    elif isinstance(sizing, GfxGlyphSizingSizeXy):
        font_size_nm = sizing.y_size_nm
        horizontal_scale = sizing.x_size_nm / sizing.y_size_nm
    else:
        raise TypeError(f"unsupported GFX glyph sizing {type(sizing).__name__}")
    return font_size_nm, horizontal_scale


def _render_text_node(
    scene: Ir2DScene,
    node: Ir2DTextNode,
    *,
    layer_key: str,
    layer_materials: Mapping[str, str],
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    asset_scene: Ir2DScene,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
) -> str:
    font = node.style.font
    font_size_nm, horizontal_scale = _text_glyph_dimensions(node)
    color, opacity = _paint(
        node.style.text_paint, layer_key=layer_key, layer_materials=layer_materials
    )
    family = font.family if font.family is not UNSET else "monospace"
    weight = "700" if font.weight == "bold" else "400"
    posture = "normal" if font.posture == "upright" else font.posture
    x, y = _point(scene, node.anchor, origin_nm=origin_nm)
    decorations = []
    if node.style.decorations.underline:
        decorations.append("underline")
    if node.style.decorations.strikeout:
        decorations.append("line-through")
    text_decoration = " ".join(decorations) or "none"
    if not isinstance(font, GfxFontTrueType):
        raise TypeError(
            "stroke-font text must be realized to ordinary IR path/area geometry upstream"
        )
    text_anchor = {"left": "start", "center": "middle", "right": "end"}[
        node.horizontal_anchor
    ]
    dominant_baseline = {
        "top": "text-before-edge",
        "middle": "central",
        "bottom": "text-after-edge",
        "baseline": "alphabetic",
    }[node.vertical_anchor]
    position = f'x="{_fmt(x, precision=precision)}" y="{_fmt(y, precision=precision)}"'
    if horizontal_scale != 1.0:
        position = f'x="0" y="0" transform="translate({_fmt(x, precision=precision)} {_fmt(y, precision=precision)}) scale({_fmt(horizontal_scale, precision=precision)} 1)"'
    return (
        f'<text {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)} {position} fill="{html.escape(color)}" fill-opacity="{_fmt(opacity, precision=precision)}" font-family="{html.escape(str(family))}" font-size="{_fmt(_mm(font_size_nm), precision=precision)}" font-weight="{weight}" font-style="{posture}" text-decoration="{text_decoration}" text-anchor="{text_anchor}" dominant-baseline="{dominant_baseline}" '
        + ('data-gfx-font-kind="truetype"' if include_metadata else "")
        + f">{html.escape(node.text)}</text>"
    )


def _render_image_node(
    scene: Ir2DScene,
    node: Ir2DImageNode,
    *,
    asset_scene: Ir2DScene,
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    layer_key: str,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
) -> str:
    images = [] if asset_scene.images is UNSET else asset_scene.images
    asset = next((item for item in images if item.key == node.asset_key), None)
    if asset is None:
        raise ValueError(f"IR 2D image node {node.key} cannot resolve {node.asset_key}")
    destination = node.destination
    left = _x(scene, destination.center.x - destination.width / 2, origin_nm=origin_nm)
    top = _y(scene, destination.center.y + destination.height / 2, origin_nm=origin_nm)
    opacity = 1.0 if node.opacity is UNSET else float(node.opacity)
    return f'<image {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)} x="{_fmt(left, precision=precision)}" y="{_fmt(top, precision=precision)}" width="{_fmt(_mm(destination.width), precision=precision)}" height="{_fmt(_mm(destination.height), precision=precision)}" opacity="{_fmt(opacity, precision=precision)}" href="data:{asset.mime_type};base64,{asset.data_base64}"/>'


def _render_code_mark_node(
    scene: Ir2DScene,
    node: Ir2DCodeMarkNode,
    *,
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    asset_scene: Ir2DScene,
    layer_key: str,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
) -> str:
    if node.realization.algorithm_key != "synthetic.code_mark_preview":
        raise ValueError(
            f"IR 2D SVG code mark {node.key} requires a realized geometry producer"
        )
    modules = 11
    width = node.bounds.max.x - node.bounds.min.x
    height = node.bounds.max.y - node.bounds.min.y
    cell = min(width, height) / modules
    rectangles = []
    for row in range(modules):
        for column in range(modules):
            if (row * 17 + column * 31 + len(node.payload)) % 5 >= 2:
                continue
            x = _x(scene, node.bounds.min.x + column * cell, origin_nm=origin_nm)
            y = _y(scene, node.bounds.min.y + (row + 1) * cell, origin_nm=origin_nm)
            rectangles.append(
                f'<rect x="{_fmt(x, precision=precision)}" y="{_fmt(y, precision=precision)}" width="{_fmt(_mm(cell), precision=precision)}" height="{_fmt(_mm(cell), precision=precision)}"/>'
            )
    return (
        f'<g {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)} fill="#111827">'
        + "".join(rectangles)
        + "</g>"
    )


def _render_instance_layers(
    scene: Ir2DScene,
    child: Ir2DScene,
    *,
    included: set[str] | None,
    child_path: tuple[str, ...],
    layer_materials: Mapping[str, str],
    scene_resolver: Mapping[str, Ir2DScene],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None = None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None = None,
    primitive_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]
    ]
    | None = None,
    _primitive_parent_transformed: bool = False,
) -> list[str]:
    layers = []
    for layer in child.paint_layers:
        if layer.default_visible is not UNSET and (not layer.default_visible):
            continue
        if included is not None and str(layer.key) not in included:
            continue
        layers.extend(
            (
                _render_node(
                    scene,
                    child_node,
                    asset_scene=child,
                    layer_key=str(layer.key),
                    layer_materials=layer_materials,
                    scene_resolver=scene_resolver,
                    instance_path=child_path,
                    precision=precision,
                    origin_nm=origin_nm,
                    include_metadata=include_metadata,
                    source_attributes=source_attributes,
                    node_ids=node_ids,
                    used_ids=used_ids,
                    node_opacities=node_opacities,
                    node_element_keys=node_element_keys,
                    capsule_elements=capsule_elements,
                    node_presentation_attributes=node_presentation_attributes,
                    primitive_elements=primitive_elements,
                    _primitive_parent_transformed=_primitive_parent_transformed,
                )
                for child_node in layer.nodes
                if getattr(child_node, "default_visible", UNSET) is UNSET
                or child_node.default_visible
            )
        )
    return layers


def _render_scene_instance_node(
    scene: Ir2DScene,
    node: Ir2DSceneInstanceNode,
    *,
    layer_materials: Mapping[str, str],
    scene_resolver: Mapping[str, Ir2DScene],
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    asset_scene: Ir2DScene,
    layer_key: str,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None = None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None = None,
    primitive_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]
    ]
    | None = None,
    _primitive_parent_transformed: bool = False,
) -> str:
    child = scene_resolver.get(str(node.scene_key))
    if child is None:
        raise ValueError(
            f"IR 2D scene instance {node.key} cannot resolve {node.scene_key}"
        )
    included = (
        None
        if node.included_layer_keys is UNSET
        else {str(key) for key in node.included_layer_keys}
    )
    child_path = (*instance_path, str(node.key))
    layers = _render_instance_layers(
        scene,
        child,
        included=included,
        child_path=child_path,
        layer_materials=layer_materials,
        scene_resolver=scene_resolver,
        precision=precision,
        origin_nm=origin_nm,
        include_metadata=include_metadata,
        source_attributes=source_attributes,
        node_ids=node_ids,
        used_ids=used_ids,
        node_opacities=node_opacities,
        node_element_keys=node_element_keys,
        capsule_elements=capsule_elements,
        node_presentation_attributes=node_presentation_attributes,
        primitive_elements=primitive_elements,
        _primitive_parent_transformed=_primitive_parent_transformed
        or _has_annotation_transform(node),
    )
    clip = ""
    clip_attr = ""
    if node.source_clip is not UNSET:
        legacy_path = "".join((segment + "." for segment in instance_path))
        clip_id = _record_id(_svg_id(f"clip.{legacy_path}{node.key}"), used_ids)
        clip = f'<clipPath id="{clip_id}"><path d="{html.escape(_area_commands(scene, node.source_clip, precision=precision, origin_nm=origin_nm))}" fill-rule="evenodd"/></clipPath>'
        clip_attr = f' clip-path="url(#{clip_id})"'
    return (
        f"<g {_attrs(node, instance_path=instance_path, include_metadata=include_metadata, source_attributes=source_attributes, node_ids=node_ids, used_ids=used_ids, scene_key=str(asset_scene.key), layer_key=layer_key, node_element_keys=node_element_keys)}{clip_attr}>{clip}\n"
        + "\n".join(layers)
        + "\n</g>"
    )


def _render_node(
    scene: Ir2DScene,
    node: Ir2DNode,
    *,
    asset_scene: Ir2DScene,
    layer_key: str,
    layer_materials: Mapping[str, str],
    scene_resolver: Mapping[str, Ir2DScene],
    instance_path: tuple[str, ...],
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    used_ids: set[str] | None = None,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
    group_mask_id: str | None = None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None = None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None = None,
    primitive_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]
    ]
    | None = None,
    _primitive_parent_transformed: bool = False,
) -> str:
    primitive = _primitive_request(
        primitive_elements, asset_scene, layer_key, node, instance_path
    )
    if primitive is not None:
        return _render_annotation_node(
            scene,
            node,
            primitive,
            asset_scene=asset_scene,
            layer_key=layer_key,
            layer_materials=layer_materials,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            node_element_keys=node_element_keys,
            node_opacities=node_opacities,
            node_presentation_attributes=node_presentation_attributes,
            parent_transformed=_primitive_parent_transformed,
        )
    if isinstance(node, Ir2DAreaNode):
        content = _render_area_node(
            scene,
            node,
            layer_key=layer_key,
            layer_materials=layer_materials,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            asset_scene=asset_scene,
            node_opacities=node_opacities,
            node_element_keys=node_element_keys,
            capsule_elements=capsule_elements,
        )
    elif isinstance(node, Ir2DPathNode):
        content = _render_path_node(
            scene,
            node,
            layer_key=layer_key,
            layer_materials=layer_materials,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            asset_scene=asset_scene,
            node_opacities=node_opacities,
            node_element_keys=node_element_keys,
        )
    elif isinstance(node, Ir2DGroupNode):
        content = _render_group_node(
            scene,
            node,
            asset_scene=asset_scene,
            layer_key=layer_key,
            layer_materials=layer_materials,
            scene_resolver=scene_resolver,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            node_opacities=node_opacities,
            node_element_keys=node_element_keys,
            group_mask_id=group_mask_id,
            capsule_elements=capsule_elements,
            node_presentation_attributes=node_presentation_attributes,
            primitive_elements=primitive_elements,
            _primitive_parent_transformed=_primitive_parent_transformed,
        )
    elif isinstance(node, Ir2DTextNode):
        content = _render_text_node(
            scene,
            node,
            layer_key=layer_key,
            layer_materials=layer_materials,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            asset_scene=asset_scene,
            node_element_keys=node_element_keys,
        )
    elif isinstance(node, Ir2DImageNode):
        content = _render_image_node(
            scene,
            node,
            asset_scene=asset_scene,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            layer_key=layer_key,
            node_element_keys=node_element_keys,
        )
    elif isinstance(node, Ir2DCodeMarkNode):
        content = _render_code_mark_node(
            scene,
            node,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            asset_scene=asset_scene,
            layer_key=layer_key,
            node_element_keys=node_element_keys,
        )
    elif isinstance(node, Ir2DSceneInstanceNode):
        content = _render_scene_instance_node(
            scene,
            node,
            layer_materials=layer_materials,
            scene_resolver=scene_resolver,
            instance_path=instance_path,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            asset_scene=asset_scene,
            layer_key=layer_key,
            node_opacities=node_opacities,
            node_element_keys=node_element_keys,
            capsule_elements=capsule_elements,
            node_presentation_attributes=node_presentation_attributes,
            primitive_elements=primitive_elements,
            _primitive_parent_transformed=_primitive_parent_transformed,
        )
    else:
        raise TypeError(f"IR 2D SVG does not yet support node {type(node).__name__}")
    content = _present_annotation_node(
        content,
        node,
        node_presentation_attributes,
        asset_scene=asset_scene,
        layer_key=layer_key,
        instance_path=instance_path,
        precision=precision,
        include_metadata=include_metadata,
    )
    transform = _node_transform(scene, node, precision=precision, origin_nm=origin_nm)
    return content if not transform else f'<g transform="{transform}">{content}</g>'


def _svg_id(value: str) -> str:
    return "".join(character if character.isalnum() else "-" for character in value)


def _css_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _font_face_css(
    scenes: Mapping[str, Ir2DScene],
    resource_resolver: ResourceResolver | None,
    *,
    root_overlay_nodes: Sequence[Ir2DNode] | None = None,
) -> str:
    uses: dict[str, tuple[str, str, str]] = {}

    def visit(node: Ir2DNode) -> None:
        if isinstance(node, Ir2DGroupNode):
            for child in node.children:
                visit(child)
            return
        if not isinstance(node, Ir2DTextNode):
            return
        font = node.style.font
        if not isinstance(font, GfxFontTrueType) or font.file_uri is UNSET:
            return
        uri = str(font.file_uri or "").strip()
        if not uri:
            return
        family = str(font.family)
        weight = "700" if font.weight == "bold" else "400"
        posture = "normal" if font.posture == "upright" else font.posture
        face = (family, weight, posture)
        prior = uses.get(uri)
        if prior is not None and prior != face:
            raise ValueError(
                f"font resource URI {uri!r} is bound to conflicting face metadata"
            )
        uses[uri] = face

    for candidate in scenes.values():
        for layer in candidate.paint_layers:
            for node in layer.nodes:
                visit(node)
    if root_overlay_nodes is not None:
        for node in root_overlay_nodes:
            visit(node)
    if not uses:
        return ""
    if resource_resolver is None:
        raise ValueError("IR 2D scene references exact font bytes without a resolver")
    faces: list[str] = []
    for uri in sorted(uses):
        resource = resource_resolver.resolve(uri)
        if resource is None:
            raise ValueError(f"font resource URI could not be resolved: {uri!r}")
        family, weight, posture = uses[uri]
        # codec: base64 text is ASCII
        encoded = base64.b64encode(resource.data).decode("ascii")
        faces.append(
            "@font-face {"
            f"font-family:'{_css_string(family)}';"
            f"src:url('data:{resource.media_type};base64,{encoded}');"
            f"font-weight:{weight};font-style:{posture};font-display:block;"
            "}"
        )
    return "".join(faces)


def _root_attributes(
    width: float,
    height: float,
    *,
    display_scale: float,
    size_unit: str,
    precision: int,
    include_view_box: bool,
    include_metadata: bool,
    attributes: Mapping[str, str] | None,
) -> str:
    parts = _svg_size_attributes(
        width,
        height,
        display_scale=display_scale,
        size_unit=size_unit,
        precision=precision,
        include_view_box=include_view_box,
    )
    if include_metadata:
        parts.append('data-source-format="ir_2d.scene"')
    extras = (
        attributes
        if include_metadata
        else (
            {"version": attributes["version"]}
            if attributes is not None and "version" in attributes
            else None
        )
    )
    parts.extend(
        _extra_attributes(extras, reserved={"data-source-format"}, allow_version=True)
    )
    return " ".join(parts)


def svg_document_from_ir_2d(
    scene: Ir2DScene,
    *,
    title: str = "IR 2D",
    display_scale: float = 1.0,
    size_unit: str = "mm",
    layer_materials: Mapping[str, str] | None = None,
    scene_resolver: Mapping[str, Ir2DScene] | None = None,
    resource_resolver: ResourceResolver | None = None,
    precision: int = 6,
    origin_nm: tuple[float, float] | None = None,
    include_metadata: bool = True,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None = None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None = None,
    include_view_box: bool = True,
    root_attributes: Mapping[str, str] | None = None,
    layer_attributes: Mapping[str, Mapping[str, str]] | None = None,
    metadata_payload: Mapping[str, object] | None = None,
    metadata_id: str | None = None,
    metadata_attributes: Mapping[str, str] | None = None,
    size_mm: tuple[float, float] | None = None,
    body_id: str | None = None,
    layer_ids: Mapping[str, str] | None = None,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None = None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str]
    | None = None,
    mask_definitions: Mapping[str, Sequence[Ir2DAreaNode]] | None = None,
    layer_masks: Mapping[str, str] | None = None,
    group_masks: Mapping[tuple[str, str, str, tuple[str, ...]], str] | None = None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None = None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None = None,
    primitive_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]
    ]
    | None = None,
    root_overlay_nodes: Sequence[Ir2DNode] | None = None,
    body_transform: GeomAffine2D | None = None,
) -> str:
    """Render a typed retained scene directly to standalone SVG.

    Optional frame arguments use nanometer origins and millimeter dimensions.
    Presentation mappings attach raw attributes and final occurrence-specific IDs.
    A present ``node_ids`` entry mapped to ``None`` omits that DOM ID; an absent
    entry keeps the existing retained-node default.
    ``body_transform`` uses SVG page axes with millimeter translations, unlike
    IR world-coordinate transforms. It requires ``body_id`` and leaves the
    viewport and retained node coordinates unchanged.
    """
    if not isinstance(scene, Ir2DScene):
        raise TypeError("scene must be an Ir2DScene")
    if display_scale <= 0:
        raise ValueError("display_scale must be positive")
    _require_frame_pair(origin_nm, size_mm)
    materials = layer_materials or {}
    resolver = dict(scene_resolver or {})
    resolver.setdefault(str(scene.key), scene)
    width, height = _document_dimensions(scene, size_mm)
    used_ids = _identity_meter(
        body_id=body_id,
        layer_ids=layer_ids,
        node_ids=node_ids,
        include_metadata=include_metadata,
        metadata_payload=metadata_payload,
    )
    _check_mask_references(scene, mask_definitions, layer_masks)
    _check_group_mask_references(scene, mask_definitions, layer_masks, group_masks)
    if (
        mask_definitions is not None
        or layer_masks is not None
        or group_masks is not None
    ):
        used_ids = set() if used_ids is None else used_ids
    body_transform_attr = _body_transform_attribute(
        body_id, body_transform, precision=precision
    )
    used_ids = _overlay_identity_registry(used_ids, root_overlay_nodes)
    body = [
        "<svg "
        + _root_attributes(
            width,
            height,
            display_scale=display_scale,
            size_unit=size_unit,
            precision=precision,
            include_view_box=include_view_box,
            include_metadata=include_metadata,
            attributes=root_attributes,
        )
        + ">",
        f"<title>{html.escape(title)}</title>",
    ]
    metadata = _document_metadata(
        metadata_payload,
        metadata_id,
        metadata_attributes,
        include_metadata=include_metadata,
        used_ids=used_ids,
    )
    if metadata:
        body.append(metadata)
    font_css = _font_face_css(
        resolver, resource_resolver, root_overlay_nodes=root_overlay_nodes
    )
    if font_css:
        body.append(f"<style>{font_css}</style>")
    if mask_definitions:
        body.append(
            _render_masks(
                scene,
                mask_definitions,
                width,
                height,
                precision=precision,
                origin_nm=origin_nm,
                used_ids=used_ids,
            )
        )
    if body_id is not None:
        body.append(
            f'<g id="{html.escape(_record_id(body_id, used_ids))}"{body_transform_attr}>'
        )
    for layer in scene.paint_layers:
        if layer.default_visible is not UNSET and (not layer.default_visible):
            continue
        nodes = [
            _render_node(
                scene,
                node,
                asset_scene=scene,
                layer_key=str(layer.key),
                layer_materials=materials,
                scene_resolver=resolver,
                instance_path=(),
                precision=precision,
                origin_nm=origin_nm,
                include_metadata=include_metadata,
                source_attributes=source_attributes,
                node_ids=node_ids,
                used_ids=used_ids,
                node_opacities=node_opacities,
                node_element_keys=node_element_keys,
                group_mask_id=(
                    group_masks.get((str(scene.key), str(layer.key), str(node.key), ()))
                    if group_masks is not None
                    else None
                ),
                capsule_elements=capsule_elements,
                node_presentation_attributes=node_presentation_attributes,
                primitive_elements=primitive_elements,
                _primitive_parent_transformed=False,
            )
            for node in layer.nodes
            if getattr(node, "default_visible", UNSET) is UNSET or node.default_visible
        ]
        body.append(
            "<g "
            + _layer_attributes(
                str(layer.key),
                str(layer.name if layer.name is not UNSET else layer.key),
                layer_ids=layer_ids,
                attributes=layer_attributes,
                include_metadata=include_metadata,
                used_ids=used_ids,
                layer_masks=layer_masks,
            )
            + ">"
        )
        body.extend((f"  {node}" for node in nodes))
        body.append("</g>")
    body.extend(
        _render_root_overlays(
            scene,
            root_overlay_nodes,
            layer_materials=materials,
            scene_resolver=resolver,
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            node_opacities=node_opacities,
            node_element_keys=node_element_keys,
            capsule_elements=capsule_elements,
            node_presentation_attributes=node_presentation_attributes,
            primitive_elements=primitive_elements,
        )
    )
    if body_id is not None:
        body.append("</g>")
    body.append("</svg>")
    return "\n".join(body) + "\n"


def _element_key(
    requested_id: str | None,
    element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str] | None,
    key: tuple[str, str, str, tuple[str, ...]],
) -> str | None:
    element_key = None if element_keys is None else element_keys.get(key)
    if (
        requested_id is not None
        and element_key is not None
        and (requested_id != element_key)
    ):
        raise ValueError("Mapped node ID and element key disagree")
    return requested_id if element_key is None else element_key


def _check_mask_references(
    scene: Ir2DScene,
    definitions: Mapping[str, Sequence[Ir2DAreaNode]] | None,
    layer_masks: Mapping[str, str] | None,
) -> None:
    root_keys = {str(layer.key) for layer in scene.paint_layers}
    for layer_key, mask_id in (layer_masks or {}).items():
        if layer_key not in root_keys:
            raise ValueError("IR2D SVG layer mask target is not a root paint layer")
        if definitions is None or mask_id not in definitions:
            raise ValueError("IR2D SVG mask reference has no definition")


def _check_group_mask_references(
    scene: Ir2DScene,
    definitions: Mapping[str, Sequence[Ir2DAreaNode]] | None,
    layer_masks: Mapping[str, str] | None,
    group_masks: Mapping[tuple[str, str, str, tuple[str, ...]], str] | None,
) -> None:
    for key, mask_id in (group_masks or {}).items():
        _require_root_group_mask_target(scene, key)
        if definitions is None or mask_id not in definitions:
            raise ValueError("IR2D SVG group mask reference has no definition")
        if layer_masks is not None and key[1] in layer_masks:
            raise ValueError("IR2D SVG layer and root group cannot both be masked")


def _require_root_group_mask_target(
    scene: Ir2DScene, key: tuple[str, str, str, tuple[str, ...]]
) -> None:
    if key[0] != str(scene.key) or key[3] != ():
        raise ValueError("IR2D SVG group mask target is not a root scene occurrence")
    matches = _root_group_mask_nodes(scene, key[1], key[2])
    if len(matches) != 1 or not isinstance(matches[0], Ir2DGroupNode):
        raise ValueError("IR2D SVG group mask target is not one visible root Group")
    xform = matches[0].xform
    if xform is not UNSET and (
        xform.a,
        xform.b,
        xform.c,
        xform.d,
        xform.tx,
        xform.ty,
    ) != (1.0, 0.0, 0.0, 1.0, 0.0, 0.0):
        raise ValueError("IR2D SVG root group mask target must have identity transform")


def _root_group_mask_nodes(
    scene: Ir2DScene, layer_key: str, node_key: str
) -> list[Ir2DNode]:
    matches: list[Ir2DNode] = []
    for layer in scene.paint_layers:
        if str(layer.key) != layer_key:
            continue
        if layer.default_visible is not UNSET and not layer.default_visible:
            continue
        for node in layer.nodes:
            if str(node.key) != node_key:
                continue
            if node.default_visible is not UNSET and not node.default_visible:
                continue
            matches.append(node)
    return matches


def _mask_area(
    scene: Ir2DScene,
    node: Ir2DAreaNode,
    *,
    precision: int,
    origin_nm: tuple[float, float] | None,
) -> str:
    if not isinstance(node, Ir2DAreaNode):
        raise TypeError("Mask geometry must be an existing area node")
    commands = _area_commands(
        scene, node.geometry, precision=precision, origin_nm=origin_nm
    )
    transform = _node_transform(scene, node, precision=precision, origin_nm=origin_nm)
    content = (
        '<path d="'
        + html.escape(commands)
        + '" fill-rule="evenodd" fill="#000000" stroke="none"/>'
    )
    return (
        content
        if not transform
        else '<g transform="' + transform + '">' + content + "</g>"
    )


def _render_masks(
    scene: Ir2DScene,
    definitions: Mapping[str, Sequence[Ir2DAreaNode]],
    width: float,
    height: float,
    *,
    precision: int,
    origin_nm: tuple[float, float] | None,
    used_ids: set[str] | None,
) -> str:
    output = ["<defs>"]
    w = _fmt(width, precision=precision)
    h = _fmt(height, precision=precision)
    for mask_id, areas in definitions.items():
        identity = html.escape(_record_id(mask_id, used_ids), quote=True)
        output.append(
            '<mask id="'
            + identity
            + '" maskUnits="userSpaceOnUse" x="0" y="0" width="'
            + w
            + '" height="'
            + h
            + '">'
        )
        output.append(
            '<rect x="0" y="0" width="' + w + '" height="' + h + '" fill="#FFFFFF"/>'
        )
        output.extend(
            (
                _mask_area(scene, area, precision=precision, origin_nm=origin_nm)
                for area in areas
            )
        )
        output.append("</mask>")
    output.append("</defs>")
    return "\n".join(output)


__all__ = ("svg_document_from_ir_2d",)


def _capsule_rect_element(
    scene: Ir2DScene,
    node: Ir2DAreaNode,
    *,
    orientation: Literal["rect_x", "rect_y"],
    precision: int,
    origin_nm: tuple[float, float] | None,
    attributes: str,
    appearance: str,
) -> str:
    if not isinstance(node.geometry, GeomCapsule2D):
        raise TypeError(
            "rounded rectangle presentation requires actual capsule geometry"
        )
    if orientation not in {"rect_x", "rect_y"}:
        raise ValueError("unsupported capsule presentation orientation")
    return _geom_svg.capsule_element(
        node.geometry,
        orientation=orientation,
        precision=precision,
        attributes=attributes,
        appearance=appearance,
        origin_nm=(scene.bounds.min.x, scene.bounds.max.y)
        if origin_nm is None
        else origin_nm,
    )


def _primitive_request(
    requests: Mapping[tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]]
    | None,
    asset_scene: Ir2DScene,
    layer_key: str,
    node: Ir2DNode,
    instance_path: tuple[str, ...],
) -> Literal["circle", "line"] | None:
    return (
        None
        if requests is None
        else requests.get(
            (str(asset_scene.key), layer_key, str(node.key), instance_path)
        )
    )


def _has_annotation_transform(node: Ir2DNode) -> bool:
    xform = getattr(node, "xform", UNSET)
    return xform is not UNSET and (
        xform.a,
        xform.b,
        xform.c,
        xform.d,
        xform.tx,
        xform.ty,
    ) != (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _annotation_frame(node: Ir2DAreaNode | Ir2DPathNode) -> tuple[float, float, float]:
    xform = node.xform
    if xform is UNSET:
        return (1.0, 0.0, 0.0)
    return _geom_svg.annotation_frame(xform)


def _annotation_point(
    scene: Ir2DScene,
    point: Coordinate2D | GeomPoint2D,
    frame: tuple[float, float, float],
    *,
    origin_nm: tuple[float, float] | None,
) -> tuple[float, float]:
    scale, tx, ty = frame
    return _point(
        scene, (scale * point.x + tx, scale * point.y + ty), origin_nm=origin_nm
    )


def _annotation_circle(
    scene: Ir2DScene,
    node: Ir2DAreaNode,
    *,
    precision: int,
    origin_nm: tuple[float, float] | None,
) -> str:
    if not isinstance(node.geometry, GeomDisk2D):
        raise TypeError("circle presentation requires actual disk geometry")
    frame = _annotation_frame(node)
    cx, cy = _annotation_point(scene, node.geometry.center, frame, origin_nm=origin_nm)
    return _geom_svg._circle_attributes(
        cx, cy, frame[0], node.geometry.radius, precision=precision
    )


def _require_annotation_line(node: Ir2DPathNode) -> GeomPath2D:
    geometry = node.geometry
    if not isinstance(geometry, GeomPath2D):
        raise TypeError("line presentation requires actual straight path geometry")
    if (
        len(geometry.points) != 2
        or len(geometry.segs) != 1
        or not isinstance(geometry.segs[0], GeomPathSegmentLine)
    ):
        raise ValueError(
            "line presentation requires exactly one two-point straight segment"
        )
    if node.start_marker is not UNSET or node.end_marker is not UNSET:
        raise ValueError("line presentation cannot carry endpoint markers")
    return geometry


def _annotation_line(
    scene: Ir2DScene,
    node: Ir2DPathNode,
    *,
    precision: int,
    origin_nm: tuple[float, float] | None,
) -> str:
    geometry = _require_annotation_line(node)
    frame = _annotation_frame(node)
    x1, y1 = _annotation_point(scene, geometry.points[0], frame, origin_nm=origin_nm)
    x2, y2 = _annotation_point(scene, geometry.points[1], frame, origin_nm=origin_nm)
    return _geom_svg._line_attributes(x1, y1, x2, y2, precision=precision)


def _annotation_primitive(
    scene: Ir2DScene,
    node: Ir2DNode,
    element: Literal["circle", "line"],
    *,
    precision: int,
    origin_nm: tuple[float, float] | None,
    attributes: str,
    layer_key: str,
    layer_materials: Mapping[str, str],
    opacity_override: float | None,
) -> str:
    if element == "circle" and isinstance(node, Ir2DAreaNode):
        geometry = _annotation_circle(
            scene, node, precision=precision, origin_nm=origin_nm
        )
    elif element == "line" and isinstance(node, Ir2DPathNode):
        geometry = _annotation_line(
            scene, node, precision=precision, origin_nm=origin_nm
        )
    else:
        raise TypeError(
            "primitive presentation requires its matching area or path node"
        )
    appearance = _style(
        node,
        layer_key=layer_key,
        layer_materials=layer_materials,
        precision=precision,
        opacity_override=opacity_override,
    )
    return f"<{element} {attributes} {geometry} {appearance}/>"


def _require_annotation_shape(node: Ir2DNode) -> None:
    if isinstance(node, Ir2DAreaNode) and isinstance(node.geometry, GeomDisk2D):
        return
    if isinstance(node, Ir2DPathNode):
        _require_annotation_line(node)
        return
    raise TypeError(
        "annotation stroke presentation requires an actual disk or straight path"
    )


def _annotation_shape_value(
    node: Ir2DNode, key: str, value: str | float, *, precision: int
) -> str:
    _require_annotation_shape(node)
    if key == "stroke-width":
        return _annotation_scalar(value, precision=precision)
    text = _annotation_text(value)
    allowed = {
        "stroke-linecap": {"round", "butt", "square"},
        "vector-effect": {"non-scaling-stroke"},
    }
    if key in allowed and text not in allowed[key]:
        raise ValueError("unsupported annotation shape presentation value")
    if key == "stroke" and re.search(r"url\s*\(", text, flags=re.IGNORECASE):
        raise ValueError("annotation paint does not accept URL references")
    return text


def _annotation_text_value(
    node: Ir2DNode, key: str, value: str | float, *, precision: int
) -> str:
    if not isinstance(node, Ir2DTextNode):
        raise TypeError("font-size and fill presentation require an actual text node")
    if key == "font-size":
        return _annotation_scalar(value, precision=precision)
    text = _annotation_text(value)
    if re.search(r"url\s*\(", text, flags=re.IGNORECASE):
        raise ValueError("annotation paint does not accept URL references")
    return text


def _annotation_value(
    node: Ir2DNode, key: str, value: str | float, *, precision: int
) -> tuple[str, str]:
    if key in {"font-size", "fill"}:
        return key, _annotation_text_value(node, key, value, precision=precision)
    if key in {"stroke", "stroke-width", "stroke-linecap", "vector-effect"}:
        return key, _annotation_shape_value(node, key, value, precision=precision)
    if key in {"class", "pointer-events"}:
        return key, _annotation_text(value)
    if key == "display":
        if value != "none":
            raise ValueError("annotation display accepts only none")
        return "style", "display:none"
    if key.startswith("data-"):
        return key, _annotation_metadata(key, value)
    raise ValueError("unsupported annotation presentation attribute")


def _apply_annotation_attributes(
    content: str,
    node: Ir2DNode,
    request: Mapping[str, str | float] | None,
    *,
    precision: int,
    include_metadata: bool,
) -> str:
    if request is None:
        return content
    if not isinstance(node, (Ir2DAreaNode, Ir2DPathNode, Ir2DTextNode, Ir2DGroupNode)):
        raise TypeError(
            "annotation attributes require an area, path, text or group node"
        )
    opening, remainder = content.split(">", 1)
    closing = "/" if opening.endswith("/") else ""
    if closing:
        opening = opening[:-1]
    for key, value in request.items():
        emitted_key, text = _annotation_value(node, key, value, precision=precision)
        if key.startswith("data-") and not include_metadata:
            continue
        opening = re.sub(r"\s" + re.escape(emitted_key) + r'="[^"]*"', "", opening)
        opening += f' {emitted_key}="{html.escape(text, quote=True)}"'
    return opening + closing + ">" + remainder


def _render_annotation_node(
    scene: Ir2DScene,
    node: Ir2DNode,
    primitive: Literal["circle", "line"],
    *,
    asset_scene: Ir2DScene,
    layer_key: str,
    layer_materials: Mapping[str, str],
    instance_path: tuple[str, ...],
    precision: int,
    origin_nm: tuple[float, float] | None,
    include_metadata: bool,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None,
    used_ids: set[str] | None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str] | None,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None,
    parent_transformed: bool,
) -> str:
    if parent_transformed:
        raise ValueError("annotation primitives require an identity ancestor frame")
    content = _annotation_primitive(
        scene,
        node,
        primitive,
        precision=precision,
        origin_nm=origin_nm,
        attributes=_attrs(
            node,
            instance_path=instance_path,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            scene_key=str(asset_scene.key),
            layer_key=layer_key,
            node_element_keys=node_element_keys,
        ),
        layer_key=layer_key,
        layer_materials=layer_materials,
        opacity_override=None
        if node_opacities is None
        else node_opacities.get(
            (str(asset_scene.key), layer_key, str(node.key), instance_path)
        ),
    )
    return _present_annotation_node(
        content,
        node,
        node_presentation_attributes,
        asset_scene=asset_scene,
        layer_key=layer_key,
        instance_path=instance_path,
        precision=precision,
        include_metadata=include_metadata,
    )


def _present_annotation_node(
    content: str,
    node: Ir2DNode,
    requests: Mapping[tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]]
    | None,
    *,
    asset_scene: Ir2DScene,
    layer_key: str,
    instance_path: tuple[str, ...],
    precision: int,
    include_metadata: bool,
) -> str:
    request = (
        None
        if requests is None
        else requests.get(
            (str(asset_scene.key), layer_key, str(node.key), instance_path)
        )
    )
    return _apply_annotation_attributes(
        content, node, request, precision=precision, include_metadata=include_metadata
    )


def _overlay_identity_registry(
    used_ids: set[str] | None, nodes: Sequence[Ir2DNode] | None
) -> set[str] | None:
    if nodes is None:
        return used_ids
    return set() if used_ids is None else used_ids


def _render_root_overlays(
    scene: Ir2DScene,
    nodes: Sequence[Ir2DNode] | None,
    *,
    layer_materials: Mapping[str, str],
    scene_resolver: Mapping[str, Ir2DScene],
    precision: int,
    origin_nm: tuple[float, float] | None,
    include_metadata: bool,
    source_attributes: Mapping[tuple[str, str], Mapping[str, str]] | None,
    node_ids: Mapping[tuple[str, str, str, tuple[str, ...]], str | None] | None,
    used_ids: set[str] | None,
    node_opacities: Mapping[tuple[str, str, str, tuple[str, ...]], float] | None,
    node_element_keys: Mapping[tuple[str, str, str, tuple[str, ...]], str] | None,
    capsule_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["rect_x", "rect_y"]
    ]
    | None,
    node_presentation_attributes: Mapping[
        tuple[str, str, str, tuple[str, ...]], Mapping[str, str | float]
    ]
    | None,
    primitive_elements: Mapping[
        tuple[str, str, str, tuple[str, ...]], Literal["circle", "line"]
    ]
    | None,
) -> list[str]:
    if nodes is None:
        return []
    return [
        _render_node(
            scene,
            node,
            asset_scene=scene,
            layer_key="",
            layer_materials=layer_materials,
            scene_resolver=scene_resolver,
            instance_path=(),
            precision=precision,
            origin_nm=origin_nm,
            include_metadata=include_metadata,
            source_attributes=source_attributes,
            node_ids=node_ids,
            used_ids=used_ids,
            node_opacities=node_opacities,
            node_element_keys=node_element_keys,
            capsule_elements=capsule_elements,
            node_presentation_attributes=node_presentation_attributes,
            primitive_elements=primitive_elements,
        )
        for node in nodes
        if getattr(node, "default_visible", UNSET) is UNSET or node.default_visible
    ]


def _body_transform_attribute(
    body_id: str | None,
    transform: GeomAffine2D | None,
    *,
    precision: int,
) -> str:
    if transform is None:
        return ""
    if body_id is None:
        raise ValueError("body_transform requires an identified body group")
    values = (
        transform.a,
        transform.b,
        transform.c,
        transform.d,
        transform.tx,
        transform.ty,
    )
    if not all(math.isfinite(value) for value in values):
        raise ValueError("body_transform coefficients must be finite")
    matrix = " ".join(_fmt(value, precision=precision) for value in values)
    return f' transform="matrix({matrix})"'
