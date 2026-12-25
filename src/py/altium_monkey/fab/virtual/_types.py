"""Types, metadata, and options for board-derived FabView virtual layers.

Virtual layers are computed on demand from a ``FabView``'s existing answers
(``profile()``, ``components()``, ``holes()``, ``bodies()``, ``models()``, and
copper layers) and can be consumed by any output backend: Gerber, SVG,
IPC-2581, or ``pcb-svg``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import math
from typing import Literal, Protocol, cast

from msgspec import UNSET

from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedArea,
    PlacedCapsule,
    PlacedDisk,
    PlacedItem,
    PlacedLand,
    PlacedLayer,
    PlacedOutline,
    PlacedPiece,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
)
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabDiagnostic,
    FabItemKind,
    FabLand,
    FabLayerItems,
    FabStroke,
)
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAnnulus2D,
    GeomDisk2D,
    GeomPath2D,
    GeomPathSegment2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRing2D,
    GeomSweptPath2D,
)

from ._visibility import ComponentVisibilityPolicy

VirtualFontMode = Literal["stroke", "truetype"]
VirtualStrokeFont = Literal["sans_serif", "serif", "default"]
CutoutScope = Literal["interior", "all"]
VirtualColorMode = Literal["monochrome", "shaded"]
DiodeColorMode = VirtualColorMode
Pin1Style = Literal["dot", "square", "pad", "pin_label"]
PadLabelOrientation = Literal["pad", "orthogonal", "upright"]
VirtualDnpMode = Literal["omit", "crossout"]
VirtualParameterSource = Literal["pcb_then_schematic", "pcb_only"]
ResistorStyle = Literal["zigzag", "box"]
DiodeType = Literal["normal", "led", "schottky", "zener", "tvs", "bidirectional_tvs"]
AssemblyOutlineDetail = Literal["simple", "detail", "bounding_box"]
VirtualBasicVisibilityMode = Literal["all", "explicit"]
VirtualPolarityVisibilityMode = Literal["all", "polarized_only", "explicit"]
VirtualVisibilityMode = Literal["all", "polarized_only", "explicit"]


@dataclass(frozen=True, slots=True)
class VirtualLayerSpec:
    """Identity, default Gerber extension, Gerber X2/report role, side, and
    default SVG colour of a virtual FabView layer."""

    key: str
    name: str
    role: str
    side: str
    default_extension: str
    default_colour: str


VIRTUAL_LAYER_SPECS: dict[str, VirtualLayerSpec] = {
    spec.key: spec
    for spec in (
        VirtualLayerSpec(
            key="CUTOUTS",
            name="Board Cutouts",
            role="cutouts",
            side="board",
            default_extension="GCU",
            default_colour="#D71920",
        ),
        VirtualLayerSpec(
            key="PIN1_TOP",
            name="Top Pin 1 Markers",
            role="pin1",
            side="top",
            default_extension="GP1T",
            default_colour="#1479CC",
        ),
        VirtualLayerSpec(
            key="PIN1_BOTTOM",
            name="Bottom Pin 1 Markers",
            role="pin1",
            side="bottom",
            default_extension="GP1B",
            default_colour="#1479CC",
        ),
        VirtualLayerSpec(
            key="DIODES_TOP",
            name="Top Diode Orientation",
            role="diodes",
            side="top",
            default_extension="GDT",
            default_colour="#E67E22",
        ),
        VirtualLayerSpec(
            key="DIODES_BOTTOM",
            name="Bottom Diode Orientation",
            role="diodes",
            side="bottom",
            default_extension="GDB",
            default_colour="#E67E22",
        ),
        VirtualLayerSpec(
            key="CAPACITORS_TOP",
            name="Top Capacitors",
            role="capacitors",
            side="top",
            default_extension="GCT",
            default_colour="#0D9488",
        ),
        VirtualLayerSpec(
            key="CAPACITORS_BOTTOM",
            name="Bottom Capacitors",
            role="capacitors",
            side="bottom",
            default_extension="GCB",
            default_colour="#0D9488",
        ),
        VirtualLayerSpec(
            key="INDUCTORS_TOP",
            name="Top Inductors",
            role="inductors",
            side="top",
            default_extension="GLT",
            default_colour="#7C3AED",
        ),
        VirtualLayerSpec(
            key="INDUCTORS_BOTTOM",
            name="Bottom Inductors",
            role="inductors",
            side="bottom",
            default_extension="GLB",
            default_colour="#7C3AED",
        ),
        VirtualLayerSpec(
            key="RESISTORS_TOP",
            name="Top Resistors",
            role="resistors",
            side="top",
            default_extension="GRT",
            default_colour="#059669",
        ),
        VirtualLayerSpec(
            key="RESISTORS_BOTTOM",
            name="Bottom Resistors",
            role="resistors",
            side="bottom",
            default_extension="GRB",
            default_colour="#059669",
        ),
        VirtualLayerSpec(
            key="ASSEMBLY_OUTLINES_TOP",
            name="Top Component Outlines",
            role="assembly_drawing",
            side="top",
            default_extension="GAT",
            default_colour="#1F2937",
        ),
        VirtualLayerSpec(
            key="ASSEMBLY_OUTLINES_BOTTOM",
            name="Bottom Component Outlines",
            role="assembly_drawing",
            side="bottom",
            default_extension="GAB",
            default_colour="#1F2937",
        ),
        VirtualLayerSpec(
            key="ASSEMBLY_DESIGNATORS_TOP",
            name="Top Component Designators",
            role="assembly_drawing",
            side="top",
            default_extension="GADT",
            default_colour="#111827",
        ),
        VirtualLayerSpec(
            key="ASSEMBLY_DESIGNATORS_BOTTOM",
            name="Bottom Component Designators",
            role="assembly_drawing",
            side="bottom",
            default_extension="GADB",
            default_colour="#111827",
        ),
        VirtualLayerSpec(
            key="PAD_LABELS_TOP",
            name="Top Pad Labels",
            role="pad_labels",
            side="top",
            default_extension="GPLT",
            default_colour="#C2410C",
        ),
        VirtualLayerSpec(
            key="PAD_LABELS_BOTTOM",
            name="Bottom Pad Labels",
            role="pad_labels",
            side="bottom",
            default_extension="GPLB",
            default_colour="#C2410C",
        ),
    )
}

VIRTUAL_LAYER_ALIASES: Mapping[str, str] = {
    "POLARITY_TOP": "PIN1_TOP",
    "POLARITY_BOTTOM": "PIN1_BOTTOM",
    "PIN_1_TOP": "PIN1_TOP",
    "PIN_1_BOTTOM": "PIN1_BOTTOM",
}

VIRTUAL_LAYER_KEYS: frozenset[str] = frozenset(VIRTUAL_LAYER_SPECS)

DEFAULT_VIRTUAL_EXTENSIONS: dict[str, str] = {
    key: spec.default_extension for key, spec in VIRTUAL_LAYER_SPECS.items()
}


def canonical_virtual_layer_key(key: str) -> str | None:
    """Resolve ``key`` (case-insensitive, including aliases) to a canonical virtual layer key."""
    normalized = key.strip().upper()
    if normalized in VIRTUAL_LAYER_SPECS:
        return normalized
    return VIRTUAL_LAYER_ALIASES.get(normalized)


def is_virtual_layer_key(key: str) -> bool:
    """Whether ``key`` names one of the on-demand virtual fab layers (or an alias)."""
    return canonical_virtual_layer_key(key) is not None


def virtual_layer_spec(key: str) -> VirtualLayerSpec:
    """Return the specification for ``key`` (case-insensitive, resolving aliases) or raise ValueError."""
    canonical = canonical_virtual_layer_key(key)
    if canonical is None:
        known = ", ".join(sorted(VIRTUAL_LAYER_SPECS))
        raise ValueError(f"unknown virtual layer key {key!r}; supported keys: {known}")
    return VIRTUAL_LAYER_SPECS[canonical]


@dataclass(frozen=True, slots=True)
class CutoutLayerOptions:
    """Options for the ``CUTOUTS`` virtual layer and optional ``.GM`` overlay."""

    scope: CutoutScope = "interior"
    hatch: bool = True
    hatch_angle_deg: float = 45.0
    hatch_pitch_mm: float = 1.0
    label: str = "CUTOUT"
    on_profile: bool = False
    outline_width_mm: float = 0.10
    hatch_line_width_mm: float = 0.075
    label_max_font_size_mm: float = 4.0
    label_fill_ratio: float = 0.72
    label_rotation_min_gain: float = 0.25
    color_mode: VirtualColorMode = "shaded"


@dataclass(frozen=True, slots=True)
class Pin1Override:
    """Per-component Pin 1 and polarity marker override."""

    enabled: bool | None = None
    pad: str | None = None
    style: Pin1Style | None = None
    knockout: bool | None = None
    symbol: str | None = None
    positive_pad: str | None = None
    negative_pad: str | None = None


@dataclass(frozen=True, slots=True)
class Pin1LayerOptions:
    """Options for ``PIN1_TOP`` and ``PIN1_BOTTOM``."""

    pad_parameter: str = "PIN1_PAD"
    exclude_designator_prefixes: tuple[str, ...] = ("R", "C", "L")
    exclude_two_pin_prefixes: tuple[str, ...] = ("X", "Y")
    diode_ak_labels: bool = True
    overrides: Mapping[str, Pin1Override] = field(default_factory=dict)
    style: Pin1Style = "dot"
    knockout: bool = False
    grid_pad_fill: bool = True
    dot_diameter_mm: float | None = None
    min_dot_diameter_mm: float = 0.40
    max_dot_diameter_mm: float = 0.90
    positive_parameter: str = "POSITIVE_PAD"
    negative_parameter: str = "NEGATIVE_PAD"
    cap_polarity_labels: bool = True
    inductor_polarity_markers: bool = True
    label_orientation: PadLabelOrientation = "pad"
    color_mode: VirtualColorMode = "shaded"
    visibility_mode: VirtualBasicVisibilityMode = "all"


@dataclass(frozen=True, slots=True)
class DiodeOverride:
    """Per-component diode polarity and style override."""

    enabled: bool | None = None
    cathode_pad: str | None = None
    anode_pad: str | None = None
    diode_type: str | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class DiodeLayerOptions:
    """Options for ``DIODES_TOP`` and ``DIODES_BOTTOM``."""

    cathode_parameter: str = "CATHODE_PAD"
    anode_parameter: str = "ANODE_PAD"
    type_parameter: str = "DIODE_TYPE"
    color_parameter: str = "DIODE_COLOR"
    default_cathode_pad: str = "2"
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("D", "LED")
    keywords: tuple[str, ...] = ("diode", "led", "schottky", "tvs", "zener", "1n")
    overrides: Mapping[str, DiodeOverride] = field(default_factory=dict)
    cathode_pad_names: tuple[str, ...] = ("K", "C", "CATHODE", "CAT", "-")
    visibility_mode: VirtualBasicVisibilityMode = "all"


def _resolve_polarity_visibility_mode(
    visibility_mode: VirtualPolarityVisibilityMode | None,
    include_non_polarized: bool,
) -> VirtualPolarityVisibilityMode:
    if visibility_mode is not None:
        return visibility_mode
    return "all" if include_non_polarized else "polarized_only"


@dataclass(frozen=True, slots=True)
class CapacitorOverride:
    """Per-component capacitor polarity and style override."""

    enabled: bool | None = None
    positive_pad: str | None = None
    negative_pad: str | None = None
    polarized: bool | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class CapacitorLayerOptions:
    """Options for ``CAPACITORS_TOP`` and ``CAPACITORS_BOTTOM``."""

    positive_parameter: str = "POSITIVE_PAD"
    negative_parameter: str = "NEGATIVE_PAD"
    type_parameter: str = "CAPACITOR_TYPE"
    color_parameter: str = "CAPACITOR_COLOR"
    default_positive_pad: str = "1"
    include_non_polarized: bool = False
    show_plus_sign: bool = True
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("C",)
    keywords: tuple[str, ...] = (
        "capacitor",
        "tantalum",
        "tant",
        "electrolytic",
        "elec",
        "supercap",
        "polymer",
    )
    overrides: Mapping[str, CapacitorOverride] = field(default_factory=dict)
    visibility_mode: VirtualPolarityVisibilityMode | None = None

    @property
    def effective_visibility_mode(self) -> VirtualPolarityVisibilityMode:
        return _resolve_polarity_visibility_mode(
            self.visibility_mode, self.include_non_polarized
        )


@dataclass(frozen=True, slots=True)
class InductorOverride:
    """Per-component inductor polarity and style override."""

    enabled: bool | None = None
    polarity_pad: str | None = None
    polarized: bool | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class InductorLayerOptions:
    """Options for ``INDUCTORS_TOP`` and ``INDUCTORS_BOTTOM``."""

    polarity_parameter: str = "INDUCTOR_POLARITY_PAD"
    pin1_fallback_parameter: str = "PIN1_PAD"
    type_parameter: str = "INDUCTOR_TYPE"
    color_parameter: str = "INDUCTOR_COLOR"
    include_non_polarized: bool = False
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("L", "FB", "IND")
    keywords: tuple[str, ...] = ("inductor", "choke", "ferrite", "coil")
    overrides: Mapping[str, InductorOverride] = field(default_factory=dict)
    visibility_mode: VirtualPolarityVisibilityMode | None = None

    @property
    def effective_visibility_mode(self) -> VirtualPolarityVisibilityMode:
        return _resolve_polarity_visibility_mode(
            self.visibility_mode, self.include_non_polarized
        )


@dataclass(frozen=True, slots=True)
class ResistorOverride:
    """Per-component resistor style and colour override."""

    enabled: bool | None = None
    style: ResistorStyle | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class ResistorLayerOptions:
    """Options for ``RESISTORS_TOP`` and ``RESISTORS_BOTTOM``."""

    style: ResistorStyle = "zigzag"
    style_parameter: str = "RESISTOR_STYLE"
    color_parameter: str = "RESISTOR_COLOR"
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("R",)
    keywords: tuple[str, ...] = (
        "resistor",
        "shunt",
        "thermistor",
        "ntc",
        "ptc",
        "varistor",
    )
    overrides: Mapping[str, ResistorOverride] = field(default_factory=dict)
    visibility_mode: VirtualBasicVisibilityMode = "all"


@dataclass(frozen=True, slots=True)
class AssemblyOutlineOverride:
    """Per-component assembly outline visibility and detail override."""

    enabled: bool | None = None
    detail: AssemblyOutlineDetail | None = None


@dataclass(frozen=True, slots=True)
class AssemblyOutlineLayerOptions:
    """Options for ``ASSEMBLY_OUTLINES_TOP`` and ``ASSEMBLY_OUTLINES_BOTTOM``."""

    detail: AssemblyOutlineDetail = "simple"
    stroke_width_mm: float = 0.12
    detail_stroke_width_mm: float = 0.08
    dnp_crossout_stroke_width_mm: float | None = None
    overrides: Mapping[str, AssemblyOutlineOverride] = field(default_factory=dict)
    visibility_mode: VirtualBasicVisibilityMode = "all"


@dataclass(frozen=True, slots=True)
class AssemblyDesignatorLayerOptions:
    """Options for ``ASSEMBLY_DESIGNATORS_TOP`` and ``ASSEMBLY_DESIGNATORS_BOTTOM``."""

    min_font_size_mm: float = 0.08
    max_font_size_mm: float = 2.40
    fill_ratio: float = 0.78
    oblique_min_aspect_ratio: float = 1.2
    overrides: Mapping[str, bool] = field(default_factory=dict)
    visibility_mode: VirtualBasicVisibilityMode = "all"


@dataclass(frozen=True, slots=True)
class PadLabelLayerOptions:
    """Options for ``PAD_LABELS_TOP`` and ``PAD_LABELS_BOTTOM``."""

    font_mode: VirtualFontMode = "stroke"
    stroke_font: VirtualStrokeFont = "sans_serif"
    font_family: str = "Arial"
    font_bold: bool = True
    orientation: PadLabelOrientation = "pad"
    knockout: bool = False
    fill_ratio: float = 0.70
    min_height_nm: float = 60_000.0
    max_height_nm: float = 2_000_000.0
    stroke_width_ratio: float = 0.14
    skip_empty_designators: bool = True
    skip_mechanical_pads: bool = False
    include_through_hole: bool = True
    visibility: ComponentVisibilityPolicy | None = None
    color_mode: VirtualColorMode = "shaded"
    overrides: Mapping[str, bool] = field(default_factory=dict)
    visibility_mode: VirtualBasicVisibilityMode = "all"


@dataclass(frozen=True, slots=True)
class HlrProjectedArc:
    """One Geometer HLR projected arc in local component-relative millimetres."""

    start: tuple[float, float]
    end: tuple[float, float]
    center: tuple[float, float]
    radius: float
    extent_rad: float
    ccw: bool
    full_circle: bool


@dataclass(frozen=True, slots=True)
class HlrProjectedGeometry:
    """Both outline (simple) and detail HLR linework for one STEP model pose."""

    outline_segments: tuple[tuple[tuple[float, float], tuple[float, float]], ...]
    outline_arcs: tuple[HlrProjectedArc, ...]
    detail_segments: tuple[tuple[tuple[float, float], tuple[float, float]], ...]
    detail_arcs: tuple[HlrProjectedArc, ...]


class AssemblyHlrCache(Protocol):
    """Persistent cache hook for Geometer STEP HLR projections."""

    def load(
        self,
        model_hash: str,
        side: Literal["top", "bottom"],
        pose_signature: tuple[float, ...],
    ) -> HlrProjectedGeometry | None: ...

    def store(
        self,
        model_hash: str,
        side: Literal["top", "bottom"],
        pose_signature: tuple[float, ...],
        geometry: HlrProjectedGeometry,
    ) -> None: ...


GeometerProgressCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class VirtualLayerOptions:
    """Shared virtual layer options consumed by Gerber, SVG, IPC-2581, and ``FabView``."""

    font_mode: VirtualFontMode = "stroke"
    stroke_font: VirtualStrokeFont = "sans_serif"
    font_family: str = "Arial"
    font_bold: bool = True
    dnp_mode: VirtualDnpMode = "omit"
    parameter_source: VirtualParameterSource = "pcb_then_schematic"
    visibility: ComponentVisibilityPolicy = field(
        default_factory=ComponentVisibilityPolicy
    )
    cutouts: CutoutLayerOptions = field(default_factory=CutoutLayerOptions)
    pin1: Pin1LayerOptions = field(default_factory=Pin1LayerOptions)
    diodes: DiodeLayerOptions = field(default_factory=DiodeLayerOptions)
    assembly_outlines: AssemblyOutlineLayerOptions = field(
        default_factory=AssemblyOutlineLayerOptions
    )
    assembly_designators: AssemblyDesignatorLayerOptions = field(
        default_factory=AssemblyDesignatorLayerOptions
    )
    hlr_cache: AssemblyHlrCache | None = field(default=None, repr=False, compare=False)
    progress: GeometerProgressCallback | None = field(
        default=None, repr=False, compare=False
    )
    capacitors: CapacitorLayerOptions = field(default_factory=CapacitorLayerOptions)
    inductors: InductorLayerOptions = field(default_factory=InductorLayerOptions)
    resistors: ResistorLayerOptions = field(default_factory=ResistorLayerOptions)
    pad_labels: PadLabelLayerOptions = field(default_factory=PadLabelLayerOptions)


@dataclass(frozen=True, slots=True)
class VirtualItemStyle:
    """Per-item SVG paint metadata used when a virtual layer renders in shaded mode.

    Gerber lowering ignores this style metadata and renders pure monochrome
    geometry from ``VirtualLayerResult.placed``.
    """

    fill: str | None = None
    stroke: str | None = None
    halo_color: str | None = None
    halo_width_nm: float | None = None
    opacity: float | None = None
    dash_array_nm: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class VirtualLayerResult:
    """Resolved placed geometry and optional SVG styling of one virtual layer."""

    key: str
    layer: PlacedLayer
    placed: tuple[PlacedItem, ...] = ()
    styles: Mapping[str, VirtualItemStyle] = field(default_factory=dict)
    color_mode: VirtualColorMode = "monochrome"
    owners: Mapping[str, str] = field(default_factory=dict)
    diagnostics: tuple[FabDiagnostic, ...] = ()

    def to_fab_layer_items(self) -> FabLayerItems:
        """Convert placed virtual items to a ``FabLayerItems`` contract payload."""
        lands: list[FabLand] = []
        areas: list[FabArea] = []
        strokes: list[FabStroke] = []
        for item in self.placed:
            if isinstance(item, PlacedStroke):
                strokes.append(_placed_stroke_to_fab(item))
            elif isinstance(item, PlacedLand):
                lands.append(_placed_land_to_fab(item))
            elif isinstance(item, PlacedArea):
                areas.append(_placed_area_to_fab(item))
        return FabLayerItems(
            key=self.key,
            lands=tuple(lands) if lands else UNSET,
            areas=tuple(areas) if areas else UNSET,
            strokes=tuple(strokes) if strokes else UNSET,
        )


def _geom_point(point: PlacedPoint) -> GeomPoint2D:
    return GeomPoint2D(x=round(point[0]), y=round(point[1]))


def _coord_point(point: PlacedPoint) -> Coordinate2D:
    return Coordinate2D(x=round(point[0]), y=round(point[1]))


def _placed_ring_to_geom(pieces: tuple[PlacedPiece, ...]) -> GeomRing2D:
    points: list[GeomPoint2D] = []
    segs: list[GeomPathSegment2D] = []
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            start = _geom_point(piece.point_at(0.0))
            end = _geom_point(piece.point_at(1.0))
            if not points:
                points.append(start)
            elif start != points[-1]:
                points.append(start)
                segs.append(GeomPathSegmentLine())
            if end != points[-1]:
                points.append(end)
                segs.append(
                    GeomPathSegmentCircularArc(
                        center=_geom_point(piece.center),
                        direction="ccw" if piece.sweep >= 0 else "cw",
                        major_arc=abs(piece.sweep) > math.pi,
                    )
                )
        else:
            pt = _geom_point(piece)
            if not points:
                points.append(pt)
            elif pt != points[-1]:
                points.append(pt)
                segs.append(GeomPathSegmentLine())
    if len(points) >= 2 and points[-1] == points[0]:
        points.pop()
    while len(segs) < len(points):
        segs.append(GeomPathSegmentLine())
    return GeomRing2D(points=points, segs=segs[: len(points)])


def _capsule_to_region(shape: PlacedCapsule) -> GeomPlanarRegion:
    dx = shape.end[0] - shape.start[0]
    dy = shape.end[1] - shape.start[1]
    length = math.hypot(dx, dy)
    r = max(1.0, shape.radius)
    if length <= 1e-6:
        pts = [
            _geom_point(
                (shape.start[0] + r * math.cos(a), shape.start[1] + r * math.sin(a))
            )
            for a in (0.0, 0.5 * math.pi, math.pi, 1.5 * math.pi)
        ]
        return GeomPlanarRegion(
            outer=GeomRing2D(points=pts, segs=[GeomPathSegmentLine() for _ in pts])
        )
    nx, ny = -dy / length * r, dx / length * r
    p0 = (shape.start[0] + nx, shape.start[1] + ny)
    p1 = (shape.end[0] + nx, shape.end[1] + ny)
    p2 = (shape.end[0] - nx, shape.end[1] - ny)
    p3 = (shape.start[0] - nx, shape.start[1] - ny)
    return GeomPlanarRegion(
        outer=GeomRing2D(
            points=[_geom_point(p0), _geom_point(p1), _geom_point(p2), _geom_point(p3)],
            segs=[
                GeomPathSegmentLine(),
                GeomPathSegmentCircularArc(
                    center=_geom_point(shape.end), direction="cw", major_arc=False
                ),
                GeomPathSegmentLine(),
                GeomPathSegmentCircularArc(
                    center=_geom_point(shape.start), direction="cw", major_arc=False
                ),
            ],
        )
    )


def _placed_shape_to_geom(
    shape: PlacedShape,
) -> GeomDisk2D | GeomAnnulus2D | GeomPlanarRegion:
    if isinstance(shape, PlacedDisk):
        if shape.hole > 0.0:
            return GeomAnnulus2D(
                center=_coord_point(shape.center),
                outer_radius=max(1, round(shape.radius)),
                inner_radius=max(1, round(shape.hole)),
            )
        return GeomDisk2D(
            center=_coord_point(shape.center),
            radius=max(1, round(shape.radius)),
        )
    if isinstance(shape, PlacedCapsule):
        return _capsule_to_region(shape)
    if isinstance(shape, PlacedRect):
        outer = _placed_ring_to_geom(shape.corners)
        return GeomPlanarRegion(outer=outer)
    assert isinstance(shape, PlacedOutline)
    outer = _placed_ring_to_geom(shape.pieces)
    holes = [_placed_ring_to_geom(hole) for hole in shape.holes]
    return (
        GeomPlanarRegion(outer=outer, holes=holes)
        if holes
        else GeomPlanarRegion(outer=outer)
    )


def _placed_stroke_to_fab(stroke: PlacedStroke) -> FabStroke:
    if stroke.center is None:
        seg: GeomPathSegment2D = GeomPathSegmentLine()
        full_turn = False
    else:
        start_a = math.atan2(
            stroke.start[1] - stroke.center[1], stroke.start[0] - stroke.center[0]
        )
        end_a = math.atan2(
            stroke.end[1] - stroke.center[1], stroke.end[0] - stroke.center[0]
        )
        sweep = (
            (start_a - end_a) % (2.0 * math.pi)
            if stroke.clockwise
            else (end_a - start_a) % (2.0 * math.pi)
        )
        full_turn = math.dist(stroke.start, stroke.end) <= 1.0
        seg = GeomPathSegmentCircularArc(
            center=_geom_point(stroke.center),
            direction="cw" if stroke.clockwise else "ccw",
            major_arc=sweep > math.pi,
        )
    path = GeomSweptPath2D(
        path=GeomPath2D(
            points=[_geom_point(stroke.start), _geom_point(stroke.end)],
            segs=[seg],
        ),
        width=max(1, round(stroke.width)),
        cap=stroke.cap,
        join="round",
    )
    return FabStroke(
        kind=cast(FabItemKind, stroke.kind),
        shape=path,
        full_turn=True if full_turn else UNSET,
    )


def _placed_area_to_fab(area: PlacedArea) -> FabArea:
    return FabArea(
        kind=cast(FabItemKind, area.kind),
        shape=_placed_shape_to_geom(area.shape),
    )


def _placed_land_to_fab(land: PlacedLand) -> FabLand:
    return FabLand(
        kind=cast(FabItemKind, land.kind),
        shape=_placed_shape_to_geom(land.shape),
        role=land.role if land.role is not None else UNSET,
        component=land.component if land.component is not None else UNSET,
        pin=land.pin if land.pin is not None else UNSET,
    )
