"""The component bodies a board's illustrations draw, as the board's Fab
view states them (``view_body_inputs``).

The view states lengths in whole nm, which are read back on Altium's unit
grid, so the illustration keys keep the meaning of the saved values. An
embedded board copy's are read in its child board's frame, so they equal the
child's own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
import math
from typing import TYPE_CHECKING, cast

from altium_monkey.altium_record_types import PCB_UNLINKED_INDEX
from altium_monkey.geom.generated import (
    GeomPathSegmentCircularArc,
    GeomPathSegmentCircularArcByRadius,
    GeomPathSegmentLine,
)
from msgspec import UnsetType

from .altium_cruncher_pcb_assembly_svg_base import (
    _component_rotation,
    _drawn_bottom,
    _mils,
)
from .pcb_illustration_model_geometry import ModelGeometryError
from .pcb_svg_board_copies import (
    BoardCopy,
    StatedBody,
    board_bodies,
    copy_bodies,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabComponent,
        FabModel,
    )
    from altium_monkey.geom.generated import GeomPoint2D, GeomRing2D

_IU_MM = 0.00000254
_MIL_MM = 0.0254
# Altium's internal unit, 1/10000 mil, in nanometres.
_NM_PER_UNIT = 2.54
_KINDS = {"extruded": 0, "generic": 1, "cylinder": 2, "sphere": 3}

# A ring segment: None for a line, else an arc's centre (board mm) and sweep.
type RingArc = tuple[tuple[float, float], str] | None


@dataclass(frozen=True, slots=True)
class BodyRing:
    """One closed outline ring on the board in mm: its points and, per
    point, the segment to the next one."""

    points_mm: tuple[tuple[float, float], ...]
    segments: tuple[RingArc, ...]

    def to_json(self) -> dict[str, object]:
        """The ring as the extrusion request states it, built anew on each
        call, since the request turns it into the component's frame."""
        return {
            "points": [[x, y] for x, y in self.points_mm],
            "segments": [
                {"kind": "line"}
                if segment is None
                else {
                    "kind": "arc",
                    "center": [segment[0][0], segment[0][1]],
                    "sweep": segment[1],
                }
                for segment in self.segments
            ],
        }


@dataclass(frozen=True, slots=True)
class IllustrationBodyModel:
    """The embedded STEP model a body draws: its decompressed payload's
    SHA-256, its name, and its bytes, read when they are first needed."""

    sha256: str
    name: str
    step_bytes: Callable[[], bytes]


@dataclass(frozen=True, slots=True)
class IllustrationBodyInput:
    """What an illustration reads of one component body.

    Lengths keep the units Altium saves them in: the anchor and the model
    origin in mils, the rest in mm. ``kind`` is MODEL.MODELTYPE (0
    extruded, 1 STEP, 2 cylinder, 3 sphere). The opacity is as saved, and
    its readers check it. ``lower_z_mm`` and ``upper_z_mm`` are the body's
    bottom and top heights (an extrusion's MODEL.EXTRUDED.MINZ and MAXZ
    where the record saves them). The pose fields are read for a STEP body,
    the outline for an extruded or STEP body, the holes for an extruded
    one, and the sizes and centre for a cylinder or sphere.
    """

    # The body's record index.
    index: int
    # The key the direct batches group bodies by: the owning component's
    # index as saved, a free body's saved unlinked index, else -1 - index.
    batch_owner: int
    # The owning component's record index and designator; None, a free body.
    owner: int | None = None
    designator: str | None = None
    # Whether the body is authored on the bottom side.
    bottom: bool = False
    kind: int = 0
    colour: tuple[float, float, float] = (0.5, 0.5, 0.5)
    opacity: float = 1.0
    # Whether the colour replaces a STEP model's colours.
    override: bool = False
    # The component's origin, or a free body's own, in mils; None where
    # none is known.
    anchor_mils: tuple[float, float] | None = (0.0, 0.0)
    # The owning component's rotation in degrees, 0 for a free body.
    component_rotation: float = 0.0
    # MODEL.NAME, or the stated model's name; "" where none is known.
    model_name: str = ""
    model: IllustrationBodyModel | None = None
    # MODEL.2D.X and Y in mils (None where not saved), MODEL.2D.ROTATION,
    # MODEL.3D.ROTX, ROTY and ROTZ (0 where ROTZ is not saved) in degrees,
    # and MODEL.3D.DZ.
    model_origin_mils: tuple[float | None, float | None] = (None, None)
    rotation: float = 0.0
    rotation_x: float = 0.0
    rotation_y: float = 0.0
    rotation_z: float = 0.0
    dz_mm: float = 0.0
    outline: BodyRing | None = None
    holes: tuple[BodyRing | None, ...] = ()
    lower_z_mm: float = 0.0
    upper_z_mm: float = 0.0
    radius_mm: float = 0.0
    height_mm: float = 0.0
    # The body's 2D origin on the board in mm, a cylinder's or sphere's
    # centre.
    center_mm: tuple[float, float] = (0.0, 0.0)


