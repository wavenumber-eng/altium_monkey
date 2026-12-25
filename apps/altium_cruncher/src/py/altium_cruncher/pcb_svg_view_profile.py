"""pcb-svg's board outline and cutouts from the board's Fab view:
``profile()``'s outer ring and cutouts, their path data from the Fab SVG
writer, each cutout named by its record (``FabCutout.source``), drawn with
pcb-svg's own presentation (solid or dashed outline, hatch, a label fitted
inside it), the interior cutouts alone with ``scope: interior``
(``pcb_svg_cutout_scope``).
"""

from __future__ import annotations

import html
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from altium_monkey.fab.svg import svg_profile_paths
from altium_monkey.fab.svg._lowering import _Page, _shape_path
from altium_monkey.fab.virtual import interior_cutouts
from altium_monkey.fab.virtual._cutouts import _merge_overlapping_cutouts
from altium_monkey.geom import geometry_bounds
from altium_monkey.geom.generated import (
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
    GeomPoint2D,
    GeomRing2D,
)

from .altium_cruncher_pcb_designator_layout import CcaDesignatorFit, fit_cutout_label
from .pcb_svg_cutout_scope import cutout_scope
from .pcb_svg_helpers import fab_page, style_bool, style_color, style_float
from .pcb_svg_view_artwork import ViewArtwork, object_ref, source_object_type

if TYPE_CHECKING:
    from .pcb_svg_frame import SvgFrame
    from altium_monkey.geom.generated import GeomPoint2D, GeomRing2D

# The profile's own record: the board outline names no record of its own.
_BOARD_TYPE = "altium.pcb.source"
_NM_PER_MIL = 25_400.0
# A label is fitted only into a cutout at least this wide and tall, in nm.
_LABEL_EXTENT_NM = 200_000


def outline_from_view(
    art: ViewArtwork, ctx: SvgFrame, style: Mapping[str, object]
) -> str | None:
    """``BOARD_OUTLINE``: the outer ring stroked; None without a profile,
    which draws nothing."""

    paths = svg_profile_paths(art.query, fab_page(ctx))
    if paths is None:
        return None
    identity = "board-outline.contour.0"
    attrs = element_attributes(
        art,
        ctx,
        identity,
        object_ref(art.revision, "profile", "outer"),
        _BOARD_TYPE,
        {"data-feature": "board-outline"},
    )
    stroke = _stroke(
        ctx,
        str(style.get("color") or "#000000"),
        1.0,
        _width(style, "line_width_mm", 0.10),
    )
    element = f'<path {attrs} d="{paths[0]}" fill-rule="evenodd" fill="none" {stroke}/>'
    return f'<g id="board-outline">\n{element}\n</g>'


def _polygon_to_geom_ring(poly: object) -> GeomRing2D | None:
    coords = list(getattr(getattr(poly, "exterior", None), "coords", ()))
    pts: list[GeomPoint2D] = []
    for raw in coords:
        pt = GeomPoint2D(x=round(float(raw[0])), y=round(float(raw[1])))
        if not pts or (pt.x != pts[-1].x or pt.y != pts[-1].y):
            pts.append(pt)
    if len(pts) >= 2 and pts[0].x == pts[-1].x and pts[0].y == pts[-1].y:
        pts.pop()
    if len(pts) < 3:
        return None
    return GeomRing2D(
        points=tuple(pts),
        segs=tuple(GeomPathSegmentLine() for _ in pts),
    )


def _merged_cutout_descriptor(
    ordinal: int,
    idx: int,
    shape: object,
    poly: object,
    profile_cutouts: tuple[object, ...],
    page: _Page,
) -> _Cutout:
    raw_idx = idx // 1000 if idx >= len(profile_cutouts) else idx
    raw_cutout = (
        profile_cutouts[raw_idx] if 0 <= raw_idx < len(profile_cutouts) else None
    )
    raw_source = getattr(raw_cutout, "source", "") if raw_cutout is not None else ""
    fallback_ring = (
        getattr(raw_cutout, "ring")
        if raw_cutout is not None
        else GeomRing2D(points=(), segs=())
    )
    return _Cutout(
        ordinal,
        raw_source if isinstance(raw_source, str) else "",
        _shape_path(shape, page),  # type: ignore[arg-type]
        _polygon_to_geom_ring(poly) or fallback_ring,
    )


