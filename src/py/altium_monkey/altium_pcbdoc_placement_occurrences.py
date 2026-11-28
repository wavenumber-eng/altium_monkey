"""
One component placement with each footprint member's own net and identity.

`AltiumPcbDoc.place_component(...)` places a PcbLib footprint as
`add_component_from_pcblib(...)` does and gives each pad its own net, GUID
and unique ID (`PcbPadOccurrence`) and each other member its GUID and, for
copper, its net (`PcbMemberOccurrence`), by its index among the footprint's
records of its family. It returns a `PcbPlacedComponent` of live records at
those indexes.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeAlias

from .altium_pcb_enums import PcbGuidType
from .altium_record_pcb__net import AltiumPcbNet

if TYPE_CHECKING:
    from .altium_pcb_custom_shapes import AltiumPcbCustomPadLayerShape
    from .altium_pcbdoc_builder import PcbDocBuilder
    from .altium_pcblib import AltiumPcbFootprint
    from .altium_record_pcb__arc import AltiumPcbArc
    from .altium_pcb_component import AltiumPcbComponent
    from .altium_record_pcb__component_body import AltiumPcbComponentBody
    from .altium_record_pcb__fill import AltiumPcbFill
    from .altium_record_pcb__pad import AltiumPcbPad
    from .altium_record_pcb__region import AltiumPcbRegion
    from .altium_record_pcb__text import AltiumPcbText
    from .altium_record_pcb__track import AltiumPcbTrack
    from .altium_record_pcb__via import AltiumPcbVia

    CopperRecord: TypeAlias = (
        AltiumPcbTrack | AltiumPcbArc | AltiumPcbFill | AltiumPcbRegion | AltiumPcbVia
    )
    PlacedRecord: TypeAlias = CopperRecord | AltiumPcbText | AltiumPcbComponentBody

NetArgument: TypeAlias = AltiumPcbNet | str | None
MemberKind: TypeAlias = Literal["track", "arc", "fill", "region", "via", "text", "body"]

# The PrimitiveGuids types each member family's records save.
_GUID_TYPES: dict[MemberKind, tuple[PcbGuidType, ...]] = {
    "track": (PcbGuidType.TRACK,),
    "arc": (PcbGuidType.ARC,),
    "fill": (PcbGuidType.FILL,),
    "region": (PcbGuidType.REGION, PcbGuidType.SHAPEBASED_REGION),
    "via": (PcbGuidType.VIA,),
    "text": (PcbGuidType.TEXT,),
    "body": (PcbGuidType.COMPONENT_BODY, PcbGuidType.SHAPEBASED_COMPONENT_BODY),
}
_COPPER_KINDS: frozenset[MemberKind] = frozenset(
    {"track", "arc", "fill", "region", "via"}
)


@dataclass(frozen=True)
class PcbPadOccurrence:
    """
    What one placed pad holds of its own.

    Attributes:
        net: The pad's net (an `AltiumPcbNet` of the board, or a name, added
            when the board holds none), or `None` for none unless `pad_nets`
            nets it by number.
        guid: The pad's `PrimitiveGuids` GUID; derived when `None` or zero.
        unique_id: The pad's `UniqueIDPrimitiveInformation` ID, kept as
            given; derived when `None` or empty.
        body_guids: A custom pad's body GUIDs in the footprint's body order:
            its body Regions in the footprint's record order, whatever order
            the placement writes them in (a flipped pad's in stack order).
        locked: Place the pad locked; unlocked
            otherwise, as the placement places every footprint record.
    """

    net: NetArgument = None
    guid: uuid.UUID | None = None
    unique_id: str | None = None
    body_guids: Sequence[uuid.UUID | None] = ()
    locked: bool = False


@dataclass(frozen=True)
class PcbMemberOccurrence:
    """
    What one placed footprint member other than a pad holds of its own.

    Attributes:
        kind: `"track"`, `"arc"`, `"fill"`, `"region"`, `"via"`, `"text"` or
            `"body"`.
        index: The member's index among the footprint's records of `kind`;
            for `"text"`, among the placed Texts (the footprint's, then any
            designator or comment Text the placement adds). A custom pad's
            body Region takes none; its GUID goes in the pad's occurrence.
        net: The member's net, for copper (a track, arc, fill, region or
            via), added when the board holds none.
        guid: The member's `PrimitiveGuids` GUID; derived when `None` or zero.
    """

    kind: MemberKind
    index: int
    net: NetArgument = None
    guid: uuid.UUID | None = None


@dataclass
class PcbPlacedComponent:
    """
    A placed component and its footprint's members as live records, at the
    footprint's own indexes. A custom pad's body Regions hold `None` in
    `regions`; `pad_bodies` holds, at each pad's index, its body Regions in
    the footprint's body order, `None` for a body the placement left out (a
    paste or solder mask body), and nothing for an ordinary pad. `notes`
    holds what the placement noted without refusing it.
    """

    component: AltiumPcbComponent
    pads: list[AltiumPcbPad | None] = field(default_factory=list)
    pad_bodies: list[list[AltiumPcbRegion | None]] = field(default_factory=list)
    tracks: list[AltiumPcbTrack | None] = field(default_factory=list)
    arcs: list[AltiumPcbArc | None] = field(default_factory=list)
    fills: list[AltiumPcbFill | None] = field(default_factory=list)
    regions: list[AltiumPcbRegion | None] = field(default_factory=list)
    vias: list[AltiumPcbVia | None] = field(default_factory=list)
    texts: list[AltiumPcbText | None] = field(default_factory=list)
    bodies: list[AltiumPcbComponentBody | None] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _footprint_count(footprint: AltiumPcbFootprint, kind: MemberKind) -> int:
    match kind:
        case "track":
            return len(footprint.tracks)
        case "arc":
            return len(footprint.arcs)
        case "fill":
            return len(footprint.fills)
        case "region":
            return len(footprint.regions)
        case "via":
            return len(footprint.vias)
        case "text":
            return len(footprint.texts)
        case "body":
            return len(footprint.component_bodies)


def check_pad_occurrences(
    footprint: AltiumPcbFootprint, pads: Sequence[PcbPadOccurrence | None]
) -> None:
    """
    Refuse more pad occurrences than the footprint has pads, and more
    `body_guids` than a pad has bodies (none for an ordinary pad).
    """
    if len(pads) > len(footprint.pads):
        raise ValueError(
            f"{len(pads)} pad occurrences for a footprint of {len(footprint.pads)} pads"
        )
    for at, occurrence in enumerate(pads):
        if occurrence is None:
            continue
        shape = footprint.pads[at].custom_shape
        bodies = 0 if shape is None else len(shape.iter_layer_shapes())
        if len(occurrence.body_guids) > bodies:
            raise ValueError(
                f"pad {at} has {bodies} custom bodies; its occurrence gives "
                f"{len(occurrence.body_guids)} body_guids"
            )


def check_member_occurrences(
    footprint: AltiumPcbFootprint,
    members: Sequence[PcbMemberOccurrence],
    text_count: int,
) -> None:
    """
    Refuse a member occurrence past its family, of an unknown kind, twice,
    netted off copper, or naming a custom pad's body Region.
    """
    from .altium_pcbdoc_builder_placement import _custom_shape_region_ids

    bodies = _custom_shape_region_ids(footprint)
    seen: set[tuple[str, int]] = set()
    for member in members:
        if member.kind not in _GUID_TYPES:
            raise ValueError(f"unknown footprint member kind {member.kind!r}")
        count = (
            text_count
            if member.kind == "text"
            else _footprint_count(footprint, member.kind)
        )
        if not 0 <= member.index < count:
            raise ValueError(f"the footprint has no {member.kind} {member.index}")
        if member.kind == "region" and id(footprint.regions[member.index]) in bodies:
            raise ValueError(
                f"the footprint's region {member.index} is a custom pad's body; "
                "give its GUID in that pad's occurrence body_guids"
            )
        if member.net is not None and member.kind not in _COPPER_KINDS:
            raise ValueError(f"a {member.kind} takes no net")
        if (member.kind, member.index) in seen:
            raise ValueError(f"{member.kind} {member.index} has two occurrences")
        seen.add((member.kind, member.index))


@dataclass(frozen=True)
class PlacementStart:
    """The builder's family lengths and authored GUID rows before a placement."""

    lengths: Mapping[str, int]
    pad_unique_ids: int


