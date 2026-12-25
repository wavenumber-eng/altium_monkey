"""3D copper connectivity graph, barrel stub analyzer, and xSignal/net tracer."""

from __future__ import annotations

import heapq
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..altium_pcb_enums import PcbNetClassKind, PcbRegionKind, ViaTimingMode
from ..altium_pcb_layer_context import PcbLayerContext, PcbLayerLookupStatus
from ..altium_pcb_layer_ref import PcbLayerRef
from ..altium_record_types import PcbLayer
from ._geom import (
    IU_TO_MM,
    TOUCH_TOL_MM,
    ArcNode,
    AreaNode,
    PadNode,
    SpatialGrid,
    TrackNode,
    ViaNode,
    area_touches_disk,
    bboxes_within,
    dist2d,
    pads_touch_2d,
    point_dist_to_pad,
    point_segment_dist,
    point_to_arc_dist,
    ring_bbox,
    segment_touches_pad,
    track_touches_track,
)
from ._models import LayerSegmentSummary, SignalTimingEntry, ViaTransitionTiming
from ._path_geom import (
    BridgeStep,
    LinearStep,
    PathStep,
    area_edge_cost,
    extract_trimmed_steps,
    offcenter_bridge_step,
    pad_via_pair_bridge_cost,
    pv_linear_enters_body,
    track_track_closest_params,
)
from ._velocity import VelocityResolver
from ._zstack import (
    BackdrillStubResult,
    BoardZStack,
    SubstackZModel,
    evaluate_barrel_stubs,
)

if TYPE_CHECKING:
    from ..altium_pcbdoc import AltiumPcbDoc
    from ..altium_record_pcb__arc import AltiumPcbArc
    from ..altium_record_pcb__fill import AltiumPcbFill
    from ..altium_record_pcb__netclass import AltiumPcbNetClass
    from ..altium_record_pcb__pad import AltiumPcbPad
    from ..altium_record_pcb__region import AltiumPcbRegion
    from ..altium_record_pcb__shapebased_region import AltiumPcbShapeBasedRegion
    from ..altium_record_pcb__track import AltiumPcbTrack
    from ..altium_record_pcb__via import AltiumPcbVia
    from ..altium_record_pcb__xsignal import AltiumPcbXSignal


@dataclass(slots=True)
class _LayerIndex:
    tracks: list[TrackNode] = field(default_factory=list)
    track_grid: SpatialGrid = field(default_factory=SpatialGrid)
    arcs: list[ArcNode] = field(default_factory=list)
    arc_grid: SpatialGrid = field(default_factory=SpatialGrid)
    pads: list[PadNode] = field(default_factory=list)
    pad_grid: SpatialGrid = field(default_factory=SpatialGrid)
    areas: list[AreaNode] = field(default_factory=list)
    area_grid: SpatialGrid = field(default_factory=SpatialGrid)


@dataclass(slots=True)
class _NetTouchIndex:
    layers: dict[int, _LayerIndex]
    ml_pads: list[PadNode]
    ml_pad_grid: SpatialGrid
    via_grid: SpatialGrid


@dataclass(frozen=True, slots=True)
class TimingMetrics:
    """Lightweight DRC-facing signal timing metrics (skips stubs and layer summaries)."""

    kind: str
    name: str
    first_net: str | None
    planar_length_mm: float
    pad_package_length_mm: float
    total_length_true_z_mm: float
    total_delay_true_z_ps: float
    total_length_altium_mm: float
    total_delay_altium_ps: float


@dataclass(slots=True)
class _MetricsAccum:
    planar_length_mm: float = 0.0
    planar_delay_ps: float = 0.0
    altium_zero_delay_bridge_ps: float = 0.0
    true_via_length_mm: float = 0.0
    true_via_delay_ps: float = 0.0
    altium_via_length_mm: float = 0.0
    altium_via_delay_ps: float = 0.0
    pad_package_length_mm: float = 0.0
    pad_package_delay_ps: float = 0.0

    def into_metrics(
        self, kind: str, name: str, first_net: str | None
    ) -> TimingMetrics:
        return TimingMetrics(
            kind=kind,
            name=name,
            first_net=first_net,
            planar_length_mm=self.planar_length_mm,
            pad_package_length_mm=self.pad_package_length_mm,
            total_length_true_z_mm=(
                self.planar_length_mm
                + self.true_via_length_mm
                + self.pad_package_length_mm
            ),
            total_delay_true_z_ps=(
                self.planar_delay_ps
                + self.true_via_delay_ps
                + self.pad_package_delay_ps
            ),
            total_length_altium_mm=(
                self.planar_length_mm
                + self.altium_via_length_mm
                + self.pad_package_length_mm
            ),
            total_delay_altium_ps=(
                self.planar_delay_ps
                - self.altium_zero_delay_bridge_ps
                + self.altium_via_delay_ps
                + self.pad_package_delay_ps
            ),
        )


@dataclass(slots=True)
class _MetricsHopState:
    seen_tracks: set[int] = field(default_factory=set)
    seen_arcs: set[int] = field(default_factory=set)
    seen_vias: set[tuple[str, int, int, int]] = field(default_factory=set)
    acc: _MetricsAccum = field(default_factory=_MetricsAccum)


def _get_or_create_layer_bucket(
    by_layer: dict[int, _LayerIndex], lid: int
) -> _LayerIndex:
    bucket = by_layer.get(lid)
    if bucket is None:
        bucket = _LayerIndex()
        by_layer[lid] = bucket
    return bucket


@dataclass(slots=True)
class NetPrimitives:
    """Copper primitives belonging to one net."""

    tracks: list[TrackNode] = field(default_factory=list)
    arcs: list[ArcNode] = field(default_factory=list)
    pads: list[PadNode] = field(default_factory=list)
    vias: list[ViaNode] = field(default_factory=list)
    areas: list[AreaNode] = field(default_factory=list)
    _raw_fills: list[tuple[AltiumPcbFill, PcbLayerRef, int]] = field(
        default_factory=list, repr=False
    )
    _raw_regions: list[
        tuple[AltiumPcbRegion | AltiumPcbShapeBasedRegion, PcbLayerRef, int]
    ] = field(default_factory=list, repr=False)
    _areas_ready: bool = field(default=False, repr=False)
    _touch_index: _NetTouchIndex | None = field(default=None, repr=False)
    _strict_graph: _NetGraph | None = field(default=None, repr=False)
    _relaxed_pv_graph: _NetGraph | None = field(default=None, repr=False)
    _fallback_graph: _NetGraph | None = field(default=None, repr=False)

    def ensure_areas(self) -> list[AreaNode]:
        """Lazily materialize fill and region polygons only when needed."""
        if not self._areas_ready:
            for fill, lref, lid in self._raw_fills:
                self.areas.append(_build_fill_area_with_layer(fill, lref, lid))
            for region, lref, lid in self._raw_regions:
                self.areas.append(_build_region_area_with_layer(region, lref, lid))
            self._raw_fills.clear()
            self._raw_regions.clear()
            self._areas_ready = True
        return self.areas

    def strict_graph(self, index: BoardCopperIndex, is_diff: bool) -> _NetGraph:
        """Lazily build and cache the strict-center 3D connectivity graph."""
        if self._strict_graph is None:
            self.ensure_areas()
            self._strict_graph = _NetGraph(index, self, is_diff, mode="strict")
        return self._strict_graph

    def relaxed_pv_graph(self, index: BoardCopperIndex, is_diff: bool) -> _NetGraph:
        """Lazily build and cache the relaxed pad/via, strict track-track graph."""
        if self._relaxed_pv_graph is None:
            self.ensure_areas()
            self._relaxed_pv_graph = _NetGraph(index, self, is_diff, mode="relaxed_pv")
        return self._relaxed_pv_graph

    def fallback_graph(self, index: BoardCopperIndex, is_diff: bool) -> _NetGraph:
        """Lazily build and cache the copper-width fallback 3D connectivity graph."""
        if self._fallback_graph is None:
            self.ensure_areas()
            self._fallback_graph = _NetGraph(index, self, is_diff, mode="fallback")
        return self._fallback_graph

    def shortest_path_tiered(
        self, index: BoardCopperIndex, is_diff: bool, pad_a: int, pad_b: int
    ) -> list[PathStep] | None:
        """Find shortest path across strict, relaxed pad/via, then fallback tiers."""
        path = self.strict_graph(index, is_diff).shortest_path(pad_a, pad_b)
        if path is not None:
            return path
        path = self.relaxed_pv_graph(index, is_diff).shortest_path(pad_a, pad_b)
        if path is not None:
            return path
        return self.fallback_graph(index, is_diff).shortest_path(pad_a, pad_b)

    def touch_index(self) -> _NetTouchIndex:
        """Lazily build per-layer spatial buckets plus a shared multi-layer pad grid."""
        if self._touch_index is None:
            areas = self.ensure_areas()
            by_layer: dict[int, _LayerIndex] = {}
            for tr in self.tracks:
                bucket = _get_or_create_layer_bucket(by_layer, tr.layer_id)
                bucket.track_grid.insert(len(bucket.tracks), tr.bbox)
                bucket.tracks.append(tr)
            for ar in self.arcs:
                bucket = _get_or_create_layer_bucket(by_layer, ar.layer_id)
                bucket.arc_grid.insert(len(bucket.arcs), ar.bbox)
                bucket.arcs.append(ar)
            ml_pads: list[PadNode] = []
            ml_pad_grid = SpatialGrid()
            for pad in self.pads:
                if pad.multi_layer:
                    ml_pad_grid.insert(len(ml_pads), pad.bbox)
                    ml_pads.append(pad)
                elif pad.single_layer is not None:
                    bucket = _get_or_create_layer_bucket(by_layer, pad.single_layer)
                    bucket.pad_grid.insert(len(bucket.pads), pad.bbox)
                    bucket.pads.append(pad)
            via_grid = SpatialGrid()
            for vi, via in enumerate(self.vias):
                via_grid.insert(vi, via.bbox)
            for area in areas:
                bucket = _get_or_create_layer_bucket(by_layer, area.layer_id)
                bucket.area_grid.insert(len(bucket.areas), area.bbox)
                bucket.areas.append(area)
            self._touch_index = _NetTouchIndex(
                layers=by_layer,
                ml_pads=ml_pads,
                ml_pad_grid=ml_pad_grid,
                via_grid=via_grid,
            )
        return self._touch_index


@dataclass(slots=True)
class _LayerAccum:
    length_mm: float = 0.0
    delay_ps: float = 0.0
    weighted_er: float = 0.0
    segment_count: int = 0
    provenance: str = ""


