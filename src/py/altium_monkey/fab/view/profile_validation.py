"""Validate resolved board-profile vertices for manufacturing queries."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from functools import lru_cache

from altium_monkey.fab.view.resolved_inputs import ResolvedProfileVertex
from altium_monkey.fab.view.units import (
    PCB_DIRECT_QUANTIZATION_MAX_ERROR_PM,
    pcb_internal_to_nm,
)

_ANGLE_SCALE = 10**12
_RIGHT_ANGLE_E12 = 90 * _ANGLE_SCALE
_FULL_ANGLE_E12 = 360 * _ANGLE_SCALE
_DECIMAL_PRECISION = 180
_TRIG_SERIES_EPSILON = Decimal("1e-95")
_NUMERIC_ERROR_NM = Decimal("1e-45")
# The Fab view's arc ingress budget (owner decision).
_SAVED_PROFILE_ARC_ERROR_NM = Decimal(200)
_PI = Decimal(
    "3.141592653589793238462643383279502884197169399375105820974944592307816406286"
    "208998628034825342117067982148086513282306647093844609550582231725359408128"
    "48111745028410270193852110555964462294895493038196"
)
_SQRT_TWO_LOWER = Decimal(
    "1.41421356237309504880168872420969807856967187537694807317667973799"
)


@dataclass(eq=False)
class PcbMaterializationError(ValueError):
    """One stable failure while lowering resolved PCB inputs to geometry."""

    code: str
    affected_ref: str


@dataclass(frozen=True)
class _Point:
    x_nm: int
    y_nm: int


@dataclass(frozen=True)
class _Line:
    start: _Point
    end: _Point


@dataclass(frozen=True)
class _Arc:
    start: _Point
    end: _Point
    center: _Point
    clockwise: bool
    sweep_degrees_e12: int


_Segment = _Line | _Arc


def validate_resolved_profile_vertices(
    vertices: tuple[ResolvedProfileVertex, ...],
    affected_ref: str,
) -> bool:
    """Apply the analytic profile validity boundary before projection; True
    when an arc's end points lie at different radii or sweep from its saved
    centre. Altium draws such an arc from its saved centre, so it is drawn,
    not refused. A contour that encloses no area passes too
    (``encloses_no_area``), and so does a piece of no length: Altium's
    outline reader checks for none, and such a piece adds nothing to the
    outline."""

    segments = _profile_segments(vertices)
    coordinate_error_pm = (
        1_500
        if any(vertex.is_arc for vertex in vertices)
        else PCB_DIRECT_QUANTIZATION_MAX_ERROR_PM
    )
    unconfirmed = False
    try:
        for segment in segments:
            if isinstance(segment, _Arc) and segment.start != segment.end:
                unconfirmed = unconfirmed or _validate_arc(
                    segment, coordinate_error_pm=coordinate_error_pm
                )
    except ValueError as exc:
        raise PcbMaterializationError(str(exc), affected_ref) from exc
    return unconfirmed


def _profile_segments(
    vertices: tuple[ResolvedProfileVertex, ...],
) -> tuple[_Segment, ...]:
    points = tuple(
        _Point(
            x_nm=pcb_internal_to_nm(vertex.x_source_units),
            y_nm=pcb_internal_to_nm(vertex.y_source_units),
        )
        for vertex in vertices
    )
    segments: list[_Segment] = []
    for index, vertex in enumerate(vertices):
        start = points[index]
        end = points[(index + 1) % len(points)]
        if not vertex.is_arc:
            segments.append(_Line(start=start, end=end))
            continue
        center = _Point(
            x_nm=pcb_internal_to_nm(vertex.center_x_source_units),
            y_nm=pcb_internal_to_nm(vertex.center_y_source_units),
        )
        if vertex.sweep_degrees_e12 == _FULL_ANGLE_E12 and start == end:
            opposite = _Point(
                x_nm=2 * center.x_nm - start.x_nm,
                y_nm=2 * center.y_nm - start.y_nm,
            )
            segments.extend(
                (
                    _Arc(start, opposite, center, vertex.clockwise, 180 * _ANGLE_SCALE),
                    _Arc(opposite, end, center, vertex.clockwise, 180 * _ANGLE_SCALE),
                )
            )
            continue
        segments.append(
            _Arc(
                start,
                end,
                center,
                vertex.clockwise,
                vertex.sweep_degrees_e12,
            )
        )
    return tuple(segments)


def encloses_no_area(vertices: tuple[ResolvedProfileVertex, ...]) -> bool:
    """Whether a contour's edges enclose no area, as an outline whose
    vertices all lie on one line does. Altium's Board6 reader checks no area
    and keeps such an outline as read, so it is kept, and reported."""

    return _area_twice(_profile_segments(vertices)) == 0


def _area_twice(segments: tuple[_Segment, ...]) -> Decimal:
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        area_twice = Decimal(0)
        for segment in segments:
            chord_cross = (
                segment.start.x_nm * segment.end.y_nm
                - segment.end.x_nm * segment.start.y_nm
            )
            area_twice += Decimal(chord_cross)
            if not isinstance(segment, _Arc):
                continue
            signed_sweep = (
                -segment.sweep_degrees_e12
                if segment.clockwise
                else segment.sweep_degrees_e12
            )
            start_x = segment.start.x_nm - segment.center.x_nm
            start_y = segment.start.y_nm - segment.center.y_nm
            radius_squared = start_x * start_x + start_y * start_y
            theta = Decimal(signed_sweep) * _PI / Decimal(180 * _ANGLE_SCALE)
            center_cross = segment.center.x_nm * (
                segment.end.y_nm - segment.start.y_nm
            ) - segment.center.y_nm * (segment.end.x_nm - segment.start.x_nm)
            area_twice += (
                Decimal(center_cross - chord_cross) + Decimal(radius_squared) * theta
            )
    return area_twice


def _validate_arc(
    segment: _Arc,
    *,
    coordinate_error_pm: int,
) -> bool:
    """Whether the arc's end points disagree with its saved centre and
    sweep."""

    if not 0 < segment.sweep_degrees_e12 <= _FULL_ANGLE_E12:
        raise ValueError("invalid_arc_sweep")
    if segment.start == segment.center or segment.end == segment.center:
        raise ValueError("nonpositive_arc_radius")
    start_x = segment.start.x_nm - segment.center.x_nm
    start_y = segment.start.y_nm - segment.center.y_nm
    end_x = segment.end.x_nm - segment.center.x_nm
    end_y = segment.end.y_nm - segment.center.y_nm
    # Saved board outlines can carry endpoints and centers that disagree beyond
    # coordinate quantization. Keep the analytic arc for a small source defect.
    tolerance_nm = max(
        _arc_tolerance_nm(coordinate_error_pm), _SAVED_PROFILE_ARC_ERROR_NM
    )
    agrees = _radii_agree(
        start_x, start_y, end_x, end_y, tolerance_nm
    ) and _sweep_agrees(
        start_x,
        start_y,
        end_x,
        end_y,
        sweep_degrees_e12=segment.sweep_degrees_e12,
        clockwise=segment.clockwise,
        tolerance_nm=tolerance_nm,
    )
    return not agrees


def _arc_tolerance_nm(coordinate_error_pm: int) -> Decimal:
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        return Decimal(4 * coordinate_error_pm) * _SQRT_TWO_LOWER / Decimal(1_000)


def _radii_agree(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    tolerance_nm: Decimal,
) -> bool:
    start_squared = start_x * start_x + start_y * start_y
    end_squared = end_x * end_x + end_y * end_y
    if start_squared == end_squared:
        return True
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        difference = abs(Decimal(start_squared).sqrt() - Decimal(end_squared).sqrt())
    return difference + _NUMERIC_ERROR_NM <= tolerance_nm


def _sweep_agrees(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    *,
    sweep_degrees_e12: int,
    clockwise: bool,
    tolerance_nm: Decimal,
) -> bool:
    signed_sweep = -sweep_degrees_e12 if clockwise else sweep_degrees_e12
    if signed_sweep % _RIGHT_ANGLE_E12 == 0:
        expected_x, expected_y = _rotate_cardinal(start_x, start_y, signed_sweep)
        return _integer_distance_within(
            end_x - expected_x,
            end_y - expected_y,
            tolerance_nm,
        )
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        sine, cosine = _decimal_sine_cosine(signed_sweep)
        expected_x = Decimal(start_x) * cosine - Decimal(start_y) * sine
        expected_y = Decimal(start_x) * sine + Decimal(start_y) * cosine
        residual = (
            (Decimal(end_x) - expected_x) ** 2 + (Decimal(end_y) - expected_y) ** 2
        ).sqrt()
    return residual + _NUMERIC_ERROR_NM <= tolerance_nm


def _rotate_cardinal(x_value: int, y_value: int, signed_sweep: int) -> tuple[int, int]:
    quarter_turns = (signed_sweep // _RIGHT_ANGLE_E12) % 4
    rotations = (
        (x_value, y_value),
        (-y_value, x_value),
        (-x_value, -y_value),
        (y_value, -x_value),
    )
    return rotations[quarter_turns]


def _integer_distance_within(
    x_delta: int,
    y_delta: int,
    tolerance_nm: Decimal,
) -> bool:
    squared_distance = x_delta * x_delta + y_delta * y_delta
    if squared_distance == 0:
        return True
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        distance = Decimal(squared_distance).sqrt()
    return distance + _NUMERIC_ERROR_NM <= tolerance_nm


@lru_cache(maxsize=4_096)
def _decimal_sine_cosine(signed_sweep: int) -> tuple[Decimal, Decimal]:
    normalized = signed_sweep % _FULL_ANGLE_E12
    quadrant, remainder = divmod(normalized, _RIGHT_ANGLE_E12)
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        radians = Decimal(remainder) * _PI / Decimal(180 * _ANGLE_SCALE)
        sine, cosine = _taylor_sine_cosine(radians)
        variants = (
            (sine, cosine),
            (cosine, -sine),
            (-sine, -cosine),
            (-cosine, sine),
        )
        return variants[quadrant]


def _taylor_sine_cosine(radians: Decimal) -> tuple[Decimal, Decimal]:
    squared = radians * radians
    sine_term = radians
    cosine_term = Decimal(1)
    sine = sine_term
    cosine = cosine_term
    index = 1
    while True:
        sine_term *= -squared / Decimal((2 * index) * (2 * index + 1))
        cosine_term *= -squared / Decimal((2 * index - 1) * (2 * index))
        sine += sine_term
        cosine += cosine_term
        if max(abs(sine_term), abs(cosine_term)) < _TRIG_SERIES_EPSILON:
            return sine, cosine
        index += 1


__all__ = (
    "PcbMaterializationError",
    "encloses_no_area",
    "validate_resolved_profile_vertices",
)
