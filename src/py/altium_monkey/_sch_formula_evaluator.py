"""Altium's schematic formula evaluator for whole names and simple expressions.

Twin of Rust ``source_formula_expression`` and the prepared formula chain in
``source_parameter_context``. Altium's formula evaluation looks the whole
text up as one name first, from the expression's own level down (a document
row searches from the special-string level 4). An expression already being
calculated is skipped for a lower one of the same name; when only such
expressions name it, the calculation throws and the raw text is kept. When no
level names the text, its split elements and their variable values feed
``DataTable.Compute``; this port
calculates string and integer operands with ``+``, ``-``, ``*`` and
parentheses. A chain of whole-name links is followed in a loop; formulas
nested in element paths stop at ``NESTING_LIMIT``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

PROJECT, HIERARCHY, DOCUMENT, SPECIAL, OBJECT = 0, 1, 2, 4, 5
_LEVELS_DESCENDING = (OBJECT, SPECIAL, DOCUMENT, HIERARCHY, PROJECT)
_NON_DELIMITERS = ".,_%#"
# Formulas nested in one another's element path (a variable whose value is
# itself an expression) are calculated recursively, and this many levels draw.
# Altium's expression calculation and variable lookup recurse with no
# depth limit, so a deep enough nesting overflows Altium's stack. This is a
# stack-safety depth, not a content cap: a deeper formula keeps its raw text,
# as a chain Altium cannot calculate does (Altium's formula evaluation), and is
# reported. Twin of Rust FORMULA_NESTING_LIMIT.
NESTING_LIMIT = 128


@dataclass(frozen=True, slots=True)
class FormulaResult:
    """``value`` for ``kind == "value"``; otherwise the reason it has none."""

    kind: Literal[
        "value", "missing", "recursive", "too_deep", "name_error", "unsupported"
    ]
    value: str = ""


MISSING = FormulaResult("missing")
RECURSIVE = FormulaResult("recursive")
TOO_DEEP = FormulaResult("too_deep")
UNSUPPORTED = FormulaResult("unsupported")


@dataclass(frozen=True, slots=True)
class _Follow:
    """A name's row at ``level`` holds ``=body``, calculated in turn."""

    level: int
    body: str


# One level's row for a name, or None.
LevelLookup = Callable[[str, int], "str | None"]


def calculate_formula(
    body: str,
    lookup: LevelLookup,
    *,
    start: int = OBJECT,
    hierarchical: bool = False,
    active: tuple[tuple[str, int], ...] = (),
) -> FormulaResult:
    """Calculate the text after ``=`` from level ``start``.

    ``active`` names the expressions already being calculated, such as the
    receiving parameter itself at the object level.
    """
    return _calculate(body, start, lookup, hierarchical, list(active))


def _calculate(
    body: str,
    start: int,
    lookup: LevelLookup,
    hierarchical: bool,
    active: list[tuple[str, int]],
    nesting: int = 0,
) -> FormulaResult:
    """Altium recurses once per ``=Other`` link; this loop follows the links
    in turn, so a chain of any length takes no stack. ``nesting`` counts the
    element paths this formula is a variable of."""
    base = len(active)
    try:
        step = _whole_name(body, start, lookup, active)
        while isinstance(step, _Follow):
            active.append((body.upper(), step.level))
            body = step.body
            # A document row's formula searches from the special strings.
            start = SPECIAL if step.level == DOCUMENT else step.level
            step = _whole_name(body, start, lookup, active)
        followed = len(active) > base
        if step.kind == "missing":
            step = _elements(body, start, lookup, hierarchical, active, nesting)
    finally:
        del active[base:]
    # Altium's expression variable reads a missing name as empty text.
    return FormulaResult("value", "") if followed and step.kind == "missing" else step


