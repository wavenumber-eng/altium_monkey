"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import Meta, Struct

type AffineMil = Annotated[
    list[Finite],
    Meta(
        description="Row-vector 3x2 affine values m11, m12, m21, m22, dx, dy.",
        min_length=6,
        max_length=6,
    ),
]

type Brush = SolidBrush | LinearGradientBrush | PatternBrush

type Color = Annotated[
    str, Meta(description="Lowercase sRGB RGBA color.", pattern="^#[0-9a-f]{8}$")
]

type Command = (
    BeginGroup
    | EndGroup
    | PushTransform
    | PopTransform
    | PushClip
    | PopClip
    | DrawLines
    | DrawArc
    | DrawEllipse
    | DrawPolygons
    | DrawRoundedRectangle
    | DrawText
    | DrawImage
)

type DashStyle = Literal["solid", "dash", "dot", "dash_dot", "dash_dot_dot", "custom"]

type Extensions = Annotated[
    dict[str, object],
    Meta(
        description="Bounded arbitrary JSON extension values; handwritten validation owns recursion."
    ),
]

type FillRule = Literal["alternate", "winding"]

type Finite = Annotated[
    float,
    Meta(
        description="Finite JSON binary64 value; handwritten framing rejects nonfinite syntax."
    ),
]

type GroupRole = Literal[
    "root",
    "document",
    "background",
    "document_items",
    "source",
    "derived_source",
    "transparent_back",
    "synthetic",
    "editor_artwork",
]

type ImageDimension = Annotated[
    int,
    Meta(
        description="Positive Paint IR raster dimension capped by the A0 resource profile.",
        ge=1,
        le=16384,
    ),
]

type LineCap = Literal["flat", "square", "round", "triangle"]

type LineJoin = Literal["miter", "bevel", "round", "miter_or_bevel"]

type Nat = Annotated[
    int, Meta(description="JSON-safe nonnegative integer.", ge=0, le=9007199254740991)
]

type NullableFinite = Finite | Literal[None]

type NullableNat = Nat | Literal[None]

type NullableRectMil = RectMil | Literal[None]

type NullableSourceKey = SourceKey | Literal[None]

type NullableSourceLink = SourceLink | Literal[None]

type NullableString = str | Literal[None]

type PaintPass = Literal["ordinary", "background", "transparent_back"]

type PaintProfile = Literal["onscreen", "physical_onscreen", "synthetic_onscreen"]

type PixelRect = Annotated[
    list[Finite],
    Meta(
        description="Left, top, right, bottom source-pixel rectangle; host crops of tiled\nartwork may use fractional pixels.",
        min_length=4,
        max_length=4,
    ),
]

type PointMil = Annotated[
    list[Finite],
    Meta(description="Two-value point in source mils.", min_length=2, max_length=2),
]

type PolygonPaint = StrokePaint | PolygonFillPaint

type RecordKind = Literal[
    "line",
    "rectangle",
    "round_rectangle",
    "ellipse",
    "arc",
    "elliptical_arc",
    "polygon",
    "polyline",
    "bezier",
    "pie_chart",
    "component",
    "pin",
    "ieee_symbol",
    "label",
    "parameter",
    "designator",
    "image",
    "note",
    "text_frame",
    "wire",
    "bus",
    "bus_entry",
    "junction",
    "net_label",
    "power_port",
    "port",
    "no_erc",
    "sheet_symbol",
    "sheet_entry",
    "sheet",
    "sheet_name",
    "file_name",
    "implementation_list",
    "implementation",
    "map_definer",
    "harness_connector",
    "harness_entry",
    "harness_type",
    "signal_harness",
    "harness_splice",
    "harness_layout_label",
    "harness_layout_connection_point",
    "harness_bundle",
    "harness_covering",
    "template",
    "parameter_set",
    "compile_mask",
    "blanket",
    "hyperlink",
    "file_header",
    "map_definer_list",
    "impl_params",
]

type RectMil = Annotated[
    list[Finite],
    Meta(
        description="Left, bottom, right, top rectangle in source mils.",
        min_length=4,
        max_length=4,
    ),
]

type ResourceId = Annotated[
    str,
    Meta(
        description="Semantic decoded-pixel resource identity.",
        pattern="^sha256:[0-9a-f]{64}$",
    ),
]

type ResourceUse = Literal["image", "pattern_source", "pattern_export"]

type Sha256 = Annotated[
    str,
    Meta(
        description="Lowercase SHA-256 digest without a prefix.",
        pattern="^[0-9a-f]{64}$",
    ),
]

type ShapePaint = StrokePaint | FillPaint

type SourceKey = Annotated[
    str,
    Meta(
        description="Document-scoped source identity digest.",
        pattern="^source:sha256:[0-9a-f]{64}$",
    ),
]

