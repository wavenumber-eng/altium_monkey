"""Strict ingress and semantic checks for schematic Paint IR a0."""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256

import msgspec

from altium_monkey.altium_schematic_contract import (
    JsonPreflightResult,
    SchematicContractError,
    SchematicContractLimits,
    pointer_child,
    preflight_json_bytes,
    preflight_json_text,
)

from ._bounds import validate_bounds
from ._png import PaintPngError, validate_rgba8_png
from ._semantics import validate_semantics
from .generated.codecs import GeneratedSchemaDecodeError, GeneratedStructuralCodec
from .generated import models as dto


SCHEMA_ID = "urn:altium-monkey:schema:sch-paint-ir:a0"
_EXTENSION_KEY = re.compile(
    r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9-]*)+:[A-Za-z0-9][A-Za-z0-9._/-]*$"
)
_MAX_COMMANDS = 50_000
_MAX_STACK_DEPTH = 512
_MAX_IDENTITIES = 10_000
_MAX_RESOURCES = 1_024
_MAX_ENCODED_RESOURCE_BYTES = 32 * 1_048_576
_MAX_DECODED_RESOURCE_BYTES = 128 * 1_048_576
_MAX_IMAGE_OCCURRENCES = 4_096
_MAX_PATTERN_OCCURRENCES = 4_096
_MAX_EXTENSION_ENTRIES = 10_000
_RESOURCE_USE_ORDER = {"image": 0, "pattern_source": 1, "pattern_export": 2}
_GROUP_PAINT_PAIRS = {
    ("root", "ordinary"),
    ("document", "ordinary"),
    ("background", "background"),
    ("document_items", "ordinary"),
    ("source", "ordinary"),
    ("derived_source", "ordinary"),
    ("derived_source", "transparent_back"),
    ("transparent_back", "transparent_back"),
    ("synthetic", "ordinary"),
    ("editor_artwork", "ordinary"),
}
_STRUCTURAL_GROUP_ROLES = {
    "root",
    "document",
    "background",
    "document_items",
    "transparent_back",
    "editor_artwork",
}
_IDENTITY_GROUP_ROLES = {"source", "derived_source", "synthetic"}
_DRAW_TYPES = (
    dto.DrawLines,
    dto.DrawArc,
    dto.DrawEllipse,
    dto.DrawPolygons,
    dto.DrawRoundedRectangle,
    dto.DrawText,
    dto.DrawImage,
)
_FRAMING_LIMITS = SchematicContractLimits(
    max_input_bytes=128 * 1_048_576,
    max_recursion_depth=64,
)
_CODEC = GeneratedStructuralCodec()
_PROFILES = {"onscreen", "physical_onscreen", "synthetic_onscreen"}


@dataclass(slots=True)
class _GroupFrame:
    occurrence_id: str
    role: str
    source: dto.SourceLink | None
    transform_depth: int
    clip_depth: int
    next_child: int = 0


@dataclass(slots=True)
class _CommandState:
    group_stack: list[_GroupFrame] = field(default_factory=list)
    transform_depth: int = 0
    clip_depth: int = 0
    identities: set[str] = field(default_factory=set)
    required_uses: dict[str, set[str]] = field(default_factory=dict)
    image_count: int = 0
    pattern_count: int = 0


def decode_document(raw: bytes | str) -> dto.SchPaintDocumentA0:
    """Decode one strictly framed and semantically valid A0 document."""
    route = (
        preflight_json_bytes(raw, _FRAMING_LIMITS)[1]
        if isinstance(raw, bytes)
        else preflight_json_text(raw, _FRAMING_LIMITS)
    )
    _require_schema(route)
    _require_profile(route)
    try:
        value = _CODEC.decode(SCHEMA_ID, raw)
    except GeneratedSchemaDecodeError as error:
        raise SchematicContractError("validation", "", str(error)) from error
    if not isinstance(value, dto.SchPaintDocumentA0):
        raise RuntimeError("generated Paint IR codec returned the wrong root")
    validate_document(value)
    return value


def validate_document(document: dto.SchPaintDocumentA0) -> None:
    """Validate A0 invariants not expressible in the generated DTO shape."""
    _validate_all_extensions(document)
    required_uses, identities = _validate_commands(document.commands)
    identities.update(validate_semantics(document))
    _validate_resources(document.resources, required_uses)
    validate_bounds(document)


