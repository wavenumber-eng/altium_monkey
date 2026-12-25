"""Resolve stored PCB items for manufacturing queries."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import hashlib
import math
from typing import TYPE_CHECKING, Generic, Literal, TypeVar, cast

from altium_monkey.altium_board import BoardOutlineVertex, resolve_outline_arc_segment
from altium_monkey.altium_pcb_enums import PadShape, PcbViaMode
from altium_monkey.altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerRef,
    PcbPrimitiveLayerState,
)
from altium_monkey.altium_pcb_mask_expansion import PcbMaskExpansionMode
from altium_monkey.altium_pcb_pad_state import AltiumPadTShape
from altium_monkey.altium_pcb_rule import (
    AltiumClearanceRule,
    AltiumConnectStyleSettings,
    AltiumPasteMaskExpansionRule,
    AltiumPcbRule,
    AltiumPlaneConnectRule,
    AltiumPolygonConnectRule,
    AltiumSolderMaskExpansionRule,
)
from altium_monkey.altium_pcb_rule_scope_expression import _ascii_fold
from altium_monkey.altium_pcb_layer_context import (
    PcbContextLayer,
    PcbLayerContext,
    PcbLayerFace,
)
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab.view.output_layers import active_substacks, layer_key

from altium_monkey.fab.view.affine import (
    PcbDecimalAffine2d,
    identity_affine,
    rotation_affine_degrees,
)
from altium_monkey.fab.view.source_provenance import (
    Diagnostic,
    SourceProvenance,
)
from altium_monkey.fab.view.rule_resolution import (
    ManufacturingRuleBoardUnit,
    ManufacturingRuleCopperLayer,
    ManufacturingRuleHoleShape,
    ManufacturingRuleLayerPosition,
    ManufacturingRulePadGeometry,
    ManufacturingRulePadLayerGeometry,
    ManufacturingRuleQuery,
    PcbRuleResolutionError,
    select_manufacturing_rule,
)
from altium_monkey.fab.view.units import pcb_internal_to_nm

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_record_pcb__arc import AltiumPcbArc
    from altium_monkey.altium_record_pcb__pad import AltiumPcbPad, PcbPadPasteSettings
    from altium_monkey.altium_record_pcb__via import AltiumPcbVia

WinningValueSource = Literal["stored", "cache", "rule", "default"]
PrimitiveCacheState = Literal["invalid", "valid", "manual"]
CoordinateFrame = Literal["board"]
ComponentSide = Literal["top", "bottom"]
MaskSide = Literal["top", "bottom"]
SolderMaskMode = Literal["none", "rule", "manual"]
PasteMaskMode = Literal["none", "rule", "manual"]
PasteMaskMeasure = Literal["absolute", "percent"]
PlaneConnectPrimitiveKind = Literal["default", "pad", "via"]
PlaneConnectStyle = Literal["direct", "relief", "no_connect"]
PolygonConnectPrimitiveKind = Literal["default", "th_pad", "smd_pad", "via"]
PolygonReliefAngleDegrees = Literal[0, 45, 90, 135]
ClearanceRuleKind = Literal["clearance", "board_outline_clearance"]
ProfileOperation = Literal["outer", "cutout"]
_ValueT = TypeVar("_ValueT")
_ARC_SWEEP_SCALE = 10**12
_MIN_INT64 = -(1 << 63)
_MAX_INT64 = (1 << 63) - 1


@dataclass(eq=False)
class PcbResolvedInputError(ValueError):
    """Stable failure while resolving raw PCB records into manufacturing inputs."""

    code: str
    detail: str

    def __str__(self) -> str:
        # A diagnostic's message is the detail, as the Rust view's; the
        # dataclass's arguments would print as a tuple.
        return self.detail


@dataclass(frozen=True)
class ResolvedWinningValue(Generic[_ValueT]):
    """Selected value plus explicit stored/cache/rule/default evidence."""

    selected_value: _ValueT
    selected_from: WinningValueSource
    stored_value: _ValueT | None = None
    cached_value: _ValueT | None = None
    rule_value: _ValueT | None = None
    rule_ref: str | None = None
    default_value: _ValueT | None = None
    cache_validity: str | None = None

    def __post_init__(self) -> None:
        evidence = {
            "stored": self.stored_value,
            "cache": self.cached_value,
            "rule": self.rule_value,
            "default": self.default_value,
        }[self.selected_from]
        if evidence is None or evidence != self.selected_value:
            raise ValueError("selected value must equal its selected evidence")
        if self.selected_from == "rule" and not str(self.rule_ref or "").strip():
            raise ValueError("rule-selected values require rule_ref evidence")
        if self.selected_from == "cache" and not str(self.cache_validity or "").strip():
            raise ValueError("cache-selected values require cache_validity evidence")


@dataclass(frozen=True)
class ResolvedLayerBinding:
    """Exact primitive-to-stack binding without copying the stack model."""

    layer_ref: PcbLayerRef
    layer_key: str
    source_field: str
    stored_legacy_layer_id: int | None
    stored_v7_saved_layer_id: int | None
    applicable_substack_refs: tuple[str, ...]
    applicable_region_stack_refs: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedArcInput:
    """One direct stored circular arc in its resolved board coordinate frame."""

    id: str
    source: SourceProvenance
    layer: ResolvedLayerBinding
    source_net_ref: str | None
    component_occurrence_ref: str | None
    coordinate_frame: CoordinateFrame
    source_to_board_affine: PcbDecimalAffine2d
    center_x_source_units: ResolvedWinningValue[int]
    center_y_source_units: ResolvedWinningValue[int]
    radius_source_units: ResolvedWinningValue[int]
    start_angle_degrees: ResolvedWinningValue[float]
    end_angle_degrees: ResolvedWinningValue[float]
    width_source_units: ResolvedWinningValue[int]
    polygon_index: int
    is_keepout: bool
    is_polygon_outline: bool


@dataclass(frozen=True)
class ResolvedPadLandInput:
    """One exact stored pad land on one resolved copper layer."""

    layer: ResolvedLayerBinding
    center_x_source_units: ResolvedWinningValue[int]
    center_y_source_units: ResolvedWinningValue[int]
    width_source_units: ResolvedWinningValue[int]
    height_source_units: ResolvedWinningValue[int]
    shape_code: ResolvedWinningValue[int]
    rotation_degrees: ResolvedWinningValue[float]
    corner_radius_percent_e12: ResolvedWinningValue[int] | None = None


@dataclass(frozen=True)
class ResolvedSolderMaskSideInput:
    """One side of a resolved solder-mask decision before geometry."""

    side: MaskSide
    expansion_source_units: ResolvedWinningValue[int]
    tented: ResolvedWinningValue[bool]


@dataclass(frozen=True)
class ResolvedSolderMaskInput:
    """Resolved pad/via solder-mask authority with cache evidence."""

    mode: ResolvedWinningValue[SolderMaskMode]
    cache_marker_raw: int | None
    cache_state: PrimitiveCacheState | None
    from_hole_edge: ResolvedWinningValue[bool]
    top: ResolvedSolderMaskSideInput
    bottom: ResolvedSolderMaskSideInput


@dataclass(frozen=True)
class ResolvedPasteMaskSideInput:
    """One side of a resolved paste request before aperture geometry."""

    side: MaskSide
    enabled: ResolvedWinningValue[bool]
    measure: ResolvedWinningValue[PasteMaskMeasure]
    absolute_expansion_source_units: ResolvedWinningValue[int]
    percent_e12: ResolvedWinningValue[int] | None
    cached_expansion_source_units: int | None
    cache_validity: str | None


@dataclass(frozen=True)
class ResolvedPasteMaskInput:
    """Resolved pad paste authority without lowering an aperture."""

    mode: ResolvedWinningValue[PasteMaskMode]
    cache_marker_raw: int | None
    cache_state: PrimitiveCacheState | None
    top: ResolvedPasteMaskSideInput
    bottom: ResolvedPasteMaskSideInput


@dataclass(frozen=True)
class ResolvedPlaneConnectSettingsAuthority:
    """One DEFAULT/PAD/VIA settings block from a plane-connect rule."""

    primitive_kind: PlaneConnectPrimitiveKind
    connect_style: PlaneConnectStyle | None
    relief_air_gap_source_units: int | None
    relief_conductor_width_source_units: int | None
    relief_entries: int | None
    relief_expansion_source_units: int | None


@dataclass(frozen=True)
class ResolvedPolygonConnectSettingsAuthority:
    """One exact DEFAULT/THPAD/SMDPAD/VIA block from a polygon rule."""

    primitive_kind: PolygonConnectPrimitiveKind
    connect_style: PlaneConnectStyle | None
    air_gap_source_units: int | None
    relief_angle_degrees: PolygonReliefAngleDegrees | None
    relief_conductor_width_source_units: int | None
    relief_entries: int | None


@dataclass(frozen=True)
class ResolvedClearancePairAuthority:
    """One exact stored object-pair matrix entry; zero remains a real value."""

    raw_object_a_kind: str
    raw_object_b_kind: str
    object_a_kind: str
    object_b_kind: str
    clearance_source_units: int


@dataclass(frozen=True)
class ResolvedViaLandInput:
    """One stored via land on one exact copper layer."""

    layer: ResolvedLayerBinding
    diameter_source_units: ResolvedWinningValue[int]


@dataclass(frozen=True)
class ResolvedProfileVertex:
    """One exact source-unit profile vertex and its outgoing segment."""

    x_source_units: int
    y_source_units: int
    is_arc: bool
    center_x_source_units: int = 0
    center_y_source_units: int = 0
    clockwise: bool = False
    sweep_degrees_e12: int = 0


@dataclass(frozen=True)
class ResolvedProfileContourInput:
    """One authoritative profile contour retaining its existing source object."""

    id: str
    operation: ProfileOperation
    source_object: object
    vertices: tuple[ResolvedProfileVertex, ...]


def stored_winning_value(value: _ValueT) -> ResolvedWinningValue[_ValueT]:
    """Record a direct stored value as the selected manufacturing evidence."""

    return ResolvedWinningValue(
        selected_value=value,
        selected_from="stored",
        stored_value=value,
    )


_COPPER_CLEARANCE_OBJECT_KINDS = frozenset(
    {
        "Arc",
        "Track",
        "SMDPad",
        "THPad",
        "Via",
        "Fill",
        "Poly",
        "Region",
        "Text",
        "Hole",
    }
)
_BOARD_OUTLINE_SUBJECT_OBJECT_KINDS = _COPPER_CLEARANCE_OBJECT_KINDS - {"Hole"}
_BOARD_OUTLINE_EDGE_OBJECT_KINDS = frozenset(
    {
        "OutlineEdge",
        "CavityEdge",
        "CutoutEdge",
        "SplitBarrier",
        "SplitBarrior",
        "SplitContinuation",
    }
)
_ALL_CLEARANCE_OBJECT_KINDS: tuple[str, ...] = (
    "Arc",
    "Track",
    "SMDPad",
    "THPad",
    "Via",
    "Fill",
    "Poly",
    "Region",
    "Text",
    "Hole",
    "OutlineEdge",
    "CavityEdge",
    "CutoutEdge",
    "SplitBarrior",
    "SplitContinuation",
)
_DEFAULT_CLEARANCE_SOURCE_UNITS = 100_000
_DEFAULT_PLANE_CLEARANCE_SOURCE_UNITS = 200_000
_DEFAULT_CONNECT_EXPANSION_SOURCE_UNITS = 200_000
_DEFAULT_CONNECT_WIDTH_SOURCE_UNITS = 100_000
_DEFAULT_CONNECT_AIR_GAP_SOURCE_UNITS = 100_000
_DEFAULT_CONNECT_ENTRIES = 4
_DEFAULT_POLYGON_RELIEF_ANGLE: PolygonReliefAngleDegrees = 90


def _clearance_generic_source_units(
    rule: AltiumClearanceRule,
    rule_ref: str,
) -> int:
    generic = _optional_clearance_rule_length_source_units(
        rule.generic_clearance, rule_ref, "GENERICCLEARANCE"
    )
    if generic is not None:
        return generic
    gap = _optional_clearance_rule_length_source_units(rule.gap, rule_ref, "GAP")
    if gap is not None:
        return gap
    return _DEFAULT_CLEARANCE_SOURCE_UNITS


def _plane_clearance_source_units(
    clearance_text: str,
    rule_ref: str,
) -> int:
    parsed = _optional_rule_length_source_units(clearance_text, rule_ref, "CLEARANCE")
    return _DEFAULT_PLANE_CLEARANCE_SOURCE_UNITS if parsed is None else parsed


def _clearance_object_pairs(
    rule: AltiumClearanceRule,
    rule_ref: str,
    rule_kind: ClearanceRuleKind,
) -> tuple[ResolvedClearancePairAuthority, ...]:
    zero_object = (
        "SplitContinuation" if rule_kind == "board_outline_clearance" else "Hole"
    )
    pairs_map: dict[tuple[str, str], ResolvedClearancePairAuthority] = {}

    def _zero_pairs_of(target: str) -> None:
        for other in _ALL_CLEARANCE_OBJECT_KINDS:
            a, b = (target, other) if target <= other else (other, target)
            pairs_map[(a, b)] = ResolvedClearancePairAuthority(
                raw_object_a_kind=f"ClearanceObj_{a}",
                raw_object_b_kind=f"ClearanceObj_{b}",
                object_a_kind=a,
                object_b_kind=b,
                clearance_source_units=0,
            )

    has_generic = bool(str(rule.generic_clearance or "").strip()) or bool(
        str(rule.gap or "").strip()
    )
    if not has_generic:
        _zero_pairs_of(zero_object)

    if rule.raw_record_payload:
        saved_keys = {
            part.split(b"=", 1)[0].strip().upper().decode("latin1")
            for part in rule.raw_record_payload.split(b"|")
            if b"=" in part
        }
    else:
        saved_keys = set(rule.raw_record or {})
    raw_table = str(rule.object_clearances_raw or "")
    has_object_clearances_key = "OBJECTCLEARANCES" in saved_keys
    if has_object_clearances_key or raw_table:
        pairs_map.clear()
        seen: set[tuple[str, str]] = set()
        for token in raw_table.split(";"):
            if not token:
                continue
            if token.count(":") != 1:
                raise PcbResolvedInputError(
                    "unsupported_rule_value",
                    f"{rule_ref} OBJECTCLEARANCES has malformed entry {token!r}",
                )
            raw_key, raw_value = token.split(":", 1)
            if raw_key.count("-") != 1:
                raise PcbResolvedInputError(
                    "unsupported_rule_value",
                    f"{rule_ref} OBJECTCLEARANCES has malformed pair {raw_key!r}",
                )
            raw_a, raw_b = raw_key.split("-", 1)
            object_a = _clearance_object_kind(raw_a, rule_ref)
            object_b = _clearance_object_kind(raw_b, rule_ref)
            _validate_clearance_pair_kinds(object_a, object_b, rule_ref, rule_kind)
            canonical_pair = (
                (object_a, object_b) if object_a <= object_b else (object_b, object_a)
            )
            if canonical_pair in seen:
                raise PcbResolvedInputError(
                    "corrupt_identity",
                    f"{rule_ref} OBJECTCLEARANCES repeats pair {canonical_pair!r}",
                )
            seen.add(canonical_pair)
            pairs_map[canonical_pair] = ResolvedClearancePairAuthority(
                raw_object_a_kind=raw_a,
                raw_object_b_kind=raw_b,
                object_a_kind=object_a,
                object_b_kind=object_b,
                clearance_source_units=_rule_nonnegative_int(
                    raw_value,
                    rule_ref,
                    f"OBJECTCLEARANCES[{raw_key}]",
                ),
            )

    saved_pad_to_pad = "IGNOREPADTOPADCLEARANCEINFOOTPRINT" in saved_keys
    if not saved_pad_to_pad and rule_kind == "clearance":
        _zero_pairs_of(zero_object)

    return tuple(pairs_map.values())


def _clearance_object_kind(value: str, rule_ref: str) -> str:
    prefix = "ClearanceObj_"
    if not value.startswith(prefix) or len(value) == len(prefix):
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{rule_ref} has unsupported clearance object kind {value!r}",
        )
    return value[len(prefix) :]


def _validate_clearance_pair_kinds(
    object_a: str,
    object_b: str,
    rule_ref: str,
    rule_kind: ClearanceRuleKind,
) -> None:
    if rule_kind == "clearance":
        valid = (
            object_a in _COPPER_CLEARANCE_OBJECT_KINDS
            and object_b in _COPPER_CLEARANCE_OBJECT_KINDS
        )
    else:
        valid = (
            object_a in _BOARD_OUTLINE_SUBJECT_OBJECT_KINDS
            and object_b in _BOARD_OUTLINE_EDGE_OBJECT_KINDS
        ) or (
            object_b in _BOARD_OUTLINE_SUBJECT_OBJECT_KINDS
            and object_a in _BOARD_OUTLINE_EDGE_OBJECT_KINDS
        )
    if not valid:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{rule_ref} has unsupported {rule_kind} pair {(object_a, object_b)!r}",
        )


def _plane_connect_settings(
    rule: AltiumPlaneConnectRule,
    rule_ref: str,
) -> tuple[ResolvedPlaneConnectSettingsAuthority, ...]:
    unknown_kinds = sorted(set(rule.connect_settings) - {"DEFAULT", "PAD", "VIA"})
    if unknown_kinds:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{rule_ref} has unsupported plane-connect settings blocks {unknown_kinds!r}",
        )
    base = ResolvedPlaneConnectSettingsAuthority(
        primitive_kind="default",
        connect_style="relief",
        relief_air_gap_source_units=_DEFAULT_CONNECT_AIR_GAP_SOURCE_UNITS,
        relief_conductor_width_source_units=_DEFAULT_CONNECT_WIDTH_SOURCE_UNITS,
        relief_entries=_DEFAULT_CONNECT_ENTRIES,
        relief_expansion_source_units=_DEFAULT_CONNECT_EXPANSION_SOURCE_UNITS,
    )
    default_raw = rule.connect_settings.get("DEFAULT")
    shared = (
        _overlay_plane_connect_block(base, default_raw, "default", rule_ref)
        if default_raw is not None
        else base
    )
    resolved: list[ResolvedPlaneConnectSettingsAuthority] = [shared]
    plane_kinds: tuple[tuple[str, PlaneConnectPrimitiveKind], ...] = (
        ("PAD", "pad"),
        ("VIA", "via"),
    )
    for raw_kind, kind in plane_kinds:
        specific = rule.connect_settings.get(raw_kind)
        if specific is not None:
            resolved.append(
                _overlay_plane_connect_block(shared, specific, kind, rule_ref)
            )
        else:
            resolved.append(
                ResolvedPlaneConnectSettingsAuthority(
                    primitive_kind=kind,
                    connect_style=shared.connect_style,
                    relief_air_gap_source_units=shared.relief_air_gap_source_units,
                    relief_conductor_width_source_units=shared.relief_conductor_width_source_units,
                    relief_entries=shared.relief_entries,
                    relief_expansion_source_units=shared.relief_expansion_source_units,
                )
            )
    return tuple(resolved)


def _overlay_plane_connect_block(
    base: ResolvedPlaneConnectSettingsAuthority,
    settings: AltiumConnectStyleSettings,
    kind: PlaneConnectPrimitiveKind,
    rule_ref: str,
) -> ResolvedPlaneConnectSettingsAuthority:
    parsed = _plane_connect_settings_block(settings, kind, rule_ref)
    return ResolvedPlaneConnectSettingsAuthority(
        primitive_kind=kind,
        connect_style=(
            parsed.connect_style
            if parsed.connect_style is not None
            else base.connect_style
        ),
        relief_air_gap_source_units=(
            parsed.relief_air_gap_source_units
            if parsed.relief_air_gap_source_units is not None
            else base.relief_air_gap_source_units
        ),
        relief_conductor_width_source_units=(
            parsed.relief_conductor_width_source_units
            if parsed.relief_conductor_width_source_units is not None
            else base.relief_conductor_width_source_units
        ),
        relief_entries=(
            parsed.relief_entries
            if parsed.relief_entries is not None
            else base.relief_entries
        ),
        relief_expansion_source_units=(
            parsed.relief_expansion_source_units
            if parsed.relief_expansion_source_units is not None
            else base.relief_expansion_source_units
        ),
    )


def _plane_connect_settings_block(
    settings: AltiumConnectStyleSettings,
    kind: PlaneConnectPrimitiveKind,
    rule_ref: str,
) -> ResolvedPlaneConnectSettingsAuthority:
    prefix = kind.upper()
    return ResolvedPlaneConnectSettingsAuthority(
        primitive_kind=kind,
        connect_style=_optional_plane_connect_style(
            settings.connect_style,
            rule_ref,
            f"{prefix}.PLANECONNECTSTYLE",
        ),
        relief_air_gap_source_units=_optional_rule_length_source_units(
            settings.relief_air_gap,
            rule_ref,
            f"{prefix}.RELIEFAIRGAP",
        ),
        relief_conductor_width_source_units=_optional_rule_length_source_units(
            settings.relief_conductor_width,
            rule_ref,
            f"{prefix}.RELIEFCONDUCTORWIDTH",
        ),
        relief_entries=_optional_rule_nonnegative_int(
            settings.relief_entries,
            rule_ref,
            f"{prefix}.RELIEFENTRIES",
        ),
        relief_expansion_source_units=_optional_rule_length_source_units(
            settings.relief_expansion,
            rule_ref,
            f"{prefix}.RELIEFEXPANSION",
        ),
    )


def _polygon_connect_settings(
    rule: AltiumPolygonConnectRule,
    rule_ref: str,
) -> tuple[ResolvedPolygonConnectSettingsAuthority, ...]:
    unknown_kinds = sorted(
        set(rule.connect_settings) - {"DEFAULT", "THPAD", "SMDPAD", "VIA"}
    )
    if unknown_kinds:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{rule_ref} has unsupported polygon-connect settings blocks {unknown_kinds!r}",
        )
    base = ResolvedPolygonConnectSettingsAuthority(
        primitive_kind="default",
        connect_style="relief",
        air_gap_source_units=_DEFAULT_CONNECT_AIR_GAP_SOURCE_UNITS,
        relief_angle_degrees=_DEFAULT_POLYGON_RELIEF_ANGLE,
        relief_conductor_width_source_units=_DEFAULT_CONNECT_WIDTH_SOURCE_UNITS,
        relief_entries=_DEFAULT_CONNECT_ENTRIES,
    )
    default_raw = rule.connect_settings.get("DEFAULT")
    shared = (
        _overlay_polygon_connect_block(base, default_raw, "default", rule_ref)
        if default_raw is not None
        else base
    )
    resolved: list[ResolvedPolygonConnectSettingsAuthority] = [shared]
    polygon_kinds: tuple[tuple[str, PolygonConnectPrimitiveKind], ...] = (
        ("THPAD", "th_pad"),
        ("SMDPAD", "smd_pad"),
        ("VIA", "via"),
    )
    for raw_kind, kind in polygon_kinds:
        specific = rule.connect_settings.get(raw_kind)
        if specific is not None:
            resolved.append(
                _overlay_polygon_connect_block(shared, specific, kind, rule_ref)
            )
        else:
            resolved.append(
                ResolvedPolygonConnectSettingsAuthority(
                    primitive_kind=kind,
                    connect_style=shared.connect_style,
                    air_gap_source_units=shared.air_gap_source_units,
                    relief_angle_degrees=shared.relief_angle_degrees,
                    relief_conductor_width_source_units=shared.relief_conductor_width_source_units,
                    relief_entries=shared.relief_entries,
                )
            )
    return tuple(resolved)


def _overlay_polygon_connect_block(
    base: ResolvedPolygonConnectSettingsAuthority,
    settings: AltiumConnectStyleSettings,
    kind: PolygonConnectPrimitiveKind,
    rule_ref: str,
) -> ResolvedPolygonConnectSettingsAuthority:
    parsed = _polygon_connect_settings_block(settings, kind, rule_ref)
    return ResolvedPolygonConnectSettingsAuthority(
        primitive_kind=kind,
        connect_style=(
            parsed.connect_style
            if parsed.connect_style is not None
            else base.connect_style
        ),
        air_gap_source_units=(
            parsed.air_gap_source_units
            if parsed.air_gap_source_units is not None
            else base.air_gap_source_units
        ),
        relief_angle_degrees=(
            parsed.relief_angle_degrees
            if parsed.relief_angle_degrees is not None
            else base.relief_angle_degrees
        ),
        relief_conductor_width_source_units=(
            parsed.relief_conductor_width_source_units
            if parsed.relief_conductor_width_source_units is not None
            else base.relief_conductor_width_source_units
        ),
        relief_entries=(
            parsed.relief_entries
            if parsed.relief_entries is not None
            else base.relief_entries
        ),
    )


def _polygon_connect_settings_block(
    settings: AltiumConnectStyleSettings,
    kind: PolygonConnectPrimitiveKind,
    rule_ref: str,
) -> ResolvedPolygonConnectSettingsAuthority:
    prefix = kind.upper()
    return ResolvedPolygonConnectSettingsAuthority(
        primitive_kind=kind,
        connect_style=_optional_plane_connect_style(
            settings.connect_style,
            rule_ref,
            f"{prefix}.CONNECTSTYLE",
        ),
        air_gap_source_units=_optional_clearance_rule_length_source_units(
            settings.air_gap_width,
            rule_ref,
            f"{prefix}.AIRGAPWIDTH",
        ),
        relief_angle_degrees=_optional_polygon_relief_angle_degrees(
            settings.relief_angle,
            rule_ref,
            f"{prefix}.POLYGONRELIEFANGLE",
        ),
        relief_conductor_width_source_units=(
            _optional_clearance_rule_length_source_units(
                settings.relief_conductor_width,
                rule_ref,
                f"{prefix}.RELIEFCONDUCTORWIDTH",
            )
        ),
        relief_entries=_optional_rule_nonnegative_int32(
            settings.relief_entries,
            rule_ref,
            f"{prefix}.RELIEFENTRIES",
        ),
    )


def _optional_polygon_relief_angle_degrees(
    value: str,
    affected_ref: str,
    field_name: str,
) -> PolygonReliefAngleDegrees | None:
    normalized = "".join(str(value).strip().casefold().split())
    if not normalized:
        return None
    aliases: dict[str, PolygonReliefAngleDegrees] = {
        "0": 0,
        "0angle": 0,
        "epolygonreliefangle_0": 0,
        "45": 45,
        "45angle": 45,
        "epolygonreliefangle_45": 45,
        "90": 90,
        "90angle": 90,
        "epolygonreliefangle_90": 90,
        "135": 135,
        "135angle": 135,
        "epolygonreliefangle_135": 135,
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} has unsupported angle {value!r}",
        ) from exc


def _optional_rule_length_source_units(
    value: str,
    affected_ref: str,
    field_name: str,
) -> int | None:
    if not str(value).strip():
        return None
    return _rule_length_source_units(value, affected_ref, field_name)


def _optional_rule_nonnegative_int(
    value: str,
    affected_ref: str,
    field_name: str,
) -> int | None:
    text = str(value).strip()
    if not text:
        return None
    try:
        result = int(text)
    except ValueError as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not an integer",
        ) from exc
    if result < 0 or result > _MAX_INT64:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is outside the nonnegative int64 range",
        )
    return result


def _optional_rule_nonnegative_int32(
    value: str,
    affected_ref: str,
    field_name: str,
) -> int | None:
    result = _optional_rule_nonnegative_int(value, affected_ref, field_name)
    if result is not None and result > 0x7FFFFFFF:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is outside the nonnegative int32 range",
        )
    return result


def _optional_plane_connect_style(
    value: str,
    affected_ref: str,
    field_name: str,
) -> PlaneConnectStyle | None:
    normalized = "".join(str(value).strip().casefold().split())
    if not normalized:
        return None
    aliases: dict[str, PlaneConnectStyle] = {
        "direct": "direct",
        "directconnect": "direct",
        "directconnecttoplane": "direct",
        "edirectconnecttoplane": "direct",
        "relief": "relief",
        "reliefconnect": "relief",
        "reliefconnecttoplane": "relief",
        "ereliefconnecttoplane": "relief",
        "noconnect": "no_connect",
        "enoconnect": "no_connect",
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} has unsupported style {value!r}",
        ) from exc


def resolve_profile_contours(
    pcbdoc: AltiumPcbDoc,
) -> tuple[ResolvedProfileContourInput, ...]:
    """Resolve the authoritative board outline and cutouts without materializing."""

    board = pcbdoc.board
    outline = board.outline if board is not None else None
    if board is None or outline is None or not outline.vertices:
        return ()
    contours = [
        ResolvedProfileContourInput(
            id="input.profile.outer",
            operation="outer",
            source_object=board,
            vertices=_resolved_outline_vertices(
                _outline_as_altium_reads_it(outline.vertices, board.raw_record),
                "input.profile.outer",
            ),
        )
    ]
    for ordinal, (region, vertices) in enumerate(_authoritative_cutouts(pcbdoc)):
        input_id = f"input.profile.cutout.{ordinal}"
        contours.append(
            ResolvedProfileContourInput(
                id=input_id,
                operation="cutout",
                source_object=region,
                vertices=_resolved_profile_vertices(vertices, input_id),
            )
        )
    return tuple(contours)


def outline_encloses_nothing(pcbdoc: AltiumPcbDoc) -> bool:
    """Whether the board saves no outline, or one that encloses nothing as
    a line does: no arc, and its vertices at two distinct points, or at one
    point in two rows or more. Altium then takes the rectangle of the
    board's extent as its profile (the Fab view's extent profile). An
    outline of one vertex is not one: Altium draws a 10 mil square there
    (the Board6 outline record notes)."""

    board = pcbdoc.board
    outline = board.outline if board is not None else None
    if board is None or outline is None or not outline.vertices:
        return True
    vertices = outline.vertices
    if any(vertex.is_arc for vertex in vertices):
        return False
    distinct = len({(vertex.x_mils, vertex.y_mils) for vertex in vertices})
    return distinct == 2 or (distinct == 1 and len(vertices) > 1)


def _authoritative_cutouts(
    pcbdoc: AltiumPcbDoc,
) -> tuple[tuple[object, list[BoardOutlineVertex]], ...]:
    rows = _cutout_rows(pcbdoc, _cutout_regions(pcbdoc))
    return tuple(row for row in rows if not _cuts_nothing(row[1]))


def degenerate_profile_cutouts(pcbdoc: AltiumPcbDoc) -> tuple[object, ...]:
    """Board cutout regions the profile skips because they have no area."""

    rows = _cutout_rows(pcbdoc, _cutout_regions(pcbdoc))
    return tuple(region for region, vertices in rows if _cuts_nothing(vertices))


def _cutout_regions(pcbdoc: AltiumPcbDoc) -> tuple[object, ...]:
    shapebased = tuple(pcbdoc.shapebased_regions)
    if _cutout_rows(pcbdoc, shapebased):
        return shapebased
    return tuple(pcbdoc.regions)


def _cuts_nothing(vertices: list[BoardOutlineVertex]) -> bool:
    """Straight edges through fewer than three distinct points enclose no
    area; Altium's output cuts nothing for such a cutout. So too for one
    whose arcs all add nothing as drawn (``_closed_arcs_as_drawn``)."""

    if any(vertex.is_arc for vertex in vertices):
        return _arcs_add_nothing(vertices)
    return len({(vertex.x_mils, vertex.y_mils) for vertex in vertices}) < 3


def _arcs_add_nothing(vertices: list[BoardOutlineVertex]) -> bool:
    """Whether a cutout with arcs draws as straight edges through fewer than
    three distinct points: each arc's next vertex at its own point, with
    less than a half turn."""

    try:
        resolved = _resolved_profile_vertices(vertices, "input.profile.cutout")
    except PcbResolvedInputError:
        return False  # the profile reports it
    if any(vertex.is_arc for vertex in resolved):
        return False
    return len({(v.x_source_units, v.y_source_units) for v in resolved}) < 3


def _cutout_rows(
    pcbdoc: AltiumPcbDoc,
    regions: tuple[object, ...],
) -> tuple[tuple[object, list[BoardOutlineVertex]], ...]:
    rows: list[tuple[object, list[BoardOutlineVertex]]] = []
    for region in regions:
        if not pcbdoc._is_board_cutout_region(region):
            continue
        vertices = pcbdoc._region_cutout_vertices(region)
        if vertices:
            rows.append((region, vertices))
    return tuple(rows)


def _resolved_profile_vertices(
    vertices: list[BoardOutlineVertex],
    affected_ref: str,
) -> tuple[ResolvedProfileVertex, ...]:
    if not vertices:
        raise PcbResolvedInputError(
            "unsupported_geometry", f"{affected_ref} has no vertices"
        )
    vertices = _without_closing_copy(vertices)
    if len(vertices) == 1 and not vertices[0].is_arc:
        raise PcbResolvedInputError(
            "unsupported_geometry",
            f"{affected_ref} has one non-circular vertex",
        )
    resolved: list[ResolvedProfileVertex] = []
    for index, vertex in enumerate(vertices):
        end_vertex = vertices[(index + 1) % len(vertices)]
        if not vertex.is_arc:
            resolved.append(
                ResolvedProfileVertex(
                    x_source_units=_mils_to_source_units(vertex.x_mils, affected_ref),
                    y_source_units=_mils_to_source_units(vertex.y_mils, affected_ref),
                    is_arc=False,
                )
            )
            continue
        clockwise, sweep = resolve_outline_arc_segment(vertex, end_vertex)
        sweep_e12 = int(
            (Decimal(str(sweep)) * _ARC_SWEEP_SCALE).quantize(
                Decimal(1), rounding=ROUND_HALF_EVEN
            )
        )
        if not 0 < sweep_e12 <= 360 * _ARC_SWEEP_SCALE:
            raise PcbResolvedInputError(
                "unsupported_geometry", f"{affected_ref} has an invalid arc sweep"
            )
        resolved.append(
            ResolvedProfileVertex(
                x_source_units=_mils_to_source_units(vertex.x_mils, affected_ref),
                y_source_units=_mils_to_source_units(vertex.y_mils, affected_ref),
                is_arc=True,
                center_x_source_units=_mils_to_source_units(
                    vertex.center_x_mils, affected_ref
                ),
                center_y_source_units=_mils_to_source_units(
                    vertex.center_y_mils, affected_ref
                ),
                clockwise=clockwise,
                sweep_degrees_e12=sweep_e12,
            )
        )
    return tuple(_without_zero_length_edges(_closed_arcs_as_drawn(resolved)))


def _outline_as_altium_reads_it(
    outline: list[BoardOutlineVertex],
    record: Mapping[str, object] | None,
) -> list[BoardOutlineVertex]:
    """
    The outline's saved rows less the last: Altium's reader takes the last row as the
    closing copy of the first, whatever it holds (a stray row after a circle's arcs, or
    its centre after its two halves, is drawn by neither of Altium's outputs). The
    reader leaves out a last row that repeats the first, and one it kept is left out
    here.
    """

    vertices = list(outline)
    record = record or {}
    rows = 0
    while f"VX{rows}" in record and f"VY{rows}" in record:
        rows += 1
    if rows < 2 or len(vertices) != rows:
        return vertices
    last = vertices[-1]
    saved = (_saved_mils(record[f"VX{rows - 1}"]), _saved_mils(record[f"VY{rows - 1}"]))
    if None in saved or not (
        abs(last.x_mils - cast(float, saved[0])) <= _ROW_MATCH_MILS
        and abs(last.y_mils - cast(float, saved[1])) <= _ROW_MATCH_MILS
    ):
        return vertices
    return vertices[:-1]


# One internal unit: the outline was read from these rows.
_ROW_MATCH_MILS = 0.0001


def _saved_mils(value: object) -> float | None:
    text = str(value).strip().lower().removesuffix("mil")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _resolved_outline_vertices(
    vertices: list[BoardOutlineVertex],
    affected_ref: str,
) -> tuple[ResolvedProfileVertex, ...]:
    """
    The outer outline as Altium's Gerber and IPC-2581 draw it:

    - every vertex stands where it is saved;
    - an arc runs from its vertex to the next vertex about its saved centre;
      its saved angles pick only the direction: clockwise when the vertex is
      farther from the start-angle point than from the end-angle point
      (Altium's clockwise-arc test);
    - an arc whose next vertex is at its own point, within the 200 nm arc
      budget, is a whole circle, drawn as two half turns back to its vertex
      (a next vertex one internal unit away too, which Altium's Gerber
      writes as a whole circle);
    - an arc of no radius, or whose saved radius and angles span no more
      than the 200 nm arc budget, is drawn as a straight line from its vertex
      (such as a 0.0011 degree arc);
    - an arc whose next vertex is off its circle is drawn on its start radius
      as far as that vertex's angle, then a straight line joins the vertex,
      as the Rust view draws it (Altium's Gerber writes such arcs with two
      radii).
    """

    if not vertices:
        raise PcbResolvedInputError(
            "unsupported_geometry", f"{affected_ref} has no vertices"
        )
    if len(vertices) == 1:
        if not vertices[0].is_arc:
            _raise_one_point_outline(affected_ref)
        return _resolved_profile_vertices(vertices, affected_ref)
    points = [
        (
            _mils_to_source_units(vertex.x_mils, affected_ref),
            _mils_to_source_units(vertex.y_mils, affected_ref),
        )
        for vertex in vertices
    ]
    resolved: list[ResolvedProfileVertex] = []
    for index, vertex in enumerate(vertices):
        here = points[index]
        following = vertices[(index + 1) % len(vertices)]
        arc = _outline_arc(vertex, here, points[(index + 1) % len(points)], following)
        if arc is None:
            resolved.append(
                ResolvedProfileVertex(
                    x_source_units=here[0], y_source_units=here[1], is_arc=False
                )
            )
            continue
        center, clockwise, sweep_e12 = arc
        if sweep_e12 < 360 * _ARC_SWEEP_SCALE:
            resolved.append(
                ResolvedProfileVertex(
                    x_source_units=here[0],
                    y_source_units=here[1],
                    is_arc=True,
                    center_x_source_units=center[0],
                    center_y_source_units=center[1],
                    clockwise=clockwise,
                    sweep_degrees_e12=sweep_e12,
                )
            )
            end = _arc_end_on_start_radius(
                here, center, points[(index + 1) % len(points)]
            )
            if (
                Decimal(math.dist(end, points[(index + 1) % len(points)]))
                > _PROFILE_ARC_BUDGET_SOURCE_UNITS
            ):
                resolved.append(
                    ResolvedProfileVertex(
                        x_source_units=end[0], y_source_units=end[1], is_arc=False
                    )
                )
            continue
        opposite = (2 * center[0] - here[0], 2 * center[1] - here[1])
        for start in (here, opposite):
            resolved.append(
                ResolvedProfileVertex(
                    x_source_units=start[0],
                    y_source_units=start[1],
                    is_arc=True,
                    center_x_source_units=center[0],
                    center_y_source_units=center[1],
                    clockwise=clockwise,
                    sweep_degrees_e12=180 * _ARC_SWEEP_SCALE,
                )
            )
        resolved.append(
            ResolvedProfileVertex(
                x_source_units=here[0], y_source_units=here[1], is_arc=False
            )
        )
    kept = _without_zero_length_edges(resolved)
    if len(kept) == 1 and not kept[0].is_arc:
        # Rows that all repeat one point are the outline of one point.
        _raise_one_point_outline(affected_ref)
    return tuple(kept)


def _raise_one_point_outline(affected_ref: str) -> None:
    """An outer outline of one point draws no profile, with
    ``profile_missing``, as the Rust view reports it: Altium draws a 10 mil
    square there, which is no board edge (the Board6 outline record notes,
    "A board whose outline saves a single point")."""

    raise PcbResolvedInputError(
        "profile_missing",
        f"{affected_ref} is one point; no profile is drawn (Altium draws a "
        "10 mil square there, no board edge)",
    )


# The Fab view's 200 nm arc ingress budget, in source units (2.54 nm each).
_PROFILE_ARC_BUDGET_SOURCE_UNITS = Decimal(200) / Decimal("2.54")


def _outline_arc(
    vertex: BoardOutlineVertex,
    here: tuple[int, int],
    following: tuple[int, int],
    following_vertex: BoardOutlineVertex,
) -> tuple[tuple[int, int], bool, int] | None:
    """An outline arc's centre, direction and sweep from its vertex to the
    next one, in source units; None when it draws as a straight line."""

    if not vertex.is_arc:
        return None
    center = (
        _mils_to_source_units(vertex.center_x_mils, "outline"),
        _mils_to_source_units(vertex.center_y_mils, "outline"),
    )
    if here == center:
        return None
    start_angle, end_angle = vertex.start_angle_deg, vertex.end_angle_deg
    if (
        start_angle is None
        or end_angle is None
        or not (math.isfinite(start_angle) and math.isfinite(end_angle))
    ):
        # Angles that are not numbers cannot pick the direction.
        clockwise, sweep = resolve_outline_arc_segment(vertex, following_vertex)
        sweep_e12 = _sweep_e12(sweep)
        if not 0 < sweep_e12 <= 360 * _ARC_SWEEP_SCALE:
            return None
        return center, clockwise, sweep_e12
    radius = vertex.radius_mils
    span = (end_angle - start_angle) % 360.0
    if span <= 0.0:
        span = 360.0
    length = Decimal(repr(max(radius, 0.0) * math.radians(span))) * 10_000
    if length <= _PROFILE_ARC_BUDGET_SOURCE_UNITS:
        return None

    def at(degrees: float) -> tuple[int, int]:
        radians = math.radians(degrees)
        return (
            _rounded_source_units(
                Decimal(repr(vertex.center_x_mils + radius * math.cos(radians)))
            ),
            _rounded_source_units(
                Decimal(repr(vertex.center_y_mils + radius * math.sin(radians)))
            ),
        )

    clockwise = math.dist(here, at(start_angle)) > math.dist(here, at(end_angle))
    if Decimal(math.dist(here, following)) <= _PROFILE_ARC_BUDGET_SOURCE_UNITS:
        return center, clockwise, 360 * _ARC_SWEEP_SCALE
    first = math.atan2(here[1] - center[1], here[0] - center[0])
    last = math.atan2(following[1] - center[1], following[0] - center[0])
    turn = (first - last) if clockwise else (last - first)
    sweep_e12 = _sweep_e12(math.degrees(turn % math.tau))
    if not 0 < sweep_e12 <= 360 * _ARC_SWEEP_SCALE:
        return None
    return center, clockwise, sweep_e12


def _arc_end_on_start_radius(
    here: tuple[int, int], center: tuple[int, int], following: tuple[int, int]
) -> tuple[int, int]:
    """Where an arc from `here` about `center` ends at the angle of
    `following`, on its start radius, in source units."""

    radius = math.dist(here, center)
    angle = math.atan2(following[1] - center[1], following[0] - center[0])
    return (
        round(center[0] + radius * math.cos(angle)),
        round(center[1] + radius * math.sin(angle)),
    )


def _sweep_e12(degrees: float) -> int:
    return int(
        (Decimal(repr(degrees)) * _ARC_SWEEP_SCALE).quantize(
            Decimal(1), rounding=ROUND_HALF_EVEN
        )
    )


def _closed_arcs_as_drawn(
    resolved: list[ResolvedProfileVertex],
) -> list[ResolvedProfileVertex]:
    """The vertices with each arc whose next vertex is at its own point
    drawn as Altium draws a region's arc: by its saved sweep about its saved
    centre, from its vertex to where that sweep ends, then a straight edge
    back to the next vertex (the Regions6 record notes, "Contours the Fab
    views draw as saved"). An arc whose end rounds onto its vertex adds
    nothing, a straight vertex the zero-length pass drops. A contour of one
    arc vertex is a whole circle already."""

    if len(resolved) < 2:
        return resolved
    out: list[ResolvedProfileVertex] = []
    for index, vertex in enumerate(resolved):
        following = resolved[(index + 1) % len(resolved)]
        if (
            not vertex.is_arc
            or not _same_point(vertex, following)
            or vertex.sweep_degrees_e12 >= 360 * _ARC_SWEEP_SCALE
        ):
            out.append(vertex)
            continue
        here = (vertex.x_source_units, vertex.y_source_units)
        center = (vertex.center_x_source_units, vertex.center_y_source_units)
        turn = math.radians(vertex.sweep_degrees_e12 / _ARC_SWEEP_SCALE)
        turn = -turn if vertex.clockwise else turn
        dx, dy = here[0] - center[0], here[1] - center[1]
        end = (
            round(center[0] + dx * math.cos(turn) - dy * math.sin(turn)),
            round(center[1] + dx * math.sin(turn) + dy * math.cos(turn)),
        )
        if end == here:
            out.append(
                ResolvedProfileVertex(
                    x_source_units=here[0], y_source_units=here[1], is_arc=False
                )
            )
            continue
        out.append(vertex)
        out.append(
            ResolvedProfileVertex(
                x_source_units=end[0], y_source_units=end[1], is_arc=False
            )
        )
    return out


def _without_closing_copy(
    vertices: list[BoardOutlineVertex],
) -> list[BoardOutlineVertex]:
    """A cutout's vertices without a last one that repeats the first, arc and
    all: a closing copy, whose arc Altium does not draw a second time."""

    if len(vertices) > 1 and vertices[-1] == vertices[0]:
        return vertices[:-1]
    return vertices


def _without_zero_length_edges(
    resolved: list[ResolvedProfileVertex],
) -> list[ResolvedProfileVertex]:
    """The vertices without straight edges of zero length. A repeated vertex,
    often a closing copy of the first, contributes no edge, so dropping it
    leaves the outline unchanged."""

    kept = list(resolved)
    index = 0
    while len(kept) > 1 and index < len(kept):
        vertex, following = kept[index], kept[(index + 1) % len(kept)]
        if not vertex.is_arc and _same_point(vertex, following):
            del kept[index]
        else:
            index += 1
    return kept


def _same_point(first: ResolvedProfileVertex, second: ResolvedProfileVertex) -> bool:
    return (first.x_source_units, first.y_source_units) == (
        second.x_source_units,
        second.y_source_units,
    )


def _mils_to_source_units(value: float, affected_ref: str) -> int:
    del affected_ref
    return _rounded_source_units(Decimal(str(value)))


def _rounded_source_units(mils: Decimal) -> int:
    """Mils on Altium's 0.0001 mil source grid, rounded half to even as
    Altium rounds them."""

    return int((mils * 10_000).to_integral_value(rounding=ROUND_HALF_EVEN))


def _component_position_source_units(
    value: str,
    affected_ref: str,
    field_name: str,
) -> tuple[int, str | None]:
    """A component's saved X or Y in source units, and why it does not read.

    A value that is not a finite mil length reads as 0, with the reason for
    an ``invalid_component_placement`` warning, as the Rust document reads
    it: what Altium's reader gives it is not settled (its length helper
    leaves the value unwritten; the Components6 record notes, "Unreadable
    placement"). Any other reads as saved, with None."""

    text = str(value).strip()
    unreadable = (
        f"{affected_ref} {field_name} is not a finite Altium mil coordinate; it "
        "reads as 0"
    )
    if len(text) < 4 or text[-3:].lower() != "mil":
        return 0, unreadable
    try:
        mils = Decimal(text[:-3].strip())
    except (InvalidOperation, ValueError):
        return 0, unreadable
    if not mils.is_finite():
        return 0, unreadable
    return _rounded_source_units(mils), None


def _component_rotation_degrees(
    value: str, affected_ref: str
) -> tuple[float, str | None]:
    """A component's saved ROTATION in degrees, and why it does not read.

    Altium's reader skips a ROTATION that does not read as a finite number,
    so the component keeps its constructed rotation of 0. Such a value reads
    as 0, with the reason for an ``invalid_component_placement`` warning;
    any other reads as saved, with None."""

    text = str(value).strip() or "0"
    try:
        rotation = float(Decimal(text))
    except (InvalidOperation, ValueError):
        rotation = math.nan
    if not math.isfinite(rotation):
        return 0.0, (
            f"{affected_ref} ROTATION is not a finite decimal angle; it reads "
            "as 0, as Altium reads it"
        )
    return rotation, None


def _component_side(value: str, affected_ref: str) -> tuple[ComponentSide, str | None]:
    """A component's side, and why its LAYER does not read. A LAYER that
    names no side reads as the top side, as the Rust document reads it, with
    the reason for an ``invalid_component_placement`` warning."""

    normalized = str(value).strip().upper()
    if normalized in {"TOP", "TOPLAYER"}:
        return "top", None
    if normalized in {"BOTTOM", "BOTTOMLAYER"}:
        return "bottom", None
    return "top", (
        f"{affected_ref} LAYER does not identify the top or bottom placement "
        "side; it reads as the top side"
    )


def _component_local_to_board_affine(
    x_source_units: int,
    y_source_units: int,
    rotation_degrees: float,
    side: ComponentSide,
) -> PcbDecimalAffine2d:
    rotation = rotation_affine_degrees(rotation_degrees)
    reflected = side == "bottom"
    tx_nm = pcb_internal_to_nm(x_source_units)
    ty_nm = pcb_internal_to_nm(y_source_units)
    if not _MIN_INT64 <= tx_nm <= _MAX_INT64 or not _MIN_INT64 <= ty_nm <= _MAX_INT64:
        raise PcbResolvedInputError(
            "integer_overflow",
            "component placement translation exceeds signed int64 nanometers",
        )
    return PcbDecimalAffine2d(
        type="pcb.manufacturing.affine2d.decimal_e15",
        a_e15=rotation.a_e15,
        b_e15=rotation.b_e15,
        c_e15=-rotation.c_e15 if reflected else rotation.c_e15,
        d_e15=-rotation.d_e15 if reflected else rotation.d_e15,
        tx_nm=tx_nm,
        ty_nm=ty_nm,
        composition_depth=0,
    )


def drawn_arc(arc: AltiumPcbArc) -> tuple[int, float, float]:
    """The radius and the start and end angles an Arc is drawn with.

    Altium reads the saved radius as a signed coordinate and places the ends
    at the centre plus that radius times (cos, sin) of the saved angles, so a
    negative radius draws the arc of its magnitude turned half a turn: both
    angles plus 180 degrees, the sweep unchanged.
    """

    radius = arc.signed_radius
    start, end = float(arc.start_angle), float(arc.end_angle)
    if radius < 0:
        return -radius, start + 180.0, end + 180.0
    return radius, start, end


def _resolved_arc_input(
    arc: AltiumPcbArc,
    *,
    input_id: str,
    source: SourceProvenance,
    layer: ResolvedLayerBinding,
    source_net_ref: str | None,
    component_occurrence_ref: str | None,
) -> ResolvedArcInput:
    radius, start_angle, end_angle = drawn_arc(arc)
    return ResolvedArcInput(
        id=input_id,
        source=source,
        layer=layer,
        source_net_ref=source_net_ref,
        component_occurrence_ref=component_occurrence_ref,
        coordinate_frame="board",
        source_to_board_affine=identity_affine(),
        center_x_source_units=stored_winning_value(arc.center_x),
        center_y_source_units=stored_winning_value(arc.center_y),
        # The drawn radius and angles: a negative saved radius is the arc of
        # its magnitude turned half a turn (``drawn_arc``).
        radius_source_units=stored_winning_value(radius),
        start_angle_degrees=stored_winning_value(start_angle),
        end_angle_degrees=stored_winning_value(end_angle),
        width_source_units=stored_winning_value(arc.width),
        polygon_index=arc.polygon_index,
        is_keepout=arc.is_keepout,
        is_polygon_outline=arc.is_polygon_outline,
    )


@dataclass(frozen=True)
class _SolderMaskRule:
    top_expansion_source_units: int
    bottom_expansion_source_units: int
    from_hole_edge: bool
    # None where the rule saves no tenting (rules saved before rules held it).
    tented_top: bool | None
    tented_bottom: bool | None
    rule_ref: str


@dataclass(frozen=True)
class DifferentialPairFacts:
    """The differential pair of an object's net, None for none, and the
    differential pair classes that hold it, superclasses included."""

    name: str | None
    class_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class XSignalFacts:
    """The xSignal, xSignal class, xNet, and xNet class memberships of a net."""

    xsignal_names: tuple[str, ...] = ()
    xsignal_class_names: tuple[str, ...] = ()
    xnet_names: tuple[str, ...] = ()
    xnet_class_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleClassIndex:
    """The board's classes of one kind (``Classes6``): every name once,
    and each class with its members folded A to Z, None for a superclass
    such as ``All Nets`` or ``All Pads``, which holds every member. Two
    classes of one name are one name to a rule's scope."""

    names: tuple[str, ...]
    classes: tuple[tuple[str, frozenset[str] | None], ...]

    def holding(self, member: str) -> tuple[str, ...]:
        """The names of the classes holding a member, each once."""

        folded = _ascii_fold(member)
        held: dict[str, str] = {}
        for name, members in self.classes:
            if members is None or folded in members:
                held.setdefault(_ascii_fold(name), name)
        return tuple(held.values())


@dataclass(frozen=True)
class RuleObjectOwnership:
    """The net and component records a pad or via belongs to, for rule
    scopes (``InNet``, ``InComponent``, ``HasFootprint``, ``InAnyNet``),
    its net's differential pair (``InDifferentialPairClass``), and the
    board facts its scopes read."""

    net: object | None
    component: object | None
    differential_pair: DifferentialPairFacts | None = None
    # The net classes holding the net and every net class of the board
    # (``InNetClass``), as Rust's rule queries carry them; None when unknown.
    net_classes: tuple[tuple[str, ...], tuple[str, ...]] | None = None
    # The board's pad classes (``InPadClass``) and unit (a bare length);
    # None when unknown.
    pad_classes: RuleClassIndex | None = None
    board_unit: ManufacturingRuleBoardUnit | None = None
    board_origin_mils: tuple[float, float] | None = None
    xsignal: XSignalFacts | None = None


def _manufacturing_rule_query(
    primitive: AltiumPcbPad | AltiumPcbVia,
    *,
    object_kind: Literal["pad", "via"],
    ownership: RuleObjectOwnership | None = None,
) -> ManufacturingRuleQuery:
    """A pad or via as a rule object: its flags, copper layer and location,
    and with ``ownership`` its net and component. A fact left unknown passes
    over a rule whose scope needs it."""

    if object_kind == "pad":
        top_names = (
            "is_assy_test_point_top",
            "is_fab_test_point_top",
            "is_test_fab_top",
            "is_test_top",
        )
        bottom_names = (
            "is_assy_test_point_bottom",
            "is_fab_test_point_bottom",
            "is_test_fab_bottom",
            "is_test_bottom",
        )
    else:
        top_names = ("is_assy_testpoint_top", "is_test_fab_top")
        bottom_names = ("is_assy_testpoint_bottom", "is_test_fab_bottom")
    assy_names = (top_names[0], bottom_names[0])
    net_name, designator, footprint = _ownership_names(ownership)
    pad_classes, pad_class_authority = _pad_classes(
        primitive, object_kind, ownership, designator
    )
    return ManufacturingRuleQuery(
        object_kind=object_kind,
        locked=bool(getattr(primitive, "is_locked", False)),
        testpoint_top=any(bool(getattr(primitive, name, False)) for name in top_names),
        testpoint_bottom=any(
            bool(getattr(primitive, name, False)) for name in bottom_names
        ),
        net_name=net_name,
        in_any_net=None if ownership is None else ownership.net is not None,
        component_ownership_exact=ownership is not None,
        in_component=None if ownership is None else ownership.component is not None,
        component_designator=designator,
        net_class_names=None
        if ownership is None or ownership.net_classes is None
        else ownership.net_classes[0],
        net_class_authority_names=None
        if ownership is None or ownership.net_classes is None
        else ownership.net_classes[1],
        component_footprint=footprint,
        pad_class_names=pad_classes,
        pad_class_authority_names=pad_class_authority,
        copper_layer=_primitive_copper_layer(primitive, object_kind),
        # InRegion* reads a pad's or via's location, in mils.
        location_mils=(primitive.x / 10_000, primitive.y / 10_000),
        board_origin_mils=None if ownership is None else ownership.board_origin_mils,
        pad_plated=_pad_plated(primitive) if object_kind == "pad" else None,
        differential_pair_known=_differential_pair_facts(ownership) is not None,
        differential_pair_name=_differential_pair_name(ownership),
        differential_pair_class_names=_differential_pair_classes(ownership),
        xsignal_known=_xsignal_facts(ownership) is not None,
        xsignal_names=_xsignal_names(ownership),
        xsignal_class_names=_xsignal_classes(ownership),
        xnet_names=_xnet_names(ownership),
        xnet_class_names=_xnet_classes(ownership),
        pad_name=(
            _pad_name(primitive, ownership, designator)
            if object_kind == "pad"
            else None
        ),
        fab_testpoint_top=bool(getattr(primitive, "is_test_fab_top", False)),
        fab_testpoint_bottom=bool(getattr(primitive, "is_test_fab_bottom", False)),
        assy_testpoint_top=bool(getattr(primitive, assy_names[0], False)),
        assy_testpoint_bottom=bool(getattr(primitive, assy_names[1], False)),
        via_diameter_source_units=(
            int(getattr(primitive, "diameter", 0)) if object_kind == "via" else None
        ),
        hole_source_units=int(primitive.hole_size),
        board_unit=_board_unit(ownership),
        layer_position=_primitive_layer_position(primitive, object_kind),
        hole_shape=_primitive_hole_shape(primitive, object_kind),
        pad_designator=(
            _nonblank_text(getattr(primitive, "designator", None))
            if object_kind == "pad"
            else None
        ),
        pad_geometry=(
            _pad_rule_geometry(cast("AltiumPcbPad", primitive))
            if object_kind == "pad"
            else None
        ),
    )


def _board_unit(
    ownership: RuleObjectOwnership | None,
) -> ManufacturingRuleBoardUnit | None:
    return None if ownership is None else ownership.board_unit


def _pad_classes(
    primitive: AltiumPcbPad | AltiumPcbVia,
    object_kind: Literal["pad", "via"],
    ownership: RuleObjectOwnership | None,
    designator: str | None,
) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None]:
    """The pad classes holding a component's pad, whose class member name
    is ``designator-pad``, and every pad class of the board (InPadClass);
    None for both where they are not known: a free pad's member name is
    not traced."""

    if object_kind != "pad" or ownership is None or ownership.component is None:
        return None, None
    index = ownership.pad_classes
    if index is None or designator is None:
        return None, None
    member = f"{designator}-{getattr(primitive, 'designator', '')}"
    return index.holding(member), index.names


def _pad_name(
    primitive: AltiumPcbPad | AltiumPcbVia,
    ownership: RuleObjectOwnership | None,
    designator: str | None,
) -> str | None:
    """A pad's name, as HasPad reads it: '<component>-<designator>', or
    'Free-<designator>' for a free pad."""

    if ownership is None:
        return None
    owner = "Free" if ownership.component is None else designator
    if owner is None:
        return None
    return f"{owner}-{getattr(primitive, 'designator', '')}"


def _pad_plated(primitive: AltiumPcbPad | AltiumPcbVia) -> bool | None:
    """A drilled pad's plating; a pad without a hole is not traced."""

    pad = cast("AltiumPcbPad", primitive)
    return bool(pad.is_plated) if int(pad.hole_size) > 0 else None


def _differential_pair_facts(
    ownership: RuleObjectOwnership | None,
) -> DifferentialPairFacts | None:
    return None if ownership is None else ownership.differential_pair


def _differential_pair_name(ownership: RuleObjectOwnership | None) -> str | None:
    facts = _differential_pair_facts(ownership)
    return None if facts is None else facts.name


def _differential_pair_classes(
    ownership: RuleObjectOwnership | None,
) -> tuple[str, ...]:
    facts = _differential_pair_facts(ownership)
    return () if facts is None else facts.class_names


def _xsignal_facts(ownership: RuleObjectOwnership | None) -> XSignalFacts | None:
    return None if ownership is None else ownership.xsignal


def _xsignal_names(ownership: RuleObjectOwnership | None) -> tuple[str, ...]:
    facts = _xsignal_facts(ownership)
    return () if facts is None else facts.xsignal_names


def _xsignal_classes(ownership: RuleObjectOwnership | None) -> tuple[str, ...]:
    facts = _xsignal_facts(ownership)
    return () if facts is None else facts.xsignal_class_names


def _xnet_names(ownership: RuleObjectOwnership | None) -> tuple[str, ...]:
    facts = _xsignal_facts(ownership)
    return () if facts is None else facts.xnet_names


def _xnet_classes(ownership: RuleObjectOwnership | None) -> tuple[str, ...]:
    facts = _xsignal_facts(ownership)
    return () if facts is None else facts.xnet_class_names


def _ownership_names(
    ownership: RuleObjectOwnership | None,
) -> tuple[str | None, str | None, str | None]:
    if ownership is None:
        return None, None, None
    return (
        _nonblank_text(getattr(ownership.net, "name", None)),
        _nonblank_text(getattr(ownership.component, "designator", None)),
        _nonblank_text(getattr(ownership.component, "footprint", None)),
    )


def _nonblank_text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _primitive_copper_layer(
    primitive: AltiumPcbPad | AltiumPcbVia, object_kind: Literal["pad", "via"]
) -> ManufacturingRuleCopperLayer | None:
    """The kind of a pad's or via's own layer: a via and a through pad are
    on the multi-layer (OnCopper, InPolygon)."""

    if object_kind == "via":
        return "multi_layer"
    pad = cast("AltiumPcbPad", primitive)
    if int(pad.layer) == int(PcbLayer.MULTI_LAYER):
        return "multi_layer"
    try:
        family = pad.layer_state().ref.family
    except ValueError:
        return None
    if family == PcbLayerFamily.SIGNAL:
        return "signal"
    if family == PcbLayerFamily.INTERNAL_PLANE:
        return "plane"
    return "non_copper"


def _layer_id_position(layer_id: int | None) -> ManufacturingRuleLayerPosition | None:
    if layer_id is None:
        return None
    if layer_id == int(PcbLayer.MULTI_LAYER):
        return "multi_layer"
    if layer_id == int(PcbLayer.TOP):
        return "top"
    if layer_id == int(PcbLayer.BOTTOM):
        return "bottom"
    if int(PcbLayer.MID1) <= layer_id <= int(PcbLayer.MID30):
        return "mid"
    if layer_id in {int(PcbLayer.TOP_OVERLAY), int(PcbLayer.BOTTOM_OVERLAY)}:
        return "silkscreen"
    return "other"


def _primitive_layer_position(
    primitive: object, object_kind: str
) -> ManufacturingRuleLayerPosition | None:
    if object_kind == "via":
        return "multi_layer"
    raw = getattr(primitive, "layer", None)
    return _layer_id_position(int(raw) if raw is not None else None)


def _primitive_hole_shape(
    primitive: AltiumPcbPad | AltiumPcbVia, object_kind: Literal["pad", "via"]
) -> ManufacturingRuleHoleShape | None:
    if int(getattr(primitive, "hole_size", 0)) <= 0:
        return None
    if object_kind == "via":
        return "round"
    code = int(getattr(primitive, "hole_shape", 0))
    if code == 1:
        return "square"
    if code == 2:
        return "slot"
    return "round"


_PAD_SHAPE_LABELS: dict[int, str] = {
    int(PadShape.CIRCLE): "Round",
    int(PadShape.RECTANGLE): "Rectangular",
    int(PadShape.OCTAGONAL): "Octagonal",
    int(PadShape.ROUNDED_RECTANGLE): "Rounded Rectangle",
    9: "Rounded Rectangle",
}


def _pad_rule_geometry(pad: AltiumPcbPad) -> ManufacturingRulePadGeometry:
    def _layer_fact(
        shape_code: int, w: int, h: int, lane: int
    ) -> ManufacturingRulePadLayerGeometry:
        name = _PAD_SHAPE_LABELS.get(int(shape_code), "Round")
        corner = (
            int(pad.corner_radius[lane])
            if 0 <= lane < len(pad.corner_radius)
            else 0
        )
        return ManufacturingRulePadLayerGeometry(
            shape_name=name,
            x_source_units=int(w),
            y_source_units=int(h),
            corner_percent=corner,
        )

    top = _layer_fact(pad.top_shape, pad.top_width, pad.top_height, 0)
    bottom = _layer_fact(pad.bot_shape, pad.bot_width, pad.bot_height, 31)
    return ManufacturingRulePadGeometry(
        all_layers=top,
        top_layer=top,
        bottom_layer=bottom,
    )


def _solder_mask_rule(
    winner: AltiumSolderMaskExpansionRule,
    *,
    rule_ref: str,
    affected_ref: str,
) -> _SolderMaskRule:
    top_expansion = _rule_length_source_units(
        winner.top_expansion,
        affected_ref,
        "EXPANSION",
    )
    # Altium's reader copies the top expansion and tenting to the bottom, and
    # reads EXPANSIONBOTTOM and ISTENTINGBOTTOM only after
    # USESEPARATEEXPANSIONS=TRUE, ISTENTINGBOTTOM only beside EXPANSIONBOTTOM
    # (the Rules6 record notes, "Mask expansion rules").
    bottom_expansion = top_expansion
    tented_top = winner.is_tenting_top
    tented_bottom = tented_top
    if winner.use_separate_expansions is True and str(winner.bottom_expansion).strip():
        bottom_expansion = _rule_length_source_units(
            winner.bottom_expansion,
            affected_ref,
            "EXPANSIONBOTTOM",
        )
        if winner.is_tenting_bottom is not None:
            tented_bottom = winner.is_tenting_bottom
    return _SolderMaskRule(
        top_expansion_source_units=top_expansion,
        bottom_expansion_source_units=bottom_expansion,
        from_hole_edge=_rule_bool(
            winner.from_hole_edge, affected_ref, "SOLDERMASKFROMHOLE"
        ),
        tented_top=tented_top,
        tented_bottom=tented_bottom,
        rule_ref=rule_ref,
    )


def _rule_length_source_units(value: str, affected_ref: str, field_name: str) -> int:
    text = str(value).strip()
    if len(text) < 4 or text[-3:].casefold() != "mil":
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not an Altium mil value",
        )
    try:
        mils = Decimal(text[:-3].strip())
    except (InvalidOperation, ValueError) as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not a finite decimal value",
        ) from exc
    if not mils.is_finite():
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not a finite decimal value",
        )
    return _rounded_source_units(mils)


