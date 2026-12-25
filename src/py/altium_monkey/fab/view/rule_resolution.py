"""Evaluate the bounded PCB rule subset used by manufacturing resolution."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from functools import lru_cache
from typing import Literal

from altium_monkey.altium_pcb_rule import AltiumPcbRule
from altium_monkey.altium_pcb_rule_scope_expression import (
    _ScopeExpressionSyntaxError,
    _ascii_fold,
    _wildcard_match,
)
from altium_monkey.altium_text_helpers import ordinal_upper
from altium_monkey.fab.view.rule_scope_subset import (
    _CompiledScope,
    _LengthUnit,
    _ScopeConstant,
    _ScopeLength,
    _ScopeNegation,
    _ScopeRefusal,
    _ScopeTerm,
    _compile_scope_text,
)


ManufacturingRuleObjectKind = Literal[
    "arc",
    "track",
    "pad",
    "smd_pad",
    "th_pad",
    "via",
    "fill",
    "polygon",
    "region",
    "text",
    "hole",
    "plane",
    "outline_edge",
    "cavity_edge",
    "cutout_edge",
    "split_barrier",
    "split_continuation",
    "net",
    "differential_pair",
    "xsignal",
]
ManufacturingRuleNetRelationship = Literal[
    "same_net",
    "different_nets",
    "same_diff_pair",
    "different_diff_pairs",
    "not_applicable",
]
ManufacturingRuleLayerRelationship = Literal["same_layer", "adjacent_layer"]
ManufacturingRuleCopperLayer = Literal["signal", "plane", "multi_layer", "non_copper"]
ManufacturingRuleLayerPosition = Literal[
    "top", "bottom", "mid", "multi_layer", "silkscreen", "other"
]
ManufacturingRuleViaKind = Literal["thru", "buried", "micro"]
ManufacturingRuleHoleShape = Literal["round", "slot", "square"]
ManufacturingRuleBoardUnit = Literal["imperial", "metric"]


@dataclass(frozen=True)
class ManufacturingRulePadLayerGeometry:
    """Pad land shape, size, and corner radius percent on one layer."""

    shape_name: str
    x_source_units: int
    y_source_units: int
    corner_percent: int = 0


@dataclass(frozen=True)
class ManufacturingRulePadGeometry:
    """Per-layer pad geometry for PadShape_*, PadXSize_*, PadYSize_*, Pad_CornerRadius_*."""

    all_layers: ManufacturingRulePadLayerGeometry | None = None
    top_layer: ManufacturingRulePadLayerGeometry | None = None
    bottom_layer: ManufacturingRulePadLayerGeometry | None = None
    mid_layers: tuple[tuple[int, ManufacturingRulePadLayerGeometry], ...] = ()

    def on(self, layer: str) -> ManufacturingRulePadLayerGeometry | None:
        if layer == "all_layers":
            return self.all_layers or self.top_layer or self.bottom_layer
        if layer == "top_layer":
            return self.top_layer or self.all_layers
        if layer == "bottom_layer":
            return self.bottom_layer or self.all_layers
        if layer.startswith("mid_layer_"):
            idx = int(layer[len("mid_layer_") :])
            for mid_idx, fact in self.mid_layers:
                if mid_idx == idx:
                    return fact
            return self.all_layers
        return None


_MANUFACTURING_RULE_OBJECT_KINDS = frozenset(
    {
        "arc",
        "track",
        "pad",
        "smd_pad",
        "th_pad",
        "via",
        "fill",
        "polygon",
        "region",
        "text",
        "hole",
        "plane",
        "outline_edge",
        "cavity_edge",
        "cutout_edge",
        "split_barrier",
        "split_continuation",
        "net",
        "differential_pair",
        "xsignal",
    }
)
_MANUFACTURING_RULE_NET_RELATIONSHIPS = frozenset(
    {
        "same_net",
        "different_nets",
        "same_diff_pair",
        "different_diff_pairs",
        "not_applicable",
    }
)
_MANUFACTURING_RULE_LAYER_RELATIONSHIPS = frozenset({"same_layer", "adjacent_layer"})


@dataclass
class PcbRuleResolutionError(ValueError):
    """Stable failure while selecting a manufacturing rule."""

    code: str
    detail: str


@dataclass(frozen=True)
class ManufacturingRuleQuery:
    """Primitive facts supported by the first manufacturing rule evaluator."""

    object_kind: ManufacturingRuleObjectKind
    locked: bool = False
    testpoint_top: bool = False
    testpoint_bottom: bool = False
    net_name: str | None = None
    layer_name: str | None = None
    net_class_names: tuple[str, ...] | None = None
    net_class_authority_names: tuple[str, ...] | None = None
    component_class_names: tuple[str, ...] | None = None
    component_class_authority_names: tuple[str, ...] | None = None
    polygon_definition_name: str | None = None
    polygon_definition_authority_names: tuple[str, ...] | None = None
    component_ownership_exact: bool = False
    component_designator: str | None = None
    component_footprint: str | None = None
    # Facts for the predicates Altium's full scope grammar reaches. None means
    # not known: a scope that needs the fact is refused, never guessed.
    # in_component: the object has a component owner (InAnyComponent).
    in_component: bool | None = None
    # in_any_net: the object is on a net; a net_name implies it (IsFree).
    in_any_net: bool | None = None
    # keepout: the keepout flag is set or the object is on the Keep-Out
    # layer (IsKeepOut).
    keepout: bool | None = None
    # copper_layer: the kind of the object's own layer; a through pad or via
    # is on multi_layer (OnCopper, InPolygon).
    copper_layer: ManufacturingRuleCopperLayer | None = None
    # in_polygon: a polygon pour owns the primitive (InPolygon, InPoly).
    in_polygon: bool | None = None
    # polygon_owner_name: the owning pour's name when it is a signal-layer
    # pour (InNamedPolygon).
    polygon_owner_name: str | None = None
    # pad classes the pad belongs to, a superclass such as All Pads
    # included, and every pad class name on the board (InPadClass).
    pad_class_names: tuple[str, ...] | None = None
    pad_class_authority_names: tuple[str, ...] | None = None
    # InRegion* reads a pad's or via's location and any other object's
    # bounding rectangle (left, bottom, right, top), in mils.
    location_mils: tuple[float, float] | None = None
    bounding_rectangle_mils: tuple[float, float, float, float] | None = None
    # Board origin (Board6 ORIGINX/ORIGINY) in mils for InRegionRelative.
    board_origin_mils: tuple[float, float] | None = None
    # differential_pair_known: the differential pair facts are supplied;
    # differential_pair_name is the pair of the object's net (None: none),
    # and differential_pair_class_names the differential pair classes that
    # hold it, superclasses included (InAnyDifferentialPair,
    # InDifferentialPair, InDifferentialPairClass).
    differential_pair_known: bool = False
    differential_pair_name: str | None = None
    differential_pair_class_names: tuple[str, ...] = ()
    # pad_plated: a drilled pad's plating (PadIsPlated).
    pad_plated: bool | None = None
    # pad_name: a pad's name, '<component>-<designator>' or
    # 'Free-<designator>' (HasPad).
    pad_name: str | None = None
    # The fabrication and assembly test point flags of each side
    # (IsFabTestpoint, IsAssyTestpoint).
    fab_testpoint_top: bool | None = None
    fab_testpoint_bottom: bool | None = None
    assy_testpoint_top: bool | None = None
    assy_testpoint_bottom: bool | None = None
    # The length fields, in source units: a via's diameter (ViaSize,
    # ViaDiameter) and a pad's or via's hole, 0 for a pad saved without one
    # (HoleSize, Hole, HoleDiameter).
    via_diameter_source_units: int | None = None
    hole_source_units: int | None = None
    # The board's unit (Board6 DISPLAYUNIT), in which a bare length reads.
    board_unit: ManufacturingRuleBoardUnit | None = None
    # Extended facts for DRC and PCB scope predicates.
    layer_position: ManufacturingRuleLayerPosition | None = None
    layer_class_names: tuple[str, ...] | None = None
    polygon_class_names: tuple[str, ...] | None = None
    is_stitching_via: bool | None = None
    via_kind: ManufacturingRuleViaKind | None = None
    hole_shape: ManufacturingRuleHoleShape | None = None
    drill_layer_pairs: tuple[str, ...] | None = None
    is_board_cutout: bool | None = None
    union_names: tuple[str, ...] | None = None
    within_rooms: tuple[str, ...] | None = None
    touches_rooms: tuple[str, ...] | None = None
    pad_designator: str | None = None
    width_source_units: int | None = None
    pad_geometry: ManufacturingRulePadGeometry | None = None
    xsignal_known: bool = False
    xsignal_names: tuple[str, ...] = ()
    xsignal_class_names: tuple[str, ...] = ()
    xnet_names: tuple[str, ...] = ()
    xnet_class_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _validate_rule_query(self)

    @property
    def is_testpoint(self) -> bool:
        """Return whether either board side marks the primitive as a testpoint."""

        return self.testpoint_top or self.testpoint_bottom


@dataclass(frozen=True)
class ManufacturingBinaryRuleQuery:
    """Complete two-occurrence context for bounded binary rule selection."""

    first_occurrence_ref: str
    first: ManufacturingRuleQuery
    first_layer_occurrence_ref: str
    second_occurrence_ref: str
    second: ManufacturingRuleQuery
    second_layer_occurrence_ref: str
    region_or_substack_ref: str
    net_relationship: ManufacturingRuleNetRelationship
    layer_relationship: ManufacturingRuleLayerRelationship

    def __post_init__(self) -> None:
        _validate_binary_query_references(self)
        _validate_binary_query_primitives(self)
        _validate_binary_query_relationships(self)
        _validate_binary_query_layer_consistency(self)


def _validate_rule_query(query: ManufacturingRuleQuery) -> None:
    if (
        not isinstance(query.object_kind, str)
        or query.object_kind not in _MANUFACTURING_RULE_OBJECT_KINDS
    ):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid object kind {query.object_kind!r}",
        )
    _validate_boolean_facts(query)
    if query.copper_layer is not None and query.copper_layer not in {
        "signal",
        "plane",
        "multi_layer",
        "non_copper",
    }:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid copper layer {query.copper_layer!r}",
        )
    if query.board_unit not in {None, "imperial", "metric"}:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid board unit {query.board_unit!r}",
        )
    _validate_optional_query_names(query)
    _validate_ownership_facts(query)
    _validate_extent(query)


def _validate_boolean_facts(query: ManufacturingRuleQuery) -> None:
    boolean_facts = {
        "locked": query.locked,
        "testpoint_top": query.testpoint_top,
        "testpoint_bottom": query.testpoint_bottom,
        "component_ownership_exact": query.component_ownership_exact,
    }
    invalid = [name for name, value in boolean_facts.items() if type(value) is not bool]
    optional_booleans = {
        "in_component": query.in_component,
        "in_any_net": query.in_any_net,
        "keepout": query.keepout,
        "in_polygon": query.in_polygon,
    }
    invalid.extend(
        name
        for name, value in optional_booleans.items()
        if value is not None and type(value) is not bool
    )
    if invalid:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid boolean facts: {', '.join(invalid)}",
        )


def _validate_optional_query_names(query: ManufacturingRuleQuery) -> None:
    optional_names = {
        "net_name": query.net_name,
        "layer_name": query.layer_name,
        "component_designator": query.component_designator,
        "component_footprint": query.component_footprint,
        "polygon_definition_name": query.polygon_definition_name,
        "polygon_owner_name": query.polygon_owner_name,
    }
    invalid_names = [
        name
        for name, value in optional_names.items()
        if value is not None and (type(value) is not str or not value.strip())
    ]
    if invalid_names:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid named facts: {', '.join(invalid_names)}",
        )
    if not query.component_ownership_exact and (
        query.component_designator is not None or query.component_footprint is not None
    ):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "component names require exact component ownership evidence",
        )
    _validate_query_classes(query)
    _validate_polygon_definition_query_names(query)


def _validate_query_classes(query: ManufacturingRuleQuery) -> None:
    _validate_class_query_names(
        query.net_class_names, query.net_class_authority_names, "net-class"
    )
    if query.component_class_names is not None and not query.component_ownership_exact:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "component-class facts require exact component ownership evidence",
        )
    _validate_class_query_names(
        query.component_class_names,
        query.component_class_authority_names,
        "component-class",
    )
    _validate_class_query_names(
        query.pad_class_names, query.pad_class_authority_names, "pad-class"
    )


def _validate_ownership_facts(query: ManufacturingRuleQuery) -> None:
    if query.in_component is not None and not query.component_ownership_exact:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "component ownership facts require exact component ownership evidence",
        )
    if query.in_component is False and (
        query.component_designator is not None or query.component_footprint is not None
    ):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "an object outside every component has no component names",
        )
    if query.polygon_owner_name is not None and query.in_polygon is not True:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "a polygon owner name requires an object in a polygon",
        )
    if query.net_name is not None and query.in_any_net is False:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "an object with a net name is on a net",
        )


def _validate_extent(query: ManufacturingRuleQuery) -> None:
    location = query.location_mils
    rectangle = query.bounding_rectangle_mils
    origin = query.board_origin_mils
    if location is not None and not _finite_numbers(location, 2):
        raise PcbRuleResolutionError(
            "invalid_rule_query", "location must be two finite numbers"
        )
    if origin is not None and not _finite_numbers(origin, 2):
        raise PcbRuleResolutionError(
            "invalid_rule_query", "board origin must be two finite numbers"
        )
    if rectangle is None:
        return
    if not _finite_numbers(rectangle, 4) or not (
        rectangle[0] <= rectangle[2] and rectangle[1] <= rectangle[3]
    ):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "bounding rectangle must be four finite numbers, low corner first",
        )


def _finite_numbers(values: tuple[float, ...], count: int) -> bool:
    return (
        type(values) is tuple
        and len(values) == count
        and all(
            type(value) in {int, float} and math.isfinite(value) for value in values
        )
    )


def _validate_polygon_definition_query_names(query: ManufacturingRuleQuery) -> None:
    name = query.polygon_definition_name
    authority = query.polygon_definition_authority_names
    if authority is None:
        if name is None:
            return
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "polygon definition name requires exact name authority",
        )
    if query.object_kind != "polygon":
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "polygon definition names require a polygon query occurrence",
        )
    if type(authority) is not tuple or any(
        type(value) is not str or not value.strip() for value in authority
    ):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "manufacturing rule query has invalid polygon definition authority",
        )
    if name is not None and _ascii_fold(name) not in {
        _ascii_fold(value) for value in authority
    }:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            "polygon definition name must belong to the supplied name authority",
        )


def _validate_class_query_names(
    memberships: tuple[str, ...] | None,
    authority: tuple[str, ...] | None,
    label: str,
) -> None:
    if (memberships is None) != (authority is None):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"{label} memberships and authority names must be supplied together",
        )
    if memberships is None or authority is None:
        return
    authority_names = _folded_query_name_set(authority)
    membership_names = _folded_query_name_set(memberships)
    if authority_names is None or membership_names is None:
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid {label} facts",
        )
    if not membership_names.issubset(authority_names):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"{label} memberships must belong to the supplied class authority",
        )


@lru_cache(maxsize=4096)
def _folded_query_name_set(values: tuple[str, ...]) -> frozenset[str] | None:
    if type(values) is not tuple:
        return None
    if any(type(value) is not str or not value.strip() for value in values):
        return None
    normalized = tuple(_ascii_fold(value) for value in values)
    folded = frozenset(normalized)
    if len(folded) != len(normalized):
        return None
    return folded


def _valid_query_name_tuple(values: tuple[str, ...]) -> bool:
    if type(values) is not tuple:
        return False
    return _folded_query_name_set(values) is not None


def _validate_binary_query_references(query: ManufacturingBinaryRuleQuery) -> None:
    refs = {
        "first occurrence": query.first_occurrence_ref,
        "first layer occurrence": query.first_layer_occurrence_ref,
        "second occurrence": query.second_occurrence_ref,
        "second layer occurrence": query.second_layer_occurrence_ref,
        "region or substack": query.region_or_substack_ref,
    }
    missing = [
        label
        for label, value in refs.items()
        if not isinstance(value, str) or not value.strip()
    ]
    if missing:
        raise PcbRuleResolutionError(
            "invalid_binary_rule_query",
            f"binary rule query is missing {', '.join(missing)}",
        )
    if query.first_occurrence_ref == query.second_occurrence_ref:
        raise PcbRuleResolutionError(
            "invalid_binary_rule_query",
            "binary rule query requires two distinct occurrences",
        )


def _validate_binary_query_primitives(query: ManufacturingBinaryRuleQuery) -> None:
    if not isinstance(query.first, ManufacturingRuleQuery) or not isinstance(
        query.second, ManufacturingRuleQuery
    ):
        raise PcbRuleResolutionError(
            "invalid_binary_rule_query",
            "binary rule query requires two validated primitive queries",
        )


def _validate_binary_query_relationships(query: ManufacturingBinaryRuleQuery) -> None:
    if (
        not isinstance(query.net_relationship, str)
        or query.net_relationship not in _MANUFACTURING_RULE_NET_RELATIONSHIPS
    ):
        raise PcbRuleResolutionError(
            "invalid_binary_rule_query",
            f"binary rule query has invalid net relationship {query.net_relationship!r}",
        )
    if (
        not isinstance(query.layer_relationship, str)
        or query.layer_relationship not in _MANUFACTURING_RULE_LAYER_RELATIONSHIPS
    ):
        raise PcbRuleResolutionError(
            "invalid_binary_rule_query",
            f"binary rule query has invalid layer relationship {query.layer_relationship!r}",
        )


def _validate_binary_query_layer_consistency(
    query: ManufacturingBinaryRuleQuery,
) -> None:
    layers_are_same = (
        query.first_layer_occurrence_ref == query.second_layer_occurrence_ref
    )
    if layers_are_same != (query.layer_relationship == "same_layer"):
        raise PcbRuleResolutionError(
            "invalid_binary_rule_query",
            "binary rule layer relationship contradicts its exact layer occurrences",
        )


_MAX_SCOPE_DIAGNOSTIC_SOURCE_CHARS = 240


def select_manufacturing_rule(
    rules: Iterable[AltiumPcbRule],
    *,
    rule_kind: str,
    query: ManufacturingRuleQuery,
    skipped: list[PcbRuleResolutionError] | None = None,
) -> AltiumPcbRule | None:
    """The first enabled rule of ``rule_kind``, in Altium's ascending
    priority, whose first scope includes the object.

    Altium walks the rules in priority order and stops at the first match,
    so a lower-priority rule is never evaluated once one applies. Its unary
    selector tests the first scope alone; the second scope is never
    evaluated (the Rules6 record notes, "Rule scopes"). A rule that cannot be
    evaluated for this object (its scope, enabled state or priority) is passed
    over and appended
    to ``skipped``: it costs only this object's choice, which the caller
    reports as a warning.
    """

    return _first_matching_rule(
        rules, rule_kind, lambda rule: _rule_applies(rule, query), skipped
    )


def select_manufacturing_binary_rule(
    rules: Iterable[AltiumPcbRule],
    *,
    rule_kind: str,
    query: ManufacturingBinaryRuleQuery,
    skipped: list[PcbRuleResolutionError] | None = None,
) -> AltiumPcbRule | None:
    """The first enabled rule of ``rule_kind``, in priority order, that
    takes the pair, as Altium's binary rule lookup does: its
    subscope admits the pair, then its first and second scopes include the
    objects one way round or the other. Only a two-object rule kind has a
    subscope (``_TWO_OBJECT_RULE_KINDS``). Unevaluable rules are passed over
    as for ``select_manufacturing_rule``."""

    return _first_matching_rule(
        rules, rule_kind, lambda rule: _binary_rule_applies(rule, query), skipped
    )


_NET_SCOPE_ACCEPTED: dict[str, ManufacturingRuleNetRelationship | None] = {
    "anynet": None,
    "enetscope_anynet": None,
    "differentnets": "different_nets",
    "enetscope_differentnetsonly": "different_nets",
    "samenet": "same_net",
    "samenetonly": "same_net",
    "enetscope_samenetonly": "same_net",
    "differentdiffpairs": "different_diff_pairs",
    "differentpairs": "different_diff_pairs",
    "enetscope_differentdiffpairsonly": "different_diff_pairs",
    "samediffpairs": "same_diff_pair",
    "samediffpair": "same_diff_pair",
    "enetscope_samediffpaironly": "same_diff_pair",
}

_LAYER_KIND_ACCEPTED: dict[str, ManufacturingRuleLayerRelationship] = {
    "samelayer": "same_layer",
    "erulelayerkind_samelayer": "same_layer",
    "adjacentlayer": "adjacent_layer",
    "adjacentlayers": "adjacent_layer",
    "erulelayerkind_adjacentlayer": "adjacent_layer",
}


def _query_signature_without_extent(
    query: ManufacturingRuleQuery,
) -> tuple[object, ...]:
    """Complete hashable signature of every rule-query field except geometry extent."""
    return (
        query.object_kind,
        query.locked,
        query.testpoint_top,
        query.testpoint_bottom,
        query.net_name,
        query.layer_name,
        query.net_class_names,
        query.net_class_authority_names,
        query.component_class_names,
        query.component_class_authority_names,
        query.polygon_definition_name,
        query.polygon_definition_authority_names,
        query.component_ownership_exact,
        query.component_designator,
        query.component_footprint,
        query.in_component,
        query.in_any_net,
        query.keepout,
        query.copper_layer,
        query.in_polygon,
        query.polygon_owner_name,
        query.pad_class_names,
        query.pad_class_authority_names,
        query.differential_pair_known,
        query.differential_pair_name,
        query.differential_pair_class_names,
        query.pad_plated,
        query.pad_name,
        query.fab_testpoint_top,
        query.fab_testpoint_bottom,
        query.assy_testpoint_top,
        query.assy_testpoint_bottom,
        query.via_diameter_source_units,
        query.hole_source_units,
        query.board_unit,
        query.layer_position,
        query.layer_class_names,
        query.polygon_class_names,
        query.is_stitching_via,
        query.via_kind,
        query.hole_shape,
        query.drill_layer_pairs,
        query.is_board_cutout,
        query.union_names,
        query.within_rooms,
        query.touches_rooms,
        query.pad_designator,
        query.width_source_units,
        query.pad_geometry,
        query.xsignal_known,
        query.xsignal_names,
        query.xsignal_class_names,
        query.xnet_names,
        query.xnet_class_names,
    )


class _PreparedRuleSetBase:
    """Shared query-signature cache behavior for prepared rule sets."""

    __slots__ = ()

    _query_sig_cache: dict[int, tuple[ManufacturingRuleQuery, object]]
    _uses_region_extent: bool

    def _query_sig(self, query: ManufacturingRuleQuery) -> object:
        qid = id(query)
        cached = self._query_sig_cache.get(qid)
        if cached is not None and cached[0] is query:
            return cached[1]
        sig: object = (
            query
            if self._uses_region_extent
            else _query_signature_without_extent(query)
        )
        self._query_sig_cache[qid] = (query, sig)
        return sig


class PreparedBinaryRuleSet(_PreparedRuleSetBase):
    """Pre-ordered enabled binary rules of one kind with sound scope/selection caching."""

    __slots__ = (
        "_check_subscope",
        "_entries",
        "_initial_skipped",
        "_is_clearance",
        "_query_sig_cache",
        "_scope_cache",
        "_select_cache",
        "_uses_region_extent",
        "rules",
    )

    def __init__(self, rules: Iterable[AltiumPcbRule], rule_kind: str) -> None:
        expected_kind = rule_kind.strip().casefold()
        self._check_subscope = expected_kind in _TWO_OBJECT_RULE_KINDS
        self._is_clearance = expected_kind == "clearance"
        initial_skipped: list[PcbRuleResolutionError] = []
        ordered = _rules_in_priority_order(rules, rule_kind, initial_skipped)
        self._initial_skipped = tuple(initial_skipped)
        self.rules: tuple[AltiumPcbRule, ...] = tuple(ordered)
        self._uses_region_extent = any(
            "inregion" in rule.scope1_expression.casefold()
            or "inregion" in rule.scope2_expression.casefold()
            for rule in ordered
        )
        entries: list[
            tuple[
                AltiumPcbRule,
                ManufacturingRuleNetRelationship | None | PcbRuleResolutionError,
                ManufacturingRuleLayerRelationship | PcbRuleResolutionError | None,
                bool,
                bool,
            ]
        ] = []
        for rule in ordered:
            net_req: (
                ManufacturingRuleNetRelationship | None | PcbRuleResolutionError
            ) = None
            layer_req: (
                ManufacturingRuleLayerRelationship | PcbRuleResolutionError | None
            ) = None
            if self._check_subscope:
                n_norm = "".join(rule.net_scope.strip().casefold().split())
                if n_norm in _NET_SCOPE_ACCEPTED:
                    net_req = _NET_SCOPE_ACCEPTED[n_norm]
                else:
                    net_req = PcbRuleResolutionError(
                        "unsupported_rule_subscope",
                        f"{_rule_label(rule)} has unsupported net scope {rule.net_scope!r}",
                    )
                l_norm = "".join(rule.layer_kind.strip().casefold().split())
                if l_norm in _LAYER_KIND_ACCEPTED:
                    layer_req = _LAYER_KIND_ACCEPTED[l_norm]
                else:
                    layer_req = PcbRuleResolutionError(
                        "unsupported_rule_subscope",
                        f"{_rule_label(rule)} has unsupported layer kind {rule.layer_kind!r}",
                    )
            s1_all = rule.scope1_expression.strip().casefold() == "all"
            s2_all = rule.scope2_expression.strip().casefold() == "all"
            entries.append((rule, net_req, layer_req, s1_all, s2_all))
        self._entries = tuple(entries)
        self._query_sig_cache: dict[int, tuple[ManufacturingRuleQuery, object]] = {}
        self._scope_cache: dict[
            object, dict[tuple[int, int], bool | PcbRuleResolutionError]
        ] = {}
        self._select_cache: dict[
            tuple[
                object,
                object,
                ManufacturingRuleNetRelationship,
                ManufacturingRuleLayerRelationship,
            ],
            tuple[AltiumPcbRule | None, tuple[PcbRuleResolutionError, ...]],
        ] = {}

    def _eval_side(
        self,
        rule_idx: int,
        side: int,
        rule: AltiumPcbRule,
        query: ManufacturingRuleQuery,
        query_sig: object,
        is_all: bool,
    ) -> bool:
        if is_all:
            return True
        per_q = self._scope_cache.get(query_sig)
        if per_q is None:
            per_q = {}
            self._scope_cache[query_sig] = per_q
        key = (rule_idx, side)
        cached = per_q.get(key)
        if cached is not None:
            if isinstance(cached, PcbRuleResolutionError):
                raise cached
            return cached
        expr = rule.scope1_expression if side == 0 else rule.scope2_expression
        try:
            res = _evaluate_scope(expr, query, rule)
        except PcbRuleResolutionError as exc:
            per_q[key] = exc
            raise
        per_q[key] = res
        return res

    def select(
        self,
        first: ManufacturingRuleQuery,
        second: ManufacturingRuleQuery,
        net_relationship: ManufacturingRuleNetRelationship,
        layer_relationship: ManufacturingRuleLayerRelationship,
        skipped: list[PcbRuleResolutionError] | None = None,
    ) -> AltiumPcbRule | None:
        if not self._entries:
            if skipped is not None and self._initial_skipped:
                skipped.extend(self._initial_skipped)
            return None
        sig_first = self._query_sig(first)
        sig_second = self._query_sig(second)
        sel_key = (sig_first, sig_second, net_relationship, layer_relationship)
        cached_sel = self._select_cache.get(sel_key)
        if cached_sel is not None:
            if skipped is not None and cached_sel[1]:
                skipped.extend(cached_sel[1])
            return cached_sel[0]

        local_skipped: list[PcbRuleResolutionError] = (
            list(self._initial_skipped) if self._initial_skipped else []
        )
        check_sub = self._check_subscope
        keepout_bypass = self._is_clearance and (
            first.keepout is True or second.keepout is True
        )
        chosen: AltiumPcbRule | None = None
        for idx, (rule, net_req, layer_req, s1_all, s2_all) in enumerate(self._entries):
            if check_sub and not _prepared_subscope_allows(
                net_req,
                layer_req,
                net_relationship,
                layer_relationship,
                keepout_bypass,
                local_skipped,
            ):
                continue
            try:
                if (
                    self._eval_side(idx, 0, rule, first, sig_first, s1_all)
                    and self._eval_side(idx, 1, rule, second, sig_second, s2_all)
                ) or (
                    self._eval_side(idx, 0, rule, second, sig_second, s1_all)
                    and self._eval_side(idx, 1, rule, first, sig_first, s2_all)
                ):
                    chosen = rule
                    break
            except PcbRuleResolutionError as exc:
                local_skipped.append(exc)
        skipped_tuple = tuple(local_skipped)
        self._select_cache[sel_key] = (chosen, skipped_tuple)
        if skipped is not None and skipped_tuple:
            skipped.extend(skipped_tuple)
        return chosen

    @property
    def initial_skipped(self) -> tuple[PcbRuleResolutionError, ...]:
        """Resolution errors collected while ordering enabled rules."""
        return self._initial_skipped


class PreparedUnaryRuleSet(_PreparedRuleSetBase):
    """Pre-ordered enabled unary rules of one kind with sound scope/selection caching."""

    __slots__ = (
        "_entries",
        "_initial_skipped",
        "_query_sig_cache",
        "_select_cache",
        "_uses_region_extent",
        "rules",
    )

    def __init__(self, rules: Iterable[AltiumPcbRule], rule_kind: str) -> None:
        initial_skipped: list[PcbRuleResolutionError] = []
        ordered = _rules_in_priority_order(rules, rule_kind, initial_skipped)
        self._initial_skipped = tuple(initial_skipped)
        self.rules: tuple[AltiumPcbRule, ...] = tuple(ordered)
        self._uses_region_extent = any(
            "inregion" in rule.scope1_expression.casefold() for rule in ordered
        )
        self._entries: tuple[tuple[AltiumPcbRule, bool], ...] = tuple(
            (rule, rule.scope1_expression.strip().casefold() == "all")
            for rule in ordered
        )
        self._query_sig_cache: dict[int, tuple[ManufacturingRuleQuery, object]] = {}
        self._select_cache: dict[
            object, tuple[AltiumPcbRule | None, tuple[PcbRuleResolutionError, ...]]
        ] = {}

    @property
    def initial_skipped(self) -> tuple[PcbRuleResolutionError, ...]:
        """Resolution errors collected while ordering enabled rules."""
        return self._initial_skipped

    def select(
        self,
        query: ManufacturingRuleQuery,
        skipped: list[PcbRuleResolutionError] | None = None,
    ) -> AltiumPcbRule | None:
        if not self._entries:
            if skipped is not None and self._initial_skipped:
                skipped.extend(self._initial_skipped)
            return None
        sig = self._query_sig(query)
        cached = self._select_cache.get(sig)
        if cached is not None:
            if skipped is not None and cached[1]:
                skipped.extend(cached[1])
            return cached[0]
        local_skipped: list[PcbRuleResolutionError] = (
            list(self._initial_skipped) if self._initial_skipped else []
        )
        chosen: AltiumPcbRule | None = None
        for rule, is_all in self._entries:
            if is_all:
                chosen = rule
                break
            try:
                if _evaluate_scope(rule.scope1_expression, query, rule):
                    chosen = rule
                    break
            except PcbRuleResolutionError as exc:
                local_skipped.append(exc)
        skipped_tuple = tuple(local_skipped)
        self._select_cache[sig] = (chosen, skipped_tuple)
        if skipped is not None and skipped_tuple:
            skipped.extend(skipped_tuple)
        return chosen


def _first_matching_rule(
    rules: Iterable[AltiumPcbRule],
    rule_kind: str,
    applies: Callable[[AltiumPcbRule], bool],
    skipped: list[PcbRuleResolutionError] | None,
) -> AltiumPcbRule | None:
    passed_over = skipped if skipped is not None else []
    for rule in _rules_in_priority_order(rules, rule_kind, passed_over):
        try:
            if applies(rule):
                return rule
        except PcbRuleResolutionError as exc:
            passed_over.append(exc)
    return None


def _rules_in_priority_order(
    rules: Iterable[AltiumPcbRule],
    rule_kind: str,
    passed_over: list[PcbRuleResolutionError],
) -> list[AltiumPcbRule]:
    """Enabled rules of a kind by ascending priority; equal priorities keep
    their saved order, Altium's rule list order."""

    expected_kind = rule_kind.strip().casefold()
    accepted_kinds = (
        {"unroutednet", "brokennet"}
        if expected_kind in {"unroutednet", "brokennet"}
        else {expected_kind}
    )
    ordered: list[tuple[int, AltiumPcbRule]] = []
    for rule in rules:
        if rule.rule_kind.strip().casefold() not in accepted_kinds:
            continue
        try:
            priority = _enabled_rule_priority(rule)
        except PcbRuleResolutionError as exc:
            passed_over.append(exc)
            continue
        if priority is not None:
            ordered.append((priority, rule))
    ordered.sort(key=lambda item: item[0])
    return [rule for _priority, rule in ordered]


