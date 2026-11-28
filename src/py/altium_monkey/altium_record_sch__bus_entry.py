"""Schematic record model for SchRecordType.BUS_ENTRY."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._sch_managed_defaults import WIRE_COLOR
from .altium_record_sch__line import AltiumSchLine
from .altium_record_types import CoordPoint, LineStyle, SchRecordType
from .altium_serializer import AltiumSerializer, Fields

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager


class AltiumSchBusEntry(AltiumSchLine):
    """
    BUS_ENTRY record.

    Represents a bus entry point (wire-to-bus connection).
    Inherits all behavior from LINE.
    """

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.BUS_ENTRY

    def parse_from_record(
        self, record: dict[str, object], font_manager: FontIDManager | None = None
    ) -> None:
        super().parse_from_record(record, font_manager)
        serializer = AltiumSerializer()
        self._parse_family_dynamic_unique_id(serializer, record)
        self._line_style = LineStyle.SOLID
        self._source_line_style = LineStyle.SOLID
        self._line_style_dirty = False
        self._apply_nonpersisted_area_color_default()

    def serialize_to_record(self) -> dict[str, object]:
        record = super().serialize_to_record()
        serializer = AltiumSerializer(self._detect_case_mode())
        if self._raw_record is None or self._line_style_dirty:
            self._remove_fields_case_insensitively(
                record, [Fields.LINE_STYLE.canonical, Fields.LINE_STYLE_EXT.canonical]
            )
        self._serialize_managed_family_color(
            record, serializer, Fields.COLOR.canonical, self.color or 0
        )
        self._serialize_family_dynamic_unique_id(record, serializer)
        return self._order_authored_graphical_fields(
            record,
            (
                "UniqueID",
                "Location.X",
                "Location.X_Frac",
                "Location.Y",
                "Location.Y_Frac",
                "Corner.X",
                "Corner.X_Frac",
                "Corner.Y",
                "Corner.Y_Frac",
                "LineWidth",
                "Color",
            ),
        )

    def __repr__(self) -> str:
        return (
            f"<AltiumSchBusEntry from=({self.location.x}, {self.location.y}) "
            f"to=({self.corner.x}, {self.corner.y})>"
        )

    def __init__(self) -> None:
        super().__init__()
        self._init_family_dynamic_unique_id()
        self.corner = CoordPoint(10, 10)
        self.color = WIRE_COLOR
        self._apply_nonpersisted_area_color_default()
        self._capture_graphical_source_state()
