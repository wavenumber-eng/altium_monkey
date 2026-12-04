"""
Text-to-Polygon Conversion for Altium PCB Text Primitives.

Converts Altium PCB text records into polygon contours (TrueType) or
line segments (stroke font) for IPC-2581 output and SVG rendering.

Two Text Types:
    TrueType: Glyph outlines via FreeType + HarfBuzz -> filled contours
    Stroke:   Altium built-in vector font -> line segments with width

Altium Text Height Calibration:
    PCB text Height field = cell height (ascent + descent), NOT em size.
    em_size = Height * factor, where factor = UPM / (usWinAscent + usWinDescent)

    For Arial:  factor = 2048 / 2288 = 0.8951
    Height 60mil -> em_size = 53.71mil -> cap height 38.4mil (matches reference)

Coordinate System:
    Altium PCB: Y-up, internal units = 10000/mil
    IPC-2581: Y-up, millimeters
    Conversion: mm = internal_units / 10000 * 0.0254

"""

from __future__ import annotations

import logging
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import lru_cache
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

from ._altium_bold_glyph_contours import clean_bold_glyph_contour
from .altium_arithmetic import trunc_div
from ._altium_glyph_even_odd import contours_cross, even_odd_polygons
from .altium_stroke_font_data import (
    NATIVE_STROKE_ADVANCES,
    STROKE_ADVANCES_DEFAULT,
    STROKE_ADVANCES_SANS_SERIF,
    STROKE_ADVANCES_SERIF,
    STROKE_FONT_DEFAULT,
    STROKE_FONT_SANS_SERIF,
    STROKE_FONT_SERIF,
    STROKE_QUESTION_MARK_BYTES,
    STROKE_WIDTHS_DEFAULT,
    STROKE_WIDTHS_SANS_SERIF,
    STROKE_WIDTHS_SERIF,
)
from .altium_text_codec import encode_altium_ansi_best_fit

from ._face_files import FaceFile, FaceFileSource
from ._face_files import WindowsCell as WindowsCell
from ._face_files import face_advances_differ as face_advances_differ
from ._face_files import pcb_stand_in_class as pcb_stand_in_class
from ._gdi_fonts import GdiGlyphWidth, gdi_glyph_widths
from .altium_installed_fonts import silence_fonttools_head_warnings

silence_fonttools_head_warnings()

if TYPE_CHECKING:
    from fontTools.ttLib import TTFont

    from ._altium_font_mapping import (
        EmbeddedFontChoice,
        EmbeddedFontResolver,
    )
    from .altium_installed_fonts import InstalledFonts

log = logging.getLogger(__name__)

# Altium internal unit conversion
_UNITS_PER_MIL = 10000.0
_MIL_TO_MM = 0.0254

# Mutable alias map so older tests and helper code can register custom font
# family names directly against on-disk font files.
_FONT_MAP: dict[str, str] = {}


# ================================================================== #
# Data Structures
# ================================================================== #


@dataclass
class GlyphPolygon:
    """
    A single glyph region: outer boundary + optional holes.

        In IPC-2581, this maps to one <Contour> element with a <Polygon>
        for the outline and <Cutout> elements for holes.
    """

    outline: list[tuple[float, float]]  # (x_mm, y_mm) closed polygon
    holes: list[list[tuple[float, float]]] = field(default_factory=list)


@dataclass(frozen=True)
class TextFontSources:
    """Actual loaded snapshots; unknown or mixed metrics leave its hash absent."""

    outline_sha256: str
    shaping_sha256: str
    metrics_sha256: str | None = None


@dataclass(frozen=True)
class NominalGlyphObservation:
    """Consumed Source facts; not a cmap/geometry compatibility certificate."""

    glyph_id: int
    utf8_cluster: int
    applied_origin_reference_px: tuple[float, float]
    applied_advance_reference_px: float
    control_left_reference_px: float
    has_outline: bool


@dataclass(frozen=True)
class NominalRunObservation:
    text: str
    face_index: int
    units_per_em: int
    reference_size: int
    reference_scale_mm: tuple[float, float]
    flatten_tolerance_reference_px: float
    redundant_vertex_threshold_mm: float
    first_control_anchor_reference_px: float
    glyphs: tuple[NominalGlyphObservation, ...]


@dataclass
class TextPolygonResult:
    """
    Result of TrueType text-to-polygon conversion.

        characters: One entry per visible character. Each character may have
        multiple polygons (e.g., 'i' has dot + body as separate regions).
    """

    characters: list[list[GlyphPolygon]] = field(default_factory=list)
    font_sources: TextFontSources | None = None
    # A TrueType text's font, as chosen and drawn (TrueTypeFontChoice): the
    # entry of its one font; None for a barcode and an undrawn text.
    font: "TrueTypeFontChoice | None" = None

    @property
    def total_contours(self) -> int:
        return sum(len(polys) for polys in self.characters)


@dataclass(frozen=True)
class GdiFontPlacement:
    """Windows font metrics and integer pixel advance placement, and the bold
    and italic GDI simulates for the request (Rust ``GdiFontPlacement``).

    ``simulated_bold`` (GDI emboldens a bold text whose face is lighter than
    bold, _gdi_embolden_points) and ``simulated_italic`` (GDI slants an
    italic text whose face it does not take as italic, _gdi_italic_shear)
    follow from the text's ``bold`` and ``italic`` and the drawn face's
    ``face_weight`` and ``face_italic``, which
    ``TrueTypeTextRenderer.gdi_font_placement`` records: they are derived on
    construction (``dataclasses.replace`` included), not constructor
    arguments, and a layout without the face's facts simulates neither."""

    cell_units: int
    origin_x_units: float
    pixel_height: int | None = None
    pcb_units_per_pixel: int | None = None
    # The face has a VDMX table, so GDI fits its em to the cell (_gdi_em).
    has_vdmx: bool = False
    # The text asks for bold (lfWeight 700), so Altium cleans each glyph
    # contour (clean_bold_glyph_contour), whatever the face's own weight.
    bold: bool = False
    # The font file this is the GDI layout of, when gdi_font_placement made
    # it; a layout made elsewhere names none, and the font drawn with it is
    # then not its metrics' source (TextFontSources).
    font_path: str | None = None
    # The text asks for italic (lfItalic).
    italic: bool = False
    # The drawn face's OS/2 weight, and whether GDI takes it as italic
    # (_font_is_italic), when gdi_font_placement made the layout.
    face_weight: int | None = None
    face_italic: bool | None = None
    # The face's index in its font file, a collection's (with font_path).
    face_index: int = 0
    simulated_bold: bool = field(default=False, init=False)
    simulated_italic: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "simulated_bold", self._simulates_bold())
        object.__setattr__(self, "simulated_italic", self._simulates_italic())
        if (self.pixel_height is None) != (self.pcb_units_per_pixel is None):
            raise ValueError("GDI pixel height and source scale must be paired.")
        if self.pixel_height is not None and self.pixel_height <= 0:
            raise ValueError("GDI pixel height must be positive.")
        if self.pcb_units_per_pixel is not None and self.pcb_units_per_pixel <= 0:
            raise ValueError("GDI source scale must be positive.")

    def _simulates_bold(self) -> bool:
        """GDI emboldens a bold request whose face is lighter than bold."""
        weight = self.face_weight
        return self.bold and weight is not None and weight < _GDI_BOLD_FACE_WEIGHT

    def _simulates_italic(self) -> bool:
        """GDI slants an italic request whose face it does not take as
        italic."""
        return self.italic and self.face_italic is False


@dataclass(frozen=True)
class _LineFont:
    """The resolved font and drawing settings a text's lines share."""

    path: str
    face: object
    upem: int
    scale: float
    x_scale: float
    flatten_tolerance: float
    use_hb_positioning: bool
    gdi_placement: GdiFontPlacement | None
    gdi_wrap_family: str | None = None
    is_bold: bool = False
    is_italic: bool = False
    height_mm: float = 0.0


@dataclass
class _FramedLine:
    """A framed line's glyphs from its anchor and its box (mm)."""

    characters: list[list[GlyphPolygon]]
    left: float
    bottom: float
    right: float
    top: float
    # How far the ink's bottom lies above the baseline, 0 when it reaches it.
    clearance: float = 0.0


@dataclass
class StrokeTextResult:
    """
    Result of stroke text conversion.

        lines: List of (x1, y1, x2, y2) in mm, representing stroke centerlines.
        stroke_width_mm: Line width for rendering.
    """

    lines: list[tuple[float, float, float, float]] = field(default_factory=list)
    stroke_width_mm: float = 0.254


class PcbTextRenderRecord(Protocol):
    """
    Structural record surface consumed by ``render_pcb_text``.
    """

    text_content: str
    x: int
    y: int
    height: int
    stroke_width: int
    rotation: float
    is_mirrored: bool
    is_frame: bool
    textbox_rect_width: int
    textbox_rect_height: int
    is_inverted: bool
    margin_border_width: int
    font_type: int
    use_inverted_rectangle: bool
    barcode_kind: int
    barcode_render_mode: int
    barcode_full_width: int
    barcode_full_height: int
    barcode_x_margin: int
    barcode_y_margin: int
    barcode_min_width: int
    barcode_inverted: bool
    barcode_show_text: bool
    barcode_font_name: str
    stroke_font_type: int
    font_name: str
    is_bold: bool
    is_italic: bool

    @property
    def effective_justification(self) -> int:
        raise NotImplementedError("pcb text effective justification")


# ================================================================== #
# Bezier Curve Flattening
# ================================================================== #


def _altium_conic_points(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    tolerance: float,
) -> list[tuple[float, float]]:
    """
    Flatten one quadratic outline segment as Altium draws it.

        Altium reads each glyph with GetGlyphOutlineW (GGO_NATIVE) and passes
        each quadratic segment of a spline record to PolyBezierTo as the cubic
        (start, start, control, end), then FlattenPath. That
        cubic bulges less than the quadratic: its peak is 4/9 of the control
        point's height above the chord, the quadratic's 1/2. Altium's Gerber
        of a 650 mil logo glyph lies within GDI's pixel rounding of it (10 um
        at most) and up to 122 um from the quadratic; a 400 mil Arial text
        lies a median 2.9 um from it.
    """
    return _bezier_subdivide_cubic(p0, p0, p1, p2, tolerance)


def _bezier_subdivide_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    tolerance: float,
    depth: int = 0,
) -> list[tuple[float, float]]:
    """
    Flatten cubic Bezier curve by recursive subdivision.
    """
    max_depth = 8

    dx = p3[0] - p0[0]
    dy = p3[1] - p0[1]
    len_sq = dx * dx + dy * dy

    def point_line_dist(px: float, py: float) -> float:
        if len_sq < 1e-10:
            return math.sqrt((px - p0[0]) ** 2 + (py - p0[1]) ** 2)
        t = max(0.0, min(1.0, ((px - p0[0]) * dx + (py - p0[1]) * dy) / len_sq))
        return math.sqrt((px - p0[0] - t * dx) ** 2 + (py - p0[1] - t * dy) ** 2)

    d1 = point_line_dist(p1[0], p1[1])
    d2 = point_line_dist(p2[0], p2[1])

    if max(d1, d2) <= tolerance or depth >= max_depth:
        return [p3]

    q0 = ((p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0)
    q1 = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
    q2 = ((p2[0] + p3[0]) / 2.0, (p2[1] + p3[1]) / 2.0)
    r0 = ((q0[0] + q1[0]) / 2.0, (q0[1] + q1[1]) / 2.0)
    r1 = ((q1[0] + q2[0]) / 2.0, (q1[1] + q2[1]) / 2.0)
    s = ((r0[0] + r1[0]) / 2.0, (r0[1] + r1[1]) / 2.0)

    left = _bezier_subdivide_cubic(p0, q0, r0, s, tolerance, depth + 1)
    right = _bezier_subdivide_cubic(s, r1, q2, p3, tolerance, depth + 1)
    return left + right


# ================================================================== #
# Contour Geometry Utilities
# ================================================================== #


def _signed_area(points: list[tuple[float, float]]) -> float:
    """
    Compute signed area of a polygon using the shoelace formula.

        Positive = counter-clockwise (outer contour in Y-up coords)
        Negative = clockwise (hole in Y-up coords)
    """
    area = 0.0
    n = len(points)
    for i in range(n):
        j = (i + 1) % n
        area += points[i][0] * points[j][1]
        area -= points[j][0] * points[i][1]
    return area / 2.0


def _is_outer_contour(points: list[tuple[float, float]]) -> bool:
    """
    Determine if a contour is an outer boundary (vs a hole).

        In TrueType fonts with FreeType:
        - Outer contours are clockwise (negative signed area in Y-up)
        - Holes are counter-clockwise (positive signed area in Y-up)

        Note: This follows TrueType convention. OpenType/CFF may differ.
    """
    return _signed_area(points) < 0


def _contour_bbox(
    points: list[tuple[float, float]],
) -> tuple[float, float, float, float]:
    """
    Get bounding box of a contour: (min_x, min_y, max_x, max_y).
    """
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _contour_centroid(points: list[tuple[float, float]]) -> tuple[float, float]:
    """
    Compute arithmetic centroid of a contour.

        More robust than using the first vertex as a containment probe point,
        since vertex 0 may lie on a shared boundary between contours. The
        centroid is far more likely to be a true interior point.
    """
    n = len(points)
    if n == 0:
        return (0.0, 0.0)
    cx = sum(p[0] for p in points) / n
    cy = sum(p[1] for p in points) / n
    return (cx, cy)


def _contour_probe_point(points: list[tuple[float, float]]) -> tuple[float, float]:
    """
    Pick a robust interior probe point for containment tests.

        Centroid is preferred (fixes shared-boundary issues from vertex-0 probes).
        For concave/self-intersecting contours where centroid may land outside,
        fall back to additional candidates and finally vertex 0.
    """
    if not points:
        return (0.0, 0.0)

    centroid = _contour_centroid(points)
    if _point_in_polygon(centroid, points):
        return centroid

    min_x, min_y, max_x, max_y = _contour_bbox(points)
    bbox_center = ((min_x + max_x) / 2.0, (min_y + max_y) / 2.0)
    if _point_in_polygon(bbox_center, points):
        return bbox_center

    # For concave contours, a midpoint from centroid toward a vertex
    # often lands inside even when the raw centroid does not.
    for vx, vy in points:
        mid = ((centroid[0] + vx) / 2.0, (centroid[1] + vy) / 2.0)
        if _point_in_polygon(mid, points):
            return mid

    # Last interior-candidate sweep: edge midpoints.
    n = len(points)
    for idx in range(n):
        x1, y1 = points[idx]
        x2, y2 = points[(idx + 1) % n]
        mid = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
        if _point_in_polygon(mid, points):
            return mid

    return points[0]


def _bbox_contains(
    outer: tuple[float, float, float, float], inner: tuple[float, float, float, float]
) -> bool:
    """
    Check if outer bbox fully contains inner bbox.
    """
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and outer[2] >= inner[2]
        and outer[3] >= inner[3]
    )


def _point_on_segment(
    point: tuple[float, float],
    seg_a: tuple[float, float],
    seg_b: tuple[float, float],
    *,
    eps: float = 1e-9,
) -> bool:
    """
    Return True when point lies on line segment seg_a->seg_b.
    """
    px, py = point
    x1, y1 = seg_a
    x2, y2 = seg_b

    cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
    if abs(cross) > eps:
        return False

    dot = (px - x1) * (px - x2) + (py - y1) * (py - y2)
    return dot <= eps


def _point_in_polygon(
    point: tuple[float, float], polygon: list[tuple[float, float]]
) -> bool:
    """
    Ray-casting point-in-polygon with boundary treated as inside.
    """
    x, y = point
    inside = False
    n = len(polygon)
    if n < 3:
        return False

    for i in range(n):
        p1 = polygon[i]
        p2 = polygon[(i + 1) % n]

        if _point_on_segment(point, p1, p2):
            return True

        x1, y1 = p1
        x2, y2 = p2
        crosses = (y1 > y) != (y2 > y)
        if crosses:
            x_intersect = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < x_intersect:
                inside = not inside

    return inside


def _append_distinct_point(
    points: list[tuple[float, float]],
    point: tuple[float, float],
    *,
    eps: float = 1e-9,
) -> None:
    """
    Append a point unless it duplicates the previous point.
    """
    if not points:
        points.append(point)
        return

    px, py = points[-1]
    if abs(px - point[0]) <= eps and abs(py - point[1]) <= eps:
        return
    points.append(point)


# Redundant-vertex removal on raw FreeType outlines needs a tight threshold:
# small enough to catch floating-point duplicates without shifting glyph ink
# edges.
_VERTEX_DEDUP_THRESHOLD_MM = 0.001


def _remove_redundant_vertices(
    contour: list[tuple[float, float]],
    *,
    eps: float = _VERTEX_DEDUP_THRESHOLD_MM,
) -> list[tuple[float, float]]:
    """
    Remove near-coincident consecutive vertices from a contour.

        Inspired by the native ``gpc_ContourRemoveRedundantVertices`` cleanup.
        Applied as a post-classification cleanup to reduce vertex count without
        affecting contour topology.  Preserves closure: if the input contour is
        closed (first ~= last), the output will also be closed.
    """
    if len(contour) < 3:
        return contour

    # Detect whether input is closed (first ~= last vertex)
    was_closed = (
        len(contour) >= 2
        and abs(contour[0][0] - contour[-1][0]) <= eps
        and abs(contour[0][1] - contour[-1][1]) <= eps
    )

    # Work on an open polygon for both passes
    working = list(contour)
    if was_closed and len(working) >= 2:
        working = working[:-1]

    # Pass 1: remove near-duplicate consecutive vertices
    deduped: list[tuple[float, float]] = [working[0]]
    for pt in working[1:]:
        px, py = deduped[-1]
        if abs(px - pt[0]) > eps or abs(py - pt[1]) > eps:
            deduped.append(pt)

    # Re-close if input was closed
    if was_closed and deduped:
        deduped.append(deduped[0])

    return deduped


def _normalize_contour_points(
    contour: list[tuple[float, float]],
    *,
    eps: float = 1e-9,
) -> list[tuple[float, float]]:
    """
    Normalize contour to an open polygon with duplicate vertices removed.
    """
    if not contour:
        return []

    points = list(contour)
    if len(points) >= 2:
        x0, y0 = points[0]
        x1, y1 = points[-1]
        if abs(x0 - x1) <= eps and abs(y0 - y1) <= eps:
            points = points[:-1]

    normalized: list[tuple[float, float]] = []
    for point in points:
        _append_distinct_point(normalized, point, eps=eps)

    if len(normalized) >= 2:
        x0, y0 = normalized[0]
        x1, y1 = normalized[-1]
        if abs(x0 - x1) <= eps and abs(y0 - y1) <= eps:
            normalized = normalized[:-1]

    return normalized


def _intersect_with_vertical(
    p1: tuple[float, float],
    p2: tuple[float, float],
    x_edge: float,
    *,
    eps: float = 1e-12,
) -> tuple[float, float]:
    """
    Intersect segment p1->p2 with a vertical line x=x_edge.
    """
    x1, y1 = p1
    x2, y2 = p2
    dx = x2 - x1
    if abs(dx) <= eps:
        return (x_edge, y1)
    t = (x_edge - x1) / dx
    return (x_edge, y1 + (y2 - y1) * t)


def _intersect_with_horizontal(
    p1: tuple[float, float],
    p2: tuple[float, float],
    y_edge: float,
    *,
    eps: float = 1e-12,
) -> tuple[float, float]:
    """
    Intersect segment p1->p2 with a horizontal line y=y_edge.
    """
    x1, y1 = p1
    x2, y2 = p2
    dy = y2 - y1
    if abs(dy) <= eps:
        return (x1, y_edge)
    t = (y_edge - y1) / dy
    return (x1 + (x2 - x1) * t, y_edge)


def _clip_polygon_against_edge(
    points: list[tuple[float, float]],
    *,
    inside_fn: Callable[[tuple[float, float]], bool],
    intersect_fn: Callable[
        [tuple[float, float], tuple[float, float]], tuple[float, float]
    ],
) -> list[tuple[float, float]]:
    """
    Clip a polygon against a single half-plane edge.
    """
    if len(points) < 3:
        return []

    clipped: list[tuple[float, float]] = []
    prev = points[-1]
    prev_inside = inside_fn(prev)

    for curr in points:
        curr_inside = inside_fn(curr)
        if curr_inside:
            if not prev_inside:
                _append_distinct_point(clipped, intersect_fn(prev, curr))
            _append_distinct_point(clipped, curr)
        elif prev_inside:
            _append_distinct_point(clipped, intersect_fn(prev, curr))
        prev = curr
        prev_inside = curr_inside

    return clipped


def _clip_contour_to_rect(
    contour: list[tuple[float, float]],
    *,
    x_min: float,
    y_min: float,
    x_max: float,
    y_max: float,
    eps: float = 1e-9,
) -> list[list[tuple[float, float]]]:
    """
    Clip one contour to an axis-aligned rectangle.

        Returns a list for API compatibility with future multi-part clipping.
        Current Sutherland-Hodgman path emits at most one clipped contour.
    """
    points = _normalize_contour_points(contour, eps=eps)
    if len(points) < 3:
        return []

    clipped = points
    clipped = _clip_polygon_against_edge(
        clipped,
        inside_fn=lambda p: p[0] >= x_min - eps,
        intersect_fn=lambda a, b: _intersect_with_vertical(a, b, x_min),
    )
    clipped = _clip_polygon_against_edge(
        clipped,
        inside_fn=lambda p: p[0] <= x_max + eps,
        intersect_fn=lambda a, b: _intersect_with_vertical(a, b, x_max),
    )
    clipped = _clip_polygon_against_edge(
        clipped,
        inside_fn=lambda p: p[1] >= y_min - eps,
        intersect_fn=lambda a, b: _intersect_with_horizontal(a, b, y_min),
    )
    clipped = _clip_polygon_against_edge(
        clipped,
        inside_fn=lambda p: p[1] <= y_max + eps,
        intersect_fn=lambda a, b: _intersect_with_horizontal(a, b, y_max),
    )

    clipped = _normalize_contour_points(clipped, eps=eps)
    if len(clipped) < 3:
        return []

    area = abs(_signed_area(clipped))
    if area <= 1e-12:
        return []

    if clipped[0] != clipped[-1]:
        clipped = [*clipped, clipped[0]]
    return [clipped]


# ================================================================== #
# FreeType Outline Extraction
# ================================================================== #


