"""Flat SVG annotations for rigid-flex bend lines.

This module intentionally does not fold or otherwise deform board geometry.
It reads the bend lines and region outlines of the board's Fab view
(``BendLineSource.from_view``: ``regions()``, each bend in the board's
frame, which the view lifts from the region-local frame ``BoardRegions/Data``
saves them in).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
import html
from math import hypot, isfinite
from typing import TYPE_CHECKING

from msgspec import UnsetType
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabBend
    from altium_monkey.geom.generated import GeomPlanarRegion
    from .pcb_svg_frame import SvgFrame


BEND_LINES_LAYER_ID = 9015
DEFAULT_BEND_LINE_COLOR = "#D97706"
_MM_TO_MIL = 1.0 / 0.0254
_NM_PER_MIL = 25_400.0
# A region's outline then its holes, each ring's points in mils.
Rings = tuple[tuple[tuple[float, float], ...], ...]


@dataclass(frozen=True)
class BoardSpaceBendLine:
    """One valid source bend line after its region-local translation."""

    region_index: int
    region_name: str
    source_index: int
    fold_index: int | None
    angle_deg: float | None
    radius_mils: float | None
    x1_mils: float
    y1_mils: float
    x2_mils: float
    y2_mils: float
    clip_to_region: bool = True
    extension_mm: float = 0.0


@dataclass(frozen=True)
class BendLineSource:
    """The board regions' bend lines in board space and each region's
    outline and holes in mils, by region index, from the board's Fab view
    (``from_view``)."""

    lines: tuple[BoardSpaceBendLine, ...]
    rings: Mapping[int, Rings]

    @classmethod
    def from_view(cls, query: FabView) -> BendLineSource:
        """Each of ``regions()``' bends as stated (in the board's frame, a
        line missing an endpoint left out by the view), and its outline's
        exact arcs flattened as the board material's."""
        lines: list[BoardSpaceBendLine] = []
        rings: dict[int, Rings] = {}
        for region in query.regions():
            index = int(region.id.rsplit(".", 1)[1])
            name = region.name or f"Board region {index + 1}"
            rings[index] = _view_rings(region.outline)
            lines.extend(
                _view_bend_line(index, name, number, bend)
                for number, bend in enumerate(region.bends)
            )
        return cls(_distinct_bend_lines(lines), rings)


def _view_bend_line(
    region_index: int, region_name: str, source_index: int, bend: FabBend
) -> BoardSpaceBendLine:
    return BoardSpaceBendLine(
        region_index=region_index,
        region_name=region_name,
        source_index=source_index,
        fold_index=None if isinstance(bend.fold, UnsetType) else bend.fold,
        angle_deg=bend.angle / 1000.0,
        radius_mils=bend.radius / _NM_PER_MIL,
        x1_mils=bend.start.x / _NM_PER_MIL,
        y1_mils=bend.start.y / _NM_PER_MIL,
        x2_mils=bend.end.x / _NM_PER_MIL,
        y2_mils=bend.end.y / _NM_PER_MIL,
    )


def _view_rings(outline: GeomPlanarRegion) -> Rings:
    from .altium_cruncher_pcb_svg_substrate import ring_mils

    holes = () if isinstance(outline.holes, UnsetType) else tuple(outline.holes)
    found: list[tuple[tuple[float, float], ...]] = []
    for ring in (outline.outer, *holes):
        points, _ = ring_mils(ring)
        if len(points) > 1 and points[0] == points[-1]:
            points.pop()
        found.append(tuple(points))
    return tuple(found)


def _distinct_bend_lines(
    candidates: Iterable[BoardSpaceBendLine],
) -> tuple[BoardSpaceBendLine, ...]:
    result: list[BoardSpaceBendLine] = []
    seen: set[tuple[object, ...]] = set()
    for line in candidates:
        key = (
            line.region_index,
            line.fold_index,
            line.angle_deg,
            line.radius_mils,
            line.x1_mils,
            line.y1_mils,
            line.x2_mils,
            line.y2_mils,
        )
        if key not in seen:
            seen.add(key)
            result.append(line)
    return tuple(result)


