"""The padstacks of a Fab view's pads and vias (decision 2): each owner's
land, mask and paste shapes and its hole, in the owner's frame; owners of
equal definitions, within ``PADSTACK_AGREEMENT_NM``, share one padstack,
``padstack.<n>`` in the order its first owner appears.

``padstack_table`` serves the view's ``padstacks()`` (every copper, mask and
paste key) and its layer selections (the keys they state) alike.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

import msgspec
from msgspec import UNSET, UnsetType

from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab.geometry.placed import PLANE_CLEAR_KIND
from altium_monkey.fab.view.embedded_boards import child_board_view
from altium_monkey.fab.view.normalize import (
    AREA_TYPES,
    LayerAnswer,
    LayerEntry,
    Placement,
    SourceIds,
    source_ids,
    Source,
    is_identity,
    round_nm,
)
from altium_monkey.fab.view.units import pcb_internal_to_nm
from altium_monkey.fab_view_contracts.generated import (
    FabOwner,
    FabPadstack,
    FabPadstackHole,
    FabPadstackLayer,
    FabPadstackUse,
    FabSidePair,
    FabTestPoint,
)
from altium_monkey.geom.affine_semantic_kernel import affine_inverse
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomAnnulus2D,
    GeomArea2D,
    GeomDisk2D,
    GeomPathSegment2D,
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPlanarRegion,
    GeomRing2D,
)


def _reversed_ring(ring: Sequence[_Vertex]) -> tuple[_Vertex, ...]:
    """A ring walked the other way: each vertex with the segment that now
    leaves it (a mirrored outline)."""

    count = len(ring)
    return tuple(
        _Vertex(
            ring[(count - i) % count].point,
            _turned(ring[(count - i - 1) % count].segment),
            ring[(count - i - 1) % count].center,
        )
        for i in range(count)
    )


def _turned(segment: tuple[object, ...]) -> tuple[object, ...]:
    """A segment walked the other way: an arc's direction flips."""

    flip = {"cw": "ccw", "ccw": "cw"}
    return tuple(
        flip.get(item, item) if isinstance(item, str) else item for item in segment
    )


# What a pad's or via's land item is to its padstack, and the order of uses
# on one layer.
_PADSTACK_USES: dict[str, FabPadstackUse] = {
    "pad_land": "land",
    "via_land": "land",
    "mask_land": "mask",
    "paste_land": "paste",
}
_USE_ORDER: dict[str, int] = {
    "land": 0,
    "mask": 1,
    "paste": 2,
    "clear": 3,
    "thermal": 4,
}
# A padstack placement's coefficients this close to a quarter turn's are it;
# others are kept to this many decimals, so equal definitions compare equal.
_QUARTER_TURN = 1e-9
_COEFFICIENT_DECIMALS = 12
_ROUND_SHAPES = (GeomDisk2D, GeomAnnulus2D)


# Decision 2's bound: two definitions agree, and a padstack shape placed by
# its owner agrees with the owner's items, within this (nm).
PADSTACK_AGREEMENT_NM = 2.0

# Two parts of one footprint agree within this (nm): a board saves each part's
# primitives on its 0.0001 mil grid after turning them, half a step each way
# per part, so two parts may differ by the grid step's diagonal.
PACKAGE_AGREEMENT_NM = 2.54 * math.sqrt(2.0)


