"""Shared PCB pad authoring helpers."""

from __future__ import annotations

import math

import re

from .altium_pcb_enums import PadHoleShape, PadShape
from .altium_pcb_layer_ref import (
    PcbLayerLike,
    _coerce_pcb_pad_authoring_layer_storage,
)
from .altium_pcb_mask_expansion import (
    PcbMaskExpansionInput,
    PcbMaskExpansionMode,
    PcbMaskExpansionModeInput,
    apply_pcb_mask_expansion_to_pad,
    resolve_pcb_mask_expansion_with_manual_alias,
)
from .altium_pcb_text_codec import encode_pcb_ansi
from .altium_record_pcb__pad import AltiumPcbPad, _validate_pad_jumper_id
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer

ROUNDED_RECTANGLE_ALT_SHAPE = 9
ROUNDED_RECTANGLE_FULL_STACK_LAYER_CODE = 4
ROUNDED_RECTANGLE_FULL_STACK_MODE_FLAGS = 0x0180
ROUNDED_RECTANGLE_FULL_STACK_SHAPE_VALUE = 9
LOCAL_STACK_COPPER_MODE_FLAGS = 0x0100
LOCAL_STACK_TOP_LAYER_CODE = 1
LOCAL_STACK_BOTTOM_LAYER_CODE = -1
DEFAULT_ROUNDED_RECTANGLE_CORNER_RADIUS_PERCENT = 50
ROUND_HOLE_SHAPE = int(PadHoleShape.ROUND)
SQUARE_HOLE_SHAPE = int(PadHoleShape.SQUARE)
SLOT_HOLE_SHAPE = 2
PadHoleShapeInput = PadHoleShape | int | str
PadShapeInput = PadShape | int | str
OptionalPadShapeInput = PadShapeInput | None
_PAD_SUBRECORD2_DEFAULT = b"\x00"
_PAD_SUBRECORD3_DEFAULT = b"\x04|&|0"
_PAD_SUBRECORD4_DEFAULT = b"\x00"


# Altium reads the last run of digits in a pad designator as a signed 32-bit
# integer, even when letters follow it (the Pads6 record notes, "Pad
# Designator Numbers Must Fit A Signed 32-Bit Integer").
PAD_DESIGNATOR_NUMBER_MAX = 0x7FFFFFFF
_DIGIT_RUN = re.compile(rb"[0-9]+")


def validate_pad_designator_number(designator: str) -> None:
    """
    Refuse a pad designator whose number Altium cannot read.

    Altium reads the last run of digits in the stored designator, whether or
    not letters follow it, as a signed 32-bit integer; earlier runs are not
    read, a minus sign is not part of the number, and leading zeros are fine. A
    value above 2147483647 makes Altium refuse to add a PcbDoc pad, makes
    Altium drop the pad and every later pad when it loads the board, and loses
    a PcbLib footprint's pad and every later pad once the footprint is shown or
    saved.
    """
    runs = _DIGIT_RUN.findall(encode_pcb_ansi(str(designator)))
    if runs and int(runs[-1]) > PAD_DESIGNATOR_NUMBER_MAX:
        raise ValueError(
            f"Pad designator {designator!r} holds the number {int(runs[-1])} in "
            f"its last digit run, above {PAD_DESIGNATOR_NUMBER_MAX}; Altium cannot "
            "read it and drops the pad and every later pad"
        )


from .altium_pcb_stream_helpers import mil_to_internal_units


