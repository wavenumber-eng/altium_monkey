"""Direct custom power text and definition-owned line/polygon occurrences."""

from __future__ import annotations

from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING, overload

from altium_monkey._altium_record_sch__harness_layout import (
    _abs_safe_i32,
    _float_to_i32,
)
from altium_monkey._sch_managed_numeric import (
    managed_internal_coord,
    split_coord_toward_zero,
    unchecked_i32,
)
from altium_monkey.altium_record_sch__cross_sheet_connector import (
    AltiumSchCrossSheetConnector,
)
from altium_monkey.altium_record_sch__line import AltiumSchLine
from altium_monkey.altium_record_sch__object_definition import AltiumSchObjectDefinition
from altium_monkey.altium_record_sch__polygon import AltiumSchPolygon
from altium_monkey.altium_record_sch__polyline import _managed_div
from altium_monkey.altium_record_sch__power_port import AltiumSchPowerPort
from altium_monkey.altium_record_types import CoordPoint
from altium_monkey.altium_text_semantics import altium_name_key

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_label import _quarter_turn
from ._producer_line_native import emit_line
from ._producer_nettext import NetTextPainter, _clean_output
from ._producer_polygon_native import (
    _canonical_count,
    _pen,
    _polygon_packet,
    emit_polygon,
)
from ._producer_powerport import NativePoint, powerport_hotspot_points
from ._producer_shape_native import _NATIVE_WIDTH, _stroke

if TYPE_CHECKING:
    from altium_monkey.altium_schdoc import AltiumSchDoc

type CustomGraphic = AltiumSchLine | AltiumSchPolygon
type NativeBounds = tuple[int, int, int, int]

_EMPTY_BOUNDS: NativeBounds = (2**31 - 1, 2**31 - 1, -(2**31 - 1), -(2**31 - 1))


@dataclass(frozen=True, slots=True)
class CustomPowerChild:
    """Actual definition source and request-qualified visibility/palette/link."""

    source: CustomGraphic
    visible: bool
    color: int
    area_color: int
    source_link: dto.SourceLink | None


@dataclass(frozen=True, slots=True)
class CustomPowerFacts:
    """Explicit copy, font, palette and real pin facts for one power source."""

    definition: AltiumSchObjectDefinition
    children: tuple[CustomPowerChild, ...]
    bounds_font_id: int
    draw_font_id: int
    text_color: int
    contact_origin: NativePoint


@dataclass(frozen=True, slots=True)
class PreparedCustomPowerport:
    """Borrow source facts; retain no copied vertex arrays between phases."""

    source: AltiumSchPowerPort
    facts: CustomPowerFacts
    origin: NativePoint
    text_anchor: NativePoint | None


def prepare_custom_powerport(
    builder: SceneBuilder,
    document: AltiumSchDoc,
    source: AltiumSchPowerPort,
    text: NetTextPainter,
    *,
    facts: CustomPowerFacts,
) -> PreparedCustomPowerport:
    """Prepare under the actual owner group, before its editor suffix."""
    origin = powerport_hotspot_points(source)[0]
    _check_facts(document, source, facts, origin)
    if not source.show_net_name:
        return PreparedCustomPowerport(source, facts, origin, None)
    display = source._get_display_string()
    builder.check_text_input(display)
    clean = _clean_output(builder, display)
    text.labels.check_output(builder, clean, facts.draw_font_id, facts.text_color)
    # BrVisibleChildrenNoParameter is idFiltered, not a general first-level
    # bounds rule. This provider admits only its flat line/polygon family.
    width = _children_width(facts.children, origin, int(source.orientation))
    size = text.labels.measure(display, facts.bounds_font_id)
    dimensions = (
        _float_to_i32(size[0], rounded=True),
        _float_to_i32(size[1], rounded=True),
    )
    bounds = _text_bounds(origin, width, dimensions, int(source.orientation))
    return PreparedCustomPowerport(source, facts, origin, (bounds[0], bounds[3]))


def emit_custom_powerport_body(
    builder: SceneBuilder, prepared: PreparedCustomPowerport, text: NetTextPainter
) -> None:
    """Draw only the owner's name; the caller supplies its full editor suffix."""
    if prepared.text_anchor is not None:
        text.draw(
            builder,
            prepared.source._get_display_string(),
            prepared.facts.draw_font_id,
            prepared.text_anchor,
            prepared.facts.text_color,
        )


def custom_powerport_hotspot_points(
    prepared: PreparedCustomPowerport,
) -> tuple[NativePoint, ...]:
    """Decorative children add no hotspot before the power's self-point."""
    return (prepared.origin,)


def emit_custom_powerport_children(
    builder: SceneBuilder, prepared: PreparedCustomPowerport
) -> None:
    """Paint definition order after the owner body and complete editor suffix."""
    for child in prepared.facts.children:
        if not child.visible:
            continue
        builder.begin("source", child.source_link)
        _emit_child(builder, child, prepared.origin, int(prepared.source.orientation))
        builder.end()


