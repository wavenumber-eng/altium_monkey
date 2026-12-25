"""Native marked net text and managed alignment realization."""

from __future__ import annotations

from typing import Literal

from altium_monkey.altium_font_resolver import resolve_font_with_style
from altium_monkey.altium_record_sch__net_label import AltiumSchNetLabel
from altium_monkey.altium_text_metrics import (
    _as_float32_downward,
    _gdiplus_full_layout,
    _normalize_text_for_gdiplus_compatible_ttf_metrics,
)
from altium_monkey.altium_ttf_metrics import get_font

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder, _metadata_utf16
from ._producer_connections import NativePoint, native_point
from ._producer_label import (
    LabelPainter,
    _FontKey,
    _extent,
    _justified_corner,
    _quarter_turn,
    _readable_orientation,
    _rotate,
)
from ._producer_sheet import _f32
from ._producer_wires import emit_native_line, native_stroke

type Alignment = Literal["left", "center", "right"]


class NetTextPainter:
    """Reuse one document's ordinary FontInfo cache for marked net text."""

    def __init__(self, labels: LabelPainter) -> None:
        self.labels = labels

    def measure(
        self, text: str, identifier: int, *, include_extent: bool = False
    ) -> tuple[float, float]:
        """Return GeometryMaker native binary32 extents, before int casts."""
        width, height = self.labels.measure(text, identifier)
        if not include_extent or not text:
            return width, height
        font = self.labels._font(identifier)
        resolution = resolve_font_with_style(
            font.name, bold=font.bold, italic=font.italic
        )
        if resolution.path is None:
            raise SchPaintRenderError("render", "unavailable_direct_net_font")
        face = get_font(str(resolution.path), font.name)
        if _gdiplus_full_layout(text, face):
            raise SchPaintRenderError("render", "unsupported_direct_net_prefix_layout")
        normalized = _normalize_text_for_gdiplus_compatible_ttf_metrics(text).rstrip()
        # InternalMeasureString includes the GDI advance without subtracting
        # WPF's trailing RSB when IncludeExtent is true. Preserve both float
        # stages: measure-font advance, then the font size / 100 as a float.
        measure_size = _f32(100.0 * face.get_factor())
        advance = _as_float32_downward(
            face._get_raw_advance_sum(normalized) * measure_size / face.units_per_em
        )
        return _f32(advance * _f32(font.size_native / 100.0)), height

    def draw(
        self,
        builder: SceneBuilder,
        text: str,
        identifier: int,
        anchor: NativePoint,
        color: int,
        *,
        alignment: Alignment = "left",
        bottom: bool = False,
        orientation: int = 0,
        font_identity: _FontKey | None = None,
    ) -> None:
        """Altium's overline drawing precedes its clean single-line text drawing
        and alignment."""
        clean = _clean_output(builder, text)
        if not clean:
            return
        self.labels.check_output(
            builder,
            clean,
            identifier,
            color,
            rotation=orientation * 90.0,
            font_identity=font_identity,
        )
        if "\\" in text:
            self._overlines(
                builder,
                text,
                clean,
                identifier,
                anchor,
                color,
                alignment=alignment,
                bottom=bottom,
                orientation=orientation,
            )
        width, height = self.measure(clean, identifier)
        offset = _alignment_offset(width, alignment)
        placed = (anchor[0] - offset, anchor[1] + (height if bottom else 0.0))
        angle = orientation * 90.0
        placed = _rotate(placed, anchor, angle)
        self.labels.draw(
            builder,
            clean,
            identifier,
            placed,
            color,
            rotation=angle,
            font_identity=font_identity,
        )

    def _overlines(
        self,
        builder: SceneBuilder,
        text: str,
        clean: str,
        identifier: int,
        anchor: NativePoint,
        color: int,
        *,
        alignment: Alignment,
        bottom: bool,
        orientation: int,
    ) -> None:
        _, height = self.measure(text, identifier)
        y = anchor[1] + (int(height) if bottom else 0)
        clean_width, _ = self.measure(clean, identifier)
        x = anchor[0] - _integer_offset(int(clean_width), alignment)
        pen = native_stroke(100_000, color)
        clean_index = 0
        for source_index, character in enumerate(text):
            if character != "\\":
                clean_index += 1
                continue
            if not clean_index:
                continue
            builder.check_draw_packet(
                (dto.DrawLines(points_mil=[], stroke=pen, source=None, extensions={}),),
                point_count=2,
                has_bounds=True,
            )
            # Previously removed markers shift the prefix index but do not
            # change whether any source character follows this marker.
            self._overline(
                builder,
                clean[:clean_index],
                clean[clean_index - 1],
                source_index < len(text) - 1,
                identifier,
                (x, y),
                anchor,
                orientation,
                pen,
            )

    def _overline(
        self,
        builder: SceneBuilder,
        prefix: str,
        character: str,
        include_extent: bool,
        identifier: int,
        line_origin: NativePoint,
        rotation_origin: NativePoint,
        orientation: int,
        pen: dto.Stroke,
    ) -> None:
        prefix_width, _ = self.measure(
            prefix, identifier, include_extent=include_extent
        )
        glyph_width, _ = self.measure(
            character, identifier, include_extent=include_extent
        )
        x = line_origin[0] + int(prefix_width)
        start = (x, line_origin[1])
        end = (x - int(glyph_width), line_origin[1])
        emit_native_line(
            builder,
            _rotate_integer(start, rotation_origin, orientation),
            _rotate_integer(end, rotation_origin, orientation),
            pen,
        )


