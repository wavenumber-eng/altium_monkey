"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, ClassVar, Literal, TypedDict

from msgspec import UNSET, Meta, Struct, UnsetType, field

from altium_monkey.geom.generated import Coordinate2D, GeomAffine2D, GeomArea2D, GeomBounds2D, GeomPlanarRegion, GeomRing2D, GeomSweptPath2D

type Count = Annotated[int, Meta(description="A count from 0.", le=9223372036854775807, ge=0)]

type FabBodyKind = Annotated[Literal["extruded", "generic", "cylinder", "sphere"], Meta(description="A ComponentBody's kind (MODEL.MODELTYPE).")]

type FabBodyProjection = Annotated[Literal["top", "bottom", "both", "none"], Meta(description="The face a body is projected from (BODYPROJECTION).")]

type FabClearFunction = Annotated[Literal["antipad", "thermal_relief"], Meta(description="What a plane clear is: Gerber X2 `.AperFunction` AntiPad or ThermalReliefPad.")]

type FabComponentKind = Annotated[Literal["standard", "mechanical", "graphical", "net_tie", "net_tie_bom", "standard_no_bom", "jumper"], Meta(description="Altium's component kind.")]

type FabCopies = Annotated[Literal["flatten", "steps"], Meta(description="How a panel's embedded board arrays are answered. `flatten`: the panel's\nanswers add one level of each array's placed copies (AOD-043). `steps`:\nthe panel's own content only; children through their own views.")]

type FabCounterholeKind = Annotated[Literal["counterbore", "countersink"], Meta(description="A counterhole's kind.")]

type FabDatum = Annotated[Literal["user", "absolute"], Meta(description="The origin output coordinates are measured from: `user`, the board's ORIGINX/Y; `absolute`, Source zero.")]

type FabDecimalDigits = Annotated[int, Meta(description="Decimal places of a millimetre on an output's grid.", ge=0, le=9)]

type FabDiagnosticRole = Annotated[Literal["conductor", "plane_copper", "solder_mask", "paste", "mask_cover", "silkscreen", "mechanical", "keepout", "dielectric", "pad_master", "drill_guide", "drill_drawing", "profile", "rout", "holes", "board", "fonts", "components", "packages", "bodies", "bom"], Meta(description="The scope a diagnostic belongs to: a layer's role, or a board part: the\nholes and counterholes (`holes`), the profile, the board's step, copies,\nstackup and regions (`board`), the fonts its Texts use (`fonts`), and the\ncomponents, packages, bodies and BOM lines, each its own.")]

type FabDielectricType = Annotated[Literal["none", "core", "prepreg", "surface_material", "film"], Meta(description="A row's dielectric type in Altium's own terms (Board6 `DIELTYPE` 0 to 4).")]

type FabDrawnFrom = Annotated[Literal["record", "installed_file", "embedded_copy", "stand_in", "none"], Meta(description="Where the glyphs are read from.")]

type FabDrawOrOmit = Annotated[Literal["draw", "omit"], Meta(description="A view option that draws or leaves out one kind of content.")]

type FabDrillDirection = Annotated[Literal["top_to_bottom", "bottom_to_top"], Meta(description="The direction a pair is drilled in.")]

type FabDrillForm = Annotated[Literal["round", "slot", "square", "rect"], Meta(description="How the NC drill makes a hole.")]

type FabDrillPairKind = Annotated[Literal["regular", "microvia", "backdrill"], Meta(description="A drill pair's kind.")]

type FabEdgeCutouts = Annotated[Literal["saved", "fold", "drop"], Meta(description="A board cutout that touches the board's outline or lies outside it:\n`saved`, every cutout as the board saves it; `fold`, one touching or\ncrossing the outline is taken out of the outer ring as a notch, as the\nPCB editor shows the board, and one outside the board is left out\n(AOD-071); `drop`, both left out, as Altium's IPC-2581 writes them.")]

type FabEmbeddedBoardProjectParameters = Annotated[Literal["owning_project", "inherit_panel", "none"], Meta(description="How an embedded child board resolves `.PrjPcb` project-parameter special strings.")]

type FabFace = Annotated[Literal["top", "bottom"], Meta(description="A board face drilled from.")]

type FabFilmStart = Annotated[Literal["profile"], Meta(description="Where a film starts before its items are drawn.")]

type FabFontAltium = Annotated[Literal["embedded", "installed", "replaced", "default_face"], Meta(description="Altium's answer for a font.")]

type FabFontPolicy = Annotated[Literal["altium", "embedded_first"], Meta(description="The font choice policy: `altium`, Altium's rule; `embedded_first`, the board's embedded copies first (not Altium's rule).")]

type FabGeometry = Annotated[Literal["plotted", "saved"], Meta(description="How shapes are expressed. Both are fully resolved (rules, pads per layer,\nremoved lands, pours, whole nanometres). `saved`: as Altium describes them,\ncontours with holes and strokes with their caps. `plotted`: as a plotter\nfills them, simple regions, butt and square caps as areas, dots as disks\nor omitted.")]

type FabHoleRole = Annotated[Literal["pad", "via", "backdrill"], Meta(description="A hole's role.")]

type FabInstalledFontsKind = Annotated[Literal["standard", "standard and this machine", "recorded"], Meta(description="The installed-font list's kind.")]

type FabItemKind = Annotated[Literal["pad_land", "via_land", "mask_land", "paste_land", "route", "fill", "region", "polygon_copper", "named_region", "text_stroke", "text_outline", "plane_region", "plane_split", "plane_pullback", "drill_mark", "drill_legend", "via_treatment_land", "profile_board", "profile_cutout", "mask_cover", "solder_mask_track", "solder_mask_arc", "solder_mask_fill", "solder_mask_region", "solder_mask_shapebasedregion", "solder_mask_text", "paste_track", "paste_arc", "paste_fill", "paste_region", "paste_shapebasedregion", "paste_text"], Meta(description="What an item is; closed and documented, so a new kind is a contract change.")]

type FabLandRole = Annotated[Literal["smd_pad", "plated_pad", "non_plated_pad", "via"], Meta(description="What a land's pad or via is.")]

type FabLayerKey = Annotated[str, Meta(description="A layer key, one closed set. A real layer's key is its V7 token (`TOP`,\n`MID1`, `BOTTOM`, `PLANE1`, `TOPSOLDER`, `BOTTOMPASTE`, `TOPOVERLAY`,\n`MECHANICAL2`, `KEEPOUT`). A virtual key is a token with a number or a\nword appended, Altium's pad-master token, `PROFILE` or `ROUT`, so none is\na real layer's token: `PLANE<n>COPPER`, a numbered substack film such as\n`TOPSOLDER<n>`, `TOPSOLDERCOVER`, `BOTTOMSOLDERCOVER`, `DIELECTRIC<n>`,\n`TOPPADMASTER`, `BOTTOMPADMASTER`, `DRILLGUIDE<n>`, `DRILLDRAWING<n>`,\n`PROFILE` and `ROUT`.")]

type FabLayerRole = Annotated[Literal["conductor", "plane_copper", "solder_mask", "paste", "mask_cover", "silkscreen", "mechanical", "keepout", "dielectric", "pad_master", "drill_guide", "drill_drawing", "profile", "rout"], Meta(description="What a layer key is.")]

type FabLayerSide = Annotated[Literal["top", "internal", "bottom", "both", "none"], Meta(description="A board face.")]

type FabMount = Annotated[Literal["smd", "through_hole", "mixed", "none"], Meta(description="How a component or pin is mounted.")]

type FabNegativeStandoffs = Annotated[Literal["zero", "as_saved"], Meta(description="A component standoff below zero in IPC-2581: `zero`, written as 0 so the\ndocument validates against the schema (AOD-021); `as_saved` reproduces\nAltium, whose document then fails the schema.")]

type FabOdbppArchive = Annotated[Literal["tgz", "zip", "directory"], Meta(description="The output container of an ODB++ job: `tgz` (default, AOD-089), `zip`, or an unpacked `directory` tree.")]

type FabOdbppPlaneMode = Annotated[Literal["positive", "negative"], Meta(description="How internal power/ground planes are emitted in ODB++: `positive` (default, positive copper surfaces) or `negative` (`POLARITY=NEGATIVE` negative plane film with `FID L`).")]

type FabOdbppUnits = Annotated[Literal["inch", "mm"], Meta(description="The unit system of an ODB++ job: `inch` (imperial, Altium's default) or `mm` (metric, AOD-080).")]

type FabOutlineArcs = Annotated[Literal["exact", "altium_chords"], Meta(description="How slot cavity outlines are stated: `exact`, true arcs; `altium_chords`, Altium's chords.")]

type FabOwnerKind = Annotated[Literal["pad", "via"], Meta(description="Pad or via.")]

type FabPadstackUse = Annotated[Literal["land", "mask", "paste", "clear", "thermal"], Meta(description="What a padstack shape is on its layer.")]

type FabPnpUnits = Annotated[Literal["mm", "mil"], Meta(description="The units of a Pick and Place file, Altium's Metric (`mm`) or Imperial (`mil`).")]

type FabPolarity = Annotated[Literal["positive", "negative"], Meta(description="A film's polarity; `negative` is a plane's film.")]

type FabProducerLanguage = Annotated[Literal["python", "rust"], Meta(description="The producing language.")]

type FabReplacedReason = Annotated[Literal["style_not_installed", "style_not_embedded", "not_found"], Meta(description="Why Altium replaces a font.")]

type FabSeverity = Annotated[Literal["error", "warning", "info"], Meta(description="A diagnostic severity: `error` content is missing, `warning` a rule not yet confirmed, `info` content Altium leaves out too.")]

type FabSide = Annotated[Literal["top", "bottom"], Meta(description="A component's side.")]

type FabStackRowKind = Annotated[Literal["copper", "dielectric", "solder_mask", "overlay", "paste", "surface_finish", "coverlay", "stiffener", "adhesive"], Meta(description="A stack row's kind.")]

type FabSubstackForm = Annotated[Literal["rigid", "flex"], Meta(description="Rigid or flex.")]

type FabSvgAnnotation = Annotated[FabSvgPadLabels | FabSvgOriginMarker, Meta(description="An annotation an SVG image draws over its layers, by kind.")]

type FabTextRole = Annotated[Literal["designator", "comment", "other"], Meta(description="What a Text is to its component: its designator, its comment, or other.")]

type FabVariantUse = Annotated[Literal["fabrication", "applied"], Meta(description="How the variant applies. `fabrication`: as for no variant unless the\nvariant allows fabrication outputs (its AllowFabrication), as Altium's\noutput job draws it. `applied`: always.")]