class _SignalAccumulator:
    def __init__(self) -> None:
        self.planar_length_mm: float = 0.0
        self.planar_delay_ps: float = 0.0
        self.altium_zero_delay_bridge_ps: float = 0.0
        self.true_via_length_mm: float = 0.0
        self.true_via_delay_ps: float = 0.0
        self.altium_via_length_mm: float = 0.0
        self.altium_via_delay_ps: float = 0.0
        self.pad_package_length_mm: float = 0.0
        self.pad_package_delay_ps: float = 0.0
        self.layers: dict[int, _LayerAccum] = {}
        self.vias: list[ViaTransitionTiming] = []
        self.diagnostics: list[str] = []

    def add_segment(
        self,
        layer_id: int,
        length_mm: float,
        delay_ps: float,
        er_eff: float,
        provenance: str,
    ) -> None:
        self.planar_length_mm += length_mm
        self.planar_delay_ps += delay_ps
        acc = self.layers.get(layer_id)
        if acc is None:
            acc = _LayerAccum()
            self.layers[layer_id] = acc
        acc.length_mm += length_mm
        acc.delay_ps += delay_ps
        acc.weighted_er += length_mm * er_eff
        acc.segment_count += 1
        if not acc.provenance or provenance == "board_profile":
            acc.provenance = provenance

    def push_via(self, vt: ViaTransitionTiming) -> None:
        self.true_via_length_mm += vt.active_span_mm
        self.true_via_delay_ps += vt.true_z_delay_ps
        self.altium_via_length_mm += vt.active_span_mm
        self.altium_via_delay_ps += vt.altium_via_delay_ps
        self.vias.append(vt)

    def finish(
        self,
        ctx: PcbLayerContext,
        *,
        kind: str,
        name: str,
        classes: tuple[str, ...],
        nets: tuple[str, ...],
        pins: tuple[str, ...],
        hop_count: int,
        passives: tuple[str, ...],
        complete_route: bool,
    ) -> SignalTimingEntry:
        total_len_tz = (
            self.planar_length_mm + self.true_via_length_mm + self.pad_package_length_mm
        )
        total_dly_tz = (
            self.planar_delay_ps + self.true_via_delay_ps + self.pad_package_delay_ps
        )
        total_len_al = (
            self.planar_length_mm
            + self.altium_via_length_mm
            + self.pad_package_length_mm
        )
        total_dly_al = (
            self.planar_delay_ps
            - self.altium_zero_delay_bridge_ps
            + self.altium_via_delay_ps
            + self.pad_package_delay_ps
        )
        max_stub = max((v.worst_stub_mm for v in self.vias), default=0.0)
        res_vals = [
            v.stub_quarter_wave_ghz
            for v in self.vias
            if v.stub_quarter_wave_ghz is not None
        ]
        worst_res = min(res_vals) if res_vals else None
        named_layers = sorted(
            ((ctx.layer(lid).name, a) for lid, a in self.layers.items()),
            key=lambda item: item[0],
        )
        layer_rows = tuple(
            LayerSegmentSummary(
                layer=lname,
                length_mm=a.length_mm,
                delay_ps=a.delay_ps,
                avg_slowness_ps_per_mm=(a.delay_ps / a.length_mm)
                if a.length_mm > 1e-9
                else 0.0,
                avg_er_eff=(a.weighted_er / a.length_mm) if a.length_mm > 1e-9 else 0.0,
                velocity_provenance=a.provenance,
                segment_count=a.segment_count,
            )
            for lname, a in named_layers
        )
        return SignalTimingEntry(
            kind=kind,
            name=name,
            classes=classes,
            nets=nets,
            pins=pins,
            hop_count=hop_count,
            series_passive_components=passives,
            complete_route=complete_route,
            planar_length_mm=self.planar_length_mm,
            planar_delay_ps=self.planar_delay_ps,
            true_via_length_mm=self.true_via_length_mm,
            true_via_delay_ps=self.true_via_delay_ps,
            altium_via_length_mm=self.altium_via_length_mm,
            altium_via_delay_ps=self.altium_via_delay_ps,
            pad_package_length_mm=self.pad_package_length_mm,
            pad_package_delay_ps=self.pad_package_delay_ps,
            total_length_true_z_mm=total_len_tz,
            total_delay_true_z_ps=total_dly_tz,
            total_length_altium_mm=total_len_al,
            total_delay_altium_ps=total_dly_al,
            delta_delay_ps=total_dly_tz - total_dly_al,
            via_count=len(self.vias),
            max_stub_mm=max_stub,
            worst_stub_resonance_ghz=worst_res,
            layers=layer_rows,
            vias=tuple(self.vias),
            diagnostics=tuple(self.diagnostics),
        )


def _layer_ref_from_ids(legacy_layer: int, v7_id: int) -> PcbLayerRef:
    if v7_id:
        try:
            return PcbLayerRef.from_v7_saved_layer_id(int(v7_id))
        except (TypeError, ValueError):
            pass
    return PcbLayerRef.from_legacy(int(legacy_layer))


def _valid_net_index(raw: int | None, net_count: int) -> int | None:
    if raw is None or raw < 0 or raw >= net_count or raw == 0xFFFF:
        return None
    return int(raw)


def _build_track_node(
    idx: int, track: AltiumPcbTrack, ctx: PcbLayerContext
) -> TrackNode | None:
    if track.is_keepout:
        return None
    lref = _layer_ref_from_ids(int(track.layer), int(track.v7_layer_id or 0))
    lid = ctx.resolve(lref).found
    if lid is None:
        return None
    p0 = (track.start_x * IU_TO_MM, track.start_y * IU_TO_MM)
    p1 = (track.end_x * IU_TO_MM, track.end_y * IU_TO_MM)
    w_mm = track.width * IU_TO_MM
    half = 0.5 * w_mm
    return TrackNode(
        record_index=idx,
        layer_ref=lref,
        layer_id=lid,
        p0=p0,
        p1=p1,
        width_mm=w_mm,
        length_mm=dist2d(p0, p1),
        bbox=(
            min(p0[0], p1[0]) - half,
            min(p0[1], p1[1]) - half,
            max(p0[0], p1[0]) + half,
            max(p0[1], p1[1]) + half,
        ),
    )


def _build_arc_node(
    idx: int,
    arc: AltiumPcbArc,
    lref: PcbLayerRef,
    lid: int,
) -> ArcNode:
    center = (arc.center_x * IU_TO_MM, arc.center_y * IU_TO_MM)
    signed_r = arc.signed_radius * IU_TO_MM
    r_mm = abs(signed_r)
    flip = 180.0 if signed_r < 0.0 else 0.0
    start_deg = (float(arc.start_angle) + flip) % 360.0
    end_deg = (float(arc.end_angle) + flip) % 360.0
    sweep_deg = (end_deg - start_deg) % 360.0
    if sweep_deg < 1e-6:
        sweep_deg = 360.0
    s_rad = math.radians(start_deg)
    e_rad = math.radians(start_deg + sweep_deg)
    w_mm = arc.width * IU_TO_MM
    pad_r = r_mm + 0.5 * w_mm
    return ArcNode(
        record_index=idx,
        layer_ref=lref,
        layer_id=lid,
        center=center,
        radius_mm=r_mm,
        start_deg=start_deg,
        sweep_deg=sweep_deg,
        p_start=(
            center[0] + r_mm * math.cos(s_rad),
            center[1] + r_mm * math.sin(s_rad),
        ),
        p_end=(center[0] + r_mm * math.cos(e_rad), center[1] + r_mm * math.sin(e_rad)),
        width_mm=w_mm,
        length_mm=r_mm * math.radians(sweep_deg),
        bbox=(
            center[0] - pad_r,
            center[1] - pad_r,
            center[0] + pad_r,
            center[1] + pad_r,
        ),
    )


def _pad_land_half_sizes_mm(
    pad: AltiumPcbPad, multi_layer: bool, hole_r: float
) -> tuple[float, float, bool]:
    layer_int = int(pad.layer)
    is_simple = int(pad.pad_mode or 0) == 0
    if is_simple or multi_layer or layer_int == int(PcbLayer.TOP):
        sx, sy, shape = pad.top_width, pad.top_height, int(pad.top_shape)
    elif layer_int == int(PcbLayer.BOTTOM):
        sx = pad.bot_width or pad.top_width
        sy = pad.bot_height or pad.top_height
        shape = int(pad.bot_shape or pad.top_shape)
    else:
        sx = pad.mid_width or pad.top_width
        sy = pad.mid_height or pad.top_height
        shape = int(pad.mid_shape or pad.top_shape)
    return (
        max(0.5 * sx * IU_TO_MM, hole_r),
        max(0.5 * sy * IU_TO_MM, hole_r),
        shape == 1,
    )


def _build_pad_node(
    idx: int,
    pad: AltiumPcbPad,
    ctx: PcbLayerContext,
    zstack: BoardZStack,
    layer_cache: dict[tuple[int, int], tuple[PcbLayerRef, int | None]],
) -> PadNode | None:
    multi_layer = int(pad.layer) == int(PcbLayer.MULTI_LAYER)
    single_lid: int | None = None
    if not multi_layer:
        key = (int(pad.layer), int(pad.layer_v7_save_id or 0))
        hit = layer_cache.get(key)
        if hit is None:
            lref = _layer_ref_from_ids(key[0], key[1])
            hit = (lref, ctx.resolve(lref).found)
            layer_cache[key] = hit
        single_lid = hit[1]
        if single_lid is None:
            return None
    model = zstack.model_at_mils(ctx, pad.x / 10_000.0, pad.y / 10_000.0)
    substack_idx = model.substack_id if model is not None else 0
    center = (pad.x * IU_TO_MM, pad.y * IU_TO_MM)
    hole_r = 0.5 * max(int(pad.hole_size or 0), 0) * IU_TO_MM
    plated_hole = bool(pad.is_plated) and hole_r > 0.0
    hx, hy, is_round = _pad_land_half_sizes_mm(pad, multi_layer, hole_r)
    rot_rad = math.radians(float(pad.rotation or 0.0))
    max_r = max(math.hypot(hx, hy), hole_r)
    return PadNode(
        record_index=idx,
        center=center,
        substack_index=substack_idx,
        multi_layer=multi_layer,
        plated_hole=plated_hole,
        is_round=is_round,
        single_layer=single_lid,
        half_x_mm=hx,
        half_y_mm=hy,
        cos_r=math.cos(rot_rad),
        sin_r=math.sin(rot_rad),
        max_radius_mm=max_r,
        bbox=(
            center[0] - max_r,
            center[1] - max_r,
            center[0] + max_r,
            center[1] + max_r,
        ),
    )


def _resolve_via_span_ids(
    via: AltiumPcbVia,
    ctx: PcbLayerContext,
    model: SubstackZModel,
    span_cache: dict[tuple[int, int, int], tuple[int, int, bool, bool] | None],
) -> tuple[int, int, bool, bool] | None:
    key = (model.substack_id, int(via.layer_start), int(via.layer_end))
    if key in span_cache:
        return span_cache[key]
    start_ref = PcbLayerRef.from_legacy(key[1])
    end_ref = PcbLayerRef.from_legacy(key[2])
    lookup = ctx.via_span(start_ref, end_ref)
    if lookup.status is PcbLayerLookupStatus.FOUND:
        sp = lookup.candidates[0]
        res: tuple[int, int, bool, bool] | None = (
            sp.top,
            sp.bottom,
            sp.provisional,
            False,
        )
    elif lookup.status is PcbLayerLookupStatus.AMBIGUOUS and lookup.candidates:
        sp = lookup.candidates[0]
        res = (sp.top, sp.bottom, True, True)
    else:
        tc = model.top_copper()
        bc = model.bottom_copper()
        res = (
            None
            if (tc is None or bc is None)
            else (tc.layer_id, bc.layer_id, True, False)
        )
    span_cache[key] = res
    return res


def _build_via_node(
    idx: int,
    via: AltiumPcbVia,
    ctx: PcbLayerContext,
    zstack: BoardZStack,
    span_cache: dict[tuple[int, int, int], tuple[int, int, bool, bool] | None],
) -> ViaNode | None:
    model = zstack.model_at_mils(ctx, via.x / 10_000.0, via.y / 10_000.0)
    if model is None:
        return None
    span = _resolve_via_span_ids(via, ctx, model, span_cache)
    if span is None:
        return None
    span_top, span_bot, provisional, ambiguous = span
    top_opt = model.copper_by_id.get(span_top)
    bot_opt = model.copper_by_id.get(span_bot)
    provisional = provisional or (top_opt is None) or (bot_opt is None)
    top_idx = top_opt if top_opt is not None else 0
    bot_idx = bot_opt if bot_opt is not None else max(len(model.copper_layers) - 1, 0)
    lo, hi = (top_idx, bot_idx) if top_idx <= bot_idx else (bot_idx, top_idx)
    span_ids = tuple(cu.layer_id for cu in model.copper_layers[lo : hi + 1])
    if not span_ids:
        return None
    center = (via.x * IU_TO_MM, via.y * IU_TO_MM)
    diam_mm = max(int(via.diameter or 0), 0) * IU_TO_MM
    hole_mm = max(int(via.hole_size or 0), 0) * IU_TO_MM
    rad = 0.5 * max(diam_mm, hole_mm)
    return ViaNode(
        record_index=idx,
        center=center,
        substack_index=model.substack_id,
        span_top=model.copper_layers[lo].layer_id,
        span_bottom=model.copper_layers[hi].layer_id,
        span_layer_ids=span_ids,
        provisional_span=provisional,
        ambiguous_span=ambiguous,
        radius_mm=rad,
        saved_delay_ps=float(via.propagation_delay_ps or 0.0),
        bbox=(center[0] - rad, center[1] - rad, center[0] + rad, center[1] + rad),
    )