def _rule_nonnegative_int(value: str, affected_ref: str, field_name: str) -> int:
    result = _optional_rule_nonnegative_int(value, affected_ref, field_name)
    if result is None:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is missing",
        )
    if result > 0x7FFFFFFF:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is outside the nonnegative int32 range",
        )
    return result


def _clearance_rule_length_source_units(
    value: str,
    affected_ref: str,
    field_name: str,
) -> int:
    result = _rule_length_source_units(value, affected_ref, field_name)
    if result < 0 or result > 0x7FFFFFFF:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is outside the nonnegative int32 range",
        )
    return result


def _optional_clearance_rule_length_source_units(
    value: str,
    affected_ref: str,
    field_name: str,
) -> int | None:
    if not str(value).strip():
        return None
    return _clearance_rule_length_source_units(value, affected_ref, field_name)


def _exact_decimal_scaled_int(
    value: str,
    *,
    decimal_places: int,
    affected_ref: str,
    field_name: str,
    invalid_description: str,
    fractional_description: str,
) -> int:
    number = _finite_decimal(
        value,
        affected_ref=affected_ref,
        field_name=field_name,
        invalid_description=invalid_description,
    )
    sign, digits, exponent = _significant_decimal_parts(
        number,
        affected_ref=affected_ref,
        field_name=field_name,
        invalid_description=invalid_description,
    )
    if not digits:
        return 0
    integral_digits, trailing_zeros = _integral_scaled_decimal_digits(
        digits,
        exponent + decimal_places,
        affected_ref=affected_ref,
        field_name=field_name,
        fractional_description=fractional_description,
    )
    return _signed_decimal_digits_int64(
        sign,
        integral_digits,
        trailing_zeros,
        affected_ref=affected_ref,
        field_name=field_name,
    )


