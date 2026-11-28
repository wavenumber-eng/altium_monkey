"""Private native source context for direct schematic Paint IR."""

from __future__ import annotations

from ._prepared_graphics_metadata import CapturedModifiedDate
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable, Mapping
from dataclasses import InitVar, dataclass, field, replace
from enum import Enum, auto
from typing import TYPE_CHECKING
from . import _sch_parameter_substitution as _parameter_substitution
from .altium_font_resolver import resolve_font_with_style
from ._sch_source_admission import _SourceAdmission
from .altium_text_semantics import altium_name_key
from .altium_record_types import CoordPoint, LineWidth
from .altium_ttf_metrics import get_font_path
from .altium_ttf_metrics import pt_to_px as ttf_pt_to_px

FONT_FALLBACK = "Microsoft Sans Serif"
SEMI_TRANSPARENT_ALPHA = 125
LINE_WIDTH_MILS = {
    LineWidth.SMALLEST: 1.0,
    LineWidth.SMALL: 1.0,
    LineWidth.MEDIUM: 3.0,
    LineWidth.LARGE: 5.0,
}
NATIVE_SYSTEM_STAR_PROJECT_FALLBACKS = {
    "currenttime",
    "currentdate",
    "time",
    "date",
    "documentfullnameandpath",
    "documentfullpathname",
    "documentfullpathandname",
    "documentname",
    "modifieddate",
    "page number",
    "page modify date",
    "pagenumber",
    "pagemodifydate",
}
_NATIVE_FONT_DISPLAY_OVERRIDES: dict[str, dict[str, float | str]] = {
    "old stamper": {
        "display_name": "Microsoft Sans Serif",
        "factor": 0.8835202789306641,
    },
    "mooretronics": {"display_name": "Mooretronics", "factor": 0.9987808227539062},
}
if TYPE_CHECKING:
    from ._altium_sch_component_project_state import _ParameterRenderOverride
    from .altium_font_manager import FontIDManager
    from ._altium_sch_component_overlay import _ComponentOverlayCapture
    from ._altium_sch_component_variant import _ComponentVariantCapture


class _SourcePaintColorMode(Enum):
    """Managed metafile paint-color policy."""

    COLOR = auto()
    GRAYSCALE = auto()
    MONOCHROME = auto()


def altium_to_svg_x(x: int | float, offset_x: float = 0.0, scale: float = 1.0) -> float:
    """
    Convert Altium X coordinate to SVG.

    Args:
        x: Altium X coordinate (in 10-mil units)
        offset_x: Offset to add (in mils)
        scale: Scale factor

    Returns:
        SVG X coordinate (in mils)
    """
    x_mils = x * 10.0
    return (x_mils + offset_x) * scale


def altium_to_svg_y(
    y: int | float, offset_y: float = 0.0, scale: float = 1.0, flip: bool = True
) -> float:
    """
    Convert Altium Y coordinate to SVG.

    Args:
        y: Altium Y coordinate (in 10-mil units)
        offset_y: Offset to add (in mils) - applied BEFORE flip
        scale: Scale factor
        flip: If True, negate Y for SVG coordinate system

    Returns:
        SVG Y coordinate (in mils)
    """
    y_mils = y * 10.0
    if flip:
        return -(y_mils + offset_y) * scale
    return (y_mils + offset_y) * scale


def apply_light(color: int, amount: int) -> int:
    """
    Add brightness to color, as Altium lightens a colour.

        Adds 'amount' to each RGB channel, capped at 255.

        Args:
            color: Win32 BGR color (0x00BBGGRR format)
            amount: Amount to add to each channel

        Returns:
            Modified Win32 BGR color
    """
    r = min(255, (color & 255) + amount)
    g = min(255, (color >> 8 & 255) + amount)
    b = min(255, (color >> 16 & 255) + amount)
    return b << 16 | g << 8 | r


def apply_dark(color: int, amount: int) -> int:
    """
    Subtract brightness from color, as Altium darkens a colour.

        Subtracts 'amount' from each RGB channel, floored at 0.

        Args:
            color: Win32 BGR color (0x00BBGGRR format)
            amount: Amount to subtract from each channel

        Returns:
            Modified Win32 BGR color
    """
    r = max(0, (color & 255) - amount)
    g = max(0, (color >> 8 & 255) - amount)
    b = max(0, (color >> 16 & 255) - amount)
    return b << 16 | g << 8 | r


def modify_color(percent: int, color: int, background_color: int) -> int:
    """
    Blend a Win32 BGR color toward a background color.

    Matches Altium's colour blend of a percentage toward the background.
    """
    from ._sch_managed_numeric import unchecked_i32 as _signed_int32

    result = 0
    for shift in (0, 8, 16):
        channel = color >> shift & 255
        background = background_color >> shift & 255
        product = _signed_int32((background - channel) * percent)
        quotient = abs(product) // 100
        if product < 0:
            quotient = -quotient
        mixed = channel + quotient & 255
        result |= mixed << shift
    return result


class _OperationRenderBudgetMixin:
    max_operations: int
    operations: int

    def _reserve(self, count: int, remaining: int, resource: str) -> None:
        raise NotImplementedError

    def reserve_operations(self, count: int) -> None:
        self._reserve(count, self.max_operations - self.operations, "operation")
        self.operations += count


@dataclass
class _BlanketRenderBudget(_OperationRenderBudgetMixin):
    max_edge_tests: int = 1000000
    max_operations: int = 200000
    max_bounds_sources: int = 1000000
    max_output_bytes: int = 256000000
    edge_tests: int = field(default=0, init=False)
    operations: int = field(default=0, init=False)
    bounds_sources: int = field(default=0, init=False)
    output_bytes: int = field(default=0, init=False)
    failed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        for limit in (
            self.max_edge_tests,
            self.max_operations,
            self.max_bounds_sources,
            self.max_output_bytes,
        ):
            if type(limit) is not int or limit < 0:
                raise ValueError("blanket render limits must be nonnegative integers")

    @classmethod
    def from_options(cls, options: _PaintSourceSettings) -> "_BlanketRenderBudget":
        return cls(
            max_edge_tests=options.max_blanket_edge_tests,
            max_operations=options.max_blanket_operations,
            max_bounds_sources=options.max_blanket_bounds_sources,
            max_output_bytes=options.max_blanket_output_bytes,
        )

    def _reserve(self, count: int, remaining: int, resource: str) -> None:
        if self.failed:
            raise RuntimeError("blanket render budget is unusable after failure")
        if type(count) is not int or count < 0 or count > remaining:
            self.failed = True
            raise ValueError(f"blanket render {resource} limit exceeded")

    def reserve_edge_tests(self, count: int) -> None:
        self._reserve(count, self.max_edge_tests - self.edge_tests, "edge-test")
        self.edge_tests += count

    def preflight_edge_tests(self, count: int) -> None:
        """Validate a candidate scan without publishing a partial charge."""
        self._reserve(count, self.max_edge_tests - self.edge_tests, "edge-test")

    def reserve_render_work(self, *, edge_tests: int, operations: int) -> None:
        """Atomically charge one Blanket's scan and emitted operations."""
        self.preflight_edge_tests(edge_tests)
        self._reserve(operations, self.max_operations - self.operations, "operation")
        self.edge_tests += edge_tests
        self.operations += operations

    def reserve_bounds_sources(self, count: int) -> None:
        self._reserve(
            count, self.max_bounds_sources - self.bounds_sources, "bounds-source"
        )
        self.bounds_sources += count

    def reserve_output_bytes(self, count: int) -> None:
        self._reserve(count, self.max_output_bytes - self.output_bytes, "output-byte")
        self.output_bytes += count


