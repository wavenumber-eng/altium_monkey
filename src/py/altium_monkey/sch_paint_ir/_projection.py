"""Exact pre-allocation budgets for Paint IR scene operations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from ._bounds import calculate_bounds
from ._canonical import canonical_size
from ._errors import SchPaintLimitError, SchPaintValidationError
from ._model import (
    SchPaintCommand,
    SchPaintIR,
    SchPaintPlacement,
    SchPaintResource,
    SchPaintSourceLink,
)
from ._png import decode_rgba8_png
from .generated import models as dto


type _Affine = tuple[float, float, float, float, float, float]
type _Rect = tuple[float, float, float, float]
_MAXIMUMS = {
    "placement_limit": 10_000,
    "command_limit": 50_000,
    "geometry_point_limit": 500_000,
    "style_element_limit": 100_000,
    "utf16_unit_limit": 4_000_000,
    "identity_limit": 10_000,
    "resource_limit": 1_024,
    "encoded_resource_limit": 32 * 1_048_576,
    "decoded_resource_limit": 128 * 1_048_576,
    "image_occurrence_limit": 4_096,
    "pattern_occurrence_limit": 4_096,
    "extension_entry_limit": 10_000,
    "canonical_byte_limit": 128 * 1_048_576,
}
_USE_ORDER = {"image": 0, "pattern_source": 1, "pattern_export": 2}


@dataclass(slots=True)
class _Totals:
    command_count: int = 0
    command_bytes: int = 0
    points: int = 0
    styles: int = 0
    utf16: int = 0
    groups: int = 0
    images: int = 0
    patterns: int = 0
    extensions: int = 0
    source_keys: set[str] = field(default_factory=set)


@dataclass(slots=True)
class _ResourceChoice:
    resource: SchPaintResource
    uses: set[str]
    semantic: tuple[object, ...]
    canonical_bytes: int
    utf16_units: int
    extension_entries: int


@dataclass(frozen=True, slots=True)
class _ResourceTotals:
    count: int
    canonical_bytes: int
    utf16_units: int
    extension_entries: int
    encoded_bytes: int
    decoded_bytes: int


class CompositionProjection:
    """Incrementally validate the exact next composed wire shape before copying."""

    def __init__(self, viewport: _Rect | None) -> None:
        self.explicit_viewport = viewport
        self.profile: str | None = None
        self.instance_ids: set[str] = set()
        self.totals = _Totals()
        self.resources: dict[str, _ResourceChoice] = {}
        self.resource_canonical_bytes = 0
        self.resource_utf16_units = 0
        self.resource_extension_entries = 0
        self.resource_encoded_bytes = 0
        self.resource_decoded_bytes = 0
        self.geometry_bounds: _Rect | None = None
        self.viewport_union: _Rect | None = None
        self.missing_nonempty_viewport = False
        self.placements = 0

    def add(self, placement: object) -> None:
        if not isinstance(placement, SchPaintPlacement):
            raise TypeError("placements must contain SchPaintPlacement values")
        if self.placements >= _MAXIMUMS["placement_limit"]:
            raise SchPaintLimitError("limit", "placement_limit")
        self._accept_identity(placement.instance_id, placement.scene.profile)
        bounds, group_bounds = _placed_bounds(placement.scene._dto, placement.transform)
        wrapper_id = f"group:0.{self.placements}"
        self._charge_mapping(_wrapper_begin(wrapper_id, bounds), group=True)
        self.totals.points += _rect_points(bounds)
        self._charge_mapping(_push_transform(placement.transform))
        for command in placement.scene.commands[1:-1]:
            projected = _project_command(
                command,
                wrapper_id,
                group_bounds,
                "placement",
                placement.instance_id,
            )
            self._charge_command(command, projected)
        self._charge_mapping(_pop_transform())
        self._charge_mapping(_end_group(wrapper_id))
        self.geometry_bounds = _union(self.geometry_bounds, bounds)
        self._accept_viewport(placement.scene, placement.transform)
        for resource in placement.scene.resources:
            self._accept_resource(resource)
        self.placements += 1
        self._check()

    def materialize_resources(self) -> list[dict[str, object]]:
        """Copy selected resource rows only after the projected output fits."""
        result = []
        for resource_id in sorted(self.resources):
            choice = self.resources[resource_id]
            value = choice.resource.to_dict()
            value["uses"] = sorted(choice.uses, key=_USE_ORDER.__getitem__)
            result.append(value)
        return result

    def _accept_identity(self, instance_id: str, profile: str) -> None:
        if instance_id in self.instance_ids:
            raise SchPaintValidationError("validation", "duplicate_instance_id")
        self.instance_ids.add(instance_id)
        if self.profile is None:
            self.profile = profile
        elif self.profile != profile:
            raise SchPaintValidationError("validation", "profile_mismatch")

    def _accept_viewport(self, scene: SchPaintIR, transform: _Affine) -> None:
        if not _has_draw_commands(scene):
            return
        if scene.viewport_mil is None:
            self.missing_nonempty_viewport = True
            return
        transformed = _transform_rect(scene.viewport_mil, transform)
        self.viewport_union = _union(self.viewport_union, transformed)

    def _charge_command(
        self, command: SchPaintCommand, projected: Mapping[str, object]
    ) -> None:
        from ._model import _command_cost

        self._charge_mapping(projected, group=command.kind == "begin_group")
        points, styles, images, patterns = _command_cost(command)
        self.totals.points += points
        self.totals.styles += styles
        self.totals.images += images
        self.totals.patterns += patterns

    def _charge_mapping(
        self, value: Mapping[str, object], *, group: bool = False
    ) -> None:
        self.totals.command_count += 1
        self.totals.command_bytes += canonical_size(value)
        self.totals.utf16 += _utf16_units(value)
        self.totals.extensions += _all_extension_entries(value)
        self.totals.groups += int(group)
        source = value.get("source")
        if isinstance(source, Mapping):
            self.totals.source_keys.add(cast(str, source["source_key"]))

    def _accept_resource(self, resource: SchPaintResource) -> None:
        resource_id = resource.id
        previous = self.resources.get(resource_id)
        if previous is None:
            choice = _resource_choice(resource, set(resource.uses), ())
            self._check((resource_id, choice))
            choice.semantic = _resource_semantic(resource)
            self._commit_resource(resource_id, choice)
            return
        if resource is previous.resource:
            return
        semantic = _candidate_resource_semantic(resource, previous)
        if previous.semantic != semantic:
            raise SchPaintValidationError("validation", "resource_id_collision")
        selected = (
            resource
            if _encoding_key(resource) < _encoding_key(previous.resource)
            else previous.resource
        )
        uses = previous.uses | set(resource.uses)
        if selected is previous.resource and uses == previous.uses:
            return
        choice = _resource_choice(selected, uses, previous.semantic)
        self._check((resource_id, choice))
        self._commit_resource(resource_id, choice)

    def _commit_resource(self, resource_id: str, choice: _ResourceChoice) -> None:
        previous = self.resources.get(resource_id)
        self.resource_canonical_bytes += choice.canonical_bytes
        self.resource_utf16_units += choice.utf16_units
        self.resource_extension_entries += choice.extension_entries
        self.resource_encoded_bytes += choice.resource.encoded_bytes
        self.resource_decoded_bytes += choice.resource.decoded_rgba_bytes
        if previous is not None:
            self.resource_canonical_bytes -= previous.canonical_bytes
            self.resource_utf16_units -= previous.utf16_units
            self.resource_extension_entries -= previous.extension_entries
            self.resource_encoded_bytes -= previous.resource.encoded_bytes
            self.resource_decoded_bytes -= previous.resource.decoded_rgba_bytes
        self.resources[resource_id] = choice

    def _check(
        self, resource_override: tuple[str, _ResourceChoice] | None = None
    ) -> None:
        viewport = self._result_viewport()
        profile = self.profile or "synthetic_onscreen"
        root_begin = _root_begin(self.geometry_bounds)
        root_end = _end_group("group:0")
        root_bytes = canonical_size(root_begin) + canonical_size(root_end)
        root_utf16 = _utf16_units(root_begin) + _utf16_units(root_end)
        resources = self._projected_resource_totals(resource_override)
        shell = _document_shell(profile, viewport, self.geometry_bounds)
        canonical = (
            canonical_size(shell)
            + root_bytes
            + self.totals.command_bytes
            + self.totals.command_count
            + 1
            + resources.canonical_bytes
            + max(0, resources.count - 1)
        )
        points = (
            self.totals.points
            + _rect_points(viewport)
            + 2 * _rect_points(self.geometry_bounds)
        )
        self._limits(
            commands=self.totals.command_count + 2,
            points=points,
            styles=self.totals.styles,
            utf16=_utf16_units(shell)
            + root_utf16
            + self.totals.utf16
            + resources.utf16_units,
            identities=self.totals.groups + 1 + len(self.totals.source_keys),
            resources=resources.count,
            encoded=resources.encoded_bytes,
            decoded=resources.decoded_bytes,
            images=self.totals.images,
            patterns=self.totals.patterns,
            extensions=self.totals.extensions + resources.extension_entries,
            canonical=canonical,
        )

    def _projected_resource_totals(
        self, override: tuple[str, _ResourceChoice] | None
    ) -> _ResourceTotals:
        if override is None:
            return self._current_resource_totals()
        resource_id, replacement = override
        previous = self.resources.get(resource_id)
        return _ResourceTotals(
            count=len(self.resources) + int(previous is None),
            canonical_bytes=self.resource_canonical_bytes
            + replacement.canonical_bytes
            - (0 if previous is None else previous.canonical_bytes),
            utf16_units=self.resource_utf16_units
            + replacement.utf16_units
            - (0 if previous is None else previous.utf16_units),
            extension_entries=self.resource_extension_entries
            + replacement.extension_entries
            - (0 if previous is None else previous.extension_entries),
            encoded_bytes=self.resource_encoded_bytes
            + replacement.resource.encoded_bytes
            - (0 if previous is None else previous.resource.encoded_bytes),
            decoded_bytes=self.resource_decoded_bytes
            + replacement.resource.decoded_rgba_bytes
            - (0 if previous is None else previous.resource.decoded_rgba_bytes),
        )

    def _current_resource_totals(self) -> _ResourceTotals:
        return _ResourceTotals(
            count=len(self.resources),
            canonical_bytes=self.resource_canonical_bytes,
            utf16_units=self.resource_utf16_units,
            extension_entries=self.resource_extension_entries,
            encoded_bytes=self.resource_encoded_bytes,
            decoded_bytes=self.resource_decoded_bytes,
        )

    def _result_viewport(self) -> _Rect | None:
        if self.explicit_viewport is not None:
            return self.explicit_viewport
        if self.missing_nonempty_viewport:
            return None
        return self.viewport_union

    @staticmethod
    def _limits(**values: int) -> None:
        reasons = {
            "commands": "command_limit",
            "points": "geometry_point_limit",
            "styles": "style_element_limit",
            "utf16": "utf16_unit_limit",
            "identities": "identity_limit",
            "resources": "resource_limit",
            "encoded": "encoded_resource_limit",
            "decoded": "decoded_resource_limit",
            "images": "image_occurrence_limit",
            "patterns": "pattern_occurrence_limit",
            "extensions": "extension_entry_limit",
            "canonical": "canonical_byte_limit",
        }
        for name, value in values.items():
            reason = reasons[name]
            if value > _MAXIMUMS[reason]:
                raise SchPaintLimitError("limit", reason)


def preflight_extraction(
    scene: SchPaintIR,
    commands: tuple[SchPaintCommand, ...],
    transform: _Affine,
    clips: list[tuple[_Affine, list[float]]],
    selected_occurrence: str,
    geometry: _Rect | None,
) -> None:
    """Validate an exact extraction projection before copying retained commands."""
    totals = _Totals()
    projected = _project_extraction_commands(
        commands, transform, clips, selected_occurrence, totals
    )
    for value in projected:
        _charge_total(totals, value)
    uses = _required_resource_uses(commands)
    resources = _project_extraction_resources(scene, uses)
    root_begin = _root_begin(geometry)
    root_end = _end_group("group:0")
    shell = _document_shell(
        scene.profile,
        scene.viewport_mil,
        geometry,
        source_kind="object",
        extensions=scene.extensions,
    )
    command_values = [root_begin, *projected, root_end]
    canonical = (
        canonical_size(shell)
        + sum(canonical_size(value) for value in command_values)
        + len(command_values)
        - 1
        + sum(canonical_size(value) for value in resources)
        + max(0, len(resources) - 1)
    )
    _check_extraction_values(
        scene, totals, shell, command_values, resources, geometry, canonical
    )


def _project_extraction_commands(
    commands: tuple[SchPaintCommand, ...],
    transform: _Affine,
    clips: list[tuple[_Affine, list[float]]],
    selected_occurrence: str,
    totals: _Totals,
) -> list[Mapping[str, object]]:
    from ._model import _command_cost

    projected: list[Mapping[str, object]] = []
    for clip_transform, rect in clips:
        projected.extend(
            (
                _push_transform(clip_transform),
                _push_clip(cast(_Rect, tuple(rect))),
                _pop_transform(),
            )
        )
        totals.points += 4
    projected.append(_push_transform(transform))
    root_selected = selected_occurrence == "group:0"
    for command in commands:
        projected.append(
            _project_extracted_command(command, selected_occurrence, root_selected)
        )
        points, styles, images, patterns = _command_cost(command)
        totals.points += points
        totals.styles += styles
        totals.images += images
        totals.patterns += patterns
    projected.append(_pop_transform())
    projected.extend(_pop_clip() for _clip in clips)
    return projected


def _project_extraction_resources(
    scene: SchPaintIR, uses: dict[str, set[str]]
) -> list[Mapping[str, object]]:
    return [
        _extracted_resource(resource, uses[resource.id])
        for resource in scene.resources
        if resource.id in uses
    ]


def _check_extraction_values(
    scene: SchPaintIR,
    totals: _Totals,
    shell: Mapping[str, object],
    command_values: list[Mapping[str, object]],
    resources: list[Mapping[str, object]],
    geometry: _Rect | None,
    canonical: int,
) -> None:
    _check_values(
        commands=len(command_values),
        points=totals.points
        + 2 * _rect_points(geometry)
        + _rect_points(scene.viewport_mil),
        styles=totals.styles,
        utf16=_utf16_units(shell)
        + sum(_utf16_units(value) for value in command_values)
        + sum(_utf16_units(value, skip_base64=True) for value in resources),
        identities=totals.groups + 1 + len(totals.source_keys),
        resources=len(resources),
        encoded=sum(cast(int, value["encoded_bytes"]) for value in resources),
        decoded=sum(cast(int, value["decoded_rgba_bytes"]) for value in resources),
        images=totals.images,
        patterns=totals.patterns,
        extensions=_all_extension_entries(shell)
        + totals.extensions
        + sum(_all_extension_entries(value) for value in resources),
        canonical=canonical,
    )


def _project_extracted_command(
    command: SchPaintCommand, selected_occurrence: str, root_selected: bool
) -> Mapping[str, object]:
    value = dict(command._value)
    occurrence = value.get("occurrence_id")
    if isinstance(occurrence, str):
        if root_selected:
            value["occurrence_id"] = occurrence
        else:
            value["occurrence_id"] = "group:0.0" + occurrence.removeprefix(
                selected_occurrence
            )
    if command.source is not None:
        value["source"] = _project_source(command.source, "extraction", None)
    return value


def _charge_total(totals: _Totals, value: Mapping[str, object]) -> None:
    totals.command_count += 1
    totals.command_bytes += canonical_size(value)
    totals.utf16 += _utf16_units(value)
    totals.extensions += _all_extension_entries(value)
    totals.groups += int(value["kind"] == "begin_group")
    source = value.get("source")
    if isinstance(source, Mapping):
        totals.source_keys.add(cast(str, source["source_key"]))


def _required_resource_uses(
    commands: tuple[SchPaintCommand, ...],
) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for command in commands:
        if command.kind == "draw_image":
            resource_id = cast(str, command.fields["resource_id"])
            result.setdefault(resource_id, set()).add("image")
        for brush in _command_brushes(command):
            if brush["kind"] == "pattern":
                source_id = cast(str, brush["source_resource_id"])
                export_id = cast(str, brush["export_resource_id"])
                result.setdefault(source_id, set()).add("pattern_source")
                result.setdefault(export_id, set()).add("pattern_export")
    return result


def _command_brushes(command: SchPaintCommand) -> tuple[Mapping[str, object], ...]:
    fields = command.fields
    if command.kind == "draw_text":
        return (cast(Mapping[str, object], fields["brush"]),)
    if command.kind not in {"draw_ellipse", "draw_polygons", "draw_rounded_rectangle"}:
        return ()
    paint = cast(Mapping[str, object], fields["paint"])
    if paint["kind"] != "fill":
        return ()
    return (cast(Mapping[str, object], paint["brush"]),)


def _extracted_resource(
    resource: SchPaintResource, uses: set[str]
) -> Mapping[str, object]:
    value = dict(resource._value)
    value["uses"] = tuple(sorted(uses, key=_USE_ORDER.__getitem__))
    return value


def _check_values(**values: int) -> None:
    reasons = {
        "commands": "command_limit",
        "points": "geometry_point_limit",
        "styles": "style_element_limit",
        "utf16": "utf16_unit_limit",
        "identities": "identity_limit",
        "resources": "resource_limit",
        "encoded": "encoded_resource_limit",
        "decoded": "decoded_resource_limit",
        "images": "image_occurrence_limit",
        "patterns": "pattern_occurrence_limit",
        "extensions": "extension_entry_limit",
        "canonical": "canonical_byte_limit",
    }
    for name, value in values.items():
        reason = reasons[name]
        if value > _MAXIMUMS[reason]:
            raise SchPaintLimitError("limit", reason)


def _project_command(
    command: SchPaintCommand,
    wrapper_id: str,
    group_bounds: Mapping[str, list[float] | None],
    lineage_kind: str,
    instance_id: str | None,
) -> Mapping[str, object]:
    value = dict(command._value)
    occurrence = value.get("occurrence_id")
    if isinstance(occurrence, str):
        value["occurrence_id"] = wrapper_id + occurrence.removeprefix("group:0")
    if command.kind == "begin_group":
        value["bounds_mil"] = group_bounds[cast(str, occurrence)]
    if command.source is not None:
        value["source"] = _project_source(command.source, lineage_kind, instance_id)
    return value


def _project_source(
    source: SchPaintSourceLink, lineage_kind: str, instance_id: str | None
) -> Mapping[str, object]:
    from ._model import _source_key

    locator: dict[str, object] = {
        "kind": lineage_kind,
        "base_source_key": source.source_key,
        "record_kind": source.record_kind,
        "unique_id": source.unique_id,
    }
    if instance_id is not None:
        locator["instance_id"] = instance_id
    result = dict(source._value)
    result["locator"] = locator
    result["source_key"] = _source_key(locator)
    return result


def _placed_bounds(
    document: dto.SchPaintDocumentA0, transform: _Affine
) -> tuple[_Rect | None, dict[str, list[float] | None]]:
    wrapper = dto.BeginGroup(
        occurrence_id="projection:wrapper",
        name="synthetic/ordinary/none/none",
        role="synthetic",
        paint_pass="ordinary",
        bounds_mil=None,
        source=None,
        extensions={},
    )
    commands: list[dto.Command] = [
        wrapper,
        dto.PushTransform(transform=list(transform), extensions={}),
        *document.commands[1:-1],
        dto.PopTransform(extensions={}),
        dto.EndGroup(occurrence_id="projection:wrapper", extensions={}),
    ]
    bounds, groups = calculate_bounds(commands)
    return None if bounds is None else cast(_Rect, tuple(bounds)), groups


def _resource_semantic(resource: SchPaintResource) -> tuple[object, ...]:
    rgba = decode_rgba8_png(resource.data, resource.width_px, resource.height_px)
    return _resource_semantic_with_rgba(resource, rgba)


def _candidate_resource_semantic(
    resource: SchPaintResource, previous: _ResourceChoice
) -> tuple[object, ...]:
    if resource.data == previous.resource.data:
        rgba = cast(bytes, previous.semantic[-1])
        return _resource_semantic_with_rgba(resource, rgba)
    return _resource_semantic(resource)


def _resource_semantic_with_rgba(
    resource: SchPaintResource, rgba: bytes
) -> tuple[object, ...]:
    return (
        resource.kind,
        resource.media_type,
        resource.width_px,
        resource.height_px,
        resource.extensions,
        rgba,
    )


def _resource_choice(
    resource: SchPaintResource, uses: set[str], semantic: tuple[object, ...]
) -> _ResourceChoice:
    choice = _ResourceChoice(resource, uses, semantic, 0, 0, 0)
    projected = _project_resource(choice)
    choice.canonical_bytes = canonical_size(projected)
    choice.utf16_units = _utf16_units(projected, skip_base64=True)
    choice.extension_entries = _all_extension_entries(projected)
    return choice


from ._model import _has_draw_commands


def _encoding_key(resource: SchPaintResource) -> tuple[str, bytes]:
    return resource.encoded_sha256, resource.data


def _project_resource(choice: _ResourceChoice) -> Mapping[str, object]:
    value = dict(choice.resource._value)
    value["uses"] = tuple(sorted(choice.uses, key=_USE_ORDER.__getitem__))
    return value


def _document_shell(
    profile: str,
    viewport: _Rect | None,
    geometry: _Rect | None,
    *,
    source_kind: str = "synthetic",
    extensions: Mapping[str, object] | None = None,
) -> Mapping[str, object]:
    return {
        "schema": "urn:altium-monkey:schema:sch-paint-ir:a0",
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
        "viewport_mil": viewport,
        "geometry_bounds_mil": geometry,
        "commands": [],
        "resources": [],
        "extensions": {} if extensions is None else extensions,
    }


def _root_begin(bounds: _Rect | None) -> Mapping[str, object]:
    return {
        "kind": "begin_group",
        "occurrence_id": "group:0",
        "name": "root",
        "role": "root",
        "paint_pass": "ordinary",
        "bounds_mil": bounds,
        "source": None,
        "extensions": {},
    }


def _wrapper_begin(occurrence: str, bounds: _Rect | None) -> Mapping[str, object]:
    return {
        "kind": "begin_group",
        "occurrence_id": occurrence,
        "name": "synthetic/ordinary/none/none",
        "role": "synthetic",
        "paint_pass": "ordinary",
        "bounds_mil": bounds,
        "source": None,
        "extensions": {},
    }


def _end_group(occurrence: str) -> Mapping[str, object]:
    return {"kind": "end_group", "occurrence_id": occurrence, "extensions": {}}


def _push_transform(transform: _Affine) -> Mapping[str, object]:
    return {"kind": "push_transform", "transform": transform, "extensions": {}}


def _pop_transform() -> Mapping[str, object]:
    return {"kind": "pop_transform", "extensions": {}}


def _push_clip(rect: _Rect) -> Mapping[str, object]:
    return {"kind": "push_clip", "rect_mil": rect, "extensions": {}}


def _pop_clip() -> Mapping[str, object]:
    return {"kind": "pop_clip", "extensions": {}}


def _utf16_units(value: object, *, skip_base64: bool = False) -> int:
    pending: list[tuple[object, str | None]] = [(value, None)]
    count = 0
    while pending:
        current, field_name = pending.pop()
        if isinstance(current, str):
            if not skip_base64 or field_name != "data_base64":
                # codec: UTF-16 code-unit count
                count += len(current.encode("utf-16-le")) // 2
        elif isinstance(current, Mapping):
            pending.extend((child, key) for key, child in current.items())
        elif isinstance(current, tuple | list):
            pending.extend((child, None) for child in current)
    return count


def _all_extension_entries(value: object) -> int:
    pending: list[tuple[object, str | None]] = [(value, None)]
    count = 0
    while pending:
        current, field_name = pending.pop()
        if isinstance(current, Mapping):
            if field_name == "extensions":
                count += _extension_entries(current)
            else:
                pending.extend((child, key) for key, child in current.items())
        elif isinstance(current, tuple | list):
            pending.extend((child, None) for child in current)
    return count


def _extension_entries(value: Mapping[object, object]) -> int:
    count = len(value)
    pending = list(value.values())
    while pending:
        current = pending.pop()
        if isinstance(current, Mapping):
            count += len(current)
            pending.extend(current.values())
        elif isinstance(current, tuple | list):
            pending.extend(current)
    return count


def _rect_points(value: _Rect | None) -> int:
    return 0 if value is None else 4


def _union(left: _Rect | None, right: _Rect | None) -> _Rect | None:
    if left is None:
        return right
    if right is None:
        return left
    return (
        min(left[0], right[0]),
        min(left[1], right[1]),
        max(left[2], right[2]),
        max(left[3], right[3]),
    )


def _transform_rect(rect: _Rect, transform: _Affine) -> _Rect:
    left, bottom, right, top = rect
    points = tuple(
        _transform(point, transform)
        for point in ((left, bottom), (right, bottom), (right, top), (left, top))
    )
    return (
        min(point[0] for point in points),
        min(point[1] for point in points),
        max(point[0] for point in points),
        max(point[1] for point in points),
    )


from ._model import _transform_point as _transform


__all__ = ("CompositionProjection", "preflight_extraction")