def _build_fill_area_with_layer(
    fill: AltiumPcbFill, lref: PcbLayerRef, lid: int
) -> AreaNode:
    ax, ay = fill.pos1_x * IU_TO_MM, fill.pos1_y * IU_TO_MM
    bx, by = fill.pos2_x * IU_TO_MM, fill.pos2_y * IU_TO_MM
    cx, cy = 0.5 * (ax + bx), 0.5 * (ay + by)
    hx, hy = 0.5 * abs(bx - ax), 0.5 * abs(by - ay)
    rad = math.radians(float(fill.rotation or 0.0))
    c, s = math.cos(rad), math.sin(rad)
    ring = tuple(
        (cx + lx * c - ly * s, cy + lx * s + ly * c)
        for lx, ly in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))
    )
    return AreaNode(layer_id=lid, layer_ref=lref, ring=ring, bbox=ring_bbox(ring))


def _build_region_area_with_layer(
    region: AltiumPcbRegion | AltiumPcbShapeBasedRegion, lref: PcbLayerRef, lid: int
) -> AreaNode:
    ring = tuple(
        (pt.x_mils * 0.0254, pt.y_mils * 0.0254) for pt in region.outline_vertices
    )
    holes = tuple(
        tuple((pt.x_mils * 0.0254, pt.y_mils * 0.0254) for pt in h)
        for h in region.hole_vertices
        if len(h) >= 3
    )
    hole_bboxes = tuple(ring_bbox(h) for h in holes)
    return AreaNode(
        layer_id=lid,
        layer_ref=lref,
        ring=ring,
        bbox=ring_bbox(ring),
        holes=holes,
        hole_bboxes=hole_bboxes,
    )


def _disk_touches_tracks_or_arcs(
    center: tuple[float, float],
    radius_mm: float,
    bbox: tuple[float, float, float, float],
    bucket: _LayerIndex,
) -> bool:
    if bucket.tracks:
        for ti in bucket.track_grid.query(bbox):
            tr = bucket.tracks[ti]
            if bboxes_within(bbox, tr.bbox) and (
                point_segment_dist(center, tr.p0, tr.p1)
                <= radius_mm + 0.5 * tr.width_mm + TOUCH_TOL_MM
            ):
                return True
    if bucket.arcs:
        for ai in bucket.arc_grid.query(bbox):
            ar = bucket.arcs[ai]
            if bboxes_within(bbox, ar.bbox) and (
                point_to_arc_dist(center, ar)
                <= radius_mm + 0.5 * ar.width_mm + TOUCH_TOL_MM
            ):
                return True
    return False


def _disk_touches_pads_or_vias(
    center: tuple[float, float],
    radius_mm: float,
    bbox: tuple[float, float, float, float],
    layer_id: int,
    prims: NetPrimitives,
    touch: _NetTouchIndex,
    bucket: _LayerIndex | None,
    skip_via_record: int | None,
) -> bool:
    pad_thr = radius_mm + TOUCH_TOL_MM
    if bucket is not None and bucket.pads:
        for pi in bucket.pad_grid.query(bbox):
            pad = bucket.pads[pi]
            if (
                bboxes_within(bbox, pad.bbox)
                and point_dist_to_pad(center, pad) <= pad_thr
            ):
                return True
    if touch.ml_pads:
        for pi in touch.ml_pad_grid.query(bbox):
            pad = touch.ml_pads[pi]
            if (
                bboxes_within(bbox, pad.bbox)
                and point_dist_to_pad(center, pad) <= pad_thr
            ):
                return True
    if prims.vias:
        for vi in touch.via_grid.query(bbox):
            via = prims.vias[vi]
            if (
                via.record_index == skip_via_record
                or layer_id not in via.span_layer_ids
            ):
                continue
            if (
                bboxes_within(bbox, via.bbox)
                and dist2d(center, via.center)
                <= radius_mm + via.radius_mm + TOUCH_TOL_MM
            ):
                return True
    return False


def _disk_touches_areas(
    center: tuple[float, float],
    radius_mm: float,
    bbox: tuple[float, float, float, float],
    bucket: _LayerIndex,
) -> bool:
    if not bucket.areas:
        return False
    for ai in bucket.area_grid.query(bbox):
        area = bucket.areas[ai]
        if bboxes_within(bbox, area.bbox) and area_touches_disk(
            area, center, radius_mm
        ):
            return True
    return False


def _disk_touches_net_layer(
    center: tuple[float, float],
    radius_mm: float,
    layer_id: int,
    prims: NetPrimitives,
    skip_via_record: int | None,
) -> bool:
    touch = prims.touch_index()
    bucket = touch.layers.get(layer_id)
    bbox = (
        center[0] - radius_mm,
        center[1] - radius_mm,
        center[0] + radius_mm,
        center[1] + radius_mm,
    )
    if bucket is not None and _disk_touches_tracks_or_arcs(
        center, radius_mm, bbox, bucket
    ):
        return True
    if _disk_touches_pads_or_vias(
        center, radius_mm, bbox, layer_id, prims, touch, bucket, skip_via_record
    ):
        return True
    return bucket is not None and _disk_touches_areas(center, radius_mm, bbox, bucket)


def _pad_touches_vias_or_pads(
    pad: PadNode,
    layer_id: int,
    prims: NetPrimitives,
    touch: _NetTouchIndex,
    bucket: _LayerIndex | None,
) -> bool:
    if prims.vias:
        for vi in touch.via_grid.query(pad.bbox):
            via = prims.vias[vi]
            if layer_id not in via.span_layer_ids:
                continue
            if (
                bboxes_within(pad.bbox, via.bbox)
                and point_dist_to_pad(via.center, pad) <= via.radius_mm + TOUCH_TOL_MM
            ):
                return True
    if bucket is not None and bucket.pads:
        for pi in bucket.pad_grid.query(pad.bbox):
            other = bucket.pads[pi]
            if (
                other.record_index != pad.record_index
                and bboxes_within(pad.bbox, other.bbox)
                and pads_touch_2d(pad, other)
            ):
                return True
    if touch.ml_pads:
        for pi in touch.ml_pad_grid.query(pad.bbox):
            other = touch.ml_pads[pi]
            if (
                other.record_index != pad.record_index
                and bboxes_within(pad.bbox, other.bbox)
                and pads_touch_2d(pad, other)
            ):
                return True
    return False


def _pad_touches_net_layer(pad: PadNode, layer_id: int, prims: NetPrimitives) -> bool:
    touch = prims.touch_index()
    bucket = touch.layers.get(layer_id)
    if bucket is not None and bucket.tracks:
        for ti in bucket.track_grid.query(pad.bbox):
            tr = bucket.tracks[ti]
            if bboxes_within(pad.bbox, tr.bbox) and segment_touches_pad(
                tr.p0, tr.p1, 0.5 * tr.width_mm, pad
            ):
                return True
    if bucket is not None and bucket.arcs:
        for ai in bucket.arc_grid.query(pad.bbox):
            ar = bucket.arcs[ai]
            if bboxes_within(pad.bbox, ar.bbox):
                hw = 0.5 * ar.width_mm
                if (
                    point_dist_to_pad(ar.p_start, pad) <= hw + TOUCH_TOL_MM
                    or point_dist_to_pad(ar.p_end, pad) <= hw + TOUCH_TOL_MM
                    or point_to_arc_dist(pad.center, ar)
                    <= pad.max_radius_mm + hw + TOUCH_TOL_MM
                ):
                    return True
    if _pad_touches_vias_or_pads(pad, layer_id, prims, touch, bucket):
        return True
    return bucket is not None and _disk_touches_areas(
        pad.center, pad.max_radius_mm, pad.bbox, bucket
    )


