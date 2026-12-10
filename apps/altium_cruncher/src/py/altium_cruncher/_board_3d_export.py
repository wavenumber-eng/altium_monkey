"""Pure-Python whole-board STEP and GLB exporters built on FabView and wn-geometer."""

from __future__ import annotations

import fnmatch
import math
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeGuard, TypeVar

import geometer
import msgspec
from geometer import micro_step
from geometer.micro_step import (
    RgbColor,
    StepAnnulus,
    StepBody,
    StepDisk,
    StepRing,
    StepSchema,
    StepShape2D,
    parse_hex_color,
)

from altium_monkey.fab._physical_geom import (
    geom_area_to_step_shape,
    nm_f,
    shape_bbox,
)
from altium_monkey.fab.model_bytes import PcbFabModelBytesError, fab_model_bytes
from altium_monkey.fab.physical_board import (
    BoardArtwork,
    PanelFilter,
    PhysicalBoard,
    PhysicalMaterialKind,
    PhysicalSide,
    physical_board,
    physical_board_surfaces,
    transform_step_shape,
)
from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab.virtual._visibility import (
    ComponentVisibilityPolicy,
    is_component_fitted_for_assembly,
)
from altium_monkey.fab_view_contracts import generated as fv

Matrix4 = list[float]
_IDENTITY: Matrix4 = [
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
]


_T = TypeVar("_T")


def _is_set(value: _T | msgspec.UnsetType | None) -> TypeGuard[_T]:
    return value is not None and value is not msgspec.UNSET


@dataclass(frozen=True, slots=True)
class Board3DExportOptions:
    artwork: BoardArtwork = field(default_factory=BoardArtwork)
    component_models: bool = True
    exclude_component_models: tuple[str, ...] = ()
    board_models: bool = True
    step_schema: StepSchema = "ap242"
    compression: Literal["plain", "draco"] = "plain"
    surface_mode: Literal["texture", "geometry"] = "texture"
    texture_pixels_per_mm: float = 40.0
    texture_max_size: int = 4096
    metadata: Literal["minimal", "component"] = "component"
    html_viewer: bool = False


