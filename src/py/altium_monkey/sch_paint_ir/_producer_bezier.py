"""Direct native-frame realization of managed schematic Bezier spans."""

from __future__ import annotations

from altium_monkey._sch_managed_numeric import managed_internal_coord
from altium_monkey.altium_record_sch__bezier import (
    AltiumSchBezier,
    _managed_bezier_spans,
)
from altium_monkey.altium_record_types import CoordPoint, LineStyle

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project


def emit_bezier(
    builder: SceneBuilder,
    source: AltiumSchBezier,
    *,
    effective_color: int | None = None,
) -> None:
    """Emit one owned polyline per managed depth-five native cubic span."""
    vertices = source.vertices
    if len(vertices) < 4:
        raise SchPaintRenderError("render", "unsupported_direct_bezier_polyline")
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = _stroke(source.line_width, color, LineStyle.SOLID, "round")
    spans = (len(vertices) - 1) // 3
    # Each managed depth-five span retains exactly 33 points. Admit the whole
    # packet before subdivision; appends recheck and charge their owned copies.
    builder.check_polyline_points(33 * spans)
    builder.check_draw_packet(
        (dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),) * spans,
        point_count=33 * spans,
        has_bounds=True,
    )
    for index in range(0, len(vertices) - 3, 3):
        controls = [_native(vertices[index + offset]) for offset in range(4)]
        span = _managed_bezier_spans(controls)[0]
        builder.polyline(
            tuple(_project(_native_point_storage(*point)) for point in span), pen
        )


def _native(point: CoordPoint) -> tuple[int, int]:
    return (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )
