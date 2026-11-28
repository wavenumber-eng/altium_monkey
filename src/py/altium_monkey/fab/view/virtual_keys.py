"""The answers of a Fab view's virtual layer keys (``FabView.layer``), each
read from what the view already draws:

- ``TOPPADMASTER``, ``BOTTOMPADMASTER``: the pad lands of the cached
  ``TOP`` or ``BOTTOM`` answer, with that layer's diagnostics of those pads
  and the board's own errors (``drawn_here``); no draw of their own.
- ``DRILLGUIDE<n>``, ``DRILLDRAWING<n>``: pair ``n``'s film
  (``PcbFabView._drill_film``), its marks and the drill layer's artwork, the
  artwork's diagnostics apart (``LayerAnswer.artwork_diagnostics``).
- ``PROFILE``: the profile film, a ``profile_board`` area of the outer ring
  and a ``profile_cutout`` area of each cutout (``PcbFabView._profile``).
- ``ROUT``: the board-edge rout round the profile and each copy's outline
  for the context's tool (``rout_rings``).
- ``PLANE<n>COPPER``: the plane's positive copper, the view's own rule
  (``copper_layer`` on a plane, ``_positive_plane_product``): each area less
  every void that meets it, and each thermal relief's core and spokes as
  items of their own, all ``plane_region`` copper (the closed kinds hold no
  relief kind); when plotted, a spoke as the rectangle it covers (D3).
  Derived once per draw stage and never made canonical: its regions are
  already simple.
- ``TOPSOLDERCOVER``, ``BOTTOMSOLDERCOVER``: the mask as a film, not a
  boolean (its row starts from the profile, dark): the openings of every film
  of the face, then each open bore and each board region of the face that no
  mask or coverlay coats, as ``mask_cover`` areas, clear.
- ``DIELECTRIC<n>``: no items (a matrix row only).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, cast

from msgspec import UNSET, UnsetType

from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.altium_pcb_layer_context import (
    PcbContextPhysicalRow,
    PcbDielectricType,
    PcbLayerContext,
    PcbPhysicalRowFamily,
    PcbSubstackKind,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_pcb_embedded_board import AltiumPcbEmbeddedBoard
from altium_monkey.altium_record_pcb__shapebased_region import PcbExtendedVertex
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.altium_pcb_drill_rendering import should_render_via_drill_hole
from altium_monkey.fab.geometry.placed import PLANE_REGION_KIND
from altium_monkey.fab.geometry.placed import placed_profile
from altium_monkey.fab.view.board_edge_rout import rout_rings
from altium_monkey.fab.view.board_regions import region_holes, region_outline
from altium_monkey.fab.view.embedded_boards import (
    board_copy_profiles,
    child_board_view,
)
from altium_monkey.fab.view.layer_matrix import COVERED_MASKS, is_numbered_film
from altium_monkey.fab.view.normalize import (
    LayerAnswer,
    LayerEntry,
    Normalizer,
    place_ring,
    source_ids,
)
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabLand,
    FabLayer,
    FabLayerItems,
    FabRout,
    FabStroke,
)
from altium_monkey.geom.generated import GeomAffine2D, GeomPlanarRegion, GeomRing2D

if TYPE_CHECKING:
    from altium_monkey.fab.view.pcb_fab_view import (
        PcbFabDiagnostic,
        PcbFabView,
        DrawnHole,
    )
    from altium_monkey.fab.view.queries import FabView

# The profile film's areas, as the view names them.
PROFILE_BOARD_KIND = "profile_board"
PROFILE_CUTOUT_KIND = "profile_cutout"
# A cover's own clear areas: its open bores and uncoated board regions.
MASK_COVER_KIND = "mask_cover"
# The physical rows that coat a board region's face with a film.
_FILM_ROWS = frozenset(
    {PcbPhysicalRowFamily.SOLDER_MASK, PcbPhysicalRowFamily.COVERLAY}
)
_FLIPPED = {
    PcbLayerRef.from_legacy(PcbLayer.TOP): PcbLayerRef.from_legacy(PcbLayer.BOTTOM),
    PcbLayerRef.from_legacy(PcbLayer.BOTTOM): PcbLayerRef.from_legacy(PcbLayer.TOP),
}


@dataclass(frozen=True, slots=True)
class _Area:
    """A virtual key's area as a draw item: its id (which the items name
    it by), its shape on the board and the record it states, if any."""

    id: str
    geometry: GeomPlanarRegion
    source_object: object | None = None
    source_to_board: GeomAffine2D = field(default_factory=GeomAffine2D.identity)


def _listed[T](items: tuple[T, ...] | UnsetType) -> tuple[T, ...]:
    return () if isinstance(items, UnsetType) else items


def _empty(key: str) -> LayerAnswer:
    return LayerAnswer(FabLayerItems(key=key), (), 0, ())


def drawn_here(
    diagnostics: Sequence[PcbFabDiagnostic], sources: Sequence[object]
) -> list[PcbFabDiagnostic]:
    """The diagnostics of a layer's product that concern a pad master: those
    naming a source whose land it draws, and the board's own errors, which
    name no record of the board (a panel's missing child board: every film
    lacks its copies). A diagnostic of another item stays on its layer."""

    drawn = {id(source) for source in sources if source is not None}
    return [
        item
        for item in diagnostics
        if id(item.source_object) in drawn
        or (
            item.severity == "error"
            and (
                item.source_object is None
                or isinstance(item.source_object, AltiumPcbEmbeddedBoard)
            )
        )
    ]


def pad_master(view: FabView, row: FabLayer) -> LayerAnswer:
    """A pad master: the ``pad_land`` items of its copper layer's cached
    answer, each item's entry kept."""

    copper = view._answer(cast(str, row.base))
    lands = _listed(copper.items.lands)
    kept: list[FabLand] = []
    entries: list[LayerEntry] = []
    sources: list[object] = []
    start = 0
    for entry in copper.entries:
        taken = lands[start : start + entry.lands]
        start += entry.lands
        if entry.kind != "pad_land":
            continue
        sources.append(getattr(entry.item, "source_object", None))
        entries.append(
            LayerEntry(entry.item, entry.kind, lands=entry.lands, notes=entry.notes)
        )
        kept.extend(taken)
    items = FabLayerItems(key=row.key, lands=tuple(kept) or UNSET)
    return LayerAnswer(
        items, tuple(entries), 0, tuple(drawn_here(copper.diagnostics, sources))
    )


