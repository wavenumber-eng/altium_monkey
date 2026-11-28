"""
The document's one layer context.

Every layer, substack, board region and drill pair of a PcbDoc or PcbLib,
resolved once and indexed. `PcbLayerRef` is the only layer identity callers
hold; it is V7-canonical, as Altium's runtime layer is.

Layer, substack and board-region ids are dense, document-scoped integers. They
are not stable across a rebuild of the context and must never be stored beyond
it; anything that persists holds a `PcbLayerRef`.

Lookups never stop the document: a miss or an ambiguous name is a
`PcbLayerLookup` value, not an exception.

Get the context with `AltiumPcbDoc.layers()` or `AltiumPcbLib.layers()`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum, IntEnum
import math
import re
from typing import TYPE_CHECKING, Generic, TypeVar

from .altium_layer_stack_document import AltiumComponentPlacement
from .altium_pcb_enums import MechanicalLayerKind
from .altium_pcb_layer_kind_mapping import kind_mapping_id_to_mechanical_layer_number
from .altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerRef,
    PcbLayerRegistry,
    PcbLayerResolutionError,
    PcbSignalLayerKind,
    is_v7_stack_dielectric,
)
from .altium_record_types import PcbLayer
from .altium_stackupx import StackupXLayerType

if TYPE_CHECKING:
    from .altium_layer_stack_document import AltiumLayerStackDocument, AltiumStackLayer
    from .altium_resolved_layer_stack import ResolvedLayer, ResolvedLayerStack

_T = TypeVar("_T")

# First mechanical layer Altium uses for a substack's coverlay outline; the
# outlines are 64530 + 2 * k, plus one for the bottom, where k is the substack
# index (the Layer Stack Interchange notes, "Coverlay Outlines").
_COVERLAY_OUTLINE_FIRST_MECHANICAL = 64_530

# The highest of each numbered family a legacy layer byte can name. Altium's
# writer stores a higher layer behind the last one, its placeholder (the Layer
# Identity notes, "Serialized V7 Saved Layer Ids").
_LAST_LEGACY_MID = 30
_LAST_LEGACY_PLANE = 16
_LAST_LEGACY_MECHANICAL = 16

_INTERNAL_UNITS_PER_MIL = 10_000.0

# One Altium internal unit, 0.0001 mil, is 2.54 nm: 254 nm per 100 units.
_NM_PER_HUNDRED_INTERNAL_UNITS = 254
_NM_PER_LENGTH_UNIT = {
    "mil": Decimal(25_400),
    "mm": Decimal(1_000_000),
    "um": Decimal(1_000),
    "m": Decimal(1_000_000_000),
}
_LENGTH_TEXT = re.compile(
    r"^\s*(?P<number>[-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?P<unit>mil|mm|um|m)?\s*$",
    re.IGNORECASE,
)


def internal_units_to_nm(units: int) -> int:
    """
    A length in Altium internal units as integer nanometres.

    One internal unit is 2.54 nm, so the nanometre value rounds, half away
    from zero; the error is at most 0.5 nm. The layer context gives every
    Board6 length, such as a physical row's `thickness_nm`, by this rule, and
    the Rust context uses the same one.
    """
    return _divide_half_away(units * _NM_PER_HUNDRED_INTERNAL_UNITS, 100)


def nm_to_internal_units(nm: int) -> int:
    """
    The Altium internal units an integer nanometre length came from.

    The nearest unit to ``nm / 2.54``. For a value the context took from
    Board6 it is exact: `internal_units_to_nm` is off by at most 0.5 nm, which
    is at most 0.197 units, so this recovers the saved unit count, and units
    to mils (10,000 per mil) reproduce the saved Board6 value exactly.
    """
    return _divide_half_away(nm * 100, _NM_PER_HUNDRED_INTERNAL_UNITS)


def _divide_half_away(numerator: int, denominator: int) -> int:
    quotient, remainder = divmod(abs(numerator), denominator)
    if 2 * remainder >= denominator:
        quotient += 1
    return quotient if numerator >= 0 else -quotient


_SURFACE_TOP_LEGACY = frozenset(
    {
        PcbLayer.TOP_OVERLAY,
        PcbLayer.TOP_PASTE,
        PcbLayer.TOP_SOLDER,
    }
)
_SURFACE_BOTTOM_LEGACY = frozenset(
    {
        PcbLayer.BOTTOM_OVERLAY,
        PcbLayer.BOTTOM_PASTE,
        PcbLayer.BOTTOM_SOLDER,
    }
)


class PcbLayerKind(str, Enum):
    """What a layer is."""

    COPPER = "copper"
    PLANE = "plane"
    SOLDER_MASK = "solder_mask"
    SOLDER_PASTE = "solder_paste"
    OVERLAY = "overlay"
    MECHANICAL = "mechanical"
    DRILL_DRAWING = "drill_drawing"
    DRILL_GUIDE = "drill_guide"
    KEEP_OUT = "keep_out"
    # The logical layer of a through pad or via: every copper layer at once.
    MULTI_LAYER = "multi_layer"
    # A substack's coverlay outline layer.
    COVERLAY = "coverlay"
    DIELECTRIC = "dielectric"
    OTHER = "other"

    @property
    def is_copper(self) -> bool:
        """A signal layer or an internal plane."""
        return self in {PcbLayerKind.COPPER, PcbLayerKind.PLANE}

    @property
    def is_surface(self) -> bool:
        """A layer that sits on a board face over its outer copper."""
        return self in {
            PcbLayerKind.SOLDER_MASK,
            PcbLayerKind.SOLDER_PASTE,
            PcbLayerKind.OVERLAY,
            PcbLayerKind.COVERLAY,
        }

    @classmethod
    def from_ref(cls, ref: PcbLayerRef) -> PcbLayerKind:
        """
        What a layer identity names on its own.

        A board's context can refine it: a stack row Altium marks as dielectric
        reads as `DIELECTRIC`.
        """
        return _kind_of(ref)


class PcbLayerFace(str, Enum):
    """Where a layer sits in a substack."""

    TOP = "top"
    BOTTOM = "bottom"
    INNER = "inner"


class PcbSubstackKind(str, Enum):
    """The construction of a substack."""

    RIGID = "rigid"
    FLEX = "flex"
    # The source does not say whether the substack is rigid or flex.
    OTHER = "other"


class PcbDrillPairKind(IntEnum):
    """Altium's drill layer pair type (the Layer Identity notes, "Via Spans")."""

    REGULAR = 0
    MICRO_VIA = 1
    BACKDRILL = 2
    COUNTER_HOLE = 3


class PcbLayerLookupStatus(str, Enum):
    """How a context lookup ended."""

    FOUND = "found"
    NOT_FOUND = "not_found"
    # More than one entry answers; none is guessed.
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class PcbLayerLookup(Generic[_T]):
    """The result of a context lookup: a miss or an ambiguity is a value."""

    status: PcbLayerLookupStatus
    candidates: tuple[_T, ...] = ()

    @property
    def found(self) -> _T | None:
        """The single answer, if there is exactly one."""
        if self.status is PcbLayerLookupStatus.FOUND:
            return self.candidates[0]
        return None

    @classmethod
    def of(cls, values: Sequence[_T]) -> PcbLayerLookup[_T]:
        """Found for one value, not found for none, ambiguous for several."""
        if not values:
            return cls(PcbLayerLookupStatus.NOT_FOUND)
        if len(values) == 1:
            return cls(PcbLayerLookupStatus.FOUND, (values[0],))
        return cls(PcbLayerLookupStatus.AMBIGUOUS, tuple(values))

    @classmethod
    def not_found(cls) -> PcbLayerLookup[_T]:
        return cls(PcbLayerLookupStatus.NOT_FOUND)


@dataclass(frozen=True)
class PcbContextLayer:
    """One layer of a document's context."""

    id: int
    ref: PcbLayerRef
    kind: PcbLayerKind
    # Altium's display name, such as "Top Layer" or "Mechanical 13".
    name: str
    # The resolved stack's stable layer key, such as "L1" or "V7_17039361".
    key: str
    # The configuration token, such as "TOP", "MID1" or "MECHANICAL13".
    token: str
    # Stack order: physical rows first, top to bottom, then the rest.
    order: int
    # The board face a surface layer belongs to, from its own identity.
    side: PcbLayerFace | None
    # The layer is a physical row of a board stack.
    physical: bool
    mechanical_number: int | None = None
    # The layer's LayerKindMapping role, when one is mapped.
    mechanical_role: MechanicalLayerKind | None = None


@dataclass(frozen=True)
class PcbContextSubstack:
    """One substack, its layers ordered top to bottom."""

    id: int
    name: str
    # The source stackup GUID that board regions link to.
    source_ref: str
    kind: PcbSubstackKind
    is_service: bool
    layers: tuple[int, ...]


@dataclass(frozen=True)
class PcbContextBoardRegion:
    """One board region and the substack its construction follows."""

    id: int
    name: str
    # None when the region names no substack this document holds.
    substack: int | None
    outline_mils: tuple[tuple[float, float], ...] = ()
    holes_mils: tuple[tuple[tuple[float, float], ...], ...] = ()
    locked_3d: bool = False
    bend_lines: int = 0
    # The user edited this region's coverlay outlines (CUSTOMCOVERLAYS).
    custom_coverlays: bool = False


@dataclass(frozen=True)
class PcbContextDrillPair:
    """
    One drill layer pair, kept as Altium data.

    Its endpoints are legacy (TV6) layers in Altium (the Layer Identity notes,
    "Canonical Layer Model"); no order is forced on them.
    """

    low: int
    high: int
    inverted: bool
    backdrill: bool
    # None when the source does not save a pair type.
    kind: PcbDrillPairKind | None
    substacks: tuple[int, ...]
    # The derived drill drawing and drill guide layer names for this pair.
    drawing_name: str = ""
    guide_name: str = ""


@dataclass(frozen=True)
class PcbSurfaceLayers:
    """The layers on one face of one substack."""

    copper: int | None = None
    solder_mask: int | None = None
    solder_paste: int | None = None
    overlay: int | None = None
    coverlay: int | None = None


