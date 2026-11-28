"""Owned, bounded construction of internal ordinary Paint IR scenes."""

from __future__ import annotations

import copy
import copyreg
import re
from base64 import b64encode
from copy import deepcopy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from types import (
    MappingProxyType,
    BuiltinFunctionType,
    FunctionType,
    GetSetDescriptorType,
    MemberDescriptorType,
    MethodDescriptorType,
    WrapperDescriptorType,
)
from typing import Literal, cast

import msgspec

from altium_monkey.altium_schematic_contract import SchematicContractError

from . import generated as dto
from .generated import models as _dto_models
from ._bounds import calculate_bounds
from ._errors import (
    SchPaintRenderError,
    SchPaintValidationError,
    translate_contract_error,
)
from ._model import SchPaintIR
from ._resources import PreparedRaster
from ._artwork import EDITOR_ARTWORK_EXTENSION, EditorArtworkKind
from ._semantics import (
    _brush_points,
    _command_styles,
    _paint_points,
    _validate_brush,
    _validate_font,
    _validate_stroke,
    _value_utf16_units,
)


type _LineGroupRole = Literal[
    "root", "document", "document_items", "source", "derived_source", "editor_artwork"
]
type _Rect = tuple[float, float, float, float]
type _Point = tuple[float, float]
type _DrawMetadata = (
    dto.DrawLines
    | dto.DrawArc
    | dto.DrawEllipse
    | dto.DrawPolygons
    | dto.DrawRoundedRectangle
)

_RESOURCE_ID_WIDTH = len("sha256:") + 2 * sha256().digest_size

STORAGE_UNITS_PER_MIL = 6.399999838322401
SOURCE_ORIGIN_MIL = 10_000.0


@dataclass(frozen=True, slots=True)
class _PendingCost:
    points: int
    styles: int
    utf16: int


@dataclass(frozen=True, slots=True)
class BuilderCheckpoint:
    """Construction state before one source object, for leaving it out."""

    commands: int
    groups: tuple[str, ...]
    group_roles: tuple[str, ...]
    group_begins: tuple[int, ...]
    child_counts: tuple[int, ...]
    sources: tuple[dto.SourceLink | None, ...]
    bound_groups: tuple[bool, ...]
    source_keys: int
    identity_count: int
    point_count: int
    style_count: int
    utf16_count: int
    document_has_bounds: bool
    automatic_junctions: int
    automatic_junction_bytes: int
    resources: int
    encoded_resource_bytes: int
    decoded_resource_bytes: int
    image_count: int
    owned_eligible: bool