def _build_cutout_descriptor(
    ordinal: int,
    idx: int,
    shape: object,
    poly: object,
    profile_cutouts: tuple[object, ...],
    cutout_paths: tuple[str, ...],
    raw_by_idx: Mapping[int, tuple[object, object]],
    page: _Page,
) -> _Cutout:
    if idx in raw_by_idx and raw_by_idx[idx][0] is shape and idx < len(cutout_paths):
        raw_cutout = profile_cutouts[idx]
        raw_source = getattr(raw_cutout, "source", "")
        return _Cutout(
            ordinal,
            raw_source if isinstance(raw_source, str) else "",
            cutout_paths[idx],
            getattr(raw_cutout, "ring"),
        )
    return _merged_cutout_descriptor(ordinal, idx, shape, poly, profile_cutouts, page)


def cutouts_from_view(
    art: ViewArtwork, ctx: SvgFrame, styles: dict[str, dict[str, object]]
) -> str | None:
    """``BOARD_CUTOUTS``: each cutout's hatch, outline and label, the
    interior ones alone with ``scope: interior`` (boolean-unioning overlapping
    or touching cutouts so internal crossing segments are removed); None
    without a profile, which draws nothing."""

    profile = art.query.profile()
    page_opts = fab_page(ctx)
    paths = svg_profile_paths(art.query, page_opts)
    if profile is None or paths is None:
        return None
    chosen = interior_cutouts(art.query, scope=cutout_scope(styles))
    if not chosen:
        return '<g id="board-cutouts">\n\n</g>'

    merged = _merge_overlapping_cutouts(chosen)
    raw_by_idx = {idx: (shape, poly) for idx, shape, poly in chosen}
    page = _Page(page_opts)
    color = style_color(styles, "board_cutouts", "#FF0000")
    cutouts_tuple = tuple(profile.cutouts)
    paths_tuple = tuple(paths[1])
    elements = [
        _cutout(
            art,
            ctx,
            styles,
            _build_cutout_descriptor(
                ordinal, idx, shape, poly, cutouts_tuple, paths_tuple, raw_by_idx, page
            ),
            color,
        )
        for ordinal, (idx, shape, poly) in enumerate(merged, 1)
    ]
    return '<g id="board-cutouts">\n' + "\n".join(elements) + "\n</g>"


@dataclass(frozen=True, slots=True)
class _Cutout:
    """One cutout: its place among the profile's cutouts (from 1), its
    record (empty where the view names none), path data and ring."""

    ordinal: int
    source: str
    data: str
    ring: GeomRing2D


def _cutout(
    art: ViewArtwork,
    ctx: SvgFrame,
    styles: dict[str, dict[str, object]],
    cutout: _Cutout,
    color: str,
) -> str:
    """One cutout: its hatch (a pattern and the ring filled with it), its
    outline, then its label."""

    ordinal, source, data = cutout.ordinal, cutout.source, cutout.data
    ref = object_ref(art.revision, "profile", "cutout", source)
    kind = source_object_type(source)
    index = {"data-feature-index": str(ordinal - 1)}
    output: list[str] = []
    if style_bool(styles, "board_cutouts", "hatch", True):
        pattern = f"board-cutouts.contour.{ordinal}.hatch"
        output.append(_hatch(ctx, styles, pattern, color))
        attrs = element_attributes(
            art,
            ctx,
            f"board-cutouts.hatch.{ordinal}",
            ref,
            kind,
            {"data-feature": "board-cutout-hatch", **index},
        )
        opacity = ctx.fmt(style_float(styles, "board_cutouts", "hatch_opacity", 0.55))
        output.append(
            f'<path {attrs} d="{data}" fill-rule="evenodd" '
            f'fill="url(#{html.escape(pattern, quote=True)})" '
            f'fill-opacity="{opacity}" stroke="none"/>'
        )
    dashed = styles.get("board_cutouts", {}).get("outline_style") == "dashed"
    attrs = element_attributes(
        art,
        ctx,
        f"board-cutouts.contour.{ordinal}",
        ref,
        kind,
        {"data-feature": "board-cutout", **index},
    )
    attrs += f' data-outline-style="{"dashed" if dashed else "solid"}"'
    if dashed:
        dash = ctx.fmt(
            _at_least_a_step(
                ctx, style_float(styles, "board_cutouts", "outline_dash_mm", 1.5)
            )
        )
        attrs += f' stroke-dasharray="{dash} {dash}"'
    stroke = _stroke(
        ctx,
        color,
        style_float(styles, "board_cutouts", "outline_opacity", 1.0),
        _width(styles.get("board_cutouts", {}), "outline_width_mm", 0.15),
    )
    output.append(
        f'<path {attrs} d="{data}" fill-rule="evenodd" fill="none" {stroke}/>'
    )
    label = _label(art, ctx, styles, cutout, color)
    if label:
        output.append(label)
    return "\n".join(output)


