"""Schematic record model for SchRecordType.FILE_NAME."""

from typing import TYPE_CHECKING

from .altium_record_sch__sheet_symbol_child_label import (
    AltiumSchSheetSymbolChildLabel,
)
from .altium_record_types import SchRecordType

if TYPE_CHECKING:
    pass


class AltiumSchFileName(AltiumSchSheetSymbolChildLabel):
    """
    FILE_NAME record.

    File name label on hierarchical sheet symbol.
    Inherits all behavior from LABEL.
    """

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.FILE_NAME

    def __repr__(self) -> str:
        return f"<AltiumSchFileName '{self.text}'>"