class BendLinesRenderer:
    """Render region-clipped bend annotations from Monkey's semantic model."""

    def render(
        self,
        ctx: SvgFrame,
        source: BendLineSource,
        style: Mapping[str, object],
    ) -> list[str]:
        if not style.get("enabled", True):
            return []
        bends = display_bend_lines(source, style)
        if not bends:
            return []

        clip_paths = _active_clip_paths(ctx, bends, source.rings)
        attrs = _group_attributes(ctx, style)
        lines = [f"<g {' '.join(attrs)}>"]
        lines.extend(_clip_definitions(clip_paths))
        for bend in bends:
            if not bend.clip_to_region or bend.region_index in clip_paths:
                lines.append(_bend_svg_line(ctx, bend))
        lines.append("</g>")
        return lines

    def bounds_mm(
        self,
        ctx: SvgFrame,
        source: BendLineSource,
        style: Mapping[str, object],
    ) -> tuple[float, float, float, float] | None:
        """Return displayed annotation bounds in the unmirrored SVG frame."""

        if not style.get("enabled", True):
            return None
        bends = display_bend_lines(source, style)
        if not bends:
            return None
        x_values = tuple(
            value
            for bend in bends
            for value in (ctx.x_to_svg(bend.x1_mils), ctx.x_to_svg(bend.x2_mils))
        )
        y_values = tuple(
            value
            for bend in bends
            for value in (ctx.y_to_svg(bend.y1_mils), ctx.y_to_svg(bend.y2_mils))
        )
        padding = _positive_float(style.get("line_width_mm", 0.15), 0.15) / 2.0
        return (
            min(x_values) - padding,
            min(y_values) - padding,
            max(x_values) + padding,
            max(y_values) + padding,
        )


def bend_line_view_bounds(
    ctx: SvgFrame,
    source: BendLineSource,
    style: Mapping[str, object],
    *,
    requested: bool,
    mirror: bool,
) -> tuple[tuple[float, float, float, float], ...]:
    """Return zero or one view-box bounds entries for bend annotations."""

    if not requested:
        return ()
    bounds = BendLinesRenderer().bounds_mm(ctx, source, style)
    if bounds is None:
        return ()
    if mirror:
        bounds = (
            ctx.width_mm - bounds[2],
            bounds[1],
            ctx.width_mm - bounds[0],
            bounds[3],
        )
    return (bounds,)


def display_bend_lines(
    source: BendLineSource,
    style: Mapping[str, object],
) -> tuple[BoardSpaceBendLine, ...]:
    """Resolve region chords and apply the configured per-end overrun."""

    extension = _nonnegative_float(style.get("extension_mm", 1.0), 1.0)
    return tuple(
        _display_bend_line(bend, source.rings, extension) for bend in source.lines
    )


def _active_clip_paths(
    ctx: SvgFrame,
    bends: Iterable[BoardSpaceBendLine],
    rings: Mapping[int, Rings],
) -> dict[int, str]:
    result: dict[int, str] = {}
    for region_index in sorted(
        {line.region_index for line in bends if line.clip_to_region}
    ):
        if region_index in rings and (path := _region_path(ctx, rings[region_index])):
            result[region_index] = path
    return result


def _display_bend_line(
    bend: BoardSpaceBendLine,
    rings: Mapping[int, Rings],
    extension_mm: float,
) -> BoardSpaceBendLine:
    if bend.region_index not in rings:
        return bend
    chord = _region_chord(bend, rings[bend.region_index])
    if chord is None:
        return bend
    (x1, y1), (x2, y2) = chord
    length = hypot(x2 - x1, y2 - y1)
    if length <= 0.0:
        return bend
    overrun = extension_mm * _MM_TO_MIL
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    return replace(
        bend,
        x1_mils=x1 - ux * overrun,
        y1_mils=y1 - uy * overrun,
        x2_mils=x2 + ux * overrun,
        y2_mils=y2 + uy * overrun,
        clip_to_region=extension_mm <= 0.0,
        extension_mm=extension_mm,
    )


