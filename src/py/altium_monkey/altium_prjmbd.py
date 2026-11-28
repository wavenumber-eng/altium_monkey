"""Multi-board project (``.PrjMbd``) read model (experimental).

The reader lists member documents and child projects in ``[DocumentN]`` order
and resolves each member path the way Altium loads it: a relative path against
the PrjMbd folder, a drive-absolute or UNC path as written. Each resolved path
is checked for existence with one stat (ignoring case off Windows); rooted and
drive-relative paths are reported and not resolved. Members are never opened
as documents: a managed child project file is read only for its ``[Design]``
identity keys.

Every ``Document<n>``-like section becomes a member. ``altium_visible`` marks
Monkey's usable projection of Altium's exact, contiguous ``Document1..N``
view; the role properties use only those members.

Reads are lenient: malformed or unusual content is reported through
``diagnostics`` instead of raising.

Typical usage::

    project = AltiumPrjMbd.from_file("System.PrjMbd")
    system = project.system_design_member
    for member in project.board_project_members:
        print(member.normalized_path, member.exists)
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Self

from ._altium_multiboard_files import (
    FOUND,
    DesignIdentity,
    PrjMbdFileMatch,
    locate_authored,
    read_design_identity,
)
from ._altium_multiboard_ini import (
    ANSI_ENCODING,
    IniIssue,
    IniIssueKind,
    IniScan,
    IniSection,
    decode_project_file,
    scan_ini_text,
)
from ._altium_multiboard_paths import (
    MemberPathForm,
    climbs_above_base,
    member_path_key,
    member_path_suffix,
    normalize_member_path,
    windows_absolute_path,
)
from ._logical_source_identity import _logical_source_identity_key
from ._altium_multiboard_diagnostics import (
    MultiboardDiagnostic,
    MultiboardDiagnosticCode,
    MultiboardDiagnostics,
    MultiboardDiagnosticSeverity,
)

_DOCUMENT_PREFIX = "Document"
_DOCUMENT_PATH_KEY = "DocumentPath"
_DOCUMENT_LIKE = re.compile(r"(document)([0-9]+)", re.IGNORECASE | re.ASCII)
_U32_MAX = 0xFFFF_FFFF
_U32_MAX_DIGITS = len(str(_U32_MAX))


class PrjMbdMemberKind(StrEnum):
    """Member kind, classified by the member path extension."""

    SYSTEM_DESIGN = "system_design"
    ASSEMBLY = "assembly"
    BOARD_PROJECT = "board_project"
    HARNESS_PROJECT = "harness_project"
    MULTIBOARD_PROJECT = "multiboard_project"
    BOM = "bom"
    LIBRARY = "library"
    OTHER = "other"


class PrjMbdPathForm(StrEnum):
    """Lexical form of an authored ``DocumentPath``."""

    RELATIVE = "relative"
    DRIVE_ABSOLUTE = "drive_absolute"
    UNC = "unc"
    ROOTED = "rooted"
    EMPTY = "empty"


class _Hidden(StrEnum):
    """Why a document-like section is outside Monkey's Altium-visible view."""

    AFTER_GAP = "after_gap"
    SECTION_CASE = "section_case"
    LEADING_ZERO = "leading_zero"
    INDEX_ZERO = "index_zero"
    KEY_CASE = "key_case"
    KEY_MISSING = "key_missing"
    INDEX_OUT_OF_RANGE = "index_out_of_range"


# Keys are case-folded extensions; Altium compares them case-insensitively.
_KIND_BY_EXTENSION: dict[str, PrjMbdMemberKind] = {
    ".mbsdoc": PrjMbdMemberKind.SYSTEM_DESIGN,
    ".mbadoc": PrjMbdMemberKind.ASSEMBLY,
    ".prjpcb": PrjMbdMemberKind.BOARD_PROJECT,
    ".prjhar": PrjMbdMemberKind.HARNESS_PROJECT,
    ".prjmbd": PrjMbdMemberKind.MULTIBOARD_PROJECT,
    ".bomdoc": PrjMbdMemberKind.BOM,
    ".schlib": PrjMbdMemberKind.LIBRARY,
    ".pcblib": PrjMbdMemberKind.LIBRARY,
}

