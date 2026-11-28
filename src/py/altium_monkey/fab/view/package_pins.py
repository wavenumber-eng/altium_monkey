"""A package pin's extent, as Altium's IPC-2581 package pin states it
(``FabPackagePin.shape``).

A pin's extent is what it shows: its package pad; else its solder-mask
openings on its land's side, else its copper land; grown to any plane
thermal of its hole. One contour (a custom pad's region) with no thermal
stays that contour. Otherwise it is the rectangle about the pin's centre,
in the pin's frame, that holds what it shows (Altium's packages write a
round opening as its square). A pin that shows nothing has no extent
(Altium writes a 0 x 0 rectangle).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from altium_monkey.altium_pcb_layer_ref import PcbLayerFamily, PcbLayerRef
from altium_monkey.altium_record_pcb__arc import AltiumPcbArc
from altium_monkey.altium_record_pcb__fill import AltiumPcbFill
from altium_monkey.altium_record_pcb__region import AltiumPcbRegion
from altium_monkey.altium_record_pcb__shapebased_region import AltiumPcbShapeBasedRegion
from altium_monkey.altium_record_pcb__text import AltiumPcbText
from altium_monkey.altium_record_pcb__track import AltiumPcbTrack
from altium_monkey.fab.view.normalize import place_ring, round_nm
from altium_monkey.geom.affine_semantic_kernel import (
    affine_inverse,
    affine_transform_xy,
)
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomPoint2D,
    GeomRectangle2D,
    GeomRing2D,
    GeomRoundedRectangle2D,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
    from altium_monkey.fab.view.pcb_fab_view import (
        ComponentOccurrence,
        ComponentPin,
        PcbFabView,
        MaskOpening,
    )

# What a pin shows: a geometry and its placement onto the board.
Placed = tuple[object, GeomAffine2D]
# An extent's (left, right, bottom, top).
Extent = tuple[float, float, float, float]
# Openings of these primitives are written on their layer, not a pad's.
_DIRECT_SOURCES = (
    AltiumPcbTrack,
    AltiumPcbArc,
    AltiumPcbFill,
    AltiumPcbRegion,
    AltiumPcbShapeBasedRegion,
    AltiumPcbText,
)
# A pin's shown copper or openings this far off its centre is reported.
CENTRED_NM = 100.0
_QUARTER_TURN_TOLERANCE = 1e-9


def occurrence_key(item_id: str, source: object) -> tuple[str, int]:
    """An item's board occurrence and source record: the copies of an embedded
    board's pad share the record, and their item ids carry the occurrence
    before the last ``/``."""

    occurrence, separator, _ = item_id.rpartition("/")
    return (occurrence if separator else "", id(source))


@dataclass(frozen=True)
class PinSources:
    """What the board's pins show beyond their own items: each pad's
    solder-mask openings on every mask layer and film, and each drilled
    pad's thermal voids on the internal planes, by occurrence key."""

    openings: Mapping[tuple[str, int], Sequence[MaskOpening]] = field(
        default_factory=dict
    )
    voids: Mapping[tuple[str, int], Sequence[Placed]] = field(default_factory=dict)


@dataclass(frozen=True)
class PinExtent:
    """A pin's extent in its own frame: a rectangle about ``centre`` of
    ``width`` by ``height``, or one contour (``region`` placed onto the
    pin's frame by ``placement``); ``off_centre`` where what it shows lies off
    the pin's centre."""

    centre: tuple[float, float] = (0.0, 0.0)
    width: int = 0
    height: int = 0
    region: GeomPlanarRegion | None = None
    placement: GeomAffine2D | None = None
    off_centre: bool = False


