"""Native-frame measurement and direct ordinary schematic label drawing."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from altium_monkey.altium_font_manager import FontIDManager
from altium_monkey._sch_managed_defaults import TEXT_COLOR
from altium_monkey.altium_record_sch__designator import superscript_point_size
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_text_metrics import _measure_managed_gdi_typographic_bounds
from altium_monkey.altium_text_semantics import altium_name_key
from altium_monkey.altium_ttf_metrics import get_font

from . import generated as dto
from ._errors import SchPaintRenderError
from ._font_metrics import _resolved_font_metrics, _resolve_paint_font
from ._producer import STORAGE_UNITS_PER_MIL
from ._producer import SceneBuilder
from ._producer_pin import solid_brush
from ._producer_sheet import _NATIVE_ZOOM, _f32, _native_point_storage, _project


type _FontKey = tuple[str, int, int, bool, bool, bool, bool]


@dataclass(frozen=True, slots=True)
class _Font:
    identity_name: str
    name: str
    localized: str
    size_native: float
    factor: float
    ratio: float
    bold: bool
    italic: bool
    underline: bool
    strikeout: bool


@dataclass(slots=True)
class LabelPainter:
    """Own the ordinary painter's font and string caches for one document."""

    fonts: FontIDManager
    system_font: int
    empty_value_text_color: int | None = field(default=None, kw_only=True)
    is_metafile: bool = field(default=False, kw_only=True)
    display_strings_as_rotated: bool = field(default=True, kw_only=True)
    _derived_fonts: FontIDManager | None = field(default=None, init=False)
    _fonts: dict[int, _Font] = field(default_factory=dict, init=False)
    _sizes: dict[tuple[int, str], tuple[float, float]] = field(
        default_factory=dict, init=False
    )
    _transforms: dict[_FontKey, tuple[float, float]] = field(
        default_factory=dict, init=False
    )

    def __post_init__(self) -> None:
        # Altium's font manager defaults initialize the horizontal Times New Roman 10 pt
        # ID even when Altium's font table import reads no entries. Keep that native
        # render state separate from the persisted font table.
        if not self.fonts.fonts:
            self._derived_fonts = FontIDManager.from_font_dict()

    def _font(self, identifier: int) -> _Font:
        identifier = identifier or self.system_font
        if identifier not in self._fonts:
            self._fonts[identifier] = _resolve_font(self._font_manager(), identifier)
        return self._fonts[identifier]

    def _font_manager(self) -> FontIDManager:
        return self.fonts if self._derived_fonts is None else self._derived_fonts

    def superscript_font(self, identifier: int) -> int:
        """Resolve the native reduced full font spec without changing source fonts."""
        spec = self._font_manager().get_font_info(identifier or self.system_font)
        if spec is None:
            raise SchPaintRenderError("render", "unsupported_direct_document_font")
        if self._derived_fonts is None:
            self._derived_fonts = FontIDManager.from_font_dict(self.fonts.fonts)
        return self._derived_fonts.get_or_create_font(
            font_name=spec["name"],
            font_size=superscript_point_size(spec["size"]),
            rotation=spec["rotation"],
            underline=spec["underline"],
            italic=spec["italic"],
            bold=spec["bold"],
            strikeout=spec["strikeout"],
        )

    def _font_key(
        self, identifier: int, restored_rotation: int | None = None
    ) -> _FontKey:
        spec = self._font_manager().get_font_info(identifier or self.system_font)
        if spec is None:
            raise SchPaintRenderError("render", "unsupported_direct_document_font")
        # Altium's font table import canonicalizes full source specifications through
        # Altium's font id lookup; resolved family/style equality alone is not identity.
        return (
            altium_name_key(spec["name"]),
            spec["size"],
            spec["rotation"] if restored_rotation is None else restored_rotation,
            spec["underline"],
            spec["italic"],
            spec["bold"],
            spec["strikeout"],
        )

    def measure(self, text: str, identifier: int) -> tuple[float, float]:
        """Return GeometryMaker's binary32 native coordinate extents."""
        key = (identifier or self.system_font, text)
        if key not in self._sizes:
            font = self._font(identifier)
            # Altium's font size is point-size * 100000, not document mils. The
            # helper narrows Size/100 to float before multiplying glyph extents.
            self._sizes[key] = _measure_managed_gdi_typographic_bounds(
                text,
                font.size_native / 100_000.0,
                font.name,
                bold=font.bold,
                italic=font.italic,
                source_size=font.size_native,
                coordinate_scale=1,
            )
        return self._sizes[key]

    def draw(
        self,
        builder: SceneBuilder,
        text: str,
        identifier: int,
        native_anchor: tuple[float, float],
        color: int,
        *,
        rotation: float = 0.0,
        font_identity: _FontKey | None = None,
    ) -> None:
        """Realize one Altium text item without an intermediate scene."""
        if not text:
            return
        self.check_output(
            builder,
            text,
            identifier,
            color,
            rotation=rotation,
            font_identity=font_identity,
        )
        font = self._font(identifier)
        key = (
            self._font_key(identifier, int(rotation))
            if font_identity is None
            else font_identity
        )
        payload = self._payload(identifier, font, rotation, font_identity=key)
        builder.text(
            _project(_native_point_storage(*native_anchor)),
            text,
            payload,
            solid_brush(color),
        )
        # FontInfo's original first transform survives later cloned turns.
        # Failed admission or append must not prime that request-local state.
        self._transforms.setdefault(
            key,
            (_f32((font.size_native * font.factor) * _NATIVE_ZOOM), _f32(-rotation)),
        )

    def check_output(
        self,
        builder: SceneBuilder,
        text: str,
        identifier: int,
        color: int,
        *,
        rotation: float = 0.0,
        font_identity: _FontKey | None = None,
    ) -> None:
        """Admit actual emitted text before measuring or projecting its geometry."""
        if not text:
            return
        builder.check_text_input(text)
        font = self._font(identifier)
        builder.check_text(
            text,
            self._payload(identifier, font, rotation, font_identity=font_identity),
            solid_brush(color),
        )

    def _payload(
        self,
        identifier: int,
        font: _Font,
        rotation: float,
        *,
        font_identity: _FontKey | None = None,
    ) -> dto.Font:
        size = _f32((font.size_native * font.factor) * _NATIVE_ZOOM)
        transformed_rotation = _f32(-rotation)
        # Labels restore their native ID by source orientation. PinDraw keeps
        # its selected source ID independently of the emitted text turn.
        key = (
            self._font_key(identifier, int(rotation))
            if font_identity is None
            else font_identity
        )
        previous = self._transforms.get(key, (size, transformed_rotation))
        # Altium's font transform's first use mutates the original; a different
        # transform returns its private constructor, whose line ratio is zero.
        ratio = (
            font.ratio if _same_transform(previous, size, transformed_rotation) else 0.0
        )
        return dto.Font(
            family=font.name,
            localized_family=font.localized,
            size_mil=size / STORAGE_UNITS_PER_MIL,
            rotation_degree=-transformed_rotation,
            line_space_ratio=ratio,
            bold=font.bold,
            italic=font.italic,
            underline=font.underline,
            strikeout=font.strikeout,
            fixed_device_size_px=None,
            extensions={},
        )

    def label(
        self,
        builder: SceneBuilder,
        source: AltiumSchLabel,
        *,
        display_text: str | None = None,
        effective_color: int | None = None,
    ) -> None:
        """Apply SchLabel bounds and the painter's bottom alignment.

        A component's override colour replaces the label's own colour."""
        text = source.text if display_text is None else display_text
        if display_text is None and text.startswith("="):
            raise SchPaintRenderError("render", "unsupported_direct_label_display")
        color = TEXT_COLOR if source.color is None else source.color
        if effective_color is not None:
            color = effective_color
        if text.startswith("="):
            if self.is_metafile:
                return
            if self.empty_value_text_color is None:
                raise SchPaintRenderError("render", "missing_empty_value_text_color")
            color = self.empty_value_text_color
        orientation = int(source.orientation)
        display_turn = _readable_orientation(
            orientation, self.display_strings_as_rotated
        )
        angle = display_turn * 90.0
        self.check_output(builder, text, source.font_id, color, rotation=angle)
        width, height = self.measure(text, source.font_id)
        bounds = _label_bounds(source, round(width), round(height))
        x, y = _justified_corner(
            bounds,
            orientation,
            display_strings_as_rotated=self.display_strings_as_rotated,
        )
        anchor = _rotate((x, y + height), (x, y), angle)
        self.draw(builder, text, source.font_id, anchor, color, rotation=angle)


