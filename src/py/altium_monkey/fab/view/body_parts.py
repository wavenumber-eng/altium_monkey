"""A Fab view's 3D bodies and the embedded models they draw (contract
2.16), read from a board's ComponentBody records as they save them.

``BodyReader`` reads one board document's bodies once: each component's (by
its ordinal, in record order) and the free ones, each with its notes the
first time it is read, and the models its bodies draw.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

from msgspec import UNSET

from altium_monkey.altium_record_pcb__component_body import AltiumPcbComponentBody
from altium_monkey.altium_record_types import PCB_UNLINKED_INDEX
from altium_monkey.fab.view.component_bodies import (
    PcbEmbeddedModel,
    body_model,
    embedded_step_models,
)
from altium_monkey.fab.view.normalize import round_nm
from altium_monkey.fab.view.units import pcb_internal_to_nm
from altium_monkey.fab_view_contracts.generated import (
    FabBody,
    FabBodyKind,
    FabBodyPose,
    FabBodyProjection,
    FabModel,
)
from altium_monkey.geom.generated import Coordinate2D, GeomPlanarRegion

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_pcbdoc_model_storage import PcbDocModelStorage
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab.view.pcb_fab_view import ComponentOccurrence

ITEM_NOT_STATED = "item_not_stated"

# A body's kind by its MODEL.MODELTYPE.
_BODY_KINDS: dict[int, FabBodyKind] = {
    0: "extruded",
    1: "generic",
    2: "cylinder",
    3: "sphere",
}
# A body's projection by its BODYPROJECTION.
_BODY_PROJECTIONS: dict[int, FabBodyProjection] = {
    0: "top",
    1: "bottom",
    2: "both",
    3: "none",
}
MODEL_NOT_EMBEDDED = "component_body_model_not_embedded"


def _millidegrees(value: object) -> int:
    angle = float(cast("float", value or 0.0))
    return round_nm(angle * 1000.0) if math.isfinite(angle) else 0


def _body_pose(
    body: object, component_side: object, component_rotation: float
) -> FabBodyPose:
    """A body's pose as Altium saves it: MODEL.2D.X and Y, the 2D
    rotation, the X, Y and Z turns, MODEL.3D.DZ, and the side it is mounted
    on, its component's (a body moves with its component; its own board
    side is its BODYPROJECTION, as Altium saves it); and its resolved Z
    turn (``_resolved_rotation_z``)."""

    side = "bottom" if component_side == "bottom" else "top"
    return FabBodyPose(
        origin=Coordinate2D(
            x=pcb_internal_to_nm(getattr(body, "model_2d_x", 0)),
            y=pcb_internal_to_nm(getattr(body, "model_2d_y", 0)),
        ),
        rotation=_millidegrees(getattr(body, "model_2d_rotation", 0.0)),
        rotation_x=_millidegrees(getattr(body, "model_3d_rotx", 0.0)),
        rotation_y=_millidegrees(getattr(body, "model_3d_roty", 0.0)),
        rotation_z=_millidegrees(getattr(body, "model_3d_rotz", 0.0)),
        dz=pcb_internal_to_nm(getattr(body, "model_3d_dz", 0)),
        side=side,
        resolved_rotation_z=_resolved_rotation_z(body, side, component_rotation),
    )


def _rotation_degrees(item: ComponentOccurrence) -> float:
    """The component record's rotation in degrees, 0 when none is read."""

    return _saved_float(getattr(item.source_object, "rotation", None), 0.0)


def _saved_text(value: object) -> str:
    return "" if value is None else str(value).strip().strip("\x00")


def _saved_float(value: object, default: float) -> float:
    text = _saved_text(value)
    try:
        return float(text) if text else default
    except ValueError:
        return default


def _saved_int(value: object) -> int | None:
    text = _saved_text(value)
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if math.isfinite(number) else None


def _resolved_rotation_z(body: object, side: str, component_rotation: float) -> int:
    """A body's turn about Z in its own frame as it is drawn, in
    (-180, 180] degrees (contract 2.16): the saved ROTZ plus the component's
    rotation for a body drawn from the bottom, less it for one drawn from
    the top, and 0 when ROTZ is not saved. A body is drawn from the bottom
    when its BODYPROJECTION is 1, from the top when it is 0, and else from
    its component's side: the body's own side decides, as Altium's STEP
    export places it. Rust's
    ``bodies::resolved_rotation_z`` is its twin."""

    saved = getattr(body, "properties", None) or {}
    rotz = saved.get("MODEL.3D.ROTZ")
    if not _saved_text(rotz):
        return 0
    projection = _saved_int(saved.get("BODYPROJECTION"))
    bottom = projection == 1 if projection in (0, 1) else side == "bottom"
    angle = _saved_float(rotz, 0.0)
    angle = angle + component_rotation if bottom else angle - component_rotation
    return _millidegrees(_canonical_degrees(angle))


def _canonical_degrees(value: float) -> float:
    """An angle in (-180, 180] degrees."""

    angle = math.fmod(float(value), 360.0)
    if angle <= -180.0:
        angle += 360.0
    elif angle > 180.0:
        angle -= 360.0
    if math.isclose(angle, -180.0, abs_tol=1e-9):
        angle = 180.0
    return angle


# Altium's default 3D body colour and opacity (BODYCOLOR3D, BODYOPACITY3D).
_BODY_COLOUR = 0x808080
_BODY_OPACITY = 1.0


def _appearance(body: object) -> tuple[str, float, bool]:
    """A body's 3D colour (``#rrggbb`` from its ``$00BBGGRR``), opacity
    (clamped to 0 to 1, the default where it is not finite) and whether the
    colour overrides a generic body's model."""

    value = getattr(body, "body_color_3d", _BODY_COLOUR)
    colour = (
        int(value)
        if isinstance(value, int) and 0 <= value <= 0xFFFFFFFF
        else _BODY_COLOUR
    )
    red, green, blue = colour & 0xFF, (colour >> 8) & 0xFF, (colour >> 16) & 0xFF
    opacity = float(getattr(body, "body_opacity_3d", _BODY_OPACITY))
    opacity = min(max(opacity, 0.0), 1.0) if math.isfinite(opacity) else _BODY_OPACITY
    override = bool(getattr(body, "body_override_color", False))
    return f"#{red:02x}{green:02x}{blue:02x}", opacity, override


def _sized(body: object, kind: str) -> dict[str, float]:
    """A cylinder's radius and height, a sphere's radius, as saved
    (MODEL.CYLINDER.RADIUS and HEIGHT, MODEL.SPHERE.RADIUS); a negative one
    is not stated."""

    found: dict[str, float] = {}
    if kind == "cylinder":
        radius = pcb_internal_to_nm(getattr(body, "model_cylinder_radius", 0))
        height = pcb_internal_to_nm(getattr(body, "model_cylinder_height", 0))
        if height >= 0:
            found["height"] = height
    else:
        radius = pcb_internal_to_nm(getattr(body, "model_sphere_radius", 0))
    if radius >= 0:
        found["radius"] = radius
    return found


@dataclass(frozen=True, slots=True)
class BodyNote:
    """A component body's diagnostic: its record index, code, severity and
    message."""

    index: int
    code: str
    severity: Literal["error", "warning", "info"]
    message: str


