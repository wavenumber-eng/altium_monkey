"""MbsDoc JSON text reading with Altium's Newtonsoft.Json 13.0.3 rules.

Altium reads each MbsDoc member with ``StreamReader`` (UTF-8 unless a byte
order mark says otherwise, invalid code units replaced with U+FFFD) and parses
it with Newtonsoft's ``JsonTextReader``, which accepts more than RFC 8259:
comments, single-quoted strings, unquoted property names, trailing commas,
empty array slots, hex and octal integers, ``NaN``, ``Infinity``,
``undefined``, and ``new Name(...)`` constructors. This module parses that
syntax and converts values the way Newtonsoft's readers convert them for a
typed property.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

# Newtonsoft's default MaxDepth, which Altium never changes: opening a
# container at level 65 (the root is level 1) fails the load.
JSON_MAX_DEPTH = 64
# JsonTextReader.ParseReadNumber: an integer literal longer than this is
# "too large to parse" even where BigInteger could hold it.
_MAX_BIG_INTEGER_CHARS = 380

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_UINT64_MASK = 2**64 - 1

# char.IsWhiteSpace (the Unicode White_Space property); JsonTextReader also
# skips NUL between tokens.
_WHITESPACE = "\t\n\x0b\x0c\r \x85\xa0\N{OGHAM SPACE MARK}\N{EN QUAD}-\N{HAIR SPACE}\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}\N{NARROW NO-BREAK SPACE}\N{MEDIUM MATHEMATICAL SPACE}\N{IDEOGRAPHIC SPACE}"
_SKIP = re.compile(f"[{_WHITESPACE}\x00]*")
_IS_WHITESPACE = re.compile(f"[{_WHITESPACE}]")
# NumberStyles.Integer white space, for int.TryParse.
_INT_WHITE = "\t\n\x0b\x0c\r "
_INT32_TEXT = re.compile(f"[{_INT_WHITE}]*([+-]?[0-9]+)[{_INT_WHITE}]*\x00*")
# double.TryParse with NumberStyles.Float over the characters a number
# literal can hold.
_FLOAT_TEXT = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_NUMBER_CHARS = frozenset("+-.0123456789ABCDEFXabcdefx")
_PLAIN_STRING = {
    '"': re.compile(r'[^"\\]*'),
    "'": re.compile(r"[^'\\]*"),
}
_ESCAPES = {
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "f": "\f",
    "r": "\r",
    "\\": "\\",
    '"': '"',
    "'": "'",
    "/": "/",
}
_HEX4 = re.compile(r"[0-9A-Fa-f]{4}")
_LINE_COMMENT = re.compile(r"[^\r\n]*")
_ASCII_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_REPLACEMENT = "\N{REPLACEMENT CHARACTER}"


class JsonUndefined:
    """Newtonsoft's ``undefined`` value (also an empty array slot)."""

    _instance: JsonUndefined | None = None

    def __new__(cls) -> JsonUndefined:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "undefined"


UNDEFINED = JsonUndefined()


@dataclass(frozen=True)
class JsonConstructor:
    """A ``new Name(arg, ...)`` value."""

    name: str
    arguments: tuple[JsonValue, ...]


type JsonValue = (
    None
    | bool
    | int
    | float
    | str
    | list[JsonValue]
    | dict[str, JsonValue]
    | JsonUndefined
    | JsonConstructor
)
type JsonObject = dict[str, JsonValue]


class JsonRootObject(dict[str, JsonValue]):
    """The root object of a member.

    Newtonsoft streams the root: every property is applied in document order,
    repeats included. The mapping keeps the last value per exact name (as a
    ``JObject`` does inside arrays); ``pairs`` keeps every property.
    """

    pairs: tuple[tuple[str, JsonValue], ...] = ()


class JsonSyntaxError(ValueError):
    """Text that Newtonsoft's ``JsonTextReader`` refuses.

    Attributes:
        detail: ``max_depth 64`` when nesting exceeds ``JSON_MAX_DEPTH``,
            else None.
    """

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.detail = detail


class JsonConversionError(ValueError):
    """A value Newtonsoft cannot convert to the property's type."""


# --- text ---------------------------------------------------------------------

_BOMS: tuple[tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)


def decode_stream_reader_utf16(data: bytes, encoding: str) -> str:
    """Decode BOM-stripped UTF-16 with .NET replacement-fallback boundaries."""
    whole_length = len(data) - len(data) % 2
    text = data[:whole_length].decode(encoding, "replace")
    if whole_length != len(data):
        text += "\ufffd"
    return text


def decode_member_text(data: bytes) -> str:
    """Decode member bytes like ``new StreamReader(stream).ReadToEnd()``.

    UTF-8 without a byte order mark; a UTF-8, UTF-16, or UTF-32 mark selects
    that encoding (the UTF-32 LE mark is tested before the UTF-16 LE mark it
    starts with). Invalid code units become U+FFFD.
    """
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            body = data[len(bom) :]
            if encoding in ("utf-16-le", "utf-16-be"):
                return decode_stream_reader_utf16(body, encoding)
            # codec: MbsDoc member text in the encoding its BOM declares
            return body.decode(encoding, "replace")
    # codec: MbsDoc member text without a BOM is UTF-8 (StreamReader default)
    return data.decode("utf-8", "replace")


# --- numbers ------------------------------------------------------------------


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >= 1 << (bits - 1) else value


def _convert_base(text: str, bits: int) -> int:
    """``Convert.ToInt64`` / ``ToInt32`` of a ``0x`` hex or leading-zero octal
    literal: all digits must fit the base, and the value is the two's
    complement of up to ``bits`` bits."""
    hexadecimal = text[:2] in ("0x", "0X")
    body = text[2:] if hexadecimal else text
    digits = "0123456789abcdefABCDEF" if hexadecimal else "01234567"
    if not body or any(char not in digits for char in body):
        raise JsonConversionError(f"Input string '{text}' is not a valid number.")
    value = int(body, 16 if hexadecimal else 8)
    if value >= 1 << bits:
        raise JsonConversionError(f"Input string '{text}' is too large.")
    return _signed(value, bits)


def _is_based_literal(text: str) -> bool:
    return len(text) > 1 and text[0] == "0" and text[1] not in ".eE"


def _int64_literal(text: str) -> int | None:
    """``ConvertUtils.Int64TryParse``: the value, or None when not digits.

    Raises:
        OverflowError: The digits do not fit Int64.
    """
    body = text[1:] if text.startswith("-") else text
    if not body or not body.isascii() or not body.isdigit():
        return None
    if len(body) > 19:
        raise OverflowError(text)
    value = -int(body) if text.startswith("-") else int(body)
    if not _INT64_MIN <= value <= _INT64_MAX:
        raise OverflowError(text)
    return value


def parse_float_text(text: str) -> float | None:
    """``double.TryParse(text, NumberStyles.Float, InvariantCulture)``."""
    if _FLOAT_TEXT.fullmatch(text) is None:
        return None
    return float(text)


def read_number_literal(text: str) -> int | float:
    """A number literal as ``JsonTextReader.ParseReadNumber`` reads it.

    Raises:
        JsonSyntaxError: Newtonsoft refuses the literal.
    """
    if len(text) == 1 and text.isdigit():
        return int(text)
    if _is_based_literal(text):
        try:
            return _convert_base(text, 64)
        except JsonConversionError as error:
            raise JsonSyntaxError(str(error)) from None
    try:
        value = _int64_literal(text)
    except OverflowError:
        if len(text) > _MAX_BIG_INTEGER_CHARS:
            raise JsonSyntaxError(
                f"JSON integer {text} is too large to parse."
            ) from None
        return int(text)
    if value is not None:
        return value
    parsed = parse_float_text(text)
    if parsed is None:
        raise JsonSyntaxError(f"Input string '{text}' is not a valid number.")
    return parsed


def _string_literal_of_number(text: str) -> str:
    """``JsonTextReader.ReadAsString`` of a number: its literal text."""
    if _is_based_literal(text):
        try:
            _convert_base(text, 64)
        except JsonConversionError as error:
            raise JsonSyntaxError(str(error)) from None
    elif parse_float_text(text) is None:
        raise JsonSyntaxError(f"Input string '{text}' is not a valid number.")
    return text


def format_double(value: float) -> str:
    """``double.ToString(null, InvariantCulture)``: the shortest round-trip
    digits, in scientific notation when more than 17 digits precede the
    decimal point or more than 3 zeros follow it."""
    special = _special_double(value)
    if special is not None:
        return special
    sign = "-" if value < 0 else ""
    digits, exponent = _shortest_digits(abs(value))
    scale = len(digits) + exponent
    if scale > 17 or scale < -3:
        mantissa = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
        power = scale - 1
        return f"{sign}{mantissa}E{'+' if power >= 0 else '-'}{abs(power):02d}"
    return sign + _place_digits(digits, scale)


