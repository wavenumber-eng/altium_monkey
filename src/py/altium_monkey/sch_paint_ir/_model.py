"""Immutable public model for schematic Paint IR."""

from __future__ import annotations

import base64
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

import msgspec
import rfc8785

from altium_monkey.altium_schematic_contract import (
    SchematicContractError,
    SchematicContractLimits,
    preflight_mapping,
)

from ._bounds import calculate_bounds
from ._canonical import canonical_bytes, write_atomic
from ._errors import (
    SchPaintValidationError,
    translate_contract_error,
)
from ._wire import SCHEMA_ID, decode_document
from .generated import models as dto

if TYPE_CHECKING:
    from ._raster import SchPaintPngOptions


type _Affine = tuple[float, float, float, float, float, float]
type _Rect = tuple[float, float, float, float]
type _JsonValue = (
    None
    | bool
    | int
    | float
    | str
    | list["_JsonValue"]
    | tuple["_JsonValue", ...]
    | Mapping[str, "_JsonValue"]
)
_IDENTITY: _Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_LIMITS = SchematicContractLimits(
    max_input_bytes=128 * 1_048_576,
    max_output_bytes=128 * 1_048_576,
    max_recursion_depth=64,
)
_RESOURCE_USE_ORDER = {"image": 0, "pattern_source": 1, "pattern_export": 2}
_GROUP_STACK_LIMIT = 512
_TRANSFORM_STACK_LIMIT = 512
_CLIP_STACK_LIMIT = 512


class SchPaintSourceLink:
    """Immutable portable source identity scoped to one document lineage."""

    __slots__ = ("_value",)

    def __init__(self, value: dto.SourceLink) -> None:
        self._value = _freeze_mapping(_mapping(value))

    @classmethod
    def _from_frozen(cls, value: Mapping[str, object]) -> SchPaintSourceLink:
        """Retain an already detached, recursively immutable source mapping."""
        result = cls.__new__(cls)
        result._value = value
        return result

    @property
    def source_key(self) -> str:
        return cast(str, self._value["source_key"])

    @property
    def locator(self) -> Mapping[str, object]:
        return cast(Mapping[str, object], self._value["locator"])

    @property
    def record_kind(self) -> str:
        return cast(str, self._value["record_kind"])

    @property
    def unique_id(self) -> str | None:
        return cast(str | None, self._value["unique_id"])

    @property
    def part_id(self) -> int | None:
        return cast(int | None, self._value["part_id"])

    @property
    def display_mode(self) -> int | None:
        return cast(int | None, self._value["display_mode"])

    @property
    def role(self) -> str:
        return cast(str, self._value["role"])

    @property
    def extensions(self) -> Mapping[str, object]:
        return cast(Mapping[str, object], self._value["extensions"])

    def to_dict(self) -> dict[str, object]:
        """Return a detached mutable representation."""
        return _thaw_mapping(self._value)


class SchPaintCommand:
    """Immutable view of one ordered Paint IR command."""

    __slots__ = ("_extensions", "_fields", "_index", "_kind", "_source", "_value")

    def __init__(self, index: int, value: dto.Command) -> None:
        built = _mapping(value)
        self._index = index
        self._kind = cast(str, built["kind"])
        frozen = _freeze_mapping(built)
        source = frozen.get("source")
        self._source = (
            SchPaintSourceLink._from_frozen(cast(Mapping[str, object], source))
            if source is not None
            else None
        )
        self._extensions = cast(Mapping[str, object], frozen.get("extensions", {}))
        excluded = {"kind", "source", "extensions"}
        self._fields = MappingProxyType(
            {key: child for key, child in frozen.items() if key not in excluded}
        )
        self._value = frozen

    @property
    def index(self) -> int:
        return self._index

    @property
    def kind(self) -> str:
        return self._kind

    @property
    def source(self) -> SchPaintSourceLink | None:
        return self._source

    @property
    def fields(self) -> Mapping[str, object]:
        return self._fields

    @property
    def extensions(self) -> Mapping[str, object]:
        return self._extensions

    def to_dict(self) -> dict[str, object]:
        """Return a detached mutable representation."""
        return _thaw_mapping(self._value)


