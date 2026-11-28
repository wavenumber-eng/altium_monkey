"""Build governed manufacturing provenance from PCB source records."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path, PurePosixPath
import re
from typing import TYPE_CHECKING, Literal, TypeAlias, cast

from msgspec import UNSET, Struct, UnsetType
from altium_monkey.fab.view.units import (
    PCB_SOURCE_UNIT_NM_DENOMINATOR,
    PCB_SOURCE_UNIT_NM_NUMERATOR,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_pcb_source_snapshot import (
        PcbDocSourceRevisionSnapshot,
    )

DiagnosticCode: TypeAlias = Literal[
    "unresolved_source",
    "corrupt_identity",
    "integer_overflow",
    "topology_degeneracy",
    "unsupported_geometry",
    "unresolved_layer",
    "contradictory_material",
    "rule_scope_unevaluated",
    "rule_value_unconfirmed",
    "mask_mode_unnamed",
    "paste_percent_saved_expansion",
    "paste_percent_unconfirmed",
]
DiagnosticSeverity: TypeAlias = Literal["info", "warning", "error"]


class LocatedSource(
    Struct,
    frozen=True,
    kw_only=True,
    tag="pcb.manufacturing.source.located",
    tag_field="type",
):
    """Exact source-record locator for a parsed PCB object."""

    document_revision_sha256: str
    logical_path: str
    stream_name: str
    record_index: int
    subrecord_index: int | UnsetType = UNSET
    persistent_uid: str | UnsetType = UNSET
    source_unit_nm_numerator: int | UnsetType = UNSET
    source_unit_nm_denominator: int | UnsetType = UNSET


class UnresolvedSource(
    Struct,
    frozen=True,
    kw_only=True,
    tag="pcb.manufacturing.source.unresolved",
    tag_field="type",
):
    """Explicitly degraded provenance when no trustworthy locator exists."""

    diagnostic_ref: str
    reason: str


SourceProvenance: TypeAlias = LocatedSource | UnresolvedSource


class Diagnostic(Struct, frozen=True, kw_only=True):
    """One typed manufacturing-resolution diagnostic."""

    id: str
    code: DiagnosticCode
    severity: DiagnosticSeverity
    message: str
    source: SourceProvenance | UnsetType = UNSET
    affected_ref: str | UnsetType = UNSET


@dataclass(eq=False)
class PcbSourceProvenanceError(ValueError):
    """Stable failure while associating a PCB object with source evidence."""

    code: str
    detail: str


class PcbDocSourceIndex:
    """Identity of one exact file-backed PcbDoc revision and its logical path."""

    def __init__(
        self,
        *,
        document_revision_sha256: str,
        logical_path: str,
        pcbdoc: AltiumPcbDoc,
        snapshot: PcbDocSourceRevisionSnapshot,
    ) -> None:
        self.document_revision_sha256 = _require_sha256(document_revision_sha256)
        self.logical_path = _normalize_logical_path(logical_path)
        self._pcbdoc = pcbdoc
        self._snapshot = snapshot

    @classmethod
    def from_pcbdoc(
        cls,
        pcbdoc: AltiumPcbDoc,
        *,
        logical_path: str,
        source_path: Path | str | None = None,
    ) -> PcbDocSourceIndex:
        """Index records against the SHA-256 of the exact compound document bytes."""

        from altium_monkey.altium_pcb_source_snapshot import (
            PcbDocSourceRevisionSnapshot,
        )

        snapshot = cast(
            PcbDocSourceRevisionSnapshot | None,
            getattr(pcbdoc, "_source_revision_snapshot", None),
        )
        if snapshot is None:
            raise PcbSourceProvenanceError(
                "unverified_source_document",
                "manufacturing provenance requires the private "
                "load_pcbdoc_with_source_snapshot loader",
            )
        _verify_requested_source_path(snapshot, source_path)
        if snapshot.identity_defects:
            detail = "; ".join(defect.detail for defect in snapshot.identity_defects)
            raise PcbSourceProvenanceError("corrupt_identity", detail)
        try:
            snapshot.verify_all(pcbdoc)
        except ValueError as exc:
            raise PcbSourceProvenanceError("mutated_source_document", str(exc)) from exc
        return cls(
            document_revision_sha256=snapshot.document_revision_sha256,
            logical_path=logical_path,
            pcbdoc=pcbdoc,
            snapshot=snapshot,
        )

    def assert_current(self) -> None:
        """Fail if any parsed source collection, order, or record state changed."""

        try:
            self._snapshot.verify_all(self._pcbdoc)
        except ValueError as exc:
            raise PcbSourceProvenanceError("mutated_source_document", str(exc)) from exc


def source_occurrence_ref(kind: str, source: SourceProvenance) -> str:
    """Build a deterministic occurrence ref from typed source evidence."""

    normalized_kind = _require_stable_ref(kind, "kind").lower()
    if isinstance(source, LocatedSource):
        parts = (
            "pcb.manufacturing.source.located",
            source.document_revision_sha256,
            source.logical_path,
            source.stream_name,
            str(source.record_index),
            _optional_source_text(source.subrecord_index),
            _optional_source_text(source.persistent_uid),
        )
    else:
        parts = (
            "pcb.manufacturing.source.unresolved",
            source.diagnostic_ref,
            source.reason,
        )
    # codec: hash input
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]
    return f"{normalized_kind}.{digest}"


def _verify_requested_source_path(
    snapshot: PcbDocSourceRevisionSnapshot,
    source_path: Path | str | None,
) -> None:
    if source_path is None:
        return
    requested = Path(source_path).resolve()
    if snapshot.source_path is None or requested != snapshot.source_path:
        raise PcbSourceProvenanceError(
            "source_revision_mismatch",
            "source_path does not identify the bytes used to parse this PcbDoc",
        )


def _normalize_logical_path(value: str) -> str:
    raw = str(value)
    if not raw or "\x00" in raw:
        raise ValueError("logical_path must be nonempty and contain no NUL")
    portable = raw.replace("\\", "/")
    if portable.startswith("/") or re.match(r"^[A-Za-z]:", portable):
        raise ValueError("logical_path must be project-relative")
    normalized = str(PurePosixPath(portable))
    if normalized == "." or ".." in PurePosixPath(normalized).parts:
        raise ValueError("logical_path must identify a project-relative document")
    return normalized


def _require_sha256(value: str) -> str:
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError("document_revision_sha256 must be lowercase SHA-256")
    return value


def _require_stable_ref(value: str, name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{name} must be nonempty")
    return normalized


def _optional_source_text(value: object) -> str:
    return "" if value is UNSET else str(value)


def _unresolved_diagnostic_id(affected_ref: str, reason: str) -> str:
    stable_ref = _require_stable_ref(affected_ref, "affected_ref")
    # codec: hash input
    suffix = hashlib.sha256(f"{stable_ref}\0{reason}".encode("utf-8")).hexdigest()[:20]
    return f"diagnostic.unresolved_source.{suffix}"


__all__ = (
    "Diagnostic",
    "DiagnosticCode",
    "DiagnosticSeverity",
    "LocatedSource",
    "PCB_SOURCE_UNIT_NM_DENOMINATOR",
    "PCB_SOURCE_UNIT_NM_NUMERATOR",
    "PcbDocSourceIndex",
    "PcbSourceProvenanceError",
    "SourceProvenance",
    "UnresolvedSource",
    "source_occurrence_ref",
)