def _special_double(value: float) -> str | None:
    """The text of NaN, the infinities, and the zeros; None for the rest."""
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0:
        return "-0" if math.copysign(1.0, value) < 0 else "0"
    return None


def _place_digits(digits: str, scale: int) -> str:
    """Positional notation of ``digits`` with ``scale`` digits before the point."""
    if scale <= 0:
        return f"0.{'0' * -scale}{digits}"
    if scale >= len(digits):
        return digits + "0" * (scale - len(digits))
    return f"{digits[:scale]}.{digits[scale:]}"


def _shortest_digits(value: float) -> tuple[str, int]:
    """Shortest round-trip digits and the power of ten of the last digit."""
    decimal = Decimal(repr(value)).normalize()
    _, digit_tuple, exponent = decimal.as_tuple()
    assert isinstance(exponent, int)
    return "".join(str(digit) for digit in digit_tuple), exponent


# --- parsing ------------------------------------------------------------------


class _Close(Enum):
    ARRAY = "]"
    CONSTRUCTOR = ")"


class _End:
    """No value before the end of the text."""


_END = _End()
# ParseValue's literals by first character; "null" and "-Infinity" need a
# second character.
_LITERALS: dict[str, tuple[str, JsonValue]] = {
    "t": ("true", True),
    "f": ("false", False),
    "N": ("NaN", math.nan),
    "I": ("Infinity", math.inf),
    "u": ("undefined", UNDEFINED),
}
_ARRAY = "array"
_CONSTRUCTOR = "constructor"
_PROPERTY = "property"
_ROOT = "root"
_CLOSERS = {"}": "Object", "]": "Array", ")": "Constructor"}


def _is_letter_or_digit(char: str) -> bool:
    """``char.IsLetterOrDigit`` of one UTF-16 code unit; a character outside
    the BMP is a surrogate pair to .NET and never a letter."""
    if ord(char) > 0xFFFF:
        return False
    return char.isalpha() or (char.isdigit() and char.isdecimal())


def _is_identifier_char(char: str) -> bool:
    return char in "_$" or _is_letter_or_digit(char)