@dataclass(slots=True)
class SceneBuilder:
    """Construct ordinary source-mil groups and resolved drawing commands."""

    _source_kind: dto.SourceKind = field(kw_only=True, repr=False)
    _profile: dto.PaintProfile = field(default="onscreen", kw_only=True, repr=False)
    _viewport_mil: tuple[float, float, float, float] | None = field(
        default=None, kw_only=True, repr=False
    )
    _commands: list[dto.Command] = field(default_factory=list, init=False)
    _groups: list[str] = field(default_factory=list, init=False)
    _group_roles: list[str] = field(default_factory=list, init=False)
    _group_begins: list[int] = field(default_factory=list, init=False)
    _child_counts: list[int] = field(default_factory=list, init=False)
    _sources: list[dto.SourceLink | None] = field(default_factory=list, init=False)
    _source_keys: set[str] = field(default_factory=set, init=False)
    _source_key_order: list[str] = field(default_factory=list, init=False)
    _identity_count: int = field(default=0, init=False)
    _point_count: int = field(default=0, init=False)
    _style_count: int = field(default=0, init=False)
    _utf16_count: int = field(default=0, init=False)
    _header: dto.SchPaintDocumentA0 = field(init=False, repr=False)
    _bound_groups: list[bool] = field(default_factory=list, init=False)
    _document_has_bounds: bool = field(default=False, init=False)
    _sealed: bool = field(default=False, init=False)
    _auto_junctions_on_top: bool = field(default=False, init=False)
    _automatic_junctions: list[
        tuple[str, dto.SourceLink | None, tuple[dto.DrawRoundedRectangle, ...], int]
    ] = field(default_factory=list, init=False)
    _automatic_junction_bytes: int = field(default=0, init=False)
    _resources: dict[str, dto.Resource] = field(default_factory=dict, init=False)
    _encoded_resource_bytes: int = field(default=0, init=False)
    _decoded_resource_bytes: int = field(default=0, init=False)
    _image_count: int = field(default=0, init=False)

    _owned_eligible: bool = field(default=False, init=False, repr=False)
    _owned_witnesses: tuple[object, ...] | None = field(
        default=None, init=False, repr=False
    )

    @classmethod
    def _for_owned_producer(
        cls,
        *,
        _source_kind: dto.SourceKind,
        _profile: dto.PaintProfile = "onscreen",
        _viewport_mil: tuple[float, float, float, float] | None = None,
    ) -> SceneBuilder:
        builder = cls(
            _source_kind=_source_kind, _profile=_profile, _viewport_mil=_viewport_mil
        )
        builder._owned_witnesses = _copy_witnesses()
        builder._owned_eligible = (
            _same_witnesses(builder._owned_witnesses, _STANDARD_COPY_WITNESSES)
            and _native_fields_current()
        )
        return builder

    def _owned_metadata(self, command: dto.Command) -> bool:
        if not self._owned_eligible:
            return False
        source = self._sources[-1] if self._sources else None
        return _native_metadata(command, source)

    def _retain_owned_proof(self, eligible: bool) -> None:
        if self._owned_eligible:
            self._owned_eligible = eligible

    def _finish_owned_producer(self) -> SchPaintIR:
        """Consume only a proven, nonescaping internal producer construction."""
        self._check_open()
        if self._groups or not self._commands:
            raise SchPaintRenderError("render", "producer_incomplete_groups")
        if not (
            self._owned_eligible
            and _same_witnesses(self._owned_witnesses, _copy_witnesses())
            and _native_fields_current()
        ):
            return self.finish()
        self._sealed = True
        bounds, group_bounds = calculate_bounds(self._commands)
        commands = [
            msgspec.structs.replace(
                command, bounds_mil=group_bounds[command.occurrence_id]
            )
            if isinstance(command, dto.BeginGroup)
            else command
            for command in self._commands
        ]
        document = msgspec.structs.replace(
            deepcopy(self._header),
            geometry_bounds_mil=bounds,
            commands=commands,
            resources=[
                deepcopy(self._resources[key]) for key in sorted(self._resources)
            ],
        )
        self._commands.clear()
        self._source_keys.clear()
        self._source_key_order.clear()
        self._resources.clear()
        return SchPaintIR._from_dto(document)

    def __post_init__(self) -> None:
        self._header = _document_header(
            self._source_kind, self._viewport_mil, profile=self._profile
        )
        units = _value_utf16_units(self._header)
        self._utf16_count = units

    def checkpoint(self) -> BuilderCheckpoint:
        """Record construction state before one source object."""
        return BuilderCheckpoint(
            commands=len(self._commands),
            groups=tuple(self._groups),
            group_roles=tuple(self._group_roles),
            group_begins=tuple(self._group_begins),
            child_counts=tuple(self._child_counts),
            sources=tuple(self._sources),
            bound_groups=tuple(self._bound_groups),
            source_keys=len(self._source_key_order),
            identity_count=self._identity_count,
            point_count=self._point_count,
            style_count=self._style_count,
            utf16_count=self._utf16_count,
            document_has_bounds=self._document_has_bounds,
            automatic_junctions=len(self._automatic_junctions),
            automatic_junction_bytes=self._automatic_junction_bytes,
            resources=len(self._resources),
            encoded_resource_bytes=self._encoded_resource_bytes,
            decoded_resource_bytes=self._decoded_resource_bytes,
            image_count=self._image_count,
            owned_eligible=self._owned_eligible,
        )

    def rollback(self, checkpoint: BuilderCheckpoint) -> None:
        """Remove everything one source object added since `checkpoint`."""
        self._check_open()
        del self._commands[checkpoint.commands :]
        self._groups[:] = checkpoint.groups
        self._group_roles[:] = checkpoint.group_roles
        self._group_begins[:] = checkpoint.group_begins
        self._child_counts[:] = checkpoint.child_counts
        self._sources[:] = checkpoint.sources
        self._bound_groups[:] = checkpoint.bound_groups
        for key in self._source_key_order[checkpoint.source_keys :]:
            self._source_keys.discard(key)
        del self._source_key_order[checkpoint.source_keys :]
        self._identity_count = checkpoint.identity_count
        self._point_count = checkpoint.point_count
        self._style_count = checkpoint.style_count
        self._utf16_count = checkpoint.utf16_count
        self._document_has_bounds = checkpoint.document_has_bounds
        del self._automatic_junctions[checkpoint.automatic_junctions :]
        self._automatic_junction_bytes = checkpoint.automatic_junction_bytes
        for key in list(self._resources)[checkpoint.resources :]:
            del self._resources[key]
        self._encoded_resource_bytes = checkpoint.encoded_resource_bytes
        self._decoded_resource_bytes = checkpoint.decoded_resource_bytes
        self._image_count = checkpoint.image_count
        self._owned_eligible = checkpoint.owned_eligible

    def begin(self, role: _LineGroupRole, source: dto.SourceLink | None = None) -> str:
        """Open one ordinary group with a construction-owned occurrence ID."""
        return self._begin(role, "ordinary", source)

    def begin_background(self) -> str:
        """Open the source-free sheet background in the existing group stack."""
        return self._begin("background", "background", None)

    def begin_transparent_back(
        self,
        role: Literal["transparent_back", "derived_source"],
        source: dto.SourceLink | None = None,
    ) -> str:
        """Open a governed transparent-back container or derived boundary."""
        return self._begin(role, "transparent_back", source)

    def _begin(
        self,
        role: _LineGroupRole
        | Literal["background", "transparent_back", "derived_source"],
        paint_pass: Literal["ordinary", "background", "transparent_back"],
        source: dto.SourceLink | None,
    ) -> str:
        self._check_append()
        self._check_identity(source)
        occurrence = self._peek_occurrence()
        record_kind = "none" if source is None else source.record_kind
        source_role = "none" if source is None else source.role
        name = (
            "root"
            if role == "root"
            else f"{role}/{paint_pass}/{record_kind}/{source_role}"
        )
        command = dto.BeginGroup(
            occurrence_id=occurrence,
            name=name,
            role=role,
            paint_pass=paint_pass,
            bounds_mil=None,
            source=source,
            extensions={},
        )
        cost = self._check_cost(command, 0, has_bounds=False)
        eligible = self._owned_metadata(command)
        owned = deepcopy(command)
        self._commit_cost(cost, has_bounds=False)
        if (
            owned.source is not None
            and owned.source.source_key not in self._source_keys
        ):
            self._source_keys.add(owned.source.source_key)
            self._source_key_order.append(owned.source.source_key)
        if self._groups:
            self._child_counts[-1] += 1
        self._commands.append(owned)
        self._groups.append(occurrence)
        self._group_roles.append(role)
        self._group_begins.append(len(self._commands) - 1)
        self._child_counts.append(0)
        self._sources.append(owned.source)
        self._bound_groups.append(False)
        self._identity_count += 1
        self._retain_owned_proof(eligible)
        return occurrence

    def end(self) -> None:
        """Close the active group without exposing retained command containers."""
        self._check_append()
        if not self._groups:
            raise SchPaintRenderError("render", "producer_group_underflow")
        occurrence = self._groups[-1]
        command = dto.EndGroup(occurrence_id=occurrence, extensions={})
        cost = self._check_cost(command, 0, has_bounds=False)
        eligible = self._owned_metadata(command)
        owned = deepcopy(command)
        self._commit_cost(cost, has_bounds=False)
        self._groups.pop()
        self._group_roles.pop()
        self._group_begins.pop()
        self._child_counts.pop()
        self._sources.pop()
        self._bound_groups.pop()
        self._commands.append(owned)
        self._retain_owned_proof(eligible)

    def line(
        self,
        start_mil: tuple[float, float],
        end_mil: tuple[float, float],
        stroke: dto.Stroke,
    ) -> None:
        """Append one two-point line to the active group."""
        self._check_draw()
        command = dto.DrawLines(
            points_mil=[], stroke=stroke, source=self._sources[-1], extensions={}
        )
        cost = self._check_cost(command, 2, has_bounds=True)
        eligible = self._owned_metadata(command)
        detached = _copy_draw_metadata(command, self._sources[-1], eligible)
        points, native = _owned_points((start_mil, end_mil), eligible)
        owned = msgspec.structs.replace(detached, points_mil=points)
        self._append_draw(owned, cost, has_bounds=True)
        self._retain_owned_proof(native)

    def polyline(
        self, points_mil: tuple[tuple[float, float], ...], stroke: dto.Stroke
    ) -> None:
        """Append one bounded managed polyline with detached point containers."""
        self._check_draw()
        command = dto.DrawLines(
            points_mil=[], stroke=stroke, source=self._sources[-1], extensions={}
        )
        cost = self._check_cost(command, len(points_mil), has_bounds=bool(points_mil))
        eligible = self._owned_metadata(command)
        detached = _copy_draw_metadata(command, self._sources[-1], eligible)
        points, native = _owned_points(points_mil, eligible)
        owned = msgspec.structs.replace(detached, points_mil=points)
        self._append_draw(owned, cost, has_bounds=bool(points_mil))
        self._retain_owned_proof(native)

    def check_polyline_points(self, point_count: int) -> None:
        """Check the next polyline before expansion without reserving its cost."""
        self._check_draw()
        self._check_points(point_count, has_bounds=point_count > 0)

    def rectangle(
        self,
        rect_mil: tuple[float, float, float, float],
        paint: dto.ShapePaint,
        *,
        radius_mil: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        """Append an ordinary rectangle with separately realized corner radii."""
        self._check_draw()
        command = dto.DrawRoundedRectangle(
            rect_mil=[],
            radius_x_mil=radius_mil[0],
            radius_y_mil=radius_mil[1],
            paint=paint,
            source=self._sources[-1],
            extensions={},
        )
        cost = self._check_cost(command, 4 + _paint_points(paint), has_bounds=True)
        eligible = self._owned_metadata(command)
        detached = _copy_draw_metadata(command, self._sources[-1], eligible)
        rect, native = _owned_numbers(rect_mil, eligible)
        owned = msgspec.structs.replace(detached, rect_mil=rect)
        self._append_draw(owned, cost, has_bounds=True)
        self._retain_owned_proof(native)

    def automatic_junction(
        self,
        rect_mil: _Rect,
        radius_mil: _Point,
        fill: dto.FillPaint,
        stroke: dto.StrokePaint,
    ) -> None:
        """Emit or retain only the native automatic fill/outline pair."""
        if not self._auto_junctions_on_top:
            self.rectangle(rect_mil, fill, radius_mil=radius_mil)
            self.rectangle(rect_mil, stroke, radius_mil=radius_mil)
            return
        self._check_draw()
        if self._group_roles[-1] != "source":
            raise SchPaintRenderError("render", "automatic_junction_owner_differs")
        source = self._sources[-1]
        # All actual auto suffixes use absolute coordinates and no open clip;
        # the builder exposes clips only as complete owned text/image packets.
        _check_rect(rect_mil, nondegenerate=False)
        _check_point(radius_mil)
        packet = tuple(
            dto.DrawRoundedRectangle(
                rect_mil=list(rect_mil),
                radius_x_mil=radius_mil[0],
                radius_y_mil=radius_mil[1],
                paint=paint,
                source=source,
                extensions={},
            )
            for paint in (fill, stroke)
        )
        self._check_packet(packet, 8, has_bounds=True)
        # Actual packet structure is fixed: two native rounded rectangles,
        # solid fill/stroke, empty extension/dash maps, and one construction-
        # owned source link. 4096 covers their fixed containers/list growth;
        # four bytes per retained UTF16 unit cover every string payload.
        scratch = 4096 + 4 * _metadata_utf16(packet)
        self._automatic_junctions.append(
            (self._groups[-1], source, packet, self._group_begins[-1])
        )
        self._automatic_junction_bytes += scratch

    def flush_automatic_junctions(self) -> Mapping[str, tuple[str, ...]]:
        """Append real derived occurrences after DocumentItems artwork."""
        if not self._auto_junctions_on_top:
            return MappingProxyType({})
        self._check_draw()
        if self._group_roles[-1] != "document_items":
            raise SchPaintRenderError(
                "render", "automatic_junction_flush_owner_differs"
            )
        overlays: dict[str, list[str]] = {}
        # True source-group preorder matches exported owner Items before Groups;
        # the stable sort preserves each owner's Wire/Bus hotspot chronology.
        self._automatic_junctions.sort(key=lambda value: value[3])
        for owner, source, packet, _owner_begin in self._automatic_junctions:
            occurrence = self.begin("derived_source", source)
            overlays.setdefault(owner, []).append(occurrence)
            for marker in packet:
                if marker.source is not source:
                    raise SchPaintRenderError(
                        "render", "automatic_junction_source_differs"
                    )
                self.rectangle(
                    cast(_Rect, tuple(marker.rect_mil)),
                    marker.paint,
                    radius_mil=(marker.radius_x_mil, marker.radius_y_mil),
                )
            self.end()
        self._automatic_junctions.clear()
        self._automatic_junction_bytes = 0
        return MappingProxyType({owner: tuple(ids) for owner, ids in overlays.items()})

    def arc(
        self,
        center_mil: tuple[float, float],
        size_mil: tuple[float, float],
        start_degree: float,
        sweep_degree: float,
        stroke: dto.Stroke,
    ) -> None:
        """Append one resolved arc to the active source boundary."""
        self._check_draw()
        command = dto.DrawArc(
            center_mil=[],
            width_mil=size_mil[0],
            height_mil=size_mil[1],
            start_degree=start_degree,
            sweep_degree=sweep_degree,
            stroke=stroke,
            source=self._sources[-1],
            extensions={},
        )
        cost = self._check_cost(command, 1, has_bounds=sweep_degree != 0.0)
        eligible = self._owned_metadata(command)
        detached = _copy_draw_metadata(command, self._sources[-1], eligible)
        center, native = _owned_numbers(center_mil, eligible)
        owned = msgspec.structs.replace(detached, center_mil=center)
        self._append_draw(owned, cost, has_bounds=sweep_degree != 0.0)
        self._retain_owned_proof(native)

    def polygon(
        self, points_mil: tuple[tuple[float, float], ...], paint: dto.PolygonPaint
    ) -> None:
        """Append one closed figure without retaining caller point containers."""
        self._check_draw()
        command = dto.DrawPolygons(
            figures_mil=[], paint=paint, source=self._sources[-1], extensions={}
        )
        cost = self._check_cost(
            command, len(points_mil) + _paint_points(paint), has_bounds=bool(points_mil)
        )
        eligible = self._owned_metadata(command)
        detached = _copy_draw_metadata(command, self._sources[-1], eligible)
        points, native = _owned_points(points_mil, eligible)
        owned = msgspec.structs.replace(detached, figures_mil=[points])
        self._append_draw(owned, cost, has_bounds=bool(points_mil))
        self._retain_owned_proof(native)

    def text(
        self,
        anchor_mil: tuple[float, float],
        text: str,
        font: dto.Font,
        brush: dto.SolidBrush,
    ) -> None:
        """Append resolved ordinary text without retaining caller-owned data."""
        self._check_draw()
        command = dto.DrawText(
            anchor_mil=[],
            text=text,
            font=font,
            brush=brush,
            source=self._sources[-1],
            extensions={},
        )
        cost = self._check_cost(command, 1 + _brush_points(brush), has_bounds=True)
        eligible = self._owned_metadata(command)
        detached = _copy_draw_metadata(command, self._sources[-1], eligible)
        anchor, native = _owned_numbers(anchor_mil, eligible)
        owned = msgspec.structs.replace(detached, anchor_mil=anchor)
        self._append_draw(owned, cost, has_bounds=True)
        self._retain_owned_proof(native)

    def finish(self) -> SchPaintIR:
        """Seal and detach the complete graph before making its public wrapper."""
        self._check_open()
        if self._groups or not self._commands:
            raise SchPaintRenderError("render", "producer_incomplete_groups")
        self._sealed = True
        # Generated DTOs are shallow-frozen. Detach nested strokes, points and
        # extensions so source or builder aliases cannot change the scene wire.
        commands = deepcopy(self._commands)
        bounds, group_bounds = calculate_bounds(commands)
        commands = [
            msgspec.structs.replace(
                command, bounds_mil=group_bounds[command.occurrence_id]
            )
            if isinstance(command, dto.BeginGroup)
            else command
            for command in commands
        ]
        document = msgspec.structs.replace(
            deepcopy(self._header),
            geometry_bounds_mil=bounds,
            commands=commands,
            resources=[
                deepcopy(self._resources[key]) for key in sorted(self._resources)
            ],
        )
        self._commands.clear()
        self._source_keys.clear()
        self._source_key_order.clear()
        self._resources.clear()
        return SchPaintIR._from_dto(document)

    def check_text_input(self, text: str) -> None:
        """Check an inevitable unchanged output string without reserving cost."""
        self._check_draw()
        self.check_text_units(_metadata_utf16(text))

    def check_text_units(self, units: int) -> None:
        """Check a proved emitted UTF-16 count before allocating its string."""
        self._check_draw()
        if isinstance(units, bool) or not isinstance(units, int) or units < 0:
            raise SchPaintRenderError("render", "producer_invalid_utf16_cost")

    def check_source_link_units(self, cumulative_units: int) -> None:
        """Check emitted-link work plus the fixed header without reserving cost."""
        self._check_append()
        if (
            isinstance(cumulative_units, bool)
            or not isinstance(cumulative_units, int)
            or cumulative_units < 0
        ):
            raise SchPaintRenderError("render", "producer_invalid_utf16_cost")

    def check_text(
        self,
        text: str,
        font: dto.Font,
        brush: dto.Brush,
        *,
        clip_rect_mil: _Rect | None = None,
    ) -> None:
        """Check resolved output metadata before caller geometry preparation."""
        self._check_draw()
        commands = self._text_packet(
            text, font, brush, clipped=clip_rect_mil is not None
        )
        points = 1 + _brush_points(brush) + (4 if clip_rect_mil is not None else 0)
        self._check_packet(commands, points, has_bounds=True)
        _check_text_style(font, brush)
        if clip_rect_mil is not None:
            _check_rect(clip_rect_mil, nondegenerate=False)

    def check_draw_commands(self, count: int) -> None:
        """Check inevitable draw commands before expansion without reserving cost."""
        self._check_draw()
        if count < 0:
            raise SchPaintRenderError("render", "producer_negative_cost")

    def check_draw_packet(
        self,
        commands: tuple[_DrawMetadata, ...],
        *,
        point_count: int,
        has_bounds: bool,
    ) -> None:
        """Check fixed-size draw skeletons without copying expanded geometry."""
        self._check_draw()
        if point_count < 0:
            raise SchPaintRenderError("render", "producer_negative_cost")
        self._check_points(point_count, has_bounds=has_bounds)
        for command in commands:
            _check_draw_skeleton(command)
        self._check_packet(
            commands, point_count, has_bounds=has_bounds, bind_source=True
        )

    def check_artwork_images(self, count: int) -> None:
        """Check a future source-free artwork group before tile allocation."""
        self.check_draw_commands(count)

    def check_image(
        self,
        *,
        border_paint: dto.StrokePaint | None = None,
        artwork_kind: EditorArtworkKind | None = None,
    ) -> None:
        """Check inevitable image costs before decoding, without unique charges."""
        self._check_image_occurrence()
        commands = self._image_packet("", 1.0, border_paint, artwork_kind)
        points = 8 + (0 if border_paint is None else 4 + _paint_points(border_paint))
        self._check_packet(
            commands, points, has_bounds=True, additional_utf16=_RESOURCE_ID_WIDTH
        )
        if border_paint is not None:
            _check_border_style(border_paint)

    def image(
        self,
        resource: PreparedRaster | dto.ResourceId,
        *,
        destination_mil: _Rect,
        source_pixel: _Rect,
        opacity: float,
        border: tuple[_Rect, dto.StrokePaint] | None = None,
        artwork_kind: EditorArtworkKind | None = None,
    ) -> dto.ResourceId:
        """Atomically own one image and its optional source-native border."""
        self._check_image_occurrence()
        metadata, prepared = self._image_resource(resource)
        paint = None if border is None else border[1]
        commands = self._image_packet(metadata.id, opacity, paint, artwork_kind)
        points = 8 + (0 if paint is None else 4 + _paint_points(paint))
        resource_utf16 = 0 if prepared is None else _metadata_utf16(metadata)
        cost = self._check_packet(
            commands, points, has_bounds=True, additional_utf16=resource_utf16
        )
        _check_image_geometry(destination_mil, source_pixel, opacity, metadata)
        if border is not None:
            _check_rect(border[0], nondegenerate=False)
            _check_border_style(border[1])
        eligible = all(self._owned_metadata(command) for command in commands)
        owned_commands, native = _own_image_packet_proven(
            commands, destination_mil, source_pixel, border, eligible
        )
        owned_resource = (
            None
            if prepared is None
            else msgspec.structs.replace(
                metadata, data_base64=b64encode(prepared.encoded_png).decode("ascii")
            )
        )
        self._commit_image(owned_commands, cost, owned_resource)
        self._retain_owned_proof(native)
        return metadata.id

    def clipped_text(
        self,
        rect_mil: _Rect,
        anchor_mil: _Point,
        text: str,
        font: dto.Font,
        brush: dto.Brush,
    ) -> None:
        """Append one balanced clip/text/pop packet with no exposed clip scope."""
        self._check_draw()
        commands = self._text_packet(text, font, brush, clipped=True)
        cost = self._check_packet(commands, 5 + _brush_points(brush), has_bounds=True)
        _check_rect(rect_mil, nondegenerate=False)
        _check_point(anchor_mil)
        _check_text_style(font, brush)
        eligible = all(self._owned_metadata(command) for command in commands)
        owned, native = _own_clipped_text_proven(
            commands, rect_mil, anchor_mil, eligible
        )
        self._commit_cost(cost, has_bounds=True)
        self._commands.extend(owned)
        self._retain_owned_proof(native)

    def _text_packet(
        self,
        text: str,
        font: dto.Font,
        brush: dto.Brush,
        *,
        clipped: bool,
    ) -> tuple[dto.Command, ...]:
        command = dto.DrawText(
            anchor_mil=[],
            text=text,
            font=font,
            brush=brush,
            source=self._sources[-1],
            extensions={},
        )
        if not clipped:
            return (command,)
        return (
            dto.PushClip(rect_mil=[], extensions={}),
            command,
            dto.PopClip(extensions={}),
        )

    def _image_packet(
        self,
        resource_id: str,
        opacity: float,
        border_paint: dto.StrokePaint | None,
        artwork_kind: EditorArtworkKind | None = None,
    ) -> tuple[dto.DrawImage | dto.DrawRoundedRectangle, ...]:
        image = dto.DrawImage(
            destination_mil=[],
            source_pixel=[],
            opacity=opacity,
            resource_id=resource_id,
            source=self._sources[-1],
            extensions=_artwork_extensions(artwork_kind),
        )
        if border_paint is None:
            return (image,)
        border = dto.DrawRoundedRectangle(
            rect_mil=[],
            radius_x_mil=0.0,
            radius_y_mil=0.0,
            paint=border_paint,
            source=self._sources[-1],
            extensions={},
        )
        return image, border

    def _check_image_occurrence(self) -> None:
        self._check_draw()

    def _image_resource(
        self,
        resource: PreparedRaster | dto.ResourceId,
    ) -> tuple[dto.Resource, PreparedRaster | None]:
        resource_id = (
            resource.resource_id if isinstance(resource, PreparedRaster) else resource
        )
        _check_resource_id(resource_id)
        owned = self._resources.get(resource_id)
        if owned is not None:
            return owned, None
        if isinstance(resource, str):
            raise SchPaintRenderError("render", "producer_unowned_resource")
        _check_prepared_raster(resource)
        metadata = dto.Resource(
            id=resource.resource_id,
            kind="png",
            uses=["image"],
            media_type="image/png",
            width_px=resource.width_px,
            height_px=resource.height_px,
            encoded_sha256=sha256(resource.encoded_png).hexdigest(),
            encoded_bytes=len(resource.encoded_png),
            decoded_rgba_bytes=resource.decoded_rgba_bytes,
            data_base64="",
            extensions={},
        )
        return metadata, resource

    def _commit_image(
        self,
        commands: tuple[dto.Command, ...],
        cost: _PendingCost,
        resource: dto.Resource | None,
    ) -> None:
        self._commit_cost(cost, has_bounds=True)
        if resource is not None:
            self._resources[resource.id] = resource
            self._encoded_resource_bytes += resource.encoded_bytes
            self._decoded_resource_bytes += resource.decoded_rgba_bytes
        self._image_count += 1
        self._commands.extend(commands)

    def _check_packet(
        self,
        commands: tuple[dto.Command, ...],
        count: int,
        *,
        has_bounds: bool,
        additional_utf16: int = 0,
        bind_source: bool = False,
    ) -> _PendingCost:
        if count < 0 or additional_utf16 < 0:
            raise SchPaintRenderError("render", "producer_negative_cost")
        points = self._check_points(count, has_bounds=has_bounds)
        styles = sum(_command_styles(command) for command in commands)
        units = (
            sum(
                _metadata_utf16(
                    msgspec.structs.replace(command, source=self._sources[-1])
                    if bind_source
                    else command
                )
                for command in commands
            )
            + additional_utf16
        )
        return _PendingCost(points, styles, units)

    def _check_points(self, count: int, *, has_bounds: bool) -> int:
        additional = count
        if has_bounds:
            additional += 4 * (
                self._bound_groups.count(False) + int(not self._document_has_bounds)
            )
        return additional

    def _check_cost(
        self, command: dto.Command, count: int, *, has_bounds: bool
    ) -> _PendingCost:
        points = self._check_points(count, has_bounds=has_bounds)
        styles = _command_styles(command)
        try:
            utf16 = _value_utf16_units(command)
        except UnicodeEncodeError as error:
            raise SchPaintValidationError(
                "validation", "invariant", detail="lone surrogate in producer metadata"
            ) from error
        return _PendingCost(points, styles, utf16)

    def _append_draw(
        self, command: dto.Command, cost: _PendingCost, *, has_bounds: bool
    ) -> None:
        self._commit_cost(cost, has_bounds=has_bounds)
        self._commands.append(command)

    def _commit_cost(self, cost: _PendingCost, *, has_bounds: bool) -> None:
        # Null bounds cost no points. The first drawing marks each active
        # ancestor exactly once, matching the final analytic bounds pass.
        self._point_count += cost.points
        self._style_count += cost.styles
        self._utf16_count += cost.utf16
        if has_bounds:
            self._document_has_bounds = True
            for index in range(len(self._bound_groups)):
                self._bound_groups[index] = True

    def _check_identity(self, source: dto.SourceLink | None) -> None:
        """Identity accounting only; Altium has no identity budget."""
        del source

    def _peek_occurrence(self) -> str:
        if not self._groups:
            if self._identity_count:
                raise SchPaintRenderError("render", "producer_multiple_roots")
            return "group:0"
        occurrence = f"{self._groups[-1]}.{self._child_counts[-1]}"
        return occurrence

    def _check_open(self) -> None:
        if self._sealed:
            raise SchPaintRenderError("render", "producer_sealed")

    def _check_append(self) -> None:
        self._check_open()

    def _check_draw(self) -> None:
        self._check_append()
        if not self._groups:
            raise SchPaintRenderError("render", "producer_missing_group")


def _artwork_extensions(kind: EditorArtworkKind | None) -> dict[str, object]:
    if kind is None:
        return {}
    if kind not in ("sheet_watermark", "device_sheet_symbol_icon"):
        raise SchPaintRenderError("render", "producer_invalid_artwork_kind")
    return {EDITOR_ARTWORK_EXTENSION: kind}


def _metadata_utf16(value: object) -> int:
    try:
        return _value_utf16_units(value)
    except UnicodeEncodeError as error:
        raise SchPaintValidationError(
            "validation", "invariant", detail="lone surrogate in producer metadata"
        ) from error


def _check_point(point: _Point) -> None:
    if not all(isfinite(value) for value in point):
        raise SchPaintValidationError(
            "validation", "invariant", detail="nonfinite point"
        )


def _check_rect(rect: _Rect, *, nondegenerate: bool) -> None:
    left, bottom, right, top = rect
    ordered = (
        (left < right and bottom < top)
        if nondegenerate
        else (left <= right and bottom <= top)
    )
    if not ordered or not all(isfinite(value) for value in rect):
        raise SchPaintValidationError(
            "validation", "invariant", detail="rectangle ordering is invalid"
        )


def _check_image_geometry(
    destination: _Rect,
    crop: _Rect,
    opacity: float,
    resource: dto.Resource,
) -> None:
    _check_rect(destination, nondegenerate=True)
    _check_rect(crop, nondegenerate=True)
    if crop[0] < 0.0 or crop[1] < 0.0:
        raise SchPaintValidationError(
            "validation", "invariant", detail="pixel rectangle must not be negative"
        )
    if crop[2] > resource.width_px or crop[3] > resource.height_px:
        raise SchPaintValidationError(
            "validation", "invariant", detail="image crop exceeds its resource"
        )
    if not 0.0 <= opacity <= 1.0:
        raise SchPaintValidationError(
            "validation", "invariant", detail="opacity must be in [0, 1]"
        )


def _check_prepared_raster(resource: PreparedRaster) -> None:
    if not (0 < resource.width_px <= 16_384 and 0 < resource.height_px <= 16_384):
        raise SchPaintValidationError(
            "validation", "invariant", detail="invalid prepared image dimensions"
        )
    if resource.decoded_rgba_bytes != resource.width_px * resource.height_px * 4:
        raise SchPaintValidationError(
            "validation", "invariant", detail="prepared image decoded size mismatch"
        )
    _check_resource_id(resource.resource_id)


def _check_resource_id(resource_id: str) -> None:
    if (
        len(resource_id) != _RESOURCE_ID_WIDTH
        or re.fullmatch(r"sha256:[0-9a-f]{64}", resource_id) is None
    ):
        raise SchPaintValidationError(
            "validation", "invariant", detail="invalid prepared image identity"
        )


def _check_text_style(font: dto.Font, brush: dto.Brush) -> None:
    _check_nonpattern_brush(brush)
    try:
        _validate_font(font, "/font")
        _validate_brush(brush, "/brush")
    except SchematicContractError as error:
        raise translate_contract_error(error) from error


def _check_nonpattern_brush(brush: dto.Brush) -> None:
    if isinstance(brush, dto.PatternBrush):
        raise SchPaintRenderError("render", "producer_pattern_resources_unavailable")


def _check_border_style(paint: dto.StrokePaint) -> None:
    try:
        _validate_stroke(paint.stroke, "/stroke")
    except SchematicContractError as error:
        raise translate_contract_error(error) from error


def _check_draw_skeleton(command: _DrawMetadata) -> None:
    if _has_skeleton_geometry(command):
        raise SchPaintRenderError("render", "producer_expanded_cost_skeleton")
    if isinstance(
        command, (dto.DrawEllipse, dto.DrawPolygons, dto.DrawRoundedRectangle)
    ):
        if not isinstance(command.paint, dto.StrokePaint):
            _check_nonpattern_brush(command.paint.brush)


def _has_skeleton_geometry(command: _DrawMetadata) -> bool:
    if isinstance(command, dto.DrawLines):
        return bool(command.points_mil)
    if isinstance(command, (dto.DrawArc, dto.DrawEllipse)):
        return bool(command.center_mil)
    if isinstance(command, dto.DrawPolygons):
        return bool(command.figures_mil)
    return bool(command.rect_mil)


def _own_image_packet(
    commands: tuple[dto.DrawImage | dto.DrawRoundedRectangle, ...],
    destination: _Rect,
    crop: _Rect,
    border: tuple[_Rect, dto.StrokePaint] | None,
) -> tuple[dto.Command, ...]:
    owned: list[dto.Command] = []
    for command in commands:
        detached = deepcopy(command)
        if isinstance(detached, dto.DrawImage):
            owned.append(
                msgspec.structs.replace(
                    detached, destination_mil=list(destination), source_pixel=list(crop)
                )
            )
        elif border is not None:
            owned.append(msgspec.structs.replace(detached, rect_mil=list(border[0])))
    return tuple(owned)


def _own_clipped_text(
    commands: tuple[dto.Command, ...],
    rect: _Rect,
    anchor: _Point,
) -> tuple[dto.Command, ...]:
    owned: list[dto.Command] = []
    for command in commands:
        detached = deepcopy(command)
        if isinstance(detached, dto.PushClip):
            detached = msgspec.structs.replace(detached, rect_mil=list(rect))
        elif isinstance(detached, dto.DrawText):
            detached = msgspec.structs.replace(detached, anchor_mil=list(anchor))
        owned.append(detached)
    return tuple(owned)


def _document_header(
    source_kind: dto.SourceKind,
    viewport_mil: tuple[float, float, float, float] | None,
    *,
    profile: dto.PaintProfile = "onscreen",
) -> dto.SchPaintDocumentA0:
    return dto.SchPaintDocumentA0(
        schema="urn:altium-monkey:schema:sch-paint-ir:a0",
        source_kind=source_kind,
        profile=profile,
        realization="canonical_storage_snapshot",
        coordinate_space=dto.CoordinateSpace(
            unit="mil",
            x_axis="right",
            y_axis="up",
            origin="altium_source",
            rectangle_order="left_bottom_right_top",
            pixel_rectangle_order="left_top_right_bottom",
            affine_convention="row_vector_3x2",
            angle_unit="degree",
            positive_rotation="counterclockwise",
        ),
        viewport_mil=None if viewport_mil is None else list(viewport_mil),
        geometry_bounds_mil=None,
        commands=[],
        resources=[],
        extensions={},
    )


def _copy_draw_metadata(
    command: dto.Command, active_source: dto.SourceLink | None, eligible: bool
) -> dto.Command:
    # The active source was detached at begin and is request-owned. Reuse only
    # that proven node; fonts, paints and caller-owned style containers still copy.
    if (
        eligible
        and active_source is not None
        and getattr(command, "source", None) is active_source
    ):
        return deepcopy(command, {id(active_source): active_source})
    return deepcopy(command)


def _owned_numbers(values: Iterable[float], eligible: bool) -> tuple[list[float], bool]:
    if not eligible or type(values) is not tuple:
        return list(values), False
    owned: list[float] = []
    for value in values:
        owned.append(value)
        eligible = eligible and (type(value) is int or type(value) is float)
    return owned, eligible


def _owned_points(
    values: Iterable[tuple[float, float]], eligible: bool
) -> tuple[list[list[float]], bool]:
    owned: list[list[float]] = []
    eligible = eligible and type(values) is tuple
    for point in values:
        numbers, native = _owned_numbers(point, eligible)
        owned.append(numbers)
        eligible = native
    return owned, eligible


def _own_image_packet_proven(
    commands: tuple[dto.DrawImage | dto.DrawRoundedRectangle, ...],
    destination: _Rect,
    crop: _Rect,
    border: tuple[_Rect, dto.StrokePaint] | None,
    eligible: bool,
) -> tuple[tuple[dto.Command, ...], bool]:
    if not eligible:
        return _own_image_packet(commands, destination, crop, border), False
    owned: list[dto.Command] = []
    for command in commands:
        detached = deepcopy(command)
        if isinstance(detached, dto.DrawImage):
            dest, eligible = _owned_numbers(destination, eligible)
            pixels, eligible = _owned_numbers(crop, eligible)
            owned.append(
                msgspec.structs.replace(
                    detached, destination_mil=dest, source_pixel=pixels
                )
            )
        elif border is not None:
            rect, eligible = _owned_numbers(border[0], eligible)
            owned.append(msgspec.structs.replace(detached, rect_mil=rect))
    return tuple(owned), eligible


def _own_clipped_text_proven(
    commands: tuple[dto.Command, ...],
    rect: _Rect,
    anchor: _Point,
    eligible: bool,
) -> tuple[tuple[dto.Command, ...], bool]:
    if not eligible:
        return _own_clipped_text(commands, rect, anchor), False
    owned: list[dto.Command] = []
    for command in commands:
        detached = deepcopy(command)
        if isinstance(detached, dto.PushClip):
            numbers, eligible = _owned_numbers(rect, eligible)
            detached = msgspec.structs.replace(detached, rect_mil=numbers)
        elif isinstance(detached, dto.DrawText):
            numbers, eligible = _owned_numbers(anchor, eligible)
            detached = msgspec.structs.replace(detached, anchor_mil=numbers)
        owned.append(detached)
    return tuple(owned), eligible


type _NativeFields = tuple[tuple[str, MemberDescriptorType], ...]

_COPY_PROTOCOL_NAMES = (
    "__deepcopy__",
    "__reduce__",
    "__reduce_ex__",
    "__getattribute__",
    "__getattr__",
    "__getstate__",
    "__setstate__",
    "__post_init__",
    "__new__",
    "__init__",
)
_COPY_FUNCTION_NAMES = (
    "deepcopy",
    "_deepcopy_list",
    "_deepcopy_dict",
    "_deepcopy_tuple",
    "_reconstruct",
    "_keep_alive",
)
_COPY_ATOMS = (str, int, float, bool, bytes, type(None))
_NATIVE_CHILD_FIELDS = frozenset(
    ("source", "locator", "font", "brush", "stroke", "paint")
)
_NATIVE_LIST_FIELDS = frozenset(
    (
        "dash_values",
        "start_mil",
        "end_mil",
        "points_mil",
        "figures_mil",
        "rect_mil",
        "center_mil",
        "anchor_mil",
        "destination_mil",
        "source_pixel",
    )
)


def _function_witness(value: object) -> tuple[object, ...]:
    if type(value) is not FunctionType:
        return (value,)
    function = cast(FunctionType, value)
    defaults = function.__defaults__ or ()
    keywords = function.__kwdefaults__ or {}
    return (
        function,
        function.__code__,
        function.__defaults__,
        function.__kwdefaults__,
        function.__globals__,
        *defaults,
        keywords.get("deepcopy"),
    )


def _copy_witnesses(*, complete: bool = True) -> tuple[object, ...]:
    namespace: Mapping[str, object] = vars(copy)
    dispatch = namespace.get("_deepcopy_dispatch")
    reducers = namespace.get("dispatch_table")
    atoms = namespace.get("_atomic_types")
    if not _copy_containers_native(dispatch, reducers, atoms):
        return ()
    handlers = cast(dict[type[object], object], dispatch)
    atomic = cast(set[type[object]], atoms)
    if (
        not _copy_atomic_types_native(atomic, complete=complete)
        or namespace.get("deepcopy") is not deepcopy
        or not _standard_copy_dispatch(namespace, handlers, complete=complete)
        or not all(
            _copy_function_native(namespace.get(name), name)
            for name in _COPY_FUNCTION_NAMES
        )
    ):
        return ()
    values: list[object] = [
        deepcopy,
        dispatch,
        reducers,
        atoms,
        *_base_protocol_witnesses(),
    ]
    for name in _COPY_FUNCTION_NAMES:
        values.extend(_function_witness(namespace.get(name)))
    classes = tuple(_NATIVE_FIELDS) if complete else ()
    for cls in (list, dict, tuple, *_COPY_ATOMS, *classes):
        values.append(handlers.get(cls))
        values.append(copyreg.dispatch_table.get(cls))
    return tuple(values)


def _copy_containers_native(dispatch: object, reducers: object, atoms: object) -> bool:
    return (
        type(dispatch) is dict
        and type(reducers) is dict
        and type(atoms) is set
        and reducers is copyreg.dispatch_table
    )


def _copy_atomic_types_native(atoms: set[type[object]], *, complete: bool) -> bool:
    classes = tuple(_NATIVE_FIELDS) if complete else ()
    return all(atom in atoms for atom in _COPY_ATOMS) and not any(
        cls in atoms for cls in (list, dict, tuple, *classes)
    )


def _copy_function_native(value: object, name: str) -> bool:
    if type(value) is not FunctionType:
        return False
    function = cast(FunctionType, value)
    return (
        function.__globals__ is vars(copy)
        and function.__module__ == copy.__name__
        and function.__code__.co_name == name
        and function.__code__.co_filename == copy.__file__
        and (function.__kwdefaults__ is None or type(function.__kwdefaults__) is dict)
    )


def _standard_copy_dispatch(
    namespace: Mapping[str, object],
    handlers: dict[type[object], object],
    *,
    complete: bool,
) -> bool:
    for cls, name in (
        (list, "_deepcopy_list"),
        (dict, "_deepcopy_dict"),
        (tuple, "_deepcopy_tuple"),
    ):
        function = namespace.get(name)
        if type(function) is not FunctionType or handlers.get(cls) is not function:
            return False
        defaults = cast(FunctionType, function).__defaults__
        if defaults is None or len(defaults) != 1 or defaults[0] is not deepcopy:
            return False
    classes = tuple(_NATIVE_FIELDS) if complete else ()
    return all(
        handlers.get(cls) is None and copyreg.dispatch_table.get(cls) is None
        for cls in (*_COPY_ATOMS, *classes)
    )


def _same_witnesses(left: tuple[object, ...] | None, right: tuple[object, ...]) -> bool:
    return (
        bool(left)
        and len(left) == len(right)
        and all(
            actual is expected for actual, expected in zip(left, right, strict=True)
        )
    )


def _native_copy_fields(cls: type[msgspec.Struct]) -> _NativeFields | None:
    if type(cls) is not type(msgspec.Struct):
        return None
    namespace = cast(Mapping[str, object], type.__getattribute__(cls, "__dict__"))
    if any(name in namespace for name in _COPY_PROTOCOL_NAMES):
        return None
    if type.__getattribute__(cls, "__bases__") != (msgspec.Struct,):
        return None
    meta = type(cls)
    descriptor = type.__getattribute__(meta, "__dict__").get("__struct_fields__")
    if not _native_member(descriptor, meta, "__struct_fields__"):
        return None
    names: object = cast(MemberDescriptorType, descriptor).__get__(cls, meta)
    if type(names) is not tuple:
        return None
    fields: list[tuple[str, MemberDescriptorType]] = []
    for name in cast(tuple[object, ...], names):
        if type(name) is not str:
            return None
        key = cast(str, name)
        descriptor = namespace.get(key)
        if not _native_member(descriptor, cls, key):
            return None
        fields.append((key, cast(MemberDescriptorType, descriptor)))
    return tuple(fields)


def _native_member(value: object, cls: type[object], name: str) -> bool:
    return (
        type(value) is MemberDescriptorType
        and value.__objclass__ is cls
        and value.__name__ == name
    )


def _native_field_table() -> dict[type[msgspec.Struct], _NativeFields]:
    fields: dict[type[msgspec.Struct], _NativeFields] = {}
    for value in vars(_dto_models).values():
        if type(value) is not type(msgspec.Struct):
            continue
        cls = cast(type[msgspec.Struct], value)
        if type.__getattribute__(cls, "__module__") != _dto_models.__name__:
            continue
        checked = _native_copy_fields(cls)
        if checked is not None:
            fields[cls] = checked
    return fields


def _base_protocol_witnesses() -> tuple[object, ...]:
    values: list[object] = []
    for cls in (msgspec.Struct, type(msgspec.Struct), object, type):
        namespace = cast(Mapping[str, object], type.__getattribute__(cls, "__dict__"))
        values.extend(
            namespace.get(name)
            for name in (
                *_COPY_PROTOCOL_NAMES,
                "__struct_fields__",
                "__struct_config__",
            )
        )
    return tuple(values)


def _native_fields_current() -> bool:
    current = _base_protocol_witnesses()
    if not _same_witnesses(_STANDARD_BASE_PROTOCOLS, current) or not all(
        _native_protocol(value) for value in current
    ):
        return False
    return all(
        _native_class_current(cls, fields) for cls, fields in _NATIVE_FIELDS.items()
    )


def _native_protocol(value: object) -> bool:
    if value is None:
        return True
    native_types = (
        MemberDescriptorType,
        MethodDescriptorType,
        WrapperDescriptorType,
        GetSetDescriptorType,
        BuiltinFunctionType,
    )
    if not any(type(value) is cls for cls in native_types):
        return False
    owner = getattr(value, "__objclass__", getattr(value, "__self__", None))
    return any(
        owner is cls for cls in (msgspec.Struct, type(msgspec.Struct), object, type)
    )


def _native_class_current(cls: type[msgspec.Struct], fields: _NativeFields) -> bool:
    namespace = cast(Mapping[str, object], type.__getattribute__(cls, "__dict__"))
    bases = cast(tuple[type[object], ...], type.__getattribute__(cls, "__bases__"))
    return (
        len(bases) == 1
        and bases[0] is msgspec.Struct
        and not any(name in namespace for name in _COPY_PROTOCOL_NAMES)
        and all(namespace.get(name) is descriptor for name, descriptor in fields)
    )


def _native_metadata(value: object, active_source: dto.SourceLink | None) -> bool:
    cls = type(value)
    if type(cls) is not type(msgspec.Struct):
        return False
    struct_type = cast(type[msgspec.Struct], cls)
    fields = _NATIVE_FIELDS.get(struct_type)
    if fields is None or not _native_copy_protocol_current(struct_type):
        return False
    return all(
        _native_field(name, descriptor.__get__(value, cls), active_source)
        for name, descriptor in fields
    )


def _native_copy_protocol_current(cls: type[msgspec.Struct]) -> bool:
    namespace = cast(Mapping[str, object], type.__getattribute__(cls, "__dict__"))
    bases = cast(tuple[type[object], ...], type.__getattribute__(cls, "__bases__"))
    dispatch = cast(dict[type[object], object], vars(copy)["_deepcopy_dispatch"])
    atoms = cast(set[type[object]], vars(copy)["_atomic_types"])
    return (
        len(bases) == 1
        and bases[0] is msgspec.Struct
        and not any(name in namespace for name in _COPY_PROTOCOL_NAMES)
        and dispatch.get(cls) is None
        and copyreg.dispatch_table.get(cls) is None
        and cls not in atoms
    )


def _native_source_protocol_current(source: dto.SourceLink) -> bool:
    if _NATIVE_SOURCE_LOCATOR is None or not _native_copy_protocol_current(
        dto.SourceLink
    ):
        return False
    locator = _NATIVE_SOURCE_LOCATOR.__get__(source, dto.SourceLink)
    return _native_copy_protocol_current(cast(type[msgspec.Struct], type(locator)))


def _native_field(
    name: str, value: object, active_source: dto.SourceLink | None
) -> bool:
    if name == "extensions":
        return type(value) is dict and not value
    if any(type(value) is atom for atom in _COPY_ATOMS):
        return True
    if name == "source" and active_source is not None and value is active_source:
        return _native_source_protocol_current(active_source)
    if name in _NATIVE_CHILD_FIELDS:
        return _native_child(name, value, active_source)
    if name in _NATIVE_LIST_FIELDS:
        return _native_numeric_list(value)
    return False


def _native_child(
    name: str, value: object, active_source: dto.SourceLink | None
) -> bool:
    # Only schema-defined fixed-depth metadata edges are admitted. Arbitrary
    # extension graphs and opaque copy protocols remain on generic finish.
    return any(
        type(value) is cls for cls in _NATIVE_CHILD_TYPES[name]
    ) and _native_metadata(value, active_source)


def _native_numeric_list(value: object) -> bool:
    if type(value) is not list:
        return False
    numbers = cast(list[object], value)
    if len(numbers) not in (0, 2, 4):
        return False
    return all(type(number) is int or type(number) is float for number in numbers)


# Normal module loading binds the supported standard-library/native protocols;
# changed handlers, reducers, descriptors or opaque metadata decline consumption.
# This is a bounded ownership witness, not an adversarial import attestation.
_NATIVE_CHILD_TYPES: Mapping[str, tuple[type[object], ...]] = {
    "source": (dto.SourceLink,),
    "locator": (
        dto.PersistedUidLocator,
        dto.SourceOrdinalLocator,
        dto.TemplateOrdinalLocator,
        dto.SyntheticLocator,
        dto.PlacementLocator,
        dto.ExtractionLocator,
    ),
    "font": (dto.Font,),
    "brush": (dto.SolidBrush, dto.LinearGradientBrush),
    "stroke": (dto.Stroke,),
    "paint": (dto.FillPaint, dto.StrokePaint, dto.PolygonFillPaint),
}
_NATIVE_FIELDS = _native_field_table()
_NATIVE_SOURCE_LOCATOR = next(
    (
        descriptor
        for name, descriptor in _NATIVE_FIELDS.get(dto.SourceLink, ())
        if name == "locator"
    ),
    None,
)
_STANDARD_BASE_PROTOCOLS = _base_protocol_witnesses()
_STANDARD_COPY_WITNESSES = _copy_witnesses()
_CORE_COPY_WITNESSES = _copy_witnesses(complete=False)