def _builder_records(builder: PcbDocBuilder, kind: MemberKind) -> Sequence[object]:
    match kind:
        case "track":
            return builder.tracks
        case "arc":
            return builder.arcs
        case "fill":
            return builder.fills
        case "region":
            return builder.regions
        case "via":
            return builder.vias
        case "text":
            return builder.texts
        case "body":
            return builder.component_bodies


def placement_start(builder: PcbDocBuilder) -> PlacementStart:
    lengths = {kind: len(_builder_records(builder, kind)) for kind in _GUID_TYPES}
    lengths["pad"] = len(builder.pads)
    return PlacementStart(lengths, len(builder._authored_pad_unique_ids))


def _ordinary_region_indexes(footprint: AltiumPcbFootprint) -> list[int]:
    """The footprint Regions a placement copies as Regions: not a custom pad's bodies."""
    from .altium_pcbdoc_builder_placement import _custom_shape_region_ids

    bodies = _custom_shape_region_ids(footprint)
    return [
        index
        for index, region in enumerate(footprint.regions)
        if id(region) not in bodies
    ]


def placed_records(
    builder: PcbDocBuilder,
    footprint: AltiumPcbFootprint,
    start: PlacementStart,
    component: AltiumPcbComponent,
) -> PcbPlacedComponent:
    """The placed records at the footprint's indexes, as the placement added them."""
    placed = PcbPlacedComponent(component)
    placed.pads = list(builder.pads[start.lengths["pad"] :])
    placed.tracks = list(builder.tracks[start.lengths["track"] :])
    placed.arcs = list(builder.arcs[start.lengths["arc"] :])
    placed.fills = list(builder.fills[start.lengths["fill"] :])
    placed.vias = list(builder.vias[start.lengths["via"] :])
    placed.texts = list(builder.texts[start.lengths["text"] :])
    placed.bodies = list(builder.component_bodies[start.lengths["body"] :])
    ordinary = _ordinary_region_indexes(footprint)
    added = builder.regions[start.lengths["region"] :]
    placed.regions = [None] * len(footprint.regions)
    for index, region in zip(ordinary, added[len(added) - len(ordinary) :]):
        placed.regions[index] = region
    return placed