@dataclass
class BodyReader:
    """One board document's 3D bodies: each component's, read once by its
    ordinal, and the free ones, with the embedded models they draw."""

    document: AltiumPcbDoc
    _models: tuple[PcbEmbeddedModel, ...] | None = None
    _used: dict[int, PcbEmbeddedModel] = field(default_factory=dict)
    _components: dict[int, list[FabBody]] = field(default_factory=dict)

    def component(
        self, item: ComponentOccurrence
    ) -> tuple[list[FabBody], list[BodyNote]]:
        """The component's bodies in record order, each as its record saves
        it, mounted on its component's side and turning with its
        component; their notes the first time they are read."""

        found = self._components.get(item.ordinal)
        if found is not None:
            return found, []
        notes: list[BodyNote] = []
        bodies: list[FabBody] = []
        rotation = _rotation_degrees(item)
        for index, body in enumerate(self.document.component_bodies):
            if body.component_index != item.ordinal:
                continue
            stated = self._body(
                index, body, item.side, rotation, notes, f"component.{item.ordinal}"
            )
            if stated is not None:
                bodies.append(stated)
        self._components[item.ordinal] = bodies
        return bodies, notes

    def free(self) -> tuple[list[FabBody], list[BodyNote]]:
        """The board's free bodies (contract 2.16): its ComponentBody
        records no component owns, in record order, each mounted on the side
        its BODYPROJECTION names (the top where it names neither) and turning
        with no component. Rust's ``Bodies::free_bodies`` is its twin."""

        notes: list[BodyNote] = []
        bodies: list[FabBody] = []
        for index, body in enumerate(self.document.component_bodies):
            if body.component_index not in (None, PCB_UNLINKED_INDEX):
                continue
            projection = _saved_int((body.properties or {}).get("BODYPROJECTION"))
            side = "bottom" if projection == 1 else "top"
            stated = self._body(index, body, side, 0.0, notes, None)
            if stated is not None:
                bodies.append(stated)
        return bodies, notes

    def models(self) -> list[FabModel]:
        """The embedded models the bodies read so far draw, in entry order."""

        return [
            FabModel(
                id=f"model.{model.index}",
                name=model.name,
                checksum=model.checksum,
                sha256=model.sha256,
            )
            for _, model in sorted(self._used.items())
        ]

    def _step_models(self) -> tuple[PcbEmbeddedModel, ...]:
        if self._models is None:
            self._models = embedded_step_models(self.document)
        return self._models

    def _body(
        self,
        index: int,
        body: AltiumPcbComponentBody,
        side: object,
        rotation: float,
        notes: list[BodyNote],
        component: str | None,
    ) -> FabBody | None:
        """One ComponentBody record as it saves it, mounted on ``side`` and
        turning with ``rotation`` (``_body_pose``), a generic body with the
        embedded model of its board it draws; None, with an error, for a kind
        the contract does not name."""

        kind = _BODY_KINDS.get(int(body.model_type))
        if kind is None:
            notes.append(
                BodyNote(
                    index,
                    ITEM_NOT_STATED,
                    "error",
                    f"Component body {index}: its MODEL.MODELTYPE "
                    f"{body.model_type} is no body kind the contract names.",
                )
            )
            return None
        colour, opacity, override = _appearance(body)
        fields: dict[str, object] = {
            "id": f"body.{index}",
            "kind": kind,
            "pose": _body_pose(body, side, rotation),
            "colour": colour,
            "opacity": opacity,
            "override_colour": override,
        }
        if component is not None:
            fields["component"] = component
        projection = _BODY_PROJECTIONS.get(int(body.body_projection))
        if projection is not None:
            fields["projection"] = projection
        if kind == "generic":
            fields.update(self._model(index, body, notes))
        fields.update(_outline_and_heights(body, index, kind, notes))
        if kind in ("cylinder", "sphere"):
            fields.update(_sized(body, kind))
        return FabBody(**fields)  # type: ignore[arg-type]

    def _model(
        self, index: int, body: AltiumPcbComponentBody, notes: list[BodyNote]
    ) -> dict[str, object]:
        model = body_model(body, self._step_models())
        if model is not None:
            self._used.setdefault(model.index, model)
            return {"model": f"model.{model.index}"}
        notes.append(
            BodyNote(
                index,
                MODEL_NOT_EMBEDDED,
                "info",
                f"Component body {index} names no embedded STEP "
                "model the board holds; it states no model.",
            )
        )
        name = _saved_text((body.properties or {}).get("MODEL.NAME"))
        return {"model_name": name} if name else {}