_ISSUE_CODES: dict[IniIssueKind, MultiboardDiagnosticCode] = {
    IniIssueKind.MALFORMED_LINE: MultiboardDiagnosticCode.INI_MALFORMED_LINE,
    IniIssueKind.DUPLICATE_SECTION: MultiboardDiagnosticCode.INI_DUPLICATE_SECTION,
    IniIssueKind.DUPLICATE_KEY: MultiboardDiagnosticCode.INI_DUPLICATE_KEY,
    IniIssueKind.EMPTY_SECTION_NAME: MultiboardDiagnosticCode.INI_MALFORMED_LINE,
}
# ini_malformed_line is a warning for a skipped line and fatal for a header
# whose name is empty, which makes INIFileParser throw.
_ISSUE_SEVERITIES: dict[IniIssueKind, MultiboardDiagnosticSeverity] = {
    IniIssueKind.MALFORMED_LINE: MultiboardDiagnosticSeverity.WARNING,
    IniIssueKind.EMPTY_SECTION_NAME: MultiboardDiagnosticSeverity.FATAL,
}

_ABSOLUTE_FORMS = frozenset(
    {PrjMbdPathForm.DRIVE_ABSOLUTE, PrjMbdPathForm.UNC, PrjMbdPathForm.ROOTED}
)


@dataclass(frozen=True)
class PrjMbdMember:
    """One ``Document<n>``-like member section of a multi-board project.

    Attributes:
        section: INI section name as authored, for example ``Document3``.
        index: Numeric ``n`` of the section name (0 to 2**32 - 1).
        line: 1-based line of the section's first header.
        altium_visible: Whether this member is in Monkey's usable projection
            of Altium's view: an exact-case ``Document<n>`` with ``n >= 1``
            and no leading zero, within the run contiguous from ``Document1``,
            holding an exact-case ``DocumentPath`` key. The section/run rule
            mirrors Altium enumeration; the path-key requirement is Monkey's
            public-reader contract and does not settle managed-only members.
        authored_path: ``DocumentPath`` exactly as written (Windows form). For
            a section whose only path key differs in case, that key's value.
        normalized_path: ``/``-separated, lexically collapsed path in the
            authored case; relative to the PrjMbd folder for relative members.
        path_form: Lexical form of ``authored_path``.
        resolved_path: Host path of the member: a relative member joined
            lexically to the PrjMbd folder, a drive-absolute or UNC member as
            written (Windows hosts only), with the on-disk case when it was
            found ignoring case. None for rooted, drive-relative, and empty
            paths, for a Windows path on another host, or when the reader has
            no folder.
        exists: Whether the member is an existing file; None when it was not
            checked.
        kind: Kind by extension.
        document_unique_id: ``DocumentUniqueId``, None when absent or blank.
        managed_project_guid: ``ManagedProjectGUID``, None when absent or blank.
        vault_guid: ``VaultGUID``, None when absent or blank.
        project_name: ``ProjectName``, None when absent or blank.
        options: Every ``(key, value)`` of the section in file order.
        found_by: How the member file was found, or None when it was not
            checked.
    """

    section: str
    index: int
    line: int
    altium_visible: bool
    authored_path: str
    normalized_path: str
    path_form: PrjMbdPathForm
    resolved_path: Path | None
    exists: bool | None
    kind: PrjMbdMemberKind
    document_unique_id: str | None
    managed_project_guid: str | None
    vault_guid: str | None
    project_name: str | None
    options: tuple[tuple[str, str], ...]
    found_by: PrjMbdFileMatch | None = None


@dataclass(frozen=True)
class _DocumentSection:
    section: IniSection
    index: int
    hidden: _Hidden | None


def _identity(section: IniSection, key: str) -> str | None:
    value = section.value(key)
    if value is None:
        return None
    return value or None


def _member_kind(form: PrjMbdPathForm, normalized: str) -> PrjMbdMemberKind:
    if form is PrjMbdPathForm.EMPTY:
        return PrjMbdMemberKind.OTHER
    suffix = _logical_source_identity_key(member_path_suffix(normalized))
    return _KIND_BY_EXTENSION.get(suffix, PrjMbdMemberKind.OTHER)