def _replace_guid(
    builder: PcbDocBuilder, kind: MemberKind, record: object, guid: uuid.UUID | None
) -> None:
    """Give an authored record its caller's GUID, both rows of a twinned record."""
    if guid is None or guid.int == 0:
        return
    records = _builder_records(builder, kind)
    index = next(at for at, held in enumerate(records) if held is record)
    for type_id in _GUID_TYPES[kind]:
        rows = [
            at
            for at, (held_type, _) in enumerate(builder._authored_primitive_guids)
            if held_type == type_id
        ]
        authored = index - (len(records) - len(rows))
        builder._warn_if_guid_held(type_id, guid)
        builder._authored_primitive_guids[rows[authored]] = (type_id, guid)


def _held_net(
    builder: PcbDocBuilder, net: NetArgument, width_mils: float
) -> int | None:
    """
    The index of the net an occurrence names, added when the board holds
    none, as `add_pad(net=)` and the other adds add one; `None` for no net
    or an empty name.
    """
    name = builder._net_name(net)
    if not name:
        return None
    builder.add_net(name, preferred_width_mils=width_mils)
    return builder._find_net_index(name)


def _pad_net_width_mils(pad: AltiumPcbPad) -> float:
    """A net made for a pad takes the pad's larger side, as `add_pad` makes one."""
    return float(pad._from_internal_units(max(int(pad.top_width), int(pad.top_height))))


