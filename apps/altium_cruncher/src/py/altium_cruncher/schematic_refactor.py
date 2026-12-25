"""Single-project schematic rename preview and verified staged MCO execution."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import csv
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal, cast

from altium_monkey import AltiumDesign
from altium_monkey.altium_schematic_refactor import (
    AltiumSchematicFieldRename,
    AltiumSchematicFieldSelector,
    AltiumSchematicSourceField,
    AltiumSchematicSourceTrace,
    trace_schematic_source_fields,
    validate_schematic_field_renames,
    rename_schematic_source_fields,
    render_schematic_harness_file,
)

from .altium_cruncher_mco import execute_mco_file
from ._refactor_dependencies import (
    common_staging_root,
    declared_dependency_path,
    declared_project_paths,
    project_relative_path,
)
from .refactor_projects import (
    _csv_project_path,
    _rename_rows,
    _resolved_projects,
    _scoped_rows,
)


@dataclass(frozen=True, slots=True)
class _PreviewField:
    source: AltiumSchematicSourceField
    resolved_name: str
    new_value: str | None
    decision: str
    net_id: str


@dataclass(frozen=True, slots=True)
class _NetRename:
    old_name: str
    new_name: str
    net_id: str | None


class SchematicRefactorValidationError(ValueError):
    """Predicted or staged electrical/name validity differs from reviewed intent."""


@dataclass(frozen=True, slots=True)
class SchematicRefactorPreview:
    """Rich in-process preview; CSV carries exact review decisions."""

    project: Path
    trace: AltiumSchematicSourceTrace
    rows: tuple[_PreviewField, ...]
    net_names: Mapping[str, str]
    issues: tuple[str, ...]
    source_hashes: Mapping[Path, str]


_FIELD_COLUMNS: tuple[str, ...] = (
    "project",
    "net_id",
    "resolved_name",
    "source_file",
    "object_kind",
    "object_uid",
    "owner_uid",
    "field",
    "old_value",
    "new_value",
    "proposal",
)


def _check_csv_header(header: Sequence[str] | None, required: tuple[str, ...]) -> None:
    if header is None or not set(required).issubset(header):
        raise ValueError(f"CSV requires columns: {', '.join(required)}")
    if len(set(header)) != len(header):
        raise ValueError("Duplicate CSV headers are not permitted")


def _net_rename_map(
    path: Path, project: Path, projects: Sequence[Path] | None = None
) -> tuple[_NetRename, ...]:
    result: list[_NetRename] = []
    for row in _rename_rows(path, project, projects):
        old, new = row["old_netname"], row["new_netname"]
        if not old or not new or old == new:
            raise ValueError("Net rename rows require distinct nonempty old/new names")
        result.append(_NetRename(old, new, row.get("net_id") or None))
    return tuple(result)


def _field_decisions(
    path: Path | None,
    project: Path,
    trace: AltiumSchematicSourceTrace,
    targets: Mapping[str, str],
    projects: Sequence[Path] | None = None,
) -> dict[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]]:
    result: dict[tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]] = {}
    if path is None:
        return result
    required = (
        "source_file",
        "object_kind",
        "object_uid",
        "owner_uid",
        "field",
        "old_value",
        "new_value",
    )
    header, rows = _scoped_rows(path, project, projects)
    _check_csv_header(header, required)
    for row in rows:
        if row["field"] not in ("Name", "Text"):
            raise ValueError("Field decision property must be Name or Text")
        selector = AltiumSchematicFieldSelector(
            row["object_kind"],
            row["object_uid"],
            row["owner_uid"],
            cast(Literal["Name", "Text"], row["field"]),
        )
        key = ((project.parent / row["source_file"]).resolve(), selector)
        _check_field_context(row.get("net_id"), key, trace, targets)
        decision = (row["old_value"], row["new_value"] or None)
        if key in result and result[key] != decision:
            raise ValueError("Conflicting source-field decisions")
        result[key] = decision
    return result


def _check_field_context(
    net_id: str | None,
    key: tuple[Path, AltiumSchematicFieldSelector],
    trace: AltiumSchematicSourceTrace,
    targets: Mapping[str, str],
) -> None:
    if not net_id:
        return
    if net_id not in targets:
        raise ValueError("Field decision net_id is not selected")
    if not any(
        (field.document_path, field.selector) == key
        for field in trace.fields_for_net(net_id)
    ):
        raise ValueError("Field decision does not contribute to its net_id")


def _resolve_net_names(
    trace: AltiumSchematicSourceTrace, mapping: Sequence[_NetRename]
) -> dict[str, str]:
    targets: dict[str, str] = {}
    for request in mapping:
        matches = [
            net
            for net in trace.nets
            if net.name == request.old_name
            and (request.net_id is None or net.id == request.net_id)
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Name and optional net_id must select one scoped net: {request.old_name}"
            )
        if matches[0].id in targets:
            raise ValueError("Duplicate selected net_id in rename intent")
        targets[matches[0].id] = request.new_name
    _reject_new_duplicate_names(trace, targets)
    return targets


def _reject_new_duplicate_names(
    trace: AltiumSchematicSourceTrace, targets: Mapping[str, str]
) -> None:
    before: dict[str, set[str]] = {}
    after: dict[str, set[str]] = {}
    for net in trace.nets:
        before.setdefault((net.name or "").casefold(), set()).add(net.id)
        after.setdefault((targets.get(net.id, net.name) or "").casefold(), set()).add(
            net.id
        )
    if any(
        len(members) > 1 and not members.issubset(before.get(name, set()))
        for name, members in after.items()
    ):
        raise ValueError(
            "Rename introduces duplicate resolved names requiring scoped review"
        )


def _preview_field(
    source: AltiumSchematicSourceField,
    old: str,
    new: str,
    rename_interfaces: bool,
    decision: tuple[str, str | None] | None,
    net_id: str,
) -> _PreviewField:
    supported = source.selector.object_kind in (
        "port",
        "sheet_entry",
        "net_label",
        "power_port",
        "harness_entry",
    )
    if decision is not None:
        row = _decided_field(source, old, decision, net_id)
        if supported or row.decision == "keep":
            return row
    if not supported:
        return _PreviewField(source, old, None, "unsupported", net_id)
    if source.selector.object_kind in ("port", "sheet_entry") and not rename_interfaces:
        return _PreviewField(source, old, None, "keep", net_id)
    if source.raw_value != old or any(
        row.effective_value != source.raw_value for row in source.occurrences
    ):
        return _PreviewField(source, old, None, "review", net_id)
    return _PreviewField(source, old, new, "rename", net_id)


def _decided_field(
    source: AltiumSchematicSourceField,
    old: str,
    decision: tuple[str, str | None],
    net_id: str,
) -> _PreviewField:
    if decision[0] != source.raw_value:
        raise ValueError("Field decision's expected old value is stale")
    value = decision[1]
    action = "rename" if value is not None and value != source.raw_value else "keep"
    return _PreviewField(source, old, value, action, net_id)


def preview_schematic_refactor(
    project: Path,
    rename_map: Path,
    *,
    rename_interfaces: bool = False,
    field_map: Path | None = None,
) -> SchematicRefactorPreview:
    """Discover exact source fields; port/entry and differing-name choices are explicit."""
    project = project.resolve()
    if project.suffix.lower() != ".prjpcb":
        raise ValueError("First-stage refactor requires a PrjPcb")
    mapping = _net_rename_map(rename_map, project)
    if not mapping:
        raise ValueError("Rename CSV has no rows for the selected project")
    return _preview_project(project, mapping, rename_interfaces, field_map)


def _validate_untouched_baseline_intent(
    mapping: Sequence[_NetRename],
    rows: tuple[_PreviewField, ...],
    explicit_only: bool,
) -> None:
    if (
        any(request.old_name != request.new_name for request in mapping)
        or any(row.decision == "rename" for row in rows)
        or not explicit_only
    ):
        raise ValueError("Untouched diagnostic baseline requires retain-only intent")


def _preview_project(
    project: Path,
    mapping: Sequence[_NetRename],
    rename_interfaces: bool,
    field_map: Path | None,
    projects: Sequence[Path] | None = None,
    *,
    simulate: bool = True,
    typed_decisions: Mapping[
        tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]
    ]
    | None = None,
    explicit_only: bool = False,
    allow_untouched_baseline: bool = False,
) -> SchematicRefactorPreview:
    design = AltiumDesign.from_prjpcb(project)
    trace = trace_schematic_source_fields(design)
    if not allow_untouched_baseline:
        _require_refactor_compilation(design)
    if trace.gaps:
        raise ValueError(
            "Incomplete refactor source/identity coverage: " + "; ".join(trace.gaps)
        )
    targets = _resolve_net_names(trace, mapping)
    decisions = (
        _field_decisions(field_map, project, trace, targets, projects)
        if typed_decisions is None
        else typed_decisions
    )
    rows = _preview_rows(trace, targets, decisions, rename_interfaces, explicit_only)
    if allow_untouched_baseline:
        _validate_untouched_baseline_intent(mapping, rows, explicit_only)
    used = {(row.source.document_path, row.source.selector) for row in rows}
    if set(decisions) - used:
        raise ValueError(
            "Field decision does not select a contributor of the requested nets"
        )
    issues = _preview_issues(rows, trace, targets, allow_retained_names=explicit_only)
    hashes = {
        path: sha256(path.read_bytes()).hexdigest()
        for path in _project_files(project, design)
    }
    preview = SchematicRefactorPreview(project, trace, rows, targets, issues, hashes)
    if simulate and not issues:
        try:
            _preflight_effects(preview, _checked_edits(preview))
        except SchematicRefactorValidationError as error:
            preview = SchematicRefactorPreview(
                project, trace, rows, targets, (str(error),), hashes
            )
    return preview


def _preview_rows(
    trace: AltiumSchematicSourceTrace,
    targets: Mapping[str, str],
    decisions: Mapping[
        tuple[Path, AltiumSchematicFieldSelector], tuple[str, str | None]
    ],
    rename_interfaces: bool,
    explicit_only: bool = False,
) -> tuple[_PreviewField, ...]:
    rows: list[_PreviewField] = []
    for net in trace.nets:
        if net.id not in targets:
            continue
        for source in trace.fields_for_net(net.id):
            key = (source.document_path, source.selector)
            row = _preview_field(
                source,
                net.name or "",
                targets[net.id],
                rename_interfaces,
                decisions.get(key, (source.raw_value, None))
                if explicit_only
                else decisions.get(key),
                net.id,
            )
            rows.append(row)
    return tuple(rows)


def _preview_issues(
    rows: tuple[_PreviewField, ...],
    trace: AltiumSchematicSourceTrace,
    targets: Mapping[str, str],
    *,
    allow_retained_names: bool = False,
) -> tuple[str, ...]:
    issues: list[str] = []
    for row in rows:
        source = row.source
        if row.decision in ("review", "unsupported"):
            issues.append(
                f"{source.document_path.name} {source.selector.object_uid}: {row.decision}"
            )
        if _unselected_impact(row, targets):
            issues.append(
                f"{source.selector.object_uid}: source edit also affects an unselected net"
            )
    renamed = {row.net_id for row in rows if row.decision == "rename"}
    for net in trace.nets:
        if (
            net.id in targets
            and net.id not in renamed
            and not (allow_retained_names and targets[net.id] == net.name)
        ):
            issues.append(f"{net.name}: no selected authored rename")
    return tuple(dict.fromkeys(issues))


def _unselected_impact(row: _PreviewField, targets: Mapping[str, str]) -> bool:
    return row.decision == "rename" and any(
        occurrence.net_id not in targets for occurrence in row.source.occurrences
    )


def write_schematic_refactor_preview(
    preview: SchematicRefactorPreview, path: Path
) -> None:
    """Write editable decisions. Blank new_value retains a name when supplied back."""
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=_FIELD_COLUMNS)
        writer.writeheader()
        for row in preview.rows:
            writer.writerow(
                {
                    "project": _csv_project_path(preview.project, path.parent),
                    "net_id": row.net_id,
                    "resolved_name": row.resolved_name,
                    "source_file": str(
                        row.source.document_path.relative_to(preview.project.parent)
                    ),
                    **asdict(row.source.selector),
                    "old_value": row.source.raw_value,
                    "new_value": row.new_value or "",
                    "proposal": row.decision,
                }
            )


def write_schematic_net_inventory(project: Path, path: Path) -> None:
    """List existing Design-local net IDs for scoped CSV selection."""
    projects = _resolved_projects(project)
    rows = [
        row for child in projects for row in _net_inventory_rows(child, path.parent)
    ]
    with path.open("x", encoding="utf-8", newline="") as stream:
        columns: tuple[str, ...] = (
            "project",
            "net_id",
            "net_name",
            "terminal_count",
            "source_files",
        )
        writer: csv.DictWriter[str] = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _net_inventory_rows(project: Path, csv_folder: Path) -> list[dict[str, object]]:
    design = AltiumDesign.from_prjpcb(project)
    _project_files(project, design)
    trace = trace_schematic_source_fields(design)
    _require_refactor_compilation(design)
    if trace.gaps:
        raise ValueError("Incomplete net inventory coverage: " + "; ".join(trace.gaps))
    return [
        {
            "project": _csv_project_path(project, csv_folder),
            "net_id": net.id,
            "net_name": net.name or "",
            "terminal_count": len(net.terminal_ids),
            "source_files": ";".join(
                sorted(
                    {
                        str(field.document_path.relative_to(project.parent))
                        for field in trace.fields_for_net(net.id)
                    }
                )
            ),
        }
        for net in trace.nets
    ]


def _declared_project_document_path(project: Path, raw_path: str) -> Path | None:
    path = declared_dependency_path(project, raw_path)
    suffix = path.suffix.casefold()
    if suffix == ".harness":
        return None
    if suffix == ".schdoc" and not path.is_relative_to(project.parent):
        raise ValueError(
            "First-stage refactor requires project-local source documents"
        )
    if not path.is_file():
        if suffix != ".schdoc":
            return None
        raise ValueError(f"Referenced project document missing: {path}")
    return path


def _project_files(
    project: Path,
    design: AltiumDesign,
    *,
    schematic_paths: set[Path] | None = None,
) -> tuple[Path, ...]:
    assert design.project is not None
    files = {project}
    for suffix in (".Annotation", ".PrjPcbStructure"):
        companion = declared_dependency_path(project, project.with_suffix(suffix).name)
        if companion.is_file():
            files.add(companion)
    schematics = (
        _loaded_schematic_paths(design) if schematic_paths is None else schematic_paths
    )
    files.update(schematics)
    harness_siblings = _generated_harness_paths(project, design, schematics)
    for document in design.project.documents:
        resolved = _declared_project_document_path(project, document["path"])
        if resolved is not None:
            files.add(resolved)
    if any(not path.resolve().is_relative_to(project.parent) for path in schematics):
        raise ValueError("First-stage refactor requires project-local sources")
    _require_supported_harness_files(harness_siblings)
    return tuple(sorted(files))


def _loaded_schematic_paths(design: AltiumDesign) -> set[Path]:
    return {
        doc.filepath.resolve() for doc in design.schdocs if doc.filepath is not None
    }


def _generated_harness_paths(
    project: Path, design: AltiumDesign, schematics: set[Path]
) -> set[Path]:
    assert design.project is not None
    siblings = {path.with_suffix(".Harness") for path in schematics}
    for document in design.project.documents:
        path = project.parent / document["path"].replace("\\", "/")
        if path.suffix.casefold() != ".harness":
            continue
        matching_path = path.parent.resolve() / path.with_suffix(".Harness").name
        if matching_path not in siblings:
            raise ValueError(
                "Custom Harness definitions are not qualified for refactoring"
            )
        siblings.add(path)
    if any(not path.resolve().is_relative_to(project.parent) for path in siblings):
        raise ValueError("First-stage refactor requires project-local sources")
    return siblings


def _require_supported_harness_files(siblings: set[Path]) -> None:
    for path in siblings:
        if path.is_file() and _has_locked_harness_rows(path):
            raise ValueError(
                "Locked Harness definitions are not qualified for refactoring"
            )


def _has_locked_harness_rows(path: Path) -> bool:
    # HarnessFileReader uses the same BOM-aware ANSI StreamReader as project text.
    data = path.read_bytes()
    encoding = "cp1252"
    for marker, codec in (
        (b"\xff\xfe\x00\x00", "utf-32"),
        (b"\x00\x00\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
        (b"\xef\xbb\xbf", "utf-8-sig"),
    ):
        if data.startswith(marker):
            encoding = codec
            break
    return any(
        line.lstrip().casefold().startswith("locked;") and "=" in line
        for line in data.decode(encoding, errors="replace").splitlines()
    )


def _checked_edits(
    preview: SchematicRefactorPreview,
) -> dict[Path, tuple[AltiumSchematicFieldRename, ...]]:
    grouped: dict[
        Path, dict[AltiumSchematicFieldSelector, AltiumSchematicFieldRename]
    ] = {}
    for row in preview.rows:
        if row.decision != "rename" or row.new_value is None:
            continue
        edit = AltiumSchematicFieldRename(
            row.source.selector, row.source.raw_value, row.new_value
        )
        edits = grouped.setdefault(row.source.document_path, {})
        if edit.selector in edits and edits[edit.selector] != edit:
            raise ValueError("Conflicting decisions for one authored field")
        edits[edit.selector] = edit
    from altium_monkey import AltiumSchDoc

    result = {path: tuple(edits.values()) for path, edits in grouped.items()}
    for path, edits in result.items():
        validate_schematic_field_renames(AltiumSchDoc(path), edits)
    return result


def _verify_staged(preview: SchematicRefactorPreview, staged_project: Path) -> None:
    _verify_prepared(
        preview, AltiumDesign.from_prjpcb(staged_project), staged_project.parent
    )


def _require_refactor_compilation(design: AltiumDesign) -> None:
    # Native reporting severity is configurable. A reported broken hierarchy
    # binding is a structural refactor failure even when another path joins pins.
    broken_interface = {
        "sheet_entry_not_linked_to_port",
        "port_not_linked_to_sheet_symbol",
    }
    compiled = design.compile()
    failures = [
        row.code
        for row in compiled.diagnostics
        if row.severity == "error" or row.code in broken_interface
    ]
    if failures:
        raise SchematicRefactorValidationError(
            "Schematic compilation is not qualified for refactoring: "
            + ", ".join(dict.fromkeys(failures))
        )
    if compiled.summary.has_errors:
        raise SchematicRefactorValidationError(
            "Schematic compilation has errors on compiled owners"
        )


def _verify_prepared(
    preview: SchematicRefactorPreview, design: AltiumDesign, source_root: Path
) -> None:
    after = trace_schematic_source_fields(design)
    _require_refactor_compilation(design)
    if after.gaps:
        raise SchematicRefactorValidationError(
            "Predicted or staged source/identity coverage is incomplete"
        )
    expected = {
        net.id: (preview.net_names.get(net.id, net.name), net.terminal_ids)
        for net in preview.trace.nets
    }
    actual = {net.id: (net.name, net.terminal_ids) for net in after.nets}
    if actual != expected:
        raise SchematicRefactorValidationError(
            "Refactor changes resolved names or connectivity (possible net-name collision)"
        )
    fields = {
        (
            field.document_path.relative_to(source_root),
            field.selector,
        ): field.raw_value
        for field in after.fields
    }
    for row in preview.rows:
        key = (
            row.source.document_path.relative_to(preview.project.parent),
            row.source.selector,
        )
        expected_value = (
            row.new_value if row.decision == "rename" else row.source.raw_value
        )
        if fields.get(key) != expected_value:
            raise SchematicRefactorValidationError(
                "Staged authored field readback differs from reviewed intent"
            )


def _validate_preview_source(preview: SchematicRefactorPreview) -> None:
    design = AltiumDesign.from_prjpcb(preview.project)
    files = _project_files(preview.project, design)
    if set(files) != set(preview.source_hashes):
        raise ValueError("Source dependencies changed since preview")
    fresh = trace_schematic_source_fields(design)
    if fresh != preview.trace:
        raise ValueError("Source changed since preview")
    if any(
        sha256(path.read_bytes()).hexdigest() != digest
        for path, digest in preview.source_hashes.items()
    ):
        raise ValueError("Source bytes changed since preview")


def _preflight_effects(
    preview: SchematicRefactorPreview,
    edits: Mapping[Path, tuple[AltiumSchematicFieldRename, ...]],
) -> None:
    design = AltiumDesign.from_prjpcb(preview.project)
    documents = {
        doc.filepath.resolve(): doc
        for doc in design.schdocs
        if doc.filepath is not None
    }
    for path, changes in edits.items():
        rename_schematic_source_fields(documents[path], changes)
    _verify_prepared(preview, design, preview.project.parent)


def _verify_authored_records(
    preview: SchematicRefactorPreview,
    staged_project: Path,
    edits: Mapping[Path, tuple[AltiumSchematicFieldRename, ...]],
) -> None:
    from altium_monkey import AltiumSchDoc

    for path, digest in preview.source_hashes.items():
        staged = staged_project.parent / project_relative_path(path, preview.project)
        if path not in edits:
            if sha256(staged.read_bytes()).hexdigest() != digest:
                raise ValueError("An unedited project file changed during staging")
            continue
        expected = _expected_authored_records(path, edits[path])
        actual = [
            record.serialize_to_record() for record in AltiumSchDoc(staged).all_objects
        ]
        if actual != expected:
            raise ValueError(
                "Unrelated authored facts changed while writing staged sheets"
            )


def _expected_authored_records(
    path: Path, edits: tuple[AltiumSchematicFieldRename, ...]
) -> list[dict[str, object]]:
    from altium_monkey import AltiumSchDoc

    expected: list[dict[str, object]] = [
        dict(record.serialize_to_record()) for record in AltiumSchDoc(path).all_objects
    ]
    changes = {edit.selector.object_uid: edit for edit in edits}
    for record in expected:
        uid = next(
            (value for key, value in record.items() if key.casefold() == "uniqueid"), ""
        )
        edit = changes.get(str(uid))
        if edit is not None:
            key = next(
                key
                for key in record
                if key.casefold() == edit.selector.field.casefold()
            )
            record[key] = edit.new_value
    return expected


def apply_schematic_refactor(preview: SchematicRefactorPreview, output: Path) -> Path:
    """Preflight, stage through ordered MCO, reopen and verify; preserve originals."""
    if preview.issues:
        raise ValueError("Unresolved preview: " + "; ".join(preview.issues))
    output = output.resolve()
    staging_root = common_staging_root(
        (*preview.source_hashes, *declared_project_paths(preview.project))
    )
    if output.exists() or output.is_relative_to(staging_root):
        raise ValueError(
            "Apply output must be a fresh directory outside the source project"
        )
    _validate_preview_source(preview)
    edits = _checked_edits(preview)
    _preflight_effects(preview, edits)
    operations = _mco_operations(
        preview.source_hashes, edits, staging_root, output / "candidate"
    )
    output.mkdir(parents=True)
    write_schematic_refactor_preview(preview, output / "preview.csv")
    _execute_staged_mco(operations, output)
    staged_project = output / "candidate" / preview.project.relative_to(staging_root)
    _verify_staged(preview, staged_project)
    _verify_authored_records(preview, staged_project, edits)
    _regenerate_harness_files(staged_project)
    (output / "verified.txt").write_text(
        "Verified authored names and source-qualified fixed-terminal partitions. PCB synchronization was not performed.\n",
        encoding="utf-8",
    )
    return staged_project


def _mco_operations(
    files: Sequence[Path] | Mapping[Path, str],
    edits: Mapping[Path, tuple[AltiumSchematicFieldRename, ...]],
    source_root: Path,
    candidate: Path,
) -> list[dict[str, object]]:
    operations: list[dict[str, object]] = []
    for path in files:
        destination = candidate / path.relative_to(source_root)
        operations.append(
            {
                "op": "file.copy",
                "args": {"source": str(path), "destination": str(destination)},
            }
        )
    for path, changes in edits.items():
        destination = candidate / path.relative_to(source_root)
        operations.append(
            {
                "op": "schdoc.rename_source_fields",
                "args": {
                    "file": str(destination),
                    "overwrite": True,
                    "edits": [
                        {
                            **asdict(edit.selector),
                            "old_value": edit.old_value,
                            "new_value": edit.new_value,
                        }
                        for edit in changes
                    ],
                },
            }
        )
    return operations


def _execute_staged_mco(operations: Sequence[dict[str, object]], output: Path) -> None:
    mco_path = output / "refactor.mco.json"
    mco_path.write_text(
        json.dumps(
            {"schema": "altium_cruncher.mco.a0", "operations": operations}, indent=2
        ),
        encoding="utf-8",
    )
    result = execute_mco_file(mco_path)
    if not result.ok:
        raise ValueError("Staged MCO execution failed; isolated outputs are unverified")


def _regenerate_harness_files(project: Path) -> None:
    design = AltiumDesign.from_prjpcb(project)
    for document in design.schdocs:
        assert document.filepath is not None
        path = document.filepath.with_suffix(".Harness")
        if not path.resolve().is_relative_to(project.parent):
            raise ValueError("Generated Harness output must be project-local")
        data = render_schematic_harness_file(document)
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(data)
            if path.read_bytes() != data:
                raise ValueError("Generated Harness file readback differs")