class _NetGraph:
    """Per-net 3D copper Dijkstra graph."""

    def __init__(
        self,
        index: BoardCopperIndex,
        prims: NetPrimitives,
        is_diff: bool,
        *,
        mode: str = "strict",
    ) -> None:
        self._ctx = index.ctx
        self._prims = prims
        # node tuples: ("track", idx) | ("arc", idx) | ("pad", idx) | ("via", idx, lid) | ("area", idx)
        self._nodes: list[tuple[str, int, int]] = []
        self._cost: list[float] = []
        self._pad_nodes: dict[int, list[int]] = {}
        by_layer: dict[int, list[int]] = {}
        pad_nodes_by_idx: list[list[tuple[int, int]]] = [[] for _ in prims.pads]
        via_nodes: list[list[tuple[int, int]]] = [[] for _ in prims.vias]

        self._add_planar_nodes(index, prims, is_diff, by_layer)
        self._add_pad_and_via_nodes(index, prims, by_layer, pad_nodes_by_idx, via_nodes)
        self._adj: list[list[tuple[int, float]]] = [[] for _ in self._nodes]
        self._connect_same_layer(by_layer, mode=mode)
        self._connect_barrels(index, pad_nodes_by_idx, via_nodes)

    def _add_planar_nodes(
        self,
        index: BoardCopperIndex,
        prims: NetPrimitives,
        is_diff: bool,
        by_layer: dict[int, list[int]],
    ) -> None:
        for ti, tr in enumerate(prims.tracks):
            nid = len(self._nodes)
            self._nodes.append(("track", ti, tr.layer_id))
            self._cost.append(index.track_delay_cost(tr, is_diff))
            by_layer.setdefault(tr.layer_id, []).append(nid)
        for ai, ar in enumerate(prims.arcs):
            nid = len(self._nodes)
            self._nodes.append(("arc", ai, ar.layer_id))
            self._cost.append(index.arc_delay_cost(ar, is_diff))
            by_layer.setdefault(ar.layer_id, []).append(nid)
        for ri, area in enumerate(prims.areas):
            nid = len(self._nodes)
            self._nodes.append(("area", ri, area.layer_id))
            self._cost.append(0.0)
            by_layer.setdefault(area.layer_id, []).append(nid)

    def _add_pad_and_via_nodes(
        self,
        index: BoardCopperIndex,
        prims: NetPrimitives,
        by_layer: dict[int, list[int]],
        pad_nodes_by_idx: list[list[tuple[int, int]]],
        via_nodes: list[list[tuple[int, int]]],
    ) -> None:
        for pi, pad in enumerate(prims.pads):
            if pad.multi_layer:
                model = (
                    index.zstack.models[pad.substack_index]
                    if 0 <= pad.substack_index < len(index.zstack.models)
                    else index.zstack.primary_model()
                )
                if model is not None:
                    for cu in model.copper_layers:
                        nid = len(self._nodes)
                        self._nodes.append(("pad", pi, cu.layer_id))
                        self._cost.append(0.0)
                        by_layer.setdefault(cu.layer_id, []).append(nid)
                        self._pad_nodes.setdefault(pad.record_index, []).append(nid)
                        pad_nodes_by_idx[pi].append((nid, cu.layer_id))
            elif pad.single_layer is not None:
                nid = len(self._nodes)
                self._nodes.append(("pad", pi, pad.single_layer))
                self._cost.append(0.0)
                by_layer.setdefault(pad.single_layer, []).append(nid)
                self._pad_nodes.setdefault(pad.record_index, []).append(nid)
                pad_nodes_by_idx[pi].append((nid, pad.single_layer))
        for vi, via in enumerate(prims.vias):
            for lid in via.span_layer_ids:
                nid = len(self._nodes)
                self._nodes.append(("via", vi, lid))
                self._cost.append(0.0)
                by_layer.setdefault(lid, []).append(nid)
                via_nodes[vi].append((nid, lid))

    def _node_bbox(
        self, node: tuple[str, int, int]
    ) -> tuple[float, float, float, float]:
        kind, idx, _ = node
        if kind == "track":
            return self._prims.tracks[idx].bbox
        if kind == "arc":
            return self._prims.arcs[idx].bbox
        if kind == "pad":
            return self._prims.pads[idx].bbox
        if kind == "via":
            return self._prims.vias[idx].bbox
        return self._prims.areas[idx].bbox

    def _collect_min_pv_dist(
        self, ids: list[int], grid: SpatialGrid
    ) -> dict[int, float]:
        min_pv_dist: dict[int, float] = {}
        for pv_id in ids:
            pv = self._nodes[pv_id]
            if pv[0] not in ("pad", "via"):
                continue
            bpv = self._node_bbox(pv)
            best_d = math.inf
            for other_id in grid.query(bpv):
                other = self._nodes[other_id]
                if other[0] not in ("track", "arc"):
                    continue
                if bboxes_within(bpv, self._node_bbox(other)) and _nodes_touch_2d(
                    pv, other, self._prims, allow_copper_width=False
                ):
                    d = _pv_linear_dist(pv, other, self._prims)
                    if d is not None and d < best_d:
                        best_d = d
            if math.isfinite(best_d):
                min_pv_dist[pv_id] = best_d
        return min_pv_dist

    def _layer_pair_edge_cost(
        self, na: tuple[str, int, int], nb: tuple[str, int, int], *, allow_w: bool
    ) -> float:
        ac = area_edge_cost(na, nb, self._prims)
        if ac is not None:
            edge_cost = ac
        elif na[0] in ("pad", "via") and nb[0] in ("pad", "via"):
            edge_cost = pad_via_pair_bridge_cost(na, nb, self._prims)
        elif na[0] == "track" and nb[0] == "track":
            _, _, d_tt = track_track_closest_params(
                self._prims.tracks[na[1]], self._prims.tracks[nb[1]]
            )
            edge_cost = (d_tt * 6.0 + 1e-4) if d_tt > TOUCH_TOL_MM else 0.0
        elif (na[0] == "via" and nb[0] == "track") or (
            na[0] == "track" and nb[0] == "via"
        ):
            bridge = offcenter_bridge_step(na, nb, self._prims)
            edge_cost = bridge.length_mm * 6.0 if bridge is not None else 0.0
        elif pv_linear_enters_body(na, nb, self._prims):
            edge_cost = 0.0
        else:
            bridge = offcenter_bridge_step(na, nb, self._prims)
            edge_cost = bridge.length_mm * 6.0 if bridge is not None else 0.0
        if allow_w and not _nodes_touch_2d(
            na, nb, self._prims, allow_copper_width=False
        ):
            edge_cost += 100.0
        return edge_cost

    def _connect_layer_bucket(self, ids: list[int], mode: str) -> None:
        if len(ids) < 2:
            return
        grid = SpatialGrid()
        for node_id in ids:
            grid.insert(node_id, self._node_bbox(self._nodes[node_id]))
        allow_w = mode == "fallback"
        min_pv_dist = self._collect_min_pv_dist(ids, grid) if mode == "strict" else {}
        for a in ids:
            na = self._nodes[a]
            ba = self._node_bbox(na)
            for b in grid.query(ba):
                if b <= a:
                    continue
                nb = self._nodes[b]
                if not bboxes_within(ba, self._node_bbox(nb)):
                    continue
                if not _nodes_touch_2d(na, nb, self._prims, allow_copper_width=allow_w):
                    continue
                if mode == "strict" and not self._strict_pv_linear_allowed(
                    a, b, na, nb, min_pv_dist
                ):
                    continue
                edge_cost = self._layer_pair_edge_cost(na, nb, allow_w=allow_w)
                self._adj[a].append((b, edge_cost))
                self._adj[b].append((a, edge_cost))

    def _strict_pv_linear_allowed(
        self,
        a: int,
        b: int,
        na: tuple[str, int, int],
        nb: tuple[str, int, int],
        min_pv_dist: dict[int, float],
    ) -> bool:
        if na[0] in ("pad", "via") and nb[0] in ("track", "arc"):
            pv_id, pv, lin = a, na, nb
        elif nb[0] in ("pad", "via") and na[0] in ("track", "arc"):
            pv_id, pv, lin = b, nb, na
        else:
            return True
        if pv[0] == "via" and lin[0] == "track":
            return True
        if pv_linear_enters_body(na, nb, self._prims):
            return True
        best_d = min_pv_dist.get(pv_id)
        if best_d is None:
            return True
        d = _pv_linear_dist(pv, lin, self._prims)
        return d is None or d <= best_d + TOUCH_TOL_MM

    def _connect_same_layer(
        self, by_layer: dict[int, list[int]], *, mode: str = "strict"
    ) -> None:
        for ids in by_layer.values():
            self._connect_layer_bucket(ids, mode)

    def _connect_vertical_pairs(
        self, model: SubstackZModel | None, entries: list[tuple[int, int]]
    ) -> None:
        active = [(node, lid) for node, lid in entries if self._adj[node]]
        for i in range(len(active)):
            na, la = active[i]
            for j in range(i + 1, len(active)):
                nb, lb = active[j]
                pair = model.layer_pair_z_delay(la, lb) if model is not None else None
                cost = pair[1] if pair is not None else 0.0
                self._adj[na].append((nb, cost))
                self._adj[nb].append((na, cost))

    def _connect_barrels(
        self,
        index: BoardCopperIndex,
        pad_nodes_by_idx: list[list[tuple[int, int]]],
        via_nodes: list[list[tuple[int, int]]],
    ) -> None:
        for vi, entries in enumerate(via_nodes):
            via = self._prims.vias[vi]
            model = (
                index.zstack.models[via.substack_index]
                if 0 <= via.substack_index < len(index.zstack.models)
                else index.zstack.primary_model()
            )
            self._connect_vertical_pairs(model, entries)
        for pi, pad in enumerate(self._prims.pads):
            if not (pad.multi_layer and pad.plated_hole):
                continue
            model = (
                index.zstack.models[pad.substack_index]
                if 0 <= pad.substack_index < len(index.zstack.models)
                else index.zstack.primary_model()
            )
            self._connect_vertical_pairs(model, pad_nodes_by_idx[pi])

    def shortest_path(
        self, start_pad_rec: int, end_pad_rec: int
    ) -> list[PathStep] | None:
        """Return ordered path steps between two pad record indices."""
        starts = self._pad_nodes.get(start_pad_rec)
        goal_list = self._pad_nodes.get(end_pad_rec)
        if not starts or not goal_list:
            return None
        goals = set(goal_list)
        n = len(self._nodes)
        dist = [math.inf] * n
        prev = [-1] * n
        heap: list[tuple[float, int]] = []
        for s in starts:
            dist[s] = self._cost[s]
            heapq.heappush(heap, (dist[s], s))
        reached: int | None = None
        while heap:
            cost, node = heapq.heappop(heap)
            if cost > dist[node] + 1e-12:
                continue
            if node in goals:
                reached = node
                break
            for nxt, edge_cost in self._adj[node]:
                cand = cost + edge_cost + self._cost[nxt]
                if cand + 1e-12 < dist[nxt]:
                    dist[nxt] = cand
                    prev[nxt] = node
                    heapq.heappush(heap, (cand, nxt))
        if reached is None:
            return None
        chain: list[int] = []
        cur = reached
        while cur != -1:
            chain.append(cur)
            cur = prev[cur]
        chain.reverse()
        return extract_trimmed_steps(self._nodes, chain, self._prims, self._ctx)


def _pv_linear_dist(
    pv: tuple[str, int, int], lin: tuple[str, int, int], prims: NetPrimitives
) -> float | None:
    center = prims.pads[pv[1]].center if pv[0] == "pad" else prims.vias[pv[1]].center
    if lin[0] == "track":
        tr = prims.tracks[lin[1]]
        return point_segment_dist(center, tr.p0, tr.p1) if tr.length_mm > 1e-6 else None
    ar = prims.arcs[lin[1]]
    return point_to_arc_dist(center, ar) if ar.length_mm > 1e-6 else None


def _nodes_touch_2d(
    a: tuple[str, int, int],
    b: tuple[str, int, int],
    prims: NetPrimitives,
    *,
    allow_copper_width: bool = False,
) -> bool:
    ka, ia, _ = a
    kb, ib, _ = b
    if ka == "area":
        return _area_touches_node(prims.areas[ia], kb, ib, prims)
    if kb == "area":
        return _area_touches_node(prims.areas[ib], ka, ia, prims)
    if ka == "arc":
        return _arc_touches_node(
            prims.arcs[ia], kb, ib, prims, allow_copper_width=allow_copper_width
        )
    if kb == "arc":
        return _arc_touches_node(
            prims.arcs[ib], ka, ia, prims, allow_copper_width=allow_copper_width
        )
    return _core_nodes_touch(
        ka, ia, kb, ib, prims, allow_copper_width=allow_copper_width
    )


def _core_nodes_touch(
    ka: str,
    ia: int,
    kb: str,
    ib: int,
    prims: NetPrimitives,
    *,
    allow_copper_width: bool = False,
) -> bool:
    if ka > kb:
        ka, ia, kb, ib = kb, ib, ka, ia
    if ka == "pad" and kb == "pad":
        return pads_touch_2d(prims.pads[ia], prims.pads[ib])
    if ka == "pad" and kb == "track":
        tr = prims.tracks[ib]
        return segment_touches_pad(tr.p0, tr.p1, 0.5 * tr.width_mm, prims.pads[ia])
    if ka == "pad" and kb == "via":
        v = prims.vias[ib]
        return point_dist_to_pad(v.center, prims.pads[ia]) <= v.radius_mm + TOUCH_TOL_MM
    if ka == "track" and kb == "track":
        return track_touches_track(
            prims.tracks[ia], prims.tracks[ib], allow_copper_width=True
        )
    if ka == "track" and kb == "via":
        tr, v = prims.tracks[ia], prims.vias[ib]
        return (
            point_segment_dist(v.center, tr.p0, tr.p1)
            <= v.radius_mm + 0.5 * tr.width_mm + 1e-4
        )
    va, vb = prims.vias[ia], prims.vias[ib]
    return dist2d(va.center, vb.center) <= va.radius_mm + vb.radius_mm + TOUCH_TOL_MM


def _arc_touches_node(
    arc: ArcNode,
    kind: str,
    idx: int,
    prims: NetPrimitives,
    *,
    allow_copper_width: bool = False,
) -> bool:
    hw = 0.5 * arc.width_mm
    if kind == "track":
        tr = prims.tracks[idx]
        thr = (
            (hw + 0.5 * tr.width_mm + TOUCH_TOL_MM)
            if allow_copper_width
            else TOUCH_TOL_MM
        )
        return (
            point_segment_dist(arc.p_start, tr.p0, tr.p1) <= thr
            or point_segment_dist(arc.p_end, tr.p0, tr.p1) <= thr
            or point_to_arc_dist(tr.p0, arc) <= thr
            or point_to_arc_dist(tr.p1, arc) <= thr
        )
    if kind == "arc":
        ob = prims.arcs[idx]
        thr = (
            (hw + 0.5 * ob.width_mm + TOUCH_TOL_MM)
            if allow_copper_width
            else TOUCH_TOL_MM
        )
        return (
            point_to_arc_dist(ob.p_start, arc) <= thr
            or point_to_arc_dist(ob.p_end, arc) <= thr
            or point_to_arc_dist(arc.p_start, ob) <= thr
            or point_to_arc_dist(arc.p_end, ob) <= thr
        )
    if kind == "via":
        v = prims.vias[idx]
        return point_to_arc_dist(v.center, arc) <= v.radius_mm + hw + TOUCH_TOL_MM
    p = prims.pads[idx]
    return (
        point_dist_to_pad(arc.p_start, p) <= hw + TOUCH_TOL_MM
        or point_dist_to_pad(arc.p_end, p) <= hw + TOUCH_TOL_MM
        or point_to_arc_dist(p.center, arc) <= p.max_radius_mm + hw + TOUCH_TOL_MM
    )