class _Parser:
    """``JsonTextReader`` over a whole text, building values like
    ``JToken.Load`` (an object keeps the last value of a repeated name)."""

    def __init__(self, text: str, root_text_fields: frozenset[str]) -> None:
        self.text = text
        self.at = 0
        self.depth = 0
        self.root_text_fields = root_text_fields

    def error(self, message: str) -> JsonSyntaxError:
        return JsonSyntaxError(f"{message} Position {self.at}.")

    def peek(self, offset: int = 0) -> str | None:
        at = self.at + offset
        return self.text[at] if at < len(self.text) else None

    # White space and comments --------------------------------------------

    def skip_space(self) -> None:
        match = _SKIP.match(self.text, self.at)
        assert match is not None
        self.at = match.end()

    def skip(self) -> None:
        """White space, NUL, and comments between tokens."""
        while True:
            self.skip_space()
            if self.peek() != "/":
                return
            self.comment()

    def comment(self) -> None:
        kind = self.peek(1)
        if kind is None:
            raise self.error("Unexpected end while parsing comment.")
        if kind not in "*/":
            raise self.error(f"Error parsing comment. Expected: *, got {kind}.")
        if kind == "*":
            end = self.text.find("*/", self.at + 2)
            if end < 0:
                raise self.error("Unexpected end while parsing comment.")
            self.at = end + 2
            return
        match = _LINE_COMMENT.match(self.text, self.at + 2)
        assert match is not None
        self.at = match.end()

    # Values --------------------------------------------------------------

    def value(self, context: str) -> JsonValue | _Close | _End:
        """The next value, a closing bracket, or the end of the text."""
        self.skip()
        char = self.peek()
        if char is None:
            return _END
        if char in "\"'":
            return self.string(char)
        if char == "{":
            return self.object(context == _ROOT)
        if char == "[":
            return self.array()
        if char in "]":
            self.at += 1
            return _Close.ARRAY
        if char == ")":
            self.at += 1
            return _Close.CONSTRUCTOR
        if char == ",":
            return UNDEFINED
        return self.scalar(char, context)

    def scalar(self, char: str, context: str) -> JsonValue:
        if char == "n":
            return self.null_or_constructor(context)
        if char == "-" and self.peek(1) == "I":
            return self.literal("-Infinity", -math.inf, context)
        if char in _LITERALS:
            word, value = _LITERALS[char]
            return self.literal(word, value, context)
        if char.isascii() and (char.isdigit() or char in "-."):
            return read_number_literal(self.number_text())
        raise self.error(
            f"Unexpected character encountered while parsing value: {char}."
        )

    def null_or_constructor(self, context: str) -> JsonValue:
        """``ParseValue`` on ``n``: ``null`` or ``new``."""
        follower = self.peek(1)
        if follower == "u":
            return self.literal("null", None, context)
        if follower == "e":
            return self.constructor(context)
        if follower is None:
            raise self.error("Unexpected end.")
        raise self.error("Unexpected character encountered while parsing value: n.")

    def literal(self, word: str, value: JsonValue, context: str) -> JsonValue:
        """``MatchValueWithTrailingSeparator``: the word, then a separator."""
        if len(self.text) - self.at < len(word):
            raise self.error("Unexpected end.")
        if not self.text.startswith(word, self.at):
            raise self.error(f"Error parsing {word} value.")
        self.at += len(word)
        if not self.separator_follows(context):
            raise self.error(f"Error parsing {word} value.")
        return value

    def separator_follows(self, context: str) -> bool:
        char = self.peek()
        if char is None or char in ",]}\x00" or _IS_WHITESPACE.match(char):
            return True
        if char == "/":
            return self.peek(1) in ("*", "/")
        return char == ")" and context == _CONSTRUCTOR

    def number_text(self) -> str:
        start = self.at
        text = self.text
        while self.at < len(text) and text[self.at] in _NUMBER_CHARS:
            self.at += 1
        char = self.peek()
        if (
            char is not None
            and char not in ",}])/\x00"
            and not _IS_WHITESPACE.match(char)
        ):
            raise self.error(
                f"Unexpected character encountered while parsing number: {char}."
            )
        return text[start : self.at]

    def string(self, quote: str) -> str:
        self.at += 1
        parts: list[str] = []
        plain = _PLAIN_STRING[quote]
        text = self.text
        while True:
            match = plain.match(text, self.at)
            assert match is not None
            parts.append(match.group())
            self.at = match.end()
            char = self.peek()
            if char is None:
                raise self.error(f"Unterminated string. Expected delimiter: {quote}.")
            self.at += 1
            if char == quote:
                return "".join(parts)
            parts.append(self.escape(quote))

    def escape(self, quote: str) -> str:
        char = self.peek()
        if char is None:
            raise self.error(f"Unterminated string. Expected delimiter: {quote}.")
        self.at += 1
        if char in _ESCAPES:
            return _ESCAPES[char]
        if char != "u":
            raise self.error(f"Bad JSON escape sequence: \\{char}.")
        return self.unicode_escape()

    def hex4(self) -> int:
        if len(self.text) - self.at < 4:
            raise self.error("Unexpected end while parsing Unicode escape sequence.")
        digits = self.text[self.at : self.at + 4]
        if _HEX4.fullmatch(digits) is None:
            raise self.error(f"Invalid Unicode escape sequence: \\u{digits}.")
        self.at += 4
        return int(digits, 16)

    def unicode_escape(self) -> str:
        """``\\uXXXX``; a lone surrogate reads as U+FFFD, a pair as one
        character (``JsonTextReader.ReadStringIntoBuffer``)."""
        unit = self.hex4()
        if 0xDC00 <= unit <= 0xDFFF:
            return _REPLACEMENT
        if not 0xD800 <= unit <= 0xDBFF:
            return chr(unit)
        out: list[str] = []
        while True:
            if not (self.peek(2) is not None and self.text.startswith("\\u", self.at)):
                out.append(_REPLACEMENT)
                return "".join(out)
            self.at += 2
            second = self.hex4()
            if 0xDC00 <= second <= 0xDFFF:
                out.append(chr(0x10000 + ((unit - 0xD800) << 10) + (second - 0xDC00)))
                return "".join(out)
            out.append(_REPLACEMENT)
            if not 0xD800 <= second <= 0xDBFF:
                out.append(chr(second))
                return "".join(out)
            unit = second

    # Containers -----------------------------------------------------------

    def push(self) -> None:
        if self.depth + 1 > JSON_MAX_DEPTH:
            raise JsonSyntaxError(
                f"The reader's MaxDepth of {JSON_MAX_DEPTH} has been exceeded.",
                f"max_depth {JSON_MAX_DEPTH}",
            )
        self.depth += 1

    def after_value(self, closer: str) -> bool:
        """Past a value: True at this container's closer, False after a
        comma. Comments are allowed; another closer is a mismatch."""
        self.skip()
        char = self.peek()
        if char is None:
            raise self.error("Unexpected end when reading JSON.")
        self.at += 1
        if char == closer:
            return True
        if char == ",":
            return False
        if char in _CLOSERS:
            raise self.error(
                f"JsonToken End{_CLOSERS[char]} is not valid for closing "
                f"JsonType {_CLOSERS[closer]}."
            )
        raise self.error(
            f"After parsing a value an unexpected character was encountered: {char}."
        )

    def object(self, root: bool) -> JsonObject:
        self.at += 1
        self.push()
        result: JsonObject = JsonRootObject() if root else {}
        pairs: list[tuple[str, JsonValue]] = []
        while True:
            self.skip()
            char = self.peek()
            if char is None:
                raise self.error("Unexpected end when reading JSON.")
            if char == "}":
                self.at += 1
                break
            name = self.property_name(char)
            value = self.property_value(name, root)
            result[name] = value
            pairs.append((name, value))
            if self.after_value("}"):
                break
        self.depth -= 1
        if isinstance(result, JsonRootObject):
            result.pairs = tuple(pairs)
        return result

    def property_name(self, char: str) -> str:
        if char in "\"'":
            name = self.string(char)
        elif _is_identifier_char(char):
            name = self.unquoted_name()
        else:
            raise self.error(f"Invalid property identifier character: {char}.")
        self.skip_space()
        if self.peek() != ":":
            raise self.error(
                "Invalid character after parsing property name. Expected ':'."
            )
        self.at += 1
        return name

    def unquoted_name(self) -> str:
        start = self.at
        while True:
            char = self.peek()
            if char is None:
                raise self.error("Unexpected end while parsing unquoted property name.")
            if _is_identifier_char(char):
                self.at += 1
                continue
            if char in ":\x00" or _IS_WHITESPACE.match(char):
                return self.text[start : self.at]
            raise self.error(
                f"Invalid JavaScript property identifier character: {char}."
            )

    def property_value(self, name: str, root: bool) -> JsonValue:
        if root and name.translate(_ASCII_UPPER) in self.root_text_fields:
            return self.root_text_value()
        value = self.value(_PROPERTY)
        return self.checked(value, "Object")

    def root_text_value(self) -> JsonValue:
        """A root string property: ``JsonTextReader.ReadAsString`` reads a
        number as its literal text and a boolean as ``true`` or ``false``."""
        self.skip()
        char = self.peek()
        if char is not None and char.isascii() and (char.isdigit() or char in "."):
            return _string_literal_of_number(self.number_text())
        if char == "-" and self.peek(1) != "I":
            return _string_literal_of_number(self.number_text())
        spelled = {"t": "true", "f": "false", "N": "NaN", "I": "Infinity"}
        if char in spelled:
            return self.literal(spelled[char], spelled[char], _PROPERTY)
        if char == "-":
            return self.literal("-Infinity", "-Infinity", _PROPERTY)
        return self.checked(self.value(_PROPERTY), "Object")

    def checked(self, value: JsonValue | _Close | _End, container: str) -> JsonValue:
        if isinstance(value, _End):
            raise self.error("Unexpected end when reading JSON.")
        if isinstance(value, _Close):
            closer = "Array" if value is _Close.ARRAY else "Constructor"
            raise self.error(
                f"JsonToken End{closer} is not valid for closing JsonType {container}."
            )
        return value

    def array(self) -> list[JsonValue]:
        self.at += 1
        self.push()
        items: list[JsonValue] = []
        while True:
            value = self.value(_ARRAY)
            if value is _Close.ARRAY:
                break
            items.append(self.checked(value, "Array"))
            if self.after_value("]"):
                break
        self.depth -= 1
        return items

    def constructor(self, context: str) -> JsonConstructor:
        if not self.text.startswith("new", self.at):
            raise self.error("Unexpected content while parsing JSON.")
        self.at += 3
        if not self.separator_follows(context):
            raise self.error("Unexpected content while parsing JSON.")
        name = self.constructor_name()
        self.skip_space()
        if self.peek() != "(":
            raise self.error("Unexpected character while parsing constructor.")
        self.at += 1
        self.push()
        arguments: list[JsonValue] = []
        while True:
            value = self.value(_CONSTRUCTOR)
            if value is _Close.CONSTRUCTOR:
                break
            arguments.append(self.checked(value, "Constructor"))
            if self.after_value(")"):
                break
        self.depth -= 1
        return JsonConstructor(name, tuple(arguments))

    def constructor_name(self) -> str:
        self.skip_space()
        start = self.at
        while True:
            char = self.peek()
            if char is None:
                raise self.error("Unexpected end while parsing constructor.")
            if _is_letter_or_digit(char):
                self.at += 1
                continue
            name = self.text[start : self.at]
            if char == "\x00" or _IS_WHITESPACE.match(char):
                self.at += 1
            elif char != "(":
                raise self.error(
                    f"Unexpected character while parsing constructor: {char}."
                )
            return name

    # Document -------------------------------------------------------------

    def document(self) -> JsonValue:
        value = self.value(_ROOT)
        if isinstance(value, _End):
            return None
        root = self.checked(value, "None")
        self.skip()
        if self.peek() is not None:
            raise self.error(
                "Additional text encountered after finished reading JSON content: "
                f"{self.peek()}."
            )
        return root


