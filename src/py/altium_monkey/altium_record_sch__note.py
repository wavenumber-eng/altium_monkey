"""Schematic record model for SchRecordType.NOTE."""

from typing import TYPE_CHECKING

from .altium_record_sch__text_frame import AltiumSchTextFrame
from ._sch_managed_defaults import LONG_TEXT_COLOR, NOTE_BORDER_COLOR, NOTE_FILL_COLOR
from .altium_record_types import LineWidth, SchRecordType
from .altium_sch_record_helpers import _RecordFields
from .altium_serializer import (
    AltiumSerializer,
    Fields,
    read_dynamic_string_field,
    write_dynamic_string_field,
)

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager


class AltiumSchNote(AltiumSchTextFrame):
    """
    NOTE record.

    Note/comment annotation with author and collapse state.
    Inherits from TEXT_FRAME.
    """

    def __init__(self) -> None:
        super().__init__()
        self.color = NOTE_BORDER_COLOR
        self.area_color = NOTE_FILL_COLOR
        self.text_color = LONG_TEXT_COLOR
        self._init_family_dynamic_unique_id()
        self.author: str = "Author"
        self.collapsed: bool = False
        self.text = "Type @ to refer to a designator"
        self.alignment = 1
        self.word_wrap = True
        self.clip_to_rect = True
        self.show_border = True
        self.is_solid = True
        self.text_margin = 5
        self.text_margin_frac = 0
        self._has_author: bool = False
        self._used_utf8_author: bool = False
        self._has_collapsed: bool = False
        self._source_author = self.author
        self._source_collapsed = self.collapsed
        self._capture_graphical_source_state()
        self._capture_text_frame_source_state()

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.NOTE

    def parse_from_record(
        self,
        record: _RecordFields,
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        """
        Parse from a record.

                Args:
                   record: Source record dictionary
                    font_manager: Optional FontIDManager for font ID translation
        """
        super().parse_from_record(record, font_manager)

        # Use serializer for field reading (case-insensitive)
        s = AltiumSerializer()
        self._parse_family_dynamic_unique_id(s, record)

        # Altium's note import reads these fields but deliberately normalizes the object
        # state to the managed note invariants.
        self.line_width = LineWidth.SMALLEST
        self.is_solid = True
        self.show_border = True
        if not self._has_text_margin:
            self.text_margin = 5
            self.text_margin_frac = 0
        if self.color is None:
            self.color = 0
        if self.area_color is None:
            self.area_color = 0
        if self.text_color is None:
            self.text_color = 0

        self.author, self._has_author, self._used_utf8_author = (
            read_dynamic_string_field(
                s,
                record,
                self._record,
                Fields.AUTHOR,
                default="",
            )
        )
        self.collapsed, self._has_collapsed = s.read_bool(
            record, Fields.COLLAPSED, default=False
        )
        self._source_author = self.author
        self._source_collapsed = self.collapsed
        self._capture_text_frame_source_state()

    def _restore_normalized_note_fields(self, record: _RecordFields) -> None:
        """
        Keep the stored LineWidth, IsSolid, and ShowBorder of an unchanged note.

        Altium's note import reads these fields and then sets the note to
        eZeroSize, solid, and bordered whatever was stored, so the typed values
        cannot be compared with the stored text. While they still hold the
        normalized values, the stored fields are written back as read.
        """
        if self._raw_record is None:
            return
        for field, value, source in (
            (Fields.LINE_WIDTH.pascal, self.line_width, self._source_line_width),
            (Fields.IS_SOLID.pascal, self.is_solid, self._source_is_solid),
            (Fields.SHOW_BORDER.pascal, self.show_border, self._source_show_border),
        ):
            if value == source:
                self._restore_stored_field(record, field)

    def serialize_to_record(self) -> _RecordFields:
        """
        Serialize to a record.
        """
        record = super().serialize_to_record()

        s = AltiumSerializer(self._detect_case_mode())
        raw = self._raw_record
        self._serialize_managed_family_color(
            record, s, Fields.COLOR.canonical, int(self.color or 0)
        )
        self._serialize_managed_family_color(
            record, s, Fields.AREA_COLOR.canonical, int(self.area_color or 0)
        )
        self._serialize_managed_family_color(
            record, s, Fields.TEXT_COLOR.canonical, int(self.text_color or 0)
        )
        self._serialize_note_fields(record, s, raw)
        self._remove_absent_note_colors(record, s, raw)
        self._serialize_saved_line_width(
            record, s, Fields.LINE_WIDTH.canonical, self.line_width
        )
        self._restore_normalized_note_fields(record)
        self._serialize_family_dynamic_unique_id(record, s)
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
                "Color",
                "AreaColor",
                "TextColor",
                "FontID",
                "IsSolid",
                "ShowBorder",
                "Alignment",
                "WordWrap",
                "ClipToRect",
                "Text",
                "TextMargin",
                "TextMargin_Frac",
                "Collapsed",
                "Author",
                "UniqueID",
            ),
        )

    def _serialize_note_fields(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        if self.author != self._source_author and not self.author:
            self._remove_fields_case_insensitively(record, ["Author", "%UTF8%Author"])
        else:
            write_dynamic_string_field(
                serializer,
                record,
                Fields.AUTHOR,
                self.author,
                raw_record=raw_record,
                used_utf8_sidecar=self._used_utf8_author,
                was_present=self._has_author,
                force=self.author != self._source_author,
            )
        self._serialize_managed_family_bool(
            record, serializer, Fields.COLLAPSED.canonical, self.collapsed
        )

    def _remove_absent_note_colors(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        for field, value, source_value in (
            (Fields.COLOR, self.color, 0),
            (Fields.AREA_COLOR, self.area_color, 0),
        ):
            _, was_present = field.find_in_record(raw_record or {})
            if raw_record is not None and not was_present and value == source_value:
                serializer.remove_field(record, field)

    def __repr__(self) -> str:
        return f"<AltiumSchNote by '{self.author}' collapsed={self.collapsed}>"

    @staticmethod
    def _get_note_text_rect(
        frame_x: float,
        frame_y: float,
        frame_width: float,
        frame_height: float,
        margin: float,
    ) -> tuple[float, float, float, float]:
        return (
            min(frame_x + margin, frame_x + frame_width / 2),
            min(frame_y + margin, frame_y + frame_height / 2),
            max(0.0, frame_width - 2 * margin),
            max(0.0, frame_height - 2 * margin),
        )
