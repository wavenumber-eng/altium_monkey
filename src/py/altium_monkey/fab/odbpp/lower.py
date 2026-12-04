"""Pure ``FabView`` to ODB++Design v8.1u4 job lowerer."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from msgspec import UnsetType

from altium_monkey.fab.output import FabOutput
from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabDiagnostic,
    FabLayerItems,
    FabOdbppOptions,
)

from .archive import stream_package_odbpp
from .drills import lower_cutout_rout_layer, lower_drill_layers
from .eda import lower_eda
from .emit import plan_job_files
from .geometry import lower_layer_items, lower_profile
from .host_adapter import (
    DEFAULT_COPPER_OZ_BASIS_TENTH_NM,
    DEFAULT_SOURCE_SOFTWARE,
    ExtraDocumentLayer,
    merge_virtual_diagnostics,
    render_virtual_document_layers,
    validate_virtual_layers,
)
from .matrix import (
    PlannedLayer,
    collect_document_layer_keys,
    plan_matrix,
    validate_document_layers,
)
from .model import (
    OdbFeature,
    OdbFeatureLayer,
    OdbFeatureRef,
    OdbInfo,
    OdbJob,
    OdbMatrix,
    OdbMatrixStep,
    OdbStep,
    OdbSurface,
    OdbUidAlloc,
)
from .naming import NameAllocator, UserAttrRegistry, sanitize_entity_name
from .steps import (
    FlattenedRepeat,
    ResolvedPlacement,
    UnifiedMatrix,
    build_flipped_step,
    collect_flattened_repeats,
    decompose_repeat_placement,
    group_step_repeats,
    is_flip_symmetric,
    pad_step_missing_layers,
    remap_step,
)
from .symbols import SymbolLibrary
from .units import OdbUnits, format_coord, resolve_odb_units
from .zones import lower_rigid_flex

if TYPE_CHECKING:
    from altium_monkey.fab.virtual._types import VirtualLayerOptions

_DEFAULT_CREATION_DATE = "19700101.000000"
_ODB_DATE_RE = re.compile(r"^\d{8}\.\d{6}$")
_DEFAULT_STEP_NAME = "pcb"
_ANGLE_WRAP_EPS = 1e-5


@dataclass(frozen=True, slots=True)
class _LoweredSingleStep:
    step: OdbStep
    planned: tuple[PlannedLayer, ...]
    source_keys: tuple[str, ...]
    board_thickness_nm: int
    origin: tuple[int, int]


def _resolve_creation_date(option_value: str | UnsetType, view: FabView) -> str:
    if isinstance(option_value, str):
        stripped = option_value.strip()
        if _ODB_DATE_RE.fullmatch(stripped):
            return stripped
        try:
            dt = datetime.fromisoformat(stripped)
        except ValueError as err:
            raise ValueError(
                f"creation_date {option_value!r} must be YYYYMMDD.HHMMSS or ISO 8601"
            ) from err
        return dt.strftime("%Y%m%d.%H%M%S")
    moment = view.context().output_strings.moment
    if isinstance(moment, str):
        try:
            return datetime.fromisoformat(moment).strftime("%Y%m%d.%H%M%S")
        except ValueError:
            pass
    return _DEFAULT_CREATION_DATE


def _resolve_job_name(options: FabOdbppOptions, view: FabView, stem: str | None) -> str:
    if isinstance(options.job_name, str) and options.job_name.strip():
        return sanitize_entity_name(options.job_name, fallback="job")
    if stem is not None and stem.strip():
        return sanitize_entity_name(stem, fallback="job")
    return sanitize_entity_name(view.board().name, fallback="job")


def _lower_planned_layer(
    view: FabView,
    planned: PlannedLayer,
    ox: int,
    oy: int,
    units: OdbUnits,
    symbols: SymbolLibrary,
    uids: OdbUidAlloc,
    profile_surfs: Sequence[OdbSurface] = (),
) -> OdbFeatureLayer:
    features: list[OdbFeature] = []
    source_indices: list[tuple[str, int]] = []
    feature_refs: list[OdbFeatureRef] = []
    negative_plane = planned.polarity == "NEGATIVE"
    fid_type = "L" if negative_plane else "C"
    if negative_plane:
        for surf in profile_surfs:
            features.append(
                OdbSurface(surf.contours, True, 0, (), uids.next_uid(), None)
            )
    for key in planned.source_keys:
        layer_feats, layer_src, layer_refs = lower_layer_items(
            view.layer(key),
            ox,
            oy,
            units,
            symbols,
            uids,
            layer_name=planned.odb_name,
            fid_type=fid_type,
            negative_plane=negative_plane,
        )
        base_offset = len(features)
        features.extend(layer_feats)
        if base_offset == 0:
            source_indices.extend(layer_src)
            feature_refs.extend(layer_refs)
        else:
            for src, local_idx in layer_src:
                source_indices.append((src, base_offset + local_idx))
            for ref in layer_refs:
                feature_refs.append(
                    OdbFeatureRef(
                        layer_name=ref.layer_name,
                        fid_type=ref.fid_type,
                        f_num=base_offset + ref.f_num,
                        net_name=ref.net_name,
                        source=ref.source,
                        component=ref.component,
                        pin=ref.pin,
                        is_via=ref.is_via,
                        is_pad=ref.is_pad,
                        center_nm=ref.center_nm,
                    )
                )
    return OdbFeatureLayer(
        name=planned.odb_name,
        units=units,
        features=tuple(features),
        attrs=planned.attrs,
        tools=None,
        feature_indices=tuple(source_indices),
        feature_refs=tuple(feature_refs),
    )


def _strip_feature_refs(
    layers: Sequence[OdbFeatureLayer],
) -> tuple[OdbFeatureLayer, ...]:
    return tuple(
        replace(lyr, feature_refs=()) if lyr.feature_refs else lyr for lyr in layers
    )


def _combine_planned_layers(
    ordered_planned: Sequence[PlannedLayer],
    top_planned: PlannedLayer | None,
    bot_planned: PlannedLayer | None,
) -> tuple[PlannedLayer, ...]:
    final_planned: list[PlannedLayer] = []
    if top_planned is not None:
        final_planned.append(top_planned)
    final_planned.extend(ordered_planned)
    if bot_planned is not None:
        final_planned.append(bot_planned)
    return tuple(final_planned)


def _collect_diagnostics(
    view: FabView, source_keys: Sequence[str]
) -> tuple[FabDiagnostic, ...]:
    found: list[FabDiagnostic] = []
    seen_keys: set[str] = set()
    for key in source_keys:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        found.extend(view.diagnostics(scope=key))
    for scope in ("holes", "profile", "board"):
        found.extend(view.diagnostics(scope=scope))
    return tuple(found)


def _has_items_content(items: FabLayerItems) -> bool:
    for group in (items.lands, items.areas, items.strokes, items.clears):
        if not isinstance(group, UnsetType) and len(group) > 0:
            return True
    return False


def _lower_extra_document_layers(
    extra_layers: Sequence[ExtraDocumentLayer],
    ox: int,
    oy: int,
    units: OdbUnits,
    layer_names: NameAllocator,
    symbols: SymbolLibrary,
    uids: OdbUidAlloc,
) -> tuple[list[PlannedLayer], list[OdbFeatureLayer]]:
    if not extra_layers:
        return [], []
    planned_out: list[PlannedLayer] = []
    layers_out: list[OdbFeatureLayer] = []
    for extra in extra_layers:
        if not _has_items_content(extra.items):
            continue
        odb_name = layer_names.allocate(extra.key, fallback=extra.key.lower())
        planned = PlannedLayer(
            odb_name=odb_name,
            uid=uids.next_uid(),
            context="MISC",
            layer_type="DOCUMENT",
            add_type="",
            polarity="POSITIVE",
            form="",
            source_keys=(extra.key,),
            attrs=(),
        )
        layer_feats, layer_src, _ = lower_layer_items(
            extra.items,
            ox,
            oy,
            units,
            symbols,
            uids,
            layer_name=odb_name,
            fid_type="C",
            negative_plane=False,
        )
        planned_out.append(planned)
        layers_out.append(
            OdbFeatureLayer(
                name=odb_name,
                units=units,
                features=tuple(layer_feats),
                attrs=(),
                tools=None,
                feature_indices=tuple(layer_src),
                feature_refs=(),
            )
        )
    return planned_out, layers_out


def _lower_single_step(
    view: FabView,
    step_name: str,
    units: OdbUnits,
    doc_filter: frozenset[str] | None,
    layer_names: NameAllocator,
    symbols: SymbolLibrary,
    uids: OdbUidAlloc,
    *,
    plane_mode: str = "positive",
    copper_oz_basis_tenth_nm: int = DEFAULT_COPPER_OZ_BASIS_TENTH_NM,
    extra_document_layers: Sequence[ExtraDocumentLayer] = (),
) -> _LoweredSingleStep:
    board = view.board()
    ox, oy = board.origin.x, board.origin.y
    profile_surfs, interior_holes = lower_profile(view.profile(), ox, oy, units)
    negative_planes = plane_mode == "negative" and bool(profile_surfs)
    matrix_plan = plan_matrix(
        view,
        units,
        doc_filter,
        layer_names,
        uids,
        negative_planes=negative_planes,
        copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
    )
    drill_layers = lower_drill_layers(
        view,
        matrix_plan.copper_odb_name,
        ox,
        oy,
        units,
        matrix_plan.board_thickness_nm,
        layer_names,
        uids,
    )
    rout_layer = lower_cutout_rout_layer(view, interior_holes, units, layer_names, uids)
    rigid_flex = lower_rigid_flex(
        view, matrix_plan.buildup, ox, oy, units, layer_names, uids
    )

    ordered_planned: list[PlannedLayer] = []
    step_layers: list[OdbFeatureLayer] = []
    all_source_keys: list[str] = []

    for planned in matrix_plan.buildup:
        ordered_planned.append(planned)
        all_source_keys.extend(planned.source_keys)
        step_layers.append(
            _lower_planned_layer(
                view, planned, ox, oy, units, symbols, uids, profile_surfs
            )
        )
    for drill in drill_layers:
        ordered_planned.append(drill.planned)
        step_layers.append(drill.layer)
    if rout_layer is not None:
        ordered_planned.append(rout_layer.planned)
        step_layers.append(rout_layer.layer)
    for mask_layer in rigid_flex.mask_layers:
        ordered_planned.append(mask_layer.planned)
        step_layers.append(mask_layer.layer)
    for planned in matrix_plan.documents:
        ordered_planned.append(planned)
        all_source_keys.extend(planned.source_keys)
        step_layers.append(
            _lower_planned_layer(view, planned, ox, oy, units, symbols, uids)
        )
    extra_planned, extra_layers = _lower_extra_document_layers(
        extra_document_layers,
        ox,
        oy,
        units,
        layer_names,
        symbols,
        uids,
    )
    ordered_planned.extend(extra_planned)
    step_layers.extend(extra_layers)

    eda_out = lower_eda(
        view,
        ordered_planned,
        step_layers,
        matrix_plan.copper_odb_name,
        ox,
        oy,
        units,
        layer_names,
        uids,
    )
    compact_layers = _strip_feature_refs(step_layers)
    final_planned = _combine_planned_layers(
        ordered_planned, eda_out.top_planned, eda_out.bot_planned
    )

    step_attrs = (
        ("_board_origin_x", format_coord(ox, units)),
        ("_board_origin_y", format_coord(oy, units)),
    )
    step = OdbStep(
        name=step_name,
        units=units,
        x_datum_nm=0,
        y_datum_nm=0,
        profile=profile_surfs,
        attrs=step_attrs,
        layers=compact_layers,
        comp_layers=eda_out.comp_layers,
        eda=eda_out.eda,
        cadnet=eda_out.cadnet,
        shortf=eda_out.shortf,
        zones=rigid_flex.zones,
        repeats=(),
    )
    return _LoweredSingleStep(
        step=step,
        planned=final_planned,
        source_keys=tuple(all_source_keys),
        board_thickness_nm=matrix_plan.board_thickness_nm,
        origin=(ox, oy),
    )


def _negated_angle_deg(angle_deg: float) -> float:
    neg = (-angle_deg) % 360.0
    if neg < _ANGLE_WRAP_EPS or abs(neg - 360.0) < _ANGLE_WRAP_EPS:
        return 0.0
    return neg


def _lower_panel_hierarchy(
    root: _LoweredSingleStep,
    root_uid: int,
    flattened: Sequence[FlattenedRepeat],
    units: OdbUnits,
    doc_filter: frozenset[str] | None,
    layer_names: NameAllocator,
    symbols: SymbolLibrary,
    uids: OdbUidAlloc,
    *,
    plane_mode: str = "positive",
    copper_oz_basis_tenth_nm: int = DEFAULT_COPPER_OZ_BASIS_TENTH_NM,
    child_extra_docs: Mapping[str, Sequence[ExtraDocumentLayer]] | None = None,
) -> tuple[
    tuple[OdbMatrixStep, ...],
    tuple[PlannedLayer, ...],
    tuple[OdbStep, ...],
]:
    step_names = NameAllocator()
    step_names.allocate(_DEFAULT_STEP_NAME, fallback=_DEFAULT_STEP_NAME)
    unified = UnifiedMatrix(layer_names)
    unified.register_root(root.planned)

    child_meta: dict[str, tuple[int, OdbStep, tuple[int, int]]] = {}
    child_order: list[str] = []
    for rep in flattened:
        if rep.step_id in child_meta:
            continue
        child_name = step_names.allocate(
            rep.view.board().name, fallback=rep.step_id.lower()
        )
        child_uid = uids.next_uid()
        extra_docs = (
            child_extra_docs.get(rep.step_id, ())
            if child_extra_docs is not None
            else ()
        )
        lowered = _lower_single_step(
            rep.view,
            child_name,
            units,
            doc_filter,
            NameAllocator(),
            symbols,
            uids,
            plane_mode=plane_mode,
            copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
            extra_document_layers=extra_docs,
        )
        name_map, uid_map = unified.merge_child(lowered.planned, uids)
        remapped = remap_step(lowered.step, name_map, uid_map)
        child_meta[rep.step_id] = (child_uid, remapped, lowered.origin)
        child_order.append(rep.step_id)

    unified_layers = unified.ordered_layers()
    flipped_meta: dict[str, tuple[int, OdbStep]] = {}
    flipped_order: list[str] = []
    placements: list[ResolvedPlacement] = []

    for rep in flattened:
        _, child_step, child_origin = child_meta[rep.step_id]
        tx, ty, angle_cw, mirrored = decompose_repeat_placement(
            rep.placement, child_origin, root.origin
        )
        if not mirrored:
            placements.append(
                ResolvedPlacement(child_step.name, tx, ty, angle_cw, False, False)
            )
            continue
        if is_flip_symmetric(unified_layers, child_step):
            placements.append(
                ResolvedPlacement(child_step.name, tx, ty, angle_cw, True, False)
            )
            continue
        if rep.step_id not in flipped_meta:
            flip_name = step_names.allocate(
                f"{child_step.name}_flipped", fallback="child_flipped"
            )
            flip_uid = uids.next_uid()
            flip_step = build_flipped_step(child_step, flip_name, unified_layers, uids)
            flipped_meta[rep.step_id] = (flip_uid, flip_step)
            flipped_order.append(rep.step_id)
        _, f_step = flipped_meta[rep.step_id]
        placements.append(
            ResolvedPlacement(
                f_step.name, tx, ty, _negated_angle_deg(angle_cw), False, False
            )
        )

    root_with_repeats = replace(root.step, repeats=group_step_repeats(placements))
    matrix_steps: list[OdbMatrixStep] = [
        OdbMatrixStep(col=1, uid=root_uid, name=root_with_repeats.name)
    ]
    all_steps: list[OdbStep] = [
        pad_step_missing_layers(root_with_repeats, unified_layers)
    ]
    for step_id in child_order:
        cuid, cstep, _ = child_meta[step_id]
        matrix_steps.append(
            OdbMatrixStep(col=len(matrix_steps) + 1, uid=cuid, name=cstep.name)
        )
        all_steps.append(pad_step_missing_layers(cstep, unified_layers))
    for step_id in flipped_order:
        fuid, fstep = flipped_meta[step_id]
        matrix_steps.append(
            OdbMatrixStep(col=len(matrix_steps) + 1, uid=fuid, name=fstep.name)
        )
        all_steps.append(pad_step_missing_layers(fstep, unified_layers))
    return (
        tuple(matrix_steps),
        unified_layers,
        tuple(all_steps),
    )


def _collect_allowed_doc_keys(
    view: FabView,
    flattened: Sequence[FlattenedRepeat],
    extra_keys: Sequence[str] = (),
) -> frozenset[str]:
    allowed = set(collect_document_layer_keys(view.layers(), extra_keys))
    seen_steps: set[str] = set()
    for rep in flattened:
        if rep.step_id in seen_steps:
            continue
        seen_steps.add(rep.step_id)
        allowed.update(collect_document_layer_keys(rep.view.layers()))
    return frozenset(allowed)


def _render_step_virtual_layers(
    view: FabView,
    flattened: Sequence[FlattenedRepeat],
    virtual_layers: tuple[str, ...],
    virtual_options: VirtualLayerOptions | None,
) -> tuple[
    tuple[ExtraDocumentLayer, ...],
    dict[str, tuple[ExtraDocumentLayer, ...]],
    tuple[FabDiagnostic, ...],
]:
    if not virtual_layers:
        return (), {}, ()
    diag_groups: list[tuple[FabDiagnostic, ...]] = []
    root_extras, root_diags = render_virtual_document_layers(
        view, virtual_layers, virtual_options
    )
    diag_groups.append(root_diags)
    child_extras: dict[str, tuple[ExtraDocumentLayer, ...]] = {}
    for rep in flattened:
        if rep.step_id in child_extras:
            continue
        extras, diags = render_virtual_document_layers(
            rep.view, virtual_layers, virtual_options
        )
        child_extras[rep.step_id] = extras
        diag_groups.append(diags)
    return root_extras, child_extras, merge_virtual_diagnostics(diag_groups)


def lower_odbpp_job(
    view: FabView,
    options: FabOdbppOptions,
    *,
    stem: str | None = None,
    virtual_options: VirtualLayerOptions | None = None,
    source_software: str = DEFAULT_SOURCE_SOFTWARE,
    copper_oz_basis_tenth_nm: int = DEFAULT_COPPER_OZ_BASIS_TENTH_NM,
) -> tuple[OdbJob, int, tuple[FabDiagnostic, ...]]:
    """Lower ``FabView`` into an immutable ``OdbJob`` IR and total feature count."""

    units = resolve_odb_units(options.units)
    flattened = collect_flattened_repeats(view)
    allowed_doc_keys = _collect_allowed_doc_keys(view, flattened)
    doc_filter = validate_document_layers(options.document_layers, allowed_doc_keys)
    virtual_layers = validate_virtual_layers(options.virtual_layers)
    job_name = _resolve_job_name(options, view, stem)
    creation_date = _resolve_creation_date(options.creation_date, view)

    root_extras, child_extras, virt_diags = _render_step_virtual_layers(
        view, flattened, virtual_layers, virtual_options
    )

    uids = OdbUidAlloc(start=1)
    layer_names = NameAllocator()
    user_attrs = UserAttrRegistry()
    symbols = SymbolLibrary(units)

    user_attrs.declare("FLOAT", "_board_origin_x", "STEP", "0")
    user_attrs.declare("FLOAT", "_board_origin_y", "STEP", "0")

    plane_mode = options.plane_mode
    root_uid = uids.next_uid()
    root = _lower_single_step(
        view,
        _DEFAULT_STEP_NAME,
        units,
        doc_filter,
        layer_names,
        symbols,
        uids,
        plane_mode=plane_mode,
        copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
        extra_document_layers=root_extras,
    )
    if flattened:
        matrix_steps, final_planned, all_steps = _lower_panel_hierarchy(
            root,
            root_uid,
            flattened,
            units,
            doc_filter,
            layer_names,
            symbols,
            uids,
            plane_mode=plane_mode,
            copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
            child_extra_docs=child_extras,
        )
    else:
        matrix_steps = (OdbMatrixStep(col=1, uid=root_uid, name=_DEFAULT_STEP_NAME),)
        final_planned = root.planned
        all_steps = (root.step,)

    matrix_layers = tuple(
        item.to_matrix_layer(row) for row, item in enumerate(final_planned, start=1)
    )
    matrix = OdbMatrix(steps=matrix_steps, layers=matrix_layers)
    misc_attrs: tuple[tuple[str, str], ...] = (
        ((".board_thickness", format_coord(root.board_thickness_nm, units)),)
        if root.board_thickness_nm > 0
        else ()
    )
    info = OdbInfo(
        units=units,
        product_model_name=job_name,
        creation_date=creation_date,
        save_date=creation_date,
        source=source_software,
        max_uid=uids.max_uid,
    )
    job = OdbJob(
        job_name=job_name,
        info=info,
        user_attrs=user_attrs.entries(),
        misc_attrs=misc_attrs,
        matrix=matrix,
        symbols=symbols.definitions(),
        steps=all_steps,
    )
    feature_count = sum(
        len(layer.features) for step in all_steps for layer in step.layers
    )
    diagnostics = _collect_diagnostics(view, root.source_keys)
    if virt_diags:
        diagnostics = (*diagnostics, *virt_diags)
    return job, feature_count, diagnostics


@dataclass(frozen=True, slots=True)
class _OdbppStageTimings:
    lower_ms: float
    emit_ms: float
    archive_ms: float
    total_ms: float


def _write_odbpp_timed(
    view: FabView,
    options: FabOdbppOptions | None = None,
    *,
    stem: str | None = None,
    virtual_options: VirtualLayerOptions | None = None,
) -> tuple[FabOutput, _OdbppStageTimings]:
    """Lower, emit, and package ``view`` while recording per-stage wall times."""

    resolved = options if options is not None else FabOdbppOptions()
    t0 = time.perf_counter()
    job, feature_count, diagnostics = lower_odbpp_job(
        view, resolved, stem=stem, virtual_options=virtual_options
    )
    t1 = time.perf_counter()
    manifest = plan_job_files(job)
    output, emit_ms, archive_ms = stream_package_odbpp(
        job.job_name,
        manifest,
        resolved.archive,
        feature_count=feature_count,
        diagnostics=diagnostics,
    )
    t3 = time.perf_counter()
    return output, _OdbppStageTimings(
        lower_ms=(t1 - t0) * 1000.0,
        emit_ms=emit_ms,
        archive_ms=archive_ms,
        total_ms=(t3 - t0) * 1000.0,
    )


def write_odbpp(
    view: FabView,
    options: FabOdbppOptions | None = None,
    *,
    stem: str | None = None,
    virtual_options: VirtualLayerOptions | None = None,
) -> FabOutput:
    """Lower a ``FabView`` into a deterministic ODB++Design v8.1u4 ``FabOutput``."""

    output, _ = _write_odbpp_timed(
        view, options, stem=stem, virtual_options=virtual_options
    )
    return output


__all__ = ["lower_odbpp_job", "write_odbpp"]