def drill_film(view: FabView, row: FabLayer) -> LayerAnswer:
    """A drill pair's guide or drawing: its marks, then the drill layer's
    artwork, with the output strings its key names."""

    draw = view._draw
    pair = next(
        (item for item in draw._drill_pairs() if item.number == row.drill_pair), None
    )
    if pair is None:
        return _empty(row.key)
    film = draw._drill_film(
        "drill_guide" if row.role == "drill_guide" else "drill_drawing",
        *pair.span,
        pair=pair.kind,
        output_strings=view._context.output_strings.get(row.key),
    )
    normalizer = view._normalizer(row.key)
    for mark in film.marks:
        normalizer.add_mark(mark)
    for drawn in film.artwork:
        normalizer.add(drawn, str(drawn.kind))
    answer = normalizer.finish(film.diagnostics)
    return replace(answer, artwork_diagnostics=film.artwork_diagnostics)


def profile_film(view: FabView, row: FabLayer) -> LayerAnswer:
    """The profile film (Altium's .GM): the board, then each cutout, each
    a filled region of its saved ring, canonical when plotted."""

    profile = view._draw._profile()
    normalizer = view._normalizer(row.key)
    if profile.outer is not None:
        normalizer.add(
            _Area("profile.board.0", GeomPlanarRegion(outer=profile.outer.geometry)),
            PROFILE_BOARD_KIND,
        )
        for number, cutout in enumerate(profile.cutouts):
            normalizer.add(
                _Area(
                    f"profile.cutout.{number}", GeomPlanarRegion(outer=cutout.geometry)
                ),
                PROFILE_CUTOUT_KIND,
            )
    return normalizer.finish()


def _copy_outlines(
    draw: PcbFabView,
) -> Iterator[tuple[str, GeomRing2D, GeomAffine2D]]:
    """Each copy's outline placed on the panel, with its id and placement;
    a copy with no outline, or placed by no rigid motion, has none."""

    for occurrence, profile in board_copy_profiles(draw):
        if profile.outer is None:
            continue
        outline = place_ring(profile.outer.geometry, occurrence.to_panel)
        if outline is not None:
            yield occurrence.id, outline, occurrence.to_panel


def board_edge_rout(view: FabView, row: FabLayer) -> LayerAnswer:
    """The board-edge rout round the profile and each copy's outline, for
    the context's tool (``PcbFabViewContext.board_edge_rout_tool``)."""

    draw = view._draw
    profile = draw._profile()
    if profile.outer is None:
        return _empty(row.key)
    placed = placed_profile(
        profile.outer.geometry,
        [cutout.geometry for cutout in profile.cutouts],
        _copy_outlines(draw),
    )
    if placed is None:
        return _empty(row.key)
    routs = tuple(
        FabRout(path=ring, copy=copy if copy is not None else UNSET)
        for copy, ring in rout_rings(placed, view._context.board_edge_rout_tool)
    )
    return LayerAnswer(FabLayerItems(key=row.key, routs=routs or UNSET), (), 0, ())


