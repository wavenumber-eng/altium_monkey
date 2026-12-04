"""Place assembly projection symbols of component bodies on a PCB SVG canvas.

The bodies are the board's Fab view's (``bodies()``, ``models()``): the
board's components' and its free bodies, their poses, extrusions and
embedded models. Their STEP models are projected by Geometer and their
extruded outlines are traced here. Each projection is drawn once as a
symbol in local, component-relative millimetres (Y up) and placed per
component with a transform, so repeated footprints share geometry.
On a panel, each embedded board copy's bodies are drawn as its child board
draws them and placed by the copy's repeat (``pcb_svg_board_copies``).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
import html
import math
import re
from typing import TYPE_CHECKING, Literal

from msgspec import UnsetType

from .altium_cruncher_pcb_assembly_model_helper import PcbAssemblyModelHelper
from .altium_cruncher_pcb_svg_assembly_projection import (
    AssemblyProjectedArc,
    AssemblyProjectedGeometry,
    AssemblyProjectedPath,
    Segment,
)
from .pcb_illustration_geometry_svg import svg_subpath_from_c0_path
from .pcb_svg_board_copies import (
    BoardCopy,
    CopyAnchor,
    StatedBody,
    StepModelBytes,
    board_bodies,
    board_copies,
    copy_bodies,
)

if TYPE_CHECKING:
    from .pcb_svg_frame import SvgFrame
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabBody,
        FabComponent,
        FabModel,
    )
    from altium_monkey.geom.generated import GeomRing2D
    from shapely.geometry.base import BaseGeometry

_MIL_TO_MM = 0.0254
_NM_PER_MIL = 25_400.0
# Altium's internal unit, 1/10000 mil, in nanometres.
_NM_PER_UNIT = 2.54
_UNITS_PER_MIL = 10_000.0
# The transform and ring helpers of the released renderer.
_HELPER = PcbAssemblyModelHelper()
# Detail linework is denser than the outline, so it is drawn thinner: the
# released renderer drew 0.08 mm detail beside its 0.12 mm default width.
_DETAIL_WIDTH_RATIO = 2.0 / 3.0

Side = Literal["top", "bottom"]
SymbolMode = Literal["simple", "detail"]
type SymbolKey = tuple[object, ...]
type ModeFor = Callable[[str], SymbolMode]


@dataclass(frozen=True, slots=True)
class _Placement:
    """A component-relative frame on the unmirrored SVG canvas, in mm."""

    tx_mm: float
    ty_mm: float
    rotation_deg: float
    bottom: bool

    @classmethod
    def at(
        cls,
        context: SvgFrame,
        *,
        side: Side,
        x_mils: float,
        y_mils: float,
        component_rotation_deg: float,
    ) -> _Placement:
        return cls(
            context.x_to_svg(float(x_mils)),
            context.y_to_svg(float(y_mils)),
            -90.0 - float(component_rotation_deg),
            side == "bottom",
        )

    def placed(self, context: SvgFrame, anchor: CopyAnchor) -> _Placement:
        """This child-frame placement as a board copy puts it on the panel:
        at the anchor, turned and reflected as the copy turns and mirrors
        the child's SVG frame."""
        copy = anchor.copy
        return _Placement(
            context.x_to_svg(anchor.x_mils),
            context.y_to_svg(anchor.y_mils),
            copy.svg_rotation(self.rotation_deg),
            self.bottom != copy.svg_reflects,
        )

    def transform(self, context: SvgFrame) -> str:
        value = f"translate({context.fmt(self.tx_mm)} {context.fmt(self.ty_mm)})"
        if not math.isclose(self.rotation_deg, 0.0, abs_tol=1e-9):
            value += f" rotate({context.fmt(self.rotation_deg)})"
        if self.bottom:
            # Keep the local Y reflection rightmost so it applies first.
            value += " scale(1 -1)"
        return value

    def local_up_mm(
        self, context: SvgFrame, x_mm: float, y_mm: float
    ) -> tuple[float, float]:
        """Board millimetres to this frame's local Y-up millimetres."""
        dx = context.x_to_svg(float(x_mm) / _MIL_TO_MM) - self.tx_mm
        dy = context.y_to_svg(float(y_mm) / _MIL_TO_MM) - self.ty_mm
        angle = math.radians(-self.rotation_deg)
        local_x = dx * math.cos(angle) - dy * math.sin(angle)
        local_y = dx * math.sin(angle) + dy * math.cos(angle)
        return local_x, (local_y if self.bottom else -local_y)