def _require_schema(route: JsonPreflightResult) -> None:
    if not route.schema_present:
        raise SchematicContractError("unsupported_schema", "", "schema is required")
    if route.schema is None:
        raise SchematicContractError(
            "type_mismatch", "/schema", "schema must be a string"
        )
    if route.schema != SCHEMA_ID:
        raise SchematicContractError(
            "unsupported_schema", "/schema", f"unsupported schema {route.schema!r}"
        )


def _require_profile(route: JsonPreflightResult) -> None:
    if not route.profile_present or route.profile not in _PROFILES:
        raise SchematicContractError(
            "unsupported_profile", "/profile", f"unsupported profile {route.profile!r}"
        )


def _validate_commands(
    commands: list[dto.Command],
) -> tuple[dict[str, set[str]], set[str]]:
    _validate_root_envelope(commands)
    state = _CommandState()
    for index, command in enumerate(commands):
        path = pointer_child("/commands", index)
        _accept_stack_command(command, path, state)
        _validate_direct_draw_source(command, path, state)
        _accept_resource_command(command, state)
        source = getattr(command, "source", None)
        if isinstance(source, dto.SourceLink):
            state.identities.add(source.source_key)
    if state.group_stack or state.transform_depth or state.clip_depth:
        raise SchematicContractError(
            "invariant", "/commands", "paint stacks are unbalanced"
        )
    return state.required_uses, state.identities


def _validate_root_envelope(commands: list[dto.Command]) -> None:
    if len(commands) < 2:
        raise SchematicContractError(
            "invariant", "/commands", "document requires an outer root group"
        )
    if not isinstance(commands[0], dto.BeginGroup) or not isinstance(
        commands[-1], dto.EndGroup
    ):
        raise SchematicContractError(
            "invariant", "/commands", "root group must span the complete command list"
        )


def _accept_stack_command(
    command: dto.Command, path: str, state: _CommandState
) -> None:
    if isinstance(command, dto.BeginGroup):
        _begin_group(command, path, state)
    elif isinstance(command, dto.EndGroup):
        _end_group(command, path, state)
    elif isinstance(command, dto.PushTransform):
        state.transform_depth += 1
    elif isinstance(command, dto.PopTransform):
        state.transform_depth = _pop_stack(state, path, "transform")
    elif isinstance(command, dto.PushClip):
        state.clip_depth += 1
    elif isinstance(command, dto.PopClip):
        state.clip_depth = _pop_stack(state, path, "clip")


def _begin_group(command: dto.BeginGroup, path: str, state: _CommandState) -> None:
    expected_id = _next_group_id(state)
    if (
        command.occurrence_id != expected_id
        or command.occurrence_id in state.identities
    ):
        raise SchematicContractError(
            "invariant",
            f"{path}/occurrence_id",
            f"expected structural occurrence ID {expected_id!r}",
        )
    _validate_group_fields(command, path, not state.group_stack)
    state.identities.add(command.occurrence_id)
    state.group_stack.append(
        _GroupFrame(
            command.occurrence_id,
            command.role,
            command.source,
            state.transform_depth,
            state.clip_depth,
        )
    )


def _end_group(command: dto.EndGroup, path: str, state: _CommandState) -> None:
    if not state.group_stack:
        raise SchematicContractError("invariant", path, "group stack is unbalanced")
    frame = state.group_stack[-1]
    if frame.occurrence_id != command.occurrence_id:
        raise SchematicContractError("invariant", path, "group stack is unbalanced")
    if (
        state.transform_depth != frame.transform_depth
        or state.clip_depth != frame.clip_depth
    ):
        raise SchematicContractError(
            "invariant", path, "group span must preserve transform and clip depth"
        )
    state.group_stack.pop()


def _next_group_id(state: _CommandState) -> str:
    if not state.group_stack:
        return "group:0"
    parent = state.group_stack[-1]
    result = f"{parent.occurrence_id}.{parent.next_child}"
    parent.next_child += 1
    return result


def _validate_group_fields(command: dto.BeginGroup, path: str, is_root: bool) -> None:
    if (command.role, command.paint_pass) not in _GROUP_PAINT_PAIRS:
        raise SchematicContractError(
            "invariant", path, "group role and paint pass are incompatible"
        )
    if is_root != (command.role == "root"):
        raise SchematicContractError(
            "invariant", f"{path}/role", "only the outer group has root role"
        )
    if command.role in _STRUCTURAL_GROUP_ROLES and command.source is not None:
        raise SchematicContractError(
            "invariant", f"{path}/source", "structural group source must be null"
        )
    expected_name = _group_name(command)
    if command.name != expected_name:
        raise SchematicContractError(
            "invariant",
            f"{path}/name",
            f"expected derived group name {expected_name!r}",
        )


