"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import UNSET, Meta, Struct, UnsetType

from altium_monkey.ir_2d.generated_support import GeneratedIr2DModel

from altium_monkey.geom.generated import Coordinate2D, GeomAffine2D, GeomArc2D, GeomArea2D, GeomBounds2D, GeomPath2D, GeomRectangle2D
from altium_monkey.gfx.generated import GfxAppearance, GfxCodeMark, GfxMarker, GfxRealizationAlgorithmKey, GfxTextLayout, GfxTextStyle

type Ir2DAnchorRole = Literal["connection", "snap", "label", "origin"]

type Ir2DBase64 = Annotated[str, Meta(pattern="^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$", min_length=4)]

type Ir2DHitGeometry = Ir2DHitArea | Ir2DHitPath | Ir2DHitPoint

type Ir2DImageMimeType = Literal["image/png", "image/jpeg", "image/webp"]

type Ir2DKey = Annotated[str, Meta(min_length=1)]

type Ir2DNode = Ir2DGroupNode | Ir2DAreaNode | Ir2DPathNode | Ir2DTextNode | Ir2DCodeMarkNode | Ir2DImageNode | Ir2DSceneInstanceNode

type Ir2DObjectLinkRole = Literal["primary", "contributor", "selection_target"]

type Ir2DObjectTypeToken = Annotated[str, Meta(min_length=1)]

type Ir2DOpacity = Annotated[float, Meta(ge=0, le=1, extra={"x-wn-logical-type": "finite_float64"})]

type Ir2DPathGeometry = Annotated[GeomPath2D | GeomArc2D, Meta(description="Finite analytic or topology-first centerline retained without early chording.")]

type Ir2DTextHorizontalAnchor = Annotated[Literal["left", "center", "right"], Meta(description="Horizontal placement of text relative to its authored anchor.")]

type Ir2DTextVerticalAnchor = Annotated[Literal["top", "middle", "bottom", "baseline"], Meta(description="Vertical placement of text relative to its authored anchor.")]

type Ir2DUuidV7 = Annotated[str, Meta(pattern="^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", extra={"x-wn-logical-type": "uuidv7"})]

class Ir2DAnchor(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    key: Ir2DKey
    role: Ir2DAnchorRole
    point: Coordinate2D
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET

class Ir2DAreaNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="area", tag_field="kind"):
    kind: ClassVar[str] = "area"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    geometry: GeomArea2D
    appearance: GfxAppearance

class Ir2DCodeMarkNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="code_mark", tag_field="kind"):
    kind: ClassVar[str] = "code_mark"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    payload: Annotated[str, Meta(min_length=1)]
    anchor: Coordinate2D
    code_mark: GfxCodeMark
    realization: Ir2DRealizationSelector

class Ir2DGroupNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="group", tag_field="kind"):
    kind: ClassVar[str] = "group"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    children: list[Ir2DNode]
    clip: GeomArea2D | UnsetType = UNSET

class Ir2DHitArea(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="area", tag_field="kind"):
    kind: ClassVar[str] = "area"
    geometry: GeomArea2D

class Ir2DHitPath(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="path", tag_field="kind"):
    kind: ClassVar[str] = "path"
    geometry: Ir2DPathGeometry

class Ir2DHitPoint(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="point", tag_field="kind"):
    kind: ClassVar[str] = "point"
    point: Coordinate2D

class Ir2DImageAsset(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    key: Ir2DKey
    mime_type: Ir2DImageMimeType
    data_base64: Ir2DBase64

class Ir2DImageNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="image", tag_field="kind"):
    kind: ClassVar[str] = "image"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    asset_key: Ir2DKey
    destination: GeomRectangle2D
    opacity: Ir2DOpacity | UnsetType = UNSET