def build_authored_pad(
    *,
    designator: str,
    position_mils: tuple[float, float],
    width_mils: float,
    height_mils: float,
    layer: PcbLayerLike = PcbLayer.TOP,
    shape: PadShapeInput = PadShape.RECTANGLE,
    rotation_degrees: float = 0.0,
    hole_size_mils: float = 0.0,
    plated: bool | None = None,
    corner_radius_percent: int | float | None = None,
    top_shape: OptionalPadShapeInput = None,
    top_width_mils: float | None = None,
    top_height_mils: float | None = None,
    mid_shape: OptionalPadShapeInput = None,
    mid_width_mils: float | None = None,
    mid_height_mils: float | None = None,
    bottom_shape: OptionalPadShapeInput = None,
    bottom_width_mils: float | None = None,
    bottom_height_mils: float | None = None,
    pad_mode: int | None = None,
    slot_length_mils: float = 0.0,
    slot_rotation_degrees: float = 0.0,
    hole_shape: PadHoleShapeInput = PadHoleShape.ROUND,
    solder_mask_expansion: PcbMaskExpansionInput = None,
    solder_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
    solder_mask_expansion_mils: float | None = None,
    paste_mask_expansion: PcbMaskExpansionInput = None,
    paste_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
    paste_mask_expansion_mils: float | None = None,
    hole_positive_tolerance_mils: float | None = None,
    hole_negative_tolerance_mils: float | None = None,
    is_test_fab_top: bool = False,
    is_test_fab_bottom: bool = False,
    is_assy_testpoint_top: bool = False,
    is_assy_testpoint_bottom: bool = False,
    solder_mask_expansion_bottom_mils: float | None = None,
    jumper_id: int = 0,
    pin_package_length_mils: float | None = None,
    propagation_delay_ps: float | None = None,
) -> AltiumPcbPad:
    """Create the shared modern source-free Pad record.

    An omitted `plated` is plated exactly when the pad has a hole. A
    `solder_mask_expansion_bottom_mils` saves a separate signed bottom solder
    mask expansion (main SubRecord 5 +120 = 1, the value at +121), as Altium
    saves one; without it the bottom side takes the top's expansion.
    """
    layer_storage = _coerce_pcb_pad_authoring_layer_storage(layer)
    # A land may be zero or negative, as Altium saves it: old boards save -59.0551 mil
    # lands around non-plated holes, and 0 x 0 hole-only pads. A local stack's bodies
    # stay positive.
    validate_finite(width_mils, "width_mils")
    validate_finite(height_mils, "height_mils")
    validate_non_negative(hole_size_mils, "hole_size_mils")
    validate_non_negative(slot_length_mils, "slot_length_mils")
    validate_finite(slot_rotation_degrees, "slot_rotation_degrees")
    width_iu = mil_to_internal_units(width_mils)
    height_iu = mil_to_internal_units(height_mils)
    hole_iu = mil_to_internal_units(hole_size_mils)
    slot_iu = mil_to_internal_units(slot_length_mils)
    resolved_hole_shape = _resolve_authored_hole_shape(
        hole_shape,
        hole_size_iu=hole_iu,
        slot_size_iu=slot_iu,
    )

    pad = AltiumPcbPad()
    pad.designator = str(designator)
    pad.layer = layer_storage.legacy_layer_id
    pad.x = mil_to_internal_units(position_mils[0])
    pad.y = mil_to_internal_units(position_mils[1])
    pad.width = width_iu
    pad.height = height_iu
    pad.top_width = width_iu
    pad.top_height = height_iu
    pad.mid_width = width_iu
    pad.mid_height = height_iu
    pad.bot_width = width_iu
    pad.bot_height = height_iu
    apply_authored_pad_shape(
        pad,
        shape=shape,
        width_iu=width_iu,
        height_iu=height_iu,
        corner_radius_percent=corner_radius_percent,
    )
    pad.rotation = float(rotation_degrees)
    pad.layer_v7_save_id = layer_storage.v7_saved_layer_id
    pad.hole_size = hole_iu
    pad.is_plated = bool(hole_iu > 0) if plated is None else bool(plated)
    pad.net_index = None
    pad.component_index = None
    pad.polygon_index = PCB_UNLINKED_INDEX
    pad.union_index = 0xFFFFFFFF
    pad.pad_mode = 0
    pad.user_routed = True
    pad._flags = 0x000C
    pad._subrecord2_data = _PAD_SUBRECORD2_DEFAULT
    pad._subrecord3_data = _PAD_SUBRECORD3_DEFAULT
    pad._subrecord4_data = _PAD_SUBRECORD4_DEFAULT
    _apply_authored_pad_local_stack_mils(
        pad,
        base_shape=shape,
        base_width_iu=width_iu,
        base_height_iu=height_iu,
        top_shape=top_shape,
        top_width_mils=top_width_mils,
        top_height_mils=top_height_mils,
        mid_shape=mid_shape,
        mid_width_mils=mid_width_mils,
        mid_height_mils=mid_height_mils,
        bottom_shape=bottom_shape,
        bottom_width_mils=bottom_width_mils,
        bottom_height_mils=bottom_height_mils,
        pad_mode=pad_mode,
        corner_radius_percent=corner_radius_percent,
    )
    _apply_authored_pad_hole_shape(
        pad,
        resolved_hole_shape=resolved_hole_shape,
        slot_size_iu=slot_iu,
        slot_rotation_degrees=slot_rotation_degrees,
    )
    _apply_authored_pad_mask_expansions(
        pad,
        solder_mask_expansion=solder_mask_expansion,
        solder_mask_expansion_mode=solder_mask_expansion_mode,
        solder_mask_expansion_mils=solder_mask_expansion_mils,
        paste_mask_expansion=paste_mask_expansion,
        paste_mask_expansion_mode=paste_mask_expansion_mode,
        paste_mask_expansion_mils=paste_mask_expansion_mils,
    )
    if (
        hole_positive_tolerance_mils is not None
        or hole_negative_tolerance_mils is not None
    ):
        pad.set_hole_tolerances_mils(
            0.0
            if hole_positive_tolerance_mils is None
            else hole_positive_tolerance_mils,
            0.0
            if hole_negative_tolerance_mils is None
            else hole_negative_tolerance_mils,
        )
    pad.is_test_fab_top = bool(is_test_fab_top)
    pad.is_test_fab_bottom = bool(is_test_fab_bottom)
    pad.is_assy_test_point_top = bool(is_assy_testpoint_top)
    pad.is_assy_test_point_bottom = bool(is_assy_testpoint_bottom)
    pad.jumper_id = _validate_pad_jumper_id(jumper_id)
    if solder_mask_expansion_bottom_mils is not None:
        validate_finite(
            solder_mask_expansion_bottom_mils, "solder_mask_expansion_bottom_mils"
        )
        pad.soldermask_expansion_separate_bottom = True
        pad.soldermask_expansion_bottom_saved = mil_to_internal_units(
            solder_mask_expansion_bottom_mils
        )
    if pin_package_length_mils is not None:
        validate_finite(pin_package_length_mils, "pin_package_length_mils")
        pad.pin_package_length = mil_to_internal_units(pin_package_length_mils)
    if propagation_delay_ps is not None:
        validate_non_negative(propagation_delay_ps, "propagation_delay_ps")
        pad.propagation_delay_ps = float(propagation_delay_ps)
    return pad