class SchPaintResource:
    """Immutable validated PNG resource view."""

    __slots__ = ("_data", "_extensions", "_value")

    def __init__(self, value: dto.Resource) -> None:
        self._value = _freeze_mapping(_mapping(value))
        self._data = base64.b64decode(value.data_base64, validate=True)
        self._extensions = _freeze_mapping(value.extensions)

    @property
    def id(self) -> str:
        return cast(str, self._value["id"])

    @property
    def kind(self) -> str:
        return cast(str, self._value["kind"])

    @property
    def uses(self) -> tuple[str, ...]:
        return cast(tuple[str, ...], self._value["uses"])

    @property
    def media_type(self) -> str:
        return cast(str, self._value["media_type"])

    @property
    def width_px(self) -> int:
        return cast(int, self._value["width_px"])

    @property
    def height_px(self) -> int:
        return cast(int, self._value["height_px"])

    @property
    def encoded_sha256(self) -> str:
        return cast(str, self._value["encoded_sha256"])

    @property
    def encoded_bytes(self) -> int:
        return cast(int, self._value["encoded_bytes"])

    @property
    def decoded_rgba_bytes(self) -> int:
        return cast(int, self._value["decoded_rgba_bytes"])

    @property
    def data(self) -> bytes:
        return self._data

    @property
    def extensions(self) -> Mapping[str, object]:
        return self._extensions

    def to_dict(self) -> dict[str, object]:
        """Return a detached mutable representation."""
        return _thaw_mapping(self._value)


@dataclass(frozen=True, slots=True)
class SchPaintGroup:
    """Derived immutable view of one balanced Paint IR group span."""

    occurrence_id: str
    name: str
    role: str
    paint_pass: str
    bounds_mil: _Rect | None
    source: SchPaintSourceLink | None
    start_index: int
    end_index: int
    parent_occurrence_id: str | None
    child_occurrence_ids: tuple[str, ...]
    direct_command_indexes: tuple[int, ...]
    command_indexes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SchPaintPlacement:
    """One named affine placement used to compose Paint IR scenes."""

    scene: SchPaintIR
    instance_id: str
    transform: _Affine = _IDENTITY

    def __post_init__(self) -> None:
        transform = _validate_placement(self.scene, self.instance_id, self.transform)
        object.__setattr__(self, "transform", transform)


@dataclass(slots=True)
class _GroupBuilder:
    begin: dto.BeginGroup
    start: int
    parent: str | None
    children: list[str] = field(default_factory=list)
    direct: list[int] = field(default_factory=list)


