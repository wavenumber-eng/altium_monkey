"""The ``FileVersionInfo/Data`` stream of a PcbDoc or PcbLib.

Altium rebuilds the stream on every save: the fixed table of format changes
the saving build knows, then one entry per newer feature the document uses
(a feature GUID). On open it compares the fixed entries by count and the
features by GUID and warns; it never refuses. ``format_generation`` counts the
fixed entries. Decoding never raises: what does not read is reported
in ``issues``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, TypeAlias

FileVersionInfoState: TypeAlias = Literal["present", "missing", "malformed"]
FileVersionInfoIssueCode: TypeAlias = Literal[
    "length_prefix_mismatch",
    "count_missing",
    "count_not_integer",
    "entry_key_missing",
    "value_not_code_list",
    "keys_beyond_count",
]

_INDEXED_KEY = re.compile(r"^(VER|FWDMSG|BKMSG|GUID|ISDYNAMIC)(\d+)$")


@dataclass(frozen=True, slots=True)
class FileVersionChange:
    """One format change: the release that introduced it, the warnings an
    older (forward) or newer (backward) Altium shows for it, and its feature
    GUID when it is a feature entry rather than one of the fixed table."""

    index: int
    version_introduced: str
    forward_message: str
    backward_message: str
    feature_guid: str | None
    can_be_absent: bool


@dataclass(frozen=True, slots=True)
class FileVersionInfoIssue:
    """Something in the stream that did not read as Altium writes it."""

    code: FileVersionInfoIssueCode
    detail: str


@dataclass(frozen=True, slots=True)
class FileVersionInfo:
    """A document's ``FileVersionInfo/Data`` stream, decoded."""

    state: FileVersionInfoState
    declared_count: int | None
    changes: tuple[FileVersionChange, ...]
    issues: tuple[FileVersionInfoIssue, ...] = ()

    @property
    def fixed_changes(self) -> tuple[FileVersionChange, ...]:
        """The saving build's fixed table: the entries without a GUID."""

        return tuple(change for change in self.changes if change.feature_guid is None)

    @property
    def feature_changes(self) -> tuple[FileVersionChange, ...]:
        """The entries for newer features the document uses."""

        return tuple(
            change for change in self.changes if change.feature_guid is not None
        )

    @property
    def format_generation(self) -> int | None:
        """How many fixed entries the saving build wrote: its file-format
        generation. None when the stream is missing or unreadable."""

        if self.state != "present":
            return None
        return len(self.fixed_changes)

    @property
    def format_generation_label(self) -> str | None:
        """The saving build's own label for its newest fixed entry (the text
        varies between builds; compare generations, not labels)."""

        fixed = self.fixed_changes
        if self.state != "present" or not fixed:
            return None
        return fixed[-1].version_introduced


def decode_file_version_info(data: bytes | None) -> FileVersionInfo:
    """Decode a ``FileVersionInfo/Data`` stream as Altium imports it: entries
    0 to COUNT-1, a missing key an empty field, keys in any case, values as
    comma-separated UTF-16 code units. Never raises."""

    if data is None:
        return FileVersionInfo(state="missing", declared_count=None, changes=())
    issues: list[FileVersionInfoIssue] = []
    values = _properties(_body(data, issues))
    count_text = values.get("COUNT")
    if count_text is None:
        issues.append(FileVersionInfoIssue("count_missing", "no COUNT key"))
        return FileVersionInfo("malformed", None, (), tuple(issues))
    try:
        count = int(count_text)
    except ValueError:
        count = -1
    if count < 0:
        issues.append(
            FileVersionInfoIssue("count_not_integer", f"COUNT={count_text!r}")
        )
        return FileVersionInfo("malformed", None, (), tuple(issues))
    changes = tuple(_change(values, index, issues) for index in range(count))
    beyond = _indices_beyond(values, count)
    if beyond:
        issues.append(
            FileVersionInfoIssue(
                "keys_beyond_count",
                f"entries {', '.join(_short(index) for index in beyond)} lie "
                f"past COUNT={count}",
            )
        )
    return FileVersionInfo("present", count, changes, tuple(issues))


def _indices_beyond(values: dict[str, str], count: int) -> list[str]:
    """The entry indices of the keys that lie past COUNT, as saved, in
    number order. An index of more digits than ``int`` reads (past any
    COUNT) is one of them, never an error."""

    beyond: set[str] = set()
    for key in values:
        match = _INDEXED_KEY.match(key)
        if match is None:
            continue
        digits = match[2].lstrip("0") or "0"
        try:
            past = int(digits) >= count
        except ValueError:
            # More digits than Python's int() reads from text: past any COUNT.
            past = True
        if past:
            beyond.add(digits)
    return sorted(beyond, key=lambda digits: (len(digits), digits))


def _short(digits: str) -> str:
    """An entry index for a message: a long one by its first digits and its
    length."""

    return digits if len(digits) <= 20 else f"{digits[:8]}... ({len(digits)} digits)"


def _body(data: bytes, issues: list[FileVersionInfoIssue]) -> str:
    """The text after the 4-byte length prefix, without trailing NULs."""

    if len(data) >= 4:
        declared = int.from_bytes(data[:4], "little")
        body = data[4:]
        if declared != len(body):
            issues.append(
                FileVersionInfoIssue(
                    "length_prefix_mismatch",
                    f"prefix says {declared} bytes, {len(body)} follow",
                )
            )
            body = body[:declared] if declared < len(body) else body
    else:
        body = data
    return body.rstrip(b"\x00").decode("latin-1")


def _properties(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for part in text.split("|"):
        key, separator, value = part.partition("=")
        if separator:
            values.setdefault(key.strip().upper(), value)
    return values


def _change(
    values: dict[str, str], index: int, issues: list[FileVersionInfoIssue]
) -> FileVersionChange:
    if f"VER{index}" not in values:
        issues.append(FileVersionInfoIssue("entry_key_missing", f"VER{index}"))
    guid = _text(values, f"GUID{index}", issues)
    return FileVersionChange(
        index=index,
        version_introduced=_text(values, f"VER{index}", issues),
        forward_message=_text(values, f"FWDMSG{index}", issues),
        backward_message=_text(values, f"BKMSG{index}", issues),
        feature_guid=guid or None,
        can_be_absent=values.get(f"ISDYNAMIC{index}", "").strip().upper() == "TRUE",
    )


def _text(values: dict[str, str], key: str, issues: list[FileVersionInfoIssue]) -> str:
    """A value of comma-separated UTF-16 code units as text; empty when the
    key is missing or does not read."""

    raw = values.get(key, "")
    if not raw:
        return ""
    try:
        units = [int(unit) for unit in raw.split(",") if unit.strip()]
        encoded = b"".join(unit.to_bytes(2, "little") for unit in units)
    except (ValueError, OverflowError):
        issues.append(FileVersionInfoIssue("value_not_code_list", key))
        return ""
    return encoded.decode("utf-16-le", errors="replace")


__all__ = (
    "FileVersionChange",
    "FileVersionInfo",
    "FileVersionInfoIssue",
    "FileVersionInfoIssueCode",
    "FileVersionInfoState",
    "decode_file_version_info",
)