@dataclass(frozen=True, slots=True)
class StepBody:
    """A body whose embedded STEP model is projected by Geometer: its
    model's SHA-256 and name, and its bytes, read only when a projection is
    computed (``step_bytes``)."""

    body_index: int
    component_index: int
    designator: str
    model_hash: str
    model_label: str
    step_bytes: Callable[[], bytes]
    placement_mils: tuple[float, float, float]
    pose_signature: tuple[float, ...]
    transform_matrix: list[list[float]]
    # The side it is projected from, its board's: a copy's child side.
    side: Side = "top"
    # Where a board copy puts it on the panel; None for the board's own.
    copy: CopyAnchor | None = None


@dataclass(frozen=True, slots=True)
class CopyExtrusion:
    """A board copy's component with extruded bodies seen from one side:
    its anchor on the panel, its record index on the child board, the
    component in the child's frame, its bodies and the child's side."""

    anchor: CopyAnchor
    index: int
    component: FabComponent
    bodies: list[FabBody]
    side: Side


@dataclass(slots=True)
class AssemblyBodies:
    """The bodies seen from one board side."""

    step: list[StepBody] = field(default_factory=list)
    # Each component's extruded bodies and the component, by its record index.
    extruded: dict[int, tuple[FabComponent, list[FabBody]]] = field(
        default_factory=dict
    )
    # Components with a projected body on this side, drawn or not.
    with_bodies: set[int] = field(default_factory=set)
    # The board copies' components with extruded bodies, by copy and record
    # index, in copy order.
    copy_extruded: dict[tuple[str, int], CopyExtrusion] = field(default_factory=dict)
    # The board copies' components with a projected body on this side, by
    # copy and record index, each as stated on the panel.
    copy_with_bodies: dict[tuple[str, int], FabComponent] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AssemblyInstance:
    """One placed symbol: a STEP body or the extruded bodies of one component."""

    group_id: str
    component_index: int | None
    designator: str
    source: Literal["step", "extruded"]
    transform: str
    symbol_key: SymbolKey
    geometry: AssemblyProjectedGeometry
    mode: SymbolMode
    model_hash: str = ""
    # The board copy that places it, by id; "" for the board's own.
    copy: str = ""
    # A copy's component's record index on its child board.
    copy_index: int | None = None


@dataclass(frozen=True, slots=True)
class AssemblyOverlayPaint:
    """Overlay stroke paint plus per-designator overrides (colour, width mm)."""

    color: str
    line_width_mm: float
    default_mode: SymbolMode
    components: Mapping[str, tuple[str, float]] = field(default_factory=dict)


def collect_assembly_bodies(
    query: FabView,
    side: Side,
    model_bytes: StepModelBytes,
    *,
    skip: Collection[str] = (),
) -> AssemblyBodies:
    """The bodies the board's Fab view states that are seen from one side,
    in record order, leaving out ``skip`` designators: the board's
    components' bodies and its free bodies, then each board copy's. A
    generic body that draws a stated model is projected; an extruded one is
    traced with its component's (a free extrusion is not drawn).
    ``model_bytes`` reads a stated model's bytes by its step's and its id.

    A copy's bodies are its child board's, seen from the child's side that
    shows (``BoardCopy.child_side``), drawn as the child draws them and
    placed by the copy. ``skip`` names the board's own components, which
    the view's per-designator overrides name: a copy takes the view's."""
    models = {model.id: model for model in query.models()}
    board_bytes = partial(model_bytes, query.board().step)
    bodies = AssemblyBodies()
    for stated in board_bodies(query):
        if _shown(stated, side, skip):
            _add_board_body(bodies, stated, models, board_bytes, side)
    for copy in board_copies(query):
        child = query.child(copy.step)
        if child is not None:
            _collect_copy_bodies(
                query, child, copy, copy.child_side(side), model_bytes, bodies
            )
    return bodies