def _area_touches_node(
    area: AreaNode, kind: str, idx: int, prims: NetPrimitives
) -> bool:
    if kind == "track":
        tr = prims.tracks[idx]
        r = 0.5 * tr.width_mm
        mid = (0.5 * (tr.p0[0] + tr.p1[0]), 0.5 * (tr.p0[1] + tr.p1[1]))
        return (
            area_touches_disk(area, tr.p0, r)
            or area_touches_disk(area, tr.p1, r)
            or area_touches_disk(area, mid, r)
        )
    if kind == "arc":
        ar = prims.arcs[idx]
        r = 0.5 * ar.width_mm
        return area_touches_disk(area, ar.p_start, r) or area_touches_disk(
            area, ar.p_end, r
        )
    if kind == "via":
        v = prims.vias[idx]
        return area_touches_disk(area, v.center, v.radius_mm)
    if kind == "pad":
        p = prims.pads[idx]
        return area_touches_disk(area, p.center, p.max_radius_mm)
    ob = prims.areas[idx]
    return any(area_touches_disk(area, pt, 0.0) for pt in ob.ring) or any(
        area_touches_disk(ob, pt, 0.0) for pt in area.ring
    )


class BoardCopperIndex:
    """Indexed 3D board primitives grouped by net, plus pin and class lookup tables."""

    def __init__(
        self,
        doc: AltiumPcbDoc,
        velocity: VelocityResolver,
        *,
        populate: bool = True,
        allowed_net_ids: frozenset[int] | None = None,
    ) -> None:
        self.doc = doc
        self.ctx = doc.layers()
        self.zstack = BoardZStack.from_context(self.ctx)
        self.velocity = velocity
        self.by_net: dict[int, NetPrimitives] = {}
        self.unnetted_vias: list[ViaNode] = []
        self.unnetted_th_pads: list[PadNode] = []
        self.diff_pair_nets = self._collect_diff_pair_nets()
        self.plane_net_by_layer = self._collect_plane_net_by_layer()
        self.pad_by_comp_pin, self.pad_index_to_net = self._index_pads_by_pin()
        self.xsignal_classes_by_name = _index_xsignal_classes(doc.xsignal_classes)
        self.net_classes_by_name = _index_net_classes(doc.net_classes)
        if populate:
            self.populate_primitives(allowed_net_ids)

    def _collect_diff_pair_nets(self) -> set[int]:
        name_to_idx = {n.name.strip().lower(): i for i, n in enumerate(self.doc.nets)}
        out: set[int] = set()
        for dp in self.doc.differential_pairs:
            for nm in (dp.positive_net_name, dp.negative_net_name):
                if nm:
                    idx = name_to_idx.get(nm.strip().lower())
                    if idx is not None:
                        out.add(idx)
        return out

    def _collect_plane_net_by_layer(self) -> dict[int, int]:
        out: dict[int, int] = {}
        board = getattr(self.doc, "board", None)
        props = getattr(board, "properties", None) if board is not None else None
        if not isinstance(props, dict):
            return out
        name_to_idx = {n.name.strip().lower(): i for i, n in enumerate(self.doc.nets)}
        for plane_num in range(1, 17):
            raw = props.get(f"PLANE{plane_num}NETNAME")
            if not isinstance(raw, str):
                continue
            net_key = raw.strip().lower()
            if not net_key or net_key in ("(no net)", "(multiple nets)", "no net"):
                continue
            nid = name_to_idx.get(net_key)
            if nid is None:
                continue
            lref = PcbLayerRef.internal_plane(plane_num)
            lid = self.ctx.resolve(lref).found
            if lid is not None:
                out[lid] = nid
        return out

    def _index_pads_by_pin(
        self,
    ) -> tuple[dict[tuple[str, str], list[int]], list[int | None]]:
        net_count = len(self.doc.nets)
        by_pin: dict[tuple[str, str], list[int]] = {}
        pad_nets: list[int | None] = []
        comps = self.doc.components
        for idx, pad in enumerate(self.doc.pads):
            pad_nets.append(_valid_net_index(pad.net_index, net_count))
            cidx = pad.component_index
            if cidx is not None and 0 <= cidx < len(comps):
                des = (comps[cidx].designator or "").strip().lower()
                if des:
                    key = (des, (pad.designator or "").strip().lower())
                    by_pin.setdefault(key, []).append(idx)
        return by_pin, pad_nets

    def _net_bucket(self, nid: int) -> NetPrimitives:
        bucket = self.by_net.get(nid)
        if bucket is None:
            bucket = NetPrimitives()
            self.by_net[nid] = bucket
        return bucket

    def _resolve_layer_cached(
        self,
        legacy_layer: int,
        v7_id: int,
        cache: dict[tuple[int, int], tuple[PcbLayerRef, int | None]],
    ) -> tuple[PcbLayerRef, int | None]:
        key = (legacy_layer, v7_id)
        hit = cache.get(key)
        if hit is not None:
            return hit
        lref = _layer_ref_from_ids(legacy_layer, v7_id)
        hit = (lref, self.ctx.resolve(lref).found)
        cache[key] = hit
        return hit

    def _populate_tracks_and_arcs(
        self,
        net_count: int,
        layer_cache: dict[tuple[int, int], tuple[PcbLayerRef, int | None]],
        allowed_net_ids: frozenset[int] | None,
    ) -> None:
        for idx, tr in enumerate(self.doc.tracks):
            if tr.is_keepout or bool(getattr(tr, "_flags1_raw", 0) & 0x10):
                continue
            nid = _valid_net_index(tr.net_index, net_count)
            if nid is None or (
                allowed_net_ids is not None and nid not in allowed_net_ids
            ):
                continue
            lref, lid = self._resolve_layer_cached(
                int(tr.layer), int(tr.v7_layer_id or 0), layer_cache
            )
            if lid is not None:
                p0 = (tr.start_x * IU_TO_MM, tr.start_y * IU_TO_MM)
                p1 = (tr.end_x * IU_TO_MM, tr.end_y * IU_TO_MM)
                w_mm = tr.width * IU_TO_MM
                half = 0.5 * w_mm
                self._net_bucket(nid).tracks.append(
                    TrackNode(
                        record_index=idx,
                        layer_ref=lref,
                        layer_id=lid,
                        p0=p0,
                        p1=p1,
                        width_mm=w_mm,
                        length_mm=dist2d(p0, p1),
                        bbox=(
                            min(p0[0], p1[0]) - half,
                            min(p0[1], p1[1]) - half,
                            max(p0[0], p1[0]) + half,
                            max(p0[1], p1[1]) + half,
                        ),
                    )
                )
        for idx, ar in enumerate(self.doc.arcs):
            if ar.is_keepout or bool(getattr(ar, "_flags1_raw", 0) & 0x10):
                continue
            nid = _valid_net_index(ar.net_index, net_count)
            if nid is None or (
                allowed_net_ids is not None and nid not in allowed_net_ids
            ):
                continue
            lref, lid = self._resolve_layer_cached(
                int(ar.layer), int(ar.v7_layer_id or 0), layer_cache
            )
            if lid is not None:
                self._net_bucket(nid).arcs.append(_build_arc_node(idx, ar, lref, lid))

    def _populate_pads_and_vias(
        self,
        net_count: int,
        layer_cache: dict[tuple[int, int], tuple[PcbLayerRef, int | None]],
        span_cache: dict[tuple[int, int, int], tuple[int, int, bool, bool] | None],
        allowed_net_ids: frozenset[int] | None,
    ) -> None:
        for idx, pad in enumerate(self.doc.pads):
            nid = _valid_net_index(pad.net_index, net_count)
            if allowed_net_ids is not None and (
                nid is None or nid not in allowed_net_ids
            ):
                continue
            node_p = _build_pad_node(idx, pad, self.ctx, self.zstack, layer_cache)
            if node_p is None:
                continue
            if nid is not None:
                self._net_bucket(nid).pads.append(node_p)
            elif node_p.multi_layer and node_p.plated_hole:
                self.unnetted_th_pads.append(node_p)
        for idx, via in enumerate(self.doc.vias):
            if getattr(via, "drill_layer_pair_type", 0) == 2:
                continue
            nid = _valid_net_index(via.net_index, net_count)
            if allowed_net_ids is not None and (
                nid is None or nid not in allowed_net_ids
            ):
                continue
            node_v = _build_via_node(idx, via, self.ctx, self.zstack, span_cache)
            if node_v is None:
                continue
            if nid is not None:
                self._net_bucket(nid).vias.append(node_v)
            else:
                self.unnetted_vias.append(node_v)

    def populate_primitives(
        self, allowed_net_ids: frozenset[int] | None = None
    ) -> None:
        net_count = len(self.doc.nets)
        layer_cache: dict[tuple[int, int], tuple[PcbLayerRef, int | None]] = {}
        span_cache: dict[tuple[int, int, int], tuple[int, int, bool, bool] | None] = {}
        self._populate_tracks_and_arcs(net_count, layer_cache, allowed_net_ids)
        self._populate_pads_and_vias(
            net_count, layer_cache, span_cache, allowed_net_ids
        )
        self._populate_areas(net_count, layer_cache, allowed_net_ids)

    def _populate_areas(
        self,
        net_count: int,
        layer_cache: dict[tuple[int, int], tuple[PcbLayerRef, int | None]],
        allowed_net_ids: frozenset[int] | None = None,
    ) -> None:
        for fill in self.doc.fills:
            if fill.is_keepout:
                continue
            nid = _valid_net_index(fill.net_index, net_count)
            if nid is None or (
                allowed_net_ids is not None and nid not in allowed_net_ids
            ):
                continue
            lref, lid = self._resolve_layer_cached(
                int(fill.layer), int(fill.v7_layer_id or 0), layer_cache
            )
            if lid is not None:
                self._net_bucket(nid)._raw_fills.append((fill, lref, lid))
        regions = self.doc.regions if self.doc.regions else self.doc.shapebased_regions
        for region in regions:
            if (
                region.is_keepout
                or (int(getattr(region, "_flags1_raw", 0)) & 0x10) != 0
                or region.region_kind != PcbRegionKind.COPPER
                or len(region.outline_vertices) < 3
            ):
                continue
            nid = _valid_net_index(region.net_index, net_count)
            if nid is None or (
                allowed_net_ids is not None and nid not in allowed_net_ids
            ):
                continue
            v7_id = int(region.v7_layer) if isinstance(region.v7_layer, int) else 0
            lref, lid = self._resolve_layer_cached(
                int(region.layer), v7_id, layer_cache
            )
            if lid is not None:
                self._net_bucket(nid)._raw_regions.append((region, lref, lid))

    def analyze_all_barrels(
        self, allowed_nets: set[str] | None = None
    ) -> list[ViaTransitionTiming]:
        """Analyze via and plated through-hole pad barrels (optionally filtered by net name)."""
        results: list[ViaTransitionTiming] = []
        for nid, prims in self.by_net.items():
            net_name = self.doc.nets[nid].name
            if (
                allowed_nets is not None
                and net_name.strip().lower() not in allowed_nets
            ):
                continue
            for via in prims.vias:
                results.append(self.analyze_via_barrel(via, prims, net_name, None))
            for pad in prims.pads:
                if pad.multi_layer and pad.plated_hole:
                    barrel = self.analyze_pad_barrel(pad, prims, net_name)
                    if barrel is not None:
                        results.append(barrel)
        if allowed_nets is None:
            for via in self.unnetted_vias:
                results.append(self.analyze_via_barrel(via, None, None, None))
            for pad in self.unnetted_th_pads:
                barrel = self.analyze_pad_barrel(pad, None, None)
                if barrel is not None:
                    results.append(barrel)
        results.sort(key=lambda item: (item.kind, item.record_index))
        return results

    def _via_connects_plane(self, via: ViaNode, lid: int) -> bool:
        rec = self.doc.vias[via.record_index]
        if getattr(rec, "plane_connect_style", 0) == 2:
            return False
        nid = _valid_net_index(rec.net_index, len(self.doc.nets))
        return nid is not None and self.plane_net_by_layer.get(lid) == nid

    def _pad_connects_plane(self, pad: PadNode, lid: int) -> bool:
        rec = self.doc.pads[pad.record_index]
        if getattr(rec, "plane_connection_style", 0) == 2:
            return False
        nid = _valid_net_index(rec.net_index, len(self.doc.nets))
        return nid is not None and self.plane_net_by_layer.get(lid) == nid

    def connected_layers_for_via(
        self, via: ViaNode, prims: NetPrimitives | None
    ) -> list[int]:
        """Return ordered copper layer ids touched by copper on this via's net."""
        if prims is None:
            return []
        return [
            lid
            for lid in via.span_layer_ids
            if self._via_connects_plane(via, lid)
            or _disk_touches_net_layer(
                via.center, via.radius_mm, lid, prims, via.record_index
            )
        ]

    def connected_layer_span_for_via(
        self, via: ViaNode, prims: NetPrimitives | None
    ) -> tuple[int, int] | None:
        """Return (first, last) connected copper layer ids along a via span."""
        if prims is None:
            return None
        first_pos: int | None = None
        for idx, lid in enumerate(via.span_layer_ids):
            if self._via_connects_plane(via, lid) or _disk_touches_net_layer(
                via.center, via.radius_mm, lid, prims, via.record_index
            ):
                first_pos = idx
                break
        if first_pos is None:
            return None
        first_id = via.span_layer_ids[first_pos]
        for lid in reversed(via.span_layer_ids[first_pos + 1 :]):
            if self._via_connects_plane(via, lid) or _disk_touches_net_layer(
                via.center, via.radius_mm, lid, prims, via.record_index
            ):
                return (first_id, lid)
        return (first_id, first_id)

    def connected_layers_for_pad(
        self, pad: PadNode, model: SubstackZModel, prims: NetPrimitives | None
    ) -> list[int]:
        """Return ordered copper layer ids touched by copper on this pad's net."""
        if prims is None:
            return []
        return [
            cu.layer_id
            for cu in model.copper_layers
            if self._pad_connects_plane(pad, cu.layer_id)
            or _pad_touches_net_layer(pad, cu.layer_id, prims)
        ]

    def connected_layer_span_for_pad(
        self, pad: PadNode, model: SubstackZModel, prims: NetPrimitives | None
    ) -> tuple[int, int] | None:
        """Return (first, last) connected copper layer ids along a plated TH pad."""
        if prims is None:
            return None
        first_pos: int | None = None
        for idx, cu in enumerate(model.copper_layers):
            if self._pad_connects_plane(pad, cu.layer_id) or _pad_touches_net_layer(
                pad, cu.layer_id, prims
            ):
                first_pos = idx
                break
        if first_pos is None:
            return None
        first_id = model.copper_layers[first_pos].layer_id
        for cu in reversed(model.copper_layers[first_pos + 1 :]):
            if self._pad_connects_plane(pad, cu.layer_id) or _pad_touches_net_layer(
                pad, cu.layer_id, prims
            ):
                return (first_id, cu.layer_id)
        return (first_id, first_id)

    def xsignal_net_ids(self, xs: AltiumPcbXSignal) -> list[int]:
        """Resolve ordered unique net indices touched by an xSignal's pins in O(|pins|)."""
        ordered: list[int] = []
        seen: set[int] = set()
        for i, pin_tok in enumerate(xs.pins):
            uid = xs.pin_unique_ids[i] if i < len(xs.pin_unique_ids) else None
            pad_idx = self._resolve_pin(pin_tok, uid)
            if pad_idx is None:
                continue
            nid = self.pad_index_to_net[pad_idx]
            if nid is not None and nid not in seen:
                seen.add(nid)
                ordered.append(nid)
        return ordered

    def xsignal_net_names(self, xs: AltiumPcbXSignal) -> list[str]:
        """Resolve ordered unique net names touched by an xSignal's pins in O(|pins|)."""
        return [self.doc.nets[nid].name for nid in self.xsignal_net_ids(xs)]

    def analyze_via_barrel(
        self,
        via: ViaNode,
        prims: NetPrimitives | None,
        net_name: str | None,
        active_hop: tuple[int, int] | None,
    ) -> ViaTransitionTiming:
        """Compute full-span, true-Z active-hop, Altium delay, and stubs for one via."""
        model = (
            self.zstack.models[via.substack_index]
            if 0 <= via.substack_index < len(self.zstack.models)
            else self.zstack.primary_model()
        )
        connected = self.connected_layers_for_via(via, prims)
        full_span_mm, full_delay_ps = _span_delay(model, via.span_top, via.span_bottom)
        if active_hop is not None:
            entry_lid: int | None = active_hop[0]
            exit_lid: int | None = active_hop[1]
        else:
            entry_lid = connected[0] if connected else None
            exit_lid = connected[-1] if connected else None
        active_span_mm, true_z_delay_ps = (
            _span_delay(model, entry_lid, exit_lid)
            if entry_lid is not None and exit_lid is not None
            else (0.0, 0.0)
        )
        altium_height_mm = (
            active_span_mm
            if active_hop is not None
            else (full_span_mm if len(connected) == 1 else active_span_mm)
        )
        if via.saved_delay_ps > 0.0:
            if full_span_mm > 1e-6:
                ratio = max(0.0, min(1.0, altium_height_mm / full_span_mm))
                altium_delay_ps = via.saved_delay_ps * ratio
            else:
                altium_delay_ps = via.saved_delay_ps
        else:
            altium_delay_ps = 0.0
        stubs = _barrel_stubs_for_connected(
            self.ctx, model, via.span_top, via.span_bottom, connected
        )
        return ViaTransitionTiming(
            kind="via",
            record_index=via.record_index,
            x_mm=via.center[0],
            y_mm=via.center[1],
            net=net_name,
            component=None,
            pin=None,
            substack_name=model.substack_name if model is not None else "",
            span_top_layer=self.ctx.layer(via.span_top).name,
            span_bottom_layer=self.ctx.layer(via.span_bottom).name,
            provisional_span=via.provisional_span,
            ambiguous_span=via.ambiguous_span,
            entry_layer=self.ctx.layer(entry_lid).name
            if entry_lid is not None
            else None,
            exit_layer=self.ctx.layer(exit_lid).name if exit_lid is not None else None,
            connected_layers=tuple(self.ctx.layer(lid).name for lid in connected),
            full_span_mm=full_span_mm,
            active_span_mm=active_span_mm,
            saved_propagation_delay_ps=via.saved_delay_ps,
            true_z_delay_ps=true_z_delay_ps,
            altium_via_delay_ps=altium_delay_ps,
            top_stub_mm=stubs.top_stub_mm,
            bottom_stub_mm=stubs.bottom_stub_mm,
            residual_top_stub_mm=stubs.residual_top_stub_mm,
            residual_bottom_stub_mm=stubs.residual_bottom_stub_mm,
            backdrilled_top=stubs.backdrilled_top,
            backdrilled_bottom=stubs.backdrilled_bottom,
            cut_conflict=stubs.cut_conflict,
            worst_stub_mm=stubs.worst_stub_mm,
            stub_er_eff=stubs.stub_er_eff,
            stub_quarter_wave_ghz=stubs.stub_quarter_wave_ghz,
        )

    def analyze_pad_barrel(
        self,
        pad: PadNode,
        prims: NetPrimitives | None,
        net_name: str | None,
        active_hop: tuple[int, int] | None = None,
    ) -> ViaTransitionTiming | None:
        pad_rec = self.doc.pads[pad.record_index]
        model = (
            self.zstack.models[pad.substack_index]
            if 0 <= pad.substack_index < len(self.zstack.models)
            else self.zstack.primary_model()
        )
        if model is None:
            return None
        tc, bc = model.top_copper(), model.bottom_copper()
        if tc is None or bc is None:
            return None
        connected = self.connected_layers_for_pad(pad, model, prims)
        full_span_mm, full_delay_ps = _span_delay(model, tc.layer_id, bc.layer_id)
        if active_hop is not None:
            entry_lid: int | None = active_hop[0]
            exit_lid: int | None = active_hop[1]
        else:
            entry_lid = connected[0] if connected else None
            exit_lid = connected[-1] if connected else None
        active_span_mm, true_z_delay_ps = (
            _span_delay(model, entry_lid, exit_lid)
            if entry_lid is not None and exit_lid is not None
            else (0.0, 0.0)
        )
        stubs = _barrel_stubs_for_connected(
            self.ctx, model, tc.layer_id, bc.layer_id, connected
        )
        comp_name: str | None = None
        cidx = pad_rec.component_index
        if cidx is not None and 0 <= cidx < len(self.doc.components):
            comp_name = self.doc.components[cidx].designator or None
        return ViaTransitionTiming(
            kind="pad",
            record_index=pad.record_index,
            x_mm=pad.center[0],
            y_mm=pad.center[1],
            net=net_name,
            component=comp_name,
            pin=pad_rec.designator,
            substack_name=model.substack_name,
            span_top_layer=self.ctx.layer(tc.layer_id).name,
            span_bottom_layer=self.ctx.layer(bc.layer_id).name,
            provisional_span=False,
            ambiguous_span=False,
            entry_layer=self.ctx.layer(entry_lid).name
            if entry_lid is not None
            else None,
            exit_layer=self.ctx.layer(exit_lid).name if exit_lid is not None else None,
            connected_layers=tuple(self.ctx.layer(lid).name for lid in connected),
            full_span_mm=full_span_mm,
            active_span_mm=active_span_mm,
            saved_propagation_delay_ps=float(pad_rec.propagation_delay_ps or 0.0),
            true_z_delay_ps=true_z_delay_ps,
            altium_via_delay_ps=0.0,
            top_stub_mm=stubs.top_stub_mm,
            bottom_stub_mm=stubs.bottom_stub_mm,
            residual_top_stub_mm=stubs.residual_top_stub_mm,
            residual_bottom_stub_mm=stubs.residual_bottom_stub_mm,
            backdrilled_top=stubs.backdrilled_top,
            backdrilled_bottom=stubs.backdrilled_bottom,
            cut_conflict=stubs.cut_conflict,
            worst_stub_mm=stubs.worst_stub_mm,
            stub_er_eff=stubs.stub_er_eff,
            stub_quarter_wave_ghz=stubs.stub_quarter_wave_ghz,
        )

    @staticmethod
    def _unique_two_pad_pair(prims: NetPrimitives) -> tuple[int, int] | None:
        if len(prims.pads) != 2:
            return None
        a, b = prims.pads[0].record_index, prims.pads[1].record_index
        return (a, b) if a != b else None

    def analyze_net(self, net_id: int) -> SignalTimingEntry:
        """Analyze one standalone routed net (2-pad shortest path, else full sum)."""
        net_name = self.doc.nets[net_id].name
        classes = tuple(self.net_classes_by_name.get(net_name.strip().lower(), ()))
        is_diff = net_id in self.diff_pair_nets
        acc = _SignalAccumulator()
        pins: list[str] = []
        seen_pads: set[int] = set()
        complete_route = False
        prims = self.by_net.get(net_id)
        if prims is not None:
            for pad in prims.pads:
                if pad.record_index not in seen_pads:
                    seen_pads.add(pad.record_index)
                    pins.append(self._pad_label(pad.record_index))
            pair = self._unique_two_pad_pair(prims)
            traced = (
                self._trace_same_net_hop(
                    net_id, pair[0], pair[1], set(), set(), set(), acc
                )
                if pair is not None
                else False
            )
            has_routed_copper = bool(prims.tracks or prims.arcs or prims.vias)
            complete_route = traced if pair is not None else has_routed_copper
            if traced:
                for pad_rec in seen_pads:
                    self._accumulate_pad_package(pad_rec, is_diff, acc)
            else:
                for pad_rec in seen_pads:
                    _, pkg_ps = self._pad_package_contribution(pad_rec, is_diff)
                    acc.pad_package_delay_ps += pkg_ps
                for tr in prims.tracks:
                    self._accumulate_track(tr, is_diff, acc)
                for ar in prims.arcs:
                    self._accumulate_arc(ar, is_diff, acc)
                for via in prims.vias:
                    acc.push_via(self.analyze_via_barrel(via, prims, net_name, None))
        return acc.finish(
            self.ctx,
            kind="net",
            name=net_name,
            classes=classes,
            nets=(net_name,),
            pins=tuple(pins),
            hop_count=1,
            passives=(),
            complete_route=complete_route,
        )

    def analyze_net_metrics(self, net_id: int, mode: ViaTimingMode) -> TimingMetrics:
        """Compute lightweight DRC timing metrics for one standalone routed net."""
        net_name = self.doc.nets[net_id].name
        is_diff = net_id in self.diff_pair_nets
        state = _MetricsHopState()
        seen_pads: set[int] = set()
        prims = self.by_net.get(net_id)
        if prims is not None:
            for pad in prims.pads:
                seen_pads.add(pad.record_index)
            pair = self._unique_two_pad_pair(prims)
            traced = (
                self._trace_same_net_hop_metrics(net_id, pair[0], pair[1], mode, state)
                if pair is not None
                else False
            )
            if traced:
                for pad_rec in seen_pads:
                    pkg_mm, pkg_ps = self._pad_package_contribution(pad_rec, is_diff)
                    state.acc.pad_package_length_mm += pkg_mm
                    state.acc.pad_package_delay_ps += pkg_ps
            else:
                for pad_rec in seen_pads:
                    _, pkg_ps = self._pad_package_contribution(pad_rec, is_diff)
                    state.acc.pad_package_delay_ps += pkg_ps
                for tr in prims.tracks:
                    self._accumulate_track_metrics(tr, is_diff, state.acc)
                for ar in prims.arcs:
                    self._accumulate_arc_metrics(ar, is_diff, state.acc)
                for via in prims.vias:
                    self._accumulate_via_metrics(via, prims, None, mode, state.acc)
        return state.acc.into_metrics("net", net_name, net_name)

    def _is_series_passive_pin(self, resolved: list[int | None], idx: int) -> bool:
        cur = resolved[idx]
        if cur is None:
            return False
        if idx > 0:
            prev = resolved[idx - 1]
            if prev is not None and self._shared_component(prev, cur) is not None:
                return True
        if idx + 1 < len(resolved):
            nxt = resolved[idx + 1]
            if nxt is not None and self._shared_component(cur, nxt) is not None:
                return True
        return False

    def _collect_metrics_pin_packages(
        self, resolved: list[int | None], acc: _MetricsAccum
    ) -> tuple[str | None, bool]:
        first_net: str | None = None
        seen_pads: set[int] = set()
        complete = bool(resolved)
        n_pins = len(resolved)
        for i, pad_idx in enumerate(resolved):
            if pad_idx is None:
                complete = False
                continue
            nid = self.pad_index_to_net[pad_idx]
            is_diff = nid is not None and nid in self.diff_pair_nets
            eligible = (
                i == 0 or i + 1 == n_pins or self._is_series_passive_pin(resolved, i)
            )
            if eligible and pad_idx not in seen_pads:
                seen_pads.add(pad_idx)
                pkg_mm, pkg_ps = self._pad_package_contribution(pad_idx, is_diff)
                acc.pad_package_length_mm += pkg_mm
                acc.pad_package_delay_ps += pkg_ps
            if first_net is None and nid is not None:
                first_net = self.doc.nets[nid].name
        return first_net, complete

    def analyze_xsignal_metrics(
        self, xs: AltiumPcbXSignal, mode: ViaTimingMode
    ) -> TimingMetrics:
        """Compute lightweight DRC timing metrics for one multi-hop xSignal."""
        resolved = [
            self._resolve_pin(
                tok,
                xs.pin_unique_ids[i] if i < len(xs.pin_unique_ids) else None,
            )
            for i, tok in enumerate(xs.pins)
        ]
        state = _MetricsHopState()
        first_net, complete = self._collect_metrics_pin_packages(resolved, state.acc)
        for idx in range(len(resolved) - 1):
            pa, pb = resolved[idx], resolved[idx + 1]
            if pa is None or pb is None:
                complete = False
                continue
            na, nb = self.pad_index_to_net[pa], self.pad_index_to_net[pb]
            if na is not None and na == nb:
                if not self._trace_same_net_hop_metrics(na, pa, pb, mode, state):
                    complete = False
            elif self._shared_component(pa, pb) is None:
                complete = False
        if not complete:
            return _MetricsAccum().into_metrics("xsignal", xs.name, first_net)
        return state.acc.into_metrics("xsignal", xs.name, first_net)

    def analyze_xsignal(self, xs: AltiumPcbXSignal) -> SignalTimingEntry:
        """Trace and time one multi-hop xSignal across its ordered pin chain."""
        classes = tuple(self.xsignal_classes_by_name.get(xs.name.strip().lower(), ()))
        acc = _SignalAccumulator()
        resolved = [
            self._resolve_pin(
                tok,
                xs.pin_unique_ids[i] if i < len(xs.pin_unique_ids) else None,
            )
            for i, tok in enumerate(xs.pins)
        ]
        ordered_nets, complete = self._collect_pin_metadata(xs, resolved, acc)
        seen_tracks: set[int] = set()
        seen_arcs: set[int] = set()
        seen_vias: set[tuple[str, int, int, int]] = set()
        passives: list[str] = []
        seen_passives: set[str] = set()
        hop_count = 0

        for idx in range(len(resolved) - 1):
            pa, pb = resolved[idx], resolved[idx + 1]
            if pa is None or pb is None:
                complete = False
                continue
            na, nb = self.pad_index_to_net[pa], self.pad_index_to_net[pb]
            if na is not None and na == nb:
                hop_count += 1
                if not self._trace_same_net_hop(
                    na, pa, pb, seen_tracks, seen_arcs, seen_vias, acc
                ):
                    complete = False
                    acc.diagnostics.append(
                        f"no copper path found on net '{self.doc.nets[na].name}' "
                        f"between {self._pad_label(pa)} and {self._pad_label(pb)}"
                    )
            else:
                comp = self._shared_component(pa, pb)
                if comp is not None:
                    if comp not in seen_passives:
                        seen_passives.add(comp)
                        passives.append(comp)
                else:
                    complete = False
                    acc.diagnostics.append(
                        f"disjoint hop between {self._pad_label(pa)} and "
                        f"{self._pad_label(pb)} (different nets, different components)"
                    )
        if not complete:
            diags = acc.diagnostics
            acc = _SignalAccumulator()
            acc.diagnostics = diags
        return acc.finish(
            self.ctx,
            kind="xsignal",
            name=xs.name,
            classes=classes,
            nets=tuple(ordered_nets),
            pins=tuple(xs.pins),
            hop_count=hop_count,
            passives=tuple(passives),
            complete_route=complete,
        )

    def _collect_pin_metadata(
        self,
        xs: AltiumPcbXSignal,
        resolved: list[int | None],
        acc: _SignalAccumulator,
    ) -> tuple[list[str], bool]:
        ordered_nets: list[str] = []
        seen_nets: set[int] = set()
        seen_pads: set[int] = set()
        complete = bool(resolved)
        n_pins = len(resolved)
        for i, pad_idx in enumerate(resolved):
            if pad_idx is None:
                complete = False
                tok = xs.pins[i] if i < len(xs.pins) else ""
                acc.diagnostics.append(f"unresolved xSignal pin '{tok}'")
                continue
            nid = self.pad_index_to_net[pad_idx]
            is_diff = nid is not None and nid in self.diff_pair_nets
            eligible = (
                i == 0 or i + 1 == n_pins or self._is_series_passive_pin(resolved, i)
            )
            if eligible and pad_idx not in seen_pads:
                seen_pads.add(pad_idx)
                self._accumulate_pad_package(pad_idx, is_diff, acc)
            if nid is not None and nid not in seen_nets:
                seen_nets.add(nid)
                ordered_nets.append(self.doc.nets[nid].name)
        return ordered_nets, complete

    def _trace_same_net_hop(
        self,
        net_id: int,
        pad_a: int,
        pad_b: int,
        seen_tracks: set[int],
        seen_arcs: set[int],
        seen_vias: set[tuple[str, int, int, int]],
        acc: _SignalAccumulator,
    ) -> bool:
        prims = self.by_net.get(net_id)
        if prims is None:
            return False
        is_diff = net_id in self.diff_pair_nets
        net_name = self.doc.nets[net_id].name
        path = prims.shortest_path_tiered(self, is_diff, pad_a, pad_b)
        if path is None:
            return False
        for step in path:
            if isinstance(step, BridgeStep):
                self._accumulate_bridge(step, is_diff, acc)
                continue
            if isinstance(step, LinearStep):
                if step.kind == "track":
                    tr = prims.tracks[step.index]
                    if tr.record_index not in seen_tracks:
                        seen_tracks.add(tr.record_index)
                        self._accumulate_track(
                            tr, is_diff, acc, length_mm=step.length_mm
                        )
                else:
                    ar = prims.arcs[step.index]
                    if ar.record_index not in seen_arcs:
                        seen_arcs.add(ar.record_index)
                        self._accumulate_arc(ar, is_diff, acc, length_mm=step.length_mm)
                continue
            step_kind, idx, entry_lid, exit_lid = step
            if step_kind == "via":
                via = prims.vias[idx]
                lo, hi = (
                    (entry_lid, exit_lid)
                    if entry_lid <= exit_lid
                    else (exit_lid, entry_lid)
                )
                key = ("via", via.record_index, lo, hi)
                if key not in seen_vias:
                    seen_vias.add(key)
                    vt = self.analyze_via_barrel(
                        via, prims, net_name, (entry_lid, exit_lid)
                    )
                    acc.push_via(vt)
            elif step_kind == "pad":
                pad = prims.pads[idx]
                lo, hi = (
                    (entry_lid, exit_lid)
                    if entry_lid <= exit_lid
                    else (exit_lid, entry_lid)
                )
                key = ("pad", pad.record_index, lo, hi)
                if key not in seen_vias:
                    seen_vias.add(key)
                    pt = self.analyze_pad_barrel(
                        pad, prims, net_name, (entry_lid, exit_lid)
                    )
                    if pt is not None:
                        acc.push_via(pt)
        return True

    def _arc_midpoint_mils(self, ar: ArcNode) -> tuple[float, float]:
        mid_rad = math.radians(ar.start_deg + 0.5 * ar.sweep_deg)
        mx = ar.center[0] + ar.radius_mm * math.cos(mid_rad)
        my = ar.center[1] + ar.radius_mm * math.sin(mid_rad)
        return (mx / 0.0254, my / 0.0254)

    def _model_for_track(self, tr: TrackNode) -> SubstackZModel | None:
        if len(self.zstack.models) == 1:
            return self.zstack.models[0]
        return self.zstack.model_at_mils(
            self.ctx,
            0.5 * (tr.p0[0] + tr.p1[0]) / 0.0254,
            0.5 * (tr.p0[1] + tr.p1[1]) / 0.0254,
        )

    def _model_for_arc(self, ar: ArcNode) -> SubstackZModel | None:
        if len(self.zstack.models) == 1:
            return self.zstack.models[0]
        mx, my = self._arc_midpoint_mils(ar)
        return self.zstack.model_at_mils(self.ctx, mx, my)

    def track_delay_cost(self, tr: TrackNode, is_diff: bool) -> float:
        """Compute Dijkstra edge weight (ps) for one track segment."""
        model = self._model_for_track(tr)
        vel = self.velocity.resolve(
            model, tr.layer_ref, tr.layer_id, tr.width_mm, is_diff
        )
        return max(tr.length_mm * vel.slowness_ps_per_mm, 1e-6)

    def arc_delay_cost(self, ar: ArcNode, is_diff: bool) -> float:
        """Compute Dijkstra edge weight (ps) for one arc segment."""
        model = self._model_for_arc(ar)
        vel = self.velocity.resolve(
            model, ar.layer_ref, ar.layer_id, ar.width_mm, is_diff
        )
        return max(ar.length_mm * vel.slowness_ps_per_mm, 1e-6)

    def _model_for_point_mm(self, pt_mm: tuple[float, float]) -> SubstackZModel | None:
        if len(self.zstack.models) == 1:
            return self.zstack.models[0]
        return self.zstack.model_at_mils(self.ctx, pt_mm[0] / 0.0254, pt_mm[1] / 0.0254)

    def _accumulate_bridge(
        self, step: BridgeStep, is_diff: bool, acc: _SignalAccumulator
    ) -> None:
        model = self._model_for_point_mm(step.sample_mm)
        vel = self.velocity.resolve(
            model, step.layer_ref, step.layer_id, step.width_mm, is_diff
        )
        dly_ps = step.length_mm * vel.slowness_ps_per_mm
        acc.add_segment(
            step.layer_id,
            step.length_mm,
            dly_ps,
            vel.er_eff,
            vel.provenance,
        )
        if step.zero_delay_altium:
            acc.altium_zero_delay_bridge_ps += dly_ps

    def _accumulate_bridge_metrics(
        self, step: BridgeStep, is_diff: bool, acc: _MetricsAccum
    ) -> None:
        model = self._model_for_point_mm(step.sample_mm)
        vel = self.velocity.resolve(
            model, step.layer_ref, step.layer_id, step.width_mm, is_diff
        )
        dly_ps = step.length_mm * vel.slowness_ps_per_mm
        acc.planar_length_mm += step.length_mm
        acc.planar_delay_ps += dly_ps
        if step.zero_delay_altium:
            acc.altium_zero_delay_bridge_ps += dly_ps

    def _trace_same_net_hop_metrics(
        self,
        net_id: int,
        pad_a: int,
        pad_b: int,
        mode: ViaTimingMode,
        state: _MetricsHopState,
    ) -> bool:
        prims = self.by_net.get(net_id)
        if prims is None:
            return False
        is_diff = net_id in self.diff_pair_nets
        path = prims.shortest_path_tiered(self, is_diff, pad_a, pad_b)
        if path is None:
            return False
        for step in path:
            self._apply_hop_step_metrics(step, prims, is_diff, mode, state)
        return True

    def _apply_barrel_step_metrics(
        self,
        step: tuple[str, int, int, int],
        prims: NetPrimitives,
        mode: ViaTimingMode,
        state: _MetricsHopState,
    ) -> None:
        step_kind, idx, entry_lid, exit_lid = step
        lo, hi = (
            (entry_lid, exit_lid) if entry_lid <= exit_lid else (exit_lid, entry_lid)
        )
        if step_kind == "via":
            via = prims.vias[idx]
            key = ("via", via.record_index, lo, hi)
            if key not in state.seen_vias:
                state.seen_vias.add(key)
                self._accumulate_via_metrics(
                    via, prims, (entry_lid, exit_lid), mode, state.acc
                )
        elif step_kind == "pad":
            pad = prims.pads[idx]
            key = ("pad", pad.record_index, lo, hi)
            if key not in state.seen_vias:
                state.seen_vias.add(key)
                self._accumulate_pad_transition_metrics(
                    pad, (entry_lid, exit_lid), mode, state.acc
                )

    def _apply_hop_step_metrics(
        self,
        step: PathStep,
        prims: NetPrimitives,
        is_diff: bool,
        mode: ViaTimingMode,
        state: _MetricsHopState,
    ) -> None:
        if isinstance(step, BridgeStep):
            self._accumulate_bridge_metrics(step, is_diff, state.acc)
            return
        if isinstance(step, LinearStep):
            if step.kind == "track":
                tr = prims.tracks[step.index]
                if tr.record_index not in state.seen_tracks:
                    state.seen_tracks.add(tr.record_index)
                    self._accumulate_track_metrics(
                        tr, is_diff, state.acc, length_mm=step.length_mm
                    )
            else:
                ar = prims.arcs[step.index]
                if ar.record_index not in state.seen_arcs:
                    state.seen_arcs.add(ar.record_index)
                    self._accumulate_arc_metrics(
                        ar, is_diff, state.acc, length_mm=step.length_mm
                    )
            return
        self._apply_barrel_step_metrics(step, prims, mode, state)

    def _accumulate_track_metrics(
        self,
        tr: TrackNode,
        is_diff: bool,
        acc: _MetricsAccum,
        *,
        length_mm: float | None = None,
    ) -> None:
        seg_len = tr.length_mm if length_mm is None else length_mm
        model = self._model_for_track(tr)
        vel = self.velocity.resolve(
            model, tr.layer_ref, tr.layer_id, tr.width_mm, is_diff
        )
        acc.planar_length_mm += seg_len
        acc.planar_delay_ps += seg_len * vel.slowness_ps_per_mm

    def _accumulate_arc_metrics(
        self,
        ar: ArcNode,
        is_diff: bool,
        acc: _MetricsAccum,
        *,
        length_mm: float | None = None,
    ) -> None:
        seg_len = ar.length_mm if length_mm is None else length_mm
        model = self._model_for_arc(ar)
        vel = self.velocity.resolve(
            model, ar.layer_ref, ar.layer_id, ar.width_mm, is_diff
        )
        acc.planar_length_mm += seg_len
        acc.planar_delay_ps += seg_len * vel.slowness_ps_per_mm

    def _accumulate_via_metrics(
        self,
        via: ViaNode,
        prims: NetPrimitives | None,
        active_hop: tuple[int, int] | None,
        mode: ViaTimingMode,
        acc: _MetricsAccum,
    ) -> None:
        model = (
            self.zstack.models[via.substack_index]
            if 0 <= via.substack_index < len(self.zstack.models)
            else self.zstack.primary_model()
        )
        span = (
            active_hop
            if active_hop is not None
            else self.connected_layer_span_for_via(via, prims)
        )
        active_span_mm, true_z_delay_ps = (
            _span_delay(model, span[0], span[1]) if span is not None else (0.0, 0.0)
        )
        if mode is not ViaTimingMode.TRUE_Z:
            full_span_mm, _ = _span_delay(model, via.span_top, via.span_bottom)
            if active_hop is not None:
                altium_height_mm = active_span_mm
            elif span is not None:
                altium_height_mm = 0.0 if span[0] == span[1] else active_span_mm
            else:
                altium_height_mm = 0.0
            acc.altium_via_length_mm += altium_height_mm
            if via.saved_delay_ps > 0.0:
                if full_span_mm > 1e-6:
                    ratio = max(0.0, min(1.0, altium_height_mm / full_span_mm))
                    acc.altium_via_delay_ps += via.saved_delay_ps * ratio
                else:
                    acc.altium_via_delay_ps += via.saved_delay_ps
        if mode is not ViaTimingMode.ALTIUM and span is not None:
            acc.true_via_length_mm += active_span_mm
            acc.true_via_delay_ps += true_z_delay_ps

    def _accumulate_pad_transition_metrics(
        self,
        pad: PadNode,
        active_hop: tuple[int, int],
        mode: ViaTimingMode,
        acc: _MetricsAccum,
    ) -> None:
        model = (
            self.zstack.models[pad.substack_index]
            if 0 <= pad.substack_index < len(self.zstack.models)
            else self.zstack.primary_model()
        )
        if model is None:
            return
        active_span_mm, true_z_delay_ps = _span_delay(
            model, active_hop[0], active_hop[1]
        )
        if mode is not ViaTimingMode.TRUE_Z:
            acc.altium_via_length_mm += active_span_mm
        if mode is not ViaTimingMode.ALTIUM:
            acc.true_via_length_mm += active_span_mm
            acc.true_via_delay_ps += true_z_delay_ps

    def _accumulate_track(
        self,
        tr: TrackNode,
        is_diff: bool,
        acc: _SignalAccumulator,
        *,
        length_mm: float | None = None,
    ) -> None:
        seg_len = tr.length_mm if length_mm is None else length_mm
        model = self._model_for_track(tr)
        vel = self.velocity.resolve(
            model, tr.layer_ref, tr.layer_id, tr.width_mm, is_diff
        )
        acc.add_segment(
            tr.layer_id,
            seg_len,
            seg_len * vel.slowness_ps_per_mm,
            vel.er_eff,
            vel.provenance,
        )

    def _accumulate_arc(
        self,
        ar: ArcNode,
        is_diff: bool,
        acc: _SignalAccumulator,
        *,
        length_mm: float | None = None,
    ) -> None:
        seg_len = ar.length_mm if length_mm is None else length_mm
        model = self._model_for_arc(ar)
        vel = self.velocity.resolve(
            model, ar.layer_ref, ar.layer_id, ar.width_mm, is_diff
        )
        acc.add_segment(
            ar.layer_id,
            seg_len,
            seg_len * vel.slowness_ps_per_mm,
            vel.er_eff,
            vel.provenance,
        )

    def _pad_package_contribution(
        self, pad_idx: int, _is_diff: bool
    ) -> tuple[float, float]:
        pad = self.doc.pads[pad_idx]
        pkg_mm = int(pad.pin_package_length or 0) * IU_TO_MM
        return (pkg_mm, float(pad.propagation_delay_ps or 0.0))

    def _accumulate_pad_package(
        self, pad_idx: int, is_diff: bool, acc: _SignalAccumulator
    ) -> None:
        pkg_mm, pkg_ps = self._pad_package_contribution(pad_idx, is_diff)
        acc.pad_package_length_mm += pkg_mm
        acc.pad_package_delay_ps += pkg_ps

    def _resolve_pin(self, token: str, unique_id: str | None) -> int | None:
        if unique_id:
            idx = self.doc.pad_index_by_unique_id(unique_id)
            if idx is not None and 0 <= idx < len(self.doc.pads):
                return idx
        trimmed = token.strip()
        pos = trimmed.rfind("-")
        while pos > 0:
            comp = trimmed[:pos].strip().lower()
            pin = trimmed[pos + 1 :].strip().lower()
            hits = self.pad_by_comp_pin.get((comp, pin))
            if hits:
                return hits[0]
            pos = trimmed.rfind("-", 0, pos)
        return None

    def _shared_component(self, pad_a: int, pad_b: int) -> str | None:
        ca = self.doc.pads[pad_a].component_index
        cb = self.doc.pads[pad_b].component_index
        if ca is None or cb is None or ca != cb:
            return None
        if 0 <= ca < len(self.doc.components):
            return self.doc.components[ca].designator or None
        return None

    def _pad_label(self, pad_idx: int) -> str:
        pad = self.doc.pads[pad_idx]
        cidx = pad.component_index
        if cidx is not None and 0 <= cidx < len(self.doc.components):
            des = self.doc.components[cidx].designator or ""
            if des:
                return f"{des}-{pad.designator}"
        return f"pad[{pad_idx}]:{pad.designator}"