def pin_sources(
    draw: PcbFabView,
    drilled: bool,
    strings: Mapping[str, PcbFabOutputStrings] | None = None,
) -> PinSources:
    """The board's pad openings and, where a pin is drilled, its plane
    thermal voids, from the draw's mask films and internal planes; each
    mask layer asked with its ``strings`` (a view's output strings by key),
    so the draw the view's mask key made serves: they change only Text
    openings, which no pin reads."""

    openings: dict[tuple[str, int], list[MaskOpening]] = {}
    voids: dict[tuple[str, int], list[Placed]] = {}
    for occurrence in draw._output_layers():
        layer_ref = occurrence.layer.layer_ref
        if layer_ref is None:
            continue
        contexts = (
            occurrence.source_stackup_ref or None,
            occurrence.board_region_stack_ref,
        )
        if occurrence.material_role == "solder_mask":
            own = strings.get(layer_ref.token) if strings is not None else None
            _add_openings(draw, layer_ref, contexts, openings, own)
        elif (
            drilled
            and occurrence.material_role == "conductor"
            and layer_ref.family == PcbLayerFamily.INTERNAL_PLANE
        ):
            _add_voids(draw, layer_ref, contexts, voids)
    return PinSources(openings, voids)


def _add_openings(
    draw: PcbFabView,
    layer_ref: PcbLayerRef,
    contexts: tuple[str | None, str | None],
    openings: dict[tuple[str, int], list[MaskOpening]],
    strings: PcbFabOutputStrings | None = None,
) -> None:
    """Each pad's openings on a mask layer, every film of it."""

    mask = draw._solder_mask_openings(
        layer_ref,
        film=None,
        source_stackup_ref=contexts[0],
        board_region_stack_ref=contexts[1],
        output_strings=strings,
    )
    for item in mask.items:
        if not isinstance(item.source_object, _DIRECT_SOURCES):
            openings.setdefault(occurrence_key(item.id, item.source_object), []).append(
                item
            )


def _add_voids(
    draw: PcbFabView,
    layer_ref: PcbLayerRef,
    contexts: tuple[str | None, str | None],
    voids: dict[tuple[str, int], list[Placed]],
) -> None:
    """Each pad's thermal voids on an internal plane."""

    plane = draw._authored_plane_layer(
        layer_ref, source_stackup_ref=contexts[0], board_region_stack_ref=contexts[1]
    )
    for operation in plane.items:
        if operation.kind == "thermal_void":
            voids.setdefault(
                occurrence_key(operation.id, operation.source_object), []
            ).append((operation.geometry, operation.source_to_board))


def pin_extent(
    component: ComponentOccurrence,
    pin: ComponentPin,
    sources: PinSources,
) -> PinExtent | None:
    """A pin's extent (the module's rule), or None for a pin that shows
    nothing."""

    voids = list(sources.voids.get(occurrence_key(pin.id, pin.source_pad), ()))
    if pin.package_pad is not None:
        shown: list[Placed] = [
            (pin.package_pad.geometry, pin.package_pad.source_to_board)
        ]
    else:
        shown = _pin_openings(pin, sources) or _pin_land(pin)
        contour = _one_contour(shown, _to_pin(component, pin)) if not voids else None
        if contour is not None:
            return contour
    return _envelope([*shown, *voids], component, pin)


def _to_pin(component: ComponentOccurrence, pin: ComponentPin) -> GeomAffine2D:
    """From the board to the pin's own frame."""

    return affine_inverse(component.local_to_board.compose(pin.local_to_component))


def stated_shape(
    extent: PinExtent | None, to_package: GeomAffine2D
) -> GeomArea2D | None:
    """A pin's extent in its package's frame, as ``FabPackagePin.shape``
    states it: a rectangle where the pin turns by quarter turns, else the
    rectangle's four corners; a contour placed into the package. None for
    a pin that shows nothing, or whose rectangle has no width or height."""

    if extent is None:
        return None
    if extent.region is not None and extent.placement is not None:
        return _placed_region(extent.region, to_package.compose(extent.placement))
    if extent.width <= 0 or extent.height <= 0:
        return None
    quarter = _quarter_turns(to_package)
    if quarter is not None:
        return _quarter_rectangle(extent, to_package, quarter)
    return _corner_region(extent, to_package)