def _elements(
    body: str,
    start: int,
    lookup: LevelLookup,
    hierarchical: bool,
    active: list[tuple[str, int]],
    nesting: int,
) -> FormulaResult:
    """Altium's element path for a text no level names as a whole."""
    if not _has_elements(body):
        # One element. Altium's variable lookup asks the supplier for the
        # same name, which no level holds, so only its own text is left: a
        # number reads as itself and DataTable.Compute calculates it
        # ("PWREN# =1" is captured "PWREN# 1").
        if not _is_number(body):
            return MISSING
        result = evaluate_expression(
            body, lambda _name: MISSING, hierarchical=hierarchical
        )
        return result if result.kind == "value" else MISSING
    if nesting >= NESTING_LIMIT:
        # Too deep to calculate here: the formula keeps its raw text.
        return TOO_DEEP

    def variable(name: str) -> FormulaResult:
        return _calculate(name, start, lookup, hierarchical, active, nesting + 1)

    return evaluate_expression(body, variable, hierarchical=hierarchical)


def _whole_name(
    name: str,
    start: int,
    lookup: LevelLookup,
    active: list[tuple[str, int]],
) -> FormulaResult | _Follow:
    """The value of ``name`` from level ``start`` down, or the formula its
    row holds for the caller to follow."""
    key = name.upper()
    recursive = False
    for level in _LEVELS_DESCENDING:
        if level > start:
            continue
        value = lookup(name, level)
        if value is None:
            continue
        if (key, level) in active:
            recursive = True
            continue
        if not value.startswith("="):
            return FormulaResult("value", value)
        return _Follow(level, value[1:])
    return RECURSIVE if recursive else MISSING


def _has_elements(body: str) -> bool:
    return any(not c.isalnum() and c not in _NON_DELIMITERS for c in body)


def _is_delimiter(character: str) -> bool:
    return character not in _NON_DELIMITERS and not character.isalnum()


def _inside_apostrophes(text: str, start: int) -> bool:
    for character in text[start:]:
        if character == "'":
            return True
        if not character.isspace() and _is_delimiter(character):
            return False
    return False


@dataclass(slots=True)
class _SplitState:
    elements: list[tuple[str, str]]
    kind: str | None = None
    text: str = ""
    in_literal: bool = False
    in_quoted: bool = False

    def flush(self) -> None:
        if self.kind is not None:
            self.elements.append((self.kind, self.text))
        self.kind = None
        self.text = ""


def _split_literal_char(
    state: _SplitState, expression: str, index: int, character: str
) -> bool:
    if (
        character == "'"
        and state.in_literal
        and not _inside_apostrophes(expression, index + 1)
    ):
        state.in_literal = False
        state.text += character
        state.flush()
        return True
    if character == "'" and not state.in_literal:
        state.flush()
        state.kind, state.text, state.in_literal = "literal", character, True
        return True
    if state.kind == "literal":
        state.text += character
        return True
    return False


def _split_quoted_char(state: _SplitState, character: str) -> bool:
    if character == '"' and state.in_quoted:
        state.in_quoted = False
        state.flush()
        return True
    if character == '"':
        state.flush()
        state.kind, state.text, state.in_quoted = "variable", "", True
        return True
    if state.kind == "variable":
        state.text += character
        return True
    return False


def _split_plain_char(state: _SplitState, character: str) -> bool:
    if character == "(" and state.kind == "variable":
        return False  # Functions are not calculated here.
    next_kind = (
        "variable"
        if not _is_delimiter(character)
        or _scientific(character, state.kind, state.text)
        else "constant"
    )
    if state.kind != next_kind:
        state.flush()
        state.kind = next_kind
    state.text += character
    return True


def _split(expression: str) -> list[tuple[str, str]] | None:
    """Altium's expression split as (kind, text) elements; None to refuse."""
    state = _SplitState(elements=[])
    for index, character in enumerate(expression):
        if character == "'" or state.in_literal:
            ok = _split_literal_char(state, expression, index, character)
        elif character == '"' or state.in_quoted:
            ok = _split_quoted_char(state, character)
        else:
            ok = _split_plain_char(state, character)
        if not ok:
            return None
    state.flush()
    return state.elements


