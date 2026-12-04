"""A Fab view's packages (decision 3, contract 2.10): one per footprint,
a component whose pins agree with a package's first component taking it,
one whose pin copper differs a numbered variant.

``package_table`` serves the view's ``packages()`` (every owner and
padstack) and its layer selections (the ones they name) alike.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import msgspec
from msgspec import UNSET

from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.fab.geometry.placed import shape_from_geometry
from altium_monkey.fab.view.padstacks import (
    PACKAGE_AGREEMENT_NM,
    _QUARTER_TURN,
    _Outline,
    _near,
    _outline,
    _record_placement,
    _reversed_ring,
    _rings_agree,
    _snapped,
)
from altium_monkey.fab.view.package_pins import PinSources, pin_extent, stated_shape
from altium_monkey.fab.view.plane_film import shape_polygon
from altium_monkey.fab.view.normalize import given
from altium_monkey.fab.view.normalize import round_nm
from altium_monkey.fab.view.units import pcb_internal_to_nm, pcb_mils_to_nm
from altium_monkey.fab_view_contracts.generated import (
    FabComponent,
    FabComponentPin,
    FabOwner,
    FabPackage,
    FabPackagePin,
    FabPadstack,
    FabPadstackLayer,
)
from altium_monkey.geom.affine_semantic_kernel import affine_inverse
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArea2D,
    GeomBounds2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
    GeomTrapezoid2D,
)

if TYPE_CHECKING:
    from altium_monkey.altium_record_pcb__component_body import AltiumPcbComponentBody
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_record_pcb__arc import AltiumPcbArc
    from altium_monkey.altium_record_pcb__fill import AltiumPcbFill
    from altium_monkey.altium_record_pcb__region import AltiumPcbRegion
    from altium_monkey.altium_record_pcb__track import AltiumPcbTrack
    from altium_monkey.fab.view.pcb_fab_view import (
        ComponentOccurrence,
        ComponentPin,
        PcbFabDiagnostic,
    )
# What the table reads of a component, an owner and a padstack: the view's
# answers, or a dump's of the same members.


@dataclass(frozen=True, slots=True)
class _PackagePin:
    """A component's pin as its package states it, with what decides
    whether two components' pins agree: its placement in the package's
    frame, unrounded, and its copper (its padstack's lands)."""

    stated: FabPackagePin
    placement: GeomAffine2D
    lands: tuple[_Outline, ...]
    # The width and height of its primitive in the package's frame: its
    # mask opening on its component's side, else its land.
    extent: tuple[float, float] | None


# A component's side and the layer key of its solder mask.
_MASK_KEYS = {"top": "TOPSOLDER", "bottom": "BOTTOMSOLDER"}


# A package rule no capture confirms yet: kept, and warned of.
PACKAGE_FACING_UNCONFIRMED = "package_facing_unconfirmed"


# The Components6 fields that split a package: the part's library reference
# (two parts of one footprint are two packages), the footprint's library
# source and the component's height. The footprint's description and whether
# the comment shows do not (contract 2.10).
def _record_key(item: ComponentOccurrence) -> tuple[object, ...]:
    """What of a component's record its package keeps: its part's library
    reference and its footprint's library source as saved, and its height in
    whole nanometres (none without one)."""

    record = getattr(item.source_object, "raw_record", None) or {}
    part = str(record.get("SOURCELIBREFERENCE", "") or "").strip()
    library = str(record.get("SOURCEFOOTPRINTLIBRARY", "") or "").strip()
    return (part, library, _record_length_nm(record.get("HEIGHT")))


def _record_length_nm(value: object) -> int | None:
    """A record length such as ``15.748mil`` or ``0.4mm`` in nanometres."""

    text = str(value or "").strip().lower()
    if not text:
        return None
    try:
        if text.endswith("mm"):
            return round_nm(float(text[:-2]) * 1_000_000.0)
        return pcb_mils_to_nm(text.removesuffix("mil"))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class _Footprints:
    """One document's footprint primitives by the component that owns them,
    each list in record order: 3D bodies, tracks, arcs, fills and regions;
    and the ids of the 3D models it embeds. Read once per document, so the
    table reads a component's own records only."""

    bodies: Mapping[object, Sequence[AltiumPcbComponentBody]]
    tracks: Mapping[object, Sequence[AltiumPcbTrack]]
    arcs: Mapping[object, Sequence[AltiumPcbArc]]
    fills: Mapping[object, Sequence[AltiumPcbFill]]
    regions: Mapping[object, Sequence[AltiumPcbRegion]]
    models: frozenset[str]


def _footprints(document: AltiumPcbDoc) -> _Footprints:
    def owned[T](records: Sequence[T]) -> dict[object, list[T]]:
        found: dict[object, list[T]] = {}
        for record in records:
            found.setdefault(getattr(record, "component_index", None), []).append(
                record
            )
        return found

    return _Footprints(
        owned(document.component_bodies),
        owned(document.tracks),
        owned(document.arcs),
        owned(document.fills),
        owned(document.regions),
        frozenset(str(getattr(model, "id", "")).upper() for model in document.models),
    )


def _document_footprints(
    found: dict[int, _Footprints], document: AltiumPcbDoc
) -> _Footprints:
    """A document's footprint index, read on its first component."""

    footprints = found.get(id(document))
    if footprints is None:
        footprints = found[id(document)] = _footprints(document)
    return footprints


@dataclass(frozen=True, slots=True)
class _Marks:
    """What of a footprint beyond its pads splits a package: the number of
    3D bodies projecting to each side, seen from the side the part faces
    (``near`` or ``far``), its own copper primitives in the package's frame,
    and whether the part is embedded in its cavity
    (``_embedded_in_cavity``)."""

    bodies: tuple[tuple[str, int], ...]
    copper: tuple[_CopperMark, ...]
    embedded: bool


@dataclass(frozen=True, slots=True)
class _CopperMark:
    """A footprint's own track, arc, fill or region on a copper layer: its
    kind, its layer as seen from the part (``mount``, ``opposite`` or the
    layer), its width (nm) and its points in the package's frame (a track's
    ends, an arc's centre and ends, a fill's corners, a region's vertices),
    unordered."""

    kind: str
    layer: str
    width: float
    points: tuple[tuple[float, float], ...]


def _footprint_marks(
    footprints: _Footprints,
    item: ComponentOccurrence,
    down: bool,
    embedded: bool,
) -> _Marks:
    """A component's footprint beyond its pads, as Altium's IPC-2581 tells
    packages apart. Its 3D bodies by the side each projects to
    (``BODYPROJECTION``: 0 top, 1 bottom) as seen from the side the part
    faces: a part flipped in Altium projects its bodies to its own side, so
    top and bottom parts share a package; a bottom or lower inner part whose
    bodies still project to the top does not; and a
    footprint with three bodies is not one with one. Its own copper strokes,
    arcs, fills and copper regions (keepouts and cutouts aside), placed in the package's frame
    on the layers they are saved on (a Top and a Bottom part whose strokes
    agree as seen from each part's side are two packages). Its other
    primitives do not split: overlay strokes, flipped designator and comment
    Texts. A part embedded in its cavity is apart from one that is not.
    Contract 2.10 has the captures."""

    sides: Counter[str] = Counter()
    for body in footprints.bodies.get(item.ordinal, ()):
        properties = dict(getattr(body, "properties", None) or {})
        bottom = str(properties.get("BODYPROJECTION", "0")).strip() == "1"
        sides["near" if bottom == down else "far"] += 1
    return _Marks(
        tuple(sorted(sides.items())),
        _footprint_copper(footprints, item),
        embedded,
    )


def _footprint_copper(
    footprints: _Footprints, item: ComponentOccurrence
) -> tuple[_CopperMark, ...]:
    ordinal = item.ordinal
    to_package = affine_inverse(item.local_to_board)

    def placed(x: float, y: float) -> tuple[float, float]:
        t = to_package
        # A board unit is 0.0001 mil, 2.54 nm; unrounded, as compared.
        nx, ny = float(x) * 2.54, float(y) * 2.54
        return (t.a * nx + t.c * ny + t.tx, t.b * nx + t.d * ny + t.ty)

    def relation(item: object) -> str | None:
        # A keepout is no copper: a Top and a Bottom part whose keepouts sit on
        # their own sides share a package.
        if getattr(item, "is_keepout", False):
            return None
        try:
            name = PcbLayer(int(cast(int, getattr(item, "layer", None)))).name
        except (TypeError, ValueError):
            return None
        if name not in ("TOP", "BOTTOM") and not name.startswith("MID"):
            return None
        return name

    marks: list[_CopperMark] = []
    for track in footprints.tracks.get(ordinal, ()):
        layer = relation(track)
        if layer is not None:
            ends = (
                placed(track.start_x, track.start_y),
                placed(track.end_x, track.end_y),
            )
            marks.append(
                _CopperMark(
                    "track", layer, float(pcb_internal_to_nm(track.width)), ends
                )
            )
    for arc in footprints.arcs.get(ordinal, ()):
        layer = relation(arc)
        if layer is not None:
            points = [placed(arc.center_x, arc.center_y)]
            for angle in (arc.start_angle, arc.end_angle):
                radians = math.radians(float(angle))
                points.append(
                    placed(
                        arc.center_x + arc.radius * math.cos(radians),
                        arc.center_y + arc.radius * math.sin(radians),
                    )
                )
            marks.append(
                _CopperMark(
                    "arc", layer, float(pcb_internal_to_nm(arc.width)), tuple(points)
                )
            )
    for fill in footprints.fills.get(ordinal, ()):
        layer = relation(fill)
        if layer is not None:
            cx = (fill.pos1_x + fill.pos2_x) / 2.0
            cy = (fill.pos1_y + fill.pos2_y) / 2.0
            radians = math.radians(float(fill.rotation or 0.0))
            corners = []
            for x, y in (
                (fill.pos1_x, fill.pos1_y),
                (fill.pos2_x, fill.pos1_y),
                (fill.pos2_x, fill.pos2_y),
                (fill.pos1_x, fill.pos2_y),
            ):
                dx, dy = x - cx, y - cy
                corners.append(
                    placed(
                        cx + dx * math.cos(radians) - dy * math.sin(radians),
                        cy + dx * math.sin(radians) + dy * math.cos(radians),
                    )
                )
            marks.append(_CopperMark("fill", layer, 0.0, tuple(corners)))
    for region in footprints.regions.get(ordinal, ()):
        # Only copper regions: a polygon cutout or board cutout a part owns is
        # no copper of its footprint.
        copper_region = (
            int(getattr(region, "kind", 0) or 0) == 0
            and not getattr(region, "is_board_cutout", False)
            and not getattr(region, "is_polygon_outline", False)
        )
        layer = relation(region) if copper_region else None
        if layer is not None:
            vertices = tuple(
                placed(vertex.x_mils * 10_000.0, vertex.y_mils * 10_000.0)
                for vertex in region.outline_vertices
            )
            marks.append(_CopperMark("region", layer, 0.0, vertices))
    return tuple(marks)


def _marks_agree(ours: _Marks, first: _Marks) -> bool:
    """Whether a footprint's bodies and own copper are a package's first's,
    each copper primitive one of the first's within the package bound."""

    if (
        ours.bodies != first.bodies
        or ours.embedded != first.embedded
        or len(ours.copper) != len(first.copper)
    ):
        return False
    unmatched = list(first.copper)
    for mark in ours.copper:
        match = next(
            (
                index
                for index, theirs in enumerate(unmatched)
                if _copper_mark_agrees(mark, theirs)
            ),
            None,
        )
        if match is None:
            return False
        del unmatched[match]
    return True


def _copper_mark_agrees(mine: _CopperMark, theirs: _CopperMark) -> bool:
    if (mine.kind, mine.layer, len(mine.points)) != (
        theirs.kind,
        theirs.layer,
        len(theirs.points),
    ) or abs(mine.width - theirs.width) > PACKAGE_AGREEMENT_NM:
        return False
    unmatched = list(theirs.points)
    for point in mine.points:
        match = next(
            (
                index
                for index, other in enumerate(unmatched)
                if _near(point, other, PACKAGE_AGREEMENT_NM)
            ),
            None,
        )
        if match is None:
            return False
        del unmatched[match]
    return True


# A footprint region of this kind defines its part's cavity.
_CAVITY_REGION_KIND = 4


def _embedded_in_cavity(
    footprints: _Footprints,
    item: ComponentOccurrence,
    component: FabComponent,
    copper: Mapping[str, int],
) -> bool:
    """Whether Altium's IPC-2581 packages the part as embedded in its cavity:
    mounted on an inner copper layer, with a cavity region in its footprint
    and a body naming a 3D model the board embeds. Such a part is a package
    apart from the footprint's parts that are not. Neither the cavity region
    nor the model alone splits one, nor both on the Top or Bottom layer, nor
    a cavity board region the part owns (contract 2.10)."""

    if component.placement_layer is UNSET:
        return False
    index = copper.get(component.placement_layer)
    if index is None or index in (1, len(copper)):
        return False
    ordinal = item.ordinal
    if not any(
        region.kind == _CAVITY_REGION_KIND
        for region in footprints.regions.get(ordinal, ())
    ):
        return False
    return any(
        str(dict(getattr(body, "properties", None) or {}).get("MODELID", "")).upper()
        in footprints.models
        for body in footprints.bodies.get(ordinal, ())
    )


def _copy_of(component: FabComponent) -> str | None:
    return component.copy if isinstance(component.copy, str) else None


def _on_middle_layer(component: FabComponent, copper: Mapping[str, int]) -> bool:
    """Whether the component is on the middle copper layer of an odd stack."""

    if component.placement_layer is UNSET:
        return False
    index = copper.get(component.placement_layer)
    return index is not None and len(copper) % 2 == 1 and 2 * index == len(copper) + 1


def _faces_down(component: FabComponent, copper: Mapping[str, int]) -> bool:
    """Whether Altium's IPC-2581 packages the component facing down: on the
    bottom side, or on an inner layer in the lower half of the copper stack
    (parts on the third and fourth of six copper layers face as the Bottom
    part does, the one on the second as the Top parts)."""

    if component.side == "bottom":
        return True
    if component.placement_layer is UNSET:
        return False
    index = copper.get(component.placement_layer)
    return index is not None and 2 * index > len(copper)


def _package_pin(
    pin: ComponentPin,
    stated: FabComponentPin,
    item: ComponentOccurrence,
    tables: tuple[Mapping[str, FabOwner], Mapping[str, FabPadstack], PinSources],
    component: FabComponent,
) -> _PackagePin:
    """A pin in its package's frame: its pad's record placement after the
    inverse of its component's; its copper compared whatever layer the
    component is mounted on; its extent by Altium's IPC-2581 rule
    (``package_pins``)."""

    owners, padstacks, sources = tables
    local_to_board = item.local_to_board

    placement = affine_inverse(local_to_board).compose(
        _record_placement(pin.source_pad)
    )
    owner = owners.get(stated.owner) if stated.owner is not UNSET else None
    padstack_id = owner.padstack if owner is not None else UNSET
    padstack = padstacks.get(padstack_id) if isinstance(padstack_id, str) else None
    layers = padstack.layers if padstack is not None else []
    identity = GeomAffine2D.identity()

    def framed(layer: FabPadstackLayer) -> GeomAffine2D:
        return identity if layer.placement is UNSET else layer.placement

    # The copper in the package's frame, whatever layer the component is on.
    lands = tuple(
        _outline("", layer.use, layer.shape, placement.compose(framed(layer)))
        for layer in layers
        if layer.use == "land"
    )
    mask_key = (
        _MASK_KEYS.get(component.side) if component.placement_layer is UNSET else None
    )
    primitive = next(
        (
            layer
            for layer in layers
            if layer.use == "mask" and layer.layer_key == mask_key
        ),
        next((layer for layer in layers if layer.use == "land"), None),
    )
    # The primitive's size, which the package's outline from its pins reads.
    extent = None
    if primitive is not None:
        box = shape_polygon(
            shape_from_geometry(primitive.shape, placement.compose(framed(primitive)))
        ).bounds
        extent = (box[2] - box[0], box[3] - box[1])
    shape = stated_shape(pin_extent(item, pin, sources), pin.local_to_component)
    linear = _snapped(placement.a, placement.b, placement.c, placement.d)
    stated_placement = GeomAffine2D(
        *linear, float(round_nm(placement.tx)), float(round_nm(placement.ty))
    )
    return _PackagePin(
        FabPackagePin(
            name=pin.number,
            placement=stated_placement,
            padstack=padstack_id,
            mount="through_hole" if pin.source_pad.hole_size > 0 else "smd",
            shape=given(shape),
        ),
        placement,
        lands,
        extent,
    )


def _pin_extent_outline(pins: Sequence[_PackagePin]) -> GeomPlanarRegion | None:
    """Altium's IPC-2581 outline of a footprint with no body and no overlay:
    a box centred on the footprint's origin, as wide as its widest
    pin primitive and as tall as its tallest, each pin's primitive its mask
    opening (its land without one), in the package's frame."""

    extents = [pin.extent for pin in pins if pin.extent is not None]
    if not extents:
        return None
    half_x = round_nm(max(width for width, _ in extents) / 2.0)
    half_y = round_nm(max(height for _, height in extents) / 2.0)
    if half_x <= 0 or half_y <= 0:
        return None
    corners = [
        (-half_x, -half_y),
        (half_x, -half_y),
        (half_x, half_y),
        (-half_x, half_y),
    ]
    return GeomPlanarRegion(
        outer=GeomRing2D(
            points=[GeomPoint2D(x, y) for x, y in corners],
            segs=[GeomPathSegmentLine() for _ in corners],
        ),
        holes=[],
    )


def _package_pins_agree(
    ours: Sequence[_PackagePin], first: Sequence[_PackagePin]
) -> bool:
    """Whether a component's pins are a package's: each pin one of the
    package's, by name and mount, with its copper, within the agreement bound
    of its place, whatever order the board saves the pads in."""

    if len(ours) != len(first):
        return False
    unmatched: dict[tuple[str, str], list[_PackagePin]] = {}
    for theirs in first:
        unmatched.setdefault((theirs.stated.name, theirs.stated.mount), []).append(
            theirs
        )
    for mine in ours:
        candidates = unmatched.get((mine.stated.name, mine.stated.mount), [])
        match = next(
            (
                index
                for index, theirs in enumerate(candidates)
                if _pin_agrees(mine, theirs)
            ),
            None,
        )
        if match is None:
            return False
        del candidates[match]
    return True


def _pin_agrees(mine: _PackagePin, theirs: _PackagePin) -> bool:
    """Whether two pins of one name have one copper at one place. A pin whose
    pad draws no copper on its board (a rigid-flex part's pad outside its
    substack) agrees by its place alone, as Altium packages the part with its
    footprint's others (contract 2.10)."""

    if (
        mine.lands
        and theirs.lands
        and (
            len(mine.lands) != len(theirs.lands)
            or not all(_copper_agrees(a, b) for a, b in zip(mine.lands, theirs.lands))
        )
    ):
        return False
    a, b = mine.placement, theirs.placement
    return math.hypot(a.tx - b.tx, a.ty - b.ty) <= PACKAGE_AGREEMENT_NM


# Primitives that a half turn and a mirror across their own x axis leave
# unchanged: only the direction of their x axis, up to a half turn, places
# them.
_AXIAL_PRIMITIVES = (GeomRectangle2D, GeomRoundedRectangle2D, GeomCapsule2D)
_AXIAL_TYPES = frozenset(kind.TYPE for kind in _AXIAL_PRIMITIVES)


def _copper_agrees(mine: _Outline, theirs: _Outline) -> bool:
    """Whether two pins' copper, in their package's frame, is one shape
    within the agreement bound, a mirrored or half-turned copy of a
    symmetric primitive included (the Bottom part and the inner parts
    facing down share one package)."""

    if mine.fixed != theirs.fixed or not _near(
        mine.center, theirs.center, PACKAGE_AGREEMENT_NM
    ):
        return False
    if mine.linear is not None and theirs.linear is not None:
        shape = msgspec.json.decode(mine.fixed)[2]
        # A rectangle chamfered at every corner (Altium's octagon) is axial too.
        axial = isinstance(shape, dict) and (
            shape.get("type") in _AXIAL_TYPES
            or (
                shape.get("type") == GeomChamferedRectangle2D.TYPE
                and len(shape.get("corners", ())) == 4
            )
        )
        a, b = mine.linear, theirs.linear
        if axial:
            # The x axis's direction, up to a half turn.
            same = (
                abs(a[0] - b[0]) <= _QUARTER_TURN and abs(a[1] - b[1]) <= _QUARTER_TURN
            )
            opposite = (
                abs(a[0] + b[0]) <= _QUARTER_TURN and abs(a[1] + b[1]) <= _QUARTER_TURN
            )
            if not (same or opposite):
                return False
        elif any(abs(x - y) > _QUARTER_TURN for x, y in zip(a, b)):
            return False
    elif (mine.linear is None) != (theirs.linear is None):
        return False
    for ring, other in zip(mine.rings, theirs.rings):
        if not (
            _rings_agree(ring, other, PACKAGE_AGREEMENT_NM)
            or _rings_agree(_reversed_ring(ring), other, PACKAGE_AGREEMENT_NM)
        ):
            return False
    return True


def package_table(
    components: Sequence[FabComponent],
    owners: Sequence[FabOwner],
    padstacks: Sequence[FabPadstack],
    occurrences: Mapping[str, ComponentOccurrence],
    documents: Mapping[str, AltiumPcbDoc],
    copper: Mapping[str, int],
    sources: PinSources | None = None,
) -> tuple[list[FabPackage], dict[str, str], list[PcbFabDiagnostic]]:
    """One package per footprint (decision 3, Altium's IPC-2581
    DifferentFootprints): a component whose pins agree with a package's
    first component takes it; one whose pin copper differs makes a
    numbered variant, ``<footprint>_<n>``. The packages, each component's
    package and the notes."""

    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    notes: list[PcbFabDiagnostic] = []
    assigned: dict[str, str] = {}
    by_owner = {owner.id: owner for owner in owners}
    by_padstack = {padstack.id: padstack for padstack in padstacks}
    tables = (by_owner, by_padstack, sources if sources is not None else PinSources())
    packages: list[FabPackage] = []
    groups: dict[str, list[tuple[FabPackage, list[_PackagePin], _Marks]]] = {}
    firsts: dict[str, ComponentOccurrence] = {}
    footprints: dict[int, _Footprints] = {}
    for component in components:
        item = occurrences[component.id]
        down = _faces_down(component, copper)
        if _on_middle_layer(component, copper):
            notes.append(
                PcbFabDiagnostic(
                    PACKAGE_FACING_UNCONFIRMED,
                    "warning",
                    f"{component.designator} is on the middle copper layer of an "
                    "odd stack: its package faces down, a choice no Altium "
                    "capture shows yet",
                    None,
                    item.source_object,
                    _copy_of(component),
                )
            )
        pins = [
            _package_pin(pin, stated, item, tables, component)
            for pin, stated in zip(item.pins, component.pins)
        ]
        found = _document_footprints(footprints, documents[component.id])
        marks = _footprint_marks(
            found,
            item,
            down,
            _embedded_in_cavity(found, item, component, copper),
        )
        variants = groups.setdefault(component.footprint, [])
        package = next(
            (
                package
                for package, first, first_marks in variants
                if _marks_agree(marks, first_marks)
                and _record_key(firsts[package.id]) == _record_key(item)
                and _package_pins_agree(pins, first)
            ),
            None,
        )
        if package is None:
            name = component.footprint
            if variants:
                name = f"{component.footprint}_{len(variants)}"
            outline = (
                item.package_outline
                or item.pinless_outline
                or _pin_extent_outline(pins)
            )
            stated_pins = tuple(pin.stated for pin in pins)
            pitch, pkg_box = _package_pitch_and_box(stated_pins, outline)
            package = FabPackage(
                id=f"package.{len(packages)}",
                name=name,
                pins=stated_pins,
                outline=outline if outline is not None else UNSET,
                height=component.height,
                pitch=pitch if pitch is not None else UNSET,
                box=pkg_box if pkg_box is not None else UNSET,
            )
            variants.append((package, pins, marks))
            packages.append(package)
            firsts[package.id] = item
        assigned[component.id] = package.id
    return packages, assigned, notes


def _rounded_isqrt(value: int) -> int:
    root = math.isqrt(value)
    return root + 1 if value > root * root + root else root


def _shape_bounds_nm(shape: GeomArea2D) -> tuple[int, int, int, int] | None:
    if isinstance(shape, GeomDisk2D):
        c, r = shape.center, shape.radius
        return (c.x - r, c.y - r, c.x + r, c.y + r)
    if isinstance(shape, GeomAnnulus2D):
        c, r = shape.center, shape.outer_radius
        return (c.x - r, c.y - r, c.x + r, c.y + r)
    if isinstance(
        shape, (GeomRectangle2D, GeomRoundedRectangle2D, GeomChamferedRectangle2D)
    ):
        c, w, h = shape.center, shape.width, shape.height
        return (c.x - w // 2, c.y - h // 2, c.x + (w - w // 2), c.y + (h - h // 2))
    if isinstance(shape, GeomCapsule2D):
        c, w, h = shape.center, shape.length, shape.width
        return (c.x - w // 2, c.y - h // 2, c.x + (w - w // 2), c.y + (h - h // 2))
    if isinstance(shape, GeomTrapezoid2D):
        c = shape.center
        w = shape.width + abs(shape.delta_x)
        h = shape.height + abs(shape.delta_y)
        return (c.x - w // 2, c.y - h // 2, c.x + (w - w // 2), c.y + (h - h // 2))
    if isinstance(shape, GeomPlanarRegion) and shape.outer.points:
        xs = [pt.x for pt in shape.outer.points]
        ys = [pt.y for pt in shape.outer.points]
        return (min(xs), min(ys), max(xs), max(ys))
    return None


def _min_pin_pitch(centers: Sequence[tuple[int, int]]) -> int | None:
    best_d2: int | None = None
    for i, (x0, y0) in enumerate(centers):
        for x1, y1 in centers[i + 1 :]:
            dx = x0 - x1
            dy = y0 - y1
            d2 = dx * dx + dy * dy
            if d2 > 0 and (best_d2 is None or d2 < best_d2):
                best_d2 = d2
    return _rounded_isqrt(best_d2) if best_d2 is not None else None


def _package_pitch_and_box(
    pins: Sequence[FabPackagePin],
    outline: GeomPlanarRegion | None,
) -> tuple[int | None, GeomBounds2D | None]:
    centers = [(round(pin.placement.tx), round(pin.placement.ty)) for pin in pins]
    pitch = _min_pin_pitch(centers)
    xs: list[int] = []
    ys: list[int] = []
    if outline is not None:
        xs.extend(pt.x for pt in outline.outer.points)
        ys.extend(pt.y for pt in outline.outer.points)
    for pin, (px, py) in zip(pins, centers, strict=True):
        xs.append(px)
        ys.append(py)
        if not isinstance(pin.shape, msgspec.UnsetType):
            box = _shape_bounds_nm(pin.shape)
            if box is not None:
                xs.extend((box[0], box[2]))
                ys.extend((box[1], box[3]))
    if not xs:
        return pitch, None
    return pitch, GeomBounds2D(
        Coordinate2D(min(xs), min(ys)), Coordinate2D(max(xs), max(ys))
    )
