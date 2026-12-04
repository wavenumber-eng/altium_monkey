"""Lazy compiled-schematic parameter index and 3-tier PCB component matcher.

Compiles the owning .PrjPcb's .SchDoc sheets at most once per PcbFabView
session, projects down to a compact component parameter table, and drops the
full compiled design immediately. Never mutates FabComponent.parameters.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.altium_text_semantics import altium_name_key
from altium_monkey.fab_view_contracts.generated import FabDiagnostic, FabSeverity

if TYPE_CHECKING:
    from altium_monkey.altium_compiled_design_model import (
        AltiumCompiledComponent,
        AltiumCompiledDesign,
    )
    from altium_monkey.altium_design import AltiumDesign

SCH_PARAM_FALLBACK_UNAVAILABLE = "sch_param_fallback_unavailable"
SCH_PARAM_MATCH_AMBIGUOUS = "sch_param_match_ambiguous"

_AMBIGUOUS: Literal["ambiguous"] = "ambiguous"
type _IndexEntry = int | Literal["ambiguous"]


def _sch_component_diagnostic(
    code: str,
    severity: FabSeverity,
    message: str,
    *,
    source: str | None = None,
    step: str = "s0",
    copy: str | None = None,
) -> FabDiagnostic:
    return FabDiagnostic(
        role="components",
        severity=severity,
        code=code,
        source=source if source is not None else UNSET,
        step=step,
        copy=copy if copy is not None else UNSET,
        message=message,
    )


@dataclass(frozen=True, slots=True)
class SchComponentParams:
    """Compact parameter projection of one collapsed physical schematic component."""

    compiled_id: str
    physical_designator: str
    display_designator: str
    parameters: tuple[tuple[str, str], ...]
    multipart_conflicts: Mapping[str, tuple[tuple[int, str], ...]] = field(
        default_factory=dict
    )
    description: str = ""
    value: str = ""

    def raw_parameter_by_key(self, param_key: str) -> str | None:
        """Return first non-empty trimmed value matching pre-normalized param_key."""
        for name, value in self.parameters:
            if altium_name_key(name.strip()) == param_key:
                trimmed = value.strip()
                if trimmed:
                    return trimmed
        return None

    def multipart_conflict(self, param_key: str) -> tuple[tuple[int, str], ...] | None:
        """Return conflicting (part_id, value) pairs for pre-normalized param_key."""
        return self.multipart_conflicts.get(param_key)


@dataclass(frozen=True, slots=True)
class SchComponentParamEntry:
    """Input projection entry for building a SchematicParameterIndex."""

    compiled_id: str
    physical_designator: str
    display_designator: str
    source_unique_id_paths: tuple[str, ...]
    parameters: tuple[tuple[str, str], ...]
    multipart_conflicts: Mapping[str, tuple[tuple[int, str], ...]] = field(
        default_factory=dict
    )
    description: str = ""
    value: str = ""


@dataclass(frozen=True, slots=True)
class PcbComponentIdentity:
    """One PCB component's identity inputs for matching against compiled schematics."""

    component_id: str
    source_unique_id: str
    designator: str
    copy: str | None = None


@dataclass(frozen=True, slots=True)
class SchematicComponentMatch:
    """Resolution result for one PCB component against the schematic index."""

    matched: SchComponentParams | None = None
    diagnostic: FabDiagnostic | None = None


@dataclass(frozen=True, slots=True)
class SchematicMatches:
    """Per-view cached resolution table from FabComponent.id to matched schematic data."""

    step: str = "s0"
    load_diagnostics: tuple[FabDiagnostic, ...] = ()
    by_component_id: Mapping[str, SchematicComponentMatch] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SchematicParamLookup:
    """Read-only lookup result returned by FabView._schematic_param_lookup."""

    load_diagnostics: tuple[FabDiagnostic, ...]
    matched: SchComponentParams | None
    match_diagnostic: FabDiagnostic | None
    step: str = "s0"


def normalize_source_uid_path(raw: str) -> str | None:
    """Normalize a SOURCEUNIQUEID or compiled path into canonical uppercase \\... form."""
    trimmed = raw.strip()
    if not trimmed:
        return None
    stripped = trimmed.lstrip("\\").strip()
    if not stripped or stripped == "$$$":
        return None
    return f"\\{altium_name_key(stripped)}"