type SourceKind = Literal[
    "schdoc", "schlib_symbol", "schlib_part", "physical_page", "object", "synthetic"
]

type SourceLocator = (
    PersistedUidLocator
    | SourceOrdinalLocator
    | TemplateOrdinalLocator
    | SyntheticLocator
    | PlacementLocator
    | ExtractionLocator
)

type SourceRole = Literal[
    "object",
    "field",
    "pin",
    "parameter",
    "primitive",
    "wrapper",
    "generated",
    "synthetic",
]


class BeginGroup(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="begin_group",
    tag_field="kind",
):
    occurrence_id: str
    name: str
    role: GroupRole
    paint_pass: PaintPass
    bounds_mil: NullableRectMil
    source: NullableSourceLink
    extensions: Extensions


class CoordinateSpace(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    unit: Literal["mil"]
    x_axis: Literal["right"]
    y_axis: Literal["up"]
    origin: Literal["altium_source"]
    rectangle_order: Literal["left_bottom_right_top"]
    pixel_rectangle_order: Literal["left_top_right_bottom"]
    affine_convention: Literal["row_vector_3x2"]
    angle_unit: Literal["degree"]
    positive_rotation: Literal["counterclockwise"]


class DrawArc(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_arc",
    tag_field="kind",
):
    center_mil: PointMil
    width_mil: Finite
    height_mil: Finite
    start_degree: Finite
    sweep_degree: Finite
    stroke: Stroke
    source: NullableSourceLink
    extensions: Extensions


class DrawEllipse(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_ellipse",
    tag_field="kind",
):
    center_mil: PointMil
    width_mil: Finite
    height_mil: Finite
    paint: ShapePaint
    source: NullableSourceLink
    extensions: Extensions


class DrawImage(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_image",
    tag_field="kind",
):
    destination_mil: RectMil
    source_pixel: PixelRect
    opacity: Finite
    resource_id: ResourceId
    source: NullableSourceLink
    extensions: Extensions


class DrawLines(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_lines",
    tag_field="kind",
):
    points_mil: Annotated[list[PointMil], Meta(min_length=2)]
    stroke: Stroke
    source: NullableSourceLink
    extensions: Extensions


class DrawPolygons(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_polygons",
    tag_field="kind",
):
    figures_mil: list[list[PointMil]]
    paint: PolygonPaint
    source: NullableSourceLink
    extensions: Extensions


class DrawRoundedRectangle(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_rounded_rectangle",
    tag_field="kind",
):
    rect_mil: RectMil
    radius_x_mil: Finite
    radius_y_mil: Finite
    paint: ShapePaint
    source: NullableSourceLink
    extensions: Extensions


class DrawText(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="draw_text",
    tag_field="kind",
):
    anchor_mil: PointMil
    text: str
    font: Font
    brush: Brush
    source: NullableSourceLink
    extensions: Extensions


class EndGroup(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="end_group",
    tag_field="kind",
):
    occurrence_id: str
    extensions: Extensions


class ExtractionLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="extraction",
    tag_field="kind",
):
    base_source_key: SourceKey
    record_kind: RecordKind
    unique_id: NullableString


class FillPaint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="fill",
    tag_field="kind",
):
    brush: Brush


class Font(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    family: str
    localized_family: NullableString
    size_mil: Finite
    rotation_degree: Finite
    line_space_ratio: Finite
    bold: bool
    italic: bool
    underline: bool
    strikeout: bool
    fixed_device_size_px: NullableFinite
    extensions: Extensions


class LinearGradientBrush(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="linear_gradient",
    tag_field="kind",
):
    start_mil: PointMil
    end_mil: PointMil
    start_color: Color
    end_color: Color
    extensions: Extensions


class PatternBrush(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="pattern",
    tag_field="kind",
):
    export_resource_id: ResourceId
    source_resource_id: ResourceId
    export_from_mil: PointMil
    export_direction_mil: PointMil
    export_size_mil: PointMil
    source_from_mil: PointMil
    source_to_mil: PointMil
    source_size_mil: PointMil
    source_slope_degree: Finite
    opacity: Finite
    extensions: Extensions


class PersistedUidLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="persisted_uid",
    tag_field="kind",
):
    owner_source_key: NullableSourceKey
    record_kind: RecordKind
    unique_id: str


class PlacementLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="placement",
    tag_field="kind",
):
    base_source_key: SourceKey
    instance_id: str
    record_kind: RecordKind
    unique_id: NullableString


class PolygonFillPaint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="fill",
    tag_field="kind",
):
    brush: Brush
    fill_rule: FillRule


class PopClip(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="pop_clip",
    tag_field="kind",
):
    extensions: Extensions


class PopTransform(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="pop_transform",
    tag_field="kind",
):
    extensions: Extensions


class PushClip(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="push_clip",
    tag_field="kind",
):
    rect_mil: RectMil
    extensions: Extensions


