"""Schematic record model for SchRecordType.LABEL."""

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_types import (
    saved_byte_enum,
    IntField,
    SchGraphicalObject,
    SchRecordType,
    TextJustification,
    TextOrientation,
)
from ._sch_managed_defaults import GRAPHICAL_FILL_COLOR, TEXT_COLOR
from .altium_sch_binding import SingleFontBindableRecordMixin
from .altium_serializer import (
    AltiumSerializer,
    Fields,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from .altium_sch_record_helpers import (
    _RecordFields,
    detect_case_mode_method_from_dotted_uppercase_fields,
)
from ._sch_paint_source_context import _PaintSourceContext
from .altium_text_metrics import (
    _measure_managed_gdi_typographic_bounds,
)


def _managed_label_width_internal(
    ctx: _PaintSourceContext,
    text: str,
    fallback_width: float,
    *,
    font_id: int,
    font_name: str,
    font_size_px: float,
    bold: bool,
    italic: bool,
) -> int:
    font_spec = (
        None if ctx.font_manager is None else ctx.font_manager.get_font_info(font_id)
    )
    if font_spec is None:
        return round(fallback_width * 100_000)
    width, _ = _measure_managed_gdi_typographic_bounds(
        text,
        font_size_px,
        font_name,
        bold=bold,
        italic=italic,
        source_size=float(font_spec.get("size", 10) or 10),
        coordinate_scale=100_000,
    )
    return round(width * 100_000)


def _label_horizontal_offset(
    ctx: _PaintSourceContext,
    text: str,
    text_width: float,
    h_align: int,
    *,
    font_id: int,
    font_name: str,
    font_size_px: float,
    bold: bool,
    italic: bool,
) -> float:
    """Resolve released or managed-staged horizontal label alignment."""
    if h_align == 0:
        return 0.0
    if not ctx._paint_ir_staging:
        return text_width / 2.0 if h_align == 1 else text_width
    width_internal = _managed_label_width_internal(
        ctx,
        text,
        text_width,
        font_id=font_id,
        font_name=font_name,
        font_size_px=font_size_px,
        bold=bold,
        italic=italic,
    )
    return (
        (width_internal // 2) / 100_000.0
        if h_align == 1
        else width_internal / 100_000.0
    )


class AltiumSchLabel(SingleFontBindableRecordMixin, SchGraphicalObject):
    """
    Altium text label record.

    Common text element in symbols with font, orientation, and justification.

    font_id enforces integer type at assignment.
    """

    # Integer fields with type enforcement
    font_id = IntField(default=1)

    def __init__(self) -> None:
        super().__init__()
        self.color = TEXT_COLOR
        self.area_color = GRAPHICAL_FILL_COLOR
        self._init_family_dynamic_unique_id()
        self._init_single_font_binding()
        self.text: str = "Text"
        self.font_id = 1  # Descriptor handles type enforcement
        self.orientation: TextOrientation = TextOrientation.DEGREES_0
        self.justification: TextJustification = TextJustification.BOTTOM_LEFT
        self.is_mirrored: bool = False
        self.is_hidden: bool = False
        self.url: str = ""
        # Track which fields were present
        self._has_text: bool = False
        self._has_font_id: bool = False
        self._has_orientation: bool = False
        self._has_justification: bool = False
        self._has_url: bool = False
        self._used_utf8_text: bool = False
        self._used_utf8_url: bool = False
        self._capture_graphical_source_state()
        self._capture_label_source_state()

    def _capture_label_source_state(self) -> None:
        self._source_text = self.text
        self._source_font_id = int(self.font_id)
        self._source_orientation = self.orientation
        self._source_justification = self.justification
        self._source_is_mirrored = self.is_mirrored
        self._source_url = self.url

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.LABEL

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
        super().parse_from_record(record)
        self._font_manager = font_manager
        self._public_font_spec = None

        # Use serializer for field reading (case-insensitive)
        s = AltiumSerializer()
        r = self._record
        self._parse_family_dynamic_unique_id(s, record)

        # Parse text fields with presence tracking
        self.text, self._has_text, self._used_utf8_text = read_dynamic_string_field(
            s,
            record,
            r,
            Fields.TEXT,
            default="",
        )
        # Use read_font_id for translation support
        font_id_val, self._has_font_id = s.read_font_id(
            record, Fields.FONT_ID, font_manager, default=1
        )
        self.font_id = font_id_val  # Descriptor handles int conversion

        orientation_val, self._has_orientation = s.read_int(
            record, Fields.ORIENTATION, default=0
        )
        self.orientation = saved_byte_enum(
            TextOrientation, orientation_val, "Orientation", TextOrientation.DEGREES_0
        )

        justification_val, self._has_justification = s.read_int(
            record, Fields.JUSTIFICATION, default=0
        )
        self.justification = saved_byte_enum(
            TextJustification,
            justification_val,
            "Justification",
            TextJustification.BOTTOM_LEFT,
        )

        # Parse boolean properties
        self.is_mirrored, _ = s.read_bool(record, Fields.IS_MIRRORED, default=False)
        self.url, self._has_url, self._used_utf8_url = read_dynamic_string_field(
            s,
            record,
            r,
            Fields.URL,
            default="",
        )
        self.is_hidden = False
        self._apply_imported_color_defaults(area_color=False)
        self._apply_nonpersisted_area_color_default()
        self._capture_label_source_state()

    def serialize_to_record(self) -> _RecordFields:
        """
        Serialize to a record.
        """
        self._ensure_bound_public_font_ready()
        record = super().serialize_to_record()

        # Determine case mode from raw record (if present)
        # SchLib uses UPPERCASE, SchDoc uses PascalCase
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)
        raw = self._raw_record
        self._serialize_managed_family_color(
            record, s, Fields.COLOR.canonical, int(self.color or 0)
        )
        self._serialize_label_text(record, s, raw)
        self._serialize_label_style(record, s, raw)
        self._serialize_label_options(record, s, raw)
        self._normalize_synthesized_label_fields(record, s)
        self._serialize_family_dynamic_unique_id(record, s)
        return self._order_authored_graphical_fields(
            record,
            (
                "Location.X",
                "Location.X_Frac",
                "Location.Y",
                "Location.Y_Frac",
                "Orientation",
                "Justification",
                "Color",
                "FontID",
                "Text",
                "IsMirrored",
                "URL",
                "UniqueID",
            ),
        )

    def _serialize_label_text(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        if self._has_text or self.text != self._source_text or raw_record is None:
            if self.text != self._source_text and not self.text:
                self._remove_fields_case_insensitively(record, ["Text", "%UTF8%Text"])
            else:
                write_dynamic_string_field(
                    serializer,
                    record,
                    Fields.TEXT,
                    self.text,
                    raw_record=raw_record,
                    used_utf8_sidecar=self._used_utf8_text,
                    was_present=self._has_text,
                    force=self.text != self._source_text,
                )
        else:
            write_dynamic_string_field(
                serializer,
                record,
                Fields.TEXT,
                "",
                raw_record=raw_record,
                used_utf8_sidecar=False,
                was_present=False,
            )

    def _serialize_label_style(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        font_id = cast(int, self.font_id)

        self._serialize_managed_font_id(
            record,
            serializer,
            Fields.FONT_ID.canonical,
            font_id,
            self._get_fallback_font_manager(),
        )
        self._serialize_managed_family_int(
            record,
            serializer,
            Fields.ORIENTATION.canonical,
            self._saved_enum_code(
                Fields.ORIENTATION, self.orientation, TextOrientation.DEGREES_0
            ),
        )
        self._serialize_managed_family_int(
            record,
            serializer,
            Fields.JUSTIFICATION.canonical,
            self._saved_enum_code(
                Fields.JUSTIFICATION, self.justification, TextJustification.BOTTOM_LEFT
            ),
        )

    def _serialize_label_options(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        self._serialize_managed_family_bool(
            record,
            serializer,
            Fields.IS_MIRRORED.canonical,
            self.is_mirrored,
        )

        if self.url != self._source_url and not self.url:
            self._remove_fields_case_insensitively(record, ["URL", "%UTF8%URL"])
        else:
            write_dynamic_string_field(
                serializer,
                record,
                Fields.URL,
                self.url,
                raw_record=raw_record,
                used_utf8_sidecar=self._used_utf8_url,
                was_present=self._has_url,
                force=self.url != self._source_url,
            )

        if self.record_type not in {
            SchRecordType.SHEET_NAME,
            SchRecordType.FILE_NAME,
            SchRecordType.HARNESS_TYPE,
        }:
            serializer.remove_field(record, Fields.IS_HIDDEN)

    def _normalize_synthesized_label_fields(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
    ) -> None:
        if self._raw_record is None:
            if self.owner_index == 0:
                serializer.remove_field(record, Fields.OWNER_INDEX)
            if self.location.y == 0 and self.location.y_frac == 0:
                serializer.remove_field(record, Fields.LOCATION_Y)
                serializer.remove_field(record, Fields.LOCATION_Y_FRAC)

    _detect_case_mode = detect_case_mode_method_from_dotted_uppercase_fields
