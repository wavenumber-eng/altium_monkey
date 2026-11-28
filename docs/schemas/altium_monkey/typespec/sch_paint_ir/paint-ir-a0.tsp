import "@typespec/json-schema";
import "./source-locators.tsp";

using TypeSpec.JsonSchema;

namespace Wavenumber.AltiumMonkey.SchPaintIr;

model CoordinateSpace {
  unit: "mil";
  x_axis: "right";
  y_axis: "up";
  origin: "altium_source";
  rectangle_order: "left_bottom_right_top";
  pixel_rectangle_order: "left_top_right_bottom";
  affine_convention: "row_vector_3x2";
  angle_unit: "degree";
  positive_rotation: "counterclockwise";
}

model TemplateOrdinalLocator {
  kind: "template_ordinal";
  record_kind: RecordKind;
  template_kind: string;
  ordinal: Nat;
}

model SyntheticLocator {
  kind: "synthetic";
  record_kind: RecordKind;
  `namespace`: string;
  ordinal: Nat;
}

model PlacementLocator {
  kind: "placement";
  base_source_key: SourceKey;
  instance_id: string;
  record_kind: RecordKind;
  unique_id: NullableString;
}

model ExtractionLocator {
  kind: "extraction";
  base_source_key: SourceKey;
  record_kind: RecordKind;
  unique_id: NullableString;
}

union SourceLocator {
  persistedUid: PersistedUidLocator,
  sourceOrdinal: SourceOrdinalLocator,
  templateOrdinal: TemplateOrdinalLocator,
  synthetic: SyntheticLocator,
  placement: PlacementLocator,
  extraction: ExtractionLocator,
}

model SourceLink {
  source_key: SourceKey;
  locator: SourceLocator;
  record_kind: RecordKind;
  unique_id: NullableString;
  part_id: NullableNat;
  display_mode: NullableNat;
  role: SourceRole;
  extensions: Extensions;
}

union NullableSourceLink {
  value: SourceLink,
  nullValue: null,
}

model Stroke {
  color: Color;
  transformed_width_mil: Finite;
  realized_width_mil: Finite;
  device_pixels_per_mil: Finite;
  minimum_device_width_px: NullableFinite;
  thickened: boolean;
  antialias: boolean;
  line_join: LineJoin;
  miter_limit: Finite;
  start_cap: LineCap;
  end_cap: LineCap;
  dash_cap: LineCap;
  dash_style: DashStyle;
  dash_values: Finite[];
  dash_offset: Finite;
  dash_units: "stroke_width_multiple";
  extensions: Extensions;
}

model SolidBrush {
  kind: "solid";
  color: Color;
  extensions: Extensions;
}

model LinearGradientBrush {
  kind: "linear_gradient";
  start_mil: PointMil;
  end_mil: PointMil;
  start_color: Color;
  end_color: Color;
  extensions: Extensions;
}

model PatternBrush {
  kind: "pattern";
  export_resource_id: ResourceId;
  source_resource_id: ResourceId;
  export_from_mil: PointMil;
  export_direction_mil: PointMil;
  export_size_mil: PointMil;
  source_from_mil: PointMil;
  source_to_mil: PointMil;
  source_size_mil: PointMil;
  source_slope_degree: Finite;
  opacity: Finite;
  extensions: Extensions;
}

union Brush {
  solid: SolidBrush,
  linearGradient: LinearGradientBrush,
  pattern: PatternBrush,
}

model Font {
  family: string;
  localized_family: NullableString;
  size_mil: Finite;
  rotation_degree: Finite;
  line_space_ratio: Finite;
  bold: boolean;
  italic: boolean;
  underline: boolean;
  strikeout: boolean;
  fixed_device_size_px: NullableFinite;
  extensions: Extensions;
}

model StrokePaint {
  kind: "stroke";
  stroke: Stroke;
}

model FillPaint {
  kind: "fill";
  brush: Brush;
}

model PolygonFillPaint {
  kind: "fill";
  brush: Brush;
  fill_rule: FillRule;
}

union ShapePaint {
  stroke: StrokePaint,
  fill: FillPaint,
}