def _shown(stated: StatedBody, side: Side, skip: Collection[str]) -> bool:
    """Whether a body is drawn on one side: seen from it, and its
    component not left out."""
    component = stated.component
    if component is not None and component.designator in skip:
        return False
    return _drawn_bottom(stated.body) == (side == "bottom")


def _stated_model(body: FabBody, models: Mapping[str, FabModel]) -> FabModel | None:
    """The stated model a body draws, or None."""
    return models.get(body.model) if isinstance(body.model, str) else None


def _add_board_body(
    bodies: AssemblyBodies,
    stated: StatedBody,
    models: Mapping[str, FabModel],
    model_bytes: Callable[[str], bytes],
    side: Side,
) -> None:
    """One of the board's own bodies seen from ``side``: a projected STEP
    body, or an extrusion its component traces."""
    component, body = stated.component, stated.body
    index = -1 if stated.owner is None else stated.owner
    if index >= 0:
        bodies.with_bodies.add(index)
    model = _stated_model(body, models)
    if body.kind == "generic" and model is not None:
        bodies.step.append(
            _step_body(stated.index, index, component, body, model, model_bytes, side)
        )
    elif body.kind == "extruded" and component is not None:
        bodies.extruded.setdefault(index, (component, []))[1].append(body)


def _collect_copy_bodies(
    query: FabView,
    child: FabView,
    copy: BoardCopy,
    side: Side,
    model_bytes: StepModelBytes,
    bodies: AssemblyBodies,
) -> None:
    """One board copy's bodies seen from the child's ``side``, in the
    child's record order: its components' bodies and the child's free
    bodies (``child``, the child step's view), each anchored on the panel."""
    models = {model.id: model for model in child.models()}
    step_bytes = partial(model_bytes, copy.step)
    for stated in copy_bodies(query, child, copy):
        if _drawn_bottom(stated.body) == (side == "bottom"):
            _add_copy_body(bodies, copy, stated, models, step_bytes, side)


def _add_copy_body(
    bodies: AssemblyBodies,
    copy: BoardCopy,
    stated: StatedBody,
    models: Mapping[str, FabModel],
    model_bytes: Callable[[str], bytes],
    side: Side,
) -> None:
    """One board copy's body seen from its child's ``side``, anchored on
    the panel (``_copy_anchor``)."""
    component, body = stated.component, stated.body
    anchor = _copy_anchor(copy, stated)
    index = -1 if stated.owner is None else stated.owner
    if stated.panel is not None:
        bodies.copy_with_bodies[(copy.id, index)] = stated.panel
    model = _stated_model(body, models)
    if body.kind == "generic" and model is not None:
        bodies.step.append(
            _step_body(
                stated.index, index, component, body, model, model_bytes, side, anchor
            )
        )
    elif body.kind == "extruded" and component is not None:
        key = (copy.id, index)
        if key not in bodies.copy_extruded:
            bodies.copy_extruded[key] = CopyExtrusion(
                anchor, index, component, [], side
            )
        bodies.copy_extruded[key].bodies.append(body)


def _copy_anchor(copy: BoardCopy, stated: StatedBody) -> CopyAnchor:
    """Where a copy puts one of its bodies on the panel: its component's
    placement there, which is the child's composed with the repeat and off
    Altium's unit grid, so read as plain nm; a free body's origin, placed
    by the copy."""
    if stated.panel is not None:
        placement = stated.panel.placement
        return CopyAnchor(copy, placement.tx / _NM_PER_MIL, placement.ty / _NM_PER_MIL)
    origin = stated.body.pose.origin
    return CopyAnchor(copy, *copy.panel_mils(origin.x, origin.y))


