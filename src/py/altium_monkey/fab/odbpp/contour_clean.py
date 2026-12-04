"""Deterministic self-intersection and pinch-vertex contour sanitizer for ODB++.

Pure integer/float geometry matching ``src/rs/altium-monkey-fab/src/odbpp/contour_clean.rs``
in lockstep so Python and Rust emit byte-identical ODB++ surface contours.

Fast path: simple valid rings are returned untouched with exact ``OC`` arcs.
Repair path: only invoked when a contour has duplicate vertices, hairline
foldback spikes, or crossing edges; splits pinch vertices, strips hairline
spikes, uncrosses crossing polylines, and classifies resulting simple loops
into CW islands (``I``) and strictly-interior CCW holes (``H``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .model import ContourKind, OdbContour, OdbContourSeg, OdbSegArc, OdbSegLine
from .units import OdbUnits, coord_ticks, quantized_coord_nm

_HAIRLINE_SIN_MAX = 0.01
_HAIRLINE_OFFSET_NM = 2_000.0
_MICRO_AREA_RATIO = 1e-4
_MICRO_SPAN_NM = 50_000.0
_NUDGE_NM = 1_000.0
_MAX_UNCROSS_SPLITS = 64
_BOUNDARY_TOL_NM = 5.0
_ARC_MIN_SAGITTA_NM = 20.0


@dataclass(frozen=True, slots=True)
class Edge:
    """One closed-contour edge in board-origin-subtracted nanometres."""

    sx: int
    sy: int
    ex: int
    ey: int
    arc: bool = False
    cx: int = 0
    cy: int = 0
    cw: bool = False


def sweep_rad(
    sx: float, sy: float, ex: float, ey: float, cx: float, cy: float, cw: bool
) -> float:
    """Positive angular sweep in ``(0, 2*pi]`` radians from start to end around center."""

    a0 = math.atan2(sy - cy, sx - cx)
    a1 = math.atan2(ey - cy, ex - cx)
    if sx == ex and sy == ey:
        return math.tau
    sweep = (a0 - a1) % math.tau if cw else (a1 - a0) % math.tau
    return math.tau if sweep == 0.0 else sweep


def split_arc_edge(edge: Edge, parts: int) -> list[Edge]:
    """Split an arc edge evenly into ``parts`` sub-arcs."""

    r = math.hypot(edge.sx - edge.cx, edge.sy - edge.cy)
    if r <= 0.0 or parts <= 1:
        return [edge]
    a0 = math.atan2(edge.sy - edge.cy, edge.sx - edge.cx)
    sweep = sweep_rad(
        float(edge.sx),
        float(edge.sy),
        float(edge.ex),
        float(edge.ey),
        float(edge.cx),
        float(edge.cy),
        edge.cw,
    )
    signed = -sweep if edge.cw else sweep
    pts: list[tuple[int, int]] = [(edge.sx, edge.sy)]
    for idx in range(1, parts):
        ang = a0 + signed * (idx / parts)
        pts.append(
            (round(edge.cx + r * math.cos(ang)), round(edge.cy + r * math.sin(ang)))
        )
    pts.append((edge.ex, edge.ey))
    return [
        Edge(
            pts[i][0],
            pts[i][1],
            pts[i + 1][0],
            pts[i + 1][1],
            True,
            edge.cx,
            edge.cy,
            edge.cw,
        )
        for i in range(parts)
    ]


def _is_degenerate_arc(edge: Edge, units: OdbUnits) -> bool:
    """Return True if an arc's sagitta or quantized radius drift risks chord crossing."""

    if not edge.arc:
        return False
    qxs, qys = quantized_coord_nm(edge.sx, units), quantized_coord_nm(edge.sy, units)
    qxe, qye = quantized_coord_nm(edge.ex, units), quantized_coord_nm(edge.ey, units)
    qxc, qyc = quantized_coord_nm(edge.cx, units), quantized_coord_nm(edge.cy, units)
    r1 = math.hypot(qxs - qxc, qys - qyc)
    r2 = math.hypot(qxe - qxc, qye - qyc)
    r = min(r1, r2)
    if r <= 0.0:
        return True
    sweep = sweep_rad(
        float(edge.sx),
        float(edge.sy),
        float(edge.ex),
        float(edge.ey),
        float(edge.cx),
        float(edge.cy),
        edge.cw,
    )
    sin_q = math.sin(0.25 * sweep)
    sagitta = 2.0 * r * sin_q * sin_q
    return sagitta < _ARC_MIN_SAGITTA_NM or abs(r1 - r2) >= 0.5 * sagitta