def _quarter_rectangle(
    extent: PinExtent, to_package: GeomAffine2D, quarter: int
) -> GeomRectangle2D:
    centre = affine_transform_xy(to_package, *extent.centre)
    width, height = (
        (extent.height, extent.width) if quarter % 2 else (extent.width, extent.height)
    )
    return GeomRectangle2D(
        center=Coordinate2D(x=round_nm(centre[0]), y=round_nm(centre[1])),
        width=width,
        height=height,
    )


def _corner_region(extent: PinExtent, to_package: GeomAffine2D) -> GeomPlanarRegion:
    cx, cy = extent.centre
    half_w, half_h = extent.width / 2.0, extent.height / 2.0
    corners = [
        affine_transform_xy(to_package, x, y)
        for x, y in (
            (cx - half_w, cy - half_h),
            (cx + half_w, cy - half_h),
            (cx + half_w, cy + half_h),
            (cx - half_w, cy + half_h),
        )
    ]
    return GeomPlanarRegion(
        outer=GeomRing2D(
            points=[GeomPoint2D(round_nm(x), round_nm(y)) for x, y in corners],
            segs=[GeomPathSegmentLine() for _ in corners],
        ),
        holes=[],
    )


def _quarter_turns(transform: GeomAffine2D) -> int | None:
    """The quarter turns of a rigid placement, or None where it turns by
    another angle."""

    angle = math.degrees(math.atan2(transform.b, transform.a)) % 360.0
    turns = round(angle / 90.0)
    if abs(angle - turns * 90.0) > _QUARTER_TURN_TOLERANCE:
        return None
    return turns % 4


def _placed_region(
    region: GeomPlanarRegion, placement: GeomAffine2D
) -> GeomArea2D | None:
    outer = place_ring(region.outer, placement)
    if outer is None:
        return None
    return GeomPlanarRegion(outer=outer, holes=[])


def _pin_openings(pin: ComponentPin, sources: PinSources) -> list[Placed]:
    items = list(sources.openings.get(occurrence_key(pin.id, pin.source_pad), ()))
    if pin.mask_opening is not None and all(
        item is not pin.mask_opening for item in items
    ):
        items.append(pin.mask_opening)
    side = _land_side_mask_token(pin)
    if side is not None:
        items = [item for item in items if item.layer_ref.token == side]
    return [(item.geometry, item.source_to_board) for item in items]


def _land_side_mask_token(pin: ComponentPin) -> str | None:
    land = pin.copper_land
    if land is None:
        return None
    return {"TOP": "TOPSOLDER", "BOTTOM": "BOTTOMSOLDER"}.get(land.layer_ref.token)


def _pin_land(pin: ComponentPin) -> list[Placed]:
    land = pin.copper_land
    return [] if land is None else [(land.geometry, land.source_to_board)]


def _one_contour(shown: list[Placed], to_pin: GeomAffine2D) -> PinExtent | None:
    """One contour shown stays that contour, placed in the pin's frame
    (``to_pin`` from the board): a region with no hole whose every vertex
    starts a segment."""

    from altium_monkey.fab.view.pcb_fab_view import chamfered_rectangle_region

    if len(shown) != 1:
        return None
    region, placement = shown[0]
    if isinstance(region, GeomChamferedRectangle2D):
        region = chamfered_rectangle_region(region)
    if not isinstance(region, GeomPlanarRegion):
        return None
    if region.holes or len(region.outer.points) != len(region.outer.segs):
        return None
    return PinExtent(region=region, placement=to_pin.compose(placement))