class PushTransform(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="push_transform",
    tag_field="kind",
):
    transform: AffineMil
    extensions: Extensions


class Resource(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    id: ResourceId
    kind: Literal["png"]
    uses: Annotated[list[ResourceUse], Meta(min_length=1)]
    media_type: Literal["image/png"]
    width_px: ImageDimension
    height_px: ImageDimension
    encoded_sha256: Sha256
    encoded_bytes: Nat
    decoded_rgba_bytes: Nat
    data_base64: str
    extensions: Extensions


class SchPaintDocumentA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Standalone source-faithful schematic Paint IR a0 transport."""

    __wn_annotations__: ClassVar[dict[str, object]] = {
        "title": "Altium Monkey schematic Paint IR a0"
    }
    __wn_schema_id__: ClassVar[str] = "urn:altium-monkey:schema:sch-paint-ir:a0"
    schema: Literal["urn:altium-monkey:schema:sch-paint-ir:a0"]
    source_kind: SourceKind
    profile: PaintProfile
    realization: Literal["canonical_storage_snapshot"]
    coordinate_space: CoordinateSpace
    viewport_mil: NullableRectMil
    geometry_bounds_mil: NullableRectMil
    commands: list[Command]
    resources: list[Resource]
    extensions: Extensions


class SolidBrush(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="solid",
    tag_field="kind",
):
    color: Color
    extensions: Extensions


class SourceLink(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    source_key: SourceKey
    locator: SourceLocator
    record_kind: RecordKind
    unique_id: NullableString
    part_id: NullableNat
    display_mode: NullableNat
    role: SourceRole
    extensions: Extensions


class SourceOrdinalLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="source_ordinal",
    tag_field="kind",
):
    owner_source_key: NullableSourceKey
    record_kind: RecordKind
    source_ordinal: Nat


class Stroke(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    color: Color
    transformed_width_mil: Finite
    realized_width_mil: Finite
    device_pixels_per_mil: Finite
    minimum_device_width_px: NullableFinite
    thickened: bool
    antialias: bool
    line_join: LineJoin
    miter_limit: Finite
    start_cap: LineCap
    end_cap: LineCap
    dash_cap: LineCap
    dash_style: DashStyle
    dash_values: list[Finite]
    dash_offset: Finite
    dash_units: Literal["stroke_width_multiple"]
    extensions: Extensions


class StrokePaint(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="stroke",
    tag_field="kind",
):
    stroke: Stroke


class SyntheticLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="synthetic",
    tag_field="kind",
):
    record_kind: RecordKind
    namespace: str
    ordinal: Nat


class TemplateOrdinalLocator(
    Struct,
    forbid_unknown_fields=True,
    frozen=True,
    kw_only=True,
    tag="template_ordinal",
    tag_field="kind",
):
    record_kind: RecordKind
    template_kind: str
    ordinal: Nat


WN_MODEL_OPS: dict[str, tuple[object, ...]] = {}

WN_SCHEMA_ROOTS: dict[object, str] = {
    SchPaintDocumentA0: "urn:altium-monkey:schema:sch-paint-ir:a0",
}

__all__ = (
    "AffineMil",
    "BeginGroup",
    "Brush",
    "Color",
    "Command",
    "CoordinateSpace",
    "DashStyle",
    "DrawArc",
    "DrawEllipse",
    "DrawImage",
    "DrawLines",
    "DrawPolygons",
    "DrawRoundedRectangle",
    "DrawText",
    "EndGroup",
    "Extensions",
    "ExtractionLocator",
    "FillPaint",
    "FillRule",
    "Finite",
    "Font",
    "GroupRole",
    "ImageDimension",
    "LinearGradientBrush",
    "LineCap",
    "LineJoin",
    "Nat",
    "NullableFinite",
    "NullableNat",
    "NullableRectMil",
    "NullableSourceKey",
    "NullableSourceLink",
    "NullableString",
    "PaintPass",
    "PaintProfile",
    "PatternBrush",
    "PersistedUidLocator",
    "PixelRect",
    "PlacementLocator",
    "PointMil",
    "PolygonFillPaint",
    "PolygonPaint",
    "PopClip",
    "PopTransform",
    "PushClip",
    "PushTransform",
    "RecordKind",
    "RectMil",
    "Resource",
    "ResourceId",
    "ResourceUse",
    "SchPaintDocumentA0",
    "Sha256",
    "ShapePaint",
    "SolidBrush",
    "SourceKey",
    "SourceKind",
    "SourceLink",
    "SourceLocator",
    "SourceOrdinalLocator",
    "SourceRole",
    "Stroke",
    "StrokePaint",
    "SyntheticLocator",
    "TemplateOrdinalLocator",
    "WN_MODEL_OPS",
    "WN_SCHEMA_ROOTS",
)
