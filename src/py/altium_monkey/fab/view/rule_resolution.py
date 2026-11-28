"""Evaluate the bounded PCB rule subset used by manufacturing resolution."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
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
ManufacturingRuleBoardUnit = Literal["imperial", "metric"]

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
    # InRegion reads a pad's or via's location and any other object's
    # bounding rectangle (left, bottom, right, top), in mils.
    location_mils: tuple[float, float] | None = None
    bounding_rectangle_mils: tuple[float, float, float, float] | None = None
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
    if location is not None and not _finite_numbers(location, 2):
        raise PcbRuleResolutionError(
            "invalid_rule_query", "location must be two finite numbers"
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
    if name is not None and name not in set(authority):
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
    if not _valid_query_name_tuple(memberships) or not _valid_query_name_tuple(
        authority
    ):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"manufacturing rule query has invalid {label} facts",
        )
    authority_names = {_ascii_fold(name) for name in authority}
    if any(_ascii_fold(name) not in authority_names for name in memberships):
        raise PcbRuleResolutionError(
            "invalid_rule_query",
            f"{label} memberships must belong to the supplied class authority",
        )


def _valid_query_name_tuple(values: tuple[str, ...]) -> bool:
    if type(values) is not tuple:
        return False
    if any(type(value) is not str or not value.strip() for value in values):
        return False
    normalized = tuple(_ascii_fold(value) for value in values)
    return len(set(normalized)) == len(normalized)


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
    ordered: list[tuple[int, AltiumPcbRule]] = []
    for rule in rules:
        if rule.rule_kind.strip().casefold() != expected_kind:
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
# Gerbers connect every hole on the plane's own net directly. The other
# kinds listed here still apply their NETSCOPE until a capture confirms the
# override list for them (PolygonConnect first).
_TWO_OBJECT_RULE_KINDS = frozenset(
    {
        "clearance",
        "componentclearance",
        "holetoholeclearance",
        "minimumsoldermasksliver",
        "parallelsegment",
        "polygonconnect",
        "shortcircuit",
        "silktosilkclearance",
        "silktosoldermaskclearance",
        "silkscreenovercomponentpads",
    }
)


def _binary_rule_applies(
    rule: AltiumPcbRule,
    query: ManufacturingBinaryRuleQuery,
) -> bool:
    # Altium's binary rule lookup: the subscope test, then
    # (Scope1(a) and Scope2(b)) or (Scope1(b) and Scope2(a)), each part
    # evaluated only when the parts before it leave the answer open.
    if rule.rule_kind.strip().casefold() in _TWO_OBJECT_RULE_KINDS and not (
        _net_scope_applies(rule, query) and _layer_kind_applies(rule, query)
    ):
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
    return required is None or query.net_relationship == required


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
    if term.predicate == "ObjectKind":
        return _object_kind_comparison_applies(term, query, rule)
    if term.predicate == "Component":
        return _component_comparison_applies(term, query, rule)
    if term.predicate == "InRegion":
        return _region_applies(term.numbers, query, rule)
    assert term.argument is not None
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
    # Not (InAnyComponent or InAnyNet); a polygon is never free,
    # and a board-cutout region is not, which a region query does not tell.
    _require_primitive(query, "IsFree", rule)
    if query.object_kind == "polygon":
        return False
    if query.object_kind == "region":
        raise _unresolved(rule, "requires the region kind for IsFree")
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
_VIA_PAIR_RULE_KIND = "planeclearance"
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

    _require_primitive(query, predicate, rule)
    if query.object_kind in {"polygon", "plane"} or query.object_kind in _PAD_KINDS:
        return None
    if (
        query.object_kind == "via"
        and rule.rule_kind.strip().casefold() != _VIA_PAIR_RULE_KIND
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
    return (name == term.argument) == term.equal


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
    return (designator == term.argument) == term.equal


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
    """A length field against a number, as Altium's properties 40 and 41
    read it: the field's text in the board's unit at three decimals, which
    AsMils and AsMM convert; the comparison is exact on those decimals. A 20
    mil via is ``ViaSize < 21`` on an imperial board, and a 16 mil via
    ``AsMM(ViaDiameter) = 0.406`` on either."""

    units = _field_units(length, query, rule)
    if query.board_unit is None:
        raise _unresolved(rule, "requires the board's unit for a length")
    shown = _shown_length(units, query.board_unit)
    actual = Decimal(_converted(shown, length.unit, query.board_unit)) / 1000
    try:
        expected = Decimal(length.literal)
    except InvalidOperation as exc:
        raise _unresolved(rule, f"cannot read {length.literal!r} as a length") from exc
    return _ORDERING_TESTS[length.ordering](actual, expected)


def _field_units(
    length: _ScopeLength, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> int:
    """The object's length field in source units. A pad has no via
    diameter: its field 40 is empty text, which no comparison takes as a
    number. What other kinds' fields read is not traced."""

    if length.field == "via_diameter" and query.object_kind in _PAD_KINDS:
        raise _ScopeTestFailed
    if query.object_kind != "via" and query.object_kind not in _PAD_KINDS:
        raise _unresolved(rule, "reads a length on pads and vias only")
    units, name = (
        (query.via_diameter_source_units, "via diameter")
        if length.field == "via_diameter"
        else (query.hole_source_units, "hole size")
    )
    if units is None:
        raise _unresolved(rule, f"requires the object's {name}")
    return units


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
    # Property code 64: a pad's plating
    # as a Boolean. Its value on other objects, and on a pad with no hole, is
    # not traced.
    if query.object_kind not in _PAD_KINDS or query.pad_plated is None:
        raise _unresolved(rule, "requires an exact PadIsPlated pad plating fact")
    return (query.pad_plated == _scope_boolean(term, rule)) == term.equal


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
    if expected_name not in {_ascii_fold(name) for name in authority}:
        raise _unresolved(rule, f"names an unresolved {label} {expected!r}")
    return expected_name in {_ascii_fold(name) for name in memberships}


