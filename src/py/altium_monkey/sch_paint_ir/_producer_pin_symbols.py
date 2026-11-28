"""Managed native geometry and deferred groups for ordinary pin symbols."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import cast

from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_sch_enums import IeeeSymbol, PinElectrical, Rotation90
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from . import generated as dto
from ._errors import SchPaintRenderError
from ._font_metrics import _f32
from ._producer import SOURCE_ORIGIN_MIL, STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_pin_text import _rotate

type _Point = tuple[float, float]
type _NativeBounds = tuple[int, int, int, int]
type _StoredBounds = tuple[float, float, float, float]

_ZOOM = _f32(64.0 / 100_000.0)
_NATIVE_ORIGIN = 100_000_000.0


@dataclass(frozen=True, slots=True)
class _Lines:
    points: tuple[_Point, ...]


@dataclass(frozen=True, slots=True)
class _Polygon:
    points: tuple[_Point, ...]
    fill: bool


@dataclass(frozen=True, slots=True)
class _Arc:
    center: _Point
    size: _Point
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class _Circle:
    center: _Point
    radius: float


type _Primitive = _Lines | _Polygon | _Arc | _Circle
type _DrawMetadata = (
    dto.DrawLines | dto.DrawPolygons | dto.DrawArc | dto.DrawRoundedRectangle
)


@dataclass(frozen=True, slots=True)
class PinSymbols:
    """Resolved parent items and deferred child items with native name bounds."""

    inner: tuple[_Primitive, ...]
    outer: tuple[_Primitive, ...]
    pen: dto.Stroke
    brush: dto.SolidBrush
    inner_bounds: _NativeBounds | None

    def check_parent_output(self, builder: SceneBuilder, stem: dto.Stroke) -> None:
        """Check the stem and resolved outer glyphs in their parent source."""
        commands, points, _ = _symbol_packet(self.outer, self.pen, self.brush)
        body = dto.DrawLines(points_mil=[], stroke=stem, source=None, extensions={})
        builder.check_draw_packet(
            (body, *commands), point_count=2 + points, has_bounds=True
        )

    def emit_outer(self, builder: SceneBuilder) -> None:
        for primitive in self.outer:
            _emit(builder, primitive, self.pen, self.brush)

    def emit_inner(self, builder: SceneBuilder) -> None:
        if not self.inner:
            return
        builder.begin("source")
        # The native inner group is source-free; charge its actual metadata
        # after admission, rather than borrowing the parent pin SourceLink.
        commands, points, has_bounds = _symbol_packet(self.inner, self.pen, self.brush)
        builder.check_draw_packet(commands, point_count=points, has_bounds=has_bounds)
        for primitive in self.inner:
            _emit(builder, primitive, self.pen, self.brush)
        builder.end()


def _symbol_packet(
    primitives: tuple[_Primitive, ...], pen: dto.Stroke, brush: dto.SolidBrush
) -> tuple[tuple[_DrawMetadata, ...], int, bool]:
    commands: list[_DrawMetadata] = []
    point_count = 0
    has_bounds = False
    for primitive in primitives:
        command, points, bound = _primitive_metadata(primitive, pen, brush)
        commands.append(command)
        point_count += points
        has_bounds = has_bounds or bound
    return tuple(commands), point_count, has_bounds


def _primitive_metadata(
    primitive: _Primitive, pen: dto.Stroke, brush: dto.SolidBrush
) -> tuple[_DrawMetadata, int, bool]:
    if isinstance(primitive, _Lines):
        return (
            dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),
            len(primitive.points),
            bool(primitive.points),
        )
    if isinstance(primitive, _Polygon):
        paint = (
            dto.PolygonFillPaint(brush=brush, fill_rule="alternate")
            if primitive.fill
            else dto.StrokePaint(stroke=pen)
        )
        return (
            dto.DrawPolygons(figures_mil=[], paint=paint, source=None, extensions={}),
            len(primitive.points),
            bool(primitive.points),
        )
    if isinstance(primitive, _Circle):
        radius = primitive.radius / STORAGE_UNITS_PER_MIL
        return (
            dto.DrawRoundedRectangle(
                rect_mil=[],
                radius_x_mil=radius,
                radius_y_mil=radius,
                paint=dto.FillPaint(brush=brush),
                source=None,
                extensions={},
            ),
            4,
            True,
        )
    return _arc_metadata(primitive, pen)


def _arc_metadata(primitive: _Arc, pen: dto.Stroke) -> tuple[_DrawMetadata, int, bool]:
    sweep = -(primitive.end - primitive.start)
    while sweep < 0.0:
        sweep += 360.0
    while sweep > 360.0:
        sweep -= 360.0
    return (
        dto.DrawArc(
            center_mil=[],
            width_mil=primitive.size[0] / STORAGE_UNITS_PER_MIL,
            height_mil=primitive.size[1] / STORAGE_UNITS_PER_MIL,
            start_degree=-primitive.start % 360.0,
            sweep_degree=sweep,
            stroke=pen,
            source=None,
            extensions={},
        ),
        1,
        sweep != 0.0,
    )


def resolve_symbols(
    pin: AltiumSchPin,
    context: _PaintSourceContext,
    pen: dto.Stroke,
    brush: dto.SolidBrush,
) -> PinSymbols:
    """Resolve one source pin's inner bounds before its parent text is emitted."""
    outer_symbol = _outer_symbol(pin, context)
    inner = _symbol(pin, cast(IeeeSymbol, pin.symbol_inner_edge))
    inner += _symbol(
        pin,
        cast(IeeeSymbol, pin.symbol_inner),
        shift=pin.symbol_inner_edge != IeeeSymbol.NONE,
    )
    outer = _symbol(pin, cast(IeeeSymbol, pin.symbol_outer_edge))
    outer += _symbol(pin, outer_symbol, shift=pin.symbol_outer_edge == IeeeSymbol.NONE)
    bounds = _native_inner_bounds(pin, inner) if inner else None
    return PinSymbols(inner, outer, pen, brush, bounds)


