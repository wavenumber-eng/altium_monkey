"""Windows GDI+ text measurement, outline, and raster helpers."""

import ctypes
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from ctypes import (
    Structure,
    byref,
    c_float,
    c_int,
    c_ubyte,
    c_uint,
    c_void_p,
    c_wchar_p,
)
from dataclasses import dataclass
import logging
import math
from typing import cast

log = logging.getLogger(__name__)

type TextOutlineContour = list[tuple[float, float]]
type TextOutline = tuple[list[TextOutlineContour], bool]


def _utf16_code_units(value: str) -> int:
    """Return the wchar count expected by Windows GDI+ string APIs."""
    # codec: UTF-16 code-unit count for GDI+
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _ctypes_windll() -> object | None:
    """
    Return ctypes.windll on Windows hosts.
    """
    return getattr(ctypes, "windll", None)


class RectF(Structure):
    """
    GDI+ RectF structure.
    """

    _fields_ = [("X", c_float), ("Y", c_float), ("Width", c_float), ("Height", c_float)]


class GdiplusStartupInput(Structure):
    """
    GDI+ startup input structure.
    """

    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", c_void_p),
        ("SuppressBackgroundThread", c_int),
        ("SuppressExternalCodecs", c_int),
    ]


class PointF(Structure):
    """
    GDI+ PointF structure.
    """

    _fields_ = [("X", c_float), ("Y", c_float)]


class GdiplusTextMeasurer:
    """
    Wrapper for GDI+ text measurement.

    Uses Windows GDI+ MeasureString with GenericTypographic format,
    which is what Altium uses for pin names and designators.
    """

    def __init__(
        self,
        font_family: str = "Arial",
        font_size_px: float = 8.0,
        *,
        bold: bool = False,
        italic: bool = False,
    ) -> None:
        """
        Initialize GDI+ text measurer.

        Args:
            font_family: Font family name (default "Arial")
            font_size_px: Font size in pixels (default 8.0)
            bold: Use GDI+ bold style bit
            italic: Use GDI+ italic style bit
        """
        self._gdiplus = None
        self._token = None
        self._font = None
        self._font_family = None
        self._graphics = None
        self._string_format = None
        self._hdc = None
        self._font_family_name = font_family
        self._font_size = font_size_px
        self._bold = bool(bold)
        self._italic = bool(italic)
        self._initialized = False

        self._initialize()

    def _initialize(self) -> bool:
        """
        Initialize GDI+ resources.
        """
        try:
            windll = _ctypes_windll()
            if windll is None:
                return False
            self._gdiplus = getattr(windll, "gdiplus")
            gdi32 = getattr(windll, "gdi32")

            # GDI+ Startup
            self._token = ctypes.c_ulong()
            startup = GdiplusStartupInput(1, None, 0, 0)
            status = self._gdiplus.GdiplusStartup(
                byref(self._token), byref(startup), None
            )
            if status != 0:
                log.warning("GdiplusStartup failed with status %d", status)
                return False

            # Create font family
            self._font_family = c_void_p()
            status = self._gdiplus.GdipCreateFontFamilyFromName(
                c_wchar_p(self._font_family_name), None, byref(self._font_family)
            )
            if status != 0:
                log.warning(
                    "GdipCreateFontFamilyFromName failed with status %d", status
                )
                return False

            # Create font (Unit 2 = UnitPixel, style bits: 1=Bold, 2=Italic)
            self._font = c_void_p()
            style = 0
            if self._bold:
                style |= 1
            if self._italic:
                style |= 2
            status = self._gdiplus.GdipCreateFont(
                self._font_family,
                c_float(self._font_size),
                style,
                2,
                byref(self._font),
            )
            if status != 0:
                log.warning("GdipCreateFont failed with status %d", status)
                return False

            # Create graphics from DC
            self._hdc = gdi32.CreateCompatibleDC(None)
            self._graphics = c_void_p()
            status = self._gdiplus.GdipCreateFromHDC(self._hdc, byref(self._graphics))
            if status != 0:
                log.warning("GdipCreateFromHDC failed with status %d", status)
                return False

            # Get GenericTypographic string format
            self._string_format = c_void_p()
            status = self._gdiplus.GdipStringFormatGetGenericTypographic(
                byref(self._string_format)
            )
            if status != 0:
                log.warning(
                    "GdipStringFormatGetGenericTypographic failed with status %d",
                    status,
                )
                return False

            self._initialized = True
            return True

        except Exception as e:
            log.warning("Failed to initialize GDI+: %s", e)
            return False

    def measure(self, text: str) -> tuple[float, float]:
        """
        Measure text width and height using GDI+.

        Args:
            text: Text string to measure

        Returns:
            Tuple of (width, height) in pixels
        """
        if not self._initialized or not text:
            return (0.0, 0.0)

        layout_rect = RectF(0, 0, 10000, 100)
        bounding_box = RectF()
        codepoints_fitted = c_int()
        lines_filled = c_int()
        gdiplus = self._gdiplus
        if gdiplus is None:
            return (0.0, 0.0)

        status = gdiplus.GdipMeasureString(
            self._graphics,
            c_wchar_p(text),
            _utf16_code_units(text),
            self._font,
            byref(layout_rect),
            self._string_format,
            byref(bounding_box),
            byref(codepoints_fitted),
            byref(lines_filled),
        )

        if status != 0:
            log.warning(
                "GdipMeasureString failed with status %d for '%s'", status, text
            )
            return (0.0, 0.0)

        return (bounding_box.Width, bounding_box.Height)

    def measure_width(self, text: str) -> float:
        """
        Measure just the width of text.
        """
        return self.measure(text)[0]

    def __del__(self) -> None:
        """
        Cleanup GDI+ resources.
        """
        if self._gdiplus is None:
            return

        try:
            if self._font:
                self._gdiplus.GdipDeleteFont(self._font)
            if self._font_family:
                self._gdiplus.GdipDeleteFontFamily(self._font_family)
            if self._graphics:
                self._gdiplus.GdipDeleteGraphics(self._graphics)
            if self._hdc:
                windll = _ctypes_windll()
                if windll is not None:
                    getattr(windll, "gdi32").DeleteDC(self._hdc)
            if self._token:
                self._gdiplus.GdiplusShutdown(self._token)
        except Exception:
            pass  # Ignore cleanup errors