def _as_copper(record: PlacedRecord) -> CopperRecord | None:
    """The record as copper (a track, arc, fill, region or via); `None` otherwise."""
    from .altium_record_pcb__arc import AltiumPcbArc
    from .altium_record_pcb__fill import AltiumPcbFill
    from .altium_record_pcb__region import AltiumPcbRegion
    from .altium_record_pcb__track import AltiumPcbTrack
    from .altium_record_pcb__via import AltiumPcbVia

    if isinstance(
        record,
        AltiumPcbTrack | AltiumPcbArc | AltiumPcbFill | AltiumPcbRegion | AltiumPcbVia,
    ):
        return record
    return None


def _member_net_width_mils(record: CopperRecord) -> float:
    """A net made for a member takes its own add's width: 10 mil for a fill or region."""
    from .altium_record_pcb__arc import AltiumPcbArc
    from .altium_record_pcb__track import AltiumPcbTrack
    from .altium_record_pcb__via import AltiumPcbVia

    if isinstance(record, AltiumPcbTrack | AltiumPcbArc):
        return float(record._from_internal_units(int(record.width)))
    if isinstance(record, AltiumPcbVia):
        return float(record.diameter_mils)
    return 10.0


def _apply_pad(
    builder: PcbDocBuilder,
    pad: AltiumPcbPad,
    ordinal: int,
    occurrence: PcbPadOccurrence,
    body_order: Sequence[int],
) -> None:
    net_index = _held_net(builder, occurrence.net, _pad_net_width_mils(pad))
    if net_index is not None:
        pad.net_index = net_index
    _replace_guid_of_pad(builder, pad, occurrence.guid)
    if occurrence.locked:
        pad.is_locked = True
    if occurrence.unique_id:
        builder._authored_pad_unique_ids[ordinal] = occurrence.unique_id
    pad_index = next(at for at, held in enumerate(builder.pads) if held is pad) + 1
    bodies = [
        region for region in builder.regions if _pad_index_of(region) == pad_index
    ]
    for body, footprint_body in zip(bodies, body_order):
        if footprint_body < len(occurrence.body_guids):
            _replace_guid(
                builder, "region", body, occurrence.body_guids[footprint_body]
            )


def _pad_index_of(region: AltiumPcbRegion) -> int | None:
    """A custom-pad body Region's one-based `PADINDEX`; `None` for another Region."""
    token = region.properties.get("PADINDEX")
    return None if token is None else int(float(token))


def _replace_guid_of_pad(
    builder: PcbDocBuilder, pad: AltiumPcbPad, guid: uuid.UUID | None
) -> None:
    if guid is None or guid.int == 0:
        return
    index = next(at for at, held in enumerate(builder.pads) if held is pad)
    rows = [
        at
        for at, (held_type, _) in enumerate(builder._authored_primitive_guids)
        if held_type == PcbGuidType.PAD
    ]
    authored = index - (len(builder.pads) - len(rows))
    builder._warn_if_guid_held(PcbGuidType.PAD, guid)
    builder._authored_primitive_guids[rows[authored]] = (PcbGuidType.PAD, guid)


def _footprint_body_position(
    footprint: AltiumPcbFootprint, shape: AltiumPcbCustomPadLayerShape
) -> int:
    """Where a pad body's Region sits among the footprint's Regions."""
    region = shape.region if shape.region is not None else shape.shape_region
    return next(
        (at for at, held in enumerate(footprint.regions) if held is region),
        len(footprint.regions),
    )


def placed_body_order(
    footprint: AltiumPcbFootprint,
    pad: AltiumPcbPad,
    written: Sequence[AltiumPcbCustomPadLayerShape],
) -> list[int]:
    """
    For each body the placement wrote for `pad`, in written order, its
    index in the pad's footprint body order (its body Regions in the
    footprint's record order).
    """
    custom_shape = pad.custom_shape
    if custom_shape is None:
        return []
    footprint_order = sorted(
        custom_shape.iter_layer_shapes(),
        key=lambda shape: _footprint_body_position(footprint, shape),
    )
    return [
        next(at for at, held in enumerate(footprint_order) if held is shape)
        for shape in written
    ]