class SchPaintIR:
    """Immutable validated schematic Paint IR A0 document."""

    __slots__ = ("_commands", "_dto", "_groups", "_groups_by_id", "_resources")

    def __init__(self, value: Mapping[str, object]) -> None:
        if not isinstance(value, Mapping):
            raise TypeError("value must be a mapping")
        try:
            route = preflight_mapping(value, _LIMITS)
            if not route.schema_present or route.schema != SCHEMA_ID:
                detail = (
                    "schema is required"
                    if not route.schema_present
                    else repr(route.schema)
                )
                raise SchematicContractError("unsupported_schema", "/schema", detail)
            encoded = canonical_bytes(value)
            self._initialize(decode_document(encoded))
        except SchematicContractError as error:
            raise translate_contract_error(error) from error

    @classmethod
    def _from_dto(cls, value: dto.SchPaintDocumentA0) -> SchPaintIR:
        result = cls.__new__(cls)
        result._initialize(value)
        return result

    def _initialize(self, value: dto.SchPaintDocumentA0) -> None:
        self._dto = value
        self._commands = tuple(
            SchPaintCommand(index, command)
            for index, command in enumerate(value.commands)
        )
        self._resources = tuple(SchPaintResource(item) for item in value.resources)
        self._groups = _build_groups(value.commands)
        self._groups_by_id = {group.occurrence_id: group for group in self._groups}

    @classmethod
    def from_dict(cls, value: Mapping[str, object]) -> SchPaintIR:
        """Copy and validate one Paint IR mapping."""
        return cls(value)

    @classmethod
    def from_json(cls, value: str | bytes | bytearray) -> SchPaintIR:
        """Decode strictly framed Paint IR JSON."""
        raw: str | bytes = bytes(value) if isinstance(value, bytearray) else value
        try:
            return cls._from_dto(decode_document(raw))
        except SchematicContractError as error:
            raise translate_contract_error(error) from error

    @classmethod
    def from_file(cls, path: str | Path) -> SchPaintIR:
        """Read and validate one Paint IR JSON file."""
        return cls.from_json(Path(path).read_bytes())

    def to_dict(self) -> dict[str, object]:
        """Return a deep detached mutable representation."""
        return cast(dict[str, object], msgspec.to_builtins(self._dto))

    def to_json(self) -> str:
        """Return RFC 8785 canonical JSON without a trailing newline."""
        # codec: JSON text is UTF-8
        return canonical_bytes(self.to_dict()).decode("utf-8")

    def write_json(self, path: str | Path) -> None:
        """Transactionally write canonical UTF-8 JSON to an existing directory."""
        write_atomic(Path(path), self.to_json().encode("utf-8"))

    def to_png(self, options: SchPaintPngOptions | None = None) -> bytes:
        """Render this scene to PNG with output-only viewport and resolution."""
        from ._raster import SchPaintPngRenderer

        return SchPaintPngRenderer(options).render(self)

    @property
    def schema(self) -> str:
        return self._dto.schema

    @property
    def source_kind(self) -> str:
        return self._dto.source_kind

    @property
    def profile(self) -> str:
        return self._dto.profile

    @property
    def realization(self) -> str:
        return self._dto.realization

    @property
    def coordinate_space(self) -> Mapping[str, object]:
        return _freeze_mapping(_mapping(self._dto.coordinate_space))

    @property
    def viewport_mil(self) -> _Rect | None:
        return _optional_rect(self._dto.viewport_mil)

    @property
    def geometry_bounds_mil(self) -> _Rect | None:
        return _optional_rect(self._dto.geometry_bounds_mil)

    @property
    def commands(self) -> tuple[SchPaintCommand, ...]:
        return self._commands

    @property
    def resources(self) -> tuple[SchPaintResource, ...]:
        return self._resources

    @property
    def groups(self) -> tuple[SchPaintGroup, ...]:
        return self._groups

    @property
    def extensions(self) -> Mapping[str, object]:
        return _freeze_mapping(self._dto.extensions)

    def get_group(self, occurrence_id: str) -> SchPaintGroup:
        """Return one group or raise ``KeyError`` when it is absent."""
        return self._groups_by_id[occurrence_id]

    def find_groups(
        self,
        *,
        source_key: str | None = None,
        unique_id: str | None = None,
        record_kind: str | None = None,
        role: str | None = None,
        paint_pass: str | None = None,
    ) -> tuple[SchPaintGroup, ...]:
        """Return groups matching every supplied source or structural field."""
        return tuple(
            group
            for group in self._groups
            if _group_matches(
                group, source_key, unique_id, record_kind, role, paint_pass
            )
        )

    def extract_group(self, occurrence_id: str) -> SchPaintIR:
        """Extract a group while preserving its effective transform and clips."""
        group = self.get_group(occurrence_id)
        return _extract_group(self, group)

    @classmethod
    def compose(
        cls,
        placements: Iterable[SchPaintPlacement],
        *,
        viewport_mil: _Rect | None = None,
    ) -> SchPaintIR:
        """Compose complete scene bodies in caller-provided paint order."""
        return _compose_scenes(placements, viewport_mil)


def _mapping(value: msgspec.Struct) -> dict[str, object]:
    return cast(dict[str, object], msgspec.to_builtins(value))


def _freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return _freeze_mapping(cast(Mapping[str, object], value))
    if isinstance(value, list | tuple):
        return tuple(_freeze(child) for child in value)
    return value


def _freeze_mapping(value: Mapping[str, object]) -> Mapping[str, object]:
    return MappingProxyType({key: _freeze(child) for key, child in value.items()})


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw(child) for key, child in value.items()}
    if isinstance(value, tuple):
        return [_thaw(child) for child in value]
    return value


def _thaw_mapping(value: Mapping[str, object]) -> dict[str, object]:
    return cast(dict[str, object], _thaw(value))


def _optional_rect(value: list[float] | None) -> _Rect | None:
    return None if value is None else cast(_Rect, tuple(value))


def _build_groups(commands: list[dto.Command]) -> tuple[SchPaintGroup, ...]:
    stack: list[_GroupBuilder] = []
    completed: list[SchPaintGroup] = []
    for index, command in enumerate(commands):
        if isinstance(command, dto.BeginGroup):
            parent = stack[-1].begin.occurrence_id if stack else None
            if stack:
                stack[-1].children.append(command.occurrence_id)
            stack.append(_GroupBuilder(command, index, parent))
        elif isinstance(command, dto.EndGroup):
            builder = stack.pop()
            completed.append(_finish_group(builder, index))
        elif stack:
            stack[-1].direct.append(index)
    return tuple(sorted(completed, key=lambda group: group.start_index))