def _enabled_rule_priority(rule: AltiumPcbRule) -> int | None:
    """The priority of an enabled rule, None for a disabled one."""

    if rule.enabled is None:
        raise PcbRuleResolutionError(
            "invalid_rule_enabled",
            f"{_rule_label(rule)} has no valid enabled state",
        )
    if rule.enabled is False:
        return None
    if rule.priority is None or rule.priority < 1:
        raise PcbRuleResolutionError(
            "invalid_rule_priority",
            f"{_rule_label(rule)} has no positive priority",
        )
    return rule.priority


def _rule_applies(rule: AltiumPcbRule, query: ManufacturingRuleQuery) -> bool:
    return _evaluate_scope(rule.scope1_expression, query, rule)


# The rule kinds Altium's rule model gives two object scopes and a
# subscope: Clearance, Component Clearance, Hole To Hole Clearance, Minimum
# Solder Mask Sliver, Parallel Segment, Polygon Connect Style, Short
# Circuit, Silk To Silk Clearance and Silk To Solder Mask Clearance.
# Natively the subscope test is a per-rule-kind override: only Clearance
# (and ClearanceGapByLayer), ClearanceMatrix, BoardOutlineClearance,
# MatchedNetLengths and SMDPADEntry override it; the base test always
# passes (the Rules6 record notes, "Rule scopes"), so every other kind
# ignores its saved
# NETSCOPE and LAYERKIND. PlaneConnect and PlaneClearance are one-object
# rules taken by the unary selector: on boards whose only PlaneConnect rule
# is saved DifferentNets with Direct style, Altium's plane
# Gerbers connect every hole on the plane's own net directly. PolygonConnect
# also bypasses NETSCOPE/LAYERKIND (matching Altium live behavior).
_TWO_OBJECT_RULE_KINDS = frozenset(
    {
        "clearance",
        "componentclearance",
        "minimumsoldermasksliver",
        "parallelsegment",
        "silktosilkclearance",
        "silktosoldermaskclearance",
        "silkscreenovercomponentpads",
    }
)