def _matches_any_glob(designator: str, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    upper = designator.upper()
    return any(fnmatch.fnmatchcase(upper, pat.upper()) for pat in patterns)


@dataclass(slots=True)
class BoardExportOutcome:
    output_path: Path
    byte_size: int
    occurrence_count: int
    unique_model_count: int
    warnings: list[str]
    html_path: Path | None = None


@dataclass(slots=True)
class _ModelDef:
    kind: Literal["step", "extrusion", "cylinder", "sphere"]
    step_bytes: bytes = b""
    extrusion_body: StepBody | None = None
    radius_mm: float = 0.0
    height_mm: float = 0.0
    color: RgbColor = (0.5, 0.5, 0.5)
    opacity: float = 1.0


@dataclass(slots=True)
class _ModelOcc:
    definition: str
    name: str
    group: str | None
    transform: Matrix4
    color: RgbColor | None
    opacity: float | None
    extras: dict[str, Any]


@dataclass(slots=True)
class _ModelScene:
    definitions: dict[str, _ModelDef] = field(default_factory=dict)
    occurrences: list[_ModelOcc] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _mat_mul(a: Matrix4, b: Matrix4) -> Matrix4:
    return [
        sum(a[(i // 4) * 4 + k] * b[k * 4 + (i % 4)] for k in range(4))
        for i in range(16)
    ]


def _mat_offset(x: float, y: float, z: float) -> Matrix4:
    m = list(_IDENTITY)
    m[3] = x
    m[7] = y
    m[11] = z
    return m


def _mat_turn(axis: int, millidegrees: float) -> Matrix4:
    rad = math.radians(millidegrees / 1000.0)
    s, c = math.sin(rad), math.cos(rad)
    u = (axis + 1) % 3
    v = (axis + 2) % 3
    m = list(_IDENTITY)
    m[4 * u + u] = c
    m[4 * v + v] = c
    m[4 * u + v] = -s
    m[4 * v + u] = s
    return m


def _body_is_bottom(body: fv.FabBody) -> bool:
    proj = body.projection if _is_set(body.projection) else None
    if proj == "top":
        return False
    if proj == "bottom":
        return True
    return body.pose.side == "bottom"


def _solid_pose(body: fv.FabBody, origin: tuple[float, float], lower: bool) -> Matrix4:
    pose = body.pose
    analytic = body.kind in ("cylinder", "sphere")
    extruded = body.kind == "extruded"
    x, y = (0.0, 0.0) if extruded else (nm_f(pose.origin.x) - origin[0], nm_f(pose.origin.y) - origin[1])
    m = _mat_offset(x, y, 0.0)
    if lower and body.kind == "generic":
        m = _mat_mul(m, _mat_turn(0, 180_000.0))
    if not extruded:
        m = _mat_mul(m, _mat_turn(2, float(pose.rotation)))
    sign = -1.0 if (lower and analytic) else 1.0
    for step_m in (
        _mat_offset(0.0, 0.0, sign * nm_f(pose.dz)),
        _mat_turn(2, sign * float(pose.rotation_z)),
        _mat_turn(1, sign * float(pose.rotation_y)),
        _mat_turn(0, float(pose.rotation_x)),
    ):
        m = _mat_mul(m, step_m)
    if body.kind == "cylinder" and _is_set(body.height) and body.height is not None:
        if (body.height < 0) != lower:
            m = _mat_mul(m, _mat_turn(0, 180_000.0))
    return m


def _board_frame(source: fv.FabBoard, parent: fv.FabBoard, repeat: fv.FabRepeat) -> Matrix4:
    t = repeat.placement
    ox, oy = nm_f(source.origin.x), nm_f(source.origin.y)
    tx = t.a * ox + t.c * oy + nm_f(t.tx) - nm_f(parent.origin.x)
    ty = t.b * ox + t.d * oy + nm_f(t.ty) - nm_f(parent.origin.y)
    det = t.a * t.d - t.b * t.c
    z_sign = -1.0 if det < 0.0 else 1.0
    return [
        t.a, t.c, 0.0, tx,
        t.b, t.d, 0.0, ty,
        0.0, 0.0, z_sign, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def _prefixed(path: str, item_id: str) -> str:
    return f"{path}/{item_id}" if path else item_id


def _build_extras(
    *,
    occurrence: str,
    comp: fv.FabComponent | None,
    body: fv.FabBody,
    mounted_bottom: bool,
    metadata: Literal["minimal", "component"],
) -> dict[str, Any]:
    if metadata == "minimal" or comp is None:
        return {"occurrence": occurrence}
    info: dict[str, Any] = {
        "occurrence": occurrence,
        "kind": "component",
        "designator": comp.designator,
        "side": "bottom" if mounted_bottom else "top",
    }
    if _is_set(comp.footprint) and comp.footprint:
        info["footprint"] = comp.footprint
    if _is_set(comp.comment) and comp.comment:
        info["comment"] = comp.comment
    if _is_set(comp.description) and comp.description:
        info["description"] = comp.description
    if _is_set(body.model_name) and body.model_name:
        info["model_name"] = body.model_name
    return info


class _SceneBuilder:
    def __init__(
        self,
        view: FabView,
        board: PhysicalBoard,
        stem: str,
        options: Board3DExportOptions,
    ) -> None:
        self.view = view
        self.board = board
        self.stem = stem
        self.options = options
        self.policy = ComponentVisibilityPolicy()
        self._top_components: dict[str, fv.FabComponent] = {
            c.id: c for c in self.view.components()
        }
        self._models_cache: dict[str, dict[str, fv.FabModel]] = {}
        self._step_def_ids: dict[str, str] = {}
        self._used_def_ids: set[str] = {"pcb", "board"}
        self.used_names: set[str] = set()
        self.scene = _ModelScene()

    def _step_def_id(self, sha256: str, raw_label: str) -> str:
        existing = self._step_def_ids.get(sha256)
        if existing is not None:
            return existing
        tail = raw_label.replace("\\", "/").rsplit("/", 1)[-1].strip()
        stem = Path(tail).stem.strip() if tail else ""
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_")
        base = cleaned if cleaned and cleaned.lower() not in {"pcb", "board"} else "part"
        cand = base
        idx = 2
        while cand in self._used_def_ids:
            cand = f"{base}_{idx}"
            idx += 1
        self._used_def_ids.add(cand)
        self._step_def_ids[sha256] = cand
        return cand

    def _unique_name(self, label: str, item_id: str) -> str:
        base = f"{self.stem}__{label}"
        if base not in self.used_names:
            self.used_names.add(base)
            return base
        suffix = f"{base}__{item_id}"
        candidate = suffix
        idx = 2
        while candidate in self.used_names:
            candidate = f"{suffix}_{idx}"
            idx += 1
        self.used_names.add(candidate)
        return candidate

    def build(self) -> _ModelScene:
        if not self.options.component_models and not self.options.board_models:
            return self.scene
        ancestors: set[str] = {self.view.board().step}
        self._walk(self.view, "", list(_IDENTITY), ancestors)
        return self.scene

    def _walk(
        self,
        source: FabView,
        path: str,
        frame: Matrix4,
        ancestors: set[str],
    ) -> None:
        self._step(source, path, frame)
        for repeat in source.repeats():
            child_path = _prefixed(path, repeat.id)
            if repeat.step in ancestors:
                self.scene.warnings.append(f"{child_path}: circular panel reference to {repeat.step}")
                continue
            ancestors.add(repeat.step)
            try:
                child = self.view.child(repeat.step)
                if child is None:
                    self.scene.warnings.append(f"{child_path}: missing child board {repeat.step}")
                else:
                    child_frame = _mat_mul(frame, _board_frame(child.board(), source.board(), repeat))
                    self._walk(child, child_path, child_frame, ancestors)
            except Exception as exc:  # noqa: BLE001
                self.scene.warnings.append(f"{child_path}: {exc}")
            finally:
                ancestors.discard(repeat.step)

    def _step(self, source: FabView, path: str, frame: Matrix4) -> None:
        owned: dict[str, list[fv.FabBody]] = {}
        free: list[fv.FabBody] = []
        for body in source.bodies():
            if _is_set(body.copy) and body.copy is not None:
                continue
            if _is_set(body.component) and body.component:
                owned.setdefault(body.component, []).append(body)
            else:
                free.append(body)

        if self.options.component_models:
            for comp in source.components():
                if _is_set(comp.copy) and comp.copy is not None:
                    continue
                bodies = owned.pop(comp.id, None)
                if not bodies:
                    continue
                full_id = _prefixed(path, comp.id)
                fitted = self._top_components.get(full_id, comp) if path else comp
                if not is_component_fitted_for_assembly(fitted, self.view, self.policy):
                    continue
                label = fitted.designator if fitted.designator else full_id
                if _matches_any_glob(label, self.options.exclude_component_models):
                    continue
                name = self._unique_name(label, full_id)
                for body in bodies:
                    if len(bodies) > 1:
                        occ_name, group = f"{name}__{body.id}", name
                    else:
                        occ_name, group = name, None
                    self._add_body(source, frame, comp, body, occ_name, group)
            for owner, remaining in owned.items():
                for body in remaining:
                    self.scene.warnings.append(f"{_prefixed(path, body.id)}: missing component {owner}")

        if self.options.board_models:
            for body in free:
                full_id = _prefixed(path, body.id)
                name = self._unique_name(full_id, full_id)
                self._add_body(source, frame, None, body, name, None)

    def _add_body(
        self,
        source: FabView,
        frame: Matrix4,
        comp: fv.FabComponent | None,
        body: fv.FabBody,
        name: str,
        group: str | None,
    ) -> None:
        origin = (nm_f(source.board().origin.x), nm_f(source.board().origin.y))
        local_bottom = _body_is_bottom(body)
        color = parse_hex_color(body.colour if _is_set(body.colour) else None, (0.5, 0.5, 0.5))
        try:
            def_id, shape_anchor = self._definition(source, comp, body, origin, local_bottom, color)
            transform = _mat_mul(frame, _solid_pose(body, origin, local_bottom))
            if comp is not None:
                ax = nm_f(comp.placement.tx) - origin[0]
                ay = nm_f(comp.placement.ty) - origin[1]
            elif shape_anchor is not None:
                ax, ay = shape_anchor
            else:
                ax = nm_f(body.pose.origin.x) - origin[0]
                ay = nm_f(body.pose.origin.y) - origin[1]
            wx = frame[0] * ax + frame[1] * ay + frame[3]
            wy = frame[4] * ax + frame[5] * ay + frame[7]
            mounted_bottom = local_bottom != (frame[10] < 0.0)
            placement_layer = (
                comp.placement_layer
                if comp is not None and _is_set(comp.placement_layer)
                else None
            )
            if placement_layer and placement_layer not in ("TOP", "BOTTOM"):
                dz = self.board.layer_z_mm(placement_layer, mounted_bottom)
            else:
                dz = self.board.mounting_z_mm((wx, wy), mounted_bottom)
            transform[11] += dz
        except Exception as exc:  # noqa: BLE001
            self.scene.warnings.append(f"{name} ({body.id}): {exc}")
            return

        vendor = body.kind == "generic"
        override_c = bool(body.override_colour) if _is_set(body.override_colour) else False
        opacity = float(body.opacity) if _is_set(body.opacity) else 1.0
        self.scene.occurrences.append(
            _ModelOcc(
                definition=def_id,
                name=name,
                group=group,
                transform=transform,
                color=color if (vendor and override_c) else None,
                opacity=opacity if (vendor and (override_c or opacity < 1.0)) else None,
                extras=_build_extras(
                    occurrence=name,
                    comp=comp,
                    body=body,
                    mounted_bottom=mounted_bottom,
                    metadata=self.options.metadata,
                ),
            )
        )

    def _definition(
        self,
        source: FabView,
        comp: fv.FabComponent | None,
        body: fv.FabBody,
        origin: tuple[float, float],
        lower: bool,
        color: RgbColor,
    ) -> tuple[str, tuple[float, float] | None]:
        if body.kind == "generic":
            model_id = body.model if _is_set(body.model) else None
            step_key = source.board().step
            by_id = self._models_cache.get(step_key)
            if by_id is None:
                by_id = {m.id: m for m in source.models()}
                self._models_cache[step_key] = by_id
            model = by_id.get(model_id) if model_id is not None else None
            if model is None:
                label = body.model_name if _is_set(body.model_name) and body.model_name else "this body"
                raise ValueError(f"no stored STEP model for {label}")
            raw_label = (
                body.model_name
                if _is_set(body.model_name) and body.model_name
                else (comp.designator if comp is not None and comp.designator else "part")
            )
            def_id = self._step_def_id(model.sha256, str(raw_label))
            if def_id not in self.scene.definitions:
                try:
                    payload = fab_model_bytes(self.view, source.board().step, model.id)
                except PcbFabModelBytesError as exc:
                    raise ValueError(str(exc)) from exc
                self.scene.definitions[def_id] = _ModelDef(kind="step", step_bytes=payload)
            return (def_id, None)

        step_name = source.board().step
        def_id = f"{step_name}/{body.id}"
        opacity = float(body.opacity) if _is_set(body.opacity) else 1.0
        if body.kind == "sphere":
            r = nm_f(body.radius) if _is_set(body.radius) and body.radius and body.radius > 0 else 0.0
            if r <= 0.0:
                raise ValueError("missing or zero radius")
            self.scene.definitions.setdefault(
                def_id, _ModelDef(kind="sphere", radius_mm=r, color=color, opacity=opacity)
            )
            return (def_id, None)
        if body.kind == "cylinder":
            r = nm_f(body.radius) if _is_set(body.radius) and body.radius and body.radius > 0 else 0.0
            h = nm_f(body.height) if _is_set(body.height) and body.height else 0.0
            if r <= 0.0 or h == 0.0:
                raise ValueError("missing or zero cylinder dimensions")
            self.scene.definitions.setdefault(
                def_id,
                _ModelDef(kind="cylinder", radius_mm=r, height_mm=abs(h), color=color, opacity=opacity),
            )
            return (def_id, None)
        # Extruded body
        if not _is_set(body.outline) or body.outline is None:
            raise ValueError("extruded body has no outline")
        shape = geom_area_to_step_shape(body.outline, None, origin)
        if shape is None:
            raise ValueError("invalid extruded body outline")
        min_z = nm_f(body.min_z) if _is_set(body.min_z) and body.min_z is not None else 0.0
        max_z = nm_f(body.max_z) if _is_set(body.max_z) and body.max_z is not None else 0.0
        if lower:
            z0, z1 = -max_z, -min_z
        else:
            z0, z1 = min_z, max_z
        if z1 <= z0 + 1e-9:
            raise ValueError("extruded body has zero thickness")
        x0, y0, x1, y1 = shape_bbox(shape)
        body_step = StepBody(
            name=body.id,
            color_rgb=color,
            opacity=opacity,
            z0_mm=z0,
            z1_mm=z1,
            shapes=(shape,),
        )
        self.scene.definitions.setdefault(
            def_id, _ModelDef(kind="extrusion", extrusion_body=body_step, color=color, opacity=opacity)
        )
        return (def_id, (0.5 * (x0 + x1), 0.5 * (y0 + y1)))


def _ring_to_json(ring: StepRing) -> dict[str, Any]:
    out: dict[str, Any] = {"points": [[p[0], p[1]] for p in ring.points]}
    if any(seg is not None for seg in ring.segs):
        out["segs"] = [
            None
            if seg is None
            else {"center": [seg.center[0], seg.center[1]], "clockwise": seg.clockwise}
            for seg in ring.segs
        ]
    return out


def _shape_to_json(shape: StepShape2D) -> dict[str, Any]:
    if isinstance(shape, StepDisk):
        return {"disk": {"cx": shape.cx, "cy": shape.cy, "radius": shape.radius}}
    if isinstance(shape, StepAnnulus):
        return {
            "annulus": {
                "cx": shape.cx,
                "cy": shape.cy,
                "outer_radius": shape.outer_radius,
                "inner_radius": shape.inner_radius,
            }
        }
    out: dict[str, Any] = {"outer": _ring_to_json(shape.outer)}
    if shape.holes:
        out["holes"] = [_ring_to_json(h) for h in shape.holes]
    return out


def _stage_step_file(tmp: Path, filename: str, data: bytes) -> str:
    path = tmp / filename
    path.write_bytes(data)
    return path.name


@dataclass(slots=True)
class _ChildBoardDef:
    id: str
    name: str
    board: PhysicalBoard
    edge_rgb: RgbColor


@dataclass(slots=True)
class _ChildBoardInstance:
    def_id: str
    name: str
    transform: Matrix4


@dataclass(slots=True)
class _PanelBoardPlan:
    panel_board: PhysicalBoard
    child_defs: list[_ChildBoardDef]
    child_instances: list[_ChildBoardInstance]
    warnings: list[str]


def _sanitize_step_id(step: str) -> str:
    return "pcb_child_" + re.sub(r"[^A-Za-z0-9_]", "_", step)


def _child_board_frame(
    child: fv.FabBoard,
    parent: fv.FabBoard,
    repeat: fv.FabRepeat,
    child_z_bounds: tuple[float, float],
) -> tuple[Matrix4, tuple[float, float, float, float, float, float]]:
    t = repeat.placement
    ox, oy = nm_f(child.origin.x), nm_f(child.origin.y)
    tx = t.a * ox + t.c * oy + nm_f(t.tx) - nm_f(parent.origin.x)
    ty = t.b * ox + t.d * oy + nm_f(t.ty) - nm_f(parent.origin.y)
    det = t.a * t.d - t.b * t.c
    if det < 0.0:
        z_sign, tz = -1.0, child_z_bounds[0] + child_z_bounds[1]
    else:
        z_sign, tz = 1.0, 0.0
    mat = [
        t.a, t.c, 0.0, tx,
        t.b, t.d, 0.0, ty,
        0.0, 0.0, z_sign, tz,
        0.0, 0.0, 0.0, 1.0,
    ]
    return mat, (t.a, t.c, tx, t.b, t.d, ty)


def _panel_view_diagnostics(view: FabView) -> list[str]:
    """Surface panel-level FabView diagnostics (e.g. missing child board or nested panel)."""
    out: list[str] = []
    for diag in view.diagnostics("board"):
        if diag.code.startswith("embedded_board_"):
            out.append(f"{diag.code}: {diag.message}")
    return out


def _build_panel_board_plan(
    view: FabView,
    artwork: BoardArtwork,
    *,
    surfaces_only: bool,
) -> _PanelBoardPlan:
    build_fn = physical_board_surfaces if surfaces_only else physical_board
    diag_warnings = _panel_view_diagnostics(view)
    if not view.repeats():
        board = build_fn(view, artwork)
        return _PanelBoardPlan(
            panel_board=board,
            child_defs=[],
            child_instances=[],
            warnings=sorted(set([*board.warnings, *diag_warnings])),
        )

    cache: dict[str, tuple[str, bool, tuple[float, float], list[StepShape2D], list[_ChildBoardInstance]]] = {}
    defs_by_id: dict[str, _ChildBoardDef] = {}
    plan_warnings: list[str] = []

    def ensure_child(step: str, child: FabView, ancestors: set[str]) -> None:
        if step in cache:
            return
        pf, sub_insts = resolve_repeats(child, "", list(_IDENTITY), ancestors)
        child_board = build_fn(child, artwork, panel_filter=pf)
        plan_warnings.extend(child_board.warnings)
        z_bounds = child_board.primary_z_bounds()
        full_profile = [s for sec in child_board.sections for s in sec.profile]
        has_own = bool(child_board.bodies)
        def_id = _sanitize_step_id(step)
        name = child.board().name or step
        if has_own:
            defs_by_id[def_id] = _ChildBoardDef(
                id=def_id,
                name=name,
                board=child_board,
                edge_rgb=_default_substrate_rgb(child),
            )
        cache[step] = (def_id, has_own, z_bounds, full_profile, sub_insts)

    def resolve_repeats(
        source: FabView,
        path: str,
        parent_frame: Matrix4,
        ancestors: set[str],
    ) -> tuple[PanelFilter, list[_ChildBoardInstance]]:
        excluded: set[str] = set()
        subtract: list[StepShape2D] = []
        instances: list[_ChildBoardInstance] = []
        for repeat in source.repeats():
            copy_path = f"{path}/{repeat.id}" if path else repeat.id
            if repeat.step in ancestors:
                plan_warnings.append(
                    f"{copy_path}: circular panel reference to {repeat.step}; "
                    "falling back to flattened panel geometry"
                )
                continue
            ancestors.add(repeat.step)
            child: FabView | None = None
            try:
                child = view.child(repeat.step)
                if child is None:
                    plan_warnings.append(
                        f"{copy_path}: missing child board {repeat.step}; "
                        "falling back to flattened geometry stored in panel"
                    )
                else:
                    ensure_child(repeat.step, child, ancestors)
            except Exception as exc:
                plan_warnings.append(
                    f"{copy_path}: unable to build child board {repeat.step} ({exc}); "
                    "falling back to flattened geometry stored in panel"
                )
                child = None
            finally:
                ancestors.discard(repeat.step)

            if child is not None and repeat.step in cache:
                def_id, has_own, z_bounds, full_profile, sub_insts = cache[repeat.step]
                local_mat, local_2d = _child_board_frame(
                    child.board(), source.board(), repeat, z_bounds
                )
                world_mat = _mat_mul(parent_frame, local_mat)
                excluded.add(repeat.id)
                for shape in full_profile:
                    subtract.append(transform_step_shape(shape, local_2d))
                if has_own:
                    instances.append(
                        _ChildBoardInstance(def_id=def_id, name=copy_path, transform=world_mat)
                    )
                for sub in sub_insts:
                    instances.append(
                        _ChildBoardInstance(
                            def_id=sub.def_id,
                            name=f"{copy_path}/{sub.name}",
                            transform=_mat_mul(world_mat, sub.transform),
                        )
                    )
        return PanelFilter(frozenset(excluded), tuple(subtract)), instances

    ancestors = {view.board().step}
    root_filter, child_instances = resolve_repeats(view, "", list(_IDENTITY), ancestors)
    panel_board = build_fn(view, artwork, panel_filter=root_filter)
    warnings = sorted(set([*panel_board.warnings, *diag_warnings, *plan_warnings]))
    return _PanelBoardPlan(
        panel_board=panel_board,
        child_defs=list(defs_by_id.values()),
        child_instances=child_instances,
        warnings=warnings,
    )


def export_board_step(
    view: FabView,
    stem: str,
    output_path: Path,
    options: Board3DExportOptions,
) -> BoardExportOutcome:
    """Export a single board or instanced panel to STEP using pure Python + Geometer."""
    plan = _build_panel_board_plan(view, options.artwork, surfaces_only=False)
    scene = _SceneBuilder(view, plan.panel_board, stem, options).build()
    warnings = [*plan.warnings, *scene.warnings]
    step_bodies = [pb.body for pb in plan.panel_board.bodies]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not scene.occurrences and not plan.child_instances:
        micro_step.write_micro_step(
            output_path,
            model_name=stem,
            bodies=step_bodies,
            schema=options.step_schema,
        )
        return BoardExportOutcome(
            output_path=output_path,
            byte_size=output_path.stat().st_size,
            occurrence_count=0,
            unique_model_count=0,
            warnings=warnings,
        )

    with tempfile.TemporaryDirectory(prefix="acr-step-") as tmp_text:
        tmp = Path(tmp_text)
        definitions: list[dict[str, Any]] = []
        occurrences: list[dict[str, Any]] = []
        if step_bodies:
            board_file = tmp / "board.step"
            micro_step.write_micro_step(
                board_file,
                model_name="board",
                bodies=step_bodies,
                schema=options.step_schema,
            )
            definitions.append(
                {
                    "id": "board",
                    "step": board_file.name,
                    "strip_root": False,
                    "preserve_representation": True,
                }
            )
            occurrences.append(
                {"definition": "board", "name": f"{stem}__board", "transform": list(_IDENTITY)}
            )
        for idx, cdef in enumerate(plan.child_defs):
            cfname = f"board_child_{idx}.step"
            micro_step.write_micro_step(
                tmp / cfname,
                model_name=cdef.name,
                bodies=[pb.body for pb in cdef.board.bodies],
                schema=options.step_schema,
            )
            definitions.append(
                {
                    "id": cdef.id,
                    "step": cfname,
                    "strip_root": False,
                    "preserve_representation": True,
                }
            )
        for inst in plan.child_instances:
            occurrences.append(
                {
                    "definition": inst.def_id,
                    "name": f"{stem}__{inst.name}",
                    "transform": inst.transform,
                }
            )
        for idx, (def_id, defn) in enumerate(scene.definitions.items()):
            if defn.kind == "step":
                fname = _stage_step_file(tmp, f"m_{idx}.step", defn.step_bytes)
                definitions.append(
                    {"id": def_id, "step": fname, "strip_root": True, "optional": True}
                )
            elif defn.kind == "extrusion" and defn.extrusion_body is not None:
                fname = f"e_{idx}.step"
                micro_step.write_micro_step(
                    tmp / fname,
                    model_name=def_id,
                    bodies=[defn.extrusion_body],
                    schema=options.step_schema,
                )
                definitions.append(
                    {"id": def_id, "step": fname, "strip_root": False, "optional": True}
                )
            elif defn.kind == "cylinder":
                definitions.append(
                    {
                        "id": def_id,
                        "kind": "cylinder",
                        "radius_mm": defn.radius_mm,
                        "height_mm": defn.height_mm,
                        "color": list(defn.color),
                        "opacity": defn.opacity,
                        "optional": True,
                    }
                )
            elif defn.kind == "sphere":
                definitions.append(
                    {
                        "id": def_id,
                        "kind": "sphere",
                        "radius_mm": defn.radius_mm,
                        "color": list(defn.color),
                        "opacity": defn.opacity,
                        "optional": True,
                    }
                )

        for occ in scene.occurrences:
            entry: dict[str, Any] = {
                "definition": occ.definition,
                "name": occ.name,
                "transform": occ.transform,
            }
            if occ.group is not None:
                entry["group"] = occ.group
            if occ.color is not None:
                entry["color"] = list(occ.color)
            if occ.opacity is not None:
                entry["opacity"] = occ.opacity
            occurrences.append(entry)

        manifest = {
            "schema": "geometer.step_assembly.a0",
            "name": stem,
            "protocol": options.step_schema,
            "definitions": definitions,
            "occurrences": occurrences,
        }
        result = geometer.step_assembly(manifest, output_path, work_dir=tmp)
        for diag in result.diagnostics:
            warnings.append(f"{diag.definition}: {diag.reason}")

    return BoardExportOutcome(
        output_path=output_path,
        byte_size=output_path.stat().st_size,
        occurrence_count=len(scene.occurrences),
        unique_model_count=len(scene.definitions),
        warnings=warnings,
    )


def _board_uv_frame(board: PhysicalBoard) -> dict[str, float]:
    xs: list[float] = []
    ys: list[float] = []
    for sec in board.sections:
        for shape in sec.profile:
            x0, y0, x1, y1 = shape_bbox(shape)
            xs.extend((x0, x1))
            ys.extend((y0, y1))
    if not xs:
        return {"min_x": 0.0, "max_y": 1.0, "width": 1.0, "height": 1.0}
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return {
        "min_x": min_x,
        "max_y": max_y,
        "width": max(max_x - min_x, 1e-3),
        "height": max(max_y - min_y, 1e-3),
    }


def _face_layers_for_side(
    board: PhysicalBoard,
    side: PhysicalSide,
    substrate_rgb: RgbColor,
    *,
    bake_mask: bool,
    pixels_per_mm: float = 40.0,
    max_image_side: int = 4096,
) -> dict[str, Any]:
    layers: list[dict[str, Any]] = []
    for kind in (
        PhysicalMaterialKind.COPPER,
        PhysicalMaterialKind.SOLDER_MASK,
        PhysicalMaterialKind.SILKSCREEN,
    ):
        if kind == PhysicalMaterialKind.SOLDER_MASK and not bake_mask:
            continue
        for pb in board.bodies:
            if pb.physical_layer is None:
                continue
            mat = pb.physical_layer.material
            if mat.kind != kind:
                continue
            if mat.side not in (side, PhysicalSide.BOTH):
                continue
            if not pb.body.shapes:
                continue
            r, g, b = pb.body.color_rgb
            layers.append(
                {
                    "color": [r, g, b, pb.body.opacity],
                    "shapes": [_shape_to_json(s) for s in pb.body.shapes],
                }
            )
    return {
        "name": f"board_{side.value}",
        "pixels_per_mm": pixels_per_mm,
        "max_image_side": max_image_side,
        "background": [substrate_rgb[0], substrate_rgb[1], substrate_rgb[2], 1.0],
        "layers": layers,
    }


def _default_substrate_rgb(view: FabView) -> RgbColor:
    app = view.appearance()
    if app is not None and _is_set(app.core) and app.core is not None:
        return parse_hex_color(app.core.colour, (0.43, 0.34, 0.16))
    return (0.43, 0.34, 0.16)


def _build_textured_slab_def(
    def_id: str,
    edge_rgb: RgbColor,
    board: PhysicalBoard,
    options: Board3DExportOptions,
) -> dict[str, Any] | None:
    sections_json = [
        {
            "edge_color": list(edge_rgb),
            "slabs": [
                {
                    "z0_mm": slab.z0_mm,
                    "z1_mm": slab.z1_mm,
                    "shapes": [_shape_to_json(s) for s in slab.shapes],
                }
                for slab in sec.slabs
                if slab.shapes and slab.z1_mm > slab.z0_mm + 1e-9
            ],
        }
        for sec in board.sections
    ]
    sections_json = [s for s in sections_json if s["slabs"]]
    if not sections_json:
        return None
    return {
        "id": def_id,
        "kind": "textured_slab",
        "uv_frame": _board_uv_frame(board),
        "top_texture": _face_layers_for_side(
            board,
            PhysicalSide.TOP,
            edge_rgb,
            bake_mask=True,
            pixels_per_mm=options.texture_pixels_per_mm,
            max_image_side=options.texture_max_size,
        ),
        "bottom_texture": _face_layers_for_side(
            board,
            PhysicalSide.BOTTOM,
            edge_rgb,
            bake_mask=True,
            pixels_per_mm=options.texture_pixels_per_mm,
            max_image_side=options.texture_max_size,
        ),
        "sections": sections_json,
    }


def export_board_glb(
    view: FabView,
    stem: str,
    output_path: Path,
    options: Board3DExportOptions,
) -> BoardExportOutcome:
    """Export a single board or instanced panel to GLB via Geometer."""
    plan = _build_panel_board_plan(
        view,
        options.artwork,
        surfaces_only=(options.surface_mode != "geometry"),
    )
    scene = _SceneBuilder(view, plan.panel_board, stem, options).build()
    warnings = [*plan.warnings, *scene.warnings]
    substrate_rgb = _default_substrate_rgb(view)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="acr-glb-") as tmp_text:
        tmp = Path(tmp_text)
        definitions: list[dict[str, Any]] = []
        occurrences: list[dict[str, Any]] = []

        if options.surface_mode == "geometry":
            def _emit_geom_defs(board_obj: PhysicalBoard, prefix: str) -> list[tuple[str, str]]:
                emitted: list[tuple[str, str]] = []
                for idx, pb in enumerate(board_obj.bodies):
                    if not pb.body.shapes or pb.body.z1_mm <= pb.body.z0_mm + 1e-9:
                        continue
                    def_id = f"{prefix}_{idx}"
                    definitions.append(
                        {
                            "id": def_id,
                            "kind": "extrusion",
                            "z0_mm": pb.body.z0_mm,
                            "z1_mm": pb.body.z1_mm,
                            "color": list(pb.body.color_rgb),
                            "opacity": pb.body.opacity,
                            "shapes": [_shape_to_json(s) for s in pb.body.shapes],
                        }
                    )
                    emitted.append((def_id, pb.body.name))
                return emitted

            for def_id, bname in _emit_geom_defs(plan.panel_board, "__board"):
                occurrences.append(
                    {
                        "definition": def_id,
                        "name": bname,
                        "group": f"{stem}__board",
                        "transform": list(_IDENTITY),
                        "extras": {"occurrence": bname},
                    }
                )
            child_emitted = {
                cdef.id: _emit_geom_defs(cdef.board, cdef.id) for cdef in plan.child_defs
            }
            for inst in plan.child_instances:
                for def_id, bname in child_emitted.get(inst.def_id, ()):
                    occurrences.append(
                        {
                            "definition": def_id,
                            "name": bname,
                            "group": f"{stem}__{inst.name}",
                            "transform": inst.transform,
                            "extras": {"occurrence": bname},
                        }
                    )
        else:
            slab_def = _build_textured_slab_def("board", substrate_rgb, plan.panel_board, options)
            if slab_def is not None:
                definitions.append(slab_def)
                occurrences.append(
                    {
                        "definition": "board",
                        "name": f"{stem}__board",
                        "transform": list(_IDENTITY),
                        "extras": {"occurrence": f"{stem}__board", "kind": "board"},
                    }
                )
            valid_children: set[str] = set()
            for cdef in plan.child_defs:
                cslab = _build_textured_slab_def(cdef.id, cdef.edge_rgb, cdef.board, options)
                if cslab is not None:
                    definitions.append(cslab)
                    valid_children.add(cdef.id)
            for inst in plan.child_instances:
                if inst.def_id not in valid_children:
                    continue
                occ_name = f"{stem}__{inst.name}"
                occurrences.append(
                    {
                        "definition": inst.def_id,
                        "name": occ_name,
                        "transform": inst.transform,
                        "extras": {"occurrence": occ_name, "kind": "board"},
                    }
                )

        # Component & board 3D models
        for idx, (def_id, defn) in enumerate(scene.definitions.items()):
            if defn.kind == "step":
                fname = _stage_step_file(tmp, f"m_{idx}.step", defn.step_bytes)
                definitions.append(
                    {"id": def_id, "step": fname, "strip_root": True, "optional": True}
                )
            elif defn.kind == "cylinder":
                definitions.append(
                    {
                        "id": def_id,
                        "kind": "cylinder",
                        "radius_mm": defn.radius_mm,
                        "height_mm": defn.height_mm,
                        "color": list(defn.color),
                        "opacity": defn.opacity,
                        "optional": True,
                    }
                )
            elif defn.kind == "sphere":
                definitions.append(
                    {
                        "id": def_id,
                        "kind": "sphere",
                        "radius_mm": defn.radius_mm,
                        "color": list(defn.color),
                        "opacity": defn.opacity,
                        "optional": True,
                    }
                )
            elif defn.kind == "extrusion" and defn.extrusion_body is not None:
                eb = defn.extrusion_body
                definitions.append(
                    {
                        "id": def_id,
                        "kind": "extrusion",
                        "z0_mm": eb.z0_mm,
                        "z1_mm": eb.z1_mm,
                        "color": list(eb.color_rgb),
                        "opacity": eb.opacity,
                        "shapes": [_shape_to_json(s) for s in eb.shapes],
                        "optional": True,
                    }
                )

        for occ in scene.occurrences:
            entry: dict[str, Any] = {
                "definition": occ.definition,
                "name": occ.name,
                "transform": occ.transform,
                "extras": occ.extras,
            }
            if occ.group is not None:
                entry["group"] = occ.group
            if occ.color is not None:
                entry["color"] = list(occ.color)
            if occ.opacity is not None:
                entry["opacity"] = occ.opacity
            occurrences.append(entry)

        scene_extras: dict[str, Any] = {
            "schema": "wn.board_3d.scene_meta.a0",
            "board": stem,
            "surface_mode": options.surface_mode,
            "compression": options.compression,
        }
        manifest = {
            "schema": "geometer.glb_assembly.a0",
            "name": stem,
            "compression": options.compression,
            "extras": scene_extras,
            "definitions": definitions,
            "occurrences": occurrences,
        }
        result = geometer.glb_assembly(manifest, output_path, work_dir=tmp)
        for diag in result.diagnostics:
            warnings.append(f"{diag.definition}: {diag.reason}")

    html_path: Path | None = None
    if options.html_viewer:
        from altium_cruncher._board_3d_viewer import build_embedded_glb_viewer_html

        html_path = output_path.with_suffix(".html")
        html_text = build_embedded_glb_viewer_html(output_path.name, output_path.read_bytes())
        html_path.write_text(html_text, encoding="utf-8", newline="\n")

    return BoardExportOutcome(
        output_path=output_path,
        byte_size=output_path.stat().st_size,
        occurrence_count=len(scene.occurrences),
        unique_model_count=len(scene.definitions),
        warnings=warnings,
        html_path=html_path,
    )