def _outline_to_contours(
    outline: Any, tolerance: float = 0.5
) -> list[list[tuple[float, float]]]:
    """
    Convert a FreeType outline to polygon contours.

        Handles on-curve points, quadratic (conic) control points, and
        cubic control points. Bezier curves are flattened via recursive
        subdivision.

        Args:
            outline: FreeType glyph outline object
            tolerance: Bezier flattening tolerance (in FreeType coordinate units)

        Returns:
            List of closed contours, each a list of (x, y) float tuples.
    """
    contours = []
    start = 0
    outline_points: Sequence[tuple[int | float, int | float]] | None = None
    outline_tags: Sequence[int] | None = None

    def _outline_point(index: int) -> tuple[int | float, int | float]:
        nonlocal outline_points
        if outline_points is None:
            outline_points = cast(
                Sequence[tuple[int | float, int | float]], outline.points
            )
        return outline_points[index]

    def _outline_tag(index: int) -> int:
        nonlocal outline_tags
        if outline_tags is None:
            outline_tags = cast(Sequence[int], outline.tags)
        return outline_tags[index]

    for contour_end in outline.contours:
        points = []
        i = start
        last_point = None

        while i <= contour_end:
            tag = _outline_tag(i)

            if tag & 1:  # On curve
                pt = (
                    float(_outline_point(i)[0]) / 64.0,
                    float(_outline_point(i)[1]) / 64.0,
                )
                if not points or points[-1] != pt:
                    points.append(pt)
                last_point = pt
                i += 1

            elif tag & 2:  # Cubic bezier
                # FreeType contours may end with two cubic control points where
                # the final on-curve point wraps to contour start. Handle that
                # wrap explicitly; otherwise we drop the last curve and close
                # with a straight edge (visible angular artifacts on glyph '0').
                if i + 1 > contour_end:
                    i += 1
                    continue

                contour_len = contour_end - start + 1

                def _pt(
                    idx: int,
                    *,
                    contour_start: int = start,
                    contour_length: int = contour_len,
                ) -> tuple[float, float]:
                    wrapped_idx = contour_start + (
                        (idx - contour_start) % contour_length
                    )
                    return (
                        float(_outline_point(wrapped_idx)[0]) / 64.0,
                        float(_outline_point(wrapped_idx)[1]) / 64.0,
                    )

                p0 = last_point or _pt(contour_end)
                p1 = _pt(i)
                p2 = _pt(i + 1)
                p3 = _pt(i + 2)

                bezier_pts = _bezier_subdivide_cubic(p0, p1, p2, p3, tolerance)
                for bp in bezier_pts:
                    if not points or points[-1] != bp:
                        points.append(bp)
                last_point = p3
                i = contour_end + 1 if i + 2 > contour_end else i + 3

            else:  # Quadratic bezier (conic)
                p0 = last_point or (
                    float(_outline_point(contour_end)[0]) / 64.0,
                    float(_outline_point(contour_end)[1]) / 64.0,
                )
                p1 = (
                    float(_outline_point(i)[0]) / 64.0,
                    float(_outline_point(i)[1]) / 64.0,
                )

                next_i = i + 1 if i + 1 <= contour_end else start
                next_tag = _outline_tag(next_i)
                next_pt = (
                    float(_outline_point(next_i)[0]) / 64.0,
                    float(_outline_point(next_i)[1]) / 64.0,
                )

                if next_tag & 1:  # Next is on-curve
                    p2 = next_pt
                    bezier_pts = _altium_conic_points(p0, p1, p2, tolerance)
                    for bp in bezier_pts:
                        if not points or points[-1] != bp:
                            points.append(bp)
                    last_point = p2
                    i += 1
                else:  # Implicit on-curve between two off-curve
                    p2 = ((p1[0] + next_pt[0]) / 2.0, (p1[1] + next_pt[1]) / 2.0)
                    bezier_pts = _altium_conic_points(p0, p1, p2, tolerance)
                    for bp in bezier_pts:
                        if not points or points[-1] != bp:
                            points.append(bp)
                    last_point = p2
                    i += 1

        if points:
            # Close the contour
            if points[0] != points[-1]:
                points.append(points[0])
            contours.append(points)

        start = contour_end + 1

    return contours


# ================================================================== #
# Contour Classification (outer vs holes)
# ================================================================== #


def _check_self_intersections(
    contours: list[list[tuple[float, float]]],
    *,
    eps: float = _VERTEX_DEDUP_THRESHOLD_MM,
) -> None:
    """
    Log warnings for contours with duplicate vertices (self-intersections).

        FreeType can produce self-intersecting outlines for certain complex/logo
        glyphs. Altium Designer splits these in a post-clipping cleanup pass.
        We detect and warn only - the containment classifier
        handles most cases correctly despite self-intersections.
    """
    for ci, contour in enumerate(contours):
        if len(contour) < 4:
            continue
        seen: dict[tuple[int, int], int] = {}
        for vi, pt in enumerate(contour):
            # Quantize to dedup threshold grid
            key = (round(pt[0] / eps), round(pt[1] / eps))
            if key in seen:
                log.debug(
                    "Self-intersecting contour %d: vertex %d ~= vertex %d (%.6f, %.6f)",
                    ci,
                    vi,
                    seen[key],
                    pt[0],
                    pt[1],
                )
                break  # one warning per contour is enough
            seen[key] = vi


def _classify_contours(contours: list[list[tuple[float, float]]]) -> list[GlyphPolygon]:
    """
    Classify contours into filled polygons using containment parity.

        Some fonts (especially custom/logo fonts) do not consistently follow a
        single winding convention for outer/hole contours. To stay robust, this
        classification derives hierarchy from geometric containment and applies
        even-odd parity on contour depth:
        - even depth contours are filled polygons
        - immediate odd-depth children become holes of that polygon

        Returns:
            List of GlyphPolygon, each with outline + immediate holes.
    """
    normalized = [contour for contour in contours if len(contour) >= 3]
    if not normalized:
        return []

    _check_self_intersections(normalized)

    bboxes = [_contour_bbox(contour) for contour in normalized]
    areas = [abs(_signed_area(contour)) for contour in normalized]

    # Build nearest-parent containment tree for all contours regardless of winding.
    parents: list[int | None] = [None] * len(normalized)
    for idx, contour in enumerate(normalized):
        probe = _contour_probe_point(contour)
        candidates: list[int] = []
        for container_idx, container in enumerate(normalized):
            if container_idx == idx:
                continue
            if areas[container_idx] <= areas[idx]:
                continue
            if not _bbox_contains(bboxes[container_idx], bboxes[idx]):
                continue
            if _point_in_polygon(probe, container):
                candidates.append(container_idx)
        if candidates:
            parents[idx] = min(
                candidates, key=lambda container_idx: areas[container_idx]
            )

    children: list[list[int]] = [[] for _ in normalized]
    for idx, parent_idx in enumerate(parents):
        if parent_idx is not None:
            children[parent_idx].append(idx)

    depths: list[int] = [0] * len(normalized)
    for idx in range(len(normalized)):
        depth = 0
        parent_idx = parents[idx]
        visited: set[int] = set()
        while parent_idx is not None and parent_idx not in visited:
            visited.add(parent_idx)
            depth += 1
            parent_idx = parents[parent_idx]
        depths[idx] = depth

    # Filled regions are even-depth contours in even-odd parity.
    filled_indices = [idx for idx, depth in enumerate(depths) if depth % 2 == 0]
    filled_indices.sort(key=lambda idx: (depths[idx], -areas[idx], idx))

    result: list[GlyphPolygon] = []
    for idx in filled_indices:
        hole_indices = [
            child_idx
            for child_idx in children[idx]
            if depths[child_idx] == depths[idx] + 1
        ]
        hole_indices.sort(key=lambda hole_idx: (-areas[hole_idx], hole_idx))
        result.append(
            GlyphPolygon(
                outline=normalized[idx],
                holes=[normalized[hole_idx] for hole_idx in hole_indices],
            )
        )

    return result


# ================================================================== #
# TrueType Text Renderer
# ================================================================== #

# FreeType reference size for high-quality outline extraction.
# Larger = more detail in the outline, but the final output is scaled
# to the target size so the choice doesn't affect accuracy much.
_REFERENCE_SIZE = 256  # points

# GDI's simulated bold of a CFF face leaves its outlines as they are and
# widens each glyph's advance by this many design units, the sum taken to
# whole pixels at the em (GDI replays at cells of 100 to 2,160 pixels of
# three CFF faces of 1,000 and 2,048 units per em: gmCellIncX of every
# printable ASCII glyph, and an outline equal to the regular one).
_GDI_CFF_BOLD_ADVANCE_UNITS = 27


def _gdi_quantized_advance_ref(
    advance_ref: float,
    upem: int,
    placement: GdiFontPlacement,
    hinted_advance: bool = False,
    *,
    cff: bool = False,
) -> float:
    """A glyph's advance as GetGlyphOutlineW reports it (gmCellIncX): its
    design advance at GDI's whole-pixel em (_gdi_em), rounded to whole
    pixels. GDI replays at the 2,160-pixel cell give this for every printable
    ASCII glyph of Arial, Times New Roman, Tahoma, Courier New, Segoe UI,
    Calibri and Impact, regular and bold; a face whose hinting program moves
    an advance (Verdana's i, l and Z) can differ by a pixel. The advance at
    the fractional em, rounded down, had drifted up to 25 pixels over a
    50-character string.

    GDI's simulated bold advances one pixel more. Where the face's hinting
    sets the glyph's advance (``hinted_advance``, _gdi_advance_is_hinted),
    that advance is the one at the em GDI draws the bold glyph at, the em
    less the vertical bold width (_gdi_bold_widths); otherwise it is the
    linear advance at the em itself. A CFF face's (``cff``) simulated bold
    advance is its design advance plus _GDI_CFF_BOLD_ADVANCE_UNITS at the
    em, rounded."""
    ppem = _gdi_ppem(upem, placement)
    if ppem is None or placement.pixel_height is None:
        return advance_ref
    design_advance = round(advance_ref * upem / _REFERENCE_SIZE)
    if cff and placement.simulated_bold:
        whole = (design_advance + _GDI_CFF_BOLD_ADVANCE_UNITS) * ppem / upem
        return _gdi_pixels_ref(
            math.floor(whole + 0.5), upem, placement, placement.pixel_height
        )
    em = ppem
    if placement.simulated_bold and hinted_advance:
        em = ppem - _gdi_bold_widths(ppem)[1]
    pixels = math.floor(design_advance * em / upem + 0.5)
    if placement.simulated_bold:
        # gmCellIncX of Symbol's "2" at 1,763 ppem: 883 against 882; of the
        # SNES face's "M" at 2,068 ppem: 892, its advance at 2,027 plus one.
        pixels += 1
    return _gdi_pixels_ref(pixels, upem, placement, placement.pixel_height)


def _gdi_pixels_ref(
    pixels: int, upem: int, placement: GdiFontPlacement, pixel_height: int
) -> float:
    """Whole GDI pixels of a placement's cell, in reference pixels."""
    return pixels * placement.cell_units * _REFERENCE_SIZE / (pixel_height * upem)


class _FaceFormat(Protocol):
    """A loaded FreeType face, as far as its outline format."""

    def get_format(self) -> bytes: ...


def _gdi_glyph_advance_ref(
    advance_ref: float,
    font_path: str,
    face: _FaceFormat,
    glyph_id: int,
    upem: int,
    placement: GdiFontPlacement,
) -> float:
    """A loaded glyph's advance as GDI reports it (_gdi_quantized_advance_ref):
    with its face's advance hinting for a simulated bold, or a CFF face's
    rule."""
    if face.get_format() == b"CFF":
        return _gdi_quantized_advance_ref(advance_ref, upem, placement, cff=True)
    return _gdi_quantized_advance_ref(
        advance_ref,
        upem,
        placement,
        _gdi_glyph_advance_hinted(font_path, face, glyph_id, upem, placement),
    )


@lru_cache(maxsize=256)
def _gdi_advance_hinting(
    font_path: str, face_index: int
) -> tuple[bool, tuple[int, ...] | None]:
    """Whether a face's instructions may set its advances (head flags bit 4)
    and its LTSH linear thresholds by glyph index (None without LTSH)."""
    from fontTools.ttLib import TTFont

    try:
        font = TTFont(_font_file(font_path)[0], lazy=True, fontNumber=face_index)
        instructed = bool(int(font["head"].flags) & 0x10)
        if "LTSH" not in font:
            return instructed, None
        y_pels = font["LTSH"].yPels
        return instructed, tuple(
            int(y_pels.get(name, 0)) for name in font.getGlyphOrder()
        )
    # A face whose tables cannot be read takes the linear advance.
    except Exception:
        return False, None


def _gdi_advance_is_hinted(
    font_path: str, face_index: int, glyph_id: int, ppem: int
) -> bool:
    """Whether GDI takes a glyph's advance from its hinting rather than its
    linear width: the face's head flags say its instructions may alter
    advance widths (bit 4) and its LTSH table, when it has one, does not
    make the glyph linear at this em (OpenType head and LTSH). GDI replays
    of simulated bold at the 2,160-pixel cell: the SNES and Gabriola faces
    (bit 4 set, no LTSH) advance by their advance at the bold em plus one
    pixel; Impact and Symbol (bit 4 set, LTSH thresholds under the em) and
    faces without bit 4 (Lucida Console, Ink Free, the Monkey and
    Wavenumber faces) by their regular advance plus one."""
    instructed, thresholds = _gdi_advance_hinting(font_path, face_index)
    if not instructed:
        return False
    if thresholds is None or not 0 <= glyph_id < len(thresholds):
        return True
    return thresholds[glyph_id] > ppem


def _gdi_glyph_advance_hinted(
    font_path: str, face: Any, glyph_id: int, upem: int, placement: GdiFontPlacement
) -> bool:
    """_gdi_advance_is_hinted for a simulated bold placement (False otherwise)."""
    ppem = _gdi_bold_ppem(upem, placement)
    if ppem is None:
        return False
    return _gdi_advance_is_hinted(font_path, int(face.face_index), int(glyph_id), ppem)


_REFERENCE_DPI = 72  # standard typographic DPI (1pt = 1px)


# A bold request draws a face of this OS/2 weight or more as it is; GDI
# emboldens a lighter face (Symbol, weight 400, has no bold).
_GDI_BOLD_FACE_WEIGHT = 600


@lru_cache(maxsize=256)
def _font_weight(font_path: str, face_index: int) -> int:
    """A face's OS/2 usWeightClass, or 0 when it has none or cannot be read."""
    from fontTools.ttLib import TTFont

    try:
        font = TTFont(_font_file(font_path)[0], lazy=True, fontNumber=face_index)
        return int(getattr(font["OS/2"], "usWeightClass", 0)) if "OS/2" in font else 0
    # An unreadable OS/2 table leaves the weight to the face's style flags.
    except Exception:
        return 0


# FreeType's FT_STYLE_FLAG_BOLD.
_FT_STYLE_FLAG_BOLD = 2


def _face_weight(face: Any, font_path: str) -> int:
    """A face's weight: its OS/2 usWeightClass, else 700 when it is flagged bold."""
    weight = _font_weight(font_path, int(face.face_index))
    if weight > 0:
        return weight
    return 700 if int(face.style_flags) & _FT_STYLE_FLAG_BOLD else 400


def _gdi_em(cell_pixels: int, upem: int, cell_units: int, has_vdmx: bool) -> int:
    """GDI's whole-pixel em for a cell height (tmHeight less
    tmInternalLeading), the em it scales outlines and advances by.

    GDI replays (CreateFontIndirectW at lfHeight = the cell, GetTextMetricsW)
    of every regular TrueType face installed on the reference machine at
    cells of 600, 1,000, 1,500 and 2,160 pixels:

    - a face with a VDMX table takes the largest em whose cell, rounded to
      pixels, fits the requested cell (Tahoma at 2,160: 1,789, where the
      exact em is 1,789.51);
    - a face without one takes the em at the cell's scale as a 16.16 fixed
      value, rounded (Arial Black at 600: 426, the exact em 425.48).

    At ems up to 255 pixels (texts under about 3 mil) GDI reads the VDMX
    records themselves, which this does not.
    """
    if has_vdmx:
        return math.floor((cell_pixels + 0.5) * upem / cell_units)
    scale = math.floor(cell_pixels * 65536 / cell_units + 0.5)
    return math.floor(upem * scale / 65536 + 0.5)


@lru_cache(maxsize=256)
def _font_win_descent_units(font_path: str, face_index: int) -> int:
    """The descent of a face's GDI cell in font units: its OS/2
    usWinDescent, else its hhea descent; 0 when it cannot be read."""
    from fontTools.ttLib import TTFont

    try:
        font = TTFont(_font_file(font_path)[0], lazy=True, fontNumber=face_index)
        if "OS/2" in font:
            return int(getattr(font["OS/2"], "usWinDescent", 0))
        return -int(getattr(font["hhea"], "descent", 0))
    # An unreadable face anchors as one whose cell has no descent.
    except Exception:
        return 0


@lru_cache(maxsize=256)
def _font_has_vdmx(font_path: str, face_index: int) -> bool:
    """Whether a face has a VDMX table, or False when it cannot be read."""
    from fontTools.ttLib import TTFont

    try:
        return "VDMX" in TTFont(
            _font_file(font_path)[0], lazy=True, fontNumber=face_index
        )
    # An unreadable face takes GDI's rule for a face without the table.
    except Exception:
        return False


def _gdi_ppem(upem: int, placement: GdiFontPlacement) -> int | None:
    """GDI's whole-pixel em of a placement's cell (_gdi_em)."""
    if placement.pixel_height is None:
        return None
    return _gdi_em(
        placement.pixel_height, upem, placement.cell_units, placement.has_vdmx
    )


def _gdi_bold_widths(ppem: int) -> tuple[int, int]:
    """GDI's simulated bold widths in pixels at an em of ``ppem`` pixels.

    Microsoft's US6498608: the horizontal width is Int(2% of the em) + 1 and
    the vertical width Int(2% of the em). A GDI replay of Symbol at 1,763
    ppem widens vertical stems by 36 pixels and horizontal stems by 35.
    """
    vertical = ppem // 50
    return vertical + 1, vertical


# Points this close (pixels) are one point, and edges whose sine is this
# small are parallel, for _gdi_embolden_points.
_BOLD_SAME_POINT_PX = 1e-9
_BOLD_PARALLEL_SINE = 1e-12


def _gdi_embolden_points(
    contours: list[list[tuple[float, float]]],
    horizontal: int,
    vertical: int,
) -> list[list[tuple[float, float]]]:
    """GDI's simulated bold of an outline's points, in pixels at the bold em.

    US6498608 as GDI does it, matched to GDI's own bold outlines of Symbol
    (GetGlyphOutlineW, GGO_NATIVE | GGO_UNHINTED, within 0.6 px on every point
    of 2, pi, lambda, 1, beta and alpha at 1,763 ppem):

    - each point (on or off the curve) moves to where its two edges meet when
      each edge is pushed out by its outer unit normal, each component
      floored to 1/64, times half the width on that axis;
    - edges that are parallel take the mean of the two pushes;
    - the move is clamped to half the width on each axis, and the outline is
      then shifted by half the widths, so its left and bottom edges stay;
    - "out" is away from the ink for each contour on its own
      (_gdi_bold_sides).

    GDI's choice between the meeting point and the mean where two edges are
    within a degree of parallel is not reproduced: there its point can lie
    up to 33 px off (Symbol's delta at 1,763 ppem).
    """

    half_x, half_y = horizontal / 2.0, vertical / 2.0

    return [
        [
            _gdi_bold_point(points, index, side, half_x, half_y)
            for index in range(len(points))
        ]
        for points, side in zip(contours, _gdi_bold_sides(contours), strict=True)
    ]


def _gdi_bold_push(
    dx: float, dy: float, side: float, half_x: float, half_y: float
) -> tuple[float, float]:
    """An edge's push: its outer unit normal (the tangent turned
    counter-clockwise times ``side``), each component floored to 1/64, times
    half the width on that axis."""

    length = math.hypot(dx, dy)
    nx = math.floor(64.0 * side * -dy / length) / 64.0
    ny = math.floor(64.0 * side * dx / length) / 64.0
    return nx * half_x, ny * half_y


def _gdi_bold_neighbour(
    points: list[tuple[float, float]], index: int, step: int
) -> tuple[float, float] | None:
    """The nearest point before (``step`` -1) or after (+1) ``index`` that is
    not the same point."""

    count = len(points)
    point = points[index]
    return next(
        (
            points[(index + step * offset) % count]
            for offset in range(1, count)
            if math.dist(points[(index + step * offset) % count], point)
            > _BOLD_SAME_POINT_PX
        ),
        None,
    )


def _gdi_bold_point(
    points: list[tuple[float, float]],
    index: int,
    side: float,
    half_x: float,
    half_y: float,
) -> tuple[float, float]:
    """One point of a contour moved by GDI's simulated bold (_gdi_embolden_points)."""

    point = points[index]
    before = _gdi_bold_neighbour(points, index, -1)
    after = _gdi_bold_neighbour(points, index, 1)
    if before is None or after is None:
        return (point[0] + half_x, point[1] + half_y)
    d1 = (point[0] - before[0], point[1] - before[1])
    d2 = (after[0] - point[0], after[1] - point[1])
    v1 = _gdi_bold_push(*d1, side, half_x, half_y)
    v2 = _gdi_bold_push(*d2, side, half_x, half_y)
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(cross) <= _BOLD_PARALLEL_SINE * math.hypot(*d1) * math.hypot(*d2):
        wx, wy = (v1[0] + v2[0]) / 2.0, (v1[1] + v2[1]) / 2.0
    else:
        rx, ry = v2[0] - v1[0], v2[1] - v1[1]
        along = (rx * d2[1] - ry * d2[0]) / cross
        wx, wy = v1[0] + along * d1[0], v1[1] + along * d1[1]
    wx = min(max(wx, -half_x), half_x)
    wy = min(max(wy, -half_y), half_y)
    return (point[0] + wx + half_x, point[1] + wy + half_y)


def _gdi_bold_sides(contours: list[list[tuple[float, float]]]) -> list[float]:
    """Each contour's push side for _gdi_embolden_points: 1.0 where its outer
    normal is its tangent turned counter-clockwise, -1.0 where clockwise.

    GDI pushes each contour away from the glyph's ink on its own: an outline
    (enclosed by an even number of the glyph's other contours) away from its
    inside, a hole into its inside, whichever way the contour runs. An
    embedded logo face can mix clockwise and counter-clockwise outlines; GDI's bold
    outline of it (GGO_NATIVE |
    GGO_UNHINTED, the face registered with AddFontMemResourceEx) follows the
    side of each contour to 0.2 px, where one side for the whole glyph is
    58.7 px off. A contour of no area takes the glyph's side (TrueType's
    clockwise outlines, or a counter-clockwise glyph's).
    """

    areas = [_signed_area(points) for points in contours]
    boxes = [_contour_bbox(points) if points else None for points in contours]
    glyph_side = -1.0 if sum(areas) > 0 else 1.0
    return [
        _gdi_bold_side(index, contours, areas, boxes, glyph_side)
        for index in range(len(contours))
    ]