def _flatten_degenerate_arcs(edges: Sequence[Edge], units: OdbUnits) -> list[Edge]:
    """Flatten sub-quantum or drift-prone arcs to straight chords (dropping zero-tick chords)."""

    out: list[Edge] = []
    for edge in edges:
        if edge.arc and _is_degenerate_arc(edge, units):
            if coord_ticks(edge.sx, units) != coord_ticks(
                edge.ex, units
            ) or coord_ticks(edge.sy, units) != coord_ticks(edge.ey, units):
                out.append(Edge(edge.sx, edge.sy, edge.ex, edge.ey))
        else:
            out.append(edge)
    return out


def ensure_min_three_segments(
    edges: list[Edge], units: OdbUnits = "INCH"
) -> list[Edge]:
    """Ensure a closed loop has at least 3 segments by splitting arcs when needed."""

    out = _flatten_degenerate_arcs(edges, units)
    if not out:
        return []
    while len(out) < 3:
        arc_idx = next((i for i, e in enumerate(out) if e.arc), None)
        if arc_idx is None:
            return []
        parts = 4 if len(out) == 1 else 2
        split = _flatten_degenerate_arcs(split_arc_edge(out[arc_idx], parts), units)
        if len(split) < 2:
            return []
        out[arc_idx : arc_idx + 1] = split
    return out


