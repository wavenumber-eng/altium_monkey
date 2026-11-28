"""Module-to-child-project resolution through the PrjMbd member set.

Resolution is lexical first and never opens or compiles a child project. The
only file-system access is one existence check each for a module source that
names no member and for a module board file rebased onto its child folder. A
relative source is checked against the MbsDoc folder and a drive-absolute or
UNC source as written, like Altium; rooted and drive-relative sources are
compared lexically only.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from ._altium_multiboard_diagnostics import (
    MultiboardDiagnostic,
    MultiboardDiagnosticCode,
)
from ._altium_multiboard_files import (
    FileLookup,
    PrjMbdFileMatch,
    locate,
    locate_authored,
)
from ._altium_multiboard_paths import (
    member_path_suffix,
    normalize_member_path,
    resolve_relative_member,
)
from ._logical_source_identity import _logical_source_identity_key
from ._altium_mbsdoc_graph import MbsExternalSource, MbsModule, MbsObjectRef
from .altium_prjmbd import (
    AltiumPrjMbd,
    PrjMbdMember,
    PrjMbdMemberKind,
    PrjMbdPathForm,
)

_BOARD_PROJECT_SUFFIX = ".prjpcb"

type ModuleMapping = Mapping[str, str | os.PathLike[str]]
"""Caller mapping from a module full id or designator to a member path."""


class MbsModuleResolutionStatus(StrEnum):
    """Outcome of resolving one module occurrence to a child project."""

    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    AMBIGUOUS = "ambiguous"
    NOT_APPLICABLE = "not_applicable"


class MbsModuleResolutionRule(StrEnum):
    """Rule that decided a module resolution."""

    MEMBER_PATH = "member_path"
    PROJECT_NAME_STEM = "project_name_stem"
    EXPLICIT_MAPPING = "explicit_mapping"
    SOURCE_EMPTY = "source_empty"
    UNMATCHED = "unmatched"


@dataclass(frozen=True)
class MbsModuleResolutionEvidence:
    """What the resolver compared and found for one module.

    Attributes:
        source_path: ``sourceProject`` normalized; a relative source is
            recomposed in the PrjMbd folder frame (relative to the PrjMbd
            folder, or absolute when the system design member is absolute),
            else it keeps its absolute, UNC, or rooted form. None when no
            source path is stored.
        source_path_form: Lexical form of the authored ``sourceProject``.
        source_member: The member ``source_path`` names, of any kind, or None.
        source_on_disk: Whether a source that names no member is an
            existing file; None when not checked (a member, a rooted or
            drive-relative path, or no folder to resolve against).
        name_keys: Case-folded project-name keys taken from the module.
        name_candidates: Board members matched by the project-name stem rule.
        guid_candidates: Board members whose ``ManagedProjectGUID`` equals the
            module ``projectGuid``; recorded only for an unresolved module.
            A GUID never resolves a module.
        mapping_key: The caller mapping key that applied, if any.
        mapping_target: The caller mapping value that applied, if any.
        board_file_path: ``boardFileName`` rebased onto the resolved child
            folder, relative to the PrjMbd folder; None when not checked.
        board_file_in_project: Whether ``boardFileName`` lies inside the
            authored source project folder; None when not checked.
        board_file_exists: Whether the rebased board file exists; None when
            not checked.
        source_found_by: How the source in ``source_on_disk`` was found.
        board_file_found_by: How the board file in ``board_file_exists`` was
            found.
    """

    source_path: str | None = None
    source_path_form: PrjMbdPathForm | None = None
    source_member: PrjMbdMember | None = None
    source_on_disk: bool | None = None
    name_keys: tuple[str, ...] = ()
    name_candidates: tuple[PrjMbdMember, ...] = ()
    guid_candidates: tuple[PrjMbdMember, ...] = ()
    mapping_key: str | None = None
    mapping_target: str | None = None
    board_file_path: str | None = None
    board_file_in_project: bool | None = None
    board_file_exists: bool | None = None
    source_found_by: PrjMbdFileMatch | None = None
    board_file_found_by: PrjMbdFileMatch | None = None


@dataclass(frozen=True)
class MbsModuleResolution:
    """Resolution of one module occurrence to a PrjMbd board-project member.

    Attributes:
        module_ref: The module occurrence.
        status: Resolution outcome.
        rule: Rule that decided the outcome.
        member: The resolved member, or None unless ``status`` is resolved.
        authored_source: ``sourceProject`` exactly as stored, or None.
        evidence: What was compared and found.
        diagnostics: Resolution diagnostics for this module in report order.
    """

    module_ref: MbsObjectRef
    status: MbsModuleResolutionStatus
    rule: MbsModuleResolutionRule
    member: PrjMbdMember | None
    authored_source: str | None
    evidence: MbsModuleResolutionEvidence
    diagnostics: tuple[MultiboardDiagnostic, ...] = field(default=())


# --- lexical helpers ------------------------------------------------------------


def _key(text: str) -> str:
    return _logical_source_identity_key(text)


def _parent(normalized: str) -> str:
    return normalized.rpartition("/")[0]


def _final_name(normalized: str) -> str:
    return normalized.rpartition("/")[2]


def _project_stem(name: str) -> str:
    """``name`` without a trailing board-project extension."""
    suffix = member_path_suffix(name)
    if _key(suffix) == _BOARD_PROJECT_SUFFIX:
        return name[: -len(suffix)]
    return name


def _in_prjmbd_frame(mbs_folder: str, authored: str) -> tuple[str, PrjMbdPathForm]:
    """Normalize an MbsDoc-relative path into the PrjMbd folder frame."""
    normalized = normalize_member_path(authored)
    form = PrjMbdPathForm(normalized.form.value)
    if form is not PrjMbdPathForm.RELATIVE or not mbs_folder:
        return normalized.normalized, form
    joined = normalize_member_path(f"{mbs_folder}/{normalized.normalized}")
    return joined.normalized, form


def _is_board(member: PrjMbdMember | None) -> bool:
    return (
        member is not None
        and member.altium_visible
        and member.kind is PrjMbdMemberKind.BOARD_PROJECT
    )


def _member_name_keys(member: PrjMbdMember) -> frozenset[str]:
    names = [_project_stem(_final_name(member.normalized_path))]
    if member.project_name:
        names.append(_project_stem(member.project_name))
    return frozenset(_key(name) for name in names if name)


def _module_name_keys(source: MbsExternalSource) -> tuple[str, ...]:
    names: list[str] = []
    if source.project_name:
        names.append(_project_stem(source.project_name))
    if source.source_project:
        final = _final_name(normalize_member_path(source.source_project).normalized)
        names.append(_project_stem(final))
    keys: list[str] = []
    for name in names:
        key = _key(name)
        if key and key not in keys:
            keys.append(key)
    return tuple(keys)


def _effective_source(source: MbsExternalSource) -> MbsExternalSource:
    """``source`` with a whitespace-only ``sourceProject`` read as absent.

    A blank path names nothing, so it neither resolves, nor marks a
    resolution stale, nor frames the board-file check.
    """
    if source.source_project is None or source.source_project.strip():
        return source
    return replace(source, source_project=None)


# --- resolver ---------------------------------------------------------------------


@dataclass(frozen=True)
class _Frame:
    """The member set and the MbsDoc location that module paths start from."""

    project: AltiumPrjMbd
    boards: tuple[PrjMbdMember, ...]
    mbs_folder: str
    mbs_host_folder: Path | None
    document: str | None


@dataclass
class _Outcome:
    """Mutable resolution state of one module, frozen into the result."""

    status: MbsModuleResolutionStatus = MbsModuleResolutionStatus.UNRESOLVED
    rule: MbsModuleResolutionRule = MbsModuleResolutionRule.UNMATCHED
    member: PrjMbdMember | None = None
    evidence: MbsModuleResolutionEvidence = field(
        default_factory=MbsModuleResolutionEvidence
    )
    diagnostics: list[MultiboardDiagnostic] = field(default_factory=list)

    def resolve(self, rule: MbsModuleResolutionRule, member: PrjMbdMember) -> None:
        self.status = MbsModuleResolutionStatus.RESOLVED
        self.rule = rule
        self.member = member


class _Resolver:
    def __init__(self, frame: _Frame, mapping: ModuleMapping | None) -> None:
        self._frame = frame
        self._mapping = mapping or {}

    def resolve(self, module: MbsModule) -> MbsModuleResolution:
        source = module.source
        effective = None if source is None else _effective_source(source)
        outcome = _Outcome()
        if effective is None or effective.is_empty:
            self._not_applicable(module, outcome)
        else:
            self._resolve_source(module, effective, outcome)
        return MbsModuleResolution(
            module_ref=module.ref,
            status=outcome.status,
            rule=outcome.rule,
            member=outcome.member,
            authored_source=None if source is None else source.source_project,
            evidence=outcome.evidence,
            diagnostics=tuple(outcome.diagnostics),
        )

    def _not_applicable(self, module: MbsModule, outcome: _Outcome) -> None:
        outcome.status = MbsModuleResolutionStatus.NOT_APPLICABLE
        outcome.rule = MbsModuleResolutionRule.SOURCE_EMPTY
        self._emit(
            outcome,
            module,
            MultiboardDiagnosticCode.MODULE_SOURCE_EMPTY,
            "module has no child project source; nothing to resolve",
        )

    def _resolve_source(
        self, module: MbsModule, source: MbsExternalSource, outcome: _Outcome
    ) -> None:
        self._match_member_path(source, outcome)
        if outcome.status is not MbsModuleResolutionStatus.RESOLVED:
            self._probe_source(source, outcome)
            self._match_name(source, outcome)
        if outcome.status is not MbsModuleResolutionStatus.RESOLVED:
            self._match_mapping(module, outcome)
        if outcome.status is MbsModuleResolutionStatus.RESOLVED:
            self._check_resolved(module, source, outcome)
        else:
            self._report_failure(module, source, outcome)

    # rule a: the source path names a board member of the PrjMbd.
    def _match_member_path(self, source: MbsExternalSource, outcome: _Outcome) -> None:
        if not source.source_project:
            return
        path, form = _in_prjmbd_frame(self._frame.mbs_folder, source.source_project)
        if form is PrjMbdPathForm.EMPTY:
            return
        member = self._frame.project.member_for_path(path)
        outcome.evidence = replace(
            outcome.evidence,
            source_path=path,
            source_path_form=form,
            source_member=member,
        )
        if member is not None and _is_board(member):
            outcome.resolve(MbsModuleResolutionRule.MEMBER_PATH, member)

    # rule b: record whether a non-member source exists; never resolve.
    def _probe_source(self, source: MbsExternalSource, outcome: _Outcome) -> None:
        evidence = outcome.evidence
        if evidence.source_member is not None or not source.source_project:
            return
        authored = normalize_member_path(source.source_project)
        found = locate_authored(
            authored.form, authored.normalized, self._frame.mbs_host_folder
        )
        if found is None:
            return
        outcome.evidence = replace(
            evidence, source_on_disk=found.exists, source_found_by=found.match
        )

    # rule c: the project-name stem matches one board member.
    def _match_name(self, source: MbsExternalSource, outcome: _Outcome) -> None:
        keys = _module_name_keys(source)
        wanted = frozenset(keys)
        candidates = tuple(
            member
            for member in self._frame.boards
            if wanted & _member_name_keys(member)
        )
        outcome.evidence = replace(
            outcome.evidence, name_keys=keys, name_candidates=candidates
        )
        if len(candidates) == 1:
            outcome.resolve(MbsModuleResolutionRule.PROJECT_NAME_STEM, candidates[0])
        elif len(candidates) > 1:
            outcome.status = MbsModuleResolutionStatus.AMBIGUOUS
            outcome.rule = MbsModuleResolutionRule.PROJECT_NAME_STEM

    # rule d: the caller maps the module full id or designator to a member.
    def _match_mapping(self, module: MbsModule, outcome: _Outcome) -> None:
        for key in (module.ref.full_id, module.designator):
            if key is None or key not in self._mapping:
                continue
            target = os.fspath(self._mapping[key])
            outcome.evidence = replace(
                outcome.evidence, mapping_key=key, mapping_target=target
            )
            member = self._frame.project.member_for_path(target)
            if member is not None and _is_board(member):
                outcome.resolve(MbsModuleResolutionRule.EXPLICIT_MAPPING, member)
            return

    def _check_resolved(
        self, module: MbsModule, source: MbsExternalSource, outcome: _Outcome
    ) -> None:
        if (
            outcome.rule is not MbsModuleResolutionRule.MEMBER_PATH
            and source.source_project
        ):
            self._emit(
                outcome,
                module,
                MultiboardDiagnosticCode.MODULE_SOURCE_STALE,
                f"sourceProject is not a member; resolved by {outcome.rule.value} "
                f"to {_section(outcome.member)}",
                detail=source.source_project,
            )
        if source.board_file_name:
            self._check_board(module, source, outcome)

    # check h: the board file belongs to the resolved child folder and exists.
    def _check_board(
        self, module: MbsModule, source: MbsExternalSource, outcome: _Outcome
    ) -> None:
        member = outcome.member
        assert member is not None and source.board_file_name is not None
        board = _in_prjmbd_frame(self._frame.mbs_folder, source.board_file_name)
        relative = _inside(board, self._authored_project_folder(source, member))
        if relative is None:
            outcome.evidence = replace(outcome.evidence, board_file_in_project=False)
            self._board_mismatch(outcome, module, source, "outside_project_folder")
            return
        found = _rebased_file(member, relative)
        exists = None if found is None else found.exists
        outcome.evidence = replace(
            outcome.evidence,
            board_file_path=_join(_parent(member.normalized_path), relative),
            board_file_in_project=True,
            board_file_exists=exists,
            board_file_found_by=None if found is None else found.match,
        )
        if exists is False:
            self._board_mismatch(outcome, module, source, "missing")

    def _authored_project_folder(
        self, source: MbsExternalSource, member: PrjMbdMember
    ) -> tuple[str, PrjMbdPathForm]:
        if source.source_project:
            path, form = _in_prjmbd_frame(self._frame.mbs_folder, source.source_project)
            return _parent(path), form
        return _parent(member.normalized_path), member.path_form

    def _board_mismatch(
        self,
        outcome: _Outcome,
        module: MbsModule,
        source: MbsExternalSource,
        reason: str,
    ) -> None:
        self._emit(
            outcome,
            module,
            MultiboardDiagnosticCode.BOARD_FILE_MISMATCH,
            f"boardFileName {source.board_file_name!r} does not match the child "
            f"project folder of {_section(outcome.member)} ({reason})",
            detail=reason,
        )

    def _report_failure(
        self, module: MbsModule, source: MbsExternalSource, outcome: _Outcome
    ) -> None:
        if outcome.status is MbsModuleResolutionStatus.AMBIGUOUS:
            sections = ", ".join(m.section for m in outcome.evidence.name_candidates)
            self._emit(
                outcome,
                module,
                MultiboardDiagnosticCode.MODULE_SOURCE_AMBIGUOUS,
                f"project-name stem matches several board members: {sections}",
                detail=sections,
            )
            return
        self._report_guid(module, source, outcome)
        self._emit(
            outcome,
            module,
            MultiboardDiagnosticCode.MODULE_SOURCE_UNRESOLVED,
            "module source matches no board-project member",
            detail=source.source_project or source.project_name,
        )

    # rule e: a GUID match is reported as evidence and never resolves a module.
    def _report_guid(
        self, module: MbsModule, source: MbsExternalSource, outcome: _Outcome
    ) -> None:
        if not source.project_guid:
            return
        wanted = _key(source.project_guid)
        candidates = tuple(
            member
            for member in self._frame.boards
            if member.managed_project_guid is not None
            and _key(member.managed_project_guid) == wanted
        )
        if not candidates:
            return
        outcome.evidence = replace(outcome.evidence, guid_candidates=candidates)
        self._emit(
            outcome,
            module,
            MultiboardDiagnosticCode.MODULE_SOURCE_GUID_UNPROVEN,
            "only a GUID links this module to "
            f"{', '.join(m.section for m in candidates)}; GUID resolution is "
            "not proven and is not used",
            detail=source.project_guid,
        )

    def _emit(
        self,
        outcome: _Outcome,
        module: MbsModule,
        code: MultiboardDiagnosticCode,
        message: str,
        *,
        detail: str | None = None,
    ) -> None:
        outcome.diagnostics.append(
            MultiboardDiagnostic.create(
                code,
                message,
                document=self._frame.document,
                module_ref=module.ref.full_id,
                detail=detail,
            )
        )


def _section(member: PrjMbdMember | None) -> str:
    return "?" if member is None else member.section


def _join(folder: str, relative: str) -> str:
    return normalize_member_path(
        f"{folder}/{relative}" if folder else relative
    ).normalized


def _inside(
    path: tuple[str, PrjMbdPathForm], folder: tuple[str, PrjMbdPathForm]
) -> str | None:
    """``path`` relative to ``folder`` when it lies below it, ignoring case."""
    (text, form), (base, base_form) = path, folder
    parts = text.split("/")
    base_parts = base.split("/") if base else []
    if form is not base_form or len(parts) <= len(base_parts):
        return None
    head = parts[: len(base_parts)]
    if any(_key(a) != _key(b) for a, b in zip(head, base_parts, strict=True)):
        return None
    rest = parts[len(base_parts) :]
    return None if rest[0] == ".." else "/".join(rest)


def _rebased_file(member: PrjMbdMember, relative: str) -> FileLookup | None:
    if member.resolved_path is None:
        return None
    return locate(resolve_relative_member(member.resolved_path.parent, relative))


def _mbs_folder(system_member: PrjMbdMember) -> str:
    """MbsDoc folder in the PrjMbd frame, or '' when it has no location.

    A relative system member frames relative module paths relative to the
    PrjMbd folder; a resolved drive-absolute or UNC member frames them
    absolutely, as Altium combines them with the MbsDoc folder.
    """
    relative = system_member.path_form is PrjMbdPathForm.RELATIVE
    if relative or system_member.resolved_path is not None:
        return _parent(system_member.normalized_path)
    return ""


def resolve_module_sources(
    project: AltiumPrjMbd,
    modules: Iterable[MbsModule],
    system_member: PrjMbdMember,
    *,
    mapping: ModuleMapping | None = None,
    document: str | None = None,
) -> tuple[MbsModuleResolution, ...]:
    """Resolve every module against the PrjMbd board-project members."""
    resolved = system_member.resolved_path
    frame = _Frame(
        project=project,
        boards=project.board_project_members,
        mbs_folder=_mbs_folder(system_member),
        mbs_host_folder=None if resolved is None else resolved.parent,
        document=document,
    )
    resolver = _Resolver(frame, mapping)
    return tuple(resolver.resolve(module) for module in modules)