def _prepared_subscope_allows(
    net_req: ManufacturingRuleNetRelationship | None | PcbRuleResolutionError,
    layer_req: ManufacturingRuleLayerRelationship | PcbRuleResolutionError | None,
    net_relationship: ManufacturingRuleNetRelationship,
    layer_relationship: ManufacturingRuleLayerRelationship,
    keepout_bypass: bool,
    local_skipped: list[PcbRuleResolutionError],
) -> bool:
    if isinstance(net_req, PcbRuleResolutionError):
        local_skipped.append(net_req)
        return False
    if not keepout_bypass and net_req is not None:
        if net_req == "different_nets":
            if net_relationship not in {
                "different_nets",
                "same_diff_pair",
                "different_diff_pairs",
            }:
                return False
        elif net_relationship != net_req:
            return False
    if isinstance(layer_req, PcbRuleResolutionError):
        local_skipped.append(layer_req)
        return False
    return layer_req is None or layer_relationship == layer_req


def _binary_rule_applies(
    rule: AltiumPcbRule,
    query: ManufacturingBinaryRuleQuery,
) -> bool:
    # Altium's binary rule lookup: the subscope test, then
    # (Scope1(a) and Scope2(b)) or (Scope1(b) and Scope2(a)), each part
    # evaluated only when the parts before it leave the answer open.
    kind_norm = rule.rule_kind.strip().casefold()
    if kind_norm in _TWO_OBJECT_RULE_KINDS:
        keepout_bypass = kind_norm == "clearance" and (
            query.first.keepout is True or query.second.keepout is True
        )
        net_ok = _net_scope_applies(rule, query) or keepout_bypass
        if not (net_ok and _layer_kind_applies(rule, query)):
            return False
    return _scopes_take(rule, query.first, query.second) or _scopes_take(
        rule, query.second, query.first
    )