def _outer_symbol(pin: AltiumSchPin, context: _PaintSourceContext) -> IeeeSymbol:
    if pin.symbol_outer != IeeeSymbol.NONE or not context.show_pin_direction:
        return cast(IeeeSymbol, pin.symbol_outer)
    return {
        PinElectrical.INPUT: IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW,
        PinElectrical.OUTPUT: IeeeSymbol.LEFT_RIGHT_SIGNAL_FLOW,
        PinElectrical.IO: IeeeSymbol.BIDIRECTIONAL_SIGNAL_FLOW,
    }.get(pin.electrical, IeeeSymbol.NONE)


def _symbol(
    pin: AltiumSchPin, symbol: IeeeSymbol, *, shift: bool = False
) -> tuple[_Primitive, ...]:
    if symbol == IeeeSymbol.NONE:
        return ()
    orientation = pin.orientation
    rotation = _symbol_rotation(orientation, symbol)
    location = _symbol_location(pin, symbol, shift)
    mirror = _mirror_axis(orientation, rotation, symbol)
    native = _native_shapes(symbol, rotation)
    return tuple(_realize(item, location, rotation, mirror) for item in native)


def _symbol_rotation(orientation: Rotation90, symbol: IeeeSymbol) -> Rotation90:
    if orientation in (Rotation90.DEG_90, Rotation90.DEG_270):
        return orientation
    if symbol is IeeeSymbol.DOT and orientation is Rotation90.DEG_0:
        return Rotation90.DEG_90
    if (
        symbol in (IeeeSymbol.DIGITAL_SIGNAL_IN, IeeeSymbol.SCHMITT)
        and orientation is Rotation90.DEG_180
    ):
        return orientation
    return Rotation90.DEG_0


def _mirror_axis(
    orientation: Rotation90, rotation: Rotation90, symbol: IeeeSymbol
) -> int:
    mirror = (
        rotation in (Rotation90.DEG_180, Rotation90.DEG_270)
        if symbol is IeeeSymbol.SCHMITT
        else orientation in (Rotation90.DEG_180, Rotation90.DEG_270)
    )
    return (2 if orientation is Rotation90.DEG_270 else 1) if mirror else 0


def _symbol_location(pin: AltiumSchPin, symbol: IeeeSymbol, shift: bool) -> _Point:
    dx, dy = _OFFSETS.get(symbol, (0, 0))
    if symbol in _Y_REFLECTED_OFFSETS and pin.orientation in (
        Rotation90.DEG_180,
        Rotation90.DEG_270,
    ):
        dy = -dy
    if shift:
        dx -= 600_000
    dx, dy = _rotate(dx, dy, pin.orientation)
    return (
        pin.location.x * 100_000 + pin.location.x_frac + dx,
        pin.location.y * 100_000 + pin.location.y_frac + dy,
    )