def _finite_decimal(
    value: str,
    *,
    affected_ref: str,
    field_name: str,
    invalid_description: str,
) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not a {invalid_description}",
        ) from exc
    if not number.is_finite():
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not a {invalid_description}",
        )
    return number


def _significant_decimal_parts(
    number: Decimal,
    *,
    affected_ref: str,
    field_name: str,
    invalid_description: str,
) -> tuple[int, tuple[int, ...], int]:
    sign, raw_digits, exponent = number.as_tuple()
    if not isinstance(exponent, int):
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} {field_name} is not a {invalid_description}",
        )
    first_nonzero = next(
        (index for index, digit in enumerate(raw_digits) if digit),
        len(raw_digits),
    )
    digits = raw_digits[first_nonzero:]
    return sign, digits, exponent


def _integral_scaled_decimal_digits(
    digits: tuple[int, ...],
    scaled_exponent: int,
    *,
    affected_ref: str,
    field_name: str,
    fractional_description: str,
) -> tuple[tuple[int, ...], int]:
    if scaled_exponent < 0:
        required_trailing_zeros = -scaled_exponent
        if required_trailing_zeros >= len(digits) or any(
            digits[-required_trailing_zeros:]
        ):
            raise PcbResolvedInputError(
                "unsupported_rule_value",
                f"{affected_ref} {field_name} is {fractional_description}",
            )
        digits = digits[:-required_trailing_zeros]
        scaled_exponent = 0
    return digits, scaled_exponent


