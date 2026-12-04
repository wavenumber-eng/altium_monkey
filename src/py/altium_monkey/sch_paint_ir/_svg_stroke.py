"""Exact SVG lowering for Paint IR strokes that SVG cannot express directly."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from struct import pack
from typing import Literal, cast

import rfc8785

from ._errors import SchPaintRenderError

type Point = tuple[float, float]
type Rect = tuple[float, float, float, float]
type Cap = Literal["flat", "square", "round", "triangle"]

_UNCAPPED = (1 << 63) - 1
_MAX_STEPS = _UNCAPPED
_MAX_INTERVALS = _UNCAPPED
_MAX_FRAGMENTS = _UNCAPPED
_MAX_CHARACTERS = _UNCAPPED
_MAX_ARC_INTERVALS = _UNCAPPED
_MAX_NATIVE_DASH_REPEATS = _UNCAPPED
_MAX_NATIVE_GRID_DASH_REPEATS = _UNCAPPED
_MAX_ARC_LENGTH_CACHE_ENTRIES = 4096
_GAUSS_NODES = (
    -0.9894009349916499,
    -0.9445750230732326,
    -0.8656312023878318,
    -0.755404408355003,
    -0.6178762444026438,
    -0.45801677765722737,
    -0.2816035507792589,
    -0.09501250983763744,
    0.09501250983763744,
    0.2816035507792589,
    0.45801677765722737,
    0.6178762444026438,
    0.755404408355003,
    0.8656312023878318,
    0.9445750230732326,
    0.9894009349916499,
)
_GAUSS_WEIGHTS = (
    0.027152459411754096,
    0.06225352393864789,
    0.09515851168249278,
    0.12462897125553388,
    0.14959598881657673,
    0.16915651939500254,
    0.18260341504492358,
    0.1894506104550685,
    0.1894506104550685,
    0.18260341504492358,
    0.16915651939500254,
    0.14959598881657673,
    0.12462897125553388,
    0.09515851168249278,
    0.06225352393864789,
    0.027152459411754096,
)


@dataclass(frozen=True, slots=True)
class _Segment:
    kind: Literal["line", "arc"]
    start: Point
    end: Point
    length: float
    center: Point = (0.0, 0.0)
    radius: Point = (0.0, 0.0)
    start_degree: float = 0.0
    sweep_degree: float = 0.0


@dataclass(frozen=True, slots=True)
class _Route:
    segments: tuple[_Segment, ...]
    closed: bool

    @property
    def length(self) -> float:
        return sum(segment.length for segment in self.segments)


@dataclass(slots=True)
class SvgStrokeBudget:
    """Document-wide SVG stroke work and output ceiling."""

    steps: int = 0
    intervals: int = 0
    fragments: int = 0
    characters: int = 0
    arc_intervals: int = 0
    native_dash_repeats: int = 0
    native_grid_dash_repeats: int = 0
    rendering_editor_grid: bool = False
    _arc_lengths: dict[bytes, float] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def charge_step(self) -> None:
        self.steps += 1
        self._check(self.steps, _MAX_STEPS)

    def charge_interval(self) -> None:
        self.intervals += 1
        self._check(self.intervals, _MAX_INTERVALS)

    def charge_fragments(self, count: int) -> None:
        self.fragments += count
        self._check(self.fragments, _MAX_FRAGMENTS)

    def charge_characters(self, count: int) -> None:
        self.characters += count
        self._check(self.characters, _MAX_CHARACTERS)

    def charge_arc_interval(self) -> None:
        self.arc_intervals += 1
        self._check(self.arc_intervals, _MAX_ARC_INTERVALS)

    def charge_native_dash_repeats(self, count: int) -> None:
        if self.rendering_editor_grid:
            self.native_grid_dash_repeats += count
            self._check(self.native_grid_dash_repeats, _MAX_NATIVE_GRID_DASH_REPEATS)
            return
        self.native_dash_repeats += count
        self._check(self.native_dash_repeats, _MAX_NATIVE_DASH_REPEATS)

    @staticmethod
    def _check(value: int, limit: int) -> None:
        if value > limit:
            raise SchPaintRenderError("render", "stroke_expansion_limit")


def stroke_lines(
    points: Sequence[Point],
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    route = _line_route(points, closed=False)
    return _render_routes((route,), stroke, transform, budget)


def stroke_arc(
    center: Point,
    width: float,
    height: float,
    start: float,
    sweep: float,
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    radius_x = _derived_radius(width)
    radius_y = _derived_radius(height)
    route = _Route(
        (_arc_segment(center, radius_x, radius_y, start, sweep, budget),), False
    )
    return _render_routes((route,), stroke, transform, budget)


def stroke_ellipse(
    center: Point,
    width: float,
    height: float,
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    radius_x = _derived_radius(width)
    radius_y = _derived_radius(height)
    segments = tuple(
        _arc_segment(center, radius_x, radius_y, angle, 90.0, budget)
        for angle in (0.0, 90.0, 180.0, 270.0)
    )
    route = _Route(segments, True)
    if (
        radius_x > 0.0
        and radius_y > 0.0
        and cast(float, stroke["realized_width_mil"]) > 0.0
        and _native_equivalent(stroke, (route,))
    ):
        _charge_native_dash(route.length, stroke, budget)
        rendered = _native_ellipse(center, radius_x, radius_y, stroke, transform)
        budget.charge_characters(len(rendered))
        return rendered
    return _render_routes((route,), stroke, transform, budget)


def _native_ellipse(
    center: Point,
    radius_x: float,
    radius_y: float,
    stroke: Mapping[str, object],
    transform: str,
) -> str:
    color, opacity = _color(cast(str, stroke["color"]))
    alpha = "" if opacity == "1" else f' stroke-opacity="{opacity}"'
    width = cast(float, stroke["realized_width_mil"])
    values = cast(tuple[float, ...], stroke["dash_values"])
    cap = cast(Cap, stroke["dash_cap"] if values else stroke["start_cap"])
    cap_name = _svg_cap(cap)
    cap_attr = "" if cap_name == "round" else f' stroke-linecap="{cap_name}"'
    dash = (
        f' stroke-dasharray="{" ".join(_display_number(value * width) for value in values)}"'
        f' stroke-dashoffset="{_display_number(cast(float, stroke["dash_offset"]) * width)}"'
        if values
        else ""
    )
    return (
        f'<ellipse cx="{_display_number(center[0])}" cy="{_display_number(center[1])}"'
        f' rx="{_display_number(radius_x)}" ry="{_display_number(radius_y)}"'
        f' stroke="{color}"{alpha}{_stroke_width_attribute(stroke)}'
        f"{cap_attr}{dash}{transform}/>"
    )


def stroke_polygons(
    figures: Sequence[Sequence[Point]],
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    routes = tuple(_line_route(figure, closed=True) for figure in figures)
    return _render_routes(routes, stroke, transform, budget)


def stroke_rounded_rectangle(
    rect: Rect,
    radius_x: float,
    radius_y: float,
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    left, bottom, right, top = rect
    if (
        (
            not stroke["dash_values"]
            or (
                stroke["dash_cap"] != "triangle"
                and 0.0 not in cast(tuple[float, ...], stroke["dash_values"])
            )
        )
        and cast(float, stroke["realized_width_mil"]) > 0.0
        and 0.0 <= radius_x <= (right - left) / 2.0
        and 0.0 <= radius_y <= (top - bottom) / 2.0
    ):
        _charge_native_dash(2.0 * ((right - left) + (top - bottom)), stroke, budget)
        rendered = _native_rectangle(rect, radius_x, radius_y, stroke, transform)
        budget.charge_characters(len(rendered))
        return rendered
    if radius_x == 0.0 or radius_y == 0.0:
        return stroke_polygons(
            (((left, bottom), (right, bottom), (right, top), (left, top)),),
            stroke,
            transform,
            budget,
        )
    segments = (
        _line_segment((left + radius_x, bottom), (right - radius_x, bottom)),
        _arc_segment(
            (right - radius_x, bottom + radius_y),
            radius_x,
            radius_y,
            -90.0,
            90.0,
            budget,
        ),
        _line_segment((right, bottom + radius_y), (right, top - radius_y)),
        _arc_segment(
            (right - radius_x, top - radius_y), radius_x, radius_y, 0.0, 90.0, budget
        ),
        _line_segment((right - radius_x, top), (left + radius_x, top)),
        _arc_segment(
            (left + radius_x, top - radius_y), radius_x, radius_y, 90.0, 90.0, budget
        ),
        _line_segment((left, top - radius_y), (left, bottom + radius_y)),
        _arc_segment(
            (left + radius_x, bottom + radius_y),
            radius_x,
            radius_y,
            180.0,
            90.0,
            budget,
        ),
    )
    # A maximum-radius rounded rectangle has collapsed straight sides.
    drawable = tuple(segment for segment in segments if segment.length > 0.0)
    return _render_routes((_Route(drawable, True),), stroke, transform, budget)


def _native_rectangle(
    rect: Rect,
    radius_x: float,
    radius_y: float,
    stroke: Mapping[str, object],
    transform: str,
) -> str:
    left, bottom, right, top = rect
    color, opacity = _color(cast(str, stroke["color"]))
    alpha = "" if opacity == "1" else f' stroke-opacity="{opacity}"'
    join = _rectangle_join(cast(str, stroke["line_join"]), radius_x, radius_y)
    join_attr = "" if join == "round" else f' stroke-linejoin="{join}"'
    miter = (
        f' stroke-miterlimit="{_number(cast(float, stroke["miter_limit"]))}"'
        if join in {"miter", "miter-clip"}
        else ""
    )
    values = cast(tuple[float, ...], stroke["dash_values"])
    cap = stroke["dash_cap"] if values else stroke["start_cap"]
    cap_name = _svg_cap(cast(Cap, cap))
    cap_attr = "" if cap_name == "round" else f' stroke-linecap="{cap_name}"'
    width = cast(float, stroke["realized_width_mil"])
    dash = (
        f' stroke-dasharray="{" ".join(_display_number(value * width) for value in values)}"'
        f' stroke-dashoffset="{_display_number(cast(float, stroke["dash_offset"]) * width)}"'
        if values
        else ""
    )
    radius = (
        f' rx="{_display_number(radius_x)}" ry="{_display_number(radius_y)}"'
        if radius_x > 0.0 and radius_y > 0.0
        else ""
    )
    return (
        f'<rect x="{_display_number(left)}" y="{_display_number(bottom)}"'
        f' width="{_display_number(right - left)}"'
        f' height="{_display_number(top - bottom)}"{radius}'
        f' stroke="{color}"{alpha}'
        f"{_stroke_width_attribute(stroke)}"
        f"{cap_attr}{join_attr}{miter}{dash}{transform}/>"
    )


def _render_routes(
    routes: Sequence[_Route],
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    width = cast(float, stroke["realized_width_mil"])
    useful = tuple(route for route in routes if route.length > 0.0)
    if width == 0.0 or not useful:
        return None
    if _native_equivalent(stroke, useful):
        return _render_native_routes(useful, stroke, transform, budget)
    return _render_explicit_routes(useful, stroke, transform, budget)


def _render_native_routes(
    routes: Sequence[_Route],
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str:
    for route in routes:
        _charge_native_dash(route.length, stroke, budget)
    rendered = _native_stroke(routes, stroke, transform)
    budget.charge_characters(len(rendered))
    return rendered


def _render_explicit_routes(
    routes: Sequence[_Route],
    stroke: Mapping[str, object],
    transform: str,
    budget: SvgStrokeBudget,
) -> str | None:
    fragments: list[str] = []
    for route in routes:
        intervals = _painted_intervals(
            route.length, stroke, budget, closed=route.closed
        )
        curved = any(segment.kind == "arc" for segment in route.segments)
        for interval in intervals:
            budget.charge_fragments(3)
            if curved:
                budget.charge_arc_interval()
            rendered = _lower_interval(route, interval, stroke)
            budget.charge_characters(len(rendered))
            fragments.append(rendered)
    if not fragments:
        return None
    return f"<g{transform}>{''.join(fragments)}</g>"


def _charge_native_dash(
    length: float, stroke: Mapping[str, object], budget: SvgStrokeBudget
) -> None:
    values = _scaled_pattern(stroke)
    if not values:
        return
    pattern = sum(values)
    _scaled_phase(stroke)
    ratio = length / pattern if length > 0.0 else 0.0
    if not math.isfinite(ratio):
        raise SchPaintRenderError("render", "stroke_expansion_limit")
    active_limit = (
        _MAX_NATIVE_GRID_DASH_REPEATS
        if budget.rendering_editor_grid
        else _MAX_NATIVE_DASH_REPEATS
    )
    if active_limit == _UNCAPPED:
        return
    repeats = math.ceil(ratio)
    budget.charge_native_dash_repeats(repeats)


def _native_equivalent(stroke: Mapping[str, object], routes: Sequence[_Route]) -> bool:
    start = stroke["start_cap"]
    end = stroke["end_cap"]
    dash = stroke["dash_cap"]
    values = cast(tuple[float, ...], stroke["dash_values"])
    # Inkscape drops zero-length dashes even with round caps; explicit caps
    # preserve managed dotted strokes across SVG rasterizers.
    if 0.0 in values:
        return False
    if any(route.closed for route in routes):
        return not values or dash != "triangle"
    expected = dash if values else start
    return start == end == expected and expected != "triangle"


def _native_stroke(
    routes: Sequence[_Route], stroke: Mapping[str, object], transform: str
) -> str:
    values = cast(tuple[float, ...], stroke["dash_values"])
    cap = cast(Cap, stroke["dash_cap"] if values else stroke["start_cap"])
    simple = _native_simple_stroke(routes, stroke, cap, transform)
    if simple is not None:
        return simple
    path = " ".join(_complete_path(route) for route in routes)
    return f'<path d="{path}"{_stroke_attributes(stroke, cap)}{transform}/>'


def _native_simple_stroke(
    routes: Sequence[_Route],
    stroke: Mapping[str, object],
    cap: Cap,
    transform: str,
) -> str | None:
    if stroke["dash_values"] or len(routes) != 1:
        return None
    route = routes[0]
    if len(route.segments) == 1:
        segment = route.segments[0]
        if not route.closed and segment.kind == "line":
            return _native_line(segment, stroke, cap, transform)
    if (
        route.closed
        and len(route.segments) >= 3
        and all(segment.kind == "line" for segment in route.segments)
    ):
        return _native_polygon(route, stroke, transform)
    return None


def _native_line(
    segment: _Segment, stroke: Mapping[str, object], cap: Cap, transform: str
) -> str:
    color, opacity = _color(cast(str, stroke["color"]))
    alpha = "" if opacity == "1" else f' stroke-opacity="{opacity}"'
    cap_name = _svg_cap(cap)
    cap_attr = "" if cap_name == "round" else f' stroke-linecap="{cap_name}"'
    x1, y1 = segment.start
    x2, y2 = segment.end
    return (
        f'<line x1="{_display_number(x1)}" y1="{_display_number(y1)}"'
        f' x2="{_display_number(x2)}" y2="{_display_number(y2)}"'
        f' stroke="{color}"{alpha}'
        f"{_stroke_width_attribute(stroke)}"
        f"{cap_attr}{transform}/>"
    )


def _native_polygon(route: _Route, stroke: Mapping[str, object], transform: str) -> str:
    points = " ".join(_display_point(segment.start) for segment in route.segments)
    color, opacity = _color(cast(str, stroke["color"]))
    alpha = "" if opacity == "1" else f' stroke-opacity="{opacity}"'
    join = _svg_join(cast(str, stroke["line_join"]))
    join_attr = "" if join == "round" else f' stroke-linejoin="{join}"'
    miter = (
        f' stroke-miterlimit="{_number(cast(float, stroke["miter_limit"]))}"'
        if join in {"miter", "miter-clip"}
        else ""
    )
    return (
        f'<polygon points="{points}" stroke="{color}"{alpha}'
        f"{_stroke_width_attribute(stroke)}"
        f"{join_attr}{miter}{transform}/>"
    )


def _display_point(value: Point) -> str:
    return f"{_display_number(value[0])},{_display_number(value[1])}"


def _display_number(value: float) -> str:
    if not math.isfinite(value):
        raise SchPaintRenderError("render", "nonfinite_derived_value")
    if value == 0.0:
        return "0"
    if (
        type(value) is int
        and abs(value) < 1_000_000_000.0
        or type(value) is float
        and abs(value) < 1_000_000_000.0
        and value.is_integer()
    ):
        return str(int(value))
    if abs(value) >= 1.0:
        nearest_half = round(value * 2.0) / 2.0
        if abs(value - nearest_half) <= 0.001:
            value = nearest_half
    if 0.00005 <= abs(value) < 1_000_000_000.0:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return _number(value)


def _complete_path(route: _Route) -> str:
    compact = all(
        segment.start == segment.end
        or _display_point(segment.start) != _display_point(segment.end)
        for segment in route.segments
    )
    point = _display_point if compact else _point
    result = [f"M {point(route.segments[0].start)}"]
    result.extend(
        _segment_range_command(segment, 0.0, 1.0, compact=compact)
        for segment in route.segments
    )
    if route.closed:
        result.append("Z")
    return " ".join(result)


def _painted_intervals(
    length: float,
    stroke: Mapping[str, object],
    budget: SvgStrokeBudget,
    *,
    closed: bool,
) -> tuple[tuple[float, float, Cap, Cap], ...]:
    values = _scaled_pattern(stroke)
    if not values:
        budget.charge_interval()
        return (_solid_interval(length, stroke, closed=closed),)
    pattern = sum(values)
    phase = _scaled_phase(stroke) % pattern
    index, consumed = _phase_entry(values, phase)
    result = _walk_dash_pattern(length, values, index, consumed, stroke, budget)
    return _apply_endpoint_caps(result, length, stroke, closed=closed)


def _scaled_pattern(stroke: Mapping[str, object]) -> tuple[float, ...]:
    width = cast(float, stroke["realized_width_mil"])
    values = tuple(
        value * width for value in cast(tuple[float, ...], stroke["dash_values"])
    )
    if values and (
        not all(math.isfinite(value) for value in values) or sum(values) <= 0.0
    ):
        raise SchPaintRenderError("render", "unrepresentable_derived_dash")
    return values


def _scaled_phase(stroke: Mapping[str, object]) -> float:
    phase = cast(float, stroke["dash_offset"]) * cast(
        float, stroke["realized_width_mil"]
    )
    if not math.isfinite(phase):
        raise SchPaintRenderError("render", "unrepresentable_derived_dash")
    return phase


def _solid_interval(
    length: float, stroke: Mapping[str, object], *, closed: bool
) -> tuple[float, float, Cap, Cap]:
    cap = cast(Cap, stroke["dash_cap"])
    start_cap = cap if closed else cast(Cap, stroke["start_cap"])
    end_cap = cap if closed else cast(Cap, stroke["end_cap"])
    return 0.0, length, start_cap, end_cap


def _walk_dash_pattern(
    length: float,
    values: tuple[float, ...],
    index: int,
    consumed: float,
    stroke: Mapping[str, object],
    budget: SvgStrokeBudget,
) -> list[tuple[float, float, Cap, Cap]]:
    position = 0.0
    result: list[tuple[float, float, Cap, Cap]] = []
    while position < length or values[index] == 0.0:
        budget.charge_step()
        remaining = values[index] - consumed
        end = min(length, position + remaining)
        if index % 2 == 0:
            budget.charge_interval()
            result.append(
                (
                    position,
                    end,
                    cast(Cap, stroke["dash_cap"]),
                    cast(Cap, stroke["dash_cap"]),
                )
            )
        position = end
        consumed = 0.0
        index = (index + 1) % len(values)
        if remaining > 0.0 and end == length:
            break
    return result


def _apply_endpoint_caps(
    result: list[tuple[float, float, Cap, Cap]],
    length: float,
    stroke: Mapping[str, object],
    *,
    closed: bool,
) -> tuple[tuple[float, float, Cap, Cap], ...]:
    if not closed and result and result[0][0] == 0.0:
        first = result[0]
        result[0] = (first[0], first[1], cast(Cap, stroke["start_cap"]), first[3])
    if not closed and result and result[-1][1] == length:
        last = result[-1]
        result[-1] = (last[0], last[1], last[2], cast(Cap, stroke["end_cap"]))
    return tuple(result)


def _phase_entry(values: tuple[float, ...], phase: float) -> tuple[int, float]:
    cursor = 0.0
    for index, value in enumerate(values):
        if value == 0.0 and index % 2 == 0 and phase == cursor:
            return index, 0.0
        if phase < cursor + value:
            return index, phase - cursor
        cursor += value
    return 0, 0.0


def _lower_interval(
    route: _Route,
    interval: tuple[float, float, Cap, Cap],
    stroke: Mapping[str, object],
) -> str:
    start, end, start_cap, end_cap = interval
    start_point, start_tangent = _sample(route, start, prefer_next=True)
    end_point, end_tangent = _sample(route, end, prefer_next=False)
    if start == end and start_cap == end_cap == "round":
        # Native zero-length round dashes disappear in Inkscape. Hairline dots
        # need more coverage to survive rasterization at the review threshold.
        cap_fraction = (
            0.75 if cast(float, stroke["transformed_width_mil"]) == 0.0 else 0.5
        )
        radius = cast(float, stroke["realized_width_mil"]) * cap_fraction
        return (
            f'<circle cx="{_number(start_point[0])}" cy="{_number(start_point[1])}"'
            f' r="{_number(radius)}"{_fill_attributes(stroke)}/>'
        )
    result = []
    if end > start:
        path = _path_between(route, start, end)
        result.append(
            f'<path d="{path}" fill="none"{_stroke_attributes(stroke, "flat", dashed=False)}/>'
        )
    result.append(_cap(start_point, _negate(start_tangent), start_cap, stroke))
    result.append(_cap(end_point, end_tangent, end_cap, stroke))
    return "".join(result)


def _path_between(route: _Route, start: float, end: float) -> str:
    point, _tangent = _sample(route, start, prefer_next=True)
    result = [f"M {_point(point)}"]
    cursor = 0.0
    for segment in route.segments:
        segment_end = cursor + segment.length
        overlap_start = max(start, cursor)
        overlap_end = min(end, segment_end)
        if overlap_end > overlap_start:
            fraction = (overlap_end - cursor) / segment.length
            start_fraction = (overlap_start - cursor) / segment.length
            result.append(_segment_range_command(segment, start_fraction, fraction))
        cursor = segment_end
        if cursor >= end:
            break
    return " ".join(result)


def _sample(
    route: _Route, distance: float, *, prefer_next: bool
) -> tuple[Point, Point]:
    cursor = 0.0
    for index, segment in enumerate(route.segments):
        end = cursor + segment.length
        if distance < end or (distance == end and not prefer_next):
            return _segment_sample(segment, (distance - cursor) / segment.length)
        if distance == end and prefer_next and index + 1 < len(route.segments):
            return _segment_sample(route.segments[index + 1], 0.0)
        cursor = end
    return _segment_sample(route.segments[-1], 1.0)


def _segment_sample(segment: _Segment, length_fraction: float) -> tuple[Point, Point]:
    if segment.kind == "line":
        fraction = min(1.0, max(0.0, length_fraction))
        point = _mix(segment.start, segment.end, fraction)
        return point, _unit(_subtract(segment.end, segment.start))
    parameter = _arc_parameter(segment, length_fraction)
    angle = segment.start_degree + segment.sweep_degree * parameter
    radians = math.radians(angle)
    rx, ry = segment.radius
    direction = 1.0 if segment.sweep_degree > 0.0 else -1.0
    point = (
        segment.center[0] + rx * math.cos(radians),
        segment.center[1] + ry * math.sin(radians),
    )
    tangent = _unit(
        (-rx * math.sin(radians) * direction, ry * math.cos(radians) * direction)
    )
    return point, tangent


def _arc_parameter(segment: _Segment, length_fraction: float) -> float:
    if length_fraction <= 0.0:
        return 0.0
    if length_fraction >= 1.0:
        return 1.0
    target = min(1.0, max(0.0, length_fraction)) * segment.length
    low, high = 0.0, 1.0
    for _iteration in range(44):
        middle = (low + high) / 2.0
        if (
            _arc_length(
                segment.radius,
                segment.start_degree,
                segment.sweep_degree * middle,
            )
            < target
        ):
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


def _segment_range_command(
    segment: _Segment,
    start_fraction: float,
    end_fraction: float,
    *,
    compact: bool = False,
) -> str:
    point, _tangent = _segment_sample(segment, end_fraction)
    number = _display_number if compact else _number
    point_text = _display_point(point) if compact else _point(point)
    if segment.kind == "line":
        return f"L {point_text}"
    start_parameter = _arc_parameter(segment, start_fraction)
    end_parameter = _arc_parameter(segment, end_fraction)
    sweep = segment.sweep_degree * (end_parameter - start_parameter)
    return (
        f"A {number(segment.radius[0])} {number(segment.radius[1])} 0 "
        f"{int(abs(sweep) > 180.0)} {int(sweep > 0.0)} {point_text}"
    )


def _cap(point: Point, tangent: Point, cap: Cap, stroke: Mapping[str, object]) -> str:
    if cap == "flat":
        return ""
    radius = _derived_radius(cast(float, stroke["realized_width_mil"]))
    fill = _fill_attributes(stroke)
    normal = (-tangent[1], tangent[0])
    if cap == "round":
        first = _add(point, _scale(normal, -radius))
        second = _add(point, _scale(normal, radius))
        path = (
            f"M {_point(first)} A {_number(radius)} {_number(radius)} 0 0 1 "
            f"{_point(second)} L {_point(point)} Z"
        )
        return f'<path d="{path}"{fill}/>'
    if cap == "triangle":
        points = (
            _add(point, _scale(normal, -radius)),
            _add(point, _scale(normal, radius)),
            _add(point, _scale(tangent, radius)),
        )
    else:
        outward = _scale(tangent, radius)
        points = (
            _add(point, _scale(normal, -radius)),
            _add(point, _scale(normal, radius)),
            _add(point, _add(outward, _scale(normal, radius))),
            _add(point, _add(outward, _scale(normal, -radius))),
        )
    return f'<polygon points="{" ".join(_point(item) for item in points)}"{fill}/>'


def _stroke_attributes(
    stroke: Mapping[str, object], cap: Cap, *, dashed: bool = True
) -> str:
    color, opacity = _color(cast(str, stroke["color"]))
    alpha = "" if opacity == "1" else f' stroke-opacity="{opacity}"'
    width = cast(float, stroke["realized_width_mil"])
    dash = ""
    values = cast(tuple[float, ...], stroke["dash_values"])
    if dashed and values:
        dash = (
            f' stroke-dasharray="{" ".join(_number(value * width) for value in values)}"'
            f' stroke-dashoffset="{_number(cast(float, stroke["dash_offset"]) * width)}"'
        )
    return (
        f' stroke="{color}"{alpha}{_stroke_width_attribute(stroke)}'
        f' stroke-linecap="{_svg_cap(cap)}" stroke-linejoin="{_svg_join(cast(str, stroke["line_join"]))}"'
        f' stroke-miterlimit="{_number(cast(float, stroke["miter_limit"]))}"{dash}'
    )


def _stroke_width_attribute(stroke: Mapping[str, object]) -> str:
    return (
        f' stroke-width="{_display_number(cast(float, stroke["realized_width_mil"]))}"'
    )


def _fill_attributes(stroke: Mapping[str, object]) -> str:
    color, opacity = _color(cast(str, stroke["color"]))
    alpha = "" if opacity == "1" else f' fill-opacity="{opacity}"'
    return f' fill="{color}"{alpha} stroke="none"'


def _line_route(points: Sequence[Point], *, closed: bool) -> _Route:
    pairs = zip(
        points, (*points[1:], points[0]) if closed else points[1:], strict=False
    )
    return _Route(
        tuple(_line_segment(start, end) for start, end in pairs if start != end), closed
    )


def _line_segment(start: Point, end: Point) -> _Segment:
    return _Segment("line", start, end, math.dist(start, end))


def _arc_segment(
    center: Point,
    rx: float,
    ry: float,
    start: float,
    sweep: float,
    budget: SvgStrokeBudget | None = None,
) -> _Segment:
    start_point = _ellipse_point(center, rx, ry, start)
    end_point = _ellipse_point(center, rx, ry, start + sweep)
    return _Segment(
        "arc",
        start_point,
        end_point,
        _request_arc_length((rx, ry), start, sweep, budget),
        center,
        (rx, ry),
        start,
        sweep,
    )


def _request_arc_length(
    radius: Point,
    start_degree: float,
    sweep_degree: float,
    budget: SvgStrokeBudget | None,
) -> float:
    # The fresh render budget owns exact quadrature results; signed zeros and
    # distinct angle representations must retain their original float bits.
    if type(budget) is not SvgStrokeBudget or not all(
        type(value) is float for value in (*radius, start_degree, sweep_degree)
    ):
        return _arc_length(radius, start_degree, sweep_degree)
    if not all(math.isfinite(value) for value in (*radius, start_degree, sweep_degree)):
        return _arc_length(radius, start_degree, sweep_degree)
    key = pack(">4d", *radius, start_degree, sweep_degree)
    cached = budget._arc_lengths.get(key)
    if cached is not None:
        return cached
    length = _arc_length(radius, start_degree, sweep_degree)
    if (
        math.isfinite(length)
        and len(budget._arc_lengths) < _MAX_ARC_LENGTH_CACHE_ENTRIES
    ):
        budget._arc_lengths[key] = length
    return length


def _arc_length(radius: Point, start_degree: float, sweep_degree: float) -> float:
    extent = abs(math.radians(sweep_degree))
    if extent == 0.0:
        return 0.0
    pieces = max(1, math.ceil(extent / (math.pi / 8.0)))
    start = math.radians(start_degree)
    direction = 1.0 if sweep_degree > 0.0 else -1.0
    return sum(
        _gauss_arc_piece(
            radius,
            start + direction * extent * index / pieces,
            start + direction * extent * (index + 1) / pieces,
        )
        for index in range(pieces)
    )


def _gauss_arc_piece(radius: Point, start: float, end: float) -> float:
    midpoint = (start + end) / 2.0
    half = abs(end - start) / 2.0
    direction = 1.0 if end >= start else -1.0
    rx, ry = radius
    return half * sum(
        weight
        * math.hypot(
            rx * math.sin(midpoint + direction * half * node),
            ry * math.cos(midpoint + direction * half * node),
        )
        for node, weight in zip(_GAUSS_NODES, _GAUSS_WEIGHTS, strict=True)
    )


def _ellipse_point(center: Point, rx: float, ry: float, angle: float) -> Point:
    radians = math.radians(angle)
    return center[0] + rx * math.cos(radians), center[1] + ry * math.sin(radians)


def _svg_cap(cap: Cap) -> str:
    return {"flat": "butt", "square": "square", "round": "round", "triangle": "butt"}[
        cap
    ]


def _svg_join(join: str) -> str:
    return {
        "miter": "miter-clip",
        "miter_or_bevel": "miter",
        "bevel": "bevel",
        "round": "round",
    }[join]


def _rectangle_join(join: str, radius_x: float, radius_y: float) -> str:
    result = _svg_join(join)
    if radius_x == 0.0 and radius_y == 0.0 and result == "miter-clip":
        # SVG viewers vary on miter-clip support; right-angle rectangles
        # have the same sharp corners with the widely supported miter join.
        return "miter"
    return result


def _color(value: str) -> tuple[str, str]:
    return value[:7], _number(int(value[7:9], 16) / 255.0)


def _number(value: float) -> str:
    if not math.isfinite(value):
        raise SchPaintRenderError("render", "nonfinite_derived_value")
    # codec: RFC 8785 number text is ASCII
    return rfc8785.dumps(float(value)).decode("ascii")


def _derived_radius(value: float) -> float:
    radius = value / 2.0
    if radius == 0.0 or not math.isfinite(radius):
        raise SchPaintRenderError("render", "unrepresentable_derived_radius")
    return radius


def _point(value: Point) -> str:
    return f"{_number(value[0])},{_number(value[1])}"


def _mix(first: Point, second: Point, fraction: float) -> Point:
    return first[0] + (second[0] - first[0]) * fraction, first[1] + (
        second[1] - first[1]
    ) * fraction


def _subtract(first: Point, second: Point) -> Point:
    return first[0] - second[0], first[1] - second[1]


def _add(first: Point, second: Point) -> Point:
    return first[0] + second[0], first[1] + second[1]


def _scale(point: Point, factor: float) -> Point:
    return point[0] * factor, point[1] * factor


def _negate(point: Point) -> Point:
    return -point[0], -point[1]


def _unit(point: Point) -> Point:
    length = math.hypot(*point)
    return point[0] / length, point[1] / length


__all__ = (
    "SvgStrokeBudget",
    "stroke_arc",
    "stroke_ellipse",
    "stroke_lines",
    "stroke_polygons",
    "stroke_rounded_rectangle",
)