def _stored_point(
    point: _Point, location: _Point, rotation: Rotation90, mirror: int
) -> _Point:
    x, y = point
    x = -x if mirror == 1 else x
    y = -y if mirror == 2 else y
    x, y = _rotate(x, y, rotation)
    return (
        _f32((location[0] + x) * _ZOOM),
        _f32((_NATIVE_ORIGIN - location[1] - y) * _ZOOM),
    )


def _realize(
    primitive: _Primitive, location: _Point, rotation: Rotation90, mirror: int
) -> _Primitive:
    if isinstance(primitive, (_Lines, _Polygon)):
        points = tuple(
            _stored_point(p, location, rotation, mirror) for p in primitive.points
        )
        return (
            _Lines(points)
            if isinstance(primitive, _Lines)
            else _Polygon(points, primitive.fill)
        )
    center = _stored_point(primitive.center, location, rotation, mirror)
    if isinstance(primitive, _Circle):
        return _Circle(center, _f32(primitive.radius * _ZOOM))
    start, end = _arc_angles(primitive.start, primitive.end, rotation, mirror)
    return _Arc(
        center,
        (_f32(primitive.size[0] * _ZOOM), _f32(primitive.size[1] * _ZOOM)),
        start,
        end,
    )


def _arc_angles(
    start: float, end: float, rotation: Rotation90, mirror: int
) -> tuple[float, float]:
    if abs(end - start - 360.0) > 0.009999999776482582 and mirror:
        start = _normalize_angle(-start + (180.0 if mirror == 1 else 0.0))
        end = _normalize_angle(-end + (180.0 if mirror == 1 else 0.0))
        start, end = end, start
    degrees = int(rotation) * 90.0
    return _f32(-(start + degrees)), _f32(-(end + degrees))


def _normalize_angle(value: float) -> float:
    while value > 360.0:
        value -= 360.0
    while value < 0.0:
        value += 360.0
    return value


def _project(point: _Point) -> _Point:
    return (
        point[0] / STORAGE_UNITS_PER_MIL,
        SOURCE_ORIGIN_MIL - point[1] / STORAGE_UNITS_PER_MIL,
    )


def _emit(
    builder: SceneBuilder, primitive: _Primitive, pen: dto.Stroke, brush: dto.SolidBrush
) -> None:
    if isinstance(primitive, _Lines):
        builder.polyline(tuple(_project(p) for p in primitive.points), pen)
    elif isinstance(primitive, _Polygon):
        paint = (
            dto.PolygonFillPaint(brush=brush, fill_rule="alternate")
            if primitive.fill
            else dto.StrokePaint(stroke=pen)
        )
        builder.polygon(tuple(_project(p) for p in primitive.points), paint)
    elif isinstance(primitive, _Circle):
        x, y = primitive.center
        extent = primitive.radius
        left, top = _project((_f32(x - extent), _f32(y - extent)))
        right, bottom = _project((_f32(x + extent), _f32(y + extent)))
        radius = extent / STORAGE_UNITS_PER_MIL
        builder.rectangle(
            (left, bottom, right, top),
            dto.FillPaint(brush=brush),
            radius_mil=(radius, radius),
        )
    else:
        sweep = -(primitive.end - primitive.start)
        while sweep < 0.0:
            sweep += 360.0
        while sweep > 360.0:
            sweep -= 360.0
        builder.arc(
            _project(primitive.center),
            (
                primitive.size[0] / STORAGE_UNITS_PER_MIL,
                primitive.size[1] / STORAGE_UNITS_PER_MIL,
            ),
            -primitive.start % 360.0,
            sweep,
            pen,
        )


def _native_inner_bounds(
    pin: AltiumSchPin, inner: tuple[_Primitive, ...]
) -> _NativeBounds:
    raw = [_raw_bounds(primitive) for primitive in inner]
    left = int(min(b[0] for b in raw) / _ZOOM)
    right = int(max(b[2] for b in raw) / _ZOOM)
    y1 = int(_NATIVE_ORIGIN - min(b[1] for b in raw) / _ZOOM)
    y2 = int(_NATIVE_ORIGIN - max(b[3] for b in raw) / _ZOOM)
    own = _own_bounds(pin)
    return (
        min(left, own[0]),
        min(y1, y2, own[1]),
        max(right, own[2]),
        max(y1, y2, own[3]),
    )