def _label(
    art: ViewArtwork,
    ctx: SvgFrame,
    styles: dict[str, dict[str, object]],
    cutout: _Cutout,
    color: str,
) -> str:
    """The configured label fitted inside the cutout
    (``fit_cutout_label``); none for a cutout too small to hold one, or
    where it does not fit."""

    style = styles.get("board_cutouts", {})
    text = str(style.get("label") or "").strip()
    bounds = geometry_bounds(cutout.ring)
    if (
        not text
        or min(bounds.max.x - bounds.min.x, bounds.max.y - bounds.min.y)
        < _LABEL_EXTENT_NM
    ):
        return ""
    fit = fit_cutout_label(_label_points(ctx, cutout.ring), text, style)
    if fit is None:
        return ""
    attrs = element_attributes(
        art,
        ctx,
        f"board-cutouts.label.{cutout.ordinal}",
        object_ref(art.revision, "profile", "cutout", cutout.source),
        source_object_type(cutout.source),
        {
            "data-feature": "board-cutout-label",
            "data-feature-index": str(cutout.ordinal - 1),
        },
    )
    paint = str(style.get("label_color") or "") or color
    opacity = style_float(styles, "board_cutouts", "label_opacity", 1.0)
    font_family = str(style.get("font_family") or "sans-serif")
    font_weight = str(style.get("font_weight") or "700")
    return _label_text(
        ctx, fit, text, attrs, paint, opacity, font_family=font_family, font_weight=font_weight
    )


def _label_text(
    ctx: SvgFrame,
    fit: CcaDesignatorFit,
    text: str,
    attrs: str,
    paint: str,
    opacity: float,
    *,
    font_family: str = "sans-serif",
    font_weight: str = "700",
) -> str:
    """The label's text, turned about its centre where the fit turns it; in
    a mirrored view, reflected about its centre so it reads."""

    x, y = (ctx.fmt(value) for value in fit.center_mm)
    transform = (
        f' transform="rotate({ctx.fmt(fit.rotation_degrees)} {x} {y})"'
        if fit.rotation_degrees
        else ""
    )
    element = (
        f'<text {attrs} x="{x}" y="{y}"{transform} text-anchor="middle" '
        f'dominant-baseline="central" font-size="{ctx.fmt(fit.font_size_mm)}" '
        f'fill="{html.escape(paint, quote=True)}" fill-opacity="{ctx.fmt(opacity)}" '
        f'font-family="{html.escape(font_family, quote=True)}" '
        f'font-weight="{html.escape(font_weight, quote=True)}">{html.escape(text)}</text>'
    )
    if not ctx.options.mirror:
        return element
    reflection = ctx.fmt(2 * fit.center_mm[0])
    return (
        '<g data-feature="board-cutout-label-orientation" '
        f'transform="translate({reflection} 0) scale(-1 1)">{element}</g>'
    )


def _label_points(ctx: SvgFrame, ring: GeomRing2D) -> tuple[tuple[float, float], ...]:
    """A cutout ring on the canvas in mm, its arcs flattened within 100 nm,
    as a label is fitted inside it."""

    from altium_monkey.fab.geometry.planar_offset import _flatten_ring

    left, top = ctx.min_x_mils * _NM_PER_MIL, ctx.max_y_mils * _NM_PER_MIL
    return tuple(
        ((x - left) / 1_000_000, (top - y) / 1_000_000)
        for x, y in _flatten_ring(ring, 100.0)
    )


def cutout_canvas_points(ctx: SvgFrame, ring: GeomRing2D) -> list[tuple[float, float]]:
    """A cutout ring on the canvas in mm, its arcs sampled as the board
    outline sampler samples them (``_linearized_outline_points``)."""

    from .altium_cruncher_mate_graphics import _linearized_outline_points

    vertices = _ring_outline_vertices(ring)
    return [
        (ctx.x_to_svg(x), ctx.y_to_svg(y))
        for x, y in _linearized_outline_points({"vertices": vertices})
    ]


def _hatch(
    ctx: SvgFrame,
    styles: dict[str, dict[str, object]],
    identity: str,
    color: str,
) -> str:
    """The hatch pattern, its spacing and line at least one grid step."""

    style = styles.get("board_cutouts", {})
    spacing = ctx.fmt(
        _at_least_a_step(
            ctx, style_float(styles, "board_cutouts", "hatch_spacing_mm", 2.0)
        )
    )
    angle = ctx.fmt(style_float(styles, "board_cutouts", "hatch_angle_deg", 45.0))
    width = ctx.fmt(
        _at_least_a_step(
            ctx, style_float(styles, "board_cutouts", "hatch_line_width_mm", 0.08)
        )
    )
    paint = str(style.get("hatch_color") or "") or color
    return (
        f'<defs><pattern id="{html.escape(identity, quote=True)}" '
        f'patternUnits="userSpaceOnUse" width="{spacing}" height="{spacing}" '
        f'patternTransform="rotate({angle})"><line x1="0" y1="0" x2="0" '
        f'y2="{spacing}" stroke="{html.escape(paint, quote=True)}" '
        f'stroke-width="{width}" stroke-linecap="butt"/></pattern></defs>'
    )