def _drawn_bottom(body: FabBody) -> bool:
    """Whether a body is seen from the bottom: as its BODYPROJECTION names,
    else from the side it is mounted on."""
    if body.projection in ("top", "bottom"):
        return body.projection == "bottom"
    return body.pose.side == "bottom"


def _mils(nm: float) -> float:
    """A board-frame length the view states in nm, in mils as Altium saved
    it: Altium saves whole internal units (2.54 nm), which the view rounds
    to whole nm, so the nearest unit is the saved one. Poses read so match
    the released renderer's, and identical footprints share a projection
    signature (which keys on the offsets to a millionth of a mil). A board
    copy's saved lengths are read in its child's frame; what its repeat
    places on the panel is off the grid and is not read so."""
    return round(float(nm) / _NM_PER_UNIT) / _UNITS_PER_MIL


def _step_body(
    body_index: int,
    index: int,
    component: FabComponent | None,
    body: FabBody,
    model: FabModel,
    model_bytes: Callable[[str], bytes],
    side: Side,
    copy: CopyAnchor | None = None,
) -> StepBody:
    """A STEP body placed at its component's origin and turn, its offset from
    the component turned back into the component's frame so identical
    footprints share a projection; a free body at its own origin, unturned.
    Its turns are the stated ones, ROTZ as the view resolves it. A board
    copy's body is read in its child's frame, with its component restated
    there, and ``copy`` places it on the panel."""
    pose = body.pose
    model_x, model_y = _mils(pose.origin.x), _mils(pose.origin.y)
    if component is None:
        x_mils, y_mils, rotation = model_x, model_y, 0.0
        offset_x = offset_y = 0.0
    else:
        x_mils = _mils(component.placement.tx)
        y_mils = _mils(component.placement.ty)
        rotation = _component_rotation(component)
        delta_x, delta_y = model_x - x_mils, model_y - y_mils
        cos_r, sin_r = (
            math.cos(math.radians(rotation)),
            math.sin(math.radians(rotation)),
        )
        offset_x = delta_x * cos_r + delta_y * sin_r
        offset_y = -delta_x * sin_r + delta_y * cos_r
    bottom = side == "bottom"
    angles = (
        _canonical_angle(pose.rotation / 1000.0),
        _canonical_angle(pose.rotation_x / 1000.0),
        _canonical_angle(pose.rotation_y / 1000.0),
        _canonical_angle(pose.resolved_rotation_z / 1000.0),
    )
    pose_signature = (
        *angles,
        round(offset_x, 6),
        round(offset_y, 6),
        1.0 if bottom else 0.0,
    )
    transform = _HELPER._compose_step_component_transform(
        x_mm=offset_x * _MIL_TO_MM,
        y_mm=offset_y * _MIL_TO_MM,
        z_mm=0.0,
        model_2d_rotation_deg=angles[0],
        model_rotx_deg=angles[1],
        model_roty_deg=angles[2],
        model_rotz_deg=angles[3],
        is_bottom=bottom,
    )
    model_id = model.id
    return StepBody(
        body_index,
        index,
        "" if component is None else component.designator,
        model.sha256,
        model.name,
        lambda: model_bytes(model_id),
        (x_mils, y_mils, rotation),
        pose_signature,
        transform,
        side,
        copy,
    )


def _component_rotation(component: FabComponent) -> float:
    """The component's rotation in degrees as Altium reports it, to the
    precision its placement holds: ``rotation`` is whole millidegrees, and
    the placement's turn is the saved one."""
    stated = component.rotation / 1000.0
    placement = component.placement
    turn = math.degrees(math.atan2(placement.b, placement.a))
    return stated + math.remainder(turn - stated, 360.0)


