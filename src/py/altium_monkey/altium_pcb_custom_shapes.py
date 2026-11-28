"""
Typed PCB custom-pad shape support.

This module covers two related layers:

1. `PcbDoc` `CustomShapes/Data` stream records, which currently identify pad
   primitive indices that carry custom pad geometry semantics.
2. Semantic custom-pad linking on top of the raw pad + region/arc primitives
   used by the existing parser model.

The current on-disk `PcbLib` fixtures do not carry a `CustomShapes/*` stream,
so `PcbLib` support is inferred from the stored anchor pad plus local contour
primitives. That preserves round-trip fidelity while giving downstream tools a
first-class semantic object to consume.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from collections.abc import Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from .altium_pcb_mask_paste_rules import (
    get_pad_mask_expansion_iu,
    get_pad_paste_expansion_iu,
)
from .altium_pcb_property_helpers import (
    parse_pcb_int_token as _parse_int_token,
    parse_pcb_property_payload,
    PcbLengthPrefixedPropertyRecordMixin,
)
from .altium_pcb_text_codec import encode_pcb_ansi
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer

if TYPE_CHECKING:
    from .altium_pcb_extended_primitive_information import (
        AltiumPcbExtendedPrimitiveInformation,
    )


class AltiumPcbCustomShapeRecord(PcbLengthPrefixedPropertyRecordMixin):
    """
    Typed wrapper for one `CustomShapes/Data` record.
    """

    def __init__(self) -> None:
        self.properties: dict[str, str] = {}
        self.primitive_index: int | None = None
        self.raw_record_payload: bytes | None = None
        self._typed_signature_at_parse: tuple | None = None
        self._properties_raw_signature: tuple | None = None

    @classmethod
    def from_payload(cls, payload: bytes) -> "AltiumPcbCustomShapeRecord":
        item = cls()
        item.raw_record_payload = bytes(payload)
        item.properties = parse_pcb_property_payload(payload)
        item._load_typed_fields_from_properties()
        item._typed_signature_at_parse = item._typed_signature()
        item._properties_raw_signature = item._properties_signature()
        return item

    def _load_typed_fields_from_properties(self) -> None:
        props = self.properties or {}
        self.primitive_index = _parse_int_token(props.get("PRIMITIVEINDEX", ""))

    def _sync_typed_fields_to_properties(self) -> None:
        props = dict(self.properties or {})
        if self.primitive_index is None and "PRIMITIVEINDEX" not in props:
            props.pop("PRIMITIVEINDEX", None)
        else:
            props["PRIMITIVEINDEX"] = (
                "" if self.primitive_index is None else str(int(self.primitive_index))
            )
        self.properties = props

    def _typed_signature(self) -> tuple:
        return (self.primitive_index,)

    def _properties_signature(self) -> tuple:
        return tuple(
            (str(key), str(value)) for key, value in (self.properties or {}).items()
        )


def parse_custom_shapes_stream(raw: bytes) -> list[AltiumPcbCustomShapeRecord]:
    """
    Parse a `CustomShapes/Data` stream into typed records.
    """
    out: list[AltiumPcbCustomShapeRecord] = []
    pos = 0
    total = len(raw or b"")
    while pos + 4 <= total:
        record_len = int.from_bytes(raw[pos : pos + 4], byteorder="little")
        pos += 4
        # A zero-length record is framed and kept as a record with no
        # fields; only a length past the stream end stops the walk.
        if pos + record_len > total:
            break
        payload = raw[pos : pos + record_len]
        pos += record_len
        out.append(AltiumPcbCustomShapeRecord.from_payload(payload))
    return out


@dataclass
class AltiumPcbCustomPadLayerShape:
    """
    One layer-specific custom-pad geometry attachment.
    """

    layer: int | None = None
    shape_kind: int | None = None
    source_record: AltiumPcbCustomShapeRecord | None = None
    region: object | None = None
    shape_region: object | None = None
    arcs: list[object] = field(default_factory=list)

    @property
    def geometry_primitives(self) -> list[object]:
        items: list[object] = []
        if self.region is not None:
            items.append(self.region)
        items.extend(self.arcs)
        return items


@dataclass
class AltiumPcbCustomPadShape:
    """
    First-class semantic custom-pad object attached to an anchor pad.
    """

    source: str
    anchor_pad_index: int | None = None
    layer_shapes: dict[int, AltiumPcbCustomPadLayerShape] = field(default_factory=dict)
    saved_bodies: list[AltiumPcbCustomPadLayerShape] = field(default_factory=list)

    def stored_bodies(self) -> tuple[AltiumPcbCustomPadLayerShape, ...]:
        """
        Every body the pad saves, in saved record order, each with its layer.

        A board pad's bodies are its Regions linked by `PADINDEX`, on any
        layer, copper, paste or solder mask alike; they are kept as saved for
        a faithful round trip.
        """
        return tuple(self.saved_bodies)

    def effective_shape(self) -> AltiumPcbCustomPadLayerShape | None:
        """
        The body Altium uses as the pad's one shape: its last saved body.

        Altium links each `PADINDEX` Region to its pad in record order and
        the last one becomes the pad's shape, whatever its layer. It draws
        that shape on the pad's copper and opens the pad's paste and solder
        mask from it with the pad's own expansions; it reads no separate
        paste or solder body.
        """
        return self.saved_bodies[-1] if self.saved_bodies else None

    @staticmethod
    def _key_for_layer(layer: int | None) -> int:
        return int(layer) if layer is not None else -1

    @property
    def primary_layer_shape(self) -> AltiumPcbCustomPadLayerShape | None:
        if not self.layer_shapes:
            return None
        for layer_id in (
            PcbLayer.TOP.value,
            PcbLayer.BOTTOM.value,
            PcbLayer.TOP_PASTE.value,
            PcbLayer.BOTTOM_PASTE.value,
            PcbLayer.TOP_SOLDER.value,
            PcbLayer.BOTTOM_SOLDER.value,
        ):
            item = self.layer_shapes.get(self._key_for_layer(layer_id))
            if item is not None:
                return item
        first_key = sorted(self.layer_shapes)[0]
        return self.layer_shapes[first_key]

    @property
    def layer(self) -> int | None:
        item = self.primary_layer_shape
        return None if item is None else item.layer

    @property
    def shape_kind(self) -> int | None:
        item = self.primary_layer_shape
        return None if item is None else item.shape_kind

    @property
    def source_record(self) -> AltiumPcbCustomShapeRecord | None:
        item = self.primary_layer_shape
        return None if item is None else item.source_record

    @property
    def region(self) -> object | None:
        item = self.primary_layer_shape
        return None if item is None else item.region

    @property
    def shape_region(self) -> object | None:
        item = self.primary_layer_shape
        return None if item is None else item.shape_region

    @property
    def arcs(self) -> list[object]:
        item = self.primary_layer_shape
        return [] if item is None else list(item.arcs)

    @property
    def geometry_primitives(self) -> list[object]:
        items: list[object] = []
        for item in self.iter_layer_shapes():
            items.extend(item.geometry_primitives)
        return items

    def get_layer_shape(self, layer: int | None) -> AltiumPcbCustomPadLayerShape | None:
        return self.layer_shapes.get(self._key_for_layer(layer))

    def iter_layer_shapes(self) -> list[AltiumPcbCustomPadLayerShape]:
        return [self.layer_shapes[key] for key in sorted(self.layer_shapes)]

    def add_layer_shape(
        self,
        *,
        layer: int | None,
        shape_kind: int | None,
        source_record: AltiumPcbCustomShapeRecord | None,
        region: object | None,
        shape_region: object | None = None,
        arcs: list[object] | None = None,
    ) -> None:
        key = self._key_for_layer(layer)
        body = AltiumPcbCustomPadLayerShape(
            layer=layer,
            shape_kind=shape_kind,
            source_record=source_record,
            region=region,
            shape_region=shape_region,
            arcs=list(arcs or []),
        )
        self.layer_shapes[key] = body
        # The bodies in the order they are attached; a board reader resets
        # them to the saved record order.
        self.saved_bodies = [
            item for item in self.saved_bodies if item.region is not region
        ]
        self.saved_bodies.append(body)


def serialize_custom_shapes_stream(records: list[AltiumPcbCustomShapeRecord]) -> bytes:
    """
    Serialize typed `CustomShapes/Data` records.
    """
    data = bytearray()
    for item in records:
        data.extend(item.serialize_record())
    return bytes(data)


# The one comparison tolerance, 100 nm (0.0001 mm), in mils.
_TOLERANCE_MILS = 0.1 / 25.4


def _distance_to_segment(
    x: float, y: float, a: tuple[float, float], b: tuple[float, float]
) -> float:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    length_squared = dx * dx + dy * dy
    t = 0.0
    if length_squared > 0.0:
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length_squared))
    return math.hypot(x - (ax + t * dx), y - (ay + t * dy))


def _point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    """
    Whether a point lies inside a polygon or within 100 nm of its boundary.

    A point on an edge counts as inside: a zero-tolerance ray cast put a pad
    centre on a body's right or top edge outside it (Appz #739, row PF-3).
    """
    inside = False
    if len(polygon) < 3:
        return False
    if any(
        _distance_to_segment(x, y, polygon[index - 1], polygon[index])
        <= _TOLERANCE_MILS
        for index in range(len(polygon))
    ):
        return True
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        intersects = ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def _region_polygon_vertices_mils(region: object) -> list[tuple[float, float]]:
    verts = list(getattr(region, "outline_vertices", None) or [])
    if verts:
        return [(float(v.x_mils), float(v.y_mils)) for v in verts]

    outline = list(getattr(region, "outline", None) or [])
    if outline:
        if len(outline) >= 2:
            first = outline[0]
            last = outline[-1]
            if int(getattr(first, "x", 0)) == int(getattr(last, "x", 0)) and int(
                getattr(first, "y", 0)
            ) == int(getattr(last, "y", 0)):
                outline = outline[:-1]
        return [
            (
                float(getattr(v, "x", 0) or 0) / 10000.0,
                float(getattr(v, "y", 0) or 0) / 10000.0,
            )
            for v in outline
        ]

    return []


def _region_contains_pad_center(region: object, pad: object) -> bool:
    polygon = _region_polygon_vertices_mils(region)
    verts = polygon
    if len(verts) < 3:
        return False
    px = float(getattr(pad, "x", 0) or 0) / 10000.0
    py = float(getattr(pad, "y", 0) or 0) / 10000.0
    center_fn = getattr(pad, "pad_center_mils", None)
    if callable(center_fn):
        try:
            center = center_fn(getattr(pad, "layer", None))
            if isinstance(center, (list, tuple)) and len(center) >= 2:
                px = float(center[0])
                py = float(center[1])
        except Exception:
            pass
    return _point_in_polygon(px, py, polygon)


def _candidate_region_score(region: object) -> tuple[float, float]:
    verts = _region_polygon_vertices_mils(region)
    if not verts:
        return (float("inf"), float("inf"))
    xs = [float(x) for x, _y in verts]
    ys = [float(y) for _x, y in verts]
    area = (max(xs) - min(xs)) * (max(ys) - min(ys))
    return (area, float(len(verts)))


def _iter_pad_regions(
    regions: list[object],
    pad: object,
    *,
    target_layer: int | None = None,
) -> list[object]:
    layer = getattr(pad, "layer", None) if target_layer is None else target_layer
    component_index = getattr(pad, "component_index", None)
    net_index = getattr(pad, "net_index", None)

    matches: list[object] = []
    for region in regions:
        if getattr(region, "layer", None) != layer:
            continue

        region_component = getattr(region, "component_index", None)
        if (
            component_index not in (None, PCB_UNLINKED_INDEX)
            and region_component != component_index
        ):
            continue

        region_net = getattr(region, "net_index", None)
        if net_index not in (None, PCB_UNLINKED_INDEX) and region_net not in (
            net_index,
            None,
            PCB_UNLINKED_INDEX,
        ):
            continue

        if _region_contains_pad_center(region, pad):
            matches.append(region)

    return sorted(matches, key=_candidate_region_score)


def find_best_pad_region(
    regions: list[object],
    pad: object,
    *,
    target_layer: int | None = None,
) -> object | None:
    """
    Return the most likely region/shape-region attached to a pad.
    """
    matches = _iter_pad_regions(regions, pad, target_layer=target_layer)
    return matches[0] if matches else None


def _coerce_layer_id(value: object) -> int | None:
    if value is None:
        return None
    try:
        if isinstance(value, int):
            return int(value)
        text = str(value).strip()
        return int(text) if text else None
    except (TypeError, ValueError):
        return None


def _supports_custom_pad_layer(
    pad: object,
    layer: int | None,
    *,
    include_inner_multilayer: bool = False,
) -> bool:
    if layer is None:
        return False

    source_layer = _coerce_layer_id(getattr(pad, "layer", None))
    if source_layer is None:
        return False

    if layer in {
        PcbLayer.TOP.value,
        PcbLayer.TOP_PASTE.value,
        PcbLayer.TOP_SOLDER.value,
    }:
        return source_layer in {PcbLayer.TOP.value, PcbLayer.MULTI_LAYER.value}

    if layer in {
        PcbLayer.BOTTOM.value,
        PcbLayer.BOTTOM_PASTE.value,
        PcbLayer.BOTTOM_SOLDER.value,
    }:
        return source_layer in {PcbLayer.BOTTOM.value, PcbLayer.MULTI_LAYER.value}

    if source_layer == PcbLayer.MULTI_LAYER.value and include_inner_multilayer:
        return 2 <= int(layer) <= 31

    return layer == source_layer


def _region_pad_index_zero_based(region: object) -> int | None:
    props = getattr(region, "properties", {}) or {}
    pad_index = _parse_int_token(props.get("PADINDEX"))
    if pad_index is None or pad_index <= 0:
        return None
    return int(pad_index) - 1


def _padindex_twin(region: object, shape_regions: list[object] | None) -> object | None:
    """
    The ShapeBasedRegion that names the same pad by PADINDEX on the same layer.

    Altium links a custom pad's body to its pad by the saved PADINDEX when it
    loads the section (the Regions6 record notes, "Native Custom-Pad
    Linking"), never by where the
    pad centre falls; a body Region and its ShapeBasedRegion twin each name the
    same anchor. With none, or
    more than one, the body has no twin (Appz #739, row PF-3).
    """
    pad_index = _region_pad_index_zero_based(region)
    if pad_index is None or not shape_regions:
        return None
    layer = getattr(region, "layer", None)
    twins = [
        shape
        for shape in shape_regions
        if _region_pad_index_zero_based(shape) == pad_index
        and getattr(shape, "layer", None) == layer
    ]
    return twins[0] if len(twins) == 1 else None


class PcbUnlinkedCustomPadBodyReason(StrEnum):
    """Why a saved PADINDEX links its record to no pad."""

    # It reads as a number that names no pad of the board: below 1 (0 is
    # Altium's "no owner"), or past the last pad.
    NAMES_NO_PAD = "names_no_pad"
    # It does not read as a number.
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class PcbUnlinkedCustomPadBody:
    """
    A Region or ShapeBasedRegion record whose saved PADINDEX names no pad of
    the board, or does not read.

    Altium's link takes a primitive saved with a PadIndex out of the free
    primitives whether or not a pad takes it, so it draws such a record
    nowhere: not as a pad's shape, not as a free Region. Rust
    `PcbUnlinkedCustomPadBody`.
    """

    # "regions" (Regions6) or "shape_based_regions" (ShapeBasedRegions6).
    section: Literal["regions", "shape_based_regions"]
    # The record's position in its section.
    index: int
    # The saved PADINDEX text.
    saved_pad_index: str
    reason: PcbUnlinkedCustomPadBodyReason


def _pad_index_fault(
    saved: str | None, pad_count: int
) -> PcbUnlinkedCustomPadBodyReason | None:
    """Why a saved one-based PADINDEX links its record to no pad of a board
    of ``pad_count`` pads; ``None`` when it is not saved or names a pad."""

    if saved is None:
        return None
    pad = _parse_int_token(saved)
    if pad is None:
        return PcbUnlinkedCustomPadBodyReason.UNREADABLE
    if pad < 1 or pad > pad_count:
        return PcbUnlinkedCustomPadBodyReason.NAMES_NO_PAD
    return None


def unlinked_custom_pad_bodies(pcbdoc: object) -> tuple[PcbUnlinkedCustomPadBody, ...]:
    """
    The Region and ShapeBasedRegion records whose saved PADINDEX names no pad
    of the board, or does not read, in section and record order: the records
    Altium draws nowhere (`AltiumPcbDoc.unlinked_custom_pad_bodies`).
    """

    pad_count = len(list(getattr(pcbdoc, "pads", []) or []))
    sections: tuple[tuple[Literal["regions", "shape_based_regions"], str], ...] = (
        ("regions", "regions"),
        ("shape_based_regions", "shapebased_regions"),
    )
    found: list[PcbUnlinkedCustomPadBody] = []
    for section, attribute in sections:
        for index, record in enumerate(getattr(pcbdoc, attribute, []) or []):
            props = getattr(record, "properties", {}) or {}
            saved = props.get("PADINDEX")
            reason = _pad_index_fault(saved, pad_count)
            if saved is not None and reason is not None:
                found.append(
                    PcbUnlinkedCustomPadBody(
                        section=section,
                        index=index,
                        saved_pad_index=str(saved),
                        reason=reason,
                    )
                )
    return tuple(found)


def custom_pads_without_body(pcbdoc: object) -> tuple[int, ...]:
    """
    The Pads6 indices of the custom pads that save no body: CustomShapes
    seeds them and no Regions6 record names them by PADINDEX. Altium draws
    each as its stack's land (`AltiumPcbDoc.custom_pads_without_body`; Rust
    `PcbCustomPadAnchorIssue::NoBody`).
    """

    pads = list(getattr(pcbdoc, "pads", []) or [])
    seeded = {
        int(record.primitive_index)
        for record in list(getattr(pcbdoc, "custom_shapes", []) or [])
        if isinstance(record, AltiumPcbCustomShapeRecord)
        and record.primitive_index is not None
        and 0 <= record.primitive_index < len(pads)
    }
    named = {
        pad_index
        for region in list(getattr(pcbdoc, "regions", []) or [])
        if (pad_index := _region_pad_index_zero_based(region)) is not None
        and pad_index < len(pads)
    }
    return tuple(sorted(seeded - named))


def _without_padindex(regions: list[object]) -> list[object]:
    """The Regions that save no PADINDEX."""
    return [
        region
        for region in regions
        if "PADINDEX" not in (getattr(region, "properties", {}) or {})
    ]


def _padindex_regions(regions: list[object], pad_index: int) -> list[object]:
    """The Regions whose saved PADINDEX names the pad at ``pad_index``."""
    return [
        region
        for region in regions
        if _region_pad_index_zero_based(region) == pad_index
    ]


def pcblib_native_pad_index(footprint: object, pad: object) -> int:
    """Return the 1-based native PcbLib ``PADINDEX`` for ``pad``.

    Altium stores a PcbLib custom-pad region's ``PADINDEX`` as the 1-based
    position of the owning pad among *all* primitives in the footprint's mixed
    ``Data`` stream (``footprint._record_order``), not its index within
    ``footprint.pads`` alone.
    """
    record_order = getattr(footprint, "_record_order", None)
    if record_order:
        for index, primitive in enumerate(record_order):
            if primitive is pad:
                return index + 1
    pads = getattr(footprint, "pads", None) or ()
    for index, candidate in enumerate(pads):
        if candidate is pad:
            return index + 1
    raise ValueError("pad is not present in footprint")


def _attach_explicit_padindex_regions(
    *,
    pads: list[object],
    regions: list[object],
    shape_regions: list[object] | None,
    source: str,
    include_inner_multilayer: bool = False,
    pad_by_record_index: dict[int, tuple[int, object]] | None = None,
) -> None:
    for region in regions:
        raw_index = _region_pad_index_zero_based(region)
        if raw_index is None:
            continue
        if pad_by_record_index is not None:
            resolved = pad_by_record_index.get(raw_index)
            if resolved is None:
                continue
            pad_index, pad = resolved
        else:
            if not (0 <= raw_index < len(pads)):
                continue
            pad_index = raw_index
            pad = pads[pad_index]
        layer = _coerce_layer_id(getattr(region, "layer", None))
        shape_region = _padindex_twin(region, shape_regions)
        attach_custom_pad_shape(
            pad,
            source=source,
            region=region,
            shape_region=shape_region,
            pad_index=pad_index,
            layer=layer,
            require_supported_layer=False,
        )


def attach_custom_pad_shape(
    pad: object,
    *,
    source: str,
    region: object | None,
    shape_region: object | None = None,
    record: AltiumPcbCustomShapeRecord | None = None,
    pad_index: int | None = None,
    shape_kind: int | None = 10,
    arcs: list[object] | None = None,
    layer: int | None = None,
    require_supported_layer: bool = True,
) -> None:
    """
    Attach first-class custom-pad semantics to a pad.
    """
    if region is None:
        return
    layer_id = _coerce_layer_id(layer)
    if layer_id is None:
        layer_id = _coerce_layer_id(getattr(region, "layer", None))
    if require_supported_layer and not _supports_custom_pad_layer(pad, layer_id):
        return

    custom_shape = getattr(pad, "custom_shape", None)
    if not isinstance(custom_shape, AltiumPcbCustomPadShape):
        custom_shape = AltiumPcbCustomPadShape(
            source=source,
            anchor_pad_index=pad_index,
        )
        setattr(pad, "custom_shape", custom_shape)

    if pad_index is not None:
        custom_shape.anchor_pad_index = int(pad_index)
    custom_shape.add_layer_shape(
        layer=layer_id,
        shape_kind=shape_kind,
        source_record=record,
        region=region,
        shape_region=shape_region,
        arcs=list(arcs or []),
    )


def resolve_pcbdoc_custom_pad_shapes(pcbdoc: object) -> None:
    """
    Attach semantic custom-pad objects to parsed `PcbDoc` pads.
    """
    pads = list(getattr(pcbdoc, "pads", []) or [])
    regions = list(getattr(pcbdoc, "regions", []) or [])
    shape_regions = list(getattr(pcbdoc, "shapebased_regions", []) or [])
    for pad in pads:
        setattr(pad, "custom_shape", None)

    for record in list(getattr(pcbdoc, "custom_shapes", []) or []):
        if not isinstance(record, AltiumPcbCustomShapeRecord):
            continue
        pad_index = record.primitive_index
        if pad_index is None or not (0 <= pad_index < len(pads)):
            continue
        pad = pads[pad_index]
        # The body is the Region that names this pad by PADINDEX on the pad's layer.
        # Altium links a board's Region to a pad by its saved PADINDEX alone, never
        # by where it lies: a pad no Region names keeps no body and is drawn as its
        # stack land, and a Region that saves no PADINDEX stays a Region of its own.
        # A Region that saves one belongs to the pad it names, or to none: Altium
        # links no other pad to it and draws it nowhere.
        pad_layer = getattr(pad, "layer", None)
        linked = [
            region
            for region in _padindex_regions(regions, pad_index)
            if getattr(region, "layer", None) == pad_layer
        ]
        region = linked[0] if linked else None
        shape_region = (
            _padindex_twin(region, shape_regions) if region is not None else None
        )
        attach_custom_pad_shape(
            pad,
            source="pcbdoc_stream",
            region=region,
            shape_region=shape_region,
            record=record,
            pad_index=pad_index,
        )
    # Altium links a board Region to a pad only through its saved PADINDEX,
    # in record order; a paste or
    # solder Region beside a pad without one is not the pad's: a component's
    # paste Regions are drawn as Regions of their own (same section).
    _attach_explicit_padindex_regions(
        pads=pads,
        regions=regions,
        shape_regions=shape_regions,
        source="pcbdoc_region_padindex",
        include_inner_multilayer=True,
    )


def shape_regions_left_out_after_custom_pads(pcbdoc: object) -> frozenset[int]:
    """
    The ids of the board Region records Altium leaves out after a custom-pad body.

    In each of the Regions and ShapeBasedRegions streams, a Region of no
    polygon saved with `ISSHAPEBASED=TRUE` and no `PADINDEX` that follows a
    custom-pad body (a TRUE Region with `PADINDEX`) in record order is drawn
    nowhere by Altium: not as a free Region, not as the pad's shape, on any
    layer, free or a component's (ADDevelop 26.10.1.6 captures; boards
    without custom pads, and Regions saved before the body, draw them). Polygon
    pieces are not covered by those captures and stay drawn. Altium's own
    saves write the custom-pad bodies after every other shape-based Region,
    so only boards written by other tools meet it.
    """
    left_out: set[int] = set()
    for name in ("regions", "shapebased_regions"):
        after_body = False
        for region in list(getattr(pcbdoc, name, []) or []):
            properties = getattr(region, "properties", {}) or {}
            if str(properties.get("ISSHAPEBASED", "")).strip().upper() != "TRUE":
                continue
            if _region_pad_index_zero_based(region) is not None:
                after_body = True
            elif after_body and getattr(region, "polygon_index", None) in (
                None,
                PCB_UNLINKED_INDEX,
            ):
                left_out.add(id(region))
    return frozenset(left_out)


def custom_pad_bodies_last(regions: Sequence[object]) -> list[int]:
    """
    The order a board writes one Region stream in: every Region without a
    `PADINDEX` in its own order, then the custom-pad bodies in theirs.

    Altium's own saves write the custom-pad bodies after every other
    shape-based Region, and it draws no shape-based Region saved after a
    body, so the builders write
    them last. Returns the indexes of `regions` in that order.
    """
    bodies = [
        index
        for index, region in enumerate(regions)
        if _region_pad_index_zero_based(region) is not None
    ]
    others = [
        index
        for index, region in enumerate(regions)
        if _region_pad_index_zero_based(region) is None
    ]
    return others + bodies


def apply_custom_pad_body_nets(
    regions: Sequence[object], pads: Sequence[object]
) -> None:
    """
    Give every custom-pad body in `regions` its anchor pad's net.

    Altium saves a custom pad's body Region and its ShapeBasedRegion twin
    with the anchor pad's NET index, and with none (0xFFFF) for a netless
    pad. The anchor is the pad the
    body's one-based `PADINDEX` names in `pads`, the board's Pads6 order.
    """
    for region in regions:
        pad_index = _region_pad_index_zero_based(region)
        if pad_index is None or pad_index >= len(pads):
            continue
        setattr(region, "net_index", getattr(pads[pad_index], "net_index", None))


def _is_pcblib_custom_pad_anchor(pad: object) -> bool:
    layer = int(getattr(pad, "layer", 0) or 0)
    if layer not in {1, 32, 74}:
        return False
    if int(getattr(pad, "hole_size", 0) or 0) != 0:
        return False
    width = int(getattr(pad, "top_width", 0) or 0)
    height = int(getattr(pad, "top_height", 0) or 0)
    return 0 < width <= 10000 and 0 < height <= 10000


def resolve_pcblib_custom_pad_shapes(footprint: object) -> None:
    """
    Infer semantic custom-pad objects for a parsed `PcbLib` footprint.
    """
    pads = list(getattr(footprint, "pads", []) or [])
    regions = list(getattr(footprint, "regions", []) or [])
    for pad in pads:
        setattr(pad, "custom_shape", None)

    record_order = list(getattr(footprint, "_record_order", []) or [])
    pad_by_record_index: dict[int, tuple[int, object]] | None = None
    if record_order:
        pad_ordinals = {id(pad): idx for idx, pad in enumerate(pads)}
        pad_by_record_index = {
            record_idx: (pad_ordinals[id(prim)], prim)
            for record_idx, prim in enumerate(record_order)
            if id(prim) in pad_ordinals
        }

    _attach_explicit_padindex_regions(
        pads=pads,
        regions=regions,
        shape_regions=None,
        source="pcblib_inferred",
        pad_by_record_index=pad_by_record_index,
    )
    # Altium links a library Region to a Pad only through its saved PadIndex
    # (the Regions6 record notes, "Native Custom-Pad Linking"); a paste
    # or solder Region without one stays a free footprint Region, so no
    # derived layer is added to a linked pad. The legacy unlinked form saves
    # no PadIndex at all: one compatibility stage links only the tiny
    # anchor's own copper Region, and its paste/solder Regions stay free too.
    for pad_index, pad in enumerate(pads):
        if getattr(pad, "custom_shape", None) is not None:
            continue
        if not _is_pcblib_custom_pad_anchor(pad):
            continue
        matches = _iter_pad_regions(regions, pad)
        attach_custom_pad_shape(
            pad,
            source="pcblib_inferred",
            region=(matches[0] if matches else None),
            pad_index=pad_index,
        )


def _format_mil_token_from_internal(value_iu: int | float | None) -> str:
    value = float(value_iu or 0) / 10000.0
    rounded = round(value)
    if abs(value - rounded) < 1e-9:
        return f"{int(rounded)}mil"
    return f"{value:.6f}".rstrip("0").rstrip(".") + "mil"


def _format_angle_token(value: float | int | None) -> str:
    text = f"{float(value or 0.0):.14E}"
    mantissa, exponent = text.split("E", 1)
    sign = exponent[0]
    digits = exponent[1:].zfill(4)
    return f"{mantissa}E{sign}{digits}"


def apply_altium_curved_custom_pad_profile(
    *,
    region: object,
    shape_region: object,
    pad_index: int,
) -> None:
    """
    Give a curved PcbDoc custom-pad body pair the profile Altium saves.

    Altium writes one NUL-terminated property string on the Region and its
    ShapeBasedRegion twin, at the custom-pad `ARCRESOLUTION` of 0.1 mil, with
    the exact line/arc vertices only in the twin's binary vertices. `pad_index` is the
    one-based `PADINDEX` of the anchor pad.
    """
    layer = str((getattr(region, "properties", {}) or {}).get("V7_LAYER", ""))
    properties = {
        "V7_LAYER": layer,
        "NAME": " ",
        "KIND": "0",
        "SUBPOLYINDEX": "-1",
        "UNIONINDEX": "0",
        "ARCRESOLUTION": "0.1mil",
        "ISSHAPEBASED": "TRUE",
        "CAVITYHEIGHT": "0mil",
        "PADINDEX": str(int(pad_index)),
    }
    text = "|".join(f"{key}={value}" for key, value in properties.items())
    saved = encode_pcb_ansi(text) + b"\x00"
    setattr(region, "properties", dict(properties))
    setattr(region, "_properties_emit_trailing_null", True)
    setattr(region, "_properties_raw", saved)
    signature = getattr(region, "_properties_field_signature")()
    setattr(region, "_properties_raw_signature", signature)
    setattr(shape_region, "properties", dict(properties))
    setattr(shape_region, "_raw_properties_bytes", saved)
    setattr(shape_region, "_props_has_trailing_null", False)


def build_pcblib_custom_pad_region_properties(
    *,
    region: object,
    shape_region: object,
    pad_index: int,
    include_pad_index: bool = True,
) -> dict[str, str]:
    """
    Build the footprint-local custom-pad region property contract Altium expects.
    """
    props = {
        str(k): str(v).replace("\x00", "")
        for k, v in (getattr(region, "properties", {}) or {}).items()
    }
    try:
        props["V7_LAYER"] = PcbLayer(
            int(getattr(region, "layer", 0) or 0)
        ).to_json_name()
    except (TypeError, ValueError):
        pass
    if include_pad_index:
        props["PADINDEX"] = str(int(pad_index))
    else:
        props.pop("PADINDEX", None)

    outline = list(getattr(shape_region, "outline", None) or [])
    if len(outline) >= 2:
        first = outline[0]
        last = outline[-1]
        if int(getattr(first, "x", 0)) == int(getattr(last, "x", 0)) and int(
            getattr(first, "y", 0)
        ) == int(getattr(last, "y", 0)):
            outline = outline[:-1]

    props["MAINCONTOURVERTEXCOUNT"] = str(len(outline))
    for index, vertex in enumerate(outline):
        is_round = bool(getattr(vertex, "is_round", False))
        props[f"KIND{index}"] = "1" if is_round else "0"
        props[f"VX{index}"] = _format_mil_token_from_internal(getattr(vertex, "x", 0))
        props[f"VY{index}"] = _format_mil_token_from_internal(getattr(vertex, "y", 0))
        props[f"CX{index}"] = _format_mil_token_from_internal(
            getattr(vertex, "center_x", 0) if is_round else 0
        )
        props[f"CY{index}"] = _format_mil_token_from_internal(
            getattr(vertex, "center_y", 0) if is_round else 0
        )
        props[f"SA{index}"] = _format_angle_token(
            getattr(vertex, "start_angle", 0.0) if is_round else 0.0
        )
        props[f"EA{index}"] = _format_angle_token(
            getattr(vertex, "end_angle", 0.0) if is_round else 0.0
        )
        props[f"R{index}"] = _format_mil_token_from_internal(
            getattr(vertex, "radius", 0) if is_round else 0
        )

    return props


def build_pcblib_custom_pad_extended_info(
    *,
    primitive_index: int,
    pad: object,
    layer: int | None = None,
    has_explicit_paste_region: bool = False,
) -> "AltiumPcbExtendedPrimitiveInformation":
    """
    Build the footprint-local mask metadata record used by custom-pad regions.
    """
    from .altium_pcb_extended_primitive_information import (
        AltiumPcbExtendedPrimitiveInformation,
    )

    item = AltiumPcbExtendedPrimitiveInformation()
    item.primitive_index = int(primitive_index)
    item.primitive_object_id = "Region"
    item.info_type = "Mask"

    if int(getattr(pad, "hole_size", 0) or 0) > 0 or has_explicit_paste_region:
        item.paste_mask_expansion_mode = "None"
        item.paste_mask_expansion_manual_token = ""
    else:
        item.paste_mask_expansion_mode = "Manual"
        item.paste_mask_expansion_manual_token = _format_mil_token_from_internal(
            get_pad_paste_expansion_iu(pad)
        )

    item.solder_mask_expansion_mode = "Manual"
    item.solder_mask_expansion_manual_token = _format_mil_token_from_internal(
        get_pad_mask_expansion_iu(pad)
    )
    item._sync_typed_fields_to_properties()
    item._typed_signature_at_parse = item._typed_signature()
    item._properties_raw_signature = item._properties_signature()
    item.raw_record_payload = None
    return item
