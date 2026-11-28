"""MbsDoc ZIP container reader.

Lists archive members in stored order, resolves each well-known member by the
first member whose .NET ``ZipArchiveEntry.Name`` matches (at any folder
depth, as Altium does), decodes ``core.json`` and ``logical.json`` with
Newtonsoft's rules, and reports container problems as multi-board
diagnostics instead of raising.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from ._altium_mbsdoc_json import (
    JsonConversionError,
    JsonObject,
    JsonRootObject,
    JsonSyntaxError,
    JsonValue,
    decode_member_text,
    names_match,
    parse_json,
    read_as_int32,
)
from ._altium_multiboard_diagnostics import (
    MultiboardDiagnosticCode,
    MultiboardDiagnostics,
    MultiboardDiagnosticSeverity,
)
from ._altium_mbsdoc_zip import MbsZipError, ZipArchive, ZipEntry
from ._logical_source_identity import _logical_source_identity_key

# Altium reads every member whole (its drawing loader reads to the end) and has
# no size, count, or compression limits, so neither does this reader. Its one
# limit is Newtonsoft's JSON nesting limit of 64 (see _altium_mbsdoc_json).

# Altium's DataSerializationService rejects only versions above its
# CurrentVersion (2); version 2 adds the placeableComponents and
# virtualModules lists, which the logical reader models.
MBS_MAX_SUPPORTED_VERSION = 2
_V2_LOGICAL_KEYS = ("placeableComponents", "virtualModules")
# Altium's logical document unique id is a string property of the streamed
# root, so Newtonsoft reads a number there as its literal text.
_LOGICAL_ROOT_TEXT = ("uniqueId",)

# Altium loads every member whose file name contains "page_" as a page.
_PAGE_TOKEN = "page_"
_PAGE_NAME = re.compile(r"page_([0-9]+)\.json")
_INT32_MAX = 2**31 - 1

_Code = MultiboardDiagnosticCode
_Sev = MultiboardDiagnosticSeverity


class MbsContainerMemberRole(StrEnum):
    """Role of an archive member, from its file name (the last name part)."""

    STYLES = "styles"
    CORE = "core"
    PARAMETERS = "parameters"
    LOGICAL = "logical"
    PAGE = "page"
    OPTIONS = "options"
    DEFAULTS = "defaults"
    UNKNOWN = "unknown"


# Well-known members in the order Altium's saver writes them at the root;
# pages sit between logical.json and options.json. Altium finds each one by
# file name at any folder depth.
_ROOT_MEMBER_ROLES: dict[str, MbsContainerMemberRole] = {
    "styles.json": MbsContainerMemberRole.STYLES,
    "core.json": MbsContainerMemberRole.CORE,
    "parameters.json": MbsContainerMemberRole.PARAMETERS,
    "logical.json": MbsContainerMemberRole.LOGICAL,
    "options.json": MbsContainerMemberRole.OPTIONS,
    "defaults.json": MbsContainerMemberRole.DEFAULTS,
}
LOGICAL_MEMBER = "logical.json"
CORE_MEMBER = "core.json"


@dataclass(frozen=True)
class MbsContainerMember:
    """One archive member, in archive order.

    Attributes:
        index: Zero-based position in the archive's central directory.
        raw_name: Stored name, for example
            ``Pages\\page_1.json``, decoded as UTF-8 (U+FFFD for invalid
            bytes) as .NET decodes it.
        name: Name with backslashes normalized to ``/``.
        size: Declared uncompressed size in bytes.
        compressed_size: Stored compressed size in bytes.
        compression_method: ZIP compression method (0 is stored, 8 is
            deflate, 9 is Deflate64; any other method is unreadable).
        role: Member role from the file name. Any file name containing
            ``page_`` is a page, at any folder depth.
        page_id: Page id when the file name is ``page_<digits>.json`` and the
            digits fit an Int32, else None.
        shadowed: True when an earlier member has the same normalized name,
            or, for a well-known role other than a page, the same file name;
            the earlier member wins. Pages are never shadowed: Altium loads
            every page member.
        platform: The "version made by" host byte of the central directory
            entry (3 is Unix); it decides how ``file_name`` splits the name.
    """

    index: int
    raw_name: str
    name: str
    size: int
    compressed_size: int
    compression_method: int
    role: MbsContainerMemberRole
    page_id: int | None = None
    shadowed: bool = False
    platform: int = 0

    @property
    def file_name(self) -> str:
        """.NET ``ZipArchiveEntry.Name``, which Altium matches members by:
        the text after the last ``/``, or for an archive not made on Unix
        after the last ``\\``, ``/``, or ``:``."""
        return entry_file_name(self.raw_name, self.platform)

    @property
    def at_root(self) -> bool:
        """True when the member is not inside a folder."""
        return self.file_name == self.raw_name


@dataclass(frozen=True)
class MbsContainer:
    """MbsDoc archive listing and ``core.json`` facts.

    Attributes:
        members: Every archive member in archive order, duplicates included.
        format_version: ``core.json`` ``version``, or None when unavailable.
        modified: ``core.json`` ``modified`` timestamp text, or None.
    """

    members: tuple[MbsContainerMember, ...] = ()
    format_version: int | None = None
    modified: str | None = None

    @property
    def pages(self) -> tuple[MbsContainerMember, ...]:
        """Every page member in archive order, as Altium loads them."""
        return tuple(
            member
            for member in self.members
            if member.role is MbsContainerMemberRole.PAGE
        )

    def member(self, name: str) -> MbsContainerMember | None:
        """Return the first member whose normalized name equals ``name``.

        ``name`` may use either separator. Matching is case-sensitive.
        """
        wanted = normalize_member_name(name)
        for member in self.members:
            if member.name == wanted:
                return member
        return None

    def member_for_role(
        self, role: MbsContainerMemberRole
    ) -> MbsContainerMember | None:
        """The first unshadowed member with ``role``, in archive order.

        For a well-known role this is the member Altium reads; for ``PAGE``
        it is the first page.
        """
        for member in self.members:
            if member.role is role and not member.shadowed:
                return member
        return None


@dataclass(frozen=True)
class MbsContainerRead:
    """Result of reading an MbsDoc archive."""

    container: MbsContainer
    logical: JsonObject | None = None


def normalize_member_name(raw_name: str) -> str:
    """Normalize a stored member name to ``/`` separators."""
    return raw_name.replace("\\", "/")


def member_file_name(name: str) -> str:
    """The last part of a normalized member name."""
    return name.rsplit("/", 1)[-1]


def entry_file_name(raw_name: str, platform: int) -> str:
    """.NET ``ZipArchiveEntry.ParseFileName`` of a stored name."""
    return ZipEntry(raw_name, platform, 0, 0, 0, 0, 0, 0, 0).file_name


def _classify(file_name: str) -> tuple[MbsContainerMemberRole, int | None]:
    role = _ROOT_MEMBER_ROLES.get(file_name)
    if role is not None:
        return role, None
    if _PAGE_TOKEN not in file_name:
        return MbsContainerMemberRole.UNKNOWN, None
    return MbsContainerMemberRole.PAGE, _page_id(file_name)


def _page_id(file_name: str) -> int | None:
    """Page id of ``page_<digits>.json`` when it fits an Int32 (Altium's page id)."""
    match = _PAGE_NAME.fullmatch(file_name)
    # The length check keeps int() away from arbitrarily long digit runs.
    if match is None or len(match.group(1)) > 10:
        return None
    page_id = int(match.group(1))
    return page_id if page_id <= _INT32_MAX else None


def _is_well_known(role: MbsContainerMemberRole) -> bool:
    return role not in (MbsContainerMemberRole.PAGE, MbsContainerMemberRole.UNKNOWN)


def _member(index: int, entry: ZipEntry, shadowed: bool) -> MbsContainerMember:
    role, page_id = _classify(entry.file_name)
    return MbsContainerMember(
        index=index,
        raw_name=entry.raw_name,
        name=normalize_member_name(entry.raw_name),
        size=entry.size,
        compressed_size=entry.compressed_size,
        compression_method=entry.method,
        role=role,
        page_id=page_id,
        shadowed=shadowed,
        platform=entry.platform,
    )


class _ContainerReader:
    def __init__(
        self,
        archive: ZipArchive,
        diagnostics: MultiboardDiagnostics,
        document: str | None,
    ) -> None:
        self._archive = archive
        self._diagnostics = diagnostics
        self._document = document
        # Well-known members by file name, first match: Altium's lookup.
        self._infos: dict[str, ZipEntry] = {}
        self._names: set[str] = set()
        self._page_ids: set[int] = set()
        self._folded: dict[str, str] = {}

    def _emit(
        self,
        code: MultiboardDiagnosticCode,
        message: str,
        *,
        section: str | None = None,
        detail: str | None = None,
        severity: MultiboardDiagnosticSeverity | None = None,
    ) -> None:
        self._diagnostics.emit(
            code,
            message,
            severity=severity,
            document=self._document,
            section=section,
            detail=detail,
        )

    def list_members(self) -> tuple[MbsContainerMember, ...]:
        """List every member, duplicates included, and check its name.

        Altium resolves a repeated name to the first member.
        """
        members: list[MbsContainerMember] = []
        for index, info in enumerate(self._archive.entries):
            member = self._register(index, info)
            members.append(member)
            self._check_name(member)
        return tuple(members)

    def _register(self, index: int, info: ZipEntry) -> MbsContainerMember:
        name = normalize_member_name(info.raw_name)
        file_name = info.file_name
        role, _ = _classify(file_name)
        if _is_well_known(role):
            shadowed = file_name in self._infos
            if not shadowed:
                self._infos[file_name] = info
        else:
            shadowed = role is not MbsContainerMemberRole.PAGE and name in self._names
        self._names.add(name)
        return _member(index, info, shadowed)

    def _check_name(self, member: MbsContainerMember) -> None:
        if member.shadowed:
            self._emit(
                _Code.CONTAINER_MEMBER_DUPLICATE,
                f"member '{member.name}' repeats '{member.file_name}'; "
                "the first occurrence is used",
                section=member.name,
            )
            return
        self._check_case(member)
        if member.role is MbsContainerMemberRole.PAGE:
            self._check_page(member)
        elif member.role is MbsContainerMemberRole.UNKNOWN:
            self._emit(
                _Code.CONTAINER_MEMBER_UNKNOWN,
                f"unrecognized member '{member.name}' is ignored",
                section=member.name,
            )
        elif not member.at_root:
            self._emit(
                _Code.CONTAINER_MEMBER_NOT_AT_ROOT,
                f"'{member.name}' is used as '{member.file_name}' although it "
                "is not at the archive root",
                section=member.name,
            )

    def _check_case(self, member: MbsContainerMember) -> None:
        key = _logical_source_identity_key(member.name)
        first = self._folded.setdefault(key, member.name)
        if first != member.name:
            self._emit(
                _Code.CONTAINER_MEMBER_DUPLICATE,
                f"member '{member.name}' differs from '{first}' only by case",
                section=member.name,
            )

    def _check_page(self, member: MbsContainerMember) -> None:
        page_id = member.page_id
        if page_id is None:
            return
        if page_id in self._page_ids:
            self._emit(
                _Code.CONTAINER_MEMBER_DUPLICATE,
                f"page member '{member.name}' repeats page id {page_id}; "
                "Altium loads both pages",
                section=member.name,
            )
        self._page_ids.add(page_id)

    def read_object(
        self,
        name: str,
        missing: MultiboardDiagnosticSeverity,
        malformed: MultiboardDiagnosticSeverity,
        root_text_fields: tuple[str, ...] = (),
    ) -> JsonObject | None:
        """Decode a well-known member as a JSON object, or report why not.

        ``missing`` is the severity for an absent or unreadable member.
        """
        info = self._infos.get(name)
        if info is None:
            self._emit(
                _Code.CONTAINER_MEMBER_MISSING,
                f"required member '{name}' is missing",
                section=name,
                severity=missing,
            )
            return None
        member_name = normalize_member_name(info.raw_name)
        data = self._read_bytes(info, member_name, missing)
        if data is None:
            return None
        return self._decode_object(data, member_name, malformed, root_text_fields)

    def _read_bytes(
        self,
        info: ZipEntry,
        name: str,
        severity: MultiboardDiagnosticSeverity,
    ) -> bytes | None:
        try:
            return self._archive.read(info)
        except MbsZipError as exc:
            # A member .NET's ZipArchiveEntry cannot open or inflate: the
            # member is unreadable, but the archive is still a ZIP.
            self._emit(
                _Code.CONTAINER_MEMBER_UNREADABLE,
                f"member '{name}' cannot be read: {exc}",
                section=name,
                severity=severity,
            )
            return None

    def _decode_object(
        self,
        data: bytes,
        name: str,
        severity: MultiboardDiagnosticSeverity,
        root_text_fields: tuple[str, ...],
    ) -> JsonObject | None:
        value, error = decode_json_bytes(data, root_text_fields)
        if error is None and not isinstance(value, dict):
            error = JsonDecodeError("the root is not a JSON object")
        if error is not None:
            self._emit(
                _Code.JSON_MALFORMED,
                f"'{name}' is not valid JSON: {error.message}",
                section=name,
                detail=error.detail,
                severity=severity,
            )
            return None
        return cast(JsonObject, value)

    def check_other_members(self) -> None:
        for name in _ROOT_MEMBER_ROLES:
            if name in (LOGICAL_MEMBER, CORE_MEMBER) or name in self._infos:
                continue
            self._emit(
                _Code.CONTAINER_MEMBER_MISSING,
                f"expected member '{name}' is missing",
                section=name,
                severity=_Sev.WARNING,
            )

    def core_version(self, core: JsonObject) -> int | None:
        found = streamed_values(core, "version", keep_null=True)
        if not found:
            self._emit(
                _Code.VERSION_MISSING, "core.json has no version", section=CORE_MEMBER
            )
            return None
        # CoreData is read with default settings: the last "version" in any
        # case wins, read by JsonTextReader.ReadAsInt32, which also accepts
        # a numeric string; null or a float fails the load in Altium.
        raw = found[-1]
        try:
            version = read_as_int32(raw, streamed=True)
        except JsonConversionError:
            version = None
        if version is None:
            self._emit(
                _Code.VERSION_UNSUPPORTED,
                f"core.json version {raw!r} is not a 32-bit integer",
                section=CORE_MEMBER,
                detail=repr(raw),
            )
            return None
        if version > MBS_MAX_SUPPORTED_VERSION:
            self._emit(
                _Code.VERSION_UNSUPPORTED,
                f"format version {version} is newer than the supported "
                f"version {MBS_MAX_SUPPORTED_VERSION}",
                section=CORE_MEMBER,
                detail=str(version),
            )
        return version

    def check_v2_content(self, logical: JsonObject, version: int | None) -> None:
        if version != 1:
            return
        for key in _V2_LOGICAL_KEYS:
            values = [value for value in streamed_values(logical, key) if value]
            items = _unwrap_values(values[-1]) if values else None
            if items:
                self._emit(
                    _Code.V2_CONTENT_IN_V1,
                    f"version 1 document has {len(items)} {key}",
                    section=LOGICAL_MEMBER,
                    detail=key,
                )


def streamed_values(
    obj: Mapping[str, JsonValue], name: str, *, keep_null: bool = False
) -> list[JsonValue]:
    """Values of the properties that bind to member ``name``, in the order
    Newtonsoft applies them: every property of the streamed root, or each
    distinct name of a nested object. Nulls are left out unless
    ``keep_null``."""
    pairs = obj.pairs if isinstance(obj, JsonRootObject) else tuple(obj.items())
    return [
        value
        for key, value in pairs
        if names_match(key, name) and (keep_null or value is not None)
    ]


def _unwrap_values(value: JsonValue) -> list[JsonValue] | None:
    """An array, or the array a ``{"$values": [...]}`` wrapper holds."""
    while isinstance(value, dict):
        value = value.get("$values")
    return value if isinstance(value, list) else None


@dataclass(frozen=True)
class JsonDecodeError:
    """Why a member's JSON text did not decode.

    Attributes:
        message: Error description.
        detail: ``max_depth 64`` when nesting exceeds ``JSON_MAX_DEPTH``,
            else None.
    """

    message: str
    detail: str | None = None


def decode_json_bytes(
    data: bytes, root_text_fields: tuple[str, ...] = ()
) -> tuple[JsonValue, JsonDecodeError | None]:
    """Decode member bytes as Altium does: ``StreamReader`` text (UTF-8, or
    the encoding a byte order mark names, invalid code units replaced),
    parsed by Newtonsoft's ``JsonTextReader`` rules, nesting at most
    ``JSON_MAX_DEPTH`` levels. Returns the value and None, or None and the
    error. ``root_text_fields`` names root string properties (see
    ``parse_json``)."""
    text = decode_member_text(data)
    try:
        return parse_json(text, root_text_fields), None
    except JsonSyntaxError as exc:
        return None, JsonDecodeError(str(exc), exc.detail)


def read_mbs_container(
    data: bytes,
    diagnostics: MultiboardDiagnostics,
    *,
    document: str | None = None,
) -> MbsContainerRead:
    """Read an MbsDoc archive, reporting problems into ``diagnostics``.

    A fatal diagnostic leaves ``logical`` as None.
    """
    try:
        archive = ZipArchive.parse(data)
    except MbsZipError as exc:
        diagnostics.emit(
            _Code.CONTAINER_NOT_ZIP,
            f"not a ZIP archive: {exc}",
            document=document,
        )
        return MbsContainerRead(MbsContainer())
    reader = _ContainerReader(archive, diagnostics, document)
    return _read_payload(reader, reader.list_members())


def _read_payload(
    reader: _ContainerReader, members: tuple[MbsContainerMember, ...]
) -> MbsContainerRead:
    core = reader.read_object(CORE_MEMBER, _Sev.WARNING, _Sev.ERROR)
    version: int | None = None
    modified: str | None = None
    if core is not None:
        version = reader.core_version(core)
        stamps = [
            value
            for value in streamed_values(core, "modified")
            if isinstance(value, str)
        ]
        modified = stamps[-1] if stamps else None
    logical = reader.read_object(
        LOGICAL_MEMBER, _Sev.FATAL, _Sev.FATAL, _LOGICAL_ROOT_TEXT
    )
    if logical is not None:
        reader.check_v2_content(logical, version)
    reader.check_other_members()
    return MbsContainerRead(MbsContainer(members, version, modified), logical)