def _finish_group(builder: _GroupBuilder, end: int) -> SchPaintGroup:
    begin = builder.begin
    source = SchPaintSourceLink(begin.source) if begin.source is not None else None
    return SchPaintGroup(
        occurrence_id=begin.occurrence_id,
        name=begin.name,
        role=begin.role,
        paint_pass=begin.paint_pass,
        bounds_mil=_optional_rect(begin.bounds_mil),
        source=source,
        start_index=builder.start,
        end_index=end,
        parent_occurrence_id=builder.parent,
        child_occurrence_ids=tuple(builder.children),
        direct_command_indexes=tuple(builder.direct),
        command_indexes=tuple(range(builder.start, end + 1)),
    )


def _group_matches(
    group: SchPaintGroup,
    source_key: str | None,
    unique_id: str | None,
    record_kind: str | None,
    role: str | None,
    paint_pass: str | None,
) -> bool:
    return (
        _source_matches(group.source, source_key, unique_id, record_kind)
        and (role is None or group.role == role)
        and (paint_pass is None or group.paint_pass == paint_pass)
    )


def _source_matches(
    source: SchPaintSourceLink | None,
    source_key: str | None,
    unique_id: str | None,
    record_kind: str | None,
) -> bool:
    if source is None:
        return source_key is None and unique_id is None and record_kind is None
    return (
        (source_key is None or source.source_key == source_key)
        and (unique_id is None or source.unique_id == unique_id)
        and (record_kind is None or source.record_kind == record_kind)
    )


def _validate_placement(
    scene: object, instance_id: object, transform: object
) -> _Affine:
    if not isinstance(scene, SchPaintIR):
        raise TypeError("scene must be a SchPaintIR")
    if not isinstance(instance_id, str) or not instance_id:
        raise SchPaintValidationError("validation", "invalid_instance_id")
    try:
        # codec: checks the id is encodable as UTF-8 JSON
        instance_id.encode("utf-8")
    except UnicodeEncodeError as error:
        raise SchPaintValidationError(
            "validation", "invalid_instance_id", detail="lone surrogate"
        ) from error
    return cast(_Affine, _normalize_numeric_tuple(transform, 6, "invalid_transform"))


def _normalize_numeric_tuple(
    value: object, length: int, reason: str
) -> tuple[float, ...]:
    if not isinstance(value, tuple) or len(value) != length:
        raise SchPaintValidationError("validation", reason)
    if any(
        isinstance(item, bool) or not isinstance(item, (int, float)) for item in value
    ):
        raise SchPaintValidationError("validation", reason)
    try:
        result = tuple(float(item) for item in value)
    except OverflowError as error:
        raise SchPaintValidationError(
            "validation", reason, detail="value is outside binary64"
        ) from error
    if not all(math.isfinite(item) for item in result):
        raise SchPaintValidationError("validation", reason)
    return result


def _validate_composition_viewport(value: object) -> _Rect | None:
    if value is None:
        return None
    viewport = cast(_Rect, _normalize_numeric_tuple(value, 4, "invalid_viewport"))
    if viewport[0] >= viewport[2] or viewport[1] >= viewport[3]:
        raise SchPaintValidationError("validation", "invalid_viewport")
    return viewport


def _command_cost(command: SchPaintCommand) -> tuple[int, int, int, int]:
    fields = command.fields
    kind = command.kind
    if kind == "begin_group":
        return (4 if fields["bounds_mil"] is not None else 0), 0, 0, 0
    if kind == "push_clip":
        return 4, 0, 0, 0
    if kind == "draw_lines":
        stroke = cast(Mapping[str, object], fields["stroke"])
        return (
            len(cast(tuple[object, ...], fields["points_mil"])),
            _stroke_cost(stroke),
            0,
            0,
        )
    if kind == "draw_arc":
        return 1, _stroke_cost(cast(Mapping[str, object], fields["stroke"])), 0, 0
    if kind == "draw_image":
        return 8, 0, 1, 0
    if kind == "draw_text":
        brush = cast(Mapping[str, object], fields["brush"])
        points, styles, patterns = _brush_cost(brush)
        return 1 + points, 1 + styles, 0, patterns
    if kind in {"draw_polygons", "draw_ellipse", "draw_rounded_rectangle"}:
        return _shape_command_cost(kind, fields)
    return 0, 0, 0, 0


def _shape_command_cost(
    kind: str, fields: Mapping[str, object]
) -> tuple[int, int, int, int]:
    if kind == "draw_polygons":
        figures = cast(tuple[tuple[object, ...], ...], fields["figures_mil"])
        base = sum(map(len, figures))
    else:
        base = 1 if kind == "draw_ellipse" else 4
    return _paint_cost(cast(Mapping[str, object], fields["paint"]), base)