def _canonical_angle(value: float) -> float:
    angle = math.fmod(float(value), 360.0)
    if angle <= -180.0:
        angle += 360.0
    elif angle > 180.0:
        angle -= 360.0
    if math.isclose(angle, -180.0, abs_tol=1e-9):
        angle = 180.0
    if math.isclose(angle, 0.0, abs_tol=1e-9):
        angle = 0.0
    return round(float(angle), 6)


def step_instance(
    context: SvgFrame,
    body: StepBody,
    symbol_key: SymbolKey,
    geometry: AssemblyProjectedGeometry,
    *,
    side: Side,
    mode: SymbolMode,
) -> AssemblyInstance:
    x_mils, y_mils, rotation = body.placement_mils
    placement = _Placement.at(
        context,
        side=side if body.copy is None else body.side,
        x_mils=x_mils,
        y_mils=y_mils,
        component_rotation_deg=rotation,
    )
    token = _safe_svg_token(body.designator, fallback=f"comp_{body.body_index:04d}")
    if body.copy is not None:
        copy = body.copy.copy
        return AssemblyInstance(
            f"assembly-comp-copy-{copy.token}-{token}-{body.body_index:04d}",
            None,
            body.designator,
            "step",
            placement.placed(context, body.copy).transform(context),
            symbol_key,
            geometry,
            mode,
            body.model_hash,
            copy.id,
            body.component_index if body.component_index >= 0 else None,
        )
    return AssemblyInstance(
        f"assembly-comp-{token}-{body.body_index:04d}",
        body.component_index if body.component_index >= 0 else None,
        body.designator,
        "step",
        placement.transform(context),
        symbol_key,
        geometry,
        mode,
        body.model_hash,
    )


def extruded_instances(
    context: SvgFrame,
    bodies: AssemblyBodies,
    *,
    side: Side,
    mode_for: ModeFor,
    round_digits: int,
    copy_mode: SymbolMode = "detail",
) -> list[AssemblyInstance]:
    """Trace each component's extruded body outlines, in component order,
    then each board copy's, in copy order, in ``copy_mode``."""
    instances: list[AssemblyInstance] = []
    for index, (component, owned) in sorted(bodies.extruded.items()):
        instance = _component_extrusion(
            context, index, component, owned, side, mode_for, round_digits
        )
        if instance is not None:
            instances.append(instance)
    for extrusion in bodies.copy_extruded.values():
        instance = _component_extrusion(
            context,
            extrusion.index,
            extrusion.component,
            extrusion.bodies,
            extrusion.side,
            lambda _designator: copy_mode,
            round_digits,
            extrusion.anchor,
        )
        if instance is not None:
            instances.append(instance)
    return instances


def _component_extrusion(
    context: SvgFrame,
    index: int,
    component: FabComponent,
    owned: Sequence[FabBody],
    side: Side,
    mode_for: ModeFor,
    round_digits: int,
    copy: CopyAnchor | None = None,
) -> AssemblyInstance | None:
    """One component's extruded bodies traced in its own frame. A board
    copy's component is traced in its child's frame, from the child's
    ``side``, and ``copy`` places it on the panel."""
    placement = _Placement.at(
        context,
        side=side,
        x_mils=_mils(component.placement.tx),
        y_mils=_mils(component.placement.ty),
        component_rotation_deg=_component_rotation(component),
    )
    detail: list[Segment] = []
    union: BaseGeometry | None = None
    for body in owned:
        polygon = _outline_polygon_mm(body)
        if polygon is None or polygon.is_empty:
            continue
        detail.extend(_polygon_segments(context, placement, polygon, holes=True))
        union = polygon if union is None else union.union(polygon)
    simple = (
        []
        if union is None
        else _polygon_segments(context, placement, union, holes=False)
    )
    geometry = AssemblyProjectedGeometry(
        _dedupe_local_segments(simple, round_digits),
        (),
        _dedupe_local_segments(detail, round_digits),
        (),
    )
    if geometry.is_empty:
        return None
    designator = component.designator
    token = _safe_svg_token(designator, fallback=f"comp_{index:04d}")
    symbol_key = (
        "extruded",
        _signature(geometry.simple_line_segments, round_digits),
        _signature(geometry.detail_line_segments, round_digits),
        side == "bottom",
    )
    if copy is not None:
        return AssemblyInstance(
            f"assembly-comp-copy-{copy.copy.token}-{token}-extruded-{index:04d}",
            None,
            designator,
            "extruded",
            placement.placed(context, copy).transform(context),
            symbol_key,
            geometry,
            mode_for(designator),
            copy=copy.copy.id,
            copy_index=index,
        )
    return AssemblyInstance(
        f"assembly-comp-{token}-extruded-{index:04d}",
        index,
        designator,
        "extruded",
        placement.transform(context),
        symbol_key,
        geometry,
        mode_for(designator),
    )


