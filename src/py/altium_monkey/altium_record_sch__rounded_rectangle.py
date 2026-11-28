"""Schematic record model for SchRecordType.ROUND_RECTANGLE."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_types import (
    saved_line_width,
    CoordPoint,
    LineWidth,
    SchGraphicalObject,
    SchRecordType,
)
from ._sch_managed_defaults import GRAPHICAL_BORDER_COLOR, GRAPHICAL_FILL_COLOR
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import (
    CornerXRadiusMilsMixin,
    CornerYRadiusMilsMixin,
    RectangularBoundsMilsMixin,
    detect_case_mode_method_from_dotted_uppercase_fields,
)


class AltiumSchRoundedRectangle(
    RectangularBoundsMilsMixin,
    CornerXRadiusMilsMixin,
    CornerYRadiusMilsMixin,
    SchGraphicalObject,
):
    """
    Rounded rectangle record.

    Rectangle with rounded corners.

    Public code should use ``location_mils``, ``corner_mils``, and
    ``bounds_mils`` for geometry updates. Use ``corner_x_radius_mils`` and
    ``corner_y_radius_mils`` for rounded-corner updates, plus ``line_width``
    and ``is_solid`` for stroke/fill state. The raw coord-style corner-radius
    fields remain internal serializer-facing storage.
    """

    def __init__(self) -> None:
        super().__init__()
        self.color = GRAPHICAL_BORDER_COLOR
        self.area_color = GRAPHICAL_FILL_COLOR
        self.corner = CoordPoint(50, 50)
        self.corner_x_radius: int = 20
        self.corner_x_radius_frac: int = 0
        self.corner_y_radius: int = 20
        self.corner_y_radius_frac: int = 0
        self.line_width: LineWidth = LineWidth.SMALLEST
        # Note: RoundRectangle does NOT support LineStyle, LineStyleExt, or Transparent
        # (per native file format implementation) - always uses SOLID lines and opaque fill
        self.is_solid: bool = True
        # Track presence for conditional serialization
        self._has_corner_x_radius: bool = False
        self._has_corner_y_radius: bool = False
        self._has_line_width: bool = False

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.ROUND_RECTANGLE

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
        self.corner = CoordPoint(corner_x, corner_y, corner_x_frac, corner_y_frac)

        # Parse corner radii using the native coord-style whole/fraction form.
        self.corner_x_radius, self.corner_x_radius_frac, self._has_corner_x_radius = (
            s.read_coord(
                record,
                "CornerXRadius",
            )
        )
        _, has_corner_x_radius_frac = s.read_int(
            record, "CornerXRadius_Frac", default=0
        )
        self._has_corner_x_radius = (
            self._has_corner_x_radius or has_corner_x_radius_frac
        )
        if not self._has_corner_x_radius:
            self.corner_x_radius = 0
            self.corner_x_radius_frac = 0
        self.corner_y_radius, self.corner_y_radius_frac, self._has_corner_y_radius = (
            s.read_coord(
                record,
                "CornerYRadius",
            )
        )
        _, has_corner_y_radius_frac = s.read_int(
            record, "CornerYRadius_Frac", default=0
        )
        self._has_corner_y_radius = (
            self._has_corner_y_radius or has_corner_y_radius_frac
        )
        if not self._has_corner_y_radius:
            self.corner_y_radius = 0
            self.corner_y_radius_frac = 0

        # Parse line width with presence tracking
        line_width_val, self._has_line_width = s.read_int(
            record, Fields.LINE_WIDTH, default=0
        )
        self.line_width = saved_line_width(line_width_val)
        # Note: RoundRectangle does NOT support LineStyle/LineStyleExt/Transparent

        # Parse is_solid
        self.is_solid, _ = s.read_bool(record, Fields.IS_SOLID, default=False)
        self._apply_imported_color_defaults(area_color=True)

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize to a record.
        """
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)

        # Write corner coordinates
        self._serialize_managed_family_coord(
            record, s, "Corner", "X", self.corner.x, self.corner.x_frac
        )
        self._serialize_managed_family_coord(
            record, s, "Corner", "Y", self.corner.y, self.corner.y_frac
        )

        # Write corner radii using the native coord-style whole/fraction form.
        self._serialize_managed_family_coord(
            record,
            s,
            "CornerXRadius",
            "",
            self.corner_x_radius,
            self.corner_x_radius_frac,
        )
        self._serialize_managed_family_coord(
            record,
            s,
            "CornerYRadius",
            "",
            self.corner_y_radius,
            self.corner_y_radius_frac,
        )

        # Write line width - skip if default (0 = SMALLEST)
        self._serialize_saved_line_width(
            record, s, Fields.LINE_WIDTH.canonical, self.line_width
        )
        # Note: RoundRectangle does NOT serialize LineStyle/LineStyleExt/Transparent
        # even if those stale fields were present in a parsed raw record.
        s.remove_field(record, Fields.LINE_STYLE)
        s.remove_field(record, Fields.LINE_STYLE_EXT)
        s.remove_field(record, Fields.TRANSPARENT)

        # Write is_solid
        self._serialize_managed_family_bool(
            record, s, Fields.IS_SOLID.canonical, self.is_solid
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
                "CornerXRadius",
                "CornerXRadius_Frac",
                "CornerYRadius",
                "CornerYRadius_Frac",
                "LineWidth",
                "Color",
                "AreaColor",
                "IsSolid",
                "UniqueID",
            ),
        )

    _detect_case_mode = detect_case_mode_method_from_dotted_uppercase_fields
