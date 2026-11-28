"""Direct ordinary polygon realization in the native document frame."""

from __future__ import annotations

from collections.abc import Sequence

from altium_monkey._sch_managed_numeric import managed_internal_coord
from altium_monkey.altium_record_sch__polygon import AltiumSchPolygon
from altium_monkey.altium_record_types import CoordPoint, LineStyle

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project

type Point = tuple[float, float]


def polygon_has_items(source: AltiumSchPolygon) -> bool:
    """Apply the native vertex-count gate before opening a source group."""
    return len(source.vertices) >= 2


def emit_polygon(
    builder: SceneBuilder,
    source: AltiumSchPolygon,
    *,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> None:
    """Emit a two-point line or the governed fill-before-stroke figure."""
    vertices = source.vertices
    if len(vertices) < 2:
        return
    if len(vertices) == 2:
        builder.check_draw_packet(
            (
                dto.DrawLines(
                    points_mil=[],
                    stroke=_pen(source, effective_color),
                    source=None,
                    extensions={},
                ),
            ),
            point_count=2,
            has_bounds=True,
        )
        builder.line(
            _point(vertices[0]), _point(vertices[1]), _pen(source, effective_color)
        )
        return
    packet = _polygon_packet(source, effective_color, effective_area_color)
    # Native-realized equality selects the implicit closure without allocating
    # a figure. Its scalar scan follows admission of all invariant metadata.
    builder.check_draw_packet(packet, point_count=3 * len(packet), has_bounds=True)
    count = _canonical_count(vertices)
    builder.check_draw_packet(packet, point_count=count * len(packet), has_bounds=True)
    points = tuple(_point(vertices[index]) for index in range(count))
    if source.is_solid:
        builder.polygon(
            points,
            dto.PolygonFillPaint(
                brush=solid_brush(
                    int(source.area_color or 0)
                    if effective_area_color is None
                    else effective_area_color,
                    125 if source.transparent else 255,
                ),
                fill_rule="alternate",
            ),
        )
    builder.polygon(points, dto.StrokePaint(stroke=_pen(source, effective_color)))


def _polygon_packet(
    source: AltiumSchPolygon,
    effective_color: int | None = None,
    effective_area_color: int | None = None,
) -> tuple[dto.DrawPolygons, ...]:
    stroke = dto.DrawPolygons(
        figures_mil=[],
        paint=dto.StrokePaint(stroke=_pen(source, effective_color)),
        source=None,
        extensions={},
    )
    if not source.is_solid:
        return (stroke,)
    fill = dto.DrawPolygons(
        figures_mil=[],
        paint=dto.PolygonFillPaint(
            brush=solid_brush(
                int(source.area_color or 0)
                if effective_area_color is None
                else effective_area_color,
                125 if source.transparent else 255,
            ),
            fill_rule="alternate",
        ),
        source=None,
        extensions={},
    )
    return (fill, stroke)


def _canonical_count(vertices: Sequence[CoordPoint]) -> int:
    first = _point(vertices[0])
    distinct = [first]
    for index in range(1, len(vertices)):
        point = _point(vertices[index])
        if point not in distinct:
            distinct.append(point)
            if len(distinct) == 3:
                break
    count = len(vertices)
    if len(distinct) < 3:
        # Degenerate native figures retain their minimum three samples;
        # larger ones lose only one explicitly repeated terminal point.
        return count - int(count > 3 and _point(vertices[-1]) == first)
    while count > 1 and _point(vertices[count - 1]) == first:
        count -= 1
    return count


def _point(point: CoordPoint) -> Point:
    native = (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )
    return _project(_native_point_storage(*native))


def _pen(source: AltiumSchPolygon, effective_color: int | None = None) -> dto.Stroke:
    color = int(source.color or 0) if effective_color is None else effective_color
    return _stroke(source.line_width, color, LineStyle.SOLID, "round")
