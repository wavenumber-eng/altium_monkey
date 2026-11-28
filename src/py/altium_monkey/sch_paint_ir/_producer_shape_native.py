"""Direct rectangle and ellipse realization in the native document frame."""

from __future__ import annotations

from altium_monkey.altium_record_sch__ellipse import AltiumSchEllipse
from altium_monkey.altium_record_sch__rectangle import AltiumSchRectangle
from altium_monkey.altium_record_sch__rounded_rectangle import AltiumSchRoundedRectangle
from altium_monkey.altium_record_types import CoordPoint, LineStyle, LineWidth

from . import generated as dto
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_sheet import _f32, _native_point_storage, _project_rectangle

type NativeShapeSource = (
    AltiumSchRectangle | AltiumSchRoundedRectangle | AltiumSchEllipse
)
type Point = tuple[float, float]
type Rect = tuple[float, float, float, float]

_NATIVE_ZOOM = 0.0006399999838322401
_NATIVE_WIDTH = (0, 100_000, 300_000, 500_000)
_DASH: dict[LineStyle, tuple[dto.DashStyle, tuple[float, ...]]] = {
    LineStyle.SOLID: ("solid", ()),
    LineStyle.DASHED: ("dash", (2.0, 2.0)),
    LineStyle.DOTTED: ("dot", (0.0, 2.0)),
    LineStyle.DASH_DOT: ("dash_dot", (2.0, 2.0, 0.0, 2.0)),
}


def emit_native_shape(
    builder: SceneBuilder,
    source: NativeShapeSource,
    *,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> None:
    """Emit governed fill/stroke phases without geometry staging."""
    if isinstance(source, AltiumSchEllipse):
        _ellipse(
            builder,
            source,
            effective_color=effective_color,
            effective_area_color=effective_area_color,
        )
    else:
        _rectangle(
            builder,
            source,
            effective_color=effective_color,
            effective_area_color=effective_area_color,
        )


def _native(point: CoordPoint) -> Point:
    return point.x * 100_000 + point.x_frac, point.y * 100_000 + point.y_frac


def _rectangle(
    builder: SceneBuilder,
    source: AltiumSchRectangle | AltiumSchRoundedRectangle,
    *,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> None:
    start, end = _native(source.location), _native(source.corner)
    rounded = isinstance(source, AltiumSchRoundedRectangle)
    if rounded and (start[0] == end[0] or start[1] == end[1]):
        return
    center = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    extent = (abs(end[0] - start[0]) / 2.0, abs(end[1] - start[1]) / 2.0)
    radius = (
        (
            source.corner_x_radius * 100_000 + source.corner_x_radius_frac,
            source.corner_y_radius * 100_000 + source.corner_y_radius_frac,
        )
        if isinstance(source, AltiumSchRoundedRectangle)
        else (0.0, 0.0)
    )
    rect, radii = _realize(center, extent, radius)
    transparent = (
        source.transparent if isinstance(source, AltiumSchRectangle) else False
    )
    style = (
        source.line_style if isinstance(source, AltiumSchRectangle) else LineStyle.SOLID
    )
    pen = _stroke(
        source.line_width,
        int(source.color or 0) if effective_color is None else effective_color,
        style,
        "round" if rounded else "miter",
    )
    _emit(
        builder,
        source,
        rect,
        radii,
        pen,
        transparent,
        effective_area_color=effective_area_color,
    )


def _ellipse(
    builder: SceneBuilder,
    source: AltiumSchEllipse,
    *,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> None:
    radius = (
        source.radius * 100_000 + source.radius_frac,
        source.secondary_radius * 100_000 + source.secondary_radius_frac,
    )
    # Altium's ellipse drawing suppresses exact native zero axes, before the
    # geometry item's independent absolute half-extents and float narrowing.
    if radius[0] == 0 or radius[1] == 0:
        return
    rect, radii = _realize(_native(source.location), radius, radius)
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = _stroke(source.line_width, color, LineStyle.SOLID, "round")
    _emit(
        builder,
        source,
        rect,
        radii,
        pen,
        source.transparent,
        effective_area_color=effective_area_color,
    )


def _realize(center: Point, extent: Point, radius: Point) -> tuple[Rect, Point]:
    x, y = _native_point_storage(*center)
    width, height = (_f32(abs(value) * _NATIVE_ZOOM) for value in extent)
    # Altium's rounded rectangle item clamps in native space, then narrows each
    # length separately; transforming already-realized corners changes ties.
    radii = tuple(
        _f32(min(abs(size), abs(value)) * _NATIVE_ZOOM) / STORAGE_UNITS_PER_MIL
        for size, value in zip(extent, radius, strict=True)
    )
    rect = _project_rectangle(
        (_f32(x - width), _f32(y - height), _f32(x + width), _f32(y + height))
    )
    return rect, (radii[0], radii[1])


def _emit(
    builder: SceneBuilder,
    source: NativeShapeSource,
    rect: Rect,
    radius: Point,
    stroke: dto.Stroke,
    transparent: bool,
    *,
    effective_area_color: int | None = None,
) -> None:
    if source.is_solid:
        builder.rectangle(
            rect,
            dto.FillPaint(
                brush=solid_brush(
                    int(source.area_color or 0)
                    if effective_area_color is None
                    else effective_area_color,
                    125 if transparent else 255,
                )
            ),
            radius_mil=radius,
        )
    builder.rectangle(rect, dto.StrokePaint(stroke=stroke), radius_mil=radius)


def _stroke(
    width: LineWidth, color: int, style: LineStyle, join: dto.LineJoin
) -> dto.Stroke:
    stored = _f32(_NATIVE_WIDTH[int(width)] * _NATIVE_ZOOM)
    dash_style, dash = _DASH[style]
    return dto.Stroke(
        color=solid_brush(color).color,
        transformed_width_mil=stored / STORAGE_UNITS_PER_MIL,
        realized_width_mil=max(1.0, stored) / STORAGE_UNITS_PER_MIL,
        device_pixels_per_mil=STORAGE_UNITS_PER_MIL,
        minimum_device_width_px=1.0,
        thickened=False,
        antialias=True,
        line_join=join,
        miter_limit=1000.0,
        start_cap="round",
        end_cap="round",
        dash_cap="round",
        dash_style=dash_style,
        dash_values=list(dash),
        dash_offset=10.0,
        dash_units="stroke_width_multiple",
        extensions={},
    )