def _gdi_bold_side(
    index: int,
    contours: list[list[tuple[float, float]]],
    areas: list[float],
    boxes: list[tuple[float, float, float, float] | None],
    glyph_side: float,
) -> float:
    """One contour's side (_gdi_bold_sides): its nesting depth among the
    glyph's larger contours that contain it, and its own turn."""

    if len(contours[index]) < 3 or areas[index] == 0 or boxes[index] is None:
        return glyph_side
    probe = _contour_probe_point(contours[index])
    depth = sum(
        1
        for other in range(len(contours))
        if _gdi_bold_encloses(other, index, contours, areas, boxes, probe)
    )
    return 1.0 if (areas[index] < 0) == (depth % 2 == 0) else -1.0


def _gdi_bold_encloses(
    other: int,
    index: int,
    contours: list[list[tuple[float, float]]],
    areas: list[float],
    boxes: list[tuple[float, float, float, float] | None],
    probe: tuple[float, float],
) -> bool:
    """Whether contour ``other`` encloses contour ``index`` (larger, its box
    around the other's, and the other's probe point inside it)."""

    box, own_box = boxes[other], boxes[index]
    if other == index or box is None or own_box is None:
        return False
    return (
        len(contours[other]) >= 3
        and abs(areas[other]) > abs(areas[index])
        and _bbox_contains(box, own_box)
        and _point_in_polygon(probe, contours[other])
    )


class _GlyphOutline(Protocol):
    """A glyph outline as _outline_to_contours reads it (a FreeType outline,
    or one GDI's simulations made)."""

    @property
    def points(self) -> Sequence[tuple[float, float]]: ...

    @property
    def tags(self) -> Sequence[int]: ...

    @property
    def contours(self) -> Sequence[int]: ...


@dataclass(frozen=True)
class _EmboldenedOutline:
    """An outline's points, tags and contour ends, as _outline_to_contours reads them."""

    points: tuple[tuple[float, float], ...]
    tags: tuple[int, ...]
    contours: tuple[int, ...]


def _gdi_emboldened_outline(outline: Any, upem: int, ppem: int) -> _EmboldenedOutline:
    """A reference-size outline (26.6) as GDI's simulated bold draws it.

    GDI draws the glyph at an em of ``ppem`` less the vertical width, then
    emboldens it in pixels (_gdi_embolden_points); the result is in the
    reference size's 26.6 units again at the full em, so the text's scale
    places it. Its advance is one pixel more (_gdi_quantized_advance_ref).
    """

    horizontal, vertical = _gdi_bold_widths(ppem)
    to_pixels = (ppem - vertical) / (_REFERENCE_SIZE * 64.0)
    to_reference = _REFERENCE_SIZE * 64.0 / ppem
    points = [(float(x), float(y)) for x, y in outline.points]
    ends = [int(end) for end in outline.contours]
    contours: list[list[tuple[float, float]]] = []
    start = 0
    for end in ends:
        contours.append(
            [(x * to_pixels, y * to_pixels) for x, y in points[start : end + 1]]
        )
        start = end + 1
    moved = _gdi_embolden_points(contours, horizontal, vertical)
    return _EmboldenedOutline(
        points=tuple(
            (x * to_reference, y * to_reference)
            for contour in moved
            for x, y in contour
        ),
        tags=tuple(int(tag) for tag in outline.tags),
        contours=tuple(ends),
    )


def _gdi_bold_ppem(upem: int, placement: GdiFontPlacement | None) -> int | None:
    """The em GDI emboldens a placement's glyphs at, or None when it does not."""
    if placement is None or not placement.simulated_bold:
        return None
    return _gdi_ppem(upem, placement)


def _gdi_outline_bold_ppem(
    face: _FaceFormat, upem: int, placement: GdiFontPlacement | None
) -> int | None:
    """The em GDI emboldens a loaded face's outlines at (_gdi_bold_ppem): None
    for a CFF face, whose simulated bold leaves its outlines as they are and
    widens its advances only (_GDI_CFF_BOLD_ADVANCE_UNITS)."""
    if face.get_format() == b"CFF":
        return None
    return _gdi_bold_ppem(upem, placement)


# GDI's simulated italic moves each outline point right by the shear times its
# height above the baseline. GDI replays: 87/256 for a TrueType outline
# (0.339844 on every point of Chiller, OCR A Extended and Tahoma), and tan 10
# degrees as a 16.16 value for a CFF one (0.176331).
_GDI_ITALIC_SHEAR_TRUETYPE = 87 / 256
_GDI_ITALIC_SHEAR_CFF = 11556 / 65536


@lru_cache(maxsize=256)
def _font_is_italic(font_path: str, face_index: int) -> bool:
    """Whether GDI takes the face at ``font_path`` as italic
    (_ttfont_is_italic); False when it cannot be read."""
    from fontTools.ttLib import TTFont

    try:
        return _ttfont_is_italic(
            TTFont(_font_file(font_path)[0], lazy=True, fontNumber=face_index)
        )
    # An unreadable face is drawn as a face without an italic mark.
    except Exception:
        return False


def _ttfont_is_italic(font: "TTFont") -> bool:
    """Whether GDI takes a face as italic: its OS/2 fsSelection bit 0, or,
    for a face with no OS/2 table, its head macStyle bit 1. GDI replays slant
    a face with an OS/2 table whose only italic mark is the oblique bit, the
    head macStyle bit, an italic angle or an "Italic" style name, and a face
    without one by its macStyle."""
    if "OS/2" in font:
        return bool(int(getattr(font["OS/2"], "fsSelection", 0)) & 1)
    return bool(int(getattr(font["head"], "macStyle", 0)) & 2)


class _GdiItalicSlant(Enum):
    """How GDI slants a face it simulates italic in, by the face's outlines
    (Rust ``truetype_text::GdiItalicSlant``); the value is the shear, x moving
    by it times the point's height above the baseline."""

    # A TrueType (glyf) face: GDI replays and Altium's Gerber.
    TRUETYPE = _GDI_ITALIC_SHEAR_TRUETYPE
    # A CFF face: GDI replays and Altium's Gerber.
    CFF = _GDI_ITALIC_SHEAR_CFF

    @property
    def shear(self) -> float:
        """The shear GDI slants such a face by."""
        return float(self.value)


def _gdi_italic_slant(
    font_data: bytes, font_name: str, is_italic: bool
) -> _GdiItalicSlant | None:
    """How GDI slants an italic text drawn with the face of ``font_name`` in
    ``font_data``, such as a face a PCB document embeds (Rust
    ``truetype_text::gdi_italic_slant``): None when it draws the face as it
    is, italic not asked or the face italic (_ttfont_is_italic), or the face
    cannot be read."""
    from io import BytesIO

    from fontTools.ttLib import TTFont

    from .altium_font_resolver import _font_face_offsets, font_collection_face_offset

    if not is_italic:
        return None
    try:
        offset = font_collection_face_offset(font_data, font_name)
        index = _font_face_offsets(font_data).index(offset)
        font = TTFont(BytesIO(font_data), lazy=True, fontNumber=index)
        if _ttfont_is_italic(font):
            return None
        return _GdiItalicSlant.TRUETYPE if "glyf" in font else _GdiItalicSlant.CFF
    # A face that cannot be read is not slanted, as ttf-parser's is not.
    except Exception:
        return None


def _gdi_simulates_italic(font_data: bytes, font_name: str, is_italic: bool) -> bool:
    """Whether GDI slants an italic text drawn with the face of ``font_name``
    in ``font_data`` (Rust ``truetype_text::gdi_simulates_italic``;
    _gdi_italic_slant)."""
    return _gdi_italic_slant(font_data, font_name, is_italic) is not None


def glyph_outline_offset_units(
    font_data: bytes, font_name: str, glyph_id: int
) -> int | None:
    """Where a glyph's outline sits relative to the pen, in font design units
    (Rust ``truetype_text::glyph_outline_offset_units``): the x by which the
    stored points of glyph ``glyph_id`` of the face of ``font_name`` in
    ``font_data`` move when it is drawn, its ``hmtx`` left side bearing less
    its ``glyf`` header xMin.

    The TrueType rasterizer puts a glyph's origin at its left phantom point,
    ``xMin - lsb`` (FreeType ``tt_loader_set_pp``, which the outline loader
    here applies), so a glyph whose header xMin is not its bearing is drawn
    that far from its stored points; GDI places a simple glyph so. A
    composite takes its own header and bearing here, where a component
    flagged ``USE_MY_METRICS`` gives the rasterizer that component's metrics
    instead, which this does not follow. Most glyphs store the two equal and
    give 0, as do a glyph with no outline or an unreadable header and a face
    without a ``glyf`` table. An older Arial Bold stores its hyphen's points
    from x 65 with a bearing of 115: it is drawn 50 units right of its stored
    points, where Altium's Gerber has it. None when the face cannot be read
    or has no such glyph.
    """
    from io import BytesIO

    from fontTools.ttLib import TTFont

    from .altium_font_resolver import _font_face_offsets, font_collection_face_offset

    try:
        offset = font_collection_face_offset(font_data, font_name)
        index = _font_face_offsets(font_data).index(offset)
        font = TTFont(BytesIO(font_data), lazy=True, fontNumber=index)
        glyph_count = int(font["maxp"].numGlyphs)
    # A face fontTools cannot read gives no answer, as ttf-parser's does not.
    except Exception:
        return None
    if not 0 <= glyph_id < glyph_count:
        return None
    return _stored_outline_offset_units(font, glyph_id)


def _stored_outline_offset_units(font: "TTFont", glyph_id: int) -> int:
    """A glyph's left side bearing less its glyf header xMin; 0 for a glyph
    with no outline or whose header or table cannot be read, which is drawn
    as stored."""
    try:
        if "glyf" not in font:
            return 0
        name = font.getGlyphName(glyph_id)
        glyph = font["glyf"][name]
        if int(glyph.numberOfContours) == 0:
            return 0
        x_min = int(glyph.xMin)
    # An unreadable header draws the stored points where they are.
    except Exception:
        return 0
    try:
        bearing = int(font["hmtx"][name][1])
    # A bearing that cannot be read counts as 0, as ttf-parser's does.
    except Exception:
        bearing = 0
    return bearing - x_min


def _gdi_italic_shear(is_cff: bool, placement: GdiFontPlacement | None) -> float | None:
    """The shear GDI slants a placement's glyphs by, or None when it does not."""
    if placement is None or not placement.simulated_italic:
        return None
    return _GDI_ITALIC_SHEAR_CFF if is_cff else _GDI_ITALIC_SHEAR_TRUETYPE


def _gdi_sheared_outline(outline: _GlyphOutline, shear: float) -> _EmboldenedOutline:
    """An outline slanted as GDI's simulated italic draws it: x plus the shear
    times y, y up from the baseline, so the baseline and the advance stay."""
    return _EmboldenedOutline(
        points=tuple(
            (float(x) + shear * float(y), float(y)) for x, y in outline.points
        ),
        tags=tuple(int(tag) for tag in outline.tags),
        contours=tuple(int(end) for end in outline.contours),
    )


def _gdi_simulated_outline(
    outline: _GlyphOutline,
    upem: int,
    bold_ppem: int | None,
    italic_shear: float | None,
) -> _GlyphOutline:
    """An outline with GDI's simulated bold and then its simulated italic, as
    a placement asks for them (GDI replays: a bold italic outline is the
    sheared bold one)."""
    if bold_ppem is not None:
        outline = _gdi_emboldened_outline(outline, upem, bold_ppem)
    if italic_shear is not None:
        outline = _gdi_sheared_outline(outline, italic_shear)
    return outline


def _gdi_black_box_left_ref(
    face: Any,
    upem: int,
    bold_ppem: int | None = None,
    italic_shear: float | None = None,
    cell_descent_units: int = 0,
) -> float:
    """Left edge of the loaded glyph's GDI black box, in reference pixels.

    Altium starts a TrueType text's first glyph at ``X - gmptGlyphOrigin.x``
    (its glyph item keeps ``units per pixel * gmptGlyphOrigin.x``; the Texts6
    record notes, "Where A Glyph's Outline Sits"), so the glyph's black box
    starts at X. For a glyf font the black box is the outline's control
    box (FreeType's horiBearingX, the control-point x-min, which sits left of
    the ink when an off-curve point lies outside the curve). For a CFF font
    GDI reports the font bounding box as every glyph's black box (a GDI replay
    of Myriad Pro Bold gives gmptGlyphOrigin.x -284 px at 1,743 ppem, the
    head xMin of -163 units), so the anchor is the font's xMin. Slanted, GDI
    shears that box across the whole cell: its left moves by the shear times
    the cell's descent, ``cell_descent_units`` (GDI replays: Myriad Pro Bold
    -361 px, Monkey -421 px, a face whose cell has no descent unchanged).

    A simulated bold or italic glyph's black box is the control box of the
    outline GDI draws (_gdi_simulated_outline): a slanted glyph's box starts
    where its sheared points do.
    """
    if face.get_format() == b"CFF":
        slant = (italic_shear or 0.0) * cell_descent_units
        return (face.bbox.xMin - slant) * _REFERENCE_SIZE / upem
    if (bold_ppem, italic_shear) != (None, None) and face.glyph.outline.n_points > 0:
        simulated = _gdi_simulated_outline(
            face.glyph.outline, upem, bold_ppem, italic_shear
        )
        return min(x for x, _ in simulated.points) / 64.0
    return face.glyph.metrics.horiBearingX / 64.0


def _truetype_outline_load_flags(freetype_module: Any) -> int:
    """
    Use unhinted vector outlines to match native GDI+ path geometry.
    """
    return (
        freetype_module.FT_LOAD_NO_BITMAP
        | freetype_module.FT_LOAD_NO_HINTING
        | freetype_module.FT_LOAD_NO_AUTOHINT
    )


# Callback giving a font file for a family and style. For PCB text the file
# it gives for a family's four styles counts as an installed face of that
# family (Rust ``FontPathResolver``): Altium's rule judges and maps it with
# the family's other installed faces. A board's EmbeddedFontResolver is also
# one: it gives the board's registered record of a face.
FontPathResolver = Callable[[str, bool, bool], str | None]

# How the face of a TrueType text on a board that embeds fonts is chosen
# (Rust ``FontPolicy``; EmbeddedFontResolver.choose). ``"altium"``, the
# default, is Altium's rule; ``"embedded_first"`` is opt-in and not Altium's:
# the board's readable record of the text's style first.
FontPolicy = Literal["altium", "embedded_first"]
FONT_POLICIES: tuple[FontPolicy, ...] = ("altium", "embedded_first")


def _checked_font_policy(font_policy: object) -> FontPolicy:
    if font_policy not in FONT_POLICIES:
        raise ValueError("font_policy must be 'altium' or 'embedded_first'")
    return cast("FontPolicy", font_policy)


class AltiumFontAnswer(Enum):
    """How Altium answers a TrueType Text's family and style (Rust
    ``truetype_text::AltiumFontAnswer``; EmbeddedFontResolver.choose): its
    font cache answers it (``EMBEDDED``), an installed TrueType face does
    (``INSTALLED``), or Altium's substitution font, Arial, replaces it,
    because no installed TrueType face of the family has the style and the
    family has more than one (``STYLE_NOT_INSTALLED``), because the board
    embeds the family only in records the cache does not take for the style
    and no TrueType face of it is installed (``STYLE_NOT_EMBEDDED``), or
    because the family is neither embedded nor installed as a TrueType face
    (``NOT_FOUND``)."""

    EMBEDDED = "embedded"
    INSTALLED = "installed"
    STYLE_NOT_INSTALLED = "style_not_installed"
    STYLE_NOT_EMBEDDED = "style_not_embedded"
    NOT_FOUND = "not_found"

    @property
    def replaced(self) -> bool:
        """Whether Altium replaces the font with its substitution font."""
        return self not in (AltiumFontAnswer.EMBEDDED, AltiumFontAnswer.INSTALLED)


@dataclass(frozen=True)
class TrueTypeFontChoice:
    """A TrueType font as Altium answers it and as it is drawn here (Rust
    ``TrueTypeFontChoice``): the entry of one font, with the fields of a
    board's font report entry (``altium_monkey.fab.font_report.PcbFontUse``)
    that do not count the board's Texts.

    ``family``, ``bold`` and ``italic`` are the font asked for. ``altium`` is
    Altium's answer (``EmbeddedFontResolver.choose`` under Altium's rule: a
    registered record, the installed face, Arial in the font's place, with
    ``replaced_reason``, or Windows' default face) and ``altium_face`` the face
    it draws; ``face`` is the face drawn here under ``policy`` (``record``
    where it is a board's record; ``differs_from_altium`` where the policy
    draws another face or record than Altium's rule), each by its full name.
    ``face_file`` is the file its glyphs are read from and why (``FaceFile``:
    ``drawn_from``, ``stand_in``, ``metric_compatible``, ``healed_shift``;
    ``path`` and ``face_index``), and ``simulated_bold`` and
    ``simulated_italic`` the bold and italic GDI simulates for the request on
    the face drawn (``GdiFontPlacement``)."""

    family: str
    bold: bool
    italic: bool
    altium: EmbeddedFontChoice
    altium_face: str
    face: str
    face_file: FaceFile | None
    policy: FontPolicy = "altium"

    @property
    def path(self) -> str | None:
        """The font file the face is read from, where it reads."""
        return None if self.face_file is None else self.face_file.path

    @property
    def face_index(self) -> int:
        """The face's index in its file, a collection's."""
        return 0 if self.face_file is None else self.face_file.face_index

    @property
    def replaced_reason(self) -> AltiumFontAnswer | None:
        """Why Altium replaces the font with Arial, where it does."""
        return self.altium.replacement if self.altium.kind == "replaced" else None

    @property
    def drawn_from(self) -> FaceFileSource:
        """Where the face's glyphs are read from (``FaceFile.drawn_from``)."""
        return "none" if self.face_file is None else self.face_file.drawn_from

    @property
    def record(self) -> int | None:
        """The board's record drawn, where the face is one."""
        face_file = self.face_file
        if face_file is None or face_file.drawn_from != "record":
            return None
        return face_file.record

    @property
    def stand_in(self) -> str | None:
        """The bundled stand-in drawn, where one is."""
        return None if self.face_file is None else self.face_file.stand_in

    @property
    def metric_compatible(self) -> bool:
        """Whether the stand-in drawn has the face's character widths."""
        return self.face_file is not None and self.face_file.metric_compatible

    @property
    def healed_shift(self) -> int:
        """The collection shift of a healed copy drawn, else 0."""
        return 0 if self.face_file is None else self.face_file.healed_shift

    @property
    def differs_from_altium(self) -> bool:
        """Whether the policy draws another face or record than Altium's
        rule; never under Altium's rule."""
        altium_record = self.altium.index if self.altium.kind == "record" else None
        return self.policy != "altium" and (
            self.record != altium_record
            or self.face.strip().lower() != self.altium_face.strip().lower()
        )

    @property
    def simulated_bold(self) -> bool:
        """Whether GDI emboldens the face drawn: a bold request whose face is
        lighter than bold (``GdiFontPlacement.simulated_bold``)."""
        weight, _ = self._drawn_style()
        return self.bold and weight is not None and weight < _GDI_BOLD_FACE_WEIGHT

    @property
    def simulated_italic(self) -> bool:
        """Whether GDI slants the face drawn: an italic request whose face it
        does not take as italic (``GdiFontPlacement.simulated_italic``)."""
        _, italic = self._drawn_style()
        return self.italic and italic is False

    def _drawn_style(self) -> tuple[int | None, bool | None]:
        """The drawn face's weight and whether GDI takes it as italic: the
        Windows face's, which an installed face's file, stand-in or copy is
        drawn as; else the file's own."""
        face_file = self.face_file
        if face_file is None:
            return None, None
        if face_file.weight is not None or face_file.italic is not None:
            return face_file.weight, face_file.italic
        if face_file.path is None:
            return None, None
        return _file_face_style(face_file.path, face_file.face_index)


@lru_cache(maxsize=256)
def _file_face_style(path: str, face_index: int) -> tuple[int | None, bool | None]:
    """A font file's face's weight, by the PCB font spec's face facts (its
    OS/2 usWeightClass, else 700 where head macStyle marks it bold and 400
    otherwise), and whether GDI takes it as italic (``_ttfont_is_italic``);
    none where it cannot be read."""
    from fontTools.ttLib import TTFont

    try:
        font = TTFont(_font_file(path)[0], lazy=True, fontNumber=face_index)
        weight = int(getattr(font["OS/2"], "usWeightClass", 0)) if "OS/2" in font else 0
        if weight <= 0:
            weight = 700 if int(getattr(font["head"], "macStyle", 0)) & 1 else 400
        return weight, _ttfont_is_italic(font)
    # An unreadable face simulates nothing.
    except Exception:
        return None, None


def _gdi_default_face(
    bold: bool, italic: bool, installed_fonts: InstalledFonts | None
) -> tuple[FaceFile, str]:
    """Windows' default face (Rust ``arial_face_file``): Arial in the
    request's style, by its full name (as Windows names Helvetica's
    GetTextFaceW; Windows' FontSubstitutes maps Helvetica to Arial too),
    drawn where Altium's cache holds a family by a record Windows refuses and
    no face of it is installed, from the installed Arial face's file, else
    the bundled Arimo drawn at Arial's cell (``_face_files.arial_face_file``).
    A family neither installed nor embedded is Altium's Arial replacement
    (``not_found``), drawn as an Arial request (``choose_truetype_font``)."""
    from ._altium_font_mapping import EmbeddedFontResolver
    from ._face_files import arial_face_file
    from .altium_installed_fonts import InstalledFonts

    fonts = installed_fonts or _this_machine()
    name = ""
    for listed in (fonts, InstalledFonts.standard_windows()):
        face = EmbeddedFontResolver((), installed_fonts=listed).installed_face(
            "Arial", bold, italic, "altium"
        )
        if face is not None:
            name = face.full_name
            break
    return arial_face_file(fonts, bold, italic), name


def _font_key(path: str, face_index: int) -> str:
    """The renderer's key of a font file's face: the path for its first
    face, else the path and the index joined by a NUL, which no path holds
    (``_font_file``)."""
    return path if face_index == 0 else f"{path}\0{face_index}"


def _font_file(key: str) -> tuple[str, int]:
    """The font file and face index of a renderer key (``_font_key``)."""
    path, joined, index = key.partition("\0")
    return path, int(index) if joined else 0


@lru_cache(maxsize=256)
def _gdi_cell_of_font(font_path: str) -> float:
    """A font face's GDI cell in font units (a renderer key, ``_font_key``),
    or 0 when it cannot be read."""
    from .altium_ttf_metrics import get_font

    path, face_index = _font_file(font_path)
    try:
        return float(get_font(path, face_index=face_index).gdi_cell)
    # An unreadable font file falls back to the renderer's own factor.
    except Exception:
        return 0.0


def _readable_font_path(path: str | None) -> str | None:
    if not path:
        return None
    try:
        with open(path, "rb"):
            return path
    except OSError:
        return None