def _signed_decimal_digits_int64(
    sign: int,
    digits: tuple[int, ...],
    trailing_zeros: int,
    *,
    affected_ref: str,
    field_name: str,
) -> int:
    result_digit_count = len(digits) + trailing_zeros
    if result_digit_count > 19:
        raise PcbResolvedInputError(
            "integer_overflow",
            f"{affected_ref} {field_name} exceeds signed int64",
        )
    coefficient = 0
    for digit in digits:
        coefficient = coefficient * 10 + digit
    result = coefficient * (10**trailing_zeros)
    if sign:
        result = -result
    if not _MIN_INT64 <= result <= _MAX_INT64:
        raise PcbResolvedInputError(
            "integer_overflow",
            f"{affected_ref} {field_name} exceeds signed int64",
        )
    return result


def _rule_bool(value: str, affected_ref: str, field_name: str) -> bool:
    normalized = str(value).strip().casefold()
    if normalized in {"", "false", "0", "no"}:
        return False
    if normalized in {"true", "1", "yes"}:
        return True
    raise PcbResolvedInputError(
        "unsupported_rule_value",
        f"{affected_ref} {field_name} has unsupported boolean value {value!r}",
    )


_NO_PASTE_EXPANSION_SOURCE_UNITS = -999_990_000


@dataclass(frozen=True)
class _PasteMaskRule:
    absolute_expansion_source_units: int
    absolute_from_rule: bool
    # The saved percentage, which selects the percent measure; None for the
    # absolute measure.
    percent_e12: int | None
    use_paste: bool | None
    use_top_paste: bool | None
    use_bottom_paste: bool | None
    rule_ref: str

    @property
    def measure(self) -> PasteMaskMeasure:
        return "absolute" if self.percent_e12 is None else "percent"