def _check_facts(
    document: AltiumSchDoc,
    source: AltiumSchPowerPort,
    facts: CustomPowerFacts,
    origin: NativePoint,
) -> None:
    if (
        type(source) not in (AltiumSchPowerPort, AltiumSchCrossSheetConnector)
        or not source.object_definition_id
        or (
            source.is_cross_sheet_connector
            and type(source) is not AltiumSchCrossSheetConnector
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_custom_powerport")
    if facts.contact_origin != origin:
        raise SchPaintRenderError("render", "unbound_direct_custom_powerport_contact")
    _check_fonts(source, facts)
    index = _definition_index(document, source, facts.definition)
    _check_definition_children(document, facts, index)


def _definition_index(
    document: AltiumSchDoc,
    source: AltiumSchPowerPort,
    definition: AltiumSchObjectDefinition,
) -> int:
    key = altium_name_key(source.object_definition_id)
    for index, candidate in enumerate(document._object_definition_objects):
        if (
            isinstance(candidate, AltiumSchObjectDefinition)
            and altium_name_key(candidate.definition_id) == key
        ):
            if candidate is not definition:
                break
            return index
    raise SchPaintRenderError("render", "unbound_direct_custom_power_definition")


def _check_definition_children(
    document: AltiumSchDoc, facts: CustomPowerFacts, definition_index: int
) -> None:
    position = 0
    for candidate in document._object_definition_objects:
        parent = document._normalized_owner_refs.get(id(candidate))
        if parent != ("ObjectDefinitions", definition_index):
            continue
        if type(candidate) not in (AltiumSchLine, AltiumSchPolygon):
            raise SchPaintRenderError("render", "unsupported_direct_custom_power_child")
        if (
            position >= len(facts.children)
            or facts.children[position].source is not candidate
        ):
            raise SchPaintRenderError(
                "render", "unbound_direct_custom_power_definition"
            )
        position += 1
    if position != len(facts.children):
        raise SchPaintRenderError("render", "unbound_direct_custom_power_definition")


def _check_fonts(source: AltiumSchPowerPort, facts: CustomPowerFacts) -> None:
    if facts.bounds_font_id <= 0 or facts.draw_font_id <= 0:
        raise SchPaintRenderError("render", "unbound_direct_custom_powerport_font")
    if source.font_id and (
        facts.bounds_font_id != source.font_id or facts.draw_font_id != source.font_id
    ):
        raise SchPaintRenderError("render", "unbound_direct_custom_powerport_font")


def _children_width(
    children: tuple[CustomPowerChild, ...], origin: NativePoint, turn: int
) -> int:
    union = _EMPTY_BOUNDS
    for child in children:
        if child.visible:
            bounds = _child_bounds(child.source, origin, turn)
            if bounds is not None and bounds != _EMPTY_BOUNDS:
                union = _enclose(bounds, union)
    # RelevantObjects includes the owner with HasOwnBoundingRectangle false;
    # Altium's bounding rectangle falls back to its location +/-500000.
    return (
        1_000_000
        if union == _EMPTY_BOUNDS
        else _abs_safe_i32(unchecked_i32(union[0] - union[2]))
    )


def _child_bounds(
    source: CustomGraphic, origin: NativePoint, turn: int
) -> NativeBounds | None:
    points = _source_points(source)
    if not points:
        return None
    if isinstance(source, AltiumSchLine):
        x, y = _world(points[0], origin, turn)
        left = right = x
        bottom = top = y
        start = 1
    else:
        left, bottom, right, top = _EMPTY_BOUNDS
        start = 0
    # This is an input-proportional scalar bounds scan, not an expanded array.
    for index in range(start, len(points)):
        x, y = _world(points[index], origin, turn)
        left, right = min(left, x), max(right, x)
        bottom, top = min(bottom, y), max(top, y)
    inflation = (
        _NATIVE_WIDTH[int(source.line_width)]
        if isinstance(source, AltiumSchLine) or len(points) > 1
        else 0
    )
    return (
        unchecked_i32(left - inflation),
        unchecked_i32(bottom - inflation),
        unchecked_i32(right + inflation),
        unchecked_i32(top + inflation),
    )


def _enclose(first: NativeBounds, second: NativeBounds) -> NativeBounds:
    if first == second:
        return second
    left, bottom, right, top = first
    left, right = min(left, right), max(left, right)
    bottom, top = min(bottom, top), max(bottom, top)
    return (
        min(left, second[0]),
        min(bottom, second[1]),
        max(right, second[2]),
        max(top, second[3]),
    )


def _source_points(source: CustomGraphic) -> Sequence[CoordPoint]:
    if isinstance(source, AltiumSchLine):
        return (source.location, source.corner)
    return source.vertices


def _text_bounds(
    origin: NativePoint, child_width: int, dimensions: NativePoint, turn: int
) -> NativeBounds:
    x, y = origin
    width, height = dimensions
    half_width, half_height = _managed_div(width, 2), _managed_div(height, 2)
    if turn == 0:
        left = unchecked_i32(x + child_width + 200_000)
        return (
            left,
            unchecked_i32(y - half_height),
            unchecked_i32(left + width + 200_000),
            unchecked_i32(y + half_height),
        )
    if turn == 1:
        return (
            unchecked_i32(x - half_width),
            unchecked_i32(y + child_width),
            unchecked_i32(x + half_width),
            unchecked_i32(y + child_width + height),
        )
    if turn == 2:
        right = unchecked_i32(x - child_width - 200_000)
        return (
            unchecked_i32(right - width - 200_000),
            unchecked_i32(y - half_height),
            right,
            unchecked_i32(y + half_height),
        )
    if turn == 3:
        top = unchecked_i32(y - child_width)
        return (
            unchecked_i32(x - half_width),
            unchecked_i32(top - height),
            unchecked_i32(x + half_width),
            top,
        )
    raise SchPaintRenderError("render", "unsupported_direct_custom_power_orientation")


def _world(point: CoordPoint, origin: NativePoint, turn: int) -> NativePoint:
    local = (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )
    x, y = _quarter_turn(local, turn)
    return (
        unchecked_i32(origin[0] + unchecked_i32(x)),
        unchecked_i32(origin[1] + unchecked_i32(y)),
    )


def _coord(point: NativePoint) -> CoordPoint:
    x, x_frac = split_coord_toward_zero(point[0])
    y, y_frac = split_coord_toward_zero(point[1])
    return CoordPoint(x, y, x_frac, y_frac)


@dataclass(frozen=True, slots=True)
class _CopiedVertices(Sequence[CoordPoint]):
    source: Sequence[CoordPoint]
    origin: NativePoint
    turn: int
    indices: range

    def __len__(self) -> int:
        return len(self.indices)

    @overload
    def __getitem__(self, index: int) -> CoordPoint: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[CoordPoint]: ...

    def __getitem__(self, index: int | slice) -> CoordPoint | Sequence[CoordPoint]:
        if isinstance(index, slice):
            return _CopiedVertices(
                self.source, self.origin, self.turn, self.indices[index]
            )
        return _coord(_world(self.source[self.indices[index]], self.origin, self.turn))


def _emit_child(
    builder: SceneBuilder, child: CustomPowerChild, origin: NativePoint, turn: int
) -> None:
    # This projection supplies native emitter operands only. It is never a
    # parsed source, serialization target, or copied-runtime identity claim.
    graphic = copy(child.source)
    graphic.unique_id = None
    graphic.color = child.color
    graphic.area_color = child.area_color
    if isinstance(graphic, AltiumSchLine):
        _emit_line_copy(builder, graphic, origin, turn)
    else:
        _emit_polygon_copy(builder, graphic, origin, turn)


def _emit_line_copy(
    builder: SceneBuilder, graphic: AltiumSchLine, origin: NativePoint, turn: int
) -> None:
    pen = _stroke(
        graphic.line_width, int(graphic.color or 0), graphic.line_style, "round"
    )
    builder.check_draw_packet(
        (dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),),
        point_count=2,
        has_bounds=True,
    )
    graphic.location = _coord(_world(graphic.location, origin, turn))
    graphic.corner = _coord(_world(graphic.corner, origin, turn))
    emit_line(builder, graphic)


def _emit_polygon_copy(
    builder: SceneBuilder, graphic: AltiumSchPolygon, origin: NativePoint, turn: int
) -> None:
    if len(graphic.vertices) < 2:
        return
    vertices = _CopiedVertices(
        graphic.vertices, origin, turn, range(len(graphic.vertices))
    )
    if len(vertices) == 2:
        count = 2
        builder.check_draw_packet(
            (
                dto.DrawLines(
                    points_mil=[], stroke=_pen(graphic), source=None, extensions={}
                ),
            ),
            point_count=2,
            has_bounds=True,
        )
    else:
        packet = _polygon_packet(graphic)
        builder.check_draw_packet(packet, point_count=3 * len(packet), has_bounds=True)
        count = _canonical_count(vertices)
        builder.check_draw_packet(
            packet, point_count=count * len(packet), has_bounds=True
        )
    # Preserve at most one authored closure operand for the existing emitter.
    # Degenerate figures remove only one terminal repeat, so applying the
    # emitter to an already shortened prefix need not be idempotent. No raw
    # variable tail is materialized; this temporary input is bounded by the
    # admitted emitted cardinality plus one nonretained closure operand.
    copy_count = min(count + 1, len(vertices))
    graphic.vertices = [vertices[index] for index in range(copy_count)]
    emit_polygon(builder, graphic)
