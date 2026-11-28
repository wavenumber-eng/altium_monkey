"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import UNSET, Meta, Struct, UnsetType

from altium_monkey.gfx.generated_support import GeneratedGfxModel

type FiniteFloat64 = Annotated[float, Meta(description="Finite IEEE-754 double represented by a JSON number.", extra={"x-wn-logical-type": "finite_float64"})]

type GfxArgbColor = Annotated[str, Meta(pattern="^#[0-9A-F]{8}$")]

type GfxBoxShape = GfxBoxShapeRect | GfxBoxShapeRoundedRect | GfxBoxShapeChamferedRect

type GfxCodeCaption = GfxCodeCaptionNone | GfxCodeCaptionBelow

type GfxCodeCaptionSource = Literal["encoded_payload", "domain_caption_binding"]

type GfxCodePolarity = Literal["normal", "reverse"]

type GfxCodeSizing = GfxCodeSizingFitBox | GfxCodeSizingModuleWidth | GfxCodeSizingLinearWidth

type GfxCodeSymbology = GfxCodeSymbologyCode39 | GfxCodeSymbologyCode128 | GfxCodeSymbologyQr | GfxCodeSymbologyMicroQr | GfxCodeSymbologyDataMatrix

type GfxComposite = Literal["source_over", "set", "clear", "xor"]

type GfxDataMatrixShape = Literal["square", "rectangle", "auto"]

type GfxFill = GfxFillNone | GfxFillSolid

type GfxFont = GfxFontTrueType | GfxFontStroke

type GfxFontPosture = Literal["upright", "italic", "oblique"]

type GfxFontWeight = Literal["regular", "bold"]

type GfxGlyphSizing = GfxGlyphSizingUniformHeight | GfxGlyphSizingSizeXy

type GfxLineSpacing = GfxLineSpacingMultiplier | GfxLineSpacingInkGap

type GfxMarkerShape = Literal["arrow_open", "arrow", "circle", "square", "bar", "tail", "tail_filled", "diamond"]

type GfxMiterLimit = Annotated[float, Meta(ge=1, extra={"x-wn-logical-type": "finite_float64"})]

type GfxPaint = GfxPaintArgb | GfxPaintLayerMaterial

type GfxQrErrorCorrection = Literal["l", "m", "q", "h"]

type GfxRealizationAlgorithmKey = Annotated[Literal["altium.stroke_text", "altium.truetype_text", "altium.barcode_text", "kicad.stroke_text", "kicad.outline_text", "kicad.render_cache_text", "kicad.barcode_text", "generic.stroke_text", "generic.truetype_text", "generic.code_mark", "synthetic.stroke_text", "synthetic.truetype_text", "synthetic.code_mark_preview"], Meta(extra={"x-wn-registry": "gfx.realization_algorithm"})]

type GfxStroke = GfxStrokeNone | GfxStrokeOutline

type GfxStrokeCap = Literal["butt", "round", "square"]

type GfxStrokeFontKey = Annotated[Literal["altium.stroke.default", "altium.stroke.sans_serif", "altium.stroke.serif", "generic.stroke.default", "kicad.stroke", "synthetic.stroke.default"], Meta(extra={"x-wn-registry": "gfx.font.stroke.key"})]

type GfxStrokeJoin = Literal["miter", "round", "bevel"]

type GfxStrokePattern = Literal["solid", "dashed", "dotted", "dash_dot"]

type GfxStrokePlacement = Literal["inside", "center", "outside"]

type GfxTextFlow = GfxTextFlowSingleLine | GfxTextFlowMultiline | GfxTextFlowWordWrap

type GfxTextJustify = Literal["left", "center", "right"]

type GfxTextLayout = GfxTextLayoutAuto | GfxTextLayoutFixed

type GfxTextOverflow = Literal["clip", "visible", "error"]

type GfxTextVerticalJustify = Literal["top", "middle", "bottom"]

type GfxTextWrap = Literal["word_boundary", "character"]

type NonnegativeInt64 = Annotated[int, Meta(le=9223372036854775807, ge=0)]

type PositiveFiniteFloat64 = Annotated[float, Meta(gt=0, extra={"x-wn-logical-type": "finite_float64"})]

