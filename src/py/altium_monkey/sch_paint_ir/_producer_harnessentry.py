"""Native harness entry locations, bullet points and marked text."""

from __future__ import annotations

from dataclasses import dataclass

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_netlist_single_sheet import _parse_bus_range
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__harness_entry import AltiumSchHarnessEntry
from altium_monkey.altium_record_sch__harness_type import AltiumSchHarnessType
from altium_monkey.altium_sch_record_helpers import (
    _coord_scalar_with_basic_entry_distance_to_native_parts,
    _effective_basic_entry_distance_frac1,
)

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_connections import NativePoint, native_point
from ._producer_label import LabelPainter
from ._producer_nettext import Alignment, NetTextPainter, _clean_output
from ._producer_pin import compilation_masked_color as _masked_blend, solid_brush
from ._producer_shape_native import _realize
from ._producer_sheetentry import _entry_font_id
from ._producer_sheetsymbol import emit_sheet_field
from ._producer_wires import native_stroke


@dataclass(frozen=True, slots=True)
class HarnessFrame:
    """Actual owner facts after the native V5 primary-position update."""

    source: AltiumSchHarnessConnector
    location: NativePoint
    width: int
    height: int
    primary: int
    radius: int
    side: int
    master: NativePoint


def harness_frame(source: AltiumSchHarnessConnector) -> HarnessFrame:
    width = managed_internal_coord(source.xsize, source.xsize_frac)
    height = managed_internal_coord(source.ysize, source.ysize_frac)
    side = int(source.side)
    if side not in (0, 1, 2, 3):
        raise SchPaintRenderError("render", "unsupported_direct_harness_side")
    dimension = width if side in (2, 3) else height
    stored = managed_internal_coord(
        source.primary_connection_position, source.primary_connection_position_frac
    )
    primary = max(200_000, min(stored, unchecked_i32(dimension - 200_000)))
    space = min(primary, unchecked_i32(dimension - primary))
    radius = (
        1_000_000
        if space >= 2_000_000
        else (space // 2 if space > 200_000 else 100_000)
    )
    x, y = native_point(source.location)
    masters = (
        (x, unchecked_i32(y - primary)),
        (unchecked_i32(x + width), unchecked_i32(y - primary)),
        (unchecked_i32(x + primary), y),
        (unchecked_i32(x + primary), unchecked_i32(y - height)),
    )
    return HarnessFrame(
        source, (x, y), width, height, primary, radius, side, masters[side]
    )


def harness_entry_point(
    source: AltiumSchHarnessEntry,
    owner: AltiumSchHarnessConnector,
    admission: _SourceAdmission,
) -> NativePoint:
    if admission.parent(source) is not owner:
        raise SchPaintRenderError("render", "unsupported_direct_harness_entry_owner")
    frame = harness_frame(owner)
    side = frame.side ^ 1
    fraction = _effective_basic_entry_distance_frac1(source)
    x, y = frame.location
    coordinate = owner.location.y if side < 2 else owner.location.x
    native_fraction = owner.location.y_frac if side < 2 else owner.location.x_frac
    shifted = _coord_scalar_with_basic_entry_distance_to_native_parts(
        coordinate,
        native_fraction,
        source.distance_from_top,
        fraction,
        direction=-1 if side < 2 else 1,
    )
    distance = managed_internal_coord(*shifted)
    if side < 2:
        y = distance
        if side == 1:
            x = unchecked_i32(x + frame.width)
    else:
        x = distance
        if side == 3:
            y = unchecked_i32(y - frame.height)
    return x, y


def harness_entry_display(source: AltiumSchHarnessEntry) -> str:
    # SchBasicEntry retains Name when an actual DisplayString override is empty.
    value = source.name
    if int(source.text_style) == 1:
        bus = _parse_bus_range(value)
        if bus is not None:
            return bus.prefix
    return value


def emit_harness_entry(
    builder: SceneBuilder,
    source: AltiumSchHarnessEntry,
    frame: HarnessFrame,
    location: NativePoint,
    text: NetTextPainter,
    *,
    effective_color: int | None = None,
) -> None:
    value = harness_entry_display(source)
    identifier = _entry_font_id(text.labels, source.text_font_id)
    identity = text.labels._font_key(identifier)
    side = frame.side ^ 1
    rotation = 0 if side < 2 else 90
    color = (
        source.text_color if effective_color is None else _masked_blend(effective_color)
    )
    text.labels.check_output(
        builder,
        _clean_output(builder, value),
        identifier,
        color,
        rotation=rotation,
        font_identity=identity,
    )
    # MeasureString sees the marked display before Altium's overline text drawing cleans
    # it.
    _, height = text.measure(value, identifier)
    half = max(1_000_000, int(height)) // 2
    x, y = location
    anchors: tuple[tuple[NativePoint, Alignment], ...] = (
        ((unchecked_i32(x + 500_000), unchecked_i32(y - half)), "left"),
        ((unchecked_i32(x - 500_000), unchecked_i32(y - half)), "right"),
        ((unchecked_i32(x + half), unchecked_i32(y - 500_000)), "right"),
        ((unchecked_i32(x + half), unchecked_i32(y + 500_000)), "left"),
    )
    brush = solid_brush(color)
    stroke = native_stroke(0, color)
    paints = (dto.FillPaint(brush=brush), dto.StrokePaint(stroke=stroke))
    packet = tuple(
        dto.DrawRoundedRectangle(
            rect_mil=[],
            radius_x_mil=0.0,
            radius_y_mil=0.0,
            paint=paint,
            source=None,
            extensions={},
        )
        for paint in paints
    )
    builder.check_draw_packet(packet, point_count=8, has_bounds=True)
    rect, radii = _realize(location, (100_000, 100_000), (100_000, 100_000))
    for paint in paints:
        builder.rectangle(rect, paint, radius_mil=radii)
    anchor, alignment = anchors[side]
    text.draw(
        builder,
        value,
        identifier,
        anchor,
        color,
        alignment=alignment,
        bottom=True,
        orientation=0 if side < 2 else 1,
        font_identity=identity,
    )


def emit_harness_type(
    builder: SceneBuilder,
    source: AltiumSchHarnessType,
    labels: LabelPainter,
    *,
    effective_color: int | None = None,
) -> None:
    if source.is_hidden:
        return
    if source.text.startswith("="):
        raise SchPaintRenderError("render", "unsupported_direct_harness_type_display")
    emit_sheet_field(
        builder,
        source,
        labels,
        display_text=source.text,
        effective_color=int(source.color or 0)
        if effective_color is None
        else effective_color,
        visible=True,
    )