def _outline_polygon_mm(body: FabBody) -> BaseGeometry | None:
    """An extruded body's stated outline on the board in mm, as the released
    renderer built a record's: its rings' points, repeats dropped, each
    ring with three or more, made valid where it is not."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    outline = body.outline
    if isinstance(outline, UnsetType):
        return None
    shell = _ring_mm(outline.outer)
    if len(shell) < 3:
        return None
    holes = [ring for ring in map(_ring_mm, outline.holes or ()) if len(ring) >= 3]
    polygon = Polygon(shell, holes)
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    if polygon.is_empty:
        return None
    parts = _HELPER._extract_polygons(polygon)
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else unary_union(parts)


def _ring_mm(ring: GeomRing2D) -> list[tuple[float, float]]:
    points = [(_mils(x), _mils(y)) for x, y in ring.points]
    return [(x * _MIL_TO_MM, y * _MIL_TO_MM) for x, y in _HELPER._dedupe_ring(points)]


def _polygon_segments(
    context: SvgFrame,
    placement: _Placement,
    geometry: BaseGeometry,
    *,
    holes: bool,
) -> list[Segment]:
    segments: list[Segment] = []
    for polygon in _HELPER._extract_polygons(geometry):
        rings = [polygon.exterior, *(polygon.interiors if holes else ())]
        for ring in rings:
            segments.extend(_ring_segments(context, placement, list(ring.coords)))
    return segments


def _ring_segments(
    context: SvgFrame,
    placement: _Placement,
    coords: Sequence[Sequence[float]],
) -> list[Segment]:
    segments: list[Segment] = []
    for start, end in zip(coords, coords[1:], strict=False):
        if math.isclose(start[0], end[0], abs_tol=1e-12) and math.isclose(
            start[1], end[1], abs_tol=1e-12
        ):
            continue
        segments.append(
            (
                placement.local_up_mm(context, start[0], start[1]),
                placement.local_up_mm(context, end[0], end[1]),
            )
        )
    return segments


def _dedupe_local_segments(
    segments: Iterable[Segment], round_digits: int
) -> tuple[Segment, ...]:
    deduped: list[Segment] = []
    seen: set[Segment] = set()
    for (x1, y1), (x2, y2) in segments:
        start = (round(float(x1), round_digits), round(float(y1), round_digits))
        end = (round(float(x2), round_digits), round(float(y2), round_digits))
        if start == end:
            continue
        key = (start, end) if start <= end else (end, start)
        if key not in seen:
            seen.add(key)
            deduped.append((start, end))
    return tuple(deduped)


def _signature(segments: Iterable[Segment], round_digits: int) -> tuple[float, ...]:
    return tuple(
        round(float(value), round_digits)
        for (x1, y1), (x2, y2) in segments
        for value in (x1, y1, x2, y2)
    )


def _safe_svg_token(raw: str, *, fallback: str) -> str:
    token = re.sub(r"[^0-9A-Za-z_.-]+", "_", (raw or "").strip()).strip("._-")
    return token or fallback


# Drawing ----------------------------------------------------------------------


def assembly_overlay_svg(
    context: SvgFrame,
    instances: Sequence[AssemblyInstance],
    *,
    side: Side,
    paint: AssemblyOverlayPaint,
    include_metadata: bool,
) -> str:
    """One overlay group holding its symbol definitions and placed instances."""
    symbol_ids = _symbol_ids(instances)
    modes = [
        mode for mode in ("simple", "detail") if any(i.mode == mode for i in instances)
    ]
    attrs = [
        'id="assembly-overlay"',
        f'data-assembly-side="{side}"',
        f'data-assembly-instance-count="{len(instances)}"',
        f'data-assembly-unique-projections="{len(symbol_ids)}"',
        f'data-assembly-modes="{" ".join(modes)}"',
        f'data-assembly-default-mode="{paint.default_mode}"',
        'fill="none"',
        f'stroke="{html.escape(paint.color)}"',
        f'stroke-width="{context.fmt(max(paint.line_width_mm, 0.001))}"',
        'stroke-linecap="round"',
        'stroke-linejoin="round"',
        'vector-effect="non-scaling-stroke"',
    ]
    lines = [f"<g {' '.join(attrs)}>", "<defs>"]
    lines.extend(_symbol_defs(context, instances, symbol_ids))
    lines.append("</defs>")
    for instance in instances:
        lines.extend(
            _instance_lines(context, instance, symbol_ids, paint, include_metadata)
        )
    lines.append("</g>")
    return "\n".join(lines)


def _symbol_ids(instances: Iterable[AssemblyInstance]) -> dict[SymbolKey, str]:
    ids: dict[SymbolKey, str] = {}
    for instance in instances:
        ids.setdefault(instance.symbol_key, f"assembly-proj-{len(ids):04d}")
    return ids


def _symbol_defs(
    context: SvgFrame,
    instances: Sequence[AssemblyInstance],
    symbol_ids: Mapping[SymbolKey, str],
) -> list[str]:
    """Define each symbol only in the modes its instances draw."""
    used: dict[tuple[SymbolKey, SymbolMode], AssemblyProjectedGeometry] = {}
    for instance in instances:
        used.setdefault((instance.symbol_key, instance.mode), instance.geometry)
    lines: list[str] = []
    for (key, mode), geometry in sorted(
        used.items(), key=lambda item: (symbol_ids[item[0][0]], item[0][1] == "detail")
    ):
        segments, arcs, paths = _mode_linework(geometry, mode)
        lines.append(f'<g id="{symbol_ids[key]}-{mode}" data-assembly-symbol="{mode}">')
        lines.extend(_linework_elements(context, segments, arcs, paths))
        lines.append("</g>")
    return lines


def _mode_linework(
    geometry: AssemblyProjectedGeometry, mode: SymbolMode
) -> tuple[
    tuple[Segment, ...],
    tuple[AssemblyProjectedArc, ...],
    tuple[AssemblyProjectedPath, ...],
]:
    """A mode's linework, falling back to the other mode when one is empty."""
    simple = (
        geometry.simple_line_segments,
        geometry.simple_arcs,
        geometry.simple_paths,
    )
    detail = (
        geometry.detail_line_segments,
        geometry.detail_arcs,
        geometry.detail_paths,
    )
    first, second = (simple, detail) if mode == "simple" else (detail, simple)
    return first if first[0] or first[1] or first[2] else second