def choose_truetype_font(
    font_name: str,
    bold: bool = False,
    italic: bool = False,
    font_resolver: FontPathResolver | None = None,
    *,
    font_policy: FontPolicy = "altium",
    installed_fonts: InstalledFonts | None = None,
) -> TrueTypeFontChoice:
    """Choose the font a TrueType text draws with, by Altium's font rule.

    The installed fonts are ``installed_fonts`` (this machine's when none is
    given), or a board resolver's own. With a board's resolver
    (``EmbeddedFontResolver``), or with none, what
    ``EmbeddedFontResolver.choose`` chooses under ``font_policy``: Arial in
    the text's style, origin ``replaced``, drawn from Arial's own file, where
    Altium replaces the font with its substitution font (Arial itself is
    never replaced); else the board's record it draws; else the installed
    face Windows' font mapper draws; else Windows' default face, Arial. The
    policy is Altium's rule (``"altium"``) unless the caller opts in to
    ``"embedded_first"``, which draws the board's readable record of the
    text's style first; any other value is an error.

    With another resolver, the files it gives for the family's four styles
    count as installed faces of the family, and Altium's rule runs on them
    as on any installed face (a CFF file does not count). A registered font
    alias (register_font_alias) is an installed face of its family too.
    """

    policy = _checked_font_policy(font_policy)
    board = _board_for(font_resolver, font_name, installed_fonts)
    return _font_choice(board, font_name, bold, italic, policy)


def _font_choice(
    board: EmbeddedFontResolver,
    font_name: str,
    bold: bool,
    italic: bool,
    policy: FontPolicy,
) -> TrueTypeFontChoice:
    """A font's choice on a board (Rust ``choose_truetype_font_on``):
    Altium's answer and face, and the face and file drawn under ``policy``."""
    face_file, face = _drawn_face(board, font_name, bold, italic, policy)
    altium_face = (
        face
        if policy == "altium"
        else _drawn_face(board, font_name, bold, italic, "altium")[1]
    )
    return TrueTypeFontChoice(
        family=font_name,
        bold=bold,
        italic=italic,
        altium=board.choose(font_name, bold, italic, "altium"),
        altium_face=altium_face,
        face=face,
        face_file=face_file,
        policy=policy,
    )


def _drawn_face(
    board: EmbeddedFontResolver,
    font_name: str,
    bold: bool,
    italic: bool,
    policy: FontPolicy,
) -> tuple[FaceFile, str]:
    """The file and full name of the face a font draws under ``policy``:
    where Altium replaces the font, Arial in the text's style, drawn as an
    Arial text is (``EmbeddedFontResolver.drawn``)."""
    picked = board.choose(font_name, bold, italic, policy)
    if picked.kind == "replaced":
        return _drawn_choice(
            board,
            board.drawn(font_name, bold, italic, policy),
            "Arial",
            bold,
            italic,
            "altium",
        )
    return _drawn_choice(board, picked, font_name, bold, italic, policy)


def _board_for(
    font_resolver: FontPathResolver | None,
    font_name: str,
    installed_fonts: InstalledFonts | None,
) -> EmbeddedFontResolver:
    """The resolver a text's font is chosen by: a board's own, one with no
    records over ``installed_fonts``, or, for a caller's own resolver, one
    whose installed fonts hold the resolver's files as faces of the family
    (the file of each of the family's four styles it gives)."""

    from ._altium_font_mapping import EmbeddedFontResolver

    if isinstance(font_resolver, EmbeddedFontResolver):
        return font_resolver
    if font_resolver is None:
        return _no_records(installed_fonts)
    files: list[str] = []
    for style_bold, style_italic in (
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ):
        try:
            given = _readable_font_path(
                font_resolver(font_name, style_bold, style_italic)
            )
        # A caller's resolver may fail in its own way; it then gives no file.
        except Exception:
            given = None
        if given is not None and given not in files:
            files.append(given)
    installed = (installed_fonts or _this_machine())._with_family_files(
        font_name, files
    )
    return EmbeddedFontResolver((), installed_fonts=installed)


@lru_cache(maxsize=8)
def _no_records(installed_fonts: InstalledFonts | None) -> EmbeddedFontResolver:
    """The resolver of a board that embeds no fonts, over these installed
    fonts (this machine's when none)."""
    from ._altium_font_mapping import EmbeddedFontResolver

    return EmbeddedFontResolver((), installed_fonts=installed_fonts)


@lru_cache(maxsize=1)
def _this_machine() -> InstalledFonts:
    from .altium_installed_fonts import InstalledFonts

    return InstalledFonts.this_machine()


def _drawn_choice(
    board: EmbeddedFontResolver,
    picked: EmbeddedFontChoice,
    font_name: str,
    bold: bool,
    italic: bool,
    policy: FontPolicy,
) -> tuple[FaceFile, str]:
    """The file a text draws from for the resolver's choice
    (EmbeddedFontResolver.choose or drawn), and the face's full name, by the
    PCB font spec's face file (``_face_files``): the board's record's copy;
    the installed face Windows' font mapper draws, from its installed file,
    its stand-in or the board's copy of it; else, and wherever Windows draws
    its default face, Arial."""

    from ._face_files import installed_face_file, record_face_file

    if picked.kind == "record" and picked.index is not None:
        record = board.records[picked.index]
        if record.path is not None:
            return record_face_file(picked.index, record), record.altium_full_name()
    face = (
        board.installed_face(font_name, bold, italic, policy)
        if picked.kind == "installed"
        else None
    )
    if face is None:
        return _gdi_default_face(bold, italic, board.installed_fonts)
    return installed_face_file(face, board.records), face.full_name


def _find_font_path(
    font_name: str,
    bold: bool = False,
    italic: bool = False,
    font_resolver: FontPathResolver | None = None,
    *,
    font_policy: FontPolicy = "altium",
    installed_fonts: InstalledFonts | None = None,
) -> str | None:
    """
    Find the font file a TrueType text draws with (see choose_truetype_font).
    """
    return choose_truetype_font(
        font_name,
        bold,
        italic,
        font_resolver,
        font_policy=font_policy,
        installed_fonts=installed_fonts,
    ).path


def _translated_glyph_polygons(
    polygons: list[GlyphPolygon],
    *,
    dx_mm: float,
    dy_mm: float,
) -> list[GlyphPolygon]:
    """
    Return translated copies so cached glyph geometry is never mutated by callers.
    """
    if not polygons:
        return []

    def translate_point(point: tuple[float, float]) -> tuple[float, float]:
        return (point[0] + dx_mm, point[1] + dy_mm)

    return [
        GlyphPolygon(
            outline=[translate_point(point) for point in poly.outline],
            holes=[[translate_point(point) for point in hole] for hole in poly.holes],
        )
        for poly in polygons
    ]


def _copy_glyph_characters(
    characters: list[list[GlyphPolygon]],
) -> list[list[GlyphPolygon]]:
    return [
        _translated_glyph_polygons(polygons, dx_mm=0.0, dy_mm=0.0)
        for polygons in characters
    ]