def leaf_uid(normalized_path: str) -> str | None:
    """Extract the leaf unique id suffix after the last backslash."""
    leaf = normalized_path.rsplit("\\", 1)[-1].strip()
    if not leaf or leaf == "$$$":
        return None
    return leaf


def _insert_index_entry(table: dict[str, _IndexEntry], key: str, index: int) -> None:
    existing = table.get(key)
    if existing is None:
        table[key] = index
    elif existing != index:
        table[key] = _AMBIGUOUS


def _component_uid_paths(component: AltiumCompiledComponent) -> tuple[str, ...]:
    constituent = getattr(component, "_constituent_source_unique_id_paths", ())
    if constituent:
        return tuple(str(path) for path in constituent if path)
    if component.source_unique_id_path:
        return (component.source_unique_id_path,)
    return ()


def _component_conflicts(
    component: AltiumCompiledComponent,
) -> dict[str, tuple[tuple[int, str], ...]]:
    raw = getattr(component, "_multipart_parameter_conflicts", ())
    return {
        str(key): tuple((int(p), str(v)) for p, v in entries) for key, entries in raw
    }


def _loaded_schematic_paths(design: AltiumDesign) -> set[Path]:
    loaded: set[Path] = set()
    for schdoc in design.schdocs:
        path = getattr(schdoc, "filepath", None) or getattr(schdoc, "_filepath", None)
        if path is not None:
            loaded.add(Path(path).resolve())
    return loaded


def _skipped_project_schematics(design: AltiumDesign) -> list[str]:
    """Identify .SchDoc entries listed in the .PrjPcb that were missing or unreadable."""
    project = design.project
    if project is None or project.filepath is None:
        return []
    from altium_monkey.altium_prjpcb import host_document_path

    project_dir = project.filepath.parent
    loaded = _loaded_schematic_paths(design)
    skipped: list[str] = []
    seen_skipped: set[str] = set()
    for document in project._compile_documents():
        raw = str(document.get("path", ""))
        if not raw.lower().endswith(".schdoc") or raw in seen_skipped:
            continue
        resolved = host_document_path(project_dir, raw)
        if not resolved.is_file() or resolved.resolve() not in loaded:
            seen_skipped.add(raw)
            skipped.append(raw)
    return skipped


def _display_ref(pcb: PcbComponentIdentity) -> str:
    trimmed = pcb.designator.strip()
    return trimmed if trimmed else pcb.component_id


