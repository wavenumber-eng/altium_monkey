"""Schematic record model for SchRecordType.TEMPLATE."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from ._sch_managed_defaults import GRAPHICAL_BORDER_COLOR, GRAPHICAL_FILL_COLOR
from .altium_record_types import SchGraphicalObject, SchPrimitive, SchRecordType
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import detect_case_mode_method_from_uppercase_fields


class AltiumSchTemplate(SchGraphicalObject):
    """
    TEMPLATE record.

    A reference to a schematic template file.
    Templates define standard drawing elements like borders and title blocks.
    """

    def __init__(self) -> None:
        super().__init__()
        self.unique_id = None
        self.filename: str = "*.dot"
        self.is_not_accessible = True
        self.color = GRAPHICAL_BORDER_COLOR
        self._area_color = GRAPHICAL_FILL_COLOR
        self._capture_graphical_source_state()
        self._capture_primitive_source_state()
        # Track field presence
        self._has_filename: bool = False
        self._source_filename: str = self.filename

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.TEMPLATE

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        SchPrimitive.parse_from_record(self, record, font_manager)
        self.unique_id = None
        self._apply_imported_graphical_metadata_defaults()
        s = AltiumSerializer()

        # Template filename
        self.filename, self._has_filename = s.read_str(
            record, Fields.FILENAME, default=""
        )
        self._source_filename = self.filename

    def serialize_to_record(self) -> dict[str, Any]:
        record = SchPrimitive.serialize_to_record(self)
        self._serialize_managed_string(
            record,
            Fields.FILENAME.pascal,
            [Fields.FILENAME.pascal, Fields.FILENAME.upper],
            self.filename,
            self._source_filename,
        )
        # Altium's template import and its export neither read nor write
        # UniqueID. An authored template has none; one read from a file keeps
        # whatever it stored, so an unchanged save writes it back.
        if self._raw_record is None:
            for key in tuple(record):
                if key.lower() in {"uniqueid", "%utf8%uniqueid"}:
                    record.pop(key)
        return record

    _detect_case_mode = detect_case_mode_method_from_uppercase_fields

    def __repr__(self) -> str:
        return f"<AltiumSchTemplate filename='{self.filename}'>"