class TrueTypeTextRenderer:
    """
    Renders TrueType text to filled polygon contours.

        Uses FreeType for glyph outline extraction and HarfBuzz for text
        shaping (kerning, ligatures). Output polygons can be emitted as
        IPC-2581 Contour/Polygon/Cutout or SVG path elements.

        Altium Sizing Model:
            PCB text Height = cell height (ascent + descent scaled)
            em_size = Height * factor
            factor = units_per_em / (usWinAscent + usWinDescent)

        A text's font is chosen by ``choose_truetype_font`` under
        ``font_policy`` (Altium's rule, ``"altium"``, the default, or the
        opt-in ``"embedded_first"`` where a board's resolver is given; any
        other value is an error), against ``installed_fonts``, this
        machine's when none is given.
    """

    def __init__(
        self,
        *,
        font_policy: FontPolicy = "altium",
        installed_fonts: InstalledFonts | None = None,
    ) -> None:
        self._font_policy: FontPolicy = _checked_font_policy(font_policy)
        self._installed_fonts = installed_fonts
        self._ft_face_cache: dict[str, Any] = {}
        self._font_data_cache: dict[str, bytes] = {}
        self._font_digest_cache: dict[str, str] = {}
        self._face_source_digests: dict[str, str] = {}
        self._hb_source_digests: dict[tuple[str, int], str] = {}
        self._font_factor_source_digests: dict[str, str | None] = {}
        self._line_spacing_source_digests: dict[str, str | None] = {}
        self._font_factor_cache: dict[str, float] = {}
        self._font_choices: dict[
            tuple[str, bool, bool, int | None], TrueTypeFontChoice
        ] = {}
        self._hb_font_cache: dict[tuple[str, int], Any] = {}
        self._glyph_polygon_cache: dict[
            tuple[str, int, float, float, float, int | None, float | None, bool, bool],
            list[GlyphPolygon],
        ] = {}
        self._line_polygon_cache: dict[
            tuple[
                str,
                str,
                float,
                float,
                float,
                float,
                bool,
                bool,
                GdiFontPlacement | None,
            ],
            tuple[list[list[GlyphPolygon]], float, NominalRunObservation | None],
        ] = {}
        self._observe_nominal = False
        self._nominal_observation: NominalRunObservation | None = None

    def _glyph_polygons_at_origin(
        self,
        font_path: str,
        glyph_id: int,
        outline: Any,
        *,
        scale: float,
        x_scale: float,
        flatten_tolerance: float,
        bold_ppem: int | None = None,
        italic_shear: float | None = None,
        clean_bold_contours: bool = False,
        even_odd: bool = False,
    ) -> list[GlyphPolygon]:
        """
        Cache scaled glyph contours before per-occurrence translation.

        ``bold_ppem`` draws GDI's simulated bold of the glyph at that em
        (_gdi_emboldened_outline), and ``italic_shear`` its simulated italic
        (_gdi_sheared_outline), the bold first. ``clean_bold_contours`` cleans each
        contour as Altium does for a bold text (clean_bold_glyph_contour).
        ``even_odd`` fills a glyph whose contours cross by the even-odd
        rule, as Altium's GPC union does (``_altium_glyph_even_odd``).

        FreeType face/font objects are already cached, but the expensive work for
        schematic polytext is outline flattening plus contour classification.
        Real schematics repeat the same glyphs thousands of times, so cache that
        geometry at the origin and translate copies for each character.
        """
        cache_key = (
            font_path,
            glyph_id,
            round(float(scale), 12),
            round(float(x_scale), 12),
            round(float(flatten_tolerance), 12),
            bold_ppem,
            italic_shear,
            clean_bold_contours,
            even_odd,
        )
        cached = self._glyph_polygon_cache.get(cache_key)
        if cached is not None:
            return cached

        if (bold_ppem, italic_shear) != (None, None):
            upem = int(self._get_face(font_path).units_per_EM or 2048)
            outline = _gdi_simulated_outline(outline, upem, bold_ppem, italic_shear)
        contours = _outline_to_contours(outline, flatten_tolerance)
        transformed_contours = []
        for contour in contours:
            transformed = []
            for pt in contour:
                transformed.append((pt[0] * scale * x_scale, pt[1] * scale))
            if len(transformed) >= 3:
                transformed_contours.append(transformed)
        if clean_bold_contours:
            transformed_contours = [
                cleaned
                for contour in transformed_contours
                if len(cleaned := clean_bold_glyph_contour(contour)) >= 3
            ]

        if even_odd and contours_cross(transformed_contours):
            glyph_polygons = [
                GlyphPolygon(outline=outline, holes=holes)
                for outline, holes in even_odd_polygons(transformed_contours)
            ]
        else:
            glyph_polygons = _classify_contours(transformed_contours)

        # Remove near-coincident and collinear vertices (matches native
        # gpc_ContourRemoveRedundantVertices post-boolean cleanup). Applied
        # after classification to preserve topology needed for containment.
        for poly in glyph_polygons:
            cleaned = _remove_redundant_vertices(poly.outline)
            if len(cleaned) >= 3:
                poly.outline = cleaned
            poly.holes = [
                ch for h in poly.holes if len(ch := _remove_redundant_vertices(h)) >= 3
            ]

        self._glyph_polygon_cache[cache_key] = glyph_polygons
        return glyph_polygons

    def _get_face(self, font_path: str) -> Any:
        """
        Get or load a FreeType face.
        """
        import freetype

        if font_path in self._ft_face_cache:
            return self._ft_face_cache[font_path]

        data = self._get_font_data(font_path)
        face = freetype.Face.from_bytes(data, _font_file(font_path)[1])
        self._ft_face_cache[font_path] = face
        self._face_source_digests[font_path] = self._font_digest_cache[font_path]

        return face

    def _get_font_data(self, font_path: str) -> bytes:
        if font_path not in self._font_data_cache:
            with open(_font_file(font_path)[0], "rb") as font_file:
                self._font_data_cache[font_path] = font_file.read()
        if font_path not in self._font_digest_cache:
            self._font_digest_cache[font_path] = sha256(
                self._font_data_cache[font_path]
            ).hexdigest()
        return self._font_data_cache[font_path]

    def _get_hb_font(self, font_path: str, upem: int) -> Any:
        """
        Get or create a HarfBuzz font.
        """
        import uharfbuzz as hb

        hb_mod: Any = hb

        cache_key = (font_path, upem)
        if cache_key in self._hb_font_cache:
            return self._hb_font_cache[cache_key]

        blob = hb_mod.Blob(self._get_font_data(font_path))
        hb_face = hb_mod.Face(blob, _font_file(font_path)[1])
        hb_font = hb_mod.Font(hb_face)
        hb_font.scale = (upem, upem)

        self._hb_font_cache[cache_key] = hb_font
        self._hb_source_digests[cache_key] = self._font_digest_cache[font_path]
        return hb_font

    def _get_font_factor(self, face: Any, font_path: str | None = None) -> float:
        """
        Get Altium's GDI+ font factor.

                factor = units_per_em / (usWinAscent + usWinDescent)

                This is the same factor used in altium_ttf_metrics.py TrueTypeFont.get_factor()
        """
        if font_path is not None:
            cached = self._font_factor_cache.get(font_path)
            if cached is not None:
                return cached

        upem = face.units_per_EM

        # Prefer OS/2 win metrics (matches Altium/GDI+ for fonts where hhea
        # and OS/2 differ, e.g. Myriad Pro).
        if font_path:
            factor_source: tuple[float, Any] | None = None
            try:
                from .altium_ttf_metrics import get_font

                path, face_index = _font_file(font_path)
                ttf_font = get_font(path, face_index=face_index)
                ascender = float(getattr(ttf_font, "ascender", 0.0))
                descender = float(getattr(ttf_font, "descender", 0.0))
                cell_height = ascender + descender
                if cell_height > 0:
                    factor_source = (upem / cell_height, ttf_font)
            except Exception:
                pass
            if factor_source is not None:
                factor, ttf_font = factor_source
                self._font_factor_cache[font_path] = factor
                self._font_factor_source_digests[font_path] = getattr(
                    ttf_font, "source_sha256", None
                )
                return factor

        # Fallback to FreeType metrics if OS/2 parsing is unavailable.
        if font_path is not None:
            self._font_factor_source_digests[font_path] = self._face_source_digests.get(
                font_path
            )
        cell_height = face.ascender + abs(face.descender)
        if cell_height == 0:
            return 1.0
        factor = upem / cell_height
        if font_path is not None:
            self._font_factor_cache[font_path] = factor
        return factor

    def _gdi_cell_units(self, face: Any, font_path: str) -> float:
        """The GDI cell, usWinAscent + usWinDescent, in font units.

        Altium asks GDI for a cell height; GDI's cell is the
        win ascent plus descent even when the font sets USE_TYPO_METRICS, as
        Bunny does (a GDI replay gives tmAscent 1730 and tmDescent 430 at the
        2,160 pixel cap, the win metrics 1723 and 428 scaled).
        """
        cell = _gdi_cell_of_font(font_path)
        if cell > 0:
            return cell
        return face.units_per_EM / self._get_font_factor(face, font_path)

    def _render_single_line(
        self,
        line_text: str,
        font_path: str,
        face: Any,
        upem: int,
        scale: float,
        x_scale: float = 1.0,
        flatten_tolerance: float = 0.05,
        y_offset_mm: float = 0.0,
        *,
        anchor_to_ink_edge: bool = True,
        use_hb_positioning: bool = False,
        gdi_placement: GdiFontPlacement | None = None,
    ) -> tuple[list[list[GlyphPolygon]], float]:
        """
        Render a single line of text to polygon contours at the origin.

                Positioning modes:
                    use_hb_positioning=False:
                        Uses raw FreeType hmtx advances (no kerning), matching legacy
                        behavior tuned for Altium/PCB text paths.
                    use_hb_positioning=True:
                        Uses HarfBuzz glyph positions (advance + offsets), producing
                        browser-like spacing for schematic SVG polytext.

                Returns:
                    Tuple of (per-character polygon lists, advance_width_mm).
                    advance_width_mm is the total advance span in mm (used for
                    frame justification positioning to match GDI+ origin-based
                    alignment).
        """
        import freetype
        import uharfbuzz as hb

        hb_mod: Any = hb

        characters: list[list[GlyphPolygon]] = []
        if not line_text:
            return characters, 0.0

        line_cache_key = (
            font_path,
            line_text,
            round(float(scale), 12),
            round(float(x_scale), 12),
            round(float(flatten_tolerance), 12),
            round(float(y_offset_mm), 12),
            bool(anchor_to_ink_edge),
            bool(use_hb_positioning),
            gdi_placement,
        )
        cached_line = self._line_polygon_cache.get(line_cache_key)
        if cached_line is not None:
            cached_characters, cached_advance, cached_observation = cached_line
            if self._observe_nominal:
                self._nominal_observation = cached_observation
            return _copy_glyph_characters(cached_characters), cached_advance

        # Use HarfBuzz only for Unicode-to-glyph ID mapping (handles cmap, GSUB).
        # We do NOT use HarfBuzz's x_advance/x_offset/y_offset because GDI+
        # AddString does not apply GPOS positioning or kern table kerning.
        hb_font = self._get_hb_font(font_path, upem)
        buf = hb_mod.Buffer()
        buf.add_str(line_text)
        buf.guess_segment_properties()
        hb_mod.shape(hb_font, buf)
        glyph_infos = buf.glyph_infos
        glyph_positions = buf.glyph_positions

        if not glyph_infos:
            return characters, 0.0

        unit_to_ref = _REFERENCE_SIZE / float(upem)
        bold_ppem = _gdi_outline_bold_ppem(face, upem, gdi_placement)
        italic_shear = _gdi_italic_shear(face.get_format() == b"CFF", gdi_placement)

        cursor_x = 0.0
        if anchor_to_ink_edge:
            # The first glyph's GDI black box starts at the anchor (see
            # _gdi_black_box_left_ref).
            first_glyph_id = glyph_infos[0].codepoint
            face.load_glyph(first_glyph_id, _truetype_outline_load_flags(freetype))
            cursor_x = -_gdi_black_box_left_ref(
                face,
                upem,
                bold_ppem,
                italic_shear,
                _font_win_descent_units(font_path, int(face.face_index)),
            )

        # add_str uses scalar-index clusters (uharfbuzz0.56.1 add_utf32).
        # The observer's input limit is checked before rendering. This bounded
        # offset table changes no glyph selection or actual placement.
        observed = None
        utf8_offsets = []
        first_anchor = cursor_x
        if (
            self._observe_nominal
            and len(glyph_infos) <= 512
            and int(face.face_index) == 0
            and face.get_format() == b"TrueType"
            and len(self._font_data_cache[font_path]) <= 16 * 1024 * 1024
        ):
            offset = 0
            for char in line_text:
                utf8_offsets.append(offset)
                offset += len(char.encode("utf-8"))
            if all(0 <= int(info.cluster) < len(utf8_offsets) for info in glyph_infos):
                observed = []
        for i, info in enumerate(glyph_infos):
            glyph_id = info.codepoint
            pos = glyph_positions[i]

            # Load glyph outline
            face.load_glyph(glyph_id, _truetype_outline_load_flags(freetype))
            outline = face.glyph.outline

            if use_hb_positioning:
                # HarfBuzz positions are returned in font units (hb_font.scale=upem).
                # Convert to reference px so contour extraction remains stable.
                x_offset_ref = pos.x_offset * unit_to_ref
                y_offset_ref = pos.y_offset * unit_to_ref
                glyph_origin_x = cursor_x + x_offset_ref
                glyph_origin_y = y_offset_ref
                raw_advance = pos.x_advance * unit_to_ref
            else:
                # Raw advance from hmtx (no kerning) - linearHoriAdvance is
                # in 16.16 fixed-point at the face's current size.
                glyph_origin_x = cursor_x
                glyph_origin_y = 0.0
                raw_advance = face.glyph.linearHoriAdvance / 65536.0
                if gdi_placement is not None:
                    raw_advance = _gdi_glyph_advance_ref(
                        raw_advance, font_path, face, glyph_id, upem, gdi_placement
                    )

            char_polygons = []

            if outline.n_points > 0:
                cached_polygons = self._glyph_polygons_at_origin(
                    font_path,
                    glyph_id,
                    outline,
                    scale=scale,
                    x_scale=x_scale,
                    flatten_tolerance=flatten_tolerance,
                    bold_ppem=bold_ppem,
                    italic_shear=italic_shear,
                    clean_bold_contours=gdi_placement is not None
                    and gdi_placement.bold,
                    even_odd=gdi_placement is not None,
                )
                char_polygons = _translated_glyph_polygons(
                    cached_polygons,
                    dx_mm=glyph_origin_x * scale * x_scale,
                    dy_mm=glyph_origin_y * scale + y_offset_mm,
                )

            if observed is not None:
                observed.append(
                    NominalGlyphObservation(
                        glyph_id=int(glyph_id),
                        utf8_cluster=utf8_offsets[int(info.cluster)],
                        applied_origin_reference_px=(glyph_origin_x, glyph_origin_y),
                        applied_advance_reference_px=raw_advance,
                        control_left_reference_px=face.glyph.metrics.horiBearingX
                        / 64.0,
                        has_outline=outline.n_points > 0,
                    )
                )
            characters.append(char_polygons)
            cursor_x += raw_advance

        observation = None
        if observed is not None and (
            math.isfinite(scale)
            and scale > 0
            and math.isfinite(scale * x_scale)
            and scale * x_scale > 0
            and math.isfinite(first_anchor)
            and all(
                all(
                    math.isfinite(value)
                    for value in (
                        *glyph.applied_origin_reference_px,
                        glyph.applied_advance_reference_px,
                        glyph.control_left_reference_px,
                    )
                )
                for glyph in observed
            )
        ):
            observation = NominalRunObservation(
                text=line_text,
                face_index=int(face.face_index),
                units_per_em=upem,
                reference_size=_REFERENCE_SIZE,
                reference_scale_mm=(scale * x_scale, scale),
                flatten_tolerance_reference_px=flatten_tolerance,
                redundant_vertex_threshold_mm=_VERTEX_DEDUP_THRESHOLD_MM,
                first_control_anchor_reference_px=first_anchor,
                glyphs=tuple(observed),
            )
            self._nominal_observation = observation
        advance_width_mm = cursor_x * scale * x_scale
        self._line_polygon_cache[line_cache_key] = (
            _copy_glyph_characters(characters),
            advance_width_mm,
            observation,
        )
        return characters, advance_width_mm

    def _measure_text_advance_mm(
        self,
        text: str,
        font_path: str,
        face: Any,
        upem: int,
        scale: float,
        *,
        use_hb_positioning: bool = False,
        gdi_placement: GdiFontPlacement | None = None,
    ) -> float:
        """
        Measure total advance width of text in mm without generating polygons.

                Uses the same positioning mode as _render_single_line() so width
                measurements match rendered output exactly.
        """
        import freetype
        import uharfbuzz as hb

        hb_mod: Any = hb

        if not text:
            return 0.0

        hb_font = self._get_hb_font(font_path, upem)
        buf = hb_mod.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb_mod.shape(hb_font, buf)

        cursor_x = 0.0
        if use_hb_positioning:
            unit_to_ref = _REFERENCE_SIZE / float(upem)
            for pos in buf.glyph_positions:
                cursor_x += pos.x_advance * unit_to_ref
        else:
            for info in buf.glyph_infos:
                glyph_id = info.codepoint
                # Match _render_single_line() exactly: linearHoriAdvance is 16.16.
                face.load_glyph(glyph_id, _truetype_outline_load_flags(freetype))
                advance = face.glyph.linearHoriAdvance / 65536.0
                if gdi_placement is not None:
                    advance = _gdi_glyph_advance_ref(
                        advance, font_path, face, glyph_id, upem, gdi_placement
                    )
                cursor_x += advance

        return cursor_x * scale

    def gdi_font_placement(
        self,
        font_name: str,
        height_units: int,
        *,
        is_bold: bool,
        is_italic: bool,
        font_resolver: FontPathResolver | None = None,
    ) -> GdiFontPlacement | None:
        """
        Return Altium's GDI layout of a PCB TrueType text, or None when the
        font does not resolve.

            The cell is the font's win ascent plus descent, requested at
            ``height_units // 100`` pixels up to the display cap, and each
            advance is a whole pixel (GetGlyphOutlineW). ``height_units`` is in
            1/10000 mil. GDI simulates a bold the drawn face is too light for
            and an italic it does not have (Altium sets lfWeight and lfItalic).
        """
        font_path, face, upem, _ = self._resolve_render_font(
            font_name,
            height_mm=_units_to_mm(height_units),
            is_bold=is_bold,
            is_italic=is_italic,
            font_resolver=font_resolver,
        )
        if font_path is None or face is None:
            return None
        cell_units = round(self._gdi_cell_units(face, font_path))
        pixel_height, units_per_pixel = _gdi_font_request(height_units)
        face_index = int(face.face_index)
        return GdiFontPlacement(
            cell_units,
            0,
            pixel_height=pixel_height,
            pcb_units_per_pixel=units_per_pixel,
            has_vdmx=_font_has_vdmx(font_path, face_index),
            bold=is_bold,
            font_path=_font_file(font_path)[0],
            face_index=_font_file(font_path)[1],
            italic=is_italic,
            face_weight=_face_weight(face, font_path),
            face_italic=_font_is_italic(font_path, face_index),
        )

    def observe_nominal_render(
        self,
        text: str,
        font_name: str = "Arial",
        height_mm: float = 1.524,
        x_mm: float = 0.0,
        y_mm: float = 0.0,
        rotation: float = 0.0,
        is_mirrored: bool = False,
        is_bold: bool = False,
        is_italic: bool = False,
        x_scale: float = 1.0,
        flatten_tolerance: float = 0.05,
        justification: int = 3,
        frame_width_mm: float = 0.0,
        frame_height_mm: float = 0.0,
        is_inverted: bool = False,
        inverted_margin_mm: float = 0.0,
        anchor_to_ink_edge: bool | None = None,
        font_resolver: FontPathResolver | None = None,
        use_hb_positioning: bool = False,
        gdi_placement: GdiFontPlacement | None = None,
    ) -> tuple[TextPolygonResult, NominalRunObservation | None]:
        """Inspect ONE actual render; absence is unsupported, never a pass.

        The unchanged Source renderer is not newly work-budget certified.
        Existing exact font_sources accompanies the returned result. A cache
        entry predating observation has no evidence and is not reconstructed.
        """
        if len(text) > 512 or len(text.encode("utf-8")) > 2048:
            raise ValueError("observation input bound")
        if (
            not all(
                math.isfinite(value)
                for value in (
                    height_mm,
                    x_mm,
                    y_mm,
                    rotation,
                    x_scale,
                    flatten_tolerance,
                    frame_width_mm,
                    frame_height_mm,
                    inverted_margin_mm,
                )
            )
            or height_mm <= 0
            or x_scale <= 0
            or flatten_tolerance <= 0
        ):
            raise ValueError("observation finite render quantities")
        if any(char in text for char in ("\r", "\n", "\u2028", "\u2029")) or (
            frame_width_mm > 0
            or frame_height_mm > 0
            or is_inverted
            or use_hb_positioning
            or gdi_placement is not None
            or anchor_to_ink_edge is False
        ):
            raise ValueError("observation render profile")
        if self._observe_nominal:
            raise RuntimeError("nested nominal observation")
        previous = self._nominal_observation
        self._observe_nominal = True
        self._nominal_observation = None
        try:
            result = self.render(
                text=text,
                font_name=font_name,
                height_mm=height_mm,
                x_mm=x_mm,
                y_mm=y_mm,
                rotation=rotation,
                is_mirrored=is_mirrored,
                is_bold=is_bold,
                is_italic=is_italic,
                x_scale=x_scale,
                flatten_tolerance=flatten_tolerance,
                justification=justification,
                frame_width_mm=frame_width_mm,
                frame_height_mm=frame_height_mm,
                is_inverted=is_inverted,
                inverted_margin_mm=inverted_margin_mm,
                anchor_to_ink_edge=anchor_to_ink_edge,
                font_resolver=font_resolver,
                use_hb_positioning=use_hb_positioning,
                gdi_placement=gdi_placement,
            )
            observation = self._nominal_observation
            sources = result.font_sources
            if (
                sources is None
                or not sources.outline_sha256
                or sources.outline_sha256 != sources.shaping_sha256
                or sources.outline_sha256 != sources.metrics_sha256
                or (observation is not None and observation.face_index != 0)
            ):
                observation = None
            return result, observation
        finally:
            self._observe_nominal = False
            self._nominal_observation = previous

    def render(
        self,
        text: str,
        font_name: str = "Arial",
        height_mm: float = 1.524,
        x_mm: float = 0.0,
        y_mm: float = 0.0,
        rotation: float = 0.0,
        is_mirrored: bool = False,
        is_bold: bool = False,
        is_italic: bool = False,
        x_scale: float = 1.0,
        flatten_tolerance: float = 0.05,
        justification: int = 3,
        frame_width_mm: float = 0.0,
        frame_height_mm: float = 0.0,
        is_inverted: bool = False,
        inverted_margin_mm: float = 0.0,
        anchor_to_ink_edge: bool | None = None,
        font_resolver: FontPathResolver | None = None,
        use_hb_positioning: bool = False,
        gdi_placement: GdiFontPlacement | None = None,
    ) -> TextPolygonResult:
        """
        Render TrueType text to polygon contours.
        """
        result = TextPolygonResult()
        if not text:
            return result

        font_path, face, upem, scale = self._resolve_render_font(
            font_name,
            height_mm=height_mm,
            is_bold=is_bold,
            is_italic=is_italic,
            font_resolver=font_resolver,
        )
        if font_path is None or face is None:
            return result
        self._line_spacing_source_digests.pop(font_path, None)
        if gdi_placement is not None:
            if gdi_placement.cell_units <= 0 or not math.isfinite(
                gdi_placement.origin_x_units
            ):
                raise ValueError("GDI font placement needs finite positive metrics.")
            if gdi_placement.pixel_height is not None:
                source_scale = gdi_placement.pcb_units_per_pixel
                if source_scale is None:
                    raise ValueError("GDI pixel placement needs a source scale.")
                height_mm = gdi_placement.pixel_height * source_scale * 0.00000254
            scale = height_mm * upem / gdi_placement.cell_units / _REFERENCE_SIZE

        choice = self._font_choice(font_name, is_bold, is_italic, font_resolver)
        line_font = _LineFont(
            font_path,
            face,
            upem,
            scale,
            x_scale,
            flatten_tolerance,
            use_hb_positioning,
            gdi_placement,
            gdi_wrap_family=self._gdi_wrap_family(choice, font_resolver),
            is_bold=is_bold,
            is_italic=is_italic,
            height_mm=height_mm,
        )
        lines = self._resolved_render_lines(
            text,
            line_font,
            frame_width_mm=frame_width_mm,
            frame_height_mm=frame_height_mm,
            frame_margin_mm=inverted_margin_mm,
        )
        if frame_width_mm > 0 and frame_height_mm > 0:
            result.characters = self._framed_true_type_characters(
                lines,
                line_font,
                justification=justification,
                frame_width_mm=frame_width_mm,
                frame_height_mm=frame_height_mm,
                margin_mm=inverted_margin_mm,
            )
        else:
            self._render_true_type_lines(
                result,
                lines,
                font_path,
                face,
                upem,
                scale,
                height_mm=height_mm,
                x_scale=x_scale,
                flatten_tolerance=flatten_tolerance,
                anchor_to_ink_edge=self._effective_anchor_to_ink_edge(
                    anchor_to_ink_edge,
                    frame_width_mm=frame_width_mm,
                    frame_height_mm=frame_height_mm,
                ),
                use_hb_positioning=use_hb_positioning,
                gdi_placement=gdi_placement,
            )
        origin_shift = (
            -gdi_placement.origin_x_units * height_mm / gdi_placement.cell_units
            if gdi_placement is not None
            else 0.0
        )
        if gdi_placement is not None:
            _translate_text_polygons(result.characters, origin_shift, 0.0)

        if is_inverted:
            # The glyphs are cut from the frame or inverted rectangle, and a
            # glyph larger than it is clipped to it: Altium draws the
            # rectangle less the glyphs and nothing outside it.
            framed = frame_width_mm > 0 and frame_height_mm > 0
            result = _apply_knockout_transform(
                result,
                inverted_margin_mm,
                frame_width_mm,
                frame_height_mm,
                clip_to_frame=True,
                space_extent=(
                    None
                    if framed
                    else self._space_extent(lines, line_font, origin_shift)
                ),
            )

        if rotation != 0.0 or x_mm != 0.0 or y_mm != 0.0 or is_mirrored:
            _apply_global_transform(result, x_mm, y_mm, rotation, is_mirrored)

        result.font_sources = self._font_sources(
            font_path,
            upem,
            external_metrics=self._placement_is_external(gdi_placement, font_path),
        )
        result.font = self._font_choice(font_name, is_bold, is_italic, font_resolver)
        return result

    def _placement_is_external(
        self, placement: GdiFontPlacement | None, font_path: str
    ) -> bool:
        """Whether a placement is another font's, or made elsewhere, so the
        drawn font is not its metrics' source: it names no font file, or
        another (GdiFontPlacement.font_path)."""

        if placement is None:
            return False
        path, face_index = _font_file(font_path)
        return placement.font_path != path or placement.face_index != face_index

    def _font_sources(
        self, font_path: str, upem: int, *, external_metrics: bool
    ) -> TextFontSources | None:
        outline = self._face_source_digests.get(font_path)
        shaping = self._hb_source_digests.get((font_path, upem))
        if outline is None or shaping is None:
            return None
        metrics = self._font_factor_source_digests.get(font_path)
        if external_metrics or (
            font_path in self._line_spacing_source_digests
            and self._line_spacing_source_digests[font_path] != metrics
        ):
            metrics = None
        return TextFontSources(outline, shaping, metrics)

    def _font_choice(
        self,
        font_name: str,
        is_bold: bool,
        is_italic: bool,
        font_resolver: FontPathResolver | None,
    ) -> TrueTypeFontChoice:
        """A family and style's choice (``choose_truetype_font`` under this
        renderer's policy and installed fonts), chosen once per resolver."""
        key = (
            font_name,
            bool(is_bold),
            bool(is_italic),
            id(font_resolver) if font_resolver is not None else None,
        )
        choice = self._font_choices.get(key)
        if choice is None:
            choice = choose_truetype_font(
                font_name,
                bool(is_bold),
                bool(is_italic),
                font_resolver,
                font_policy=self._font_policy,
                installed_fonts=self._installed_fonts,
            )
            self._font_choices[key] = choice
        return choice

    def _resolve_render_font(
        self,
        font_name: str,
        *,
        height_mm: float,
        is_bold: bool,
        is_italic: bool,
        font_resolver: FontPathResolver | None,
    ) -> tuple[str | None, object | None, int, float]:
        choice = self._font_choice(font_name, is_bold, is_italic, font_resolver)
        font_path = (
            None if choice.path is None else _font_key(choice.path, choice.face_index)
        )
        if font_path is None:
            # The font report carries the outcome (text_font_missing).
            log.debug(
                "Font not found: %s (bold=%s, italic=%s)",
                font_name,
                is_bold,
                is_italic,
            )
            return None, None, 0, 0.0

        face = self._get_face(font_path)
        upem = face.units_per_EM or 2048
        factor = self._get_font_factor(face, font_path)
        em_size_mm = height_mm * factor
        scaler = _REFERENCE_SIZE * 64
        face.set_char_size(0, scaler, _REFERENCE_DPI, 0)
        scale = em_size_mm / _REFERENCE_SIZE
        return font_path, face, upem, scale

    def _gdi_glyph_run(
        self,
        text: str,
        font_name: str,
        height_mm: float,
        font_resolver: FontPathResolver | None,
    ) -> list[tuple[list[GlyphPolygon], int]] | None:
        """
        Return each character's glyph at its pen origin and its advance in units.

            Follows Altium's GDI glyph reads: the
            cell height comes from _gdi_font_request, GDI scales outlines by a
            whole-pixel em (ppem), and GetGlyphOutlineW rounds each advance
            (gmCellIncX) to whole pixels. GDI also hints the outline; these
            outlines stay unhinted.
        """
        font_path, face, upem, _ = self._resolve_render_font(
            font_name,
            height_mm=height_mm,
            is_bold=False,
            is_italic=False,
            font_resolver=font_resolver,
        )
        if font_path is None or face is None:
            return None
        cell_units = self._gdi_cell_units(face, font_path)
        pixel_height, units_per_pixel = _gdi_font_request(_mm_to_units(height_mm))
        ppem = _gdi_em(
            pixel_height,
            upem,
            round(cell_units),
            _font_has_vdmx(font_path, int(face.face_index)),
        )
        pixel_mm = _units_to_mm(units_per_pixel)
        scale = ppem * pixel_mm / _REFERENCE_SIZE
        run: list[tuple[list[GlyphPolygon], int]] = []
        for ch in text:
            characters, advance_mm = self._render_single_line(
                ch, font_path, face, upem, scale, anchor_to_ink_edge=False
            )
            polygons = [polygon for polys in characters for polygon in polys]
            pixels = math.floor(advance_mm / pixel_mm + 0.5)
            run.append((polygons, pixels * units_per_pixel))
        return run

    def _effective_anchor_to_ink_edge(
        self,
        anchor_to_ink_edge: bool | None,
        *,
        frame_width_mm: float,
        frame_height_mm: float,
    ) -> bool:
        if anchor_to_ink_edge is not None:
            return bool(anchor_to_ink_edge)
        return not (frame_width_mm > 0 and frame_height_mm > 0)

    def _gdi_wrap_family(
        self,
        choice: TrueTypeFontChoice,
        font_resolver: FontPathResolver | None,
    ) -> str | None:
        """The Windows GDI family name to measure framed TrueType candidate lines
        with, or None to use the unhinted outline fallback."""
        from ._altium_font_mapping import EmbeddedFontResolver

        if sys.platform != "win32":
            return None
        is_board = isinstance(font_resolver, EmbeddedFontResolver)
        if font_resolver is not None and not is_board:
            return None
        if choice.drawn_from != "installed_file" or choice.altium.kind == "default":
            return None
        installed = font_resolver.installed_fonts if is_board else self._installed_fonts
        if not _installed_allows_gdi_wrap(installed, choice.path):
            return None
        return "Arial" if choice.replaced_reason is not None else choice.family

    def _resolved_render_lines(
        self,
        text: str,
        font: _LineFont,
        *,
        frame_width_mm: float,
        frame_height_mm: float,
        frame_margin_mm: float,
    ) -> list[str]:
        """A text's lines: a frame's paragraphs word-wrapped as a stroke
        frame's are (``_wrap_frame_to_width``), each line measured by Windows
        GDI's hinted outline extent when available (else unhinted ink plus the
        two-pixel fallback allowance), in any frame height and to the frame's
        width less its side margins; an unframed text's lines as written."""

        if frame_width_mm <= 0 or frame_height_mm <= 0:
            return text.replace("\r\n", "\n").split("\n")
        width_units = _mm_to_units(
            _frame_wrap_width_mm(frame_width_mm, frame_height_mm, frame_margin_mm)
        )
        gdi_widths = _gdi_wrap_glyphs(text, font)
        if gdi_widths is not None:
            glyphs, units_per_pixel = gdi_widths
            return _wrap_frame_to_width(
                text,
                lambda line: _gdi_line_width_units(
                    line, glyphs, units_per_pixel, font.x_scale
                ),
                width_units,
            )
        return _wrap_frame_to_width(
            text,
            lambda line: self._ink_width_units(line, font),
            width_units + _hinted_ink_allowance_units(font.gdi_placement),
        )

    def _ink_width_units(self, line: str, font: _LineFont) -> int:
        """How wide a TrueType line's ink is, in internal units: its glyph
        outlines' extent, spaces drawing nothing (the Text's rectangle that
        Altium measures a candidate line by; the Texts6 record notes, "Word wrap")."""

        chars, _ = self._render_single_line(
            line,
            font.path,
            font.face,
            font.upem,
            font.scale,
            font.x_scale,
            font.flatten_tolerance,
            anchor_to_ink_edge=True,
            use_hb_positioning=font.use_hb_positioning,
            gdi_placement=font.gdi_placement,
        )
        xs = [
            px for char_polys in chars for poly in char_polys for px, _ in poly.outline
        ]
        if not xs:
            return 0
        return _mm_to_units(max(xs) - min(xs))

    def _ttf_line_spacing_mm(self, font_path: str, height_mm: float) -> float:
        from .altium_ttf_metrics import get_font

        path, face_index = _font_file(font_path)
        try:
            font = get_font(path, face_index=face_index)
            spacing = font.get_pcb_line_spacing(height_mm)
        except Exception:
            self._line_spacing_source_digests[font_path] = None
            return height_mm
        self._line_spacing_source_digests[font_path] = getattr(
            font, "source_sha256", None
        )
        return spacing

    def _render_true_type_lines(
        self,
        result: TextPolygonResult,
        lines: list[str],
        font_path: str,
        face: object,
        upem: int,
        scale: float,
        *,
        height_mm: float,
        x_scale: float,
        flatten_tolerance: float,
        anchor_to_ink_edge: bool,
        use_hb_positioning: bool,
        gdi_placement: GdiFontPlacement | None = None,
    ) -> None:
        """Render an unframed text's lines, one line spacing apart."""
        line_spacing_mm = (
            self._ttf_line_spacing_mm(font_path, height_mm) if len(lines) > 1 else 0.0
        )
        n_lines = len(lines)
        for line_idx, line_text in enumerate(lines or [""]):
            chars, _ = self._render_single_line(
                line_text,
                font_path,
                face,
                upem,
                scale,
                x_scale,
                flatten_tolerance,
                line_spacing_mm * (n_lines - 1 - line_idx),
                anchor_to_ink_edge=anchor_to_ink_edge,
                use_hb_positioning=use_hb_positioning,
                gdi_placement=gdi_placement,
            )
            result.characters.extend(chars)

    def _line_box(self, line: str, font: _LineFont) -> _FramedLine:
        """A framed line drawn from its anchor, and Altium's box of it.

        The line is drawn with its first glyph's black box at x 0 and its
        baseline at y 0 (the line Text's X and Y). Its box is the glyphs' ink,
        each space's advance and the anchor itself: Altium's multiline text
        aligns a line by its bounding rectangle (left by ``X - left``, centre
        by the rectangle's width, right by ``right - X``) and stacks lines by
        its height above and below the baseline. A line whose ink lies above
        the baseline has no depth below it.
        """
        chars, _ = self._render_single_line(
            line,
            font.path,
            font.face,
            font.upem,
            font.scale,
            font.x_scale,
            font.flatten_tolerance,
            anchor_to_ink_edge=True,
            use_hb_positioning=font.use_hb_positioning,
            gdi_placement=font.gdi_placement,
        )
        xs = [0.0]
        ys = [0.0]
        for char_polys in chars:
            for poly in char_polys:
                xs.extend(px for px, _ in poly.outline)
                ys.extend(py for _, py in poly.outline)
        # Trailing spaces add nothing: Altium right-aligns a line with a
        # trailing space by its last glyph's ink on the frame's right edge and
        # centres it by its ink.
        for pen, advance in self._space_spans(line.rstrip(" ") or line, font):
            xs.extend((pen, pen + advance))
        clearance = max(0.0, min(ys[1:], default=0.0))
        return _FramedLine(chars, min(xs), min(ys), max(xs), max(ys), clearance)

    def _space_extent(
        self, lines: list[str], font: _LineFont, shift_mm: float
    ) -> tuple[float, float] | None:
        """How far an unframed Text's spaces reach along its lines, in mm.

        Altium's text bounding rectangle widens a Text's box over each space
        from its pen to its pen plus its advance, leading and trailing spaces
        included, and leaves the box's height to the glyphs: an inverted Text's
        knockout spans its spaces.
        """
        spans = [span for line in lines for span in self._space_spans(line, font)]
        if not spans:
            return None
        return (
            min(pen for pen, _ in spans) + shift_mm,
            max(pen + advance for pen, advance in spans) + shift_mm,
        )

    def _space_spans(self, line: str, font: _LineFont) -> list[tuple[float, float]]:
        """Each space's pen and advance in mm, as _render_single_line places it."""
        import freetype
        import uharfbuzz as hb

        hb_mod: Any = hb
        if " " not in line:
            return []
        face: Any = font.face
        buf = hb_mod.Buffer()
        buf.add_str(line)
        buf.guess_segment_properties()
        hb_mod.shape(self._get_hb_font(font.path, font.upem), buf)
        infos = buf.glyph_infos
        if not infos:
            return []
        face.load_glyph(infos[0].codepoint, _truetype_outline_load_flags(freetype))
        # The first glyph's black box as _render_single_line anchors it,
        # slanted with GDI's simulated italic.
        cursor = -_gdi_black_box_left_ref(
            face,
            font.upem,
            _gdi_outline_bold_ppem(face, font.upem, font.gdi_placement),
            _gdi_italic_shear(face.get_format() == b"CFF", font.gdi_placement),
            _font_win_descent_units(font.path, int(face.face_index)),
        )
        mm_per_ref = font.scale * font.x_scale
        spans = []
        for info, pos in zip(infos, buf.glyph_positions, strict=True):
            face.load_glyph(info.codepoint, _truetype_outline_load_flags(freetype))
            if font.use_hb_positioning:
                advance = pos.x_advance * _REFERENCE_SIZE / float(font.upem)
            else:
                advance = face.glyph.linearHoriAdvance / 65536.0
                if font.gdi_placement is not None:
                    advance = _gdi_glyph_advance_ref(
                        advance,
                        font.path,
                        face,
                        info.codepoint,
                        font.upem,
                        font.gdi_placement,
                    )
            if 0 <= info.cluster < len(line) and line[info.cluster] == " ":
                spans.append((cursor * mm_per_ref, advance * mm_per_ref))
            cursor += advance
        return spans

    def _line_gap_mm(self, font: _LineFont) -> float:
        """Altium's gap between framed lines: 0.2 of an "E"'s box height.

        Altium measures a Text holding "E" (its bounding rectangle's top
        less its bottom) and keeps ``Round(0.2 * height)`` internal units
        between consecutive lines' boxes.
        """
        chars, _ = self._render_single_line(
            "E",
            font.path,
            font.face,
            font.upem,
            font.scale,
            font.x_scale,
            font.flatten_tolerance,
            anchor_to_ink_edge=True,
            use_hb_positioning=font.use_hb_positioning,
            gdi_placement=font.gdi_placement,
        )
        ys = [
            py for char_polys in chars for poly in char_polys for _, py in poly.outline
        ]
        if not ys:
            return 0.0
        height_units = (max(0.0, max(ys)) - min(ys)) / _units_to_mm(1)
        return _units_to_mm(round(0.2 * height_units))

    def _framed_true_type_characters(
        self,
        lines: list[str],
        font: _LineFont,
        *,
        justification: int,
        frame_width_mm: float,
        frame_height_mm: float,
        margin_mm: float,
    ) -> list[list[GlyphPolygon]]:
        """Lay out a framed TrueType text as Altium's multiline text object.

        Each line is its own Text (the Texts6 record notes, "Multiline Text
        Frames"), boxed by ``_line_box`` and placed by
        ``_frame_line_anchors``.
        """
        drawn: list[_FramedLine] = []
        boxes: list[_FrameLineBox] = []
        for line in lines:
            box = self._line_box(line, font)
            measured_text, blank = _frame_measured_text(line)
            measured = (
                box if measured_text == line else self._line_box(measured_text, font)
            )
            drawn.append(box)
            boxes.append(
                _FrameLineBox(
                    box.left,
                    box.right,
                    box.top,
                    box.bottom,
                    measured.top,
                    measured.bottom,
                    blank,
                    measured.clearance,
                )
            )
        anchors = _frame_line_anchors(
            boxes,
            gap_mm=self._line_gap_mm(font),
            justification=justification,
            frame_width_mm=frame_width_mm,
            frame_height_mm=frame_height_mm,
            margin_mm=margin_mm,
        )
        characters: list[list[GlyphPolygon]] = []
        for box, (dx, baseline) in zip(drawn, anchors, strict=True):
            _translate_text_polygons(box.characters, dx, baseline)
            characters.extend(box.characters)
        return characters