def _outline_and_heights(
    body: object, index: int, kind: str, notes: list[BodyNote]
) -> dict[str, object]:
    """A body's bottom and top heights above its face (STANDOFFHEIGHT,
    OVERALLHEIGHT, as Altium saves them), its layer and its outline on the
    board, for every kind. An extrusion's outline that does not read is an
    error; another kind that saves fewer than three outline points, or one
    that does not read, states none, as it draws without it. Rust's
    ``Bodies::outline_and_heights`` is its twin."""

    found: dict[str, object] = {
        "min_z": pcb_internal_to_nm(getattr(body, "standoff_height", 0)),
        "max_z": pcb_internal_to_nm(getattr(body, "overall_height", 0)),
    }
    try:
        found["layer_key"] = body.layer_ref().token  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    if kind != "extruded" and len(list(getattr(body, "outline", None) or ())) < 3:
        return found
    try:
        found["outline"] = _body_outline(body)
    except ValueError as exc:
        if kind == "extruded":
            notes.append(
                BodyNote(
                    index,
                    ITEM_NOT_STATED,
                    "error",
                    f"Component body {index}: its outline is not stated: {exc}",
                )
            )
    return found


def _body_outline(body: object) -> GeomPlanarRegion:
    from altium_monkey.fab.view.pcb_fab_view import (
        _ARC_INGRESS_ERROR_NM,
        _line_hole_rings,
        _shape_region_outline_ring,
    )

    holes = _line_hole_rings(getattr(body, "holes"))
    outer = _shape_region_outline_ring(
        getattr(body, "outline"), arc_ingress_error_nm=_ARC_INGRESS_ERROR_NM
    )
    return (
        GeomPlanarRegion(outer=outer, holes=holes)
        if holes
        else GeomPlanarRegion(outer=outer)
    )


@dataclass(frozen=True, slots=True)
class BodiesPart:
    """The view's bodies (each component's in component order, the free
    ones, then each copy's, named by the copy), the models the board's own
    draw, and the bodies' notes."""

    bodies: tuple[FabBody, ...]
    models: tuple[FabModel, ...]
    notes: tuple[BodyNote, ...]


def bodies_part(view: FabView) -> BodiesPart:
    """Every 3D body the view's board and its copies (``flatten``) place."""

    import msgspec

    from altium_monkey.fab.view.embedded_boards import (
        child_board_view,
    )

    draw = view._draw
    reader = BodyReader(draw._pcbdoc)
    bodies: list[FabBody] = []
    notes: list[BodyNote] = []
    for item in draw._component_occurrences().items:
        found, noted = reader.component(item)
        bodies.extend(found)
        notes.extend(noted)
    found, noted = reader.free()
    bodies.extend(found)
    notes.extend(noted)
    children: dict[object, BodyReader] = {}
    for occurrence, _ in view._copies():
        child = child_board_view(draw, occurrence)
        if child is None:
            continue
        child_reader = children.setdefault(
            occurrence.child_path, BodyReader(child._pcbdoc)
        )
        for item in child._component_occurrences().items:
            for body in child_reader.component(item)[0]:
                component = body.component
                bodies.append(
                    msgspec.structs.replace(
                        body,
                        id=f"{occurrence.id}/{body.id}",
                        copy=occurrence.id,
                        component=(
                            f"{occurrence.id}/{component}"
                            if isinstance(component, str)
                            else UNSET
                        ),
                    )
                )
    return BodiesPart(tuple(bodies), tuple(reader.models()), tuple(notes))


def model_bytes(view: FabView, model: str) -> bytes:
    """The decompressed STEP bytes of one embedded model of the view's
    board (``model.<index>``), from the board's model storage, which the
    view reads once (``model_storage``); raises ValueError for a model the
    board does not hold."""

    index_text = model.removeprefix("model.")
    if index_text == model or not index_text.isdigit():
        raise ValueError(f"{model!r} names no embedded model")
    storage = view._part("model_storage", model_storage)
    return storage.embedded_model_payload(int(index_text))


def model_storage(view: FabView) -> PcbDocModelStorage:
    """The embedded models of the view's board file, read from its model
    storages alone; raises ValueError for a board read from no file."""

    from altium_monkey.altium_pcbdoc_model_storage import PcbDocModelStorage

    path = view._draw._pcbdoc.filepath
    if path is None:
        raise ValueError("the board was read from no file: it holds no models")
    return PcbDocModelStorage.from_bytes(path.read_bytes())


__all__ = [
    "MODEL_NOT_EMBEDDED",
    "BodiesPart",
    "BodyNote",
    "BodyReader",
    "bodies_part",
    "model_bytes",
    "model_storage",
]