def _resolve(
    form: PrjMbdPathForm, normalized: str, base_dir: Path | None
) -> tuple[Path | None, PrjMbdFileMatch | None]:
    # Like Altium's File.Exists the check is files-only, so a folder such as
    # ``.`` or ``..`` reads as missing.
    found = locate_authored(MemberPathForm(form.value), normalized, base_dir)
    if found is None:
        return None, None
    return found.path, found.match


def _authored_path(section: IniSection) -> str:
    entry = section.first(_DOCUMENT_PATH_KEY) or section.first_ignoring_case(
        _DOCUMENT_PATH_KEY
    )
    return "" if entry is None else entry.value


def _build_member(document: _DocumentSection, base_dir: Path | None) -> PrjMbdMember:
    section = document.section
    authored = _authored_path(section)
    normalized = normalize_member_path(authored)
    form = PrjMbdPathForm(normalized.form.value)
    resolved, found_by = _resolve(form, normalized.normalized, base_dir)
    return PrjMbdMember(
        section=section.name,
        index=document.index,
        line=section.line,
        altium_visible=document.hidden is None,
        authored_path=authored,
        normalized_path=normalized.normalized,
        path_form=form,
        resolved_path=resolved,
        exists=None if found_by is None else found_by in FOUND,
        kind=_member_kind(form, normalized.normalized),
        document_unique_id=_identity(section, "DocumentUniqueId"),
        managed_project_guid=_identity(section, "ManagedProjectGUID"),
        vault_guid=_identity(section, "VaultGUID"),
        project_name=_identity(section, "ProjectName"),
        options=section.options,
        found_by=found_by,
    )


# --- member-set selection -----------------------------------------------------


def _parse_index(digits: str) -> int | None:
    """``digits`` as an index, or None when it does not fit ``u32``."""
    significant = digits.lstrip("0")
    if len(significant) > _U32_MAX_DIGITS:
        return None
    value = int(significant or "0")
    return value if value <= _U32_MAX else None


def _name_hidden(prefix: str, digits: str, index: int) -> _Hidden | None:
    if prefix != _DOCUMENT_PREFIX:
        return _Hidden.SECTION_CASE
    if index == 0:
        return _Hidden.INDEX_ZERO
    if digits[0] == "0":
        return _Hidden.LEADING_ZERO
    return None


def _key_hidden(section: IniSection) -> _Hidden | None:
    if section.first(_DOCUMENT_PATH_KEY) is not None:
        return None
    if section.first_ignoring_case(_DOCUMENT_PATH_KEY) is not None:
        return _Hidden.KEY_CASE
    return _Hidden.KEY_MISSING


def _first_gap(indexes: set[int]) -> int:
    """Smallest ``n >= 1`` missing from ``indexes``: where Altium stops."""
    index = 1
    while index in indexes:
        index += 1
    return index


def _missing_runs(indexes: set[int]) -> list[tuple[int, int]]:
    """Inclusive runs of indexes missing between 1 and the highest present."""
    runs: list[tuple[int, int]] = []
    previous = 0
    for index in sorted(indexes):
        if index > previous + 1:
            runs.append((previous + 1, index - 1))
        previous = index
    return runs


@dataclass(frozen=True)
class _MemberSet:
    documents: tuple[_DocumentSection, ...]
    out_of_range: tuple[IniSection, ...]
    gaps: tuple[tuple[int, int], ...]


def _select_documents(sections: Iterable[IniSection]) -> _MemberSet:
    named: list[_DocumentSection] = []
    out_of_range: list[IniSection] = []
    for section in sections:
        match = _DOCUMENT_LIKE.fullmatch(section.name)
        if match is None:
            continue
        prefix, digits = match.groups()
        index = _parse_index(digits)
        if index is None:
            out_of_range.append(section)
            continue
        named.append(
            _DocumentSection(section, index, _name_hidden(prefix, digits, index))
        )
    canonical = {document.index for document in named if document.hidden is None}
    stop = _first_gap(canonical)
    documents = sorted(
        (_final_visibility(document, stop) for document in named),
        key=lambda document: (document.index, document.section.line),
    )
    return _MemberSet(
        tuple(documents), tuple(out_of_range), tuple(_missing_runs(canonical))
    )