class SchematicParameterIndex:
    """Compact compiled-schematic lookup index for one .PrjPcb."""

    def __init__(
        self,
        components: tuple[SchComponentParams, ...],
        by_uid_path: Mapping[str, _IndexEntry],
        by_leaf_uid: Mapping[str, _IndexEntry],
        by_designator: Mapping[str, _IndexEntry],
        load_diagnostics: tuple[FabDiagnostic, ...],
    ) -> None:
        self._components = components
        self._by_uid_path = by_uid_path
        self._by_leaf_uid = by_leaf_uid
        self._by_designator = by_designator
        self._load_diagnostics = load_diagnostics

    @classmethod
    def empty(cls) -> SchematicParameterIndex:
        """Empty index with no schematic components and no diagnostics."""
        return cls((), {}, {}, {}, ())

    @classmethod
    def from_entries(
        cls,
        entries: Sequence[SchComponentParamEntry],
        load_diagnostics: Sequence[FabDiagnostic] = (),
    ) -> SchematicParameterIndex:
        """Build an index from pre-projected compiled component parameter entries."""
        components: list[SchComponentParams] = []
        by_uid_path: dict[str, _IndexEntry] = {}
        by_leaf_uid: dict[str, _IndexEntry] = {}
        by_designator: dict[str, _IndexEntry] = {}

        for entry in entries:
            idx = len(components)
            _index_entry_uids(
                entry.source_unique_id_paths, idx, by_uid_path, by_leaf_uid
            )
            _index_entry_designators(
                entry.physical_designator,
                entry.display_designator,
                idx,
                by_designator,
            )
            components.append(
                SchComponentParams(
                    compiled_id=entry.compiled_id,
                    physical_designator=entry.physical_designator,
                    display_designator=entry.display_designator,
                    parameters=tuple(entry.parameters),
                    multipart_conflicts=dict(entry.multipart_conflicts),
                    description=entry.description,
                    value=entry.value,
                )
            )
        return cls(
            tuple(components),
            by_uid_path,
            by_leaf_uid,
            by_designator,
            tuple(load_diagnostics),
        )

    @classmethod
    def from_compiled_design(
        cls,
        compiled: AltiumCompiledDesign,
        load_diagnostics: Sequence[FabDiagnostic] = (),
    ) -> SchematicParameterIndex:
        """Project a compact parameter index from an already-compiled design."""
        entries = [
            SchComponentParamEntry(
                compiled_id=comp.id,
                physical_designator=comp.physical_designator,
                display_designator=comp.display_designator,
                source_unique_id_paths=_component_uid_paths(comp),
                parameters=tuple(comp.parameters),
                multipart_conflicts=_component_conflicts(comp),
                description=comp.description,
                value=comp.value,
            )
            for comp in compiled.components
        ]
        return cls.from_entries(entries, load_diagnostics)

    @classmethod
    def from_project_path(cls, project_path: Path) -> SchematicParameterIndex:
        """Compile the schematics listed in project_path and project into a compact index.

        Missing or corrupt schematics and compile errors are recorded as
        sch_param_fallback_unavailable warnings while preserving whatever
        compiled cleanly.
        """
        from altium_monkey.altium_design import AltiumDesign

        label = project_path.name or "project"
        try:
            design = AltiumDesign.from_prjpcb(project_path)
        except Exception as error:  # noqa: BLE001 - continue on unreadable files
            diag = _sch_component_diagnostic(
                SCH_PARAM_FALLBACK_UNAVAILABLE,
                "warning",
                f"schematic parameter backup could not load {label}: {error}",
            )
            return cls.from_entries((), (diag,))

        load_diagnostics: list[FabDiagnostic] = []
        skipped = _skipped_project_schematics(design)
        if skipped:
            load_diagnostics.append(
                _sch_component_diagnostic(
                    SCH_PARAM_FALLBACK_UNAVAILABLE,
                    "warning",
                    f"schematic parameter backup skipped missing or unreadable "
                    f"schematic(s) for {label}: {', '.join(skipped)}",
                )
            )
        if not design.schdocs:
            return cls.from_entries((), load_diagnostics)

        try:
            compiled = design.compile()
        except Exception as error:  # noqa: BLE001 - continue on unreadable files
            load_diagnostics.append(
                _sch_component_diagnostic(
                    SCH_PARAM_FALLBACK_UNAVAILABLE,
                    "warning",
                    f"schematic parameter backup could not compile schematics for "
                    f"{label}: {error}",
                )
            )
            return cls.from_entries((), load_diagnostics)
        return cls.from_compiled_design(compiled, load_diagnostics)

    @property
    def load_diagnostics(self) -> tuple[FabDiagnostic, ...]:
        """Diagnostics recorded while loading or compiling project schematics."""
        return self._load_diagnostics

    def resolve_components(
        self,
        pcb_components: Sequence[PcbComponentIdentity],
        step: str = "s0",
    ) -> SchematicMatches:
        """Resolve PCB components via the 3-tier matching ladder with anti-hijack guard."""
        load_diags = tuple(
            FabDiagnostic(
                role=diag.role,
                severity=diag.severity,
                code=diag.code,
                source=diag.source,
                step=step,
                copy=diag.copy,
                message=diag.message,
            )
            for diag in self._load_diagnostics
        )
        if not self._components:
            return SchematicMatches(
                step=step,
                load_diagnostics=load_diags,
                by_component_id={},
            )

        by_id: dict[str, SchematicComponentMatch] = {}
        tier1_bound: set[int] = set()
        unresolved = self._pass1_tier1(pcb_components, step, by_id, tier1_bound)
        for pcb in unresolved:
            match = self._resolve_tier2_or_tier3(pcb, step, tier1_bound)
            if match is not None:
                by_id[pcb.component_id] = match
        return SchematicMatches(
            step=step,
            load_diagnostics=load_diags,
            by_component_id=by_id,
        )

    def _pass1_tier1(
        self,
        pcb_components: Sequence[PcbComponentIdentity],
        step: str,
        by_id: dict[str, SchematicComponentMatch],
        tier1_bound: set[int],
    ) -> list[PcbComponentIdentity]:
        unresolved: list[PcbComponentIdentity] = []
        for pcb in pcb_components:
            norm_uid = normalize_source_uid_path(pcb.source_unique_id)
            if norm_uid is not None:
                entry = self._by_uid_path.get(norm_uid)
                if isinstance(entry, int):
                    tier1_bound.add(entry)
                    by_id[pcb.component_id] = SchematicComponentMatch(
                        matched=self._components[entry]
                    )
                    continue
                if entry == _AMBIGUOUS:
                    by_id[pcb.component_id] = SchematicComponentMatch(
                        diagnostic=_sch_component_diagnostic(
                            SCH_PARAM_MATCH_AMBIGUOUS,
                            "warning",
                            f"PCB component {_display_ref(pcb)} SOURCEUNIQUEID "
                            "matched multiple compiled schematic components; "
                            "SchDoc parameter backup was skipped",
                            source=pcb.component_id,
                            step=step,
                            copy=pcb.copy,
                        )
                    )
                    continue
            unresolved.append(pcb)
        return unresolved

    def _resolve_tier2_or_tier3(
        self,
        pcb: PcbComponentIdentity,
        step: str,
        tier1_bound: set[int],
    ) -> SchematicComponentMatch | None:
        norm_uid = normalize_source_uid_path(pcb.source_unique_id)
        if norm_uid is not None:
            leaf = leaf_uid(norm_uid)
            if leaf is not None:
                entry = self._by_leaf_uid.get(leaf)
                if isinstance(entry, int) and entry not in tier1_bound:
                    return SchematicComponentMatch(matched=self._components[entry])
        return self._resolve_tier3_designator(pcb, step, tier1_bound)

    def _resolve_tier3_designator(
        self,
        pcb: PcbComponentIdentity,
        step: str,
        tier1_bound: set[int],
    ) -> SchematicComponentMatch | None:
        trimmed = pcb.designator.strip()
        if not trimmed:
            return None
        if "?" in trimmed:
            return SchematicComponentMatch(
                diagnostic=_sch_component_diagnostic(
                    SCH_PARAM_MATCH_AMBIGUOUS,
                    "warning",
                    f"PCB component {trimmed} has an unannotated designator and no "
                    "unique SOURCEUNIQUEID match; SchDoc parameter backup was skipped",
                    source=pcb.component_id,
                    step=step,
                    copy=pcb.copy,
                )
            )
        entry = self._by_designator.get(altium_name_key(trimmed))
        if isinstance(entry, int):
            if entry in tier1_bound:
                return SchematicComponentMatch(
                    diagnostic=_sch_component_diagnostic(
                        SCH_PARAM_MATCH_AMBIGUOUS,
                        "warning",
                        f"PCB component {trimmed} matched schematic component "
                        "already bound to another PCB component via SOURCEUNIQUEID; "
                        "SchDoc parameter backup was skipped",
                        source=pcb.component_id,
                        step=step,
                        copy=pcb.copy,
                    )
                )
            return SchematicComponentMatch(matched=self._components[entry])
        if entry == _AMBIGUOUS:
            return SchematicComponentMatch(
                diagnostic=_sch_component_diagnostic(
                    SCH_PARAM_MATCH_AMBIGUOUS,
                    "warning",
                    f"PCB component {trimmed} matched multiple compiled schematic "
                    "components by designator; SchDoc parameter backup was skipped",
                    source=pcb.component_id,
                    step=step,
                    copy=pcb.copy,
                )
            )
        return None


def _index_entry_uids(
    uid_paths: Sequence[str],
    idx: int,
    by_uid_path: dict[str, _IndexEntry],
    by_leaf_uid: dict[str, _IndexEntry],
) -> None:
    for raw_path in uid_paths:
        norm = normalize_source_uid_path(raw_path)
        if norm is None:
            continue
        leaf = leaf_uid(norm)
        if leaf is not None:
            _insert_index_entry(by_leaf_uid, leaf, idx)
        _insert_index_entry(by_uid_path, norm, idx)


def _index_entry_designators(
    physical_designator: str,
    display_designator: str,
    idx: int,
    by_designator: dict[str, _IndexEntry],
) -> None:
    for raw_des in (physical_designator, display_designator):
        trimmed = raw_des.strip()
        if trimmed and "?" not in trimmed:
            _insert_index_entry(by_designator, altium_name_key(trimmed), idx)
