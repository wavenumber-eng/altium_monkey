"""Core mechanical-layer baking engine for FabView virtual layers.

Bakes on-demand ``FabView`` virtual layers (cutouts, Pin 1 / polarity markers,
diode/capacitor/inductor/resistor orientation glyphs, Geometer STEP HLR
assembly outlines, fitted assembly designators, and pad designator labels)
directly onto configurable Altium mechanical layers on:

- ``.PcbDoc`` boards (:func:`bake_virtual_layers_to_pcbdoc`), preserving
  component ownership (``component_index``) for component-scoped layers,
  grouping board-level ``CUTOUTS`` into a named Altium User Union, grouping
  free ``ASSEMBLY_DESIGNATORS_*`` primitives into per-component User Unions
  without clobbering pre-authored unions, configuring mechanical layer display
  names and top/bottom mirror pairs, and supporting idempotent wipe & refresh.
- ``.PcbLib`` footprint libraries (:func:`bake_virtual_layers_to_pcblib`),
  baking component outlines (including embedded STEP HLR), Pin 1 markers, pad
  labels, and family layers cleanly onto each footprint with idempotent clear
  and reload fidelity.
"""

from __future__ import annotations

import copy
import math
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal, cast

from altium_monkey.altium_pcb_embedded_model_compose import (
    collect_pcblib_embedded_model_entries,
)
from altium_monkey.altium_pcb_enums import (
    PcbGuidType,
    PcbLayer,
    PcbTextJustification,
    PcbTextKind,
)
from altium_monkey.altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerRef,
    resolve_pcb_primitive_layer_state,
)
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArc,
    PlacedArea,
    PlacedCapsule,
    PlacedDisk,
    PlacedItem,
    PlacedLand,
    PlacedOutline,
    PlacedPiece,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
)

from altium_monkey.fab_view_contracts.generated import FabDiagnostic