def _instance_lines(
    context: SvgFrame,
    instance: AssemblyInstance,
    symbol_ids: Mapping[SymbolKey, str],
    paint: AssemblyOverlayPaint,
    include_metadata: bool,
) -> list[str]:
    attrs = [
        f'id="{html.escape(instance.group_id)}"',
        f'transform="{instance.transform}"',
    ]
    # The per-designator overrides name the board's own components; a board
    # copy's take the view's paint.
    color, width = (
        (None, paint.line_width_mm)
        if instance.copy
        else paint.components.get(instance.designator, (None, paint.line_width_mm))
    )
    if color is not None:
        attrs.append(f'stroke="{html.escape(color)}"')
    if include_metadata:
        attrs.extend(_component_metadata_attrs(context, instance.component_index))
        if instance.copy:
            attrs.append(f'data-copy="{html.escape(instance.copy)}"')
            if instance.designator:
                attrs.append(f'data-component="{html.escape(instance.designator)}"')
        if instance.model_hash:
            attrs.append(
                f'data-assembly-model-hash="{html.escape(instance.model_hash)}"'
            )
        attrs.append(f'data-assembly-source="{instance.source}"')
        attrs.append(f'data-assembly-available-modes="{instance.mode}"')
    if instance.mode == "detail":
        width *= _DETAIL_WIDTH_RATIO
    symbol = f"{symbol_ids[instance.symbol_key]}-{instance.mode}"
    return [
        f"<g {' '.join(attrs)}>",
        f'<g data-assembly-mode="{instance.mode}" '
        f'stroke-width="{context.fmt(max(width, 0.001))}">'
        f'<use href="#{symbol}"/></g>',
        "</g>",
    ]