def _frame_alignment_components(justification: int) -> tuple[int, int]:
    if justification <= 0:
        return 0, 2
    return (justification - 1) // 3, (justification - 1) % 3


# Characters that make a framed line blank: a line of only
# these, or an empty one, is measured with them replaced.
_FRAME_BLANK_CHARACTERS = frozenset(" ,~")


def _frame_paragraphs(text: str) -> list[str]:
    """A frame's lines as Altium splits its text.

    CR, LF or CR LF ends a line. A line with nothing in it becomes a single
    space, and a break at the end of the text starts no line: "HHH\\r\\n" is
    one line and "HHH\\r\\n\\r\\nHHH" three, the middle one a space.
    """
    lines: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        index += 1
        if character not in "\r\n":
            current.append(character)
            continue
        lines.append("".join(current) or " ")
        current = []
        if character == "\r" and index < len(text) and text[index] == "\n":
            index += 1
    if current:
        lines.append("".join(current))
    return lines


# The characters Altium's frame tokenizer cuts a paragraph's words at, each
# a token of its own: tab and space.
_FRAME_WORD_BREAKS = frozenset(" \t")


def _frame_tokens(paragraph: str) -> list[str]:
    """A paragraph's words and the single spaces and tabs between them."""

    tokens: list[str] = []
    word = ""
    for character in paragraph:
        if character not in _FRAME_WORD_BREAKS:
            word += character
            continue
        if word:
            tokens.append(word)
        tokens.append(character)
        word = ""
    if word:
        tokens.append(word)
    return tokens


def _delphi_trimmed(text: str, *, keep_leading: bool) -> str:
    """Altium's trim, or its right trim with ``keep_leading``: every character
    up to a space off the ends."""

    end = len(text)
    while end and text[end - 1] <= " ":
        end -= 1
    start = 0
    while not keep_leading and start < end and text[start] <= " ":
        start += 1
    return text[start:end]


def _wrap_frame_paragraphs(
    text: str, measure: Callable[[str], int], width_units: int
) -> list[str]:
    """A frame's lines: its paragraphs (``_frame_paragraphs``) word-wrapped
    as Altium wraps them, in a frame whose lines are ``width_units`` wide
    (internal units).

    Altium hands the text to the wrapper with the frame's width less its
    side margins and the Text's WordWrap flag (set with Multiline, and the
    Text not a barcode); no frame height enters it (the Texts6 record
    notes, "Word wrap"). The wrapper keeps one line buffer for the whole
    text. A paragraph of spaces alone is a line as it is. Otherwise each of
    its tokens (``_frame_tokens``) is added to the buffer; when ``measure`` of
    the buffer with the token would pass the width, the buffer is first ended
    as a line, unless it is blank.
    A word wider than the frame so stays whole on a line of its own. Ending
    the buffer keeps the paragraph's first line's leading
    spaces (a right trim) and trims later lines at both ends; a
    blank buffer is not ended and carries into the next paragraph, so
    "A\\r\\n\\t\\r\\nB" is "A" and "\\tB". The paragraph's end ends the buffer.
    """

    lines: list[str] = []
    buffer = ""
    first_line = False

    def end_line() -> None:
        nonlocal buffer, first_line
        if not _delphi_trimmed(buffer, keep_leading=False):
            return
        lines.append(_delphi_trimmed(buffer, keep_leading=first_line))
        buffer = ""
        first_line = False

    for paragraph in _frame_paragraphs(text):
        if paragraph and all(character == " " for character in paragraph):
            lines.append(paragraph)
        else:
            first_line = True
            for token in _frame_tokens(paragraph):
                if measure(buffer + token) > width_units:
                    end_line()
                buffer += token
        end_line()
    return lines


def _wrap_frame_to_width(
    text: str, measure: Callable[[str], int], width_units: int
) -> list[str]:
    """Word-wrap ``text`` into a frame of ``width_units`` internal units,
    honoring Altium's overflowing-word frame-width growth.

    After Altium's first wrap pass, if any resulting line (such as a single
    unbreakable word wider than the frame) exceeds ``width_units``, Altium
    widens the frame in place to that widest line so the subsequent layout
    wraps remaining lines to that widened width.
    """
    lines = _wrap_frame_paragraphs(text, measure, width_units)
    widest = max((measure(line) for line in lines), default=0)
    if widest > width_units:
        return _wrap_frame_paragraphs(text, measure, widest)
    return lines


def _installed_allows_gdi_wrap(
    installed: InstalledFonts | None, choice_path: str | None
) -> bool:
    """Whether ``installed`` draws from this machine's GDI fonts rather than a
    standard/recorded list or caller-supplied file."""
    if installed is None:
        return True
    if installed.kind != "standard and this machine":
        return False
    return choice_path is None or not installed.gives_file(choice_path)


def _gdi_wrap_cell(font: _LineFont) -> tuple[int, int]:
    """Altium's GDI pixel cell height and PCB units per pixel for ``font``."""
    placement = font.gdi_placement
    if (
        placement is not None
        and placement.pixel_height is not None
        and placement.pcb_units_per_pixel is not None
    ):
        return placement.pixel_height, placement.pcb_units_per_pixel
    return _gdi_font_request(_mm_to_units(font.height_mm))


def _gdi_wrap_glyphs(
    text: str, font: _LineFont
) -> tuple[dict[str, GdiGlyphWidth], int] | None:
    """Windows GDI hinted glyph widths and PCB units per pixel for measuring
    framed TrueType candidate lines, or None to fall back to unhinted ink."""
    if font.use_hb_positioning or font.gdi_wrap_family is None:
        return None
    pixel_height, units_per_pixel = _gdi_wrap_cell(font)
    if pixel_height <= 0 or units_per_pixel <= 0:
        return None
    weight = 700 if font.is_bold else 400
    chars = text.replace("\r", "").replace("\n", "") + " "
    glyphs = gdi_glyph_widths(
        font.gdi_wrap_family, pixel_height, weight, font.is_italic, chars
    )
    return None if glyphs is None else (glyphs, units_per_pixel)


def _gdi_char_span(ch: str, glyph: GdiGlyphWidth, pen: int) -> tuple[int, int] | None:
    """Horizontal GDI pixel interval contributed by ``ch`` at ``pen``, if any."""
    if ch == " ":
        return pen, pen + glyph.advance_x
    if glyph.min_x is not None and glyph.max_x is not None:
        return pen + glyph.min_x, pen + glyph.max_x
    return None


def _gdi_line_width_units(
    line: str,
    glyphs: dict[str, GdiGlyphWidth],
    units_per_pixel: int,
    x_scale: float,
) -> int:
    """Candidate line width in internal units from Windows GDI's hinted
    ``GetGlyphOutlineW(GGO_NATIVE)`` outlines and ``gmCellIncX`` advances."""
    if not line.strip():
        return 0
    pen = 0
    spans: list[tuple[int, int]] = []
    for ch in line:
        glyph = glyphs.get(ch)
        if glyph is None:
            continue
        span = _gdi_char_span(ch, glyph, pen)
        if span is not None:
            spans.append(span)
        pen += glyph.advance_x
    if not spans:
        return 0
    raw = (max(hi for _, hi in spans) - min(lo for lo, _ in spans)) * units_per_pixel
    return raw if abs(x_scale - 1.0) < 1e-12 else round(raw * x_scale)


def _hinted_ink_allowance_units(gdi_placement: GdiFontPlacement | None) -> int:
    """Unhinted fallback allowance in internal units: two pixels of the text's
    GDI cell.

    Used only when Windows GDI ``GetGlyphOutlineW(GGO_NATIVE)`` measurement is
    unavailable (non-Windows hosts, non-machine font lists, embedded records,
    stand-in faces, or HarfBuzz positioning). On Windows with an installed
    machine face, candidate lines are measured directly from GDI's hinted
    outlines with zero allowance.
    """

    if gdi_placement is None or gdi_placement.pcb_units_per_pixel is None:
        return 0
    return 2 * gdi_placement.pcb_units_per_pixel


def _frame_wrap_width_mm(
    frame_width_mm: float, frame_height_mm: float, margin_mm: float
) -> float:
    """A frame's width less its side margins, which apply only to a frame
    wider and taller than twice the margin (as ``_frame_line_anchors``)."""

    if (
        margin_mm > 0
        and frame_width_mm > 2.0 * margin_mm
        and frame_height_mm > 2.0 * margin_mm
    ):
        return frame_width_mm - 2.0 * margin_mm
    return frame_width_mm


def _frame_measured_text(line: str) -> tuple[str, bool]:
    """The string Altium measures a framed line by, and whether it is blank.

    Altium measures each line on a copy of its Text. A blank line (only
    spaces, commas and tildes) is measured with each space and
    tilde as "E" and each comma as "I,"; any other line with its commas and
    tildes as spaces, so they neither raise nor lower it.
    """
    if all(character in _FRAME_BLANK_CHARACTERS for character in line):
        return line.replace(" ", "E").replace(",", "I,").replace("~", "E"), True
    return line.replace(",", " ").replace("~", " "), False


@dataclass(frozen=True)
class _FrameLineBox:
    """A framed line's box about its anchor (X, baseline), in mm.

    ``left``, ``right``, ``top`` and ``bottom`` are the drawn line's own box;
    ``measured_top`` and ``measured_bottom`` are the box of the string Altium
    measures it by (``_frame_measured_text``). ``clearance`` is how far a
    TrueType line's measured ink lies above its baseline (0 for stroke text).
    """

    left: float
    right: float
    top: float
    bottom: float
    measured_top: float
    measured_bottom: float
    blank: bool
    clearance: float = 0.0


def _frame_line_anchors(
    boxes: list[_FrameLineBox],
    *,
    gap_mm: float,
    justification: int,
    frame_width_mm: float,
    frame_height_mm: float,
    margin_mm: float,
) -> list[tuple[float, float]]:
    """Each framed line's anchor (x, baseline) from the frame's lower left.

    Altium's multiline text (the Texts6 record notes, "Multiline Text Frames"): a line's
    height is its measured box's top above the baseline and its depth the
    box's bottom below it, none when the box lies above the baseline. Lines
    stack from the top, ``gap_mm`` apart.
    The block is every line's height and depth, the last line's own box
    when it is not blank, and the gaps; it sits at the top or
    bottom margin or is centred, and a top aligned or centred block taller
    than the frame keeps its top at the top margin. A line is
    placed by its own box: its left at the left margin, its box centred, or
    its right at the right margin. The margin applies only to
    a frame wider and taller than twice the margin.

    A frame of one TrueType line centred top to bottom is centred by the line's
    ink box lowered onto the baseline: a "-", "+" or "'" sits its ink's
    clearance above the frame's middle, whereas other alignments and every
    line of a taller frame keep the box above.
    """
    if not boxes:
        return []
    if not (
        margin_mm > 0
        and frame_width_mm > 2.0 * margin_mm
        and frame_height_mm > 2.0 * margin_mm
    ):
        margin_mm = 0.0
    h_align, v_align = _frame_alignment_components(justification)
    if len(boxes) == 1 and v_align == 1 and boxes[0].clearance > 0:
        lone = boxes[0]
        lowered = replace(
            lone,
            top=lone.top - lone.clearance,
            measured_top=lone.measured_top - lone.clearance,
            clearance=0.0,
        )
        dx, baseline = _frame_line_anchors(
            [lowered],
            gap_mm=gap_mm,
            justification=justification,
            frame_width_mm=frame_width_mm,
            frame_height_mm=frame_height_mm,
            margin_mm=margin_mm,
        )[0]
        return [(dx, baseline)]

    def depth(box: _FrameLineBox) -> float:
        return max(0.0, -box.measured_bottom)

    last = boxes[-1]
    block = sum(box.measured_top + depth(box) for box in boxes[:-1])
    block += gap_mm * (len(boxes) - 1)
    if last.blank or last.measured_bottom > 0:
        block += last.measured_top + depth(last)
    else:
        block += last.top - last.bottom
    # A block taller than the frame keeps its top at the top margin and
    # runs on below the frame, top aligned or centred; bottom aligned it
    # sits on the bottom margin (Altium's Gerber and IPC-2581).
    top = frame_height_mm - margin_mm
    if v_align == 1:
        top -= max(0.0, (frame_height_mm - block - 2.0 * margin_mm) / 2.0)
    elif v_align == 2:
        top = block + margin_mm
    anchors: list[tuple[float, float]] = []
    baseline = top + gap_mm
    for box in boxes:
        baseline -= gap_mm + box.measured_top
        if h_align == 0:
            dx = margin_mm - box.left
        elif h_align == 1:
            dx = (frame_width_mm - (box.right - box.left)) / 2.0 - box.left
        else:
            dx = frame_width_mm - margin_mm - box.right
        anchors.append((dx, baseline))
        baseline -= depth(box)
    return anchors


def _text_polygon_bbox(
    characters: list[list[GlyphPolygon]],
) -> tuple[float, float, float, float] | None:
    all_x: list[float] = []
    all_y: list[float] = []
    for char_polys in characters:
        for poly in char_polys:
            for px, py in poly.outline:
                all_x.append(px)
                all_y.append(py)
    if not all_x:
        return None
    return (min(all_x), min(all_y), max(all_x), max(all_y))


def _translate_text_polygons(
    characters: list[list[GlyphPolygon]],
    dx: float,
    dy: float,
) -> None:
    for char_polys in characters:
        for poly in char_polys:
            poly.outline = [(px + dx, py + dy) for px, py in poly.outline]
            poly.holes = [
                [(px + dx, py + dy) for px, py in hole] for hole in poly.holes
            ]


def _stroke_line_box(
    segments: list[tuple[float, float, float, float]],
    stroke_width_mm: float,
) -> tuple[float, float, float, float]:
    """A stroke line's box about its anchor: (left, right, top, bottom) in mm.

    Altium boxes a stroke Text by its centrelines and its anchor's X, grown by
    the whole stroke width on every side: framed lines 8 mil wide sit 8 mil
    inside the frame, and two lines' baselines lie 1.2 times the font's cap
    height plus 2.4 widths apart, at 2, 8 and 20 mil. A line with no strokes is
    its anchor.
    """
    if not segments:
        return 0.0, 0.0, 0.0, 0.0
    xs = [0.0]
    ys: list[float] = []
    for x1, y1, x2, y2 in segments:
        xs.extend((x1, x2))
        ys.extend((y1, y2))
    grow = stroke_width_mm
    return min(xs) - grow, max(xs) + grow, max(ys) + grow, min(ys) - grow


def _stroke_ink_width_units(
    segments: list[tuple[float, float, float, float]], stroke_width_mm: float
) -> int:
    """How wide a stroke candidate line's bounding box is, in internal units:
    its centrelines grown by the full stroke width on each side
    (``centreline_width + 2.0 * stroke_width``); spaces draw nothing.

    Altium's stroke bounding-rectangle builder expands each stroke endpoint by
    half the stroke width and expands the resulting rectangle by another half
    stroke width on every side, matching ``_stroke_line_box`` across Default,
    Sans Serif, and Serif frames with zero and non-zero margins.
    """

    if not segments:
        return 0
    xs = [x for x1, _, x2, _ in segments for x in (x1, x2)]
    return _mm_to_units(max(xs) - min(xs) + 2.0 * stroke_width_mm)


def _knockout_rect_outline(
    bbox: tuple[float, float, float, float],
    margin_mm: float,
    frame_width_mm: float,
    frame_height_mm: float,
) -> tuple[list[tuple[float, float]], tuple[float, float, float, float]]:
    if frame_width_mm > 0 and frame_height_mm > 0:
        rect_x0 = 0.0
        rect_y0 = 0.0
        rect_x1 = frame_width_mm
        rect_y1 = frame_height_mm
    else:
        min_x, min_y, max_x, max_y = bbox
        rect_x0 = min_x - margin_mm
        rect_y0 = min_y - margin_mm
        rect_x1 = max_x + margin_mm
        rect_y1 = max_y + margin_mm

    rect_outline = [
        (rect_x0, rect_y0),
        (rect_x1, rect_y0),
        (rect_x1, rect_y1),
        (rect_x0, rect_y1),
        (rect_x0, rect_y0),
    ]
    return rect_outline, (rect_x0, rect_y0, rect_x1, rect_y1)


def _flatten_text_contours(
    result: TextPolygonResult,
) -> list[list[tuple[float, float]]]:
    contours: list[list[tuple[float, float]]] = []
    for char_polys in result.characters:
        for poly in char_polys:
            if len(poly.outline) >= 3:
                contours.append(poly.outline)
            for hole in poly.holes:
                if len(hole) >= 3:
                    contours.append(hole)
    return contours


def _clip_knockout_contours(
    contours: list[list[tuple[float, float]]],
    rect_bounds: tuple[float, float, float, float],
) -> list[list[tuple[float, float]]]:
    clipped_contours: list[list[tuple[float, float]]] = []
    for contour in contours:
        clipped_contours.extend(
            _clip_contour_to_rect(
                contour,
                x_min=rect_bounds[0],
                y_min=rect_bounds[1],
                x_max=rect_bounds[2],
                y_max=rect_bounds[3],
            )
        )
    return clipped_contours


def _build_knockout_hierarchy(
    contours: list[list[tuple[float, float]]],
) -> tuple[list[list[int]], list[int], list[int]]:
    bboxes = [_contour_bbox(contour) for contour in contours]
    areas = [abs(_signed_area(contour)) for contour in contours]
    parents: list[int | None] = [None] * len(contours)
    for idx, contour in enumerate(contours):
        probe = _contour_probe_point(contour)
        candidates: list[int] = []
        for container_idx, container in enumerate(contours):
            if container_idx == idx:
                continue
            if areas[container_idx] <= areas[idx]:
                continue
            if not _bbox_contains(bboxes[container_idx], bboxes[idx]):
                continue
            if _point_in_polygon(probe, container):
                candidates.append(container_idx)
        if candidates:
            parents[idx] = min(
                candidates, key=lambda candidate_idx: areas[candidate_idx]
            )

    children: list[list[int]] = [[] for _ in contours]
    for idx, parent_idx in enumerate(parents):
        if parent_idx is not None:
            children[parent_idx].append(idx)

    depths: list[int] = [0] * len(contours)
    for idx in range(len(contours)):
        depth = 0
        parent_idx = parents[idx]
        visited: set[int] = set()
        while parent_idx is not None and parent_idx not in visited:
            visited.add(parent_idx)
            depth += 1
            parent_idx = parents[parent_idx]
        depths[idx] = depth

    top_level = [idx for idx, parent_idx in enumerate(parents) if parent_idx is None]
    island_indices = [idx for idx, depth in enumerate(depths) if depth % 2 == 1]
    island_indices.sort(key=lambda idx: (depths[idx], -areas[idx]))
    return children, top_level, island_indices


def _build_knockout_result(
    rect_outline: list[tuple[float, float]],
    contours: list[list[tuple[float, float]]],
    children: list[list[int]],
    top_level: list[int],
    island_indices: list[int],
) -> TextPolygonResult:
    knockout = TextPolygonResult()
    for idx in island_indices:
        island_holes = [contours[ch] for ch in children[idx]]
        knockout.characters.append(
            [GlyphPolygon(outline=contours[idx], holes=island_holes)]
        )

    rect_cutouts = [contours[idx] for idx in top_level]
    knockout.characters.append([GlyphPolygon(outline=rect_outline, holes=rect_cutouts)])
    return knockout