def _paint_cost(
    paint: Mapping[str, object], base_points: int
) -> tuple[int, int, int, int]:
    if paint["kind"] == "stroke":
        return (
            base_points,
            _stroke_cost(cast(Mapping[str, object], paint["stroke"])),
            0,
            0,
        )
    points, styles, patterns = _brush_cost(cast(Mapping[str, object], paint["brush"]))
    return base_points + points, styles, 0, patterns


def _stroke_cost(stroke: Mapping[str, object]) -> int:
    return 1 + len(cast(tuple[object, ...], stroke["dash_values"]))


def _brush_cost(brush: Mapping[str, object]) -> tuple[int, int, int]:
    if brush["kind"] == "linear_gradient":
        return 2, 3, 0
    if brush["kind"] == "pattern":
        return 6, 1, 1
    return 0, 1, 0


def _source_key(locator: Mapping[str, object]) -> str:
    try:
        encoded = rfc8785.dumps(cast(_JsonValue, locator))
    except rfc8785.CanonicalizationError as error:
        raise SchPaintValidationError(
            "validation", "invalid_lineage", detail=str(error)
        ) from error
    return f"source:sha256:{sha256(encoded).hexdigest()}"


def _rekey_source(source: object, kind: str, instance_id: str | None) -> object:
    if not isinstance(source, dict):
        return source
    locator: dict[str, object] = {
        "kind": kind,
        "base_source_key": source["source_key"],
        "record_kind": source["record_kind"],
        "unique_id": source["unique_id"],
    }
    if instance_id is not None:
        locator["instance_id"] = instance_id
    result = dict(source)
    result["locator"] = locator
    result["source_key"] = _source_key(locator)
    return result


def _rekey_commands(
    commands: list[dict[str, object]], kind: str, instance_id: str | None
) -> None:
    for command in commands:
        if "source" in command:
            command["source"] = _rekey_source(command["source"], kind, instance_id)


def _regenerate_occurrences(commands: list[dict[str, object]]) -> None:
    stack: list[tuple[str, int]] = []
    for command in commands:
        kind = command["kind"]
        if kind == "begin_group":
            occurrence = "group:0" if not stack else f"{stack[-1][0]}.{stack[-1][1]}"
            if stack:
                parent_id, ordinal = stack[-1]
                stack[-1] = (parent_id, ordinal + 1)
            command["occurrence_id"] = occurrence
            stack.append((occurrence, 0))
        elif kind == "end_group":
            occurrence, _ordinal = stack.pop()
            command["occurrence_id"] = occurrence


def _finalize(raw: dict[str, object]) -> SchPaintIR:
    try:
        commands = cast(list[dict[str, object]], raw["commands"])
        structural = msgspec.convert(raw, type=dto.SchPaintDocumentA0, strict=True)
        bounds, groups = calculate_bounds(structural.commands)
        raw["geometry_bounds_mil"] = bounds
        for command in commands:
            if command["kind"] == "begin_group":
                command["bounds_mil"] = groups[cast(str, command["occurrence_id"])]
        return SchPaintIR.from_json(canonical_bytes(raw))
    except msgspec.ValidationError as error:
        raise SchPaintValidationError(
            "validation", "generated_shape", detail=str(error)
        ) from error


