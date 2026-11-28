"""Direct ordinary line realization in the native document frame."""

from __future__ import annotations

from altium_monkey._sch_managed_numeric import managed_internal_coord
from altium_monkey.altium_record_sch__line import AltiumSchLine
from altium_monkey.altium_record_types import CoordPoint

from ._producer import SceneBuilder
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project


def emit_line(
    builder: SceneBuilder, source: AltiumSchLine, *, effective_color: int | None = None
) -> None:
    """Emit the native line, including coincident endpoint operands."""
    builder.check_polyline_points(2)
    color = int(source.color or 0) if effective_color is None else effective_color
    pen = _stroke(source.line_width, color, source.line_style, "round")
    builder.line(_point(source.location), _point(source.corner), pen)


def _point(point: CoordPoint) -> tuple[float, float]:
    native = (
        managed_internal_coord(point.x, point.x_frac),
        managed_internal_coord(point.y, point.y_frac),
    )
    return _project(_native_point_storage(*native))
