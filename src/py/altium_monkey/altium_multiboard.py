"""Multi-board project facade and shared multi-board types (experimental).

``AltiumMultiboardProject`` reads a ``.PrjMbd`` and its system design
``.MbsDoc`` and resolves each module occurrence to a child board project
through the PrjMbd member set. Resolution is lexical first and never opens or
compiles a child project.

Multi-board reads are lenient: unknown variants, unknown fields, and version,
reference, or resolution problems are reported as ``MultiboardDiagnostic``
values instead of raising.

Typical usage::

    system = AltiumMultiboardProject.from_file("System.PrjMbd")
    for resolution in system.resolve_modules():
        if resolution.member is not None:
            print(resolution.module_ref.full_id, resolution.member.normalized_path)
        for diagnostic in resolution.diagnostics:
            print(diagnostic.code_text, diagnostic.message)
"""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
from typing import Self

from ._altium_multiboard_diagnostics import (
    MultiboardDiagnostic,
    MultiboardDiagnosticCode,
    MultiboardDiagnosticLedgerDiff,
    MultiboardDiagnosticLedgerEntry,
    MultiboardDiagnostics,
    MultiboardDiagnosticSeverity,
    compare_diagnostic_ledger,
)
from ._altium_multiboard_resolution import (
    MbsModuleResolution,
    MbsModuleResolutionEvidence,
    MbsModuleResolutionRule,
    MbsModuleResolutionStatus,
    ModuleMapping,
    resolve_module_sources,
)
from ._logical_source_identity import _logical_source_identity_key
from .altium_mbadoc import AltiumMbaDoc, MbaPart
from .altium_mbsdoc import AltiumMbsDoc, MbsObjectRef, MbsRefLike
from ._altium_multiboard_child_join import compile_child_project
from .altium_multiboard_netlist import MbsSystemNetlist, _build_system_netlist
from .altium_prjmbd import AltiumPrjMbd, PrjMbdMember


class AltiumMultiboardProject:
    """Read-only multi-board project: the PrjMbd and its system design.

    ``system_document`` is loaded from the first Altium-visible ``.MbsDoc``
    member when that member resolves to an existing file (a relative path, or
    a drive-absolute or UNC path on Windows); it is None otherwise, and the
    PrjMbd diagnostics say why.
    """

    def __init__(
        self,
        project: AltiumPrjMbd,
        system_document: AltiumMbsDoc | None,
        diagnostics: tuple[MultiboardDiagnostic, ...] = (),
        *,
        source_path: Path | None = None,
    ) -> None:
        self._project = project
        self._system_document = system_document
        self._diagnostics = diagnostics
        self._source_path = source_path

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> Self:
        """Read a ``.PrjMbd`` file and its system design member.

        Raises:
            OSError: If the PrjMbd file or its existing system design member
                cannot be read.
        """
        project = AltiumPrjMbd.from_file(path)
        member = project.system_design_member
        system = None
        if member is not None and member.exists and member.resolved_path:
            system = AltiumMbsDoc.from_file(member.resolved_path)
        name = os.path.basename(os.fspath(path))
        diagnostics = _cross_check(name, member, system)
        return cls(
            project, system, diagnostics, source_path=Path(os.path.abspath(path))
        )

    @property
    def source_path(self) -> Path | None:
        """Actual loaded PrjMbd path, absent for pathless constructed projects."""
        return self._source_path

    @property
    def project(self) -> AltiumPrjMbd:
        """The PrjMbd read model."""
        return self._project

    @property
    def system_document(self) -> AltiumMbsDoc | None:
        """The system design document, or None when it was not loaded."""
        return self._system_document

    @property
    def diagnostics(self) -> tuple[MultiboardDiagnostic, ...]:
        """Facade diagnostics (the PrjMbd and MbsDoc cross-check).

        The PrjMbd and MbsDoc keep their own read diagnostics; module
        resolution diagnostics are carried by each ``MbsModuleResolution``.
        """
        return self._diagnostics

    def resolve_modules(
        self, mapping: ModuleMapping | None = None
    ) -> tuple[MbsModuleResolution, ...]:
        """Resolve every module occurrence to a board-project member.

        Rules, in order: the ``sourceProject`` path names a board member
        (lexically, ignoring case; a relative path is relative to the MbsDoc
        folder, a drive-absolute or UNC path is used as written); the project name or ``sourceProject`` file stem matches one
        board member's file stem or ``ProjectName``; the caller ``mapping``
        maps the module full id, else its designator, to a member path
        (relative to the PrjMbd folder). A module without a source is
        ``not_applicable``. A GUID never resolves a module. Returns an empty
        tuple when no system document was loaded.
        """
        system = self._system_document
        member = self._project.system_design_member
        if system is None or member is None:
            return ()
        return resolve_module_sources(
            self._project,
            system.modules,
            member,
            mapping=mapping,
            document=_file_name(member),
        )

    def system_netlist(self) -> MbsSystemNetlist:
        """System nets across boards with every name they carry.

        Resolves the modules (``resolve_modules`` without a mapping), compiles
        each resolved child project once, joins every system pin to its
        compiled child pin, and groups pins into system nets. Returns an empty,
        incomplete netlist when no system document was loaded; its diagnostics
        are then the PrjMbd and facade diagnostics, which say why.
        """
        return _build_system_netlist(
            self._system_document,
            self.resolve_modules(),
            compile_child_project,
            missing=(*self._project.diagnostics, *self._diagnostics),
        )

    def open_assembly(self) -> AltiumMbaDoc | None:
        """Lazily open the first Altium-visible ``.MbaDoc`` member, or return None.

        This is opt-in and is never called during ``from_file``. When the
        ``PrjMbd`` assembly member carries a ``DocumentUniqueId``, it is
        cross-checked case-insensitively against ``docdata.json`` ``UniqueId``,
        appending a ``system_unique_id_mismatch`` warning diagnostic to the
        returned assembly on disagreement.
        """
        member = self._project.assembly_member
        if member is None or not member.exists or not member.resolved_path:
            return None
        assembly = AltiumMbaDoc.from_file(member.resolved_path)
        doc_name = (
            self._source_path.name
            if self._source_path is not None
            else _file_name(member)
        )
        mismatch = _cross_check_assembly(doc_name, member, assembly)
        if not mismatch:
            return assembly
        return assembly._with_extra_diagnostics(mismatch)

    def assembly_part_for_module(
        self,
        module_ref: MbsRefLike,
        assembly: AltiumMbaDoc | None = None,
    ) -> MbaPart | None:
        """Return the ``MbaPart`` matching a logical module full id, or None.

        Pass an already opened ``assembly`` to avoid re-reading the ``.MbaDoc``
        from disk on repeated lookups.
        """
        doc = assembly if assembly is not None else self.open_assembly()
        if doc is None:
            return None
        target = (
            module_ref.full_id if isinstance(module_ref, MbsObjectRef) else module_ref
        )
        exact = doc.part_by_source_uid(target)
        if exact is not None:
            return exact
        folded = _logical_source_identity_key(target)
        for part in doc.parts:
            if (
                part.source_uid is not None
                and _logical_source_identity_key(part.source_uid) == folded
            ):
                return part
        return None


