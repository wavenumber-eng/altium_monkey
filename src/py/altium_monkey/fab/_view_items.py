"""The writers' items of one layer key of a Fab view (Gerber and SVG).

Each land, area, stroke and clear of the view's answer (``FabView.layer``)
is placed on the board by the one placing operation
(``shape_from_geometry``; a mirror flips an arc's direction) and lowered in
the order the writers draw them: lands, areas, strokes, then a plane film's
clears. An item is named by the record it draws (its ``source``). An item
the placing cannot state (an elliptical or Bezier segment, a circle under a
placement that is not a rigid motion) is left out with the writer's error
(``gerber_item_not_written``, ``svg_item_not_written``), and the rest is
written.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias, TypeVar, cast

from msgspec import UNSET, UnsetType

from altium_monkey.fab.geometry.placed import (
    PlacedArea,
    PlacedShapeError,
    PlacedLand,
    PlacedLayer,
    PlacedItem,
    PlacedProfile,
    PlacedStroke,
    PLANE_CLEAR_KIND,
    StrokeCap,
    segments_from_path,
    shape_from_geometry,
)
from altium_monkey.fab.geometry.placed import placed_profile
from altium_monkey.fab.view.layer_matrix import PROFILE_KEY
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabClear,
    FabLand,
    FabLayer,
    FabStroke,
)
from altium_monkey.geom.generated import GeomAffine2D

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

ViewItem: TypeAlias = FabLand | FabArea | FabClear | FabStroke
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class LayerItems:
    """One layer key's items as the writer lowers them: its row, its items
    placed, the errors of those it could not place, and what its film
    starts from (the ``PROFILE`` key's areas, placed; None for a film that
    starts empty)."""

    layer: PlacedLayer
    items: tuple[PlacedItem, ...]
    not_placed: tuple[tuple[str, str], ...]
    film_start: tuple[PlacedArea, ...] | None


def _given(value: _T | UnsetType) -> _T | None:
    return None if value is UNSET else cast(_T, value)


def _members(value: Sequence[_T] | UnsetType) -> Sequence[_T]:
    return () if value is UNSET else cast(Sequence[_T], value)


def _placement(value: GeomAffine2D | UnsetType) -> GeomAffine2D:
    return GeomAffine2D.identity() if value is UNSET else value


def layer_row(view: FabView, layer_key: str) -> FabLayer:
    """The row of the view's layer matrix whose key is ``layer_key``.

    Raises ``ValueError`` when the matrix has no such layer."""

    for row in view.layers():
        if row.key == layer_key:
            return row
    raise ValueError(f"the Fab view has no layer {layer_key!r}")


def writer_layer(row: FabLayer) -> PlacedLayer:
    """A row of the view's layer matrix as the writer takes it."""

    index = row.copper_index
    return PlacedLayer(
        row.name,
        row.role,
        row.side,
        row.polarity == "negative",
        None if isinstance(index, UnsetType) else index,
        row.key,
    )


def layer_items(
    view: FabView,
    layer_key: str,
    designators: Mapping[str, str],
) -> LayerItems:
    """The answer of one layer key of the view, placed, each land's
    component by its designator (``designators``, by component id); each item
    it cannot place is listed by its name and why (``not_placed``).

    Raises ``ValueError`` when the matrix has no such layer."""

    row = layer_row(view, layer_key)
    answer = view.layer(layer_key)
    name = row.name
    not_placed: list[tuple[str, str]] = []

    def placed[V: ViewItem](
        members: Sequence[V], place: Callable[[V], PlacedItem], member: str
    ) -> list[PlacedItem]:
        found: list[PlacedItem] = []
        for index, item in enumerate(members):
            try:
                found.append(place(item))
            except PlacedShapeError as error:
                named = _record(item) or f"{layer_key} {member} {index}"
                not_placed.append((named, str(error)))
        return found

    items = (
        *placed(
            _members(answer.lands),
            lambda item: _land(item, name, layer_key, designators),
            "land",
        ),
        *placed(
            _members(answer.areas), lambda item: _area(item, name, layer_key), "area"
        ),
        *placed(
            _members(answer.strokes),
            lambda item: _stroke(item, name, layer_key),
            "stroke",
        ),
        *placed(
            _members(answer.clears), lambda item: _clear(item, name, layer_key), "clear"
        ),
    )
    film_start = profile_areas(view) if row.film_start == "profile" else None
    return LayerItems(writer_layer(row), items, tuple(not_placed), film_start)