def _final_visibility(document: _DocumentSection, stop: int) -> _DocumentSection:
    hidden = document.hidden
    if hidden is None and document.index > stop:
        hidden = _Hidden.AFTER_GAP
    if hidden is None:
        hidden = _key_hidden(document.section)
    if hidden is document.hidden:
        return document
    return _DocumentSection(document.section, document.index, hidden)


# --- diagnostics ---------------------------------------------------------------


def _gap_detail(first: int, last: int) -> str:
    if first == last:
        return f"{_DOCUMENT_PREFIX}{first}"
    return f"{_DOCUMENT_PREFIX}{first}..{_DOCUMENT_PREFIX}{last}"


class _Reporter:
    """Turns scan results and members into catalog diagnostics."""

    def __init__(self, document: str | None) -> None:
        self.diagnostics = MultiboardDiagnostics()
        self._document = document
        self._paths: dict[str, PrjMbdMember] = {}

    def emit(
        self,
        code: MultiboardDiagnosticCode,
        message: str,
        *,
        section: str | None = None,
        detail: str | None = None,
        severity: MultiboardDiagnosticSeverity | None = None,
    ) -> None:
        self.diagnostics.emit(
            code,
            message,
            severity=severity,
            document=self._document,
            section=section,
            detail=detail,
        )

    def encoding(self, encoding: str, data: bytes) -> None:
        # Without a byte order mark Altium reads the file in the ANSI code
        # page of its machine; bytes above 0x7F read as Windows-1252 here.
        if encoding == ANSI_ENCODING and any(byte > 0x7F for byte in data):
            self.emit(
                MultiboardDiagnosticCode.DECODE_FALLBACK,
                "text has no byte order mark and holds non-ASCII bytes; decoded "
                "in the ANSI code page as Windows-1252",
                detail=encoding,
            )

    def ini_issue(self, issue: IniIssue) -> None:
        code = _ISSUE_CODES[issue.kind]
        self.emit(
            code,
            f"{issue.kind.value.replace('_', ' ')} at line {issue.line}: {issue.text}",
            section=issue.section,
            detail=f"line {issue.line}",
            severity=_ISSUE_SEVERITIES.get(issue.kind),
        )

    def member_set(self, selected: _MemberSet) -> None:
        for first, last in selected.gaps:
            self.emit(
                MultiboardDiagnosticCode.MEMBER_INDEX_GAP,
                f"{_gap_detail(first, last)} missing from the member numbering; "
                f"Altium stops enumerating at the first gap",
                section=f"{_DOCUMENT_PREFIX}{first}",
                detail=_gap_detail(first, last),
            )
        for section in selected.out_of_range:
            self._not_visible(section.name, _Hidden.INDEX_OUT_OF_RANGE)
        for document in selected.documents:
            if document.hidden is not None:
                self._not_visible(document.section.name, document.hidden)

    def _not_visible(self, section: str, reason: _Hidden) -> None:
        self.emit(
            MultiboardDiagnosticCode.MEMBER_NOT_ALTIUM_VISIBLE,
            f"{section} is not enumerated by Altium ({reason.value})",
            section=section,
            detail=reason.value,
        )

    def member(self, member: PrjMbdMember) -> None:
        for check in _MEMBER_CHECKS:
            check(self, member)

    def singletons(self, members: tuple[PrjMbdMember, ...]) -> None:
        systems = [m for m in members if m.kind is PrjMbdMemberKind.SYSTEM_DESIGN]
        assemblies = [m for m in members if m.kind is PrjMbdMemberKind.ASSEMBLY]
        if not systems:
            self.emit(
                MultiboardDiagnosticCode.SYSTEM_DESIGN_MISSING,
                "project has no Altium-visible .MbsDoc system design member",
            )
        self._extras(MultiboardDiagnosticCode.SYSTEM_DESIGN_MULTIPLE, systems)
        self._extras(MultiboardDiagnosticCode.ASSEMBLY_MULTIPLE, assemblies)

    def _extras(
        self, code: MultiboardDiagnosticCode, members: list[PrjMbdMember]
    ) -> None:
        for extra in members[1:]:
            self.emit(
                code,
                f"additional {extra.kind.value} member {extra.authored_path!r}; "
                f"{members[0].section} is used",
                section=extra.section,
            )

    def check_empty(self, member: PrjMbdMember) -> None:
        if member.path_form is PrjMbdPathForm.EMPTY:
            self.emit(
                MultiboardDiagnosticCode.MEMBER_PATH_EMPTY,
                f"{member.section} has an empty DocumentPath",
                section=member.section,
            )

    def check_duplicate(self, member: PrjMbdMember) -> None:
        if not member.normalized_path:
            return
        key = _logical_source_identity_key(member.normalized_path)
        first = self._paths.setdefault(key, member)
        if first is not member:
            self.emit(
                MultiboardDiagnosticCode.MEMBER_PATH_DUPLICATE,
                f"{member.section} repeats the path of {first.section}: "
                f"{member.normalized_path}",
                section=member.section,
            )

    def check_absolute(self, member: PrjMbdMember) -> None:
        if member.path_form not in _ABSOLUTE_FORMS:
            return
        form = MemberPathForm(member.path_form.value)
        if windows_absolute_path(form, member.normalized_path) is None:
            how = "not resolved (Altium expands it natively; rule unknown)"
        else:
            how = "used as written"
        self.emit(
            MultiboardDiagnosticCode.MEMBER_PATH_ABSOLUTE,
            f"{member.section} path is {member.path_form.value} and is "
            f"{how}: {member.authored_path}",
            section=member.section,
        )

    def check_outside(self, member: PrjMbdMember) -> None:
        if member.path_form is PrjMbdPathForm.RELATIVE and climbs_above_base(
            member.normalized_path
        ):
            self.emit(
                MultiboardDiagnosticCode.MEMBER_PATH_OUTSIDE_PROJECT,
                f"{member.section} path climbs above the PrjMbd folder: "
                f"{member.normalized_path}",
                section=member.section,
            )

    def check_missing(self, member: PrjMbdMember) -> None:
        if member.found_by is not PrjMbdFileMatch.NOT_FOUND:
            return
        if member.resolved_path is None:
            self.emit(
                MultiboardDiagnosticCode.MEMBER_MISSING_ON_DISK,
                f"{member.section} is a Windows path and cannot exist on this "
                f"host: {member.authored_path}",
                section=member.section,
            )
            return
        self.emit(
            MultiboardDiagnosticCode.MEMBER_MISSING_ON_DISK,
            f"{member.section} is not an existing file: {member.normalized_path}",
            section=member.section,
        )

    def check_case(self, member: PrjMbdMember) -> None:
        if member.found_by is PrjMbdFileMatch.CASE_INSENSITIVE:
            self.emit(
                MultiboardDiagnosticCode.MEMBER_PATH_CASE_MISMATCH,
                f"{member.section} was found only by ignoring case: "
                f"{member.normalized_path} is {member.resolved_path}",
                section=member.section,
            )
        elif member.found_by is PrjMbdFileMatch.CASE_AMBIGUOUS:
            self.emit(
                MultiboardDiagnosticCode.MEMBER_PATH_CASE_AMBIGUOUS,
                f"{member.section} matches several files that differ only in "
                f"case and is not resolved: {member.normalized_path}",
                section=member.section,
            )

    def check_managed_guid(self, member: PrjMbdMember) -> None:
        if not _managed_board(member):
            return
        assert member.resolved_path is not None
        identity = read_design_identity(member.resolved_path)
        reason = (
            "unreadable" if identity is None else _managed_mismatch(member, identity)
        )
        if reason is None:
            return
        self.emit(
            MultiboardDiagnosticCode.MEMBER_MANAGED_GUID_MISMATCH,
            f"{member.section} child project does not carry ManagedProjectGUID "
            f"{member.managed_project_guid or ''} ({reason}); Altium would check the "
            f"project out of its vault instead, which this reader does not do",
            section=member.section,
        )

    def check_kind(self, member: PrjMbdMember) -> None:
        if member.kind is PrjMbdMemberKind.OTHER and (
            member.path_form is not PrjMbdPathForm.EMPTY
        ):
            self.emit(
                MultiboardDiagnosticCode.MEMBER_KIND_UNKNOWN,
                f"{member.section} has an unclassified member kind: "
                f"{member.normalized_path}",
                section=member.section,
            )