def _own_bounds(pin: AltiumSchPin) -> _NativeBounds:
    x = pin.location.x * 100_000 + pin.location.x_frac
    y = pin.location.y * 100_000 + pin.location.y_frac
    length = pin.length * 100_000
    if pin.orientation is Rotation90.DEG_0:
        return x - 200_000, y - 300_000, x + length + 200_000, y + 300_000
    if pin.orientation is Rotation90.DEG_90:
        return x - 300_000, y - 200_000, x + 300_000, y + length + 200_000
    if pin.orientation is Rotation90.DEG_180:
        return x - length - 200_000, y - 300_000, x + 200_000, y + 300_000
    return x - 300_000, y - length - 200_000, x + 300_000, y + 200_000


def _raw_bounds(primitive: _Primitive) -> _StoredBounds:
    if isinstance(primitive, (_Lines, _Polygon)):
        return _point_bounds(primitive.points)
    if isinstance(primitive, _Circle):
        x, y = primitive.center
        radius = primitive.radius
        return _f32(x - radius), _f32(y - radius), _f32(x + radius), _f32(y + radius)
    # Managed CalcArcBounds uses its stored full dimensions as these radius
    # operands. Canonical scene ellipse bounds have a different purpose.
    angles = [primitive.start, primitive.end]
    angles.extend(
        a
        for a in (0.0, 90.0, 180.0, 270.0)
        if _between(primitive.start, primitive.end, a)
    )
    return _point_bounds(tuple(_raw_arc_point(primitive, a) for a in angles))


def _point_bounds(points: tuple[_Point, ...]) -> _StoredBounds:
    return (
        min(p[0] for p in points),
        min(p[1] for p in points),
        max(p[0] for p in points),
        max(p[1] for p in points),
    )


def _between(start: float, end: float, angle: float) -> bool:
    start, end, angle = (v % 360.0 for v in (start, end, angle))
    return start <= angle <= end if start < end else angle >= start or angle <= end


def _raw_arc_point(arc: _Arc, angle: float) -> _Point:
    radians = _f32(angle * math.pi / 180.0)
    cosine, sine = _f32(math.cos(radians)), _f32(math.sin(radians))
    x = _f32(cosine / arc.size[0])
    y = _f32(sine / arc.size[1])
    denominator = _f32(_f32(x * x) + _f32(y * y))
    distance = math.sqrt(_f32(1.0 / denominator))
    return _f32(arc.center[0] + distance * cosine), _f32(
        arc.center[1] + distance * sine
    )


def _native_shapes(symbol: IeeeSymbol, rotation: Rotation90) -> tuple[_Primitive, ...]:
    if symbol is IeeeSymbol.DIGITAL_SIGNAL_IN:
        return (
            _DIGITAL_FORWARD
            if rotation in (Rotation90.DEG_0, Rotation90.DEG_90)
            else _DIGITAL_REVERSE
        )
    if symbol is IeeeSymbol.SCHMITT:
        return _SCHMITT[rotation]
    result = _SHAPES.get(symbol)
    if result is None:
        raise SchPaintRenderError("render", "unsupported_direct_pin_symbols")
    return result


