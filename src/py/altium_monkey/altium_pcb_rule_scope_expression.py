"""Parse PCB rule scope expressions with Altium's expression grammar.

Altium compiles a scope as the script expression ``Result := <scope>``. This
module reads the same five precedence levels into a tree without evaluating
it (the Rule Scope Query Language notes, "How Altium compiles a scope").
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, NoReturn, TypeAlias

_TokenKind = Literal[
    "identifier",
    "keyword",
    "single_string",
    "char_code",
    "integer",
    "real",
    "symbol",
    "end",
]
_QuoteStyle = Literal["single", "char_code"]
_ScopeNumberKind = Literal["integer", "real"]
_ScopeUnaryOperator = Literal["not", "-", "+"]
_ScopeBinaryOperator = Literal[
    "&&",
    "||",
    "=",
    "<>",
    "<",
    "<=",
    ">",
    ">=",
    "+",
    "-",
    "or",
    "xor",
    "*",
    "/",
    "div",
    "mod",
    "and",
    "like",
    "shl",
    "shr",
]
_FunctionKind = Literal[
    "fkString",
    "fkString2",
    "fkStringString",
    "fkDouble",
    "fkDouble2",
    "fkDouble4",
    "fkInteger",
    "fkVariant2",
    "fkVariant3",
]

_MAX_SCOPE_SOURCE_CHARS = 8192
_MAX_SCOPE_TOKENS = 2048
_MAX_SCOPE_NODES = 512
_MAX_SCOPE_NESTING = 64

# Reserved words the expression levels consume or reject (the Rule Scope
# Query Language notes, "Grammar"); every other identifier is a name.
_RESERVED_WORDS = frozenset(
    {
        "and",
        "between",
        "div",
        "in",
        "is",
        "like",
        "mod",
        "nil",
        "not",
        "or",
        "shl",
        "shr",
        "xor",
    }
)
_LEVEL0_OPERATORS: dict[str, _ScopeBinaryOperator] = {"&&": "&&", "||": "||"}
_LEVEL1_OPERATORS: dict[str, _ScopeBinaryOperator] = {
    "=": "=",
    "<>": "<>",
    "<": "<",
    "<=": "<=",
    ">": ">",
    ">=": ">=",
}
_LEVEL2_OPERATORS: dict[str, _ScopeBinaryOperator] = {
    "+": "+",
    "-": "-",
    "or": "or",
    "xor": "xor",
}
_LEVEL3_OPERATORS: dict[str, _ScopeBinaryOperator] = {
    "*": "*",
    "/": "/",
    "div": "div",
    "mod": "mod",
    "and": "and",
    "like": "like",
    "shl": "shl",
    "shr": "shr",
}
_UNARY_OPERATORS: dict[str, _ScopeUnaryOperator] = {"not": "not", "-": "-", "+": "+"}
_SYMBOLS = frozenset("(),=<>+-*/[]&|;")
_TWO_CHARACTER_SYMBOLS = {
    "<=": "<=",
    ">=": ">=",
    "<>": "<>",
    "&&": "&&",
    "||": "||",
}
# A single & or | reads as && or || (the Rule Scope Query Language notes, "Scanner").
_ONE_CHARACTER_ALIASES = {"&": "&&", "|": "||"}

# Call-form keywords and the argument kinds Altium registers them with (the
# Rule Scope Query Language notes, "Grammar").
_FUNCTION_KINDS: dict[str, _FunctionKind] = {
    "isroundpadshapeonlayer": "fkString",
    "isovalpadshapeonlayer": "fkString",
    "issquarepadshapeonlayer": "fkString",
    "isrectangularpadshapeonlayer": "fkString",
    "isroundedrectangularpadshapeonlayer": "fkString",
    "isoctagonalpadshapeonlayer": "fkString",
    "iscustompadshapeonlayer": "fkString",
    "ischamferedrectangularpadonlayer": "fkString",
    "islinkedtopadvialibrary": "fkString",
    "islinkedtopadviatemplate": "fkString",
    "isobjectkind": "fkString",
    "strtonumber": "fkVariant2",
    "strtonumberdef": "fkVariant3",
    "compparametervalue": "fkStringString",
    "hascompparameter": "fkString",
    "hascompparametervalue": "fkString2",
    "hasparameter": "fkString",
    "hasparametervalue": "fkString2",
    "parametervalue": "fkStringString",
    "footprintparametervalue": "fkStringString",
    "hasfootprintparameter": "fkString",
    "hasfootprintparametervalue": "fkString2",
    "incomponentclass": "fkString",
    "inchannelclass": "fkString",
    "innetclass": "fkString",
    "inxnet": "fkString",
    "inxnetclass": "fkString",
    "infromtoclass": "fkString",
    "indifferentialpairclass": "fkString",
    "inlayerclass": "fkString",
    "componentinlayerclass": "fkString",
    "inpadclass": "fkString",
    "infromto": "fkString",
    "indifferentialpair": "fkString",
    "haspad": "fkString",
    "hasfootprint": "fkString",
    "hasfootprintpad": "fkString2",
    "innet": "fkString",
    "onlayer": "fkString",
    "existsonlayer": "fkString",
    "incomponent": "fkString",
    "inregion": "fkDouble4",
    "inregionabsolute": "fkDouble4",
    "inregionrelative": "fkDouble4",
    "ongrid": "fkDouble2",
    "withinroom": "fkString",
    "touchesroom": "fkString",
    "innamedpolygon": "fkString",
    "isnamedpolygon": "fkString",
    "asmils": "fkDouble",
    "asmm": "fkDouble",
    "inpolygonclass": "fkString",
    "instructureclass": "fkString",
    "hasmaskexpansiononlayer": "fkString",
    "inlayerstackregion": "fkString",
    "isxsignal": "fkString",
    "inxsignal": "fkString",
    "inxsignalclass": "fkString",
    "ispinpair": "fkString",
    "inpinpair": "fkString",
    "inpinpairclass": "fkString",
    "inunion": "fkInteger",
    "innamedunion": "fkString",
    "intestpoint_padviatype": "fkString",
    "indrilllayerpair": "fkString",
    "hasviatype": "fkString",
    "hasviafeature": "fkString",
}
_FUNCTION_ARITY: dict[_FunctionKind, int] = {
    "fkString": 1,
    "fkString2": 2,
    "fkStringString": 1,
    "fkDouble": 1,
    "fkDouble2": 2,
    "fkDouble4": 4,
    "fkInteger": 1,
    "fkVariant2": 2,
    "fkVariant3": 3,
}


@dataclass(eq=False)
class _ScopeExpressionSyntaxError(ValueError):
    detail: str
    position: int


@dataclass(frozen=True)
class _ScopeName:
    """A bare keyword or constant such as ``IsVia``, ``HoleSize`` or ``TopLayer``."""

    source_text: str
    start: int
    end: int
    name: str


@dataclass(frozen=True)
class _ScopeCall:
    """A call such as ``InNet('GND')``; ``name`` is lower-case ASCII."""

    source_text: str
    start: int
    end: int
    name: str
    arguments: tuple[_ScopeExpression, ...]


@dataclass(frozen=True)
class _ScopeString:
    source_text: str
    start: int
    end: int
    value: str
    quote_style: _QuoteStyle


@dataclass(frozen=True)
class _ScopeNumber:
    """A number; ``literal`` is its token as written (``0.5``, ``$FF``)."""

    source_text: str
    start: int
    end: int
    kind: _ScopeNumberKind
    literal: str
    value: int | float


@dataclass(frozen=True)
class _ScopeBoolean:
    source_text: str
    start: int
    end: int
    value: bool


@dataclass(frozen=True)
class _ScopeNil:
    source_text: str
    start: int
    end: int


@dataclass(frozen=True)
class _ScopeUnary:
    source_text: str
    start: int
    end: int
    operator: _ScopeUnaryOperator
    operand: _ScopeExpression


@dataclass(frozen=True)
class _ScopeBinary:
    source_text: str
    start: int
    end: int
    operator: _ScopeBinaryOperator
    left: _ScopeExpression
    right: _ScopeExpression


@dataclass(frozen=True)
class _ScopeBetween:
    """``value between low and high``, both ends inclusive."""

    source_text: str
    start: int
    end: int
    value: _ScopeExpression
    low: _ScopeExpression
    high: _ScopeExpression


_ScopeExpression: TypeAlias = (
    _ScopeName
    | _ScopeCall
    | _ScopeString
    | _ScopeNumber
    | _ScopeBoolean
    | _ScopeNil
    | _ScopeUnary
    | _ScopeBinary
    | _ScopeBetween
)


@dataclass(frozen=True)
class _Token:
    kind: _TokenKind
    text: str
    start: int
    end: int


class _ScopeParser:
    def __init__(self, source_text: str) -> None:
        self._source_text = source_text
        self._position = 0
        self._token_count = 0
        self._node_count = 0
        self._nesting = 0
        self._current = self._next_token()

    def parse(self) -> _ScopeExpression:
        if self._current.kind == "end":
            raise _ScopeExpressionSyntaxError("scope expression is empty", 0)
        expression = self._parse_level0()
        # The scope is compiled as a statement, so empty statements may follow.
        while self._is_symbol(";"):
            self._take()
        if self._current.kind != "end":
            self._fail("unexpected trailing scope token")
        return _respan(expression, self._source_text, 0, len(self._source_text))

    def _parse_level0(self) -> _ScopeExpression:
        expression = self._parse_level1()
        while (operator := self._symbol_operator(_LEVEL0_OPERATORS)) is not None:
            expression = self._binary(expression, operator, self._parse_level1())
        return expression

    def _parse_level1(self) -> _ScopeExpression:
        expression = self._parse_level2()
        operator = self._symbol_operator(_LEVEL1_OPERATORS)
        if operator is None:
            return expression
        return self._binary(expression, operator, self._parse_level2())

    def _parse_level2(self) -> _ScopeExpression:
        expression = self._parse_level3()
        while (operator := self._any_operator(_LEVEL2_OPERATORS)) is not None:
            expression = self._binary(expression, operator, self._parse_level3())
        return expression

    def _parse_level3(self) -> _ScopeExpression:
        expression = self._parse_factor()
        while True:
            if self._is_keyword("between"):
                expression = self._parse_between(expression)
                continue
            operator = self._any_operator(_LEVEL3_OPERATORS)
            if operator is None:
                return expression
            expression = self._binary(expression, operator, self._parse_factor())

    def _parse_between(self, value: _ScopeExpression) -> _ScopeExpression:
        self._take()
        low = self._parse_factor()
        if not self._is_keyword("and"):
            self._fail("'and' is required after the lower bound of 'between'")
        self._take()
        high = self._parse_factor()
        self._reserve_node(value.start)
        return _ScopeBetween(
            self._source_text[value.start : high.end],
            value.start,
            high.end,
            value,
            low,
            high,
        )

    def _parse_factor(self) -> _ScopeExpression:
        operator = self._unary_operator()
        if operator is not None:
            return self._parse_unary(operator)
        if self._is_symbol("("):
            return self._parse_group()
        literal = self._parse_literal()
        if literal is not None:
            return literal
        if self._is_keyword("nil"):
            token = self._take()
            self._reserve_node(token.start)
            return _ScopeNil(token.text, token.start, token.end)
        if self._current.kind == "identifier":
            return self._parse_identifier()
        if self._is_symbol("["):
            self._fail("set constructors are not read")
        self._fail("scope operand is required")

    def _parse_unary(self, operator: _ScopeUnaryOperator) -> _ScopeExpression:
        start = self._take().start
        self._enter_nesting(start)
        try:
            operand = self._parse_factor()
        finally:
            self._leave_nesting()
        self._reserve_node(start)
        return _ScopeUnary(
            self._source_text[start : operand.end],
            start,
            operand.end,
            operator,
            operand,
        )

    def _parse_group(self) -> _ScopeExpression:
        start = self._take().start
        self._enter_nesting(start)
        try:
            expression = self._parse_level0()
            closing = self._expect_symbol(")", "closing parenthesis is required")
        finally:
            self._leave_nesting()
        return _respan(
            expression, self._source_text[start : closing.end], start, closing.end
        )

    def _parse_literal(self) -> _ScopeExpression | None:
        kind = self._current.kind
        if kind in {"single_string", "char_code"}:
            token = self._take()
            self._reserve_node(token.start)
            return _ScopeString(
                self._source_text[token.start : token.end],
                token.start,
                token.end,
                token.text,
                _quote_style(token),
            )
        if kind in {"integer", "real"}:
            token = self._take()
            self._reserve_node(token.start)
            return _number_node(token)
        return None

    def _parse_identifier(self) -> _ScopeExpression:
        token = self._take()
        self._reserve_node(token.start)
        name = token.text.lower()
        if not self._is_symbol("("):
            if name in {"true", "false"}:
                return _ScopeBoolean(token.text, token.start, token.end, name == "true")
            return _ScopeName(token.text, token.start, token.end, name)
        return self._parse_call(token, name)

    def _parse_call(self, token: _Token, name: str) -> _ScopeCall:
        self._take()
        self._enter_nesting(token.start)
        try:
            arguments = self._parse_arguments()
            closing = self._expect_symbol(")", "closing call parenthesis is required")
        finally:
            self._leave_nesting()
        _check_arity(name, token, len(arguments))
        return _ScopeCall(
            self._source_text[token.start : closing.end],
            token.start,
            closing.end,
            name,
            arguments,
        )

    def _parse_arguments(self) -> tuple[_ScopeExpression, ...]:
        if self._is_symbol(")"):
            return ()
        arguments = [self._parse_level0()]
        while self._is_symbol(","):
            self._take()
            arguments.append(self._parse_level0())
        return tuple(arguments)

    def _binary(
        self,
        left: _ScopeExpression,
        operator: _ScopeBinaryOperator,
        right: _ScopeExpression,
    ) -> _ScopeBinary:
        self._reserve_node(left.start)
        return _ScopeBinary(
            self._source_text[left.start : right.end],
            left.start,
            right.end,
            operator,
            left,
            right,
        )

    def _symbol_operator(
        self, operators: dict[str, _ScopeBinaryOperator]
    ) -> _ScopeBinaryOperator | None:
        if self._current.kind != "symbol":
            return None
        operator = operators.get(self._current.text)
        if operator is not None:
            self._take()
        return operator

    def _any_operator(
        self, operators: dict[str, _ScopeBinaryOperator]
    ) -> _ScopeBinaryOperator | None:
        if self._current.kind not in {"symbol", "keyword"}:
            return None
        operator = operators.get(self._current.text)
        if operator is not None:
            self._take()
        return operator

    def _unary_operator(self) -> _ScopeUnaryOperator | None:
        if self._current.kind not in {"symbol", "keyword"}:
            return None
        return _UNARY_OPERATORS.get(self._current.text)

    def _is_keyword(self, value: str) -> bool:
        return self._current.kind == "keyword" and self._current.text == value

    def _is_symbol(self, value: str) -> bool:
        return self._current.kind == "symbol" and self._current.text == value

    def _expect_symbol(self, value: str, detail: str) -> _Token:
        if not self._is_symbol(value):
            self._fail(detail)
        return self._take()

    def _take(self) -> _Token:
        current = self._current
        self._current = self._next_token()
        return current

    def _next_token(self) -> _Token:
        self._skip_whitespace()
        start = self._position
        if start == len(self._source_text):
            return self._token("end", "", start, start)
        current = self._source_text[start]
        if _is_ascii_letter(current) or current == "_":
            return self._identifier_token()
        if _is_ascii_digit(current):
            return self._number_token()
        if current in {"'", "#"}:
            return self._text_token()
        if current == "$":
            return self._hex_token()
        if current in _SYMBOLS:
            return self._symbol_token()
        raise _ScopeExpressionSyntaxError(
            f"unsupported scope character {current!r}", start
        )

    def _skip_whitespace(self) -> None:
        while self._position < len(self._source_text):
            current = self._source_text[self._position]
            if current.isspace():
                self._position += 1
                continue
            if current == "{":
                self._skip_brace_comment()
                continue
            if current == "(" and self._peek(1) == "*":
                self._skip_paren_comment()
                continue
            if current == "/" and self._peek(1) == "/":
                self._skip_line_comment()
                continue
            break

    def _skip_brace_comment(self) -> None:
        start = self._position
        self._position += 1
        while self._position < len(self._source_text):
            if self._source_text[self._position] == "}":
                self._position += 1
                return
            self._position += 1
        raise _ScopeExpressionSyntaxError("scope comment is not closed", start)

    def _skip_paren_comment(self) -> None:
        start = self._position
        self._position += 2
        while self._position + 1 < len(self._source_text):
            if (
                self._source_text[self._position] == "*"
                and self._source_text[self._position + 1] == ")"
            ):
                self._position += 2
                return
            self._position += 1
        raise _ScopeExpressionSyntaxError("scope comment is not closed", start)

    def _skip_line_comment(self) -> None:
        self._position += 2
        while self._position < len(self._source_text):
            if self._source_text[self._position] in {"\r", "\n"}:
                return
            self._position += 1

    def _identifier_token(self) -> _Token:
        start = self._position
        self._advance_while(_is_identifier_character)
        text = self._source_text[start : self._position]
        lowered = text.lower()
        if lowered in _RESERVED_WORDS:
            if lowered in {"in", "is"}:
                raise _ScopeExpressionSyntaxError(
                    f"reserved word {text!r} is not an expression operator", start
                )
            return self._token("keyword", lowered, start, self._position)
        return self._token("identifier", text, start, self._position)

    def _number_token(self) -> _Token:
        start = self._position
        self._advance_while(_is_ascii_digit)
        kind: _TokenKind = "integer"
        if self._peek(0) == "." and _is_ascii_digit(self._peek(1)):
            self._position += 1
            self._advance_while(_is_ascii_digit)
            kind = "real"
        if self._peek(0) in {"e", "E"} and self._exponent_follows():
            self._position += 2 if self._peek(1) in {"+", "-"} else 1
            self._advance_while(_is_ascii_digit)
            kind = "real"
        return self._token(
            kind, self._source_text[start : self._position], start, self._position
        )

    def _exponent_follows(self) -> bool:
        offset = 2 if self._peek(1) in {"+", "-"} else 1
        return _is_ascii_digit(self._peek(offset))

    def _hex_token(self) -> _Token:
        start = self._position
        self._position += 1
        digits_start = self._position
        self._advance_while(_is_hex_digit)
        if self._position == digits_start:
            raise _ScopeExpressionSyntaxError("hexadecimal digits are required", start)
        text = self._source_text[start : self._position]
        return self._token("integer", text, start, self._position)

    def _text_token(self) -> _Token:
        # 'a'#13'b' is one literal: quoted parts and character codes join.
        start = self._position
        parts: list[str] = []
        quoted = False
        while self._peek(0) in {"'", "#"}:
            if self._peek(0) == "'":
                parts.append(self._quoted_part())
                quoted = True
            else:
                parts.append(self._char_code_part())
        kind: _TokenKind = "single_string" if quoted else "char_code"
        return self._token(kind, "".join(parts), start, self._position)

    def _char_code_part(self) -> str:
        start = self._position
        self._position += 1
        digits_start = self._position
        self._advance_while(_is_ascii_digit)
        digits = self._source_text[digits_start : self._position]
        if not digits:
            raise _ScopeExpressionSyntaxError("character code is required", start)
        code = int(digits)
        if code > 0x10FFFF:
            raise _ScopeExpressionSyntaxError("character code is out of range", start)
        return chr(code)

    def _symbol_token(self) -> _Token:
        start = self._position
        pair = self._source_text[start : start + 2]
        text = _TWO_CHARACTER_SYMBOLS.get(pair)
        if text is not None:
            self._position += 2
            return self._token("symbol", text, start, self._position)
        current = self._source_text[start]
        self._position += 1
        text = _ONE_CHARACTER_ALIASES.get(current, current)
        return self._token("symbol", text, start, self._position)

    def _quoted_part(self) -> str:
        start = self._position
        self._position += 1
        value: list[str] = []
        while self._position < len(self._source_text):
            current = self._source_text[self._position]
            # A line break or other control character but tab ends the text.
            if current < " " and current != "\t":
                break
            self._position += 1
            if current != "'":
                value.append(current)
                continue
            if self._peek(0) != "'":
                return "".join(value)
            # A doubled quote stands for one quote character.
            value.append("'")
            self._position += 1
        raise _ScopeExpressionSyntaxError("quoted scope value is not closed", start)

    def _advance_while(self, predicate: Callable[[str], bool]) -> None:
        while self._position < len(self._source_text) and predicate(
            self._source_text[self._position]
        ):
            self._position += 1

    def _peek(self, offset: int) -> str:
        index = self._position + offset
        return self._source_text[index] if index < len(self._source_text) else ""

    def _fail(self, detail: str) -> NoReturn:
        raise _ScopeExpressionSyntaxError(detail, self._current.start)

    def _token(self, kind: _TokenKind, text: str, start: int, end: int) -> _Token:
        self._token_count += 1
        if self._token_count > _MAX_SCOPE_TOKENS:
            raise _ScopeExpressionSyntaxError(
                f"scope expression exceeds token safety budget {_MAX_SCOPE_TOKENS}",
                start,
            )
        return _Token(kind, text, start, end)

    def _reserve_node(self, position: int) -> None:
        self._node_count += 1
        if self._node_count > _MAX_SCOPE_NODES:
            raise _ScopeExpressionSyntaxError(
                f"scope expression exceeds node safety budget {_MAX_SCOPE_NODES}",
                position,
            )

    def _enter_nesting(self, position: int) -> None:
        self._nesting += 1
        if self._nesting > _MAX_SCOPE_NESTING:
            raise _ScopeExpressionSyntaxError(
                f"scope expression exceeds unary/group nesting safety budget "
                f"{_MAX_SCOPE_NESTING}",
                position,
            )

    def _leave_nesting(self) -> None:
        self._nesting -= 1


def _parse_scope_expression(source_text: str) -> _ScopeExpression:
    if type(source_text) is not str:
        raise _ScopeExpressionSyntaxError("scope expression must be text", 0)
    if len(source_text) > _MAX_SCOPE_SOURCE_CHARS:
        raise _ScopeExpressionSyntaxError(
            f"scope expression exceeds source-length safety budget "
            f"{_MAX_SCOPE_SOURCE_CHARS}",
            _MAX_SCOPE_SOURCE_CHARS,
        )
    return _ScopeParser(source_text).parse()


def _function_kind(name: str) -> _FunctionKind | None:
    """The argument kind a lower-case call-form keyword is registered with."""

    return _FUNCTION_KINDS.get(name)


def _check_arity(name: str, token: _Token, count: int) -> None:
    kind = _FUNCTION_KINDS.get(name)
    if kind is None:
        return
    if name == "incomponent" and count >= 1:
        return
    expected = _FUNCTION_ARITY[kind]
    if count != expected:
        raise _ScopeExpressionSyntaxError(
            f"{token.text} takes {expected} argument(s) ({kind}), not {count}",
            token.start,
        )


def _number_node(token: _Token) -> _ScopeNumber:
    if token.kind == "real":
        return _ScopeNumber(
            token.text, token.start, token.end, "real", token.text, float(token.text)
        )
    if token.text.startswith("$"):
        value = int(token.text[1:], 16)
    else:
        value = int(token.text)
    return _ScopeNumber(
        token.text, token.start, token.end, "integer", token.text, value
    )


def _is_ascii_letter(value: str) -> bool:
    return "a" <= value <= "z" or "A" <= value <= "Z"


def _is_ascii_digit(value: str) -> bool:
    return "0" <= value <= "9" and len(value) == 1


def _is_hex_digit(value: str) -> bool:
    return _is_ascii_digit(value) or "a" <= value.lower() <= "f"


def _is_identifier_character(value: str) -> bool:
    return _is_ascii_letter(value) or _is_ascii_digit(value) or value == "_"


def _quote_style(token: _Token) -> _QuoteStyle:
    return "single" if token.kind == "single_string" else "char_code"


def _ascii_fold(text: str) -> str:
    """Fold only A-Z, as Altium's name compare does (the Rule Scope Query
    Language notes, "Evaluation")."""

    return text.translate(_ASCII_UPPER_TO_LOWER)


_ASCII_UPPER_TO_LOWER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


def _wildcard_match(text: str, pattern: str) -> bool:
    """Anchored ``*`` / ``?`` match folding only A-Z, as Altium's wildcard match
    does (the Rule Scope Query Language notes, "Evaluation")."""

    text = _ascii_fold(text)
    pattern = _ascii_fold(pattern)
    text_index = pattern_index = 0
    star_pattern = star_text = -1
    while text_index < len(text):
        if pattern_index < len(pattern) and pattern[pattern_index] in {
            "?",
            text[text_index],
        }:
            text_index += 1
            pattern_index += 1
        elif pattern_index < len(pattern) and pattern[pattern_index] == "*":
            star_pattern = pattern_index
            star_text = text_index
            pattern_index += 1
        elif star_pattern >= 0:
            pattern_index = star_pattern + 1
            star_text += 1
            text_index = star_text
        else:
            return False
    while pattern_index < len(pattern) and pattern[pattern_index] == "*":
        pattern_index += 1
    return pattern_index == len(pattern)


def _respan(
    expression: _ScopeExpression,
    source_text: str,
    start: int,
    end: int,
) -> _ScopeExpression:
    if isinstance(expression, _ScopeName):
        return _ScopeName(source_text, start, end, expression.name)
    if isinstance(expression, _ScopeCall):
        return _ScopeCall(
            source_text,
            start,
            end,
            expression.name,
            expression.arguments,
        )
    if isinstance(expression, _ScopeString):
        return _ScopeString(
            source_text, start, end, expression.value, expression.quote_style
        )
    if isinstance(expression, _ScopeNumber):
        return _ScopeNumber(
            source_text,
            start,
            end,
            expression.kind,
            expression.literal,
            expression.value,
        )
    if isinstance(expression, _ScopeBoolean):
        return _ScopeBoolean(source_text, start, end, expression.value)
    if isinstance(expression, _ScopeNil):
        return _ScopeNil(source_text, start, end)
    return _respan_operator(expression, source_text, start, end)


def _respan_operator(
    expression: _ScopeUnary | _ScopeBinary | _ScopeBetween,
    source_text: str,
    start: int,
    end: int,
) -> _ScopeExpression:
    if isinstance(expression, _ScopeUnary):
        return _ScopeUnary(
            source_text, start, end, expression.operator, expression.operand
        )
    if isinstance(expression, _ScopeBinary):
        return _ScopeBinary(
            source_text,
            start,
            end,
            expression.operator,
            expression.left,
            expression.right,
        )
    return _ScopeBetween(
        source_text, start, end, expression.value, expression.low, expression.high
    )


__all__: tuple[str, ...] = ()