# Global singleton for default Arial 8px measurements
_default_measurer: GdiplusTextMeasurer | None = None


def get_gdiplus_text_width(
    text: str,
    font_size_px: float = 8.0,
    font_name: str = "Arial",
    *,
    bold: bool = False,
    italic: bool = False,
) -> float:
    """
    Get text width using GDI+ MeasureString.

    Args:
        text: Text to measure
        font_size_px: Font size in pixels (default 8.0)
        font_name: Font family name (default "Arial")
        bold: Use GDI+ bold style bit
        italic: Use GDI+ italic style bit

    Returns:
        Text width in pixels (GDI+ raw units, not scaled for SVG)
    """
    global _default_measurer

    if font_size_px == 8.0 and font_name == "Arial" and not bold and not italic:
        if _default_measurer is None:
            _default_measurer = GdiplusTextMeasurer("Arial", 8.0)
        return _default_measurer.measure_width(text)
    else:
        # For non-default sizes/fonts, create a temporary measurer
        measurer = GdiplusTextMeasurer(
            font_name,
            font_size_px,
            bold=bold,
            italic=italic,
        )
        return measurer.measure_width(text)


def _resolve_gdiplus_font_family(
    gdiplus: object,
    families: dict[str, c_void_p | None],
    name: str,
) -> c_void_p | None:
    if name in families:
        return families[name]
    family = c_void_p()
    status = getattr(gdiplus, "GdipCreateFontFamilyFromName")(
        c_wchar_p(name), None, byref(family)
    )
    resolved = family if status == 0 else None
    families[name] = resolved
    return resolved