_Y_REFLECTED_OFFSETS = frozenset(
    {
        IeeeSymbol.SCHMITT,
        IeeeSymbol.ANALOG_SIGNAL_IN,
        IeeeSymbol.DIGITAL_SIGNAL_IN,
        IeeeSymbol.INTERNAL_PULL_UP,
        IeeeSymbol.INTERNAL_PULL_DOWN,
    }
)
_OFFSETS: dict[IeeeSymbol, _Point] = {
    IeeeSymbol.DOT: (300_000, 0),
    IeeeSymbol.ACTIVE_LOW_OUTPUT: (600_000, 0),
    IeeeSymbol.CLOCK: (-400_000, 0),
    IeeeSymbol.POSTPONED_OUTPUT: (-200_000, 0),
    IeeeSymbol.OPEN_COLLECTOR: (-400_000, 0),
    IeeeSymbol.HIZ: (-400_000, 0),
    IeeeSymbol.OPEN_COLLECTOR_PULL_UP: (-400_000, 0),
    IeeeSymbol.OPEN_EMITTER: (-400_000, 0),
    IeeeSymbol.OPEN_EMITTER_PULL_UP: (-400_000, 0),
    IeeeSymbol.OPEN_CIRCUIT_OUTPUT: (-400_000, 0),
    IeeeSymbol.HIGH_CURRENT: (-400_000, 0),
    IeeeSymbol.PULSE: (-200_000, 0),
    IeeeSymbol.SCHMITT: (-1_800_000, -400_000),
    IeeeSymbol.SHIFT_LEFT: (-800_000, 0),
    IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW: (600_000, 0),
    IeeeSymbol.ANALOG_SIGNAL_IN: (900_000, 400_000),
    IeeeSymbol.DIGITAL_SIGNAL_IN: (900_000, 400_000),
    IeeeSymbol.NOT_LOGIC_CONNECTION: (900_000, 0),
    IeeeSymbol.LEFT_RIGHT_SIGNAL_FLOW: (1_200_000, 0),
    IeeeSymbol.BIDIRECTIONAL_SIGNAL_FLOW: (600_000, 0),
    IeeeSymbol.INTERNAL_PULL_UP: (-600_000, -100_000),
    IeeeSymbol.INTERNAL_PULL_DOWN: (-600_000, -100_000),
}

