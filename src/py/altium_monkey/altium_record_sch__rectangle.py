"""Schematic record model for SchRecordType.RECTANGLE."""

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
from ._sch_managed_defaults import RECT_BORDER_COLOR, RECT_FILL_COLOR
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import (
    RectangularBoundsMilsMixin,
    _LineStyleDirtyMixin,
    detect_case_mode_method_from_dotted_uppercase_fields,
)


class AltiumSchRectangle(
    _LineStyleDirtyMixin, RectangularBoundsMilsMixin, SchGraphicalObject
):
    """
    Rectangle record.

    Rectangle from location to corner with optional fill and stroke.

    Public code should use ``location_mils``, ``corner_mils``, and
    ``bounds_mils`` for geometry updates. Use ``line_width``,
    ``line_style``, ``is_solid``, and ``transparent`` for stroke/fill state.
    The raw coord fields remain internal serializer-facing storage.
    """

    def __init__(self) -> None:
        super().__init__()
        if self.record_type is SchRecordType.RECTANGLE:
            self.color = RECT_BORDER_COLOR
            self.area_color = RECT_FILL_COLOR
        self.corner = CoordPoint(50, 50)
        self.line_width: LineWidth = LineWidth.SMALLEST
        self._line_style: LineStyle = LineStyle.SOLID
        self._line_style_dirty = False
        self._source_line_style: LineStyle = LineStyle.SOLID
        self.is_solid: bool = True
        self._transparent: bool = False
        self._transparent_dirty = False

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.RECTANGLE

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

        # Parse corner coordinates
        corner_x, corner_x_frac, _ = s.read_coord(record, "Corner", "X")
        corner_y, corner_y_frac, _ = s.read_coord(record, "Corner", "Y")
        self.corner = CoordPoint(
            int(corner_x),
            int(corner_y),
            int(corner_x_frac),
            int(corner_y_frac),
        )

        # Parse line properties
        line_width_val, _ = s.read_int(record, Fields.LINE_WIDTH, default=0)
        self.line_width = saved_line_width(line_width_val)

        # LineStyle vs LineStyleExt: prefer LineStyleExt if present and LineStyle is 0
        if self.record_type in {
            SchRecordType.TEXT_FRAME,
            SchRecordType.NOTE,
            SchRecordType.COMPILE_MASK,
        }:
            line_style_ext, has_ext = 0, False
        else:
            line_style_ext, has_ext = s.read_int(
                record, Fields.LINE_STYLE_EXT, default=0
            )
        # Altium's rectangle import reads LineStyleExt through
        # Altium's line style import, which reads an unnamed byte as solid.
        self._line_style = saved_line_style(line_style_ext if has_ext else 0)
        self._source_line_style = self.line_style
        self._line_style_dirty = False

        # Parse boolean properties
        if self.record_type is SchRecordType.COMPILE_MASK:
            self.is_solid = True
        else:
            self.is_solid, _ = s.read_bool(record, Fields.IS_SOLID, default=False)
        if self.record_type in {SchRecordType.TEXT_FRAME, SchRecordType.NOTE}:
            self._transparent = False
        elif self.record_type is SchRecordType.COMPILE_MASK:
            self._transparent = True
        else:
            self._transparent, _ = s.read_bool(
                record, Fields.TRANSPARENT, default=False
            )
        self._transparent_dirty = False
        self._apply_imported_color_defaults(area_color=True)

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize to a record.
        """
        record = super().serialize_to_record()

        # Determine case mode from raw record (if present)
        # SchLib uses UPPERCASE, SchDoc uses PascalCase
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)
        raw = self._raw_record

        loc_x, loc_y = self.location.x, self.location.y
        corner_x, corner_y = self.corner.x, self.corner.y
        loc_x_frac, loc_y_frac = self.location.x_frac, self.location.y_frac
        corner_x_frac, corner_y_frac = self.corner.x_frac, self.corner.y_frac

        # Authored rectangles are normalized so Location holds the smaller
        # values (Altium's convert to positive slope). Altium applies
        # that only when a user rotates, mirrors, or resizes the object
        # (a quarter turn, mirror or resize); import and export (Altium's
        # rectangle import) keep the stored corners, so a
        # rectangle read from a file keeps its own corner order.
        if raw is None:
            if loc_x > corner_x:
                loc_x, corner_x = corner_x, loc_x
                loc_x_frac, corner_x_frac = corner_x_frac, loc_x_frac
            if loc_y > corner_y:
                loc_y, corner_y = corner_y, loc_y
                loc_y_frac, corner_y_frac = corner_y_frac, loc_y_frac

        # Existing source coordinates must be overwritten after normalization,
        # but a detached authored origin remains omitted like Param WriteCoord.
        self._serialize_managed_family_coord(
            record, s, "Location", "X", loc_x, loc_x_frac
        )
        self._serialize_managed_family_coord(
            record, s, "Location", "Y", loc_y, loc_y_frac
        )

        # Write corner - also no skip_if_zero since raw record may have stale values
        self._serialize_managed_family_coord(
            record, s, "Corner", "X", corner_x, corner_x_frac
        )
        self._serialize_managed_family_coord(
            record, s, "Corner", "Y", corner_y, corner_y_frac
        )

        # Write line properties - skip if default (0 = SMALLEST)
        # Altium's Library Splitter omits LineWidth=0.
        # If raw record omitted LineWidth but caller changed width to non-default
        # (e.g., clean transform setting SMALL), force emission so change persists.
        self._serialize_saved_line_width(
            record, s, Fields.LINE_WIDTH.canonical, self.line_width
        )

        if self.record_type not in {
            SchRecordType.TEXT_FRAME,
            SchRecordType.NOTE,
            SchRecordType.COMPILE_MASK,
        } and (raw is None or self._line_style_dirty):
            s.remove_field(record, Fields.LINE_STYLE)
            s.remove_field(record, Fields.LINE_STYLE_EXT)
            if self.line_style != LineStyle.SOLID:
                s.write_int(
                    record,
                    Fields.LINE_STYLE_EXT,
                    self.line_style.value,
                    None,
                    force=True,
                )

        # Write boolean properties
        if self.record_type is not SchRecordType.COMPILE_MASK:
            self._serialize_managed_family_bool(
                record, s, Fields.IS_SOLID.canonical, self.is_solid
            )
        if self.record_type not in {
            SchRecordType.TEXT_FRAME,
            SchRecordType.NOTE,
            SchRecordType.COMPILE_MASK,
        }:
            self._serialize_managed_family_bool(
                record, s, Fields.TRANSPARENT.canonical, self.transparent
            )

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
                "LineStyleExt",
                "LineWidth",
                "Color",
                "AreaColor",
                "IsSolid",
                "Transparent",
                "UniqueID",
            ),
        )

    @property
    def line_style(self) -> LineStyle:
        return super().line_style

    @line_style.setter
    def line_style(self, value: LineStyle) -> None:
        self._set_line_style(value)

    @property
    def transparent(self) -> bool:
        return self._transparent

    @transparent.setter
    def transparent(self, value: bool) -> None:
        self._transparent = bool(value)
        self._transparent_dirty = True

    _detect_case_mode = detect_case_mode_method_from_dotted_uppercase_fields
