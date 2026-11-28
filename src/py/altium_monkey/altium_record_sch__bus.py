"""Schematic record model for SchRecordType.BUS."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

from .altium_record_sch__wire import AltiumSchWire
from .altium_record_types import SchRecordType


class AltiumSchBus(AltiumSchWire):
    """
    BUS record.

    Represents a bus (multi-signal) connection.
    Inherits all behavior from WIRE.
    """

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.BUS

    def __repr__(self) -> str:
        legacy_vertices = getattr(self, "vertices", None)
        vertex_count = (
            len(legacy_vertices) if legacy_vertices is not None else len(self.points)
        )
        return f"<AltiumSchBus vertices={vertex_count}>"
