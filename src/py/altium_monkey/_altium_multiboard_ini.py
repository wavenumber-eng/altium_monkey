"""Line-preserving scanner for Altium project INI text.

Altium reads a project file with its INI file reader: a ``StreamReader`` in the
ANSI code page (Altium's default encoding) that honours a byte order
mark, then INIFileParser 2.4 configured by
Altium's configure ini parser. This scanner follows that parser:

- lines split on ``\\n`` and ``\\r\\n`` and are trimmed of .NET white space;
- a line starting with ``;`` is a comment; ``#`` has no meaning;
- a section header is a whole line ``[name]`` whose inner characters are
  letters, marks, punctuation (brackets included), digits, white space, or
  ``+ = $ ~`` (``IniParserConfiguration`` section regex); a header with
  anything after its ``]``, such as a ``; comment``, is not a header;
- a header whose name is only white space throws "Section name is empty",
  and Altium cannot read the project at all;
- a key line holds ``=``; key and value are trimmed; an empty key, a line
  that is neither, and keys before any section are skipped;
- names are case-sensitive, a repeated section merges into the first, and
  the first value of a repeated key wins.

The scanner never raises: every entry keeps its 1-based line number, repeats
stay in the entries, and problems are returned as ``IniIssue`` values for the
caller to report.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum

from ._altium_mbsdoc_json import decode_stream_reader_utf16, dotnet_trim
from ._logical_source_identity import _logical_source_identity_key
from .altium_text_codec import decode_altium_ansi

_COMMENT_PREFIX = ";"
# Characters the section regex allows inside [ ] besides letters, marks,
# punctuation, decimal digits, and white space.
_SECTION_SYMBOLS = frozenset("+=$~\t\n\x0b\x0c\r\x85")
_SECTION_CATEGORIES = ("L", "P", "M", "Z")

# Byte order marks StreamReader detects; the UTF-32 LE mark starts with the
# UTF-16 LE mark, so it is tested first.
_BOMS: tuple[tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)
ANSI_ENCODING = "cp1252"


def decode_project_file(data: bytes) -> tuple[str, str]:
    """Decode project INI bytes as Altium's INI file reader does; ``(text, encoding)``.

    A byte order mark selects UTF-8, UTF-16, or UTF-32 (invalid code units
    become U+FFFD); without one the text is ANSI, which is Windows-1252 on
    Altium's reference machines.
    """
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            body = data[len(bom) :]
            if encoding in ("utf-16-le", "utf-16-be"):
                return decode_stream_reader_utf16(body, encoding), encoding
            # codec: project INI text in the encoding its BOM declares
            return body.decode(encoding, "replace"), encoding
    return decode_altium_ansi(data), ANSI_ENCODING


class IniIssueKind(StrEnum):
    """Kind of problem found while scanning."""

    MALFORMED_LINE = "malformed_line"
    DUPLICATE_SECTION = "duplicate_section"
    DUPLICATE_KEY = "duplicate_key"
    EMPTY_SECTION_NAME = "empty_section_name"


@dataclass(frozen=True)
class IniIssue:
    """One scan problem at a 1-based line."""

    kind: IniIssueKind
    line: int
    section: str | None
    text: str


@dataclass(frozen=True)
class IniEntry:
    """One ``key=value`` line; key and value are trimmed and case-preserved."""

    key: str
    value: str
    line: int


@dataclass(frozen=True)
class IniSection:
    """One section, merged over every block that repeats its exact name.

    ``line`` is the line of the first header. ``entries`` keeps every entry of
    every block in file order, repeats included; lookups return the first.
    """

    name: str
    line: int
    entries: tuple[IniEntry, ...]

    def first(self, key: str) -> IniEntry | None:
        """First entry whose key equals ``key`` exactly."""
        return next((entry for entry in self.entries if entry.key == key), None)

    def value(self, key: str) -> str | None:
        """Value of the first exact-key entry, or None when absent."""
        entry = self.first(key)
        return None if entry is None else entry.value

    def first_ignoring_case(self, key: str) -> IniEntry | None:
        """First entry whose key matches ``key`` under the case-fold rule."""
        wanted = _logical_source_identity_key(key)
        return next(
            (
                entry
                for entry in self.entries
                if _logical_source_identity_key(entry.key) == wanted
            ),
            None,
        )

    @property
    def options(self) -> tuple[tuple[str, str], ...]:
        """All ``(key, value)`` pairs in file order, repeats included."""
        return tuple((entry.key, entry.value) for entry in self.entries)


@dataclass(frozen=True)
class IniScan:
    """Scan result: merged sections in first-header order plus problems.

    ``unreadable`` is the issue that makes Altium's parser throw (an empty
    section name); the scan stops there and Altium reads nothing.
    """

    sections: tuple[IniSection, ...]
    issues: tuple[IniIssue, ...]
    unreadable: IniIssue | None = None

    def section(self, name: str) -> IniSection | None:
        """The section named exactly ``name``, or None."""
        return next((s for s in self.sections if s.name == name), None)


@dataclass
class _SectionBuilder:
    name: str
    line: int
    entries: list[IniEntry] = field(default_factory=list)
    keys: set[str] = field(default_factory=set)

    def build(self) -> IniSection:
        return IniSection(self.name, self.line, tuple(self.entries))


def _section_char(char: str) -> bool:
    """A character of the section regex class; a character outside the BMP
    is a surrogate pair to .NET and never matches."""
    if ord(char) > 0xFFFF:
        return False
    if char in _SECTION_SYMBOLS:
        return True
    category = unicodedata.category(char)
    return category[0] in _SECTION_CATEGORIES or category == "Nd"


def is_section_header(line: str) -> bool:
    """Whether a trimmed line matches INIFileParser's section regex."""
    return (
        len(line) >= 3
        and line[0] == "["
        and line[-1] == "]"
        and all(_section_char(char) for char in line[1:-1])
    )