def _pad_body_slots(
    builder: PcbDocBuilder,
    footprint_pad: AltiumPcbPad,
    pad: AltiumPcbPad | None,
    order: Sequence[int],
) -> list[AltiumPcbRegion | None]:
    """One placed pad's body Regions in the footprint's body order."""
    shape = footprint_pad.custom_shape
    if shape is None:
        return []
    slots: list[AltiumPcbRegion | None] = [None] * len(shape.iter_layer_shapes())
    if pad is None:
        return slots
    pad_index = next(i for i, held in enumerate(builder.pads) if held is pad) + 1
    written = [
        region for region in builder.regions if _pad_index_of(region) == pad_index
    ]
    for region, footprint_body in zip(written, order):
        slots[footprint_body] = region
    return slots


def placed_pad_bodies(
    builder: PcbDocBuilder,
    footprint: AltiumPcbFootprint,
    placed: PcbPlacedComponent,
    body_orders: Sequence[Sequence[int]],
) -> list[list[AltiumPcbRegion | None]]:
    """
    Each placed pad's body Regions in the footprint's body order, `None` for
    a body left out; `body_orders` gives each written body's footprint index.
    """
    return [
        _pad_body_slots(
            builder,
            footprint_pad,
            placed.pads[at] if at < len(placed.pads) else None,
            body_orders[at] if at < len(body_orders) else (),
        )
        for at, footprint_pad in enumerate(footprint.pads)
    ]


def check_locked_vias(
    footprint: AltiumPcbFootprint, locked_vias: Sequence[int]
) -> None:
    """Every locked via names one of the footprint's vias."""
    for index in locked_vias:
        if not 0 <= index < len(footprint.vias):
            raise ValueError(f"the footprint has no via {index}")


def lock_vias(placed: PcbPlacedComponent, locked_vias: Sequence[int]) -> None:
    """Lock the placed vias at `locked_vias`, the footprint's via indexes."""
    for index in locked_vias:
        via = placed.vias[index]
        if via is not None:
            via.is_locked = True


def apply_occurrences(
    builder: PcbDocBuilder,
    placed: PcbPlacedComponent,
    start: PlacementStart,
    pads: Sequence[PcbPadOccurrence | None],
    members: Sequence[PcbMemberOccurrence],
    body_orders: Sequence[Sequence[int]],
) -> None:
    """
    Give the placed records their occurrences' nets and identities; a
    custom pad's body GUIDs go to its bodies by `body_orders`, each pad's
    written bodies' footprint body indexes.
    """
    for at, occurrence in enumerate(pads):
        pad = placed.pads[at] if at < len(placed.pads) else None
        if occurrence is not None and pad is not None:
            order = body_orders[at] if at < len(body_orders) else ()
            _apply_pad(builder, pad, start.pad_unique_ids + at, occurrence, order)
    for member in members:
        record = _placed_member(placed, member)
        if record is None:
            continue
        copper = _as_copper(record)
        if copper is not None:
            net_index = _held_net(builder, member.net, _member_net_width_mils(copper))
            if net_index is not None:
                _set_member_net(builder, copper, net_index)
        _replace_guid(builder, member.kind, record, member.guid)
    builder._pads_dirty = True
    builder._regions_dirty = True
    builder._fills_dirty = True
    builder._vias_dirty = True
    builder._texts_dirty = True
    builder._component_bodies_dirty = True


def _placed_member(
    placed: PcbPlacedComponent, member: PcbMemberOccurrence
) -> PlacedRecord | None:
    match member.kind:
        case "track":
            return placed.tracks[member.index]
        case "arc":
            return placed.arcs[member.index]
        case "fill":
            return placed.fills[member.index]
        case "region":
            return placed.regions[member.index]
        case "via":
            return placed.vias[member.index]
        case "text":
            return placed.texts[member.index]
        case "body":
            return placed.bodies[member.index]


def _set_member_net(
    builder: PcbDocBuilder, record: CopperRecord, net_index: int
) -> None:
    from .altium_record_pcb__region import AltiumPcbRegion

    record.net_index = net_index
    if isinstance(record, AltiumPcbRegion):
        index = next(at for at, held in enumerate(builder.regions) if held is record)
        builder.shapebased_regions[index].net_index = net_index
