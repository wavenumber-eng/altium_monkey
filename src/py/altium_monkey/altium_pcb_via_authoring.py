"""Shared PCB via authoring helpers."""

from __future__ import annotations

from typing import Sequence

from .altium_pcb_enums import PcbIpc4761ViaType
from .altium_pcb_layer_context import PcbDrillPairKind
from .altium_pcb_mask_expansion import (
    PcbMaskExpansionInput,
    PcbMaskExpansionMode,
    resolve_pcb_mask_expansion,
)
from .altium_pcb_layer_ref import (
    PcbLayerLike,
    _coerce_pcb_via_span_layer_storage,
)
from .altium_pcb_via_structure import (
    AltiumPcbViaStructureFeature,
    authored_via_structure_for_type,
)
from .altium_record_pcb__via import AltiumPcbVia
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer

VIA_TENTING_DEFAULT_SOLDER_MASK_EXPANSION_IU = 40000


# One per-layer diameter slot per legacy copper layer (Top, Mid1..Mid30,
# Bottom).
COPPER_DIAMETER_SLOTS = 32


def authored_diameter_slots(layer_start: int, layer_end: int) -> range:
    """Legacy copper slots a fresh SIMPLE via fills in its diameter table.

    The inclusive signal span, or every copper slot when an end is an internal plane,
    which has no slot: Altium saves its plane-ended vias that way. A SIMPLE read takes
    only the Top slot.
    """
    if max(layer_start, layer_end) > COPPER_DIAMETER_SLOTS:
        return range(1, COPPER_DIAMETER_SLOTS + 1)
    return range(min(layer_start, layer_end), max(layer_start, layer_end) + 1)


def mil_to_internal_units(value_mil: float) -> int:
    """Convert mils to Altium PCB internal units."""
    return int(round(float(value_mil) * 10000.0))


def build_authored_via(
    *,
    position_mils: tuple[float, float],
    diameter_mils: float,
    hole_size_mils: float,
    layer_start: PcbLayerLike = PcbLayer.TOP,
    layer_end: PcbLayerLike = PcbLayer.BOTTOM,
    ipc4761_via_type: int | PcbIpc4761ViaType = PcbIpc4761ViaType.NONE,
    ipc4761_features: Sequence[AltiumPcbViaStructureFeature] | None = None,
    propagation_delay_ps: float | None = None,
    hole_positive_tolerance_mils: float | None = None,
    hole_negative_tolerance_mils: float | None = None,
    is_tent_top: bool | None = None,
    is_tent_bottom: bool | None = None,
    solder_mask_expansion_top_mils: float | None = None,
    solder_mask_expansion_bottom_mils: float | None = None,
    solder_mask_expansion: PcbMaskExpansionInput = None,
    is_test_fab_top: bool = False,
    is_test_fab_bottom: bool = False,
    is_assy_testpoint_top: bool = False,
    is_assy_testpoint_bottom: bool = False,
    drill_layer_pair_type: int | PcbDrillPairKind = PcbDrillPairKind.REGULAR,
    tents_by_rule: bool = True,
) -> AltiumPcbVia:
    """
    Create the shared modern source-free Via record.

    `drill_layer_pair_type` is the via's own drill pair type, which Altium
    saves in the record's final block beside the type its span's board drill
    pair saves (a laser via on a microvia pair saves `MICRO_VIA`).
    `tents_by_rule` is saved as the final block's last byte
    (`AltiumPcbVia.tents_by_rule`): False keeps a Rule-mode via's own tent
    flags where no mask rule applies, as Altium reads a via saved without it.
    """
    start_storage = _coerce_pcb_via_span_layer_storage(
        layer_start,
        field_name="layer_start",
    )
    end_storage = _coerce_pcb_via_span_layer_storage(
        layer_end,
        field_name="layer_end",
    )
    via = AltiumPcbVia()
    via.layer = int(PcbLayer.MULTI_LAYER)
    via.net_index = None
    via.component_index = None
    via.polygon_index = PCB_UNLINKED_INDEX
    via.x = mil_to_internal_units(position_mils[0])
    via.y = mil_to_internal_units(position_mils[1])
    via.diameter = mil_to_internal_units(diameter_mils)
    via.hole_size = mil_to_internal_units(hole_size_mils)
    via.layer_start = start_storage.legacy_layer_id
    via.layer_end = end_storage.legacy_layer_id
    via.via_mode = 0
    via.union_index = 0
    via.diameter_by_layer = [0] * COPPER_DIAMETER_SLOTS
    for layer_id in authored_diameter_slots(via.layer_start, via.layer_end):
        via.diameter_by_layer[layer_id - 1] = via.diameter
    if (
        hole_positive_tolerance_mils is not None
        or hole_negative_tolerance_mils is not None
    ):
        via.set_hole_tolerances_mils(
            0.0
            if hole_positive_tolerance_mils is None
            else hole_positive_tolerance_mils,
            0.0
            if hole_negative_tolerance_mils is None
            else hole_negative_tolerance_mils,
        )
    via.ipc4761_via_type = PcbIpc4761ViaType(int(ipc4761_via_type))
    via.via_structure = authored_via_structure_for_type(
        via.ipc4761_via_type,
        ipc4761_features,
    )
    if propagation_delay_ps is not None:
        via.propagation_delay_ps = float(propagation_delay_ps)
    apply_authored_via_surface_policy(
        via,
        is_tent_top=is_tent_top,
        is_tent_bottom=is_tent_bottom,
        solder_mask_expansion_top_mil=solder_mask_expansion_top_mils,
        solder_mask_expansion_bottom_mil=solder_mask_expansion_bottom_mils,
        solder_mask_expansion=solder_mask_expansion,
    )
    via.is_test_fab_top = bool(is_test_fab_top)
    via.is_test_fab_bottom = bool(is_test_fab_bottom)
    via.is_assy_testpoint_top = bool(is_assy_testpoint_top)
    via.is_assy_testpoint_bottom = bool(is_assy_testpoint_bottom)
    via.drill_layer_pair_type = int(PcbDrillPairKind(int(drill_layer_pair_type)))
    via.tents_by_rule = bool(tents_by_rule)
    return via