def _resolve_font(manager: FontIDManager, identifier: int) -> _Font:
    spec = manager.get_font_info(identifier)
    if spec is None:
        raise SchPaintRenderError("render", "unsupported_direct_document_font")
    size = spec["size"] if spec["size"] > 0 else 10
    requested, bold, italic = spec["name"], spec["bold"], spec["italic"]
    resolution = _resolve_paint_font(requested, bold, italic)
    if resolution.path is None:
        raise SchPaintRenderError("render", "unavailable_direct_document_font")
    family, localized, ratio = _resolved_font_metrics(
        requested, bold, italic, resolution=resolution
    )
    factor = get_font(str(resolution.path), family).get_factor()
    return _Font(
        requested.lower(),
        family,
        localized,
        size * 100_000.0,
        factor,
        ratio,
        bold,
        italic,
        spec["underline"],
        spec["strikeout"],
    )


def _same_transform(
    previous: tuple[float, float], size: float, rotation: float
) -> bool:
    return abs(previous[0] - size) < 0.001 and abs(previous[1] - rotation) < 0.001


def _extent(size: int, alignment: int) -> tuple[int, int]:
    # SchLabel's centered bounds perform integer division on each side.
    return ((0, size), (-(size // 2), size // 2), (-size, 0))[alignment]


def _label_bounds(
    source: AltiumSchLabel, width: int, height: int
) -> tuple[int, int, int, int]:
    justification = int(source.justification)
    left, right = _extent(width, justification % 3)
    bottom, top = _extent(height, justification // 3)
    corners = ((left, bottom), (right, bottom), (left, top), (right, top))
    turn = int(source.orientation)
    rotated = tuple(_quarter_turn(point, turn) for point in corners)
    x = round(source.location.x_mils * 10_000)
    y = round(source.location.y_mils * 10_000)
    return (
        x + min(point[0] for point in rotated),
        y + min(point[1] for point in rotated),
        x + max(point[0] for point in rotated),
        y + max(point[1] for point in rotated),
    )


def _quarter_turn(point: tuple[int, int], turn: int) -> tuple[int, int]:
    x, y = point
    return ((x, y), (-y, x), (-x, -y), (y, -x))[turn]


def _readable_orientation(
    orientation: int, display_strings_as_rotated: bool
) -> int:
    if display_strings_as_rotated:
        return orientation
    return orientation % 2


def _justified_corner(
    bounds: tuple[int, int, int, int],
    orientation: int,
    *,
    display_strings_as_rotated: bool = True,
) -> tuple[int, int]:
    left, bottom, right, top = bounds
    # Altium's rectangle conversion makes Top the smaller native Y.
    display_turn = _readable_orientation(orientation, display_strings_as_rotated)
    return ((left, bottom), (right, bottom), (right, top), (left, top))[display_turn]


def _rotate(
    point: tuple[float, float], origin: tuple[float, float], degrees: float
) -> tuple[float, float]:
    if degrees == 0.0:
        return point
    radians = math.radians(degrees % 360.0)
    cosine, sine = math.cos(radians), math.sin(radians)
    x, y = point[0] - origin[0], point[1] - origin[1]
    return cosine * x - sine * y + origin[0], sine * x + cosine * y + origin[1]
