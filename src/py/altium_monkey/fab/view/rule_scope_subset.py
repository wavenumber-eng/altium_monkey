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

_PredicateForm = Literal["bare", "name", "region", "comparison"]
_Ordering = Literal["=", "<>", "<", "<=", ">", ">="]
_JunctionOperator = Literal["and", "or", "xor"]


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
    "istestpoint": _SubsetPredicate("IsTestpoint", "bare"),
    "locked": _SubsetPredicate("Locked", "bare"),
    "iskeepout": _SubsetPredicate("IsKeepOut", "bare"),
    "inpolygon": _SubsetPredicate("InPolygon", "bare"),
    "inpoly": _SubsetPredicate("InPoly", "bare"),
    "inanycomponent": _SubsetPredicate("InAnyComponent", "bare"),
    "inanynet": _SubsetPredicate("InAnyNet", "bare"),
    "isfree": _SubsetPredicate("IsFree", "bare"),
    "oncopper": _SubsetPredicate("OnCopper", "bare"),
    "innet": _SubsetPredicate("InNet", "name"),
    "onlayer": _SubsetPredicate("OnLayer", "name"),
    "innetclass": _SubsetPredicate("InNetClass", "name"),
    "incomponentclass": _SubsetPredicate("InComponentClass", "name"),
    "incomponent": _SubsetPredicate("InComponent", "name"),
    "hasfootprint": _SubsetPredicate("HasFootprint", "name"),
    "isnamedpolygon": _SubsetPredicate("IsNamedPolygon", "name"),
    "innamedpolygon": _SubsetPredicate("InNamedPolygon", "name"),
    "inpadclass": _SubsetPredicate("InPadClass", "name"),
    "inregion": _SubsetPredicate("InRegion", "region"),
    "testpointtop": _SubsetPredicate("TestpointTop", "comparison"),
    "testpointbottom": _SubsetPredicate("TestpointBottom", "comparison"),
    "padisplated": _SubsetPredicate("PadIsPlated", "comparison"),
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
}

# The length properties, by their lower-case names, and the object field each
# reads: ViaSize and ViaDiameter are field 40, the via's diameter; HoleSize,
# Hole and HoleDiameter are field 41, a pad's or via's hole (the rule scope
# query language notes, "Lengths").
_LengthField = Literal["via_diameter", "hole_size"]
_LENGTH_PROPERTIES: dict[str, _LengthField] = {
    "viasize": "via_diameter",
    "viadiameter": "via_diameter",
    "holesize": "hole_size",
    "hole": "hole_size",
    "holediameter": "hole_size",
}
# A length read bare is in the board's unit; AsMils and AsMM convert it.
_LengthUnit = Literal["board", "mils", "mm"]
_UNIT_FUNCTIONS: dict[str, _LengthUnit] = {"asmils": "mils", "asmm": "mm"}
_ORDERINGS: frozenset[str] = frozenset({"=", "<>", "<", "<=", ">", ">="})


@dataclass(frozen=True)
class _ScopeTerm:
    """One supported predicate, named by its Altium spelling."""

    predicate: str
    argument: str | None = None
    numbers: tuple[float, ...] = ()
    # A comparison's operator: '=' is True, '<>' is False.
    equal: bool = True


@dataclass(frozen=True)
class _ScopeLength:
    """A length property compared with a number, ``ViaSize < 21`` or
    ``AsMils(Hole) > 20``: the field, the unit it is read in, the operator
    and the number as written."""

    field: _LengthField
    unit: _LengthUnit
    ordering: _Ordering
    literal: str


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
        if expression.operator in {"=", "<>"}:
            return _comparison(expression)
        _refuse(f"operator {expression.operator!r} is not evaluated", expression)

    def _bare(self, expression: _ScopeName) -> _ScopeTerm:
        predicate = _supported(expression.name, expression)
        if predicate.form != "bare":
            _refuse(f"{predicate.spelling} needs its argument", expression)
        return _ScopeTerm(predicate.spelling)

    def _call(self, expression: _ScopeCall) -> _ScopeTerm:
        predicate = _supported(expression.name, expression)
        if predicate.form == "name":
            if predicate.spelling == "IsNamedPolygon" and not self._polygon_connect:
                _refuse(
                    "IsNamedPolygon is read on PolygonConnect rules only", expression
                )
            return _ScopeTerm(predicate.spelling, argument=_name_argument(expression))
        if predicate.form == "region":
            return _ScopeTerm(predicate.spelling, numbers=_region_arguments(expression))
        _refuse(f"{predicate.spelling} takes no arguments", expression)


def _supported(name: str, expression: _ScopeExpression) -> _SubsetPredicate:
    predicate = _SUBSET_PREDICATES.get(name)
    if predicate is None:
        _refuse(f"predicate {name!r} is not evaluated", expression)
    return predicate


def _comparison(expression: _ScopeBinary) -> _ScopeTerm:
    left = expression.left
    predicate = (
        _SUBSET_PREDICATES.get(left.name) if isinstance(left, _ScopeName) else None
    )
    if predicate is None or predicate.form != "comparison":
        _refuse(
            "only TestpointTop, TestpointBottom, PadIsPlated, ObjectKind, "
            "Component and length comparisons are evaluated",
            left,
        )
    right = expression.right
    if isinstance(right, _ScopeName) and predicate.spelling == "Component":
        # Altium compares an unquoted name with a component's designator as
        # written: `Component=U7` and `Component = U10` take their
        # components' pads as `Component='U8'` does (ADDevelop 26.10.1.6).
        value = right.source_text.strip()
    elif isinstance(right, _ScopeString) and right.quote_style == "single":
        value = right.value
    else:
        _refuse("a comparison value must be single-quoted text", right)
    return _ScopeTerm(
        predicate.spelling, argument=value, equal=expression.operator == "="
    )


def _is_length(expression: _ScopeExpression) -> bool:
    if isinstance(expression, _ScopeName):
        return expression.name in _LENGTH_PROPERTIES
    return isinstance(expression, _ScopeCall) and expression.name in _UNIT_FUNCTIONS


def _length_comparison(expression: _ScopeBinary) -> _ScopeLength:
    """``ViaSize < 21``, ``AsMils(Hole) > 20``: a length property, read in
    the board's unit or converted by AsMils or AsMM, against a number."""

    operand = expression.left
    unit: _LengthUnit = "board"
    if isinstance(operand, _ScopeCall):
        if len(operand.arguments) != 1:
            _refuse(f"{operand.name} takes one length", operand)
        unit = _UNIT_FUNCTIONS[operand.name]
        (operand,) = operand.arguments
    name = operand.name if isinstance(operand, _ScopeName) else None
    field = _LENGTH_PROPERTIES.get(name or "")
    if field is None:
        _refuse("only the via size and hole size are read as lengths", operand)
    return _ScopeLength(
        field,
        unit,
        cast(_Ordering, expression.operator),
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


def _name_argument(expression: _ScopeCall) -> str:
    (argument,) = expression.arguments
    if not isinstance(argument, _ScopeString) or argument.quote_style != "single":
        _refuse("a name argument must be single-quoted text", argument)
    if not argument.value:
        _refuse("an empty name argument is not evaluated", argument)
    return argument.value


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
