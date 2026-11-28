"""Portable CPU raster surface for schematic Paint IR."""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
import importlib
import math
from pathlib import Path
import struct
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
import zlib

from fontTools.ttLib import TTFont, TTLibError

from ..altium_font_resolver import font_collection_face_index, resolve_font_with_style
from ..altium_windows_gdiplus import (
    RasterBrush,
    RasterLinearGradient,
    RasterPattern,
    RasterPen,
)
from ._svg_stroke import SvgStrokeBudget, _painted_intervals

if TYPE_CHECKING:
    import skia


def _ensure_skia() -> Any:
    loaded = globals().get("skia")
    if loaded is None:
        try:
            import skia as _skia_module
        except ImportError as exc:
            raise RuntimeError(
                "skia-python could not be loaded (on headless Linux, install "
                "system libraries such as libegl1 and libgl1)"
            ) from exc
        globals()["skia"] = _skia_module
        loaded = _skia_module
    return loaded


type _Rect = tuple[float, float, float, float]
type _Affine = tuple[float, float, float, float, float, float]


class _HbFace(Protocol):
    upem: int


class _HbFont(Protocol):
    scale: tuple[int, int]

    def set_variations(self, variations: dict[str, float]) -> None: ...


class _HbGlyph(Protocol):
    codepoint: int


class _HbPosition(Protocol):
    x_offset: int
    y_offset: int
    x_advance: int
    y_advance: int


class _HbBuffer(Protocol):
    glyph_infos: Sequence[_HbGlyph]
    glyph_positions: Sequence[_HbPosition]

    def add_str(self, text: str) -> None: ...

    def guess_segment_properties(self) -> None: ...


class _HbModule(Protocol):
    def Face(self, data: bytes, index: int = 0) -> _HbFace: ...

    def Font(self, face: _HbFace) -> _HbFont: ...

    def Buffer(self) -> _HbBuffer: ...

    def shape(self, font: _HbFont, buffer: _HbBuffer) -> None: ...


_HB = cast(_HbModule, importlib.import_module("uharfbuzz"))


