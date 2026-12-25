"""Z-axis stackup geometry, multi-ply dielectric integration, and stub physics."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..altium_pcb_layer_context import (
    PcbContextDrillPair,
    PcbDrillPairKind,
    PcbEnvelopeRow,
    PcbLayerContext,
    PcbLayerFace,
    PcbPhysicalRowFamily,
)

# Speed of light in vacuum in millimeters per picosecond (299.792458 mm/ns).
C_MM_PER_PS: float = 0.299_792_458
DEFAULT_DIELECTRIC_ER: float = 4.2
DEFAULT_SOLDER_MASK_ER: float = 3.5


@dataclass(frozen=True, slots=True)
class CopperLayerZ:
    """Copper or internal-plane layer Z-coordinates inside one substack (nm)."""

    layer_id: int
    z_top_nm: int
    z_bottom_nm: int
    thickness_nm: int
    face: PcbLayerFace

    @property
    def mid_z_nm(self) -> float:
        """Mid-plane Z coordinate in nanometres (negative downward)."""
        return 0.5 * (self.z_top_nm + self.z_bottom_nm)


@dataclass(frozen=True, slots=True)
class DielectricSlice:
    """Dielectric interval between two Z depths (z_bottom_nm <= z_top_nm <= 0)."""

    z_top_nm: int
    z_bottom_nm: int
    er: float
    is_solder_mask: bool


@dataclass(frozen=True, slots=True)
class AdjacentDielectrics:
    """Effective multi-ply dielectric stacks immediately above and below one layer."""

    copper_thickness_mm: float
    upper_height_mm: float | None
    upper_er: float | None
    lower_height_mm: float | None
    lower_er: float | None
    solder_mask_mm: float | None
    solder_mask_er: float | None
    face: PcbLayerFace


@dataclass(frozen=True, slots=True)
class BackdrillStubResult:
    """Raw and backdrill-adjusted stub metrics for one plated barrel."""

    top_stub_mm: float = 0.0
    bottom_stub_mm: float = 0.0
    residual_top_stub_mm: float = 0.0
    residual_bottom_stub_mm: float = 0.0
    backdrilled_top: bool = False
    backdrilled_bottom: bool = False
    cut_conflict: bool = False
    worst_stub_mm: float = 0.0
    stub_er_eff: float = DEFAULT_DIELECTRIC_ER
    stub_quarter_wave_ghz: float | None = None


@dataclass(frozen=True, slots=True)
class SubstackZModel:
    """Precomputed Z-axis physical model for one substack."""

    substack_id: int
    substack_name: str
    substack_guid: str
    substack_guid_norm: str
    complete: bool
    total_thickness_mm: float
    copper_layers: tuple[CopperLayerZ, ...]
    copper_by_id: dict[int, int]
    dielectrics: tuple[DielectricSlice, ...]
    adjacent_by_index: tuple[AdjacentDielectrics, ...]
    pair_z_delay: tuple[tuple[float, float], ...]
    avg_dielectric_er: float

    @classmethod
    def from_context(cls, ctx: PcbLayerContext, substack_id: int) -> SubstackZModel:
        """Build a Z-axis model from one resolved substack envelope."""
        substack = ctx.substacks[substack_id]
        env = ctx.envelope(substack_id)
        copper_layers, copper_by_id = _collect_copper_layers(ctx, substack_id, env.rows)
        dielectrics = tuple(_collect_dielectrics(env.rows))
        copper_tuple = tuple(copper_layers)
        adjacent = tuple(
            _compute_adjacent_dielectrics(copper_tuple, dielectrics, i)
            for i in range(len(copper_tuple))
        )
        avg_er = _weighted_er(dielectrics)
        eff_avg_er = avg_er if avg_er is not None else DEFAULT_DIELECTRIC_ER
        pair_z_delay = _build_pair_z_delay(copper_tuple, dielectrics, eff_avg_er)
        return cls(
            substack_id=substack_id,
            substack_name=substack.name,
            substack_guid=substack.source_ref,
            substack_guid_norm=substack.source_ref.strip().strip("{}").upper(),
            complete=env.complete,
            total_thickness_mm=env.thickness_nm / 1_000_000.0,
            copper_layers=copper_tuple,
            copper_by_id=copper_by_id,
            dielectrics=dielectrics,
            adjacent_by_index=adjacent,
            pair_z_delay=pair_z_delay,
            avg_dielectric_er=eff_avg_er,
        )

    def copper(self, layer_id: int) -> CopperLayerZ | None:
        """Look up copper Z coordinates by layer id."""
        idx = self.copper_by_id.get(layer_id)
        if idx is None:
            return None
        return self.copper_layers[idx]

    def top_copper(self) -> CopperLayerZ | None:
        """Return the topmost copper layer of this substack."""
        return self.copper_layers[0] if self.copper_layers else None

    def bottom_copper(self) -> CopperLayerZ | None:
        """Return the bottommost copper layer of this substack."""
        return self.copper_layers[-1] if self.copper_layers else None

    def adjacent_dielectrics(self, layer_id: int) -> AdjacentDielectrics | None:
        """Return precomputed multi-ply dielectric stacks above and below a layer."""
        idx = self.copper_by_id.get(layer_id)
        if idx is None:
            return None
        return self.adjacent_by_index[idx]

    def layer_pair_z_delay(self, a_id: int, b_id: int) -> tuple[float, float] | None:
        """Return precomputed vertical Z length (mm) and delay (ps) between two layers."""
        ia = self.copper_by_id.get(a_id)
        ib = self.copper_by_id.get(b_id)
        if ia is None or ib is None:
            return None
        return self.pair_z_delay[ia * len(self.copper_layers) + ib]

    def integrate_z_delay(self, z_a_nm: float, z_b_nm: float) -> tuple[float, float, float]:
        """Integrate vertical Z length (mm), delay (ps), and local Er over [z_lo, z_hi]."""
        z_lo = min(z_a_nm, z_b_nm)
        z_hi = max(z_a_nm, z_b_nm)
        total_mm = (z_hi - z_lo) / 1_000_000.0
        if total_mm <= 1e-9:
            return (0.0, 0.0, self.avg_dielectric_er)
        covered_mm = 0.0
        weighted_sqrt_er = 0.0
        for sl in self.dielectrics:
            if sl.is_solder_mask:
                continue
            ov_lo = max(z_lo, float(sl.z_bottom_nm))
            ov_hi = min(z_hi, float(sl.z_top_nm))
            if ov_hi > ov_lo:
                dz_mm = (ov_hi - ov_lo) / 1_000_000.0
                covered_mm += dz_mm
                weighted_sqrt_er += dz_mm * math.sqrt(sl.er)
        local_er = (
            (weighted_sqrt_er / covered_mm) ** 2
            if covered_mm > 1e-9
            else self.avg_dielectric_er
        )
        uncovered_mm = max(total_mm - covered_mm, 0.0)
        delay_ps = (weighted_sqrt_er + uncovered_mm * math.sqrt(local_er)) / C_MM_PER_PS
        eff_er = (delay_ps * C_MM_PER_PS / total_mm) ** 2
        return (total_mm, delay_ps, eff_er)


@dataclass(frozen=True)
class BoardZStack:
    """Collection of Z-models for all substacks of a board."""

    models: tuple[SubstackZModel, ...]
    primary_index: int | None
    complete: bool
    primary_thickness_mm: float

    @classmethod
    def from_context(cls, ctx: PcbLayerContext) -> BoardZStack:
        """Build Z-models for every substack in the board layer context."""
        models = tuple(
            SubstackZModel.from_context(ctx, sub.id) for sub in ctx.substacks
        )
        primary_idx = ctx.primary
        primary = (
            models[primary_idx]
            if primary_idx is not None and primary_idx < len(models)
            else (models[0] if models else None)
        )
        return cls(
            models=models,
            primary_index=primary_idx,
            complete=primary.complete if primary is not None else False,
            primary_thickness_mm=primary.total_thickness_mm if primary is not None else 0.0,
        )

    def model_at_mils(
        self, ctx: PcbLayerContext, x_mils: float, y_mils: float
    ) -> SubstackZModel | None:
        """Resolve the local substack Z-model at a board coordinate in mils."""
        if len(self.models) == 1:
            return self.models[0]
        sid = ctx.substack_at(x_mils, y_mils)
        if sid is None:
            sid = ctx.primary
        if sid is not None and 0 <= sid < len(self.models):
            return self.models[sid]
        return self.primary_model()

    def primary_model(self) -> SubstackZModel | None:
        """Return the primary substack Z-model, or the first model if available."""
        if self.primary_index is not None and 0 <= self.primary_index < len(self.models):
            return self.models[self.primary_index]
        return self.models[0] if self.models else None


def _integrate_slices_z_delay(
    dielectrics: tuple[DielectricSlice, ...],
    avg_dielectric_er: float,
    z_a_nm: float,
    z_b_nm: float,
) -> tuple[float, float, float]:
    z_lo = min(z_a_nm, z_b_nm)
    z_hi = max(z_a_nm, z_b_nm)
    total_mm = (z_hi - z_lo) / 1_000_000.0
    if total_mm <= 1e-9:
        return (0.0, 0.0, avg_dielectric_er)
    covered_mm = 0.0
    weighted_sqrt_er = 0.0
    for sl in dielectrics:
        if sl.is_solder_mask:
            continue
        ov_lo = max(z_lo, float(sl.z_bottom_nm))
        ov_hi = min(z_hi, float(sl.z_top_nm))
        if ov_hi > ov_lo:
            dz_mm = (ov_hi - ov_lo) / 1_000_000.0
            covered_mm += dz_mm
            weighted_sqrt_er += dz_mm * math.sqrt(sl.er)
    local_er = (
        (weighted_sqrt_er / covered_mm) ** 2
        if covered_mm > 1e-9
        else avg_dielectric_er
    )
    uncovered_mm = max(total_mm - covered_mm, 0.0)
    delay_ps = (weighted_sqrt_er + uncovered_mm * math.sqrt(local_er)) / C_MM_PER_PS
    eff_er = (delay_ps * C_MM_PER_PS / total_mm) ** 2
    return (total_mm, delay_ps, eff_er)


def _build_pair_z_delay(
    copper_layers: tuple[CopperLayerZ, ...],
    dielectrics: tuple[DielectricSlice, ...],
    avg_er: float,
) -> tuple[tuple[float, float], ...]:
    n = len(copper_layers)
    table: list[tuple[float, float]] = [(0.0, 0.0)] * (n * n)
    for i in range(n):
        zi = copper_layers[i].mid_z_nm
        for j in range(i + 1, n):
            length_mm, delay_ps, _ = _integrate_slices_z_delay(
                dielectrics, avg_er, zi, copper_layers[j].mid_z_nm
            )
            table[i * n + j] = (length_mm, delay_ps)
            table[j * n + i] = (length_mm, delay_ps)
    return tuple(table)


def _compute_adjacent_dielectrics(
    copper_layers: tuple[CopperLayerZ, ...],
    dielectrics: tuple[DielectricSlice, ...],
    idx: int,
) -> AdjacentDielectrics:
    cu = copper_layers[idx]
    upper_h, upper_er = (
        _series_dielectric_between(
            dielectrics, cu.z_top_nm, copper_layers[idx - 1].z_bottom_nm
        )
        if idx > 0
        else (None, None)
    )
    lower_h, lower_er = (
        _series_dielectric_between(
            dielectrics, copper_layers[idx + 1].z_top_nm, cu.z_bottom_nm
        )
        if idx + 1 < len(copper_layers)
        else (None, None)
    )
    sm_h, sm_er = _outer_solder_mask(dielectrics, cu)
    return AdjacentDielectrics(
        copper_thickness_mm=max(cu.thickness_nm, 0) / 1_000_000.0,
        upper_height_mm=upper_h,
        upper_er=upper_er,
        lower_height_mm=lower_h,
        lower_er=lower_er,
        solder_mask_mm=sm_h,
        solder_mask_er=sm_er,
        face=cu.face,
    )


def quarter_wave_resonance_ghz(stub_mm: float, er_eff: float) -> float | None:
    """Compute quarter-wave stub resonance frequency in GHz."""
    if stub_mm <= 1e-6 or not math.isfinite(er_eff) or er_eff <= 0.0:
        return None
    denom = 4.0 * stub_mm * math.sqrt(er_eff)
    ghz = (C_MM_PER_PS * 1000.0) / denom
    return ghz if math.isfinite(ghz) else None


def evaluate_barrel_stubs(
    ctx: PcbLayerContext,
    model: SubstackZModel,
    drill_top_layer: int,
    drill_bottom_layer: int,
    active_z_top_nm: float,
    active_z_bottom_nm: float,
    *,
    allow_top_backdrill: bool = True,
    allow_bottom_backdrill: bool = True,
) -> BackdrillStubResult:
    """Compute raw and backdrill-adjusted stub metrics for one plated barrel."""
    drill_top = model.copper(drill_top_layer)
    drill_bot = model.copper(drill_bottom_layer)
    if drill_top is None or drill_bot is None:
        return BackdrillStubResult()

    drill_z_top = float(drill_top.z_top_nm)
    drill_z_bot = float(drill_bot.z_bottom_nm)
    top_stub_mm = max(drill_z_top - active_z_top_nm, 0.0) / 1_000_000.0
    bottom_stub_mm = max(active_z_bottom_nm - drill_z_bot, 0.0) / 1_000_000.0
    if top_stub_mm <= 1e-6 and bottom_stub_mm <= 1e-6:
        return BackdrillStubResult(
            top_stub_mm=top_stub_mm,
            bottom_stub_mm=bottom_stub_mm,
            residual_top_stub_mm=top_stub_mm,
            residual_bottom_stub_mm=bottom_stub_mm,
            worst_stub_mm=max(top_stub_mm, bottom_stub_mm),
            stub_er_eff=model.avg_dielectric_er,
            stub_quarter_wave_ghz=None,
        )

    top_cu = model.top_copper()
    bot_cu = model.bottom_copper()
    top_face_id = top_cu.layer_id if top_cu is not None else None
    bot_face_id = bot_cu.layer_id if bot_cu is not None else None

    res_top_z, bd_top, top_conflict = _apply_top_backdrills(
        ctx.drill_pairs,
        model,
        top_face_id,
        allow_top_backdrill and drill_top_layer == top_face_id and top_stub_mm > 1e-6,
        active_z_top_nm,
        drill_z_top,
    )
    res_bot_z, bd_bot, bot_conflict = _apply_bottom_backdrills(
        ctx.drill_pairs,
        model,
        bot_face_id,
        allow_bottom_backdrill and drill_bottom_layer == bot_face_id and bottom_stub_mm > 1e-6,
        active_z_bottom_nm,
        drill_z_bot,
    )

    res_top_mm = max(res_top_z - active_z_top_nm, 0.0) / 1_000_000.0
    res_bot_mm = max(active_z_bottom_nm - res_bot_z, 0.0) / 1_000_000.0
    if res_top_mm >= res_bot_mm:
        worst_mm, za, zb = res_top_mm, active_z_top_nm, res_top_z
    else:
        worst_mm, za, zb = res_bot_mm, res_bot_z, active_z_bottom_nm
    _, _, stub_er = model.integrate_z_delay(za, zb)
    return BackdrillStubResult(
        top_stub_mm=top_stub_mm,
        bottom_stub_mm=bottom_stub_mm,
        residual_top_stub_mm=res_top_mm,
        residual_bottom_stub_mm=res_bot_mm,
        backdrilled_top=bd_top,
        backdrilled_bottom=bd_bot,
        cut_conflict=top_conflict or bot_conflict,
        worst_stub_mm=worst_mm,
        stub_er_eff=stub_er,
        stub_quarter_wave_ghz=quarter_wave_resonance_ghz(worst_mm, stub_er),
    )


def _is_applicable_backdrill(pair: PcbContextDrillPair, substack_id: int) -> bool:
    is_bd = pair.backdrill or pair.kind == PcbDrillPairKind.BACKDRILL
    if not is_bd or pair.inverted:
        return False
    return not pair.substacks or substack_id in pair.substacks


def _stop_copper_for_face(
    pair: PcbContextDrillPair, face_id: int | None, *, is_top: bool, model: SubstackZModel
) -> CopperLayerZ | None:
    if face_id is None:
        return None
    if is_top and pair.low == face_id:
        return model.copper(pair.high)
    if (not is_top) and pair.high == face_id:
        return model.copper(pair.low)
    return None


def _apply_top_backdrills(
    pairs: tuple[PcbContextDrillPair, ...],
    model: SubstackZModel,
    top_face_id: int | None,
    eligible: bool,
    active_z_top: float,
    drill_z_top: float,
) -> tuple[float, bool, bool]:
    if not eligible:
        return (drill_z_top, False, False)
    res_z = drill_z_top
    applied = False
    had_cut = False
    for pair in pairs:
        if not _is_applicable_backdrill(pair, model.substack_id):
            continue
        stop_cu = _stop_copper_for_face(pair, top_face_id, is_top=True, model=model)
        if stop_cu is None:
            continue
        stop_z = float(stop_cu.z_top_nm)
        if stop_z < active_z_top - 1.0:
            had_cut = True
        elif stop_z < res_z:
            res_z = stop_z
            applied = True
    return (res_z, applied, (not applied) and had_cut)


def _apply_bottom_backdrills(
    pairs: tuple[PcbContextDrillPair, ...],
    model: SubstackZModel,
    bot_face_id: int | None,
    eligible: bool,
    active_z_bot: float,
    drill_z_bot: float,
) -> tuple[float, bool, bool]:
    if not eligible:
        return (drill_z_bot, False, False)
    res_z = drill_z_bot
    applied = False
    had_cut = False
    for pair in pairs:
        if not _is_applicable_backdrill(pair, model.substack_id):
            continue
        stop_cu = _stop_copper_for_face(pair, bot_face_id, is_top=False, model=model)
        if stop_cu is None:
            continue
        stop_z = float(stop_cu.z_bottom_nm)
        if stop_z > active_z_bot + 1.0:
            had_cut = True
        elif stop_z > res_z:
            res_z = stop_z
            applied = True
    return (res_z, applied, (not applied) and had_cut)


def _collect_copper_layers(
    ctx: PcbLayerContext, substack_id: int, rows: tuple[PcbEnvelopeRow, ...]
) -> tuple[list[CopperLayerZ], dict[int, int]]:
    out: list[CopperLayerZ] = []
    by_id: dict[int, int] = {}
    for erow in rows:
        if erow.row.family not in (
            PcbPhysicalRowFamily.COPPER,
            PcbPhysicalRowFamily.PLANE,
        ):
            continue
        lid = erow.row.layer
        if lid is None:
            continue
        face = ctx.face(lid, substack_id) or PcbLayerFace.INNER
        by_id[lid] = len(out)
        out.append(
            CopperLayerZ(
                layer_id=lid,
                z_top_nm=erow.z_top_nm,
                z_bottom_nm=erow.z_bottom_nm,
                thickness_nm=max(erow.z_top_nm - erow.z_bottom_nm, 0),
                face=face,
            )
        )
    return out, by_id


def _collect_dielectrics(rows: tuple[PcbEnvelopeRow, ...]) -> list[DielectricSlice]:
    out: list[DielectricSlice] = []
    for erow in rows:
        if erow.z_top_nm <= erow.z_bottom_nm:
            continue
        fam = erow.row.family
        if fam in (
            PcbPhysicalRowFamily.DIELECTRIC,
            PcbPhysicalRowFamily.ADHESIVE,
            PcbPhysicalRowFamily.COVERLAY,
        ):
            is_sm = False
            fallback = DEFAULT_DIELECTRIC_ER
        elif fam == PcbPhysicalRowFamily.SOLDER_MASK:
            is_sm = True
            fallback = DEFAULT_SOLDER_MASK_ER
        else:
            continue
        saved = erow.row.dielectric_constant
        er = saved if (saved is not None and math.isfinite(saved) and saved >= 1.0) else fallback
        out.append(
            DielectricSlice(
                z_top_nm=erow.z_top_nm,
                z_bottom_nm=erow.z_bottom_nm,
                er=er,
                is_solder_mask=is_sm,
            )
        )
    return out


def _weighted_er(slices: tuple[DielectricSlice, ...]) -> float | None:
    total_h = 0.0
    inv_cap = 0.0
    for sl in slices:
        if sl.is_solder_mask:
            continue
        h = (sl.z_top_nm - sl.z_bottom_nm) / 1_000_000.0
        if h > 0.0:
            total_h += h
            inv_cap += h / sl.er
    return (total_h / inv_cap) if (total_h > 1e-9 and inv_cap > 1e-12) else None


def _series_dielectric_between(
    slices: tuple[DielectricSlice, ...], z_lo_nm: int, z_hi_nm: int
) -> tuple[float | None, float | None]:
    if z_hi_nm <= z_lo_nm:
        return (None, None)
    total_h = 0.0
    inv_cap = 0.0
    for sl in slices:
        if sl.is_solder_mask:
            continue
        ov_lo = max(z_lo_nm, sl.z_bottom_nm)
        ov_hi = min(z_hi_nm, sl.z_top_nm)
        if ov_hi > ov_lo:
            h_mm = (ov_hi - ov_lo) / 1_000_000.0
            total_h += h_mm
            inv_cap += h_mm / sl.er
    if total_h <= 1e-9 or inv_cap <= 1e-12:
        return (None, None)
    return (total_h, total_h / inv_cap)


def _outer_solder_mask(
    slices: tuple[DielectricSlice, ...], cu: CopperLayerZ
) -> tuple[float | None, float | None]:
    if cu.face == PcbLayerFace.INNER:
        return (None, None)
    is_top = cu.face == PcbLayerFace.TOP
    edge_z = cu.z_top_nm if is_top else cu.z_bottom_nm
    sum_h = 0.0
    sum_h_er = 0.0
    for sl in slices:
        if not sl.is_solder_mask:
            continue
        matches = sl.z_bottom_nm >= edge_z - 1000 if is_top else sl.z_top_nm <= edge_z + 1000
        if matches:
            h = float(sl.z_top_nm - sl.z_bottom_nm)
            if h > 0.0:
                sum_h += h
                sum_h_er += h * sl.er
    if sum_h <= 0.0:
        return (None, None)
    return (sum_h / 1_000_000.0, sum_h_er / sum_h)