def _resolve_authored_hole_shape(
    hole_shape: PadHoleShapeInput,
    *,
    hole_size_iu: int,
    slot_size_iu: int,
) -> PadHoleShape:
    if slot_size_iu > 0 and hole_size_iu <= 0:
        raise ValueError("slot_length_mils requires a positive hole_size_mils")
    if slot_size_iu > 0x7FFFFFFF:
        raise ValueError("slot_length_mils does not fit signed 32-bit storage")
    resolved = normalize_pad_hole_shape(hole_shape)
    if resolved == PadHoleShape.SQUARE:
        if hole_size_iu <= 0:
            raise ValueError("non-round hole_shape requires a positive hole_size_mils")
        return PadHoleShape.SQUARE
    if slot_size_iu > 0:
        if slot_size_iu < hole_size_iu:
            raise ValueError(
                "slot_length_mils must be greater than or equal to hole_size_mils"
            )
        return PadHoleShape.SLOT
    if resolved == PadHoleShape.SLOT:
        raise ValueError("hole_shape='slot' requires a positive slot_length_mils")
    return resolved


def _apply_authored_pad_local_stack_mils(
    pad: AltiumPcbPad,
    *,
    base_shape: PadShapeInput,
    base_width_iu: int,
    base_height_iu: int,
    top_shape: OptionalPadShapeInput,
    top_width_mils: float | None,
    top_height_mils: float | None,
    mid_shape: OptionalPadShapeInput,
    mid_width_mils: float | None,
    mid_height_mils: float | None,
    bottom_shape: OptionalPadShapeInput,
    bottom_width_mils: float | None,
    bottom_height_mils: float | None,
    pad_mode: int | None,
    corner_radius_percent: int | float | None,
) -> None:
    apply_authored_pad_local_stack(
        pad,
        base_shape=base_shape,
        base_width_iu=base_width_iu,
        base_height_iu=base_height_iu,
        top_shape=top_shape,
        top_width_iu=_optional_mils_to_internal_units(top_width_mils),
        top_height_iu=_optional_mils_to_internal_units(top_height_mils),
        mid_shape=mid_shape,
        mid_width_iu=_optional_mils_to_internal_units(mid_width_mils),
        mid_height_iu=_optional_mils_to_internal_units(mid_height_mils),
        bottom_shape=bottom_shape,
        bottom_width_iu=_optional_mils_to_internal_units(bottom_width_mils),
        bottom_height_iu=_optional_mils_to_internal_units(bottom_height_mils),
        pad_mode=pad_mode,
        corner_radius_percent=corner_radius_percent,
    )