def _extract_with_automatic_junctions(
    scene: SchPaintIR, occurrence: str, overlay_occurrences: tuple[str, ...]
) -> SchPaintIR:
    """Extract the private source snapshot's body and actual derived markers."""
    from ._projection import preflight_extraction

    body = scene.get_group(occurrence)
    selected = [body, *(scene.get_group(value) for value in overlay_occurrences)]
    if any(group.role != "derived_source" for group in selected[1:]) or any(
        left.end_index >= right.start_index
        for left, right in zip(selected, selected[1:])
    ):
        raise SchPaintValidationError(
            "validation", "invalid_automatic_junction_membership"
        )
    # Every selected span is disjoint. Scan inherited state once; no per-marker
    # full-prefix rescans. Existing direct producers keep these states simple,
    # but extraction still preserves real transform and clip operands.
    states = _automatic_junction_extraction_states(scene, selected)
    projected_count = 2
    for group in selected:
        _transform, inherited_clips = states[group.start_index]
        projected_count += (
            group.end_index - group.start_index + 3 + 4 * len(inherited_clips)
        )
    packets: list[dto.Command] = []
    retained_views: list[SchPaintCommand] = []

    def append_control(command: dto.Command) -> None:
        packets.append(command)
        retained_views.append(SchPaintCommand(len(retained_views), command))

    for group in selected:
        inherited_transform, inherited_clips = states[group.start_index]
        for clip_transform, rect in inherited_clips:
            append_control(
                dto.PushTransform(transform=list(clip_transform), extensions={})
            )
            append_control(dto.PushClip(rect_mil=list(rect), extensions={}))
            append_control(dto.PopTransform(extensions={}))
        append_control(
            dto.PushTransform(transform=list(inherited_transform), extensions={})
        )
        packets.extend(scene._dto.commands[group.start_index : group.end_index + 1])
        retained_views.extend(scene.commands[group.start_index : group.end_index + 1])
        append_control(dto.PopTransform(extensions={}))
        for _clip in inherited_clips:
            append_control(dto.PopClip(extensions={}))
    views = tuple(retained_views)
    _check_extraction_depths(views, 0)
    geometry = _union_rects(
        [group.bounds_mil for group in selected if group.bounds_mil is not None]
    )
    # Existing aggregate projection rekeys actual source links and checks all
    # resource/style/depth/canonical budgets before copying command metadata.
    # Retained original occurrence strings are at least as long as the shallower
    # regenerated extraction IDs, so their projected byte/UTF16 charge is safe.
    preflight_extraction(scene, views, _IDENTITY, [], "group:0", geometry)
    copied = [
        cast(dict[str, object], msgspec.to_builtins(command)) for command in packets
    ]
    _rekey_commands(copied, "extraction", None)
    commands = [
        _root_begin(),
        _push_transform(_IDENTITY),
        *copied,
        _pop_transform(),
        _root_end(),
    ]
    _regenerate_occurrences(commands)
    return _finalize(
        _document_mapping(
            source_kind="object",
            profile=scene.profile,
            viewport=scene.viewport_mil,
            commands=commands,
            resources=_retained_resources(scene, commands),
            extensions=_thaw_mapping(scene.extensions),
        )
    )


def _automatic_junction_extraction_states(
    scene: SchPaintIR, selected: list[SchPaintGroup]
) -> dict[int, tuple[_Affine, tuple[tuple[_Affine, tuple[float, ...]], ...]]]:
    """Read selected inherited scopes in one bounded forward traversal."""
    starts = {group.start_index for group in selected}
    states: dict[
        int, tuple[_Affine, tuple[tuple[_Affine, tuple[float, ...]], ...]]
    ] = {}
    transform = _IDENTITY
    transforms: list[_Affine] = []
    clips: list[tuple[_Affine, tuple[float, ...]]] = []
    for index, command in enumerate(scene._dto.commands):
        if index in starts:
            states[index] = transform, tuple(clips)
            if len(states) == len(starts):
                break
        if isinstance(command, dto.PushTransform):
            transforms.append(transform)
            transform = _compose_affine(
                cast(_Affine, tuple(command.transform)), transform
            )
        elif isinstance(command, dto.PopTransform):
            transform = transforms.pop()
        elif isinstance(command, dto.PushClip):
            clips.append((transform, tuple(command.rect_mil)))
        elif isinstance(command, dto.PopClip):
            clips.pop()
    return states


def _extract_group(scene: SchPaintIR, group: SchPaintGroup) -> SchPaintIR:
    from ._projection import preflight_extraction

    before = scene._dto.commands[: group.start_index]
    transform, clips = _effective_state(before)
    selected_views = scene.commands[group.start_index : group.end_index + 1]
    selected_commands = scene._dto.commands[group.start_index : group.end_index + 1]
    if group.role == "root":
        selected_views = selected_views[1:-1]
        selected_commands = selected_commands[1:-1]
    _check_extraction_depths(selected_views, len(clips))
    preflight_extraction(
        scene,
        selected_views,
        transform,
        clips,
        group.occurrence_id,
        group.bounds_mil,
    )
    selected = [
        cast(dict[str, object], msgspec.to_builtins(command))
        for command in selected_commands
    ]
    _rekey_commands(selected, "extraction", None)
    commands = [_root_begin()]
    for clip_transform, rect in clips:
        commands.extend(
            (_push_transform(clip_transform), _push_clip(rect), _pop_transform())
        )
    commands.extend((_push_transform(transform), *selected, _pop_transform()))
    commands.extend(_pop_clip() for _item in reversed(clips))
    commands.append(_root_end())
    _regenerate_occurrences(commands)
    resources = _retained_resources(scene, commands)
    raw = _document_mapping(
        source_kind="object",
        profile=scene.profile,
        viewport=scene.viewport_mil,
        commands=commands,
        resources=resources,
        extensions=_thaw_mapping(scene.extensions),
    )
    return _finalize(raw)


