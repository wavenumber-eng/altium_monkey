"""Multi-board diagnostic catalog, collector, and ledger comparison.

The public names are re-exported by ``altium_multiboard``; the readers import
them from here so the facade module can import the readers without a cycle.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Self

from msgspec import UNSET, UnsetType

from .multiboard_contracts.generated import (
    MultiboardDiagnostic as MultiboardDiagnosticDto,
)


class MultiboardDiagnosticSeverity(StrEnum):
    """Severity of a multi-board diagnostic, in increasing order."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    FATAL = "fatal"


_I = MultiboardDiagnosticSeverity.INFO
_W = MultiboardDiagnosticSeverity.WARNING
_E = MultiboardDiagnosticSeverity.ERROR
_F = MultiboardDiagnosticSeverity.FATAL


class MultiboardDiagnosticCode(StrEnum):
    """Catalog of multi-board diagnostic codes.

    ``default_severity`` is None for codes whose severity depends on context;
    the reporter must then pass one of ``allowed_severities``.
    """

    # PrjMbd
    DECODE_FALLBACK = "decode_fallback"
    INI_MALFORMED_LINE = "ini_malformed_line"
    INI_DUPLICATE_SECTION = "ini_duplicate_section"
    INI_DUPLICATE_KEY = "ini_duplicate_key"
    MEMBER_INDEX_GAP = "member_index_gap"
    MEMBER_PATH_EMPTY = "member_path_empty"
    MEMBER_PATH_DUPLICATE = "member_path_duplicate"
    MEMBER_PATH_ABSOLUTE = "member_path_absolute"
    MEMBER_MISSING_ON_DISK = "member_missing_on_disk"
    MEMBER_KIND_UNKNOWN = "member_kind_unknown"
    SYSTEM_DESIGN_MISSING = "system_design_missing"
    SYSTEM_DESIGN_MULTIPLE = "system_design_multiple"
    ASSEMBLY_MULTIPLE = "assembly_multiple"
    SYSTEM_UNIQUE_ID_MISMATCH = "system_unique_id_mismatch"
    MEMBER_NOT_ALTIUM_VISIBLE = "member_not_altium_visible"
    MEMBER_PATH_OUTSIDE_PROJECT = "member_path_outside_project"
    MEMBER_PATH_CASE_MISMATCH = "member_path_case_mismatch"
    MEMBER_PATH_CASE_AMBIGUOUS = "member_path_case_ambiguous"
    MEMBER_MANAGED_GUID_MISMATCH = "member_managed_guid_mismatch"
    # Container
    CONTAINER_NOT_ZIP = "container_not_zip"
    CONTAINER_MEMBER_MISSING = "container_member_missing"
    CONTAINER_MEMBER_DUPLICATE = "container_member_duplicate"
    CONTAINER_MEMBER_UNKNOWN = "container_member_unknown"
    JSON_MALFORMED = "json_malformed"
    VERSION_MISSING = "version_missing"
    VERSION_UNSUPPORTED = "version_unsupported"
    V2_CONTENT_IN_V1 = "v2_content_in_v1"
    CONTAINER_MEMBER_UNREADABLE = "container_member_unreadable"
    CONTAINER_MEMBER_NOT_AT_ROOT = "container_member_not_at_root"
    # Logical
    UNKNOWN_TYPE = "unknown_type"
    UNKNOWN_FIELD = "unknown_field"
    MISSING_REQUIRED_FIELD = "missing_required_field"
    FIELD_TYPE_MISMATCH = "field_type_mismatch"
    ID_COLLISION_SAME_KIND = "id_collision_same_kind"
    ID_SHARED_ACROSS_KINDS = "id_shared_across_kinds"
    DANGLING_REFERENCE = "dangling_reference"
    PIN_MAPPED_TO_MULTIPLE_ENTRIES = "pin_mapped_to_multiple_entries"
    PIN_PAIR_SIDE_MISMATCH = "pin_pair_side_mismatch"
    UNIQUE_ID_MISSING = "unique_id_missing"
    ID_COLLISION_CROSS_KIND = "id_collision_cross_kind"
    # Resolution
    MODULE_SOURCE_EMPTY = "module_source_empty"
    MODULE_SOURCE_STALE = "module_source_stale"
    MODULE_SOURCE_AMBIGUOUS = "module_source_ambiguous"
    MODULE_SOURCE_UNRESOLVED = "module_source_unresolved"
    MODULE_SOURCE_GUID_UNPROVEN = "module_source_guid_unproven"
    BOARD_FILE_MISMATCH = "board_file_mismatch"
    # System connectivity
    CHILD_COMPILE_FAILED = "child_compile_failed"
    CHILD_JOIN_UNRESOLVED = "child_join_unresolved"
    CHILD_CONNECTOR_UNMARKED = "child_connector_unmarked"
    CHILD_NET_NAME_CHANGED = "child_net_name_changed"
    HARNESS_NAME_CYCLE = "harness_name_cycle"

    @property
    def default_severity(self) -> MultiboardDiagnosticSeverity | None:
        """Catalog severity, or None when the reporter must choose it."""
        allowed = _ALLOWED_SEVERITIES[self]
        return allowed[0] if len(allowed) == 1 else None

    @property
    def allowed_severities(self) -> tuple[MultiboardDiagnosticSeverity, ...]:
        """Severities this code may carry, most severe first."""
        return _ALLOWED_SEVERITIES[self]

    @classmethod
    def parse(cls, code: str) -> MultiboardDiagnosticCode | str:
        """Return the catalog member for ``code``, or ``code`` when unknown."""
        try:
            return cls(code)
        except ValueError:
            return code


