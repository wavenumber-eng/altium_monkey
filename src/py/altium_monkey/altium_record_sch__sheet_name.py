"""Schematic record model for SchRecordType.SHEET_NAME."""

from typing import TYPE_CHECKING

from .altium_record_sch__sheet_symbol_child_label import (
    AltiumSchSheetSymbolChildLabel,
)
from .altium_record_types import SchRecordType

if TYPE_CHECKING:
    pass


class AltiumSchSheetName(AltiumSchSheetSymbolChildLabel):
    """
    SHEET_NAME record.

    Sheet name label on hierarchical sheet symbol.
    Inherits all behavior from LABEL.
    """

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.SHEET_NAME

    def __repr__(self) -> str:
        return f"<AltiumSchSheetName '{self.text}'>"
