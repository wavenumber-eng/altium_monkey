"""Deterministic manufacturing output-layer walk."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Literal

from altium_monkey.altium_pcb_layer_ref import PcbLayerFamily, PcbLayerRef
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.altium_resolved_layer_stack import (
    ResolvedLayer,
    ResolvedLayerStack,
    ResolvedSubstack,
)

from altium_monkey.fab.view.units import pcb_mils_to_nm

ManufacturingLayerRole = Literal[
    "conductor", "solder_mask", "paste", "silkscreen", "mechanical"
]
ManufacturingLayerSide = Literal["top", "internal", "bottom", "both", "none"]

_AUTOMATIC_FAMILY_ROLES: dict[str, ManufacturingLayerRole] = {
    "copper": "conductor",
    "solder_mask": "solder_mask",
    "paste": "paste",
    "overlay": "silkscreen",
}
_REQUESTED_FAMILY_ROLES: dict[str, ManufacturingLayerRole] = {
    "mechanical": "mechanical",
}
# The warning for primitives on a mechanical layer the stack does not list.
UNREGISTERED_MECHANICAL = "mechanical_layer_unregistered"
# Altium's fixed surface layers of each face, outermost first on top and
# innermost first on the bottom, with their families.
_TOP_SURFACES = (
    (PcbLayer.TOP_PASTE, "paste"),
    (PcbLayer.TOP_OVERLAY, "overlay"),
    (PcbLayer.TOP_SOLDER, "solder_mask"),
)
_BOTTOM_SURFACES = (
    (PcbLayer.BOTTOM_SOLDER, "solder_mask"),
    (PcbLayer.BOTTOM_OVERLAY, "overlay"),
    (PcbLayer.BOTTOM_PASTE, "paste"),
)
# Every fixed surface layer.
FIXED_SURFACE_LAYERS = tuple(layer for layer, _ in (*_TOP_SURFACES, *_BOTTOM_SURFACES))


@dataclass(eq=False)
class ManufacturingLayerWalkError(ValueError):
    """Stable failure while selecting an exact manufacturing layer context."""

    code: str
    detail: str


@dataclass(frozen=True)
class ManufacturingLayerOccurrence:
    """One output-layer occurrence backed by the resolved stack authority."""

    id: str
    layer: ResolvedLayer
    source_stackup_ref: str
    board_region_stack_ref: str | None
    material_role: ManufacturingLayerRole
    side: ManufacturingLayerSide
    z_min_nm: int
    z_max_nm: int
    film_baseline: Literal["empty", "full", "profile"]


def walk_manufacturing_output_layers(
    layer_stack: ResolvedLayerStack,
    *,
    source_stackup_ref: str | None = None,
    board_region_stack_ref: str | None = None,
    requested_layer_refs: tuple[PcbLayerRef, ...] = (),
    surface_names: Mapping[int, str] | None = None,
) -> tuple[ManufacturingLayerOccurrence, ...]:
    """Walk exact output layers for a board, substack, or board-region context.

    On a board of one stack (or none), walked whole, Altium's fixed surface
    layers (Top and Bottom Paste, Overlay and Solder) that the stack does not
    list stand in on its faces, named by ``surface_names`` (legacy layer id
    to the board's name): a stack saved without its mask or overlay rows
    still has them, and Altium's Gerber writes them
    (Rust
    ``unlisted_surfaces``). With several substacks each lists its own
    surfaces; a fixed surface layer that none of them lists stands in on the
    first substack's walk, as Altium writes its film and its IPC-2581
    declares it. A copper layer that one stack leaves out is walked at its
    place in the physical stack (``left_out_copper_layers``).
    """

    if source_stackup_ref is not None and board_region_stack_ref is not None:
        raise ValueError("select either source_stackup_ref or board_region_stack_ref")
    contexts = _selected_contexts(
        layer_stack,
        source_stackup_ref=source_stackup_ref,
        board_region_stack_ref=board_region_stack_ref,
    )
    requested = frozenset(requested_layer_refs)
    whole = source_stackup_ref is None and board_region_stack_ref is None
    occurrences: list[ManufacturingLayerOccurrence] = []
    for ordinal, context in enumerate(contexts):
        surfaces: tuple[tuple[ResolvedLayer, ...], tuple[ResolvedLayer, ...]] = ((), ())
        left_out: tuple[ResolvedLayer, ...] = ()
        if whole and len(contexts) == 1:
            surfaces = _unlisted_surfaces(layer_stack, context.layers, surface_names)
            left_out = left_out_copper_layers(layer_stack, context.layers)
        elif whole and ordinal == 0:
            listed = tuple(layer for each in contexts for layer in each.layers)
            surfaces = _unlisted_surfaces(layer_stack, listed, surface_names)
        occurrences.extend(
            _walk_context(
                layer_stack,
                context,
                board_region_stack_ref=board_region_stack_ref,
                requested=requested,
                surfaces=surfaces,
                left_out=left_out,
            )
        )
    return tuple(occurrences)


def left_out_copper_layers(
    layer_stack: ResolvedLayerStack,
    listed_layers: Iterable[ResolvedLayer],
) -> tuple[ResolvedLayer, ...]:
    """The physical copper layers of the board's stack that ``listed_layers``
    (a board's one stack) leave out (``{substack}CONTEXT=1``), in stack
    order. Altium still writes their films with the primitives placed on
    them, and no pad or via has a land there (Rust ``left_out_copper``)."""

    listed = {layer.layer_ref for layer in listed_layers if layer.layer_ref is not None}
    return tuple(
        sorted(
            (
                layer
                for layer in layer_stack.layers
                if layer.family == "copper"
                and layer.physical_row
                and layer.layer_ref is not None
                and layer.layer_ref not in listed
            ),
            key=_layer_order,
        )
    )


def _unlisted_surfaces(
    layer_stack: ResolvedLayerStack,
    listed_layers: Iterable[ResolvedLayer],
    surface_names: Mapping[int, str] | None,
) -> tuple[tuple[ResolvedLayer, ...], tuple[ResolvedLayer, ...]]:
    """The fixed surface layers ``listed_layers`` do not list that the board
    holds or saves, the top face's (walked before its layers) and the bottom
    face's (after them)."""

    return unlisted_surface_layers(
        layer_stack, listed_layers, surface_names, saved_only=True
    )


def unlisted_surface_layers(
    layer_stack: ResolvedLayerStack,
    listed_layers: Iterable[ResolvedLayer],
    surface_names: Mapping[int, str] | None = None,
    *,
    saved_only: bool = False,
) -> tuple[tuple[ResolvedLayer, ...], tuple[ResolvedLayer, ...]]:
    """Altium's fixed surface layers that ``listed_layers`` (a board's one
    stack) do not hold, the top face's and the bottom face's, each on its
    face: a layer the stack holds outside them keeps its row, any other is
    made from its identity and named by ``surface_names``. With
    ``saved_only`` a layer the stack does not hold stands in only when
    ``surface_names`` names it: the board saves it among its layers (its
    LAYER<n>NAME), as the Rust layer context holds the layers a board saves
    (Rust ``unlisted_surfaces``)."""

    listed = {
        layer.layer_ref.legacy_layer_id
        for layer in listed_layers
        if layer.layer_ref is not None
    }
    held = {
        layer.layer_ref.legacy_layer_id: layer
        for layer in layer_stack.layers
        if layer.layer_ref is not None
    }

    def stand_ins(
        surfaces: tuple[tuple[PcbLayer, str], ...], side: str
    ) -> tuple[ResolvedLayer, ...]:
        found = []
        for legacy, family in surfaces:
            if legacy.value in listed:
                continue
            layer = held.get(legacy.value)
            if layer is None or layer.family != family:
                name = (surface_names or {}).get(legacy.value)
                if saved_only and name is None:
                    continue
                layer = ResolvedLayer(
                    layer_key=f"L{legacy.value}",
                    display_name=name or legacy.to_display_name(),
                    legacy_id=legacy.value,
                    layer_ref=PcbLayerRef.from_legacy(legacy),
                    family=family,
                )
            found.append(replace(layer, side=side))
        return tuple(found)

    return stand_ins(_TOP_SURFACES, "top"), stand_ins(_BOTTOM_SURFACES, "bottom")


def _selected_contexts(
    layer_stack: ResolvedLayerStack,
    *,
    source_stackup_ref: str | None,
    board_region_stack_ref: str | None,
) -> tuple[ResolvedSubstack, ...]:
    if board_region_stack_ref is not None:
        matches = tuple(
            substack
            for substack in layer_stack.substacks
            if substack.source_stackup_ref == board_region_stack_ref
        )
        return _require_single_context(
            matches, "board_region_stack_ref", board_region_stack_ref
        )
    if source_stackup_ref is not None:
        matches = tuple(
            substack
            for substack in layer_stack.substacks
            if substack.source_stackup_ref == source_stackup_ref
        )
        return _require_single_context(
            matches, "source_stackup_ref", source_stackup_ref
        )
    if layer_stack.substacks:
        return tuple(sorted(layer_stack.substacks, key=_substack_order))
    return (
        ResolvedSubstack(
            source_stackup_ref="",
            name="Whole board",
            layers=tuple(
                sorted(
                    (
                        layer
                        for layer in layer_stack.layers
                        if layer.physical_row
                        or layer.family in {"solder_mask", "paste", "overlay"}
                    ),
                    key=_layer_order,
                )
            ),
        ),
    )


def _require_single_context(
    matches: tuple[ResolvedSubstack, ...],
    field_name: str,
    value: str,
) -> tuple[ResolvedSubstack, ...]:
    if len(matches) == 1:
        return matches
    code = "unresolved_layer_context" if not matches else "corrupt_identity"
    raise ManufacturingLayerWalkError(
        code,
        f"{field_name} {value!r} resolved to {len(matches)} substacks",
    )


def _substack_order(substack: ResolvedSubstack) -> tuple[int, str]:
    return (
        0 if substack.used_by_primitives is True else 1,
        substack.source_stackup_ref,
    )


def physical_copper_stack(layer_stack: ResolvedLayerStack) -> tuple[PcbLayerRef, ...]:
    """The board's copper layers top to bottom: the copper rows of its
    physical stack, each once, the branches of a rigid-flex board included
    (empty for a stack with no copper row). A copper layer's place in it,
    from 1, is its X2 ``.FileFunction`` ``Copper,L<n>``."""

    refs: list[PcbLayerRef] = []
    for layer in sorted(layer_stack.layers, key=_layer_order):
        ref = layer.layer_ref
        if (
            layer.family == "copper"
            and layer.physical_row
            and ref is not None
            and ref not in refs
        ):
            refs.append(ref)
    return tuple(refs)


def _layer_order(layer: ResolvedLayer) -> tuple[int, str]:
    return (
        layer.stack_index if layer.stack_index is not None else 2**31 - 1,
        layer.layer_key,
    )


def _walk_context(
    layer_stack: ResolvedLayerStack,
    context: ResolvedSubstack,
    *,
    board_region_stack_ref: str | None,
    requested: frozenset[PcbLayerRef],
    surfaces: tuple[tuple[ResolvedLayer, ...], tuple[ResolvedLayer, ...]] = ((), ()),
    left_out: tuple[ResolvedLayer, ...] = (),
) -> list[ManufacturingLayerOccurrence]:
    top, bottom = surfaces
    ordered = [*top, *sorted((*context.layers, *left_out), key=_layer_order), *bottom]
    included_keys = {layer.layer_key for layer in ordered}
    ordered.extend(_requested_products(layer_stack, included_keys, requested))
    z_by_layer = _layer_z_envelopes(ordered)
    names = _layer_names(layer_stack)
    result: list[ManufacturingLayerOccurrence] = []
    for layer in ordered:
        name = names.get(layer.layer_ref) if layer.layer_ref is not None else None
        if name is not None and name != layer.display_name:
            layer = replace(layer, display_name=name)
        occurrence = _walked_occurrence(
            layer,
            context=context,
            board_region_stack_ref=board_region_stack_ref,
            requested=requested,
            z_by_layer=z_by_layer,
        )
        if occurrence is not None:
            result.append(occurrence)
    return result


def _layer_names(layer_stack: ResolvedLayerStack) -> dict[PcbLayerRef, str]:
    """Each layer identity's name: its first row's. Several substacks' rows
    can save one layer id under their own names (a rigid-flex board's Top
    Solder, once per substack); Altium's IPC-2581 names the layer by the
    first, as the layer context does, and every substack's occurrence of it
    is that one layer."""

    names: dict[PcbLayerRef, str] = {}
    for layer in layer_stack.layers:
        if layer.layer_ref is not None:
            names.setdefault(layer.layer_ref, layer.display_name)
    return names


def _requested_products(
    layer_stack: ResolvedLayerStack,
    included_keys: set[str],
    requested: frozenset[PcbLayerRef],
) -> list[ResolvedLayer]:
    """The requested layers outside the context, in number order; a requested
    mechanical layer the stack does not list is included as unregistered."""

    products = [
        layer
        for layer in layer_stack.layers
        if layer.layer_key not in included_keys
        and layer.layer_ref in requested
        and _requested_role(layer) is not None
    ]
    listed = {layer.layer_ref for layer in products}
    products.extend(
        unregistered_mechanical_layer(ref)
        for ref in requested
        if ref.family is PcbLayerFamily.MECHANICAL and ref not in listed
    )
    return sorted(products, key=_requested_product_order)


def _walked_occurrence(
    layer: ResolvedLayer,
    *,
    context: ResolvedSubstack,
    board_region_stack_ref: str | None,
    requested: frozenset[PcbLayerRef],
    z_by_layer: dict[str, tuple[int, int]],
) -> ManufacturingLayerOccurrence | None:
    role = _material_role(layer, requested)
    if role is None:
        return None
    if layer.layer_ref is None:
        raise ManufacturingLayerWalkError(
            "unresolved_layer",
            f"resolved layer {layer.layer_key!r} has no exact PcbLayerRef",
        )
    z_min_nm, z_max_nm = z_by_layer[layer.layer_key]
    context_ref = context.source_stackup_ref or "whole_board"
    return ManufacturingLayerOccurrence(
        id=f"layer.{context_ref}.{layer.layer_key}",
        layer=layer,
        source_stackup_ref=context.source_stackup_ref,
        board_region_stack_ref=board_region_stack_ref,
        material_role=role,
        side=_layer_side(layer, role),
        z_min_nm=z_min_nm,
        z_max_nm=z_max_nm,
        film_baseline=(
            "profile"
            if layer.layer_ref.family == PcbLayerFamily.INTERNAL_PLANE
            else "empty"
        ),
    )


def _material_role(
    layer: ResolvedLayer,
    requested: frozenset[PcbLayerRef],
) -> ManufacturingLayerRole | None:
    if layer.layer_ref is not None and layer.layer_ref.family in {
        PcbLayerFamily.SIGNAL,
        PcbLayerFamily.INTERNAL_PLANE,
    }:
        return "conductor"
    if layer.layer_ref is None and layer.display_name.casefold().startswith(
        "dielectric"
    ):
        return None
    role = _AUTOMATIC_FAMILY_ROLES.get(layer.family)
    if role is not None:
        return role
    if layer.layer_ref not in requested:
        return None
    return _requested_role(layer)


def _requested_role(layer: ResolvedLayer) -> ManufacturingLayerRole | None:
    """A requested product's role. Older boards' mechanical rows carry no
    family name; their mechanical identity names them (Altium writes their
    GM files)."""

    role = _REQUESTED_FAMILY_ROLES.get(layer.family)
    if role is None and layer.family == "" and layer.layer_ref is not None:
        if layer.layer_ref.family is PcbLayerFamily.MECHANICAL:
            return "mechanical"
    return role


def unregistered_mechanical_layer(ref: PcbLayerRef) -> ResolvedLayer:
    """A mechanical layer the board's layer stack does not list, such as one
    the board does not enable or one only an embedded board enables.
    Primitives saved on it are drawn on it."""

    return ResolvedLayer(
        layer_key=f"L{ref.legacy_layer_id}"
        if ref.legacy_layer_id is not None
        else ref.token,
        display_name=f"Mechanical {ref.number}",
        legacy_id=ref.legacy_layer_id,
        layer_ref=ref,
        family="mechanical",
    )


def _requested_product_order(layer: ResolvedLayer) -> tuple[int, str, str]:
    if layer.layer_ref is None:
        raise ManufacturingLayerWalkError(
            "unresolved_layer",
            f"requested layer {layer.layer_key!r} has no exact PcbLayerRef",
        )
    return (layer.layer_ref.number or 0, layer.layer_ref.token, layer.layer_key)


def _layer_side(
    layer: ResolvedLayer,
    role: ManufacturingLayerRole,
) -> ManufacturingLayerSide:
    if layer.side == "top":
        return "top"
    if layer.side == "internal":
        return "internal"
    if layer.side == "bottom":
        return "bottom"
    if layer.side == "both":
        return "both"
    if layer.side == "none":
        return "none"
    if role == "conductor":
        return "internal"
    return "none"


def _layer_z_envelopes(
    layers: list[ResolvedLayer],
) -> dict[str, tuple[int, int]]:
    total_mils = sum(max(layer.thickness_mils, 0.0) for layer in layers)
    cursor_mils = total_mils / 2.0
    envelopes: dict[str, tuple[int, int]] = {}
    for layer in layers:
        top_mils = cursor_mils
        cursor_mils -= max(layer.thickness_mils, 0.0)
        top_nm = pcb_mils_to_nm(top_mils)
        bottom_nm = pcb_mils_to_nm(cursor_mils)
        envelopes[layer.layer_key] = (min(top_nm, bottom_nm), max(top_nm, bottom_nm))
    return envelopes


__all__ = (
    "FIXED_SURFACE_LAYERS",
    "UNREGISTERED_MECHANICAL",
    "ManufacturingLayerOccurrence",
    "ManufacturingLayerWalkError",
    "physical_copper_stack",
    "unlisted_surface_layers",
    "unregistered_mechanical_layer",
    "walk_manufacturing_output_layers",
)