def _scopes_take(
    rule: AltiumPcbRule,
    first: ManufacturingRuleQuery,
    second: ManufacturingRuleQuery,
) -> bool:
    return _evaluate_scope(rule.scope1_expression, first, rule) and _evaluate_scope(
        rule.scope2_expression, second, rule
    )


def _net_scope_applies(
    rule: AltiumPcbRule,
    query: ManufacturingBinaryRuleQuery,
) -> bool:
    normalized = "".join(rule.net_scope.strip().casefold().split())
    accepted: dict[str, ManufacturingRuleNetRelationship | None] = {
        "anynet": None,
        "enetscope_anynet": None,
        "differentnets": "different_nets",
        "enetscope_differentnetsonly": "different_nets",
        "samenet": "same_net",
        # Real boards save the same-net-only scope as SameNetOnly.
        "samenetonly": "same_net",
        "enetscope_samenetonly": "same_net",
        "differentdiffpairs": "different_diff_pairs",
        # The token Altium saves.
        "differentpairs": "different_diff_pairs",
        "enetscope_differentdiffpairsonly": "different_diff_pairs",
        "samediffpairs": "same_diff_pair",
        "samediffpair": "same_diff_pair",
        "enetscope_samediffpaironly": "same_diff_pair",
    }
    try:
        required = accepted[normalized]
    except KeyError as exc:
        raise PcbRuleResolutionError(
            "unsupported_rule_subscope",
            f"{_rule_label(rule)} has unsupported net scope {rule.net_scope!r}",
        ) from exc
    if required is None:
        return True
    if required == "different_nets":
        return query.net_relationship in {
            "different_nets",
            "same_diff_pair",
            "different_diff_pairs",
        }
    return query.net_relationship == required


def _layer_kind_applies(
    rule: AltiumPcbRule,
    query: ManufacturingBinaryRuleQuery,
) -> bool:
    normalized = "".join(rule.layer_kind.strip().casefold().split())
    accepted: dict[str, ManufacturingRuleLayerRelationship] = {
        "samelayer": "same_layer",
        "erulelayerkind_samelayer": "same_layer",
        "adjacentlayer": "adjacent_layer",
        # The token real ParallelSegment rules save.
        "adjacentlayers": "adjacent_layer",
        "erulelayerkind_adjacentlayer": "adjacent_layer",
    }
    try:
        required = accepted[normalized]
    except KeyError as exc:
        raise PcbRuleResolutionError(
            "unsupported_rule_subscope",
            f"{_rule_label(rule)} has unsupported layer kind {rule.layer_kind!r}",
        ) from exc
    return query.layer_relationship == required