def _envelope(
    shown: list[Placed], component: ComponentOccurrence, pin: ComponentPin
) -> PinExtent | None:
    """The rectangle about the pin's centre that holds what it shows."""

    if not shown:
        return None
    to_pin = _to_pin(component, pin)
    extents = [
        extent
        for geometry, placement in shown
        if (extent := _extent(geometry, to_pin.compose(placement))) is not None
    ]
    if not extents:
        return None
    left = min(item[0] for item in extents)
    right = max(item[1] for item in extents)
    bottom = min(item[2] for item in extents)
    top = max(item[3] for item in extents)
    centre = pin_local_centre(pin)
    off = (
        max(abs((left + right) / 2 - centre.x), abs((bottom + top) / 2 - centre.y))
        > CENTRED_NM
    )
    half_width = max(right - centre.x, centre.x - left)
    half_height = max(top - centre.y, centre.y - bottom)
    return PinExtent(
        centre=(float(centre.x), float(centre.y)),
        width=round(2 * half_width),
        height=round(2 * half_height),
        off_centre=off,
    )


def pin_local_centre(pin: ComponentPin) -> Coordinate2D:
    """A pin's centre in its frame: its land's centre; a drill-only pin's
    frame is anchored at the pad's centre, as is a region land's."""

    land = pin.copper_land
    if land is None:
        return Coordinate2D(0, 0)
    geometry = land.geometry
    if isinstance(
        geometry,
        (
            GeomDisk2D,
            GeomRectangle2D,
            GeomCapsule2D,
            GeomRoundedRectangle2D,
            GeomChamferedRectangle2D,
        ),
    ):
        return geometry.center
    return Coordinate2D(0, 0)


def _extent(geometry: object, transform: GeomAffine2D) -> Extent | None:
    """The (left, right, bottom, top) of a closed-set geometry placed by
    ``transform``; a disk's ends follow its placed radius on each axis."""

    rounded = _round_ends(geometry)
    if rounded is None:
        corners = _corners(geometry)
        return _bounds(transform, corners, 0.0, 0.0) if corners else None
    centres, radius = rounded
    half_x = radius * math.hypot(transform.a, transform.c)
    half_y = radius * math.hypot(transform.b, transform.d)
    return _bounds(transform, centres, half_x, half_y)


def _bounds(
    transform: GeomAffine2D,
    points: list[tuple[float, float]],
    half_x: float,
    half_y: float,
) -> Extent:
    xs, ys = zip(*(affine_transform_xy(transform, x, y) for x, y in points))
    return (min(xs) - half_x, max(xs) + half_x, min(ys) - half_y, max(ys) + half_y)


def _round_ends(geometry: object) -> tuple[list[tuple[float, float]], float] | None:
    """The centres of a shape's round ends and their radius."""

    if isinstance(geometry, GeomDisk2D):
        return [(geometry.center.x, geometry.center.y)], float(geometry.radius)
    if isinstance(geometry, GeomCapsule2D):
        reach = (geometry.length - geometry.width) / 2
        x, y = geometry.center.x, geometry.center.y
        return [(x - reach, y), (x + reach, y)], geometry.width / 2
    if isinstance(geometry, GeomRoundedRectangle2D):
        inner = GeomRectangle2D(
            geometry.center,
            max(1, geometry.width - 2 * geometry.radius),
            max(1, geometry.height - 2 * geometry.radius),
        )
        return _corners(inner), float(geometry.radius)
    return None


def _corners(geometry: object) -> list[tuple[float, float]]:
    from altium_monkey.fab.view.pcb_fab_view import chamfered_rectangle_region

    if isinstance(geometry, GeomRectangle2D):
        x, y = geometry.center.x, geometry.center.y
        w, h = geometry.width / 2, geometry.height / 2
        return [(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)]
    if isinstance(geometry, GeomChamferedRectangle2D):
        geometry = chamfered_rectangle_region(geometry)
    if isinstance(geometry, GeomPlanarRegion):
        return [(point.x, point.y) for point in geometry.outer.points]
    return []


__all__ = [
    "PinExtent",
    "PinSources",
    "occurrence_key",
    "pin_extent",
    "pin_local_centre",
    "pin_sources",
    "stated_shape",
]
