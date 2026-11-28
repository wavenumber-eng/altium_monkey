"""Shared terminal lookup and inter-pad frame geometry for 2-terminal virtual symbols."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab._view_items import layer_items
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArc,
    PlacedCapsule,
    PlacedDisk,
    PlacedLand,
    PlacedOutline,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
    shape_from_geometry,
)
from altium_monkey.geom.generated import GeomAffine2D

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabComponentPin


@dataclass(frozen=True, slots=True)
class InterPadFrame:
    """Local coordinate frame centered between two terminal pad centers.

    ``origin`` is the exact midpoint of the two terminal centers so
    ``frame.point(-0.5 * frame.full_len, 0.0)`` lands on terminal A's pad
    center and ``frame.point(+0.5 * frame.full_len, 0.0)`` lands on terminal
    B's pad center.
    """

    origin: PlacedPoint
    u: PlacedPoint
    p: PlacedPoint
    usable_len: float
    span: float
    full_len: float

    def point(self, along: float, normal: float) -> PlacedPoint:
        return (
            self.origin[0] + self.u[0] * along + self.p[0] * normal,
            self.origin[1] + self.u[1] * along + self.p[1] * normal,
        )

    @property
    def is_right_handed(self) -> bool:
        return (self.u[0] * self.p[1] - self.u[1] * self.p[0]) > 0.0


def shape_bounds(shape: PlacedShape) -> tuple[float, float, float, float]:
    if isinstance(shape, PlacedDisk):
        cx, cy = shape.center
        r = shape.radius
        return (cx - r, cy - r, cx + r, cy + r)
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        return (
            min(shape.start[0], shape.end[0]) - r,
            min(shape.start[1], shape.end[1]) - r,
            max(shape.start[0], shape.end[0]) + r,
            max(shape.start[1], shape.end[1]) + r,
        )
    if isinstance(shape, PlacedRect):
        xs = [c[0] for c in shape.corners]
        ys = [c[1] for c in shape.corners]
        return (min(xs), min(ys), max(xs), max(ys))
    assert isinstance(shape, PlacedOutline)
    xs: list[float] = []
    ys: list[float] = []
    for piece in shape.pieces:
        if isinstance(piece, PlacedArc):
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                pt = piece.point_at(frac)
                xs.append(pt[0])
                ys.append(pt[1])
        else:
            xs.append(piece[0])
            ys.append(piece[1])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)


def _project_shape_interval(
    shape: PlacedShape,
    origin: PlacedPoint,
    axis: PlacedPoint,
) -> tuple[float, float]:
    ax, ay = axis
    ox, oy = origin
    if isinstance(shape, PlacedDisk):
        c = (shape.center[0] - ox) * ax + (shape.center[1] - oy) * ay
        return (c - shape.radius, c + shape.radius)
    if isinstance(shape, PlacedCapsule):
        p0 = (shape.start[0] - ox) * ax + (shape.start[1] - oy) * ay
        p1 = (shape.end[0] - ox) * ax + (shape.end[1] - oy) * ay
        return (min(p0, p1) - shape.radius, max(p0, p1) + shape.radius)
    if isinstance(shape, PlacedRect):
        vals = [(c[0] - ox) * ax + (c[1] - oy) * ay for c in shape.corners]
        return (min(vals), max(vals))
    assert isinstance(shape, PlacedOutline)
    vals = []
    for piece in shape.pieces:
        if isinstance(piece, PlacedArc):
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                pt = piece.point_at(frac)
                vals.append((pt[0] - ox) * ax + (pt[1] - oy) * ay)
        else:
            vals.append((piece[0] - ox) * ax + (piece[1] - oy) * ay)
    return (min(vals), max(vals)) if vals else (0.0, 0.0)


def collect_side_lands_and_holes(
    view: FabView,
    side: Literal["top", "bottom"],
) -> tuple[
    dict[str, PlacedLand],
    dict[tuple[str, str], PlacedLand],
    dict[str, PlacedPoint],
]:
    copper_key = "TOP" if side == "top" else "BOTTOM"
    comp_ids = {c.id: c.id for c in view.placements()}
    lands_by_owner: dict[str, PlacedLand] = {}
    lands_by_pin: dict[tuple[str, str], PlacedLand] = {}
    for item in layer_items(view, copper_key, comp_ids).items:
        if isinstance(item, PlacedLand):
            if item.id:
                lands_by_owner.setdefault(item.id, item)
            if item.component and item.pin is not None:
                lands_by_pin.setdefault(
                    (item.component, item.pin.strip().casefold()), item
                )

    hole_centers: dict[str, PlacedPoint] = {}
    for hole in view.holes():
        placement = (
            hole.placement
            if isinstance(hole.placement, GeomAffine2D)
            else GeomAffine2D.identity()
        )
        try:
            b = shape_bounds(shape_from_geometry(hole.shape, placement))
        except Exception:  # noqa: BLE001
            continue
        center = (0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3]))
        hole_centers[hole.id] = center
        if not isinstance(hole.source, type(UNSET)) and hole.source:
            hole_centers[hole.source] = center
    return lands_by_owner, lands_by_pin, hole_centers


def terminal_lands(
    pins: tuple[FabComponentPin, ...],
    lands_by_owner: dict[str, PlacedLand],
    lands_by_pin: dict[tuple[str, str], PlacedLand],
    comp_id: str,
) -> list[PlacedLand]:
    found: list[PlacedLand] = []
    seen: set[int] = set()
    for pin in pins:
        owner_id = pin.owner if isinstance(pin.owner, str) else None
        land = (lands_by_owner.get(owner_id) if owner_id else None) or lands_by_pin.get(
            (comp_id, pin.name.strip().casefold())
        )
        if land is not None and id(land) not in seen:
            seen.add(id(land))
            found.append(land)
    return found


def terminal_center(
    pins: tuple[FabComponentPin, ...],
    lands_by_owner: dict[str, PlacedLand],
    lands_by_pin: dict[tuple[str, str], PlacedLand],
    comp_id: str,
    hole_centers: dict[str, PlacedPoint],
) -> PlacedPoint | None:
    pts: list[PlacedPoint] = []
    for pin in pins:
        owner_id = pin.owner if isinstance(pin.owner, str) else None
        land = (lands_by_owner.get(owner_id) if owner_id else None) or lands_by_pin.get(
            (comp_id, pin.name.strip().casefold())
        )
        if land is not None:
            b = shape_bounds(land.shape)
            pts.append((0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])))
        elif owner_id and owner_id in hole_centers:
            pts.append(hole_centers[owner_id])
    if not pts:
        return None
    return (
        sum(pt[0] for pt in pts) / len(pts),
        sum(pt[1] for pt in pts) / len(pts),
    )


def compute_inter_pad_frame(
    a_pins: tuple[FabComponentPin, ...],
    b_pins: tuple[FabComponentPin, ...],
    *,
    comp_id: str,
    side: Literal["top", "bottom"],
    lands_by_owner: dict[str, PlacedLand],
    lands_by_pin: dict[tuple[str, str], PlacedLand],
    hole_centers: dict[str, PlacedPoint],
) -> InterPadFrame | None:
    """Build a local frame centered between the two terminal pad centers from ``a_pins`` to ``b_pins``."""
    a = terminal_center(a_pins, lands_by_owner, lands_by_pin, comp_id, hole_centers)
    b = terminal_center(b_pins, lands_by_owner, lands_by_pin, comp_id, hole_centers)
    if a is None or b is None:
        return None
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if not math.isfinite(length) or length < 100_000.0:
        return None
    u = (dx / length, dy / length)
    p = (-u[1], u[0])
    if side == "bottom":
        p = (-p[0], -p[1])

    a_lands = terminal_lands(a_pins, lands_by_owner, lands_by_pin, comp_id)
    b_lands = terminal_lands(b_pins, lands_by_owner, lands_by_pin, comp_id)

    if a_lands and b_lands:
        a_max_u = max(_project_shape_interval(land.shape, a, u)[1] for land in a_lands)
        b_min_u = min(_project_shape_interval(land.shape, a, u)[0] for land in b_lands)
        gap = b_min_u - a_max_u
        p_intervals = [
            _project_shape_interval(land.shape, a, p) for land in (*a_lands, *b_lands)
        ]
        span = max(
            max(hi for _, hi in p_intervals) - min(lo for lo, _ in p_intervals),
            length * 0.45,
        )
        if gap >= 0.15 * length:
            margin = min(gap * 0.08, 60_000.0)
            usable_len = max(gap - 2.0 * margin, gap * 0.80)
        else:
            usable_len = length * 0.55
    else:
        usable_len = length * 0.55
        span = length * 0.65

    origin = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
    return InterPadFrame(
        origin=origin,
        u=u,
        p=p,
        usable_len=usable_len,
        span=span,
        full_len=length,
    )


def parse_polarized_type_token(
    raw: str | None,
    *,
    polarized_tokens: frozenset[str],
    non_polarized_tokens: frozenset[str],
) -> bool | None:
    if raw is None:
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    if tok in polarized_tokens:
        return True
    if tok in non_polarized_tokens:
        return False
    return None


def polyline_strokes(
    points: list[PlacedPoint],
    *,
    width_nm: float,
    layer_name: str,
    layer_key: str,
    kind: str,
    id_prefix: str,
) -> list[PlacedStroke]:
    out: list[PlacedStroke] = []
    for idx in range(len(points) - 1):
        p0, p1 = points[idx], points[idx + 1]
        if math.dist(p0, p1) <= COINCIDENT_NM:
            continue
        out.append(
            PlacedStroke(
                layer=layer_name,
                net=None,
                kind=kind,
                id=f"{id_prefix}.p{idx}",
                source=None,
                start=p0,
                end=p1,
                center=None,
                clockwise=False,
                width=width_nm,
                cap="round",
                layer_key=layer_key,
            )
        )
    return out
