"""Gerber lowering of a Fab view's items, each placed on the board.

One lowering for every item, at any rigid placement: a shape an aperture
draws at its placement is a flash or a draw of that aperture (disks,
annuli, axis-aligned rects, capsules and round-capped strokes); every other
shape is a region with its arcs, holes joined into their outline. A butt- or
square-capped stroke is drawn only as the areas the view states for it; one
that reaches the lowering is not written (``stroke_cap_not_stated``). A
stroke whose centreline lies within 100 nm of one point (a dot) is drawn
only as the disk the view states for it; one that reaches the lowering is
not written (``stroke_dot_not_stated``), and no aperture has zero size.
Each coordinate is rounded once to the output grid. A plane layer keeps
Altium's negative film: the board profile dark, its copper areas clear, then
each hole's flash dark.

On copper every pad is flashed and every flash is a pad (Ucamco 2026.05
section 6.4): a pad or via land is a flash of a standard aperture where one
draws it (circle, circle with a hole, rectangle, obround), of an aperture
macro where its primitives compose it exactly (a polygon and its holes; a
rounded rectangle, a rotated capsule or any outline of arcs of one radius
joined by tangent edges, as circles, vector lines and an outline), and
otherwise of a block aperture holding its region (4.11). Any other copper
shape an aperture would flash, a dot included, is a region instead. The
image is the same either way. X2 attributes (``_x2``) only label it.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Unpack

from altium_monkey.fab.view.strokes import covered_shapes
from altium_monkey.fab.geometry.placed import (
    PlacedArc,
    PlacedArea,
    PlacedCapsule,
    PlacedDisk,
    PlacedLand,
    PlacedLayer,
    PlacedItem,
    PlacedPiece,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    FabWriterDiagnostic,
    COINCIDENT_NM,
    NAMED_REGION_KIND,
    PLANE_CLEAR_KIND,
    stroke_dot,
)
from altium_monkey.fab_view_contracts.generated import (
    FabGerberOptions,
    GerberOptions,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
from altium_monkey.gerber import (
    GerberArc,
    GerberBlockAperture,
    GerberCircleAperture,
    GerberCommand,
    GerberContourArc,
    GerberContourLine,
    GerberContourSegment,
    GerberDocument,
    GerberFlash,
    GerberFormat,
    GerberLine,
    GerberObroundAperture,
    GerberMacroAperture,
    GerberMacroCircle,
    GerberMacroOutline,
    GerberMacroPrimitive,
    GerberMacroVectorLine,
    GerberPoint,
    GerberRectangleAperture,
    GerberRegion,
    serialize,
)
from altium_monkey.gerber.commands import GerberAttribute, Polarity

from altium_monkey.fab.view.regions import Node, ring_nodes

from ._regions import outline_contours
from altium_monkey.fab._view_items import layer_items
from ._x2 import PAD_KINDS, aperture_function, file_attributes, object_attributes

FilmPolarity = Literal["Positive", "Negative"]

# X2 .FilePolarity of each role's film (Ucamco 2026.05 section 5.6.4): a
# solder mask film shows the openings, the mask's absence.
_FILM_POLARITY: dict[str, FilmPolarity] = {
    "conductor": "Positive",
    "solder_mask": "Negative",
    "paste": "Positive",
    "silkscreen": "Positive",
    "mechanical": "Positive",
}
# An outline macro holds at most this many vertices (4.5.1.6).
OUTLINE_MACRO_VERTICES = 5000


# The profile film's cutout areas (``virtual_keys.PROFILE_CUTOUT_KIND``).
PROFILE_CUTOUT_KIND = "profile_cutout"


@dataclass(frozen=True)
class LoweringOptions:
    """The writer's own output grid and frame, resolved from the
    options a caller gives (``GerberOptions``, ``lowering_options``):
    ``decimal_digits`` of a millimetre (six, a 1 nm grid, by default) and an
    offset added to every board coordinate.

    ``x2_attributes`` (on by default) writes Gerber X2 attributes: the file's
    function, polarity, ``.SameCoordinates`` (``same_coordinates`` is its
    ident, none by default), generation software and ``creation_date``
    (now when ``None``), each object's ``.AperFunction``, and ``.N``, ``.P``
    and ``.C``. Off, the file is plain Gerber with no attribute, as Altium
    writes for matching its files. ``decimal_digits`` other than six is
    deprecated low resolution (8.2.1.3): it reproduces Altium's grid in
    comparisons and is not for fabrication.
    """

    decimal_digits: int = 6
    integer_digits: int = 4
    offset_nm: tuple[float, float] = (0.0, 0.0)
    x2_attributes: bool = True
    same_coordinates: str | None = None
    creation_date: datetime | None = None

    @property
    def format(self) -> GerberFormat:
        return GerberFormat("MM", self.integer_digits, self.decimal_digits)


@dataclass(frozen=True)
class GerberLayerImage:
    """One layer's Gerber text, how many items it holds, which (their indices
    in the items lowered, ``written_items``: an item left out or drawing
    nothing, such as a region of no area, is not one) and what it left out."""

    text: str
    written: int
    diagnostics: tuple[FabWriterDiagnostic, ...] = ()
    written_items: tuple[int, ...] = ()


class _Grid:
    """Board nanometres to output ticks, with the frame offset, and whether
    shapes that are not pads may be flashed (not on copper, 6.4)."""

    __slots__ = ("k", "dx", "dy", "flashes")

    def __init__(self, options: LoweringOptions, flashes: bool = True) -> None:
        self.k = options.format.ticks_per_nm
        self.dx, self.dy = options.offset_nm
        self.flashes = flashes

    def with_flashes(self) -> _Grid:
        """The same grid, allowing flashes (for pads)."""

        copy = _Grid.__new__(_Grid)
        copy.k, copy.dx, copy.dy, copy.flashes = self.k, self.dx, self.dy, True
        return copy

    def point(self, p: PlacedPoint) -> GerberPoint:
        return GerberPoint(
            round((p[0] + self.dx) * self.k), round((p[1] + self.dy) * self.k)
        )

    def size(self, nm: float) -> int:
        return round(nm * self.k)

    @property
    def half_tick_nm(self) -> float:
        return 0.5 / self.k


def write_gerber(
    view: FabView, layer_key: str, **options: Unpack[GerberOptions]
) -> GerberLayerImage:
    """Lower one layer key of a Fab view (``FabView.layer``), or of a view
    read back from its dump (``FabView.from_json``); a plane layer's
    negative film is cut from the profile. ``options`` are the writer's
    keywords of ``GerberOptions`` (``datum``, ``offset_nm``,
    ``decimal_digits``, ``x2_attributes``, ``same_coordinates``,
    ``creation_date``); the view's own options are the view's.

    An item the writer cannot place is left out with a
    ``gerber_item_not_written`` error and the rest of the layer is written.
    Raises ``ValueError`` when the view has no such layer and ``TypeError``
    for a keyword that is not the writer's. Rust's ``gerber::write_gerber``
    is its twin."""

    lowering = lowering_options(view, options)
    designators = view_designators(view) if lowering.x2_attributes else {}
    return lowered_view_layer(view, layer_key, lowering, designators)[0]


def lowering_options(
    view: FabView, options: GerberOptions | FabGerberOptions
) -> LoweringOptions:
    """The writer's grid and frame from a caller's Gerber options: the
    offset less the board's user origin for the ``user`` datum
    (``board().origin``), the grid, the X2 switch and the output set's
    ident and date (ISO 8601 with its time zone), each as given.

    Raises ``TypeError`` for a keyword that is not the writer's (a view's
    option belongs to the view) and ``ValueError`` for a value the options
    reject."""

    from altium_monkey.fab.fab import decoded_options
    from altium_monkey.fab.gerber.view_board import _output_translation

    if isinstance(options, FabGerberOptions):
        decoded = options
    else:
        routes = FabGerberOptions.__fab_routes__
        foreign = sorted(
            name
            for name in options
            if name == "stem" or routes.get(name, "writer") != "writer"
        )
        if foreign:
            raise TypeError(f"write_gerber takes no option {foreign[0]!r}")
        decoded = decoded_options(options, FabGerberOptions)
    offset = (int(decoded.offset_nm[0]), int(decoded.offset_nm[1]))
    date = decoded.creation_date
    return LoweringOptions(
        decimal_digits=decoded.decimal_digits,
        offset_nm=_output_translation(view, decoded.datum, offset),
        x2_attributes=decoded.x2_attributes,
        same_coordinates=(
            decoded.same_coordinates
            if isinstance(decoded.same_coordinates, str)
            else None
        ),
        creation_date=datetime.fromisoformat(date) if isinstance(date, str) else None,
    )


def lowered_view_layer(
    view: FabView,
    layer_key: str,
    options: LoweringOptions,
    designators: Mapping[str, str],
) -> tuple[GerberLayerImage, tuple[PlacedItem, ...]]:
    """``write_gerber``'s image of one layer key of a view and the items it
    lowered, which its ``written_items`` and diagnostics index; each land's
    component by its designator (``designators``)."""

    layer = layer_items(view, layer_key, designators)
    image = lower_items(layer.items, layer.layer, options, layer.film_start)
    return (
        replace(
            image,
            diagnostics=(*_not_placed(layer.not_placed), *image.diagnostics),
        ),
        layer.items,
    )


def _not_placed(
    not_placed: Sequence[tuple[str, str]],
) -> tuple[FabWriterDiagnostic, ...]:
    """Each item the writer could not place, as its error."""

    return tuple(
        FabWriterDiagnostic(
            "error",
            "gerber_item_not_written",
            f"{named} is not written: {why}",
            -1,
            named,
            None,
        )
        for named, why in not_placed
    )


def view_designators(view: FabView) -> dict[str, str]:
    """Each component's designator by its id, for X2 ``.C``: the view's
    ``placements()`` (records alone), not ``components()``, which builds
    every package, which ``.C`` does not need and which costs minutes on a
    large board; a component of no designator is left out."""

    return {
        component.id: component.designator
        for component in view.placements()
        if component.designator
    }


def _flash(layer: PlacedLayer, item: PlacedItem) -> bool:
    """Whether the item is a hole's flash on a plane layer's film."""

    return layer.plane and item.kind == PLANE_CLEAR_KIND


@dataclass
class _Film:
    """A layer's film as it is written: its commands so far, its notes, its
    polarity, its X2 film polarity and the items it has written."""

    commands: list[GerberCommand]
    diagnostics: list[FabWriterDiagnostic]
    polarity: Polarity
    film: FilmPolarity
    written: int = 0
    written_items: list[int] = field(default_factory=list)


def _film_start(
    layer: PlacedLayer, film_start: Sequence[PlacedArea] | None, grid: _Grid
) -> _Film:
    """A plane layer whose film starts from the profile is a negative
    film: the PROFILE row's board area dark, then its cutouts clear, as the
    items state them, its items then drawn clear; any other layer is
    positive."""

    film = _Film([], [], "dark", _FILM_POLARITY.get(layer.role, "Positive"))
    if layer.plane and film_start:
        for area in film_start:
            polarity: Polarity = "clear" if area.kind == PROFILE_CUTOUT_KIND else "dark"
            film.commands.extend(item_commands(area, grid, polarity))
        film.polarity, film.film = "clear", "Negative"
    elif layer.plane:
        film.diagnostics.append(
            FabWriterDiagnostic(
                "warning",
                "gerber_plane_without_profile",
                f"Plane layer {layer.name!r} has no board profile; written as a positive film.",
                -1,
            )
        )
    return film


def _left_out(
    index: int, item: PlacedItem, options: LoweringOptions, grid: _Grid
) -> FabWriterDiagnostic | None:
    """The note for an item the film leaves out: a named region, a dot or a
    butt- or square-capped stroke, which the view states as areas."""

    if item.kind == NAMED_REGION_KIND:
        return _named_region_omitted(index, item)
    if isinstance(item, PlacedStroke) and covered_shapes(item) is not None:
        if stroke_dot(item) is not None:
            return _dot_not_stated(index, item)
        return _cap_not_stated(index, item)
    return None


def _dot_not_stated(index: int, item: PlacedStroke) -> FabWriterDiagnostic:
    return FabWriterDiagnostic(
        "warning",
        "stroke_dot_not_stated",
        f"{item.kind} {item.id or index} on {item.layer!r} is not written: a "
        "dot is drawn only as the disk the Fab view states for it.",
        index,
        item.id,
        item.source,
    )


def _cap_not_stated(index: int, item: PlacedStroke) -> FabWriterDiagnostic:
    return FabWriterDiagnostic(
        "warning",
        "stroke_cap_not_stated",
        f"{item.kind} {item.id or index} on {item.layer!r} is not written: a "
        f"{item.cap}-capped stroke is drawn only as the areas the Fab view "
        "states for it.",
        index,
        item.id,
        item.source,
    )


def _item_lowered(
    item: PlacedItem, layer: PlacedLayer, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """One item's commands: a plane's flash a pad in the film's other
    polarity, a pad or via land a pad on copper and pad masters, any other
    item drawn."""

    if _flash(layer, item) and isinstance(item, PlacedArea):
        return pad_commands(item.shape, grid, "clear" if polarity == "dark" else "dark")
    pad_film = layer.role in ("conductor", "pad_master")
    if pad_film and isinstance(item, PlacedLand) and item.kind in PAD_KINDS:
        return pad_commands(item.shape, grid, polarity)
    return item_commands(item, grid, polarity)


def lower_items(
    items: Sequence[PlacedItem],
    layer: PlacedLayer,
    options: LoweringOptions = LoweringOptions(),
    film_start: Sequence[PlacedArea] | None = None,
) -> GerberLayerImage:
    """Lower one layer's items in order; an item that cannot be written costs
    only itself and is named by a ``gerber_item_not_written`` error.

    A plane layer whose film starts from the profile (``film_start``, the
    PROFILE row's areas) is a negative film: the board area dark, then the
    cutouts and every item clear but its flashes, then each flash dark,
    flashed as a pad (``plane_clear``).
    """

    grid = _Grid(options, flashes=layer.role != "conductor")
    film = _film_start(layer, film_start, grid)
    # A plane layer draws its areas, then each hole's flash over them.
    order = [index for index, item in enumerate(items) if not _flash(layer, item)]
    order += [index for index, item in enumerate(items) if _flash(layer, item)]
    for index in order:
        _write_item(film, index, items[index], (layer, options, grid))
    attributes: tuple[GerberAttribute, ...] = ()
    if options.x2_attributes:
        attributes = file_attributes(
            layer, film.film, options.same_coordinates, options.creation_date
        )
        if not any(name == ".FileFunction" for name, _ in attributes):
            film.diagnostics.append(_file_function_unknown(layer))
    document = GerberDocument(
        options.format,
        tuple(film.commands),
        film.film if options.x2_attributes else None,
        attributes,
    )
    return GerberLayerImage(
        serialize(document),
        film.written,
        tuple(film.diagnostics),
        tuple(sorted(film.written_items)),
    )


def _write_item(
    film: _Film,
    index: int,
    item: PlacedItem,
    context: tuple[PlacedLayer, LoweringOptions, _Grid],
) -> None:
    """One item written to the film, or the note for why it is not."""

    layer, options, grid = context
    note = _left_out(index, item, options, grid)
    if note is not None:
        film.diagnostics.append(note)
        return
    try:
        lowered = _item_lowered(item, layer, grid, film.polarity)
    except (ValueError, OverflowError):
        # Rounding a NaN or an infinity to the grid is the one way a stated
        # item cannot be written.
        film.diagnostics.append(
            _not_written(index, item, "it has a number that is not finite")
        )
        return
    extent = _beyond_range(lowered)
    if extent is not None:
        film.diagnostics.append(_out_of_range(index, item, extent, grid))
        return
    if options.x2_attributes:
        lowered = labelled(
            lowered,
            aperture_function(layer, item),
            object_attributes(layer, item),
        )
    if not lowered:
        # An item that draws nothing (a region of no area) is not written.
        return
    film.commands.extend(lowered)
    film.written += 1
    film.written_items.append(index)


def labelled(
    commands: Sequence[GerberCommand],
    function: str | None,
    attributes: tuple[GerberAttribute, ...],
) -> list[GerberCommand]:
    """The commands with their X2 aperture function and object attributes;
    a region takes the function itself, a flash or draw through its
    aperture, so each function has its own apertures (5.6.10)."""

    out: list[GerberCommand] = []
    for command in commands:
        if isinstance(command, GerberRegion):
            out.append(
                replace(command, aperture_function=function, attributes=attributes)
            )
        else:
            aperture = replace(command.aperture, aperture_function=function)
            out.append(replace(command, aperture=aperture, attributes=attributes))
    return out


def _file_function_unknown(layer: PlacedLayer) -> FabWriterDiagnostic:
    return FabWriterDiagnostic(
        "warning",
        "gerber_file_function_unknown",
        f"Copper layer {layer.name!r} has no place in the copper stack (its "
        "copper_index), so its .FileFunction is not written.",
        -1,
    )


def _not_written(index: int, item: PlacedItem, why: str) -> FabWriterDiagnostic:
    return FabWriterDiagnostic(
        "error",
        "gerber_item_not_written",
        f"{item.kind} {item.id or index} on {item.layer!r} is not written: {why}.",
        index,
        item.id,
        item.source,
    )


# A Gerber coordinate is a 32-bit signed integer (3.4.1): at six decimals
# of a millimetre, within -2147.483648 mm and 2147.483647 mm.
_INT32 = 2**31


def _integers(command: GerberCommand) -> Iterator[tuple[int, int, bool]]:
    """Every coordinate pair the command writes as integers, and whether it
    is an arc's centre offset from where the arc starts (I, J): its points,
    the offsets, and a block aperture's points about its flash."""

    if isinstance(command, GerberFlash):
        yield command.point.x, command.point.y, False
        if isinstance(command.aperture, GerberBlockAperture):
            yield from _integers(command.aperture.region)
    elif isinstance(command, GerberLine):
        yield command.start.x, command.start.y, False
        yield command.end.x, command.end.y, False
    elif isinstance(command, GerberArc):
        start, center = command.start, command.center
        yield start.x, start.y, False
        yield command.end.x, command.end.y, False
        yield center.x - start.x, center.y - start.y, True
    elif isinstance(command, GerberRegion):
        at = command.start
        yield at.x, at.y, False
        for segment in command.segments:
            yield segment.end.x, segment.end.y, False
            if isinstance(segment, GerberContourArc):
                yield segment.center.x - at.x, segment.center.y - at.y, True
            at = segment.end


def _beyond_range(
    commands: Sequence[GerberCommand],
) -> tuple[int, int, int, int, int] | None:
    """When any integer the commands write is beyond a 32-bit Gerber
    coordinate: the extent of their points in ticks (x0, y0, x1, y1) and the
    largest arc centre offset, else ``None``."""

    found = [item for command in commands for item in _integers(command)]
    if all(-_INT32 <= x < _INT32 and -_INT32 <= y < _INT32 for x, y, _ in found):
        return None
    xs = [x for x, _, offset in found if not offset]
    ys = [y for _, y, offset in found if not offset]
    reach = max((max(abs(x), abs(y)) for x, y, offset in found if offset), default=0)
    return min(xs), min(ys), max(xs), max(ys), reach


def _out_of_range(
    index: int,
    item: PlacedItem,
    extent: tuple[int, int, int, int, int],
    grid: _Grid,
) -> FabWriterDiagnostic:
    """An item no Gerber file can hold: a file-format bound, not a rule about
    where items lie."""

    mm = 1e6 * grid.k
    x0, y0, x1, y1, reach = (value / mm for value in extent)
    limit = (_INT32 - 1) / mm
    offset = f" and an arc's centre lies {reach:.6f} mm from its start" if reach else ""
    return FabWriterDiagnostic(
        "error",
        "gerber_coordinate_out_of_range",
        f"{item.kind} {item.id or index} on {item.layer!r} is not written: it "
        f"spans x {x0:.6f} to {x1:.6f} mm and y {y0:.6f} to {y1:.6f} mm in output "
        f"coordinates{offset}, and a Gerber coordinate is "
        f"a 32-bit integer (Ucamco 2026.05 3.4.1), so no file holds a point "
        f"beyond {limit:.6f} mm at this format.",
        index,
        item.id,
        item.source,
    )


def _named_region_omitted(index: int, item: PlacedItem) -> FabWriterDiagnostic:
    """A named region (Regions6 ``KIND=2``) is not plotted: Altium's Gerber
    leaves every one out, though its IPC-2581 writes them."""

    return FabWriterDiagnostic(
        "info",
        "gerber_named_region_omitted",
        f"{item.kind} {item.id or index} on {item.layer!r} is a named region, "
        "which Altium's Gerber does not plot.",
        index,
    )


def item_commands(
    item: PlacedItem, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    if isinstance(item, PlacedStroke):
        return _stroke_commands(item, grid, polarity)
    return shape_commands(item.shape, grid, polarity)


def shape_commands(
    shape: PlacedShape, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    if isinstance(shape, PlacedDisk):
        return _disk_commands(shape, grid, polarity)
    if isinstance(shape, PlacedRect):
        return _rect_commands(shape.corners, grid, polarity)
    if isinstance(shape, PlacedCapsule):
        return _round_draw(shape.start, shape.end, 2.0 * shape.radius, grid, polarity)
    return [
        command
        for contour in outline_contours(shape.pieces, shape.holes)
        for command in _region_commands(contour, grid, polarity)
    ]


# Apertures ---------------------------------------------------------------------


def _disk_commands(
    disk: PlacedDisk, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    if disk.hole > 0.0:
        if disk.hole >= disk.radius:
            return []
        middle = (disk.radius + disk.hole) / 2.0
        return _circle_draw(
            disk.center, middle, disk.radius - disk.hole, grid, polarity
        )
    diameter = grid.size(2.0 * disk.radius)
    if diameter <= 0:
        return []
    if not grid.flashes:
        return _circle_region(disk.center, disk.radius, grid, polarity)
    aperture = GerberCircleAperture(diameter)
    return [GerberFlash(grid.point(disk.center), aperture, polarity)]


def _circle_region(
    center: PlacedPoint, radius: float, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A disk as one region of two half turns, where no flash may draw it."""

    c = grid.point(center)
    right = grid.point((center[0] + radius, center[1]))
    left = grid.point((center[0] - radius, center[1]))
    if right == left:
        return []
    segments = (GerberContourArc(left, c, False), GerberContourArc(right, c, False))
    return [GerberRegion(right, segments, polarity)]


def _circle_draw(
    center: PlacedPoint, radius: float, width: float, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A full circle drawn as two half turns of a round aperture."""

    c = grid.point(center)
    right = grid.point((center[0] + radius, center[1]))
    left = grid.point((center[0] - radius, center[1]))
    if right == left:
        return _disk_commands(PlacedDisk(center, radius + width / 2.0), grid, polarity)
    if grid.size(width) <= 0:
        return []
    aperture = GerberCircleAperture(grid.size(width))
    return [
        GerberArc(right, left, c, aperture, False, polarity),
        GerberArc(left, right, c, aperture, False, polarity),
    ]


def _round_draw(
    start: PlacedPoint, end: PlacedPoint, width: float, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A round aperture drawn from start to end; a flash where they meet."""

    if grid.size(width) <= 0:
        return []
    aperture = GerberCircleAperture(grid.size(width))
    a, b = grid.point(start), grid.point(end)
    if a == b:
        if not grid.flashes:
            return _circle_region(start, width / 2.0, grid, polarity)
        return [GerberFlash(a, aperture, polarity)]
    return [GerberLine(a, b, aperture, polarity)]


def _axis_aligned(corners: Sequence[PlacedPoint], epsilon: float) -> bool:
    for index, (x0, y0) in enumerate(corners):
        x1, y1 = corners[(index + 1) % len(corners)]
        if abs(x1 - x0) > epsilon and abs(y1 - y0) > epsilon:
            return False
    return True


def _rect_commands(
    corners: Sequence[PlacedPoint], grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A rectangle aperture flash when the corners are axis-aligned on the
    grid, otherwise a four-corner region."""

    if not _axis_aligned(corners, grid.half_tick_nm):
        return _region_commands(ring_nodes(list(corners)), grid, polarity)
    if not grid.flashes:
        return _region_commands(ring_nodes(list(corners)), grid, polarity)
    xs = [x for x, _ in corners]
    ys = [y for _, y in corners]
    width, height = grid.size(max(xs) - min(xs)), grid.size(max(ys) - min(ys))
    if width <= 0 or height <= 0:
        return []
    center = ((max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0)
    return [
        GerberFlash(
            grid.point(center), GerberRectangleAperture(width, height), polarity
        )
    ]


# Pads --------------------------------------------------------------------------


def pad_commands(
    shape: PlacedShape, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A pad or via land as one flash (6.4): a circle (with its hole for an
    annulus), a rectangle or an obround where its shape is axis-aligned, an
    outline macro for any other polygon, the rounded macro of a rounded
    rectangle the view states (``PlacedOutline.rounded``), a block aperture
    holding its region otherwise. The flash covers exactly what the region
    would."""

    pads = grid.with_flashes()
    if isinstance(shape, PlacedDisk):
        if shape.hole <= 0.0:
            return _disk_commands(shape, pads, polarity)
        return _annulus_flash(shape, pads, polarity)
    if isinstance(shape, PlacedRect):
        if _axis_aligned(shape.corners, grid.half_tick_nm):
            return _rect_commands(shape.corners, pads, polarity)
        return _outline_flash([list(shape.corners)], grid, polarity)
    if isinstance(shape, PlacedCapsule):
        return _capsule_flash(shape, pads, polarity)
    rings = [list(shape.pieces), *(list(hole) for hole in shape.holes)]
    if all(not isinstance(piece, PlacedArc) for ring in rings for piece in ring):
        return _outline_flash(_points_of(rings), grid, polarity)
    # A rounded rectangle the view states flashes as its macro.
    if shape.rounded is not None:
        return _rounded_flash(
            shape.rounded.centers, shape.rounded.radius, grid, polarity
        )
    return [
        flash
        for contour in outline_contours(shape.pieces, shape.holes)
        for flash in _block_flash(contour, grid, polarity)
    ]


def _points_of(rings: list[list[PlacedPiece]]) -> list[list[PlacedPoint]]:
    """Rings of corners only, as an arc-free outline's pieces are."""

    return [
        [piece for piece in ring if not isinstance(piece, PlacedArc)] for ring in rings
    ]


def _annulus_flash(
    disk: PlacedDisk, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """An annulus as a circle with a round hole, which shows what lies under it."""

    if disk.hole >= disk.radius:
        return []
    diameter, hole = grid.size(2.0 * disk.radius), grid.size(2.0 * disk.hole)
    if diameter <= 0:
        return []
    if hole <= 0:
        return _disk_commands(PlacedDisk(disk.center, disk.radius), grid, polarity)
    aperture = GerberCircleAperture(diameter, hole=hole)
    return [GerberFlash(grid.point(disk.center), aperture, polarity)]


def _capsule_flash(
    capsule: PlacedCapsule, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """An axis-aligned capsule as an obround, any other as a rounded macro."""

    across = grid.size(2.0 * capsule.radius)
    if across <= 0:
        return []
    a, b = grid.point(capsule.start), grid.point(capsule.end)
    if a.y == b.y or a.x == b.x:
        width = abs(b.x - a.x) + across if a.y == b.y else across
        height = abs(b.y - a.y) + across if a.x == b.x else across
        center = GerberPoint((a.x + b.x) // 2, (a.y + b.y) // 2)
        if (a.x + b.x) % 2 == 0 and (a.y + b.y) % 2 == 0:
            aperture = GerberObroundAperture(width, height)
            return [GerberFlash(center, aperture, polarity)]
    return _rounded_flash([capsule.start, capsule.end], capsule.radius, grid, polarity)


def _anchor(points: Sequence[GerberPoint]) -> GerberPoint:
    """The flash point of a macro or block pad: its box's centre on the grid."""

    xs = [point.x for point in points]
    ys = [point.y for point in points]
    return GerberPoint((min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2)


def _outline_flash(
    rings: list[list[PlacedPoint]], grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A polygon pad as an outline macro: its outline exposed, its holes
    erased. A ring the grid collapses, or a polygon of more vertices than a
    macro holds, is a block instead."""

    snapped = [_ring(ring, grid) for ring in rings]
    if (
        len(snapped[0]) < 3
        or any(len(ring) > OUTLINE_MACRO_VERTICES for ring in snapped)
        or any(0 < len(ring) < 3 for ring in snapped[1:])
    ):
        outer, holes = rings[0], rings[1:]
        contours = outline_contours(tuple(outer), tuple(tuple(hole) for hole in holes))
        return [
            flash
            for contour in contours
            for flash in _block_flash(contour, grid, polarity)
        ]
    anchor = _anchor(snapped[0])
    moved = [tuple(_moved(point, anchor) for point in ring) for ring in snapped if ring]
    primitives = (
        GerberMacroOutline(moved[0]),
        *(GerberMacroOutline(ring, exposure=False) for ring in moved[1:]),
    )
    return [GerberFlash(anchor, GerberMacroAperture(primitives), polarity)]


def _rounded_flash(
    centers: Sequence[PlacedPoint], radius: float, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A convex polygon of ``centers`` grown by ``radius`` as one macro: a
    circle at each centre, a vector line twice the radius wide along each
    centre edge, and the centres' outline when there are three or more."""

    diameter = grid.size(2.0 * radius)
    if diameter <= 0:
        return []
    points = _ring(centers, grid) or [grid.point(centers[0])]
    anchor = _anchor(points)
    moved = [_moved(point, anchor) for point in points]
    primitives: list[GerberMacroPrimitive] = [
        GerberMacroCircle(diameter, point) for point in moved
    ]
    edges = list(zip(moved, moved[1:] + moved[:1])) if len(moved) > 2 else []
    if len(moved) == 2:
        edges = [(moved[0], moved[1])]
    primitives += [GerberMacroVectorLine(diameter, a, b) for a, b in edges]
    if len(moved) > 2:
        primitives.append(GerberMacroOutline(tuple(moved)))
    aperture = GerberMacroAperture(tuple(primitives))
    return [GerberFlash(anchor, aperture, polarity)]


def _ring(points: Sequence[PlacedPoint], grid: _Grid) -> list[GerberPoint]:
    """A ring's points on the grid, repeats the grid makes dropped."""

    ring: list[GerberPoint] = []
    for point in points:
        snapped = grid.point(point)
        if not ring or snapped != ring[-1]:
            ring.append(snapped)
    while len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    return ring


def _moved(point: GerberPoint, anchor: GerberPoint) -> GerberPoint:
    return GerberPoint(point.x - anchor.x, point.y - anchor.y)


def _block_flash(
    nodes: Sequence[Node], grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """A pad of any outline as a block aperture holding its one dark region,
    relative to the flash point (4.11)."""

    region = _region_commands(nodes, grid, "dark")
    if not region:
        return []
    (contour,) = region
    assert isinstance(contour, GerberRegion)
    points = [contour.start, *(segment.end for segment in contour.segments)]
    anchor = _anchor(points)
    segments = tuple(
        GerberContourArc(
            _moved(segment.end, anchor),
            _moved(segment.center, anchor),
            segment.clockwise,
        )
        if isinstance(segment, GerberContourArc)
        else GerberContourLine(_moved(segment.end, anchor))
        for segment in contour.segments
    )
    relative = GerberRegion(_moved(contour.start, anchor), segments)
    return [GerberFlash(anchor, GerberBlockAperture(relative), polarity)]


# Regions -----------------------------------------------------------------------


def _region_commands(
    nodes: Sequence[Node], grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    """One contour through the nodes; segments the grid collapses are dropped."""

    if not nodes:
        return []
    points = [grid.point(node.point) for node in nodes]
    start = previous = points[0]
    segments: list[GerberContourSegment] = []
    for index, node in enumerate(nodes):
        end = points[(index + 1) % len(points)]
        if end == previous:
            continue
        center = None if node.center is None else grid.point(node.center)
        if center is None or not _arc_part_reads(previous, end, center, node.clockwise):
            segments.append(GerberContourLine(end))
        else:
            segments.append(GerberContourArc(end, center, node.clockwise))
        previous = end
    start, segments = _without_spikes(*_arcs_on_their_points(start, segments))
    if len(segments) < 2:
        return []
    return [GerberRegion(start, tuple(segments), polarity)]


def _arcs_on_their_points(
    start: GerberPoint, segments: Sequence[GerberContourSegment]
) -> tuple[GerberPoint, list[GerberContourSegment]]:
    """The contour with each arc ending on the point after it where that
    point is within one grid unit of the arc's end on each axis: a saved
    region's corner after an arc sits a nanometre or so from the arc's own
    end, and Altium ends a true arc on the corner, one point, with no line
    after it. The arc keeps its centre (its I and J); the line of less than
    a unit goes. A contour starting on such an arc's end starts on the
    point after it instead."""

    kept: list[GerberContourSegment] = []
    for segment in segments:
        last = kept[-1] if kept else None
        if isinstance(last, GerberContourArc) and _sub_unit_line(last.end, segment):
            kept[-1] = GerberContourArc(segment.end, last.center, last.clockwise)
            continue
        kept.append(segment)
    if (
        len(kept) > 2
        and isinstance(kept[-1], GerberContourArc)
        and _sub_unit_line(start, kept[0])
    ):
        start = kept[0].end
        kept = kept[1:]
        last = kept[-1]
        assert isinstance(last, GerberContourArc)
        kept[-1] = GerberContourArc(start, last.center, last.clockwise)
    return start, kept


def _sub_unit_line(at: GerberPoint, segment: GerberContourSegment) -> bool:
    """Whether a segment is a line from ``at`` within one grid unit of it on
    each axis."""

    return isinstance(segment, GerberContourLine) and (
        max(abs(segment.end.x - at.x), abs(segment.end.y - at.y)) <= 1
    )


def _arc_part_reads(
    start: GerberPoint, end: GerberPoint, center: GerberPoint, clockwise: bool
) -> bool:
    """Whether an arc part, at most a quarter turn (``ring_nodes`` splits arcs
    at the quadrants), reads as that arc on the grid: its ends more than one
    unit apart, and turning its own way about its centre (exact on the grid's
    integers). An arc part of almost no sweep, such as the sliver a quadrant
    split leaves, has ends a unit apart: a reader may take them as one point
    and draw a full circle, as Ucamco 2026.05 section 4.7.2 draws one where
    they coincide, and a centre rounded across them reads the long way round.
    Drawn as the line between its ends it stays within the grid of its arc."""

    if max(abs(end.x - start.x), abs(end.y - start.y)) <= 1:
        return False
    ux, uy = start.x - center.x, start.y - center.y
    vx, vy = end.x - center.x, end.y - center.y
    cross = ux * vy - uy * vx
    return cross < 0 if clockwise else cross > 0


def _turns_back(a: GerberPoint, b: GerberPoint, c: GerberPoint) -> bool:
    """Whether the line from ``b`` to ``c`` runs straight back along ``a`` to
    ``b`` (exact on the grid's integers)."""

    ux, uy = b.x - a.x, b.y - a.y
    vx, vy = c.x - b.x, c.y - b.y
    return ux * vy - uy * vx == 0 and ux * vx + uy * vy < 0


def _spikes_dropped(
    start: GerberPoint, segments: Sequence[GerberContourSegment]
) -> tuple[list[GerberContourSegment], list[GerberPoint]]:
    """The segments with each spike tip inside the contour dropped, and the
    point each kept segment starts from (then the last one's end)."""

    kept: list[GerberContourSegment] = []
    ends = [start]
    for segment in segments:
        while (
            isinstance(segment, GerberContourLine)
            and kept
            and isinstance(kept[-1], GerberContourLine)
            and _turns_back(ends[-2], ends[-1], segment.end)
        ):
            kept.pop()
            ends.pop()
        if not (isinstance(segment, GerberContourLine) and segment.end == ends[-1]):
            kept.append(segment)
            ends.append(segment.end)
    return kept, ends


def _without_spikes(
    start: GerberPoint, segments: Sequence[GerberContourSegment]
) -> tuple[GerberPoint, list[GerberContourSegment]]:
    """The contour without its spikes: a line straight back along the line
    before it, such as a zero-width spike of a pour's outline or a sliver
    the grid flattens. A spike covers nothing, so dropping its tip leaves the
    image as it is; left in, its two segments are fully coincident and read
    as a cut-in, which mixes directions with the contour's horizontal cut-ins
    when it is not horizontal (Ucamco 2026.05 section 4.10.3). A tip at the
    contour's start is dropped by starting at the next point."""

    kept, ends = _spikes_dropped(start, segments)
    for _ in range(len(kept)):
        if not (
            len(kept) >= 2
            and isinstance(kept[0], GerberContourLine)
            and isinstance(kept[-1], GerberContourLine)
            and _turns_back(ends[-2], ends[0], ends[1])
        ):
            break
        kept, ends = _spikes_dropped(ends[1], [*kept[1:], kept[0]])
    return ends[0], kept


# Strokes -----------------------------------------------------------------------


def _stroke_commands(
    stroke: PlacedStroke, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    # A dot comes as its disk (``_left_out``).
    if stroke.width <= 0.0:
        return []
    if stroke.center is None:
        return _line_commands(stroke, grid, polarity)
    return _arc_commands(stroke, stroke.center, grid, polarity)


def _line_commands(
    stroke: PlacedStroke, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    # A capped stroke comes as its areas (``_left_out``).
    if stroke.cap != "round":
        return []
    return _round_draw(stroke.start, stroke.end, stroke.width, grid, polarity)


def _arc_commands(
    stroke: PlacedStroke, center: PlacedPoint, grid: _Grid, polarity: Polarity
) -> list[GerberCommand]:
    radius = math.dist(center, stroke.start)
    # A stroke whose ends lie within COINCIDENT_NM is a full turn, as the view states it.
    if math.dist(stroke.start, stroke.end) <= COINCIDENT_NM:
        # A full turn has no ends, so every cap draws the same ring.
        return _circle_draw(center, radius, stroke.width, grid, polarity)
    if stroke.cap == "round":
        if grid.size(stroke.width) <= 0:
            return []
        aperture = GerberCircleAperture(grid.size(stroke.width))
        a, b = grid.point(stroke.start), grid.point(stroke.end)
        if a == b:
            if not grid.flashes:
                return _circle_region(stroke.start, stroke.width / 2.0, grid, polarity)
            return [GerberFlash(a, aperture, polarity)]
        return [
            GerberArc(a, b, grid.point(center), aperture, stroke.clockwise, polarity)
        ]
    # A capped stroke comes as its areas (``_left_out``).
    return []


__all__ = (
    "GerberLayerImage",
    "LoweringOptions",
    "write_gerber",
)
