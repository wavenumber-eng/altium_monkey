"""Schematic record model for SchRecordType.PARAMETER_SET."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._sch_source_admission import _SourceAdmission

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager
    from ._sch_native_bounds import _NativeSchBounds
    from ._sch_paint_source_context import (
        _PaintSourceContext,
        _ParameterSetRenderBudget,
    )

from .altium_sch_enums import ParameterSetStyle, Rotation90
from .altium_record_types import (
    saved_byte_enum,
    SchGraphicalObject,
    SchRecordType,
)
from ._sch_managed_defaults import DIRECTIVE_COLOR, GRAPHICAL_FILL_COLOR
from .altium_serializer import (
    AltiumSerializer,
    Fields,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from .altium_sch_record_helpers import (
    RotatedLocalPointMixin,
    detect_case_mode_from_uppercase_fields,
)
from .altium_text_semantics import altium_name_key


_IMPORTED_DIRECTIVE_COLOR = 0xFFBF00

_GeometryCoord = Callable[[float, float], tuple[float, float]]


@dataclass(frozen=True, slots=True)
class _ParameterSetGeometryState:
    differential_pair: bool
    display_string: str
    imported: bool
    source_color: int
    gated_out: bool
    has_effective_document: bool
    bounds: _NativeSchBounds


def _transform_trace_points(
    record: RotatedLocalPointMixin,
    x: float,
    y: float,
    points: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    return [
        record._transform_local_point(x, y, point_x, point_y)
        for point_x, point_y in points
    ]


class AltiumSchParameterSet(RotatedLocalPointMixin, SchGraphicalObject):
    """Parameter-set directive with ordered child parameters."""

    def __init__(self) -> None:
        super().__init__()
        self.color = DIRECTIVE_COLOR
        self.area_color = GRAPHICAL_FILL_COLOR
        self._init_family_dynamic_unique_id()
        self._geometry_stroke_width_px = 1.0
        self._geometry_tiny_stroke_width_px = 0.33333
        self._geometry_font_size_px = 577.9188842773438 / 64.0
        self.name: str = "Parameter Set"
        self.orientation: Rotation90 = Rotation90.DEG_0
        self.style: ParameterSetStyle = ParameterSetStyle.LARGE
        # Draw-object state is request-local editor state and is never serialized.
        self._draw_disabled = False
        self._draw_dimmed = False
        self._draw_compilation_masked = False
        self._draw_editable_in_current_view = True
        # Track field presence
        self._has_name: bool = False
        self._used_utf8_name: bool = False
        self._has_orientation: bool = False
        self._has_style: bool = False
        # Child parameters (populated by hierarchy builder)
        self.parameters: list = []
        self._capture_graphical_source_state()
        self._capture_parameter_set_source_state()

    def _capture_parameter_set_source_state(self) -> None:
        self._source_name = self.name
        self._source_orientation = self.orientation
        self._source_style = self.style

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.PARAMETER_SET

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        super().parse_from_record(record, font_manager)
        s = AltiumSerializer()
        r = self._record
        self._parse_family_dynamic_unique_id(s, record)

        # Parameter set name
        self.name, self._has_name, self._used_utf8_name = read_dynamic_string_field(
            s,
            record,
            r,
            Fields.NAME,
            default="",
        )

        # Orientation (0-3)
        orientation_val, self._has_orientation = s.read_int(
            record, Fields.ORIENTATION, default=0
        )
        self.orientation = saved_byte_enum(
            Rotation90, orientation_val, "Orientation", Rotation90.DEG_0
        )

        # Display style
        style_val, self._has_style = s.read_int(record, Fields.STYLE, default=0)
        self.style = saved_byte_enum(
            ParameterSetStyle, style_val, "Style", ParameterSetStyle.LARGE
        )
        self._apply_imported_color_defaults(area_color=False)
        self._apply_nonpersisted_area_color_default()
        self._capture_parameter_set_source_state()

    def serialize_to_record(self) -> dict[str, Any]:
        record = super().serialize_to_record()
        mode = detect_case_mode_from_uppercase_fields(self._raw_record)
        s = AltiumSerializer(mode)
        raw = self._raw_record

        self._serialize_managed_family_color(
            record, s, Fields.COLOR.canonical, int(self.color or 0)
        )

        if self.name != self._source_name and not self.name:
            self._remove_fields_case_insensitively(record, ["Name", "%UTF8%Name"])
        else:
            write_dynamic_string_field(
                s,
                record,
                Fields.NAME,
                self.name,
                raw_record=raw,
                used_utf8_sidecar=self._used_utf8_name,
                was_present=self._has_name,
                force=self.name != self._source_name,
            )
        if self._has_orientation or self.orientation != self._source_orientation:
            s.write_int(
                record,
                Fields.ORIENTATION,
                self._saved_enum_code(
                    Fields.ORIENTATION, self.orientation, Rotation90.DEG_0
                ),
                raw,
                force=self.orientation != self._source_orientation,
            )
        if self._has_style or self.style != self._source_style:
            s.write_int(
                record,
                Fields.STYLE,
                self._saved_enum_code(
                    Fields.STYLE, self.style, ParameterSetStyle.LARGE
                ),
                raw,
                force=self.style != self._source_style,
            )
        self._serialize_family_dynamic_unique_id(record, s)
        return self._order_authored_graphical_fields(
            record,
            (
                "Location.X",
                "Location.X_Frac",
                "Location.Y",
                "Location.Y_Frac",
                "Color",
                "Orientation",
                "Name",
                "Style",
                "UniqueID",
            ),
        )

    def is_differential_pair(self) -> bool:
        """Test the first matching DifferentialPair child's untrimmed text."""
        return self._source_is_differential_pair(_SourceAdmission())

    def _source_is_differential_pair(
        self,
        source_admission: _SourceAdmission,
        budget: "_ParameterSetRenderBudget | None" = None,
    ) -> bool:
        from .altium_record_sch__parameter import AltiumSchParameter

        for param in source_admission.children(self, self.parameters):
            # The managed object-set filter excludes image and designator kinds.
            if type(param) is not AltiumSchParameter:
                continue
            if budget is not None:
                budget.reserve_text_characters(len(param.name))
            if altium_name_key(param.name) == "DIFFERENTIALPAIR":
                if budget is not None:
                    budget.reserve_text_characters(len(param.text))
                return altium_name_key(param.text) == "TRUE"
        return False

    def _get_display_string(self, ctx: "_PaintSourceContext | None" = None) -> str:
        """Return the label after the managed evaluator/preference gates."""
        # Child parameters define directives; they are not fallback label text.
        if (
            ctx is None
            or not ctx.owner_document_present
            or not ctx.options.convert_special_strings
            or not self.name.startswith("=")
        ):
            return self.name
        resolved = ctx.substitute_parameters(self.name)
        if not resolved and ctx.options.replace_empty_value_with_name:
            return self.name
        return resolved

    def _rotate_svg_offset(self, dx: float, dy: float) -> tuple[float, float]:
        """
        Rotate a local SVG-space offset using schematic 90-degree orientation.
        """
        match self.orientation:
            case Rotation90.DEG_0:
                return dx, dy
            case Rotation90.DEG_90:
                return dy, -dx
            case Rotation90.DEG_180:
                return -dx, -dy
            case Rotation90.DEG_270:
                return -dy, dx

        return dx, dy

    def _derive_diffpair_shadow_color(
        self, color: int, doc_area_color: int = 0xFFFFFF
    ) -> str:
        """
        Derive muted shadow color for diffpair traces from directive color.

        Implements Altium's exact algorithm: the colour darkened by 128, then
        modified by 64 against the document area colour.

        Darkening subtracts its amount from each channel (min 0); modifying blends
        the colour toward the background by a percentage:
          result = color + (bgColor - color) * percent / 100

        Args:
            color: Altium BGR color value
            doc_area_color: Document area background color (default white)

        Returns:
            Hex color string for shadow
        """
        # Extract RGB from BGR format
        b = (color >> 16) & 0xFF
        g = (color >> 8) & 0xFF
        r = color & 0xFF

        # Step 1: darken by 128 - subtract 128 from each channel, min 0
        r_dark = max(0, r - 128)
        g_dark = max(0, g - 128)
        b_dark = max(0, b - 128)

        # Document area color (typically white)
        doc_r = doc_area_color & 0xFF
        doc_g = (doc_area_color >> 8) & 0xFF
        doc_b = (doc_area_color >> 16) & 0xFF

        # Step 2: ModifyColor(64, darkColor, docAreaColor)
        # result = darkColor + (docAreaColor - darkColor) * 64 / 100
        r_out = r_dark + (doc_r - r_dark) * 64 // 100
        g_out = g_dark + (doc_g - g_dark) * 64 // 100
        b_out = b_dark + (doc_b - b_dark) * 64 // 100

        return f"#{r_out:02X}{g_out:02X}{b_out:02X}"

    @staticmethod
    def _painter_pen_color(ctx: "_PaintSourceContext", color_raw: int) -> int:
        from ._altium_record_sch__harness_layout import _harness_state_gray_level
        from ._sch_paint_source_context import _SourcePaintColorMode

        if ctx.options.is_metafile:
            if ctx.options.paint_color_mode is _SourcePaintColorMode.GRAYSCALE:
                return _harness_state_gray_level(color_raw)
            if ctx.options.paint_color_mode is _SourcePaintColorMode.MONOCHROME:
                return 0
        if ctx.options.emphasize:
            return 0x0000FF
        return color_raw

    @staticmethod
    def _painter_text_color(ctx: "_PaintSourceContext", color_raw: int) -> int:
        from ._altium_record_sch__harness_layout import _harness_state_gray_level
        from ._sch_paint_source_context import _SourcePaintColorMode

        if ctx.options.paint_color_mode is _SourcePaintColorMode.MONOCHROME:
            return 0
        if not ctx.options.is_metafile:
            return color_raw
        if ctx.options.paint_color_mode is _SourcePaintColorMode.GRAYSCALE:
            return _harness_state_gray_level(color_raw)
        return color_raw

    def _capture_geometry_state(
        self, ctx: _PaintSourceContext
    ) -> _ParameterSetGeometryState:
        differential_pair = self._source_is_differential_pair(
            ctx._source_admission,
            ctx._parameter_set_work_budget,
        )
        ctx._parameter_set_work_budget.reserve_text_characters(len(self.name))
        display_string = "" if differential_pair else self._get_display_string(ctx)
        imported = ctx._parameter_set_is_imported(self)
        gated_out = ctx.options.is_metafile and not ctx.options.metafile_parameter_sets
        has_document = bool(ctx.owner_document_present)
        self._reserve_geometry_text_work(
            ctx,
            display_string,
            differential_pair=differential_pair,
            imported=imported,
            gated_out=gated_out,
            has_document=has_document,
        )
        bounds = self._geometry_bounds(
            ctx,
            differential_pair=differential_pair,
            display_string=display_string,
            has_document=has_document,
        )
        state = _ParameterSetGeometryState(
            differential_pair,
            display_string,
            imported,
            self._geometry_source_color(ctx, imported),
            gated_out,
            has_document,
            bounds,
        )
        ctx._parameter_set_work_budget.reserve_operations(
            self._geometry_raw_operation_count(ctx, state) + 8
        )
        return state

    def _reserve_geometry_text_work(
        self,
        ctx: _PaintSourceContext,
        display_string: str,
        *,
        differential_pair: bool,
        imported: bool,
        gated_out: bool,
        has_document: bool,
    ) -> None:
        measure_count = self._geometry_text_measure_count(
            ctx,
            differential_pair=differential_pair,
            gated_out=gated_out,
            has_document=has_document,
        )
        marker_characters = int(
            imported and differential_pair and not gated_out and has_document
        )
        info_characters = int(
            not differential_pair
            and not gated_out
            and self.style != ParameterSetStyle.TINY
            and not ctx.options.optimized
        )
        ctx._parameter_set_work_budget.reserve_text_characters(
            len(display_string) * measure_count + marker_characters + info_characters
        )

    def _geometry_bounds(
        self,
        ctx: _PaintSourceContext,
        *,
        differential_pair: bool,
        display_string: str,
        has_document: bool,
    ) -> _NativeSchBounds:
        from ._altium_record_sch__harness_layout import _harness_internal_location
        from ._altium_sch_component_bounds import (
            _parameter_set_bounds_from_state,
            _portable_string_bounds,
        )

        return _parameter_set_bounds_from_state(
            _harness_internal_location(self.location),
            self.orientation,
            self.style,
            has_effective_document=has_document,
            differential_pair=differential_pair,
            display_string=display_string,
            measure=lambda location, text, font_id: _portable_string_bounds(
                ctx, location, text, font_id
            ),
            max_text_characters=ctx.options.max_parameter_set_text_characters,
        )

    def _geometry_source_color(self, ctx: _PaintSourceContext, imported: bool) -> int:
        if imported:
            return _IMPORTED_DIRECTIVE_COLOR
        if ctx.line_color_override is not None:
            return int(ctx.line_color_override)
        return int(self.color) if self.color is not None else 0

    def _geometry_text_measure_count(
        self,
        ctx: _PaintSourceContext,
        *,
        differential_pair: bool,
        gated_out: bool,
        has_document: bool,
    ) -> int:
        if differential_pair:
            return 0
        bounds_measurements = (
            int(has_document and self.style == ParameterSetStyle.LARGE) * 2
        )
        return bounds_measurements + int(not gated_out)

    def _geometry_raw_operation_count(
        self,
        ctx: _PaintSourceContext,
        state: _ParameterSetGeometryState,
    ) -> int:
        if state.gated_out or (
            state.differential_pair and not state.has_effective_document
        ):
            return 0
        if state.differential_pair:
            return 7 if state.imported else 6
        visible = self.style != ParameterSetStyle.TINY and not ctx.options.optimized
        return 2 + int(visible) * (1 + int(bool(state.display_string)))

    def _diffpair_trace_points(
        self, x: float, y: float
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        upper = _transform_trace_points(
            self,
            x,
            y,
            [
                (5.0, -7.5),
                (9.0, -7.5),
                (11.0, -9.5),
                (15.0, -9.5),
                (17.0, -7.5),
                (21.0, -7.5),
            ],
        )
        lower = _transform_trace_points(
            self,
            x,
            y,
            [
                (5.0, -5.0),
                (9.0, -5.0),
                (11.0, -3.0),
                (15.0, -3.0),
                (17.0, -5.0),
                (21.0, -5.0),
            ],
        )
        return upper, lower

    def _standard_text_positions(
        self,
        x: float,
        y: float,
        info_size: tuple[float, float],
        label_size: tuple[float, float],
    ) -> tuple[tuple[float, float], tuple[float, float]]:
        info_width, info_height = info_size
        label_width, label_height = label_size
        managed_label_width = int(label_width * 100_000) / 100_000
        label_half_height = (int(label_height * 100_000) // 2) / 100_000
        positions = {
            Rotation90.DEG_0: (
                (x + 12.0 - info_width / 2.0, y + 5.0 - info_height),
                (x + 20.0, y + label_half_height - label_height),
            ),
            Rotation90.DEG_90: (
                (x - info_width / 2.0, y - 7.0 - info_height),
                (x - label_width / 2.0, y - 20.0 - label_height),
            ),
            Rotation90.DEG_180: (
                (x - 12.0 - info_width / 2.0, y + 5.0 - info_height),
                (
                    x - 20.0 - managed_label_width,
                    y + label_half_height - label_height,
                ),
            ),
            Rotation90.DEG_270: (
                (x - info_width / 2.0, y + 17.0 - info_height),
                (x - label_width / 2.0, y + 20.0),
            ),
        }
        return positions[self.orientation]

    def __repr__(self) -> str:
        return (
            f"<AltiumSchParameterSet name='{self.name}' "
            f"style={self.style.name} orientation={self.orientation.value * 90}deg>"
        )
