"""Strict incomplete-connection (``CHECKBADCONNECTIONS=TRUE``) filtering for ``UnRoutedNet``.

Mirrors ``src/rs/altium-monkey-fab/src/drc/bad_connections.rs`` 1-to-1:
under ``CHECKBADCONNECTIONS=TRUE``, two same-net primitives on a signal layer
form a valid connection only when at least one primitive's zero-width core
(track/arc centerline, pad medial centerline axis or offset hole center, or
via/hole center) lies within ``<= 0.5 IU`` (``1.27 nm``) of the peer's copper
body. Pairs of 2D area primitives (``Fill`` / ``Region`` / solid ``Polygon``)
without zero-width cores connect on normal copper touch, and internal plane
layers (``layer.is_plane``) are exempt.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import shapely
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry

from ._arc_math import (
    ArcSpec,
    DiskSpec,
    SegSpec,
    _point_to_arc_centerline,
    exact_arc_distance_nm,
)

if TYPE_CHECKING:
    from ._scene import DrcCopperItem, DrcHoleItem, DrcScene

_INTERNAL_UNIT_NM = 2.54
# Sub-IU (0.5 IU = 1.27 nm) tolerance: 0 IU passes while +1 IU (2.54 nm) fails.
BAD_CONN_TOL_NM = 0.5 * _INTERNAL_UNIT_NM
# Tolerance (10 IU = 0.001 mil = 25.4 nm) for Pad core vs 2D area polygon-vertex rounding.
PAD_AREA_TOL_NM = 10.0 * _INTERNAL_UNIT_NM

_NetGroupKey = tuple[str, int | str]
_GraphNode = tuple[str, int, int]


@dataclass(frozen=True, slots=True)
class _ConnCore:
    point: tuple[float, float] | None = None
    seg: SegSpec | None = None
    arc: ArcSpec | None = None
    extra_point: tuple[float, float] | None = None


def _bounds_center(bounds: tuple[float, float, float, float]) -> tuple[float, float]:
    return (0.5 * (bounds[0] + bounds[2]), 0.5 * (bounds[1] + bounds[3]))


def _point_to_seg_dist(px: float, py: float, seg: SegSpec) -> float:
    vx = seg.x1 - seg.x0
    vy = seg.y1 - seg.y0
    len2 = vx * vx + vy * vy
    if len2 <= 1e-18:
        return math.hypot(px - seg.x0, py - seg.y0)
    t = max(0.0, min(1.0, ((px - seg.x0) * vx + (py - seg.y0) * vy) / len2))
    return math.hypot(px - (seg.x0 + t * vx), py - (seg.y0 + t * vy))


def _point_touches_target(
    px: float,
    py: float,
    bounds: tuple[float, float, float, float],
    arc_spec: ArcSpec | None,
    seg_spec: SegSpec | None,
    disk_spec: DiskSpec | None,
    geom: BaseGeometry,
    tol_nm: float = BAD_CONN_TOL_NM,
) -> bool:
    if (
        px + tol_nm < bounds[0]
        or px - tol_nm > bounds[2]
        or py + tol_nm < bounds[1]
        or py - tol_nm > bounds[3]
    ):
        return False
    if arc_spec is not None:
        dist, _ = _point_to_arc_centerline(px, py, arc_spec)
        return dist <= arc_spec.half_width + tol_nm
    if disk_spec is not None:
        return (
            math.hypot(px - disk_spec.cx, py - disk_spec.cy)
            <= disk_spec.radius + tol_nm
        )
    if seg_spec is not None:
        return _point_to_seg_dist(px, py, seg_spec) <= seg_spec.half_width + tol_nm
    if shapely.intersects_xy(geom, px, py):
        return True
    return bool(shapely.dwithin(Point(px, py), geom, tol_nm))


def _seg_touches_target(
    seg: SegSpec,
    arc_spec: ArcSpec | None,
    seg_spec: SegSpec | None,
    disk_spec: DiskSpec | None,
    geom: BaseGeometry,
    tol_nm: float = BAD_CONN_TOL_NM,
) -> bool:
    if seg.x0 == seg.x1 and seg.y0 == seg.y1:
        b = geom.bounds
        bounds = (
            (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            if len(b) == 4
            else (seg.x0, seg.y0, seg.x0, seg.y0)
        )
        return _point_touches_target(
            seg.x0, seg.y0, bounds, arc_spec, seg_spec, disk_spec, geom, tol_nm
        )
    line = LineString([(seg.x0, seg.y0), (seg.x1, seg.y1)])
    if arc_spec is not None or seg_spec is not None or disk_spec is not None:
        res = exact_arc_distance_nm(
            None, seg, None, line, arc_spec, seg_spec, disk_spec, geom
        )
        if res is not None:
            return res[0] <= tol_nm
    if shapely.intersects(geom, line):
        return True
    return bool(shapely.dwithin(line, geom, tol_nm))


def _arc_touches_target(
    arc: ArcSpec,
    arc_spec: ArcSpec | None,
    seg_spec: SegSpec | None,
    disk_spec: DiskSpec | None,
    geom: BaseGeometry,
    tol_nm: float = BAD_CONN_TOL_NM,
) -> bool:
    res = exact_arc_distance_nm(
        arc, None, None, Point(arc.cx, arc.cy), arc_spec, seg_spec, disk_spec, geom
    )
    if res is not None:
        return res[0] <= tol_nm
    return False


def _core_touches_target(
    core: _ConnCore,
    bounds: tuple[float, float, float, float],
    arc_spec: ArcSpec | None,
    seg_spec: SegSpec | None,
    disk_spec: DiskSpec | None,
    geom: BaseGeometry,
    tol_nm: float = BAD_CONN_TOL_NM,
) -> bool:
    hit = False
    if core.point is not None:
        hit = _point_touches_target(
            core.point[0], core.point[1], bounds, arc_spec, seg_spec, disk_spec, geom, tol_nm
        )
    elif core.seg is not None:
        hit = _seg_touches_target(core.seg, arc_spec, seg_spec, disk_spec, geom, tol_nm)
    elif core.arc is not None:
        hit = _arc_touches_target(core.arc, arc_spec, seg_spec, disk_spec, geom, tol_nm)
    if hit:
        return True
    if core.extra_point is not None:
        return _point_touches_target(
            core.extra_point[0],
            core.extra_point[1],
            bounds,
            arc_spec,
            seg_spec,
            disk_spec,
            geom,
            tol_nm,
        )
    return False


def _core_touches_geom(
    core: _ConnCore, geom: BaseGeometry, tol_nm: float = BAD_CONN_TOL_NM
) -> bool:
    bounds = geom.bounds
    if len(bounds) != 4:
        return False
    return _core_touches_target(
        core,
        (float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])),
        None,
        None,
        None,
        geom,
        tol_nm,
    )


def _pad_core(scene: DrcScene, item: DrcCopperItem) -> _ConnCore:
    from altium_monkey.pour._solid import _pad_relief_frame

    cx, cy = _bounds_center(item.bounds)
    is_pad, rot_deg, sx_nm, sy_nm = _pad_relief_frame(
        scene.pcbdoc, item.source, item.layer_name, item.layer_key
    )
    extra_point: tuple[float, float] | None = None
    if item.source is not None and item.source[0] == "pad":
        idx = item.source[1]
        if 0 <= idx < len(scene.pcbdoc.pads):
            pad = scene.pcbdoc.pads[idx]
            px = float(pad.x) * _INTERNAL_UNIT_NM
            py = float(pad.y) * _INTERNAL_UNIT_NM
            if math.hypot(px - cx, py - cy) > 1.0:
                extra_point = (px, py)
    if is_pad and abs(sx_nm - sy_nm) > 1.0:
        half_m = 0.5 * abs(sx_nm - sy_nm)
        ang = math.radians(rot_deg if sx_nm >= sy_nm else rot_deg + 90.0)
        dx = half_m * math.cos(ang)
        dy = half_m * math.sin(ang)
        return _ConnCore(
            seg=SegSpec(cx - dx, cy - dy, cx + dx, cy + dy, 0.0),
            extra_point=extra_point,
        )
    return _ConnCore(point=(cx, cy), extra_point=extra_point)


def _item_core(scene: DrcScene, item: DrcCopperItem) -> _ConnCore | None:
    obj = item.clearance_obj
    if obj in ("SMDPad", "THPad"):
        return _pad_core(scene, item)
    if obj == "Via":
        return _ConnCore(point=_bounds_center(item.bounds))
    if obj in ("Track", "Arc", "Poly"):
        if item.seg_spec is not None:
            s = item.seg_spec
            return _ConnCore(seg=SegSpec(s.x0, s.y0, s.x1, s.y1, 0.0))
        if item.arc_spec is not None:
            a = item.arc_spec
            return _ConnCore(arc=ArcSpec(a.cx, a.cy, a.radius, a.start, a.sweep, 0.0))
    return None


def _hole_core(hole: DrcHoleItem) -> _ConnCore:
    if hole.seg_spec is not None:
        s = hole.seg_spec
        return _ConnCore(seg=SegSpec(s.x0, s.y0, s.x1, s.y1, 0.0))
    return _ConnCore(point=_bounds_center(hole.bounds))


def resolve_bad_conn_groups(
    scene: DrcScene,
    nodes: list[_GraphNode],
    nodes_by_group: dict[_NetGroupKey, list[int]],
    *,
    force_check_bad_connections: bool = False,
) -> frozenset[_NetGroupKey]:
    """Resolve per-net ``CHECKBADCONNECTIONS=TRUE`` activation via ``UnRoutedNet`` rules."""
    if force_check_bad_connections:
        return frozenset(nodes_by_group.keys())
    any_enabled = any(
        r.rule_kind.strip().casefold() in {"unroutednet", "brokennet"}
        and r.enabled is True
        and getattr(r, "check_bad_connections", False) is True
        for r in scene.pcbdoc.rules
    )
    if not any_enabled:
        return frozenset()
    unrouted_rules = scene.prepared_unary_rules("UnRoutedNet")
    if not unrouted_rules.rules:
        return frozenset()

    active: set[_NetGroupKey] = set()
    for gkey, nids in nodes_by_group.items():
        if not nids:
            continue
        sample = nodes[nids[0]]
        base = (
            scene.holes[sample[1]].rule_query
            if sample[0] == "hole"
            else scene.layers[sample[1]].copper[sample[2]].rule_query
        )
        net_query = replace(
            base,
            object_kind="net",
            layer_name="No Layer",
            layer_position="other",
            layer_class_names=(),
            copper_layer="non_copper",
            in_component=False,
            component_designator=None,
            component_footprint=None,
            component_class_names=(),
            in_polygon=False,
            polygon_owner_name=None,
            polygon_class_names=(),
            location_mils=None,
            bounding_rectangle_mils=None,
            within_rooms=(),
            touches_rooms=(),
        )
        winner = unrouted_rules.select(net_query)
        if winner is not None and getattr(winner, "check_bad_connections", False) is True:
            active.add(gkey)
    return frozenset(active)


def is_bad_connection_pair(
    scene: DrcScene, a: DrcCopperItem, b: DrcCopperItem
) -> bool:
    """Return True when two touching same-net signal-layer primitives fail strict checking."""
    core_a = _item_core(scene, a)
    core_b = _item_core(scene, b)
    if core_a is None and core_b is None:
        return False
    if core_a is not None:
        tol_a = (
            PAD_AREA_TOL_NM
            if core_b is None and a.clearance_obj in ("SMDPad", "THPad")
            else BAD_CONN_TOL_NM
        )
        if _core_touches_target(
            core_a, b.bounds, b.arc_spec, b.seg_spec, b.disk_spec, b.geometry, tol_a
        ):
            return False
    if core_b is not None:
        tol_b = (
            PAD_AREA_TOL_NM
            if core_a is None and b.clearance_obj in ("SMDPad", "THPad")
            else BAD_CONN_TOL_NM
        )
        if _core_touches_target(
            core_b, a.bounds, a.arc_spec, a.seg_spec, a.disk_spec, a.geometry, tol_b
        ):
            return False
    return True


def is_bad_hole_connection(
    scene: DrcScene, hole: DrcHoleItem, copper: DrcCopperItem
) -> bool:
    """Return True when a plated drill barrel touching signal copper fails strict checking."""
    if hole.source is not None and hole.source == copper.source:
        return False
    h_core = _hole_core(hole)
    if _core_touches_target(
        h_core,
        copper.bounds,
        copper.arc_spec,
        copper.seg_spec,
        copper.disk_spec,
        copper.geometry,
    ):
        return False
    c_core = _item_core(scene, copper)
    c_in_h = c_core is not None and _core_touches_target(
        c_core, hole.bounds, None, hole.seg_spec, hole.disk_spec, hole.geometry
    )
    return not c_in_h


def is_bad_shelved_region_touch(
    scene: DrcScene, copper: DrcCopperItem, region_geom: BaseGeometry
) -> bool:
    """Return True when a shelved polygon region touching signal copper fails strict checking."""
    c_core = _item_core(scene, copper)
    tol = (
        PAD_AREA_TOL_NM
        if copper.clearance_obj in ("SMDPad", "THPad")
        else BAD_CONN_TOL_NM
    )
    return c_core is not None and not _core_touches_geom(c_core, region_geom, tol)


def is_bad_shelved_region_hole_touch(
    hole: DrcHoleItem, region_geom: BaseGeometry
) -> bool:
    """Return True when a shelved polygon region touching a plated hole fails strict checking."""
    return not _core_touches_geom(_hole_core(hole), region_geom)