class _Scanner:
    def __init__(self) -> None:
        self.sections: dict[str, _SectionBuilder] = {}
        self.issues: list[IniIssue] = []
        self.unreadable: IniIssue | None = None
        self._current: _SectionBuilder | None = None

    def feed(self, number: int, raw_line: str) -> None:
        line = dotnet_trim(raw_line)
        if not line or line.startswith(_COMMENT_PREFIX):
            return
        if is_section_header(line):
            self._header(number, line)
            return
        key, separator, value = line.partition("=")
        key = dotnet_trim(key)
        if not separator or not key or self._current is None:
            self._issue(IniIssueKind.MALFORMED_LINE, number, line)
            return
        self._add_entry(self._current, IniEntry(key, dotnet_trim(value), number))

    def _header(self, number: int, line: str) -> None:
        name = dotnet_trim(line[1:-1])
        if not name:
            self.unreadable = IniIssue(
                IniIssueKind.EMPTY_SECTION_NAME,
                number,
                None if self._current is None else self._current.name,
                line,
            )
            return
        repeated = name in self.sections
        if not repeated:
            self.sections[name] = _SectionBuilder(name, number)
        self._current = self.sections[name]
        if repeated:
            self._issue(IniIssueKind.DUPLICATE_SECTION, number, name)

    def _add_entry(self, section: _SectionBuilder, entry: IniEntry) -> None:
        if entry.key in section.keys:
            self._issue(IniIssueKind.DUPLICATE_KEY, entry.line, entry.key)
        section.keys.add(entry.key)
        section.entries.append(entry)

    def _issue(self, kind: IniIssueKind, number: int, text: str) -> None:
        section = None if self._current is None else self._current.name
        self.issues.append(IniIssue(kind, number, section, text))


def scan_ini_text(text: str) -> IniScan:
    """Scan decoded INI text; never raises for malformed content."""
    scanner = _Scanner()
    for number, raw_line in enumerate(text.split("\n"), start=1):
        scanner.feed(number, raw_line)
        if scanner.unreadable is not None:
            return IniScan((), tuple(scanner.issues), scanner.unreadable)
    return IniScan(
        sections=tuple(builder.build() for builder in scanner.sections.values()),
        issues=tuple(scanner.issues),
    )
