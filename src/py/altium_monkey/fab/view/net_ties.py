"""Altium's ``MergeNetTieNets``: the nets a net tie joins, as one
(``nets().merged`` with ``merge_net_ties``).

With the option on, Altium writes the nets a Net Tie component (component
kind 3, In BOM, or 4, No BOM) joins as one net, island by island and
transitively. Pads of one tie that copper joins (the tie's own copper, or
other copper touching it) share one net; a tie whose pads lie on two copper
islands gives two merged nets, a pad its copper does not reach keeps its net,
and copper of any other component, a Standard (No BOM) link included, merges
nothing. Merged nets that share a member are one net. The merged net is named
by its members' names in order, joined with ``-``. Every feature keeps its
place, and copper with no net stays without one.

Altium's IPC-2581 exporter is native code; the rule follows its exports with
and without the option (ADDevelop 26.10.1.6): two ties sharing a net, a tie
of abutting pads, a tie with two copper islands, a tie joined through a
touching track, a one-pad tie and a Standard link. Which member order Altium
uses beyond those names (ordinal, case-insensitive or culture order) is not
known; members are sorted by code point.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from altium_monkey.altium_common_enums import ComponentKind
from altium_monkey.altium_pcb_component import AltiumPcbComponent
from altium_monkey.fab.geometry.placed import (
    PlacedSegment,
    PlacedShape,
    PlacedShapeError,
    StrokeCap,
    segment_from_arc,
    segments_from_path,
    shape_from_geometry,
)
from altium_monkey.fab.view.plane_film import shape_polygon, stroke_polygon
from altium_monkey.fab.view.resolved_inputs import ResolvedArcInput
from altium_monkey.fab.view.units import pcb_internal_to_nm
from altium_monkey.geom.generated import GeomArc2D, GeomSweptPath2D

if TYPE_CHECKING:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabView, DrawnItem

# Altium's one tolerance for lowering and comparison (100 nm): copper this
# close counts as touching, so abutting pads join.
_TOUCH_NM = 100.0
_TIE_KINDS = (ComponentKind.NET_TIE_BOM, ComponentKind.NET_TIE_NO_BOM)


def drawn_copper(draw: PcbFabView) -> list[DrawnItem]:
    """The drawn copper of every conductor layer the board outputs, its
    planes' copper included, in the draw's order."""

    items: list[DrawnItem] = []
    for occurrence in draw._output_layers():
        layer_ref = occurrence.layer.layer_ref
        if occurrence.material_role != "conductor" or layer_ref is None:
            continue
        copper = draw._copper_layer(
            layer_ref,
            source_stackup_ref=(occurrence.source_stackup_ref or None),
            board_region_stack_ref=occurrence.board_region_stack_ref,
        )
        items.extend(copper.items)
    return items


def merged_net_names(items: Iterable[DrawnItem]) -> dict[str, str]:
    """Each net a tie joins, by name, to the name of the net it merges into."""

    copper = list(items)
    if not any(_is_tie(item.component) for item in copper):
        return {}
    geometries = [_geometry(item) for item in copper]
    layer_keys = [item.layer_ref.token for item in copper]
    islands = _copper_islands(copper, geometries, layer_keys)
    return _merged(_tie_island_nets(copper, islands))


def _is_tie(component: object) -> bool:
    return (
        isinstance(component, AltiumPcbComponent)
        and component.component_kind in _TIE_KINDS
    )


def _net_name(net: object) -> str | None:
    name = getattr(net, "name", None)
    return name if isinstance(name, str) and name.strip() else None


def _geometry(item: DrawnItem) -> BaseGeometry | None:
    """A copper item's placed area, or None when the closed set cannot state it."""

    try:
        pieces = _placed(item)
    except (PlacedShapeError, ValueError, ArithmeticError):
        return None
    parts = [
        stroke_polygon((piece[0],), piece[1], piece[2])
        if isinstance(piece, tuple)
        else shape_polygon(piece)
        for piece in pieces
    ]
    return unary_union(parts) if parts else None


def _placed(
    item: DrawnItem,
) -> list[tuple[PlacedSegment, float, StrokeCap] | PlacedShape]:
    """A copper item placed on the board: each segment of its path, or its
    arc, with the stroke's width and cap; else its shape."""

    geometry, transform = item.geometry, item.source_to_board
    if isinstance(geometry, GeomSweptPath2D):
        segments, width, cap = segments_from_path(geometry, transform)
        return [(segment, width, cap) for segment in segments]
    if isinstance(geometry, GeomArc2D):
        if not isinstance(item.recipe, ResolvedArcInput):
            raise PlacedShapeError("A graphical arc has no resolved width")
        width = float(pcb_internal_to_nm(item.recipe.width_source_units.selected_value))
        return [(segment_from_arc(geometry, transform), width, "round")]
    return [shape_from_geometry(geometry, transform)]


class _Islands:
    """Union-find over copper items."""

    def __init__(self, count: int) -> None:
        self._parent = list(range(count))

    def find(self, node: int) -> int:
        parent = self._parent
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def join(self, left: int, right: int) -> None:
        a, b = self.find(left), self.find(right)
        if a != b:
            self._parent[max(a, b)] = min(a, b)


def _copper_islands(
    items: Sequence[DrawnItem],
    geometries: Sequence[BaseGeometry | None],
    layer_keys: Sequence[str],
) -> _Islands:
    """Items on one layer that touch, and one pad or via's lands on every
    layer, are one island."""

    islands = _Islands(len(items))
    by_layer: dict[str, tuple[list[int], list[BaseGeometry]]] = {}
    for index, key in enumerate(layer_keys):
        geometry = geometries[index]
        if geometry is not None:
            members, shapes = by_layer.setdefault(key, ([], []))
            members.append(index)
            shapes.append(geometry)
    for members, shapes in by_layer.values():
        tree = STRtree(shapes)
        for local, shape in enumerate(shapes):
            for other in tree.query(shape, predicate="dwithin", distance=_TOUCH_NM):
                islands.join(members[local], members[int(other)])
    barrels: dict[tuple[str, int], int] = {}
    for index, item in enumerate(items):
        if item.kind in ("pad_land", "via_land"):
            occurrence = item.id.rpartition("/")[0]
            key = (occurrence, id(item.source_object))
            islands.join(barrels.setdefault(key, index), index)
    return islands


def _tie_island_nets(items: Sequence[DrawnItem], islands: _Islands) -> list[list[str]]:
    """The nets of each island's tie pads, sorted."""

    members: dict[int, set[str]] = {}
    for index, item in enumerate(items):
        name = _net_name(item.net)
        if item.kind == "pad_land" and _is_tie(item.component) and name is not None:
            members.setdefault(islands.find(index), set()).add(name)
    return [sorted(group) for group in members.values()]


def _merged(groups: Sequence[Sequence[str]]) -> dict[str, str]:
    """Groups that share a net, as one merged net named by its members."""

    names = sorted({name for group in groups for name in group})
    index_of = {name: index for index, name in enumerate(names)}
    nets = _Islands(len(names))
    for group in groups:
        for name in group[1:]:
            nets.join(index_of[group[0]], index_of[name])
    merged: dict[int, list[str]] = {}
    for name in names:
        merged.setdefault(nets.find(index_of[name]), []).append(name)
    return {
        name: "-".join(group)
        for group in merged.values()
        if len(group) > 1
        for name in group
    }


__all__ = ["drawn_copper", "merged_net_names"]