@dataclass
class _ParameterSetRenderBudget(_OperationRenderBudgetMixin):
    max_sources: int = 1000000
    max_text_characters: int = 1000000
    max_operations: int = 200000
    sources: int = field(default=0, init=False)
    text_characters: int = field(default=0, init=False)
    operations: int = field(default=0, init=False)
    failed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        for limit in (self.max_sources, self.max_text_characters, self.max_operations):
            if type(limit) is not int or limit < 0:
                raise ValueError(
                    "parameter-set render limits must be nonnegative integers"
                )

    @classmethod
    def from_options(cls, options: _PaintSourceSettings) -> "_ParameterSetRenderBudget":
        budget = cls(
            max_sources=options.max_parameter_set_sources,
            max_text_characters=options.max_parameter_set_text_characters,
            max_operations=options.max_parameter_set_operations,
        )
        imported_uids = options.constraint_manager_imported_directive_uids
        if type(imported_uids) is not tuple or any(
            (type(unique_id) is not str or not unique_id for unique_id in imported_uids)
        ):
            budget.failed = True
            raise ValueError(
                "constraint-manager imported directive UIDs must be a tuple of nonempty strings"
            )
        budget.reserve_sources(len(imported_uids))
        budget.reserve_text_characters(sum(map(len, imported_uids)))
        return budget

    def _reserve(self, count: int, remaining: int, resource: str) -> None:
        if self.failed:
            raise RuntimeError("parameter-set render budget is unusable after failure")
        if type(count) is not int or count < 0 or count > remaining:
            self.failed = True
            raise ValueError(f"parameter-set render {resource} limit exceeded")

    def reserve_sources(self, count: int) -> None:
        self._reserve(count, self.max_sources - self.sources, "source")
        self.sources += count

    def reserve_text_characters(self, count: int) -> None:
        self._reserve(
            count, self.max_text_characters - self.text_characters, "text-character"
        )
        self.text_characters += count


def _is_managed_horizontal_font(font: Mapping[str, object]) -> bool:
    return (
        str(font.get("name", "")).casefold() == "times new roman"
        and font.get("size") == 10
        and (font.get("rotation") == 0)
        and (not font.get("bold"))
        and (not font.get("italic"))
        and (not font.get("underline"))
        and (not font.get("strikeout"))
    )


@dataclass
class _PaintSourceSettings:
    substitute_parameters: bool = True
    fallback_project_parameters_for_star: bool = True
    is_metafile: bool = False
    metafile_blankets: bool = True
    metafile_parameter_sets: bool = True
    optimized: bool = False
    convert_special_strings: bool = True
    replace_empty_value_with_name: bool = True
    constraint_manager_imported_directive_uids: tuple[str, ...] = ()
    paint_color_mode: _SourcePaintColorMode = _SourcePaintColorMode.COLOR
    emphasize: bool = False
    inverted_objects_editor: bool = False
    expand_component_designators: bool = True
    multipart_naming_method: int = 0
    multipart_separator: str = ":"
    single_slash_negation: bool = False
    max_blanket_edge_tests: int = 1000000
    max_blanket_operations: int = 200000
    max_blanket_bounds_sources: int = 1000000
    max_blanket_output_bytes: int = 256000000
    max_parameter_set_sources: int = 1000000
    max_parameter_set_text_characters: int = 1000000
    max_parameter_set_operations: int = 200000


