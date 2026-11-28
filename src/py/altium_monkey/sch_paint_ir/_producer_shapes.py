"""Direct realization of ordinary local SchLib line and closed-shape sources."""

from __future__ import annotations

from altium_monkey.altium_record_sch__arc import (
    AltiumSchArc,
    _normalize_native_arc_angle,
)
from altium_monkey.altium_record_sch__line import AltiumSchLine
from altium_monkey.altium_record_sch__bezier import AltiumSchBezier
from altium_monkey.altium_record_sch__polygon import AltiumSchPolygon
from altium_monkey.altium_record_sch__polyline import AltiumSchPolyline
from altium_monkey.altium_record_sch__elliptical_arc import AltiumSchEllipticalArc
from altium_monkey.altium_record_sch__piechart import AltiumSchPieChart
from altium_monkey.altium_record_types import LineWidth
from altium_monkey.altium_sch_record_helpers import _coord_scalar_to_native_units
from altium_monkey._sch_paint_source_context import LINE_WIDTH_MILS, _PaintSourceContext

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SOURCE_ORIGIN_MIL, STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_arc_native import emit_arc
from ._producer_bezier import emit_bezier
from ._producer_elliptical_arc_native import emit_elliptical_arc
from ._producer_pie_native import emit_pie
from ._producer_line_native import emit_line
from ._producer_polygon_native import emit_polygon
from ._producer_polyline_native import emit_polyline
from ._producer_shape_native import NativeShapeSource, emit_native_shape
from ._producer_pin import (
    _f32,
    _length_storage,
    local_point,
    local_point_storage,
    local_stroke,
    solid_brush,
)

type ShapeSource = AltiumSchLine | AltiumSchArc | AltiumSchPolygon
type DocumentShapeSource = (
    NativeShapeSource
    | AltiumSchBezier
    | AltiumSchPieChart
    | AltiumSchEllipticalArc
    | AltiumSchArc
    | AltiumSchPolyline
    | AltiumSchPolygon
    | AltiumSchLine
)


def emit_document_shape(builder: SceneBuilder, source: DocumentShapeSource) -> None:
    """Realize an admitted shape in the native document coordinate frame."""
    if isinstance(source, AltiumSchBezier):
        emit_bezier(builder, source)
    elif isinstance(source, AltiumSchEllipticalArc):
        emit_elliptical_arc(builder, source)
    elif isinstance(source, AltiumSchPieChart):
        emit_pie(builder, source)
    elif isinstance(source, AltiumSchArc):
        emit_arc(builder, source)
    elif isinstance(source, AltiumSchPolyline):
        emit_polyline(builder, source)
    elif isinstance(source, AltiumSchPolygon):
        emit_polygon(builder, source)
    elif isinstance(source, AltiumSchLine):
        emit_line(builder, source)
    else:
        emit_native_shape(builder, source)


def emit_shape(
    builder: SceneBuilder, source: ShapeSource, context: _PaintSourceContext
) -> None:
    """Emit a supported ordinary shape without geometry staging."""
    if isinstance(source, AltiumSchLine):
        _line(builder, source, context)
    elif isinstance(source, AltiumSchArc):
        _circle(builder, source, context)
    else:
        _polygon(builder, source, context)


def _line(
    builder: SceneBuilder, line: AltiumSchLine, context: _PaintSourceContext
) -> None:
    builder.line(
        local_point(
            *context.transform_coord_precise(line.location),
            sheet_height=context.sheet_height,
        ),
        local_point(
            *context.transform_coord_precise(line.corner),
            sheet_height=context.sheet_height,
        ),
        local_stroke(
            LINE_WIDTH_MILS.get(line.line_width, 1.0),
            int(line.color or 0),
            line_style=line.line_style,
        ),
    )