def _alignment_offset(width: float, alignment: Alignment) -> float:
    if alignment == "center":
        return _f32(width / 2.0)
    return width if alignment == "right" else 0.0


def _clean_output(builder: SceneBuilder, text: str) -> str:
    # Only characters retained by Altium's overline drawing's clean rule are output
    # cost. Validate the draw scope before scalar errors, without reserving any units.
    builder.check_text_units(0)
    units = (
        len(text) - text.count("\\")
        if text.isascii()
        else sum(_metadata_utf16(character) for character in text if character != "\\")
    )
    builder.check_text_units(units)
    return text.replace("\\", "")


def _integer_offset(width: int, alignment: Alignment) -> int:
    if alignment == "center":
        return width // 2
    return width if alignment == "right" else 0


def _rotate_integer(
    point: NativePoint, origin: NativePoint, orientation: int
) -> NativePoint:
    x, y = _quarter_turn((point[0] - origin[0], point[1] - origin[1]), orientation)
    return origin[0] + x, origin[1] + y


def emit_netlabel(
    builder: SceneBuilder,
    source: AltiumSchNetLabel,
    text: NetTextPainter,
    *,
    effective_color: int | None = None,
) -> None:
    """Apply netlabel clean-string bounds before marked text drawing."""
    if source.is_mirrored or source.text.startswith("="):
        raise SchPaintRenderError("render", "unsupported_direct_netlabel_display")
    clean = _clean_output(builder, source.text)
    color = int(source.color or 0) if effective_color is None else effective_color
    display_turn = _readable_orientation(
        int(source.orientation), text.labels.display_strings_as_rotated
    )
    text.labels.check_output(
        builder,
        clean,
        source.font_id,
        color,
        rotation=display_turn * 90.0,
    )
    width, height = text.measure(clean, source.font_id)
    anchor = _netlabel_anchor(
        source,
        round(width),
        round(height),
        display_strings_as_rotated=text.labels.display_strings_as_rotated,
    )
    text.draw(
        builder,
        source.text,
        source.font_id,
        anchor,
        color,
        bottom=True,
        orientation=display_turn,
    )


def _netlabel_anchor(
    source: AltiumSchNetLabel,
    width: int,
    height: int,
    *,
    display_strings_as_rotated: bool = True,
) -> NativePoint:
    justification = int(source.justification)
    left, right = _extent(width, justification % 3)
    bottom, top = _extent(height, justification // 3)
    corners = ((left, bottom), (right, bottom), (left, top), (right, top))
    turn = int(source.orientation)
    rotated = tuple(_quarter_turn(point, turn) for point in corners)
    x, y = native_point(source.location)
    bounds = (
        x + min(point[0] for point in rotated),
        y + min(point[1] for point in rotated),
        x + max(point[0] for point in rotated),
        y + max(point[1] for point in rotated),
    )
    return _justified_corner(
        bounds, turn, display_strings_as_rotated=display_strings_as_rotated
    )