def _sample_line_edges_inch(edges: Sequence[Edge]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    append = pts.append
    e0 = edges[0]
    prev_x = (
        (e0.sx * 50 + 63) // 127 if e0.sx >= 0 else -((-e0.sx * 50 + 63) // 127)
    ) * 2.54
    prev_y = (
        (e0.sy * 50 + 63) // 127 if e0.sy >= 0 else -((-e0.sy * 50 + 63) // 127)
    ) * 2.54
    append((prev_x, prev_y))
    for edge in edges[1:]:
        sx, sy = edge.sx, edge.sy
        px = ((sx * 50 + 63) // 127 if sx >= 0 else -((-sx * 50 + 63) // 127)) * 2.54
        py = ((sy * 50 + 63) // 127 if sy >= 0 else -((-sy * 50 + 63) // 127)) * 2.54
        dx = px - prev_x
        dy = py - prev_y
        if dx * dx + dy * dy > 1.0:
            append((px, py))
            prev_x, prev_y = px, py
    if len(pts) > 1:
        dx = prev_x - pts[0][0]
        dy = prev_y - pts[0][1]
        if dx * dx + dy * dy <= 1.0:
            pts.pop()
    return pts


def _sample_line_edges_mm(edges: Sequence[Edge]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    append = pts.append
    prev_x = float(edges[0].sx)
    prev_y = float(edges[0].sy)
    append((prev_x, prev_y))
    for edge in edges[1:]:
        px = float(edge.sx)
        py = float(edge.sy)
        dx = px - prev_x
        dy = py - prev_y
        if dx * dx + dy * dy > 1.0:
            append((px, py))
            prev_x, prev_y = px, py
    if len(pts) > 1:
        dx = prev_x - pts[0][0]
        dy = prev_y - pts[0][1]
        if dx * dx + dy * dy <= 1.0:
            pts.pop()
    return pts


def _sample_line_edges(
    edges: Sequence[Edge], units: OdbUnits
) -> list[tuple[float, float]]:
    if not edges:
        return []
    return (
        _sample_line_edges_inch(edges)
        if units == "INCH"
        else _sample_line_edges_mm(edges)
    )


def _append_arc_samples(
    edge: Edge,
    p0: tuple[float, float],
    units: OdbUnits,
    append: Callable[[tuple[float, float]], None],
) -> None:
    p1 = (quantized_coord_nm(edge.ex, units), quantized_coord_nm(edge.ey, units))
    pc = (quantized_coord_nm(edge.cx, units), quantized_coord_nm(edge.cy, units))
    r = math.hypot(p0[0] - pc[0], p0[1] - pc[1])
    if r <= 1.0:
        return
    a0 = math.atan2(p0[1] - pc[1], p0[0] - pc[0])
    sweep = sweep_rad(p0[0], p0[1], p1[0], p1[1], pc[0], pc[1], edge.cw)
    signed = -sweep if edge.cw else sweep
    steps = max(2, int(math.ceil(abs(signed) / (math.pi / 12.0))))
    for step in range(1, steps):
        ang = a0 + signed * (step / steps)
        append((pc[0] + r * math.cos(ang), pc[1] + r * math.sin(ang)))


def sample_edges(edges: Sequence[Edge], units: OdbUnits) -> list[tuple[float, float]]:
    """Sample quantized contour edges (subdividing arcs every 15 deg) into nm points."""

    if not any(edge.arc for edge in edges):
        return _sample_line_edges(edges, units)
    pts: list[tuple[float, float]] = []
    append = pts.append
    for edge in edges:
        p0 = (quantized_coord_nm(edge.sx, units), quantized_coord_nm(edge.sy, units))
        if not pts or (p0[0] - pts[-1][0]) ** 2 + (p0[1] - pts[-1][1]) ** 2 > 1.0:
            append(p0)
        if edge.arc:
            _append_arc_samples(edge, p0, units, append)
    if (
        len(pts) > 1
        and (pts[-1][0] - pts[0][0]) ** 2 + (pts[-1][1] - pts[0][1]) ** 2 <= 1.0
    ):
        pts.pop()
    return pts


def signed_area(pts: Sequence[tuple[float, float]]) -> float:
    """Signed shoelace area: negative for CW, positive for CCW."""

    if not pts:
        return 0.0
    total = 0.0
    x0, y0 = pts[-1]
    for x1, y1 in pts:
        total += x0 * y1 - x1 * y0
        x0, y0 = x1, y1
    return 0.5 * total


def contour_sampled_points(
    contour: OdbContour, units: OdbUnits
) -> list[tuple[float, float]]:
    """Sample an ``OdbContour`` into quantized nm vertices."""

    edges: list[Edge] = []
    cx_pt, cy_pt = contour.xs_nm, contour.ys_nm
    for seg in contour.segments:
        if isinstance(seg, OdbSegArc):
            edges.append(
                Edge(
                    cx_pt,
                    cy_pt,
                    seg.xe_nm,
                    seg.ye_nm,
                    True,
                    seg.xc_nm,
                    seg.yc_nm,
                    seg.clockwise,
                )
            )
        else:
            edges.append(Edge(cx_pt, cy_pt, seg.xe_nm, seg.ye_nm))
        cx_pt, cy_pt = seg.xe_nm, seg.ye_nm
    return sample_edges(edges, units)


def _orient2d(
    a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]
) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(
    a: tuple[float, float], b: tuple[float, float], p: tuple[float, float]
) -> bool:
    return min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[
        1
    ] <= max(a[1], b[1])


def _bbox_disjoint(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> bool:
    return (
        max(a[0], b[0]) < min(c[0], d[0])
        or max(c[0], d[0]) < min(a[0], b[0])
        or max(a[1], b[1]) < min(c[1], d[1])
        or max(c[1], d[1]) < min(a[1], b[1])
    )


def _collinear_touch(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
    orients: tuple[float, float, float, float],
) -> bool:
    o1, o2, o3, o4 = orients
    return (
        (o1 == 0.0 and _on_segment(a, b, c))
        or (o2 == 0.0 and _on_segment(a, b, d))
        or (o3 == 0.0 and _on_segment(c, d, a))
        or (o4 == 0.0 and _on_segment(c, d, b))
    )


def segments_intersect_closed(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> bool:
    """Return True if closed segments AB and CD intersect or touch."""

    if _bbox_disjoint(a, b, c, d):
        return False
    o1 = _orient2d(a, b, c)
    o2 = _orient2d(a, b, d)
    o3 = _orient2d(c, d, a)
    o4 = _orient2d(c, d, b)
    if (o1 > 0.0) != (o2 > 0.0) and (o3 > 0.0) != (o4 > 0.0):
        return True
    return _collinear_touch(a, b, c, d, (o1, o2, o3, o4))


def _has_duplicate_or_foldback(pts: Sequence[tuple[float, float]]) -> bool:
    n = len(pts)
    seen: set[tuple[int, int]] = set()
    add = seen.add
    p0x, p0y = pts[-1]
    p1x, p1y = pts[0]
    for i in range(n):
        key = (round(p1x), round(p1y))
        if key in seen:
            return True
        add(key)
        p2x, p2y = pts[i + 1] if i + 1 < n else pts[0]
        ux, uy = p1x - p0x, p1y - p0y
        vx, vy = p2x - p1x, p2y - p1y
        cross = ux * vy - uy * vx
        if ux * vx + uy * vy < 0.0 and cross * cross <= 1e-12 * (ux * ux + uy * uy) * (
            vx * vx + vy * vy
        ):
            return True
        p0x, p0y = p1x, p1y
        p1x, p1y = p2x, p2y
    return False


def _sorted_seg_boxes(
    pts: Sequence[tuple[float, float]],
) -> list[tuple[float, int, float, float, float, int]]:
    n = len(pts)
    boxes: list[tuple[float, int, float, float, float, int]] = []
    append = boxes.append
    ax, ay = pts[0]
    for i in range(n):
        i_next = i + 1 if i + 1 < n else 0
        bx, by = pts[i_next]
        x0, x1 = (ax, bx) if ax <= bx else (bx, ax)
        y0, y1 = (ay, by) if ay <= by else (by, ay)
        append((x0, i, x1, y0, y1, i_next))
        ax, ay = bx, by
    boxes.sort()
    return boxes


def _find_first_crossing(pts: Sequence[tuple[float, float]]) -> tuple[int, int] | None:
    """Find a non-adjacent intersecting segment pair via X-sorted sweep-line."""

    boxes = _sorted_seg_boxes(pts)
    nb = len(boxes)
    for idx_a in range(nb):
        _, i, max_xa, min_ya, max_ya, i_next = boxes[idx_a]
        a0, a1 = pts[i], pts[i_next]
        for idx_b in range(idx_a + 1, nb):
            min_xb, j, _, min_yb, max_yb, j_next = boxes[idx_b]
            if min_xb > max_xa:
                break
            if max_yb < min_ya or min_yb > max_ya:
                continue
            if i_next == j or j_next == i:
                continue
            if segments_intersect_closed(a0, a1, pts[j], pts[j_next]):
                return min(i, j), max(i, j)
    return None


def _is_strictly_convex_quad(pts: Sequence[tuple[float, float]]) -> bool:
    p0, p1, p2, p3 = pts[0], pts[1], pts[2], pts[3]
    c0 = (p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0])
    c1 = (p2[0] - p1[0]) * (p3[1] - p2[1]) - (p2[1] - p1[1]) * (p3[0] - p2[0])
    c2 = (p3[0] - p2[0]) * (p0[1] - p3[1]) - (p3[1] - p2[1]) * (p0[0] - p3[0])
    c3 = (p0[0] - p3[0]) * (p1[1] - p0[1]) - (p0[1] - p3[1]) * (p1[0] - p0[0])
    return (c0 > 0.0 and c1 > 0.0 and c2 > 0.0 and c3 > 0.0) or (
        c0 < 0.0 and c1 < 0.0 and c2 < 0.0 and c3 < 0.0
    )


def _is_simple_with_area(pts: Sequence[tuple[float, float]], area: float) -> bool:
    n = len(pts)
    if n < 3 or abs(area) <= 1.0:
        return False
    if n == 3:
        return True
    if n == 4 and _is_strictly_convex_quad(pts):
        return True
    if _has_duplicate_or_foldback(pts):
        return False
    return _find_first_crossing(pts) is None


def is_simple_polygon(pts: Sequence[tuple[float, float]]) -> bool:
    """Return True if ``pts`` forms a simple non-self-intersecting closed ring."""

    if len(pts) < 3:
        return False
    return _is_simple_with_area(pts, signed_area(pts))


def point_in_polygon(
    pt: tuple[float, float], poly: Sequence[tuple[float, float]]
) -> bool:
    """Ray-casting point-in-polygon test."""

    inside = False
    n = len(poly)
    px, py = pt
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if ((y1 > py) != (y2 > py)) and (px < (x2 - x1) * (py - y1) / (y2 - y1) + x1):
            inside = not inside
    return inside


def polygon_strictly_contains(
    outer: Sequence[tuple[float, float]], inner: Sequence[tuple[float, float]]
) -> bool:
    """Return True if simple ``inner`` lies strictly inside ``outer`` without touching."""

    if not is_simple_polygon(inner):
        return False
    no, ni = len(outer), len(inner)
    outer_boxes = [
        (
            min(outer[j][0], outer[(j + 1) % no][0]),
            max(outer[j][0], outer[(j + 1) % no][0]),
            min(outer[j][1], outer[(j + 1) % no][1]),
            max(outer[j][1], outer[(j + 1) % no][1]),
            j,
        )
        for j in range(no)
    ]
    outer_boxes.sort(key=lambda b: (b[0], b[4]))
    for i in range(ni):
        a, b = inner[i], inner[(i + 1) % ni]
        min_x, max_x = min(a[0], b[0]), max(a[0], b[0])
        min_y, max_y = min(a[1], b[1]), max(a[1], b[1])
        for ox0, ox1, oy0, oy1, j in outer_boxes:
            if ox0 > max_x:
                break
            if ox1 < min_x or oy1 < min_y or oy0 > max_y:
                continue
            if segments_intersect_closed(a, b, outer[j], outer[(j + 1) % no]):
                return False
    return point_in_polygon(inner[0], outer)


def _build_contour_segs_fwd(
    edges: Sequence[Edge], xs: int, ys: int
) -> tuple[OdbContourSeg, ...]:
    segs: list[OdbContourSeg] = [
        OdbSegArc(e.ex, e.ey, e.cx, e.cy, e.cw) if e.arc else OdbSegLine(e.ex, e.ey)
        for e in edges[:-1]
    ]
    last = edges[-1]
    segs.append(
        OdbSegArc(xs, ys, last.cx, last.cy, last.cw) if last.arc else OdbSegLine(xs, ys)
    )
    return tuple(segs)


def _build_contour_segs_rev(
    edges: Sequence[Edge], xs: int, ys: int
) -> tuple[OdbContourSeg, ...]:
    segs: list[OdbContourSeg] = [
        OdbSegArc(e.sx, e.sy, e.cx, e.cy, not e.cw) if e.arc else OdbSegLine(e.sx, e.sy)
        for e in reversed(edges[1:])
    ]
    first = edges[0]
    segs.append(
        OdbSegArc(xs, ys, first.cx, first.cy, not first.cw)
        if first.arc
        else OdbSegLine(xs, ys)
    )
    return tuple(segs)


def _build_contour(edges: list[Edge], kind: ContourKind, area: float) -> OdbContour:
    want_cw = kind == "I"
    flip = (want_cw and area > 0.0) or (not want_cw and area < 0.0)
    if flip:
        xs, ys = edges[-1].ex, edges[-1].ey
        return OdbContour(kind, xs, ys, _build_contour_segs_rev(edges, xs, ys))
    xs, ys = edges[0].sx, edges[0].sy
    return OdbContour(kind, xs, ys, _build_contour_segs_fwd(edges, xs, ys))


def _is_hairline_foldback(
    ax: float, ay: float, bx: float, by: float, cx: float, cy: float
) -> bool:
    ux, uy = bx - ax, by - ay
    vx, vy = cx - bx, cy - by
    dot = ux * vx + uy * vy
    if dot >= 0.0:
        return False
    cross = abs(ux * vy - uy * vx)
    if cross == 0.0:
        return True
    lu = math.hypot(ux, uy)
    lv = math.hypot(vx, vy)
    if lu <= 0.0 or lv <= 0.0:
        return True
    if cross > _HAIRLINE_SIN_MAX * lu * lv:
        return False
    perp = cross / max(lu, lv)
    return perp <= _HAIRLINE_OFFSET_NM


def _edges_foldback(prev: Edge, cur: Edge) -> bool:
    return (
        not prev.arc
        and not cur.arc
        and _is_hairline_foldback(
            float(prev.sx),
            float(prev.sy),
            float(prev.ex),
            float(prev.ey),
            float(cur.ex),
            float(cur.ey),
        )
    )


def _strip_edge_spikes_pass(
    cur: Sequence[Edge], units: OdbUnits
) -> tuple[list[Edge], bool]:
    changed = False
    out: list[Edge] = []
    for edge in cur:
        if out and _edges_foldback(out[-1], edge):
            prev = out.pop()
            if coord_ticks(prev.sx, units) != coord_ticks(
                edge.ex, units
            ) or coord_ticks(prev.sy, units) != coord_ticks(edge.ey, units):
                out.append(Edge(prev.sx, prev.sy, edge.ex, edge.ey))
            changed = True
        else:
            out.append(edge)
    return out, changed


def _strip_edge_spikes(edges: Sequence[Edge], units: OdbUnits) -> list[Edge]:
    cur = list(edges)
    for _ in range(len(cur) + 1):
        cur, changed = _strip_edge_spikes_pass(cur, units)
        if len(cur) >= 2 and _edges_foldback(cur[-1], cur[0]):
            cur = cur[1:] + [cur[0]]
            changed = True
        if not changed or len(cur) < 2:
            break
    return cur


def _split_edges_at_pinch_vertices(
    edges: Sequence[Edge], units: OdbUnits
) -> list[list[Edge]]:
    stack: list[tuple[tuple[int, int], Edge]] = []
    pos_by_tick: dict[tuple[int, int], int] = {}
    loops: list[list[Edge]] = []
    for edge in edges:
        vt = (coord_ticks(edge.sx, units), coord_ticks(edge.sy, units))
        prev_idx = pos_by_tick.get(vt)
        if prev_idx is not None:
            sub = [item[1] for item in stack[prev_idx:]]
            for old_vt, _ in stack[prev_idx:]:
                pos_by_tick.pop(old_vt, None)
            del stack[prev_idx:]
            if sub:
                loops.append(sub)
        pos_by_tick[vt] = len(stack)
        stack.append((vt, edge))
    if stack:
        loops.append([item[1] for item in stack])
    return loops


def _dedup_int_ring(
    pts: Sequence[tuple[int, int]], units: OdbUnits
) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for pt in pts:
        tk = (coord_ticks(pt[0], units), coord_ticks(pt[1], units))
        if (
            not out
            or (coord_ticks(out[-1][0], units), coord_ticks(out[-1][1], units)) != tk
        ):
            out.append(pt)
    while len(out) > 1 and (
        coord_ticks(out[-1][0], units),
        coord_ticks(out[-1][1], units),
    ) == (coord_ticks(out[0][0], units), coord_ticks(out[0][1], units)):
        out.pop()
    return out


def _int_ring_to_edges(pts: Sequence[tuple[int, int]], units: OdbUnits) -> list[Edge]:
    clean = _dedup_int_ring(pts, units)
    n = len(clean)
    if n < 3:
        return []
    return [
        Edge(clean[i][0], clean[i][1], clean[(i + 1) % n][0], clean[(i + 1) % n][1])
        for i in range(n)
    ]


def _segment_intersection_nm(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> tuple[int, int]:
    ax, ay = a
    bx, by = b
    cx, cy = c
    dx, dy = d
    r_x, r_y = bx - ax, by - ay
    s_x, s_y = dx - cx, dy - cy
    denom = r_x * s_y - r_y * s_x
    if abs(denom) > 1e-9:
        t = ((cx - ax) * s_y - (cy - ay) * s_x) / denom
        t = max(0.0, min(1.0, t))
        return round(ax + t * r_x), round(ay + t * r_y)
    # Collinear overlap: pick an endpoint that lies on the other segment
    for p in (c, d):
        if _on_segment(a, b, p):
            return round(p[0]), round(p[1])
    for p in (a, b):
        if _on_segment(c, d, p):
            return round(p[0]), round(p[1])
    return round(0.5 * (ax + cx)), round(0.5 * (ay + cy))


def _split_poly_at_dups(
    pts: Sequence[tuple[int, int]], units: OdbUnits
) -> list[list[tuple[int, int]]]:
    stack: list[tuple[tuple[int, int], tuple[int, int]]] = []
    pos_by_tick: dict[tuple[int, int], int] = {}
    out: list[list[tuple[int, int]]] = []
    for pt in pts:
        tk = (coord_ticks(pt[0], units), coord_ticks(pt[1], units))
        prev = pos_by_tick.get(tk)
        if prev is not None:
            sub = [item[1] for item in stack[prev:]]
            for old_tk, _ in stack[prev:]:
                pos_by_tick.pop(old_tk, None)
            del stack[prev:]
            if len(sub) >= 3:
                out.append(sub)
        pos_by_tick[tk] = len(stack)
        stack.append((tk, pt))
    if len(stack) >= 3:
        out.append([item[1] for item in stack])
    return out


def _enqueue_split_loops(
    ring: list[tuple[int, int]],
    i: int,
    j: int,
    inter: tuple[int, int],
    units: OdbUnits,
    queue: list[list[tuple[int, int]]],
) -> None:
    n = len(ring)
    l1 = _dedup_int_ring([inter, *ring[i + 1 : j + 1]], units)
    l2 = _dedup_int_ring([inter, *ring[j + 1 :], *ring[: i + 1]], units)
    progressed = False
    for candidate in (l1, l2):
        if 3 <= len(candidate) < n:
            queue.append(candidate)
            progressed = True
    if not progressed and n > 3:
        queue.append(_dedup_int_ring([*ring[:j], *ring[j + 1 :]], units))


def _uncross_step(
    raw: list[tuple[int, int]],
    units: OdbUnits,
    queue: list[list[tuple[int, int]]],
    resolved: list[tuple[list[Edge], list[tuple[float, float]], float]],
) -> bool:
    edges = _strip_edge_spikes(_int_ring_to_edges(raw, units), units)
    if len(edges) < 3:
        return False
    ring = [(e.sx, e.sy) for e in edges]
    sub_rings = _split_poly_at_dups(ring, units)
    if len(sub_rings) > 1:
        queue.extend(sub_rings)
        return True
    ring = sub_rings[0] if sub_rings else ring
    qpts = [
        (quantized_coord_nm(p[0], units), quantized_coord_nm(p[1], units)) for p in ring
    ]
    cross = _find_first_crossing(qpts)
    if cross is None:
        area = signed_area(qpts)
        if abs(area) > 1.0 and is_simple_polygon(qpts):
            resolved.append((_int_ring_to_edges(ring, units), qpts, area))
        return False
    i, j = cross
    n = len(ring)
    inter = _segment_intersection_nm(
        qpts[i], qpts[(i + 1) % n], qpts[j], qpts[(j + 1) % n]
    )
    _enqueue_split_loops(ring, i, j, inter, units, queue)
    return True


def _uncross_polyline(
    initial_pts: Sequence[tuple[int, int]], units: OdbUnits
) -> list[tuple[list[Edge], list[tuple[float, float]], float]]:
    queue: list[list[tuple[int, int]]] = [_dedup_int_ring(initial_pts, units)]
    resolved: list[tuple[list[Edge], list[tuple[float, float]], float]] = []
    splits = 0
    while queue and splits < _MAX_UNCROSS_SPLITS:
        if _uncross_step(queue.pop(0), units, queue, resolved):
            splits += 1
    return resolved


def _loop_span_nm(pts: Sequence[tuple[float, float]]) -> float:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def _point_dist_to_segment(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 <= 0.0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _point_on_ring(
    pt: tuple[float, float], ring: Sequence[tuple[float, float]]
) -> bool:
    n = len(ring)
    for i in range(n):
        if _point_dist_to_segment(pt, ring[i], ring[(i + 1) % n]) <= _BOUNDARY_TOL_NM:
            return True
    return False


def _nudge_vertex_inward(
    p_prev: tuple[float, float], p: tuple[float, float], p_next: tuple[float, float]
) -> tuple[int, int]:
    d1x, d1y = p[0] - p_prev[0], p[1] - p_prev[1]
    d2x, d2y = p_next[0] - p[0], p_next[1] - p[1]
    l1, l2 = math.hypot(d1x, d1y), math.hypot(d2x, d2y)
    nx = (-d1y / l1 if l1 > 0.0 else 0.0) + (-d2y / l2 if l2 > 0.0 else 0.0)
    ny = (d1x / l1 if l1 > 0.0 else 0.0) + (d2x / l2 if l2 > 0.0 else 0.0)
    nl = math.hypot(nx, ny)
    if nl <= 1e-9:
        return round(p[0]), round(p[1])
    return round(p[0] + _NUDGE_NM * nx / nl), round(p[1] + _NUDGE_NM * ny / nl)


def _nudge_hole_inward(
    hole_pts: Sequence[tuple[float, float]],
    island_pts: Sequence[tuple[float, float]],
    units: OdbUnits,
) -> tuple[list[Edge], list[tuple[float, float]], float] | None:
    """Nudge touching vertices of a CCW hole inward along its left normal."""

    ccw = list(reversed(hole_pts)) if signed_area(hole_pts) < 0.0 else list(hole_pts)
    n = len(ccw)
    nudged = [
        _nudge_vertex_inward(ccw[(i - 1) % n], ccw[i], ccw[(i + 1) % n])
        if _point_on_ring(ccw[i], island_pts)
        else (round(ccw[i][0]), round(ccw[i][1]))
        for i in range(n)
    ]
    edges = _int_ring_to_edges(nudged, units)
    if len(edges) < 3:
        return None
    qpts = sample_edges(edges, units)
    area = signed_area(qpts)
    if abs(area) <= 1.0 or not polygon_strictly_contains(island_pts, qpts):
        return None
    return edges, qpts, area


def _collect_simple_loops(
    edges: list[Edge], units: OdbUnits
) -> list[tuple[list[Edge], list[tuple[float, float]], float]]:
    simple: list[tuple[list[Edge], list[tuple[float, float]], float]] = []
    for raw_loop in _split_edges_at_pinch_vertices(edges, units):
        cleaned = ensure_min_three_segments(_strip_edge_spikes(raw_loop, units), units)
        if len(cleaned) < 3:
            continue
        pts = sample_edges(cleaned, units)
        area = signed_area(pts) if len(pts) >= 3 else 0.0
        if abs(area) <= 1.0:
            continue
        if is_simple_polygon(pts):
            simple.append((cleaned, pts, area))
        else:
            int_pts = [(round(p[0]), round(p[1])) for p in pts]
            simple.extend(_uncross_polyline(int_pts, units))
    return simple


def _is_micro_sliver(
    pts: Sequence[tuple[float, float]], area: float, dom_abs: float
) -> bool:
    return (
        abs(area) < _MICRO_AREA_RATIO * dom_abs and _loop_span_nm(pts) <= _MICRO_SPAN_NM
    )


def _attach_hole(
    el: list[Edge],
    pts: list[tuple[float, float]],
    area: float,
    islands: Sequence[tuple[OdbContour, list[tuple[float, float]]]],
    attached: list[list[OdbContour]],
    units: OdbUnits,
) -> None:
    for isl_idx, (_, isl_pts) in enumerate(islands):
        if polygon_strictly_contains(isl_pts, pts):
            attached[isl_idx].append(_build_contour(el, "H", area))
            return
        nudged = _nudge_hole_inward(pts, isl_pts, units)
        if nudged is not None:
            attached[isl_idx].append(_build_contour(nudged[0], "H", nudged[2]))
            return


def _assemble_island_and_holes(
    simple: list[tuple[list[Edge], list[tuple[float, float]], float]],
    units: OdbUnits,
) -> list[OdbContour]:
    dom_area = max(simple, key=lambda item: abs(item[2]))[2]
    dom_pos = dom_area > 0.0
    dom_abs = abs(dom_area)
    islands: list[tuple[OdbContour, list[tuple[float, float]]]] = []
    hole_candidates: list[tuple[list[Edge], list[tuple[float, float]], float]] = []
    for el, pts, area in simple:
        if (area > 0.0) == dom_pos:
            if not _is_micro_sliver(pts, area, dom_abs):
                islands.append((_build_contour(el, "I", area), pts))
        elif (
            abs(area) >= _MICRO_AREA_RATIO * dom_abs
            and _loop_span_nm(pts) > _MICRO_SPAN_NM
        ):
            hole_candidates.append((el, pts, area))
    attached: list[list[OdbContour]] = [[] for _ in islands]
    for el, pts, area in hole_candidates:
        _attach_hole(el, pts, area, islands, attached, units)
    out: list[OdbContour] = []
    for (isl_contour, _), isl_holes in zip(islands, attached, strict=True):
        out.append(isl_contour)
        out.extend(isl_holes)
    return out


def edges_to_contours(
    edges: list[Edge], kind: ContourKind, units: OdbUnits
) -> list[OdbContour]:
    """Lower closed contour edges into 1+ simple, valid, oriented ``OdbContour``s."""

    prepared = ensure_min_three_segments(edges, units)
    if len(prepared) < 3:
        return []
    pts = sample_edges(prepared, units)
    area = signed_area(pts) if len(pts) >= 3 else 0.0
    if abs(area) <= 1.0:
        return []
    if _is_simple_with_area(pts, area):
        return [_build_contour(prepared, kind, area)]
    simple = _collect_simple_loops(prepared, units)
    if not simple:
        return []
    if kind == "H":
        dom_area = max(simple, key=lambda item: abs(item[2]))[2]
        dom_pos = dom_area > 0.0
        dom_abs = abs(dom_area)
        return [
            _build_contour(el, "H", ar)
            for el, loop_pts, ar in simple
            if (ar > 0.0) == dom_pos and not _is_micro_sliver(loop_pts, ar, dom_abs)
        ]
    return _assemble_island_and_holes(simple, units)


__all__ = [
    "Edge",
    "contour_sampled_points",
    "edges_to_contours",
    "ensure_min_three_segments",
    "is_simple_polygon",
    "point_in_polygon",
    "polygon_strictly_contains",
    "sample_edges",
    "segments_intersect_closed",
    "signed_area",
    "split_arc_edge",
    "sweep_rad",
]