def _pad_class_applies(
    expected: str, query: ManufacturingRuleQuery, rule: AltiumPcbRule
) -> bool:
    # Pads only. The class must exist by its exact name; then a class holding
    # the pad matches by exact name or by wildcard.
    if query.object_kind not in _PAD_KINDS:
        return False
    memberships = query.pad_class_names
    authority = query.pad_class_authority_names
    if memberships is None or authority is None:
        raise _unresolved(rule, "requires exact pad class query authority")
    if expected not in authority:
        if _ascii_fold(expected) in {_ascii_fold(name) for name in authority}:
            # How the class lookup compares case was not traced.
            raise _unresolved(rule, f"names pad class {expected!r} in another case")
        return False
    return any(
        name == expected or _wildcard_match(name, expected) for name in memberships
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
    if query.object_kind != "polygon":
        return False
    actual = query.polygon_definition_name
    authority = query.polygon_definition_authority_names
    if authority is None:
        raise _unresolved(rule, "requires exact IsNamedPolygon definition authority")
    folded = _ascii_fold(expected)
    expected_count = sum(1 for name in authority if _ascii_fold(name) == folded)
    if expected_count == 0:
        raise _unresolved(rule, f"names an unresolved polygon definition {expected!r}")
    if expected_count != 1:
        raise PcbRuleResolutionError(
            "corrupt_identity",
            f"{_rule_label(rule)} encounters ambiguous polygon definition identity",
        )
    return actual is not None and _ascii_fold(actual) == folded


# Both InRegion tests allow 100 internal units (0.01 mil) of slack.
_REGION_SLACK_UNITS = 100


def _region_applies(
    numbers: tuple[float, ...],
    query: ManufacturingRuleQuery,
    rule: AltiumPcbRule,
) -> bool:
    # Each mil bound is rounded to internal units; the test takes a pad's or
    # via's location, or another object's bounding rectangle.
    _require_primitive(query, "InRegion", rule)
    if query.object_kind == "polygon":
        return False
    x1, y1, x2, y2 = (_internal_units(value) for value in numbers)
    region = (x1, y1, x2, y2)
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


_NamePredicate = Callable[[str, ManufacturingRuleQuery, AltiumPcbRule], bool]
_NAME_PREDICATES: dict[str, _NamePredicate] = {
    "InNet": _net_applies,
    "OnLayer": _layer_applies,
    "InNetClass": _net_class_applies,
    "InComponentClass": _component_class_applies,
    "InPadClass": _pad_class_applies,
    "InComponent": _component_designator_applies,
    "HasFootprint": _component_footprint_applies,
    "IsNamedPolygon": _polygon_definition_applies,
    "InNamedPolygon": _named_polygon_owner_applies,
    "InDifferentialPair": _differential_pair_applies,
    "InDifferentialPairClass": _differential_pair_class_applies,
    "HasPad": _has_pad_applies,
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
    "ManufacturingRuleLayerRelationship",
    "ManufacturingRuleNetRelationship",
    "ManufacturingRuleObjectKind",
    "ManufacturingRuleQuery",
    "PcbRuleResolutionError",
    "select_manufacturing_binary_rule",
    "select_manufacturing_rule",
)
