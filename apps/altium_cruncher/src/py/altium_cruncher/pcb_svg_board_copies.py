"""The board's components, bodies and embedded board copies, as the board's
Fab view states them (``placements()``, ``bodies()``, ``repeats()`` and
``child(step)``).

A copy's components are placed on the panel. Their bodies, and the child
board's free bodies (its own view's), are stated in the child board's frame,
and the copy's repeat places them with its placement, turn and mirror
included. The overlays draw a copy as its child board draws itself and place
the result on the panel with the repeat, so equal footprints still share
their projections and symbols. A mirrored copy shows its child's bottom face
up: what the child draws on one side lands on the panel's other side,
reflected.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
import re
from typing import TYPE_CHECKING, Literal

import msgspec
from altium_monkey.geom.generated import GeomAffine2D
from msgspec import UnsetType

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabBody, FabComponent

Side = Literal["top", "bottom"]
# A copy's model bytes reader: the bytes of a step's model, by step and model id.
type StepModelBytes = Callable[[str, str], bytes]

_NM_PER_MIL = 25_400.0


@dataclass(frozen=True, slots=True)
class BoardCopy:
    """One embedded board copy (a ``FabRepeat``): its id, its child step's
    id, and the placement from the child's nanometres to the panel's."""

    id: str
    step: str
    placement: GeomAffine2D

    @property
    def mirrored(self) -> bool:
        """Whether the copy is mirrored: its placement reflects."""
        placement = self.placement
        return placement.a * placement.d - placement.b * placement.c < 0.0

    @property
    def turn(self) -> float:
        """The copy's turn in degrees, counter-clockwise. The placement is
        this turn after a mirror in x where the copy is mirrored, so its
        second column is the turn's either way."""
        return math.degrees(math.atan2(-self.placement.c, self.placement.d))

    @property
    def token(self) -> str:
        """The copy's id as a token of SVG ids: ``e0[1,2]`` is ``e0_1_2``."""
        return re.sub(r"[^0-9A-Za-z]+", "_", self.id).strip("_")

    def child_side(self, side: Side) -> Side:
        """The child's side that shows on the panel's ``side``."""
        if not self.mirrored:
            return side
        return "bottom" if side == "top" else "top"

    def panel_mils(self, x_nm: float, y_nm: float) -> tuple[float, float]:
        """A child point in nm, on the panel in mils. A point the repeat
        places is not on Altium's unit grid, so it is read as plain nm."""
        placement = self.placement
        return (
            (placement.a * x_nm + placement.c * y_nm + placement.tx) / _NM_PER_MIL,
            (placement.b * x_nm + placement.d * y_nm + placement.ty) / _NM_PER_MIL,
        )

    def svg_rotation(self, rotation: float) -> float:
        """The SVG turn on the panel, in (-180, 180] degrees, of a child
        drawing that its own SVG frame turns by ``rotation`` degrees. The SVG
        frame's Y runs down, so the copy's turn reverses there, and a mirror
        (``svg_reflects``) reverses the drawing's turn and adds a half turn
        to the reflection in Y it leaves."""
        if self.mirrored:
            return _canonical(180.0 - self.turn - rotation)
        return _canonical(rotation - self.turn)

    @property
    def svg_reflects(self) -> bool:
        """Whether the copy adds a reflection in Y (``scale(1 -1)``) to the
        child drawings it places, after their ``svg_rotation``."""
        return self.mirrored

    def svg_offset(self, dx: float, dy: float) -> tuple[float, float]:
        """An offset in the child's SVG frame (Y down), in the panel's."""
        if self.mirrored:
            dx = -dx
        turn = math.radians(-self.turn)
        cos_t, sin_t = math.cos(turn), math.sin(turn)
        return dx * cos_t - dy * sin_t, dx * sin_t + dy * cos_t


@dataclass(frozen=True, slots=True)
class CopyAnchor:
    """Where a copy puts one child drawing on the panel: the copy, and the
    drawing's origin there in mils."""

    copy: BoardCopy
    x_mils: float
    y_mils: float


@dataclass(frozen=True, slots=True)
class StatedBody:
    """One 3D body as a board's view states it, in its board's frame: its
    record index, its owning component's record index and the component
    (None for a free body), and for a board copy's component, the component
    as the copy places it on the panel."""

    index: int
    owner: int | None
    component: FabComponent | None
    body: FabBody
    panel: FabComponent | None = None


