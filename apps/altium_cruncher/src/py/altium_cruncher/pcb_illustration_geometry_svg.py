"""Adapt renderer-neutral Geometer C0 illustration geometry to SVG markup."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import math
import xml.etree.ElementTree as ET

_SVG = "http://www.w3.org/2000/svg"
_CLOSED_TOL = 1e-9
_ZERO_STEP_TOL = 1e-12
_ARC_SAMPLE_STEP_RAD = math.radians(15.0)
_BEZIER_SAMPLE_STEPS = 8

type Point2 = tuple[float, float]
type Segment2 = tuple[Point2, Point2]


def geometry_svg(rendered: object, outline_width_mm: float) -> tuple[str, tuple[Segment2, ...]]:
    """Return SVG markup and sampled outline chords used by board annotation."""
    geometry = rendered.geometry  # type: ignore[attr-defined]
    root = ET.Element(f"{{{_SVG}}}svg")
    _append_background(root, geometry)
    _append_surfaces(root, geometry)
    _append_paths(root, geometry)
    outline = _outline_segments(geometry.paths, outline_width_mm)
    return ET.tostring(root, encoding="unicode"), outline


def _is_closed_path(points: Sequence[Sequence[float]]) -> bool:
    if len(points) < 3:
        return False
    x0, y0 = float(points[0][0]), float(points[0][1])
    xl, yl = float(points[-1][0]), float(points[-1][1])
    return abs(x0 - xl) <= _CLOSED_TOL and abs(y0 - yl) <= _CLOSED_TOL


def _subpath_step_command(
    seg: object,
    px: float,
    py: float,
    nx: float,
    ny: float,
    num: Callable[[float], str],
) -> str | None:
    if abs(nx - px) <= _ZERO_STEP_TOL and abs(ny - py) <= _ZERO_STEP_TOL:
        return None
    return _segment_svg_command(seg, px, py, nx, ny, num)


def _append_c0_path_commands(
    points: Sequence[Sequence[float]],
    segs: Sequence[object],
    closed: bool,
    num: Callable[[float], str],
    parts: list[str],
) -> None:
    px, py = float(points[0][0]), -float(points[0][1])
    last_index = len(segs) - 1
    for index, seg in enumerate(segs):
        if closed and index == last_index and _seg_kind(seg) == "line":
            parts.append("Z")
            return
        nx, ny = float(points[index + 1][0]), -float(points[index + 1][1])
        cmd = _subpath_step_command(seg, px, py, nx, ny, num)
        if cmd is not None:
            parts.append(cmd)
            px, py = nx, ny


def svg_subpath_from_c0_path(
    points: Sequence[Sequence[float]],
    segs: Sequence[object],
    *,
    fmt: Callable[[float], str] | None = None,
) -> str:
    """Format one C0 chained path (+Y-up mm) as an SVG subpath string (+Y-down mm)."""
    if len(points) < 2 or len(segs) + 1 != len(points):
        return ""
    num = _number if fmt is None else fmt
    closed = _is_closed_path(points)
    parts: list[str] = [f"M{num(float(points[0][0]))} {num(-float(points[0][1]))}"]
    _append_c0_path_commands(points, segs, closed, num, parts)
    if len(parts) == 1:
        return ""
    if closed and parts[-1] != "Z":
        parts.append("Z")
    return "".join(parts)


def sample_c0_path_segments(
    points: Sequence[Sequence[float]],
    segs: Sequence[object],
    *,
    mirror_x: bool = False,
) -> list[Segment2]:
    """Sample a C0 path (+Y-up) into SVG-frame (+Y-down) chord segments."""
    if len(points) < 2 or len(segs) + 1 != len(points):
        return []
    out: list[Segment2] = []
    for index, seg in enumerate(segs):
        p0 = (float(points[index][0]), float(points[index][1]))
        p1 = (float(points[index + 1][0]), float(points[index + 1][1]))
        raw_pts = _sample_segment_view_points(seg, p0, p1)
        for a, b in zip(raw_pts, raw_pts[1:], strict=False):
            ax = -a[0] if mirror_x else a[0]
            bx = -b[0] if mirror_x else b[0]
            out.append(((ax, -a[1]), (bx, -b[1])))
    return out


def _number(value: float) -> str:
    value = 0.0 if value == 0 else value
    return f"{value:.10g}"


def _seg_kind(seg: object) -> str:
    if isinstance(seg, tuple):
        return str(seg[0])
    return str(getattr(seg, "kind", "line"))


def _arc_fields(seg: object) -> tuple[float, bool, bool]:
    if isinstance(seg, tuple):
        return float(seg[1]), str(seg[2]) == "cw", bool(seg[3])
    direction = getattr(seg, "direction", "ccw")
    dir_str = str(getattr(direction, "value", direction))
    return float(getattr(seg, "radius")), dir_str == "cw", bool(getattr(seg, "major_arc"))


def _bezier_controls(seg: object) -> Sequence[Sequence[float]]:
    if isinstance(seg, tuple):
        return seg[1]
    return getattr(seg, "control_points", ())


def _segment_svg_command(
    seg: object,
    px: float,
    py: float,
    nx: float,
    ny: float,
    num: Callable[[float], str],
) -> str:
    kind = _seg_kind(seg)
    if kind in ("circular_arc_by_radius", "arc"):
        radius, is_cw, major_arc = _arc_fields(seg)
        chord = math.hypot(nx - px, ny - py)
        clamped_r = max(radius, 0.5 * chord)
        r_text = num(clamped_r)
        large = "1" if major_arc else "0"
        # View plane is +Y-up while SVG is +Y-down: view CW maps to SVG sweep=1, CCW to 0.
        sweep = "1" if is_cw else "0"
        return f"A{r_text} {r_text} 0 {large} {sweep} {num(nx)} {num(ny)}"
    if kind == "bezier":
        controls = _bezier_controls(seg)
        if len(controls) == 2:
            c1x, c1y = float(controls[0][0]), -float(controls[0][1])
            c2x, c2y = float(controls[1][0]), -float(controls[1][1])
            return (
                f"C{num(c1x)} {num(c1y)} {num(c2x)} {num(c2y)} "
                f"{num(nx)} {num(ny)}"
            )
        if len(controls) == 1:
            c1x, c1y = float(controls[0][0]), -float(controls[0][1])
            return f"Q{num(c1x)} {num(c1y)} {num(nx)} {num(ny)}"
    return f"L{num(nx)} {num(ny)}"


def _sample_segment_view_points(
    seg: object, p0: Point2, p1: Point2
) -> list[Point2]:
    kind = _seg_kind(seg)
    if kind in ("circular_arc_by_radius", "arc"):
        radius, is_cw, major_arc = _arc_fields(seg)
        return _sample_arc_points(p0, p1, radius, is_cw, major_arc)
    if kind == "bezier":
        controls = _bezier_controls(seg)
        if len(controls) == 2:
            return _sample_cubic_bezier(
                p0,
                (float(controls[0][0]), float(controls[0][1])),
                (float(controls[1][0]), float(controls[1][1])),
                p1,
            )
        if len(controls) == 1:
            return _sample_quadratic_bezier(
                p0,
                (float(controls[0][0]), float(controls[0][1])),
                p1,
            )
    return [p0, p1]


def _directed_arc_sweep(a0: float, a1: float, is_cw: bool) -> float:
    tau = 2.0 * math.pi
    mag = ((a0 - a1) if is_cw else (a1 - a0)) % tau
    if mag <= 0.0:
        mag = tau
    return -mag if is_cw else mag


def _sample_arc_points(
    p0: Point2, p1: Point2, radius: float, is_cw: bool, major_arc: bool
) -> list[Point2]:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    chord = math.hypot(dx, dy)
    if chord <= _ZERO_STEP_TOL or radius <= 0.0:
        return [p0, p1]
    clamped_r = max(radius, 0.5 * chord)
    h = math.sqrt(max(0.0, clamped_r * clamped_r - 0.25 * chord * chord))
    nx, ny = -dy / chord, dx / chord
    side = (-1.0 if is_cw else 1.0) * (-1.0 if major_arc else 1.0)
    cx = 0.5 * (p0[0] + p1[0]) + side * nx * h
    cy = 0.5 * (p0[1] + p1[1]) + side * ny * h
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    delta = _directed_arc_sweep(a0, a1, is_cw)
    steps = max(4, int(math.ceil(abs(delta) / _ARC_SAMPLE_STEP_RAD)))
    return [
        p0,
        *(
            (
                cx + clamped_r * math.cos(a0 + delta * (step / steps)),
                cy + clamped_r * math.sin(a0 + delta * (step / steps)),
            )
            for step in range(1, steps)
        ),
        p1,
    ]


def _sample_cubic_bezier(
    p0: Point2, c1: Point2, c2: Point2, p1: Point2
) -> list[Point2]:
    pts = [p0]
    for step in range(1, _BEZIER_SAMPLE_STEPS):
        t = step / _BEZIER_SAMPLE_STEPS
        mt = 1.0 - t
        x = (
            mt * mt * mt * p0[0]
            + 3.0 * mt * mt * t * c1[0]
            + 3.0 * mt * t * t * c2[0]
            + t * t * t * p1[0]
        )
        y = (
            mt * mt * mt * p0[1]
            + 3.0 * mt * mt * t * c1[1]
            + 3.0 * mt * t * t * c2[1]
            + t * t * t * p1[1]
        )
        pts.append((x, y))
    pts.append(p1)
    return pts


def _sample_quadratic_bezier(p0: Point2, c1: Point2, p1: Point2) -> list[Point2]:
    pts = [p0]
    for step in range(1, _BEZIER_SAMPLE_STEPS):
        t = step / _BEZIER_SAMPLE_STEPS
        mt = 1.0 - t
        x = mt * mt * p0[0] + 2.0 * mt * t * c1[0] + t * t * p1[0]
        y = mt * mt * p0[1] + 2.0 * mt * t * c1[1] + t * t * p1[1]
        pts.append((x, y))
    pts.append(p1)
    return pts


def _append_background(root: ET.Element, geometry: object) -> None:
    presentation = geometry.presentation  # type: ignore[attr-defined]
    if presentation.transparent_background:
        return
    bounds = geometry.bounds  # type: ignore[attr-defined]
    if bounds is None:
        return
    ET.SubElement(
        root,
        f"{{{_SVG}}}rect",
        {
            "x": _number(bounds.min[0]),
            "y": _number(-bounds.max[1]),
            "width": _number(bounds.max[0] - bounds.min[0]),
            "height": _number(bounds.max[1] - bounds.min[1]),
            "fill": presentation.background,
        },
    )


def _ring_commands(ring: object) -> list[str]:
    points = ring.points  # type: ignore[attr-defined]
    if not points:
        return []
    segs = getattr(ring, "segs", None)
    x0, y0 = float(points[0][0]), -float(points[0][1])
    commands = [f"M{_number(x0)} {_number(y0)}"]
    if segs is None:
        commands.extend(
            f"L{_number(float(px))} {_number(-float(py))}" for px, py in points[1:]
        )
        commands.append("Z")
        return commands
    px, py = x0, y0
    count = len(points)
    for index, seg in enumerate(segs):
        nxt = points[(index + 1) % count]
        nx, ny = float(nxt[0]), -float(nxt[1])
        if index == count - 1 and _seg_kind(seg) == "line":
            break
        if abs(nx - px) <= _ZERO_STEP_TOL and abs(ny - py) <= _ZERO_STEP_TOL:
            continue
        commands.append(_segment_svg_command(seg, px, py, nx, ny, _number))
        px, py = nx, ny
    commands.append("Z")
    return commands


def _layer_commands(layer: object) -> list[str]:
    commands: list[str] = []
    for region in layer.regions:  # type: ignore[attr-defined]
        commands.extend(_ring_commands(region.outer))
        for hole in region.holes or ():
            commands.extend(_ring_commands(hole))
    return commands


def _append_surfaces(root: ET.Element, geometry: object) -> None:
    presentation = geometry.presentation  # type: ignore[attr-defined]
    for surface in geometry.surfaces:  # type: ignore[attr-defined]
        for layer in surface.layers:
            commands = _layer_commands(layer)
            if not commands:
                continue
            attributes = {
                "d": "".join(commands),
                "fill": layer.fill,
                "fill-rule": presentation.fill_rule,
                "stroke": layer.fill,
                "stroke-width": _number(presentation.seam_width),
                "stroke-linejoin": presentation.line_join,
            }
            if layer.opacity < 0.999:
                attributes["opacity"] = _number(layer.opacity)
            ET.SubElement(root, f"{{{_SVG}}}path", attributes)


def _append_paths(root: ET.Element, geometry: object) -> None:
    presentation = geometry.presentation  # type: ignore[attr-defined]
    paths = geometry.paths  # type: ignore[attr-defined]
    index = 0
    total = len(paths)
    while index < total:
        first = paths[index]
        color = first.color
        width = float(first.width)
        chunks: list[str] = []
        end = index
        while (
            end < total
            and paths[end].color == color
            and abs(float(paths[end].width) - width) <= 1e-15
        ):
            sub = svg_subpath_from_c0_path(paths[end].points, paths[end].segs)
            if sub:
                chunks.append(sub)
            end += 1
        if chunks:
            ET.SubElement(
                root,
                f"{{{_SVG}}}path",
                {
                    "d": "".join(chunks),
                    "fill": "none",
                    "stroke": color,
                    "stroke-width": _number(width),
                    "stroke-linecap": presentation.line_cap,
                    "stroke-linejoin": presentation.line_join,
                },
            )
        index = end


def _outline_segments(
    paths: Sequence[object], outline_width_mm: float
) -> tuple[Segment2, ...]:
    threshold = outline_width_mm * 0.9
    segments: list[Segment2] = []
    for path in paths:
        if float(getattr(path, "width", 0.0)) >= threshold:
            segments.extend(
                sample_c0_path_segments(
                    getattr(path, "points"), getattr(path, "segs")
                )
            )
    return tuple(segments)