_C = MultiboardDiagnosticCode

# One entry per code; two entries mark a context-dependent severity.
_ALLOWED_SEVERITIES: dict[
    MultiboardDiagnosticCode, tuple[MultiboardDiagnosticSeverity, ...]
] = {
    _C.DECODE_FALLBACK: (_W,),
    # Warning for a skipped line; fatal for a header whose name is empty.
    _C.INI_MALFORMED_LINE: (_F, _W),
    _C.INI_DUPLICATE_SECTION: (_W,),
    _C.INI_DUPLICATE_KEY: (_W,),
    _C.MEMBER_INDEX_GAP: (_W,),
    _C.MEMBER_PATH_EMPTY: (_W,),
    _C.MEMBER_PATH_DUPLICATE: (_W,),
    _C.MEMBER_PATH_ABSOLUTE: (_I,),
    _C.MEMBER_MISSING_ON_DISK: (_W,),
    _C.MEMBER_KIND_UNKNOWN: (_I,),
    _C.SYSTEM_DESIGN_MISSING: (_E,),
    _C.SYSTEM_DESIGN_MULTIPLE: (_E,),
    _C.ASSEMBLY_MULTIPLE: (_E,),
    _C.SYSTEM_UNIQUE_ID_MISMATCH: (_W,),
    _C.MEMBER_NOT_ALTIUM_VISIBLE: (_W,),
    _C.MEMBER_PATH_OUTSIDE_PROJECT: (_I,),
    _C.MEMBER_PATH_CASE_MISMATCH: (_W,),
    _C.MEMBER_PATH_CASE_AMBIGUOUS: (_W,),
    _C.MEMBER_MANAGED_GUID_MISMATCH: (_W,),
    _C.CONTAINER_NOT_ZIP: (_F,),
    # Fatal for logical.json, warning for any other expected member.
    _C.CONTAINER_MEMBER_MISSING: (_F, _W),
    _C.CONTAINER_MEMBER_DUPLICATE: (_W,),
    _C.CONTAINER_MEMBER_UNKNOWN: (_I,),
    _C.JSON_MALFORMED: (_F, _E),
    _C.VERSION_MISSING: (_W,),
    _C.VERSION_UNSUPPORTED: (_E,),
    _C.V2_CONTENT_IN_V1: (_W,),
    # Fatal for logical.json, warning for any other member.
    _C.CONTAINER_MEMBER_UNREADABLE: (_F, _W),
    _C.CONTAINER_MEMBER_NOT_AT_ROOT: (_W,),
    # Error (and connectivity incomplete) when the element is topology-bearing.
    _C.UNKNOWN_TYPE: (_E, _W),
    _C.UNKNOWN_FIELD: (_I,),
    _C.MISSING_REQUIRED_FIELD: (_E,),
    _C.FIELD_TYPE_MISMATCH: (_E,),
    _C.ID_COLLISION_SAME_KIND: (_E,),
    _C.ID_SHARED_ACROSS_KINDS: (_I,),
    _C.DANGLING_REFERENCE: (_E,),
    _C.PIN_MAPPED_TO_MULTIPLE_ENTRIES: (_W,),
    _C.PIN_PAIR_SIDE_MISMATCH: (_W,),
    _C.UNIQUE_ID_MISSING: (_W,),
    # Two kinds other than a pin pair share an id; Altium refuses the file.
    _C.ID_COLLISION_CROSS_KIND: (_E,),
    _C.MODULE_SOURCE_EMPTY: (_I,),
    _C.MODULE_SOURCE_STALE: (_W,),
    _C.MODULE_SOURCE_AMBIGUOUS: (_E,),
    _C.MODULE_SOURCE_UNRESOLVED: (_E,),
    _C.MODULE_SOURCE_GUID_UNPROVEN: (_I,),
    _C.BOARD_FILE_MISMATCH: (_I,),
    _C.CHILD_COMPILE_FAILED: (_E,),
    _C.CHILD_JOIN_UNRESOLVED: (_W,),
    _C.CHILD_CONNECTOR_UNMARKED: (_W,),
    _C.CHILD_NET_NAME_CHANGED: (_W,),
    _C.HARNESS_NAME_CYCLE: (_E,),
}


