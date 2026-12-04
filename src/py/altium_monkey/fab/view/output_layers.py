"""Deterministic manufacturing output-layer walk."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Literal

from altium_monkey.altium_pcb_layer_context import (
    PcbContextLayer,
    PcbContextSubstack,
    PcbLayerContext,
    PcbLayerFace,
    PcbLayerKind,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerFamily, PcbLayerRef
from altium_monkey.altium_record_types import PcbLayer

ManufacturingLayerRole = Literal[
    "conductor", "solder_mask", "paste", "silkscreen", "mechanical"
]
ManufacturingLayerSide = Literal["top", "internal", "bottom", "both", "none"]

_AUTOMATIC_KIND_ROLES: dict[PcbLayerKind, ManufacturingLayerRole] = {
    PcbLayerKind.COPPER: "conductor",
    PcbLayerKind.PLANE: "conductor",
    PcbLayerKind.SOLDER_MASK: "solder_mask",
    PcbLayerKind.SOLDER_PASTE: "paste",
    PcbLayerKind.OVERLAY: "silkscreen",
}
_SURFACE_KINDS = frozenset(
    {
        PcbLayerKind.SOLDER_MASK,
        PcbLayerKind.SOLDER_PASTE,
        PcbLayerKind.OVERLAY,
    }
)
# The warning for primitives on a mechanical layer the stack does not list.
UNREGISTERED_MECHANICAL = "mechanical_layer_unregistered"
# Altium's fixed surface layers of each face, outermost first on top and
# innermost first on the bottom, with their kinds.
_TOP_SURFACES = (
    (PcbLayer.TOP_PASTE, PcbLayerKind.SOLDER_PASTE),
    (PcbLayer.TOP_OVERLAY, PcbLayerKind.OVERLAY),
    (PcbLayer.TOP_SOLDER, PcbLayerKind.SOLDER_MASK),
)
_BOTTOM_SURFACES = (
    (PcbLayer.BOTTOM_SOLDER, PcbLayerKind.SOLDER_MASK),
    (PcbLayer.BOTTOM_OVERLAY, PcbLayerKind.OVERLAY),
    (PcbLayer.BOTTOM_PASTE, PcbLayerKind.SOLDER_PASTE),
)
# Every fixed surface layer.
FIXED_SURFACE_LAYERS = tuple(layer for layer, _ in (*_TOP_SURFACES, *_BOTTOM_SURFACES))
_UNORDERED = 2**31 - 1


@dataclass(eq=False)
class ManufacturingLayerWalkError(ValueError):
    """Stable failure while selecting an exact manufacturing layer context."""

    code: str
    detail: str


@dataclass(frozen=True)
class ManufacturingLayerOccurrence:
    """One output-layer occurrence backed by the document's layer context."""

    id: str
    layer: PcbContextLayer
    source_stackup_ref: str
    board_region_stack_ref: str | None
    material_role: ManufacturingLayerRole
    side: ManufacturingLayerSide
    z_min_nm: int
    z_max_nm: int
    film_baseline: Literal["empty", "full", "profile"]


def active_substacks(context: PcbLayerContext) -> tuple[PcbContextSubstack, ...]:
    """The saved substacks used by at least one board region, or all saved
    substacks when no region names one; empty on a legacy board with no
    saved substacks."""

    saved = tuple(stack for stack in context.substacks if stack.source_ref)
    if not saved:
        return ()
    used = {
        region.substack
        for region in context.board_regions
        if region.substack is not None
    }
    kept = tuple(stack for stack in saved if stack.id in used)
    return kept or saved


def substack_layers(
    context: PcbLayerContext, substack: PcbContextSubstack
) -> tuple[PcbContextLayer, ...]:
    """The layers of one substack in stack order."""

    return tuple(context.layer(layer_id) for layer_id in substack.layers)


def layer_key(layer: PcbContextLayer) -> str:
    """A layer's stable key in output occurrences and bindings."""

    if layer.key:
        return layer.key
    legacy = layer.ref.legacy_layer_id
    return f"L{legacy}" if legacy is not None else layer.token


def walk_manufacturing_output_layers(
    context: PcbLayerContext,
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
        context,
        source_stackup_ref=source_stackup_ref,
        board_region_stack_ref=board_region_stack_ref,
    )
    requested = frozenset(requested_layer_refs)
    whole = source_stackup_ref is None and board_region_stack_ref is None
    occurrences: list[ManufacturingLayerOccurrence] = []
    for ordinal, (stack_ref, layers) in enumerate(contexts):
        surfaces, left_out = _context_extras(
            context,
            contexts,
            ordinal=ordinal,
            layers=layers,
            whole=whole,
            surface_names=surface_names,
        )
        occurrences.extend(
            _walk_context(
                context,
                stack_ref,
                layers,
                board_region_stack_ref=board_region_stack_ref,
                requested=requested,
                surfaces=surfaces,
                left_out=left_out,
            )
        )
    return tuple(occurrences)


