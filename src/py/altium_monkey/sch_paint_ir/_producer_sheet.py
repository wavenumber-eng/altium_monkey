"""Direct native-frame realization of an ordinary unadorned schematic sheet."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from altium_monkey.altium_record_sch__sheet import (
    SHEET_ZONES,
    AltiumSchSheet,
    WorkspaceOrientation,
)

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SOURCE_ORIGIN_MIL, STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_pin import solid_brush

if TYPE_CHECKING:
    from ._diagnostics import SchPaintDiagnostic
    from ._producer_label import LabelPainter


type Point = tuple[float, float]
type Rect = tuple[float, float, float, float]

# Altium's default draw transform and its Y inversion define the canonical
# storage frame independently of presentation zoom.
_NATIVE_ZOOM = 0.0006399999838322401
_NATIVE_ORIGIN_Y = 100_000_000.0
_NATIVE_UNITS_PER_MIL = 10_000.0
_WORKSPACE_BLEED_MIL = 1000.0


@dataclass(frozen=True, slots=True)
class SheetLayout:
    """Source dimensions and independently realized native drawing bounds."""

    viewport: Rect
    storage_rect: Rect
    sheet_rect: Rect
    workspace_rect: Rect
    gradient_start: Point
    gradient_end: Point
    area_color: int
    grid_mil: float
    inner_rect: Rect
    grid_clip: Rect
    native_rect: tuple[int, int, int, int]
    margin_native: int
    zones: tuple[int, int]
    zone_style: int
    border: bool
    border_color: int
    system_font: int


def sheet_layout(
    sheet: AltiumSchSheet,
    *,
    grid: bool,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> SheetLayout:
    """Read a parsed sheet without geometry staging or source mutation."""
    width, height = sheet.get_sheet_size_mils()
    storage = _rectangle_storage((0.0, 0.0, float(width), float(height)))
    bleed = _WORKSPACE_BLEED_MIL
    workspace = _rectangle_storage((-bleed, -bleed, width + bleed, height + bleed))
    grid_mil = (
        float(sheet.visible_grid_size) * 10.0 if grid and sheet.visible_grid_on else 0.0
    )
    margin = float(sheet.get_margin_mils()) if sheet.reference_zones_on else 0.0
    inner = (margin, margin, width - margin, height - margin)
    zones = _sheet_zones(sheet, _svg_diagnostics=_svg_diagnostics)
    return SheetLayout(
        (0.0, 0.0, float(width), float(height)),
        _grid_rectangle_storage(float(width), float(height)),
        _project_rectangle(storage),
        _project_rectangle(workspace),
        _project(_point_storage(-bleed, -bleed)),
        _project(_point_storage(-bleed, height + bleed)),
        int(sheet.area_color),
        grid_mil,
        _project_rectangle(_rectangle_storage(inner)),
        _grid_clip_storage(inner),
        (
            0,
            0,
            round(width * _NATIVE_UNITS_PER_MIL),
            round(height * _NATIVE_UNITS_PER_MIL),
        ),
        round(margin * _NATIVE_UNITS_PER_MIL),
        zones,
        sheet.reference_zone_style,
        sheet.border_on,
        sheet.color,
        sheet.system_font,
    )


def emit_background(builder: SceneBuilder, layout: SheetLayout) -> None:
    """Emit the ordinary editor workspace before the sheet source group."""
    builder.begin_background()
    builder.rectangle(
        layout.workspace_rect,
        dto.FillPaint(
            brush=dto.LinearGradientBrush(
                start_mil=list(layout.gradient_start),
                end_mil=list(layout.gradient_end),
                start_color="#e3e3e3ff",
                end_color="#c1c1c1ff",
                extensions={},
            )
        ),
    )
    builder.end()


def emit_sheet(
    builder: SceneBuilder, layout: SheetLayout, labels: LabelPainter | None = None
) -> None:
    """Draw source fills, borders, reference zones, then ordered grid passes."""
    fill = dto.FillPaint(brush=solid_brush(layout.area_color))
    # Altium's document drawing fills outer and inner bounds
    # separately even when reference zones are off and those bounds coincide.
    builder.rectangle(layout.sheet_rect, fill)
    _emit_border(builder, layout.sheet_rect, layout)
    if (
        layout.inner_rect[2] <= layout.inner_rect[0]
        or layout.inner_rect[3] <= layout.inner_rect[1]
    ):
        return
    builder.rectangle(layout.inner_rect, fill)
    _emit_border(builder, layout.inner_rect, layout)
    if labels is not None and all(value > 0 for value in layout.zones):
        _emit_zones(builder, layout, labels)
    if layout.grid_mil > 0.0:
        _emit_grid(builder, layout.storage_rect, layout.grid_clip, layout.grid_mil)


def _sheet_zones(
    sheet: AltiumSchSheet,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> tuple[int, int]:
    # Altium's document boundaries: custom or style zone counts,
    # swapped with the sheet size on a portrait sheet.
    if not sheet.reference_zones_on:
        return 0, 0
    if sheet.use_custom_sheet:
        zones = (sheet.custom_x_zones, sheet.custom_y_zones)
    else:
        values = SHEET_ZONES.get(sheet.sheet_style)
        if values is None:
            if _svg_diagnostics is not None:
                from ._diagnostics import SchPaintDiagnostic

                _svg_diagnostics.append(
                    SchPaintDiagnostic(
                        "warning",
                        "unknown_sheet_zone_style",
                        f"sheet_style={sheet.sheet_style}",
                        _source_object=sheet,
                    )
                )
            return 0, 0
        zones = (values[0], values[1])
    if sheet.workspace_orientation == WorkspaceOrientation.PORTRAIT:
        return zones[1], zones[0]
    return zones


def _emit_border(builder: SceneBuilder, rect: Rect, layout: SheetLayout) -> None:
    if layout.border:
        color = solid_brush(layout.border_color).color
        builder.rectangle(rect, dto.StrokePaint(stroke=_grid_stroke(color, "solid")))


def _native_line(
    builder: SceneBuilder, start: Point, end: Point, stroke: dto.Stroke
) -> None:
    builder.line(
        _project(_native_point_storage(*start)),
        _project(_native_point_storage(*end)),
        stroke,
    )


def _emit_zones(
    builder: SceneBuilder, layout: SheetLayout, labels: LabelPainter
) -> None:
    builder.check_draw_commands(4 * sum(layout.zones))
    stroke = _grid_stroke(solid_brush(layout.border_color).color, "solid")
    _horizontal_zones(builder, layout, labels, stroke)
    _vertical_zones(builder, layout, labels, stroke)


def _horizontal_zones(
    builder: SceneBuilder, layout: SheetLayout, labels: LabelPainter, stroke: dto.Stroke
) -> None:
    left, top, right, bottom = layout.native_rect
    margin = layout.margin_native
    step = (right - left) // layout.zones[0]
    half = step // 2
    asme = layout.zone_style == 1
    for index in range(1, layout.zones[0] + 1):
        text = str(index)
        labels.check_output(builder, text, layout.system_font, 0)
        width, height = (
            int(value) for value in labels.measure(text, layout.system_font)
        )
        divider = right - index * step if asme else left + index * step
        x = divider + half + width if asme else divider - half - width
        gap = int((margin - height) / 2)
        _native_line(builder, (divider, top), (divider, top + margin), stroke)
        labels.draw(builder, text, layout.system_font, (x, top + margin - gap), 0)
        _native_line(builder, (divider, bottom), (divider, bottom - margin), stroke)
        labels.draw(builder, text, layout.system_font, (x, bottom - gap), 0)


def _vertical_zones(
    builder: SceneBuilder, layout: SheetLayout, labels: LabelPainter, stroke: dto.Stroke
) -> None:
    left, top, right, bottom = layout.native_rect
    margin = layout.margin_native
    step = (bottom - top) // layout.zones[1]
    half = step // 2
    asme = layout.zone_style == 1
    for index in range(1, layout.zones[1] + 1):
        text = chr(layout.zones[1] - index + ord("A"))
        labels.check_output(builder, text, layout.system_font, 0)
        width, height = (
            int(value) for value in labels.measure(text, layout.system_font)
        )
        divider = bottom - index * step if asme else top + index * step
        gap = int((margin - width) / 2)
        y = divider + half - height // 2 if asme else divider - half + height // 2
        _native_line(builder, (left, divider), (left + margin, divider), stroke)
        labels.draw(builder, text, layout.system_font, (left + gap, y), 0)
        _native_line(builder, (right, divider), (right - margin, divider), stroke)
        labels.draw(builder, text, layout.system_font, (right - margin + gap, y), 0)


def _rectangle_storage(rect: Rect) -> Rect:
    left, bottom, right, top = rect
    center_x, center_y = _point_storage((left + right) / 2.0, (bottom + top) / 2.0)
    half_width = _length_storage(abs(right - left) / 2.0)
    half_height = _length_storage(abs(top - bottom) / 2.0)
    # Altium's rounded rectangle item narrows center and half-extents before its
    # float additions. Narrowing the source corners instead changes the DTO.
    return (
        _f32(center_x - half_width),
        _f32(center_y - half_height),
        _f32(center_x + half_width),
        _f32(center_y + half_height),
    )


def _point_storage(x_mil: float, y_mil: float) -> Point:
    return _native_point_storage(
        x_mil * _NATIVE_UNITS_PER_MIL, y_mil * _NATIVE_UNITS_PER_MIL
    )


def _native_point_storage(x: float, y: float) -> Point:
    return (
        _f32(x * _NATIVE_ZOOM),
        _f32((_NATIVE_ORIGIN_Y - y) * _NATIVE_ZOOM),
    )


def _grid_rectangle_storage(width: float, height: float) -> Rect:
    # Altium's line grid item narrows native boundary points; its rounded
    # rectangle item instead narrows center and half extents.
    left, top = _point_storage(0.0, height)
    right, bottom = _point_storage(width, 0.0)
    return left, top, right, bottom


def _grid_clip_storage(rect: Rect) -> Rect:
    left, top = _point_storage(rect[0], rect[3])
    right, bottom = _point_storage(rect[2], rect[1])
    return left, top, right, bottom


def _length_storage(value_mil: float) -> float:
    return _f32((value_mil * _NATIVE_UNITS_PER_MIL) * _NATIVE_ZOOM)


def _project(point: Point) -> Point:
    return (
        point[0] / STORAGE_UNITS_PER_MIL,
        SOURCE_ORIGIN_MIL - point[1] / STORAGE_UNITS_PER_MIL,
    )


def _project_rectangle(rect: Rect) -> Rect:
    left, top = _project((rect[0], rect[1]))
    right, bottom = _project((rect[2], rect[3]))
    return left, bottom, right, top


def _emit_grid(builder: SceneBuilder, rect: Rect, clip: Rect, step_mil: float) -> None:
    fine = _grid_stroke("#f0f0ebff", "dash")
    coarse = _grid_stroke("#dcdcd7ff", "solid")
    for spacing, stroke in ((step_mil, fine), (step_mil * 10.0, coarse)):
        _emit_grid_axis(
            builder, rect, clip, _length_storage(spacing), stroke, vertical=True
        )
        _emit_grid_axis(
            builder, rect, clip, _length_storage(spacing), stroke, vertical=False
        )


def _emit_grid_axis(
    builder: SceneBuilder,
    rect: Rect,
    clip: Rect,
    step: float,
    stroke: dto.Stroke,
    *,
    vertical: bool,
) -> None:
    left, top, right, bottom = clip
    start, stop = (rect[0], right) if vertical else (rect[3], top)
    limit = left if vertical else bottom
    direction = 1.0 if vertical else -1.0
    count = int(_f32(_f32(start - limit) / step))
    position = _f32(start - _f32(step * count))
    # Altium's line grid item starts at the transformed boundary, omits it, and
    # accumulates float gridSize. Do not derive positions from a line count.
    while direction * (stop - position) > 0.0:
        if direction * (position - limit) > 0.0:
            points = (
                ((position, _f32(top + 0.5)), (position, _f32(bottom - 0.5)))
                if vertical
                else ((_f32(left + 0.5), position), (_f32(right - 0.5), position))
            )
            builder.line(_project(points[0]), _project(points[1]), stroke)
        position = _f32(position + direction * step)


def _grid_stroke(color: dto.Color, dash_style: dto.DashStyle) -> dto.Stroke:
    return dto.Stroke(
        color=color,
        transformed_width_mil=0.0,
        realized_width_mil=1.0 / STORAGE_UNITS_PER_MIL,
        device_pixels_per_mil=STORAGE_UNITS_PER_MIL,
        minimum_device_width_px=1.0,
        thickened=False,
        antialias=True,
        line_join="round",
        miter_limit=1000.0,
        start_cap="round",
        end_cap="round",
        dash_cap="round",
        dash_style=dash_style,
        dash_values=[2.0, 2.0] if dash_style == "dash" else [],
        dash_offset=10.0,
        dash_units="stroke_width_multiple",
        extensions={},
    )


def _f32(value: float) -> float:
    if not math.isfinite(value):
        raise SchPaintRenderError("render", "unrepresentable_direct_sheet_scalar")
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError as error:
        raise SchPaintRenderError(
            "render", "unrepresentable_direct_sheet_scalar"
        ) from error