class GdiplusTextOutliner:
    """
    Extract flattened GDI+ glyph outlines via GdipAddPathString.

    Uses the GenericTypographic format so outlines land exactly where
    Altium's GDI+ DrawString paints them; the layout-box top-left is the
    coordinate origin and y grows downward. Units are whatever unit the
    em size is given in (the flat API works in world units).
    """

    def __init__(self) -> None:
        # Calls are guarded by initialization; None is the runtime sentinel.
        self._gdiplus = cast(ctypes.CDLL, None)
        self._token = None
        self._string_format = None
        self._families: dict[str, c_void_p | None] = {}
        self._initialized = False
        self._initialize()

    def _initialize(self) -> bool:
        """
        Initialize GDI+ and the GenericTypographic string format.
        """
        try:
            windll = _ctypes_windll()
            if windll is None:
                return False
            self._gdiplus = getattr(windll, "gdiplus")
            self._token = ctypes.c_ulong()
            startup = GdiplusStartupInput(1, None, 0, 0)
            status = self._gdiplus.GdiplusStartup(
                byref(self._token), byref(startup), None
            )
            if status != 0:
                log.warning("GdiplusStartup failed with status %d", status)
                return False
            self._string_format = c_void_p()
            status = self._gdiplus.GdipStringFormatGetGenericTypographic(
                byref(self._string_format)
            )
            if status != 0:
                log.warning(
                    "GdipStringFormatGetGenericTypographic failed with status %d",
                    status,
                )
                return False
            self._initialized = True
            return True
        except Exception as e:
            log.warning("Failed to initialize GDI+ outliner: %s", e)
            return False

    def _family(self, name: str) -> c_void_p | None:
        """
        Return a cached GDI+ font family handle, or None if unresolvable.
        """
        return _resolve_gdiplus_font_family(self._gdiplus, self._families, name)

    def outline(
        self,
        text: str,
        font_family: str,
        em_size: float,
        *,
        bold: bool = False,
        italic: bool = False,
        underline: bool = False,
        strikeout: bool = False,
        flatness: float = 0.25,
    ) -> TextOutline | None:
        """
        Return (contours, evenodd) for one line of text, or None.

        None means GDI+ is unavailable, the family is unresolvable, or
        extraction failed; empty text yields ([], False). Contours are
        closed polygons flattened to within `flatness` of the true
        outline, in em-size units, y-down, origin at layout top-left.
        """
        if not self._initialized:
            return None
        if not text:
            return ([], False)
        family = self._family(font_family)
        if family is None:
            return None
        path = self._build_string_path(
            text, family, em_size, bold, italic, underline, strikeout, flatness
        )
        if path is None:
            return None
        try:
            return self._read_path(path)
        finally:
            self._gdiplus.GdipDeletePath(path)

    def _build_string_path(
        self,
        text: str,
        family: c_void_p,
        em_size: float,
        bold: bool,
        italic: bool,
        underline: bool,
        strikeout: bool,
        flatness: float,
    ) -> c_void_p | None:
        """
        Create a flattened GDI+ path holding the string outline.
        """
        path = c_void_p()
        # 1 = FillModeWinding; AddString overrides with the glyph fill mode.
        if self._gdiplus.GdipCreatePath(1, byref(path)) != 0:
            return None
        style = (
            (1 if bold else 0)
            | (2 if italic else 0)
            | (4 if underline else 0)
            | (8 if strikeout else 0)
        )
        layout = RectF(0.0, 0.0, 0.0, 0.0)
        status = self._gdiplus.GdipAddPathString(
            path,
            c_wchar_p(text),
            _utf16_code_units(text),
            family,
            style,
            c_float(em_size),
            byref(layout),
            self._string_format,
        )
        if status == 0:
            status = self._gdiplus.GdipFlattenPath(path, None, c_float(flatness))
        if status != 0:
            log.warning("GDI+ string path extraction failed with status %d", status)
            self._gdiplus.GdipDeletePath(path)
            return None
        return path

    def _read_path(self, path: c_void_p) -> TextOutline | None:
        """
        Read a flattened path back as closed polygon contours.
        """
        count = c_int()
        if self._gdiplus.GdipGetPointCount(path, byref(count)) != 0:
            return None
        fill_mode = c_int()
        if self._gdiplus.GdipGetPathFillMode(path, byref(fill_mode)) != 0:
            return None
        evenodd = fill_mode.value == 0
        if count.value <= 0:
            return ([], evenodd)
        points = (PointF * count.value)()
        types = (c_ubyte * count.value)()
        if self._gdiplus.GdipGetPathPoints(path, points, count.value) != 0:
            return None
        if self._gdiplus.GdipGetPathTypes(path, types, count.value) != 0:
            return None
        contours: list[TextOutlineContour] = []
        for index in range(count.value):
            # Segment type 0 starts a new figure; flattened paths hold
            # only start/line segments plus the 0x80 close-figure flag.
            if types[index] & 0x07 == 0:
                contours.append([])
            contours[-1].append((points[index].X, points[index].Y))
        return (contours, evenodd)

    def __del__(self) -> None:
        """
        Cleanup GDI+ resources.
        """
        if self._gdiplus is None:
            return
        try:
            for family in self._families.values():
                if family:
                    self._gdiplus.GdipDeleteFontFamily(family)
            if self._token:
                self._gdiplus.GdiplusShutdown(self._token)
        except Exception:
            pass  # Ignore cleanup errors


_default_outliner: GdiplusTextOutliner | None = None


def get_gdiplus_text_outline(
    text: str,
    font_family: str,
    em_size: float,
    *,
    bold: bool = False,
    italic: bool = False,
    underline: bool = False,
    strikeout: bool = False,
    flatness: float = 0.25,
) -> TextOutline | None:
    """
    Extract one line of text as flattened GDI+ outline polygons.

    Returns (contours, evenodd) in em-size units (y-down, origin at the
    layout-box top-left), or None when GDI+ or the family is unavailable.
    """
    global _default_outliner
    if _default_outliner is None:
        _default_outliner = GdiplusTextOutliner()
    return _default_outliner.outline(
        text,
        font_family,
        em_size,
        bold=bold,
        italic=italic,
        underline=underline,
        strikeout=strikeout,
        flatness=flatness,
    )


class GpRect(Structure):
    """
    GDI+ integer rectangle structure.
    """

    _fields_ = [("X", c_int), ("Y", c_int), ("Width", c_int), ("Height", c_int)]


class BitmapData(Structure):
    """
    GDI+ BitmapData structure for LockBits readback.
    """

    _fields_ = [
        ("Width", c_uint),
        ("Height", c_uint),
        ("Stride", c_int),
        ("PixelFormat", c_int),
        ("Scan0", c_void_p),
        ("Reserved", c_void_p),
    ]


_PIXEL_FORMAT_32BPP_ARGB = 0x0026200A
_UNIT_WORLD = 0
_UNIT_PIXEL = 2
_COMBINE_MODE_REPLACE = 0
_COMBINE_MODE_INTERSECT = 1
_LINE_CAPS = {"flat": 0, "square": 1, "round": 2, "triangle": 3}
_DASH_CAPS = {"flat": 0, "round": 2, "triangle": 3}
_NAMED_DASH_STYLES = {"dot": 2, "dash_dot": 3, "dash_dot_dot": 4}
_LINE_JOINS = {"miter": 0, "bevel": 1, "round": 2, "miter_clipped": 3}

type RasterMatrix = tuple[float, float, float, float, float, float]


