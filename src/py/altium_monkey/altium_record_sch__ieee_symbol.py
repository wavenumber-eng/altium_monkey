"""Schematic record model for SchRecordType.IEEE_SYMBOL."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager
from .altium_sch_enums import IeeeSymbol, Rotation90, SymbolLineWidth
from .altium_common_enums import _byte_enum_or_raw_int, _named_byte_enum_value
from ._sch_managed_defaults import DIRECTIVE_COLOR, GRAPHICAL_FILL_COLOR
from .altium_record_types import SchGraphicalObject, SchRecordType, saved_byte_enum
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import detect_case_mode_method_from_uppercase_fields


Point = tuple[float, float]
Polyline = list[Point]
ArcDef = tuple[float, float, float, float, float]

_IEEE_SYMBOL_LINE_WIDTH_MILS: dict[SymbolLineWidth, float] = {
    SymbolLineWidth.ZERO: 0.0,
    SymbolLineWidth.SMALL: 1.0,
    SymbolLineWidth.MEDIUM: 3.0,
    SymbolLineWidth.LARGE: 5.0,
}

_IEEE_SYMBOL_SHAPES: dict[
    IeeeSymbol, tuple[list[Polyline], list[Polyline], list[ArcDef]]
] = {
    IeeeSymbol.NONE: ([], [], []),
    IeeeSymbol.DOT: ([], [], [(0.0, 0.0, 3.0, 0.0, 360.0)]),
    IeeeSymbol.RIGHT_LEFT_SIGNAL_FLOW: (
        [],
        [[(12.0, 8.0), (0.0, 4.0), (12.0, 0.0)]],
        [],
    ),
    IeeeSymbol.CLOCK: ([[(0.0, 8.0), (12.0, 4.0), (0.0, 0.0)]], [], []),
    IeeeSymbol.ACTIVE_LOW_INPUT: (
        [[(0.0, 0.0), (0.0, 6.0), (12.0, 0.0), (0.0, 0.0)]],
        [],
        [],
    ),
    IeeeSymbol.ANALOG_SIGNAL_IN: (
        [[(0.0, 0.0), (0.0, 3.0)], [(6.0, 0.0), (6.0, 3.0)]],
        [],
        [(3.0, 3.0, 3.0, 0.0, 180.0)],
    ),
    IeeeSymbol.NOT_LOGIC_CONNECTION: (
        [[(0.0, 0.0), (8.0, 8.0)], [(0.0, 8.0), (8.0, 0.0)]],
        [],
        [],
    ),
    IeeeSymbol.SHIFT_RIGHT: (
        [
            [
                (0.0, 0.0),
                (6.0, 3.0),
                (6.0, 0.0),
                (12.0, 0.0),
                (6.0, 0.0),
                (6.0, -3.0),
                (0.0, 0.0),
            ]
        ],
        [],
        [],
    ),
    IeeeSymbol.POSTPONED_OUTPUT: ([[(8.0, 0.0), (8.0, 8.0), (0.0, 8.0)]], [], []),
    IeeeSymbol.OPEN_COLLECTOR: (
        [
            [(4.0, 0.0), (8.0, 4.0), (4.0, 8.0), (0.0, 4.0), (4.0, 0.0)],
            [(0.0, 0.0), (8.0, 0.0)],
        ],
        [],
        [],
    ),
    IeeeSymbol.HIZ: ([[(4.0, 0.0), (8.0, 8.0), (0.0, 8.0), (4.0, 0.0)]], [], []),
    IeeeSymbol.HIGH_CURRENT: (
        [[(0.0, 0.0), (8.0, 4.0), (0.0, 8.0), (0.0, 0.0)]],
        [],
        [],
    ),
    IeeeSymbol.PULSE: (
        [[(0.0, 0.0), (8.0, 0.0), (8.0, 8.0), (16.0, 8.0), (16.0, 0.0), (24.0, 0.0)]],
        [],
        [],
    ),
    IeeeSymbol.SCHMITT: (
        [
            [
                (0.0, 0.0),
                (4.0, 1.0),
                (4.0, 7.0),
                (16.0, 8.0),
                (12.0, 7.0),
                (12.0, 1.0),
                (0.0, 0.0),
            ]
        ],
        [],
        [],
    ),
    IeeeSymbol.DELAY: (
        [
            [(0.0, 2.0), (0.0, -2.0)],
            [(0.0, 0.0), (20.0, 0.0)],
            [(20.0, 2.0), (20.0, -2.0)],
        ],
        [],
        [],
    ),
    IeeeSymbol.GROUP_LINE: (
        [[(0.0, 11.0), (3.0, 11.0), (3.0, -11.0), (0.0, -11.0)]],
        [],
        [],
    ),
    IeeeSymbol.GROUP_BIN: (
        [
            [
                (1.0, 0.0),
                (2.0, 1.0),
                (2.0, 2.0),
                (3.0, 3.0),
                (2.0, 4.0),
                (2.0, 5.0),
                (1.0, 6.0),
            ]
        ],
        [],
        [],
    ),
    IeeeSymbol.ACTIVE_LOW_OUTPUT: ([[(0.0, 6.0), (12.0, 0.0)]], [], []),
    IeeeSymbol.PI_SYMBOL: (
        [[(-4.0, 4.0), (5.0, 4.0)], [(-2.0, 4.0), (-3.0, -5.0)]],
        [],
        [(12.0, 2.0, 9.0, 173.0, 244.0)],
    ),
    IeeeSymbol.GREATER_EQUAL: (
        [[(0.0, 6.0), (12.0, 0.0), (0.0, -6.0)], [(0.0, -8.0), (12.0, -2.0)]],
        [],
        [],
    ),
    IeeeSymbol.LESS_EQUAL: (
        [[(12.0, 6.0), (0.0, 0.0), (12.0, -6.0)], [(0.0, -2.0), (12.0, -8.0)]],
        [],
        [],
    ),
    IeeeSymbol.SIGMA: (
        [
            [
                (2.0, 2.0),
                (1.0, 3.0),
                (-3.0, 3.0),
                (-2.0, 0.0),
                (-4.0, -4.0),
                (1.0, -4.0),
                (2.0, -3.0),
            ]
        ],
        [],
        [],
    ),
    IeeeSymbol.OPEN_COLLECTOR_PULL_UP: (
        [
            [(4.0, 0.0), (8.0, 4.0), (4.0, 8.0), (0.0, 4.0), (4.0, 0.0)],
            [(0.0, 0.0), (8.0, 0.0)],
            [(0.0, 4.0), (8.0, 4.0)],
        ],
        [],
        [],
    ),
    IeeeSymbol.OPEN_EMITTER: (
        [
            [(4.0, 0.0), (8.0, 4.0), (4.0, 8.0), (0.0, 4.0), (4.0, 0.0)],
            [(0.0, 8.0), (8.0, 8.0)],
        ],
        [],
        [],
    ),
    IeeeSymbol.OPEN_EMITTER_PULL_UP: (
        [
            [(4.0, 0.0), (8.0, 4.0), (4.0, 8.0), (0.0, 4.0), (4.0, 0.0)],
            [(0.0, 8.0), (8.0, 8.0)],
            [(0.0, 4.0), (8.0, 4.0)],
        ],
        [],
        [],
    ),
    IeeeSymbol.DIGITAL_SIGNAL_IN: (
        [
            [(-2.0, 0.0), (3.0, 0.0)],
            [(0.0, 2.0), (5.0, 2.0)],
            [(-1.0, -1.0), (2.0, 3.0)],
            [(1.0, -1.0), (4.0, 3.0)],
        ],
        [],
        [],
    ),
    IeeeSymbol.AND: (
        [[(40.0, 20.0), (0.0, 20.0), (0.0, -20.0), (40.0, -20.0)]],
        [],
        [(40.0, 0.0, 20.0, 270.0, 90.0)],
    ),
    IeeeSymbol.INVERTER: (
        [[(0.0, 20.0), (0.0, -20.0), (40.0, 0.0), (0.0, 20.0)]],
        [],
        [],
    ),
    IeeeSymbol.OR: (
        [
            [(0.0, 20.0), (30.0, 20.0)],
            [(0.0, -20.0), (30.0, -20.0)],
            [(0.0, 10.0), (6.0, 10.0)],
            [(0.0, -10.0), (6.0, -10.0)],
        ],
        [],
        [
            (-20.0, 0.0, 28.0, 315.0, 45.0),
            (30.0, -20.0, 40.0, 30.0, 90.0),
            (30.0, 20.0, 40.0, 270.0, 330.0),
        ],
    ),
    IeeeSymbol.XOR: (
        [
            [(5.0, 20.0), (35.0, 20.0)],
            [(5.0, -20.0), (35.0, -20.0)],
            [(0.0, 10.0), (6.0, 10.0)],
            [(0.0, -10.0), (6.0, -10.0)],
        ],
        [],
        [
            (-15.0, 0.0, 28.0, 315.0, 45.0),
            (-20.0, 0.0, 28.0, 315.0, 45.0),
            (35.0, -20.0, 40.0, 30.0, 90.0),
            (35.0, 20.0, 40.0, 270.0, 330.0),
        ],
    ),
    IeeeSymbol.SHIFT_LEFT: (
        [[(0.0, 0.0), (6.0, 0.0), (6.0, 3.0), (12.0, 0.0), (6.0, -3.0), (6.0, 0.0)]],
        [],
        [],
    ),
    IeeeSymbol.INPUT_OUTPUT: (
        [],
        [
            [(12.0, 0.0), (0.0, 4.0), (12.0, 8.0)],
            [(14.0, 0.0), (26.0, 4.0), (14.0, 8.0)],
        ],
        [],
    ),
    IeeeSymbol.OPEN_CIRCUIT_OUTPUT: (
        [[(2.0, 0.0), (0.0, 2.0), (-2.0, 0.0), (0.0, -2.0), (2.0, 0.0)]],
        [],
        [],
    ),
    IeeeSymbol.LEFT_RIGHT_SIGNAL_FLOW: (
        [],
        [[(0.0, 0.0), (-6.0, 2.0), (-6.0, -2.0)]],
        [],
    ),
    IeeeSymbol.BIDIRECTIONAL_SIGNAL_FLOW: (
        [],
        [[(6.0, 2.0), (0.0, 0.0), (6.0, -2.0)], [(7.0, 2.0), (7.0, -2.0), (13.0, 0.0)]],
        [],
    ),
    IeeeSymbol.INTERNAL_PULL_UP: (
        [
            [(0.0, 8.0), (10.0, 8.0)],
            [
                (5.0, 8.0),
                (5.0, 6.0),
                (9.0, 5.0),
                (1.0, 3.0),
                (9.0, 1.0),
                (1.0, -1.0),
                (5.0, -2.0),
                (5.0, -4.0),
            ],
        ],
        [],
        [],
    ),
    IeeeSymbol.INTERNAL_PULL_DOWN: (
        [
            [
                (5.0, 8.0),
                (5.0, 6.0),
                (9.0, 5.0),
                (1.0, 3.0),
                (9.0, 1.0),
                (1.0, -1.0),
                (5.0, -2.0),
                (5.0, -4.0),
            ],
            [(0.0, -4.0), (10.0, -4.0)],
            [(2.0, -5.0), (8.0, -5.0)],
            [(4.0, -6.0), (6.0, -6.0)],
        ],
        [],
        [],
    ),
}


from .altium_symbol_transform import _normalize_arc_angle as _normalize_angle


def _rotate_point(point: Point, orientation: Rotation90) -> Point:
    x, y = point
    if orientation == Rotation90.DEG_0:
        return (x, y)
    if orientation == Rotation90.DEG_90:
        return (-y, x)
    if orientation == Rotation90.DEG_180:
        return (-x, -y)
    return (y, -x)


def _transform_point(
    location: Point,
    point: Point,
    orientation: Rotation90,
    is_mirrored: bool,
    scale: float,
) -> Point:
    dx, dy = _rotate_point(point, orientation)
    if is_mirrored:
        dx = -dx
    return (location[0] + dx * scale, location[1] + dy * scale)


def _transform_arc(
    location: Point,
    arc: ArcDef,
    orientation: Rotation90,
    is_mirrored: bool,
    scale: float,
) -> ArcDef:
    cx, cy, radius, start_angle, end_angle = arc
    center_x, center_y = _transform_point(
        location, (cx, cy), orientation, is_mirrored, scale
    )
    rotation_degrees = float(orientation.value * 90)
    start_angle += rotation_degrees
    end_angle += rotation_degrees
    is_full_circle = abs(end_angle - start_angle - 360.0) <= 0.009999999776482582
    if is_mirrored and not is_full_circle:
        start_angle, end_angle = (
            _normalize_angle(180.0 - end_angle),
            _normalize_angle(180.0 - start_angle),
        )
    if scale < 0.0 and not is_full_circle:
        start_angle = _normalize_angle(start_angle - 180.0)
        end_angle = _normalize_angle(end_angle - 180.0)
    elif scale == 0.0 and not is_full_circle:
        start_angle, end_angle = end_angle, start_angle
    return (center_x, center_y, abs(radius * scale), start_angle, end_angle)


def _ieee_symbol_shape(
    symbol: IeeeSymbol | int,
) -> tuple[list[Polyline], list[Polyline], list[ArcDef]]:
    return _IEEE_SYMBOL_SHAPES.get(symbol, ([], [], []))


class AltiumSchIeeeSymbol(SchGraphicalObject):
    """
    IEEE_SYMBOL record.

    A standalone IEEE symbol placed on the schematic.
    Used for logic gate symbols (AND, OR, NAND, NOR, XOR, etc.)
    in IEEE format schematics.
    """

    def __init__(self) -> None:
        super().__init__()
        self.unique_id = None
        self.symbol: IeeeSymbol | int = IeeeSymbol.AND  # Default to AND gate
        self.orientation: Rotation90 = Rotation90.DEG_0
        self.is_mirrored: bool = False
        self.line_width: SymbolLineWidth = SymbolLineWidth.ZERO
        self.scale_factor: int = 10
        self.scale_factor_frac: int = 0
        self.color = DIRECTIVE_COLOR
        self.area_color = GRAPHICAL_FILL_COLOR
        # Track field presence
        self._has_symbol: bool = False
        self._has_orientation: bool = False
        self._has_mirror: bool = False
        self._has_line_width: bool = False
        self._has_scale_factor: bool = False

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.IEEE_SYMBOL

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        super().parse_from_record(record, font_manager)
        self.unique_id = None

        # Use serializer for field reading
        s = AltiumSerializer()

        # Symbol type
        symbol_val, self._has_symbol = s.read_byte(record, Fields.SYMBOL)
        self.symbol = _byte_enum_or_raw_int(IeeeSymbol, symbol_val, "Symbol")

        # Orientation (0-3)
        orient_val, self._has_orientation = s.read_int(
            record, Fields.ORIENTATION, default=0
        )
        self.orientation = saved_byte_enum(
            Rotation90, orient_val, "Orientation", Rotation90.DEG_0
        )

        # Mirrored flag
        self.is_mirrored, self._has_mirror = s.read_bool(
            record, "Mirror", default=False
        )

        # Line width
        line_width_val, self._has_line_width = s.read_int(
            record, Fields.LINE_WIDTH, default=0
        )
        self.line_width = saved_byte_enum(
            SymbolLineWidth, line_width_val, "LineWidth", SymbolLineWidth.SMALL
        )

        # Scale factor
        (
            self.scale_factor,
            self.scale_factor_frac,
            self._has_scale_factor,
        ) = s.read_coord(record, Fields.SCALE_FACTOR.canonical, "")
        self._apply_imported_color_defaults(area_color=False)
        self._apply_nonpersisted_area_color_default()

    def serialize_to_record(self) -> dict[str, Any]:
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)

        source_symbol, _ = s.read_int(
            self._raw_record or {}, Fields.SYMBOL, default=IeeeSymbol.NONE.value
        )
        source_backed = self._raw_record is not None and self.symbol == source_symbol
        symbol_value = (
            int(self.symbol)
            if source_backed
            else _named_byte_enum_value(IeeeSymbol, self.symbol, "Symbol")
        )

        self._serialize_managed_family_int(
            record, s, Fields.SYMBOL.canonical, symbol_value
        )
        self._serialize_managed_family_int(
            record,
            s,
            Fields.ORIENTATION.canonical,
            self._saved_enum_code(
                Fields.ORIENTATION, self.orientation, Rotation90.DEG_0
            ),
        )

        s.remove_field(record, Fields.IS_MIRRORED)
        self._serialize_managed_family_bool(record, s, "Mirror", self.is_mirrored)

        self._serialize_saved_line_width(
            record, s, Fields.LINE_WIDTH.canonical, self.line_width
        )
        self._serialize_managed_family_coord(
            record,
            s,
            Fields.SCALE_FACTOR.canonical,
            "",
            self.scale_factor,
            self.scale_factor_frac,
        )
        s.remove_field(record, Fields.AREA_COLOR)
        self._remove_fields_case_insensitively(record, ["UniqueID", "%UTF8%UniqueID"])
        if self._raw_record is None:
            return self._order_authored_graphical_fields(
                record,
                (
                    "Symbol",
                    "Location.X",
                    "Location.X_Frac",
                    "Location.Y",
                    "Location.Y_Frac",
                    "ScaleFactor",
                    "ScaleFactor_Frac",
                    "Orientation",
                    "LineWidth",
                    "Color",
                    "Mirror",
                ),
            )
        return record

    _detect_case_mode = detect_case_mode_method_from_uppercase_fields

    def __repr__(self) -> str:
        from .altium_sch_enums import IEEE_SYMBOL_NAMES

        symbol_name = IEEE_SYMBOL_NAMES.get(self.symbol, str(self.symbol))
        return (
            f"<AltiumSchIeeeSymbol {symbol_name} at=({self.location.x}, {self.location.y}) "
            f"orientation={self.orientation.value * 90}deg>"
        )