def _at_least_a_step(ctx: SvgFrame, value: float) -> float:
    """A pattern length below the written grid is drawn at one grid step."""

    step = 10.0**-ctx.precision
    return value if float(ctx.fmt(value) or 0) > 0 else max(value, step)


def _width(style: Mapping[str, object], name: str, default: float) -> float:
    """A stroke width in mm, to the nanometre, as the renderer strokes it."""

    value = style_float({"style": dict(style)}, "style", name, default)
    return round(value * 1_000_000) / 1_000_000


def _stroke(ctx: SvgFrame, color: str, opacity: float, width: float) -> str:
    return (
        f'stroke="{html.escape(color, quote=True)}" stroke-opacity="{ctx.fmt(opacity)}" '
        f'stroke-width="{ctx.fmt(width)}" stroke-linecap="round" stroke-linejoin="round"'
    )


def element_attributes(
    art: ViewArtwork,
    ctx: SvgFrame,
    identity: str,
    ref: str,
    object_type: str,
    values: Mapping[str, str],
) -> str:
    """An element's id and, with metadata, its key, ref, type, links and
    values (the renderer's ``source_attributes`` order)."""

    parts = [f'id="{html.escape(identity, quote=True)}"']
    if ctx.options.metadata:
        links = [{"object_ref": ref, "object_type": object_type, "role": "primary"}]
        parts.extend(
            (
                f'data-element-key="{html.escape(identity, quote=True)}"',
                f'data-object-ref="{html.escape(ref, quote=True)}"',
                f'data-object-type="{html.escape(object_type, quote=True)}"',
                'data-ir-object-links="'
                + html.escape(
                    json.dumps(links, sort_keys=True, separators=(",", ":")),
                    quote=True,
                )
                + '"',
            )
        )
    parts.extend(
        f'{name}="{html.escape(value, quote=True)}"' for name, value in values.items()
    )
    return " ".join(parts)


def _ring_outline_vertices(ring: GeomRing2D) -> list[dict[str, object]]:
    """A view ring as the board outline sampler's vertices: each point in
    mils, and each arc stated as a saved arc is, counter-clockwise from its
    start angle to its end angle, so a clockwise arc runs from its end."""
    count = len(ring.points)
    vertices: list[dict[str, object]] = []
    for index, segment in enumerate(ring.segs):
        start, end = ring.points[index], ring.points[(index + 1) % count]
        vertex: dict[str, object] = {
            "x_mils": start.x / _NM_PER_MIL,
            "y_mils": start.y / _NM_PER_MIL,
            "segment": "line",
        }
        center = _arc_center(segment, start, end)
        if center is not None:
            first, last = _angle(start, center), _angle(end, center)
            if getattr(segment, "direction", "ccw") == "cw":
                first, last = last, first
            vertex.update(
                segment="arc",
                center_mils=[center[0] / _NM_PER_MIL, center[1] / _NM_PER_MIL],
                radius_mils=math.dist((start.x, start.y), center) / _NM_PER_MIL,
                start_angle_degrees=first,
                end_angle_degrees=last,
            )
        vertices.append(vertex)
    return vertices


def _arc_center(
    segment: object, start: GeomPoint2D, end: GeomPoint2D
) -> tuple[float, float] | None:
    """A ring segment's arc centre in nm; None for a line or a curve no
    saved outline holds."""
    if isinstance(segment, GeomPathSegmentCircularArc):
        return float(segment.center.x), float(segment.center.y)
    if not isinstance(segment, GeomPathSegmentCircularArcByRadius):
        return None
    dx, dy = end.x - start.x, end.y - start.y
    chord = math.hypot(dx, dy)
    mid = ((start.x + end.x) / 2.0, (start.y + end.y) / 2.0)
    if chord <= 0.0:
        return mid
    radius = float(segment.radius)
    height = math.sqrt(max(0.0, radius * radius - (chord / 2.0) ** 2))
    if (segment.direction == "cw") != segment.major_arc:
        height = -height
    return mid[0] - dy * height / chord, mid[1] + dx * height / chord


def _angle(point: GeomPoint2D, center: tuple[float, float]) -> float:
    """A point's angle about a centre, in degrees from 0 to 360."""
    return math.degrees(math.atan2(point.y - center[1], point.x - center[0])) % 360.0