@dataclass(frozen=True, slots=True)
class RasterPen:
    """GDI+ pen description in world units (dash values in pen widths)."""

    argb: int
    width: float
    start_cap: str = "flat"
    end_cap: str = "flat"
    dash_cap: str = "flat"
    dash_style: str = "solid"
    line_join: str = "miter"
    miter_limit: float = 10.0
    dash_values: tuple[float, ...] = ()
    dash_offset: float = 0.0


@dataclass(frozen=True, slots=True)
class RasterLinearGradient:
    """GDI+ linear gradient brush description in world units."""

    start: tuple[float, float]
    end: tuple[float, float]
    start_argb: int
    end_argb: int


@dataclass(frozen=True, slots=True)
class RasterPattern:
    """Decoded PNG tile and its transform in Paint IR world coordinates."""

    rgba: bytes
    width_px: int
    height_px: int
    origin: tuple[float, float]
    size: tuple[float, float]
    slope_degree: float
    opacity: float


type RasterBrush = int | RasterLinearGradient | RasterPattern


def _polygon_bounds(
    figures: list[list[tuple[float, float]]],
) -> tuple[float, float, float, float]:
    points = [point for figure in figures for point in figure]
    left = min(point[0] for point in points)
    top = min(point[1] for point in points)
    return (
        left,
        top,
        max(point[0] for point in points) - left,
        max(point[1] for point in points) - top,
    )


def _gradient_span(
    brush: RasterLinearGradient, bounds: tuple[float, float, float, float]
) -> tuple[float, float]:
    x, y, width, height = bounds
    dx = brush.end[0] - brush.start[0]
    dy = brush.end[1] - brush.start[1]
    length = math.hypot(dx, dy)
    if length == 0.0 or not math.isfinite(length):
        raise RuntimeError("GDI+ gradient axis is unrepresentable")
    values = tuple(
        ((px - brush.start[0]) * (dx / length) + (py - brush.start[1]) * (dy / length))
        / length
        for px in (x, x + width)
        for py in (y, y + height)
    )
    lower, upper = min(0.0, *values), max(1.0, *values)
    if not math.isfinite(lower) or not math.isfinite(upper):
        raise RuntimeError("GDI+ gradient span is unrepresentable")
    return lower, upper