from ._assembly import FittedDesignator, fit_assembly_designators
from ._params import VirtualDiagnosticCollector
from ._text import DEFAULT_STROKE_WIDTH_RATIO
from ._types import (
    AssemblyHlrCache,
    HlrProjectedGeometry,
    VirtualLayerOptions,
    VirtualLayerResult,
    canonical_virtual_layer_key,
    virtual_layer_spec,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_pcblib import AltiumPcbFootprint, AltiumPcbLib
    from altium_monkey.fab.view.queries import FabView

NM_PER_MIL = 25_400.0
_COMP_ID_RE = re.compile(r"^component\.(\d+)$")
_VIRTUAL_DESIGNATOR_UNION_PREFIX = "Virtual_Designators_"

_DEFAULT_MECHANICAL_NAMES: dict[str, str] = {
    "CUTOUTS": "Virtual Cutouts",
    "PIN1_TOP": "Virtual Pin 1 Top",
    "PIN1_BOTTOM": "Virtual Pin 1 Bottom",
    "DIODES_TOP": "Virtual Diodes Top",
    "DIODES_BOTTOM": "Virtual Diodes Bottom",
    "CAPACITORS_TOP": "Virtual Capacitors Top",
    "CAPACITORS_BOTTOM": "Virtual Capacitors Bottom",
    "INDUCTORS_TOP": "Virtual Inductors Top",
    "INDUCTORS_BOTTOM": "Virtual Inductors Bottom",
    "RESISTORS_TOP": "Virtual Resistors Top",
    "RESISTORS_BOTTOM": "Virtual Resistors Bottom",
    "ASSEMBLY_OUTLINES_TOP": "Virtual Assembly Outlines Top",
    "ASSEMBLY_OUTLINES_BOTTOM": "Virtual Assembly Outlines Bottom",
    "ASSEMBLY_DESIGNATORS_TOP": "Virtual Assembly Designators Top",
    "ASSEMBLY_DESIGNATORS_BOTTOM": "Virtual Assembly Designators Bottom",
    "PAD_LABELS_TOP": "Virtual Pad Labels Top",
    "PAD_LABELS_BOTTOM": "Virtual Pad Labels Bottom",
}

_COMPONENT_OWNED_VIRTUAL_KEYS: frozenset[str] = frozenset(
    {
        "PIN1_TOP",
        "PIN1_BOTTOM",
        "DIODES_TOP",
        "DIODES_BOTTOM",
        "CAPACITORS_TOP",
        "CAPACITORS_BOTTOM",
        "INDUCTORS_TOP",
        "INDUCTORS_BOTTOM",
        "RESISTORS_TOP",
        "RESISTORS_BOTTOM",
        "ASSEMBLY_OUTLINES_TOP",
        "ASSEMBLY_OUTLINES_BOTTOM",
        "PAD_LABELS_TOP",
        "PAD_LABELS_BOTTOM",
    }
)

_DESIGNATOR_VIRTUAL_KEYS: frozenset[str] = frozenset(
    {
        "ASSEMBLY_DESIGNATORS_TOP",
        "ASSEMBLY_DESIGNATORS_BOTTOM",
    }
)

_TOP_BOTTOM_VIRTUAL_PAIRS: tuple[tuple[str, str], ...] = (
    ("PIN1_TOP", "PIN1_BOTTOM"),
    ("DIODES_TOP", "DIODES_BOTTOM"),
    ("CAPACITORS_TOP", "CAPACITORS_BOTTOM"),
    ("INDUCTORS_TOP", "INDUCTORS_BOTTOM"),
    ("RESISTORS_TOP", "RESISTORS_BOTTOM"),
    ("ASSEMBLY_OUTLINES_TOP", "ASSEMBLY_OUTLINES_BOTTOM"),
    ("ASSEMBLY_DESIGNATORS_TOP", "ASSEMBLY_DESIGNATORS_BOTTOM"),
    ("PAD_LABELS_TOP", "PAD_LABELS_BOTTOM"),
)


@dataclass(frozen=True, slots=True)
class MechanicalLayerTarget:
    """Target Altium mechanical layer metadata for one baked virtual layer."""

    layer: str
    name: str | None = None
    pair_with: str | None = None


@dataclass(frozen=True, slots=True)
class BakeVirtualLayersOptions:
    """Options controlling mechanical-layer baking on ``.PcbDoc`` and ``.PcbLib``."""

    layer_map: Mapping[str, str | MechanicalLayerTarget]
    virtual_options: VirtualLayerOptions = field(default_factory=VirtualLayerOptions)
    clear_existing: bool = True
    clear_only: bool = False
    remove_cleared_layers: bool = True
    set_layer_names: bool = True
    set_layer_pairs: bool = True
    cutouts_union_name: str = "Virtual_Cutouts"
    union_designators_with_component: bool = True
    designator_mode: Literal["strokes", "native_text"] = "strokes"
    circle_segments: int = 24
    min_stroke_width_mils: float = 0.5


@dataclass(frozen=True, slots=True)
class BakeLayerReport:
    """Per-layer counts produced by a mechanical-layer baking pass."""

    virtual_key: str
    mechanical_layer: str
    cleared: int
    tracks: int
    arcs: int
    regions: int
    texts: int
    skipped: int
    unions_created: int


@dataclass(frozen=True, slots=True)
class MechanicalLayerCollision:
    """Existing non-virtual geometry occupying a target mechanical layer."""

    virtual_key: str
    mechanical_layer: str
    current_name: str
    total_primitives: int
    counts_by_kind: Mapping[str, int]
    has_component_bodies: bool = False


@dataclass(frozen=True, slots=True)
class BakeVirtualLayersReport:
    """Summary returned by :func:`bake_virtual_layers_to_pcbdoc` and :func:`bake_virtual_layers_to_pcblib`."""

    target_kind: Literal["pcbdoc", "pcblib"]
    target_path: str | None
    layers: tuple[BakeLayerReport, ...]
    total_cleared: int
    total_written: int
    unions_created: int
    footprints_processed: int
    warnings: tuple[str, ...]
    layers_removed: tuple[str, ...] = ()
    diagnostics: tuple[FabDiagnostic, ...] = ()


@dataclass(frozen=True, slots=True)
class _ResolvedTarget:
    virtual_key: str
    mechanical_layer: str
    display_name: str | None
    pair_with: str | None


class _MemoryHlrCache:
    """In-memory Geometer STEP HLR cache reused across footprints in a PcbLib."""

    def __init__(self) -> None:
        self._store: dict[
            tuple[str, Literal["top", "bottom"], tuple[float, ...]],
            HlrProjectedGeometry,
        ] = {}

    def load(
        self,
        model_hash: str,
        side: Literal["top", "bottom"],
        pose_signature: tuple[float, ...],
    ) -> HlrProjectedGeometry | None:
        return self._store.get((model_hash, side, pose_signature))

    def store(
        self,
        model_hash: str,
        side: Literal["top", "bottom"],
        pose_signature: tuple[float, ...],
        geometry: HlrProjectedGeometry,
    ) -> None:
        self._store[(model_hash, side, pose_signature)] = geometry


def _nm_to_mil(value_nm: float) -> float:
    return float(value_nm) / NM_PER_MIL


def _normalize_mechanical_layer_token(raw: str | int | PcbLayer) -> str:
    """Normalize a mechanical layer selector (``MECHANICAL12``, ``Mechanical 12``, ``GM12``, ``12``)."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return PcbLayerRef.mechanical(raw).token
    if isinstance(raw, PcbLayer):
        ref = PcbLayerRef.from_legacy(raw)
        if ref.family != PcbLayerFamily.MECHANICAL:
            raise ValueError(f"target layer {raw!r} is not a mechanical layer")
        return ref.token
    cleaned = str(raw).strip()
    if not cleaned:
        raise ValueError("target mechanical layer must not be empty")
    upper = cleaned.lstrip(".").upper().replace(" ", "")
    if upper.startswith("GM") and upper[2:].isdigit():
        return PcbLayerRef.mechanical(int(upper[2:])).token
    if upper.isdigit():
        return PcbLayerRef.mechanical(int(upper)).token
    ref = PcbLayerRef.parse(cleaned)
    if ref.family != PcbLayerFamily.MECHANICAL:
        raise ValueError(
            f"target layer {raw!r} ({ref.token}) is not a mechanical layer"
        )
    return ref.token


def _resolve_layer_map(
    options: BakeVirtualLayersOptions,
) -> tuple[_ResolvedTarget, ...]:
    """Validate and resolve ``options.layer_map`` keys (supporting aliases) and targets."""
    if not options.layer_map:
        return ()
    resolved: list[_ResolvedTarget] = []
    seen_virtual: dict[str, str] = {}
    for raw_key, raw_target in options.layer_map.items():
        canonical = canonical_virtual_layer_key(raw_key)
        if canonical is None:
            # Raises descriptive ValueError listing supported canonical keys.
            virtual_layer_spec(raw_key)
            assert False  # pragma: no cover
        if isinstance(raw_target, MechanicalLayerTarget):
            mech_token = _normalize_mechanical_layer_token(raw_target.layer)
            display_name = raw_target.name
            pair_with = (
                _normalize_mechanical_layer_token(raw_target.pair_with)
                if raw_target.pair_with is not None
                else None
            )
        else:
            mech_token = _normalize_mechanical_layer_token(raw_target)
            display_name = None
            pair_with = None

        if canonical in seen_virtual:
            if seen_virtual[canonical] != mech_token:
                raise ValueError(
                    f"conflicting mechanical layers for virtual key {canonical!r}: "
                    f"{seen_virtual[canonical]!r} vs {mech_token!r}"
                )
            continue
        seen_virtual[canonical] = mech_token

        if display_name is None and options.set_layer_names:
            display_name = _DEFAULT_MECHANICAL_NAMES.get(
                canonical, f"Virtual {virtual_layer_spec(canonical).name}"
            )
        resolved.append(
            _ResolvedTarget(
                virtual_key=canonical,
                mechanical_layer=mech_token,
                display_name=display_name,
                pair_with=pair_with,
            )
        )
    return tuple(resolved)


def _mechanical_pairs_to_configure(
    targets: tuple[_ResolvedTarget, ...],
    *,
    auto_pair: bool,
) -> list[tuple[str, str]]:
    by_virtual = {t.virtual_key: t.mechanical_layer for t in targets}
    pairs: list[tuple[str, str]] = []
    seen: set[frozenset[str]] = set()

    def _add(a: str, b: str) -> None:
        if a == b:
            return
        key = frozenset((a, b))
        if key not in seen:
            seen.add(key)
            pairs.append((a, b))

    for target in targets:
        if target.pair_with is not None:
            _add(target.mechanical_layer, target.pair_with)

    if auto_pair:
        for top_key, bot_key in _TOP_BOTTOM_VIRTUAL_PAIRS:
            top_layer = by_virtual.get(top_key)
            bot_layer = by_virtual.get(bot_key)
            if top_layer is not None and bot_layer is not None:
                _add(top_layer, bot_layer)

    return pairs


def _sample_circle_mils(
    cx_mils: float, cy_mils: float, radius_mils: float, segments: int
) -> list[tuple[float, float]]:
    count = max(8, int(segments))
    return [
        (
            cx_mils + radius_mils * math.cos(math.tau * i / count),
            cy_mils + radius_mils * math.sin(math.tau * i / count),
        )
        for i in range(count)
    ]


def _sample_placed_ring_mils(
    pieces: tuple[PlacedPiece, ...], circle_segments: int
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    step_angle = math.tau / max(8, int(circle_segments))
    for piece in pieces:
        if isinstance(piece, PlacedArc):
            steps = max(4, math.ceil(abs(piece.sweep) / step_angle))
            for step in range(steps):
                pt = piece.point_at(step / steps)
                mil_pt = (_nm_to_mil(pt[0]), _nm_to_mil(pt[1]))
                if not out or math.dist(out[-1], mil_pt) > 1e-5:
                    out.append(mil_pt)
        else:
            mil_pt = (_nm_to_mil(piece[0]), _nm_to_mil(piece[1]))
            if not out or math.dist(out[-1], mil_pt) > 1e-5:
                out.append(mil_pt)
    if len(out) >= 2 and math.dist(out[0], out[-1]) <= 1e-5:
        out.pop()
    return out


def _shape_to_region_rings_mils(
    shape: PlacedShape, circle_segments: int
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]] | None:
    if isinstance(shape, PlacedDisk):
        outer_r = _nm_to_mil(shape.radius)
        if outer_r <= 1e-4:
            return None
        cx, cy = _nm_to_mil(shape.center[0]), _nm_to_mil(shape.center[1])
        outer = _sample_circle_mils(cx, cy, outer_r, circle_segments)
        holes: list[list[tuple[float, float]]] = []
        if 0.0 < shape.hole < shape.radius:
            inner_r = _nm_to_mil(shape.hole)
            if inner_r > 1e-4:
                holes.append(_sample_circle_mils(cx, cy, inner_r, circle_segments))
        return outer, holes

    if isinstance(shape, PlacedRect):
        outer = [(_nm_to_mil(pt[0]), _nm_to_mil(pt[1])) for pt in shape.corners]
        return (outer, []) if len(outer) >= 3 else None

    if isinstance(shape, PlacedCapsule):
        if shape.radius <= 1.0:
            return None
        angle = math.atan2(shape.end[1] - shape.start[1], shape.end[0] - shape.start[0])
        ring: tuple[PlacedPiece, ...] = (
            PlacedArc(shape.end, shape.radius, angle - 0.5 * math.pi, math.pi),
            PlacedArc(shape.start, shape.radius, angle + 0.5 * math.pi, math.pi),
        )
        outer = _sample_placed_ring_mils(ring, circle_segments)
        return (outer, []) if len(outer) >= 3 else None

    assert isinstance(shape, PlacedOutline)
    outer = _sample_placed_ring_mils(shape.pieces, circle_segments)
    if len(outer) < 3:
        return None
    holes = []
    for hole_pieces in shape.holes:
        h_pts = _sample_placed_ring_mils(hole_pieces, circle_segments)
        if len(h_pts) >= 3:
            holes.append(h_pts)
    return outer, holes


def _stroke_geometry_mils(
    stroke: PlacedStroke, min_stroke_width_mils: float
) -> tuple[Literal["track", "arc", "skip"], tuple[object, ...]]:
    width_mils = max(_nm_to_mil(stroke.width), float(min_stroke_width_mils))
    p0 = (_nm_to_mil(stroke.start[0]), _nm_to_mil(stroke.start[1]))
    p1 = (_nm_to_mil(stroke.end[0]), _nm_to_mil(stroke.end[1]))

    if stroke.center is not None:
        center = (_nm_to_mil(stroke.center[0]), _nm_to_mil(stroke.center[1]))
        radius = math.hypot(p0[0] - center[0], p0[1] - center[1])
        if radius <= 1e-4:
            return "skip", ()
        if (
            math.dist(stroke.start, stroke.end) <= COINCIDENT_NM
            or math.dist(p0, p1) <= 1e-4
        ):
            start_deg, end_deg = 0.0, 360.0
        else:
            a0 = math.degrees(math.atan2(p0[1] - center[1], p0[0] - center[0])) % 360.0
            a1 = math.degrees(math.atan2(p1[1] - center[1], p1[0] - center[0])) % 360.0
            # Altium arcs sweep counter-clockwise from start_angle to end_angle.
            if stroke.clockwise:
                start_deg, end_deg = a1, a0
            else:
                start_deg, end_deg = a0, a1
        return "arc", (center, radius, start_deg, end_deg, width_mils)

    if math.dist(p0, p1) <= 1e-4:
        return "skip", ()
    return "track", (p0, p1, width_mils)


def _item_owner_comp_id(item: PlacedItem, result: VirtualLayerResult) -> str | None:
    direct = result.owners.get(item.id)
    if direct is not None:
        return direct
    # Fallback for externally constructed VirtualLayerResult without owners populated.
    if item.id:
        for part in item.id.split("."):
            if part == "component":
                break
        match = re.search(r"(?:^|\.)(component\.\d+)(?:\.|$)", item.id)
        if match is not None:
            return match.group(1)
    return None


def _build_comp_id_to_index(view: FabView, pcbdoc: AltiumPcbDoc) -> dict[str, int]:
    """Map ``FabComponent.id`` deterministically to its ``pcbdoc.components`` index."""
    by_designator: dict[str, int] = {}
    for idx, comp in enumerate(pcbdoc.components):
        des = comp.designator.strip()
        if des:
            by_designator.setdefault(des.casefold(), idx)

    mapping: dict[str, int] = {}
    for placed_comp in view.placements():
        match = _COMP_ID_RE.match(placed_comp.id)
        if match is not None:
            idx = int(match.group(1))
            if 0 <= idx < len(pcbdoc.components):
                if (
                    pcbdoc.components[idx].designator.strip().casefold()
                    == placed_comp.designator.strip().casefold()
                ):
                    mapping[placed_comp.id] = idx
                    continue
        des = placed_comp.designator.strip().casefold()
        if des in by_designator:
            mapping[placed_comp.id] = by_designator[des]
    return mapping


def _drop_guid_rows_batch(
    builder: object,
    type_id: PcbGuidType,
    removed_indices: set[int],
    original_length: int,
) -> None:
    """Drop and reindex ``PrimitiveGuids`` rows for ``removed_indices`` in one O(N) pass."""
    if not removed_indices:
        return
    from altium_monkey.altium_pcbdoc_builder import PcbDocBuilder

    b = cast(PcbDocBuilder, builder)
    authored_positions = [
        at
        for at, (held_type, _) in enumerate(b._authored_primitive_guids)
        if held_type == type_id
    ]
    saved_count = original_length - len(authored_positions)

    # 1. Drop authored GUID rows whose index falls in [saved_count, original_length).
    authored_to_drop = {
        authored_positions[idx - saved_count]
        for idx in removed_indices
        if idx >= saved_count and (idx - saved_count) < len(authored_positions)
    }
    if authored_to_drop:
        b._authored_primitive_guids = [
            entry
            for at, entry in enumerate(b._authored_primitive_guids)
            if at not in authored_to_drop
        ]
        b._authored_guid_counts[type_id] = max(
            0, b._authored_guid_counts.get(type_id, 0) - len(authored_to_drop)
        )

    # 2. Drop and compact saved GUID rows whose index < saved_count in one O(N) pass.
    saved_removed = sorted(idx for idx in removed_indices if idx < saved_count)
    if saved_removed and b.primitive_guids_data.records:
        saved_removed_set = set(saved_removed)
        # Build prefix-sum remap: old_index -> new_index
        remap: dict[int, int] = {}
        shift = 0
        for old_idx in range(saved_count):
            if old_idx in saved_removed_set:
                shift += 1
            elif shift:
                remap[old_idx] = old_idx - shift
        kept_records = []
        for rec in b.primitive_guids_data.records:
            if rec.type_id != type_id:
                kept_records.append(rec)
                continue
            rec_idx = int(rec.index)
            if rec_idx in saved_removed_set:
                continue
            new_idx = remap.get(rec_idx, rec_idx)
            kept_records.append(
                replace(rec, index=new_idx) if new_idx != rec_idx else rec
            )
        b.primitive_guids_data = replace(
            b.primitive_guids_data, records=tuple(kept_records)
        )


def _primitive_layer_token(prim: object) -> str | None:
    """Resolve the canonical Altium layer token for a PCB primitive (including V7 regions)."""
    v7_field = "v7_layer" if hasattr(prim, "v7_layer") else None
    state = resolve_pcb_primitive_layer_state(prim, v7_layer_token_field=v7_field)
    return state.ref.token if state.ref is not None else None


def _clear_pcbdoc_regions(
    builder: object,
    target_tokens: set[str],
    cleared: dict[str, int],
) -> None:
    from altium_monkey.altium_pcbdoc_builder import PcbDocBuilder

    b = cast(PcbDocBuilder, builder)
    regions = getattr(b, "regions", None)
    sb_regions = getattr(b, "shapebased_regions", None)
    if not isinstance(regions, list) or not isinstance(sb_regions, list):
        return

    orig_len = len(regions)
    paired = orig_len == len(sb_regions)
    removed_region_indices: set[int] = set()
    kept_regions = []
    for idx, prim in enumerate(regions):
        token = _primitive_layer_token(prim)
        if token in target_tokens:
            removed_region_indices.add(idx)
            cleared[token] += 1
        else:
            kept_regions.append(prim)

    removed_any = bool(removed_region_indices)
    if removed_region_indices:
        _drop_guid_rows_batch(b, PcbGuidType.REGION, removed_region_indices, orig_len)
        regions[:] = kept_regions
        if paired:
            sb_regions[:] = [
                prim
                for idx, prim in enumerate(sb_regions)
                if idx not in removed_region_indices
            ]
    if not paired:
        kept_sb = []
        for prim in sb_regions:
            if _primitive_layer_token(prim) in target_tokens:
                removed_any = True
            else:
                kept_sb.append(prim)
        sb_regions[:] = kept_sb
    if removed_any:
        b._regions_dirty = True


def _clear_pcbdoc_virtual_state(
    pcbdoc: AltiumPcbDoc,
    target_tokens: set[str],
    *,
    cutouts_union_name: str,
) -> dict[str, int]:
    """Idempotently remove previously baked virtual unions and primitives on ``target_tokens``."""
    builder = pcbdoc._ensure_authoring_builder()

    # 1. Remove previously created virtual user unions in one pass without touching unrelated user unions.
    removed_union_indexes: set[int] = set()
    for user_union in pcbdoc.user_unions:
        if user_union.name == cutouts_union_name or user_union.name.startswith(
            _VIRTUAL_DESIGNATOR_UNION_PREFIX
        ):
            removed_union_indexes.add(user_union.union_index)
            for member in user_union.members:
                pcbdoc._set_user_union_member_ref(member, None)
    if removed_union_indexes:
        pcbdoc._set_union_name_records(
            tuple(
                record
                for record in pcbdoc.union_name_records
                if record.union_index not in removed_union_indexes
            )
        )

    cleared: dict[str, int] = {token: 0 for token in sorted(target_tokens)}

    # 2. Remove free AND component-owned primitives on target mechanical layers in O(N),
    #    keeping PcbDocBuilder dirty flags and PrimitiveGuids synchronized.
    single_collections: tuple[tuple[str, PcbGuidType, str | None], ...] = (
        ("tracks", PcbGuidType.TRACK, None),
        ("arcs", PcbGuidType.ARC, None),
        ("fills", PcbGuidType.FILL, "_fills_dirty"),
        ("texts", PcbGuidType.TEXT, "_texts_dirty"),
    )
    for attr, guid_type, dirty_flag in single_collections:
        items = getattr(builder, attr, None)
        if not isinstance(items, list):
            continue
        orig_len = len(items)
        removed_indices: set[int] = set()
        kept = []
        for idx, prim in enumerate(items):
            token = _primitive_layer_token(prim)
            if token in target_tokens:
                removed_indices.add(idx)
                cleared[token] += 1
            else:
                kept.append(prim)
        if removed_indices:
            _drop_guid_rows_batch(builder, guid_type, removed_indices, orig_len)
            items[:] = kept
            if dirty_flag is not None:
                setattr(builder, dirty_flag, True)

    # 3. Regions & ShapeBasedRegions stay paired on PcbDoc.
    _clear_pcbdoc_regions(builder, target_tokens, cleared)

    pcbdoc._mirror_authoring_builder_state()
    return cleared


def _stroke_font_name_for_altium(stroke_font: str) -> str:
    if stroke_font == "sans_serif":
        return "sans-serif"
    if stroke_font == "serif":
        return "serif"
    return "default"


def _bake_item_to_builder(
    builder: object,
    item: PlacedItem,
    layer_token: str,
    *,
    component_index: int | None,
    circle_segments: int,
    min_stroke_width_mils: float,
) -> tuple[Literal["track", "arc", "region", "skip"], object | None]:
    from altium_monkey.altium_pcbdoc_builder import PcbDocBuilder

    b = cast(PcbDocBuilder, builder)
    if isinstance(item, PlacedStroke):
        kind, args = _stroke_geometry_mils(item, min_stroke_width_mils)
        if kind == "track":
            p0, p1, width_mils = cast(
                tuple[tuple[float, float], tuple[float, float], float], args
            )
            b.add_track(
                start_mils=p0,
                end_mils=p1,
                width_mils=width_mils,
                layer=layer_token,
                component_index=component_index,
            )
            return "track", b.tracks[-1]
        if kind == "arc":
            center, radius, start_deg, end_deg, width_mils = cast(
                tuple[tuple[float, float], float, float, float, float], args
            )
            b.add_arc(
                center_mils=center,
                radius_mils=radius,
                start_angle=start_deg,
                end_angle=end_deg,
                width_mils=width_mils,
                layer=layer_token,
                component_index=component_index,
            )
            return "arc", b.arcs[-1]
        return "skip", None

    if isinstance(item, (PlacedArea, PlacedLand)):
        rings = _shape_to_region_rings_mils(item.shape, circle_segments)
        if rings is None:
            return "skip", None
        outer, holes = rings
        b.add_region(
            outline_points_mils=outer,
            hole_points_mils=holes or None,
            layer=layer_token,
            component_index=component_index,
        )
        return "region", b.regions[-1]

    return "skip", None


def _bake_native_designator_to_builder(
    builder: object,
    fitted: FittedDesignator,
    layer_token: str,
    options: VirtualLayerOptions,
    *,
    min_stroke_width_mils: float,
) -> object:
    from altium_monkey.altium_pcbdoc_builder import PcbDocBuilder

    b = cast(PcbDocBuilder, builder)
    height_mils = max(_nm_to_mil(fitted.height_nm), 1.0)
    stroke_width_mils = max(
        height_mils * DEFAULT_STROKE_WIDTH_RATIO, float(min_stroke_width_mils)
    )
    font_kind = "truetype" if options.font_mode == "truetype" else "stroke"
    b.add_text(
        text=fitted.ref,
        position_mils=(
            _nm_to_mil(fitted.center_nm[0]),
            _nm_to_mil(fitted.center_nm[1]),
        ),
        height_mils=height_mils,
        layer=layer_token,
        rotation_degrees=fitted.angle_deg,
        stroke_width_mils=stroke_width_mils,
        font_kind=font_kind,
        stroke_font_type=_stroke_font_name_for_altium(options.stroke_font),
        font_name=options.font_family,
        bold=options.font_bold,
        is_mirrored=fitted.mirror_x,
        text_justification=int(PcbTextJustification.CENTER_CENTER),
        component_index=None,
    )
    return b.texts[-1]


def _disable_cleared_mechanical_layers(
    doc_or_lib: AltiumPcbDoc | AltiumPcbLib,
    targets: Sequence[_ResolvedTarget],
) -> tuple[str, ...]:
    """Hide emptied virtual mechanical layers and remove their ``MECHPAIR*`` entries.

    A layer is disabled (``MECHENABLED=FALSE``, ``USEDBYPRIMS=FALSE``, stripped
    from ``LAYERSET1/5``, removed from ``MECHPAIR*`` with contiguous compaction,
    and display name reset to ``Mechanical N``) only when it holds 0 remaining
    primitives across the entire document/library and its current display name
    is virtual-managed or default.
    """
    target_tokens = {t.mechanical_layer for t in targets}
    if not target_tokens:
        return ()

    if hasattr(doc_or_lib, "footprints"):
        remaining_counts = _count_pcblib_layer_primitives(
            cast("AltiumPcbLib", doc_or_lib), target_tokens, footprints=None
        )
    else:
        remaining_counts = _count_pcbdoc_layer_primitives(
            cast("AltiumPcbDoc", doc_or_lib), target_tokens
        )

    qualifying: list[tuple[str, int]] = []
    seen: set[str] = set()
    for target in targets:
        tok = target.mechanical_layer
        if tok in seen:
            continue
        seen.add(tok)
        if sum(remaining_counts.get(tok, {}).values()) > 0:
            continue
        mech_ref = PcbLayerRef.parse(tok)
        if mech_ref.number is None:
            continue
        default_name = f"Mechanical {mech_ref.number}"
        current_name = _current_mechanical_layer_name(doc_or_lib, tok).strip()
        if (
            current_name
            and current_name != default_name
            and not _is_virtual_managed_layer_name(current_name, target)
        ):
            continue
        qualifying.append((tok, mech_ref.number))

    if not qualifying:
        return ()

    doc_or_lib.remove_mechanical_layer_pairs_for([tok for tok, _ in qualifying])
    for tok, mech_num in qualifying:
        doc_or_lib.set_mechanical_layer(
            tok,
            name=f"Mechanical {mech_num}",
            enabled=False,
            used_by_prims=False,
        )
    return tuple(tok for tok, _ in qualifying)


def _configure_target_mechanical_layers(
    doc_or_lib: AltiumPcbDoc | AltiumPcbLib,
    targets: tuple[_ResolvedTarget, ...],
    options: BakeVirtualLayersOptions,
) -> None:
    for target in targets:
        if options.set_layer_names or target.display_name is not None:
            doc_or_lib.set_mechanical_layer(
                target.mechanical_layer,
                name=target.display_name,
                enabled=True,
            )
        else:
            doc_or_lib.set_mechanical_layer(target.mechanical_layer, enabled=True)

    for layer_a, layer_b in _mechanical_pairs_to_configure(
        targets, auto_pair=options.set_layer_pairs
    ):
        doc_or_lib.set_mechanical_layer_pair(layer_a, layer_b)


def _compute_view_virtual_layers(
    view: FabView,
    targets: Sequence[_ResolvedTarget],
    options: BakeVirtualLayersOptions,
    virtual_options: VirtualLayerOptions,
) -> tuple[dict[str, VirtualLayerResult], dict[str, tuple[FittedDesignator, ...]]]:
    computed_results: dict[str, VirtualLayerResult] = {}
    computed_native: dict[str, tuple[FittedDesignator, ...]] = {}
    for target in targets:
        if (
            options.designator_mode == "native_text"
            and target.virtual_key in _DESIGNATOR_VIRTUAL_KEYS
        ):
            side: Literal["top", "bottom"] = (
                "top" if target.virtual_key == "ASSEMBLY_DESIGNATORS_TOP" else "bottom"
            )
            computed_native[target.virtual_key] = fit_assembly_designators(
                view, side, virtual_options
            )
        else:
            computed_results[target.virtual_key] = cast(
                VirtualLayerResult,
                view.virtual_layer(target.virtual_key, virtual_options),
            )
    return computed_results, computed_native


def _bake_pcbdoc_target_layer(
    builder: object,
    target: _ResolvedTarget,
    *,
    layer_idx: int,
    cleared_count: int,
    computed_results: Mapping[str, VirtualLayerResult],
    computed_native_designators: Mapping[str, tuple[FittedDesignator, ...]],
    comp_id_to_index: Mapping[str, int],
    options: BakeVirtualLayersOptions,
    pending_cutout_unions: list[tuple[int, list[object]]],
    pending_designator_unions: list[tuple[int, dict[int, list[object]]]],
    warnings: list[str],
) -> dict[str, object]:
    vkey = target.virtual_key
    layer_token = target.mechanical_layer
    tracks = 0
    arcs = 0
    regions = 0
    texts = 0
    skipped = 0

    if vkey in computed_native_designators:
        mech_ref = PcbLayerRef.parse(layer_token)
        if mech_ref.number is not None and mech_ref.number > 16:
            warnings.append(
                f"designator_mode='native_text' on {layer_token}: native Altium "
                f"Texts6 records store 1-byte legacy layers (MECHANICAL1..16); "
                f"use MECHANICAL1..16 or designator_mode='strokes' for extended layers."
            )
        prims_by_comp: dict[int, list[object]] = {}
        for fitted in computed_native_designators[vkey]:
            rec = _bake_native_designator_to_builder(
                builder,
                fitted,
                layer_token,
                options.virtual_options,
                min_stroke_width_mils=options.min_stroke_width_mils,
            )
            texts += 1
            comp_idx = comp_id_to_index.get(fitted.component_id)
            if comp_idx is not None:
                prims_by_comp.setdefault(comp_idx, []).append(rec)

        if options.union_designators_with_component and prims_by_comp:
            pending_designator_unions.append((layer_idx, prims_by_comp))
    else:
        result = computed_results[vkey]
        attach_component = vkey in _COMPONENT_OWNED_VIRTUAL_KEYS
        is_cutouts = vkey == "CUTOUTS"
        is_designators = vkey in _DESIGNATOR_VIRTUAL_KEYS

        cutout_prims: list[object] = []
        des_prims_by_comp: dict[int, list[object]] = {}

        for item in result.placed:
            owner_comp_id = _item_owner_comp_id(item, result)
            owner_idx = (
                comp_id_to_index.get(owner_comp_id)
                if owner_comp_id is not None
                else None
            )
            comp_idx = owner_idx if attach_component else None
            kind, rec = _bake_item_to_builder(
                builder,
                item,
                layer_token,
                component_index=comp_idx,
                circle_segments=options.circle_segments,
                min_stroke_width_mils=options.min_stroke_width_mils,
            )
            if kind == "track":
                tracks += 1
            elif kind == "arc":
                arcs += 1
            elif kind == "region":
                regions += 1
            else:
                skipped += 1
                continue

            if rec is not None:
                if is_cutouts:
                    cutout_prims.append(rec)
                elif is_designators and owner_idx is not None:
                    des_prims_by_comp.setdefault(owner_idx, []).append(rec)

        if is_cutouts and cutout_prims and options.cutouts_union_name:
            pending_cutout_unions.append((layer_idx, cutout_prims))

        if (
            is_designators
            and options.union_designators_with_component
            and des_prims_by_comp
        ):
            pending_designator_unions.append((layer_idx, des_prims_by_comp))

    return {
        "virtual_key": vkey,
        "mechanical_layer": layer_token,
        "cleared": cleared_count,
        "tracks": tracks,
        "arcs": arcs,
        "regions": regions,
        "texts": texts,
        "skipped": skipped,
        "unions_created": 0,
    }


def _resolve_pcbdoc_fab_view(
    pcbdoc: AltiumPcbDoc,
    *,
    fab_view: FabView | None,
    parameters: Mapping[str, str] | None,
    variant: str | None,
) -> FabView:
    if fab_view is not None:
        return fab_view
    fab_kwargs: dict[str, object] = {}
    if parameters is not None:
        fab_kwargs["parameters"] = dict(parameters)
    if variant is not None:
        fab_kwargs["variant"] = variant
    return pcbdoc.fab(**fab_kwargs).view(geometry="plotted")  # type: ignore[arg-type]


def _compute_single_target_virtual_layer(
    view: FabView,
    target: _ResolvedTarget,
    options: BakeVirtualLayersOptions,
    virtual_options: VirtualLayerOptions,
    diag_collector: VirtualDiagnosticCollector,
) -> tuple[VirtualLayerResult | None, tuple[FittedDesignator, ...] | None]:
    if (
        options.designator_mode == "native_text"
        and target.virtual_key in _DESIGNATOR_VIRTUAL_KEYS
    ):
        side: Literal["top", "bottom"] = (
            "top" if target.virtual_key == "ASSEMBLY_DESIGNATORS_TOP" else "bottom"
        )
        return None, fit_assembly_designators(
            view, side, virtual_options, collector=diag_collector
        )
    result = cast(
        VirtualLayerResult, view.virtual_layer(target.virtual_key, virtual_options)
    )
    diag_collector.extend(result.diagnostics)
    return result, None


def _clear_only_pcbdoc(
    pcbdoc: AltiumPcbDoc,
    targets: tuple[_ResolvedTarget, ...],
    target_tokens: set[str],
    target_path: str | None,
    options: BakeVirtualLayersOptions,
    *,
    on_stage: Callable[[str], None] | None,
    on_layer_done: Callable[[BakeLayerReport, float], None] | None,
) -> BakeVirtualLayersReport:
    if on_stage is not None:
        on_stage("Clearing baked virtual layers...")
    t_clear = time.perf_counter()
    cleared_by_layer = _clear_pcbdoc_virtual_state(
        pcbdoc,
        target_tokens,
        cutouts_union_name=options.cutouts_union_name,
    )
    layers_removed = (
        _disable_cleared_mechanical_layers(pcbdoc, targets)
        if options.remove_cleared_layers
        else ()
    )
    clear_elapsed = time.perf_counter() - t_clear
    clear_reports: list[BakeLayerReport] = []
    seen_cleared: set[str] = set()
    for target in targets:
        layer_token = target.mechanical_layer
        cleared_count = (
            cleared_by_layer.get(layer_token, 0)
            if layer_token not in seen_cleared
            else 0
        )
        seen_cleared.add(layer_token)
        report_row = BakeLayerReport(
            virtual_key=target.virtual_key,
            mechanical_layer=layer_token,
            cleared=cleared_count,
            tracks=0,
            arcs=0,
            regions=0,
            texts=0,
            skipped=0,
            unions_created=0,
        )
        clear_reports.append(report_row)
        if on_layer_done is not None:
            on_layer_done(report_row, clear_elapsed / max(len(targets), 1))
    total_cleared = sum(r.cleared for r in clear_reports)
    return BakeVirtualLayersReport(
        target_kind="pcbdoc",
        target_path=target_path,
        layers=tuple(clear_reports),
        total_cleared=total_cleared,
        total_written=0,
        unions_created=0,
        footprints_processed=0,
        warnings=(),
        layers_removed=layers_removed,
    )


def _estimate_result_counts(
    layer_result: VirtualLayerResult,
    min_stroke_width_mils: float,
) -> tuple[int, int, int]:
    tracks = 0
    arcs = 0
    regions = 0
    for item in layer_result.placed:
        if isinstance(item, PlacedStroke):
            kind, _args = _stroke_geometry_mils(item, min_stroke_width_mils)
            if kind == "track":
                tracks += 1
            elif kind == "arc":
                arcs += 1
        elif isinstance(item, (PlacedArea, PlacedLand)):
            regions += 1
    return tracks, arcs, regions


def _compute_pcbdoc_targets(
    view: FabView,
    targets: tuple[_ResolvedTarget, ...],
    options: BakeVirtualLayersOptions,
    effective_vopts: VirtualLayerOptions,
    existing_counts: Mapping[str, Mapping[str, int]],
    *,
    diag_collector: VirtualDiagnosticCollector,
    on_stage: Callable[[str], None] | None,
    on_layer_done: Callable[[BakeLayerReport, float], None] | None,
) -> tuple[dict[str, VirtualLayerResult], dict[str, tuple[FittedDesignator, ...]]]:
    computed_results: dict[str, VirtualLayerResult] = {}
    computed_native_designators: dict[str, tuple[FittedDesignator, ...]] = {}
    total_targets = len(targets)
    seen_preview_cleared: set[str] = set()
    for target_pos, target in enumerate(targets, start=1):
        layer_token = target.mechanical_layer
        if on_stage is not None:
            on_stage(
                f"Computing {target.virtual_key} -> {layer_token} "
                f"({target_pos}/{total_targets})..."
            )
        t_layer = time.perf_counter()
        layer_result, native_result = _compute_single_target_virtual_layer(
            view, target, options, effective_vopts, diag_collector
        )
        layer_elapsed = time.perf_counter() - t_layer
        est_tracks = est_arcs = est_regions = est_texts = 0
        if native_result is not None:
            computed_native_designators[target.virtual_key] = native_result
            est_texts = len(native_result)
        elif layer_result is not None:
            computed_results[target.virtual_key] = layer_result
            est_tracks, est_arcs, est_regions = _estimate_result_counts(
                layer_result, options.min_stroke_width_mils
            )
        if on_layer_done is not None:
            cleared_preview = 0
            if options.clear_existing and layer_token not in seen_preview_cleared:
                layer_bucket = existing_counts.get(layer_token, {})
                cleared_preview = sum(
                    cnt
                    for kind_name, cnt in layer_bucket.items()
                    if kind_name != "component_bodies"
                )
            seen_preview_cleared.add(layer_token)
            on_layer_done(
                BakeLayerReport(
                    virtual_key=target.virtual_key,
                    mechanical_layer=layer_token,
                    cleared=cleared_preview,
                    tracks=est_tracks,
                    arcs=est_arcs,
                    regions=est_regions,
                    texts=est_texts,
                    skipped=0,
                    unions_created=0,
                ),
                layer_elapsed,
            )
    return computed_results, computed_native_designators


def _finalize_pcbdoc_unions(
    pcbdoc: AltiumPcbDoc,
    options: BakeVirtualLayersOptions,
    raw_layer_counts: list[dict[str, object]],
    pending_cutout_unions: list[tuple[int, list[object]]],
    pending_designator_unions: list[tuple[int, dict[int, list[object]]]],
    *,
    existing_union_names: set[str],
    existing_union_member_ids: set[int],
    typed_smart_indexes: set[int],
    warnings: list[str],
) -> None:
    for layer_idx, cutout_prims in pending_cutout_unions:
        union_name = _unique_union_name(
            options.cutouts_union_name, existing_union_names
        )
        pcbdoc.create_user_union(union_name, cutout_prims)
        existing_union_names.add(union_name)
        raw_layer_counts[layer_idx]["unions_created"] = (
            cast(int, raw_layer_counts[layer_idx]["unions_created"]) + 1
        )
    for layer_idx, prims_by_comp in pending_designator_unions:
        created = _create_designator_unions(
            pcbdoc,
            prims_by_comp,
            existing_union_names=existing_union_names,
            existing_union_member_ids=existing_union_member_ids,
            typed_smart_indexes=typed_smart_indexes,
            warnings=warnings,
        )
        raw_layer_counts[layer_idx]["unions_created"] = (
            cast(int, raw_layer_counts[layer_idx]["unions_created"]) + created
        )


def _append_warning_diagnostics(
    warnings: list[str],
    diagnostics: tuple[FabDiagnostic, ...],
) -> None:
    for diag in diagnostics:
        if diag.severity in ("warning", "error") and diag.message not in warnings:
            warnings.append(diag.message)


def bake_virtual_layers_to_pcbdoc(
    pcbdoc: AltiumPcbDoc,
    *,
    fab_view: FabView | None = None,
    parameters: Mapping[str, str] | None = None,
    variant: str | None = None,
    options: BakeVirtualLayersOptions,
    on_stage: Callable[[str], None] | None = None,
    on_layer_done: Callable[[BakeLayerReport, float], None] | None = None,
) -> BakeVirtualLayersReport:
    """Compute and bake configured virtual layers onto mechanical layers of ``pcbdoc``."""
    targets = _resolve_layer_map(options)
    target_path = str(pcbdoc.filepath) if pcbdoc.filepath is not None else None
    if not targets:
        return BakeVirtualLayersReport(
            target_kind="pcbdoc",
            target_path=target_path,
            layers=(),
            total_cleared=0,
            total_written=0,
            unions_created=0,
            footprints_processed=0,
            warnings=(),
        )

    target_tokens = {t.mechanical_layer for t in targets}
    if options.clear_only:
        return _clear_only_pcbdoc(
            pcbdoc,
            targets,
            target_tokens,
            target_path,
            options,
            on_stage=on_stage,
            on_layer_done=on_layer_done,
        )

    if on_stage is not None:
        on_stage("Preparing FabView...")
    view = _resolve_pcbdoc_fab_view(
        pcbdoc, fab_view=fab_view, parameters=parameters, variant=variant
    )
    comp_id_to_index = _build_comp_id_to_index(view, pcbdoc)
    effective_vopts = options.virtual_options
    if on_stage is not None and effective_vopts.progress is None:
        effective_vopts = replace(effective_vopts, progress=on_stage)

    existing_counts = (
        _count_pcbdoc_layer_primitives(pcbdoc, target_tokens)
        if options.clear_existing
        else {}
    )
    diag_collector = VirtualDiagnosticCollector()
    computed_results, computed_native_designators = _compute_pcbdoc_targets(
        view,
        targets,
        options,
        effective_vopts,
        existing_counts,
        diag_collector=diag_collector,
        on_stage=on_stage,
        on_layer_done=on_layer_done,
    )

    if options.clear_existing:
        if on_stage is not None:
            on_stage("Clearing previous virtual primitives...")
        cleared_by_layer = _clear_pcbdoc_virtual_state(
            pcbdoc,
            target_tokens,
            cutouts_union_name=options.cutouts_union_name,
        )
    else:
        pcbdoc._ensure_authoring_builder()
        cleared_by_layer = {token: 0 for token in target_tokens}

    if on_stage is not None:
        on_stage("Writing virtual layers & user unions...")
    _configure_target_mechanical_layers(pcbdoc, targets, options)

    existing_union_names = {u.name for u in pcbdoc.user_unions}
    existing_union_member_ids = {
        id(member.obj) for u in pcbdoc.user_unions for member in u.members
    }
    typed_smart_indexes = pcbdoc._typed_smart_union_indexes()

    builder = pcbdoc._ensure_authoring_builder()
    pending_cutout_unions: list[tuple[int, list[object]]] = []
    pending_designator_unions: list[tuple[int, dict[int, list[object]]]] = []
    raw_layer_counts: list[dict[str, object]] = []
    warnings: list[str] = []
    seen_cleared_layers: set[str] = set()

    for target in targets:
        layer_token = target.mechanical_layer
        cleared_count = (
            cleared_by_layer.get(layer_token, 0)
            if layer_token not in seen_cleared_layers
            else 0
        )
        seen_cleared_layers.add(layer_token)
        raw_layer_counts.append(
            _bake_pcbdoc_target_layer(
                builder,
                target,
                layer_idx=len(raw_layer_counts),
                cleared_count=cleared_count,
                computed_results=computed_results,
                computed_native_designators=computed_native_designators,
                comp_id_to_index=comp_id_to_index,
                options=options,
                pending_cutout_unions=pending_cutout_unions,
                pending_designator_unions=pending_designator_unions,
                warnings=warnings,
            )
        )

    pcbdoc._mirror_authoring_builder_state()
    _finalize_pcbdoc_unions(
        pcbdoc,
        options,
        raw_layer_counts,
        pending_cutout_unions,
        pending_designator_unions,
        existing_union_names=existing_union_names,
        existing_union_member_ids=existing_union_member_ids,
        typed_smart_indexes=typed_smart_indexes,
        warnings=warnings,
    )

    layer_reports = tuple(
        BakeLayerReport(
            virtual_key=cast(str, row["virtual_key"]),
            mechanical_layer=cast(str, row["mechanical_layer"]),
            cleared=cast(int, row["cleared"]),
            tracks=cast(int, row["tracks"]),
            arcs=cast(int, row["arcs"]),
            regions=cast(int, row["regions"]),
            texts=cast(int, row["texts"]),
            skipped=cast(int, row["skipped"]),
            unions_created=cast(int, row["unions_created"]),
        )
        for row in raw_layer_counts
    )
    all_diagnostics = diag_collector.to_tuple()
    _append_warning_diagnostics(warnings, all_diagnostics)

    total_cleared = sum(r.cleared for r in layer_reports)
    total_written = sum(r.tracks + r.arcs + r.regions + r.texts for r in layer_reports)
    total_unions = sum(r.unions_created for r in layer_reports)
    return BakeVirtualLayersReport(
        target_kind="pcbdoc",
        target_path=target_path,
        layers=layer_reports,
        total_cleared=total_cleared,
        total_written=total_written,
        unions_created=total_unions,
        footprints_processed=0,
        warnings=tuple(warnings),
        diagnostics=all_diagnostics,
    )


def _unique_union_name(base: str, used: set[str]) -> str:
    if base not in used:
        return base
    suffix = 2
    while f"{base}_{suffix}" in used:
        suffix += 1
    return f"{base}_{suffix}"


def _build_union_member_indexes(
    pcbdoc: AltiumPcbDoc,
) -> tuple[dict[int, object], dict[int, list[object]]]:
    """Index all union-authorable primitives and per-component members in one O(N) pass."""
    from altium_monkey.altium_pcbdoc_unions import (
        PCB_USER_UNION_MEMBER_COLLECTIONS,
        PcbUnionMemberRef,
    )

    obj_to_ref: dict[int, object] = {}
    comp_to_refs: dict[int, list[object]] = {}
    for comp_idx, comp in enumerate(pcbdoc.components):
        ref = PcbUnionMemberRef(
            collection="components",
            object_index=comp_idx,
            union_index=pcbdoc._member_union_index("components", comp),
            obj=comp,
        )
        obj_to_ref[id(comp)] = ref
        comp_to_refs[comp_idx] = [ref]

    for collection, _union_attr in PCB_USER_UNION_MEMBER_COLLECTIONS:
        if collection == "components":
            continue
        for object_index, obj in enumerate(getattr(pcbdoc, collection, ())):
            ref = PcbUnionMemberRef(
                collection=collection,
                object_index=object_index,
                union_index=pcbdoc._member_union_index(collection, obj),
                obj=obj,
            )
            obj_to_ref[id(obj)] = ref
            comp_idx = getattr(obj, "component_index", -1)
            if isinstance(comp_idx, int) and comp_idx >= 0 and comp_idx in comp_to_refs:
                comp_to_refs[comp_idx].append(ref)

    return obj_to_ref, comp_to_refs


def _create_designator_unions(
    pcbdoc: AltiumPcbDoc,
    prims_by_comp: Mapping[int, list[object]],
    *,
    existing_union_names: set[str],
    existing_union_member_ids: set[int],
    typed_smart_indexes: set[int],
    warnings: list[str],
) -> int:
    obj_to_ref, comp_to_refs = _build_union_member_indexes(pcbdoc)
    created = 0
    for comp_idx, prims in prims_by_comp.items():
        if not prims or not (0 <= comp_idx < len(pcbdoc.components)):
            continue
        comp = pcbdoc.components[comp_idx]
        des = comp.designator.strip() or f"comp{comp_idx}"
        union_name = _unique_union_name(
            f"{_VIRTUAL_DESIGNATOR_UNION_PREFIX}{des}", existing_union_names
        )
        comp_refs = comp_to_refs.get(comp_idx, [])
        prim_refs = [obj_to_ref.get(id(p), p) for p in prims]
        in_existing_union = any(
            id(getattr(ref, "obj", ref)) in existing_union_member_ids
            or getattr(ref, "union_index", -1) in typed_smart_indexes
            for ref in comp_refs
        )
        if in_existing_union:
            # Never clobber an existing user-authored or smart union on the component.
            pcbdoc.create_user_union(union_name, prim_refs)
            existing_union_names.add(union_name)
            for p in prims:
                existing_union_member_ids.add(id(p))
            warnings.append(
                f"Component {des!r} already belongs to an existing union; "
                f"grouped its designator primitives in standalone union {union_name!r}."
            )
            created += 1
        else:
            union_view = pcbdoc.create_user_union(union_name, [*comp_refs, *prim_refs])
            existing_union_names.add(union_name)
            for m in union_view.members:
                existing_union_member_ids.add(id(m.obj))
            created += 1
    return created


# ---------------------------------------------------------------------------
# .PcbLib Baking
# ---------------------------------------------------------------------------


def _transient_pcbdoc_for_footprint(
    footprint: AltiumPcbFootprint,
    model_entries: Sequence[tuple[object, bytes]],
) -> AltiumPcbDoc:
    """Wrap one ``AltiumPcbFootprint`` in a transient single-component ``AltiumPcbDoc``.

    This enables the full virtual-layer pipeline (including Geometer STEP HLR
    for ``ASSEMBLY_OUTLINES_*``, ``PIN1_*``, ``PAD_LABELS_*``, and passive/diode
    layers) without mutating any primitive records on ``footprint``.
    """
    from altium_monkey.altium_pcb_component import AltiumPcbComponent
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_record_pcb__model import AltiumPcbModel
    from altium_monkey.altium_record_pcb__region import AltiumPcbRegion
    from altium_monkey.altium_record_pcb__shapebased_region import (
        AltiumPcbShapeBasedRegion,
    )

    # Initialize a real default 2-layer board stack (TOP/BOTTOM copper, masks,
    # overlays, mechanicals) so FabView.layer("TOP") / ("BOTTOM") draws all pads.
    transient = AltiumPcbDoc()
    transient.set_outline_rectangle_mils(-5000.0, -5000.0, 5000.0, 5000.0)
    transient._authoring_builder = None

    comp_params: dict[str, object] = {
        str(k): str(v)
        for k, v in (getattr(footprint, "parameters", None) or {}).items()
    }
    comp = AltiumPcbComponent(
        designator="FP1",
        footprint=footprint.name,
        layer="TOP",
        x="0mil",
        y="0mil",
        rotation="0.0",
        description=getattr(footprint, "description", "") or "",
        parameters=comp_params,
        component_kind=0,
    )
    transient.components = [comp]

    # Shallow-copy pads and component bodies so component_index=0 never mutates footprint.
    copied_pads = []
    for pad in footprint.pads:
        p_copy = copy.copy(pad)
        p_copy.component_index = 0
        copied_pads.append(p_copy)
    transient.pads = copied_pads
    transient.vias = list(footprint.vias)
    transient.tracks = list(footprint.tracks)
    transient.arcs = list(footprint.arcs)
    transient.texts = list(footprint.texts)
    transient.fills = list(footprint.fills)
    transient.regions = [r for r in footprint.regions if isinstance(r, AltiumPcbRegion)]
    transient.shapebased_regions = [
        r for r in footprint.regions if isinstance(r, AltiumPcbShapeBasedRegion)
    ]

    copied_bodies = []
    for body in footprint.component_bodies:
        b_copy = copy.copy(body)
        b_copy.component_index = 0
        copied_bodies.append(b_copy)
    transient.component_bodies = copied_bodies

    if model_entries:
        models: list[AltiumPcbModel] = []
        raw_models_data = bytearray()
        for idx, (model_obj, payload) in enumerate(model_entries):
            if isinstance(model_obj, AltiumPcbModel):
                models.append(model_obj)
                raw_models_data.extend(model_obj.serialize_to_binary())
                transient._raw_streams[f"Models/{idx}"] = payload
        transient.models = models
        if raw_models_data:
            transient._raw_streams["Models/Data"] = bytes(raw_models_data)

    transient.mark_modified()
    return transient


def _clear_footprint_mechanical_layers(
    pcblib: AltiumPcbLib,
    footprint: AltiumPcbFootprint,
    target_tokens: set[str],
) -> dict[str, int]:
    """Remove existing primitives on ``target_tokens`` from one ``AltiumPcbFootprint``."""
    builder = pcblib._ensure_authoring_builder()
    cleared: dict[str, int] = {token: 0 for token in sorted(target_tokens)}
    removed_ids: set[int] = set()

    for attr in ("tracks", "arcs", "fills", "regions", "texts"):
        items = getattr(footprint, attr, None)
        if not isinstance(items, list):
            continue
        kept = []
        for prim in items:
            token = _primitive_layer_token(prim)
            if token in target_tokens:
                cleared[token] += 1
                removed_ids.add(id(prim))
            else:
                kept.append(prim)
        items[:] = kept

    if removed_ids:
        old_order = list(footprint._record_order)
        index_remap: dict[int, int] = {}
        new_order: list[object] = []
        for old_idx, prim in enumerate(old_order):
            if id(prim) in removed_ids:
                continue
            index_remap[old_idx] = len(new_order)
            new_order.append(prim)
        footprint._record_order[:] = new_order

        ext_info = getattr(footprint, "extended_primitive_information", None)
        if isinstance(ext_info, list) and ext_info:
            remapped_ext = []
            for entry in ext_info:
                prim_idx = getattr(entry, "primitive_index", None)
                if prim_idx is None:
                    remapped_ext.append(entry)
                elif int(prim_idx) in index_remap:
                    entry.primitive_index = index_remap[int(prim_idx)]
                    remapped_ext.append(entry)
            ext_info[:] = remapped_ext

        spec = builder._spec_for_footprint(footprint)
        spec.preserved_primitive_guids = None
        spec.preserved_primitive_guids_header = None
        spec.preserved_uniqueid_info = None
        spec.preserved_uniqueid_info_header = None

    return cleared


def _bake_item_to_footprint(
    footprint: AltiumPcbFootprint,
    item: PlacedItem,
    layer_token: str,
    *,
    circle_segments: int,
    min_stroke_width_mils: float,
) -> Literal["track", "arc", "region", "skip"]:
    if isinstance(item, PlacedStroke):
        kind, args = _stroke_geometry_mils(item, min_stroke_width_mils)
        if kind == "track":
            p0, p1, width_mils = cast(
                tuple[tuple[float, float], tuple[float, float], float], args
            )
            footprint.add_track(
                start_mils=p0,
                end_mils=p1,
                width_mils=width_mils,
                layer=layer_token,
            )
            return "track"
        if kind == "arc":
            center, radius, start_deg, end_deg, width_mils = cast(
                tuple[tuple[float, float], float, float, float, float], args
            )
            footprint.add_arc(
                center_mils=center,
                radius_mils=radius,
                start_angle_degrees=start_deg,
                end_angle_degrees=end_deg,
                width_mils=width_mils,
                layer=layer_token,
            )
            return "arc"
        return "skip"

    if isinstance(item, (PlacedArea, PlacedLand)):
        rings = _shape_to_region_rings_mils(item.shape, circle_segments)
        if rings is None:
            return "skip"
        outer, holes = rings
        footprint.add_region(
            outline_points_mils=outer,
            hole_points_mils=holes or None,
            layer=layer_token,
        )
        return "region"

    return "skip"


def _bake_footprint_native_designators(
    footprint: AltiumPcbFootprint,
    fitted_items: Sequence[FittedDesignator],
    layer_token: str,
    effective_vopts: VirtualLayerOptions,
    min_stroke_width_mils: float,
) -> int:
    font_kind = (
        PcbTextKind.TRUETYPE
        if effective_vopts.font_mode == "truetype"
        else PcbTextKind.STROKE
    )
    stroke_font = _stroke_font_name_for_altium(effective_vopts.stroke_font)
    for fitted in fitted_items:
        height_mils = max(_nm_to_mil(fitted.height_nm), 1.0)
        stroke_width_mils = max(
            height_mils * DEFAULT_STROKE_WIDTH_RATIO,
            float(min_stroke_width_mils),
        )
        footprint.add_text(
            text=fitted.ref,
            position_mils=(
                _nm_to_mil(fitted.center_nm[0]),
                _nm_to_mil(fitted.center_nm[1]),
            ),
            height_mils=height_mils,
            layer=layer_token,
            rotation_degrees=fitted.angle_deg,
            stroke_width_mils=stroke_width_mils,
            font_kind=font_kind,
            stroke_font_type=stroke_font,
            font_name=effective_vopts.font_family,
            bold=effective_vopts.font_bold,
            is_mirrored=fitted.mirror_x,
            text_justification=PcbTextJustification.CENTER_CENTER,
        )
    return len(fitted_items)


def _bake_single_footprint(
    pcblib: AltiumPcbLib,
    footprint: AltiumPcbFootprint,
    targets: Sequence[_ResolvedTarget],
    *,
    model_entries: Sequence[tuple[object, bytes]],
    effective_vopts: VirtualLayerOptions,
    options: BakeVirtualLayersOptions,
    target_tokens: set[str],
    per_target_counts: dict[str, dict[str, int]],
) -> None:
    transient = _transient_pcbdoc_for_footprint(footprint, model_entries)
    view = transient.fab().view(geometry="plotted")
    computed_results, computed_native = _compute_view_virtual_layers(
        view, targets, options, effective_vopts
    )

    if options.clear_existing:
        cleared_map = _clear_footprint_mechanical_layers(
            pcblib, footprint, target_tokens
        )
    else:
        cleared_map = {token: 0 for token in target_tokens}

    seen_cleared_layers: set[str] = set()
    for target in targets:
        vkey = target.virtual_key
        layer_token = target.mechanical_layer
        counts = per_target_counts[vkey]
        if layer_token not in seen_cleared_layers:
            counts["cleared"] += cleared_map.get(layer_token, 0)
            seen_cleared_layers.add(layer_token)

        if vkey in computed_native:
            counts["texts"] += _bake_footprint_native_designators(
                footprint,
                computed_native[vkey],
                layer_token,
                effective_vopts,
                options.min_stroke_width_mils,
            )
            continue

        result = computed_results[vkey]
        for item in result.placed:
            kind = _bake_item_to_footprint(
                footprint,
                item,
                layer_token,
                circle_segments=options.circle_segments,
                min_stroke_width_mils=options.min_stroke_width_mils,
            )
            if kind == "track":
                counts["tracks"] += 1
            elif kind == "arc":
                counts["arcs"] += 1
            elif kind == "region":
                counts["regions"] += 1
            else:
                counts["skipped"] += 1


def bake_virtual_layers_to_pcblib(
    pcblib: AltiumPcbLib,
    *,
    footprints: Collection[str] | None = None,
    options: BakeVirtualLayersOptions,
    on_stage: Callable[[str], None] | None = None,
    on_layer_done: Callable[[BakeLayerReport, float], None] | None = None,
) -> BakeVirtualLayersReport:
    """Compute and bake configured virtual layers onto mechanical layers of ``pcblib``."""
    targets = _resolve_layer_map(options)
    target_path = str(pcblib.filepath) if pcblib.filepath is not None else None
    if not targets:
        return BakeVirtualLayersReport(
            target_kind="pcblib",
            target_path=target_path,
            layers=(),
            total_cleared=0,
            total_written=0,
            unions_created=0,
            footprints_processed=0,
            warnings=(),
        )

    # Ensure authoring builder is active before editing footprints or layer names.
    pcblib._ensure_authoring_builder()
    if not options.clear_only:
        _configure_target_mechanical_layers(pcblib, targets, options)

    wanted_names = (
        {name.strip().casefold() for name in footprints}
        if footprints is not None
        else None
    )
    selected_footprints = [
        fp
        for fp in pcblib.footprints
        if wanted_names is None or fp.name.strip().casefold() in wanted_names
    ]

    target_tokens = {t.mechanical_layer for t in targets}
    per_target_counts: dict[str, dict[str, int]] = {
        t.virtual_key: {
            "cleared": 0,
            "tracks": 0,
            "arcs": 0,
            "regions": 0,
            "texts": 0,
            "skipped": 0,
        }
        for t in targets
    }

    t_start = time.perf_counter()
    layers_removed: tuple[str, ...] = ()
    if options.clear_only:
        total_fps = len(selected_footprints)
        for fp_idx, footprint in enumerate(selected_footprints, start=1):
            if on_stage is not None:
                on_stage(
                    f"Clearing footprint {fp_idx}/{total_fps} ({footprint.name})..."
                )
            cleared_map = _clear_footprint_mechanical_layers(
                pcblib, footprint, target_tokens
            )
            seen_cleared: set[str] = set()
            for target in targets:
                if target.mechanical_layer not in seen_cleared:
                    per_target_counts[target.virtual_key]["cleared"] += cleared_map.get(
                        target.mechanical_layer, 0
                    )
                    seen_cleared.add(target.mechanical_layer)
        if options.remove_cleared_layers:
            layers_removed = _disable_cleared_mechanical_layers(pcblib, targets)
    else:
        model_entries = collect_pcblib_embedded_model_entries(
            pcblib.raw_models_data,
            pcblib.raw_models,
        )
        hlr_cache: AssemblyHlrCache = (
            options.virtual_options.hlr_cache
            if options.virtual_options.hlr_cache is not None
            else _MemoryHlrCache()
        )
        effective_vopts = replace(options.virtual_options, hlr_cache=hlr_cache)
        total_fps = len(selected_footprints)
        for fp_idx, footprint in enumerate(selected_footprints, start=1):
            if on_stage is not None:
                on_stage(f"Baking footprint {fp_idx}/{total_fps} ({footprint.name})...")
            _bake_single_footprint(
                pcblib,
                footprint,
                targets,
                model_entries=model_entries,
                effective_vopts=effective_vopts,
                options=options,
                target_tokens=target_tokens,
                per_target_counts=per_target_counts,
            )

    elapsed_total = time.perf_counter() - t_start
    layer_reports = tuple(
        BakeLayerReport(
            virtual_key=t.virtual_key,
            mechanical_layer=t.mechanical_layer,
            cleared=per_target_counts[t.virtual_key]["cleared"],
            tracks=per_target_counts[t.virtual_key]["tracks"],
            arcs=per_target_counts[t.virtual_key]["arcs"],
            regions=per_target_counts[t.virtual_key]["regions"],
            texts=per_target_counts[t.virtual_key]["texts"],
            skipped=per_target_counts[t.virtual_key]["skipped"],
            unions_created=0,
        )
        for t in targets
    )
    if on_layer_done is not None:
        per_layer_s = elapsed_total / max(len(layer_reports), 1)
        for rep in layer_reports:
            on_layer_done(rep, per_layer_s)

    total_cleared = sum(r.cleared for r in layer_reports)
    total_written = sum(r.tracks + r.arcs + r.regions + r.texts for r in layer_reports)
    return BakeVirtualLayersReport(
        target_kind="pcblib",
        target_path=target_path,
        layers=layer_reports,
        total_cleared=total_cleared,
        total_written=total_written,
        unions_created=0,
        footprints_processed=len(selected_footprints),
        warnings=(),
        layers_removed=layers_removed,
    )


def _is_virtual_managed_layer_name(
    current_name: str,
    target: _ResolvedTarget,
) -> bool:
    """Return True if ``current_name`` was previously configured by virtual baking."""
    stripped = current_name.strip()
    if not stripped:
        return False
    if stripped.startswith("Virtual "):
        return True
    if target.display_name and stripped == target.display_name.strip():
        return True
    default_name = _DEFAULT_MECHANICAL_NAMES.get(target.virtual_key)
    return bool(default_name and stripped == default_name)


def _current_mechanical_layer_name(
    doc_or_lib: AltiumPcbDoc | AltiumPcbLib,
    layer_token: str,
) -> str:
    try:
        ctx = doc_or_lib.layers()
        meta = ctx.layer_metadata(PcbLayerRef.parse(layer_token))
        if meta is not None and meta.name:
            return str(meta.name)
    except Exception:
        pass
    return ""


def _count_pcbdoc_layer_primitives(
    pcbdoc: AltiumPcbDoc,
    target_tokens: set[str],
) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {tok: {} for tok in target_tokens}
    for attr in (
        "tracks",
        "arcs",
        "fills",
        "regions",
        "texts",
        "component_bodies",
    ):
        for prim in getattr(pcbdoc, attr, ()) or ():
            tok = _primitive_layer_token(prim)
            if tok in counts:
                bucket = counts[tok]
                bucket[attr] = bucket.get(attr, 0) + 1
    return counts


def _count_pcblib_layer_primitives(
    pcblib: AltiumPcbLib,
    target_tokens: set[str],
    footprints: Collection[str] | None = None,
) -> dict[str, dict[str, int]]:
    wanted = (
        {n.strip().casefold() for n in footprints} if footprints is not None else None
    )
    counts: dict[str, dict[str, int]] = {tok: {} for tok in target_tokens}
    for fp in pcblib.footprints:
        if wanted is not None and fp.name.strip().casefold() not in wanted:
            continue
        for attr in (
            "tracks",
            "arcs",
            "fills",
            "regions",
            "texts",
            "component_bodies",
        ):
            for prim in getattr(fp, attr, ()) or ():
                tok = _primitive_layer_token(prim)
                if tok in counts:
                    bucket = counts[tok]
                    bucket[attr] = bucket.get(attr, 0) + 1
    return counts


def detect_mechanical_layer_collisions(
    doc_or_lib: AltiumPcbDoc | AltiumPcbLib,
    options: BakeVirtualLayersOptions,
    *,
    footprints: Collection[str] | None = None,
) -> tuple[MechanicalLayerCollision, ...]:
    """Return collisions where target mechanical layers hold non-virtual primitives.

    A target mechanical layer is considered safe to clear/refresh when it is empty,
    or when it has no 3D ``component_bodies`` and its display name matches a
    previously baked ``Virtual ...`` layer name. Any target layer containing 3D
    ``component_bodies`` or non-virtual primitives is reported as a collision.
    """
    targets = _resolve_layer_map(options)
    if not targets:
        return ()
    target_tokens = {t.mechanical_layer for t in targets}
    if hasattr(doc_or_lib, "footprints"):
        prim_counts = _count_pcblib_layer_primitives(
            cast("AltiumPcbLib", doc_or_lib), target_tokens, footprints=footprints
        )
    else:
        prim_counts = _count_pcbdoc_layer_primitives(
            cast("AltiumPcbDoc", doc_or_lib), target_tokens
        )

    collisions: list[MechanicalLayerCollision] = []
    seen_layers: set[str] = set()
    for target in targets:
        tok = target.mechanical_layer
        if tok in seen_layers:
            continue
        seen_layers.add(tok)
        kind_counts = prim_counts.get(tok, {})
        total = sum(kind_counts.values())
        if total == 0:
            continue
        has_bodies = kind_counts.get("component_bodies", 0) > 0
        current_name = _current_mechanical_layer_name(doc_or_lib, tok)
        if not has_bodies and _is_virtual_managed_layer_name(current_name, target):
            continue
        collisions.append(
            MechanicalLayerCollision(
                virtual_key=target.virtual_key,
                mechanical_layer=tok,
                current_name=current_name or tok,
                total_primitives=total,
                counts_by_kind=dict(sorted(kind_counts.items())),
                has_component_bodies=has_bodies,
            )
        )
    return tuple(collisions)


__all__ = (
    "BakeLayerReport",
    "BakeVirtualLayersOptions",
    "BakeVirtualLayersReport",
    "MechanicalLayerCollision",
    "MechanicalLayerTarget",
    "bake_virtual_layers_to_pcbdoc",
    "bake_virtual_layers_to_pcblib",
    "detect_mechanical_layer_collisions",
)
