"""Monkey Change Order execution helpers for altium_cruncher."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from altium_cruncher.config_json import render_commented_jsonc

from altium_cruncher.contracts.mco import (
    mco_metadata,
    mco_default,
    mco_model_default,
    validate_execution_envelope,
    validate_builtin_args,
)

MCO_SCHEMA = str(mco_metadata()["schema"])
JsonObject = dict[str, object]


DocumentLoader = Callable[[Path], object]
DocumentSaver = Callable[[object, Path], None]


@dataclass(slots=True)
class _CachedDocument:
    document: object
    output_file: Path
    save: DocumentSaver
    dirty: bool = False


@dataclass(slots=True)
class McoDocumentSession:
    """Run-scoped cache for CAD documents mutated by MCO operations."""

    _documents: dict[tuple[str, Path], _CachedDocument] = field(default_factory=dict)

    def open_for_mutation(
        self,
        kind: str,
        input_file: Path,
        output_file: Path,
        *,
        load: DocumentLoader,
        save: DocumentSaver,
    ) -> object:
        input_path = input_file.resolve()
        output_path = output_file.resolve()
        output_key = (kind, output_path)
        cached_output = self._documents.get(output_key)
        if cached_output is not None:
            return cached_output.document

        if input_path != output_path:
            self.flush_path(kind, input_path)

        input_key = (kind, input_path)
        cached_input = self._documents.get(input_key)
        if cached_input is not None and input_path == output_path:
            return cached_input.document

        document = load(input_path)
        self._documents[output_key] = _CachedDocument(
            document=document,
            output_file=output_path,
            save=save,
        )
        return document

    def create_for_mutation(
        self,
        kind: str,
        output_file: Path,
        *,
        document: object,
        save: DocumentSaver,
        dirty: bool = True,
    ) -> object:
        output_path = output_file.resolve()
        for key in list(self._documents):
            if key == (kind, output_path):
                del self._documents[key]
        self._documents[(kind, output_path)] = _CachedDocument(
            document=document,
            output_file=output_path,
            save=save,
            dirty=dirty,
        )
        return document

    def mark_dirty(self, kind: str, output_file: Path) -> None:
        key = (kind, output_file.resolve())
        cached = self._documents.get(key)
        if cached is None:
            raise ValueError(f"MCO document is not open: {output_file}")
        cached.dirty = True

    def flush_path(self, kind: str, output_file: Path) -> None:
        cached = self._documents.get((kind, output_file.resolve()))
        if cached is not None:
            self._flush_cached(cached)

    def flush_all(self) -> None:
        for cached in self._documents.values():
            self._flush_cached(cached)

    def invalidate_paths(self, paths: Sequence[Path]) -> None:
        resolved = {path.resolve() for path in paths}
        for key in list(self._documents):
            if key[1] in resolved:
                del self._documents[key]

    def _flush_cached(self, cached: _CachedDocument) -> None:
        if not cached.dirty:
            return
        cached.output_file.parent.mkdir(parents=True, exist_ok=True)
        cached.save(cached.document, cached.output_file)
        cached.dirty = False


@dataclass(frozen=True, slots=True)
class McoExecutionContext:
    """Runtime context shared by MCO operations."""

    work_dir: Path
    dry_run: bool = False
    document_session: McoDocumentSession = field(
        default_factory=McoDocumentSession,
        compare=False,
        repr=False,
    )
    progress_callback: Callable[[str, object], None] | None = field(
        default=None,
        compare=False,
        repr=False,
    )

    def emit_progress(self, event: str, payload: object) -> None:
        """Forward an optional progress event to a caller-supplied callback."""
        if self.progress_callback is not None:
            self.progress_callback(event, payload)

    def open_document_for_mutation(
        self,
        kind: str,
        input_file: Path,
        output_file: Path,
        *,
        load: DocumentLoader,
        save: DocumentSaver,
    ) -> object:
        """Open or reuse a CAD document for this MCO run."""
        return self.document_session.open_for_mutation(
            kind,
            input_file,
            output_file,
            load=load,
            save=save,
        )

    def create_document_for_mutation(
        self,
        kind: str,
        output_file: Path,
        *,
        document: object,
        save: DocumentSaver,
        dirty: bool = True,
    ) -> object:
        """Seed the run-scoped mutation cache with a newly-created document."""
        return self.document_session.create_for_mutation(
            kind,
            output_file,
            document=document,
            save=save,
            dirty=dirty,
        )

    def mark_document_dirty(self, kind: str, output_file: Path) -> None:
        """Mark a run-scoped document dirty so it is flushed on exit."""
        self.document_session.mark_dirty(kind, output_file)

    def flush_documents(self) -> None:
        """Flush all dirty run-scoped documents."""
        for cached in self.document_session._documents.values():
            if cached.dirty:
                self.emit_progress("stage", f"Saving {cached.output_file.name}...")
        self.document_session.flush_all()

    def flush_document(self, kind: str, output_file: Path) -> None:
        """Flush one dirty run-scoped document, if it is open."""
        self.document_session.flush_path(kind, output_file)

    def invalidate_documents(self, paths: Sequence[Path]) -> None:
        """Forget cached documents after an operation rewrites them directly."""
        self.document_session.invalidate_paths(paths)


@dataclass(frozen=True, slots=True)
class McoOperationSpec:
    """One parsed MCO operation."""

    operation_id: str
    op: str
    args: JsonObject
    on_fail: str | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class McoOperationResult:
    """Result from one MCO operation."""

    operation_id: str
    op: str
    status: str
    message: str
    outputs: JsonObject
    error: str | None = None

    @property
    def is_ok(self) -> bool:
        return self.status == "ok"

    @classmethod
    def succeeded(
        cls,
        spec: McoOperationSpec,
        message: str,
        *,
        outputs: Mapping[str, object] | None = None,
    ) -> "McoOperationResult":
        return cls(
            operation_id=spec.operation_id,
            op=spec.op,
            status="ok",
            message=message,
            outputs=dict(outputs or {}),
        )

    @classmethod
    def failed(
        cls,
        spec: McoOperationSpec,
        message: str,
        *,
        error: str | None = None,
        outputs: Mapping[str, object] | None = None,
    ) -> "McoOperationResult":
        return cls(
            operation_id=spec.operation_id,
            op=spec.op,
            status="fail",
            message=message,
            outputs=dict(outputs or {}),
            error=error or message,
        )

    def to_dict(self) -> JsonObject:
        payload: JsonObject = {
            "op": self.op,
            "id": self.operation_id,
            "status": self.status,
            "message": self.message,
            "outputs": dict(self.outputs),
        }
        if self.error is not None:
            payload["error"] = self.error
        return payload


@dataclass(frozen=True, slots=True)
class McoExecutionResult:
    """Top-level MCO execution report."""

    ok: bool
    dry_run: bool
    results: tuple[McoOperationResult, ...]

    def to_dict(self) -> JsonObject:
        return {
            "schema": MCO_SCHEMA,
            "ok": self.ok,
            "dry_run": self.dry_run,
            "results": [result.to_dict() for result in self.results],
        }


McoOperationHandler = Callable[
    [McoOperationSpec, McoExecutionContext],
    McoOperationResult,
]


@dataclass(frozen=True, slots=True)
class McoOperationInfo:
    """Public metadata for one supported MCO operation."""

    name: str
    handler: McoOperationHandler
    group: str
    summary: str
    required_args: tuple[str, ...] = ()
    optional_args: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()

    def to_dict(self) -> JsonObject:
        payload: JsonObject = {
            "op": self.name,
            "group": self.group,
            "summary": self.summary,
            "required_args": list(self.required_args),
            "optional_args": list(self.optional_args),
        }
        if self.aliases:
            payload["aliases"] = list(self.aliases)
        return payload


def mco_operation(
    op: str,
    operation_id: str,
    message: str,
    args: Mapping[str, object] | None = None,
    *,
    on_fail: str | None = None,
) -> JsonObject:
    """Build an MCO operation object using the canonical field order."""
    payload: JsonObject = {
        "op": op,
        "id": operation_id,
        "message": message,
        "args": dict(args or {}),
    }
    if on_fail is not None:
        payload["on_fail"] = on_fail
    return payload


def strip_jsonc_comments(text: str) -> str:
    """Remove JSONC comments while preserving quoted string contents."""
    output: list[str] = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        char = text[index]
        next_char = text[index + 1] if index + 1 < len(text) else ""
        if in_string:
            output.append(char)
            escaped, in_string = _jsonc_string_state(char, escaped, in_string)
            index += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            index += 1
            continue
        if char == "/" and next_char == "/":
            index = _skip_line_comment(text, index + 2)
            continue
        if char == "/" and next_char == "*":
            index = _skip_block_comment(text, index + 2)
            continue
        output.append(char)
        index += 1
    return "".join(output)


def strip_jsonc_trailing_commas(text: str) -> str:
    """Remove trailing object/array commas outside quoted strings."""
    output: list[str] = []
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            output.append(char)
            escaped, in_string = _jsonc_string_state(char, escaped, in_string)
            continue
        if char == '"':
            in_string = True
            output.append(char)
            continue
        if char in "]}":
            _drop_trailing_comma(output)
        output.append(char)
    return "".join(output)


def loads_jsonc(text: str) -> object:
    """Load JSON with comments and trailing commas."""
    without_comments = strip_jsonc_comments(text)
    normalized = strip_jsonc_trailing_commas(without_comments)
    return json.loads(normalized)


def load_jsonc_file(path: Path | str) -> object:
    """Load a JSONC file from disk."""
    input_path = Path(path)
    return loads_jsonc(input_path.read_text(encoding="utf-8-sig"))


def parse_mco_operations(payload: object) -> list[McoOperationSpec]:
    """Parse a root MCO document or raw operation array."""
    validate_execution_envelope(payload)
    raw_operations = _raw_operation_items(payload)
    operations = [
        _parse_mco_operation(raw_operation, index)
        for index, raw_operation in enumerate(raw_operations, start=1)
    ]
    _validate_operation_ids(operations)
    return operations


def execute_mco_file(
    path: Path | str,
    *,
    dry_run: bool = False,
    registry: Mapping[str, McoOperationHandler] | None = None,
) -> McoExecutionResult:
    """Load and execute an MCO file."""
    input_path = Path(path).resolve()
    context = McoExecutionContext(work_dir=input_path.parent, dry_run=dry_run)
    return execute_mco(load_jsonc_file(input_path), context, registry=registry)


def execute_mco(
    payload: object,
    context: McoExecutionContext,
    *,
    registry: Mapping[str, McoOperationHandler] | None = None,
) -> McoExecutionResult:
    """Execute an already-loaded MCO payload."""
    operations = parse_mco_operations(payload)
    handlers = dict(DEFAULT_MCO_OPERATIONS)
    if registry is not None:
        handlers.update(registry)
    result = _execute_operations(operations, context, handlers)
    return _flush_context_documents(context, result)


def available_mco_operations() -> list[str]:
    """Return the registered public MCO operation names."""
    return [info.name for info in mco_operation_catalog()]


def mco_operation_catalog() -> tuple[McoOperationInfo, ...]:
    """Return public MCO operations with metadata."""
    return tuple(
        sorted(
            DEFAULT_MCO_OPERATION_INFO.values(),
            key=lambda info: (info.group, info.name),
        )
    )


def write_mco_template(path: Path | str, *, overwrite: bool = False) -> Path:
    """Write an editable JSONC MCO template."""
    output_path = Path(path)
    if output_path.exists() and not overwrite:
        raise FileExistsError(f"MCO file already exists: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(_mco_template_text(), encoding="utf-8")
    return output_path.resolve()


def _jsonc_string_state(
    char: str,
    escaped: bool,
    in_string: bool,
) -> tuple[bool, bool]:
    if escaped:
        return (False, in_string)
    if char == "\\":
        return (True, in_string)
    if char == '"':
        return (False, False)
    return (False, in_string)


def _skip_line_comment(text: str, index: int) -> int:
    while index < len(text) and text[index] not in "\r\n":
        index += 1
    return index


def _skip_block_comment(text: str, index: int) -> int:
    while index + 1 < len(text):
        if text[index] == "*" and text[index + 1] == "/":
            return index + 2
        index += 1
    return len(text)


def _drop_trailing_comma(output: list[str]) -> None:
    index = len(output) - 1
    while index >= 0 and output[index].isspace():
        index -= 1
    if index >= 0 and output[index] == ",":
        del output[index]


def _raw_operation_items(payload: object) -> list[object]:
    if isinstance(payload, list):
        return list(payload)
    return list(cast(dict[str, list[object]], payload)["operations"])


def _parse_mco_operation(payload: object, index: int) -> McoOperationSpec:
    raw = cast(dict[str, object], payload)
    return McoOperationSpec(
        operation_id=cast(str, raw.get("id") or f"op{index}"),
        op=cast(str, raw["op"]),
        args=dict(cast(dict[str, object], raw.get("args", {}))),
        on_fail=cast(str | None, raw.get("on_fail")),
        message=cast(str | None, raw.get("message")),
    )


def _validate_operation_ids(operations: Sequence[McoOperationSpec]) -> None:
    seen: set[str] = set()
    for operation in operations:
        if operation.operation_id in seen:
            raise ValueError(f"Duplicate MCO operation id: {operation.operation_id}")
        seen.add(operation.operation_id)


def _execute_operations(
    operations: Sequence[McoOperationSpec],
    context: McoExecutionContext,
    handlers: Mapping[str, McoOperationHandler],
) -> McoExecutionResult:
    results: list[McoOperationResult] = []
    index_by_id = {
        operation.operation_id: index for index, operation in enumerate(operations)
    }
    index = 0
    steps = 0
    while index < len(operations):
        steps += 1
        if steps > len(operations):
            return _control_flow_result(context, results, "MCO on_fail loop detected")
        operation = operations[index]
        result = _run_operation(operation, context, handlers)
        results.append(result)
        if result.is_ok:
            index += 1
            continue
        if operation.on_fail is None:
            return McoExecutionResult(False, context.dry_run, tuple(results))
        if operation.on_fail not in index_by_id:
            message = f"MCO on_fail target not found: {operation.on_fail}"
            return _control_flow_result(context, results, message)
        index = index_by_id[operation.on_fail]
    return McoExecutionResult(True, context.dry_run, tuple(results))


def _control_flow_result(
    context: McoExecutionContext,
    results: list[McoOperationResult],
    message: str,
) -> McoExecutionResult:
    spec = McoOperationSpec("mco-control-flow", "mco.control-flow", {})
    results.append(McoOperationResult.failed(spec, message))
    return McoExecutionResult(False, context.dry_run, tuple(results))


def _flush_context_documents(
    context: McoExecutionContext,
    result: McoExecutionResult,
) -> McoExecutionResult:
    if context.dry_run:
        return result
    try:
        context.flush_documents()
    except Exception as exc:
        spec = McoOperationSpec("mco-flush", "mco.flush", {})
        flush_result = McoOperationResult.failed(
            spec,
            "MCO document flush failed",
            error=str(exc),
        )
        return McoExecutionResult(
            False,
            result.dry_run,
            (*result.results, flush_result),
        )
    return result


def _run_operation(
    spec: McoOperationSpec,
    context: McoExecutionContext,
    handlers: Mapping[str, McoOperationHandler],
) -> McoOperationResult:
    handler = handlers.get(spec.op)
    if handler is None:
        return McoOperationResult.failed(spec, f"Unknown MCO operation: {spec.op}")
    try:
        if not context.dry_run and handler is DEFAULT_MCO_OPERATIONS.get(spec.op):
            if spec.op == "pcbdoc.create":
                _check_pcbdoc_stack_inputs(spec.args)
            spec = replace(spec, args=validate_builtin_args(spec.op, spec.args))
        return handler(spec, context)
    except Exception as exc:
        return McoOperationResult.failed(
            spec,
            f"MCO operation failed: {spec.operation_id}",
            error=str(exc),
        )


def _op_message(
    spec: McoOperationSpec,
    _context: McoExecutionContext,
) -> McoOperationResult:
    text = _optional_string(spec.args, "text", spec.message or "")
    return McoOperationResult.succeeded(spec, text or "message")


def _op_fail(
    spec: McoOperationSpec,
    _context: McoExecutionContext,
) -> McoOperationResult:
    text = (
        _optional_string(spec.args, "message", spec.message or "requested failure")
        or "requested failure"
    )
    return McoOperationResult.failed(spec, text)


def _op_project_create(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    file_path = _required_path(spec.args, "file", context)
    project_name = (
        _optional_string(spec.args, "name", mco_default("project.create", "name"))
        or _optional_string(
            spec.args, "project_name", mco_default("project.create", "project_name")
        )
        or file_path.stem
    )
    overwrite = _optional_bool(
        spec.args, "overwrite", mco_default("project.create", "overwrite")
    )
    if file_path.exists() and not overwrite:
        return McoOperationResult.failed(spec, f"Output already exists: {file_path}")
    outputs = {"project": str(file_path.resolve())}
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or "project create dry run",
            outputs=outputs,
        )

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    context.invalidate_documents([file_path])
    file_path.parent.mkdir(parents=True, exist_ok=True)
    AltiumPrjPcb.create_minimal(project_name).save(file_path)
    context.invalidate_documents([file_path])
    return McoOperationResult.succeeded(
        spec,
        spec.message or "created project",
        outputs=outputs,
    )


def _op_project_add_document(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    document = _required_string(spec.args, "document", spec.op)
    unique_id = _optional_string(
        spec.args, "unique_id", mco_default("project.add_document", "unique_id")
    )
    normalized = document.replace("/", "\\")
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or f"add project document dry run: {document}",
            outputs={"project": str(project_file), "document": normalized},
        )
    project = _open_project_for_mutation(project_file, context)
    for existing in getattr(project, "documents", []):
        if str(existing.get("path", "")).lower() == normalized.lower():
            return McoOperationResult.succeeded(
                spec,
                spec.message or f"project document already present: {document}",
                outputs={"project": str(project_file), "document": normalized},
            )

    from altium_monkey.altium_prjpcb_builder import AltiumPrjPcbDocumentEntry

    if not context.dry_run:
        entry = AltiumPrjPcbDocumentEntry.create(
            normalized,
            unique_id=unique_id,
        )
        project.documents.append(
            {
                "path": entry.path,
                "unique_id": entry.unique_id,
                "options": list(entry.options)
                if entry.options
                else [
                    ("DocumentPath", entry.path),
                    ("DocumentUniqueId", entry.unique_id),
                ],
            }
        )
        context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"added project document {document}",
        outputs={"project": str(project_file), "document": normalized},
    )


def _op_project_add_parameter(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    name = _required_string(spec.args, "name", spec.op)
    value = _required_string(spec.args, "value", spec.op)
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or f"add project parameter dry run: {name}",
            outputs={"project": str(project_file), "name": name},
        )
    project = _open_project_for_mutation(project_file, context)
    project.set_parameter(name, value)
    context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"added project parameter {name}",
        outputs={"project": str(project_file), "name": name},
    )


def _op_project_add_variant(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    name = _required_string(spec.args, "name", spec.op)
    unique_id = _optional_string(
        spec.args, "unique_id", mco_default("project.add_variant", "unique_id")
    )
    allow_fabrication = _optional_bool(
        spec.args,
        "allow_fabrication",
        mco_default("project.add_variant", "allow_fabrication"),
    )
    current = _optional_bool(
        spec.args, "current", mco_default("project.add_variant", "current")
    )
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or f"add project variant dry run: {name}",
            outputs={"project": str(project_file), "name": name},
        )
    project = _open_project_for_mutation(project_file, context)
    project.add_variant(
        name,
        unique_id=unique_id,
        allow_fabrication=allow_fabrication,
        current=current,
    )
    context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"added project variant {name}",
        outputs={"project": str(project_file), "name": name},
    )


def _op_project_list_variants(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    if not context.dry_run:
        context.flush_document("prjpcb", project_file)

    from altium_cruncher.altium_cruncher_prjpcb_variants import (
        summarize_project_variants,
    )

    outputs = summarize_project_variants(project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or "listed project variants",
        outputs=outputs,
    )


def _op_project_delete_variant(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    name = _required_string(spec.args, "name", spec.op)
    project = _project_for_variant_mutation(project_file, context)

    from altium_cruncher.altium_cruncher_prjpcb_variants import (
        delete_project_variant,
    )

    outputs = {
        "project": str(project_file),
        **delete_project_variant(project, name),
    }
    if not context.dry_run:
        context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"deleted project variant {name}",
        outputs=outputs,
    )


def _op_project_rename_variant(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    name = _required_string(spec.args, "name", spec.op)
    new_name = _required_string(spec.args, "new_name", spec.op)
    project = _project_for_variant_mutation(project_file, context)

    from altium_cruncher.altium_cruncher_prjpcb_variants import (
        rename_project_variant,
    )

    outputs = {
        "project": str(project_file),
        **rename_project_variant(project, name, new_name),
    }
    if not context.dry_run:
        context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"renamed project variant {name} to {new_name}",
        outputs=outputs,
    )


def _op_project_clone_variant(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    source_name = _required_string(spec.args, "source_name", spec.op)
    name = _required_string(spec.args, "name", spec.op)
    unique_id = _optional_string(
        spec.args, "unique_id", mco_default("project.clone_variant", "unique_id")
    )
    allow_fabrication = _optional_bool_or_none(spec.args, "allow_fabrication")
    current = _optional_bool(
        spec.args, "current", mco_default("project.clone_variant", "current")
    )
    project = _project_for_variant_mutation(project_file, context)

    from altium_cruncher.altium_cruncher_prjpcb_variants import (
        clone_project_variant,
    )

    outputs = {
        "project": str(project_file),
        **clone_project_variant(
            project,
            source_name,
            name,
            unique_id=unique_id,
            allow_fabrication=allow_fabrication,
            current=current,
        ),
    }
    if not context.dry_run:
        context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"cloned project variant {source_name} to {name}",
        outputs=outputs,
    )


def _op_project_add_variant_dnp(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    variant = _required_string(spec.args, "variant", spec.op)
    designator = _required_string(spec.args, "designator", spec.op)
    unique_id = _optional_string(
        spec.args, "unique_id", mco_default("project.add_variant_dnp", "unique_id")
    )
    alternate_part = (
        _optional_string(
            spec.args,
            "alternate_part",
            mco_default("project.add_variant_dnp", "alternate_part"),
        )
        or ""
    )
    project = _project_for_variant_mutation(project_file, context)

    from altium_cruncher.altium_cruncher_prjpcb_variants import (
        add_project_variant_dnp,
    )

    outputs = {
        "project": str(project_file),
        **add_project_variant_dnp(
            project,
            project_file,
            variant=variant,
            designator=designator,
            unique_id=unique_id,
            alternate_part=alternate_part,
        ),
    }
    if not context.dry_run:
        context.mark_document_dirty("prjpcb", project_file)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"added DNP {designator} to project variant {variant}",
        outputs=outputs,
    )


def _op_project_toggle_variant_dnp(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    project_file = _required_path(spec.args, "file", context)
    variant = _required_string(spec.args, "variant", spec.op)
    designator = _required_string(spec.args, "designator", spec.op)
    unique_id = _optional_string(
        spec.args, "unique_id", mco_default("project.toggle_variant_dnp", "unique_id")
    )
    alternate_part = (
        _optional_string(
            spec.args,
            "alternate_part",
            mco_default("project.toggle_variant_dnp", "alternate_part"),
        )
        or ""
    )
    project = _project_for_variant_mutation(project_file, context)

    from altium_cruncher.altium_cruncher_prjpcb_variants import (
        toggle_project_variant_dnp,
    )

    outputs = {
        "project": str(project_file),
        **toggle_project_variant_dnp(
            project,
            project_file,
            variant=variant,
            designator=designator,
            unique_id=unique_id,
            alternate_part=alternate_part,
        ),
    }
    if not context.dry_run:
        context.mark_document_dirty("prjpcb", project_file)
    action = "marked DNP" if outputs.get("dnp") else "reverted to fitted"
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"{action} {designator} in project variant {variant}",
        outputs=outputs,
    )


def _op_schdoc_create(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    file_path = _required_path(spec.args, "file", context)
    overwrite = _optional_bool(
        spec.args, "overwrite", mco_default("schdoc.create", "overwrite")
    )
    if file_path.exists() and not overwrite:
        return McoOperationResult.failed(spec, f"Output already exists: {file_path}")
    outputs = {"schematic": str(file_path.resolve())}
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or "schematic create dry run",
            outputs=outputs,
        )

    from altium_monkey import AltiumSchDoc

    context.invalidate_documents([file_path])
    schdoc = AltiumSchDoc()
    template_path = _optional_path(spec.args, "template", context)
    if template_path is not None:
        schdoc.apply_template(
            template_path,
            apply_visual_sheet_settings=_optional_bool(
                spec.args,
                "apply_template_visual_sheet_settings",
                mco_default("schdoc.create", "apply_template_visual_sheet_settings"),
            ),
        )
    _apply_project_skeleton_schematic_sheet_style(
        schdoc,
        _optional_string(
            spec.args, "sheet_style", mco_default("schdoc.create", "sheet_style")
        ),
    )
    _apply_schematic_custom_sheet_size(
        schdoc,
        _optional_number_object(spec.args, "custom_sheet_mils", ("width", "height")),
    )
    context.create_document_for_mutation(
        "schdoc",
        file_path,
        document=schdoc,
        save=lambda document, path: getattr(document, "save")(path),
        dirty=True,
    )
    return McoOperationResult.succeeded(
        spec,
        spec.message or "created schematic",
        outputs=outputs,
    )


def _op_schlib_create(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    file_path = _required_path(spec.args, "file", context)
    overwrite = _optional_bool(
        spec.args, "overwrite", mco_default("schlib.create", "overwrite")
    )
    if file_path.exists() and not overwrite:
        return McoOperationResult.failed(spec, f"Output already exists: {file_path}")
    outputs = {"library": str(file_path.resolve())}
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or "schematic library create dry run",
            outputs=outputs,
        )

    from altium_monkey import AltiumSchLib

    context.invalidate_documents([file_path])
    schlib = AltiumSchLib()
    file_path.parent.mkdir(parents=True, exist_ok=True)
    schlib.save(file_path)
    context.invalidate_documents([file_path])
    return McoOperationResult.succeeded(
        spec,
        spec.message or "created schematic library",
        outputs=outputs,
    )


def _op_schlib_add_symbol(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    file_path = _required_path(spec.args, "file", context)
    name = _required_string(spec.args, "name", spec.op)
    description = (
        _optional_string(
            spec.args, "description", mco_default("schlib.add_symbol", "description")
        )
        or ""
    )
    outputs = {"library": str(file_path.resolve()), "symbol": name}
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or "schematic symbol add dry run",
            outputs=outputs,
        )

    schlib = _open_schlib_for_mutation(file_path, context)
    existing = getattr(schlib, "get_symbol", lambda _name: None)(name)
    if existing is not None:
        return McoOperationResult.failed(
            spec,
            f"Symbol already exists in {file_path}: {name}",
        )
    schlib.add_symbol(name, description=description)
    context.mark_document_dirty("schlib", file_path)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"added schematic symbol {name}",
        outputs=outputs,
    )


def _op_pcbdoc_create(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    file_path = _required_path(spec.args, "file", context)
    overwrite = _optional_bool(
        spec.args, "overwrite", mco_default("pcbdoc.create", "overwrite")
    )
    if file_path.exists() and not overwrite:
        return McoOperationResult.failed(spec, f"Output already exists: {file_path}")
    outputs = {"board": str(file_path.resolve())}
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or "board create dry run",
            outputs=outputs,
        )

    from tempfile import TemporaryDirectory

    from altium_monkey import AltiumPcbDoc, PcbDocBuilder

    context.invalidate_documents([file_path])
    builder = PcbDocBuilder()
    _configure_pcbdoc_builder(builder, spec.args, context)
    with TemporaryDirectory(prefix="altium-cruncher-pcbdoc-") as temp_dir:
        temp_file = Path(temp_dir) / file_path.name
        builder.save(temp_file)
        pcbdoc = AltiumPcbDoc.from_file(temp_file)
    pcbdoc.filepath = file_path
    context.create_document_for_mutation(
        "pcbdoc",
        file_path,
        document=pcbdoc,
        save=lambda document, path: getattr(document, "save")(path),
        dirty=True,
    )
    return McoOperationResult.succeeded(
        spec,
        spec.message or "created board",
        outputs=outputs,
    )


def _configure_pcbdoc_builder(
    builder: object,
    args: Mapping[str, object],
    context: McoExecutionContext,
) -> None:
    _apply_pcbdoc_layer_stack_args(builder, args, context)
    _apply_pcbdoc_mechanical_layer_args(builder, args)
    _apply_pcbdoc_geometry_args(builder, args)
    builder.set_current_view_state("2D")
    builder.set_2d_current_layer("TOP")


def _check_pcbdoc_stack_inputs(args: Mapping[str, object]) -> None:
    layer_stack_template = _optional_string(args, "layer_stack_template", None)
    rigid_stack = args.get("rigid_stack")
    stackupx_file = args.get("stackupx_file")
    configured = [
        name
        for name, value in (
            ("layer_stack_template", layer_stack_template),
            ("rigid_stack", rigid_stack),
            ("stackupx_file", stackupx_file),
        )
        if value is not None
    ]
    if len(configured) > 1:
        names = ", ".join(configured)
        raise ValueError(f"Use only one PcbDoc layer-stack input, got: {names}")


def _apply_pcbdoc_layer_stack_args(
    builder: object,
    args: Mapping[str, object],
    context: McoExecutionContext,
) -> None:
    layer_stack_template = _optional_string(args, "layer_stack_template", None)
    rigid_stack = args.get("rigid_stack")
    stackupx_file = args.get("stackupx_file")
    _check_pcbdoc_stack_inputs(args)
    if rigid_stack is not None:
        builder.set_layer_stack_document(_rigid_stack_document(rigid_stack))
    elif stackupx_file is not None:
        builder.set_layer_stack_document(
            _stackupx_layer_stack_document(args, "stackupx_file", context)
        )
    elif layer_stack_template is not None:
        builder.set_layer_stack_template(layer_stack_template)


def _apply_pcbdoc_geometry_args(builder: object, args: Mapping[str, object]) -> None:
    board_outline_mils = _optional_number_object(
        args,
        "board_outline_mils",
        ("left", "bottom", "right", "top"),
    )
    if board_outline_mils is not None:
        builder.set_outline_rectangle_mils(*board_outline_mils)
    sheet_frame_mils = _optional_number_object(
        args,
        "sheet_frame_mils",
        ("x", "y", "width", "height"),
    )
    if sheet_frame_mils is not None:
        builder.set_sheet_frame_mils(*sheet_frame_mils)
    board_origin_mils = _optional_number_object(args, "board_origin_mils", ("x", "y"))
    if board_origin_mils is not None:
        builder.set_origin_mils(*board_origin_mils)
    else:
        builder.set_origin_to_outline_lower_left()


def _open_schlib_for_mutation(
    library_file: Path,
    context: McoExecutionContext,
) -> object:
    from altium_monkey import AltiumSchLib

    return context.open_document_for_mutation(
        "schlib",
        library_file,
        library_file,
        load=lambda path: AltiumSchLib(path),
        save=lambda document, path: document.save(path),
    )


def _open_project_for_mutation(
    project_file: Path,
    context: McoExecutionContext,
) -> object:
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    return context.open_document_for_mutation(
        "prjpcb",
        project_file,
        project_file,
        load=lambda path: AltiumPrjPcb(path),
        save=lambda document, path: document.save(path),
    )


def _project_for_variant_mutation(
    project_file: Path,
    context: McoExecutionContext,
) -> object:
    if not context.dry_run:
        return _open_project_for_mutation(project_file, context)

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    return AltiumPrjPcb(project_file)


def _apply_project_skeleton_schematic_sheet_style(
    schdoc: object,
    sheet_style: str | None,
) -> None:
    if sheet_style is None:
        return

    from altium_monkey import SheetStyle

    sheet = getattr(schdoc, "sheet", None)
    if sheet is None:
        raise ValueError("Schematic document has no sheet record")
    normalized = sheet_style.strip().replace(" ", "_").replace("-", "_").upper()
    if normalized in SheetStyle.__members__:
        style = SheetStyle[normalized]
    else:
        style = SheetStyle(int(sheet_style))
    sheet.sheet_style = int(style)
    sheet.use_custom_sheet = False


def _apply_schematic_custom_sheet_size(
    schdoc: object,
    custom_sheet_mils: tuple[float, ...] | None,
) -> None:
    if custom_sheet_mils is None:
        return
    sheet = getattr(schdoc, "sheet", None)
    if sheet is None:
        raise ValueError("Schematic document has no sheet record")
    width_mils, height_mils = custom_sheet_mils
    sheet.use_custom_sheet = True
    sheet.custom_x = int(round(width_mils / 10.0))
    sheet.custom_y = int(round(height_mils / 10.0))


def _rigid_stack_document(raw_value: object) -> object:
    raw = _json_object(raw_value, "rigid_stack")
    mode = _optional_string(raw, "mode", "generated_rigid")
    if mode != "generated_rigid":
        raise ValueError(f"Unsupported rigid_stack.mode: {mode!r}")
    name = _optional_string(raw, "name", "generated-rigid") or "generated-rigid"
    copper_rows = _json_object_list(
        raw.get("copper_layers"), "rigid_stack.copper_layers"
    )
    dielectric_rows = _json_object_list(
        raw.get("dielectrics_between"),
        "rigid_stack.dielectrics_between",
    )

    from altium_monkey.altium_layer_stack_document import (
        AltiumLayerStackDocument,
        AltiumRigidCopperLayerSpec,
        AltiumRigidDielectricLayerSpec,
    )

    return AltiumLayerStackDocument.from_rigid_stack(
        name=name,
        copper_layers=tuple(
            AltiumRigidCopperLayerSpec(
                _required_string(row, "name", "rigid_stack.copper_layers[]"),
                copper_thickness_mils=_optional_number(
                    row,
                    "copper_thickness_mils",
                    1.4,
                ),
                component_placement=_optional_int(row, "component_placement", None),
                copper_orientation=_optional_int(row, "copper_orientation", None),
            )
            for row in copper_rows
        ),
        dielectrics_between=tuple(
            AltiumRigidDielectricLayerSpec(
                _required_string(row, "name", "rigid_stack.dielectrics_between[]"),
                thickness_mils=_required_number(row, "thickness_mils"),
                dielectric_constant=_required_number(row, "dielectric_constant"),
                material=_required_string(
                    row,
                    "material",
                    "rigid_stack.dielectrics_between[]",
                ),
                dielectric_type=_optional_int(row, "dielectric_type", 0) or 0,
                loss_tangent=_optional_number_or_none(row, "loss_tangent"),
            )
            for row in dielectric_rows
        ),
    )


def _stackupx_layer_stack_document(
    args: Mapping[str, object],
    field_name: str,
    context: McoExecutionContext,
) -> object:
    path = _optional_path(args, field_name, context)
    if path is None:
        raise ValueError(f"Field {field_name!r} must be a non-empty path string")

    from altium_monkey.altium_layer_stack_document import AltiumLayerStackDocument

    return AltiumLayerStackDocument.from_stackupx(path)


def _apply_pcbdoc_mechanical_layer_args(
    builder: object,
    args: Mapping[str, object],
) -> None:
    profile = _optional_string(args, "mechanical_layer_profile", None)
    if profile:
        from altium_cruncher.altium_cruncher_project_profiles import (
            mechanical_profile_args,
        )

        profile_args = mechanical_profile_args(profile)
        _apply_mechanical_layers(builder, profile_args.get("mechanical_layers"))
        _apply_mechanical_layer_pairs(
            builder,
            profile_args.get("mechanical_layer_pairs"),
        )
        _apply_mechanical_layer_kinds(
            builder,
            profile_args.get("mechanical_layer_kinds"),
        )
    _apply_mechanical_layers(builder, args.get("mechanical_layers"))
    _apply_mechanical_layer_pairs(builder, args.get("mechanical_layer_pairs"))
    _apply_mechanical_layer_kinds(builder, args.get("mechanical_layer_kinds"))


def _apply_mechanical_layers(builder: object, value: object) -> None:
    if value is None:
        return
    for row in _json_object_list(value, "mechanical_layers"):
        layer = _required_string(row, "layer", "mechanical_layers[]")
        builder.set_mechanical_layer(
            layer,
            name=_optional_string(row, "name", None),
            enabled=_optional_bool(
                row, "enabled", mco_model_default("McoMechanicalLayer", "enabled")
            ),
        )


def _apply_mechanical_layer_pairs(builder: object, value: object) -> None:
    if value is None:
        return
    for index, row in enumerate(_json_object_list(value, "mechanical_layer_pairs")):
        layer_1 = _required_string(row, "layer_1", "mechanical_layer_pairs[]")
        layer_2 = _required_string(row, "layer_2", "mechanical_layer_pairs[]")
        builder.set_mechanical_layer_pair(
            layer_1,
            layer_2,
            pair_index=_optional_int(row, "pair_index", index),
        )


def _apply_mechanical_layer_kinds(builder: object, value: object) -> None:
    if value is None:
        return
    for row in _json_object_list(value, "mechanical_layer_kinds"):
        layer = _required_string(row, "layer", "mechanical_layer_kinds[]")
        builder.set_mechanical_layer_kind(
            layer,
            _mechanical_layer_kind(row.get("kind")),
        )


def _mechanical_layer_kind(value: object) -> object:
    from altium_monkey import MechanicalLayerKind

    if isinstance(value, int):
        return MechanicalLayerKind(value)
    if not isinstance(value, str) or not value:
        raise ValueError("mechanical layer kind must be a non-empty string or integer")
    normalized = value.strip().replace("-", "_").replace(" ", "_").upper()
    return MechanicalLayerKind[normalized]


def _op_copy_file(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    source = _required_path(spec.args, "source", context)
    destination = _required_path(spec.args, "destination", context)
    overwrite = _optional_bool(
        spec.args, "overwrite", mco_default("file.copy", "overwrite")
    )
    if not source.exists():
        return McoOperationResult.failed(spec, f"Source file not found: {source}")
    if not source.is_file():
        return McoOperationResult.failed(spec, f"Source is not a file: {source}")
    same_file = destination.resolve() == source.resolve()
    if destination.exists() and not same_file and not overwrite:
        return McoOperationResult.failed(
            spec,
            f"Destination already exists: {destination}",
        )
    outputs = {
        "source": str(source.resolve()),
        "destination": str(destination.resolve()),
    }
    if context.dry_run:
        return McoOperationResult.succeeded(
            spec,
            spec.message or "file copy dry run",
            outputs=outputs,
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not same_file:
        shutil.copy2(source, destination)
    return McoOperationResult.succeeded(
        spec,
        spec.message or f"copied {source.name}",
        outputs=outputs,
    )


def _json_object(value: object, label: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return dict(value)


def _required_string(args: Mapping[str, object], name: str, label: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} field {name!r} must be a non-empty string")
    return value


def _optional_string(
    args: Mapping[str, object],
    name: str,
    default: str | None,
) -> str | None:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"Field {name!r} must be a string")
    return value


def _optional_bool(
    args: Mapping[str, object],
    name: str,
    default: bool,
) -> bool:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"Field {name!r} must be a boolean")
    return value


def _optional_bool_or_none(
    args: Mapping[str, object],
    name: str,
) -> bool | None:
    value = args.get(name)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"Field {name!r} must be a boolean")
    return value


def _optional_int(
    args: Mapping[str, object],
    name: str,
    default: int | None,
) -> int | None:
    value = args.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Field {name!r} must be an integer")
    return value


def _required_number(args: Mapping[str, object], name: str) -> float:
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Field {name!r} must be numeric")
    return float(value)


def _optional_number(
    args: Mapping[str, object],
    name: str,
    default: float,
) -> float:
    value = args.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Field {name!r} must be numeric")
    return float(value)


def _optional_number_or_none(
    args: Mapping[str, object],
    name: str,
) -> float | None:
    value = args.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Field {name!r} must be numeric")
    return float(value)


def _required_path(
    args: Mapping[str, object],
    name: str,
    context: McoExecutionContext,
) -> Path:
    raw_path = Path(_required_string(args, name, "file.copy"))
    if raw_path.is_absolute():
        return raw_path.resolve()
    return (context.work_dir / raw_path).resolve()


def _optional_path(
    args: Mapping[str, object],
    name: str,
    context: McoExecutionContext,
) -> Path | None:
    value = args.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"Field {name!r} must be a non-empty path string")
    raw_path = Path(value)
    if raw_path.is_absolute():
        return raw_path.resolve()
    return (context.work_dir / raw_path).resolve()


def _optional_number_object(
    args: Mapping[str, object],
    name: str,
    fields: Sequence[str],
) -> tuple[float, ...] | None:
    value = args.get(name)
    if value is None:
        return None
    raw = _json_object(value, name)
    numbers: list[float] = []
    for field_name in fields:
        field_value = raw.get(field_name)
        if not isinstance(field_value, int | float):
            raise ValueError(f"Field {name}.{field_name} must be numeric")
        numbers.append(float(field_value))
    return tuple(numbers)


def _json_object_list(value: object, label: str) -> list[JsonObject]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    return [_json_object(item, label) for item in value]


def _mco_template_text() -> str:
    return render_commented_jsonc(
        _mco_template_payload(),
        comments_by_path={
            tuple(path.split(".")): text
            for path, text in mco_metadata()["jsonc-comments"].items()
        },
        comments_by_key=_mco_template_key_comments(),
        header_lines=(
            "altium-cruncher MCO operation file.",
            "This file is JSONC: comments and trailing commas are accepted.",
            "String operation fields list their accepted options in the field comment.",
        ),
    )


def _mco_template_payload() -> JsonObject:
    from copy import deepcopy

    return deepcopy(mco_metadata()["template"])


def _mco_template_key_comments() -> dict[str, str | tuple[str, ...]]:
    operations = ", ".join(available_mco_operations())
    comments = dict(mco_metadata()["jsonc-key-comments"])
    comments["op"] = ("MCO operation name. Options:", operations)
    return comments


def _default_mco_operation_info() -> dict[str, McoOperationInfo]:
    from altium_cruncher.altium_cruncher_mco_cad_ops import CAD_MCO_OPERATIONS

    cad = CAD_MCO_OPERATIONS
    handlers: dict[str, McoOperationHandler] = {
        "file.copy": _op_copy_file,
        "mco.fail": _op_fail,
        "mco.message": _op_message,
        "pcbdoc.add_arc": cad["pcbdoc.add-arc"],
        "pcbdoc.add_component": cad["pcbdoc.add-component"],
        "pcbdoc.add_embedded_3d_model": cad["pcbdoc.add-embedded-3d-model"],
        "pcbdoc.add_fill": cad["pcbdoc.add-fill"],
        "pcbdoc.add_pad": cad["pcbdoc.add-pad"],
        "pcbdoc.add_region": cad["pcbdoc.add-region"],
        "pcbdoc.add_text": cad["pcbdoc.add-text"],
        "pcbdoc.add_track": cad["pcbdoc.add-track"],
        "pcbdoc.add_via": cad["pcbdoc.add-via"],
        "pcbdoc.arrange_designators": cad["pcbdoc.arrange-designators"],
        "pcbdoc.bake_virtual_layers": cad["pcbdoc.bake-virtual-layers"],
        "pcbdoc.create": _op_pcbdoc_create,
        "pcbdoc.create_user_union": cad["pcbdoc.create-user-union"],
        "pcbdoc.export_layer_step": cad["pcbdoc.export-layer-step"],
        "pcblib.add_footprint": cad["pcblib.add-footprint"],
        "pcblib.bake_virtual_layers": cad["pcblib.bake-virtual-layers"],
        "pcblib.create": cad["pcblib.create"],
        "project.add_document": _op_project_add_document,
        "project.add_parameter": _op_project_add_parameter,
        "project.add_variant": _op_project_add_variant,
        "project.add_variant_dnp": _op_project_add_variant_dnp,
        "project.clone_variant": _op_project_clone_variant,
        "project.create": _op_project_create,
        "project.delete_variant": _op_project_delete_variant,
        "project.list_variants": _op_project_list_variants,
        "project.rename_variant": _op_project_rename_variant,
        "project.toggle_variant_dnp": _op_project_toggle_variant_dnp,
        "schdoc.add_component": cad["schdoc.add-component"],
        "schdoc.add_net_label": cad["schdoc.add-net-label"],
        "schdoc.add_power_port": cad["schdoc.add-power-port"],
        "schdoc.add_wire": cad["schdoc.add-wire"],
        "schdoc.create": _op_schdoc_create,
        "schdoc.rename_source_fields": cad["schdoc.rename-source-fields"],
        "schlib.add_symbol": _op_schlib_add_symbol,
        "schlib.create": _op_schlib_create,
    }
    contracts = mco_metadata()["operations"]
    if set(handlers) != {info["name"] for info in contracts}:
        raise RuntimeError(
            "MCO TypeSpec operations and Python handler registration differ"
        )
    return {
        info["name"]: McoOperationInfo(
            name=info["name"],
            handler=handlers[info["name"]],
            group=info["group"],
            summary=info["summary"],
            required_args=tuple(info["required_args"]),
            optional_args=tuple(info["optional_args"]),
            aliases=tuple(info["aliases"]),
        )
        for info in contracts
    }


def _default_mco_operations(
    infos: Mapping[str, McoOperationInfo],
) -> dict[str, McoOperationHandler]:
    return {
        tag: info.handler
        for info in infos.values()
        for tag in [info.name, *info.aliases]
    }


DEFAULT_MCO_OPERATION_INFO: dict[str, McoOperationInfo] = _default_mco_operation_info()
DEFAULT_MCO_OPERATIONS: dict[str, McoOperationHandler] = _default_mco_operations(
    DEFAULT_MCO_OPERATION_INFO
)