def _region_chord(
    bend: BoardSpaceBendLine,
    rings: Rings,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    polygon = _region_polygon_mils(rings)
    if polygon is None:
        return None
    dx, dy = bend.x2_mils - bend.x1_mils, bend.y2_mils - bend.y1_mils
    length = hypot(dx, dy)
    if length <= 0.0:
        return None
    ux, uy = dx / length, dy / length
    midpoint = Point(
        (bend.x1_mils + bend.x2_mils) / 2.0,
        (bend.y1_mils + bend.y2_mils) / 2.0,
    )
    min_x, min_y, max_x, max_y = polygon.bounds
    reach = hypot(max_x - min_x, max_y - min_y) + length + 1.0
    axis = LineString(
        (
            (midpoint.x - ux * reach, midpoint.y - uy * reach),
            (midpoint.x + ux * reach, midpoint.y + uy * reach),
        )
    )
    segments = _line_segments(polygon.intersection(axis))
    if not segments:
        return None
    segment = min(segments, key=lambda item: (item.distance(midpoint), -item.length))
    coordinates = tuple(segment.coords)
    if len(coordinates) < 2:
        return None
    endpoints = (coordinates[0], coordinates[-1])
    return tuple(
        sorted(
            endpoints,
            key=lambda point: (
                (point[0] - midpoint.x) * ux + (point[1] - midpoint.y) * uy
            ),
        )
    )  # type: ignore[return-value]


def _region_polygon_mils(rings: Rings) -> Polygon | None:
    if not rings or len(rings[0]) < 3:
        return None
    holes = tuple(ring for ring in rings[1:] if len(ring) >= 3)
    polygon = Polygon(rings[0], holes)
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    return polygon if isinstance(polygon, Polygon) and not polygon.is_empty else None


def _line_segments(geometry: BaseGeometry) -> tuple[LineString, ...]:
    if isinstance(geometry, LineString):
        return (geometry,) if geometry.length > 0.0 else ()
    return tuple(
        part
        for child in getattr(geometry, "geoms", ())
        for part in _line_segments(child)
    )


def _group_attributes(ctx: SvgFrame, style: Mapping[str, object]) -> list[str]:
    color = html.escape(str(style.get("color", DEFAULT_BEND_LINE_COLOR)))
    opacity = _finite_float(style.get("opacity", 0.8), 0.8)
    width = _positive_float(style.get("line_width_mm", 0.15), 0.15)
    attrs = ['id="layer-BEND_LINES"']
    if ctx.options.metadata:
        attrs.extend(
            [
                f'data-layer-id="{BEND_LINES_LAYER_ID}"',
                'data-layer-key="BEND_LINES"',
                'data-layer-name="BEND_LINES"',
                'data-layer-origin="board-regions-bend-lines"',
            ]
        )
    attrs.extend(
        [
            'fill="none"',
            f'stroke="{color}"',
            f'stroke-width="{ctx.fmt(width)}"',
            f'opacity="{ctx.fmt(min(1.0, max(0.0, opacity)))}"',
            'stroke-linecap="butt"',
        ]
    )
    if str(style.get("line_style", "dashed")).strip().lower() == "dashed":
        dash = ctx.fmt(_positive_float(style.get("dash_length_mm", 0.5), 0.5))
        gap = ctx.fmt(_positive_float(style.get("dash_gap_mm", 0.3), 0.3))
        attrs.append(f'stroke-dasharray="{dash} {gap}"')
    return attrs


def _clip_definitions(clip_paths: Mapping[int, str]) -> list[str]:
    if not clip_paths:
        return []
    lines = ["<defs>"]
    for region_index, path in clip_paths.items():
        lines.append(
            f'<clipPath id="bend-lines-region-{region_index}">'
            f'<path d="{path}" fill-rule="evenodd" clip-rule="evenodd"/>'
            "</clipPath>"
        )
    lines.append("</defs>")
    return lines


def _bend_svg_line(ctx: SvgFrame, bend: BoardSpaceBendLine) -> str:
    metadata = _bend_metadata(bend) if ctx.options.metadata else []
    clip = (
        f'clip-path="url(#bend-lines-region-{bend.region_index})" '
        if bend.clip_to_region
        else ""
    )
    return (
        f'<line x1="{ctx.fmt(ctx.x_to_svg(bend.x1_mils))}" '
        f'y1="{ctx.fmt(ctx.y_to_svg(bend.y1_mils))}" '
        f'x2="{ctx.fmt(ctx.x_to_svg(bend.x2_mils))}" '
        f'y2="{ctx.fmt(ctx.y_to_svg(bend.y2_mils))}" '
        f"{clip}"
        f"{' '.join(metadata)}/>"
    )


def _bend_metadata(bend: BoardSpaceBendLine) -> list[str]:
    metadata = [
        f'data-region-index="{bend.region_index}"',
        f'data-region-name="{html.escape(bend.region_name)}"',
        f'data-source-index="{bend.source_index}"',
    ]
    optional = (
        ("fold-index", bend.fold_index),
        ("angle-deg", bend.angle_deg),
        ("radius-mils", bend.radius_mils),
        ("extension-mm", bend.extension_mm),
    )
    metadata.extend(
        f'data-{name}="{value:g}"' for name, value in optional if value is not None
    )
    return metadata


def _region_path(ctx: SvgFrame, rings: Rings) -> str:
    paths: list[str] = []
    for points in rings:
        ring = _ring_path(ctx, points)
        if ring:
            paths.append(ring)
    return " ".join(paths)


def _ring_path(ctx: SvgFrame, points: tuple[tuple[float, float], ...]) -> str:
    if len(points) < 3:
        return ""
    coordinates = [(ctx.x_to_svg(x), ctx.y_to_svg(y)) for x, y in points]
    first_x, first_y = coordinates[0]
    commands = [f"M {ctx.fmt(first_x)} {ctx.fmt(first_y)}"]
    commands.extend(f"L {ctx.fmt(x)} {ctx.fmt(y)}" for x, y in coordinates[1:])
    commands.append("Z")
    return " ".join(commands)


def _finite_float(value: object, default: float) -> float:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return parsed if isfinite(parsed) else default


def _positive_float(value: object, default: float) -> float:
    parsed = _finite_float(value, default)
    return parsed if parsed > 0.0 else default


def _nonnegative_float(value: object, default: float) -> float:
    parsed = _finite_float(value, default)
    return parsed if parsed >= 0.0 else default


__all__ = [
    "BEND_LINES_LAYER_ID",
    "BendLinesRenderer",
    "BoardSpaceBendLine",
    "bend_line_view_bounds",
    "BendLineSource",
    "display_bend_lines",
]