def _optional_mils_to_internal_units(value_mils: float | None) -> int | None:
    if value_mils is None:
        return None
    return mil_to_internal_units(value_mils)


def _apply_authored_pad_hole_shape(
    pad: AltiumPcbPad,
    *,
    resolved_hole_shape: PadHoleShape,
    slot_size_iu: int,
    slot_rotation_degrees: float,
) -> None:
    if resolved_hole_shape == PadHoleShape.SLOT:
        pad.hole_shape = SLOT_HOLE_SHAPE
        pad.slot_size = slot_size_iu
        pad.slot_rotation = float(slot_rotation_degrees)
    elif resolved_hole_shape == PadHoleShape.SQUARE:
        pad.hole_shape = SQUARE_HOLE_SHAPE
        pad.slot_size = slot_size_iu
        pad.slot_rotation = float(slot_rotation_degrees)
    else:
        pad.hole_shape = ROUND_HOLE_SHAPE


def _apply_authored_pad_mask_expansions(
    pad: AltiumPcbPad,
    *,
    solder_mask_expansion: PcbMaskExpansionInput,
    solder_mask_expansion_mode: PcbMaskExpansionModeInput | None,
    solder_mask_expansion_mils: float | None,
    paste_mask_expansion: PcbMaskExpansionInput,
    paste_mask_expansion_mode: PcbMaskExpansionModeInput | None,
    paste_mask_expansion_mils: float | None,
) -> None:
    values = (
        solder_mask_expansion,
        solder_mask_expansion_mode,
        solder_mask_expansion_mils,
        paste_mask_expansion,
        paste_mask_expansion_mode,
        paste_mask_expansion_mils,
    )
    if not any(value is not None for value in values):
        return
    apply_pcb_mask_expansion_to_pad(
        pad,
        paste=resolve_pcb_mask_expansion_with_manual_alias(
            value=paste_mask_expansion,
            mode=paste_mask_expansion_mode,
            expansion_mils=paste_mask_expansion_mils,
            field_name="paste_mask_expansion",
            default_mode=PcbMaskExpansionMode.NONE,
        ),
        solder=resolve_pcb_mask_expansion_with_manual_alias(
            value=solder_mask_expansion,
            mode=solder_mask_expansion_mode,
            expansion_mils=solder_mask_expansion_mils,
            field_name="solder_mask_expansion",
            default_mode=PcbMaskExpansionMode.NONE,
        ),
    )


def validate_finite(value: float, name: str) -> None:
    if not math.isfinite(float(value)):
        raise ValueError(f"{name} must be finite")


def validate_non_negative(value: float, name: str) -> None:
    if float(value) < 0.0:
        raise ValueError(f"{name} must be non-negative")


