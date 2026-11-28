"""Schematic record model for SchRecordType.WIRE."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from ._sch_paint_source_context import _PaintSourceContext

from .altium_record_types import (
    saved_line_width,
    CoordPoint,
    LineWidth,
    SchGraphicalObject,
    SchPointMils,
    SchRecordType,
)
from ._sch_managed_defaults import WIRE_COLOR
from .altium_serializer import (
    AltiumSerializer,
    CaseMode,
    FieldDef,
    Fields,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from .altium_sch_record_helpers import (
    _validate_schematic_vertex_counts,
    _validate_schematic_vertex_total,
    read_indexed_coord,
    validate_indexed_coord,
)


# Auto-junction radius in DXP units (10 mil) by the connection's widest line
# width, from Altium's line width and BusLineWidth. A dot is
# the larger of this and the preference radius.
WIRE_JUNCTION_RADIUS_BY_WIDTH = (0.0, 1.0, 3.0, 5.0)
BUS_JUNCTION_RADIUS_BY_WIDTH = (2.0, 3.0, 5.0, 7.0)


class _ConnectedLine(Protocol):
    """A wire or bus polyline as the auto-junction sizing reads it."""

    @property
    def line_width(self) -> int: ...

    @property
    def points(self) -> Sequence[CoordPoint]: ...


def connection_line_widths(
    connection_points: set[tuple[int, int]], lines: Iterable["_ConnectedLine"]
) -> dict[tuple[int, int], int]:
    """Return the widest line width at each connection point it touches.

    A line touches a point at one of its vertices or anywhere along a segment.
    """
    by_x: dict[int, list[int]] = defaultdict(list)
    by_y: dict[int, list[int]] = defaultdict(list)
    for x, y in connection_points:
        by_x[x].append(y)
        by_y[y].append(x)
    widths: dict[tuple[int, int], int] = {}
    for line in lines:
        width = int(line.line_width or 0)
        for point in _touched_points(line, connection_points, by_x, by_y):
            widths[point] = max(widths.get(point, 0), width)
    return widths


def _touched_points(
    line: "_ConnectedLine",
    connection_points: set[tuple[int, int]],
    by_x: Mapping[int, list[int]],
    by_y: Mapping[int, list[int]],
) -> Iterator[tuple[int, int]]:
    points = [(point.x, point.y) for point in line.points]
    yield from (point for point in points if point in connection_points)
    for start, end in zip(points, points[1:], strict=False):
        yield from _segment_interior_points(start, end, by_x, by_y)


def _segment_interior_points(
    start: tuple[int, int],
    end: tuple[int, int],
    by_x: Mapping[int, list[int]],
    by_y: Mapping[int, list[int]],
) -> Iterator[tuple[int, int]]:
    (x1, y1), (x2, y2) = start, end
    if x1 == x2:
        low, high = sorted((y1, y2))
        yield from ((x1, y) for y in by_x.get(x1, ()) if low < y < high)
    elif y1 == y2:
        low, high = sorted((x1, x2))
        yield from ((x, y1) for x in by_y.get(y1, ()) if low < x < high)


def _junction_sizes(
    ctx: "_PaintSourceContext", kind: str, preference_px: float
) -> dict[tuple[int, int], float]:
    """Return junction dot diameters at connections with wider lines."""
    widths = (
        ctx._bus_connection_widths if kind == "bus" else ctx._wire_connection_widths
    )
    return {
        point: junction_diameter_px(ctx, kind, preference_px, point) for point in widths
    }


def junction_diameter_px(
    ctx: "_PaintSourceContext",
    kind: str,
    preference_px: float,
    point: tuple[int, int],
) -> float:
    """Return the auto-junction dot diameter Altium draws at ``point``."""
    bus = kind == "bus"
    widths = ctx._bus_connection_widths if bus else ctx._wire_connection_widths
    if point not in widths:
        return preference_px
    radii = BUS_JUNCTION_RADIUS_BY_WIDTH if bus else WIRE_JUNCTION_RADIUS_BY_WIDTH
    scale = ctx.scale if ctx.scale else 1.0
    return max(preference_px, 2.0 * radii[min(widths[point], 3)] * scale)


class AltiumSchWire(SchGraphicalObject):
    """
    Wire/connection record.

    Electrical connection between pins and nets.
    """

    def __init__(self) -> None:
        super().__init__()
        self._init_family_dynamic_unique_id()
        self.points: list[CoordPoint] = []
        self.line_width: LineWidth = LineWidth.SMALL
        self.color = WIRE_COLOR
        self._apply_nonpersisted_area_color_default()
        # Note: Wire does NOT support LineStyle, IsSolid, Transparent (per native file format implementation)
        # Wire-specific fields (per native file format implementation)
        self.underline_color: int = 0
        self.assigned_interface: str = ""
        self.assigned_interface_signal: str = ""
        # Detached SchDoc records serialize in PascalCase; parsed records preserve
        # the original source style in parse_from_record().
        self._use_pascal_case: bool = True
        self._has_line_width: bool = False
        self._has_underline_color: bool = False
        self._has_assigned_interface: bool = False
        self._used_utf8_assigned_interface: bool = False
        self._has_assigned_interface_signal: bool = False
        self._used_utf8_assigned_interface_signal: bool = False
        self._source_points: tuple[CoordPoint, ...] = ()
        self._source_line_width: LineWidth = self.line_width
        self._source_underline_color: int = self.underline_color
        self._source_assigned_interface: str = self.assigned_interface
        self._source_assigned_interface_signal: str = self.assigned_interface_signal
        self._capture_graphical_source_state()

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.WIRE

    def add_point(self, x_mils: float, y_mils: float) -> None:
        """
        Add a point to the wire in mils.
        """
        _validate_schematic_vertex_total(len(self.points) + 1)
        self.points.append(CoordPoint.from_mils(x_mils, y_mils))

    @property
    def points_mils(self) -> list[SchPointMils]:
        """
        Public wire-like path points expressed in mils.
        """
        return [
            SchPointMils.from_mils(point.x_mils, point.y_mils) for point in self.points
        ]

    @points_mils.setter
    def points_mils(self, value: list[SchPointMils]) -> None:
        if not isinstance(value, list):
            raise TypeError("points_mils must be a list of SchPointMils values")
        _validate_schematic_vertex_total(len(value))
        converted: list[CoordPoint] = []
        for point in value:
            if not isinstance(point, SchPointMils):
                raise TypeError("points_mils must contain only SchPointMils values")
            converted.append(point.to_coord_point())
        self.points = converted

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: Any | None = None,
    ) -> None:
        """
        Parse from a record.
        """
        super().parse_from_record(record, font_manager)

        # Detect if this is PascalCase (native JSON) or UPPERCASE (Altium binary)
        self._use_pascal_case = "LocationCount" in record or "LineWidth" in record

        # Use serializer for field reading (case-insensitive)
        s = AltiumSerializer()
        # Read through the indexed case-insensitive copy captured by the base
        # parse; case-insensitive lookups on the raw dict degrade to key scans.
        r = self._record

        # Parse line width
        line_width_val, self._has_line_width = s.read_int(
            r, Fields.LINE_WIDTH, default=0
        )
        self.line_width = saved_line_width(line_width_val)
        # Note: Wire does NOT support LineStyle, IsSolid, Transparent - ignore if present

        # Wire-specific fields (per native file format implementation)
        underline_val, self._has_underline_color = s.read_color(
            r, Fields.UNDERLINE_COLOR, default=0
        )
        self.underline_color = int(underline_val or 0)
        (
            self.assigned_interface,
            self._has_assigned_interface,
            self._used_utf8_assigned_interface,
        ) = read_dynamic_string_field(
            s, record, r, Fields.ASSIGNED_INTERFACE, default=""
        )
        (
            self.assigned_interface_signal,
            self._has_assigned_interface_signal,
            self._used_utf8_assigned_interface_signal,
        ) = read_dynamic_string_field(
            s, record, r, Fields.ASSIGNED_INTERFACE_SIGNAL, default=""
        )
        self._parse_family_dynamic_unique_id(s, r)

        # Parse points
        point_count, _ = s.read_int(r, Fields.LOCATION_COUNT, default=0)
        extra_point_count, _ = s.read_int(r, "EXTRALOCATIONCOUNT", default=0)
        _validate_schematic_vertex_counts(point_count, extra_point_count)
        self.points = []

        if point_count > 0 or extra_point_count > 0:
            # Managed Altium's vertices accepts extended points even when the
            # primary count is zero.
            for i in range(point_count):
                x, x_frac = read_indexed_coord(r, f"X{i + 1}")
                y, y_frac = read_indexed_coord(r, f"Y{i + 1}")
                self.points.append(CoordPoint(x, y, x_frac, y_frac))

            for i in range(point_count + 1, point_count + extra_point_count + 1):
                x, x_frac = read_indexed_coord(r, f"EX{i}")
                y, y_frac = read_indexed_coord(r, f"EY{i}")
                self.points.append(CoordPoint(x, y, x_frac, y_frac))
        else:
            # No LocationCount - count X/Y fields manually
            # (membership stays exact-case on the raw record, as before)
            i = 1
            while f"X{i}" in record or f"Y{i}" in record:
                _validate_schematic_vertex_total(i)
                x, x_frac = read_indexed_coord(r, f"X{i}")
                y, y_frac = read_indexed_coord(r, f"Y{i}")
                self.points.append(CoordPoint(x, y, x_frac, y_frac))
                i += 1

        self._source_points = tuple(
            CoordPoint(point.x, point.y, point.x_frac, point.y_frac)
            for point in self.points
        )
        self._source_line_width = self.line_width
        self._source_underline_color = self.underline_color
        self._source_assigned_interface = self.assigned_interface
        self._source_assigned_interface_signal = self.assigned_interface_signal
        self._apply_imported_color_defaults(area_color=False)
        self._apply_nonpersisted_area_color_default()

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize to a record.
        """
        record = super().serialize_to_record()
        self._remove_non_wire_geometry(record)
        s = AltiumSerializer(
            CaseMode.PASCALCASE if self._use_pascal_case else CaseMode.UPPERCASE
        )
        points_changed = (
            self._raw_record is None or tuple(self.points) != self._source_points
        )
        _validate_schematic_vertex_total(len(self.points))
        self._write_point_counts(record, s, points_changed)
        self._write_wire_fields(record, s)
        if points_changed:
            self._write_points(record, points_changed)
            self._remove_stale_points(record)
        self._write_wire_colors(record, s)
        return self._order_authored_graphical_fields(record, self._family_order())

    def _remove_non_wire_geometry(self, record: dict[str, object]) -> None:
        for loc_key in [
            "Location.X",
            "Location.Y",
            "LOCATION.X",
            "LOCATION.Y",
            "Location.X_Frac",
            "Location.Y_Frac",
            "LOCATION.X_FRAC",
            "LOCATION.Y_FRAC",
        ]:
            record.pop(loc_key, None)
        if self._raw_record is None:
            for field in (
                Fields.LINE_STYLE,
                Fields.LINE_STYLE_EXT,
                Fields.IS_SOLID,
                Fields.TRANSPARENT,
            ):
                self._remove_field(record, [field.pascal, field.upper])

    def _write_point_counts(
        self,
        record: dict[str, object],
        serializer: AltiumSerializer,
        points_changed: bool,
    ) -> None:
        main_point_count = min(len(self.points), 50)
        extra_point_count = max(len(self.points) - main_point_count, 0)
        serializer.write_int(
            record,
            Fields.LOCATION_COUNT,
            main_point_count,
            self._raw_record,
            force=points_changed,
        )
        if main_point_count == 0 and (self._raw_record is None or points_changed):
            serializer.remove_field(record, Fields.LOCATION_COUNT)
        if extra_point_count > 0:
            self._update_field(
                record,
                "EXTRALOCATIONCOUNT",
                extra_point_count,
                ["EXTRALOCATIONCOUNT"],
                force=points_changed,
            )
        else:
            self._remove_field(record, ["EXTRALOCATIONCOUNT"])

    def _write_wire_fields(
        self, record: dict[str, object], serializer: AltiumSerializer
    ) -> None:
        self._serialize_saved_line_width(
            record, serializer, Fields.LINE_WIDTH.canonical, self.line_width
        )
        self._serialize_managed_family_color(
            record,
            serializer,
            Fields.UNDERLINE_COLOR.canonical,
            self.underline_color or 0,
        )
        self._write_wire_dynamic(
            record,
            serializer,
            Fields.ASSIGNED_INTERFACE,
            self.assigned_interface,
            self._source_assigned_interface,
            self._has_assigned_interface,
            self._used_utf8_assigned_interface,
        )
        self._write_wire_dynamic(
            record,
            serializer,
            Fields.ASSIGNED_INTERFACE_SIGNAL,
            self.assigned_interface_signal,
            self._source_assigned_interface_signal,
            self._has_assigned_interface_signal,
            self._used_utf8_assigned_interface_signal,
        )
        self._serialize_family_dynamic_unique_id(record, serializer)

    def _write_points(self, record: dict[str, object], points_changed: bool) -> None:
        for i, point in enumerate(self.points, 1):
            x_key, y_key = self._point_keys(i)
            validate_indexed_coord(point, x_key, y_key)
            self._update_field(record, x_key, point.x, [x_key], force=points_changed)
            self._update_field(record, y_key, point.y, [y_key], force=points_changed)
            self._write_point_fraction(record, x_key, point.x_frac)
            self._write_point_fraction(record, y_key, point.y_frac)

    @staticmethod
    def _point_keys(index: int) -> tuple[str, str]:
        prefix = "" if index <= 50 else "E"
        return f"{prefix}X{index}", f"{prefix}Y{index}"

    def _write_point_fraction(
        self, record: dict[str, object], key: str, fraction: int
    ) -> None:
        spellings = [f"{key}_Frac", f"{key}_FRAC"]
        if fraction:
            self._update_field(record, spellings[0], fraction, spellings, force=True)
        else:
            self._remove_field(record, spellings)

    def _remove_stale_points(self, record: dict[str, object]) -> None:
        if self._raw_record is None:
            return
        stale_total = int(
            self._raw_record.get(
                "LocationCount", self._raw_record.get("LOCATIONCOUNT", 0)
            )
        ) + int(self._raw_record.get("EXTRALOCATIONCOUNT", 0))
        for i in range(len(self.points) + 1, stale_total + 1):
            x_key, y_key = self._point_keys(i)
            self._remove_field(
                record,
                [
                    x_key,
                    y_key,
                    f"{x_key}_Frac",
                    f"{x_key}_FRAC",
                    f"{y_key}_Frac",
                    f"{y_key}_FRAC",
                ],
            )

    def _write_wire_colors(
        self, record: dict[str, object], serializer: AltiumSerializer
    ) -> None:
        if self._raw_record is None or self.color != self._source_color:
            self._remove_fields_case_insensitively(record, ["Color"])
            if self.color not in (None, 0):
                serializer.write_color(
                    record, Fields.COLOR, self.color, None, force=True
                )
        if self._raw_record is None or self._area_color_dirty:
            self._remove_fields_case_insensitively(record, ["AreaColor"])

    def _family_order(self) -> tuple[str, ...]:
        if self.record_type is SchRecordType.BUS:
            return (
                "LineWidth",
                "Color",
                "UnderlineColor",
                "__Vertices__",
                "UniqueID",
                "AssignedInterface",
                "AssignedInterfaceSignal",
            )
        return (
            "LineWidth",
            "Color",
            "UnderlineColor",
            "UniqueID",
            "AssignedInterface",
            "AssignedInterfaceSignal",
            "__Vertices__",
        )

    def _write_wire_dynamic(
        self,
        record: dict[str, object],
        serializer: AltiumSerializer,
        field: FieldDef | str,
        value: str,
        source_value: str,
        was_present: bool,
        used_utf8_sidecar: bool,
    ) -> None:
        if self._raw_record is not None and value == source_value:
            return
        field_def = serializer._get_field_def(field)
        if not value:
            self._remove_fields_case_insensitively(
                record, [field_def.pascal, f"%UTF8%{field_def.pascal}"]
            )
            return
        write_dynamic_string_field(
            serializer,
            record,
            field_def,
            value,
            raw_record=self._raw_record,
            used_utf8_sidecar=used_utf8_sidecar,
            was_present=was_present,
            force=True,
        )
