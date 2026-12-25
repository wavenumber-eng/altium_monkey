"""Physical 3D board cross-sections, copper/mask/silk filtering, and drill spans."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, TypeGuard, TypeVar

import msgspec
import shapely
from shapely import STRtree
from geometer.micro_step import (
    RgbColor,
    StepAnnulus,
    StepArcSegment,
    StepBody,
    StepDisk,
    StepExtrusionProfile,
    StepPoint2D,
    StepRing,
    StepShape2D,
    parse_hex_color,
)

from altium_monkey.fab._physical_geom import (
    board_difference,
    board_intersect,
    fab_stroke_to_step_shapes,
    geom_area_to_step_shape,
    nm_f,
    shape_bbox,
    shapes_contain_point,
    shapes_union_geom,
    shapely_to_step_shapes,
    step_shape_to_shapely,
)
from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts import generated as fv

COLOR_COPPER: RgbColor = (0.72, 0.45, 0.20)
COLOR_SUBSTRATE_DEFAULT: RgbColor = (0.43, 0.34, 0.16)
COLOR_MASK_DEFAULT: RgbColor = (0.04, 0.34, 0.13)
COLOR_SILK_DEFAULT: RgbColor = (0.95, 0.95, 0.95)
VIA_BARREL_WALL_MM: float = 0.025


_T = TypeVar("_T")


def _is_set(value: _T | msgspec.UnsetType | None) -> TypeGuard[_T]:
    return value is not None and value is not msgspec.UNSET


class PhysicalSide(str, Enum):
    TOP = "top"
    BOTTOM = "bottom"
    INNER = "inner"
    BOTH = "both"

    def fab_side(self) -> str:
        return {
            PhysicalSide.TOP: "top",
            PhysicalSide.BOTTOM: "bottom",
            PhysicalSide.INNER: "internal",
            PhysicalSide.BOTH: "both",
        }[self]


class PhysicalMaterialKind(str, Enum):
    SUBSTRATE = "substrate"
    COPPER = "copper"
    SOLDER_MASK = "solder_mask"
    SILKSCREEN = "silkscreen"
    VIA_BARREL = "via_barrel"


@dataclass(frozen=True, slots=True)
class PhysicalMaterial:
    kind: PhysicalMaterialKind
    side: PhysicalSide | None = None


@dataclass(frozen=True, slots=True)
class PhysicalLayer:
    section: int
    material: PhysicalMaterial


@dataclass(frozen=True, slots=True)
class PanelFilter:
    """Optional panel-instancing filter: excludes flattened items from resolved copies
    and subtracts their transformed footprints from the parent panel rails."""

    exclude_copies: frozenset[str] = field(default_factory=frozenset)
    subtract_profiles: tuple[StepShape2D, ...] = ()


def _copy_excluded(copy: str | msgspec.UnsetType | None, excluded: frozenset[str]) -> bool:
    if not excluded or not _is_set(copy):
        return False
    root = copy.split("/", 1)[0]
    return copy in excluded or root in excluded


def transform_step_shape(
    shape: StepShape2D, m: tuple[float, float, float, float, float, float]
) -> StepShape2D:
    """Apply a 2D affine transform ``(a, c, tx, b, d, ty)`` to a ``StepShape2D``."""
    a, c, tx, b, d, ty = m
    mirrored = (a * d - b * c) < 0.0

    def map_pt(p: StepPoint2D) -> StepPoint2D:
        return (a * p[0] + c * p[1] + tx, b * p[0] + d * p[1] + ty)

    def map_ring(ring: StepRing) -> StepRing:
        pts = tuple(map_pt(p) for p in ring.points)
        segs = tuple(
            None
            if seg is None
            else StepArcSegment(
                center=map_pt(seg.center),
                clockwise=(not seg.clockwise) if mirrored else seg.clockwise,
            )
            for seg in ring.segs
        )
        return StepRing(points=pts, segs=segs)

    if isinstance(shape, StepDisk):
        cx, cy = map_pt((shape.cx, shape.cy))
        return StepDisk(cx=cx, cy=cy, radius=shape.radius)
    if isinstance(shape, StepAnnulus):
        cx, cy = map_pt((shape.cx, shape.cy))
        return StepAnnulus(
            cx=cx,
            cy=cy,
            outer_radius=shape.outer_radius,
            inner_radius=shape.inner_radius,
        )
    return StepExtrusionProfile(
        outer=map_ring(shape.outer),
        holes=tuple(map_ring(h) for h in shape.holes),
    )


@dataclass(frozen=True, slots=True)
class BoardArtwork:
    """Granular filtering and appearance controls for physical board geometry."""

    outer_copper: bool = True
    inner_copper: bool = True
    component_copper: bool = True
    board_copper: bool = True
    copper_polygons: bool = True
    via_barrels: bool = False
    drills: Literal["cut", "none"] = "cut"
    silkscreen: bool = True
    designators: bool = True
    footprint_graphics: bool = True
    board_graphics: bool = True
    mask_color: RgbColor | None = None
    mask_opacity: float | None = None


@dataclass(slots=True)
class PhysicalBody:
    body: StepBody
    physical_layer: PhysicalLayer | None = None


@dataclass(slots=True)
class PhysicalSlab:
    z0_mm: float
    z1_mm: float
    shapes: list[StepShape2D]


@dataclass(slots=True)
class PhysicalSection:
    name: str
    profile: list[StepShape2D]
    bottom_mm: float
    top_mm: float
    slabs: list[PhysicalSlab]


@dataclass(slots=True)
class PhysicalBoard:
    bodies: list[PhysicalBody]
    sections: list[PhysicalSection]
    warnings: list[str]
    _copper_elevations: dict[str, tuple[float, float]] = field(default_factory=dict)

    def layer_z_mm(self, key: str, bottom: bool) -> float:
        if key not in self._copper_elevations:
            raise ValueError(f"no mounting elevation for copper layer {key}")
        low, high = self._copper_elevations[key]
        return low if bottom else high

    def mounting_z_mm(self, point: StepPoint2D, bottom: bool) -> float:
        if not self.sections:
            raise ValueError("board has no mounting plane")
        for sec in self.sections[1:]:
            if shapes_contain_point(sec.profile, point):
                return sec.bottom_mm if bottom else sec.top_mm
        sec = self.sections[0]
        return sec.bottom_mm if bottom else sec.top_mm

    def primary_z_bounds(self) -> tuple[float, float]:
        if not self.sections:
            return (-1.6, 0.0)
        return (self.sections[0].bottom_mm, self.sections[0].top_mm)


@dataclass(slots=True)
class _Row:
    source: fv.FabStackRow | None
    material: PhysicalMaterial | None
    thickness: float
    z0: float = 0.0
    z1: float = 0.0


@dataclass(slots=True)
class _Section:
    name: str
    sub: fv.FabSubstack | None
    rows: list[_Row]
    profile: list[StepShape2D]

    def stock_bounds(self) -> tuple[float, float]:
        stock = [
            r
            for r in self.rows
            if r.material is not None
            and r.material.kind in (PhysicalMaterialKind.SUBSTRATE, PhysicalMaterialKind.COPPER)
        ]
        if not stock:
            raise ValueError("stack contains no structural material")
        return (stock[-1].z0, stock[0].z1)

    def copper_bounds(self) -> tuple[float, float]:
        copper = [
            r
            for r in self.rows
            if r.material is not None and r.material.kind == PhysicalMaterialKind.COPPER
        ]
        if not copper:
            return self.stock_bounds()
        return (copper[-1].z0, copper[0].z1)

    def copper(self, key: str) -> _Row | None:
        for r in self.rows:
            if (
                r.material is not None
                and r.material.kind == PhysicalMaterialKind.COPPER
                and r.source is not None
                and _is_set(r.source.layer_key)
                and r.source.layer_key == key
            ):
                return r
        return None


@dataclass(slots=True)
class _Cut:
    shape: StepShape2D
    low: float
    high: float
    counterbore: str | None
    filled: bool
    plated: bool


def _film_present(view: FabView, side: PhysicalSide, silk: bool) -> bool:
    role = "silkscreen" if silk else "solder_mask"
    target_side = side.fab_side()
    return any(layer.side == target_side and layer.role == role for layer in view.layers())


def _physical_thickness(
    view: FabView,
    source: fv.FabStackRow,
    material: PhysicalMaterial | None,
    side: PhysicalSide,
) -> float:
    if source.thickness == 0:
        if material is None or side == PhysicalSide.INNER:
            return 0.0
        if material.kind == PhysicalMaterialKind.SOLDER_MASK and _film_present(view, side, False):
            return 0.015
        if material.kind == PhysicalMaterialKind.SILKSCREEN and _film_present(view, side, True):
            return 0.010
        return 0.0
    return nm_f(source.thickness)


def _fill_missing_films(view: FabView, rows: list[_Row]) -> None:
    for side in (PhysicalSide.TOP, PhysicalSide.BOTTOM):
        mask_mat = PhysicalMaterial(PhysicalMaterialKind.SOLDER_MASK, side)
        silk_mat = PhysicalMaterial(PhysicalMaterialKind.SILKSCREEN, side)
        if not any(r.material == mask_mat for r in rows) and _film_present(view, side, False):
            if side == PhysicalSide.TOP:
                silk_indices = [i for i, r in enumerate(rows) if r.material == silk_mat]
                idx = (silk_indices[-1] + 1) if silk_indices else 0
            else:
                silk_indices = [i for i, r in enumerate(rows) if r.material == silk_mat]
                idx = silk_indices[0] if silk_indices else len(rows)
            rows.insert(idx, _Row(source=None, material=mask_mat, thickness=0.015))
        if not any(r.material == silk_mat for r in rows) and _film_present(view, side, True):
            idx = 0 if side == PhysicalSide.TOP else len(rows)
            rows.insert(idx, _Row(source=None, material=silk_mat, thickness=0.010))


def _build_rows(
    view: FabView,
    stack: fv.FabStackup,
    sub: fv.FabSubstack | None,
) -> list[_Row]:
    if sub is not None:
        by_id = {row.id: row for row in stack.rows}
        sources: list[fv.FabStackRow] = []
        for row_id in sub.rows:
            if row_id not in by_id:
                raise ValueError(f"stack {sub.name} refers to missing row {row_id}")
            sources.append(by_id[row_id])
    else:
        sources = list(stack.rows)

    has_copper = any(r.kind == "copper" for r in sources)

    def _is_datum(r: fv.FabStackRow) -> bool:
        if has_copper:
            return r.kind == "copper"
        return r.kind in ("dielectric", "adhesive", "stiffener")

    datum_indices = [i for i, r in enumerate(sources) if _is_datum(r)]
    if not datum_indices:
        raise ValueError("stack contains no structural material")
    first, last = datum_indices[0], datum_indices[-1]

    rows: list[_Row] = []
    for i, src in enumerate(sources):
        if has_copper and i == first and first == last:
            side = PhysicalSide.BOTH
        elif i <= first:
            side = PhysicalSide.TOP
        elif i >= last:
            side = PhysicalSide.BOTTOM
        else:
            side = PhysicalSide.INNER

        mat: PhysicalMaterial | None = None
        if src.kind == "copper":
            mat = PhysicalMaterial(PhysicalMaterialKind.COPPER, side)
        elif src.kind in ("dielectric", "adhesive", "stiffener"):
            mat = PhysicalMaterial(PhysicalMaterialKind.SUBSTRATE)
        elif src.kind in ("solder_mask", "coverlay"):
            mat = PhysicalMaterial(PhysicalMaterialKind.SOLDER_MASK, side)
        elif src.kind == "overlay":
            is_flex_film = (
                sub is not None
                and sub.form == "flex"
                and _is_set(src.dielectric)
                and src.dielectric is not None
                and src.dielectric.type == "film"
            )
            mat = PhysicalMaterial(
                PhysicalMaterialKind.SOLDER_MASK if is_flex_film else PhysicalMaterialKind.SILKSCREEN,
                side,
            )
        rows.append(_Row(source=src, material=mat, thickness=_physical_thickness(view, src, mat, side)))

    _fill_missing_films(view, rows)
    z = 0.0
    for r in rows:
        stop = (
            r.material is not None and r.material.kind == PhysicalMaterialKind.COPPER
            if has_copper
            else r.material is not None and r.material.kind == PhysicalMaterialKind.SUBSTRATE
        )
        if stop:
            break
        z += r.thickness
    for r in rows:
        r.z1 = z
        z -= r.thickness
        r.z0 = z
    return rows


def _anchors(section: _Section, fixed: _Section, by_id: bool) -> list[tuple[float, str]]:
    matches: list[tuple[float, str]] = []
    for r in section.rows:
        if r.material is None or r.material.kind != PhysicalMaterialKind.COPPER or r.source is None:
            continue
        src = r.source
        for p in fixed.rows:
            if p.material is None or p.material.kind != PhysicalMaterialKind.COPPER or p.source is None:
                continue
            if by_id:
                ok = p.source.id == src.id
            else:
                ok = _is_set(src.layer_key) and _is_set(p.source.layer_key) and src.layer_key == p.source.layer_key
            if ok:
                matches.append((p.z1 - r.z1, src.name))
                break
    return matches


def _align_sections(sections: list[_Section], warnings: list[str]) -> None:
    if not sections:
        return
    fixed = [False] * len(sections)
    fixed[0] = True
    while True:
        advanced = False
        for i in range(1, len(sections)):
            if fixed[i]:
                continue
            shared: list[tuple[float, str]] = []
            for by_id in (True, False):
                for j, known in enumerate(fixed):
                    if known:
                        shared.extend(_anchors(sections[i], sections[j], by_id))
                if shared:
                    break
            if not shared:
                continue
            offset, anchor = shared[0]
            if any(abs(other - offset) > 0.0001 for other, _ in shared):
                warnings.append(
                    f"{sections[i].name} has conflicting shared copper elevations. "
                    f"Its position follows {anchor}."
                )
            for r in sections[i].rows:
                r.z0 += offset
                r.z1 += offset
            fixed[i] = True
            advanced = True
        if not advanced:
            break
    for sec, known in zip(sections, fixed):
        if not known and any(
            r.material is not None and r.material.kind == PhysicalMaterialKind.COPPER for r in sec.rows
        ):
            warnings.append(
                f"{sec.name} shares no copper with a positioned stack. "
                "Its top copper is at the main board datum."
            )


def _board_profile_shapes(view: FabView, origin: StepPoint2D) -> list[StepShape2D]:
    profile = view.profile()
    if profile is None:
        raise ValueError("the board has no outline profile")
    outer = geom_area_to_step_shape(profile.outer, None, origin)
    if outer is None:
        raise ValueError("invalid board outline profile")
    cutouts: list[StepShape2D] = []
    for cutout in profile.cutouts:
        c = geom_area_to_step_shape(cutout.ring, None, origin)
        if c is not None:
            cutouts.append(c)
    if not cutouts:
        return [outer]
    return board_difference([outer], cutouts)


def _build_sections(
    view: FabView,
    outline: list[StepShape2D],
    origin: StepPoint2D,
    warnings: list[str],
) -> list[_Section]:
    stack = view.stackup()
    if stack is None:
        raise ValueError("the board has no physical stackup")
    primary = next((s for s in stack.substacks if _is_set(s.primary) and s.primary), None)
    if primary is None and stack.substacks:
        primary = stack.substacks[0]
    main = _Section(name="board", sub=primary, rows=_build_rows(view, stack, primary), profile=list(outline))
    service = list(stack.service_substacks) if _is_set(stack.service_substacks) else []
    all_subs = {s.id: s for s in (*stack.substacks, *service)}

    extra: list[_Section] = []
    authored_primary: list[StepShape2D] = []
    for region in view.regions():
        shape = geom_area_to_step_shape(region.outline, None, origin)
        if shape is None:
            raise ValueError(f"invalid board region {region.name}")
        if primary is not None and primary.id == region.substack:
            authored_primary.append(shape)
            continue
        sub = all_subs.get(region.substack)
        if sub is None:
            raise ValueError(f"{region.name} refers to an unavailable substack {region.substack}")
        profile = board_intersect(main.profile, [shape])
        if not profile:
            continue
        main.profile = board_difference(main.profile, [shape])
        extra.append(_Section(name=region.name, sub=sub, rows=_build_rows(view, stack, sub), profile=profile))

    if extra and authored_primary:
        uncovered = board_difference(main.profile, authored_primary)
        if uncovered:
            region_union = shapes_union_geom(
                [*authored_primary, *(s for sec in extra for s in sec.profile)]
            )
            if shapes_union_geom(uncovered).difference(region_union.buffer(0.05)).is_empty:
                main.profile = board_intersect(main.profile, authored_primary)

    sections = [main, *extra]
    _align_sections(sections, warnings)
    return sections


def _relevant(shape: StepShape2D, profile_bboxes: list[tuple[float, float, float, float]]) -> bool:
    a, b, c, d = shape_bbox(shape)
    return any(a <= u and c >= x and b <= v and d >= y for x, y, u, v in profile_bboxes)


def _drill_span(
    hole: fv.FabHole,
    pair: fv.FabDrillPair,
    section: _Section,
    primary: _Section,
) -> tuple[float, float]:
    a, b = pair.span_keys
    if hole.role != "backdrill" and a == "TOP" and b == "BOTTOM":
        return section.stock_bounds()

    def _get(key: str) -> _Row:
        row = section.copper(key) or primary.copper(key)
        if row is None:
            raise ValueError(f"{hole.id}: missing copper layer {key} in drill span")
        return row

    top_row = _get(a)
    bot_row = _get(b)
    if hole.role != "backdrill":
        return (min(bot_row.z0, top_row.z0), max(top_row.z1, bot_row.z1))
    direction = pair.direction if _is_set(pair.direction) else None
    if direction == "top_to_bottom" or (
        direction is None and hole.id.endswith(".backdrill.top")
    ):
        return (bot_row.z1, top_row.z1)
    if direction == "bottom_to_top" or (
        direction is None and hole.id.endswith(".backdrill.bottom")
    ):
        return (bot_row.z0, top_row.z0)
    raise ValueError(f"{hole.id}: missing backdrill direction for span {a} to {b}")


def _collect_cuts(
    view: FabView,
    origin: StepPoint2D,
    section: _Section,
    primary: _Section,
    warnings: list[str],
    exclude_copies: frozenset[str] = frozenset(),
) -> list[_Cut]:
    cuts: list[_Cut] = []
    stock_bottom, stock_top = section.stock_bounds()
    copper_bottom, copper_top = section.copper_bounds()
    profile_bboxes = [shape_bbox(prof) for prof in section.profile]
    pairs = {p.id: p for p in view.drill_pairs()}
    filled_types = {"type_5", "type_6a", "type_6b", "type_7"}
    for hole in view.holes():
        if _copy_excluded(getattr(hole, "copy", None), exclude_copies):
            continue
        shape = geom_area_to_step_shape(
            hole.shape, hole.placement if _is_set(hole.placement) else None, origin
        )
        if shape is None:
            warnings.append(f"{hole.id}: unsupported drill contour")
            continue
        if not _relevant(shape, profile_bboxes):
            continue
        pair = pairs.get(hole.drill_pair)
        if pair is None:
            warnings.append(f"{hole.id}: missing drill pair {hole.drill_pair}")
            continue
        try:
            low, high = _drill_span(hole, pair, section, primary)
        except ValueError as exc:
            warnings.append(str(exc))
            continue
        if high > low:
            vp = hole.via_protection if _is_set(hole.via_protection) else None
            filled = vp is not None and vp.type in filled_types
            cuts.append(
                _Cut(
                    shape=shape,
                    low=stock_bottom if low <= copper_bottom + 1e-9 else low,
                    high=stock_top if high >= copper_top - 1e-9 else high,
                    counterbore=None,
                    filled=filled,
                    plated=bool(hole.plated) and hole.role != "backdrill",
                )
            )
        else:
            warnings.append(f"{hole.id}: drill span has no depth in {section.name}")
        if hole.role == "backdrill":
            warnings.append(
                f"Backdrill {pair.span_keys[0]} to {pair.span_keys[1]} uses the face of the "
                "protected copper as its nominal stop. Fab supplies the stop layer and no measured tool depth."
            )

    for hole in view.counterholes():
        if _copy_excluded(getattr(hole, "copy", None), exclude_copies):
            continue
        shape = StepDisk(
            cx=nm_f(hole.center.x) - origin[0],
            cy=nm_f(hole.center.y) - origin[1],
            radius=nm_f(hole.diameter) * 0.5,
        )
        if not _relevant(shape, profile_bboxes):
            continue
        if hole.kind == "countersink":
            warnings.append(
                f"{hole.id}: {nm_f(hole.angle) * 1000.0:g}° countersink omitted. "
                "The original drilled hole is present."
            )
            continue
        depth = nm_f(hole.depth)
        if depth <= 0.0 or hole.diameter <= 0:
            warnings.append(f"{hole.id}: invalid counterbore dimensions")
            continue
        low, high = (
            (copper_top - depth, stock_top)
            if hole.side == "top"
            else (stock_bottom, copper_bottom + depth)
        )
        cuts.append(
            _Cut(
                shape=shape,
                low=low,
                high=high,
                counterbore=hole.side,
                filled=False,
                plated=False,
            )
        )
    return cuts


def _build_slabs(
    profile: list[StepShape2D],
    low: float,
    high: float,
    cuts: list[_Cut],
    cut_drills: bool,
) -> list[PhysicalSlab]:
    if not cut_drills:
        return [PhysicalSlab(z0_mm=low, z1_mm=high, shapes=list(profile))]
    bounds = [low, high]
    for cut in cuts:
        for z in (cut.low, cut.high):
            if low + 1e-9 < z < high - 1e-9:
                bounds.append(z)
    bounds.sort()
    dedup: list[float] = []
    for z in bounds:
        if not dedup or abs(z - dedup[-1]) >= 1e-9:
            dedup.append(z)
    slabs: list[PhysicalSlab] = []
    for z0, z1 in zip(dedup, dedup[1:]):
        mid = 0.5 * (z0 + z1)
        tools = [c.shape for c in cuts if not c.filled and c.low < mid < c.high]
        slabs.append(PhysicalSlab(z0_mm=z0, z1_mm=z1, shapes=board_difference(profile, tools)))
    return slabs


def _surface_style(
    view: FabView,
    side: str,
    silk: bool,
    options: BoardArtwork,
) -> tuple[RgbColor, float]:
    bottom = side == "bottom"
    appearance = view.appearance()
    authored = None
    if appearance is not None:
        if bottom and silk:
            authored = appearance.bottom_silkscreen
        elif not bottom and silk:
            authored = appearance.top_silkscreen
        elif bottom and not silk:
            authored = appearance.bottom_solder_mask
        else:
            authored = appearance.top_solder_mask
        if not _is_set(authored):
            authored = None
    default_rgb = COLOR_SILK_DEFAULT if silk else COLOR_MASK_DEFAULT
    color = parse_hex_color(authored.colour if authored is not None else None, default_rgb)
    if silk:
        return (color, float(authored.opacity) if authored is not None else 1.0)
    mask_rgb = options.mask_color if options.mask_color is not None else color
    mask_alpha = (
        options.mask_opacity
        if options.mask_opacity is not None
        else (float(authored.opacity) if authored is not None else 1.0)
    )
    return (mask_rgb, mask_alpha)


class _ArtworkCache:
    def __init__(
        self,
        view: FabView,
        origin: StepPoint2D,
        options: BoardArtwork,
        surfaces_only: bool,
        exclude_copies: frozenset[str] = frozenset(),
    ) -> None:
        self.view = view
        self.origin = origin
        self.options = options
        self.surfaces_only = surfaces_only
        self.exclude_copies = exclude_copies
        self._cache: dict[tuple[str, str], list[StepShape2D]] = {}

    def _include_item(
        self,
        *,
        mode: str,
        owner: str | None,
        kind: str,
        text_role: str | None,
    ) -> bool:
        if mode == "silk":
            if owner is None:
                return self.options.board_graphics
            if text_role == "designator":
                return self.options.designators
            return self.options.footprint_graphics
        if mode == "copper":
            if not self.options.copper_polygons and kind == "polygon_copper":
                return False
            if owner is None:
                return self.options.board_copper
            return self.options.component_copper
        return True

    def shapes(self, key: str, mode: str) -> list[StepShape2D]:
        cache_key = (key, mode)
        if cache_key in self._cache:
            return self._cache[cache_key]
        items = self.view.layer(key)
        out: list[StepShape2D] = []
        if _is_set(items.lands):
            for land in items.lands:
                if _copy_excluded(getattr(land, "copy", None), self.exclude_copies):
                    continue
                owner = land.component if _is_set(land.component) else None
                role = land.text_role if _is_set(land.text_role) else None
                if self._include_item(mode=mode, owner=owner, kind=land.kind, text_role=role):
                    s = geom_area_to_step_shape(
                        land.shape, land.placement if _is_set(land.placement) else None, self.origin
                    )
                    if s is not None:
                        out.append(s)
        if _is_set(items.strokes):
            for stroke in items.strokes:
                if _copy_excluded(getattr(stroke, "copy", None), self.exclude_copies):
                    continue
                owner = stroke.component if _is_set(stroke.component) else None
                role = stroke.text_role if _is_set(stroke.text_role) else None
                if self._include_item(mode=mode, owner=owner, kind=stroke.kind, text_role=role):
                    out.extend(fab_stroke_to_step_shapes(stroke, self.origin))
        if _is_set(items.areas):
            for area in items.areas:
                if _copy_excluded(getattr(area, "copy", None), self.exclude_copies):
                    continue
                owner = area.component if _is_set(area.component) else None
                role = area.text_role if _is_set(area.text_role) else None
                if self._include_item(mode=mode, owner=owner, kind=area.kind, text_role=role):
                    s = geom_area_to_step_shape(
                        area.shape, area.placement if _is_set(area.placement) else None, self.origin
                    )
                    if s is not None:
                        out.append(s)
        self._cache[cache_key] = out
        return out

    def copper_key(self, row: _Row) -> str | None:
        if row.source is None or not _is_set(row.source.layer_key) or row.source.layer_key is None:
            return None
        key = row.source.layer_key
        layer = next((lyr for lyr in self.view.layers() if lyr.key == key), None)
        if layer is None:
            return None
        is_inner_row = (
            row.material is not None
            and row.material.kind == PhysicalMaterialKind.COPPER
            and row.material.side == PhysicalSide.INNER
        )
        is_outer_layer = layer.side in ("top", "bottom")
        if self.surfaces_only:
            if is_inner_row:
                return None
            if not self.options.outer_copper:
                return None
        else:
            if is_outer_layer and not self.options.outer_copper:
                return None
            if not is_outer_layer and not self.options.inner_copper:
                return None
        if layer.polarity == "negative":
            plane = next(
                (
                    r
                    for r in self.view.layers()
                    if r.role == "plane_copper" and _is_set(r.base) and r.base == key
                ),
                None,
            )
            return plane.key if plane is not None else None
        return key

    def film(
        self,
        material: PhysicalMaterial,
        section: _Section,
        emitted_profile: list[StepShape2D],
        cuts: list[_Cut],
    ) -> tuple[list[StepShape2D], RgbColor, float, str] | None:
        if material.side is None or material.side == PhysicalSide.INNER:
            return None
        if material.kind == PhysicalMaterialKind.SILKSCREEN:
            if not self.options.silkscreen:
                return None
            silk = True
        elif material.kind == PhysicalMaterialKind.SOLDER_MASK:
            silk = False
        else:
            return None

        side = material.side
        face = "top" if side == PhysicalSide.TOP else "bottom"
        cover_key = "TOPSOLDERCOVER" if side == PhysicalSide.TOP else "BOTTOMSOLDERCOVER"
        mouth = "top" if side == PhysicalSide.TOP else "bottom"
        openings = list(self.shapes(cover_key, "mask"))
        if self.options.drills == "cut":
            openings.extend(c.shape for c in cuts if c.counterbore == mouth)

        if silk:
            ink: list[StepShape2D] = []
            for lyr in self.view.layers():
                if lyr.side == side.fab_side() and lyr.role == "silkscreen":
                    ink.extend(self.shapes(lyr.key, "silk"))
            clipped_ink = board_intersect(emitted_profile, ink)
            if self.options.drills == "cut" and clipped_ink:
                bottom_z, top_z = section.stock_bounds()
                z = top_z if side == PhysicalSide.TOP else bottom_z
                ink_tree = STRtree([shapely.box(*shape_bbox(s)) for s in clipped_ink])
                bores: list[StepShape2D] = []
                for cut in cuts:
                    if cut.filled or cut.low > z + 1e-9 or cut.high < z - 1e-9:
                        continue
                    if len(ink_tree.query(shapely.box(*shape_bbox(cut.shape)))) > 0:
                        bores.append(cut.shape)
                if bores:
                    exposed = board_intersect(bores, openings)
                    clipped_ink = board_difference(clipped_ink, exposed)
            shapes = clipped_ink
        else:
            shapes = board_difference(emitted_profile, openings)
        color, opacity = _surface_style(self.view, side.fab_side(), silk, self.options)
        name = f"{section.name}__{face}_{'silk' if silk else 'mask'}"
        return (shapes, color, opacity, name)


def _clip_copper_to_slab(
    ink: list[StepShape2D],
    slab: PhysicalSlab,
    slab_geom: shapely.Geometry | None = None,
) -> list[StepShape2D]:
    """Clip copper shapes to a slab while keeping untouched circular disks/annuli exact."""
    if not ink or not slab.shapes:
        return []
    if slab_geom is None:
        slab_geom = shapes_union_geom(slab.shapes)
        shapely.prepare(slab_geom)
    if slab_geom.is_empty:
        return []
    preserved: list[StepShape2D] = []
    to_clip: list[StepShape2D] = []
    for s in ink:
        if isinstance(s, (StepDisk, StepAnnulus)) and slab_geom.covers(step_shape_to_shapely(s)):
            preserved.append(s)
        else:
            to_clip.append(s)
    if not to_clip:
        return preserved
    clipped = shapely_to_step_shapes(shapes_union_geom(to_clip).intersection(slab_geom))
    return [*preserved, *clipped]


def _emit_via_barrels(
    section: _Section,
    cuts: list[_Cut],
    copper_color: RgbColor,
    sec_index: int,
    bodies: list[PhysicalBody],
) -> None:
    by_span: dict[tuple[int, int], list[StepShape2D]] = {}
    for cut in cuts:
        if not cut.plated or cut.high <= cut.low + 1e-6:
            continue
        span_key = (round(cut.low * 1e6), round(cut.high * 1e6))
        if isinstance(cut.shape, StepDisk):
            outer_r = cut.shape.radius + VIA_BARREL_WALL_MM
            inner_r = cut.shape.radius
            barrel: StepShape2D = StepAnnulus(
                cx=cut.shape.cx, cy=cut.shape.cy, outer_radius=outer_r, inner_radius=inner_r
            )
            by_span.setdefault(span_key, []).append(barrel)
        else:
            g = step_shape_to_shapely(cut.shape)
            ring = g.buffer(VIA_BARREL_WALL_MM, quad_segs=12).difference(g)
            by_span.setdefault(span_key, []).extend(shapely_to_step_shapes(ring))
    for idx, ((z0_k, z1_k), shapes) in enumerate(sorted(by_span.items())):
        if not shapes:
            continue
        bodies.append(
            PhysicalBody(
                body=StepBody(
                    name=f"{section.name}__via_barrels_{idx}",
                    color_rgb=copper_color,
                    z0_mm=z0_k * 1e-6,
                    z1_mm=z1_k * 1e-6,
                    shapes=tuple(shapes),
                ),
                physical_layer=PhysicalLayer(
                    section=sec_index,
                    material=PhysicalMaterial(PhysicalMaterialKind.VIA_BARREL),
                ),
            )
        )


def _warn_missing_backdrill_contours(
    view: FabView,
    exclude_copies: frozenset[str],
    warnings: list[str],
) -> None:
    enlarged_backdrills = {
        h.id
        for h in view.holes()
        if h.role == "backdrill" and not _copy_excluded(getattr(h, "copy", None), exclude_copies)
    }
    for hole in view.holes():
        if _copy_excluded(getattr(hole, "copy", None), exclude_copies):
            continue
        if not _is_set(hole.backdrills):
            continue
        for bd in hole.backdrills:
            face = "top" if bd.face == "top" else "bottom"
            bd_id = f"{hole.id}.backdrill.{face}"
            if bd_id not in enlarged_backdrills:
                warnings.append(
                    f"{bd_id}: no enlarged tool contour for the backdrill to {bd.stop_key}. "
                    "The original hole is present."
                )


def _collect_copper_elevations(section: _Section) -> dict[str, tuple[float, float]]:
    copper_elevations: dict[str, tuple[float, float]] = {}
    for r in section.rows:
        if (
            r.material is not None
            and r.material.kind == PhysicalMaterialKind.COPPER
            and r.source is not None
            and _is_set(r.source.layer_key)
            and r.source.layer_key is not None
        ):
            copper_elevations[r.source.layer_key] = (r.z0, r.z1)
    return copper_elevations


def _row_body_color(
    sec: _Section,
    src: fv.FabStackRow,
    *,
    is_copper: bool,
    copper_rgb: RgbColor,
) -> RgbColor:
    if is_copper:
        return copper_rgb
    override_hex = None
    if sec.sub is not None and _is_set(sec.sub.colours) and sec.sub.colours:
        for entry in sec.sub.colours:
            if entry.row == src.id:
                override_hex = entry.colour
                break
    row_hex = override_hex or (src.colour if _is_set(src.colour) else None)
    return parse_hex_color(row_hex, COLOR_SUBSTRATE_DEFAULT)


def _emit_row_slab_bodies(
    *,
    sec_idx: int,
    sec: _Section,
    row: _Row,
    src: fv.FabStackRow,
    is_copper: bool,
    color: RgbColor,
    phys_layer: PhysicalLayer,
    ink: list[StepShape2D] | None,
    slabs: list[PhysicalSlab],
    slab_geoms: dict[int, shapely.Geometry],
    filled_cuts: list[_Cut],
    cut_drills: bool,
    surfaces_only: bool,
    bodies: list[PhysicalBody],
) -> None:
    for slab_idx, slab in enumerate(slabs):
        low = max(row.z0, slab.z0_mm)
        high = min(row.z1, slab.z1_mm)
        if high - low < 1e-9:
            continue
        if is_copper:
            mid = 0.5 * (low + high)
            plugs = [c.shape for c in filled_cuts if c.low < mid < c.high]
            if plugs and cut_drills:
                filling = board_intersect(slab.shapes, plugs)
                if filling:
                    bodies.append(
                        PhysicalBody(
                            body=StepBody(
                                name=f"{sec.name}__{src.name} via fill",
                                color_rgb=COLOR_SUBSTRATE_DEFAULT,
                                z0_mm=low,
                                z1_mm=high,
                                shapes=tuple(filling),
                            ),
                            physical_layer=PhysicalLayer(
                                section=sec_idx,
                                material=PhysicalMaterial(PhysicalMaterialKind.SUBSTRATE),
                            ),
                        )
                    )
            if ink is None:
                continue
            slab_geom = slab_geoms.get(slab_idx)
            if slab_geom is None:
                slab_geom = shapes_union_geom(slab.shapes)
                shapely.prepare(slab_geom)
                slab_geoms[slab_idx] = slab_geom
            shapes = _clip_copper_to_slab(ink, slab, slab_geom)
        else:
            if surfaces_only:
                continue
            shapes = list(slab.shapes)
        if shapes:
            bodies.append(
                PhysicalBody(
                    body=StepBody(
                        name=f"{sec.name}__{src.name}",
                        color_rgb=color,
                        z0_mm=low,
                        z1_mm=high,
                        shapes=tuple(shapes),
                    ),
                    physical_layer=phys_layer,
                )
            )


def _emit_section_bodies(
    *,
    sec_idx: int,
    sec: _Section,
    primary_section: _Section,
    view: FabView,
    origin: StepPoint2D,
    options: BoardArtwork,
    artwork: _ArtworkCache,
    copper_rgb: RgbColor,
    pf: PanelFilter,
    cut_drills: bool,
    surfaces_only: bool,
    warnings: list[str],
    bodies: list[PhysicalBody],
) -> PhysicalSection:
    stock_low, stock_high = sec.stock_bounds()
    copper_low, copper_high = sec.copper_bounds()
    emitted_profile = (
        board_difference(sec.profile, list(pf.subtract_profiles))
        if pf.subtract_profiles
        else list(sec.profile)
    )
    if not emitted_profile:
        return PhysicalSection(
            name=sec.name,
            profile=list(sec.profile),
            bottom_mm=copper_low,
            top_mm=copper_high,
            slabs=[],
        )
    cuts = _collect_cuts(view, origin, sec, primary_section, warnings, pf.exclude_copies)
    slabs = _build_slabs(emitted_profile, stock_low, stock_high, cuts, cut_drills=cut_drills)
    phys_sec = PhysicalSection(
        name=sec.name,
        profile=list(sec.profile),
        bottom_mm=copper_low,
        top_mm=copper_high,
        slabs=slabs,
    )
    filled_cuts = [c for c in cuts if c.filled]
    slab_geoms: dict[int, shapely.Geometry] = {}

    for row in sec.rows:
        if row.z1 <= row.z0 + 1e-9 or row.material is None:
            continue
        mat = row.material
        phys_layer = PhysicalLayer(section=sec_idx, material=mat)
        if mat.kind in (PhysicalMaterialKind.SOLDER_MASK, PhysicalMaterialKind.SILKSCREEN):
            film = artwork.film(mat, sec, emitted_profile, cuts)
            if film is not None and film[0]:
                f_shapes, f_rgb, f_alpha, f_name = film
                bodies.append(
                    PhysicalBody(
                        body=StepBody(
                            name=f_name,
                            color_rgb=f_rgb,
                            opacity=f_alpha,
                            z0_mm=row.z0,
                            z1_mm=row.z1,
                            shapes=tuple(f_shapes),
                        ),
                        physical_layer=phys_layer,
                    )
                )
            continue

        src = row.source
        if src is None:
            continue
        is_copper = mat.kind == PhysicalMaterialKind.COPPER
        color = _row_body_color(sec, src, is_copper=is_copper, copper_rgb=copper_rgb)
        ink = None
        if is_copper:
            ckey = artwork.copper_key(row)
            if ckey is not None:
                ink = artwork.shapes(ckey, "copper")
        _emit_row_slab_bodies(
            sec_idx=sec_idx,
            sec=sec,
            row=row,
            src=src,
            is_copper=is_copper,
            color=color,
            phys_layer=phys_layer,
            ink=ink,
            slabs=slabs,
            slab_geoms=slab_geoms,
            filled_cuts=filled_cuts,
            cut_drills=cut_drills,
            surfaces_only=surfaces_only,
            bodies=bodies,
        )

    if options.via_barrels and cut_drills and not surfaces_only:
        _emit_via_barrels(sec, cuts, copper_rgb, sec_idx, bodies)
    return phys_sec


def _build_physical_board(
    view: FabView,
    options: BoardArtwork,
    *,
    surfaces_only: bool,
    panel_filter: PanelFilter | None = None,
) -> PhysicalBoard:
    pf = panel_filter or PanelFilter()
    origin = (nm_f(view.board().origin.x), nm_f(view.board().origin.y))
    warnings: list[str] = []

    _warn_missing_backdrill_contours(view, pf.exclude_copies, warnings)

    outline = _board_profile_shapes(view, origin)
    sections = _build_sections(view, outline, origin, warnings)
    artwork = _ArtworkCache(
        view, origin, options, surfaces_only=surfaces_only, exclude_copies=pf.exclude_copies
    )

    appearance = view.appearance()
    copper_rgb = parse_hex_color(
        appearance.copper.colour
        if appearance is not None and _is_set(appearance.copper) and appearance.copper is not None
        else None,
        COLOR_COPPER,
    )
    copper_elevations = _collect_copper_elevations(sections[0])

    physical_sections: list[PhysicalSection] = []
    bodies: list[PhysicalBody] = []
    cut_drills = options.drills == "cut"

    for sec_idx, sec in enumerate(sections):
        physical_sections.append(
            _emit_section_bodies(
                sec_idx=sec_idx,
                sec=sec,
                primary_section=sections[0],
                view=view,
                origin=origin,
                options=options,
                artwork=artwork,
                copper_rgb=copper_rgb,
                pf=pf,
                cut_drills=cut_drills,
                surfaces_only=surfaces_only,
                warnings=warnings,
                bodies=bodies,
            )
        )

    return PhysicalBoard(
        bodies=bodies,
        sections=physical_sections,
        warnings=warnings,
        _copper_elevations=copper_elevations,
    )


def physical_board(
    view: FabView,
    options: BoardArtwork | None = None,
    *,
    panel_filter: PanelFilter | None = None,
) -> PhysicalBoard:
    """Build the full physical 3D board (substrate, copper, masks, silkscreen, optional via barrels)."""
    return _build_physical_board(
        view, options or BoardArtwork(), surfaces_only=False, panel_filter=panel_filter
    )


def physical_board_surfaces(
    view: FabView,
    options: BoardArtwork | None = None,
    *,
    panel_filter: PanelFilter | None = None,
) -> PhysicalBoard:
    """Build only the exterior board surfaces (outer copper, solder mask, silkscreen) and drilled slabs."""
    return _build_physical_board(
        view, options or BoardArtwork(), surfaces_only=True, panel_filter=panel_filter
    )


__all__ = [
    "BoardArtwork",
    "PanelFilter",
    "PhysicalBoard",
    "PhysicalBody",
    "PhysicalLayer",
    "PhysicalMaterial",
    "PhysicalMaterialKind",
    "PhysicalSection",
    "PhysicalSide",
    "PhysicalSlab",
    "physical_board",
    "physical_board_surfaces",
    "transform_step_shape",
]
