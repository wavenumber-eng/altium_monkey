"""Schematic record model for SchRecordType.DESIGNATOR."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_types import (
    saved_byte_enum,
    CoordPoint,
    ReadOnlyState,
    SchRecordType,
    TextJustification,
    TextOrientation,
)
from ._sch_managed_defaults import TEXT_COLOR
from .altium_record_sch__parameter import AltiumSchParameter
from .altium_serializer import (
    AltiumSerializer,
    Fields,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from .altium_sch_record_helpers import (
    _RecordFields,
    detect_case_mode_method_from_dotted_uppercase_fields,
    serialize_present_coord_point,
)
from ._sch_paint_source_context import _PaintSourceContext, modify_color
from .altium_text_metrics import (
    measure_text_width,
)

# Altium LabelTextSuperscriptGap (20 mil) between a label and its superscript.
SUPERSCRIPT_GAP_PX = 2.0


def superscript_point_size(point_size: float) -> int:
    """Return the point size Altium draws a label's superscript at."""
    return int(point_size * 2 / 3.0 + 1e-6)


class AltiumSchDesignator(AltiumSchParameter):
    """
    Altium component designator record.

    The reference designator text (e.g., "U1", "R5").
    """

    def __init__(self) -> None:
        super().__init__()
        self._init_single_font_binding()
        self.location = CoordPoint()
        self.name: str = "Designator"
        self._text: str = "*"
        self.font_id: int = 1
        self.orientation: TextOrientation = TextOrientation.DEGREES_0
        self.justification: TextJustification = TextJustification.BOTTOM_LEFT
        self.is_hidden: bool = False
        self.is_mirrored: bool = False
        self.color: int | None = TEXT_COLOR
        self.read_only_state: ReadOnlyState = ReadOnlyState.NAME
        self.auto_position: bool = True
        # Track which fields were present
        self._has_location_x: bool = False
        self._has_location_y: bool = False
        self._has_name: bool = False
        self._has_text: bool = False
        self._used_utf8_text: bool = False
        self._has_font_id: bool = False
        self._has_orientation: bool = False
        self._has_justification: bool = False
        self._has_is_hidden: bool = False
        self._has_is_mirrored: bool = False
        self._has_read_only_state: bool = False
        self._has_auto_position: bool = False
        self._has_color: bool = False
        self._capture_designator_source_state()

    def _capture_designator_source_state(self) -> None:
        self._source_name = self.name
        self._source_text = self.text
        self._source_font_id = self.font_id
        self._source_orientation = self.orientation
        self._source_justification = self.justification
        self._source_is_hidden = self.is_hidden
        self._source_is_mirrored = self.is_mirrored
        self._source_color = self.color
        self._source_read_only_state = self.read_only_state
        self._source_auto_position = self.auto_position

    @staticmethod
    def _sanitize_text(text: str) -> str:
        return text.replace("\b", "")

    @property
    def text(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride]
        # Designators retain their legacy backspace-sanitizing property while
        # sharing Parameter's full V5 field model.
        return self._text

    @text.setter
    def text(self, value: str) -> None:  # pyright: ignore[reportIncompatibleVariableOverride]
        self._text = self._sanitize_text(str(value))

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.DESIGNATOR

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

        # Parse location with presence tracking
        loc_x, loc_x_frac, self._has_location_x = s.read_coord(record, "Location", "X")
        loc_y, loc_y_frac, self._has_location_y = s.read_coord(record, "Location", "Y")
        self.location = CoordPoint(loc_x, loc_y, loc_x_frac, loc_y_frac)

        # Core fields
        # Altium reads Name through its parameter list, where a %UTF8% pair
        # replaces the ordinary pair (Altium's %UTF8% field read).
        self.name, self._has_name, self._used_utf8_name = read_dynamic_string_field(
            s, record, r, Fields.NAME, default=""
        )
        text_value, self._has_text, self._used_utf8_text = read_dynamic_string_field(
            s,
            record,
            r,
            Fields.TEXT,
            default="",
        )
        self._text = self._sanitize_text(text_value)
        # Use read_font_id for translation support
        self.font_id, self._has_font_id = s.read_font_id(
            record, Fields.FONT_ID, font_manager, default=1
        )
        orient_val, self._has_orientation = s.read_int(
            record, Fields.ORIENTATION, default=0
        )
        self.orientation = saved_byte_enum(
            TextOrientation, orient_val, "Orientation", TextOrientation.DEGREES_0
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
        self.is_hidden, self._has_is_hidden = s.read_bool(
            record, Fields.IS_HIDDEN, default=False
        )
        self.is_mirrored, self._has_is_mirrored = s.read_bool(
            record, Fields.IS_MIRRORED, default=False
        )

        # Color field
        color_val, self._has_color = s.read_color(record, Fields.COLOR, default=0)
        self.color = color_val

        # ReadOnlyState (0=None, 1=Name, 2=Value, 3=NameAndValue)
        ro_val, self._has_read_only_state = s.read_int(
            record, Fields.READ_ONLY_STATE, default=0
        )
        self.read_only_state = saved_byte_enum(
            ReadOnlyState, ro_val, "ReadOnlyState", ReadOnlyState.NONE
        )

        _, _ = s.read_bool(
            record,
            Fields.NOT_AUTO_POSITION,
            default=False,
        )
        override_not_auto_position, has_override_not_auto_position = s.read_bool(
            record,
            Fields.OVERRIDE_NOT_AUTO_POSITION,
            default=False,
        )
        self._has_auto_position = has_override_not_auto_position
        self.auto_position = not override_not_auto_position
        self._capture_designator_source_state()

    def serialize_to_record(self) -> _RecordFields:
        """
        Serialize to a record.
        """
        self._ensure_bound_public_font_ready()
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = self._detect_case_mode()
        s = AltiumSerializer(mode)
        raw = self._raw_record
        self._serialize_designator_position_and_text(record, s, raw)
        self._serialize_designator_style(record, s, raw)
        self._serialize_designator_visibility(record, s, raw)
        self._serialize_designator_state(record, s, raw)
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
                "IsHidden",
                "Text",
                "ParamType",
                "Name",
                "ShowName",
                "ReadOnlyState",
                "UniqueID",
                "Description",
                "NotAllowLibrarySynchronize",
                "NotAllowDatabaseSynchronize",
                "NotAutoPosition",
                "IsMirrored",
                "TextHorzAnchor",
                "TextVertAnchor",
                "IsImageParameter",
                "OverrideNotAutoPosition",
            ),
        )

    def _serialize_designator_position_and_text(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        serialize_present_coord_point(
            record,
            serializer,
            raw_record,
            self.location,
            prefix="Location",
            has_x=self._has_location_x,
            has_y=self._has_location_y,
        )
        self._serialize_designator_text(record, serializer, raw_record)

    def _serialize_designator_text(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        # An unchanged Name and its %UTF8% pair stay exactly as read; an edit
        # rewrites both, so a stale sidecar cannot shadow the new name.
        if self.name != self._source_name or raw_record is None:
            write_dynamic_string_field(
                serializer,
                record,
                Fields.NAME,
                self.name,
                raw_record=raw_record,
                used_utf8_sidecar=self._used_utf8_name,
                was_present=self._has_name,
                force=True,
            )

        text_value = self._sanitize_text(self.text)
        if self._has_text or text_value != self._source_text or raw_record is None:
            write_dynamic_string_field(
                serializer,
                record,
                Fields.TEXT,
                text_value,
                raw_record=raw_record,
                used_utf8_sidecar=self._used_utf8_text,
                was_present=self._has_text,
                force=text_value != self._source_text,
            )
        else:
            serializer.remove_field(record, Fields.TEXT)

    def _serialize_designator_style(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        self._serialize_managed_font_id(
            record,
            serializer,
            Fields.FONT_ID.canonical,
            self.font_id,
            self._get_fallback_font_manager(),
        )
        if self._has_orientation or self.orientation != self._source_orientation:
            serializer.write_int(
                record,
                Fields.ORIENTATION,
                self._saved_enum_code(
                    Fields.ORIENTATION, self.orientation, TextOrientation.DEGREES_0
                ),
                raw_record,
                force=self.orientation != self._source_orientation,
            )
        else:
            serializer.remove_field(record, Fields.ORIENTATION)
        if self._has_justification or self.justification != self._source_justification:
            serializer.write_int(
                record,
                Fields.JUSTIFICATION,
                self._saved_enum_code(
                    Fields.JUSTIFICATION,
                    self.justification,
                    TextJustification.BOTTOM_LEFT,
                ),
                raw_record,
                force=self.justification != self._source_justification,
            )
        else:
            serializer.remove_field(record, Fields.JUSTIFICATION)

        self._serialize_managed_optional_int(
            record,
            "COLOR",
            ["Color", "COLOR"],
            self.color,
            self._source_color,
        )

    def _serialize_designator_visibility(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        if self.is_hidden != self._source_is_hidden:
            serializer.write_bool(
                record, Fields.IS_HIDDEN, self.is_hidden, raw_record, force=True
            )
        elif self.is_hidden:
            serializer.write_bool(record, Fields.IS_HIDDEN, self.is_hidden, raw_record)
        else:
            serializer.remove_field(record, Fields.IS_HIDDEN)
        if self.is_mirrored != self._source_is_mirrored:
            serializer.write_bool(
                record, Fields.IS_MIRRORED, self.is_mirrored, raw_record, force=True
            )
        elif self.is_mirrored:
            serializer.write_bool(
                record, Fields.IS_MIRRORED, self.is_mirrored, raw_record
            )
        else:
            serializer.remove_field(record, Fields.IS_MIRRORED)

    def _serialize_designator_state(
        self,
        record: _RecordFields,
        serializer: AltiumSerializer,
        raw_record: _RecordFields | None,
    ) -> None:
        if (
            self._has_read_only_state
            or self.read_only_state != self._source_read_only_state
            or (raw_record is None and self.read_only_state.value != 0)
        ):
            serializer.write_int(
                record,
                Fields.READ_ONLY_STATE,
                self._saved_enum_code(
                    Fields.READ_ONLY_STATE, self.read_only_state, ReadOnlyState.NONE
                ),
                raw_record,
                force=self.read_only_state != self._source_read_only_state,
            )
        else:
            serializer.remove_field(record, Fields.READ_ONLY_STATE)

        if not self.auto_position or self.auto_position != self._source_auto_position:
            serializer.write_bool(
                record,
                Fields.OVERRIDE_NOT_AUTO_POSITION,
                not self.auto_position,
                raw_record,
                force=True,
            )
            serializer.remove_field(record, Fields.NOT_AUTO_POSITION)
        else:
            serializer.remove_field(record, Fields.OVERRIDE_NOT_AUTO_POSITION)
            serializer.remove_field(record, Fields.NOT_AUTO_POSITION)

    _detect_case_mode = detect_case_mode_method_from_dotted_uppercase_fields

    def _display_override_keys(self) -> list[str]:
        keys = [str(self.unique_id)] if self.unique_id else []
        parent_unique_id = str(
            getattr(getattr(self, "parent", None), "unique_id", "") or ""
        )
        if parent_unique_id:
            keys.append(f"component:{parent_unique_id}:designator")
        return keys

    def _display_superscript(
        self, ctx: _PaintSourceContext, override_keys: list[str]
    ) -> str | None:
        """Return the project superscript drawn after this designator."""
        if self.orientation.value != 0:
            # Only unrotated superscripts have captured Altium evidence.
            return None
        return next(
            (
                ctx._designator_superscripts[key]
                for key in override_keys
                if key in ctx._designator_superscripts
            ),
            None,
        )

    def _superscript_scale(self, ctx: _PaintSourceContext) -> float:
        point_size = ctx.get_font_line_height(self.font_id)
        return superscript_point_size(point_size) / point_size

    def _superscript_reserved_width(
        self,
        ctx: _PaintSourceContext,
        superscript: str | None,
        font_size_for_width: float,
    ) -> float:
        """Return the width Altium adds to the label bounds for a superscript."""
        if superscript is None:
            return 0.0
        font_name, _, is_bold, is_italic, _ = ctx.get_font_info(self.font_id)
        return SUPERSCRIPT_GAP_PX + measure_text_width(
            superscript,
            font_size_for_width * self._superscript_scale(ctx),
            font_name,
            bold=is_bold,
            italic=is_italic,
        )

    def _superscript_color(self, ctx: _PaintSourceContext) -> int:
        """Return the record color faded 70% toward the sheet, as Altium does."""
        color = int(self.color) if self.color is not None else 0
        return modify_color(70, color, ctx.sheet_area_color)