def _evaluate_scope(
    expression: str,
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    compiled = _compile_scope_text(
        expression,
        polygon_connect=rule.rule_kind.strip().casefold() == "polygonconnect",
    )
    if isinstance(compiled, _ScopeExpressionSyntaxError):
        raise PcbRuleResolutionError(
            "invalid_rule_scope_syntax",
            f"{_rule_label(rule)} has malformed scope expression at offset "
            f"{compiled.position}: {compiled.detail}; "
            f"{_scope_source_context(expression, compiled.position)}",
        )
    if isinstance(compiled, _ScopeRefusal):
        raise PcbRuleResolutionError(
            "unsupported_rule_scope",
            f"{_rule_label(rule)} has unsupported scope expression at offset "
            f"{compiled.position}: {compiled.reason}; "
            f"{_scope_source_context(expression, compiled.position)}",
        )
    try:
        return _scope_applies(compiled, query, rule)
    except _ScopeTestFailed:
        return False


class _ScopeTestFailed(Exception):
    """Altium's compiled scope test stops without a result for the object,
    as when a comparison reads a field the object does not have: the scope
    includes the object nowhere (the rule scope query language notes,
    "Lengths")."""


def _scope_applies(
    scope: _CompiledScope,
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    if isinstance(scope, _ScopeTerm):
        return _term_applies(scope, query, rule)
    if isinstance(scope, _ScopeLength):
        return _length_applies(scope, query, rule)
    if isinstance(scope, _ScopeConstant):
        return scope.value
    if isinstance(scope, _ScopeNegation):
        return not _scope_applies(scope.operand, query, rule)
    left = _scope_applies(scope.left, query, rule)
    # Altium's and/or jump past the right operand once the left decides it.
    if scope.operator == "and":
        return left and _scope_applies(scope.right, query, rule)
    if scope.operator == "or":
        return left or _scope_applies(scope.right, query, rule)
    return left != _scope_applies(scope.right, query, rule)


def _scope_source_context(source_text: str, position: int | None = None) -> str:
    if len(source_text) <= _MAX_SCOPE_DIAGNOSTIC_SOURCE_CHARS:
        excerpt = source_text
    else:
        center = position if position is not None else 0
        start = max(0, center - _MAX_SCOPE_DIAGNOSTIC_SOURCE_CHARS // 2)
        end = min(len(source_text), start + _MAX_SCOPE_DIAGNOSTIC_SOURCE_CHARS)
        start = max(0, end - _MAX_SCOPE_DIAGNOSTIC_SOURCE_CHARS)
        excerpt = source_text[start:end]
        if start:
            excerpt = "..." + excerpt
        if end < len(source_text):
            excerpt += "..."
    return f"source_length={len(source_text)}; source_excerpt={excerpt!r}"


_PAD_KINDS = frozenset({"pad", "smd_pad", "th_pad"})
# The object kinds that are Altium primitives; the others are fab-view
# features that a kind-filtered predicate cannot place. A plane is a split
# plane object.
_PRIMITIVE_KINDS = frozenset(
    {
        "arc",
        "track",
        "pad",
        "smd_pad",
        "th_pad",
        "via",
        "fill",
        "polygon",
        "region",
        "text",
        "plane",
    }
)
_OBJECT_KIND_TESTS: dict[str, frozenset[str]] = {
    "IsPad": _PAD_KINDS,
    "IsVia": frozenset({"via"}),
    "IsTrack": frozenset({"track"}),
    "IsArc": frozenset({"arc"}),
    "IsFill": frozenset({"fill"}),
    "IsText": frozenset({"text"}),
    "IsRegion": frozenset({"region"}),
    "IsPoly": frozenset({"polygon"}),
    "IsPolygon": frozenset({"polygon"}),
    "IsBoardOutline": frozenset({"outline_edge"}),
}


def _term_applies(
    term: _ScopeTerm,
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    kinds = _OBJECT_KIND_TESTS.get(term.predicate)
    if kinds is not None:
        return query.object_kind in kinds
    bare = _BARE_PREDICATES.get(term.predicate)
    if bare is not None:
        return bare(query, rule)
    if term.predicate in {"TestpointTop", "TestpointBottom"}:
        return _testpoint_comparison_applies(term, query, rule)
    if term.predicate == "PadIsPlated":
        return _pad_plated_comparison_applies(term, query, rule)
    if term.predicate == "Keepout":
        return _keepout_comparison_applies(term, query, rule)
    if term.predicate == "ObjectKind":
        return _object_kind_comparison_applies(term, query, rule)
    if term.predicate == "Component":
        return _component_comparison_applies(term, query, rule)
    if term.predicate == "Layer":
        return _layer_comparison_applies(term, query, rule)
    if term.predicate == "Net":
        return _net_comparison_applies(term, query, rule)
    if term.predicate == "Name":
        return _name_comparison_applies(term, query, rule)
    if term.predicate == "PadShape":
        return _pad_shape_comparison_applies(term, query, rule)
    if term.predicate == "PadCornerRadius":
        return _pad_corner_radius_comparison_applies(term, query, rule)
    if term.predicate == "HasFootprintPad":
        return _has_footprint_pad_applies(term, query, rule)
    if term.predicate in {"InRegion", "InRegionAbsolute", "InRegionRelative"}:
        return _region_applies(term.predicate, term.numbers, query, rule)
    assert term.argument is not None
    if term.unquoted_argument:
        return _unquoted_name_applies(term.predicate, term.argument, query, rule)
    return _NAME_PREDICATES[term.predicate](term.argument, query, rule)


def _known(value: bool | None, predicate: str, rule: AltiumPcbRule) -> bool:
    if value is None:
        raise _unresolved(rule, f"requires an exact {predicate} query fact")
    return value


def _require_primitive(
    query: ManufacturingRuleQuery, predicate: str, rule: AltiumPcbRule
) -> None:
    if query.object_kind not in _PRIMITIVE_KINDS:
        raise _unresolved(
            rule, f"cannot place a {query.object_kind} feature for {predicate}"
        )


def _in_any_net(query: ManufacturingRuleQuery) -> bool | None:
    return True if query.net_name is not None else query.in_any_net


def _keepout_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # On the Keep-Out layer, else the keepout flag; any kind.
    return _known(query.keepout, "IsKeepOut", rule)


def _copper_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # A signal, plane or multi-layer object.
    if query.copper_layer is None:
        raise _unresolved(rule, "requires an exact OnCopper query fact")
    return query.copper_layer != "non_copper"


def _polygon_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # InPolygon and InPoly: a pour-owned arc, track or region
    # on a signal layer or the multi-layer.
    _require_primitive(query, "InPolygon", rule)
    if query.object_kind not in {"arc", "track", "region"}:
        return False
    if not _known(query.in_polygon, "InPolygon", rule):
        return False
    if query.copper_layer is None:
        raise _unresolved(rule, "requires an exact InPolygon layer fact")
    return query.copper_layer in {"signal", "multi_layer"}


def _any_component_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # A primitive with a component owner; never a polygon.
    _require_primitive(query, "InAnyComponent", rule)
    if query.object_kind == "polygon":
        return False
    return _known(query.in_component, "InAnyComponent", rule)


def _any_net_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    return _known(_in_any_net(query), "InAnyNet", rule)


def _free_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # Not (InAnyComponent or InAnyNet); a polygon or board-cutout region is never free.
    _require_primitive(query, "IsFree", rule)
    if query.object_kind == "polygon":
        return False
    if query.object_kind == "region":
        if query.is_board_cutout is None:
            raise _unresolved(rule, "requires the region kind for IsFree")
        if query.is_board_cutout:
            return False
    facts = (query.in_component, _in_any_net(query))
    if True in facts:
        return False
    if None in facts:
        raise _unresolved(rule, "requires exact IsFree ownership and net facts")
    return True


def _thru_pin_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # A pad whose own layer is the multi-layer (layer 74),
    # free or in a component, drilled or not; anything else is not a pin.
    _require_primitive(query, "IsThruPin", rule)
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.copper_layer is None:
        raise _unresolved(rule, "requires an exact IsThruPin pad layer fact")
    return query.copper_layer == "multi_layer"


def _smt_pin_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    # A pad whose own layer is not the multi-layer.
    _require_primitive(query, "IsSMTPin", rule)
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.copper_layer is None:
        raise _unresolved(rule, "requires an exact IsSMTPin pad layer fact")
    return query.copper_layer != "multi_layer"


# The rule kinds whose differential pair reach on pads and vias Altium's
# films show: a PlaneClearance rule
# reaches a via on a pair's nets and no pad; PlaneConnect and
# SolderMaskExpansion rules reach neither; a PasteMaskExpansion rule no pad
# (a via has no paste opening).
_PAIR_REACH_SHOWN = {
    "pad": frozenset(
        {"planeclearance", "planeconnect", "soldermaskexpansion", "pastemaskexpansion"}
    ),
    "via": frozenset({"planeclearance", "planeconnect", "soldermaskexpansion"}),
}
# The one rule kind in which a via finds its net's differential pair.
_VIA_PAIR_RULE_KINDS = frozenset({"planeclearance", "clearance"})
_PAIR_PREDICATE = re.compile(r"\bIn(?:Any)?DifferentialPair(?:Class)?\b", re.IGNORECASE)


def differential_pair_reach_unshown(
    rules: Iterable[AltiumPcbRule], rule_kind: str, query: ManufacturingRuleQuery
) -> list[AltiumPcbRule]:
    """The enabled rules of ``rule_kind`` that scope a differential pair
    where no Altium capture shows their reach: on a pad, or on a via, in a
    kind ``_PAIR_REACH_SHOWN`` does not hold for it. The Fab view draws them
    by the general rule (``_differential_pair``: no pair) and warns."""

    kind = rule_kind.strip().casefold()
    target = "pad" if query.object_kind in _PAD_KINDS else query.object_kind
    if target not in _PAIR_REACH_SHOWN or kind in _PAIR_REACH_SHOWN[target]:
        return []
    return [
        rule
        for rule in rules
        if rule.rule_kind.strip().casefold() == kind
        and rule.enabled is not False
        and _PAIR_PREDICATE.search(f"{rule.scope1_expression} {rule.scope2_expression}")
    ]


def _differential_pair(
    query: ManufacturingRuleQuery, predicate: str, rule: AltiumPcbRule
) -> str | None:
    """The object's differential pair, None when it has none. A pour or a
    split plane has none (outside the object kinds Altium's pair predicates
    test; the rule scope query language notes, "Evaluation"). Altium's
    films give such a rule to a via on a pair's
    nets, free or a component's, in its plane clearance only, not in its plane
    connection or solder mask, and to no pad, free or a component's, surface or through,
    in its plane clearance, plane connection, solder mask or paste. Every other kind
    follows the same general rule, a pad and a via none, and the Fab view warns where it
    decides a pad or via (``differential_pair_reach_unshown``)."""

    if query.object_kind not in {"net", "differential_pair", "xsignal"}:
        _require_primitive(query, predicate, rule)
    if query.object_kind in {"polygon", "plane"} or (
        query.object_kind in _PAD_KINDS
        and rule.rule_kind.strip().casefold() != "clearance"
    ):
        return None
    if (
        query.object_kind == "via"
        and rule.rule_kind.strip().casefold() not in _VIA_PAIR_RULE_KINDS
    ):
        return None
    if not query.differential_pair_known:
        raise _unresolved(rule, f"requires exact {predicate} query facts")
    return query.differential_pair_name


def _any_differential_pair_applies(
    query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # The object's differential pair is set.
    return _differential_pair(query, "InAnyDifferentialPair", rule) is not None


def _differential_pair_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # The pair's name and the argument, both upper-cased, are
    # equal; no wildcard. An argument naming no pair is false.
    pair = _differential_pair(query, "InDifferentialPair", rule)
    return pair is not None and _ascii_fold(pair) == _ascii_fold(expected)


def _differential_pair_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # A differential pair class (kind 6) holding the pair whose name matches
    # the argument, by wildcard when it holds * or ?, else folding A to Z.
    # An argument naming no class is false.
    if _differential_pair(query, "InDifferentialPairClass", rule) is None:
        return False
    wildcard = "*" in expected or "?" in expected
    return any(
        _wildcard_match(name, expected)
        if wildcard
        else _ascii_fold(name) == _ascii_fold(expected)
        for name in query.differential_pair_class_names
    )


_BarePredicate = Callable[[ManufacturingRuleQuery, AltiumPcbRule], bool]
_BARE_PREDICATES: dict[str, _BarePredicate] = {
    "All": lambda query, rule: True,
    "IsTestpoint": lambda query, rule: query.is_testpoint,
    "Locked": lambda query, rule: query.locked,
    "IsKeepOut": _keepout_applies,
    "OnCopper": _copper_applies,
    "OnMultiLayer": lambda query, rule: _on_multilayer_applies(query, rule),
    "OnTopLayer": lambda query, rule: _layer_position_applies(
        query, rule, "OnTopLayer", lambda pos: pos == "top"
    ),
    "OnTop": lambda query, rule: _layer_position_applies(
        query, rule, "OnTop", lambda pos: pos == "top"
    ),
    "OnBottomLayer": lambda query, rule: _layer_position_applies(
        query, rule, "OnBottomLayer", lambda pos: pos == "bottom"
    ),
    "OnBottom": lambda query, rule: _layer_position_applies(
        query, rule, "OnBottom", lambda pos: pos == "bottom"
    ),
    "OnMid": lambda query, rule: _layer_position_applies(
        query, rule, "OnMid", lambda pos: pos == "mid"
    ),
    "OnOutside": lambda query, rule: _layer_position_applies(
        query, rule, "OnOutside", lambda pos: pos in {"top", "bottom"}
    ),
    "OnSilkscreen": lambda query, rule: _layer_position_applies(
        query, rule, "OnSilkscreen", lambda pos: pos == "silkscreen"
    ),
    "IsComponentPad": lambda query, rule: _component_kind_applies(
        query, rule, "IsComponentPad", query.object_kind in _PAD_KINDS
    ),
    "IsComponentPrimitive": _any_component_applies,
    "IsComponentText": lambda query, rule: _component_kind_applies(
        query, rule, "IsComponentText", query.object_kind == "text"
    ),
    "IsStitchingVia": lambda query, rule: _stitching_via_applies(query, rule),
    "IsThruVia": lambda query, rule: _via_kind_applies(query, rule, "thru"),
    "IsBuriedVia": lambda query, rule: _via_kind_applies(query, rule, "buried"),
    "IsMicroVia": lambda query, rule: _via_kind_applies(query, rule, "micro"),
    "HasRoundHole": lambda query, rule: _hole_shape_applies(query, rule, "round"),
    "HasSlotHole": lambda query, rule: _hole_shape_applies(query, rule, "slot"),
    "HasSquareHole": lambda query, rule: _hole_shape_applies(query, rule, "square"),
    "IsBoardCutoutRegion": lambda query, rule: _board_cutout_applies(query, rule),
    "IsNet": lambda query, rule: query.object_kind == "net",
    "IsDifferentialPair": lambda query, rule: query.object_kind == "differential_pair",
    "InPolygon": _polygon_applies,
    "InPoly": _polygon_applies,
    "InAnyComponent": _any_component_applies,
    "InAnyNet": _any_net_applies,
    "IsFree": _free_applies,
    "IsThruPin": _thru_pin_applies,
    "IsSMTPin": _smt_pin_applies,
    "InAnyDifferentialPair": _any_differential_pair_applies,
    "IsFabTestpoint": lambda query, rule: _testpoint_flags_apply(
        query, rule, "IsFabTestpoint"
    ),
    "IsAssyTestpoint": lambda query, rule: _testpoint_flags_apply(
        query, rule, "IsAssyTestpoint"
    ),
}


def _testpoint_flags_apply(
    query: ManufacturingRuleQuery, rule: AltiumPcbRule, predicate: str
) -> bool:
    """``IsFabTestpoint``: a fabrication test point on either side;
    ``IsAssyTestpoint``: an assembly test point on either side. Only pads and
    vias carry the flags."""

    _require_primitive(query, predicate, rule)
    if query.object_kind not in _PAD_KINDS | {"via"}:
        return False
    sides = (
        (query.fab_testpoint_top, query.fab_testpoint_bottom)
        if predicate == "IsFabTestpoint"
        else (query.assy_testpoint_top, query.assy_testpoint_bottom)
    )
    if True in sides:
        return True
    if None in sides:
        raise _unresolved(rule, f"requires exact {predicate} test point facts")
    return False


# The ObjectKind text of each object kind, as Altium names it; a via's is
# 'Via'.
_OBJECT_KIND_NAMES: dict[str, str] = {
    "arc": "Arc",
    "track": "Track",
    "pad": "Pad",
    "smd_pad": "Pad",
    "th_pad": "Pad",
    "via": "Via",
    "fill": "Fill",
    "polygon": "Polygon",
    "region": "Region",
    "text": "Text",
}


def _object_kind_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # Altium reads the kind's name as text, and '=' takes case:
    # ObjectKind = 'via' decides no via.
    name = _OBJECT_KIND_NAMES.get(query.object_kind)
    if name is None:
        raise _unresolved(rule, f"cannot name a {query.object_kind} for ObjectKind")
    matched = (
        _wildcard_match(name, term.argument or "")
        if term.like
        else name == term.argument
    )
    return matched == term.equal


def _component_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # The Component property is the owner's designator as text, compared
    # with case like ObjectKind; Component = 'U1' decides U1's pad.
    _require_primitive(query, "Component", rule)
    if not query.component_ownership_exact or query.in_component is None:
        raise _unresolved(rule, "requires exact Component ownership facts")
    designator = query.component_designator if query.in_component else ""
    if designator is None:
        raise _unresolved(rule, "requires the owner's designator for Component")
    matched = (
        _wildcard_match(designator, term.argument or "")
        if term.like
        else designator == term.argument
    )
    return matched == term.equal


def _has_pad_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # A pad whose name and the argument, both upper-cased A to Z, are equal;
    # any other object is false
    # (HasPad('FREE-2') decides free pad 2).
    _require_primitive(query, "HasPad", rule)
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.pad_name is None:
        raise _unresolved(rule, "requires the pad's name for HasPad")
    return _ascii_upper(query.pad_name) == _ascii_upper(expected)


def _ascii_upper(text: str) -> str:
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in text)


def _length_applies(
    length: _ScopeLength, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    """A length field against a number or another length property."""

    units = _field_units(length.field, query, rule)
    if length.rhs_field is not None:
        rhs_field, rhs_unit = length.rhs_field
        rhs_units = _field_units(rhs_field, query, rule)
        if length.unit == rhs_unit and length.unit == "board":
            return _ORDERING_TESTS[length.ordering](Decimal(units), Decimal(rhs_units))
        if query.board_unit is None:
            raise _unresolved(rule, "requires the board's unit for a length")
        lhs_shown = _shown_length(units, query.board_unit)
        rhs_shown = _shown_length(rhs_units, query.board_unit)
        actual = Decimal(_converted(lhs_shown, length.unit, query.board_unit)) / 1000
        expected = Decimal(_converted(rhs_shown, rhs_unit, query.board_unit)) / 1000
        return _ORDERING_TESTS[length.ordering](actual, expected)
    if query.board_unit is None:
        raise _unresolved(rule, "requires the board's unit for a length")
    shown = _shown_length(units, query.board_unit)
    actual = Decimal(_converted(shown, length.unit, query.board_unit)) / 1000
    if length.rounded_integer:
        actual = actual.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    try:
        expected = Decimal(length.literal)
    except InvalidOperation as exc:
        raise _unresolved(rule, f"cannot read {length.literal!r} as a length") from exc
    return _ORDERING_TESTS[length.ordering](actual, expected)


def _field_units(field: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> int:
    """The object's length field in source units."""

    if field == "via_diameter":
        if query.object_kind != "via":
            raise _ScopeTestFailed
        if query.via_diameter_source_units is None:
            raise _unresolved(rule, "requires the object's via diameter")
        return query.via_diameter_source_units
    if field == "hole_size":
        if query.object_kind != "via" and query.object_kind not in _PAD_KINDS:
            raise _ScopeTestFailed
        if query.hole_source_units is None:
            raise _unresolved(rule, "requires the object's hole size")
        return query.hole_source_units
    if field == "width":
        if query.object_kind not in {"track", "arc"}:
            raise _ScopeTestFailed
        if query.width_source_units is None:
            raise _unresolved(rule, "requires the object's copper width")
        return query.width_source_units
    if field.startswith("pad_x_size_") or field.startswith("pad_y_size_"):
        if query.object_kind not in _PAD_KINDS:
            raise _ScopeTestFailed
        if query.pad_geometry is None:
            raise _unresolved(rule, "requires pad geometry for PadXSize/PadYSize")
        is_x = field.startswith("pad_x_size_")
        layer = field[len("pad_x_size_") :]
        fact = query.pad_geometry.on(layer)
        if fact is None:
            raise _ScopeTestFailed
        return fact.x_source_units if is_x else fact.y_source_units
    raise _unresolved(rule, f"unsupported length field {field!r}")


# Internal units per mil, and millimetres per mil, as Altium's conversions
# multiply and divide by them.
_UNITS_PER_MIL = 10000.0
_MM_PER_MIL = 0.0254


def _shown_length(units: int, board_unit: ManufacturingRuleBoardUnit) -> int:
    """A length as its field text shows it, in thousandths of the board's
    unit: mils for an imperial board, millimetres for a metric one."""

    if board_unit == "imperial":
        return _thousandths(units / _UNITS_PER_MIL)
    return _thousandths(units * _MM_PER_MIL / _UNITS_PER_MIL)


def _converted(
    shown: int, unit: _LengthUnit, board_unit: ManufacturingRuleBoardUnit
) -> int:
    """A length read in ``unit``: unchanged when it is the board's unit or
    read bare; else AsMils or AsMM takes the value to internal units and
    back at three decimals."""

    if unit == "board" or (unit == "mils") == (board_unit == "imperial"):
        return shown
    value = shown / 1000
    if unit == "mils":
        units = round(value * _UNITS_PER_MIL / _MM_PER_MIL)
        return _thousandths(units / _UNITS_PER_MIL)
    units = round(value * _UNITS_PER_MIL)
    return _thousandths(units * _MM_PER_MIL / _UNITS_PER_MIL)


def _thousandths(value: float) -> int:
    """Altium's three-decimal rounding: the whole part truncated, the
    fraction times 1000 rounded half to even as ``cvtsd2si`` rounds; the
    result in thousandths."""

    whole = math.trunc(value)
    return whole * 1000 + round((value - whole) * 1000)


_ORDERING_TESTS: dict[str, Callable[[Decimal, Decimal], bool]] = {
    "=": lambda actual, expected: actual == expected,
    "<>": lambda actual, expected: actual != expected,
    "<": lambda actual, expected: actual < expected,
    "<=": lambda actual, expected: actual <= expected,
    ">": lambda actual, expected: actual > expected,
    ">=": lambda actual, expected: actual >= expected,
}


def _testpoint_comparison_applies(
    term: _ScopeTerm,
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    actual = (
        query.testpoint_top
        if term.predicate == "TestpointTop"
        else query.testpoint_bottom
    )
    expected = _scope_boolean(term, rule)
    return (actual == expected) == term.equal


def _pad_plated_comparison_applies(
    term: _ScopeTerm,
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    # Property code 64: returns '' on non-pads (bare form aborts the scope test
    # to False; comparisons evaluate '' against 'True'/'False'), False on single-
    # layer SMD pads, and pad.Plated on Multi-Layer pads.
    if query.object_kind not in _PAD_KINDS:
        if term.argument is None:
            raise _ScopeTestFailed
        _scope_boolean(term, rule)
        return not term.equal
    if query.object_kind == "smd_pad":
        actual = False
    else:
        if query.pad_plated is None:
            raise _unresolved(rule, "requires an exact PadIsPlated pad plating fact")
        actual = query.pad_plated
    if term.argument is None:
        return actual
    return (actual == _scope_boolean(term, rule)) == term.equal


def _scope_boolean(term: _ScopeTerm, rule: AltiumPcbRule) -> bool:
    normalized = _ascii_fold(term.argument or "")
    if normalized not in {"true", "false"}:
        operator = "=" if term.equal else "<>"
        raise PcbRuleResolutionError(
            "unsupported_rule_scope",
            f"{_rule_label(rule)} has unsupported boolean comparison "
            f"{term.predicate} {operator} {term.argument!r}",
        )
    return normalized == "true"


def _names_match(actual: str, expected: str) -> bool:
    """Exact without ASCII case, else a wildcard match with the argument as
    pattern."""

    return _ascii_fold(actual) == _ascii_fold(expected) or _wildcard_match(
        actual, expected
    )


def _net_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.net_name is None:
        if query.in_any_net is False:
            return False
        raise _unresolved(rule, "requires an exact InNet query fact")
    return _names_match(query.net_name, expected)


def _layer_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.layer_name is None:
        raise _unresolved(rule, "requires an exact OnLayer query fact")
    return _ascii_fold(query.layer_name) == _ascii_fold(expected)


def _net_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    return _class_applies(
        expected,
        query.net_class_names,
        query.net_class_authority_names,
        "net class",
        rule,
    )


def _component_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact InComponentClass ownership authority")
    return _class_applies(
        expected,
        query.component_class_names,
        query.component_class_authority_names,
        "component class",
        rule,
    )


def _class_applies(
    expected: str,
    memberships: tuple[str, ...] | None,
    authority: tuple[str, ...] | None,
    label: str,
    rule: AltiumPcbRule,
) -> bool:
    if memberships is None or authority is None:
        raise _unresolved(rule, f"requires exact {label} query authority")
    expected_name = _ascii_fold(expected)
    auth_set = _folded_query_name_set(authority)
    if auth_set is None or expected_name not in auth_set:
        return False
    member_set = _folded_query_name_set(memberships)
    return member_set is not None and expected_name in member_set


def _pad_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # Pads only. Missing pad class evaluates to false; ASCII case is folded.
    if query.object_kind not in _PAD_KINDS:
        return False
    memberships = query.pad_class_names
    authority = query.pad_class_authority_names
    if memberships is None or authority is None:
        raise _unresolved(rule, "requires exact pad class query authority")
    folded = _ascii_fold(expected)
    auth_set = _folded_query_name_set(authority)
    if auth_set is None or folded not in auth_set:
        return False
    return any(
        _ascii_fold(name) == folded or _wildcard_match(name, expected)
        for name in memberships
    )


def _component_designator_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact InComponent ownership facts")
    actual = query.component_designator
    return actual is not None and _names_match(actual, expected)


def _component_footprint_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact HasFootprint ownership facts")
    actual = query.component_footprint
    return actual is not None and _names_match(actual, expected)


def _named_polygon_owner_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # The owner pour's name, both sides upper-cased by Windows and compared
    # exactly; no wildcard.
    if not _known(query.in_polygon, "InNamedPolygon", rule):
        return False
    owner = query.polygon_owner_name
    return owner is not None and ordinal_upper(owner) == ordinal_upper(expected)


def _polygon_definition_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # The object is a polygon whose name matches without ASCII case.
    # Absent names evaluate to false; duplicate names match each polygon.
    if query.object_kind != "polygon":
        return False
    actual = query.polygon_definition_name
    authority = query.polygon_definition_authority_names
    if authority is None:
        raise _unresolved(rule, "requires exact IsNamedPolygon definition authority")
    return actual is not None and _ascii_fold(actual) == _ascii_fold(expected)


# Both InRegion tests allow 100 internal units (0.01 mil) of slack.
_REGION_SLACK_UNITS = 100


def _region_applies(
    predicate: str,
    numbers: tuple[float, ...],
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    # Each mil bound is rounded to internal units; InRegionRelative shifts by
    # the board origin (Board6 ORIGINX/ORIGINY). The test takes a pad's or
    # via's location, or another object's bounding rectangle.
    if query.object_kind in {"polygon", "plane"}:
        return False
    _require_primitive(query, predicate, rule)
    if predicate == "InRegionRelative":
        origin = query.board_origin_mils
        if origin is None:
            raise _unresolved(rule, "requires the board origin for InRegionRelative")
        ox, oy = _internal_units(origin[0]), _internal_units(origin[1])
    else:
        ox, oy = 0, 0
    x1, y1, x2, y2 = (_internal_units(value) for value in numbers)
    region = (ox + x1, oy + y1, ox + x2, oy + y2)
    if query.object_kind in _PAD_KINDS or query.object_kind == "via":
        location = query.location_mils
        if location is None:
            raise _unresolved(rule, "requires an exact InRegion location")
        x, y = (_internal_units(value) for value in location)
        return _point_in_region(x, y, region)
    rectangle = query.bounding_rectangle_mils
    if rectangle is None:
        raise _unresolved(rule, "requires an exact InRegion bounding rectangle")
    left, bottom, right, top = (_internal_units(value) for value in rectangle)
    return _rectangle_overlaps_region((left, bottom, right, top), region)


def _rectangle_overlaps_region(
    rectangle: tuple[int, int, int, int], region: tuple[int, int, int, int]
) -> bool:
    # Overlap; the region corners are not put in order here.
    left, bottom, right, top = rectangle
    x1, y1, x2, y2 = region
    slack = _REGION_SLACK_UNITS
    return (
        left - slack <= x2
        and x1 - slack <= right
        and bottom - slack <= y2
        and y1 - slack <= top
    )


def _point_in_region(x: int, y: int, region: tuple[int, int, int, int]) -> bool:
    # The corners are put in order first.
    x1, y1, x2, y2 = region
    low_x, high_x = min(x1, x2), max(x1, x2)
    low_y, high_y = min(y1, y2), max(y1, y2)
    slack = _REGION_SLACK_UNITS
    return (
        low_x <= x + slack
        and x - slack <= high_x
        and low_y <= y + slack
        and y - slack <= high_y
    )


def _internal_units(mils: float) -> int:
    # Round half to even, as cvtsd2si does in its default mode.
    return round(mils * 10000)


def _keepout_comparison_applies(
    term: _ScopeTerm,
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    actual = _known(query.keepout, "Keepout", rule)
    return (actual == _scope_boolean(term, rule)) == term.equal


def _on_multilayer_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    if query.copper_layer is not None:
        return query.copper_layer == "multi_layer"
    if query.layer_position is not None:
        return query.layer_position == "multi_layer"
    raise _unresolved(rule, "requires an exact OnMultiLayer query fact")


def _infer_layer_position(name: str) -> ManufacturingRuleLayerPosition | None:
    lower = _ascii_fold(name.strip())
    if lower in {"top", "top layer", "toplayer"}:
        return "top"
    if lower in {"bottom", "bottom layer", "bottomlayer"}:
        return "bottom"
    if lower in {"multilayer", "multi-layer", "multi layer"}:
        return "multi_layer"
    if lower in {"top overlay", "bottom overlay", "topoverlay", "bottomoverlay"}:
        return "silkscreen"
    if (
        lower.startswith("mid-layer")
        or lower.startswith("midlayer")
        or lower.startswith("mid ")
    ):
        return "mid"
    return None


def _layer_position_applies(
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
    predicate: str,
    check: Callable[[ManufacturingRuleLayerPosition], bool],
) -> bool:
    if query.layer_position is not None:
        return check(query.layer_position)
    if query.layer_name is not None:
        inferred = _infer_layer_position(query.layer_name)
        if inferred is not None:
            return check(inferred)
    if query.copper_layer == "multi_layer":
        return check("multi_layer")
    raise _unresolved(rule, f"requires an exact {predicate} layer fact")


def _component_kind_applies(
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
    predicate: str,
    kind_matches: bool,
) -> bool:
    _require_primitive(query, predicate, rule)
    if not kind_matches:
        return False
    return _known(query.in_component, predicate, rule)


def _stitching_via_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    _require_primitive(query, "IsStitchingVia", rule)
    if query.object_kind != "via":
        return False
    return _known(query.is_stitching_via, "IsStitchingVia", rule)


def _via_kind_applies(
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
    expected: ManufacturingRuleViaKind,
) -> bool:
    _require_primitive(query, "via kind", rule)
    if query.object_kind != "via":
        return False
    if query.via_kind is None:
        raise _unresolved(rule, "requires via span kind fact")
    return query.via_kind == expected


def _hole_shape_applies(
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
    expected: ManufacturingRuleHoleShape,
) -> bool:
    _require_primitive(query, "hole shape", rule)
    if query.object_kind not in _PAD_KINDS and query.object_kind != "via":
        return False
    return query.hole_shape == expected


def _board_cutout_applies(query: ManufacturingRuleQuery, rule: AltiumPcbRule) -> bool:
    if query.object_kind == "cutout_edge":
        return True
    if query.object_kind != "region":
        return False
    return _known(query.is_board_cutout, "IsBoardCutoutRegion", rule)


def _class_name_matches(actual: str, pattern: str) -> bool:
    if "*" in pattern or "?" in pattern:
        return _wildcard_match(actual, pattern)
    return _ascii_fold(actual) == _ascii_fold(pattern)


def _layer_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.layer_class_names is None:
        raise _unresolved(rule, "requires layer class facts for InLayerClass")
    return any(_class_name_matches(c, expected) for c in query.layer_class_names)


def _polygon_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.polygon_class_names is None:
        raise _unresolved(rule, "requires polygon class facts for InPolygonClass")
    return any(_class_name_matches(c, expected) for c in query.polygon_class_names)


def _drill_layer_pair_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _require_primitive(query, "InDrillLayerPair", rule)
    if query.object_kind not in _PAD_KINDS and query.object_kind != "via":
        return False
    if query.drill_layer_pairs is None:
        raise _unresolved(rule, "requires drill layer pair facts for InDrillLayerPair")
    return any(_names_match(p, expected) for p in query.drill_layer_pairs)


def _named_union_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _require_primitive(query, "InNamedUnion", rule)
    if query.union_names is None:
        raise _unresolved(rule, "requires union name facts for InNamedUnion")
    return any(_names_match(u, expected) for u in query.union_names)


def _within_room_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.within_rooms is None:
        raise _unresolved(rule, "requires room geometry facts for WithinRoom")
    return any(_names_match(r, expected) for r in query.within_rooms)


def _touches_room_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.touches_rooms is None:
        raise _unresolved(rule, "requires room geometry facts for TouchesRoom")
    return any(_names_match(r, expected) for r in query.touches_rooms)


def _has_footprint_pad_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _require_primitive(query, "HasFootprintPad", rule)
    if query.object_kind not in _PAD_KINDS:
        return False
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact HasFootprintPad ownership facts")
    footprint = query.component_footprint
    if footprint is None:
        return False
    fp_pattern = term.argument or ""
    pad_pattern = term.second_argument or ""
    if not _names_match(footprint, fp_pattern):
        return False
    pad_desig = query.pad_designator
    if pad_desig is None and query.pad_name is not None and "-" in query.pad_name:
        pad_desig = query.pad_name.rsplit("-", 1)[1]
    if pad_desig is None:
        raise _unresolved(rule, "requires pad designator for HasFootprintPad")
    return _names_match(pad_desig, pad_pattern)


def _text_comparison_matches(
    actual: str, expected: str, *, equal: bool, like: bool
) -> bool:
    matched = (
        _wildcard_match(actual, expected)
        if like
        else _ascii_fold(actual) == _ascii_fold(expected)
    )
    return matched == equal


_CANONICAL_LAYER_ALIASES: dict[str, str] = {
    "top": "top layer",
    "top layer": "top layer",
    "toplayer": "top layer",
    "bottom": "bottom layer",
    "bottom layer": "bottom layer",
    "bottomlayer": "bottom layer",
    "multilayer": "multi-layer",
    "multi-layer": "multi-layer",
    "multi layer": "multi-layer",
    "top overlay": "top overlay",
    "topoverlay": "top overlay",
    "bottom overlay": "bottom overlay",
    "bottomoverlay": "bottom overlay",
    "top solder": "top solder",
    "topsolder": "top solder",
    "bottom solder": "bottom solder",
    "bottomsolder": "bottom solder",
    "top paste": "top paste",
    "toppaste": "top paste",
    "bottom paste": "bottom paste",
    "bottompaste": "bottom paste",
    "keep-out layer": "keep-out layer",
    "keepout": "keep-out layer",
    "keepoutlayer": "keep-out layer",
}


def _layer_token_matches(actual: str, expected: str, *, like: bool) -> bool:
    if like:
        return _wildcard_match(actual, expected)
    a = _ascii_fold(actual.strip())
    e = _ascii_fold(expected.strip())
    if a == e:
        return True
    return _CANONICAL_LAYER_ALIASES.get(a, a) == _CANONICAL_LAYER_ALIASES.get(e, e)


def _layer_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    expected = term.argument or ""
    if query.layer_name is not None:
        actual = query.layer_name
    elif query.copper_layer == "multi_layer" or query.layer_position == "multi_layer":
        actual = "Multi-Layer"
    else:
        raise _unresolved(rule, "requires an exact Layer query fact")
    return _layer_token_matches(actual, expected, like=term.like) == term.equal


def _net_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    expected = term.argument or ""
    if query.net_name is not None:
        actual = query.net_name
    elif query.in_any_net is False:
        actual = "No Net"
    else:
        raise _unresolved(rule, "requires an exact Net query fact")
    return _text_comparison_matches(actual, expected, equal=term.equal, like=term.like)


def _name_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    expected = term.argument or ""
    if query.object_kind in _PAD_KINDS:
        if query.pad_name is None:
            raise _unresolved(rule, "requires pad name for Name comparison")
        actual = query.pad_name
    elif query.object_kind == "polygon":
        actual = query.polygon_definition_name or ""
    else:
        actual = query.component_designator or ""
    return _text_comparison_matches(actual, expected, equal=term.equal, like=term.like)


def _pad_shape_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.pad_geometry is None:
        raise _unresolved(rule, "requires pad geometry for PadShape comparison")
    fact = query.pad_geometry.on(term.pad_layer or "all_layers")
    if fact is None:
        return False
    return _text_comparison_matches(
        fact.shape_name, term.argument or "", equal=term.equal, like=term.like
    )


def _pad_corner_radius_comparison_applies(
    term: _ScopeTerm, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.pad_geometry is None:
        raise _unresolved(rule, "requires pad geometry for Pad_CornerRadius comparison")
    fact = query.pad_geometry.on(term.pad_layer or "all_layers")
    if fact is None:
        return False
    actual = f"{fact.corner_percent}%"
    return _text_comparison_matches(
        actual, term.argument or "", equal=term.equal, like=term.like
    )


def _unquoted_in_net(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.net_name is None:
        if query.in_any_net is False:
            return False
        raise _unresolved(rule, "requires an exact InNet query fact")
    return _ascii_fold(query.net_name) == folded


def _unquoted_in_net_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.net_class_names is None or query.net_class_authority_names is None:
        raise _unresolved(rule, "requires exact net class query authority")
    return any(
        _ascii_fold(c) == folded for c in query.net_class_authority_names
    ) and any(_ascii_fold(c) == folded for c in query.net_class_names)


def _unquoted_in_component_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact InComponentClass ownership authority")
    if (
        query.component_class_names is None
        or query.component_class_authority_names is None
    ):
        raise _unresolved(rule, "requires exact component class query authority")
    return any(
        _ascii_fold(c) == folded for c in query.component_class_authority_names
    ) and any(_ascii_fold(c) == folded for c in query.component_class_names)


def _unquoted_in_pad_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.pad_class_names is None or query.pad_class_authority_names is None:
        raise _unresolved(rule, "requires exact pad class query authority")
    return any(
        _ascii_fold(c) == folded for c in query.pad_class_authority_names
    ) and any(_ascii_fold(c) == folded for c in query.pad_class_names)


def _unquoted_in_component(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact InComponent ownership facts")
    return (
        query.component_designator is not None
        and _ascii_fold(query.component_designator) == folded
    )


def _unquoted_has_footprint(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if not query.component_ownership_exact:
        raise _unresolved(rule, "requires exact HasFootprint ownership facts")
    return (
        query.component_footprint is not None
        and _ascii_fold(query.component_footprint) == folded
    )


def _unquoted_has_pad(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _require_primitive(query, "HasPad", rule)
    if query.object_kind not in _PAD_KINDS:
        return False
    if query.pad_name is None:
        raise _unresolved(rule, "requires the pad's name for HasPad")
    return _ascii_fold(query.pad_name) == folded


def _unquoted_in_differential_pair(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    pair = _differential_pair(query, "InDifferentialPair", rule)
    return pair is not None and _ascii_fold(pair) == folded


def _unquoted_in_differential_pair_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if _differential_pair(query, "InDifferentialPairClass", rule) is None:
        return False
    return any(_ascii_fold(c) == folded for c in query.differential_pair_class_names)


def _unquoted_in_layer_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.layer_class_names is None:
        raise _unresolved(rule, "requires layer class facts for InLayerClass")
    return any(_ascii_fold(c) == folded for c in query.layer_class_names)


def _unquoted_in_polygon_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.polygon_class_names is None:
        raise _unresolved(rule, "requires polygon class facts for InPolygonClass")
    return any(_ascii_fold(c) == folded for c in query.polygon_class_names)


_UNQUOTED_BOARD_PREDICATES: dict[str, _NamePredicate] = {
    "InNet": _unquoted_in_net,
    "InNetClass": _unquoted_in_net_class,
    "InComponentClass": _unquoted_in_component_class,
    "InPadClass": _unquoted_in_pad_class,
    "InComponent": _unquoted_in_component,
    "HasFootprint": _unquoted_has_footprint,
    "HasPad": _unquoted_has_pad,
    "InDifferentialPair": _unquoted_in_differential_pair,
    "InDifferentialPairClass": _unquoted_in_differential_pair_class,
    "InLayerClass": _unquoted_in_layer_class,
    "InPolygonClass": _unquoted_in_polygon_class,
}


def _unquoted_name_applies(
    predicate: str, expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    """Evaluate an unquoted board-identifier argument with ASCII case folding."""
    folded = _ascii_fold(expected)
    board_fn = _UNQUOTED_BOARD_PREDICATES.get(predicate)
    if board_fn is not None:
        return board_fn(folded, query, rule)
    xsignal_fn = _UNQUOTED_XSIGNAL_PREDICATES.get(predicate)
    if xsignal_fn is not None:
        return xsignal_fn(folded, query, rule)
    return _NAME_PREDICATES[predicate](expected, query, rule)


def _unquoted_is_xsignal(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.object_kind != "xsignal":
        return False
    _xsignal_require_facts(query, "IsXSignal", rule)
    return any(_ascii_fold(name) == folded for name in query.xsignal_names)


def _unquoted_in_xsignal(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXSignal", rule)
    return any(_ascii_fold(name) == folded for name in query.xsignal_names)


def _unquoted_in_xsignal_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXSignalClass", rule)
    return any(_ascii_fold(name) == folded for name in query.xsignal_class_names)


def _unquoted_in_xnet(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXNet", rule)
    return any(_ascii_fold(name) == folded for name in query.xnet_names)


def _unquoted_in_xnet_class(
    folded: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXNetClass", rule)
    return any(_ascii_fold(name) == folded for name in query.xnet_class_names)


_UNQUOTED_XSIGNAL_PREDICATES: dict[str, _NamePredicate] = {
    "IsXSignal": _unquoted_is_xsignal,
    "InXSignal": _unquoted_in_xsignal,
    "InXSignalClass": _unquoted_in_xsignal_class,
    "IsPinPair": _unquoted_is_xsignal,
    "InPinPair": _unquoted_in_xsignal,
    "InPinPairClass": _unquoted_in_xsignal_class,
    "InXNet": _unquoted_in_xnet,
    "InXNetClass": _unquoted_in_xnet_class,
}


def _xsignal_require_facts(
    query: ManufacturingRuleQuery, predicate: str, rule: AltiumPcbRule
) -> None:
    if not query.xsignal_known:
        raise _unresolved(rule, f"requires exact {predicate} query facts")


def _is_xsignal_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    if query.object_kind != "xsignal":
        return False
    _xsignal_require_facts(query, "IsXSignal", rule)
    return any(_names_match(name, expected) for name in query.xsignal_names)


def _in_xsignal_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXSignal", rule)
    return any(_names_match(name, expected) for name in query.xsignal_names)


def _in_xsignal_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXSignalClass", rule)
    wildcard = "*" in expected or "?" in expected
    return any(
        _wildcard_match(name, expected)
        if wildcard
        else _ascii_fold(name) == _ascii_fold(expected)
        for name in query.xsignal_class_names
    )


def _in_xnet_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXNet", rule)
    return any(_names_match(name, expected) for name in query.xnet_names)


def _in_xnet_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    _xsignal_require_facts(query, "InXNetClass", rule)
    wildcard = "*" in expected or "?" in expected
    return any(
        _wildcard_match(name, expected)
        if wildcard
        else _ascii_fold(name) == _ascii_fold(expected)
        for name in query.xnet_class_names
    )


_NamePredicate = Callable[[str, ManufacturingRuleQuery, AltiumPcbRule], bool]
_NAME_PREDICATES: dict[str, _NamePredicate] = {
    "InNet": _net_applies,
    "OnLayer": _layer_applies,
    "InNetClass": _net_class_applies,
    "InComponentClass": _component_class_applies,
    "InPadClass": _pad_class_applies,
    "InLayerClass": _layer_class_applies,
    "InPolygonClass": _polygon_class_applies,
    "InDrillLayerPair": _drill_layer_pair_applies,
    "InNamedUnion": _named_union_applies,
    "WithinRoom": _within_room_applies,
    "TouchesRoom": _touches_room_applies,
    "InComponent": _component_designator_applies,
    "HasFootprint": _component_footprint_applies,
    "IsNamedPolygon": _polygon_definition_applies,
    "InNamedPolygon": _named_polygon_owner_applies,
    "InDifferentialPair": _differential_pair_applies,
    "InDifferentialPairClass": _differential_pair_class_applies,
    "HasPad": _has_pad_applies,
    "IsXSignal": _is_xsignal_applies,
    "InXSignal": _in_xsignal_applies,
    "InXSignalClass": _in_xsignal_class_applies,
    "IsPinPair": _is_xsignal_applies,
    "InPinPair": _in_xsignal_applies,
    "InPinPairClass": _in_xsignal_class_applies,
    "InXNet": _in_xnet_applies,
    "InXNetClass": _in_xnet_class_applies,
}


def _unresolved(rule: AltiumPcbRule, detail: str) -> PcbRuleResolutionError:
    return PcbRuleResolutionError(
        "unresolved_rule_query_facts", f"{_rule_label(rule)} {detail}"
    )


def _rule_label(rule: AltiumPcbRule) -> str:
    identity = rule.unique_id.strip() or rule.name.strip() or f"index {rule.index}"
    return f"{rule.rule_kind} rule {identity!r}"


__all__ = (
    "ManufacturingBinaryRuleQuery",
    "ManufacturingRuleBoardUnit",
    "ManufacturingRuleCopperLayer",
    "ManufacturingRuleHoleShape",
    "ManufacturingRuleLayerPosition",
    "ManufacturingRuleLayerRelationship",
    "ManufacturingRuleNetRelationship",
    "ManufacturingRuleObjectKind",
    "ManufacturingRulePadGeometry",
    "ManufacturingRulePadLayerGeometry",
    "ManufacturingRuleQuery",
    "ManufacturingRuleViaKind",
    "PcbRuleResolutionError",
    "select_manufacturing_binary_rule",
    "select_manufacturing_rule",
)