def _compose_scenes(
    placements: Iterable[SchPaintPlacement], viewport: _Rect | None
) -> SchPaintIR:
    from ._projection import CompositionProjection

    viewport = _validate_composition_viewport(viewport)
    commands = [_root_begin()]
    child_viewports: list[_Rect] = []
    implicit_viewport = viewport is None
    missing_viewport = False
    projection = CompositionProjection(viewport)
    for placement in placements:
        if not isinstance(placement, SchPaintPlacement):
            raise TypeError("placements must contain SchPaintPlacement values")
        _check_composition_depths(placement.scene)
        projection.add(placement)
        _append_placement(commands, placement)
        source_viewport = placement.scene.viewport_mil
        if source_viewport is None and _has_draw_commands(placement.scene):
            missing_viewport = True
        else:
            if source_viewport is not None:
                child_viewports.append(
                    _transform_rect(source_viewport, placement.transform)
                )
    commands.append(_root_end())
    _regenerate_occurrences(commands)
    selected_viewport = viewport
    if implicit_viewport and not missing_viewport:
        selected_viewport = _union_rects(child_viewports)
    profile = projection.profile or "synthetic_onscreen"
    raw = _document_mapping(
        source_kind="synthetic",
        profile=profile,
        viewport=selected_viewport,
        commands=commands,
        resources=projection.materialize_resources(),
        extensions={},
    )
    return _finalize(raw)


def _has_draw_commands(scene: SchPaintIR) -> bool:
    return any(command.kind.startswith("draw_") for command in scene.commands)


def _append_placement(
    commands: list[dict[str, object]], placement: SchPaintPlacement
) -> None:
    body = [
        cast(dict[str, object], msgspec.to_builtins(command))
        for command in placement.scene._dto.commands[1:-1]
    ]
    _rekey_commands(body, "placement", placement.instance_id)
    commands.extend(
        (
            _synthetic_begin(),
            _push_transform(placement.transform),
            *body,
            _pop_transform(),
            _synthetic_end(),
        )
    )


def _check_composition_depths(scene: SchPaintIR) -> None:
    """Altium has no stack depth budget."""
    del scene


def _check_extraction_depths(
    commands: tuple[SchPaintCommand, ...], active_clips: int
) -> None:
    """Altium has no stack depth budget."""
    del commands, active_clips


def _maximum_depths(commands: tuple[SchPaintCommand, ...]) -> tuple[int, int, int]:
    current = [0, 0, 0]
    maximum = [0, 0, 0]
    pushes = {"begin_group": 0, "push_transform": 1, "push_clip": 2}
    pops = {"end_group": 0, "pop_transform": 1, "pop_clip": 2}
    for command in commands:
        if command.kind in pushes:
            index = pushes[command.kind]
            current[index] += 1
            maximum[index] = max(maximum[index], current[index])
        elif command.kind in pops:
            current[pops[command.kind]] -= 1
    return cast(tuple[int, int, int], tuple(maximum))


def _effective_state(
    commands: list[dto.Command],
) -> tuple[_Affine, list[tuple[_Affine, list[float]]]]:
    transform = _IDENTITY
    transforms: list[_Affine] = []
    clips: list[tuple[_Affine, list[float]]] = []
    for command in commands:
        if isinstance(command, dto.PushTransform):
            transforms.append(transform)
            transform = _compose_affine(
                cast(_Affine, tuple(command.transform)), transform
            )
        elif isinstance(command, dto.PopTransform):
            transform = transforms.pop()
        elif isinstance(command, dto.PushClip):
            clips.append((transform, list(command.rect_mil)))
        elif isinstance(command, dto.PopClip):
            clips.pop()
    return transform, clips


from ._bounds import _compose as _compose_affine


def _root_begin() -> dict[str, object]:
    return {
        "kind": "begin_group",
        "occurrence_id": "group:0",
        "name": "root",
        "role": "root",
        "paint_pass": "ordinary",
        "bounds_mil": None,
        "source": None,
        "extensions": {},
    }


def _root_end() -> dict[str, object]:
    return {"kind": "end_group", "occurrence_id": "group:0", "extensions": {}}