_MEMBER_CHECKS: tuple[Callable[[_Reporter, PrjMbdMember], None], ...] = (
    _Reporter.check_empty,
    _Reporter.check_duplicate,
    _Reporter.check_absolute,
    _Reporter.check_outside,
    _Reporter.check_missing,
    _Reporter.check_case,
    _Reporter.check_kind,
    _Reporter.check_managed_guid,
)


def _managed_board(member: PrjMbdMember) -> bool:
    """Whether Altium checks this member against its child ``[Design]``.

    Altium branches on the exact-case ``ManagedProjectGUID`` key being present
    (``ValueExists``), so an empty value still triggers the check.
    """
    return (
        member.altium_visible
        and member.kind is PrjMbdMemberKind.BOARD_PROJECT
        and any(key == "ManagedProjectGUID" for key, _ in member.options)
        and member.exists is True
        and member.resolved_path is not None
    )


def _managed_mismatch(member: PrjMbdMember, identity: DesignIdentity) -> str | None:
    """The key that fails Altium's required-project-file test, or None.

    The vault is compared only when the member names one; GUIDs are compared
    ignoring case.
    """
    key = _logical_source_identity_key
    vault = member.vault_guid
    if vault is not None and key(vault) != key(identity.vault_guid):
        return "vault_guid"
    managed = member.managed_project_guid or ""
    if key(managed) != key(identity.managed_project_guid):
        return "managed_project_guid"
    return None