def _apply_knockout_transform(
    result: TextPolygonResult,
    margin_mm: float,
    frame_width_mm: float = 0.0,
    frame_height_mm: float = 0.0,
    *,
    clip_to_frame: bool = False,
    space_extent: tuple[float, float] | None = None,
) -> TextPolygonResult:
    """
    Transform normal text polygons into knockout/inverted form.

    ``space_extent`` is the reach of the Text's spaces along its lines, which
    widens the box the knockout grows from.
    """
    bbox = _text_polygon_bbox(result.characters)
    if bbox is None:
        return result
    if space_extent is not None:
        bbox = (
            min(bbox[0], space_extent[0]),
            bbox[1],
            max(bbox[2], space_extent[1]),
            bbox[3],
        )

    rect_outline, rect_bounds = _knockout_rect_outline(
        bbox,
        margin_mm,
        frame_width_mm,
        frame_height_mm,
    )
    contours = _flatten_text_contours(result)
    if clip_to_frame and frame_width_mm > 0 and frame_height_mm > 0:
        contours = _clip_knockout_contours(contours, rect_bounds)

    if not contours:
        return TextPolygonResult(
            characters=[[GlyphPolygon(outline=rect_outline, holes=[])]]
        )

    children, top_level, island_indices = _build_knockout_hierarchy(contours)
    return _build_knockout_result(
        rect_outline,
        contours,
        children,
        top_level,
        island_indices,
    )


def _apply_global_transform(
    result: TextPolygonResult,
    x_mm: float,
    y_mm: float,
    rotation: float,
    is_mirrored: bool,
) -> None:
    """
    Apply position, rotation, and mirror transforms to all polygons.
    """
    rad = math.radians(rotation)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    do_rotate = abs(rotation % 360.0) > 0.001

    for char_polys in result.characters:
        for poly in char_polys:
            # Transform outline
            poly.outline = _transform_points(
                poly.outline, x_mm, y_mm, cos_a, sin_a, do_rotate, is_mirrored
            )
            # Transform holes
            poly.holes = [
                _transform_points(h, x_mm, y_mm, cos_a, sin_a, do_rotate, is_mirrored)
                for h in poly.holes
            ]


def _transform_points(
    points: list[tuple[float, float]],
    tx: float,
    ty: float,
    cos_a: float,
    sin_a: float,
    do_rotate: bool,
    is_mirrored: bool,
) -> list[tuple[float, float]]:
    """
    Transform a list of points: mirror -> rotate -> translate.
    """
    result = []
    for px, py in points:
        x, y = px, py

        if is_mirrored:
            x = -x

        if do_rotate:
            rx = x * cos_a - y * sin_a
            ry = x * sin_a + y * cos_a
            x, y = rx, ry

        x += tx
        y += ty
        result.append((x, y))

    # Mirroring reverses winding order - reverse to restore
    if is_mirrored:
        result = result[::-1]

    return result


# ================================================================== #
# Altium Stroke Font
# ================================================================== #

# Lookup tables indexed by the PCB TEXT record's stroke_font_type field.
# Native PCB files store FontID-style values:
#   1 -> Default
#   2 -> Sans Serif
#   3 -> Serif
#
# Keep 0 mapped to Default as a defensive compatibility fallback for any
# older synthetic/mock callers that still use the earlier 0-based assumption.
_STROKE_FONTS = {
    1: STROKE_FONT_DEFAULT,
    2: STROKE_FONT_SANS_SERIF,
    3: STROKE_FONT_SERIF,
}

_STROKE_WIDTHS = {
    1: STROKE_WIDTHS_DEFAULT,
    2: STROKE_WIDTHS_SANS_SERIF,
    3: STROKE_WIDTHS_SERIF,
}

_STROKE_ADVANCES = {
    1: STROKE_ADVANCES_DEFAULT,
    2: STROKE_ADVANCES_SANS_SERIF,
    3: STROKE_ADVANCES_SERIF,
}

_STROKE_CHAR_SPACING = {
    2: 0.2060,
}

_DEFAULT_STROKE_WIDTH = 0.6665


def _native_stroke_advance_adjustments(style: int) -> dict[int, float]:
    widths = _STROKE_WIDTHS[style]
    legacy_advances = _STROKE_ADVANCES[style]
    spacing = _STROKE_CHAR_SPACING.get(style)
    return {
        code: native_advance
        - (
            widths.get(code, _DEFAULT_STROKE_WIDTH) + spacing
            if spacing is not None
            else legacy_advances.get(code, widths.get(code, _DEFAULT_STROKE_WIDTH))
        )
        for code, native_advance in NATIVE_STROKE_ADVANCES[style].items()
    }


_NATIVE_STROKE_ADVANCE_ADJUSTMENTS: dict[int, dict[int, float]] = {
    style: _native_stroke_advance_adjustments(style) for style in (1, 2, 3)
}

# Native IPC copper artwork uses a wider Sans Serif cursor table than
# document/value layers. Values are residual cursor-advance corrections in
# normalized text-height units (scaled by the text height at render time),
# calibrated against native copper stroke-text output. Callers rendering
# copper-layer Sans Serif stroke text pass this table as
# `stroke_advance_adjustments`.
_COPPER_SANS_SERIF_STROKE_ADVANCE_ADJUSTMENTS: dict[int, float] = {
    ord("0"): 0.017723097,
    ord("1"): 0.289156168,
    ord("2"): 0.017723097,
    ord("3"): 0.017723097,
    ord("4"): -0.029822835,
    ord("5"): 0.017807087,
    ord("7"): 0.017787402,
    ord("9"): 0.065406824,
    ord("R"): 0.017775591,
    ord("E"): -0.039325459,
    ord("V"): -0.077493438,
    ord(" "): 0.179610236,
    ord("-"): 0.08919685,
}

# Unframed stroke text with line breaks steps its lines by this factor of
# the height (an older IPC-2581 calibration). Framed text follows Altium's
# multiline layout instead (``_frame_line_anchors``).
_STROKE_MULTILINE_SPACING_FACTOR = 1.68


def _stroke_font_codes(text: str) -> bytes:
    """
    The stroke font entries ``text`` draws: each character's Windows-1252 byte.

    Altium's stroke conversion replaces each double quote by two apostrophes,
    then converts the text to ANSI: Windows' best fit for a character outside
    the code page (a box-drawing corner draws "+", Greek capital omega "O") and
    "?" for one with no fit, so two characters with the same byte draw the same
    glyph.
    """
    return encode_altium_ansi_best_fit(text.replace('"', "''"))


_RAISED_PERIOD_BYTE = 0xF8
_PERIOD = 0x2E
_QUESTION_MARK = 0x3F


def _stroke_glyph_codes(stroke_font_type: int, code: int) -> tuple[int, int]:
    """
    The table entries Altium draws and advances by for one byte.

    Byte 0xF8 draws as a raised period (the table holds it) and advances as a
    period; a byte whose record holds no stroke draws "?" and
    advances as "?" (``STROKE_QUESTION_MARK_BYTES``).
    """
    if code == _RAISED_PERIOD_BYTE:
        return code, _PERIOD
    if code in STROKE_QUESTION_MARK_BYTES.get(stroke_font_type, frozenset()):
        return _QUESTION_MARK, _QUESTION_MARK
    return code, code


def canonicalize_stroke_font_type(stroke_font_type: int | None) -> int:
    """
    Normalize PCB TEXT stroke font ids to the canonical 1/2/3 range.

        Native PCB TEXT records use:
          1 -> Default
          2 -> Sans Serif
          3 -> Serif

        Older tests and some helper callsites historically treated the field as
        0-based. Keep 0/None/unknown values as a compatibility path to Default,
        but normalize them immediately so all downstream code sees one convention.
    """
    if stroke_font_type in (2, 3):
        return int(stroke_font_type)
    return 1


def stroke_font_type_from_label(font_label: str) -> int:
    """Map a human-readable label to the canonical stroke-font id.

    Matching is case-insensitive. A label containing ``sans`` maps to Sans
    Serif (2), even when it also contains ``serif``; otherwise a label
    containing ``serif`` maps to Serif (3). All other labels map to Default (1).
    """
    normalized = (font_label or "").lower()
    if "sans" in normalized:
        return 2
    if "serif" in normalized:
        return 3
    return 1


class StrokeTextRenderer:
    """
    Renders Altium stroke font text to line segments.

        Altium's stroke font uses simple vectorized characters defined
        as line segments. Each character shape is stored in a normalized
        coordinate space and scaled to the target height.
    """

    def render(
        self,
        text: str,
        height_mm: float = 1.524,
        stroke_width_mm: float = 0.254,
        x_mm: float = 0.0,
        y_mm: float = 0.0,
        rotation: float = 0.0,
        is_mirrored: bool = False,
        stroke_font_type: int = 0,
        justification: int = 3,
        frame_width_mm: float = 0.0,
        frame_height_mm: float = 0.0,
        stroke_advance_adjustments: dict[int, float] | None = None,
        stroke_cursor_advances: list[float] | None = None,
        target_ink_width_mm: float | None = None,
        frame_margin_mm: float = 0.0,
    ) -> StrokeTextResult:
        """
        Render stroke text to line segments.

                Args:
                    text: Text string to render
                    height_mm: Text height in mm
                    stroke_width_mm: Stroke line width in mm
                    x_mm: X position in mm
                    y_mm: Y position in mm
                    rotation: Rotation angle in degrees
                    is_mirrored: If True, mirror text
                    stroke_font_type: 1=Default, 2=Sans Serif, 3=Serif
                        0 is accepted as a compatibility fallback for Default.
                    justification: ALTIUM_TEXT_POSITION enum (3=LEFT_BOTTOM default)
                    stroke_advance_adjustments: Optional per-render cursor-advance
                        overrides keyed by character code. Merged onto the calibrated
                        defaults for the selected stroke font style.
                    stroke_cursor_advances: Optional per-character cursor advances in
                        normalized text-height units for single-line stroke text.
                    target_ink_width_mm: Optional target visible ink span in mm.
                        When provided, cursor advances are scaled to match the target
                        while preserving each glyph's local stroke geometry.
                    frame_margin_mm: A framed text's margin (its border width).

                A framed text (frame width and height above zero) is laid out
                as Altium's multiline text: ``_frame_paragraphs`` splits its
                lines, ``_stroke_line_box`` boxes each and
                ``_frame_line_anchors`` places them; the gap between lines is
                0.2 of an "E"'s box height in whole internal units.

                Returns:
                    StrokeTextResult with line segments and stroke width
        """
        result = StrokeTextResult(stroke_width_mm=stroke_width_mm)

        if not text:
            return result

        stroke_font_type = canonicalize_stroke_font_type(stroke_font_type)

        # Select font style (fall back to Default for unknown values)
        font_data = _STROKE_FONTS.get(stroke_font_type, _STROKE_FONTS[1])
        width_data = _STROKE_WIDTHS.get(stroke_font_type, _STROKE_WIDTHS[1])
        advance_data = _STROKE_ADVANCES.get(stroke_font_type, _STROKE_ADVANCES[1])
        advance_adjustments: dict[int, float] = {}
        if stroke_advance_adjustments:
            advance_adjustments.update(stroke_advance_adjustments)

        # Scale factor: normalized coords -> mm
        scale = height_mm

        def _render_stroke_line_geometry(
            line_text: str,
            *,
            target_width_mm: float | None = None,
            cursor_advances: list[float] | None = None,
        ) -> tuple[list[tuple[float, float, float, float]], float]:
            """
            Render one logical text line to local stroke geometry.
            """
            cursor_x = 0.0
            char_groups: list[
                tuple[float, list[tuple[float, float, float, float]]]
            ] = []
            codes = _stroke_font_codes(line_text)
            use_custom_advances = cursor_advances is not None and len(
                cursor_advances
            ) == len(codes)

            for char_index, byte in enumerate(codes):
                glyph_code, code = _stroke_glyph_codes(stroke_font_type, byte)
                strokes = font_data.get(glyph_code, [])
                char_width = width_data.get(code, _DEFAULT_STROKE_WIDTH)
                if stroke_font_type in _STROKE_CHAR_SPACING:
                    char_advance = char_width + _STROKE_CHAR_SPACING[stroke_font_type]
                else:
                    char_advance = advance_data.get(code, char_width)
                char_advance_adjust = advance_adjustments.get(code, 0.0)
                glyph_lines: list[tuple[float, float, float, float]] = []

                for stroke in strokes:
                    if len(stroke) < 2:
                        continue
                    for j in range(len(stroke) - 1):
                        x1 = stroke[j][0] * scale
                        y1 = stroke[j][1] * scale
                        x2 = stroke[j + 1][0] * scale
                        y2 = stroke[j + 1][1] * scale
                        glyph_lines.append((x1, y1, x2, y2))

                char_groups.append((cursor_x, glyph_lines))
                if use_custom_advances and cursor_advances is not None:
                    cursor_x += max(0.0, float(cursor_advances[char_index])) * scale
                else:
                    cursor_x += max(0.0, char_advance + char_advance_adjust) * scale

            def _ink_bbox_for_cursor_scale(
                cursor_scale: float,
            ) -> tuple[float, float, float, float] | None:
                xs: list[float] = []
                ys: list[float] = []
                for base_cursor_x, glyph_lines in char_groups:
                    cursor_offset_x = base_cursor_x * cursor_scale
                    for x1, y1, x2, y2 in glyph_lines:
                        xs.extend((x1 + cursor_offset_x, x2 + cursor_offset_x))
                        ys.extend((y1, y2))
                if not xs or not ys:
                    return None
                return (min(xs), min(ys), max(xs), max(ys))

            cursor_scale = 1.0
            if (
                target_width_mm is not None
                and target_width_mm > 0.0
                and len(char_groups) > 1
            ):
                current_bbox = _ink_bbox_for_cursor_scale(1.0)
                if current_bbox is not None:
                    current_width_mm = current_bbox[2] - current_bbox[0]
                    if (
                        current_width_mm > 1e-9
                        and abs(target_width_mm - current_width_mm) > 1e-6
                    ):
                        if target_width_mm >= current_width_mm:
                            lo = 1.0
                            hi = 2.0
                            while hi < 64.0:
                                hi_bbox = _ink_bbox_for_cursor_scale(hi)
                                if hi_bbox is None:
                                    break
                                if (hi_bbox[2] - hi_bbox[0]) >= target_width_mm:
                                    break
                                lo = hi
                                hi *= 2.0
                        else:
                            lo = 0.0
                            hi = 1.0

                        for _ in range(24):
                            mid = (lo + hi) / 2.0
                            mid_bbox = _ink_bbox_for_cursor_scale(mid)
                            if mid_bbox is None:
                                break
                            mid_width_mm = mid_bbox[2] - mid_bbox[0]
                            if mid_width_mm < target_width_mm:
                                lo = mid
                            else:
                                hi = mid

                        candidate_scales = []
                        for candidate in (lo, hi):
                            candidate_bbox = _ink_bbox_for_cursor_scale(candidate)
                            if candidate_bbox is None:
                                continue
                            candidate_width_mm = candidate_bbox[2] - candidate_bbox[0]
                            candidate_scales.append(
                                (abs(candidate_width_mm - target_width_mm), candidate)
                            )
                        if candidate_scales:
                            cursor_scale = min(
                                candidate_scales, key=lambda item: item[0]
                            )[1]

            line_lines: list[tuple[float, float, float, float]] = []
            for base_cursor_x, glyph_lines in char_groups:
                cursor_offset_x = base_cursor_x * cursor_scale
                for x1, y1, x2, y2 in glyph_lines:
                    line_lines.append(
                        (x1 + cursor_offset_x, y1, x2 + cursor_offset_x, y2)
                    )

            return line_lines, cursor_x * cursor_scale

        logical_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

        if frame_width_mm > 0 and frame_height_mm > 0:
            paragraphs = _wrap_frame_to_width(
                text,
                lambda line: _stroke_ink_width_units(
                    _render_stroke_line_geometry(line)[0], stroke_width_mm
                ),
                _mm_to_units(
                    _frame_wrap_width_mm(
                        frame_width_mm, frame_height_mm, frame_margin_mm
                    )
                ),
            )
            single = len(paragraphs) == 1
            drawn: list[list[tuple[float, float, float, float]]] = []
            boxes: list[_FrameLineBox] = []
            for line_text in paragraphs:
                line_lines, _ = _render_stroke_line_geometry(
                    line_text,
                    target_width_mm=target_ink_width_mm if single else None,
                    cursor_advances=stroke_cursor_advances if single else None,
                )
                left, right, top, bottom = _stroke_line_box(line_lines, stroke_width_mm)
                measured_text, blank = _frame_measured_text(line_text)
                measured_top, measured_bottom = top, bottom
                if measured_text != line_text:
                    _, _, measured_top, measured_bottom = _stroke_line_box(
                        _render_stroke_line_geometry(measured_text)[0], stroke_width_mm
                    )
                drawn.append(line_lines)
                boxes.append(
                    _FrameLineBox(
                        left, right, top, bottom, measured_top, measured_bottom, blank
                    )
                )
            _, _, e_top, e_bottom = _stroke_line_box(
                _render_stroke_line_geometry("E")[0], stroke_width_mm
            )
            anchors = _frame_line_anchors(
                boxes,
                gap_mm=_units_to_mm(round(0.2 * (e_top - e_bottom) / _units_to_mm(1))),
                justification=justification,
                frame_width_mm=frame_width_mm,
                frame_height_mm=frame_height_mm,
                margin_mm=frame_margin_mm,
            )
            for line_lines, (dx, baseline) in zip(drawn, anchors, strict=True):
                result.lines.extend(
                    (x1 + dx, y1 + baseline, x2 + dx, y2 + baseline)
                    for x1, y1, x2, y2 in line_lines
                )
        elif len(logical_lines) <= 1:
            line_lines, _ = _render_stroke_line_geometry(
                logical_lines[0],
                target_width_mm=target_ink_width_mm,
                cursor_advances=stroke_cursor_advances,
            )
            result.lines.extend(line_lines)
        else:
            line_spacing_mm = height_mm * _STROKE_MULTILINE_SPACING_FACTOR
            n_lines = len(logical_lines)
            for line_idx, line_text in enumerate(logical_lines):
                line_lines, _ = _render_stroke_line_geometry(line_text)
                y_offset = line_spacing_mm * (n_lines - 1 - line_idx)
                result.lines.extend(
                    (x1, y1 + y_offset, x2, y2 + y_offset)
                    for x1, y1, x2, y2 in line_lines
                )

        # Apply global transforms
        if rotation != 0.0 or x_mm != 0.0 or y_mm != 0.0 or is_mirrored:
            rad = math.radians(rotation)
            cos_a = math.cos(rad)
            sin_a = math.sin(rad)
            do_rotate = abs(rotation % 360.0) > 0.001

            transformed_lines = []
            for x1, y1, x2, y2 in result.lines:
                if is_mirrored:
                    x1, x2 = -x1, -x2
                if do_rotate:
                    x1, y1 = x1 * cos_a - y1 * sin_a, x1 * sin_a + y1 * cos_a
                    x2, y2 = x2 * cos_a - y2 * sin_a, x2 * sin_a + y2 * cos_a
                transformed_lines.append((x1 + x_mm, y1 + y_mm, x2 + x_mm, y2 + y_mm))
            result.lines = transformed_lines

        return result


# ================================================================== #
# Barcode Renderer
# ================================================================== #


# Altium requests TrueType glyphs from GDI with a cell height capped at the
# display's vertical pixel count (the cap is set at runtime). The barcode
# probes were captured on a 2160-pixel display, the same
# cap the manufacturing GDI mode pins.
_GDI_PIXEL_CAP = 2160


def _mm_to_units(value_mm: float) -> int:
    """
    Convert millimeters to Altium internal units (1/10000 mil), rounded.
    """
    return round(value_mm / _MIL_TO_MM * _UNITS_PER_MIL)


def _units_to_mm(value_units: float) -> float:
    """
    Convert Altium internal units (1/10000 mil) to millimeters.
    """
    return value_units / _UNITS_PER_MIL * _MIL_TO_MM


def _gdi_font_request(height_units: int) -> tuple[int, int]:
    """
    Return Altium's GDI cell height in pixels and its PCB units per pixel.

        Altium asks for a cell of height // 100 pixels at 100 units per
        pixel; above the display cap it asks for the cap and scales by
        100 * (height // 100) // cap units per pixel.
    """
    logical = height_units // 100
    if logical > _GDI_PIXEL_CAP:
        return _GDI_PIXEL_CAP, 100 * logical // _GDI_PIXEL_CAP
    return logical, 100


@dataclass(frozen=True)
class _BarcodeLabel:
    """
    A barcode caption: each glyph at its pen origin (mm) with its advance (units).

        width_units, bottom_mm, and height_mm are the ink box of the caption laid
        out on its advances, which sizes the barcode.
    """

    glyphs: list[tuple[list[GlyphPolygon], int]]
    width_units: int
    bottom_mm: float
    height_mm: float


@dataclass(frozen=True)
class _BarcodeLayout:
    """
    Barcode sizes: module (mm), full width (units), bar height, applied margins.
    """

    module_mm: float
    full_units: int
    bar_height_mm: float
    x_margin_mm: float
    y_margin_mm: float


def _measure_barcode_label(
    glyphs: list[tuple[list[GlyphPolygon], int]],
) -> _BarcodeLabel:
    """
    Measure a caption the way Altium sizes it.

        The first glyph's ink starts at the origin and each glyph follows on its
        advance; a glyph without ink, such as a space, spans its advance.
    """
    first = _text_polygon_bbox([glyphs[0][0]])
    cursor = -first[0] if first else 0.0
    x_lo = y_lo = math.inf
    x_hi = y_hi = -math.inf
    for polygons, advance_units in glyphs:
        advance_mm = _units_to_mm(advance_units)
        box = _text_polygon_bbox([polygons])
        if box is None:
            box = (cursor, math.inf, cursor + advance_mm, -math.inf)
        else:
            box = (box[0] + cursor, box[1], box[2] + cursor, box[3])
        x_lo, y_lo = min(x_lo, box[0]), min(y_lo, box[1])
        x_hi, y_hi = max(x_hi, box[2]), max(y_hi, box[3])
        cursor += advance_mm
    width_units = _mm_to_units(x_hi - x_lo) if x_hi > x_lo else 0
    if y_hi < y_lo:
        return _BarcodeLabel(glyphs, width_units, 0.0, 0.0)
    return _BarcodeLabel(glyphs, width_units, y_lo, y_hi - y_lo)