@dataclass(frozen=True, slots=True)
class _Outline:
    """A padstack shape as compared, in the owner's frame, unrounded: what
    must be equal (its layer, use and type, a primitive's dimensions), the
    linear part of a primitive's placement and its centre, or a region's
    rings, each a cycle of vertices (point, segment kind, arc centre)."""

    fixed: bytes
    linear: tuple[float, float, float, float] | None
    center: tuple[float, float] | None
    rings: tuple[tuple[_Vertex, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class _Vertex:
    point: tuple[float, float]
    segment: tuple[object, ...]
    center: tuple[float, float] | None


def _hole_use(plated: bool) -> str:
    return "hole plated" if plated else "hole"


def _outline(key: str, use: str, shape: GeomArea2D, to_owner: GeomAffine2D) -> _Outline:
    t = to_owner

    def point(x: float, y: float) -> tuple[float, float]:
        return (t.a * x + t.c * y + t.tx, t.b * x + t.d * y + t.ty)

    mirrored = t.a * t.d - t.b * t.c < 0.0

    def direction(value: str) -> str:
        return ({"cw": "ccw", "ccw": "cw"}.get(value, value)) if mirrored else value

    if isinstance(shape, GeomPlanarRegion):
        rings: list[tuple[_Vertex, ...]] = []
        for ring in (shape.outer, *shape.holes):
            vertices: list[_Vertex] = []
            for p, segment in zip(ring.points, ring.segs):
                center = None
                if isinstance(segment, GeomPathSegmentCircularArc):
                    center = point(segment.center[0], segment.center[1])
                    kind: tuple[object, ...] = (
                        "arc",
                        direction(segment.direction),
                        segment.major_arc,
                    )
                elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
                    kind = (
                        "radius",
                        segment.radius,
                        direction(segment.direction),
                        segment.major_arc,
                    )
                else:
                    kind = (type(segment).__name__,)
                vertices.append(_Vertex(point(p[0], p[1]), kind, center))
            rings.append(tuple(vertices))
        fixed = msgspec.json.encode((key, use, "region", [len(ring) for ring in rings]))
        return _Outline(fixed, None, None, tuple(rings))
    centred = msgspec.structs.replace(shape, center=Coordinate2D(x=0, y=0))
    fixed = msgspec.json.encode((key, use, centred))
    linear = None if isinstance(shape, _ROUND_SHAPES) else (t.a, t.b, t.c, t.d)
    return _Outline(fixed, linear, point(shape.center.x, shape.center.y))


def _stated_outlines(
    layers: Sequence[FabPadstackLayer], hole: FabPadstackHole | None
) -> list[_Outline]:
    """A padstack's shapes as stated, in its owner's frame."""

    identity = GeomAffine2D.identity()

    def placed(placement: GeomAffine2D | UnsetType) -> GeomAffine2D:
        return identity if placement is UNSET else placement

    outlines = [
        _outline(layer.layer_key, layer.use, layer.shape, placed(layer.placement))
        for layer in layers
    ]
    if hole is not None:
        outlines.append(
            _outline("", _hole_use(hole.plated), hole.shape, placed(hole.placement))
        )
    return outlines


def _near(
    a: tuple[float, float] | None,
    b: tuple[float, float] | None,
    bound: float = PADSTACK_AGREEMENT_NM,
) -> bool:
    if a is None or b is None:
        return a is b
    return math.hypot(a[0] - b[0], a[1] - b[1]) <= bound


def _rings_agree(
    ours: Sequence[_Vertex],
    stated: Sequence[_Vertex],
    bound: float = PADSTACK_AGREEMENT_NM,
) -> bool:
    """Whether two rings are one cycle within the agreement bound: the
    same vertices, segments and arc centres from some starting vertex,
    since a pad's saved outline may start anywhere."""

    count = len(ours)
    if count != len(stated):
        return False
    if count == 0:
        return True
    first = ours[0].point
    for start in range(count):
        # Only a vertex near our first can start the same cycle.
        if not _near(first, stated[start].point, bound):
            continue
        if all(
            ours[i].segment == stated[(start + i) % count].segment
            and _near(ours[i].point, stated[(start + i) % count].point, bound)
            and _near(ours[i].center, stated[(start + i) % count].center, bound)
            for i in range(count)
        ):
            return True
    return False


def _agrees(ours: Sequence[_Outline], stated: Sequence[_Outline]) -> bool:
    """Whether an owner's shapes are a padstack's: the same layers, uses,
    types and dimensions, the same turn, and every point within the
    agreement bound of the padstack's (decision 2)."""

    if len(ours) != len(stated):
        return False
    for mine, theirs in zip(ours, stated):
        if mine.fixed != theirs.fixed or (mine.linear is None) != (
            theirs.linear is None
        ):
            return False
        if mine.linear is not None and theirs.linear is not None:
            if any(
                abs(a - b) > _QUARTER_TURN for a, b in zip(mine.linear, theirs.linear)
            ):
                return False
        if not _near(mine.center, theirs.center):
            return False
        if not all(_rings_agree(a, b) for a, b in zip(mine.rings, theirs.rings)):
            return False
    return True


def _padstack_layer(
    key: str, use: FabPadstackUse, shape: GeomArea2D, to_owner: GeomAffine2D
) -> FabPadstackLayer:
    framed, placement = _in_frame(shape, to_owner)
    return FabPadstackLayer(layer_key=key, use=use, shape=framed, placement=placement)


def _in_frame(
    shape: GeomArea2D, to_owner: GeomAffine2D
) -> tuple[GeomArea2D, GeomAffine2D | UnsetType]:
    """A shape of the view, which ``to_owner`` places in its owner's frame,
    as a padstack states it: a primitive centred on its own origin with
    its rigid placement into the owner's frame (a disk or annulus only
    moved), or a region whose points are moved into the owner's frame."""

    if isinstance(shape, GeomPlanarRegion):
        placement = Placement(to_owner)
        return (
            GeomPlanarRegion(
                outer=_moved_ring(shape.outer, placement),
                holes=[_moved_ring(hole, placement) for hole in shape.holes],
            ),
            UNSET,
        )
    center = shape.center
    x = to_owner.a * center.x + to_owner.c * center.y + to_owner.tx
    y = to_owner.b * center.x + to_owner.d * center.y + to_owner.ty
    centred = msgspec.structs.replace(shape, center=Coordinate2D(x=0, y=0))
    if isinstance(shape, _ROUND_SHAPES):
        linear: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 1.0)
    else:
        linear = _snapped(to_owner.a, to_owner.b, to_owner.c, to_owner.d)
    placement = GeomAffine2D(*linear, float(round_nm(x)), float(round_nm(y)))
    return centred, UNSET if is_identity(placement) else placement


def _snapped(
    a: float, b: float, c: float, d: float
) -> tuple[float, float, float, float]:
    for exact in _CARDINAL_ROTATIONS.values():
        if all(
            abs(got - want) <= _QUARTER_TURN for got, want in zip((a, b, c, d), exact)
        ):
            return exact
    return cast(
        "tuple[float, float, float, float]",
        tuple(round(value, _COEFFICIENT_DECIMALS) for value in (a, b, c, d)),
    )


def _moved_ring(ring: GeomRing2D, placement: Placement) -> GeomRing2D:
    segments: list[GeomPathSegment2D] = []
    for segment in ring.segs:
        moved = placement.segment(segment)
        segments.append(moved if moved is not None else segment)
    return GeomRing2D(
        points=[placement.point(p[0], p[1]) for p in ring.points], segs=segments
    )


def _padstack_name(
    kind: str, layers: Sequence[FabPadstackLayer], hole: FabPadstackHole | None
) -> str:
    """A label: the first land's shape and size, and whether it has a hole."""

    land = next((layer.shape for layer in layers if layer.use == "land"), None)
    if land is None and layers:
        land = layers[0].shape
    if isinstance(land, GeomDisk2D):
        size = f"disk {2 * land.radius} nm"
    elif land is not None and hasattr(land, "width") and hasattr(land, "height"):
        size = f"{type(land).__name__.removeprefix('Geom').removesuffix('2D').lower()} "
        size += f"{getattr(land, 'width')}x{getattr(land, 'height')} nm"
    elif land is not None:
        size = type(land).__name__.removeprefix("Geom").removesuffix("2D").lower()
    else:
        size = "no land"
    return f"{kind} {size}" + (" with hole" if hole is not None else "")


@dataclass(frozen=True, slots=True)
class _Owned:
    """A pad or via the items name: its record, its record collection and
    index in its board, the copy that brought it, and its net."""

    record: AltiumPcbPad | AltiumPcbVia
    source: Source
    copy: str | None
    net: str | UnsetType


# A record's rotation of a multiple of 90 degrees as its exact matrix.
_CARDINAL_ROTATIONS = {
    0.0: (1.0, 0.0, 0.0, 1.0),
    90.0: (0.0, 1.0, -1.0, 0.0),
    180.0: (-1.0, 0.0, 0.0, -1.0),
    270.0: (0.0, -1.0, 1.0, 0.0),
}


def _record_placement(record: AltiumPcbPad | AltiumPcbVia) -> GeomAffine2D:
    """From a pad's or via's frame to its board: the record's centre in
    whole nanometres and its rotation (a via's is 0), exact for a multiple
    of 90 degrees."""

    x = float(pcb_internal_to_nm(int(record.x)))
    y = float(pcb_internal_to_nm(int(record.y)))
    degrees = (
        float(record.rotation or 0.0) % 360.0
        if isinstance(record, AltiumPcbPad)
        else 0.0
    )
    linear = _CARDINAL_ROTATIONS.get(degrees)
    if linear is None:
        radians = math.radians(degrees)
        cos, sin = math.cos(radians), math.sin(radians)
        linear = (cos, sin, -sin, cos)
    return GeomAffine2D(*linear, x, y)


def _test_point(record: AltiumPcbPad | AltiumPcbVia) -> FabTestPoint | None:
    """A pad's or via's four test point flags, or None when none is set."""

    if isinstance(record, AltiumPcbPad):
        assembly = (record.is_assy_test_point_top, record.is_assy_test_point_bottom)
    else:
        assembly = (record.is_assy_testpoint_top, record.is_assy_testpoint_bottom)
    fabrication = (record.is_test_fab_top, record.is_test_fab_bottom)
    if not any((*fabrication, *assembly)):
        return None
    return FabTestPoint(
        fabrication=FabSidePair(top=bool(fabrication[0]), bottom=bool(fabrication[1])),
        assembly=FabSidePair(top=bool(assembly[0]), bottom=bool(assembly[1])),
    )


# The board.


if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView


# A land's use of its padstack on one layer: its key, its use, its shape and
# its placement on the board.
type LandUse = tuple[str, FabPadstackUse, GeomArea2D, GeomAffine2D]
# An owner's hole: its shape, its placement on the board and its plating.
type OwnedHole = tuple[GeomArea2D, GeomAffine2D, bool]


def padstack_table(
    owners: Sequence[tuple[str, str, GeomAffine2D]],
    uses: Mapping[str, Sequence[LandUse]],
    holes: Mapping[str, OwnedHole],
    order: Mapping[str, int],
) -> tuple[list[FabPadstack], dict[str, str]]:
    """Each owner's padstack (``owners``: id, kind and placement on the
    board, in their order): the shapes of its land uses, each in its own
    frame with its rigid placement into the owner's, ordered by layer
    (``order``) and use, and its hole; owners of equal definitions share
    one; an owner that draws nothing has none. The padstacks, and each
    owner's padstack id."""

    padstacks: list[FabPadstack] = []
    assigned: dict[str, str] = {}
    # Each padstack's id and its stated shapes, to compare an owner's
    # shapes with; the first padstack it agrees with is its own.
    groups: list[tuple[str, list[_Outline]]] = []
    for owner, kind, placement in owners:
        inverse = affine_inverse(placement)
        framed: list[LandUse] = sorted(
            (
                (key, use, shape, inverse.compose(transform))
                for key, use, shape, transform in uses.get(owner, ())
            ),
            key=lambda item: (order.get(item[0], len(order)), _USE_ORDER[item[1]]),
        )
        layers = [_padstack_layer(*item) for item in framed]
        exact = [_outline(*item) for item in framed]
        hole = None
        owned_hole = holes.get(owner)
        if owned_hole is not None:
            shape, transform, plated = owned_hole
            to_owner = inverse.compose(transform)
            hole_shape, hole_placement = _in_frame(shape, to_owner)
            hole = FabPadstackHole(
                shape=hole_shape, placement=hole_placement, plated=plated
            )
            exact.append(_outline("", _hole_use(plated), shape, to_owner))
        if not layers and hole is None:
            # An owner that draws nothing has no padstack: an empty one states
            # no item (IPC-2581 writes nothing for such a pad).
            continue
        padstack = next(
            (padstack for padstack, stated in groups if _agrees(exact, stated)),
            None,
        )
        if padstack is None:
            padstack = f"padstack.{len(padstacks)}"
            groups.append((padstack, _stated_outlines(layers, hole)))
            padstacks.append(
                FabPadstack(
                    id=padstack,
                    name=_padstack_name(kind, layers, hole),
                    layers=tuple(layers),
                    hole=hole if hole is not None else UNSET,
                )
            )
        assigned[owner] = padstack
    return padstacks, assigned


@dataclass(frozen=True, slots=True)
class OwnerRecord:
    """One pad or via of the board or of a copy (``flatten``): its owner id
    (``pad.12``, ``<copy>/via.3``), its record, collection and index in its
    board, its copy, its record's net, component and pin, its placement on
    the board and its test point flags."""

    id: str
    kind: Literal["pad", "via"]
    record: AltiumPcbPad | AltiumPcbVia
    source: Source
    copy: str | None
    net: str | UnsetType
    component: str | UnsetType
    pin: str | UnsetType
    placement: GeomAffine2D
    test_point: FabTestPoint | None


def owner_records(view: FabView) -> tuple[OwnerRecord, ...]:
    """Every pad and via: the board's own pads, then its vias, each in
    record order, then each copy's, in copy order, placed by the copy."""

    draw = view._draw
    found = list(_board_owners(draw._pcbdoc, None, None))
    for occurrence, _ in view._copies():
        child = child_board_view(draw, occurrence)
        if child is not None:
            found.extend(
                _board_owners(child._pcbdoc, occurrence.id, occurrence.to_panel)
            )
    return tuple(found)


def _board_owners(
    document: AltiumPcbDoc, copy: str | None, to_panel: GeomAffine2D | None
) -> list[OwnerRecord]:
    nets = list(document.nets)
    found: list[OwnerRecord] = []
    kinds: tuple[
        tuple[Literal["pad", "via"], Sequence[AltiumPcbPad | AltiumPcbVia]], ...
    ] = (
        ("pad", document.pads),
        ("via", document.vias),
    )
    for kind, records in kinds:
        for index, record in enumerate(records):
            found.append(_owner_record(kind, index, record, nets, copy, to_panel))
    return found


def _whole_offset(placement: GeomAffine2D) -> GeomAffine2D:
    """A placement with its offset in whole nanometres, half to even."""

    tx, ty = float(round_nm(placement.tx)), float(round_nm(placement.ty))
    if tx == placement.tx and ty == placement.ty:
        return placement
    return GeomAffine2D(
        a=placement.a, b=placement.b, c=placement.c, d=placement.d, tx=tx, ty=ty
    )


def _owner_record(
    kind: Literal["pad", "via"],
    index: int,
    record: AltiumPcbPad | AltiumPcbVia,
    nets: Sequence[object],
    copy: str | None,
    to_panel: GeomAffine2D | None,
) -> OwnerRecord:
    owner = f"{kind}.{index}"
    placement = _record_placement(record)
    if to_panel is not None:
        placement = to_panel.compose(placement)
    component = getattr(record, "component_index", None)
    component_id = None if component is None else f"component.{int(component)}"
    pin = getattr(record, "designator", "") if kind == "pad" else ""
    net_index = getattr(record, "net_index", None)
    net = (
        str(getattr(nets[net_index], "name"))
        if isinstance(net_index, int) and 0 <= net_index < len(nets)
        else None
    )
    return OwnerRecord(
        id=owner if copy is None else f"{copy}/{owner}",
        kind=kind,
        record=record,
        source=(kind, index),
        copy=copy,
        net=_scoped(net, copy),
        component=_scoped(component_id, copy),
        pin=pin if isinstance(pin, str) and pin else UNSET,
        placement=placement,
        test_point=_test_point(record),
    )


def _scoped(value: str | None, copy: str | None) -> str | UnsetType:
    if value is None:
        return UNSET
    return value if copy is None else f"{copy}/{value}"


def owns(entry: LayerEntry) -> bool:
    """Whether a draw item notes its pad or via as an owner: a land's or a
    plane clear's area."""

    return (
        entry.kind.endswith("_land") or entry.kind == PLANE_CLEAR_KIND
    ) and isinstance(getattr(entry.item, "geometry", None), AREA_TYPES)


def owner_of(item: object, ids: SourceIds) -> str | None:
    """The owner id of a draw item's pad or via, prefixed by its copy."""

    record = getattr(item, "source_object", None)
    source = ids.ref(record)
    if source is None or not isinstance(record, AltiumPcbPad | AltiumPcbVia):
        return None
    copy = getattr(item, "board_copy", None)
    owner = f"{source[0]}.{source[1]}"
    return f"{copy}/{owner}" if copy is not None else owner


def land_uses(
    key: str, answer: LayerAnswer, ids: SourceIds, uses: dict[str, list[LandUse]]
) -> None:
    """A layer key's land uses, by owner, in draw order."""

    for entry in answer.entries:
        use = _PADSTACK_USES.get(entry.kind)
        if use is None or not owns(entry):
            continue
        owner = owner_of(entry.item, ids)
        if owner is not None:
            uses.setdefault(owner, []).append(
                (
                    key,
                    use,
                    cast(GeomArea2D, getattr(entry.item, "geometry")),
                    cast(GeomAffine2D, getattr(entry.item, "source_to_board")),
                )
            )


@dataclass(frozen=True, slots=True)
class PadstacksPart:
    padstacks: tuple[FabPadstack, ...]
    assigned: Mapping[str, str]


def padstacks_part(view: FabView) -> PadstacksPart:
    """Every owner's padstack, over every copper, mask and paste key (its
    numbered films included) and the holes."""

    ids = source_ids(view._draw)
    uses: dict[str, list[LandUse]] = {}
    for row in view._read_rows():
        if row.role in ("conductor", "solder_mask", "paste"):
            land_uses(row.key, view._answer(row.key), ids, uses)
    holes: dict[str, OwnedHole] = {}
    for entry in view._holes_part().entries:
        hole = entry.drawn
        owner = owner_of(hole, ids)
        if entry.item is not None and owner is not None and hole.pair != "backdrill":
            holes.setdefault(
                owner, (hole.geometry, hole.source_to_board, bool(hole.plated))
            )
    order = {row.key: place for place, row in enumerate(view.layers())}
    owners = [(item.id, item.kind, item.placement) for item in view._owner_records()]
    padstacks, assigned = padstack_table(owners, uses, holes, order)
    return PadstacksPart(tuple(padstacks), assigned)


def owners_part(view: FabView) -> tuple[FabOwner, ...]:
    """Every pad and via as an owner, with its padstack."""

    part = view._padstacks_part()
    names = {padstack.id: padstack.name for padstack in part.padstacks}
    found: list[FabOwner] = []
    for item in view._owner_records():
        padstack = part.assigned.get(item.id)
        found.append(
            FabOwner(
                id=item.id,
                kind=item.kind,
                net=item.net,
                copy=item.copy if item.copy is not None else UNSET,
                component=item.component,
                pin=item.pin,
                # A copy's composed offset in whole nanometres, as every
                # stated placement offset (``stated_placement``); its padstack
                # is read in the exact frame.
                placement=_whole_offset(item.placement),
                padstack=padstack if padstack is not None else UNSET,
                padstack_name=names.get(padstack, "") if padstack else "",
                test_point=item.test_point if item.test_point is not None else UNSET,
            )
        )
    return tuple(found)
