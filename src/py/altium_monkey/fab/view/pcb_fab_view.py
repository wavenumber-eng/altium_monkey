"""Lazy, source-preserving PCB manufacturing queries."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
import hashlib
from heapq import merge
from weakref import WeakKeyDictionary
import math
from fractions import Fraction
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING, Literal, NamedTuple, TypeAlias, TypeVar, cast


from altium_monkey.altium_installed_fonts import InstalledFonts
from altium_monkey.altium_embedded_files import EmbeddedFontsEnd
from altium_monkey.altium_embedded_font_helpers import (
    EmbeddedFontResolver,
    _EmbeddedFontResolver,
    _embedded_font_resolver_for_pcbdoc,
)
from altium_monkey.altium_pcb_enums import (
    MechanicalLayerKind,
    PadHoleShape,
    PadShape,
    PcbGuidType,
    PcbIpc4761ViaType,
    PcbNetClassKind,
    PcbRegionKind,
    PcbViaStructureFeatureSide,
    PcbViaStructureFeatureType,
)
from altium_monkey.altium_pcb_component import AltiumPcbComponent
from altium_monkey.altium_pcb_custom_shapes import (
    AltiumPcbCustomPadLayerShape,
    AltiumPcbCustomPadShape,
    shape_regions_left_out_after_custom_pads,
)
from altium_monkey.altium_pcb_rule import (
    AltiumBackDrillingRule,
    AltiumPcbRule,
    AltiumPasteMaskExpansionRule,
    AltiumPlaneClearanceRule,
    AltiumPlaneConnectRule,
    AltiumSolderMaskExpansionRule,
)
from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold
from altium_monkey.altium_pcb_layer_context import (
    PcbContextLayer,
    PcbContextSubstack,
    PcbLayerContext,
    PcbLayerFace,
    PcbLayerKind,
)
from altium_monkey.altium_pcb_layer_ref import (
    _RESERVED_SYSTEM_MECHANICAL_MAX,
    _RESERVED_SYSTEM_MECHANICAL_MIN,
    PcbLayerFamily,
    PcbLayerRef,
    PcbSignalLayerKind,
)
from altium_monkey.altium_pcb_source_snapshot import (
    DeferredPcbDocSourceRevision,
    PcbDocSourceRevisionSnapshot,
    bind_source_revision,
    capture_pcbdoc_source_revision,
)
from altium_monkey.altium_pcb_custom_mask_shapes import (
    PcbMaskLayerShape,
    PcbMaskShapeLayer,
)
from altium_monkey.altium_pcb_special_strings import (
    normalize_project_parameters,
    substitute_pcb_special_strings,
)
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab_view_contracts.generated import (
    FabDrillPairKind,
    FabEmbeddedBoardProjectParameters,
)
from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
from altium_monkey.altium_record_pcb__arc import AltiumPcbArc
from altium_monkey.altium_record_pcb__component_body import AltiumPcbComponentBody
from altium_monkey.altium_record_pcb__fill import AltiumPcbFill
from altium_monkey.altium_record_pcb__netclass import AltiumPcbNetClass
from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.altium_record_pcb__polygon import (
    AltiumPcbPolygon,
    PcbPolygonVertex,
)
from altium_monkey.altium_pcbdoc_unions import (
    PCB_USER_UNION_MEMBER_COLLECTIONS,
    pcb_primitive_user_union_index,
)
from altium_monkey.altium_record_pcb__region import AltiumPcbRegion, RegionVertex
from altium_monkey.altium_record_pcb__shapebased_region import (
    AltiumPcbShapeBasedRegion,
    PcbExtendedVertex,
    PcbSimpleVertex,
)
from altium_monkey.altium_record_pcb__track import AltiumPcbTrack
from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.altium_stroke_font_data import (
    STROKE_FONT_DEFAULT,
    STROKE_FONT_SANS_SERIF,
    STROKE_FONT_SERIF,
)
from altium_monkey.fab.view.backdrills import BackdrillHole, backdrill_holes
from altium_monkey.fab.view.board_regions import without_zero_length_edges
from altium_monkey.fab.view.counterholes import (
    DrawnCounterhole,
    counterhole_covers_land,
    counterhole_reach_diameters,
    resolve_counterholes,
)
from altium_monkey.altium_pcb_text_geometry import pcb_text_position_from_snap_point
from altium_monkey.altium_text_to_polygon import (
    BarcodeRenderer,
    FontPolicy,
    GdiFontPlacement,
    _checked_font_policy,
    _NATIVE_STROKE_ADVANCE_ADJUSTMENTS,
    StrokeTextResult,
    TextPolygonResult,
    TrueTypeTextRenderer,
    _stroke_font_codes,
    render_pcb_text,
)
from altium_monkey.fab.font_report import (
    PcbFontDiagnostic,
    PcbFontPathKind,
    PcbFontReport,
    PcbFontSource,
    PcbFontUses,
    copy_unreadable_diagnostic,
    font_file_missing_diagnostic,
    font_report,
    font_use,
    fonts_end_diagnostic,
)
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArc2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPath2D,
    GeomPathSegment2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRectangleCorner,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomSweptPath2D,
)
from altium_monkey.geom.affine_semantic_kernel import (
    affine_inverse,
    affine_transform_xy,
)

from altium_monkey.fab.view.dimensions import (
    DimensionDrawingError,
    DimensionGraphics,
    TextBox,
    dimension_graphics,
)
from altium_monkey.fab.view.layer_stack_tables import (
    LayerStackTableError,
    LayerStackTableGraphics,
    board_outline_bounds,
    is_layer_stack_table,
    layer_stack_table_graphics,
)
from altium_monkey.fab.view.embedded_boards import (
    composes_embedded_boards,
    composes_embedded_graphics,
    embedded_film_faces,
    embedded_mechanical_numbers,
)
from altium_monkey.fab.view.output_layers import (
    UNREGISTERED_MECHANICAL,
    _layer_names,
    active_substacks,
    left_out_copper_layers,
    substack_layers,
    unlisted_surface_layers,
    unregistered_mechanical_layer,
)
from altium_monkey.fab.view.surface_films import (
    PcbSurfaceFilm,
    item_anchor,
    film_at,
    surface_film_face,
    surface_films,
)
from altium_monkey.fab.view.profile_validation import (
    PcbMaterializationError,
    encloses_no_area,
    validate_resolved_profile_vertices,
)
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingRuleBoardUnit,
    ManufacturingRuleQuery,
    PcbRuleResolutionError,
    differential_pair_reach_unshown,
    select_manufacturing_rule,
)
from altium_monkey.fab.view.plane_film import (
    CHORD_NM,
    TOLERANCE_NM,
    PlaneArea,
    PlaneAreaIndex,
    PlaneHole,
    PlaneSplit,
    area_parts,
    hole_reach,
    plane_areas,
    quarter_segments,
    shape_polygon,
    stroke_polygon,
)
from altium_monkey.fab.geometry.placed import (
    ClearFunction,
    segments_from_path,
    shape_from_geometry,
    spike_free_ring,
)
from altium_monkey.fab.view.resolved_inputs import (
    DifferentialPairFacts,
    PadRuleMaskCaches,
    PcbResolvedInputError,
    XSignalFacts,
    RuleClassIndex,
    RuleObjectOwnership,
    pad_rule_mask_caches,
    _manufacturing_rule_query,
    ResolvedPadLandInput,
    ResolvedArcInput,
    _resolved_arc_input,
    _resolved_layer_binding,
    drawn_arc,
    ResolvedPasteMaskInput,
    ResolvedPasteMaskSideInput,
    ResolvedProfileContourInput,
    ResolvedProfileVertex,
    ResolvedSolderMaskInput,
    ResolvedSolderMaskSideInput,
    ResolvedViaLandInput,
    ResolvedWinningValue,
    resolve_direct_pad_land,
    resolve_pad_land_for_layer,
    resolve_pad_paste_mask_for_view,
    resolve_pad_solder_mask_for_view,
    resolve_primitive_mask_expansion,
    MaskSide,
    PrimitiveMaskObjectKind,
    _resolve_pad_paste_mask_for_footprint_view,
    _resolve_pad_solder_mask_for_footprint_view,
    degenerate_profile_cutouts,
    outline_encloses_nothing,
    resolve_profile_contours,
    resolve_via_solder_mask_for_view,
    resolve_via_copper_span,
    resolve_via_land_for_layer,
    _rule_length_source_units,
    _NO_PASTE_EXPANSION_SOURCE_UNITS,
    _via_slot,
    _component_local_to_board_affine,
    _component_position_source_units,
    _component_rotation_degrees,
    _component_side,
)
import numpy as np
import shapely
from shapely.geometry import (
    LinearRing,
    Point,
    Polygon,
)
from shapely.geometry.base import BaseGeometry
from shapely.affinity import rotate
from shapely.ops import unary_union
from shapely.validation import make_valid
from shapely.prepared import PreparedGeometry, prep
from shapely.strtree import STRtree

from altium_monkey.fab.geometry.planar_offset import (
    HALF_TURN_TOLERANCE_NM,
    _flatten_ring,
    _positive_line_ring,
    PlanarInsetEmptyError,
    offset_region_chorded,
    offset_region_contoured,
)
from altium_monkey.fab.geometry.topology import (
    DegenerateGeometryError,
    _polygon_region,
    line_polygon_covers,
    line_polygon_is_valid,
    repair_text_region,
)
from altium_monkey.fab.view._text_glyph_union import (
    union_overlapping_glyph_regions,
)
from altium_monkey.fab.view.source_provenance import (
    Diagnostic,
    UnresolvedSource,
    _unresolved_diagnostic_id,
)
from altium_monkey.fab.view.units import (
    _round_ratio_ties_even,
    pcb_internal_to_nm,
    pcb_mils_to_nm,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.embedded_boards import _Composition
    from altium_monkey.fab.view.normalize import SourceIds
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab.view.drill_films import (
        DrillFilmKind,
        DrillSymbolAssignment,
        PcbDrillFilm,
        PcbDrillPair,
    )
    from altium_monkey.altium_pcb_extended_primitive_information import (
        AltiumPcbExtendedPrimitiveInformation,
    )
    from altium_monkey.altium_pcblib import AltiumPcbFootprint
    from .output_layers import ManufacturingLayerOccurrence

DrawnItemGeometry: TypeAlias = GeomArea2D | GeomSweptPath2D | GeomArc2D
# How a pad's CustomMaskShapes slot with no Region under the pad is
# drawn: the designer's shape (the default), or nothing, as
# Altium's outputs draw it.
MaskShapesWithoutRegion: TypeAlias = Literal["draw", "omit"]
# Whether a back-drilled via keeps its land and mask opening on the face
# the back drill starts from: kept (the default), or left out, as
# Altium's Gerber leaves them out.
BackdrillStartLands: TypeAlias = Literal["draw", "omit"]
# Whether a keepout Text off the Keep-Out layer is drawn: left out (the
# default), as a restriction is not manufactured, or drawn, as Altium's
# outputs draw it.
KeepoutTexts: TypeAlias = Literal["omit", "draw"]
# What becomes of a stroke whose centreline is one point (a zero-length
# line, a zero-radius arc) in the Gerber and SVG items: stated as the disk
# it covers (the default), or left out, as Altium's Gerber leaves it out.
DegenerateStrokes: TypeAlias = Literal["draw", "omit"]
DrawnHoleGeometry: TypeAlias = GeomDisk2D | GeomCapsule2D | GeomRectangle2D
_PrimitiveMaskPrimitive: TypeAlias = (
    AltiumPcbTrack
    | AltiumPcbArc
    | AltiumPcbFill
    | AltiumPcbRegion
    | AltiumPcbShapeBasedRegion
)
# The primitives a TYPE=Mask ExtendedPrimitiveInformation record can name,
# by its PRIMITIVEOBJECTID, with the stream its PRIMITIVEINDEX counts in.
_PRIMITIVE_MASK_KINDS: dict[str, PrimitiveMaskObjectKind] = {
    "track": "track",
    "arc": "arc",
    "fill": "fill",
    "region": "region",
}
_PRIMITIVE_MASK_STREAMS: dict[PrimitiveMaskObjectKind, str] = {
    "track": "tracks",
    "arc": "arcs",
    "fill": "fills",
    "region": "regions",
}
_PRIMITIVE_MASK_TYPES: dict[PrimitiveMaskObjectKind, tuple[type, ...]] = {
    "track": (AltiumPcbTrack,),
    "arc": (AltiumPcbArc,),
    "fill": (AltiumPcbFill,),
    "region": (AltiumPcbRegion, AltiumPcbShapeBasedRegion),
}
_PRIMITIVE_MASK_COLLECTIONS: dict[type, str] = {
    AltiumPcbTrack: "tracks",
    AltiumPcbArc: "arcs",
    AltiumPcbFill: "fills",
    AltiumPcbRegion: "regions",
    AltiumPcbShapeBasedRegion: "shapebased_regions",
}
_MaskDecision: TypeAlias = tuple[
    ResolvedSolderMaskInput,
    AltiumSolderMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]
_PasteDecision: TypeAlias = tuple[
    ResolvedPasteMaskInput,
    AltiumPasteMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]
DrawnItemKind = Literal[
    "named_region",
    "via_treatment_land",
    "pad_land",
    "via_land",
    "route",
    "fill",
    "region",
    "polygon_copper",
    "plane_region",
    "plane_clear",
    "thermal_relief",
    "text_stroke",
    "text_outline",
]
PcbPlaneOperationKind = Literal[
    "region",
    "antipad",
    "thermal_void",
    "thermal_core",
    "thermal_spoke",
]
PcbPlaneOperationPolarity = Literal["add", "subtract"]
PcbPlaneOperationGeometry: TypeAlias = GeomArea2D | GeomSweptPath2D
# One key for every draw of a plane layer (``_plane_key``).
_PlaneKey: TypeAlias = tuple[PcbContextLayer, PcbFabOutputStrings | None]
# Each source's layer scope (``_candidate_layer_scope``), by the collection
# where it matters and the source.
_LayerScopes: TypeAlias = dict[
    tuple[str, int],
    tuple["PcbLayerRef | None", Literal["all", "exact", "unresolved"]],
]
PcbFabDiagnosticSeverity = Literal["info", "warning", "error"]

_COPPER_SOURCE_COLLECTIONS = (
    "polygons",
    "pads",
    "vias",
    "tracks",
    "arcs",
    "fills",
    "texts",
    "regions",
    "shapebased_regions",
)
_UNCLASSIFIED_POLYGON_INDEX = 0xFFFF
_MULTI_LAYER_REF = PcbLayerRef.from_legacy(PcbLayer.MULTI_LAYER)
# Altium saves arc endpoints up to about 130 nm off their circle; one 200 nm
# ingress budget covers them and stays far below manufacturing tolerances.
_ARC_INGRESS_ERROR_NM = 200.0
_ARC_INGRESS_BUDGET_IU = _ARC_INGRESS_ERROR_NM / 2.54
# The characters a Text of nothing else draws nothing with.
_BLANK_TEXT = " \t\r\n"
_SPECIAL_STRING_TOKEN = re.compile(r"(?<![A-Za-z0-9_])\.[A-Za-z_][A-Za-z0-9_]*")
_STROKE_FONTS_BY_TYPE = {
    0: STROKE_FONT_DEFAULT,
    1: STROKE_FONT_DEFAULT,
    2: STROKE_FONT_SANS_SERIF,
    3: STROKE_FONT_SERIF,
}

_HoleVertices = TypeVar("_HoleVertices")


@dataclass(frozen=True)
class _CopperSourceCandidate:
    collection_name: str
    collection_ordinal: int
    product_ordinal: int
    layer_scope: Literal["all", "exact", "unresolved"]
    source: object
    linked_polygon_children: tuple[AltiumPcbShapeBasedRegion, ...] = ()
    linked_polygon_strokes: tuple[AltiumPcbTrack | AltiumPcbArc, ...] = ()
    custom_attachments: tuple[tuple[int, int | None], ...] = ()
    saved_custom_region_ids: frozenset[int] = frozenset()
    # The layer the source is on (``_candidate_layer_scope``), as the index
    # found it: None for a source of every layer or none.
    layer_ref: PcbLayerRef | None = None


@dataclass(frozen=True)
class _HoleSourceCandidate:
    source_kind: Literal["pad", "via"]
    collection_ordinal: int
    product_ordinal: int
    source: AltiumPcbPad | AltiumPcbVia


class _PlaneResolutionFailure(ValueError):
    code: str
    detail: str
    source: object | None = None


class _BoundedPlaneRules:
    clearance_rule: AltiumPlaneClearanceRule
    connect_rule: AltiumPlaneConnectRule
    clearance_source_units: int
    relief_expansion_source_units: int
    relief_air_gap_source_units: int
    relief_conductor_width_source_units: int
    relief_entries: int


class _BoundedPlaneRegion:
    ref: str
    source: AltiumPcbPolygon
    geometry: GeomPlanarRegion
    bounds_nm: tuple[int, int, int, int]
    net: object


@dataclass(eq=False)
class PcbFabQueryError(ValueError):
    """A view's refusal of a board changed since its draw was bound
    (``mutated_source_document``)."""

    code: str
    detail: str


@dataclass(frozen=True)
class LayerSelection:
    """The layer a draw method draws, and its draw key: the layer, the
    stack context it is read in (a substack or a board region's stack; none
    for the board's own), the output strings its Texts draw with
    (``PcbFabOutputStrings``, the special strings Altium resolves only at
    output) and, for a solder mask or paste layer on a board of several
    substacks (``PcbFabView._surface_films``), its film: 0 the main film
    (``.GTS``), ``n`` Altium's numbered film (``.GTS<n>``), None every film
    at once, as IPC-2581 writes the layer."""

    layer_ref: PcbLayerRef
    source_stackup_ref: str | None = None
    board_region_stack_ref: str | None = None
    output_strings: PcbFabOutputStrings | None = None
    film: int | None = 0


@dataclass(frozen=True)
class PcbFabDiagnostic:
    """One scoped query diagnostic that never invents missing PCB meaning.

    ``board_copy`` is the embedded board copy whose child board reported it
    (``e<record>[<row>,<column>]``), or None for the board's own."""

    code: str
    severity: PcbFabDiagnosticSeverity
    message: str
    layer_ref: PcbLayerRef | None = None
    source_object: object | None = field(default=None, repr=False, compare=False)
    board_copy: str | None = None

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise ValueError("diagnostic code must not be blank")
        if self.severity not in {"info", "warning", "error"}:
            raise ValueError(f"unknown diagnostic severity: {self.severity!r}")
        if not self.message.strip():
            raise ValueError("diagnostic message must not be blank")


class Drawn[T](NamedTuple):
    """What one draw method draws: its items in draw order and the
    diagnostics of what it left out or drew by a rule not yet confirmed.
    The draw stage keeps it and shares it uncopied; it is read-only."""

    items: tuple[T, ...] = ()
    diagnostics: tuple[PcbFabDiagnostic, ...] = ()


@dataclass(frozen=True)
class DrawnItem:
    """One analytic copper item retaining direct existing-model relationships.

    Its Geom values are the draw stage's, shared uncopied: read-only.
    """

    id: str
    kind: DrawnItemKind
    ordinal: int
    layer_ref: PcbLayerRef
    geometry: DrawnItemGeometry
    source_object: object = field(repr=False, compare=False)
    net: object | None = field(default=None, repr=False, compare=False)
    component: object | None = field(default=None, repr=False, compare=False)
    recipe: object | None = field(default=None, repr=False, compare=False)
    span: object | None = field(default=None, repr=False, compare=False)
    contributors: tuple[object, ...] = field(default=(), repr=False, compare=False)
    source_to_board: GeomAffine2D = field(default_factory=GeomAffine2D.identity)
    # The embedded board copy that brought the item to a panel
    # (``FabBoardCopy.id``, nested copies chained by ``/``); None for the
    # board's own items.
    board_copy: str | None = None
    # A plane clear's function: an antipad, or a thermal relief's gap; None
    # for any other item.
    function: ClearFunction | None = None

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("item id must not be blank")
        if self.ordinal < 0:
            raise ValueError("item ordinal must be nonnegative")

    def pad_presentation_kind(self) -> Literal["smd", "through_hole"] | None:
        """Classify a linked pad land for paint selection, not manufacturing."""
        if self.kind != "pad_land" or not isinstance(self.source_object, AltiumPcbPad):
            return None
        return "through_hole" if self.source_object.is_through_hole else "smd"

    def legend_presentation_kind(
        self,
    ) -> Literal["board_graphics", "component_graphics", "component_designator"]:
        """Classify artwork for paint selection, preserving component precedence."""
        if self.component is None:
            return "board_graphics"
        if (
            isinstance(self.source_object, AltiumPcbText)
            and self.source_object.is_designator
        ):
            return "component_designator"
        return "component_graphics"


@dataclass(frozen=True)
class PackagePad:
    """Package-linked documentation pad without copper or drill meaning."""

    id: str
    layer_ref: PcbLayerRef
    geometry: GeomDisk2D
    source_to_board: GeomAffine2D
    source_object: AltiumPcbPad = field(repr=False, compare=False)
    component: AltiumPcbComponent = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.id.strip() or self.layer_ref.family != PcbLayerFamily.MECHANICAL:
            raise ValueError("package pad needs mechanical layer identity")
        if self.source_object.hole_size > 0:
            raise ValueError("package-only pad cannot own a physical hole")


@dataclass(frozen=True)
class ComponentPin:
    """One source pad joined to an already resolved copper land.

    A pin without copper can be a proved drill-only pin, a direct solder-mask
    opening, or a named mechanical package pad. The latter carries no physical
    copper or drill meaning. A pin is ``undrawn`` when its pad draws nothing on
    the board (a rigid-flex part's pad outside its substack): it is placed from
    the pad's record, and ``owner`` names its component.
    """

    id: str
    number: str
    source_pad: AltiumPcbPad = field(repr=False, compare=False)
    copper_land: DrawnItem | None = field(repr=False, compare=False)
    local_to_component: GeomAffine2D
    hole: DrawnHole | None = field(default=None, repr=False, compare=False)
    mask_opening: MaskOpening | None = field(default=None, repr=False, compare=False)
    package_pad: PackagePad | None = field(default=None, repr=False, compare=False)
    undrawn: bool = False
    owner: AltiumPcbComponent | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        # A pin named with spaces keeps its name: Altium's IPC-2581 and ODB++
        # write it so (captured in 26.10.1.6).
        if not self.id.strip() or not self.number:
            raise ValueError("component pin requires an id and number")
        if self.undrawn:
            if (
                self.copper_land is not None
                or self.mask_opening is not None
                or self.package_pad is not None
                or self.owner is None
            ):
                raise ValueError(
                    "an undrawn pin draws no copper and names its component"
                )
            return
        if self.package_pad is not None:
            if (
                self.copper_land is not None
                or self.hole is not None
                or self.mask_opening is not None
            ):
                raise ValueError("package-only pin cannot own copper or a hole")
            if self.package_pad.source_object is not self.source_pad:
                raise ValueError("package-only pin must retain its source pad")
        elif self.copper_land is None:
            if (self.hole is None) == (self.mask_opening is None):
                raise ValueError(
                    "copper-free component pin needs one hole or mask opening"
                )
            if (
                self.mask_opening is not None
                and self.mask_opening.source_object is not self.source_pad
            ):
                raise ValueError("mask-only pin must retain its source pad")
        elif (
            self.copper_land.kind != "pad_land"
            or self.copper_land.source_object is not self.source_pad
            or self.mask_opening is not None
        ):
            raise ValueError("component pin land must retain the exact source pad")
        _validate_component_pin_hole(self)


def _validate_component_pin_hole(pin: ComponentPin) -> None:
    if _pad_has_physical_hole(pin.source_pad) != (pin.hole is not None):
        raise ValueError("component pin hole must match its source pad")
    if pin.hole is not None and pin.hole.source_object is not pin.source_pad:
        raise ValueError("component pin hole must retain exact source relationships")
    if (
        pin.hole is not None
        and pin.copper_land is not None
        and (
            pin.hole.component is not pin.copper_land.component
            or pin.hole.net is not pin.copper_land.net
        )
    ):
        raise ValueError("component pin hole must retain exact source relationships")


@dataclass(frozen=True)
class ComponentOccurrence:
    """Source component placement with package-local pin relationships."""

    id: str
    ordinal: int
    source_object: AltiumPcbComponent = field(repr=False, compare=False)
    designator: str
    footprint: str
    side: Literal["top", "bottom"]
    origin: Coordinate2D
    local_to_board: GeomAffine2D
    pins: tuple[ComponentPin, ...]
    height_nm: int = 0
    standoff_nm: int = 0
    placement_layer_ref: PcbLayerRef | None = None
    # The saved HEIGHT, 0 when none is saved: Altium's ODB++ height.
    saved_height_nm: int = 0
    pinless_outline: GeomPlanarRegion | None = field(
        default=None, repr=False, compare=False
    )
    package_outline: GeomPlanarRegion | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        # A blank designator or footprint is the part's identity as saved:
        # Altium lists such a part (captured in 26.10.1.6).
        if not self.id.strip() or self.ordinal < 0:
            raise ValueError("component occurrence requires an id and ordinal")
        # A pinless part whose outline evidence encloses no area has no
        # outline (component_outline_no_area). Its height is as saved, below
        # the board when negative (captured in 26.10.1.6).
        if self.pins and self.pinless_outline is not None:
            raise ValueError("a component with pins has no pinless outline")
        if self.pinless_outline is not None and self.pinless_outline.holes:
            raise ValueError("pinless component outline must be hole-free")
        if self.package_outline is not None and self.package_outline.holes:
            raise ValueError("component package outline must be hole-free")
        if self.side not in {"top", "bottom"}:
            raise ValueError("component occurrence needs an exact side")
        if self.placement_layer_ref is not None and self.placement_layer_ref in (
            PcbLayerRef.top(),
            PcbLayerRef.bottom(),
        ):
            raise ValueError(
                "component placement override needs a layer other than Top or Bottom"
            )
        _validate_component_pin_order(self.id, self.source_object, self.pins)


def _validate_component_pin_order(
    occurrence_id: str,
    source_object: AltiumPcbComponent,
    pins: tuple[ComponentPin, ...],
) -> None:
    if any(
        pin.id != f"{occurrence_id}.pin.{index}"
        or _component_pin_owner(pin) is not source_object
        for index, pin in enumerate(pins)
    ):
        raise ValueError("component pins need ordered ids and exact ownership")


def _component_pin_owner(pin: ComponentPin) -> object | None:
    if pin.undrawn:
        return pin.owner
    if pin.copper_land is not None:
        return pin.copper_land.component
    if pin.hole is not None:
        return pin.hole.component
    if pin.mask_opening is not None:
        return pin.mask_opening.component
    return pin.package_pad.component if pin.package_pad is not None else None


@dataclass(frozen=True)
class PcbComponentPlacement:
    """A component as its records place it, before its pins meet drawn
    copper: its side, placement and heights, and its pads in record order,
    each a pin. What Pick and Place reads; ``ComponentOccurrence``
    joins the same pins to their lands, holes and mask openings."""

    id: str
    ordinal: int
    source_object: AltiumPcbComponent = field(repr=False, compare=False)
    designator: str
    footprint: str
    side: Literal["top", "bottom"]
    origin: Coordinate2D
    local_to_board: GeomAffine2D
    pads: tuple[AltiumPcbPad, ...] = field(repr=False, compare=False)
    height_nm: int = 0
    standoff_nm: int = 0
    placement_layer_ref: PcbLayerRef | None = None
    saved_height_nm: int = 0


@dataclass(frozen=True)
class MaskOpening:
    """One positive solder-mask aperture with source and rule relationships."""

    id: str
    ordinal: int
    layer_ref: PcbLayerRef
    geometry: GeomArea2D | GeomSweptPath2D
    source_object: object = field(repr=False, compare=False)
    net: object | None = field(default=None, repr=False, compare=False)
    component: object | None = field(default=None, repr=False, compare=False)
    winning_rule: AltiumSolderMaskExpansionRule | None = field(
        default=None, repr=False, compare=False
    )
    source_to_board: GeomAffine2D = field(default_factory=GeomAffine2D.identity)
    # The embedded board copy that brought the item to a panel
    # (``FabBoardCopy.id``, nested copies chained by ``/``); None for the
    # board's own items.
    board_copy: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip() or self.ordinal < 0:
            raise ValueError(
                "mask opening requires a nonblank id and nonnegative ordinal"
            )


@dataclass(frozen=True)
class PasteOpening:
    """One positive paste aperture with source and rule relationships."""

    id: str
    ordinal: int
    layer_ref: PcbLayerRef
    geometry: GeomArea2D | GeomSweptPath2D
    source_object: object = field(repr=False, compare=False)
    net: object | None = field(default=None, repr=False, compare=False)
    component: object | None = field(default=None, repr=False, compare=False)
    winning_rule: AltiumPasteMaskExpansionRule | None = field(
        default=None, repr=False, compare=False
    )
    source_to_board: GeomAffine2D = field(default_factory=GeomAffine2D.identity)
    # The embedded board copy that brought the item to a panel
    # (``FabBoardCopy.id``, nested copies chained by ``/``); None for the
    # board's own items.
    board_copy: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip() or self.ordinal < 0:
            raise ValueError("paste opening requires a nonblank id and ordinal")


def _diagnostic_anchor(item: PcbFabDiagnostic) -> tuple[float, float] | None:
    """The point (mils) that places a diagnostic on a film: its pad's or
    via's centre; None (the main film) for any other."""

    source = item.source_object
    if isinstance(source, (AltiumPcbPad, AltiumPcbVia)):
        return source.x / 10_000, source.y / 10_000
    return None


@dataclass(frozen=True)
class PcbPlaneOperation:
    """One ordered analytic operation in a source-faithful plane recipe."""

    id: str
    ordinal: int
    kind: PcbPlaneOperationKind
    polarity: PcbPlaneOperationPolarity
    region_ref: str
    layer_ref: PcbLayerRef
    geometry: PcbPlaneOperationGeometry
    source_object: object = field(repr=False, compare=False)
    net: object | None = field(default=None, repr=False, compare=False)
    component: object | None = field(default=None, repr=False, compare=False)
    contributors: tuple[object, ...] = field(default=(), repr=False, compare=False)
    source_to_board: GeomAffine2D = field(default_factory=GeomAffine2D.identity)
    # The embedded board copy that brought the item to a panel
    # (``FabBoardCopy.id``, nested copies chained by ``/``); None for the
    # board's own items.
    board_copy: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.region_ref.strip():
            raise ValueError("plane operation ids must not be blank")
        if self.ordinal < 0:
            raise ValueError("plane operation ordinal must be nonnegative")


# A via's saved drill pair type (1 microvia, 2 backdrill); any other
# value is a regular pair's.
_VIA_DRILL_PAIR_KINDS: dict[int, FabDrillPairKind] = {1: "microvia", 2: "backdrill"}


@dataclass(frozen=True)
class DrawnHole:
    """One source hole and its board or library-preview layer applicability."""

    id: str
    ordinal: int
    geometry: DrawnHoleGeometry
    source_object: AltiumPcbPad | AltiumPcbVia = field(repr=False, compare=False)
    plated: bool
    span: tuple[PcbLayerRef, PcbLayerRef]
    layer_refs: tuple[PcbLayerRef, ...]
    net: object | None = field(default=None, repr=False, compare=False)
    component: object | None = field(default=None, repr=False, compare=False)
    source_to_board: GeomAffine2D = field(default_factory=GeomAffine2D.identity)
    # A back drill of its via (backdrills.py), drilled at its own size.
    backdrill: bool = False
    # The embedded board copy that brought the item to a panel
    # (``FabBoardCopy.id``, nested copies chained by ``/``); None for the
    # board's own items.
    board_copy: str | None = None

    @property
    def pair(self) -> FabDrillPairKind:
        """The type of the drill pair the hole is drilled in, with its span.

        Altium finds a via's drill pair by its span and the drill pair type
        the via saves (Vias6, the final block's first byte; the Vias6 record
        notes, "Backdrill"), so a via saving 0 on a
        span whose only pair is a microvia pair is drilled in a regular pair
        Altium makes for it. A back drill's pair is a
        back-drill pair, and a pad's hole is regular. A via record saved
        without the type reads as regular, as Altium's reader leaves it.
        """

        if self.backdrill:
            return "backdrill"
        if isinstance(self.source_object, AltiumPcbVia):
            saved = getattr(self.source_object, "drill_layer_pair_type", 0)
            return _VIA_DRILL_PAIR_KINDS.get(int(saved or 0), "regular")
        return "regular"

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("hole item id must not be blank")
        if self.ordinal < 0:
            raise ValueError("hole item ordinal must be nonnegative")
        if len(self.span) != 2 or not self.layer_refs:
            raise ValueError("hole item requires an exact span and physical layers")
        if self.span[0] not in self.layer_refs or self.span[1] not in self.layer_refs:
            raise ValueError("hole span endpoints must belong to its physical layers")


@dataclass(frozen=True)
class ProfileContour:
    """One analytic outer or cutout contour and its existing source object."""

    id: str
    ordinal: int
    operation: Literal["outer", "cutout"]
    geometry: GeomRing2D
    source_object: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("profile item id must not be blank")
        if self.ordinal < 0:
            raise ValueError("profile item ordinal must be nonnegative")
        if self.operation not in {"outer", "cutout"}:
            raise ValueError(f"unknown profile operation: {self.operation!r}")


@dataclass(frozen=True)
class PcbProfile:
    """The board's outline and cutouts as drawn, the outer first; no
    contour where the outline cannot be drawn, with its error."""

    items: tuple[ProfileContour, ...] = ()
    diagnostics: tuple[PcbFabDiagnostic, ...] = ()

    @property
    def outer(self) -> ProfileContour | None:
        return self.items[0] if self.items else None

    @property
    def cutouts(self) -> tuple[ProfileContour, ...]:
        return self.items[1:]


class PcbFabView:
    """Lazy manufacturing query session bound to one PcbDoc revision.

    ``omit_drilled_away_inner_lands`` leaves out the inner-layer land of a
    non-plated pad whose round hole is at least as wide as its round land,
    with an info diagnostic for each. Altium keeps those lands in its
    outputs, and so does the view by default; the drill removes that copper.

    Code 39 text draws through ISO/IEC 16388's full-ASCII table.
    ``_altium_code39_table`` is a private test hook, not a user option: it
    draws Altium's own table, where 'H' draws as "HH " and 'h' is dropped,
    for the harnesses that compare with Altium's outputs
    (``altium_barcode_encoders``).

    A pad's own paste or solder mask shape (``CustomMaskShapes``) removes its
    automatic opening on that layer, and a Region on that layer over the
    pad's land, whoever owns it, is the opening, as Altium draws it. With no
    such Region, Altium's outputs open nothing; by default
    (``mask_shapes_without_region="draw"``) the view draws a simple shape
    with a size (round, rectangle, rounded rectangle, octagon) at its size
    and offset, and gives a custom or zero-size shape the pad's own opening,
    with a warning naming the pad. ``"omit"`` opens nothing there, as
    Altium does.

    A back drill takes a via's land on the layers it drills but its stop
    layer. By default (``backdrill_start_lands="draw"``) the view keeps
    the via's own land on the face the back drill starts from, with the
    via's solder mask opening there: the board maker plates the hole
    through that land before drilling the stub out. Altium's Gerber draws
    neither (BugCrunch #20902); ``"omit"`` leaves both out, as Altium
    does.

    A keepout Text restricts routing and is not manufactured: by default
    (``keepout_texts="omit"``) the view leaves out a keepout Text on any
    layer but the Keep-Out layer, with a ``keepout_text_not_manufactured``
    info, as it leaves out keepout tracks, arcs, fills and regions.
    Altium's Gerber and IPC-2581 draw a keepout Text on its layer, copper
    included; ``"draw"`` draws it so.

    ``default_output_strings`` (``PcbFabOutputStrings``) are the special
    strings Altium resolves at output for a layer requested without its own
    output strings: a ``Fab``'s draw gives the output moment's
    ``.Print_Date`` and ``.Print_Time`` (``PcbFabOutputStrings.of_moment``),
    so a preview drawn from the view is dated as Altium dates an output.
    None draws such strings as written, with an info.

    A TrueType text, a barcode's caption included, draws the face Altium
    draws (``font_policy="altium"``, the default and the one rule): the
    board's embedded fonts registered as Altium registers them, Altium's
    font check with its Arial replacement, and the face Windows' font mapper
    chooses among the registered records and the installed faces, with its
    simulated bold and italic. An embedded copy that cannot be read, even
    healed, is refused. ``font_policy="embedded_first"`` is opt-in and not
    Altium's: the board's readable record of the text's style first, else
    the one Windows' font mapper picks among the family's readable records,
    a collection face copy healed, else Altium's rule
    (``choose_truetype_font``). ``_font_report()`` gives one entry per font
    and style the board's drawn Texts use, and ``_font_diagnostics()`` the
    board's font warnings and errors, each once with no layer (the PCB font
    spec's catalog); ``installed_fonts``, ``font_files`` and
    ``font_folders`` are the fonts Altium's rule counts as installed.
    """

    def __init__(
        self,
        pcbdoc: AltiumPcbDoc,
        *,
        project_parameters: Mapping[str, str] | None = None,
        project_path: Path | None = None,
        embedded_board_project_parameters: FabEmbeddedBoardProjectParameters = (
            "owning_project"
        ),
        forbidden_special_strings: Sequence[str] = (),
        omit_drilled_away_inner_lands: bool = False,
        mask_shapes_without_region: MaskShapesWithoutRegion = "draw",
        backdrill_start_lands: BackdrillStartLands = "draw",
        keepout_texts: KeepoutTexts = "omit",
        font_policy: FontPolicy = "altium",
        installed_fonts: InstalledFonts | None = None,
        font_files: Sequence[str | os.PathLike[str]] = (),
        font_folders: Sequence[str | os.PathLike[str]] = (),
        default_output_strings: PcbFabOutputStrings | None = None,
        _altium_code39_table: bool = False,
    ) -> None:
        if not isinstance(pcbdoc, AltiumPcbDoc):
            raise TypeError("pcbdoc must be an AltiumPcbDoc")
        if default_output_strings is not None and not isinstance(
            default_output_strings, PcbFabOutputStrings
        ):
            raise TypeError("default_output_strings must be a PcbFabOutputStrings")
        self._default_output_strings = default_output_strings
        if mask_shapes_without_region not in ("draw", "omit"):
            raise ValueError("mask_shapes_without_region must be 'draw' or 'omit'")
        if backdrill_start_lands not in ("draw", "omit"):
            raise ValueError("backdrill_start_lands must be 'draw' or 'omit'")
        if keepout_texts not in ("omit", "draw"):
            raise ValueError("keepout_texts must be 'omit' or 'draw'")
        self._pcbdoc = pcbdoc
        self._mask_shapes_without_region: MaskShapesWithoutRegion = (
            mask_shapes_without_region
        )
        self._backdrill_start_lands: BackdrillStartLands = backdrill_start_lands
        self._keepout_texts: KeepoutTexts = keepout_texts
        self._font_policy: FontPolicy = _checked_font_policy(font_policy)
        # The caller's font files and folders count as installed fonts.
        self._installed_fonts: InstalledFonts = (
            (installed_fonts or InstalledFonts.this_machine())
            .with_font_files(font_files)
            .with_font_folders(font_folders)
        )
        # Code 39 text draws through the standard full-ASCII table; the
        # private hook asks for Altium's, to compare with its outputs.
        self._barcode_renderer = BarcodeRenderer(
            _altium_code39_table=_altium_code39_table,
            font_policy=self._font_policy,
            installed_fonts=self._installed_fonts,
        )
        self._omit_drilled_away_inner_lands = bool(omit_drilled_away_inner_lands)
        self._footprint: AltiumPcbFootprint | None = None
        self._footprint_sources: tuple[object, ...] = ()
        self._footprint_source_ids: frozenset[int] | None = None
        if embedded_board_project_parameters not in (
            "owning_project",
            "inherit_panel",
            "none",
        ):
            raise ValueError(
                "embedded_board_project_parameters must be "
                "'owning_project', 'inherit_panel', or 'none'"
            )
        self._project_path: Path | None = (
            Path(project_path) if project_path is not None else None
        )
        self._embedded_board_project_parameters: FabEmbeddedBoardProjectParameters = (
            embedded_board_project_parameters
        )
        self._project_parameters_raw: tuple[tuple[str, str], ...] = (
            tuple((str(k), str(v)) for k, v in project_parameters.items())
            if project_parameters
            else ()
        )
        self._forbidden_special_strings_ci: frozenset[str] = frozenset(
            cleaned
            for raw in forbidden_special_strings
            if (cleaned := str(raw).strip(" \t\r\n").lstrip(".").lower())
        )
        self._project_parameters_ci: dict[str, str] = _ProjectParametersWithForbidden(
            normalize_project_parameters(project_parameters),
            self._forbidden_special_strings_ci,
        )
        self._snapshot = _source_snapshot(pcbdoc)
        # A board read from bytes and unmodified when the view binds keeps its
        # revision bound to those bytes; its snapshot is read from them only
        # after the board is marked modified (``_bound_snapshot``).
        self._deferred_source: DeferredPcbDocSourceRevision | None = None
        self._custom_attachment_signature = (
            _custom_pad_attachment_signature(pcbdoc)
            if self._snapshot is not None
            else None
        )
        # The document modification token at the last successful revision check.
        # A load-time snapshot counts as checked only at the token it was taken
        # at, so a board edited before this view was built is verified once.
        self._checked_modification: object | None = (
            getattr(pcbdoc, "_source_revision_snapshot_token", None)
            if self._snapshot is not None
            else _modification_token(pcbdoc)
        )
        self._copper_sources_by_layer: (
            dict[PcbLayerRef | None, tuple[_CopperSourceCandidate, ...]] | None
        ) = None
        self._skip_polygon_indices: frozenset[int] = frozenset()
        # What each draw method has drawn, by the method and its draw key,
        # kept for the bound revision (``_memo``).
        self._drawn: dict[tuple[object, ...], object] = {}
        self._dimension_drawings: _DimensionDrawings | None = None
        self._layer_stack_table_drawings: _LayerStackTableDrawings | None = None
        self._direct_aperture_sources: (
            dict[PcbLayerRef | None, tuple[_DirectApertureCandidate, ...]] | None
        ) = None
        self._invalid_custom_pad_owners: frozenset[int | None] | None = None
        # The board's region items both source indexes read, found once
        # (``_regions_left_out``, ``_custom_pad_attachments``,
        # ``_regions_left_to_twins_of_board``).
        self._regions_left_out_value: frozenset[int] | None = None
        self._custom_pad_attachments_value: (
            dict[int, tuple[tuple[int, int | None], ...]] | None
        ) = None
        self._regions_left_to_twins_value: frozenset[int] | None = None
        self._region_twin_pairs_value: (
            list[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]] | None
        ) = None
        self._left_out_region_notes_value: (
            dict[PcbLayerRef, tuple[PcbFabDiagnostic, ...]] | None
        ) = None
        # Each source's layer scope, found once (``_candidate_layer_scope``).
        self._layer_scopes: _LayerScopes = {}
        # Its vias' copper spans in its own stack (``_ViaSpans``).
        self._via_spans: _ViaSpans | None = None
        self._solder_mask_decisions: dict[int, _MaskDecision] = {}
        self._pad_mask_decisions: dict[int, _MaskDecision] = {}
        self._surface_films_cache: dict[PcbLayerFace, tuple[PcbSurfaceFilm, ...]] = {}
        self._via_plane_cuts: dict[PcbLayerRef, dict[int, int]] = {}
        self._paste_decisions: dict[int, _PasteDecision] = {}
        # Each hole's plane rules by its pad or via (``id``), chosen once for
        # every plane it passes and the dimensions that measure its pad.
        self._plane_rule_choices: dict[int, _PlaneRuleChoice] = {}
        # Each hole's pieces no plane changes, kept for every plane film.
        self._plane_holes = _PlaneHoleCache()
        self._hole_sources: tuple[_HoleSourceCandidate, ...] | None = None
        self._hole_presentation_sources: dict[int, _HoleSourceCandidate] | None = None
        self._truetype_text_renderer: TrueTypeTextRenderer | None = None
        self._truetype_font_resolver: _EmbeddedFontResolver | None = None
        self._truetype_font_resolver_prepared = False
        self._embedded_font_resolver_cache: dict[str, _EmbeddedFontResolver | None] = {}
        self._font_tallies: dict[_TextFontKey, _FontTally] = {}
        self._font_report_value: PcbFontReport | None = None
        self._schematic_params: object | None = None
        self._child_schematic_params: dict[Path, object] = {}
        self._schematic_compile_count: int = 0
        # The layers, by token, whose Texts a draw on the board's own stack
        # has counted (``_text_layer_drawn``): the font report draws only the
        # others.
        self._text_layers_drawn: set[str] = set()
        self._mechanical_layer_refs: tuple[PcbLayerRef, ...] | None = None
        self._text_indices: dict[int, int] | None = None
        self._layer_names: dict[PcbLayerRef, str] | None = None
        # Its embedded board arrays' composition, read on first use
        # (``embedded_boards``). A draw stage of a panel's copies of a child
        # board composes none of the child's own arrays (one level, AOD-043).
        self._composes_embedded_boards = True
        self._embedded_composition: _Composition | None = None
        self._embedded_composition_read = False
        # The records its items name (``normalize.source_ids``) and the views
        # read from it (``queries.fab_view``), each built once.
        self._source_ids: SourceIds | None = None
        self._fab_views: list[FabView] = []

    def _texts_drawn_for(
        self, selector: LayerSelection, source: object
    ) -> LayerSelection:
        """The selector ``source`` is drawn with: a Text takes the layer's own
        output strings, else the view's ``default_output_strings`` (Rust's
        ``FabInputs::default_output_strings``); anything else the selector."""

        if (
            not isinstance(source, AltiumPcbText)
            or selector.output_strings is not None
            or self._default_output_strings is None
        ):
            return selector
        return replace(selector, output_strings=self._default_output_strings)

    @classmethod
    def _for_footprint_svg(
        cls,
        footprint: AltiumPcbFootprint,
        *,
        project_parameters: Mapping[str, str] | None = None,
    ) -> PcbFabView:
        """Bind a genuine library source group at its unchanged local origin."""
        from altium_monkey.altium_pcblib import AltiumPcbFootprint

        if not isinstance(footprint, AltiumPcbFootprint):
            raise TypeError("footprint must be an AltiumPcbFootprint")
        view = cls(
            footprint._to_transient_pcbdoc_for_svg(),
            project_parameters=project_parameters,
        )
        view._footprint = footprint
        view._footprint_sources = tuple(
            source for group in _footprint_source_groups(footprint) for source in group
        )
        view._footprint_source_ids = frozenset(map(id, view._footprint_sources))
        return view

    def _output_layers(
        self,
        *,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
        requested_layer_refs: tuple[PcbLayerRef, ...] = (),
    ) -> tuple[ManufacturingLayerOccurrence, ...]:
        """Return ordered physical output layers from the shared stack authority.

        Internal planes report their authored profile-film baseline. Consumers
        emitting positive geometry still request :meth:`_copper_layer`.
        """

        from .output_layers import (
            FIXED_SURFACE_LAYERS,
            walk_manufacturing_output_layers,
        )

        board = self._pcbdoc.board
        return walk_manufacturing_output_layers(
            self._layer_context(),
            source_stackup_ref=source_stackup_ref,
            board_region_stack_ref=board_region_stack_ref,
            requested_layer_refs=requested_layer_refs,
            # A fixed surface layer the stack does not list stands in when the
            # board saves it, under the board's name for it (its LAYER<n>NAME).
            surface_names={
                layer.value: name
                for layer in FIXED_SURFACE_LAYERS
                if (name := _saved_layer_name(board, layer.value))
            },
        )

    def _resolve_ordinary_region_pair(
        self,
        classic_index: int,
    ) -> tuple[int, DrawnItem | None, PcbFabDiagnostic | None] | None:
        """Return one analytic ordinary copper/soldermask Source object.

        The input and returned first item are physical classic and Shape row
        indices. A successful item is in board coordinates; its ordinal and
        source_object identify the Shape, and contributors are the exact two
        Source representations. This is canonical Source preservation, not
        physical mask/paste aperture precedence. Nonselected profiles return
        None; a selected unsupported proof/ingress returns a located diagnostic
        with no geometry. Malformed required Source raises PcbFabQueryError.
        """
        from .ordinary_region_pair import resolve_ordinary_region_pair

        return resolve_ordinary_region_pair(self, classic_index)

    def _memo[T](self, key: tuple[object, ...], draw: Callable[[], T]) -> T:
        """What ``draw`` draws, drawn on the first ask under ``key`` and kept
        for the bound revision: the same layer is read by its own key, the
        virtual keys and every output."""

        if key in self._drawn:
            return cast(T, self._drawn[key])
        found = self._drawn[key] = draw()
        return found

    @composes_embedded_boards
    def _copper_layer(
        self,
        layer_ref: PcbLayerRef,
        *,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
        output_strings: PcbFabOutputStrings | None = None,
    ) -> Drawn[DrawnItem]:
        """A copper layer's positive copper, a plane's as its film leaves it
        (``_plane_copper``), kept under the layer's draw key
        (``_strings_key``); a panel's adds its copies'."""

        selector = LayerSelection(
            layer_ref=layer_ref,
            source_stackup_ref=source_stackup_ref,
            board_region_stack_ref=board_region_stack_ref,
            output_strings=output_strings,
        )
        return self._memo(
            ("copper", self._strings_key(selector)),
            lambda: self._draw_copper(selector),
        )

    def _draw_copper(self, selector: LayerSelection) -> Drawn[DrawnItem]:
        layer, diagnostic = _select_copper_layer(self._layer_context(), selector)
        if layer is None:
            assert diagnostic is not None
            return Drawn((), (diagnostic,))
        if selector.layer_ref.family == PcbLayerFamily.INTERNAL_PLANE:
            return self._plane_copper(selector, layer)
        candidates = self._indexed_copper_sources(selector.layer_ref)
        undrawn_dims = self._undrawn_dimension_diagnostics(
            selector.layer_ref,
            include_unknown=False,
            include_multilayer=True,
        )
        if not candidates:
            return Drawn((), undrawn_dims)
        items, diagnostics = self._resolve_copper_candidates(
            candidates,
            selector=selector,
            layer=layer,
        )
        self._text_layer_drawn(selector)
        if self._footprint is None:
            diagnostics = (
                *diagnostics,
                *_dangling_link_warnings(items, self._pcbdoc, selector.layer_ref),
            )
        if undrawn_dims:
            diagnostics = (*diagnostics, *undrawn_dims)
        return Drawn(tuple(items), tuple(diagnostics))

    def _component_placements(self) -> Drawn[PcbComponentPlacement]:
        """Every component's placement from its records, no layer drawn
        (``_component_placement``)."""

        return self._memo(("placements",), lambda: _component_placements(self))

    def _component_occurrences(self) -> Drawn[ComponentOccurrence]:
        """Every component placed, its pins joined to the copper, holes and
        mask openings their pads draw."""

        return self._memo(("components",), lambda: _component_occurrences(self))

    def _drill_pairs(self) -> tuple[PcbDrillPair, ...]:
        """Return the drill pairs Altium numbers, in its order: each has a
        drill guide and a drill drawing film (``_drill_film``)."""

        from altium_monkey.fab.view.drill_films import drill_pairs

        return self._memo(("drill_pairs",), lambda: drill_pairs(self))

    def _drill_film(
        self,
        kind: DrillFilmKind,
        start_layer_ref: PcbLayerRef,
        end_layer_ref: PcbLayerRef,
        *,
        stroke_width_nm: float | None = None,
        symbol_size_nm: float | None = None,
        square_side_nm: float | None = None,
        assignments: Sequence[DrillSymbolAssignment] = (),
        pair: FabDrillPairKind | None = None,
        output_strings: PcbFabOutputStrings | None = None,
    ) -> PcbDrillFilm:
        """Return one drill pair's guide or drawing film: the marks over the
        holes and counterholes of its span and, with ``pair``, of that drill
        pair type (``PcbDrillPair.kind``), then what is placed on the drill
        guide or drill drawing layer, its output-time special strings drawn
        from ``output_strings`` (None draws them as written). An option left
        None takes Altium's default (``fab.view.drill_films.drill_film``)."""

        from altium_monkey.fab.view.drill_films import (
            DEFAULT_SQUARE_SIDE_NM,
            GUIDE_STROKE_NM,
            drill_film,
        )
        from altium_monkey.fab.view.drill_symbols import DEFAULT_SYMBOL_SIZE_NM

        return drill_film(
            self,
            kind,
            start_layer_ref,
            end_layer_ref,
            stroke_width_nm=(
                GUIDE_STROKE_NM if stroke_width_nm is None else stroke_width_nm
            ),
            symbol_size_nm=(
                DEFAULT_SYMBOL_SIZE_NM if symbol_size_nm is None else symbol_size_nm
            ),
            square_side_nm=(
                DEFAULT_SQUARE_SIDE_NM if square_side_nm is None else square_side_nm
            ),
            assignments=assignments,
            pair=pair,
            output_strings=output_strings,
        )

    def _physical_copper_layers(self) -> tuple[PcbLayerRef, ...]:
        """Return the board's copper layers top to bottom, each once.

        They are the copper rows of the board's physical stack, the branches
        of a rigid-flex board included (``physical_copper_stack``); on a
        stack with no copper row, the output copper layers in output order.
        A layer's place from 1 is Altium's ``Layer_Physical_Order``, its X2
        ``Copper,L<n>``, and the order Altium numbers inner signal and plane
        Gerbers (``.G<n>``, ``.GP<n>``) and names NC drill spans by.
        """

        from .output_layers import physical_copper_stack

        copper: list[PcbLayerRef] = list(physical_copper_stack(self._layer_context()))
        if not copper:
            for occurrence in self._output_layers():
                ref = occurrence.layer.ref
                if occurrence.material_role == "conductor" and ref not in copper:
                    copper.append(ref)
        return tuple(copper)

    def _mechanical_layers(self) -> tuple[PcbLayerRef, ...]:
        """Return the mechanical layers the board enables or places
        primitives on, and those a board it embeds enables.

        Layers are in number order. Altium's Gerber plots a mechanical
        layer its plot set selects when the board uses it, enabled or not
        (Altium's Gerber settings ask whether the board uses the layer),
        so a disabled layer's
        primitives are drawn too. A panel's Gerber draws the enabled
        mechanical layers of its embedded boards too, so they are included.
        ``output_layers(requested_layer_refs=...)`` gives each one's
        occurrence.
        """

        # Once per view: finding the used layers reads every primitive, and
        # the view is bound to one revision of the board.
        if self._mechanical_layer_refs is None:
            board = self._pcbdoc.board
            numbers = set(board.enabled_mechanical_layer_numbers if board else ())
            numbers |= _used_mechanical_numbers(self._pcbdoc, self._layer_scopes)
            numbers |= embedded_mechanical_numbers(self)
            self._mechanical_layer_refs = tuple(
                PcbLayerRef.mechanical(number) for number in sorted(numbers)
            )
        return self._mechanical_layer_refs

    @composes_embedded_boards
    def _legend_layer(
        self,
        layer_ref: PcbLayerRef,
        *,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
        output_strings: PcbFabOutputStrings | None = None,
        graphical_inversion: bool = False,
        respect_component_text_visibility: bool = True,
    ) -> Drawn[DrawnItem]:
        """An overlay layer's positive artwork, kept under the layer's draw
        key (``_strings_key``): a component's text hidden by NAMEON or
        COMMENTON left out unless ``respect_component_text_visibility`` is
        False; a panel's adds its copies'."""

        selector = self._strings_key(
            LayerSelection(
                layer_ref=layer_ref,
                source_stackup_ref=source_stackup_ref,
                board_region_stack_ref=board_region_stack_ref,
                output_strings=output_strings,
            )
        )
        return self._memo(
            (
                "legend",
                selector,
                graphical_inversion,
                respect_component_text_visibility,
            ),
            lambda: self._draw_legend(
                selector, graphical_inversion, respect_component_text_visibility
            ),
        )

    def _draw_legend(
        self,
        selector: LayerSelection,
        graphical_inversion: bool,
        respect_component_text_visibility: bool,
    ) -> Drawn[DrawnItem]:
        layer, diagnostic = _select_legend_layer(self._layer_context(), selector)
        if layer is None:
            assert diagnostic is not None
            return Drawn((), (diagnostic,))
        items, diagnostics = self._resolve_legend_candidates(
            selector,
            graphical_inversion=graphical_inversion,
            respect_component_text_visibility=respect_component_text_visibility,
        )
        self._text_layer_drawn(selector)
        return Drawn(
            tuple(sorted(items, key=lambda item: (item.ordinal, item.id))),
            tuple(diagnostics),
        )

    @composes_embedded_graphics
    def _artwork_layer(
        self,
        layer_ref: PcbLayerRef,
        *,
        output_strings: PcbFabOutputStrings | None = None,
        respect_component_text_visibility: bool = True,
    ) -> Drawn[DrawnItem]:
        """An overlay, mechanical, drill or Keep-Out layer's positive
        artwork; a panel's mechanical and Keep-Out layers add their copies'
        (overlays come through ``_legend_layer``, which adds them)."""

        if layer_ref.legacy_layer in {
            PcbLayer.TOP_OVERLAY,
            PcbLayer.BOTTOM_OVERLAY,
        }:
            return self._legend_layer(
                layer_ref,
                output_strings=output_strings,
                graphical_inversion=True,
                respect_component_text_visibility=respect_component_text_visibility,
            )
        selector = LayerSelection(layer_ref, output_strings=output_strings)
        _, diagnostic = _select_graphical_layer(self._layer_context(), selector)
        if diagnostic is not None and diagnostic.severity == "error":
            return Drawn((), (diagnostic,))
        items, diagnostics = self._resolve_mechanical_graphics(
            selector,
            respect_component_text_visibility=respect_component_text_visibility,
        )
        self._text_layer_drawn(selector)
        # A layer with no stack row and nothing on it has nothing to report.
        if diagnostic is not None and (
            items or diagnostic.code != UNREGISTERED_MECHANICAL
        ):
            diagnostics = (diagnostic, *diagnostics)
        return Drawn(
            tuple(sorted(items, key=lambda item: (item.ordinal, item.id))),
            diagnostics,
        )

    def _resolve_mechanical_graphics(
        self,
        selector: LayerSelection,
        *,
        respect_component_text_visibility: bool = True,
    ) -> tuple[tuple[DrawnItem, ...], tuple[PcbFabDiagnostic, ...]]:
        items: list[DrawnItem] = []
        diagnostics: list[PcbFabDiagnostic] = []
        for candidate in self._indexed_copper_sources(selector.layer_ref):
            # Through-layer pad/via membership does not imply mechanical artwork.
            if candidate.layer_scope == "all":
                continue
            renderer, resolver = self._truetype_services(candidate.source)
            resolved, diagnostic = _mechanical_graphical_items(
                candidate,
                self._texts_drawn_for(selector, candidate.source),
                self._pcbdoc,
                self._layer_context(),
                renderer,
                resolver,
                self._project_parameters_ci,
                footprint_sources=self._footprint_source_ids,
                respect_component_text_visibility=respect_component_text_visibility,
                barcode_renderer=self._barcode_renderer,
                keepout_texts=self._keepout_texts,
            )
            items.extend(resolved)
            diagnostics.extend(_notes(diagnostic))
            self._tally_font_use(candidate.source, selector.layer_ref, resolved)
        items.extend(_via_treatment_items(self._pcbdoc, selector.layer_ref))
        diagnostics.extend(self._undrawn_dimension_diagnostics(selector.layer_ref))
        diagnostics.extend(self._layer_stack_table_diagnostics(selector.layer_ref))
        return tuple(items), _once_per_pour(diagnostics)

    def _surface_films(self, layer_ref: PcbLayerRef) -> tuple[PcbSurfaceFilm, ...]:
        """The films of a solder mask or paste layer on a board of several
        substacks, the main one (0) first: one per signal layer the used
        substacks face that side with, its own and its embedded boards'
        (``embedded_film_faces``), numbered as Altium's Gerber
        numbers its files (``.GTS1``; ``_surface_films``). Empty for a face
        with one film and for any other layer."""

        face = surface_film_face(layer_ref)
        if face is None:
            return ()
        cached = self._surface_films_cache.get(face)
        if cached is None:
            cached = surface_films(
                self._pcbdoc.layers(), face, embedded_film_faces(self, face)
            )
            self._surface_films_cache[face] = cached
        return cached

    def _on_film[T](self, whole: Drawn[T], selector: LayerSelection) -> Drawn[T]:
        """``whole``, every film's openings, cut to the selector's film: each
        item by the substack at its anchor (``item_anchor``), each diagnostic
        by its pad or via, others on the main film.

        A Text is drawn on the main film alone: one whose anchor lies on a
        numbered film is drawn on no film, and opens none, as Altium's
        Gerber draws it on the mask and paste layers. Pads, vias, tracks,
        arcs, fills and regions are drawn on their numbered film as Altium
        draws them; any other object there is drawn as they are, with the
        warning ``film_object_unconfirmed``."""

        films = self._surface_films(selector.layer_ref)
        if not films and selector.film == 0:
            return whole
        context = self._pcbdoc.layers()

        def film_of(point: tuple[float, float] | None) -> int:
            return 0 if point is None else film_at(context, films, *point)

        def undrawn_text(drawn: object) -> bool:
            return isinstance(getattr(drawn, "source_object", None), AltiumPcbText)

        drawn_items = tuple(
            drawn
            for drawn in whole.items
            if film_of(item_anchor(drawn)) == selector.film
            and not (selector.film and undrawn_text(drawn))
        )
        diagnostics = tuple(
            item
            for item in whole.diagnostics
            if film_of(_diagnostic_anchor(item)) == selector.film
        )
        if selector.film == 0:
            undrawn = {
                id(source): source
                for drawn in whole.items
                if undrawn_text(drawn)
                and film_of(item_anchor(drawn)) != 0
                and (source := getattr(drawn, "source_object", None)) is not None
            }
            diagnostics += tuple(
                _film_text_not_drawn(text, selector.layer_ref)
                for text in undrawn.values()
            )
        else:
            unconfirmed = {
                id(source): source
                for drawn in drawn_items
                if (source := getattr(drawn, "source_object", None)) is not None
                and not isinstance(source, _FILM_CONFIRMED_SOURCES)
            }
            diagnostics += tuple(
                _film_object_unconfirmed(source, selector.layer_ref)
                for source in unconfirmed.values()
            )
        return Drawn(drawn_items, diagnostics)

    @composes_embedded_boards
    def _solder_mask_openings(
        self,
        layer_ref: PcbLayerRef,
        *,
        film: int | None = 0,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
        output_strings: PcbFabOutputStrings | None = None,
    ) -> Drawn[MaskOpening]:
        """A Top or Bottom Solder layer's openings: its main film, or its
        numbered ``film`` on a board of several substacks
        (``_surface_films``), None every film's; kept under the layer's draw
        key (``_strings_key``); a panel's adds its copies'."""

        selector = self._strings_key(
            LayerSelection(
                layer_ref=layer_ref,
                source_stackup_ref=source_stackup_ref,
                board_region_stack_ref=board_region_stack_ref,
                output_strings=output_strings,
                film=film,
            )
        )
        every = replace(selector, film=None)
        whole = self._memo(
            ("mask", every), lambda: self._whole_solder_mask_openings(every)
        )
        if film is None:
            return whole
        return self._memo(("mask", selector), lambda: self._on_film(whole, selector))

    def _via_plane_cut(self, via: AltiumPcbVia, layer_ref: PcbLayerRef) -> int:
        """A via's size on a plane layer (source units), as its plane film
        cuts it: its antipad's or its thermal relief's outer diameter; zero
        when it connects directly, as Altium's data model sizes it."""

        cuts = self._via_plane_cuts.get(layer_ref)
        if cuts is None:
            cuts = {}
            for operation in self._authored_plane_layer(layer_ref).items:
                if (
                    isinstance(operation.source_object, AltiumPcbVia)
                    and operation.kind in ("antipad", "thermal_void")
                    and isinstance(operation.geometry, GeomDisk2D)
                ):
                    cuts[id(operation.source_object)] = round(
                        2 * operation.geometry.radius * 50 / 127
                    )
            self._via_plane_cuts[layer_ref] = cuts
        return cuts.get(id(via), 0)

    def _whole_solder_mask_openings(
        self, selector: LayerSelection
    ) -> Drawn[MaskOpening]:
        """Every film's apertures on an exact Top/Bottom Solder layer."""

        layer_ref = selector.layer_ref
        layer, diagnostic = _select_solder_mask_layer(self._layer_context(), selector)
        if layer is None:
            assert diagnostic is not None
            return Drawn((), (diagnostic,))
        direct_items, direct_diagnostics = _direct_mask_openings(
            self._pcbdoc,
            selector,
            candidates=self._indexed_direct_aperture_sources(selector.layer_ref),
            invalid_custom_pad_owners=self._indexed_invalid_custom_pad_owners(),
            footprint_sources=self._footprint_source_ids,
        )
        primitive_items, primitive_diagnostics = _primitive_mask_openings(
            self._pcbdoc,
            self._footprint,
            selector,
            footprint_sources=self._footprint_source_ids,
        )
        text_items, text_diagnostics = self._mask_text_openings(selector)
        self._text_layer_drawn(selector)
        via_items, via_diagnostics = _via_mask_openings(
            self._pcbdoc,
            self._layer_context(),
            selector,
            self._solder_mask_decisions,
            footprint_sources=self._footprint_source_ids,
            plane_cut=self._via_plane_cut,
            backdrill_start_lands=self._backdrill_start_lands,
            span_of=self._via_span_of(),
        )
        pad_items, pad_diagnostics = _pad_mask_openings(
            self._pcbdoc,
            self._layer_context(),
            selector,
            self._pad_mask_decisions,
            mask_shapes=_mask_shape_layer(
                self._pcbdoc,
                PcbMaskShapeLayer.TOP_SOLDER
                if layer_ref.legacy_layer is PcbLayer.TOP_SOLDER
                else PcbMaskShapeLayer.BOTTOM_SOLDER,
                direct_items,
                self._mask_shapes_without_region,
            ),
            footprint_sources=self._footprint_source_ids,
        )
        items = tuple(
            sorted(
                (
                    *pad_items,
                    *via_items,
                    *direct_items,
                    *primitive_items,
                    *text_items,
                ),
                key=lambda item: (item.ordinal, item.id),
            )
        )
        # In draw order: the pads' before the vias'.
        diagnostics = (
            *pad_diagnostics,
            *via_diagnostics,
            *direct_diagnostics,
            *primitive_diagnostics,
            *text_diagnostics,
            *self._undrawn_dimension_diagnostics(
                selector.layer_ref, include_unknown=False
            ),
        )
        return Drawn(items, diagnostics)

    @composes_embedded_boards
    def _paste_openings(
        self,
        layer_ref: PcbLayerRef,
        *,
        film: int | None = 0,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
        output_strings: PcbFabOutputStrings | None = None,
    ) -> Drawn[PasteOpening]:
        """A Top or Bottom Paste layer's openings: its main film, or its
        numbered ``film`` on a board of several substacks
        (``_surface_films``), None every film's; kept under the layer's draw
        key (``_strings_key``); a panel's adds its copies'."""

        selector = self._strings_key(
            LayerSelection(
                layer_ref=layer_ref,
                source_stackup_ref=source_stackup_ref,
                board_region_stack_ref=board_region_stack_ref,
                output_strings=output_strings,
                film=film,
            )
        )
        every = replace(selector, film=None)
        whole = self._memo(("paste", every), lambda: self._whole_paste_openings(every))
        if film is None:
            return whole
        return self._memo(("paste", selector), lambda: self._on_film(whole, selector))

    def _whole_paste_openings(self, selector: LayerSelection) -> Drawn[PasteOpening]:
        """Every film's apertures on an exact Top/Bottom Paste layer."""

        layer_ref = selector.layer_ref
        layer, diagnostic = _select_paste_layer(self._layer_context(), selector)
        if layer is None:
            assert diagnostic is not None
            return Drawn((), (diagnostic,))
        custom_attachments = self._custom_pad_attachments()
        saved_custom_region_ids = frozenset(
            id(source)
            for source in (*self._pcbdoc.regions, *self._pcbdoc.shapebased_regions)
        )
        direct_items, direct_diagnostics = _direct_paste_openings(
            self._pcbdoc,
            selector,
            custom_attachments,
            candidates=self._indexed_direct_aperture_sources(selector.layer_ref),
            invalid_custom_pad_owners=self._indexed_invalid_custom_pad_owners(),
            footprint_sources=self._footprint_source_ids,
        )
        pad_items, pad_diagnostics = _paste_pad_openings(
            self._pcbdoc,
            self._layer_context(),
            selector,
            self._paste_decisions,
            custom_attachments,
            saved_custom_region_ids,
            mask_shapes=_mask_shape_layer(
                self._pcbdoc,
                PcbMaskShapeLayer.TOP_PASTE
                if layer_ref.legacy_layer is PcbLayer.TOP_PASTE
                else PcbMaskShapeLayer.BOTTOM_PASTE,
                direct_items,
                self._mask_shapes_without_region,
            ),
            footprint_sources=self._footprint_source_ids,
        )
        primitive_items, primitive_diagnostics = _primitive_paste_openings(
            self._pcbdoc,
            self._footprint,
            selector,
            footprint_sources=self._footprint_source_ids,
        )
        text_items, text_diagnostics = self._paste_text_openings(selector)
        self._text_layer_drawn(selector)
        items = tuple(
            sorted(
                (*pad_items, *direct_items, *primitive_items, *text_items),
                key=lambda item: (item.ordinal, item.id),
            )
        )
        diagnostics = (
            *pad_diagnostics,
            *direct_diagnostics,
            *primitive_diagnostics,
            *text_diagnostics,
            *self._undrawn_dimension_diagnostics(
                selector.layer_ref, include_unknown=False
            ),
        )
        return Drawn(items, diagnostics)

    @composes_embedded_boards
    def _authored_plane_layer(
        self,
        layer_ref: PcbLayerRef,
        *,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
    ) -> Drawn[PcbPlaneOperation]:
        """An internal plane's ordered recipe (``_plane_recipe``); a panel's
        adds its copies'."""

        selector = LayerSelection(
            layer_ref=layer_ref,
            source_stackup_ref=source_stackup_ref,
            board_region_stack_ref=board_region_stack_ref,
        )
        layer, diagnostic = _select_copper_layer(self._layer_context(), selector)
        if layer is None:
            assert diagnostic is not None
            return Drawn((), (diagnostic,))
        if layer_ref.family != PcbLayerFamily.INTERNAL_PLANE:
            return Drawn(
                (),
                (
                    PcbFabDiagnostic(
                        code="not_plane_layer",
                        severity="error",
                        message="A plane's recipe needs an internal plane layer.",
                        layer_ref=layer_ref,
                    ),
                ),
            )
        return self._plane_recipe(selector, layer)

    @composes_embedded_boards
    def _plane_film(
        self,
        layer_ref: PcbLayerRef,
        *,
        source_stackup_ref: str | None = None,
        board_region_stack_ref: str | None = None,
        output_strings: PcbFabOutputStrings | None = None,
    ) -> Drawn[DrawnItem]:
        """Return an internal plane's negative film as Altium writes it.

        Each copper area is a ``plane_region`` item: the board less the
        plane's pullback and its layer's own primitives, on the net of the
        split plane over it, with no hole cut. Each hole's flash follows as
        ``plane_clear`` items, drawn dark over the areas: an antipad (the
        hole grown by its PlaneClearance) or each gap of a thermal relief
        between its spokes, with its arcs. The positive copper, the areas less
        the flashes, is ``_copper_layer``'s, cut when it is first asked for. On
        a layer that is not an internal plane (a child board's layer a
        panel's plane draws) the film is the layer's copper.
        """

        selector = LayerSelection(
            layer_ref=layer_ref,
            source_stackup_ref=source_stackup_ref,
            board_region_stack_ref=board_region_stack_ref,
            output_strings=output_strings,
        )
        if layer_ref.family != PcbLayerFamily.INTERNAL_PLANE:
            return self._draw_copper(selector)
        layer, diagnostic = _select_copper_layer(self._layer_context(), selector)
        if layer is None:
            assert diagnostic is not None
            return Drawn((), (diagnostic,))
        return self._memo(
            ("plane_film", self._plane_key(selector, layer)),
            lambda: _plane_film(self._plane_recipe(selector, layer)),
        )

    def _plane_copper(
        self, selector: LayerSelection, layer: PcbContextLayer
    ) -> Drawn[DrawnItem]:
        """A plane's positive copper (``_positive_plane_copper``), cut the
        first time it is asked for and kept under the layer's one key, so the
        Gerber writer, IPC-2581 and the SVG pages share it."""

        def draw() -> Drawn[DrawnItem]:
            recipe = self._plane_recipe(selector, layer)
            if not recipe.items:
                return Drawn((), recipe.diagnostics)
            return _positive_plane_copper(recipe)

        return self._memo(("plane_copper", self._plane_key(selector, layer)), draw)

    def _strings_key(self, selector: LayerSelection) -> LayerSelection:
        """The key a layer's draw is kept under (``_memo``): the
        selector, its output strings only where a Text the layer draws holds
        them, the one thing on the layer they change (as ``_plane_key``).
        Copper, overlay, solder mask and paste draws are kept so: the Fab
        items' draw with a file's output strings and the NC drill's and
        other default reads of a layer without Text share one draw. The
        key names a stack context only where it selects other layers than
        no context does (``_context_key``)."""

        if selector.output_strings is None:
            return self._context_key(selector)
        candidates = self._indexed_copper_sources(selector.layer_ref)
        if any(isinstance(candidate.source, AltiumPcbText) for candidate in candidates):
            return self._context_key(selector)
        return self._context_key(replace(selector, output_strings=None))

    def _context_key(self, selector: LayerSelection) -> LayerSelection:
        """A selector's draw key without its stack context where the
        context selects the layers no context selects (a board of one
        substack, ``_qualified_candidate_layers``): a draw depends on
        its context only through the layers it selects, so a request that
        names the board's one substack and one that names none share one
        product."""

        if (
            selector.source_stackup_ref is None
            and selector.board_region_stack_ref is None
        ):
            return selector
        plain = replace(selector, source_stackup_ref=None, board_region_stack_ref=None)
        stack = self._layer_context()
        layers, problem = _candidate_layers(stack, selector)
        if problem is None and layers == _unqualified_candidate_layers(stack, plain):
            return plain
        return selector

    def _plane_key(self, selector: LayerSelection, layer: PcbContextLayer) -> _PlaneKey:
        """One key for every draw of a plane layer: its
        resolved layer, and the output strings only where the layer holds a
        Text, the one thing on a plane they change. The Gerber writer's
        default context and IPC-2581's explicit stack then share one entry."""

        self._indexed_copper_sources(selector.layer_ref)
        assert self._copper_sources_by_layer is not None
        texts = any(
            isinstance(candidate.source, AltiumPcbText)
            for candidate in self._copper_sources_by_layer.get(selector.layer_ref, ())
        )
        return (layer, selector.output_strings if texts else None)

    @composes_embedded_boards
    def _holes(self) -> Drawn[DrawnHole]:
        """Every pad and via hole with its exact span and source; a panel's
        adds its copies'."""

        return self._memo(("holes",), self._draw_holes)

    def _draw_holes(self) -> Drawn[DrawnHole]:
        candidates = self._indexed_hole_sources()
        if not candidates:
            return Drawn()
        items: list[DrawnHole] = []
        diagnostics: list[PcbFabDiagnostic] = []
        stack = self._layer_context()
        for candidate in candidates:
            item, diagnostic = _drawn_hole(
                candidate,
                self._pcbdoc,
                stack,
                footprint_sources=self._footprint_source_ids,
            )
            if item is not None:
                items.append(item)
            if diagnostic is not None:
                diagnostics.append(diagnostic)
        if self._footprint_source_ids is None:
            items.extend(_backdrill_holes(self._pcbdoc, len(candidates)))
            diagnostics.extend(_backdrill_pair_reach_warnings(self._pcbdoc))
        return Drawn(tuple(items), tuple(diagnostics))

    def _counterholes(self) -> Drawn[DrawnCounterhole]:
        """Return each pad's counterbores and countersinks, with their drill
        pairs (``altium_monkey.fab.view.counterholes``)."""

        return self._memo(("counterholes",), lambda: resolve_counterholes(self))

    def _hole_presentation_untented(
        self, item: DrawnHole, layer_ref: PcbLayerRef
    ) -> tuple[bool, tuple[PcbFabDiagnostic, ...]]:
        """Read selected mask evidence for a canonical current hole, without a film."""
        if layer_ref not in item.layer_refs:
            return False, ()
        sides: dict[PcbLayer | None, str] = {
            PcbLayer.TOP: "top",
            PcbLayer.BOTTOM: "bottom",
        }
        side = sides.get(layer_ref.legacy_layer)
        if side is None or not item.plated:
            return True, ()
        if self._hole_presentation_sources is None:
            self._hole_presentation_sources = {
                id(candidate.source): candidate
                for candidate in self._indexed_hole_sources()
            }
        candidate = self._hole_presentation_sources.get(id(item.source_object))
        if candidate is None or candidate.source is not item.source_object:
            raise ValueError("Hole presentation requires a canonical source hole")
        try:
            if isinstance(candidate.source, AltiumPcbPad):
                resolved, _, diagnostics = _cached_pad_mask_decision(
                    candidate.source,
                    self._pcbdoc,
                    candidate.collection_ordinal,
                    self._pad_mask_decisions,
                    footprint_sources=self._footprint_source_ids,
                )
            else:
                resolved, _, diagnostics = _cached_via_mask_decision(
                    candidate.source,
                    self._pcbdoc,
                    candidate.collection_ordinal,
                    self._solder_mask_decisions,
                )
        except PcbResolvedInputError as error:
            return True, (
                _source_diagnostic(
                    error.code,
                    layer_ref,
                    item.source_object,
                    error.detail,
                ),
            )
        selected = resolved.top if side == "top" else resolved.bottom
        return not selected.tented.selected_value, tuple(
            PcbFabDiagnostic(
                code=diagnostic.code,
                severity=diagnostic.severity,
                message=diagnostic.message,
                layer_ref=layer_ref,
                source_object=item.source_object,
            )
            for diagnostic in diagnostics
        )

    def _profile(self) -> PcbProfile:
        """The board outline and cutouts as analytic rings."""

        return self._memo(("profile",), self._draw_profile)

    def _draw_profile(self) -> PcbProfile:
        # A footprint's view has no board and keeps its missing profile.
        if self._footprint_source_ids is None and outline_encloses_nothing(
            self._pcbdoc
        ):
            return self._extent_profile()
        try:
            contours = resolve_profile_contours(self._pcbdoc)
            if not contours:
                raise PcbResolvedInputError(
                    "profile_missing",
                    "PcbDoc has no authoritative board outline.",
                )
            items = tuple(
                _profile_contour(contour, ordinal)
                for ordinal, contour in enumerate(contours)
            )
            unconfirmed = tuple(
                _profile_arc_unconfirmed(item.id)
                for item, contour in zip(items, contours, strict=True)
                if validate_resolved_profile_vertices(contour.vertices, item.id)
            )
            no_area = tuple(
                _profile_encloses_no_area(item.id)
                for item, contour in zip(items, contours, strict=True)
                if encloses_no_area(contour.vertices)
            )
        except (PcbResolvedInputError, PcbMaterializationError, ValueError) as exc:
            code = (
                exc.code
                if isinstance(exc, (PcbResolvedInputError, PcbMaterializationError))
                else "invalid_profile"
            )
            detail = (
                exc.detail
                if isinstance(exc, PcbResolvedInputError)
                else (
                    f"{exc.code}: {exc.affected_ref}"
                    if isinstance(exc, PcbMaterializationError)
                    else str(exc)
                )
            )
            return PcbProfile(
                diagnostics=(
                    PcbFabDiagnostic(
                        code=code,
                        severity="error",
                        message=detail,
                    ),
                ),
            )
        return PcbProfile(
            items=items,
            diagnostics=(
                *unconfirmed,
                *no_area,
                *(
                    _skipped_cutout_info(region)
                    for region in degenerate_profile_cutouts(self._pcbdoc)
                ),
            ),
        )

    def _extent_profile(self) -> PcbProfile:
        """The profile of a board that saves no closed outline, as Altium
        draws it: the rectangle of its primitives' extent
        (``_primitive_extent``), with the warning ``board_profile_from_extent``.
        Altium's films and IPC-2581 take that rectangle as the board; its
        planes take it with no pullback (``_authored_plane_product``)."""

        box = self._primitive_extent()
        if box is None:
            return PcbProfile(
                diagnostics=(
                    PcbFabDiagnostic(
                        code="profile_missing",
                        severity="error",
                        message="PcbDoc has no board outline and no primitive "
                        "to take its extent from.",
                    ),
                ),
            )
        x0, y0, x1, y1 = (int(round(value)) for value in box)
        corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        item = ProfileContour(
            id="profile.outer",
            ordinal=0,
            operation="outer",
            geometry=GeomRing2D(
                points=[GeomPoint2D(x, y) for x, y in corners],
                segs=[GeomPathSegmentLine() for _ in corners],
            ),
            source_object=self._pcbdoc.board,
        )
        return PcbProfile(
            items=(item,),
            diagnostics=(
                PcbFabDiagnostic(
                    code=_EXTENT_PROFILE,
                    severity="warning",
                    message="The board saves no closed outline; its profile is "
                    "the rectangle of its primitives' extent, as Altium draws it.",
                ),
            ),
        )

    def _primitive_extent(self) -> _ExtentBox | None:
        """The rectangle Altium takes for a board that saves no closed outline
        (nm), None when it has no primitive.

        With any primitive on the Keep-Out layer, the rectangle is theirs
        alone. Otherwise it holds every primitive on every layer: what the
        films draw (tracks, arcs, fills and regions, polygon copper but not
        an unpoured polygon's outline, pads and vias at their solder mask
        openings, and each shown Text by Altium's text rectangle
        (``_extent_boxes``); a hidden component Text not), the plane layers'
        own primitives but the saved plane outline (polygon 0xFFFE), the
        keepout tracks, arcs, fills, regions and Texts on a copper layer and
        the keepout tracks, arcs, fills and regions on a mechanical layer,
        which no film draws, by their own shape, and component bodies by
        their outline."""

        keepout = _extent_boxes(
            self._artwork_layer(PcbLayerRef.from_legacy(PcbLayer.KEEPOUT)).items
        )
        if keepout:
            return _box_union(keepout)
        boxes = _extent_boxes(self._extent_items())
        for ref in self._physical_copper_layers():
            boxes.extend(self._undrawn_copper_boxes(ref))
        boxes.extend(self._mechanical_keepout_boxes())
        boxes.extend(
            box
            for body in self._pcbdoc.component_bodies
            if (box := _body_outline_box(body)) is not None
        )
        return _box_union(boxes)

    def _extent_items(self) -> Iterator[DrawnItem | MaskOpening]:
        """The items of every film a board's extent takes: the signal copper
        layers, both solder masks, both overlays and the mechanical layers."""

        for ref in self._physical_copper_layers():
            if ref.family != PcbLayerFamily.INTERNAL_PLANE:
                yield from self._copper_layer(ref).items
        for legacy in (PcbLayer.TOP_SOLDER, PcbLayer.BOTTOM_SOLDER):
            yield from self._solder_mask_openings(
                PcbLayerRef.from_legacy(legacy), film=None
            ).items
        for legacy in (PcbLayer.TOP_OVERLAY, PcbLayer.BOTTOM_OVERLAY):
            yield from self._legend_layer(PcbLayerRef.from_legacy(legacy)).items
        for ref in self._mechanical_layers():
            yield from self._artwork_layer(ref).items

    def _mechanical_keepout_boxes(self) -> Iterator[_ExtentBox]:
        """The extents of the keepout tracks, arcs, fills and regions on a
        mechanical layer, by their own shape: no film draws them."""

        stack = self._layer_context()
        pcbdoc = self._pcbdoc
        for collection in (pcbdoc.tracks, pcbdoc.arcs, pcbdoc.fills, pcbdoc.regions):
            for source in collection:
                if not getattr(source, "is_keepout", False):
                    continue
                try:
                    layer_ref = source.layer_ref()
                    if layer_ref.family != PcbLayerFamily.MECHANICAL:
                        continue
                    shape = _primitive_area(source, layer_ref, stack)
                except (
                    DegenerateGeometryError,
                    _ClosedOpeningError,
                    PcbResolvedInputError,
                    ValueError,
                    ArithmeticError,
                ):
                    continue
                if shape is not None and not shape.is_empty:
                    yield shape.bounds

    def _undrawn_copper_boxes(self, layer_ref: PcbLayerRef) -> Iterator[_ExtentBox]:
        """The extents of a copper layer's primitives its positive copper
        items leave out: on a plane layer its own primitives, less the saved
        plane outline (polygon 0xFFFE); on any layer its keepouts, a keepout
        Text drawn as its layer draws Texts."""

        plane = layer_ref.family == PcbLayerFamily.INTERNAL_PLANE
        stack = self._layer_context()
        self._indexed_copper_sources(layer_ref)
        assert self._copper_sources_by_layer is not None
        for candidate in self._copper_sources_by_layer.get(layer_ref, ()):
            source = candidate.source
            if not (plane or getattr(source, "is_keepout", False)) or (
                getattr(source, "polygon_index", None) == _PLANE_OUTLINE_POLYGON_INDEX
            ):
                continue
            if isinstance(source, AltiumPcbText):
                yield from _extent_boxes(self._drawn_texts(candidate, layer_ref))
                continue
            try:
                shape = _primitive_area(source, layer_ref, stack)
            except (
                DegenerateGeometryError,
                _ClosedOpeningError,
                PcbResolvedInputError,
                ValueError,
                ArithmeticError,
            ):
                continue
            if shape is not None and not shape.is_empty:
                yield shape.bounds

    def _drawn_texts(
        self, candidate: _CopperSourceCandidate, layer_ref: PcbLayerRef
    ) -> tuple[DrawnItem, ...]:
        """A Text on a copper layer drawn as that layer draws Texts, keepout
        Texts included."""

        selector = LayerSelection(layer_ref)
        stack = self._layer_context()
        layer, _ = _select_copper_layer(stack, selector)
        if layer is None:
            return ()
        renderer, resolver = self._truetype_services(candidate.source)
        items, _ = _copper_items(
            candidate,
            selector=self._texts_drawn_for(selector, candidate.source),
            layer=layer,
            pcbdoc=self._pcbdoc,
            layer_stack=stack,
            truetype_renderer=renderer,
            truetype_font_resolver=resolver,
            project_parameters_ci=self._project_parameters_ci,
            footprint_sources=self._footprint_source_ids,
            barcode_renderer=self._barcode_renderer,
            keepout_texts="draw",
        )
        return items

    def _plane_recipe(
        self,
        selector: LayerSelection,
        layer: PcbContextLayer,
    ) -> Drawn[PcbPlaneOperation]:
        """A plane's ordered recipe (``_resolve_plane_recipe``), kept under
        the layer's one key (``_plane_key``)."""

        return self._memo(
            ("plane", self._plane_key(selector, layer)),
            lambda: self._draw_plane_recipe(selector, layer),
        )

    def _draw_plane_recipe(
        self,
        selector: LayerSelection,
        layer: PcbContextLayer,
    ) -> Drawn[PcbPlaneOperation]:
        profile = self._profile()
        board = _plane_board(profile)
        # A board without an outline: Altium's film is the extent's rectangle
        # less the layer's primitives, with no pullback and no split-plane
        # copper, so every hole gets an antipad.
        extent = board is not None and _is_extent_profile(profile)
        # Altium draws the pullback from the plane's own setting, not from the
        # saved plane outline primitives; those stand in only without a board.
        clears, keepout_text_clears, diagnostics = self._plane_layer_clears(
            selector, layer, outline_primitives=board is None
        )
        without = _regions_without(self._pcbdoc, selector.layer_ref)
        if board is not None and not extent:
            clears.extend(
                _pullback_clears(
                    self._pcbdoc,
                    profile,
                    layer,
                    diagnostics,
                    edges=_advanced_plane_edges(self._pcbdoc, board, without),
                )
            )
        clears.extend(without)
        rings = self._closed_arc_rings(selector, outline_primitives=board is None)
        recipe = _resolve_plane_recipe(
            self._pcbdoc,
            selector=selector,
            layer_stack=self._layer_context(),
            board=board,
            clears=[*clears, *keepout_text_clears],
            diagnostics=diagnostics,
            footprint_sources=self._footprint_source_ids,
            counterhole_reach=counterhole_reach_diameters(self),
            rule_choices=self._plane_rule_choices,
            hole_cache=self._plane_holes,
            span_of=self._via_span_of(),
            # The connection regions take each closed arc's whole ring and no
            # keepout Text.
            connection_clears=(
                [*clears, *rings] if rings or keepout_text_clears else None
            ),
            extent_board=extent,
        )
        # Two rule queries (PlaneClearance, PlaneConnect) for each hole whose
        # rules are chosen here, once for every plane it passes.
        return recipe

    def _plane_layer_clears(
        self,
        selector: LayerSelection,
        layer: PcbContextLayer,
        *,
        outline_primitives: bool,
    ) -> tuple[list[BaseGeometry], list[BaseGeometry], list[PcbFabDiagnostic]]:
        """The copper a plane film clears for the layer's own primitives, each
        drawn on Altium's negative film, and apart from them the clears of its
        keepout Texts, drawn when keepout Texts are (``keepout_texts``), which
        Altium's connection regions do not take. The saved plane outline
        primitives (polygon 0xFFFE) are left to the pullback unless
        ``outline_primitives``. A primitive that cannot be drawn costs only
        itself."""

        self._indexed_copper_sources(selector.layer_ref)
        assert self._copper_sources_by_layer is not None
        clears: list[BaseGeometry] = []
        keepout_text_clears: list[BaseGeometry] = []
        diagnostics: list[PcbFabDiagnostic] = []
        for candidate in self._copper_sources_by_layer.get(selector.layer_ref, ()):
            source = candidate.source
            if not outline_primitives and (
                getattr(source, "polygon_index", None) == _PLANE_OUTLINE_POLYGON_INDEX
            ):
                continue
            if isinstance(source, AltiumPcbText):
                drawn = self._plane_text_clears(candidate, selector, layer, diagnostics)
                (keepout_text_clears if source.is_keepout else clears).extend(drawn)
                continue
            try:
                shape = _plane_primitive_clear(
                    source, selector.layer_ref, self._layer_context()
                )
            except (DegenerateGeometryError, _ClosedOpeningError):
                # Altium's Gerber leaves out a primitive with no extent.
                continue
            except (PcbResolvedInputError, ValueError, ArithmeticError) as exc:
                diagnostics.append(
                    _source_diagnostic(
                        "plane_primitive_invalid", selector.layer_ref, source, str(exc)
                    )
                )
                continue
            if shape is not None:
                clears.append(shape)
        self._text_layer_drawn(selector)
        return clears, keepout_text_clears, diagnostics

    def _closed_arc_rings(
        self, selector: LayerSelection, *, outline_primitives: bool
    ) -> list[BaseGeometry]:
        """The whole rings the plane layer's closed arcs clear from its
        connection regions (``_closed_arc_ring``), for the arcs
        ``_plane_layer_clears`` draws."""

        self._indexed_copper_sources(selector.layer_ref)
        assert self._copper_sources_by_layer is not None
        rings: list[BaseGeometry] = []
        for candidate in self._copper_sources_by_layer.get(selector.layer_ref, ()):
            source = candidate.source
            if (
                not isinstance(source, AltiumPcbArc)
                or source.is_keepout
                or (
                    not outline_primitives
                    and source.polygon_index == _PLANE_OUTLINE_POLYGON_INDEX
                )
            ):
                continue
            ring = _closed_arc_ring(source)
            if ring is not None:
                rings.append(ring)
        return rings

    def _plane_text_clears(
        self,
        candidate: _CopperSourceCandidate,
        selector: LayerSelection,
        layer: PcbContextLayer,
        diagnostics: list[PcbFabDiagnostic],
    ) -> list[BaseGeometry]:
        """A text on a plane layer, drawn as the copper layers draw it."""

        items, found = self._resolve_copper_candidates(
            (candidate,), selector=selector, layer=layer
        )
        diagnostics.extend(found)
        return [
            _placed_area_shape(item.geometry, item.source_to_board)
            for item in items
            if not isinstance(item.geometry, GeomArc2D)
        ]

    def _assert_current_revision(self) -> None:
        """Refuse a board marked modified and changed since the draw was
        bound (``mutated_source_document``): the view's one check, made by
        every query of a ``FabView`` and by ``_resolve_ordinary_region_pair``.
        A footprint's draw reads the transient document made for it, which
        nothing marks modified: it answers what it drew."""

        if self._footprint is not None:
            return
        token = _modification_token(self._pcbdoc)
        if self._snapshot is None and self._deferred_source is None:
            self._bind_revision(token)
            return
        # Loading and presenting a board never changes it, so the full record
        # comparison runs only after the document is marked modified.
        if token is not None and token == self._checked_modification:
            return
        try:
            self._bound_snapshot().verify_all(self._pcbdoc)
        except ValueError as exc:
            raise PcbFabQueryError("mutated_source_document", str(exc)) from exc
        if self._custom_attachment_signature != _custom_pad_attachment_signature(
            self._pcbdoc
        ):
            raise PcbFabQueryError(
                "mutated_source_document",
                "Custom pad attachments changed after the view revision was bound.",
            )
        self._checked_modification = token

    def _bind_revision(self, token: object | None) -> None:
        """Bind the view to the board's revision on its first query: a board
        read from bytes and not marked modified since is bound to the bytes'
        SHA-256, its records' states read only when a check needs them
        (``bind_source_revision``); any other board's records are hashed now
        (``capture_pcbdoc_source_revision``)."""

        deferred = bind_source_revision(self._pcbdoc)
        if deferred is not None:
            self._deferred_source = deferred
        else:
            self._snapshot = capture_pcbdoc_source_revision(
                self._pcbdoc,
                source_bytes=b"",
                source_path=None,
            )
        self._custom_attachment_signature = _custom_pad_attachment_signature(
            self._pcbdoc
        )
        self._checked_modification = token

    def _bound_snapshot(self) -> PcbDocSourceRevisionSnapshot:
        """The snapshot the board is checked against: the bound one, else
        the deferred revision's, read from its bytes on first need."""

        if self._snapshot is None:
            if self._deferred_source is None:
                raise RuntimeError("manufacturing view revision has not been captured")
            self._snapshot = self._deferred_source.snapshot()
        return self._snapshot

    def _layer_context(self) -> PcbLayerContext:
        return self._pcbdoc.layers()

    def _indexed_copper_sources(
        self, layer_ref: PcbLayerRef
    ) -> tuple[_CopperSourceCandidate, ...]:
        if self._copper_sources_by_layer is None:
            tables = self._drawn_layer_stack_tables()
            self._copper_sources_by_layer = _index_copper_sources(
                self._pcbdoc,
                (
                    *(graphics for _, graphics in self._drawn_dimensions().drawn),
                    *(graphics for _, graphics in tables.drawn),
                ),
                tables.replaced_unions,
                left_out=self._regions_left_out(),
                left_to_twin=self._regions_left_to_twins_of_board(),
                custom_attachments=self._custom_pad_attachments(),
                scopes=self._layer_scopes,
                pairs=self._region_twin_pairs_of_board(),
            )
        multi_layer = self._copper_sources_by_layer.get(_MULTI_LAYER_REF, ())
        entries = (
            *self._copper_sources_by_layer.get(None, ()),
            *self._copper_sources_by_layer.get(layer_ref, ()),
            *(
                multi_layer
                if _takes_multi_layer_sources(layer_ref)
                else tuple(item for item in multi_layer if _drill_film_region(item))
                if layer_ref.legacy_layer in _DRILL_ARTWORK_LAYERS
                else ()
            ),
        )
        return tuple(sorted(entries, key=lambda item: item.product_ordinal))

    def _drawn_dimensions(self) -> _DimensionDrawings:
        """Each dimension's tracks, arcs and texts as Altium builds them."""

        if self._dimension_drawings is None:
            self._dimension_drawings = _draw_dimensions(
                self._pcbdoc, self._dimension_text_box, self._dimension_pad_size
            )
        return self._dimension_drawings

    def _drawn_layer_stack_tables(self) -> _LayerStackTableDrawings:
        """Each layer stack table's tracks and texts as Altium rebuilds them."""

        if self._layer_stack_table_drawings is None:
            self._layer_stack_table_drawings = _draw_layer_stack_tables(
                self._pcbdoc, self._dimension_text_box
            )
        return self._layer_stack_table_drawings

    def _layer_stack_table_owners(self) -> dict[int, int]:
        """The layer stack table each rebuilt table primitive belongs to:
        ``id()`` of the track or text to its table's index in
        ``document.smart_unions``."""

        self._assert_current_revision()
        return {
            id(primitive): index
            for index, graphics in self._drawn_layer_stack_tables().drawn
            for primitive in (*graphics.tracks, *graphics.texts)
        }

    def _layer_stack_table_diagnostics(
        self, layer_ref: PcbLayerRef
    ) -> tuple[PcbFabDiagnostic, ...]:
        return tuple(
            PcbFabDiagnostic(
                code=code,
                severity=severity,
                message=message,
                layer_ref=layer_ref,
                source_object=record,
            )
            for record, table_layer, code, severity, message in (
                self._drawn_layer_stack_tables().notes
            )
            if table_layer is None or table_layer == layer_ref
        )

    def _dimension_owners(self) -> dict[int, int]:
        """The dimension each drawn dimension primitive belongs to: ``id()`` of
        the track, arc or text to the dimension's index in
        ``document.dimensions``."""

        self._assert_current_revision()
        return dict(self._drawn_dimensions().owners)

    def _dimension_text_box(self, text: AltiumPcbText) -> TextBox:
        """
        A dimension text's rectangle relative to its location, unrotated, as
        Altium's text object reports it to the positioner.

        Stroke text: its stroke centrelines grown by the stroke width on every side
        (Altium places dimension texts by exactly that rectangle), each space measured
        as an "E": Altium's measure draws a space as "E"'s strokes into the box
        without inking them, then advances by "E"'s width. TrueType text: its
        outline's extent. Layer stack table cells are measured the same way (the
        Dimensions6 record notes, "Text rectangle and placement").
        """

        if text.font_type == 0:
            rendered = render_pcb_text(
                text,
                text_override=text.text_content.replace(" ", "E"),
                stroke_advance_adjustments=legend_stroke_advances(text),
            )
            if not isinstance(rendered, StrokeTextResult) or not rendered.lines:
                return 0, 0, 0, 0
            xs = [value for line in rendered.lines for value in (line[0], line[2])]
            ys = [value for line in rendered.lines for value in (line[1], line[3])]
            grow = int(text.stroke_width)
            return (
                _millimeters_to_internal(min(xs)) - grow,
                _millimeters_to_internal(min(ys)) - grow,
                _millimeters_to_internal(max(xs)) + grow,
                _millimeters_to_internal(max(ys)) + grow,
            )
        renderer, resolver = self._truetype_services(text)
        rendered = render_pcb_text(
            text,
            truetype_renderer=renderer,
            barcode_renderer=self._barcode_renderer,
            font_resolver=resolver,
            truetype_gdi_placement=_gdi_font_placement(text, renderer, resolver),
        )
        if not isinstance(rendered, TextPolygonResult):
            return 0, 0, 0, 0
        points = [
            point
            for character in rendered.characters
            for polygon in character
            for ring in (polygon.outline, *polygon.holes)
            for point in ring
        ]
        if not points:
            return 0, 0, 0, 0
        return (
            _millimeters_to_internal(min(point[0] for point in points)),
            _millimeters_to_internal(min(point[1] for point in points)),
            _millimeters_to_internal(max(point[0] for point in points)),
            _millimeters_to_internal(max(point[1] for point in points)),
        )

    def _pad_mask_expansion(self, index: int) -> int:
        """A pad's resolved top solder mask expansion, 0 where it does not
        resolve."""

        try:
            pad = self._pcbdoc.pads[index]
            decision, _, _ = _cached_pad_mask_decision(
                pad,
                self._pcbdoc,
                index,
                self._pad_mask_decisions,
                footprint_sources=self._footprint_source_ids,
            )
        except (IndexError, PcbResolvedInputError, ValueError):
            return 0
        return int(decision.top.expansion_source_units.selected_value)

    def _dimension_pad_size(self, index: int) -> int:
        """A pad's size as a dimension's extension line stops short of it
        (Altium's dimension margin halves it): the largest of its larger top
        size grown by its top solder mask expansion on both sides, its hole,
        and, on a board with internal planes, its hole grown by its
        PlaneClearance on both sides; source units. Altium's captures separate
        them: a 20 or 33 mil PlaneClearance rule moves the stop on 60 to 150
        mil holes, the cached plane relief and clearance and the PlaneConnect
        rule do not, and a board with no plane stops at its hole."""

        try:
            pad = self._pcbdoc.pads[index]
        except IndexError:
            return 0
        size = max(int(pad.top_width or 0), int(pad.top_height or 0))
        size += 2 * self._pad_mask_expansion(index)
        hole = int(pad.hole_size or 0)
        if hole <= 0 or not self._has_internal_planes():
            return max(size, hole)
        return max(size, hole + 2 * self._pad_plane_clearance(pad))

    def _has_internal_planes(self) -> bool:
        return _stack_has_internal_plane(self._layer_context())

    def _pad_plane_clearance(self, pad: AltiumPcbPad) -> int:
        """The PlaneClearance a pad takes, as its plane films resolve it."""

        selector = PcbLayerRef.from_legacy(PcbLayer.MULTI_LAYER)
        try:
            net, component, diagnostic = _source_relationships(
                pad,
                self._pcbdoc,
                selector,
                footprint_sources=self._footprint_source_ids,
            )
            if diagnostic is not None:
                return _DEFAULT_PLANE_CLEARANCE
            choice = _hole_plane_rule_choice(
                self._pcbdoc, pad, (net, component), self._plane_rule_choices
            )
            return _plane_rules(choice, pad, selector, []).clearance
        except (PcbResolvedInputError, ValueError):
            return _DEFAULT_PLANE_CLEARANCE

    def _undrawn_dimension_diagnostics(
        self,
        layer_ref: PcbLayerRef,
        *,
        include_unknown: bool = True,
        include_multilayer: bool = False,
    ) -> tuple[PcbFabDiagnostic, ...]:
        return tuple(
            _source_diagnostic("dimension_not_drawn", layer_ref, dimension, message)
            for dimension, dimension_layer, message in self._drawn_dimensions().undrawn
            if (dimension_layer is None and include_unknown)
            or dimension_layer == layer_ref
            or (
                include_multilayer
                and dimension_layer is not None
                and dimension_layer.legacy_layer is PcbLayer.MULTI_LAYER
            )
        )

    def _indexed_hole_sources(self) -> tuple[_HoleSourceCandidate, ...]:
        if self._hole_sources is None:
            self._hole_sources = _index_hole_sources(self._pcbdoc)
        return self._hole_sources

    def _regions_left_out(self) -> frozenset[int]:
        """The board's Regions Altium leaves out after a custom-pad body
        (``shape_regions_left_out_after_custom_pads``); a library footprint
        keeps every Region."""

        if self._footprint is not None:
            return frozenset()
        if self._regions_left_out_value is None:
            self._regions_left_out_value = shape_regions_left_out_after_custom_pads(
                self._pcbdoc
            )
        return self._regions_left_out_value

    def _left_out_region_notes_on(
        self, layer_ref: PcbLayerRef
    ) -> tuple[PcbFabDiagnostic, ...]:
        """The notes of the Regions Altium reads that the view leaves out
        after a custom-pad body (``_regions_left_out``) and would draw on
        ``layer_ref`` (``_left_out_region_notes``)."""

        self._assert_current_revision()
        if self._left_out_region_notes_value is None:
            self._left_out_region_notes_value = _left_out_region_notes(
                self._pcbdoc,
                self._regions_left_out(),
                self._layer_context(),
                self._layer_scopes,
            )
        return self._left_out_region_notes_value.get(layer_ref, ())

    def _custom_pad_attachments(
        self,
    ) -> dict[int, tuple[tuple[int, int | None], ...]]:
        """The board's custom pads' attached Regions (``_custom_pad_attached_sources``),
        found once per view; read, never changed."""

        if self._custom_pad_attachments_value is None:
            self._custom_pad_attachments_value = _custom_pad_attached_sources(
                self._pcbdoc
            )
        return self._custom_pad_attachments_value

    def _regions_left_to_twins_of_board(self) -> frozenset[int]:
        """The region records the view passes over for their twins
        (``_regions_left_to_twins``), found once per view for both source
        indexes."""

        if self._regions_left_to_twins_value is None:
            self._regions_left_to_twins_value = _regions_left_to_twins(
                self._pcbdoc,
                self._regions_left_out(),
                self._custom_pad_attachments(),
                scopes=self._layer_scopes,
                pairs=self._region_twin_pairs_of_board(),
            )
        return self._regions_left_to_twins_value

    def _region_twin_pairs_of_board(
        self,
    ) -> list[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]]:
        """The board's objects saved in both region sections
        (``_region_twin_pairs``), found once per view."""

        if self._region_twin_pairs_value is None:
            self._region_twin_pairs_value = _region_twin_pairs(
                self._pcbdoc, self._regions_left_out(), self._layer_scopes
            )
        return self._region_twin_pairs_value

    def _via_span_of(self) -> _ViaSpans:
        """The view's vias' copper spans in its own stack, each found once."""

        if self._via_spans is None:
            self._via_spans = _ViaSpans(self._layer_context())
        return self._via_spans

    def _indexed_direct_aperture_sources(
        self, layer_ref: PcbLayerRef
    ) -> tuple[_DirectApertureCandidate, ...]:
        if self._direct_aperture_sources is None:
            self._direct_aperture_sources = _index_direct_aperture_sources(
                self._pcbdoc,
                left_out=self._regions_left_out(),
                left_to_twin=self._regions_left_to_twins_of_board(),
                scopes=self._layer_scopes,
            )
        return _selected_direct_aperture_sources(
            self._direct_aperture_sources, layer_ref
        )

    def _indexed_invalid_custom_pad_owners(self) -> frozenset[int | None]:
        if self._invalid_custom_pad_owners is None:
            self._invalid_custom_pad_owners = _invalid_custom_pad_owners(self._pcbdoc)
        return self._invalid_custom_pad_owners

    def _resolve_legend_candidates(
        self,
        selector: LayerSelection,
        *,
        graphical_inversion: bool = False,
        respect_component_text_visibility: bool = True,
    ) -> tuple[tuple[DrawnItem, ...], tuple[PcbFabDiagnostic, ...]]:
        candidates = tuple(
            item
            for item in self._indexed_copper_sources(selector.layer_ref)
            if item.collection_name
            in {
                "tracks",
                "arcs",
                "fills",
                "texts",
                "regions",
                "shapebased_regions",
                "pads",
            }
            # A pad's Multi-Layer membership puts no land on an overlay.
            and not (item.collection_name == "pads" and item.layer_scope == "all")
        )
        items: list[DrawnItem] = []
        diagnostics: list[PcbFabDiagnostic] = []
        for candidate in candidates:
            renderer, resolver = self._truetype_services(candidate.source)
            resolved, error = _legend_items(
                candidate,
                self._texts_drawn_for(selector, candidate.source),
                self._pcbdoc,
                self._layer_context(),
                renderer,
                resolver,
                self._project_parameters_ci,
                graphical_inversion=graphical_inversion,
                footprint_sources=self._footprint_source_ids,
                respect_component_text_visibility=respect_component_text_visibility,
                barcode_renderer=self._barcode_renderer,
                keepout_texts=self._keepout_texts,
            )
            items.extend(resolved)
            diagnostics.extend(_notes(error))
            self._tally_font_use(candidate.source, selector.layer_ref, resolved)
        diagnostics.extend(self._undrawn_dimension_diagnostics(selector.layer_ref))
        diagnostics.extend(self._layer_stack_table_diagnostics(selector.layer_ref))
        return tuple(items), _once_per_pour(diagnostics)

    def _mask_text_openings(
        self, selector: LayerSelection
    ) -> tuple[tuple[MaskOpening, ...], tuple[PcbFabDiagnostic, ...]]:
        rendered, diagnostics = self._aperture_text_layer_items(selector)
        items = tuple(
            MaskOpening(
                id=f"mask_opening.{item.id}",
                ordinal=item.ordinal,
                layer_ref=selector.layer_ref,
                geometry=_aperture_text_geometry(item),
                source_object=item.source_object,
                net=item.net,
                component=item.component,
                source_to_board=item.source_to_board,
            )
            for item in rendered
        )
        return items, diagnostics

    def _paste_text_openings(
        self, selector: LayerSelection
    ) -> tuple[tuple[PasteOpening, ...], tuple[PcbFabDiagnostic, ...]]:
        rendered, diagnostics = self._aperture_text_layer_items(selector)
        items = tuple(
            PasteOpening(
                id=f"paste_opening.{item.id}",
                ordinal=item.ordinal,
                layer_ref=selector.layer_ref,
                geometry=_aperture_text_geometry(item),
                source_object=item.source_object,
                net=item.net,
                component=item.component,
                source_to_board=item.source_to_board,
            )
            for item in rendered
        )
        return items, diagnostics

    def _aperture_text_layer_items(
        self,
        selector: LayerSelection,
    ) -> tuple[tuple[DrawnItem, ...], tuple[PcbFabDiagnostic, ...]]:
        """Mask or paste text by the one text rule, each item ordered by its
        Text's record index, as the film's other openings are by theirs."""

        items: list[DrawnItem] = []
        diagnostics: list[PcbFabDiagnostic] = []
        candidates = tuple(
            item
            for item in self._indexed_copper_sources(selector.layer_ref)
            if item.collection_name == "texts"
        )
        for candidate in candidates:
            source = candidate.source
            assert isinstance(source, AltiumPcbText)
            renderer, resolver = self._truetype_services(source)
            resolved, diagnostic = _text_items(
                candidate,
                source,
                self._texts_drawn_for(selector, candidate.source),
                self._pcbdoc,
                self._layer_context(),
                renderer,
                resolver,
                self._project_parameters_ci,
                footprint_sources=self._footprint_source_ids,
                barcode_renderer=self._barcode_renderer,
                keepout_texts=self._keepout_texts,
            )
            diagnostics.extend(_notes(diagnostic))
            self._tally_font_use(source, selector.layer_ref, resolved)
            items.extend(
                replace(drawn, ordinal=candidate.collection_ordinal)
                for drawn in resolved
            )
        return tuple(items), tuple(diagnostics)

    def _resolve_copper_candidates(
        self,
        candidates: tuple[_CopperSourceCandidate, ...],
        *,
        selector: LayerSelection,
        layer: PcbContextLayer,
    ) -> tuple[tuple[DrawnItem, ...], tuple[PcbFabDiagnostic, ...]]:
        items: list[DrawnItem] = []
        diagnostics: list[PcbFabDiagnostic] = []
        layer_stack = self._layer_context()
        skip_polygons = self._skip_polygon_indices
        for candidate in candidates:
            if skip_polygons and candidate.collection_name in {
                "tracks",
                "arcs",
                "regions",
                "shapebased_regions",
            }:
                poly_idx = getattr(candidate.source, "polygon_index", None)
                if isinstance(poly_idx, int) and poly_idx in skip_polygons:
                    continue
            truetype_renderer, truetype_font_resolver = self._truetype_services(
                candidate.source
            )
            resolved_items, diagnostic = _copper_items(
                candidate,
                selector=self._texts_drawn_for(selector, candidate.source),
                layer=layer,
                pcbdoc=self._pcbdoc,
                layer_stack=layer_stack,
                truetype_renderer=truetype_renderer,
                truetype_font_resolver=truetype_font_resolver,
                project_parameters_ci=self._project_parameters_ci,
                footprint_sources=self._footprint_source_ids,
                omit_drilled_away_inner_lands=self._omit_drilled_away_inner_lands,
                backdrill_start_lands=self._backdrill_start_lands,
                barcode_renderer=self._barcode_renderer,
                keepout_texts=self._keepout_texts,
                span_of=self._via_span_of(),
            )
            resolved_items = _layer_scoped_ids(candidate, resolved_items, selector)
            items.extend(resolved_items)
            diagnostics.extend(_notes(diagnostic))
            self._tally_font_use(candidate.source, selector.layer_ref, resolved_items)
        return tuple(items), _once_per_pour(diagnostics)

    def _truetype_services(
        self,
        source: object,
    ) -> tuple[TrueTypeTextRenderer | None, _EmbeddedFontResolver | None]:
        # TrueType and barcode text draw from the board's fonts.
        if not isinstance(source, AltiumPcbText) or source.font_type == 0:
            return None, None
        return self._get_truetype_text_renderer(), self._get_truetype_font_resolver()

    def _get_truetype_text_renderer(self) -> TrueTypeTextRenderer:
        if self._truetype_text_renderer is None:
            self._truetype_text_renderer = TrueTypeTextRenderer(
                font_policy=self._font_policy, installed_fonts=self._installed_fonts
            )
        return self._truetype_text_renderer

    def _get_truetype_font_resolver(self) -> _EmbeddedFontResolver | None:
        if not self._truetype_font_resolver_prepared:
            self._truetype_font_resolver = _embedded_font_resolver_for_pcbdoc(
                self._pcbdoc,
                cache=self._embedded_font_resolver_cache,
                installed_fonts=self._installed_fonts,
            )
            self._truetype_font_resolver_prepared = True
        return self._truetype_font_resolver

    def _text_layer_drawn(self, selector: LayerSelection) -> None:
        """Note that a draw of ``selector``'s layer has resolved every Text on
        it, so ``_tally_font_use`` has counted them: on the board's own stack
        (no source stackup or region stack), whatever its output strings,
        which change a Text's characters but not its font."""

        if (
            selector.source_stackup_ref is None
            and selector.board_region_stack_ref is None
        ):
            self._text_layers_drawn.add(selector.layer_ref.token)

    def _tally_font_use(
        self, source: object, layer_ref: PcbLayerRef, drawn: Sequence[object]
    ) -> None:
        """Count a drawn TrueType Text or barcode caption toward its font's
        entry of the font report (``_font_report``): the Text once, and its
        layer's display name with the first Text, by record order, drawn on
        it. The report's order is the Texts' record order, whatever order
        the layers are drawn in (Rust ``FontUses::tally``)."""

        if not drawn or not isinstance(source, AltiumPcbText):
            return
        key = _text_font_key(source)
        if key is None:
            return
        index = self._text_index(source)
        tally = self._font_tallies.get(key)
        changed = tally is None
        if tally is None:
            tally = _FontTally(first=source, first_index=index)
            self._font_tallies[key] = tally
        elif index < tally.first_index:
            tally.first, tally.first_index = source, index
            changed = True
        if index not in tally.texts:
            tally.texts.add(index)
            changed = True
        name = self._layer_display_name(layer_ref)
        tally.drawn.setdefault(layer_ref.token, (name, {}))[1][index] = source
        first = tally.layers.get(name)
        if first is None or index < first:
            tally.layers[name] = index
            changed = True
        # A layer drawn again (another output's draw) counts nothing new, so
        # the report, resolved once per view, stands.
        if changed:
            self._font_report_value = None

    def _text_index(self, text: AltiumPcbText) -> int:
        """A Text's index among the board's Text records. A text the view
        builds, a dimension's or a layer stack table's, follows them, in the
        order the view builds them: dimension by dimension, then table by
        table, as ``_index_built_sources`` numbers them (Rust
        ``FontUses::next_built``)."""
        if self._text_indices is None:
            built = (
                item
                for drawings in (
                    self._drawn_dimensions().drawn,
                    self._drawn_layer_stack_tables().drawn,
                )
                for _, graphics in drawings
                for item in graphics.texts
            )
            self._text_indices = {
                id(item): index
                for index, item in enumerate((*self._pcbdoc.texts, *built))
            }
        return self._text_indices.get(id(text), len(self._text_indices))

    def _layer_display_name(self, layer_ref: PcbLayerRef) -> str:
        """A layer's display name, as the items name it: the Keep-Out Layer,
        else its first row's name in the board's stack, else a mechanical
        layer's number."""
        if layer_ref.legacy_layer == PcbLayer.KEEPOUT:
            return "Keep-Out Layer"
        if self._layer_names is None:
            self._layer_names = _layer_names(self._layer_context())
        name = self._layer_names.get(layer_ref)
        if name:
            return name
        if layer_ref.family == PcbLayerFamily.MECHANICAL:
            return f"Mechanical {layer_ref.number}"
        return layer_ref.token

    def _font_report(self) -> PcbFontReport:
        """The board's font report (Rust ``Drawing::fonts``): one entry per
        font and style its drawn TrueType Texts and barcode captions use, in
        the order of the first Text that uses each
        (``altium_monkey.fab.font_report.font_use``), judged by the view's
        installed fonts under its policy. Every layer that draws text and no
        draw has drawn yet is drawn for it once (``_resolve_text_layers``)."""

        if self._font_report_value is None:
            self._resolve_text_layers()
            board = self._font_board()
            self._font_tallies = dict(
                sorted(self._font_tallies.items(), key=lambda item: item[1].first_index)
            )
            entries = tuple(
                font_use(*key, tally.uses(self._pcbdoc), board, self._font_policy)
                for key, tally in self._font_tallies.items()
            )
            self._font_report_value = font_report(entries, self._installed_fonts)
        return self._font_report_value

    def _font_notes_on(self, tokens: Collection[str]) -> tuple[PcbFabDiagnostic, ...]:
        """The font notes of the Texts drawn so far on the layers ``tokens``
        name (the items of a layer selection, contract 2.17): each font and
        style those Texts use whose entry is a warning or an error, judged as
        the report judges it with those Texts' counts, at the first of them.
        No layer is drawn for it, and no whole-board note is made (Rust
        ``_font_notes_on``)."""

        selected = frozenset(tokens)
        used: list[tuple[int, _TextFontKey, dict[int, AltiumPcbText], list[str]]] = []
        for key, tally in self._font_tallies.items():
            texts: dict[int, AltiumPcbText] = {}
            firsts: dict[str, int] = {}
            for token, (name, drawn) in tally.drawn.items():
                if token in selected and drawn:
                    texts.update(drawn)
                    firsts[name] = min(firsts.get(name, min(drawn)), min(drawn))
            if texts:
                layers = sorted(firsts, key=lambda name: (firsts[name], name))
                used.append((min(texts), key, texts, layers))
        board = self._font_board()
        notes: list[PcbFabDiagnostic] = []
        for first, key, texts, layers in sorted(used, key=lambda row: row[0]):
            uses = PcbFontUses(
                len(texts), tuple(layers), _font_source(texts[first], self._pcbdoc)
            )
            entry = font_use(*key, uses, board, self._font_policy)
            if entry.severity != "info":
                notes.append(
                    PcbFabDiagnostic(
                        code=entry.code,
                        severity=entry.severity,
                        message=entry.message,
                        source_object=texts[first],
                    )
                )
        return tuple(notes)

    def _font_diagnostics(self) -> tuple[PcbFabDiagnostic, ...]:
        """The board's font diagnostics, each once, with no layer (the
        catalog of the PCB font spec): where Altium's load of the embedded
        fonts ends (``font_embedded_fonts_end``), at the first Text it leaves
        without its record (``_fonts_end_font``); each record of a used
        family whose copy cannot be read (``font_embedded_copy_unreadable``);
        each report entry that is a warning or an error, at its first Text;
        and each of the caller's font files and folders that is missing
        (``font_file_missing``). Info entries are in the report only."""

        report = self._font_report()
        board = self._font_board()
        diagnostics: list[PcbFabDiagnostic] = []
        end = self._pcbdoc.embedded_fonts_end
        changed = None if end is None else self._fonts_end_font(end, board)
        if end is not None and changed is not None:
            diagnostics.append(
                _font_diagnostic(fonts_end_diagnostic(end), self._font_tallies[changed])
            )
        used = {key[0].strip().lower() for key in self._font_tallies}
        for record in board.records:
            if record.path is None and record.family.strip().lower() in used:
                first = next(
                    tally
                    for key, tally in self._font_tallies.items()
                    if key[0].strip().lower() == record.family.strip().lower()
                )
                diagnostics.append(
                    _font_diagnostic(
                        copy_unreadable_diagnostic(record, report.entries), first
                    )
                )
        for entry, tally in zip(
            report.entries, self._font_tallies.values(), strict=True
        ):
            if entry.severity != "info":
                diagnostics.append(
                    PcbFabDiagnostic(
                        code=entry.code,
                        severity=entry.severity,
                        message=entry.message,
                        source_object=tally.first,
                    )
                )
        diagnostics.extend(_missing_font_inputs(self._installed_fonts))
        return tuple(diagnostics)

    def _font_board(self) -> EmbeddedFontResolver:
        """The board's embedded-font resolver, or one with no records over
        the view's installed fonts."""
        resolver = self._get_truetype_font_resolver()
        if isinstance(resolver, EmbeddedFontResolver):
            return resolver
        return EmbeddedFontResolver((), installed_fonts=self._installed_fonts)

    def _fonts_end_font(
        self, end: EmbeddedFontsEnd, board: EmbeddedFontResolver
    ) -> _TextFontKey | None:
        """The first used font and style, by the record order of its first
        Text, that the end of Altium's load leaves without its record (Rust
        ``TextFonts::fonts_end_font``): its family names an unread record
        (``EmbeddedFontsEnd.leaves_unread``) and no loaded record draws it.
        A font of that family an earlier, loaded record draws is not one."""
        for key in self._font_tallies:
            if (
                end.leaves_unread(key[0])
                and board.choose(*key, self._font_policy).kind != "record"
            ):
                return key
        return None

    def _resolve_text_layers(self) -> None:
        """Draw each layer that draws Texts and that no draw has counted yet
        (``_text_layer_drawn``), so the font report counts each drawn Text:
        each output layer's draw, the mechanical layers and the keep-out
        layer. A layer another draw has drawn, a draw with its output
        strings included, is not drawn again: its Texts are counted,
        as Rust's builder counts the Texts of its one draw."""
        drawn = self._text_layers_drawn
        for occurrence in self._output_layers():
            ref = occurrence.layer.ref
            if ref.token in drawn:
                continue
            role = occurrence.material_role
            if role == "conductor":
                if ref.family == PcbLayerFamily.INTERNAL_PLANE:
                    self._plane_film(ref)
                else:
                    self._copper_layer(ref)
            elif role == "solder_mask":
                self._solder_mask_openings(ref)
            elif role == "paste":
                self._paste_openings(ref)
            elif role == "silkscreen":
                self._legend_layer(ref)
        for ref in self._mechanical_layers():
            if ref.token not in drawn:
                self._artwork_layer(ref)
        keepout = PcbLayerRef.from_legacy(PcbLayer.KEEPOUT)
        if keepout.token not in drawn:
            self._artwork_layer(keepout)


@dataclass
class _FontTally:
    """The drawn Texts and barcode captions of one font and style
    (``PcbFabView._tally_font_use``): the first by record order, each Text
    once by its index, and their layers' display names."""

    first: AltiumPcbText
    first_index: int
    texts: set[int] = field(default_factory=set)
    # Each layer's display name, with the first Text drawn on it.
    layers: dict[str, int] = field(default_factory=dict)
    # Each layer's token: its display name and the Texts drawn on it, by
    # index, for a layer selection's notes (``_font_notes_on``).
    drawn: dict[str, tuple[str, dict[int, AltiumPcbText]]] = field(default_factory=dict)

    def uses(self, pcbdoc: AltiumPcbDoc) -> PcbFontUses:
        """The entry's counts: its layers in the order of their first Text,
        then by name."""
        layers = sorted(self.layers, key=lambda name: (self.layers[name], name))
        return PcbFontUses(
            len(self.texts), tuple(layers), _font_source(self.first, pcbdoc)
        )


def _font_source(text: AltiumPcbText, pcbdoc: AltiumPcbDoc) -> PcbFontSource:
    """A font's first Text as the report names it: its record, the
    designator of its component (empty for a free Text) and its location in
    board nanometres."""
    index = next((i for i, item in enumerate(pcbdoc.texts) if item is text), None)
    component = getattr(text, "component_index", None)
    designator = ""
    if isinstance(component, int) and 0 <= component < len(pcbdoc.components):
        designator = pcbdoc.components[component].designator or ""
    return PcbFontSource(
        None if index is None else ("text", index),
        designator,
        (float(pcb_internal_to_nm(text.x)), float(pcb_internal_to_nm(text.y))),
    )


def _font_diagnostic(
    diagnostic: PcbFontDiagnostic, tally: _FontTally
) -> PcbFabDiagnostic:
    """A catalog row as the view's diagnostic: no layer, at the font's first
    Text."""
    return PcbFabDiagnostic(
        code=diagnostic.code,
        severity=diagnostic.severity,
        message=diagnostic.message,
        source_object=tally.first,
    )


def _missing_font_inputs(installed: InstalledFonts) -> tuple[PcbFabDiagnostic, ...]:
    """``font_file_missing`` for each of the caller's font files and folders
    that does not exist (``font_file_missing_diagnostic``): no font is
    installed from it."""
    missing: list[tuple[PcbFontPathKind, str]] = [
        *(("file", path) for path in installed.font_files if not Path(path).is_file()),
        *(
            ("folder", path)
            for path in installed.font_folders
            if not Path(path).is_dir()
        ),
    ]
    diagnostics = (font_file_missing_diagnostic(kind, path) for kind, path in missing)
    return tuple(
        PcbFabDiagnostic(code=item.code, severity=item.severity, message=item.message)
        for item in diagnostics
    )


def _component_occurrences(view: PcbFabView) -> Drawn[ComponentOccurrence]:
    pcbdoc = view._pcbdoc
    # A bad pad or hole costs only its own component: a pad whose
    # owner is not on the board belongs to no component, and a component
    # whose pad hole is unresolved is left out with that hole's diagnostic.
    pads_by_component, ownership_diagnostics = _index_component_pads(pcbdoc)
    if not pcbdoc.components:
        return Drawn((), tuple(ownership_diagnostics))
    holes_by_source, hole_diagnostics = _component_pad_holes(view, pads_by_component)
    lands_by_side: dict[str, dict[int, DrawnItem]] = {}
    bodies_by_component, overlay_tracks_by_component = _package_outline_sources(pcbdoc)
    occurrences: list[ComponentOccurrence] = []
    # The holes' draw reports its own warnings; its errors cost components.
    hole_errors = [item for item in hole_diagnostics if item.severity == "error"]
    diagnostics: list[PcbFabDiagnostic] = [*ownership_diagnostics, *hole_errors]
    hole_failures = {
        id(item.source_object) for item in hole_errors if item.source_object is not None
    }
    # Values read with Altium's default: the component is placed by them.
    notes: list[PcbFabDiagnostic] = []
    for ordinal, component in enumerate(pcbdoc.components):
        pads = pads_by_component.get(ordinal, ())
        if any(id(pad) in hole_failures for pad in pads):
            continue
        try:
            occurrence = _one_component_occurrence(
                view,
                component,
                ordinal,
                pads,
                lands_by_side,
                holes_by_source,
                bodies_by_component.get(ordinal, ()),
                overlay_tracks_by_component.get(ordinal, ()),
                notes,
            )
            occurrences.append(occurrence)
        except (PcbResolvedInputError, ValueError) as exc:
            diagnostics.append(
                PcbFabDiagnostic(
                    code=getattr(exc, "code", "component_geometry_pending"),
                    severity="error",
                    message=str(exc),
                    source_object=component,
                )
            )
    return Drawn(tuple(occurrences), (*diagnostics, *notes))


def _component_placements(view: PcbFabView) -> Drawn[PcbComponentPlacement]:
    """Every component's placement read from its records: what
    ``_component_occurrences`` places before it joins pins to drawn copper,
    each component kept whatever its pads draw, as Altium's Pick and Place
    lists every part."""

    pcbdoc = view._pcbdoc
    pads_by_component, diagnostics = _index_component_pads(pcbdoc)
    bodies_by_component, _ = _package_outline_sources(pcbdoc)
    items: list[PcbComponentPlacement] = []
    for ordinal, component in enumerate(pcbdoc.components):
        try:
            items.append(
                _component_placement_record(
                    component,
                    ordinal,
                    tuple(pads_by_component.get(ordinal, ())),
                    bodies_by_component.get(ordinal, ()),
                    diagnostics,
                )
            )
        except (PcbResolvedInputError, ValueError) as exc:
            diagnostics.append(
                PcbFabDiagnostic(
                    code=getattr(exc, "code", "component_geometry_pending"),
                    severity="error",
                    message=str(exc),
                    source_object=component,
                )
            )
    return Drawn(tuple(items), tuple(diagnostics))


def _component_placement_record(
    component: AltiumPcbComponent,
    ordinal: int,
    pads: tuple[AltiumPcbPad, ...],
    package_bodies: Sequence[AltiumPcbComponentBody],
    notes: list[PcbFabDiagnostic],
) -> PcbComponentPlacement:
    """One component's placement from its record, pads and bodies; a value
    it reads with Altium's default adds its warning to ``notes``."""

    ref = f"component.{ordinal}"
    side, placement_layer_ref, side_unreadable = _component_placement(
        component, pads, ref
    )
    origin_x, x_unreadable = _component_position_source_units(component.x, ref, "X")
    origin_y, y_unreadable = _component_position_source_units(component.y, ref, "Y")
    rotation, unreadable = _component_rotation_degrees(component.rotation, ref)
    for reason in (side_unreadable, x_unreadable, y_unreadable, unreadable):
        if reason is not None:
            notes.append(
                PcbFabDiagnostic(
                    code="invalid_component_placement",
                    severity="warning",
                    message=reason,
                    source_object=component,
                )
            )
    resolved = _component_local_to_board_affine(origin_x, origin_y, rotation, side)
    height_nm, standoff_nm = _component_vertical_metadata(
        component, ref, package_bodies
    )
    return PcbComponentPlacement(
        id=ref,
        ordinal=ordinal,
        source_object=component,
        # A blank or space designator, and a blank footprint name, are the
        # part's identity as saved: Altium's Pick and Place, BOM, IPC-2581
        # and ODB++ list every such part (captured in 26.10.1.6).
        designator=component.designator,
        footprint=component.footprint,
        side=side,
        origin=Coordinate2D(resolved.tx_nm, resolved.ty_nm),
        local_to_board=GeomAffine2D(
            resolved.a_e15 / 1e15,
            resolved.b_e15 / 1e15,
            resolved.c_e15 / 1e15,
            resolved.d_e15 / 1e15,
            float(resolved.tx_nm),
            float(resolved.ty_nm),
        ),
        pads=pads,
        height_nm=height_nm,
        standoff_nm=standoff_nm,
        placement_layer_ref=placement_layer_ref,
        saved_height_nm=_component_record_height_nm(component, ref),
    )


def _index_component_pads(
    pcbdoc: AltiumPcbDoc,
) -> tuple[dict[int, list[AltiumPcbPad]], list[PcbFabDiagnostic]]:
    pads_by_component: dict[int, list[AltiumPcbPad]] = {}
    ownership_diagnostics: list[PcbFabDiagnostic] = []
    for pad in pcbdoc.pads:
        owner = pad.component_index
        if owner is None:
            continue
        if type(owner) is not int or not 0 <= owner < len(pcbdoc.components):
            ownership_diagnostics.append(
                PcbFabDiagnostic(
                    code="component_owner_invalid",
                    severity="error",
                    message=f"pad references component index {owner!r} outside this PcbDoc",
                    source_object=pad,
                )
            )
            continue
        pads_by_component.setdefault(owner, []).append(pad)
    return pads_by_component, ownership_diagnostics


def _component_pad_holes(
    view: PcbFabView, pads_by_component: dict[int, list[AltiumPcbPad]]
) -> tuple[dict[int, DrawnHole], tuple[PcbFabDiagnostic, ...]]:
    pad_ids = {
        id(pad)
        for pads in pads_by_component.values()
        for pad in pads
        if _pad_has_physical_hole(pad)
    }
    if not pad_ids:
        return {}, ()
    holes = view._holes()
    items = {
        id(hole.source_object): hole
        for hole in holes.items
        if id(hole.source_object) in pad_ids
    }
    diagnostics = tuple(
        item
        for item in holes.diagnostics
        if item.source_object is None or id(item.source_object) in pad_ids
    )
    return items, diagnostics


def _one_component_occurrence(
    view: PcbFabView,
    component: AltiumPcbComponent,
    ordinal: int,
    pads: Sequence[AltiumPcbPad],
    lands_by_side: dict[str, dict[int, DrawnItem]],
    holes_by_source: dict[int, DrawnHole],
    package_bodies: Sequence[AltiumPcbComponentBody],
    package_overlay_tracks: Sequence[AltiumPcbTrack],
    notes: list[PcbFabDiagnostic],
) -> ComponentOccurrence:
    """One component's occurrence; a value it reads with Altium's default
    adds its warning to ``notes``."""

    placed = _component_placement_record(
        component, ordinal, tuple(pads), package_bodies, notes
    )
    ref, designator, side, affine = (
        placed.id,
        placed.designator,
        placed.side,
        placed.local_to_board,
    )
    placement_layer_ref = placed.placement_layer_ref
    height_nm, standoff_nm = placed.height_nm, placed.standoff_nm
    saved_height_nm = placed.saved_height_nm
    if not pads:
        try:
            pinless_outline: GeomPlanarRegion | None = _pinless_component_outline(
                view._pcbdoc,
                ordinal,
                ref,
                _inverse_rigid_component_affine(affine, ref),
            )
        except DegenerateGeometryError as exc:
            # Altium lists the part; its IPC-2581 package outline is the box of
            # the evidence, a polygon of no area (captured in 26.10.1.6). The
            # part states no outline.
            pinless_outline = None
            notes.append(
                PcbFabDiagnostic(
                    code="component_outline_no_area",
                    severity="info",
                    message=str(exc),
                    source_object=component,
                )
            )
        return ComponentOccurrence(
            id=ref,
            ordinal=ordinal,
            source_object=component,
            designator=designator,
            footprint=component.footprint,
            side=side,
            origin=placed.origin,
            local_to_board=affine,
            pins=(),
            height_nm=height_nm,
            standoff_nm=standoff_nm,
            placement_layer_ref=placement_layer_ref,
            saved_height_nm=saved_height_nm,
            pinless_outline=pinless_outline,
        )
    required_sides = {side, *(_component_pad_land_side(pad, side) for pad in pads)}
    for land_side in sorted(required_sides):
        if land_side in lands_by_side:
            continue
        layer_ref = PcbLayerRef.top() if land_side == "top" else PcbLayerRef.bottom()
        # Lands of an incomplete layer still serve their pins; a pin whose
        # land is missing costs only its component.
        lands_by_side[land_side] = {
            id(land.source_object): land
            for land in view._copper_layer(layer_ref).items
            if land.kind == "pad_land"
        }
    pins = _component_pins(
        view,
        component,
        ref,
        pads,
        lands_by_side,
        side,
        holes_by_source,
        _inverse_rigid_component_affine(affine, ref),
    )
    return ComponentOccurrence(
        id=ref,
        ordinal=ordinal,
        source_object=component,
        designator=designator,
        footprint=component.footprint,
        side=side,
        origin=placed.origin,
        local_to_board=affine,
        pins=pins,
        height_nm=height_nm,
        standoff_nm=standoff_nm,
        placement_layer_ref=placement_layer_ref,
        saved_height_nm=saved_height_nm,
        package_outline=_source_package_outline(
            package_bodies,
            package_overlay_tracks,
            side,
            ref,
            _inverse_rigid_component_affine(affine, ref),
        ),
    )


def _component_vertical_metadata(
    component: AltiumPcbComponent,
    ref: str,
    bodies: Sequence[AltiumPcbComponentBody],
) -> tuple[int, int]:
    """A part's IPC-2581 height and standoff: its tallest 3D body's overall
    height and its lowest body's standoff, as Altium's IPC-2581 writes a
    modelled body's part, else its saved HEIGHT and no standoff. Altium's
    ODB++ writes the saved HEIGHT whatever the bodies
    (``_component_record_height_nm``; captured in 26.10.1.6)."""

    if bodies:
        height = max(body.overall_height for body in bodies)
        standoff = min(body.standoff_height for body in bodies)
        if height >= 0 and height >= standoff:
            # A standoff below the board is written as saved (captured in
            # 26.10.1.6).
            return pcb_internal_to_nm(height), pcb_internal_to_nm(standoff)
        # A body below the board, or with its standoff above its top: Altium
        # still lists the part, and it takes its saved HEIGHT (captured in
        # 26.10.1.6).
    return _component_record_height_nm(component, ref), 0


def _component_record_height_nm(component: AltiumPcbComponent, ref: str) -> int:
    source_height = str((component.raw_record or {}).get("HEIGHT", "0mil")).strip()
    if not source_height.lower().endswith("mil"):
        raise PcbResolvedInputError(
            "component_height_pending", f"{ref} has no proved mil height"
        )
    try:
        height_mils = Decimal(source_height[:-3].strip())
    except (InvalidOperation, ValueError) as exc:
        raise PcbResolvedInputError(
            "component_height_pending", f"{ref} has no proved decimal height"
        ) from exc
    if not height_mils.is_finite():
        raise PcbResolvedInputError(
            "component_height_pending", f"{ref} has no finite height"
        )
    # A negative HEIGHT is the part's height as saved: Altium's IPC-2581 and
    # ODB++ write it so (captured in 26.10.1.6).
    return pcb_mils_to_nm(height_mils)


def _component_placement(
    component: AltiumPcbComponent,
    pads: Sequence[AltiumPcbPad],
    ref: str,
) -> tuple[Literal["top", "bottom"], PcbLayerRef | None, str | None]:
    """A component's side and, when Altium placed it on a layer other than
    Top or Bottom Layer, that layer, and why its LAYER does not read. A
    component saved on a mechanical, inner signal or plane layer is placed
    on the top side, unmirrored, as Altium places it: its footprint's layers
    bind to themselves, so each primitive lies on its own saved layer."""

    try:
        layer_ref = PcbLayerRef.parse(str(component.layer).strip())
    except ValueError:
        layer_ref = None
    if layer_ref is not None and layer_ref not in (
        PcbLayerRef.top(),
        PcbLayerRef.bottom(),
    ):
        return "top", layer_ref, None
    side, unreadable = _component_side(component.layer, ref)
    return side, None, unreadable


def _component_pins(
    view: PcbFabView,
    component: AltiumPcbComponent,
    ref: str,
    pads: Sequence[AltiumPcbPad],
    lands_by_side: dict[str, dict[int, DrawnItem]],
    component_side: Literal["top", "bottom"],
    holes: dict[int, DrawnHole],
    inverse: GeomAffine2D,
) -> tuple[ComponentPin, ...]:
    if not pads:
        raise PcbResolvedInputError(
            "component_pins_pending", f"{ref} has no source pads"
        )
    pins: list[ComponentPin] = []
    for pad in pads:
        # Altium serializes an empty pad designator as pin 0; repeated zero
        # numbers remain distinct pins because source pad identity is retained.
        # A designator of spaces is the pin's name as saved: Altium's IPC-2581
        # and ODB++ write it so (captured in 26.10.1.6).
        name = pad.designator if pad.designator else "0"
        pins.append(
            _one_component_pin(
                view,
                component,
                ref,
                pad,
                name,
                len(pins),
                lands_by_side,
                component_side,
                holes,
                inverse,
            )
        )
    return tuple(pins)


def _one_component_pin(
    view: PcbFabView,
    component: AltiumPcbComponent,
    ref: str,
    pad: AltiumPcbPad,
    name: str,
    ordinal: int,
    lands_by_side: dict[str, dict[int, DrawnItem]],
    component_side: Literal["top", "bottom"],
    holes: dict[int, DrawnHole],
    inverse: GeomAffine2D,
) -> ComponentPin:
    land = _inner_layer_land(view, pad)
    if land is None:
        land_side = _component_pad_land_side(pad, component_side)
        land = lands_by_side[land_side].get(id(pad))
        if land is None:
            mask_pin = _mask_only_component_pin(
                view, component, ref, pad, name, ordinal, inverse
            )
            if mask_pin is not None:
                return mask_pin
            package_pin = _package_only_component_pin(
                component, ref, pad, name, ordinal, inverse
            )
            if package_pin is not None:
                return package_pin
            pin = _drill_only_component_pin(
                view, component, ref, pad, name, ordinal, holes, land_side, inverse
            )
            if pin is not None:
                return pin
            # The pad draws no copper on its part's side: a rigid-flex part's
            # pad outside its substack, a land a counterhole as wide removes,
            # or a pad sized zero on that side with a land only on the far
            # side. Altium still lists the part, so its pin stays, placed by
            # its pad, with its hole where it has one; the far side's land
            # stays that layer's (captured in 26.10.1.6). Whichever side's
            # lands the view read before, the pin is the same.
            return _undrawn_component_pin(
                component, ref, pad, name, ordinal, inverse, holes.get(id(pad))
            )
    if land is None or land.component is not component:
        raise PcbResolvedInputError(
            "component_land_pending", f"{ref} pin {name!r} has no exact copper land"
        )
    hole = holes.get(id(pad))
    if _pad_has_physical_hole(pad) and (hole is None or hole.source_object is not pad):
        raise PcbResolvedInputError(
            "component_hole_pending", f"{ref} pin {name!r} has no exact hole"
        )
    return ComponentPin(
        id=f"{ref}.pin.{ordinal}",
        number=name,
        source_pad=pad,
        copper_land=land,
        local_to_component=inverse.compose(land.source_to_board),
        hole=hole,
    )


def _mask_only_component_pin(
    view: PcbFabView,
    component: AltiumPcbComponent,
    ref: str,
    pad: AltiumPcbPad,
    name: str,
    ordinal: int,
    inverse: GeomAffine2D,
) -> ComponentPin | None:
    layer_ref, scope = _candidate_layer_scope("pads", pad)
    if scope != "exact" or layer_ref not in {
        PcbLayerRef.from_legacy(PcbLayer.TOP_SOLDER),
        PcbLayerRef.from_legacy(PcbLayer.BOTTOM_SOLDER),
    }:
        return None
    assert layer_ref is not None
    drawn = view._solder_mask_openings(layer_ref)
    if any(item.severity == "error" for item in drawn.diagnostics):
        return None
    openings = [opening for opening in drawn.items if opening.source_object is pad]
    if len(openings) != 1 or openings[0].component is not component:
        return None
    opening = openings[0]
    if not isinstance(opening.geometry, GeomRectangle2D):
        return None
    return ComponentPin(
        id=f"{ref}.pin.{ordinal}",
        number=name,
        source_pad=pad,
        copper_land=None,
        local_to_component=inverse.compose(opening.source_to_board),
        mask_opening=opening,
    )


def _undrawn_component_pin(
    component: AltiumPcbComponent,
    ref: str,
    pad: AltiumPcbPad,
    name: str,
    ordinal: int,
    inverse: GeomAffine2D,
    hole: DrawnHole | None,
) -> ComponentPin:
    """A pin whose pad draws no copper, placed from the pad's record; its
    hole, when the board drills one for the pad."""

    rotation = float(pad.rotation)
    affine = GeomAffine2D.translation(
        pcb_internal_to_nm(pad.x), pcb_internal_to_nm(pad.y)
    ).compose(
        GeomAffine2D.rot_deg(rotation % 360.0 if math.isfinite(rotation) else 0.0)
    )
    return ComponentPin(
        id=f"{ref}.pin.{ordinal}",
        number=name,
        source_pad=pad,
        copper_land=None,
        local_to_component=inverse.compose(affine),
        hole=hole if hole is not None and hole.source_object is pad else None,
        undrawn=True,
        owner=component,
    )


def _package_only_component_pin(
    component: AltiumPcbComponent,
    ref: str,
    pad: AltiumPcbPad,
    name: str,
    ordinal: int,
    inverse: GeomAffine2D,
) -> ComponentPin | None:
    layer_ref, scope = _candidate_layer_scope("pads", pad)
    if layer_ref is None or not _mechanical_package_pad_candidate(
        pad, layer_ref, scope
    ):
        return None
    if not _mechanical_package_pad_shape(pad):
        return None
    rotation = float(pad.rotation)
    if not math.isfinite(rotation):
        return None
    affine = GeomAffine2D.translation(
        pcb_internal_to_nm(pad.x), pcb_internal_to_nm(pad.y)
    ).compose(GeomAffine2D.rot_deg(rotation % 360.0))
    package_pad = PackagePad(
        id=f"{ref}.pin.{ordinal}.package_pad",
        layer_ref=layer_ref,
        geometry=GeomDisk2D(
            center=Coordinate2D(0, 0), radius=_diameter_radius_nm(pad.top_width)
        ),
        source_to_board=affine,
        source_object=pad,
        component=component,
    )
    return ComponentPin(
        id=f"{ref}.pin.{ordinal}",
        number=name,
        source_pad=pad,
        copper_land=None,
        local_to_component=inverse.compose(affine),
        package_pad=package_pad,
    )


def _mechanical_package_pad_candidate(
    pad: AltiumPcbPad, layer_ref: PcbLayerRef | None, scope: str
) -> bool:
    return (
        scope == "exact"
        and layer_ref is not None
        and layer_ref.family is PcbLayerFamily.MECHANICAL
        and pad.hole_size == 0
        and pad.pad_mode == 0
        and pad.custom_shape is None
        and pad.net_index is None
    )


def _mechanical_package_pad_shape(pad: AltiumPcbPad) -> bool:
    return (
        not pad.is_plated
        and pad.top_shape == 1
        and pad.top_width > 0
        and pad.top_width == pad.top_height
        and pad.bot_width == pad.top_width
        and pad.bot_height == pad.top_height
    )


def _drill_only_component_pin(
    view: PcbFabView,
    component: AltiumPcbComponent,
    ref: str,
    pad: AltiumPcbPad,
    name: str,
    ordinal: int,
    holes: dict[int, DrawnHole],
    land_side: Literal["top", "bottom"],
    inverse: GeomAffine2D,
) -> ComponentPin | None:
    """Pin for a copper-free drilled pad whose copper layers own no land.

    The copper draw deliberately skips zero-area nonplated lands, so a
    missing land is proved intentional by re-resolving the pad through the
    same shared land query; anything unproved returns None and keeps the
    existing fail-closed path.
    """

    hole = holes.get(id(pad))
    if hole is None or hole.source_object is not pad or hole.component is not component:
        return None
    recipe = _drill_only_pad_land(view, pad, land_side)
    if recipe is None:
        return None
    affine = GeomAffine2D.translation(
        pcb_internal_to_nm(recipe.center_x_source_units.selected_value),
        pcb_internal_to_nm(recipe.center_y_source_units.selected_value),
    ).compose(GeomAffine2D.rot_deg(recipe.rotation_degrees.selected_value % 360.0))
    return ComponentPin(
        id=f"{ref}.pin.{ordinal}",
        number=name,
        source_pad=pad,
        copper_land=None,
        local_to_component=inverse.compose(affine),
        hole=hole,
    )


def _drill_only_pad_land(
    view: PcbFabView,
    pad: AltiumPcbPad,
    land_side: Literal["top", "bottom"],
) -> ResolvedPadLandInput | None:
    # The proof below inspects only the component-side outer layer, so
    # Advanced pad-stack modes may own copper elsewhere. Slot holes are
    # admitted only when the flat land is covered by the saved slot.
    if pad.pad_mode != 0 or pad.hole_shape not in {0, 2}:
        return None
    layer_ref = PcbLayerRef.top() if land_side == "top" else PcbLayerRef.bottom()
    stack = view._layer_context()
    layer, _ = _select_copper_layer(stack, LayerSelection(layer_ref=layer_ref))
    if layer is None:
        return None
    try:
        land = resolve_pad_land_for_layer(pad, layer, stack)
    except PcbResolvedInputError:
        return None
    if land is None or not _is_zero_copper_drilled_pad(pad, land):
        return None
    return land


def _inner_layer_land(view: PcbFabView, pad: AltiumPcbPad) -> DrawnItem | None:
    """The copper land of a pad saved on an inner signal layer, as an
    inner-layer component's pads are (Altium saves a net tie so, on Mid-Layer
    2): the pad's land on its own layer. None for any other pad."""

    layer_ref, scope = _candidate_layer_scope("pads", pad)
    if (
        scope != "exact"
        or layer_ref is None
        or layer_ref.family is not PcbLayerFamily.SIGNAL
        or layer_ref in (PcbLayerRef.top(), PcbLayerRef.bottom())
    ):
        return None
    return next(
        (
            land
            for land in view._copper_layer(layer_ref).items
            if land.kind == "pad_land" and land.source_object is pad
        ),
        None,
    )


def _component_pad_land_side(
    pad: AltiumPcbPad, component_side: Literal["top", "bottom"]
) -> Literal["top", "bottom"]:
    layer_ref, scope = _candidate_layer_scope("pads", pad)
    if scope == "all":
        return component_side
    if scope == "exact" and layer_ref == PcbLayerRef.top():
        return "top"
    if scope == "exact" and layer_ref == PcbLayerRef.bottom():
        return "bottom"
    # A pad on a non-copper layer (mechanical, mask) lies on its component's
    # side; so does one on an inner signal layer, whose pin takes its own
    # layer's land (``_inner_layer_land``).
    if scope == "exact" and layer_ref is not None:
        return component_side
    raise PcbResolvedInputError(
        "component_land_pending", "component pad has no exact surface copper scope"
    )


# Altium's IPC-2581 package for a pinless component with no outline
# evidence: a 0.254 mm square about its origin.
_PINLESS_FALLBACK_SQUARE_NM = [
    (-127_000, -127_000),
    (127_000, -127_000),
    (127_000, 127_000),
    (-127_000, 127_000),
]


def _pinless_component_outline(
    pcbdoc: AltiumPcbDoc,
    ordinal: int,
    ref: str,
    board_to_local: GeomAffine2D,
) -> GeomPlanarRegion:
    """Prove a component-local package outline for a component without pads.

    The extent uses owned track endpoints (without stroke width), owned fill
    corners, and line-only 3D body outlines; owned text, arcs, vias, and
    regions are excluded by contract. A single body with no other evidence
    keeps its outline polygon, normalized to canonical positive winding; any
    other mix takes the axis-aligned bounding rectangle of the contributing
    points. With no evidence the package is Altium's fallback square.
    """
    points = _pinless_track_fill_points_nm(pcbdoc, ordinal, board_to_local)
    # Shapebased bodies are rendered duplicates of the analytic body records,
    # so only the analytic list contributes outline evidence.
    body_rings = [
        _body_outline_points_nm(board_to_local, body, ref)
        for body in pcbdoc.component_bodies
        if body.component_index == ordinal
    ]
    if not points and len(body_rings) == 1:
        return GeomPlanarRegion(
            outer=_pinless_outline_ring(body_rings[0], ref), holes=[]
        )
    for ring in body_rings:
        points.extend(ring)
    if not points:
        # With no owned outline evidence Altium's IPC-2581 writes a 0.254 mm
        # square package about the component origin.
        return GeomPlanarRegion(
            outer=_pinless_outline_ring(_PINLESS_FALLBACK_SQUARE_NM, ref),
            holes=[],
        )
    xs = sorted(x for x, _ in points)
    ys = sorted(y for _, y in points)
    corners = [
        (xs[0], ys[0]),
        (xs[-1], ys[0]),
        (xs[-1], ys[-1]),
        (xs[0], ys[-1]),
    ]
    return GeomPlanarRegion(outer=_pinless_outline_ring(corners, ref), holes=[])


def _package_outline_sources(
    pcbdoc: AltiumPcbDoc,
) -> tuple[
    dict[int, list[AltiumPcbComponentBody]],
    dict[int, list[AltiumPcbTrack]],
]:
    bodies: dict[int, list[AltiumPcbComponentBody]] = {}
    overlay_tracks: dict[int, list[AltiumPcbTrack]] = {}
    for body in pcbdoc.component_bodies:
        if body.component_index is not None:
            bodies.setdefault(body.component_index, []).append(body)
    for track in pcbdoc.tracks:
        if track.component_index is not None and track.layer in {
            PcbLayer.TOP_OVERLAY,
            PcbLayer.BOTTOM_OVERLAY,
        }:
            overlay_tracks.setdefault(track.component_index, []).append(track)
    return bodies, overlay_tracks


def _source_package_outline(
    bodies: Sequence[AltiumPcbComponentBody],
    overlay_tracks: Sequence[AltiumPcbTrack],
    side: Literal["top", "bottom"],
    ref: str,
    board_to_local: GeomAffine2D,
) -> GeomPlanarRegion | None:
    points = (
        _package_body_points(bodies, ref, board_to_local)
        if bodies
        else _package_overlay_points(overlay_tracks, side, board_to_local)
    )
    if not points:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    if min(xs) == max(xs) or min(ys) == max(ys):
        return None
    corners = [
        (min(xs), min(ys)),
        (max(xs), min(ys)),
        (max(xs), max(ys)),
        (min(xs), max(ys)),
    ]
    try:
        return GeomPlanarRegion(outer=_positive_line_ring(corners), holes=[])
    except ValueError:
        return None


def _package_body_points(
    bodies: Sequence[AltiumPcbComponentBody],
    ref: str,
    board_to_local: GeomAffine2D,
) -> list[tuple[int, int]]:
    points: list[tuple[int, int]] = []
    for body in bodies:
        if (
            len(body.outline) < 3
            or body.holes
            or any(vertex.is_round for vertex in body.outline)
        ):
            return []
        points.extend(_body_outline_points_nm(board_to_local, body, ref))
    return points


def _package_overlay_points(
    tracks: Sequence[AltiumPcbTrack],
    side: Literal["top", "bottom"],
    board_to_local: GeomAffine2D,
) -> list[tuple[int, int]]:
    overlay = PcbLayer.TOP_OVERLAY if side == "top" else PcbLayer.BOTTOM_OVERLAY
    points: list[tuple[int, int]] = []
    for track in tracks:
        if track.layer != overlay:
            continue
        # Altium's package boundary follows the saved centerline endpoints;
        # adding the drawing stroke width would enlarge the package.
        points.append(
            _component_local_point_nm(board_to_local, track.start_x, track.start_y)
        )
        points.append(
            _component_local_point_nm(board_to_local, track.end_x, track.end_y)
        )
    return points


def _pinless_outline_ring(points: list[tuple[int, int]], ref: str) -> GeomRing2D:
    try:
        return _positive_line_ring(points)
    except ValueError:
        raise DegenerateGeometryError(
            f"{ref} outline evidence encloses no area: the part states no outline"
        ) from None


def _pinless_track_fill_points_nm(
    pcbdoc: AltiumPcbDoc, ordinal: int, board_to_local: GeomAffine2D
) -> list[tuple[int, int]]:
    points: list[tuple[int, int]] = []
    for track in pcbdoc.tracks:
        if track.component_index != ordinal:
            continue
        points.append(
            _component_local_point_nm(board_to_local, track.start_x, track.start_y)
        )
        points.append(
            _component_local_point_nm(board_to_local, track.end_x, track.end_y)
        )
    for fill in pcbdoc.fills:
        if fill.component_index == ordinal:
            points.extend(_fill_corner_points_nm(board_to_local, fill))
    return points


def _component_local_point_nm(
    board_to_local: GeomAffine2D, x_source_units: int, y_source_units: int
) -> tuple[int, int]:
    point = board_to_local.apply_to_point(
        Coordinate2D(
            pcb_internal_to_nm(x_source_units), pcb_internal_to_nm(y_source_units)
        )
    )
    return point.x, point.y


def _fill_corner_points_nm(
    board_to_local: GeomAffine2D, fill: AltiumPcbFill
) -> list[tuple[int, int]]:
    geometry, source_to_board = _fill_geometry(fill)
    to_local = board_to_local.compose(source_to_board)
    half_width = geometry.width / 2
    half_height = geometry.height / 2
    corners: list[tuple[int, int]] = []
    for sign_x, sign_y in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
        x, y = affine_transform_xy(to_local, sign_x * half_width, sign_y * half_height)
        corners.append((round(x), round(y)))
    return corners


def _body_outline_points_nm(
    board_to_local: GeomAffine2D, body: AltiumPcbComponentBody, ref: str
) -> list[tuple[int, int]]:
    points: list[tuple[int, int]] = []
    for vertex in body.outline:
        if vertex.is_round:
            raise PcbResolvedInputError(
                "component_outline_pending",
                f"{ref} body outline needs line-only vertices",
            )
        x, y = _vertex_nm(vertex)
        local = board_to_local.apply_to_point(Coordinate2D(x, y))
        points.append((local.x, local.y))
    return points


def _inverse_rigid_component_affine(
    affine: GeomAffine2D, affected_ref: str
) -> GeomAffine2D:
    determinant = affine.a * affine.d - affine.b * affine.c
    if abs(abs(determinant) - 1.0) > 1e-9:
        raise PcbResolvedInputError(
            "component_transform_pending", f"{affected_ref} is not rigid"
        )
    return affine_inverse(affine)


def _footprint_source_groups(
    footprint: AltiumPcbFootprint,
) -> tuple[Sequence[object], ...]:
    return (
        footprint.pads,
        footprint.vias,
        footprint.tracks,
        footprint.arcs,
        footprint.texts,
        footprint.fills,
        footprint.regions,
        footprint.component_bodies,
    )


def _footprint_membership_diagnostic(
    source: object, source_ids: frozenset[int], layer_ref: PcbLayerRef | None
) -> PcbFabDiagnostic | None:
    if id(source) in source_ids:
        return None
    return _source_diagnostic(
        "footprint_source_context_pending",
        layer_ref,
        source,
        "Source is not a member of the bound library primitive group.",
    )


def _modification_token(pcbdoc: AltiumPcbDoc) -> object | None:
    return getattr(pcbdoc, "_modification_token", None)


def _source_snapshot(pcbdoc: AltiumPcbDoc) -> PcbDocSourceRevisionSnapshot | None:
    snapshot = getattr(pcbdoc, "_source_revision_snapshot", None)
    return snapshot if _is_source_snapshot(snapshot) else None


def _is_source_snapshot(value: object) -> bool:
    return all(
        hasattr(value, attribute)
        for attribute in ("document_revision_sha256", "verify_all")
    )


def _custom_pad_attachment_signature(pcbdoc: AltiumPcbDoc) -> str | None:
    custom_pads = [
        (index, pad.custom_shape)
        for index, pad in enumerate(pcbdoc.pads)
        if pad.custom_shape is not None
    ]
    if not custom_pads:
        return None
    region_ordinals = {id(source): index for index, source in enumerate(pcbdoc.regions)}
    shape_ordinals = {
        id(source): index for index, source in enumerate(pcbdoc.shapebased_regions)
    }
    rows: list[object] = []
    for pad_index, shape in custom_pads:
        if not isinstance(shape, AltiumPcbCustomPadShape):
            rows.append((pad_index, type(shape).__module__, type(shape).__qualname__))
            continue
        layer_rows: list[object] = []
        for key, layer_shape in sorted(shape.layer_shapes.items()):
            if not isinstance(layer_shape, AltiumPcbCustomPadLayerShape):
                layer_rows.append((key, type(layer_shape).__qualname__))
                continue
            layer_rows.append(
                (
                    key,
                    layer_shape.layer,
                    _custom_attachment_ordinal(layer_shape.region, region_ordinals),
                    _custom_attachment_ordinal(
                        layer_shape.shape_region, shape_ordinals
                    ),
                )
            )
        rows.append((pad_index, shape.anchor_pad_index, tuple(layer_rows)))
    # codec: hash input
    return hashlib.sha256(repr(tuple(rows)).encode("utf-8")).hexdigest()


def _custom_attachment_ordinal(
    source: object | None, ordinals: dict[int, int]
) -> int | None:
    if source is None:
        return None
    return ordinals.get(id(source), -1)


@dataclass(frozen=True)
class _DimensionDrawings:
    """The board's dimensions as Altium draws them."""

    # (dimension index, its tracks, arcs and texts)
    drawn: tuple[tuple[int, DimensionGraphics], ...]
    # id() of each drawn primitive to its dimension's index.
    owners: dict[int, int]
    # (dimension, its layer if known, why it is not drawn)
    undrawn: tuple[tuple[object, PcbLayerRef | None, str], ...]


def _draw_dimensions(
    pcbdoc: AltiumPcbDoc,
    measure: Callable[[AltiumPcbText], TextBox],
    pad_size: Callable[[int], int],
) -> _DimensionDrawings:
    drawn: list[tuple[int, DimensionGraphics]] = []
    owners: dict[int, int] = {}
    undrawn: list[tuple[object, PcbLayerRef | None, str]] = []
    for index, dimension in enumerate(getattr(pcbdoc, "dimensions", None) or ()):
        try:
            graphics = dimension_graphics(dimension, pcbdoc, measure, pad_size)
        except DimensionDrawingError as exc:
            undrawn.append((dimension, _dimension_layer(dimension), str(exc)))
            continue
        if graphics is None:
            undrawn.append(
                (
                    dimension,
                    _dimension_layer(dimension),
                    f"A {dimension.kind_name} dimension is not drawn yet.",
                )
            )
            continue
        drawn.append((index, graphics))
        for primitive in (*graphics.tracks, *graphics.arcs, *graphics.texts):
            owners[id(primitive)] = index
    return _DimensionDrawings(tuple(drawn), owners, tuple(undrawn))


@dataclass(frozen=True)
class _LayerStackTableDrawings:
    """The board's layer stack tables as Altium rebuilds them."""

    # (SmartUnion record index, its tracks and texts)
    drawn: tuple[tuple[int, LayerStackTableGraphics], ...]
    # The union ids whose saved members the rebuilt tables replace.
    replaced_unions: frozenset[int]
    # (record, its layer if known, code, severity, message)
    notes: tuple[
        tuple[object, PcbLayerRef | None, str, PcbFabDiagnosticSeverity, str], ...
    ]


def _draw_layer_stack_tables(
    pcbdoc: AltiumPcbDoc,
    measure: Callable[[AltiumPcbText], TextBox],
) -> _LayerStackTableDrawings:
    """
    Altium rebuilds each layer stack table from the board's current stack and
    its outputs draw the rebuilt tracks and texts (the Unions record notes,
    "How Altium draws a layer stack table"). A table
    this rebuild cannot draw keeps its saved primitives, with an error.
    """

    records = [
        record
        for record in getattr(pcbdoc, "smart_unions", ())
        if is_layer_stack_table(record)
    ]
    if not records:
        return _LayerStackTableDrawings((), frozenset(), ())
    drawn: list[tuple[int, LayerStackTableGraphics]] = []
    replaced: set[int] = set()
    notes: list[
        tuple[object, PcbLayerRef | None, str, PcbFabDiagnosticSeverity, str]
    ] = []
    context = pcbdoc.layers()
    outline = getattr(getattr(pcbdoc, "board", None), "outline", None)
    bounds = board_outline_bounds(getattr(outline, "vertices", None) or ())
    for record in records:
        layer = _smart_union_layer(record)
        try:
            graphics = layer_stack_table_graphics(record, context, measure, bounds)
        except (LayerStackTableError, ValueError) as exc:
            notes.append(
                (
                    record,
                    layer,
                    "layer_stack_table_not_drawn",
                    "error",
                    f"Layer stack table {record.union_index} is drawn as saved: {exc}",
                )
            )
            continue
        drawn.append((record.record_index, graphics))
        replaced.add(record.union_index)
        notes.extend(
            (record, layer, code, "warning", message)
            for code, message in graphics.notes
        )
    return _LayerStackTableDrawings(tuple(drawn), frozenset(replaced), tuple(notes))


def _smart_union_layer(record: object) -> PcbLayerRef | None:
    properties = getattr(record, "properties", None) or {}
    try:
        return PcbLayerRef.parse(str(properties.get("LAYER", "")))
    except ValueError:
        return None


def _dimension_layer(dimension: object) -> PcbLayerRef | None:
    token = (
        getattr(dimension, "layer_v7_token", "")
        or getattr(dimension, "dimension_layer_v7_token", "")
        or getattr(dimension, "dimension_layer_token", "")
        or getattr(dimension, "layer_token", "")
    )
    try:
        return PcbLayerRef.parse(token)
    except ValueError:
        return None


def _index_copper_sources(
    pcbdoc: AltiumPcbDoc,
    built: tuple[DimensionGraphics | LayerStackTableGraphics, ...] = (),
    replaced_unions: frozenset[int] = frozenset(),
    *,
    left_out: frozenset[int] = frozenset(),
    left_to_twin: frozenset[int] | None = None,
    custom_attachments: Mapping[int, tuple[tuple[int, int | None], ...]] | None = None,
    scopes: _LayerScopes | None = None,
    pairs: Sequence[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]] | None = None,
) -> dict[PcbLayerRef | None, tuple[_CopperSourceCandidate, ...]]:
    """The board's copper sources by layer, in Altium's record order
    (``_copper_source_order``). ``left_to_twin``, ``custom_attachments``
    and ``pairs`` are the board's (``_regions_left_to_twins``,
    ``_custom_pad_attached_sources``, ``_region_twin_pairs``) when the
    caller has found them."""

    mutable: dict[PcbLayerRef | None, list[_CopperSourceCandidate]] = {}
    children_by_polygon = _shape_regions_by_polygon(pcbdoc.shapebased_regions)
    strokes_by_polygon = _strokes_by_polygon(pcbdoc.tracks, pcbdoc.arcs)
    if custom_attachments is None:
        custom_attachments = _custom_pad_attached_sources(pcbdoc)
    if pairs is None:
        pairs = _region_twin_pairs(pcbdoc, left_out, scopes)
    if left_to_twin is None:
        left_to_twin = _regions_left_to_twins(
            pcbdoc, left_out, custom_attachments, scopes=scopes, pairs=pairs
        )
    saved_custom_region_ids = (
        frozenset(
            id(source) for source in (*pcbdoc.regions, *pcbdoc.shapebased_regions)
        )
        if custom_attachments
        else frozenset()
    )
    ordinal = 0
    for collection_name, collection_ordinal, source in _copper_source_order(
        pcbdoc, _twins_in_place(pcbdoc, pairs, left_to_twin)
    ):
        if id(source) in left_out or id(source) in left_to_twin:
            continue
        if replaced_unions and _replaced_union_member(
            collection_name, source, replaced_unions
        ):
            continue
        layer_ref, layer_scope = _candidate_layer_scope(collection_name, source, scopes)
        mutable.setdefault(layer_ref, []).append(
            _CopperSourceCandidate(
                collection_name=collection_name,
                collection_ordinal=collection_ordinal,
                product_ordinal=ordinal,
                layer_scope=layer_scope,
                source=source,
                layer_ref=layer_ref,
                linked_polygon_children=_linked_polygon_children(
                    source, collection_ordinal, children_by_polygon
                ),
                linked_polygon_strokes=(
                    strokes_by_polygon.get(collection_ordinal, ())
                    if isinstance(source, AltiumPcbPolygon)
                    else ()
                ),
                custom_attachments=custom_attachments.get(id(source), ()),
                saved_custom_region_ids=(
                    saved_custom_region_ids
                    if isinstance(source, AltiumPcbPad)
                    else frozenset()
                ),
            )
        )
        ordinal += 1
    _index_built_sources(mutable, pcbdoc, built, ordinal, scopes)
    return {layer_ref: tuple(entries) for layer_ref, entries in mutable.items()}


def _index_built_sources(
    mutable: dict[PcbLayerRef | None, list[_CopperSourceCandidate]],
    pcbdoc: AltiumPcbDoc,
    built: tuple[DimensionGraphics | LayerStackTableGraphics, ...],
    ordinal: int,
    scopes: _LayerScopes | None = None,
) -> None:
    """The tracks, arcs and texts built for dimensions and layer stack tables
    follow the document's own in their collections' numbering and in product
    order, object by object."""

    following = {
        name: len(getattr(pcbdoc, name)) for name in ("tracks", "arcs", "texts")
    }
    for graphics in built:
        for collection_name, primitives in (
            ("tracks", graphics.tracks),
            ("arcs", getattr(graphics, "arcs", ())),
            ("texts", graphics.texts),
        ):
            for source in primitives:
                layer_ref, layer_scope = _candidate_layer_scope(
                    collection_name, source, scopes
                )
                mutable.setdefault(layer_ref, []).append(
                    _CopperSourceCandidate(
                        collection_name=collection_name,
                        collection_ordinal=following[collection_name],
                        product_ordinal=ordinal,
                        layer_scope=layer_scope,
                        source=source,
                        layer_ref=layer_ref,
                    )
                )
                following[collection_name] += 1
                ordinal += 1


_UNION_MEMBER_FIELDS = dict(PCB_USER_UNION_MEMBER_COLLECTIONS)


def _replaced_union_member(
    collection_name: str, source: object, replaced_unions: frozenset[int]
) -> bool:
    """A saved member of a union whose primitives the Fab view rebuilds."""

    union_attr = _UNION_MEMBER_FIELDS.get(collection_name)
    if union_attr is None:
        return False
    union_index = pcb_primitive_user_union_index(collection_name, source, union_attr)
    return union_index is not None and union_index in replaced_unions


def _linked_polygon_children(
    source: object,
    collection_ordinal: int,
    children_by_polygon: dict[int, tuple[AltiumPcbShapeBasedRegion, ...]],
) -> tuple[AltiumPcbShapeBasedRegion, ...]:
    if isinstance(source, AltiumPcbPolygon):
        return children_by_polygon.get(collection_ordinal, ())
    if isinstance(source, (AltiumPcbTrack, AltiumPcbArc)):
        return children_by_polygon.get(source.polygon_index, ())
    return ()


def _custom_pad_attached_sources(
    pcbdoc: AltiumPcbDoc,
) -> dict[int, tuple[tuple[int, int | None], ...]]:
    attached: dict[int, list[tuple[int, int | None]]] = {}
    for pad_index, pad in enumerate(pcbdoc.pads):
        shape = pad.custom_shape
        if not isinstance(shape, AltiumPcbCustomPadShape):
            continue
        shape = cast(AltiumPcbCustomPadShape, shape)
        for layer_shape in shape.iter_layer_shapes():
            for source in (layer_shape.region, layer_shape.shape_region):
                if source is not None:
                    attached.setdefault(id(source), []).append(
                        (pad_index, layer_shape.layer)
                    )
    return {source_id: tuple(owners) for source_id, owners in attached.items()}


def _shape_regions_by_polygon(
    sources: Sequence[AltiumPcbShapeBasedRegion],
) -> dict[int, tuple[AltiumPcbShapeBasedRegion, ...]]:
    mutable: dict[int, list[AltiumPcbShapeBasedRegion]] = {}
    for source in sources:
        if source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX:
            mutable.setdefault(source.polygon_index, []).append(source)
    return {index: tuple(children) for index, children in mutable.items()}


def _strokes_by_polygon(
    tracks: Sequence[AltiumPcbTrack],
    arcs: Sequence[AltiumPcbArc],
) -> dict[int, tuple[AltiumPcbTrack | AltiumPcbArc, ...]]:
    mutable: dict[int, list[AltiumPcbTrack | AltiumPcbArc]] = {}
    for source in (*tracks, *arcs):
        if source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX:
            mutable.setdefault(source.polygon_index, []).append(source)
    return {index: tuple(strokes) for index, strokes in mutable.items()}


def _parallel_region_key(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    scopes: _LayerScopes | None = None,
) -> tuple[object, ...] | None:
    identity = _region_identity_key(source, scopes)
    outline, holes = _region_contour_signature(source)
    if identity is None or outline is None:
        return None
    return (*identity, outline, holes)


def _region_identity_key(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    scopes: _LayerScopes | None = None,
) -> tuple[object, ...] | None:
    layer_ref, layer_scope = _candidate_layer_scope("regions", source, scopes)
    if layer_scope != "exact" or layer_ref is None:
        return None
    kind = source.region_kind if isinstance(source, AltiumPcbRegion) else source.kind
    return (
        source.polygon_index,
        source.subpoly_index,
        source.union_index,
        _parallel_relationship_index(source.net_index),
        _parallel_relationship_index(source.component_index),
        layer_ref,
        kind,
        source.is_keepout,
        source.is_polygon_outline,
        source.is_board_cutout,
    )


def _region_carrier(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion, pcbdoc: AltiumPcbDoc
) -> Literal["read", "not_read", "unconfirmed"]:
    """Whether Altium's region section reader constructs this region record (the
    Regions6 record notes, "Independent native carrier selection"). The record's own
    section and saved ISSHAPEBASED decide, not a pairing with another record: a Regions6
    record reading FALSE and a ShapeBasedRegions6 record reading TRUE are read; a
    ShapeBasedRegions6 record reading FALSE is not; a Regions6 record reading TRUE is
    not on a board with ShapeBasedRegions6 records, and without them Altium's choice
    depends on its ArcRepour setting, so it is drawn with a warning. As Rust's
    ``areas::carrier``."""

    if isinstance(source, AltiumPcbShapeBasedRegion):
        return "read" if source.is_shapebased else "not_read"
    if not source.is_shapebased:
        return "read"
    return "not_read" if pcbdoc.shapebased_regions else "unconfirmed"


def _region_twin_pairs(
    pcbdoc: AltiumPcbDoc,
    left_out: frozenset[int] = frozenset(),
    scopes: _LayerScopes | None = None,
) -> list[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]]:
    """The board's objects saved in both region sections, as (Regions6
    record, ShapeBasedRegions6 record) pairs, each record in one pair at
    most. A pair is the two records of a PrimitiveGuids GUID that one record
    of each section holds; a record with no such GUID pairs with a record of
    the other section of its identity on its own layer whose contour its own
    matches within 100 nm (``_is_tessellated_realization``), equal contours
    first."""

    classic = list(pcbdoc.regions)
    shapes = list(pcbdoc.shapebased_regions)
    if not classic or not shapes:
        return []
    pairs: list[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]] = []
    paired: set[int] = {id(shape) for shape in shapes if id(shape) in left_out}
    saved_guids = getattr(pcbdoc, "_saved_primitive_guids", None)
    by_guid: dict[object, tuple[list[int], list[int]]] = {}
    for (type_id, index), guid in (saved_guids() if saved_guids else {}).items():
        if type_id == int(PcbGuidType.REGION) and 0 <= index < len(classic):
            by_guid.setdefault(guid, ([], []))[0].append(index)
        elif type_id == int(PcbGuidType.SHAPEBASED_REGION) and 0 <= index < len(shapes):
            by_guid.setdefault(guid, ([], []))[1].append(index)
    for classic_indexes, shape_indexes in by_guid.values():
        if len(classic_indexes) != 1 or len(shape_indexes) != 1:
            continue
        record, twin = classic[classic_indexes[0]], shapes[shape_indexes[0]]
        if id(twin) in paired:
            continue
        pairs.append((record, twin))
        paired.update((id(record), id(twin)))
    by_contour: dict[tuple[object, ...], list[AltiumPcbShapeBasedRegion]] = {}
    by_identity: dict[tuple[object, ...], list[AltiumPcbShapeBasedRegion]] = {}
    for twin in shapes:
        if id(twin) in paired:
            continue
        identity = _region_identity_key(twin, scopes)
        if identity is None:
            continue
        by_identity.setdefault(identity, []).append(twin)
        contour = _parallel_region_key(twin, scopes)
        if contour is not None:
            by_contour.setdefault(contour, []).append(twin)
    for record in classic:
        if id(record) in paired:
            continue
        twin = _contour_twin(record, by_contour, by_identity, paired, scopes)
        if twin is not None:
            pairs.append((record, twin))
            paired.update((id(record), id(twin)))
    return pairs


def _contour_twin(
    record: AltiumPcbRegion,
    by_contour: dict[tuple[object, ...], list[AltiumPcbShapeBasedRegion]],
    by_identity: dict[tuple[object, ...], list[AltiumPcbShapeBasedRegion]],
    paired: set[int],
    scopes: _LayerScopes | None = None,
) -> AltiumPcbShapeBasedRegion | None:
    """The first unpaired record of the other section whose contour this
    record's equals, else whose contour it realizes within 100 nm."""

    contour = _parallel_region_key(record, scopes)
    for twin in by_contour.get(contour, ()) if contour is not None else ():
        if id(twin) not in paired:
            return twin
    identity = _region_identity_key(record, scopes)
    if identity is None or tuple(record.hole_vertices):
        return None
    for twin in by_identity.get(identity, ()):
        if (
            id(twin) not in paired
            and not twin.holes
            and _is_tessellated_realization(record, twin)
        ):
            return twin
    return None


def _regions_left_to_twins(
    pcbdoc: AltiumPcbDoc,
    left_out: frozenset[int],
    custom_attachments: Mapping[int, object],
    *,
    scopes: _LayerScopes | None = None,
    pairs: Sequence[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]] | None = None,
) -> frozenset[int]:
    """The region records the view passes over because the same object's
    other record speaks for it: the one of a pair Altium does not read
    (``_region_carrier``), and the Regions6 record of a custom pad's body,
    whose ShapeBasedRegions6 record the pad's checks name, as Rust's
    ``pad_bodies`` does. A record Altium does not read with no other record
    is not passed over: the view notes it (``_unread_region_record``).
    ``pairs`` are the board's (``_region_twin_pairs``) when the caller has
    found them."""

    if pairs is None:
        pairs = _region_twin_pairs(pcbdoc, left_out, scopes)
    left: set[int] = set()
    for record, twin in pairs:
        if (
            id(record) in custom_attachments
            or id(twin) in custom_attachments
            or "PADINDEX" in record.properties
            or "PADINDEX" in twin.properties
        ):
            left.add(id(record))
            continue
        for member in (record, twin):
            if _region_carrier(member, pcbdoc) == "not_read":
                left.add(id(member))
    return frozenset(left)


def _twins_in_place(
    pcbdoc: AltiumPcbDoc,
    pairs: Sequence[tuple[AltiumPcbRegion, AltiumPcbShapeBasedRegion]],
    left_to_twin: frozenset[int],
) -> dict[int, AltiumPcbShapeBasedRegion]:
    """Each Regions6 record Altium does not read whose ShapeBasedRegions6
    twin the view draws for it, by the record's id: the twin takes the
    record's place in the record order, as Rust states it."""

    return {
        id(record): twin
        for record, twin in pairs
        if id(record) in left_to_twin
        and id(twin) not in left_to_twin
        and _region_carrier(record, pcbdoc) == "not_read"
    }


def _copper_source_order(
    pcbdoc: AltiumPcbDoc, in_place: Mapping[int, AltiumPcbShapeBasedRegion]
) -> Iterator[tuple[str, int, object]]:
    """The board's copper source records, each with its collection's name
    and its index there, in Altium's record order: collection by collection
    (``_COPPER_SOURCE_COLLECTIONS``), each in record order, a shape-based
    Region drawn for a Regions6 record in that record's place
    (``_twins_in_place``)."""

    shape_index = (
        {id(shape): at for at, shape in enumerate(pcbdoc.shapebased_regions)}
        if in_place
        else {}
    )
    placed = frozenset(id(twin) for twin in in_place.values())
    for name in _COPPER_SOURCE_COLLECTIONS:
        for at, source in enumerate(getattr(pcbdoc, name)):
            twin = in_place.get(id(source)) if name == "regions" else None
            if twin is not None:
                yield "shapebased_regions", shape_index[id(twin)], twin
            elif name != "shapebased_regions" or id(source) not in placed:
                yield name, at, source


def _left_out_region_notes(
    pcbdoc: AltiumPcbDoc,
    left_out: frozenset[int],
    stack: PcbLayerContext,
    scopes: _LayerScopes,
) -> dict[PcbLayerRef, tuple[PcbFabDiagnostic, ...]]:
    """The notes of the Regions the view leaves out after a custom-pad body
    (``shape_regions_left_out_after_custom_pads``), by the layer each would
    draw on: the warning ``custom_pad_attachment_unresolved`` for one saving
    a PADINDEX that names no pad, which takes precedence, else the info
    ``region_after_custom_pad_body``. Only a record Altium reads
    (``_region_carrier``) is noted, so each object is noted once, as Rust's
    ``areas::left_out_note``."""

    found: dict[PcbLayerRef, list[PcbFabDiagnostic]] = {}
    for name in ("regions", "shapebased_regions") if left_out else ():
        for source in getattr(pcbdoc, name):
            if (
                id(source) not in left_out
                or _region_carrier(source, pcbdoc) == "not_read"
            ):
                continue
            layer_ref = _left_out_region_layer(name, source, stack, scopes)
            if layer_ref is not None:
                found.setdefault(layer_ref, []).append(
                    _left_out_region_note(source, layer_ref)
                )
    return {layer_ref: tuple(notes) for layer_ref, notes in found.items()}


def _left_out_region_layer(
    collection_name: str,
    source: object,
    stack: PcbLayerContext,
    scopes: _LayerScopes,
) -> PcbLayerRef | None:
    """The first layer a Region would draw on: its own, or a Multi-Layer
    Region's first signal layer; None when its layer does not resolve."""

    layer_ref, scope = _candidate_layer_scope(collection_name, source, scopes)
    if scope != "exact" or layer_ref is None:
        return None
    if layer_ref != _MULTI_LAYER_REF:
        return layer_ref
    return next(
        (
            layer.ref
            for layer in stack.layers
            if layer.key and _takes_multi_layer_sources(layer.ref)
        ),
        None,
    )


def _left_out_region_note(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion, layer_ref: PcbLayerRef
) -> PcbFabDiagnostic:
    if "PADINDEX" in source.properties:
        return _unattached_custom_region_note(source, layer_ref)
    return PcbFabDiagnostic(
        code="region_after_custom_pad_body",
        severity="info",
        message=(
            "A shape-based Region saved after a custom-pad body without PADINDEX; "
            "Altium draws it nowhere."
        ),
        layer_ref=layer_ref,
        source_object=source,
    )


def _is_tessellated_realization(
    region: AltiumPcbRegion,
    twin: AltiumPcbShapeBasedRegion,
) -> bool:
    """Prove that the ordinary row tessellates the analytic twin's contour.

    The two region ledgers mirror one design object per row: the ordinary
    record stores the realization of the analytic arc-bearing contour kept
    in its shape-based twin. The proof walks both rings in lockstep from a
    shared start vertex: every analytic vertex must appear in order, line
    edges admit no intermediate points, and arc edges only admit points on
    the arc's circumscribed annulus inside its angular span, consuming the
    realization exactly once around.
    """
    tessellated = _raw_ring_signature(region.outline_vertices)
    analytic = _closed_analytic_ring(twin.outline)
    if tessellated is None:
        return False
    tessellated = _coalesce_twin_vertex_rounding(tessellated, analytic)
    # A semicircular aperture can close with one arc and one straight edge.
    if len(analytic) < 2 or len(tessellated) < len(analytic):
        return False
    if len(analytic) == 2 and (
        len(tessellated) < 3 or not any(vertex.is_round for vertex in analytic)
    ):
        return False
    start_point = (analytic[0].x, analytic[0].y)
    # A ring may pass its start vertex more than once: any start the walk
    # completes from pairs the two records.
    return any(
        _tessellation_walk_matches(tessellated, analytic, index)
        for index, point in enumerate(tessellated)
        if _near_twin_vertex(point, start_point)
    )


def _closed_analytic_ring(
    outline: Sequence[PcbExtendedVertex],
) -> list[PcbExtendedVertex]:
    """A shape-based outline as a ring: a line vertex repeating the one before
    it dropped, and every repeat of the first vertex at the end dropped, as
    Altium saves some shape-based outlines closed more than once."""

    ring: list[PcbExtendedVertex] = []
    for vertex in outline:
        if (
            ring
            and not vertex.is_round
            and not ring[-1].is_round
            and (vertex.x, vertex.y) == (ring[-1].x, ring[-1].y)
        ):
            continue
        ring.append(vertex)
    while (
        len(ring) > 1
        and not ring[-1].is_round
        and (ring[-1].x, ring[-1].y) == (ring[0].x, ring[0].y)
    ):
        ring.pop()
    return ring


# The Fab view's one geometric tolerance, 100 nm, in source units (2.54 nm).
_TWIN_VERTEX_TOLERANCE_SOURCE_UNITS = 39


def _coalesce_twin_vertex_rounding(
    points: tuple[tuple[int, int], ...], analytic: list[PcbExtendedVertex]
) -> tuple[tuple[int, int], ...]:
    targets = tuple((vertex.x, vertex.y) for vertex in analytic)
    result: list[tuple[int, int]] = []
    for point in points:
        if result and _paired_near_twin_vertex(result[-1], point, targets):
            continue
        result.append(point)
    if len(result) > 1 and _paired_near_twin_vertex(result[0], result[-1], targets):
        result.pop()
    return tuple(result)


def _paired_near_twin_vertex(
    first: tuple[int, int],
    second: tuple[int, int],
    targets: tuple[tuple[int, int], ...],
) -> bool:
    return any(
        _near_twin_vertex(first, target) and _near_twin_vertex(second, target)
        for target in targets
    )


def _near_twin_vertex(point: tuple[int, int], target: tuple[int, int]) -> bool:
    # Altium rounds a realization's arc ends by a few source units.
    return (
        max(abs(point[0] - target[0]), abs(point[1] - target[1]))
        <= _TWIN_VERTEX_TOLERANCE_SOURCE_UNITS
    )


def _tessellation_walk_matches(
    tessellated: tuple[tuple[int, int], ...],
    analytic: list[PcbExtendedVertex],
    offset: int,
) -> bool:
    total = len(tessellated)
    cursor = offset
    for index, vertex in enumerate(analytic):
        if not _near_twin_vertex(tessellated[cursor % total], (vertex.x, vertex.y)):
            return False
        cursor += 1
        if vertex.is_round:
            walked = _walk_arc_intermediates(
                tessellated,
                cursor,
                offset,
                vertex,
                analytic[(index + 1) % len(analytic)],
            )
            if walked is None:
                return False
            cursor = walked
    return cursor - offset == total


def _walk_arc_intermediates(
    tessellated: tuple[tuple[int, int], ...],
    cursor: int,
    offset: int,
    vertex: PcbExtendedVertex,
    following: PcbExtendedVertex,
) -> int | None:
    total = len(tessellated)
    end_point = (following.x, following.y)
    span = _source_arc_span(vertex, following)
    if span is None:
        return None
    while not _near_twin_vertex(tessellated[cursor % total], end_point):
        if cursor - offset >= total or not _point_in_arc_span(
            tessellated[cursor % total], vertex, span
        ):
            return None
        cursor += 1
    return cursor


def _source_arc_span(
    vertex: PcbExtendedVertex,
    following: PcbExtendedVertex,
) -> tuple[Literal["cw", "ccw"], float, float] | None:
    try:
        source_sweep, ccw_sweep = _custom_pad_arc_sweeps(vertex, following)
        direction = _custom_pad_arc_direction(vertex, source_sweep, ccw_sweep)
    except ValueError:
        return None
    start_angle = math.degrees(
        math.atan2(vertex.y - vertex.center_y, vertex.x - vertex.center_x)
    )
    sweep = ccw_sweep if direction == "ccw" else (360.0 - ccw_sweep) % 360.0
    return direction, start_angle, sweep


def _point_in_arc_span(
    point: tuple[int, int],
    vertex: PcbExtendedVertex,
    span: tuple[Literal["cw", "ccw"], float, float],
) -> bool:
    delta_x = point[0] - vertex.center_x
    delta_y = point[1] - vertex.center_y
    deviation = math.hypot(delta_x, delta_y) - vertex.radius
    # Realizations circumscribe their arcs: vertices sit slightly outside
    # the analytic circle by the chord fan's sec(theta/2) inflation (0.48%
    # at the observed 11.25-degree chords). The cap admits coarser chord
    # fans plus integer quantization; anything outside fails the pairing.
    if deviation < -2 or deviation > vertex.radius * 0.09 + 2:
        return False
    direction, start_angle, sweep = span
    point_angle = math.degrees(math.atan2(delta_y, delta_x))
    travelled = (
        (point_angle - start_angle) % 360.0
        if direction == "ccw"
        else (start_angle - point_angle) % 360.0
    )
    return travelled <= sweep + 1e-6


def _parallel_relationship_index(value: object) -> object:
    if value in (None, 0xFFFF, 0xFFFFFFFF):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return ("invalid", type(value).__name__, repr(value))


def _region_contour_signature(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
) -> tuple[tuple[tuple[int, int], ...] | None, tuple[object, ...]]:
    if isinstance(source, AltiumPcbRegion):
        outline_vertices = source.outline_vertices
        hole_vertices = source.hole_vertices
    else:
        if any(vertex.is_round for vertex in source.outline):
            return None, ()
        outline_vertices = source.outline
        hole_vertices = source.holes
    outline = _raw_ring_signature(outline_vertices)
    holes = tuple(_raw_ring_signature(vertices) for vertices in hole_vertices)
    if outline is None or any(hole is None for hole in holes):
        return None, ()
    return outline, holes


def _raw_ring_signature(
    vertices: Sequence[object],
) -> tuple[tuple[int, int], ...] | None:
    # The ordinary record stores binary64 coordinates while its shape-based
    # twin stores exact int32 internal units, so the parallel-duplicate
    # signature compares both on the quantized internal-unit grid. The
    # reader's three vertex kinds are read directly (``_raw_vertex_point``
    # for any other), as a board's twin index reads every region's vertices.
    points: list[tuple[int, int]] = []
    last: tuple[int, int] | None = None
    for vertex in vertices:
        x: object
        y: object
        if type(vertex) is RegionVertex:
            x, y = vertex.x_raw, vertex.y_raw
        elif type(vertex) is PcbSimpleVertex:
            x, y = vertex.x, vertex.y
        elif type(vertex) is PcbExtendedVertex:
            if vertex.is_round:
                return None
            x, y = vertex.x, vertex.y
        else:
            raw = _raw_vertex_point(vertex)
            if raw is None:
                return None
            x, y = raw
        if not (
            (type(x) is int or (type(x) is float and math.isfinite(x)))
            or _is_finite_coordinate(x)
        ) or not (
            (type(y) is int or (type(y) is float and math.isfinite(y)))
            or _is_finite_coordinate(y)
        ):
            return None
        point = (round(x), round(y))  # type: ignore[call-overload]
        if point != last:
            points.append(point)
            last = point
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return tuple(points)


def _raw_vertex_point(vertex: object) -> tuple[int | float, int | float] | None:
    if getattr(vertex, "is_round", False):
        return None
    x = getattr(vertex, "x", getattr(vertex, "x_raw", None))
    y = getattr(vertex, "y", getattr(vertex, "y_raw", None))
    if not _is_finite_coordinate(x) or not _is_finite_coordinate(y):
        return None
    assert isinstance(x, (int, float)) and not isinstance(x, bool)
    assert isinstance(y, (int, float)) and not isinstance(y, bool)
    return x, y


def _is_finite_coordinate(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _index_hole_sources(pcbdoc: AltiumPcbDoc) -> tuple[_HoleSourceCandidate, ...]:
    candidates: list[_HoleSourceCandidate] = []
    for collection_ordinal, pad in enumerate(pcbdoc.pads):
        if not _pad_has_physical_hole(pad):
            continue
        candidates.append(
            _HoleSourceCandidate(
                source_kind="pad",
                collection_ordinal=collection_ordinal,
                product_ordinal=len(candidates),
                source=pad,
            )
        )
    for collection_ordinal, via in enumerate(pcbdoc.vias):
        # A via that saves no hole size is drilled nowhere: Altium's NC drill
        # drills only the via with a hole, and its copper still flashes every
        # via's lands; Rust
        # ``holes::via_holes``.
        if via.hole_size <= 0:
            continue
        candidates.append(
            _HoleSourceCandidate(
                source_kind="via",
                collection_ordinal=collection_ordinal,
                product_ordinal=len(candidates),
                source=via,
            )
        )
    return tuple(candidates)


def _pad_has_physical_hole(pad: AltiumPcbPad) -> bool:
    """Only a Multi-Layer pad is drilled. A pad on one layer can keep a saved
    hole size after an import and Altium drills it nowhere: a surface pad
    or one on a mechanical layer. A slot that
    saves no length has no hole either: Altium's hole-size check (the Pads6
    record notes, "Slotted Holes") asks a slot for a hole size and a slot
    length above zero, a square hole for a
    length of zero or more and a round one for its size, and Altium's NC
    drill, IPC-2581 and drill drawing hold no such slot while its lands are
    drawn. Rust ``holes::pad_holes``."""

    if pad.hole_size <= 0 or int(pad.layer) != int(PcbLayer.MULTI_LAYER):
        return False
    return int(pad.hole_shape) != int(PadHoleShape.SLOT) or pad.slot_size > 0


def _drawn_hole(
    candidate: _HoleSourceCandidate,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnHole | None, PcbFabDiagnostic | None]:
    """One pad's or via's hole, spanning its drill pair in the board's layer
    stack.

    Drill pairs belong to the board, not to a substack:
    Altium's board layer pairs give each pair's start and stop layers of the
    master stack. Altium's NC drill so writes a hole in the pair of
    its span on a board with several substacks too, crossing every copper
    layer of the master stack between them: the report's layer pair file lists
    them all (``DrillLayers=gtl,g1,...,gbl``), whichever region the hole is in.
    """

    source = candidate.source
    try:
        if isinstance(source, AltiumPcbPad):
            geometry, source_to_board, span, layer_refs, plated = _pad_hole(
                source, layer_stack, footprint_sources=footprint_sources
            )
        else:
            geometry, source_to_board, span, layer_refs, plated = _via_hole(
                source, layer_stack
            )
    except (PcbResolvedInputError, ValueError) as exc:
        code = exc.code if isinstance(exc, PcbResolvedInputError) else "invalid_hole"
        detail = exc.detail if isinstance(exc, PcbResolvedInputError) else str(exc)
        return None, _source_diagnostic(code, None, source, detail)
    relationships = _source_relationships(
        source,
        pcbdoc,
        None,
        footprint_sources=footprint_sources,
    )
    if relationships[2] is not None:
        return None, relationships[2]
    return (
        DrawnHole(
            id=f"hole.{candidate.source_kind}.{candidate.collection_ordinal}",
            ordinal=candidate.product_ordinal,
            geometry=geometry,
            source_object=source,
            plated=plated,
            span=span,
            layer_refs=layer_refs,
            net=relationships[0],
            component=relationships[1],
            source_to_board=source_to_board,
        ),
        None,
    )


def _pad_hole(
    pad: AltiumPcbPad,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[
    DrawnHoleGeometry,
    GeomAffine2D,
    tuple[PcbLayerRef, PcbLayerRef],
    tuple[PcbLayerRef, ...],
    bool,
]:
    if footprint_sources is None:
        layer_refs = _physical_copper_layer_refs(layer_stack)
        span = (layer_refs[0], layer_refs[-1])
    else:
        layer_refs = _footprint_pad_hole_layer_refs(pad, layer_stack, footprint_sources)
        span = (PcbLayerRef.top(), PcbLayerRef.bottom())
    geometry, affine = _pad_hole_geometry(pad)
    return geometry, affine, span, layer_refs, bool(pad.is_plated)


def _pad_hole_geometry(pad: AltiumPcbPad) -> tuple[DrawnHoleGeometry, GeomAffine2D]:
    diameter = int(pad.hole_size)
    center = Coordinate2D(pcb_internal_to_nm(pad.x), pcb_internal_to_nm(pad.y))
    if pad.hole_shape == 0:
        return (
            GeomDisk2D(center=center, radius=_diameter_radius_nm(diameter)),
            GeomAffine2D.identity(),
        )
    if pad.hole_shape == 1:
        return _pad_rect_hole_geometry(pad, diameter, center)
    if pad.hole_shape != 2:
        raise ValueError(f"Pad hole shape code {pad.hole_shape} is not accepted.")
    return _pad_slot_hole_geometry(pad, diameter, center)


def _pad_rect_hole_geometry(
    pad: AltiumPcbPad, diameter: int, center: Coordinate2D
) -> tuple[GeomRectangle2D, GeomAffine2D]:
    """Altium's Rect hole, saved as hole shape 1 ('square').

    Its length, the saved slot size, runs along x and its size along y,
    turned by the pad rotation plus the hole rotation, as Altium's NC Drill
    routes it. A zero length is a square.
    """

    length = int(pad.slot_size) or diameter
    angle = float(pad.rotation) + float(pad.slot_rotation)
    if not math.isfinite(angle):
        raise ValueError("Rect pad hole rotation must be finite.")
    return (
        GeomRectangle2D(
            center=Coordinate2D(0, 0),
            width=_positive_dimension_nm(length),
            height=_positive_dimension_nm(diameter),
        ),
        _record_affine(Coordinate2D(center.x, center.y), angle % 360.0),
    )


def _footprint_pad_hole_layer_refs(
    pad: AltiumPcbPad,
    layer_stack: PcbLayerContext,
    source_ids: frozenset[int],
) -> tuple[PcbLayerRef, ...]:
    _require_footprint_pad_source(pad, source_ids)
    _, scope = _candidate_layer_scope("pads", pad)
    if scope != "all":
        raise PcbResolvedInputError(
            "hole_context_resolution_pending",
            "Library hole applicability requires an actual multilayer pad.",
        )
    # These declared library surfaces express preview applicability, not depth.
    return _footprint_hole_signal_layer_refs(layer_stack)


def _footprint_hole_signal_layer_refs(
    layer_stack: PcbLayerContext,
) -> tuple[PcbLayerRef, ...]:
    refs: list[PcbLayerRef] = []
    for layer in layer_stack.layers:
        if not layer.key or layer.ref.family is not PcbLayerFamily.SIGNAL:
            continue
        if not layer.kind.is_copper:
            raise PcbResolvedInputError(
                "not_copper_layer",
                "Library hole signal layer has contradictory classification.",
            )
        refs.append(layer.ref)
    if len(set(refs)) != len(refs):
        raise PcbResolvedInputError(
            "ambiguous_layer_context", "Library hole signal layers are ambiguous."
        )
    if PcbLayerRef.top() not in refs or PcbLayerRef.bottom() not in refs:
        raise PcbResolvedInputError(
            "unresolved_layer", "Library hole has no exact top and bottom surfaces."
        )
    return tuple(refs)


def _pad_slot_hole_geometry(
    pad: AltiumPcbPad,
    diameter: int,
    center: Coordinate2D,
) -> tuple[DrawnHoleGeometry, GeomAffine2D]:
    slot_size = int(pad.slot_size)
    if slot_size <= 0:
        raise ValueError("Pad slot second dimension must be positive.")
    if slot_size == diameter:
        return (
            GeomDisk2D(center=center, radius=_diameter_radius_nm(diameter)),
            GeomAffine2D.identity(),
        )
    angle = float(pad.rotation) + float(pad.slot_rotation)
    if not math.isfinite(angle):
        raise ValueError("Pad slot rotation must be finite.")
    return (
        GeomCapsule2D(
            center=Coordinate2D(0, 0),
            length=_positive_dimension_nm(max(slot_size, diameter)),
            width=_positive_dimension_nm(min(slot_size, diameter)),
        ),
        _turned_affine(
            Coordinate2D(center.x, center.y), angle, turned=slot_size < diameter
        ),
    )


def _via_hole(
    via: AltiumPcbVia,
    layer_stack: PcbLayerContext,
) -> tuple[
    DrawnHoleGeometry,
    GeomAffine2D,
    tuple[PcbLayerRef, PcbLayerRef],
    tuple[PcbLayerRef, ...],
    bool,
]:
    if via.backdrill_params or via.counterhole_params:
        raise PcbResolvedInputError(
            "unsupported_geometry",
            "Backdrill and counterhole operations are pending.",
        )
    start_ref, end_ref = via.layer_span_refs()
    layers = resolve_via_copper_span(via, layer_stack)
    layer_refs = tuple(_required_layer_ref(layer) for layer in layers)
    geometry = GeomDisk2D(
        center=Coordinate2D(
            pcb_internal_to_nm(via.x),
            pcb_internal_to_nm(via.y),
        ),
        radius=_diameter_radius_nm(int(via.hole_size)),
    )
    return (
        geometry,
        GeomAffine2D.identity(),
        (start_ref, end_ref),
        layer_refs,
        True,
    )


# The back-drill holes of each board, kept while its modification token is
# the same: the holes' draw, the via lands and the via mask openings share
# them.
_BACKDRILLS: WeakKeyDictionary[
    AltiumPcbDoc, tuple[object | None, tuple[BackdrillHole, ...]]
] = WeakKeyDictionary()


def _board_backdrills(pcbdoc: AltiumPcbDoc) -> tuple[BackdrillHole, ...]:
    """The board's back-drill holes (``backdrills.backdrill_holes``), each
    via's BackDrilling rule taken as its mask rules are, with its net
    classes."""

    token = _modification_token(pcbdoc)
    cached = _BACKDRILLS.get(pcbdoc)
    if cached is not None and cached[0] == token:
        return cached[1]

    def net_name(via: AltiumPcbVia) -> str | None:
        name = getattr(_backdrill_relationships(via, pcbdoc)[0], "name", None)
        return str(name) if name else None

    def rule_for(via: AltiumPcbVia) -> AltiumBackDrillingRule | None:
        # A BackDrilling scope such as InNetClass('HSdata') and IsVia.
        selected = select_manufacturing_rule(
            pcbdoc.rules,
            rule_kind="BackDrilling",
            query=_manufacturing_rule_query(
                via, object_kind="via", ownership=_rule_ownership(via, pcbdoc)
            ),
            skipped=[],
        )
        return selected if isinstance(selected, AltiumBackDrillingRule) else None

    holes = backdrill_holes(pcbdoc, rule_for, net_name)
    _BACKDRILLS[pcbdoc] = (token, holes)
    return holes


def _backdrill_relationships(
    via: AltiumPcbVia, pcbdoc: AltiumPcbDoc
) -> tuple[object | None, object | None]:
    net, component, error = _source_relationships(via, pcbdoc, None)
    return (None, None) if error is not None else (net, component)


def _backdrilled_away(
    via: AltiumPcbVia,
    layer: PcbContextLayer,
    pcbdoc: AltiumPcbDoc,
    start_lands: BackdrillStartLands,
) -> bool:
    """Whether a back drill takes the via's land on ``layer``: every layer it
    drills but its stop layer, and but the face it starts from unless
    ``start_lands`` is ``"omit"``, as Altium's Gerber draws it."""

    context = pcbdoc.layers()
    if not any(pair.backdrill for pair in context.drill_pairs):
        return False
    for hole in _board_backdrills(pcbdoc):
        if hole.via is not via:
            continue
        top = hole.side == "top"
        # The pair's ends run top to bottom: a top back drill starts at the
        # first and stops at the second.
        kept = {hole.span[1] if top else hole.span[0]}
        if start_lands == "draw":
            kept.add(hole.span[0] if top else hole.span[1])
        taken = {context.layer(item).ref for item in hole.layers if item not in kept}
        if layer.ref in taken:
            return True
    return False


def _backdrill_pair_reach_warnings(pcbdoc: AltiumPcbDoc) -> list[PcbFabDiagnostic]:
    """A warning for each via whose BackDrilling rules scope a differential
    pair: no capture shows that reach, and the via is taken to have no pair
    (``differential_pair_reach_unshown``)."""

    if not any(
        rule.rule_kind.strip().casefold() == "backdrilling" for rule in pcbdoc.rules
    ):
        return []
    warnings: list[PcbFabDiagnostic] = []
    for via in pcbdoc.vias:
        query = _manufacturing_rule_query(
            via, object_kind="via", ownership=_rule_ownership(via, pcbdoc)
        )
        for rule in differential_pair_reach_unshown(
            pcbdoc.rules, "BackDrilling", query
        ):
            warnings.append(
                PcbFabDiagnostic(
                    code="differential_pair_reach_unshown",
                    severity="warning",
                    message=f"BackDrilling rule {rule.name!r} scopes a differential "
                    "pair; no capture shows its reach on this via, which is taken "
                    "to have no pair.",
                    source_object=via,
                )
            )
    return warnings


def _backdrill_holes(pcbdoc: AltiumPcbDoc, first: int) -> list[DrawnHole]:
    """Each back-drill hole as a non-plated hole of its back-drill pair at
    its via, after the source holes."""

    context = pcbdoc.layers()
    items: list[DrawnHole] = []
    for index, hole in enumerate(_board_backdrills(pcbdoc)):
        net, component = _backdrill_relationships(hole.via, pcbdoc)
        refs = tuple(context.layer(layer).ref for layer in hole.layers)
        items.append(
            DrawnHole(
                id=f"hole.backdrill.{hole.via_ordinal}.{hole.side}",
                ordinal=first + index,
                geometry=GeomDisk2D(
                    center=Coordinate2D(
                        pcb_internal_to_nm(hole.via.x),
                        pcb_internal_to_nm(hole.via.y),
                    ),
                    radius=_diameter_radius_nm(hole.diameter_units),
                ),
                source_object=hole.via,
                plated=False,
                span=(
                    context.layer(hole.span[0]).ref,
                    context.layer(hole.span[1]).ref,
                ),
                layer_refs=refs,
                net=net,
                component=component,
                backdrill=True,
            )
        )
    return items


def _net_classes(
    net_name: str | None, pcbdoc: AltiumPcbDoc
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The net classes (``Classes6`` ``KIND=0``) holding a net, and every net
    class of the board: a superclass (``All Nets``) holds every net, another
    class the nets its members name, folding A to Z, as the differential
    pair classes are read."""

    index = _class_index(pcbdoc, PcbNetClassKind.NET)
    return (index.holding(net_name) if net_name else ()), index.names


def _distinct_names(names: Iterable[str]) -> tuple[str, ...]:
    """Each name once, folding A to Z: two classes of one name are one name to
    a rule's scope, and Altium draws a board that has them."""

    distinct: dict[str, str] = {}
    for name in names:
        distinct.setdefault(_ascii_fold(name), name)
    return tuple(distinct.values())


# {board: {class kind: (signature, its classes)}}, kept while the class list
# is the same.
_CLASS_INDEXES: WeakKeyDictionary[
    AltiumPcbDoc,
    dict[PcbNetClassKind, tuple[tuple[int, int], RuleClassIndex]],
] = WeakKeyDictionary()


def _class_index(pcbdoc: AltiumPcbDoc, kind: PcbNetClassKind) -> RuleClassIndex:
    """The board's classes of one kind (``Classes6`` ``KIND``)."""

    classes = pcbdoc.net_classes
    signature = (id(classes), len(classes))
    by_kind = _CLASS_INDEXES.setdefault(pcbdoc, {})
    cached = by_kind.get(kind)
    if cached is not None and cached[0] == signature:
        return cached[1]
    of_kind = [pcb_class for pcb_class in classes if int(pcb_class.kind) == int(kind)]
    index = RuleClassIndex(
        _distinct_names(pcb_class.name for pcb_class in of_kind),
        tuple(
            (
                pcb_class.name,
                None
                if _is_superclass(pcb_class)
                else frozenset(_ascii_fold(member) for member in pcb_class.members),
            )
            for pcb_class in of_kind
        ),
    )
    by_kind[kind] = (signature, index)
    return index


def _physical_copper_layer_refs(
    layer_stack: PcbLayerContext,
) -> tuple[PcbLayerRef, ...]:
    refs = tuple(
        layer.ref
        for layer in layer_stack.layers
        if layer.kind.is_copper and layer.physical
    )
    if not refs:
        raise PcbResolvedInputError(
            "unresolved_layer", "The hole has no exact physical copper layers."
        )
    return refs


def _skipped_cutout_info(region: object) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code="degenerate_geometry_skipped",
        severity="info",
        message="Board cutout has no area and cuts nothing.",
        source_object=region,
    )


def _profile_encloses_no_area(profile_ref: str) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code="topology_degeneracy",
        severity="warning",
        message=f"{profile_ref}: the contour's vertices enclose no area (they "
        "lie on one line); it is drawn as saved, as Altium keeps it.",
    )


def _profile_arc_unconfirmed(profile_ref: str) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code="profile_arc_unconfirmed",
        severity="warning",
        message=f"{profile_ref}: an arc's end points lie off its saved centre and "
        "sweep; it is drawn from its start to its end about the saved centre.",
    )


# The warning of a profile taken from the board's extent
# (``PcbFabView._extent_profile``).
_EXTENT_PROFILE = "board_profile_from_extent"
_ExtentBox = tuple[float, float, float, float]


def _is_extent_profile(profile: PcbProfile) -> bool:
    """Whether a profile is the rectangle of the board's extent."""

    return any(item.code == _EXTENT_PROFILE for item in profile.diagnostics)


def _extent_boxes(items: Iterable[object]) -> list[_ExtentBox]:
    """The extents on the board (nm) of drawn items: each item's own, but a
    Text's items together as Altium's text rectangle (``_text_rectangle``)."""

    boxes: list[_ExtentBox] = []
    texts: dict[int, tuple[AltiumPcbText, list[BaseGeometry]]] = {}
    for item in items:
        try:
            shape = _placed_area_shape(
                getattr(item, "geometry"), getattr(item, "source_to_board")
            )
        except (PcbResolvedInputError, ValueError, TypeError, ArithmeticError):
            continue
        if shape.is_empty:
            continue
        source = getattr(item, "source_object", None)
        if isinstance(source, AltiumPcbText):
            texts.setdefault(id(source), (source, []))[1].append(shape)
        else:
            boxes.append(shape.bounds)
    boxes.extend(_text_rectangle(source, shapes) for source, shapes in texts.values())
    return boxes


def _text_rectangle(source: AltiumPcbText, drawn: Sequence[BaseGeometry]) -> _ExtentBox:
    """A Text's extent as Altium takes it for a board's extent: its
    rectangle, turned by its rotation, and that rectangle's bounding box. The
    rectangle is the drawn ink's extent in the Text's own unturned frame, a
    stroke Text's grown by a further half stroke width (its centrelines grown
    by the whole stroke width); the frame's origin does not matter, as the
    ink is turned back about the same point."""

    angle = float(source.rotation)
    local = unary_union([rotate(shape, -angle, origin=(0.0, 0.0)) for shape in drawn])
    x0, y0, x1, y1 = local.bounds
    if source.font_type == 0:
        grow = pcb_internal_to_nm(int(source.stroke_width)) / 2
        x0, y0, x1, y1 = x0 - grow, y0 - grow, x1 + grow, y1 + grow
    turn = math.radians(angle)
    cos, sin = math.cos(turn), math.sin(turn)
    xs, ys = zip(
        *(
            (x * cos - y * sin, x * sin + y * cos)
            for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        ),
        strict=True,
    )
    return min(xs), min(ys), max(xs), max(ys)


def _box_union(boxes: Sequence[_ExtentBox]) -> _ExtentBox | None:
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _body_outline_box(body: AltiumPcbComponentBody) -> _ExtentBox | None:
    """A component body's outline extent on the board (nm): its vertices,
    and where an edge is an arc, each quarter point the arc passes."""

    points: list[tuple[float, float]] = []
    for vertex in body.outline:
        points.append((vertex.x, vertex.y))
        if not vertex.is_round or vertex.radius <= 0:
            continue
        start = vertex.start_angle % 360.0
        sweep = (vertex.end_angle - vertex.start_angle) % 360.0 or 360.0
        for quarter in (0.0, 90.0, 180.0, 270.0):
            if (quarter - start) % 360.0 <= sweep:
                angle = math.radians(quarter)
                points.append(
                    (
                        vertex.center_x + vertex.radius * math.cos(angle),
                        vertex.center_y + vertex.radius * math.sin(angle),
                    )
                )
    if not points:
        return None
    xs = [pcb_internal_to_nm(int(round(x))) for x, _ in points]
    ys = [pcb_internal_to_nm(int(round(y))) for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def _profile_contour(
    contour: ResolvedProfileContourInput,
    ordinal: int,
) -> ProfileContour:
    return ProfileContour(
        id=(
            "profile.outer"
            if contour.operation == "outer"
            else f"profile.cutout.{ordinal - 1}"
        ),
        ordinal=ordinal,
        operation=contour.operation,
        geometry=_profile_ring(
            contour.vertices, drawn_ends=contour.operation == "outer"
        ),
        source_object=contour.source_object,
    )


def _profile_ring(
    vertices: tuple[ResolvedProfileVertex, ...], *, drawn_ends: bool = False
) -> GeomRing2D:
    validate_resolved_profile_vertices(vertices, "profile")
    if len(vertices) == 1:
        return _full_circle_profile_ring(vertices[0])
    points = [_profile_point(vertex) for vertex in vertices]
    if drawn_ends:
        vertices, points = _profile_drawn_ends(vertices, points)
    segments: list[GeomPathSegment2D] = []
    for index, vertex in enumerate(vertices):
        if not vertex.is_arc:
            segments.append(GeomPathSegmentLine())
            continue
        center = GeomPoint2D(
            pcb_internal_to_nm(vertex.center_x_source_units),
            pcb_internal_to_nm(vertex.center_y_source_units),
        )
        segments.append(
            GeomPathSegmentCircularArc(
                center=center,
                direction="cw" if vertex.clockwise else "ccw",
                major_arc=_profile_arc_is_major(
                    points[index],
                    points[(index + 1) % len(points)],
                    center,
                    vertex,
                ),
            )
        )
    return GeomRing2D(points=points, segs=segments)


def _profile_drawn_ends(
    vertices: tuple[ResolvedProfileVertex, ...], points: list[GeomPoint2D]
) -> tuple[tuple[ResolvedProfileVertex, ...], list[GeomPoint2D]]:
    """The outer outline with each arc's end where it is drawn (contract
    2.13; Rust ``profile::outer_ring`` and its producer's ring nodes): a
    straight vertex after an arc lies at the arc's end, on its start radius
    at its drawn sweep, in whole nanometres; an arc into another arc gets a
    straight joint there when it does not round onto the next arc's start.
    A point that rounds onto the next one's is left out."""

    count = len(vertices)
    out: list[tuple[ResolvedProfileVertex, GeomPoint2D]] = []
    for index, vertex in enumerate(vertices):
        before = vertices[index - 1]
        point = points[index]
        if not vertex.is_arc and before.is_arc:
            point = _nm_point(_profile_arc_end_nm(before))
        out.append((vertex, point))
        following = vertices[(index + 1) % count]
        if vertex.is_arc and following.is_arc:
            far = _nm_point(_profile_arc_end_nm(vertex))
            if far != points[(index + 1) % count]:
                out.append((replace(vertex, is_arc=False), far))
    # The vertex after the last arc is that arc's end, so the ring states it
    # last, after the arc, as Rust's ring does (``outer_ring`` leaves the
    # vertex for the arc's end node): the ring starts at the first arc.
    if len(out) > 1 and not vertices[0].is_arc and vertices[-1].is_arc:
        out.append(out.pop(0))
    at = 0
    while len(out) > 1 and at < len(out):
        if out[at][1] == out[(at + 1) % len(out)][1]:
            del out[at]
            at = max(at - 1, 0)
        else:
            at += 1
    return tuple(vertex for vertex, _ in out), [point for _, point in out]


def _profile_arc_end_nm(vertex: ResolvedProfileVertex) -> tuple[float, float]:
    """Where a profile arc ends, in nanometres, as Rust computes it: on the
    circle through its vertex about its saved centre, at its start angle
    (normalised to [-pi, pi)) plus its signed sweep, each coordinate a fused
    multiply-add."""

    cx = float(vertex.center_x_source_units) * 2.54
    cy = float(vertex.center_y_source_units) * 2.54
    hx, hy = float(vertex.x_source_units) * 2.54, float(vertex.y_source_units) * 2.54
    radius = math.hypot(hx - cx, hy - cy)
    sweep = math.radians(vertex.sweep_degrees_e12 / 1e12)
    start = _normalized_angle(math.atan2(hy - cy, hx - cx))
    angle = start - sweep if vertex.clockwise else start + sweep
    return (
        _fused(radius, math.cos(angle), cx),
        _fused(radius, math.sin(angle), cy),
    )


def _profile_arc_is_major(
    start: GeomPoint2D,
    end: GeomPoint2D,
    center: GeomPoint2D,
    vertex: ResolvedProfileVertex,
) -> bool:
    """Whether a profile arc, drawn from its start to its end about its saved
    centre, sweeps more than a half turn.

        The drawn arc follows its points and centre, so its geometry decides;
        an arc whose end lies off its saved sweep is drawn as its points give
        it. Within 100 nm
        of a half turn the two are the same arc, and the saved sweep decides.
    """

    angle_start = math.atan2(start.y - center.y, start.x - center.x)
    angle_end = math.atan2(end.y - center.y, end.x - center.x)
    sweep = (angle_start - angle_end) if vertex.clockwise else (angle_end - angle_start)
    sweep %= 2.0 * math.pi
    radius = math.hypot(start.x - center.x, start.y - center.y)
    if abs(sweep - math.pi) * radius <= HALF_TURN_TOLERANCE_NM:
        return vertex.sweep_degrees_e12 > 180 * 10**12
    return sweep > math.pi


def _full_circle_profile_ring(vertex: ResolvedProfileVertex) -> GeomRing2D:
    if not vertex.is_arc or vertex.sweep_degrees_e12 != 360 * 10**12:
        raise ValueError("Single-vertex profile must be one full circle.")
    start = _profile_point(vertex)
    center = GeomPoint2D(
        pcb_internal_to_nm(vertex.center_x_source_units),
        pcb_internal_to_nm(vertex.center_y_source_units),
    )
    opposite = GeomPoint2D(2 * center.x - start.x, 2 * center.y - start.y)
    if opposite == start:
        raise ValueError("Full-circle profile collapses after conversion.")
    segment = GeomPathSegmentCircularArc(
        center=center,
        direction="cw" if vertex.clockwise else "ccw",
        major_arc=False,
    )
    return GeomRing2D(
        points=[start, opposite],
        segs=[segment, deepcopy(segment)],
    )


def _profile_point(vertex: ResolvedProfileVertex) -> GeomPoint2D:
    return GeomPoint2D(
        pcb_internal_to_nm(vertex.x_source_units),
        pcb_internal_to_nm(vertex.y_source_units),
    )


def _resolve_plane_recipe(
    pcbdoc: AltiumPcbDoc,
    *,
    selector: LayerSelection,
    layer_stack: PcbLayerContext,
    board: BaseGeometry | None,
    clears: Sequence[BaseGeometry],
    diagnostics: Sequence[PcbFabDiagnostic] = (),
    footprint_sources: frozenset[int] | None = None,
    counterhole_reach: Mapping[tuple[int, PcbLayerRef], float] | None = None,
    rule_choices: dict[int, _PlaneRuleChoice],
    connection_clears: Sequence[BaseGeometry] | None = None,
    extent_board: bool = False,
    hole_cache: _PlaneHoleCache | None = None,
    span_of: _SpanOf | None = None,
) -> Drawn[PcbPlaneOperation]:
    """A negative plane layer as Altium draws it (``_plane_film``): the board
    less the layer's own primitives, in areas that take the nets of the saved
    split planes over them, and for every pad and via through the layer the
    antipad, thermal relief or direct connection Altium gives it. A pad's
    counterhole that reaches the layer is its hole there
    (``counterhole_reach``, ``counterhole_reach_diameters``). Each hole's
    plane rules are chosen once, in ``rule_choices``, for every plane it
    passes. Each hole connects as it does in the areas of
    ``connection_clears`` when given (``_connection_index``). A bad split
    plane, pad or via costs only itself. On an ``extent_board`` (a board
    saved without an outline) the film is the board less the clears in areas
    of no net, and no hole connects."""

    found = list(diagnostics)
    if extent_board and board is not None:
        splits: list[_PlaneSplitSource] = []
        areas = _extent_film_areas(board, clears)
        region_sources: tuple[object, ...] = (pcbdoc.board,)
    else:
        splits = _plane_splits(pcbdoc, selector.layer_ref, found)
        areas = _film_areas(board, clears, splits, selector, found) if splits else []
        region_sources = tuple(split.source for split in splits)
    if not areas:
        found.append(
            _layer_diagnostic(
                "plane_split_geometry_pending",
                selector,
                "The plane layer has no saved split-plane region."
                if not splits
                else "No split-plane copper remains on the plane layer.",
            )
        )
        return Drawn((), tuple(found))
    operations = [
        _area_operation(area, ordinal, region_sources[area.split], selector.layer_ref)
        for ordinal, area in enumerate(areas)
    ]
    index = PlaneAreaIndex(areas)
    connections = (
        index
        if extent_board
        else _connection_index(board, connection_clears, splits, selector, index)
    )
    sources = tuple(operation.source_object for operation in operations)
    holes = _PlaneHoleCache() if hole_cache is None else hole_cache
    # Each hole's net, rules, outline and reach first, in order, each with
    # the notes it makes; then one query of the areas for every reach; then
    # each hole's operations, in order, after its notes.
    inputs: list[
        tuple[
            str,
            AltiumPcbPad | AltiumPcbVia,
            list[PcbFabDiagnostic],
            _PlaneHoleInput | None,
        ]
    ] = []
    for primitive_ref, primitive in _plane_primitives(
        pcbdoc, selector.layer_ref, layer_stack, span_of
    ):
        notes: list[PcbFabDiagnostic] = []
        try:
            hole_input: _PlaneHoleInput | None = _plane_hole_input(
                pcbdoc,
                selector.layer_ref,
                rule_choices,
                holes,
                primitive,
                notes,
                footprint_sources=footprint_sources,
                hole_diameter_nm=(counterhole_reach or {}).get(
                    (id(primitive), selector.layer_ref)
                ),
            )
        except (PcbResolvedInputError, ValueError) as exc:
            notes.append(_plane_hole_failure(selector.layer_ref, primitive, exc))
            hole_input = None
        inputs.append((primitive_ref, primitive, notes, hole_input))
    queried = [
        item[3] for item in inputs if item[3] is not None and item[3].reach is not None
    ]
    near = dict(
        zip(
            map(id, queried),
            connections.nearby(
                [item.reach for item in queried if item.reach is not None]
            ),
            strict=True,
        )
    )
    homes = _plane_hole_homes(index, [item[3] for item in inputs])
    for primitive_ref, primitive, notes, hole_input in inputs:
        found.extend(notes)
        if hole_input is None:
            continue
        try:
            operations.extend(
                _primitive_plane_operations(
                    _PlaneHoleContext(
                        primitive_ref,
                        len(operations),
                        selector.layer_ref,
                        index,
                        sources,
                        rule_choices,
                        connections,
                        holes,
                    ),
                    primitive,
                    hole_input,
                    found,
                    near=near.get(id(hole_input)),
                    home=homes.get(id(hole_input)),
                )
            )
        except (PcbResolvedInputError, ValueError) as exc:
            found.append(_plane_hole_failure(selector.layer_ref, primitive, exc))
    return Drawn(tuple(operations), tuple(found))


@dataclass(frozen=True)
class _PlaneSplitSource:
    """A saved split plane: the net it gives the film's copper under it."""

    source: AltiumPcbPolygon
    net: object | None
    shape: BaseGeometry


def _plane_splits(
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    diagnostics: list[PcbFabDiagnostic],
) -> list[_PlaneSplitSource]:
    """The saved split planes on a layer, each less the split planes nested
    in it, as Altium's split plane leaves its child regions out."""

    splits: list[_PlaneSplitSource] = []
    for polygon in pcbdoc.polygons:
        if not _active_split_plane(polygon, layer_ref, diagnostics):
            continue
        try:
            splits.append(_plane_split(pcbdoc, layer_ref, polygon))
        except (PcbResolvedInputError, ValueError) as exc:
            # A split plane of no area is the info degenerate_geometry_skipped.
            diagnostics.append(
                _failure_diagnostic(
                    "plane_split_geometry_pending", layer_ref, polygon, exc
                )
            )
    return [_without_nested(split, splits) for split in splits]


def _active_split_plane(
    polygon: AltiumPcbPolygon,
    layer_ref: PcbLayerRef,
    diagnostics: list[PcbFabDiagnostic],
) -> bool:
    if polygon.polygon_type.casefold() != "split plane":
        return False
    try:
        on_layer = PcbLayerRef.parse(polygon.layer) == layer_ref
    except ValueError as exc:
        diagnostics.append(
            _source_diagnostic("corrupt_identity", layer_ref, polygon, str(exc))
        )
        return False
    # A shelved, keepout or outline-only definition makes no plane copper.
    return on_layer and not (
        polygon.shelved or polygon.keepout or polygon.polygon_outline
    )


def _plane_split(
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    polygon: AltiumPcbPolygon,
) -> _PlaneSplitSource:
    outer = _distinct_polygon_points(polygon.outline, polygon)
    if len(outer) < 3:
        # Altium's plane films draw nothing for it (captured in 26.10.1.6).
        raise DegenerateGeometryError(
            "A split plane of fewer than three distinct points encloses no "
            "area and draws nothing."
        )
    holes = [
        points
        for cutout in polygon.cutouts
        if len(points := _distinct_polygon_points(cutout, polygon)) >= 3
    ]
    net, diagnostic = _indexed_relationship(
        polygon.net, pcbdoc.nets, relation="net", layer_ref=layer_ref, source=polygon
    )
    if diagnostic is not None:
        raise PcbResolvedInputError(diagnostic.code, diagnostic.message)
    shape = Polygon(
        [(point.x, point.y) for point in outer],
        [[(point.x, point.y) for point in hole] for hole in holes],
    )
    return _PlaneSplitSource(polygon, net, shape if shape.is_valid else shape.buffer(0))


def _distinct_polygon_points(
    vertices: Sequence[PcbPolygonVertex],
    source: object,
) -> list[GeomPoint2D]:
    points: list[GeomPoint2D] = []
    for vertex in vertices:
        if not (math.isfinite(vertex.x_mils) and math.isfinite(vertex.y_mils)):
            raise ValueError("Split-plane coordinate must be finite.")
        point = GeomPoint2D(
            _bounded_geom_coordinate(pcb_mils_to_nm(vertex.x_mils)),
            _bounded_geom_coordinate(pcb_mils_to_nm(vertex.y_mils)),
        )
        if not points or point != points[-1]:
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return points


def _without_nested(
    split: _PlaneSplitSource, splits: list[_PlaneSplitSource]
) -> _PlaneSplitSource:
    inner = [
        other.shape
        for other in splits
        if other is not split and split.shape.contains(other.shape)
    ]
    if not inner:
        return split
    return replace(split, shape=split.shape.difference(unary_union(inner)))


def _film_areas(
    board: BaseGeometry | None,
    clears: Sequence[BaseGeometry],
    splits: list[_PlaneSplitSource],
    selector: LayerSelection,
    diagnostics: list[PcbFabDiagnostic],
) -> list[PlaneArea]:
    if board is None:
        diagnostics.append(
            replace(
                _layer_diagnostic(
                    "plane_board_profile_pending",
                    selector,
                    "Without a complete board profile the plane is cut from its "
                    "split-plane outlines.",
                ),
                severity="warning",
            )
        )
        board = unary_union([split.shape for split in splits])
    return plane_areas(
        board, clears, [PlaneSplit(split.net, split.shape) for split in splits]
    )


def _connection_index(
    board: BaseGeometry | None,
    connection_clears: Sequence[BaseGeometry] | None,
    splits: list[_PlaneSplitSource],
    selector: LayerSelection,
    index: PlaneAreaIndex,
) -> PlaneAreaIndex:
    """The areas each hole's connection is decided in: the film's, or, where
    a closed arc's whole ring clears more than its stroke (``_closed_arc_ring``),
    those of the plane less the clears that include the rings."""

    if connection_clears is None:
        return index
    return PlaneAreaIndex(_film_areas(board, connection_clears, splits, selector, []))


def _closed_arc_ring(arc: AltiumPcbArc) -> BaseGeometry | None:
    """The ring a plane-layer arc clears from the plane's connection regions
    where that is not its stroke, else None. Altium's region contour of an arc
    is its whole disk of radius ``radius + width / 2``, less the
    disk of radius ``radius - width / 2`` when that is positive, when its sweep
    is more than a half turn and its ends lie closer than its width; its band
    otherwise. Each hole connects as those regions decide, while the film
    strokes the arc. A whole turn keeps its stroke: Altium's angle
    normalisation leaves its 360 degrees at 360, so its contour is the whole
    disk less the inner one, which is its stroke."""

    if arc.signed_radius == 0 or _is_full_circle_arc(arc):
        return None
    try:
        center, radius, start, end, sweep = _arc_ends(arc)
    except ValueError:
        return None
    width = pcb_internal_to_nm(arc.width)
    if sweep <= 180.0 or math.hypot(end.x - start.x, end.y - start.y) >= width:
        return None
    middle = Point(center.x, center.y)
    outer = radius + width / 2
    ring = middle.buffer(outer, quad_segs=quarter_segments(outer))
    inner = radius - width / 2
    if inner > 0:
        ring = ring.difference(middle.buffer(inner, quad_segs=quarter_segments(inner)))
    return ring


def _extent_film_areas(
    board: BaseGeometry, clears: Sequence[BaseGeometry]
) -> list[PlaneArea]:
    """The copper of a plane on a board saved without an outline: the
    board's extent less the layer's primitives, in areas of no net, as
    Altium's film draws only the clears and the holes' antipads there."""

    copper = board.difference(unary_union(list(clears))) if clears else board
    areas = [PlaneArea(0, None, part) for part in area_parts(copper)]
    areas.sort(key=lambda area: area.shape.bounds)
    return areas


def _area_operation(
    area: PlaneArea, ordinal: int, source: object, layer_ref: PcbLayerRef
) -> PcbPlaneOperation:
    ref = f"plane.region.{ordinal}"
    return PcbPlaneOperation(
        id=ref,
        ordinal=ordinal,
        kind="region",
        polarity="add",
        region_ref=ref,
        layer_ref=layer_ref,
        geometry=_polygon_region(area.shape),
        source_object=source,
        net=area.net,
        contributors=(source,),
    )


def _regions_without(
    pcbdoc: AltiumPcbDoc, layer_ref: PcbLayerRef
) -> list[BaseGeometry]:
    """The board regions whose substack does not hold the plane: Altium's
    plane film clears them, as no plane copper is built there. Where the
    pullback runs depends on the board's mode (``_advanced_plane_edges``)."""

    context = pcbdoc.layers()
    layer_id = context.resolve(layer_ref).found
    if layer_id is None:
        return []
    found: list[BaseGeometry] = []
    for region in context.board_regions:
        if region.substack is None or context.enabled_in(layer_id, region.id):
            continue
        shape = Polygon(
            [(x * 25_400.0, y * 25_400.0) for x, y in region.outline_mils],
            [
                [(x * 25_400.0, y * 25_400.0) for x, y in hole]
                for hole in region.holes_mils
            ],
        )
        found.append(shape if shape.is_valid else shape.buffer(0))
    return found


def _plane_ring(ring: GeomRing2D) -> list[tuple[float, float]]:
    """A board outline or cutout ring as a plane film takes it: flattened,
    with every spike taken out (``spike_free_ring``, the rule the Gerber
    writers apply to every region contour). Altium's plane films neither
    stroke the pullback along a spike nor cut it. The profile film
    draws the ring as saved."""

    points = _flatten_ring(ring, CHORD_NM)
    return [points[index] for index in spike_free_ring(points)]


def _plane_board(profile: PcbProfile) -> BaseGeometry | None:
    """The board a plane film is cut from: its outline less its cutouts, or
    None without a complete profile."""

    if profile.outer is None:
        return None
    board = Polygon(_plane_ring(profile.outer.geometry))
    # A cutout ring that still crosses or touches itself cuts the area it
    # encloses, as the Rust view's polygon operations read it; GEOS refuses
    # to unite such rings as saved.
    # A cutout of no area cuts nothing.
    cutouts = [
        part
        for cutout in profile.cutouts
        if len(ring := _plane_ring(cutout.geometry)) > 2
        for part in area_parts(make_valid(Polygon(ring)))
    ]
    board = board if board.is_valid else board.buffer(0)
    return board.difference(unary_union(cutouts)) if cutouts else board


_V9_STACK_ROW_LAYER_ID = re.compile(r"V9_STACK_LAYER(\d+)_LAYERID", re.IGNORECASE)
_LEGACY_PULLBACK_LAYER = re.compile(r"PLANE(\d+)PULLBACK\.LAYER", re.IGNORECASE)


def _advanced_plane_edges(
    pcbdoc: AltiumPcbDoc,
    board: BaseGeometry,
    without: Sequence[BaseGeometry],
) -> list[list[tuple[float, float]]] | None:
    """On an Advanced Rigid-Flex board where some region's substack does not
    hold the plane, the edges the plane is pulled back from: every ring of the
    board less those regions, the edges it shares with them included, not the
    edges between regions that hold it. None otherwise: the plane is pulled
    back from the board outline and cutouts, which on a Standard board holds
    across regions without the plane too."""

    if not without or pcbdoc.board is None or not pcbdoc.board.rigid_flex_advanced:
        return None
    # The board's rings are planar: each coordinate is an (x, y) pair.
    return [
        cast("list[tuple[float, float]]", list(ring.coords))
        for part in area_parts(board.difference(unary_union(without)))
        for ring in (part.exterior, *part.interiors)
    ]


def _pullback_clears(
    pcbdoc: AltiumPcbDoc,
    profile: PcbProfile,
    layer: PcbContextLayer,
    diagnostics: list[PcbFabDiagnostic],
    *,
    edges: list[list[tuple[float, float]]] | None = None,
) -> list[BaseGeometry]:
    """The pullback as Altium's plane films draw it: the board outline and
    each cutout, or the given ``edges``, stroked along its centreline with a
    round aperture twice the plane's pullback, lines and true arcs: saved
    outline primitives thinned to 2 mil still draw at 40 mil for a 20 mil
    pullback, and board cutouts and notches are stroked too."""

    try:
        pullback = _plane_pullback(pcbdoc, layer)
    except PcbResolvedInputError as exc:
        diagnostics.append(
            PcbFabDiagnostic(
                code=exc.code,
                severity="error",
                message=f"Plane pullback: {exc}",
                layer_ref=layer.ref,
            )
        )
        return []
    if pullback is None:
        # Altium pulls a plane whose board saves no pullback back 20 mil, a
        # new plane's pullback in its stack.
        diagnostics.append(
            PcbFabDiagnostic(
                code="plane_pullback_defaulted",
                severity="warning",
                message="Neither the plane's stack row nor Board6 saves its "
                "pullback; it is pulled back 20 mil, as Altium draws it.",
                layer_ref=layer.ref,
            )
        )
        pullback = _DEFAULT_PLANE_PULLBACK
    radius = pcb_internal_to_nm(pullback)
    if radius <= 0 or profile.outer is None:
        return []
    if edges is None:
        rings = [
            profile.outer.geometry,
            *(cutout.geometry for cutout in profile.cutouts),
        ]
        edges = [points for ring in rings if len(points := _plane_ring(ring)) > 2]
    return [
        LinearRing(points).buffer(radius, quad_segs=quarter_segments(radius))
        for points in edges
    ]


def _plane_pullback(pcbdoc: AltiumPcbDoc, layer: PcbContextLayer) -> int | None:
    """A plane's pullback from the board edge, source units: its V7 stack
    row's ``PULLBACKDISTANCE``, else the legacy Board6 ``PLANE<n>PULLBACK``
    whose ``PLANE<n>PULLBACK.LAYER`` names the plane (K20 saves PLANE2's
    20 mil as ``PLANE1PULLBACK``), else ``PLANE<n>PULLBACK`` of its own number
    when no ``.LAYER`` key is saved for it. None when the board saves none."""

    board = pcbdoc.board
    record = board.raw_record if board is not None else None
    if not record:
        return None
    text = _v9_row_pullback(record, layer) or _legacy_plane_pullback(record, layer)
    if not text:
        return None
    return _rule_length_source_units(text, "Board6", "PULLBACK")


def _v9_row_pullback(record: Mapping[str, object], layer: PcbContextLayer) -> str:
    saved_id = layer.ref.v7_saved_layer_id
    if saved_id is None:
        return ""
    wanted = str(saved_id)
    for key, value in record.items():
        match = _V9_STACK_ROW_LAYER_ID.fullmatch(str(key).strip())
        if match is not None and str(value).strip() == wanted:
            return str(record.get(f"V9_STACK_LAYER{match[1]}_PULLBACKDISTANCE", ""))
    return ""


def _legacy_plane_pullback(record: Mapping[str, object], layer: PcbContextLayer) -> str:
    token = layer.ref.token
    for key, value in record.items():
        match = _LEGACY_PULLBACK_LAYER.fullmatch(str(key).strip())
        if match is not None and str(value).strip().upper() == token:
            return str(record.get(f"PLANE{match[1]}PULLBACK", ""))
    own = re.fullmatch(r"PLANE(\d+)", token)
    if own is None or f"PLANE{own[1]}PULLBACK.LAYER" in record:
        return ""
    return str(record.get(f"PLANE{own[1]}PULLBACK", ""))


# A new plane's pullback in Altium's stack, 20 mil (source units).
_DEFAULT_PLANE_PULLBACK = 200_000


# The polygon index Altium saves on a plane layer's plane outline primitives:
# the tracks and arcs along the board edge, twice the pullback wide, that its
# films draw as the pullback.
_PLANE_OUTLINE_POLYGON_INDEX = 0xFFFE


def _plane_primitive_clear(
    source: object, layer_ref: PcbLayerRef, layer_stack: PcbLayerContext
) -> BaseGeometry | None:
    """A plane-layer primitive as the copper its film clears: tracks and arcs
    (split lines and plane outline primitives), fills, copper and
    polygon-cutout regions, and pads placed on the plane layer at their own
    size (``_primitive_area``). Keepouts
    clear nothing, from the film or the connection
    regions; board cutouts are the profile's."""

    if getattr(source, "is_keepout", False):
        return None
    return _primitive_area(source, layer_ref, layer_stack)


def _primitive_area(
    source: object, layer_ref: PcbLayerRef, layer_stack: PcbLayerContext
) -> BaseGeometry | None:
    """A copper-layer primitive's own area, a keepout's included: a track's
    or arc's stroke, a fill, a copper or polygon-cutout region, or a pad on
    the layer at its own size; None for any other."""

    if isinstance(source, (AltiumPcbTrack, AltiumPcbArc)):
        return _placed_area_shape(_route_geometry(source), GeomAffine2D.identity())
    if isinstance(source, AltiumPcbFill):
        return _placed_area_shape(*_fill_geometry(source))
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        geometry = _plane_region_clear(source)
        return (
            None
            if geometry is None
            else _placed_area_shape(geometry, GeomAffine2D.identity())
        )
    if isinstance(source, AltiumPcbPad):
        return _placed_area_shape(
            *_direct_pad_geometry(source, 0, layer_stack, layer_ref)
        )
    return None


def _plane_region_clear(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
) -> GeomPlanarRegion | None:
    kind = source.region_kind if isinstance(source, AltiumPcbRegion) else source.kind
    if source.is_polygon_outline or kind not in {
        PcbRegionKind.COPPER,
        PcbRegionKind.POLYGON_CUTOUT,
    }:
        return None
    if isinstance(source, AltiumPcbRegion):
        return _classic_region_geometry(source)
    return GeomPlanarRegion(
        outer=_shape_region_outline_ring(
            source.outline, arc_ingress_error_nm=_ARC_INGRESS_ERROR_NM
        ),
        holes=_line_hole_rings(source.holes),
    )


def _placed_area_shape(geometry: object, transform: GeomAffine2D) -> BaseGeometry:
    """A placed analytic area or swept path as a shapely area within 100 nm."""

    if isinstance(geometry, GeomSweptPath2D):
        return stroke_polygon(*segments_from_path(geometry, transform))
    return shape_polygon(shape_from_geometry(geometry, transform))


def _plane_primitives(
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    layer_stack: PcbLayerContext,
    span_of: _SpanOf | None = None,
) -> Iterator[tuple[str, AltiumPcbPad | AltiumPcbVia]]:
    """Every drilled pad and via whose copper reaches the plane layer; each
    via's span from ``span_of`` (``resolve_via_copper_span``), a view's that
    keeps its vias' spans for every plane."""

    for ordinal, pad in enumerate(pcbdoc.pads):
        if int(pad.layer) == int(PcbLayer.MULTI_LAYER) and pad.hole_size > 0:
            yield f"plane.pad.{ordinal}", pad
    for ordinal, via in enumerate(pcbdoc.vias):
        if via.hole_size > 0 and _via_reaches_layer(
            via, layer_ref, layer_stack, span_of
        ):
            yield f"plane.via.{ordinal}", via


def _via_reaches_layer(
    via: AltiumPcbVia,
    layer_ref: PcbLayerRef,
    layer_stack: PcbLayerContext,
    span_of: _SpanOf | None = None,
) -> bool:
    """Whether the via's copper span (``span_of``, else
    ``resolve_via_copper_span``) holds the layer."""

    try:
        span = (span_of or resolve_via_copper_span)(via, layer_stack)
    except PcbResolvedInputError:
        return False
    return any(layer.ref == layer_ref for layer in span)


_SpanOf: TypeAlias = Callable[
    [AltiumPcbVia, PcbLayerContext], tuple[PcbContextLayer, ...]
]


class _ViaSpans:
    """A view's vias' copper spans (``resolve_via_copper_span``) in its own
    stack, each found once for the view's revision. A span asked in another
    stack is found as asked, and a span that cannot be found is not kept, so
    it fails again as it did."""

    def __init__(self, stack: PcbLayerContext) -> None:
        self._stack = stack
        self._spans: dict[int, tuple[PcbContextLayer, ...]] = {}

    def __call__(
        self, via: AltiumPcbVia, stack: PcbLayerContext
    ) -> tuple[PcbContextLayer, ...]:
        if stack is not self._stack:
            return resolve_via_copper_span(via, stack)
        span = self._spans.get(id(via))
        if span is None:
            span = self._spans[id(via)] = resolve_via_copper_span(via, stack)
        return span


@dataclass
class _PlaneHoleCache:
    """A view's holes' plane-independent pieces, kept for every plane film
    it draws, by the hole's record: its placed outline (by the counterhole
    diameter that reaches the plane) and that outline's reach by each
    clearance. Each via's copper span is the view's (``_ViaSpans``)."""

    shapes: dict[tuple[int, float | None], BaseGeometry] = field(default_factory=dict)
    reaches: dict[tuple[int, float | None, float], BaseGeometry] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class _PlaneHoleContext:
    """Where a hole's plane operations go: its ref, first ordinal, layer and
    the film's areas with their split-plane sources, and the holes' plane
    rule choices."""

    primitive_ref: str
    start_ordinal: int
    layer_ref: PcbLayerRef
    index: PlaneAreaIndex
    sources: tuple[object, ...]
    rule_choices: dict[int, _PlaneRuleChoice]
    # The areas each hole's connection is decided in (``_connection_index``).
    connections: PlaneAreaIndex
    holes: _PlaneHoleCache


@dataclass(frozen=True)
class _PlaneHoleInput:
    """What a hole's plane operations start from: its net and component, the
    plane rules that win for it, and its outline with its reach (None for a
    hole of no net, which connects to nothing)."""

    net: object | None
    component: object | None
    rules: _PlaneRules
    hole: BaseGeometry
    clearance: float
    reach: BaseGeometry | None
    hole_diameter_nm: float | None


def _plane_hole_input(
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    rule_choices: dict[int, _PlaneRuleChoice],
    holes: _PlaneHoleCache,
    primitive: AltiumPcbPad | AltiumPcbVia,
    diagnostics: list[PcbFabDiagnostic],
    *,
    footprint_sources: frozenset[int] | None = None,
    hole_diameter_nm: float | None = None,
) -> _PlaneHoleInput:
    """A hole's net, rules, outline and reach on the plane layer, each rule's
    notes added to ``diagnostics``; the outline and reach come from ``_holes``
    when another plane has made them."""

    net, component, diagnostic = _source_relationships(
        primitive, pcbdoc, layer_ref, footprint_sources=footprint_sources
    )
    if diagnostic is not None:
        raise PcbResolvedInputError(diagnostic.code, diagnostic.message)
    rules = _plane_rules(
        _hole_plane_rule_choice(pcbdoc, primitive, (net, component), rule_choices),
        primitive,
        layer_ref,
        diagnostics,
    )
    key = (id(primitive), hole_diameter_nm)
    hole = holes.shapes.get(key)
    if hole is None:
        hole = holes.shapes[key] = _placed_area_shape(
            *_hole_void(primitive, 0, hole_diameter_nm)
        )
    clearance = float(pcb_internal_to_nm(rules.clearance))
    reach = None
    if net is not None:
        reach = holes.reaches.get((*key, clearance))
        if reach is None:
            reach = holes.reaches[(*key, clearance)] = hole_reach(hole, clearance)
    return _PlaneHoleInput(
        net, component, rules, hole, clearance, reach, hole_diameter_nm
    )


def _plane_hole_failure(
    layer_ref: PcbLayerRef, primitive: object, exc: Exception
) -> PcbFabDiagnostic:
    """The note of a hole whose plane operations cannot be made."""

    return _source_diagnostic(
        getattr(exc, "code", "plane_geometry_invalid"), layer_ref, primitive, str(exc)
    )


def _primitive_plane_operations(
    context: _PlaneHoleContext,
    primitive: AltiumPcbPad | AltiumPcbVia,
    hole_input: _PlaneHoleInput,
    diagnostics: list[PcbFabDiagnostic],
    *,
    near: Sequence[int] | None = None,
    home: int | None = None,
) -> tuple[PcbPlaneOperation, ...]:
    """A hole's flash on the plane film: the PlaneConnect style when it
    connects to an area of its own net, else an antipad; a straddling hole's
    antipad is round. The rule and the connection are decided apart; ``near``
    is the areas its reach meets and ``home`` the area under its centre when
    the film has queried them (``_plane_hole_homes``)."""

    net, component, rules = hole_input.net, hole_input.component, hole_input.rules
    hole, hole_diameter_nm = hole_input.hole, hole_input.hole_diameter_nm
    connection = context.connections.connection(
        PlaneHole(hole, net, hole_input.clearance, hole_input.reach), near
    )
    home = _plane_hole_home(context, connection.area, hole, home)
    recipe = _PlaneRecipe(
        primitive=primitive,
        primitive_ref=context.primitive_ref,
        start_ordinal=context.start_ordinal,
        layer_ref=context.layer_ref,
        region_ref=f"plane.region.{home}",
        region_source=context.sources[home],
        net=net,
        component=component,
        rules=rules,
        hole_diameter_nm=hole_diameter_nm,
    )
    if connection.straddling:
        return (_straddle_antipad_operation(recipe),)
    style = rules.connect_style if connection.area is not None else "noconnect"
    if style == "direct":
        return ()
    if style == "relief":
        return _relief_operations(recipe, diagnostics)
    return (_antipad_operation(recipe),)


def _plane_hole_home(
    context: _PlaneHoleContext,
    area: int | None,
    hole: BaseGeometry,
    centred: int | None = None,
) -> int:
    """The film area a hole's operations belong to: the one holding the area
    it connects to, else the one under its centre (``centred`` where the
    film has found it, ``_plane_hole_homes``). Each connection area lies
    inside one film area, since its clears hold the film's
    (``_connection_index``)."""

    if area is None:
        if centred is not None:
            return centred
        return context.index.home((hole.centroid.x, hole.centroid.y))
    if context.connections is context.index:
        return area
    return context.index.home(context.connections.inside(area))


def _plane_hole_homes(
    index: PlaneAreaIndex, inputs: Sequence[_PlaneHoleInput | None]
) -> dict[int, int]:
    """The film area under each hole's centre, by its input's ``id``, in
    one query of the areas (``PlaneAreaIndex.homes``): what
    ``_plane_hole_home`` takes for a hole that connects to no area. A hole
    whose centre is no finite point is left to ``_plane_hole_home``."""

    holes = [item for item in inputs if item is not None]
    if not holes:
        return {}
    centres = shapely.centroid([item.hole for item in holes])
    finite = np.isfinite(shapely.get_x(centres)) & np.isfinite(shapely.get_y(centres))
    kept = np.flatnonzero(finite).tolist()
    found = index.homes(centres[finite].tolist())
    return {id(holes[at]): home for at, home in zip(kept, found, strict=True)}


@dataclass(frozen=True)
class _PlaneRules:
    """The PlaneConnect and PlaneClearance values that win for one object, in
    source units, and the rules they come from."""

    connect_style: Literal["relief", "direct", "noconnect"]
    clearance: int
    expansion: int
    air_gap: int
    conductor_width: int
    entries: int
    contributors: tuple[object, ...]


@dataclass(frozen=True)
class _PlaneRecipe:
    primitive: AltiumPcbPad | AltiumPcbVia
    primitive_ref: str
    start_ordinal: int
    layer_ref: PcbLayerRef
    region_ref: str
    region_source: object
    net: object | None
    component: object | None
    rules: _PlaneRules
    # A pad's counterhole diameter where it reaches the plane (nm), its hole
    # there (``counterhole_reach_diameters``).
    hole_diameter_nm: float | None = None


# Altium's plane rule values when no rule takes the object: PlaneClearance
# 20 mil; PlaneConnect NoConnect, so the hole gets an antipad,
# with the getters' 20 mil expansion, 10 mil air gap and conductors and 4
# entries; source units.
_DEFAULT_PLANE_CLEARANCE = 200_000
_NO_RULE_PLANE_CONNECT = ("noconnect", 200_000, 100_000, 100_000, 4)


@dataclass(frozen=True)
class _PlaneRuleChoice:
    """The PlaneClearance and PlaneConnect rules one pad or via takes, the
    rules passed over choosing them, and the rules whose pair reach is
    unshown."""

    clearance: AltiumPcbRule | None
    connect: AltiumPcbRule | None
    skipped: tuple[PcbRuleResolutionError, ...]
    # (rule kind, rule) for each rule of the two kinds that scopes a
    # differential pair where no capture shows its reach on this object
    # (``differential_pair_reach_unshown``).
    reach_unshown: tuple[tuple[str, AltiumPcbRule], ...]


def _hole_plane_rule_choice(
    pcbdoc: AltiumPcbDoc,
    primitive: AltiumPcbPad | AltiumPcbVia,
    owners: tuple[object | None, object | None],
    choices: dict[int, _PlaneRuleChoice],
) -> _PlaneRuleChoice:
    """The plane rules for a hole: one-object rules on the pad or via
    (``owners`` its net and component), each the first rule in priority order
    whose first scope takes it. No plane enters the query, so ``InNet``
    tests the hole's net, and NETSCOPE and LAYERKIND never restrict them
    (the Rules6 record notes, "Rule scopes"): the choice is made
    once and kept in ``choices`` for every plane the hole passes."""

    choice = choices.get(id(primitive))
    if choice is not None:
        return choice
    query = _plane_hole_query(primitive, *owners, pcbdoc)
    skipped: list[PcbRuleResolutionError] = []
    clearance_rule = select_manufacturing_rule(
        pcbdoc.rules, rule_kind="PlaneClearance", query=query, skipped=skipped
    )
    connect_rule = select_manufacturing_rule(
        pcbdoc.rules, rule_kind="PlaneConnect", query=query, skipped=skipped
    )
    reach_unshown = tuple(
        (kind, rule)
        for kind in ("PlaneClearance", "PlaneConnect")
        for rule in differential_pair_reach_unshown(pcbdoc.rules, kind, query)
    )
    choice = _PlaneRuleChoice(
        clearance_rule, connect_rule, tuple(skipped), reach_unshown
    )
    choices[id(primitive)] = choice
    return choice


def _plane_rules(
    choice: _PlaneRuleChoice,
    primitive: AltiumPcbPad | AltiumPcbVia,
    layer_ref: PcbLayerRef,
    diagnostics: list[PcbFabDiagnostic],
) -> _PlaneRules:
    """The PlaneClearance and PlaneConnect values a hole takes on a plane
    layer from its rule choice (``_hole_plane_rule_choice``), each rule
    passed over, and each whose differential pair reach no capture shows,
    a warning on that layer."""

    clearance_rule, connect_rule = choice.clearance, choice.connect
    for kind, rule in choice.reach_unshown:
        diagnostics.append(
            replace(
                _source_diagnostic(
                    "differential_pair_reach_unshown",
                    layer_ref,
                    primitive,
                    f"{kind} rule {rule.name!r} scopes a differential pair; "
                    "no capture shows its reach on this object, which is "
                    "taken to have no pair.",
                ),
                severity="warning",
            )
        )
    for error in choice.skipped:
        diagnostics.append(
            replace(
                _source_diagnostic(
                    "rule_scope_unevaluated",
                    layer_ref,
                    primitive,
                    f"{error.detail} ({error.code}); the next rule that applies "
                    "decides it.",
                ),
                severity="warning",
            )
        )
    clearance = (
        _rule_length_source_units(
            clearance_rule.clearance, clearance_rule.name, "CLEARANCE"
        )
        if isinstance(clearance_rule, AltiumPlaneClearanceRule)
        else _DEFAULT_PLANE_CLEARANCE
    )
    if not isinstance(connect_rule, AltiumPlaneConnectRule):
        style, expansion, air_gap, width, entries = _NO_RULE_PLANE_CONNECT
        return _PlaneRules(
            style,
            clearance,
            expansion,
            air_gap,
            width,
            entries,
            _present(clearance_rule),
        )
    settings = _plane_connect_settings(connect_rule, primitive)
    return _PlaneRules(
        connect_style=_plane_connect_style(settings["connect_style"]),
        clearance=clearance,
        expansion=_rule_length_source_units(
            settings["relief_expansion"], connect_rule.name, "RELIEFEXPANSION"
        ),
        air_gap=_rule_length_source_units(
            settings["relief_air_gap"], connect_rule.name, "RELIEFAIRGAP"
        ),
        conductor_width=_rule_length_source_units(
            settings["relief_conductor_width"],
            connect_rule.name,
            "RELIEFCONDUCTORWIDTH",
        ),
        entries=int(settings["relief_entries"] or 4),
        contributors=(*_present(clearance_rule), connect_rule),
    )


def _present(rule: AltiumPcbRule | None) -> tuple[object, ...]:
    return () if rule is None else (rule,)


def _plane_hole_query(
    primitive: AltiumPcbPad | AltiumPcbVia,
    net: object | None,
    component: object | None,
    pcbdoc: AltiumPcbDoc,
) -> ManufacturingRuleQuery:
    """The pad or via of a hole through a plane as a rule object."""

    return _manufacturing_rule_query(
        primitive,
        object_kind="via" if isinstance(primitive, AltiumPcbVia) else "pad",
        ownership=_ownership(net, component, pcbdoc),
    )


def _ownership(
    net: object | None, component: object | None, pcbdoc: AltiumPcbDoc
) -> RuleObjectOwnership:
    """An object's net and component, its net's differential pair, and the
    board's pad classes and unit."""

    name = getattr(net, "name", None)
    pairs = _differential_pair_index(pcbdoc)
    facts = pairs.get(name) if isinstance(name, str) else None
    xsignals = _xsignal_index(pcbdoc)
    xs_facts = xsignals.get(name.strip().upper()) if isinstance(name, str) else None
    board = getattr(pcbdoc, "board", None)
    origin_mils = (
        (float(getattr(board, "origin_x", 0.0)), float(getattr(board, "origin_y", 0.0)))
        if board is not None
        else (0.0, 0.0)
    )
    return RuleObjectOwnership(
        net,
        component,
        facts if facts is not None else DifferentialPairFacts(None),
        net_classes=_net_classes(name if isinstance(name, str) else None, pcbdoc),
        pad_classes=_class_index(pcbdoc, PcbNetClassKind.PAD),
        board_unit=_BOARD_UNITS.get(getattr(board, "display_unit", None)),
        board_origin_mils=origin_mils,
        xsignal=xs_facts if xs_facts is not None else XSignalFacts(),
    )


_XSIGNAL_INDEXES: WeakKeyDictionary[
    AltiumPcbDoc, tuple[tuple[int, int, int, int], dict[str, XSignalFacts]]
] = WeakKeyDictionary()


def _pad_pin_to_net_map(pcbdoc: AltiumPcbDoc) -> dict[str, str]:
    net_by_index = {
        idx: net.name.strip()
        for idx, net in enumerate(pcbdoc.nets)
        if getattr(net, "name", "").strip()
    }
    comp_by_index = {
        idx: comp.designator.strip()
        for idx, comp in enumerate(pcbdoc.components)
        if getattr(comp, "designator", "").strip()
    }
    pad_to_net: dict[str, str] = {}
    for pad in pcbdoc.pads:
        net_idx = pad.net_index
        comp_idx = pad.component_index
        if net_idx is None or comp_idx is None:
            continue
        net_name = net_by_index.get(net_idx)
        comp_name = comp_by_index.get(comp_idx)
        if net_name and comp_name:
            pad_to_net.setdefault(
                f"{comp_name}-{pad.designator.strip()}".upper(), net_name
            )
    return pad_to_net


def _xsignals_by_net_key(pcbdoc: AltiumPcbDoc) -> dict[str, list[str]]:
    if not pcbdoc.xsignals:
        return {}
    pad_to_net = _pad_pin_to_net_map(pcbdoc)
    by_net: dict[str, list[str]] = {}
    for xs in pcbdoc.xsignals:
        xs_name = xs.name.strip()
        if not xs_name:
            continue
        seen: set[str] = set()
        for pin in xs.pins:
            net_name = pad_to_net.get(pin.strip().upper())
            if net_name:
                key = net_name.upper()
                if key not in seen:
                    seen.add(key)
                    by_net.setdefault(key, []).append(xs_name)
    return by_net


def _xnets_by_net_key(pcbdoc: AltiumPcbDoc) -> dict[str, list[str]]:
    by_net: dict[str, list[str]] = {}
    for cls in pcbdoc.xnet_classes:
        if int(cls.kind) != int(PcbNetClassKind.XNET):
            continue
        cls_name = cls.name.strip()
        if not cls_name:
            continue
        for member in cls.members:
            key = member.strip().upper()
            if key:
                by_net.setdefault(key, []).append(cls_name)
    return by_net


def _matching_signal_class_names(
    classes: Sequence[AltiumPcbNetClass],
    kind: PcbNetClassKind,
    members: tuple[str, ...],
) -> tuple[str, ...]:
    if not members:
        return ()
    folded = {m.upper() for m in members}
    matched: list[str] = []
    seen: set[str] = set()
    for cls in classes:
        if int(cls.kind) != int(kind):
            continue
        name = cls.name.strip()
        key = name.upper()
        if not name or key in seen:
            continue
        if cls.super_class or any(m.strip().upper() in folded for m in cls.members):
            seen.add(key)
            matched.append(name)
    return tuple(matched)


def _xsignal_index(pcbdoc: AltiumPcbDoc) -> dict[str, XSignalFacts]:
    """Map upper-cased net name to its xSignal and xNet class memberships."""
    sig = (
        len(pcbdoc.xsignals),
        len(pcbdoc.xsignal_classes),
        len(pcbdoc.xnet_classes),
        len(pcbdoc.pads),
    )
    cached = _XSIGNAL_INDEXES.get(pcbdoc)
    if cached is not None and cached[0] == sig:
        return cached[1]
    if not pcbdoc.xsignals and not pcbdoc.xnet_classes:
        result: dict[str, XSignalFacts] = {}
        _XSIGNAL_INDEXES[pcbdoc] = (sig, result)
        return result
    xs_by_net = _xsignals_by_net_key(pcbdoc)
    xnet_by_net = _xnets_by_net_key(pcbdoc)
    result = {}
    for key in set(xs_by_net) | set(xnet_by_net):
        xs_names = tuple(xs_by_net.get(key, ()))
        xn_names = tuple(xnet_by_net.get(key, ()))
        result[key] = XSignalFacts(
            xsignal_names=xs_names,
            xsignal_class_names=_matching_signal_class_names(
                pcbdoc.xsignal_classes, PcbNetClassKind.SIGNAL, xs_names
            ),
            xnet_names=xn_names,
            xnet_class_names=_matching_signal_class_names(
                pcbdoc.xnet_classes, PcbNetClassKind.XNET_CLASS, xn_names
            ),
        )
    _XSIGNAL_INDEXES[pcbdoc] = (sig, result)
    return result


# Board6 DISPLAYUNIT, the board's display unit: 0 metric, 1 imperial.
_BOARD_UNITS: dict[object, ManufacturingRuleBoardUnit] = {0: "metric", 1: "imperial"}


_DIFFERENTIAL_PAIR_INDEXES: WeakKeyDictionary[
    AltiumPcbDoc, tuple[tuple[int, ...], dict[str, DifferentialPairFacts]]
] = WeakKeyDictionary()


def _differential_pair_index(pcbdoc: AltiumPcbDoc) -> dict[str, DifferentialPairFacts]:
    """``{net name: its differential pair}``, kept while the board's pair
    and class lists are the same lists of the same lengths.

    A net's pair is the first ``DifferentialPairs6`` pair naming it as its
    positive or negative net. The pair's classes are the differential pair
    classes (``Classes6`` ``KIND=6``) that hold it: a superclass
    (``SUPERCLASS=TRUE``, ``All Differential Pairs``) holds every pair, an
    ordinary class the pairs its members name, folding A to Z.
    """

    pairs, classes = pcbdoc.differential_pairs, pcbdoc.net_classes
    signature = (id(pairs), len(pairs), id(classes), len(classes))
    cached = _DIFFERENTIAL_PAIR_INDEXES.get(pcbdoc)
    if cached is not None and cached[0] == signature:
        return cached[1]
    pair_classes = [
        pcb_class
        for pcb_class in classes
        if int(pcb_class.kind) == int(PcbNetClassKind.DIFF_PAIR)
    ]
    index: dict[str, DifferentialPairFacts] = {}
    for pair in pairs:
        facts = DifferentialPairFacts(
            pair.name, _pair_class_names(pair.name, pair_classes)
        )
        for net_name in (pair.positive_net_name, pair.negative_net_name):
            if net_name:
                index.setdefault(net_name, facts)
    _DIFFERENTIAL_PAIR_INDEXES[pcbdoc] = (signature, index)
    return index


def _pair_class_names(
    pair_name: str, pair_classes: Sequence[AltiumPcbNetClass]
) -> tuple[str, ...]:
    folded = _ascii_fold(pair_name)
    return tuple(
        pcb_class.name
        for pcb_class in pair_classes
        if _is_superclass(pcb_class)
        or folded in {_ascii_fold(member) for member in pcb_class.members}
    )


def _is_superclass(pcb_class: AltiumPcbNetClass) -> bool:
    return pcb_class.super_class


def _rule_ownership(
    primitive: AltiumPcbPad | AltiumPcbVia, pcbdoc: AltiumPcbDoc
) -> RuleObjectOwnership | None:
    """The net and component a pad or via names, unknown when it names a
    record the board does not have."""

    net, component, diagnostic = _source_relationships(primitive, pcbdoc, None)
    return None if diagnostic is not None else _ownership(net, component, pcbdoc)


def pad_rule_mask_caches_on_board(
    pad: AltiumPcbPad, board: AltiumPcbDoc
) -> PadRuleMaskCaches:
    """The mask cache a Rule-mode pad of ``board`` saves, as Altium saves it:
    its winning mask rules' values for the pad's net and component.

    ``board`` is the document or any object with its ``rules``, ``nets``,
    ``components``, ``differential_pairs`` and ``net_classes`` (the
    ``PcbDocBuilder`` passes its own)."""

    return pad_rule_mask_caches(pad, board.rules, ownership=_rule_ownership(pad, board))


_PLANE_CONNECT_FIELDS = (
    "connect_style",
    "relief_expansion",
    "relief_air_gap",
    "relief_conductor_width",
    "relief_entries",
)


def _plane_connect_settings(
    rule: AltiumPlaneConnectRule, primitive: AltiumPcbPad | AltiumPcbVia
) -> dict[str, str]:
    """A PlaneConnect rule's settings for a pad or a via: its PAD. or VIA.
    fields where saved, else its DEFAULT ones (Altium keeps a PAD and a VIA
    block, and picks the VIA block for a via and the PAD block otherwise)."""

    kind = "VIA" if isinstance(primitive, AltiumPcbVia) else "PAD"
    default = rule.connect_settings.get("DEFAULT")
    specific = rule.connect_settings.get(kind)
    settings: dict[str, str] = {}
    for name in _PLANE_CONNECT_FIELDS:
        value = str(getattr(specific, name, "") or "") if specific else ""
        settings[name] = value or str(getattr(default, name, "") or "")
    return settings


def _plane_connect_style(value: str) -> Literal["relief", "direct", "noconnect"]:
    """Altium's reading of a saved connect style (the Rules6 record notes,
    "Connect rules"): ``DIRECT`` and ``RELIEF`` upper-cased, any other text
    no connection; an absent key keeps the created rule's Relief."""

    normalized = value.strip().upper()
    if normalized == "DIRECT":
        return "direct"
    if normalized in {"RELIEF", ""}:
        return "relief"
    return "noconnect"


def _hole_void(
    primitive: AltiumPcbPad | AltiumPcbVia,
    distance: int,
    diameter_nm: float | None = None,
) -> tuple[GeomArea2D, GeomAffine2D]:
    """The hole as drilled (``_pad_hole_geometry``) grown by ``distance``
    (source units) on every side: a disk, a slot's capsule or a rectangle. A
    round hole is ``diameter_nm`` across where a counterhole wider than it
    reaches the layer."""

    if isinstance(primitive, AltiumPcbPad):
        hole, placement = _pad_hole_geometry(primitive)
        if (
            diameter_nm is not None
            and isinstance(hole, GeomDisk2D)
            and diameter_nm / 2 > hole.radius
        ):
            hole = GeomDisk2D(center=hole.center, radius=int(round(diameter_nm / 2)))
    else:
        hole = GeomDisk2D(
            center=Coordinate2D(
                pcb_internal_to_nm(primitive.x), pcb_internal_to_nm(primitive.y)
            ),
            radius=_diameter_radius_nm(int(primitive.hole_size)),
        )
        placement = GeomAffine2D.identity()
    grow = pcb_internal_to_nm(distance)
    if isinstance(hole, GeomDisk2D):
        return GeomDisk2D(center=hole.center, radius=hole.radius + grow), placement
    if isinstance(hole, GeomCapsule2D):
        return (
            GeomCapsule2D(
                center=hole.center,
                length=hole.length + 2 * grow,
                width=hole.width + 2 * grow,
            ),
            placement,
        )
    if isinstance(hole, GeomRectangle2D):
        return (
            GeomRectangle2D(
                center=hole.center,
                width=hole.width + 2 * grow,
                height=hole.height + 2 * grow,
            ),
            placement,
        )
    raise ValueError("Plane void needs a round, slot or rectangular hole.")


def _antipad_operation(recipe: _PlaneRecipe) -> PcbPlaneOperation:
    """NoConnect: the hole grown by its PlaneClearance on every side, as the
    data model sizes it: round, a slot's capsule
    or a square hole's rectangle."""

    geometry, placement = _hole_void(
        recipe.primitive, recipe.rules.clearance, recipe.hole_diameter_nm
    )
    return _plane_operation(
        recipe, "antipad", "subtract", geometry, placement, 0, "antipad"
    )


def _straddle_antipad_operation(recipe: _PlaneRecipe) -> PcbPlaneOperation:
    """A straddling hole's antipad: round, its hole's X and Y sizes plus twice
    its PlaneClearance, as Altium sizes it, so a slot's is a capsule and a
    square hole's a disk."""

    primitive = recipe.primitive
    if isinstance(primitive, AltiumPcbPad) and primitive.hole_shape == 2:
        return _antipad_operation(recipe)
    hole, placement = _hole_void(primitive, 0, recipe.hole_diameter_nm)
    if not isinstance(hole, (GeomDisk2D, GeomRectangle2D)):
        raise ValueError("A straddling antipad needs a round or square hole.")
    center = placement.apply_to_point(hole.center)
    radius = (
        hole.radius
        if isinstance(hole, GeomDisk2D)
        else _diameter_radius_nm(int(primitive.hole_size))
    )
    disk = GeomDisk2D(
        center=center,
        radius=radius + pcb_internal_to_nm(recipe.rules.clearance),
    )
    return _plane_operation(
        recipe,
        "antipad",
        "subtract",
        disk,
        GeomAffine2D.identity(),
        0,
        "antipad",
    )


def _relief_operations(
    recipe: _PlaneRecipe, diagnostics: list[PcbFabDiagnostic]
) -> tuple[PcbPlaneOperation, ...]:
    """Relief: a void of the hole grown by expansion + air gap, the core of
    the hole grown by the expansion inside it, and the PlaneConnect rule's
    conductors across the gap, as Altium's Gerber relief flashes draw them:

    - a round hole (``THD``): four entries are two conductors through the
      centre at 45 and 135 degrees, two entries one at 45 degrees;
    - a slot (``THOVAL``): each conductor leaves a cap centre at 45 degrees to
      the slot's axis, outward: four entries from the back cap at axis + 225
      and + 135 and from the front cap at axis + 45 and - 45 degrees, two
      entries the first two (axis + 225 and + 45);
    - a square hole (``THSQ``): the conductors run along the void's
      diagonals, at the hole's rotation + 45 and + 135 degrees, one at + 45
      for two entries.

    Any count but four draws as two entries, as Altium draws 1, 3, 5 and 6;
    a count outside 1 to 6 does so with a warning.
    """

    rules = recipe.rules
    void, placement = _hole_void(
        recipe.primitive, rules.expansion + rules.air_gap, recipe.hole_diameter_nm
    )
    core, _ = _hole_void(recipe.primitive, rules.expansion, recipe.hole_diameter_nm)
    spokes, shape_seen = _relief_spokes(void, placement, rules)
    unconfirmed: list[tuple[str, str]] = []
    if not shape_seen:
        unconfirmed.append(
            (
                "plane_relief_shape_unconfirmed",
                "The relief of a hole that is neither round, a slot nor square "
                "follows the hole's shape, a rule not yet confirmed.",
            )
        )
    if not _CAPTURED_RELIEF_ENTRIES[0] <= rules.entries <= _CAPTURED_RELIEF_ENTRIES[1]:
        unconfirmed.append(
            (
                "plane_relief_entries_unconfirmed",
                f"A relief of {rules.entries} entries is drawn as two entries, "
                "as Altium draws every count from 1 to 6 but 4; no capture "
                "shows this count.",
            )
        )
    for code, message in unconfirmed:
        diagnostics.append(
            replace(
                _source_diagnostic(code, recipe.layer_ref, recipe.primitive, message),
                severity="warning",
            )
        )
    operations = [
        _plane_operation(
            recipe, "thermal_void", "subtract", void, placement, 0, "thermal_void"
        ),
        _plane_operation(
            recipe, "thermal_core", "add", core, placement, 1, "thermal_core"
        ),
    ]
    for index, (spoke, spoke_placement) in enumerate(spokes):
        operations.append(
            _plane_operation(
                recipe,
                "thermal_spoke",
                "add",
                spoke,
                spoke_placement,
                2 + index,
                f"thermal_spoke.{index}",
            )
        )
    return tuple(operations)


# The relief entry counts Altium's plane films are captured for: 4 draws four
# entries, every other count from 1 to 6 two.
_CAPTURED_RELIEF_ENTRIES = (1, 6)


def _relief_spokes(
    void: GeomArea2D, placement: GeomAffine2D, rules: _PlaneRules
) -> tuple[list[tuple[GeomSweptPath2D, GeomAffine2D]], bool]:
    """The relief's conductors in board space, and whether Altium's relief
    flash for this hole shape has been seen (a rectangular hole that is not
    square has not). Four entries draw the four entry conductors; any other
    count the two entry ones."""

    two = rules.entries != 4
    width = pcb_internal_to_nm(rules.conductor_width)
    if isinstance(void, GeomCapsule2D):
        reach = void.width / 2
        half = (void.length - void.width) / 2
        ends = _SLOT_SPOKES[:2] if two else _SLOT_SPOKES
        return [
            (
                _spoke_path(0, reach, width),
                placement.compose(
                    GeomAffine2D.translation(
                        int(round(void.center.x + side * half)), void.center.y
                    )
                ).compose(GeomAffine2D.rot_deg(angle)),
            )
            for side, angle in ends
        ], True
    if isinstance(void, GeomRectangle2D):
        reach = math.hypot(void.width, void.height) / 2
        diagonal = math.degrees(math.atan2(void.height, void.width))
        angles = (diagonal,) if two else (diagonal, 180.0 - diagonal)
        return [
            (
                _spoke_path(-reach, reach, width),
                placement.compose(
                    GeomAffine2D.translation(void.center.x, void.center.y)
                ).compose(GeomAffine2D.rot_deg(angle)),
            )
            for angle in angles
        ], void.width == void.height
    if not isinstance(void, GeomDisk2D):
        raise ValueError("A relief needs a round, slot or rectangular hole.")
    reach = void.radius
    center = placement.compose(GeomAffine2D.translation(void.center.x, void.center.y))
    return [
        (
            _spoke_path(-reach, reach, width),
            center.compose(GeomAffine2D.rot_deg(angle)),
        )
        for angle in ((45.0,) if two else (45.0, 135.0))
    ], True


# A slot relief's conductors (THOVAL): (cap, angle to the slot's axis), the
# back cap at -1 and the front cap at +1, in Altium's order; two entries are
# the first two.
_SLOT_SPOKES: tuple[tuple[int, float], ...] = (
    (-1, 225.0),
    (1, 45.0),
    (-1, 135.0),
    (1, -45.0),
)


def _spoke_path(start: float, end: float, width: int) -> GeomSweptPath2D:
    """A butt-capped conductor along x from ``start`` to ``end`` (nm)."""

    return GeomSweptPath2D(
        path=GeomPath2D(
            points=[GeomPoint2D(int(round(start)), 0), GeomPoint2D(int(round(end)), 0)],
            segs=[GeomPathSegmentLine()],
        ),
        width=width,
        cap="butt",
        join="round",
    )


def _plane_operation(
    recipe: _PlaneRecipe,
    kind: PcbPlaneOperationKind,
    polarity: PcbPlaneOperationPolarity,
    geometry: PcbPlaneOperationGeometry,
    placement: GeomAffine2D,
    offset: int,
    suffix: str,
) -> PcbPlaneOperation:
    return PcbPlaneOperation(
        id=f"{recipe.primitive_ref}.{suffix}",
        ordinal=recipe.start_ordinal + offset,
        kind=kind,
        polarity=polarity,
        region_ref=recipe.region_ref,
        layer_ref=recipe.layer_ref,
        geometry=geometry,
        source_object=recipe.primitive,
        net=recipe.net,
        component=recipe.component,
        contributors=(
            recipe.region_source,
            recipe.primitive,
            *recipe.rules.contributors,
        ),
        source_to_board=placement,
    )


def _plane_film(recipe: Drawn[PcbPlaneOperation]) -> Drawn[DrawnItem]:
    """The plane's negative film as items: each area a ``plane_region``, no
    hole cut, then each hole's flash as ``plane_clear`` items, the dark shapes
    Altium's film flashes over the areas (``_flash_items``). Every flash is
    dark, so the film clears their union: a relief keeps its core and spokes
    only where no other hole's flash clears them, and a relief across a split
    line clears its air gap less its spokes in both areas."""

    items: list[DrawnItem] = []
    holes: dict[int, list[PcbPlaneOperation]] = {}
    for operation in recipe.items:
        if operation.kind == "region":
            items.append(
                DrawnItem(
                    id=operation.id,
                    kind="plane_region",
                    ordinal=operation.ordinal,
                    layer_ref=operation.layer_ref,
                    geometry=deepcopy(operation.geometry),
                    source_object=operation.source_object,
                    net=operation.net,
                    contributors=operation.contributors,
                )
            )
        else:
            holes.setdefault(id(operation.source_object), []).append(operation)
    for operations in holes.values():
        items.extend(_flash_items(operations))
    return Drawn(
        tuple(sorted(items, key=lambda item: (item.ordinal, item.id))),
        recipe.diagnostics,
    )


def _flash_items(operations: list[PcbPlaneOperation]) -> list[DrawnItem]:
    """One hole's flash as ``plane_clear`` items: its antipad as it is (a
    disk, a slot's capsule, a rectangle), or its thermal relief's air gap
    less its core and spokes, each gap between two spokes with its arcs for
    a round hole (``_relief_gaps``), else the gap's pieces within 100 nm."""

    void = operations[0]
    if void.kind == "antipad":
        return [
            _clear_item(
                void,
                void.id,
                deepcopy(void.geometry),
                deepcopy(void.source_to_board),
                "antipad",
            )
        ]
    keep = [item for item in operations if item.polarity == "add"]
    gaps = _relief_gaps(void, keep)
    if gaps is None:
        shape = _placed_void_shape(void).difference(
            unary_union([_placed_void_shape(item) for item in keep])
        )
        gaps = _plane_piece_regions(shape)
    return [
        _clear_item(
            void,
            f"{void.id}.gap.{index}",
            gap,
            GeomAffine2D.identity(),
            "thermal_relief",
        )
        for index, gap in enumerate(gaps)
    ]


def _clear_item(
    operation: PcbPlaneOperation,
    item_id: str,
    geometry: DrawnItemGeometry,
    placement: GeomAffine2D,
    function: ClearFunction,
) -> DrawnItem:
    """A flash's ``plane_clear`` item: what it clears (``function``), an
    antipad or a thermal relief's gap."""

    return DrawnItem(
        id=item_id,
        kind="plane_clear",
        ordinal=operation.ordinal,
        layer_ref=operation.layer_ref,
        geometry=geometry,
        source_object=operation.source_object,
        net=operation.net,
        component=operation.component,
        contributors=operation.contributors,
        source_to_board=placement,
        function=function,
    )


def _relief_gaps(
    void: PcbPlaneOperation, keep: Sequence[PcbPlaneOperation]
) -> list[GeomPlanarRegion] | None:
    """A round hole's relief as Altium's ``THD`` flash draws it: each gap
    between two neighbouring spokes, bounded by an arc of the void, a spoke's
    edge, an arc of the core and the other spoke's edge, about the hole's
    centre. None for any other relief (a slot's, a square hole's, one under a
    turned placement, or one whose spoke is as wide as a gap or the core),
    which is cut within 100 nm."""

    disks = _relief_disks(void, keep)
    if disks is None:
        return None
    outer, inner = disks
    found = _spoke_directions(
        [item for item in keep if item.kind == "thermal_spoke"], outer
    )
    if found is None or found[1] >= inner.radius or outer.radius <= inner.radius:
        return None
    directions, half = found
    turns = (
        math.degrees(math.asin(half / outer.radius)),
        math.degrees(math.asin(half / inner.radius)),
    )
    ends = [*directions[1:], directions[0] + 360.0]
    gaps: list[GeomPlanarRegion] = []
    for start, end in zip(directions, ends, strict=True):
        arcs = _gap_arcs(start, end, turns)
        if arcs is None:
            return None
        gaps.append(_gap_region(outer.center, (outer.radius, inner.radius), arcs))
    return gaps


def _relief_disks(
    void: PcbPlaneOperation, keep: Sequence[PcbPlaneOperation]
) -> tuple[GeomDisk2D, GeomDisk2D] | None:
    """A round relief's void and core, placed, about one centre."""

    cores = [item for item in keep if item.kind == "thermal_core"]
    outer = _placed_disk(void)
    inner = _placed_disk(cores[0]) if len(cores) == 1 else None
    if outer is None or inner is None or inner.center != outer.center:
        return None
    return outer, inner


def _spoke_directions(
    spokes: Sequence[PcbPlaneOperation], disk: GeomDisk2D
) -> tuple[list[float], float] | None:
    """The directions (degrees, ascending, from 0 up to 360) a relief's
    spokes leave its centre in, and their half width; None when a spoke does
    not run through the centre across the void (``_spoke_path``)."""

    widths = {
        item.geometry.width
        for item in spokes
        if isinstance(item.geometry, GeomSweptPath2D)
    }
    angles = [_spoke_angle(item, disk) for item in spokes]
    if not spokes or len(widths) != 1 or None in angles:
        return None
    directions = sorted(
        turn % 360.0
        for angle in angles
        if angle is not None
        for turn in (angle, angle + 180.0)
    )
    return directions, widths.pop() / 2


def _spoke_angle(spoke: PcbPlaneOperation, disk: GeomDisk2D) -> float | None:
    """The direction (degrees) of a spoke that runs straight through the
    disk's centre and across it, else None."""

    geometry = spoke.geometry
    if not isinstance(geometry, GeomSweptPath2D) or len(geometry.path.points) != 2:
        return None
    start, end = geometry.path.points
    if (start[1], end[1]) != (0, 0) or start[0] != -end[0] or end[0] < disk.radius:
        return None
    origin = spoke.source_to_board.apply_to_point(Coordinate2D(0, 0))
    ahead = spoke.source_to_board.apply_to_point(Coordinate2D(1_000_000, 0))
    if math.dist((origin.x, origin.y), (disk.center.x, disk.center.y)) > 1.0:
        return None
    return math.degrees(math.atan2(ahead.y - origin.y, ahead.x - origin.x))


def _gap_arcs(
    start: float, end: float, turns: tuple[float, float]
) -> tuple[float, float, float, float] | None:
    """The angles (degrees) of a relief gap between spokes at ``start`` and
    ``end``: the void's arc from and to, then the core's from and to, each
    turned in from the spokes by their half width; None when nothing is
    left between them."""

    outer, inner = turns
    arcs = (start + outer, end - outer, end - inner, start + inner)
    return arcs if arcs[1] > arcs[0] and arcs[2] > arcs[3] else None


def _polar_point_nm(center: Coordinate2D, radius: float, degrees: float) -> GeomPoint2D:
    angle = math.radians(degrees)
    return GeomPoint2D(
        int(round(center.x + radius * math.cos(angle))),
        int(round(center.y + radius * math.sin(angle))),
    )


def _gap_region(
    center: Coordinate2D,
    radii: tuple[float, float],
    arcs: tuple[float, float, float, float],
) -> GeomPlanarRegion:
    """One relief gap: the void's arc counter-clockwise from ``arcs[0]`` to
    ``arcs[1]`` degrees, a spoke's edge in, the core's arc clockwise from
    ``arcs[2]`` to ``arcs[3]``, the other spoke's edge out."""

    outer, inner = radii

    return GeomPlanarRegion(
        outer=GeomRing2D(
            points=[
                _polar_point_nm(center, outer, arcs[0]),
                _polar_point_nm(center, outer, arcs[1]),
                _polar_point_nm(center, inner, arcs[2]),
                _polar_point_nm(center, inner, arcs[3]),
            ],
            segs=[
                GeomPathSegmentCircularArc(
                    center=GeomPoint2D(center.x, center.y),
                    direction="ccw",
                    major_arc=arcs[1] - arcs[0] > 180.0,
                ),
                GeomPathSegmentLine(),
                GeomPathSegmentCircularArc(
                    center=GeomPoint2D(center.x, center.y),
                    direction="cw",
                    major_arc=arcs[2] - arcs[3] > 180.0,
                ),
                GeomPathSegmentLine(),
            ],
        ),
        holes=[],
    )


def _positive_plane_copper(recipe: Drawn[PcbPlaneOperation]) -> Drawn[DrawnItem]:
    """The plane as positive copper: each area less every void that meets it,
    as the negative film clears them, and the thermal cores and conductors
    within their area, less every other hole's void.

    Every flash of the negative film is dark, so the film clears the union
    of them: a relief flash leaves its core and spokes only where no other
    hole's antipad or relief clears them, where two antipads cover a via's
    relief core and where neighbouring reliefs overlap."""

    placed = _PlacedVoids()
    areas, items = _positive_plane_areas(recipe.items, placed)
    voids = _VoidIndex(recipe.items, placed)
    for operation in recipe.items:
        if operation.kind != "region" and operation.polarity == "add":
            area, inside = areas[operation.region_ref]
            items.extend(
                _thermal_relief_items(
                    operation, area, inside, voids.others(operation), placed
                )
            )
    return Drawn(
        tuple(sorted(items, key=lambda item: (item.ordinal, item.id))),
        recipe.diagnostics,
    )


class _PlacedVoids:
    """Each operation's placed shape and each hole's kept core and spokes,
    flattened once for the whole film: the areas, the void index and the
    thermal items all read them."""

    def __init__(self) -> None:
        self._shapes: dict[int, BaseGeometry] = {}
        self._kept: dict[int, BaseGeometry] = {}

    def shape(self, operation: PcbPlaneOperation) -> BaseGeometry:
        found = self._shapes.get(id(operation))
        if found is None:
            found = _placed_void_shape(operation)
            self._shapes[id(operation)] = found
        return found

    def kept(self, owner: int, shapes: list[BaseGeometry]) -> BaseGeometry:
        """The union of a hole's core and spokes (``owner`` its pad or via's
        ``id``, ``shapes`` theirs in operation order)."""

        found = self._kept.get(owner)
        if found is None:
            found = unary_union(shapes)
            self._kept[owner] = found
        return found


def _positive_plane_areas(
    operations: tuple[PcbPlaneOperation, ...],
    placed: _PlacedVoids,
) -> tuple[dict[str, tuple[BaseGeometry, PreparedGeometry]], list[DrawnItem]]:
    """Each area's shape, and its positive items: the area less every void
    that meets it. A relief's void in another area than its own is its air
    gap less its core and spokes: Altium flashes one thermal (``THD``)
    whatever split line it crosses, and a conductor or core past the line is
    that area's copper.
    Its own area takes the whole void and its core and spokes as items of
    their own (``_thermal_relief_items``)."""

    subtractors = [item for item in operations if item.polarity == "subtract"]
    shapes = [placed.shape(item) for item in subtractors]
    keeps: dict[int, list[BaseGeometry]] = {}
    for item in operations:
        if item.kind != "region" and item.polarity == "add":
            keeps.setdefault(id(item.source_object), []).append(placed.shape(item))
    gaps: dict[int, BaseGeometry] = {}
    tree = STRtree(shapes)
    areas: dict[str, tuple[BaseGeometry, PreparedGeometry]] = {}
    items: list[DrawnItem] = []
    for operation in operations:
        if operation.kind != "region":
            continue
        if not isinstance(operation.geometry, GeomPlanarRegion):
            raise ValueError("Plane region operation must use GeomPlanarRegion.")
        area = _plane_area_shape(operation.geometry)
        areas[operation.region_ref] = (area, prep(area))
        hits = sorted(int(item) for item in tree.query(area, predicate="intersects"))
        own: list[int] = []
        other: list[int] = []
        for item in hits:
            subtractor = subtractors[item]
            if (
                subtractor.region_ref != operation.region_ref
                and id(subtractor.source_object) in keeps
            ):
                other.append(item)
            else:
                own.append(item)
        for item in other:
            if item not in gaps:
                owner = id(subtractors[item].source_object)
                gaps[item] = shapes[item].difference(placed.kept(owner, keeps[owner]))
        items.extend(
            _positive_plane_regions(
                operation,
                area,
                [subtractors[item] for item in (*own, *other)],
                [shapes[item] for item in own] + [gaps[item] for item in other],
                analytic=len(own),
            )
        )
    return areas, items


class _VoidIndex:
    """What each hole's flash clears from the plane, indexed by place: an
    antipad, or a relief's void less its own core and spokes."""

    def __init__(
        self, operations: tuple[PcbPlaneOperation, ...], placed: _PlacedVoids
    ) -> None:
        voids: dict[int, list[BaseGeometry]] = {}
        keeps: dict[int, list[BaseGeometry]] = {}
        owners: dict[int, object] = {}
        for item in operations:
            if item.kind == "region":
                continue
            owner = id(item.source_object)
            owners[owner] = item.source_object
            target = voids if item.polarity == "subtract" else keeps
            target.setdefault(owner, []).append(placed.shape(item))
        self._placed = placed
        self._owners: list[object] = []
        self._clears: list[BaseGeometry] = []
        for owner, shapes in voids.items():
            clear = unary_union(shapes)
            if owner in keeps:
                clear = clear.difference(placed.kept(owner, keeps[owner]))
            if not clear.is_empty:
                self._owners.append(owners[owner])
                self._clears.append(clear)
        self._tree = STRtree(self._clears)

    def others(self, operation: PcbPlaneOperation) -> list[BaseGeometry]:
        """What other holes' flashes clear where a relief's core or conductor
        lies."""

        shape = self._placed.shape(operation)
        return [
            self._clears[index]
            for index in sorted(
                int(item) for item in self._tree.query(shape, predicate="intersects")
            )
            if self._owners[index] is not operation.source_object
        ]


def _thermal_relief_items(
    operation: PcbPlaneOperation,
    area: BaseGeometry,
    inside: PreparedGeometry,
    others: Sequence[BaseGeometry],
    placed: _PlacedVoids,
) -> list[DrawnItem]:
    """A thermal core or conductor, cut back to its area where it leaves it
    (the film's split lines and pullback clear it there too) and less the
    other holes' voids that meet it."""

    shape = placed.shape(operation)
    pieces: list[tuple[PcbPlaneOperationGeometry, GeomAffine2D]]
    if not others and inside.covers(shape):
        pieces = [(deepcopy(operation.geometry), deepcopy(operation.source_to_board))]
    else:
        if others:
            shape = shape.difference(unary_union(list(others)))
        pieces = [
            (region, GeomAffine2D.identity())
            for region in _plane_piece_regions(shape.intersection(area))
        ]
    return [
        DrawnItem(
            id=operation.id if index == 0 else f"{operation.id}.part.{index}",
            kind="thermal_relief",
            ordinal=operation.ordinal,
            layer_ref=operation.layer_ref,
            geometry=geometry,
            source_object=operation.source_object,
            net=operation.net,
            component=operation.component,
            recipe=operation.contributors[-1],
            contributors=operation.contributors,
            source_to_board=placement,
        )
        for index, (geometry, placement) in enumerate(pieces)
    ]


def _plane_piece_regions(shape: BaseGeometry) -> list[GeomPlanarRegion]:
    """The regions of a cut plane piece: its parts wider than the tolerance,
    without the holes that are not (a sliver left where two voids nearly
    meet)."""

    regions: list[GeomPlanarRegion] = []
    for part in area_parts(shape):
        holes = [
            ring
            for ring in part.interiors
            if not Polygon(ring).buffer(-TOLERANCE_NM / 2).is_empty
        ]
        try:
            regions.append(_polygon_region(Polygon(part.exterior, holes)))
        except DegenerateGeometryError:
            continue
    return regions


def _positive_plane_regions(
    operation: PcbPlaneOperation,
    area: BaseGeometry,
    subtractors: list[PcbPlaneOperation],
    shapes: list[BaseGeometry],
    *,
    analytic: int | None = None,
) -> list[DrawnItem]:
    """An area less its voids; only the first ``analytic`` voids (all by
    default) may stay analytic disk holes, the rest are cut as shapes."""

    if not isinstance(operation.geometry, GeomPlanarRegion):
        raise ValueError("Plane region operation must use GeomPlanarRegion.")
    contributors = _identity_unique(
        operation.contributors, *(item.contributors for item in subtractors)
    )
    simple, combined = _split_plane_voids(area, subtractors, shapes, analytic)
    if combined:
        geometries = [
            _polygon_region(part)
            for part in area_parts(area.difference(unary_union(combined)))
        ]
    else:
        geometries = [deepcopy(operation.geometry)]
    _add_disk_holes(geometries, simple)
    return [
        DrawnItem(
            id=operation.id if index == 0 else f"{operation.id}.part.{index}",
            kind="plane_region",
            ordinal=operation.ordinal,
            layer_ref=operation.layer_ref,
            geometry=geometry,
            source_object=operation.source_object,
            net=operation.net,
            contributors=contributors,
        )
        for index, geometry in enumerate(geometries)
    ]


def _split_plane_voids(
    area: BaseGeometry,
    subtractors: list[PcbPlaneOperation],
    shapes: list[BaseGeometry],
    analytic: int | None = None,
) -> tuple[list[GeomDisk2D], list[BaseGeometry]]:
    """The voids that can stay analytic disk holes (a disk inside the area
    that touches no other void, among the first ``analytic``), and the
    shapes of the rest, which are cut from the area within 100 nm."""

    tree = STRtree(shapes)
    inside = prep(area)
    simple: list[GeomDisk2D] = []
    combined: list[BaseGeometry] = []
    limit = len(shapes) if analytic is None else analytic
    for index, (item, shape) in enumerate(zip(subtractors, shapes, strict=True)):
        disk = _placed_disk(item) if index < limit else None
        touching = [
            other
            for other in tree.query(shape, predicate="intersects")
            if other != index
        ]
        if disk is not None and not touching and inside.contains(shape):
            simple.append(disk)
        else:
            combined.append(shape)
    return simple, combined


def _add_disk_holes(
    geometries: list[GeomPlanarRegion], disks: list[GeomDisk2D]
) -> None:
    if len(geometries) == 1:
        geometries[0].holes.extend(_disk_hole_ring(disk) for disk in disks)
        return
    shapes = [prep(_plane_area_shape(geometry)) for geometry in geometries]
    for disk in disks:
        point = Point(disk.center.x, disk.center.y)
        for geometry, shape in zip(geometries, shapes, strict=True):
            if shape.contains(point):
                geometry.holes.append(_disk_hole_ring(disk))
                break


def _placed_disk(operation: PcbPlaneOperation) -> GeomDisk2D | None:
    if not isinstance(operation.geometry, GeomDisk2D):
        return None
    transform = operation.source_to_board
    if (transform.a, transform.b, transform.c, transform.d) != (1, 0, 0, 1):
        return None
    return GeomDisk2D(
        center=Coordinate2D(
            operation.geometry.center.x + round(transform.tx),
            operation.geometry.center.y + round(transform.ty),
        ),
        radius=operation.geometry.radius,
    )


def _plane_area_shape(geometry: GeomPlanarRegion) -> Polygon:
    return Polygon(
        _flatten_ring(geometry.outer, CHORD_NM),
        [_flatten_ring(hole, CHORD_NM) for hole in geometry.holes],
    )


def _placed_void_shape(operation: PcbPlaneOperation) -> BaseGeometry:
    return _placed_area_shape(operation.geometry, operation.source_to_board)


def _disk_hole_ring(disk: GeomDisk2D) -> GeomRing2D:
    center = GeomPoint2D(disk.center.x, disk.center.y)
    segment = GeomPathSegmentCircularArc(
        center=center,
        direction="cw",
        major_arc=False,
    )
    return GeomRing2D(
        points=[
            GeomPoint2D(center.x + disk.radius, center.y),
            GeomPoint2D(center.x - disk.radius, center.y),
        ],
        segs=[segment, deepcopy(segment)],
    )


def _identity_unique(*groups: tuple[object, ...]) -> tuple[object, ...]:
    result: list[object] = []
    seen: set[int] = set()
    for group in groups:
        for value in group:
            identity = id(value)
            if identity not in seen:
                seen.add(identity)
                result.append(value)
    return tuple(result)


def _copper_items(
    candidate: _CopperSourceCandidate,
    *,
    selector: LayerSelection,
    layer: PcbContextLayer,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    truetype_renderer: TrueTypeTextRenderer | None,
    truetype_font_resolver: _EmbeddedFontResolver | None,
    project_parameters_ci: Mapping[str, str],
    footprint_sources: frozenset[int] | None = None,
    omit_drilled_away_inner_lands: bool = False,
    backdrill_start_lands: BackdrillStartLands = "draw",
    barcode_renderer: BarcodeRenderer | None = None,
    keepout_texts: KeepoutTexts = "omit",
    span_of: _SpanOf | None = None,
) -> tuple[tuple[DrawnItem, ...], _SourceNotes]:
    source = candidate.source
    if isinstance(source, AltiumPcbText):
        return _text_items(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            truetype_renderer,
            truetype_font_resolver,
            project_parameters_ci,
            footprint_sources=footprint_sources,
            barcode_renderer=barcode_renderer,
            keepout_texts=keepout_texts,
        )
    item, diagnostic = _single_copper_item(
        candidate,
        selector=selector,
        layer=layer,
        pcbdoc=pcbdoc,
        layer_stack=layer_stack,
        footprint_sources=footprint_sources,
        omit_drilled_away_inner_lands=omit_drilled_away_inner_lands,
        backdrill_start_lands=backdrill_start_lands,
        span_of=span_of,
    )
    if isinstance(item, tuple):
        return item, diagnostic
    return (() if item is None else (item,)), diagnostic


# The treatment each mechanical layer role draws, and its side (None: one
# layer for both sides).
_TREATMENT_ROLES: dict[
    int, tuple[PcbViaStructureFeatureType, PcbViaStructureFeatureSide | None]
] = {
    MechanicalLayerKind.TENTING_TOP: (
        PcbViaStructureFeatureType.TENTING,
        PcbViaStructureFeatureSide.TOP,
    ),
    MechanicalLayerKind.TENTING_BOTTOM: (
        PcbViaStructureFeatureType.TENTING,
        PcbViaStructureFeatureSide.BOTTOM,
    ),
    MechanicalLayerKind.COVERING_TOP: (
        PcbViaStructureFeatureType.COVERING,
        PcbViaStructureFeatureSide.TOP,
    ),
    MechanicalLayerKind.COVERING_BOTTOM: (
        PcbViaStructureFeatureType.COVERING,
        PcbViaStructureFeatureSide.BOTTOM,
    ),
    MechanicalLayerKind.PLUGGING_TOP: (
        PcbViaStructureFeatureType.PLUGGING,
        PcbViaStructureFeatureSide.TOP,
    ),
    MechanicalLayerKind.PLUGGING_BOTTOM: (
        PcbViaStructureFeatureType.PLUGGING,
        PcbViaStructureFeatureSide.BOTTOM,
    ),
    MechanicalLayerKind.FILLING: (PcbViaStructureFeatureType.FILLING, None),
    MechanicalLayerKind.CAPPING: (PcbViaStructureFeatureType.CAPPING, None),
}
# The features each IPC-4761 type has, and whether it is a two-sided ("b")
# type.
_TYPE_FEATURES: dict[int, tuple[frozenset[PcbViaStructureFeatureType], bool]] = {
    PcbIpc4761ViaType.TYPE_1A_TENTING: (
        frozenset({PcbViaStructureFeatureType.TENTING}),
        False,
    ),
    PcbIpc4761ViaType.TYPE_1B_TENTING: (
        frozenset({PcbViaStructureFeatureType.TENTING}),
        True,
    ),
    PcbIpc4761ViaType.TYPE_2A_TENTING_AND_COVERING: (
        frozenset(
            {PcbViaStructureFeatureType.TENTING, PcbViaStructureFeatureType.COVERING}
        ),
        False,
    ),
    PcbIpc4761ViaType.TYPE_2B_TENTING_AND_COVERING: (
        frozenset(
            {PcbViaStructureFeatureType.TENTING, PcbViaStructureFeatureType.COVERING}
        ),
        True,
    ),
    PcbIpc4761ViaType.TYPE_3A_PLUGGING: (
        frozenset({PcbViaStructureFeatureType.PLUGGING}),
        False,
    ),
    PcbIpc4761ViaType.TYPE_3B_PLUGGING: (
        frozenset({PcbViaStructureFeatureType.PLUGGING}),
        True,
    ),
    PcbIpc4761ViaType.TYPE_4A_PLUGGING_AND_COVERING: (
        frozenset(
            {PcbViaStructureFeatureType.PLUGGING, PcbViaStructureFeatureType.COVERING}
        ),
        False,
    ),
    PcbIpc4761ViaType.TYPE_4B_PLUGGING_AND_COVERING: (
        frozenset(
            {PcbViaStructureFeatureType.PLUGGING, PcbViaStructureFeatureType.COVERING}
        ),
        True,
    ),
    PcbIpc4761ViaType.TYPE_5_FILLING: (
        frozenset({PcbViaStructureFeatureType.FILLING}),
        False,
    ),
    PcbIpc4761ViaType.TYPE_6A_FILLING_AND_COVERING: (
        frozenset(
            {PcbViaStructureFeatureType.FILLING, PcbViaStructureFeatureType.COVERING}
        ),
        False,
    ),
    PcbIpc4761ViaType.TYPE_6B_FILLING_AND_COVERING: (
        frozenset(
            {PcbViaStructureFeatureType.FILLING, PcbViaStructureFeatureType.COVERING}
        ),
        True,
    ),
    PcbIpc4761ViaType.TYPE_7_FILLING_AND_CAPPING: (
        frozenset(
            {PcbViaStructureFeatureType.FILLING, PcbViaStructureFeatureType.CAPPING}
        ),
        False,
    ),
}
# Treatment items follow every other item of their layer.
_TREATMENT_ORDINAL_BASE = 1 << 40


def _used_mechanical_numbers(
    pcbdoc: AltiumPcbDoc, scopes: _LayerScopes | None = None
) -> set[int]:
    """The mechanical layers the board's own tracks, arcs, fills, regions,
    texts, pads and dimensions lie on: each primitive's exact layer
    (``_candidate_layer_scope``, kept in the view's ``scopes``, which its
    copper and region draws read again)."""

    refs: list[object] = []
    for section in (
        "tracks",
        "arcs",
        "fills",
        "regions",
        "shapebased_regions",
        "texts",
        "pads",
    ):
        for primitive in getattr(pcbdoc, section, ()) or ():
            ref, scope = _candidate_layer_scope(section, primitive, scopes)
            if scope == "exact":
                refs.append(ref)
    for dimension in getattr(pcbdoc, "dimensions", ()) or ():
        token = (
            dimension.layer_v7_token
            or dimension.dimension_layer_v7_token
            or dimension.dimension_layer_token
            or dimension.layer_token
        )
        try:
            refs.append(PcbLayerRef.parse(token) if token else None)
        except ValueError:
            continue
    return {
        ref.number
        for ref in refs
        if isinstance(ref, PcbLayerRef)
        and ref.family is PcbLayerFamily.MECHANICAL
        and ref.number
    }


def _via_treatment_items(
    pcbdoc: AltiumPcbDoc, layer_ref: PcbLayerRef
) -> list[DrawnItem]:
    """Each typed via's IPC-4761 treatment on a mechanical layer whose
    LayerKindMapping role names it (Top and Bottom Tenting, Covering and
    Plugging; Filling; Capping): a disk at the via's centre for each feature
    its type has, tenting, covering and capping as wide as the via, plugging
    half as wide, filling as wide as its hole. A "b" type lies on both sides
    whatever its feature rows say; an "a" type on its row's side, the top
    when the row says both, as Altium's Gerber flashes them."""

    context = pcbdoc.layers()
    found = context.resolve(layer_ref).found
    if found is None:
        return []
    role = context.layer(found).mechanical_role
    treatment = _TREATMENT_ROLES.get(role) if role is not None else None
    if treatment is None:
        return []
    feature, side = treatment
    items: list[DrawnItem] = []
    for ordinal, via in enumerate(pcbdoc.vias):
        structure = via.via_structure
        if structure is None:
            continue
        features, two_sided = _TYPE_FEATURES.get(
            int(structure.structure_type), (frozenset(), False)
        )
        if feature not in features:
            continue
        for row in structure.features:
            if int(row.feature_type) != feature:
                continue
            if side is not None and not _treatment_on_side(two_sided, row.side, side):
                continue
            diameter_nm = pcb_internal_to_nm(via.diameter)
            size_nm = {
                PcbViaStructureFeatureType.PLUGGING: diameter_nm / 2,
                PcbViaStructureFeatureType.FILLING: pcb_internal_to_nm(via.hole_size),
            }.get(feature, diameter_nm)
            if size_nm <= 0:
                continue
            items.append(
                DrawnItem(
                    id=f"via.{ordinal}.treatment",
                    kind="via_treatment_land",
                    ordinal=_TREATMENT_ORDINAL_BASE + ordinal,
                    layer_ref=layer_ref,
                    geometry=GeomDisk2D(
                        center=Coordinate2D(
                            pcb_internal_to_nm(via.x), pcb_internal_to_nm(via.y)
                        ),
                        # Whole nanometres, half to even, as every stated
                        # length.
                        radius=int(round(size_nm / 2)),
                    ),
                    source_object=via,
                    # A component's via names its component, as its lands do.
                    component=_backdrill_relationships(via, pcbdoc)[1],
                )
            )
    return items


def _treatment_on_side(
    two_sided: bool,
    row_side: PcbViaStructureFeatureSide | int,
    side: PcbViaStructureFeatureSide,
) -> bool:
    if two_sided:
        return True
    if int(row_side) == PcbViaStructureFeatureSide.BOTH:
        return side is PcbViaStructureFeatureSide.TOP
    return int(row_side) == side


def _mechanical_graphical_items(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    renderer: TrueTypeTextRenderer | None,
    resolver: _EmbeddedFontResolver | None,
    project_parameters_ci: Mapping[str, str],
    *,
    footprint_sources: frozenset[int] | None = None,
    respect_component_text_visibility: bool = True,
    barcode_renderer: BarcodeRenderer | None = None,
    keepout_texts: KeepoutTexts = "omit",
) -> tuple[tuple[DrawnItem, ...], _SourceNotes]:
    if selector.layer_ref == PcbLayerRef.from_legacy(PcbLayer.KEEPOUT):
        return _keepout_graphical_items(
            candidate,
            selector,
            pcbdoc,
            stack,
            renderer,
            resolver,
            project_parameters_ci,
            footprint_sources=footprint_sources,
            barcode_renderer=barcode_renderer,
        )
    source = candidate.source
    if _is_drill_legend(source, selector):
        # Each drill pair's drawing film draws its table
        # (fab.view.drill_legend).
        return (), None
    diagnostic = _mechanical_graphical_admission(candidate, selector, pcbdoc)
    if diagnostic is not None:
        return (), diagnostic
    if isinstance(source, AltiumPcbPolygon) or _mechanical_pour_piece(source, pcbdoc):
        return _mechanical_pour_items(
            candidate, selector, pcbdoc, stack, footprint_sources=footprint_sources
        )
    if isinstance(source, AltiumPcbRegion):
        return _mechanical_region_item(
            candidate,
            source,
            selector,
            pcbdoc,
            footprint_sources=footprint_sources,
        )
    return _legend_items(
        candidate,
        selector,
        pcbdoc,
        stack,
        renderer,
        resolver,
        project_parameters_ci,
        graphical_inversion=True,
        footprint_sources=footprint_sources,
        graphical_arc_stack=stack,
        respect_component_text_visibility=respect_component_text_visibility,
        barcode_renderer=barcode_renderer,
        keepout_texts=keepout_texts,
    )


def legend_stroke_advances(source: AltiumPcbText) -> dict[int, float]:
    """The native cursor advances of a stroke text's font, as its own text
    is drawn with them."""

    return _NATIVE_STROKE_ADVANCE_ADJUSTMENTS.get(
        source.stroke_font_type, _NATIVE_STROKE_ADVANCE_ADJUSTMENTS[1]
    )


def _is_drill_legend(source: object, selector: LayerSelection) -> bool:
    """A `.Legend` text on the drill drawing layer, which Altium draws as
    each drill pair's drill table, not as its text."""

    return (
        selector.layer_ref.legacy_layer is PcbLayer.DRILL_DRAWING
        and isinstance(source, AltiumPcbText)
        and isinstance(source.text_content, str)
        and source.text_content.strip().casefold() == ".legend"
    )


def _keepout_graphical_items(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    renderer: TrueTypeTextRenderer | None,
    resolver: _EmbeddedFontResolver | None,
    project_parameters_ci: Mapping[str, str],
    *,
    footprint_sources: frozenset[int] | None = None,
    barcode_renderer: BarcodeRenderer | None = None,
) -> tuple[tuple[DrawnItem, ...], _SourceNotes]:
    source = candidate.source
    if isinstance(source, AltiumPcbText):
        # Altium's Gerber draws the Keep-Out layer's texts, free and component.
        return _text_items(
            candidate,
            source,
            selector,
            pcbdoc,
            stack,
            renderer,
            resolver,
            project_parameters_ci,
            footprint_sources=footprint_sources,
            barcode_renderer=barcode_renderer,
        )
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        return _keepout_region_items(
            candidate,
            source,
            selector,
            pcbdoc,
            stack,
            renderer,
            resolver,
            project_parameters_ci,
            footprint_sources=footprint_sources,
            barcode_renderer=barcode_renderer,
        )
    if isinstance(source, AltiumPcbPolygon):
        # A polygon on the Keep-Out layer, as on a mechanical one: the
        # definition draws nothing and its saved pour pieces are drawn
        # (``_mechanical_pour_items``).
        return _keepout_polygon_definition(candidate, source, selector, pcbdoc)
    if isinstance(source, AltiumPcbPad):
        # A pad saved on the Keep-Out layer draws its land there, at its
        # saved size and shape, turned with the pad, as on an overlay or a
        # mechanical layer (captured in 26.10.1.6).
        return _graphical_pad_items(
            candidate,
            source,
            selector,
            pcbdoc,
            stack,
            footprint_sources=footprint_sources,
        )
    if not isinstance(source, (AltiumPcbTrack, AltiumPcbArc, AltiumPcbFill)):
        return (), _source_diagnostic(
            "graphical_source_pending",
            selector.layer_ref,
            source,
            f"{candidate.collection_name} Keepout artwork is unresolved.",
        )
    layer_ref, scope = _candidate_layer_scope(candidate.collection_name, source)
    if (
        candidate.layer_scope != "exact"
        or scope != "exact"
        or layer_ref != selector.layer_ref
    ):
        return (), _source_diagnostic(
            "graphical_layer_unresolved",
            selector.layer_ref,
            source,
            "Keepout source has no matching exact layer identity.",
        )
    # A Keep-Out pour's own strokes and its outline are drawn as saved, as
    # the Rust view draws them.
    return _positive_graphical_direct_item(
        candidate,
        source,
        selector,
        pcbdoc,
        footprint_sources=footprint_sources,
        graphical_arc_stack=stack,
    )


def _keepout_polygon_definition(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbPolygon,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    """A Keep-Out polygon's definition draws nothing: its saved pour pieces
    are the layer's artwork. It warns ``unpoured_polygon`` when nothing of
    its pour is saved, as on copper and mechanical layers, else an info that
    the definition itself is not drawn: Altium's Keep-Out film holds nothing
    of it (the Polygons6 record notes, "Keep-Out layer polygons")."""

    _, diagnostic = _polygon_definition_result(candidate, source, selector, pcbdoc)
    if diagnostic is not None:
        return (), diagnostic
    return (), _info_diagnostic(
        "keepout_polygon_not_drawn",
        "A polygon on the Keep-Out layer draws nothing of its own; its saved "
        "pour pieces are drawn.",
        selector.layer_ref,
        source,
    )


def _keepout_region_items(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    renderer: TrueTypeTextRenderer | None,
    resolver: _EmbeddedFontResolver | None,
    project_parameters_ci: Mapping[str, str],
    *,
    footprint_sources: frozenset[int] | None = None,
    barcode_renderer: BarcodeRenderer | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    """
    A Keep-Out region is that layer's artwork, filled with its holes, as a
    mechanical layer's region is; a polygon or board cutout cuts, it is not
    artwork, as in the Rust view.
    """

    kind = source.region_kind if isinstance(source, AltiumPcbRegion) else source.kind
    if kind != PcbRegionKind.COPPER or source.is_board_cutout:
        return (), None
    if isinstance(source, AltiumPcbRegion):
        return _mechanical_region_item(
            candidate, source, selector, pcbdoc, footprint_sources=footprint_sources
        )
    unread = _unread_region_record(source, pcbdoc, selector.layer_ref)
    if unread is not None:
        return (), unread
    # The keepout flag changes nothing on the Keep-Out layer itself.
    net, component, diagnostic = _source_relationships(
        source, pcbdoc, selector.layer_ref, footprint_sources=footprint_sources
    )
    if diagnostic is not None:
        return (), diagnostic
    try:
        geometry = GeomPlanarRegion(
            outer=_shape_region_outline_ring(
                source.outline, arc_ingress_error_nm=_ARC_INGRESS_ERROR_NM
            ),
            holes=_line_hole_rings(source.holes),
        )
    except ValueError as exc:
        return (), _failure_diagnostic(
            "invalid_graphical_geometry", selector.layer_ref, source, exc
        )
    return (
        DrawnItem(
            id=f"graphic.shapebased_region.{candidate.collection_ordinal}",
            kind="region",
            ordinal=candidate.product_ordinal,
            layer_ref=selector.layer_ref,
            geometry=geometry,
            source_object=source,
            net=net,
            component=component,
        ),
    ), None


def _mechanical_graphical_admission(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
) -> PcbFabDiagnostic | None:
    source = candidate.source
    if candidate.layer_scope != "exact":
        return _source_diagnostic(
            "graphical_layer_unresolved",
            selector.layer_ref,
            source,
            "Graphical source has no exact layer identity.",
        )
    if isinstance(source, (AltiumPcbPad, AltiumPcbPolygon)):
        return None
    if not isinstance(
        source,
        (
            AltiumPcbTrack,
            AltiumPcbArc,
            AltiumPcbFill,
            AltiumPcbText,
            AltiumPcbRegion,
            AltiumPcbShapeBasedRegion,
        ),
    ):
        return _source_diagnostic(
            "graphical_source_pending",
            selector.layer_ref,
            source,
            f"{candidate.collection_name} mechanical artwork is unresolved.",
        )
    if _keepout_artwork_left_out(source):
        # A keepout track, arc, fill or copper region is not artwork of a
        # mechanical layer, as on copper: Altium's GM files draw none (the
        # Regions6 record notes, "Keep-Out layer regions"), and the Rust view
        # leaves them out (``artwork::keepout``).
        return _keepout_not_manufactured(selector.layer_ref, source)
    if _mechanical_classification_pending(source, pcbdoc):
        return _source_diagnostic(
            "graphical_classification_pending",
            selector.layer_ref,
            source,
            "Classified graphical source needs its owning resolver.",
        )
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        return _mechanical_region_admission(source, selector)
    return None


def _mechanical_classification_pending(
    source: AltiumPcbTrack
    | AltiumPcbArc
    | AltiumPcbFill
    | AltiumPcbText
    | AltiumPcbRegion
    | AltiumPcbShapeBasedRegion,
    pcbdoc: AltiumPcbDoc,
) -> bool:
    """A classified source no mechanical-layer rule draws yet: a keepout one
    ``_keepout_artwork_left_out`` does not take, or a polygon's that is not a
    saved pour piece. A keepout Text follows the text rule
    (``_keepout_text_left_out``)."""

    if source.is_keepout and not isinstance(source, AltiumPcbText):
        return True
    classified = (
        source.is_polygon_outline or source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX
    )
    return classified and not _mechanical_pour_piece(source, pcbdoc)


def _keepout_artwork_left_out(
    source: AltiumPcbTrack
    | AltiumPcbArc
    | AltiumPcbFill
    | AltiumPcbText
    | AltiumPcbRegion
    | AltiumPcbShapeBasedRegion,
) -> bool:
    """A keepout track, arc, fill or copper region carrying no other
    classification, which no layer but the Keep-Out layer draws."""

    if isinstance(source, AltiumPcbText) or not _is_pure_keepout_direct_source(source):
        return False
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        return _region_record_kind(source) == PcbRegionKind.COPPER and not (
            source.is_board_cutout
        )
    return True


def _mechanical_pour_piece(source: object, pcbdoc: AltiumPcbDoc) -> bool:
    """A saved pour region or stroke naming one of the board's polygons."""

    return (
        isinstance(
            source,
            (AltiumPcbTrack, AltiumPcbArc, AltiumPcbRegion, AltiumPcbShapeBasedRegion),
        )
        and not source.is_keepout
        and _names_existing_polygon(source, pcbdoc)
    )


def _mechanical_pour_items(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    """A polygon on a mechanical layer, as on copper: the definition draws
    nothing, and warns ``unpoured_polygon`` when nothing of its pour is saved;
    its saved pour regions and strokes are drawn, but a shelved pour's, as
    Rust's view draws them (``artwork::shelved_pour``)."""

    source = candidate.source
    if isinstance(source, AltiumPcbPolygon):
        _, diagnostic = _polygon_definition_result(candidate, source, selector, pcbdoc)
        return (), diagnostic
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        item, diagnostic = _realized_polygon_item(
            candidate,
            source,
            selector,
            pcbdoc,
            stack,
            footprint_sources=footprint_sources,
        )
        return ((item,) if item is not None else ()), diagnostic
    assert isinstance(source, (AltiumPcbTrack, AltiumPcbArc))
    shelved = _shelved_pour_diagnostic(source, pcbdoc, selector.layer_ref)
    if shelved is not None:
        return (), shelved
    definition, warning = _saved_polygon_stroke_definition(
        candidate, source, selector, pcbdoc
    )
    if definition is None and warning is not None:
        return (), warning
    items, diagnostic = _positive_graphical_direct_item(
        candidate,
        source,
        selector,
        pcbdoc,
        footprint_sources=footprint_sources,
        graphical_arc_stack=stack,
    )
    return items, diagnostic or warning


def _mechanical_region_admission(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    selector: LayerSelection,
) -> PcbFabDiagnostic | None:
    kind = source.region_kind if isinstance(source, AltiumPcbRegion) else source.kind
    if kind == PcbRegionKind.DASHED_OUTLINE and not source.is_board_cutout:
        # A named region (KIND 2, a footprint's dashed outline) is not artwork
        # of a mechanical layer: Altium's GM files draw none of 5,362 on two
        # real boards with captured Gerbers, and the Rust view leaves them out
        # (``areas::regions``).
        return _info_diagnostic(
            "named_region_not_drawn",
            "A named region (dashed outline) on a mechanical layer is not drawn, "
            "as in Altium's outputs.",
            selector.layer_ref,
            source,
        )
    if kind == PcbRegionKind.POLYGON_CUTOUT and not source.is_board_cutout:
        # A polygon cutout is not artwork of a mechanical layer: Altium's
        # mechanical films hold nothing inside one, and where a pour surrounds
        # one, the pour's saved shape-based region carries the hole (the
        # Regions6 record notes, "Polygon cutouts on mechanical layers"). The
        # Rust view leaves them out (``areas::regions``).
        return _info_diagnostic(
            "polygon_cutout_not_drawn",
            "A polygon cutout on a mechanical layer is not drawn, as in Altium's "
            "outputs; a pour's saved shape carries its hole.",
            selector.layer_ref,
            source,
        )
    if kind == PcbRegionKind.CAVITY_DEFINITION and not source.is_board_cutout:
        # A footprint's cavity region (native KIND 4) defines its part's
        # cavity, not artwork: Altium's Gerber of its mechanical layer holds
        # nothing for it (the Regions6 record notes, cavity regions).
        return _info_diagnostic(
            "cavity_region_not_drawn",
            "A cavity region on a mechanical layer is not drawn, as in Altium's "
            "outputs; it defines its part's cavity.",
            selector.layer_ref,
            source,
        )
    # A plain region is drawn with its holes, as Altium's GM files draw them.
    if kind != PcbRegionKind.COPPER or source.is_board_cutout:
        return _source_diagnostic(
            "graphical_region_pending",
            selector.layer_ref,
            source,
            "Graphical region classification needs its owning resolver.",
        )
    return None


def _mechanical_region_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    unread = _unread_region_record(source, pcbdoc, selector.layer_ref)
    if unread is not None:
        return (), unread
    net, component, diagnostic = _source_relationships(
        source,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return (), diagnostic
    try:
        geometry = _classic_region_geometry(source)
    except ValueError as exc:
        return (), _failure_diagnostic(
            "invalid_graphical_geometry", selector.layer_ref, source, exc
        )
    return (
        DrawnItem(
            id=f"graphic.region.{candidate.collection_ordinal}",
            kind="region",
            ordinal=candidate.product_ordinal,
            layer_ref=selector.layer_ref,
            geometry=geometry,
            source_object=source,
            net=net,
            component=component,
        ),
    ), _carrier_unconfirmed(source, pcbdoc, selector.layer_ref)


def _classic_region_geometry(source: AltiumPcbRegion) -> GeomPlanarRegion:
    """A classic region from its own saved contour and holes."""

    return GeomPlanarRegion(
        outer=_mechanical_plain_region_ring(source.outline_vertices),
        holes=_area_hole_rings(
            source.hole_vertices,
            lambda hole: _mechanical_plain_region_ring(hole, clockwise=True),
        ),
    )


def _mechanical_plain_region_ring(
    vertices: Sequence[RegionVertex], *, clockwise: bool = False
) -> GeomRing2D:
    points: list[GeomPoint2D] = []
    for vertex in vertices:
        point = GeomPoint2D(
            _bounded_geom_coordinate(_binary_double_source_to_nm(vertex.x_raw)),
            _bounded_geom_coordinate(_binary_double_source_to_nm(vertex.y_raw)),
        )
        if not points or point != points[-1]:
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return _canonical_line_ring(
        points,
        clockwise=clockwise,
        turnless=_turnless((vertex.x_raw, vertex.y_raw) for vertex in vertices),
    )


def _carrier_unconfirmed(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
) -> PcbFabDiagnostic | None:
    """The warning for a drawn Regions6 record reading ISSHAPEBASED TRUE on a
    board without ShapeBasedRegions6 records, whose reading by Altium depends
    on its ArcRepour setting (``_region_carrier``); None for any other."""

    if _region_carrier(source, pcbdoc) != "unconfirmed":
        return None
    return PcbFabDiagnostic(
        code="region_carrier_unconfirmed",
        severity="warning",
        message="A Regions6 record reading ISSHAPEBASED TRUE on a board without "
        "ShapeBasedRegions6; Altium's choice depends on its ArcRepour setting.",
        layer_ref=layer_ref,
        source_object=source,
    )


def _unread_region_record(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
) -> PcbFabDiagnostic | None:
    """The info for a region record Altium's reader does not construct
    (``_region_carrier``), which the view leaves out as Altium does. A record
    whose object's other record Altium reads is passed over at index time
    (``_regions_left_to_twins``), so a record reaching this has no other: an
    orphan. None for a record Altium reads."""

    if _region_carrier(source, pcbdoc) != "not_read":
        return None
    return PcbFabDiagnostic(
        code="region_record_not_read",
        severity="info",
        message="Altium's section reader does not construct this Region record "
        "(its section and ISSHAPEBASED).",
        layer_ref=layer_ref,
        source_object=source,
    )


def _aperture_text_geometry(item: DrawnItem) -> GeomArea2D | GeomSweptPath2D:
    if isinstance(item.geometry, GeomArc2D):
        raise ValueError("Analytic graphical arcs are not aperture text items.")
    return item.geometry


def _legend_items(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    truetype_renderer: TrueTypeTextRenderer | None,
    truetype_font_resolver: _EmbeddedFontResolver | None,
    project_parameters_ci: Mapping[str, str],
    *,
    graphical_inversion: bool = False,
    graphical_arc_stack: PcbLayerContext | None = None,
    footprint_sources: frozenset[int] | None = None,
    respect_component_text_visibility: bool = True,
    barcode_renderer: BarcodeRenderer | None = None,
    keepout_texts: KeepoutTexts = "omit",
) -> tuple[tuple[DrawnItem, ...], _SourceNotes]:
    source = candidate.source
    if candidate.layer_scope != "exact":
        return (), _source_diagnostic(
            "legend_layer_unresolved",
            selector.layer_ref,
            source,
            "Overlay source layer identity is unresolved.",
        )
    if isinstance(source, AltiumPcbText):
        return _text_items(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            truetype_renderer,
            truetype_font_resolver,
            project_parameters_ci,
            allow_component_text=True,
            footprint_sources=footprint_sources,
            respect_component_text_visibility=respect_component_text_visibility,
            barcode_renderer=barcode_renderer,
            keepout_texts=keepout_texts,
        )
    if isinstance(source, (AltiumPcbTrack, AltiumPcbArc, AltiumPcbFill)):
        return _legend_direct_item(
            candidate,
            selector,
            pcbdoc,
            footprint_sources=footprint_sources,
            graphical_arc_stack=(
                layer_stack if graphical_inversion else graphical_arc_stack
            ),
        )
    if isinstance(source, AltiumPcbPad):
        return _graphical_pad_items(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
    if isinstance(source, AltiumPcbRegion) and _plain_artwork_region(source, pcbdoc):
        return _mechanical_region_item(
            candidate, source, selector, pcbdoc, footprint_sources=footprint_sources
        )
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        # Altium serializes this saved region kind as a filled legend contour.
        if _region_record_kind(source) == PcbRegionKind.DASHED_OUTLINE:
            return _legend_dashed_outline_item(
                candidate,
                selector,
                pcbdoc,
                footprint_sources=footprint_sources,
            )
        item, diagnostic = _ordinary_region_item(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            arc_ingress_error_nm=_ARC_INGRESS_ERROR_NM,
            footprint_sources=footprint_sources,
        )
        return (() if item is None else (item,)), diagnostic
    return (), _source_diagnostic(
        "legend_source_pending",
        selector.layer_ref,
        source,
        f"{candidate.collection_name} overlay artwork is unresolved.",
    )


def _plain_artwork_region(source: AltiumPcbRegion, pcbdoc: AltiumPcbDoc) -> bool:
    """A positive region of no polygon, drawn from its own contour."""

    return (
        source.region_kind == PcbRegionKind.COPPER
        and not source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
        and not _names_existing_polygon(source, pcbdoc)
    )


def _plain_ordinary_region(
    source: AltiumPcbRegion,
    pcbdoc: AltiumPcbDoc,
    footprint_sources: frozenset[int] | None,
) -> bool:
    """Select a genuine lean library contour with no analytic companions."""
    return (
        footprint_sources is not None
        and id(source) in footprint_sources
        and not pcbdoc.shapebased_regions
        and source.region_kind == PcbRegionKind.COPPER
        and not source.is_shapebased
        and not source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
        and not _names_existing_polygon(source, pcbdoc)
    )


def _cutout_region(region: AltiumPcbRegion | AltiumPcbShapeBasedRegion) -> bool:
    kind = region.region_kind if isinstance(region, AltiumPcbRegion) else region.kind
    return kind in {PcbRegionKind.POLYGON_CUTOUT, PcbRegionKind.BOARD_CUTOUT}


def _names_existing_polygon(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion | AltiumPcbTrack | AltiumPcbArc,
    pcbdoc: AltiumPcbDoc,
) -> bool:
    """Whether the saved polygon index names one of the document's polygons.

    Library footprints hold no polygons, and some library writers save 0
    there rather than 0xFFFF; such a region belongs to no polygon.
    """

    index = source.polygon_index
    return index != _UNCLASSIFIED_POLYGON_INDEX and 0 <= index < len(pcbdoc.polygons)


def _region_twin_candidate(source: AltiumPcbRegion) -> bool:
    return (
        source.is_shapebased
        and source.region_kind == PcbRegionKind.COPPER
        and not source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
        and not source.hole_vertices
        and len(source.outline_vertices) >= 3
    )


def _region_twin_matches(
    source: AltiumPcbRegion,
    source_bounds: tuple[float, float, float, float],
    twin: AltiumPcbShapeBasedRegion,
) -> bool:
    return (
        twin.component_index == source.component_index
        and twin.kind == PcbRegionKind.COPPER
        and not twin.is_keepout
        and not twin.holes
        and _raw_bounds_overlap(source_bounds, _raw_region_bounds(twin.outline))
    )


def _raw_region_bounds(
    vertices: Sequence[RegionVertex] | Sequence[PcbExtendedVertex],
) -> tuple[float, float, float, float]:
    xs = [
        vertex.x_raw if isinstance(vertex, RegionVertex) else float(vertex.x)
        for vertex in vertices
    ]
    ys = [
        vertex.y_raw if isinstance(vertex, RegionVertex) else float(vertex.y)
        for vertex in vertices
    ]
    return min(xs), min(ys), max(xs), max(ys)


def _raw_bounds_overlap(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> bool:
    return (
        left[0] <= right[2]
        and right[0] <= left[2]
        and left[1] <= right[3]
        and right[1] <= left[3]
    )


def _legend_dashed_outline_item(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    source = candidate.source
    assert isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion))
    if _dashed_outline_has_unsupported_classification(source):
        return (), _source_diagnostic(
            "classified_region_resolution_pending",
            selector.layer_ref,
            source,
            "Dashed outline has unsupported classification or cutouts.",
        )
    unread = _unread_region_record(source, pcbdoc, selector.layer_ref)
    if unread is not None:
        return (), unread
    net, component, diagnostic = _source_relationships(
        source,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return (), diagnostic
    try:
        geometry = _region_record_geometry(source, holes=False)
    except ValueError as exc:
        return (), _failure_diagnostic(
            "invalid_legend_geometry", selector.layer_ref, source, exc
        )
    # A named region, a component's or a free one: Altium's IPC-2581 writes
    # it on the overlay, its Gerber does not; the item says which
    # it is and each output follows Altium's.
    item = DrawnItem(
        id=f"legend.{_region_record_collection(source)}.{candidate.collection_ordinal}",
        kind="named_region",
        ordinal=candidate.product_ordinal,
        layer_ref=selector.layer_ref,
        geometry=geometry,
        source_object=source,
        net=net,
        component=component,
    )
    return (item,), _carrier_unconfirmed(source, pcbdoc, selector.layer_ref)


def _dashed_outline_has_unsupported_classification(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
) -> bool:
    return (
        source.is_keepout
        or source.is_polygon_outline
        or source.is_board_cutout
        or _region_record_holes(source)
        or source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX
    )


def _legend_component_text_visibility(
    source: AltiumPcbText,
    component: AltiumPcbComponent,
    respect_component_text_visibility: bool,
) -> bool:
    """Whether a component text shows: its designator by the component's
    NAMEON, its comment by COMMENTON. Altium's reader reads no other switch
    (the Components6 record notes), as Rust ``text::left_out``."""

    if not respect_component_text_visibility:
        return True
    if source.is_designator:
        return component.name_on
    return component.comment_on


def _graphical_pad_items(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbPad,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    """A pad placed on an overlay or mechanical layer draws its own land
    there, at its saved size and shape, turned with the pad, as on a paste
    or solder-mask layer (captured in 26.10.1.6)."""

    layer, layer_diagnostic = _select_graphical_layer(stack, selector)
    if layer is None:
        return (), layer_diagnostic
    net, component, diagnostic = _source_relationships(
        source, pcbdoc, selector.layer_ref, footprint_sources=footprint_sources
    )
    if diagnostic is not None:
        return (), diagnostic
    try:
        land = resolve_direct_pad_land(source, layer, stack)
        if land is None or _land_has_zero_dimension(land):
            return (), None
        geometry, transform = _pad_land_geometry(land)
    except (PcbResolvedInputError, TypeError, ValueError) as exc:
        return (), _failure_diagnostic(
            "invalid_legend_geometry", selector.layer_ref, source, exc
        )
    item = DrawnItem(
        id=f"legend.pad.{candidate.collection_ordinal}",
        kind="pad_land",
        ordinal=candidate.product_ordinal,
        layer_ref=selector.layer_ref,
        geometry=geometry,
        source_object=source,
        net=net,
        component=component,
        source_to_board=transform,
    )
    return (item,), None


def _legend_direct_item(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
    graphical_arc_stack: PcbLayerContext | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    source = candidate.source
    assert isinstance(source, (AltiumPcbTrack, AltiumPcbArc, AltiumPcbFill))
    if _is_pure_keepout_direct_source(source):
        return (), _keepout_not_manufactured(selector.layer_ref, source)
    if source.is_keepout:
        return (), _source_diagnostic(
            "legend_classification_pending",
            selector.layer_ref,
            source,
            "Classified overlay source needs its owning resolver.",
        )
    # A polygon's outline and pour strokes on an overlay are drawn as saved,
    # but a shelved pour's: Altium's overlay films draw them, as the Rust
    # view does (``artwork::shelved_pour``).
    shelved = _shelved_pour_diagnostic(source, pcbdoc, selector.layer_ref)
    if shelved is not None:
        return (), shelved
    return _positive_graphical_direct_item(
        candidate,
        source,
        selector,
        pcbdoc,
        footprint_sources=footprint_sources,
        graphical_arc_stack=graphical_arc_stack,
    )


def _positive_graphical_direct_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbTrack | AltiumPcbArc | AltiumPcbFill,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
    graphical_arc_stack: PcbLayerContext | None = None,
) -> tuple[tuple[DrawnItem, ...], PcbFabDiagnostic | None]:
    not_a_number = _arc_angle_not_a_number(source, selector.layer_ref)
    if not_a_number is not None:
        return (), not_a_number
    net, component, diagnostic = _source_relationships(
        source,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return (), diagnostic
    recipe: ResolvedArcInput | None = None
    try:
        if isinstance(source, AltiumPcbFill):
            geometry, transform = _fill_geometry(source)
            kind: DrawnItemKind = "fill"
        elif (
            isinstance(source, AltiumPcbArc)
            and graphical_arc_stack is not None
            and not _is_full_circle_arc(source)
            and source.radius != 0
        ):
            geometry, recipe = _graphical_arc_route(
                candidate, source, selector, graphical_arc_stack, (net, component)
            )
            transform = GeomAffine2D.identity()
            kind = "route"
        else:
            geometry = _route_geometry(source)
            transform = GeomAffine2D.identity()
            # A track or arc is a route whatever its swept shape, a disk
            # included, as on copper and in Rust's view.
            kind = "route"
    except (TypeError, ValueError) as exc:
        return (), _failure_diagnostic(
            "invalid_legend_geometry", selector.layer_ref, source, exc
        )
    item = DrawnItem(
        id=f"legend.{candidate.collection_name[:-1]}.{candidate.collection_ordinal}",
        kind=kind,
        ordinal=candidate.product_ordinal,
        layer_ref=selector.layer_ref,
        geometry=geometry,
        source_object=source,
        net=net,
        component=component,
        source_to_board=transform,
        recipe=recipe,
    )
    return (item,), None


def _graphical_arc_input(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbArc,
    selector: LayerSelection,
    stack: PcbLayerContext,
    net: object | None,
    component: object | None,
) -> ResolvedArcInput:
    selected, diagnostic = _select_graphical_layer(stack, selector)
    if selected is None:
        assert diagnostic is not None
        raise ValueError(diagnostic.message)
    input_id = f"input.arc.{candidate.collection_ordinal}"
    # Graphical views own revision and membership, but no governed file locator.
    reason = "Graphical source has no governed file locator context."
    source_ref = UnresolvedSource(
        diagnostic_ref=_unresolved_diagnostic_id(input_id, reason), reason=reason
    )
    return _resolved_arc_input(
        source,
        input_id=input_id,
        source=source_ref,
        layer=_resolved_layer_binding(
            source.layer_state(), selected_layer=selected, layer_stack=stack
        ),
        source_net_ref=None if net is None else f"input.net.{source.net_index}",
        component_occurrence_ref=(
            None if component is None else f"input.component.{source.component_index}"
        ),
    )


def _graphical_arc_route(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbArc,
    selector: LayerSelection,
    stack: PcbLayerContext,
    owners: tuple[object | None, object | None],
) -> tuple[
    GeomArc2D | GeomSweptPath2D | GeomAnnulus2D | GeomDisk2D, ResolvedArcInput | None
]:
    """A graphical layer's arc and its recipe. An arc whose ends meet each
    other or its centre in whole nanometres is a route as on copper and the
    overlays, a dot of its width, as Altium's Gerber flashes it at the
    centre."""

    net, component = owners
    recipe = _graphical_arc_input(candidate, source, selector, stack, net, component)
    arc = _graphical_arc_geometry(recipe)
    if arc is None:
        return _route_geometry(source), None
    return arc, recipe


def _graphical_arc_geometry(recipe: ResolvedArcInput) -> GeomArc2D | None:
    """The arc of a graphical layer, ``None`` when its ends meet each other
    or its centre in whole nanometres."""

    width = pcb_internal_to_nm(recipe.width_source_units.selected_value)
    if width <= 0:
        raise DegenerateGeometryError(
            "Route width must remain positive after nanometer conversion."
        )
    radius = pcb_internal_to_nm(recipe.radius_source_units.selected_value)
    if radius <= 0:
        raise ValueError("Arc radius must remain positive after nanometer conversion.")
    start = float(recipe.start_angle_degrees.selected_value)
    end = float(recipe.end_angle_degrees.selected_value)
    sweep = _graphical_arc_sweep(start, end)
    center = _geom_point(
        recipe.center_x_source_units.selected_value,
        recipe.center_y_source_units.selected_value,
    )
    first = _arc_point(center, radius, start)
    last = _arc_point(center, radius, start + sweep)
    if first == last or first == center or last == center:
        return None
    return GeomArc2D(
        center=Coordinate2D(center.x, center.y),
        rx=radius,
        ry=radius,
        start_angle=start % 360.0,
        sweep_angle=sweep,
        x_rot=0.0,
    )


def _graphical_arc_sweep(start: float, end: float) -> float:
    if not math.isfinite(start) or not math.isfinite(end):
        raise ValueError("Arc angles must be finite.")
    raw_sweep = end - start
    if abs(raw_sweep) > 360.0 + 1e-12:
        raise ValueError("Arc sweep exceeds 360 degrees.")
    sweep = raw_sweep % 360.0
    if math.isclose(sweep, 0.0, abs_tol=1e-12):
        if not math.isclose(raw_sweep, 0.0, abs_tol=1e-12):
            # A saved sweep of 360 degrees is a full circle.
            return 360.0
        raise ValueError("Arc sweep must be nonzero.")
    return sweep


def _single_copper_item(
    candidate: _CopperSourceCandidate,
    *,
    selector: LayerSelection,
    layer: PcbContextLayer,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    footprint_sources: frozenset[int] | None = None,
    omit_drilled_away_inner_lands: bool = False,
    backdrill_start_lands: BackdrillStartLands = "draw",
    span_of: _SpanOf | None = None,
) -> tuple[DrawnItem | tuple[DrawnItem, ...] | None, PcbFabDiagnostic | None]:
    source = candidate.source
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        backing_result = _custom_pad_backing_result(
            candidate, source, selector.layer_ref, pcbdoc
        )
        if backing_result is not None:
            return backing_result
    if isinstance(source, AltiumPcbPolygon):
        return _polygon_definition_result(candidate, source, selector, pcbdoc)
    if isinstance(source, AltiumPcbRegion) and (
        region_result := _classic_region_result(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
    ):
        return region_result
    if isinstance(source, AltiumPcbPad):
        return _pad_item(
            candidate,
            source,
            layer,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
            omit_drilled_away_inner_lands=omit_drilled_away_inner_lands,
        )
    if isinstance(source, AltiumPcbVia):
        return _via_item(
            candidate,
            source,
            layer,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
            backdrill_start_lands=backdrill_start_lands,
            span_of=span_of,
        )
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        return _realized_polygon_item(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
    if isinstance(source, AltiumPcbFill):
        return _fill_item(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
    return _route_item(candidate, selector, pcbdoc, layer_stack)


def _classic_region_result(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None] | None:
    """The copper result of a classic region row, or ``None`` when it is not one
    the view resolves here (it then reaches the route fallback)."""

    if source.region_kind in {
        PcbRegionKind.POLYGON_CUTOUT,
        PcbRegionKind.BOARD_CUTOUT,
    }:
        return None, None
    if _keepout_region_row(candidate, source):
        # Keepout-classified sources are design constraint objects, never
        # manufactured copper: left out with the info a keepout track, arc
        # or fill gets, on each layer it is left out of.
        return None, _keepout_not_manufactured(selector.layer_ref, source)
    if _plain_copper_region(candidate, source, pcbdoc):
        unread = _unread_region_record(source, pcbdoc, selector.layer_ref)
        if unread is not None:
            return None, unread
        return _classic_region_item(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
    return None


def _plain_copper_region(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion,
    pcbdoc: AltiumPcbDoc,
) -> bool:
    """An ordinary copper region row of no polygon.

    Boards save an ordinary region twice, as Regions6 and its ShapeBasedRegions6
    twin; index time leaves the record Altium does not read to the other
    (``_regions_left_to_twins``). Library footprints save only the classic
    record, and older boards may too; its contour is then the region.
    """

    return (
        candidate.layer_scope == "exact"
        and source.region_kind == PcbRegionKind.COPPER
        and not source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
        and not _names_existing_polygon(source, pcbdoc)
    )


def _classic_region_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    net, component, diagnostic = _source_relationships(
        source, pcbdoc, selector.layer_ref, footprint_sources=footprint_sources
    )
    if diagnostic is not None:
        return None, diagnostic
    try:
        geometry = _classic_region_geometry(source)
    except ValueError as exc:
        return None, _failure_diagnostic(
            "invalid_region_geometry", selector.layer_ref, source, exc
        )
    item = DrawnItem(
        id=f"region.region.{candidate.collection_ordinal}",
        kind="region",
        ordinal=candidate.product_ordinal,
        layer_ref=selector.layer_ref,
        geometry=geometry,
        source_object=source,
        net=net,
        component=component,
    )
    return item, _carrier_unconfirmed(source, pcbdoc, selector.layer_ref)


def _keepout_region_row(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion,
) -> bool:
    """A keepout copper region row of no polygon."""

    return (
        candidate.layer_scope == "exact"
        and source.region_kind == PcbRegionKind.COPPER
        and source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
        and source.polygon_index == _UNCLASSIFIED_POLYGON_INDEX
    )


def _custom_pad_backing_result(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    layer_ref: PcbLayerRef,
    pcbdoc: AltiumPcbDoc,
) -> tuple[None, PcbFabDiagnostic | None] | None:
    if candidate.custom_attachments:
        return _attached_custom_region_result(candidate, layer_ref, pcbdoc)
    if "PADINDEX" in source.properties:
        # Altium links a Region saved with a PadIndex that no pad takes to no
        # pad and draws it nowhere: a warning, not a failure of the layer,
        # stated by the record Altium reads, as in the Rust view.
        if _region_carrier(source, pcbdoc) == "not_read":
            return None, None
        return None, _unattached_custom_region_note(source, layer_ref)
    return None


def _unattached_custom_region_note(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion, layer_ref: PcbLayerRef
) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code="custom_pad_attachment_unresolved",
        severity="warning",
        message=(
            "A Region saving a PADINDEX that no custom pad of the board "
            "takes; Altium links it to no pad and draws it nowhere."
        ),
        layer_ref=layer_ref,
        source_object=source,
    )


def _attached_custom_region_result(
    candidate: _CopperSourceCandidate,
    layer_ref: PcbLayerRef,
    pcbdoc: AltiumPcbDoc,
) -> tuple[None, PcbFabDiagnostic | None]:
    if len(candidate.custom_attachments) != 1:
        return None, _custom_body_warning(
            "custom_pad_attachment_ambiguous",
            layer_ref,
            candidate.source,
            "Saved custom pad body is attached to more than one anchor.",
        )
    pad_index, attached_layer = candidate.custom_attachments[0]
    try:
        expected_ref = PcbLayerRef.from_legacy(PcbLayer(attached_layer))
    except (TypeError, ValueError):
        expected_ref = None
    if candidate.layer_scope != "exact" or layer_ref != expected_ref:
        return None, _custom_body_warning(
            "custom_pad_attachment_layer_mismatch",
            layer_ref,
            candidate.source,
            "Saved custom pad body layer differs from its attachment layer; the "
            "pad draws its one shape on its own copper.",
        )
    if not 0 <= pad_index < len(pcbdoc.pads):
        return None, _source_diagnostic(
            "custom_pad_anchor_missing",
            layer_ref,
            candidate.source,
            "Saved custom pad body has no existing anchor pad.",
        )
    anchor_ref, anchor_scope = _candidate_layer_scope("pads", pcbdoc.pads[pad_index])
    if anchor_scope != "all" and (anchor_scope != "exact" or anchor_ref != layer_ref):
        return None, _custom_body_warning(
            "custom_pad_attachment_layer_mismatch",
            layer_ref,
            candidate.source,
            "Saved custom pad body is outside its anchor pad layer scope; the pad "
            "draws its one shape on its own copper.",
        )
    return None, None


def _custom_body_warning(
    code: str, layer_ref: PcbLayerRef, source: object, message: str
) -> PcbFabDiagnostic:
    """A custom pad body that contradicts its pad: drawn as saved, which is the
    pad's one shape on its own copper, with a warning; never a failure."""

    return PcbFabDiagnostic(
        code=code,
        severity="warning",
        message=message,
        layer_ref=layer_ref,
        source_object=source,
    )


def _text_items(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    truetype_renderer: TrueTypeTextRenderer | None,
    truetype_font_resolver: _EmbeddedFontResolver | None,
    project_parameters_ci: Mapping[str, str],
    *,
    allow_component_text: bool = False,
    footprint_sources: frozenset[int] | None = None,
    respect_component_text_visibility: bool = True,
    barcode_renderer: BarcodeRenderer | None = None,
    keepout_texts: KeepoutTexts = "omit",
) -> tuple[tuple[DrawnItem, ...], _SourceNotes]:
    """A text's items by the one text rule, and the warning it carries where
    that rule is not yet checked against Altium for this kind of text.

    ``allow_component_text`` says the designator and comment rule has been
    checked on this layer, as it has on the overlays."""

    left_out = _keepout_text_left_out(source, selector, keepout_texts)
    if left_out is not None:
        return (), left_out
    if footprint_sources is not None:
        diagnostic = _footprint_membership_diagnostic(
            source, footprint_sources, selector.layer_ref
        )
        if diagnostic is not None:
            return (), diagnostic
        allow_component_text = True
    elif not _component_text_shown(source, pcbdoc, respect_component_text_visibility):
        # As in the Rust view (``text::left_out``), an info says why.
        return (), _info_diagnostic(
            "component_text_hidden",
            "The component hides its designator."
            if source.is_designator
            else "The component hides its comment.",
            selector.layer_ref,
            source,
        )
    rendered_source, admission = _admitted_text_source(
        candidate,
        source,
        selector,
        layer_stack,
        pcbdoc,
        project_parameters_ci,
        allow_component_text,
        footprint_sources=footprint_sources,
    )
    if rendered_source is None:
        return (), admission
    rendered_source = _drawn_from_snap_point(
        rendered_source, truetype_renderer, truetype_font_resolver, barcode_renderer
    )
    net, component, diagnostic = _text_relationships(
        source,
        selector,
        pcbdoc,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return (), diagnostic
    items, failure = _render_admitted_texts(
        candidate,
        rendered_source,
        selector,
        net,
        component,
        truetype_renderer,
        truetype_font_resolver,
        barcode_renderer=barcode_renderer,
    )
    if failure is not None:
        code, detail = failure
        if code == _TEXT_WITHOUT_INK:
            return (), PcbFabDiagnostic(
                code=code,
                severity="info",
                message=detail,
                layer_ref=selector.layer_ref,
                source_object=source,
            )
        return (), _source_diagnostic(code, selector.layer_ref, source, detail)
    if rendered_source is not source:
        items = tuple(replace(item, source_object=source) for item in items)
    return items, admission


def _keepout_text_left_out(
    source: AltiumPcbText, selector: LayerSelection, keepout_texts: KeepoutTexts
) -> PcbFabDiagnostic | None:
    """The info a keepout Text left out carries, or None when it is drawn.

    A keepout Text restricts routing and is not manufactured, so by default
    it is left out on every layer but the Keep-Out layer, where the keepout
    flag changes nothing, as for keepout tracks, arcs, fills and regions.
    Altium's Gerber and IPC-2581 draw it on its layer; ``"draw"`` draws it
    so."""

    if keepout_texts == "draw" or not source.is_keepout:
        return None
    if selector.layer_ref == PcbLayerRef.from_legacy(PcbLayer.KEEPOUT):
        return None
    return PcbFabDiagnostic(
        code="keepout_text_not_manufactured",
        severity="info",
        message=(
            "A keepout Text restricts routing and is not manufactured, so it is"
            " left out; keepout_texts='draw' draws it, as Altium's outputs do."
        ),
        layer_ref=selector.layer_ref,
        source_object=source,
    )


def _drawn_from_snap_point(
    source: AltiumPcbText,
    renderer: TrueTypeTextRenderer | None,
    font_resolver: _EmbeddedFontResolver | None,
    barcode_renderer: BarcodeRenderer | None,
) -> AltiumPcbText:
    """The text where Altium draws it: a Text whose justification is marked
    valid from its snap point, whatever its saved X/Y, on the box of the text
    as drawn here, its special strings resolved."""

    if source.font_type == 1 and renderer is None:
        return source

    def render(local: AltiumPcbText) -> StrokeTextResult | TextPolygonResult | None:
        if local.font_type == 0:
            return render_pcb_text(
                local, stroke_advance_adjustments=legend_stroke_advances(local)
            )
        return render_pcb_text(
            local,
            truetype_renderer=renderer,
            barcode_renderer=barcode_renderer,
            font_resolver=font_resolver,
            truetype_gdi_placement=_gdi_font_placement(local, renderer, font_resolver),
        )

    try:
        position = pcb_text_position_from_snap_point(source, render)
    except (ArithmeticError, TypeError, ValueError):
        # The drawing reports the text it cannot draw.
        return source
    if position is None or position == (source.x, source.y):
        return source
    placed = copy(source)
    placed.x, placed.y = position
    return placed


def _component_text_shown(
    source: AltiumPcbText, pcbdoc: AltiumPcbDoc, respect_visibility: bool
) -> bool:
    """Whether a text is drawn by its component's visibility switches.

    A component's designator and comment texts follow its Name and Comment
    switches; other texts, and a component text whose owner is not on the
    board, are drawn."""

    if not respect_visibility or not (source.is_designator or source.is_comment):
        return True
    index = source.component_index
    if not isinstance(index, int) or not 0 <= index < len(pcbdoc.components):
        return True
    return _legend_component_text_visibility(source, pcbdoc.components[index], True)


def _admitted_text_source(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    layer_stack: PcbLayerContext,
    pcbdoc: AltiumPcbDoc,
    project_parameters_ci: Mapping[str, str],
    allow_component_text: bool,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[AltiumPcbText | None, _SourceNotes]:
    """The text as drawn, its special strings resolved, with its warnings;
    or no text, with the error when it cannot be drawn."""

    diagnostic = _text_content_diagnostic(
        source, selector.layer_ref
    ) or _text_context_diagnostic(candidate, source, selector, layer_stack)
    if diagnostic is not None:
        return None, diagnostic
    rendered_source = _project_resolved_text_source(
        source,
        pcbdoc,
        project_parameters_ci,
        layer_stack,
        footprint_sources=footprint_sources,
        output_strings=selector.output_strings,
    )
    if not rendered_source.text_content.strip(_BLANK_TEXT):
        # A text that resolves to nothing draws nothing, as a saved empty text.
        # Other spaces are drawn: the stroke fonts have ink for the no-break
        # space.
        return None, None
    rendered_source, font_warning = _clamped_stroke_font_text(
        rendered_source, source, selector.layer_ref
    )
    degenerate = _degenerate_text(rendered_source)
    if degenerate is not None:
        return None, _info_diagnostic(
            "degenerate_geometry_skipped", degenerate, selector.layer_ref, source
        )
    diagnostic = _text_input_diagnostic(rendered_source, selector.layer_ref)
    if diagnostic is not None:
        return None, replace(diagnostic, source_object=source)
    return rendered_source, _collapsed(
        (
            *_notes(font_warning),
            *_text_warnings(
                rendered_source, source, selector.layer_ref, allow_component_text
            ),
        )
    )


# The stroke fonts a Text's saved font id names.
_STROKE_FONT_NAMES = {1: "Default", 2: "Sans Serif", 3: "Serif"}


def _clamped_stroke_font_text(
    rendered: AltiumPcbText, source: AltiumPcbText, layer_ref: PcbLayerRef
) -> tuple[AltiumPcbText, PcbFabDiagnostic | None]:
    """A stroke Text whose saved font id names no font, as Altium draws it.

    Altium keeps the saved id, and its stroke-font picker clamps it: an id
    below 1 draws Default and one above 3 draws Serif. Such a Text is drawn
    in that font, with a warning; any other Text is returned as it is."""

    font = rendered.stroke_font_type
    if (
        rendered.font_type != 0
        or isinstance(font, bool)
        or not isinstance(font, int)
        or font in _STROKE_FONT_NAMES
    ):
        return rendered, None
    drawn = copy(rendered)
    drawn.stroke_font_type = 1 if font < 1 else 3
    return drawn, PcbFabDiagnostic(
        code="stroke_font_id_unnamed",
        severity="warning",
        message=f"The stroke text saves font id {font}, which names no font; it "
        f"is drawn with the {_STROKE_FONT_NAMES[drawn.stroke_font_type]} stroke "
        "font, as Altium draws it.",
        layer_ref=layer_ref,
        source_object=source,
    )


# A TrueType text whose glyphs have no outline draws nothing, as Altium's
# Gerber and IPC-2581 draw nothing for it: an info, not an error.
_TEXT_WITHOUT_INK = "text_without_ink"
_TEXT_WITHOUT_INK_MESSAGE = (
    "The text's glyphs have no outline in its font, so it draws nothing, as"
    " Altium draws nothing for it."
)


def _render_admitted_texts(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    net: object | None,
    component: object | None,
    truetype_renderer: TrueTypeTextRenderer | None,
    truetype_font_resolver: _EmbeddedFontResolver | None,
    *,
    barcode_renderer: BarcodeRenderer | None = None,
) -> tuple[tuple[DrawnItem, ...], tuple[str, str] | None]:
    if source.font_type == 0:
        return _render_text_strokes(candidate, source, selector, net, component)
    if source.font_type == 1 and truetype_renderer is None:
        raise RuntimeError("TrueType text renderer was not prepared.")
    return _render_text_outlines(
        candidate,
        source,
        selector,
        net,
        component,
        truetype_renderer,
        truetype_font_resolver,
        barcode_renderer=barcode_renderer,
    )


class _ProjectParametersWithForbidden(dict[str, str]):
    """Case-insensitive special-string parameter map carrying forbidden names."""

    __slots__ = ("forbidden_names",)

    def __init__(
        self,
        values: Mapping[str, str],
        forbidden_names: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(values)
        self.forbidden_names = forbidden_names


def _project_resolved_text_source(
    source: AltiumPcbText,
    pcbdoc: AltiumPcbDoc,
    project_parameters_ci: Mapping[str, str],
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
    output_strings: PcbFabOutputStrings | None = None,
) -> AltiumPcbText:
    content = source.text_content
    if not isinstance(content, str) or "." not in content:
        return source
    # The output's own values come before project parameters, as the board's
    # do, and a component Text's own designator and comment before them all.
    values = {
        **project_parameters_ci,
        **(output_strings.special_strings() if output_strings is not None else {}),
        **_board_special_strings(source, pcbdoc, layer_stack),
        **_component_special_strings(
            source, pcbdoc, footprint_sources=footprint_sources
        ),
    }
    forbidden_names: frozenset[str] = getattr(
        project_parameters_ci, "forbidden_names", frozenset()
    )
    resolved = substitute_pcb_special_strings(
        content,
        values,
        multiline=bool(source.is_frame),
        forbidden_names=forbidden_names,
    )
    if resolved == content:
        return source
    result = copy(source)
    result.text_content = resolved
    return result


def _text_layer_name(source: AltiumPcbText, layer_stack: PcbLayerContext) -> str | None:
    """The name of a Text's own layer, as Altium writes its `.Layer_Name`.

    The Text's V7 layer names it: a Mechanical 17 to 32 Text saves the legacy
    layer byte of Mechanical 16 (72), and Altium's Gerber writes "M18 Embedded
    Assembly" for one on Mechanical 18, not Mechanical 16's name.
    """

    layer_id = layer_stack.resolve(source.layer_ref()).found
    if layer_id is not None:
        layer = layer_stack.layer(layer_id)
        if layer.key and layer.name:
            return layer.name
    try:
        legacy_ref = PcbLayerRef.from_legacy(source.layer)
    except (ValueError, TypeError):
        return None
    legacy_id = layer_stack.resolve(legacy_ref).found
    if legacy_id is not None:
        layer = layer_stack.layer(legacy_id)
        if layer.key and layer.name:
            return layer.name
    return None


def _board_special_strings(
    source: AltiumPcbText, pcbdoc: AltiumPcbDoc, layer_stack: PcbLayerContext
) -> dict[str, str]:
    """The board special strings Altium resolves without a project, keyed in
    lower case as project parameters are: the name of the text's own layer,
    the PcbDoc's file name and the board's pad and hole counts
    (``_board_counts``). A project parameter of the same name is not
    checked against Altium; the board value is used."""

    values: dict[str, str] = dict(_board_counts(pcbdoc))
    layer_name = _text_layer_name(source, layer_stack)
    if not layer_name:
        layer_name = next(
            (
                name
                for layer, name in DRILL_LAYER_NAMES.items()
                if layer.value == source.layer
            ),
            None,
        )
    if layer_name:
        values["layer_name"] = layer_name
    if pcbdoc.filepath is not None:
        values["pcb_file_name_no_path"] = pcbdoc.filepath.name
    return values


def _component_special_strings(
    source: AltiumPcbText,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> dict[str, str]:
    """A component Text's own special strings, keyed in lower case as
    project parameters are: `.Designator`, the component's designator, and
    `.Comment`, the content of its comment Text (Altium's Gerbers draw each
    `.Comment` on their Value layers as the component's comment).

    They resolve through Altium's special-string tokenizer like any other
    name (`substitute_pcb_special_strings`): a single-line Text that is
    `.Designator` draws the designator, and a text frame converts its names
    in place, so a frame saving `.Designator` and the line break of its last
    line draws the designator and that break. A single-line `.Designator `
    with a trailing space looks up the name `Designator ` and is drawn as
    written; ` .Designator` draws a space and the designator."""
    if footprint_sources is not None:
        return {}
    index = source.component_index
    if (
        isinstance(index, bool)
        or not isinstance(index, int)
        or not 0 <= index < len(pcbdoc.components)
    ):
        return {}
    values: dict[str, str] = {}
    designator = pcbdoc.components[index].designator
    if designator:
        values["designator"] = designator
    comment = _component_comments(pcbdoc).get(index)
    if comment:
        values["comment"] = comment
    return values


_COMMENTS: WeakKeyDictionary[AltiumPcbDoc, dict[int, str]] = WeakKeyDictionary()
_COUNTS: WeakKeyDictionary[AltiumPcbDoc, dict[str, str]] = WeakKeyDictionary()


def _board_counts(pcbdoc: AltiumPcbDoc) -> dict[str, str]:
    """`.Pad_Count` and `.Hole_Count` as Altium counts them, written as
    decimal integers.

    Both read the board's primitive counter (the Texts6 record notes,
    "Special Strings"): `.Pad_Count` is every pad, and `.Hole_Count` every
    via and every pad whose hole is round and of positive size, plated or
    not; slotted and square holes are counted apart.
    """

    counts = _COUNTS.get(pcbdoc)
    if counts is None:
        pads = pcbdoc.pads
        round_holes = sum(
            1 for pad in pads if int(pad.hole_shape or 0) == 0 and pad.hole_size > 0
        )
        counts = {
            "pad_count": str(len(pads)),
            "hole_count": str(len(pcbdoc.vias) + round_holes),
        }
        _COUNTS[pcbdoc] = counts
    return counts


def _component_comments(pcbdoc: AltiumPcbDoc) -> dict[int, str]:
    """Each component's comment: its first comment Text's content."""
    comments = _COMMENTS.get(pcbdoc)
    if comments is None:
        comments = {}
        for text in pcbdoc.texts:
            index = text.component_index
            if (
                text.is_comment
                and isinstance(index, int)
                and not isinstance(index, bool)
            ):
                comments.setdefault(index, text.text_content)
        _COMMENTS[pcbdoc] = comments
    return comments


def _text_relationships(
    source: AltiumPcbText,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[object | None, object | None, PcbFabDiagnostic | None]:
    if footprint_sources is not None:
        return (
            None,
            None,
            _footprint_membership_diagnostic(
                source, footprint_sources, selector.layer_ref
            ),
        )
    net, diagnostic = _indexed_relationship(
        source.net_index,
        pcbdoc.nets,
        relation="net",
        layer_ref=selector.layer_ref,
        source=source,
    )
    if diagnostic is not None:
        return None, None, diagnostic
    component, diagnostic = _indexed_relationship(
        source.component_index,
        pcbdoc.components,
        relation="component",
        layer_ref=selector.layer_ref,
        source=source,
    )
    if diagnostic is not None:
        return None, None, diagnostic
    return net, component, None


def _millimeters_to_internal(value: float) -> int:
    """Millimetres to Altium internal units (10000 per mil)."""

    return round(value * 10000 / 0.0254)


def _render_text_strokes(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    net: object | None,
    component: object | None,
) -> tuple[tuple[DrawnItem, ...], tuple[str, str] | None]:
    try:
        rendered = render_pcb_text(
            source, stroke_advance_adjustments=legend_stroke_advances(source)
        )
        if not isinstance(rendered, StrokeTextResult):
            raise ValueError("Stroke text did not resolve to swept-path geometry.")
        width = _millimeters_to_nm(rendered.stroke_width_mm)
        if width <= 0:
            raise ValueError("Text stroke width collapses after nanometer conversion.")
        items = tuple(
            _text_stroke_item(
                candidate,
                source,
                selector,
                line,
                _ordinal_token(line_ordinal, len(rendered.lines)),
                width,
                net,
                component,
            )
            for line_ordinal, line in enumerate(rendered.lines)
        )
    except (ArithmeticError, TypeError, ValueError) as exc:
        return (), (
            "invalid_text_geometry",
            str(exc),
        )
    if not items:
        return (), (
            "invalid_text_geometry",
            "Visible stroke text resolved to no analytic geometry.",
        )
    return items, None


def _gdi_font_placement(
    source: AltiumPcbText,
    renderer: TrueTypeTextRenderer | None,
    font_resolver: _EmbeddedFontResolver | None,
) -> GdiFontPlacement | None:
    """Altium's GDI layout, the same for every TrueType text."""

    if renderer is None or source.font_type != 1:
        return None
    return renderer.gdi_font_placement(
        source.font_name or "Arial",
        source.height,
        is_bold=source.is_bold,
        is_italic=source.is_italic,
        font_resolver=font_resolver,
    )


def _render_text_outlines(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    net: object | None,
    component: object | None,
    renderer: TrueTypeTextRenderer | None,
    font_resolver: _EmbeddedFontResolver | None,
    *,
    barcode_renderer: BarcodeRenderer | None = None,
) -> tuple[tuple[DrawnItem, ...], tuple[str, str] | None]:
    try:
        rendered = render_pcb_text(
            source,
            truetype_renderer=renderer,
            barcode_renderer=barcode_renderer,
            font_resolver=font_resolver,
            truetype_gdi_placement=_gdi_font_placement(source, renderer, font_resolver),
        )
        if not isinstance(rendered, TextPolygonResult):
            raise ValueError("TrueType text did not resolve to planar regions.")
        tagged_polygons = tuple(
            (char_index, polygon)
            for char_index, character in enumerate(rendered.characters)
            for polygon in character
        )
        if not tagged_polygons:
            # Glyphs with an advance and no outline: Altium's Gerber and
            # IPC-2581 draw nothing for them.
            return (), (_TEXT_WITHOUT_INK, _TEXT_WITHOUT_INK_MESSAGE)
        tagged_items = tuple(
            (char_index, item)
            for region_ordinal, (char_index, polygon) in enumerate(tagged_polygons)
            if (
                item := _text_outline_item(
                    candidate,
                    source,
                    selector,
                    polygon.outline,
                    polygon.holes,
                    _ordinal_token(region_ordinal, len(tagged_polygons)),
                    net,
                    component,
                )
            )
            is not None
        )
        items = _valid_text_outlines(
            tagged_items,
            union_glyphs=source.font_type != 2 and not source.is_inverted,
        )
    # Font engines raise backend-specific ordinary exceptions (including
    # FreeType's FT_Exception). Keep that failure source-scoped at this boundary.
    except Exception as exc:
        return (), ("invalid_text_geometry", str(exc))
    if not items:
        return (), (
            "invalid_text_geometry",
            "Visible TrueType text resolved to no analytic geometry.",
        )
    return items, None


def _text_context_diagnostic(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    layer_stack: PcbLayerContext,
) -> PcbFabDiagnostic | None:
    detail = _text_context_pending_detail(candidate, layer_stack)
    if detail is None:
        return None
    return _source_diagnostic(
        "text_geometry_pending",
        selector.layer_ref,
        source,
        detail,
    )


def _confirmed_matrix_barcode(source: AltiumPcbText) -> bool:
    """A QR code or Data Matrix, checked against Altium's Gerber, unframed or in a
    left-bottom frame."""

    return source.barcode_kind in (2, 3) and (
        not source.is_frame or source.effective_justification == 3
    )


# Text kinds the one text rule draws before it is checked against an Altium
# capture for them. Inverted and framed TrueType text is drawn by the shared
# knockout and frame rule (the GDI glyph path). An inverted stroke-font Text is
# its plain strokes: Altium's Gerber and IPC-2581 draw no knockout for it, with
# or without an inverted rectangle or margin, in any stroke font (Altium
# Designer 25 and 26). Framed stroke text in any stroke font is laid out as
# Altium's multiline text. With keepout_texts='draw' a keepout Text is drawn on
# its own layer, as Altium's Gerber and IPC-2581 draw keepout text of either
# font, free or a component's.
_UNCONFIRMED_TEXT_KINDS: tuple[tuple[Callable[[AltiumPcbText], bool], str], ...] = (
    (
        lambda source: (
            source.font_type == 2
            and source.barcode_kind not in _LINEAR_BARCODE_NAMES
            and not _confirmed_matrix_barcode(source)
        ),
        "Barcode text",
    ),
    (
        lambda source: source.font_type not in {0, 1, 2},
        "Text of an unknown font kind, drawn as TrueType,",
    ),
    (
        lambda source: (
            source.is_offset_border and (source.is_frame or source.is_inverted)
        ),
        "Text with an offset border",
    ),
    (lambda source: source.is_polygon_outline, "Polygon-outline text"),
)


_TextFontKey: TypeAlias = tuple[str, bool, bool]


def _text_font_key(source: AltiumPcbText) -> _TextFontKey | None:
    """The family and style a text's glyphs draw from: its TrueType face, or a
    barcode's caption face (regular, as Altium reads it); none for stroke
    text and a barcode without a caption."""

    if source.font_type == 0:
        return None
    if source.font_type == 2:
        if not source.barcode_show_text:
            return None
        return (source.barcode_font_name or "Arial", False, False)
    return (source.font_name or "Arial", bool(source.is_bold), bool(source.is_italic))


def _text_warnings(
    rendered: AltiumPcbText,
    source: AltiumPcbText,
    layer_ref: PcbLayerRef,
    allow_component_text: bool,
) -> tuple[PcbFabDiagnostic, ...]:
    """Every warning a drawn Text raises: text_rule_unconfirmed for a kind
    no capture checks, and special_string_unresolved for a special string
    with no value; each applies on its own, as in the Rust view."""

    warnings: list[PcbFabDiagnostic] = []
    kind = _unconfirmed_text_kind(rendered, allow_component_text, layer_ref)
    if kind is not None:
        warnings.append(
            PcbFabDiagnostic(
                code="text_rule_unconfirmed",
                severity="warning",
                message=f"{kind} is drawn by the general text rule, which is not "
                "yet checked against Altium for this kind of text.",
                layer_ref=layer_ref,
                source_object=source,
            )
        )
    unresolved = _unresolved_special_string_warning(rendered, source, layer_ref)
    if unresolved is not None:
        warnings.append(unresolved)
    return tuple(warnings)


# A source's diagnostics: one, several (a Text's warnings), or none.
_SourceNotes: TypeAlias = PcbFabDiagnostic | tuple[PcbFabDiagnostic, ...] | None


def _notes(value: _SourceNotes) -> tuple[PcbFabDiagnostic, ...]:
    if value is None:
        return ()
    return value if isinstance(value, tuple) else (value,)


def _collapsed(notes: tuple[PcbFabDiagnostic, ...]) -> _SourceNotes:
    if not notes:
        return None
    return notes[0] if len(notes) == 1 else notes


# The 1D barcode kinds (Texts6 BarCodeKind) and their names in a warning.
_LINEAR_BARCODE_NAMES = {0: "Code 39", 1: "Code 128"}
_SOLDER_MASK_LAYERS = frozenset({PcbLayer.TOP_SOLDER, PcbLayer.BOTTOM_SOLDER})
_OVERLAY_LAYERS = frozenset({PcbLayer.TOP_OVERLAY, PcbLayer.BOTTOM_OVERLAY})
# The longest Code 39 content Altium's captures draw; Code 128 is drawn at
# every length captured, up to 200 characters.
_CONFIRMED_BARCODE_CHARACTERS = 80


def _unconfirmed_barcode_factors(
    source: AltiumPcbText, layer_ref: PcbLayerRef
) -> tuple[str, ...]:
    """What no Altium capture confirms of a 1D barcode drawn on a layer, in a
    fixed order; none for a configuration the captures draw: Code 128 on
    copper, paste, the overlays and a solder mask layer, rotated and mirrored,
    framed and inverted on an overlay, of any length; unrotated Code 39 on
    copper and a mechanical layer, mirrored and inverted on Bottom Layer, of
    up to 80 characters."""

    kind = source.barcode_kind
    layer = layer_ref.legacy_layer
    rotation = float(source.rotation)
    factors: list[str] = []
    if kind == 0 and (
        not math.isfinite(rotation)
        or not math.isclose(math.remainder(rotation, 360.0), 0.0, abs_tol=1e-9)
    ):
        factors.append("rotated")
    if kind == 0 and layer in _SOLDER_MASK_LAYERS:
        factors.append("on a solder mask layer")
    if len(source.text_content) > _CONFIRMED_BARCODE_CHARACTERS and kind == 0:
        factors.append(f"over {_CONFIRMED_BARCODE_CHARACTERS} characters")
    if source.is_frame and kind == 0:
        factors.append("framed")
    if source.barcode_inverted and kind == 1 and layer not in _OVERLAY_LAYERS:
        factors.append("inverted off the overlays")
    return tuple(factors)


def _unconfirmed_text_kind(
    source: AltiumPcbText, allow_component_text: bool, layer_ref: PcbLayerRef
) -> str | None:
    if source.font_type == 2 and source.barcode_kind in _LINEAR_BARCODE_NAMES:
        factors = _unconfirmed_barcode_factors(source, layer_ref)
        if factors:
            name = _LINEAR_BARCODE_NAMES[source.barcode_kind]
            return f"{name} barcode text ({', '.join(factors)})"
    for applies, kind in _UNCONFIRMED_TEXT_KINDS:
        if applies(source):
            return kind
    if (source.is_designator or source.is_comment) and not allow_component_text:
        return "Component designator or comment text off the overlays"
    return None


def _text_context_pending_detail(
    candidate: _CopperSourceCandidate,
    layer_stack: PcbLayerContext,
) -> str | None:
    if candidate.layer_scope != "exact":
        return "Text layer identity is unresolved."
    return None


# Special strings Altium resolves only when it writes an output:
# .Application_BuildNumber is the writing build, .Plot_File_Name the output
# printout's (the Gerber writes the layer's name), .Print_Date and
# .Print_Time the moment of output, and .Print_Scale the output's scale. A
# product requested with a PcbFabOutputStrings draws the name, date and time
# strings with its values; the rest are drawn as written.
_OUTPUT_TIME_SPECIAL_STRINGS = frozenset(
    {
        ".application_buildnumber",
        ".plot_file_name",
        ".printout_name",
        ".print_date",
        ".print_scale",
        ".print_time",
    }
)


def _unresolved_special_string_warning(
    rendered: AltiumPcbText, source: AltiumPcbText, layer_ref: PcbLayerRef
) -> PcbFabDiagnostic | None:
    # Altium's manufacturing output draws a special string it has no value for
    # as written. Without release context .ItemAndRevision is drawn as written
    # too, which is what it means there, so it is not a missing value. A
    # single-line text that starts with "." is one special string
    # (substitute_pcb_special_strings).
    content = rendered.text_content
    found = (
        [content]
        if content.startswith(".") and not source.is_frame
        else _SPECIAL_STRING_TOKEN.findall(content)
    )
    tokens = [token for token in found if token.casefold() != ".itemandrevision"]
    if not tokens:
        return None
    if tokens[0].casefold() in _OUTPUT_TIME_SPECIAL_STRINGS:
        return PcbFabDiagnostic(
            code="special_string_at_output",
            severity="info",
            message=f"Altium resolves {tokens[0]} only when it writes an output "
            "(the writing build, the output file's name, the printout's name, "
            "the print date and time or the print scale), so it is drawn as "
            "written. A layer drawn with its output strings (PcbFabOutputStrings), "
            "or a project parameter of the same name, gives it a value.",
            layer_ref=layer_ref,
            source_object=source,
        )
    return PcbFabDiagnostic(
        code="special_string_unresolved",
        severity="warning",
        message=f"Special string {', '.join(tokens)} has no value, so it is drawn "
        "as written, as Altium draws it. Project parameters give it a value.",
        layer_ref=layer_ref,
        source_object=source,
    )


def _text_input_diagnostic(
    source: AltiumPcbText,
    layer_ref: PcbLayerRef,
) -> PcbFabDiagnostic | None:
    failure = _text_input_failure(source)
    if failure is None:
        return None
    detail, code = failure
    return _source_diagnostic(code, layer_ref, source, detail)


def _text_content_diagnostic(
    source: AltiumPcbText,
    layer_ref: PcbLayerRef,
) -> PcbFabDiagnostic | None:
    if not isinstance(source.text_content, str):
        return _source_diagnostic(
            "invalid_text_input",
            layer_ref,
            source,
            "Copper text content must be a string.",
        )
    return None


def _text_input_failure(source: AltiumPcbText) -> tuple[str, str] | None:
    detail = _text_numeric_failure(source)
    if detail is not None:
        return detail, "invalid_text_input"
    if isinstance(source.font_type, bool) or not isinstance(source.font_type, int):
        return "Copper text has an invalid font type.", "invalid_text_input"
    failure = _framed_text_input_failure(source)
    if failure is not None:
        return failure
    if source.font_type == 2:
        # A barcode is drawn from its own barcode fields.
        return None
    if source.font_type != 0:
        return _truetype_input_failure(source)
    if (
        isinstance(source.stroke_font_type, bool)
        or not isinstance(source.stroke_font_type, int)
        or source.stroke_font_type not in _STROKE_FONTS_BY_TYPE
    ):
        return "Stroke text has an unsupported font type.", "invalid_text_input"
    if not _text_characters_are_supported(source):
        return "Stroke text contains an unsupported character.", "invalid_text_input"
    return None


def _framed_text_input_failure(source: AltiumPcbText) -> tuple[str, str] | None:
    if not source.is_frame:
        return None
    if not _positive_text_source_dimension(
        source.textbox_rect_width
    ) or not _positive_text_source_dimension(source.textbox_rect_height):
        return (
            "Framed text needs positive bounded textbox dimensions.",
            "invalid_text_input",
        )
    justification = source.effective_justification
    if (
        isinstance(justification, bool)
        or not isinstance(justification, int)
        or not 1 <= justification <= 9
    ):
        return (
            "Framed text justification is outside the text-position enum.",
            "invalid_text_input",
        )
    return None


def _truetype_input_failure(source: AltiumPcbText) -> tuple[str, str] | None:
    if (
        not isinstance(source.font_name, str)
        or not source.font_name.strip()
        or len(source.font_name) > 256
    ):
        return "TrueType text has an invalid font name.", "invalid_text_input"
    if not isinstance(source.is_bold, bool) or not isinstance(source.is_italic, bool):
        return "TrueType text style flags must be boolean.", "invalid_text_input"
    return None


def _text_numeric_failure(source: AltiumPcbText) -> str | None:
    if not _valid_text_source_coordinate(source.x) or not _valid_text_source_coordinate(
        source.y
    ):
        return "Copper text has an invalid source position."
    if not _positive_text_source_dimension(source.height):
        return "Copper text height must be positive and bounded."
    if source.font_type == 0 and not _positive_text_source_dimension(
        source.stroke_width
    ):
        return "Stroke text width must be positive and bounded."
    if not _valid_text_rotation(source.rotation):
        return "Copper text rotation must be finite."
    return None


def _valid_text_rotation(value: object) -> bool:
    """A finite rotation: one past a whole turn is drawn as the angle it
    turns to, as Altium's Gerber draws a Text turned 450 degrees at 90."""

    return (
        not isinstance(value, bool)
        and isinstance(value, int | float)
        and math.isfinite(value)
    )


def _degenerate_text(source: AltiumPcbText) -> str | None:
    """Why a stroke or TrueType Text's size leaves it out, when it does: a
    stroke Text of no height draws nothing, as Altium's Gerber draws nothing
    for it; a TrueType Text of no height draws nothing either, where Altium
    draws its glyphs about 4 um tall (AOD-074); a stroke Text of no stroke
    width covers no area and is left out (AOD-003), where Altium's Gerber
    draws its strokes with a zero-size aperture. Rust ``degenerate_text``."""

    if source.font_type not in (0, 1):
        return None
    if source.height == 0:
        if source.font_type == 1:
            return "A TrueType Text of no height draws nothing (AOD-074)."
        return (
            "A stroke Text of no height draws nothing, as Altium draws nothing for it."
        )
    if source.font_type == 0 and source.stroke_width == 0:
        return (
            "A stroke Text of no stroke width covers no area and is left out (AOD-003)."
        )
    return None


def _text_characters_are_supported(source: AltiumPcbText) -> bool:
    """Every character but a line break has a stroke font entry, looked up by
    its Windows-1252 byte (``_stroke_font_codes``)."""

    font = _STROKE_FONTS_BY_TYPE[source.stroke_font_type]
    text = source.text_content.replace("\r", "").replace("\n", "")
    return all(code in font for code in _stroke_font_codes(text))


def _valid_text_source_coordinate(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    try:
        _bounded_geom_coordinate(pcb_internal_to_nm(value))
    except ValueError:
        return False
    return True


def _positive_text_source_dimension(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return False
    try:
        return _bounded_geom_coordinate(pcb_internal_to_nm(value)) > 0
    except ValueError:
        return False


def _text_stroke_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    line: tuple[float, float, float, float],
    line_token: str,
    width: int,
    net: object | None,
    component: object | None,
) -> DrawnItem:
    start = GeomPoint2D(
        _millimeters_to_nm(line[0]),
        _millimeters_to_nm(line[1]),
    )
    end = GeomPoint2D(
        _millimeters_to_nm(line[2]),
        _millimeters_to_nm(line[3]),
    )
    # Stroke-font glyphs contain genuine zero-length segments; Altium lowers
    # them as zero-length round-cap lines (stroke-width dots), so a collapsed
    # segment stays a first-class item instead of failing the text.
    return DrawnItem(
        id=(f"text_stroke.text.{candidate.collection_ordinal}.segment.{line_token}"),
        kind="text_stroke",
        ordinal=candidate.product_ordinal,
        layer_ref=selector.layer_ref,
        geometry=GeomSweptPath2D(
            path=GeomPath2D(points=[start, end], segs=[GeomPathSegmentLine()]),
            width=width,
            cap="round",
            join="round",
        ),
        source_object=source,
        net=net,
        component=component,
    )


def _text_outline_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbText,
    selector: LayerSelection,
    outline: list[tuple[float, float]],
    holes: list[list[tuple[float, float]]],
    region_token: str,
    net: object | None,
    component: object | None,
) -> DrawnItem | None:
    """A glyph polygon's item, or None when its outline encloses nothing.

    A glyph contour that encloses no area on the nanometre grid (fewer than
    three distinct points, or none of its own area) draws nothing and is left
    out: an outline with its holes, a hole alone. The rest of the glyph and
    the Text draw (a "P" of the
    font Comics holds a sliver contour of two distinct points at 354 mil,
    which Altium's Gerber draws nothing for). Rust's text view keeps such a
    ring of three saved points, which
    draws no area either."""

    try:
        outer = _text_outline_ring(outline, clockwise=False)
    except DegenerateGeometryError:
        return None
    rings: list[GeomRing2D] = []
    for hole in holes:
        try:
            rings.append(_text_outline_ring(hole, clockwise=True))
        except DegenerateGeometryError:
            continue
    return DrawnItem(
        id=(f"text_outline.text.{candidate.collection_ordinal}.region.{region_token}"),
        kind="text_outline",
        ordinal=candidate.product_ordinal,
        layer_ref=selector.layer_ref,
        geometry=GeomPlanarRegion(outer=outer, holes=rings),
        source_object=source,
        net=net,
        component=component,
    )


def _valid_text_outlines(
    tagged_items: tuple[tuple[int, DrawnItem], ...],
    *,
    union_glyphs: bool = False,
) -> tuple[DrawnItem, ...]:
    validated: list[tuple[int, DrawnItem]] = []
    for char_index, item in tagged_items:
        for valid_item in _repair_drawn_text_item(item):
            validated.append((char_index, valid_item))
    if not union_glyphs:
        return tuple(item for _, item in validated)
    return _union_drawn_text_items(validated)


def _repair_drawn_text_item(item: DrawnItem) -> list[DrawnItem]:
    region = item.geometry
    if not isinstance(region, GeomPlanarRegion):
        raise ValueError("Text outline does not use planar region geometry.")
    repaired = repair_text_region(region)
    if len(repaired) == 1 and repaired[0] is region:
        return [replace(item, geometry=_least_started_region(region))]
    return [
        replace(
            item,
            id=f"{item.id}.part.{_ordinal_token(index, len(repaired))}",
            geometry=_least_started_region(part),
        )
        for index, part in enumerate(repaired)
    ]


def _union_drawn_text_items(
    validated: Sequence[tuple[int, DrawnItem]],
) -> tuple[DrawnItem, ...]:
    tagged_regions: list[tuple[int, GeomPlanarRegion]] = []
    for char_index, item in validated:
        if not isinstance(item.geometry, GeomPlanarRegion):
            raise ValueError("Text outline does not use planar region geometry.")
        tagged_regions.append((char_index, item.geometry))
    merged = union_overlapping_glyph_regions(tagged_regions)
    counts: dict[int, int] = {}
    for first_index, _ in merged:
        counts[first_index] = counts.get(first_index, 0) + 1
    seen: dict[int, int] = {}
    result: list[DrawnItem] = []
    for first_index, region in merged:
        template = validated[first_index][1]
        total = counts[first_index]
        part_index = seen.get(first_index, 0)
        seen[first_index] = part_index + 1
        item_id = (
            template.id
            if total == 1
            else f"{template.id}.part.{_ordinal_token(part_index, total)}"
        )
        result.append(
            replace(template, id=item_id, geometry=_least_started_region(region))
        )
    return tuple(result)


def _least_started_region(region: GeomPlanarRegion) -> GeomPlanarRegion:
    """A text outline with each straight ring started at its least (x, y)
    vertex, its turn kept (the items' ring-start rule; Rust
    ``text::least_started``)."""

    return GeomPlanarRegion(
        outer=_least_started_ring(region.outer),
        holes=[_least_started_ring(hole) for hole in region.holes],
    )


def _least_started_ring(ring: GeomRing2D) -> GeomRing2D:
    if not ring.points or any(
        not isinstance(segment, GeomPathSegmentLine) for segment in ring.segs
    ):
        return ring
    points = list(ring.points)
    first = min(
        range(len(points)), key=lambda index: (points[index].x, points[index].y)
    )
    if first == 0:
        return ring
    segs = list(ring.segs)
    return GeomRing2D(
        points=points[first:] + points[:first], segs=segs[first:] + segs[:first]
    )


def _ordinal_token(index: int, count: int) -> str:
    """`index` zero-padded so the ids of one text sort in order: four digits,
    or as many as `count` needs."""

    return f"{index:0{max(4, len(str(count - 1)))}d}"


def _text_outline_ring(
    points_mm: list[tuple[float, float]],
    *,
    clockwise: bool,
) -> GeomRing2D:
    points: list[GeomPoint2D] = []
    for x_mm, y_mm in points_mm:
        point = GeomPoint2D(
            _millimeters_to_nm(x_mm),
            _millimeters_to_nm(y_mm),
        )
        if not points or point != points[-1]:
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return _canonical_line_ring(points, clockwise=clockwise)


def _millimeters_to_nm(value: float) -> int:
    if not math.isfinite(value):
        raise ValueError("Text geometry coordinate must be finite.")
    return _bounded_geom_coordinate(round(value * 1_000_000))


def _polygon_definition_result(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbPolygon,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    if not _is_active_ordinary_polygon(source):
        return None, None
    if not candidate.linked_polygon_children:
        return _unrealized_polygon_result(candidate, source, selector, pcbdoc)
    # A child saved on another layer is drawn there, as saved, and warns on
    # that layer (``_pour_child_warning``).
    return None, None


def _unrealized_polygon_result(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbPolygon,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
) -> tuple[None, PcbFabDiagnostic | None]:
    strokes = candidate.linked_polygon_strokes
    # Saved strokes are the pour of a hatched or outline polygon, whatever its
    # hatch style; Altium's outputs hold them as saved.
    if strokes:
        # A stroke saved on another layer is drawn there, as saved, and warns
        # on that layer (``_pour_child_warning``).
        return None, None
    if any(
        region.polygon_index == candidate.collection_ordinal
        for region in pcbdoc.regions
    ):
        # Its copper is saved in the classic section alone: poured, as a pour
        # whose children are shape-based is (Rust ``view/pours.rs`` counts a
        # Region of either section).
        return None, None
    if _saved_cutout_covers_polygon(source, selector.layer_ref, pcbdoc):
        return None, None
    # A polygon definition saved without poured copper is reported as a
    # warning, never a failure. The layer omits its copper; no pour is
    # computed.
    return None, PcbFabDiagnostic(
        code="unpoured_polygon",
        severity="warning",
        message="Polygon has no saved poured copper; the layer omits its copper.",
        layer_ref=selector.layer_ref,
        source_object=source,
    )


def _saved_cutout_covers_polygon(
    source: AltiumPcbPolygon,
    layer_ref: PcbLayerRef,
    pcbdoc: AltiumPcbDoc,
) -> bool:
    if not source.obey_polygon_cutout or source.cutouts:
        return False
    outline = _line_polygon_outline(source)
    if outline is None:
        return False
    return any(
        _cutout_covers_polygon(cutout, layer_ref, outline)
        for cutout in pcbdoc.shapebased_regions
    )


def _line_polygon_outline(
    source: AltiumPcbPolygon,
) -> tuple[tuple[int, int], ...] | None:
    if (
        len(source.outline) < 3
        or any(vertex.kind != 0 for vertex in source.outline)
        or not _finite_polygon_outline(source)
    ):
        return None
    outline = tuple(
        (pcb_mils_to_nm(v.x_mils), pcb_mils_to_nm(v.y_mils)) for v in source.outline
    )
    if not line_polygon_is_valid(outline):
        return None
    return outline


def _cutout_covers_polygon(
    cutout: AltiumPcbShapeBasedRegion,
    layer_ref: PcbLayerRef,
    outline: tuple[tuple[int, int], ...],
) -> bool:
    if not _is_line_cutout_on_layer(cutout, layer_ref):
        return False
    boundary = tuple(
        [
            (pcb_internal_to_nm(vertex.x), pcb_internal_to_nm(vertex.y))
            for vertex in cutout.outline_vertices
        ]
    )
    # A saved cutout that contains the whole definition explains why no
    # realized copper child was saved, without replaying the pour engine.
    return line_polygon_covers(boundary, outline)


def _is_line_cutout_on_layer(
    cutout: AltiumPcbShapeBasedRegion,
    layer_ref: PcbLayerRef,
) -> bool:
    return (
        cutout.region_kind == PcbRegionKind.POLYGON_CUTOUT
        and not cutout.hole_vertices
        and not cutout.is_keepout
        and _candidate_layer_scope("shapebased_regions", cutout)
        in _cutout_scopes_for(layer_ref)
        and len(cutout.outline_vertices) >= 3
        and all(not vertex.is_round for vertex in cutout.outline_vertices)
    )


def _cutout_scopes_for(
    layer_ref: PcbLayerRef,
) -> tuple[tuple[PcbLayerRef, Literal["exact"]], ...]:
    """The saved cutout layers that act on ``layer_ref``: its own, and
    Multi-Layer on every signal layer."""

    if _takes_multi_layer_sources(layer_ref):
        return ((layer_ref, "exact"), (_MULTI_LAYER_REF, "exact"))
    return ((layer_ref, "exact"),)


def _finite_polygon_outline(source: AltiumPcbPolygon) -> bool:
    return all(
        math.isfinite(vertex.x_mils) and math.isfinite(vertex.y_mils)
        for vertex in source.outline
    )


def _stroke_collection_name(stroke: AltiumPcbTrack | AltiumPcbArc) -> str:
    return "tracks" if isinstance(stroke, AltiumPcbTrack) else "arcs"


def _realized_polygon_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    if source.polygon_index == _UNCLASSIFIED_POLYGON_INDEX or (
        source.polygon_index != _PLANE_OUTLINE_POLYGON_INDEX
        and not _names_existing_polygon(source, pcbdoc)
    ):
        # A region naming a polygon the board does not hold loads with no
        # polygon: free copper (``_dangling_links`` warns of it).
        return _ordinary_region_item(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
    if candidate.layer_scope != "exact":
        return None, _source_diagnostic(
            "unresolved_layer",
            selector.layer_ref,
            source,
            "Realized polygon layer identity is unresolved.",
        )
    owner = (
        pcbdoc.polygons[source.polygon_index]
        if 0 <= source.polygon_index < len(pcbdoc.polygons)
        else None
    )
    if owner is not None and (
        owner.layer.strip().upper() == "MULTILAYER"
        or owner.polygon_type.casefold() == "coverlayoutline"
    ):
        # A pour saved on Multi-Layer has no one layer to pour on; Altium
        # draws its regions as plain copper on every signal layer, shelved or
        # not: on copper, a polygon's poured copper. A CoverlayOutline
        # polygon's region is the content of the coverlay layer it lies on,
        # as Altium's editor shows it: an area of that layer. Altium writes
        # no film for a coverlay layer, and the commands' file set leaves
        # those layers out.
        item, diagnostic = _ordinary_region_item(
            candidate,
            source,
            selector,
            pcbdoc,
            layer_stack,
            footprint_sources=footprint_sources,
        )
        if item is not None and owner.layer.strip().upper() == "MULTILAYER":
            item = replace(item, kind="polygon_copper")
        return item, diagnostic
    shelved = _shelved_pour_diagnostic(source, pcbdoc, selector.layer_ref)
    if shelved is not None:
        return None, shelved
    unread = _unread_region_record(source, pcbdoc, selector.layer_ref)
    if unread is not None:
        return None, unread
    definition, warning = _active_polygon_definition(
        source,
        pcbdoc,
        selector.layer_ref,
    )
    if definition is None:
        return None, warning
    net, diagnostic = _realized_polygon_net(
        definition,
        source,
        selector.layer_ref,
        pcbdoc,
    )
    if diagnostic is not None and diagnostic.severity == "error":
        return None, diagnostic
    warning = (
        warning
        or diagnostic
        or _carrier_unconfirmed(source, pcbdoc, selector.layer_ref)
    )
    try:
        geometry = _shape_region_geometry(source)
    except ValueError as exc:
        return None, _failure_diagnostic(
            "invalid_realized_polygon_geometry", selector.layer_ref, source, exc
        )
    # A polygon's region is its poured copper on a copper layer; on any
    # other layer it keeps its primitive's kind.
    copper = selector.layer_ref.family in (
        PcbLayerFamily.SIGNAL,
        PcbLayerFamily.INTERNAL_PLANE,
    )
    return (
        DrawnItem(
            id=f"polygon_copper.{_region_record_collection(source)}"
            f".{candidate.collection_ordinal}",
            kind="polygon_copper" if copper else "region",
            ordinal=candidate.product_ordinal,
            layer_ref=selector.layer_ref,
            geometry=geometry,
            source_object=source,
            net=net,
            recipe=definition,
        ),
        warning,
    )


def _pour_child_warning(
    code: str, polygon: AltiumPcbPolygon, layer_ref: PcbLayerRef, message: str
) -> PcbFabDiagnostic:
    """A pour's warning about its saved copper on a layer: the child is drawn
    as saved, on its own layer and net, since each primitive keeps its own;
    the warning names the pour, once on each layer (``_once_per_pour``)."""

    return PcbFabDiagnostic(
        code=code,
        severity="warning",
        message=message,
        layer_ref=layer_ref,
        source_object=polygon,
    )


# The warnings a pour's children give about their pour, one per pour on a layer.
_POUR_CHILD_WARNINGS = frozenset({"polygon_layer_mismatch", "polygon_net_mismatch"})


def _once_per_pour(
    diagnostics: Sequence[PcbFabDiagnostic],
) -> tuple[PcbFabDiagnostic, ...]:
    """The diagnostics of one layer, each pour's child warning kept once."""

    seen: set[tuple[str, int]] = set()
    kept: list[PcbFabDiagnostic] = []
    for diagnostic in diagnostics:
        if diagnostic.code in _POUR_CHILD_WARNINGS and diagnostic.severity == "warning":
            key = (diagnostic.code, id(diagnostic.source_object))
            if key in seen:
                continue
            seen.add(key)
        kept.append(diagnostic)
    return tuple(kept)


def _shelved_pour_diagnostic(
    source: (
        AltiumPcbShapeBasedRegion
        | AltiumPcbRegion
        | AltiumPcbTrack
        | AltiumPcbArc
        | AltiumPcbFill
    ),
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
) -> PcbFabDiagnostic | None:
    """The info for a piece of a shelved pour, which Altium's Gerber leaves
    out; None for any other piece. A pour saved on Multi-Layer is drawn shelved
    or not (``_realized_polygon_item``)."""

    index = source.polygon_index
    owner = pcbdoc.polygons[index] if 0 <= index < len(pcbdoc.polygons) else None
    if owner is None or not owner.shelved:
        return None
    if owner.layer.strip().upper() == "MULTILAYER":
        return None
    return PcbFabDiagnostic(
        code="shelved_polygon_not_drawn",
        severity="info",
        message="A shelved pour draws no copper, as in Altium's outputs.",
        layer_ref=layer_ref,
        source_object=source,
    )


def _realized_polygon_net(
    definition: AltiumPcbPolygon,
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    layer_ref: PcbLayerRef,
    pcbdoc: AltiumPcbDoc,
) -> tuple[object | None, PcbFabDiagnostic | None]:
    # Polygon NET=0 names the first net when one exists, but also appears in
    # saved no-net polygons when the document has no net records.
    if type(definition.net) is int and definition.net == 0 and not pcbdoc.nets:
        net = None
    else:
        net, diagnostic = _indexed_relationship(
            definition.net,
            pcbdoc.nets,
            relation="net",
            layer_ref=layer_ref,
            source=source,
        )
        if diagnostic is not None:
            return None, diagnostic
    child_net, diagnostic = _indexed_relationship(
        source.net_index,
        pcbdoc.nets,
        relation="net",
        layer_ref=layer_ref,
        source=source,
        unlinked_past_table=True,
    )
    if diagnostic is not None:
        return None, diagnostic
    if child_net is not None and child_net is not net:
        return child_net, _pour_child_warning(
            "polygon_net_mismatch",
            definition,
            layer_ref,
            "A pour's saved copper is on another net than the pour; it is drawn "
            "as saved, with its own net.",
        )
    return net, None


def _ordinary_region_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    arc_ingress_error_nm: float = _ARC_INGRESS_ERROR_NM,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    if _region_record_kind(source) in {
        PcbRegionKind.POLYGON_CUTOUT,
        PcbRegionKind.BOARD_CUTOUT,
    }:
        return None, None
    if candidate.layer_scope != "exact":
        return None, _source_diagnostic(
            "unresolved_layer",
            selector.layer_ref,
            source,
            "Region layer identity is unresolved and cannot be assigned to this layer.",
        )
    classification = _shape_region_classification_result(source, selector.layer_ref)
    if classification is not None:
        return classification
    unread = _unread_region_record(source, pcbdoc, selector.layer_ref)
    if unread is not None:
        return None, unread
    net, component, diagnostic = _source_relationships(
        source,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return None, diagnostic
    try:
        geometry = _shape_region_geometry(
            source, arc_ingress_error_nm=arc_ingress_error_nm
        )
    except ValueError as exc:
        return None, _failure_diagnostic(
            "invalid_region_geometry", selector.layer_ref, source, exc
        )
    return (
        DrawnItem(
            id=f"region.{_region_record_collection(source)}"
            f".{candidate.collection_ordinal}",
            kind="region",
            ordinal=candidate.product_ordinal,
            layer_ref=selector.layer_ref,
            geometry=geometry,
            source_object=source,
            net=net,
            component=component,
        ),
        _carrier_unconfirmed(source, pcbdoc, selector.layer_ref),
    )


def _shape_region_classification_result(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    layer_ref: PcbLayerRef,
) -> tuple[None, PcbFabDiagnostic | None] | None:
    if (
        _region_record_kind(source) == PcbRegionKind.COPPER
        and source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
    ):
        # Keepout-classified sources are design constraint objects, never
        # manufactured copper; fabrication outputs omit them, with the info
        # a keepout track, arc or fill gets (as the Rust view notes it).
        return None, _keepout_not_manufactured(layer_ref, source)
    if (
        _region_record_kind(source) != PcbRegionKind.COPPER
        or source.is_keepout
        or source.is_polygon_outline
        or source.is_board_cutout
    ):
        return None, _source_diagnostic(
            "classified_region_resolution_pending",
            layer_ref,
            source,
            "Non-copper and classified region geometry needs its owning resolver.",
        )
    return None


def _active_polygon_definition(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
) -> tuple[AltiumPcbPolygon | None, PcbFabDiagnostic | None]:
    index = source.polygon_index
    if not 0 <= index < len(pcbdoc.polygons):
        return None, _source_diagnostic(
            "corrupt_identity",
            layer_ref,
            source,
            f"Realized polygon references missing definition index {index}.",
        )
    definition = pcbdoc.polygons[index]
    if not _is_active_ordinary_polygon(definition):
        return None, _source_diagnostic(
            "inactive_polygon_definition",
            layer_ref,
            source,
            "Realized copper does not map to one active ordinary polygon.",
        )
    # The pour's layer: LAYER_V7 when saved, as a pour on Mechanical 17 and
    # up saves LAYER as a placeholder (MECHANICAL16).
    try:
        definition_layer = definition.layer_ref
    except ValueError as exc:
        return None, _source_diagnostic(
            "corrupt_identity",
            layer_ref,
            source,
            str(exc),
        )
    if definition_layer is None:
        return None, _source_diagnostic(
            "corrupt_identity",
            layer_ref,
            source,
            f"Realized polygon's definition {index} saves no layer.",
        )
    if definition_layer != layer_ref:
        return definition, _pour_child_warning(
            "polygon_layer_mismatch",
            definition,
            layer_ref,
            "A pour's saved copper lies on another layer than the pour; it is "
            "drawn as saved, on its own layer.",
        )
    return definition, None


def _is_active_ordinary_polygon(definition: AltiumPcbPolygon) -> bool:
    return (
        definition.polygon_type.casefold() == "polygon"
        and not definition.keepout
        and not definition.shelved
        and not definition.polygon_outline
    )


def _shape_region_geometry(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    *,
    arc_ingress_error_nm: float = _ARC_INGRESS_ERROR_NM,
) -> GeomPlanarRegion:
    if (
        _region_record_kind(source) != PcbRegionKind.COPPER
        or source.is_keepout
        or source.is_polygon_outline
        or source.is_board_cutout
    ):
        raise ValueError("Region is not realized positive copper.")
    return _region_record_geometry(source, arc_ingress_error_nm=arc_ingress_error_nm)


def _region_record_kind(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
) -> PcbRegionKind:
    return source.region_kind if isinstance(source, AltiumPcbRegion) else source.kind


def _region_record_holes(source: AltiumPcbRegion | AltiumPcbShapeBasedRegion) -> bool:
    if isinstance(source, AltiumPcbRegion):
        return bool(tuple(source.hole_vertices))
    return bool(source.holes)


def _region_record_collection(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
) -> str:
    """The record's section as an item id names it."""

    return "region" if isinstance(source, AltiumPcbRegion) else "shapebased_region"


def _region_record_geometry(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    *,
    arc_ingress_error_nm: float = _ARC_INGRESS_ERROR_NM,
    holes: bool = True,
) -> GeomPlanarRegion:
    """A region record's own contour and holes: a Regions6 record's saved
    points, a ShapeBasedRegions6 record's analytic outline."""

    if isinstance(source, AltiumPcbRegion):
        geometry = _classic_region_geometry(source)
        return geometry if holes else GeomPlanarRegion(outer=geometry.outer)
    outer = _shape_region_outline_ring(
        source.outline, arc_ingress_error_nm=arc_ingress_error_nm
    )
    if not holes:
        return GeomPlanarRegion(outer=outer)
    return GeomPlanarRegion(outer=outer, holes=_line_hole_rings(source.holes))


def _shape_region_outline_ring(
    vertices: Sequence[PcbExtendedVertex],
    *,
    arc_ingress_error_nm: float,
) -> GeomRing2D:
    if any(vertex.is_round for vertex in vertices):
        return _analytic_region_ring(
            vertices,
            clockwise=False,
            arc_ingress_error_nm=arc_ingress_error_nm,
        )
    return _line_region_ring(vertices, clockwise=False)


def _analytic_region_ring(
    vertices: Sequence[PcbExtendedVertex],
    *,
    clockwise: bool,
    arc_ingress_error_nm: float,
) -> GeomRing2D:
    ordered = list(vertices)
    if len(ordered) > 1 and (ordered[0].x, ordered[0].y) == (
        ordered[-1].x,
        ordered[-1].y,
    ):
        ordered.pop()
    ordered = _one_lap(ordered, _extended_vertex_key)
    # Two points enclose area when an arc joins them: a solder jumper can save
    # each half as two vertices and an arc, which Altium's Gerber fills
    # (Rust
    # `outline::has_area`).
    if len(ordered) < 2 or (
        len(ordered) < 3 and not any(vertex.is_round for vertex in ordered)
    ):
        raise DegenerateGeometryError(
            "Analytic region ring needs three distinct points or an arc."
        )
    ordered = _arc_ends_on_circles(ordered, arc_ingress_error_nm)
    drawn = ordered
    ordered, points = _drawn_arc_end_points(ordered)
    # A ring may visit a point twice: Altium's pours trace a spur out and
    # back along the same vertices, and Altium's Gerber fills them as saved, as the
    # Rust view does (`outline::region_shape`).
    segments = _custom_pad_ring_segments(ordered)
    turned = (_analytic_ring_area_twice(points, segments, ordered) < 0) != clockwise
    if turned:
        points, segments = _reverse_custom_pad_ring(points, segments)
    if any(not isinstance(segment, GeomPathSegmentLine) for segment in segments):
        points, segments = _started_at(
            points, segments, _rust_ring_start(drawn, turned)
        )
    # A node at the next node's point leaves an edge that draws nothing, so it
    # goes, as Rust's stated rings drop it (``queries::geometry::ring_nodes``)
    # and as the straight region rings never keep one.
    return without_zero_length_edges(
        _arc_ends_on_stated_circles(GeomRing2D(points=points, segs=segments))
    )


def _arc_ends_on_stated_circles(ring: GeomRing2D) -> GeomRing2D:
    """The ring with each arc's end, where a straight edge follows the arc,
    on the circle through the arc's stated start about its stated centre:
    the stated end moved along its ray from the centre onto that circle,
    rounded once, ties to even, as Rust states a ring it restates
    (``regions::Arena::geom_ring``). A reader of the stated ring then finds
    both of the arc's ends at one radius."""

    points = list(ring.points)
    segs = list(ring.segs)
    count = len(points)
    moved = False
    for index, segment in enumerate(segs):
        following = segs[(index + 1) % count]
        if not isinstance(segment, GeomPathSegmentCircularArc) or not isinstance(
            following, GeomPathSegmentLine
        ):
            continue
        at = (index + 1) % count
        placed = _on_circle_through(points[index], points[at], segment.center)
        if placed is not None and placed != points[at]:
            points[at] = placed
            moved = True
    return GeomRing2D(points=points, segs=segs) if moved else ring


def _on_circle_through(
    start: GeomPoint2D, end: GeomPoint2D, center: GeomPoint2D
) -> GeomPoint2D | None:
    """``end`` moved along its ray from ``center`` onto the circle through
    ``start``, in whole nanometres; None where ``end`` is the centre."""

    cx, cy = float(center[0]), float(center[1])
    radius = math.hypot(float(start[0]) - cx, float(start[1]) - cy)
    dx, dy = float(end[0]) - cx, float(end[1]) - cy
    reach = math.hypot(dx, dy)
    if reach == 0.0:
        return None
    return GeomPoint2D(round(cx + dx * radius / reach), round(cy + dy * radius / reach))


def _arc_ends_on_circles(
    vertices: list[PcbExtendedVertex], arc_ingress_error_nm: float
) -> list[PcbExtendedVertex]:
    """The contour with each arc starting and ending on its own circle. Altium
    draws an arc vertex by its saved centre, radius and angles alone, its own point
    choosing only the direction (Altium's clockwise-arc test, nearer the
    end angle's point is clockwise, from the end angle down to the start angle; Rust
    ``outline::arc_piece``):

    - an arc vertex lying off its circle by more than the arc budget is drawn from the
      arc's start, the end angle's point when clockwise, else the start angle's, a
      straight edge joining the previous vertex (Altium's own flattened Regions6 copy
      of such a Region has no point at the vertex);
    - an arc whose next vertex lies more than the arc budget from its drawn far end
      ends there and a straight edge joins the next vertex at its own point
      (``CreateGPCPolygonFromPolygonalShape`` writes every line vertex's point);
    - an arc of a whole turn is two half turns, as Rust's ring states it
      (``_halved_whole_turn``)."""

    tolerance = arc_ingress_error_nm / 2.54
    halves = [half for vertex in vertices for half in _halved_whole_turn(vertex)]
    starts = [_arc_drawn_start(vertex, tolerance) for vertex in halves]
    out: list[PcbExtendedVertex] = []
    for index, vertex in enumerate(starts):
        out.append(vertex)
        joint = _arc_far_joint(vertex, starts[(index + 1) % len(starts)], tolerance)
        if joint is not None:
            out.append(joint)
    return out


def _drawn_sweep_degrees(vertex: PcbExtendedVertex) -> float:
    """The sweep Altium's contour maker draws an arc vertex by, in degrees,
    from its start angle up to its end angle: a turn is added while the end
    lies below the start, so equal angles have no sweep and 0 to 360
    degrees is a whole turn. More than a turn covers no more than one (Rust
    ``outline::tessellated_sweep``)."""

    start, end = float(vertex.start_angle), float(vertex.end_angle)
    sweep = end - start if end >= start else _rem_euclid(end - start, 360.0)
    return min(sweep, 360.0)


def _halved_whole_turn(vertex: PcbExtendedVertex) -> tuple[PcbExtendedVertex, ...]:
    """An arc vertex of a whole turn as two half turns in its drawn
    direction, the second at the first's far end, as Rust's ring states a
    whole-turn arc (two half arcs): each half keeps its ends apart. Any
    other vertex as it is."""

    ends = _drawn_arc_ends(vertex)
    if ends is None or _drawn_sweep_degrees(vertex) < 360.0:
        return (vertex,)
    clockwise = ends[2]
    start, end = float(vertex.start_angle), float(vertex.end_angle)
    middle = end - 180.0 if clockwise else start + 180.0
    first, second = copy(vertex), copy(vertex)
    if clockwise:
        first.start_angle, second.end_angle = middle, middle
    else:
        first.end_angle, second.start_angle = middle, middle
    angle = math.radians(middle)
    second.x = int(round(vertex.center_x + float(vertex.radius) * math.cos(angle)))
    second.y = int(round(vertex.center_y + float(vertex.radius) * math.sin(angle)))
    return first, second


def _drawn_arc_ends(
    vertex: PcbExtendedVertex,
) -> tuple[tuple[float, float], tuple[float, float], bool] | None:
    """A drawn arc vertex's start- and end-angle points (internal units) and
    whether Altium draws it clockwise; None for a line vertex, an arc within the
    arc budget (a straight edge) or one without a finite radius. An arc of no
    sweep is drawn as its one point."""

    if not vertex.is_round or _arc_within_budget(vertex):
        return None
    radius = float(vertex.radius)
    if not math.isfinite(radius):
        return None

    def at(degrees: float) -> tuple[float, float]:
        angle = math.radians(degrees)
        return (
            vertex.center_x + radius * math.cos(angle),
            vertex.center_y + radius * math.sin(angle),
        )

    start, end = at(vertex.start_angle), at(vertex.end_angle)
    here = (float(vertex.x), float(vertex.y))
    return start, end, math.dist(here, start) > math.dist(here, end)


def _off_circle(
    vertex: PcbExtendedVertex, point: PcbExtendedVertex, tolerance: float
) -> bool:
    """Whether ``point`` lies off ``vertex``'s arc circle by more than ``tolerance``."""

    off = math.hypot(point.x - vertex.center_x, point.y - vertex.center_y)
    return abs(off - float(vertex.radius)) > tolerance


def _arc_drawn_start(vertex: PcbExtendedVertex, tolerance: float) -> PcbExtendedVertex:
    """The vertex, or a copy at its arc's drawn start when its own point lies
    off the circle by more than ``tolerance``."""

    ends = _drawn_arc_ends(vertex)
    if ends is None or not _off_circle(vertex, vertex, tolerance):
        return vertex
    start, end, clockwise = ends
    drawn = end if clockwise else start
    moved = copy(vertex)
    moved.x, moved.y = int(round(drawn[0])), int(round(drawn[1]))
    return moved


def _arc_far_joint(
    vertex: PcbExtendedVertex, following: PcbExtendedVertex, tolerance: float
) -> PcbExtendedVertex | None:
    """The straight vertex at an arc's drawn far end when the next vertex lies
    more than ``tolerance`` from it, else None (Rust ``outline::ring``)."""

    ends = _drawn_arc_ends(vertex)
    if ends is None:
        return None
    start, end, clockwise = ends
    far = start if clockwise else end
    if math.dist(far, (float(following.x), float(following.y))) <= tolerance:
        return None
    joint = copy(vertex)
    joint.is_round = False
    joint.x, joint.y = int(round(far[0])), int(round(far[1]))
    if (joint.x, joint.y) == (following.x, following.y):
        return None
    return joint


def _extended_vertex_key(vertex: PcbExtendedVertex) -> tuple[object, ...]:
    """A shape-based vertex in whole units: its point, and its arc."""

    return (
        vertex.x,
        vertex.y,
        vertex.is_round,
        vertex.center_x,
        vertex.center_y,
        vertex.radius,
        round(vertex.start_angle * 1e6),
        round(vertex.end_angle * 1e6),
    )


def _analytic_ring_area_twice(
    points: list[GeomPoint2D],
    segments: list[GeomPathSegment2D],
    vertices: list[PcbExtendedVertex],
) -> float:
    area_twice = float(
        sum(
            current.x * following.y - following.x * current.y
            for current, following in zip(points, points[1:] + points[:1], strict=True)
        )
    )
    for index, segment in enumerate(segments):
        direction = _arc_segment_direction(segment)
        if direction is None:
            continue
        radius_nm = pcb_internal_to_nm(vertices[index].radius)
        theta = math.radians(_drawn_sweep_degrees(vertices[index]))
        bulge = radius_nm * radius_nm * (theta - math.sin(theta))
        area_twice += bulge if direction == "ccw" else -bulge
    if abs(area_twice) <= 1:
        raise DegenerateGeometryError("Analytic region ring has zero area.")
    return area_twice


def _arc_segment_direction(segment: GeomPathSegment2D) -> Literal["cw", "ccw"] | None:
    if isinstance(
        segment, (GeomPathSegmentCircularArc, GeomPathSegmentCircularArcByRadius)
    ):
        return segment.direction
    return None


def _custom_pad_region_geometry(source: AltiumPcbShapeBasedRegion) -> GeomPlanarRegion:
    if (
        source.kind != PcbRegionKind.COPPER
        or source.is_keepout
        or source.is_polygon_outline
        or source.is_board_cutout
    ):
        raise ValueError("Custom pad body is not positive copper.")
    if source.holes:
        raise ValueError("Custom pad holes need analytic topology resolution.")
    outer = _custom_pad_arc_ring(source.outline)
    return GeomPlanarRegion(outer=outer, holes=[])


def _custom_pad_arc_ring(vertices: Sequence[PcbExtendedVertex]) -> GeomRing2D:
    ordered = list(vertices)
    if len(ordered) > 1 and (ordered[0].x, ordered[0].y) == (
        ordered[-1].x,
        ordered[-1].y,
    ):
        ordered.pop()
    ordered = _without_zero_length_line_edges(ordered)
    if len(ordered) < 3:
        raise ValueError("Custom pad contour needs three distinct points.")
    ordered = _arc_ends_on_circles(ordered, _ARC_INGRESS_ERROR_NM)
    drawn = ordered
    ordered, points = _drawn_arc_end_points(ordered)
    segments = _custom_pad_ring_segments(ordered)
    return _canonical_custom_pad_ring(points, segments, ordered, drawn=drawn)


def _drawn_arc_end_points(
    vertices: list[PcbExtendedVertex],
) -> tuple[list[PcbExtendedVertex], list[GeomPoint2D]]:
    """The contour's points, each drawn arc's ends at its saved angles'
    points as Altium draws it (contract 2.9; Rust ``outline::arc_piece``):
    a drawn arc starts at its drawn start, and a straight vertex after it
    lies at its far end; an arc into another arc gets a straight joint at
    its far end where that does not round onto the next arc's start. A
    point that rounds onto the next one's is left out, as Rust's producer
    leaves it out. The arc budget still reads the saved arcs."""

    count = len(vertices)
    ends = [_drawn_arc_ends_nm(vertex) for vertex in vertices]
    out: list[tuple[PcbExtendedVertex, GeomPoint2D]] = []
    for index, vertex in enumerate(vertices):
        drawn = ends[index]
        out.append(_drawn_vertex_point(vertex, drawn, ends[index - 1]))
        following = ends[(index + 1) % count]
        if drawn is not None and following is not None:
            far = _nm_point(drawn[1])
            if far != _nm_point(following[0]):
                out.append((_straight_joint_at_far_end(vertex), far))
    at = 0
    while len(out) > 1 and at < len(out):
        if out[at][1] == out[(at + 1) % len(out)][1]:
            del out[at]
            at = max(at - 1, 0)
        else:
            at += 1
    return [vertex for vertex, _ in out], [point for _, point in out]


def _drawn_vertex_point(
    vertex: PcbExtendedVertex,
    drawn: tuple[tuple[float, float], tuple[float, float]] | None,
    before: tuple[tuple[float, float], tuple[float, float]] | None,
) -> tuple[PcbExtendedVertex, GeomPoint2D]:
    """A vertex and its drawn point (``_drawn_arc_end_points``): an arc's
    drawn start, an arc of no sweep as a straight vertex at its one point,
    a straight vertex after an arc at that arc's far end, else its own."""

    if drawn is not None and drawn[0] == drawn[1]:
        return _straight_joint_at_far_end(vertex), _nm_point(drawn[0])
    if drawn is not None:
        return vertex, _nm_point(drawn[0])
    if before is not None:
        return vertex, _nm_point(before[1])
    return vertex, _region_point(vertex)


def _straight_joint_at_far_end(vertex: PcbExtendedVertex) -> PcbExtendedVertex:
    """A straight vertex at a drawn arc's far end, its saved angle's point
    (``_arc_far_joint``): the arc's own segment reads its sweep from its
    start up to there. A joint at the arc's own point gave the arc no sweep,
    so the ring raised and its region drew nothing."""

    joint = copy(vertex)
    joint.is_round = False
    ends = _drawn_arc_ends(vertex)
    if ends is not None:
        start, end, clockwise = ends
        far = start if clockwise else end
        joint.x, joint.y = int(round(far[0])), int(round(far[1]))
    return joint


def _rust_ring_start(
    vertices: list[PcbExtendedVertex], turned: bool
) -> GeomPoint2D | None:
    """Where Rust's producer starts a saved ring (``outline::ring`` and
    ``items::oriented_outline``): at its first piece, an arc's drawn start
    or a straight vertex not after an arc (one after an arc is the arc's
    end), or, when the ring is turned, at its last piece's drawn far end
    or point."""

    ends = [_drawn_arc_ends_nm(vertex) for vertex in vertices]
    count = len(vertices)
    pieces = [
        index
        for index in range(count)
        if ends[index] is not None or ends[index - 1] is None or count == 1
    ]
    if not pieces:
        return None
    index = pieces[-1] if turned else pieces[0]
    drawn = ends[index]
    if drawn is None:
        return _region_point(vertices[index])
    return _nm_point(drawn[1] if turned else drawn[0])


def _started_at(
    points: list[GeomPoint2D],
    segments: list[GeomPathSegment2D],
    first: GeomPoint2D | None,
) -> tuple[list[GeomPoint2D], list[GeomPathSegment2D]]:
    """A ring's points and segments from ``first``, when it holds it."""

    if first is None or first not in points:
        return points, segments
    index = points.index(first)
    return points[index:] + points[:index], segments[index:] + segments[:index]


def _drawn_arc_ends_nm(
    vertex: PcbExtendedVertex,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """A drawn arc vertex's start and far end in nanometres, in its drawn
    direction, as Rust computes them (``outline::arc_piece`` and its
    producer's ring nodes: the saved centre and radius in nanometres, the
    start angle normalised to [-pi, pi), each point a fused multiply-add);
    None for a line vertex or an arc the budget draws straight."""

    if _drawn_arc_ends(vertex) is None:
        return None
    cx, cy = float(vertex.center_x) * 2.54, float(vertex.center_y) * 2.54
    radius = float(vertex.radius) * 2.54
    start, end = float(vertex.start_angle), float(vertex.end_angle)
    sweep = math.radians(_drawn_sweep_degrees(vertex))

    if _drawn_clockwise_nm(vertex):
        first, sweep = _normalized_angle(math.radians(end)), -sweep
    else:
        first = _normalized_angle(math.radians(start))

    def at(angle: float) -> tuple[float, float]:
        return (
            _fused(radius, math.cos(angle), cx),
            _fused(radius, math.sin(angle), cy),
        )

    return at(first), at(first + sweep)


def _drawn_clockwise_nm(vertex: PcbExtendedVertex) -> bool:
    """Whether Altium draws an arc vertex clockwise (its clockwise-arc test):
    its point farther from the start angle's point than from the end
    angle's, computed in nanometres as Rust's ``outline::arc_piece``."""

    cx, cy = float(vertex.center_x) * 2.54, float(vertex.center_y) * 2.54
    radius = float(vertex.radius) * 2.54

    def plain(degrees: float) -> tuple[float, float]:
        angle = math.radians(degrees)
        return (cx + radius * math.cos(angle), cy + radius * math.sin(angle))

    here = (float(vertex.x) * 2.54, float(vertex.y) * 2.54)
    start, end = float(vertex.start_angle), float(vertex.end_angle)
    return math.dist(here, plain(start)) > math.dist(here, plain(end))


def _rem_euclid(value: float, modulus: float) -> float:
    """Rust's ``f64::rem_euclid`` for a positive modulus."""

    remainder = math.fmod(value, modulus)
    return remainder + modulus if remainder < 0.0 else remainder


def _normalized_angle(angle: float) -> float:
    """An angle in [-pi, pi), as Rust's ``geometry::normalize``."""

    return _rem_euclid(angle + math.pi, math.tau) - math.pi


def _fused(a: float, b: float, c: float) -> float:
    """``a * b + c`` rounded once, as Rust's ``mul_add``."""

    fma = getattr(math, "fma", None)
    if fma is not None:
        return fma(a, b, c)
    return float(Fraction(a) * Fraction(b) + Fraction(c))


def _nm_point(point: tuple[float, float]) -> GeomPoint2D:
    """A point in whole nanometres, ties to even."""

    return GeomPoint2D(round(point[0]), round(point[1]))


def _canonical_custom_pad_ring(
    points: list[GeomPoint2D],
    segments: list[GeomPathSegment2D],
    vertices: list[PcbExtendedVertex],
    *,
    drawn: list[PcbExtendedVertex] | None = None,
) -> GeomRing2D:
    arc_count = sum(
        not isinstance(segment, GeomPathSegmentLine) for segment in segments
    )
    if arc_count == 0:
        _validate_custom_pad_line_edges(points)
        return _canonical_line_ring(points, clockwise=False)
    # Altium draws the saved contour as it is, with any number of arcs; only
    # its winding is normalised.
    turned = _analytic_ring_area_twice(points, segments, vertices) < 0
    if turned:
        points, segments = _reverse_custom_pad_ring(points, segments)
    if drawn is not None:
        points, segments = _started_at(
            points, segments, _rust_ring_start(drawn, turned)
        )
    # Drawn as saved, as Altium's polygon of the shape draws it: a whole-turn
    # arc at a corner touches the rest of the ring there.
    return GeomRing2D(points=points, segs=segments)


def _without_zero_length_line_edges(
    vertices: list[PcbExtendedVertex],
) -> list[PcbExtendedVertex]:
    """The vertices without straight edges of zero length; a repeated vertex
    contributes no edge, so dropping it leaves the outline unchanged."""

    kept = list(vertices)
    index = 0
    while len(kept) > 3 and index < len(kept):
        vertex, following = kept[index], kept[(index + 1) % len(kept)]
        if not vertex.is_round and _region_point(vertex) == _region_point(following):
            del kept[index]
        else:
            index += 1
    return kept


def _custom_pad_ring_segments(
    vertices: list[PcbExtendedVertex],
) -> list[GeomPathSegment2D]:
    segments: list[GeomPathSegment2D] = []
    for vertex in vertices:
        segments.append(
            _custom_pad_arc_segment(vertex)
            if vertex.is_round and not _arc_within_budget(vertex)
            else GeomPathSegmentLine()
        )
    return segments


def _arc_within_budget(vertex: PcbExtendedVertex) -> bool:
    """An arc vertex whose saved radius and angles span no more than the arc
    budget: a straight edge to the next vertex.

    Altium's contour of such an arc has no point between its ends
    (Altium's arc contour: a radius not larger than the tolerance, at
    least 100 internal units, gives no intermediate points), as the profile draws one
    (``resolved_inputs._outline_arc``). Its integer endpoints say nothing of its
    direction: overlay Regions that save 45 degree arcs of radius 2 units are drawn as
    straight edges by Altium's Gerber.
    """

    if not (math.isfinite(vertex.radius) and math.isfinite(vertex.start_angle)):
        return False
    if not math.isfinite(vertex.end_angle):
        return False
    # An arc of no sweep is drawn as its one point (``_drawn_arc_end_points``).
    span = _drawn_sweep_degrees(vertex)
    return (
        span > 0.0
        and max(vertex.radius, 0.0) * math.radians(span) <= _ARC_INGRESS_BUDGET_IU
    )


def _reverse_custom_pad_ring(
    points: list[GeomPoint2D], segments: list[GeomPathSegment2D]
) -> tuple[list[GeomPoint2D], list[GeomPathSegment2D]]:
    # The ring runs back from its own first point, as Rust's
    # ``items::oriented_outline`` turns a ring: point k is the saved point
    # (n - k) mod n, and its segment the saved one before it, turned.
    count = len(points)
    reversed_segments: list[GeomPathSegment2D] = []
    for index in range(len(segments)):
        segment = segments[(count - 1 - index) % count]
        if isinstance(segment, GeomPathSegmentCircularArc):
            reversed_segments.append(
                GeomPathSegmentCircularArc(
                    center=segment.center,
                    direction="cw" if segment.direction == "ccw" else "ccw",
                    major_arc=segment.major_arc,
                )
            )
        elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
            reversed_segments.append(
                GeomPathSegmentCircularArcByRadius(
                    radius=segment.radius,
                    direction="cw" if segment.direction == "ccw" else "ccw",
                    major_arc=segment.major_arc,
                )
            )
        else:
            reversed_segments.append(segment)
    return [
        points[(count - index) % count] for index in range(count)
    ], reversed_segments


def _validate_custom_pad_line_edges(points: list[GeomPoint2D]) -> None:
    count = len(points)
    for first in range(count):
        for second in range(first + 1, count):
            shared = _shared_ring_edge_endpoint(points, first, second)
            if shared is not None and _adjacent_line_edges_overlap(
                points[first],
                points[(first + 1) % count],
                points[second],
                points[(second + 1) % count],
                shared,
            ):
                raise ValueError("Custom pad adjacent edges overlap.")
            if shared is None and _line_segments_intersect(
                points[first],
                points[(first + 1) % count],
                points[second],
                points[(second + 1) % count],
            ):
                raise ValueError("Custom pad contour self-intersects.")


def _shared_ring_edge_endpoint(
    points: list[GeomPoint2D], first: int, second: int
) -> GeomPoint2D | None:
    if second == first + 1:
        return points[second]
    if first == 0 and second == len(points) - 1:
        return points[0]
    return None


def _adjacent_line_edges_overlap(
    first_start: GeomPoint2D,
    first_end: GeomPoint2D,
    second_start: GeomPoint2D,
    second_end: GeomPoint2D,
    shared: GeomPoint2D,
) -> bool:
    first_other = first_end if first_start == shared else first_start
    second_other = second_end if second_start == shared else second_start
    first_x, first_y = first_other.x - shared.x, first_other.y - shared.y
    second_x, second_y = second_other.x - shared.x, second_other.y - shared.y
    return (
        first_x * second_y - first_y * second_x == 0
        and first_x * second_x + first_y * second_y > 0
    )


def _line_segments_intersect(
    a: GeomPoint2D, b: GeomPoint2D, c: GeomPoint2D, d: GeomPoint2D
) -> bool:
    def cross(p: GeomPoint2D, q: GeomPoint2D, r: GeomPoint2D) -> int:
        return (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x)

    ac = cross(a, b, c)
    ad = cross(a, b, d)
    ca = cross(c, d, a)
    cb = cross(c, d, b)
    if any(
        (
            ac == 0 and _point_on_line_segment(a, b, c),
            ad == 0 and _point_on_line_segment(a, b, d),
            ca == 0 and _point_on_line_segment(c, d, a),
            cb == 0 and _point_on_line_segment(c, d, b),
        )
    ):
        return True
    return (ac > 0) != (ad > 0) and (ca > 0) != (cb > 0)


def _point_on_line_segment(
    start: GeomPoint2D, end: GeomPoint2D, point: GeomPoint2D
) -> bool:
    return min(start.x, end.x) <= point.x <= max(start.x, end.x) and min(
        start.y, end.y
    ) <= point.y <= max(start.y, end.y)


def _custom_pad_arc_segment(vertex: PcbExtendedVertex) -> GeomPathSegment2D:
    """An arc vertex's segment as Altium draws it, whatever its next vertex:
    about its saved centre, in its drawn direction (``_drawn_clockwise_nm``),
    each end the saved angle's point rounded on its own
    (``_drawn_arc_end_points``), and its drawn sweep's branch, as Rust's
    ``outline::arc_piece`` states every arc."""

    return GeomPathSegmentCircularArc(
        center=_geom_point(vertex.center_x, vertex.center_y),
        direction="cw" if _drawn_clockwise_nm(vertex) else "ccw",
        major_arc=_drawn_sweep_degrees(vertex) > 180.0,
    )


def _custom_pad_arc_sweeps(
    start: PcbExtendedVertex,
    end: PcbExtendedVertex,
    *,
    arc_ingress_error_nm: float = _ARC_INGRESS_ERROR_NM,
) -> tuple[float, float]:
    source_sweep = _custom_pad_source_sweep(start)
    distances = (
        math.hypot(vertex.x - start.center_x, vertex.y - start.center_y)
        for vertex in (start, end)
    )
    source_tolerance = arc_ingress_error_nm / 2.54
    if any(abs(distance - start.radius) > source_tolerance for distance in distances):
        raise ValueError("Custom pad arc endpoints disagree with its radius.")
    start_angle = math.degrees(
        math.atan2(start.y - start.center_y, start.x - start.center_x)
    )
    end_angle = math.degrees(math.atan2(end.y - start.center_y, end.x - start.center_x))
    ccw_sweep = (end_angle - start_angle) % 360.0
    if ccw_sweep == 0.0:
        raise ValueError("Full-circle or zero-sweep custom pad arcs need splitting.")
    return source_sweep, ccw_sweep


def _arc_phase_tolerance_degrees(radius_iu: float, sweep_degrees: float) -> float:
    """How far a saved arc endpoint's phase may sit from its saved angle:
    0.05 degree, or the angle the arc ingress budget subtends on a circle of
    `radius_iu`, up to one degree and a quarter of the sweep. The quarter-sweep
    cap keeps a short arc's two saved angles apart (the Rust reader's
    altium_arc_phase_tolerance_degrees)."""

    if not radius_iu > 0 or math.isnan(sweep_degrees):
        return 0.05
    subtended = math.degrees(_ARC_INGRESS_BUDGET_IU / radius_iu)
    return max(min(subtended, 1.0, abs(sweep_degrees) / 4.0), 0.05)


def _custom_pad_source_sweep(start: PcbExtendedVertex) -> float:
    angles = (start.start_angle, start.end_angle)
    if not all(math.isfinite(angle) for angle in angles) or not (
        math.isfinite(start.radius) and start.radius > 0
    ):
        raise ValueError("Custom pad arc has invalid source angles or radius.")
    raw_sweep = start.end_angle - start.start_angle
    if abs(raw_sweep) > 360.0 + 1e-12:
        raise ValueError("Custom pad arc sweep exceeds 360 degrees.")
    source_sweep = raw_sweep % 360.0
    if source_sweep == 0.0:
        raise ValueError("Full-circle or zero-sweep custom pad arcs need splitting.")
    return source_sweep


def _custom_pad_arc_direction(
    start: PcbExtendedVertex, source_sweep: float, ccw_sweep: float
) -> Literal["cw", "ccw"]:
    ccw_error = abs(ccw_sweep - source_sweep)
    cw_error = abs((360.0 - ccw_sweep) - source_sweep)
    tolerance = _arc_phase_tolerance_degrees(start.radius, source_sweep)
    if min(ccw_error, cw_error) > 2 * tolerance - 0.05:
        raise ValueError("Custom pad arc angles disagree with its endpoints.")
    if abs(ccw_error - cw_error) <= 2 * tolerance - 0.05:
        actual_start = math.degrees(
            math.atan2(start.y - start.center_y, start.x - start.center_x)
        )
        start_error = abs((actual_start - start.start_angle + 180.0) % 360.0 - 180.0)
        end_error = abs((actual_start - start.end_angle + 180.0) % 360.0 - 180.0)
        if min(start_error, end_error) > tolerance:
            raise ValueError("Custom pad arc start disagrees with its source angles.")
        return "ccw" if start_error < end_error else "cw"
    return "ccw" if ccw_error < cw_error else "cw"


def _line_region_ring(
    vertices: Sequence[PcbExtendedVertex | PcbSimpleVertex],
    *,
    clockwise: bool,
) -> GeomRing2D:
    points = _distinct_region_points(vertices)
    return _canonical_line_ring(
        points,
        clockwise=clockwise,
        turnless=_turnless(_saved_units(vertex) for vertex in vertices),
    )


def _line_hole_rings(
    holes: Sequence[Sequence[PcbExtendedVertex | PcbSimpleVertex]],
) -> list[GeomRing2D]:
    return _area_hole_rings(
        holes, lambda vertices: _line_region_ring(vertices, clockwise=True)
    )


def _area_hole_rings(
    holes: Sequence[_HoleVertices],
    ring: Callable[[_HoleVertices], GeomRing2D],
) -> list[GeomRing2D]:
    """A region's hole rings, without the holes that have no area.

    A hole with no area cuts nothing, so the region is drawn whole. Altium's
    pour saves such holes, three points within a billionth of a unit of each
    other, and Altium's Gerber fills the pour around them.
    """

    rings: list[GeomRing2D] = []
    for vertices in holes:
        try:
            rings.append(ring(vertices))
        except DegenerateGeometryError:
            continue
    return rings


def _distinct_region_points(
    vertices: Sequence[PcbExtendedVertex | PcbSimpleVertex],
) -> list[GeomPoint2D]:
    points: list[GeomPoint2D] = []
    for vertex in vertices:
        point = _region_point(vertex)
        if not points or point != points[-1]:
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    return points


def _one_lap[T](items: Sequence[T], key: Callable[[T], object]) -> list[T]:
    """A region contour saved as k laps of the same vertices, as one lap.

    Altium fills a region contour by its nonzero winding: its Gerber writes
    the contour as saved, the repeated laps included, as one dark region and
    a hole as a clear region, so
    a lap repeated covers the area of one lap. ``key`` names a vertex in
    whole units, so laps compare exactly.
    """

    keys = [key(item) for item in items]
    count = len(keys)
    for laps in range(count // 3, 1, -1):
        if count % laps:
            continue
        size = count // laps
        if all(keys[index] == keys[index % size] for index in range(size, count)):
            return list(items[:size])
    return list(items)


def _point_key(point: GeomPoint2D) -> tuple[int, int]:
    return (round(point.x), round(point.y))


def _canonical_line_ring(
    points: list[GeomPoint2D],
    *,
    clockwise: bool,
    turnless: bool = False,
) -> GeomRing2D:
    """The ring of ``points`` turned clockwise or counter-clockwise; a ring
    ``turnless`` (``_turnless``), or of no area in whole nanometres, keeps
    the turn and start it is saved with."""

    points = _one_lap(points, _point_key)
    if len(points) < 3:
        raise DegenerateGeometryError(
            "Realized polygon ring needs three distinct points."
        )
    area_twice = sum(
        current.x * following.y - following.x * current.y
        for current, following in zip(points, points[1:] + points[:1], strict=True)
    )
    if area_twice == 0 and not _encloses_area(points):
        raise DegenerateGeometryError("Realized polygon ring has zero area.")
    # A ring whose lobes cancel (a figure eight of equal lobes) has no
    # orientation and is kept as saved: Altium's Gerber and IPC-2581 write
    # the contour as saved and fill both lobes.
    if not turnless and area_twice != 0 and (area_twice < 0) != clockwise:
        points.reverse()
    return GeomRing2D(
        points=points,
        segs=[GeomPathSegmentLine() for _ in points],
    )


def _turnless(units: Iterable[tuple[float, float]]) -> bool:
    """Whether a Region's saved contour encloses no signed area in whole
    internal units, ties to even, exactly: its lobes cancel (a figure eight
    of equal lobes), so it has no turn and keeps the turn and start it is
    saved with, as Altium's IPC-2581 writes it. Its area in nanometres would
    decide it by their rounding (Rust ``outline::turnless_rings``)."""

    whole = [(round(x), round(y)) for x, y in units]
    return (
        sum(
            x0 * y1 - x1 * y0
            for (x0, y0), (x1, y1) in zip(whole, whole[1:] + whole[:1], strict=True)
        )
        == 0
    )


def _saved_units(vertex: PcbExtendedVertex | PcbSimpleVertex) -> tuple[float, float]:
    """A vertex's position in internal units as its record saves it
    (``_vertex_nm`` converts the same value)."""

    if (
        isinstance(vertex, PcbExtendedVertex)
        and vertex.saved_x is not None
        and vertex.saved_y is not None
    ):
        return (float(vertex.saved_x), float(vertex.saved_y))
    return (float(vertex.x), float(vertex.y))


def _encloses_area(points: list[GeomPoint2D]) -> bool:
    """Whether a ring of zero signed area still encloses area wider than
    the tolerance: its lobes cancel, rather than its points lying on a
    line."""

    ring = Polygon([(point.x, point.y) for point in points])
    return bool(area_parts(make_valid(ring)))


def _region_point(vertex: PcbExtendedVertex | PcbSimpleVertex) -> GeomPoint2D:
    x, y = _vertex_nm(vertex)
    return GeomPoint2D(_bounded_geom_coordinate(x), _bounded_geom_coordinate(y))


def _vertex_nm(vertex: PcbExtendedVertex | PcbSimpleVertex) -> tuple[int, int]:
    """A vertex's position in nm, converted once from the value its record
    saves, ties to even: whole units, or a binary64 (a hole's vertex, a
    component body's line outline vertex), read exactly, as Rust reads it."""

    if isinstance(vertex, PcbExtendedVertex):
        if vertex.saved_x is not None and vertex.saved_y is not None:
            return (
                _binary_double_source_to_nm(vertex.saved_x),
                _binary_double_source_to_nm(vertex.saved_y),
            )
        return pcb_internal_to_nm(vertex.x), pcb_internal_to_nm(vertex.y)
    return (
        _binary_double_source_to_nm(vertex.x),
        _binary_double_source_to_nm(vertex.y),
    )


def _binary_double_source_to_nm(value: float) -> int:
    if not math.isfinite(value):
        raise ValueError("Realized polygon coordinate must be finite.")
    numerator, denominator = value.as_integer_ratio()
    nanometers = _round_ratio_ties_even(numerator * 127, denominator * 50)
    return _bounded_geom_coordinate(nanometers)


def _bounded_geom_coordinate(value: int) -> int:
    if not -(2**63) <= value <= (2**63) - 1:
        raise ValueError("Realized polygon coordinate exceeds Geom int64.")
    return value


def _is_pure_keepout_direct_source(
    source: AltiumPcbTrack
    | AltiumPcbArc
    | AltiumPcbFill
    | AltiumPcbRegion
    | AltiumPcbShapeBasedRegion,
) -> bool:
    """True for a keepout source carrying no other classification."""
    return (
        source.is_keepout
        and not source.is_polygon_outline
        and source.polygon_index == _UNCLASSIFIED_POLYGON_INDEX
    )


def _route_item(
    candidate: _CopperSourceCandidate,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    source = candidate.source
    if isinstance(source, AltiumPcbRegion) and (
        shelved := _shelved_pour_diagnostic(source, pcbdoc, selector.layer_ref)
    ):
        # A shelved pour's Regions6 copy without a shape-based twin: left out
        # with the shelved pour's info, as Altium's Gerber leaves it out and as
        # the Rust view reports it (``artwork::shelved_pour``).
        return None, shelved
    if not isinstance(source, (AltiumPcbTrack, AltiumPcbArc)):
        return None, _source_diagnostic(
            "source_kind_resolution_pending",
            selector.layer_ref,
            source,
            f"{candidate.collection_name} copper is not resolved by this walking slice.",
        )
    if candidate.layer_scope != "exact":
        return None, _source_diagnostic(
            "unresolved_layer",
            selector.layer_ref,
            source,
            "Route layer identity is unresolved and cannot be assigned to this layer.",
        )
    not_a_number = _arc_angle_not_a_number(source, selector.layer_ref)
    if not_a_number is not None:
        return None, not_a_number
    if _is_pure_keepout_direct_source(source):
        # Keepout-classified sources are design constraint objects, never
        # manufactured copper; fabrication outputs omit them entirely.
        return None, _keepout_not_manufactured(selector.layer_ref, source)
    recipe, classification_diagnostic = _route_recipe(
        candidate, source, selector, pcbdoc
    )
    if classification_diagnostic is not None and recipe is None:
        return None, classification_diagnostic
    # A saved polygon stroke keeps its own net, which Altium often saves empty
    # on a netted pour: its IPC-2581 export gives such strokes no net.
    net, relation_diagnostic = _indexed_relationship(
        source.net_index,
        pcbdoc.nets,
        relation="net",
        layer_ref=selector.layer_ref,
        source=source,
    )
    if relation_diagnostic is not None:
        return None, relation_diagnostic
    component, relation_diagnostic = _indexed_relationship(
        source.component_index,
        pcbdoc.components,
        relation="component",
        layer_ref=selector.layer_ref,
        source=source,
    )
    if relation_diagnostic is not None:
        return None, relation_diagnostic
    try:
        geometry = _route_geometry(source)
    except (TypeError, ValueError) as exc:
        return None, _failure_diagnostic(
            "invalid_route_geometry", selector.layer_ref, source, exc
        )
    return (
        DrawnItem(
            id=f"route.{candidate.collection_name[:-1]}.{candidate.collection_ordinal}",
            # A polygon's track or arc on copper (a hatched pour's) is its
            # poured copper.
            kind=(
                "polygon_copper"
                if source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX
                else "route"
            ),
            ordinal=candidate.product_ordinal,
            layer_ref=selector.layer_ref,
            geometry=geometry,
            source_object=source,
            net=net,
            component=component,
            recipe=recipe,
        ),
        classification_diagnostic,
    )


def _keepout_not_manufactured(
    layer_ref: PcbLayerRef, source: object
) -> PcbFabDiagnostic:
    """A keepout track, arc or fill on copper, an overlay or a mechanical
    layer (there also a copper region) restricts routing and is not
    manufactured: an info, as in the Rust view (``artwork::keepout``)."""

    return _info_diagnostic(
        "keepout_not_manufactured",
        "A keepout restricts routing and is not manufactured.",
        layer_ref,
        source,
    )


def _route_recipe(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbTrack | AltiumPcbArc,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
) -> tuple[AltiumPcbPolygon | None, PcbFabDiagnostic | None]:
    if source.is_keepout:
        return None, _source_diagnostic(
            "classified_route_resolution_pending",
            selector.layer_ref,
            source,
            "Keepout route geometry needs its owning resolver.",
        )
    if source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX:
        return _saved_polygon_stroke_definition(candidate, source, selector, pcbdoc)
    if source.is_polygon_outline:
        return None, _source_diagnostic(
            "classified_route_resolution_pending",
            selector.layer_ref,
            source,
            "Unowned polygon outline geometry needs its owning resolver.",
        )
    return None, None


def _saved_polygon_stroke_definition(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbTrack | AltiumPcbArc,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
) -> tuple[AltiumPcbPolygon | None, PcbFabDiagnostic | None]:
    index = source.polygon_index
    if not 0 <= index < len(pcbdoc.polygons):
        return None, _source_diagnostic(
            "corrupt_identity",
            selector.layer_ref,
            source,
            f"Saved polygon stroke references missing polygon index {index}.",
        )
    definition = pcbdoc.polygons[index]
    shelved = _shelved_pour_diagnostic(source, pcbdoc, selector.layer_ref)
    if shelved is not None:
        # A shelved pour's strokes are left out, as its regions are.
        return None, shelved
    try:
        definition_layer = definition.layer_ref
    except ValueError:
        definition_layer = None
    if not _is_active_ordinary_polygon(definition) or candidate.linked_polygon_children:
        return None, _source_diagnostic(
            "classified_route_resolution_pending",
            selector.layer_ref,
            source,
            "Saved polygon stroke has no active polygon on its layer to belong to.",
        )
    if definition_layer != selector.layer_ref:
        return definition, _pour_child_warning(
            "polygon_layer_mismatch",
            definition,
            selector.layer_ref,
            "A pour's saved copper lies on another layer than the pour; it is "
            "drawn as saved, on its own layer.",
        )
    return definition, None


def _fill_item(
    candidate: _CopperSourceCandidate,
    source: AltiumPcbFill,
    selector: LayerSelection,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    if candidate.layer_scope != "exact":
        return None, _source_diagnostic(
            "unresolved_layer",
            selector.layer_ref,
            source,
            "Fill layer identity is unresolved and cannot be assigned to this layer.",
        )
    if _is_pure_keepout_direct_source(source):
        # Keepout-classified sources are design constraint objects, never
        # manufactured copper; fabrication outputs omit them entirely.
        return None, _keepout_not_manufactured(selector.layer_ref, source)
    if (
        source.is_keepout
        or source.is_polygon_outline
        or source.polygon_index != _UNCLASSIFIED_POLYGON_INDEX
    ):
        return None, _source_diagnostic(
            "classified_fill_resolution_pending",
            selector.layer_ref,
            source,
            "Keepout and polygon-classified fill geometry needs its owning resolver.",
        )
    net, component, diagnostic = _source_relationships(
        source,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return None, diagnostic
    try:
        geometry, source_to_board = _fill_geometry(source)
    except (TypeError, ValueError) as exc:
        return None, _failure_diagnostic(
            "invalid_fill_geometry", selector.layer_ref, source, exc
        )
    return (
        DrawnItem(
            id=f"fill.{candidate.collection_ordinal}",
            kind="fill",
            ordinal=candidate.product_ordinal,
            layer_ref=selector.layer_ref,
            geometry=geometry,
            source_object=source,
            net=net,
            component=component,
            source_to_board=source_to_board,
        ),
        None,
    )


# A pad's stack mode: one land on every copper layer (Pads6 SubRecord 6).
_SIMPLE_PAD_STACK = 0


def _has_custom_pad_shape_on_layer(
    candidate: _CopperSourceCandidate,
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    *,
    board: bool = True,
) -> bool:
    """Whether a pad draws its custom body on this copper layer: a surface
    pad's own layer; a board's simple-stack pad every copper layer, as its one
    shape, as Altium draws it; a top-middle-bottom or full-stack pad, or a
    library footprint's pad, each layer it saves a body for."""

    if pad.custom_shape is None:
        return False
    if (
        isinstance(pad.custom_shape, AltiumPcbCustomPadShape)
        and not pad.custom_shape.stored_bodies()
    ):
        # No Region links to the pad: it is drawn as its stack land.
        return False
    if candidate.layer_scope == "exact":
        return True
    if not isinstance(pad.custom_shape, AltiumPcbCustomPadShape):
        return True
    if board and pad.pad_mode == _SIMPLE_PAD_STACK:
        return True
    shape = cast(AltiumPcbCustomPadShape, pad.custom_shape)
    return (
        shape.get_layer_shape(layer.ref.legacy_layer_id) is not None
        or shape.get_layer_shape(None) is not None
    )


def _pad_item(
    candidate: _CopperSourceCandidate,
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
    omit_drilled_away_inner_lands: bool = False,
) -> tuple[DrawnItem | tuple[DrawnItem, ...] | None, PcbFabDiagnostic | None]:
    if candidate.layer_scope == "unresolved":
        return None, _source_diagnostic(
            "unresolved_layer",
            _required_layer_ref(layer),
            pad,
            "Pad layer identity is unresolved and cannot be assigned to this layer.",
        )
    if _outside_region_substack(
        pcbdoc, layer_stack, pad.x, pad.y, _required_layer_ref(layer)
    ):
        if candidate.layer_scope == "all":
            return None, None
        # Altium's Gerber draws no land for a surface pad whose layer is not
        # in the substack where it lies: the model
        # keeps the pad, the output follows Altium.
        return None, replace(
            _source_diagnostic(
                "pad_layer_outside_region_substack",
                _required_layer_ref(layer),
                pad,
                "The pad's layer is not in the substack where it lies; Altium "
                "draws no land there, and neither does the Fab view.",
            ),
            severity="info",
        )
    try:
        land = _selected_pad_land(
            pad, layer, layer_stack, footprint_sources=footprint_sources
        )
    except PcbResolvedInputError as exc:
        return None, _source_diagnostic(
            exc.code, _required_layer_ref(layer), pad, exc.detail
        )
    if _has_custom_pad_shape_on_layer(
        candidate, pad, layer, board=footprint_sources is None
    ):
        return _custom_pad_item(
            candidate,
            pad,
            layer,
            land,
            pcbdoc,
            footprint_sources=footprint_sources,
        )
    if land is None:
        return None, _pad_land_removed_note(pad, layer)
    copper_free = _copper_free_land_result(
        pad, land, layer, omit_drilled_away_inner_lands
    )
    if copper_free is not None:
        return copper_free
    if counterhole_covers_land(
        pcbdoc,
        pad,
        land.width_source_units.selected_value,
        land.height_source_units.selected_value,
    ):
        return None, PcbFabDiagnostic(
            code="pad_land_inside_counterhole",
            severity="info",
            message="The pad's counterhole is at least as wide as its land on "
            "this layer; Altium flashes no land there, and neither does the view.",
            layer_ref=_required_layer_ref(layer),
            source_object=pad,
        )
    relationships = _source_relationships(
        pad,
        pcbdoc,
        _required_layer_ref(layer),
        footprint_sources=footprint_sources,
    )
    if relationships[2] is not None:
        return None, relationships[2]
    if _raw_thermal_land(land):
        return _raw_thermal_land_items(
            candidate, pad, layer, land, pcbdoc, relationships[:2]
        )
    try:
        geometry, source_to_board = _pad_land_geometry(land)
    except ValueError as exc:
        return None, _failure_diagnostic(
            "unsupported_pad_land_geometry", _required_layer_ref(layer), pad, exc
        )
    # A custom pad no body links to, then the stack shape, then a custom pad
    # with no body on this layer: one note each, the first that applies.
    shape_warning = (
        _custom_pad_body_unlinked(candidate, pad, _required_layer_ref(layer), pcbdoc)
        or _pad_shape_warning(land, _required_layer_ref(layer), pad)
        or _custom_pad_layer_body_note(pad, layer)
    )
    return (
        DrawnItem(
            id=(
                f"pad_land.pad.{candidate.collection_ordinal}."
                f"{_required_layer_ref(layer).token.lower()}"
            ),
            kind="pad_land",
            ordinal=candidate.product_ordinal,
            layer_ref=_required_layer_ref(layer),
            geometry=geometry,
            source_object=pad,
            net=relationships[0],
            component=relationships[1],
            recipe=land,
            source_to_board=source_to_board,
        ),
        shape_warning,
    )


def _raw_thermal_land(land: ResolvedPadLandInput) -> bool:
    """Whether a land's shape is a raw Circle or Arc (shape codes 4 and 5), which
    Altium flashes as a thermal relief. Shape code 4 is also an alternate
    rounded rectangle, which has a corner; the raw circle has none."""

    code = land.shape_code.selected_value
    return code == 5 or (code == 4 and land.corner_radius_percent_e12 is None)


# The directions of a raw-shape thermal's four gaps, fixed whatever the pad's
# rotation (degrees).
_RAW_THERMAL_GAPS = (45.0, 135.0, 225.0, 315.0)


def _raw_thermal_rules(
    pad: AltiumPcbPad,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    owners: tuple[object | None, object | None],
    diagnostics: list[PcbFabDiagnostic],
) -> _PlaneRules:
    """The PlaneConnect values a raw-shape thermal takes: the rule that
    applies to the pad, as for a hole through a plane. A rule whose style is
    not Relief, or whose entries are not 4, draws the flash all the same,
    with a warning: the captures show 4-entry Relief rules only."""

    choice = _hole_plane_rule_choice(pcbdoc, pad, owners, {})
    rules = _plane_rules(choice, pad, layer_ref, diagnostics)
    if rules.connect_style != "relief" or rules.entries != 4:
        diagnostics.append(
            replace(
                _source_diagnostic(
                    "raw_shape_thermal_unconfirmed",
                    layer_ref,
                    pad,
                    f"The pad's PlaneConnect rule is {rules.connect_style} with "
                    f"{rules.entries} entries; its raw-shape thermal is drawn "
                    "with 4 gaps of the rule's conductor width, which no Altium "
                    "capture confirms for such a rule.",
                ),
                severity="warning",
            )
        )
    return rules


def _raw_thermal_regions(
    land: ResolvedPadLandInput, rules: _PlaneRules, grow_nm: float
) -> tuple[GeomPlanarRegion, ...] | None:
    """A raw Circle or Arc land as Altium flashes it, aperture macro
    primitive 7: a ring whose outer diameter is the land's X size and whose
    inner one is that less twice the PlaneConnect air gap, cut by four gaps
    as wide as its conductor width along the diagonals, not turned with the
    pad; a mask or paste opening grows both diameters by its expansion
    (``grow_nm``). None when the ring or the gaps leave no copper."""

    center = Coordinate2D(
        int(round(pcb_internal_to_nm(land.center_x_source_units.selected_value))),
        int(round(pcb_internal_to_nm(land.center_y_source_units.selected_value))),
    )
    outer = pcb_internal_to_nm(land.width_source_units.selected_value) / 2 + grow_nm
    inner = outer - pcb_internal_to_nm(rules.air_gap)
    half = pcb_internal_to_nm(rules.conductor_width) / 2
    # Where two neighbouring gaps' edges meet, on the piece's bisector.
    apex = half / math.sin(math.radians(45.0))
    if half < 0 or outer <= max(inner, apex) or inner < 0:
        return None
    ends = (*_RAW_THERMAL_GAPS[1:], _RAW_THERMAL_GAPS[0] + 360.0)
    regions: list[GeomPlanarRegion] = []
    for start, end in zip(_RAW_THERMAL_GAPS, ends, strict=True):
        if inner > apex:
            turns = (
                math.degrees(math.asin(half / outer)),
                math.degrees(math.asin(half / inner)),
            )
            arcs = _gap_arcs(start, end, turns)
            if arcs is None:
                return None
            regions.append(_gap_region(center, (outer, inner), arcs))
        else:
            # The gaps cover the inner circle: the piece ends where their
            # edges meet (primitive 7 with a gap wider than the ring allows).
            regions.append(_raw_thermal_wedge(center, outer, apex, half, start, end))
    return tuple(regions)


def _raw_thermal_wedge(
    center: Coordinate2D,
    outer: float,
    apex: float,
    half: float,
    start: float,
    end: float,
) -> GeomPlanarRegion:
    """One piece of a thermal whose gaps meet inside its ring: the outer arc
    between the two gaps' edges, then straight to where they meet."""

    turn = math.degrees(math.asin(half / outer))

    return GeomPlanarRegion(
        outer=GeomRing2D(
            points=[
                _polar_point_nm(center, outer, start + turn),
                _polar_point_nm(center, outer, end - turn),
                _polar_point_nm(center, apex, (start + end) / 2.0),
            ],
            segs=[
                GeomPathSegmentCircularArc(
                    center=GeomPoint2D(center.x, center.y),
                    direction="ccw",
                    major_arc=False,
                ),
                GeomPathSegmentLine(),
                GeomPathSegmentLine(),
            ],
        ),
        holes=[],
    )


def _raw_thermal_land_items(
    candidate: _CopperSourceCandidate,
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    owners: tuple[object | None, object | None],
) -> tuple[tuple[DrawnItem, ...] | None, PcbFabDiagnostic | None]:
    """A raw Circle or Arc land's thermal flash (``_raw_thermal_regions``),
    one item per piece."""

    layer_ref = _required_layer_ref(layer)
    notes: list[PcbFabDiagnostic] = []
    rules = _raw_thermal_rules(pad, pcbdoc, layer_ref, owners, notes)
    regions = _raw_thermal_regions(land, rules, 0.0)
    if regions is None:
        return None, _info_diagnostic(
            "pad_land_without_copper",
            "The pad's raw thermal flash leaves no copper: its PlaneConnect air "
            "gap or conductor width is as large as its ring.",
            layer_ref,
            pad,
        )
    item_id = f"pad_land.pad.{candidate.collection_ordinal}.{layer_ref.token.lower()}"
    items = tuple(
        DrawnItem(
            id=item_id if index == 0 else f"{item_id}.part.{index}",
            kind="pad_land",
            ordinal=candidate.product_ordinal,
            layer_ref=layer_ref,
            geometry=region,
            source_object=pad,
            net=owners[0],
            component=owners[1],
            recipe=land,
            source_to_board=GeomAffine2D.identity(),
        )
        for index, region in enumerate(regions)
    )
    return items, (notes[0] if notes else None)


def _custom_pad_body_unlinked(
    candidate: _CopperSourceCandidate,
    pad: AltiumPcbPad,
    layer_ref: PcbLayerRef,
    pcbdoc: AltiumPcbDoc,
) -> PcbFabDiagnostic | None:
    """The warning for a custom pad no body links to: a CustomShapes record
    seeds it, but no Region names it by PADINDEX, so Altium draws its stack
    land and its Regions as Regions of their own. None for any other pad."""

    shape = pad.custom_shape
    if shape is not None:
        if not isinstance(shape, AltiumPcbCustomPadShape) or shape.stored_bodies():
            return None
    elif not any(
        getattr(record, "primitive_index", None) == candidate.collection_ordinal
        for record in getattr(pcbdoc, "custom_shapes", None) or ()
    ):
        return None
    return PcbFabDiagnostic(
        code="custom_pad_body_unlinked",
        severity="warning",
        message="No body of the custom pad joins it: no Region names the pad by "
        "PADINDEX. It is drawn with its stack land.",
        layer_ref=layer_ref,
        source_object=pad,
    )


def _pad_shape_warning(
    land: ResolvedPadLandInput, layer_ref: PcbLayerRef, pad: AltiumPcbPad
) -> PcbFabDiagnostic | None:
    if land.shape_code.selected_value in {1, 2, 3, 4}:
        return None
    return PcbFabDiagnostic(
        code="pad_shape_unnamed",
        severity="warning",
        message=f"Pad shape code {land.shape_code.selected_value} is drawn as the "
        "pad's rectangle, which is not yet checked against Altium.",
        layer_ref=layer_ref,
        source_object=pad,
    )


def _pad_land_removed_note(
    pad: AltiumPcbPad, layer: PcbContextLayer
) -> PcbFabDiagnostic | None:
    """A pad whose unconnected land is removed on this copper layer draws
    none there: an info, as in the Rust view."""

    copper = layer.ref.legacy_layer
    if copper is None or not copper.is_copper():
        return None
    if not pad.is_copper_land_removed(copper):
        return None
    return _info_diagnostic(
        "pad_land_removed",
        "The pad's unconnected land is removed on this layer.",
        _required_layer_ref(layer),
        pad,
    )


def _via_land_removed_note(
    via: AltiumPcbVia,
    layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
    span_of: _SpanOf | None = None,
) -> PcbFabDiagnostic | None:
    """A via whose unconnected land is removed on a layer of its span draws
    none there: an info, as in the Rust view."""

    slot = _via_slot(layer)
    if slot is None or slot >= len(via.is_pad_removed) or not via.is_pad_removed[slot]:
        return None
    span = (span_of or resolve_via_copper_span)(via, layer_stack)
    if all(candidate.ref != layer.ref for candidate in span):
        return None
    return _info_diagnostic(
        "via_land_removed",
        "The via's unconnected land is removed on this layer.",
        _required_layer_ref(layer),
        via,
    )


def _custom_pad_layer_body_note(
    pad: AltiumPcbPad, layer: PcbContextLayer
) -> PcbFabDiagnostic | None:
    """A custom pad that saves bodies but none for this copper layer is
    drawn with its stack's land there: a warning, as in the Rust view."""

    shape = pad.custom_shape
    if not isinstance(shape, AltiumPcbCustomPadShape) or not shape.stored_bodies():
        return None
    return PcbFabDiagnostic(
        code="custom_pad_layer_body_missing",
        severity="warning",
        message="The custom pad saves no body for this layer; drawn with its "
        "stack's land.",
        layer_ref=_required_layer_ref(layer),
        source_object=pad,
    )


def _custom_pad_item(
    candidate: _CopperSourceCandidate,
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    land: ResolvedPadLandInput | None,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    layer_ref = _required_layer_ref(layer)
    shape = pad.custom_shape
    if not isinstance(shape, AltiumPcbCustomPadShape):
        detail = "Custom pad attachment has no supported shape model."
    elif (
        layer_shape := _custom_pad_body_on(
            shape, layer.ref.legacy_layer_id, footprint_sources
        )
    ) is None:
        detail = "Custom pad attachment has no exact layer body."
    else:
        detail = _custom_pad_attachment_error(layer_shape)
        if detail is None and land is not None:
            return _realized_custom_pad_item(
                candidate,
                pad,
                layer_ref,
                land,
                pcbdoc,
                layer_shape,
                footprint_sources=footprint_sources,
            )
        if detail is None:
            detail = "Custom pad land input is unresolved on this layer."
    return None, _source_diagnostic(
        "custom_pad_geometry_pending", layer_ref, pad, detail
    )


def _custom_pad_body_on(
    shape: AltiumPcbCustomPadShape,
    layer_id: int | None,
    footprint_sources: frozenset[int] | None,
) -> AltiumPcbCustomPadLayerShape | None:
    """The body a custom pad draws on one of its copper layers.

    On a board it is the pad's one shape, its last saved body, whatever that
    body's layer (``AltiumPcbCustomPadShape.effective_shape``; Altium
    26.10.1.6 captures). A library
    footprint draws each layer's own body.
    """

    own = shape.get_layer_shape(layer_id)
    if footprint_sources is not None:
        return own
    return shape.effective_shape() or own


def _custom_pad_attachment_error(
    layer_shape: AltiumPcbCustomPadLayerShape,
) -> str | None:
    if not isinstance(layer_shape.shape_region, AltiumPcbShapeBasedRegion):
        return "Custom pad body has no saved shape-based region."
    return None


def _realized_custom_pad_item(
    candidate: _CopperSourceCandidate,
    pad: AltiumPcbPad,
    layer_ref: PcbLayerRef,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    layer_shape: AltiumPcbCustomPadLayerShape,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    net, component, diagnostic = _custom_pad_relationships(
        pad,
        layer_shape,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None and diagnostic.severity == "error":
        return None, diagnostic
    assert isinstance(layer_shape.shape_region, AltiumPcbShapeBasedRegion)
    try:
        geometry = _custom_pad_region_geometry(layer_shape.shape_region)
    except ValueError as exc:
        return None, _source_diagnostic(
            "custom_pad_geometry_pending", layer_ref, pad, str(exc)
        )
    return (
        DrawnItem(
            id=f"pad_land.pad.{candidate.collection_ordinal}.{layer_ref.token.lower()}",
            kind="pad_land",
            ordinal=candidate.product_ordinal,
            layer_ref=layer_ref,
            geometry=geometry,
            source_object=pad,
            net=net,
            component=component,
            recipe=land,
        ),
        diagnostic,
    )


def _custom_pad_relationships(
    pad: AltiumPcbPad,
    layer_shape: AltiumPcbCustomPadLayerShape,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[object | None, object | None, PcbFabDiagnostic | None]:
    net, component, diagnostic = _source_relationships(
        pad,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return None, None, diagnostic
    assert isinstance(layer_shape.region, AltiumPcbRegion)
    assert isinstance(layer_shape.shape_region, AltiumPcbShapeBasedRegion)
    contradicts = False
    for source in (layer_shape.shape_region, layer_shape.region):
        child_net, child_component, diagnostic = _source_relationships(
            source,
            pcbdoc,
            layer_ref,
            footprint_sources=footprint_sources,
        )
        if diagnostic is not None:
            return None, None, diagnostic
        contradicts = contradicts or (
            (child_net is not None and child_net is not net)
            or (child_component is not None and child_component is not component)
        )
    if contradicts:
        # The land is the pad's, with the pad's own net and component; the body
        # that saves others is named once, by its shape-based record.
        return (
            net,
            component,
            _custom_body_warning(
                "custom_pad_relationship_mismatch",
                layer_ref,
                layer_shape.shape_region,
                "Saved custom pad body contradicts its anchor net or component; "
                "the land keeps the pad's own.",
            ),
        )
    return net, component, None


def _copper_free_land_result(
    pad: AltiumPcbPad,
    land: ResolvedPadLandInput,
    layer: PcbContextLayer,
    omit_drilled_away_inner_lands: bool,
) -> tuple[None, PcbFabDiagnostic | None] | None:
    """No land for a drilled pad with no copper, nor, on request, for an inner
    land inside a non-plated hole; ``None`` when the land is drawn."""

    if _is_zero_copper_drilled_pad(pad, land):
        return None, None
    if _land_shape_draws_nothing(pad, land):
        return None, _info_diagnostic(
            "pad_land_without_copper",
            f"Pad shape code {land.shape_code.selected_value} has no form of its "
            "own: Altium draws no copper, solder mask or paste for it.",
            _required_layer_ref(layer),
            pad,
        )
    if (
        min(
            land.width_source_units.selected_value,
            land.height_source_units.selected_value,
        )
        <= 0
    ):
        # A land saved with a width or height that is not positive draws no
        # copper (the catalog's pad_land_without_copper).
        return None, _info_diagnostic(
            "pad_land_without_copper",
            "The pad's land has a width or height that is not positive: it "
            "draws no copper.",
            _required_layer_ref(layer),
            pad,
        )
    if omit_drilled_away_inner_lands and _is_inner_hole_covered_npth(
        pad, land, _required_layer_ref(layer)
    ):
        return None, _drilled_away_inner_land_omitted(pad, layer)
    return None


# Raw pad shapes Altium draws nothing for: Terminator, RoundRect and
# RotatedRect (shape codes 6 to 8), which no editor saves on a pad.
_RAW_SHAPES_WITHOUT_FORM = frozenset({6, 7, 8})


def _land_shape_draws_nothing(
    pad: AltiumPcbPad, land: ResolvedPadLandInput | None
) -> bool:
    """Whether a land's shape gives Altium no form to draw: a raw Terminator,
    RoundRect or RotatedRect shape, or the Custom shape on a pad no custom
    shape record or body joins. Altium draws no copper there and opens no
    solder mask or paste from it."""

    if land is None:
        return False
    code = land.shape_code.selected_value
    if code in _RAW_SHAPES_WITHOUT_FORM:
        return True
    return code == int(PadShape.CUSTOM) and pad.custom_shape is None


# What Altium's Gerber draws on a numbered substack film as on the main one:
# pad and via openings, and the tracks, arcs, fills and regions placed on
# the mask or paste layer.
_FILM_CONFIRMED_SOURCES = (
    AltiumPcbPad,
    AltiumPcbVia,
    AltiumPcbTrack,
    AltiumPcbArc,
    AltiumPcbFill,
    AltiumPcbRegion,
    AltiumPcbShapeBasedRegion,
)


def _film_text_not_drawn(
    text: AltiumPcbText, layer_ref: PcbLayerRef
) -> PcbFabDiagnostic:
    """A Text on a solder mask or paste layer whose anchor lies on a
    numbered substack film: no Gerber film draws it, as Altium's Gerber
    draws none."""

    return _info_diagnostic(
        "film_text_not_drawn",
        "The Text lies in a board region of a numbered substack film; no "
        "film draws it, as Altium's Gerber draws none (its IPC-2581 draws "
        "it on the layer).",
        layer_ref,
        text,
    )


def _film_object_unconfirmed(
    source: object, layer_ref: PcbLayerRef
) -> PcbFabDiagnostic:
    """An object of a kind no capture shows on a numbered substack film,
    drawn there as a pad's opening is."""

    return PcbFabDiagnostic(
        code="film_object_unconfirmed",
        severity="warning",
        message=f"A {type(source).__name__.removeprefix('AltiumPcb')} on a "
        "numbered substack film is drawn there as a pad's opening is; how "
        "Altium's Gerber draws one is not confirmed.",
        layer_ref=layer_ref,
        source_object=source,
    )


def _drilled_away_inner_land_omitted(
    pad: AltiumPcbPad, layer: PcbContextLayer
) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code="drilled_away_inner_land_omitted",
        severity="info",
        message="Inner land of a non-plated pad is inside its hole and was omitted "
        "on request; Altium keeps it.",
        layer_ref=_required_layer_ref(layer),
        source_object=pad,
    )


def _is_zero_copper_drilled_pad(pad: AltiumPcbPad, land: ResolvedPadLandInput) -> bool:
    width = land.width_source_units.selected_value
    height = land.height_source_units.selected_value
    if pad.is_plated:
        return (
            pad.hole_size > 0
            and pad.hole_shape == 0
            and _is_zero_body_plated_pad_shape(pad, land.shape_code.selected_value)
            and width == height == 0
        )
    return pad.hole_size > 0 and (
        width == height == 0 or _is_flat_nonplated_drill_land(pad, land, width, height)
    )


def _is_zero_body_plated_pad_shape(pad: AltiumPcbPad, shape: int) -> bool:
    if shape == 1:
        return True
    return (
        shape == 2
        and pad.pad_mode == 0
        and all(
            value == 0
            for value in (
                pad.top_width,
                pad.top_height,
                pad.mid_width,
                pad.mid_height,
                pad.bot_width,
                pad.bot_height,
            )
        )
    )


def _is_flat_nonplated_drill_land(
    pad: AltiumPcbPad, land: ResolvedPadLandInput, width: int, height: int
) -> bool:
    return (
        min(width, height) == 0
        and max(width, height) > 0
        and land.shape_code.selected_value == 1
        and _flat_drill_covers_land(pad, width, height)
        and land.center_x_source_units.selected_value == pad.x
        and land.center_y_source_units.selected_value == pad.y
    )


def _flat_drill_covers_land(pad: AltiumPcbPad, width: int, height: int) -> bool:
    extent = max(width, height)
    if pad.hole_shape == 0:
        return pad.hole_size >= extent
    return (
        pad.hole_shape == 2
        and pad.hole_size > 0
        and pad.slot_size >= extent
        and pad.slot_rotation % 180 == (90 if height > width else 0)
    )


def _is_inner_hole_covered_npth(
    pad: AltiumPcbPad, land: ResolvedPadLandInput, layer_ref: PcbLayerRef
) -> bool:
    return (
        layer_ref.family == PcbLayerFamily.SIGNAL
        and layer_ref.signal_kind == PcbSignalLayerKind.MID
        and land.layer.source_field == "multilayer_expansion"
        and _round_npth_hole_covers_land(pad, land)
    )


def _round_npth_hole_covers_land(pad: AltiumPcbPad, land: ResolvedPadLandInput) -> bool:
    width = land.width_source_units.selected_value
    return (
        not pad.is_plated
        and pad.hole_shape == 0
        and land.shape_code.selected_value == 1
        and width > 0
        and width == land.height_source_units.selected_value
        and pad.hole_size >= width
        and land.center_x_source_units.selected_value == pad.x
        and land.center_y_source_units.selected_value == pad.y
    )


def _via_item(
    candidate: _CopperSourceCandidate,
    via: AltiumPcbVia,
    layer: PcbContextLayer,
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
    backdrill_start_lands: BackdrillStartLands = "draw",
    span_of: _SpanOf | None = None,
) -> tuple[DrawnItem | None, PcbFabDiagnostic | None]:
    region_warning: PcbFabDiagnostic | None = None
    if _outside_region_substack(
        pcbdoc, layer_stack, via.x, via.y, _required_layer_ref(layer)
    ):
        if _via_span_in_region(pcbdoc, via, layer_stack, span_of):
            return None, None
        region_warning = replace(
            _source_diagnostic(
                "via_span_absent_in_region",
                _required_layer_ref(layer),
                via,
                "No layer of the via's span exists where it lies; its lands are "
                "drawn through the span.",
            ),
            severity="warning",
        )
    try:
        land = resolve_via_land_for_layer(via, layer, layer_stack, span_of)
        span = via.layer_span_refs()
    except (PcbResolvedInputError, ValueError) as exc:
        code = (
            exc.code if isinstance(exc, PcbResolvedInputError) else "unresolved_layer"
        )
        detail = exc.detail if isinstance(exc, PcbResolvedInputError) else str(exc)
        return None, _source_diagnostic(code, _required_layer_ref(layer), via, detail)
    if land is None:
        return None, _via_land_removed_note(via, layer, layer_stack, span_of)
    if footprint_sources is None and _backdrilled_away(
        via, layer, pcbdoc, backdrill_start_lands
    ):
        return None, _info_diagnostic(
            "via_land_backdrilled",
            "A back drill takes the via's land on this layer.",
            _required_layer_ref(layer),
            via,
        )
    relationships = _source_relationships(
        via,
        pcbdoc,
        _required_layer_ref(layer),
        footprint_sources=footprint_sources,
    )
    if relationships[2] is not None:
        return None, relationships[2]
    try:
        geometry = _via_land_geometry(via, land)
    except ValueError as exc:
        return None, _source_diagnostic(
            "invalid_via_land_geometry",
            _required_layer_ref(layer),
            via,
            str(exc),
        )
    return (
        DrawnItem(
            id=(
                f"via_land.via.{candidate.collection_ordinal}."
                f"{_required_layer_ref(layer).token.lower()}"
            ),
            kind="via_land",
            ordinal=candidate.product_ordinal,
            layer_ref=_required_layer_ref(layer),
            geometry=geometry,
            source_object=via,
            net=relationships[0],
            component=relationships[1],
            recipe=land,
            span=span,
        ),
        region_warning,
    )


def _region_copper(
    pcbdoc: AltiumPcbDoc, layer_stack: PcbLayerContext, x: int, y: int
) -> frozenset[PcbLayerRef] | None:
    """The copper layers of the substack where a point (internal units) lies,
    on a board whose primitives use several substacks: its board region's
    substack, else the board's primary one
    (``PcbLayerContext.substack_at``). On a board with one substack in use
    (unused substacks are ignored), that substack's copper when it
    leaves a copper layer out, else None."""

    substacks = active_substacks(layer_stack)
    if len(substacks) < 2:
        if len(substacks) == 1:
            listed = substack_layers(layer_stack, substacks[0])
            if left_out_copper_layers(layer_stack, listed):
                return frozenset(layer.ref for layer in listed if layer.kind.is_copper)
        return None
    substack = layer_stack.substack_at(x / 10_000, y / 10_000)
    if substack is None:
        return None
    return frozenset(
        layer_stack.layer(layer_id).ref
        for layer_id in layer_stack.substack(substack).layers
        if layer_stack.layer(layer_id).kind.is_copper
    )


def _outside_region_substack(
    pcbdoc: AltiumPcbDoc,
    layer_stack: PcbLayerContext,
    x: int,
    y: int,
    layer_ref: PcbLayerRef,
) -> bool:
    """Whether a copper layer is missing from the substack where a point
    lies. Altium plots a Multi-Layer pad's land only on the copper layers of
    its board region's substack."""

    region = _region_copper(pcbdoc, layer_stack, x, y)
    return region is not None and layer_ref not in region


def _via_span_in_region(
    pcbdoc: AltiumPcbDoc,
    via: AltiumPcbVia,
    layer_stack: PcbLayerContext,
    span_of: _SpanOf | None = None,
) -> bool:
    """Whether the substack where a via lies holds a layer of its span:
    Altium's Gerber then draws its lands on those layers alone."""

    region = _region_copper(pcbdoc, layer_stack, via.x, via.y) or frozenset()
    try:
        span = (span_of or resolve_via_copper_span)(via, layer_stack)
    except PcbResolvedInputError:
        return False
    return any(layer.ref in region for layer in span)


def _pad_face_copper(
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    pad: AltiumPcbPad,
    board_face: PcbContextLayer,
    side: Literal["top", "bottom"],
    surface_ref: PcbLayerRef,
) -> PcbContextLayer | None:
    """The copper whose land a pad's mask or paste opening on ``surface_ref``
    takes, on a board of several substacks: the outer copper of the substack where the
    pad lies on that side (``surface_layers``), the main film's or a numbered
    one's (``_surface_films``); None when the pad has no face there, or that face lists
    another layer of the kind. A surface pad whose layer is not the substack's face has
    none. A face copper that is an internal plane is returned too: a pad has no size
    there (``_plane_face_pad_mask_opening``). A face that lists no layer of the kind has
    the fixed one standing in, as on a board of one stack: a flex region that lists no
    solder mask or paste over its face has Altium open its pads on that face's numbered
    films. ``board_face`` elsewhere, save on a board whose one substack leaves copper
    out (``_one_stack_face_copper``)."""

    if len(active_substacks(stack)) < 2:
        return _one_stack_face_copper(stack, pad, board_face, side)
    substack = stack.substack_at(pad.x / 10_000, pad.y / 10_000)
    if substack is None:
        return board_face
    face = PcbLayerFace.TOP if side == "top" else PcbLayerFace.BOTTOM
    surfaces = stack.surface_layers(substack, face)
    if surfaces.copper is None:
        return None
    own = (
        surfaces.solder_paste
        if surface_ref.legacy_layer in {PcbLayer.TOP_PASTE, PcbLayer.BOTTOM_PASTE}
        else surfaces.solder_mask
    )
    if own is not None and stack.layer(own).ref != surface_ref:
        return None
    face_ref = stack.layer(surfaces.copper).ref
    if (
        int(pad.layer) != int(PcbLayer.MULTI_LAYER)
        and pad.layer_state().ref != face_ref
    ):
        return None
    if face_ref == board_face.ref:
        return board_face
    layer, _ = _select_copper_layer(stack, LayerSelection(layer_ref=face_ref))
    return layer


def _is_plane_layer(layer: PcbContextLayer) -> bool:
    return layer.ref.family == PcbLayerFamily.INTERNAL_PLANE


def _plane_face_pad_mask_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    side: Literal["top", "bottom"],
    decisions: dict[int, _MaskDecision],
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[MaskOpening | None, tuple[PcbFabDiagnostic, ...]]:
    """A Multi-Layer pad's opening where its substack's face copper is an
    internal plane: a pad has a size on signal layers only, in Altium's data
    model, so it opens a round dot of twice its
    expansion at its centre, whatever its shape, or its hole grown by the
    expansion from the hole edge."""

    resolved, winner, resolution_diagnostics = _cached_pad_mask_decision(
        pad, pcbdoc, ordinal, decisions, footprint_sources=footprint_sources
    )
    selected_side = resolved.top if side == "top" else resolved.bottom
    warnings = tuple(
        PcbFabDiagnostic(
            code=item.code,
            severity=item.severity,
            message=item.message,
            layer_ref=selector.layer_ref,
            source_object=pad,
        )
        for item in resolution_diagnostics
    )
    if _ordinary_pad_mask_side_omitted(pad, selected_side, footprint_sources):
        return None, (*warnings, *_tented_pad_note(pad, selector, footprint_sources))
    base = int(pad.hole_size) if _mask_from_hole_edge(resolved) else 0
    diameter = base + 2 * selected_side.expansion_source_units.selected_value
    if diameter <= 0:
        return None, warnings
    net, component, relationship_error = _source_relationships(
        pad, pcbdoc, selector.layer_ref, footprint_sources=footprint_sources
    )
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    center = _geom_point(pad.x, pad.y)
    return (
        MaskOpening(
            id=f"mask_opening.pad.{ordinal}.{selector.layer_ref.token.lower()}",
            ordinal=ordinal,
            layer_ref=selector.layer_ref,
            geometry=GeomDisk2D(
                center=Coordinate2D(center.x, center.y),
                radius=_diameter_radius_nm(diameter),
            ),
            source_object=pad,
            net=net,
            component=component,
            winning_rule=winner,
        ),
        warnings,
    )


def _one_stack_face_copper(
    stack: PcbLayerContext,
    pad: AltiumPcbPad,
    board_face: PcbContextLayer,
    side: Literal["top", "bottom"],
) -> PcbContextLayer | None:
    """A pad's face copper on a board of one stack: the stack's outer copper
    on that side, whose land the Multi-Layer pad's opening takes (with the
    Bottom Layer left out, the Top Layer is the bottom face, and Bottom
    Solder opens the pad's top body); a surface pad has a face only on a
    copper layer the stack lists (a left-out Bottom Layer's pad opens
    nothing). A stack that lists no copper has the board's Top and Bottom
    Layer on its faces, and its pads open their saved size."""

    copper = _one_stack_outer_copper(stack, side)
    if copper is None:
        return board_face
    if int(pad.layer) != int(PcbLayer.MULTI_LAYER):
        substacks = active_substacks(stack)
        listed = {layer.ref for layer in substack_layers(stack, substacks[0])}
        return board_face if board_face.ref in listed else None
    return copper


def _one_stack_outer_copper(
    stack: PcbLayerContext, side: Literal["top", "bottom"]
) -> PcbContextLayer | None:
    """The outer copper on one side of a board's one substack; None with no
    or several substacks, or a substack that lists no copper."""

    substacks = active_substacks(stack)
    if len(substacks) != 1:
        return None
    copper = sorted(
        (
            layer
            for layer in substack_layers(stack, substacks[0])
            if layer.kind.is_copper
        ),
        key=lambda layer: layer.order,
    )
    if not copper:
        return None
    return copper[0] if side == "top" else copper[-1]


def _source_relationships(
    source: (
        AltiumPcbArc
        | AltiumPcbFill
        | AltiumPcbPad
        | AltiumPcbRegion
        | AltiumPcbShapeBasedRegion
        | AltiumPcbTrack
        | AltiumPcbVia
    ),
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef | None,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[object | None, object | None, PcbFabDiagnostic | None]:
    if footprint_sources is not None:
        return (
            None,
            None,
            _footprint_membership_diagnostic(source, footprint_sources, layer_ref),
        )
    net, diagnostic = _indexed_relationship(
        source.net_index,
        pcbdoc.nets,
        relation="net",
        layer_ref=layer_ref,
        source=source,
        unlinked_past_table=True,
    )
    if diagnostic is not None:
        return None, None, diagnostic
    component, diagnostic = _indexed_relationship(
        source.component_index,
        pcbdoc.components,
        relation="component",
        layer_ref=layer_ref,
        source=source,
        unlinked_past_table=True,
    )
    return net, component, diagnostic


def _dangling_links(source: object, pcbdoc: AltiumPcbDoc) -> tuple[str, ...]:
    """The links of a record that name nothing the board holds: an integer
    net, component or polygon index past its table. Altium's reader resolves
    each through a bounds-checked lookup that finds nothing there, so the
    record loads without that link (the Rust view's ``links::dangling``)."""

    missing: list[str] = []
    for relation, attribute, table, none in (
        ("net", "net_index", pcbdoc.nets, (0xFFFF, 0xFFFFFFFF)),
        ("component", "component_index", pcbdoc.components, (0xFFFF, 0xFFFFFFFF)),
        (
            "polygon",
            "polygon_index",
            pcbdoc.polygons,
            (_UNCLASSIFIED_POLYGON_INDEX, _PLANE_OUTLINE_POLYGON_INDEX),
        ),
    ):
        index = getattr(source, attribute, None)
        if (
            isinstance(index, int)
            and not isinstance(index, bool)
            and index not in none
            and not 0 <= index < len(table)
        ):
            missing.append(f"{relation} index {index}")
    return tuple(missing)


def _dangling_link_warnings(
    items: Sequence[DrawnItem], pcbdoc: AltiumPcbDoc, layer_ref: PcbLayerRef
) -> tuple[PcbFabDiagnostic, ...]:
    """One ``link_target_missing`` warning on a copper layer for each record
    drawn there that names a net, component or polygon the board does not
    hold."""

    warnings: list[PcbFabDiagnostic] = []
    seen: set[int] = set()
    for item in items:
        source = item.source_object
        if source is None or id(source) in seen:
            continue
        seen.add(id(source))
        missing = _dangling_links(source, pcbdoc)
        if missing:
            warnings.append(
                PcbFabDiagnostic(
                    code="link_target_missing",
                    severity="warning",
                    message=f"The record names {' and '.join(missing)}, which the "
                    "board does not hold; it is drawn as saved, without that link.",
                    layer_ref=layer_ref,
                    source_object=source,
                )
            )
    return tuple(warnings)


def _fill_geometry(source: AltiumPcbFill) -> tuple[GeomRectangle2D, GeomAffine2D]:
    if source.pos1_x == source.pos2_x or source.pos1_y == source.pos2_y:
        # Altium's Gerber draws nothing for it on copper, solder mask, paste
        # and overlay layers (captured in 26.10.1.6): a source that is not
        # drawn reports the info degenerate_geometry_skipped.
        raise DegenerateGeometryError(
            "A fill of no width or height covers no area and draws nothing."
        )
    width = _positive_dimension_nm(abs(source.pos2_x - source.pos1_x))
    height = _positive_dimension_nm(abs(source.pos2_y - source.pos1_y))
    rotation = float(source.rotation)
    if not math.isfinite(rotation):
        raise ValueError("Fill rotation must be finite.")
    center = GeomPoint2D(
        _round_ratio_ties_even((source.pos1_x + source.pos2_x) * 127, 100),
        _round_ratio_ties_even((source.pos1_y + source.pos2_y) * 127, 100),
    )
    geometry = GeomRectangle2D(
        center=Coordinate2D(0, 0),
        width=width,
        height=height,
    )
    return geometry, _record_affine(Coordinate2D(center.x, center.y), rotation % 360.0)


def _require_land_area(width: int, height: int) -> None:
    """Altium's Gerber draws nothing for a zero or negative land; old boards
    save negative lands on non-plated holes."""

    if width <= 0 or height <= 0:
        raise DegenerateGeometryError(f"Pad land {width} x {height} has no area.")


def _pad_land_geometry(
    land: ResolvedPadLandInput,
) -> tuple[GeomArea2D, GeomAffine2D]:
    width = land.width_source_units.selected_value
    height = land.height_source_units.selected_value
    _require_land_area(width, height)
    width_nm = _positive_dimension_nm(width)
    height_nm = _positive_dimension_nm(height)
    center = Coordinate2D(
        pcb_internal_to_nm(land.center_x_source_units.selected_value),
        pcb_internal_to_nm(land.center_y_source_units.selected_value),
    )
    shape = land.shape_code.selected_value
    if shape == 1 and width_nm == height_nm:
        return GeomDisk2D(center=center, radius=_diameter_radius_nm(width)), (
            GeomAffine2D.identity()
        )
    rotation = land.rotation_degrees.selected_value
    turned = False
    if shape == 1:
        geometry: GeomArea2D = GeomCapsule2D(
            center=Coordinate2D(0, 0),
            length=max(width_nm, height_nm),
            width=min(width_nm, height_nm),
        )
        # Capsules run along local X; Altium's height runs along local Y.
        angle, turned = rotation, height_nm > width_nm
    elif shape == 2:
        geometry = GeomRectangle2D(
            center=Coordinate2D(0, 0),
            width=width_nm,
            height=height_nm,
        )
        cardinal = _rectangular_pad_cardinal_affine(center, rotation % 360.0)
        if cardinal is not None:
            return geometry, cardinal
        angle = rotation
    elif shape == 3:
        geometry = _octagonal_pad_geometry(width, height)
        angle = rotation
    elif shape == 4:
        geometry, turned = _rounded_pad_geometry(land, width_nm, height_nm)
        angle = rotation
    else:
        # Another saved shape code is drawn as the pad's rectangle; its
        # copper item carries pad_shape_unnamed.
        geometry = GeomRectangle2D(
            center=Coordinate2D(0, 0), width=width_nm, height=height_nm
        )
        angle = rotation
    return geometry, _turned_affine(center, angle, turned=turned)


# A quarter turn, exactly.
_QUARTER_TURN = GeomAffine2D(0.0, 1.0, -1.0, 0.0, 0.0, 0.0)


def _turned_affine(center: Coordinate2D, angle: float, *, turned: bool) -> GeomAffine2D:
    """A record's placement (``_record_affine``), turned a further exact
    quarter turn when ``turned``: a capsule taller than wide runs along its
    frame's y axis, its frame's own rotation evaluated once, as Rust's view
    turns it."""

    placement = _record_affine(center, angle % 360.0)
    return placement.compose(_QUARTER_TURN) if turned else placement


def _record_affine(center: Coordinate2D, angle: float) -> GeomAffine2D:
    """A record's placement: its centre and its saved rotation, a quarter
    turn by its exact matrix (as the Rust view states it)."""

    cardinal = _rectangular_pad_cardinal_affine(center, angle)
    if cardinal is not None:
        return cardinal
    return GeomAffine2D.translation(center.x, center.y).compose(
        GeomAffine2D.rot_deg(angle)
    )


def _rectangular_pad_cardinal_affine(
    center: Coordinate2D, angle: float
) -> GeomAffine2D | None:
    # The selected source angle establishes these exact rotations; a consumer
    # must not infer them by snapping an approximately cardinal affine.
    matrices = {
        0.0: (1.0, 0.0, 0.0, 1.0),
        90.0: (0.0, 1.0, -1.0, 0.0),
        180.0: (-1.0, 0.0, 0.0, -1.0),
        270.0: (0.0, -1.0, 1.0, 0.0),
    }
    linear = matrices.get(angle)
    if linear is None:
        return None
    return GeomAffine2D(*linear, float(center.x), float(center.y))


# Altium's octagon cuts every corner of its box.
_OCTAGON_CORNERS: list[GeomRectangleCorner] = [
    "lower_left",
    "lower_right",
    "upper_right",
    "upper_left",
]


def _octagonal_pad_geometry(width: int, height: int) -> GeomChamferedRectangle2D:
    """Altium's octagonal body of a ``width`` by ``height`` box (source
    units) at the origin: each corner cut by a quarter of its smaller side,
    stated as Geom's chamfered rectangle, its sides and chamfer each
    converted from source units and rounded once, ties to even."""

    width_nm = _round_ratio_ties_even(width * 254, 100)
    height_nm = _round_ratio_ties_even(height * 254, 100)
    chamfer = _round_ratio_ties_even(min(width, height) * 127, 200)
    if chamfer <= 0 or 2 * chamfer >= min(width_nm, height_nm):
        raise ValueError("Octagonal pad chamfer collapses after nanometer conversion.")
    return GeomChamferedRectangle2D(
        center=Coordinate2D(x=0, y=0),
        width=width_nm,
        height=height_nm,
        chamfer=chamfer,
        corners=list(_OCTAGON_CORNERS),
    )


def chamfered_rectangle_region(area: GeomChamferedRectangle2D) -> GeomPlanarRegion:
    """A chamfered rectangle as the region of its straight edges, counter
    clockwise from its lower right corner, as the view drew an octagon before
    it stated the primitive (the IPC-2581 writer's contour)."""

    cx, cy = area.center.x, area.center.y
    half_width, half_height = area.width // 2, area.height // 2
    c = area.chamfer
    cut = set(area.corners)
    right, left = cx + half_width, cx - half_width
    top, bottom = cy + half_height, cy - half_height
    lower_right = "lower_right" in cut
    points: list[tuple[int, int]] = [
        (right, bottom + c) if lower_right else (right, bottom)
    ]
    for corner, ends, at in (
        ("upper_right", ((right, top - c), (right - c, top)), (right, top)),
        ("upper_left", ((left + c, top), (left, top - c)), (left, top)),
        ("lower_left", ((left, bottom + c), (left + c, bottom)), (left, bottom)),
    ):
        points += list(ends) if corner in cut else [at]
    if lower_right:
        points.append((right - c, bottom))
    return GeomPlanarRegion(
        outer=_canonical_line_ring(
            [GeomPoint2D(x, y) for x, y in points], clockwise=False
        ),
        holes=[],
    )


def _rounded_pad_geometry(
    land: ResolvedPadLandInput,
    width_nm: int,
    height_nm: int,
) -> tuple[GeomArea2D, bool]:
    """A rounded rectangle land, and whether its frame is turned a further
    quarter turn (a full-radius land taller than wide, ``_turned_affine``)."""
    corner = land.corner_radius_percent_e12
    if corner is None:
        raise ValueError("Rounded pad has no resolved corner radius.")
    percent_e12 = corner.selected_value
    if not 0 <= percent_e12 <= 100 * 10**12:
        raise ValueError("Rounded pad corner percentage is outside 0..100.")
    center = Coordinate2D(0, 0)
    if percent_e12 == 0:
        return GeomRectangle2D(center=center, width=width_nm, height=height_nm), False
    if percent_e12 == 100 * 10**12:
        return _full_radius_pad_geometry(land, width_nm, height_nm)
    radius = _round_ratio_ties_even(
        min(
            land.width_source_units.selected_value,
            land.height_source_units.selected_value,
        )
        * 127
        * percent_e12,
        10_000 * 10**12,
    )
    if radius <= 0:
        raise ValueError("Rounded pad radius collapses after nanometer conversion.")
    if 2 * radius >= min(width_nm, height_nm):
        return _full_radius_pad_geometry(land, width_nm, height_nm)
    return (
        GeomRoundedRectangle2D(
            center=center, width=width_nm, height=height_nm, radius=radius
        ),
        False,
    )


def _full_radius_pad_geometry(
    land: ResolvedPadLandInput,
    width_nm: int,
    height_nm: int,
) -> tuple[GeomArea2D, bool]:
    center = Coordinate2D(0, 0)
    if width_nm == height_nm:
        radius = _diameter_radius_nm(land.width_source_units.selected_value)
        return GeomDisk2D(center=center, radius=radius), False
    return (
        GeomCapsule2D(
            center=center,
            length=max(width_nm, height_nm),
            width=min(width_nm, height_nm),
        ),
        height_nm > width_nm,
    )


def _via_land_geometry(
    via: AltiumPcbVia,
    land: ResolvedViaLandInput,
) -> GeomDisk2D:
    return GeomDisk2D(
        center=Coordinate2D(
            pcb_internal_to_nm(via.x),
            pcb_internal_to_nm(via.y),
        ),
        radius=_diameter_radius_nm(land.diameter_source_units.selected_value),
    )


def _diameter_radius_nm(diameter_source_units: int) -> int:
    if diameter_source_units <= 0:
        raise ValueError("Land diameter must be positive.")
    radius = _round_ratio_ties_even(diameter_source_units * 127, 100)
    if radius <= 0:
        raise ValueError("Land radius collapses after nanometer conversion.")
    return radius


def _positive_dimension_nm(source_units: int) -> int:
    if source_units <= 0:
        raise ValueError("Land dimension must be positive.")
    value = pcb_internal_to_nm(source_units)
    if value <= 0:
        raise ValueError("Land dimension collapses after nanometer conversion.")
    return value


def _required_layer_ref(layer: PcbContextLayer) -> PcbLayerRef:
    return layer.ref


def _indexed_relationship(
    index: int | None,
    values: Sequence[object],
    *,
    relation: str,
    layer_ref: PcbLayerRef | None,
    source: object,
    unlinked_past_table: bool = False,
) -> tuple[object | None, PcbFabDiagnostic | None]:
    """The record ``index`` names, None for no link. With
    ``unlinked_past_table`` an integer past the table names nothing, as
    Altium's bounds-checked lookup finds nothing there and loads the record
    without that link (``_dangling_links`` warns of it); otherwise, and for a
    value that is no integer, the identity is corrupt."""

    if index in (None, 0xFFFF, 0xFFFFFFFF):
        return None, None
    if (
        unlinked_past_table
        and isinstance(index, int)
        and not isinstance(index, bool)
        and not 0 <= index < len(values)
    ):
        return None, None
    if (
        isinstance(index, bool)
        or not isinstance(index, int)
        or not 0 <= index < len(values)
    ):
        return None, _source_diagnostic(
            "corrupt_identity",
            layer_ref,
            source,
            f"Copper source references missing {relation} index {index!r}.",
        )
    return values[index], None


def _route_geometry(
    source: AltiumPcbTrack | AltiumPcbArc,
) -> GeomSweptPath2D | GeomAnnulus2D | GeomDisk2D:
    width = pcb_internal_to_nm(source.width)
    if width <= 0:
        raise DegenerateGeometryError(
            "Route width must remain positive after nanometer conversion."
        )
    if isinstance(source, AltiumPcbTrack):
        path = _track_path(source)
    elif source.radius == 0:
        path = _zero_radius_arc_path(source)
    elif _is_full_circle_arc(source):
        return _full_circle_route_geometry(source)
    else:
        center, _, start, end, sweep = _arc_ends(source)
        if _arc_ends_meet(center, start, end, sweep):
            # Altium's Gerber flashes such an arc as a dot of its width at its
            # start (its IPC-2581 writes the arc, start and end one point).
            radius = _round_ratio_ties_even(source.width * 127, 100)
            return GeomDisk2D(center=Coordinate2D(start.x, start.y), radius=radius)
        path = _arc_path(source)
    return GeomSweptPath2D(path=path, width=width, cap="round", join="round")


def _is_full_circle_arc(arc: AltiumPcbArc) -> bool:
    """A sweep of a whole turn, or none: Altium draws an arc whose end angle
    equals its start angle as a full circle. So is an arc of more than a half
    turn whose ends lie closer than 100 nm (the chord over its shortfall,
    ``_WHOLE_TURN_CHORD_NM``): Altium's Gerber, on its 0.0001 mm grid, draws
    it as the whole circle from one point back to it.
    """
    start = float(arc.start_angle)
    end = float(arc.end_angle)
    if not (math.isfinite(start) and math.isfinite(end)):
        return False
    # The signed distance of the sweep from a whole turn: negative for an arc
    # short of one (a sweep past a half turn), positive for one past none.
    shortfall = math.remainder(end - start, 360.0)
    if math.isclose(shortfall, 0.0, rel_tol=0.0, abs_tol=1e-12):
        return True
    if not -180.0 < shortfall < 0.0:
        return False
    chord_units = 2.0 * abs(arc.signed_radius) * math.sin(math.radians(-shortfall) / 2)
    return chord_units * _NM_PER_INTERNAL_UNIT < _WHOLE_TURN_CHORD_NM


# An arc of more than a half turn whose ends lie closer than this is a whole
# circle (``_is_full_circle_arc``); an internal unit is 2.54 nm.
_WHOLE_TURN_CHORD_NM = 100.0
_NM_PER_INTERNAL_UNIT = 2.54


def _full_circle_route_geometry(arc: AltiumPcbArc) -> GeomAnnulus2D | GeomDisk2D:
    # A closed stroked circle is an area annulus, not an open swept path.
    center = _geom_point(arc.center_x, arc.center_y)
    radius, _, _ = drawn_arc(arc)
    outer = _round_ratio_ties_even((2 * radius + arc.width) * 127, 100)
    inner = _round_ratio_ties_even((2 * radius - arc.width) * 127, 100)
    if inner <= 0:
        # As wide as its diameter or wider, the circle leaves no void:
        # Altium's IPC-2581 and Gerber draw a filled disk of the outer radius.
        return GeomDisk2D(center=Coordinate2D(center.x, center.y), radius=outer)
    return GeomAnnulus2D(
        center=Coordinate2D(center.x, center.y),
        inner_radius=inner,
        outer_radius=outer,
    )


def _track_path(track: AltiumPcbTrack) -> GeomPath2D:
    """A Track's centreline. One of no length is a stroke of no length, the
    disk of its width, which our outputs draw; Altium's IPC-2581 and Gerber
    leave it out (BugCrunch #1345), as the Gerber items do under the view
    option ``degenerate_strokes="omit"``."""

    start = _geom_point(track.start_x, track.start_y)
    end = _geom_point(track.end_x, track.end_y)
    return GeomPath2D(points=[start, end], segs=[GeomPathSegmentLine()])


def _zero_radius_arc_path(arc: AltiumPcbArc) -> GeomPath2D:
    """An Arc of no radius, full or not, is the disk of its width at its
    centre, stated as a stroke of no length there. Our outputs draw it;
    Altium's leave it out (BugCrunch #1345), as the Gerber items do under
    the view option ``degenerate_strokes="omit"``."""

    center = _geom_point(arc.center_x, arc.center_y)
    return GeomPath2D(points=[center, center], segs=[GeomPathSegmentLine()])


def _arc_path(arc: AltiumPcbArc) -> GeomPath2D:
    """An open arc about its saved centre, each end rounded on its own, as
    Altium writes every arc to IPC-2581 and Gerber. A circle through the
    rounded ends would move the centre by about the rounding over the sweep:
    up to 200 nm for an arc whose ends are under a micron apart."""

    center, _, start, end, sweep = _arc_ends(arc)
    if start == end:
        raise ValueError("Arc topology collapses after nanometer conversion.")
    return GeomPath2D(
        points=[start, end], segs=[_saved_center_arc_segment(center, start, end, sweep)]
    )


def _arc_angle_not_a_number(
    source: object, layer_ref: PcbLayerRef
) -> PcbFabDiagnostic | None:
    """The warning an Arc whose saved start or end angle is not a number
    carries, or None for any other source.

    Altium's reader passes the saved angles on unchecked and leaves a NaN as
    it is, so such an Arc has no ends to draw. It is left out with this
    warning on each layer it would draw on, so no writer receives it."""

    if not isinstance(source, AltiumPcbArc):
        return None
    if math.isfinite(float(source.start_angle)) and math.isfinite(
        float(source.end_angle)
    ):
        return None
    return PcbFabDiagnostic(
        code="invalid_route_geometry",
        severity="warning",
        message="The arc's saved start or end angle is not a number, so it has "
        "no ends to draw; it is left out.",
        layer_ref=layer_ref,
        source_object=source,
    )


def _arc_ends(
    arc: AltiumPcbArc,
) -> tuple[GeomPoint2D, int, GeomPoint2D, GeomPoint2D, float]:
    """Center, radius, rounded ends and counterclockwise sweep of an open
    arc, as it is drawn (``drawn_arc``: a negative radius turned half a
    turn)."""
    saved_radius, start_angle, end_angle = drawn_arc(arc)
    radius = pcb_internal_to_nm(saved_radius)
    if radius <= 0:
        raise ValueError("Arc radius must remain positive after nanometer conversion.")
    if not math.isfinite(start_angle) or not math.isfinite(end_angle):
        raise ValueError("Arc angles must be finite.")
    raw_sweep = end_angle - start_angle
    if abs(raw_sweep) > 360.0 + 1e-12:
        raise ValueError("Arc sweep exceeds 360 degrees.")
    sweep = raw_sweep % 360.0
    if math.isclose(sweep, 0.0, abs_tol=1e-12):
        raise ValueError("A full-circle arc has no open path.")
    center = _geom_point(arc.center_x, arc.center_y)
    start = _arc_point(center, radius, start_angle)
    end = _arc_point(center, radius, start_angle + sweep)
    if start == center or end == center:
        raise ValueError("Arc topology collapses after nanometer conversion.")
    return center, radius, start, end, sweep


def _arc_turn(center: GeomPoint2D, start: GeomPoint2D, end: GeomPoint2D) -> int:
    """The cross product of the rounded ends about the center: negative past
    a half turn counterclockwise."""
    return (start.x - center.x) * (end.y - center.y) - (start.y - center.y) * (
        end.x - center.x
    )


def _arc_ends_meet(
    center: GeomPoint2D, start: GeomPoint2D, end: GeomPoint2D, sweep: float
) -> bool:
    """True for an arc under a quarter turn whose rounded ends are one point,
    or have passed each other: a sweep the nanometre grid cannot hold."""
    if sweep >= 90.0:
        return False
    return start == end or _arc_turn(center, start, end) < 0


def _saved_center_arc_segment(
    center: GeomPoint2D, start: GeomPoint2D, end: GeomPoint2D, sweep: float
) -> GeomPathSegmentCircularArc:
    """The saved center, with each end rounded on its own.

    Altium writes every arc this way to IPC-2581 and Gerber, and every open
    Arc is drawn so (``_arc_path``), the short ones included: for an arc a
    micron or so long, a circle through its rounded ends pivots on its chord.
    The end radii may differ by a nanometre or two.
    """
    major_arc = _arc_turn(center, start, end) < 0
    if major_arc != (sweep > 180.0) and abs(sweep - 180.0) > 90.0:
        # The rounded ends passed each other: a sweep of nearly 0 or 360 degrees.
        raise ValueError("Arc topology collapses after nanometer conversion.")
    return GeomPathSegmentCircularArc(
        center=center, direction="ccw", major_arc=major_arc
    )


def _quantized_arc_segment(
    center: GeomPoint2D,
    start: GeomPoint2D,
    end: GeomPoint2D,
    radius: int,
    sweep: float,
    *,
    direction: Literal["cw", "ccw"] = "ccw",
    ingress_error_nm: float = _ARC_INGRESS_ERROR_NM,
    exact_circle_error: bool = False,
) -> GeomPathSegmentCircularArc | GeomPathSegmentCircularArcByRadius:
    segment = _retained_arc_segment(
        center,
        start,
        end,
        radius,
        sweep,
        direction=direction,
        ingress_error_nm=ingress_error_nm,
        exact_circle_error=exact_circle_error,
    )
    if segment is None:
        raise ValueError(
            "Quantized arc cannot retain its authored circle within "
            f"{ingress_error_nm:g} nm."
        )
    return segment


def _retained_arc_segment(
    center: GeomPoint2D,
    start: GeomPoint2D,
    end: GeomPoint2D,
    radius: int,
    sweep: float,
    *,
    direction: Literal["cw", "ccw"] = "ccw",
    ingress_error_nm: float = _ARC_INGRESS_ERROR_NM,
    exact_circle_error: bool = False,
) -> GeomPathSegmentCircularArc | GeomPathSegmentCircularArcByRadius | None:
    """An exact circle through the rounded ends that keeps the authored circle
    within the budget, or None."""
    start_radius_squared = (start.x - center.x) ** 2 + (start.y - center.y) ** 2
    end_radius_squared = (end.x - center.x) ** 2 + (end.y - center.y) ** 2
    start_x = start.x - center.x
    start_y = start.y - center.y
    end_x = end.x - center.x
    end_y = end.y - center.y
    cross = start_x * end_y - start_y * end_x
    implied_major = cross < 0 if direction == "ccw" else cross > 0
    if start_radius_squared == end_radius_squared and implied_major == (sweep > 180.0):
        return GeomPathSegmentCircularArc(
            center=center,
            direction=direction,
            major_arc=sweep > 180.0,
        )
    chord_squared = (end.x - start.x) ** 2 + (end.y - start.y) ** 2
    chord_floor = math.isqrt(chord_squared)
    chord_ceil = (
        chord_floor if chord_floor * chord_floor == chord_squared else chord_floor + 1
    )
    half_chord_radius = (chord_ceil + 1) // 2
    retained_radius = max(radius, half_chord_radius)
    ccw_start, ccw_end = (start, end) if direction == "ccw" else (end, start)
    circle_error = _ccw_radius_arc_circle_error(
        ccw_start,
        ccw_end,
        retained_radius,
        center,
        source_radius=radius,
        major_arc=sweep > 180.0,
        exact_height=exact_circle_error,
    )
    if circle_error > ingress_error_nm:
        return None
    return GeomPathSegmentCircularArcByRadius(
        radius=retained_radius,
        direction=direction,
        major_arc=sweep > 180.0,
    )


def _ccw_radius_arc_circle_candidates(
    start: GeomPoint2D, end: GeomPoint2D, radius: int, *, exact_height: bool = False
) -> tuple[tuple[float, float], ...]:
    dx = float(end.x - start.x)
    dy = float(end.y - start.y)
    chord = math.hypot(dx, dy)
    if chord <= 0.0 or chord > 2.0 * radius:
        return ()
    midpoint_x = (start.x + end.x) / 2.0
    midpoint_y = (start.y + end.y) / 2.0
    if exact_height:
        chord_squared = (end.x - start.x) ** 2 + (end.y - start.y) ** 2
        numerator = 4 * radius * radius - chord_squared
        if numerator < 0:
            return ()
        chord = math.sqrt(chord_squared)
        height = math.sqrt(numerator) / 2.0
    else:
        height = math.sqrt(max(0.0, radius * radius - (chord / 2.0) ** 2))
    offset_x = -dy * height / chord
    offset_y = dx * height / chord
    candidates = (
        (midpoint_x + offset_x, midpoint_y + offset_y),
        (midpoint_x - offset_x, midpoint_y - offset_y),
    )
    return candidates


def _ccw_radius_arc_circle_error(
    start: GeomPoint2D,
    end: GeomPoint2D,
    radius: int,
    source_center: GeomPoint2D,
    *,
    source_radius: int,
    major_arc: bool,
    exact_height: bool = False,
) -> float:
    candidates = _ccw_radius_arc_circle_candidates(
        start, end, radius, exact_height=exact_height
    )
    matching = [
        candidate
        for candidate in candidates
        if _ccw_arc_is_major(start, end, candidate) is major_arc
    ]
    if not matching:
        return math.inf
    center_error = min(
        math.hypot(candidate[0] - source_center.x, candidate[1] - source_center.y)
        for candidate in matching
    )
    return center_error + abs(radius - source_radius)


def _ccw_arc_is_major(
    start: GeomPoint2D,
    end: GeomPoint2D,
    center: tuple[float, float],
) -> bool:
    start_angle = math.atan2(start.y - center[1], start.x - center[0])
    end_angle = math.atan2(end.y - center[1], end.x - center[0])
    return (end_angle - start_angle) % math.tau > math.pi


def _geom_point(x_source_units: int, y_source_units: int) -> GeomPoint2D:
    return GeomPoint2D(
        pcb_internal_to_nm(x_source_units),
        pcb_internal_to_nm(y_source_units),
    )


def _arc_point(
    center: GeomPoint2D,
    radius: int,
    angle_degrees: float,
) -> GeomPoint2D:
    angle = math.radians(angle_degrees % 360.0)
    return GeomPoint2D(
        center.x + round(radius * math.cos(angle)),
        center.y + round(radius * math.sin(angle)),
    )


def _source_diagnostic(
    code: str,
    layer_ref: PcbLayerRef | None,
    source: object,
    message: str,
) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code=code,
        severity="error",
        message=message,
        layer_ref=layer_ref,
        source_object=source,
    )


class _ClosedOpeningError(ValueError):
    """An expansion closes this mask or paste opening. Altium opens nothing
    there, as for a tented via."""


def _failure_diagnostic(
    code: str,
    layer_ref: PcbLayerRef | None,
    source: object,
    exc: Exception,
) -> PcbFabDiagnostic:
    """The diagnostic for a source that is not drawn: an info that geometry
    with no area was skipped, as Altium draws nothing for it, or an error
    under `code`."""

    if isinstance(exc, DegenerateGeometryError):
        return PcbFabDiagnostic(
            code="degenerate_geometry_skipped",
            severity="info",
            message=str(exc),
            layer_ref=layer_ref,
            source_object=source,
        )
    return _source_diagnostic(code, layer_ref, source, str(exc))


def _opening_failure_diagnostics(
    code: str,
    layer_ref: PcbLayerRef | None,
    source: object,
    exc: Exception,
) -> tuple[PcbFabDiagnostic, ...]:
    """`_failure_diagnostic` for a mask or paste opening. A closed opening
    opens nothing: a pad's or via's is an info ``opening_closed``, as is a
    pad's or via's opening of a land with no area (the land, expanded or
    contracted, is not positive); a primitive's closed opening needs no
    diagnostic."""

    land = isinstance(source, (AltiumPcbPad, AltiumPcbVia))
    if isinstance(exc, _ClosedOpeningError) or (
        land and isinstance(exc, DegenerateGeometryError)
    ):
        if land:
            return (
                _info_diagnostic(
                    "opening_closed",
                    "The expanded or contracted land is not positive, so Altium "
                    "opens no mask or paste.",
                    layer_ref,
                    source,
                ),
            )
        return ()
    return (_failure_diagnostic(code, layer_ref, source, exc),)


def _info_diagnostic(
    code: str, message: str, layer_ref: PcbLayerRef | None, source: object
) -> PcbFabDiagnostic:
    """An info diagnostic of one source on one layer."""

    return PcbFabDiagnostic(
        code=code,
        severity="info",
        message=message,
        layer_ref=layer_ref,
        source_object=source,
    )


# The collections whose sources' layer scope depends on the collection, not
# on the source alone (``_candidate_layer_scope``).
_SCOPE_COLLECTIONS = frozenset({"vias", "polygons", "pads"})


def _candidate_layer_scope(
    collection_name: str,
    source: object,
    scopes: _LayerScopes | None = None,
) -> tuple[PcbLayerRef | None, Literal["all", "exact", "unresolved"]]:
    """The layer a source is on and how (exactly, on every layer, or
    unresolved); ``scopes``, a view's, keeps each source's for the view."""

    if scopes is not None:
        key = (
            collection_name if collection_name in _SCOPE_COLLECTIONS else "",
            id(source),
        )
        found = scopes.get(key)
        if found is None:
            found = scopes[key] = _candidate_layer_scope(collection_name, source)
        return found
    if collection_name == "vias":
        return None, "all"
    if collection_name == "polygons" and isinstance(source, AltiumPcbPolygon):
        return _polygon_candidate_layer(source)
    layer_state = getattr(source, "layer_state", None)
    if not callable(layer_state):
        return None, "unresolved"
    try:
        ref = getattr(layer_state(), "ref", None)
    except (AttributeError, TypeError, ValueError):
        return None, "unresolved"
    # The reader keeps a layer it cannot name as an unknown-family ref; the
    # manufacturing view still treats it as unresolved.
    if not isinstance(ref, PcbLayerRef) or ref.family is PcbLayerFamily.UNKNOWN:
        return None, "unresolved"
    if collection_name == "pads" and ref.legacy_layer is PcbLayer.MULTI_LAYER:
        return None, "all"
    return ref, "exact"


def _layer_scoped_ids(
    candidate: _CopperSourceCandidate,
    items: tuple[DrawnItem, ...],
    selector: LayerSelection,
) -> tuple[DrawnItem, ...]:
    """A Multi-Layer source makes the same items on every signal layer; their
    ids carry the layer token, as pad lands' do, so a board's ids stay unique
    across layers."""

    if not items or not _is_multi_layer_source(candidate):
        return items
    suffix = selector.layer_ref.token.lower()
    return tuple(replace(item, id=f"{item.id}.{suffix}") for item in items)


def _is_multi_layer_source(candidate: _CopperSourceCandidate) -> bool:
    if candidate.collection_name in {"pads", "vias"}:
        return False
    return candidate.layer_ref == _MULTI_LAYER_REF


def _takes_multi_layer_sources(layer_ref: PcbLayerRef) -> bool:
    """Whether a Multi-Layer track, arc, fill, text, region or polygon lies on
    this layer. Altium puts it on every signal layer and never on a plane
    (the Layer Identity notes); pads and vias
    on Multi-Layer follow their own padstack instead."""

    return layer_ref.family is PcbLayerFamily.SIGNAL


# The layers whose artwork every drill pair's guide or drawing film draws.
_DRILL_ARTWORK_LAYERS = frozenset({PcbLayer.DRILL_GUIDE, PcbLayer.DRILL_DRAWING})


def _drill_film_region(candidate: _CopperSourceCandidate) -> bool:
    """Whether a Multi-Layer source lies on the drill guide and drill drawing
    layers: a free copper Region does, drawn with its holes as on the signal
    layers, on every drill pair's guide and drawing; its track, arc, fill
    and text, and a polygon cutout Region, do not. A
    Multi-Layer pour's regions are left off: no capture shows one with holes
    on the board."""

    source = candidate.source
    if not isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        return False
    kind = source.region_kind if isinstance(source, AltiumPcbRegion) else source.kind
    return (
        kind == PcbRegionKind.COPPER
        and not source.is_board_cutout
        and not source.is_keepout
        and not source.is_polygon_outline
        and source.polygon_index == _UNCLASSIFIED_POLYGON_INDEX
    )


def _polygon_candidate_layer(
    polygon: AltiumPcbPolygon,
) -> tuple[PcbLayerRef | None, Literal["all", "exact", "unresolved"]]:
    try:
        return PcbLayerRef.parse(polygon.layer), "exact"
    except ValueError:
        pass
    # Coverlay outline polygons replay the native split-authority storage
    # shape board-region rows use: the LAYER text carries no layer meaning
    # while the authoritative identity is the LAYER_V7 reserved system
    # mechanical token. Anything outside that exact shape stays unresolved.
    token = str(polygon.to_record().get("LAYER_V7", "")).strip()
    if not token:
        return None, "unresolved"
    try:
        ref = PcbLayerRef.parse(token)
    except ValueError:
        return None, "unresolved"
    if (
        ref.family is not PcbLayerFamily.MECHANICAL
        or ref.number is None
        or not (
            _RESERVED_SYSTEM_MECHANICAL_MIN
            <= ref.number
            <= _RESERVED_SYSTEM_MECHANICAL_MAX
        )
        or ref.v7_saved_layer_id is None
    ):
        return None, "unresolved"
    return ref, "exact"


def _direct_paste_openings(
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]],
    *,
    candidates: tuple[_DirectApertureCandidate, ...] | None = None,
    invalid_custom_pad_owners: frozenset[int | None] | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[PasteOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    inputs, diagnostics = _direct_aperture_source_inputs(
        pcbdoc,
        selector,
        kind="paste",
        custom_attachments=custom_attachments,
        candidates=candidates,
        invalid_custom_pad_owners=invalid_custom_pad_owners,
        footprint_sources=footprint_sources,
    )
    layer_ref = selector.layer_ref
    items = tuple(
        PasteOpening(
            id=(
                f"paste_opening.{item.source_kind}"
                f".{item.ordinal}.{layer_ref.token.lower()}"
            ),
            ordinal=item.ordinal,
            layer_ref=layer_ref,
            geometry=item.geometry,
            source_object=item.source,
            net=item.net,
            component=item.component,
            source_to_board=item.source_to_board,
        )
        for item in inputs
    )
    return items, diagnostics


def _paste_pad_openings(
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    selector: LayerSelection,
    decisions: dict[int, _PasteDecision],
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]],
    saved_custom_region_ids: frozenset[int],
    *,
    mask_shapes: _MaskShapeLayer | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[PasteOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    side = "top" if selector.layer_ref.legacy_layer is PcbLayer.TOP_PASTE else "bottom"
    copper_ref = PcbLayerRef.top() if side == "top" else PcbLayerRef.bottom()
    copper_layer, diagnostic = _select_copper_layer(
        stack, replace(selector, layer_ref=copper_ref)
    )
    if copper_layer is None:
        assert diagnostic is not None
        return (), (
            PcbFabDiagnostic(
                code=diagnostic.code,
                severity="error",
                message=diagnostic.message,
                layer_ref=selector.layer_ref,
            ),
        )
    items: list[PasteOpening] = []
    diagnostics: list[PcbFabDiagnostic] = []
    for ordinal, pad in enumerate(pcbdoc.pads):
        try:
            face_layer = _pad_face_copper(
                pcbdoc, stack, pad, copper_layer, side, selector.layer_ref
            )
            if face_layer is None or _is_plane_layer(face_layer):
                # No paste over a plane face, where a pad has no land.
                continue
            item, warnings = _paste_pad_source_opening(
                pad,
                ordinal,
                face_layer,
                stack,
                pcbdoc,
                selector,
                side,
                decisions,
                custom_attachments,
                saved_custom_region_ids,
                mask_shapes=mask_shapes,
                footprint_sources=footprint_sources,
            )
            diagnostics.extend(warnings)
            if isinstance(item, tuple):
                items.extend(item)
            elif item is not None:
                items.append(item)
        except (PcbResolvedInputError, ValueError) as exc:
            code = (
                exc.code
                if isinstance(exc, PcbResolvedInputError)
                else "invalid_paste_geometry"
            )
            diagnostics.extend(
                _opening_failure_diagnostics(code, selector.layer_ref, pad, exc)
            )
    return tuple(items), tuple(diagnostics)


def _paste_pad_source_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    copper_layer: PcbContextLayer,
    stack: PcbLayerContext,
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    side: Literal["top", "bottom"],
    decisions: dict[int, _PasteDecision],
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]],
    saved_custom_region_ids: frozenset[int],
    *,
    mask_shapes: _MaskShapeLayer | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[
    PasteOpening | tuple[PasteOpening, ...] | None,
    tuple[PcbFabDiagnostic, ...],
]:
    """One pad's paste opening: its own land on the paste layer, or its land
    beside it, expanded, unless its CustomMaskShapes slot there decides
    otherwise (``_mask_shape_outcome``); a custom pad's pieces where a
    contraction cuts its body apart."""

    if _candidate_layer_scope("pads", pad) == (selector.layer_ref, "exact"):
        opening = _direct_pad_paste_opening(
            pad,
            ordinal,
            pcbdoc,
            stack,
            selector.layer_ref,
            footprint_sources=footprint_sources,
        )
        return opening, ()
    land = _selected_pad_land(
        pad, copper_layer, stack, footprint_sources=footprint_sources
    )
    if _land_shape_draws_nothing(pad, land):
        return None, ()
    # A slot applies where the pad has a land on this side, as its opening does.
    shape_outcome = (
        _mask_shape_outcome(pad, ordinal, land, mask_shapes, pcbdoc, selector.layer_ref)
        if mask_shapes is not None and footprint_sources is None and land is not None
        else None
    )
    if shape_outcome is not None and shape_outcome.effect != "own":
        return (
            _mask_slot_paste_opening(
                pad, ordinal, pcbdoc, selector.layer_ref, shape_outcome.land
            ),
            (shape_outcome.diagnostic,),
        )
    # An "own" slot's warning goes with the pad's own opening, and with
    # nothing where the pad opens no paste (a multi-layer pad, paste off, a
    # saved paste row that closes it).
    shape_warnings = () if shape_outcome is None else (shape_outcome.diagnostic,)
    if not _paste_pad_has_material(land, pad, selector.layer_ref):
        return None, ()
    if _paste_row_closes(pad, side):
        return None, (
            PcbFabDiagnostic(
                code="paste_row_closes_paste",
                severity="info",
                message="The pad's saved paste row has a shape and a size, so "
                "Altium opens no paste on its side.",
                layer_ref=selector.layer_ref,
                source_object=pad,
            ),
        )
    item, warnings = _one_paste_pad_opening(
        pad,
        ordinal,
        land,
        copper_layer,
        pcbdoc,
        selector,
        side,
        decisions,
        custom_attachments,
        saved_custom_region_ids,
        footprint_sources=footprint_sources,
    )
    return item, ((*shape_warnings, *warnings) if item is not None else warnings)


def _mask_slot_paste_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    slot_land: ResolvedPadLandInput | None,
) -> PasteOpening | None:
    """The paste opening of a pad's slot drawn at its own shape, or none."""

    if slot_land is None:
        return None
    geometry, source_to_board = _pad_land_geometry(slot_land)
    net, component, relationship_error = _source_relationships(pad, pcbdoc, layer_ref)
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    return PasteOpening(
        id=f"paste_opening.pad.{ordinal}.{layer_ref.token.lower()}",
        ordinal=ordinal,
        layer_ref=layer_ref,
        geometry=geometry,
        source_object=pad,
        net=net,
        component=component,
        source_to_board=source_to_board,
    )


def _direct_pad_paste_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    layer_ref: PcbLayerRef,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> PasteOpening:
    geometry, source_to_board = _direct_pad_geometry(pad, ordinal, stack, layer_ref)
    component = _direct_pad_component(pad, pcbdoc, layer_ref, footprint_sources)
    return PasteOpening(
        id=f"paste_opening.direct_pad.{ordinal}.{layer_ref.token.lower()}",
        ordinal=ordinal,
        layer_ref=layer_ref,
        geometry=geometry,
        source_object=pad,
        component=component,
        source_to_board=source_to_board,
    )


def _direct_pad_component(
    pad: AltiumPcbPad,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    footprint_sources: frozenset[int] | None,
) -> object | None:
    """The component of a pad on a paste or mask layer.

    The opening carries no net: Altium's IPC-2581 export gives such a pad
    none, though a copper pad's mask and paste carry its net.
    """

    _net, component, diagnostic = _source_relationships(
        pad, pcbdoc, layer_ref, footprint_sources=footprint_sources
    )
    if diagnostic is not None:
        raise PcbResolvedInputError(diagnostic.code, diagnostic.message)
    return component


def _direct_pad_geometry(
    pad: AltiumPcbPad, ordinal: int, stack: PcbLayerContext, layer_ref: PcbLayerRef
) -> tuple[GeomArea2D, GeomAffine2D]:
    """A pad placed on a paste or solder-mask layer draws its own land there.

    Altium draws it at the pad's own size and shape, turned with the pad, and
    applies neither a rule nor a manual expansion to it.
    """

    layer_id = stack.resolve(layer_ref).found
    layer = (
        stack.layer(layer_id)
        if layer_id is not None and stack.layer(layer_id).key
        else None
    )
    land = resolve_direct_pad_land(pad, layer, stack) if layer is not None else None
    if land is None:
        raise PcbResolvedInputError(
            "unresolved_layer", f"pad.{ordinal} has no stack row for its own layer"
        )
    if _land_has_zero_dimension(land):
        raise _ClosedOpeningError(f"pad.{ordinal} has no size on its own layer")
    return _pad_land_geometry(land)


def _paste_pad_has_material(
    land: ResolvedPadLandInput | None, pad: AltiumPcbPad, layer_ref: PcbLayerRef
) -> bool:
    return land is not None or _has_custom_pad_shape_on_paste_layer(pad, layer_ref)


def _has_custom_pad_shape_on_paste_layer(
    pad: AltiumPcbPad, layer_ref: PcbLayerRef
) -> bool:
    shape = pad.custom_shape
    layer_id = layer_ref.legacy_layer
    return (
        isinstance(shape, AltiumPcbCustomPadShape)
        and layer_id is not None
        and shape.get_layer_shape(layer_id.value) is not None
    )


def _paste_pad_custom_shape_conflict(pad: AltiumPcbPad, layer_ref: PcbLayerRef) -> bool:
    shape = pad.custom_shape
    if shape is None:
        return False
    if not isinstance(shape, AltiumPcbCustomPadShape):
        return True
    side = layer_ref.legacy_layer
    if pad.layer == PcbLayer.TOP.value and side is PcbLayer.TOP_PASTE:
        return shape.get_layer_shape(PcbLayer.BOTTOM_PASTE.value) is not None
    if pad.layer == PcbLayer.BOTTOM.value and side is PcbLayer.BOTTOM_PASTE:
        return shape.get_layer_shape(PcbLayer.TOP_PASTE.value) is not None
    return False


def _one_paste_pad_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    land: ResolvedPadLandInput | None,
    copper_layer: PcbContextLayer,
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    side: Literal["top", "bottom"],
    decisions: dict[int, _PasteDecision],
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]],
    saved_custom_region_ids: frozenset[int],
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[
    PasteOpening | tuple[PasteOpening, ...] | None,
    tuple[PcbFabDiagnostic, ...],
]:
    affected_ref = f"pad.{ordinal}.{selector.layer_ref.token.lower()}"
    resolved, winner, resolution_diagnostics = _cached_paste_decision(
        pad,
        pcbdoc,
        ordinal,
        decisions,
        footprint_sources=footprint_sources,
    )
    selected_side = resolved.top if side == "top" else resolved.bottom
    warnings = tuple(
        PcbFabDiagnostic(
            code=item.code,
            severity=item.severity,
            message=item.message,
            layer_ref=selector.layer_ref,
            source_object=pad,
        )
        for item in resolution_diagnostics
    )
    # A board custom pad's paste opens from its one shape with the pad's expansion;
    # Altium reads no separate paste body. A library footprint keeps its saved paste
    # body.
    if footprint_sources is not None:
        custom_opening = _custom_paste_opening_if_attached(
            pad,
            ordinal,
            pcbdoc,
            selector.layer_ref,
            winner,
            selected_side.enabled.selected_value,
            custom_attachments,
            saved_custom_region_ids,
            footprint_sources=footprint_sources,
        )
        if custom_opening is not None:
            return custom_opening, warnings
        if _paste_pad_custom_shape_conflict(pad, selector.layer_ref):
            raise PcbResolvedInputError(
                "paste_custom_attachment_pending",
                f"{affected_ref} has an unresolved custom paste attachment",
            )
    if not selected_side.enabled.selected_value:
        return None, warnings
    if land is None:
        return None, warnings
    if (
        footprint_sources is None
        and resolved.mode.selected_value == "manual"
        and int(pad.pastemask_expansion_manual) <= _NO_PASTE_EXPANSION_SOURCE_UNITS
    ):
        # Altium saves no paste as a -99999 mil expansion (the Pads6 record notes).
        return None, (
            *warnings,
            _info_diagnostic(
                "paste_disabled",
                "A -99999 mil paste expansion opens no paste.",
                selector.layer_ref,
                pad,
            ),
        )
    if (
        footprint_sources is None
        and resolved.mode.selected_value == "rule"
        and winner is None
    ):
        warnings += (
            PcbFabDiagnostic(
                code="paste_rule_missing",
                severity="warning",
                message="No PasteMaskExpansion rule applies; opened with no expansion.",
                layer_ref=selector.layer_ref,
                source_object=pad,
            ),
        )
    try:
        opening = _paste_pad_land_opening(
            pad,
            ordinal,
            (land, copper_layer),
            pcbdoc,
            selector.layer_ref,
            (winner, selected_side),
            saved_custom_region_ids,
            affected_ref,
            footprint_sources=footprint_sources,
        )
    except (_ClosedOpeningError, DegenerateGeometryError) as exc:
        # The rule's notes hold whether or not the opening closes.
        return None, (
            *warnings,
            *_opening_failure_diagnostics(
                "invalid_paste_geometry", selector.layer_ref, pad, exc
            ),
        )
    return opening, warnings


def _paste_pad_land_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    on: tuple[ResolvedPadLandInput, PcbContextLayer],
    pcbdoc: AltiumPcbDoc,
    paste_layer_ref: PcbLayerRef,
    rule: tuple[AltiumPasteMaskExpansionRule | None, ResolvedPasteMaskSideInput],
    saved_custom_region_ids: frozenset[int],
    affected_ref: str,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> PasteOpening | tuple[PasteOpening, ...] | None:
    """A pad's paste opening from its land on ``on``'s copper layer, a custom
    pad's from its body; raises ``_ClosedOpeningError`` where the contraction
    closes it."""

    land, copper_layer = on
    winner, selected_side = rule
    if pad.custom_shape is not None:
        return _custom_copper_paste_pad_opening(
            pad,
            ordinal,
            pcbdoc,
            copper_layer,
            paste_layer_ref,
            land,
            winner,
            selected_side,
            saved_custom_region_ids,
            affected_ref,
            footprint_sources=footprint_sources,
        )
    return _ordinary_paste_pad_opening(
        pad,
        ordinal,
        land,
        pcbdoc,
        paste_layer_ref,
        winner,
        selected_side,
        affected_ref,
        footprint_sources=footprint_sources,
    )


def _custom_copper_paste_pad_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    copper_layer: PcbContextLayer,
    paste_layer_ref: PcbLayerRef,
    land: ResolvedPadLandInput,
    winner: AltiumPasteMaskExpansionRule | None,
    selected_side: ResolvedPasteMaskSideInput,
    saved_custom_region_ids: frozenset[int],
    affected_ref: str,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> PasteOpening | tuple[PasteOpening, ...]:
    if pad.pad_mode != 0:
        raise PcbResolvedInputError(
            "paste_pad_geometry_pending",
            f"{affected_ref} has unproved custom copper paste expansion",
        )
    layer_shape, body = _custom_pad_layer_body(
        pad,
        copper_layer.ref.legacy_layer_id,
        affected_ref,
        "paste_pad_geometry_pending",
        footprint_sources=footprint_sources,
    )
    net, component, relationship_error = _custom_pad_relationships(
        pad,
        layer_shape,
        pcbdoc,
        paste_layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None and relationship_error.severity == "error":
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    try:
        geometry = _custom_pad_region_geometry(body)
        expansion = _resolved_paste_expansion(
            selected_side, _custom_percent_land(geometry), affected_ref
        )
        pieces = _resolved_custom_paste_offset(
            geometry, expansion.selected_value, affected_ref
        )
    except _ClosedOpeningError:
        raise
    except ValueError as exc:
        raise PcbResolvedInputError(
            "paste_pad_geometry_pending", f"{affected_ref}: {exc}"
        ) from exc
    item_id = f"paste_opening.pad.{ordinal}.{paste_layer_ref.token.lower()}"
    items = tuple(
        PasteOpening(
            id=item_id if index == 0 else f"{item_id}.part.{index}",
            ordinal=ordinal,
            layer_ref=paste_layer_ref,
            geometry=piece,
            source_object=pad,
            net=net,
            component=component,
            winning_rule=winner,
            source_to_board=GeomAffine2D.identity(),
        )
        for index, piece in enumerate(pieces)
    )
    return items[0] if len(items) == 1 else items


def _resolved_custom_paste_offset(
    copper: GeomPlanarRegion, expansion_source_units: int, affected_ref: str
) -> tuple[GeomPlanarRegion, ...]:
    """A custom pad's paste opening: its body grown or shrunk by the
    expansion; a contraction that cuts the body apart opens every piece, as
    Altium's Gerber does."""

    expansion_nm = pcb_internal_to_nm(expansion_source_units)
    try:
        if expansion_nm != 0:
            return offset_region_chorded(copper, expansion_nm)
    except PlanarInsetEmptyError as exc:
        # The contraction shrinks the body away, so Altium opens no paste.
        raise _ClosedOpeningError(f"{affected_ref}: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"{affected_ref}: {exc}") from exc
    return (copper,)


def _ordinary_paste_pad_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    winner: AltiumPasteMaskExpansionRule | None,
    selected_side: ResolvedPasteMaskSideInput,
    affected_ref: str,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> PasteOpening | tuple[PasteOpening, ...] | None:
    # In every pad-stack mode the land is the pad's own side's, which Altium
    # expands as for a simple pad.
    expansion = _resolved_paste_expansion(
        selected_side, _land_percent_land(land), affected_ref
    )
    if _suppressed_tiny_manual_paste(
        pad, land, expansion.selected_value, expansion.selected_from
    ):
        # Altium opens no paste where the contraction leaves the land no
        # width or height, or one internal unit of it: an info
        # ``opening_closed``, as the Rust view notes it.
        raise _ClosedOpeningError(f"{affected_ref} paste opening is not positive")
    if _raw_thermal_land(land):
        return _raw_thermal_paste_openings(
            pad,
            ordinal,
            land,
            pcbdoc,
            layer_ref,
            winner,
            expansion.selected_value,
            affected_ref,
            footprint_sources=footprint_sources,
        )
    geometry, source_to_board = _pad_land_geometry(land)
    if not isinstance(
        geometry,
        (
            GeomDisk2D,
            GeomRectangle2D,
            GeomCapsule2D,
            GeomRoundedRectangle2D,
            GeomChamferedRectangle2D,
        ),
    ):
        raise PcbResolvedInputError(
            "paste_pad_geometry_pending",
            f"{affected_ref} has an unproved paste aperture shape",
        )
    opening = _expanded_pad_mask_geometry(
        geometry, land, expansion.selected_value, affected_ref
    )
    assert isinstance(
        opening,
        (
            GeomDisk2D,
            GeomRectangle2D,
            GeomCapsule2D,
            GeomRoundedRectangle2D,
            GeomChamferedRectangle2D,
        ),
    )
    net, component, relationship_error = _source_relationships(
        pad,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    return PasteOpening(
        id=f"paste_opening.pad.{ordinal}.{layer_ref.token.lower()}",
        ordinal=ordinal,
        layer_ref=layer_ref,
        geometry=opening,
        source_object=pad,
        net=net,
        component=component,
        winning_rule=winner,
        source_to_board=source_to_board,
    )


def _raw_thermal_opening(
    pad: AltiumPcbPad,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    expansion_source_units: int,
    affected_ref: str,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[GeomPlanarRegion, ...], object | None, object | None]:
    """A raw Circle or Arc land's mask or paste opening: its thermal flash
    with both diameters grown by the expansion (``_raw_thermal_regions``),
    and the pad's net and component."""

    net, component, relationship_error = _source_relationships(
        pad, pcbdoc, layer_ref, footprint_sources=footprint_sources
    )
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    rules = _raw_thermal_rules(pad, pcbdoc, layer_ref, (net, component), [])
    regions = _raw_thermal_regions(
        land, rules, pcb_internal_to_nm(expansion_source_units)
    )
    if regions is None:
        raise _ClosedOpeningError(f"{affected_ref} thermal opening leaves nothing")
    return regions, net, component


def _raw_thermal_paste_openings(
    pad: AltiumPcbPad,
    ordinal: int,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    winner: AltiumPasteMaskExpansionRule | None,
    expansion_source_units: int,
    affected_ref: str,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[PasteOpening, ...]:
    """A raw Circle or Arc land's paste openings, one per piece."""

    regions, net, component = _raw_thermal_opening(
        pad,
        land,
        pcbdoc,
        layer_ref,
        expansion_source_units,
        affected_ref,
        footprint_sources=footprint_sources,
    )
    item_id = f"paste_opening.pad.{ordinal}.{layer_ref.token.lower()}"
    return tuple(
        PasteOpening(
            id=item_id if index == 0 else f"{item_id}.part.{index}",
            ordinal=ordinal,
            layer_ref=layer_ref,
            geometry=region,
            source_object=pad,
            net=net,
            component=component,
            winning_rule=winner,
            source_to_board=GeomAffine2D.identity(),
        )
        for index, region in enumerate(regions)
    )


def _custom_paste_opening_if_attached(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    winner: AltiumPasteMaskExpansionRule | None,
    enabled: bool,
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]],
    saved_custom_region_ids: frozenset[int],
    *,
    footprint_sources: frozenset[int] | None = None,
) -> PasteOpening | None:
    if not _has_custom_pad_shape_on_paste_layer(pad, layer_ref):
        return None
    if not enabled:
        raise PcbResolvedInputError(
            "paste_custom_authority_conflict",
            f"pad.{ordinal}.{layer_ref.token.lower()} has a saved aperture but paste is disabled",
        )
    return _custom_paste_pad_opening(
        pad,
        ordinal,
        pcbdoc,
        layer_ref,
        winner,
        footprint_sources=footprint_sources,
    )


def _custom_paste_pad_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    winner: AltiumPasteMaskExpansionRule | None,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> PasteOpening:
    """A custom pad's saved paste shape on this layer is its opening
    (Altium's custom pad region shape on that layer)."""

    layer_id = layer_ref.legacy_layer
    assert layer_id is not None
    layer_shape, body = _custom_pad_layer_body(
        pad,
        layer_id.value,
        f"pad.{ordinal}",
        "paste_pad_geometry_pending",
        own_layer=True,
    )
    net, component, relationship_error = _custom_pad_relationships(
        pad,
        layer_shape,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None and relationship_error.severity == "error":
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    try:
        geometry = _custom_pad_region_geometry(body)
    except ValueError as exc:
        raise PcbResolvedInputError("paste_pad_geometry_pending", str(exc)) from exc
    return PasteOpening(
        id=f"paste_opening.pad.{ordinal}.{layer_ref.token.lower()}",
        ordinal=ordinal,
        layer_ref=layer_ref,
        geometry=geometry,
        source_object=pad,
        net=net,
        component=component,
        winning_rule=winner,
    )


def _custom_pad_layer_body(
    pad: AltiumPcbPad,
    layer_id: int | None,
    affected_ref: str,
    error_code: str,
    *,
    footprint_sources: frozenset[int] | None = None,
    own_layer: bool = False,
) -> tuple[AltiumPcbCustomPadLayerShape, AltiumPcbShapeBasedRegion]:
    """The custom pad's saved analytic body on one layer: on a copper layer
    of a board pad its one shape (``_custom_pad_body_on``), with
    ``own_layer`` the body saved on that layer."""

    shape = pad.custom_shape
    if not isinstance(shape, AltiumPcbCustomPadShape):
        raise PcbResolvedInputError(
            error_code,
            f"{affected_ref} custom pad attachment has no supported shape model",
        )
    layer_shape = (
        shape.get_layer_shape(layer_id)
        if own_layer
        else _custom_pad_body_on(shape, layer_id, footprint_sources)
    )
    if layer_shape is None or not isinstance(
        layer_shape.shape_region, AltiumPcbShapeBasedRegion
    ):
        raise PcbResolvedInputError(
            error_code, f"{affected_ref} custom pad has no saved body on this layer"
        )
    return layer_shape, layer_shape.shape_region


@dataclass(frozen=True)
class _PercentLand:
    """A land as Altium's percentage-to-expansion routine reads it: its
    shape code, its size (source units) and a rounded rectangle's corner
    percentage (e12)."""

    shape: int
    size: tuple[int, int]
    corner_percent_e12: int | None = None


def _land_percent_land(land: ResolvedPadLandInput) -> _PercentLand:
    """A pad land's shape as the routine reads it: the land's shape code,
    eRoundedRectangular (9) for a code 4 with a corner, and the raw Circle
    shape (4) for one without."""

    code = land.shape_code.selected_value
    corner = land.corner_radius_percent_e12
    shape = _ROUNDED_RECTANGULAR if code == 4 and corner is not None else code
    return _PercentLand(
        shape=shape,
        size=(
            land.width_source_units.selected_value,
            land.height_source_units.selected_value,
        ),
        corner_percent_e12=None if corner is None else corner.selected_value,
    )


def _custom_percent_land(body: GeomPlanarRegion) -> _PercentLand:
    """A custom pad's body as Altium's routine reads it: a round land whose
    diameter, rounded to a whole unit, gives the body's area."""

    area_nm2 = Polygon(_flatten_ring(body.outer, CHORD_NM)).area
    area = area_nm2 / (_NM_PER_SOURCE_UNIT * _NM_PER_SOURCE_UNIT)
    diameter = round(math.sqrt(abs(area) / math.pi) * 2.0)
    return _PercentLand(shape=_ROUNDED, size=(diameter, diameter))


def _resolved_paste_expansion(
    selected_side: ResolvedPasteMaskSideInput,
    land: _PercentLand,
    affected_ref: str,
) -> ResolvedWinningValue[int]:
    """A pad's paste expansion: a percent rule's distance for its land
    (``_percent_paste_distance``), the absolute expansion otherwise; raises
    ``_ClosedOpeningError`` where the percentage leaves no opening."""

    percent = selected_side.percent_e12
    if selected_side.measure.selected_value != "percent" or percent is None:
        return selected_side.absolute_expansion_source_units
    distance = _percent_paste_distance(land, percent.selected_value)
    if distance is None:
        raise _ClosedOpeningError(f"{affected_ref} percent paste leaves no opening")
    return ResolvedWinningValue(
        selected_value=distance,
        selected_from="rule",
        rule_value=distance,
        rule_ref=percent.rule_ref,
    )


# The pad shape codes Altium's percentage-to-expansion routine states.
_ROUNDED = 1
_RECTANGULAR = 2
_OCTAGONAL = 3
_ROUNDED_RECTANGULAR = 9
_NM_PER_SOURCE_UNIT = 2.54
# Altium's area shares of a round land: pi/4, and (4 - pi)/2 and
# (4 - pi)/4 of its short side, as the binary64 constants it uses.
_ROUND_AREA_GROWTH = 0.7853981633974483
_ROUND_SPAN_SHARE = 0.4292036732051034
_ROUND_CORNER_SHARE = 0.2146018366025517
# The resolution by which Altium takes a scale as zero.
_PERCENT_SCALE_RESOLUTION = 1e-12


def _percent_paste_distance(land: _PercentLand, percent_e12: int) -> int | None:
    """The one distance, source units, by which Altium moves every side of
    a land for a percent paste rule: the opening's area is the land's scaled
    by ``k = 1 + percent/100``. Altium 26.10.1.6 solves the area's
    quadratic ``a*x^2 + b*x + c = 0`` for the growth ``x`` of each side
    length, its larger root, and rounds ``x / 2`` to a whole unit, ties to
    even; this follows its binary64 steps, as the Rust view does. A land of
    no size and a shape it states no area for get no growth; ``None`` at
    -100% or less, where Altium closes the opening."""

    short, long = (float(side) for side in sorted(land.size))
    if short <= 0.0:
        return 0
    scale = percent_e12 / 10**12 / 100.0 + 1.0
    if scale <= _PERCENT_SCALE_RESOLUTION:
        return None
    coefficients = _percent_paste_coefficients(land, short, long, 1.0 - scale)
    if coefficients is None:
        return 0
    a, b, c = coefficients
    discriminant = b * b - a * 4.0 * c
    if discriminant < 0.0:
        # Altium opens no growth where the area has no root.
        return 0
    growth = (0.0 - b + math.sqrt(discriminant)) / (a * 2.0)
    return round(growth / 2.0)


def _percent_paste_coefficients(
    land: _PercentLand, short: float, long: float, shrink: float
) -> tuple[float, float, float] | None:
    """The quadratic's coefficients for the land's shape, ``shrink`` being
    ``1 - k``: a rectangle's area, a round land's (a rectangle less corners
    of ``(4 - pi)/4`` of its short side squared), an octagon's (corners of a
    quarter of its short side) and a rounded rectangle's (corners of its
    corner percentage of half its short side)."""

    if land.shape == _RECTANGULAR:
        return 1.0, short + long, short * long * shrink
    if land.shape == _ROUNDED:
        return (
            _ROUND_AREA_GROWTH,
            short + long - short * _ROUND_SPAN_SHARE,
            (short * long - short * short * _ROUND_CORNER_SHARE) * shrink,
        )
    if land.shape == _OCTAGONAL:
        return (
            0.875,
            short * 0.75 + long,
            (short * long - short * short * 0.125) * shrink,
        )
    if land.shape == _ROUNDED_RECTANGULAR:
        corner = (land.corner_percent_e12 or 0) / 10**12 / 100.0
        share = corner * corner
        return (
            1.0 - share * _ROUND_CORNER_SHARE,
            short + long - short * _ROUND_SPAN_SHARE * share,
            (short * long - short * short * _ROUND_CORNER_SHARE * share) * shrink,
        )
    return None


def _suppressed_tiny_manual_paste(
    pad: AltiumPcbPad,
    land: ResolvedPadLandInput,
    expansion_source_units: int,
    selected_from: str,
) -> bool:
    width = land.width_source_units.selected_value + 2 * expansion_source_units
    height = land.height_source_units.selected_value + 2 * expansion_source_units
    # A one-source-unit positive remnant is omitted by the native output.
    # Wider positive remnants below 400 units remain unproved and pending.
    return pad.hole_size == 0 and selected_from == "stored" and min(width, height) <= 1


def _require_footprint_pad_source(
    pad: AltiumPcbPad, source_ids: frozenset[int]
) -> None:
    diagnostic = _footprint_membership_diagnostic(pad, source_ids, None)
    if diagnostic is not None:
        raise PcbResolvedInputError(diagnostic.code, diagnostic.message)


def _selected_pad_land(
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    stack: PcbLayerContext,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> ResolvedPadLandInput | None:
    if footprint_sources is not None:
        _require_footprint_pad_source(pad, footprint_sources)
    return resolve_pad_land_for_layer(
        pad, layer, stack, footprint_preview=footprint_sources is not None
    )


def _cached_paste_decision(
    pad: AltiumPcbPad,
    pcbdoc: AltiumPcbDoc,
    ordinal: int,
    decisions: dict[int, _PasteDecision],
    *,
    footprint_sources: frozenset[int] | None = None,
) -> _PasteDecision:
    source_key = id(pad)
    cached = decisions.get(source_key)
    if cached is not None:
        return cached
    if footprint_sources is not None:
        _require_footprint_pad_source(pad, footprint_sources)
        decision = _resolve_pad_paste_mask_for_footprint_view(
            pad, affected_ref=f"pad.{ordinal}.paste_mask"
        )
        decisions[source_key] = decision
        return decision
    decision = resolve_pad_paste_mask_for_view(
        pad,
        pcbdoc.rules,
        affected_ref=f"pad.{ordinal}.paste_mask",
        ownership=_rule_ownership(pad, pcbdoc),
        face=_inner_pad_face(pcbdoc, pad),
    )
    decisions[source_key] = decision
    return decision


def _inner_pad_face(
    pcbdoc: AltiumPcbDoc, pad: AltiumPcbPad
) -> Literal["top", "bottom"] | None:
    """The face a surface pad on an inner signal layer has: the side of its
    board region's substack whose outer copper the layer is (a numbered
    film's, ``_surface_films``); None for a pad on the Top, Bottom or
    Multi-Layer and for one inside its substack."""

    if int(pad.layer) in {
        PcbLayer.TOP.value,
        PcbLayer.BOTTOM.value,
        PcbLayer.MULTI_LAYER.value,
    }:
        return None
    context = pcbdoc.layers()
    if len(context.substacks) < 2:
        return None
    layer = context.resolve(pad.layer_state().ref).found
    substack = context.substack_at(pad.x / 10_000, pad.y / 10_000)
    if layer is None or substack is None:
        return None
    face = context.face(layer, substack)
    if face is PcbLayerFace.TOP:
        return "top"
    if face is PcbLayerFace.BOTTOM:
        return "bottom"
    return None


@dataclass(frozen=True)
class _DirectApertureSourceInput:
    ordinal: int
    source: (
        AltiumPcbTrack
        | AltiumPcbArc
        | AltiumPcbFill
        | AltiumPcbRegion
        | AltiumPcbShapeBasedRegion
    )
    source_kind: Literal["track", "arc", "fill", "region", "shape_region"]
    geometry: GeomArea2D | GeomSweptPath2D
    net: object | None
    component: object | None
    source_to_board: GeomAffine2D


@dataclass(frozen=True)
class _DirectApertureCandidate:
    collection_name: str
    ordinal: int
    order: int
    source: object
    scope: Literal["all", "exact", "unresolved"]


def _index_direct_aperture_sources(
    pcbdoc: AltiumPcbDoc,
    *,
    left_out: frozenset[int] = frozenset(),
    left_to_twin: frozenset[int] | None = None,
    scopes: _LayerScopes | None = None,
) -> dict[PcbLayerRef | None, tuple[_DirectApertureCandidate, ...]]:
    """The board's direct aperture sources by layer; ``left_to_twin`` is the
    board's (``_regions_left_to_twins``) when the caller has found it."""

    indexed: dict[PcbLayerRef | None, list[_DirectApertureCandidate]] = {}
    if left_to_twin is None:
        left_to_twin = _regions_left_to_twins(
            pcbdoc, left_out, _custom_pad_attached_sources(pcbdoc), scopes=scopes
        )
    order = 0
    for collection_name in (
        "polygons",
        "tracks",
        "arcs",
        "fills",
        "regions",
        "shapebased_regions",
    ):
        for ordinal, source in enumerate(getattr(pcbdoc, collection_name)):
            if id(source) in left_out or id(source) in left_to_twin:
                continue
            layer_ref, scope = _candidate_layer_scope(collection_name, source, scopes)
            indexed.setdefault(layer_ref, []).append(
                _DirectApertureCandidate(collection_name, ordinal, order, source, scope)
            )
            order += 1
    return {layer_ref: tuple(rows) for layer_ref, rows in indexed.items()}


def _selected_direct_aperture_sources(
    indexed: dict[PcbLayerRef | None, tuple[_DirectApertureCandidate, ...]],
    layer_ref: PcbLayerRef,
) -> tuple[_DirectApertureCandidate, ...]:
    # Unresolved sources must still diagnose every requested film. Preserve the
    # original collection order when merging them with the exact layer bucket.
    return tuple(
        merge(
            indexed.get(layer_ref, ()), indexed.get(None, ()), key=lambda row: row.order
        )
    )


def _direct_aperture_source_inputs(
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    *,
    kind: Literal["mask", "paste"],
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]] | None = None,
    candidates: tuple[_DirectApertureCandidate, ...] | None = None,
    invalid_custom_pad_owners: frozenset[int | None] | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[_DirectApertureSourceInput, ...], tuple[PcbFabDiagnostic, ...]]:
    layer_ref = selector.layer_ref
    label = "solder-mask" if kind == "mask" else "paste"
    inputs: list[_DirectApertureSourceInput] = []
    diagnostics: list[PcbFabDiagnostic] = []
    if invalid_custom_pad_owners is None:
        invalid_custom_pad_owners = _invalid_custom_pad_owners(pcbdoc)
    if custom_attachments is None and footprint_sources is None:
        custom_attachments = _custom_pad_attached_sources(pcbdoc)
    if candidates is None:
        left_out = (
            shape_regions_left_out_after_custom_pads(pcbdoc)
            if footprint_sources is None
            else frozenset()
        )
        candidates = _selected_direct_aperture_sources(
            _index_direct_aperture_sources(pcbdoc, left_out=left_out), layer_ref
        )
    for candidate in candidates:
        source = candidate.source
        source_input, diagnostic = _scoped_direct_aperture_source_input(
            source,
            candidate.ordinal,
            pcbdoc,
            layer_ref,
            kind=kind,
            label=label,
            custom_attachments=custom_attachments,
            scope=candidate.scope,
            invalid_custom_pad_owners=invalid_custom_pad_owners,
            footprint_sources=footprint_sources,
        )
        if diagnostic is not None:
            diagnostics.append(diagnostic)
        if source_input is not None:
            inputs.append(source_input)
    return tuple(inputs), tuple(diagnostics)


def _scoped_direct_aperture_source_input(
    source: object,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    kind: Literal["mask", "paste"],
    label: str,
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]] | None,
    scope: Literal["all", "exact", "unresolved"],
    invalid_custom_pad_owners: frozenset[int | None],
    footprint_sources: frozenset[int] | None = None,
) -> tuple[_DirectApertureSourceInput | None, PcbFabDiagnostic | None]:
    if scope == "all":
        return None, None
    if (
        footprint_sources is None
        and custom_attachments is not None
        and id(source) in custom_attachments
    ):
        # A board custom pad's bodies, its paste and solder ones too, are the
        # pad's: the pad opens its paste and mask from its one shape.
        return None, None
    handled, attachment_error = _direct_custom_paste_attachment(
        source, pcbdoc, layer_ref, scope, kind, custom_attachments
    )
    if handled:
        return None, attachment_error
    return _direct_aperture_source_input(
        source,
        ordinal,
        pcbdoc,
        layer_ref,
        scope=scope,
        kind=kind,
        label=label,
        invalid_custom_pad_owners=invalid_custom_pad_owners,
        footprint_sources=footprint_sources,
    )


def _direct_custom_paste_attachment(
    source: object,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    scope: Literal["all", "exact", "unresolved"],
    kind: Literal["mask", "paste"],
    custom_attachments: dict[int, tuple[tuple[int, int | None], ...]] | None,
) -> tuple[bool, PcbFabDiagnostic | None]:
    if kind != "paste" or custom_attachments is None:
        return False, None
    owners = custom_attachments.get(id(source))
    if not owners:
        return False, None
    return True, _custom_paste_direct_attachment_error(
        source, owners, pcbdoc, layer_ref, scope
    )


def _ordinary_custom_paste_source(
    source: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
) -> bool:
    return (
        source.region_kind is PcbRegionKind.COPPER
        and not source.is_keepout
        and not source.is_polygon_outline
        and not source.is_board_cutout
        and source.polygon_index == _UNCLASSIFIED_POLYGON_INDEX
        and source.subpoly_index == -1
    )


def _custom_paste_direct_attachment_error(
    source: object,
    owners: tuple[tuple[int, int | None], ...],
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    scope: Literal["all", "exact", "unresolved"],
) -> PcbFabDiagnostic | None:
    layer_id = layer_ref.legacy_layer
    assert layer_id is not None
    side = (
        PcbLayerRef.top()
        if layer_ref.legacy_layer is PcbLayer.TOP_PASTE
        else PcbLayerRef.bottom()
    )
    if not isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)) or not (
        _ordinary_custom_paste_source(source)
    ):
        return _source_diagnostic(
            "paste_custom_attachment_pending",
            layer_ref,
            source,
            "Saved custom paste body is classified or has ambiguous provenance.",
        )
    if _custom_paste_direct_owner_is_in_scope(owners, pcbdoc, layer_id, side, scope):
        return None
    return _source_diagnostic(
        "paste_custom_attachment_pending",
        layer_ref,
        source,
        "Saved custom paste body has ambiguous or out-of-scope attachment.",
    )


def _custom_paste_direct_owner_is_in_scope(
    owners: tuple[tuple[int, int | None], ...],
    pcbdoc: AltiumPcbDoc,
    layer_id: PcbLayer,
    side: PcbLayerRef,
    scope: Literal["all", "exact", "unresolved"],
) -> bool:
    if len(owners) != 1 or scope != "exact":
        return False
    pad_index, attached_layer = owners[0]
    if attached_layer != layer_id.value or not 0 <= pad_index < len(pcbdoc.pads):
        return False
    anchor_ref, anchor_scope = _candidate_layer_scope("pads", pcbdoc.pads[pad_index])
    return anchor_scope == "all" or (anchor_scope == "exact" and anchor_ref == side)


def _direct_aperture_source_input(
    source: object,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    scope: Literal["all", "exact", "unresolved"],
    kind: Literal["mask", "paste"],
    label: str,
    invalid_custom_pad_owners: frozenset[int | None] | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[_DirectApertureSourceInput | None, PcbFabDiagnostic | None]:
    if scope != "exact":
        return None, _source_diagnostic(
            "unresolved_layer",
            layer_ref,
            source,
            f"Direct {label} source has unresolved layer identity.",
        )
    if isinstance(source, AltiumPcbFill):
        return _direct_aperture_fill_input(
            source,
            ordinal,
            pcbdoc,
            layer_ref,
            kind=kind,
            label=label,
            footprint_sources=footprint_sources,
        )
    if isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
        return _direct_aperture_region_input(
            source,
            ordinal,
            pcbdoc,
            layer_ref,
            kind=kind,
            invalid_custom_pad_owners=invalid_custom_pad_owners,
            footprint_sources=footprint_sources,
        )
    if isinstance(source, AltiumPcbPolygon):
        # A polygon on a mask or paste layer opens what its saved pour holds
        # (hatch and outline tracks, or regions), as Altium's Gerber shows.
        return None, None
    if not isinstance(source, (AltiumPcbTrack, AltiumPcbArc)):
        code = (
            "mask_source_resolution_pending"
            if kind == "mask"
            else "paste_source_resolution_pending"
        )
        return None, _source_diagnostic(
            code,
            layer_ref,
            source,
            f"Direct {label} source kind is not yet resolved.",
        )
    return _direct_aperture_route_input(
        source,
        ordinal,
        pcbdoc,
        layer_ref,
        kind=kind,
        label=label,
        footprint_sources=footprint_sources,
    )


def _direct_aperture_region_input(
    region: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    kind: Literal["mask", "paste"],
    invalid_custom_pad_owners: frozenset[int | None] | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[_DirectApertureSourceInput | None, PcbFabDiagnostic | None]:
    if _cutout_region(region):
        # A saved pour already leaves out its cutouts, as on copper.
        return None, None
    unread = _unread_region_record(region, pcbdoc, layer_ref)
    if unread is not None:
        return None, unread
    pending = _direct_aperture_region_pending_diagnostic(
        region,
        pcbdoc,
        layer_ref,
        kind,
        invalid_custom_pad_owners,
    )
    if pending is not None:
        return None, pending
    net, component, diagnostic = _source_relationships(
        region,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return None, diagnostic
    try:
        geometry = (
            _ordinary_direct_region_geometry(
                region, pcbdoc, footprint_sources=footprint_sources
            )
            if isinstance(region, AltiumPcbRegion)
            else (
                _direct_dashed_aperture_region_geometry(region, kind)
                if region.kind == PcbRegionKind.DASHED_OUTLINE
                else _shape_region_geometry(region)
            )
        )
    except (TypeError, ValueError) as exc:
        return None, _failure_diagnostic(
            f"invalid_{kind}_geometry", layer_ref, region, exc
        )
    return (
        _DirectApertureSourceInput(
            ordinal,
            region,
            "region" if isinstance(region, AltiumPcbRegion) else "shape_region",
            geometry,
            net,
            component,
            GeomAffine2D.identity(),
        ),
        _carrier_unconfirmed(region, pcbdoc, layer_ref),
    )


def _invalid_custom_pad_owners(pcbdoc: AltiumPcbDoc) -> frozenset[int | None]:
    return frozenset(
        pad.component_index
        for pad in pcbdoc.pads
        if pad.custom_shape is not None
        and not isinstance(pad.custom_shape, AltiumPcbCustomPadShape)
    )


def _direct_aperture_region_pending_diagnostic(
    region: AltiumPcbRegion | AltiumPcbShapeBasedRegion,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    kind: Literal["mask", "paste"],
    invalid_custom_pad_owners: frozenset[int | None] | None = None,
) -> PcbFabDiagnostic | None:
    if invalid_custom_pad_owners is None:
        invalid_custom_pad_owners = _invalid_custom_pad_owners(pcbdoc)
    if region.component_index in invalid_custom_pad_owners:
        return _source_diagnostic(
            f"{kind}_source_resolution_pending",
            layer_ref,
            region,
            "Direct aperture region shares an owner with an invalid custom pad.",
        )
    return None


def _realized_region_contour(region: AltiumPcbRegion) -> bool:
    """A saved realization (KIND 2, no holes), drawn from its own contour."""

    return region.properties.get("KIND") == "2" and not region.hole_vertices


def _ordinary_direct_region_geometry(
    region: AltiumPcbRegion,
    pcbdoc: AltiumPcbDoc,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> GeomPlanarRegion:
    # Only verified lean library membership proves this is independent of
    # saved board realizations which may retain the same KIND=0 source flags.
    if _plain_ordinary_region(region, pcbdoc, footprint_sources):
        return _classic_region_geometry(region)
    if not _realized_region_contour(region):
        # With no shape-based twin to draw it, the region is its own contour,
        # as for copper.
        return _classic_region_geometry(region)
    points = [
        GeomPoint2D(
            _bounded_geom_coordinate(_binary_double_source_to_nm(vertex.x_raw)),
            _bounded_geom_coordinate(_binary_double_source_to_nm(vertex.y_raw)),
        )
        for vertex in region.outline_vertices
    ]
    distinct: list[GeomPoint2D] = []
    for point in points:
        if not distinct or distinct[-1] != point:
            distinct.append(point)
    if len(distinct) > 1 and distinct[0] == distinct[-1]:
        distinct.pop()
    return GeomPlanarRegion(
        outer=_canonical_line_ring(distinct, clockwise=False), holes=[]
    )


def _direct_dashed_aperture_region_geometry(
    region: AltiumPcbShapeBasedRegion,
    kind: Literal["mask", "paste"],
) -> GeomPlanarRegion:
    # Altium's KIND=2 regions are filled apertures of their outline in
    # IPC-2581, despite the parser's generic DASHED_OUTLINE enum name for that
    # native value.
    if region.is_keepout or region.is_polygon_outline or region.is_board_cutout:
        raise ValueError(f"Classified {kind} region needs its owning resolver.")
    outer = _shape_region_outline_ring(
        region.outline, arc_ingress_error_nm=_ARC_INGRESS_ERROR_NM
    )
    holes = _line_hole_rings(region.holes)
    return GeomPlanarRegion(outer=outer, holes=holes)


def _direct_aperture_route_input(
    route: AltiumPcbTrack | AltiumPcbArc,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    kind: Literal["mask", "paste"],
    label: str,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[_DirectApertureSourceInput | None, PcbFabDiagnostic | None]:
    not_a_number = _arc_angle_not_a_number(route, layer_ref)
    if not_a_number is not None:
        return None, not_a_number
    if _is_pure_keepout_direct_source(route):
        # A keepout track or arc opens no mask or paste, as a keepout fill:
        # Altium's mask films leave it out (captured in 26.10.1.6).
        return None, _keepout_not_manufactured(layer_ref, route)
    # A polygon's saved pour pieces (hatch and outline tracks) are openings;
    # a piece that names no polygon is unresolved.
    classified = (
        route.is_polygon_outline or route.polygon_index != _UNCLASSIFIED_POLYGON_INDEX
    )
    if route.is_keepout or (classified and not _names_existing_polygon(route, pcbdoc)):
        code = (
            "mask_source_resolution_pending"
            if kind == "mask"
            else "paste_classified_track_pending"
        )
        return None, _source_diagnostic(
            code,
            layer_ref,
            route,
            f"Classified direct {label} route needs its owning resolver.",
        )
    net, component, diagnostic = _source_relationships(
        route,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return None, diagnostic
    try:
        geometry = _route_geometry(route)
    except (TypeError, ValueError) as exc:
        return None, _failure_diagnostic(
            f"invalid_{kind}_geometry", layer_ref, route, exc
        )
    return (
        _DirectApertureSourceInput(
            ordinal,
            route,
            "track" if isinstance(route, AltiumPcbTrack) else "arc",
            geometry,
            net,
            component,
            GeomAffine2D.identity(),
        ),
        None,
    )


def _direct_aperture_fill_input(
    fill: AltiumPcbFill,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    kind: Literal["mask", "paste"],
    label: str,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[_DirectApertureSourceInput | None, PcbFabDiagnostic | None]:
    if _is_pure_keepout_direct_source(fill):
        # A keepout fill opens no mask or paste: Altium's mask films leave it
        # out, as the Rust view does.
        return None, _keepout_not_manufactured(layer_ref, fill)
    if (
        fill.is_keepout
        or fill.is_polygon_outline
        or fill.polygon_index != _UNCLASSIFIED_POLYGON_INDEX
    ):
        return None, _source_diagnostic(
            f"{kind}_classified_fill_pending",
            layer_ref,
            fill,
            f"Classified direct {label} fill needs its owning resolver.",
        )
    net, component, diagnostic = _source_relationships(
        fill,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if diagnostic is not None:
        return None, diagnostic
    try:
        geometry, source_to_board = _fill_geometry(fill)
    except (TypeError, ValueError) as exc:
        return None, _failure_diagnostic(
            f"invalid_{kind}_geometry", layer_ref, fill, exc
        )
    return (
        _DirectApertureSourceInput(
            ordinal, fill, "fill", geometry, net, component, source_to_board
        ),
        None,
    )


def _direct_mask_openings(
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    *,
    candidates: tuple[_DirectApertureCandidate, ...] | None = None,
    invalid_custom_pad_owners: frozenset[int | None] | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[MaskOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    inputs, diagnostics = _direct_aperture_source_inputs(
        pcbdoc,
        selector,
        kind="mask",
        candidates=candidates,
        invalid_custom_pad_owners=invalid_custom_pad_owners,
        footprint_sources=footprint_sources,
    )
    layer_ref = selector.layer_ref
    items = tuple(
        MaskOpening(
            id=(
                f"mask_opening.{item.source_kind}"
                f".{item.ordinal}.{layer_ref.token.lower()}"
            ),
            ordinal=item.ordinal,
            layer_ref=layer_ref,
            geometry=item.geometry,
            source_object=item.source,
            net=item.net,
            component=item.component,
            source_to_board=item.source_to_board,
        )
        for item in inputs
    )
    return items, diagnostics


@dataclass(frozen=True)
class _PrimitiveMaskSource:
    """A copper primitive that saves its own mask expansion modes."""

    record: AltiumPcbExtendedPrimitiveInformation
    primitive: _PrimitiveMaskPrimitive
    ordinal: int
    object_kind: PrimitiveMaskObjectKind


def _primitive_mask_records(
    pcbdoc: AltiumPcbDoc, footprint: AltiumPcbFootprint | None
) -> list[AltiumPcbExtendedPrimitiveInformation]:
    records = (
        footprint.extended_primitive_information
        if footprint is not None
        else pcbdoc.extended_primitive_information
    )
    return [
        record
        for record in records
        if record.info_type == "Mask"
        and record.primitive_object_id.casefold() in _PRIMITIVE_MASK_KINDS
    ]


def _primitive_mask_sources(
    pcbdoc: AltiumPcbDoc, footprint: AltiumPcbFootprint | None
) -> tuple[tuple[_PrimitiveMaskSource, ...], tuple[PcbFabDiagnostic, ...]]:
    """The copper tracks, arcs, fills and regions that save their own mask
    expansion modes, each with the record that saves them.

    A board saves a primitive's modes only where they are not None, in an
    ``ExtendedPrimitiveInformation`` record of ``TYPE=Mask`` whose
    ``PRIMITIVEINDEX`` is the primitive's place in its own stream (in a
    library footprint, its place in the footprint's record order). The
    index of a Region names its Regions6 row; its shape-based twin is drawn.
    """

    sources: list[_PrimitiveMaskSource] = []
    diagnostics: list[PcbFabDiagnostic] = []
    twins_taken: set[int] = set()
    for record in _primitive_mask_records(pcbdoc, footprint):
        object_kind = _PRIMITIVE_MASK_KINDS[record.primitive_object_id.casefold()]
        primitive = _primitive_mask_target(pcbdoc, footprint, record, object_kind)
        if primitive is None:
            diagnostics.append(
                PcbFabDiagnostic(
                    code="primitive_mask_source_unresolved",
                    severity="warning",
                    message=f"Mask record for {record.primitive_object_id} "
                    f"{record.primitive_index} names no such primitive; it opens "
                    "nothing.",
                    source_object=record,
                )
            )
            continue
        drawn = _region_drawn_source(primitive, pcbdoc, twins_taken)
        twins_taken.add(id(drawn))
        collection = getattr(pcbdoc, _PRIMITIVE_MASK_COLLECTIONS[type(drawn)])
        ordinal = next(index for index, item in enumerate(collection) if item is drawn)
        sources.append(_PrimitiveMaskSource(record, drawn, ordinal, object_kind))
    return tuple(sources), tuple(diagnostics)


def _primitive_mask_target(
    pcbdoc: AltiumPcbDoc,
    footprint: AltiumPcbFootprint | None,
    record: AltiumPcbExtendedPrimitiveInformation,
    object_kind: PrimitiveMaskObjectKind,
) -> _PrimitiveMaskPrimitive | None:
    index = record.primitive_index
    if index is None or index < 0:
        return None
    ordered: Sequence[object] = (
        footprint.primitives
        if footprint is not None
        else getattr(pcbdoc, _PRIMITIVE_MASK_STREAMS[object_kind])
    )
    primitive = ordered[index] if index < len(ordered) else None
    if not isinstance(primitive, _PRIMITIVE_MASK_TYPES[object_kind]):
        return None
    return cast(_PrimitiveMaskPrimitive, primitive)


def _region_drawn_source(
    primitive: _PrimitiveMaskPrimitive,
    pcbdoc: AltiumPcbDoc,
    taken: set[int] | frozenset[int] = frozenset(),
) -> _PrimitiveMaskPrimitive:
    """A classic region's shape-based twin, which the copper layer draws; any
    other primitive itself.

        Each row of one region stream has its own twin in the other, so a
        region takes the matching twin whose bounds lie nearest its own (in
        record order on a tie) and not one an earlier region took: adjacent
        pads' regions overlap each other's twins at a shared edge (two real
        boards' paste regions).
    """

    if not isinstance(primitive, AltiumPcbRegion) or not _region_twin_candidate(
        primitive
    ):
        return primitive
    bounds = _raw_region_bounds(primitive.outline_vertices)
    matches = [
        twin
        for twin in pcbdoc.shapebased_regions
        if id(twin) not in taken
        and int(twin.layer) == int(primitive.layer)
        and _region_twin_matches(primitive, bounds, twin)
    ]
    if not matches:
        return primitive
    return min(
        matches,
        key=lambda twin: sum(
            abs(a - b)
            for a, b in zip(bounds, _raw_region_bounds(twin.outline), strict=True)
        ),
    )


def _primitive_copper_geometry(
    primitive: _PrimitiveMaskPrimitive,
) -> tuple[GeomArea2D | GeomSweptPath2D, GeomAffine2D]:
    if isinstance(primitive, (AltiumPcbTrack, AltiumPcbArc)):
        return _route_geometry(primitive), GeomAffine2D.identity()
    if isinstance(primitive, AltiumPcbFill):
        return _fill_geometry(primitive)
    if isinstance(primitive, AltiumPcbShapeBasedRegion):
        return _shape_region_geometry(primitive), GeomAffine2D.identity()
    return _classic_region_geometry(primitive), GeomAffine2D.identity()


def _expanded_primitive_opening(
    geometry: GeomArea2D | GeomSweptPath2D, expansion_nm: int
) -> tuple[GeomArea2D | GeomSweptPath2D, ...]:
    """A primitive's copper shape grown by its mask expansion, as Altium grows
    it: a route's width by twice the expansion, a fill's rectangle on every
    side, a region's contour offset (Altium's contour maker), every piece a
    shrink leaves. Raises ``_ClosedOpeningError`` where a negative expansion
    closes it."""

    if expansion_nm == 0:
        return (geometry,)
    if isinstance(geometry, GeomSweptPath2D):
        return (_grown_route(geometry, expansion_nm),)
    if isinstance(geometry, GeomRectangle2D):
        return (_grown_rectangle(geometry, expansion_nm),)
    if isinstance(geometry, (GeomDisk2D, GeomAnnulus2D)):
        return (_grown_circle(geometry, expansion_nm),)
    if isinstance(geometry, GeomPlanarRegion):
        pieces = offset_region_contoured(geometry, expansion_nm)
        if not pieces:
            raise _ClosedOpeningError("region mask opening has no area")
        return pieces
    raise ValueError(f"{type(geometry).__name__} has no mask expansion")


def _grown_route(geometry: GeomSweptPath2D, expansion_nm: int) -> GeomSweptPath2D:
    width = geometry.width + 2 * expansion_nm
    if width <= 0:
        raise _ClosedOpeningError("route mask opening has no width")
    return GeomSweptPath2D(
        path=geometry.path, width=width, cap=geometry.cap, join=geometry.join
    )


def _grown_rectangle(geometry: GeomRectangle2D, expansion_nm: int) -> GeomRectangle2D:
    width = geometry.width + 2 * expansion_nm
    height = geometry.height + 2 * expansion_nm
    if width <= 0 or height <= 0:
        raise _ClosedOpeningError("fill mask opening has no area")
    return GeomRectangle2D(center=geometry.center, width=width, height=height)


def _grown_circle(
    geometry: GeomDisk2D | GeomAnnulus2D, expansion_nm: int
) -> GeomDisk2D | GeomAnnulus2D:
    """A full circle arc's annulus (or disk) grown on both edges."""

    if isinstance(geometry, GeomDisk2D):
        outer, inner = geometry.radius + expansion_nm, 0
    else:
        outer = geometry.outer_radius + expansion_nm
        inner = geometry.inner_radius - expansion_nm
    if outer <= 0 or inner >= outer:
        raise _ClosedOpeningError("arc mask opening has no area")
    if inner <= 0:
        return GeomDisk2D(center=geometry.center, radius=outer)
    return GeomAnnulus2D(center=geometry.center, inner_radius=inner, outer_radius=outer)


def _primitive_mask_mode(
    source: _PrimitiveMaskSource,
    selector: LayerSelection,
    kind: Literal["solder", "paste"],
) -> tuple[Literal["none", "rule"] | int, PcbFabDiagnostic | None]:
    """The saved mode of one mask: none, rule, or a Manual expansion.

    Altium's reader maps exactly ``Rule`` to Rule and ``Manual`` to Manual,
    any other text to None, and reads the manual expansion only for Manual
    (the Regions6 record notes, "Own mask modes of a cutout region").
    """

    record = source.record
    solder = kind == "solder"
    mode = (
        record.solder_mask_expansion_mode
        if solder
        else record.paste_mask_expansion_mode
    )
    if mode == "Rule":
        return "rule", None
    if mode != "Manual":
        return "none", None
    manual = (
        record.solder_mask_expansion_manual
        if solder
        else record.paste_mask_expansion_manual
    )
    if manual is not None:
        return manual, None
    # The opening is still drawn: a warning, as in the Rust view.
    return 0, replace(
        _source_diagnostic(
            "primitive_mask_value_unreadable",
            selector.layer_ref,
            source.primitive,
            f"The saved manual {kind} mask expansion is not a length; the opening "
            "is drawn with no expansion.",
        ),
        severity="warning",
    )


def _primitive_mask_expansion(
    source: _PrimitiveMaskSource,
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    kind: Literal["solder", "paste"],
    ownership: RuleObjectOwnership,
    footprint_sources: frozenset[int] | None,
) -> tuple[int | None, AltiumPcbRule | None, tuple[PcbFabDiagnostic, ...]]:
    """The expansion of one side's opening, None for no opening."""

    mode, unreadable = _primitive_mask_mode(source, selector, kind)
    if mode == "none":
        return None, None, ()
    if mode != "rule":
        return mode, None, () if unreadable is None else (unreadable,)
    if footprint_sources is not None:
        # A library preview has no board rules; Rule-mode pads draw with no
        # expansion there too.
        return 0, None, ()
    side: MaskSide = (
        "top"
        if selector.layer_ref.legacy_layer in (PcbLayer.TOP_SOLDER, PcbLayer.TOP_PASTE)
        else "bottom"
    )
    resolved = resolve_primitive_mask_expansion(
        source.primitive,
        pcbdoc.rules,
        kind=kind,
        side=side,
        object_kind=source.object_kind,
        affected_ref=f"{source.object_kind}.{source.ordinal}.{kind}_mask",
        ownership=ownership,
    )
    warnings = tuple(
        PcbFabDiagnostic(
            code=item.code,
            severity=item.severity,
            message=item.message,
            layer_ref=selector.layer_ref,
            source_object=source.primitive,
        )
        for item in resolved.diagnostics
    )
    return resolved.expansion_source_units, resolved.winning_rule, warnings


@dataclass(frozen=True)
class _PrimitiveOpening:
    source: _PrimitiveMaskSource
    geometry: GeomArea2D | GeomSweptPath2D
    source_to_board: GeomAffine2D
    net: object | None
    component: object | None
    winning_rule: AltiumPcbRule | None
    # The piece's index where a shrink leaves several, as Rust names them.
    piece: int | None = None

    def id_suffix(self) -> str:
        return "" if self.piece is None else f".{self.piece}"


def _primitive_openings(
    pcbdoc: AltiumPcbDoc,
    footprint: AltiumPcbFootprint | None,
    selector: LayerSelection,
    kind: Literal["solder", "paste"],
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[list[_PrimitiveOpening], list[PcbFabDiagnostic]]:
    """The openings copper primitives give one solder mask or paste layer.

    A track, arc, fill or region on the top or bottom copper layer whose
    solder (paste) mask mode is Rule or Manual opens its side's solder mask
    (paste) by its own shape grown by its expansion, as Altium's IPC-2581
    export takes any solder mask mode but None, and paste with an expansion
    (the Regions6 record notes, "Own mask modes of a cutout region").
    Altium's Gerber agrees on Manual and Rule regions and Rule arcs and
    fills.
    """

    sources, unresolved = _primitive_mask_sources(pcbdoc, footprint)
    # A custom pad's body Region may save its own Mask record; Altium opens
    # the pad by the pad's own modes and draws nothing by the record
    # (Rust
    # `primitive_masks::custom_pad_body`).
    bodies = _custom_pad_attached_sources(pcbdoc) if footprint is None else {}
    copper = (
        PcbLayer.TOP.value
        if selector.layer_ref.legacy_layer in (PcbLayer.TOP_SOLDER, PcbLayer.TOP_PASTE)
        else PcbLayer.BOTTOM.value
    )
    openings: list[_PrimitiveOpening] = []
    diagnostics = list(unresolved)
    for source in sources:
        if int(source.primitive.layer) != copper or id(source.primitive) in bodies:
            continue
        if kind == "paste" and _region_not_copper(source.primitive):
            # A polygon cutout opens its solder mask by its own mode and no
            # paste in Altium's Gerber, whatever its paste mode (Rust
            # `region_not_copper_opens_no_paste`).
            diagnostics.append(
                PcbFabDiagnostic(
                    code="region_not_copper_opens_no_paste",
                    severity="info",
                    message="A region that is not copper opens no paste, whatever "
                    "its paste mode.",
                    layer_ref=selector.layer_ref,
                    source_object=source.primitive,
                )
            )
            continue
        try:
            opening, warnings = _primitive_opening(
                source, pcbdoc, selector, kind, footprint_sources
            )
        except (PcbResolvedInputError, ValueError) as exc:
            code = (
                exc.code
                if isinstance(exc, PcbResolvedInputError)
                else "invalid_mask_geometry"
            )
            diagnostics.extend(
                _opening_failure_diagnostics(
                    code, selector.layer_ref, source.primitive, exc
                )
            )
            continue
        diagnostics.extend(warnings)
        openings.extend(opening)
    return openings, diagnostics


def _region_not_copper(primitive: object) -> bool:
    """Whether a Mask record's primitive is a region of another kind than
    copper (a polygon or board cutout)."""

    if isinstance(primitive, AltiumPcbRegion):
        return (
            primitive.region_kind != PcbRegionKind.COPPER or primitive.is_board_cutout
        )
    if isinstance(primitive, AltiumPcbShapeBasedRegion):
        return primitive.kind != PcbRegionKind.COPPER or primitive.is_board_cutout
    return False


def _primitive_opening(
    source: _PrimitiveMaskSource,
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    kind: Literal["solder", "paste"],
    footprint_sources: frozenset[int] | None,
) -> tuple[tuple[_PrimitiveOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    net, component, relationship_error = _source_relationships(
        source.primitive,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    expansion, winner, warnings = _primitive_mask_expansion(
        source,
        pcbdoc,
        selector,
        kind,
        _ownership(net, component, pcbdoc),
        footprint_sources,
    )
    if expansion is None:
        return (), warnings
    copper, source_to_board = _primitive_copper_geometry(source.primitive)
    try:
        pieces = _expanded_primitive_opening(copper, pcb_internal_to_nm(expansion))
    except _ClosedOpeningError:
        return (), warnings
    except ValueError as exc:
        # The offset engine reads no region whose outline has no area; the
        # copper shape is drawn as it is.
        pieces = (copper,)
        warnings = (
            *warnings,
            _source_diagnostic(
                "primitive_mask_expansion_approximated",
                selector.layer_ref,
                source.primitive,
                f"The {kind} mask opening is drawn without its expansion: {exc}",
            ),
        )
    many = len(pieces) > 1
    return (
        tuple(
            _PrimitiveOpening(
                source,
                geometry,
                source_to_board,
                net,
                component,
                winner,
                piece=index if many else None,
            )
            for index, geometry in enumerate(pieces)
        ),
        warnings,
    )


def _primitive_mask_openings(
    pcbdoc: AltiumPcbDoc,
    footprint: AltiumPcbFootprint | None,
    selector: LayerSelection,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[MaskOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    openings, diagnostics = _primitive_openings(
        pcbdoc, footprint, selector, "solder", footprint_sources=footprint_sources
    )
    token = selector.layer_ref.token.lower()
    items = tuple(
        MaskOpening(
            id=f"mask_opening.{item.source.object_kind}_mask"
            f".{item.source.ordinal}.{token}{item.id_suffix()}",
            ordinal=item.source.ordinal,
            layer_ref=selector.layer_ref,
            geometry=item.geometry,
            source_object=item.source.primitive,
            net=item.net,
            component=item.component,
            winning_rule=(
                item.winning_rule
                if isinstance(item.winning_rule, AltiumSolderMaskExpansionRule)
                else None
            ),
            source_to_board=item.source_to_board,
        )
        for item in openings
    )
    return items, tuple(diagnostics)


def _primitive_paste_openings(
    pcbdoc: AltiumPcbDoc,
    footprint: AltiumPcbFootprint | None,
    selector: LayerSelection,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[PasteOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    openings, diagnostics = _primitive_openings(
        pcbdoc, footprint, selector, "paste", footprint_sources=footprint_sources
    )
    token = selector.layer_ref.token.lower()
    items = tuple(
        PasteOpening(
            id=f"paste_opening.{item.source.object_kind}_paste"
            f".{item.source.ordinal}.{token}{item.id_suffix()}",
            ordinal=item.source.ordinal,
            layer_ref=selector.layer_ref,
            geometry=item.geometry,
            source_object=item.source.primitive,
            net=item.net,
            component=item.component,
            winning_rule=(
                item.winning_rule
                if isinstance(item.winning_rule, AltiumPasteMaskExpansionRule)
                else None
            ),
            source_to_board=item.source_to_board,
        )
        for item in openings
    )
    return items, tuple(diagnostics)


def _pad_mask_openings(
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    selector: LayerSelection,
    decisions: dict[int, _MaskDecision],
    *,
    mask_shapes: _MaskShapeLayer | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[tuple[MaskOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    side = "top" if selector.layer_ref.legacy_layer is PcbLayer.TOP_SOLDER else "bottom"
    copper_ref = PcbLayerRef.top() if side == "top" else PcbLayerRef.bottom()
    copper_layer, diagnostic = _select_copper_layer(
        stack, replace(selector, layer_ref=copper_ref)
    )
    if copper_layer is None:
        assert diagnostic is not None
        return (), (
            PcbFabDiagnostic(
                code=diagnostic.code,
                severity="error",
                message=diagnostic.message,
                layer_ref=selector.layer_ref,
            ),
        )
    has_plane = _stack_has_internal_plane(stack)
    saved_custom_region_ids = (
        frozenset(
            id(source) for source in (*pcbdoc.regions, *pcbdoc.shapebased_regions)
        )
        if any(pad.custom_shape is not None for pad in pcbdoc.pads)
        else frozenset()
    )
    items: list[MaskOpening] = []
    diagnostics: list[PcbFabDiagnostic] = []
    for ordinal, pad in enumerate(pcbdoc.pads):
        try:
            if _candidate_layer_scope("pads", pad) == (selector.layer_ref, "exact"):
                items.append(
                    _direct_solder_pad_opening(
                        pad,
                        ordinal,
                        pcbdoc,
                        stack,
                        selector.layer_ref,
                        footprint_sources=footprint_sources,
                    )
                )
                continue
            face_layer = _pad_face_copper(
                pcbdoc, stack, pad, copper_layer, side, selector.layer_ref
            )
            if face_layer is None:
                continue
            if _is_plane_layer(face_layer):
                item, warnings = _plane_face_pad_mask_opening(
                    pad,
                    ordinal,
                    pcbdoc,
                    selector,
                    side,
                    decisions,
                    footprint_sources=footprint_sources,
                )
                diagnostics.extend(warnings)
                if item is not None:
                    items.append(item)
                continue
            land = _selected_pad_land(
                pad, face_layer, stack, footprint_sources=footprint_sources
            )
            if land is None or _land_shape_draws_nothing(pad, land):
                continue
            item, warnings = _one_pad_mask_opening(
                pad,
                ordinal,
                land,
                pcbdoc,
                selector,
                side,
                has_plane,
                decisions,
                face_layer,
                saved_custom_region_ids,
                mask_shapes=mask_shapes,
                footprint_sources=footprint_sources,
            )
            diagnostics.extend(warnings)
            if isinstance(item, tuple):
                items.extend(item)
            elif item is not None:
                items.append(item)
        except (PcbResolvedInputError, ValueError) as exc:
            code = (
                exc.code
                if isinstance(exc, PcbResolvedInputError)
                else "invalid_mask_geometry"
            )
            diagnostics.extend(
                _opening_failure_diagnostics(code, selector.layer_ref, pad, exc)
            )
    return tuple(items), tuple(diagnostics)


def _direct_solder_pad_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    layer_ref: PcbLayerRef,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> MaskOpening:
    geometry, source_to_board = _direct_pad_geometry(pad, ordinal, stack, layer_ref)
    component = _direct_pad_component(pad, pcbdoc, layer_ref, footprint_sources)
    return MaskOpening(
        id=f"mask_opening.direct_pad.{ordinal}.{layer_ref.token.lower()}",
        ordinal=ordinal,
        layer_ref=layer_ref,
        geometry=geometry,
        source_object=pad,
        component=component,
        source_to_board=source_to_board,
    )


# The simple shapes a CustomMaskShapes slot can name, by pad shape code.
_MASK_SLOT_SHAPE_CODES = {
    "ROUND": 1,
    "RECTANGLE": 2,
    "OCTAGONAL": 3,
    "ROUNDEDRECTANGLE": 4,
}
# A rounded rectangle saved without CRPCT takes a pad's default corner.
_MASK_SLOT_DEFAULT_CORNER_PERCENT = 50


@dataclass(frozen=True)
class _MaskShapeLayer:
    """What a pad's CustomMaskShapes slot meets on one mask layer: each Region
    drawn there, and how a slot with no Region under the pad is drawn."""

    layer: PcbMaskShapeLayer
    regions: tuple[BaseGeometry, ...]
    without_region: MaskShapesWithoutRegion


def _mask_shape_layer(
    pcbdoc: AltiumPcbDoc,
    layer: PcbMaskShapeLayer,
    items: Sequence[MaskOpening | PasteOpening],
    without_region: MaskShapesWithoutRegion,
) -> _MaskShapeLayer | None:
    """``None`` on a board that saves no CustomMaskShapes record."""

    if not pcbdoc.custom_mask_shapes:
        return None
    regions: list[BaseGeometry] = []
    for item in items:
        source = item.source_object
        if not isinstance(source, (AltiumPcbRegion, AltiumPcbShapeBasedRegion)):
            continue
        try:
            regions.append(_placed_area_shape(item.geometry, item.source_to_board))
        except ValueError:
            continue
    return _MaskShapeLayer(layer, tuple(regions), without_region)


def _pad_land_area(
    pad: AltiumPcbPad, land: ResolvedPadLandInput | None
) -> BaseGeometry:
    """The pad's land on its side, or its centre when the land has no area."""

    if land is not None:
        try:
            return _placed_area_shape(*_pad_land_geometry(land))
        except ValueError:
            pass
    return Point(pcb_internal_to_nm(int(pad.x)), pcb_internal_to_nm(int(pad.y)))


def _slot_size(slot: PcbMaskLayerShape) -> tuple[int, int] | None:
    width, height = slot.x_size or 0, slot.y_size or 0
    return (width, height) if width > 0 and height > 0 else None


def _slot_property(slot: PcbMaskLayerShape, name: str) -> int | None:
    for key, value in slot.properties:
        if key.upper() == name:
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


def _stored(value: int) -> ResolvedWinningValue[int]:
    return ResolvedWinningValue(
        selected_value=value, selected_from="stored", stored_value=value
    )


def _mask_slot_land(
    pad: AltiumPcbPad, land: ResolvedPadLandInput, slot: PcbMaskLayerShape
) -> ResolvedPadLandInput:
    """The slot's own shape as a land: its size, at its XOFFSET and YOFFSET
    from the pad's centre turned with the pad, a rounded rectangle with its
    CRPCT corner."""

    size = _slot_size(slot)
    assert size is not None
    code = _MASK_SLOT_SHAPE_CODES[slot.shape.upper()]
    angle = math.radians(land.rotation_degrees.selected_value)
    dx = _slot_property(slot, "XOFFSET") or 0
    dy = _slot_property(slot, "YOFFSET") or 0
    center_x = int(pad.x) + round(dx * math.cos(angle) - dy * math.sin(angle))
    center_y = int(pad.y) + round(dx * math.sin(angle) + dy * math.cos(angle))
    corner = None
    if code == 4:
        percent = _slot_property(slot, "CRPCT")
        if percent is None:
            percent = _MASK_SLOT_DEFAULT_CORNER_PERCENT
        corner = _stored(max(0, min(100, percent)) * 10**12)
    return replace(
        land,
        center_x_source_units=_stored(center_x),
        center_y_source_units=_stored(center_y),
        width_source_units=_stored(size[0]),
        height_source_units=_stored(size[1]),
        shape_code=_stored(code),
        corner_radius_percent_e12=corner,
    )


@dataclass(frozen=True)
class _MaskShapeOutcome:
    """A slot's effect on its pad's opening: ``closed`` opens nothing more
    (its Region is the opening, or the Altium-matching option), ``slot``
    opens the slot's own shape (``land``), ``own`` the pad's own opening."""

    effect: Literal["closed", "slot", "own"]
    diagnostic: PcbFabDiagnostic
    land: ResolvedPadLandInput | None = None


def _mask_shape_outcome(
    pad: AltiumPcbPad,
    ordinal: int,
    land: ResolvedPadLandInput | None,
    shapes: _MaskShapeLayer,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
) -> _MaskShapeOutcome | None:
    """A pad's CustomMaskShapes slot on this mask layer, or ``None`` when it has none.

    The slot removes the pad's own opening there, and a Region on the layer
    overlapping the pad's land, which the layer draws as any region, whoever
    owns it, is the designer's shape. With no Region, Altium's outputs open
    nothing (forum 255764); the view draws a simple shape with a size at its
    size and offset and gives any other slot the pad's own opening, unless the
    option asks for Altium's. That last warning is the caller's to give, only
    where the pad has an opening of its own there.
    """

    slot = pcbdoc.pad_mask_shape(ordinal, shapes.layer)
    if slot is None:
        return None
    kind = "solder mask" if shapes.layer.is_solder else "paste"
    name = f"pad {pad.designator!r}" if pad.designator else f"pad {ordinal}"
    shape = slot.shape or "unnamed"

    def outcome(
        effect: Literal["closed", "slot", "own"],
        code: str,
        severity: Literal["info", "warning"],
        message: str,
        slot_land: ResolvedPadLandInput | None = None,
    ) -> _MaskShapeOutcome:
        return _MaskShapeOutcome(
            effect,
            PcbFabDiagnostic(
                code=code,
                severity=severity,
                message=message,
                layer_ref=layer_ref,
                source_object=pad,
            ),
            slot_land,
        )

    under = _pad_land_area(pad, land)
    if any(
        area.intersects(under) and not area.touches(under) for area in shapes.regions
    ):
        return outcome(
            "closed",
            "mask_shape_region",
            "info",
            f"{name}'s {kind} shape is the Region under it on this layer, "
            "drawn as the opening",
        )
    if shapes.without_region == "omit":
        return outcome(
            "closed",
            "mask_shape_closes_mask",
            "info",
            f"{name}'s {shape} {kind} shape has no Region under the pad and "
            "opens nothing, as Altium's outputs",
        )
    if (
        land is not None
        and slot.shape.upper() in _MASK_SLOT_SHAPE_CODES
        and _slot_size(slot) is not None
    ):
        return outcome(
            "slot",
            "mask_shape_drawn",
            "warning",
            f"{name}'s {shape} {kind} shape has no Region under the pad; it is "
            "drawn at its size and offset (Altium's outputs open nothing, "
            "forum 255764)",
            _mask_slot_land(pad, land, slot),
        )
    return outcome(
        "own",
        "mask_shape_opens_pad",
        "warning",
        f"{name}'s {shape} {kind} shape has no Region under the pad and no "
        "size to draw; the pad's own opening is drawn (Altium's outputs open "
        "nothing)",
    )


def _one_pad_mask_opening(
    pad: AltiumPcbPad,
    ordinal: int,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    selector: LayerSelection,
    side: Literal["top", "bottom"],
    has_plane: bool,
    decisions: dict[int, _MaskDecision],
    copper_layer: PcbContextLayer,
    saved_custom_region_ids: frozenset[int],
    *,
    mask_shapes: _MaskShapeLayer | None = None,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[
    MaskOpening | tuple[MaskOpening, ...] | None,
    tuple[PcbFabDiagnostic, ...],
]:
    """A pad's mask opening on one side: none, one, or, for a custom pad
    whose contraction cuts its body apart, one per piece."""

    affected_ref = f"pad.{ordinal}.{selector.layer_ref.token.lower()}"
    resolved, winner, resolution_diagnostics = _cached_pad_mask_decision(
        pad,
        pcbdoc,
        ordinal,
        decisions,
        footprint_sources=footprint_sources,
    )
    selected_side = resolved.top if side == "top" else resolved.bottom
    warnings = tuple(
        PcbFabDiagnostic(
            code=item.code,
            severity=item.severity,
            message=item.message,
            layer_ref=selector.layer_ref,
            source_object=pad,
        )
        for item in resolution_diagnostics
    )
    if _ordinary_pad_mask_side_omitted(pad, selected_side, footprint_sources):
        return None, (*warnings, *_tented_pad_note(pad, selector, footprint_sources))
    shape_outcome = (
        _mask_shape_outcome(pad, ordinal, land, mask_shapes, pcbdoc, selector.layer_ref)
        if mask_shapes is not None and footprint_sources is None
        else None
    )
    # The pad's own opening is drawn for an "own" slot; its warning goes
    # with that opening, and with nothing where the pad opens nothing.
    own_note: tuple[PcbFabDiagnostic, ...] = ()
    if shape_outcome is not None and shape_outcome.effect == "own":
        own_note = (shape_outcome.diagnostic,)
    elif shape_outcome is not None:
        warnings += (shape_outcome.diagnostic,)
        if shape_outcome.effect == "closed":
            return None, warnings
        if shape_outcome.land is not None:
            geometry, source_to_board = _pad_land_geometry(shape_outcome.land)
            net, component, relationship_error = _source_relationships(
                pad, pcbdoc, selector.layer_ref
            )
            if relationship_error is not None:
                raise PcbResolvedInputError(
                    relationship_error.code, relationship_error.message
                )
            return (
                MaskOpening(
                    id=f"mask_opening.pad.{ordinal}.{selector.layer_ref.token.lower()}",
                    ordinal=ordinal,
                    layer_ref=selector.layer_ref,
                    geometry=geometry,
                    source_object=pad,
                    net=net,
                    component=component,
                    source_to_board=source_to_board,
                ),
                warnings,
            )
    if _full_stack_solder_row_closes(pad, side):
        return None, (
            *warnings,
            PcbFabDiagnostic(
                code="solder_row_closes_mask",
                severity="info",
                message="The pad's full-stack solder row opens no mask.",
                layer_ref=selector.layer_ref,
                source_object=pad,
            ),
        )
    if _pad_mask_semantics_pending(resolved, footprint_sources):
        raise PcbResolvedInputError(
            "unsupported_pad_mask_semantics",
            f"{affected_ref} uses an unproved mask mode",
        )
    warnings += _rule_hole_edge_warnings(resolved, selector.layer_ref, pad)
    try:
        opening, source_to_board = _selected_pad_mask_geometry(
            pad,
            ordinal,
            land,
            pcbdoc,
            copper_layer,
            selector.layer_ref,
            selected_side.expansion_source_units.selected_value,
            saved_custom_region_ids,
            has_plane,
            affected_ref,
            from_hole_edge=_mask_from_hole_edge(resolved),
            footprint_sources=footprint_sources,
        )
    except (_ClosedOpeningError, DegenerateGeometryError) as exc:
        # The rule's notes hold whether or not the opening closes.
        return None, (
            *warnings,
            *_opening_failure_diagnostics(
                "invalid_mask_geometry", selector.layer_ref, pad, exc
            ),
        )
    items = _pad_mask_land_items(
        pad,
        ordinal,
        (opening, source_to_board),
        winner,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    return (items[0] if len(items) == 1 else items), (*warnings, *own_note)


def _pad_mask_land_items(
    pad: AltiumPcbPad,
    ordinal: int,
    drawn: tuple[
        GeomDisk2D
        | GeomRectangle2D
        | GeomCapsule2D
        | GeomRoundedRectangle2D
        | GeomChamferedRectangle2D
        | GeomPlanarRegion
        | tuple[GeomPlanarRegion, ...],
        GeomAffine2D,
    ],
    winner: AltiumSolderMaskExpansionRule | None,
    pcbdoc: AltiumPcbDoc,
    layer_ref: PcbLayerRef,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[MaskOpening, ...]:
    """A pad's mask opening items, one per piece of its opening, each with
    the pad's net and component."""

    opening, source_to_board = drawn
    net, component, relationship_error = _source_relationships(
        pad,
        pcbdoc,
        layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    item_id = f"mask_opening.pad.{ordinal}.{layer_ref.token.lower()}"
    pieces = opening if isinstance(opening, tuple) else (opening,)
    return tuple(
        MaskOpening(
            id=item_id if index == 0 else f"{item_id}.part.{index}",
            ordinal=ordinal,
            layer_ref=layer_ref,
            geometry=piece,
            source_object=pad,
            net=net,
            component=component,
            winning_rule=winner,
            source_to_board=source_to_board,
        )
        for index, piece in enumerate(pieces)
    )


def _mask_from_hole_edge(resolved: ResolvedSolderMaskInput) -> bool:
    """A Manual expansion measured from the hole edge.

    Altium opens such a pad or via from its hole, expanded. A Rule-mode
    object opens from its land even when its own flag is set, and even
    under a rule that measures from the hole edge.
    """

    return (
        resolved.mode.selected_value == "manual"
        and resolved.from_hole_edge.selected_value
    )


def _rule_hole_edge_warnings(
    resolved: ResolvedSolderMaskInput,
    layer_ref: PcbLayerRef,
    source: AltiumPcbPad | AltiumPcbVia,
) -> tuple[PcbFabDiagnostic, ...]:
    if not (
        resolved.mode.selected_value == "rule"
        and resolved.from_hole_edge.selected_value
    ):
        return ()
    return (
        PcbFabDiagnostic(
            code="mask_rule_from_hole_edge_unproved",
            severity="warning",
            message="The winning solder-mask rule measures from the hole edge; "
            "the opening follows the land, as Altium's output does for such a "
            "rule on a sample board.",
            layer_ref=layer_ref,
            source_object=source,
        ),
    )


def _selected_pad_mask_geometry(
    pad: AltiumPcbPad,
    ordinal: int,
    land: ResolvedPadLandInput,
    pcbdoc: AltiumPcbDoc,
    copper_layer: PcbContextLayer,
    mask_layer_ref: PcbLayerRef,
    expansion_source_units: int,
    saved_custom_region_ids: frozenset[int],
    has_plane: bool,
    affected_ref: str,
    *,
    from_hole_edge: bool = False,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[
    GeomDisk2D
    | GeomRectangle2D
    | GeomCapsule2D
    | GeomRoundedRectangle2D
    | GeomChamferedRectangle2D
    | GeomPlanarRegion
    | tuple[GeomPlanarRegion, ...],
    GeomAffine2D,
]:
    """A pad's mask opening and its placement; a custom pad's opening is its
    pieces, more than one where a contraction cuts its body apart."""

    if from_hole_edge and pad.hole_size > 0:
        return _hole_edge_mask_geometry(pad, expansion_source_units, affected_ref)
    if pad.custom_shape is None and _land_has_zero_dimension(land):
        if _single_layer_pad_without_size(pad, land):
            # Altium opens no mask for a surface pad with no size at all.
            raise _ClosedOpeningError(f"{affected_ref} pad has no size")
        return _zero_land_mask_geometry(land, expansion_source_units, affected_ref)
    if pad.custom_shape is not None:
        # The custom source body wins over land-shape authority: the mask
        # opening is the exact-layer copper contour dilated by the raw
        # expansion, already realized in board space.
        opening = _custom_pad_mask_opening_geometry(
            pad,
            ordinal,
            pcbdoc,
            copper_layer,
            mask_layer_ref,
            expansion_source_units,
            saved_custom_region_ids,
            land,
            has_plane,
            affected_ref,
            footprint_sources=footprint_sources,
        )
        return opening, GeomAffine2D.identity()
    if _raw_thermal_land(land):
        regions, _, _ = _raw_thermal_opening(
            pad,
            land,
            pcbdoc,
            mask_layer_ref,
            expansion_source_units,
            affected_ref,
            footprint_sources=footprint_sources,
        )
        return regions, GeomAffine2D.identity()
    # Every pad opens its mask from the land of the copper layer beside it,
    # expanded: plated or not, whatever its plane connection, and from the
    # land even when the hole is larger. Altium's Gerber matches on the
    # corpus boards that save such pads, top-middle-bottom and full-stack
    # ones included.
    geometry, source_to_board = _pad_land_geometry(land)
    if not isinstance(
        geometry,
        (
            GeomDisk2D,
            GeomRectangle2D,
            GeomCapsule2D,
            GeomRoundedRectangle2D,
            GeomChamferedRectangle2D,
        ),
    ):
        raise PcbResolvedInputError(
            "mask_pad_geometry_pending",
            f"{affected_ref} has an unsupported pad land shape",
        )
    if footprint_sources is not None:
        _require_footprint_pad_source(pad, footprint_sources)
    opening = _expanded_pad_mask_geometry(
        geometry, land, expansion_source_units, affected_ref
    )
    return opening, source_to_board


def _custom_pad_mask_opening_geometry(
    pad: AltiumPcbPad,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    copper_layer: PcbContextLayer,
    mask_layer_ref: PcbLayerRef,
    expansion_source_units: int,
    saved_custom_region_ids: frozenset[int],
    land: ResolvedPadLandInput,
    has_plane: bool,
    affected_ref: str,
    *,
    footprint_sources: frozenset[int] | None = None,
) -> tuple[GeomPlanarRegion, ...]:
    layer_shape, body = _custom_pad_layer_body(
        pad,
        copper_layer.ref.legacy_layer_id,
        affected_ref,
        "mask_pad_geometry_pending",
        footprint_sources=footprint_sources,
    )
    _, _, relationship_error = _custom_pad_relationships(
        pad,
        layer_shape,
        pcbdoc,
        mask_layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None and relationship_error.severity == "error":
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    try:
        copper = _custom_pad_region_geometry(body)
    except ValueError as exc:
        raise PcbResolvedInputError(
            "mask_pad_geometry_pending", f"{affected_ref}: {exc}"
        ) from exc
    expansion_nm = pcb_internal_to_nm(expansion_source_units)
    if expansion_nm < 0:
        try:
            # A contraction that cuts the body into pieces opens every piece,
            # as Altium's Gerber does.
            return offset_region_chorded(copper, expansion_nm)
        except PlanarInsetEmptyError as exc:
            # The contraction shrinks the body away, so Altium opens no mask,
            # as for an ordinary pad (the Pads6 record notes, "Negative
            # solder-mask expansion of a custom pad"). As the Rust view.
            raise _ClosedOpeningError(f"{affected_ref}: {exc}") from exc
        except ValueError as exc:
            raise PcbResolvedInputError(
                "mask_pad_geometry_pending", f"{affected_ref}: {exc}"
            ) from exc
    if expansion_nm == 0:
        return (copper,)
    try:
        return offset_region_chorded(copper, expansion_nm)
    except ValueError as exc:
        raise PcbResolvedInputError(
            "mask_pad_geometry_pending", f"{affected_ref}: {exc}"
        ) from exc


def _expanded_pad_mask_geometry(
    geometry: GeomDisk2D
    | GeomRectangle2D
    | GeomCapsule2D
    | GeomRoundedRectangle2D
    | GeomChamferedRectangle2D,
    land: ResolvedPadLandInput,
    expansion_source_units: int,
    affected_ref: str,
) -> (
    GeomDisk2D
    | GeomRectangle2D
    | GeomCapsule2D
    | GeomRoundedRectangle2D
    | GeomChamferedRectangle2D
):
    width = land.width_source_units.selected_value + 2 * expansion_source_units
    height = land.height_source_units.selected_value + 2 * expansion_source_units
    if width <= 0 or height <= 0:
        raise _ClosedOpeningError(
            f"{affected_ref} mask opening has nonpositive dimensions"
        )
    if isinstance(geometry, GeomDisk2D):
        return GeomDisk2D(
            center=geometry.center,
            radius=_diameter_radius_nm(width),
        )
    if isinstance(geometry, GeomCapsule2D):
        width_nm = _positive_dimension_nm(width)
        height_nm = _positive_dimension_nm(height)
        return GeomCapsule2D(
            center=geometry.center,
            length=max(width_nm, height_nm),
            width=min(width_nm, height_nm),
        )
    if isinstance(geometry, GeomChamferedRectangle2D):
        if land.shape_code.selected_value != 3:
            raise PcbResolvedInputError(
                "mask_pad_geometry_pending",
                f"{affected_ref} has an unsupported planar pad land shape",
            )
        return _octagonal_pad_geometry(width, height)
    if isinstance(geometry, GeomRoundedRectangle2D):
        # Altium adds the expansion to the corner radius and stops at a sharp
        # corner; the land's radius is under half its short side, so the
        # expanded one is too.
        radius = geometry.radius + pcb_internal_to_nm(expansion_source_units)
        width_nm = _positive_dimension_nm(width)
        height_nm = _positive_dimension_nm(height)
        if radius <= 0:
            return GeomRectangle2D(
                center=geometry.center, width=width_nm, height=height_nm
            )
        return GeomRoundedRectangle2D(
            center=geometry.center,
            width=width_nm,
            height=height_nm,
            radius=radius,
        )
    return GeomRectangle2D(
        center=geometry.center,
        width=_positive_dimension_nm(width),
        height=_positive_dimension_nm(height),
    )


def _single_layer_pad_without_size(
    pad: AltiumPcbPad, land: ResolvedPadLandInput
) -> bool:
    return (
        pad.layer != PcbLayer.MULTI_LAYER.value
        and land.width_source_units.selected_value == 0
        and land.height_source_units.selected_value == 0
    )


def _land_has_zero_dimension(land: ResolvedPadLandInput) -> bool:
    return (
        land.width_source_units.selected_value <= 0
        or land.height_source_units.selected_value <= 0
    )


def _zero_land_mask_geometry(
    land: ResolvedPadLandInput, expansion_source_units: int, affected_ref: str
) -> tuple[
    GeomDisk2D | GeomRectangle2D | GeomCapsule2D | GeomChamferedRectangle2D,
    GeomAffine2D,
]:
    """Mask opening of a land with no width or height: the land expanded.

    Altium opens a pad with no land on that side, or a copper-free drill pad,
    as twice its expansion across: a disk for a round land, a square for a
    rectangular one. With no expansion it opens nothing.
    """

    shape = land.shape_code.selected_value
    width = land.width_source_units.selected_value + 2 * expansion_source_units
    height = land.height_source_units.selected_value + 2 * expansion_source_units
    if width <= 0 or height <= 0:
        raise _ClosedOpeningError(
            f"{affected_ref} mask opening has nonpositive dimensions"
        )
    angle = land.rotation_degrees.selected_value
    turned = shape not in (2, 3) and height > width
    center = Coordinate2D(
        pcb_internal_to_nm(land.center_x_source_units.selected_value),
        pcb_internal_to_nm(land.center_y_source_units.selected_value),
    )
    opening = _zero_land_mask_shape(shape, width, height)
    if isinstance(opening, GeomDisk2D):
        # A disk is stated at its centre, with no placement, as every disk.
        return GeomDisk2D(center=center, radius=opening.radius), GeomAffine2D.identity()
    return opening, _turned_affine(center, angle, turned=turned)


def _zero_land_mask_shape(
    shape: int, width: int, height: int
) -> GeomDisk2D | GeomRectangle2D | GeomCapsule2D | GeomChamferedRectangle2D:
    center = Coordinate2D(0, 0)
    if shape == 2:
        return GeomRectangle2D(
            center=center,
            width=_positive_dimension_nm(width),
            height=_positive_dimension_nm(height),
        )
    if shape == 3:
        return _octagonal_pad_geometry(width, height)
    if width == height:
        return GeomDisk2D(center=center, radius=_diameter_radius_nm(width))
    return GeomCapsule2D(
        center=center,
        length=_positive_dimension_nm(max(width, height)),
        width=_positive_dimension_nm(min(width, height)),
    )


def _hole_edge_mask_geometry(
    pad: AltiumPcbPad, expansion_source_units: int, affected_ref: str
) -> tuple[GeomDisk2D | GeomRectangle2D | GeomCapsule2D, GeomAffine2D]:
    """Mask opening of a Manual expansion measured from the hole edge.

    Altium opens the hole's own shape, expanded: a disk for a round hole even
    under a square land, a rectangle for a rectangular hole and a rounded slot
    for a slot.
    """

    hole, source_to_board = _pad_hole_geometry(pad)
    grow = pcb_internal_to_nm(expansion_source_units)
    if isinstance(hole, GeomDisk2D):
        opening: GeomDisk2D | GeomRectangle2D | GeomCapsule2D = GeomDisk2D(
            center=hole.center, radius=hole.radius + grow
        )
        smallest = opening.radius
    elif isinstance(hole, GeomRectangle2D):
        opening = GeomRectangle2D(
            center=hole.center,
            width=hole.width + 2 * grow,
            height=hole.height + 2 * grow,
        )
        smallest = min(opening.width, opening.height)
    else:
        opening = GeomCapsule2D(
            center=hole.center,
            length=hole.length + 2 * grow,
            width=hole.width + 2 * grow,
        )
        smallest = opening.width
    if smallest <= 0:
        raise _ClosedOpeningError(
            f"{affected_ref} mask opening has nonpositive dimensions"
        )
    return opening, source_to_board


def _stack_has_internal_plane(stack: PcbLayerContext) -> bool:
    return any(
        layer.key and layer.ref.family == PcbLayerFamily.INTERNAL_PLANE
        for layer in stack.layers
    )


def _tented_pad_note(
    pad: AltiumPcbPad,
    selector: LayerSelection,
    footprint_sources: frozenset[int] | None,
) -> tuple[PcbFabDiagnostic, ...]:
    """A board pad's tented side opens nothing: an info ``tented``, as in the
    Rust view. A library footprint's side is left out by its own layers."""

    if footprint_sources is not None:
        return ()
    return (
        _info_diagnostic(
            "tented",
            "The mask covers the tented pad; it opens nothing.",
            selector.layer_ref,
            pad,
        ),
    )


def _ordinary_pad_mask_side_omitted(
    pad: AltiumPcbPad,
    side: ResolvedSolderMaskSideInput,
    footprint_sources: frozenset[int] | None,
) -> bool:
    if footprint_sources is None:
        return side.tented.selected_value
    layer = PcbLayer.TOP_SOLDER if side.side == "top" else PcbLayer.BOTTOM_SOLDER
    return not pad._should_render_on_layer(layer)


# A full-stack pad's surface rows (flags 0x0103): codes 10 and 11 are the
# Top and Bottom Solder rows (V7 layers 0x0103000A and 0x0103000B).
_FULL_STACK_SURFACE_FLAGS = 0x0103
_FULL_STACK_SOLDER_CODES = {"top": 10, "bottom": 11}


def _full_stack_solder_row_closes(
    pad: AltiumPcbPad, side: Literal["top", "bottom"]
) -> bool:
    """Whether a full-stack pad's saved solder row on ``side`` closes its mask.

    A solder row with a shape opens nothing, and one with no shape leaves the
    pad's own opening: Altium Designer draws a SCREW pad whose solder rows are
    Rounded 68 mil with no opening on either side, and with no shape draws the
    pad's own opening. The last row naming the layer applies.
    """

    if pad.pad_mode != 2:
        return False
    code = _FULL_STACK_SOLDER_CODES[side]
    rows = [
        row
        for row in pad.full_stack_layer_entries
        if row[1] == _FULL_STACK_SURFACE_FLAGS and row[0] == code
    ]
    return bool(rows) and rows[-1][2] != 0


# Codes 8 and 9 are the Top and Bottom Paste rows (V7 layers 0x01030008 and
# 0x01030009).
_FULL_STACK_PASTE_CODES = {"top": 8, "bottom": 9}


def _paste_row_closes(pad: AltiumPcbPad, side: Literal["top", "bottom"]) -> bool:
    """Whether a pad's saved paste row on ``side`` closes its paste.

    A paste row with a shape and a size opens no paste, whatever the pad's
    mode; one with no shape or no size leaves the pad's own paste. Altium
    Designer pasted nothing for six surface pads whose rows are rounded, round
    or rectangular and sized (Rule, Manual +2 mil and disabled paste alike),
    and pasted its shapeless sized row's pad as its own land. The last row
    naming the layer applies.
    """

    code = _FULL_STACK_PASTE_CODES[side]
    rows = [
        row
        for row in pad.full_stack_layer_entries
        if row[1] == _FULL_STACK_SURFACE_FLAGS and row[0] == code
    ]
    return bool(rows) and rows[-1][2] != 0 and (rows[-1][3] != 0 or rows[-1][4] != 0)


def _pad_mask_semantics_pending(
    resolved: ResolvedSolderMaskInput, footprint_sources: frozenset[int] | None
) -> bool:
    return resolved.mode.selected_value == "none" and footprint_sources is None


def _cached_pad_mask_decision(
    pad: AltiumPcbPad,
    pcbdoc: AltiumPcbDoc,
    ordinal: int,
    decisions: dict[int, _MaskDecision],
    *,
    footprint_sources: frozenset[int] | None = None,
) -> _MaskDecision:
    source_key = id(pad)
    cached = decisions.get(source_key)
    if cached is not None:
        return cached
    if footprint_sources is not None:
        _require_footprint_pad_source(pad, footprint_sources)
        decision = _resolve_pad_solder_mask_for_footprint_view(
            pad, affected_ref=f"pad.{ordinal}.solder_mask"
        )
        decisions[source_key] = decision
        return decision
    decision = resolve_pad_solder_mask_for_view(
        pad,
        pcbdoc.rules,
        affected_ref=f"pad.{ordinal}.solder_mask",
        ownership=_rule_ownership(pad, pcbdoc),
    )
    decisions[source_key] = decision
    return decision


def _via_mask_openings(
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    selector: LayerSelection,
    decisions: dict[int, _MaskDecision],
    *,
    footprint_sources: frozenset[int] | None = None,
    plane_cut: Callable[[AltiumPcbVia, PcbLayerRef], int] | None = None,
    backdrill_start_lands: BackdrillStartLands = "draw",
    span_of: _SpanOf | None = None,
) -> tuple[tuple[MaskOpening, ...], tuple[PcbFabDiagnostic, ...]]:
    side = "top" if selector.layer_ref.legacy_layer is PcbLayer.TOP_SOLDER else "bottom"
    copper_ref = PcbLayerRef.top() if side == "top" else PcbLayerRef.bottom()
    copper_selector = replace(selector, layer_ref=copper_ref)
    copper_layer, diagnostic = _select_copper_layer(stack, copper_selector)
    if copper_layer is None:
        assert diagnostic is not None
        return (), (
            PcbFabDiagnostic(
                code=diagnostic.code,
                severity="error",
                message=diagnostic.message,
                layer_ref=selector.layer_ref,
            ),
        )
    items: list[MaskOpening] = []
    diagnostics: list[PcbFabDiagnostic] = []
    # On a board of one stack its outer copper on this side is the face a via
    # must reach, even where the stack leaves the board's own outer copper
    # out.
    face_copper = _one_stack_outer_copper(stack, side) or copper_layer
    unlisted = _solder_mask_unlisted(stack, selector.layer_ref)
    for ordinal, via in enumerate(pcbdoc.vias):
        item, warnings = _try_via_mask_opening(
            via,
            ordinal,
            pcbdoc,
            stack,
            face_copper,
            selector,
            side,
            decisions,
            footprint_sources=footprint_sources,
            unlisted=unlisted,
            plane_cut=plane_cut,
            backdrill_start_lands=backdrill_start_lands,
            span_of=span_of,
        )
        diagnostics.extend(warnings)
        if item is not None:
            items.append(item)
    return tuple(items), tuple(diagnostics)


def _solder_mask_unlisted(stack: PcbLayerContext, mask_ref: PcbLayerRef) -> bool:
    """Whether the board's one saved substack does not list ``mask_ref``: the
    fixed mask stands in for pads, and Altium opens no via on it. A
    legacy board (no saved stack rows, no substack here) has Altium's
    default stack, which lists both masks."""

    substacks = active_substacks(stack)
    if len(substacks) != 1:
        return False
    return all(layer.ref != mask_ref for layer in substack_layers(stack, substacks[0]))


@dataclass(frozen=True, slots=True)
class _UnlistedMaskFace:
    """A via's substack face that lists no solder mask, and its copper."""

    copper: PcbContextLayer


def _via_face_copper(
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    via: AltiumPcbVia,
    side: Literal["top", "bottom"],
    board_face: PcbContextLayer,
    surface_ref: PcbLayerRef,
) -> PcbContextLayer | _UnlistedMaskFace | None:
    """The copper whose land a via's opening on ``surface_ref`` takes. On a
    board of several substacks the substack at the via's centre decides, as
    Rust's view does: its outer copper on that side, when it lists
    ``surface_ref`` as that face's solder mask; the opening goes on that
    face's film, the main one or a numbered one (``_surface_films``). A face
    that lists no solder mask opens no via, as on a board of one stack, and
    is answered as such with its copper (``_UnlistedMaskFace``).
    ``board_face`` elsewhere."""

    if len(active_substacks(stack)) < 2:
        return board_face
    substack = stack.substack_at(via.x / 10_000, via.y / 10_000)
    if substack is None:
        return board_face
    face = PcbLayerFace.TOP if side == "top" else PcbLayerFace.BOTTOM
    surfaces = stack.surface_layers(substack, face)
    if surfaces.copper is None:
        return None
    if (
        surfaces.solder_mask is not None
        and stack.layer(surfaces.solder_mask).ref != surface_ref
    ):
        return None
    face_ref = stack.layer(surfaces.copper).ref
    if face_ref == board_face.ref:
        copper = board_face
    else:
        copper, _ = _select_copper_layer(stack, LayerSelection(layer_ref=face_ref))
    if copper is None or surfaces.solder_mask is not None:
        return copper
    return _UnlistedMaskFace(copper)


def _via_mask_face(
    via: AltiumPcbVia,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    face: tuple[PcbContextLayer, PcbLayerRef],
    side: Literal["top", "bottom"],
    span_of: _SpanOf | None,
) -> tuple[PcbContextLayer, bool] | None:
    """The copper of the face a via opens ``face``'s mask on, and whether
    its substack lists no solder mask there (``_via_face_copper``); None
    where the via opens nothing on that mask or does not reach the face."""

    board_face, surface_ref = face
    found = _via_face_copper(pcbdoc, stack, via, side, board_face, surface_ref)
    if found is None:
        return None
    unlisted = isinstance(found, _UnlistedMaskFace)
    copper = found.copper if isinstance(found, _UnlistedMaskFace) else found
    span = (span_of or resolve_via_copper_span)(via, stack)
    if not any(layer.ref == copper.ref for layer in span):
        return None
    return copper, unlisted


def _via_mask_unlisted(layer_ref: PcbLayerRef, via: AltiumPcbVia) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code="via_mask_unlisted",
        severity="info",
        message=(
            "The board's stack lists no solder mask on this face; "
            "Altium opens no via there."
        ),
        layer_ref=layer_ref,
        source_object=via,
    )


def _try_via_mask_opening(
    via: AltiumPcbVia,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    copper_layer: PcbContextLayer,
    selector: LayerSelection,
    side: Literal["top", "bottom"],
    decisions: dict[int, _MaskDecision],
    *,
    footprint_sources: frozenset[int] | None = None,
    unlisted: bool = False,
    plane_cut: Callable[[AltiumPcbVia, PcbLayerRef], int] | None = None,
    backdrill_start_lands: BackdrillStartLands = "draw",
    span_of: _SpanOf | None = None,
) -> tuple[MaskOpening | None, tuple[PcbFabDiagnostic, ...]]:
    try:
        face = _via_mask_face(
            via, pcbdoc, stack, (copper_layer, selector.layer_ref), side, span_of
        )
        if face is None:
            return None, ()
        copper_layer, face_unlisted = face
        if unlisted or face_unlisted:
            return None, (_via_mask_unlisted(selector.layer_ref, via),)
        if resolve_via_land_for_layer(via, copper_layer, stack, span_of) is None or (
            footprint_sources is None
            and _backdrilled_away(via, copper_layer, pcbdoc, backdrill_start_lands)
        ):
            # A via with no land on its face opens no mask there: its land
            # removed or taken by a back drill.
            return None, (
                PcbFabDiagnostic(
                    code="via_land_absent_closes_mask",
                    severity="info",
                    message="The via has no land on this face, so it opens no mask.",
                    layer_ref=selector.layer_ref,
                    source_object=via,
                ),
            )
        return _one_via_mask_opening(
            via,
            ordinal,
            pcbdoc,
            stack,
            copper_layer,
            selector,
            side,
            decisions,
            footprint_sources=footprint_sources,
            plane_cut=plane_cut,
            span_of=span_of,
        )
    except (PcbResolvedInputError, ValueError) as exc:
        code = (
            exc.code
            if isinstance(exc, PcbResolvedInputError)
            else "invalid_mask_geometry"
        )
        return None, _opening_failure_diagnostics(code, selector.layer_ref, via, exc)


def _one_via_mask_opening(
    via: AltiumPcbVia,
    ordinal: int,
    pcbdoc: AltiumPcbDoc,
    stack: PcbLayerContext,
    copper_layer: PcbContextLayer,
    selector: LayerSelection,
    side: Literal["top", "bottom"],
    decisions: dict[int, _MaskDecision],
    *,
    footprint_sources: frozenset[int] | None = None,
    plane_cut: Callable[[AltiumPcbVia, PcbLayerRef], int] | None = None,
    span_of: _SpanOf | None = None,
) -> tuple[MaskOpening | None, tuple[PcbFabDiagnostic, ...]]:
    affected_ref = f"via.{ordinal}.{selector.layer_ref.token.lower()}"
    resolved, winner, resolution_diagnostics = _cached_via_mask_decision(
        via, pcbdoc, ordinal, decisions
    )
    selected_side = resolved.top if side == "top" else resolved.bottom
    warnings = tuple(
        PcbFabDiagnostic(
            code=item.code,
            severity=item.severity,
            message=item.message,
            layer_ref=selector.layer_ref,
            source_object=via,
        )
        for item in resolution_diagnostics
    )
    if selected_side.tented.selected_value:
        return None, (
            *warnings,
            _info_diagnostic(
                "tented",
                "The mask covers the tented via; it opens nothing.",
                selector.layer_ref,
                via,
            ),
        )
    _require_supported_via_mask(resolved, affected_ref)
    warnings += _rule_hole_edge_warnings(resolved, selector.layer_ref, via)
    diameter = (
        _via_mask_base_diameter(
            via, resolved, copper_layer, stack, affected_ref, plane_cut, span_of
        )
        + 2 * selected_side.expansion_source_units.selected_value
    )
    if diameter <= 0 and _is_plane_layer(copper_layer):
        # A direct-connected via over a plane face with no expansion: Altium
        # plots nothing of no size.
        return None, warnings
    if diameter <= 0:
        raise _ClosedOpeningError(
            f"{affected_ref} mask opening has nonpositive diameter"
        )
    net, component, relationship_error = _source_relationships(
        via,
        pcbdoc,
        selector.layer_ref,
        footprint_sources=footprint_sources,
    )
    if relationship_error is not None:
        raise PcbResolvedInputError(relationship_error.code, relationship_error.message)
    center = _geom_point(via.x, via.y)
    return (
        MaskOpening(
            id=f"mask_opening.via.{ordinal}.{selector.layer_ref.token.lower()}",
            ordinal=ordinal,
            layer_ref=selector.layer_ref,
            geometry=GeomDisk2D(
                center=Coordinate2D(center.x, center.y),
                radius=_diameter_radius_nm(diameter),
            ),
            source_object=via,
            net=net,
            component=component,
            winning_rule=winner,
        ),
        warnings,
    )


def _cached_via_mask_decision(
    via: AltiumPcbVia,
    pcbdoc: AltiumPcbDoc,
    ordinal: int,
    decisions: dict[int, _MaskDecision],
) -> _MaskDecision:
    source_key = id(via)
    cached = decisions.get(source_key)
    if cached is not None:
        return cached
    decision = resolve_via_solder_mask_for_view(
        via,
        pcbdoc.rules,
        affected_ref=f"via.{ordinal}.solder_mask",
        ownership=_rule_ownership(via, pcbdoc),
    )
    decisions[source_key] = decision
    return decision


def _require_supported_via_mask(
    resolved: ResolvedSolderMaskInput,
    affected_ref: str,
) -> None:
    if resolved.mode.selected_value == "none":
        raise PcbResolvedInputError(
            "unsupported_mask_mode_none",
            f"{affected_ref} has unproved exposed-via mask mode none",
        )


def _via_mask_base_diameter(
    via: AltiumPcbVia,
    resolved: ResolvedSolderMaskInput,
    copper_layer: PcbContextLayer,
    stack: PcbLayerContext,
    affected_ref: str,
    plane_cut: Callable[[AltiumPcbVia, PcbLayerRef], int] | None = None,
    span_of: _SpanOf | None = None,
) -> int:
    """A via's size on its face copper, which its mask opening grows by
    twice the expansion, as Altium's Gerber via plot sizes it: its hole from
    the hole edge; its
    plane cut where the face copper is an internal plane (``plane_cut``: the antipad,
    the thermal relief's outer edge, nothing when direct); else its land there."""

    if _mask_from_hole_edge(resolved):
        return int(via.hole_size)
    if _is_plane_layer(copper_layer) and plane_cut is not None:
        return plane_cut(via, copper_layer.ref)
    land = resolve_via_land_for_layer(via, copper_layer, stack, span_of)
    if land is None:
        raise PcbResolvedInputError(
            "missing_outer_via_land",
            f"{affected_ref} has no accepted outer copper land",
        )
    return land.diameter_source_units.selected_value


def _select_graphical_layer(
    stack: PcbLayerContext, selector: LayerSelection
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    if selector.layer_ref.legacy_layer in {
        PcbLayer.TOP_OVERLAY,
        PcbLayer.BOTTOM_OVERLAY,
    }:
        return _select_legend_layer(stack, selector)
    if selector.layer_ref == PcbLayerRef.from_legacy(PcbLayer.KEEPOUT):
        return _select_keepout_graphical_layer(stack, selector)
    if selector.layer_ref.legacy_layer in DRILL_LAYER_NAMES:
        return _select_drill_graphical_layer(selector)
    return _select_mechanical_graphical_layer(stack, selector)


# Altium's fixed names of the drill guide and drill drawing layers, which no
# layer stack row lists (Altium's layer partition names); `.Layer_Name`
# on them writes these.
DRILL_LAYER_NAMES: Mapping[PcbLayer, str] = {
    PcbLayer.DRILL_GUIDE: "Drill Guide",
    PcbLayer.DRILL_DRAWING: "Drill Drawing",
}


def _select_drill_graphical_layer(
    selector: LayerSelection,
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    """The drill guide or drill drawing layer: primitives placed on it are
    artwork of every drill pair's guide or drawing film, as on a mechanical
    layer. No layer stack row lists
    it; it takes Altium's fixed
    name."""

    if (
        selector.source_stackup_ref is not None
        or selector.board_region_stack_ref is not None
    ):
        return None, _layer_diagnostic(
            "graphical_context_resolution_pending",
            selector,
            "Drill layers have no physical context membership.",
        )
    ref = selector.layer_ref
    assert ref.legacy_layer is not None
    kind = (
        PcbLayerKind.DRILL_GUIDE
        if ref.legacy_layer is PcbLayer.DRILL_GUIDE
        else PcbLayerKind.DRILL_DRAWING
    )
    return PcbContextLayer(
        id=-1,
        ref=ref,
        kind=kind,
        name=DRILL_LAYER_NAMES[ref.legacy_layer],
        key=f"L{ref.legacy_layer_id}",
        token=ref.token,
        order=2**31 - 1,
        side=None,
        physical=False,
    ), None


def _select_mechanical_graphical_layer(
    stack: PcbLayerContext, selector: LayerSelection
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    if selector.layer_ref.family is not PcbLayerFamily.MECHANICAL:
        return None, _layer_diagnostic(
            "not_graphical_layer",
            selector,
            "Graphical artwork needs overlay or mechanical.",
        )
    if (
        selector.source_stackup_ref is not None
        or selector.board_region_stack_ref is not None
    ):
        return None, _layer_diagnostic(
            "graphical_context_resolution_pending",
            selector,
            "Mechanical registry rows have no proved physical context membership.",
        )
    layer_id = stack.resolve(selector.layer_ref).found
    layer = (
        stack.layer(layer_id)
        if layer_id is not None and stack.layer(layer_id).key
        else None
    )
    if layer is None:
        # Primitives on a mechanical layer the stack does not list are drawn
        # on that layer; the missing registry row is reported.
        return unregistered_mechanical_layer(selector.layer_ref), PcbFabDiagnostic(
            code=UNREGISTERED_MECHANICAL,
            severity="warning",
            message=f"Mechanical layer {selector.layer_ref.token!r} has no layer "
            "stack row; its primitives are drawn on it as saved.",
            layer_ref=selector.layer_ref,
        )
    if layer.kind not in {PcbLayerKind.MECHANICAL, PcbLayerKind.COVERLAY}:
        return None, _layer_diagnostic(
            "not_graphical_layer", selector, "Selected registry row is not mechanical."
        )
    return layer, None


def _select_keepout_graphical_layer(
    stack: PcbLayerContext, selector: LayerSelection
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    if (
        selector.source_stackup_ref is not None
        or selector.board_region_stack_ref is not None
    ):
        return None, _layer_diagnostic(
            "graphical_context_resolution_pending",
            selector,
            "Keepout registry rows have no proved physical context membership.",
        )
    layer_id = stack.resolve(selector.layer_ref).found
    layer = (
        stack.layer(layer_id)
        if layer_id is not None and stack.layer(layer_id).key
        else None
    )
    if layer is None:
        return None, _layer_diagnostic(
            "unresolved_layer",
            selector,
            f"Layer {selector.layer_ref.token!r} has 0 registry occurrences.",
        )
    if layer.kind is not PcbLayerKind.KEEP_OUT:
        return None, _layer_diagnostic(
            "not_graphical_layer",
            selector,
            "Selected Keepout row has conflicting family.",
        )
    return layer, None


def _select_copper_layer(
    stack: PcbLayerContext,
    selector: LayerSelection,
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    candidates, diagnostic = _candidate_layers(stack, selector)
    if diagnostic is not None:
        return None, diagnostic
    return _select_exact_copper_layer(candidates, selector)


def _select_solder_mask_layer(
    stack: PcbLayerContext,
    selector: LayerSelection,
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    if selector.layer_ref.legacy_layer not in {
        PcbLayer.TOP_SOLDER,
        PcbLayer.BOTTOM_SOLDER,
    }:
        return None, _layer_diagnostic(
            "not_solder_mask_layer",
            selector,
            "Solder-mask openings require Top Solder or Bottom Solder.",
        )
    candidates, diagnostic = _candidate_layers(stack, selector)
    if diagnostic is not None:
        return None, diagnostic
    matches = [layer for layer in candidates if layer.ref == selector.layer_ref]
    if not matches:
        return None, _layer_diagnostic(
            "unresolved_layer",
            selector,
            f"Layer {selector.layer_ref.token!r} is absent from the selected stack.",
        )
    if len(matches) != 1:
        return None, _layer_diagnostic(
            "ambiguous_layer_context",
            selector,
            f"Layer {selector.layer_ref.token!r} has {len(matches)} physical occurrences.",
        )
    if matches[0].kind is not PcbLayerKind.SOLDER_MASK:
        return None, _layer_diagnostic(
            "not_solder_mask_layer",
            selector,
            f"Layer {selector.layer_ref.token!r} is not physical solder mask.",
        )
    return matches[0], None


def _select_legend_layer(
    stack: PcbLayerContext,
    selector: LayerSelection,
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    if selector.layer_ref.legacy_layer not in {
        PcbLayer.TOP_OVERLAY,
        PcbLayer.BOTTOM_OVERLAY,
    }:
        return None, _layer_diagnostic(
            "not_legend_layer", selector, "Legend requires Top or Bottom Overlay."
        )
    candidates, diagnostic = _candidate_layers(stack, selector)
    if diagnostic is not None:
        return None, diagnostic
    matches = [layer for layer in candidates if layer.ref == selector.layer_ref]
    if len(matches) != 1 or matches[0].kind is not PcbLayerKind.OVERLAY:
        return None, _layer_diagnostic(
            "unresolved_legend_layer",
            selector,
            f"Layer {selector.layer_ref.token!r} has no unique overlay occurrence.",
        )
    return matches[0], None


def _select_paste_layer(
    stack: PcbLayerContext,
    selector: LayerSelection,
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    if selector.layer_ref.legacy_layer not in {
        PcbLayer.TOP_PASTE,
        PcbLayer.BOTTOM_PASTE,
    }:
        return None, _layer_diagnostic(
            "not_paste_layer",
            selector,
            "Paste openings require Top Paste or Bottom Paste.",
        )
    candidates, diagnostic = _candidate_layers(stack, selector)
    if diagnostic is not None:
        return None, diagnostic
    matches = [layer for layer in candidates if layer.ref == selector.layer_ref]
    if len(matches) != 1:
        code = "unresolved_layer" if not matches else "ambiguous_layer_context"
        return None, _layer_diagnostic(
            code,
            selector,
            f"Layer {selector.layer_ref.token!r} has {len(matches)} physical occurrences.",
        )
    if matches[0].kind is not PcbLayerKind.SOLDER_PASTE:
        return None, _layer_diagnostic(
            "not_paste_layer", selector, "Selected layer is not physical paste."
        )
    return matches[0], None


def _candidate_layers(
    stack: PcbLayerContext,
    selector: LayerSelection,
) -> tuple[tuple[PcbContextLayer, ...], PcbFabDiagnostic | None]:
    context_ref = selector.source_stackup_ref or selector.board_region_stack_ref
    if context_ref is None:
        return _unqualified_candidate_layers(stack, selector), None
    return _qualified_candidate_layers(stack, selector, context_ref)


def _first_substack_match(
    stack: PcbLayerContext,
    substacks: tuple[PcbContextSubstack, ...],
    layer_ref: PcbLayerRef,
) -> tuple[PcbContextLayer, ...]:
    ordered = sorted(
        substacks,
        key=lambda item: (0 if item.id == stack.primary else 1, item.id),
    )
    for substack in ordered:
        for layer in substack_layers(stack, substack):
            if layer.ref == layer_ref:
                return (layer,)
    return ()


def _unlisted_matching_layers(
    stack: PcbLayerContext,
    listed: tuple[PcbContextLayer, ...],
    layer_ref: PcbLayerRef,
    *,
    include_left_out: bool,
) -> tuple[PcbContextLayer, ...]:
    top, bottom = unlisted_surface_layers(stack, listed)
    extras = (
        (*top, *bottom, *left_out_copper_layers(stack, listed))
        if include_left_out
        else (*top, *bottom)
    )
    return tuple(layer for layer in extras if layer.ref == layer_ref)


def _unqualified_candidate_layers(
    stack: PcbLayerContext,
    selector: LayerSelection,
) -> tuple[PcbContextLayer, ...]:
    """The layer a selector names with no stack context: on a board of
    several substacks, its occurrence in the first substack that lists it
    (the board's primary substack comes first).

    Altium writes one Gerber per layer for the whole board, whichever board
    regions hold the layer: a layer that lies in two substacks has one file.
    A fixed surface layer that no substack lists stands in on its face, as
    on a board's one stack: Altium writes the overlays of a board whose
    substacks all leave them out (captured in 26.10.1.6).
    """

    substacks = active_substacks(stack)
    stack_rows = tuple(layer for layer in stack.layers if layer.key)
    found = (
        _first_substack_match(stack, substacks, selector.layer_ref)
        if substacks
        else stack_rows
    )
    if any(layer.ref == selector.layer_ref for layer in found):
        return found
    if len(substacks) > 1:
        listed = tuple(
            layer
            for substack in substacks
            for layer in substack_layers(stack, substack)
        )
        return _unlisted_matching_layers(
            stack, listed, selector.layer_ref, include_left_out=False
        )
    # A fixed surface layer the board's one stack does not list stands in on
    # its face, as the output walk lists it (unlisted_surface_layers), and a
    # copper layer it leaves out keeps its film (left_out_copper_layers).
    listed = substack_layers(stack, substacks[0]) if substacks else stack_rows
    return found + _unlisted_matching_layers(
        stack, listed, selector.layer_ref, include_left_out=True
    )


def _qualified_candidate_layers(
    stack: PcbLayerContext,
    selector: LayerSelection,
    context_ref: str,
) -> tuple[tuple[PcbContextLayer, ...], PcbFabDiagnostic | None]:
    substacks = active_substacks(stack)
    contexts = tuple(
        substack for substack in substacks if substack.source_ref == context_ref
    )
    if len(contexts) == 1:
        if len(substacks) == 1:
            # The board's one stack: its occurrences include the fixed
            # surface layers standing in and the copper it leaves out, as
            # the output walk lists them.
            return _unqualified_candidate_layers(stack, selector), None
        layers = substack_layers(stack, contexts[0])
        if not any(
            layer.ref == selector.layer_ref
            for substack in substacks
            for layer in substack_layers(stack, substack)
        ):
            # A fixed surface layer no substack lists stands in, whichever
            # context names it; the output walk lists it once, on its first
            # substack (walk_manufacturing_output_layers).
            return _unqualified_candidate_layers(stack, selector), None
        return layers, None
    return (), _layer_diagnostic(
        "unresolved_layer_context" if not contexts else "ambiguous_layer_context",
        selector,
        f"Layer context {context_ref!r} resolved to {len(contexts)} substacks.",
    )


def _select_exact_copper_layer(
    candidates: tuple[PcbContextLayer, ...],
    selector: LayerSelection,
) -> tuple[PcbContextLayer | None, PcbFabDiagnostic | None]:
    matches = [layer for layer in candidates if layer.ref == selector.layer_ref]
    if not matches:
        return None, _layer_diagnostic(
            "unresolved_layer",
            selector,
            f"Layer {selector.layer_ref.token!r} is absent from the selected stack.",
        )
    if len(matches) > 1:
        return None, _layer_diagnostic(
            "ambiguous_layer_context",
            selector,
            f"Layer {selector.layer_ref.token!r} has {len(matches)} physical occurrences; "
            "select an exact stack context.",
        )
    layer = matches[0]
    if not layer.kind.is_copper:
        return None, _layer_diagnostic(
            "not_copper_layer",
            selector,
            f"Layer {selector.layer_ref.token!r} is {layer.kind.value}, not copper.",
        )
    return layer, None


def _saved_layer_name(board: object, legacy_layer_id: int) -> str | None:
    """The name a board saves for a legacy layer (its LAYER<n>NAME), if any."""

    raw = getattr(board, "raw_record", None) or {}
    name = str(raw.get(f"LAYER{legacy_layer_id}NAME", "") or "").strip()
    return name or None


def _layer_diagnostic(
    code: str,
    selector: LayerSelection,
    message: str,
) -> PcbFabDiagnostic:
    return PcbFabDiagnostic(
        code=code,
        severity="error",
        message=message,
        layer_ref=selector.layer_ref,
    )


__all__ = (
    "DrawnHole",
    "DrawnHoleGeometry",
    "DrawnItem",
    "DrawnItemGeometry",
    "DrawnItemKind",
    "BackdrillStartLands",
    "KeepoutTexts",
    "MaskShapesWithoutRegion",
    "MaskOpening",
    "PasteOpening",
    "Drawn",
    "PcbFabDiagnostic",
    "PcbFabQueryError",
    "PcbFabView",
    "PcbProfile",
    "ProfileContour",
)
