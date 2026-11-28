"""Read Altium project INI files (PrjPcb, OutJob) the way Altium does.

Altium opens both through its INI file reader (a BOM-aware ANSI ``StreamReader``
and INIFileParser as Altium configures it).
``_altium_multiboard_ini`` implements that decode and scan; this module fills a
``ConfigParser`` from the scan and holds the .NET value conversions the
project readers use.
"""

from __future__ import annotations

import codecs
import configparser
import re

from ._altium_multiboard_ini import (
    ANSI_ENCODING,
    IniScan,
    decode_project_file,
    scan_ini_text,
)
from .altium_configparser_helpers import preserve_option_case
from .altium_text_semantics import trim_altium_whitespace

_BOM_BY_ENCODING = {
    "utf-8": codecs.BOM_UTF8,
    "utf-16-le": codecs.BOM_UTF16_LE,
    "utf-16-be": codecs.BOM_UTF16_BE,
    "utf-32-le": codecs.BOM_UTF32_LE,
    "utf-32-be": codecs.BOM_UTF32_BE,
}

# No section of a scanned file can have this name (NUL is outside the section
# character class), so ConfigParser's DEFAULT handling never applies: Altium's
# INI parser gives [DEFAULT] no meaning.
_NO_DEFAULT_SECTION = "\x00"
_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
# .NET NumberStyles.Integer: leading/trailing white space U+0009-U+000D and
# U+0020, one optional sign, ASCII digits.
_DOTNET_INTEGER = re.compile(r"[\t\n\v\f\r ]*([+-]?[0-9]+)[\t\n\v\f\r ]*")
_FILE_LINE_BREAK = re.compile(r"\r\n|\r|\n")


class AltiumIniUnreadableError(ValueError):
    """Altium's INI parser throws on this file and loads none of it."""


def decode_outjob_text(raw: bytes) -> tuple[str, str]:
    """
    Decode OutJob bytes; ``(text, encoding)``.

    A byte order mark selects UTF-8, UTF-16, or UTF-32 as Altium's
    ``StreamReader`` does, so a BOM never lands in front of the first header.
    Without one, valid UTF-8 reads as UTF-8 and anything else byte for byte
    as Latin-1. Altium opens such a file and saves its bytes back unchanged,
    which cannot tell its ANSI decode from Latin-1 (reader probe run
    20260928T221849-reader-probes-projects-b6), so this branch is unsettled.
    """
    text, encoding = decode_project_file(raw)
    if encoding != ANSI_ENCODING:
        return text, encoding
    try:
        # codec: OutJob INI text without a BOM, UTF-8 when it is valid UTF-8
        return raw.decode("utf-8"), "utf-8-nobom"
    except UnicodeDecodeError:
        # codec: OutJob INI text without a BOM, byte for byte
        return raw.decode("latin-1"), "latin-1"


def encode_outjob_text(text: str, encoding: str) -> bytes:
    """Encode OutJob text back in the encoding ``decode_outjob_text`` found."""
    if encoding == "utf-8-nobom":
        # codec: OutJob INI text written back as it was read
        return text.encode("utf-8")
    if encoding == "latin-1":
        # codec: OutJob INI text written back byte for byte
        return text.encode("latin-1")
    # codec: OutJob INI text written back with the BOM it was read with
    return _BOM_BY_ENCODING[encoding] + text.encode(encoding)


def new_workspace_config() -> configparser.ConfigParser:
    """An empty ConfigParser with Altium's names: case kept, no interpolation."""
    config = configparser.ConfigParser(
        interpolation=None, default_section=_NO_DEFAULT_SECTION
    )
    config.optionxform = preserve_option_case  # type: ignore[assignment,method-assign]
    return config


def scan_workspace_ini(text: str, source: str) -> IniScan:
    """
    Scan INI text as Altium's parser does, refusing what Altium cannot read.

    A section header whose name is only white space makes
    INIFileParser throw "Section name is empty"
    (``ThrowExceptionsOnError`` stays true), and Altium's project file import
    then loads no project content.

    Raises:
        AltiumIniUnreadableError: For that header.
    """
    scan = scan_ini_text(text)
    if scan.unreadable is not None:
        raise AltiumIniUnreadableError(
            f"{source}: line {scan.unreadable.line} is a section header with an "
            "empty name; the INI parser (IniDataParser.ProcessSection) "
            "stops there and reads nothing"
        )
    return scan


def fill_workspace_config(config: configparser.ConfigParser, scan: IniScan) -> None:
    """
    Copy scanned sections into ``config``.

    Repeated sections are already merged; the first value of a repeated key is
    kept (``OverrideDuplicateKeys`` is false). Keys before the first section
    land in the parser's global section, which no project reader uses, so they
    are not copied.
    """
    for section in scan.sections:
        if not config.has_section(section.name):
            config.add_section(section.name)
        for key, value in section.options:
            if not config.has_option(section.name, key):
                config.set(section.name, key, value)


def dotnet_int_try_parse(value: str | None) -> int | None:
    """``int.TryParse(value)``: an Int32, or None when the text is not one."""
    if value is None:
        return None
    match = _DOTNET_INTEGER.fullmatch(value)
    if match is None:
        return None
    number = int(match.group(1), 10)
    return number if _INT32_MIN <= number <= _INT32_MAX else None


def convert_to_bool(value: str | None, default: bool) -> bool:
    """An integer option as Altium reads a Boolean: 1 is true, any other
    integer false, and text that is not an integer the default."""
    number = dotnet_int_try_parse(value)
    return default if number is None else number == 1


def convert_to_int(value: str | None, default: int) -> int:
    """An integer option as Altium reads it: the integer, else the default."""
    number = dotnet_int_try_parse(value)
    return default if number is None else number


def read_options_boolean(value: str | None, default: bool) -> bool:
    """
    Altium's options Boolean read: parsed as ``bool.TryParse`` would, then
    ``-1`` and ``0``, else a nonzero integer, else the default.
    """
    if value is None:
        return default
    text = trim_altium_whitespace(value).strip("\x00")
    if text.lower() in {"true", "false"}:
        return text.lower() == "true"
    if value in {"-1", "0"}:
        return value == "-1"
    number = dotnet_int_try_parse(value)
    return default if number is None else number != 0


def project_file_lines(text: str) -> list[str]:
    """
    The lines Altium's project content reader works on.

    Altium's file safe reader (``File.ReadAllLines``) splits at CR, LF, and
    CRLF with no final empty line, and Altium's project content parse rewrites every
    line that holds ``=`` as its trimmed ``key=value``.
    """
    lines = _FILE_LINE_BREAK.split(text)
    if lines and lines[-1] == "":
        lines.pop()
    return [_parsed_file_line(line) for line in lines]


def _parsed_file_line(line: str) -> str:
    key, separator, value = line.partition("=")
    if not separator:
        return line
    return f"{trim_altium_whitespace(key)}={trim_altium_whitespace(value)}"