@dataclass
class _PaintSourceContext:
    """
    Rendering context for schematic SVG emitters.

    Carries transforms, options, placement state, and font access helpers.
    """

    offset_x: float = 0.0
    offset_y: float = 0.0
    scale: float = 1.0
    stroke_scale: float | None = None
    flip_y: bool = True
    sheet_height: float = 0.0
    sheet_width: float = 0.0
    sheet_area_color: int = 16777215
    placement_x: float = 0.0
    placement_y: float = 0.0
    rotation: int = 0
    mirror: bool = False
    show_pins: bool = True
    show_pin_names: bool = True
    show_pin_numbers: bool = True
    _visible_hidden_parameter_ids: frozenset[int] = field(
        default_factory=frozenset, init=False, repr=False
    )
    _source_admission: _SourceAdmission = field(
        default_factory=_SourceAdmission, init=False, repr=False, compare=False
    )
    _component_overlay_capture: "_ComponentOverlayCapture | None" = field(
        default=None, init=False, repr=False, compare=False
    )
    _component_variant_capture: "_ComponentVariantCapture | None" = field(
        default=None, init=False, repr=False, compare=False
    )
    _parameter_render_overrides: "Mapping[int, _ParameterRenderOverride]" = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _geometry_draw_rect: tuple[float, float, float, float] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _blanket_work_budget: _BlanketRenderBudget = field(
        default_factory=_BlanketRenderBudget, init=False, repr=False, compare=False
    )
    _parameter_set_work_budget: _ParameterSetRenderBudget = field(
        default_factory=_ParameterSetRenderBudget, init=False, repr=False, compare=False
    )
    _imported_parameter_set_ids: frozenset[int] = field(
        default_factory=frozenset, init=False, repr=False, compare=False
    )
    _imported_parameter_ids: frozenset[int] = field(
        default_factory=frozenset, init=False, repr=False, compare=False
    )
    default_stroke: str = "#000000"
    show_pin_direction: bool = True
    include_metadata: bool = False
    use_altium_colors: bool = True
    dpi: float = 96.0
    strict_mode: bool = True
    font_manager: "FontIDManager | None" = None
    parameters: dict[str, str] = field(default_factory=dict)
    connection_points: set[tuple[int, int]] = field(default_factory=set)
    explicit_junction_points: set[tuple[int, int]] = field(default_factory=set)
    harness_junction_points: set[tuple[int, int]] = field(default_factory=set)
    harness_port_colors: dict[str, int] = field(default_factory=dict)
    harness_sheet_entry_colors: dict[str, int] = field(default_factory=dict)
    options: _PaintSourceSettings = field(default_factory=_PaintSourceSettings)
    deferred_junctions: list[str] = field(default_factory=list)
    area_color_override: int | None = None
    line_color_override: int | None = None
    pin_color_override: int | None = None
    project_parameters: dict[str, str] = field(default_factory=dict)
    designator_text_overrides: dict[str, str] = field(default_factory=dict)
    compile_mask_bounds: list[tuple[int, int, int, int]] = field(default_factory=list)
    background_color: str = "#FFFCF8"
    document_path: str | None = None
    _prepared_modified_date: CapturedModifiedDate | None = None
    schlib_mode: bool = False
    pin_text_follows_orientation: bool = False
    wire_segments: list[tuple[int, int, int, int]] = field(default_factory=list)
    component_compile_masked: bool | None = None
    _prepared_parameter_set_budget: InitVar[_ParameterSetRenderBudget | None] = None
    _horizontal_system_font_id: int = 1
    _paint_ir_topology_connection_points: set[tuple[int, int]] = field(
        default_factory=set, repr=False
    )
    _designator_superscripts: dict[str, str] = field(default_factory=dict)
    _designator_physical_texts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    _designator_superscript_logical: bool = False
    _compiled_project: bool = False
    # Sources drawn as their raw text past the formula nesting depth
    # (_sch_formula_evaluator.NESTING_LIMIT), for the component to report.
    _formulas_too_deep: list[object] = field(
        default_factory=list, init=False, repr=False, compare=False
    )
    _wire_connection_widths: dict[tuple[int, int], int] = field(default_factory=dict)
    _bus_connection_widths: dict[tuple[int, int], int] = field(default_factory=dict)
    net_color_override_enabled: bool = False
    net_color_overrides: dict[str, int] = field(default_factory=dict)
    filtered_objects_blend: int = 75
    af_dim_level: int = 80
    physical_view_dim_level: int = 80
    document_is_dimmed: bool = False
    document_is_masked: bool = False
    render_group_ids: dict[int, str] = field(default_factory=dict)
    owner_document_present: bool = True
    transparent_back_group_present: bool = True
    _blanket_metafile_line_patterns: bool = False
    _paint_ir_staging: bool = field(
        default=False, init=False, repr=False, compare=False
    )
    _managed_horizontal_font_cache_id: int | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _paint_ir_unconnected_ports_left_to_right: bool = field(
        default=True, init=False, repr=False, compare=False
    )

    def _managed_font_cache_key(self, font_id: int) -> str | None:
        """Return the render-local source FontInfo identity for Paint IR."""
        if not self._paint_ir_staging:
            return None
        if font_id == 0:
            font_id = self._managed_horizontal_system_font_id()
        return f"font-id:{int(font_id)}"

    def _painter_system_font_id(self) -> int:
        """Return the font ID of the painter's horizontal system font.

        Paint IR captures use the painter's default Times New Roman 10 pt
        FontInfo, resolved from ID zero, rather than the sheet's SystemFont,
        which only reaches Altium's interactive view.
        """
        return 0 if self._paint_ir_staging else self._horizontal_system_font_id

    def _managed_horizontal_system_font_id(self) -> int:
        """Resolve the painter's default horizontal FontInfo in this font table."""
        cached = self._managed_horizontal_font_cache_id
        if cached is not None:
            return cached
        manager = self.font_manager
        if manager is None:
            return 0
        for font_id in range(1, manager.font_count + 1):
            font = manager.get_font_info(font_id)
            if font is None:
                continue
            if _is_managed_horizontal_font(font):
                self._managed_horizontal_font_cache_id = font_id
                return font_id
        self._managed_horizontal_font_cache_id = 0
        return 0

    def __post_init__(
        self, _prepared_parameter_set_budget: _ParameterSetRenderBudget | None
    ) -> None:
        if not isinstance(self.options.paint_color_mode, _SourcePaintColorMode):
            raise ValueError("paint_color_mode must be a _SourcePaintColorMode")
        self._blanket_work_budget = _BlanketRenderBudget.from_options(self.options)
        if _prepared_parameter_set_budget is None:
            self._parameter_set_work_budget = _ParameterSetRenderBudget.from_options(
                self.options
            )
        elif not isinstance(_prepared_parameter_set_budget, _ParameterSetRenderBudget):
            raise TypeError("invalid prepared ParameterSet render budget")
        else:
            self._parameter_set_work_budget = _prepared_parameter_set_budget

    def _capture_parameter_set_state(self) -> None:
        """Capture imported-directive identities from the source projection."""
        from .altium_record_sch__parameter import AltiumSchParameter
        from .altium_record_sch__parameter_set import AltiumSchParameterSet

        imported_uids = frozenset(
            self.options.constraint_manager_imported_directive_uids
        )
        if not imported_uids:
            self._imported_parameter_set_ids = frozenset()
            self._imported_parameter_ids = frozenset()
            return
        sources = self._source_admission.source_objects
        self._parameter_set_work_budget.reserve_sources(len(sources))
        imported_parameter_sets: set[int] = set()
        parameter_sources: list[tuple[AltiumSchParameter, int]] = []
        for source in sources:
            unique_id = str(getattr(source, "unique_id", "") or "")
            self._parameter_set_work_budget.reserve_text_characters(len(unique_id))
            parent = self._source_admission.parent(source)
            if type(parent) is not AltiumSchParameterSet:
                continue
            parent_id = id(parent)
            if unique_id in imported_uids:
                imported_parameter_sets.add(parent_id)
            if type(source) is AltiumSchParameter:
                parameter_sources.append((source, parent_id))
        imported_parameter_names = frozenset(("RULE", "CLASSNAME", "COMPCLASSNAME"))
        imported_parameters: set[int] = set()
        for source, parent_id in parameter_sources:
            if parent_id not in imported_parameter_sets:
                continue
            self._parameter_set_work_budget.reserve_text_characters(len(source.name))
            if altium_name_key(source.name) in imported_parameter_names:
                imported_parameters.add(id(source))
        self._imported_parameter_set_ids = frozenset(imported_parameter_sets)
        self._imported_parameter_ids = frozenset(imported_parameters)

    def _parameter_set_is_imported(self, source: object) -> bool:
        """Return captured Constraint Manager state for one ParameterSet."""
        return id(source) in self._imported_parameter_set_ids

    def _parameter_is_imported(self, source: object) -> bool:
        """Return captured Constraint Manager state for one Parameter child."""
        return id(source) in self._imported_parameter_ids

    def _paint_ir_schematic_parameters(self) -> dict[str, str]:
        """Return sheet parameters with Altium's empty-value project fallback.

        Altium's schematic parameter provider shows a same-named project
        parameter when a document parameter is empty or ``*``. Paint IR mirrors
        that; the legacy SVG path keeps its existing empty-value behavior.
        """
        return _parameter_substitution._paint_ir_schematic_parameters(self)

    def substitute_parameters(self, text: str) -> str:
        """
        Substitute parameter references in text.

        Altium uses =PARAM_NAME syntax for parameter placeholders.
        Supports:
        - Simple: "=ENGINEER" -> "John Smith"
        - Compound: "=SheetNumber of =SheetTotal" -> "1 of 3"
        - Special params: "=VariantName" -> "[No Variations]" when not set

        Priority order:
        1. Schematic-level parameters (self.parameters)
        2. Project-level parameters (self.project_parameters)
        3. System defaults (e.g., VariantName)
        4. Keep original text if not found

        Args:
            text: Text that may contain parameter references

        Returns:
            Text with parameter references replaced
        """
        return _parameter_substitution.substitute_parameters(
            self, text, native_fallbacks=lambda: NATIVE_SYSTEM_STAR_PROJECT_FALLBACKS
        )

    @staticmethod
    def _is_simple_parameter_reference(text: str) -> bool:
        return _parameter_substitution._is_simple_parameter_reference(text)

    def _direct_parameter_name(self, text: str) -> str | None:
        return _parameter_substitution._direct_parameter_name(self, text)

    def _substitute_parameter_alias(self, value: str) -> str:
        return _parameter_substitution._substitute_parameter_alias(self, value)

    def _substitute_direct_parameter(
        self,
        text: str,
        schematic: dict[str, str],
        defaults: dict[str, str],
        lookup: Callable[[dict[str, str], str], str | None],
        allow_star: Callable[[str], bool],
    ) -> str | None:
        return _parameter_substitution._substitute_direct_parameter(
            self, text, schematic, defaults, lookup, allow_star
        )

    def _substitute_direct_star_parameter(
        self,
        name: str,
        lookup: Callable[[dict[str, str], str], str | None],
        allow_star: Callable[[str], bool],
    ) -> str:
        return _parameter_substitution._substitute_direct_star_parameter(
            self, name, lookup, allow_star
        )

    def _paint_ir_star_parameter(self, name: str) -> str:
        if name == "modifieddate" and self._prepared_modified_date is not None:
            return self._prepared_modified_date.get_value()
        return _parameter_substitution._paint_ir_star_parameter(
            self,
            name,
            now=lambda: datetime.now(),
            basename=lambda path: path.replace("\\", "/").rsplit("/", 1)[-1],
        )

    @staticmethod
    def _document_modified_date_parameter(document_path: str) -> str:
        return _parameter_substitution._document_modified_date_parameter(
            document_path,
            # Altium's last-write-time lookup reads the UTC write time
            # (Altium capture).
            read_modified=lambda path: datetime.fromtimestamp(
                Path(path).stat().st_mtime, tz=timezone.utc
            ),
        )

    def transform_point(self, x: int | float, y: int | float) -> tuple[float, float]:
        """
        Transform Altium coordinates to SVG.

        If placement transforms are set (placement_x/y, rotation, mirror),
        the point is first transformed relative to component origin, then
        converted to SVG coordinates.

        Transform order (matches Altium):
        1. Apply mirror (negate X if mirrored)
        2. Apply rotation around origin
        3. Add placement offset
        4. Convert to SVG coordinates

        COORDINATE SYSTEM (from Altium native implementation):
        - SchDoc coordinates are already in mils (1:1 mapping, no 10x scale)
        - SchLib coordinates are in 10-mil units (need 10x conversion)
        - SVG Y transform: svg_y = sheet_height - altium_y (positive values)
        - X transform: svg_x = altium_x (direct mapping)
        """
        px, py = (float(x), float(y))
        if (
            self.placement_x != 0
            or self.placement_y != 0
            or self.rotation != 0
            or self.mirror
        ):
            if self.mirror:
                px = -px
            if self.rotation != 0:
                px, py = self._rotate_point(px, py, self.rotation)
            px += self.placement_x
            py += self.placement_y
        if self.sheet_height > 0:
            svg_x = (px + self.offset_x) * self.scale
            svg_y = (self.sheet_height - py + self.offset_y) * self.scale
        else:
            svg_x = altium_to_svg_x(px, self.offset_x, self.scale)
            svg_y = altium_to_svg_y(py, self.offset_y, self.scale, self.flip_y)
        return (svg_x, svg_y)

    def _rotate_point(self, x: float, y: float, degrees: int) -> tuple[float, float]:
        """
        Rotate point around origin by degrees (0, 90, 180, 270).
        """
        if degrees == 0:
            return (x, y)
        elif degrees == 90:
            return (-y, x)
        elif degrees == 180:
            return (-x, -y)
        elif degrees == 270:
            return (y, -x)
        else:
            import math

            rad = math.radians(degrees)
            cos_a = math.cos(rad)
            sin_a = math.sin(rad)
            return (x * cos_a - y * sin_a, x * sin_a + y * cos_a)

    def transform_coord_precise(self, coord: CoordPoint) -> tuple[float, float]:
        """
        Transform CoordPoint to SVG coordinates with sub-pixel precision.

                Uses fractional coordinates (x_frac, y_frac) for smooth polygon edges.
                Native Altium SVG uses 4 decimal places for polygon points.
        """
        x_precise = coord.x + coord.x_frac / 100000.0
        y_precise = coord.y + coord.y_frac / 100000.0
        return self.transform_point(x_precise, y_precise)

    def copy(self) -> "_PaintSourceContext":
        """
        Create a copy of this context.
        """
        copied = replace(
            self, _prepared_parameter_set_budget=self._parameter_set_work_budget
        )
        copied._visible_hidden_parameter_ids = self._visible_hidden_parameter_ids
        copied._source_admission = self._source_admission
        copied._component_overlay_capture = self._component_overlay_capture
        copied._component_variant_capture = self._component_variant_capture
        copied._parameter_render_overrides = self._parameter_render_overrides
        copied._blanket_work_budget = self._blanket_work_budget
        copied._parameter_set_work_budget = self._parameter_set_work_budget
        copied._imported_parameter_set_ids = self._imported_parameter_set_ids
        copied._imported_parameter_ids = self._imported_parameter_ids
        copied._blanket_metafile_line_patterns = self._blanket_metafile_line_patterns
        copied._paint_ir_staging = self._paint_ir_staging
        copied._paint_ir_unconnected_ports_left_to_right = (
            self._paint_ir_unconnected_ports_left_to_right
        )
        return copied

    def _get_display_font_name(
        self, font_name: str, bold: bool = False, italic: bool = False
    ) -> str:
        """
        Get the display font name, applying fallback if font is not available.

        Per Altium's native implementation: the GDI+ Font constructor silently
        resolves a family that is not installed to "Microsoft Sans Serif", so
        both the exported font-family attribute and the metrics come from that
        fallback face. Mirror that here whenever the resolver could not find
        the requested family (generic fallback or miss). Named substitutions
        (metric-compatible replacements such as Arial -> Arimo on systems
        without Arial) keep the substituted family.

        Args:
            font_name: Original font name from the file

        Returns:
            The resolved family, or FONT_FALLBACK when the family is missing.
        """
        from .altium_font_resolver import FontResolutionStatus

        resolution = resolve_font_with_style(font_name, bold=bold, italic=italic)
        if (
            resolution.path is not None
            and resolution.resolved_family is not None
            and (resolution.status != FontResolutionStatus.GENERIC_FALLBACK)
        ):
            return resolution.resolved_family
        return FONT_FALLBACK

    def _native_font_display_override(
        self, font_name: str
    ) -> dict[str, float | str] | None:
        """
        Return AD25-backed on-screen override metadata for known custom fonts.
        """
        font_name_lower = font_name.lower()
        if font_name_lower == "old stamper" and get_font_path(font_name) is not None:
            return None
        return _NATIVE_FONT_DISPLAY_OVERRIDES.get(font_name_lower)

    def get_font_info(self, font_id: int) -> tuple[str, float, bool, bool, bool]:
        """
        Resolve font information by ID via FontIDManager.

        Args:
            font_id: Font ID from record (1-based)

        Returns a display family name and rendered pixel size plus style flags.
        """
        if self.font_manager:
            resolved_font_id = self._resolve_font_id(font_id)
            font = self.font_manager.get_font_info(resolved_font_id)
            if font:
                pt_size = float(font.get("size", 10))
                font_name = font.get("name", "Times New Roman")
                is_bold = bool(font.get("bold", False))
                is_italic = bool(font.get("italic", False))
                override = self._native_font_display_override(font_name)
                if override is not None:
                    return (
                        str(override["display_name"]),
                        pt_size * float(override["factor"]),
                        is_bold,
                        is_italic,
                        bool(font.get("underline", False)),
                    )
                display_font_name = self._get_display_font_name(
                    font_name, is_bold, is_italic
                )
                font_size_px = self._pt_to_px(
                    pt_size, display_font_name, is_bold, is_italic
                )
                return (
                    display_font_name,
                    font_size_px,
                    is_bold,
                    is_italic,
                    bool(font.get("underline", False)),
                )
        return self.get_system_font_info()

    def _resolve_font_id(self, font_id: int) -> int:
        if int(font_id or 0) > 0:
            return int(font_id)
        if self._paint_ir_staging:
            return self._managed_horizontal_system_font_id()
        if self.font_manager and hasattr(self.font_manager, "get_default_font_id"):
            return int(self.font_manager.get_default_font_id())
        return 1

    def get_font_size_for_width(self, font_id: int) -> float:
        """
        Get font size in pixels for text width measurement via FontIDManager.

        Uses font-specific factor for accurate width calculation (Issue 5 fix).

        Args:
            font_id: Font ID from record (1-based)

        Returns:
            Font size in pixels (float) for text width measurement

        Note: all font access goes through FontIDManager.
        """
        if self.font_manager:
            resolved_font_id = self._resolve_font_id(font_id)
            font = self.font_manager.get_font_info(resolved_font_id)
            if font:
                pt_size = float(font.get("size", 10))
                font_name = font.get("name", "Times New Roman")
                is_bold = bool(font.get("bold", False))
                is_italic = bool(font.get("italic", False))
                override = self._native_font_display_override(font_name)
                if override is not None:
                    return pt_size * float(override["factor"])
                display_font_name = self._get_display_font_name(
                    font_name, is_bold, is_italic
                )
                return self._pt_to_px(pt_size, display_font_name, is_bold, is_italic)
        return self.get_system_font_size_for_width()

    def get_font_line_height(self, font_id: int) -> float:
        """
        Get line height for text frames using font's original point size.

        Line spacing uses the original point size, not the transformed pixel
        size. For example, Courier 12pt renders at about 10px but uses 12px
        line spacing.

        Args:
            font_id: Font ID from record (1-based)

        Returns:
            Line height in pixels = original pt_size (not scaled by factor)
        """
        if self.font_manager:
            resolved_font_id = self._resolve_font_id(font_id)
            font = self.font_manager.get_font_info(resolved_font_id)
            if font:
                return float(font.get("size", 10))
        return 10.0

    def get_system_font_info(self) -> tuple[str, float, bool, bool, bool]:
        """
        Get the default system-font info used for DEFAULT-mode pin text.
        """
        font_size_px = self._pt_to_px(10.0, "Times New Roman", False, False)
        return ("Times New Roman", font_size_px, False, False, False)

    def get_system_font_size_for_width(self) -> float:
        """
        Get system font size in pixels for text width measurement.

        Used when calculating text width for DEFAULT mode pin text.

        Returns:
            System font size in pixels (Times New Roman 10pt ~= 8.889px).
        """
        return self._pt_to_px(10.0, "Times New Roman", False, False)

    def _pt_to_px(
        self,
        pt_size: float,
        font_name: str = "Arial",
        bold: bool = False,
        italic: bool = False,
    ) -> float:
        """
        Convert font size from points to pixels using font-specific factor.

        Issue 5 Fix: Uses font-specific Em/Cell ratio instead of hardcoded 8/9.
        Different fonts have different factors:
            - Arial:       factor ~= 0.895 (close to 8/9 = 0.889)
            - Arial Black: factor ~= 0.709 (significantly different!)

        Formula:
            px = pt * (EmHeight / (CellAscent + CellDescent))

        Args:
            pt_size: Font size in points
            font_name: Font family name (e.g., "Arial", "Arial Black")
            bold: Whether font is bold
            italic: Whether font is italic

        Returns:
            Size in pixels as float
        """
        return ttf_pt_to_px(pt_size, font_name, bold, italic)

    def get_baseline_font_size(self, font_size_px: float) -> float:
        """Preserve the native painter baseline size without export truncation."""
        return font_size_px

    def with_color_overrides(
        self,
        area_color: int | None = None,
        line_color: int | None = None,
        pin_color: int | None = None,
    ) -> "_PaintSourceContext":
        """
        Create a new context with component color overrides.

        Use this when rendering component graphics that should use the
        component's colors instead of their own (when override_colors=True).

        Altium overrides the fill colour with the component's area colour, the
        line and stroke colour with its colour, and the pin colour with its
        pin colour.

        Args:
            area_color: The component's area_color for fills
            line_color: The component's color for lines/strokes
            pin_color: The component's pin_color for pins

        Returns:
            New _PaintSourceContext with color overrides set
        """
        new_ctx = self.copy()
        new_ctx.area_color_override = area_color
        new_ctx.line_color_override = line_color
        new_ctx.pin_color_override = pin_color
        return new_ctx