def _context_extras(
    context: PcbLayerContext,
    contexts: tuple[tuple[str, tuple[PcbContextLayer, ...]], ...],
    *,
    ordinal: int,
    layers: tuple[PcbContextLayer, ...],
    whole: bool,
    surface_names: Mapping[int, str] | None,
) -> tuple[
    tuple[tuple[PcbContextLayer, ...], tuple[PcbContextLayer, ...]],
    tuple[PcbContextLayer, ...],
]:
    if not whole:
        return ((), ()), ()
    if len(contexts) == 1:
        return (
            _unlisted_surfaces(context, layers, surface_names),
            left_out_copper_layers(context, layers),
        )
    if ordinal == 0:
        listed = tuple(layer for _, items in contexts for layer in items)
        return _unlisted_surfaces(context, listed, surface_names), ()
    return ((), ()), ()


def left_out_copper_layers(
    context: PcbLayerContext,
    listed_layers: Iterable[PcbContextLayer],
) -> tuple[PcbContextLayer, ...]:
    """The physical copper layers of the board's stack that ``listed_layers``
    (a board's one stack) leave out (``{substack}CONTEXT=1``), in stack
    order. Altium still writes their films with the primitives placed on
    them, and no pad or via has a land there (Rust ``left_out_copper``)."""

    listed = {layer.ref for layer in listed_layers}
    return tuple(
        sorted(
            (
                layer
                for layer in context.layers
                if layer.kind.is_copper and layer.physical and layer.ref not in listed
            ),
            key=_layer_order,
        )
    )


def _unlisted_surfaces(
    context: PcbLayerContext,
    listed_layers: Iterable[PcbContextLayer],
    surface_names: Mapping[int, str] | None,
) -> tuple[tuple[PcbContextLayer, ...], tuple[PcbContextLayer, ...]]:
    """The fixed surface layers ``listed_layers`` do not list that the board
    holds or saves, the top face's (walked before its layers) and the bottom
    face's (after them)."""

    return unlisted_surface_layers(
        context, listed_layers, surface_names, saved_only=True
    )


def unlisted_surface_layers(
    context: PcbLayerContext,
    listed_layers: Iterable[PcbContextLayer],
    surface_names: Mapping[int, str] | None = None,
    *,
    saved_only: bool = False,
) -> tuple[tuple[PcbContextLayer, ...], tuple[PcbContextLayer, ...]]:
    """Altium's fixed surface layers that ``listed_layers`` (a board's one
    stack) do not hold, the top face's and the bottom face's, each on its
    face: a layer the stack holds outside them keeps its row, any other is
    made from its identity and named by ``surface_names``. With
    ``saved_only`` a layer the stack does not hold stands in only when
    ``surface_names`` names it: the board saves it among its layers (its
    LAYER<n>NAME), as the Rust layer context holds the layers a board saves
    (Rust ``unlisted_surfaces``)."""

    listed = {
        layer.ref.legacy_layer_id
        for layer in listed_layers
        if layer.ref.legacy_layer_id is not None
    }
    held = {
        layer.ref.legacy_layer_id: layer
        for layer in context.layers
        if layer.key and layer.ref.legacy_layer_id is not None
    }

    def stand_ins(
        surfaces: tuple[tuple[PcbLayer, PcbLayerKind], ...], side: PcbLayerFace
    ) -> tuple[PcbContextLayer, ...]:
        found: list[PcbContextLayer] = []
        for legacy, kind in surfaces:
            if legacy.value in listed:
                continue
            layer = held.get(legacy.value)
            if layer is None or layer.kind is not kind:
                name = (surface_names or {}).get(legacy.value)
                if saved_only and name is None:
                    continue
                ref = PcbLayerRef.from_legacy(legacy)
                layer = PcbContextLayer(
                    id=-1,
                    ref=ref,
                    kind=kind,
                    name=name or legacy.to_display_name(),
                    key=f"L{legacy.value}",
                    token=ref.token,
                    order=_UNORDERED,
                    side=side,
                    physical=False,
                )
            found.append(replace(layer, side=side))
        return tuple(found)

    return (
        stand_ins(_TOP_SURFACES, PcbLayerFace.TOP),
        stand_ins(_BOTTOM_SURFACES, PcbLayerFace.BOTTOM),
    )