type FabVariations = Annotated[Literal["unique_id", "designator"], Meta(description="Which parts a variant's parameter variations (parameters, Comment,\nDescription) vary. `unique_id`: a part of the variation's designator whose\n`SOURCEUNIQUEID` is the variation row's UniqueId, as Altium's PcbDoc BOM and\nevery output but Pick and Place take them. `designator`: the part of the\nvariation's designator, as Altium's Pick and Place takes them. Fitting is by\nUniqueId under either.")]

type FabViaProtectionType = Annotated[Literal["type_1a", "type_1b", "type_2a", "type_2b", "type_3a", "type_3b", "type_4a", "type_4b", "type_5", "type_6a", "type_6b", "type_7"], Meta(description="IPC-4761 via protection type.")]

type Id = Annotated[str, Meta(description="A record's id, `<collection>.<index>` from its index in its stream\n(`pad.12`, `track.40`, `text.7`, `component.3`, `body.9`,\n`board_region.0`); a copy's `<repeat>/<id>` (`e0[1,0]/pad.12`); or a\nminted id (`padstack.<n>`, `package.<n>`, `row.<n>`, `substack.<n>`,\n`tie.<n>`, `model.<n>`, `bom.<n>`, a step's `s<n>`, a back drill's hole\n`via.3.backdrill.top`). Ids are ephemeral: valid for one view of one file\nrevision, and equal in both languages.")]

type LengthNm = Annotated[int, Meta(description="A length in board nanometres.", le=9223372036854775807, ge=0)]

type Millidegrees = Annotated[int, Meta(description="An angle in integer millidegrees.", ge=-9223372036854775808, le=9223372036854775807)]

type Ordinal = Annotated[int, Meta(description="A place counted from 1.", le=9223372036854775807, ge=1)]

type SignedLengthNm = Annotated[int, Meta(description="A height in board nanometres, below the board when negative, as Altium saves it.", ge=-9223372036854775808, le=9223372036854775807)]