class Ir2DInteractionPolicy(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    hoverable: bool
    selectable: bool
    hit_testable: bool
    pick_priority: Annotated[int, Meta(ge=-2147483648, le=2147483647)]

class Ir2DObjectLink(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    role: Ir2DObjectLinkRole
    object_type: Ir2DObjectTypeToken
    object_ref: Ir2DUuidV7

class Ir2DPaintLayer(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    key: Ir2DKey
    name: str | UnsetType = UNSET
    default_visible: bool | UnsetType = UNSET
    nodes: list[Ir2DNode]

class Ir2DPathNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="path", tag_field="kind"):
    kind: ClassVar[str] = "path"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    geometry: Ir2DPathGeometry
    appearance: GfxAppearance
    start_marker: GfxMarker | UnsetType = UNSET
    end_marker: GfxMarker | UnsetType = UNSET

class Ir2DRealizationSelector(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    algorithm_key: GfxRealizationAlgorithmKey
    generator_version: Annotated[str, Meta(min_length=1)]

class Ir2DScene(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="ir_2d.scene", tag_field="type"):
    __wn_schema_id__: ClassVar[str] = "urn:dm:schema:ir_2d.scene"
    TYPE: ClassVar[str] = "ir_2d.scene"
    version: Literal["a0"]
    key: Ir2DKey
    bounds: GeomBounds2D
    paint_layers: list[Ir2DPaintLayer]
    images: Annotated[list[Ir2DImageAsset], Meta(min_length=1)] | UnsetType = UNSET

class Ir2DSceneInstanceNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="scene_instance", tag_field="kind"):
    kind: ClassVar[str] = "scene_instance"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    scene_key: Ir2DKey
    source_clip: GeomArea2D | UnsetType = UNSET
    included_layer_keys: Annotated[list[Ir2DKey], Meta(min_length=1)] | UnsetType = UNSET

class Ir2DTextNode(GeneratedIr2DModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="text", tag_field="kind"):
    kind: ClassVar[str] = "text"
    key: Ir2DKey
    xform: GeomAffine2D | UnsetType = UNSET
    bounds: GeomBounds2D
    default_visible: bool | UnsetType = UNSET
    interaction: Ir2DInteractionPolicy | UnsetType = UNSET
    object_links: Annotated[list[Ir2DObjectLink], Meta(min_length=1)] | UnsetType = UNSET
    hit_geometry: Annotated[list[Ir2DHitGeometry], Meta(min_length=1)] | UnsetType = UNSET
    anchors: Annotated[list[Ir2DAnchor], Meta(min_length=1)] | UnsetType = UNSET
    text: str
    anchor: Coordinate2D
    horizontal_anchor: Ir2DTextHorizontalAnchor
    vertical_anchor: Ir2DTextVerticalAnchor
    layout: GfxTextLayout
    style: GfxTextStyle
    realization: Ir2DRealizationSelector

WN_MODEL_OPS: dict[str, tuple[object, ...]] = {
}

WN_SCHEMA_ROOTS: dict[object, str] = {
    Ir2DScene: "urn:dm:schema:ir_2d.scene",
}

__all__ = ("Ir2DAnchor", "Ir2DAnchorRole", "Ir2DAreaNode", "Ir2DBase64", "Ir2DCodeMarkNode", "Ir2DGroupNode", "Ir2DHitArea", "Ir2DHitGeometry", "Ir2DHitPath", "Ir2DHitPoint", "Ir2DImageAsset", "Ir2DImageMimeType", "Ir2DImageNode", "Ir2DInteractionPolicy", "Ir2DKey", "Ir2DNode", "Ir2DObjectLink", "Ir2DObjectLinkRole", "Ir2DObjectTypeToken", "Ir2DOpacity", "Ir2DPaintLayer", "Ir2DPathGeometry", "Ir2DPathNode", "Ir2DRealizationSelector", "Ir2DScene", "Ir2DSceneInstanceNode", "Ir2DTextHorizontalAnchor", "Ir2DTextNode", "Ir2DTextVerticalAnchor", "Ir2DUuidV7", "WN_MODEL_OPS", "WN_SCHEMA_ROOTS",)