def view_body_inputs(
    query: FabView,
    model_bytes: Callable[[str], bytes],
    child: BoardCopy | None = None,
) -> tuple[IllustrationBodyInput, ...]:
    """The bodies the board's Fab view states, in record order: the board's
    components' bodies (not a copy's) and its free bodies. ``model_bytes``
    reads a stated model's bytes by its id, of the board's step.

    With ``child``, a board copy, they are its child board's bodies in the
    child's frame, as the view states them: its components', each restated
    in the child's frame, and the child's free bodies, by their record
    index on the child, with ``model_bytes`` reading the child step's
    models. Every copy of one child step gives the same bodies."""
    if child is None:
        board, stated = query, board_bodies(query)
    else:
        child_view = query.child(child.step)
        if child_view is None:
            return ()
        board, stated = child_view, copy_bodies(query, child_view, child)
    models = {model.id: model for model in board.models()}
    return tuple(_stated_body(each, models, model_bytes) for each in stated)


def _stated_model_info(
    body: object,
    models: Mapping[str, FabModel],
    model_bytes: Callable[[str], bytes],
) -> tuple[str, IllustrationBodyModel | None]:
    raw_model = getattr(body, "model", None)
    model = models.get(raw_model) if isinstance(raw_model, str) else None
    if model is not None:
        return (
            model.name,
            IllustrationBodyModel(
                model.sha256,
                model.name,
                partial(_stated_bytes, model_bytes, model.id),
            ),
        )
    raw_name = getattr(body, "model_name", None)
    return (raw_name if isinstance(raw_name, str) else ""), None


def _stated_outline_and_holes(
    outline: object,
) -> tuple[BodyRing | None, tuple[BodyRing | None, ...]]:
    if isinstance(outline, UnsetType):
        return None, ()
    outer = _stated_ring(getattr(outline, "outer"))
    holes = tuple(_stated_ring(hole) for hole in getattr(outline, "holes", None) or ())
    return outer, holes


def _stated_body(
    stated: StatedBody,
    models: Mapping[str, FabModel],
    model_bytes: Callable[[str], bytes],
) -> IllustrationBodyInput:
    """One stated body. A free body is grouped as its saved unlinked index
    groups it, anchored at its own origin and turning with no component."""
    index, owner, component, body = (
        stated.index,
        stated.owner,
        stated.component,
        stated.body,
    )
    kind = _KINDS[body.kind]
    pose = body.pose
    origin = (_mils(pose.origin.x), _mils(pose.origin.y))
    model_name, model_input = _stated_model_info(body, models, model_bytes)
    outline_ring, hole_rings = _stated_outline_and_holes(body.outline)
    if component is None or owner is None:
        anchor, rotation = origin, 0.0
    else:
        anchor = (_mils(component.placement.tx), _mils(component.placement.ty))
        rotation = _turn(component)
    return IllustrationBodyInput(
        index=index,
        batch_owner=PCB_UNLINKED_INDEX if owner is None else owner,
        owner=owner,
        designator=None if component is None else component.designator,
        bottom=_drawn_bottom(body),
        kind=kind,
        colour=_rgb(body.colour),
        opacity=body.opacity,
        override=kind == 1 and body.override_colour,
        anchor_mils=anchor,
        component_rotation=rotation,
        model_name=model_name,
        model=model_input,
        model_origin_mils=origin,
        rotation=pose.rotation / 1000.0,
        rotation_x=pose.rotation_x / 1000.0,
        rotation_y=pose.rotation_y / 1000.0,
        rotation_z=pose.rotation_z / 1000.0,
        dz_mm=_units(pose.dz) * _IU_MM,
        outline=outline_ring,
        holes=hole_rings,
        lower_z_mm=_length_mm(body.min_z),
        upper_z_mm=_length_mm(body.max_z),
        radius_mm=_length_mm(body.radius),
        height_mm=_length_mm(body.height),
        center_mm=(_units(pose.origin.x) * _IU_MM, _units(pose.origin.y) * _IU_MM),
    )