class FabAppearance(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The board's authored display colours (Board6 3D configuration), each where the board saves it."""
    core: FabColour | UnsetType = UNSET
    prepreg: FabColour | UnsetType = UNSET
    copper: FabColour | UnsetType = UNSET
    top_solder_mask: FabColour | UnsetType = UNSET
    bottom_solder_mask: FabColour | UnsetType = UNSET
    top_silkscreen: FabColour | UnsetType = UNSET
    bottom_silkscreen: FabColour | UnsetType = UNSET

class FabArea(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A filled area other than a land."""
    kind: FabItemKind
    net: str | UnsetType = UNSET
    source: Annotated[Id, Meta(description="The record drawn.")] | UnsetType = UNSET
    copy: Annotated[str, Meta(description="The repeat that brought it onto a panel (`flatten` only).")] | UnsetType = UNSET
    component: Annotated[Id, Meta(description="The component's id.")] | UnsetType = UNSET
    text_role: Annotated[FabTextRole, Meta(description="On glyph items only: their Text's role.")] | UnsetType = UNSET
    shape: GeomArea2D
    placement: GeomAffine2D | UnsetType = UNSET

class FabBackdrill(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A back drill."""
    face: Annotated[FabFace, Meta(description="The face it is drilled from.")]
    stop_key: Annotated[FabLayerKey, Meta(description="The layer that must not be cut.")]
    max_stub: LengthNm

class FabBend(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A bend of a flex region, its line in the step's frame."""
    start: Coordinate2D
    end: Coordinate2D
    radius: LengthNm
    angle: Millidegrees
    fold: Annotated[Count, Meta(description="The fold's place in the bending order, as saved.")] | UnsetType = UNSET
    area: Annotated[GeomPlanarRegion, Meta(description="The bend's area (ODB++ `BEND_AREA`).")] | UnsetType = UNSET

class FabBoard(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """This view's step."""
    step: Annotated[Id, Meta(description="`s0`; a child view's own.")]
    name: Annotated[str, Meta(description="The board file's stem, a label.")]
    file: FabFileIdentity
    origin: Annotated[Coordinate2D, Meta(description="The user origin in the step's frame.")]

class FabBoardRegion(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A rigid-flex board region."""
    id: Id
    name: str
    substack: Annotated[Id, Meta(description="The substack it holds, by id: one of the stackup's `substacks` or `service_substacks`.")]
    outline: Annotated[GeomPlanarRegion, Meta(description="Its shape with exact arcs and its holes, in the step's frame.")]
    bends: tuple[FabBend, ...]
    locked_3d: Annotated[bool, Meta(description="The region is locked in Altium's 3D folding.")] | UnsetType = UNSET
    component: Annotated[Id, Meta(description="A cavity's part, the component the region's record names.")] | UnsetType = UNSET
    cavity_height: Annotated[SignedLengthNm, Meta(description="The saved `CAVITYHEIGHT`, where the record saves one.")] | UnsetType = UNSET

class FabBody(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One ComponentBody: a component's, or a free body no component owns."""
    id: Annotated[Id, Meta(description="`body.<index>`, prefixed for a copy.")]
    copy: str | UnsetType = UNSET
    component: Annotated[Id, Meta(description="The owning component's id.")] | UnsetType = UNSET
    kind: FabBodyKind
    model: Annotated[Id, Meta(description="The id of the `models()` entry a generic body draws.")] | UnsetType = UNSET
    model_name: Annotated[str, Meta(description="A generic body's MODEL.NAME as saved, where it names no listed model.")] | UnsetType = UNSET
    pose: FabBodyPose
    projection: FabBodyProjection | UnsetType = UNSET
    outline: Annotated[GeomPlanarRegion, Meta(description="Its outline on the board, for every kind that saves one.")] | UnsetType = UNSET
    min_z: Annotated[SignedLengthNm, Meta(description="Its bottom and top heights above its face (STANDOFFHEIGHT, OVERALLHEIGHT).")] | UnsetType = UNSET
    max_z: SignedLengthNm | UnsetType = UNSET
    layer_key: Annotated[FabLayerKey, Meta(description="The layer key the body is saved on.")] | UnsetType = UNSET
    colour: Annotated[str, Meta(description="Its 3D colour, `#rrggbb` (BODYCOLOR3D).")]
    opacity: Annotated[float, Meta(description="Its 3D opacity, from 0 (transparent) to 1 (opaque) (BODYOPACITY3D).")]
    override_colour: Annotated[bool, Meta(description="Whether `colour` replaces a generic body's model colours (BODYOVERRIDECOLOR).")]
    radius: Annotated[LengthNm, Meta(description="A cylinder's or sphere's radius.")] | UnsetType = UNSET
    height: Annotated[SignedLengthNm, Meta(description="Signed distance from a cylinder's base along its local Z axis.")] | UnsetType = UNSET

class FabBodyPose(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A body's 3D pose on the board, as Altium saves it, and its resolved turn
about Z: a GeomAffine2D cannot hold its X and Y turns."""
    origin: Annotated[Coordinate2D, Meta(description="MODEL.2D.X and Y: the body's origin on the board.")]
    rotation: Annotated[Millidegrees, Meta(description="MODEL.2D.ROTATION.")]
    rotation_x: Annotated[Millidegrees, Meta(description="MODEL.3D.ROTX, ROTY and ROTZ as saved, ROTZ in board terms.")]
    rotation_y: Millidegrees
    rotation_z: Millidegrees
    dz: Annotated[SignedLengthNm, Meta(description="MODEL.3D.DZ: its height above its side's face.")]
    side: Annotated[FabSide, Meta(description="The side it is mounted on.")]
    resolved_rotation_z: Annotated[Millidegrees, Meta(description="The body's turn about Z in its own frame as it is drawn, in (-180, 180] degrees.")]

class FabBomLine(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One BOM line, grouped by the context's BOM rules."""
    id: Id
    components: Annotated[tuple[Id, ...], Meta(description="The line's component ids.")]
    quantity: Count
    design_number: str
    part_number: str
    description: str
    characteristics: tuple[FabParameter, ...]
    fitted: bool

class FabBomOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_bom`: the BOM CSV."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_bom_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"bom_rules": "view", "panel": "view"}
    bom_rules: Annotated[FabBomRules, Meta(description="The BOM's grouping and field map; Altium's by default.", extra={"x-fab-route": "view", "x-wn-schema-default": {}})] = field(default_factory=lambda: FabBomRules())
    panel: Annotated[FabPanelOptions, Meta(description="The panel's Pick and Place and BOM settings; Altium's by default.", extra={"x-fab-route": "view", "x-wn-schema-default": {}})] = field(default_factory=lambda: FabPanelOptions())

class FabBomRules(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """BOM rules: grouping and field map, Altium's by default. A template is literal
text and `$Name` keywords: a component property (`$DesignItemId`, its
library reference; `$LibraryName`, the file name of its footprint's library
source; `$Footprint`; `$Package`, its package's name; `$FootprintDescription`;
`$Description`; `$Comment`), else a component parameter by name, matched
without case. A line's values come from its first component."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    key: Annotated[tuple[str, ...], Meta(description="Templates whose equal values make one BOM line; Altium's: `$LibraryName:$DesignItemId`, `$Package`.", extra={"x-wn-schema-default": ["$LibraryName:$DesignItemId", "$Package"]})] = ("$LibraryName:$DesignItemId", "$Package")
    design_number: Annotated[str, Meta(description="The design number's template (IPC-2581 OEMDesignNumberRef); Altium's: `$LibraryName:$DesignItemId`.", extra={"x-wn-schema-default": "$LibraryName:$DesignItemId"})] = "$LibraryName:$DesignItemId"
    part_number: Annotated[str, Meta(description="The part number's template (IPC-2581 internalPartNumber); Altium's: `$Package`.", extra={"x-wn-schema-default": "$Package"})] = "$Package"
    description: Annotated[tuple[str, ...], Meta(description="The description's templates, joined by `description_separator`, empty ones left out; Altium's: `$Description`, `$FootprintDescription`.", extra={"x-wn-schema-default": ["$Description", "$FootprintDescription"]})] = ("$Description", "$FootprintDescription")
    description_separator: Annotated[str, Meta(description="Altium's: ` / `.", extra={"x-wn-schema-default": " / "})] = " / "
    description_fallback: Annotated[str, Meta(description="The description when every template is empty; Altium's: `$Footprint`.", extra={"x-wn-schema-default": "$Footprint"})] = "$Footprint"
    characteristics: Annotated[tuple[str, ...], Meta(description="The parameters written as characteristics.", extra={"x-wn-schema-default": []})] = ()
    bom: Annotated[bool, Meta(description="Whether the output writes a BOM.", extra={"x-wn-schema-default": True})] = True
    populate: Annotated[bool, Meta(description="Whether the output marks each component populated or not.", extra={"x-wn-schema-default": False})] = False

class FabCatalogEntry(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One catalogued code: closed for producers, open for readers."""
    code: str
    severity: FabSeverity
    rule: Annotated[str, Meta(description="The rule in one line; it names its AOD id where one applies.")]

class FabClear(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A plane film's dark flash: no copper."""
    shape: GeomArea2D
    placement: GeomAffine2D | UnsetType = UNSET
    function: FabClearFunction
    net: str | UnsetType = UNSET
    source: Id | UnsetType = UNSET
    copy: str | UnsetType = UNSET

class FabColour(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One authored display colour and its opacity."""
    colour: Annotated[str, Meta(description="`#rrggbb`.")]
    opacity: Annotated[float, Meta(description="0 to 1.")]

class FabComponent(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One placed component, resolved for the context's variant."""
    id: Annotated[Id, Meta(description="`component.<index>`, prefixed for a copy.")]
    designator: Annotated[str, Meta(description="The trimmed designator, a label.")]
    output_designator: Annotated[str, Meta(description="The designator Pick and Place and the BOM list, where it is not `designator`.")] | UnsetType = UNSET
    unique_id: Annotated[str, Meta(description="Altium's UniqueId as the component's record saves it; absent where none is saved. A copy's is its child board's component's.")] | UnsetType = UNSET
    description: str | UnsetType = UNSET
    comment: str | UnsetType = UNSET
    footprint: str
    fitted: bool
    copy: str | UnsetType = UNSET
    side: FabSide
    package: Id | UnsetType = UNSET
    kind: FabComponentKind
    placement: Annotated[GeomAffine2D, Meta(description="Places the footprint's origin on the board.")]
    pins: tuple[FabComponentPin, ...]
    rotation: Annotated[Millidegrees, Meta(description="The rotation as Altium reports it.")]
    center: Annotated[Coordinate2D, Meta(description="Altium's pick-and-place centre: the centre of the box of its pads' anchors, or the board origin when it has no pads.")]
    height: Annotated[SignedLengthNm, Meta(description="Altium's IPC-2581 height: the tallest 3D body's overall height, else the saved HEIGHT, negative as saved.")]
    standoff: Annotated[SignedLengthNm, Meta(description="Altium's IPC-2581 standoff: the lowest 3D body's, below the board when negative.")]
    saved_height: Annotated[SignedLengthNm, Meta(description="The saved HEIGHT, 0 when none is saved, negative as saved: Altium's ODB++ height.")]
    variants: Annotated[tuple[str, ...], Meta(description="The project's variants that fit it.")]
    placement_layer: Annotated[FabLayerKey, Meta(description="The layer key of a cavity or inner-layer component.")] | UnsetType = UNSET
    mount: FabMount
    parameters: Annotated[tuple[FabParameter, ...], Meta(description="Every component parameter from the board, resolved for the variant.")]

class FabComponentPin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A component's pin."""
    name: str
    owner: Id | UnsetType = UNSET
    net: str | UnsetType = UNSET
    package_pin: Annotated[Count, Meta(description="Its index in its package's pins.")]

class FabContextOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Tier 1, `board.fab(...)`: the board's inputs and the view options every output of one `Fab` shares."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_context_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"project": "draw", "parameters": "draw", "variant": "draw", "moment": "draw", "build_number": "draw", "fonts": "draw", "mask_shapes_without_region": "draw", "backdrill_start_lands": "draw", "keepout_texts": "draw", "omit_drilled_away_inner_lands": "draw", "embedded_board_project_parameters": "draw"}
    project: Annotated[str, Meta(description="The PrjPcb the board is drawn with; absent: the one that lists the board, in its folder or the nearest folder above.", extra={"x-fab-route": "draw"})] | UnsetType = UNSET
    parameters: Annotated[dict[str, str], Meta(description="Parameters the special strings resolve from, by name, over the project's parameters of the same name.", extra={"x-fab-route": "draw", "x-wn-schema-default": {}})] = {}
    variant: Annotated[str, Meta(description="The variant by name; absent: Altium's [No Variations].", extra={"x-fab-route": "draw"})] | UnsetType = UNSET
    moment: Annotated[str, Meta(description="The ISO 8601 local date and time `.Print_Date` and `.Print_Time` draw; absent: they draw as written.", extra={"x-fab-route": "draw"})] | UnsetType = UNSET
    build_number: Annotated[str, Meta(description="What `.Application_BuildNumber` draws, the writing application's build (AOD-068); absent: it draws as written.", extra={"x-fab-route": "draw"})] | UnsetType = UNSET
    fonts: Annotated[FabFontOptions, Meta(description="The TrueType font settings.", extra={"x-fab-route": "draw", "x-wn-schema-default": {}})] = field(default_factory=lambda: FabFontOptions())
    mask_shapes_without_region: Annotated[FabDrawOrOmit, Meta(description="A pad's own mask or paste shape with no region under it: `draw` (AOD-008); `omit` reproduces Altium.", extra={"x-fab-route": "draw", "x-wn-schema-default": "draw"})] = "draw"
    backdrill_start_lands: Annotated[FabDrawOrOmit, Meta(description="A back drill's start land and its mask opening: `draw` (AOD-014); `omit` reproduces Altium.", extra={"x-fab-route": "draw", "x-wn-schema-default": "draw"})] = "draw"
    keepout_texts: Annotated[FabDrawOrOmit, Meta(description="Keepout Texts off the Keep-Out layer: `omit` (AOD-042); `draw` reproduces Altium.", extra={"x-fab-route": "draw", "x-wn-schema-default": "omit"})] = "omit"
    omit_drilled_away_inner_lands: Annotated[bool, Meta(description="Leave out the inner land of a non-plated pad whose round hole is at least as wide as its round land; Altium keeps it.", extra={"x-fab-route": "draw", "x-wn-schema-default": False})] = False
    embedded_board_project_parameters: Annotated[FabEmbeddedBoardProjectParameters, Meta(description="How embedded child boards resolve project-parameter special strings: `owning_project` (Altium's rule, default), `inherit_panel`, or `none`.", extra={"x-fab-route": "draw", "x-wn-schema-default": "owning_project"})] = "owning_project"

class FabCounterhole(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A pad's counterbore or countersink."""
    id: Id
    net: str | UnsetType = UNSET
    source: Id | UnsetType = UNSET
    copy: str | UnsetType = UNSET
    center: Coordinate2D
    diameter: LengthNm
    depth: LengthNm
    angle: Annotated[Millidegrees, Meta(description="The cone angle; 0 for a counterbore.")]
    kind: FabCounterholeKind
    side: FabFace
    plated: bool
    drill_pair: Annotated[Ordinal, Meta(description="The drill pair of its side's own span.")]
    span_keys: Annotated[tuple[FabLayerKey, FabLayerKey], Meta(description="The end layers in stack order, by key.")]

class FabCutout(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One cutout of the board's outline."""
    ring: Annotated[GeomRing2D, Meta(description="The cutout's ring as Altium stores it.")]
    source: Annotated[Id, Meta(description="The cutout's record (`region.<n>`, `shapebased_region.<n>`): what names its presentation. Absent for a hole the fold of the edge cutouts leaves.")] | UnsetType = UNSET

class FabDiagnostic(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One diagnostic; its code is in the `altium_monkey.fab_diagnostics.a0` catalog, open for readers."""
    role: FabDiagnosticRole
    layer_key: FabLayerKey | UnsetType = UNSET
    severity: FabSeverity
    code: str
    source: Id | UnsetType = UNSET
    step: Id | UnsetType = UNSET
    copy: str | UnsetType = UNSET
    message: Annotated[str, Meta(description="The readable line; carried, not judged.")]

class FabDiagnosticsCatalogA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Every code the view and the writers report."""
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_diagnostics.a0"
    schema: Literal["altium_monkey.fab_diagnostics.a0"]
    entries: tuple[FabCatalogEntry, ...]

class FabDielectric(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The dielectric data a row saves: its type, constant and loss tangent."""
    type: FabDielectricType
    constant: float
    loss_tangent: float

class FabDrill(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A hole's drill: its form, its tool, and a slot's or rectangle's rout."""
    form: FabDrillForm
    tool: LengthNm
    rout: Annotated[tuple[Coordinate2D, Coordinate2D], Meta(description="The tool centre's rout from and to, in the step's frame.")] | UnsetType = UNSET

class FabDrillPair(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One drill pair, numbered as Altium numbers `.GG<n>`, `.GD<n>` and `.TX<n>`."""
    id: Ordinal
    kind: FabDrillPairKind
    span: Annotated[tuple[str, str], Meta(description="The end layers in stack order, by display name.")]
    span_keys: Annotated[tuple[FabLayerKey, FabLayerKey], Meta(description="The same layers by key.")]
    direction: FabDrillDirection | UnsetType = UNSET

class FabFileIdentity(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A file by name and content."""
    file_name: Annotated[str, Meta(description="The file name, no path.")]
    sha256: Annotated[str, Meta(description="SHA-256 of the bytes read, 64 lowercase hex digits.")]

class FabFontOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The TrueType font settings of the Fab view."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    policy: Annotated[FabFontPolicy, Meta(description="`altium` (Altium's rule) or `embedded_first` (not Altium's rule).", extra={"x-wn-schema-default": "altium"})] = "altium"
    files: Annotated[tuple[str, ...], Meta(description="Font files that count as installed fonts.", extra={"x-wn-schema-default": []})] = ()
    folders: Annotated[tuple[str, ...], Meta(description="Folders whose font files, subfolders included, count as installed fonts.", extra={"x-wn-schema-default": []})] = ()
    standard_only: Annotated[bool, Meta(description="The standard Windows fonts alone, without this machine's, for the same output on every machine.", extra={"x-wn-schema-default": False})] = False

class FabFontReport(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The board's font report."""
    installed_fonts: FabInstalledFonts
    entries: tuple[FabFontUse, ...]

class FabFontSource(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A font's first Text."""
    source: Id | UnsetType = UNSET
    designator: Annotated[str, Meta(description="Its component's designator, empty for a free Text.")]
    location: Coordinate2D | UnsetType = UNSET

class FabFontUse(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One font and style the board's TrueType Texts and barcode captions use."""
    family: str
    bold: bool
    italic: bool
    texts: Count
    layers: tuple[str, ...]
    first_source: FabFontSource | UnsetType = UNSET
    altium: FabFontAltium
    replaced_reason: FabReplacedReason | UnsetType = UNSET
    altium_face: str
    face: str
    record: Count | UnsetType = UNSET
    policy: FabFontPolicy
    differs_from_altium: bool
    standard: bool
    embedded: bool
    embedded_copy_differs: bool
    drawn_from: FabDrawnFrom
    file: str | UnsetType = UNSET
    given_file: bool
    stand_in: str | UnsetType = UNSET
    stand_in_face: str | UnsetType = UNSET
    metric_compatible: bool
    healed_shift: Count
    simulated_bold: bool
    simulated_italic: bool
    embedded_faces: tuple[str, ...]
    installed_styles: tuple[str, ...]
    unconfirmed: str | UnsetType = UNSET
    installed_cff: bool
    code: str
    severity: FabSeverity
    message: str
    advice: str | UnsetType = UNSET
    policy_reason: str | UnsetType = UNSET

class FabGerberOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_gerbers`: one file per layer key of the Gerber file set."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_gerber_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"x2_attributes": "writer", "datum": "writer", "offset_nm": "writer", "decimal_digits": "writer", "stem": "writer", "same_coordinates": "writer", "creation_date": "writer", "degenerate_strokes": "view", "unconnected_inner_lands": "draw", "pad_masters": "writer", "drill_guide": "writer", "drill_drawing": "writer", "keepout": "writer", "profile": "writer", "mechanical_layers": "writer", "extensions": "writer", "virtual_layers": "writer", "profile_cutouts": "writer"}
    x2_attributes: Annotated[bool, Meta(description="Gerber X2 attributes (AOD-004); `false` writes plain Gerber with none, as Altium does.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    datum: Annotated[FabDatum, Meta(description="The origin output coordinates are measured from.", extra={"x-fab-route": "writer", "x-wn-schema-default": "user"})] = "user"
    offset_nm: Annotated[tuple[SignedLengthNm, SignedLengthNm], Meta(description="Output XY = absolute XY - the datum + this offset.", extra={"x-fab-route": "writer", "x-wn-schema-default": [0, 0]})] = (0, 0)
    decimal_digits: Annotated[FabDecimalDigits, Meta(description="The grid: six is a 1 nm grid (AOD-004); four reproduces Altium's deprecated grid.", extra={"x-fab-route": "writer", "x-wn-schema-default": 6})] = 6
    stem: Annotated[str, Meta(description="The file names' stem; absent: the board file's stem.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    same_coordinates: Annotated[str, Meta(description="The output set's `.SameCoordinates` ident; absent: a new GUID per output set.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    creation_date: Annotated[str, Meta(description="The ISO 8601 `.CreationDate`, with its time zone; absent: now.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    degenerate_strokes: Annotated[FabDrawOrOmit, Meta(description="A stroke with no length or no radius: `draw`, the disk it covers (AOD-001); `omit` reproduces Altium.", extra={"x-fab-route": "view", "x-wn-schema-default": "draw"})] = "draw"
    unconnected_inner_lands: Annotated[FabDrawOrOmit, Meta(description="Inner-layer lands with no connection: `draw`, Altium's Gerber without `IncludeUnconnectedMidLayerPads`; `omit` leaves them out. Gerber drops no layer.", extra={"x-fab-route": "draw", "x-wn-schema-default": "draw"})] = "draw"
    pad_masters: Annotated[bool, Meta(description="Write pad master films (`.GPT`, `.GPB`); `true` reproduces Altium's reference OutJob.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    drill_guide: Annotated[bool, Meta(description="Write drill guide films (`.GG<n>`); `true` reproduces Altium's reference OutJob.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    drill_drawing: Annotated[bool, Meta(description="Write drill drawing films (`.GD<n>`); `true` reproduces Altium's reference OutJob.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    keepout: Annotated[bool, Meta(description="Write the Keep-Out layer film (`.GKO`); `true` reproduces Altium's reference OutJob.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    profile: Annotated[bool, Meta(description="Write the board profile film (`.GM`); `true` reproduces Altium's reference OutJob.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    mechanical_layers: Annotated[tuple[FabLayerKey, ...], Meta(description="Mechanical layers to write: absent reproduces Altium's reference OutJob plot set\n(Mechanical 1..32, alternating disabled layers); `[]` writes no mechanical layers;\n`[\"used\"]` writes every mechanical layer enabled or used on the board; an explicit\nlist (e.g. `[\"MECHANICAL8\", \"MECHANICAL13\"]`, `[\"GM8\"]`, or `[\"8\"]`) writes only\nthose mechanical layers.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    extensions: Annotated[dict[str, str], Meta(description="Custom Gerber file extensions overriding Altium's default `<stem>.<ext>`.\nKeys may be canonical `FabView` layer keys (e.g. `\"TOP\"`, `\"PROFILE\"`, `\"KEEPOUT\"`,\n`\"MECHANICAL8\"`, `\"MID1\"`, `\"PLANE1\"`, `\"DRILLGUIDE1\"`, `\"CUTOUTS\"`) or Altium default\nextensions (e.g. `\"GTL\"`, `\"GM\"`, `\"GKO\"`, `\"GM8\"`, `\"G1\"`, `\"GP1\"`, `\"GG1\"`, `\"GCU\"`).\nValues are plain extension tokens (an optional leading `.` is stripped).", extra={"x-fab-route": "writer", "x-wn-schema-default": {}})] = {}
    virtual_layers: Annotated[tuple[FabLayerKey, ...], Meta(description="Additional board-derived virtual layers to lower as Gerber files:\n`\"CUTOUTS\"`, `\"PIN1_TOP\"`, `\"PIN1_BOTTOM\"`, `\"DIODES_TOP\"`, `\"DIODES_BOTTOM\"`,\n`\"ASSEMBLY_OUTLINES_TOP\"`, `\"ASSEMBLY_OUTLINES_BOTTOM\"`,\n`\"ASSEMBLY_DESIGNATORS_TOP\"`, `\"ASSEMBLY_DESIGNATORS_BOTTOM\"`.", extra={"x-fab-route": "writer", "x-wn-schema-default": []})] = ()
    profile_cutouts: Annotated[bool, Meta(description="Draw cutout hatching and `\"CUTOUT\"` callout labels directly on the board\nprofile film (`.GM`) instead of solid-filling interior cutouts.", extra={"x-fab-route": "writer", "x-wn-schema-default": False})] = False

class FabHole(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A drilled hole."""
    id: Annotated[Id, Meta(description="`via.3`; a back drill's `via.3.backdrill.top`.")]
    shape: Annotated[GeomArea2D, Meta(description="The drilled outline: a disk, a capsule (slot) or a rectangle.")]
    placement: GeomAffine2D | UnsetType = UNSET
    plated: bool
    drill_pair: Annotated[Ordinal, Meta(description="Its pair, which holds its span.")]
    role: FabHoleRole
    drill: Annotated[FabDrill, Meta(description="How the NC drill makes it; absent where the NC drill cannot make the\nshape, with a diagnostic stating why. The hole is stated either way.")] | UnsetType = UNSET
    within: Annotated[Id, Meta(description="The drilled hole it lies within: Altium's NC drill drills it nowhere (AOD-038).")] | UnsetType = UNSET
    net: str | UnsetType = UNSET
    source: Id | UnsetType = UNSET
    copy: str | UnsetType = UNSET
    tolerance: Annotated[FabTolerance, Meta(description="Absent means 0.")] | UnsetType = UNSET
    cavity: Annotated[GeomRing2D, Meta(description="A slot's cavity outline as Altium's IPC-2581 writes it, read with\n`outline_arcs: altium_chords`: the chords about each end, outside the\ntrue slot by at most 0.5 mil, in the hole's frame. Absent for any other\nhole, and for every hole under `exact`, where `shape` is the outline.")] | UnsetType = UNSET
    backdrills: Annotated[tuple[FabBackdrill, ...], Meta(description="The back drills of this via's hole.")] | UnsetType = UNSET
    via_protection: Annotated[FabViaProtection, Meta(description="A via's IPC-4761 protection, where the via saves a type; absent otherwise.")] | UnsetType = UNSET

class FabInstalledFonts(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The installed-font list the fonts were judged by."""
    kind: FabInstalledFontsKind
    font_files: tuple[str, ...]
    font_folders: tuple[str, ...]

class FabIpc2581Options(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_ipc2581`: one IPC-2581 document."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_ipc2581_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"stem": "writer", "creation_date": "writer", "degenerate_strokes": "view", "outline_arcs": "view", "merge_net_ties": "view", "negative_standoffs": "writer", "edge_cutouts": "view", "bom_rules": "view", "panel": "view", "document_layers": "writer", "virtual_layers": "writer"}
    stem: Annotated[str, Meta(description="The file name's stem; absent: the board file's stem.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    creation_date: Annotated[str, Meta(description="The ISO 8601 history timestamp, with its time zone; absent: now.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    degenerate_strokes: Annotated[FabDrawOrOmit, Meta(description="A stroke with no length or no radius: `draw`, the circle it covers (AOD-001); `omit` reproduces Altium.", extra={"x-fab-route": "view", "x-wn-schema-default": "draw"})] = "draw"
    outline_arcs: Annotated[FabOutlineArcs, Meta(description="Slot cavity outlines: `exact`, true arcs; `altium_chords` reproduces Altium's chords.", extra={"x-fab-route": "view", "x-wn-schema-default": "exact"})] = "exact"
    merge_net_ties: Annotated[bool, Meta(description="Write the nets each net tie joins as one net, Altium's MergeNetTieNets.", extra={"x-fab-route": "view", "x-wn-schema-default": False})] = False
    negative_standoffs: Annotated[FabNegativeStandoffs, Meta(description="A component standoff below zero (AOD-021).", extra={"x-fab-route": "writer", "x-wn-schema-default": "zero"})] = "zero"
    edge_cutouts: Annotated[FabEdgeCutouts, Meta(description="A cutout touching the board's outline: `fold`, a notch of the profile, one outside the board left out (AOD-071); `drop` reproduces Altium, leaving both out.", extra={"x-fab-route": "view", "x-wn-schema-default": "fold"})] = "fold"
    bom_rules: Annotated[FabBomRules, Meta(description="The BOM's grouping and field map; Altium's by default.", extra={"x-fab-route": "view", "x-wn-schema-default": {}})] = field(default_factory=lambda: FabBomRules())
    panel: Annotated[FabPanelOptions, Meta(description="The panel's Pick and Place and BOM settings; Altium's by default.", extra={"x-fab-route": "view", "x-wn-schema-default": {}})] = field(default_factory=lambda: FabPanelOptions())
    document_layers: Annotated[tuple[FabLayerKey, ...], Meta(description="Non-electrical document layers (`KEEPOUT`, `MECHANICAL<n>`, `DRILLDRAWING<n>`) written as IPC-2581 `Layer` (`DOCUMENT`) and `LayerFeature`: absent writes every non-empty document layer; `[]` writes none; an explicit list writes only those non-empty keys.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    virtual_layers: Annotated[tuple[FabLayerKey, ...], Meta(description="Additional board-derived virtual layers written as IPC-2581 `Layer` and `LayerFeature`\n(excluded from `<StackupGroup>`): `\"CUTOUTS\"` (`DOCUMENT`, side `ALL`),\n`\"PIN1_TOP\"`, `\"PIN1_BOTTOM\"`, `\"DIODES_TOP\"`, `\"DIODES_BOTTOM\"`,\n`\"ASSEMBLY_OUTLINES_TOP\"`, `\"ASSEMBLY_OUTLINES_BOTTOM\"`,\n`\"ASSEMBLY_DESIGNATORS_TOP\"`, `\"ASSEMBLY_DESIGNATORS_BOTTOM\"` (`ASSEMBLY`, side `TOP`/`BOTTOM`).", extra={"x-fab-route": "writer", "x-wn-schema-default": []})] = ()

class FabLand(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A pad or via land, or its mask or paste opening."""
    kind: FabItemKind
    net: str | UnsetType = UNSET
    source: Annotated[Id, Meta(description="The record drawn.")] | UnsetType = UNSET
    copy: Annotated[str, Meta(description="The repeat that brought it onto a panel (`flatten` only).")] | UnsetType = UNSET
    component: Annotated[Id, Meta(description="The component's id.")] | UnsetType = UNSET
    text_role: Annotated[FabTextRole, Meta(description="On glyph items only: their Text's role.")] | UnsetType = UNSET
    shape: Annotated[GeomArea2D, Meta(description="The padstack primitive, in its own frame.")]
    placement: Annotated[GeomAffine2D, Meta(description="From the shape's frame to the board; absent for identity.")] | UnsetType = UNSET
    role: FabLandRole | UnsetType = UNSET
    pin: Annotated[str, Meta(description="The pad's designator (X2 .P).")] | UnsetType = UNSET

class FabLayer(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One layer key of the layer matrix."""
    key: Annotated[FabLayerKey, Meta(description="The layer's identity.")]
    name: Annotated[str, Meta(description="Altium's name for the layer, a label.")]
    role: FabLayerRole
    side: FabLayerSide
    polarity: FabPolarity
    base: Annotated[FabLayerKey, Meta(description="The real layer a virtual key derives from.")] | UnsetType = UNSET
    copper_index: Annotated[Ordinal, Meta(description="The place in the copper stack from the top (copper layers only).")] | UnsetType = UNSET
    drill_pair: Annotated[Ordinal, Meta(description="For a drill guide or drill drawing film: its pair's id.")] | UnsetType = UNSET
    substacks: Annotated[tuple[Id, ...], Meta(description="For a mask or paste film of a board of several substacks: the substacks whose face it covers, by id.")] | UnsetType = UNSET
    film_start: FabFilmStart | UnsetType = UNSET
    flex: Annotated[bool, Meta(description="The layer is a flex layer.")] | UnsetType = UNSET
    colour: Annotated[str, Meta(description="The display colour, `#rrggbb`.")] | UnsetType = UNSET

class FabLayerItems(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The answer of one layer key."""
    key: FabLayerKey
    lands: tuple[FabLand, ...] | UnsetType = UNSET
    strokes: tuple[FabStroke, ...] | UnsetType = UNSET
    areas: tuple[FabArea, ...] | UnsetType = UNSET
    clears: Annotated[tuple[FabClear, ...], Meta(description="Negative films only.")] | UnsetType = UNSET
    texts: Annotated[tuple[FabText, ...], Meta(description="The Texts drawn here.")] | UnsetType = UNSET
    routs: Annotated[tuple[FabRout, ...], Meta(description="`ROUT` only.")] | UnsetType = UNSET
    plane: Annotated[FabPlaneParts, Meta(description="Plane films only.")] | UnsetType = UNSET

class FabModel(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One embedded STEP model the bodies draw; its bytes stay in the board."""
    id: Annotated[Id, Meta(description="`model.<index>`.")]
    name: str
    checksum: Annotated[int, Meta(description="Altium's checksum (MODEL.CHECKSUM).", ge=-9223372036854775808, le=9223372036854775807)]
    sha256: Annotated[str, Meta(description="The SHA-256 of the decompressed STEP payload, lower-case hex.")]

class FabNcDrillOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_nc_drill`: the board's NC drill set."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_nc_drill_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"stem": "writer", "datum": "writer", "offset_nm": "writer", "decimal_digits": "writer", "board_edge_rout": "writer", "board_edge_rout_tool": "view"}
    stem: Annotated[str, Meta(description="The file names' stem; absent: the board file's stem.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    datum: Annotated[FabDatum, Meta(description="The origin output coordinates are measured from.", extra={"x-fab-route": "writer", "x-wn-schema-default": "user"})] = "user"
    offset_nm: Annotated[tuple[SignedLengthNm, SignedLengthNm], Meta(description="Output XY = absolute XY - the datum + this offset.", extra={"x-fab-route": "writer", "x-wn-schema-default": [0, 0]})] = (0, 0)
    decimal_digits: Annotated[FabDecimalDigits, Meta(description="The grid; Altium's 4:4.", extra={"x-fab-route": "writer", "x-wn-schema-default": 4})] = 4
    board_edge_rout: Annotated[bool, Meta(description="Write the board-edge rout (`ROUT`), as Altium's GenerateBoardEdgeRout.", extra={"x-fab-route": "writer", "x-wn-schema-default": True})] = True
    board_edge_rout_tool: Annotated[LengthNm, Meta(description="The board-edge rout tool's diameter, Altium's BoardEdgeRoutToolDia default of 200 mil.", extra={"x-fab-route": "view", "x-wn-schema-default": 5080000})] = 5080000

class FabNet(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One net."""
    name: Annotated[str, Meta(description="Unique in its step; a copy's names are prefixed.")]
    classes: tuple[str, ...]
    tie: Annotated[Id, Meta(description="The net-tie group a net-tie component joins.")] | UnsetType = UNSET
    merged: Annotated[str, Meta(description="With `merge_net_ties`: the merged net's name.")] | UnsetType = UNSET
    unique_id: Annotated[str, Meta(description="Altium's UniqueId as the net's record saves it; absent where none is saved. A copy's is its child board's net's.")] | UnsetType = UNSET

class FabOdbppOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_odbpp`: one ODB++ job."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_odbpp_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"units": "writer", "archive": "writer", "plane_mode": "writer", "job_name": "writer", "creation_date": "writer", "document_layers": "writer", "virtual_layers": "writer", "unconnected_inner_lands": "draw"}
    units: Annotated[FabOdbppUnits, Meta(description="The unit system of the ODB++ job: `inch` (default) or `mm` (AOD-080).", extra={"x-fab-route": "writer", "x-wn-schema-default": "inch"})] = "inch"
    archive: Annotated[FabOdbppArchive, Meta(description="The output container: `tgz` (default, AOD-089), `zip`, or `directory`.", extra={"x-fab-route": "writer", "x-wn-schema-default": "tgz"})] = "tgz"
    plane_mode: Annotated[FabOdbppPlaneMode, Meta(description="How internal power/ground planes are emitted: `positive` (default) or `negative` (`POLARITY=NEGATIVE`).", extra={"x-fab-route": "writer", "x-wn-schema-default": "positive"})] = "positive"
    job_name: Annotated[str, Meta(description="The sanitized ODB++ job name (top-level archive root and `misc/info` `PRODUCT_MODEL_NAME`); absent: derived from the board file's stem.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    creation_date: Annotated[str, Meta(description="The `misc/info` `CREATION_DATE` and `SAVE_DATE` timestamp; absent: deterministic epoch fallback.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    document_layers: Annotated[tuple[FabLayerKey, ...], Meta(description="Non-electrical document layers (`KEEPOUT`, `MECHANICAL<n>`, `DRILLDRAWING<n>`) written as ODB++ `DOCUMENT` layers: absent writes every non-empty document layer; `[]` writes none; an explicit list writes only those non-empty keys.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    virtual_layers: Annotated[tuple[FabLayerKey, ...], Meta(description="Additional board-derived virtual layers written as ODB++ `DOCUMENT` layers\n(`CONTEXT=MISC`, `TYPE=DOCUMENT`, `POLARITY=POSITIVE`, excluded from the\nphysical `BOARD` stackup and `eda/data` nets): `\"CUTOUTS\"`,\n`\"PIN1_TOP\"`, `\"PIN1_BOTTOM\"`, `\"DIODES_TOP\"`, `\"DIODES_BOTTOM\"`,\n`\"CAPACITORS_TOP\"`, `\"CAPACITORS_BOTTOM\"`, `\"INDUCTORS_TOP\"`,\n`\"INDUCTORS_BOTTOM\"`, `\"RESISTORS_TOP\"`, `\"RESISTORS_BOTTOM\"`,\n`\"ASSEMBLY_OUTLINES_TOP\"`, `\"ASSEMBLY_OUTLINES_BOTTOM\"`,\n`\"ASSEMBLY_DESIGNATORS_TOP\"`, `\"ASSEMBLY_DESIGNATORS_BOTTOM\"`,\n`\"PAD_LABELS_TOP\"`, `\"PAD_LABELS_BOTTOM\"`.", extra={"x-fab-route": "writer", "x-wn-schema-default": []})] = ()
    unconnected_inner_lands: Annotated[FabDrawOrOmit, Meta(description="Inner-layer lands with no connection: `draw`, Altium's default; `omit` leaves them out with the copper layers they leave empty and their dielectrics.", extra={"x-fab-route": "draw", "x-wn-schema-default": "draw"})] = "draw"

class FabOutputString(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One output-time special string as resolved."""
    name: Annotated[str, Meta(description="The string as written, such as `.Plot_File_Name`.")]
    layer_key: Annotated[FabLayerKey, Meta(description="The layer it was resolved for, where the value depends on the layer.")] | UnsetType = UNSET
    value: str

class FabOutputStrings(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The moment of the output and each layer key's output-time strings."""
    moment: Annotated[str, Meta(description="ISO 8601 local date and time the strings were resolved at; absent when the inputs give none.")] | UnsetType = UNSET
    strings: tuple[FabOutputString, ...]

class FabOwner(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One pad or via instance; items join it by `source`."""
    id: Annotated[Id, Meta(description="The record id (`pad.12`), prefixed for a copy.")]
    kind: FabOwnerKind
    net: str | UnsetType = UNSET
    copy: str | UnsetType = UNSET
    component: Annotated[Id, Meta(description="The component's id.")] | UnsetType = UNSET
    pin: Annotated[str, Meta(description="The pad's designator.")] | UnsetType = UNSET
    placement: Annotated[GeomAffine2D, Meta(description="From the pad's or via's frame to the board.")]
    padstack: Annotated[Id, Meta(description="Its padstack's id.")] | UnsetType = UNSET
    padstack_name: Annotated[str, Meta(description="Altium's padstack name, PlaneClearance included.")]
    test_point: FabTestPoint | UnsetType = UNSET

class FabPackage(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One footprint as a package."""
    id: Id
    name: Annotated[str, Meta(description="The footprint's name, numbered where components of it differ.")]
    pins: tuple[FabPackagePin, ...]
    outline: GeomPlanarRegion | UnsetType = UNSET
    height: SignedLengthNm
    pitch: LengthNm | UnsetType = UNSET
    box: GeomBounds2D | UnsetType = UNSET

class FabPackagePin(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A package's pin, in the package's frame."""
    name: str
    placement: Annotated[GeomAffine2D, Meta(description="From the pad's frame to the package's.")]
    padstack: Id | UnsetType = UNSET
    mount: FabMount
    shape: Annotated[GeomArea2D, Meta(description="The pin's extent in the package frame, as Altium's IPC-2581 package pin\nstates it; absent for a pin that shows no copper or opening (Altium\nwrites a 0 x 0 rectangle).")] | UnsetType = UNSET

class FabPadstack(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One pad or via definition, shared by owners with equal definitions."""
    id: Id
    name: Annotated[str, Meta(description="A descriptive label.")]
    layers: tuple[FabPadstackLayer, ...]
    hole: FabPadstackHole | UnsetType = UNSET

class FabPadstackHole(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A padstack's hole, in the pad's frame."""
    shape: Annotated[GeomArea2D, Meta(description="The drilled outline in its own frame.")]
    placement: Annotated[GeomAffine2D, Meta(description="A rigid placement from the shape's frame to the pad's; absent for identity.")] | UnsetType = UNSET
    plated: bool

class FabPadstackLayer(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A padstack's shape on one layer, in the pad's frame."""
    layer_key: FabLayerKey
    use: FabPadstackUse
    shape: Annotated[GeomArea2D, Meta(description="The primitive in its own frame.")]
    placement: Annotated[GeomAffine2D, Meta(description="A rigid placement from the shape's frame to the pad's; absent for identity.")] | UnsetType = UNSET
    relief: FabRelief | UnsetType = UNSET

class FabPanelOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Panel settings applied by Pick and Place and the BOM; the defaults reproduce Altium."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    copies_in_pnp: Annotated[bool, Meta(description="Whether Pick and Place lists the copies' components; Altium's: true.", extra={"x-wn-schema-default": True})] = True
    copies_in_bom: Annotated[bool, Meta(description="Whether the BOM counts the copies' components; Altium's: false.", extra={"x-wn-schema-default": False})] = False
    copy_designators: Annotated[str, Meta(description="`same` (Altium's: each copy keeps the child's designators), or a format such as `$Component-P$CopyIndex`.", extra={"x-wn-schema-default": "same"})] = "same"

class FabParameter(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One name and its value, in source order."""
    name: str
    value: str

class FabPlaneParts(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """What a plane film is made of, with identity and resolved shapes."""
    strokes: Annotated[tuple[FabStroke, ...], Meta(description="Split lines (`plane_split`), the pullback along each board edge (`plane_pullback`) and stroke text.")] | UnsetType = UNSET
    areas: Annotated[tuple[FabArea, ...], Meta(description="Fills, regions and outline text on the plane.")] | UnsetType = UNSET
    reliefs: Annotated[tuple[FabReliefFlash, ...], Meta(description="One per thermal relief.")] | UnsetType = UNSET

class FabPnpOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_pnp`: the Pick and Place CSV."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_pnp_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"units": "writer", "panel": "view"}
    units: Annotated[FabPnpUnits, Meta(description="The centres' units: `mm`, Altium's Metric; `mil`, its Imperial.", extra={"x-fab-route": "writer", "x-wn-schema-default": "mm"})] = "mm"
    panel: Annotated[FabPanelOptions, Meta(description="The panel's Pick and Place and BOM settings; Altium's by default.", extra={"x-fab-route": "view", "x-wn-schema-default": {}})] = field(default_factory=lambda: FabPanelOptions())

class FabProducer(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """What produced the answers."""
    language: FabProducerLanguage
    version: Annotated[str, Meta(description="The package version.")]
    revision: Annotated[str, Meta(description="The source revision, where the package knows it.")] | UnsetType = UNSET

class FabProfile(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The board's outline, as saved."""
    outer: Annotated[GeomRing2D, Meta(description="The outer ring as Altium stores it.")]
    cutouts: Annotated[tuple[FabCutout, ...], Meta(description="Each cutout as Altium stores it.")]

class FabProject(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The PrjPcb the board is read in."""
    file_name: Annotated[str, Meta(description="The file name, no path.")]
    parameters: Annotated[tuple[FabParameter, ...], Meta(description="The project parameters as applied.")]
    variant: Annotated[str, Meta(description="The variant; absent for Altium's [No Variations].")] | UnsetType = UNSET
    variant_allows_fabrication: Annotated[bool, Meta(description="Whether the variant allows fabrication outputs (its AllowFabrication); absent with no variant.")] | UnsetType = UNSET

class FabRelief(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A thermal relief's shapes and parameters, in the relief's frame."""
    void: Annotated[GeomArea2D, Meta(description="The outer edge: a disk, a capsule or a rectangle.")]
    core: Annotated[GeomArea2D, Meta(description="The copper core.")]
    spokes: Count
    spoke_width: LengthNm
    angle: Millidegrees

class FabReliefFlash(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One thermal relief on a plane."""
    source: Annotated[Id, Meta(description="The hole's pad or via.")]
    net: str | UnsetType = UNSET
    copy: str | UnsetType = UNSET
    placement: Annotated[GeomAffine2D, Meta(description="The relief's centre and turn.")]
    relief: FabRelief

class FabRepeat(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One copy of a child step on this step."""
    id: Annotated[Id, Meta(description="`e<record>[<row>,<column>]`.")]
    step: Id
    placement: Annotated[GeomAffine2D, Meta(description="From the child's nanometres to this step's.")]
    outline: Annotated[GeomRing2D, Meta(description="The child's outer outline as placed.")]
    array: FabRepeatArray | UnsetType = UNSET
    flattened: Annotated[bool, Meta(description="This step's answers carry the copy's content (`flatten`, one level, AOD-043).")]
    layers: Annotated[tuple[FabLayerKey, ...], Meta(description="The keys the copy transmits.")] | UnsetType = UNSET

class FabRepeatArray(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """An embedded board record's array."""
    rows: Ordinal
    columns: Ordinal
    row_pitch: LengthNm
    column_pitch: LengthNm

class FabRout(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One closed board-edge rout path."""
    path: Annotated[GeomRing2D, Meta(description="The tool centre's path in the board frame, a copy's already placed.")]
    copy: Annotated[str, Meta(description="The repeat whose outline it routs.")] | UnsetType = UNSET

class FabRowColour(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A substack's colour for one of its rows."""
    row: Id
    colour: Annotated[str, Meta(description="`#rrggbb`.")]

class FabSidePair(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Test point flags of one side pair."""
    top: bool
    bottom: bool

class FabStackRow(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One row of a stackup, in stack order."""
    id: Id
    kind: FabStackRowKind
    name: str
    layer_key: Annotated[FabLayerKey, Meta(description="The row's layer key; a dielectric row's `DIELECTRIC<n>`.")] | UnsetType = UNSET
    thickness: LengthNm
    material: str | UnsetType = UNSET
    dielectric: FabDielectric | UnsetType = UNSET
    copper_weight: Annotated[float, Meta(description="Ounces per square foot.")] | UnsetType = UNSET
    colour: Annotated[str, Meta(description="The row's saved material colour, `#rrggbb`.")] | UnsetType = UNSET

class FabStackup(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A step's stackup."""
    thickness: LengthNm
    rows: tuple[FabStackRow, ...]
    substacks: tuple[FabSubstack, ...]
    service_substacks: Annotated[tuple[FabSubstack, ...], Meta(description="Altium's service stackups, such as a cavity's, numbered after `substacks`; their rows are among `rows`.")] | UnsetType = UNSET

class FabStepData(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One view's answers: its board's step."""
    board: FabBoard
    layers: Annotated[tuple[FabLayer, ...], Meta(description="The layer matrix, in Altium's IPC-2581 order, dielectric rows interleaved.")]
    items: Annotated[tuple[FabLayerItems, ...], Meta(description="One per `layers` key, in its order.")]
    drill_pairs: tuple[FabDrillPair, ...]
    holes: tuple[FabHole, ...]
    counterholes: tuple[FabCounterhole, ...]
    profile: FabProfile | UnsetType = UNSET
    repeats: tuple[FabRepeat, ...]
    owners: tuple[FabOwner, ...]
    padstacks: tuple[FabPadstack, ...]
    components: tuple[FabComponent, ...]
    packages: tuple[FabPackage, ...]
    bodies: tuple[FabBody, ...]
    models: tuple[FabModel, ...]
    nets: tuple[FabNet, ...]
    stackup: FabStackup
    regions: tuple[FabBoardRegion, ...]
    appearance: FabAppearance | UnsetType = UNSET
    bom: tuple[FabBomLine, ...]
    fonts: FabFontReport
    diagnostics: Annotated[tuple[FabDiagnostic, ...], Meta(description="Every scope's: layers in matrix order, then the parts. A layer's notes\nare what its answer leaves out, then its records' notes in their draw\norder, each record's together (by the record a note names: polygons,\npads, vias, tracks, arcs, fills, texts, Regions, then what the view\nbuilds for dimensions and layer stack tables, each kind in record\norder), then the notes its draw adds after them.")]

class FabStroke(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One stroked segment in the board frame, whole nanometres."""
    kind: FabItemKind
    net: str | UnsetType = UNSET
    source: Annotated[Id, Meta(description="The record drawn.")] | UnsetType = UNSET
    copy: Annotated[str, Meta(description="The repeat that brought it onto a panel (`flatten` only).")] | UnsetType = UNSET
    component: Annotated[Id, Meta(description="The component's id.")] | UnsetType = UNSET
    text_role: Annotated[FabTextRole, Meta(description="On glyph items only: their Text's role.")] | UnsetType = UNSET
    shape: Annotated[GeomSweptPath2D, Meta(description="One line or circular arc, swept with its width and cap; round caps when plotted.")]
    full_turn: Annotated[bool, Meta(description="The arc is a full turn; its ends are equal.")] | UnsetType = UNSET

class FabSubstack(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One substack: its rows by id."""
    id: Id
    name: str
    rows: tuple[Id, ...]
    form: FabSubstackForm
    source_ref: Annotated[str, Meta(description="The substack's saved identity, the layer stack id a board region names (`LAYERSTACKID`).")] | UnsetType = UNSET
    thickness: Annotated[LengthNm, Meta(description="The sum of its rows' thicknesses.")] | UnsetType = UNSET
    primary: Annotated[bool, Meta(description="The board's own substack, outside every board region.")] | UnsetType = UNSET
    colours: Annotated[tuple[FabRowColour, ...], Meta(description="Colours this substack saves for its rows over theirs.")] | UnsetType = UNSET

class FabSvgOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`to_svg` and `to_layer_svgs`: the board's SVG images."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_svg_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"layers": "writer", "layer_colours": "writer", "scale": "writer", "hidden_component_texts": "draw", "degenerate_strokes": "view", "mirror": "writer", "clip_to_outline": "writer", "clip_holes": "writer", "metadata": "writer", "annotations": "writer"}
    layers: Annotated[tuple[FabLayerKey, ...], Meta(description="The layer keys drawn, in paint order (`to_svg`), or imaged (`to_layer_svgs`), `PROFILE` the outline and `DRILLS` the holes; absent: every key, `to_svg` the bottom side first, then the top, the mechanical, keep-out and profile layers and the holes.", extra={"x-fab-route": "writer"})] | UnsetType = UNSET
    layer_colours: Annotated[dict[str, str], Meta(description="Colours by layer key, `#rrggbb`; a key not given takes its layer's colour.", extra={"x-fab-route": "writer", "x-wn-schema-default": {}})] = {}
    scale: Annotated[float, Meta(description="The display size of one millimetre, the geometry staying in millimetres.", extra={"x-fab-route": "writer", "x-wn-schema-default": 1})] = 1.0
    hidden_component_texts: Annotated[FabDrawOrOmit, Meta(description="Component Texts hidden by NAMEON or COMMENTON: `omit`; `draw` draws them.", extra={"x-fab-route": "draw", "x-wn-schema-default": "omit"})] = "omit"
    degenerate_strokes: Annotated[FabDrawOrOmit, Meta(description="A stroke with no length or no radius: `draw`, the disk it covers (AOD-001); `omit` reproduces Altium.", extra={"x-fab-route": "view", "x-wn-schema-default": "draw"})] = "draw"
    mirror: Annotated[bool, Meta(description="The bottom view: each image mirrored left to right about its frame's centre.", extra={"x-fab-route": "writer", "x-wn-schema-default": False})] = False
    clip_to_outline: Annotated[bool, Meta(description="Each key's items clipped to the board: the profile's outline less its cutouts.", extra={"x-fab-route": "writer", "x-wn-schema-default": False})] = False
    clip_holes: Annotated[bool, Meta(description="The holes knocked out of each copper key their drill pairs span.", extra={"x-fab-route": "writer", "x-wn-schema-default": False})] = False
    metadata: Annotated[bool, Meta(description="Each element names its item (`data-kind`, `data-id`, `data-net`, `data-source`).", extra={"x-fab-route": "writer", "x-wn-schema-default": False})] = False
    annotations: Annotated[tuple[FabSvgAnnotation, ...], Meta(description="What each image draws over its layers, by kind, each once; none by default.", extra={"x-fab-route": "writer", "x-wn-schema-default": []})] = ()

class FabSvgOriginMarker(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="origin_marker", tag_field="kind"):
    """A circle and cross at the board's user origin (`board().origin`; a footprint's is (0, 0)), drawn over the layers; its box joins the image's frame."""
    kind: ClassVar[str] = "origin_marker"
    pass

class FabSvgPadLabels(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="pad_labels", tag_field="kind"):
    """Each copper land's pad designator (`pin`), centred on the land and fitted inside it, drawn over the layers."""
    kind: ClassVar[str] = "pad_labels"
    pass

class FabTestPoint(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A pad's or via's test point flags."""
    fabrication: FabSidePair
    assembly: FabSidePair

class FabText(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One Text record drawn on this layer; its glyph items name it by `source`."""
    source: Id
    copy: str | UnsetType = UNSET
    string: Annotated[str, Meta(description="As drawn, special strings resolved from the context's strings.")]
    placement: GeomAffine2D
    role: FabTextRole
    component: Id | UnsetType = UNSET

class FabTolerance(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A hole tolerance in nanometres."""
    minus: LengthNm
    plus: LengthNm

class FabViaProtection(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A via's IPC-4761 protection: its saved type."""
    type: FabViaProtectionType

class FabViewA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A Fab view's dump: its context and each view's answers."""
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_view.a0"
    schema: Literal["altium_monkey.fab_view.a0"]
    context: FabViewContext
    steps: Annotated[tuple[FabStepData, ...], Meta(description="`s0`, then each child view once.", min_length=1)]

class FabViewContext(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The view's context, fixed at build: its switches, options and board inputs; the dump's header."""
    geometry: FabGeometry
    copies: FabCopies
    variant: FabVariantUse
    variations: Annotated[FabVariations, Meta(description="Which parts the variant's parameter variations vary: `designator` for Pick and Place, `unique_id` for every other output.")]
    options: FabViewOptions
    project: FabProject | UnsetType = UNSET
    bom_rules: FabBomRules | UnsetType = UNSET
    panel: FabPanelOptions | UnsetType = UNSET
    output_strings: Annotated[FabOutputStrings, Meta(description="The moment and each key's output-time strings.")]
    producer: FabProducer

class FabViewOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Every view option that changes the answers, as the view was built with them."""
    mask_shapes_without_region: Annotated[FabDrawOrOmit, Meta(description="A pad's own mask or paste shape with no region under it (AOD-008).")]
    backdrill_start_lands: Annotated[FabDrawOrOmit, Meta(description="A back drill's start land and its mask opening (AOD-014).")]
    keepout_texts: Annotated[FabDrawOrOmit, Meta(description="Keepout Texts off the Keep-Out layer (AOD-042).")]
    omit_drilled_away_inner_lands: Annotated[bool, Meta(description="The inner land of a non-plated pad whose round hole is at least as wide as its round land is left out.")]
    font_policy: FabFontPolicy
    code39_table: Annotated[bool, Meta(description="Altium's Code 39 table (a private test hook), recorded for its effect.")]
    merge_net_ties: Annotated[bool, Meta(description="Net-tie nets are merged (Altium's IPC-2581 MergeNetTieNets; net `merged`).")]
    board_edge_rout_tool: Annotated[LengthNm, Meta(description="The board-edge rout tool's diameter (`ROUT`).")] | UnsetType = UNSET
    degenerate_strokes: Annotated[FabDrawOrOmit, Meta(description="A stroke whose centreline is one point (a zero-length line, a\nzero-radius arc): `draw` states a dot as the disk it covers; `omit`\nleaves it out, by Altium's Gerber rule when plotted and its IPC-2581\nrule when saved (AOD-001).")]
    hidden_component_texts: Annotated[FabDrawOrOmit, Meta(description="Component Texts hidden by NAMEON or COMMENTON: `omit` leaves them out, `draw` draws them.")]
    unconnected_inner_lands: Annotated[FabDrawOrOmit, Meta(description="Inner-layer lands with no connection: `omit` leaves them out and, in ODB++, the copper layers they leave empty.")]
    outline_arcs: Annotated[FabOutlineArcs, Meta(description="How slot cavity outlines are stated.")]
    edge_cutouts: Annotated[FabEdgeCutouts, Meta(description="How cutouts that touch the outline or lie outside it are stated (`profile()`).")]

class FabViewRequestOptions(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """`fab.view()`: the view a lowering of the caller's own reads, by the
switches each `to_*` sets for itself and the view options it would take.
Not the dump's `FabViewOptions`, which records the options a view was
drawn with."""
    __wn_annotations__: ClassVar[dict[str, object]] = {"x-fab-options": True}
    __wn_schema_id__: ClassVar[str] = "altium_monkey.fab_view_request_options.a0"
    __fab_routes__: ClassVar[dict[str, str]] = {"geometry": "view", "copies": "view", "variant": "view", "variations": "view", "degenerate_strokes": "view", "unconnected_inner_lands": "draw", "hidden_component_texts": "draw", "board_edge_rout_tool": "view", "outline_arcs": "view", "merge_net_ties": "view", "edge_cutouts": "view"}
    geometry: Annotated[FabGeometry, Meta(description="How shapes are expressed: `saved`, as Altium describes them; `plotted`, as a plotter fills them.", extra={"x-fab-route": "view", "x-wn-schema-default": "saved"})] = "saved"
    copies: Annotated[FabCopies, Meta(description="A panel's copies: `flatten`, one level of each array's placed copies (AOD-043); `steps`, the panel's own content only.", extra={"x-fab-route": "view", "x-wn-schema-default": "flatten"})] = "flatten"
    variant: Annotated[FabVariantUse, Meta(description="How the variant applies: `applied`, always; `fabrication`, as for no variant unless the variant allows fabrication outputs.", extra={"x-fab-route": "view", "x-wn-schema-default": "applied"})] = "applied"
    variations: Annotated[FabVariations, Meta(description="Which parts the variant's parameter variations vary: `unique_id`, as Altium's PcbDoc BOM; `designator`, as its Pick and Place.", extra={"x-fab-route": "view", "x-wn-schema-default": "unique_id"})] = "unique_id"
    degenerate_strokes: Annotated[FabDrawOrOmit, Meta(description="A stroke with no length or no radius: `draw`, the disk it covers (AOD-001); `omit` reproduces Altium.", extra={"x-fab-route": "view", "x-wn-schema-default": "draw"})] = "draw"
    unconnected_inner_lands: Annotated[FabDrawOrOmit, Meta(description="Inner-layer lands with no connection: `draw`, as Altium draws them by default; `omit` leaves them out.", extra={"x-fab-route": "draw", "x-wn-schema-default": "draw"})] = "draw"
    hidden_component_texts: Annotated[FabDrawOrOmit, Meta(description="Component Texts hidden by NAMEON or COMMENTON: `omit`, as Altium's outputs leave them out; `draw` draws them, as `to_svg` may.", extra={"x-fab-route": "draw", "x-wn-schema-default": "omit"})] = "omit"
    board_edge_rout_tool: Annotated[LengthNm, Meta(description="The board-edge rout tool's diameter (`ROUT`), Altium's BoardEdgeRoutToolDia default of 200 mil.", extra={"x-fab-route": "view", "x-wn-schema-default": 5080000})] = 5080000
    outline_arcs: Annotated[FabOutlineArcs, Meta(description="Slot cavity outlines: `exact`, true arcs; `altium_chords` states Altium's chords (`FabHole.cavity`).", extra={"x-fab-route": "view", "x-wn-schema-default": "exact"})] = "exact"
    merge_net_ties: Annotated[bool, Meta(description="The nets each net tie joins, merged as one net (`FabNet.merged`), Altium's MergeNetTieNets.", extra={"x-fab-route": "view", "x-wn-schema-default": False})] = False
    edge_cutouts: Annotated[FabEdgeCutouts, Meta(description="Cutouts that touch the board's outline or lie outside it (`profile()`): `saved`, as the board saves them; `fold` and `drop` as IPC-2581 takes them.", extra={"x-fab-route": "view", "x-wn-schema-default": "saved"})] = "saved"

class BomOptions(TypedDict, total=False):
    """The keywords of ``FabBomOptions``, each optional."""

    bom_rules: BomRules
    panel: PanelOptions

class BomRules(TypedDict, total=False):
    """The keywords of ``FabBomRules``, each optional."""

    key: Sequence[str]
    design_number: str
    part_number: str
    description: Sequence[str]
    description_separator: str
    description_fallback: str
    characteristics: Sequence[str]
    bom: bool
    populate: bool

class ContextOptions(TypedDict, total=False):
    """The keywords of ``FabContextOptions``, each optional."""

    project: str
    parameters: dict[str, str]
    variant: str
    moment: str
    build_number: str
    fonts: FontOptions
    mask_shapes_without_region: FabDrawOrOmit
    backdrill_start_lands: FabDrawOrOmit
    keepout_texts: FabDrawOrOmit
    omit_drilled_away_inner_lands: bool
    embedded_board_project_parameters: FabEmbeddedBoardProjectParameters

class FontOptions(TypedDict, total=False):
    """The keywords of ``FabFontOptions``, each optional."""

    policy: FabFontPolicy
    files: Sequence[str]
    folders: Sequence[str]
    standard_only: bool

class GerberOptions(TypedDict, total=False):
    """The keywords of ``FabGerberOptions``, each optional."""

    x2_attributes: bool
    datum: FabDatum
    offset_nm: tuple[SignedLengthNm, SignedLengthNm]
    decimal_digits: FabDecimalDigits
    stem: str
    same_coordinates: str
    creation_date: str
    degenerate_strokes: FabDrawOrOmit
    unconnected_inner_lands: FabDrawOrOmit
    pad_masters: bool
    drill_guide: bool
    drill_drawing: bool
    keepout: bool
    profile: bool
    mechanical_layers: Sequence[FabLayerKey]
    extensions: dict[str, str]
    virtual_layers: Sequence[FabLayerKey]
    profile_cutouts: bool

class Ipc2581Options(TypedDict, total=False):
    """The keywords of ``FabIpc2581Options``, each optional."""

    stem: str
    creation_date: str
    degenerate_strokes: FabDrawOrOmit
    outline_arcs: FabOutlineArcs
    merge_net_ties: bool
    negative_standoffs: FabNegativeStandoffs
    edge_cutouts: FabEdgeCutouts
    bom_rules: BomRules
    panel: PanelOptions
    document_layers: Sequence[FabLayerKey]
    virtual_layers: Sequence[FabLayerKey]

class NcDrillOptions(TypedDict, total=False):
    """The keywords of ``FabNcDrillOptions``, each optional."""

    stem: str
    datum: FabDatum
    offset_nm: tuple[SignedLengthNm, SignedLengthNm]
    decimal_digits: FabDecimalDigits
    board_edge_rout: bool
    board_edge_rout_tool: LengthNm

class OdbppOptions(TypedDict, total=False):
    """The keywords of ``FabOdbppOptions``, each optional."""

    units: FabOdbppUnits
    archive: FabOdbppArchive
    plane_mode: FabOdbppPlaneMode
    job_name: str
    creation_date: str
    document_layers: Sequence[FabLayerKey]
    virtual_layers: Sequence[FabLayerKey]
    unconnected_inner_lands: FabDrawOrOmit

class PanelOptions(TypedDict, total=False):
    """The keywords of ``FabPanelOptions``, each optional."""

    copies_in_pnp: bool
    copies_in_bom: bool
    copy_designators: str

class PnpOptions(TypedDict, total=False):
    """The keywords of ``FabPnpOptions``, each optional."""

    units: FabPnpUnits
    panel: PanelOptions

class SvgOptions(TypedDict, total=False):
    """The keywords of ``FabSvgOptions``, each optional."""

    layers: Sequence[FabLayerKey]
    layer_colours: dict[str, str]
    scale: float
    hidden_component_texts: FabDrawOrOmit
    degenerate_strokes: FabDrawOrOmit
    mirror: bool
    clip_to_outline: bool
    clip_holes: bool
    metadata: bool
    annotations: Sequence[FabSvgAnnotation]

class ViewRequestOptions(TypedDict, total=False):
    """The keywords of ``FabViewRequestOptions``, each optional."""

    geometry: FabGeometry
    copies: FabCopies
    variant: FabVariantUse
    variations: FabVariations
    degenerate_strokes: FabDrawOrOmit
    unconnected_inner_lands: FabDrawOrOmit
    hidden_component_texts: FabDrawOrOmit
    board_edge_rout_tool: LengthNm
    outline_arcs: FabOutlineArcs
    merge_net_ties: bool
    edge_cutouts: FabEdgeCutouts

WN_MODEL_OPS: dict[str, tuple[object, ...]] = {
}

WN_SCHEMA_ROOTS: dict[object, str] = {
    FabBomOptions: "altium_monkey.fab_bom_options.a0",
    FabContextOptions: "altium_monkey.fab_context_options.a0",
    FabDiagnosticsCatalogA0: "altium_monkey.fab_diagnostics.a0",
    FabGerberOptions: "altium_monkey.fab_gerber_options.a0",
    FabIpc2581Options: "altium_monkey.fab_ipc2581_options.a0",
    FabNcDrillOptions: "altium_monkey.fab_nc_drill_options.a0",
    FabOdbppOptions: "altium_monkey.fab_odbpp_options.a0",
    FabPnpOptions: "altium_monkey.fab_pnp_options.a0",
    FabSvgOptions: "altium_monkey.fab_svg_options.a0",
    FabViewA0: "altium_monkey.fab_view.a0",
    FabViewRequestOptions: "altium_monkey.fab_view_request_options.a0",
}

__all__ = ("Count", "FabAppearance", "FabArea", "FabBackdrill", "FabBend", "FabBoard", "FabBoardRegion", "FabBody", "FabBodyKind", "FabBodyPose", "FabBodyProjection", "FabBomLine", "FabBomOptions", "FabBomRules", "FabCatalogEntry", "FabClear", "FabClearFunction", "FabColour", "FabComponent", "FabComponentKind", "FabComponentPin", "FabContextOptions", "FabCopies", "FabCounterhole", "FabCounterholeKind", "FabCutout", "FabDatum", "FabDecimalDigits", "FabDiagnostic", "FabDiagnosticRole", "FabDiagnosticsCatalogA0", "FabDielectric", "FabDielectricType", "FabDrawnFrom", "FabDrawOrOmit", "FabDrill", "FabDrillDirection", "FabDrillForm", "FabDrillPair", "FabDrillPairKind", "FabEdgeCutouts", "FabEmbeddedBoardProjectParameters", "FabFace", "FabFileIdentity", "FabFilmStart", "FabFontAltium", "FabFontOptions", "FabFontPolicy", "FabFontReport", "FabFontSource", "FabFontUse", "FabGeometry", "FabGerberOptions", "FabHole", "FabHoleRole", "FabInstalledFonts", "FabInstalledFontsKind", "FabIpc2581Options", "FabItemKind", "FabLand", "FabLandRole", "FabLayer", "FabLayerItems", "FabLayerKey", "FabLayerRole", "FabLayerSide", "FabModel", "FabMount", "FabNcDrillOptions", "FabNegativeStandoffs", "FabNet", "FabOdbppArchive", "FabOdbppOptions", "FabOdbppPlaneMode", "FabOdbppUnits", "FabOutlineArcs", "FabOutputString", "FabOutputStrings", "FabOwner", "FabOwnerKind", "FabPackage", "FabPackagePin", "FabPadstack", "FabPadstackHole", "FabPadstackLayer", "FabPadstackUse", "FabPanelOptions", "FabParameter", "FabPlaneParts", "FabPnpOptions", "FabPnpUnits", "FabPolarity", "FabProducer", "FabProducerLanguage", "FabProfile", "FabProject", "FabRelief", "FabReliefFlash", "FabRepeat", "FabRepeatArray", "FabReplacedReason", "FabRout", "FabRowColour", "FabSeverity", "FabSide", "FabSidePair", "FabStackRow", "FabStackRowKind", "FabStackup", "FabStepData", "FabStroke", "FabSubstack", "FabSubstackForm", "FabSvgAnnotation", "FabSvgOptions", "FabSvgOriginMarker", "FabSvgPadLabels", "FabTestPoint", "FabText", "FabTextRole", "FabTolerance", "FabVariantUse", "FabVariations", "FabViaProtection", "FabViaProtectionType", "FabViewA0", "FabViewContext", "FabViewOptions", "FabViewRequestOptions", "Id", "LengthNm", "Millidegrees", "Ordinal", "SignedLengthNm", "BomOptions", "BomRules", "ContextOptions", "FontOptions", "GerberOptions", "Ipc2581Options", "NcDrillOptions", "OdbppOptions", "PanelOptions", "PnpOptions", "SvgOptions", "ViewRequestOptions", "WN_MODEL_OPS", "WN_SCHEMA_ROOTS",)