# Every saved primitive carries its mask expansion modes, rules too: an
# Altium rule is a primitive, and the modes are its paste and solder mask
# expansion mode attributes. On a rule record they are not
# rule settings; the rule's own are EXPANSION, USEPASTE, PERCENT and the
# through-hole pad paste flags.
_PRIMITIVE_MASK_ATTRIBUTE_KEYS = frozenset(
    {"PASTEMASKEXPANSIONMODE", "SOLDERMASKEXPANSIONMODE"}
)


def _selected_paste_mask_rule(
    rules: Iterable[AltiumPcbRule],
    query: ManufacturingRuleQuery,
    affected_ref: str,
    diagnostics: list[Diagnostic] | None = None,
) -> AltiumPasteMaskExpansionRule | None:
    skipped: list[PcbRuleResolutionError] = []
    winner = select_manufacturing_rule(
        rules,
        rule_kind="PasteMaskExpansion",
        query=query,
        skipped=skipped,
    )
    warnings = diagnostics if diagnostics is not None else []
    warnings.extend(_passed_over_rule_warnings(skipped, affected_ref))
    if winner is None:
        return None
    if not isinstance(winner, AltiumPasteMaskExpansionRule):
        raise PcbResolvedInputError(
            "corrupt_identity",
            f"{affected_ref} selected paste-mask rule has the wrong typed model",
        )
    unknown_semantic_fields = _unread_paste_rule_fields(winner)
    if unknown_semantic_fields:
        # Drawn from the fields Altium's rule model names; the others are
        # reported rather than refusing every pad the rule decides.
        warnings.append(
            Diagnostic(
                id=f"{affected_ref}.rule_value_unconfirmed",
                code="rule_value_unconfirmed",
                severity="warning",
                message=f"{affected_ref} paste-mask rule {winner.name!r} saves "
                f"fields {unknown_semantic_fields!r} that are not read; the "
                "opening uses its expansion.",
                affected_ref=affected_ref,
            )
        )
    return winner


def _unread_paste_rule_fields(rule: AltiumPasteMaskExpansionRule) -> list[str]:
    """The paste rule's saved paste and percent fields that are not read; an
    empty value saves nothing and reads as omitted."""

    known_fields = {spec.raw_key for spec in rule.RULE_FIELDS}
    return sorted(
        key
        for key, value in rule.raw_record.items()
        if ("PASTE" in key or "PERCENT" in key)
        and key not in known_fields
        and key not in _PRIMITIVE_MASK_ATTRIBUTE_KEYS
        and str(value).strip()
    )


def _passed_over_rule_warnings(
    skipped: list[PcbRuleResolutionError], affected_ref: str
) -> list[Diagnostic]:
    """A warning for each higher-priority rule whose scope could not be
    evaluated for the object; the next rule that applies decides it."""

    return [
        Diagnostic(
            id=f"{affected_ref}.rule_scope_unevaluated.{ordinal}",
            code="rule_scope_unevaluated",
            severity="warning",
            message=f"{affected_ref}: {error.detail} ({error.code}); the next rule "
            "that applies decides it.",
            affected_ref=affected_ref,
        )
        for ordinal, error in enumerate(skipped)
    ]


def _paste_rule(
    winner: AltiumPasteMaskExpansionRule,
    rule_ref: str,
    affected_ref: str,
) -> _PasteMaskRule:
    expansion_text = str(winner.expansion).strip()
    # A saved PERCENT selects the percent measure, which replaces the
    # expansion where the land's size gives it (the Rules6 record notes,
    # "Mask expansion rules"); the expansion is still read.
    percent_text = str(winner.percent or "").strip()
    absolute, absolute_from_rule = _paste_absolute_rule_value(
        expansion_text, affected_ref
    )
    use_paste = winner.use_paste
    # Altium saves a rule without paste as EXPANSION=-99999mil and reads any
    # expansion at or below that as no paste with zero expansion (the Rules6
    # record notes, "Mask expansion rules").
    if absolute <= _NO_PASTE_EXPANSION_SOURCE_UNITS:
        use_paste = False
    if use_paste is False:
        absolute = 0
    percent = (
        _rule_percent_e12(percent_text, affected_ref, "PERCENT")
        if percent_text
        else None
    )
    return _PasteMaskRule(
        absolute_expansion_source_units=absolute,
        absolute_from_rule=absolute_from_rule,
        percent_e12=percent,
        use_paste=use_paste,
        use_top_paste=None,
        use_bottom_paste=None,
        rule_ref=rule_ref,
    )


def _paste_absolute_rule_value(
    expansion_text: str, affected_ref: str
) -> tuple[int, bool]:
    if expansion_text:
        return (
            _rule_length_source_units(expansion_text, affected_ref, "EXPANSION"),
            True,
        )
    return 0, False


def _rule_percent_e12(value: str, affected_ref: str, field_name: str) -> int:
    text = str(value).strip()
    if text.endswith("%"):
        text = text[:-1].strip()
    return _exact_decimal_scaled_int(
        text,
        decimal_places=12,
        affected_ref=affected_ref,
        field_name=field_name,
        invalid_description="finite decimal percentage",
        fractional_description="not exactly representable at e12",
    )


def _paste_mask_mode(value: int, affected_ref: str) -> PasteMaskMode:
    try:
        mode = PcbMaskExpansionMode(int(value))
    except ValueError as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} has unknown paste-mask expansion mode {value}",
        ) from exc
    # Altium reads a saved mode 0 as Rule: a 26.10.1.6 readback turns 0 into
    # Rule with the same apertures, and Altium's stack object maps cache
    # Invalid to public Rule.
    if mode in (PcbMaskExpansionMode.NONE, PcbMaskExpansionMode.RULE):
        return "rule"
    return "manual"


def _paste_applicability(
    pad: AltiumPcbPad,
    face: MaskSide | None = None,
) -> Literal["top", "bottom", "through_hole", "none"]:
    # Imported surface pads can retain stale drill fields. Layer placement
    # determines their paste side, as it does for their physical hole items.
    if int(pad.layer) == PcbLayer.TOP.value:
        return "top"
    if int(pad.layer) == PcbLayer.BOTTOM.value:
        return "bottom"
    if int(pad.layer) == PcbLayer.MULTI_LAYER.value:
        return "through_hole"
    # A surface pad on another signal layer has paste on the face of its
    # board region's substack that layer is (``face``), on that substack's
    # paste film.
    return face if face is not None else "none"


def _through_hole_paste_expansion(
    stored_expansion: int,
    settings: PcbPadPasteSettings,
    affected_ref: str,
    diagnostics: list[Diagnostic],
) -> int:
    """The paste expansion of a through-hole pad that opens paste by its own
    flags. Altium turns a Manual pad's paste off
    and its expansion to 0 when its saved paste state is off (bit 0x01
    without 0x02) or its expansion is -99999 mil or less; the flags still
    open its land. A percentage
    expansion (bit 0x04) is
    recalculated from the percentage the pad saves: 0% is no expansion;
    another percentage takes the expansion the pad saves, Altium's
    calculation on an Altium-saved board, with a warning, as its formula is
    not traced."""

    if not settings.enabled or stored_expansion <= _NO_PASTE_UNITS:
        return 0
    if settings.use_percent:
        if settings.percent_is_zero:
            return 0
        detail = (
            f"a {settings.percent}% paste expansion is opened by the expansion "
            "the pad saves"
        )
        diagnostics.append(
            Diagnostic(
                id=f"{affected_ref}.paste_percent_saved_expansion",
                code="paste_percent_saved_expansion",
                severity="warning",
                message=detail,
                affected_ref=affected_ref,
            )
        )
    return stored_expansion


# A Manual paste expansion of -99999 mil or less opens no paste (the Pads6
# record notes, "Paste disabled by a -99999 mil expansion").
_NO_PASTE_UNITS = -999_990_000


def _resolved_paste_mask_side(
    *,
    side: MaskSide,
    mode: PasteMaskMode,
    applicability: Literal["top", "bottom", "through_hole", "none"],
    through_hole_paste: bool = False,
    stored_expansion: int,
    cached_expansion: int | None,
    cache_context: str,
    rule: _PasteMaskRule | None,
    affected_ref: str,
    diagnostics: list[Diagnostic],
) -> ResolvedPasteMaskSideInput:
    enabled = _resolved_paste_enabled(
        side=side,
        mode=mode,
        applicability=applicability,
        through_hole_paste=through_hole_paste,
        rule=rule,
    )
    measure = _resolved_paste_measure(mode, rule)
    absolute = _resolved_paste_absolute(mode, stored_expansion, rule)
    percent = _resolved_paste_percent(mode, rule)
    cache_validity = _paste_cache_validity(
        enabled=enabled.selected_value,
        measure=measure.selected_value,
        absolute=absolute,
        cached_expansion=cached_expansion,
        cache_context=cache_context,
        side=side,
        affected_ref=affected_ref,
        diagnostics=diagnostics,
    )
    return ResolvedPasteMaskSideInput(
        side=side,
        enabled=enabled,
        measure=measure,
        absolute_expansion_source_units=absolute,
        percent_e12=percent,
        cached_expansion_source_units=cached_expansion,
        cache_validity=cache_validity,
    )


def _resolved_paste_enabled(
    *,
    side: MaskSide,
    mode: PasteMaskMode,
    applicability: Literal["top", "bottom", "through_hole", "none"],
    through_hole_paste: bool = False,
    rule: _PasteMaskRule | None,
) -> ResolvedWinningValue[bool]:
    if mode == "none" or applicability == "none":
        return stored_winning_value(False)
    if applicability in {"top", "bottom"} and applicability != side:
        return stored_winning_value(False)
    if mode == "manual":
        # A Manual through-hole pad opens paste on a side by its own flag
        # (``PcbPadPasteSettings.opens``).
        return stored_winning_value(
            applicability != "through_hole" or through_hole_paste
        )
    rule_value: bool | None = None
    default_value = applicability in {"top", "bottom"}
    rule_ref: str | None = None
    if rule is not None:
        rule_ref = rule.rule_ref
        if applicability == "through_hole":
            rule_value = rule.use_top_paste if side == "top" else rule.use_bottom_paste
        else:
            rule_value = rule.use_paste
    if rule_value is None:
        return ResolvedWinningValue(
            selected_value=default_value,
            selected_from="default",
            default_value=default_value,
        )
    return ResolvedWinningValue(
        selected_value=rule_value,
        selected_from="rule",
        rule_value=rule_value,
        rule_ref=rule_ref,
    )


def _resolved_paste_measure(
    mode: PasteMaskMode, rule: _PasteMaskRule | None
) -> ResolvedWinningValue[PasteMaskMeasure]:
    if mode != "rule":
        return stored_winning_value("absolute")
    if rule is None or rule.percent_e12 is None:
        return ResolvedWinningValue(
            selected_value="absolute",
            selected_from="default",
            default_value="absolute",
        )
    return ResolvedWinningValue(
        selected_value="percent",
        selected_from="rule",
        rule_value="percent",
        rule_ref=rule.rule_ref,
    )


def _resolved_paste_absolute(
    mode: PasteMaskMode,
    stored_expansion: int,
    rule: _PasteMaskRule | None,
) -> ResolvedWinningValue[int]:
    """The absolute expansion; a percent rule's too, which opens a land whose
    size does not give the percentage's expansion."""

    if mode == "none":
        return stored_winning_value(0)
    if mode == "manual":
        return stored_winning_value(stored_expansion)
    value = rule.absolute_expansion_source_units if rule is not None else 0
    if rule is None or not rule.absolute_from_rule:
        return ResolvedWinningValue(
            selected_value=value,
            selected_from="default",
            default_value=value,
        )
    return ResolvedWinningValue(
        selected_value=value,
        selected_from="rule",
        rule_value=value,
        rule_ref=rule.rule_ref,
    )


def _resolved_paste_percent(
    mode: PasteMaskMode, rule: _PasteMaskRule | None
) -> ResolvedWinningValue[int] | None:
    if mode != "rule" or rule is None or rule.percent_e12 is None:
        return None
    return ResolvedWinningValue(
        selected_value=rule.percent_e12,
        selected_from="rule",
        rule_value=rule.percent_e12,
        rule_ref=rule.rule_ref,
    )


def _paste_cache_validity(
    *,
    enabled: bool,
    measure: PasteMaskMeasure,
    absolute: ResolvedWinningValue[int],
    cached_expansion: int | None,
    cache_context: str,
    side: MaskSide,
    affected_ref: str,
    diagnostics: list[Diagnostic],
) -> str | None:
    if cached_expansion is None:
        return None
    if not enabled:
        return f"inactive_{cache_context}"
    if measure == "percent":
        return f"derived_{cache_context}"
    selected = absolute.selected_value
    if cached_expansion == selected:
        return f"matches_selected_{cache_context}"
    detail = (
        f"{affected_ref} {side} paste-mask cache {cached_expansion!r} differs "
        f"from selected absolute expansion {selected!r}"
    )
    diagnostics.append(
        Diagnostic(
            id=_diagnostic_id("contradictory_material", affected_ref, detail),
            code="contradictory_material",
            severity="warning",
            message=detail,
            affected_ref=affected_ref,
        )
    )
    return f"differs_from_selected_{cache_context}"


def _primitive_cache_state(
    value: int | None,
    *,
    affected_ref: str,
    field_name: str,
) -> PrimitiveCacheState | None:
    if value is None:
        return None
    states: tuple[PrimitiveCacheState, ...] = ("invalid", "valid", "manual")
    if 0 <= value < len(states):
        return states[value]
    raise PcbResolvedInputError(
        "corrupt_identity",
        f"{affected_ref} {field_name} has an unknown cache-state value {value}",
    )


