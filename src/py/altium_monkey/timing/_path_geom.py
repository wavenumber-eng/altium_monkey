"""Planar path geometry helpers for timing graph edge costs and trimmed steps."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..altium_pcb_layer_ref import PcbLayerRef
from ._geom import (
    TOUCH_TOL_MM,
    ArcNode,
    AreaNode,
    PadNode,
    TrackNode,
    dist2d as _dist,
    point_dist_to_pad,
    point_segment_dist,
    point_to_arc_dist,
)

if TYPE_CHECKING:
    from ..altium_pcb_layer_context import PcbLayerContext
    from ._graph import NetPrimitives

_AREA_TIE_BREAK_PS: float = 1e-3
_PV_PAIR_TIE_BREAK_PS: float = 1e-2
_DEFAULT_BRIDGE_WIDTH_MM: float = 0.127

NodeTuple = tuple[str, int, int]


@dataclass(frozen=True, slots=True)
class BridgeStep:
    """Short planar bridge segment across an area or pad/via contact."""

    layer_id: int
    layer_ref: PcbLayerRef
    length_mm: float
    width_mm: float
    sample_mm: tuple[float, float]
    zero_delay_altium: bool = False


@dataclass(frozen=True, slots=True)
class LinearStep:
    """Trimmed track or arc step along a traced signal path."""

    kind: str
    index: int
    length_mm: float


BarrelStep = tuple[str, int, int, int]
PathStep = LinearStep | BarrelStep | BridgeStep


def area_center(area: AreaNode) -> tuple[float, float]:
    """Return the bounding-box center of a copper area."""
    return (
        0.5 * (area.bbox[0] + area.bbox[2]),
        0.5 * (area.bbox[1] + area.bbox[3]),
    )


def _project_param(
    pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-18:
        return 0.0
    t = ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / len_sq
    return 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)


def _seg_point_at(
    a: tuple[float, float], b: tuple[float, float], t: float
) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _segment_intersection(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> tuple[float, float] | None:
    rx, ry = a1[0] - a0[0], a1[1] - a0[1]
    sx, sy = b1[0] - b0[0], b1[1] - b0[1]
    denom = rx * sy - ry * sx
    if abs(denom) <= 1e-12:
        return None
    qpx, qpy = b0[0] - a0[0], b0[1] - a0[1]
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    eps = 1e-4
    if -eps <= t <= 1.0 + eps and -eps <= u <= 1.0 + eps:
        tc = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
        return _seg_point_at(a0, a1, tc)
    return None


def _clip_segment_ellipse(
    a: tuple[float, float], b: tuple[float, float], rx: float, ry: float
) -> tuple[float, float] | None:
    inv_x = 1.0 / max(rx, 1e-6)
    inv_y = 1.0 / max(ry, 1e-6)
    ax, ay = a[0] * inv_x, a[1] * inv_y
    dx, dy = (b[0] - a[0]) * inv_x, (b[1] - a[1]) * inv_y
    qa = dx * dx + dy * dy
    qb = 2.0 * (ax * dx + ay * dy)
    qc = ax * ax + ay * ay - 1.0
    if qa <= 1e-18:
        return (0.0, 1.0) if qc <= 0.0 else None
    disc = qb * qb - 4.0 * qa * qc
    if disc < 0.0:
        return None
    s = math.sqrt(disc)
    t0 = max(0.0, (-qb - s) / (2.0 * qa))
    t1 = min(1.0, (-qb + s) / (2.0 * qa))
    return (t0, t1) if t0 <= t1 else None


def _clip_segment_box(
    a: tuple[float, float], b: tuple[float, float], hx: float, hy: float
) -> tuple[float, float] | None:
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in (
        (-dx, a[0] + hx),
        (dx, hx - a[0]),
        (-dy, a[1] + hy),
        (dy, hy - a[1]),
    ):
        if abs(p) <= 1e-18:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
            if t0 > t1:
                return None
    return (t0, t1)


def _pad_local(pt: tuple[float, float], pad: PadNode) -> tuple[float, float]:
    dx = pt[0] - pad.center[0]
    dy = pt[1] - pad.center[1]
    return (
        dx * pad.cos_r + dy * pad.sin_r,
        -dx * pad.sin_r + dy * pad.cos_r,
    )


def _clip_track_in_pv(
    pv: NodeTuple, tr: TrackNode, prims: NetPrimitives
) -> tuple[float, float] | None:
    if pv[0] == "pad":
        pad = prims.pads[pv[1]]
        a = _pad_local(tr.p0, pad)
        b = _pad_local(tr.p1, pad)
        if pad.is_round:
            return _clip_segment_ellipse(a, b, pad.half_x_mm, pad.half_y_mm)
        return _clip_segment_box(a, b, pad.half_x_mm, pad.half_y_mm)
    if pv[0] == "via":
        v = prims.vias[pv[1]]
        a = (tr.p0[0] - v.center[0], tr.p0[1] - v.center[1])
        b = (tr.p1[0] - v.center[0], tr.p1[1] - v.center[1])
        return _clip_segment_ellipse(a, b, v.radius_mm, v.radius_mm)
    return None


def pv_linear_enters_body(na: NodeTuple, nb: NodeTuple, prims: NetPrimitives) -> bool:
    """Return True when a track centerline genuinely enters a pad or via copper body."""
    if na[0] in ("pad", "via") and nb[0] == "track":
        return _clip_track_in_pv(na, prims.tracks[nb[1]], prims) is not None
    if nb[0] in ("pad", "via") and na[0] == "track":
        return _clip_track_in_pv(nb, prims.tracks[na[1]], prims) is not None
    return False


def _closest_on_track(pt: tuple[float, float], tr: TrackNode) -> tuple[float, float]:
    t = _project_param(pt, tr.p0, tr.p1)
    return _seg_point_at(tr.p0, tr.p1, t)


def _arc_param_for_point(pt: tuple[float, float], ar: ArcNode) -> float:
    if ar.sweep_deg <= 1e-6 or ar.radius_mm <= 1e-9:
        return 0.0
    ang = math.degrees(math.atan2(pt[1] - ar.center[1], pt[0] - ar.center[0])) % 360.0
    rel = (ang - ar.start_deg) % 360.0
    if rel <= ar.sweep_deg:
        u = rel / ar.sweep_deg
        return 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
    return 0.0 if _dist(pt, ar.p_start) <= _dist(pt, ar.p_end) else 1.0


def _node_anchor_towards(
    node: NodeTuple, target: tuple[float, float], prims: NetPrimitives
) -> tuple[float, float]:
    kind, idx, _ = node
    if kind == "pad":
        return prims.pads[idx].center
    if kind == "via":
        return prims.vias[idx].center
    if kind == "track":
        return _closest_on_track(target, prims.tracks[idx])
    if kind == "arc":
        ar = prims.arcs[idx]
        return ar.p_start if _dist(target, ar.p_start) <= _dist(target, ar.p_end) else ar.p_end
    return area_center(prims.areas[idx])


def area_edge_cost(na: NodeTuple, nb: NodeTuple, prims: NetPrimitives) -> float | None:
    """Return Dijkstra edge cost (ps) when either endpoint is a copper area."""
    if na[0] == "area" and nb[0] == "area":
        d = _dist(area_center(prims.areas[na[1]]), area_center(prims.areas[nb[1]]))
        return d * 6.0 + _AREA_TIE_BREAK_PS
    if na[0] == "area":
        ac = area_center(prims.areas[na[1]])
        return _dist(_node_anchor_towards(nb, ac, prims), ac) * 6.0 + _AREA_TIE_BREAK_PS
    if nb[0] == "area":
        ac = area_center(prims.areas[nb[1]])
        return _dist(_node_anchor_towards(na, ac, prims), ac) * 6.0 + _AREA_TIE_BREAK_PS
    return None


def _pv_center(node: NodeTuple, prims: NetPrimitives) -> tuple[float, float] | None:
    if node[0] == "pad":
        return prims.pads[node[1]].center
    if node[0] == "via":
        return prims.vias[node[1]].center
    return None


def pad_via_pair_bridge_cost(na: NodeTuple, nb: NodeTuple, prims: NetPrimitives) -> float:
    """Return Dijkstra edge cost (ps) for same-layer pad/via-to-pad/via contact."""
    ca = _pv_center(na, prims)
    cb = _pv_center(nb, prims)
    if ca is None or cb is None:
        return 0.0
    d = _dist(ca, cb)
    if d <= TOUCH_TOL_MM:
        return 0.0
    if na[0] == "pad" and nb[0] == "via":
        if point_dist_to_pad(cb, prims.pads[na[1]]) <= TOUCH_TOL_MM:
            return d * 5.0
    elif na[0] == "via" and nb[0] == "pad":
        if point_dist_to_pad(ca, prims.pads[nb[1]]) <= TOUCH_TOL_MM:
            return d * 5.0
    return d * 6.0 + _PV_PAIR_TIE_BREAK_PS


def offcenter_bridge_step(
    prev: NodeTuple, cur: NodeTuple, prims: NetPrimitives
) -> BridgeStep | None:
    """Return bridge step when a track or arc ends off-center from a pad or via."""
    if prev[0] in ("pad", "via") and cur[0] in ("track", "arc"):
        pv, lin = prev, cur
    elif cur[0] in ("pad", "via") and prev[0] in ("track", "arc"):
        pv, lin = cur, prev
    else:
        return None
    center = prims.pads[pv[1]].center if pv[0] == "pad" else prims.vias[pv[1]].center
    if lin[0] == "track":
        tr = prims.tracks[lin[1]]
        d_mm = point_segment_dist(center, tr.p0, tr.p1)
        layer_id, layer_ref, width_mm = tr.layer_id, tr.layer_ref, tr.width_mm
    else:
        ar = prims.arcs[lin[1]]
        d_mm = point_to_arc_dist(center, ar)
        layer_id, layer_ref, width_mm = ar.layer_id, ar.layer_ref, ar.width_mm
    if d_mm <= TOUCH_TOL_MM:
        return None
    return BridgeStep(
        layer_id=layer_id,
        layer_ref=layer_ref,
        length_mm=d_mm,
        width_mm=width_mm,
        sample_mm=center,
    )


def _adjacent_linear_width(
    nodes: list[NodeTuple], chain: list[int], idx: int, prims: NetPrimitives
) -> float:
    for step_idx in (idx - 1, idx + 1):
        if 0 <= step_idx < len(chain):
            nk, nidx, _ = nodes[chain[step_idx]]
            if nk == "track":
                return prims.tracks[nidx].width_mm
            if nk == "arc":
                return prims.arcs[nidx].width_mm
    return _DEFAULT_BRIDGE_WIDTH_MM


def track_track_closest_params(
    tr: TrackNode, other: TrackNode
) -> tuple[float, float, float]:
    """Return `(t_tr, t_other, dist_mm)` for the closest point pair on two tracks."""
    d0 = point_segment_dist(tr.p0, other.p0, other.p1)
    d1 = point_segment_dist(tr.p1, other.p0, other.p1)
    if d0 <= TOUCH_TOL_MM and d1 > TOUCH_TOL_MM:
        return (0.0, _project_param(tr.p0, other.p0, other.p1), d0)
    if d1 <= TOUCH_TOL_MM and d0 > TOUCH_TOL_MM:
        return (1.0, _project_param(tr.p1, other.p0, other.p1), d1)
    ix = _segment_intersection(tr.p0, tr.p1, other.p0, other.p1)
    if ix is not None:
        return (
            _project_param(ix, tr.p0, tr.p1),
            _project_param(ix, other.p0, other.p1),
            0.0,
        )
    candidates = (
        (d0, 0.0, _project_param(tr.p0, other.p0, other.p1)),
        (d1, 1.0, _project_param(tr.p1, other.p0, other.p1)),
        (
            point_segment_dist(other.p0, tr.p0, tr.p1),
            _project_param(other.p0, tr.p0, tr.p1),
            0.0,
        ),
        (
            point_segment_dist(other.p1, tr.p0, tr.p1),
            _project_param(other.p1, tr.p0, tr.p1),
            1.0,
        ),
    )
    d_min, t_a, t_b = min(candidates, key=lambda c: c[0])
    return (t_a, t_b, d_min)


def track_track_bridge_step(tr: TrackNode, other: TrackNode) -> BridgeStep | None:
    """Return Euclidean bridge across a non-intersecting copper-touching track pair."""
    t_a, t_b, d = track_track_closest_params(tr, other)
    if d <= TOUCH_TOL_MM:
        return None
    pa = _seg_point_at(tr.p0, tr.p1, t_a)
    pb = _seg_point_at(other.p0, other.p1, t_b)
    return BridgeStep(
        layer_id=tr.layer_id,
        layer_ref=tr.layer_ref,
        length_mm=d,
        width_mm=min(tr.width_mm, other.width_mm),
        sample_mm=(0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1])),
    )


def _track_track_contact_param(tr: TrackNode, other: TrackNode) -> float:
    return track_track_closest_params(tr, other)[0]


def _track_arc_contact_param(tr: TrackNode, ar: ArcNode) -> float:
    d0 = point_to_arc_dist(tr.p0, ar)
    d1 = point_to_arc_dist(tr.p1, ar)
    if d0 <= TOUCH_TOL_MM and d1 > TOUCH_TOL_MM:
        return 0.0
    if d1 <= TOUCH_TOL_MM and d0 > TOUCH_TOL_MM:
        return 1.0
    candidates = (
        (d0, 0.0),
        (d1, 1.0),
        (point_segment_dist(ar.p_start, tr.p0, tr.p1), _project_param(ar.p_start, tr.p0, tr.p1)),
        (point_segment_dist(ar.p_end, tr.p0, tr.p1), _project_param(ar.p_end, tr.p0, tr.p1)),
    )
    return min(candidates, key=lambda c: c[0])[1]


def _track_contact_hint(tr: TrackNode, neighbor: NodeTuple, prims: NetPrimitives) -> float:
    kind, idx, _ = neighbor
    if kind == "pad":
        return _project_param(prims.pads[idx].center, tr.p0, tr.p1)
    if kind == "via":
        return _project_param(prims.vias[idx].center, tr.p0, tr.p1)
    if kind == "track":
        return _track_track_contact_param(tr, prims.tracks[idx])
    if kind == "arc":
        return _track_arc_contact_param(tr, prims.arcs[idx])
    ac = area_center(prims.areas[idx])
    return 0.0 if _dist(tr.p0, ac) <= _dist(tr.p1, ac) else 1.0


def _pv_track_exit_and_bridge(
    pv: NodeTuple, tr: TrackNode, t_other: float, prims: NetPrimitives
) -> tuple[float, BridgeStep | None]:
    center = _pv_center(pv, prims)
    if center is None:
        return (0.0, None)
    if point_segment_dist(center, tr.p0, tr.p1) <= TOUCH_TOL_MM:
        return (_project_param(center, tr.p0, tr.p1), None)
    if pv[0] == "pad":
        clipped = _clip_track_in_pv(pv, tr, prims)
    else:
        clipped = None
    if clipped is not None:
        t_lo, t_hi = clipped
        if t_other >= t_hi:
            t_exit = t_hi
        elif t_other <= t_lo:
            t_exit = t_lo
        else:
            t_exit = t_other
    else:
        t_exit = _project_param(center, tr.p0, tr.p1)
    exit_pt = _seg_point_at(tr.p0, tr.p1, t_exit)
    d = _dist(center, exit_pt)
    if d <= TOUCH_TOL_MM:
        return (t_exit, None)
    bridge = BridgeStep(
        layer_id=tr.layer_id,
        layer_ref=tr.layer_ref,
        length_mm=d,
        width_mm=tr.width_mm,
        sample_mm=(0.5 * (center[0] + exit_pt[0]), 0.5 * (center[1] + exit_pt[1])),
    )
    return (t_exit, bridge)


def _push_track_steps(
    ti: int,
    prev: NodeTuple | None,
    nxt: NodeTuple | None,
    prims: NetPrimitives,
    steps: list[PathStep],
) -> None:
    tr = prims.tracks[ti]
    if tr.length_mm <= 1e-9:
        return
    if prev is None or nxt is None:
        steps.append(LinearStep("track", ti, tr.length_mm))
        return
    hint_in = _track_contact_hint(tr, prev, prims)
    hint_out = _track_contact_hint(tr, nxt, prims)
    if prev[0] in ("pad", "via"):
        t_in, in_bridge = _pv_track_exit_and_bridge(prev, tr, hint_out, prims)
    else:
        t_in, in_bridge = hint_in, None
    if nxt[0] in ("pad", "via"):
        t_out, out_bridge = _pv_track_exit_and_bridge(nxt, tr, hint_in, prims)
    else:
        t_out, out_bridge = hint_out, None
    if in_bridge is not None:
        steps.append(in_bridge)
    crossed = (hint_out >= hint_in and t_out < t_in) or (hint_out < hint_in and t_out > t_in)
    trimmed = 0.0 if crossed else max(0.0, min(tr.length_mm, tr.length_mm * abs(t_out - t_in)))
    steps.append(LinearStep("track", ti, trimmed))
    if out_bridge is not None:
        steps.append(out_bridge)


def _arc_contact_param(ar: ArcNode, neighbor: NodeTuple, prims: NetPrimitives) -> float:
    kind, idx, _ = neighbor
    if kind == "pad":
        return _arc_param_for_point(prims.pads[idx].center, ar)
    if kind == "via":
        return _arc_param_for_point(prims.vias[idx].center, ar)
    if kind == "track":
        tr = prims.tracks[idx]
        ds = point_segment_dist(ar.p_start, tr.p0, tr.p1)
        de = point_segment_dist(ar.p_end, tr.p0, tr.p1)
        if ds <= TOUCH_TOL_MM and de > TOUCH_TOL_MM:
            return 0.0
        if de <= TOUCH_TOL_MM and ds > TOUCH_TOL_MM:
            return 1.0
        candidates = (
            (ds, 0.0),
            (de, 1.0),
            (point_to_arc_dist(tr.p0, ar), _arc_param_for_point(tr.p0, ar)),
            (point_to_arc_dist(tr.p1, ar), _arc_param_for_point(tr.p1, ar)),
        )
        return min(candidates, key=lambda c: c[0])[1]
    if kind == "arc":
        ob = prims.arcs[idx]
        return 0.0 if point_to_arc_dist(ar.p_start, ob) <= point_to_arc_dist(ar.p_end, ob) else 1.0
    ac = area_center(prims.areas[idx])
    return 0.0 if _dist(ar.p_start, ac) <= _dist(ar.p_end, ac) else 1.0


def _trimmed_arc_length_mm(
    ai: int, prev: NodeTuple | None, nxt: NodeTuple | None, prims: NetPrimitives
) -> float:
    ar = prims.arcs[ai]
    if ar.length_mm <= 1e-9:
        return 0.0
    if prev is None or nxt is None:
        return ar.length_mm
    u_in = _arc_contact_param(ar, prev, prims)
    u_out = _arc_contact_param(ar, nxt, prims)
    return max(0.0, min(ar.length_mm, ar.length_mm * abs(u_out - u_in)))


def _pv_pair_bridge_step(
    prev: NodeTuple,
    cur: NodeTuple,
    width_mm: float,
    prims: NetPrimitives,
    ctx: PcbLayerContext,
) -> BridgeStep | None:
    if prev[0] == cur[0] and prev[1] == cur[1]:
        return None
    if prev[0] not in ("pad", "via") or cur[0] not in ("pad", "via"):
        return None
    ca = _pv_center(prev, prims)
    cb = _pv_center(cur, prims)
    if ca is None or cb is None:
        return None
    d = _dist(ca, cb)
    if d <= TOUCH_TOL_MM:
        return None
    layer_id = cur[2]
    layer_ref = ctx.layer(layer_id).ref
    return BridgeStep(
        layer_id=layer_id,
        layer_ref=layer_ref,
        length_mm=d,
        width_mm=width_mm,
        sample_mm=(0.5 * (ca[0] + cb[0]), 0.5 * (ca[1] + cb[1])),
        zero_delay_altium=True,
    )


def _area_run_bridge_step(
    nodes: list[NodeTuple],
    chain: list[int],
    start: int,
    end: int,
    prims: NetPrimitives,
) -> BridgeStep | None:
    if start <= 0 or end + 1 >= len(chain):
        return None
    node = nodes[chain[start]]
    if node[0] != "area":
        return None
    area = prims.areas[node[1]]
    prev = nodes[chain[start - 1]]
    nxt = nodes[chain[end + 1]]
    ac = area_center(area)
    entry_pt = _node_anchor_towards(prev, ac, prims)
    exit_pt = _node_anchor_towards(nxt, ac, prims)
    d = _dist(entry_pt, exit_pt)
    if d <= 1e-6:
        return None
    if prev[0] == "track":
        width_mm = prims.tracks[prev[1]].width_mm
    elif nxt[0] == "track":
        width_mm = prims.tracks[nxt[1]].width_mm
    elif prev[0] == "arc":
        width_mm = prims.arcs[prev[1]].width_mm
    elif nxt[0] == "arc":
        width_mm = prims.arcs[nxt[1]].width_mm
    else:
        width_mm = _DEFAULT_BRIDGE_WIDTH_MM
    return BridgeStep(
        layer_id=area.layer_id,
        layer_ref=area.layer_ref,
        length_mm=d,
        width_mm=width_mm,
        sample_mm=(0.5 * (entry_pt[0] + exit_pt[0]), 0.5 * (entry_pt[1] + exit_pt[1])),
    )


def _push_transition_bridge(
    nodes: list[NodeTuple],
    chain: list[int],
    idx: int,
    prims: NetPrimitives,
    ctx: PcbLayerContext,
    steps: list[PathStep],
) -> None:
    if idx <= 0:
        return
    prev = nodes[chain[idx - 1]]
    cur = nodes[chain[idx]]
    if prev[0] == "track" and cur[0] == "track":
        tb = track_track_bridge_step(prims.tracks[prev[1]], prims.tracks[cur[1]])
        if tb is not None:
            steps.append(tb)
        return
    if prev[0] == "track" or cur[0] == "track":
        return
    bridge = offcenter_bridge_step(prev, cur, prims)
    if bridge is not None:
        steps.append(bridge)
    elif prev[0] not in ("track", "arc") and cur[0] not in ("track", "arc"):
        w = _adjacent_linear_width(nodes, chain, idx, prims)
        pv_bridge = _pv_pair_bridge_step(prev, cur, w, prims, ctx)
        if pv_bridge is not None:
            steps.append(pv_bridge)


def extract_trimmed_steps(
    nodes: list[NodeTuple],
    chain: list[int],
    prims: NetPrimitives,
    ctx: PcbLayerContext,
) -> list[PathStep]:
    """Convert a shortest-path node chain into trimmed, area-aware path steps."""
    steps: list[PathStep] = []
    i = 0
    n = len(chain)
    while i < n:
        cur = nodes[chain[i]]
        _push_transition_bridge(nodes, chain, i, prims, ctx, steps)
        prev = nodes[chain[i - 1]] if i > 0 else None
        nxt = nodes[chain[i + 1]] if i + 1 < n else None
        kind, idx, lid = cur
        if kind == "track":
            _push_track_steps(idx, prev, nxt, prims, steps)
        elif kind == "arc":
            steps.append(LinearStep("arc", idx, _trimmed_arc_length_mm(idx, prev, nxt, prims)))
        elif kind in ("via", "pad"):
            exit_lid = lid
            while i + 1 < n:
                nk, nidx, nlid = nodes[chain[i + 1]]
                if nk == kind and nidx == idx:
                    exit_lid = nlid
                    i += 1
                    continue
                break
            if lid != exit_lid:
                steps.append((kind, idx, lid, exit_lid))
        elif kind == "area":
            start = i
            while i + 1 < n and nodes[chain[i + 1]][0] == "area":
                i += 1
            area_bridge = _area_run_bridge_step(nodes, chain, start, i, prims)
            if area_bridge is not None:
                steps.append(area_bridge)
        i += 1
    return steps