@dataclass(frozen=True)
class PcbBoardViaSpan:
    """
    A via's span on the board, its outer copper in stack order.

    The A0 convention runs top to bottom.
    """

    top: int
    bottom: int
    # The drill pair the span matches, an index into `drill_pairs`.
    drill_pair: int | None
    # The via's bytes name a placeholder, and the span was taken from the one
    # board drill pair they fit. Altium stores no link from a via to a pair,
    # so this match is PROVISIONAL.
    provisional: bool


@dataclass(frozen=True)
class PcbLayerMount:
    """Where an object mounts: its layer, the substack there, and the face."""

    layer: int
    substack: int
    face: PcbLayerFace


@dataclass(frozen=True)
class PcbLayerMetadata:
    """Per-layer metadata for renderers and reports."""

    id: int
    key: str
    name: str
    token: str
    kind: PcbLayerKind
    side: PcbLayerFace | None
    family: PcbLayerFamily
    legacy_layer_id: int | None
    v7_saved_layer_id: int | None


@dataclass(frozen=True)
class PcbLayerDiagnostic:
    """Something the context could not resolve; the rest is still usable."""

    message: str


class PcbPhysicalRowFamily(str, Enum):
    """What a physical stack row is made of."""

    COPPER = "copper"
    PLANE = "plane"
    # Core, prepreg or another dielectric; `dielectric_type` says which.
    DIELECTRIC = "dielectric"
    ADHESIVE = "adhesive"
    STIFFENER = "stiffener"
    COVERLAY = "coverlay"
    SOLDER_MASK = "solder_mask"
    SOLDER_PASTE = "solder_paste"
    OVERLAY = "overlay"
    SURFACE_FINISH = "surface_finish"
    PLATING = "plating"
    MARKING = "marking"
    MISC = "misc"
    # The source classifies the row as nothing above; a diagnostic names it.
    OTHER = "other"


class PcbDielectricType(IntEnum):
    """Altium's dielectric type, the native Board6 `DIELTYPE`."""

    NO_DIELECTRIC = 0
    CORE = 1
    PREPREG = 2
    SURFACE_MATERIAL = 3
    FILM = 4


@dataclass(frozen=True)
class PcbContextPhysicalRow:
    """
    One physical row of the board's stack.

    A value is None when the source saves none. Lengths are integer nm
    (`internal_units_to_nm`); planar context geometry stays in mils.
    """

    # Board-wide, top to bottom.
    id: int
    name: str
    family: PcbPhysicalRowFamily
    # The context layer the row is on. None for a row with no layer identity,
    # such as a legacy Board6 dielectric or a StackupX-only surface finish, and
    # for a dielectric the context holds no layer for. Several rows can share
    # one layer.
    layer: int | None
    thickness_nm: int | None
    material: str | None
    # "#AARRGGBB", from StackupX `Material.Color`.
    material_color: str | None
    dielectric_type: PcbDielectricType | None
    dielectric_constant: float | None
    loss_tangent: float | None
    component_placement: AltiumComponentPlacement | None
    coverlay_expansion_nm: int | None
    # The substacks the row is enabled in.
    substacks: tuple[int, ...]


@dataclass(frozen=True)
class PcbEnvelopeRow:
    """One row of a substack envelope and its depth."""

    # The row as it applies in this substack: its per-substack StackupX
    # properties override the board-wide ones. Same id as `physical_rows`.
    row: PcbContextPhysicalRow
    # 0 at the substack's top surface, negative downward.
    z_top_nm: int
    z_bottom_nm: int


@dataclass(frozen=True)
class PcbSubstackEnvelope:
    """
    The physical rows of one substack, top to bottom, and their depths.

    Local to the substack: no global board Z, fold or branch transform.
    """

    substack: int
    thickness_nm: int
    # Every row enabled in the substack, zero-thickness rows included.
    rows: tuple[PcbEnvelopeRow, ...]
    # False when a row other than an overlay or paste row has no thickness;
    # it counts as zero.
    complete: bool


@dataclass(frozen=True)
class _SubstackIndex:
    position: Mapping[int, int]
    # Positions of the copper layers, top to bottom.
    copper: tuple[int, ...]