def apply_authored_via_surface_policy(
    via: AltiumPcbVia,
    *,
    is_tent_top: bool | None,
    is_tent_bottom: bool | None,
    solder_mask_expansion_top_mil: float | None,
    solder_mask_expansion_bottom_mil: float | None,
    solder_mask_expansion: PcbMaskExpansionInput = None,
) -> None:
    """
    Apply public via tenting and per-side solder-mask expansion fields.

    Without `solder_mask_expansion`, a tented via is saved Manual (4 mil by default),
    beside which Altium applies the tent bits. With it, the mode is saved as given,
    whatever the tent bits: Altium saves tent bits beside a Rule mode too and applies
    them where no rule saves tenting. A Rule mode with per-side values saves cache state
    1 (Valid) with them, as Altium saves its Rule vias (4 mil on both sides); without
    values it saves state 0, which Altium also reads as Rule. Manual saves state 2 with
    its expansion; None saves state 0, a via having no None mode. A side left out takes
    the other side's value.
    """
    if is_tent_top is not None:
        via.is_tent_top = bool(is_tent_top)
    if is_tent_bottom is not None:
        via.is_tent_bottom = bool(is_tent_bottom)

    if solder_mask_expansion is not None:
        expansion = resolve_pcb_mask_expansion(
            value=solder_mask_expansion,
            mode=None,
            expansion_mils=None,
            field_name="solder_mask_expansion",
        )
        top = (
            None
            if solder_mask_expansion_top_mil is None
            else mil_to_internal_units(solder_mask_expansion_top_mil)
        )
        bottom = (
            None
            if solder_mask_expansion_bottom_mil is None
            else mil_to_internal_units(solder_mask_expansion_bottom_mil)
        )
        has_values = top is not None or bottom is not None
        value = None
        if expansion.mode == PcbMaskExpansionMode.MANUAL:
            via.solder_mask_expansion_mode = 2
            value = mil_to_internal_units(expansion.expansion_mils)
        elif expansion.mode == PcbMaskExpansionMode.RULE:
            via.solder_mask_expansion_mode = 1 if has_values else 0
        else:
            via.solder_mask_expansion_mode = 0
        for given in (value, top, bottom, 0):
            if given is not None:
                value = given
                break
        via.soldermask_expansion_front = value if top is None else top
        via.soldermask_expansion_back = value if bottom is None else bottom
        via._has_soldermask_expansion_front = True
        via._has_soldermask_expansion_back = True
        return

    if via.is_tent_top or via.is_tent_bottom:
        via.solder_mask_expansion_mode = 2
        via.soldermask_expansion_front = VIA_TENTING_DEFAULT_SOLDER_MASK_EXPANSION_IU
        via.soldermask_expansion_back = VIA_TENTING_DEFAULT_SOLDER_MASK_EXPANSION_IU
        via._has_soldermask_expansion_front = True
        via._has_soldermask_expansion_back = True

    top = solder_mask_expansion_top_mil
    bottom = solder_mask_expansion_bottom_mil
    if top is None and bottom is None:
        return
    # A Manual expansion is one value for both sides unless the via stores
    # separate expansions, so an untented side left out follows the given
    # one; beside tenting it keeps the tenting default.
    if not (via.is_tent_top or via.is_tent_bottom):
        top = bottom if top is None else top
        bottom = top if bottom is None else bottom
    via.solder_mask_expansion_mode = 2
    if top is not None:
        via.soldermask_expansion_front = mil_to_internal_units(top)
        via._has_soldermask_expansion_front = True
    if bottom is not None:
        via.soldermask_expansion_back = mil_to_internal_units(bottom)
        via._has_soldermask_expansion_back = True