def _group_name(command: dto.BeginGroup) -> str:
    if command.role == "root":
        return "root"
    if command.source is None:
        return f"{command.role}/{command.paint_pass}/none/none"
    return (
        f"{command.role}/{command.paint_pass}/"
        f"{command.source.record_kind}/{command.source.role}"
    )


def _validate_direct_draw_source(
    command: dto.Command, path: str, state: _CommandState
) -> None:
    if not isinstance(command, _DRAW_TYPES):
        return
    expected = _active_boundary_source(state)
    if command.source != expected:
        raise SchematicContractError(
            "invariant",
            f"{path}/source",
            "draw source differs from active identity boundary",
        )


def _active_boundary_source(state: _CommandState) -> dto.SourceLink | None:
    for frame in reversed(state.group_stack):
        if frame.role in _IDENTITY_GROUP_ROLES:
            return frame.source
    return None


def _pop_stack(state: _CommandState, path: str, name: str) -> int:
    depth = state.transform_depth if name == "transform" else state.clip_depth
    floor = 0
    if state.group_stack:
        frame = state.group_stack[-1]
        floor = frame.transform_depth if name == "transform" else frame.clip_depth
    if depth <= floor:
        raise SchematicContractError(
            "invariant", path, f"{name} stack pop crosses group boundary"
        )
    return depth - 1


def _accept_resource_command(command: dto.Command, state: _CommandState) -> None:
    if isinstance(command, dto.DrawImage):
        state.image_count += 1
        state.required_uses.setdefault(command.resource_id, set()).add("image")
    state.pattern_count += _collect_pattern_uses(command, state.required_uses)


def _collect_pattern_uses(
    command: dto.Command, required_uses: dict[str, set[str]]
) -> int:
    brushes: list[dto.Brush] = []
    if isinstance(command, dto.DrawText):
        brushes.append(command.brush)
    elif isinstance(command, (dto.DrawEllipse, dto.DrawRoundedRectangle)):
        if isinstance(command.paint, dto.FillPaint):
            brushes.append(command.paint.brush)
    elif isinstance(command, dto.DrawPolygons):
        if isinstance(command.paint, dto.PolygonFillPaint):
            brushes.append(command.paint.brush)
    count = 0
    for brush in brushes:
        if not isinstance(brush, dto.PatternBrush):
            continue
        count += 1
        required_uses.setdefault(brush.source_resource_id, set()).add("pattern_source")
        required_uses.setdefault(brush.export_resource_id, set()).add("pattern_export")
    return count


def _validate_resources(
    resources: list[dto.Resource], required_uses: dict[str, set[str]]
) -> None:
    observed_ids: set[str] = set()
    encoded_total = 0
    decoded_total = 0
    previous_id = ""
    for index, resource in enumerate(resources):
        path = pointer_child("/resources", index)
        _validate_resource_order(resource.id, previous_id, observed_ids, path)
        previous_id = resource.id
        observed_ids.add(resource.id)
        encoded, decoded_size = _validate_resource(resource, required_uses, path)
        encoded_total += len(encoded)
        decoded_total += decoded_size
    missing = set(required_uses) - observed_ids
    if missing:
        raise SchematicContractError(
            "invariant", "/resources", "resource reference is unresolved"
        )


def _validate_resource_order(
    resource_id: str, previous_id: str, observed_ids: set[str], path: str
) -> None:
    if resource_id <= previous_id or resource_id in observed_ids:
        raise SchematicContractError(
            "invariant", f"{path}/id", "resources must have unique sorted IDs"
        )