def _synthetic_begin() -> dict[str, object]:
    return {
        "kind": "begin_group",
        "occurrence_id": "pending",
        "name": "synthetic/ordinary/none/none",
        "role": "synthetic",
        "paint_pass": "ordinary",
        "bounds_mil": None,
        "source": None,
        "extensions": {},
    }


def _synthetic_end() -> dict[str, object]:
    return {"kind": "end_group", "occurrence_id": "pending", "extensions": {}}


def _push_transform(transform: _Affine) -> dict[str, object]:
    return {"kind": "push_transform", "transform": list(transform), "extensions": {}}


def _pop_transform() -> dict[str, object]:
    return {"kind": "pop_transform", "extensions": {}}


def _push_clip(rect: list[float]) -> dict[str, object]:
    return {"kind": "push_clip", "rect_mil": list(rect), "extensions": {}}


def _pop_clip() -> dict[str, object]:
    return {"kind": "pop_clip", "extensions": {}}


def _resource_ids(commands: list[dict[str, object]]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for command in commands:
        if command["kind"] == "draw_image":
            result.setdefault(cast(str, command["resource_id"]), set()).add("image")
        for brush in _command_brushes(command):
            if brush.get("kind") == "pattern":
                result.setdefault(cast(str, brush["source_resource_id"]), set()).add(
                    "pattern_source"
                )
                result.setdefault(cast(str, brush["export_resource_id"]), set()).add(
                    "pattern_export"
                )
    return result


def _command_brushes(command: dict[str, object]) -> tuple[dict[str, object], ...]:
    brush = command.get("brush")
    paint = command.get("paint")
    if isinstance(brush, dict):
        return (brush,)
    if isinstance(paint, dict) and isinstance(paint.get("brush"), dict):
        return (cast(dict[str, object], paint["brush"]),)
    return ()


def _retained_resources(
    scene: SchPaintIR, commands: list[dict[str, object]]
) -> list[dict[str, object]]:
    uses = _resource_ids(commands)
    retained = []
    for resource in scene.resources:
        if cast(str, resource.id) not in uses:
            continue
        value = resource.to_dict()
        value["uses"] = sorted(
            uses[cast(str, resource.id)], key=_RESOURCE_USE_ORDER.__getitem__
        )
        retained.append(value)
    return retained


def _document_mapping(
    *,
    source_kind: str,
    profile: str,
    viewport: _Rect | None,
    commands: list[dict[str, object]],
    resources: list[dict[str, object]],
    extensions: dict[str, object],
) -> dict[str, object]:
    return {
        "schema": SCHEMA_ID,
        "source_kind": source_kind,
        "profile": profile,
        "realization": "canonical_storage_snapshot",
        "coordinate_space": {
            "unit": "mil",
            "x_axis": "right",
            "y_axis": "up",
            "origin": "altium_source",
            "rectangle_order": "left_bottom_right_top",
            "pixel_rectangle_order": "left_top_right_bottom",
            "affine_convention": "row_vector_3x2",
            "angle_unit": "degree",
            "positive_rotation": "counterclockwise",
        },
        "viewport_mil": None if viewport is None else list(viewport),
        "geometry_bounds_mil": None,
        "commands": commands,
        "resources": resources,
        "extensions": extensions,
    }


def _transform_rect(rect: _Rect, transform: _Affine) -> _Rect:
    left, bottom, right, top = rect
    points = [
        _transform_point((left, bottom), transform),
        _transform_point((right, bottom), transform),
        _transform_point((right, top), transform),
        _transform_point((left, top), transform),
    ]
    return (
        min(point[0] for point in points),
        min(point[1] for point in points),
        max(point[0] for point in points),
        max(point[1] for point in points),
    )


def _transform_point(
    point: tuple[float, float], affine: _Affine
) -> tuple[float, float]:
    x, y = point
    m11, m12, m21, m22, dx, dy = affine
    return x * m11 + y * m21 + dx, x * m12 + y * m22 + dy


def _union_rects(rects: list[_Rect]) -> _Rect | None:
    if not rects:
        return None
    return (
        min(rect[0] for rect in rects),
        min(rect[1] for rect in rects),
        max(rect[2] for rect in rects),
        max(rect[3] for rect in rects),
    )


__all__ = (
    "SchPaintCommand",
    "SchPaintGroup",
    "SchPaintIR",
    "SchPaintPlacement",
    "SchPaintResource",
    "SchPaintSourceLink",
)