def plane_copper(view: FabView, row: FabLayer) -> LayerAnswer:
    """A plane's positive copper (``copper_layer`` on the plane, cut once per
    draw stage): every item ``plane_region`` copper, as drawn, a spoke an
    area when plotted, no region made canonical. Its diagnostics are its
    own: what the plane's draw reports is filed once, under the plane's key,
    as a cover's films' notes are."""

    draw = view._draw
    base = cast(str, row.base)
    real = view._real_layers().get(base)
    if real is None:
        return _empty(row.key)
    strings = view._context.output_strings.get(base)
    copper = draw._copper_layer(real.ref, output_strings=strings)
    normalizer = Normalizer(
        row.key,
        source_ids(draw),
        plotted=view._context.geometry == "plotted",
        degenerate=view._context.degenerate_strokes,
        canonical=False,
    )
    for item in copper.items:
        normalizer.add(item, PLANE_REGION_KIND)
    return normalizer.finish()


def _bore_owners(draw: PcbFabView) -> dict[str, tuple[PcbFabView, bool]]:
    """Each copy's child board's draw stage, and whether the copy is
    flipped, by the copy's id: a copy's bore is open as its child decides."""

    found: dict[str, tuple[PcbFabView, bool]] = {}
    for occurrence, _ in board_copy_profiles(draw):
        child = child_board_view(draw, occurrence)
        if child is not None:
            found[occurrence.id] = (child, occurrence.flipped)
    return found


def _open_bores(draw: PcbFabView, ref: PcbLayerRef) -> list[DrawnHole]:
    """The holes open on a face's copper layer ``ref``, as pcb-svg's mask
    leaves them open: each on the layer, a via with a drill hole the
    IPC-4761 treatment does not fill, a hole its mask decision leaves
    untented (``_hole_presentation_untented``; a copy's, its child's,
    flipped with a mirrored copy)."""

    owners: dict[str, tuple[PcbFabView, bool]] = {}
    found: list[DrawnHole] = []
    for item in draw._holes().items:
        if ref not in item.layer_refs:
            continue
        if isinstance(
            item.source_object, AltiumPcbVia
        ) and not should_render_via_drill_hole(item.source_object):
            continue
        if item.board_copy is not None and not owners:
            owners = _bore_owners(draw)
        if _untented(draw, item, ref, owners):
            found.append(item)
    return found


def _untented(
    draw: PcbFabView,
    item: DrawnHole,
    ref: PcbLayerRef,
    owners: dict[str, tuple[PcbFabView, bool]],
) -> bool:
    """Whether a hole's mask decision leaves it untented on ``ref``: the
    board's, or a copy's child's by the child's own side, which a flipped
    copy swaps. What the decision reports is its film's, filed once under
    the film's key, so the cover states none of it."""

    owner, side, asked = draw, ref, item
    if item.board_copy is not None:
        child = owners.get(item.board_copy.split("/", 1)[0])
        if child is None:
            return False
        owner, flipped = child
        side = _FLIPPED.get(ref, ref) if flipped else ref
        if side not in item.layer_refs:
            asked = replace(item, layer_refs=(*item.layer_refs, side))
    shown, _ = owner._hole_presentation_untented(asked, side)
    return shown


def _coated(context: PcbLayerContext, substack: int, top: bool) -> bool:
    """Whether a substack's face is coated by a film: its first physical row
    with a thickness, from that face, is a solder mask or a coverlay (on a
    flex substack, an overlay row saved as coverlay, as Altium's V7 import
    reads one with no StackupX type)."""

    rows = [row for row in context.physical_rows if substack in row.substacks]
    if not top:
        rows.reverse()
    first = next((row for row in rows if (row.thickness_nm or 0) > 0), None)
    if first is None:
        return False
    return first.family in _FILM_ROWS or _flex_coverlay(context, substack, first)


def _flex_coverlay(
    context: PcbLayerContext, substack: int, row: PcbContextPhysicalRow
) -> bool:
    """An overlay row of a flex substack saved as a coverlay: a film
    dielectric or a coverlay expansion."""

    if row.family != PcbPhysicalRowFamily.OVERLAY:
        return False
    flex = any(
        item.id == substack and item.kind == PcbSubstackKind.FLEX
        for item in context.substacks
    )
    film = row.dielectric_type == PcbDielectricType.FILM
    return flex and (film or (row.coverlay_expansion_nm or 0) > 0)