def _cache_context(state: PrimitiveCacheState | None) -> str:
    return f"{state}_cache" if state is not None else "unavailable_cache"


def _solder_mask_mode(value: int, affected_ref: str) -> SolderMaskMode:
    try:
        mode = PcbMaskExpansionMode(int(value))
    except ValueError as exc:
        raise PcbResolvedInputError(
            "unsupported_rule_value",
            f"{affected_ref} has unknown solder-mask expansion mode {value}",
        ) from exc
    # Altium reads a saved mode 0 as Rule: a 26.10.1.6 readback turns 0 into
    # Rule with the same apertures, and Altium's stack object maps cache
    # Invalid to public Rule.
    if mode in (PcbMaskExpansionMode.NONE, PcbMaskExpansionMode.RULE):
        return "rule"
    return "manual"


def _resolved_mask_value(
    *,
    stored_override: _ValueT | None,
    cached_value: _ValueT | None,
    rule_value: _ValueT | None,
    rule_ref: str | None,
    default_value: _ValueT,
    cache_context: str,
    cache_is_derived: bool,
    affected_ref: str,
    field_name: str,
    diagnostics: list[Diagnostic],
) -> ResolvedWinningValue[_ValueT]:
    if stored_override is not None:
        selected_value = stored_override
        selected_from: WinningValueSource = "stored"
    elif rule_value is not None:
        selected_value = rule_value
        selected_from = "rule"
    else:
        selected_value = default_value
        selected_from = "default"

    cache_validity: str | None = None
    if cached_value is not None:
        if cached_value == selected_value:
            cache_validity = f"matches_selected_{cache_context}"
        elif cache_is_derived:
            cache_validity = f"derived_{cache_context}"
        else:
            cache_validity = f"differs_from_selected_{cache_context}"
            detail = (
                f"{affected_ref} {field_name} cache {cached_value!r} differs from "
                f"selected {selected_value!r}"
            )
            diagnostics.append(
                Diagnostic(
                    id=_diagnostic_id("contradictory_material", affected_ref, detail),
                    code="contradictory_material",
                    severity="warning",
                    message=detail,
                    affected_ref=affected_ref,
                )
            )
    return ResolvedWinningValue(
        selected_value=selected_value,
        selected_from=selected_from,
        stored_value=stored_override,
        cached_value=cached_value,
        rule_value=rule_value,
        rule_ref=rule_ref,
        default_value=default_value,
        cache_validity=cache_validity,
    )


@dataclass(frozen=True)
class _PrimitiveSolderMaskEvidence:
    mode: SolderMaskMode
    cache_context: str
    cache_marker_raw: int | None = None
    cache_state: PrimitiveCacheState | None = None
    stored_from_hole: bool | None = None
    cached_from_hole: bool | None = None
    stored_top_expansion: int | None = None
    cached_top_expansion: int | None = None
    stored_bottom_expansion: int | None = None
    cached_bottom_expansion: int | None = None
    stored_tented_top: bool | None = None
    cached_tented_top: bool | None = None
    stored_tented_bottom: bool | None = None
    cached_tented_bottom: bool | None = None
    # The object's own tent flags apply where no mask rule is selected: a
    # pad's always, a via's unless its tenting follows the rule
    # (``AltiumPcbVia.tents_by_rule``).
    own_tenting_without_rule: bool = False
    # A Rule-mode pad's own tent flags also cover a side that its selected
    # mask rule saves untented.
    own_tenting_beside_rule: bool = False
    # A saved mode byte that names no mode, read as Rule (``_unnamed_mask_mode``).
    unnamed_mode: int | None = None


def _unnamed_mask_mode(value: int) -> int | None:
    """A saved mask mode byte that names no mode (not 0, 1 or 2), else None.

    The Fab views read it as Rule, with no cache, and warn
    ``mask_mode_unnamed`` (Rust ``masks::pad_mask_setting``)."""

    try:
        PcbMaskExpansionMode(int(value))
    except ValueError:
        return int(value)
    return None


def _mask_mode_unnamed_warning(
    value: int, kind: Literal["solder", "paste"], affected_ref: str
) -> Diagnostic:
    detail = f"{affected_ref} {kind}-mask mode {value} is read as Rule"
    return Diagnostic(
        id=_diagnostic_id("mask_mode_unnamed", affected_ref, detail),
        code="mask_mode_unnamed",
        severity="warning",
        message=detail,
        affected_ref=affected_ref,
    )


def _tent_bits_beside_rule(
    evidence: _PrimitiveSolderMaskEvidence, rule: _SolderMaskRule
) -> tuple[bool | None, bool | None]:
    """The tenting a selected mask rule leaves to the object's own tent bits.

    A rule that saves no tenting leaves it to the pad's or via's own bits:
    Altium's Gerber and IPC-2581 cover tented Rule-mode vias and Multi-Layer pads whose
    mask rules save an expansion alone. A Rule-mode pad's own bit also covers a side its
    rule saves untented; a rule that tents covers the side whatever the bit.
    """
    top, bottom = evidence.stored_tented_top, evidence.stored_tented_bottom
    if rule.tented_top is None and top is None:
        top = bool(evidence.cached_tented_top)
    if rule.tented_bottom is None and bottom is None:
        bottom = bool(evidence.cached_tented_bottom)
    if evidence.own_tenting_beside_rule:
        top = True if evidence.cached_tented_top else top
        bottom = True if evidence.cached_tented_bottom else bottom
    return top, bottom


def _tent_bits_without_rule(
    evidence: _PrimitiveSolderMaskEvidence,
) -> tuple[bool | None, bool | None]:
    """The tenting of an object no mask rule includes.

    Altium Designer covers a Rule-mode pad, or a via whose tenting does not
    follow the rule, by its own tent flags, and opens a via whose tenting
    follows the rule (AltiumPcbVia.tents_by_rule) with the default 4 mil.
    """
    top, bottom = evidence.stored_tented_top, evidence.stored_tented_bottom
    if evidence.mode != "rule" or not evidence.own_tenting_without_rule:
        return top, bottom
    if top is None:
        top = bool(evidence.cached_tented_top)
    if bottom is None:
        bottom = bool(evidence.cached_tented_bottom)
    return top, bottom


def _pad_solder_mask_evidence(
    pad: AltiumPcbPad, affected_ref: str
) -> _PrimitiveSolderMaskEvidence:
    unnamed = _unnamed_mask_mode(pad.soldermask_expansion_mode)
    if unnamed is not None:
        # Its own tent bits apply as a Rule-mode pad's; it has no cache.
        return _PrimitiveSolderMaskEvidence(
            mode="rule",
            cache_context=_cache_context(None),
            cached_tented_top=pad.is_tenting_top,
            cached_tented_bottom=pad.is_tenting_bottom,
            own_tenting_without_rule=True,
            own_tenting_beside_rule=True,
            unnamed_mode=unnamed,
        )
    mode = _solder_mask_mode(pad.soldermask_expansion_mode, affected_ref)
    cache_marker_raw = (
        int(pad.soldermask_expansion_mode) if pad._has_mask_expansion else None
    )
    cache_state = _primitive_cache_state(
        cache_marker_raw,
        affected_ref=affected_ref,
        field_name="solder-mask cache state",
    )
    cache_context = _cache_context(cache_state)
    if mode == "manual":
        return _PrimitiveSolderMaskEvidence(
            mode=mode,
            cache_context=cache_context,
            cache_marker_raw=cache_marker_raw,
            cache_state=cache_state,
            stored_from_hole=pad.soldermask_expansion_from_hole_edge,
            stored_top_expansion=pad.soldermask_expansion_manual,
            stored_bottom_expansion=pad.soldermask_expansion_bottom,
            stored_tented_top=pad.is_tenting_top,
            stored_tented_bottom=pad.is_tenting_bottom,
        )
    if mode == "rule":
        cached_expansion = None
        cached_bottom = None
        if pad._has_mask_expansion:
            cached_expansion = pad.soldermask_expansion_manual
            cached_bottom = pad.soldermask_expansion_bottom
        return _PrimitiveSolderMaskEvidence(
            mode=mode,
            cache_context=cache_context,
            cache_marker_raw=cache_marker_raw,
            cache_state=cache_state,
            cached_top_expansion=cached_expansion,
            cached_bottom_expansion=cached_bottom,
            cached_tented_top=pad.is_tenting_top,
            cached_tented_bottom=pad.is_tenting_bottom,
            own_tenting_without_rule=True,
            own_tenting_beside_rule=True,
        )
    return _PrimitiveSolderMaskEvidence(
        mode=mode,
        cache_context=cache_context,
        cache_marker_raw=cache_marker_raw,
        cache_state=cache_state,
        stored_from_hole=False,
        stored_top_expansion=0,
        stored_bottom_expansion=0,
        stored_tented_top=pad.is_tenting_top,
        stored_tented_bottom=pad.is_tenting_bottom,
    )


def _resolved_solder_mask(
    evidence: _PrimitiveSolderMaskEvidence,
    *,
    rule: _SolderMaskRule | None,
    affected_ref: str,
    diagnostics: list[Diagnostic],
) -> ResolvedSolderMaskInput:
    rule_ref: str | None = None
    rule_from_hole: bool | None = None
    rule_top_expansion: int | None = None
    rule_bottom_expansion: int | None = None
    rule_tented_top: bool | None = None
    rule_tented_bottom: bool | None = None
    if rule is not None:
        rule_ref = rule.rule_ref
        rule_from_hole = rule.from_hole_edge
        rule_top_expansion = rule.top_expansion_source_units
        rule_bottom_expansion = rule.bottom_expansion_source_units
        rule_tented_top = rule.tented_top
        rule_tented_bottom = rule.tented_bottom
        stored_tented_top, stored_tented_bottom = _tent_bits_beside_rule(evidence, rule)
    else:
        stored_tented_top, stored_tented_bottom = _tent_bits_without_rule(evidence)
    return ResolvedSolderMaskInput(
        mode=stored_winning_value(evidence.mode),
        cache_marker_raw=evidence.cache_marker_raw,
        cache_state=evidence.cache_state,
        from_hole_edge=_resolved_mask_value(
            stored_override=evidence.stored_from_hole,
            cached_value=evidence.cached_from_hole,
            rule_value=rule_from_hole,
            rule_ref=rule_ref,
            default_value=False,
            cache_context=evidence.cache_context,
            cache_is_derived=False,
            affected_ref=affected_ref,
            field_name="solder-mask from-hole-edge",
            diagnostics=diagnostics,
        ),
        top=_resolved_solder_mask_side(
            side="top",
            stored_expansion=evidence.stored_top_expansion,
            cached_expansion=evidence.cached_top_expansion,
            rule_expansion=rule_top_expansion,
            stored_tented=stored_tented_top,
            cached_tented=evidence.cached_tented_top,
            rule_tented=rule_tented_top,
            rule_ref=rule_ref,
            cache_context=evidence.cache_context,
            affected_ref=affected_ref,
            diagnostics=diagnostics,
        ),
        bottom=_resolved_solder_mask_side(
            side="bottom",
            stored_expansion=evidence.stored_bottom_expansion,
            cached_expansion=evidence.cached_bottom_expansion,
            rule_expansion=rule_bottom_expansion,
            stored_tented=stored_tented_bottom,
            cached_tented=evidence.cached_tented_bottom,
            rule_tented=rule_tented_bottom,
            rule_ref=rule_ref,
            cache_context=evidence.cache_context,
            affected_ref=affected_ref,
            diagnostics=diagnostics,
        ),
    )


def _resolved_solder_mask_side(
    *,
    side: MaskSide,
    stored_expansion: int | None,
    cached_expansion: int | None,
    rule_expansion: int | None,
    stored_tented: bool | None,
    cached_tented: bool | None,
    rule_tented: bool | None,
    rule_ref: str | None,
    cache_context: str,
    affected_ref: str,
    diagnostics: list[Diagnostic],
) -> ResolvedSolderMaskSideInput:
    tented = _resolved_mask_value(
        stored_override=stored_tented,
        cached_value=cached_tented,
        rule_value=rule_tented,
        rule_ref=rule_ref,
        default_value=False,
        cache_context=cache_context,
        cache_is_derived=False,
        affected_ref=affected_ref,
        field_name=f"{side} solder-mask tenting",
        diagnostics=diagnostics,
    )
    return ResolvedSolderMaskSideInput(
        side=side,
        expansion_source_units=_resolved_mask_value(
            stored_override=stored_expansion,
            cached_value=cached_expansion,
            rule_value=rule_expansion,
            rule_ref=rule_ref,
            default_value=40_000,
            cache_context=cache_context,
            cache_is_derived=tented.selected_value,
            affected_ref=affected_ref,
            field_name=f"{side} solder-mask expansion",
            diagnostics=diagnostics,
        ),
        tented=tented,
    )


PrimitiveMaskObjectKind = Literal["track", "arc", "fill", "region"]
# Altium's default solder mask expansion, 4 mil, where no rule applies.
_DEFAULT_SOLDER_MASK_EXPANSION_SOURCE_UNITS = 40_000


@dataclass(frozen=True)
class ResolvedPrimitiveMaskExpansion:
    """A copper primitive's Rule-mode mask or paste expansion on one side:
    ``expansion_source_units`` is None where the rule gives no opening."""

    expansion_source_units: int | None
    winning_rule: AltiumPcbRule | None
    diagnostics: tuple[Diagnostic, ...] = ()


def _primitive_rule_query(
    primitive: object,
    object_kind: PrimitiveMaskObjectKind,
    ownership: RuleObjectOwnership | None,
) -> ManufacturingRuleQuery:
    """A copper track, arc, fill or region on a signal layer as a rule
    object. A fact left unknown passes over a rule whose scope needs it."""

    net_name, designator, footprint = _ownership_names(ownership)
    return ManufacturingRuleQuery(
        object_kind=object_kind,
        locked=bool(getattr(primitive, "is_locked", False)),
        net_name=net_name,
        in_any_net=None if ownership is None else ownership.net is not None,
        component_ownership_exact=ownership is not None,
        in_component=None if ownership is None else ownership.component is not None,
        component_designator=designator,
        net_class_names=None
        if ownership is None or ownership.net_classes is None
        else ownership.net_classes[0],
        net_class_authority_names=None
        if ownership is None or ownership.net_classes is None
        else ownership.net_classes[1],
        component_footprint=footprint,
        keepout=bool(getattr(primitive, "is_keepout", False)),
        copper_layer="signal",
        board_origin_mils=None if ownership is None else ownership.board_origin_mils,
        differential_pair_known=_differential_pair_facts(ownership) is not None,
        differential_pair_name=_differential_pair_name(ownership),
        differential_pair_class_names=_differential_pair_classes(ownership),
        xsignal_known=_xsignal_facts(ownership) is not None,
        xsignal_names=_xsignal_names(ownership),
        xsignal_class_names=_xsignal_classes(ownership),
        xnet_names=_xnet_names(ownership),
        xnet_class_names=_xnet_classes(ownership),
        layer_position=_primitive_layer_position(primitive, object_kind),
        width_source_units=(
            int(getattr(primitive, "width", 0))
            if object_kind in {"track", "arc"} and hasattr(primitive, "width")
            else None
        ),
        is_board_cutout=(
            bool(getattr(primitive, "is_board_cutout", False))
            if object_kind == "region" and hasattr(primitive, "is_board_cutout")
            else None
        ),
    )


def resolve_primitive_mask_expansion(
    primitive: object,
    rules: Iterable[AltiumPcbRule],
    *,
    kind: Literal["solder", "paste"],
    side: MaskSide,
    object_kind: PrimitiveMaskObjectKind,
    affected_ref: str,
    ownership: RuleObjectOwnership | None = None,
) -> ResolvedPrimitiveMaskExpansion:
    """The Rule-mode expansion of a copper primitive's own mask or paste.

    Altium asks the primitive for its solder and paste mask expansions (the
    Regions6 record notes, "Own mask modes of a cutout region"): in Rule
    mode the board's SolderMaskExpansion or PasteMaskExpansion rule that
    applies to the primitive decides it, 4 mil and 0 where none applies. A
    paste rule saved without paste gives no opening. A percentage paste
    rule has no size of the primitive to take its share of; it is drawn
    with no expansion and a ``paste_percent_unconfirmed`` warning.
    """

    diagnostics: list[Diagnostic] = []
    query = _primitive_rule_query(primitive, object_kind, ownership)
    if kind == "solder":
        skipped: list[PcbRuleResolutionError] = []
        winner = select_manufacturing_rule(
            rules, rule_kind="SolderMaskExpansion", query=query, skipped=skipped
        )
        diagnostics.extend(_passed_over_rule_warnings(skipped, affected_ref))
        if not isinstance(winner, AltiumSolderMaskExpansionRule):
            return ResolvedPrimitiveMaskExpansion(
                _DEFAULT_SOLDER_MASK_EXPANSION_SOURCE_UNITS, None, tuple(diagnostics)
            )
        rule = _solder_mask_rule(
            winner, rule_ref=f"rule.{winner.index}", affected_ref=affected_ref
        )
        expansion = (
            rule.top_expansion_source_units
            if side == "top"
            else rule.bottom_expansion_source_units
        )
        return ResolvedPrimitiveMaskExpansion(expansion, winner, tuple(diagnostics))
    paste = _selected_paste_mask_rule(rules, query, affected_ref, diagnostics)
    if paste is None:
        return ResolvedPrimitiveMaskExpansion(0, None, tuple(diagnostics))
    paste_rule = _paste_rule(paste, f"rule.{paste.index}", affected_ref)
    if paste_rule.use_paste is False:
        return ResolvedPrimitiveMaskExpansion(None, paste, tuple(diagnostics))
    if paste_rule.measure == "percent":
        diagnostics.append(
            Diagnostic(
                id=f"{affected_ref}.paste_percent_unconfirmed",
                code="paste_percent_unconfirmed",
                severity="warning",
                message=f"{affected_ref}: paste rule {paste.name!r} is a "
                "percentage, which has no size of the primitive to take its "
                "share of; opened with no expansion.",
                affected_ref=affected_ref,
            )
        )
        return ResolvedPrimitiveMaskExpansion(0, paste, tuple(diagnostics))
    return ResolvedPrimitiveMaskExpansion(
        paste_rule.absolute_expansion_source_units, paste, tuple(diagnostics)
    )