def _circle(
    builder: SceneBuilder, arc: AltiumSchArc, context: _PaintSourceContext
) -> None:
    start, sweep = _circle_angles(arc)
    radius = _coord_scalar_to_native_units(arc.radius, arc.radius_frac)
    if radius <= 0.0:
        raise SchPaintRenderError("render", "unsupported_direct_arc_radius")
    center = local_point_storage(
        *context.transform_coord_precise(arc.location),
        sheet_height=context.sheet_height,
    )
    pen = local_stroke(_width(arc), int(arc.color or 0))
    # The managed ellipse item narrows center and half-extents separately,
    # then narrows each corner. Diameter uses its own length realization.
    extent = _length_storage(radius)
    radius_mil = extent / STORAGE_UNITS_PER_MIL
    builder.rectangle(
        _circle_rectangle(center, extent),
        dto.StrokePaint(stroke=pen),
        radius_mil=(radius_mil, radius_mil),
    )
    diameter = _length_storage(radius * 2.0) / STORAGE_UNITS_PER_MIL
    builder.arc(_project(center), (diameter, diameter), start, sweep, pen)


def _circle_angles(arc: AltiumSchArc) -> tuple[float, float]:
    start = _normalize_native_arc_angle(
        float(arc.start_angle) if arc._has_start_angle else 0.0
    )
    end = _normalize_native_arc_angle(
        float(arc.end_angle) if arc._has_end_angle else 0.0
    )
    if start == end:
        return 0.0, 360.0
    if (start, end) not in ((0.0, 360.0), (360.0, 0.0)):
        raise SchPaintRenderError("render", "unsupported_direct_partial_arc")
    sweep = end - start
    while sweep < 0.0:
        sweep += 360.0
    return start % 360.0, sweep


def _circle_rectangle(
    center: tuple[float, float], extent: float
) -> tuple[float, float, float, float]:
    x, y = center
    left, top = _project((_f32(x - extent), _f32(y - extent)))
    right, bottom = _project((_f32(x + extent), _f32(y + extent)))
    return left, bottom, right, top


def _project(point: tuple[float, float]) -> tuple[float, float]:
    return (
        point[0] / STORAGE_UNITS_PER_MIL,
        SOURCE_ORIGIN_MIL - point[1] / STORAGE_UNITS_PER_MIL,
    )


def _polygon(
    builder: SceneBuilder, polygon: AltiumSchPolygon, context: _PaintSourceContext
) -> None:
    if polygon.transparent or len(polygon.vertices) < 3:
        raise SchPaintRenderError("render", "unsupported_direct_polygon")
    packet = _local_polygon_packet(polygon)
    builder.check_draw_packet(
        packet,
        point_count=len(polygon.vertices) * len(packet),
        has_bounds=True,
    )
    points = tuple(
        local_point(
            *context.transform_coord_precise(vertex), sheet_height=context.sheet_height
        )
        for vertex in polygon.vertices
    )
    color = int(polygon.color or 0)
    if polygon.is_solid:
        area_color = color if polygon.area_color is None else int(polygon.area_color)
        builder.polygon(
            points,
            dto.PolygonFillPaint(brush=solid_brush(area_color), fill_rule="alternate"),
        )
    builder.polygon(
        points, dto.StrokePaint(stroke=local_stroke(_width(polygon), color))
    )


def _local_polygon_packet(polygon: AltiumSchPolygon) -> tuple[dto.DrawPolygons, ...]:
    color = int(polygon.color or 0)
    stroke = dto.DrawPolygons(
        figures_mil=[],
        paint=dto.StrokePaint(stroke=local_stroke(_width(polygon), color)),
        source=None,
        extensions={},
    )
    if not polygon.is_solid:
        return (stroke,)
    area_color = color if polygon.area_color is None else int(polygon.area_color)
    fill = dto.DrawPolygons(
        figures_mil=[],
        paint=dto.PolygonFillPaint(
            brush=solid_brush(area_color), fill_rule="alternate"
        ),
        source=None,
        extensions={},
    )
    return (fill, stroke)


def _width(source: AltiumSchArc | AltiumSchPolygon) -> float:
    return (
        0.0
        if source.line_width is LineWidth.SMALLEST
        else LINE_WIDTH_MILS.get(source.line_width, 1.0)
    )