union PolygonPaint {
  stroke: StrokePaint,
  fill: PolygonFillPaint,
}

model BeginGroup {
  kind: "begin_group";
  occurrence_id: string;
  name: string;
  role: GroupRole;
  paint_pass: PaintPass;
  bounds_mil: NullableRectMil;
  source: NullableSourceLink;
  extensions: Extensions;
}

model EndGroup {
  kind: "end_group";
  occurrence_id: string;
  extensions: Extensions;
}

model PushTransform {
  kind: "push_transform";
  transform: AffineMil;
  extensions: Extensions;
}

model PopTransform {
  kind: "pop_transform";
  extensions: Extensions;
}

model PushClip {
  kind: "push_clip";
  rect_mil: RectMil;
  extensions: Extensions;
}

model PopClip {
  kind: "pop_clip";
  extensions: Extensions;
}

model DrawLines {
  kind: "draw_lines";
  @minItems(2)
  points_mil: PointMil[];
  stroke: Stroke;
  source: NullableSourceLink;
  extensions: Extensions;
}

model DrawArc {
  kind: "draw_arc";
  center_mil: PointMil;
  width_mil: Finite;
  height_mil: Finite;
  start_degree: Finite;
  sweep_degree: Finite;
  stroke: Stroke;
  source: NullableSourceLink;
  extensions: Extensions;
}

model DrawEllipse {
  kind: "draw_ellipse";
  center_mil: PointMil;
  width_mil: Finite;
  height_mil: Finite;
  paint: ShapePaint;
  source: NullableSourceLink;
  extensions: Extensions;
}

model DrawPolygons {
  kind: "draw_polygons";
  figures_mil: PointMil[][];
  paint: PolygonPaint;
  source: NullableSourceLink;
  extensions: Extensions;
}

model DrawRoundedRectangle {
  kind: "draw_rounded_rectangle";
  rect_mil: RectMil;
  radius_x_mil: Finite;
  radius_y_mil: Finite;
  paint: ShapePaint;
  source: NullableSourceLink;
  extensions: Extensions;
}

model DrawText {
  kind: "draw_text";
  anchor_mil: PointMil;
  text: string;
  font: Font;
  brush: Brush;
  source: NullableSourceLink;
  extensions: Extensions;
}

model DrawImage {
  kind: "draw_image";
  destination_mil: RectMil;
  source_pixel: PixelRect;
  opacity: Finite;
  resource_id: ResourceId;
  source: NullableSourceLink;
  extensions: Extensions;
}

union Command {
  beginGroup: BeginGroup,
  endGroup: EndGroup,
  pushTransform: PushTransform,
  popTransform: PopTransform,
  pushClip: PushClip,
  popClip: PopClip,
  drawLines: DrawLines,
  drawArc: DrawArc,
  drawEllipse: DrawEllipse,
  drawPolygons: DrawPolygons,
  drawRoundedRectangle: DrawRoundedRectangle,
  drawText: DrawText,
  drawImage: DrawImage,
}

model Resource {
  id: ResourceId;
  kind: "png";
  @minItems(1)
  uses: ResourceUse[];
  media_type: "image/png";
  width_px: ImageDimension;
  height_px: ImageDimension;
  encoded_sha256: Sha256;
  encoded_bytes: Nat;
  decoded_rgba_bytes: Nat;
  data_base64: string;
  extensions: Extensions;
}

/** Standalone source-faithful schematic Paint IR a0 transport. */
@jsonSchema
@id("urn:altium-monkey:schema:sch-paint-ir:a0")
@extension("title", "Altium Monkey schematic Paint IR a0")
model SchPaintDocumentA0 {
  schema: "urn:altium-monkey:schema:sch-paint-ir:a0";
  source_kind: SourceKind;
  profile: PaintProfile;
  realization: "canonical_storage_snapshot";
  coordinate_space: CoordinateSpace;
  viewport_mil: NullableRectMil;
  geometry_bounds_mil: NullableRectMil;
  commands: Command[];
  resources: Resource[];
  extensions: Extensions;
}