# Native offsets and primitive chronology are the managed drawing definitions.
# Binary32 realization is applied later, once the source pin transform is known.
_SHAPES: dict[IeeeSymbol, tuple[_Primitive, ...]] = {
    IeeeSymbol.DOT: (
        _Circle((0, 0), 300000),
        _Arc((0, 0), (600000, 600000), 0, 360),
    ),
    IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW: (
        _Polygon(((600000, 200000), (0, 0), (600000, -200000)), True),
        _Polygon(((600000, 200000), (0, 0), (600000, -200000)), False),
    ),
    IeeeSymbol.CLOCK: (_Lines(((400000, 200000), (0, 0), (400000, -200000))),),
    IeeeSymbol.ACTIVE_LOW_INPUT: (
        _Lines(((0, 0), (600000, 300000), (600000, 0), (0, 0))),
    ),
    IeeeSymbol.ANALOG_SIGNAL_IN: (
        _Lines(((200000, 0), (200000, 200000))),
        _Lines(((-200000, 0), (-200000, 200000))),
        _Arc((0, 200000), (400000, 400000), 0, 180),
    ),
    IeeeSymbol.NOT_LOGIC_CONNECTION: (
        _Lines(((-200000, -200000), (200000, 200000))),
        _Lines(((-200000, 200000), (200000, -200000))),
    ),
    IeeeSymbol.POSTPONED_OUTPUT: (
        _Lines(((-400000, 200000), (0, 200000), (0, -200000))),
    ),
    IeeeSymbol.OPEN_COLLECTOR: (
        _Lines(((200000, 0), (0, 200000), (-200000, 0), (0, -200000), (200000, 0))),
        _Lines(((-200000, -200000), (200000, -200000))),
    ),
    IeeeSymbol.HIZ: (
        _Lines(((200000, 200000), (-200000, 200000), (0, -200000), (200000, 200000))),
    ),
    IeeeSymbol.HIGH_CURRENT: (
        _Lines(((200000, 0), (-200000, 200000), (-200000, -200000), (200000, 0))),
    ),
    IeeeSymbol.PULSE: (
        _Lines(
            (
                (0, 0),
                (-400000, 0),
                (-400000, 400000),
                (-800000, 400000),
                (-800000, 0),
                (-1200000, 0),
            )
        ),
    ),
    IeeeSymbol.ACTIVE_LOW_OUTPUT: (_Lines(((0, 0), (-600000, 300000))),),
    IeeeSymbol.OPEN_COLLECTOR_PULL_UP: (
        _Lines(((200000, 0), (0, 200000), (-200000, 0), (0, -200000), (200000, 0))),
        _Lines(((-200000, -200000), (200000, -200000))),
        _Lines(((-200000, 0), (200000, 0))),
    ),
    IeeeSymbol.OPEN_EMITTER: (
        _Lines(((0, 200000), (-200000, 0), (0, -200000), (200000, 0), (0, 200000))),
        _Lines(((-200000, 200000), (200000, 200000))),
    ),
    IeeeSymbol.OPEN_EMITTER_PULL_UP: (
        _Lines(((0, 200000), (-200000, 0), (0, -200000), (200000, 0), (0, 200000))),
        _Lines(((-200000, 200000), (200000, 200000))),
        _Lines(((-200000, 0), (200000, 0))),
    ),
    IeeeSymbol.SHIFT_LEFT: (
        _Lines(
            (
                (0, 0),
                (300000, 0),
                (300000, 200000),
                (600000, 0),
                (300000, -200000),
                (300000, 0),
            )
        ),
    ),
    IeeeSymbol.OPEN_CIRCUIT_OUTPUT: (
        _Lines(((200000, 0), (0, 200000), (-200000, 0), (0, -200000), (200000, 0))),
    ),
    IeeeSymbol.LEFT_RIGHT_SIGNAL_FLOW: (
        _Polygon(((0, 0), (-600000, 200000), (-600000, -200000)), True),
        _Polygon(((0, 0), (-600000, 200000), (-600000, -200000)), False),
    ),
    IeeeSymbol.BIDIRECTIONAL_SIGNAL_FLOW: (
        _Polygon(((600000, 200000), (0, 0), (600000, -200000)), True),
        _Polygon(((600000, 200000), (0, 0), (600000, -200000)), False),
        _Polygon(((700000, 200000), (700000, -200000), (1300000, 0)), True),
        _Polygon(((700000, 200000), (700000, -200000), (1300000, 0)), False),
    ),
    IeeeSymbol.INTERNAL_PULL_UP: (
        _Lines(((-200000, 400000), (400000, 400000))),
        _Lines(
            (
                (100000, 400000),
                (100000, 300000),
                (300000, 250000),
                (-100000, 150000),
                (300000, 50000),
                (-100000, -50000),
                (100000, -100000),
                (100000, -200000),
            )
        ),
    ),
    IeeeSymbol.INTERNAL_PULL_DOWN: (
        _Lines(
            (
                (100000, 500000),
                (100000, 400000),
                (300000, 350000),
                (-100000, 250000),
                (300000, 150000),
                (-100000, 50000),
                (100000, 0),
                (100000, -100000),
            )
        ),
        _Lines(((-200000, -100000), (400000, -100000))),
        _Lines(((-100000, -200000), (300000, -200000))),
        _Lines(((0, -300000), (200000, -300000))),
    ),
}
_DIGITAL_FORWARD: tuple[_Primitive, ...] = (
    _Lines(((-200000, 0), (300000, 0))),
    _Lines(((0, 200000), (500000, 200000))),
    _Lines(((-100000, -100000), (200000, 300000))),
    _Lines(((100000, -100000), (400000, 300000))),
)
_DIGITAL_REVERSE: tuple[_Primitive, ...] = (
    _Lines(((200000, -100000), (-300000, -100000))),
    _Lines(((0, 100000), (-500000, 100000))),
    _Lines(((100000, -200000), (-200000, 200000))),
    _Lines(((-100000, -200000), (-400000, 200000))),
)
_SCHMITT: dict[Rotation90, tuple[_Primitive, ...]] = {
    Rotation90.DEG_0: (
        _Lines(
            (
                (0, 0),
                (400000, 100000),
                (400000, 700000),
                (1600000, 800000),
                (1200000, 700000),
                (1200000, 100000),
                (0, 0),
            )
        ),
    ),
    Rotation90.DEG_90: (
        _Lines(
            (
                (0, 0),
                (400000, 100000),
                (400000, 700000),
                (1600000, 800000),
                (1200000, 700000),
                (1200000, 100000),
                (0, 0),
            )
        ),
    ),
    Rotation90.DEG_180: (
        _Lines(
            (
                (0, -800000),
                (-400000, -700000),
                (-400000, -100000),
                (-1600000, 0),
                (-1200000, -100000),
                (-1200000, -700000),
                (0, -800000),
            )
        ),
    ),
    Rotation90.DEG_270: (
        _Lines(
            (
                (0, 800000),
                (400000, 700000),
                (400000, 100000),
                (1600000, 0),
                (1200000, 100000),
                (1200000, 700000),
                (0, 800000),
            )
        ),
    ),
}