def _selected_contexts(
    context: PcbLayerContext,
    *,
    source_stackup_ref: str | None,
    board_region_stack_ref: str | None,
) -> tuple[tuple[str, tuple[PcbContextLayer, ...]], ...]:
    substacks = active_substacks(context)
    if board_region_stack_ref is not None:
        return (
            _named_context(
                context, substacks, "board_region_stack_ref", board_region_stack_ref
            ),
        )
    if source_stackup_ref is not None:
        return (
            _named_context(
                context, substacks, "source_stackup_ref", source_stackup_ref
            ),
        )
    if substacks:
        ordered = sorted(
            substacks,
            key=lambda stack: (
                0 if stack.id == context.primary else 1,
                stack.source_ref,
            ),
        )
        return tuple(
            (stack.source_ref, substack_layers(context, stack)) for stack in ordered
        )
    return (_whole_board_context(context),)


def _named_context(
    context: PcbLayerContext,
    substacks: tuple[PcbContextSubstack, ...],
    field_name: str,
    value: str,
) -> tuple[str, tuple[PcbContextLayer, ...]]:
    matches = tuple(stack for stack in substacks if stack.source_ref == value)
    chosen = _require_single_context(matches, field_name, value)
    return (chosen.source_ref, substack_layers(context, chosen))


def _whole_board_context(
    context: PcbLayerContext,
) -> tuple[str, tuple[PcbContextLayer, ...]]:
    layers = sorted(
        (
            layer
            for layer in context.layers
            if layer.key and (layer.physical or layer.kind in _SURFACE_KINDS)
        ),
        key=_layer_order,
    )
    return ("", tuple(layers))


def _require_single_context(
    matches: tuple[PcbContextSubstack, ...],
    field_name: str,
    value: str,
) -> PcbContextSubstack:
    if len(matches) == 1:
        return matches[0]
    code = "unresolved_layer_context" if not matches else "corrupt_identity"
    raise ManufacturingLayerWalkError(
        code,
        f"{field_name} {value!r} resolved to {len(matches)} substacks",
    )


def physical_copper_stack(context: PcbLayerContext) -> tuple[PcbLayerRef, ...]:
    """The board's copper layers top to bottom: the copper rows of its
    physical stack, each once, the branches of a rigid-flex board included
    (empty for a stack with no copper row). A copper layer's place in it,
    from 1, is its X2 ``.FileFunction`` ``Copper,L<n>``."""

    refs: list[PcbLayerRef] = []
    for layer in sorted(context.layers, key=_layer_order):
        if layer.kind.is_copper and layer.physical and layer.ref not in refs:
            refs.append(layer.ref)
    return tuple(refs)


def _layer_order(layer: PcbContextLayer) -> tuple[int, str]:
    return (layer.order, layer_key(layer))


def _walk_context(
    context: PcbLayerContext,
    source_stackup_ref: str,
    context_layers: tuple[PcbContextLayer, ...],
    *,
    board_region_stack_ref: str | None,
    requested: frozenset[PcbLayerRef],
    surfaces: tuple[tuple[PcbContextLayer, ...], tuple[PcbContextLayer, ...]] = (
        (),
        (),
    ),
    left_out: tuple[PcbContextLayer, ...] = (),
) -> list[ManufacturingLayerOccurrence]:
    top, bottom = surfaces
    ordered = [*top, *sorted((*context_layers, *left_out), key=_layer_order), *bottom]
    included_keys = {layer_key(layer) for layer in ordered}
    ordered.extend(_requested_products(context, included_keys, requested))
    z_by_layer = _layer_z_envelopes(context, ordered)
    names = _layer_names(context)
    result: list[ManufacturingLayerOccurrence] = []
    for layer in ordered:
        name = names.get(layer.ref)
        if name is not None and name != layer.name:
            layer = replace(layer, name=name)
        occurrence = _walked_occurrence(
            layer,
            source_stackup_ref=source_stackup_ref,
            board_region_stack_ref=board_region_stack_ref,
            requested=requested,
            z_by_layer=z_by_layer,
        )
        if occurrence is not None:
            result.append(occurrence)
    return result


def _layer_names(context: PcbLayerContext) -> dict[PcbLayerRef, str]:
    """Each layer identity's name from the document context."""

    return {layer.ref: layer.name for layer in context.layers if layer.key}