def _component_metadata_attrs(context: SvgFrame, index: int | None) -> list[str]:
    if index is None or not 0 <= index < context.component_count:
        return []
    attrs = [f'data-component-index="{index}"']
    designator = context.component_designator_by_index.get(index)
    if designator:
        attrs.append(f'data-component="{html.escape(designator)}"')
        uid = context.component_uid_by_index.get(index, "")
        if uid:
            attrs.append(f'data-component-uid="{html.escape(uid)}"')
    return attrs


def _c0_path_elements(
    fmt: Callable[[float], str],
    paths: Iterable[AssemblyProjectedPath],
) -> list[str]:
    chunks = [
        sub
        for path in paths
        if (sub := svg_subpath_from_c0_path(path.points, path.segs, fmt=fmt))
    ]
    return [f'<path d="{"".join(chunks)}"/>'] if chunks else []


def _linework_elements(
    context: SvgFrame,
    segments: Iterable[Segment],
    arcs: Iterable[AssemblyProjectedArc],
    paths: Iterable[AssemblyProjectedPath] = (),
) -> list[str]:
    """Local Y-up linework as SVG Y-down elements."""
    fmt = context.fmt
    path_list = tuple(paths)
    if path_list:
        return _c0_path_elements(fmt, path_list)
    lines = [
        f'<line x1="{fmt(x1)}" y1="{fmt(-y1)}" x2="{fmt(x2)}" y2="{fmt(-y2)}"/>'
        for (x1, y1), (x2, y2) in segments
    ]
    for arc in arcs:
        radius = max(float(arc.radius), 0.0)
        if radius <= 0.0:
            continue
        if arc.full_circle:
            lines.append(
                f'<circle cx="{fmt(arc.center[0])}" cy="{fmt(-arc.center[1])}" '
                f'r="{fmt(radius)}"/>'
            )
            continue
        large = "1" if float(arc.extent_rad) > math.pi else "0"
        sweep = "0" if arc.ccw else "1"
        lines.append(
            f'<path d="M {fmt(arc.start[0])} {fmt(-arc.start[1])} '
            f"A {fmt(radius)} {fmt(radius)} 0 {large} {sweep} "
            f'{fmt(arc.end[0])} {fmt(-arc.end[1])}"/>'
        )
    return lines


__all__ = [
    "AssemblyBodies",
    "AssemblyInstance",
    "AssemblyOverlayPaint",
    "CopyExtrusion",
    "StepBody",
    "assembly_overlay_svg",
    "collect_assembly_bodies",
    "extruded_instances",
    "step_instance",
]