def _scientific(character: str, kind: str | None, text: str) -> bool:
    if character not in "+-" or kind != "variable" or not text.endswith("e"):
        return False
    try:
        float(text[:-1])
    except ValueError:
        return False
    return True


def _escape_apostrophe(value: str) -> str:
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return "'" + value[1:-1].replace("'", "''") + "'"
    return value.replace("'", "''")


def _is_number(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return True


def _wrap(value: str) -> str:
    """Wrap a variable value as Altium's expression variable does."""
    if (
        _is_number(value)
        and "E" not in value.upper()
        and not (len(value) > 1 and value.startswith(("0", "-0", "+0")))
    ):
        return value.replace(",", ".")
    escaped = _escape_apostrophe(value)
    if len(escaped) >= 2 and escaped.startswith("'") and escaped.endswith("'"):
        return escaped if escaped != "''" else "''''"
    return f"'{escaped}'"


def evaluate_expression(
    expression: str,
    variable: Callable[[str], FormulaResult],
    *,
    hierarchical: bool = False,
) -> FormulaResult:
    """Altium's element path for the text after ``=``."""
    elements = _split(expression)
    if elements is None:
        return UNSUPPORTED
    calculated = ""
    for kind, text in elements:
        if kind == "literal":
            calculated += _escape_apostrophe(text.strip())
        elif kind == "constant":
            calculated += text.strip()
        else:
            value = _variable_value(text, variable, hierarchical)
            if isinstance(value, FormulaResult):
                return value
            calculated += value
    computed = _compute(calculated)
    if computed is None:
        return UNSUPPORTED
    if computed is False:
        return FormulaResult("name_error", "#NAME?")
    return FormulaResult("value", computed)


def _special_variable_literal(name: str, lower: str) -> str | FormulaResult | None:
    if name and len(name) % 6 == 0 and lower == "#13#10" * (len(name) // 6):
        return "'" + "\r\n" * (len(name) // 6) + "'"
    if name.startswith("#") and name[1:].lstrip("+-").isdigit():
        return f"'{int(name[1:]) & 0xFFFF}'"
    if lower in ("pi", "e"):
        return UNSUPPORTED
    return None


def _variable_value(
    name: str, variable: Callable[[str], FormulaResult], hierarchical: bool
) -> str | FormulaResult:
    lower = name.lower()
    special = _special_variable_literal(name, lower)
    if special is not None:
        return special
    result = variable(name)
    if result.kind == "value":
        return _wrap(result.value)
    if result.kind != "missing":
        return result
    if lower == "value":
        return _wrap("Value" if hierarchical else "=Value")
    if _is_number(name):
        return name.replace(",", ".")
    if name[:1].isdigit():
        return FormulaResult("name_error", "#NAME?")
    return "''"


def _compute(text: str) -> str | Literal[False] | None:
    """DataTable.Compute for string and integer operands.

    Returns the text, False for a Compute failure, None for grammar this port
    does not calculate.
    """
    tokens = _tokenize(text)
    if tokens is None or tokens is False:
        return tokens
    if not tokens:
        return False
    parser = _Parser(tokens)
    try:
        value = parser.expression()
    except _ComputeFailure:
        return False
    except _NotCalculated:
        return None
    if parser.position != len(tokens):
        return False
    return value if isinstance(value, str) else str(value)


class _ComputeFailure(Exception):
    pass


class _NotCalculated(Exception):
    pass


def _scan_string_token(text: str, start: int) -> tuple[str, int] | None:
    value = ""
    index = start + 1
    while index < len(text):
        if text[index] == "'":
            if text[index + 1 : index + 2] == "'":
                value += "'"
                index += 2
                continue
            return value, index + 1
        value += text[index]
        index += 1
    return None


def _scan_integer_token(text: str, start: int) -> tuple[int, int] | None:
    index = start
    while index < len(text) and text[index].isascii() and text[index].isdigit():
        index += 1
    if index < len(text) and (text[index].isalnum() or text[index] == "."):
        return None
    return int(text[start:index]), index


def _tokenize(text: str) -> list[tuple[str, object]] | Literal[False] | None:
    tokens: list[tuple[str, object]] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character.isspace():
            index += 1
        elif character == "'":
            scanned = _scan_string_token(text, index)
            if scanned is None:
                return False
            value, index = scanned
            tokens.append(("text", value))
        elif character.isdigit() and character.isascii():
            scanned_int = _scan_integer_token(text, index)
            if scanned_int is None:
                return None
            number, index = scanned_int
            tokens.append(("integer", number))
        elif character in "+-*()":
            tokens.append(("operator", character))
            index += 1
        else:
            return None
    return tokens


_ADDITIVE_OPS = frozenset({"+", "-", "*"})
_MUL_OPS = frozenset({"*"})


def _apply_binary_op(op: str, left: str | int, right: str | int) -> str | int:
    if op == "*":
        if not (isinstance(left, int) and isinstance(right, int)):
            raise _NotCalculated
        return left * right
    if isinstance(left, int) and isinstance(right, int):
        return left + right if op == "+" else left - right
    if op == "+":
        return f"{left}{right}"
    raise _ComputeFailure


def _reduce_unaries(ops: list[str], values: list[str | int]) -> None:
    while ops and ops[-1] == "neg":
        ops.pop()
        if not values or not isinstance(values[-1], int):
            raise _ComputeFailure
        values[-1] = -values[-1]


def _reduce_binary_ops(
    ops: list[str], values: list[str | int], active_ops: frozenset[str]
) -> None:
    while ops and ops[-1] in active_ops:
        op = ops.pop()
        if len(values) < 2:
            raise _ComputeFailure
        right = values.pop()
        left = values.pop()
        values.append(_apply_binary_op(op, left, right))


class _Parser:
    def __init__(self, tokens: list[tuple[str, object]]) -> None:
        self.tokens = tokens
        self.position = 0

    def _step_operand(
        self, token: tuple[str, object], ops: list[str], values: list[str | int]
    ) -> bool:
        kind, value = token
        if token == ("operator", "-"):
            ops.append("neg")
            return True
        if token == ("operator", "("):
            ops.append("(")
            return True
        if kind == "text":
            values.append(str(value))
            _reduce_unaries(ops, values)
            return False
        if kind == "integer":
            values.append(int(value))  # type: ignore[call-overload]
            _reduce_unaries(ops, values)
            return False
        raise _ComputeFailure

    def _step_operator(
        self, token: tuple[str, object], ops: list[str], values: list[str | int]
    ) -> bool:
        if token == ("operator", "*"):
            _reduce_binary_ops(ops, values, _MUL_OPS)
            ops.append("*")
            return True
        if token in (("operator", "+"), ("operator", "-")):
            _reduce_binary_ops(ops, values, _ADDITIVE_OPS)
            ops.append(str(token[1]))
            return True
        if token == ("operator", ")"):
            _reduce_binary_ops(ops, values, _ADDITIVE_OPS)
            if not ops or ops.pop() != "(":
                raise _ComputeFailure
            _reduce_unaries(ops, values)
            return False
        raise _ComputeFailure

    def expression(self) -> str | int:
        values: list[str | int] = []
        ops: list[str] = []
        expect_operand = True
        for token in self.tokens:
            self.position += 1
            if expect_operand:
                expect_operand = self._step_operand(token, ops, values)
            else:
                expect_operand = self._step_operator(token, ops, values)
        if expect_operand:
            raise _ComputeFailure
        while ops:
            op = ops.pop()
            if op == "(" or len(values) < 2:
                raise _ComputeFailure
            right = values.pop()
            left = values.pop()
            values.append(_apply_binary_op(op, left, right))
        if len(values) != 1:
            raise _ComputeFailure
        return values[0]