class SkiaRasterSurface:
    """Replay mil-space drawing calls on an in-memory Skia raster surface."""

    def __init__(
        self,
        width_px: int,
        height_px: int,
        *,
        text_mode: Literal["text", "paths"] = "text",
    ) -> None:
        skia_mod = _ensure_skia()
        surface = skia_mod.Surface(width_px, height_px)
        if surface is None:
            raise RuntimeError("Skia could not allocate the raster surface")
        self._surface = surface
        self._canvas = surface.getCanvas()
        self._clip_depth = 0
        self._stroke_budget = SvgStrokeBudget()
        self._text_mode = text_mode
        self._typefaces: dict[tuple[str, int], skia.Typeface | None] = {}
        self._font_paths: dict[tuple[str, int], Path | None] = {}
        self._font_face_indices: dict[tuple[str, int], int] = {}
        self._font_variations: dict[tuple[str, int], tuple[tuple[str, float], ...]] = {}
        self._hb_fonts: dict[
            tuple[str, int, tuple[tuple[str, float], ...]], tuple[_HbFont, int]
        ] = {}

    def clear(self, argb: int) -> None:
        self._canvas.clear(argb)

    def set_transform(self, matrix: _Affine) -> None:
        m11, m12, m21, m22, dx, dy = matrix
        self._canvas.setMatrix(
            skia.Matrix.MakeAll(m11, m21, dx, m12, m22, dy, 0.0, 0.0, 1.0)
        )

    def push_clip_rect(self, x: float, y: float, width: float, height: float) -> None:
        self._canvas.save()
        self._canvas.clipRect(skia.Rect.MakeXYWH(x, y, width, height), True)
        self._clip_depth += 1

    def pop_clip(self) -> None:
        if self._clip_depth == 0:
            raise RuntimeError("Paint IR clip stack underflow")
        self._canvas.restore()
        self._clip_depth -= 1

    def draw_lines(self, points: list[tuple[float, float]], pen: RasterPen) -> None:
        path = skia.Path()
        _append_points(path, points, close=False)
        self._draw_stroke(path, pen, closed=False)

    def draw_arc(
        self,
        rect: _Rect,
        start_degree: float,
        sweep_degree: float,
        pen: RasterPen,
    ) -> None:
        path = skia.Path()
        path.addArc(_rect(rect), start_degree, sweep_degree)
        self._draw_stroke(path, pen, closed=False)

    def draw_ellipse(
        self,
        rect: _Rect,
        *,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None:
        oval = _rect(rect)
        if brush is not None:
            self._canvas.drawOval(oval, _fill_paint(brush))
        if pen is not None:
            path = skia.Path()
            path.addOval(oval)
            self._draw_stroke(path, pen, closed=True)

    def draw_polygons(
        self,
        figures: list[list[tuple[float, float]]],
        *,
        evenodd: bool = False,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None:
        path = skia.Path()
        path.setFillType(
            skia.PathFillType.kEvenOdd if evenodd else skia.PathFillType.kWinding
        )
        for figure in figures:
            _append_points(path, figure, close=True)
        self._paint_path(path, pen, brush)

    def draw_rounded_rectangle(
        self,
        rect: _Rect,
        radius_x: float,
        radius_y: float,
        *,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None:
        rounded = _rect(rect)
        if brush is not None:
            self._canvas.drawRoundRect(rounded, radius_x, radius_y, _fill_paint(brush))
        if pen is not None:
            path = skia.Path()
            path.addRoundRect(rounded, radius_x, radius_y)
            self._draw_stroke(path, pen, closed=True)

    def draw_string(
        self,
        text: str,
        font_family: str,
        em_size: float,
        style: int,
        x: float,
        y: float,
        argb: int,
    ) -> bool:
        if self._text_mode == "paths":
            return self._draw_string_paths(
                text, font_family, em_size, style, x, y, argb
            )
        typeface = self._typeface(font_family, style)
        if typeface is None:
            return False
        font = skia.Font(typeface, em_size)
        font.setEdging(skia.Font.Edging.kAntiAlias)
        metrics = font.getMetrics()
        baseline = y - metrics.fAscent
        self._canvas.drawString(
            text, x, baseline, font, skia.Paint(Color=argb, AntiAlias=True)
        )
        self._text_decoration(x, baseline, font, metrics, style, argb, text)
        return True

    def _draw_string_paths(
        self,
        text: str,
        font_family: str,
        em_size: float,
        style: int,
        x: float,
        y: float,
        argb: int,
    ) -> bool:
        outlined = self.outline_string(text, font_family, em_size, style)
        if outlined is None:
            return False
        path, baseline, width = outlined
        path.offset(x, y)
        self._canvas.drawPath(path, skia.Paint(Color=argb, AntiAlias=True))
        typeface = self._typeface(font_family, style)
        assert typeface is not None
        font = skia.Font(typeface, em_size)
        self._text_decoration(
            x, y + baseline, font, font.getMetrics(), style, argb, text, width
        )
        return True

    def outline_string(
        self,
        text: str,
        font_family: str,
        em_size: float,
        style: int,
        *,
        include_decorations: bool = False,
    ) -> tuple[skia.Path, float, float] | None:
        """Shape one line into a local path, top-left baseline, and advance."""
        typeface = self._typeface(font_family, style)
        font_path = self._font_paths.get((font_family, style & 3))
        if typeface is None or font_path is None:
            return None
        font = skia.Font(typeface, em_size)
        variations = self._font_variations[(font_family, style & 3)]
        face_index = self._font_face_indices[(font_family, style & 3)]
        hb_font, units_per_em = self._harfbuzz_font(font_path, face_index, variations)
        buffer = _HB.Buffer()
        buffer.add_str(text)
        buffer.guess_segment_properties()
        _HB.shape(hb_font, buffer)
        scale = em_size / units_per_em
        baseline = -font.getMetrics().fAscent
        shear = _observed_arial_black_italic_shear(
            font_family, style, font_path, face_index, variations, typeface
        )
        skew = (
            skia.Matrix.MakeAll(1.0, -shear, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
            if shear
            else None
        )
        cursor_x, cursor_y = 0.0, baseline
        path = skia.Path()
        for glyph, position in zip(buffer.glyph_infos, buffer.glyph_positions):
            outline = font.getPath(glyph.codepoint)
            if not isinstance(outline, skia.Path):
                raise RuntimeError("font glyph has no outline for Skia path text")
            if skew is not None:
                # Glyph-local y is down. Shear before HB placement/parent affine.
                outline.transform(skew)
            path.addPath(
                outline,
                cursor_x + position.x_offset * scale,
                cursor_y - position.y_offset * scale,
            )
            cursor_x += position.x_advance * scale
            cursor_y -= position.y_advance * scale
        if include_decorations:
            metrics = font.getMetrics()
            thickness = max(1.0, em_size / 14.0)
            for bit, offset in (
                (4, metrics.fUnderlinePosition),
                (8, metrics.fStrikeoutPosition),
            ):
                if style & bit:
                    path.addRect(
                        skia.Rect.MakeXYWH(
                            0.0, baseline + offset - thickness / 2, cursor_x, thickness
                        )
                    )
        return path, baseline, cursor_x

    def draw_image_rgba(
        self,
        rgba: bytes,
        width_px: int,
        height_px: int,
        source_px: _Rect,
        destination: _Rect,
        opacity: float,
    ) -> None:
        image = _rgba_image(rgba, width_px, height_px)
        paint = skia.Paint(AntiAlias=True)
        paint.setAlphaf(opacity)
        self._canvas.drawImageRect(
            image,
            _rect(source_px),
            _rect(destination),
            skia.SamplingOptions(skia.FilterMode.kLinear),
            paint,
        )

    def to_png_bytes(self, *, dpi: tuple[float, float] | None = None) -> bytes:
        if self._clip_depth:
            raise RuntimeError("Paint IR clip stack is unbalanced")
        encoded = self._surface.makeImageSnapshot().encodeToData()
        if encoded is None:
            raise RuntimeError("Skia PNG encoding failed")
        png = bytes(encoded)
        return _with_png_dpi(png, dpi) if dpi is not None else png

    def _paint_path(
        self, path: skia.Path, pen: RasterPen | None, brush: RasterBrush | None
    ) -> None:
        if brush is not None:
            self._canvas.drawPath(path, _fill_paint(brush))
        if pen is not None:
            self._draw_stroke(path, pen, closed=True)

    def _draw_stroke(self, path: skia.Path, pen: RasterPen, *, closed: bool) -> None:
        if _native_cap_equivalent(pen, closed=closed):
            self._canvas.drawPath(path, self._stroke_paint(pen))
            return
        measure = skia.PathMeasure(path, False)
        while True:
            if measure.getLength() > 0.0:
                for start, end, start_cap, end_cap in _painted_intervals(
                    measure.getLength(),
                    _stroke_fields(pen),
                    self._stroke_budget,
                    closed=measure.isClosed(),
                ):
                    self._draw_stroke_interval(
                        measure, pen, start, end, start_cap, end_cap
                    )
            if not measure.nextContour():
                break

    def _draw_stroke_interval(
        self,
        measure: skia.PathMeasure,
        pen: RasterPen,
        start: float,
        end: float,
        start_cap: str,
        end_cap: str,
    ) -> None:
        if end > start:
            segment = skia.Path()
            measure.getSegment(start, end, segment, True)
            paint = self._stroke_paint(pen, dashed=False)
            paint.setStrokeCap(skia.Paint.kButt_Cap)
            self._canvas.drawPath(segment, paint)
        start_sample = measure.getPosTan(start)
        end_sample = measure.getPosTan(end)
        if start_sample is None or end_sample is None:
            return
        start_point, start_tangent = start_sample
        end_point, end_tangent = end_sample
        self._draw_cap(start_point, -start_tangent, start_cap, pen)
        self._draw_cap(end_point, end_tangent, end_cap, pen)

    def _draw_cap(
        self, point: skia.Point, tangent: skia.Point, cap: str, pen: RasterPen
    ) -> None:
        if cap == "flat":
            return
        radius = pen.width / 2.0
        if cap == "round":
            self._canvas.drawCircle(
                point.x(), point.y(), radius, skia.Paint(Color=pen.argb, AntiAlias=True)
            )
            return
        tx, ty = tangent.x(), tangent.y()
        nx, ny = -ty * radius, tx * radius
        px, py = point.x(), point.y()
        shape = skia.Path()
        shape.moveTo(px - nx, py - ny)
        shape.lineTo(px + nx, py + ny)
        if cap == "square":
            shape.lineTo(px + nx + tx * radius, py + ny + ty * radius)
            shape.lineTo(px - nx + tx * radius, py - ny + ty * radius)
        else:
            shape.lineTo(px + tx * radius, py + ty * radius)
        shape.close()
        self._canvas.drawPath(shape, skia.Paint(Color=pen.argb, AntiAlias=True))

    def _stroke_paint(self, pen: RasterPen, *, dashed: bool = True) -> skia.Paint:
        device_width = self._canvas.getTotalMatrix().mapRadius(pen.width)
        return _stroke_paint(pen, hairline=device_width < 1.0, dashed=dashed)

    def _typeface(self, family: str, style: int) -> skia.Typeface | None:
        key = family, style & 3
        if key not in self._typefaces:
            resolved = resolve_font_with_style(
                family, bold=bool(style & 1), italic=bool(style & 2)
            )
            self._font_paths[key] = resolved.path
            face_index = (
                font_collection_face_index(str(resolved.path), family)
                if resolved.path is not None
                else 0
            )
            self._font_face_indices[key] = face_index
            variations = (
                _named_font_variations(resolved.path, family, style, face_index)
                if resolved.path is not None
                else ()
            )
            self._font_variations[key] = variations
            typeface = (
                skia.Typeface.MakeFromFile(str(resolved.path), face_index)
                if resolved.path is not None
                else None
            )
            if typeface is not None and variations:
                typeface = _clone_variable_typeface(typeface, variations)
            self._typefaces[key] = typeface
        return self._typefaces[key]

    def _harfbuzz_font(
        self, path: Path, face_index: int, variations: tuple[tuple[str, float], ...]
    ) -> tuple[_HbFont, int]:
        key = str(path), face_index, variations
        if key not in self._hb_fonts:
            face = _HB.Face(path.read_bytes(), face_index)
            font = _HB.Font(face)
            font.scale = (face.upem, face.upem)
            if variations:
                font.set_variations(dict(variations))
            self._hb_fonts[key] = font, face.upem
        return self._hb_fonts[key]

    def _text_decoration(
        self,
        x: float,
        baseline: float,
        font: skia.Font,
        metrics: skia.FontMetrics,
        style: int,
        argb: int,
        text: str,
        width: float | None = None,
    ) -> None:
        if not style & 12:
            return
        width = font.measureText(text) if width is None else width
        paint = skia.Paint(Color=argb, AntiAlias=True)
        paint.setStrokeWidth(max(1.0, font.getSize() / 14.0))
        for bit, offset in (
            (4, metrics.fUnderlinePosition),
            (8, metrics.fStrikeoutPosition),
        ):
            if style & bit:
                self._canvas.drawLine(
                    x, baseline + offset, x + width, baseline + offset, paint
                )


@lru_cache(maxsize=128)
def _named_font_variations(
    path: Path, family: str, style: int, face_index: int
) -> tuple[tuple[str, float], ...]:
    requested = " ".join(
        part
        for part in (family, "Bold" if style & 1 else "", "Italic" if style & 2 else "")
        if part
    ).casefold()
    try:
        with TTFont(path, lazy=True, fontNumber=face_index) as font:
            return _find_named_variations(font, requested)
    except (OSError, TTLibError):
        return ()


def _find_named_variations(
    font: TTFont, requested: str
) -> tuple[tuple[str, float], ...]:
    if "fvar" not in font:
        return ()
    names = font["name"]
    base = names.getDebugName(16) or names.getDebugName(1)
    if base is None:
        return ()
    for instance in font["fvar"].instances:
        subfamily = names.getDebugName(instance.subfamilyNameID)
        if subfamily is not None and f"{base} {subfamily}".casefold() == requested:
            return tuple(
                sorted(
                    (axis, float(value)) for axis, value in instance.coordinates.items()
                )
            )
    return ()


def _clone_variable_typeface(
    typeface: skia.Typeface, variations: tuple[tuple[str, float], ...]
) -> skia.Typeface | None:
    coordinates = skia.FontArguments.VariationPosition.Coordinates(
        skia.FontArguments.VariationPosition.Coordinate(
            # codec: OpenType axis tag is four ASCII bytes
            int.from_bytes(axis.encode("ascii"), "big"),
            value,
        )
        for axis, value in variations
    )
    position = skia.FontArguments.VariationPosition(coordinates)
    arguments = skia.FontArguments().setVariationDesignPosition(position)
    return typeface.makeClone(arguments)


def _observed_arial_black_italic_shear(
    family: str,
    style: int,
    font_path: Path,
    face_index: int,
    variations: tuple[tuple[str, float], ...],
    typeface: skia.Typeface,
) -> float:
    """Finite GDI+ outline operation for the independently observed program.

    This is separate from WPF bearing/measurement style simulations. Program
    hashes remain audit provenance, rather than binary-specific admission.
    """
    if (
        family.casefold() != "arial black"
        or style & 3 != 2
        or variations
        or typeface.fontStyle().slant() != skia.FontStyle.kUpright_Slant
        or typeface.fontStyle().weight() != 900
    ):
        return 0.0
    with TTFont(font_path, fontNumber=face_index, lazy=True) as program:
        names = program["name"]
        legacy_family = (names.getDebugName(1) or "").casefold()
        typographic_family = (names.getDebugName(16) or "").casefold()
        if (
            legacy_family != "arial black"
            or typeface.getFamilyName().casefold()
            not in (legacy_family, typographic_family)
            or "fvar" in program
            or program["head"].macStyle & 2
            or program["OS/2"].fsSelection & 1
            or program["post"].italicAngle != 0.0
        ):
            return 0.0
    return 87.0 / 256.0


def _rect(rect: _Rect) -> skia.Rect:
    return skia.Rect.MakeXYWH(*rect)


def _append_points(
    path: skia.Path, points: Sequence[tuple[float, float]], *, close: bool
) -> None:
    if not points:
        return
    path.moveTo(*points[0])
    for point in points[1:]:
        path.lineTo(*point)
    if close:
        path.close()


def _fill_paint(brush: RasterBrush) -> skia.Paint:
    paint = skia.Paint(AntiAlias=True)
    if isinstance(brush, int):
        paint.setColor(brush)
    elif isinstance(brush, RasterLinearGradient):
        shader = skia.GradientShader.MakeLinear(
            [skia.Point(*brush.start), skia.Point(*brush.end)],
            [brush.start_argb, brush.end_argb],
            mode=skia.TileMode.kClamp,
            flags=skia.GradientShader.kInterpolateColorsInPremul_Flag,
        )
        paint.setShader(shader)
    elif isinstance(brush, RasterPattern):
        image = _rgba_image(brush.rgba, brush.width_px, brush.height_px)
        slope = math.radians(brush.slope_degree)
        cosine, sine = math.cos(slope), math.sin(slope)
        scale_x = brush.size[0] / brush.width_px
        scale_y = brush.size[1] / brush.height_px
        tile_matrix = skia.Matrix.MakeAll(
            cosine * scale_x,
            -sine * scale_y,
            brush.origin[0],
            sine * scale_x,
            cosine * scale_y,
            brush.origin[1],
            0.0,
            0.0,
            1.0,
        )
        paint.setShader(
            image.makeShader(
                skia.TileMode.kRepeat,
                skia.TileMode.kRepeat,
                skia.SamplingOptions(skia.FilterMode.kLinear),
                tile_matrix,
            )
        )
        paint.setAlphaf(brush.opacity)
    else:
        raise TypeError("unsupported raster brush")
    return paint


def _rgba_image(rgba: bytes, width_px: int, height_px: int) -> skia.Image:
    return skia.Image.frombytes(
        rgba,
        skia.ISize.Make(width_px, height_px),
        skia.ColorType.kRGBA_8888_ColorType,
        skia.AlphaType.kUnpremul_AlphaType,
    )


def _native_cap_equivalent(pen: RasterPen, *, closed: bool) -> bool:
    if closed:
        return not pen.dash_values or pen.dash_cap != "triangle"
    cap = pen.dash_cap if pen.dash_values else pen.start_cap
    return pen.start_cap == pen.end_cap == cap and cap != "triangle"


def _stroke_fields(pen: RasterPen) -> dict[str, object]:
    return {
        "realized_width_mil": pen.width,
        "start_cap": pen.start_cap,
        "end_cap": pen.end_cap,
        "dash_cap": pen.dash_cap,
        "dash_values": pen.dash_values,
        "dash_offset": pen.dash_offset,
    }


def _stroke_paint(pen: RasterPen, *, hairline: bool, dashed: bool) -> skia.Paint:
    paint = skia.Paint(Color=pen.argb, AntiAlias=True)
    paint.setStyle(skia.Paint.kStroke_Style)
    paint.setStrokeWidth(0.0 if hairline else pen.width)
    cap = pen.dash_cap if pen.dash_values else pen.start_cap
    paint.setStrokeCap(
        {
            "round": skia.Paint.kRound_Cap,
            "square": skia.Paint.kSquare_Cap,
        }.get(cap, skia.Paint.kButt_Cap)
    )
    paint.setStrokeJoin(
        {
            "round": skia.Paint.kRound_Join,
            "bevel": skia.Paint.kBevel_Join,
        }.get(pen.line_join, skia.Paint.kMiter_Join)
    )
    paint.setStrokeMiter(pen.miter_limit)
    if dashed and pen.dash_values:
        values = [value * pen.width for value in pen.dash_values]
        if len(values) % 2:
            values *= 2
        paint.setPathEffect(
            skia.DashPathEffect.Make(values, pen.dash_offset * pen.width)
        )
    return paint


def _with_png_dpi(png: bytes, dpi: tuple[float, float]) -> bytes:
    if png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR":
        raise RuntimeError("Skia returned invalid PNG bytes")
    pixels_per_meter = tuple(round(value / 0.0254) for value in dpi)
    payload = struct.pack(">IIB", *pixels_per_meter, 1)
    chunk_type = b"pHYs"
    chunk = (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", zlib.crc32(chunk_type + payload))
    )
    return png[:33] + chunk + png[33:]
