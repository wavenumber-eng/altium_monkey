"""Schematic record model for SchRecordType.NET_LABEL."""

from __future__ import annotations

import math
from enum import IntEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager
    from ._sch_paint_source_context import _PaintSourceContext

from .altium_record_types import (
    saved_byte_enum,
    SchGraphicalObject,
    SchRecordType,
    TextJustification,
    TextOrientation,
)
from ._sch_managed_defaults import GRAPHICAL_FILL_COLOR, NET_LABEL_COLOR
from .altium_sch_binding import SingleFontBindableRecordMixin
from .altium_sch_record_helpers import rotate_point_about_origin
from .altium_serializer import (
    AltiumSerializer,
    CaseMode,
    FieldDef,
    Fields,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from ._sch_paint_source_context import _PaintSourceContext
from .altium_text_metrics import (
    get_baseline_offset,
    measure_text_width,
)


class AltiumSchNetLabel(SingleFontBindableRecordMixin, SchGraphicalObject):
    """
    Net label record.

    Labels attached to wires/nets to assign net names.
    """

    def __init__(self) -> None:
        super().__init__()
        self.color = NET_LABEL_COLOR
        self.area_color = GRAPHICAL_FILL_COLOR
        self._init_family_dynamic_unique_id()
        self._init_single_font_binding()
        self._use_pascal_case: bool = True
        self.text: str = "NetLabel1"
        self.font_id: int = 1
        self.orientation: TextOrientation = TextOrientation.DEGREES_0
        self.justification: TextJustification = TextJustification.BOTTOM_LEFT
        self.is_mirrored: bool = False
        self.is_hidden: bool = False
        self._used_utf8_text: bool = False
        self._has_text: bool = False
        self._has_font_id: bool = False
        self._source_state: tuple[object, ...] = ()
        self._capture_graphical_source_state()

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.NET_LABEL

    def parse_from_record(
        self,
        record: dict[str, Any],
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

        # Detect case mode for round-trip fidelity
        self._use_pascal_case = "Text" in record or "FontID" in record

        # Use serializer for field reading (case-insensitive)
        s = AltiumSerializer()
        r = self._record
        self._parse_family_dynamic_unique_id(s, record)

        self.text, self._has_text, self._used_utf8_text = read_dynamic_string_field(
            s,
            record,
            r,
            Fields.TEXT,
            default="",
        )
        # Use read_font_id for translation support
        self.font_id, self._has_font_id = s.read_font_id(
            record, Fields.FONT_ID, font_manager, default=1
        )
        orient_val, _ = s.read_int(record, Fields.ORIENTATION, default=0)
        self.orientation = saved_byte_enum(
            TextOrientation, orient_val, "Orientation", TextOrientation.DEGREES_0
        )
        justify_val, _ = s.read_int(record, Fields.JUSTIFICATION, default=0)
        self.justification = saved_byte_enum(
            TextJustification,
            justify_val,
            "Justification",
            TextJustification.BOTTOM_LEFT,
        )
        self.is_mirrored, _ = s.read_bool(record, Fields.IS_MIRRORED, default=False)
        # V5 net-label import/export has no IsHidden field. Keep this as
        # runtime presentation state, but do not consume stale raw data.
        self.is_hidden = False
        self._apply_imported_color_defaults(area_color=False)
        self._apply_nonpersisted_area_color_default()
        self._source_state = self._semantic_state()

    def _semantic_state(self) -> tuple[object, ...]:
        return (
            self.text,
            self.font_id,
            self.orientation,
            self.justification,
            self.is_mirrored,
            self.is_hidden,
        )

    def _source_unchanged(self, index: int, value: object) -> bool:
        """
        Whether a parsed record still holds the value it was read with.

        Altium's net label import reads a missing Orientation, Justification,
        or IsMirrored as its default, so an unchanged record keeps its stored
        fields, including explicit defaults such as ORIENTATION=0.
        """
        return (
            self._raw_record is not None
            and bool(self._source_state)
            and value == self._source_state[index]
        )

    def _write_nonzero_int(
        self,
        record: dict[str, Any],
        serializer: AltiumSerializer,
        index: int,
        field: FieldDef,
        value: IntEnum,
    ) -> None:
        if self._source_unchanged(index, value):
            return
        if value.value != 0:
            serializer.write_int(
                record,
                field,
                value.value,
                self._raw_record,
                force=bool(self._source_state),
            )
        else:
            serializer.remove_field(record, field)

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize to a record.
        """
        self._ensure_bound_public_font_ready()
        record = super().serialize_to_record()

        # Determine case mode
        mode = (
            CaseMode.PASCALCASE
            if getattr(self, "_use_pascal_case", False)
            else CaseMode.UPPERCASE
        )
        s = AltiumSerializer(mode)
        raw = self._raw_record
        source_state = self._source_state

        self._serialize_managed_family_color(
            record, s, Fields.COLOR.canonical, int(self.color or 0)
        )

        text_changed = bool(source_state) and self.text != source_state[0]
        if text_changed and not self.text:
            self._remove_fields_case_insensitively(record, ["Text", "%UTF8%Text"])
        elif not self._source_unchanged(0, self.text):
            write_dynamic_string_field(
                s,
                record,
                Fields.TEXT,
                self.text,
                raw_record=raw,
                used_utf8_sidecar=self._used_utf8_text,
                was_present=self._has_text,
                force=text_changed,
            )
        self._serialize_managed_font_id(
            record,
            s,
            Fields.FONT_ID.canonical,
            self.font_id,
            self._get_fallback_font_manager(),
        )
        self._write_nonzero_int(record, s, 2, Fields.ORIENTATION, self.orientation)
        self._write_nonzero_int(record, s, 3, Fields.JUSTIFICATION, self.justification)
        if not self._source_unchanged(4, self.is_mirrored):
            if self.is_mirrored:
                s.write_bool(
                    record,
                    Fields.IS_MIRRORED,
                    self.is_mirrored,
                    raw,
                    force=bool(source_state),
                )
            else:
                s.remove_field(record, Fields.IS_MIRRORED)
        if not self._source_unchanged(5, self.is_hidden):
            s.remove_field(record, Fields.IS_HIDDEN)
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
                "UniqueID",
            ),
        )

    def _compute_text_layout(
        self,
        ctx: "_PaintSourceContext",
        clean_text: str,
        font_name: str,
        font_size_px: float,
        line_height: float,
        is_bold: bool,
        is_italic: bool,
        baseline_x: float,
        baseline_y: float,
    ) -> tuple[float, float, float, float]:
        text_width = measure_text_width(
            clean_text,
            ctx.get_font_size_for_width(self.font_id),
            font_name,
            bold=is_bold,
            italic=is_italic,
        )
        h_offset, v_offset = self._compute_alignment_offsets(
            text_width,
            line_height,
            font_size_px,
            font_name,
        )
        return self._apply_orientation_offsets(
            baseline_x,
            baseline_y,
            h_offset,
            v_offset,
            text_width,
        )

    def _compute_alignment_offsets(
        self,
        text_width: float,
        line_height: float,
        font_size_px: float,
        font_name: str,
    ) -> tuple[float, float]:
        justification = self.justification.value
        h_align = justification % 3
        v_align = justification // 3
        baseline_offset = get_baseline_offset(font_size_px, font_name)

        if h_align == 1:
            h_offset = text_width / 2.0
        elif h_align == 2:
            h_offset = text_width
        else:
            h_offset = 0.0

        if v_align == 0:
            v_offset = baseline_offset
        elif v_align == 1:
            v_offset = -(line_height / 2.0 - baseline_offset)
        elif v_align == 2:
            v_offset = -(line_height - baseline_offset)
        else:
            v_offset = 0.0

        return h_offset, v_offset

    def _apply_orientation_offsets(
        self,
        baseline_x: float,
        baseline_y: float,
        h_offset: float,
        v_offset: float,
        text_width: float,
    ) -> tuple[float, float, float, float]:
        angle = self.orientation.value * 90
        if angle == 0:
            baseline_x -= h_offset
            baseline_y -= v_offset
        elif angle == 90:
            baseline_y += h_offset
            baseline_x -= v_offset
        elif angle == 180:
            baseline_x += h_offset
            baseline_y += v_offset
        elif angle == 270:
            baseline_y -= h_offset
            baseline_x += v_offset
        return baseline_x, baseline_y, text_width, float(-angle)

    def _compute_text_bounds(
        self,
        baseline_x: float,
        baseline_y: float,
        text_width: float,
        text_height: float,
        font_size_px: float,
        rotation_deg: float,
    ) -> tuple[float, float, float, float]:
        baseline_font_size = float(int(font_size_px))
        theta = math.radians(rotation_deg)
        sin_theta = math.sin(theta)
        cos_theta = math.cos(theta)

        def rotate_point(px: float, py: float) -> tuple[float, float]:
            return rotate_point_about_origin(
                px,
                py,
                origin_x=baseline_x,
                origin_y=baseline_y,
                cos_theta=cos_theta,
                sin_theta=sin_theta,
            )

        unrotated_top = baseline_y - baseline_font_size
        corners = [
            rotate_point(baseline_x, unrotated_top),
            rotate_point(baseline_x + text_width, unrotated_top),
            rotate_point(baseline_x + text_width, unrotated_top + text_height),
            rotate_point(baseline_x, unrotated_top + text_height),
        ]
        return (
            min(point[0] for point in corners),
            max(point[0] for point in corners),
            min(point[1] for point in corners),
            max(point[1] for point in corners),
        )
