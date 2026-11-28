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


def _split(expression: str) -> list[tuple[str, str]] | None:
    """Altium's expression split as (kind, text) elements; None to refuse."""
    elements: list[tuple[str, str]] = []
    kind: str | None = None
    text = ""
    in_literal = in_quoted = False

    def flush() -> None:
        nonlocal kind, text
        if kind is not None:
            elements.append((kind, text))
        kind, text = None, ""

    for index, character in enumerate(expression):
        if character == "'" or in_literal:
            if (
                character == "'"
                and in_literal
                and not _inside_apostrophes(expression, index + 1)
            ):
                in_literal = False
                text += character
                flush()
            elif character == "'" and not in_literal:
                flush()
                kind, text, in_literal = "literal", character, True
            elif kind == "literal":
                text += character
            else:
                return None
        elif character == '"' or in_quoted:
            if character == '"' and in_quoted:
                in_quoted = False
                flush()
            elif character == '"':
                flush()
                kind, text, in_quoted = "variable", "", True
            elif kind == "variable":
                text += character
            else:
                return None
        elif character == "(" and kind == "variable":
            return None  # Functions are not calculated here.
        elif not _is_delimiter(character) or _scientific(character, kind, text):
            if kind != "variable":
                flush()
                kind = "variable"
            text += character
        else:
            if kind != "constant":
                flush()
                kind = "constant"
            text += character
    flush()
    return elements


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


def _variable_value(
    name: str, variable: Callable[[str], FormulaResult], hierarchical: bool
) -> str | FormulaResult:
    lower = name.lower()
    if name and len(name) % 6 == 0 and lower == "#13#10" * (len(name) // 6):
        return "'" + "\r\n" * (len(name) // 6) + "'"
    if name.startswith("#") and name[1:].lstrip("+-").isdigit():
        return f"'{int(name[1:]) & 0xFFFF}'"
    if lower in ("pi", "e"):
        return UNSUPPORTED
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


def _tokenize(text: str) -> list[tuple[str, object]] | Literal[False] | None:
    tokens: list[tuple[str, object]] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character.isspace():
            index += 1
        elif character == "'":
            value = ""
            index += 1
            while True:
                if index >= len(text):
                    return False
                if text[index] == "'" and text[index + 1 : index + 2] == "'":
                    value += "'"
                    index += 2
                elif text[index] == "'":
                    index += 1
                    break
                else:
                    value += text[index]
                    index += 1
            tokens.append(("text", value))
        elif character.isdigit() and character.isascii():
            start = index
            while index < len(text) and text[index].isascii() and text[index].isdigit():
                index += 1
            if index < len(text) and (text[index].isalnum() or text[index] == "."):
                return None
            tokens.append(("integer", int(text[start:index])))
        elif character in "+-*()":
            tokens.append(("operator", character))
            index += 1
        else:
            return None
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, object]]) -> None:
        self.tokens = tokens
        self.position = 0

    def _peek(self) -> tuple[str, object] | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def expression(self) -> str | int:
        left = self.term()
        while (token := self._peek()) is not None and token in (
            ("operator", "+"),
            ("operator", "-"),
        ):
            self.position += 1
            right = self.term()
            if isinstance(left, int) and isinstance(right, int):
                left = left + right if token[1] == "+" else left - right
            elif token[1] == "+":
                left = f"{left}{right}"
            else:
                raise _ComputeFailure
        return left

    def term(self) -> str | int:
        left = self.unary()
        while self._peek() == ("operator", "*"):
            self.position += 1
            right = self.unary()
            if not (isinstance(left, int) and isinstance(right, int)):
                raise _NotCalculated
            left = left * right
        return left

    def unary(self) -> str | int:
        token = self._peek()
        if token is None:
            raise _ComputeFailure
        self.position += 1
        kind, value = token
        if token == ("operator", "-"):
            operand = self.unary()
            if not isinstance(operand, int):
                raise _ComputeFailure
            return -operand
        if token == ("operator", "("):
            inner = self.expression()
            if self._peek() != ("operator", ")"):
                raise _ComputeFailure
            self.position += 1
            return inner
        if kind == "text":
            return str(value)
        if kind == "integer":
            return int(value)  # type: ignore[call-overload]
        raise _ComputeFailure