def resolve_via_solder_mask_for_view(
    via: AltiumPcbVia,
    rules: Iterable[AltiumPcbRule],
    *,
    affected_ref: str,
    ownership: RuleObjectOwnership | None = None,
) -> tuple[
    ResolvedSolderMaskInput,
    AltiumSolderMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]:
    """Resolve a via's mask decision without file-only provenance requirements."""

    evidence = _via_solder_mask_evidence(via, affected_ref)
    return _resolve_mask_for_view(
        via,
        evidence,
        rules,
        object_kind="via",
        affected_ref=affected_ref,
        ownership=ownership,
    )


def _footprint_pad_expansion(
    value: int, mode: SolderMaskMode, has_cache: bool
) -> ResolvedWinningValue[int]:
    if has_cache and mode == "manual":
        return stored_winning_value(value)
    cached = value if has_cache and mode == "rule" else None
    return ResolvedWinningValue(
        selected_value=0,
        selected_from="default",
        default_value=0,
        cached_value=cached,
        cache_validity="library_preview_rule_expansion_zero"
        if cached is not None
        else None,
    )


def _resolve_pad_solder_mask_for_footprint_view(
    pad: AltiumPcbPad, *, affected_ref: str
) -> tuple[
    ResolvedSolderMaskInput,
    AltiumSolderMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]:
    """Select stored manual or zero rule expansion for a library preview."""
    mode = _solder_mask_mode(pad.soldermask_expansion_mode, affected_ref)
    marker = int(pad.soldermask_expansion_mode) if pad._has_mask_expansion else None
    cache_state = _primitive_cache_state(
        marker, affected_ref=affected_ref, field_name="solder-mask cache state"
    )
    expansion = _footprint_pad_expansion(
        int(pad.soldermask_expansion_manual), mode, pad._has_mask_expansion
    )
    return (
        ResolvedSolderMaskInput(
            mode=stored_winning_value(mode),
            cache_marker_raw=marker,
            cache_state=cache_state,
            from_hole_edge=ResolvedWinningValue(
                selected_value=False, selected_from="default", default_value=False
            ),
            top=ResolvedSolderMaskSideInput(
                side="top",
                expansion_source_units=expansion,
                tented=stored_winning_value(pad.is_tenting_top),
            ),
            bottom=ResolvedSolderMaskSideInput(
                side="bottom",
                expansion_source_units=expansion,
                tented=stored_winning_value(pad.is_tenting_bottom),
            ),
        ),
        None,
        (),
    )


def _footprint_paste_side(
    pad: AltiumPcbPad, side: MaskSide, expansion: ResolvedWinningValue[int]
) -> ResolvedPasteMaskSideInput:
    layer = PcbLayer.TOP_PASTE if side == "top" else PcbLayer.BOTTOM_PASTE
    enabled = pad._should_render_on_layer(layer)
    return ResolvedPasteMaskSideInput(
        side=side,
        enabled=ResolvedWinningValue(
            selected_value=enabled, selected_from="default", default_value=enabled
        ),
        measure=ResolvedWinningValue(
            selected_value="absolute", selected_from="default", default_value="absolute"
        ),
        absolute_expansion_source_units=expansion,
        percent_e12=None,
        cached_expansion_source_units=expansion.cached_value,
        cache_validity=expansion.cache_validity,
    )


def _resolve_pad_paste_mask_for_footprint_view(
    pad: AltiumPcbPad, *, affected_ref: str
) -> tuple[
    ResolvedPasteMaskInput,
    AltiumPasteMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]:
    """Keep library opening presence separate from its effective expansion."""
    mode = _paste_mask_mode(pad.pastemask_expansion_mode, affected_ref)
    marker = int(pad.pastemask_expansion_mode) if pad._has_mask_expansion else None
    cache_state = _primitive_cache_state(
        marker, affected_ref=affected_ref, field_name="paste-mask cache state"
    )
    expansion = _footprint_pad_expansion(
        int(pad.pastemask_expansion_manual), mode, pad._has_mask_expansion
    )
    return (
        ResolvedPasteMaskInput(
            mode=stored_winning_value(mode),
            cache_marker_raw=marker,
            cache_state=cache_state,
            top=_footprint_paste_side(pad, "top", expansion),
            bottom=_footprint_paste_side(pad, "bottom", expansion),
        ),
        None,
        (),
    )


def resolve_pad_solder_mask_for_view(
    pad: AltiumPcbPad,
    rules: Iterable[AltiumPcbRule],
    *,
    affected_ref: str,
    ownership: RuleObjectOwnership | None = None,
) -> tuple[
    ResolvedSolderMaskInput,
    AltiumSolderMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]:
    """Resolve a pad's mask decision without file-only provenance requirements."""

    evidence = _pad_solder_mask_evidence(pad, affected_ref)
    return _resolve_mask_for_view(
        pad,
        evidence,
        rules,
        object_kind="pad",
        affected_ref=affected_ref,
        ownership=ownership,
    )


def resolve_pad_paste_mask_for_view(
    pad: AltiumPcbPad,
    rules: Iterable[AltiumPcbRule],
    *,
    affected_ref: str,
    ownership: RuleObjectOwnership | None = None,
    face: MaskSide | None = None,
) -> tuple[
    ResolvedPasteMaskInput,
    AltiumPasteMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]:
    """Resolve a pad's paste decision without file-only provenance requirements.

    ``face`` is the face a surface pad on an inner signal layer has in its
    board region's substack (a substack's outer signal layer), if any."""

    diagnostics: list[Diagnostic] = []
    unnamed = _unnamed_mask_mode(pad.pastemask_expansion_mode)
    if unnamed is not None:
        # Read as Rule with no cache, as an unnamed solder-mask mode is.
        mode: PasteMaskMode = "rule"
        cache_marker_raw = None
        diagnostics.append(_mask_mode_unnamed_warning(unnamed, "paste", affected_ref))
    else:
        mode = _paste_mask_mode(pad.pastemask_expansion_mode, affected_ref)
        cache_marker_raw = (
            int(pad.pastemask_expansion_mode) if pad._has_mask_expansion else None
        )
    cache_state = _primitive_cache_state(
        cache_marker_raw,
        affected_ref=affected_ref,
        field_name="paste-mask cache state",
    )
    applicability = _paste_applicability(pad, face)
    winner, rule = (
        _pad_paste_rule(pad, rules, affected_ref, ownership, diagnostics)
        # A Rule-mode through-hole pad, or a surface pad with no face, opens
        # no paste whatever the rule, so no rule is asked.
        if mode == "rule" and applicability in {"top", "bottom"}
        else (None, None)
    )
    cached_expansion = (
        int(pad.pastemask_expansion_manual)
        if mode == "rule" and pad._has_mask_expansion and unnamed is None
        else None
    )
    stored_expansion = int(pad.pastemask_expansion_manual)
    settings = pad.paste_settings
    through_hole_sides: tuple[MaskSide, ...] = ()
    if mode == "manual" and applicability == "through_hole" and settings is not None:
        through_hole_sides = tuple(
            side for side in ("top", "bottom") if settings.opens(side)
        )
        if through_hole_sides:
            stored_expansion = _through_hole_paste_expansion(
                stored_expansion, settings, affected_ref, diagnostics
            )
    sides = tuple(
        _resolved_paste_mask_side(
            side=side,
            mode=mode,
            applicability=applicability,
            through_hole_paste=side in through_hole_sides,
            stored_expansion=stored_expansion,
            cached_expansion=cached_expansion,
            cache_context=_cache_context(cache_state),
            rule=rule,
            affected_ref=affected_ref,
            diagnostics=diagnostics,
        )
        for side in ("top", "bottom")
    )
    return (
        ResolvedPasteMaskInput(
            mode=stored_winning_value(mode),
            cache_marker_raw=cache_marker_raw,
            cache_state=cache_state,
            top=sides[0],
            bottom=sides[1],
        ),
        winner,
        tuple(diagnostics),
    )


def _pad_paste_rule(
    pad: AltiumPcbPad,
    rules: Iterable[AltiumPcbRule],
    affected_ref: str,
    ownership: RuleObjectOwnership | None,
    diagnostics: list[Diagnostic],
) -> tuple[AltiumPasteMaskExpansionRule | None, _PasteMaskRule | None]:
    """The PasteMaskExpansion rule that applies to a pad, and its values."""

    winner = _selected_paste_mask_rule(
        rules,
        _manufacturing_rule_query(pad, object_kind="pad", ownership=ownership),
        affected_ref,
        diagnostics,
    )
    if winner is None:
        return None, None
    return winner, _paste_rule(winner, f"rule.{winner.index}", affected_ref)


@dataclass(frozen=True)
class PadRuleMaskCaches:
    """The mask expansions a Rule-mode pad saves, as its board's rules give them.

    Altium saves a Rule-mode pad with a valid cache holding its winning
    SolderMaskExpansion rule's top and bottom expansions and its winning
    PasteMaskExpansion rule's expansion (the Pads6 record notes, "Rule-mode
    mask caches"). Without a winning solder mask rule the expansion is
    Altium's 4 mil default. The cache can go stale in Altium's own files (an
    Altium-drawn NPTH pad caches 4 mil under a 0 mil rule; the same notes),
    and the view takes the rule there. Tenting is not part of
    it: Altium's save clears a Rule-mode pad's tent bits (the Pads6 record
    notes, "Tenting needs a Manual solder-mask expansion"); what it saves under a tented
    rule no reference shows yet.
    """

    solder_top: int
    solder_bottom: int
    paste: int


def pad_rule_mask_caches(
    pad: AltiumPcbPad,
    rules: Iterable[AltiumPcbRule],
    *,
    ownership: RuleObjectOwnership | None = None,
) -> PadRuleMaskCaches:
    """The cache a pad saves when its solder and paste masks follow the rules.

    The solder mask values are the ones the Fab view selects for a Rule-mode
    pad. The paste value is the winning paste rule's absolute expansion (0
    for none, for a rule without paste and for a percentage rule, whose
    saved cache no Altium reference shows yet).
    """

    affected_ref = "pad"
    evidence = _pad_solder_mask_evidence(pad, affected_ref)
    if evidence.mode != "rule":
        evidence = _PrimitiveSolderMaskEvidence(
            mode="rule",
            cache_context="authored_cache",
            own_tenting_without_rule=True,
            own_tenting_beside_rule=True,
        )
    solder, _winner, _ = _resolve_mask_for_view(
        pad,
        evidence,
        rules,
        object_kind="pad",
        affected_ref=affected_ref,
        ownership=ownership,
    )
    paste_winner = _selected_paste_mask_rule(
        rules,
        _manufacturing_rule_query(pad, object_kind="pad", ownership=ownership),
        affected_ref,
    )
    paste = 0
    if paste_winner is not None:
        rule = _paste_rule(paste_winner, "rule", affected_ref)
        if rule.measure == "absolute":
            paste = rule.absolute_expansion_source_units
    return PadRuleMaskCaches(
        solder_top=solder.top.expansion_source_units.selected_value,
        solder_bottom=solder.bottom.expansion_source_units.selected_value,
        paste=paste,
    )


def _resolve_mask_for_view(
    primitive: AltiumPcbPad | AltiumPcbVia,
    evidence: _PrimitiveSolderMaskEvidence,
    rules: Iterable[AltiumPcbRule],
    *,
    object_kind: Literal["pad", "via"],
    affected_ref: str,
    ownership: RuleObjectOwnership | None = None,
) -> tuple[
    ResolvedSolderMaskInput,
    AltiumSolderMaskExpansionRule | None,
    tuple[Diagnostic, ...],
]:
    winner: AltiumSolderMaskExpansionRule | None = None
    rule: _SolderMaskRule | None = None
    diagnostics: list[Diagnostic] = []
    if evidence.unnamed_mode is not None:
        diagnostics.append(
            _mask_mode_unnamed_warning(evidence.unnamed_mode, "solder", affected_ref)
        )
    if evidence.mode == "rule":
        skipped: list[PcbRuleResolutionError] = []
        selected = select_manufacturing_rule(
            rules,
            rule_kind="SolderMaskExpansion",
            query=_manufacturing_rule_query(
                primitive, object_kind=object_kind, ownership=ownership
            ),
            skipped=skipped,
        )
        diagnostics.extend(_passed_over_rule_warnings(skipped, affected_ref))
        if selected is not None:
            if not isinstance(selected, AltiumSolderMaskExpansionRule):
                raise PcbResolvedInputError(
                    "corrupt_identity",
                    f"{affected_ref} selected solder-mask rule has the wrong typed model",
                )
            winner = selected
            rule = _solder_mask_rule(
                winner,
                rule_ref=f"rule.{winner.index}",
                affected_ref=affected_ref,
            )
    resolved = _resolved_solder_mask(
        evidence,
        rule=rule,
        affected_ref=affected_ref,
        diagnostics=diagnostics,
    )
    return resolved, winner, tuple(diagnostics)


def _via_solder_mask_evidence(
    via: AltiumPcbVia, affected_ref: str
) -> _PrimitiveSolderMaskEvidence:
    unnamed = _unnamed_mask_mode(via.solder_mask_expansion_mode)
    if unnamed is not None:
        # Read as Rule, its tenting as a Rule-mode via's; it has no cache.
        return _PrimitiveSolderMaskEvidence(
            mode="rule",
            cache_context="stored_cache",
            cached_tented_top=via.is_tent_top,
            cached_tented_bottom=via.is_tent_bottom,
            own_tenting_without_rule=not via.tents_by_rule,
            unnamed_mode=unnamed,
        )
    mode = _solder_mask_mode(via.solder_mask_expansion_mode, affected_ref)
    from_hole_edge: bool | None = None
    mask_offset = int(via._soldermask_from_hole_edge_offset)
    if 0 <= mask_offset < int(via._subrecord_length):
        from_hole_edge = via.soldermask_expansion_from_hole_edge
    top_value = via.soldermask_expansion_front
    # Equal to the top value unless the via uses separate expansions.
    bottom_value = via.soldermask_expansion_back
    if mode == "manual":
        return _PrimitiveSolderMaskEvidence(
            mode=mode,
            cache_context="stored_cache",
            stored_from_hole=from_hole_edge,
            stored_top_expansion=top_value,
            stored_bottom_expansion=bottom_value,
            stored_tented_top=via.is_tent_top,
            stored_tented_bottom=via.is_tent_bottom,
        )
    if mode == "none":
        return _PrimitiveSolderMaskEvidence(
            mode=mode,
            cache_context="stored_cache",
            stored_from_hole=from_hole_edge,
            stored_top_expansion=0,
            stored_bottom_expansion=0,
            stored_tented_top=via.is_tent_top,
            stored_tented_bottom=via.is_tent_bottom,
        )
    cached_top: int | None = None
    cached_bottom: int | None = None
    if via._has_soldermask_expansion_front:
        cached_top = top_value
        cached_bottom = top_value
    if via._has_soldermask_expansion_back:
        cached_bottom = bottom_value
    return _PrimitiveSolderMaskEvidence(
        mode=mode,
        cache_context="stored_cache",
        cached_from_hole=from_hole_edge,
        cached_top_expansion=cached_top,
        cached_bottom_expansion=cached_bottom,
        cached_tented_top=via.is_tent_top,
        cached_tented_bottom=via.is_tent_bottom,
        own_tenting_without_rule=not via.tents_by_rule,
    )


def resolve_pad_land_for_layer(
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
    *,
    footprint_preview: bool = False,
) -> ResolvedPadLandInput | None:
    """Resolve one stored pad land for an already selected physical layer."""

    _require_selected_copper_layer(layer, footprint_preview=footprint_preview)
    if not _pad_has_stored_land_on_layer(pad, layer):
        return None
    state = pad.layer_state()
    if state.ref.legacy_layer is PcbLayer.MULTI_LAYER:
        binding = _expanded_layer_binding(state, layer, layer_stack)
    else:
        if state.ref != layer.ref:
            return None
        binding = _selected_layer_binding(state, layer, layer_stack)
    return _pad_land(pad, layer, binding, affected_ref="selected pad")


