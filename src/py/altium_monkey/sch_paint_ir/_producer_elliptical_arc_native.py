"""Direct elliptical-arc realization in the native document frame."""

from __future__ import annotations

from typing import cast

from altium_monkey._sch_managed_numeric import managed_internal_coord
from altium_monkey.altium_record_sch__elliptical_arc import AltiumSchEllipticalArc
from altium_monkey.altium_record_types import LineStyle

from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_arc_native import _canonical_sweep, _normalize_angle
from ._producer_shape_native import _stroke
from ._producer_sheet import _NATIVE_ZOOM, _f32, _native_point_storage, _project


def elliptical_arc_has_items(source: AltiumSchEllipticalArc) -> bool:
    """Apply Altium's arc drawing's strict native-axis eligibility."""
    primary, secondary = _native_axes(source)
    return primary > 0 and secondary > 0


def emit_elliptical_arc(
    builder: SceneBuilder,
    source: AltiumSchEllipticalArc,
    *,
    effective_color: int | None = None,
) -> None:
    """Emit one ordinary elliptical arc without a circular ellipse phase."""
    primary, secondary = _native_axes(source)
    if primary <= 0 or secondary <= 0:
        return
    start, end = float(source.start_angle), float(source.end_angle)
    # Altium's elliptical arc bounding rectangle changes the effective
    # RAW-double-equal endpoints before the painter narrows them to floats.
    if abs(start - end) < 0.001:
        start, end = 0.0, 360.0
    start, end = _normalize_angle(start), _normalize_angle(end)
    center = (
        managed_internal_coord(source.location.x, source.location.x_frac),
        managed_internal_coord(source.location.y, source.location.y_frac),
    )
    pen = _stroke(
        source.line_width,
        int(source.color or 0) if effective_color is None else effective_color,
        LineStyle.SOLID,
        "round",
    )
    width = _f32(float(primary) * 2.0 * _NATIVE_ZOOM)
    height = _f32(float(secondary) * 2.0 * _NATIVE_ZOOM)
    builder.arc(
        _project(_native_point_storage(*center)),
        (width / STORAGE_UNITS_PER_MIL, height / STORAGE_UNITS_PER_MIL),
        start % 360.0,
        _canonical_sweep(end - start),
        pen,
    )


def _native_axes(source: AltiumSchEllipticalArc) -> tuple[int, int]:
    return (
        managed_internal_coord(cast(int, source.radius), cast(int, source.radius_frac)),
        managed_internal_coord(source.secondary_radius, source.secondary_radius_frac),
    )