class GdiplusRasterSurface:
    """
    A 32bpp ARGB GDI+ raster surface for Paint IR replay.

    Uses SmoothingMode/TextRenderingHint AntiAlias and GenericTypographic
    string layout for rendering replayed Paint IR pixels. All geometry is expressed
    in world units under the caller-provided world transform.
    """

    def __init__(self, width_px: int, height_px: int) -> None:
        # Calls are guarded by initialization; None is the runtime sentinel.
        self._gdiplus = cast(ctypes.CDLL, None)
        self._token = None
        self._bitmap = None
        self._graphics = None
        self._string_format = None
        self._families: dict[str, c_void_p | None] = {}
        self._clip_stack: list[c_void_p] = []
        self.width_px = int(width_px)
        self.height_px = int(height_px)
        self._initialized = self._initialize()

    def _initialize(self) -> bool:
        """
        Start GDI+ and create the bitmap, graphics, and string format.
        """
        try:
            windll = _ctypes_windll()
            if windll is None:
                return False
            self._gdiplus = getattr(windll, "gdiplus")
            self._token = ctypes.c_ulong()
            startup = GdiplusStartupInput(1, None, 0, 0)
            if self._gdiplus.GdiplusStartup(byref(self._token), byref(startup), None):
                return False
            return self._create_surface_objects()
        except Exception as error:
            log.warning("Failed to initialize GDI+ raster surface: %s", error)
            return False

    def _create_surface_objects(self) -> bool:
        """
        Create the backing bitmap, its graphics context, and text format.
        """
        self._bitmap = c_void_p()
        status = self._gdiplus.GdipCreateBitmapFromScan0(
            c_int(self.width_px),
            c_int(self.height_px),
            c_int(0),
            c_int(_PIXEL_FORMAT_32BPP_ARGB),
            None,
            byref(self._bitmap),
        )
        if status != 0:
            log.warning("GdipCreateBitmapFromScan0 failed with status %d", status)
            return False
        self._graphics = c_void_p()
        if self._gdiplus.GdipGetImageGraphicsContext(
            self._bitmap, byref(self._graphics)
        ):
            return False
        # GDI+ uses 4 for both AntiAlias smoothing and AntiAlias text rendering.
        self._gdiplus.GdipSetSmoothingMode(self._graphics, c_int(4))
        self._gdiplus.GdipSetTextRenderingHint(self._graphics, c_int(4))
        self._string_format = c_void_p()
        return (
            self._gdiplus.GdipStringFormatGetGenericTypographic(
                byref(self._string_format)
            )
            == 0
        )

    @property
    def available(self) -> bool:
        """
        Whether the surface is usable on this host.
        """
        return self._initialized

    def clear(self, argb: int) -> None:
        """
        Fill the whole surface with one ARGB color.
        """
        self._gdiplus.GdipGraphicsClear(self._graphics, c_uint(argb))

    def set_transform(self, matrix: RasterMatrix) -> None:
        """
        Set the world transform (m11, m12, m21, m22, dx, dy).
        """
        handle = c_void_p()
        if self._gdiplus.GdipCreateMatrix2(
            *(c_float(value) for value in matrix), byref(handle)
        ):
            raise RuntimeError("GdipCreateMatrix2 failed")
        try:
            if self._gdiplus.GdipSetWorldTransform(self._graphics, handle):
                raise RuntimeError("GdipSetWorldTransform failed")
        finally:
            self._gdiplus.GdipDeleteMatrix(handle)

    def push_clip_rect(self, x: float, y: float, width: float, height: float) -> None:
        """
        Intersect the clip with a rectangle in the current world frame.
        """
        region = c_void_p()
        if self._gdiplus.GdipCreateRegion(byref(region)):
            raise RuntimeError("GdipCreateRegion failed")
        self._gdiplus.GdipGetClip(self._graphics, region)
        self._clip_stack.append(region)
        self._gdiplus.GdipSetClipRect(
            self._graphics,
            c_float(x),
            c_float(y),
            c_float(width),
            c_float(height),
            c_int(_COMBINE_MODE_INTERSECT),
        )

    def pop_clip(self) -> None:
        """
        Restore the clip captured by the matching push.
        """
        region = self._clip_stack.pop()
        self._gdiplus.GdipSetClipRegion(
            self._graphics, region, c_int(_COMBINE_MODE_REPLACE)
        )
        self._gdiplus.GdipDeleteRegion(region)

    def draw_lines(self, points: list[tuple[float, float]], pen: RasterPen) -> None:
        """
        Stroke one connected polyline.
        """
        buffer = (PointF * len(points))(*(PointF(x, y) for x, y in points))
        with self._pen(pen) as handle:
            self._gdiplus.GdipDrawLines(
                self._graphics, handle, buffer, c_int(len(points))
            )

    def draw_arc(
        self,
        rect: tuple[float, float, float, float],
        start_degree: float,
        sweep_degree: float,
        pen: RasterPen,
    ) -> None:
        """
        Stroke an elliptical arc; rect is (x, y, width, height) in world units.
        """
        with self._pen(pen) as handle:
            self._gdiplus.GdipDrawArc(
                self._graphics,
                handle,
                *(c_float(value) for value in rect),
                c_float(start_degree),
                c_float(sweep_degree),
            )

    def draw_ellipse(
        self,
        rect: tuple[float, float, float, float],
        *,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None:
        """
        Fill and/or stroke an ellipse bounded by rect (x, y, width, height).
        """
        coordinates = tuple(c_float(value) for value in rect)
        if brush is not None:
            with self._brush(brush, rect) as handle:
                self._gdiplus.GdipFillEllipse(self._graphics, handle, *coordinates)
        if pen is not None:
            with self._pen(pen) as handle:
                self._gdiplus.GdipDrawEllipse(self._graphics, handle, *coordinates)

    def draw_polygons(
        self,
        figures: list[list[tuple[float, float]]],
        *,
        evenodd: bool = False,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None:
        """
        Fill and/or stroke closed polygon figures as one path.
        """
        path = self._create_path(evenodd)
        try:
            for figure in figures:
                buffer = (PointF * len(figure))(*(PointF(x, y) for x, y in figure))
                if self._gdiplus.GdipAddPathPolygon(path, buffer, c_int(len(figure))):
                    raise RuntimeError("GdipAddPathPolygon failed")
            self._paint_path(path, pen, brush, _polygon_bounds(figures))
        finally:
            self._gdiplus.GdipDeletePath(path)

    def draw_rounded_rectangle(
        self,
        rect: tuple[float, float, float, float],
        radius_x: float,
        radius_y: float,
        *,
        pen: RasterPen | None = None,
        brush: RasterBrush | None = None,
    ) -> None:
        """
        Fill and/or stroke a rounded rectangle (x, y, width, height).
        """
        path = self._create_path(False)
        try:
            if radius_x > 0.0 and radius_y > 0.0:
                self._add_rounded_rectangle(path, rect, radius_x, radius_y)
            elif pen is not None and pen.dash_values:
                x, y, width, height = rect
                if radius_x == 0.0 and radius_y == 0.0 and width > 0.0 and height > 0.0:
                    # Native DrawRectangle starts at top-left in its Y-down
                    # frame. Paint IR is Y-up: preserve that start and traversal.
                    points = (
                        PointF(x, y + height),
                        PointF(x + width, y + height),
                        PointF(x + width, y),
                        PointF(x, y),
                    )
                else:
                    # Preserve the existing degenerate path operation.
                    points = (
                        PointF(x, y),
                        PointF(x, y + height),
                        PointF(x + width, y + height),
                        PointF(x + width, y),
                    )
                buffer = (PointF * len(points))(*points)
                if self._gdiplus.GdipAddPathPolygon(path, buffer, c_int(len(points))):
                    raise RuntimeError("GdipAddPathPolygon failed")
            else:
                self._gdiplus.GdipAddPathRectangle(
                    path, *(c_float(value) for value in rect)
                )
            self._paint_path(path, pen, brush, rect)
        finally:
            self._gdiplus.GdipDeletePath(path)

    def _add_rounded_rectangle(
        self,
        path: c_void_p,
        rect: tuple[float, float, float, float],
        radius_x: float,
        radius_y: float,
    ) -> None:
        """
        Append four corner arcs joined by implicit lines and close the figure.
        """
        x, y, width, height = rect
        diameter_x = min(2.0 * radius_x, width)
        diameter_y = min(2.0 * radius_y, height)
        far_x = x + width - diameter_x
        far_y = y + height - diameter_y
        corners = (
            (x, y, 180.0),
            (far_x, y, 270.0),
            (far_x, far_y, 0.0),
            (x, far_y, 90.0),
        )
        for corner_x, corner_y, start in corners:
            self._gdiplus.GdipAddPathArc(
                path,
                c_float(corner_x),
                c_float(corner_y),
                c_float(diameter_x),
                c_float(diameter_y),
                c_float(start),
                c_float(90.0),
            )
        self._gdiplus.GdipClosePathFigure(path)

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
        """
        Draw one line of text with GenericTypographic layout at (x, y).

        Returns False when the font family cannot be resolved.
        """
        family = self._family(font_family)
        if family is None:
            return False
        font = c_void_p()
        if self._gdiplus.GdipCreateFont(
            family, c_float(em_size), c_int(style), c_int(_UNIT_PIXEL), byref(font)
        ):
            return False
        try:
            with self._brush(argb) as brush:
                layout = RectF(x, y, 0.0, 0.0)
                self._gdiplus.GdipDrawString(
                    self._graphics,
                    c_wchar_p(text),
                    c_int(_utf16_code_units(text)),
                    font,
                    byref(layout),
                    self._string_format,
                    brush,
                )
        finally:
            self._gdiplus.GdipDeleteFont(font)
        return True

    def draw_image_rgba(
        self,
        rgba: bytes,
        width_px: int,
        height_px: int,
        source_px: tuple[float, float, float, float],
        destination: tuple[float, float, float, float],
        opacity: float,
    ) -> None:
        """
        Draw an RGBA8 pixel buffer; source is (x, y, w, h) in source pixels
        and destination is (x, y, w, h) in the current world frame.
        """
        image, _pixels = self._rgba_bitmap(rgba, width_px, height_px)
        try:
            attributes = self._opacity_attributes(opacity)
            try:
                self._gdiplus.GdipDrawImageRectRect(
                    self._graphics,
                    image,
                    *(c_float(value) for value in destination),
                    *(c_float(value) for value in source_px),
                    c_int(_UNIT_PIXEL),
                    attributes,
                    None,
                    None,
                )
            finally:
                if attributes is not None:
                    self._gdiplus.GdipDisposeImageAttributes(attributes)
        finally:
            self._gdiplus.GdipDisposeImage(image)

    def _rgba_bitmap(
        self, rgba: bytes, width_px: int, height_px: int
    ) -> tuple[c_void_p, bytearray]:
        pixels = bytearray(rgba)
        pixels[0::4], pixels[2::4] = pixels[2::4], pixels[0::4]
        buffer = (c_ubyte * len(pixels)).from_buffer(pixels)
        image = c_void_p()
        if self._gdiplus.GdipCreateBitmapFromScan0(
            c_int(width_px),
            c_int(height_px),
            c_int(width_px * 4),
            c_int(_PIXEL_FORMAT_32BPP_ARGB),
            buffer,
            byref(image),
        ):
            raise RuntimeError("GdipCreateBitmapFromScan0 failed for image")
        # The GDI+ bitmap borrows Scan0; keep pixels alive until it is disposed.
        return image, pixels

    def _opacity_attributes(self, opacity: float) -> c_void_p | None:
        """
        Build image attributes applying a uniform alpha scale, or None.
        """
        if opacity >= 1.0:
            return None
        attributes = c_void_p()
        if self._gdiplus.GdipCreateImageAttributes(byref(attributes)):
            raise RuntimeError("GdipCreateImageAttributes failed")
        matrix = (c_float * 25)()
        for diagonal in (0, 6, 12, 24):
            matrix[diagonal] = 1.0
        matrix[18] = opacity
        if self._gdiplus.GdipSetImageAttributesColorMatrix(
            attributes, c_int(0), c_int(1), matrix, None, c_int(0)
        ):
            self._gdiplus.GdipDisposeImageAttributes(attributes)
            raise RuntimeError("GdipSetImageAttributesColorMatrix failed")
        return attributes

    def to_png_bytes(self, *, dpi: tuple[float, float] | None = None) -> bytes:
        """
        Encode the surface as PNG via a locked-bits BGRA readback.
        """
        import io

        from PIL import Image

        rect = GpRect(0, 0, self.width_px, self.height_px)
        data = BitmapData()
        if self._gdiplus.GdipBitmapLockBits(
            self._bitmap,
            byref(rect),
            c_uint(1),
            c_int(_PIXEL_FORMAT_32BPP_ARGB),
            byref(data),
        ):
            raise RuntimeError("GdipBitmapLockBits failed")
        try:
            stride = data.Stride
            raw = ctypes.string_at(data.Scan0, stride * self.height_px)
            rows = (
                raw
                if stride == self.width_px * 4
                else b"".join(
                    raw[row * stride : row * stride + self.width_px * 4]
                    for row in range(self.height_px)
                )
            )
        finally:
            self._gdiplus.GdipBitmapUnlockBits(self._bitmap, byref(data))
        image = Image.frombytes(
            "RGBA", (self.width_px, self.height_px), rows, "raw", "BGRA"
        )
        output = io.BytesIO()
        image.save(output, format="PNG", **({"dpi": dpi} if dpi is not None else {}))
        return output.getvalue()

    def _create_path(self, evenodd: bool) -> c_void_p:
        """
        Create a GDI+ path with the requested fill mode.
        """
        path = c_void_p()
        if self._gdiplus.GdipCreatePath(c_int(0 if evenodd else 1), byref(path)):
            raise RuntimeError("GdipCreatePath failed")
        return path

    def _paint_path(
        self,
        path: c_void_p,
        pen: RasterPen | None,
        brush: RasterBrush | None,
        bounds: tuple[float, float, float, float],
    ) -> None:
        """
        Fill then stroke one prepared path.
        """
        if brush is not None:
            with self._brush(brush, bounds) as handle:
                self._gdiplus.GdipFillPath(self._graphics, handle, path)
        if pen is not None:
            with self._pen(pen) as handle:
                if self._gdiplus.GdipDrawPath(self._graphics, handle, path):
                    raise RuntimeError("GdipDrawPath failed")

    def _pen(self, pen: RasterPen) -> "_GdiplusHandle":
        """
        Create a configured GDI+ pen handle context.
        """
        if pen.dash_values and pen.dash_cap == "square":
            raise ValueError("GDI+ does not support square dash caps")
        handle = c_void_p()
        if self._gdiplus.GdipCreatePen1(
            c_uint(pen.argb), c_float(pen.width), c_int(_UNIT_WORLD), byref(handle)
        ):
            raise RuntimeError("GdipCreatePen1 failed")
        self._gdiplus.GdipSetPenLineCap197819(
            handle,
            c_int(_LINE_CAPS[pen.start_cap]),
            c_int(_LINE_CAPS[pen.end_cap]),
            c_int(_DASH_CAPS[pen.dash_cap if pen.dash_values else "flat"]),
        )
        self._gdiplus.GdipSetPenLineJoin(handle, c_int(_LINE_JOINS[pen.line_join]))
        self._gdiplus.GdipSetPenMiterLimit(handle, c_float(pen.miter_limit))
        named_dash_style = _NAMED_DASH_STYLES.get(pen.dash_style)
        if named_dash_style is not None:
            if self._gdiplus.GdipSetPenDashStyle(handle, c_int(named_dash_style)):
                raise RuntimeError("GdipSetPenDashStyle failed")
            if self._gdiplus.GdipSetPenDashOffset(handle, c_float(pen.dash_offset)):
                raise RuntimeError("GdipSetPenDashOffset failed")
        elif pen.dash_values:
            values = (c_float * len(pen.dash_values))(*pen.dash_values)
            if self._gdiplus.GdipSetPenDashArray(
                handle, values, c_int(len(pen.dash_values))
            ):
                raise RuntimeError("GdipSetPenDashArray failed")
            if self._gdiplus.GdipSetPenDashOffset(handle, c_float(pen.dash_offset)):
                raise RuntimeError("GdipSetPenDashOffset failed")
        return _GdiplusHandle(self._gdiplus, handle, "GdipDeletePen")

    def _brush(
        self,
        brush: RasterBrush,
        bounds: tuple[float, float, float, float] | None = None,
    ) -> AbstractContextManager[c_void_p]:
        """
        Create a solid or linear-gradient GDI+ brush handle context.
        """
        handle = c_void_p()
        if isinstance(brush, int):
            if self._gdiplus.GdipCreateSolidFill(c_uint(brush), byref(handle)):
                raise RuntimeError("GdipCreateSolidFill failed")
            return _GdiplusHandle(self._gdiplus, handle, "GdipDeleteBrush")
        if isinstance(brush, RasterPattern):
            return self._texture_brush(brush)
        if bounds is None:
            raise RuntimeError("GDI+ gradient fill requires shape bounds")
        return self._gradient_brush(brush, bounds)

    def _gradient_brush(
        self,
        brush: RasterLinearGradient,
        bounds: tuple[float, float, float, float],
    ) -> "_GdiplusHandle":
        lower, upper = _gradient_span(brush, bounds)
        dx = brush.end[0] - brush.start[0]
        dy = brush.end[1] - brush.start[1]
        start = PointF(brush.start[0] + lower * dx, brush.start[1] + lower * dy)
        end = PointF(brush.start[0] + upper * dx, brush.start[1] + upper * dy)
        handle = c_void_p()
        # GDI+ rejects WrapModeClamp (4) for line brushes; TileFlipXY (3)
        # is confined to one span covering this shape by duplicated edge stops.
        status = self._gdiplus.GdipCreateLineBrush(
            byref(start),
            byref(end),
            c_uint(brush.start_argb),
            c_uint(brush.end_argb),
            c_int(3),
            byref(handle),
        )
        if status:
            raise RuntimeError(f"GdipCreateLineBrush failed with status {status}")
        try:
            if lower < 0.0 or upper > 1.0:
                self._set_gradient_clamp_stops(handle, brush, lower, upper)
        except Exception:
            self._gdiplus.GdipDeleteBrush(handle)
            raise
        return _GdiplusHandle(self._gdiplus, handle, "GdipDeleteBrush")

    def _set_gradient_clamp_stops(
        self,
        handle: c_void_p,
        brush: RasterLinearGradient,
        lower: float,
        upper: float,
    ) -> None:
        colors = [brush.start_argb]
        positions = [0.0]
        if lower < 0.0:
            colors.append(brush.start_argb)
            positions.append(-lower / (upper - lower))
        if upper > 1.0:
            colors.append(brush.end_argb)
            positions.append((1.0 - lower) / (upper - lower))
        colors.append(brush.end_argb)
        positions.append(1.0)
        status = self._gdiplus.GdipSetLinePresetBlend(
            handle,
            (c_uint * len(colors))(*colors),
            (c_float * len(positions))(*positions),
            c_int(len(colors)),
        )
        if status:
            raise RuntimeError(f"GDI+ gradient clamp stops failed: {status}")

    @contextmanager
    def _texture_brush(self, pattern: RasterPattern) -> Iterator[c_void_p]:
        image, _pixels = self._rgba_bitmap(
            pattern.rgba, pattern.width_px, pattern.height_px
        )
        attributes: c_void_p | None = None
        texture = c_void_p()
        try:
            attributes = self._opacity_attributes(pattern.opacity)
            if attributes is None:
                status = self._gdiplus.GdipCreateTexture(
                    image, c_int(0), byref(texture)
                )
            else:
                status = self._gdiplus.GdipCreateTextureIA(
                    image,
                    attributes,
                    c_float(0.0),
                    c_float(0.0),
                    c_float(pattern.width_px),
                    c_float(pattern.height_px),
                    byref(texture),
                )
            if status:
                raise RuntimeError(f"GDI+ texture brush creation failed: {status}")
            status = self._gdiplus.GdipSetTextureWrapMode(texture, c_int(0))
            if status:
                raise RuntimeError(f"GDI+ texture wrap mode failed: {status}")
            self._set_texture_transform(texture, pattern)
            yield texture
        finally:
            if texture.value:
                self._gdiplus.GdipDeleteBrush(texture)
            if attributes is not None:
                self._gdiplus.GdipDisposeImageAttributes(attributes)
            self._gdiplus.GdipDisposeImage(image)

    def _set_texture_transform(self, texture: c_void_p, pattern: RasterPattern) -> None:
        angle = math.radians(pattern.slope_degree)
        cosine, sine = math.cos(angle), math.sin(angle)
        scale_x = pattern.size[0] / pattern.width_px
        scale_y = pattern.size[1] / pattern.height_px
        transform = c_void_p()
        status = self._gdiplus.GdipCreateMatrix2(
            c_float(cosine * scale_x),
            c_float(sine * scale_x),
            c_float(-sine * scale_y),
            c_float(cosine * scale_y),
            c_float(pattern.origin[0]),
            c_float(pattern.origin[1]),
            byref(transform),
        )
        if status:
            raise RuntimeError(f"GDI+ texture matrix creation failed: {status}")
        try:
            status = self._gdiplus.GdipSetTextureTransform(texture, transform)
            if status:
                raise RuntimeError(f"GDI+ texture transform failed: {status}")
        finally:
            self._gdiplus.GdipDeleteMatrix(transform)

    def _family(self, name: str) -> c_void_p | None:
        """
        Return a cached GDI+ font family handle, or None if unresolvable.
        """
        return _resolve_gdiplus_font_family(self._gdiplus, self._families, name)

    def __del__(self) -> None:
        """
        Cleanup GDI+ resources.
        """
        if self._gdiplus is None:
            return
        try:
            for region in self._clip_stack:
                self._gdiplus.GdipDeleteRegion(region)
            for family in self._families.values():
                if family:
                    self._gdiplus.GdipDeleteFontFamily(family)
            if self._graphics:
                self._gdiplus.GdipDeleteGraphics(self._graphics)
            if self._bitmap:
                self._gdiplus.GdipDisposeImage(self._bitmap)
            if self._token:
                self._gdiplus.GdiplusShutdown(self._token)
        except Exception:
            pass  # Ignore cleanup errors


class _GdiplusHandle:
    """
    Context manager owning one GDI+ object handle.
    """

    def __init__(self, gdiplus: object, handle: c_void_p, deleter: str) -> None:
        self._gdiplus = gdiplus
        self._handle = handle
        self._deleter = deleter

    def __enter__(self) -> c_void_p:
        return self._handle

    def __exit__(self, *exc_info: object) -> None:
        getattr(self._gdiplus, self._deleter)(self._handle)


def create_raster_surface(width_px: int, height_px: int) -> GdiplusRasterSurface | None:
    """
    Create a GDI+ raster surface, or None when GDI+ is unavailable.
    """
    surface = GdiplusRasterSurface(width_px, height_px)
    return surface if surface.available else None