@dataclass
class PcbLayerContext:
    """
    The document's one layer context.

    Built once per document and cached on it; use `AltiumPcbDoc.layers()` or
    `AltiumPcbLib.layers()` rather than constructing it directly.
    """

    _layers: tuple[PcbContextLayer, ...]
    _by_ref: Mapping[PcbLayerRef, int]
    _by_token: Mapping[str, PcbLayerLookup[int]]
    _multilayer: int
    _substacks: tuple[PcbContextSubstack, ...]
    _substack_index: tuple[_SubstackIndex, ...]
    _primary: int | None
    _regions: tuple[PcbContextBoardRegion, ...]
    _drill_pairs: tuple[PcbContextDrillPair, ...]
    _diagnostics: tuple[PcbLayerDiagnostic, ...]
    _registry: PcbLayerRegistry = field(default_factory=PcbLayerRegistry)
    # The legacy resolved-stack view the deprecated shims return.
    _resolved_stack: ResolvedLayerStack | None = None
    _physical_rows: tuple[PcbContextPhysicalRow, ...] = ()
    # One per substack, in substack order.
    _envelopes: tuple[PcbSubstackEnvelope, ...] = ()

    @property
    def layers(self) -> tuple[PcbContextLayer, ...]:
        """Every layer, in stack order."""
        return self._layers

    def layer(self, layer_id: int) -> PcbContextLayer:
        return self._layers[layer_id]

    @property
    def registry(self) -> PcbLayerRegistry:
        """The board or library layer registry the context was built from."""
        return self._registry

    def resolve(self, ref: PcbLayerRef) -> PcbLayerLookup[int]:
        """
        The layer an identity names.

        The V7 identity decides; a legacy-only reference resolves to the same
        layer because it normalizes to it.
        """
        layer_id = self._by_ref.get(ref)
        if layer_id is None:
            return PcbLayerLookup.not_found()
        return PcbLayerLookup.of((layer_id,))

    def by_token(self, token: str) -> PcbLayerLookup[int]:
        """
        The layer a configuration token or display name names.

        `TOP`, `MID1`, `MECHANICAL13`, `TOPOVERLAY` or `Top Layer`. Case and
        punctuation are ignored.
        """
        return self._by_token.get(_normalize_token(token), PcbLayerLookup.not_found())

    def layer_metadata(self, ref: PcbLayerRef) -> PcbLayerMetadata | None:
        """Id, key, name, token, kind and side of a layer, for renderers."""
        layer_id = self.resolve(ref).found
        if layer_id is None:
            return None
        layer = self._layers[layer_id]
        return PcbLayerMetadata(
            id=layer.id,
            key=layer.key,
            name=layer.name,
            token=layer.token,
            kind=layer.kind,
            side=layer.side,
            family=layer.ref.family,
            legacy_layer_id=layer.ref.legacy_layer_id,
            v7_saved_layer_id=layer.ref.v7_saved_layer_id,
        )

    @property
    def multilayer(self) -> int:
        """The logical MultiLayer of through pads and vias."""
        return self._multilayer

    @property
    def substacks(self) -> tuple[PcbContextSubstack, ...]:
        return self._substacks

    def substack(self, substack_id: int) -> PcbContextSubstack:
        return self._substacks[substack_id]

    @property
    def primary(self) -> int | None:
        """
        The board's main substack.

        The master stack's own, else the first rigid, non-service substack;
        None for a document with no stack.
        """
        return self._primary

    @property
    def board_regions(self) -> tuple[PcbContextBoardRegion, ...]:
        return self._regions

    def board_region(self, region_id: int) -> PcbContextBoardRegion:
        return self._regions[region_id]

    def board_region_by_name(self, name: str) -> PcbLayerLookup[int]:
        """The region named `name`; several regions of one name are ambiguous."""
        wanted = str(name or "").strip()
        return PcbLayerLookup.of(
            [region.id for region in self._regions if region.name == wanted]
        )

    def substack_of_region(self, region_id: int) -> PcbLayerLookup[int]:
        """The substack a board region's construction follows."""
        if not 0 <= region_id < len(self._regions):
            return PcbLayerLookup.not_found()
        substack = self._regions[region_id].substack
        if substack is None:
            return PcbLayerLookup.not_found()
        return PcbLayerLookup.of((substack,))

    def region_at(self, x_mils: float, y_mils: float) -> int | None:
        """The board region a point lies in, holes excluded."""
        for region in self._regions:
            if _contains(region.outline_mils, x_mils, y_mils) and not any(
                _contains(hole, x_mils, y_mils) for hole in region.holes_mils
            ):
                return region.id
        return None

    def substack_at(self, x_mils: float, y_mils: float) -> int | None:
        """The substack that applies at a point: its region's, else the primary."""
        region = self.region_at(x_mils, y_mils)
        if region is not None:
            found = self.substack_of_region(region).found
            if found is not None:
                return found
        return self._primary

    def enabled_in(self, layer_id: int, region_id: int) -> bool:
        """Whether a layer exists in a board region's substack."""
        substack = self.substack_of_region(region_id).found
        return substack is not None and self._position(layer_id, substack) is not None

    def face(self, layer_id: int, substack_id: int) -> PcbLayerFace | None:
        """
        Where a layer sits in a substack.

        The outer copper and the layers over it are top or bottom; everything
        between is inner: a flex region's Mid-Layer 2 can be its top.
        """
        position = self._position(layer_id, substack_id)
        if position is None or not 0 <= substack_id < len(self._substack_index):
            return None
        copper = self._substack_index[substack_id].copper
        if not copper:
            return None
        if position <= copper[0]:
            return PcbLayerFace.TOP
        if position >= copper[-1]:
            return PcbLayerFace.BOTTOM
        return PcbLayerFace.INNER

    def cavity_side(
        self, layer_id: int, substack_id: int
    ) -> PcbLayerLookup[PcbLayerFace]:
        """
        The side of a substack's copper layer that opens on a cavity in it.

        The board stack row directly above (below) the layer is not in the
        substack, and the substack holds copper further above (below), so the
        material between was cut away. An outer copper's own face is never a
        cavity. Each `Cavity : <designator>` region's substack drops the rows
        over its part's layer. Not
        found for a layer that is not copper in the substack or opens on
        neither side; ambiguous when it opens on both.
        """
        face = self.face(layer_id, substack_id)
        if face is None or not self._layers[layer_id].kind.is_copper:
            return PcbLayerLookup.not_found()
        rows = self._physical_rows
        row = next(
            (
                index
                for index, item in enumerate(rows)
                if item.layer == layer_id and substack_id in item.substacks
            ),
            None,
        )
        if row is None:
            return PcbLayerLookup.not_found()

        def missing(index: int) -> bool:
            return 0 <= index < len(rows) and substack_id not in rows[index].substacks

        sides: list[PcbLayerFace] = []
        if face is not PcbLayerFace.TOP and missing(row - 1):
            sides.append(PcbLayerFace.TOP)
        if face is not PcbLayerFace.BOTTOM and missing(row + 1):
            sides.append(PcbLayerFace.BOTTOM)
        return PcbLayerLookup.of(sides)

    def coverlay_outline(self, layer_id: int) -> tuple[int, PcbLayerFace] | None:
        """
        The substack and face a coverlay outline layer belongs to.

        Mechanical layer `64530 + 2k` is substack k's top, the next one its
        bottom (the Layer Stack Interchange notes, "Coverlay Outlines"). None for
        any other layer, or when the document holds no substack k.
        """
        ref = self._layers[layer_id].ref
        number = ref.number or 0
        if (
            ref.family != PcbLayerFamily.MECHANICAL
            or number < _COVERLAY_OUTLINE_FIRST_MECHANICAL
        ):
            return None
        offset = number - _COVERLAY_OUTLINE_FIRST_MECHANICAL
        if offset // 2 >= len(self._substacks):
            return None
        face = PcbLayerFace.TOP if offset % 2 == 0 else PcbLayerFace.BOTTOM
        return self._substacks[offset // 2].id, face

    def physical_side(self, layer_id: int, substack_id: int) -> PcbLayerFace | None:
        """
        The board face of a layer within a substack.

        None for an inner layer or one the substack does not hold.
        """
        face = self.face(layer_id, substack_id)
        if face is PcbLayerFace.INNER:
            return None
        return face

    def side_of(self, layer_id: int) -> PcbLayerFace | None:
        """
        The board face a layer belongs to by its own identity.

        Top Layer and the top overlay, paste, solder mask and coverlay outline
        are top, their bottom counterparts bottom; a mechanical layer takes the
        face of its LayerKindMapping role, such as Assembly Top. None for inner
        copper, planes, MultiLayer and every other layer; never read from a
        name. Where a layer sits in one substack is `face`.
        """
        return self._layers[layer_id].side

    def opposite(self, layer_id: int, substack_id: int) -> int | None:
        """
        The layer in the mirrored position within a substack.

        Copper by its distance from the outer copper, a surface layer by its
        kind on the other face; None when nothing matches.
        """
        if not 0 <= substack_id < len(self._substacks):
            return None
        stack = self._substacks[substack_id]
        index = self._substack_index[substack_id]
        position = self._position(layer_id, substack_id)
        if position is None:
            return None
        kind = self._layers[layer_id].kind
        if kind.is_copper:
            if position not in index.copper:
                return None
            rank = index.copper.index(position)
            return stack.layers[index.copper[len(index.copper) - 1 - rank]]
        face = self.physical_side(layer_id, substack_id)
        if face is None:
            return None
        other = PcbLayerFace.BOTTOM if face is PcbLayerFace.TOP else PcbLayerFace.TOP
        surfaces = self.surface_layers(substack_id, other)
        return {
            PcbLayerKind.SOLDER_MASK: surfaces.solder_mask,
            PcbLayerKind.SOLDER_PASTE: surfaces.solder_paste,
            PcbLayerKind.OVERLAY: surfaces.overlay,
            PcbLayerKind.COVERLAY: surfaces.coverlay,
        }.get(kind)

    def surface_layers(self, substack_id: int, face: PcbLayerFace) -> PcbSurfaceLayers:
        """The outer copper and the surface layers on one face of a substack."""
        if not 0 <= substack_id < len(self._substacks):
            return PcbSurfaceLayers()
        stack = self._substacks[substack_id]
        copper = self._substack_index[substack_id].copper
        if not copper or face is PcbLayerFace.INNER:
            return PcbSurfaceLayers()
        if face is PcbLayerFace.TOP:
            # Nearest the copper first, so the innermost of a kind wins.
            outer = copper[0]
            side: Iterable[int] = range(outer - 1, -1, -1)
        else:
            outer = copper[-1]
            side = range(outer + 1, len(stack.layers))
        found: dict[PcbLayerKind, int] = {}
        for position in side:
            layer_id = stack.layers[position]
            found.setdefault(self._layers[layer_id].kind, layer_id)
        return PcbSurfaceLayers(
            copper=stack.layers[outer],
            solder_mask=found.get(PcbLayerKind.SOLDER_MASK),
            solder_paste=found.get(PcbLayerKind.SOLDER_PASTE),
            overlay=found.get(PcbLayerKind.OVERLAY),
            coverlay=found.get(PcbLayerKind.COVERLAY),
        )

    @property
    def physical_rows(self) -> tuple[PcbContextPhysicalRow, ...]:
        """
        Every physical row of the board's stack, top to bottom.

        Board-wide values; a substack's own values are in its `envelope`. On a
        rigid-flex board each substack's rows keep their relative order. A
        library holds no stack rows.
        """
        return self._physical_rows

    def physical_row(self, row_id: int) -> PcbContextPhysicalRow:
        return self._physical_rows[row_id]

    def envelope(self, substack_id: int) -> PcbSubstackEnvelope:
        """
        A substack's physical rows, top to bottom, and their depths.

        The rows carry the substack's own StackupX properties. For a board
        region, `envelope(board_region(id).substack)`.
        """
        return self._envelopes[substack_id]

    @property
    def drill_pairs(self) -> tuple[PcbContextDrillPair, ...]:
        return self._drill_pairs

    def hole_span(self, pair: PcbContextDrillPair, substack_id: int) -> tuple[int, ...]:
        """
        The copper layers a drill pair passes through within a substack.

        Top to bottom; empty when either endpoint is not in the substack.
        """
        if not 0 <= substack_id < len(self._substacks):
            return ()
        low = self._position(pair.low, substack_id)
        high = self._position(pair.high, substack_id)
        if low is None or high is None:
            return ()
        start, stop = min(low, high), max(low, high)
        stack = self._substacks[substack_id]
        return tuple(
            stack.layers[position]
            for position in self._substack_index[substack_id].copper
            if start <= position <= stop
        )

    def drill_pairs_through(
        self, layer_id: int, substack_id: int
    ) -> tuple[PcbContextDrillPair, ...]:
        """The drill pairs that hold a copper layer in a substack."""
        return tuple(
            pair
            for pair in self._drill_pairs
            if layer_id in self.hole_span(pair, substack_id)
        )

    def via_span(
        self, start: PcbLayerRef, end: PcbLayerRef
    ) -> PcbLayerLookup[PcbBoardViaSpan]:
        """
        The board span of a via whose record stores `start` and `end`.

        A via keeps its span only as legacy bytes (offsets 51-52), and a
        layer a byte cannot name is stored behind its family's placeholder.
        Bytes that name one copper layer each are exact. Otherwise the span is
        the one drill pair whose ends fit both bytes, which is PROVISIONAL;
        several fitting spans are ambiguous and none is guessed.
        """
        starts = self._placeholder_candidates(start)
        ends = self._placeholder_candidates(end)
        if not starts or not ends:
            return PcbLayerLookup.not_found()
        if len(starts) == 1 and len(ends) == 1:
            low, high = starts[0], ends[0]
            pair = next(
                (
                    index
                    for index, item in enumerate(self._drill_pairs)
                    if {item.low, item.high} == {low, high}
                ),
                None,
            )
            return PcbLayerLookup.of((self._ordered_span(low, high, pair, False),))
        spans: list[PcbBoardViaSpan] = []
        for index, item in enumerate(self._drill_pairs):
            fits = (item.low in starts and item.high in ends) or (
                item.high in starts and item.low in ends
            )
            span = self._ordered_span(item.low, item.high, index, True)
            if fits and all(
                (seen.top, seen.bottom) != (span.top, span.bottom) for seen in spans
            ):
                spans.append(span)
        if not spans:
            # No pair settles it: every placeholder reading is possible.
            spans = [
                self._ordered_span(low, high, None, True)
                for low in starts
                for high in ends
            ]
        return PcbLayerLookup.of(spans)

    def mount(
        self, ref: PcbLayerRef, x_mils: float, y_mils: float
    ) -> PcbLayerLookup[PcbLayerMount]:
        """
        Where an object on `ref` at a point mounts.

        In its board region's substack when the layer is part of it, else in the
        board's primary substack, else in the one substack holding the layer.
        A component on Mid-Layer 2 inside a flex region mounts on that
        substack's top face.
        """
        layer_id = self.resolve(ref).found
        if layer_id is None:
            return PcbLayerLookup.not_found()

        def holds(substack_id: int) -> bool:
            return self._position(layer_id, substack_id) is not None

        chosen: int | None = None
        region = self.region_at(x_mils, y_mils)
        if region is not None:
            regional = self.substack_of_region(region).found
            if regional is not None and holds(regional):
                chosen = regional
        if chosen is None and self._primary is not None and holds(self._primary):
            chosen = self._primary
        substacks = (
            [chosen]
            if chosen is not None
            else [stack.id for stack in self._substacks if holds(stack.id)]
        )
        mounts: list[PcbLayerMount] = []
        for substack_id in substacks:
            face = self.face(layer_id, substack_id)
            if face is not None:
                mounts.append(PcbLayerMount(layer_id, substack_id, face))
        return PcbLayerLookup.of(mounts)

    def component_mount(self, component: object) -> PcbLayerLookup[PcbLayerMount]:
        """Where a parsed `AltiumPcbComponent` mounts, by its layer and position."""
        x_mils, y_mils = _component_position_mils(component)
        return self.mount(component_layer_ref(component), x_mils, y_mils)

    def via_span_of(self, via: object) -> PcbLayerLookup[PcbBoardViaSpan]:
        """The board span of a parsed `AltiumPcbVia`, from its stored bytes."""
        try:
            start = PcbLayerRef.from_legacy(int(getattr(via, "layer_start", 0)))
            end = PcbLayerRef.from_legacy(int(getattr(via, "layer_end", 0)))
        except (PcbLayerResolutionError, TypeError, ValueError):
            return PcbLayerLookup.not_found()
        return self.via_span(start, end)

    @property
    def diagnostics(self) -> tuple[PcbLayerDiagnostic, ...]:
        """What the context could not resolve."""
        return self._diagnostics

    def _position(self, layer_id: int, substack_id: int) -> int | None:
        if not 0 <= substack_id < len(self._substack_index):
            return None
        return self._substack_index[substack_id].position.get(layer_id)

    def _placeholder_candidates(self, stored: PcbLayerRef) -> list[int]:
        return [
            layer.id
            for layer in self._layers
            if layer.kind.is_copper and _stored_placeholder(layer.ref) == stored.token
        ]

    def _ordered_span(
        self,
        first: int,
        second: int,
        drill_pair: int | None,
        provisional: bool,
    ) -> PcbBoardViaSpan:
        if self._layers[first].order <= self._layers[second].order:
            top, bottom = first, second
        else:
            top, bottom = second, first
        return PcbBoardViaSpan(top, bottom, drill_pair, provisional)


def component_layer_ref(component: object) -> PcbLayerRef:
    """
    The layer a parsed component is placed on.

    Read from its `LAYER` token with Altium's layer-name grammar
    (Altium's layer from text); an empty token reads as the Top Layer.
    """
    token = str(getattr(component, "layer", "") or "").strip()
    if not token:
        return PcbLayerRef.top()
    try:
        return PcbLayerRef.parse(token)
    except PcbLayerResolutionError:
        return PcbLayerRef(family=PcbLayerFamily.UNKNOWN, token=f"UNKNOWN_TEXT_{token}")


def component_flipped(component: object) -> bool:
    """
    Whether Altium flips a parsed component (the Components6 record notes,
    "Component layer").

    Saved as `FLIPPED` once flipping has changed; an omitted value reads as
    flipped exactly on the Bottom Layer.
    """
    raw = getattr(component, "raw_record", None) or {}
    value = raw.get("FLIPPED") if isinstance(raw, Mapping) else None
    if value is not None:
        text = str(value).strip().upper()
        if text in {"TRUE", "T", "1"}:
            return True
        if text in {"FALSE", "F", "0"}:
            return False
    return component_layer_ref(component) == PcbLayerRef.bottom()


def polygon_layer_ref(polygon: object) -> PcbLayerRef:
    """A parsed polygon's layer, from its `LAYER` token."""
    return component_layer_ref(polygon)


def dimension_layer_ref(dimension: object) -> PcbLayerRef | None:
    """A parsed dimension's layer, V7 token first; None when it names none."""
    for attr in ("layer_v7_token", "layer_token"):
        token = str(getattr(dimension, attr, "") or "").strip()
        if not token:
            continue
        try:
            return PcbLayerRef.parse(token, allow_native_tokens=True)
        except PcbLayerResolutionError:
            continue
    return None


def build_pcbdoc_layer_context(pcbdoc: object) -> PcbLayerContext:
    """
    Build a PcbDoc's layer context from its stack document.

    Use `AltiumPcbDoc.layers()`, which builds it once and caches it.
    """
    from .altium_resolved_layer_stack import _build_pcbdoc_resolved_layer_stack

    builder = _ContextBuilder()
    used = _primitive_layer_refs(pcbdoc)
    board = getattr(pcbdoc, "board", None)
    if board is not None:
        try:
            document, resolved = _build_pcbdoc_resolved_layer_stack(pcbdoc)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            builder.diagnostic(f"the board layer stack could not be read: {exc}")
        else:
            builder.registry = _registry_from_document(document, builder)
            builder.resolved_stack = resolved
            builder.board_stack(
                resolved,
                active_stack_ref=str(getattr(document, "active_stack_ref", "") or ""),
                regions=tuple(getattr(pcbdoc, "board_regions", ()) or ()),
                layer_pairs=tuple(getattr(document, "layer_pairs", ()) or ()),
            )
            builder.physical_stack(document)  # type: ignore[arg-type]
    builder.primitive_only(used)
    builder.registry_tokens()
    builder.apply_roles(getattr(pcbdoc, "mechanical_layer_kinds", {}) or {})
    builder.apply_pair_sides(_mechanical_pairs(board))
    return builder.finish()


def build_pcblib_layer_context(pcblib: object) -> PcbLayerContext:
    """
    Build a PcbLib's layer context: its one library stack.

    A library holds no board stack: its context is
    Altium's standard two-layer stack plus every layer a footprint uses. Use
    `AltiumPcbLib.layers()`, which builds it once and caches it.
    """
    layer_cache = getattr(pcblib, "_library_layer_cache", None)
    names, enabled = layer_cache() if callable(layer_cache) else ({}, ())
    return _library_context(
        tuple(getattr(pcblib, "footprints", ()) or ()),
        names,
        enabled,
        getattr(pcblib, "mechanical_layer_kinds", {}) or {},
    )


def build_footprint_layer_context(footprint: object) -> PcbLayerContext:
    """
    Build the library context of a footprint no library holds.

    The library stack plus the layers the footprint uses, named from the
    library layer table it was bound to. Use `AltiumPcbFootprint.layers()`,
    which returns its library's context when a library holds it.
    """
    layer_cache = getattr(footprint, "_pcblib_svg_layer_cache", None)
    names, enabled = layer_cache() if callable(layer_cache) else ({}, ())
    return _library_context((footprint,), names, enabled, {})


def _library_context(
    footprints: Sequence[object],
    names_by_v7_id: Mapping[int, str],
    enabled_mechanical_v7_ids: Sequence[int],
    roles: Mapping[int, MechanicalLayerKind],
) -> PcbLayerContext:
    builder = _ContextBuilder()
    used: list[PcbLayerRef] = []
    for footprint in footprints:
        used.extend(_primitive_layer_refs(footprint))
    builder.library_stack(used)
    builder.primitive_only(used)
    builder.library_layer_table(names_by_v7_id, enabled_mechanical_v7_ids)
    builder.apply_roles(roles)
    return builder.finish()


class _ContextBuilder:
    def __init__(self) -> None:
        self.layers: list[PcbContextLayer] = []
        self.by_ref: dict[PcbLayerRef, int] = {}
        self.by_key: dict[str, int] = {}
        self.extra_tokens: dict[int, list[str]] = {}
        self.substacks: list[PcbContextSubstack] = []
        self.primary: int | None = None
        self.regions: list[PcbContextBoardRegion] = []
        self.drill_pairs: list[PcbContextDrillPair] = []
        self.diagnostics: list[PcbLayerDiagnostic] = []
        self.registry = PcbLayerRegistry()
        self.resolved_stack: ResolvedLayerStack | None = None
        self.physical_rows: list[PcbContextPhysicalRow] = []
        self.envelopes: dict[int, PcbSubstackEnvelope] = {}

    def diagnostic(self, message: str) -> None:
        self.diagnostics.append(PcbLayerDiagnostic(message))

    def board_stack(
        self,
        resolved: ResolvedLayerStack,
        *,
        active_stack_ref: str,
        regions: tuple[object, ...],
        layer_pairs: tuple[object, ...],
    ) -> None:
        derived = 0
        for layer in resolved.layers:
            ref = _resolved_ref(layer)
            if ref is None:
                # A drill drawing or guide view of one pair; the pair names it.
                derived += 1
                continue
            self._add_resolved(layer, ref)
        for substack in resolved.substacks:
            ids = tuple(
                layer_id
                for layer_id in (self._id_of_resolved(item) for item in substack.layers)
                if layer_id is not None
            )
            self.substacks.append(
                PcbContextSubstack(
                    id=len(self.substacks),
                    name=substack.name,
                    source_ref=substack.source_stackup_ref,
                    kind=(
                        PcbSubstackKind.FLEX
                        if substack.is_flex is True
                        else PcbSubstackKind.RIGID
                        if substack.is_flex is False
                        else PcbSubstackKind.OTHER
                    ),
                    is_service=bool(substack.service_stackup),
                    layers=ids,
                )
            )
        if not self.substacks:
            self._legacy_stack()
        self.primary = self._pick_primary(active_stack_ref)
        self._regions(regions)
        self._drill_pairs(resolved, layer_pairs)
        if derived and not self.drill_pairs:
            self.diagnostic(f"{derived} derived drill layers name no drill pair")

    def library_stack(self, used: Sequence[PcbLayerRef]) -> None:
        mids = sorted(
            {
                ref
                for ref in used
                if ref.signal_kind == PcbSignalLayerKind.MID and ref.number is not None
            },
            key=lambda ref: ref.number or 0,
        )
        refs = [
            PcbLayerRef.from_legacy(PcbLayer.TOP_PASTE),
            PcbLayerRef.from_legacy(PcbLayer.TOP_OVERLAY),
            PcbLayerRef.from_legacy(PcbLayer.TOP_SOLDER),
            PcbLayerRef.top(),
            *mids,
            PcbLayerRef.bottom(),
            PcbLayerRef.from_legacy(PcbLayer.BOTTOM_SOLDER),
            PcbLayerRef.from_legacy(PcbLayer.BOTTOM_OVERLAY),
            PcbLayerRef.from_legacy(PcbLayer.BOTTOM_PASTE),
        ]
        ids = tuple(self._add_ref(ref, physical=True) for ref in refs)
        self.substacks.append(
            PcbContextSubstack(
                id=len(self.substacks),
                name="Library",
                source_ref="",
                kind=PcbSubstackKind.RIGID,
                is_service=False,
                layers=ids,
            )
        )
        self.primary = 0

    def library_layer_table(
        self,
        names_by_v7_id: Mapping[int, str],
        enabled_mechanical_v7_ids: Sequence[int],
    ) -> None:
        """
        The library layer table's names, and its enabled mechanical layers.

        An enabled mechanical layer is on the library even when no footprint
        draws on it, as on a board.
        """
        for saved_id in enabled_mechanical_v7_ids:
            self._add_ref(
                PcbLayerRef.from_v7_saved_layer_id(int(saved_id)), physical=False
            )
        for index, layer in enumerate(self.layers):
            saved_id = layer.ref.v7_saved_layer_id
            name = names_by_v7_id.get(saved_id) if saved_id is not None else None
            if name and name != layer.name:
                self.layers[index] = replace(layer, name=name)

    def primitive_only(self, used: Iterable[PcbLayerRef]) -> None:
        for ref in used:
            if ref not in self.by_ref:
                self._add_ref(ref, physical=False)
        multilayer = PcbLayerRef.from_legacy(PcbLayer.MULTI_LAYER)
        if multilayer not in self.by_ref:
            self._add_ref(multilayer, physical=False)

    def registry_tokens(self) -> None:
        """
        Registry names and custom names as lookup tokens of the context's layers.

        The registry adds no layer of its own: a layer no stack row and no
        primitive names is not on the board, so a token such as MID9 on a
        four-layer board is not found.
        """
        for entry in self.registry.entries:
            layer_id = self.by_ref.get(entry.ref)
            if layer_id is None:
                continue
            extra = self.extra_tokens.setdefault(layer_id, [])
            for name in (entry.display_name, entry.custom_name or ""):
                if name and name != self.layers[layer_id].name:
                    extra.append(name)

    def apply_roles(self, roles: Mapping[int, MechanicalLayerKind]) -> None:
        by_number: dict[int, MechanicalLayerKind] = {}
        for mapping_id, role in roles.items():
            number = kind_mapping_id_to_mechanical_layer_number(int(mapping_id))
            if number is not None:
                by_number[number] = role
        for index, layer in enumerate(self.layers):
            if (
                layer.kind is PcbLayerKind.MECHANICAL
                and layer.mechanical_number in by_number
            ):
                self.layers[index] = _replace_role(
                    layer, by_number[layer.mechanical_number]
                )

    def apply_pair_sides(
        self, pairs: Sequence[tuple[PcbLayerRef, PcbLayerRef]]
    ) -> None:
        """
        A mechanical pair's first layer is top and its second bottom.

        Altium's View Configuration shows `MECHPAIRnL1` as the pair's top layer
        and `MECHPAIRnL2` as its bottom (`MechanicalLayerPairModel(layerTop,
        layerBottom)`). A side the layer's own identity or role gives wins; a
        layer the pairs name on both sides gets none.
        """
        faces: dict[PcbLayerRef, set[PcbLayerFace]] = {}
        for top, bottom in pairs:
            faces.setdefault(top, set()).add(PcbLayerFace.TOP)
            faces.setdefault(bottom, set()).add(PcbLayerFace.BOTTOM)
        for ref, found in faces.items():
            layer_id = self.by_ref.get(ref)
            if layer_id is None or len(found) != 1:
                continue
            layer = self.layers[layer_id]
            if layer.side is None and layer.kind is PcbLayerKind.MECHANICAL:
                self.layers[layer_id] = replace(layer, side=next(iter(found)))

    def physical_stack(self, document: AltiumLayerStackDocument) -> None:
        """The board's physical rows and each substack's envelope."""
        sources = _physical_sources(document)
        members = [
            self._substack_members(document, substack, sources)
            for substack in self.substacks
        ]
        flex = {
            substack.id
            for substack in self.substacks
            if substack.kind is PcbSubstackKind.FLEX
        }
        for index, source in enumerate(sources):
            in_flex = any(
                index in enabled and substack.id in flex
                for substack, enabled in zip(self.substacks, members)
            )
            family = self._row_family(source, in_flex=in_flex)
            self.physical_rows.append(
                self._physical_row(
                    index,
                    source,
                    family,
                    tuple(
                        substack.id
                        for substack, enabled in zip(self.substacks, members)
                        if index in enabled
                    ),
                )
            )
        for substack, enabled in zip(self.substacks, members):
            self.envelopes[substack.id] = self._envelope(
                substack, [(index, sources[index]) for index in sorted(enabled)]
            )

    def _substack_members(
        self,
        document: AltiumLayerStackDocument,
        substack: PcbContextSubstack,
        sources: Sequence[AltiumStackLayer],
    ) -> frozenset[int]:
        if not substack.source_ref:
            # A board with no substack rows: every row is in its one stack.
            return frozenset(range(len(sources)))
        if document.substack_by_source_ref(substack.source_ref) is None:
            self.diagnostic(
                f"substack {substack.name!r} has no stack rows of its own; "
                "it holds every physical row"
            )
            return frozenset(range(len(sources)))
        enabled = {
            id(layer) for layer in document.layers_for_substack(substack.source_ref)
        }
        return frozenset(
            index for index, source in enumerate(sources) if id(source) in enabled
        )

    def _row_family(
        self, source: AltiumStackLayer, *, in_flex: bool
    ) -> PcbPhysicalRowFamily:
        family = _physical_family(source, in_flex=in_flex)
        if family is None:
            self.diagnostic(f"physical row {source.display_name!r} has no family")
            return PcbPhysicalRowFamily.OTHER
        return family

    def _physical_row(
        self,
        index: int,
        source: AltiumStackLayer,
        family: PcbPhysicalRowFamily,
        substacks: tuple[int, ...],
    ) -> PcbContextPhysicalRow:
        name = source.display_name
        layer: int | None = None
        ref = _row_ref(source)
        if ref is not None:
            layer = self.by_ref.get(ref)
            # A V8 board saves dielectric ids no object can be on; the context
            # holds no layer for them.
            if layer is None and family not in _DIELECTRIC_FAMILIES:
                self.diagnostic(
                    f"physical row {name!r} is on {ref.token}, not a board layer"
                )
        properties = tuple(source.stackupx_properties or ())
        return PcbContextPhysicalRow(
            id=index,
            name=name,
            family=family,
            layer=layer,
            thickness_nm=_row_thickness_nm(source, family, properties),
            material=(
                _material_name(source.dielectric_material)
                or _material_name(_property(properties, "Material"))
            ),
            material_color=self._color(repr(name), properties),
            dielectric_type=self._dielectric_type(name, source.dielectric_type),
            dielectric_constant=source.dielectric_constant,
            loss_tangent=source.dielectric_loss_tangent,
            component_placement=self._placement(name, source.component_placement),
            coverlay_expansion_nm=_length_nm(source.coverlay_expansion),
            substacks=substacks,
        )

    def _envelope(
        self,
        substack: PcbContextSubstack,
        members: Sequence[tuple[int, AltiumStackLayer]],
    ) -> PcbSubstackEnvelope:
        rows: list[PcbEnvelopeRow] = []
        depth = 0
        complete = True
        for index, source in members:
            row = self._in_substack(self.physical_rows[index], source, substack)
            if row.thickness_nm is None and row.family not in _UNSIZED_FAMILIES:
                complete = False
            thickness = row.thickness_nm or 0
            rows.append(PcbEnvelopeRow(row, -depth, -(depth + thickness)))
            depth += thickness
        return PcbSubstackEnvelope(substack.id, depth, tuple(rows), complete)

    def _in_substack(
        self,
        row: PcbContextPhysicalRow,
        source: AltiumStackLayer,
        substack: PcbContextSubstack,
    ) -> PcbContextPhysicalRow:
        """A row with one substack's StackupX properties over its own."""
        wanted = _source_id(substack.source_ref)
        properties = next(
            (
                tuple(values)
                for ref, values in source.stackupx_substack_properties or ()
                if _source_id(ref) == wanted
            ),
            (),
        )
        if not properties:
            return row
        changes: dict[str, object] = {}
        label = f"{row.name!r} in substack {substack.name!r}"
        for name, attribute, parse in _SUBSTACK_OVERRIDES:
            found, text = _property_token(properties, name)
            if not found or not text.strip():
                # An empty value overrides nothing.
                continue
            value = parse(text)
            if value is None:
                self.diagnostic(
                    f"physical row {label} has an unreadable {name} {text!r}"
                )
                continue
            changes[attribute] = value
        color = self._color(label, properties)
        if color is not None:
            changes["material_color"] = color
        return replace(row, **changes) if changes else row

    def _color(
        self, label: str, properties: Sequence[tuple[str, str, str]]
    ) -> str | None:
        values = [
            value
            for name, _type_name, value in properties
            if name.strip().casefold() in _COLOR_PROPERTY_NAMES
        ]
        if not values:
            return None
        colors = {_argb(value) for value in values}
        if None in colors or len(colors) != 1:
            self.diagnostic(
                f"physical row {label} has a malformed or conflicting Material.Color"
            )
            return None
        return colors.pop()

    def _dielectric_type(
        self, label: str, value: int | None
    ) -> PcbDielectricType | None:
        if value is None:
            return None
        try:
            return PcbDielectricType(value)
        except ValueError:
            self.diagnostic(f"physical row {label!r} has unknown DIELTYPE {value}")
            return None

    def _placement(
        self, label: str, value: int | None
    ) -> AltiumComponentPlacement | None:
        if value is None:
            return None
        try:
            return AltiumComponentPlacement(value)
        except ValueError:
            self.diagnostic(
                f"physical row {label!r} has unknown COMPONENTPLACEMENT {value}"
            )
            return None

    def finish(self) -> PcbLayerContext:
        substack_index = tuple(
            _SubstackIndex(
                position={
                    layer_id: position for position, layer_id in enumerate(stack.layers)
                },
                copper=tuple(
                    position
                    for position, layer_id in enumerate(stack.layers)
                    if self.layers[layer_id].kind.is_copper
                ),
            )
            for stack in self.substacks
        )
        multilayer = self.by_ref.get(PcbLayerRef.from_legacy(PcbLayer.MULTI_LAYER), 0)
        return PcbLayerContext(
            _layers=tuple(self.layers),
            _by_ref=dict(self.by_ref),
            _by_token=self._token_index(),
            _multilayer=multilayer,
            _substacks=tuple(self.substacks),
            _substack_index=substack_index,
            _primary=self.primary,
            _regions=tuple(self.regions),
            _drill_pairs=tuple(self.drill_pairs),
            _diagnostics=tuple(self.diagnostics),
            _registry=self.registry,
            _resolved_stack=self.resolved_stack,
            _physical_rows=tuple(self.physical_rows),
            _envelopes=tuple(
                self.envelopes.get(stack.id)
                or PcbSubstackEnvelope(stack.id, 0, (), False)
                for stack in self.substacks
            ),
        )

    def _add_resolved(self, resolved: ResolvedLayer, ref: PcbLayerRef) -> int:
        existing = self.by_ref.get(ref)
        if existing is not None:
            # Numeric identity keeps the first layer in source order.
            self.by_key[resolved.layer_key] = existing
            return existing
        kind = _kind_of(ref)
        layer_id = len(self.layers)
        self.layers.append(
            PcbContextLayer(
                id=layer_id,
                ref=ref,
                kind=kind,
                name=resolved.display_name,
                key=resolved.layer_key,
                token=ref.token,
                order=layer_id,
                side=_side_of(ref),
                physical=resolved.physical_row,
                mechanical_number=_mechanical_number(ref),
            )
        )
        self.by_ref[ref] = layer_id
        self.by_key[resolved.layer_key] = layer_id
        return layer_id

    def _add_ref(
        self, ref: PcbLayerRef, *, physical: bool, name: str | None = None
    ) -> int:
        existing = self.by_ref.get(ref)
        if existing is not None:
            return existing
        layer_id = len(self.layers)
        self.layers.append(
            PcbContextLayer(
                id=layer_id,
                ref=ref,
                kind=_kind_of(ref),
                name=name or _default_name(ref),
                key="",
                token=ref.token,
                order=layer_id,
                side=_side_of(ref),
                physical=physical,
                mechanical_number=_mechanical_number(ref),
            )
        )
        self.by_ref[ref] = layer_id
        return layer_id

    def _id_of_resolved(self, resolved: ResolvedLayer) -> int | None:
        ref = _resolved_ref(resolved)
        if ref is not None and ref in self.by_ref:
            return self.by_ref[ref]
        return self.by_key.get(resolved.layer_key)

    def _legacy_stack(self) -> None:
        """A board with no substack rows: one substack of its physical layers."""
        physical = sorted(
            (layer for layer in self.layers if layer.physical),
            key=lambda item: item.order,
        )
        if not physical:
            return
        self.substacks.append(
            PcbContextSubstack(
                id=len(self.substacks),
                name="Board",
                source_ref="",
                kind=PcbSubstackKind.RIGID,
                is_service=False,
                layers=tuple(layer.id for layer in physical),
            )
        )

    def _pick_primary(self, active: str) -> int | None:
        active = active.strip()
        for stack in self.substacks:
            if active and stack.source_ref == active:
                return stack.id
        for stack in self.substacks:
            if stack.kind is not PcbSubstackKind.FLEX and not stack.is_service:
                return stack.id
        return self.substacks[0].id if self.substacks else None

    def _regions(self, regions: tuple[object, ...]) -> None:
        for region in regions:
            reference = str(getattr(region, "layerstack_id", "") or "").strip()
            matches = [
                stack.id
                for stack in self.substacks
                if stack.source_ref and stack.source_ref == reference
            ]
            # The last match wins, as the resolved stack reads it.
            substack = matches[-1] if matches else None
            name = str(getattr(region, "name", "") or "")
            if substack is None:
                self.diagnostic(
                    f"board region {name!r} names no substack {reference!r}"
                )
            self.regions.append(
                PcbContextBoardRegion(
                    id=len(self.regions),
                    name=name,
                    substack=substack,
                    outline_mils=_vertices_mils(
                        getattr(region, "outline_vertices", ())
                    ),
                    holes_mils=tuple(
                        _vertices_mils(hole)
                        for hole in getattr(region, "hole_vertices", ()) or ()
                    ),
                    locked_3d=bool(getattr(region, "locked_3d", False)),
                    bend_lines=int(getattr(region, "bending_line_count", 0) or 0),
                    custom_coverlays=bool(getattr(region, "custom_coverlays", False)),
                )
            )

    def _drill_pairs(
        self, resolved: ResolvedLayerStack, layer_pairs: tuple[object, ...]
    ) -> None:
        for pair in resolved.drill_pairs:
            low = (
                self.by_ref.get(pair.start_layer_ref) if pair.start_layer_ref else None
            )
            high = self.by_ref.get(pair.end_layer_ref) if pair.end_layer_ref else None
            if low is None or high is None:
                self.diagnostic(
                    f"drill pair {pair.start_layer_name!r} - {pair.end_layer_name!r} "
                    "has an endpoint no layer resolves"
                )
                continue
            source = _source_layer_pair(
                layer_pairs,
                pair.start_layer_ref,
                pair.end_layer_ref,
                pair.substack_refs,
            )
            substacks = tuple(
                stack.id
                for reference in pair.substack_refs
                for stack in self.substacks
                if stack.source_ref == str(reference).strip()
            )
            kind_raw = getattr(source, "drill_pair_type_raw", None)
            self.drill_pairs.append(
                PcbContextDrillPair(
                    low=low,
                    high=high,
                    inverted=bool(getattr(source, "is_inverted", False) or False),
                    backdrill=bool(pair.is_backdrill),
                    kind=_drill_pair_kind(kind_raw),
                    substacks=substacks,
                    drawing_name=pair.drawing_layer_name,
                    guide_name=pair.guide_layer_name,
                )
            )

    def _token_index(self) -> dict[str, PcbLayerLookup[int]]:
        index: dict[str, list[int]] = {}
        for layer in self.layers:
            keys = {_normalize_token(layer.name)}
            if _is_known(layer.ref):
                keys.add(_normalize_token(layer.token))
            keys.update(
                _normalize_token(name) for name in self.extra_tokens.get(layer.id, ())
            )
            for key in sorted(key for key in keys if key):
                entry = index.setdefault(key, [])
                if layer.id not in entry:
                    entry.append(layer.id)
        return {key: PcbLayerLookup.of(ids) for key, ids in index.items()}


def _registry_from_document(
    document: object, builder: _ContextBuilder
) -> PcbLayerRegistry:
    from .altium_pcbdoc_builder import _layer_ref_registry_from_stack_document

    try:
        return _layer_ref_registry_from_stack_document(document)  # type: ignore[arg-type]
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        builder.diagnostic(f"the board layer registry could not be read: {exc}")
        return PcbLayerRegistry()


def _source_layer_pair(
    layer_pairs: tuple[object, ...],
    start: PcbLayerRef | None,
    end: PcbLayerRef | None,
    substack_refs: tuple[str, ...],
) -> object | None:
    if start is None or end is None:
        return None
    for source in layer_pairs:
        low = _token_ref(getattr(source, "low_layer_token", ""))
        high = _token_ref(getattr(source, "high_layer_token", ""))
        if low is None or high is None or {low, high} != {start, end}:
            continue
        refs = tuple(getattr(source, "source_substack_refs", ()) or ())
        if not refs or refs == substack_refs:
            return source
    return None


def _token_ref(token: object) -> PcbLayerRef | None:
    text = str(token or "").strip()
    if not text:
        return None
    try:
        return PcbLayerRef.parse(text, allow_native_tokens=True)
    except PcbLayerResolutionError:
        return None


def _drill_pair_kind(value: object) -> PcbDrillPairKind | None:
    if value is None:
        return None
    try:
        return PcbDrillPairKind(int(value))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def _resolved_ref(layer: ResolvedLayer) -> PcbLayerRef | None:
    if layer.layer_ref is not None:
        return layer.layer_ref
    if layer.v7_id is not None:
        return PcbLayerRef.from_v7_saved_layer_id(layer.v7_id)
    if layer.legacy_id is not None:
        try:
            return PcbLayerRef.from_legacy(layer.legacy_id)
        except PcbLayerResolutionError:
            return None
    return None


def _primitive_layer_refs(owner: object) -> list[PcbLayerRef]:
    """Every layer a primitive uses, so a layer no stack lists still resolves."""
    refs: dict[PcbLayerRef, None] = {}
    for section in (
        "tracks",
        "arcs",
        "fills",
        "regions",
        "shapebased_regions",
        "texts",
        "component_bodies",
        "pads",
    ):
        for primitive in getattr(owner, section, ()) or ():
            if section == "texts" and getattr(primitive, "is_comment", False):
                continue
            ref = _primitive_ref(primitive)
            if ref is not None:
                refs.setdefault(ref, None)
    for via in getattr(owner, "vias", ()) or ():
        for attr in ("layer_start", "layer_end"):
            try:
                refs.setdefault(PcbLayerRef.from_legacy(int(getattr(via, attr))), None)
            except (PcbLayerResolutionError, AttributeError, TypeError, ValueError):
                continue
    return list(refs)


def _primitive_ref(primitive: object) -> PcbLayerRef | None:
    layer_ref = getattr(primitive, "layer_ref", None)
    try:
        if callable(layer_ref):
            ref = layer_ref()
            return ref if isinstance(ref, PcbLayerRef) else None
        return PcbLayerRef.from_legacy(int(getattr(primitive, "layer")))
    except (PcbLayerResolutionError, AttributeError, TypeError, ValueError):
        return None


def _stored_placeholder(ref: PcbLayerRef) -> str | None:
    """
    The token a legacy byte names when Altium's writer stores `ref`.

    A numbered layer past the bytes' range is stored as its family's last one,
    and layers of partitions 24 to 29, coverlay outlines among them, store no
    layer (the Layer Identity notes, "Serialized V7 Saved Layer Ids").
    """
    number = ref.number
    if (
        ref.signal_kind == PcbSignalLayerKind.MID
        and number
        and number > _LAST_LEGACY_MID
    ):
        return f"MID{_LAST_LEGACY_MID}"
    if (
        ref.family == PcbLayerFamily.INTERNAL_PLANE
        and number
        and number > _LAST_LEGACY_PLANE
    ):
        return f"PLANE{_LAST_LEGACY_PLANE}"
    if ref.family == PcbLayerFamily.MECHANICAL and number:
        if number >= _COVERLAY_OUTLINE_FIRST_MECHANICAL:
            return None
        if number > _LAST_LEGACY_MECHANICAL:
            return f"MECHANICAL{_LAST_LEGACY_MECHANICAL}"
    return ref.token


def _kind_of(ref: PcbLayerRef) -> PcbLayerKind:
    if ref.family == PcbLayerFamily.SIGNAL:
        return PcbLayerKind.COPPER
    if ref.family == PcbLayerFamily.INTERNAL_PLANE:
        return PcbLayerKind.PLANE
    if ref.family == PcbLayerFamily.MECHANICAL:
        if (ref.number or 0) >= _COVERLAY_OUTLINE_FIRST_MECHANICAL:
            return PcbLayerKind.COVERLAY
        return PcbLayerKind.MECHANICAL
    if ref.family == PcbLayerFamily.DIELECTRIC or (
        ref.v7_saved_layer_id is not None
        and is_v7_stack_dielectric(ref.v7_saved_layer_id)
    ):
        return PcbLayerKind.DIELECTRIC
    legacy = ref.legacy_layer
    if ref.family == PcbLayerFamily.MISC and legacy is not None:
        return _MISC_KINDS.get(legacy, PcbLayerKind.OTHER)
    return PcbLayerKind.OTHER


_MISC_KINDS: dict[PcbLayer, PcbLayerKind] = {
    PcbLayer.TOP_OVERLAY: PcbLayerKind.OVERLAY,
    PcbLayer.BOTTOM_OVERLAY: PcbLayerKind.OVERLAY,
    PcbLayer.TOP_PASTE: PcbLayerKind.SOLDER_PASTE,
    PcbLayer.BOTTOM_PASTE: PcbLayerKind.SOLDER_PASTE,
    PcbLayer.TOP_SOLDER: PcbLayerKind.SOLDER_MASK,
    PcbLayer.BOTTOM_SOLDER: PcbLayerKind.SOLDER_MASK,
    PcbLayer.DRILL_GUIDE: PcbLayerKind.DRILL_GUIDE,
    PcbLayer.DRILL_DRAWING: PcbLayerKind.DRILL_DRAWING,
    PcbLayer.KEEPOUT: PcbLayerKind.KEEP_OUT,
    PcbLayer.MULTI_LAYER: PcbLayerKind.MULTI_LAYER,
}


def _side_of(ref: PcbLayerRef) -> PcbLayerFace | None:
    """The board face a layer's own identity names; never its name."""
    if (
        ref.signal_kind == PcbSignalLayerKind.TOP
        or ref.legacy_layer in _SURFACE_TOP_LEGACY
    ):
        return PcbLayerFace.TOP
    if (
        ref.signal_kind == PcbSignalLayerKind.BOTTOM
        or ref.legacy_layer in _SURFACE_BOTTOM_LEGACY
    ):
        return PcbLayerFace.BOTTOM
    number = ref.number or 0
    if (
        ref.family == PcbLayerFamily.MECHANICAL
        and number >= _COVERLAY_OUTLINE_FIRST_MECHANICAL
    ):
        if (number - _COVERLAY_OUTLINE_FIRST_MECHANICAL) % 2 == 0:
            return PcbLayerFace.TOP
        return PcbLayerFace.BOTTOM
    return None


# The face of each sided LayerKindMapping role, such as Assembly Top.
_ROLE_SIDES: dict[MechanicalLayerKind, PcbLayerFace] = {
    **{
        kind: PcbLayerFace.TOP
        for kind in MechanicalLayerKind
        if kind.name.endswith("_TOP")
    },
    **{
        kind: PcbLayerFace.BOTTOM
        for kind in MechanicalLayerKind
        if kind.name.endswith("_BOTTOM")
    },
}


def _physical_sources(document: AltiumLayerStackDocument) -> list[AltiumStackLayer]:
    """
    The physical rows of every stack, merged top to bottom.

    A row a later stack repeats is taken once; a row only it holds follows the
    row before it there.
    """
    merged: list[AltiumStackLayer] = []
    for number, stack in enumerate(document.physical_stacks or ()):
        earlier = {_row_key(row): row for row in merged} if number else {}
        insert_at = 0
        for row in stack.layers:
            if _physical_family(
                row, in_flex=False
            ) is None and not _is_unclassified_row(row):
                continue
            seen = earlier.get(_row_key(row))
            if seen is not None:
                insert_at = merged.index(seen) + 1
                continue
            merged.insert(insert_at, row)
            insert_at += 1
    return merged


def _row_key(row: AltiumStackLayer) -> tuple[str, str, str]:
    return (row.registry_ref, row.display_name, row.source_record_id)


def _is_unclassified_row(row: AltiumStackLayer) -> bool:
    """A physical row the source types as physical but names no family for."""
    return _source_id(row.stackupx_type_id) in _OTHER_TYPE_IDS


def _physical_family(
    row: AltiumStackLayer, *, in_flex: bool
) -> PcbPhysicalRowFamily | None:
    """
    What a stack row is made of; None for a row that is not physical.

    Altium's own type pick, in its Layer Stack Manager: the advanced-layer
    flags, then the saved identity. An overlay is an overlay; a solder-mask
    layer is coverlay when it is Film or has a coverlay expansion and a flex
    substack holds it, else solder mask. A dielectric is a stiffener by its
    native state. A Board6 row's TypeId decides nothing: the StackupX adhesive
    over a native prepreg is the one override Altium accepts. A row only
    StackupX holds keeps its TypeId. Names are never read (the research note
    on physical stack rows).
    """
    if row.source_family == _STACKUPX_SOURCE_FAMILY:
        type_id = _source_id(row.stackupx_type_id)
        if type_id in _TYPE_FAMILIES:
            return _TYPE_FAMILIES[type_id]
    advanced = _ADVANCED_FAMILIES.get(row.family)
    if advanced is not None:
        return advanced
    if row.layer_id and is_v7_stack_dielectric(row.layer_id):
        return _dielectric_family(row)
    ref = _row_ref(row)
    if ref is not None:
        kind = _kind_of(ref)
        if kind is PcbLayerKind.SOLDER_MASK:
            if in_flex and _is_coverlay_film(row):
                return PcbPhysicalRowFamily.COVERLAY
            return PcbPhysicalRowFamily.SOLDER_MASK
        return _KIND_FAMILIES.get(kind)
    if row.copper_thickness_mils:
        return PcbPhysicalRowFamily.COPPER
    if row.dielectric_height_mils:
        return _dielectric_family(row)
    return None


def _dielectric_family(row: AltiumStackLayer) -> PcbPhysicalRowFamily:
    """A dielectric row: a stiffener by its native state, an adhesive by StackupX."""
    if row.is_stiffener:
        return PcbPhysicalRowFamily.STIFFENER
    if row.is_adhesive and row.dielectric_type != PcbDielectricType.CORE:
        return PcbPhysicalRowFamily.ADHESIVE
    return PcbPhysicalRowFamily.DIELECTRIC


def _is_coverlay_film(row: AltiumStackLayer) -> bool:
    """Film, or a positive coverlay expansion: Altium's bikini coverlay test."""
    if row.dielectric_type == PcbDielectricType.FILM:
        return True
    expansion = _length_nm(row.coverlay_expansion)
    return expansion is not None and expansion > 0


def _mechanical_pairs(board: object) -> list[tuple[PcbLayerRef, PcbLayerRef]]:
    """The board's mechanical layer pairs, `MECHPAIRnL1` then `MECHPAIRnL2`."""
    record = getattr(board, "raw_record", None)
    if not isinstance(record, Mapping):
        return []
    ends: dict[int, dict[str, PcbLayerRef]] = {}
    for key, value in record.items():
        match = _MECHPAIR_KEY.fullmatch(str(key))
        if match is None:
            continue
        ref = _token_ref(value)
        if ref is not None and ref.family == PcbLayerFamily.MECHANICAL:
            ends.setdefault(int(match.group("pair")), {})[match.group("end")] = ref
    return [
        (pair["1"], pair["2"])
        for _, pair in sorted(ends.items())
        if "1" in pair and "2" in pair and pair["1"] != pair["2"]
    ]


_MECHPAIR_KEY = re.compile(r"MECHPAIR(?P<pair>\d+)L(?P<end>[12])", re.IGNORECASE)


def _row_ref(row: AltiumStackLayer) -> PcbLayerRef | None:
    try:
        if row.layer_id:
            return PcbLayerRef.from_v7_saved_layer_id(row.layer_id)
        if row.legacy_layer_id:
            return PcbLayerRef.from_legacy(row.legacy_layer_id)
    except PcbLayerResolutionError:
        return None
    return None


def _row_thickness_nm(
    row: AltiumStackLayer,
    family: PcbPhysicalRowFamily,
    properties: Sequence[tuple[str, str, str]],
) -> int | None:
    """
    A row's thickness: its Board6 value on the internal-unit grid, else its
    StackupX `Thickness` text exactly.
    """
    if row.source_family != _STACKUPX_SOURCE_FAMILY:
        mils = (
            row.copper_thickness_mils
            if family in {PcbPhysicalRowFamily.COPPER, PcbPhysicalRowFamily.PLANE}
            else row.dielectric_height_mils
        )
        if mils is not None:
            return _mils_nm(mils)
    return _length_nm(_property(properties, "Thickness"))


def _mils_nm(mils: float) -> int | None:
    """
    Board6 mils, saved to 0.0001 mil, as nm through their internal units;
    None for a value that is not a finite number (Appz #739).
    """
    if not math.isfinite(mils):
        return None
    units = (Decimal(repr(mils)) * 10_000).to_integral_value(rounding=ROUND_HALF_UP)
    return internal_units_to_nm(int(units))


def _length_nm(text: object) -> int | None:
    """A saved length such as "1.4mil" or "0.035mm" as nm; a bare number is mils."""
    match = _LENGTH_TEXT.match(str(text or ""))
    if match is None:
        return None
    unit = (match.group("unit") or "mil").lower()
    try:
        value = Decimal(match.group("number")) * _NM_PER_LENGTH_UNIT[unit]
    except InvalidOperation:
        return None
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _float_text(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _placement_text(text: str) -> AltiumComponentPlacement | None:
    """A StackupX `ComponentPlacement`: its name, or the native integer older saves keep."""
    compact = re.sub(r"\s+", "", text)
    if compact.isdigit():
        try:
            return AltiumComponentPlacement(int(compact))
        except ValueError:
            return None
    return _PLACEMENT_NAMES.get(compact.casefold())


def _material_name(value: object) -> str | None:
    """A material name; a StackupX entity reference keeps only its name."""
    text = str(value or "").strip()
    match = _ENTITY_REFERENCE.match(text)
    if match is not None:
        text = match.group("name").strip()
    return text or None


def _argb(value: str) -> str | None:
    """A WPF colour as "#AARRGGBB"; a six-digit colour is opaque."""
    match = _COLOR_TEXT.match(value.strip())
    if match is None:
        return None
    digits = match.group("digits").upper()
    return "#" + ("FF" + digits if len(digits) == 6 else digits)


def _property(properties: Sequence[tuple[str, str, str]], name: str) -> str:
    return _property_token(properties, name)[1]


def _property_token(
    properties: Sequence[tuple[str, str, str]], name: str
) -> tuple[bool, str]:
    wanted = name.casefold()
    for property_name, _type_name, value in properties:
        if property_name.strip().casefold() == wanted:
            return True, value
    return False, ""


def _source_id(value: object) -> str:
    return str(value or "").strip().strip("{}").casefold()


_STACKUPX_SOURCE_FAMILY = "stackupx"
_COLOR_PROPERTY_NAMES = frozenset({"material.color", "materialcolor"})
_COLOR_TEXT = re.compile(r"^#(?P<digits>[0-9A-Fa-f]{8}|[0-9A-Fa-f]{6})$")
_ENTITY_REFERENCE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}:(?P<name>.*)$"
)
_PLACEMENT_NAMES = {
    "none": AltiumComponentPlacement.NONE,
    "bodyup": AltiumComponentPlacement.BODY_UP,
    "bodydown": AltiumComponentPlacement.BODY_DOWN,
}
# The StackupX properties a substack overrides, the row field each sets and
# how its text reads; Material.Color is read on its own.
_SUBSTACK_OVERRIDES: tuple[tuple[str, str, Callable[[str], object | None]], ...] = (
    ("Thickness", "thickness_nm", _length_nm),
    ("Material", "material", _material_name),
    ("DielectricConstant", "dielectric_constant", _float_text),
    ("LossTangent", "loss_tangent", _float_text),
    ("ComponentPlacement", "component_placement", _placement_text),
    ("CoverlayExpansion", "coverlay_expansion_nm", _length_nm),
)
_DIELECTRIC_FAMILIES = frozenset(
    {
        PcbPhysicalRowFamily.DIELECTRIC,
        PcbPhysicalRowFamily.ADHESIVE,
        PcbPhysicalRowFamily.STIFFENER,
    }
)
# Rows Altium gives no thickness.
_UNSIZED_FAMILIES = frozenset(
    {PcbPhysicalRowFamily.OVERLAY, PcbPhysicalRowFamily.SOLDER_PASTE}
)
# Stack document families that come only from Altium's advanced-layer flags
# or TypeIds, never from a name.
_ADVANCED_FAMILIES = {
    "surface_finish": PcbPhysicalRowFamily.SURFACE_FINISH,
    "plating": PcbPhysicalRowFamily.PLATING,
    "misc": PcbPhysicalRowFamily.MISC,
    "marking": PcbPhysicalRowFamily.MARKING,
}
# Each Layer Stack Manager TypeId and the row family it names; None marks a
# TypeId that is not a physical row.
_TYPE_FAMILIES: dict[str, PcbPhysicalRowFamily | None] = {
    StackupXLayerType.ABSTRACT.value: None,
    StackupXLayerType.UNKNOWN.value: None,
    StackupXLayerType.MECHANICAL.value: None,
    StackupXLayerType.BASE_DIELECTRIC.value: PcbPhysicalRowFamily.DIELECTRIC,
    StackupXLayerType.DIELECTRIC.value: PcbPhysicalRowFamily.DIELECTRIC,
    StackupXLayerType.CORE.value: PcbPhysicalRowFamily.DIELECTRIC,
    StackupXLayerType.PREPREG.value: PcbPhysicalRowFamily.DIELECTRIC,
    StackupXLayerType.OVERLAY.value: PcbPhysicalRowFamily.OVERLAY,
    StackupXLayerType.SOLDER_MASK.value: PcbPhysicalRowFamily.SOLDER_MASK,
    StackupXLayerType.BIKINI_COVERLAY.value: PcbPhysicalRowFamily.COVERLAY,
    StackupXLayerType.PASTE_MASK.value: PcbPhysicalRowFamily.SOLDER_PASTE,
    StackupXLayerType.COPPER_FOIL.value: PcbPhysicalRowFamily.COPPER,
    StackupXLayerType.COPPER_SIGNAL.value: PcbPhysicalRowFamily.COPPER,
    StackupXLayerType.INTERNAL_PLANE.value: PcbPhysicalRowFamily.PLANE,
    StackupXLayerType.SURFACE_FINISH.value: PcbPhysicalRowFamily.SURFACE_FINISH,
    StackupXLayerType.PLATING.value: PcbPhysicalRowFamily.PLATING,
    StackupXLayerType.ADHESIVE.value: PcbPhysicalRowFamily.ADHESIVE,
    StackupXLayerType.STIFFENER.value: PcbPhysicalRowFamily.STIFFENER,
    StackupXLayerType.MISC.value: PcbPhysicalRowFamily.MISC,
    StackupXLayerType.MARKING.value: PcbPhysicalRowFamily.MARKING,
}
# TypeIds that are physical rows of no family above: the abstract physical
# type and the printed-electronics types.
_OTHER_TYPE_IDS = frozenset(
    item.value
    for item in StackupXLayerType
    if item is StackupXLayerType.PHYSICAL or item.name.startswith("PRINTED_ELECTRONICS")
)
_KIND_FAMILIES = {
    PcbLayerKind.COPPER: PcbPhysicalRowFamily.COPPER,
    PcbLayerKind.PLANE: PcbPhysicalRowFamily.PLANE,
    PcbLayerKind.DIELECTRIC: PcbPhysicalRowFamily.DIELECTRIC,
    PcbLayerKind.SOLDER_MASK: PcbPhysicalRowFamily.SOLDER_MASK,
    PcbLayerKind.SOLDER_PASTE: PcbPhysicalRowFamily.SOLDER_PASTE,
    PcbLayerKind.OVERLAY: PcbPhysicalRowFamily.OVERLAY,
}