def _resolve_severity(
    code: MultiboardDiagnosticCode,
    severity: MultiboardDiagnosticSeverity | None,
) -> MultiboardDiagnosticSeverity:
    allowed = code.allowed_severities
    if severity is None:
        if len(allowed) != 1:
            raise ValueError(f"{code.value} needs an explicit severity")
        return allowed[0]
    if severity not in allowed:
        raise ValueError(f"{code.value} cannot have severity {severity.value}")
    return severity


from ._generated_codecs import unset_to_none as _unset_to_none


def _none_to_unset(value: str | None) -> str | UnsetType:
    return UNSET if value is None else value


@dataclass(frozen=True)
class MultiboardDiagnostic:
    """One multi-board diagnostic.

    Attributes:
        code: Catalog code, or the raw code string when a producer reported a
            code outside ``MultiboardDiagnosticCode``.
        severity: Diagnostic severity.
        message: Human-readable description.
        document: Case-relative POSIX path of the document, if any.
        section: Model or file section, for example an INI section name.
        module_ref: Full id of the module occurrence, if any.
        element_id: Full id of the element inside the document, if any.
        detail: Free-form detail, for example an unknown ``$type`` value.
    """

    code: MultiboardDiagnosticCode | str
    severity: MultiboardDiagnosticSeverity
    message: str
    document: str | None = None
    section: str | None = None
    module_ref: str | None = None
    element_id: str | None = None
    detail: str | None = None

    @classmethod
    def create(
        cls,
        code: MultiboardDiagnosticCode,
        message: str,
        *,
        severity: MultiboardDiagnosticSeverity | None = None,
        document: str | None = None,
        section: str | None = None,
        module_ref: str | None = None,
        element_id: str | None = None,
        detail: str | None = None,
    ) -> Self:
        """Build a catalog diagnostic, applying the catalog severity.

        Raises:
            ValueError: If the code needs an explicit severity and none was
                given, or the severity is not allowed for the code.
        """
        return cls(
            code=code,
            severity=_resolve_severity(code, severity),
            message=message,
            document=document,
            section=section,
            module_ref=module_ref,
            element_id=element_id,
            detail=detail,
        )

    @property
    def code_text(self) -> str:
        """The code as its stable string value."""
        return str(self.code)

    @property
    def target(self) -> str | None:
        """Most specific locator: element, module, detail, section, document."""
        for value in (
            self.element_id,
            self.module_ref,
            self.detail,
            self.section,
            self.document,
        ):
            if value is not None:
                return value
        return None

    @classmethod
    def from_dto(cls, dto: MultiboardDiagnosticDto) -> Self:
        """Adapt a generated envelope DTO; unknown codes are kept as strings."""
        return cls(
            code=MultiboardDiagnosticCode.parse(dto.code),
            severity=MultiboardDiagnosticSeverity(dto.severity),
            message=dto.message,
            document=_unset_to_none(dto.document),
            section=_unset_to_none(dto.section),
            module_ref=_unset_to_none(dto.module_ref),
            element_id=_unset_to_none(dto.element_id),
            detail=_unset_to_none(dto.detail),
        )

    def to_dto(self) -> MultiboardDiagnosticDto:
        """Return the generated envelope DTO; absent locators are omitted."""
        return MultiboardDiagnosticDto(
            code=self.code_text,
            severity=self.severity.value,
            message=self.message,
            document=_none_to_unset(self.document),
            section=_none_to_unset(self.section),
            module_ref=_none_to_unset(self.module_ref),
            element_id=_none_to_unset(self.element_id),
            detail=_none_to_unset(self.detail),
        )


@dataclass(frozen=True)
class MultiboardDiagnosticLedgerEntry:
    """One expected diagnostic in a test ledger: code, severity, and target."""

    code: str
    severity: MultiboardDiagnosticSeverity
    target: str | None = None

    @classmethod
    def from_diagnostic(cls, diagnostic: MultiboardDiagnostic) -> Self:
        """Project a diagnostic onto its ledger key."""
        return cls(diagnostic.code_text, diagnostic.severity, diagnostic.target)