def _turn(component: FabComponent) -> float:
    """The component's rotation in degrees as its record saves it: the
    stated whole millidegrees, unless its placement holds a finer turn
    (``_component_rotation``). The placement's turn carries rounding noise
    of about 1e-14 degrees, which the stated value does not."""
    stated = component.rotation / 1000.0
    turn = _component_rotation(component)
    return stated if abs(turn - stated) < 1e-9 else turn


def _units(nm: float) -> float:
    """A length the view states in nm, in Altium's whole internal units as
    saved (``_mils``)."""
    return float(round(float(nm) / _NM_PER_UNIT))


def _length_mm(nm: float | UnsetType) -> float:
    """A stated length in mm on Altium's unit grid; NaN where none is
    stated, which the readers reject as the records' negative size."""
    return math.nan if isinstance(nm, UnsetType) else _units(nm) * _IU_MM


def _rgb(colour: str) -> tuple[float, float, float]:
    """A ``#rrggbb`` colour as the channels ``colorref`` reads."""
    return cast(
        tuple[float, float, float],
        tuple(int(colour[start : start + 2], 16) / 255 for start in (1, 3, 5)),
    )


def _stated_ring(ring: GeomRing2D) -> BodyRing | None:
    """A stated ring on the board in mm, its points and arc centres on
    Altium's unit grid; None for a segment kind a saved outline has not.
    The view states an outer ring counter-clockwise and a hole clockwise,
    so a ring saved the other way round reads reversed: the same solid,
    though Geometer may start a face's path at another vertex."""
    points = list(ring.points)
    segments: list[RingArc] = []
    for index, segment in enumerate(ring.segs):
        if isinstance(segment, GeomPathSegmentLine):
            segments.append(None)
            continue
        if isinstance(segment, GeomPathSegmentCircularArc):
            center: tuple[float, float] = (segment.center.x, segment.center.y)
        elif isinstance(segment, GeomPathSegmentCircularArcByRadius):
            center = _arc_center(
                points[index],
                points[(index + 1) % len(points)],
                segment.radius,
                clockwise=segment.direction == "cw",
                major=segment.major_arc,
            )
        else:
            return None
        segments.append(
            (
                (_mils(center[0]) * _MIL_MM, _mils(center[1]) * _MIL_MM),
                segment.direction,
            )
        )
    return BodyRing(
        tuple((_mils(x) * _MIL_MM, _mils(y) * _MIL_MM) for x, y in points),
        tuple(segments),
    )


def _arc_center(
    start: GeomPoint2D,
    end: GeomPoint2D,
    radius: float,
    *,
    clockwise: bool,
    major: bool,
) -> tuple[float, float]:
    """The centre of an arc stated by its ends and radius, in nm."""
    dx, dy = end.x - start.x, end.y - start.y
    chord = math.hypot(dx, dy)
    mid = ((start.x + end.x) / 2.0, (start.y + end.y) / 2.0)
    if chord <= 0.0:
        return mid
    height = math.sqrt(max(0.0, radius * radius - (chord / 2.0) ** 2))
    if clockwise != major:
        height = -height
    return mid[0] - dy * height / chord, mid[1] + dx * height / chord


def _stated_bytes(model_bytes: Callable[[str], bytes], model: str) -> bytes:
    """A stated model's bytes; a board that does not give them fails that
    body alone."""
    try:
        return model_bytes(model)
    except (KeyError, ValueError) as error:
        raise ModelGeometryError(f"embedded STEP unreadable: {error}") from error


__all__ = [
    "BodyRing",
    "IllustrationBodyInput",
    "IllustrationBodyModel",
    "view_body_inputs",
]
