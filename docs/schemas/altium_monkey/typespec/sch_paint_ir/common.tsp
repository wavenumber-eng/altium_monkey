import "@typespec/json-schema";

using TypeSpec.JsonSchema;

namespace Wavenumber.AltiumMonkey.SchPaintIr;

/** Finite JSON binary64 value; handwritten framing rejects nonfinite syntax. */
scalar Finite extends float64;

/** JSON-safe nonnegative integer. */
@minValue(0)
@maxValue(9007199254740991)
scalar Nat extends integer;

/** Positive Paint IR raster dimension capped by the A0 resource profile. */
@minValue(1)
@maxValue(16384)
scalar ImageDimension extends integer;

/** Lowercase sRGB RGBA color. */
@pattern("^#[0-9a-f]{8}$")
scalar Color extends string;

/** Document-scoped source identity digest. */
@pattern("^source:sha256:[0-9a-f]{64}$")
scalar SourceKey extends string;

/** Semantic decoded-pixel resource identity. */
@pattern("^sha256:[0-9a-f]{64}$")
scalar ResourceId extends string;

/** Lowercase SHA-256 digest without a prefix. */
@pattern("^[0-9a-f]{64}$")
scalar Sha256 extends string;

/** Namespaced extension key. */
@pattern("^[a-z][a-z0-9]*(?:\\.[a-z][a-z0-9-]*)+:[A-Za-z0-9][A-Za-z0-9._/-]*$")
scalar NamespacedKey extends string;

/** Bounded arbitrary JSON extension values; handwritten validation owns recursion. */
model Extensions is Record<unknown>;

/** Two-value point in source mils. */
@minItems(2)
@maxItems(2)
model PointMil is Finite[];

/** Left, bottom, right, top rectangle in source mils. */
@minItems(4)
@maxItems(4)
model RectMil is Finite[];

/** Left, top, right, bottom source-pixel rectangle; host crops of tiled
 * artwork may use fractional pixels. */
@minItems(4)
@maxItems(4)
model PixelRect is Finite[];

/** Row-vector 3x2 affine values m11, m12, m21, m22, dx, dy. */
@minItems(6)
@maxItems(6)
model AffineMil is Finite[];

union NullableString {
  value: string,
  nullValue: null,
}

union NullableNat {
  value: Nat,
  nullValue: null,
}

union NullableFinite {
  value: Finite,
  nullValue: null,
}

union NullableRectMil {
  value: RectMil,
  nullValue: null,
}

union NullableSourceKey {
  value: SourceKey,
  nullValue: null,
}

union SourceKind {
  schdoc: "schdoc",
  schlibSymbol: "schlib_symbol",
  schlibPart: "schlib_part",
  physicalPage: "physical_page",
  object: "object",
  synthetic: "synthetic",
}

union PaintProfile {
  onscreen: "onscreen",
  physicalOnscreen: "physical_onscreen",
  syntheticOnscreen: "synthetic_onscreen",
}

union SourceRole {
  object: "object",
  field: "field",
  pin: "pin",
  parameter: "parameter",
  primitive: "primitive",
  wrapper: "wrapper",
  generated: "generated",
  synthetic: "synthetic",
}

union RecordKind {
  line: "line",
  rectangle: "rectangle",
  roundRectangle: "round_rectangle",
  ellipse: "ellipse",
  arc: "arc",
  ellipticalArc: "elliptical_arc",
  polygon: "polygon",
  polyline: "polyline",
  bezier: "bezier",
  pieChart: "pie_chart",
  component: "component",
  pin: "pin",
  ieeeSymbol: "ieee_symbol",
  label: "label",
  parameter: "parameter",
  designator: "designator",
  image: "image",
  note: "note",
  textFrame: "text_frame",
  wire: "wire",
  bus: "bus",
  busEntry: "bus_entry",
  junction: "junction",
  netLabel: "net_label",
  powerPort: "power_port",
  port: "port",
  noErc: "no_erc",
  sheetSymbol: "sheet_symbol",
  sheetEntry: "sheet_entry",
  sheet: "sheet",
  sheetName: "sheet_name",
  fileName: "file_name",
  implementationList: "implementation_list",
  implementation: "implementation",
  mapDefiner: "map_definer",
  harnessConnector: "harness_connector",
  harnessEntry: "harness_entry",
  harnessType: "harness_type",
  signalHarness: "signal_harness",
  harnessSplice: "harness_splice",
  harnessLayoutLabel: "harness_layout_label",
  harnessLayoutConnectionPoint: "harness_layout_connection_point",
  harnessBundle: "harness_bundle",
  harnessCovering: "harness_covering",
  template: "template",
  parameterSet: "parameter_set",
  compileMask: "compile_mask",
  blanket: "blanket",
  hyperlink: "hyperlink",
  fileHeader: "file_header",
  mapDefinerList: "map_definer_list",
  implParams: "impl_params",
}

union GroupRole {
  root: "root",
  document: "document",
  background: "background",
  documentItems: "document_items",
  source: "source",
  derivedSource: "derived_source",
  transparentBack: "transparent_back",
  synthetic: "synthetic",

  /** Editor decoration drawn from host-owned bitmaps, such as sheet
   * watermarks and the device-sheet symbol icon. Renderers substitute their
   * own artwork; comparisons check placement, crop, and opacity, not pixels. */
  editorArtwork: "editor_artwork",
}

union PaintPass {
  ordinary: "ordinary",
  background: "background",
  transparentBack: "transparent_back",
}

union LineCap {
  flat: "flat",
  square: "square",
  round: "round",
  triangle: "triangle",
}

union LineJoin {
  miter: "miter",
  bevel: "bevel",
  round: "round",
  miterOrBevel: "miter_or_bevel",
}

union DashStyle {
  solid: "solid",
  dash: "dash",
  dot: "dot",
  dashDot: "dash_dot",
  dashDotDot: "dash_dot_dot",
  custom: "custom",
}

union FillRule {
  alternate: "alternate",
  winding: "winding",
}

union ResourceUse {
  image: "image",
  patternSource: "pattern_source",
  patternExport: "pattern_export",
}