@dataclass(frozen=True)
class MultiboardDiagnosticLedgerDiff:
    """Multiset difference between an expected ledger and actual diagnostics."""

    missing: tuple[MultiboardDiagnosticLedgerEntry, ...]
    unexpected: tuple[MultiboardDiagnosticLedgerEntry, ...]

    @property
    def matches(self) -> bool:
        """True when the ledger and the diagnostics are equal as multisets."""
        return not self.missing and not self.unexpected


def compare_diagnostic_ledger(
    expected: Iterable[MultiboardDiagnosticLedgerEntry],
    actual: Iterable[MultiboardDiagnostic],
) -> MultiboardDiagnosticLedgerDiff:
    """Compare an expected ledger with actual diagnostics as multisets.

    Entries are listed in first-seen order, repeated by their surplus count.
    """
    expected_counts = Counter(expected)
    actual_counts = Counter(
        MultiboardDiagnosticLedgerEntry.from_diagnostic(item) for item in actual
    )
    return MultiboardDiagnosticLedgerDiff(
        missing=tuple((expected_counts - actual_counts).elements()),
        unexpected=tuple((actual_counts - expected_counts).elements()),
    )


class MultiboardDiagnostics:
    """Ordered collector of multi-board diagnostics.

    ``unknown_field`` reports are aggregated: one diagnostic per (element kind,
    field) keeps the position of the first occurrence, and its message carries
    the running occurrence count.
    """

    def __init__(self) -> None:
        self._items: list[MultiboardDiagnostic] = []
        self._unknown_fields: dict[tuple[str, str], tuple[int, int]] = {}

    def __iter__(self) -> Iterator[MultiboardDiagnostic]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    @property
    def items(self) -> tuple[MultiboardDiagnostic, ...]:
        """Diagnostics in report order."""
        return tuple(self._items)

    def add(self, diagnostic: MultiboardDiagnostic) -> None:
        """Append a diagnostic, keeping report order."""
        self._items.append(diagnostic)

    def emit(
        self,
        code: MultiboardDiagnosticCode,
        message: str,
        *,
        severity: MultiboardDiagnosticSeverity | None = None,
        document: str | None = None,
        section: str | None = None,
        module_ref: str | None = None,
        element_id: str | None = None,
        detail: str | None = None,
    ) -> MultiboardDiagnostic:
        """Create a catalog diagnostic, append it, and return it."""
        diagnostic = MultiboardDiagnostic.create(
            code,
            message,
            severity=severity,
            document=document,
            section=section,
            module_ref=module_ref,
            element_id=element_id,
            detail=detail,
        )
        self._items.append(diagnostic)
        return diagnostic

    def note_unknown_field(
        self,
        kind: str,
        field: str,
        *,
        document: str | None = None,
    ) -> None:
        """Record one unknown field occurrence on an element of ``kind``.

        The aggregate carries no element id so its ledger target, the field
        name, does not depend on which element happened to be read first.
        """
        key = (kind, field)
        slot = self._unknown_fields.get(key)
        if slot is None:
            self._unknown_fields[key] = (len(self._items), 1)
            self._items.append(
                MultiboardDiagnostic.create(
                    MultiboardDiagnosticCode.UNKNOWN_FIELD,
                    _unknown_field_message(kind, field, 1),
                    document=document,
                    section=kind,
                    detail=field,
                )
            )
            return
        index, count = slot
        self._unknown_fields[key] = (index, count + 1)
        self._items[index] = replace(
            self._items[index], message=_unknown_field_message(kind, field, count + 1)
        )

    def unknown_field_counts(self) -> dict[tuple[str, str], int]:
        """Occurrence count per (element kind, field), in first-seen order."""
        return {key: count for key, (_, count) in self._unknown_fields.items()}

    @property
    def has_errors(self) -> bool:
        """True when any diagnostic is an error or fatal."""
        return any(item.severity in (_E, _F) for item in self._items)

    @property
    def has_fatal(self) -> bool:
        """True when any diagnostic is fatal."""
        return any(item.severity is _F for item in self._items)

    def code_counts(self) -> dict[str, int]:
        """Diagnostic count per code, in first-seen order."""
        return dict(Counter(item.code_text for item in self._items))

    def to_dtos(self) -> list[MultiboardDiagnosticDto]:
        """Return the generated envelope DTOs in report order."""
        return [item.to_dto() for item in self._items]


def _unknown_field_message(kind: str, field: str, count: int) -> str:
    noun = "occurrence" if count == 1 else "occurrences"
    return f"unknown field '{field}' on {kind} ({count} {noun})"


__all__ = (
    "MultiboardDiagnostic",
    "MultiboardDiagnosticCode",
    "MultiboardDiagnosticLedgerDiff",
    "MultiboardDiagnosticLedgerEntry",
    "MultiboardDiagnosticSeverity",
    "MultiboardDiagnostics",
    "compare_diagnostic_ledger",
)