def placed_view_item(view: FabView, layer_key: str, item: ViewItem) -> PlacedItem:
    """One item of a layer key's answer (``FabView.layer``) placed on the
    board, as ``layer_items`` places it. Raises ``PlacedShapeError``
    where the writers cannot place it and ``ValueError`` when the matrix has
    no such layer."""

    name = layer_row(view, layer_key).name
    if isinstance(item, FabLand):
        return _land(item, name, layer_key, {})
    if isinstance(item, FabArea):
        return _area(item, name, layer_key)
    if isinstance(item, FabClear):
        return _clear(item, name, layer_key)
    return _stroke(item, name, layer_key)


def _record(item: ViewItem) -> str:
    source = getattr(item, "source", UNSET)
    return source if isinstance(source, str) else ""


def _land(
    item: FabLand, name: str, key: str, designators: Mapping[str, str]
) -> PlacedLand:
    component = item.component
    return PlacedLand(
        name,
        _given(item.net),
        item.kind,
        _record(item),
        None,
        shape_from_geometry(item.shape, _placement(item.placement)),
        _given(item.role),
        designators.get(component) if isinstance(component, str) else None,
        _given(item.pin),
        key,
        _given(item.copy),
    )


def _area(item: FabArea, name: str, key: str) -> PlacedArea:
    return PlacedArea(
        name,
        _given(item.net),
        item.kind,
        _record(item),
        None,
        shape_from_geometry(item.shape, _placement(item.placement)),
        key,
        _given(item.copy),
        None,
    )


def _clear(item: FabClear, name: str, key: str) -> PlacedArea:
    return PlacedArea(
        name,
        _given(item.net),
        PLANE_CLEAR_KIND,
        _record(item),
        None,
        shape_from_geometry(item.shape, _placement(item.placement)),
        key,
        _given(item.copy),
        item.function,
    )


def _stroke(item: FabStroke, name: str, key: str) -> PlacedStroke:
    segments, width, cap = segments_from_path(item.shape, GeomAffine2D.identity())
    if len(segments) != 1:
        raise PlacedShapeError("A stroke holds one segment")
    segment = segments[0]
    return PlacedStroke(
        name,
        _given(item.net),
        item.kind,
        _record(item),
        None,
        segment.start,
        segment.end,
        segment.center,
        segment.clockwise,
        width,
        cast(StrokeCap, cap),
        key,
        _given(item.copy),
    )


def board_profile(view: FabView) -> PlacedProfile | None:
    """The view's profile as the writer takes it (``placed_profile``): its
    outer ring, its cutouts and its repeats' outlines; None without one."""

    profile = view.profile()
    if profile is None:
        return None
    return placed_profile(
        profile.outer,
        [cutout.ring for cutout in profile.cutouts],
        ((repeat.id, repeat.outline, repeat.placement) for repeat in view.repeats()),
    )


def profile_areas(
    view: FabView,
    kinds: Collection[str] = ("profile_board", "profile_cutout"),
) -> tuple[PlacedArea, ...]:
    """The ``PROFILE`` key's areas of ``kinds``, placed, in the view's order;
    none for a view with no ``PROFILE`` row."""

    rows = [row for row in view.layers() if row.key == PROFILE_KEY]
    if not rows:
        return ()
    areas: list[PlacedArea] = []
    for area in _members(view.layer(PROFILE_KEY).areas):
        if area.kind not in kinds:
            continue
        try:
            areas.append(_area(area, rows[0].name, PROFILE_KEY))
        except PlacedShapeError:
            continue
    return tuple(areas)


__all__ = [
    "LayerItems",
    "board_profile",
    "layer_items",
    "layer_row",
    "profile_areas",
    "writer_layer",
]