def _caption_pixel_width(label: _BarcodeLabel | None, height_units: int) -> int:
    """
    A barcode caption's width as Altium sizes the barcode by it: its ink
    width in whole GDI pixels (glyph black boxes) at the text height's pixel
    pitch.

        Caption-widened Data Matrix texts save full widths on that grid
        (11736900 units, 39123 pixels of 300 units).
    """
    if label is None:
        return 0
    units_per_pixel = _gdi_font_request(height_units)[1]
    return -(-label.width_units // units_per_pixel) * units_per_pixel


def _bar_rectangle(x0: float, y0: float, x1: float, y1: float) -> GlyphPolygon:
    return GlyphPolygon(outline=[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])


class BarcodeRenderer:
    """
    Renders barcode text records to filled polygon contours.

        Converts Code 39 / Code 128 barcode data into rectangular bar polygons,
        laid out as Altium lays them out. Each bar is a filled
        rectangle; the result is a TextPolygonResult compatible with IPC-2581
        output.

        Sizing modes:
            ByMinWidth (0): Each module = barcode_min_width. Total width varies.
            ByFullWidth (1): Module = barcode_full_width / modules, rounded half
                to even to internal units.

        Margins apply only to inverted barcodes; a caption sits on the text
        origin with the bars above it.

        Code 39 text expands through ISO/IEC 16388's full-ASCII table.
        ``_altium_code39_table`` is a private test hook, not a user option:
        Altium's own table, where 'H' draws as "HH " and 'h' is dropped, for
        the harnesses that reproduce Altium's outputs
        (``altium_barcode_encoders``). The caption's font is chosen as a
        regular Text's of that font (``choose_truetype_font``) under
        ``font_policy``.
    """

    def __init__(
        self,
        *,
        _altium_code39_table: bool = False,
        font_policy: FontPolicy = "altium",
        installed_fonts: InstalledFonts | None = None,
    ) -> None:
        self._altium_code39_table = bool(_altium_code39_table)
        self.font_policy: FontPolicy = _checked_font_policy(font_policy)
        self.installed_fonts = installed_fonts

    def _encode_barcode(self, text: str, barcode_kind: int) -> list[bool] | None:
        """
        Encode a barcode string into module bits.
        """
        from .altium_barcode_encoders import code39_full_ascii_bits, encode_code128

        if barcode_kind not in (0, 1):
            log.warning("Unsupported barcode kind %d, skipping", barcode_kind)
            return None
        try:
            if barcode_kind == 0:
                return code39_full_ascii_bits(
                    text, _altium_table=self._altium_code39_table
                )
            return encode_code128(text).bits
        except ValueError as e:
            log.warning("Barcode encoding failed: %s", e)
            return None

    @staticmethod
    def _prepare_label(
        text: str,
        *,
        barcode_show_text: bool,
        barcode_font_name: str,
        height_mm: float,
        font_resolver: FontPathResolver | None,
        font_policy: FontPolicy = "altium",
        installed_fonts: InstalledFonts | None = None,
    ) -> _BarcodeLabel | None:
        """
        Read the caption glyphs the way Altium does, or None without a caption.
        """
        if not barcode_show_text:
            return None
        glyphs = TrueTypeTextRenderer(
            font_policy=font_policy, installed_fonts=installed_fonts
        )._gdi_glyph_run(text, barcode_font_name, height_mm, font_resolver)
        if not glyphs:
            return None
        return _measure_barcode_label(glyphs)

    @staticmethod
    def _module_and_full_width(
        *,
        total_bits: int,
        barcode_render_mode: int,
        barcode_full_width_mm: float,
        barcode_x_margin_mm: float,
        barcode_min_width_mm: float,
        inv_rect_width_mm: float,
        label: _BarcodeLabel | None,
        height_mm: float,
    ) -> tuple[float, int]:
        """
        Return the module width (mm) and full width (units), as Altium sizes
        a barcode (the Texts6 record notes, "1D Barcode Encoding And
        Geometry").

            By full width the module is the full width over the modules,
            rounded half to even; a fixed inverted
            rectangle's width less both margins is the full width. The full
            width grows to the caption's width in whole GDI pixels.
        """
        full_units = _mm_to_units(barcode_full_width_mm)
        if barcode_render_mode == 1 and inv_rect_width_mm > 0:
            full_units = _mm_to_units(inv_rect_width_mm - 2 * barcode_x_margin_mm)
            module_mm = _units_to_mm(round(full_units / total_bits))
        elif barcode_render_mode == 1 and full_units > 0:
            module_mm = _units_to_mm(round(full_units / total_bits))
        else:
            module_mm = _units_to_mm(_mm_to_units(barcode_min_width_mm))
            full_units = _mm_to_units(module_mm) * total_bits
        caption_units = _caption_pixel_width(label, _mm_to_units(height_mm))
        return module_mm, max(full_units, caption_units)

    @staticmethod
    def _bar_height(
        *,
        barcode_full_height_mm: float,
        barcode_y_margin_mm: float,
        height_mm: float,
        inv_rect_height_mm: float,
        label: _BarcodeLabel | None,
    ) -> float:
        """
        Return the bar height: the full height, or what a fixed frame leaves.
        """
        if inv_rect_height_mm > 0:
            label_height = label.height_mm if label else 0.0
            bar_height = inv_rect_height_mm - 2 * barcode_y_margin_mm - label_height
        elif barcode_full_height_mm > 0:
            bar_height = barcode_full_height_mm
        else:
            bar_height = height_mm
        return bar_height if bar_height > 0 else height_mm

    @staticmethod
    def _append_bar_rectangles(
        result: TextPolygonResult,
        *,
        bits: list[bool],
        layout: _BarcodeLayout,
        bottom_mm: float,
    ) -> None:
        """
        Convert runs of bar modules into rectangles.
        """
        index = 0
        while index < len(bits):
            if not bits[index]:
                index += 1
                continue
            run = 1
            while index + run < len(bits) and bits[index + run]:
                run += 1
            x0 = layout.x_margin_mm + index * layout.module_mm
            x1 = x0 + run * layout.module_mm
            top = bottom_mm + layout.bar_height_mm
            result.characters.append([_bar_rectangle(x0, bottom_mm, x1, top)])
            index += run

    @staticmethod
    def _place_label(
        result: TextPolygonResult,
        label: _BarcodeLabel,
        *,
        layout: _BarcodeLayout,
        barcode_kind: int,
    ) -> None:
        """
        Center each glyph's advance in its own cell.

            The cells split the full width evenly by character; Code 39 cells
            give up one module to the gap before the next cell.
        """
        pitch = layout.full_units // len(label.glyphs)
        cell = pitch
        if barcode_kind == 0:
            cell -= _mm_to_units(layout.module_mm)
        for index, (polygons, advance_units) in enumerate(label.glyphs):
            origin = index * pitch + trunc_div(cell, 2) - advance_units // 2
            placed = _translated_glyph_polygons(
                polygons,
                dx_mm=layout.x_margin_mm + _units_to_mm(origin),
                dy_mm=layout.y_margin_mm,
            )
            result.characters.append(placed)

    @staticmethod
    def _knockout_bounds(
        layout: _BarcodeLayout,
        label: _BarcodeLabel | None,
        *,
        barcode_render_mode: int,
        inv_rect_width_mm: float,
        inv_rect_height_mm: float,
    ) -> tuple[float, float, float, float]:
        """
        Return the inverted frame: the barcode Text's rectangle.

            It spans the full width and height plus both margins, and reaches
            down to caption ink below the origin. A fixed inverted rectangle
            sets the frame size instead.
        """
        label_height = label.height_mm if label else 0.0
        bottom = min(0.0, layout.y_margin_mm + label.bottom_mm) if label else 0.0
        right = _units_to_mm(layout.full_units) + 2 * layout.x_margin_mm
        top = label_height + layout.bar_height_mm + 2 * layout.y_margin_mm
        if barcode_render_mode == 1 and inv_rect_width_mm > 0:
            right = inv_rect_width_mm
        if inv_rect_height_mm > 0:
            bottom, top = 0.0, inv_rect_height_mm
        return 0.0, bottom, right, top

    @staticmethod
    def _knockout(
        result: TextPolygonResult, bounds: tuple[float, float, float, float]
    ) -> TextPolygonResult:
        """
        Cut the barcode out of its frame.
        """
        _, bottom, right, top = bounds
        _translate_text_polygons(result.characters, 0.0, -bottom)
        result = _apply_knockout_transform(result, 0.0, right, top - bottom)
        _translate_text_polygons(result.characters, 0.0, bottom)
        return result

    def _layout(
        self,
        *,
        bits: list[bool],
        label: _BarcodeLabel | None,
        barcode_render_mode: int,
        barcode_full_width_mm: float,
        barcode_full_height_mm: float,
        barcode_x_margin_mm: float,
        barcode_y_margin_mm: float,
        barcode_min_width_mm: float,
        barcode_inverted: bool,
        height_mm: float,
        inv_rect_width_mm: float,
        inv_rect_height_mm: float,
    ) -> _BarcodeLayout:
        """
        Size the barcode; margins apply only when it is inverted.
        """
        module_mm, full_units = self._module_and_full_width(
            total_bits=len(bits),
            barcode_render_mode=barcode_render_mode,
            barcode_full_width_mm=barcode_full_width_mm,
            barcode_x_margin_mm=barcode_x_margin_mm,
            barcode_min_width_mm=barcode_min_width_mm,
            inv_rect_width_mm=inv_rect_width_mm,
            label=label,
            height_mm=height_mm,
        )
        bar_height = self._bar_height(
            barcode_full_height_mm=barcode_full_height_mm,
            barcode_y_margin_mm=barcode_y_margin_mm,
            height_mm=height_mm,
            inv_rect_height_mm=inv_rect_height_mm,
            label=label,
        )
        return _BarcodeLayout(
            module_mm=module_mm,
            full_units=full_units,
            bar_height_mm=bar_height,
            x_margin_mm=barcode_x_margin_mm if barcode_inverted else 0.0,
            y_margin_mm=barcode_y_margin_mm if barcode_inverted else 0.0,
        )

    def render(
        self,
        text: str,
        barcode_kind: int = 0,
        barcode_render_mode: int = 0,
        barcode_full_width_mm: float = 0.0,
        barcode_full_height_mm: float = 0.0,
        barcode_x_margin_mm: float = 0.0,
        barcode_y_margin_mm: float = 0.0,
        barcode_min_width_mm: float = 0.254,
        barcode_inverted: bool = False,
        barcode_show_text: bool = False,
        barcode_font_name: str = "Arial",
        x_mm: float = 0.0,
        y_mm: float = 0.0,
        height_mm: float = 1.524,
        rotation: float = 0.0,
        is_mirrored: bool = False,
        margin_mm: float = 0.0,
        font_resolver: FontPathResolver | None = None,
        inv_rect_width_mm: float = 0.0,
        inv_rect_height_mm: float = 0.0,
    ) -> TextPolygonResult:
        """
        Render a barcode to polygon contours.

                Args:
                    text: Data to encode
                    barcode_kind: 0=Code39, 1=Code128
                    barcode_render_mode: 0=ByMinWidth, 1=ByFullWidth
                    barcode_full_width_mm: Total width for ByFullWidth mode
                    barcode_full_height_mm: Bar height
                    barcode_x_margin_mm: Horizontal margin of an inverted barcode
                    barcode_y_margin_mm: Vertical margin of an inverted barcode
                    barcode_min_width_mm: Minimum module width (ByMinWidth mode)
                    barcode_inverted: If True, render as knockout
                    barcode_show_text: If True, render text label below bars
                    barcode_font_name: Font for text label
                    x_mm: X position
                    y_mm: Y position
                    height_mm: Text height (label size; bar height fallback)
                    rotation: Rotation in degrees
                    is_mirrored: Mirror flag
                    margin_mm: Inverted text margin (unused by barcodes)
                    inv_rect_width_mm: InvRectWidth - when >0, overrides
                        barcode_full_width for bar sizing and knockout rect
                    inv_rect_height_mm: InvRectHeight - when >0, used for
                        knockout rect height

                Returns:
                    TextPolygonResult with bar rectangles, then label glyphs
        """
        result = TextPolygonResult()
        if not text:
            return result
        bits = self._encode_barcode(text, barcode_kind)
        if not bits:
            return result

        label = self._prepare_label(
            text,
            barcode_show_text=barcode_show_text,
            barcode_font_name=barcode_font_name,
            height_mm=height_mm,
            font_resolver=font_resolver,
            font_policy=self.font_policy,
            installed_fonts=self.installed_fonts,
        )
        layout = self._layout(
            bits=bits,
            label=label,
            barcode_render_mode=barcode_render_mode,
            barcode_full_width_mm=barcode_full_width_mm,
            barcode_full_height_mm=barcode_full_height_mm,
            barcode_x_margin_mm=barcode_x_margin_mm,
            barcode_y_margin_mm=barcode_y_margin_mm,
            barcode_min_width_mm=barcode_min_width_mm,
            barcode_inverted=barcode_inverted,
            height_mm=height_mm,
            inv_rect_width_mm=inv_rect_width_mm,
            inv_rect_height_mm=inv_rect_height_mm,
        )
        # The bars stand on the caption's ink height.
        bars_bottom = layout.y_margin_mm + (label.height_mm if label else 0.0)
        self._append_bar_rectangles(
            result, bits=bits, layout=layout, bottom_mm=bars_bottom
        )
        if label is not None:
            self._place_label(result, label, layout=layout, barcode_kind=barcode_kind)
        if barcode_inverted:
            bounds = self._knockout_bounds(
                layout,
                label,
                barcode_render_mode=barcode_render_mode,
                inv_rect_width_mm=inv_rect_width_mm,
                inv_rect_height_mm=inv_rect_height_mm,
            )
            result = self._knockout(result, bounds)
        if rotation != 0.0 or x_mm != 0.0 or y_mm != 0.0 or is_mirrored:
            _apply_global_transform(result, x_mm, y_mm, rotation, is_mirrored)
        return result


# ================================================================== #
# Convenience: render from AltiumPcbText record
# ================================================================== #


def _pcb_truetype_placement(
    text_record: PcbTextRenderRecord,
    renderer: TrueTypeTextRenderer,
    font_resolver: FontPathResolver | None,
    placement: GdiFontPlacement | None,
) -> GdiFontPlacement | None:
    """A TrueType Text's GDI layout: the caller's, else that of its own font,
    height and style. A frame wraps by the width of its lines as Altium lays
    them out; measured at another layout, a line its frame was sized to can
    pass the frame and wrap."""

    if placement is not None:
        return placement
    return renderer.gdi_font_placement(
        text_record.font_name or "Arial",
        text_record.height,
        is_bold=text_record.is_bold,
        is_italic=text_record.is_italic,
        font_resolver=font_resolver,
    )


def render_pcb_text(
    text_record: PcbTextRenderRecord,
    truetype_renderer: TrueTypeTextRenderer | None = None,
    stroke_renderer: StrokeTextRenderer | None = None,
    barcode_renderer: BarcodeRenderer | None = None,
    font_resolver: FontPathResolver | None = None,
    text_override: str | None = None,
    stroke_advance_adjustments: dict[int, float] | None = None,
    stroke_cursor_advances: list[float] | None = None,
    stroke_target_ink_width_mm: float | None = None,
    truetype_x_scale: float | None = None,
    truetype_flatten_tolerance: float | None = None,
    truetype_gdi_placement: GdiFontPlacement | None = None,
    font_policy: FontPolicy | None = None,
    installed_fonts: InstalledFonts | None = None,
) -> TextPolygonResult | StrokeTextResult | None:
    """
    Render an AltiumPcbText record to polygons or line segments.

        Args:
            text_record: AltiumPcbText instance from the parser
            truetype_renderer: Shared renderer instance (created if None)
            stroke_renderer: Shared renderer instance (created if None)
            barcode_renderer: Shared renderer instance (created if None)
            text_override: Optional resolved text value used instead of `text_record.text_content`
            stroke_advance_adjustments: Optional per-render stroke cursor-advance
                overrides keyed by character code.
            stroke_cursor_advances: Optional per-character cursor advances in
                normalized text-height units for single-line stroke text.
            stroke_target_ink_width_mm: Optional target visible ink span for
                stroke text, used for native-oracle cursor calibration.
            truetype_gdi_placement: The GDI cell and whole-pixel advance
                placement (``TrueTypeTextRenderer.gdi_font_placement``); a
                TrueType Text without one takes the placement of its own
                font, height and style, as Altium lays every TrueType Text
                out through GDI.
            font_policy: The policy a TrueType Text's or a caption's font is
                chosen by when this call makes the renderer (``"altium"``
                when None, or ``"embedded_first"``). A given TrueType or
                barcode renderer has its own, so giving one with a policy is
                an error.
            installed_fonts: The installed fonts a TrueType Text's or a
                caption's font is judged by when this call makes the
                renderer (this machine's when None); a given renderer keeps
                its own.

        Returns:
            TextPolygonResult for TrueType/barcode, StrokeTextResult for stroke,
            or None if rendering fails.

        Raises:
            ValueError: for an unknown ``font_policy``, or a ``font_policy``
                given with a TrueType or barcode renderer.
    """
    if font_policy is not None and (
        truetype_renderer is not None or barcode_renderer is not None
    ):
        raise ValueError(
            "render_pcb_text takes a font policy or a renderer, not both: a "
            "given renderer draws by its own font policy."
        )
    policy = _checked_font_policy(font_policy or "altium")
    text = text_override if text_override is not None else text_record.text_content
    if not text:
        return None

    # Convert coordinates to mm
    x_mm = text_record.x / _UNITS_PER_MIL * _MIL_TO_MM
    y_mm = text_record.y / _UNITS_PER_MIL * _MIL_TO_MM
    height_mm = text_record.height / _UNITS_PER_MIL * _MIL_TO_MM
    stroke_width_mm = text_record.stroke_width / _UNITS_PER_MIL * _MIL_TO_MM
    rotation = text_record.rotation
    is_mirrored = text_record.is_mirrored
    # Justification only affects frame/multiline text. For non-multiline,
    # Altium always renders at (X,Y) as bottom-left regardless of justification.
    frame_width_mm = 0.0
    frame_height_mm = 0.0
    if text_record.is_frame:
        justification = text_record.effective_justification
        frame_width_mm = text_record.textbox_rect_width / _UNITS_PER_MIL * _MIL_TO_MM
        frame_height_mm = text_record.textbox_rect_height / _UNITS_PER_MIL * _MIL_TO_MM
    else:
        justification = 3  # LEFT_BOTTOM - no offset

    # Inverted/knockout text parameters
    is_inverted = text_record.is_inverted
    margin_mm = text_record.margin_border_width / _UNITS_PER_MIL * _MIL_TO_MM

    if text_record.font_type == 2 and text_record.barcode_kind in (2, 3):
        # QR code and Data Matrix (eBarCode_QrCode, eBarCode_DataMatrix)
        from .altium_barcode_matrix import MatrixBarcodeRenderer

        return MatrixBarcodeRenderer().render_record(
            text_record,
            text,
            font_resolver,
            font_policy=(
                policy if barcode_renderer is None else barcode_renderer.font_policy
            ),
            installed_fonts=(
                installed_fonts
                if barcode_renderer is None
                else barcode_renderer.installed_fonts
            ),
        )
    if text_record.font_type == 2:
        # Barcode (eText_BarCode)
        if barcode_renderer is None:
            barcode_renderer = BarcodeRenderer(
                font_policy=policy, installed_fonts=installed_fonts
            )
        # When use_inverted_rectangle is set, textbox_rect_width/height
        # (InvRectWidth/Height) override barcode_full_width/height for
        # both bar sizing and knockout rect dimensions.
        irw_mm = 0.0
        irh_mm = 0.0
        if text_record.use_inverted_rectangle:
            irw_mm = text_record.textbox_rect_width / _UNITS_PER_MIL * _MIL_TO_MM
            irh_mm = text_record.textbox_rect_height / _UNITS_PER_MIL * _MIL_TO_MM
        return barcode_renderer.render(
            text=text,
            barcode_kind=text_record.barcode_kind,
            barcode_render_mode=text_record.barcode_render_mode,
            barcode_full_width_mm=text_record.barcode_full_width
            / _UNITS_PER_MIL
            * _MIL_TO_MM,
            barcode_full_height_mm=text_record.barcode_full_height
            / _UNITS_PER_MIL
            * _MIL_TO_MM,
            barcode_x_margin_mm=text_record.barcode_x_margin
            / _UNITS_PER_MIL
            * _MIL_TO_MM,
            barcode_y_margin_mm=text_record.barcode_y_margin
            / _UNITS_PER_MIL
            * _MIL_TO_MM,
            barcode_min_width_mm=text_record.barcode_min_width
            / _UNITS_PER_MIL
            * _MIL_TO_MM,
            barcode_inverted=text_record.barcode_inverted,
            barcode_show_text=text_record.barcode_show_text,
            barcode_font_name=text_record.barcode_font_name or "Arial",
            x_mm=x_mm,
            y_mm=y_mm,
            height_mm=height_mm,
            rotation=rotation,
            is_mirrored=is_mirrored,
            margin_mm=margin_mm,
            font_resolver=font_resolver,
            inv_rect_width_mm=irw_mm,
            inv_rect_height_mm=irh_mm,
        )
    elif text_record.font_type == 0:
        # Stroke font - inverted stroke not supported in IPC-2581
        # (Altium exports as plain stroke via UserSpecial)
        if stroke_renderer is None:
            stroke_renderer = StrokeTextRenderer()
        return stroke_renderer.render(
            text=text,
            height_mm=height_mm,
            stroke_width_mm=stroke_width_mm,
            x_mm=x_mm,
            y_mm=y_mm,
            rotation=rotation,
            is_mirrored=is_mirrored,
            stroke_font_type=text_record.stroke_font_type,
            justification=justification,
            frame_width_mm=frame_width_mm,
            frame_height_mm=frame_height_mm,
            stroke_advance_adjustments=stroke_advance_adjustments,
            stroke_cursor_advances=stroke_cursor_advances,
            target_ink_width_mm=stroke_target_ink_width_mm,
            frame_margin_mm=margin_mm if text_record.is_frame else 0.0,
        )
    else:
        # TrueType font (font_type >= 1, excluding 2=barcode)
        if truetype_renderer is None:
            truetype_renderer = TrueTypeTextRenderer(
                font_policy=policy, installed_fonts=installed_fonts
            )
        font_name = text_record.font_name or "Arial"
        return truetype_renderer.render(
            text=text,
            font_name=font_name,
            height_mm=height_mm,
            x_mm=x_mm,
            y_mm=y_mm,
            rotation=rotation,
            is_mirrored=is_mirrored,
            is_bold=text_record.is_bold,
            is_italic=text_record.is_italic,
            x_scale=(truetype_x_scale if truetype_x_scale is not None else 1.0),
            justification=justification,
            frame_width_mm=frame_width_mm,
            frame_height_mm=frame_height_mm,
            is_inverted=is_inverted,
            inverted_margin_mm=margin_mm,
            flatten_tolerance=(
                truetype_flatten_tolerance
                if truetype_flatten_tolerance is not None
                else 0.05
            ),
            font_resolver=font_resolver,
            gdi_placement=_pcb_truetype_placement(
                text_record, truetype_renderer, font_resolver, truetype_gdi_placement
            ),
        )
