"""Compile a parsed PCB rule scope into the subset rule resolution evaluates.

The subset is any Boolean combination (``and``, ``or``, ``xor``, ``&&``,
``||``, ``not``, ``True``, ``False``) of the predicates in
``_SUBSET_PREDICATES`` and of length comparisons (``_ScopeLength``).
Anything else is refused with a reason and the offset of the node at
fault, never guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, NoReturn, TypeAlias, cast

from altium_monkey.altium_pcb_rule_scope_expression import (
    _ScopeBinary,
    _ScopeBoolean,
    _ScopeCall,
    _ScopeExpression,
    _ScopeExpressionSyntaxError,
    _ScopeName,
    _ScopeNumber,
    _ScopeString,
    _ScopeUnary,
    _parse_scope_expression,
)

_PredicateForm = Literal[
    "bare", "name", "name2", "region", "comparison", "bare_or_comparison"
]
_Ordering = Literal["=", "<>", "<", "<=", ">", ">="]
_JunctionOperator = Literal["and", "or", "xor"]


def _pad_property_layer_from_suffix(suffix: str) -> str | None:
    lower = suffix.lower()
    if lower == "alllayers":
        return "all_layers"
    if lower == "toplayer":
        return "top_layer"
    if lower == "bottomlayer":
        return "bottom_layer"
    if lower.startswith("midlayer"):
        rest = lower[len("midlayer") :]
        if rest.isdigit():
            idx = int(rest)
            if 1 <= idx <= 30:
                return f"mid_layer_{idx}"
    return None


@dataclass(frozen=True)
class _SubsetPredicate:
    spelling: str
    form: _PredicateForm


_SUBSET_PREDICATES: dict[str, _SubsetPredicate] = {
    "all": _SubsetPredicate("All", "bare"),
    "ispad": _SubsetPredicate("IsPad", "bare"),
    "isvia": _SubsetPredicate("IsVia", "bare"),
    "istrack": _SubsetPredicate("IsTrack", "bare"),
    "isarc": _SubsetPredicate("IsArc", "bare"),
    "isfill": _SubsetPredicate("IsFill", "bare"),
    "istext": _SubsetPredicate("IsText", "bare"),
    "isregion": _SubsetPredicate("IsRegion", "bare"),
    "ispoly": _SubsetPredicate("IsPoly", "bare"),
    "ispolygon": _SubsetPredicate("IsPolygon", "bare"),
    "istestpoint": _SubsetPredicate("IsTestpoint", "bare"),
    "locked": _SubsetPredicate("Locked", "bare"),
    "iskeepout": _SubsetPredicate("IsKeepOut", "bare"),
    "keepout": _SubsetPredicate("Keepout", "bare_or_comparison"),
    "inpolygon": _SubsetPredicate("InPolygon", "bare"),
    "inpoly": _SubsetPredicate("InPoly", "bare"),
    "inanycomponent": _SubsetPredicate("InAnyComponent", "bare"),
    "inanynet": _SubsetPredicate("InAnyNet", "bare"),
    "isfree": _SubsetPredicate("IsFree", "bare"),
    "oncopper": _SubsetPredicate("OnCopper", "bare"),
    "onmultilayer": _SubsetPredicate("OnMultiLayer", "bare"),
    "ontoplayer": _SubsetPredicate("OnTopLayer", "bare"),
    "ontop": _SubsetPredicate("OnTop", "bare"),
    "onbottomlayer": _SubsetPredicate("OnBottomLayer", "bare"),
    "onbottom": _SubsetPredicate("OnBottom", "bare"),
    "onmid": _SubsetPredicate("OnMid", "bare"),
    "onoutside": _SubsetPredicate("OnOutside", "bare"),
    "onsilkscreen": _SubsetPredicate("OnSilkscreen", "bare"),
    "iscomponentpad": _SubsetPredicate("IsComponentPad", "bare"),
    "iscomponentprimitive": _SubsetPredicate("IsComponentPrimitive", "bare"),
    "iscomponenttext": _SubsetPredicate("IsComponentText", "bare"),
    "isstitchingvia": _SubsetPredicate("IsStitchingVia", "bare"),
    "isthruvia": _SubsetPredicate("IsThruVia", "bare"),
    "isburiedvia": _SubsetPredicate("IsBuriedVia", "bare"),
    "ismicrovia": _SubsetPredicate("IsMicroVia", "bare"),
    "hasroundhole": _SubsetPredicate("HasRoundHole", "bare"),
    "hasslothole": _SubsetPredicate("HasSlotHole", "bare"),
    "hassquarehole": _SubsetPredicate("HasSquareHole", "bare"),
    "isboardcutoutregion": _SubsetPredicate("IsBoardCutoutRegion", "bare"),
    "isboardoutline": _SubsetPredicate("IsBoardOutline", "bare"),
    "isnet": _SubsetPredicate("IsNet", "bare"),
    "isdifferentialpair": _SubsetPredicate("IsDifferentialPair", "bare"),
    "innet": _SubsetPredicate("InNet", "name"),
    "onlayer": _SubsetPredicate("OnLayer", "name"),
    "innetclass": _SubsetPredicate("InNetClass", "name"),
    "incomponentclass": _SubsetPredicate("InComponentClass", "name"),
    "incomponent": _SubsetPredicate("InComponent", "name"),
    "hasfootprint": _SubsetPredicate("HasFootprint", "name"),
    "hasfootprintpad": _SubsetPredicate("HasFootprintPad", "name2"),
    "isnamedpolygon": _SubsetPredicate("IsNamedPolygon", "name"),
    "innamedpolygon": _SubsetPredicate("InNamedPolygon", "name"),
    "inpadclass": _SubsetPredicate("InPadClass", "name"),
    "inlayerclass": _SubsetPredicate("InLayerClass", "name"),
    "inpolygonclass": _SubsetPredicate("InPolygonClass", "name"),
    "indrilllayerpair": _SubsetPredicate("InDrillLayerPair", "name"),
    "innamedunion": _SubsetPredicate("InNamedUnion", "name"),
    "withinroom": _SubsetPredicate("WithinRoom", "name"),
    "touchesroom": _SubsetPredicate("TouchesRoom", "name"),
    "inregion": _SubsetPredicate("InRegion", "region"),
    "inregionabsolute": _SubsetPredicate("InRegionAbsolute", "region"),
    "inregionrelative": _SubsetPredicate("InRegionRelative", "region"),
    "testpointtop": _SubsetPredicate("TestpointTop", "comparison"),
    "testpointbottom": _SubsetPredicate("TestpointBottom", "comparison"),
    "padisplated": _SubsetPredicate("PadIsPlated", "bare_or_comparison"),
    "isthrupin": _SubsetPredicate("IsThruPin", "bare"),
    "issmtpin": _SubsetPredicate("IsSMTPin", "bare"),
    "inanydifferentialpair": _SubsetPredicate("InAnyDifferentialPair", "bare"),
    "indifferentialpair": _SubsetPredicate("InDifferentialPair", "name"),
    "indifferentialpairclass": _SubsetPredicate("InDifferentialPairClass", "name"),
    "haspad": _SubsetPredicate("HasPad", "name"),
    "isfabtestpoint": _SubsetPredicate("IsFabTestpoint", "bare"),
    "isassytestpoint": _SubsetPredicate("IsAssyTestpoint", "bare"),
    "objectkind": _SubsetPredicate("ObjectKind", "comparison"),
    "component": _SubsetPredicate("Component", "comparison"),
    "layer": _SubsetPredicate("Layer", "comparison"),
    "net": _SubsetPredicate("Net", "comparison"),
    "name": _SubsetPredicate("Name", "comparison"),
    "isxsignal": _SubsetPredicate("IsXSignal", "name"),
    "inxsignal": _SubsetPredicate("InXSignal", "name"),
    "inxsignalclass": _SubsetPredicate("InXSignalClass", "name"),
    "ispinpair": _SubsetPredicate("IsPinPair", "name"),
    "inpinpair": _SubsetPredicate("InPinPair", "name"),
    "inpinpairclass": _SubsetPredicate("InPinPairClass", "name"),
    "inxnet": _SubsetPredicate("InXNet", "name"),
    "inxnetclass": _SubsetPredicate("InXNetClass", "name"),
}

# The length properties, by their lower-case names, and the object field each
# reads: ViaSize and ViaDiameter are field 40, the via's diameter; HoleSize,
# Hole and HoleDiameter are field 41, a pad's or via's hole; Width is a track
# or arc's width; PadXSize_<layer> and PadYSize_<layer> are pad land sizes.
_LengthField = str
_LENGTH_PROPERTIES: dict[str, _LengthField] = {
    "viasize": "via_diameter",
    "viadiameter": "via_diameter",
    "holesize": "hole_size",
    "hole": "hole_size",
    "holediameter": "hole_size",
    "width": "width",
}


def _length_field_from_name(name: str) -> _LengthField | None:
    lower = name.lower()
    direct = _LENGTH_PROPERTIES.get(lower)
    if direct is not None:
        return direct
    if lower.startswith("padxsize_"):
        layer = _pad_property_layer_from_suffix(lower[len("padxsize_") :])
        return f"pad_x_size_{layer}" if layer is not None else None
    if lower.startswith("padysize_"):
        layer = _pad_property_layer_from_suffix(lower[len("padysize_") :])
        return f"pad_y_size_{layer}" if layer is not None else None
    return None


def _dynamic_comparison_from_name(name: str) -> tuple[str, str] | None:
    lower = name.lower()
    if lower.startswith("padshape_"):
        layer = _pad_property_layer_from_suffix(lower[len("padshape_") :])
        return ("PadShape", layer) if layer is not None else None
    if lower.startswith("pad_cornerradius_"):
        layer = _pad_property_layer_from_suffix(lower[len("pad_cornerradius_") :])
        return ("PadCornerRadius", layer) if layer is not None else None
    return None


# A length read bare is in the board's unit; AsMils and AsMM convert it.
_LengthUnit = Literal["board", "mils", "mm"]
_UNIT_FUNCTIONS: dict[str, _LengthUnit] = {"asmils": "mils", "asmm": "mm"}
_ORDERINGS: frozenset[str] = frozenset({"=", "<>", "<", "<=", ">", ">="})


@dataclass(frozen=True)
class _ScopeTerm:
    """One supported predicate, named by its Altium spelling."""

    predicate: str
    argument: str | None = None
    second_argument: str | None = None
    pad_layer: str | None = None
    numbers: tuple[float, ...] = ()
    # A comparison's operator: '=' / 'like' is True, '<>' is False.
    equal: bool = True
    like: bool = False
    unquoted_argument: bool = False


@dataclass(frozen=True)
class _ScopeLength:
    """A length property compared with a number or another length property,
    ``ViaSize < 21``, ``AsMils(Hole) > 20``, or
    ``PadXSize_TopLayer = PADYSize_TopLayer``."""

    field: _LengthField
    unit: _LengthUnit
    ordering: _Ordering
    literal: str
    rhs_field: tuple[_LengthField, _LengthUnit] | None = None
    rounded_integer: bool = False


@dataclass(frozen=True)
class _ScopeConstant:
    value: bool


@dataclass(frozen=True)
class _ScopeNegation:
    operand: _CompiledScope


@dataclass(frozen=True)
class _ScopeJunction:
    operator: _JunctionOperator
    left: _CompiledScope
    right: _CompiledScope


_CompiledScope: TypeAlias = (
    _ScopeTerm | _ScopeLength | _ScopeConstant | _ScopeNegation | _ScopeJunction
)


@dataclass(frozen=True)
class _ScopeRefusal:
    """Why a scope is outside the subset, at the offset of the node at fault."""

    reason: str
    position: int


class _ScopeRefused(Exception):
    def __init__(self, refusal: _ScopeRefusal) -> None:
        super().__init__(refusal.reason)
        self.refusal = refusal


_JUNCTIONS: dict[str, _JunctionOperator] = {
    "and": "and",
    "&&": "and",
    "or": "or",
    "||": "or",
    "xor": "xor",
}


def _compile_scope(
    expression: _ScopeExpression,
    *,
    polygon_connect: bool,
) -> _CompiledScope | _ScopeRefusal:
    """The subset scope an expression is, or why it is not one.

    ``IsNamedPolygon`` is read only on PolygonConnect rules, where the rule
    resolution has its polygon name authority.
    """

    try:
        return _Compiler(polygon_connect).compile(expression)
    except _ScopeRefused as refused:
        return refused.refusal


@lru_cache(maxsize=4096)
def _compile_scope_text(
    source_text: str,
    *,
    polygon_connect: bool,
) -> _CompiledScope | _ScopeRefusal | _ScopeExpressionSyntaxError:
    """Parse and compile scope text; the result is cached by text."""

    try:
        parsed = _parse_scope_expression(source_text)
    except _ScopeExpressionSyntaxError as error:
        return error
    return _compile_scope(parsed, polygon_connect=polygon_connect)


class _Compiler:
    def __init__(self, polygon_connect: bool) -> None:
        self._polygon_connect = polygon_connect

    def compile(self, expression: _ScopeExpression) -> _CompiledScope:
        if isinstance(expression, _ScopeBinary):
            return self._binary(expression)
        if isinstance(expression, _ScopeUnary):
            if expression.operator != "not":
                _refuse(f"unary {expression.operator!r} is not a scope", expression)
            return _ScopeNegation(self.compile(expression.operand))
        if isinstance(expression, _ScopeBoolean):
            return _ScopeConstant(expression.value)
        if isinstance(expression, _ScopeName):
            return self._bare(expression)
        if isinstance(expression, _ScopeCall):
            return self._call(expression)
        _refuse(f"{_node_label(expression)} is not a scope", expression)

    def _binary(self, expression: _ScopeBinary) -> _CompiledScope:
        junction = _JUNCTIONS.get(expression.operator)
        if junction is not None:
            return _ScopeJunction(
                junction,
                self.compile(expression.left),
                self.compile(expression.right),
            )
        if expression.operator in _ORDERINGS and _is_length(expression.left):
            return _length_comparison(expression)
        and_length = self._try_boolean_and_length_comparison(expression)
        if and_length is not None:
            return and_length
        if expression.operator in {"=", "<>"}:
            return _comparison(expression, like=False)
        if expression.operator == "like":
            return _comparison(expression, like=True)
        _refuse(f"operator {expression.operator!r} is not evaluated", expression)

    def _try_boolean_and_length_comparison(
        self, expression: _ScopeBinary
    ) -> _CompiledScope | None:
        """Handle Pascal precedence ``(bool_expr and length) > N`` where ``N >= 0``."""
        if expression.operator not in {">", ">="}:
            return None
        left = expression.left
        if not (
            isinstance(left, _ScopeBinary)
            and left.operator == "and"
            and _is_length(left.right)
        ):
            return None
        try:
            literal = _number_literal(expression.right)
            rhs_val = float(literal)
        except (_ScopeRefused, ValueError):
            return None
        if (expression.operator == ">" and rhs_val < 0.0) or (
            expression.operator == ">=" and rhs_val <= 0.0
        ):
            return None
        field, unit = _extract_length_operand(left.right)
        ordering = cast(_Ordering, expression.operator)
        return _ScopeJunction(
            "and",
            self.compile(left.left),
            _ScopeLength(field, unit, ordering, literal, rounded_integer=True),
        )

    def _bare(self, expression: _ScopeName) -> _ScopeTerm:
        predicate = _supported(expression.name, expression)
        if predicate.form == "bare":
            return _ScopeTerm(predicate.spelling)
        if predicate.form == "bare_or_comparison":
            if predicate.spelling == "PadIsPlated":
                return _ScopeTerm(predicate.spelling, argument=None, equal=True)
            return _ScopeTerm(predicate.spelling, argument="True", equal=True)
        _refuse(f"{predicate.spelling} needs its argument", expression)

    def _call(self, expression: _ScopeCall) -> _CompiledScope:
        predicate = _supported(expression.name, expression)
        if predicate.form == "name":
            if predicate.spelling == "IsNamedPolygon" and not self._polygon_connect:
                _refuse(
                    "IsNamedPolygon is read on PolygonConnect rules only", expression
                )
            if predicate.spelling == "InComponent" and len(expression.arguments) > 1:
                first_arg, first_unquoted = _single_name_argument(
                    predicate.spelling, expression.arguments[0]
                )
                combined: _CompiledScope = _ScopeTerm(
                    predicate.spelling,
                    argument=first_arg,
                    unquoted_argument=first_unquoted,
                )
                for arg_expr in expression.arguments[1:]:
                    arg, unquoted = _single_name_argument(predicate.spelling, arg_expr)
                    combined = _ScopeJunction(
                        "or",
                        combined,
                        _ScopeTerm(
                            predicate.spelling,
                            argument=arg,
                            unquoted_argument=unquoted,
                        ),
                    )
                return combined
            arg, unquoted = _name_argument(predicate.spelling, expression)
            return _ScopeTerm(
                predicate.spelling, argument=arg, unquoted_argument=unquoted
            )
        if predicate.form == "name2":
            first, second = _two_name_arguments(expression)
            return _ScopeTerm(
                predicate.spelling, argument=first, second_argument=second
            )
        if predicate.form == "region":
            return _ScopeTerm(predicate.spelling, numbers=_region_arguments(expression))
        _refuse(f"{predicate.spelling} takes no arguments", expression)


def _supported(name: str, expression: _ScopeExpression) -> _SubsetPredicate:
    predicate = _SUBSET_PREDICATES.get(name)
    if predicate is None:
        _refuse(f"predicate {name!r} is not evaluated", expression)
    return predicate


def _comparison(expression: _ScopeBinary, *, like: bool) -> _ScopeTerm:
    left = expression.left
    predicate_spelling: str | None = None
    pad_layer: str | None = None
    if isinstance(left, _ScopeName):
        predicate = _SUBSET_PREDICATES.get(left.name)
        if predicate is not None and predicate.form in {
            "comparison",
            "bare_or_comparison",
        }:
            predicate_spelling = predicate.spelling
        else:
            dynamic = _dynamic_comparison_from_name(left.name)
            if dynamic is not None:
                predicate_spelling, pad_layer = dynamic
    if predicate_spelling is None:
        _refuse(
            "only TestpointTop, TestpointBottom, PadIsPlated, Keepout, ObjectKind, "
            "Component, Layer, Net, Name, pad-shape/corner-radius and length "
            "comparisons are evaluated",
            left,
        )
    right = expression.right
    if isinstance(right, _ScopeName) and predicate_spelling == "Component":
        # Altium compares an unquoted name with a component's designator as
        # written: `Component=U7` and `Component = U10` take their components'
        # pads as `Component='U8'` does.
        value = right.source_text.strip()
    elif isinstance(right, _ScopeString) and right.quote_style == "single":
        value = right.value
    else:
        _refuse("a comparison value must be single-quoted text", right)
    return _ScopeTerm(
        predicate_spelling,
        argument=value,
        pad_layer=pad_layer,
        equal=True if like else (expression.operator == "="),
        like=like,
    )


def _is_length(expression: _ScopeExpression) -> bool:
    if isinstance(expression, _ScopeName):
        return _length_field_from_name(expression.name) is not None
    return isinstance(expression, _ScopeCall) and expression.name in _UNIT_FUNCTIONS


def _extract_length_operand(
    operand: _ScopeExpression,
) -> tuple[_LengthField, _LengthUnit]:
    unit: _LengthUnit = "board"
    if isinstance(operand, _ScopeCall):
        if len(operand.arguments) != 1:
            _refuse(f"{operand.name} takes one length", operand)
        unit = _UNIT_FUNCTIONS[operand.name]
        (operand,) = operand.arguments
    name = operand.name if isinstance(operand, _ScopeName) else None
    field = _length_field_from_name(name or "")
    if field is None:
        _refuse(
            "only via size, hole size, width and pad sizes are read as lengths",
            operand,
        )
    return field, unit


def _length_comparison(expression: _ScopeBinary) -> _ScopeLength:
    """``ViaSize < 21``, ``AsMils(Hole) > 20``,
    ``PadXSize_TopLayer = PADYSize_TopLayer``."""

    field, unit = _extract_length_operand(expression.left)
    ordering = cast(_Ordering, expression.operator)
    if _is_length(expression.right):
        rhs_field, rhs_unit = _extract_length_operand(expression.right)
        return _ScopeLength(
            field,
            unit,
            ordering,
            "",
            rhs_field=(rhs_field, rhs_unit),
        )
    return _ScopeLength(
        field,
        unit,
        ordering,
        _number_literal(expression.right),
    )


def _number_literal(argument: _ScopeExpression) -> str:
    sign = ""
    if isinstance(argument, _ScopeUnary) and argument.operator in {"-", "+"}:
        sign = "-" if argument.operator == "-" else ""
        argument = argument.operand
    if not isinstance(argument, _ScopeNumber) or argument.literal.startswith("$"):
        _refuse("a length is compared with a decimal number", argument)
    return sign + argument.literal


_UNQUOTED_NAME_PREDICATES = frozenset(
    {
        "InNet",
        "InComponent",
        "InNetClass",
        "InComponentClass",
        "InPadClass",
        "InLayerClass",
        "InPolygonClass",
        "InDifferentialPair",
        "InDifferentialPairClass",
        "HasPad",
        "HasFootprint",
        "IsXSignal",
        "InXSignal",
        "InXSignalClass",
        "IsPinPair",
        "InPinPair",
        "InPinPairClass",
        "InXNet",
        "InXNetClass",
    }
)


def _single_name_argument(
    predicate_spelling: str, argument: _ScopeExpression
) -> tuple[str, bool]:
    if isinstance(argument, _ScopeString) and argument.quote_style == "single":
        if not argument.value:
            _refuse("an empty name argument is not evaluated", argument)
        return argument.value, False
    if (
        isinstance(argument, _ScopeName)
        and predicate_spelling in _UNQUOTED_NAME_PREDICATES
        and argument.name not in _SUBSET_PREDICATES
        and _length_field_from_name(argument.name) is None
    ):
        return argument.source_text.strip(), True
    _refuse("a name argument must be single-quoted text", argument)


def _name_argument(predicate_spelling: str, expression: _ScopeCall) -> tuple[str, bool]:
    if len(expression.arguments) != 1:
        _refuse("a name predicate takes one argument", expression)
    return _single_name_argument(predicate_spelling, expression.arguments[0])


def _two_name_arguments(expression: _ScopeCall) -> tuple[str, str]:
    if len(expression.arguments) != 2:
        _refuse("requires two single-quoted name arguments", expression)
    first, second = expression.arguments
    for arg in (first, second):
        if not isinstance(arg, _ScopeString) or arg.quote_style != "single":
            _refuse("a name argument must be single-quoted text", arg)
        if not arg.value:
            _refuse("an empty name argument is not evaluated", arg)
    assert isinstance(first, _ScopeString) and isinstance(second, _ScopeString)
    return first.value, second.value


def _region_arguments(expression: _ScopeCall) -> tuple[float, ...]:
    return tuple(_number_argument(argument) for argument in expression.arguments)


def _number_argument(argument: _ScopeExpression) -> float:
    negate = False
    if isinstance(argument, _ScopeUnary) and argument.operator in {"-", "+"}:
        negate = argument.operator == "-"
        argument = argument.operand
    if not isinstance(argument, _ScopeNumber):
        _refuse("a region bound must be a number", argument)
    value = float(argument.value)
    return -value if negate else value


def _node_label(expression: _ScopeExpression) -> str:
    labels: dict[type, str] = {
        _ScopeString: "text",
        _ScopeNumber: "a number",
    }
    return labels.get(type(expression), "this operand")


def _refuse(reason: str, expression: _ScopeExpression) -> NoReturn:
    raise _ScopeRefused(_ScopeRefusal(reason, expression.start))


__all__: tuple[str, ...] = ()