def _span_delay(
    model: SubstackZModel | None, layer_a: int, layer_b: int
) -> tuple[float, float]:
    if model is None:
        return (0.0, 0.0)
    pair = model.layer_pair_z_delay(layer_a, layer_b)
    return pair if pair is not None else (0.0, 0.0)


def _barrel_stubs_for_connected(
    ctx: PcbLayerContext,
    model: SubstackZModel | None,
    span_top: int,
    span_bottom: int,
    connected: list[int],
) -> BackdrillStubResult:
    if model is None or not connected:
        return BackdrillStubResult()
    tc = model.copper(connected[0])
    bc = model.copper(connected[-1])
    if tc is None or bc is None:
        return BackdrillStubResult()
    return evaluate_barrel_stubs(
        ctx,
        model,
        span_top,
        span_bottom,
        float(max(tc.z_top_nm, bc.z_top_nm)),
        float(min(tc.z_bottom_nm, bc.z_bottom_nm)),
    )


def _index_xsignal_classes(
    classes: Sequence[AltiumPcbNetClass],
) -> dict[str, list[str]]:
    return _index_filtered_classes([cls for cls in classes if not cls.super_class])


def _index_net_classes(
    classes: Sequence[AltiumPcbNetClass],
) -> dict[str, list[str]]:
    return _index_filtered_classes(
        [
            cls
            for cls in classes
            if cls.kind == PcbNetClassKind.NET and not cls.super_class
        ]
    )


def _index_filtered_classes(
    classes: Sequence[AltiumPcbNetClass],
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for cls in classes:
        name = cls.name.strip()
        if not name:
            continue
        for member in cls.members:
            key = member.strip().lower()
            bucket = out.setdefault(key, [])
            if not any(existing.lower() == name.lower() for existing in bucket):
                bucket.append(name)
    return out