def _requested_products(
    context: PcbLayerContext,
    included_keys: set[str],
    requested: frozenset[PcbLayerRef],
) -> list[PcbContextLayer]:
    """The requested layers outside the context, in number order; a requested
    mechanical layer the stack does not list is included as unregistered."""

    products = [
        layer
        for layer in context.layers
        if layer.key
        and layer_key(layer) not in included_keys
        and layer.ref in requested
        and layer.kind in {PcbLayerKind.MECHANICAL, PcbLayerKind.COVERLAY}
    ]
    listed = {layer.ref for layer in products}
    products.extend(
        unregistered_mechanical_layer(ref)
        for ref in requested
        if ref.family is PcbLayerFamily.MECHANICAL and ref not in listed
    )
    return sorted(products, key=_requested_product_order)


def _walked_occurrence(
    layer: PcbContextLayer,
    *,
    source_stackup_ref: str,
    board_region_stack_ref: str | None,
    requested: frozenset[PcbLayerRef],
    z_by_layer: dict[str, tuple[int, int]],
) -> ManufacturingLayerOccurrence | None:
    role = _material_role(layer, requested)
    if role is None:
        return None
    key = layer_key(layer)
    z_min_nm, z_max_nm = z_by_layer[key]
    context_ref = source_stackup_ref or "whole_board"
    return ManufacturingLayerOccurrence(
        id=f"layer.{context_ref}.{key}",
        layer=layer,
        source_stackup_ref=source_stackup_ref,
        board_region_stack_ref=board_region_stack_ref,
        material_role=role,
        side=_manufacturing_side(layer.side, role),
        z_min_nm=z_min_nm,
        z_max_nm=z_max_nm,
        film_baseline=(
            "profile" if layer.ref.family == PcbLayerFamily.INTERNAL_PLANE else "empty"
        ),
    )


def _material_role(
    layer: PcbContextLayer,
    requested: frozenset[PcbLayerRef],
) -> ManufacturingLayerRole | None:
    role = _AUTOMATIC_KIND_ROLES.get(layer.kind)
    if role is not None:
        return role
    if (
        layer.kind in {PcbLayerKind.MECHANICAL, PcbLayerKind.COVERLAY}
        and layer.ref in requested
    ):
        return "mechanical"
    return None


def unregistered_mechanical_layer(ref: PcbLayerRef) -> PcbContextLayer:
    """A mechanical layer the board's layer stack does not list, such as one
    the board does not enable or one only an embedded board enables.
    Primitives saved on it are drawn on it."""

    return PcbContextLayer(
        id=-1,
        ref=ref,
        kind=PcbLayerKind.MECHANICAL,
        name=f"Mechanical {ref.number}",
        key=f"L{ref.legacy_layer_id}" if ref.legacy_layer_id is not None else ref.token,
        token=ref.token,
        order=_UNORDERED,
        side=None,
        physical=False,
        mechanical_number=ref.number,
    )


def _requested_product_order(layer: PcbContextLayer) -> tuple[int, str, str]:
    return (layer.ref.number or 0, layer.ref.token, layer_key(layer))


def _manufacturing_side(
    side: PcbLayerFace | None,
    role: ManufacturingLayerRole,
) -> ManufacturingLayerSide:
    if side is PcbLayerFace.TOP:
        return "top"
    if side is PcbLayerFace.BOTTOM:
        return "bottom"
    if side is PcbLayerFace.INNER:
        return "internal"
    if role == "conductor":
        return "internal"
    return "none"


def _layer_z_envelopes(
    context: PcbLayerContext,
    layers: list[PcbContextLayer],
) -> dict[str, tuple[int, int]]:
    thickness_by_id: dict[int, int] = {}
    for row in context.physical_rows:
        if (
            row.layer is not None
            and row.thickness_nm is not None
            and row.thickness_nm > 0
        ):
            thickness_by_id.setdefault(row.layer, row.thickness_nm)
    total_nm = sum(thickness_by_id.get(layer.id, 0) for layer in layers)
    cursor_nm = total_nm // 2
    envelopes: dict[str, tuple[int, int]] = {}
    for layer in layers:
        thickness_nm = thickness_by_id.get(layer.id, 0)
        top_nm = cursor_nm
        cursor_nm -= thickness_nm
        envelopes[layer_key(layer)] = (min(top_nm, cursor_nm), max(top_nm, cursor_nm))
    return envelopes


__all__ = (
    "FIXED_SURFACE_LAYERS",
    "UNREGISTERED_MECHANICAL",
    "ManufacturingLayerOccurrence",
    "ManufacturingLayerWalkError",
    "active_substacks",
    "layer_key",
    "left_out_copper_layers",
    "physical_copper_stack",
    "substack_layers",
    "unlisted_surface_layers",
    "unregistered_mechanical_layer",
    "walk_manufacturing_output_layers",
)