def _visible_first(members: tuple[PrjMbdMember, ...]) -> tuple[PrjMbdMember, ...]:
    return tuple(sorted(members, key=lambda member: not member.altium_visible))


class AltiumPrjMbd:
    """Read-only multi-board project.

    ``members`` keeps every ``Document<n>``-like section in numeric order; the
    role properties consider only ``altium_visible`` members. Sections and
    keys are matched case-sensitively like Altium: a repeated section merges
    into the first, and the first value of a repeated key wins.
    """

    def __init__(
        self,
        *,
        design_options: tuple[tuple[str, str], ...],
        members: tuple[PrjMbdMember, ...],
        diagnostics: tuple[MultiboardDiagnostic, ...],
    ) -> None:
        self._design_options = design_options
        self._members = members
        self._diagnostics = diagnostics
        self._visible = tuple(member for member in members if member.altium_visible)
        self._by_path = _PathIndex(_visible_first(members))

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> Self:
        """Read a ``.PrjMbd`` file; members resolve against its folder.

        Raises:
            OSError: If the PrjMbd file itself cannot be read.
        """
        file_path = Path(os.path.abspath(path))
        data = file_path.read_bytes()
        return cls.from_bytes(data, base_dir=file_path.parent, document=file_path.name)

    @classmethod
    def from_bytes(
        cls,
        data: bytes,
        *,
        base_dir: str | os.PathLike[str] | None = None,
        document: str | None = None,
    ) -> Self:
        """Read PrjMbd bytes.

        Args:
            data: Raw file content.
            base_dir: PrjMbd folder for member resolution; without it no member
                is resolved or checked on disk and no child file is read.
            document: Name used as the ``document`` of each diagnostic.
        """
        reporter = _Reporter(document)
        folder = None if base_dir is None else Path(os.path.abspath(base_dir))
        text, encoding = decode_project_file(data)
        reporter.encoding(encoding, data)
        scan = scan_ini_text(text)
        for issue in scan.issues:
            reporter.ini_issue(issue)
        if scan.unreadable is not None:
            return cls._unreadable(reporter, scan)
        selected = _select_documents(scan.sections)
        reporter.member_set(selected)
        members = tuple(_build_member(item, folder) for item in selected.documents)
        visible = tuple(m for m in members if m.altium_visible)
        # Visible members are checked first so a hidden section that repeats a
        # visible path is the one reported as the duplicate.
        for member in _visible_first(members):
            reporter.member(member)
        reporter.singletons(visible)
        design = scan.section("Design")
        return cls(
            design_options=() if design is None else design.options,
            members=members,
            diagnostics=reporter.diagnostics.items,
        )

    @classmethod
    def _unreadable(cls, reporter: _Reporter, scan: IniScan) -> Self:
        """INIFileParser throws on a section header with an empty name, so
        Altium reads nothing from the project."""
        assert scan.unreadable is not None
        reporter.ini_issue(scan.unreadable)
        return cls(
            design_options=(), members=(), diagnostics=reporter.diagnostics.items
        )

    @property
    def design_options(self) -> tuple[tuple[str, str], ...]:
        """``[Design]`` ``(key, value)`` pairs in file order."""
        return self._design_options

    @property
    def members(self) -> tuple[PrjMbdMember, ...]:
        """All ``Document<n>``-like members in numeric order, visible or not."""
        return self._members

    @property
    def system_design_member(self) -> PrjMbdMember | None:
        """The first Altium-visible ``.MbsDoc`` member, or None."""
        return self._first_of(PrjMbdMemberKind.SYSTEM_DESIGN)

    @property
    def assembly_member(self) -> PrjMbdMember | None:
        """The first Altium-visible ``.MbaDoc`` member, or None."""
        return self._first_of(PrjMbdMemberKind.ASSEMBLY)

    @property
    def board_project_members(self) -> tuple[PrjMbdMember, ...]:
        """Altium-visible child ``.PrjPcb`` members in member order."""
        return tuple(
            member
            for member in self._visible
            if member.kind is PrjMbdMemberKind.BOARD_PROJECT
        )

    @property
    def diagnostics(self) -> tuple[MultiboardDiagnostic, ...]:
        """Read diagnostics in report order."""
        return self._diagnostics

    def member_for_path(self, path: str | os.PathLike[str]) -> PrjMbdMember | None:
        """Find a member by path, ignoring case and separator style.

        A relative ``path`` is relative to the PrjMbd folder and matches a
        relative member's normalized path. An absolute, UNC, or rooted
        ``path`` first matches a member authored in that same form, then any
        member's resolved host path. Altium-visible members win over
        hidden ones. The lookup is lexical and never touches the file system.
        """
        return self._by_path.get(os.fspath(path))

    def _first_of(self, kind: PrjMbdMemberKind) -> PrjMbdMember | None:
        return next((m for m in self._visible if m.kind is kind), None)