def resolve_direct_pad_land(
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
) -> ResolvedPadLandInput | None:
    """The land of a pad placed on ``layer`` itself, a paste or solder-mask layer.

    Its size and shape are the pad's own for that side; None when the pad is
    on another layer.
    """

    state = pad.layer_state()
    if state.ref != layer.ref:
        return None
    binding = _selected_layer_binding(state, layer, layer_stack)
    return _pad_land(pad, layer, binding, affected_ref="direct pad")


def _pad_has_stored_land_on_layer(pad: AltiumPcbPad, layer: PcbContextLayer) -> bool:
    if not layer.kind.is_copper:
        return True
    layer_ref = layer.ref
    legacy = layer_ref.legacy_layer
    if legacy is None:
        return True
    if pad.has_stored_copper_land_on_layer(legacy):
        return True
    # V7 saved layer identity can override the legacy PAD layer byte for an
    # SMT land; the structural old-layer check alone would discard that land.
    return (
        not pad.is_through_hole
        and pad.layer_state().ref == layer_ref
        and not pad.is_copper_land_removed(legacy)
    )


def _selected_layer_binding(
    state: PcbPrimitiveLayerState,
    layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
) -> ResolvedLayerBinding:
    return ResolvedLayerBinding(
        layer_ref=layer.ref,
        layer_key=layer_key(layer),
        source_field=state.source_field,
        stored_legacy_layer_id=state.stored_legacy_layer_id,
        stored_v7_saved_layer_id=state.stored_v7_saved_layer_id,
        applicable_substack_refs=_applicable_substack_refs(layer, layer_stack),
        applicable_region_stack_refs=_applicable_region_stack_refs(layer, layer_stack),
    )


def _require_selected_copper_layer(
    layer: PcbContextLayer, *, footprint_preview: bool = False
) -> None:
    if (
        footprint_preview
        and layer.kind.is_copper
        and layer.ref.family is PcbLayerFamily.SIGNAL
    ):
        return
    if not layer.kind.is_copper or not layer.physical:
        raise PcbResolvedInputError(
            "unresolved_layer", f"{layer_key(layer)} is not exact physical copper"
        )


def _expanded_layer_binding(
    state: PcbPrimitiveLayerState,
    layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
) -> ResolvedLayerBinding:
    return ResolvedLayerBinding(
        layer_ref=layer.ref,
        layer_key=layer_key(layer),
        source_field="multilayer_expansion",
        stored_legacy_layer_id=state.stored_legacy_layer_id,
        stored_v7_saved_layer_id=state.stored_v7_saved_layer_id,
        applicable_substack_refs=_applicable_substack_refs(layer, layer_stack),
        applicable_region_stack_refs=_applicable_region_stack_refs(layer, layer_stack),
    )


def _pad_land(
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    binding: ResolvedLayerBinding,
    *,
    affected_ref: str,
) -> ResolvedPadLandInput:
    legacy_layer = _legacy_pad_layer(layer)
    full_stack = _mode2_full_stack_land_row(pad, legacy_layer)
    if full_stack is None:
        width, height = _pad_land_size(pad, layer, legacy_layer)
        shape = _pad_land_shape(pad, layer, legacy_layer)
        raw_circle_shape = _is_raw_circle_shape_land(pad, legacy_layer, shape)
    else:
        width, height, shape = full_stack
        raw_circle_shape = False
    offset_x, offset_y = pad.pad_offset_internal_units(legacy_layer)
    return ResolvedPadLandInput(
        layer=binding,
        center_x_source_units=stored_winning_value(pad.x + offset_x),
        center_y_source_units=stored_winning_value(pad.y + offset_y),
        width_source_units=stored_winning_value(width),
        height_source_units=stored_winning_value(height),
        shape_code=stored_winning_value(shape),
        corner_radius_percent_e12=(
            None
            if raw_circle_shape
            else _pad_corner_radius_percent_e12(
                pad,
                layer=layer,
                legacy_layer=legacy_layer,
                shape=shape,
                affected_ref=affected_ref,
            )
        ),
        rotation_degrees=stored_winning_value(pad.rotation),
    )


def _is_raw_circle_shape_land(
    pad: AltiumPcbPad, legacy_layer: PcbLayer | None, shape: int
) -> bool:
    """Whether a land's shape 4 is the raw saved circle shape.

    An alternate-shape override resolves to ``PadShape.ROUNDED_RECTANGLE`` (4),
    which collides with the raw circle shape (4). A standalone raw circle
    shape is no rounded rectangle, so it gets no rounded corner and no land
    geometry; Altium's Gerber flashes a thermal relief for it, which the Fab
    view draws from the PlaneConnect rule.
    """
    if shape != int(AltiumPadTShape.eCircleShape):
        return False
    return legacy_layer is None or pad._layer_alt_shape_override(legacy_layer) is None


def _pad_corner_radius_percent_e12(
    pad: AltiumPcbPad,
    *,
    layer: PcbContextLayer,
    legacy_layer: PcbLayer | None,
    shape: int,
    affected_ref: str,
) -> ResolvedWinningValue[int] | None:
    if shape != int(PadShape.ROUNDED_RECTANGLE):
        return None
    source_layer = legacy_layer
    if source_layer is None:
        if layer.side is PcbLayerFace.TOP:
            source_layer = PcbLayer.TOP
        elif layer.side is PcbLayerFace.BOTTOM:
            source_layer = PcbLayer.BOTTOM
        else:
            source_layer = PcbLayer.MID1
    # A paste or solder-mask layer takes its side's corner, as its size and
    # shape do.
    source_layer = pad._layer_shape_body_layer(source_layer)
    exact = pad.exact_corner_radius_percent_on_layer(source_layer)
    if exact is not None:
        percent_e12 = _exact_decimal_scaled_int(
            str(exact),
            decimal_places=12,
            affected_ref=affected_ref,
            field_name=f"{source_layer.name} corner radius percentage",
            invalid_description="finite decimal percentage",
            fractional_description="not exactly representable at e12",
        )
        return stored_winning_value(percent_e12)
    layer_index = source_layer.value - 1
    percent = (
        int(pad.corner_radius[layer_index])
        if 0 <= layer_index < len(pad.corner_radius)
        else 0
    )
    return stored_winning_value(percent * 10**12)


def _legacy_pad_layer(layer: PcbContextLayer) -> PcbLayer | None:
    return layer.ref.legacy_layer


def _pad_land_size(
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    legacy_layer: PcbLayer | None,
) -> tuple[int, int]:
    if legacy_layer is not None:
        return pad._layer_size(legacy_layer)
    if layer.side is PcbLayerFace.TOP:
        return int(pad.top_width), int(pad.top_height)
    if layer.side is PcbLayerFace.BOTTOM:
        return int(pad.bot_width), int(pad.bot_height)
    return int(pad.mid_width), int(pad.mid_height)


def _pad_land_shape(
    pad: AltiumPcbPad,
    layer: PcbContextLayer,
    legacy_layer: PcbLayer | None,
) -> int:
    if legacy_layer is not None:
        return pad._layer_shape(legacy_layer)
    if layer.side is PcbLayerFace.TOP:
        return int(pad.top_shape)
    if layer.side is PcbLayerFace.BOTTOM:
        return int(pad.bot_shape)
    return int(pad.mid_shape)


def _mode2_full_stack_land_row(
    pad: AltiumPcbPad, layer: PcbLayer | None
) -> tuple[int, int, int] | None:
    if layer is None or pad._layer_alt_shape_override(layer) is not None:
        return None
    rows = _mode2_layer_rows(pad)
    if rows is None:
        return None
    code = -1 if layer is PcbLayer.BOTTOM else layer.value
    row = next((candidate for candidate in rows if candidate[0] == code), None)
    if row is not None:
        return (row[3], row[4], row[2])
    # A layer the table leaves out keeps its stack size in the base alias
    # row's shape: the inner layers take the alias's octagon or rectangle
    # at the middle body's and lane 0's sizes (Rust `with_copper_rows`).
    alias = next(
        (
            candidate
            for candidate in reversed(pad.full_stack_layer_entries)
            if candidate[0] == _FULL_STACK_BASE_ALIAS
            and candidate[1] == _FULL_STACK_AUXILIARY_FLAGS
        ),
        None,
    )
    if alias is None:
        return None
    width, height = pad._layer_size(layer)
    return (width, height, alias[2])


_FULL_STACK_AUXILIARY_FLAGS = 384
# The base alias row's layer code (0x01800004).
_FULL_STACK_BASE_ALIAS = 4


def _mode2_layer_rows(
    pad: AltiumPcbPad,
) -> list[tuple[int, int, int, int, int, int]] | None:
    """The full-stack rows that give a layer's land.

    Each row names its layer by code (Top 1, Mid1 2 to Mid30 31, Bottom -1);
    auxiliary rows (flags 384) give none, and a layer the table leaves out
    keeps the pad's stack size, as Altium draws it (the Pads6 record notes,
    "Full-Stack Pads"). Tables may list every
    layer or only some: Altium saves auxiliary, Top and Bottom rows, or only
    some of them.
    """

    entries = pad.full_stack_layer_entries
    if pad.pad_mode != 2 or not entries:
        return None
    return [row for row in entries if row[1] != _FULL_STACK_AUXILIARY_FLAGS]


def _via_copper_span(
    start_ref: PcbLayerRef,
    end_ref: PcbLayerRef,
    layer_stack: PcbLayerContext,
    affected_ref: str,
) -> tuple[PcbContextLayer, ...]:
    copper = tuple(
        layer for layer in layer_stack.layers if layer.kind.is_copper and layer.physical
    )
    refs = tuple(layer.ref for layer in copper)
    try:
        start = refs.index(start_ref)
        end = refs.index(end_ref)
    except ValueError as exc:
        raise PcbResolvedInputError(
            "unresolved_layer", f"{affected_ref} via span endpoint is absent"
        ) from exc
    lo, hi = sorted((start, end))
    return copper[lo : hi + 1]


def resolve_via_copper_span(
    via: AltiumPcbVia,
    layer_stack: PcbLayerContext,
) -> tuple[PcbContextLayer, ...]:
    """Return the physical copper rows intersected by one stored via span."""

    start_ref, end_ref = via.layer_span_refs()
    return _via_copper_span(start_ref, end_ref, layer_stack, "selected via")


def resolve_via_land_for_layer(
    via: AltiumPcbVia,
    layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
    span_of: Callable[[AltiumPcbVia, PcbLayerContext], tuple[PcbContextLayer, ...]]
    | None = None,
) -> ResolvedViaLandInput | None:
    """Resolve one via land, with span and removed-pad semantics.

    The land is the via's size on the layer in its stack mode
    (``via_size_on_layer``). A land saved with no size is drawn as large as
    the hole: Altium's Gerbers flash a hole-sized circle on each inner layer
    of a top-middle-bottom via whose middle size is 0, and on the zero-size
    entries an external stack keeps. ``span_of`` finds the via's copper span
    (``resolve_via_copper_span``), as a view that keeps its vias' spans does.
    """

    _require_selected_copper_layer(layer)
    span = (span_of or resolve_via_copper_span)(via, layer_stack)
    if all(candidate.ref != layer.ref for candidate in span):
        return None
    slot = _via_slot(layer)
    if slot is not None and slot < len(via.is_pad_removed) and via.is_pad_removed[slot]:
        return None
    diameter = via_size_on_layer(via, layer)
    if diameter <= 0:
        diameter = int(via.hole_size)
    state = PcbPrimitiveLayerState(
        ref=layer.ref,
        source_field="via_span_expansion",
        stored_legacy_layer_id=layer.ref.legacy_layer_id,
        stored_v7_saved_layer_id=layer.ref.v7_saved_layer_id,
    )
    return ResolvedViaLandInput(
        layer=_expanded_layer_binding(state, layer, layer_stack),
        diameter_source_units=stored_winning_value(diameter),
    )


def via_size_on_layer(via: AltiumPcbVia, layer: PcbContextLayer) -> int:
    """A via's saved land size on one copper layer, as Altium reads its stack.

    Altium's via reader reads the 32 saved diameters by the stack mode (the
    Vias6 record notes, "Admitted Native Layout And Framing"):
    Simple takes the Top slot for every layer, or the core diameter where that
    slot is not positive or is below the hole; LocalStack (top, middle,
    bottom) takes the Top slot on Top, the Bottom slot on Bottom and the Mid1
    slot on every inner layer; ExternalStack takes each layer's own slot, and
    each saved stack row then sets the size on its V7 layer. A layer with no
    slot and no row (a Mid-Layer past 30) takes the core diameter.
    """

    if via.via_mode == PcbViaMode.SIMPLE:
        top = _via_slot_size(via, 0)
        return top if top > 0 and top >= via.hole_size else int(via.diameter)
    slot = _via_slot(layer)
    if via.via_mode == PcbViaMode.LOCAL_STACK:
        return _via_slot_size(via, slot if slot in (0, 31) else 1)
    rows = {layer_id: size for layer_id, size, _ in via.external_stack_entries}
    v7_id = layer.ref.v7_saved_layer_id
    if v7_id is not None and v7_id in rows:
        return int(rows[v7_id])
    return _via_slot_size(via, slot)


def _via_slot_size(via: AltiumPcbVia, slot: int | None) -> int:
    """The via's saved diameter in ``slot``, or its core diameter for a layer
    with no slot."""

    if slot is None or slot >= len(via.diameter_by_layer):
        return int(via.diameter)
    return int(via.diameter_by_layer[slot])


def _via_slot(layer: PcbContextLayer) -> int | None:
    """The layer's index in the via's 32 saved diameters (Top, Mid-Layers 1
    to 30, Bottom), or None for any other layer."""

    legacy_layer = _legacy_pad_layer(layer)
    if legacy_layer is None or not PcbLayer.TOP <= legacy_layer <= PcbLayer.BOTTOM:
        return None
    return legacy_layer.value - 1


def _resolved_layer_binding(
    state: PcbPrimitiveLayerState,
    *,
    selected_layer: PcbContextLayer,
    layer_stack: PcbLayerContext,
) -> ResolvedLayerBinding:
    return ResolvedLayerBinding(
        layer_ref=state.ref,
        layer_key=layer_key(selected_layer),
        source_field=state.source_field,
        stored_legacy_layer_id=state.stored_legacy_layer_id,
        stored_v7_saved_layer_id=state.stored_v7_saved_layer_id,
        applicable_substack_refs=_applicable_substack_refs(selected_layer, layer_stack),
        applicable_region_stack_refs=_applicable_region_stack_refs(
            selected_layer, layer_stack
        ),
    )


def _applicable_substack_refs(
    selected_layer: PcbContextLayer, layer_stack: PcbLayerContext
) -> tuple[str, ...]:
    return tuple(
        substack.source_ref
        for substack in active_substacks(layer_stack)
        if any(
            layer_stack.layer(layer_id).ref == selected_layer.ref
            for layer_id in substack.layers
        )
    )


def _applicable_region_stack_refs(
    selected_layer: PcbContextLayer, layer_stack: PcbLayerContext
) -> tuple[str, ...]:
    refs: list[str] = []
    for region in layer_stack.board_regions:
        if region.substack is None:
            continue
        substack = layer_stack.substack(region.substack)
        if substack.source_ref and any(
            layer_stack.layer(layer_id).ref == selected_layer.ref
            for layer_id in substack.layers
        ):
            refs.append(substack.source_ref)
    return tuple(refs)


def _diagnostic_id(code: str, affected_ref: str, detail: str) -> str:
    digest = hashlib.sha256(
        # codec: hash input
        f"{code}\0{affected_ref}\0{detail}".encode("utf-8")
    ).hexdigest()[:20]
    return f"diagnostic.{code}.{digest}"


__all__ = (
    "ClearanceRuleKind",
    "DifferentialPairFacts",
    "PadRuleMaskCaches",
    "ComponentSide",
    "CoordinateFrame",
    "PcbResolvedInputError",
    "PlaneConnectPrimitiveKind",
    "PlaneConnectStyle",
    "PrimitiveCacheState",
    "PrimitiveMaskObjectKind",
    "PolygonConnectPrimitiveKind",
    "PolygonReliefAngleDegrees",
    "ResolvedArcInput",
    "ResolvedClearancePairAuthority",
    "ResolvedLayerBinding",
    "ResolvedPadLandInput",
    "ResolvedPasteMaskInput",
    "ResolvedPasteMaskSideInput",
    "ResolvedPlaneConnectSettingsAuthority",
    "ResolvedPolygonConnectSettingsAuthority",
    "ResolvedPrimitiveMaskExpansion",
    "ResolvedProfileContourInput",
    "ResolvedSolderMaskInput",
    "ResolvedSolderMaskSideInput",
    "ResolvedViaLandInput",
    "ResolvedWinningValue",
    "SolderMaskMode",
    "WinningValueSource",
    "pad_rule_mask_caches",
    "resolve_pad_land_for_layer",
    "resolve_primitive_mask_expansion",
    "resolve_profile_contours",
    "resolve_via_copper_span",
    "resolve_via_land_for_layer",
    "stored_winning_value",
)
