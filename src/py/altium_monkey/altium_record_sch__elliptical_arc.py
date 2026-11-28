"""Schematic record model for SchRecordType.ELLIPTICAL_ARC."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_sch__arc import AltiumSchArc
from .altium_record_types import SchRecordType
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import (
    SecondaryRadiusMilsMixin,
    detect_case_mode_method_from_uppercase_fields,
)


class AltiumSchEllipticalArc(SecondaryRadiusMilsMixin, AltiumSchArc):
    """
    ELLIPTICAL_ARC record.

    An arc on an ellipse (non-circular arc).

    Public code should use ``location_mils``, ``radius_mils``, and
    ``secondary_radius_mils`` for geometry updates. The raw radius fields are
    internal coord-style storage fields kept for serializer fidelity.
    """

    def __init__(self) -> None:
        super().__init__()
        self.secondary_radius: int = 10  # Radius for minor axis (mils)
        self.secondary_radius_frac: int = 0
        self._has_secondary_radius: bool = False
        self._has_secondary_radius_base: bool = False

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.ELLIPTICAL_ARC

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        super().parse_from_record(record, font_manager)

        # Use serializer for field reading
        s = AltiumSerializer()
        # Imported files leave a missing SecondaryRadius field at 0. Do not
        # inherit the new-object default secondary radius during parse.
        (
            self.secondary_radius,
            self.secondary_radius_frac,
            self._has_secondary_radius_base,
        ) = s.read_coord(record, Fields.SECONDARY_RADIUS.canonical)
        _, has_secondary_radius_frac = s.read_int(
            record, Fields.SECONDARY_RADIUS_FRAC, default=0
        )
        self._has_secondary_radius = (
            self._has_secondary_radius_base or has_secondary_radius_frac
        )

    def serialize_to_record(self) -> dict[str, Any]:
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)
        self._serialize_managed_family_coord(
            record,
            s,
            Fields.SECONDARY_RADIUS.canonical,
            "",
            self.secondary_radius,
            self.secondary_radius_frac,
        )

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
                "SecondaryRadius",
                "SecondaryRadius_Frac",
                "LineWidth",
                "StartAngle",
                "EndAngle",
                "Color",
                "UniqueID",
            ),
        )

    _detect_case_mode = detect_case_mode_method_from_uppercase_fields

    def __repr__(self) -> str:
        return (
            f"<AltiumSchEllipticalArc at=({self.location.x}, {self.location.y}) "
            f"r1={self.radius} r2={self.secondary_radius}>"
        )