class _PathIndex:
    """Path lookup keeping authored forms apart from resolved host paths.

    Authored keys carry their path form, so a rooted ``\\x`` member never
    shares a slot with a relative member whose resolved host path is ``/x``.
    """

    def __init__(self, members: Iterable[PrjMbdMember]) -> None:
        self._authored: dict[tuple[PrjMbdPathForm, str], PrjMbdMember] = {}
        self._resolved: dict[str, PrjMbdMember] = {}
        for member in members:
            if member.normalized_path:
                key = _logical_source_identity_key(member.normalized_path)
                self._authored.setdefault((member.path_form, key), member)
            if member.resolved_path is not None:
                resolved = member_path_key(str(member.resolved_path))
                self._resolved.setdefault(resolved, member)

    def get(self, path: str) -> PrjMbdMember | None:
        query = normalize_member_path(path)
        form = PrjMbdPathForm(query.form.value)
        key = _logical_source_identity_key(query.normalized)
        found = self._authored.get((form, key))
        if found is None and form in _ABSOLUTE_FORMS:
            found = self._resolved.get(key)
        return found


__all__ = (
    "AltiumPrjMbd",
    "PrjMbdFileMatch",
    "PrjMbdMember",
    "PrjMbdMemberKind",
    "PrjMbdPathForm",
)