def _validate_resource(
    resource: dto.Resource, required_uses: dict[str, set[str]], path: str
) -> tuple[bytes, int]:
    uses = list(resource.uses)
    if uses != sorted(set(uses), key=_RESOURCE_USE_ORDER.__getitem__):
        raise SchematicContractError(
            "invariant",
            f"{path}/uses",
            "resource uses must be unique and canonically sorted",
        )
    if set(uses) != required_uses.get(resource.id):
        raise SchematicContractError(
            "invariant",
            f"{path}/uses",
            "resource uses do not match command references",
        )
    encoded = _decode_base64(
        resource.data_base64, resource.encoded_bytes, f"{path}/data_base64"
    )
    _validate_encoded_metadata(resource, encoded, path)
    try:
        resource_id = validate_rgba8_png(encoded, resource.width_px, resource.height_px)
    except PaintPngError as error:
        raise SchematicContractError("validation", path, str(error)) from error
    if resource_id != resource.id:
        raise SchematicContractError(
            "invariant", f"{path}/id", "decoded-pixel resource identity mismatch"
        )
    return encoded, resource.decoded_rgba_bytes


def _validate_encoded_metadata(
    resource: dto.Resource, encoded: bytes, path: str
) -> None:
    if len(encoded) != resource.encoded_bytes:
        raise SchematicContractError(
            "invariant", f"{path}/encoded_bytes", "encoded byte count mismatch"
        )
    if sha256(encoded).hexdigest() != resource.encoded_sha256:
        raise SchematicContractError(
            "invariant", f"{path}/encoded_sha256", "encoded PNG digest mismatch"
        )
    if resource.decoded_rgba_bytes != resource.width_px * resource.height_px * 4:
        raise SchematicContractError(
            "invariant", f"{path}/decoded_rgba_bytes", "decoded byte count mismatch"
        )


def _decode_base64(value: str, expected_bytes: int, path: str) -> bytes:
    _preflight_base64_size(value, expected_bytes, path)
    try:
        # codec: base64 text is ASCII
        encoded = value.encode("ascii")
        decoded = base64.b64decode(encoded, validate=True)
    except (UnicodeEncodeError, binascii.Error) as error:
        raise SchematicContractError(
            "validation", path, "resource base64 is invalid"
        ) from error
    if base64.b64encode(decoded) != encoded:
        raise SchematicContractError(
            "validation", path, "resource base64 is not canonical"
        )
    return decoded


def _preflight_base64_size(value: str, expected_bytes: int, path: str) -> None:
    padding = 2 if value.endswith("==") else int(value.endswith("="))
    projected_size = len(value) // 4 * 3 - padding
    expected_text_size = 4 * ((expected_bytes + 2) // 3)
    if (
        len(value) % 4
        or len(value) != expected_text_size
        or projected_size != expected_bytes
    ):
        raise SchematicContractError(
            "invariant", path, "base64 size does not match encoded resource metadata"
        )


def _validate_all_extensions(document: dto.SchPaintDocumentA0) -> int:
    pending: list[tuple[object, str]] = [(document, "")]
    count = 0
    while pending:
        value, path = pending.pop()
        if isinstance(value, msgspec.Struct):
            count += _queue_struct_extensions(value, path, pending)
        elif isinstance(value, list):
            pending.extend(
                (child, pointer_child(path, index)) for index, child in enumerate(value)
            )
    return count


def _queue_struct_extensions(
    value: msgspec.Struct,
    path: str,
    pending: list[tuple[object, str]],
) -> int:
    count = 0
    for field_name in _struct_field_names(type(value)):
        child = getattr(value, field_name)
        child_path = pointer_child(path, field_name)
        if field_name == "extensions":
            count += _validate_extension_map(child, child_path)
        else:
            pending.append((child, child_path))
    return count


@lru_cache(maxsize=None)
def _struct_field_names(struct_type: type[msgspec.Struct]) -> tuple[str, ...]:
    return tuple(field.name for field in msgspec.structs.fields(struct_type))


def _validate_extension_map(value: object, path: str) -> int:
    if not isinstance(value, dict):
        raise SchematicContractError(
            "type_mismatch", path, "extensions must be an object"
        )
    for key in value:
        if not isinstance(key, str):
            raise SchematicContractError(
                "type_mismatch", path, "extension key must be a string"
            )
        _validate_extension_key(key, pointer_child(path, key))
    return _count_extension_entries(value)


def _count_extension_entries(value: object) -> int:
    pending = [value]
    count = 0
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            count += len(current)
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return count


def _validate_extension_key(key: str, path: str) -> None:
    if not _EXTENSION_KEY.fullmatch(key):
        raise SchematicContractError(
            "validation", path, "extension key must be namespaced"
        )


__all__ = ("SCHEMA_ID", "decode_document", "validate_document")