def _file_name(member: PrjMbdMember) -> str:
    return PureWindowsPath(member.authored_path).name


def _cross_check(
    document: str,
    member: PrjMbdMember | None,
    system: AltiumMbsDoc | None,
) -> tuple[MultiboardDiagnostic, ...]:
    """``system_unique_id_mismatch`` when the two identities disagree.

    GUID text is compared ignoring case under the shared identity key
    (scalar-wise lowercase, no full case folding). Nothing is reported when the PrjMbd
    carries no ``DocumentUniqueId`` or no system document was loaded.
    """
    if system is None or member is None or member.document_unique_id is None:
        return ()
    expected = member.document_unique_id
    actual = system.unique_id
    if actual is not None and _logical_source_identity_key(
        expected
    ) == _logical_source_identity_key(actual):
        return ()
    return (
        MultiboardDiagnostic.create(
            MultiboardDiagnosticCode.SYSTEM_UNIQUE_ID_MISMATCH,
            f"{member.section} DocumentUniqueId {expected} differs from the "
            f"MbsDoc uniqueId {actual}",
            document=document,
            section=member.section,
        ),
    )


def _cross_check_assembly(
    document: str,
    member: PrjMbdMember,
    assembly: AltiumMbaDoc,
) -> tuple[MultiboardDiagnostic, ...]:
    """``system_unique_id_mismatch`` when PrjMbd and MbaDoc identities disagree."""
    if member.document_unique_id is None:
        return ()
    expected = member.document_unique_id
    actual = assembly.document_unique_id
    if actual is not None and _logical_source_identity_key(
        expected
    ) == _logical_source_identity_key(actual):
        return ()
    return (
        MultiboardDiagnostic.create(
            MultiboardDiagnosticCode.SYSTEM_UNIQUE_ID_MISMATCH,
            f"{member.section} DocumentUniqueId {expected} differs from the "
            f"MbaDoc docdata UniqueId {actual}",
            document=document,
            section=member.section,
        ),
    )


__all__ = (
    "AltiumMultiboardProject",
    "MbsModuleResolution",
    "MbsModuleResolutionEvidence",
    "MbsModuleResolutionRule",
    "MbsModuleResolutionStatus",
    "ModuleMapping",
    "MultiboardDiagnostic",
    "MultiboardDiagnosticCode",
    "MultiboardDiagnosticLedgerDiff",
    "MultiboardDiagnosticLedgerEntry",
    "MultiboardDiagnosticSeverity",
    "MultiboardDiagnostics",
    "compare_diagnostic_ledger",
)