def parse_json(text: str, root_text_fields: tuple[str, ...] = ()) -> JsonValue:
    """Parse text as ``JsonConvert.DeserializeObject`` reads it.

    ``root_text_fields`` names the root string properties (compared ignoring
    ASCII case); their numbers and booleans are read as text, as
    ``JsonTextReader.ReadAsString`` reads them. Empty text (or only white
    space and comments) is None.

    Raises:
        JsonSyntaxError: Newtonsoft refuses the text.
    """
    fields = frozenset(name.translate(_ASCII_UPPER) for name in root_text_fields)
    return _Parser(text, fields).document()


# --- conversions (typed property reads) ----------------------------------------


def fold_name(name: str) -> str:
    """A property name folded for ``OrdinalIgnoreCase`` matching against the
    ASCII names Altium declares."""
    return name.translate(_ASCII_UPPER)


def names_match(key: str, name: str) -> bool:
    """``JsonPropertyCollection.GetClosestMatchProperty``: exact, else
    ignoring case. Declared names are ASCII, so ASCII case folding decides."""
    return key == name or fold_name(key) == fold_name(name)


def _is_integer(value: JsonValue) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def read_int32_string(text: str) -> int | None:
    """``JsonReader.ReadInt32String``: empty is null, else ``int.TryParse``
    with ``NumberStyles.Integer``."""
    if not text:
        return None
    match = _INT32_TEXT.fullmatch(text)
    if match is None:
        raise JsonConversionError(f"Could not convert string to integer: {text}.")
    value = int(match.group(1))
    if not _INT32_MIN <= value <= _INT32_MAX:
        raise JsonConversionError(f"Could not convert string to integer: {text}.")
    return value


