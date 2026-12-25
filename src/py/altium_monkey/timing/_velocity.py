"""Planar trace propagation slowness resolution (saved profiles and analytic stackup)."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..altium_pcb_enums import VelocitySource
from ..altium_pcb_layer_context import PcbLayerFace
from ..altium_pcb_layer_ref import PcbLayerRef
from ..altium_record_pcb__xsignal import AltiumImpedancePropagationEntry
from ._zstack import (
    AdjacentDielectrics,
    C_MM_PER_PS,
    DEFAULT_DIELECTRIC_ER,
    SubstackZModel,
)


@dataclass(frozen=True, slots=True)
class ResolvedVelocity:
    """Resolved slowness (ps/mm), effective permittivity, and provenance."""

    slowness_ps_per_mm: float
    er_eff: float
    is_outer_microstrip: bool
    provenance: str


def microstrip_er_eff(
    width_mm: float, height_mm: float, copper_t_mm: float, er: float
) -> float:
    """Thickness-corrected Hammerstad-Jensen microstrip effective permittivity."""
    h = max(height_mm, 1e-4)
    u = max(max(width_mm, 1e-4) / h, 1e-3)
    base = 0.5 * (er + 1.0) + 0.5 * (er - 1.0) * ((1.0 + 12.0 / u) ** -0.5)
    if u < 1.0:
        base += 0.5 * (er - 1.0) * 0.04 * ((1.0 - u) ** 2)
    thickness_corr = (
        (er - 1.0) * (copper_t_mm / h) / (4.6 * math.sqrt(u))
        if copper_t_mm > 0.0
        else 0.0
    )
    return max(base - thickness_corr, 1.0)


def stripline_er_eff(adj: AdjacentDielectrics) -> float | None:
    """Parallel-capacitance weighted symmetric or asymmetric stripline Er."""
    h1, er1 = adj.upper_height_mm, adj.upper_er
    h2, er2 = adj.lower_height_mm, adj.lower_er
    if (
        h1 is not None
        and er1 is not None
        and h2 is not None
        and er2 is not None
        and h1 > 1e-6
        and h2 > 1e-6
    ):
        inv1 = 1.0 / h1
        inv2 = 1.0 / h2
        return (er1 * inv1 + er2 * inv2) / (inv1 + inv2)
    if h1 is not None and er1 is not None:
        return er1
    if h2 is not None and er2 is not None:
        return er2
    return None


def _outer_microstrip_er_eff(
    width_mm: float,
    height_mm: float,
    copper_t_mm: float,
    er: float,
    solder_mask_mm: float | None,
    solder_mask_er: float | None,
    is_differential: bool,
) -> float:
    bare = microstrip_er_eff(width_mm, height_mm, copper_t_mm, er)
    if is_differential or solder_mask_mm is None or solder_mask_er is None:
        return bare
    if solder_mask_mm <= 1e-6 or solder_mask_er <= 1.0:
        return bare
    h = max(height_mm, 1e-4)
    air_frac = max((er - bare) / max(er - 1.0, 1e-6), 0.0)
    fill = 1.0 - math.exp(-2.20 * solder_mask_mm / h)
    return max(bare + 0.48 * air_frac * (solder_mask_er - 1.0) * fill, 1.0)


def analytic_er_eff(
    adj: AdjacentDielectrics, width_mm: float, *, is_differential: bool = False
) -> float | None:
    """Closed-form effective permittivity from stackup geometry."""
    if adj.face == PcbLayerFace.TOP:
        if adj.lower_height_mm is None or adj.lower_height_mm <= 1e-6:
            return None
        er = adj.lower_er if adj.lower_er is not None else DEFAULT_DIELECTRIC_ER
        return _outer_microstrip_er_eff(
            width_mm,
            adj.lower_height_mm,
            adj.copper_thickness_mm,
            er,
            adj.solder_mask_mm,
            adj.solder_mask_er,
            is_differential,
        )
    if adj.face == PcbLayerFace.BOTTOM:
        if adj.upper_height_mm is None or adj.upper_height_mm <= 1e-6:
            return None
        er = adj.upper_er if adj.upper_er is not None else DEFAULT_DIELECTRIC_ER
        return _outer_microstrip_er_eff(
            width_mm,
            adj.upper_height_mm,
            adj.copper_thickness_mm,
            er,
            adj.solder_mask_mm,
            adj.solder_mask_er,
            is_differential,
        )
    return stripline_er_eff(adj)


def _norm_guid(raw: str) -> str:
    return raw.strip().strip("{}").upper()


class VelocityResolver:
    """Resolve planar trace slowness (ps/mm) from saved board profiles or stackup."""

    def __init__(
        self,
        entries: tuple[AltiumImpedancePropagationEntry, ...]
        | list[AltiumImpedancePropagationEntry],
        preference: VelocitySource = VelocitySource.AUTO,
    ) -> None:
        by_layer: dict[PcbLayerRef, list[tuple[AltiumImpedancePropagationEntry, str]]] = {}
        for entry in entries:
            if not entry.enabled or entry.layer is None:
                continue
            by_layer.setdefault(entry.layer, []).append(
                (entry, _norm_guid(entry.substack_id) if entry.substack_id else "")
            )
        self._by_layer: dict[
            PcbLayerRef, tuple[tuple[AltiumImpedancePropagationEntry, str], ...]
        ] = {k: tuple(v) for k, v in by_layer.items()}
        self._preference = preference
        self._cache: dict[
            tuple[str, AdjacentDielectrics | None, PcbLayerRef, float, bool],
            ResolvedVelocity,
        ] = {}

    def resolve(
        self,
        model: SubstackZModel | None,
        layer_ref: PcbLayerRef,
        layer_id: int | None,
        width_mm: float,
        is_differential: bool,
    ) -> ResolvedVelocity:
        """Resolve slowness (ps/mm) for a segment of width_mm on layer_ref."""
        adj = (
            model.adjacent_dielectrics(layer_id)
            if (model is not None and layer_id is not None)
            else None
        )
        key = (
            model.substack_guid_norm if model is not None else "",
            adj,
            layer_ref,
            width_mm,
            is_differential,
        )
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        resolved = self._resolve_uncached(model, adj, layer_ref, width_mm, is_differential)
        self._cache[key] = resolved
        return resolved

    def _resolve_uncached(
        self,
        model: SubstackZModel | None,
        adj: AdjacentDielectrics | None,
        layer_ref: PcbLayerRef,
        width_mm: float,
        is_differential: bool,
    ) -> ResolvedVelocity:
        is_outer = (
            adj.face in (PcbLayerFace.TOP, PcbLayerFace.BOTTOM)
            if adj is not None
            else layer_ref in (PcbLayerRef.top(), PcbLayerRef.bottom())
        )
        thin_outer_mask = (
            is_outer
            and not is_differential
            and adj is not None
            and adj.solder_mask_mm is not None
            and adj.solder_mask_mm > 1e-6
            and adj.copper_thickness_mm > 1e-6
            and adj.solder_mask_mm < adj.copper_thickness_mm
        )
        if self._preference != VelocitySource.ANALYTIC and not (
            self._preference == VelocitySource.AUTO and thin_outer_mask
        ):
            matched = self._match_profile(model, layer_ref, width_mm, is_differential)
            if matched is not None:
                slowness = matched.delay_ps_per_mm
                er_eff = (slowness * C_MM_PER_PS) ** 2
                return ResolvedVelocity(
                    slowness_ps_per_mm=slowness,
                    er_eff=er_eff,
                    is_outer_microstrip=is_outer,
                    provenance="board_profile",
                )
        if adj is not None:
            er_eff = analytic_er_eff(adj, width_mm, is_differential=is_differential)
            if er_eff is not None:
                return ResolvedVelocity(
                    slowness_ps_per_mm=math.sqrt(er_eff) / C_MM_PER_PS,
                    er_eff=er_eff,
                    is_outer_microstrip=is_outer,
                    provenance="stackup_analytic",
                )
        fallback_er = (
            0.475 * DEFAULT_DIELECTRIC_ER + 0.67 if is_outer else DEFAULT_DIELECTRIC_ER
        )
        return ResolvedVelocity(
            slowness_ps_per_mm=math.sqrt(fallback_er) / C_MM_PER_PS,
            er_eff=fallback_er,
            is_outer_microstrip=is_outer,
            provenance="default_fr4",
        )

    def _match_profile(
        self,
        model: SubstackZModel | None,
        layer_ref: PcbLayerRef,
        width_mm: float,
        is_differential: bool,
    ) -> AltiumImpedancePropagationEntry | None:
        candidates = self._by_layer.get(layer_ref)
        if not candidates:
            return None
        width_mil = width_mm / 0.0254
        want_sub = model.substack_guid_norm if model is not None else ""
        best: AltiumImpedancePropagationEntry | None = None
        best_rank: tuple[int, int, float] | None = None
        for entry, sub_norm in candidates:
            if want_sub and sub_norm and sub_norm != want_sub:
                continue
            if entry.is_differential is None:
                diff_pen = 1
            elif entry.is_differential == is_differential:
                diff_pen = 0
            else:
                diff_pen = 2
            w_diff = (
                abs(entry.trace_width_mil - width_mil)
                if entry.trace_width_mil is not None
                else math.inf
            )
            rank = (diff_pen, 0 if math.isfinite(w_diff) else 1, w_diff)
            if best_rank is None or rank < best_rank:
                best = entry
                best_rank = rank
        return best