def board_region_shape(record: object) -> GeomPlanarRegion:
    """A board region's outline with exact arcs and its holes; raises
    ValueError for an outline that encloses no area."""

    from altium_monkey.fab.view.pcb_fab_view import (
        _ARC_INGRESS_ERROR_NM,
        _line_hole_rings,
        _line_region_ring,
        _shape_region_outline_ring,
    )

    outline = region_outline(record)
    outer = (
        _shape_region_outline_ring(
            cast("list[PcbExtendedVertex]", outline),
            arc_ingress_error_nm=_ARC_INGRESS_ERROR_NM,
        )
        if outline and isinstance(outline[0], PcbExtendedVertex)
        else _line_region_ring(outline, clockwise=False)
    )
    return GeomPlanarRegion(outer=outer, holes=_line_hole_rings(region_holes(record)))


def _uncoated_regions(draw: PcbFabView, top: bool) -> list[_Area]:
    """The board regions whose substack's face no film coats, as pcb-svg's
    mask leaves them open; a region holding no substack, or whose outline
    encloses nothing, is left out."""

    document = draw._pcbdoc
    context = document.layers()
    found: list[_Area] = []
    for index, record in enumerate(getattr(document, "board_regions", ()) or ()):
        if index >= len(context.board_regions):
            break
        substack = context.board_region(index).substack
        if substack is None or _coated(context, substack, top):
            continue
        try:
            shape = board_region_shape(record)
        except ValueError:
            continue
        found.append(_Area(f"board_region.{index}", shape))
    return found


def mask_cover(view: FabView, row: FabLayer) -> LayerAnswer:
    """A solder mask's cover: the openings of every film of the face, each
    film's answer in the matrix's order (a Text no film draws opens none,
    as on Altium's Gerber), then the face's open bores and uncoated board
    regions as ``mask_cover`` areas, in the view's geometry. Its
    diagnostics are its own: what the films report is filed once, under
    each film's key."""

    draw = view._draw
    base = cast(str, row.base)
    copper = next(
        PcbLayerRef.from_legacy(face)
        for mask, face in COVERED_MASKS
        if PcbLayerRef.from_legacy(mask).token == base
    )
    openings = _face_films(view, base)
    notes: list[PcbFabDiagnostic] = []
    normalizer = view._normalizer(row.key)
    for item in _open_bores(draw, copper):
        normalizer.add(item, MASK_COVER_KIND)
    for region in _uncoated_regions(draw, copper.legacy_layer == PcbLayer.TOP):
        normalizer.add(region, MASK_COVER_KIND)
    clears = normalizer.finish(notes)
    # The films' notes and diagnostics are each film's, not the cover's.
    films = replace(
        openings,
        entries=tuple(
            replace(entry, notes=[]) if entry.notes else entry
            for entry in openings.entries
        ),
        diagnostics=(),
    )
    return _joined(row.key, films, clears)


def _face_films(view: FabView, base: str) -> LayerAnswer:
    """The answers of mask ``base``'s films, its own and each numbered film
    of it, joined in the matrix's order."""

    films = [
        view._answer(layer.key)
        for layer in view.layers()
        if layer.key == base or (is_numbered_film(layer) and layer.base == base)
    ]
    joined = films[0]
    for film in films[1:]:
        joined = _joined(base, joined, film)
    return joined


def _joined(key: str, first: LayerAnswer, then: LayerAnswer) -> LayerAnswer:
    """Two answers as one key's: the first's items, then the second's, each
    list in that order, the areas of capped strokes and dots last."""

    def areas(answer: LayerAnswer) -> tuple[tuple[FabArea, ...], tuple[FabArea, ...]]:
        listed = _listed(answer.items.areas)
        return listed[: answer.stroke_area_start], listed[answer.stroke_area_start :]

    own_first, capped_first = areas(first)
    own_then, capped_then = areas(then)
    strokes: tuple[FabStroke, ...] = (
        *_listed(first.items.strokes),
        *_listed(then.items.strokes),
    )
    items = FabLayerItems(
        key=key,
        lands=(*_listed(first.items.lands), *_listed(then.items.lands)) or UNSET,
        strokes=strokes or UNSET,
        areas=(*own_first, *own_then, *capped_first, *capped_then) or UNSET,
    )
    return LayerAnswer(
        items,
        (*first.entries, *then.entries),
        len(own_first) + len(own_then),
        (*first.diagnostics, *then.diagnostics),
    )


__all__ = [
    "MASK_COVER_KIND",
    "PROFILE_BOARD_KIND",
    "PROFILE_CUTOUT_KIND",
    "board_edge_rout",
    "board_region_shape",
    "drawn_here",
    "drill_film",
    "mask_cover",
    "pad_master",
    "plane_copper",
    "profile_film",
]
