"""Render schematic Paint IR directly to PNG."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from ..altium_windows_gdiplus import (
    RasterBrush,
    RasterLinearGradient,
    RasterPattern,
    RasterPen,
    create_raster_surface,
)
from ._adornments import is_editor_hotspot, is_sheet_editor_grid
from ._errors import SchPaintRenderError
from ._model import SchPaintCommand, SchPaintIR
from ._png import decode_rgba8_png


type _Affine = tuple[float, float, float, float, float, float]
type _Rect = tuple[float, float, float, float]
_IDENTITY: _Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class SchPaintPngOptions:
    """Select a Paint IR bitmap view; large images may use substantial memory."""

    viewport_mil: _Rect | None = None
    width_px: int | None = None
    height_px: int | None = None
    dpi: float | None = None
    background: str = "#ffffffff"
    backend: Literal["skia", "gdiplus"] = "skia"
    text_mode: Literal["text", "paths"] = "text"
    include_editor_grid: bool = False
    include_editor_hotspots: bool = False
    max_pixels: int | None = None

    def __post_init__(self) -> None:
        _validate_output_size(self.width_px, self.height_px)
        _validate_output_dpi(self.dpi)
        _validate_max_pixels(self.max_pixels)
        if self.width_px is not None:
            _check_pixel_budget(
                self.width_px, cast(int, self.height_px), self.max_pixels
            )
        if self.viewport_mil is not None:
            _viewport_matrix(self.viewport_mil, 1, 1)
        _validate_output_background(self.background)
        _validate_output_modes(self)


def _validate_max_pixels(max_pixels: int | None) -> None:
    if max_pixels is not None and (
        isinstance(max_pixels, bool)
        or not isinstance(max_pixels, int)
        or max_pixels <= 0
    ):
        raise ValueError("max_pixels must be a positive integer")


def _validate_output_modes(options: SchPaintPngOptions) -> None:
    if options.backend not in {"skia", "gdiplus"}:
        raise ValueError("backend must be 'skia' or 'gdiplus'")
    if options.text_mode not in {"text", "paths"}:
        raise ValueError("text_mode must be 'text' or 'paths'")
    if options.backend == "gdiplus" and options.text_mode == "paths":
        raise ValueError("text_mode='paths' requires the Skia backend")
    for name in ("include_editor_grid", "include_editor_hotspots"):
        if not isinstance(getattr(options, name), bool):
            raise ValueError(f"{name} must be a bool")


def _validate_output_size(width: int | None, height: int | None) -> None:
    if (width is None) != (height is None):
        raise ValueError("width_px and height_px must be supplied together")
    if width is not None:
        _validate_dimensions(width, cast(int, height))


def _validate_output_dpi(dpi: float | None) -> None:
    if dpi is None:
        return
    if (
        isinstance(dpi, bool)
        or not isinstance(dpi, int | float)
        or not math.isfinite(dpi)
        or dpi <= 0
    ):
        raise ValueError("dpi must be a positive finite number")


def _validate_output_background(background: str) -> None:
    if not isinstance(background, str) or not re.fullmatch(
        r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", background
    ):
        raise ValueError("background must be an RGB or RGBA hex color")


class SchPaintPngRenderer:
    """Render validated Paint IR to PNG using a selected CPU backend."""

    def __init__(self, options: SchPaintPngOptions | None = None) -> None:
        if options is not None and not isinstance(options, SchPaintPngOptions):
            raise TypeError("options must be a SchPaintPngOptions")
        self.options = options or SchPaintPngOptions()

    def render(self, document: SchPaintIR) -> bytes:
        """Return PNG bytes for one output view."""
        if not isinstance(document, SchPaintIR):
            raise TypeError("document must be a SchPaintIR")
        viewport = (
            self.options.viewport_mil
            or document.viewport_mil
            or document.geometry_bounds_mil
        )
        if viewport is None:
            raise SchPaintRenderError("render", "viewport_unavailable")
        width, height = _output_dimensions(viewport, self.options)
        _validate_dimensions(width, height)
        _check_pixel_budget(width, height, self.options.max_pixels)
        pixels_per_mil = self.options.dpi / 1000.0 if self.options.dpi else None
        dpi = _output_dpi(viewport, width, height, self.options.dpi)
        if self.options.backend == "skia":
            return render_skia_png(
                document,
                viewport,
                width,
                height,
                background_argb=_background_argb(self.options.background),
                dpi=dpi,
                pixels_per_mil=pixels_per_mil,
                text_mode=self.options.text_mode,
                include_editor_grid=self.options.include_editor_grid,
                include_editor_hotspots=self.options.include_editor_hotspots,
            )
        return render_gdiplus_png(
            document,
            viewport,
            width,
            height,
            background_argb=_background_argb(self.options.background),
            dpi=dpi,
            pixels_per_mil=pixels_per_mil,
            include_editor_grid=self.options.include_editor_grid,
            include_editor_hotspots=self.options.include_editor_hotspots,
        )


def _output_dimensions(viewport: _Rect, options: SchPaintPngOptions) -> tuple[int, int]:
    if options.width_px is not None:
        return options.width_px, cast(int, options.height_px)
    left, bottom, right, top = viewport
    pixels_per_mil = (options.dpi or 96.0) / 1000.0
    width = (right - left) * pixels_per_mil
    height = (top - bottom) * pixels_per_mil
    if not math.isfinite(width) or not math.isfinite(height):
        raise ValueError("raster dimensions must be finite")
    return math.ceil(width), math.ceil(height)


def _output_dpi(
    viewport: _Rect, width: int, height: int, requested: float | None
) -> tuple[float, float]:
    if requested is not None:
        return requested, requested
    left, bottom, right, top = viewport
    return width * 1000.0 / (right - left), height * 1000.0 / (top - bottom)


def _background_argb(color: str) -> int:
    rgba = color[1:] + ("ff" if len(color) == 7 else "")
    return int(rgba[6:8] + rgba[:6], 16)


def render_gdiplus_png(
    document: SchPaintIR,
    viewport_mil: _Rect,
    width_px: int,
    height_px: int,
    *,
    background_argb: int = 0xFFFFFFFF,
    dpi: tuple[float, float] | None = None,
    pixels_per_mil: float | None = None,
    include_editor_grid: bool = True,
    include_editor_hotspots: bool = True,
) -> bytes:
    """Replay validated Paint IR at an exact managed bitmap crop and size."""
    if not isinstance(document, SchPaintIR):
        raise TypeError("document must be a SchPaintIR")
    _validate_dimensions(width_px, height_px)
    root = _viewport_matrix(viewport_mil, width_px, height_px, pixels_per_mil)
    surface = create_raster_surface(width_px, height_px)
    if surface is None:
        raise SchPaintRenderError("render", "gdiplus_unavailable")
    surface.clear(background_argb)
    _replay(
        document,
        surface,
        root,
        include_editor_grid=include_editor_grid,
        include_editor_hotspots=include_editor_hotspots,
    )
    return surface.to_png_bytes(dpi=dpi)


def render_skia_png(
    document: SchPaintIR,
    viewport_mil: _Rect,
    width_px: int,
    height_px: int,
    *,
    background_argb: int = 0xFFFFFFFF,
    dpi: tuple[float, float] | None = None,
    pixels_per_mil: float | None = None,
    text_mode: Literal["text", "paths"] = "text",
    include_editor_grid: bool = True,
    include_editor_hotspots: bool = True,
) -> bytes:
    """Replay Paint IR directly on a portable Skia CPU surface."""
    from ._raster_skia import SkiaRasterSurface

    if not isinstance(document, SchPaintIR):
        raise TypeError("document must be a SchPaintIR")
    _validate_dimensions(width_px, height_px)
    root = _viewport_matrix(viewport_mil, width_px, height_px, pixels_per_mil)
    surface = SkiaRasterSurface(width_px, height_px, text_mode=text_mode)
    surface.clear(background_argb)
    _replay(
        document,
        surface,
        root,
        include_editor_grid=include_editor_grid,
        include_editor_hotspots=include_editor_hotspots,
    )
    return surface.to_png_bytes(dpi=dpi)


class _RasterSurface(Protocol):
    def set_transform(self, matrix: _Affine) -> None: ...

    def push_clip_rect(
        self, x: float, y: float, width: float, height: float
    ) -> None: ...

    def pop_clip(self) -> None: ...

    def draw_lines(self, points: list[tuple[float, float]], pen: RasterPen) -> None: ...

    def draw_arc(
        self, rect: _Rect, start_degree: float, sweep_degree: float, pen: RasterPen
    ) -> None: ...

    def draw_ellipse(
        self,
        rect: _Rect,
        *,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None: ...

    def draw_polygons(
        self,
        figures: list[list[tuple[float, float]]],
        *,
        evenodd: bool = False,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None: ...

    def draw_rounded_rectangle(
        self,
        rect: _Rect,
        radius_x: float,
        radius_y: float,
        *,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None: ...

    def draw_string(
        self,
        text: str,
        font_family: str,
        em_size: float,
        style: int,
        x: float,
        y: float,
        argb: int,
    ) -> bool: ...

    def draw_image_rgba(
        self,
        rgba: bytes,
        width_px: int,
        height_px: int,
        source_px: _Rect,
        destination: _Rect,
        opacity: float,
    ) -> None: ...


def _validate_dimensions(width_px: int, height_px: int) -> None:
    if (
        not isinstance(width_px, int)
        or not isinstance(height_px, int)
        or isinstance(width_px, bool)
        or isinstance(height_px, bool)
    ):
        raise TypeError("raster dimensions must be integers")
    if min(width_px, height_px) <= 0 or max(width_px, height_px) > 2_147_483_647:
        raise ValueError("raster dimensions must fit signed 32-bit pixels")


def _check_pixel_budget(width_px: int, height_px: int, max_pixels: int | None) -> None:
    if max_pixels is not None and width_px * height_px > max_pixels:
        raise ValueError("raster dimensions exceed max_pixels")


def _viewport_matrix(
    viewport_mil: _Rect,
    width_px: int,
    height_px: int,
    pixels_per_mil: float | None = None,
) -> _Affine:
    left, bottom, right, top = _validated_viewport(viewport_mil)
    if pixels_per_mil is not None and (
        not math.isfinite(pixels_per_mil) or pixels_per_mil <= 0
    ):
        raise ValueError("pixels_per_mil must be positive and finite")
    scale_x = pixels_per_mil or width_px / (right - left)
    scale_y = pixels_per_mil or height_px / (top - bottom)
    matrix: _Affine = (scale_x, 0.0, 0.0, -scale_y, -left * scale_x, top * scale_y)
    if not all(math.isfinite(value) for value in matrix):
        raise ValueError("viewport_mil produces a nonfinite raster transform")
    return matrix


def _validated_viewport(viewport_mil: _Rect) -> _Rect:
    if len(viewport_mil) != 4:
        raise ValueError("viewport_mil must contain four coordinates")
    left, bottom, right, top = viewport_mil
    if not all(math.isfinite(value) for value in viewport_mil):
        raise ValueError("viewport_mil must be finite and nondegenerate")
    if right <= left or top <= bottom:
        raise ValueError("viewport_mil must be finite and nondegenerate")
    return left, bottom, right, top


def _replay(
    document: SchPaintIR,
    surface: _RasterSurface,
    root: _Affine,
    *,
    include_editor_grid: bool,
    include_editor_hotspots: bool,
) -> None:
    current = _IDENTITY
    stack: list[_Affine] = []
    group_roles: list[str] = []
    resources = {resource.id: resource for resource in document.resources}
    for command in document.commands:
        fields = command.fields
        if command.kind == "begin_group":
            group_roles.append(cast(str, fields["role"]))
        elif command.kind == "end_group":
            group_roles.pop()
        elif command.kind == "push_transform":
            stack.append(current)
            current = _compose(cast(_Affine, fields["transform"]), current)
        elif command.kind == "pop_transform":
            current = stack.pop()
        elif command.kind == "push_clip":
            surface.set_transform(_compose(current, root))
            surface.push_clip_rect(*_xywh(cast(_Rect, fields["rect_mil"])))
        elif command.kind == "pop_clip":
            surface.pop_clip()
        else:
            # Document validation leaves only draw commands after state commands.
            if _suppress_editor_mark(
                document.source_kind,
                command,
                group_roles,
                include_editor_grid=include_editor_grid,
                include_editor_hotspots=include_editor_hotspots,
            ):
                continue
            surface.set_transform(_compose(current, root))
            _draw(surface, command, current, root, resources)


def _suppress_editor_mark(
    source_kind: str,
    command: SchPaintCommand,
    group_roles: Sequence[str],
    *,
    include_editor_grid: bool,
    include_editor_hotspots: bool,
) -> bool:
    if not include_editor_grid and is_sheet_editor_grid(
        source_kind, group_roles, command.kind, command.fields, command.source
    ):
        return True
    return not include_editor_hotspots and is_editor_hotspot(
        source_kind, group_roles, command.kind, command.fields, command.source
    )


def _draw(
    surface: _RasterSurface,
    command: SchPaintCommand,
    current: _Affine,
    root: _Affine,
    resources: Mapping[str, object],
) -> None:
    kind, fields = command.kind, command.fields
    composed = _compose(current, root)
    device_pixels_per_mil = math.sqrt(
        abs(composed[0] * composed[3] - composed[1] * composed[2])
    )
    if kind == "draw_lines":
        surface.draw_lines(
            list(cast(tuple[tuple[float, float], ...], fields["points_mil"])),
            _pen(cast(Mapping[str, object], fields["stroke"]), device_pixels_per_mil),
        )
    elif kind == "draw_arc":
        center = cast(tuple[float, float], fields["center_mil"])
        width, height = (
            cast(float, fields["width_mil"]),
            cast(float, fields["height_mil"]),
        )
        surface.draw_arc(
            (center[0] - width / 2, center[1] - height / 2, width, height),
            cast(float, fields["start_degree"]),
            cast(float, fields["sweep_degree"]),
            _pen(cast(Mapping[str, object], fields["stroke"]), device_pixels_per_mil),
        )
    elif kind == "draw_ellipse":
        center = cast(tuple[float, float], fields["center_mil"])
        width, height = (
            cast(float, fields["width_mil"]),
            cast(float, fields["height_mil"]),
        )
        pen, brush = _paint(
            cast(Mapping[str, object], fields["paint"]),
            command.index,
            resources,
            device_pixels_per_mil,
        )
        surface.draw_ellipse(
            (center[0] - width / 2, center[1] - height / 2, width, height),
            pen=pen,
            brush=brush,
        )
    elif kind == "draw_polygons":
        paint = cast(Mapping[str, object], fields["paint"])
        pen, brush = _paint(paint, command.index, resources, device_pixels_per_mil)
        surface.draw_polygons(
            [
                list(figure)
                for figure in cast(
                    tuple[tuple[tuple[float, float], ...], ...], fields["figures_mil"]
                )
            ],
            evenodd=paint.get("fill_rule") == "alternate",
            pen=pen,
            brush=brush,
        )
    elif kind == "draw_rounded_rectangle":
        pen, brush = _paint(
            cast(Mapping[str, object], fields["paint"]),
            command.index,
            resources,
            device_pixels_per_mil,
        )
        surface.draw_rounded_rectangle(
            _xywh(cast(_Rect, fields["rect_mil"])),
            cast(float, fields["radius_x_mil"]),
            cast(float, fields["radius_y_mil"]),
            pen=pen,
            brush=brush,
        )
    elif kind == "draw_text":
        _draw_text(surface, command, current, root)
    elif kind == "draw_image":
        _draw_image(surface, command, current, root, resources)
    else:
        raise SchPaintRenderError(
            "render", "unsupported_command", path=f"/commands/{command.index}"
        )


def _draw_text(
    surface: _RasterSurface,
    command: SchPaintCommand,
    current: _Affine,
    root: _Affine,
) -> None:
    fields = command.fields
    font = cast(Mapping[str, object], fields["font"])
    brush = cast(Mapping[str, object], fields["brush"])
    if brush["kind"] != "solid":
        raise SchPaintRenderError(
            "render", "unsupported_text_brush", path=f"/commands/{command.index}"
        )
    anchor = cast(tuple[float, float], fields["anchor_mil"])
    rotation = math.radians(cast(float, font["rotation_degree"]))
    sine, cosine = math.sin(rotation), math.cos(rotation)
    local: _Affine = (cosine, sine, sine, -cosine, anchor[0], anchor[1])
    surface.set_transform(_compose(_compose(local, current), root))
    style = sum(
        bit
        for name, bit in (
            ("bold", 1),
            ("italic", 2),
            ("underline", 4),
            ("strikeout", 8),
        )
        if font[name]
    )
    size = cast(float, font["size_mil"])
    advance = size / (1.0 - cast(float, font["line_space_ratio"]))
    families = [cast(str, font["family"])]
    localized = cast(str | None, font["localized_family"])
    if localized and localized not in families:
        families.append(localized)
    for row, line in enumerate(re.split(r"\r\n|\r|\n", cast(str, fields["text"]))):
        if not line:
            continue
        if not any(
            surface.draw_string(
                line,
                family,
                size,
                style,
                0.0,
                row * advance,
                _argb(cast(str, brush["color"])),
            )
            for family in families
        ):
            raise SchPaintRenderError(
                "render", "font_unavailable", path=f"/commands/{command.index}"
            )


def _draw_image(
    surface: _RasterSurface,
    command: SchPaintCommand,
    current: _Affine,
    root: _Affine,
    resources: Mapping[str, object],
) -> None:
    fields = command.fields
    resource = resources[cast(str, fields["resource_id"])]
    width = cast(int, getattr(resource, "width_px"))
    height = cast(int, getattr(resource, "height_px"))
    rgba = decode_rgba8_png(cast(bytes, getattr(resource, "data")), width, height)
    left, bottom, right, top = cast(_Rect, fields["destination_mil"])
    source_left, source_top, source_right, source_bottom = cast(
        tuple[float, float, float, float], fields["source_pixel"]
    )
    upright: _Affine = (1.0, 0.0, 0.0, -1.0, 0.0, bottom + top)
    surface.set_transform(_compose(_compose(upright, current), root))
    surface.draw_image_rgba(
        rgba,
        width,
        height,
        (
            source_left,
            source_top,
            source_right - source_left,
            source_bottom - source_top,
        ),
        (left, bottom, right - left, top - bottom),
        cast(float, fields["opacity"]),
    )


def _paint(
    paint: Mapping[str, object],
    index: int,
    resources: Mapping[str, object],
    device_pixels_per_mil: float,
) -> tuple[RasterPen | None, RasterBrush | None]:
    if paint["kind"] == "stroke":
        return _pen(
            cast(Mapping[str, object], paint["stroke"]), device_pixels_per_mil
        ), None
    return None, _brush(cast(Mapping[str, object], paint["brush"]), index, resources)


def _pen(stroke: Mapping[str, object], device_pixels_per_mil: float) -> RasterPen:
    width = cast(float, stroke["realized_width_mil"])
    minimum = cast(float | None, stroke["minimum_device_width_px"])
    if minimum is not None and device_pixels_per_mil > 0.0:
        width = max(width, minimum / device_pixels_per_mil)
    return RasterPen(
        argb=_argb(cast(str, stroke["color"])),
        width=width,
        start_cap=cast(str, stroke["start_cap"]),
        end_cap=cast(str, stroke["end_cap"]),
        dash_cap=cast(str, stroke["dash_cap"]),
        dash_style=cast(str, stroke["dash_style"]),
        line_join=cast(str, stroke["line_join"]),
        miter_limit=cast(float, stroke["miter_limit"]),
        dash_values=cast(tuple[float, ...], stroke["dash_values"]),
        dash_offset=cast(float, stroke["dash_offset"]),
    )


def _brush(
    brush: Mapping[str, object], index: int, resources: Mapping[str, object]
) -> RasterBrush:
    if brush["kind"] == "solid":
        return _argb(cast(str, brush["color"]))
    if brush["kind"] == "linear_gradient":
        return RasterLinearGradient(
            start=cast(tuple[float, float], brush["start_mil"]),
            end=cast(tuple[float, float], brush["end_mil"]),
            start_argb=_argb(cast(str, brush["start_color"])),
            end_argb=_argb(cast(str, brush["end_color"])),
        )
    if brush["kind"] == "pattern":
        resource = resources[cast(str, brush["source_resource_id"])]
        width = cast(int, getattr(resource, "width_px"))
        height = cast(int, getattr(resource, "height_px"))
        return RasterPattern(
            rgba=decode_rgba8_png(
                cast(bytes, getattr(resource, "data")), width, height
            ),
            width_px=width,
            height_px=height,
            origin=cast(tuple[float, float], brush["source_to_mil"]),
            size=cast(tuple[float, float], brush["source_size_mil"]),
            slope_degree=cast(float, brush["source_slope_degree"]),
            opacity=cast(float, brush["opacity"]),
        )
    raise SchPaintRenderError("render", "unsupported_brush", path=f"/commands/{index}")


def _argb(color: str) -> int:
    return int(color[7:9] + color[1:7], 16)


def _xywh(rect: _Rect) -> _Rect:
    return rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]


from ._bounds import _compose