def _mechanical_number(ref: PcbLayerRef) -> int | None:
    if ref.family == PcbLayerFamily.MECHANICAL:
        return ref.number
    return None


def _replace_role(layer: PcbContextLayer, role: MechanicalLayerKind) -> PcbContextLayer:
    return replace(
        layer, mechanical_role=role, side=layer.side or _ROLE_SIDES.get(role)
    )


def _default_name(ref: PcbLayerRef) -> str:
    """Altium's display name for a layer no stack names."""
    if ref.legacy_layer is not None:
        return ref.legacy_layer.to_display_name()
    if ref.signal_kind == PcbSignalLayerKind.MID and ref.number is not None:
        return f"Mid-Layer {ref.number}"
    if ref.family == PcbLayerFamily.INTERNAL_PLANE and ref.number is not None:
        return f"Internal Plane {ref.number}"
    if ref.family == PcbLayerFamily.MECHANICAL and ref.number is not None:
        return f"Mechanical {ref.number}"
    return ref.token


def _is_known(ref: PcbLayerRef) -> bool:
    return ref.family not in {PcbLayerFamily.UNKNOWN, PcbLayerFamily.NO_LAYER}


def _normalize_token(token: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(token or "").upper())


def _vertices_mils(
    vertices: Iterable[object] | None,
) -> tuple[tuple[float, float], ...]:
    points: list[tuple[float, float]] = []
    for vertex in vertices or ():
        x_raw = getattr(vertex, "x_raw", None)
        y_raw = getattr(vertex, "y_raw", None)
        if x_raw is None or y_raw is None:
            continue
        points.append(
            (
                float(x_raw) / _INTERNAL_UNITS_PER_MIL,
                float(y_raw) / _INTERNAL_UNITS_PER_MIL,
            )
        )
    return tuple(points)


def _component_position_mils(component: object) -> tuple[float, float]:
    getter_x = getattr(component, "get_x_mils", None)
    getter_y = getattr(component, "get_y_mils", None)
    if callable(getter_x) and callable(getter_y):
        return float(getter_x()), float(getter_y())
    return 0.0, 0.0


def _contains(outline: Sequence[tuple[float, float]], x: float, y: float) -> bool:
    """Even-odd point-in-polygon over a closed outline."""
    if len(outline) < 3:
        return False
    inside = False
    previous = outline[-1]
    for current in outline:
        x1, y1 = previous
        x2, y2 = current
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
        previous = current
    return inside