def _round_to_int32(value: float) -> int:
    """``Convert.ToInt32(double)``: round half to even, or overflow."""
    if math.isnan(value) or not -2147483648.5 <= value < 2147483647.5:
        raise JsonConversionError(f"Could not convert to integer: {value}.")
    return round(value)


def read_as_int32(value: JsonValue, *, streamed: bool = False) -> int | None:
    """An Int32 property value, or None when it reads as null.

    Inside arrays Newtonsoft reads a ``JToken`` (``JsonReader.ReadAsInt32``):
    a float rounds half to even. A streamed root property is read by
    ``JsonTextReader.ReadAsInt32``, which refuses a float literal.

    Raises:
        JsonConversionError: Newtonsoft cannot read the value as Int32.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return read_int32_string(value)
    if _is_integer(value):
        assert isinstance(value, int)
        if not _INT32_MIN <= value <= _INT32_MAX:
            raise JsonConversionError(f"Could not convert to integer: {value}.")
        return value
    if isinstance(value, float) and not streamed:
        return _round_to_int32(value)
    raise JsonConversionError("Error reading integer.")


def read_as_string(value: JsonValue) -> str | None:
    """``JsonReader.ReadAsString`` of a ``JToken`` value.

    Raises:
        JsonConversionError: The value is a container, ``undefined``, or a
            constructor.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return format_double(value)
    raise JsonConversionError("Error reading string.")


