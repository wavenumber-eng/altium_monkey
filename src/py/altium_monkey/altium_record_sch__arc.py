"""Schematic record model for SchRecordType.ARC."""

import struct
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_types import (
    saved_line_width,
    IntField,
    LineWidth,
    SchGraphicalObject,
    SchRecordType,
)
from ._sch_managed_defaults import GRAPHICAL_BORDER_COLOR
from .altium_serializer import AltiumSerializer, Fields, format_param_n3
from .altium_sch_record_helpers import (
    detect_case_mode_method_from_dotted_uppercase_fields,
    PrimaryRadiusMilsMixin,
)

ARC_FULL_TURN_DEGREES = 360.0


def _normalize_native_arc_angle(angle: float) -> float:
    """
    Normalize schematic arc angles for native SVG/IR rendering parity.

    Native export keeps exactly 360 as 360, folds values above 360 back by one
    or more turns, and folds negative values upward. Missing angle fields have
    distinct persisted-field semantics and are handled by the caller before
    this normalization step.
    """
    normalized = struct.unpack("<f", struct.pack("<f", float(angle)))[0]
    while normalized > ARC_FULL_TURN_DEGREES:
        normalized -= ARC_FULL_TURN_DEGREES
    while normalized < 0.0:
        normalized += ARC_FULL_TURN_DEGREES
    return normalized


class AltiumSchArc(PrimaryRadiusMilsMixin, SchGraphicalObject):
    """
    Circular arc record.

    Arc defined by center, radius, start/end angles.

    Public code should use ``location_mils`` and ``radius_mils`` for geometry
    updates. The raw ``radius`` / ``radius_frac`` fields are internal
    coord-style storage fields kept for serializer fidelity.

    Rendering depends on angle field presence, not only numeric angle values:
    explicit ``EndAngle=90`` is a true quarter arc, while a missing persisted
    ``EndAngle`` is handled as native missing-field state during SVG/IR export.

    Radius storage fields enforce integer assignment, while ``start_angle`` and
    ``end_angle`` intentionally accept floats.
    """

    # Integer fields with type enforcement
    # New objects still follow Altium's default arc radius, but missing Radius
    # on import must remain 0 per the native Altium's arc importer.
    radius = cast(Any, IntField(default=10))
    radius_frac = cast(Any, IntField(default=0))

    def __init__(self) -> None:
        super().__init__()
        if self.record_type in (SchRecordType.ARC, SchRecordType.ELLIPTICAL_ARC):
            self.color = GRAPHICAL_BORDER_COLOR
            self._apply_nonpersisted_area_color_default()
        self.radius = 10  # Descriptor handles type enforcement
        self.radius_frac = 0
        self.start_angle: float = 30.0  # Degrees - floats are allowed
        self.end_angle: float = 330.0  # Degrees - floats are allowed
        self.line_width: LineWidth = LineWidth.SMALL
        # Track which fields were present
        self._has_radius: bool = False
        self._has_start_angle: bool = False
        self._has_end_angle: bool = False
        self._has_line_width: bool = False
        # Store original string format to preserve formatting (e.g., '360.000')
        self._start_angle_str: str | None = None
        self._end_angle_str: str | None = None

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.ARC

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

        # Parse radius with presence tracking.
        # Arc radius uses the same coord whole/frac storage family as other
        # schematic geometry values. Imported files leave a missing Radius
        # field at 0. Do not fall back to the new-object default radius during
        # parse.
        radius_val, radius_frac_val, has_radius_base = s.read_coord(
            record, Fields.RADIUS.canonical
        )
        _, has_radius_frac = s.read_int(record, Fields.RADIUS_FRAC, default=0)
        self._has_radius = has_radius_base or has_radius_frac
        self.radius = radius_val  # Descriptor handles type enforcement
        self.radius_frac = radius_frac_val

        # Parse line width
        line_width_val, self._has_line_width = s.read_int(
            record, Fields.LINE_WIDTH, default=0
        )
        self.line_width = saved_line_width(line_width_val)
        self._apply_imported_color_defaults(area_color=False)
        if self.record_type in (SchRecordType.ARC, SchRecordType.ELLIPTICAL_ARC):
            self._apply_nonpersisted_area_color_default()

        # Angles need special handling to preserve original string format (e.g., '360.000')
        start_str, self._has_start_angle = s.read_str(
            record, Fields.START_ANGLE, default=""
        )
        end_str, self._has_end_angle = s.read_str(record, Fields.END_ANGLE, default="")
        self._start_angle_str = start_str if start_str else None
        self._end_angle_str = end_str if end_str else None

        self.start_angle = float(start_str) if start_str else 0.0
        self.end_angle = float(end_str) if end_str else 0.0

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize to a record.
        """
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)

        # Write radius field - skip if zero (Altium omits Radius=0).
        radius = cast(int, self.radius)
        radius_frac = cast(int, self.radius_frac)

        # Native serialization omits only zero whole radii, so any nonzero
        # whole (including the new-object default of 10) must be written or
        # authored values such as 100.0 mils would reparse as 0.
        self._serialize_managed_family_coord(
            record, s, Fields.RADIUS.canonical, "", radius, radius_frac
        )

        # For angles, use original string format if available and unchanged
        # Write if: was present in original OR value is non-default
        self._serialize_managed_angle(
            record,
            s,
            Fields.START_ANGLE.canonical,
            self.start_angle,
            self._start_angle_str,
        )
        self._serialize_managed_angle(
            record, s, Fields.END_ANGLE.canonical, self.end_angle, self._end_angle_str
        )

        self._serialize_saved_line_width(
            record, s, Fields.LINE_WIDTH.canonical, self.line_width
        )

        s.remove_field(record, Fields.IS_SOLID)
        s.remove_field(record, Fields.TRANSPARENT)
        s.remove_field(record, Fields.LINE_STYLE)
        s.remove_field(record, Fields.LINE_STYLE_EXT)
        if self._raw_record is None or self._area_color_dirty:
            self._remove_fields_case_insensitively(record, ["AreaColor", "AREACOLOR"])

        self._move_geometry_identity_to_end_if_needed(record)
        return self._order_authored_graphical_fields(
            record,
            (
                "Location.X",
                "Location.X_Frac",
                "Location.Y",
                "Location.Y_Frac",
                "Radius",
                "Radius_Frac",
                "LineWidth",
                "StartAngle",
                "EndAngle",
                "Color",
                "UniqueID",
            ),
        )

    def _serialize_managed_angle(
        self,
        record: dict[str, object],
        serializer: AltiumSerializer,
        field: str,
        value: float,
        source_spelling: str | None,
    ) -> None:
        source = float(source_spelling) if source_spelling else 0.0
        if self._raw_record is not None and value == source:
            return
        serializer.remove_field(record, field)
        if value != 0.0:
            serializer.write_str(
                record, field, format_param_n3(value), None, force=True
            )

    _detect_case_mode = detect_case_mode_method_from_dotted_uppercase_fields