def normalize_pad_hole_shape(value: PadHoleShapeInput) -> PadHoleShape:
    """
    Normalize public pad hole-shape input.
    """
    if isinstance(value, PadHoleShape):
        return value
    if isinstance(value, int):
        try:
            return PadHoleShape(value)
        except ValueError as exc:
            raise ValueError("hole_shape must be round, square, or slot") from exc

    normalized = str(value).strip().lower().replace("_", "-")
    aliases = {
        "0": PadHoleShape.ROUND,
        "round": PadHoleShape.ROUND,
        "circular": PadHoleShape.ROUND,
        "circle": PadHoleShape.ROUND,
        "1": PadHoleShape.SQUARE,
        "square": PadHoleShape.SQUARE,
        "rect": PadHoleShape.SQUARE,
        "rectangular": PadHoleShape.SQUARE,
        "2": PadHoleShape.SLOT,
        "slot": PadHoleShape.SLOT,
        "slotted": PadHoleShape.SLOT,
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise ValueError("hole_shape must be round, square, or slot") from exc


def normalize_pad_shape(value: PadShapeInput) -> PadShape:
    """
    Normalize public pad shape input.
    """
    if isinstance(value, PadShape):
        return value
    if isinstance(value, int):
        try:
            return PadShape(value)
        except ValueError as exc:
            raise ValueError(
                "shape must be circle, rectangle, octagonal, rounded_rectangle, or custom"
            ) from exc

    normalized = str(value).strip().lower().replace("_", "-").replace(" ", "-")
    aliases = {
        "1": PadShape.CIRCLE,
        "circle": PadShape.CIRCLE,
        "round": PadShape.CIRCLE,
        "circular": PadShape.CIRCLE,
        "2": PadShape.RECTANGLE,
        "rect": PadShape.RECTANGLE,
        "rectangle": PadShape.RECTANGLE,
        "3": PadShape.OCTAGONAL,
        "octagon": PadShape.OCTAGONAL,
        "octagonal": PadShape.OCTAGONAL,
        "4": PadShape.ROUNDED_RECTANGLE,
        "rounded-rect": PadShape.ROUNDED_RECTANGLE,
        "rounded-rectangle": PadShape.ROUNDED_RECTANGLE,
        "10": PadShape.CUSTOM,
        "custom": PadShape.CUSTOM,
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise ValueError(
            "shape must be circle, rectangle, octagonal, rounded_rectangle, or custom"
        ) from exc


def apply_authored_pad_shape(
    pad: AltiumPcbPad,
    *,
    shape: PadShapeInput,
    width_iu: int,
    height_iu: int,
    corner_radius_percent: int | float | None,
) -> None:
    """
    Apply public semantic pad shape to native fields.

    Altium does not persist authored rounded rectangles as base shape `4`.
    It uses a round base shape plus SubRecord 6 alternate-shape and radius
    data. Keeping that encoding here prevents public API callers from writing
    files that reopen with invalid pad-shape state.
    """
    shape_id = int(normalize_pad_shape(shape))
    if shape_id != int(PadShape.ROUNDED_RECTANGLE):
        pad.shape = shape_id
        pad.top_shape = shape_id
        pad.mid_shape = shape_id
        pad.bot_shape = shape_id
        return

    corner_pct, exact_pct = _normalize_corner_radius_percent(corner_radius_percent)
    if exact_pct is not None:
        pad.exact_corner_radius_percent_by_layer = {
            _exact_corner_layer_token(pad): exact_pct
        }
    base_shape = int(PadShape.CIRCLE)
    pad.shape = base_shape
    pad.top_shape = base_shape
    pad.mid_shape = base_shape
    pad.bot_shape = base_shape
    pad.inner_size_x = [width_iu] * 29
    pad.inner_size_y = [height_iu] * 29
    pad.inner_shape = [base_shape] * 29
    pad.alt_shape = [ROUNDED_RECTANGLE_ALT_SHAPE] * 32
    pad.corner_radius = [corner_pct] * 32
    pad.full_stack_layer_entries = [
        (
            ROUNDED_RECTANGLE_FULL_STACK_LAYER_CODE,
            ROUNDED_RECTANGLE_FULL_STACK_MODE_FLAGS,
            ROUNDED_RECTANGLE_FULL_STACK_SHAPE_VALUE,
            width_iu,
            height_iu,
            corner_pct,
        )
    ]


def apply_authored_pad_local_stack(
    pad: AltiumPcbPad,
    *,
    base_shape: PadShapeInput,
    base_width_iu: int,
    base_height_iu: int,
    top_shape: OptionalPadShapeInput = None,
    top_width_iu: int | None = None,
    top_height_iu: int | None = None,
    mid_shape: OptionalPadShapeInput = None,
    mid_width_iu: int | None = None,
    mid_height_iu: int | None = None,
    bottom_shape: OptionalPadShapeInput = None,
    bottom_width_iu: int | None = None,
    bottom_height_iu: int | None = None,
    pad_mode: int | None = None,
    corner_radius_percent: int | float | None = None,
) -> None:
    """
    Apply public top/mid/bottom pad-body options to native local-stack fields.

    Altium's local-stack mode stores the top, middle, and bottom pad body
    geometry in SubRecord 5, with inner-layer body arrays in SubRecord 6. The
    public API keeps the simpler single-body pad path untouched and only enters
    this mode when a caller supplies a layer-specific override or explicitly
    requests `pad_mode=1`.
    """
    local_stack_values = (
        top_shape,
        top_width_iu,
        top_height_iu,
        mid_shape,
        mid_width_iu,
        mid_height_iu,
        bottom_shape,
        bottom_width_iu,
        bottom_height_iu,
    )
    has_local_stack_override = any(value is not None for value in local_stack_values)
    if pad_mode is None and not has_local_stack_override:
        return

    resolved_mode = 1 if pad_mode is None else int(pad_mode)
    if resolved_mode not in (0, 1):
        raise ValueError("pad_mode must be 0 or 1")
    if resolved_mode == 0:
        if has_local_stack_override:
            raise ValueError("top/mid/bottom pad body overrides require pad_mode=1")
        return

    base = normalize_pad_shape(base_shape)
    if base == PadShape.CUSTOM:
        raise ValueError("local-stack pad body overrides do not support custom shape")

    corner_pct, exact_pct = _normalize_corner_radius_percent(corner_radius_percent)
    if exact_pct is not None:
        # Native CornerRadiusChamfer evidence covers simple single-body pads
        # only; local-stack fractional storage is unverified.
        raise ValueError(
            "fractional corner_radius_percent is not supported with "
            "top/mid/bottom pad body overrides"
        )
    pad.pad_mode = 1

    top_body = _resolve_layer_body(
        shape=top_shape,
        width_iu=top_width_iu,
        height_iu=top_height_iu,
        fallback_shape=base,
        fallback_width_iu=base_width_iu,
        fallback_height_iu=base_height_iu,
        label="top",
    )
    mid_body = _resolve_layer_body(
        shape=mid_shape,
        width_iu=mid_width_iu,
        height_iu=mid_height_iu,
        fallback_shape=base,
        fallback_width_iu=base_width_iu,
        fallback_height_iu=base_height_iu,
        label="mid",
    )
    bottom_body = _resolve_layer_body(
        shape=bottom_shape,
        width_iu=bottom_width_iu,
        height_iu=bottom_height_iu,
        fallback_shape=base,
        fallback_width_iu=base_width_iu,
        fallback_height_iu=base_height_iu,
        label="bottom",
    )

    pad.top_width = top_body.width_iu
    pad.top_height = top_body.height_iu
    pad.mid_width = mid_body.width_iu
    pad.mid_height = mid_body.height_iu
    pad.bot_width = bottom_body.width_iu
    pad.bot_height = bottom_body.height_iu

    pad.top_shape = _native_layer_shape(top_body.shape)
    pad.mid_shape = _native_layer_shape(mid_body.shape)
    pad.bot_shape = _native_layer_shape(bottom_body.shape)
    pad.inner_size_x = [mid_body.width_iu] * 29
    pad.inner_size_y = [mid_body.height_iu] * 29
    pad.inner_shape = [pad.mid_shape] * 29

    _apply_local_stack_alt_shapes(pad, top_body, mid_body, bottom_body, corner_pct)
    _apply_local_stack_table(pad, top_body, mid_body, bottom_body, corner_pct)


def _override_lane_shape(shape: PadShape) -> int:
    if shape == PadShape.ROUNDED_RECTANGLE:
        return ROUNDED_RECTANGLE_ALT_SHAPE
    return _native_layer_shape(shape)


def _apply_local_stack_alt_shapes(
    pad: AltiumPcbPad,
    top_body: _PadLayerBody,
    mid_body: _PadLayerBody,
    bottom_body: _PadLayerBody,
    corner_pct: int,
) -> None:
    if not any(
        body.shape == PadShape.ROUNDED_RECTANGLE
        for body in (top_body, mid_body, bottom_body)
    ):
        pad.alt_shape = [0] * 32
        pad.corner_radius = [0] * 32
        return
    pad.alt_shape = (
        [_override_lane_shape(top_body.shape)]
        + [_override_lane_shape(mid_body.shape)] * 30
        + [_override_lane_shape(bottom_body.shape)]
    )
    pad.corner_radius = [0] * 32
    _apply_rounded_layer_markers(pad, top_body.shape, (0,), corner_pct)
    _apply_rounded_layer_markers(pad, mid_body.shape, range(1, 31), corner_pct)
    _apply_rounded_layer_markers(pad, bottom_body.shape, (31,), corner_pct)


def _apply_local_stack_table(
    pad: AltiumPcbPad,
    top_body: _PadLayerBody,
    mid_body: _PadLayerBody,
    bottom_body: _PadLayerBody,
    corner_pct: int,
) -> None:
    if any(
        body.shape == PadShape.ROUNDED_RECTANGLE
        for body in (top_body, mid_body, bottom_body)
    ):
        pad.full_stack_layer_entries = _local_stack_rounded_table_entries(
            top_body,
            bottom_body,
            corner_pct,
        )
    else:
        pad.full_stack_layer_entries = []


def _local_stack_table_row(
    layer_code: int,
    mode_flags: int,
    body: _PadLayerBody,
    corner_pct: int,
    *,
    is_base_alias: bool,
) -> tuple[int, int, int, int, int, int]:
    if body.shape == PadShape.ROUNDED_RECTANGLE:
        shape_value = ROUNDED_RECTANGLE_FULL_STACK_SHAPE_VALUE
        row_corner = corner_pct
    else:
        shape_value = _native_layer_shape(body.shape)
        row_corner = (
            0
            if not is_base_alias and body.width_iu == 0 and body.height_iu == 0
            else DEFAULT_ROUNDED_RECTANGLE_CORNER_RADIUS_PERCENT
        )
    return (
        layer_code,
        mode_flags,
        shape_value,
        body.width_iu,
        body.height_iu,
        row_corner,
    )


def _local_stack_rounded_table_entries(
    top_body: _PadLayerBody,
    bottom_body: _PadLayerBody,
    corner_pct: int,
) -> list[tuple[int, int, int, int, int, int]]:
    """Build Altium's 3-row full-stack table for a local-stack pad with rounded side(s)."""
    return [
        _local_stack_table_row(
            ROUNDED_RECTANGLE_FULL_STACK_LAYER_CODE,
            ROUNDED_RECTANGLE_FULL_STACK_MODE_FLAGS,
            top_body,
            corner_pct,
            is_base_alias=True,
        ),
        _local_stack_table_row(
            LOCAL_STACK_TOP_LAYER_CODE,
            LOCAL_STACK_COPPER_MODE_FLAGS,
            top_body,
            corner_pct,
            is_base_alias=False,
        ),
        _local_stack_table_row(
            LOCAL_STACK_BOTTOM_LAYER_CODE,
            LOCAL_STACK_COPPER_MODE_FLAGS,
            bottom_body,
            corner_pct,
            is_base_alias=False,
        ),
    ]


class _PadLayerBody:
    def __init__(self, shape: PadShape, width_iu: int, height_iu: int) -> None:
        self.shape = shape
        self.width_iu = width_iu
        self.height_iu = height_iu


def _resolve_layer_body(
    *,
    shape: OptionalPadShapeInput,
    width_iu: int | None,
    height_iu: int | None,
    fallback_shape: PadShape,
    fallback_width_iu: int,
    fallback_height_iu: int,
    label: str,
) -> _PadLayerBody:
    resolved_shape = fallback_shape if shape is None else normalize_pad_shape(shape)
    if resolved_shape == PadShape.CUSTOM:
        raise ValueError(f"{label}_shape does not support custom shape")
    resolved_width = fallback_width_iu if width_iu is None else int(width_iu)
    resolved_height = fallback_height_iu if height_iu is None else int(height_iu)
    if resolved_width <= 0:
        raise ValueError(f"{label}_width_mils must be positive")
    if resolved_height <= 0:
        raise ValueError(f"{label}_height_mils must be positive")
    return _PadLayerBody(resolved_shape, resolved_width, resolved_height)


def _native_layer_shape(shape: PadShape) -> int:
    if shape == PadShape.ROUNDED_RECTANGLE:
        return int(PadShape.CIRCLE)
    return int(shape)


def _apply_rounded_layer_markers(
    pad: AltiumPcbPad,
    shape: PadShape,
    layer_indices: range | tuple[int, ...],
    corner_pct: int,
) -> None:
    if shape != PadShape.ROUNDED_RECTANGLE:
        return
    if len(pad.alt_shape) < 32:
        pad.alt_shape = [0] * 32
    if len(pad.corner_radius) < 32:
        pad.corner_radius = [0] * 32
    for index in layer_indices:
        pad.alt_shape[index] = ROUNDED_RECTANGLE_ALT_SHAPE
        pad.corner_radius[index] = corner_pct


def _normalize_corner_radius_percent(
    value: int | float | None,
) -> tuple[int, float | None]:
    """
    Return `(legacy_rounded_percent, exact_fractional_percent)`.

    The exact value is None for integral inputs so whole-number percents keep
    producing byte-identical output (no CornerRadiusChamfer lane). Fractional
    inputs keep full precision in the exact lane while the legacy SubRecord 6
    byte carries the rounded integer, matching native AD dual-lane storage.
    """
    if value is None:
        return DEFAULT_ROUNDED_RECTANGLE_CORNER_RADIUS_PERCENT, None
    percent = float(value)
    if not 0 <= percent <= 100:
        raise ValueError("corner_radius_percent must be between 0 and 100")
    legacy = int(round(percent))
    if float(legacy) == percent:
        return legacy, None
    return legacy, percent


def _exact_corner_layer_token(pad: AltiumPcbPad) -> str:
    """
    Layer token for a fractional corner percent on the simple pad path.

    Native evidence covers single-layer pads only, so fractional authoring
    is restricted to them rather than inventing unproven multilayer
    CornerRadiusChamfer storage. A pad on Top or Bottom copper names its
    side. A pad placed directly on a paste, solder mask or mechanical layer
    has one body, the simple pad's Top slot, and Altium saves its corner as
    ``TOP``.
    """
    if pad.layer in (int(PcbLayer.TOP), int(PcbLayer.BOTTOM)):
        return PcbLayer(pad.layer).name
    try:
        layer = PcbLayer(pad.layer)
    except ValueError:
        layer = None
    if layer is not None and (
        layer.is_paste_mask() or layer.is_solder_mask() or layer.is_mechanical()
    ):
        return PcbLayer.TOP.name
    raise ValueError(
        "fractional corner_radius_percent is only supported for pads on the "
        "top or bottom layer or on a paste, solder mask or mechanical layer; "
        "use a whole-number percent for other pads"
    )
