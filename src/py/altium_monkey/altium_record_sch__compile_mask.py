"""Schematic record model for SchRecordType.COMPILE_MASK."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_record_sch__rectangle import AltiumSchRectangle
from ._sch_managed_defaults import (
    COMPILE_MASK_BORDER_COLOR,
    COMPILE_MASK_FILL_COLOR,
)
from .altium_record_types import (
    SchRecordType,
)
from .altium_serializer import AltiumSerializer, Fields
from .altium_sch_record_helpers import (
    derive_triangle_indicator_colors,
    detect_case_mode_from_uppercase_fields,
    fill_indicator_color_from_area_color,
)


class AltiumSchCompileMask(AltiumSchRectangle):
    """
    COMPILE_MASK record.

    Compile mask region to exclude from DRC.
    Inherits from RECTANGLE.
    """

    def __init__(self) -> None:
        super().__init__()
        self.color = COMPILE_MASK_BORDER_COLOR
        self.area_color = COMPILE_MASK_FILL_COLOR
        self._init_family_dynamic_unique_id()
        self.is_solid = True
        self.transparent = True  # Default for compile masks
        self.is_collapsed: bool = False
        # Track field presence
        self._has_collapsed: bool = False
        self._source_collapsed: bool = self.is_collapsed
        self._capture_graphical_source_state()

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.COMPILE_MASK

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        """
        Parse compile mask record, including Collapsed field.
        """
        super().parse_from_record(record, font_manager)

        # Use serializer for field reading
        s = AltiumSerializer()
        self._parse_family_dynamic_unique_id(s, record)

        # Parse collapsed state (field is 'Collapsed')
        self.is_collapsed, self._has_collapsed = s.read_bool(
            record, Fields.COLLAPSED, default=False
        )
        self._source_collapsed = self.is_collapsed

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize compile mask record, including Collapsed field.
        """
        record = super().serialize_to_record()

        # Determine case mode from raw record
        mode = detect_case_mode_from_uppercase_fields(
            self._raw_record,
            ignore_record=True,
        )
        s = AltiumSerializer(mode)

        self._serialize_managed_family_color(
            record, s, Fields.COLOR.canonical, int(self.color or 0)
        )
        self._serialize_managed_family_color(
            record, s, Fields.AREA_COLOR.canonical, int(self.area_color or 0)
        )

        self._serialize_managed_family_bool(
            record, s, Fields.COLLAPSED.canonical, self.is_collapsed
        )
        self._serialize_family_dynamic_unique_id(record, s)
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
                "Color",
                "AreaColor",
                "Collapsed",
                "LineWidth",
            ),
        )

    def _render_dashed_border(
        self,
        min_x: float,
        min_y: float,
        max_x: float,
        max_y: float,
        stroke: str,
        stroke_width: float,
        is_hairline: bool,
    ) -> list[str]:
        """
        Render dashed border as individual line segments.

        Native Altium renders dashed borders as separate line elements rather than
        using stroke-dasharray. This ensures proper dash alignment at corners.

        Args:
            min_x, min_y, max_x, max_y: Rectangle bounds
            stroke: Stroke color
            stroke_width: Stroke width in pixels
            is_hairline: True if using hairline (0.5px) stroke

        Returns:
            List of SVG line elements
        """
        elements = []

        # Dash pattern parameters. Hairline uses the baseline dash/gap pair,
        # and thicker lines scale proportionally.
        if is_hairline:
            dash_length = 3.125
            gap_length = 1.875
            stroke_attr = 'stroke-width="0.5px" vector-effect="non-scaling-stroke"'
        else:
            # Scale dash pattern with line width
            scale_factor = stroke_width / 0.5
            dash_length = 3.125 * scale_factor
            gap_length = 1.875 * scale_factor
            stroke_attr = f'stroke-width="{stroke_width:.0f}px"'

        period = dash_length + gap_length

        # Helper to render dashed line
        def render_dashed_line(x1: float, y1: float, x2: float, y2: float) -> list[str]:
            lines = []
            length = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
            if length == 0:
                return lines

            # Direction vector
            dx = (x2 - x1) / length
            dy = (y2 - y1) / length

            # Generate dash segments
            pos = 0.0
            while pos < length:
                # Dash start and end
                dash_start = pos
                dash_end = min(pos + dash_length, length)

                # Coordinates
                sx = x1 + dx * dash_start
                sy = y1 + dy * dash_start
                ex = x1 + dx * dash_end
                ey = y1 + dy * dash_end

                lines.append(
                    f'<line x1="{sx}" y1="{sy}" x2="{ex}" y2="{ey}" '
                    f'stroke="{stroke}" {stroke_attr}/>'
                )

                pos += period

            return lines

        # Render all four edges (clockwise from top edge)
        # Top edge: left to right
        elements.extend(render_dashed_line(min_x, min_y, max_x, min_y))
        # Right edge: top to bottom
        elements.extend(render_dashed_line(max_x, min_y, max_x, max_y))
        # Bottom edge: right to left
        elements.extend(render_dashed_line(max_x, max_y, min_x, max_y))
        # Left edge: bottom to top
        elements.extend(render_dashed_line(min_x, max_y, min_x, min_y))

        return elements

    def _render_collapse_triangle(
        self, min_x: float, min_y: float, stroke: str, is_collapsed: bool
    ) -> list[str]:
        """
        Render collapse indicator triangle.

        For compile masks, native Altium renders both STROKE and FILL.
        Small triangle in top-left corner indicating collapsed/expanded state.

        Args:
            min_x, min_y: Top-left corner of rectangle
            stroke: Border color for deriving triangle colors
            is_collapsed: True if collapsed (triangle points down)

        Returns:
            List of SVG polygon elements
        """
        elements = []

        # Triangle position (offset 1px from corner)
        base_x = min_x + 1
        base_y = min_y + 9

        # Triangle vertices (8px wide, 7px tall)
        if is_collapsed:
            # Pointing down (inverted)
            p1 = f"{base_x},{base_y - 8}"
            p2 = f"{base_x + 8},{base_y - 8}"
            p3 = f"{base_x + 4},{base_y - 1}"
        else:
            # Pointing up (normal)
            p1 = f"{base_x},{base_y}"
            p2 = f"{base_x + 8},{base_y}"
            p3 = f"{base_x + 4},{base_y - 7}"

        points = f"{p1} {p2} {p3}"

        # Derive triangle colors from border color
        triangle_stroke, triangle_fill = self._derive_triangle_colors(stroke)

        # Stroke outline
        elements.append(
            f'<polygon points = "{points}" stroke="{triangle_stroke}" '
            f'stroke-width="0.5px" vector-effect="non-scaling-stroke"/>'
        )

        # Fill
        elements.append(
            f'<polygon points = "{points}" fill="{triangle_fill}" fill-opacity="1"/>'
        )

        return elements

    def _derive_triangle_colors(self, border_color: str) -> tuple[str, str]:
        return derive_triangle_indicator_colors(
            border_color, area_color=self.area_color
        )

    def _get_fill_indicator_color(self) -> str:
        return fill_indicator_color_from_area_color(self.area_color)

    def __repr__(self) -> str:
        return f"<AltiumSchCompileMask ({self.location.x},{self.location.y})->({self.corner.x},{self.corner.y})>"
