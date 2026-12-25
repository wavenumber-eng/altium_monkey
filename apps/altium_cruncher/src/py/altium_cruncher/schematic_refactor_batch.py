"""Project-qualified schematic edits on one preserved multiboard source tree."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field as dataclass_field
from hashlib import sha256
import os
from pathlib import Path
from typing import Mapping

from altium_monkey import AltiumDesign

from altium_monkey.altium_prjmbd import (
    AltiumPrjMbd,
    PrjMbdMember,
    PrjMbdMemberKind,
    PrjMbdPathForm,
)
from altium_monkey.altium_schematic_refactor import (
    AltiumSchematicFieldRename,
    AltiumSchematicFieldSelector,
)

from .refactor_projects import _csv_project_path, _discover_project_candidates
from ._refactor_dependencies import (
    common_staging_root,
    declared_dependency_path,
    declared_project_paths,
)
from ._refactor_untouched import (
    _UntouchedBaseline,
    capture_untouched,
    untouched_dependencies,
)
from .schematic_refactor import (
    SchematicRefactorPreview,
    _NetRename,
    SchematicRefactorValidationError,
    _FIELD_COLUMNS,
    _checked_edits,
    _execute_staged_mco,
    _mco_operations,
    _net_rename_map,
    _preflight_effects,
    _preview_project,
    _regenerate_harness_files,
    _require_refactor_compilation,
    _validate_preview_source,
    _verify_authored_records,
    _verify_staged,
)


@dataclass(frozen=True, slots=True)
class _ProjectSetPreview:
    source: Path
    source_root: Path
    projects: tuple[SchematicRefactorPreview, ...]
    hashes: Mapping[Path, str]
    issues: tuple[str, ...]
    untouched_projects: tuple[Path, ...] = ()
    untouched_baselines: Mapping[Path, _UntouchedBaseline] = dataclass_field(
        default_factory=dict
    )


def _collect_system_member_files(member: PrjMbdMember, files: set[Path]) -> None:
    if member.kind == PrjMbdMemberKind.BOARD_PROJECT:
        return
    if member.kind == PrjMbdMemberKind.MULTIBOARD_PROJECT:
        raise ValueError("Nested PrjMbd staging is not qualified")
    if not member.exists or member.resolved_path is None:
        if member.kind in {
            PrjMbdMemberKind.SYSTEM_DESIGN,
            PrjMbdMemberKind.HARNESS_PROJECT,
        }:
            raise ValueError(
                f"Referenced system member missing: {member.authored_path}"
            )
        return
    resolved = member.resolved_path.resolve()
    files.add(resolved)
    if member.kind == PrjMbdMemberKind.HARNESS_PROJECT:
        files.update(path for path in declared_project_paths(resolved) if path.is_file())


def _system_files(source: Path) -> tuple[Path, ...]:
    files = {source}
    structure = source.with_suffix(".PrjMbdStructure")
    if structure.exists():
        if structure.resolve() != structure or not structure.is_file():
            raise ValueError("System structure companion must be an unaliased file")
        files.add(structure)
    for member in _relocatable_members(source):
        _collect_system_member_files(member, files)
    return tuple(sorted(files))


def _relocatable_members(source: Path) -> tuple[PrjMbdMember, ...]:
    members = tuple(
        member
        for member in AltiumPrjMbd.from_file(source).members
        if member.altium_visible
    )
    for member in members:
        if member.path_form != PrjMbdPathForm.RELATIVE:
            raise ValueError(
                "System staging requires relative relocatable member references"
            )
        if member.resolved_path is not None:
            lexical = Path(
                os.path.abspath(source.parent / member.authored_path.replace("\\", "/"))
            )
            if (
                str(lexical).casefold()
                != str(member.resolved_path.resolve()).casefold()
            ):
                raise ValueError("System staging does not support aliased member paths")
    return members


def preview_schematic_project_set(
    source: Path,
    rename_map: Path,
    *,
    rename_interfaces: bool = False,
    field_map: Path | None = None,
) -> _ProjectSetPreview:
    """Resolve project intent and simulate the combined source edits before staging."""
    source = source.resolve()
    projects = _set_projects(source)
    mappings = {
        project: _net_rename_map(rename_map, project, projects) for project in projects
    }
    untouched = tuple(project for project in projects if not mappings[project])
    previews = tuple(
        _preview_project(
            project,
            mappings[project],
            rename_interfaces,
            field_map,
            projects,
            simulate=False,
        )
        for project in projects
        if mappings[project]
    )
    if not any(preview.net_names for preview in previews):
        raise ValueError("Rename CSV has no rows for discovered projects")
    hashes = _set_hashes(source, previews)
    baselines = {project: capture_untouched(project) for project in untouched}
    for baseline in baselines.values():
        hashes.update(baseline.files)
    source_root = _staging_root(source, hashes)
    issues = tuple(issue for preview in previews for issue in preview.issues)
    batch = _ProjectSetPreview(
        source, source_root, previews, hashes, issues, untouched, baselines
    )
    if not issues:
        try:
            _preflight_set(batch, _combined_edits(batch))
        except SchematicRefactorValidationError as error:
            batch = _ProjectSetPreview(
                source,
                source_root,
                previews,
                hashes,
                (str(error),),
                untouched,
                baselines,
            )
    return batch


def _set_projects(source: Path) -> tuple[Path, ...]:
    _relocatable_members(source)
    candidates = _discover_project_candidates(source)
    if any(
        row.project is None or row.resolution != "declared_path" for row in candidates
    ):
        raise ValueError(
            "System execution requires existing declared project paths; review discovery candidates first"
        )
    return tuple(
        dict.fromkeys(row.project for row in candidates if row.project is not None)
    )


def _is_retained_project(
    project: Path,
    net_decisions: Mapping[Path, tuple[_NetRename, ...]],
    field_decisions: Mapping[
        Path,
        Mapping[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]],
    ],
) -> bool:
    nets_retained = all(
        row.old_name == row.new_name for row in net_decisions.get(project, ())
    )
    fields_retained = all(
        new is None or new == old
        for old, new in field_decisions.get(project, {}).values()
    )
    return nets_retained and fields_retained


def preview_schematic_project_set_decisions(
    source: Path,
    net_decisions: Mapping[Path, tuple[_NetRename, ...]],
    field_decisions: Mapping[
        Path,
        Mapping[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]],
    ],
) -> _ProjectSetPreview:
    """Prepare explicit JSON intent, including retained impacted net names."""
    source = source.resolve()
    projects = _set_projects(source)
    if set(net_decisions) - set(projects) or set(field_decisions) - set(projects):
        raise ValueError("JSON intent refers to an undeclared child project")
    affected = set(net_decisions) | set(field_decisions)
    untouched = tuple(project for project in projects if project not in affected)
    retained = {
        project
        for project in affected
        if _is_retained_project(project, net_decisions, field_decisions)
    }
    previews = tuple(
        _preview_project(
            project,
            net_decisions.get(project, ()),
            False,
            None,
            projects,
            simulate=False,
            typed_decisions=field_decisions.get(project, {}),
            explicit_only=True,
            allow_untouched_baseline=project in retained,
        )
        for project in projects
        if project in affected
    )
    hashes = _set_hashes(source, previews)
    baselines = {
        project: capture_untouched(project)
        for project in (*untouched, *sorted(retained))
    }
    for baseline in baselines.values():
        hashes.update(baseline.files)
    source_root = _staging_root(source, hashes)
    issues = tuple(issue for preview in previews for issue in preview.issues)
    batch = _ProjectSetPreview(
        source, source_root, previews, hashes, issues, untouched, baselines
    )
    if not issues:
        try:
            _preflight_set(batch, _combined_edits(batch))
        except SchematicRefactorValidationError as error:
            batch = _ProjectSetPreview(
                source,
                source_root,
                previews,
                hashes,
                (str(error),),
                untouched,
                baselines,
            )
    return batch


def _untouched_files(project: Path) -> tuple[Path, ...]:
    return untouched_dependencies(project)[0]


def _staging_root(source: Path, hashes: Mapping[Path, str]) -> Path:
    paths = set(hashes)
    for member in _relocatable_members(source):
        paths.add(declared_dependency_path(source, member.authored_path))
        if (
            member.kind
            in {PrjMbdMemberKind.BOARD_PROJECT, PrjMbdMemberKind.HARNESS_PROJECT}
            and member.resolved_path
        ):
            paths.update(declared_project_paths(member.resolved_path.resolve()))
    return common_staging_root(paths)


def _set_hashes(
    source: Path, previews: tuple[SchematicRefactorPreview, ...]
) -> dict[Path, str]:
    hashes = {
        path: sha256(path.read_bytes()).hexdigest() for path in _system_files(source)
    }
    for preview in previews:
        for path, digest in preview.source_hashes.items():
            if path in hashes and hashes[path] != digest:
                raise ValueError("Shared source changed while preparing project set")
            hashes[path] = digest
    return hashes


def _combined_edits(
    batch: _ProjectSetPreview,
) -> dict[Path, tuple[AltiumSchematicFieldRename, ...]]:
    merged: dict[
        Path, dict[AltiumSchematicFieldSelector, AltiumSchematicFieldRename]
    ] = {}
    for preview in batch.projects:
        for path, edits in _checked_edits(preview).items():
            target = merged.setdefault(path, {})
            for edit in edits:
                if edit.selector in target and target[edit.selector] != edit:
                    raise ValueError(
                        "Conflicting project decisions for one authored field"
                    )
                target[edit.selector] = edit
    return {path: tuple(edits.values()) for path, edits in merged.items()}


def _preflight_set(
    batch: _ProjectSetPreview,
    edits: Mapping[Path, tuple[AltiumSchematicFieldRename, ...]],
) -> None:
    if any(
        set(_untouched_files(project)) & set(edits)
        for project in batch.untouched_projects
    ):
        raise SchematicRefactorValidationError(
            "A renamed source file is also used by an unqualified untouched project"
        )
    for preview in batch.projects:
        relevant = {
            path: changes
            for path, changes in edits.items()
            if path in preview.source_hashes
        }
        for field in preview.trace.fields:
            changed = {edit.selector for edit in relevant.get(field.document_path, ())}
            if field.selector in changed and any(
                row.net_id not in preview.net_names for row in field.occurrences
            ):
                raise SchematicRefactorValidationError(
                    "Shared authored field affects an unselected project net"
                )
        if preview.project in batch.untouched_baselines:
            if not relevant:
                continue
            # Shared physical edits make this a changed board, regardless of
            # whether its own reviewed decision was only an acknowledgement.
            _require_refactor_compilation(AltiumDesign.from_prjpcb(preview.project))
        _preflight_effects(preview, relevant)


def write_schematic_project_set_preview(batch: _ProjectSetPreview, path: Path) -> None:
    """Write one project-qualified reviewed field map for the project set."""
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=_FIELD_COLUMNS)
        writer.writeheader()
        for preview in batch.projects:
            for row in preview.rows:
                writer.writerow(
                    {
                        "project": _csv_project_path(preview.project, path.parent),
                        "net_id": row.net_id,
                        "resolved_name": row.resolved_name,
                        "source_file": row.source.document_path.relative_to(
                            preview.project.parent
                        ).as_posix(),
                        **asdict(row.source.selector),
                        "old_value": row.source.raw_value,
                        "new_value": row.new_value or "",
                        "proposal": row.decision,
                    }
                )


def _validate_set(batch: _ProjectSetPreview) -> None:
    projects = {row.project for row in _discover_project_candidates(batch.source)}
    if projects != (
        {preview.project for preview in batch.projects} | set(batch.untouched_projects)
    ):
        raise ValueError("System project set changed since preview")
    for preview in batch.projects:
        _validate_preview_source(preview)
    files = set(_system_files(batch.source))
    for preview in batch.projects:
        files.update(preview.source_hashes)
    for project in batch.untouched_baselines:
        paths, missing = untouched_dependencies(project)
        if missing != batch.untouched_baselines[project].missing:
            raise ValueError(
                "Untouched child dependency presence changed since preview"
            )
        files.update(paths)
    if files != set(batch.hashes):
        raise ValueError("Project-set source dependencies changed since preview")
    if any(
        sha256(path.read_bytes()).hexdigest() != digest
        for path, digest in batch.hashes.items()
    ):
        raise ValueError("Project-set source changed since preview")


def _verify_staged_project_set_outputs(
    batch: _ProjectSetPreview,
    output: Path,
    edits: Mapping[Path, tuple[AltiumSchematicFieldRename, ...]],
) -> None:
    for preview in batch.projects:
        staged = output / "candidate" / preview.project.relative_to(batch.source_root)
        if preview.project in batch.untouched_baselines:
            batch.untouched_baselines[preview.project].verify(staged)
        else:
            _verify_staged(preview, staged)
        _verify_authored_records(preview, staged, edits)
        _regenerate_harness_files(staged)
    for project in batch.untouched_projects:
        staged = output / "candidate" / project.relative_to(batch.source_root)
        _regenerate_harness_files(staged)
        batch.untouched_baselines[project].verify(staged)
    for path, digest in batch.hashes.items():
        if path in edits:
            continue
        staged_path = output / "candidate" / path.relative_to(batch.source_root)
        if sha256(staged_path.read_bytes()).hexdigest() != digest:
            raise ValueError("Unedited system/project file changed during staging")


def apply_schematic_project_set(batch: _ProjectSetPreview, output: Path) -> Path:
    """Stage one common tree, apply deduplicated edits and verify every child project."""
    if batch.issues:
        raise ValueError("Unresolved preview: " + "; ".join(batch.issues))
    output = output.resolve()
    if output.exists() or output.is_relative_to(batch.source_root):
        raise ValueError("Apply output must be fresh and outside the source tree")
    _validate_set(batch)
    edits = _combined_edits(batch)
    _preflight_set(batch, edits)
    operations = _mco_operations(
        batch.hashes, edits, batch.source_root, output / "candidate"
    )
    output.mkdir(parents=True)
    write_schematic_project_set_preview(batch, output / "preview.csv")
    _execute_staged_mco(operations, output)
    staged_source = output / "candidate" / batch.source.relative_to(batch.source_root)
    _verify_container(batch, staged_source)
    _verify_staged_project_set_outputs(batch, output, edits)
    qualification = (
        "affected projects; untouched child source/diagnostic baselines preserved"
        if batch.untouched_projects
        else "every project"
    )
    (output / "verified.txt").write_text(
        f"Verified board names and source-qualified terminal partitions for {qualification}. PCB/MBS synchronization was not performed.\n",
        encoding="utf-8",
    )
    return staged_source


def _verify_container(batch: _ProjectSetPreview, staged_source: Path) -> None:
    original = _relocatable_members(batch.source)
    actual = {member.section: member for member in _relocatable_members(staged_source)}
    candidate_root = staged_source.parents[
        len(batch.source.relative_to(batch.source_root).parts) - 1
    ]
    if set(actual) != {member.section for member in original}:
        raise ValueError("Staged project container membership changed")
    for member in original:
        if member.resolved_path is None:
            raise ValueError("Original container member has no resolved path")
        expected = candidate_root / member.resolved_path.resolve().relative_to(
            batch.source_root
        )
        resolved = actual[member.section].resolved_path
        if resolved is None or resolved.resolve() != expected.resolve():
            raise ValueError(
                "Staged project container does not select the candidate files"
            )
        if bool(member.exists) != bool(actual[member.section].exists):
            raise ValueError("Staged system member dependency presence changed")
        if member.kind == PrjMbdMemberKind.HARNESS_PROJECT:
            original_paths = declared_project_paths(member.resolved_path.resolve())
            actual_paths = declared_project_paths(resolved.resolve())
            expected_paths = tuple(
                sorted(
                    candidate_root / path.relative_to(batch.source_root)
                    for path in original_paths
                )
            )
            if actual_paths != expected_paths:
                raise ValueError("Staged Harness project declared references changed")
            if any(
                old.is_file() != new.is_file()
                for old, new in zip(original_paths, actual_paths, strict=True)
            ):
                raise ValueError("Staged Harness project dependency presence changed")
