"""Schematic record model for SchRecordType.LINE."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_types import (
    saved_line_style,
    saved_line_width,
    CoordPoint,
    LineStyle,
    LineWidth,
    SchGraphicalObject,
    SchRecordType,
)
from ._sch_managed_defaults import GRAPHICAL_BORDER_COLOR
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import (
    CornerMilsMixin,
    _LineStyleDirtyMixin,
    detect_case_mode_method_from_dotted_uppercase_fields,
)


class AltiumSchLine(_LineStyleDirtyMixin, CornerMilsMixin, SchGraphicalObject):
    """
    Line segment record.

    Single straight line from location to corner.

    Public code should use ``location_mils`` and ``corner_mils`` for geometry
    updates, plus ``line_width`` and ``line_style`` for stroke properties.
    The raw coord fields are internal serializer-facing storage.

    Supports line styles (solid, dashed, dotted, dash-dot) via ``LineStyle``
    and ``LineStyleExt`` fields.
    """

    def __init__(self) -> None:
        super().__init__()
        if self.record_type is SchRecordType.LINE:
            self.color = GRAPHICAL_BORDER_COLOR
            self._apply_nonpersisted_area_color_default()
        self.corner = CoordPoint()
        self.line_width: LineWidth = LineWidth.SMALL
        self._line_style: LineStyle = LineStyle.SOLID
        self._line_style_dirty = False
        self._source_line_style: LineStyle = LineStyle.SOLID
        self.line_style_ext: int = 0  # Raw extended line style field from input records
        # Track which fields were present
        self._has_corner_x: bool = False
        self._has_corner_y: bool = False
        self._has_line_width: bool = False
        self._has_line_style: bool = False
        self._has_line_style_ext: bool = False

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.LINE

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        """
        Parse from a record.
        """
        super().parse_from_record(record, font_manager)

        # Use serializer for field reading (case-insensitive)
        s = AltiumSerializer()
        # Read through the indexed case-insensitive copy captured by the base
        # parse; case-insensitive lookups on the raw dict degrade to key scans.
        r = self._record

        # Parse corner coordinates with presence tracking
        corner_x, corner_x_frac, self._has_corner_x = s.read_coord(r, "Corner", "X")
        corner_y, corner_y_frac, self._has_corner_y = s.read_coord(r, "Corner", "Y")
        self.corner = CoordPoint(corner_x, corner_y, corner_x_frac, corner_y_frac)

        # Parse line properties
        line_width_val, self._has_line_width = s.read_int(
            r, Fields.LINE_WIDTH, default=0
        )
        self.line_width = saved_line_width(line_width_val)

        # Altium stores one logical line style, but older/newer ASCII layouts split it
        # across LineStyle and LineStyleExt. The extended field wins if it is larger.
        ignores_line_style = self.record_type is SchRecordType.BUS_ENTRY
        if ignores_line_style:
            line_style_val = 0
            line_style_ext_val = 0
            self._has_line_style = False
            self._has_line_style_ext = False
        else:
            line_style_val, self._has_line_style = s.read_int(
                r, Fields.LINE_STYLE, default=0
            )
            line_style_ext_val, self._has_line_style_ext = s.read_int(
                r,
                Fields.LINE_STYLE_EXT,
                default=0,
            )
        self.line_style_ext = line_style_ext_val

        self.line_style = saved_line_style(line_style_val, line_style_ext_val)
        self._source_line_style = self.line_style
        self._line_style_dirty = False

        self._apply_imported_color_defaults(area_color=False)
        self._apply_nonpersisted_area_color_default()

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize to a record.
        """
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)
        raw = self._raw_record

        # Write corner coordinates
        self._serialize_managed_family_coord(
            record, s, "Corner", "X", self.corner.x, self.corner.x_frac
        )
        self._serialize_managed_family_coord(
            record, s, "Corner", "Y", self.corner.y, self.corner.y_frac
        )

        # Write line properties
        self._serialize_saved_line_width(
            record, s, Fields.LINE_WIDTH.canonical, self.line_width
        )

        if raw is None or self._line_style_dirty:
            self._remove_fields_case_insensitively(
                record,
                [Fields.LINE_STYLE.canonical, Fields.LINE_STYLE_EXT.canonical],
            )
            primary_line_style = (
                self.line_style.value
                if self.line_style.value < LineStyle.DASH_DOT.value
                else LineStyle.SOLID.value
            )
            if primary_line_style != LineStyle.SOLID.value:
                s.write_int(
                    record,
                    Fields.LINE_STYLE,
                    primary_line_style,
                    None,
                    force=True,
                )
            if self.line_style != LineStyle.SOLID:
                s.write_int(
                    record,
                    Fields.LINE_STYLE_EXT,
                    self.line_style.value,
                    None,
                    force=True,
                )

        if raw is None or self._area_color_dirty:
            self._remove_fields_case_insensitively(record, ["AreaColor", "AREACOLOR"])

        if self.record_type is not SchRecordType.LINE:
            return record
        self._move_geometry_identity_to_end_if_needed(record)
        return self._order_authored_graphical_fields(
            record,
            (
                "Location.X",
                "Location.X_Frac",
                "Location.Y",
                "Location.Y_Frac",
                "Corner.X",
                "Corner.X_Frac",
                "Corner.Y",
                "Corner.Y_Frac",
                "LineWidth",
                "LineStyle",
                "Color",
                "LineStyleExt",
                "UniqueID",
            ),
        )

    @property
    def line_style(self) -> LineStyle:
        return super().line_style

    @line_style.setter
    def line_style(self, value: LineStyle) -> None:
        self._set_line_style(value)

    _detect_case_mode = detect_case_mode_method_from_dotted_uppercase_fields