def board_copies(query: FabView) -> tuple[BoardCopy, ...]:
    """The board's embedded board copies, in the order it states its
    repeats; none for a board without them."""
    return tuple(
        BoardCopy(each.id, each.step, each.placement) for each in query.repeats()
    )


def board_components(query: FabView) -> list[FabComponent]:
    """The board's own components (not a copy's), in the view's order."""
    return [each for each in query.placements() if isinstance(each.copy, UnsetType)]


def component_face(component: FabComponent) -> str:
    """The face a component shows on: its side, or for a part placed on an
    inner layer (embedded), neither (``inner``), as its record's layer says."""
    layer = component.placement_layer
    if isinstance(layer, UnsetType) or layer in ("TOP", "BOTTOM"):
        return component.side
    return "inner"


def board_bodies(query: FabView) -> list[StatedBody]:
    """The board's own bodies in record order: its components' (not a
    copy's) and its free bodies."""
    placed = {each.id: each for each in board_components(query)}
    stated: list[StatedBody] = []
    for body in query.bodies():
        if not isinstance(body.copy, UnsetType):
            continue
        if isinstance(body.component, UnsetType):
            stated.append(StatedBody(record_index(body), None, None, body))
            continue
        component = placed.get(body.component)
        if component is not None:
            stated.append(
                StatedBody(record_index(body), record_index(component), component, body)
            )
    stated.sort(key=lambda each: each.index)
    return stated


def copy_components(
    query: FabView, copy: BoardCopy
) -> list[tuple[FabComponent, FabComponent]]:
    """The copy's components in listing order, each as placed on the panel
    and restated in its child's frame (the copy's placement undone)."""
    undo = _inverse(copy.placement)
    return [
        (
            component,
            msgspec.structs.replace(
                component, placement=undo.compose(component.placement)
            ),
        )
        for component in query.placements()
        if component.copy == copy.id
    ]


def copy_bodies(query: FabView, child: FabView, copy: BoardCopy) -> list[StatedBody]:
    """A board copy's bodies in its child's frame and record order: its
    components' (each restated in the child's frame, with the component as
    placed on the panel) and the child board's free bodies (``child``, the
    child step's view). Every copy of one child step gives the same bodies."""
    components = {
        panel.id: (panel, component)
        for panel, component in copy_components(query, copy)
    }
    stated: list[StatedBody] = []
    for body in query.bodies():
        if body.copy != copy.id or not isinstance(body.component, str):
            continue
        found = components.get(body.component)
        if found is not None:
            panel, component = found
            stated.append(
                StatedBody(
                    record_index(body), record_index(component), component, body, panel
                )
            )
    stated.extend(
        StatedBody(record_index(body), None, None, body)
        for body in child.bodies()
        if isinstance(body.copy, UnsetType) and isinstance(body.component, UnsetType)
    )
    stated.sort(key=lambda each: each.index)
    return stated


def record_index(stated: FabComponent | FabBody) -> int:
    """A component's or body's record index on its board, the last part of
    its id (``component.<index>``, ``<copy>/body.<index>``)."""
    return int(stated.id.rsplit(".", 1)[1])


def undo_placement(copy: BoardCopy) -> GeomAffine2D:
    """The placement from the panel's nanometres back to the child's."""
    return _inverse(copy.placement)


def _inverse(placement: GeomAffine2D) -> GeomAffine2D:
    det = placement.a * placement.d - placement.b * placement.c
    a, b = placement.d / det, -placement.b / det
    c, d = -placement.c / det, placement.a / det
    return GeomAffine2D(
        a,
        b,
        c,
        d,
        -(a * placement.tx + c * placement.ty),
        -(b * placement.tx + d * placement.ty),
    )


def _canonical(angle: float) -> float:
    value = math.fmod(angle, 360.0)
    if value <= -180.0:
        value += 360.0
    elif value > 180.0:
        value -= 360.0
    return 0.0 if math.isclose(value, 0.0, abs_tol=1e-9) else value


__all__ = [
    "BoardCopy",
    "CopyAnchor",
    "StatedBody",
    "StepModelBytes",
    "board_bodies",
    "board_components",
    "board_copies",
    "component_face",
    "copy_bodies",
    "copy_components",
    "record_index",
    "undo_placement",
]