type PositiveInt64 = Annotated[int, Meta(le=9223372036854775807, gt=0)]

class GfxAppearance(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    __wn_schema_id__: ClassVar[str] = "urn:dm:schema:gfx.appearance"
    fill: GfxFill
    stroke: GfxStroke

class GfxBoxExtent2D(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    width_nm: PositiveInt64
    height_nm: PositiveInt64

class GfxBoxShapeChamferedRect(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="chamfered_rect", tag_field="kind"):
    kind: ClassVar[str] = "chamfered_rect"
    chamfer_nm: PositiveInt64

class GfxBoxShapeRect(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="rect", tag_field="kind"):
    kind: ClassVar[str] = "rect"
    pass

class GfxBoxShapeRoundedRect(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="rounded_rect", tag_field="kind"):
    kind: ClassVar[str] = "rounded_rect"
    radius_nm: PositiveInt64

class GfxCodeCaptionBelow(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="below", tag_field="kind"):
    kind: ClassVar[str] = "below"
    source: GfxCodeCaptionSource
    gap_nm: NonnegativeInt64
    layout: GfxTextLayout
    style: GfxTextStyle

class GfxCodeCaptionNone(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="none", tag_field="kind"):
    kind: ClassVar[str] = "none"
    pass

class GfxCodeMark(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    __wn_schema_id__: ClassVar[str] = "urn:dm:schema:gfx.code_mark"
    symbology: GfxCodeSymbology
    sizing: GfxCodeSizing
    margins: GfxSideMargins
    caption: GfxCodeCaption
    style: GfxCodeMarkStyle

class GfxCodeMarkStyle(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    polarity: GfxCodePolarity
    shape_appearance: GfxShapeAppearance

class GfxCodeSizingFitBox(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="fit_box", tag_field="kind"):
    kind: ClassVar[str] = "fit_box"
    box: GfxBoxExtent2D

class GfxCodeSizingLinearWidth(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="linear_width", tag_field="kind"):
    kind: ClassVar[str] = "linear_width"
    min_bar_width_nm: PositiveInt64
    height_nm: PositiveInt64

class GfxCodeSizingModuleWidth(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="module_width", tag_field="kind"):
    kind: ClassVar[str] = "module_width"
    module_width_nm: PositiveInt64

class GfxCodeSymbologyCode128(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="code128", tag_field="kind"):
    kind: ClassVar[str] = "code128"
    pass

class GfxCodeSymbologyCode39(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="code39", tag_field="kind"):
    kind: ClassVar[str] = "code39"
    pass

class GfxCodeSymbologyDataMatrix(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="data_matrix", tag_field="kind"):
    kind: ClassVar[str] = "data_matrix"
    shape: GfxDataMatrixShape

class GfxCodeSymbologyMicroQr(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="micro_qr", tag_field="kind"):
    kind: ClassVar[str] = "micro_qr"
    error_correction: GfxQrErrorCorrection

class GfxCodeSymbologyQr(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="qr", tag_field="kind"):
    kind: ClassVar[str] = "qr"
    error_correction: GfxQrErrorCorrection

class GfxFillNone(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="none", tag_field="kind"):
    kind: ClassVar[str] = "none"
    pass

class GfxFillSolid(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="solid", tag_field="kind"):
    kind: ClassVar[str] = "solid"
    paint: GfxPaint
    composite: GfxComposite

class GfxFontStroke(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="stroke", tag_field="kind"):
    kind: ClassVar[str] = "stroke"
    key: GfxStrokeFontKey
    family: str | UnsetType = UNSET
    glyph_sizing: GfxGlyphSizing
    stroke_width_nm: PositiveInt64
    weight: GfxFontWeight
    posture: GfxFontPosture

class GfxFontTrueType(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="truetype", tag_field="kind"):
    kind: ClassVar[str] = "truetype"
    family: str
    file_uri: Annotated[str, Meta(description="Optional opaque resource URI for the exact font bytes. The owning\napplication resolves this URI from an in-memory registry, package, cache,\nor external source; GFX does not own resource storage.")] | UnsetType = UNSET
    glyph_sizing: GfxGlyphSizing
    weight: GfxFontWeight
    posture: GfxFontPosture

class GfxGlyphSizingSizeXy(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="size_xy", tag_field="kind"):
    kind: ClassVar[str] = "size_xy"
    x_size_nm: PositiveInt64
    y_size_nm: PositiveInt64

class GfxGlyphSizingUniformHeight(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="uniform_height", tag_field="kind"):
    kind: ClassVar[str] = "uniform_height"
    height_nm: PositiveInt64

class GfxLineSpacingInkGap(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="ink_gap", tag_field="kind"):
    """Lines stack by their ink. A line's box is its glyphs' ink plus the advance
of any space on it, extended to its baseline; its height is the box top
above the baseline and its depth the box bottom below it (each >= 0). Each
line's baseline sits its height below the previous line's depth plus
`gap_nm`. Each line aligns horizontally by its box (left edge, centre,
right edge) inside the margins."""
    kind: ClassVar[str] = "ink_gap"
    gap_nm: NonnegativeInt64

class GfxLineSpacingMultiplier(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="multiplier", tag_field="kind"):
    kind: ClassVar[str] = "multiplier"
    value: PositiveFiniteFloat64

class GfxMarker(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    __wn_schema_id__: ClassVar[str] = "urn:dm:schema:gfx.marker"
    shape: GfxMarkerShape
    length_nm: PositiveInt64 | UnsetType = UNSET
    width_nm: PositiveInt64 | UnsetType = UNSET
    appearance: GfxAppearance

class GfxPaintArgb(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="argb", tag_field="kind"):
    kind: ClassVar[str] = "argb"
    color: GfxArgbColor

class GfxPaintLayerMaterial(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="layer_material", tag_field="kind"):
    kind: ClassVar[str] = "layer_material"
    pass

class GfxShapeAppearance(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    __wn_schema_id__: ClassVar[str] = "urn:dm:schema:gfx.shape_appearance"
    shape: GfxBoxShape
    appearance: GfxAppearance

class GfxSideMargins(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    left_nm: NonnegativeInt64
    right_nm: NonnegativeInt64
    top_nm: NonnegativeInt64
    bottom_nm: NonnegativeInt64

class GfxStrokeNone(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="none", tag_field="kind"):
    kind: ClassVar[str] = "none"
    pass

class GfxStrokeOutline(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="outline", tag_field="kind"):
    kind: ClassVar[str] = "outline"
    width_nm: PositiveInt64
    pattern: GfxStrokePattern
    cap: GfxStrokeCap
    join: GfxStrokeJoin
    miter_limit: GfxMiterLimit | UnsetType = UNSET
    placement: GfxStrokePlacement
    paint: GfxPaint
    composite: GfxComposite

class GfxTextDecorations(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    underline: bool
    strikeout: bool

class GfxTextFlowMultiline(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="multiline", tag_field="kind"):
    kind: ClassVar[str] = "multiline"
    line_justify: GfxTextJustify
    vertical_justify: GfxTextVerticalJustify
    x_overflow: GfxTextOverflow
    y_overflow: GfxTextOverflow
    line_spacing: GfxLineSpacing | UnsetType = UNSET

class GfxTextFlowSingleLine(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="single_line", tag_field="kind"):
    kind: ClassVar[str] = "single_line"
    pass

class GfxTextFlowWordWrap(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="word_wrap", tag_field="kind"):
    kind: ClassVar[str] = "word_wrap"
    line_justify: GfxTextJustify
    vertical_justify: GfxTextVerticalJustify
    wrap: GfxTextWrap
    y_overflow: GfxTextOverflow
    line_spacing: GfxLineSpacing | UnsetType = UNSET

class GfxTextLayoutAuto(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="auto", tag_field="kind"):
    kind: ClassVar[str] = "auto"
    flow: GfxTextFlow
    margins: GfxSideMargins

class GfxTextLayoutFixed(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True, tag="fixed", tag_field="kind"):
    kind: ClassVar[str] = "fixed"
    box: GfxBoxExtent2D
    flow: GfxTextFlow
    margins: GfxSideMargins

class GfxTextStyle(GeneratedGfxModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=True, omit_defaults=True):
    __wn_schema_id__: ClassVar[str] = "urn:dm:schema:gfx.text_style"
    font: GfxFont
    text_paint: GfxPaint
    text_composite: GfxComposite
    shape_appearance: GfxShapeAppearance | UnsetType = UNSET
    decorations: GfxTextDecorations

WN_MODEL_OPS: dict[str, tuple[object, ...]] = {
}

WN_UNION_VALUES: dict[str, tuple[object, ...]] = {
    "GfxCodeCaptionSource": ("encoded_payload", "domain_caption_binding",),
    "GfxCodePolarity": ("normal", "reverse",),
    "GfxComposite": ("source_over", "set", "clear", "xor",),
    "GfxDataMatrixShape": ("square", "rectangle", "auto",),
    "GfxFontPosture": ("upright", "italic", "oblique",),
    "GfxFontWeight": ("regular", "bold",),
    "GfxMarkerShape": ("arrow_open", "arrow", "circle", "square", "bar", "tail", "tail_filled", "diamond",),
    "GfxQrErrorCorrection": ("l", "m", "q", "h",),
    "GfxRealizationAlgorithmKey": ("altium.stroke_text", "altium.truetype_text", "altium.barcode_text", "kicad.stroke_text", "kicad.outline_text", "kicad.render_cache_text", "kicad.barcode_text", "generic.stroke_text", "generic.truetype_text", "generic.code_mark", "synthetic.stroke_text", "synthetic.truetype_text", "synthetic.code_mark_preview",),
    "GfxStrokeCap": ("butt", "round", "square",),
    "GfxStrokeFontKey": ("altium.stroke.default", "altium.stroke.sans_serif", "altium.stroke.serif", "generic.stroke.default", "kicad.stroke", "synthetic.stroke.default",),
    "GfxStrokeJoin": ("miter", "round", "bevel",),
    "GfxStrokePattern": ("solid", "dashed", "dotted", "dash_dot",),
    "GfxStrokePlacement": ("inside", "center", "outside",),
    "GfxTextJustify": ("left", "center", "right",),
    "GfxTextOverflow": ("clip", "visible", "error",),
    "GfxTextVerticalJustify": ("top", "middle", "bottom",),
    "GfxTextWrap": ("word_boundary", "character",),
}

WN_UNION_VARIANT_ANNOTATIONS: dict[str, dict[object, dict[str, object]]] = {
    "GfxRealizationAlgorithmKey": {
        "altium.stroke_text": {"x-wn-fidelity": "compatibility", "x-wn-implementation-boundary": "data_models.pcb.pcb_text_geometry via altium_monkey stroke renderer", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "altium", "x-wn-version-policy": "generator_version records renderer contract version"},
        "altium.truetype_text": {"x-wn-fidelity": "compatibility", "x-wn-implementation-boundary": "data_models.pcb.pcb_text_geometry via altium_monkey FreeType path", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_area"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "altium", "x-wn-version-policy": "generator_version records renderer contract version"},
        "altium.barcode_text": {"x-wn-fidelity": "compatibility", "x-wn-implementation-boundary": "PCB synthetic/import compatibility barcode renderer", "x-wn-input-model-tokens": ["pcb.code_mark"], "x-wn-output-geometry-kinds": ["graphic_area", "graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "altium", "x-wn-version-policy": "generator_version records renderer contract version"},
        "kicad.stroke_text": {"x-wn-fidelity": "exact", "x-wn-implementation-boundary": "KiCad importer using kicad-monkey Newstroke", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "kicad", "x-wn-version-policy": "generator_version records KiCad adapter contract version"},
        "kicad.outline_text": {"x-wn-fidelity": "compatibility", "x-wn-implementation-boundary": "Future KiCad importer/realizer adapter", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_area"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "provisional", "x-wn-source-cad": "kicad", "x-wn-version-policy": "generator_version records KiCad adapter contract version"},
        "kicad.render_cache_text": {"x-wn-fidelity": "source_cache", "x-wn-implementation-boundary": "Future KiCad render-cache import adapter", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_area", "graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "provisional", "x-wn-source-cad": "kicad", "x-wn-version-policy": "generator_version records source cache contract version"},
        "kicad.barcode_text": {"x-wn-fidelity": "compatibility", "x-wn-implementation-boundary": "Future KiCad/Zint adapter", "x-wn-input-model-tokens": ["pcb.code_mark"], "x-wn-output-geometry-kinds": ["graphic_area", "graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "provisional", "x-wn-source-cad": "kicad", "x-wn-version-policy": "generator_version records KiCad/Zint adapter contract version"},
        "generic.stroke_text": {"x-wn-fidelity": "production", "x-wn-implementation-boundary": "GFX-compatible text realizer abstraction", "x-wn-input-model-tokens": ["pcb.text", "sch.text"], "x-wn-output-geometry-kinds": ["graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "generic", "x-wn-version-policy": "generator_version records algorithm/profile version"},
        "generic.truetype_text": {"x-wn-fidelity": "production", "x-wn-implementation-boundary": "Backend text shaping using an optional resolved font resource", "x-wn-input-model-tokens": ["pcb.text", "sch.text", "ir_2d.text"], "x-wn-output-geometry-kinds": ["graphic_area"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "generic", "x-wn-version-policy": "generator_version records shaping and layout policy"},
        "generic.code_mark": {"x-wn-fidelity": "production", "x-wn-implementation-boundary": "GFX-compatible code-mark realizer abstraction", "x-wn-input-model-tokens": ["pcb.code_mark", "sch.code_mark"], "x-wn-output-geometry-kinds": ["graphic_area", "graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "generic", "x-wn-version-policy": "generator_version records algorithm/profile version"},
        "synthetic.stroke_text": {"x-wn-fidelity": "review_only", "x-wn-implementation-boundary": "Synthetic fixture generator only", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "review_only", "x-wn-source-cad": "synthetic", "x-wn-version-policy": "generator_version records fixture contract version"},
        "synthetic.truetype_text": {"x-wn-fidelity": "review_only", "x-wn-implementation-boundary": "Synthetic fixture generator only", "x-wn-input-model-tokens": ["pcb.text"], "x-wn-output-geometry-kinds": ["graphic_area"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "review_only", "x-wn-source-cad": "synthetic", "x-wn-version-policy": "generator_version records fixture contract version"},
        "synthetic.code_mark_preview": {"x-wn-fidelity": "review_only", "x-wn-implementation-boundary": "Synthetic fixture generator only", "x-wn-input-model-tokens": ["pcb.code_mark"], "x-wn-output-geometry-kinds": ["graphic_area", "graphic_swept_path"], "x-wn-owner-domain": "gfx", "x-wn-registry-status": "review_only", "x-wn-source-cad": "synthetic", "x-wn-version-policy": "generator_version records fixture contract version"},
    },
    "GfxStrokeFontKey": {
        "altium.stroke.default": {"x-wn-family": "default", "x-wn-implementation-boundary": "altium_monkey-compatible stroke font resolver", "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "altium", "x-wn-usage": "Use when Altium source does not select a named stroke family", "x-wn-version-policy": "Resolver version is carried by the realization generator"},
        "altium.stroke.sans_serif": {"x-wn-family": "sans_serif", "x-wn-implementation-boundary": "altium_monkey-compatible stroke font resolver", "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "altium", "x-wn-usage": "Use for source Altium sans-serif stroke-font text", "x-wn-version-policy": "Resolver version is carried by the realization generator"},
        "altium.stroke.serif": {"x-wn-family": "serif", "x-wn-implementation-boundary": "altium_monkey-compatible stroke font resolver", "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "altium", "x-wn-usage": "Use for source Altium serif stroke-font text", "x-wn-version-policy": "Resolver version is carried by the realization generator"},
        "generic.stroke.default": {"x-wn-family": "default", "x-wn-implementation-boundary": "Generic stroke-text resolver boundary", "x-wn-owner-domain": "gfx", "x-wn-registry-status": "active", "x-wn-source-cad": "generic", "x-wn-usage": "Use when authored stroke text has no source-CAD-specific resolver", "x-wn-version-policy": "Resolver version is carried by the realization generator"},
        "kicad.stroke": {"x-wn-family": "kicad", "x-wn-implementation-boundary": "Future KiCad/kicad_monkey-compatible resolver", "x-wn-owner-domain": "gfx", "x-wn-registry-status": "provisional", "x-wn-source-cad": "kicad", "x-wn-usage": "Use only when a KiCad adapter explicitly maps to this resolver", "x-wn-version-policy": "Resolver version is carried by the realization generator"},
        "synthetic.stroke.default": {"x-wn-family": "default", "x-wn-implementation-boundary": "Synthetic fixture generator only", "x-wn-owner-domain": "gfx", "x-wn-registry-status": "review_only", "x-wn-source-cad": "synthetic", "x-wn-usage": "Use only in design previews and synthetic review plumbing", "x-wn-version-policy": "Fixture generator version owns changes"},
    },
}

WN_SCHEMA_ROOTS: dict[object, str] = {
    GfxAppearance: "urn:dm:schema:gfx.appearance",
    GfxCodeMark: "urn:dm:schema:gfx.code_mark",
    GfxMarker: "urn:dm:schema:gfx.marker",
    GfxRealizationAlgorithmKey: "urn:dm:schema:gfx.realization_algorithm",
    GfxShapeAppearance: "urn:dm:schema:gfx.shape_appearance",
    GfxStrokeFontKey: "urn:dm:schema:gfx.stroke_font_key",
    GfxTextLayout: "urn:dm:schema:gfx.text_layout",
    GfxTextStyle: "urn:dm:schema:gfx.text_style",
}

__all__ = ("FiniteFloat64", "GfxAppearance", "GfxArgbColor", "GfxBoxExtent2D", "GfxBoxShape", "GfxBoxShapeChamferedRect", "GfxBoxShapeRect", "GfxBoxShapeRoundedRect", "GfxCodeCaption", "GfxCodeCaptionBelow", "GfxCodeCaptionNone", "GfxCodeCaptionSource", "GfxCodeMark", "GfxCodeMarkStyle", "GfxCodePolarity", "GfxCodeSizing", "GfxCodeSizingFitBox", "GfxCodeSizingLinearWidth", "GfxCodeSizingModuleWidth", "GfxCodeSymbology", "GfxCodeSymbologyCode128", "GfxCodeSymbologyCode39", "GfxCodeSymbologyDataMatrix", "GfxCodeSymbologyMicroQr", "GfxCodeSymbologyQr", "GfxComposite", "GfxDataMatrixShape", "GfxFill", "GfxFillNone", "GfxFillSolid", "GfxFont", "GfxFontPosture", "GfxFontStroke", "GfxFontTrueType", "GfxFontWeight", "GfxGlyphSizing", "GfxGlyphSizingSizeXy", "GfxGlyphSizingUniformHeight", "GfxLineSpacing", "GfxLineSpacingInkGap", "GfxLineSpacingMultiplier", "GfxMarker", "GfxMarkerShape", "GfxMiterLimit", "GfxPaint", "GfxPaintArgb", "GfxPaintLayerMaterial", "GfxQrErrorCorrection", "GfxRealizationAlgorithmKey", "GfxShapeAppearance", "GfxSideMargins", "GfxStroke", "GfxStrokeCap", "GfxStrokeFontKey", "GfxStrokeJoin", "GfxStrokeNone", "GfxStrokeOutline", "GfxStrokePattern", "GfxStrokePlacement", "GfxTextDecorations", "GfxTextFlow", "GfxTextFlowMultiline", "GfxTextFlowSingleLine", "GfxTextFlowWordWrap", "GfxTextJustify", "GfxTextLayout", "GfxTextLayoutAuto", "GfxTextLayoutFixed", "GfxTextOverflow", "GfxTextStyle", "GfxTextVerticalJustify", "GfxTextWrap", "NonnegativeInt64", "PositiveFiniteFloat64", "PositiveInt64", "WN_MODEL_OPS", "WN_UNION_VALUES", "WN_UNION_VARIANT_ANNOTATIONS", "WN_SCHEMA_ROOTS",)