def dotnet_trim(text: str, extra: str = "") -> str:
    """``string.Trim()``: strip .NET white space (``char.IsWhiteSpace``) and
    the characters in ``extra`` from both ends."""
    return re.sub(f"^[{_WHITESPACE}{extra}]+|[{_WHITESPACE}{extra}]+$", "", text)


def read_as_boolean(value: JsonValue) -> bool | None:
    """``JsonReader.ReadAsBoolean``: numbers are true when non-zero; strings
    follow ``bool.TryParse`` (either case, white space and NUL trimmed).

    Raises:
        JsonConversionError: Newtonsoft cannot read the value as a boolean.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        if not value:
            return None
        spelled = dotnet_trim(value, "\x00").translate(_ASCII_UPPER)
        if spelled in ("TRUE", "FALSE"):
            return spelled == "TRUE"
        raise JsonConversionError(f"Could not convert string to boolean: {value}.")
    raise JsonConversionError("Error reading boolean.")


def read_enum(value: JsonValue, names: tuple[str, ...]) -> int | None:
    """An enum property value (``JsonSerializerInternalReader.EnsureType``).

    ``names`` lists the member names in value order (0, 1, ...). A string is
    parsed by ``EnumUtils.ParseEnum``; an integer keeps its low 32 bits and a
    float the low 32 bits of its IEEE 754 image (``Enum.ToObject``); a boolean
    is 1 or 0. Undefined enum values are kept.

    Raises:
        JsonConversionError: Newtonsoft cannot convert the value.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        if not _INT64_MIN <= value <= _INT64_MAX:
            raise JsonConversionError(f"Error converting value {value}.")
        return _signed(value & 0xFFFFFFFF, 32)
    if isinstance(value, float):
        bits = struct.unpack("<q", struct.pack("<d", value))[0]
        return _signed(bits & 0xFFFFFFFF, 32)
    if isinstance(value, str):
        return _parse_enum(value, names)
    raise JsonConversionError("Error converting value.")


def _enum_index(text: str, names: tuple[str, ...], fold: bool) -> int | None:
    for index, name in enumerate(names):
        if text == name or (fold and names_match(text, name)):
            return index
    return None


def _parse_enum(text: str, names: tuple[str, ...]) -> int:
    """``EnumUtils.ParseEnum`` with numbers allowed."""
    exact = _enum_index(text, names, fold=False)
    if exact is not None:
        return exact
    trimmed = dotnet_trim(text)
    if not trimmed:
        raise JsonConversionError(
            "Must specify valid information for parsing in the string."
        )
    if trimmed[0] in "+-" or trimmed[0].isdecimal():
        number = _enum_number(trimmed)
        if number is not None:
            return number
    combined = 0
    for part in text[text.index(trimmed[0]) :].split(","):
        index = _enum_index(dotnet_trim(part), names, fold=True)
        if index is None:
            whole = _enum_index(text, names, fold=True)
            if whole is None:
                raise JsonConversionError(f"Requested value '{text}' was not found.")
            return whole
        combined |= index
    return combined


def _enum_number(trimmed: str) -> int | None:
    """``Convert.ChangeType(value, int)``: None on a format error.

    Raises:
        JsonConversionError: The number overflows Int32.
    """
    match = _INT32_TEXT.fullmatch(trimmed)
    if match is None:
        return None
    value = int(match.group(1))
    if not _INT32_MIN <= value <= _INT32_MAX:
        raise JsonConversionError(
            f"Value was either too large or too small: {trimmed}."
        )
    return value


__all__ = (
    "JSON_MAX_DEPTH",
    "UNDEFINED",
    "JsonConstructor",
    "JsonConversionError",
    "JsonObject",
    "JsonRootObject",
    "JsonSyntaxError",
    "JsonUndefined",
    "JsonValue",
    "decode_member_text",
    "decode_stream_reader_utf16",
    "dotnet_trim",
    "fold_name",
    "format_double",
    "names_match",
    "parse_json",
    "read_as_boolean",
    "read_as_int32",
    "read_as_string",
    "read_enum",
    "read_int32_string",
    "read_number_literal",
)
